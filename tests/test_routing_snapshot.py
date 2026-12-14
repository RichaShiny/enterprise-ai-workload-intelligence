import os
from uuid import uuid4

import pytest

from src.execution.strategy_selector import STRATEGIES, StrategySelector
from src.telemetry.estimator import TelemetryEstimator
from src.telemetry.schema import TelemetryEvent
from src.telemetry.store import TelemetryStore


def sample(i, strategy, **changes):
    fields = dict(workload_id=str(i), strategy=strategy, model="fixture",
                  task_type="retrieval", complexity="medium", sensitivity="low",
                  input_tokens=None, output_tokens=None, total_tokens=None,
                  latency_ms=100 + i, escalated=False, success=[True, False, None][i % 3],
                  estimated_cost_usd=.125 if i % 2 else None,
                  verification_passed=[True, None, False][i % 3],
                  verification_confidence=None)
    return TelemetryEvent(**{**fields, **changes})


def test_one_snapshot_per_decision_and_no_cross_request_cache(tmp_path, monkeypatch):
    store = TelemetryStore(tmp_path / "history")
    selector = StrategySelector(TelemetryEstimator(store))
    calls = []
    load = store.load

    def counted():
        calls.append(1)
        return load()

    monkeypatch.setattr(store, "load", counted)
    assert selector.select("retrieval", "medium", "low").source == "fallback_policy"
    assert len(calls) == 1
    for strategy in STRATEGIES:
        for i in range(20):
            store.log(sample(i, strategy, success=True))
    result = selector.select("retrieval", "medium", "low")
    assert len(calls) == 2
    assert result.source == "observed_telemetry"
    assert [row["sample_count"] for row in result.candidates] == [20, 20, 20]


def test_postgres_snapshot_matches_file_backoff_and_nulls(tmp_path, monkeypatch):
    dsn = os.getenv("TEST_TELEMETRY_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires disposable PostgreSQL")
    from src.telemetry.postgres import PostgresTelemetryStore
    pg = PostgresTelemetryStore(dsn)
    local = TelemetryStore(tmp_path / "events")
    cases = [
        ("exact", {}), ("task_and_sensitivity", {"complexity": "high"}),
        ("task_and_complexity", {"sensitivity": "medium"}),
        ("task", {"sensitivity": "medium", "complexity": "high"}),
        ("strategy", {"task_type": "other"}),
        ("sparse", {}), ("pending", {"success": None}),
        ("mixed", {}), ("sensitive", {"sensitivity": "high"}),
    ]
    names = [str(uuid4()) for _ in cases]
    for strategy, (case, changes) in zip(names, cases):
        for i in range(4 if case == "sparse" else 6):
            if case == "mixed" and i == 4:
                changes = {"complexity": "high"}
            event = sample(i, strategy, **changes)
            local.log(event)
            pg.log(event)
    monkeypatch.setattr(pg, "load", lambda: pytest.fail("raw history fetched"))
    for sensitivity in ("low", "high"):
        args = ("retrieval", "medium", sensitivity, names)
        actual = TelemetryEstimator(pg).estimate_many(*args)
        assert actual == TelemetryEstimator(local).estimate_many(*args)
        if sensitivity == "low":
            assert [actual[n].match_level for n in names[:5]] == [c[0] for c in cases[:5]]
            assert actual[names[5]] is None
            assert actual[names[6]].success_sample_count == 0
            assert actual[names[7]].match_level == "task_and_sensitivity"
        else:
            assert all(actual[n] is None for n in names[:-1])
            assert actual[names[-1]].match_level == "exact"
