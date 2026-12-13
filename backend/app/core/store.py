"""Persistance (A) : ce que le backend garde au-delà d'un redémarrage. Interface seule, aucune base ici.

Pourquoi une interface (pattern Repository / Strategy) : les services (courses, incidents, partage) ne connaissent
ni Postgres ni SQL. En test, ou si la base est absente, on branche `NullStore` ou `MemoryStore` sans rien changer
d'autre. L'implémentation Postgres est dans `pg_store.py`.

Principes :
- les méthodes d'ÉCRITURE ne bloquent jamais le service et ne lèvent jamais : la sûreté ne dépend pas de la base
  (même règle que pour le LLM). Un échec est journalisé, le service continue en mémoire ;
- les méthodes de LECTURE ne sont appelées qu'au démarrage ;
- on ne stocke JAMAIS les positions GPS successives (vie privée). Seule la dernière position connue d'un incident
  est gardée, car l'opérateur en a besoin ;
- les enregistrements sont des données simples (dataclasses), pas des objets métier : le schéma ne dépend pas du code.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("rafik.store")


@dataclass(frozen=True)
class RideRecord:
    ride_id: str
    passenger_id: str
    state: str
    driver_id: str | None
    destination: dict[str, Any]
    pickup: dict[str, Any] | None
    price_millimes: int
    planned_route: list[list[float]]
    alternative_routes: list[list[list[float]]]
    distance_km: float | None
    duration_min: float | None


@dataclass(frozen=True)
class RideEventRecord:
    """Une ligne de l'historique d'une course : qui est passé de quel état à quel état, et pourquoi."""

    ride_id: str
    state: str
    reason: str | None
    driver_id: str | None
    at: datetime


@dataclass(frozen=True)
class IncidentRecord:
    ride_id: str
    level: str
    reason: str
    silent: bool
    mode: str
    position: dict[str, Any] | None
    status: str
    opened_at: datetime
    updated_at: datetime
    closed_by: str | None = None
    closed_at: datetime | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ShareRecord:
    ride_id: str
    mode: str
    share_position: bool
    updated_at: datetime


@dataclass(frozen=True)
class ShareChangeRecord:
    ride_id: str
    before_mode: str
    after_mode: str
    by: str
    at: datetime


@dataclass(frozen=True)
class LinkRecord:
    """Lien permanent passager ↔ proche de confiance (A-14). Uniquement l'EMPREINTE du jeton, jamais le jeton."""

    link_id: str
    passenger_id: str
    contact_id: str
    contact_name: str | None
    token_hash: str
    created_at: datetime
    revoked_at: datetime | None = None


@runtime_checkable
class Store(Protocol):
    # --- écritures : asynchrones côté implémentation, jamais bloquantes, jamais d'exception ---
    def save_ride(self, ride: RideRecord) -> None: ...

    def append_ride_event(self, event: RideEventRecord) -> None: ...

    def save_incident(self, incident: IncidentRecord) -> None: ...

    def save_share(self, share: ShareRecord, change: ShareChangeRecord | None = None) -> None: ...

    def save_link(self, link: LinkRecord) -> None: ...

    def purge_closed_incidents(self, older_than: datetime) -> None: ...

    # --- lectures : au démarrage seulement ---
    def load_rides(self) -> list[RideRecord]: ...

    def load_incidents(self, *, open_only: bool = False) -> list[IncidentRecord]: ...

    def load_shares(self) -> list[ShareRecord]: ...

    def load_links(self) -> list[LinkRecord]: ...

    # --- cycle de vie ---
    def flush(self, timeout_s: float = 5.0) -> bool:
        """Attend que les écritures en attente soient faites. False si le délai est dépassé."""
        ...

    def close(self) -> None: ...


class NullStore:
    """Aucune persistance : comportement historique (tout en mémoire). Défaut si aucune base n'est configurée."""

    def save_ride(self, ride: RideRecord) -> None:
        return None

    def append_ride_event(self, event: RideEventRecord) -> None:
        return None

    def save_incident(self, incident: IncidentRecord) -> None:
        return None

    def save_share(self, share: ShareRecord, change: ShareChangeRecord | None = None) -> None:
        return None

    def save_link(self, link: LinkRecord) -> None:
        return None

    def purge_closed_incidents(self, older_than: datetime) -> None:
        return None

    def load_rides(self) -> list[RideRecord]:
        return []

    def load_incidents(self, *, open_only: bool = False) -> list[IncidentRecord]:
        return []

    def load_shares(self) -> list[ShareRecord]:
        return []

    def load_links(self) -> list[LinkRecord]:
        return []

    def flush(self, timeout_s: float = 5.0) -> bool:
        return True

    def close(self) -> None:
        return None


class MemoryStore(NullStore):
    """Garde tout en mémoire PROCESSUS, pour tester la reprise après « redémarrage » sans base : on réutilise le même
    `MemoryStore` pour construire une deuxième application. Même contrat que l'implémentation Postgres."""

    def __init__(self) -> None:
        self.rides: dict[str, RideRecord] = {}
        self.events: list[RideEventRecord] = []
        self.incidents: dict[tuple[str, datetime], IncidentRecord] = {}
        self.shares: dict[str, ShareRecord] = {}
        self.share_changes: list[ShareChangeRecord] = []
        self.links: dict[str, LinkRecord] = {}

    def save_ride(self, ride: RideRecord) -> None:
        self.rides[ride.ride_id] = ride

    def append_ride_event(self, event: RideEventRecord) -> None:
        self.events.append(event)

    def save_incident(self, incident: IncidentRecord) -> None:
        self.incidents[(incident.ride_id, incident.opened_at)] = incident

    def save_share(self, share: ShareRecord, change: ShareChangeRecord | None = None) -> None:
        self.shares[share.ride_id] = share
        if change is not None:
            self.share_changes.append(change)

    def save_link(self, link: LinkRecord) -> None:
        self.links[link.link_id] = link

    def purge_closed_incidents(self, older_than: datetime) -> None:
        self.incidents = {
            key: inc
            for key, inc in self.incidents.items()
            if not (inc.status == "closed" and inc.closed_at is not None and inc.closed_at < older_than)
        }

    def load_rides(self) -> list[RideRecord]:
        return list(self.rides.values())

    def load_incidents(self, *, open_only: bool = False) -> list[IncidentRecord]:
        items = sorted(self.incidents.values(), key=lambda i: i.opened_at)
        return [i for i in items if not open_only or i.status == "open"]

    def load_shares(self) -> list[ShareRecord]:
        return list(self.shares.values())

    def load_links(self) -> list[LinkRecord]:
        return list(self.links.values())
