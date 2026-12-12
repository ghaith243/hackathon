"""Fournisseur OpenStreetMap : OSRM (itinéraires), Nominatim (géocodage), Overpass (repères). A-12.

Pourquoi OSM pour le prototype : gratuit, sans clé d'API, couvre la Tunisie, et OSRM peut être auto-hébergé
(Docker) si le serveur public ne suffit plus. Le revers : ces services publics sont des ressources
partagées, bénévoles, SANS garantie de disponibilité. Le code est donc écrit pour être un bon citoyen
et pour dégrader proprement :

  - Nominatim : au plus 1 requête par seconde et User-Agent identifiable (conditions d'usage de la
    fondation OSM). Un limiteur de débit asynchrone s'applique à CHAQUE tentative HTTP, retentative
    comprise. Le User-Agent par défaut est générique ; l'opérateur peut le remplacer par `RAFIK_USER_AGENT`
    (par exemple pour y mettre un contact) : aucune information personnelle n'est écrite dans le code.
  - Cache en mémoire avec durée de vie : une même question (mêmes arguments arrondis à 5 décimales,
    soit ~1 m) ne repart pas sur le réseau. Moins de charge pour le service, moins de latence.
  - Délai maximal par appel (`timeout_s`) et UNE seule nouvelle tentative, uniquement sur erreur
    transitoire (réseau, délai dépassé, HTTP 5xx). Une erreur 4xx ou une réponse illisible n'est pas
    retentée : la refaire donnerait la même chose et alourdirait le service.
  - Toute erreur finale devient `GeoProviderError` : jamais de plantage, jamais de valeur inventée.
    L'appelant choisit le repli (dernier itinéraire connu, liste vide...).
  - Aucun appel en tâche de fond : le réseau n'est touché que lorsqu'un appelant demande explicitement.

Vie privée : coordonnées et textes sont arrondis/nettoyés avant envoi, mais ils partent bien vers un
tiers (public). Le partage de position du passager reste soumis à son consentement (service de contrôle
du partage) en amont de tout appel. Les messages d'erreur et les journaux ne contiennent ni requête ni
coordonnées.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from .base import (
    GeoProviderError,
    Landmark,
    LatLon,
    PlaceHit,
    RouteOption,
    distance_m,
    validate_position,
    validate_radius,
    validate_text,
)

DEFAULT_OSRM_URL = "https://router.project-osrm.org"
DEFAULT_NOMINATIM_URL = "https://nominatim.openstreetmap.org"
DEFAULT_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
DEFAULT_USER_AGENT = "RafikHackathon/0.1"  # générique : jamais d'email ni de nom de personne dans le code

TUNIS_CENTER: LatLon = (36.8065, 10.1815)  # centre de recherche par défaut : Grand Tunis
MAX_ALTERNATIVES = 2  # on garde au plus 2 alternatives en plus de l'itinéraire principal
NOMINATIM_MIN_INTERVAL_S = 1.0  # condition d'usage de Nominatim : 1 requête / seconde maximum
SEARCH_LIMIT = 5
OVERPASS_LIMIT = 20
CACHE_MAX_ENTRIES = 256
_METERS_PER_DEGREE = 111_320.0

# Types OSM d'« amenity » retenus comme repères pour une personne aveugle (+ arrêts de bus).
LANDMARK_AMENITIES = ("pharmacy", "cafe", "bank", "clinic", "hospital", "restaurant")
_CATEGORY_LABELS_FR = {
    "pharmacy": "pharmacie",
    "cafe": "café",
    "bank": "banque",
    "clinic": "clinique",
    "hospital": "hôpital",
    "restaurant": "restaurant",
    "bus_stop": "arrêt de bus",
}

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class AsyncRateLimiter:
    """Limiteur de débit asynchrone : au moins `min_interval_s` secondes entre deux autorisations.

    L'horloge et le sommeil sont injectables : les tests n'attendent jamais réellement une seconde et
    vérifient les durées demandées. Un verrou sérialise les appelants concurrents, donc deux requêtes
    lancées « en même temps » sont bien espacées.
    """

    def __init__(self, min_interval_s: float, clock: Clock = time.monotonic, sleep: Sleep = asyncio.sleep) -> None:
        self._min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """Rend la main quand une nouvelle requête est autorisée (immédiat la toute première fois)."""
        async with self._lock:
            if self._last is not None:
                remaining = self._last + self._min_interval_s - self._clock()
                if remaining > 0:
                    await self._sleep(remaining)
            self._last = self._clock()


def _round5(value: float) -> float:
    return round(value, 5)


def _finite(value: Any) -> float:
    """Convertit en float fini (Nominatim renvoie lat/lon en chaînes) ; ValueError sinon."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nombre non fini")
    return number


class OsmProvider:
    """`GeoProvider` basé sur OSRM + Nominatim + Overpass (voir le docstring du module).

    Paramètres injectables (tests, configuration) :
      client      : `httpx.AsyncClient` partagé ; s'il est omis, on en crée un et `aclose()` le ferme.
      user_agent  : sinon `RAFIK_USER_AGENT`, sinon `RafikHackathon/0.1`.
      clock/sleep : horloge et sommeil (cache, limiteur de débit, pause avant la retentative).
      cache_ttl_s : durée de vie des entrées du cache (0 = pas de cache).
      timeout_s   : délai maximal d'UNE requête HTTP.
      osrm_url, nominatim_url, overpass_url : sinon variables RAFIK_OSRM_URL / RAFIK_NOMINATIM_URL /
                    RAFIK_OVERPASS_URL, sinon les serveurs publics.
      nominatim_min_interval_s : espacement minimal entre requêtes Nominatim (1 s imposé par l'usage).
      retry_delay_s : pause avant l'unique nouvelle tentative.
      osrm_alternatives : valeur du paramètre OSRM `alternatives` ("true" par défaut ; la documentation
                    OSRM indique aussi qu'un nombre est possible selon la version du serveur).

    Le serveur OSRM public est un serveur de DÉMONSTRATION sans engagement de service : pour autre chose
    qu'un prototype, pointer `RAFIK_OSRM_URL` vers une instance locale (Docker).
    """

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        user_agent: str | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        cache_ttl_s: float = 600.0,
        timeout_s: float = 5.0,
        osrm_url: str | None = None,
        nominatim_url: str | None = None,
        overpass_url: str | None = None,
        nominatim_min_interval_s: float = NOMINATIM_MIN_INTERVAL_S,
        retry_delay_s: float = 0.3,
        osrm_alternatives: str = "true",
        cache_max_entries: int = CACHE_MAX_ENTRIES,
    ) -> None:
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(timeout=timeout_s)
        self._user_agent = user_agent or os.environ.get("RAFIK_USER_AGENT") or DEFAULT_USER_AGENT
        self._clock = clock
        self._sleep = sleep
        self._cache_ttl_s = cache_ttl_s
        self._cache_max_entries = cache_max_entries
        self._timeout_s = timeout_s
        self._osrm_url = (osrm_url or os.environ.get("RAFIK_OSRM_URL") or DEFAULT_OSRM_URL).rstrip("/")
        self._nominatim_url = (
            nominatim_url or os.environ.get("RAFIK_NOMINATIM_URL") or DEFAULT_NOMINATIM_URL
        ).rstrip("/")
        self._overpass_url = overpass_url or os.environ.get("RAFIK_OVERPASS_URL") or DEFAULT_OVERPASS_URL
        self._retry_delay_s = retry_delay_s
        self._osrm_alternatives = osrm_alternatives
        self._nominatim_limiter = AsyncRateLimiter(nominatim_min_interval_s, clock, sleep)
        self._cache: dict[tuple[Any, ...], tuple[float, Any]] = {}

    # ------------------------------------------------------------------ #
    # Cycle de vie
    # ------------------------------------------------------------------ #

    @property
    def user_agent(self) -> str:
        return self._user_agent

    async def aclose(self) -> None:
        """Ferme le client HTTP seulement s'il a été créé ici (un client injecté reste à son propriétaire)."""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> OsmProvider:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ #
    # Cache
    # ------------------------------------------------------------------ #

    def _cache_get(self, key: tuple[Any, ...]) -> tuple[bool, Any]:
        entry = self._cache.get(key)
        if entry is None:
            return False, None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._cache[key]
            return False, None
        return True, value

    def _cache_put(self, key: tuple[Any, ...], value: Any) -> None:
        if self._cache_ttl_s <= 0:
            return
        if len(self._cache) >= self._cache_max_entries and key not in self._cache:
            # Mémoire bornée : on retire la plus ancienne (dict conserve l'ordre d'insertion).
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (self._clock() + self._cache_ttl_s, value)

    # ------------------------------------------------------------------ #
    # HTTP avec délai, une retentative, et erreurs normalisées
    # ------------------------------------------------------------------ #

    async def _request_json(
        self,
        service: str,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        limiter: AsyncRateLimiter | None = None,
    ) -> Any:
        """Appelle un service et renvoie le JSON décodé, ou lève `GeoProviderError`.

        Au plus 2 tentatives (1 + 1), seulement sur erreur réseau, délai dépassé ou HTTP 5xx.
        Le message d'erreur ne cite ni URL ni paramètres (pas de fuite de position dans les journaux).
        """
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        last_reason = "erreur inconnue"
        for attempt in range(2):
            if limiter is not None:
                await limiter.wait()
            try:
                response = await self._client.request(
                    method, url, params=params, data=data, headers=headers, timeout=self._timeout_s
                )
            except httpx.TransportError as exc:  # inclut TimeoutException, ConnectError, ReadError...
                last_reason = f"réseau ({type(exc).__name__})"
            else:
                status = response.status_code
                if status >= 500:
                    last_reason = f"HTTP {status}"
                elif status >= 400:
                    raise GeoProviderError(f"{service} : HTTP {status}")  # inutile de retenter une 4xx
                else:
                    try:
                        return response.json()
                    except ValueError:
                        raise GeoProviderError(f"{service} : réponse JSON invalide") from None
            if attempt == 0:
                await self._sleep(self._retry_delay_s)
        raise GeoProviderError(f"{service} : échec après nouvelle tentative ({last_reason})")

    # ------------------------------------------------------------------ #
    # route : OSRM
    # ------------------------------------------------------------------ #

    async def route(
        self, origin: LatLon, destination: LatLon, *, alternatives: bool = True
    ) -> list[RouteOption]:
        """Itinéraires voiture via OSRM ; [0] est l'itinéraire principal, puis au plus 2 alternatives.

        OSRM attend `lon,lat` (ordre GeoJSON) dans l'URL ET renvoie la géométrie en [lon, lat] : on
        inverse les deux fois. Unités OSRM : mètres et secondes ; on convertit en km et minutes.
        """
        o = validate_position(origin, "origine")
        d = validate_position(destination, "destination")
        key = ("route", _round5(o[0]), _round5(o[1]), _round5(d[0]), _round5(d[1]), bool(alternatives))
        hit, cached = self._cache_get(key)
        if hit:
            return list(cached)

        coords = f"{_round5(o[1])},{_round5(o[0])};{_round5(d[1])},{_round5(d[0])}"
        payload = await self._request_json(
            "OSRM",
            "GET",
            f"{self._osrm_url}/route/v1/driving/{coords}",
            params={
                "overview": "full",
                "geometries": "geojson",
                "alternatives": self._osrm_alternatives if alternatives else "false",
            },
        )
        routes = self._parse_osrm(payload, keep=1 + (MAX_ALTERNATIVES if alternatives else 0))
        self._cache_put(key, tuple(routes))
        return routes

    @staticmethod
    def _parse_osrm(payload: Any, *, keep: int) -> list[RouteOption]:
        try:
            if payload["code"] != "Ok":
                raise GeoProviderError("OSRM : aucun itinéraire trouvé")
            options: list[RouteOption] = []
            for raw in payload["routes"][:keep]:
                points = tuple(
                    validate_position((float(lat), float(lon)))
                    for lon, lat in raw["geometry"]["coordinates"]  # GeoJSON = [lon, lat]
                )
                distance_km = _finite(raw["distance"]) / 1000.0
                duration_min = _finite(raw["duration"]) / 60.0
                if len(points) < 2 or distance_km < 0 or duration_min < 0:
                    raise ValueError("itinéraire incohérent")
                options.append(RouteOption(points=points, distance_km=distance_km, duration_min=duration_min))
        except GeoProviderError:
            raise
        except (KeyError, IndexError, TypeError, ValueError):
            raise GeoProviderError("OSRM : réponse invalide") from None
        if not options:
            raise GeoProviderError("OSRM : aucun itinéraire dans la réponse")
        return options

    # ------------------------------------------------------------------ #
    # search_place : Nominatim /search
    # ------------------------------------------------------------------ #

    async def search_place(
        self, text: str, *, near: LatLon | None = None, radius_m: float = 30000
    ) -> list[PlaceHit]:
        """Cherche un lieu via Nominatim, limité (viewbox bornée) à `radius_m` autour de `near`.

        Sans `near`, on cherche autour du centre de Tunis : le prototype ne sert que le Grand Tunis, et
        une recherche bornée évite qu'un nom ambigu (« Carrefour », « Pharmacie ») renvoie un lieu à
        l'autre bout du monde. L'ordre des résultats est celui de Nominatim (pertinence), conservé tel quel.
        """
        query = validate_text(text, "texte de recherche")
        center = validate_position(near, "near") if near is not None else TUNIS_CENTER
        radius = validate_radius(radius_m)
        key = ("search", query.casefold(), _round5(center[0]), _round5(center[1]), round(radius, 1))
        hit, cached = self._cache_get(key)
        if hit:
            return list(cached)

        d_lat = radius / _METERS_PER_DEGREE
        d_lon = radius / (_METERS_PER_DEGREE * max(math.cos(math.radians(center[0])), 0.01))
        left, right = max(center[1] - d_lon, -180.0), min(center[1] + d_lon, 180.0)
        top, bottom = min(center[0] + d_lat, 90.0), max(center[0] - d_lat, -90.0)
        payload = await self._request_json(
            "Nominatim",
            "GET",
            f"{self._nominatim_url}/search",
            params={
                "q": query,
                "format": "jsonv2",
                "limit": SEARCH_LIMIT,
                "accept-language": "fr",
                "viewbox": f"{left:.5f},{top:.5f},{right:.5f},{bottom:.5f}",  # gauche,haut,droite,bas
                "bounded": 1,
            },
            limiter=self._nominatim_limiter,
        )
        places = self._parse_search(payload)
        self._cache_put(key, tuple(places))
        return places

    @staticmethod
    def _parse_search(payload: Any) -> list[PlaceHit]:
        if not isinstance(payload, list):
            raise GeoProviderError("Nominatim : réponse invalide")
        hits: list[PlaceHit] = []
        try:
            for item in payload:
                lat, lon = validate_position((_finite(item["lat"]), _finite(item["lon"])))  # chaînes dans l'API
                display = str(item.get("display_name") or "")
                name = str(item.get("name") or "").strip() or display.split(",")[0].strip()
                if not name:
                    continue
                kind = item.get("type")
                category = kind if kind and kind != "yes" else item.get("category")  # "yes" = non informatif
                hits.append(PlaceHit(name=name, lat=lat, lon=lon, category=str(category) if category else None))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise GeoProviderError("Nominatim : réponse invalide") from None
        return hits

    # ------------------------------------------------------------------ #
    # reverse_geocode : Nominatim /reverse
    # ------------------------------------------------------------------ #

    async def reverse_geocode(self, position: LatLon) -> str | None:
        """Adresse courte et lisible à voix haute (nom/rue, quartier, ville) ; `None` si rien n'est connu."""
        pos = validate_position(position)
        key = ("reverse", _round5(pos[0]), _round5(pos[1]))
        hit, cached = self._cache_get(key)
        if hit:
            return cached

        payload = await self._request_json(
            "Nominatim",
            "GET",
            f"{self._nominatim_url}/reverse",
            params={
                "lat": f"{_round5(pos[0])}",
                "lon": f"{_round5(pos[1])}",
                "format": "jsonv2",
                "zoom": 18,
                "accept-language": "fr",
            },
            limiter=self._nominatim_limiter,
        )
        address = self._parse_reverse(payload)
        self._cache_put(key, address)
        return address

    @staticmethod
    def _parse_reverse(payload: Any) -> str | None:
        if not isinstance(payload, dict):
            raise GeoProviderError("Nominatim : réponse invalide")
        if "error" in payload:  # ex. {"error": "Unable to geocode"} : rien à cet endroit, pas une panne
            return None
        try:
            addr = payload.get("address") or {}
            road = addr.get("road") or addr.get("pedestrian") or addr.get("footway")
            street = f"{addr['house_number']} {road}" if addr.get("house_number") and road else road
            area = addr.get("suburb") or addr.get("neighbourhood") or addr.get("city_district")
            city = addr.get("city") or addr.get("town") or addr.get("village")
            parts: list[str] = []
            for part in (payload.get("name"), street, area, city):
                if part and str(part) not in parts:
                    parts.append(str(part))
            if parts:
                return ", ".join(parts)
            display = payload.get("display_name")
            return str(display) if display else None
        except (TypeError, AttributeError):
            raise GeoProviderError("Nominatim : réponse invalide") from None

    # ------------------------------------------------------------------ #
    # nearby_landmarks : Overpass
    # ------------------------------------------------------------------ #

    async def nearby_landmarks(self, position: LatLon, radius_m: float = 150) -> list[Landmark]:
        """Repères (pharmacie, café, banque, clinique, hôpital, restaurant, arrêt de bus) autour de `position`.

        Résultats triés par distance croissante (haversine) : le dernier mètre annonce d'abord le plus proche.
        Un repère sans nom reçoit un libellé générique français (« pharmacie »), jamais un nom inventé.
        """
        pos = validate_position(position)
        radius = validate_radius(radius_m)
        key = ("landmarks", _round5(pos[0]), _round5(pos[1]), round(radius, 1))
        hit, cached = self._cache_get(key)
        if hit:
            return list(cached)

        around = f"around:{radius:.1f},{_round5(pos[0])},{_round5(pos[1])}"
        amenities = "|".join(LANDMARK_AMENITIES)
        query = (
            "[out:json][timeout:5];"
            f'(nwr({around})[amenity~"^({amenities})$"];'
            f"nwr({around})[highway=bus_stop];);"
            f"out center {OVERPASS_LIMIT};"
        )
        payload = await self._request_json("Overpass", "POST", self._overpass_url, data={"data": query})
        landmarks = self._parse_overpass(payload, pos)
        self._cache_put(key, tuple(landmarks))
        return landmarks

    @staticmethod
    def _parse_overpass(payload: Any, origin: LatLon) -> list[Landmark]:
        if not isinstance(payload, dict) or not isinstance(payload.get("elements"), list):
            raise GeoProviderError("Overpass : réponse invalide")
        remark = str(payload.get("remark") or "")
        if "runtime error" in remark.lower():  # requête interrompue côté serveur : résultat possiblement partiel
            raise GeoProviderError("Overpass : erreur d'exécution côté serveur")
        found: list[Landmark] = []
        try:
            for element in payload["elements"]:
                tags = element.get("tags") or {}
                category = "bus_stop" if tags.get("highway") == "bus_stop" else tags.get("amenity")
                if category not in _CATEGORY_LABELS_FR:
                    continue
                # Un nœud porte lat/lon ; une voie ou une relation porte `center` (grâce à « out center »).
                point = element["center"] if "center" in element else element
                if "lat" not in point or "lon" not in point:
                    continue
                lat, lon = validate_position((_finite(point["lat"]), _finite(point["lon"])))
                name = str(tags.get("name") or tags.get("name:fr") or "").strip() or _CATEGORY_LABELS_FR[category]
                found.append(Landmark(name, category, lat, lon, distance_m(origin, (lat, lon))))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise GeoProviderError("Overpass : réponse invalide") from None
        found.sort(key=lambda landmark: landmark.distance_m)
        return found
