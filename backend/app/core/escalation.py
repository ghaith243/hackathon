"""Chaîne d'escalade (A-08) : passager → chauffeur → proche de confiance → opérateur humain.

Pattern Chain of Responsibility : chaque maillon notifie sa personne, attend son acquittement jusqu'à son délai,
puis TRAITE (la personne a pris en charge : la chaîne s'arrête) ou TRANSMET au maillon suivant. Le dernier maillon,
l'opérateur humain, termine toujours la chaîne.

Qui peut clore l'alerte ?
  - situation que la parole du passager ou du chauffeur peut lever (arrêt, détour incertain, silence) : tous les maillons ;
  - situation « verrouillée » (éloignement, choc, détresse, accident, demande d'aide) : seulement le proche et l'opérateur.
    Passager et chauffeur sont prévenus SANS attente : leur acquittement est enregistré mais ne clôt rien.

RÈGLE D'OR : l'IA peut ACCÉLÉRER l'escalade (`accelerate`), jamais l'annuler : il n'existe aucune méthode d'annulation.
Code déterministe, aucun LLM.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum

from .alerts import Alert, Decision, Level

logger = logging.getLogger("rafik.escalation")


class Link(StrEnum):
    PASSENGER = "passenger"
    DRIVER = "driver"
    TRUSTED_CONTACT = "trusted_contact"
    OPERATOR = "operator"


CHAIN_ORDER = (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR)
_LOCKED_CLOSERS = frozenset({Link.TRUSTED_CONTACT, Link.OPERATOR})


@dataclass(frozen=True, kw_only=True)
class EscalationDelays:
    """Délais d'attente de l'acquittement, en secondes (T1, T2, T3).

    VALEURS PROVISOIRES, non tirées d'une source : à fixer avec l'équipe sûreté.
    L'opérateur n'a pas de délai : c'est le dernier maillon.
    """

    passenger_s: float = 20.0  # T1
    driver_s: float = 30.0  # T2
    contact_s: float = 60.0  # T3

    def __post_init__(self) -> None:
        for name in ("passenger_s", "driver_s", "contact_s"):
            if not getattr(self, name) >= 0:
                raise ValueError(f"{name} doit être positif ou nul")

    def for_link(self, link: Link) -> float:
        return {Link.PASSENGER: self.passenger_s, Link.DRIVER: self.driver_s, Link.TRUSTED_CONTACT: self.contact_s}.get(link, 0.0)


@dataclass(frozen=True)
class Step:
    link: Link
    delay_s: float  # attente de l'acquittement après la notification (0 = on transmet tout de suite)
    can_close: bool  # son acquittement peut-il clore l'alerte ?


def plan_for(decision: Decision, delays: EscalationDelays | None = None) -> tuple[Step, ...]:
    """Qui est prévenu, dans quel ordre, avec quel délai. Vide en dessous du niveau `alert`."""
    delays = delays or EscalationDelays()
    if decision.level < Level.ALERT:
        return ()
    emergency = decision.level >= Level.EMERGENCY
    steps = []
    for link in CHAIN_ORDER:
        if decision.silent and link in (Link.PASSENGER, Link.DRIVER):
            continue  # détresse silencieuse : on ne prévient pas le chauffeur d'une alerte qu'il pourrait causer
        if link is Link.PASSENGER and decision.passenger_unresponsive and not emergency:
            continue  # il a déjà été interrogé, son délai est écoulé : on repart du chauffeur
        can_close = link in _LOCKED_CLOSERS if decision.locked else True
        wait = 0.0 if (emergency or not can_close or link is Link.OPERATOR) else delays.for_link(link)
        steps.append(Step(link=link, delay_s=wait, can_close=can_close))
    return tuple(steps)


# --------------------------------------------------------------------------- #
# Exécution
# --------------------------------------------------------------------------- #

Notifier = Callable[[Link, Alert], Awaitable[None]]  # prévient la personne de ce maillon (injecté : testable sans réseau)
Waiter = Callable[[Iterable[asyncio.Event], float], Awaitable[None]]  # rend la main dès qu'un événement est levé ou au délai


async def wait_for_any(events: Iterable[asyncio.Event], timeout: float) -> None:
    tasks = [asyncio.ensure_future(e.wait()) for e in events]
    try:
        await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()


@dataclass(frozen=True)
class EscalationOutcome:
    handled_by: Link | None  # qui a pris en charge ; None si rien à faire ou si l'opérateur n'a pas pu être prévenu
    notified: tuple[Link, ...]  # maillons prévenus, dans l'ordre
    failed: tuple[Link, ...]  # maillons dont la notification a échoué
    plan: tuple[Step, ...]
    accelerated: bool


class Handler(ABC):
    """Un maillon : traite ou transmet."""

    def __init__(self, step: Step) -> None:
        self.step = step
        self.next: Handler | None = None

    def set_next(self, handler: Handler) -> Handler:
        self.next = handler
        return handler

    @abstractmethod
    async def handle(self, run: EscalationRun) -> None: ...


class LinkHandler(Handler):
    async def handle(self, run: EscalationRun) -> None:
        link = self.step.link
        delivered = await run._notify(link)
        if self.next is None:  # dernier maillon : l'opérateur humain prend la main
            if delivered:
                run._handled_by = link
            return
        # Notification échouée : inutile d'attendre un acquittement, on transmet.
        if delivered and await run._wait_for_ack(self.step):
            run._handled_by = link  # traité : la chaîne s'arrête ici
            return
        await self.next.handle(run)


class EscalationRun:
    """Une escalade en cours. On peut l'acquitter et l'accélérer ; on ne peut PAS l'annuler."""

    def __init__(self, alert: Alert, plan: tuple[Step, ...], notify: Notifier, waiter: Waiter) -> None:
        self.alert = alert
        self.plan = plan
        self._notify_fn = notify
        self._waiter = waiter
        self._acks = {s.link: asyncio.Event() for s in plan}
        self._accelerated = asyncio.Event()
        self._acknowledged: set[Link] = set()
        self._notified: list[Link] = []
        self._failed: list[Link] = []
        self._handled_by: Link | None = None
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ commandes

    def acknowledge(self, link: Link) -> bool:
        """La personne de ce maillon répond. Retourne True si cela clôt l'alerte.

        Toujours enregistré ; ne clôt que si le maillon en a le droit (cf. `Step.can_close`)."""
        step = next((s for s in self.plan if s.link == link), None)
        if step is None:
            return False  # maillon absent du plan (ex. passager en détresse silencieuse)
        self._acknowledged.add(link)
        if not step.can_close:
            return False
        self._acks[link].set()
        return True

    def accelerate(self) -> None:
        """Passe au maillon suivant sans attendre la fin des délais (l'IA peut le demander)."""
        self._accelerated.set()

    async def result(self) -> EscalationOutcome:
        """Attend la fin. Annuler cette attente n'annule PAS l'escalade (elle continue en arrière-plan)."""
        if self._task is not None:
            await asyncio.shield(self._task)
        return EscalationOutcome(
            handled_by=self._handled_by,
            notified=tuple(self._notified),
            failed=tuple(self._failed),
            plan=self.plan,
            accelerated=self._accelerated.is_set(),
        )

    @property
    def acknowledged(self) -> frozenset[Link]:
        return frozenset(self._acknowledged)

    # ------------------------------------------------------------------ interne

    def _start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._execute(), name=f"escalation-{self.alert.ride_id}")

    async def _execute(self) -> None:
        handlers = [LinkHandler(step) for step in self.plan]
        for a, b in zip(handlers, handlers[1:]):
            a.set_next(b)
        try:
            if handlers:
                await handlers[0].handle(self)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — une panne ici ne doit pas faire de bruit silencieux
            logger.error("escalade interrompue (%s) pour la course %s", type(exc).__name__, self.alert.ride_id)

    async def _notify(self, link: Link) -> bool:
        try:
            await self._notify_fn(link, self.alert)
        except Exception as exc:  # noqa: BLE001 — le maillon suivant doit être prévenu quoi qu'il arrive
            self._failed.append(link)
            logger.error("notification de %s impossible (%s) pour la course %s", link.value, type(exc).__name__, self.alert.ride_id)
            return False
        self._notified.append(link)
        return True

    async def _wait_for_ack(self, step: Step) -> bool:
        if not step.can_close:
            return False  # sa réponse ne clôt rien : inutile d'attendre
        ack = self._acks[step.link]
        if ack.is_set():
            return True  # acquitté pendant la notification, ou avant son tour
        if step.delay_s <= 0 or self._accelerated.is_set():
            return False
        await self._waiter((ack, self._accelerated), step.delay_s)
        return ack.is_set()


class EscalationChain:
    """Fabrique d'escalades : un plan selon la décision, des notifications injectées, des délais paramétrables."""

    def __init__(self, notify: Notifier, delays: EscalationDelays | None = None, *, waiter: Waiter = wait_for_any) -> None:
        self._notify = notify
        self.delays = delays or EscalationDelays()
        self._waiter = waiter

    def plan(self, decision: Decision) -> tuple[Step, ...]:
        return plan_for(decision, self.delays)

    def start(self, alert: Alert) -> EscalationRun:
        """Lance l'escalade en arrière-plan (à appeler dans l'event loop)."""
        run = EscalationRun(alert, self.plan(alert.decision), self._notify, self._waiter)
        run._start()
        return run

    async def escalate(self, alert: Alert) -> EscalationOutcome:
        return await self.start(alert).result()
