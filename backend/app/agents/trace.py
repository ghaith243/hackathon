"""Trace des agents : chaque étape (thought, action, observation) part en `agent_trace` vers la course.

C'est la vitrine de la démo (panneau de trace). Deux règles :
1. Le message est construit avec `AgentTrace` du contrat (app/protocol.py) : il est validé et tronqué
   aux limites du contrat (action ≤ 100, tool ≤ 100, result ≤ 500). Le contrat n'est pas modifié :
   la pensée passe par action="thought" et son texte dans `result`.
2. La trace ne bloque JAMAIS un agent : un envoi qui échoue est journalisé dans les logs, l'agent continue.
   La source de vérité reste le journal des décisions.

Vie privée, deux canaux :
- actions et observations -> toute la salle (passager, chauffeur, proche). Les champs de localisation
  et de contact y sont masqués ; le journal, côté serveur, garde les valeurs complètes ;
- pensées (texte libre du LLM, impossible à masquer de façon fiable) -> le PASSAGER SEUL, qui les entend
  à voix haute. Sans canal passager branché, la pensée n'est écrite qu'au journal (raison de la commande).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

from app.protocol import AgentTrace, dump, parse_server_message

from .journal import AgentName, to_jsonable, utc_now

logger = logging.getLogger("rafik.trace")

# (course_id, texte JSON). Salle : `hub.broadcast` de app/main.py. Passager : envoi au seul rôle
# "passenger" de la course (à ajouter au hub, côté A).
TraceSink = Callable[[str, str], Awaitable[None]]

MASK = "***"
# Une clé est masquée si l'UN de ses mots est dans cette liste (pickupLat, position_gps, Telephone_proche…).
# On compare des mots entiers, pas des sous-chaînes : « relation » ne contient pas le mot « lat ».
DEFAULT_MASKED_WORDS = frozenset(
    {
        "lat", "latitude", "lon", "lng", "long", "longitude", "coords", "coordonnees", "gps",
        "position", "pickup", "dropoff", "destination", "depart", "adresse", "address", "rue",
        "telephone", "tel", "phone", "numero", "mobile", "email", "mail",
    }
)
_WORD_SPLIT = re.compile(r"[^0-9a-zA-Z]+|(?<=[a-z0-9])(?=[A-Z])")
MAX_ACTION = 100
MAX_TOOL = 100
MAX_RESULT = 500


def role_sink(rooms: Any, role: Any) -> TraceSink:
    """Trace vers UN rôle de la course (ex. le proche seul, comme le superviseur de A). À utiliser pour le
    gardien : une alerte, et surtout une détresse silencieuse, ne doit jamais apparaître chez le chauffeur."""

    async def send(course_id: str, text: str) -> None:
        await rooms.send_to_role(course_id, role, parse_server_message(text))

    return send


class TraceEmitter:
    def __init__(
        self,
        sink: TraceSink | None,
        *,
        passenger_sink: TraceSink | None = None,
        masked_words: frozenset[str] = DEFAULT_MASKED_WORDS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sink = sink
        self._passenger_sink = passenger_sink
        self._masked_words = masked_words
        self._clock = clock

    async def thought(self, course_id: str, agent: AgentName, text: str) -> None:
        # Non masquée : c'est le passager lui-même qui l'entend (son adresse, sa course).
        await self._emit(course_id, agent=agent, action="thought", result=text, target=self._passenger_sink)

    async def action(self, course_id: str, agent: AgentName, tool: str, args: Mapping[str, Any]) -> None:
        await self._emit(course_id, agent=agent, action="tool_call", tool=tool, args=lambda: self.mask(args), target=self._sink)

    async def observation(
        self, course_id: str, agent: AgentName, tool: str, observation: Mapping[str, Any]
    ) -> None:
        def text() -> str:
            return json.dumps(self.mask(observation), ensure_ascii=False, allow_nan=False)

        await self._emit(course_id, agent=agent, action="observation", tool=tool, result=text, target=self._sink)

    async def decision(self, course_id: str, agent: AgentName, action: str, result: str) -> None:
        """Décision de routage ou de règle (orchestrateur, règle d'urgence) -> toute la salle.

        `result` doit être un texte écrit par le code (jamais le message du passager).
        """
        await self._emit(course_id, agent=agent, action=action, result=result, target=self._sink)

    def mask(self, value: Any) -> Any:
        """Copie en types JSON purs, avec les valeurs de localisation et de contact remplacées par ***."""
        return self._mask(to_jsonable(value))

    def _mask(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: MASK if self._is_private(k) else self._mask(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._mask(v) for v in value]
        return value

    def _is_private(self, key: str) -> bool:
        words = {w.lower() for w in _WORD_SPLIT.split(key) if w}
        return not words.isdisjoint(self._masked_words)

    async def _emit(
        self,
        course_id: str,
        *,
        agent: AgentName,
        action: str,
        tool: str | None = None,
        args: Callable[[], dict[str, Any]] | None = None,
        result: str | Callable[[], str] | None = None,
        target: TraceSink | None,
    ) -> None:
        """`args` / `result` peuvent être des fonctions : leur calcul se fait DANS le try.

        `target` est obligatoire : aucun message ne part vers la salle par défaut. None = rien n'est envoyé.
        """
        if target is None:
            return
        try:
            result_text = result() if callable(result) else result
            message = AgentTrace(
                agent=agent,
                action=_cut(action, MAX_ACTION),
                tool=_cut(tool, MAX_TOOL),
                args=(args() if args else None) or None,
                result=_cut(result_text, MAX_RESULT),
                ts=self._clock(),
            )
            await target(course_id, dump(message))
        except Exception as exc:  # la trace est un reflet : elle ne doit jamais casser un agent
            logger.warning("trace non envoyée (course %s, %s) : %s", course_id, action, type(exc).__name__)


def _cut(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"
