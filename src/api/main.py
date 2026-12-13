import os
from datetime import datetime
from collections import Counter
from pathlib import Path
from statistics import mean
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from src.evaluation.release_audit import RoutingReleaseStore
from src.evaluation.routing_release import evaluate_routing_policy_change
from src.evaluation.delegation_observability import (
    evaluate_delegation_cohort_balance,
    evaluate_delegation_evidence,
    recommend_delegation_rollout,
    summarize_delegation_events,
)
from src.execution.delegation_policy import evaluate_delegation_policy
from src.storage.workload_ledger import IdempotencyConflict, RelationalWorkloadLedger, schema_relationships
from src.execution.strategy_selector import StrategySelector
from src.policy_assistant.audit import PolicyChangeStore
from src.policy_assistant.change_gate import evaluate_policy_change
from src.policy_assistant.catalog import catalog_metadata
from src.policy_assistant.evaluation import evaluate_policy_assistant
from src.policy_assistant.provider import PolicySummaryProvider
from src.policy_assistant.lifecycle import decide_policy_response
from src.policy_assistant.service import APPROVED_POLICIES, ApprovedPolicyAssistant, PolicyDocument
from src.telemetry.estimator import TelemetryEstimator
from src.telemetry.schema import TelemetryEvent
from src.telemetry.store import OutcomeConflict, TelemetryStore, configured_store
from src.telemetry.tracing import operation, tracing_lifespan

app = FastAPI(
    lifespan=tracing_lifespan,
    title="Enterprise AI Workload Intelligence",
    description="Production-style API for workload-aware AI routing.",
    version="1.0.0",
)


class RouteRequest(BaseModel):
    task_type: str
    sensitivity: str
    risk_level: str
    complexity: str = "medium"
    min_success_probability: float = Field(default=0.80, gt=0, le=1)
    max_latency_ms: float = Field(default=6000, gt=0)


class ShadowRouteRequest(RouteRequest):
    active_strategy: str = Field(
        description="The strategy the application used for this workload."
    )


class OutcomeRequest(BaseModel):
    model_config = {"allow_inf_nan": False}

    workload_id: str
    task_type: str
    complexity: str = "medium"
    sensitivity: str
    strategy: str
    model: str = "unspecified"
    latency_ms: float = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    escalated: bool = False
    verification_passed: bool | None = None
    verification_confidence: float | None = Field(default=None, ge=0, le=1)
    estimated_cost_usd: float | None = Field(default=None, ge=0)
    success: bool | None = None
    decision_id: str | None = Field(default=None, min_length=1)
    attempt_id: str | None = Field(default=None, min_length=1, max_length=128)
    recommended_strategy: str | None = None
    routing_source: str | None = None
    shadow_mode: bool = False
    delegation_operation: str | None = Field(default=None, max_length=100)
    delegation_execution_path: str | None = Field(default=None, max_length=100)
    delegation_worker_profile: str | None = Field(default=None, max_length=100)
    context_units: int | None = Field(default=None, ge=0)


class PolicyAssistantRequest(BaseModel):
    question: str = Field(min_length=5, max_length=500)
    department: str | None = None
    complexity: str = "medium"
    sensitivity: str = "medium"
    risk_level: str = "medium"

    @field_validator("question", mode="before")
    @classmethod
    def normalize_question(cls, value):
        if isinstance(value, str):
            value = value.strip()
        return value


class DecisionAssistantRequest(PolicyAssistantRequest):
    """A general operator question, evaluated within this demo's explicit scope."""
    task_type: str = "retrieval"
    min_success_probability: float = Field(default=0.80, gt=0, le=1)
    max_latency_ms: float = Field(default=6000, gt=0)


class PolicyDocumentInput(BaseModel):
    document_id: str = Field(min_length=3, max_length=100)
    title: str = Field(min_length=3, max_length=200)
    department: str = Field(min_length=2, max_length=100)
    version: str = Field(min_length=1, max_length=50)
    text: str = Field(min_length=20, max_length=10_000)


class PolicyChangeRequest(BaseModel):
    candidate_policies: list[PolicyDocumentInput] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)


class CounterfactualOutcomeInput(BaseModel):
    """One tool-specific outcome for a workload in a release-evaluation table."""
    event_id: str = Field(min_length=1, max_length=200)
    tool: str = Field(min_length=1, max_length=100)
    observed_tool: str = Field(min_length=1, max_length=100)
    department: str = Field(min_length=1, max_length=100)
    workflow: str = Field(min_length=1, max_length=100)
    task_type: str = Field(min_length=1, max_length=100)
    complexity: str = Field(min_length=1, max_length=30)
    sensitivity: str = Field(min_length=1, max_length=30)
    business_priority: int = Field(ge=1, le=5)
    expected_quality: float = Field(ge=0, le=1)
    success_probability: float = Field(ge=0, le=1)
    expected_corrections: float = Field(ge=0)
    expected_latency_ms: float = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0)
    task_success: float = Field(ge=0, le=1)
    quality_score: float = Field(ge=0, le=1)
    latency_ms: float = Field(ge=0)
    human_corrections: float = Field(ge=0)


class RoutingReleaseRequest(BaseModel):
    baseline_policy: str = Field(min_length=1, max_length=100)
    candidate_policy: str = Field(min_length=1, max_length=100)
    outcomes: list[CounterfactualOutcomeInput] = Field(min_length=1, max_length=10_000)
    default_tolerance: float = Field(default=0.02, ge=0)
    metric_tolerances: dict[str, float] | None = None
    note: str | None = Field(default=None, max_length=500)


class DelegationRequest(BaseModel):
    operation: str = Field(min_length=1, max_length=100)
    context_units: int = Field(ge=0)
    sensitivity: str = Field(min_length=1, max_length=30)
    risk_level: str = Field(min_length=1, max_length=30)
    reference_available: bool = False
    minimum_context_units: int = Field(default=10_000, ge=0)


class LedgerTraceRequest(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=200)
    workload_id: str = Field(min_length=1, max_length=200)
    task_type: str = Field(min_length=1, max_length=100)
    complexity: str = Field(min_length=1, max_length=30)
    sensitivity: str = Field(min_length=1, max_length=30)
    workload_created_at: str = Field(min_length=1, max_length=64)
    decision_id: str = Field(min_length=1, max_length=200)
    policy_name: str = Field(min_length=1, max_length=100)
    execution_path: str = Field(min_length=1, max_length=100)
    routing_source: str = Field(min_length=1, max_length=100)
    decided_at: str = Field(min_length=1, max_length=64)
    execution_id: str = Field(min_length=1, max_length=200)
    worker_profile: str | None = Field(default=None, max_length=100)
    model_name: str = Field(min_length=1, max_length=100)
    started_at: str = Field(min_length=1, max_length=64)
    outcome_id: str = Field(min_length=1, max_length=200)
    success: bool | None = None
    latency_ms: float = Field(ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    verification_passed: bool | None = None
    recorded_at: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_timeline(self):
        fields = ("workload_created_at", "decided_at", "started_at", "recorded_at")
        timestamps = []
        for field in fields:
            try:
                timestamp = datetime.fromisoformat(getattr(self, field))
            except ValueError as error:
                raise ValueError(f"{field} must be an ISO 8601 timestamp with a timezone") from error
            if timestamp.utcoffset() is None:
                raise ValueError(f"{field} must include a timezone")
            timestamps.append(timestamp)
        if any(earlier > later for earlier, later in zip(timestamps, timestamps[1:])):
            raise ValueError("Trace timestamps must follow workload creation, decision, execution, outcome order")
        return self


telemetry_store = configured_store()
semantic_reranking_enabled = os.getenv("POLICY_SEMANTIC_RERANKING_ENABLED", "false").lower() == "true"


def build_policy_assistant() -> ApprovedPolicyAssistant:
    """Avoid loading the embedding runtime unless semantic reranking is enabled."""
    if not semantic_reranking_enabled:
        return ApprovedPolicyAssistant()
    from src.retrieval.ranker import SemanticReranker
    return ApprovedPolicyAssistant(semantic_reranker=SemanticReranker())


policy_assistant = build_policy_assistant()
policy_summary_provider = PolicySummaryProvider()
policy_change_store = PolicyChangeStore(
    os.getenv("POLICY_CHANGE_PATH", "data/policy_changes/decisions.jsonl")
)
routing_release_store = RoutingReleaseStore(
    os.getenv("ROUTING_RELEASE_PATH", "data/routing_release_reports/decisions.jsonl")
)
workload_ledger = RelationalWorkloadLedger(
    os.getenv("WORKLOAD_LEDGER_PATH", "data/workload_ledger.sqlite3")
)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def select_recommendation(
    request: RouteRequest,
    store: TelemetryStore | None = None,
) -> dict:
    """Apply hard risk guardrails, then use evidence when it is sufficient."""
    sensitivity = request.sensitivity.lower()
    risk_level = request.risk_level.lower()

    if sensitivity == "high" or risk_level == "high":
        return {
            "recommended_strategy": "direct_frontier",
            "routing_source": "risk_guardrail",
            "sample_count": 0,
            "match_level": None,
            "observed_success_probability": None,
            "conservative_success_probability": None,
            "expected_latency_ms": None,
            "estimated_cost_usd": None,
            "note": "High-risk or high-sensitivity workloads use the explicit frontier guardrail.",
        }

    selector = StrategySelector(
        estimator=TelemetryEstimator(store or telemetry_store),
        min_success_probability=request.min_success_probability,
        max_latency_ms=request.max_latency_ms,
    )
    decision = selector.select(
        task_type=request.task_type.lower(),
        complexity=request.complexity.lower(),
        sensitivity=sensitivity,
    )
    return {
        "recommended_strategy": decision.strategy,
        "routing_source": decision.source,
        "sample_count": decision.sample_count,
        "match_level": decision.match_level,
        "observed_success_probability": decision.success_probability,
        "conservative_success_probability": decision.conservative_success_probability,
        "expected_latency_ms": decision.expected_latency_ms,
        "estimated_cost_usd": decision.estimated_cost_usd,
        "policy": {
            "min_success_probability": request.min_success_probability,
            "max_latency_ms": request.max_latency_ms,
        },
        "candidates": decision.candidates,
        "note": (
            "Recommendation is based on observed telemetry with confidence-aware constraints."
            if decision.source == "observed_telemetry"
            else "Recommendation uses the cold-start fallback policy until sufficient telemetry exists."
        ),
    }


def choose_strategy(request: RouteRequest) -> str:
    """Compatibility helper for callers that only need the strategy name."""
    return select_recommendation(request)["recommended_strategy"]


def summarize_events(events: list[dict]) -> dict:
    """Return decision-ready, content-free operational intelligence."""
    completed = [event for event in events if event.get("success") is not None]
    latencies = [event["latency_ms"] for event in events if event.get("latency_ms") is not None]
    costs = [event["estimated_cost_usd"] for event in events if event.get("estimated_cost_usd") is not None]
    disagreements = [
        event
        for event in events
        if event.get("recommended_strategy")
        and event.get("recommended_strategy") != event.get("strategy")
    ]

    strategies = Counter(event["strategy"] for event in events)
    by_strategy = []
    for strategy, count in sorted(strategies.items()):
        strategy_events = [event for event in events if event["strategy"] == strategy]
        strategy_completed = [event for event in strategy_events if event.get("success") is not None]
        by_strategy.append({
            "strategy": strategy,
            "events": count,
            "success_rate": (
                sum(event["success"] for event in strategy_completed) / len(strategy_completed)
                if strategy_completed else None
            ),
            "average_latency_ms": (
                mean(event["latency_ms"] for event in strategy_events)
                if strategy_events else None
            ),
            "estimated_cost_usd": round(
                sum(event.get("estimated_cost_usd") or 0 for event in strategy_events), 6
            ),
        })

    return {
        "events_recorded": len(events),
        "completed_outcomes": len(completed),
        "outcomes_pending": len(events) - len(completed),
        "observed_success_rate": (
            sum(event["success"] for event in completed) / len(completed)
            if completed else None
        ),
        "average_latency_ms": round(mean(latencies), 2) if latencies else None,
        "estimated_cost_usd": round(sum(costs), 6),
        "shadow_recommendation_disagreements": len(disagreements),
        "by_strategy": by_strategy,
        "privacy": "Operational metadata only; this service does not store prompts or model outputs.",
    }

@app.get("/")
def root():
    """Serve the public operator console; machine clients can use the documented API routes."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/console", include_in_schema=False)
def console():
    """Serve the operator interface separately from the machine API root."""
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/workload-ledger/schema")
def workload_ledger_schema():
    """Return the relational backend topology for workload traceability."""
    return {
        **schema_relationships(),
        "privacy": "The schema links operational metadata only; prompts and model outputs are intentionally excluded.",
    }


@app.post("/workload-ledger/traces", status_code=201)
def record_workload_trace(request: LedgerTraceRequest):
    """Persist a fully linked, content-free execution trace atomically."""
    trace = request.model_dump(exclude={"idempotency_key"})
    try:
        created = workload_ledger.record_trace(trace, request.idempotency_key)
    except IdempotencyConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {
        "recorded": created,
        "workload_id": request.workload_id,
        "decision_id": request.decision_id,
        "execution_id": request.execution_id,
        "outcome_id": request.outcome_id,
        "privacy": "Trace rows contain operational metadata and metrics only; prompts and model outputs are excluded.",
    }


@app.get("/workload-ledger/traces")
def workload_traces(
    execution_path: str | None = None,
    success: bool | None = None,
):
    """Return joined, content-free workload execution traces."""
    return {
        "traces": workload_ledger.trace_rows(
            execution_path=execution_path,
            success=success,
        ),
        "filters": {
            "execution_path": execution_path,
            "success": success,
        },
    }


@app.get("/workload-ledger/execution-summary")
def workload_execution_summary():
    """Return a table-like aggregate of relational execution outcomes by path."""
    return {
        "rows": workload_ledger.execution_path_summary(),
        "scope": "Descriptive aggregate from recorded relational traces; this is not a causal comparison.",
        "privacy": "Rows include operational outcome metrics only, not prompts or model outputs.",
    }


@app.post("/route")
def route_workload(request: RouteRequest):
    with operation(app, "routing.route") as span:
        recommendation = select_recommendation(request)
        span.set_attribute("routing.source", recommendation["routing_source"])
        span.set_attribute("routing.strategy", recommendation["recommended_strategy"])

    return {
        "task_type": request.task_type,
        "complexity": request.complexity,
        "sensitivity": request.sensitivity,
        "risk_level": request.risk_level,
        **recommendation,
    }


@app.post("/shadow-route")
def shadow_route(request: ShadowRouteRequest):
    """Recommend a strategy without changing the caller's active execution."""
    with operation(app, "routing.shadow") as span:
        recommendation = select_recommendation(request)
        recommended_strategy = recommendation["recommended_strategy"]
        disagrees = recommended_strategy != request.active_strategy
        span.set_attribute("routing.source", recommendation["routing_source"])
        span.set_attribute("routing.strategy", recommended_strategy)
        span.set_attribute("routing.disagrees", disagrees)
    return {
        "decision_id": str(uuid4()),
        "active_strategy": request.active_strategy,
        "recommended_strategy": recommended_strategy,
        "disagrees_with_active_strategy": disagrees,
        "mode": "shadow",
        "recommendation": recommendation,
        "next_step": "Execute your active strategy, then POST its content-free outcome to /telemetry/outcomes.",
        "note": "A shadow recommendation does not alter user traffic or prove a performance improvement.",
    }


@app.get("/policy-assistant/evaluation")
def policy_assistant_evaluation():
    """Run the fixed, fictional policy benchmark for the operator console."""
    return evaluate_policy_assistant(policy_assistant)


@app.get("/policy-assistant/catalog")
def policy_assistant_catalog():
    """Return safe metadata for the reviewed policy release currently in use."""
    return {
        **catalog_metadata(),
        "reranking": "semantic" if semantic_reranking_enabled else "lexical",
        "privacy": "Catalog metadata excludes policy text. Production sources must be access-controlled.",
    }


@app.get("/policy-assistant/provider-status")
def policy_assistant_provider_status():
    """Expose safe configuration readiness without disclosing any secret."""
    return {
        **policy_summary_provider.status(),
        "privacy": (
            "A provider receives a submitted question and selected approved-policy excerpts "
            "only after summaries are explicitly enabled. This service stores neither."
        ),
    }


@app.post("/policy-assistant/change-gate")
def policy_assistant_change_gate(request: PolicyChangeRequest):
    """Compare a proposed policy revision and retain a content-light decision record."""
    candidate_policies = tuple(PolicyDocument(**item.model_dump()) for item in request.candidate_policies)
    evaluation = evaluate_policy_change(candidate_policies, baseline_policies=APPROVED_POLICIES)
    audit_record = policy_change_store.record(evaluation, note=request.note)
    return {
        **evaluation,
        "audit": {
            "change_id": audit_record["change_id"],
            "created_at": audit_record["created_at"],
            "note": audit_record["note"],
        },
    }


@app.get("/policy-assistant/change-history")
def policy_assistant_change_history(limit: int = 20):
    """Return recent policy release-gate outcomes without policy body text."""
    safe_limit = min(max(limit, 1), 100)
    return {
        "records": policy_change_store.recent(limit=safe_limit),
        "privacy": "Records contain metrics and policy metadata, not policy document text or user questions.",
        "scope": "Demonstration audit trail. Production requires authenticated authors and protected, durable storage.",
    }


@app.post("/routing-release-report")
def routing_release_report(request: RoutingReleaseRequest):
    """Evaluate a proposed router policy on a caller-supplied potential-outcome table."""
    import pandas as pd

    report = evaluate_routing_policy_change(
        pd.DataFrame([outcome.model_dump() for outcome in request.outcomes]),
        baseline_policy=request.baseline_policy,
        candidate_policy=request.candidate_policy,
        default_tolerance=request.default_tolerance,
        metric_tolerances=request.metric_tolerances,
    )
    report_data = report.to_dict()
    audit_record = routing_release_store.record(report_data, note=request.note)
    return {
        **report_data,
        "audit": {
            "release_id": audit_record["release_id"],
            "created_at": audit_record["created_at"],
            "note": audit_record["note"],
        },
    }


@app.get("/routing-release-history")
def routing_release_history(limit: int = 20):
    """Return content-light routing release decisions in newest-first order."""
    safe_limit = min(max(limit, 1), 100)
    return {
        "records": routing_release_store.recent(limit=safe_limit),
        "privacy": "Records contain aggregate metrics and release metadata, not workload rows, prompts, or model outputs.",
        "scope": "Demonstration audit trail. Production requires authenticated authors and protected, durable storage.",
    }


@app.post("/delegation-decision")
def delegation_decision(request: DelegationRequest):
    """Enforce which bounded operations may use an efficient worker route."""
    decision = evaluate_delegation_policy(**request.model_dump())
    return {
        **decision.to_dict(),
        "scope": "Deterministic pre-execution guardrail; it does not execute a model or claim provider performance.",
        "privacy": "The request contains workload metadata only, not prompts, files, or model outputs.",
    }


@app.post("/policy-assistant")
def answer_policy_question(request: PolicyAssistantRequest):
    """Retrieve approved evidence and pair it with a reviewable route decision."""
    policy_result = policy_assistant.answer(
        question=request.question,
        department=request.department,
    )
    model_summary = (
        policy_summary_provider.summarize(request.question, policy_result["evidence"])
        if policy_result["grounded"]
        else {
            "status": "not_requested",
            "reason": "No provider summary is requested when approved-policy retrieval abstains.",
        }
    )
    routing = select_recommendation(RouteRequest(
        task_type="retrieval",
        complexity=request.complexity,
        sensitivity=request.sensitivity,
        risk_level=request.risk_level,
    ))
    execution = decide_policy_response(policy_result, model_summary, routing)
    return {
        "question": request.question,
        "routing": routing,
        "policy_result": policy_result,
        "model_summary": model_summary,
        "execution": execution,
        "privacy": (
            "This service stores no question history. When provider summaries are disabled, only "
            "deterministic approved-policy evidence is returned. When enabled, the submitted question "
            "and selected approved-policy excerpts are sent to the configured provider for a non-stored summary."
        ),
    }


ROUTING_TERMS = frozenset({
    "route", "routing", "model", "cost", "cheap", "cheaper", "latency", "slow",
    "fast", "risk", "sensitive", "privacy", "strategy", "workload", "provider",
    "frontier", "success", "reliable", "reliability",
})


@app.post("/decision-assistant")
def answer_decision_question(request: DecisionAssistantRequest):
    """Answer policy questions or explain a workload recommendation without pretending to be a general chatbot."""
    policy_result = policy_assistant.answer(question=request.question, department=request.department)
    if policy_result["grounded"]:
        policy_response = answer_policy_question(request)
        return {"kind": "policy", **policy_response}

    question_terms = set(request.question.lower().replace("?", " ").replace(",", " ").split())
    if question_terms & ROUTING_TERMS:
        routing = select_recommendation(RouteRequest(
            task_type=request.task_type,
            complexity=request.complexity,
            sensitivity=request.sensitivity,
            risk_level=request.risk_level,
            min_success_probability=request.min_success_probability,
            max_latency_ms=request.max_latency_ms,
        ))
        strategy = routing["recommended_strategy"].replace("_", " ")
        return {
            "kind": "routing",
            "question": request.question,
            "answer": f"For the current {request.task_type.replace('_', ' ')} workload, the recommended path is {strategy}.",
            "reason": routing["note"],
            "routing": routing,
            "execution": {
                "status": "review_recommendation",
                "next_action": "Review the candidate assessment, then evaluate the workload before changing live traffic.",
                "reason": "This is a deterministic recommendation based on the selected operating limits and available telemetry.",
                "route": routing,
            },
            "privacy": "This service stores no question history or model output.",
        }

    return {
        "kind": "needs_context",
        "question": request.question,
        "answer": "I can accept any question, but this demo only gives grounded answers about approved policy or the current AI workload decision.",
        "reason": "No approved policy evidence matched, and the question did not ask about routing, cost, latency, risk, or model strategy.",
        "execution": {
            "status": "needs_context",
            "next_action": "Ask about an approved policy, or ask how the current workload should be routed.",
            "reason": "The assistant will not invent an answer outside its approved evidence and decision scope.",
            "route": None,
        },
        "privacy": "This service stores no question history or model output.",
    }


@app.post("/telemetry/outcomes", status_code=201)
def record_outcome(request: OutcomeRequest):
    """Record the observed result of an execution for later policy evaluation."""
    with operation(app, "routing.record_outcome") as span:
        event = TelemetryEvent(**request.model_dump())
        try:
            original = telemetry_store.log(event)
        except OutcomeConflict:
            raise HTTPException(409, "Execution identity already has a different outcome.") from None
        if original is not None:
            event.timestamp = original
            span.set_attribute("outcome.replayed", True)
        span.set_attribute("outcome.shadow_mode", event.shadow_mode)
        span.set_attribute("outcome.latency_ms", event.latency_ms)
        if event.success is not None:
            span.set_attribute("outcome.success", event.success)
        if event.estimated_cost_usd is not None:
            span.set_attribute("outcome.estimated_cost_usd", event.estimated_cost_usd)
    return {
        "recorded": True,
        "replayed": original is not None,
        "workload_id": event.workload_id,
        "decision_id": event.decision_id,
        "timestamp": event.timestamp,
        "privacy": "No prompt or generated output was accepted or stored.",
    }


@app.get("/insights")
def insights():
    """Summarize observed decisions and outcomes for an enterprise reviewer."""
    return summarize_events(telemetry_store.load())


@app.get("/delegation-insights")
def delegation_insights(
    minimum_completed_events: int = 20,
    maximum_share_gap: float = 0.20,
    minimum_worker_success_rate: float = 0.80,
):
    """Describe observed outcomes after policy-enforced delegation decisions."""
    events = telemetry_store.load()
    report = summarize_delegation_events(events)
    evidence = evaluate_delegation_evidence(
        report,
        minimum_completed_events=minimum_completed_events,
    )
    cohort_balance = evaluate_delegation_cohort_balance(
        events,
        maximum_share_gap=maximum_share_gap,
    )
    return {
        **report,
        "evidence": evidence,
        "cohort_balance": cohort_balance,
        "rollout_recommendation": recommend_delegation_rollout(
            report,
            evidence,
            cohort_balance,
            minimum_worker_success_rate=minimum_worker_success_rate,
        ),
    }
