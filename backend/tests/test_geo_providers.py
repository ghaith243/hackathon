"""Tests du service géospatial (A-12) : fournisseurs OSM / fake, planificateur d'itinéraire, géocodage.

Aucun réseau : `httpx.MockTransport` rejoue des réponses écrites à la main (tests/fixtures/geo/*.json) au
format des vraies API (OSRM, Nominatim jsonv2, Overpass). Horloge et sommeil sont injectés : le limiteur
d'1 requête/seconde et le TTL du cache se testent sans attendre.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from app.geo import geocoding
from app.geo.providers import (
    FakeGeoProvider,
    GeoProvider,
    GeoProviderError,
    Landmark,
    OsmProvider,
    PlaceHit,
    get_provider,
)
from app.geo.providers.base import distance_m
from app.geo.providers.osm import DEFAULT_USER_AGENT
from app.geo.routing import RoutePlanner, distance_to_polyline_m, project_on_polyline

FIXTURES = Path(__file__).parent / "fixtures" / "geo"

ORIGIN = (36.8065, 10.1815)
DESTINATION = (36.8450, 10.2150)


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def json_response(name: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=load(name))


class FakeTime:
    """Horloge manuelle : `sleep` fait avancer le temps et mémorise la durée demandée."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, duration: float) -> None:
        self.sleeps.append(duration)
        self.now += duration


@dataclass
class Env:
    provider: OsmProvider
    requests: list[httpx.Request] = field(default_factory=list)
    time: FakeTime = field(default_factory=FakeTime)


def make_env(handler: Callable[[httpx.Request], httpx.Response], **kwargs: Any) -> Env:
    """OsmProvider branché sur un transport factice ; `env.requests` enregistre chaque requête reçue."""
    time = FakeTime()
    requests: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(recording))
    provider = OsmProvider(client, clock=time.clock, sleep=time.sleep, **kwargs)
    return Env(provider=provider, requests=requests, time=time)


def route_handler(request: httpx.Request) -> httpx.Response:
    return json_response("osrm_route.json")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Les variables RAFIK_* de la machine ne doivent pas influencer les tests."""
    for name in ("RAFIK_USER_AGENT", "RAFIK_OSRM_URL", "RAFIK_NOMINATIM_URL", "RAFIK_OVERPASS_URL", "RAFIK_GEO_PROVIDER"):
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------------- #
# OSRM : itinéraires
# --------------------------------------------------------------------------- #


def test_osrm_principal_et_deux_alternatives_ordre_lon_lat_et_unites() -> None:
    env = make_env(route_handler)
    options = asyncio.run(env.provider.route(ORIGIN, DESTINATION))

    assert len(options) == 3  # principal + 2 alternatives
    primary = options[0]
    # GeoJSON est en [lon, lat] : nos points doivent être en (lat, lon).
    assert primary.points[0] == (36.8065, 10.1815)
    assert primary.points[-1] == (36.8450, 10.2150)
    # mètres -> km, secondes -> minutes
    assert primary.distance_km == pytest.approx(5.3214)
    assert primary.duration_min == pytest.approx(612.8 / 60)
    assert options[1].distance_km == pytest.approx(5.8702)
    assert options[2].duration_min == pytest.approx(745.0 / 60)

    # La requête envoyée à OSRM est, elle aussi, en lon,lat.
    (request,) = env.requests
    assert request.url.host == "router.project-osrm.org"
    assert request.url.path == "/route/v1/driving/10.1815,36.8065;10.215,36.845"
    assert request.url.params["overview"] == "full"
    assert request.url.params["geometries"] == "geojson"
    assert request.url.params["alternatives"] == "true"


def test_osrm_sans_alternatives_ne_garde_que_le_principal() -> None:
    env = make_env(route_handler)  # le serveur en renvoie 3 même si on n'en veut pas
    options = asyncio.run(env.provider.route(ORIGIN, DESTINATION, alternatives=False))
    assert len(options) == 1
    assert env.requests[0].url.params["alternatives"] == "false"


def test_osrm_ne_garde_que_deux_alternatives() -> None:
    payload = load("osrm_route.json")
    payload["routes"].append(payload["routes"][2])  # 4 itinéraires renvoyés
    env = make_env(lambda request: httpx.Response(200, json=payload))
    assert len(asyncio.run(env.provider.route(ORIGIN, DESTINATION))) == 3


def test_osrm_url_configurable_par_variable_denvironnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAFIK_OSRM_URL", "http://localhost:5000/")
    env = make_env(route_handler)
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert env.requests[0].url.host == "localhost"
    assert env.requests[0].url.port == 5000
    assert env.requests[0].url.path.startswith("/route/v1/driving/")


def test_osrm_noroute_leve_geoprovidererror() -> None:
    env = make_env(lambda request: json_response("osrm_noroute.json"))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #


def test_cache_deuxieme_appel_identique_une_seule_requete() -> None:
    env = make_env(route_handler)
    first = asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    second = asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 1
    assert first == second


def test_cache_arrondi_a_5_decimales() -> None:
    env = make_env(route_handler)
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    asyncio.run(env.provider.route((ORIGIN[0] + 1e-7, ORIGIN[1] - 1e-7), DESTINATION))  # ~1 cm d'écart
    assert len(env.requests) == 1
    asyncio.run(env.provider.route((ORIGIN[0] + 1e-4, ORIGIN[1]), DESTINATION))  # ~11 m : autre clé
    assert len(env.requests) == 2


def test_cache_expire_apres_le_ttl() -> None:
    env = make_env(route_handler, cache_ttl_s=600)
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    env.time.now += 599
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 1
    env.time.now += 2  # 601 s après la première réponse
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 2


def test_cache_ne_memorise_pas_les_erreurs() -> None:
    responses = [httpx.Response(500), httpx.Response(500), httpx.Response(200, json=load("osrm_route.json"))]
    env = make_env(lambda request: responses.pop(0))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(asyncio.run(env.provider.route(ORIGIN, DESTINATION))) == 3  # le service est revenu


def test_cache_alternatives_et_sans_alternatives_sont_distincts() -> None:
    env = make_env(route_handler)
    asyncio.run(env.provider.route(ORIGIN, DESTINATION, alternatives=True))
    asyncio.run(env.provider.route(ORIGIN, DESTINATION, alternatives=False))
    assert len(env.requests) == 2


# --------------------------------------------------------------------------- #
# User-Agent et limiteur de débit Nominatim
# --------------------------------------------------------------------------- #


def test_user_agent_present_et_sans_information_personnelle() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))
    asyncio.run(env.provider.search_place("pharmacie"))
    agent = env.requests[0].headers["user-agent"]
    assert agent == DEFAULT_USER_AGENT == env.provider.user_agent
    assert agent and "@" not in agent and "http" not in agent
    assert env.requests[0].headers["accept"] == "application/json"


def test_user_agent_configurable_par_environnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAFIK_USER_AGENT", "RafikTest/9.9")
    env = make_env(route_handler)
    asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert env.requests[0].headers["user-agent"] == "RafikTest/9.9"


def test_nominatim_au_plus_une_requete_par_seconde() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response("nominatim_reverse.json" if request.url.path == "/reverse" else "nominatim_search.json")

    env = make_env(handler)

    async def scenario() -> None:
        await env.provider.search_place("pharmacie")
        await env.provider.search_place("cafe")
        await env.provider.reverse_geocode(ORIGIN)

    asyncio.run(scenario())
    assert len(env.requests) == 3
    assert env.time.sleeps == pytest.approx([1.0, 1.0])  # rien avant la 1re, 1 s avant chacune des suivantes


def test_nominatim_limiteur_tient_compte_du_temps_deja_ecoule() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))
    asyncio.run(env.provider.search_place("pharmacie"))
    env.time.now += 0.4
    asyncio.run(env.provider.search_place("cafe"))
    assert env.time.sleeps == pytest.approx([0.6])
    env.time.now += 5
    asyncio.run(env.provider.search_place("banque"))
    assert env.time.sleeps == pytest.approx([0.6])  # 5 s se sont écoulées : pas d'attente


def test_nominatim_requetes_concurrentes_sont_espacees() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))

    async def scenario() -> None:
        await asyncio.gather(*(env.provider.search_place(f"lieu {i}") for i in range(3)))

    asyncio.run(scenario())
    assert env.time.sleeps == pytest.approx([1.0, 1.0])


def test_osrm_et_overpass_ne_passent_pas_par_le_limiteur_nominatim() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "overpass-api.de":
            return json_response("overpass_landmarks.json")
        return json_response("osrm_route.json")

    env = make_env(handler)

    async def scenario() -> None:
        await env.provider.route(ORIGIN, DESTINATION)
        await env.provider.nearby_landmarks(ORIGIN)
        await env.provider.route(DESTINATION, ORIGIN)

    asyncio.run(scenario())
    assert env.time.sleeps == []


# --------------------------------------------------------------------------- #
# Erreurs : délai, HTTP 500, JSON invalide
# --------------------------------------------------------------------------- #


def test_delai_depasse_une_seule_retentative_puis_geoprovidererror() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("trop lent", request=request)

    env = make_env(handler, retry_delay_s=0.3)
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 2  # 1 appel + 1 retentative, pas plus
    assert env.time.sleeps == pytest.approx([0.3])


def test_erreur_reseau_une_seule_retentative() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("injoignable", request=request)

    env = make_env(handler)
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.nearby_landmarks(ORIGIN))
    assert len(env.requests) == 2


def test_http_500_une_seule_retentative_puis_geoprovidererror() -> None:
    env = make_env(lambda request: httpx.Response(500, text="boom"))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 2


def test_la_retentative_peut_reussir() -> None:
    responses = [httpx.Response(503), httpx.Response(200, json=load("osrm_route.json"))]
    env = make_env(lambda request: responses.pop(0))
    assert len(asyncio.run(env.provider.route(ORIGIN, DESTINATION))) == 3
    assert len(env.requests) == 2


def test_retentative_nominatim_respecte_aussi_le_limiteur() -> None:
    responses = [httpx.Response(502), httpx.Response(200, json=load("nominatim_search.json"))]
    env = make_env(lambda request: responses.pop(0), retry_delay_s=0.0)
    asyncio.run(env.provider.search_place("pharmacie"))
    assert len(env.requests) == 2
    assert env.time.sleeps == pytest.approx([0.0, 1.0])  # pause de retentative, puis attente du limiteur


def test_http_4xx_pas_de_retentative() -> None:
    env = make_env(lambda request: httpx.Response(404, json={"message": "non"}))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 1


def test_json_invalide_geoprovidererror_sans_retentative() -> None:
    env = make_env(lambda request: httpx.Response(200, text="<html>pas du json</html>"))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))
    assert len(env.requests) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"code": "Ok"},  # pas de routes
        {"code": "Ok", "routes": []},
        {"code": "Ok", "routes": [{"distance": 1.0, "duration": 1.0}]},  # pas de géométrie
        {"code": "Ok", "routes": [{"geometry": {"coordinates": [[10.1, 36.8]]}, "distance": 1, "duration": 1}]},
        {"code": "Ok", "routes": [{"geometry": {"coordinates": [[10.1, 36.8], [10.2, 95.0]]}, "distance": 1, "duration": 1}]},
        [],
    ],
)
def test_osrm_reponse_mal_formee_geoprovidererror(payload: Any) -> None:
    env = make_env(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.route(ORIGIN, DESTINATION))


def test_nominatim_et_overpass_reponse_mal_formee() -> None:
    env = make_env(lambda request: httpx.Response(200, json={"pas": "une liste"}))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.search_place("pharmacie"))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.nearby_landmarks(ORIGIN))


def test_overpass_remark_runtime_error_est_une_erreur() -> None:
    env = make_env(lambda request: json_response("overpass_remark.json"))
    with pytest.raises(GeoProviderError):
        asyncio.run(env.provider.nearby_landmarks(ORIGIN))


def test_message_derreur_sans_coordonnees_ni_texte() -> None:
    env = make_env(lambda request: httpx.Response(500))
    with pytest.raises(GeoProviderError) as info:
        asyncio.run(env.provider.search_place("Rue Secrète 12"))
    message = str(info.value)
    assert "Secrète" not in message and "36." not in message and "10." not in message


# --------------------------------------------------------------------------- #
# Nominatim : recherche et géocodage inverse
# --------------------------------------------------------------------------- #


def test_search_place_parametres_et_resultats() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))
    hits = asyncio.run(env.provider.search_place("  pharmacie  ", near=ORIGIN, radius_m=10000))

    params = env.requests[0].url.params
    assert env.requests[0].url.host == "nominatim.openstreetmap.org"
    assert env.requests[0].url.path == "/search"
    assert params["q"] == "pharmacie"
    assert params["format"] == "jsonv2"
    assert params["accept-language"] == "fr"
    assert params["bounded"] == "1"
    left, top, right, bottom = (float(v) for v in params["viewbox"].split(","))
    assert left < ORIGIN[1] < right and bottom < ORIGIN[0] < top
    assert top - bottom == pytest.approx(2 * 10000 / 111320, rel=1e-3)

    assert [h.name for h in hits] == ["Pharmacie Exemple", "Immeuble Test", "Café Imaginaire"]  # ordre Nominatim
    assert hits[0] == PlaceHit("Pharmacie Exemple", 36.807, 10.182, "pharmacy")  # lat/lon : chaînes -> float
    assert hits[1].category == "building"  # type "yes" non informatif -> catégorie générale
    assert hits[1].name == "Immeuble Test"  # nom vide -> début du display_name


def test_search_place_sans_near_cherche_autour_de_tunis() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))
    asyncio.run(env.provider.search_place("pharmacie"))
    left, top, right, bottom = (float(v) for v in env.requests[0].url.params["viewbox"].split(","))
    assert left < 10.1815 < right and bottom < 36.8065 < top
    assert right - left < 1.0  # borné au Grand Tunis, pas au pays


def test_reverse_geocode_adresse_courte() -> None:
    env = make_env(lambda request: json_response("nominatim_reverse.json"))
    address = asyncio.run(env.provider.reverse_geocode(ORIGIN))
    assert address == "Rue Fictive, Quartier Imaginaire, Tunis"  # nom == rue : pas de doublon
    request = env.requests[0]
    assert request.url.path == "/reverse"
    assert request.url.params["lat"] == "36.8065" and request.url.params["lon"] == "10.1815"
    assert request.url.params["format"] == "jsonv2"
    assert request.url.params["accept-language"] == "fr"


def test_reverse_geocode_rien_a_cet_endroit_renvoie_none() -> None:
    env = make_env(lambda request: json_response("nominatim_reverse_empty.json"))
    assert asyncio.run(env.provider.reverse_geocode((0.0, -30.0))) is None


def test_nominatim_url_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAFIK_NOMINATIM_URL", "http://nominatim.local:8080")
    env = make_env(lambda request: json_response("nominatim_reverse.json"))
    asyncio.run(env.provider.reverse_geocode(ORIGIN))
    assert env.requests[0].url.host == "nominatim.local"


# --------------------------------------------------------------------------- #
# Overpass : repères
# --------------------------------------------------------------------------- #


def test_overpass_reperes_tries_par_distance() -> None:
    env = make_env(lambda request: json_response("overpass_landmarks.json"))
    landmarks = asyncio.run(env.provider.nearby_landmarks(ORIGIN, radius_m=150))

    assert [lm.name for lm in landmarks] == ["Café du Coin", "Pharmacie Centrale", "arrêt de bus", "Banque Exemple"]
    assert [lm.category for lm in landmarks] == ["cafe", "pharmacy", "bus_stop", "bank"]
    distances = [lm.distance_m for lm in landmarks]
    assert distances == sorted(distances)
    assert distances[0] == pytest.approx(distance_m(ORIGIN, (36.8066, 10.1817)))
    assert (landmarks[0].lat, landmarks[0].lon) == (36.8066, 10.1817)  # `center` d'une voie
    # Ignorés : amenity=bench (hors liste) et voie sans position.
    assert len(landmarks) == 4


def test_overpass_requete() -> None:
    env = make_env(lambda request: json_response("overpass_landmarks.json"))
    asyncio.run(env.provider.nearby_landmarks(ORIGIN, radius_m=150))
    request = env.requests[0]
    assert request.method == "POST"
    assert request.url.host == "overpass-api.de"
    query = parse_qs(request.content.decode())["data"][0]
    assert query.startswith("[out:json][timeout:5];")
    assert "around:150.0,36.8065,10.1815" in query
    for amenity in ("pharmacy", "cafe", "bank", "clinic", "hospital", "restaurant"):
        assert amenity in query
    assert "[highway=bus_stop]" in query
    assert query.endswith("out center 20;")


# --------------------------------------------------------------------------- #
# Validation des entrées
# --------------------------------------------------------------------------- #

BAD_POSITIONS: list[Any] = [(91.0, 10.0), (-91.0, 10.0), (36.0, 181.0), (36.0, -181.0), (math.nan, 10.0), (36.0, math.inf), (36.0,), "tunis"]


def _providers() -> list[tuple[str, Callable[[], tuple[GeoProvider, list[httpx.Request]]]]]:
    def osm() -> tuple[GeoProvider, list[httpx.Request]]:
        env = make_env(lambda request: pytest.fail("aucun appel réseau pour une entrée invalide"))
        return env.provider, env.requests

    def fake() -> tuple[GeoProvider, list[httpx.Request]]:
        return FakeGeoProvider(), []

    return [("osm", osm), ("fake", fake)]


@pytest.mark.parametrize("kind", ["osm", "fake"])
def test_entrees_invalides_valueerror(kind: str) -> None:
    provider, requests = dict(_providers())[kind]()

    async def scenario() -> None:
        for bad in BAD_POSITIONS:
            with pytest.raises(ValueError):
                await provider.route(bad, DESTINATION)
            with pytest.raises(ValueError):
                await provider.route(ORIGIN, bad)
            with pytest.raises(ValueError):
                await provider.reverse_geocode(bad)
            with pytest.raises(ValueError):
                await provider.nearby_landmarks(bad)
            with pytest.raises(ValueError):
                await provider.search_place("pharmacie", near=bad)
        for bad_text in ("", "   ", "x" * 201):
            with pytest.raises(ValueError):
                await provider.search_place(bad_text)
        for bad_radius in (0, -5, math.nan, math.inf):
            with pytest.raises(ValueError):
                await provider.nearby_landmarks(ORIGIN, radius_m=bad_radius)
            with pytest.raises(ValueError):
                await provider.search_place("pharmacie", radius_m=bad_radius)

    asyncio.run(scenario())
    assert requests == []


def test_texte_de_200_caracteres_accepte() -> None:
    env = make_env(lambda request: json_response("nominatim_search.json"))
    assert asyncio.run(env.provider.search_place("x" * 200))


def test_osm_et_fake_respectent_le_protocole() -> None:
    assert isinstance(FakeGeoProvider(), GeoProvider)
    assert isinstance(make_env(route_handler).provider, GeoProvider)


# --------------------------------------------------------------------------- #
# get_provider
# --------------------------------------------------------------------------- #


def test_get_provider_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    default = get_provider()
    assert isinstance(default, OsmProvider)  # "osm" par défaut
    asyncio.run(default.aclose())
    assert isinstance(get_provider("fake"), FakeGeoProvider)
    monkeypatch.setenv("RAFIK_GEO_PROVIDER", "fake")
    assert isinstance(get_provider(), FakeGeoProvider)
    assert isinstance(get_provider(" FAKE "), FakeGeoProvider)
    with pytest.raises(ValueError):
        get_provider("google")  # pas (encore) implémenté


# --------------------------------------------------------------------------- #
# FakeGeoProvider
# --------------------------------------------------------------------------- #


def test_fake_route_ligne_droite_haversine_30_kmh() -> None:
    fake = FakeGeoProvider()
    (option,) = asyncio.run(fake.route(ORIGIN, DESTINATION))
    assert len(option.points) == 20
    assert option.points[0] == ORIGIN and option.points[-1] == pytest.approx(DESTINATION)
    direct_km = distance_m(ORIGIN, DESTINATION) / 1000
    assert option.distance_km == pytest.approx(direct_km, rel=1e-3)  # ligne droite ~ grand cercle à cette échelle
    assert option.duration_min == pytest.approx(option.distance_km / 30 * 60)


def test_fake_alternatives_injectables_et_deterministes() -> None:
    detour = [ORIGIN, (36.8300, 10.1700), DESTINATION]
    fake = FakeGeoProvider(alternative_paths=[detour])
    options = asyncio.run(fake.route(ORIGIN, DESTINATION))
    assert len(options) == 2 and options[1].points == tuple(detour)
    assert options[1].distance_km > options[0].distance_km
    assert asyncio.run(fake.route(ORIGIN, DESTINATION)) == options  # déterministe
    assert len(asyncio.run(fake.route(ORIGIN, DESTINATION, alternatives=False))) == 1


def test_fake_recherche_reperes_et_erreurs_injectables() -> None:
    places = [PlaceHit("Pharmacie Centrale", 36.8070, 10.1820, "pharmacy"), PlaceHit("Café Lointain", 36.95, 10.5, "cafe")]
    landmarks = [Landmark("Pharmacie Centrale", "pharmacy", 36.8070, 10.1820, 0.0), Landmark("Banque", "bank", 36.8066, 10.1816, 0.0)]
    fake = FakeGeoProvider(places, landmarks)

    assert [p.name for p in asyncio.run(fake.search_place("PHARMACIE"))] == ["Pharmacie Centrale"]
    assert [p.name for p in asyncio.run(fake.search_place("caf", near=ORIGIN, radius_m=1000))] == []
    assert asyncio.run(fake.reverse_geocode((36.8071, 10.1820))) == "Pharmacie Centrale"
    assert asyncio.run(fake.reverse_geocode((0.0, 0.0))) is None
    near = asyncio.run(fake.nearby_landmarks(ORIGIN, radius_m=150))
    assert [lm.name for lm in near] == ["Banque", "Pharmacie Centrale"]  # triés, distance recalculée
    assert near[0].distance_m == pytest.approx(distance_m(ORIGIN, (36.8066, 10.1816)))

    fake.set_error("route", GeoProviderError("panne"), times=1)
    with pytest.raises(GeoProviderError):
        asyncio.run(fake.route(ORIGIN, DESTINATION))
    assert asyncio.run(fake.route(ORIGIN, DESTINATION))  # l'erreur n'était injectée qu'une fois
    assert fake.calls.count("route") == 2


# --------------------------------------------------------------------------- #
# Géométrie locale
# --------------------------------------------------------------------------- #


def test_distance_point_polyligne() -> None:
    line = [(36.80, 10.18), (36.80, 10.20)]  # segment est-ouest d'environ 1,8 km
    on_it = (36.80, 10.19)
    assert distance_to_polyline_m(on_it, line) == pytest.approx(0.0, abs=0.5)
    north_100m = (36.80 + 100 / 111_320, 10.19)
    assert distance_to_polyline_m(north_100m, line) == pytest.approx(100.0, rel=0.02)
    beyond_end = (36.80, 10.21)  # au-delà de l'extrémité : distance à l'extrémité, pas à la droite prolongée
    assert distance_to_polyline_m(beyond_end, line) == pytest.approx(distance_m(beyond_end, line[1]), rel=0.01)
    projection = project_on_polyline(on_it, line)
    assert projection.along_m == pytest.approx(projection.total_m / 2, rel=0.01)
    assert projection.remaining_m == pytest.approx(projection.total_m / 2, rel=0.01)
    with pytest.raises(ValueError):
        project_on_polyline(on_it, [])


# --------------------------------------------------------------------------- #
# RoutePlanner
# --------------------------------------------------------------------------- #

DETOUR = [ORIGIN, (36.8300, 10.1700), DESTINATION]


def test_plan_stocke_puis_reutilise_le_dernier_plan_si_le_fournisseur_echoue() -> None:
    fake = FakeGeoProvider(alternative_paths=[DETOUR])
    planner = RoutePlanner(fake)

    plan = asyncio.run(planner.plan("ride-1", ORIGIN, DESTINATION))
    assert plan.fallback is False
    assert len(plan.alternatives) == 1 and plan.alternatives[0].points == tuple(DETOUR)
    assert planner.last_plan("ride-1") == plan

    fake.set_error("route", GeoProviderError("service public indisponible"))
    degraded = asyncio.run(planner.plan("ride-1", ORIGIN, DESTINATION))
    assert degraded.fallback is True
    assert degraded.primary == plan.primary and degraded.alternatives == plan.alternatives

    # Une autre course sans plan connu : pas de valeur inventée.
    with pytest.raises(GeoProviderError):
        asyncio.run(planner.plan("ride-2", ORIGIN, DESTINATION))

    fake.set_error("route", None)  # le service revient : on repart sur un plan frais
    assert asyncio.run(planner.plan("ride-1", ORIGIN, DESTINATION)).fallback is False


def test_plan_limite_le_nombre_dalternatives() -> None:
    fake = FakeGeoProvider(alternative_paths=[DETOUR, DETOUR[::-1], [ORIGIN, DESTINATION]])
    assert len(asyncio.run(RoutePlanner(fake).plan("r", ORIGIN, DESTINATION)).alternatives) == 2
    only_main = asyncio.run(RoutePlanner(fake, max_alternatives=0).plan("r", ORIGIN, DESTINATION))
    assert only_main.alternatives == ()


def test_plan_entrees_invalides_valueerror_sans_repli() -> None:
    planner = RoutePlanner(FakeGeoProvider())
    asyncio.run(planner.plan("r", ORIGIN, DESTINATION))
    with pytest.raises(ValueError):
        asyncio.run(planner.plan("r", (95.0, 10.0), DESTINATION))  # un bug d'appelant n'est pas masqué par le repli


def _osm_planner() -> tuple[RoutePlanner, Env]:
    """Planificateur sur OsmProvider rejoué : 1er appel = plan (3 itinéraires), suivants = re-vérification."""
    answers = [json_response("osrm_route.json"), json_response("osrm_recheck.json")]

    def handler(request: httpx.Request) -> httpx.Response:
        return answers.pop(0) if len(answers) > 1 else answers[0]

    env = make_env(handler)
    return RoutePlanner(env.provider), env


def test_recheck_route_compare_a_la_distance_restante_de_loriginal() -> None:
    planner, env = _osm_planner()
    plan = asyncio.run(planner.plan("ride-1", ORIGIN, DESTINATION))
    assert len(plan.alternatives) == 2

    position = (36.8150, 10.1900)  # 2e sommet du tracé principal
    check = asyncio.run(planner.recheck_route("ride-1", position, DESTINATION))

    assert check.current_to_destination.distance_km == pytest.approx(3.5)
    assert check.current_to_destination.duration_min == pytest.approx(400 / 60)
    pts = plan.primary.points
    left = distance_m(pts[1], pts[2]) + distance_m(pts[2], pts[3])
    fraction = left / (distance_m(pts[0], pts[1]) + left)
    assert check.extra_distance_km == pytest.approx(3.5 - 5.3214 * fraction, abs=0.01)
    assert check.extra_duration_min == pytest.approx(400 / 60 - (612.8 / 60) * fraction, abs=0.01)
    assert check.on_alternative is False
    assert len(env.requests) == 2  # un appel pour le plan, un seul pour la re-vérification
    assert env.requests[1].url.path.startswith("/route/v1/driving/10.19,36.815;")
    assert env.requests[1].url.params["alternatives"] == "false"


def test_recheck_route_sur_une_alternative() -> None:
    planner, _ = _osm_planner()
    asyncio.run(planner.plan("ride-1", ORIGIN, DESTINATION))
    on_alt1 = (36.8200, 10.1850)  # sommet de la 1re alternative
    assert asyncio.run(planner.recheck_route("ride-1", on_alt1, DESTINATION)).on_alternative is True


def test_point_sur_une_alternative_seuil_de_100_m() -> None:
    fake = FakeGeoProvider(alternative_paths=[[(36.80, 10.18), (36.80, 10.20)]])
    planner = RoutePlanner(fake)
    plan = asyncio.run(planner.plan("r", (36.80, 10.18), (36.80, 10.20)))
    near_alt = (36.80 + 60 / 111_320, 10.19)
    far_alt = (36.80 + 300 / 111_320, 10.19)
    assert planner.is_on_alternative(near_alt, plan) is True  # 60 m < 100 m
    assert planner.is_on_alternative(far_alt, plan) is False  # 300 m > 100 m
    assert RoutePlanner(fake, alternative_tolerance_m=400).is_on_alternative(far_alt, plan) is True


def test_recheck_route_erreurs() -> None:
    fake = FakeGeoProvider()
    planner = RoutePlanner(fake)
    with pytest.raises(GeoProviderError):  # course inconnue : pas d'original à comparer
        asyncio.run(planner.recheck_route("inconnue", ORIGIN, DESTINATION))

    asyncio.run(planner.plan("r", ORIGIN, DESTINATION))
    fake.set_error("route", GeoProviderError("panne"))
    with pytest.raises(GeoProviderError):  # pas de repli pour la re-vérification : on ne l'invente pas
        asyncio.run(planner.recheck_route("r", ORIGIN, DESTINATION))
    fake.set_error("route", None)
    with pytest.raises(ValueError):
        asyncio.run(planner.recheck_route("r", (math.nan, 10.0), DESTINATION))

    planner.forget("r")
    assert planner.last_plan("r") is None


# --------------------------------------------------------------------------- #
# geocoding.* : repli sans plantage
# --------------------------------------------------------------------------- #


def test_geocoding_renvoie_le_repli_sans_plantage_ni_fuite(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeGeoProvider()
    for method in ("search_place", "reverse_geocode", "nearby_landmarks"):
        fake.set_error(method, GeoProviderError("service indisponible"))
    secret_text = "Rue Secrète du Domicile 12"
    secret_pos = (36.812345, 10.198765)

    with caplog.at_level(logging.WARNING, logger="rafik.geo"):
        assert asyncio.run(geocoding.search_place(fake, secret_text, near=secret_pos)) == []
        assert asyncio.run(geocoding.reverse_geocode(fake, secret_pos)) is None
        assert asyncio.run(geocoding.nearby_landmarks(fake, secret_pos)) == []

    assert len(caplog.records) == 3
    assert all(record.levelno == logging.WARNING for record in caplog.records)
    assert "Secrète" not in caplog.text and "36.812" not in caplog.text and "10.198" not in caplog.text


def test_geocoding_repli_sur_une_vraie_panne_http() -> None:
    env = make_env(lambda request: httpx.Response(500))
    assert asyncio.run(geocoding.search_place(env.provider, "pharmacie")) == []
    assert asyncio.run(geocoding.reverse_geocode(env.provider, ORIGIN)) is None
    assert asyncio.run(geocoding.nearby_landmarks(env.provider, ORIGIN)) == []


def test_geocoding_transmet_les_resultats_quand_tout_va_bien() -> None:
    place = PlaceHit("Pharmacie Centrale", 36.8070, 10.1820, "pharmacy")
    fake = FakeGeoProvider([place], [Landmark("Pharmacie Centrale", "pharmacy", 36.8070, 10.1820, 0.0)])
    assert asyncio.run(geocoding.search_place(fake, "pharmacie")) == [place]
    assert asyncio.run(geocoding.reverse_geocode(fake, (36.8070, 10.1820))) == "Pharmacie Centrale"
    assert len(asyncio.run(geocoding.nearby_landmarks(fake, ORIGIN, radius_m=150))) == 1


def test_geocoding_ne_masque_pas_les_entrees_invalides() -> None:
    with pytest.raises(ValueError):
        asyncio.run(geocoding.search_place(FakeGeoProvider(), ""))
