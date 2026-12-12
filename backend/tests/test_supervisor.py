"""Tests du superviseur de sûreté : bus → matrice → question au passager → escalade → alerte au proche.

Lancer depuis backend/ :  python -m pytest tests/test_supervisor.py
Les minuteries (délai de réponse du passager, vérification d'arrêt, délais d'escalade) sont fausses et pilotées
par le test : aucun test n'attend réellement, sauf les cas d'avis du gardien (quelques centièmes de seconde).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.alerts import AlertFacts, Decision, DestinationTrend, Level, PassengerResponse
from app.core.escalation import EscalationRun, Link
from app.core.events import (
    DestinationMovingAwayEvent,
    DistressReceivedEvent,
    DriverDeclaredEvent,
    EventBus,
    PassengerAnsweredEvent,
    ProlongedStopEvent,
    RouteDeviationEvent,
    ShockSuspectedEvent,
)
from app.core.ride import RideRegistry
from app.core.rooms import Connection, RoomManager
from app.core.sharing import ShareMode, ShareSettings, SharingPolicy
from app.geo.demo import DemoOptions
from app.main import create_app, events_for_message
from app.protocol import PassengerAnswer, Place, RideState, Role, VehiclePosition
from app.safety.operator import OperatorChannel
from app.safety.supervisor import (
    QUESTION_TEXT,
    Advice,
    GuardianAdvisor,
    NotDeliverable,
    SafetySupervisor,
    SupervisorConfig,
)

TS = datetime(2026, 12, 13, 9, 41, 7, tzinfo=timezone.utc)
RIDE = "r1"


# --------------------------------------------------------------------------- #
# Outils
# --------------------------------------------------------------------------- #


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))

    return wrapper


class Sock:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(json.loads(data))


class FakeSleep:
    """Minuteries pilotées : chaque `sleep(d)` attend que le test appelle `fire(d)`."""

    def __init__(self) -> None:
        self.pending: list[tuple[float, asyncio.Event]] = []
        self.requested: list[float] = []

    async def __call__(self, seconds: float) -> None:
        event = asyncio.Event()
        self.requested.append(seconds)
        entry = (seconds, event)
        self.pending.append(entry)
        try:
            await event.wait()
        finally:  # minuterie annulée par le superviseur : elle n'est plus en attente
            if entry in self.pending:
                self.pending.remove(entry)

    def fire(self, seconds: float) -> bool:
        for i, (s, event) in enumerate(self.pending):
            if s == seconds:
                event.set()
                del self.pending[i]
                return True
        return False


class GatedWaiter:
    """Délais d'escalade : le temps ne passe que si le test ouvre `gate` ; un acquittement ou `accelerate` réveille."""

    def __init__(self, *, instant: bool = False) -> None:
        self.gate = asyncio.Event()
        self.calls: list[float] = []
        self.instant = instant

    async def __call__(self, events, timeout: float) -> None:
        self.calls.append(timeout)
        if self.instant:
            return
        tasks = [asyncio.ensure_future(e.wait()) for e in [*events, self.gate]]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()


async def settle(turns: int = 60) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


class Env:
    def __init__(
        self,
        *,
        advisor: GuardianAdvisor | None = None,
        config: SupervisorConfig | None = None,
        instant: bool = True,
        sharing: SharingPolicy | None = None,
        operator: OperatorChannel | None = None,
    ):
        self.bus = EventBus()
        self.sharing = sharing
        self.operator = operator
        self.rooms = RoomManager()
        self.rides = RideRegistry(self.rooms, publish=self.bus.publish)
        self.sleep = FakeSleep()
        self.waiter = GatedWaiter(instant=instant)
        self.sup = SafetySupervisor(
            self.bus, self.rooms, self.rides, config=config, advisor=advisor, sleep=self.sleep, waiter=self.waiter,
            sharing=sharing, operator=operator,
        )
        if sharing is not None:
            self.rooms.set_outbound_filter(lambda ride_id, role, message: sharing.allows(ride_id, role, message))
        self.sup.start()
        self.socks = {role: Sock() for role in Role}
        for role, sock in self.socks.items():
            self.rooms.join(Connection(ws=sock, ride_id=RIDE, role=role))

    def types(self, role: Role) -> list[str]:
        return [m["type"] for m in self.socks[role].sent]

    def disconnect(self, role: Role) -> None:
        """Le téléphone de ce rôle n'est plus dans la salle (hors ligne)."""
        for conn in self.rooms.connections(RIDE, role):
            self.rooms.leave(conn)

    def of(self, role: Role, type_: str) -> list[dict]:
        return [m for m in self.socks[role].sent if m["type"] == type_]

    def traces(self) -> list[dict]:
        return self.of(Role.TRUSTED_CONTACT, "agent_trace")

    async def emit(self, event) -> None:
        await self.bus.publish(event)
        await self.bus.drain()
        await settle()

    async def make_ride_in_progress(self) -> None:
        self.rides.create(RIDE, passenger_id="p", destination=Place(lat=36.85, lon=10.22), price_millimes=9000)
        await self.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d1")
        for state in (RideState.DRIVER_EN_ROUTE, RideState.DRIVER_ARRIVED, RideState.PICKED_UP, RideState.IN_PROGRESS):
            await self.rides.transition(RIDE, state)
        await self.bus.drain()
        for sock in self.socks.values():
            sock.sent.clear()

    async def vehicle(self, speed: float | None, lat: float = 36.81) -> None:
        await self.rooms.broadcast(RIDE, VehiclePosition(lat=lat, lon=10.19, speed_mps=speed, ts=TS))
        for sock in self.socks.values():
            sock.sent.clear()


def deviation(**kw) -> RouteDeviationEvent:
    return RouteDeviationEvent(ride_id=RIDE, lat=36.82, lon=10.2, distance_m=350.0, **kw)


def moving_away() -> DestinationMovingAwayEvent:
    return DestinationMovingAwayEvent(ride_id=RIDE, lat=36.83, lon=10.21, distance_to_destination_m=900.0, delta_m=120.0, consecutive_positions=5)


def shock() -> ShockSuspectedEvent:
    return ShockSuspectedEvent(ride_id=RIDE, magnitude_g=4.7)


def breakdown() -> DriverDeclaredEvent:
    return DriverDeclaredEvent(ride_id=RIDE, kind="breakdown", details="Panne")


def answer(choice: str | None, question_id: str, text: str | None = None) -> PassengerAnsweredEvent:
    return PassengerAnsweredEvent(ride_id=RIDE, question_id=question_id, choice_id=choice, text=text)


def question_id(env: Env) -> str:
    return env.of(Role.PASSENGER, "guardian_question")[-1]["question_id"]


# --------------------------------------------------------------------------- #
# Niveau « watch » : on interroge le passager, on ne dérange personne d'autre
# --------------------------------------------------------------------------- #


@async_test
async def test_deviation_asks_the_passenger_and_nobody_else():
    env = Env()
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["trigger"] == "route_deviation"
    assert q["text"] == QUESTION_TEXT["route_deviation"]
    assert [c["id"] for c in q["choices"]] == ["ok", "help"]
    assert q["timeout_s"] == 20  # T1
    assert env.types(Role.DRIVER) == []  # le chauffeur ne reçoit rien
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []  # pas d'alerte au proche à ce niveau
    assert env.sup.level(RIDE) is Level.WATCH


@async_test
async def test_question_is_not_asked_twice_for_the_same_episode():
    env = Env()
    await env.emit(deviation())
    await env.emit(deviation())
    await env.emit(DriverDeclaredEvent(ride_id=RIDE, kind="traffic"))
    assert len(env.of(Role.PASSENGER, "guardian_question")) == 1


@pytest.mark.parametrize(
    ("event", "trigger"),
    [
        (ProlongedStopEvent(ride_id=RIDE, lat=36.8, lon=10.1, stopped_for_s=200.0), "unexpected_stop"),
        (breakdown(), "breakdown"),
    ],
)
@async_test
async def test_each_watch_situation_asks_with_its_own_trigger(event, trigger):
    env = Env()
    await env.emit(event)
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert (q["trigger"], q["text"]) == (trigger, QUESTION_TEXT[trigger])
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


@async_test
async def test_info_level_asks_nobody():
    env = Env()
    await env.emit(DriverDeclaredEvent(ride_id=RIDE, kind="traffic"))
    assert env.sup.level(RIDE) is Level.INFO
    assert env.of(Role.PASSENGER, "guardian_question") == []
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


# --------------------------------------------------------------------------- #
# Réponse du passager
# --------------------------------------------------------------------------- #


@async_test
async def test_ok_answer_keeps_the_level_and_disarms_the_silence_timer():
    env = Env()
    await env.emit(deviation())
    qid = question_id(env)
    await env.emit(answer("ok", qid))
    assert env.sup.facts(RIDE).passenger is PassengerResponse.OK
    assert env.sup.level(RIDE) is Level.WATCH  # le niveau ne redescend jamais
    assert env.sleep.pending == []  # le délai de réponse est annulé : pas de « sans réponse » plus tard
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


@async_test
async def test_help_answer_raises_to_alert_and_warns_the_contact():
    env = Env()
    await env.emit(deviation())
    await env.emit(answer("help", question_id(env)))
    assert env.sup.level(RIDE) is Level.ALERT
    (alert,) = env.of(Role.TRUSTED_CONTACT, "trusted_alert")
    assert alert["level"] == "warning"
    assert "demande de l'aide" in alert["text"]


@async_test
async def test_silence_raises_one_level_after_t1():
    env = Env()
    await env.emit(deviation())
    assert env.sleep.requested == [20.0]  # T1
    assert env.sleep.fire(20.0)
    await settle()
    assert env.sup.facts(RIDE).passenger is PassengerResponse.NO_RESPONSE
    assert env.sup.level(RIDE) is Level.ALERT
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_answer_to_an_old_question_is_ignored():
    env = Env()
    await env.emit(deviation())
    await env.emit(answer("ok", "q-0-99"))
    assert env.sup.facts(RIDE).passenger is PassengerResponse.NOT_ASKED
    assert len(env.sleep.pending) == 1  # le délai court toujours


@async_test
async def test_answer_without_any_question_is_ignored():
    env = Env()
    await env.emit(answer("help", "q-0-1"))
    assert env.sup.level(RIDE) is Level.NONE


@async_test
async def test_free_text_answer_changes_nothing_not_even_the_timer():
    env = Env()
    await env.emit(deviation())
    await env.emit(answer(None, question_id(env), text="tout va bien je crois"))
    assert env.sup.facts(RIDE).passenger is PassengerResponse.NOT_ASKED
    assert len(env.sleep.pending) == 1  # la parole libre n'abaisse ni ne retarde rien
    env.sleep.fire(20.0)
    await settle()
    assert env.sup.level(RIDE) is Level.ALERT


@async_test
async def test_unknown_choice_id_is_ignored():
    env = Env()
    await env.emit(deviation())
    await env.emit(answer("peut-etre", question_id(env)))
    assert env.sup.facts(RIDE).passenger is PassengerResponse.NOT_ASKED


# --------------------------------------------------------------------------- #
# Alerte et urgence : l'escalade et le proche
# --------------------------------------------------------------------------- #


@async_test
async def test_moving_away_warns_the_contact_with_position_and_reason():
    env = Env()
    await env.emit(deviation())
    await env.emit(moving_away())
    (alert,) = env.of(Role.TRUSTED_CONTACT, "trusted_alert")
    assert alert["level"] == "warning"
    assert alert["text"].startswith("Alerte : la voiture s'éloigne de la destination")
    assert alert["text"].endswith("Dernière position connue ci-jointe.")
    assert alert["position"] == {"lat": 36.83, "lon": 10.21}
    assert env.sup.level(RIDE) is Level.ALERT


@async_test
async def test_moving_away_does_not_ask_the_passenger_a_second_question():
    env = Env()
    await env.emit(deviation())
    await env.emit(moving_away())
    assert len(env.of(Role.PASSENGER, "guardian_question")) == 1


@async_test
async def test_moving_away_alone_asks_the_passenger_through_the_chain():
    env = Env()
    await env.emit(moving_away())  # pas d'écart vu avant : la question vient de la chaîne d'escalade
    assert len(env.of(Role.PASSENGER, "guardian_question")) == 1
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_shock_is_an_immediate_critical_alert():
    env = Env()
    await env.vehicle(8.0, lat=36.8101)
    await env.emit(shock())
    (alert,) = env.of(Role.TRUSTED_CONTACT, "trusted_alert")
    assert alert["level"] == "critical"
    assert "choc" in alert["text"]
    assert alert["position"]["lat"] == pytest.approx(36.8101)  # position du véhicule, le choc n'en porte pas
    assert env.waiter.calls == []  # urgence : personne n'est attendu
    assert env.sup.level(RIDE) is Level.EMERGENCY
    (q,) = env.of(Role.PASSENGER, "guardian_question")  # et le passager est interrogé, avec le bon déclencheur
    assert (q["trigger"], q["text"]) == ("impact", QUESTION_TEXT["impact"])


@async_test
async def test_without_operator_channel_the_last_link_is_reported_as_not_deliverable_never_as_notified():
    env = Env()  # chauffeur connecté, mais aucun canal opérateur branché
    await env.emit(shock())
    (run,) = env.sup.runs(RIDE)
    outcome = await run.result()
    assert outcome.notified == (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT)
    assert outcome.failed == (Link.OPERATOR,)
    results = {t["tool"]: t["result"] for t in env.traces() if t["action"] == "notify"}
    assert results["operator"].startswith("non livrable")
    assert results["driver"] == "envoyé" and results["trusted_contact"] == "envoyé"
    assert env.types(Role.DRIVER) == ["escalation_update"]  # le chauffeur est prévenu par le contrat


@async_test
async def test_an_offline_driver_is_reported_as_not_deliverable_never_as_notified():
    env = Env()
    env.disconnect(Role.DRIVER)
    await env.emit(shock())
    (run,) = env.sup.runs(RIDE)
    outcome = await run.result()
    assert Link.DRIVER in outcome.failed and Link.DRIVER not in outcome.notified
    results = {t["tool"]: t["result"] for t in env.traces() if t["action"] == "notify"}
    assert results["driver"].startswith("non livrable")


@async_test
async def test_a_driver_that_cannot_be_reached_does_not_delay_the_chain():
    env = Env(instant=False)  # le temps ne passe pas : si le chauffeur était attendu, le proche ne serait jamais prévenu
    env.disconnect(Role.DRIVER)
    await env.emit(deviation())
    env.sleep.fire(20.0)
    await settle()  # silence → alerte non verrouillée : passager sauté, chauffeur injoignable, proche prévenu
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_same_level_does_not_notify_twice():
    env = Env()
    await env.emit(moving_away())
    await env.emit(moving_away())
    await env.emit(deviation())
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_a_higher_level_notifies_again_with_a_critical_alert():
    env = Env()
    await env.emit(moving_away())
    await env.emit(shock())
    levels = [a["level"] for a in env.of(Role.TRUSTED_CONTACT, "trusted_alert")]
    assert levels == ["warning", "critical"]


@async_test
async def test_ok_answer_cannot_close_a_locked_situation():
    env = Env(instant=False)
    await env.emit(deviation())
    await env.emit(moving_away())
    await env.emit(answer("ok", question_id(env)))
    run = env.sup.runs(RIDE)[0]
    assert Link.PASSENGER in run.acknowledged  # enregistré…
    env.waiter.gate.set()
    outcome = await run.result()
    assert outcome.handled_by is not Link.PASSENGER  # …mais il ne clôt rien : le proche et l'opérateur restent prévenus
    assert Link.TRUSTED_CONTACT in outcome.notified
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_alert_reaches_the_contact_even_without_any_connection_and_is_replayed():
    env = Env()
    for conn in list(env.rooms.connections(RIDE, Role.TRUSTED_CONTACT)):
        env.rooms.leave(conn)
    await env.emit(shock())
    replay = env.rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT)
    assert [m.type for m in replay] == ["trusted_alert"]  # A-10 : le proche l'aura à sa reconnexion


# --------------------------------------------------------------------------- #
# Alerte silencieuse
# --------------------------------------------------------------------------- #


@async_test
async def test_silent_distress_tells_only_the_contact():
    env = Env()
    await env.emit(DistressReceivedEvent(ride_id=RIDE, lat=36.8, lon=10.1))
    assert env.sup.level(RIDE) is Level.EMERGENCY
    assert env.types(Role.PASSENGER) == []
    assert env.types(Role.DRIVER) == []
    (alert,) = env.of(Role.TRUSTED_CONTACT, "trusted_alert")
    assert alert["level"] == "critical"
    assert "détresse silencieux" in alert["text"]


# --------------------------------------------------------------------------- #
# Panne et remplacement
# --------------------------------------------------------------------------- #


@async_test
async def test_breakdown_with_a_stopped_car_requests_a_replacement():
    env = Env()
    await env.make_ride_in_progress()
    await env.vehicle(0.0)
    await env.emit(breakdown())
    assert env.rides.get(RIDE).state is RideState.REPLACEMENT_PENDING
    last = env.rides.last_change(RIDE)
    assert (last.state, last.reason) == (RideState.REPLACEMENT_PENDING, "driver_breakdown")
    assert "replacement_pending" in [m["state"] for m in env.of(Role.PASSENGER, "ride_state")]
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []  # niveau watch : le proche n'est pas dérangé


@async_test
async def test_breakdown_while_moving_waits_for_the_stop_check_then_requests_replacement():
    env = Env()
    await env.make_ride_in_progress()
    await env.vehicle(10.0)  # la voiture roule encore à l'instant de la déclaration
    await env.emit(breakdown())
    assert env.rides.get(RIDE).state is RideState.IN_PROGRESS
    assert env.sleep.requested.count(2.0) == 1  # vérification d'arrêt armée
    await env.vehicle(0.0)  # la voiture s'est arrêtée
    env.sleep.fire(2.0)
    await settle()
    assert env.rides.get(RIDE).state is RideState.REPLACEMENT_PENDING


@async_test
async def test_breakdown_while_the_car_keeps_moving_never_requests_a_replacement():
    env = Env()
    await env.make_ride_in_progress()
    await env.vehicle(10.0)
    await env.emit(breakdown())
    env.sleep.fire(2.0)
    await settle()
    assert env.rides.get(RIDE).state is RideState.IN_PROGRESS


@async_test
async def test_replacement_is_requested_only_once():
    env = Env()
    await env.make_ride_in_progress()
    await env.vehicle(0.0)
    await env.emit(breakdown())
    await env.emit(breakdown())
    await env.emit(ProlongedStopEvent(ride_id=RIDE, lat=36.8, lon=10.1, stopped_for_s=200.0))
    states = [m["state"] for m in env.of(Role.PASSENGER, "ride_state")]
    assert states.count("replacement_pending") == 1


@async_test
async def test_replacement_on_an_unknown_ride_does_not_break_the_supervisor():
    env = Env()  # aucune course enregistrée
    await env.vehicle(0.0)
    await env.emit(breakdown())
    assert len(env.of(Role.PASSENGER, "guardian_question")) == 1  # la question part quand même


# --------------------------------------------------------------------------- #
# Remise à zéro (démo) : rien de périmé ne part
# --------------------------------------------------------------------------- #


@async_test
async def test_reset_forgets_facts_and_disarms_timers():
    env = Env()
    await env.make_ride_in_progress()
    await env.emit(deviation())
    assert env.sleep.pending
    await env.rides.reset(RIDE, reason="demo_reset")
    await env.bus.drain()
    await settle()
    assert env.sup.level(RIDE) is Level.NONE
    assert env.sup.facts(RIDE) == AlertFacts()
    assert env.sleep.pending == []  # la minuterie de l'ancien épisode est annulée, pas seulement ignorée
    env.sleep.fire(20.0)  # l'ancien délai ne doit plus rien faire (ni le réveiller, ni lever d'alerte)
    await settle()
    assert env.sup.level(RIDE) is Level.NONE


@async_test
async def test_notifications_of_an_escalation_started_before_a_reset_are_dropped():
    env = Env(instant=False)  # l'escalade attend : le proche (délai 60 s) est prévenu, puis l'opérateur ensuite
    env.disconnect(Role.DRIVER)  # chauffeur hors ligne : la chaîne va tout de suite au proche
    await env.make_ride_in_progress()
    await env.emit(deviation())
    env.sleep.fire(20.0)  # silence → alerte non verrouillée → proche prévenu puis attente de T3
    await settle()
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1
    await env.rides.reset(RIDE, reason="demo_reset")
    await env.bus.drain()
    for sock in env.socks.values():
        sock.sent.clear()
    env.waiter.gate.set()  # T3 écoulé : l'ancienne escalade passe à l'opérateur…
    await settle()
    assert env.traces() == []  # …mais sa notification est ignorée : aucune trace, rien d'envoyé
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


@async_test
async def test_after_a_reset_a_new_episode_works_normally():
    env = Env()
    await env.make_ride_in_progress()
    await env.emit(shock())
    await env.rides.reset(RIDE)
    await env.bus.drain()
    await settle()
    for sock in env.socks.values():
        sock.sent.clear()
    await env.emit(shock())
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1
    assert env.sup.level(RIDE) is Level.EMERGENCY


@async_test
async def test_arrival_does_not_stop_a_running_alert():
    env = Env(instant=False)
    await env.make_ride_in_progress()
    await env.emit(shock())
    await env.rides.transition(RIDE, RideState.ARRIVED)
    await env.bus.drain()
    await settle()
    assert env.sup.level(RIDE) is Level.EMERGENCY  # l'arrivée n'efface pas l'alerte
    await env.emit(DestinationMovingAwayEvent(ride_id=RIDE, lat=1, lon=1, distance_to_destination_m=1, delta_m=1))
    assert env.sup.level(RIDE) is Level.EMERGENCY


# --------------------------------------------------------------------------- #
# Confidentialité et trace
# --------------------------------------------------------------------------- #


@async_test
async def test_trace_goes_to_the_contact_only_and_explains_the_decision():
    env = Env()
    await env.emit(deviation())
    await env.emit(moving_away())
    assert env.of(Role.PASSENGER, "agent_trace") == [] and env.of(Role.DRIVER, "agent_trace") == []
    decisions = [t for t in env.traces() if t["action"] == "decision"]
    assert [d["args"]["level"] for d in decisions] == ["watch", "alert"]
    assert decisions[1]["agent"] == "emergency_rule"
    assert decisions[1]["result"].startswith("Alerte : la voiture s'éloigne")
    assert "moving_away" in decisions[1]["args"]["rules"]


@async_test
async def test_driver_never_receives_anything_on_a_silent_distress():
    env = Env()
    await env.emit(DistressReceivedEvent(ride_id=RIDE))
    assert env.types(Role.DRIVER) == []  # le chauffeur ne doit pas apprendre qu'une alerte silencieuse a été lancée
    assert env.types(Role.PASSENGER) == []


@async_test
async def test_driver_only_receives_escalation_updates():
    env = Env()
    for event in (deviation(), moving_away(), shock(), breakdown()):
        await env.emit(event)
    assert set(env.types(Role.DRIVER)) == {"escalation_update"}  # jamais la trace ni l'alerte du proche


@async_test
async def test_passenger_only_receives_questions_and_escalation_updates():
    env = Env()
    for event in (deviation(), moving_away(), shock(), breakdown()):
        await env.emit(event)
    assert set(env.types(Role.PASSENGER)) <= {"guardian_question", "escalation_update"}


@async_test
async def test_contact_only_receives_alerts_updates_and_traces():
    env = Env()
    for event in (deviation(), moving_away(), shock()):
        await env.emit(event)
    assert set(env.types(Role.TRUSTED_CONTACT)) <= {"trusted_alert", "agent_trace", "escalation_update"}


# --------------------------------------------------------------------------- #
# Gardien (optionnel) : il peut reformuler ou accélérer, jamais annuler
# --------------------------------------------------------------------------- #


class Advisor:
    def __init__(self, advice: Advice | None = None, *, delay: float = 0.0, error: Exception | None = None) -> None:
        self.advice, self.delay, self.error = advice, delay, error
        self.calls: list[tuple[str, Level]] = []

    async def advise(self, ride_id: str, decision: Decision, facts: AlertFacts) -> Advice | None:
        self.calls.append((ride_id, decision.level))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.advice


FAST = SupervisorConfig(advice_timeout_s=0.05)


@async_test
async def test_advisor_can_reword_the_question():
    env = Env(advisor=Advisor(Advice(wording="Madame, la voiture a quitté la route. Est-ce que tout va bien ?")), config=FAST)
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["text"] == "Madame, la voiture a quitté la route. Est-ce que tout va bien ?"


@pytest.mark.parametrize("wording", [None, "", "x" * 301])
@async_test
async def test_unusable_wording_falls_back_to_the_prerecorded_phrase(wording):
    env = Env(advisor=Advisor(Advice(wording=wording)), config=FAST)
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["text"] == QUESTION_TEXT["route_deviation"]


@async_test
async def test_advisor_too_slow_means_degraded_mode_with_the_prerecorded_phrase():
    env = Env(advisor=Advisor(Advice(wording="trop tard"), delay=5.0), config=FAST)
    await env.emit(deviation())
    await asyncio.sleep(0.2)  # au-delà de advice_timeout_s
    await settle()
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["text"] == QUESTION_TEXT["route_deviation"]


@async_test
async def test_advisor_failure_means_degraded_mode():
    env = Env(advisor=Advisor(error=RuntimeError("LLM indisponible")), config=FAST)
    await env.emit(deviation())
    await settle()
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["text"] == QUESTION_TEXT["route_deviation"]


@async_test
async def test_a_slow_advisor_never_delays_an_alert():
    env = Env(advisor=Advisor(delay=30.0), config=SupervisorConfig(advice_timeout_s=30.0))
    await env.emit(moving_away())
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1  # sans attendre l'avis


@async_test
async def test_a_shock_during_the_advice_wait_is_not_delayed():
    env = Env(advisor=Advisor(delay=30.0), config=SupervisorConfig(advice_timeout_s=30.0))
    await env.emit(deviation())  # on attend l'avis du gardien pour la question…
    assert env.of(Role.PASSENGER, "guardian_question") == []
    await env.emit(shock())  # …un choc survient : il n'attend pas
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1
    assert env.sup.level(RIDE) is Level.EMERGENCY


@async_test
async def test_question_asked_by_the_chain_is_not_duplicated_by_a_late_advice():
    env = Env(advisor=Advisor(delay=0.05), config=SupervisorConfig(advice_timeout_s=1.0))
    await env.emit(deviation())  # question en attente d'avis…
    await env.emit(moving_away())  # …la chaîne d'escalade la pose entre-temps
    await asyncio.sleep(0.15)
    await settle()
    assert len(env.of(Role.PASSENGER, "guardian_question")) == 1


@async_test
async def test_advisor_can_accelerate_a_running_escalation_but_not_cancel_it():
    advisor = Advisor(Advice(accelerate=True))
    env = Env(advisor=advisor, config=FAST, instant=False)
    await env.emit(deviation())
    env.sleep.fire(20.0)  # silence → alerte non verrouillée, escalade qui attend T3
    await settle()
    (run,) = env.sup.runs(RIDE)
    outcome = await asyncio.wait_for(run.result(), 2)  # accélérée : elle n'attend pas les 60 s (la barrière n'est pas ouverte)
    assert outcome.accelerated is True
    assert Link.TRUSTED_CONTACT in outcome.notified  # accélérer n'a rien annulé : le proche a bien été prévenu
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


def test_there_is_no_way_to_cancel_or_lower_anything():
    assert {f.name for f in dataclasses.fields(Advice)} == {"wording", "accelerate"}
    for forbidden in ("cancel", "abort", "stop", "close", "dismiss", "lower", "downgrade"):
        assert not any(forbidden in name.lower() for name in dir(EscalationRun) if not name.startswith("__"))
        # `close_incident` est la clôture par l'OPÉRATEUR (humain) : aucune IA n'y a accès (cf. `Advice`).
        assert not any(
            forbidden in name.lower()
            for name in dir(SafetySupervisor)
            if not name.startswith("_") and name not in ("shutdown", "close_incident")
        )


@async_test
async def test_no_advisor_is_the_default_degraded_mode():
    env = Env()
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["text"] == QUESTION_TEXT["route_deviation"]


# --------------------------------------------------------------------------- #
# Tests ajoutés après la mutation : lacunes réelles
# --------------------------------------------------------------------------- #


@async_test
async def test_a_repeated_fact_at_the_same_level_does_not_start_a_second_escalation_or_trace():
    env = Env()
    await env.emit(moving_away())
    await env.emit(moving_away())
    await env.emit(deviation())  # ne change pas le niveau (alert)
    assert len(env.sup.runs(RIDE)) == 1
    assert [t["args"]["level"] for t in env.traces() if t["action"] == "decision"] == ["alert"]


@async_test
async def test_a_new_level_starts_exactly_one_more_escalation():
    env = Env()
    await env.emit(moving_away())
    await env.emit(shock())
    assert len(env.sup.runs(RIDE)) == 2


@async_test
async def test_stale_escalation_is_dropped_even_after_a_new_episode_starts():
    env = Env(instant=False)
    await env.make_ride_in_progress()
    await env.emit(deviation())
    env.sleep.fire(20.0)  # silence → alerte non verrouillée, l'escalade attend T3
    await settle()
    old_run = env.sup.runs(RIDE)[0]
    await env.rides.reset(RIDE, reason="demo_reset")
    await env.bus.drain()
    await env.emit(deviation())  # NOUVEL épisode : l'état de la course existe de nouveau
    for sock in env.socks.values():
        sock.sent.clear()
    env.waiter.gate.set()
    outcome = await asyncio.wait_for(old_run.result(), 2)
    await settle()
    assert outcome.plan  # l'ancienne escalade est allée au bout de son plan, sans rien notifier
    assert [t for t in env.traces() if t["action"] == "notify"] == []  # rien venu de l'ancienne escalade
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


@async_test
async def test_new_state_after_reset_gets_a_new_generation_and_question_ids_stay_unique():
    env = Env()
    await env.make_ride_in_progress()
    await env.emit(deviation())
    first = question_id(env)
    await env.rides.reset(RIDE)
    await env.bus.drain()
    await settle()
    await env.emit(deviation())
    second = question_id(env)
    assert first != second
    await env.emit(answer("ok", first))  # réponse à la question de l'ANCIEN épisode : ignorée
    assert env.sup.facts(RIDE).passenger is PassengerResponse.NOT_ASKED


@async_test
async def test_successive_questions_get_distinct_ids():
    env = Env()
    await env.emit(deviation())
    first = question_id(env)
    await env.emit(answer("ok", first))
    await env.emit(moving_away())  # la chaîne repose une question (la précédente est close)
    questions = env.of(Role.PASSENGER, "guardian_question")
    assert len(questions) == 2
    assert questions[0]["question_id"] != questions[1]["question_id"]
    await env.emit(answer("help", first))  # réponse à l'ancienne : ignorée
    assert env.sup.facts(RIDE).passenger is PassengerResponse.OK


@pytest.mark.parametrize(("delay_s", "expected"), [(7.2, 8), (20.0, 20), (1.0, 1), (0.2, 1)])
@async_test
async def test_question_timeout_follows_the_configured_t1(delay_s, expected):
    from app.core.escalation import EscalationDelays

    env = Env(config=SupervisorConfig(delays=EscalationDelays(passenger_s=delay_s)))
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert q["timeout_s"] == expected
    assert env.sleep.requested == [float(expected)]


@async_test
async def test_replacement_is_attempted_once_even_when_it_keeps_failing():
    env = Env()  # aucune course enregistrée : chaque tentative échoue
    calls = []
    real = env.rides.transition

    async def counting(*args, **kwargs):
        calls.append(args)
        return await real(*args, **kwargs)

    env.rides.transition = counting
    await env.vehicle(0.0)
    await env.emit(breakdown())
    await env.emit(breakdown())
    await env.emit(ProlongedStopEvent(ride_id=RIDE, lat=36.8, lon=10.1, stopped_for_s=200.0))
    assert len(calls) == 1


@async_test
async def test_a_prolonged_stop_then_a_breakdown_counts_the_car_as_stopped():
    env = Env()
    await env.make_ride_in_progress()  # aucune position du véhicule connue
    await env.emit(ProlongedStopEvent(ride_id=RIDE, lat=36.8, lon=10.1, stopped_for_s=200.0))
    await env.emit(breakdown())
    assert env.rides.get(RIDE).state is RideState.REPLACEMENT_PENDING


@pytest.mark.parametrize(("length", "reworded"), [(299, True), (300, True), (301, False)])
@async_test
async def test_wording_length_limit_is_inclusive(length, reworded):
    wording = "x" * length
    env = Env(advisor=Advisor(Advice(wording=wording)), config=FAST)
    await env.emit(deviation())
    (q,) = env.of(Role.PASSENGER, "guardian_question")
    assert (q["text"] == wording) is reworded


@async_test
async def test_silent_alert_is_logged_for_the_operators(caplog):
    import logging

    env = Env()
    with caplog.at_level(logging.WARNING, logger="rafik.safety"):
        await env.emit(DistressReceivedEvent(ride_id=RIDE))
    assert any("alerte silencieuse" in r.message for r in caplog.records)


@async_test
async def test_a_very_long_reason_never_breaks_the_trace():
    env = Env()
    await env.sup._trace(RIDE, "a" * 300, tool="t", result="b" * 900)  # dépasse les limites du contrat : tronqué, pas d'erreur
    (trace,) = env.traces()
    assert len(trace["action"]) == 100 and len(trace["result"]) == 500


# --------------------------------------------------------------------------- #
# Robustesse
# --------------------------------------------------------------------------- #


@async_test
async def test_a_dead_passenger_socket_does_not_stop_the_alert_to_the_contact():
    env = Env()

    class Dead:
        async def send_text(self, data: str) -> None:
            raise ConnectionError("partie")

    for conn in list(env.rooms.connections(RIDE, Role.PASSENGER)):
        env.rooms.leave(conn)
    env.rooms.join(Connection(ws=Dead(), ride_id=RIDE, role=Role.PASSENGER))
    await env.emit(shock())
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1


@async_test
async def test_events_of_two_rides_do_not_mix():
    env = Env()
    await env.emit(shock())
    other = Sock()
    env.rooms.join(Connection(ws=other, ride_id="r2", role=Role.TRUSTED_CONTACT))
    await env.emit(DriverDeclaredEvent(ride_id="r2", kind="traffic"))
    assert env.sup.level("r2") is Level.INFO
    assert env.sup.level(RIDE) is Level.EMERGENCY
    # la salle r2 ne reçoit que SA trace (niveau info), rien de la course r1
    assert [m["type"] for m in other.sent] == ["agent_trace"]
    assert other.sent[0]["args"]["level"] == "info"


@async_test
async def test_start_is_idempotent_and_shutdown_unsubscribes():
    env = Env()
    env.sup.start()
    env.sup.start()
    await env.emit(shock())
    assert len(env.of(Role.TRUSTED_CONTACT, "trusted_alert")) == 1  # un seul abonnement
    await env.sup.shutdown()
    await env.emit(DestinationMovingAwayEvent(ride_id="r9", lat=1, lon=1, distance_to_destination_m=1, delta_m=1))
    assert env.sup.level("r9") is Level.NONE


@pytest.mark.parametrize("kwargs", [{"advice_timeout_s": 0}, {"advice_timeout_s": -1}, {"stop_check_s": -1}])
def test_invalid_config_rejected(kwargs):
    with pytest.raises(ValueError):
        SupervisorConfig(**kwargs)


def test_not_deliverable_is_an_exception_type():
    assert issubclass(NotDeliverable, Exception)


# --------------------------------------------------------------------------- #
# Branchement dans l'application
# --------------------------------------------------------------------------- #


def test_passenger_answer_message_becomes_an_event_only_for_the_passenger():
    msg = PassengerAnswer(question_id="q-1", choice_id="ok")
    msg.sender_role = Role.PASSENGER
    (event,) = events_for_message(RIDE, msg, 3.0)
    assert (event.question_id, event.choice_id) == ("q-1", "ok")
    for role in (Role.DRIVER, Role.TRUSTED_CONTACT, None):
        other = PassengerAnswer(question_id="q-1", choice_id="ok")
        other.sender_role = role
        assert events_for_message(RIDE, other, 3.0) == []


def test_supervisor_is_wired_into_the_application_and_can_be_disabled():
    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.safety, SafetySupervisor)
    with TestClient(create_app(safety=False)) as client:
        assert client.app.state.safety is None


def poll(client: TestClient, predicate, seconds: float = 8.0) -> bool:
    async def wait() -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while loop.time() < end:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return False

    return client.portal.call(wait)


def join_msg(role: str) -> dict:
    return {"type": "join", "protocol_version": 1, "course_id": RIDE, "role": role, "user_id": f"u-{role}"}


def test_end_to_end_demo_deviation_warns_the_contact_and_a_reconnecting_contact_gets_it():
    """Le scénario de la démo, avec le vrai rejeu GPS accéléré : déviation → question → alerte au proche."""
    demo = DemoOptions(interval_s=0.01, speed_factor=1)
    with TestClient(create_app(demo=demo)) as client:
        rooms: RoomManager = client.app.state.rooms
        sup: SafetySupervisor = client.app.state.safety
        with client.websocket_connect("/ws") as passenger:
            passenger.send_json(join_msg("passenger"))
            assert passenger.receive_json()["type"] == "joined"
            assert client.post(f"/demo/{RIDE}/deviation").json()["applied"] is True
            assert poll(client, lambda: sup.level(RIDE) >= Level.ALERT), "aucune alerte après la déviation"
            alerts = [m for m in rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT) if m.type == "trusted_alert"]
            assert alerts and alerts[0].level == "warning"
            assert "s'éloigne de la destination" in alerts[0].text
            assert poll(client, lambda: any(m.type == "guardian_question" for m in rooms.resume_messages(RIDE, Role.PASSENGER)))
        # Le proche se connecte APRÈS l'alerte : il la reçoit (A-10 + superviseur).
        expected = 1 + 1 + len(rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT))  # joined, ride_state, position + alertes
        with client.websocket_connect("/ws") as contact:
            contact.send_json(join_msg("trusted_contact"))
            got = [contact.receive_json() for _ in range(expected)]
            assert got[0]["type"] == "joined"
            assert "trusted_alert" in {m["type"] for m in got}
        assert rooms.resume_messages(RIDE, Role.DRIVER) and all(m.type == "vehicle_position" for m in rooms.resume_messages(RIDE, Role.DRIVER))


def test_end_to_end_demo_shock_is_a_critical_alert_and_breakdown_requests_replacement():
    demo = DemoOptions(interval_s=0.01)
    with TestClient(create_app(demo=demo)) as client:
        rooms: RoomManager = client.app.state.rooms
        rides: RideRegistry = client.app.state.rides
        sup: SafetySupervisor = client.app.state.safety
        client.post(f"/demo/{RIDE}/reset")
        client.post(f"/demo/{RIDE}/breakdown")
        assert poll(client, lambda: rides.get(RIDE).state is RideState.REPLACEMENT_PENDING), "pas de remplacement après la panne"
        client.post(f"/demo/{RIDE}/shock")
        assert poll(client, lambda: sup.level(RIDE) is Level.EMERGENCY)
        alerts = [m for m in rooms.resume_messages(RIDE, Role.TRUSTED_CONTACT) if m.type == "trusted_alert"]
        assert alerts and alerts[-1].level == "critical"


def test_end_to_end_passenger_answer_over_websocket_reaches_the_supervisor():
    demo = DemoOptions(interval_s=0.01)
    with TestClient(create_app(demo=demo)) as client:
        sup: SafetySupervisor = client.app.state.safety
        with client.websocket_connect("/ws") as passenger:
            passenger.send_json(join_msg("passenger"))
            passenger.receive_json()
            client.post(f"/demo/{RIDE}/breakdown")
            assert poll(client, lambda: sup._states.get(RIDE) is not None and sup._states[RIDE].question_id is not None)
            qid = sup._states[RIDE].question_id
            passenger.send_json({"type": "passenger_answer", "question_id": qid, "choice_id": "ok"})
            assert poll(client, lambda: sup.facts(RIDE).passenger is PassengerResponse.OK)
