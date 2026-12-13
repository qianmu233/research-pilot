"""Repair must never manufacture a passing evidence check."""
import pytest

from research_pilot.controlled import plan_work
from research_pilot.grounding import GroundingAudit, check_report
from research_pilot.multi_schema import EnterpriseReport
from research_pilot.report_revision import Edit, RepairDraft, apply_edits, revise

TEXT = "Each partition receives one immutable input record."
SOURCES = [{"source_id": "S1", "locator": "guide:10", "title": "Guide", "excerpt": TEXT}]
CLAIM = dict(section="comparison", quote=TEXT, source_id="S1", text=TEXT)
REPORT = EnterpriseReport(title="Partitioning", answer_status="answered", limitations=["Guide only"],
                          claims=[CLAIM, dict(CLAIM, text="Every input is silently duplicated.")])
REQ = {"dimensions": ["distribution"], "entities": []}


def judge(payload, fail=()):
    return GroundingAudit(verdicts=[
        dict(ordinal=r["ordinal"], reason="compared with excerpt",
             verdict="related" if r["ordinal"] in fail else "supported", dimensions=["distribution"])
        for r in payload["items"]
    ], gaps=[])


def audit(report=REPORT, sources=SOURCES, prior=(), conflict=False):
    return check_report(report, sources, "Partition?", "test", REQ["dimensions"],
                        lambda x: judge(x, [] if prior else [2]), prior=prior,
                        preflight=lambda *_: {}, reconcile=lambda x: judge(x, [1] if conflict else []))


def test_revision_preserves_literal_symbols():
    _, groups, _ = plan_work("如何使用 dispatchItem 和 run_step", "scope", [], ["project"], 3)
    assert "dispatchItem" in groups[0][0]["query"] and "run_step" in groups[0][0]["query"]


@pytest.mark.parametrize("conflict", [False, True])
def test_local_repair_rechecks_coverage_and_all_supported_claims(conflict):
    original, ledger = audit()
    def draft(*_, **kw):
        assert kw["keep_calls"] == 2
        return RepairDraft(edits=[Edit(ordinal=2, quote_ref="P1", statement="Input records are immutable.")])
    state = {"sources": SOURCES, "question": "Partition?", "scope": "test",
             "research": {"requirements": REQ, "review": {"gaps": []}}}
    final, checked, _, facts, trace = revise(
        state, REPORT, original, ledger, draft, None,
        lambda report, sources, _: audit(report, sources, ledger["claims"], conflict), allow_lookup=False)
    batches = trace["after"]["batches"]
    assert batches[0]["ordinals"] == [2]
    assert sorted(batches[1]["ordinals"]) == [1, 2]
    assert trace["accepted"] == (not conflict)
    assert bool(facts) == (not conflict)
    assert (final.answer_status == "answered") == (not conflict)
    if conflict:
        assert checked == ledger and final == original


def test_source_change_invalidates_prior_verification():
    _, ledger = audit()
    _, second = audit(sources=[dict(SOURCES[0], locator="guide:11")], prior=ledger["claims"])
    assert second["batches"][0]["ordinals"] == [1, 2]


@pytest.mark.parametrize("ordinal,ref,uncertain", [(1, "P1", ""), (2, "P0", ""), (2, "P1", "unknown")])
def test_repair_rejects_out_of_scope_or_uncertain(ordinal, ref, uncertain):
    edit = Edit(ordinal=ordinal, quote_ref=ref, statement="Input records are immutable.", uncertainty=uncertain)
    assert apply_edits(REPORT, audit()[1], [{"ordinal": 2, "dimension": "distribution"}],
                       [edit], {"P1": (SOURCES[0], TEXT)}, REQ) == (None, [], [])


def test_repeated_lookup_not_submitted():
    original, ledger = audit()
    state = {"sources": SOURCES, "question": "Partition?", "scope": "test",
             "research": {"requirements": REQ}, "results": {"a": {"rounds": [{"queries": ["record input"]}]}}}
    result = revise(state, REPORT, original, ledger,
                    lambda *a, **kw: RepairDraft(edits=[], followup_query="Record INPUT!"),
                    None, None, allow_lookup=True)
    assert result[0] == original and not result[-1]["queries"]


def test_symbol_supplement_keeps_claims_and_rejects_unverified_lookup():
    original, ledger = audit()
    state = {"sources": SOURCES, "question": "Map itemList to handleItem", "scope": "test",
             "research": {"requirements": REQ}, "results": {}, "limits": {"max_sources": 2}}
    found = dict(SOURCES[0], locator="other:12", excerpt="Map itemList to handleItem when ready.")
    calls = []

    def search(queries):
        calls.extend(queries)
        return [found], []

    result = revise(state, REPORT, original, ledger,
                    lambda *a, **kw: RepairDraft(edits=[], followup_query="another probe"),
                    search, None, allow_lookup=True)
    assert calls == ["Map itemList handleItem"]
    assert result[-1]["lookup_sources"][0]["source_id"] == "S2"
    assert result[2] == SOURCES and result[0] == original
    assert not result[-1]["accepted"]


def test_prior_limitations_remain_auditable_after_repair():
    from research_pilot.multi_workflow import render_enterprise

    partial, _ = audit()
    text = render_enterprise(partial, SOURCES, ["open question"], "Partition?", "test",
                             draft_limits=REPORT.limitations)
    assert "insufficient_evidence" in text
    assert text.index("open question") < text.index("初稿限制") < text.index("Guide only")
