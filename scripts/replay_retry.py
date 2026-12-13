"""Offline diagnostic, run with python -m scripts.replay_retry from repo root."""
from tempfile import TemporaryDirectory
from unittest.mock import patch
from fastapi.testclient import TestClient
from src.api import main
from src.telemetry.store import TelemetryStore

def replay(client):
    workload = dict(task_type="retrieval", complexity="high", sensitivity="low")
    request = dict(workload, risk_level="low", min_success_probability=0.90,
                   active_strategy="direct_small")
    def decide():
        response = client.post("/shadow-route", json=request)
        response.raise_for_status()
        return response.json()
    for i in range(34):
        shadow = decide()
        outcome = dict(workload, workload_id=f"demo-{i}", decision_id=shadow["decision_id"],
                       strategy="direct_small", shadow_mode=True, success=True,
                       recommended_strategy=shadow["recommended_strategy"], latency_ms=250,
                       estimated_cost_usd=0.002)
        client.post("/telemetry/outcomes", json=outcome).raise_for_status()
    def report(label):
        shadow = decide()
        small = next(c for c in shadow["recommendation"]["candidates"]
                     if c["strategy"] == "direct_small")
        print(label, small["sample_count"], f'{small["conservative_success_probability"]:.2%}',
              shadow["recommended_strategy"])
    report("34 distinct outcomes:")
    retry = client.post("/telemetry/outcomes", json=outcome)
    print("Retry HTTP status", retry.status_code)
    report("After identical retry:")
    rows = main.telemetry_store.load()
    print("Rows:", len(rows), "Unique decisions:", len({r["decision_id"] for r in rows}))

if __name__ == "__main__":
    with TemporaryDirectory() as directory, patch.object(
        main, "telemetry_store", TelemetryStore(directory + "/events.jsonl")
    ):
        with patch.dict("os.environ", {"OTEL_SDK_DISABLED": "true"}), TestClient(main.app) as client:
            replay(client)
