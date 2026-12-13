"""Isolated LangGraph worker with SQLite cursors at node boundaries."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from threading import BoundedSemaphore
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .evidence import merge_sources
from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure, evidence_payload
from .multi_schema import WorkerAssessment
from .store import ModelCallBudgetExceeded, now_iso

RETRYABLE = {"failed", "timed_out"}
MAX_ATTEMPTS = 2


class ResearchIO:
    """Bound waits and in-flight I/O even when a synchronous adapter returns late."""

    def __init__(self, concurrency: int):
        self.pool = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="research-io")
        self.slots = BoundedSemaphore(concurrency)

    def call(self, timeout: float, operation):
        deadline = time.monotonic() + timeout
        if not self.slots.acquire(timeout=timeout):
            raise TimeoutError("RESEARCH_IO_CAPACITY_TIMEOUT")
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("RESEARCH_IO_TIMEOUT")
            future = self.pool.submit(operation, remaining)
        except BaseException:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        try:
            return future.result(timeout=max(0, deadline - time.monotonic()))
        except TimeoutError:
            future.cancel()
            raise

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


class WorkerState(TypedDict):
    task_id: str
    question: str
    limits: dict
    spec: dict
    progress: dict


def new_queries(queries: list[str], rounds: list[dict]) -> list[str]:
    def normalized(query):
        return re.sub(r"[\W_]+", "", query.casefold())

    used = {normalized(q) for round_info in rounds for q in round_info["queries"]}
    fresh = []
    for query in queries:
        key = normalized(query)
        if key and key not in used:
            fresh.append(query)
            used.add(key)
    return fresh


def anchored_queries(queries: list[str], seeds: list[str], dimensions: list[str]) -> list[str]:
    from .retrieval import terms

    anchor = seeds[0] if seeds else ""
    vocabulary = set(terms(" ".join(seeds + dimensions)))
    return [query if terms(query).keys() & vocabulary else (anchor + " " + query).strip()[:300]
            for query in queries[:2]]


def missing_dimensions(spec: dict, progress: dict) -> list[str]:
    return [dimension for dimension in spec["dimensions"]
            if dimension not in progress.get("covered_dimensions", [])]


def worker_error(exc: Exception) -> tuple[str, str]:
    from httpx import TimeoutException
    from openai import APITimeoutError

    if isinstance(exc, ProviderFailure):
        return ("timed_out" if exc.code == "MODEL_TIMEOUT" else "failed"), exc.code
    if isinstance(exc, (TimeoutError, TimeoutException, APITimeoutError)):
        return "timed_out", "WORKER_TIMEOUT"
    if isinstance(exc, (ModelContractError, ValueError)):
        return "failed", "INVALID_WORKER_RESULT"
    return "failed", f"WORKER_FAILURE_{type(exc).__name__}"


def build_worker(tools, store, generate, io: ResearchIO):
    def save(state: WorkerState, **updates) -> dict:
        progress = {**state["progress"], **updates}
        store.save_subtask(state["task_id"], state["spec"]["id"], progress)
        return {"progress": progress}

    def retrieve(state: WorkerState) -> dict:
        progress = state["progress"]
        limits = state["limits"]
        started = time.monotonic()
        deadline = started + limits["step_timeout_seconds"]
        scope = store.retrieval_options(state["task_id"]) if limits.get("workbench_mode") else {}
        if getattr(tools, "cache", None):
            scope["_task_id"] = state["task_id"]
        incoming, errors, pools = [], [], []
        cells = progress.get("active_cells")
        candidates = dict(progress.get("candidates_by_cell", {}))
        searches = [(cell["id"], cell["query"]) for cell in cells] if cells else [
            (None, query) for query in progress["queries"]]
        if cells and not progress["generation"]:
            searches.extend((c["id"], c["identifier_probe"]) for c in cells if c.get("identifier_probe"))
        for cell_id, query in searches:
            timeout = min(deadline - time.monotonic(),
                          store.remaining_seconds(state["task_id"], limits["task_timeout_seconds"]))
            if timeout <= 0:
                raise TimeoutError("WORKER_RETRIEVAL_TIMEOUT")
            found, failures = io.call(
                timeout, lambda _, query=query: tools.search([query], limits["max_sources"], **scope),
            )
            store.check_task_deadline(state["task_id"], limits["task_timeout_seconds"])
            incoming.extend(found)
            errors.extend(failures)
            if cell_id:
                pools.append(found)
                candidates[cell_id] = list(dict.fromkeys([
                    *candidates.get(cell_id, []), *(s.get("chunk_id") or s["locator"] for s in found)]))
        previous = progress["sources"]
        if cells:
            from .controlled import priority_sources, retain_worker_candidates

            priority = priority_sources(state.get("question", ""), [*incoming, *previous])
            sources = retain_worker_candidates(previous, pools, progress.get("facts", []),
                                               limits["max_sources"], priority=priority)
        else:
            sources = merge_sources(previous, incoming, limits["max_sources"])
        before = {(s["locator"], s["excerpt"]) for s in previous}
        rounds = [*progress["rounds"], {
            "generation": progress["generation"], "queries": [q for _, q in searches],
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            "candidate_count": len(incoming),
            "new_source_ids": [s["source_id"] for s in sources if (s["locator"], s["excerpt"]) not in before],
            **({"query_cells": [c["id"] for c in cells],
                "candidate_locators": [s["locator"] for s in incoming]} if cells else {}),
        }]
        return save(state, sources=sources, rounds=rounds, errors=progress.get("errors", []) + errors,
                    **({"candidates_by_cell": candidates} if cells else {}),
                    step="assess")

    def assess_facts(state, spec, progress):
        from .controlled import (
            EXTRACT_INSTRUCTION,
            FactExtraction,
            extract_facts,
            extraction_payload,
            priority_sources,
        )

        cells = progress["active_cells"]
        old = {fact["id"]: fact for fact in progress.get("facts", [])}
        rejected = []
        error = None
        if progress["sources"] and progress["rounds"][-1]["new_source_ids"]:
            payload, refs = extraction_payload(spec, progress["sources"], cells, progress["candidates_by_cell"])
            probe = next((cell["identifier_probe"] for cell in cells if cell.get("identifier_probe")), "")
            instruction = EXTRACT_INSTRUCTION
            matched = priority_sources(state.get("question", ""), progress["sources"])
            preferred = {s["source_id"] for s in matched}
            payload["sources"].sort(key=lambda row: refs[row["quote_ref"]][0] not in preferred)
            if payload["sources"] and refs[payload["sources"][0]["quote_ref"]][0] in preferred:
                payload["sources"][0]["priority"] = True
            if probe and not progress["generation"]:
                from .retrieval import terms

                tokens = set(terms(probe))
                payload["sources"].sort(key=lambda row: -len(tokens.intersection(terms(row["excerpt"]))))
                payload["identifier_focus"] = probe
                instruction += "优先用包含 identifier_focus 中多个标识符的代码原文，说明输入、映射操作和输出，避免泛化。"
            try:
                parsed = generate(state, "worker_facts", FactExtraction, instruction, payload,
                                  subtask_id=spec["id"], keep_calls=2)
                facts, rejected = extract_facts(parsed, refs, cells, progress["sources"],
                                                progress["candidates_by_cell"])
                for fact in facts:
                    old.setdefault(fact["id"], fact)
            except ModelCallBudgetExceeded:
                error = "WORKER_BUDGET_RESERVED"
            except ContextBudgetExceeded:
                error = "WORKER_CONTEXT_LIMIT"
        facts = list(old.values())
        covered = list(dict.fromkeys(f["dimension"] for f in facts))
        missing = missing_dimensions(spec, {"covered_dimensions": covered})
        retained = {f["locator"] for f in facts}
        source_ids = [s["source_id"] for s in progress["sources"] if s["locator"] in retained]
        rounds = [*progress["rounds"][:-1], {**progress["rounds"][-1],
                   "new_fact_count": len(facts) - len(progress.get("facts", [])),
                   "rejected_fact_reasons": rejected}]
        return save(state, facts=facts, rounds=rounds, covered_dimensions=covered, source_ids=source_ids,
                    open_questions=missing, status="completed" if facts and not missing else "insufficient",
                    step="done", completed_at=now_iso(), error_code=error)

    def assess(state: WorkerState) -> dict:
        spec = state["spec"]
        progress = state["progress"]
        if progress.get("active_cells"):
            return assess_facts(state, spec, progress)
        assessment = None
        error = None
        quality = bool(state["limits"].get("evidence_quality"))
        unchanged = (progress["generation"] > 0 or state["limits"].get("workbench_mode")) and not (
            progress["rounds"][-1]["new_source_ids"])
        if progress["sources"] and not (unchanged and "source_ids" in progress):
            try:
                assessment = generate(
                    state, "worker_assess", WorkerAssessment,
                    "按研究维度评估局部证据。covered_dimensions须选用原维度名称，"
                    "source_ids只填支持该对象的资料ID。逐项找出对应证据才填写维度。"
                    "试点安排、职责分工或明确待测事项可覆盖相应维度，不需要额外的技术原理或量化指标。"
                    "缺口仅限用户要求。next_queries用候选名和缺失维度组成新词组。",
                    {"objective": spec["objective"], "scope": spec["scope"],
                     "dimensions": spec["dimensions"], "constraints": spec["constraints"],
                     "seen_queries": [q for item in progress["rounds"] for q in item["queries"]],
                     "sources": [source if quality else {**source, "excerpt": source["excerpt"][:260]}
                                 for source in evidence_payload(progress["sources"])]},
                    subtask_id=spec["id"], keep_calls=2 + int(quality),
                )
            except ModelCallBudgetExceeded:
                error = "WORKER_BUDGET_RESERVED"
            except ContextBudgetExceeded:
                error = "WORKER_CONTEXT_LIMIT"
        updates = {}
        if assessment is not None:
            known = {source["source_id"] for source in progress["sources"]}
            if (set(assessment.source_ids) - known or
                    set(assessment.covered_dimensions) - set(spec["dimensions"]) or
                    (assessment.covered_dimensions and not assessment.source_ids)):
                raise ModelContractError("INVALID_WORKER_EVIDENCE_REFERENCE")
            updates = assessment.model_dump()
        elif not progress["sources"]:
            updates = {"conclusion": "资料库没有返回可用摘录。", "source_ids": [],
                       "covered_dimensions": [], "open_questions": spec["dimensions"],
                       "next_queries": []}
        combined = {**progress, **updates}
        missing = missing_dimensions(spec, combined)
        queries = updates.get("next_queries", [])
        if state["limits"].get("workbench_mode"):
            queries = anchored_queries(queries, spec["queries"], spec["dimensions"])
        fresh = new_queries(queries, progress["rounds"])
        # Keep one round available for a Supervisor-directed supplement.
        local_limit = max(1, state["limits"]["max_rounds"] -
                          min(1, state["limits"].get("max_supplement_rounds", 1)))
        if not quality and progress["generation"] == 0 and missing and fresh and len(progress["rounds"]) < local_limit:
            return save(state, **updates, queries=fresh, step="retrieve")
        status = "completed" if not missing and combined.get("source_ids") and not error else "insufficient"
        return save(state, **updates, status=status, step="done", completed_at=now_iso(), error_code=error)

    def route(state: WorkerState) -> str:
        return state["progress"]["step"]

    builder = StateGraph(WorkerState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("assess", assess)
    destinations = {"retrieve": "retrieve", "assess": "assess", "done": END}
    builder.add_conditional_edges(START, route, destinations)
    builder.add_edge("retrieve", "assess")
    builder.add_conditional_edges("assess", route, destinations)
    graph = builder.compile(checkpointer=False)

    def run(state: WorkerState, assignment: dict) -> dict:
        task_id, subtask_id = state["task_id"], state["spec"]["id"]
        progress = store.subtask_state(task_id, subtask_id)
        generation = assignment["generation"]
        if progress["generation"] > generation:
            return progress
        if progress["generation"] == generation:
            if progress["step"] == "done" or (
                progress["status"] in RETRYABLE and progress["attempts"] >= MAX_ATTEMPTS
            ):
                return progress
        else:
            progress = {**progress, "generation": generation, "attempts": 0, "step": "retrieve",
                        "queries": assignment["queries"]}
            if generation:
                progress["supplement"] = {"reason": assignment["reason"], "queries": assignment["queries"]}
        if state["spec"].get("cells"):
            progress["active_cells"] = assignment.get("cells", state["spec"]["cells"])
        progress = {**progress, "status": "running", "attempts": progress["attempts"] + 1,
                    "total_attempts": progress.get("total_attempts", 0) + 1,
                    "started_at": progress.get("started_at") or now_iso(),
                    "completed_at": None, "error_code": None}
        store.save_subtask(task_id, subtask_id, progress)
        try:
            store.check_task_deadline(task_id, state["limits"]["task_timeout_seconds"])
            # The worker owns its cursor and must not inherit the parent graph's checkpoint context.
            return Context().run(graph.invoke, {**state, "progress": progress})["progress"]
        except Exception as exc:  # noqa: BLE001 -- classify at the worker boundary
            # Persist the last completed step before exposing a retryable failure to the parent.
            status, error = worker_error(exc)
            progress = store.subtask_state(task_id, subtask_id)
            ended = now_iso()
            failure = {"generation": generation, "attempt": progress["attempts"],
                       "step": progress["step"], "error_code": error, "at": ended}
            progress = {**progress, "status": status, "error_code": error, "completed_at": ended,
                        "failures": [*progress.get("failures", []), failure]}
            store.save_subtask(task_id, subtask_id, progress)
            return progress

    return run
