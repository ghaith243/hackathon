"""Dernier mètre : guider le passager jusqu'à la bonne portière et le chauffeur jusqu'au passager.

Branché sur les vrais services de A : registre des courses, salle (messages par rôle), suivi d'approche
(`driver_approaching` sous 50 m), et l'orchestrateur de B. Les messages vérifiés sont ceux du contrat :
`spoken`, `device_cue`, `guardian_question`.
"""

from __future__ import annotations

import asyncio
import functools
import json

import pytest
from pydantic import ValidationError

from app.agents.emergency import EmergencyRule
from app.agents.journal import DecisionJournal
from app.agents.last_meter import (
    MAX_RINGS,
    RING_COOLDOWN_S,
    LastMeter,
    LastMeterToolbox,
    classify,
    load_landmarks,
)
from app.agents.orchestrator import Orchestrator
from app.agents.phrases import PHRASES
from app.agents.tools import ToolRegistry
from app.agents.trace import TraceEmitter
from app.core.events import Event, EventBus, PassengerAnsweredEvent
from app.core.ride import RideRegistry
from app.core.rooms import Connection, RoomManager
from app.geo.approach import ApproachTracker
from app.protocol import Place, RideState, Role, UserRequest, parse_server_message

RIDE = "course-demo-1"
PICKUP = Place(lat=36.8065, lon=10.1815, label="Avenue Habib Bourguiba")
AIRPORT = Place(lat=36.851, lon=10.2272)
CLOSE = (36.8068, 10.1818)  # ≈ 42 m du point de prise en charge
FAR = (36.8085, 10.1835)  # ≈ 280 m
CODE = "jasmin"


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


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def no_alarm(signal: object) -> None:
    return None


class Env:
    def __init__(self, *, pickup: Place = PICKUP, codes: list[str] | None = None) -> None:
        self.bus = EventBus()
        self.rooms = RoomManager()
        self.rides = RideRegistry(self.rooms, publish=self.bus.publish)
        self.socks = {role: Sock() for role in Role}
        for role, sock in self.socks.items():
            self.rooms.join(Connection(ws=sock, ride_id=RIDE, role=role))
        self.clock = Clock()
        self.silent: set[str] = set()
        trace = TraceEmitter(None)
        self.registry = ToolRegistry(journal=DecisionJournal(), trace=trace)
        self.toolbox = LastMeterToolbox(
            rides=self.rides,
            rooms=self.rooms,
            landmarks=load_landmarks(),
            is_silent=lambda ride_id: ride_id in self.silent,
            clock=self.clock,
            choose_code=(lambda words: codes.pop(0)) if codes else (lambda words: CODE),
        )
        self.toolbox.register(self.registry)
        self.toolbox.attach(self.bus)
        self.agent = LastMeter(registry=self.registry, toolbox=self.toolbox, trace=trace)
        self.orchestrator = Orchestrator(
            workers={"last_meter": self.agent}, emergency=EmergencyRule(), on_emergency=no_alarm, trace=trace
        )
        self.orchestrator.attach(self.bus, Event)
        self.approach = ApproachTracker(self.rides, self.bus.publish)
        self.pickup = pickup

    async def driver_on_the_way(self) -> None:
        self.rides.create(RIDE, passenger_id="p1", destination=AIRPORT, price_millimes=14500, pickup=self.pickup)
        await self.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d2")  # Salma, label d'assistance
        await self.rides.transition(RIDE, RideState.DRIVER_EN_ROUTE)
        await self.settle()

    async def driver_at(self, point: tuple[float, float]) -> None:
        await self.approach.ingest(RIDE, *point)
        await self.settle()

    async def passenger_says(self, text: str, reply_to: str | None = None) -> None:
        request = UserRequest(modality="text", text=text, reply_to=reply_to)
        await self.orchestrator.handle_message(RIDE, "passenger", request)
        await self.settle()

    async def passenger_taps(self, choice_id: str) -> None:
        question = self.of(Role.PASSENGER, "guardian_question")[-1]
        await self.bus.publish(
            PassengerAnsweredEvent(ride_id=RIDE, question_id=question["question_id"], choice_id=choice_id)
        )
        await self.settle()

    async def settle(self) -> None:
        for _ in range(4):
            for _ in range(20):
                await asyncio.sleep(0)
            await self.bus.drain()
            await self.orchestrator.drain()

    def of(self, role: Role, type_: str) -> list[dict]:
        return [m for m in self.socks[role].sent if m["type"] == type_]

    def spoken(self, role: Role) -> list[dict]:
        return self.of(role, "spoken")


# --------------------------------------------------------------------------- #
# Le test demandé
# --------------------------------------------------------------------------- #


@async_test
async def test_within_50_m_the_passenger_gets_a_landmark_and_the_driver_his_instructions() -> None:
    env = Env()
    await env.driver_on_the_way()

    await env.driver_at(CLOSE)

    [to_passenger] = env.spoken(Role.PASSENGER)
    assert to_passenger["phrase_id"] == "lm_passenger_guidance"
    text = to_passenger["text"]
    assert "la pharmacie" in text and "carillon" in text  # repère + ce qu'on en perçoit sans le voir
    assert "mètres" in text and "nord-est" in text  # distance et direction
    assert f"« {CODE} »" in text
    [to_driver] = env.spoken(Role.DRIVER)
    assert to_driver["phrase_id"] == "lm_driver_guidance"
    text = to_driver["text"]
    assert "la pharmacie" in text and "mètres" in text
    assert f"« {CODE} »" in text and "à voix haute" in text  # code sonore, s'annoncer
    assert "proposez votre bras" in text and "portière arrière droite" in text
    # le passager peut dire qu'il ne trouve pas la voiture
    [question] = env.of(Role.PASSENGER, "guardian_question")
    assert question["question_id"].startswith("lm-")
    assert {c["id"] for c in question["choices"]} == {"found", "lost"}
    # chacun n'entend que ce qui le concerne
    assert env.spoken(Role.TRUSTED_CONTACT) == [] and env.of(Role.DRIVER, "guardian_question") == []


# --------------------------------------------------------------------------- #
# Compléments
# --------------------------------------------------------------------------- #


@async_test
async def test_nothing_happens_while_the_driver_is_still_far() -> None:
    env = Env()
    await env.driver_on_the_way()

    await env.driver_at(FAR)

    assert env.spoken(Role.PASSENGER) == [] and env.spoken(Role.DRIVER) == []


@async_test
async def test_lost_once_gives_a_new_landmark_to_both() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)

    await env.passenger_taps("lost")

    new = env.spoken(Role.PASSENGER)[-1]
    assert new["phrase_id"] == "lm_passenger_new_landmark" and "le café" in new["text"]
    driver = env.spoken(Role.DRIVER)[-1]
    assert driver["phrase_id"] == "lm_driver_new_landmark" and "le café" in driver["text"]
    assert env.of(Role.PASSENGER, "device_cue") == []


@async_test
async def test_lost_twice_rings_the_passenger_phone_and_tells_the_driver_to_listen() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.passenger_taps("lost")

    await env.passenger_taps("lost")

    [cue] = env.of(Role.PASSENGER, "device_cue")
    assert cue["pattern"] == "ring" and cue["duration_s"] > 0
    assert env.of(Role.DRIVER, "device_cue") == []
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_ringing"
    assert env.spoken(Role.DRIVER)[-1]["phrase_id"] == "lm_driver_ringing"


@async_test
async def test_saying_i_cannot_find_the_car_is_understood_without_the_llm() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)

    await env.passenger_says("Je ne trouve pas la voiture")

    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_new_landmark"


@async_test
async def test_a_spoken_reply_to_the_question_is_understood_too() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    question_id = env.of(Role.PASSENGER, "guardian_question")[-1]["question_id"]

    await env.passenger_says("je l'ai pas trouvée", reply_to=question_id)

    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_new_landmark"


@async_test
async def test_the_phone_rings_at_most_three_times_and_never_in_a_burst() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.passenger_taps("lost")  # nouveau repère

    for _ in range(5):
        await env.passenger_taps("lost")
    assert len(env.of(Role.PASSENGER, "device_cue")) == 1  # trop rapproché : une seule sonnerie
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_wait"  # jamais de silence

    for _ in range(5):
        env.clock.now += RING_COOLDOWN_S + 1
        await env.passenger_taps("lost")
    assert len(env.of(Role.PASSENGER, "device_cue")) == MAX_RINGS
    assert env.spoken(Role.DRIVER)[-1]["phrase_id"] == "lm_driver_go_to_passenger"
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_driver_coming"


@async_test
async def test_found_ends_the_guidance() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)

    await env.passenger_taps("found")
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_found"
    before = len(env.spoken(Role.PASSENGER))
    await env.passenger_says("je ne trouve pas la voiture")

    assert len(env.spoken(Role.PASSENGER)) == before  # le guidage est terminé
    assert env.of(Role.PASSENGER, "device_cue") == []


@async_test
async def test_pickup_ends_the_guidance() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.rides.transition(RIDE, RideState.DRIVER_ARRIVED)
    await env.rides.transition(RIDE, RideState.PICKED_UP)
    await env.settle()

    await env.passenger_says("je ne trouve pas la voiture")

    assert env.of(Role.PASSENGER, "device_cue") == []
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_passenger_guidance"


@async_test
async def test_without_a_landmark_nearby_the_passenger_stays_put() -> None:
    env = Env(pickup=Place(lat=36.8300, lon=10.2000))  # aucun repère à moins de 150 m
    await env.driver_on_the_way()

    await env.driver_at((36.8303, 10.2002))

    assert env.spoken(Role.PASSENGER)[0]["phrase_id"] == "lm_passenger_no_landmark"
    driver = env.spoken(Role.DRIVER)[0]
    assert driver["phrase_id"] == "lm_driver_guidance_no_landmark" and "proposez votre bras" in driver["text"]


@async_test
async def test_during_a_silent_alarm_nobody_is_guided() -> None:
    env = Env()
    await env.driver_on_the_way()
    env.silent.add(RIDE)  # détresse silencieuse en cours

    await env.driver_at(CLOSE)
    await env.passenger_says("je ne trouve pas la voiture")

    assert {m["type"] for m in env.socks[Role.PASSENGER].sent} == {"ride_state"}
    assert env.spoken(Role.DRIVER) == []  # on n'envoie pas vers le passager un chauffeur qui est peut-être la menace


@async_test
async def test_a_silent_alarm_raised_during_the_guidance_stops_the_driver_instructions() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    driver_before = len(env.spoken(Role.DRIVER))
    env.silent.add(RIDE)

    for _ in range(3):
        env.clock.now += RING_COOLDOWN_S + 1
        await env.passenger_taps("lost")

    assert len(env.spoken(Role.DRIVER)) == driver_before
    assert env.of(Role.PASSENGER, "device_cue") == []


@async_test
async def test_a_spoken_reply_to_a_safety_question_is_never_taken_by_the_last_meter() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    before = len(env.spoken(Role.PASSENGER))

    await env.passenger_says("ça ne va pas, je ne trouve pas la voiture, je suis perdu", reply_to="q-1-1")

    assert len(env.spoken(Role.PASSENGER)) == before  # pour le gardien, pas pour le dernier mètre


@async_test
async def test_a_request_for_the_concierge_is_left_to_the_concierge() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    before = len(env.spoken(Role.PASSENGER))

    await env.passenger_says("annule la course, je ne trouve pas de voiture")
    await env.passenger_says("je ne trouve pas mes clés")

    assert len(env.spoken(Role.PASSENGER)) == before


@async_test
async def test_a_replacement_driver_never_inherits_the_old_guidance() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.rides.transition(RIDE, RideState.REPLACEMENT_PENDING, reason="driver_breakdown")
    await env.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d3")
    await env.rides.transition(RIDE, RideState.DRIVER_EN_ROUTE)
    await env.settle()
    before = len(env.spoken(Role.PASSENGER))

    await env.passenger_says("je ne trouve pas la voiture")  # avant l'approche de la nouvelle voiture

    assert len(env.spoken(Role.PASSENGER)) == before
    assert not any(m.type == "guardian_question" for m in env.rooms.resume_messages(RIDE, Role.PASSENGER))


@async_test
async def test_a_reset_starts_the_ring_budget_from_zero() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    for _ in range(4):
        env.clock.now += RING_COOLDOWN_S + 1
        await env.passenger_taps("lost")  # nouveau repère puis 3 sonneries : plafond atteint
    await env.rides.reset(RIDE)
    await env.rides.transition(RIDE, RideState.DRIVER_ASSIGNED, driver_id="d2")
    await env.rides.transition(RIDE, RideState.DRIVER_EN_ROUTE)
    await env.settle()
    await env.driver_at(FAR)
    await env.driver_at(CLOSE)
    rings = len(env.of(Role.PASSENGER, "device_cue"))

    for _ in range(2):
        env.clock.now += RING_COOLDOWN_S + 1
        await env.passenger_taps("lost")

    assert len(env.of(Role.PASSENGER, "device_cue")) == rings + 1


@async_test
async def test_the_same_driver_coming_back_keeps_the_same_code_word() -> None:
    env = Env(codes=["jasmin", "palmier"])
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)

    await env.driver_at(FAR)  # A ré-arme l'approche au-delà de 80 m
    await env.driver_at(CLOSE)

    first, second = env.spoken(Role.DRIVER)
    assert "« jasmin »" in first["text"] and "« jasmin »" in second["text"]


@async_test
async def test_after_pickup_the_old_question_is_gone_and_a_late_tap_gets_an_answer() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.rides.transition(RIDE, RideState.DRIVER_ARRIVED)
    await env.rides.transition(RIDE, RideState.PICKED_UP)
    await env.settle()

    assert not any(m.type == "guardian_question" for m in env.rooms.resume_messages(RIDE, Role.PASSENGER))
    await env.passenger_taps("lost")  # bouton encore affiché sur un téléphone en retard
    assert env.spoken(Role.PASSENGER)[-1]["phrase_id"] == "lm_closed"  # jamais de silence
    assert env.of(Role.PASSENGER, "device_cue") == []


@async_test
async def test_a_ring_that_cannot_reach_the_phone_is_not_counted_and_the_driver_walks() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    await env.passenger_taps("lost")
    question = env.of(Role.PASSENGER, "guardian_question")[-1]["question_id"]
    for conn in env.rooms.connections(RIDE, Role.PASSENGER):
        env.rooms.leave(conn)  # téléphone du passager hors ligne

    await env.bus.publish(PassengerAnsweredEvent(ride_id=RIDE, question_id=question, choice_id="lost"))
    await env.settle()

    assert env.toolbox.session(RIDE).rings == 0
    assert env.spoken(Role.DRIVER)[-1]["phrase_id"] == "lm_driver_go_to_passenger"


@pytest.mark.parametrize("text", [
    "Je ne trouve pas la voiture", "je ne la trouve pas", "je ne trouve toujours pas la voiture",
    "je ne vois pas ma voiture", "où est ma voiture", "je n'arrive pas à trouver la voiture",
    "j'ai pas trouvé", "ma l9itch el karhba", "ma nl9ach", "ma nchoufch",
])
def test_lost_is_recognised(text: str) -> None:
    assert classify(text) == "lost"


@pytest.mark.parametrize("text", ["j'ai trouvé la voiture", "je suis dans la voiture", "l9itha"])
def test_found_is_recognised(text: str) -> None:
    assert classify(text) == "found"


@pytest.mark.parametrize("text", ["je ne suis pas dans la voiture", "bonjour", "emmène-moi à l'aéroport"])
def test_other_sentences_are_not_guessed(text: str) -> None:
    assert classify(text) is None


@async_test
async def test_a_safety_question_is_never_replaced_by_the_last_meter_question() -> None:
    from app.protocol import Choice, GuardianQuestion

    env = Env()
    await env.driver_on_the_way()
    safety = GuardianQuestion(question_id="q-1-1", trigger="unexpected_stop", text="Tout va bien ?",
                              choices=[Choice(id="ok", label="Oui")], timeout_s=20)
    await env.rooms.send_to_role(RIDE, Role.PASSENGER, safety)

    await env.driver_at(CLOSE)

    [replayed] = [m for m in env.rooms.resume_messages(RIDE, Role.PASSENGER) if m.type == "guardian_question"]
    assert replayed.question_id == "q-1-1"
    assert env.spoken(Role.PASSENGER)[0]["phrase_id"] == "lm_passenger_guidance"  # le guidage a bien lieu


@async_test
async def test_nothing_is_irreversible() -> None:
    env = Env()
    await env.driver_on_the_way()
    await env.driver_at(CLOSE)
    for _ in range(3):
        env.clock.now += RING_COOLDOWN_S + 1
        await env.passenger_taps("lost")

    tools = {spec.name for spec in env.registry.specs("last_meter")}
    assert tools == {"nearby_landmarks", "guide_passenger", "guide_driver", "ring_passenger_phone"}
    assert not any(env.registry.is_sensitive(t) for t in tools)
    ride = env.rides.get(RIDE)
    assert ride.state == RideState.DRIVER_EN_ROUTE and ride.driver_id == "d2"  # course intacte
    assert env.of(Role.TRUSTED_CONTACT, "trusted_alert") == []


def test_the_contract_validates_spoken_and_device_cue() -> None:
    spoken = parse_server_message('{"type": "spoken", "phrase_id": "lm_driver_guidance", "text": "Bonjour."}')
    cue = parse_server_message('{"type": "device_cue", "pattern": "ring", "duration_s": 10}')
    assert spoken.phrase_id == "lm_driver_guidance" and cue.pattern == "ring"
    with pytest.raises(ValidationError):
        parse_server_message('{"type": "device_cue", "pattern": "klaxon"}')
    with pytest.raises(ValidationError):
        parse_server_message('{"type": "spoken", "phrase_id": "x y", "text": "Bonjour."}')


def test_landmarks_are_fictitious_and_perceivable_without_sight() -> None:
    landmarks = load_landmarks()
    assert {lm.kind for lm in landmarks} == {"pharmacy", "cafe", "bus_stop"}
    assert all(lm.cue for lm in landmarks)


def test_every_last_meter_phrase_is_in_the_closed_catalogue() -> None:
    assert {p for p in PHRASES if p.startswith("lm_")} >= {
        "lm_passenger_guidance", "lm_driver_guidance", "lm_passenger_new_landmark", "lm_driver_new_landmark",
        "lm_passenger_ringing", "lm_driver_ringing", "lm_driver_go_to_passenger", "lm_found",
    }
