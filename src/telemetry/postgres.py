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

    def routing_summary(self, task_type, complexity, sensitivity, strategies, min_samples):
        """One snapshot, returning at most one qualifying cohort per strategy."""
        from psycopg.rows import dict_row

        # Keep the priority order aligned with TelemetryEstimator._build_match_levels.
        # Pending results count toward cohort size, but never as successes or failures.
        with self._connect() as db, db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""
                WITH history AS MATERIALIZED (
                    SELECT payload->>'strategy' AS strategy,
                           payload->>'task_type' = %(task)s AS same_task,
                           payload->>'complexity' = %(complexity)s AS same_complexity,
                           payload->>'sensitivity' = %(sensitivity)s AS same_sensitivity,
                           (payload->>'success')::boolean AS success,
                           (payload->>'latency_ms')::double precision AS latency,
                           (payload->>'estimated_cost_usd')::double precision AS cost,
                           (payload->>'verification_passed')::boolean AS verified
                    FROM routing_outcomes
                    WHERE payload->>'strategy' = ANY(%(strategies)s)
                )
                SELECT DISTINCT ON (strategy) strategy, match_level,
                       count(*) AS sample_count, count(success) AS success_sample_count,
                       avg(success::int)::float8 AS success_rate,
                       avg(latency) AS avg_latency_ms,
                       avg(cost) AS avg_cost_usd,
                       avg(verified::int)::float8 AS verification_pass_rate
                FROM history
                CROSS JOIN LATERAL (VALUES
                    (1, 'exact', same_task AND same_complexity AND same_sensitivity),
                    (2, 'task_and_sensitivity', same_task AND same_sensitivity),
                    (3, 'task_and_complexity', same_task AND same_complexity),
                    (4, 'task', same_task),
                    (5, 'strategy', true)
                ) AS cohorts(priority, match_level, matches)
                WHERE matches AND (priority <= 2 OR %(sensitivity)s <> 'high')
                GROUP BY strategy, priority, match_level
                HAVING count(*) >= %(minimum)s
                ORDER BY strategy, priority
            """, dict(task=task_type, complexity=complexity, sensitivity=sensitivity,
                      strategies=strategies, minimum=min_samples))
            return cursor.fetchall()
