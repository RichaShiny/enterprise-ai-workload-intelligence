"""Outcome delivery semantics shared by the local and PostgreSQL stores."""
import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path
from threading import RLock

from src.telemetry.schema import TelemetryEvent

if os.name == "posix":
    import fcntl

_local_lock = RLock()


class OutcomeConflict(Exception):
    """The caller reused an execution identity with different data."""


def execution_key(row):
    decision = row.get("decision_id")
    attempt = row.get("attempt_id")
    if not decision and not attempt:
        return None  # Preserve legacy append-only clients.
    identity = ["decision", decision, attempt] if decision else [
        "workload", row["workload_id"], attempt
    ]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def replay_timestamp(existing, incoming):
    # Ignore server receipt time and normalize missing optional fields in old logs.
    def payload(row):
        return {k: v for k, v in row.items() if v is not None and k != "timestamp"}

    if payload(existing) != payload(incoming):
        raise OutcomeConflict()
    return existing["timestamp"]


class TelemetryStore:
    def __init__(self, path: str = "data/telemetry/events.jsonl"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: TelemetryEvent) -> str | None:
        """Return the original timestamp for a replay, None for a new event."""
        row = asdict(event)
        key = execution_key(row)
        with _local_lock, self.path.open("a+", encoding="utf-8") as stream:
            if os.name == "posix":
                fcntl.flock(stream, fcntl.LOCK_EX)
            if key:
                stream.seek(0)
                for line in stream:
                    existing = json.loads(line)
                    if execution_key(existing) == key:
                        return replay_timestamp(existing, row)
            stream.write(json.dumps(row, allow_nan=False) + "\n")
        return None

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        with _local_lock, self.path.open(encoding="utf-8") as stream:
            if os.name == "posix":
                fcntl.flock(stream, fcntl.LOCK_SH)
            return [json.loads(line) for line in stream if line.strip()]


def configured_store():
    dsn = os.getenv("TELEMETRY_DATABASE_URL")
    if dsn:
        from src.telemetry.postgres import PostgresTelemetryStore
        return PostgresTelemetryStore(dsn)
    return TelemetryStore(os.getenv("TELEMETRY_PATH", "data/telemetry/events.jsonl"))
