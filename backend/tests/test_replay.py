"""Tests du rejeu GPS (A-05).

Lancer depuis backend/ :  python -m pytest
Le temps est contrôlé par une fausse `sleep` injectée : les tests ne dépendent pas de l'horloge.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.rooms import Connection, RoomManager
from app.geo.replay import (
    DATA_DIR,
    DEFAULT_INTERVAL_S,
    GpsReplayer,
    GpsSample,
    ReplayError,
    ReplayState,
    Route,
    RouteError,
    bearing_deg,
    haversine_m,
    load_route,
)
from app.main import create_app
from app.protocol import Role, VehiclePosition, dump, parse_server_message

RIDE = "r1"


# --------------------------------------------------------------------------- #
# Outils
# --------------------------------------------------------------------------- #


def make_route(n: int = 5, name: str = "t") -> Route:
    return Route(name, tuple((36.8 + i * 0.0002, 10.18 + i * 0.0001) for i in range(n)))


def line(*pts: tuple[float, float], name: str = "t") -> Route:
    return Route(name, tuple(pts))


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(data)


class InstantSleep:
    """Remplace asyncio.sleep : enregistre les délais demandés et rend la main sans attendre."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        await asyncio.sleep(0)


class StepSleep:
    """Chaque attente du rejeu reste bloquée jusqu'à ce que le test la libère : un point par `release()`."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self._permits = asyncio.Semaphore(0)

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        await self._permits.acquire()

    def release(self, n: int = 1) -> None:
        for _ in range(n):
            self._permits.release()


class Harness:
    """Un rejeu, une salle avec un passager (fausse socket) et un puits qui enregistre les échantillons."""

    def __init__(self, route: Route, sleep=None, **kwargs) -> None:
        self.rooms = RoomManager()
        self.socket = FakeSocket()
        self.rooms.join(Connection(ws=self.socket, ride_id=RIDE, role=Role.PASSENGER))
        self.samples: list[GpsSample] = []
        self.sleep = sleep if sleep is not None else InstantSleep()
        self.replayer = GpsReplayer(
            RIDE, route, self.rooms, on_position=self._sink, sleep=self.sleep, **kwargs
        )

    async def _sink(self, sample: GpsSample) -> None:
        self.samples.append(sample)

    @property
    def messages(self) -> list[VehiclePosition]:
        return [parse_server_message(s) for s in self.socket.sent]

    @property
    def coords(self) -> list[tuple[float, float]]:
        return [(s.lat, s.lon) for s in self.samples]


async def settle() -> None:
    """Laisse le rejeu aller au bout de ce qu'il peut faire (utile pour vérifier qu'il NE fait rien)."""
    await asyncio.sleep(0.02)


# --------------------------------------------------------------------------- #
# Trajet
# --------------------------------------------------------------------------- #


def test_bundled_route_loads_and_has_realistic_spacing():
    route = load_route(DATA_DIR / "route_normal.json")
    assert route.name == "route_normal"
    assert len(route.points) >= 50
    steps = [haversine_m(a, b) for a, b in zip(route.points, route.points[1:])]
    # à 1,5 s par point, 5 à 30 m d'écart = 3 à 20 m/s (12 à 72 km/h) : une vitesse de ville crédible
    assert all(5 <= s <= 30 for s in steps), (min(steps), max(steps))


@pytest.mark.parametrize(
    "content",
    [
        "{pas du json",
        "[]",
        '{"name": "x"}',
        '{"points": "abc"}',
        '{"points": [[36.8, 10.18]]}',  # un seul point
        '{"points": [[36.8, 10.18], [91, 10.18]]}',  # latitude hors limites
        '{"points": [[36.8, 10.18], [36.8, 181]]}',  # longitude hors limites
        '{"points": [[36.8, 10.18], [36.8]]}',  # point incomplet
        '{"points": [[36.8, 10.18], ["a", "b"]]}',  # pas des nombres
        '{"points": [[36.8, 10.18], [true, false]]}',  # booléens
        '{"points": [[36.8, 10.18], 5]}',
    ],
)
def test_invalid_route_files_raise_route_error(tmp_path, content):
    f = tmp_path / "bad.json"
    f.write_text(content, encoding="utf-8")
    with pytest.raises(RouteError):
        load_route(f)


def test_missing_route_file_raises_route_error(tmp_path):
    with pytest.raises(RouteError):
        load_route(tmp_path / "absent.json")


def test_route_name_defaults_to_file_name(tmp_path):
    f = tmp_path / "deviation.json"
    f.write_text('{"points": [[36.8, 10.18], [36.81, 10.18]]}', encoding="utf-8")
    assert load_route(f).name == "deviation"


def test_haversine_and_bearing_known_values():
    assert haversine_m((36.8, 10.18), (36.801, 10.18)) == pytest.approx(111.19, rel=1e-3)
    assert haversine_m((36.8, 10.18), (36.8, 10.18)) == 0
    a = (36.8, 10.18)
    assert bearing_deg(a, (36.801, 10.18)) == pytest.approx(0, abs=0.01)  # nord
    assert bearing_deg(a, (36.8, 10.181)) == pytest.approx(90, abs=0.1)  # est
    assert bearing_deg(a, (36.799, 10.18)) == pytest.approx(180, abs=0.01)  # sud
    assert bearing_deg(a, (36.8, 10.179)) == pytest.approx(270, abs=0.1)  # ouest


# --------------------------------------------------------------------------- #
# Émission : ordre, fin, contenu
# --------------------------------------------------------------------------- #


def test_replay_emits_every_point_in_order_then_finishes():
    async def scenario():
        route = make_route(6)
        h = Harness(route)
        assert h.replayer.state is ReplayState.IDLE
        h.replayer.start()
        await h.replayer.wait()
        assert h.coords == list(route.points)  # tous les points, dans l'ordre
        assert [(m.lat, m.lon) for m in h.messages] == list(route.points)  # idem côté mobile
        assert h.replayer.state is ReplayState.FINISHED
        assert h.sleep.delays == [DEFAULT_INTERVAL_S] * 5  # une attente entre points, pas après le dernier
        await settle()
        assert len(h.samples) == 6  # et plus rien ensuite

    asyncio.run(scenario())


def test_each_position_is_sent_to_the_room_as_a_valid_vehicle_position():
    async def scenario():
        h = Harness(make_route(3))
        h.replayer.start()
        await h.replayer.wait()
        raw = json.loads(h.socket.sent[1])
        assert raw["type"] == "vehicle_position"
        assert set(raw) == {"type", "lat", "lon", "speed_mps", "heading_deg", "ts"}
        # la salle est celle de la course : un autre ride_id ne reçoit rien
        other = FakeSocket()
        h.rooms.join(Connection(ws=other, ride_id="autre", role=Role.PASSENGER))
        assert other.sent == []

    asyncio.run(scenario())


def test_replay_without_anyone_in_the_room_still_runs_to_the_end():
    async def scenario():
        samples = []

        async def sink(s):
            samples.append(s)

        r = GpsReplayer("vide", make_route(4), RoomManager(), on_position=sink, sleep=InstantSleep())
        r.start()
        await r.wait()
        assert len(samples) == 4 and r.state is ReplayState.FINISHED

    asyncio.run(scenario())


def test_speed_and_heading_are_computed_between_two_points():
    async def scenario():
        route = line((36.8, 10.18), (36.801, 10.18), (36.801, 10.18), (36.802, 10.18))
        h = Harness(route)
        h.replayer.start()
        await h.replayer.wait()
        first, moving, stopped, moving_again = h.samples
        assert first.speed_mps == 0 and first.heading_deg is None  # au départ : ni vitesse ni cap
        assert moving.speed_mps == pytest.approx(111.19 / DEFAULT_INTERVAL_S, rel=1e-3)
        assert moving.heading_deg == pytest.approx(0, abs=0.1)
        assert stopped.speed_mps == 0  # même point deux fois : arrêt
        assert stopped.heading_deg == moving.heading_deg  # le cap est conservé à l'arrêt
        assert moving_again.speed_mps == pytest.approx(moving.speed_mps)

    asyncio.run(scenario())


def test_heading_is_never_360_even_when_rounding_reaches_it():
    async def scenario():
        # cap réel ≈ 359,97° : arrondi à 0,1 il donnerait 360.0, valeur interdite par le contrat
        h = Harness(line((36.8, 10.18), (36.801, 10.179999345)))
        h.replayer.start()
        await h.replayer.wait()
        assert len(h.samples) == 2 and h.replayer.state is ReplayState.FINISHED
        assert 0 <= h.samples[1].heading_deg < 360
        assert 0 <= h.messages[1].heading_deg < 360

    asyncio.run(scenario())


def test_timestamps_are_aware_and_never_go_backwards():
    async def scenario():
        h = Harness(make_route(5))
        h.replayer.start()
        await h.replayer.wait()
        stamps = [s.ts for s in h.samples]
        assert all(t.tzinfo is not None for t in stamps)
        assert stamps == sorted(stamps)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Facteur de vitesse
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("factor", [1, 2, 5])
def test_speed_factor_shortens_the_wait_but_not_the_vehicle_speed(factor):
    async def scenario():
        route = make_route(4)
        h = Harness(route, speed_factor=factor)
        h.replayer.start()
        await h.replayer.wait()
        assert h.sleep.delays == pytest.approx([DEFAULT_INTERVAL_S / factor] * 3)
        assert all(s.speed_factor == factor for s in h.samples)
        # la vitesse du véhicule ne dépend pas du facteur (même valeur qu'à x1)
        expected = haversine_m(route.points[0], route.points[1]) / DEFAULT_INTERVAL_S
        assert h.samples[1].speed_mps == pytest.approx(expected, abs=0.01)

    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [0, 3, 10, -1, 1.5, True, "x2", None])
def test_unauthorised_speed_factor_is_refused(bad):
    with pytest.raises(ReplayError):
        GpsReplayer(RIDE, make_route(), RoomManager(), speed_factor=bad)
    r = GpsReplayer(RIDE, make_route(), RoomManager())
    with pytest.raises(ReplayError):
        r.set_speed(bad)
    assert r.speed_factor == 1  # inchangé après un refus


@pytest.mark.parametrize("bad", [0, -1.0])
def test_non_positive_interval_is_refused(bad):
    with pytest.raises(ReplayError):
        GpsReplayer(RIDE, make_route(), RoomManager(), interval_s=bad)


def test_speed_can_change_while_running():
    async def scenario():
        sleep = StepSleep()
        h = Harness(make_route(5), sleep=sleep)
        h.replayer.start()
        await settle()
        assert sleep.delays == [1.5]
        h.replayer.set_speed(5)
        sleep.release()
        await settle()
        assert sleep.delays == pytest.approx([1.5, 0.3])  # dès l'attente suivante
        assert [s.speed_factor for s in h.samples] == [1, 5]
        await h.replayer.stop()

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Pause, reprise, arrêt
# --------------------------------------------------------------------------- #


def test_pause_emits_nothing_and_resume_continues_without_repeat_or_skip():
    async def scenario():
        route = make_route(6)
        sleep = StepSleep()
        h = Harness(route, sleep=sleep)
        h.replayer.start()
        await settle()
        assert len(h.samples) == 1  # le premier point part tout de suite
        sleep.release()
        await settle()
        assert len(h.samples) == 2

        h.replayer.pause()
        assert h.replayer.state is ReplayState.PAUSED
        sleep.release()  # l'attente en cours se termine...
        await settle()
        assert len(h.samples) == 2  # ...mais rien n'est émis pendant la pause
        sleep.release(3)
        await settle()
        assert len(h.samples) == 2

        h.replayer.resume()
        assert h.replayer.state is ReplayState.RUNNING
        await settle()
        sleep.release(10)
        await h.replayer.wait()
        assert h.coords == list(route.points)  # ni doublon ni trou
        assert h.replayer.state is ReplayState.FINISHED

    asyncio.run(scenario())


def test_pause_and_resume_are_idempotent():
    async def scenario():
        sleep = StepSleep()
        h = Harness(make_route(4), sleep=sleep)
        h.replayer.resume()  # rien à reprendre
        h.replayer.pause()  # rien à mettre en pause
        assert h.replayer.state is ReplayState.IDLE
        h.replayer.start()
        h.replayer.pause()
        h.replayer.pause()
        assert h.replayer.state is ReplayState.PAUSED
        h.replayer.resume()
        h.replayer.resume()
        assert h.replayer.state is ReplayState.RUNNING
        await h.replayer.stop()

    asyncio.run(scenario())


def test_stop_halts_emission_and_is_idempotent():
    async def scenario():
        sleep = StepSleep()
        h = Harness(make_route(6), sleep=sleep)
        h.replayer.start()
        await settle()
        sleep.release()
        await settle()
        assert len(h.samples) == 2

        await h.replayer.stop()
        assert h.replayer.state is ReplayState.STOPPED
        sleep.release(10)
        await settle()
        assert len(h.samples) == 2  # plus rien après l'arrêt
        await h.replayer.stop()  # deuxième arrêt sans effet
        h.replayer.pause()
        h.replayer.resume()
        assert h.replayer.state is ReplayState.STOPPED

    asyncio.run(scenario())


def test_stop_works_while_paused():
    async def scenario():
        sleep = StepSleep()
        h = Harness(make_route(6), sleep=sleep)
        h.replayer.start()
        await settle()
        h.replayer.pause()
        sleep.release()
        await settle()
        await h.replayer.stop()
        assert h.replayer.state is ReplayState.STOPPED
        assert len(h.samples) == 1

    asyncio.run(scenario())


def test_start_twice_does_not_duplicate_points():
    async def scenario():
        route = make_route(5)
        h = Harness(route)
        h.replayer.start()
        h.replayer.start()  # double clic sur le bouton de démo
        await h.replayer.wait()
        assert h.coords == list(route.points)

    asyncio.run(scenario())


def test_start_after_stop_or_finish_replays_from_the_first_point():
    async def scenario():
        route = make_route(4)
        h = Harness(route)
        h.replayer.start()
        await h.replayer.wait()
        h.samples.clear()
        h.replayer.start()  # après une fin
        await h.replayer.wait()
        assert h.coords == list(route.points)
        assert h.samples[0].speed_mps == 0 and h.samples[0].heading_deg is None  # départ propre

        sleep = StepSleep()
        h2 = Harness(route, sleep=sleep)
        h2.replayer.start()
        await settle()
        await h2.replayer.stop()
        h2.samples.clear()
        h2.replayer.start()  # après un arrêt
        await settle()
        assert h2.coords == [route.points[0]]
        await h2.replayer.stop()

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Changement de trajet en cours de route (déviation)
# --------------------------------------------------------------------------- #

A = line(*[(36.8, 10.18 + i * 0.0002) for i in range(6)], name="A")  # droite vers l'est
NORTH = [(36.8 + k * 0.0002, 10.1804) for k in range(1, 4)]  # départ de A[2] vers le nord


async def play_then_switch(h: Harness, sleep: StepSleep, route: Route, after: int = 3) -> None:
    """Joue `after` points du trajet courant, puis bascule et laisse finir."""
    h.replayer.start()
    await settle()
    for _ in range(after - 1):
        sleep.release()
        await settle()
    assert len(h.samples) == after
    h.replayer.switch_route(route)
    sleep.release(100)
    await h.replayer.wait()


def test_switch_route_continues_from_the_nearest_point_of_a_route_sharing_the_start():
    async def scenario():
        sleep = StepSleep()
        h = Harness(A, sleep=sleep)
        b = line(*A.points[:3], *NORTH, name="B")  # même début que A, puis diverge
        await play_then_switch(h, sleep, b)
        # A0 A1 A2 puis B3 B4 B5 : pas de retour au début, pas de doublon de A2
        assert h.coords == [*A.points[:3], *NORTH]
        assert h.replayer.route.name == "B"

    asyncio.run(scenario())


def test_switch_route_skips_the_point_where_the_car_already_is():
    async def scenario():
        sleep = StepSleep()
        h = Harness(A, sleep=sleep)
        b = line(A.points[2], *NORTH, name="B")  # le nouveau trajet commence là où est la voiture
        await play_then_switch(h, sleep, b)
        assert h.coords == [*A.points[:3], *NORTH]
        assert all(s.speed_mps > 0 for s in h.samples[1:])  # aucun faux arrêt

    asyncio.run(scenario())


def test_switch_route_starting_elsewhere_begins_at_its_closest_point():
    async def scenario():
        sleep = StepSleep()
        h = Harness(A, sleep=sleep)
        b = line(*NORTH, (36.8008, 10.1804), name="B")  # démarre à ~22 m de la voiture
        await play_then_switch(h, sleep, b)
        assert h.coords == [*A.points[:3], *b.points]

    asyncio.run(scenario())


def test_switch_route_while_paused_takes_effect_on_resume():
    async def scenario():
        sleep = StepSleep()
        h = Harness(A, sleep=sleep)
        b = line(*A.points[:3], *NORTH, name="B")
        h.replayer.start()
        await settle()
        sleep.release(2)
        await settle()
        assert len(h.samples) == 3
        h.replayer.pause()
        h.replayer.switch_route(b)
        sleep.release(5)
        await settle()
        assert len(h.samples) == 3  # toujours en pause
        h.replayer.resume()
        sleep.release(100)
        await h.replayer.wait()
        assert h.coords == [*A.points[:3], *NORTH]

    asyncio.run(scenario())


def test_switch_route_to_a_route_whose_end_is_where_the_car_is_just_finishes():
    async def scenario():
        sleep = StepSleep()
        h = Harness(A, sleep=sleep)
        b = line((36.7998, 10.1804), A.points[2], name="B")  # son dernier point = la voiture
        await play_then_switch(h, sleep, b)
        assert h.coords == list(A.points[:3])  # rien de plus à émettre
        assert h.replayer.state is ReplayState.FINISHED

    asyncio.run(scenario())


def test_switch_route_during_the_sending_of_a_position_does_not_skip_a_point():
    async def scenario():
        h = Harness(A)
        b = line(*A.points[:3], *NORTH, name="B")

        async def sink_that_switches(s: GpsSample) -> None:
            h.samples.append(s)
            if len(h.samples) == 3:  # on bascule PENDANT l'émission du 3e point
                h.replayer.switch_route(b)

        h.replayer._on_position = sink_that_switches
        h.replayer.start()
        await h.replayer.wait()
        assert h.coords == [*A.points[:3], *NORTH]  # B3 n'est pas sauté

    asyncio.run(scenario())


def test_switch_route_before_start_is_used_by_start():
    async def scenario():
        h = Harness(A)
        b = make_route(3, "B")
        h.replayer.switch_route(b)
        assert h.replayer.route is b
        h.replayer.start()
        await h.replayer.wait()
        assert h.coords == list(b.points)

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Transmission au service géo
# --------------------------------------------------------------------------- #


def test_geo_sink_receives_the_same_positions_as_the_mobiles_in_the_same_order():
    async def scenario():
        h = Harness(make_route(6))
        h.replayer.start()
        await h.replayer.wait()
        assert [(m.lat, m.lon, m.speed_mps, m.heading_deg, m.ts) for m in h.messages] == [
            (s.lat, s.lon, s.speed_mps, s.heading_deg, s.ts) for s in h.samples
        ]
        assert all(s.ride_id == RIDE for s in h.samples)

    asyncio.run(scenario())


def test_slow_geo_sink_does_not_reorder_positions():
    async def scenario():
        seen: list[float] = []

        async def slow_sink(s: GpsSample) -> None:
            # plus on avance, plus le service géo répond vite : un envoi non attendu se doublerait
            await asyncio.sleep(max(0.0, 0.04 - 0.008 * len(seen)))
            seen.append(s.lat)

        route = make_route(6)
        r = GpsReplayer(RIDE, route, RoomManager(), on_position=slow_sink, sleep=InstantSleep())
        r.start()
        await r.wait()
        assert seen == [p[0] for p in route.points]

    asyncio.run(scenario())


def test_failing_geo_sink_does_not_stop_the_replay_and_logs_without_content(caplog):
    async def scenario():
        async def broken(s: GpsSample) -> None:
            raise RuntimeError("secret 36.8065")

        h = Harness(make_route(4))
        h.replayer._on_position = broken
        h.replayer.start()
        await h.replayer.wait()
        assert len(h.messages) == 4  # les mobiles reçoivent tout
        assert h.replayer.state is ReplayState.FINISHED

    with caplog.at_level(logging.WARNING, logger="rafik.replay"):
        asyncio.run(scenario())
    assert "RuntimeError" in caplog.text and RIDE in caplog.text
    assert "secret" not in caplog.text and "36.80" not in caplog.text


def test_failing_broadcast_still_feeds_the_geo_service():
    async def scenario():
        h = Harness(make_route(3))

        async def boom(*a, **k):
            raise RuntimeError("salle cassée")

        h.rooms.broadcast = boom
        h.replayer.start()
        await h.replayer.wait()
        assert len(h.samples) == 3 and h.replayer.state is ReplayState.FINISHED

    asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Contrat : vehicle_position
# --------------------------------------------------------------------------- #

TS = "2026-12-13T09:41:07Z"


def test_vehicle_position_round_trips_and_omits_empty_fields():
    msg = VehiclePosition(lat=36.8, lon=10.18, ts=TS)
    assert json.loads(dump(msg)) == {"type": "vehicle_position", "lat": 36.8, "lon": 10.18, "ts": "2026-12-13T09:41:07Z"}
    full = {"type": "vehicle_position", "lat": 36.8, "lon": 10.18, "speed_mps": 10.0, "heading_deg": 62.5, "ts": TS}
    assert parse_server_message(json.dumps(full)).heading_deg == 62.5


@pytest.mark.parametrize(
    "patch",
    [{"heading_deg": 360}, {"heading_deg": -1}, {"speed_mps": -0.1}, {"lat": 91}, {"lon": 181}, {"ts": "2026-12-13T09:41:07"}, {"x": 1}],
)
def test_invalid_vehicle_position_is_rejected(patch):
    raw = {"type": "vehicle_position", "lat": 36.8, "lon": 10.18, "ts": TS} | patch
    with pytest.raises(ValidationError):
        parse_server_message(json.dumps(raw))


def test_a_client_cannot_send_vehicle_position():
    with TestClient(create_app()) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "join", "protocol_version": 1, "course_id": "r-x", "role": "driver", "user_id": "u1"})
        assert ws.receive_json()["type"] == "joined"
        ws.send_json({"type": "vehicle_position", "lat": 36.8, "lon": 10.18, "ts": TS})
        err = ws.receive_json()
        assert err["type"] == "error" and err["code"] == "invalid_message"


# --------------------------------------------------------------------------- #
# Vérification de bout en bout : un client WebSocket voit la voiture avancer
# --------------------------------------------------------------------------- #


def test_websocket_client_receives_positions_that_advance_along_the_route():
    route = make_route(6)
    with TestClient(create_app()) as client:  # un seul event loop : celui de l'application
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "join", "protocol_version": 1, "course_id": "r-e2e", "role": "passenger", "user_id": "u1"})
            assert ws.receive_json()["type"] == "joined"

            replayer = GpsReplayer("r-e2e", route, client.app.state.rooms, interval_s=0.01)
            client.portal.call(replayer.start)
            received = [ws.receive_json() for _ in route.points]
            client.portal.call(replayer.wait)

            messages = [parse_server_message(json.dumps(m)) for m in received]
            assert all(isinstance(m, VehiclePosition) for m in messages)
            assert [(m.lat, m.lon) for m in messages] == list(route.points)  # dans l'ordre, jusqu'au bout
            lats = [m.lat for m in messages]
            assert lats == sorted(lats) and len(set(lats)) == len(lats)  # la voiture avance
            assert messages[0].speed_mps == 0 and all(m.speed_mps > 0 for m in messages[1:])
            assert replayer.state is ReplayState.FINISHED


# --------------------------------------------------------------------------- #
# Immobilisation du véhicule (hold / release) et horloge injectable (A-07)
# --------------------------------------------------------------------------- #


def test_hold_repeats_the_position_with_zero_speed_and_release_continues_from_there():
    async def scenario():
        route = make_route(8)
        sleep = StepSleep()
        h = Harness(route, sleep=sleep)
        h.replayer.start()
        await settle()
        sleep.release(2)
        await settle()
        assert h.coords == list(route.points[:3])

        h.replayer.hold()
        assert h.replayer.holding
        sleep.release(3)
        await settle()
        held = h.samples[3:]
        assert len(held) >= 3
        assert all((s.lat, s.lon) == route.points[2] for s in held)  # toujours au même endroit
        assert all(s.speed_mps == 0 for s in held)
        assert all(s.heading_deg == h.samples[2].heading_deg for s in held)  # cap conservé
        assert [(m.lat, m.lon) for m in h.messages][3:] == [route.points[2]] * len(held)  # côté mobile aussi

        h.replayer.release()
        assert not h.replayer.holding
        sleep.release(100)
        await h.replayer.wait()
        moving = h.coords[3 + len(held):]
        assert moving == list(route.points[3:])  # ni saut ni répétition après le redémarrage
        assert h.replayer.state is ReplayState.FINISHED

    asyncio.run(scenario())


def test_hold_has_no_effect_when_the_replay_is_not_running_and_start_clears_it():
    async def scenario():
        h = Harness(make_route(4))
        h.replayer.hold()  # pas démarré
        assert not h.replayer.holding
        h.replayer.start()
        await h.replayer.wait()
        h.replayer.hold()  # terminé
        assert not h.replayer.holding

        sleep = StepSleep()
        h2 = Harness(make_route(4), sleep=sleep)
        h2.replayer.start()
        await settle()
        h2.replayer.hold()
        await h2.replayer.stop()
        h2.replayer.start()  # un nouveau départ n'hérite pas de l'immobilisation
        assert not h2.replayer.holding
        await h2.replayer.stop()

    asyncio.run(scenario())


def test_hold_keeps_the_pause_working():
    async def scenario():
        sleep = StepSleep()
        h = Harness(make_route(6), sleep=sleep)
        h.replayer.start()
        await settle()
        h.replayer.hold()
        h.replayer.pause()
        sleep.release(5)
        await settle()
        assert len(h.samples) == 1  # en pause : rien, même immobilisé
        await h.replayer.stop()

    asyncio.run(scenario())


def test_injected_clock_gives_reproducible_timestamps():
    from datetime import datetime, timedelta, timezone

    async def scenario():
        base = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
        ticks = iter(base + timedelta(seconds=1.5 * i) for i in range(100))
        h = Harness(make_route(4), clock=lambda: next(ticks))
        h.replayer.start()
        await h.replayer.wait()
        assert [s.ts for s in h.samples] == [base + timedelta(seconds=1.5 * i) for i in range(4)]

    asyncio.run(scenario())
