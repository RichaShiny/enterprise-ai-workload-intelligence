# Local routing lab

From the repository root, with Docker Compose v2 and Python 3 installed, run

```sh
docker compose -p routinglab -f compose.routing.yml up --build --wait
python3 scripts/check_routing_stack.py
```

Open [the API console](http://127.0.0.1:18000/console), [recorded outcomes](http://127.0.0.1:18000/insights)
and [Phoenix](http://127.0.0.1:16006). Select the default project. The script
submits one synthetic retrieval outcome twice. Expect one new PostgreSQL
row, a routing.shadow span and two routing.record_outcome spans. The retry
has outcome.replayed=true. It checks for fresh spans in the latest 100
records, so use an idle demo. The operations have separate trace IDs.

The compose file binds the UI and API to loopback, uses local-only demo
database credentials and disables Phoenix authentication. Use synthetic
data only. Do not expose the stack or reuse its credentials. Production use
requires authenticated writers, isolated storage, access control and a
secured OTLP endpoint. No external model calls are needed.

Stop the stack with `docker compose -p routinglab -f compose.routing.yml down`.
PostgreSQL outcomes persist in a named volume. Treat Phoenix's local traces
as disposable. The separate relational workload ledger and audit logs remain
local files.

## Outcome identity

For POST /telemetry/outcomes, send the decision_id returned by /shadow-route.
For multiple executions under one decision, also send a distinct attempt_id
per execution, keeping it stable on retries. Without decision_id, attempt_id
is scoped by workload_id. Without either identifier, legacy writes append
and cannot be deduplicated. Use globally unique decision IDs within a store.

An identical retry preserves HTTP 201 for compatibility, returns replayed=true
and keeps the original timestamp. A different payload for an existing identity
returns 409. Outcomes are immutable, so submit a final result once known.
An attempt is a real execution, not a network delivery. The estimator counts
distinct attempts and does not correct for correlation between attempts.

The default file backend serializes writes with a process lock and POSIX
file locks. Use one process on non-POSIX systems. Existing duplicate rows
are not rewritten. PostgreSQL is opt-in via TELEMETRY_DATABASE_URL and
creates routing_outcomes at startup in the configured database. The API
needs permission to create this table. Switching stores starts a separate
history. There is no automatic import or silent fallback to JSONL.
Both backends still load history for estimation. Benchmark larger datasets
before relying on this design for high throughput.

## Checks and dependencies

Run `python -m scripts.replay_retry` in a development environment with
the API dependencies and httpx installed. The local JSONL replay stays at
34 outcomes and 89.85% after a duplicate submission. The regression test
also checks that a genuine 35th success crosses 90%.

For PostgreSQL tests set TEST_TELEMETRY_DATABASE_URL to a disposable
database. Tests insert synthetic records. The Docker build uses the uv
lockfile. Regenerate with the command at the top of requirements-api.lock
after editing requirements-api.txt. Add --upgrade to intentionally refresh pins.

## Verify the public release

Run `python3 scripts/check_deployment.py` after a Render deployment. It reads
only the public health and OpenAPI endpoints and exits nonzero if the service
is healthy but lacks the retry-aware outcome contract. Use `--base
http://127.0.0.1:18000` for the local stack. A passing schema check does not
prove a particular commit is deployed or that a database is configured.
