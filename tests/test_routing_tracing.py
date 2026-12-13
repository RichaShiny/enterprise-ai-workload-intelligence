import pytest
from fastapi.testclient import TestClient
from opentelemetry.exporter.otlp.proto.http import trace_exporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from src.api import main
from src.telemetry.store import TelemetryStore


@pytest.fixture
def exporter(monkeypatch, tmp_path):
    sink = InMemorySpanExporter()
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://localhost:4318/v1/traces")
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", lambda endpoint: sink)
    monkeypatch.setattr(main, "telemetry_store", TelemetryStore(str(tmp_path / "events")))
    return sink


ROUTE = dict(task_type="sensitive-input", risk_level="high", sensitivity="low")
OUTCOME = dict(workload_id="private-id", task_type="sensitive-input", sensitivity="low",
               strategy="private-strategy", model="private-model", latency_ms=75)


def test_routing_spans_flush_and_only_export_operational_fields(exporter):
    with TestClient(main.app) as client:
        assert client.post("/route", json=ROUTE).status_code == 200
        body = dict(ROUTE, active_strategy="private-strategy")
        assert client.post("/shadow-route", json=body).json()["disagrees_with_active_strategy"]
        data = dict(OUTCOME, shadow_mode=True, success=False, estimated_cost_usd=0.0)
        assert client.post("/telemetry/outcomes", json=data).status_code == 201
        assert client.post("/telemetry/outcomes", json=OUTCOME).status_code == 201

    route, shadow, outcome, pending = exporter.get_finished_spans()
    assert [route.name, shadow.name, outcome.name] == [
        "routing.route", "routing.shadow", "routing.record_outcome"
    ]
    assert dict(route.attributes) == {
        "routing.source": "risk_guardrail", "routing.strategy": "direct_frontier",
    }
    assert dict(shadow.attributes) == {**route.attributes, "routing.disagrees": True}
    assert dict(outcome.attributes) == {
        "outcome.shadow_mode": True, "outcome.latency_ms": 75,
        "outcome.success": False, "outcome.estimated_cost_usd": 0.0,
    }
    assert dict(pending.attributes) == {"outcome.shadow_mode": False, "outcome.latency_ms": 75}


def test_error_status_without_exception_content(exporter, monkeypatch):
    def fail(event):
        raise OSError("private error detail")

    monkeypatch.setattr(main.telemetry_store, "log", fail)
    with TestClient(main.app, raise_server_exceptions=False) as client:
        assert client.post("/telemetry/outcomes", json=OUTCOME).status_code == 500
    span, = exporter.get_finished_spans()
    assert span.status.status_code.name == "ERROR"
    assert not span.status.description
    assert not span.events


@pytest.mark.parametrize("disabled", [True, False])
def test_no_export_without_opt_in(exporter, monkeypatch, disabled):
    if disabled:
        monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    else:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    with TestClient(main.app) as client:
        assert client.post("/route", json=ROUTE).status_code == 200
    assert not exporter.get_finished_spans()
