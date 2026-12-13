"""Lien permanent entre un passager et son proche de confiance (A-14), établi UNE SEULE FOIS par un code court.

Principe : le passager (qui peut être aveugle) n'a pas à retransmettre un code à chaque course.
1. Une fois, il demande un code (`contact_code_request`) et le donne à son proche (voix, message…).
2. Le proche le saisit (`POST /pairing`) : le serveur crée un LIEN enregistré en base et lui remet un JETON durable,
   gardé sur son téléphone.
3. Ensuite, dès que le passager ouvre une course, l'application du proche le voit (`GET /links/active`) et la rejoint
   toute seule avec son jeton. Rien à saisir ni à envoyer.
4. Le passager peut retirer son proche à tout moment (`contact_revoke`), et le proche peut quitter le lien.

Identité sans comptes : chaque téléphone garde un identifiant fixe (`user_id` du `join` pour le passager, `contact_id`
du `POST /pairing` pour le proche). Limite assumée (prototype) : ces identifiants ne sont pas authentifiés ; ce n'est pas
de l'authentification forte, c'est de l'appariement de démo qui évite que n'importe qui rejoigne une course.

Sécurité (code déterministe, aucun LLM) :
- code à six chiffres, valable 15 minutes, répétable ou renouvelable par le passager ;
- on ne stocke que des empreintes SHA-256 (jamais le jeton en clair) ; le code, lui, n'est jamais écrit en base ;
- essais limités : `MAX_FAILURES` échecs par client sur `FAILURE_WINDOW_S`, puis refus (`rate_limited`), plus un plafond
  global contre les essais répartis. Code faux, expiré ou inconnu : même réponse (`invalid`) ;
- au plus `MAX_LINKS` proches par passager ; un proche qui se ré-apparie (même `contact_id`) remplace son ancien lien ;
- un jeton ne donne accès QU'AUX courses de SON passager, et seulement tant que le lien n'est pas retiré ;
- jetons comparés par empreinte, jamais journalisés.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from .store import LinkRecord, NullStore, Store

logger = logging.getLogger("rafik.pairing")

CODE_DIGITS = 6
CODE_TTL_S = 15 * 60
MAX_FAILURES = 5  # par client, sur FAILURE_WINDOW_S
FAILURE_WINDOW_S = 300
GLOBAL_MAX_FAILURES = 40  # tous clients confondus, sur GLOBAL_WINDOW_S (essais répartis sur plusieurs adresses)
GLOBAL_WINDOW_S = 60
MAX_LINKS = 3  # proches de confiance par passager

_CODE_RE = re.compile(rf"^\d{{{CODE_DIGITS}}}$")


class PairingError(Exception):
    """`invalid` : code faux, expiré ou inconnu (réponse unique, pour ne rien apprendre à un attaquant).
    `rate_limited` : trop d'essais ratés, réessayer plus tard."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class IssuedCode:
    code: str
    expires_in_s: int


@dataclass(frozen=True)
class Paired:
    link_id: str
    passenger_id: str
    token: str


@dataclass
class _Invite:
    code: str
    expires_at: datetime


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class PairingService:
    def __init__(
        self,
        store: Store | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
        ttl_s: int = CODE_TTL_S,
        generate: Callable[[], str] | None = None,
        is_active: Callable[[str], bool] = lambda ride_id: True,
    ) -> None:
        """`is_active(ride_id)` : le passager de cette course est-il connecté ? (fourni par `main.py`, via les salles)."""
        self._store: Store = store if store is not None else NullStore()
        self._clock = clock
        self._ttl = timedelta(seconds=ttl_s)
        self._generate = generate or (lambda: f"{secrets.randbelow(10**CODE_DIGITS):0{CODE_DIGITS}d}")
        self._is_active = is_active
        self._invites: dict[str, _Invite] = {}  # passager -> code en cours (en mémoire seulement)
        self._links: dict[str, LinkRecord] = {}  # link_id -> lien (les révoqués restent, pour l'historique)
        self._by_token: dict[str, str] = {}  # empreinte du jeton -> link_id (liens actifs seulement)
        self._owners: dict[str, str] = {}  # course -> passager (posé quand le passager rejoint la course)
        self._failures: dict[str, deque[datetime]] = {}
        self._global_failures: deque[datetime] = deque()

    # ------------------------------------------------------------------ persistance

    def restore(self) -> int:
        """Recharge les liens du `Store` : un proche déjà apparié le reste après un redémarrage."""
        try:
            records = self._store.load_links()
        except Exception as exc:  # noqa: BLE001
            logger.error("restauration des liens impossible (%s)", type(exc).__name__)
            return 0
        for rec in records:
            self._links[rec.link_id] = rec
            if rec.revoked_at is None:
                self._by_token[rec.token_hash] = rec.link_id
        return sum(1 for rec in records if rec.revoked_at is None)

    def _save(self, link: LinkRecord) -> None:
        self._links[link.link_id] = link
        self._store.save_link(link)

    # ------------------------------------------------------------------ côté passager

    def note_passenger(self, ride_id: str, passenger_id: str) -> None:
        """Le passager `passenger_id` a rejoint la course `ride_id` : ses proches liés peuvent la rejoindre."""
        self._owners[ride_id] = passenger_id

    def _live_invite(self, passenger_id: str) -> _Invite | None:
        invite = self._invites.get(passenger_id)
        if invite is not None and invite.expires_at <= self._clock():
            del self._invites[passenger_id]
            return None
        return invite

    def _code_in_use(self, code: str) -> bool:
        now = self._clock()
        return any(i.code == code and i.expires_at > now for i in self._invites.values())

    def issue(self, passenger_id: str, *, renew: bool = False) -> IssuedCode:
        """Code à donner au proche. Sans `renew`, répète le code encore valable."""
        now = self._clock()
        current = self._live_invite(passenger_id)
        if current is not None and not renew:
            return IssuedCode(current.code, max(1, int((current.expires_at - now).total_seconds())))
        for _ in range(50):  # deux passagers n'ont jamais le même code valable en même temps
            code = self._generate()
            if _CODE_RE.match(code) and not self._code_in_use(code):
                break
        else:
            raise RuntimeError("impossible de générer un code d'appariement")
        self._invites[passenger_id] = _Invite(code, now + self._ttl)
        logger.info("code d'appariement émis")  # jamais le code, ni l'identité
        return IssuedCode(code, int(self._ttl.total_seconds()))

    def links_of(self, passenger_id: str) -> list[LinkRecord]:
        return [l for l in self._links.values() if l.passenger_id == passenger_id and l.revoked_at is None]

    def revoke_all(self, passenger_id: str) -> int:
        """Le passager retire tous ses proches. Retourne combien de liens ont été coupés."""
        now = self._clock()
        count = 0
        for link in self.links_of(passenger_id):
            self._by_token.pop(link.token_hash, None)
            self._save(replace(link, revoked_at=now))
            count += 1
        self._invites.pop(passenger_id, None)  # un code encore valable ne doit pas rouvrir la porte
        if count:
            logger.info("proches retirés par le passager (%d lien(s))", count)
        return count

    # ------------------------------------------------------------------ côté proche

    def _check_rate(self, client: str) -> None:
        now = self._clock()
        window = now - timedelta(seconds=FAILURE_WINDOW_S)
        mine = self._failures.setdefault(client, deque())
        while mine and mine[0] < window:
            mine.popleft()
        glob_from = now - timedelta(seconds=GLOBAL_WINDOW_S)
        while self._global_failures and self._global_failures[0] < glob_from:
            self._global_failures.popleft()
        if len(mine) >= MAX_FAILURES or len(self._global_failures) >= GLOBAL_MAX_FAILURES:
            raise PairingError("rate_limited")

    def _fail(self, client: str) -> PairingError:
        now = self._clock()
        self._failures.setdefault(client, deque()).append(now)
        self._global_failures.append(now)
        return PairingError("invalid")

    def pair(self, code: str, client: str, contact_id: str, contact_name: str | None = None) -> Paired:
        """Échange le code du passager contre un jeton durable. `client` : de quoi limiter les essais (adresse IP)."""
        self._check_rate(client)
        code = code.strip().replace(" ", "")
        if not _CODE_RE.match(code):
            raise self._fail(client)
        now = self._clock()
        passenger_id: str | None = None
        for pid, invite in list(self._invites.items()):
            if invite.expires_at > now and hmac.compare_digest(invite.code, code):
                passenger_id = pid
        if passenger_id is None:
            raise self._fail(client)
        # Un proche qui se ré-apparie remplace son ancien lien ; au-delà de MAX_LINKS proches, le code est refusé.
        links = self.links_of(passenger_id)
        if len([l for l in links if l.contact_id != contact_id]) >= MAX_LINKS:
            raise self._fail(client)  # avant de toucher à quoi que ce soit : le lien existant du proche reste valable
        for old in [l for l in links if l.contact_id == contact_id]:
            self._by_token.pop(old.token_hash, None)
            self._save(replace(old, revoked_at=now))
        token = secrets.token_urlsafe(32)
        link = LinkRecord(
            link_id=secrets.token_hex(8),
            passenger_id=passenger_id,
            contact_id=contact_id,
            contact_name=(contact_name or None),
            token_hash=_token_hash(token),
            created_at=now,
            revoked_at=None,
        )
        self._save(link)
        self._by_token[link.token_hash] = link.link_id
        self._failures.pop(client, None)
        self._invites.pop(passenger_id, None)  # le code sert UNE fois : une autre personne ne peut pas le réutiliser
        logger.info("proche lié (lien %s)", link.link_id)
        return Paired(link.link_id, passenger_id, token)

    def authenticate(self, token: str | None) -> LinkRecord | None:
        """Le lien actif de ce jeton, ou None (jeton inconnu ou lien retiré)."""
        if not token:
            return None
        link_id = self._by_token.get(_token_hash(token))
        link = None if link_id is None else self._links.get(link_id)
        return link if link is not None and link.revoked_at is None else None

    def leave(self, token: str | None) -> bool:
        """Le proche quitte le lien. Retourne False si le jeton n'était déjà plus valable."""
        link = self.authenticate(token)
        if link is None:
            return False
        self._by_token.pop(link.token_hash, None)
        self._save(replace(link, revoked_at=self._clock()))
        return True

    def owned_rides(self, passenger_id: str) -> list[str]:
        return [ride for ride, owner in self._owners.items() if owner == passenger_id]

    def active_rides(self, token: str | None) -> list[str]:
        """Courses en cours de SON passager (celui du lien), que le proche peut rejoindre."""
        link = self.authenticate(token)
        if link is None:
            return []
        return [ride for ride, owner in self._owners.items() if owner == link.passenger_id and self._is_active(ride)]

    # ------------------------------------------------------------------ connexion WebSocket

    def verify(self, ride_id: str, token: str | None) -> bool:
        """Le proche a-t-il le droit de rejoindre CETTE course ? Oui si son lien est actif ET que la course est celle
        de son passager."""
        link = self.authenticate(token)
        return link is not None and self._owners.get(ride_id) == link.passenger_id
