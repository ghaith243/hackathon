"""Salle de contrôle de la démonstration (projetée en classe) : carte OpenStreetMap, agents, escalade, boutons.

Routes (montées seulement quand la démo est active, RAFIK_DEMO=1) :
- GET  /salle         → la page (agents/salle/index.html) ;
- GET  /salle/routes  → trajets rejoués par la démo (itinéraire prévu, détour, approche) et repères, en lecture ;
- GET  /salle/etat/{ride_id} → mode de sûreté (normal | degraded) et niveau d'alerte atteint (lecture seule) ;
- GET  /salle/ia      → {"on": bool} ;
- POST /salle/ia      → {"on": false} coupe l'IA (llm/switch.py), {"on": true} la rallume.

La page observe la course comme un client ordinaire (WebSocket /ws) : elle ne voit que ce que le serveur envoie
vraiment. Aucune donnée réelle : les trajets et repères de la démo sont fictifs (backend/app/geo/data).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from collections.abc import Callable
from typing import Any, Protocol

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict

from ..geo.replay import DATA_DIR
from .llm.switch import AI_SWITCH

PAGE = Path(__file__).parent / "salle" / "index.html"
ROUTE_FILES = {"planned": "route_normal.json", "deviated": "route_deviated.json", "approach": "route_approach.json"}
LANDMARKS_FILE = "landmarks.json"


class SafetyView(Protocol):
    """Ce que la salle lit du superviseur de sûreté (méthodes publiques, aucune écriture)."""

    def mode(self, ride_id: str) -> str: ...

    def level(self, ride_id: str) -> Any: ...


class AIState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


@lru_cache(maxsize=1)
def _demo_geometry() -> dict[str, Any]:
    routes = {
        key: json.loads((DATA_DIR / name).read_text(encoding="utf-8"))["points"] for key, name in ROUTE_FILES.items()
    }
    landmarks = json.loads((DATA_DIR / LANDMARKS_FILE).read_text(encoding="utf-8"))["landmarks"]
    return {
        **routes,
        "pickup": routes["planned"][0],
        "destination": routes["planned"][-1],
        "landmarks": [{"name": m["name"], "lat": m["lat"], "lon": m["lon"]} for m in landmarks],
    }


def demo_room_router(safety: Callable[[], SafetyView | None] = lambda: None) -> APIRouter:
    router = APIRouter()

    @router.get("/salle", response_class=HTMLResponse, include_in_schema=False)
    async def page() -> HTMLResponse:
        return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    @router.get("/salle/routes")
    async def routes() -> dict[str, Any]:
        return _demo_geometry()

    @router.get("/salle/etat/{ride_id}")
    async def safety_state(ride_id: str) -> dict[str, Any]:
        supervisor = safety()
        if supervisor is None:
            return {"mode": "degraded", "level": "none", "ai_on": AI_SWITCH.on}
        level = supervisor.level(ride_id)
        return {"mode": supervisor.mode(ride_id), "level": getattr(level, "label", str(level)), "ai_on": AI_SWITCH.on}

    @router.get("/salle/ia")
    async def ai_state() -> AIState:
        return AIState(on=AI_SWITCH.on)

    @router.post("/salle/ia")
    async def set_ai(state: AIState) -> AIState:
        AI_SWITCH.set(state.on)
        return AIState(on=AI_SWITCH.on)

    return router
