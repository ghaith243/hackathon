"""Page de suivi de la démo : carte du trajet, décisions du gardien, escalade (lecture seule, RAFIK_DEMO=1 seulement).

Pour le jury : une page projetée sur grand écran montre ce que le serveur fait PENDANT que le téléphone parle au
passager : le véhicule sur la carte, la question du gardien, les minuteries d'escalade, le mode dégradé.

Comment : `RoomManager.add_tap` copie chaque message que le serveur envoie ; `DemoWatch` les transmet aux pages ouvertes
(WebSocket `/demo/watch/ws`). Aucune écriture, aucune commande : les boutons de scénario de la page appellent les
déclencheurs de démo qui existent déjà (`POST /demo/{course}/{scénario}`).

Sûreté et vie privée : liste blanche de types de messages (jamais le texte des demandes du passager), et la page
n'existe que si la démo est active, exactement comme les déclencheurs de démo (pas d'authentification : hackathon).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .protocol import Role

logger = logging.getLogger("rafik.demo.watch")

PAGE = Path(__file__).with_name("demo_watch.html")
MAX_QUEUE = 500  # une page lente perd des messages, elle ne ralentit jamais le serveur

# Ce que la page a le droit de voir. Jamais `user_request` (texte libre du passager) ni `contact_code`.
WATCHED_TYPES = frozenset(
    {
        "vehicle_position",
        "ride_state",
        "guardian_question",
        "trusted_alert",
        "escalation_update",
        "agent_trace",
        "spoken",
        "device_cue",
        "last_meter_guidance",
    }
)


class DemoWatch:
    def __init__(self) -> None:
        self._queues: dict[asyncio.Queue[dict[str, Any]], str] = {}  # file d'une page -> course suivie

    def subscribe(self, ride_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=MAX_QUEUE)
        self._queues[queue] = ride_id
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._queues.pop(queue, None)

    def publish(self, ride_id: str, role: Role | None, message: BaseModel) -> None:
        """Appelé par la salle (synchrone, jamais bloquant). `role` : destinataire, None = toute la salle."""
        wanted = [q for q, ride in self._queues.items() if ride == ride_id]
        if not wanted:
            return
        data = message.model_dump(mode="json", exclude_none=True)
        if data.get("type") not in WATCHED_TYPES:
            return
        event = {"ride_id": ride_id, "to": role.value if role is not None else "all", "message": data}
        for queue in wanted:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.info("page de suivi trop lente : message abandonné")

    @staticmethod
    def page() -> str:
        return PAGE.read_text(encoding="utf-8")
