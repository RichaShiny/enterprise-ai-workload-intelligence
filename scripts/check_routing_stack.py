"""Exercise only the local compose.routing.yml demo, using synthetic data."""
import json
import time
from urllib.request import Request, urlopen
from uuid import uuid4


def request(port, path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = Request(f"http://127.0.0.1:{port}{path}", data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def main():
    workload = dict(task_type="retrieval", complexity="high", sensitivity="low")
    route = dict(workload, risk_level="low", active_strategy="direct_small",
                 min_success_probability=.9)
    before = request(18000, "/insights")["events_recorded"]
    endpoint = "/v1/projects/default/spans?limit=100"
    seen = {s["id"] for s in request(16006, endpoint)["data"]}
    shadow = request(18000, "/shadow-route", route)
    outcome = dict(workload, decision_id=shadow["decision_id"], workload_id=str(uuid4()),
                   strategy=shadow["active_strategy"], shadow_mode=True, success=True,
                   recommended_strategy=shadow["recommended_strategy"], latency_ms=250)
    first = request(18000, "/telemetry/outcomes", outcome)
    second = request(18000, "/telemetry/outcomes", outcome)
    after = request(18000, "/insights")["events_recorded"]
    if first["replayed"] or not second["replayed"] or after != before + 1:
        raise RuntimeError("Unexpected delivery count. Run against an idle demo.")
    print(f"Two deliveries, one new row. Total outcomes: {after}")
    for _ in range(20):
        spans = [s for s in request(16006, endpoint)["data"] if s["id"] not in seen]
        names = {s["name"] for s in spans}
        replay = any(s["attributes"].get("outcome.replayed") for s in spans)
        if replay and {"routing.shadow", "routing.record_outcome"} <= names:
            print("Phoenix received routing and outcome spans.")
            return
        time.sleep(1)
    raise RuntimeError("Expected spans missing from Phoenix")


if __name__ == "__main__":
    main()
