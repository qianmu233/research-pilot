from datetime import date

import pytest

from research_pilot.config import Settings
from research_pilot.controlled import (
    ControlledPlan,
    FactDraft,
    FactExtraction,
    extract_facts,
    extraction_payload,
    plan_work,
    retain_worker_candidates,
)
from research_pilot.corpus import SourceDocument
from research_pilot.grounding import GroundingAudit
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions


def passage(key, excerpt=None):
    return {"source_id": key, "chunk_id": key, "document_id": "doc-" + key,
            "locator": "local:" + key, "title": "Reference", "excerpt": excerpt or (
                f"{key} can process an acknowledged job after its response is sent.")}


def test_controlled_planning_retains_explicit_rows_and_entities_under_worker_limit():
    plan = ControlledPlan.model_validate({"template": "selection", "cells": [
        {"dimension": "Delivery", "entity": "Alpha", "query": "delivery", "alternate": "acknowledgement"},
        {"dimension": "Delivery", "entity": "Alpha", "query": "delivery", "alternate": ""},
    ]})
    result, groups, required = plan_work("Compare Alpha and Beta", "", ["Delivery", "Recovery"],
                                         ["alpha", "beta"], 2, plan)
    cells = [cell for group in groups for cell in group]
    assert len(result.subtasks) == 2
    assert {cell["dimension"] for cell in cells} == {"Delivery", "Recovery"}
    assert {cell["entity"] for cell in cells} >= {"alpha", "beta"}
    assert len({cell["query"] for cell in cells}) == len(cells)
    assert required == {"template": "selection", "dimensions": ["Delivery", "Recovery"],
                        "entities": ["alpha", "beta"]}


def test_retention_interleaves_query_pools_and_keeps_previous_fact_evidence():
    previous = [passage("S1"), passage("S2")]
    pools = [[passage("S3"), passage("S4")], [passage("S5")]]
    fact = {"locator": previous[1]["locator"], "quote": previous[1]["excerpt"]}
    retained = retain_worker_candidates(previous, pools, [fact], 3)
    assert [p["chunk_id"] for p in retained] == ["S2", "S3", "S5"]


def test_extraction_contract_uses_exact_passages_per_query_group_and_records_invalid_candidates():
    cells = [{"id": "R1", "entity": "Widget", "dimension": "Delivery"},
             {"id": "R2", "entity": "Widget", "dimension": "Recovery"}]
    sources = [passage("S1"), passage("S2")]
    candidates = {"R1": ["S1"], "R2": ["S2"]}
    spec = {"objective": "Delivery", "scope": "Recovery"}
    payload, refs = extraction_payload(spec, sources, cells, candidates)
    assert [row["quote_ref"] for row in payload["sources"]] == ["P1", "P2"]
    assert payload["sources"][0]["cell_ids"] == ["R1"]
    items = [{"cell_id": cell, "quote_ref": ref, "statement": "Widget runs a job after responding.",
              "qualification": "After response"} for cell, ref in [("R1", "P1"), ("R2", "P1"), ("R2", "P99")]]
    facts, rejected = extract_facts(FactExtraction.model_validate({"facts": items}), refs, cells, sources, candidates)
    assert len(facts) == 1 and facts[0]["quote"] == sources[0]["excerpt"]
    assert facts[0]["document_id"] == "doc-S1" and facts[0]["support_status"] == "source_checked_model_extracted"
    assert rejected == ["PASSAGE_OUTSIDE_ASSIGNED_QUERY", "UNKNOWN_PASSAGE"]


class ControlledModel:
    def __init__(self, *, leave_gap=False):
        self.leave_gap = leave_gap
        self.calls = []

    def generate_multi(self, schema, instruction, payload, timeout):
        self.calls.append(schema)
        if schema is ControlledPlan:
            return {"template": "mechanism", "cells": [
                {"dimension": "Delivery", "entity": "", "query": "background job response", "alternate": ""},
            ]}, {}
        if schema is FactExtraction:
            assignment = payload["assignments"][0]
            source = payload["sources"][0]
            return {"facts": [{"cell_id": assignment["cell_id"], "quote_ref": source["quote_ref"],
                              "statement": "The background job runs after sending the response.",
                              "qualification": "Background jobs"}]}, {}
        if schema is FactDraft:
            return {"title": "Delivery", "answer_status": "answered", "picks": [], "limitations": []}, {}
        assert schema is GroundingAudit
        return {"verdicts": [{"ordinal": item["ordinal"], "verdict": "supported", "reason": "Direct evidence",
                              "dimensions": [] if self.leave_gap else ["Delivery"]}
                             for item in payload["items"]], "gaps": []}, {}


@pytest.mark.parametrize("leave_gap", [False, True])
def test_writer_cannot_drop_needed_supported_fact_and_validator_still_requires_coverage(tmp_path, leave_gap):
    settings = Settings(data_dir=tmp_path, workbench_mode=True, evidence_quality=True, max_model_calls=8,
                        corpus_enabled=True, model_backend="ollama", model_name="test-fixture",
                        model_base_url="http://localhost:11434/v1")
    model = ControlledModel(leave_gap=leave_gap)
    runtime = ResearchRuntime(settings, model=model, multi_interrupt_before=["write"])
    try:
        runtime.corpus.index(SourceDocument(repository="example/reference", revision="0" * 40,
                                            version="1.0", path="delivery.md", title="Delivery docs",
                                            category="testing", license="MIT"),
                             b"The background job runs after the response is sent to the requesting client. "
                             b"The operation uses the configured worker and public job interface.", date(2026, 1, 1))
        task = runtime.create_task(CreateTask(question="When does a background job run?", scope="维度：Delivery。",
                                              mode="multi", options=ResearchOptions(strategy="controlled")))
        runtime.run_task(task)
        assert runtime.get_task(task)["status"] == "interrupted"
        assert model.calls == [ControlledPlan, FactExtraction]
    finally:
        runtime.close()
    resumed_model = ControlledModel(leave_gap=leave_gap)
    resumed = ResearchRuntime(settings, model=resumed_model)
    try:
        resumed.run_task(task)
        result = resumed.get_task(task)
        assert resumed_model.calls == [FactDraft, GroundingAudit]
        assert result["status"] == "completed"
        assert result["research"]["quality"] == ("partial" if leave_gap else "full")
        assert result["research"]["facts"][0]["support_status"] == "supported"
        assert result["research"]["citation_valid"]
    finally:
        resumed.close()
