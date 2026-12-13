"""Assemblage de l'orchestrateur dans l'application (A) : le câblage, pas la logique.

L'orchestrateur (B, `agents/orchestrator.py`) route chaque entrée vers un agent. Ici on lui donne ce dont il a besoin :
- un LLM, choisi par `LLM_PROVIDER` (faux LLM par défaut : aucune clé, aucun réseau) ;
- des agents (« workers »). Par défaut les COQUILLES de B (`agents/shells.py`) : elles ont la même interface que les
  vrais agents, qui les remplaceront via `create_app(workers={...})` sans rien changer ici ni dans l'orchestrateur ;
- la trace : actions et décisions vers toute la salle, pensées vers le passager seul, urgences vers le PROCHE SEUL
  (une détresse est silencieuse : ni le passager ni le chauffeur ne la voient passer) ;
- le bus d'événements de A, auquel il s'abonne.

Règle d'or : la sûreté ne dépend PAS de cet assemblage. Le superviseur écoute le bus tout seul. Si un agent plante ou si
le LLM est en panne, l'orchestrateur le journalise et continue ; l'alerte et l'escalade ne passent jamais par un LLM.

Urgences : le garde de `main.py` (mots-clés du PASSAGER, bouton) et le superviseur traitent déjà les urgences. La règle
d'urgence de l'orchestrateur ne doit donc PAS escalader une deuxième fois :
- urgence venue du BUS (ex. `distress_received`) : déjà vue par le superviseur -> on ne fait que la tracer ;
- urgence venue d'un MESSAGE qui n'a pas été consommé avant (mot d'aide du chauffeur ou du proche) : on publie
  `distress_received`. Choix de sécurité assumé, repris de B : mieux vaut une fausse alerte qu'une alerte manquée.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from .agents.emergency import HELP_KEYWORDS, EmergencyRule, EmergencySignal
from .agents.llm.base import LLMClient
from .agents.llm.factory import LLMSettings, build_llm
from .agents.orchestrator import Orchestrator, Worker
from .agents.shells import build_shells
from .agents.trace import TraceEmitter, role_sink
from .core.events import DistressReceivedEvent, Event, EventBus
from .core.rooms import RoomManager
from .protocol import Role, parse_server_message

logger = logging.getLogger("rafik.assembly")

# Types de messages client que l'orchestrateur sait router (cf. MESSAGE_ROUTES). Les autres (positions, indices de
# choc, réglages…) ne lui sont JAMAIS envoyés : il les tracerait comme « ignorés » et ferait du bruit.
ORCHESTRATED_MESSAGE_TYPES = frozenset({"user_request", "ride_confirm", "passenger_answer"})


@dataclass
class Orchestration:
    orchestrator: Orchestrator
    llm: LLMClient
    workers: Mapping[str, Worker]
    detach: list = field(default_factory=list)  # désabonnements du bus


def _llm_from_environment() -> LLMClient:
    """LLM choisi par `LLM_PROVIDER`. Variable ABSENTE ou vide : faux LLM (aucune clé, aucun réseau), journalisé.

    Une configuration explicitement incomplète (ex. `gemini` sans `LLM_API_KEY`) échoue FORT au démarrage : jamais de
    bascule silencieuse vers le faux LLM quand quelqu'un a demandé un vrai fournisseur (règle de B, `llm/factory.py`)."""
    env = dict(os.environ)
    if not env.get("LLM_PROVIDER", "").strip():
        logger.warning("LLM_PROVIDER absent : faux LLM (aucune réponse réelle). Mettre LLM_PROVIDER=gemini dans .env pour la vraie IA.")
        env["LLM_PROVIDER"] = "fake"
    return build_llm(LLMSettings.from_env(env))


def build_orchestration(
    *,
    rooms: RoomManager,
    bus: EventBus,
    help_keywords: tuple[str, ...] = (),
    llm: LLMClient | None = None,
    workers: Mapping[str, Worker] | None = None,
) -> Orchestration:
    """Construit l'orchestrateur et l'abonne au bus. `workers` remplace les coquilles, agent par agent."""
    llm = llm if llm is not None else _llm_from_environment()

    async def room_sink(course_id: str, text: str) -> None:
        await rooms.broadcast(course_id, parse_server_message(text))

    trace = TraceEmitter(room_sink, passenger_sink=role_sink(rooms, Role.PASSENGER))
    alarm_trace = TraceEmitter(role_sink(rooms, Role.TRUSTED_CONTACT))  # le proche seul

    agents: dict[str, Worker] = dict(build_shells(llm, trace))
    agents.update(workers or {})

    async def on_emergency(signal: EmergencySignal) -> None:
        if not signal.source.startswith("message:"):
            return  # déjà sur le bus : le superviseur l'a vue, on ne la double pas
        last = rooms.last_position(signal.course_id)
        await bus.publish(
            DistressReceivedEvent(
                ride_id=signal.course_id,
                lat=None if last is None else last.lat,
                lon=None if last is None else last.lon,
            )
        )

    rule = EmergencyRule(frozenset(help_keywords) if help_keywords else HELP_KEYWORDS)
    orchestrator = Orchestrator(
        workers=agents, emergency=rule, on_emergency=on_emergency, trace=trace, alarm_trace=alarm_trace
    )
    detach = [orchestrator.attach(bus, Event)]
    logger.info("orchestrateur branché (agents : %s)", ", ".join(sorted(agents)))
    return Orchestration(orchestrator=orchestrator, llm=llm, workers=agents, detach=detach)
