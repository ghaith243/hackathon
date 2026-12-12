"""Contrôle du partage avec le proche de confiance (A-13) : le passager garde la main sur ce que son proche voit.

Le passager choisit (message `share_settings`) :
  - `always`     : le proche suit le trajet (position, état de la course, alertes) ;
  - `alert_only` : il ne reçoit RIEN tant qu'aucune alerte n'est ouverte ; dès qu'une escalade est lancée, il reçoit
                   tout ce qui concerne la course (dont la position) ;
  - `never`      : il ne reçoit rien du tout, même en cas d'alerte. Le superviseur ne peut alors plus joindre le
                   proche : l'escalade passe du chauffeur (N2) directement à l'opérateur humain (N4).
`share_position = False` retire en plus la position du véhicule, même quand le partage est ouvert.

Seuls `joined` et `error` (messages de connexion, sans donnée de course) passent toujours.
Chaque message destiné au proche passe par `allows` : `RoomManager` appelle ce filtre pour toute livraison à un
téléphone « proche », y compris la reprise après reconnexion. Code déterministe, aucun LLM. Le réglage par défaut
est `alert_only` (à confirmer avec l'équipe ; surchargeable : `config/safety.json`, RAFIK_SHARE_DEFAULT).
Chaque changement de réglage est inscrit dans l'historique (`history`) et dans les journaux (jamais la position).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from .store import NullStore, ShareChangeRecord, ShareRecord, Store
from ..protocol import ErrorMessage, Joined, Position, Role, VehiclePosition

logger = logging.getLogger("rafik.sharing")


class ShareMode(StrEnum):
    ALWAYS = "always"
    ALERT_ONLY = "alert_only"
    NEVER = "never"


@dataclass(frozen=True)
class ShareSettings:
    mode: ShareMode = ShareMode.ALERT_ONLY
    share_position: bool = True


@dataclass(frozen=True)
class ShareChange:
    ride_id: str
    before: ShareSettings
    after: ShareSettings
    by: str
    at: datetime


ChangeListener = Callable[[ShareChange], None]


@dataclass
class _RideSharing:
    settings: ShareSettings | None = None  # None : réglage par défaut
    incident_open: bool = False


class SharingPolicy:
    def __init__(
        self,
        default: ShareSettings | None = None,
        *,
        on_change: ChangeListener | None = None,
        store: Store | None = None,
    ) -> None:
        self.default = default or ShareSettings()
        self._on_change = on_change
        self._store: Store = store if store is not None else NullStore()
        self._rides: dict[str, _RideSharing] = {}
        self._history: list[ShareChange] = []

    def restore(self) -> int:
        """Recharge les réglages explicites des passagers au démarrage (le choix « never » doit survivre à un
        redémarrage : la vie privée ne revient pas au défaut par accident). Retourne le nombre de réglages repris.
        Les incidents ouverts ne sont pas ici : `create_app` les rouvre à partir du canal opérateur."""
        try:
            records = self._store.load_shares()
        except Exception as exc:  # noqa: BLE001
            logger.error("restauration des réglages de partage impossible (%s) : réglage par défaut", type(exc).__name__)
            return 0
        count = 0
        for rec in records:
            try:
                settings = ShareSettings(mode=ShareMode(rec.mode), share_position=rec.share_position)
            except ValueError:
                logger.error("réglage de partage illisible ignoré (ride=%s)", rec.ride_id)
                continue
            self._rides.setdefault(rec.ride_id, _RideSharing()).settings = settings
            count += 1
        return count

    # ------------------------------------------------------------------ réglage

    def settings(self, ride_id: str) -> ShareSettings:
        state = self._rides.get(ride_id)
        return self.default if state is None or state.settings is None else state.settings

    def set(self, ride_id: str, settings: ShareSettings, *, by: str = "passenger") -> ShareChange | None:
        """Applique le réglage et l'inscrit au journal. Retourne None si rien ne change."""
        before = self.settings(ride_id)
        if before == settings:
            return None
        self._rides.setdefault(ride_id, _RideSharing()).settings = settings
        change = ShareChange(ride_id, before, settings, by, datetime.now(timezone.utc))
        self._history.append(change)
        logger.info("partage ride=%s %s -> %s (par %s)", ride_id, before.mode.value, settings.mode.value, by)
        try:
            self._store.save_share(
                ShareRecord(ride_id, settings.mode.value, settings.share_position, change.at),
                ShareChangeRecord(ride_id, before.mode.value, settings.mode.value, by, change.at),
            )
        except Exception:  # noqa: BLE001 — le réglage est appliqué même si la base est coupée
            logger.exception("persistance du réglage de partage en échec (ride=%s)", ride_id)
        if self._on_change is not None:
            try:
                self._on_change(change)
            except Exception:  # noqa: BLE001 — le réglage est appliqué même si l'écoute du journal échoue
                logger.exception("écouteur du changement de partage en échec (ride=%s)", ride_id)
        return change

    def history(self, ride_id: str | None = None) -> list[ShareChange]:
        return [c for c in self._history if ride_id is None or c.ride_id == ride_id]

    # ------------------------------------------------------------------ incident

    def open_incident(self, ride_id: str) -> None:
        """Le superviseur a lancé une escalade : `alert_only` ouvre le partage."""
        self._rides.setdefault(ride_id, _RideSharing()).incident_open = True

    def close_incident(self, ride_id: str) -> None:
        state = self._rides.get(ride_id)
        if state is not None:
            state.incident_open = False

    def incident_open(self, ride_id: str) -> bool:
        state = self._rides.get(ride_id)
        return state is not None and state.incident_open

    def forget(self, ride_id: str) -> None:
        """Remise à zéro de la course (démo) : retour au réglage par défaut, sans incident."""
        had = self._rides.pop(ride_id, None)
        if had is not None and had.settings is not None:  # le retour au défaut doit survivre au redémarrage
            try:
                self._store.save_share(
                    ShareRecord(ride_id, self.default.mode.value, self.default.share_position, datetime.now(timezone.utc))
                )
            except Exception:  # noqa: BLE001
                logger.exception("persistance de la remise à zéro du partage en échec (ride=%s)", ride_id)

    # ------------------------------------------------------------------ filtre

    def contact_can_receive_alerts(self, ride_id: str) -> bool:
        """Le superviseur peut-il joindre le proche ? Non si le passager a choisi `never`."""
        return self.settings(ride_id).mode is not ShareMode.NEVER

    def allows(self, ride_id: str, role: Role, message: BaseModel | Any) -> bool:
        """Ce message peut-il être livré à ce rôle ? Ne filtre QUE le proche de confiance."""
        if role is not Role.TRUSTED_CONTACT:
            return True
        if isinstance(message, (Joined, ErrorMessage)):
            return True  # accusé de connexion et erreurs de protocole : aucune donnée de la course, jamais retenus
        settings = self.settings(ride_id)
        if settings.mode is ShareMode.NEVER:
            return False
        if settings.mode is ShareMode.ALERT_ONLY and not self.incident_open(ride_id):
            return False
        if isinstance(message, (VehiclePosition, Position)) and not settings.share_position:
            return False
        return True
