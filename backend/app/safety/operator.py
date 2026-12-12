"""Canal vers l'opérateur humain (N4), A-08.

Le dernier maillon de la chaîne d'escalade est une PERSONNE (l'assistance). Le contrat WebSocket n'a pas de rôle
« opérateur » : l'opérateur consulte une file d'incidents par l'API HTTP (`GET /operator/incidents`) et les clôt
(`POST /operator/incidents/{ride_id}/close`). Ici, la file en mémoire et sa logique, sans HTTP ni LLM.

Un incident ne se ferme QUE par l'opérateur (ou par la remise à zéro de la démo) : jamais par l'IA.
Pas d'authentification dans ce prototype : hackathon uniquement. Si RAFIK_OPERATOR_TOKEN est défini, `main` exige
l'en-tête `X-Operator-Token` ; sinon l'API est ouverte (comme les déclencheurs de démo).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ..protocol import Place

logger = logging.getLogger("rafik.operator")

MAX_INCIDENTS = 500  # garde-fou mémoire : les plus anciens incidents CLOS sortent en premier


@dataclass
class Incident:
    ride_id: str
    level: str  # « alert » | « emergency »
    reason: str
    silent: bool
    mode: str  # « normal » | « degraded »
    position: Place | None
    opened_at: datetime
    updated_at: datetime
    status: str = "open"  # « open » | « closed »
    closed_by: str | None = None
    closed_at: datetime | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ride_id": self.ride_id,
            "level": self.level,
            "reason": self.reason,
            "silent": self.silent,
            "mode": self.mode,
            "position": None if self.position is None else self.position.model_dump(exclude_none=True),
            "opened_at": self.opened_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "status": self.status,
            "closed_by": self.closed_by,
            "closed_at": None if self.closed_at is None else self.closed_at.isoformat(),
            "notes": list(self.notes),
        }


class OperatorChannel:
    """File d'incidents en mémoire. Un seul incident OUVERT par course : une escalade plus grave met le même à jour."""

    def __init__(self, max_incidents: int = MAX_INCIDENTS) -> None:
        self._incidents: list[Incident] = []
        self._max = max_incidents

    def notify(
        self, ride_id: str, *, level: str, reason: str, silent: bool, mode: str, position: Place | None, at: datetime | None = None
    ) -> Incident:
        now = at or datetime.now(timezone.utc)
        current = self.current(ride_id)
        if current is not None:
            current.level, current.reason, current.mode, current.updated_at = level, reason, mode, now
            current.silent = current.silent or silent
            if position is not None:
                current.position = position
            return current
        incident = Incident(ride_id, level, reason, silent, mode, position, opened_at=now, updated_at=now)
        self._incidents.append(incident)
        logger.warning("incident ouvert pour l'opérateur ride=%s niveau=%s", ride_id, level)
        self._trim()
        return incident

    def current(self, ride_id: str) -> Incident | None:
        return next((i for i in reversed(self._incidents) if i.ride_id == ride_id and i.status == "open"), None)

    def incidents(self, *, open_only: bool = False) -> list[Incident]:
        return [i for i in self._incidents if not open_only or i.status == "open"]

    def close(self, ride_id: str, *, by: str = "operator", note: str | None = None) -> Incident | None:
        """Ferme l'incident ouvert de cette course. Retourne None s'il n'y en a pas."""
        incident = self.current(ride_id)
        if incident is None:
            return None
        incident.status, incident.closed_by, incident.closed_at = "closed", by, datetime.now(timezone.utc)
        if note:
            incident.notes.append(note[:300])
        logger.info("incident clos ride=%s par %s", ride_id, by)
        return incident

    def _trim(self) -> None:
        overflow = len(self._incidents) - self._max
        if overflow <= 0:
            return
        kept: list[Incident] = []
        for incident in self._incidents:
            if overflow > 0 and incident.status == "closed":
                overflow -= 1
                continue
            kept.append(incident)
        self._incidents = kept
