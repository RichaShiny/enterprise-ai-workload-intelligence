"""Persistent, transactional outcome storage for a single trusted application."""
import psycopg
from psycopg.types.json import Jsonb
from dataclasses import asdict

from src.telemetry.schema import TelemetryEvent
from src.telemetry.store import execution_key, replay_timestamp


class PostgresTelemetryStore:
    def __init__(self, dsn: str):
        self._dsn = dsn
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(1723014901)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS routing_outcomes (
                    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    execution_key text UNIQUE,
                    payload jsonb NOT NULL
                )
            """)

    def _connect(self):
        return psycopg.connect(self._dsn, connect_timeout=5)

    def log(self, event: TelemetryEvent) -> str | None:
        row = asdict(event)
        key = execution_key(row)
        with self._connect() as db:
            inserted = db.execute("""
                INSERT INTO routing_outcomes(execution_key, payload)
                VALUES (%s, %s) ON CONFLICT (execution_key) DO NOTHING
                RETURNING id
            """, (key, Jsonb(row))).fetchone()
            if inserted:
                return None
            existing = db.execute(
                "SELECT payload FROM routing_outcomes WHERE execution_key = %s", (key,)
            ).fetchone()
            return replay_timestamp(existing[0], row)

    def load(self) -> list[dict]:
        with self._connect() as db:
            return [row[0] for row in db.execute(
                "SELECT payload FROM routing_outcomes ORDER BY id"
            )]
