import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.api import main
from src.telemetry.store import TelemetryStore


@pytest.fixture(params=["file", "postgres"])
def store(request, tmp_path, monkeypatch):
    if request.param == "postgres":
        dsn = os.getenv("TEST_TELEMETRY_DATABASE_URL")
        if not dsn:
            pytest.skip("Set TEST_TELEMETRY_DATABASE_URL to a disposable database")
        from src.telemetry.postgres import PostgresTelemetryStore
        backend = PostgresTelemetryStore(dsn)
    else:
        backend = TelemetryStore(tmp_path / "events.jsonl")
    monkeypatch.setattr(main, "telemetry_store", backend)
    return backend


def test_racing_retries_conflicts_and_separate_attempts(store):
    decision = str(uuid4())
    body = dict(workload_id="w", task_type="retrieval", sensitivity="low",
                strategy="direct_small", decision_id=decision, latency_ms=9, success=True)
    with TestClient(main.app) as client:
        def send(payload):
            return client.post("/telemetry/outcomes", json=payload)

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(send, [body] * 12))
        assert all(r.status_code == 201 for r in responses)
        assert sum(r.json()["replayed"] for r in responses) == 11
        assert len({r.json()["timestamp"] for r in responses}) == 1
        assert send(dict(body, success=False)).status_code == 409
        second = dict(body, attempt_id="second", success=False)
        assert not send(second).json()["replayed"]
        assert send(second).json()["replayed"]
        rows = [r for r in store.load() if r.get("decision_id") == decision]
        assert [r["success"] for r in rows] == [True, False]


def test_attempt_without_decision_is_scoped_to_workload(store):
    body = dict(workload_id=str(uuid4()), task_type="retrieval", sensitivity="low",
                strategy="direct_small", attempt_id="first", latency_ms=8)
    with TestClient(main.app) as client:
        def post(**changes):
            return client.post("/telemetry/outcomes", json={**body, **changes}).json()
        assert not post()["replayed"]
        assert post()["replayed"]
        assert not post(workload_id=str(uuid4()))["replayed"]
        assert not post(attempt_id=None)["replayed"]
        assert not post(attempt_id=None)["replayed"]
