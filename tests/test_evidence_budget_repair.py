import json
from types import SimpleNamespace

import pytest

from research_pilot.context_manager import pack
from research_pilot.controlled import collect_facts, priority_sources
from research_pilot.grounding import GroundingAudit, check_report
from research_pilot.local_llm import ContextBudgetExceeded
from research_pilot.multi_schema import EnterpriseReport

QUOTE = "The router emits one Send message for each subject in the input list."


def fixture(count):
    source = {
        "source_id": "S1",
        "locator": "https://docs.example/graph#L22-L24",
        "title": "Graph",
        "excerpt": QUOTE,
        "provenance": {"version": "1.0"},
    }
    report = EnterpriseReport.model_validate(
        {
            "title": "Fan-out",
            "answer_status": "answered",
            "claims": [
                {
                    "section": "comparison",
                    "source_id": "S1",
                    "text": f"Each subject routes to worker {i}.",
                    "quote": QUOTE,
                }
                for i in range(count)
            ],
            "limitations": ["Scope: example."],
        }
    )
    return report, [source]


def response(payload, *, conflict=0):
    return GroundingAudit.model_validate(
        {
            "verdicts": [
                {
                    "ordinal": i["ordinal"],
                    "verdict": "conflict" if i["ordinal"] == conflict else "supported",
                    "reason": "A recorded evidence decision.",
                    "dimensions": ["routing"],
                }
                for i in payload["items"]
            ],
            "gaps": [],
        }
    )


def test_oversized_batch_splits_before_dispatch_and_checks_cross_batch_conflicts():
    report, sources = fixture(6)
    requests = []

    def fit(payload, phase):
        if phase == "claims" and len(payload["items"]) > 2:
            raise ContextBudgetExceeded("Input too large")
        return {"blocked": False}

    def check(payload):
        requests.append(payload)
        assert len(payload["evidence"]) == 1
        assert payload["evidence"]["S1"]["locator"] == sources[0]["locator"]
        assert all(r["quote"] == QUOTE for r in payload["items"])
        return response(payload)

    final, audit = check_report(
        report,
        sources,
        "How?",
        "routing",
        ["routing"],
        check,
        preflight=fit,
        reconcile=lambda payload: response(payload, conflict=5),
    )
    assert [[i["ordinal"] for i in p["items"]] for p in requests] == [[1, 2], [3, 4], [5, 6]]
    assert not audit["batches"][0]["attempted"] and audit["batches"][0]["status"] == "split"
    assert audit["claims"][4]["verdict"] == "conflict"
    assert final.answer_status == "insufficient_evidence"
    assert len(audit["claims"]) == 6 and len(final.claims) == 5


def test_failed_batch_keeps_pending_claims_and_prevents_full_report():
    report, sources = fixture(5)
    final, audit = check_report(
        report,
        sources,
        "How?",
        "routing",
        ["routing"],
        lambda payload: (
            response(payload) if len(payload["items"]) > 1 else GroundingAudit(verdicts=[], gaps=[])
        ),
        preflight=lambda *_: {},
        reconcile=response,
    )
    assert audit["status"] == "partial"
    assert audit["claims"][-1]["reason"] == "INCOMPLETE_GROUNDING_AUDIT"
    assert audit["claims"][-1]["quote"] == QUOTE
    assert final.answer_status == "insufficient_evidence"


def test_failed_cross_batch_review_keeps_the_claims_in_audit_only():
    report, sources = fixture(5)

    def blocked(payload, phase):
        if phase == "reconcile":
            raise ContextBudgetExceeded("Input too large")
        return {}

    final, audit = check_report(
        report,
        sources,
        "How?",
        "routing",
        ["routing"],
        response,
        preflight=blocked,
        reconcile=response,
    )
    assert not final.claims and final.answer_status == "insufficient_evidence"
    assert {claim["verdict"] for claim in audit["claims"]} == {"pending"}
    assert audit["batches"][-1]["phase"] == "reconcile"


def test_model_budget_records_block_and_retains_complete_high_priority_facts(monkeypatch):
    monkeypatch.setenv("RESEARCH_CONTEXT", "0")
    model = SimpleNamespace(
        settings=SimpleNamespace(
            model_context_tokens=900,
            model_output_tokens=100,
            workbench_mode=True,
            model_backend="deepseek",
        ),
        input_size=lambda system, text: len((system + text).encode()),
    )
    facts = [
        {
            "id": "priority",
            "statement": "Exact claim from a code example.",
            "dimension": "routing",
            "entity": "Graph",
            "source_id": "S7",
            "priority": True,
        },
        {
            "id": "required",
            "statement": QUOTE,
            "dimension": "requirements",
            "entity": "Graph",
            "source_id": "S2",
        },
        {"id": "redundant", "statement": QUOTE * 10, "dimension": "routing", "entity": "Graph"},
    ]
    prompt, metrics = pack(
        model, "Rules", {"question": "full requirements", "facts": facts}, policy="fact_draft"
    )
    assert json.loads(prompt)["facts"] == facts[:2]
    assert metrics["removed"]["facts"] == 1 and metrics["components"]["facts"] > 0
    with pytest.raises(ContextBudgetExceeded) as exc:
        pack(model, "Rules", {"question": "x" * 1500, "facts": facts}, policy="fact_draft")
    assert exc.value.usage["context"]["blocked"]
    assert exc.value.usage["context"]["after"] > exc.value.usage["context"]["limit"]


def test_global_merge_retains_precise_code_even_without_extracted_fact():
    _, originals = fixture(1)
    regular = originals[0]
    precise = {
        **regular,
        "source_id": "S2",
        "locator": "https://docs.example/graph#L50-L53",
        "excerpt": "subjects.map(subject => new Send('generateJoke', { subject }))",
    }
    more = {**regular, "source_id": "S3", "locator": "https://docs.example/graph#L70-L73"}
    facts = [
        {
            "id": "first",
            "locator": regular["locator"],
            "quote": QUOTE,
            "chunk_id": None,
            "dimension": "routing",
            "entity": "Graph",
            "statement": "Route each subject.",
        },
        {
            "id": "second",
            "locator": more["locator"],
            "quote": QUOTE,
            "chunk_id": None,
            "dimension": "routing",
            "entity": "Graph",
            "statement": "Route in a subgraph.",
        },
    ]
    priority = priority_sources("Send subjects to generateJoke", [regular, precise, more])
    kept, retained_facts = collect_facts(
        [{"id": "w"}],
        {"w": {"facts": facts, "sources": [regular, more, precise]}},
        ["routing"],
        2,
        priority=priority,
    )
    assert [(s["source_id"], s["locator"]) for s in kept] == [
        ("S1", regular["locator"]),
        ("S2", precise["locator"]),
    ]
    assert [f["id"] for f in retained_facts] == ["first"]
