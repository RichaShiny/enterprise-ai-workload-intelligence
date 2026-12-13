# One routing snapshot per decision

The strategy selector compares all three candidates against the same observed
history. A concurrent insert becomes visible on the next decision, with no
shared cache. High-risk requests still bypass the selector.

The JSONL backend reads the file once. PostgreSQL 12+ computes each strategy's
most specific sufficiently populated cohort in one statement, returning at
most one aggregate row per strategy. The materialized CTE extracts JSON fields
once before expanding the matching levels. Pending outcomes count toward cohort
size but do not count toward the Wilson interval. High sensitivity disallows
fallbacks that relax sensitivity. The parity test covers all five match levels.

## Reproduce the timing comparison

Install the API requirements and set TEST_TELEMETRY_DATABASE_URL to a
disposable PostgreSQL database with permission to create a schema. Run

```sh
python -m scripts.benchmark_snapshot
```

The script creates and removes its own schema. It seeds 10,000 synthetic
outcomes, warms both paths and alternates their order over 11 measured pairs.
The baseline reads full history once per strategy. The benchmark checks that
the full decision objects agree for this fixture. Results measure local
selector latency including connection setup, excluding HTTP and model calls.

This query still scans history. Runtime and memory depend on history size,
workload mix, database settings and network latency. Aggregation order can
affect the last digits of floating-point averages. The insights endpoint
continues to read the raw history.
