from src.api.main import app
from scripts.check_deployment import missing_contract


def test_current_api_and_older_healthy_deployment():
    schema = app.openapi()
    assert missing_contract(schema) == []
    old = {**schema, "components": {"schemas": {"OutcomeRequest": {
        "properties": {"decision_id": {}}
    }}}}
    assert missing_contract(old) == ["outcome.attempt_id"]


def test_missing_outcome_endpoint():
    assert "POST /telemetry/outcomes" in missing_contract({"paths": {}})
