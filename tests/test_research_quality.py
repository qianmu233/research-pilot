from concurrent.futures import ThreadPoolExecutor

import pytest

from research_pilot.grounding import GroundingAudit, check_report
from research_pilot.local_llm import ProviderFailure, contextual_quotes, retry_provider
from research_pilot.multi_schema import SupervisorPlan
from research_pilot.multi_workflow import cover_plan
from research_pilot.schema import CreateTask, StructuredReport
from research_pilot.store import LocalStore, ModelCallBudgetExceeded


def test_contextual_quotes_preserve_heading_and_following_evidence():
    excerpt = "Cosine distance\nCREATE INDEX ON items USING ivfflat (embedding vector_cosine_ops);"
    assert contextual_quotes(excerpt) == [excerpt]
    long_text = "Different version requires an explicit rollout note. " * 20
    parts = contextual_quotes(long_text)
    assert all(0 < len(part) <= 400 and part in long_text for part in parts)
    assert " ".join(parts) == long_text.strip()


def test_numerical_and_semantic_conflicts_hold_publication_and_stay_auditable():
    excerpt = "Cosine distance is supported by vector_cosine_ops. This example omits performance measurements."
    quote = "Cosine distance is supported by vector_cosine_ops."
    report = StructuredReport(title="Vector index", answer_status="answered", claims=[
        {"text": "Cosine distance is supported by this operator class.", "source_id": "S1", "quote": quote},
        {"text": "Cosine distance is unavailable.", "source_id": "S1", "quote": quote},
        {"text": "The mean latency is 12 ms.", "source_id": "S1", "quote": quote},
    ], limitations=["Requires benchmarking."])
    sources = [{"source_id": "S1", "excerpt": excerpt, "title": "Index reference"}]

    def check(payload):
        assert {row["ordinal"] for row in payload["items"]} == {1, 2}
        return GroundingAudit.model_validate({"verdicts": [
            {"ordinal": 1, "verdict": "supported", "reason": "Direct", "dimensions": ["Distance"]},
            {"ordinal": 2, "verdict": "conflict", "reason": "Opposite", "dimensions": []},
        ], "gaps": []})

    grounded, audit = check_report(report, sources, "Which distance operators?", "Distance", ["Distance"], check)
    assert [row["verdict"] for row in audit["claims"]] == ["supported", "conflict", "unsupported"]
    assert audit["human_review"] == "pending"
    assert len(grounded.claims) == 1 and grounded.answer_status == "insufficient_evidence"


def test_incomplete_audit_preserves_proposal_and_labels_it_pending():
    quote = "Use the documented provider to persist checkpoint state."
    report = StructuredReport(title="Checkpoint", answer_status="answered", claims=[
        {"text": "The provider persists checkpoint state.", "source_id": "S1", "quote": quote},
    ], limitations=["Check the selected version."])
    output, audit = check_report(report, [{"source_id": "S1", "title": "Docs", "excerpt": quote}],
                                 "How is checkpoint state persisted?", "", [],
                                 lambda _: GroundingAudit(verdicts=[], gaps=[]))
    assert not output.claims
    assert audit["claims"][0]["verdict"] == "pending"


def test_atomic_reservations_hold_unknown_usage_and_preserve_final_stage(tmp_path):
    store = LocalStore(tmp_path / "tasks.sqlite3")
    try:
        task_id = store.create_task(CreateTask(question="What is the model task budget?"))
        kwargs = {"reserved_token_units": 40, "token_ceiling": 120,
                  "reserved_microusd": 30, "microusd_ceiling": 90, "keep_calls": 1}

        def attempt(_):
            try:
                return store.reserve_model_call(task_id, "worker", 12, 60, **kwargs)[0]
            except ModelCallBudgetExceeded:
                return None

        with ThreadPoolExecutor(6) as pool:
            accepted = sorted(n for n in pool.map(attempt, range(6)) if n)
        assert accepted == [1, 2]
        store.finish_model_call(task_id, 1, "failed", .2, {})
        store.finish_model_call(task_id, 2, "completed", .2,
                                {"input_tokens": 10, "output_tokens": 0, "total_tokens": 10})
        assert attempt(None) is None  # One unknown reservation survives and one stage stays reserved.
        kwargs["keep_calls"] = 0
        assert attempt(None) == 3
    finally:
        store.close()


def test_provider_retry_is_once_and_does_not_repeat_authentication_errors():
    attempts = []

    def operation():
        attempts.append(True)
        raise ProviderFailure("MODEL_RATE_LIMITED")

    with pytest.raises(ProviderFailure, match="MODEL_RATE_LIMITED"):
        retry_provider(operation, True)
    assert len(attempts) == 2
    attempts.clear()

    def denied():
        attempts.append(True)
        raise ProviderFailure("MODEL_AUTHENTICATION_FAILED")

    with pytest.raises(ProviderFailure, match="MODEL_AUTHENTICATION_FAILED"):
        retry_provider(denied, True)
    assert len(attempts) == 1


def test_supervisor_covers_omitted_explicit_project_and_deduplicates_queries():
    raw = {"objective": "FastAPI", "scope": "Recovery", "dimensions": ["Lifecycle"], "constraints": [],
           "queries": ["FastAPI lifespan", "FastAPI lifespan"]}
    plan = SupervisorPlan.model_validate({"subtasks": [raw, raw]})

    def mentions(text):
        return {key: [] for key in ("fastapi", "langgraph") if key in text.casefold()}

    result = cover_plan(plan, ["fastapi", "langgraph"], ["Lifecycle", "Persistence"], "Compare behavior", 4,
                        mentions)
    assert [item.objective for item in result.subtasks] == ["fastapi", "langgraph"]
    assert result.subtasks[0].queries == ["FastAPI lifespan"]
    assert "langgraph" in result.subtasks[1].queries[0]
    assert all(item.dimensions == ["Lifecycle", "Persistence"] for item in result.subtasks)
