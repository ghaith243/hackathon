"""Journal des décisions (pattern Command).

Chaque demande d'action d'un agent devient un objet `ToolCommand` immuable, créé AVANT l'exécution :
qui (agent), quoi (outil + arguments tels que demandés par le LLM), pourquoi (raison donnée), quand.
Le registre d'outils l'exécute (ou la refuse), puis inscrit une `JournalEntry` : la commande,
le statut, le résultat, l'autorisation utilisée et la durée.

Le journal ne fait qu'ajouter, jamais modifier. Il est la source de vérité ; la trace envoyée
aux téléphones n'en est qu'un reflet.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import UTC, datetime
from typing import Any, Literal

# Doit rester identique à AgentTrace.agent dans app/protocol.py (le contrat).
AgentName = Literal["emergency_rule", "orchestrator", "concierge", "guardian", "last_meter", "trusted_copilot"]

Status = Literal["ok", "invalid_args", "unknown_tool", "forbidden", "blocked", "failed", "timeout", "cancelled"]

DEFAULT_MAX_ENTRIES = 5000  # garde-fou mémoire : les plus anciennes entrées sortent en premier


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Authorization:
    """Feu vert pour un outil sensible. Fabriqué par du code déterministe, JAMAIS par le LLM.

    - confirmation : un humain a dit oui (ex. le passager a répondu à la question q-17) ;
    - rule : une règle de sûreté l'impose (ex. minuterie T3 écoulée sans réponse).

    Elle vaut pour UNE course, UN outil et UNE seule exécution (le registre la consomme) :
    un « oui » pour commander ne permet pas d'alerter l'assistance, ni de commander deux fois.
    """

    kind: Literal["confirmation", "rule"]
    course_id: str
    tool: str
    reference: str  # id de la proposition / question confirmée, ou nom de la règle
    by: str  # rôle qui a confirmé, ou "system" pour une règle
    at: datetime = field(default_factory=utc_now)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @classmethod
    def confirmation(cls, *, course_id: str, tool: str, by: str, reference: str) -> Authorization:
        return cls(kind="confirmation", course_id=course_id, tool=tool, reference=reference, by=by)

    @classmethod
    def rule(cls, *, course_id: str, tool: str, name: str) -> Authorization:
        return cls(kind="rule", course_id=course_id, tool=tool, reference=name, by="system")


@dataclass(frozen=True)
class ToolCommand:
    """La demande d'action, telle que l'agent l'a formulée."""

    course_id: str
    agent: AgentName
    tool: str
    arguments: Mapping[str, Any]
    reason: str | None
    call_id: str
    requested_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class JournalEntry:
    command: ToolCommand
    status: Status
    result: Mapping[str, Any]  # résultat de l'outil, ou description de l'erreur
    authorization: Authorization | None = None
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return _jsonable(self)


class DecisionJournal:
    """Journal en mémoire, en ajout seul. Exportable en JSON pour le panneau de trace et le jury."""

    def __init__(self, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        self._entries: deque[JournalEntry] = deque(maxlen=max_entries)

    def record(self, entry: JournalEntry) -> None:
        self._entries.append(entry)

    def entries(self, course_id: str | None = None) -> tuple[JournalEntry, ...]:
        return tuple(e for e in self._entries if course_id is None or e.command.course_id == course_id)

    def to_json(self, course_id: str | None = None) -> str:
        return json.dumps([e.to_dict() for e in self.entries(course_id)], ensure_ascii=False, allow_nan=False)


def to_jsonable(value: Any) -> Any:
    """Copie neuve, en types JSON purs : ne lève jamais (un objet inconnu devient du texte).

    Sert aussi d'instantané : ce qui est rangé au journal ne partage aucun objet avec l'appelant.
    """
    return _jsonable(value)


def _jsonable(value: Any, depth: int = 0) -> Any:
    if depth > 20:
        return "…"
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None  # NaN / infini : pas du JSON standard
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _jsonable(getattr(value, f.name), depth + 1) for f in fields(value)}
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v, depth + 1) for v in value]
    return str(value)
