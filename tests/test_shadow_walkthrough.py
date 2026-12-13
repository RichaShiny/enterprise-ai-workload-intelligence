"""Reproduce the worked example in docs/shadow-routing.svg."""
from fastapi.testclient import TestClient
from pytest import approx

from src.api import main
from src.telemetry.store import TelemetryStore


def test_shadow_recommendation_crosses_success_floor(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "telemetry_store", TelemetryStore(str(tmp_path / "events.jsonl")))
    workload = dict(task_type="retrieval", complexity="high", sensitivity="low")
    request = dict(workload, risk_level="low", min_success_probability=0.90,
                   active_strategy="direct_small")

    with TestClient(main.app) as client:
        for previous in range(36):
            response = client.post("/shadow-route", json=request)
            assert response.status_code == 200
            shadow = response.json()
            decision = shadow["recommendation"]
            if previous in (30, 34, 35):
                small = next(c for c in decision["candidates"] if c["strategy"] == "direct_small")
                bound = small["conservative_success_probability"]
                print(f'{previous}/{previous}  {bound:.2%}  {shadow["recommended_strategy"]}')
                assert small["success_probability"] == 1
                assert bound == approx(previous / (previous + 1.96**2))
                assert small["eligible"] is (previous == 35)
                assert shadow["disagrees_with_active_strategy"] is (previous < 35)
                if previous < 35:
                    assert decision["routing_source"] == "fallback_policy"
                    assert shadow["recommended_strategy"] == "verified_cascade"
                else:
                    assert decision["routing_source"] == "observed_telemetry"
                    assert shadow["recommended_strategy"] == "direct_small"
            if previous == 35:
                break

            # Only the caller's active strategy gets an outcome.
            outcome = dict(
                workload, workload_id=f"example-{previous}", decision_id=shadow["decision_id"],
                strategy=shadow["active_strategy"], recommended_strategy=shadow["recommended_strategy"],
                routing_source=decision["routing_source"], shadow_mode=True, success=True,
                latency_ms=250, estimated_cost_usd=0.002,
            )
            receipt = client.post("/telemetry/outcomes", json=outcome)
            assert receipt.status_code == 201
            if previous == 33:
                retry = client.post("/telemetry/outcomes", json=outcome).json()
                assert retry["replayed"]
                assert retry["timestamp"] == receipt.json()["timestamp"]
                assert client.get("/insights").json()["completed_outcomes"] == 34

        summary = client.get("/insights").json()
        assert summary["completed_outcomes"] == 35
        assert [row["strategy"] for row in summary["by_strategy"]] == ["direct_small"]
