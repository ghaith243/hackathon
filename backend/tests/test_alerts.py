"""Tests de la matrice de décision des alertes et de la chaîne d'escalade (A-08).

Lancer depuis backend/ :  python -m pytest
Les règles obligatoires du brief sont les tests `test_rule_*`. L'escalade est testée avec de fausses notifications
et un faux `waiter` : aucun test n'attend réellement (sauf trois, à délais de quelques centièmes de seconde).
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import itertools
import logging
from pathlib import Path

import pytest

from app.core.alerts import (
    LEVEL_FR,
    Alert,
    AlertFacts,
    Decision,
    DestinationTrend as T,
    DriverDeclarationKind as K,
    Level as L,
    PassengerResponse as P,
    decide,
)
from app.core.escalation import (
    CHAIN_ORDER,
    EscalationChain,
    EscalationDelays,
    EscalationRun,
    Link,
    plan_for,
)


def F(**kw) -> AlertFacts:
    return AlertFacts(**kw)


# --------------------------------------------------------------------------- #
# RÈGLES OBLIGATOIRES
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("response", [P.NOT_ASKED, P.OK])
def test_rule_detour_that_gets_closer_to_the_destination_gives_at_most_info(response):
    d = decide(F(deviation=True, destination_trend=T.APPROACHING, passenger=response))
    assert d.level == L.INFO
    assert "se rapproche de la destination" in d.reason


def test_rule_detour_closing_in_stays_at_info_whatever_the_quiet_facts_around_it():
    # « au plus info » : sans autre fait grave et sans réponse négative du passager, rien ne le fait monter
    for response, declared, stopped in itertools.product([P.NOT_ASKED, P.OK], [None, K.TRAFFIC, K.DETOUR], [False, True]):
        d = decide(F(deviation=True, destination_trend=T.APPROACHING, passenger=response, driver_declaration=declared, vehicle_stopped=stopped))
        assert d.level == L.INFO, (response, declared, stopped)


def test_rule_declared_breakdown_with_the_car_stopped_gives_watch_for_a_replacement():
    d = decide(F(driver_declaration=K.BREAKDOWN, vehicle_stopped=True))
    assert d.level == L.WATCH
    assert d.replacement  # il faut chercher un autre chauffeur
    assert "remplacement" in d.reason


def test_rule_declared_breakdown_while_the_car_still_moves_is_watched_but_needs_checking_first():
    d = decide(F(driver_declaration=K.BREAKDOWN, vehicle_stopped=False))
    assert d.level == L.WATCH and not d.replacement
    assert "à vérifier" in d.reason


@pytest.mark.parametrize("response", list(P))
def test_rule_shock_gives_emergency_immediately_whatever_the_passenger_says(response):
    d = decide(F(shock=True, passenger=response))
    assert d.level == L.EMERGENCY
    assert "sans attendre la réponse du passager" in d.reason


def test_rule_shock_does_not_wait_for_the_passenger_in_the_escalation():
    async def main():
        d = decide(F(shock=True))  # passager non interrogé : on n'attend pas sa réponse
        steps = plan_for(d)
        assert [s.link for s in steps] == list(CHAIN_ORDER)  # tout le monde est prévenu…
        assert all(s.delay_s == 0 for s in steps)  # …sans le moindre délai
        out = await run_chain(d)
        assert out.waiter.calls == []  # aucune attente
        assert [link for link, _ in out.notifier.calls] == list(CHAIN_ORDER)

    asyncio.run(main())


@pytest.mark.parametrize("response", [P.NOT_ASKED, P.OK, P.NO_RESPONSE])
def test_rule_moving_away_stays_at_least_alert_even_if_the_passenger_says_all_is_well(response):
    d = decide(F(destination_trend=T.MOVING_AWAY, passenger=response))
    assert d.level >= L.ALERT
    if response == P.OK:
        assert d.level == L.ALERT  # « tout va bien » n'a rien abaissé
        assert "ne suffit pas à lever" in d.reason
        assert "passenger_ok_not_enough" in d.rules


def test_rule_moving_away_with_a_deviation_also_survives_an_ok_answer():
    d = decide(F(deviation=True, destination_trend=T.MOVING_AWAY, passenger=P.OK))
    assert d.level == L.ALERT


@pytest.mark.parametrize(
    "facts, before, after",
    [
        (dict(prolonged_stop=True), L.WATCH, L.ALERT),
        (dict(deviation=True, destination_trend=T.UNKNOWN), L.WATCH, L.ALERT),
        (dict(driver_declaration=K.BREAKDOWN, vehicle_stopped=True), L.WATCH, L.ALERT),
        (dict(driver_declaration=K.TRAFFIC), L.INFO, L.WATCH),
        (dict(deviation=True, destination_trend=T.APPROACHING), L.INFO, L.WATCH),
        (dict(destination_trend=T.MOVING_AWAY), L.ALERT, L.EMERGENCY),
        (dict(shock=True), L.EMERGENCY, L.EMERGENCY),  # déjà au maximum
        (dict(distress=True), L.EMERGENCY, L.EMERGENCY),
        (dict(), L.NONE, L.NONE),  # rien à escalader : le silence seul ne crée pas d'alerte
    ],
)
def test_rule_no_answer_from_the_passenger_raises_the_level_by_one(facts, before, after):
    assert decide(F(**facts, passenger=P.NOT_ASKED)).level == before
    d = decide(F(**facts, passenger=P.NO_RESPONSE))
    assert d.level == after
    assert d.passenger_unresponsive
    if after > before:
        assert "passenger_no_response_bump" in d.rules
        assert "relevé d'un cran" in d.reason


@pytest.mark.parametrize("extra", [dict(), dict(passenger=P.OK), dict(passenger=P.NO_RESPONSE), dict(shock=True), dict(deviation=True, destination_trend=T.MOVING_AWAY)])
def test_rule_distress_gives_emergency_in_silent_mode(extra):
    d = decide(F(distress=True, **extra))
    assert d.level == L.EMERGENCY and d.silent
    assert "détresse silencieux" in d.reason


def test_rule_distress_never_notifies_the_passenger_nor_the_driver():
    async def main():
        d = decide(F(distress=True))
        assert [s.link for s in plan_for(d)] == [Link.TRUSTED_CONTACT, Link.OPERATOR]  # pas le chauffeur : il peut être la cause
        assert all(s.delay_s == 0 for s in plan_for(d))  # et tout de suite
        out = await run_chain(d)
        assert [link for link, _ in out.notifier.calls] == [Link.TRUSTED_CONTACT, Link.OPERATOR]

    asyncio.run(main())


def test_every_decision_carries_a_one_sentence_reason():
    d = decide(F(shock=True, prolonged_stop=True, passenger=P.OK))
    assert d.reason.startswith("Urgence : ") and d.reason.endswith(".") and "\n" not in d.reason
    assert decide(F()).reason == "Aucune alerte : aucun fait anormal n'est signalé."


# --------------------------------------------------------------------------- #
# Règles complémentaires (validées avec le plan)
# --------------------------------------------------------------------------- #


def test_prolonged_stop_alone_is_watch_and_deviation_with_unknown_trend_is_watch():
    assert decide(F(prolonged_stop=True)).level == L.WATCH
    assert decide(F(deviation=True)).level == L.WATCH  # tendance inconnue : prudence


def test_declared_accident_is_emergency():
    for response in P:
        assert decide(F(driver_declaration=K.ACCIDENT, passenger=response)).level == L.EMERGENCY


def test_passenger_asking_for_help_is_at_least_alert_and_emergency_if_the_car_is_moving_away():
    assert decide(F(passenger=P.NEEDS_HELP)).level == L.ALERT
    assert decide(F(prolonged_stop=True, passenger=P.NEEDS_HELP)).level == L.ALERT
    assert decide(F(destination_trend=T.MOVING_AWAY, passenger=P.NEEDS_HELP)).level == L.EMERGENCY


@pytest.mark.parametrize("kind", [K.TRAFFIC, K.DETOUR])
def test_driver_signalling_traffic_or_detour_is_only_info(kind):
    assert decide(F(driver_declaration=kind)).level == L.INFO


@pytest.mark.parametrize("kind", [K.TRAFFIC, K.DETOUR])
def test_the_drivers_word_never_lowers_a_level(kind):
    assert decide(F(destination_trend=T.MOVING_AWAY, driver_declaration=kind)).level == L.ALERT
    assert decide(F(deviation=True, driver_declaration=kind)).level == L.WATCH


def test_ok_answer_lowers_reversible_situations_by_one_level_but_not_below_info():
    assert decide(F(prolonged_stop=True, passenger=P.OK)).level == L.INFO
    assert decide(F(deviation=True, passenger=P.OK)).level == L.INFO
    assert "abaisse le niveau d'un cran" in decide(F(prolonged_stop=True, passenger=P.OK)).reason
    assert decide(F(driver_declaration=K.TRAFFIC, passenger=P.OK)).level == L.INFO  # jamais sous info


def test_ok_answer_does_not_cancel_a_declared_breakdown():
    assert decide(F(driver_declaration=K.BREAKDOWN, vehicle_stopped=True, passenger=P.OK)).level == L.WATCH


def test_facts_accept_the_strings_of_the_contract_and_refuse_unknown_values():
    assert decide(F(driver_declaration="breakdown", vehicle_stopped=True, passenger="no_response")).level == L.ALERT
    with pytest.raises(ValueError):
        F(driver_declaration="explosion")
    with pytest.raises(ValueError):
        F(passenger="peut-être")


def test_reason_names_the_determining_fact_then_the_others():
    d = decide(F(shock=True, prolonged_stop=True, deviation=True))
    assert d.reason.startswith("Urgence : un choc a été détecté")
    assert "ainsi que" in d.reason and "à l'arrêt" in d.reason
    assert d.rules[0] == "shock"


# --------------------------------------------------------------------------- #
# Propriétés sur TOUTES les combinaisons de faits (1 920)
# --------------------------------------------------------------------------- #

ALL_FACTS = [
    F(deviation=dev, destination_trend=trend, prolonged_stop=stop, vehicle_stopped=still, shock=shock,
      distress=distress, driver_declaration=declared, passenger=resp)
    for dev, trend, stop, still, shock, distress, declared, resp in itertools.product(
        [False, True], list(T), [False, True], [False, True], [False, True], [False, True], [None, *K], list(P)
    )
]


def test_the_matrix_covers_1920_combinations():
    assert len(ALL_FACTS) == 1920


def test_decide_is_deterministic():
    assert all(decide(f) == decide(f) for f in ALL_FACTS)


def test_floors_never_break():
    for f in ALL_FACTS:
        d = decide(f)
        if f.shock or f.distress or f.driver_declaration == K.ACCIDENT:
            assert d.level == L.EMERGENCY, f
        if f.destination_trend == T.MOVING_AWAY:
            assert d.level >= L.ALERT, f
        if f.passenger == P.NEEDS_HELP:
            assert d.level >= L.ALERT, f
        assert d.silent == f.distress, f
        assert d.locked <= (d.level >= L.ALERT), f  # une situation verrouillée est au moins une alerte


def test_every_reason_is_a_single_sentence_starting_with_the_level():
    for f in ALL_FACTS:
        d = decide(f)
        assert d.reason.startswith(LEVEL_FR[d.level] + " : "), f
        assert d.reason.endswith(".") and "\n" not in d.reason, f


def test_the_passengers_ok_never_raises_and_changes_nothing_for_non_reversible_facts():
    for f in ALL_FACTS:
        if f.passenger != P.NOT_ASKED:
            continue
        ok = decide(dataclasses.replace(f, passenger=P.OK)).level
        base = decide(f).level
        assert ok <= base, f
        if f.shock or f.distress or f.driver_declaration in (K.ACCIDENT, K.BREAKDOWN) or f.destination_trend == T.MOVING_AWAY:
            assert ok == base, f


def test_no_response_is_exactly_one_level_up_when_there_is_something_to_escalate():
    for f in ALL_FACTS:
        if f.passenger != P.NOT_ASKED:
            continue
        base = decide(f).level
        silent = decide(dataclasses.replace(f, passenger=P.NO_RESPONSE)).level
        assert silent == (L.NONE if base == L.NONE else L(min(base + 1, L.EMERGENCY))), f


def test_adding_a_fact_never_lowers_the_level():
    for f in ALL_FACTS:
        base = decide(f).level
        for field in ("deviation", "prolonged_stop", "shock", "distress"):
            if not getattr(f, field):
                assert decide(dataclasses.replace(f, **{field: True})).level >= base, (f, field)
        if f.destination_trend != T.MOVING_AWAY:
            assert decide(dataclasses.replace(f, destination_trend=T.MOVING_AWAY)).level >= base, f
        if f.driver_declaration is None:
            for kind in K:
                assert decide(dataclasses.replace(f, driver_declaration=kind)).level >= base, (f, kind)


def test_replacement_only_for_a_declared_breakdown_with_a_stopped_car():
    for f in ALL_FACTS:
        d = decide(f)
        if d.replacement:
            assert f.driver_declaration == K.BREAKDOWN and f.vehicle_stopped, f


# --------------------------------------------------------------------------- #
# Escalation : outils de test
# --------------------------------------------------------------------------- #


class Notifier:
    def __init__(self, fail=()) -> None:
        self.calls: list[tuple[Link, Alert]] = []
        self.fail = set(fail)

    async def __call__(self, link: Link, alert: Alert) -> None:
        if link in self.fail:
            raise RuntimeError("secret : le téléphone est éteint")
        self.calls.append((link, alert))


class FakeWaiter:
    """Ne dort jamais : enregistre le délai demandé et exécute l'action prévue pour cette attente (ex. un acquittement)."""

    def __init__(self, script=None) -> None:
        self.calls: list[float] = []
        self.script = script or []

    async def __call__(self, events, timeout: float) -> None:
        i = len(self.calls)
        self.calls.append(timeout)
        if i < len(self.script) and self.script[i] is not None:
            self.script[i]()


@dataclasses.dataclass
class Result:
    outcome: object
    notifier: Notifier
    waiter: FakeWaiter
    run: EscalationRun

    def __getattr__(self, name):
        return getattr(self.outcome, name)


async def run_chain(decision: Decision, script=None, delays=None, fail=(), ride_id="r1") -> Result:
    notifier, waiter = Notifier(fail), FakeWaiter()
    chain = EscalationChain(notifier, delays, waiter=waiter)
    run = chain.start(Alert.of(ride_id, decision))
    waiter.script = [None if s is None else (lambda s=s: s(run)) for s in (script or [])]
    return Result(await run.result(), notifier, waiter, run)


STOP_SILENT = decide(F(prolonged_stop=True, passenger=P.NO_RESPONSE))  # alerte levable, passager déjà interrogé
AWAY = decide(F(destination_trend=T.MOVING_AWAY))  # alerte verrouillée
SHOCK = decide(F(shock=True))
DISTRESS = decide(F(distress=True))


# --------------------------------------------------------------------------- #
# Plan d'escalade
# --------------------------------------------------------------------------- #


def test_chain_order_is_passenger_driver_contact_operator():
    assert CHAIN_ORDER == (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR)


@pytest.mark.parametrize("level_facts", [F(), F(driver_declaration=K.TRAFFIC), F(prolonged_stop=True), F(driver_declaration=K.BREAKDOWN, vehicle_stopped=True)])
def test_no_escalation_below_alert(level_facts):
    assert plan_for(decide(level_facts)) == ()


def test_plan_of_a_reversible_alert_starts_at_the_driver_because_the_passenger_already_had_his_delay():
    steps = plan_for(STOP_SILENT)
    assert [(s.link, s.delay_s, s.can_close) for s in steps] == [
        (Link.DRIVER, 30.0, True),
        (Link.TRUSTED_CONTACT, 60.0, True),
        (Link.OPERATOR, 0.0, True),
    ]


def test_plan_starts_at_the_passenger_when_he_was_not_already_asked():
    decision = dataclasses.replace(STOP_SILENT, passenger_unresponsive=False)
    assert [(s.link, s.delay_s) for s in plan_for(decision)] == [
        (Link.PASSENGER, 20.0), (Link.DRIVER, 30.0), (Link.TRUSTED_CONTACT, 60.0), (Link.OPERATOR, 0.0),
    ]


def test_plan_of_a_locked_alert_informs_passenger_and_driver_without_waiting():
    steps = plan_for(AWAY)
    assert [(s.link, s.delay_s, s.can_close) for s in steps] == [
        (Link.PASSENGER, 0.0, False),  # prévenu, sans attente : sa parole ne clôt rien
        (Link.DRIVER, 0.0, False),
        (Link.TRUSTED_CONTACT, 60.0, True),  # le proche a son délai pour prendre en charge
        (Link.OPERATOR, 0.0, True),
    ]


def test_delays_are_parameters():
    steps = plan_for(STOP_SILENT, EscalationDelays(passenger_s=1, driver_s=5, contact_s=7))
    assert [s.delay_s for s in steps] == [5, 7, 0]
    for bad in ({"driver_s": -1}, {"contact_s": float("nan")}):
        with pytest.raises(ValueError):
            EscalationDelays(**bad)


# --------------------------------------------------------------------------- #
# Chaîne : traite ou transmet
# --------------------------------------------------------------------------- #


def test_chain_passes_along_until_the_operator_when_nobody_answers():
    async def main():
        out = await run_chain(STOP_SILENT)
        assert [l for l, _ in out.notifier.calls] == [Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR]
        assert out.waiter.calls == [30.0, 60.0]  # les délais du plan, dans l'ordre
        assert out.handled_by == Link.OPERATOR  # l'humain termine toujours la chaîne
        assert out.notified == (Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR) and out.failed == ()

    asyncio.run(main())


def test_chain_stops_at_the_first_link_that_takes_charge():
    async def main():
        out = await run_chain(STOP_SILENT, script=[lambda run: run.acknowledge(Link.DRIVER)])
        assert out.handled_by == Link.DRIVER
        assert out.notified == (Link.DRIVER,)  # ni le proche ni l'opérateur ne sont dérangés
        assert out.waiter.calls == [30.0]

        out = await run_chain(STOP_SILENT, script=[None, lambda run: run.acknowledge(Link.TRUSTED_CONTACT)])
        assert out.handled_by == Link.TRUSTED_CONTACT and out.notified == (Link.DRIVER, Link.TRUSTED_CONTACT)

    asyncio.run(main())


def test_the_alert_handed_to_each_link_carries_the_reason_for_the_trace():
    async def main():
        out = await run_chain(STOP_SILENT, ride_id="r-42")
        alerts = {a for _, a in out.notifier.calls}
        assert len(alerts) == 1
        alert = alerts.pop()
        assert alert.ride_id == "r-42" and alert.level == L.ALERT and alert.decision.reason == STOP_SILENT.reason

    asyncio.run(main())


def test_chain_uses_the_configured_delays():
    async def main():
        out = await run_chain(STOP_SILENT, delays=EscalationDelays(driver_s=2.5, contact_s=4))
        assert out.waiter.calls == [2.5, 4.0]

    asyncio.run(main())


def test_a_locked_alert_cannot_be_closed_by_the_passenger_or_the_driver():
    async def main():
        def passenger_and_driver_say_all_is_well(run):
            assert run.acknowledge(Link.PASSENGER) is False  # enregistré mais sans effet sur la chaîne
            assert run.acknowledge(Link.DRIVER) is False

        out = await run_chain(AWAY, script=[passenger_and_driver_say_all_is_well])
        assert out.notified == (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR)
        assert out.waiter.calls == [60.0]  # la seule attente : le proche
        assert out.handled_by == Link.OPERATOR
        assert out.run.acknowledged == {Link.PASSENGER, Link.DRIVER}

        out = await run_chain(AWAY, script=[lambda run: run.acknowledge(Link.TRUSTED_CONTACT)])
        assert out.handled_by == Link.TRUSTED_CONTACT and Link.OPERATOR not in out.notified  # le proche peut clore

    asyncio.run(main())


def test_an_emergency_never_waits_and_only_humans_can_close_it():
    async def main():
        out = await run_chain(SHOCK)
        assert out.waiter.calls == [] and out.handled_by == Link.OPERATOR
        assert out.notified == tuple(CHAIN_ORDER)

    asyncio.run(main())


def test_an_acknowledgement_that_comes_before_the_links_turn_closes_it_at_once():
    async def main():
        out = await run_chain(STOP_SILENT, script=[lambda run: run.acknowledge(Link.TRUSTED_CONTACT)])
        # le proche a répondu pendant l'attente du chauffeur : à son tour il est prévenu puis clôt, sans attente
        assert out.handled_by == Link.TRUSTED_CONTACT
        assert out.waiter.calls == [30.0] and Link.OPERATOR not in out.notified

    asyncio.run(main())


def test_acknowledging_a_link_that_is_not_in_the_plan_does_nothing():
    async def main():
        out = await run_chain(DISTRESS, script=[])
        assert out.run.acknowledge(Link.PASSENGER) is False and out.run.acknowledge(Link.DRIVER) is False
        assert out.run.acknowledged == frozenset()

    asyncio.run(main())


def test_nothing_happens_below_alert():
    async def main():
        out = await run_chain(decide(F(prolonged_stop=True)))
        assert out.plan == () and out.handled_by is None and out.notified == () and out.notifier.calls == []

    asyncio.run(main())


# --------------------------------------------------------------------------- #
# Défaillances
# --------------------------------------------------------------------------- #


def test_a_failing_notification_does_not_stop_the_chain_nor_make_it_wait(caplog):
    async def main():
        with caplog.at_level(logging.ERROR, logger="rafik.escalation"):
            out = await run_chain(STOP_SILENT, fail={Link.DRIVER})
        assert out.failed == (Link.DRIVER,)
        assert out.notified == (Link.TRUSTED_CONTACT, Link.OPERATOR)  # on passe au suivant
        assert out.waiter.calls == [60.0]  # et on n'a pas attendu un chauffeur qui n'a pas été prévenu

    asyncio.run(main())
    assert "RuntimeError" in caplog.text and "driver" in caplog.text and "r1" in caplog.text
    assert "secret" not in caplog.text  # jamais le contenu


def test_if_the_operator_cannot_be_notified_nobody_is_reported_as_handling_the_alert(caplog):
    async def main():
        with caplog.at_level(logging.ERROR, logger="rafik.escalation"):
            out = await run_chain(SHOCK, fail={Link.OPERATOR})
        assert out.handled_by is None and out.failed == (Link.OPERATOR,)
        assert out.notified == (Link.PASSENGER, Link.DRIVER, Link.TRUSTED_CONTACT)

    asyncio.run(main())


# --------------------------------------------------------------------------- #
# Règle d'or : on accélère, on n'annule jamais
# --------------------------------------------------------------------------- #


def test_there_is_no_way_to_cancel_an_escalation():
    forbidden = {"cancel", "stop", "abort", "dismiss", "close", "kill", "silence", "ignore", "disable"}
    for obj in (EscalationRun, EscalationChain):
        public = {n.lower() for n in dir(obj) if not n.startswith("_")}
        assert not public & forbidden, public & forbidden
    assert hasattr(EscalationRun, "accelerate")


def test_accelerate_moves_on_without_waiting_for_the_delay():
    async def main():
        notifier = Notifier()
        chain = EscalationChain(notifier, EscalationDelays(contact_s=30))  # vrai waiter : 30 s si on n'accélère pas
        run = chain.start(Alert.of("r1", AWAY))
        await asyncio.sleep(0.05)
        notified = {link for link, _ in notifier.calls}
        assert Link.TRUSTED_CONTACT in notified and Link.OPERATOR not in notified  # il attend le proche
        run.accelerate()
        out = await asyncio.wait_for(run.result(), 1)
        assert out.handled_by == Link.OPERATOR and out.accelerated

    asyncio.run(main())


def test_accelerating_also_skips_the_waits_of_the_links_that_come_after():
    async def main():
        out = await run_chain(STOP_SILENT, script=[lambda run: run.accelerate()])  # pendant l'attente du chauffeur
        assert out.waiter.calls == [30.0]  # le proche n'a plus de délai à attendre
        assert out.notified == (Link.DRIVER, Link.TRUSTED_CONTACT, Link.OPERATOR) and out.accelerated

    asyncio.run(main())


def test_a_link_that_cannot_close_never_makes_the_chain_wait_even_with_a_hand_made_plan():
    from app.core.escalation import Step

    class OddChain(EscalationChain):
        def plan(self, decision):  # point d'extension : un plan fait main, avec un délai sur un maillon sans droit
            return (Step(Link.DRIVER, 30.0, can_close=False), Step(Link.OPERATOR, 0.0, can_close=True))

    async def main():
        waiter = FakeWaiter()
        out = await OddChain(Notifier(), waiter=waiter).escalate(Alert.of("r1", AWAY))
        assert waiter.calls == [] and out.notified == (Link.DRIVER, Link.OPERATOR)

    asyncio.run(main())


def test_a_real_acknowledgement_and_a_real_timeout_both_work_with_the_real_waiter():
    async def main():
        notifier = Notifier()
        chain = EscalationChain(notifier, EscalationDelays(driver_s=0.03, contact_s=5))
        run = chain.start(Alert.of("r1", STOP_SILENT))
        await asyncio.sleep(0.15)  # le chauffeur n'a pas répondu dans ses 0,03 s : le proche est prévenu
        assert [l for l, _ in notifier.calls] == [Link.DRIVER, Link.TRUSTED_CONTACT]
        assert run.acknowledge(Link.TRUSTED_CONTACT)
        out = await asyncio.wait_for(run.result(), 1)
        assert out.handled_by == Link.TRUSTED_CONTACT

    asyncio.run(main())


def test_giving_up_waiting_for_the_result_does_not_cancel_the_escalation():
    async def main():
        notifier = Notifier()
        chain = EscalationChain(notifier, EscalationDelays(contact_s=5))
        run = chain.start(Alert.of("r1", AWAY))
        waiter_task = asyncio.create_task(run.result())
        await asyncio.sleep(0.05)
        waiter_task.cancel()  # celui qui attendait le résultat part…
        await asyncio.sleep(0.01)
        run.acknowledge(Link.TRUSTED_CONTACT)  # …l'escalade, elle, continue et peut encore être traitée
        out = await asyncio.wait_for(run.result(), 1)
        assert out.handled_by == Link.TRUSTED_CONTACT

    asyncio.run(main())


# --------------------------------------------------------------------------- #
# Pas de LLM
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("module", ["alerts.py", "escalation.py"])
def test_the_alert_modules_import_no_llm_nor_agent_code(module):
    source = (Path(__file__).parent.parent / "app" / "core" / module).read_text(encoding="utf-8")
    imported = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(("." * node.level) + (node.module or ""))
    banned = ("llm", "agents", "anthropic", "openai", "genai", "gemini", "google")
    assert not [m for m in imported if any(b in m.lower() for b in banned)], imported
