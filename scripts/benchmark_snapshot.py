"""Compare legacy per-strategy loads with one PostgreSQL routing snapshot."""
import os
from statistics import median
from time import perf_counter
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from src.execution.strategy_selector import STRATEGIES, StrategySelector
from src.telemetry.estimator import TelemetryEstimator
from src.telemetry.postgres import PostgresTelemetryStore


class LegacyEstimator(TelemetryEstimator):
    def estimate_many(self, task_type, complexity, sensitivity, strategies):
        return {s: self._from_events(self.store.load(), task_type, complexity, sensitivity, s)
                for s in strategies}


def benchmark(dsn, size=10000, repetitions=11):
    # Isolate fixtures from application data even if the test database is reused.
    schema = "bench_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
        try:
            scoped = psycopg.conninfo.make_conninfo(dsn, options=f"-c search_path={schema}")
            store = PostgresTelemetryStore(scoped)
            with psycopg.connect(scoped) as db, db.cursor() as cur:
                with cur.copy("COPY routing_outcomes(payload) FROM STDIN") as copy:
                    for i in range(size):
                        copy.write_row((Jsonb(dict(
                            strategy=STRATEGIES[i % 3], task_type="retrieval",
                            sensitivity="low", complexity="medium", success=i % 10 != 0,
                            latency_ms=100 + i % 50, estimated_cost_usd=(1 + i % 3) / 128,
                            verification_passed=None, workload_id=str(i)
                        )),))
                db.execute("ANALYZE routing_outcomes")
            selectors = [StrategySelector(cls(store)) for cls in (LegacyEstimator, TelemetryEstimator)]
            timings = [[], []]
            expected = selectors[0].select("retrieval", "medium", "low")
            for i in range(repetitions + 1):
                for j in (i % 2, 1 - i % 2):
                    start = perf_counter()
                    decision = selectors[j].select("retrieval", "medium", "low")
                    elapsed = 1000 * (perf_counter() - start)
                    if decision != expected:
                        raise RuntimeError("Routing decisions differ")
                    if i:
                        timings[j].append(elapsed)
            old, new = map(median, timings)
            print(f"{size} rows, {repetitions} timed pairs, identical decisions")
            print(f"Median selector time: {old:.2f} ms -> {new:.2f} ms ({old/new:.2f}x)")
        finally:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")


if __name__ == "__main__":
    benchmark(os.environ["TEST_TELEMETRY_DATABASE_URL"])
