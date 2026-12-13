"""Genuine LangGraph StateGraph; bounded loop and SQLite checkpointing.

Validated against real LangGraph 1.x; see TEST_REPORT.md for exact versions.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .config import Settings
from .evidence import merge_sources, validate_citations
from .model import ResearchModel
from .retrieval import SearchTools


class ResearchState(TypedDict, total=False):
    task_id: str
    question: str
    scope: str
    queries: list[str]
    iteration: int
    sources: list[dict]
    tool_errors: list[str]
    report: str
    report_status: str
    trace: list[str]
    evidence_status: str
    research: dict
    limits: dict


def build_graph(model: ResearchModel, tools: SearchTools, settings: Settings, checkpointer,
                on_step: Callable[[str, ResearchState], None] | None = None,
                interrupt_before: list[str] | None = None, model_budget=None, io=None, memory=None):
    """State flow: plan -> retrieve -> assess -> (retrieve | write) -> validate."""

    structured = getattr(model, "structured_research", False)
    from .store import model_reservation

    reservation = model_reservation(settings)

    def attempt(stage: str, state: ResearchState, payload: dict, schema=None, instruction="") -> dict:
        if model_budget is None:
            raise RuntimeError("PERSISTENT_MODEL_BUDGET_REQUIRED")
        limit = state.get("limits", {}).get("model_calls", settings.max_model_calls)
        reserved = int(settings.workbench_mode and stage != "write")
        if settings.evidence_quality:
            if stage in {"grounding", "grounding_reconcile"}:
                reserved = 0
            else:
                reserved = 1 if stage == "write" else 2
        number, remaining = model_budget.reserve_model_call(
            state["task_id"], stage, limit, settings.task_timeout_seconds,
            keep_calls=reserved, **state.get("limits", {}).get("reservation", reservation))
        started = time.monotonic()
        usage, status = {}, "failed"
        try:
            step_timeout = min(remaining, settings.step_timeout_seconds)

            def invoke(timeout):
                model_budget.check_cancelled(state["task_id"])
                if schema is not None:
                    return model.generate_multi(schema, instruction, payload, timeout)
                return model.generate(stage, payload, timeout)

            value, usage = io.call(step_timeout, invoke) if io is not None else invoke(step_timeout)
            if time.monotonic() - started >= min(remaining, settings.step_timeout_seconds):
                raise TimeoutError("MODEL_DEADLINE_EXCEEDED")
            status = "completed"
            return value
        except Exception as exc:
            usage = getattr(exc, "usage", {})
            if settings.evidence_quality:
                usage = {**usage, "error_code": getattr(exc, "code", type(exc).__name__)}
            raise
        finally:
            model_budget.finish_model_call(state["task_id"], number, status,
                                           time.monotonic() - started, usage)

    def generate(stage: str, state: ResearchState, payload: dict, schema=None, instruction="") -> dict:
        from .local_llm import retry_provider

        return retry_provider(lambda: attempt(stage, state, payload, schema, instruction), settings.evidence_quality)

    def plan(state: ResearchState) -> dict:
        if structured:
            research = state.get("research", {})
            context = research.get("skill", {}).get("prompt")
            history = memory.planning_context(state) if memory else {}
            value = generate("plan", state, {"question": state["question"], "scope": state.get("scope", ""),
                                             **({"historical_memory": history} if history else {}),
                                             **({"skill_context": context} if context else {})})
            if history:
                research = memory.attributed(state, value.pop("history_refs", []))
            return {"queries": value["queries"][:2 if settings.evidence_quality else 1],
                    "iteration": 0, "sources": [],
                    "tool_errors": [], "trace": [*state.get("trace", []), "plan"], "evidence_status": "unassessed",
                    "research": {**research, "plan": value, "assessments": [], "citation_valid": False,
                                 "facts_verified": False, "model": getattr(model, "identity", {}),
                                 "inference": {"temperature": 0, "reasoning_effort": "none",
                                     "context_tokens": settings.model_context_tokens,
                                     "output_tokens": settings.model_output_tokens}}}
        queries = model.plan(state["question"], state.get("scope", ""))[:2]
        if not queries:
            queries = [state["question"]]
        return {"queries": queries, "iteration": 0, "sources": [],
                "tool_errors": [], "trace": [*state.get("trace", []), "plan"], "evidence_status": "unassessed"}

    def retrieve(state: ResearchState) -> dict:
        started = time.monotonic()
        iteration = state.get("iteration", 0) + 1
        scope = model_budget.retrieval_options(state["task_id"]) if settings.workbench_mode else {}
        if getattr(tools, "cache", None):
            scope["_task_id"] = state["task_id"]

        def search(_):
            if model_budget is not None:
                model_budget.check_cancelled(state["task_id"])
            return tools.search(state["queries"], settings.max_sources, **scope)

        timeout = settings.step_timeout_seconds
        if model_budget is not None:
            timeout = min(timeout, model_budget.remaining_seconds(state["task_id"], settings.task_timeout_seconds))
        incoming, errors = io.call(timeout, search) if io is not None else search(timeout)
        sources = merge_sources(state.get("sources", []), incoming, settings.max_sources)
        extra = {}
        if structured:
            rounds = state["research"].get("retrieval_rounds", []) + [{
                "iteration": iteration, "queries": state["queries"],
                "incoming_count": len(incoming),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
                "new_source_ids": [s["source_id"] for s in sources[len(state.get("sources", [])):]],
            }]
            extra["research"] = {**state["research"], "retrieval_rounds": rounds}
        return {**extra, "iteration": iteration, "sources": sources,
                "tool_errors": state.get("tool_errors", []) + errors,
                "trace": state.get("trace", []) + [f"retrieve:{iteration}:{len(sources)}"]}

    def assess(state: ResearchState) -> dict:
        if structured:
            if settings.workbench_mode and state["iteration"] > 1 and not (
                state["research"]["retrieval_rounds"][-1]["new_source_ids"]
            ):
                return {"queries": [], "trace": state["trace"] + ["assess:unchanged_evidence"]}
            from .local_llm import ModelContractError, evidence_payload
            value = generate("assess", state, {"question": state["question"],
                             "plan": state["research"]["plan"], "sources": evidence_payload(state["sources"])})
            allowed = {s["source_id"] for s in state["sources"]}
            if (set(value["source_ids"]) - allowed or
                    (value["sufficient"] and (not value["source_ids"] or value["missing_information"]))):
                raise ModelContractError("INVALID_EVIDENCE_ASSESSMENT")
            queries = [q[:300] for q in value["next_queries"] if q.strip()][:2]
            if settings.workbench_mode:
                from .research_agent import anchored_queries, new_queries
                queries = new_queries(anchored_queries(queries, state["research"]["plan"]["queries"], []),
                                      state["research"].get("retrieval_rounds", []))
            return {"research": {**state["research"], "assessments": state["research"]["assessments"] + [value]},
                    "queries": queries,
                    "trace": state["trace"] + [f"assess:model_{'sufficient' if value['sufficient'] else 'insufficient'}"],
                    "evidence_status": "unverified" if state["sources"] else "no_evidence"}
        # Quantity stops candidate collection; it cannot verify semantic answerability.
        return {"trace": state["trace"] + [
            f"assess:{'candidates_collected' if len(state['sources']) >= settings.min_evidence else 'insufficient'}"
        ], "evidence_status": "unverified" if state["sources"] else "no_evidence"}

    def route(state: ResearchState) -> str:
        limits = state.get("limits", {})
        rounds = limits.get("rounds", settings.max_rounds)
        if structured:
            value = state["research"]["assessments"][-1]
            no_new_sources = settings.workbench_mode and state["iteration"] > 1 and not (
                state["research"]["retrieval_rounds"][-1]["new_source_ids"])
            last_budget = settings.workbench_mode and state["iteration"] + 2 + int(settings.evidence_quality) >= limits.get(
                "model_calls", settings.max_model_calls)
            return "write" if (value["sufficient"] or not state["queries"] or
                               state["iteration"] >= rounds or last_budget or no_new_sources) else "retrieve"
        if len(state["sources"]) >= settings.min_evidence:
            return "write"
        if state["iteration"] >= rounds:
            return "write"
        return "retrieve"

    def write(state: ResearchState) -> dict:
        if structured:
            from .local_llm import evidence_payload, render_report
            value = generate("write", state, {"question": state["question"], "scope": state.get("scope", ""),
                             "assessment": state["research"]["assessments"][-1],
                             "sources": evidence_payload(state["sources"])})
            return {"report": render_report(value), "research": {**state["research"], "report": value},
                    "trace": state["trace"] + ["write"]}
        report = model.draft(state["question"], state.get("scope", ""), state["sources"])
        return {"report": report, "trace": state["trace"] + ["write"]}

    def validate(state: ResearchState) -> dict:
        ok, reason = validate_citations(state["report"], state["sources"])
        if structured:
            from .local_llm import render_report, validate_structured_report
            report = state["research"]["report"]
            if reason == "MISSING_CITATIONS" and not report["claims"] and report["answer_status"] == "insufficient_evidence":
                ok, reason = True, "OK"
            structured_reason = validate_structured_report(
                report, state["sources"], state["research"]["assessments"][-1])
            if structured_reason != "OK":
                ok, reason = False, structured_reason
            results = {}
            research = state["research"]
            if ok and settings.evidence_quality:
                from .grounding import (
                    AUDIT_INSTRUCTIONS,
                    BATCH_INSTRUCTIONS,
                    RECONCILE_INSTRUCTIONS,
                    GroundingAudit,
                    check_report,
                )
                from .multi_workflow import requested_dimensions
                from .schema import StructuredReport

                prepare = getattr(model, "prepare_multi", None)
                local_instruction = AUDIT_INSTRUCTIONS + (BATCH_INSTRUCTIONS if prepare else "")

                def check(payload):
                    raw = generate("grounding", state, payload, GroundingAudit, local_instruction)
                    return GroundingAudit.model_validate(raw, strict=True)

                def reconcile(payload):
                    raw = generate("grounding_reconcile", state, payload, GroundingAudit, RECONCILE_INSTRUCTIONS)
                    return GroundingAudit.model_validate(raw, strict=True)

                def preflight(payload, phase):
                    instruction = RECONCILE_INSTRUCTIONS if phase == "reconcile" else local_instruction
                    return prepare(GroundingAudit, instruction, payload)[-1]

                grounded, audit = check_report(
                    StructuredReport.model_validate(report), state["sources"], state["question"], state["scope"],
                    requested_dimensions(state["scope"]), check,
                    preflight=preflight if prepare else None, reconcile=reconcile)
                report = grounded.model_dump()
                research = {**research, "grounding": audit, "report": report}
                results["report"] = render_report(report)
            quality = "invalid" if not ok else "insufficient" if not state["sources"] else (
                "full" if report["answer_status"] == "answered" else "partial")
            return {**results, "report_status": "completed" if ok else "failed",
                    "research": {**research, "citation_valid": ok,
                                 "validation_reason": reason, "facts_verified": False,
                                 **({"quality": quality} if settings.workbench_mode else {})},
                    "trace": state["trace"] + [f"validate:{reason}"]}
        return {"report_status": "completed" if ok else "failed",
                **({"research": {**state.get("research", {}), "citation_valid": ok, "facts_verified": False, "validation_reason": reason}}
                   if settings.workbench_mode else {}),
                "trace": state["trace"] + [f"validate:{reason}"]}

    def observed(name: str, fn):
        def wrapped(state: ResearchState):
            started = time.monotonic()
            if structured:
                model_budget.check_task_deadline(state["task_id"], settings.task_timeout_seconds)
            result = fn(state)
            if structured:
                model_budget.check_task_deadline(state["task_id"], settings.task_timeout_seconds)
            # A synchronous provider cannot be forcibly killed by a thread timeout.
            # Reject its late result before LangGraph can record successful pending writes.
            if time.monotonic() - started >= settings.step_timeout_seconds:
                raise TimeoutError("NODE_DEADLINE_EXCEEDED")
            if on_step is not None:
                on_step(name, {**state, **result})
            return result
        return wrapped

    builder = StateGraph(ResearchState)
    for name, fn in (("plan", plan), ("retrieve", retrieve), ("assess", assess),
                     ("write", write), ("validate", validate)):
        builder.add_node(name, observed(name, fn))
    builder.add_node("memory_retrieve", memory.retrieve if memory else lambda _: {})
    builder.add_node("memory_extract", memory.extract if memory else lambda _: {})
    builder.add_conditional_edges(START, lambda state: "memory_retrieve" if memory and memory.enabled(state) else "plan",
                                  ["memory_retrieve", "plan"])
    builder.add_edge("memory_retrieve", "plan")
    builder.add_edge("plan", "retrieve")
    builder.add_edge("retrieve", "assess")
    builder.add_conditional_edges("assess", route, {"retrieve": "retrieve", "write": "write"})
    builder.add_edge("write", "validate")
    builder.add_conditional_edges("validate", lambda state: "memory_extract" if (
        memory and memory.enabled(state) and state.get("report_status") == "completed") else END,
        ["memory_extract", END])
    builder.add_edge("memory_extract", END)
    graph = builder.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)
    graph.step_timeout = settings.step_timeout_seconds
    return graph
