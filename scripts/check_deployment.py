"""Read-only deployment contract check. Never submits a routing outcome."""
import argparse
import json
from urllib.error import URLError
from urllib.request import urlopen

DEMO = "https://enterprise-ai-workload-intelligence-richa.onrender.com"
REQUIRED = {
    "/health": "get", "/shadow-route": "post",
    "/telemetry/outcomes": "post", "/insights": "get",
}


def missing_contract(schema):
    paths = schema.get("paths", {})
    missing = [f"{method.upper()} {path}" for path, method in REQUIRED.items()
               if method not in paths.get(path, {})]
    operation = paths.get("/telemetry/outcomes", {}).get("post", {})
    body = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
    model = body.get("schema", {})
    if "$ref" in model:
        key = model["$ref"].rsplit("/", 1)[-1]
        model = schema.get("components", {}).get("schemas", {}).get(key, {})
    fields = model.get("properties", {})
    missing.extend(f"outcome.{field}" for field in ("decision_id", "attempt_id")
                   if field not in fields)
    return missing


def check(base):
    def get(path):
        with urlopen(base.rstrip("/") + path, timeout=90) as response:
            return json.load(response)

    if get("/health").get("status") != "ok":
        raise RuntimeError("Health check failed")
    missing = missing_contract(get("/openapi.json"))
    if missing:
        raise RuntimeError("Healthy service, missing API contract: " + ", ".join(missing))
    print("Health and retry-aware API contract passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=DEMO)
    try:
        check(parser.parse_args().base)
    except (URLError, TimeoutError, ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
