"""Persistance PostgreSQL (A) : implémentation de `Store` avec psycopg 3.

Choix défendables :
- ÉCRITURES par un fil d'arrière-plan unique et une file ordonnée : le service (boucle asyncio) ne attend jamais le
  réseau ; l'ordre des écritures est conservé (un état « clos » ne passe pas avant « ouvert ») ; une base lente ou
  coupée ne bloque ni la sûreté ni le WebSocket. File bornée : si la base est coupée trop longtemps, les écritures
  les plus récentes sont abandonnées et journalisées plutôt que de remplir la mémoire ;
- chaque écriture est un UPSERT idempotent : rejouer une écriture après une reconnexion ne crée pas de doublon ;
- LECTURES au démarrage seulement, sur une connexion à part. Elles LÈVENT `StoreError` si la base est injoignable :
  c'est à l'appelant de décider (`open_store` journalise fort et continue en mémoire) ;
- schéma versionné (table `rafik.schema_migrations`), migrations numérotées appliquées sous un verrou consultatif :
  deux backends qui démarrent ensemble ne migrent pas en double ;
- l'URL de connexion (qui contient un mot de passe) n'est JAMAIS journalisée ni affichée dans les erreurs.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .store import (
    IncidentRecord,
    LinkRecord,
    NullStore,
    RideEventRecord,
    RideRecord,
    ShareChangeRecord,
    ShareRecord,
    Store,
)

logger = logging.getLogger("rafik.store.pg")

ENV_URL = "RAFIK_DATABASE_URL"  # contient un mot de passe : dans backend/.env, jamais dans le code ni dans git
MIGRATION_LOCK_ID = 727_274_001  # arbitraire, propre à Rafik
QUEUE_MAX = 10_000
RETRIES = 3
RETRY_DELAY_S = 1.0


class StoreError(Exception):
    """La base est injoignable ou le schéma ne peut pas être préparé. Le message ne contient jamais l'URL."""


# --------------------------------------------------------------------------- #
# Schéma : une migration = un numéro + du SQL. Ne JAMAIS modifier une migration déjà publiée : en ajouter une.
# --------------------------------------------------------------------------- #

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE rafik.rides (
            ride_id            text PRIMARY KEY,
            passenger_id       text NOT NULL,
            state              text NOT NULL,
            driver_id          text,
            destination        jsonb NOT NULL,
            pickup             jsonb,
            price_millimes     integer NOT NULL CHECK (price_millimes >= 0),
            planned_route      jsonb NOT NULL DEFAULT '[]',
            alternative_routes jsonb NOT NULL DEFAULT '[]',
            distance_km        double precision,
            duration_min       double precision,
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE rafik.ride_events (
            id        bigserial PRIMARY KEY,
            ride_id   text NOT NULL,
            state     text NOT NULL,
            reason    text,
            driver_id text,
            at        timestamptz NOT NULL
        );
        CREATE INDEX ride_events_ride ON rafik.ride_events (ride_id, at);
        CREATE TABLE rafik.incidents (
            id         bigserial PRIMARY KEY,
            ride_id    text NOT NULL,
            level      text NOT NULL,
            reason     text NOT NULL,
            silent     boolean NOT NULL,
            mode       text NOT NULL,
            position   jsonb,
            status     text NOT NULL CHECK (status IN ('open', 'closed')),
            opened_at  timestamptz NOT NULL,
            updated_at timestamptz NOT NULL,
            closed_by  text,
            closed_at  timestamptz,
            notes      jsonb NOT NULL DEFAULT '[]',
            UNIQUE (ride_id, opened_at)
        );
        -- Un seul incident OUVERT par course (même règle que OperatorChannel).
        CREATE UNIQUE INDEX incidents_one_open ON rafik.incidents (ride_id) WHERE status = 'open';
        CREATE TABLE rafik.share_settings (
            ride_id        text PRIMARY KEY,
            mode           text NOT NULL CHECK (mode IN ('always', 'alert_only', 'never')),
            share_position boolean NOT NULL,
            updated_at     timestamptz NOT NULL
        );
        CREATE TABLE rafik.share_history (
            id          bigserial PRIMARY KEY,
            ride_id     text NOT NULL,
            before_mode text NOT NULL,
            after_mode  text NOT NULL,
            changed_by  text NOT NULL,
            at          timestamptz NOT NULL
        );
        """,
    ),
    (
        2,
        """
        -- Brouillon d'appariement par course (A-14, remplacé par les liens permanents ci-dessous) : jamais utilisé.
        CREATE TABLE rafik.pairings (
            ride_id         text PRIMARY KEY,
            code_hash       text,
            code_expires_at timestamptz,
            token_hash      text,
            issued_at       timestamptz NOT NULL,
            paired_at       timestamptz
        );
        """,
    ),
    (
        3,
        """
        -- Lien permanent passager <-> proche de confiance (A-14) : l'EMPREINTE du jeton, jamais le jeton.
        DROP TABLE IF EXISTS rafik.pairings;
        CREATE TABLE rafik.trusted_links (
            link_id      text PRIMARY KEY,
            passenger_id text NOT NULL,
            contact_id   text NOT NULL,
            contact_name text,
            token_hash   text NOT NULL,
            created_at   timestamptz NOT NULL,
            revoked_at   timestamptz
        );
        CREATE INDEX trusted_links_passenger ON rafik.trusted_links (passenger_id) WHERE revoked_at IS NULL;
        """,
    ),
]


def migrate(conninfo: str) -> int:
    """Applique les migrations manquantes. Retourne la version du schéma après coup."""
    try:
        with psycopg.connect(conninfo, connect_timeout=5) as conn:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
                conn.execute("CREATE SCHEMA IF NOT EXISTS rafik")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS rafik.schema_migrations "
                    "(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
                )
                row = conn.execute("SELECT coalesce(max(version), 0) FROM rafik.schema_migrations").fetchone()
                current = row[0] if row else 0
                for version, sql in MIGRATIONS:
                    if version > current:
                        conn.execute(sql)
                        conn.execute("INSERT INTO rafik.schema_migrations (version) VALUES (%s)", (version,))
                        current = version
                        logger.info("migration %d appliquée", version)
                return current
    except psycopg.Error as exc:
        raise StoreError(f"base inaccessible ou schéma impossible à préparer ({type(exc).__name__})") from None


class PostgresStore:
    def __init__(self, conninfo: str, *, queue_max: int = QUEUE_MAX, retry_delay_s: float = RETRY_DELAY_S) -> None:
        self._conninfo = conninfo
        self._retry_delay_s = retry_delay_s
        self.schema_version = migrate(conninfo)  # lève StoreError : on ne démarre pas sur un schéma inconnu
        self._queue: queue.Queue[Callable[[psycopg.Connection], None] | None] = queue.Queue(maxsize=queue_max)
        self._conn: psycopg.Connection | None = None
        self._dropped = 0
        self._thread = threading.Thread(target=self._run, name="rafik-pg-writer", daemon=True)
        self._thread.start()

    def __repr__(self) -> str:  # jamais l'URL
        return f"PostgresStore(schema v{self.schema_version})"

    # ------------------------------------------------------------------ fil d'écriture

    def _connection(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._conninfo, autocommit=True, connect_timeout=5)
        return self._conn

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                self._queue.task_done()
                break
            for attempt in range(1, RETRIES + 1):
                try:
                    job(self._connection())
                    break
                except Exception as exc:  # noqa: BLE001 — le fil ne doit jamais mourir
                    if self._conn is not None:
                        try:
                            self._conn.close()
                        except Exception:  # noqa: BLE001
                            pass
                        self._conn = None
                    if attempt == RETRIES:
                        self._dropped += 1
                        logger.error("écriture abandonnée après %d essais (%s)", RETRIES, type(exc).__name__)
                    else:
                        time.sleep(self._retry_delay_s)
            self._queue.task_done()
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def _submit(self, job: Callable[[psycopg.Connection], None]) -> None:
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            self._dropped += 1
            logger.error("file d'écriture pleine : écriture abandonnée (base trop lente ou coupée)")

    @property
    def dropped_writes(self) -> int:
        return self._dropped

    def flush(self, timeout_s: float = 5.0) -> bool:
        done = threading.Event()
        try:
            self._queue.put(lambda _conn: done.set(), timeout=timeout_s)
        except queue.Full:
            return False
        return done.wait(timeout_s)

    def close(self) -> None:
        self.flush(5.0)
        try:
            self._queue.put(None, timeout=1.0)
        except queue.Full:
            pass
        self._thread.join(timeout=5.0)

    # ------------------------------------------------------------------ écritures

    def save_ride(self, ride: RideRecord) -> None:
        def job(conn: psycopg.Connection) -> None:
            conn.execute(
                """
                INSERT INTO rafik.rides (ride_id, passenger_id, state, driver_id, destination, pickup, price_millimes,
                                         planned_route, alternative_routes, distance_km, duration_min)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ride_id) DO UPDATE SET
                    passenger_id = EXCLUDED.passenger_id, state = EXCLUDED.state, driver_id = EXCLUDED.driver_id,
                    destination = EXCLUDED.destination, pickup = EXCLUDED.pickup,
                    price_millimes = EXCLUDED.price_millimes, planned_route = EXCLUDED.planned_route,
                    alternative_routes = EXCLUDED.alternative_routes, distance_km = EXCLUDED.distance_km,
                    duration_min = EXCLUDED.duration_min, updated_at = now()
                """,
                (
                    ride.ride_id, ride.passenger_id, ride.state, ride.driver_id, Jsonb(ride.destination),
                    None if ride.pickup is None else Jsonb(ride.pickup), ride.price_millimes,
                    Jsonb(ride.planned_route), Jsonb(ride.alternative_routes), ride.distance_km, ride.duration_min,
                ),
            )

        self._submit(job)

    def append_ride_event(self, event: RideEventRecord) -> None:
        def job(conn: psycopg.Connection) -> None:
            conn.execute(
                "INSERT INTO rafik.ride_events (ride_id, state, reason, driver_id, at) VALUES (%s, %s, %s, %s, %s)",
                (event.ride_id, event.state, event.reason, event.driver_id, event.at),
            )

        self._submit(job)

    def save_incident(self, incident: IncidentRecord) -> None:
        def job(conn: psycopg.Connection) -> None:
            conn.execute(
                """
                INSERT INTO rafik.incidents (ride_id, level, reason, silent, mode, position, status, opened_at,
                                             updated_at, closed_by, closed_at, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (ride_id, opened_at) DO UPDATE SET
                    level = EXCLUDED.level, reason = EXCLUDED.reason, silent = EXCLUDED.silent, mode = EXCLUDED.mode,
                    position = EXCLUDED.position, status = EXCLUDED.status, updated_at = EXCLUDED.updated_at,
                    closed_by = EXCLUDED.closed_by, closed_at = EXCLUDED.closed_at, notes = EXCLUDED.notes
                """,
                (
                    incident.ride_id, incident.level, incident.reason, incident.silent, incident.mode,
                    None if incident.position is None else Jsonb(incident.position), incident.status,
                    incident.opened_at, incident.updated_at, incident.closed_by, incident.closed_at,
                    Jsonb(incident.notes),
                ),
            )

        self._submit(job)

    def save_share(self, share: ShareRecord, change: ShareChangeRecord | None = None) -> None:
        def job(conn: psycopg.Connection) -> None:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO rafik.share_settings (ride_id, mode, share_position, updated_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (ride_id) DO UPDATE SET mode = EXCLUDED.mode,
                        share_position = EXCLUDED.share_position, updated_at = EXCLUDED.updated_at
                    """,
                    (share.ride_id, share.mode, share.share_position, share.updated_at),
                )
                if change is not None:
                    conn.execute(
                        "INSERT INTO rafik.share_history (ride_id, before_mode, after_mode, changed_by, at) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (change.ride_id, change.before_mode, change.after_mode, change.by, change.at),
                    )

        self._submit(job)

    def save_link(self, link: LinkRecord) -> None:
        def job(conn: psycopg.Connection) -> None:
            conn.execute(
                """
                INSERT INTO rafik.trusted_links
                    (link_id, passenger_id, contact_id, contact_name, token_hash, created_at, revoked_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (link_id) DO UPDATE SET contact_name = EXCLUDED.contact_name,
                    revoked_at = EXCLUDED.revoked_at
                """,
                (link.link_id, link.passenger_id, link.contact_id, link.contact_name, link.token_hash,
                 link.created_at, link.revoked_at),
            )

        self._submit(job)

    def purge_closed_incidents(self, older_than: datetime) -> None:
        def job(conn: psycopg.Connection) -> None:
            conn.execute("DELETE FROM rafik.incidents WHERE status = 'closed' AND closed_at < %s", (older_than,))

        self._submit(job)

    # ------------------------------------------------------------------ lectures (démarrage)

    def _read(self, sql: str, params: tuple = ()) -> list[tuple]:
        try:
            with psycopg.connect(self._conninfo, connect_timeout=5) as conn:
                return conn.execute(sql, params).fetchall()
        except psycopg.Error as exc:
            raise StoreError(f"lecture impossible ({type(exc).__name__})") from None

    def load_rides(self) -> list[RideRecord]:
        rows = self._read(
            "SELECT ride_id, passenger_id, state, driver_id, destination, pickup, price_millimes, planned_route, "
            "alternative_routes, distance_km, duration_min FROM rafik.rides ORDER BY created_at"
        )
        return [RideRecord(*row) for row in rows]

    def load_incidents(self, *, open_only: bool = False) -> list[IncidentRecord]:
        where = "WHERE status = 'open'" if open_only else ""
        rows = self._read(
            "SELECT ride_id, level, reason, silent, mode, position, status, opened_at, updated_at, closed_by, "
            f"closed_at, notes FROM rafik.incidents {where} ORDER BY opened_at"
        )
        return [IncidentRecord(*row) for row in rows]

    def load_shares(self) -> list[ShareRecord]:
        rows = self._read("SELECT ride_id, mode, share_position, updated_at FROM rafik.share_settings")
        return [ShareRecord(*row) for row in rows]

    def load_links(self) -> list[LinkRecord]:
        rows = self._read(
            "SELECT link_id, passenger_id, contact_id, contact_name, token_hash, created_at, revoked_at "
            "FROM rafik.trusted_links ORDER BY created_at"
        )
        return [LinkRecord(*row) for row in rows]


def open_store(conninfo: str | None = None) -> Store:
    """Fabrique : `PostgresStore` si une URL est donnée (ou dans RAFIK_DATABASE_URL), sinon `NullStore`.

    Si la base est configurée mais injoignable, on journalise FORT et on continue sans persistance plutôt que de
    refuser de démarrer : l'application de sûreté doit rester utilisable. Le message ne contient jamais l'URL."""
    url = conninfo if conninfo is not None else os.environ.get(ENV_URL, "").strip()
    if not url:
        logger.warning("%s absent : aucune persistance, tout reste en mémoire (perdu au redémarrage)", ENV_URL)
        return NullStore()
    try:
        store = PostgresStore(url)
    except StoreError as exc:
        logger.error("PERSISTANCE DÉSACTIVÉE : %s", exc)
        return NullStore()
    logger.info("persistance PostgreSQL active (%r)", store)
    return store
