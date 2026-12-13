"""Dernier mètre : guider le passager jusqu'à la bonne portière et le chauffeur jusqu'au passager.

Déclenché par `driver_approaching` (service géo de A, chauffeur à moins de 50 m du point de prise en charge).

« Règles d'abord » : le dernier mètre dure quelques secondes, il ne peut pas attendre un LLM. Tout est décidé par
des règles, mais chaque action passe par la passerelle d'outils validés (journal + panneau de trace) :
- `nearby_landmarks`     : repères (fictifs) autour du point de prise en charge, perceptibles sans la vue ;
- `guide_passenger`      : distance de la voiture, repère, direction, ce qu'on en entend ou sent, mot code ;
- `guide_driver`         : où est le passager, mot code, consignes (s'annoncer, proposer son bras, la portière) ;
- `ring_passenger_phone` : fait sonner le téléphone du passager (au plus 3 fois, 20 s d'écart au minimum).

Aucun outil n'est irréversible : ni changement d'état de la course, ni annulation, ni message au proche.

« Je ne trouve pas la voiture » (bouton, réponse parlée ou phrase libre, reconnue par mots-clés) :
1re fois -> un nouveau repère ; ensuite -> sonnerie ; sonneries épuisées -> le chauffeur va vers lui à pied.
Pendant une alerte silencieuse (détresse), rien ne part vers le téléphone du passager.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.events import RideStateChangedEvent
from app.core.ride import RideError, RideRegistry
from app.geo.replay import haversine_m
from app.protocol import Choice, DeviceCue, GuardianQuestion, Lat, Lon, RideState, Role, Spoken

from .journal import AgentName
from .llm.base import ToolCall
from .orchestrator import LAST_METER_QUESTION_PREFIX, Job
from .phrases import CHOICE_LABELS, render
from .tools import Tool, ToolArgs, ToolContext, ToolOutcome, ToolRegistry
from .trace import TraceEmitter

logger = logging.getLogger("rafik.last_meter")

AGENT: AgentName = "last_meter"
LAST_METER = frozenset({AGENT})
LANDMARKS_PATH = Path(__file__).resolve().parents[1] / "geo" / "data" / "landmarks.json"
LANDMARK_RADIUS_M = 150.0  # au-delà, un repère n'aide plus à trouver la voiture
MAX_RINGS = 3
RING_COOLDOWN_S = 20.0  # laisser au chauffeur le temps d'écouter et de marcher
RING_DURATION_S = 10
QUESTION_TIMEOUT_S = 180
# Mot code dit par le chauffeur : le passager sait que c'est SA voiture (ni erreur ni faux chauffeur).
SOUND_CODES = ("jasmin", "olivier", "grenade", "palmier", "amande", "corail", "figuier", "citron")
GUIDED_STATES = frozenset({RideState.DRIVER_ASSIGNED, RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED})
DIRECTIONS = ("au nord", "au nord-est", "à l'est", "au sud-est", "au sud", "au sud-ouest", "à l'ouest", "au nord-ouest")

# Mots-clés appliqués à un texte SANS accents ni majuscules (voir `classify`). Darija en arabizi : à valider avec C.
LOST_PATTERNS = tuple(re.compile(p) for p in (
    r"\b(trouve|vois)\s+(toujours\s+|plus\s+|meme\s+)?pas\b",  # je ne (la) trouve (toujours) pas
    r"\bpas\s+(encore\s+)?trouve",                                # j'ai pas trouvé
    r"\barrive\s+pas\s+a\s+(la\s+)?(trouver|voir)",
    r"\bou\s+est\s+(la|ma|cette)\s+voiture",
    r"\bsuis\s+perdue?\b",
    r"\bma\s?\w*(l9|lq|chouf)\w*(ch|ouch)\b",                    # ma l9itch, ma nl9ach, ma nchoufch
    r"\bma\s?(l9|lq)it",                                           # ma l9itha : dans le doute, « perdu »
))
FOUND_KEYWORDS = ("trouve la voiture", "l'ai trouve", "suis dans la voiture", "suis monte", "l9itha", "lqitha")
# Phrase libre (sans bouton ni réponse à la question) : elle doit parler de la voiture, et ne pas être une
# demande pour le concierge (« annule la course, je ne trouve pas de voiture »).
VEHICLE_WORDS = re.compile(r"\b(voiture|vehicule|taxi|chauffeur|karhba|karehba|kar7ba)\b")
CONCIERGE_WORDS = re.compile(r"\b(annul\w*|command\w*|reserv\w*|emmene\w*|aller|destination)\b")

Verdict = Literal["lost", "found"]
PassengerStep = Literal[
    "guidance", "no_landmark", "new_landmark", "ringing", "wait", "driver_coming", "found", "unclear", "closed"
]
DriverStep = Literal["guidance", "no_landmark", "new_landmark", "ringing", "go_to_passenger"]
_NEEDS_LANDMARK = frozenset({"guidance", "new_landmark"})
_PASSENGER_PHRASES: Mapping[str, str] = {
    "guidance": "lm_passenger_guidance", "no_landmark": "lm_passenger_no_landmark",
    "new_landmark": "lm_passenger_new_landmark", "ringing": "lm_passenger_ringing", "wait": "lm_passenger_wait",
    "driver_coming": "lm_passenger_driver_coming", "found": "lm_found", "unclear": "lm_unclear", "closed": "lm_closed",
}
_DRIVER_PHRASES: Mapping[str, str] = {
    "guidance": "lm_driver_guidance", "no_landmark": "lm_driver_guidance_no_landmark",
    "new_landmark": "lm_driver_new_landmark", "ringing": "lm_driver_ringing", "go_to_passenger": "lm_driver_go_to_passenger",
}


# --------------------------------------------------------------------------- #
# Repères, géométrie, compréhension par règles
# --------------------------------------------------------------------------- #


class Landmark(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    kind: str
    name: str = Field(min_length=1, max_length=60)
    lat: Lat
    lon: Lon
    cue: str = Field(min_length=1, max_length=120)  # ce qu'une personne aveugle perçoit : son, odeur, toucher


def load_landmarks(path: Path = LANDMARKS_PATH) -> tuple[Landmark, ...]:
    """Lit et valide le fichier de repères (un fichier invalide est une erreur au démarrage, pas en course)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return tuple(Landmark.model_validate(item) for item in data["landmarks"])


def _bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dlon = math.radians(b[1] - a[1])
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return math.degrees(math.atan2(x, y)) % 360


def direction_fr(origin: tuple[float, float], target: tuple[float, float]) -> str:
    return DIRECTIONS[int(((_bearing_deg(origin, target) + 22.5) % 360) // 45)]


def distance_fr(meters: float) -> str:
    """Arrondi à 5 m : une précision plus fine serait fausse (GPS) et plus difficile à retenir."""
    return f"{max(5, int(round(meters / 5)) * 5)} mètres"


def classify(text: str | None, *, free_text: bool = False) -> Verdict | None:
    """« Je ne trouve pas la voiture » / « j'ai trouvé la voiture », par mots-clés (aucun LLM).

    `free_text` : phrase dite hors de la question du dernier mètre ; plus exigeant (voir VEHICLE_WORDS)."""
    if not text:
        return None
    plain = unicodedata.normalize("NFD", text.replace("’", "'")).encode("ascii", "ignore").decode().lower()
    plain = " ".join(plain.split())
    if free_text and (not VEHICLE_WORDS.search(plain) or CONCIERGE_WORDS.search(plain)):
        return None
    if any(p.search(plain) for p in LOST_PATTERNS):  # d'abord : « pas trouvé » contient « trouvé »
        return "lost"
    if any(k in plain for k in FOUND_KEYWORDS):
        return "found"
    return None


# --------------------------------------------------------------------------- #
# Outils
# --------------------------------------------------------------------------- #


class NoArgs(ToolArgs):
    pass


class NearbyArgs(ToolArgs):
    exclude: tuple[str, ...] = Field(default=(), max_length=20)  # repères déjà donnés


class GuidePassengerArgs(ToolArgs):
    step: PassengerStep
    landmark_id: str | None = None


class GuideDriverArgs(ToolArgs):
    step: DriverStep
    landmark_id: str | None = None


@dataclass
class _Session:
    """Un guidage : une approche d'UN chauffeur (un remplacement en démarre un autre, avec un autre mot code)."""

    ride: Any  # identité de la course : une remise à zéro en crée une autre
    driver_id: str | None
    code: str
    driver_at: tuple[float, float]
    distance_m: float
    used: list[str] = field(default_factory=list)
    lost: int = 0
    rings: int = 0
    last_ring_at: float | None = None
    question_id: str | None = None
    done: bool = False


class LastMeterToolbox:
    def __init__(
        self,
        *,
        rides: RideRegistry,
        rooms: Any,
        landmarks: Sequence[Landmark] | None = None,
        is_silent: Callable[[str], bool],  # obligatoire : alerte silencieuse du gardien (aucune valeur par défaut)
        clock: Callable[[], float] = time.monotonic,
        choose_code: Callable[[Sequence[str]], str] = random.choice,
        radius_m: float = LANDMARK_RADIUS_M,
    ) -> None:
        self._rides = rides
        self._rooms = rooms
        self._landmarks = {lm.id: lm for lm in (load_landmarks() if landmarks is None else landmarks)}
        self._is_silent = is_silent
        self._clock = clock
        self._choose_code = choose_code
        self._radius_m = radius_m
        self._sessions: dict[str, _Session] = {}
        self._questions = 0

    # ------------------------------------------------------------------ état

    def attach(self, bus: Any) -> Callable[[], None]:
        """Un changement d'état (prise en charge, panne, annulation, remise à zéro) termine le guidage."""
        return bus.subscribe(RideStateChangedEvent, self._on_ride_state)

    async def _on_ride_state(self, event: RideStateChangedEvent) -> None:
        self.session(event.ride_id)  # vérifie, et termine le guidage s'il ne vaut plus

    def start(self, ride_id: str, *, driver_at: tuple[float, float], distance_m: float) -> _Session:
        ride = self._rides.get(ride_id)
        previous = self.session(ride_id)
        session = _Session(ride, ride.driver_id, self._choose_code(SOUND_CODES), driver_at, distance_m)
        if previous is not None:
            # Même chauffeur qui revient (A ré-arme l'approche) : même mot code, même plafond de sonneries.
            session.code, session.rings, session.last_ring_at = previous.code, previous.rings, previous.last_ring_at
        self.finish(ride_id)  # l'ancienne approche et sa question
        self._sessions[ride_id] = session
        return session

    def session(self, ride_id: str) -> _Session | None:
        """Le guidage en cours, ou None. Un guidage vaut pour UNE course et UN chauffeur, avant la prise en
        charge : sinon il est terminé ici même (et sa question retirée de la mémoire de la salle)."""
        session = self._sessions.get(ride_id)
        if session is None or session.done:
            return None
        try:
            ride = self._rides.get(ride_id)
        except RideError:
            ride = None
        if ride is not session.ride or ride.state not in GUIDED_STATES or ride.driver_id != session.driver_id:
            self.finish(ride_id)
            return None
        return session

    def finish(self, ride_id: str) -> None:
        session = self._sessions.get(ride_id)
        if session is None or session.done:
            return
        session.done = True
        if session.question_id is not None:
            self._rooms.answer_question(ride_id, session.question_id)  # plus rejouée à une reconnexion

    def ride_state(self, ride_id: str) -> RideState | None:
        return self._ride_field(ride_id, "state")

    def silent(self, ride_id: str) -> bool:
        try:
            return bool(self._is_silent(ride_id))
        except Exception:  # noqa: BLE001 — dans le doute, on se tait : une détresse silencieuse prime
            logger.exception("ride=%s état d'alerte silencieuse illisible", ride_id)
            return True

    def ring_refusal(self, ride_id: str) -> str | None:
        """Pourquoi on ne peut pas faire sonner maintenant, ou None. Règle appliquée aussi DANS l'outil."""
        session = self.session(ride_id)
        if session is None:
            return "pas_de_guidage"
        if self.silent(ride_id):
            return "alerte_silencieuse"
        if session.rings >= MAX_RINGS:
            return "plafond"
        if session.last_ring_at is not None and self._clock() - session.last_ring_at < RING_COOLDOWN_S:
            return "trop_tot"
        return None

    def _ride_field(self, ride_id: str, name: str) -> Any:
        try:
            return getattr(self._rides.get(ride_id), name)
        except RideError:
            return None

    def _pickup(self, ride_id: str) -> tuple[float, float]:
        pickup = self._ride_field(ride_id, "pickup")
        if pickup is None:
            raise RuntimeError("point de prise en charge inconnu")
        return (pickup.lat, pickup.lon)

    def _active(self, ride_id: str) -> _Session:
        session = self.session(ride_id)
        if session is None:
            raise RuntimeError("aucun guidage en cours pour cette course")
        return session

    def _landmark(self, landmark_id: str | None) -> Landmark:
        landmark = self._landmarks.get(landmark_id or "")
        if landmark is None:
            raise ValueError(f"repère inconnu : {landmark_id!r}")
        return landmark

    # ------------------------------------------------------------------ outils

    def register(self, registry: ToolRegistry) -> None:
        registry.register(Tool(
            "nearby_landmarks",
            "Repères perceptibles sans la vue autour du point de prise en charge (le plus proche d'abord).",
            NearbyArgs, self._nearby, LAST_METER,
        ))
        registry.register(Tool(
            "guide_passenger",
            "Dit au passager où est la voiture : distance, repère, direction, indice sonore ou olfactif, mot code.",
            GuidePassengerArgs, self._guide_passenger, LAST_METER,
        ))
        registry.register(Tool(
            "guide_driver",
            "Dit au chauffeur où attend le passager, le mot code, et les consignes d'accueil.",
            GuideDriverArgs, self._guide_driver, LAST_METER,
        ))
        registry.register(Tool(
            "ring_passenger_phone",
            "Fait sonner le téléphone du passager pour que le chauffeur le repère à l'oreille (3 fois au plus).",
            NoArgs, self._ring, LAST_METER,
        ))

    async def _nearby(self, ctx: ToolContext, args: NearbyArgs) -> Mapping[str, Any]:
        pickup = self._pickup(ctx.course_id)
        ranked = sorted(
            ((haversine_m(pickup, (lm.lat, lm.lon)), lm) for lm in self._landmarks.values() if lm.id not in args.exclude),
            key=lambda pair: pair[0],
        )
        return {"reperes": [
            {"id": lm.id, "nom": lm.name, "distance_m": round(d), "direction": direction_fr(pickup, (lm.lat, lm.lon)),
             "indice": lm.cue}
            for d, lm in ranked if d <= self._radius_m
        ]}

    async def _guide_passenger(self, ctx: ToolContext, args: GuidePassengerArgs) -> Mapping[str, Any]:
        if self.silent(ctx.course_id):
            return {"annonce": "non faite", "raison": "alerte silencieuse en cours"}
        if args.step == "closed":  # réponse tardive à une ancienne question : jamais de silence
            await self._say(ctx.course_id, Role.PASSENGER, _PASSENGER_PHRASES["closed"], {})
            return {"annonce": "faite", "phrase": _PASSENGER_PHRASES["closed"]}
        session = self._active(ctx.course_id)
        slots: dict[str, str] = {}
        if args.step in _NEEDS_LANDMARK:
            pickup, lm = self._pickup(ctx.course_id), self._landmark(args.landmark_id)
            slots = {"repere": lm.name, "indice": lm.cue, "direction": direction_fr(pickup, (lm.lat, lm.lon)),
                     "distance_repere": distance_fr(haversine_m(pickup, (lm.lat, lm.lon)))}
            if lm.id not in session.used:
                session.used.append(lm.id)
        if args.step in ("guidance", "no_landmark"):
            slots |= {"distance": distance_fr(session.distance_m), "code": session.code}
        elif args.step in ("wait", "driver_coming"):
            slots["code"] = session.code
        phrase_id = _PASSENGER_PHRASES[args.step]
        await self._say(ctx.course_id, Role.PASSENGER, phrase_id, slots)
        asked = await self._ask(ctx.course_id, session) if args.step in ("guidance", "no_landmark") else False
        return {"annonce": "faite", "phrase": phrase_id, "question": "posée" if asked else "non"}

    async def _guide_driver(self, ctx: ToolContext, args: GuideDriverArgs) -> Mapping[str, Any]:
        session = self._active(ctx.course_id)
        if self.silent(ctx.course_id):
            # Détresse silencieuse : on n'envoie pas le chauffeur vers le passager (il est peut-être la menace).
            return {"annonce": "non faite", "raison": "alerte silencieuse en cours"}
        slots: dict[str, str] = {"code": session.code}
        if args.step in _NEEDS_LANDMARK:
            lm = self._landmark(args.landmark_id)
            target = (lm.lat, lm.lon)
            slots["repere"] = lm.name
        else:
            target = self._pickup(ctx.course_id)
        if args.step in ("guidance", "no_landmark", "new_landmark"):
            slots |= {"distance": distance_fr(haversine_m(session.driver_at, target)),
                      "direction": direction_fr(session.driver_at, target)}
        phrase_id = _DRIVER_PHRASES[args.step]
        await self._say(ctx.course_id, Role.DRIVER, phrase_id, slots)
        return {"annonce": "faite", "phrase": phrase_id}

    async def _ring(self, ctx: ToolContext, args: NoArgs) -> Mapping[str, Any]:
        refusal = self.ring_refusal(ctx.course_id)
        if refusal is not None:
            return {"sonnerie": "refusée", "raison": refusal}
        session = self._active(ctx.course_id)
        before = session.last_ring_at
        session.rings += 1  # d'abord : un envoi lent ne permet pas une deuxième sonnerie en parallèle
        session.last_ring_at = self._clock()
        cue = DeviceCue(pattern="ring", duration_s=RING_DURATION_S)
        if await self._rooms.send_to_role(ctx.course_id, Role.PASSENGER, cue) == 0:
            session.rings, session.last_ring_at = session.rings - 1, before  # téléphone injoignable : non comptée
            return {"sonnerie": "non livrée", "raison": "téléphone du passager hors ligne"}
        return {"sonnerie": "faite", "sonneries": session.rings, "max": MAX_RINGS}

    async def _say(self, ride_id: str, role: Role, phrase_id: str, slots: Mapping[str, str]) -> None:
        phrase = render(phrase_id, **slots)
        message = Spoken(phrase_id=phrase.phrase_id, text=phrase.text, slots=dict(phrase.slots) or None)
        await self._rooms.send_to_role(ride_id, role, message)

    async def _ask(self, ride_id: str, session: _Session) -> bool:
        """Boutons « trouvée / pas trouvée ». Jamais à la place d'une question de sûreté encore ouverte
        (la salle ne retient qu'UNE question à rejouer) : le passager peut alors le dire à voix haute."""
        for message in self._rooms.resume_messages(ride_id, Role.PASSENGER):
            if isinstance(message, GuardianQuestion) and not message.question_id.startswith(LAST_METER_QUESTION_PREFIX):
                return False
        self._questions += 1
        session.question_id = f"{LAST_METER_QUESTION_PREFIX}{self._questions}"
        question = GuardianQuestion(
            question_id=session.question_id, trigger="other", text="Dites-moi si vous trouvez la voiture.",
            choices=[Choice(id="found", label=CHOICE_LABELS["found"]), Choice(id="lost", label=CHOICE_LABELS["lost"])],
            timeout_s=QUESTION_TIMEOUT_S,
        )
        await self._rooms.send_to_role(ride_id, Role.PASSENGER, question)
        return True


# --------------------------------------------------------------------------- #
# Agent
# --------------------------------------------------------------------------- #


class LastMeter:
    """Même interface que les autres agents (`name`, `handle(job)`), plus `claims` pour l'orchestrateur."""

    name: AgentName = AGENT

    def __init__(self, *, registry: ToolRegistry, toolbox: LastMeterToolbox, trace: TraceEmitter) -> None:
        self._registry = registry
        self.toolbox = toolbox
        self._trace = trace
        self._locks: dict[str, asyncio.Lock] = {}
        self._calls = 0

    def claims(self, course_id: str, message: Any) -> bool:
        """Une phrase LIBRE du passager est pour moi si un guidage est en cours et qu'elle parle de la voiture.
        Une réponse à une autre question (ex. celle de sûreté du superviseur) n'est jamais revendiquée."""
        if getattr(message, "reply_to", None) is not None:
            return False
        text = getattr(message, "text", None)
        return self.toolbox.session(course_id) is not None and classify(text, free_text=True) is not None

    async def handle(self, job: Job) -> None:
        # Un verrou par course : une réponse du passager n'est jamais traitée au milieu du lancement du guidage.
        async with self._locks.setdefault(job.course_id, asyncio.Lock()):
            if job.kind == "driver_approaching":
                await self._start(job.course_id, job.payload)
            elif job.kind in ("passenger_answered", "user_request"):
                payload = job.payload
                await self._answer(job.course_id, getattr(payload, "choice_id", None), getattr(payload, "text", None))
            else:
                await self._trace.decision(job.course_id, AGENT, "ignored", f"{job.kind} : rien à faire")

    async def _start(self, course_id: str, event: Any) -> None:
        state = self.toolbox.ride_state(course_id)
        if state not in GUIDED_STATES:
            await self._trace.decision(course_id, AGENT, "ignored", f"approche en état {state} : pas de guidage")
            return
        self.toolbox.start(course_id, driver_at=(event.lat, event.lon), distance_m=event.distance_m)
        if self.toolbox.silent(course_id):
            await self._trace.decision(course_id, AGENT, "silent", "alerte silencieuse : aucun guidage, ni passager ni chauffeur")
            return
        landmarks = await self._landmarks(course_id, ())
        step = {"step": "guidance", "landmark_id": landmarks[0]["id"]} if landmarks else {"step": "no_landmark"}
        told = await self._tool(course_id, "guide_passenger", step, "Repère au passager.")
        if not told.ok and landmarks:  # repère inutilisable : le passager reste sur place, jamais de silence
            step = {"step": "no_landmark"}
            await self._tool(course_id, "guide_passenger", step, "Repère inutilisable : rester sur place.")
        await self._tool(course_id, "guide_driver", step, "Consignes au chauffeur.")
        await self._trace.decision(course_id, AGENT, "guidance", f"chauffeur à {round(event.distance_m)} m : guidage lancé")

    async def _answer(self, course_id: str, choice_id: str | None, text: str | None) -> None:
        if self.toolbox.session(course_id) is None:
            await self._tool(course_id, "guide_passenger", {"step": "closed"}, "Guidage déjà terminé.")
            return
        if self.toolbox.silent(course_id):
            await self._trace.decision(course_id, AGENT, "silent", "alerte silencieuse : réponse non suivie d'effet")
            return
        verdict = choice_id if choice_id in ("lost", "found") else classify(text)
        if verdict == "found":
            await self._tool(course_id, "guide_passenger", {"step": "found"}, "Le passager a trouvé la voiture.")
            self.toolbox.finish(course_id)
            await self._trace.decision(course_id, AGENT, "done", "voiture trouvée : guidage terminé")
        elif verdict == "lost":
            await self._lost(course_id)
        else:
            await self._tool(course_id, "guide_passenger", {"step": "unclear"}, "Réponse non comprise.")

    async def _lost(self, course_id: str) -> None:
        """Escalade par règle : nouveau repère -> sonnerie -> le chauffeur vient à pied."""
        session = self.toolbox.session(course_id)
        if session is None:
            return
        session.lost += 1
        if session.lost == 1:
            others = await self._landmarks(course_id, tuple(session.used))
            if others:
                new = {"landmark_id": others[0]["id"]}
                await self._tool(course_id, "guide_passenger", {"step": "new_landmark", **new}, "Nouveau repère.")
                await self._tool(course_id, "guide_driver", {"step": "new_landmark", **new}, "Nouveau repère.")
                return
        refusal = self.toolbox.ring_refusal(course_id)
        if refusal is None:
            await self._tool(course_id, "guide_passenger", {"step": "ringing"}, "Prévenir avant de sonner.")
            rang = await self._tool(course_id, "ring_passenger_phone", {}, "Le chauffeur repère le passager à l'oreille.")
            result = rang.observation.get("result") if rang.ok else None
            if isinstance(result, Mapping) and result.get("sonnerie") == "faite":
                await self._tool(course_id, "guide_driver", {"step": "ringing"}, "Écouter la sonnerie.")
            else:
                await self._tool(course_id, "guide_driver", {"step": "go_to_passenger"}, "Sonnerie impossible : à pied.")
        elif refusal == "trop_tot":
            await self._tool(course_id, "guide_passenger", {"step": "wait"}, "Sonnerie trop rapprochée : patienter.")
        elif refusal == "plafond":
            await self._tool(course_id, "guide_driver", {"step": "go_to_passenger"}, "Sonneries épuisées : à pied.")
            await self._tool(course_id, "guide_passenger", {"step": "driver_coming"}, "Le chauffeur vient à pied.")
        else:
            await self._trace.decision(course_id, AGENT, "lost", f"passager perdu, pas de sonnerie ({refusal})")

    async def _landmarks(self, course_id: str, exclude: tuple[str, ...]) -> list[Mapping[str, Any]]:
        outcome = await self._tool(course_id, "nearby_landmarks", {"exclude": list(exclude)}, "Repères autour du passager.")
        result = outcome.observation.get("result") if outcome.ok else None
        return list(result.get("reperes", [])) if isinstance(result, Mapping) else []

    async def _tool(self, course_id: str, name: str, arguments: Mapping[str, Any], reason: str) -> ToolOutcome:
        self._calls += 1
        call = ToolCall(id=f"lm-rule-{self._calls}", name=name, arguments=dict(arguments))
        return await self._registry.execute(ToolContext(course_id, AGENT), call, reason=reason, speak_reason=False)
