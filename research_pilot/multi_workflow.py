"""Supervisor/Worker coordination using LangGraph Send and durable worker cursors."""
from __future__ import annotations

import hashlib
import html
import itertools
import json
import operator
import re
import time
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt
from openai import LengthFinishReasonError

from . import business_report_sections, controlled
from .evidence import merge_sources, validate_citations
from .local_llm import (
    ContextBudgetExceeded,
    ModelContractError,
    ProviderFailure,
    evidence_payload,
    retry_provider,
    validate_structured_report,
)
from .multi_schema import EnterpriseReport, ReviewDecision, SupervisorPlan
from .research_agent import MAX_ATTEMPTS, RETRYABLE, build_worker, missing_dimensions, new_queries
from .store import ModelCallBudgetExceeded, model_reservation

SECTIONS = {
    "candidates": "候选技术方案",
    "comparison": "多维度方案对比",
    "fit": "适用条件",
    "risks": "成本、风险及限制",
    "recommendation": "综合选型建议",
}


def merge_results(previous: dict, incoming: dict) -> dict:
    merged = {**previous}
    for subtask_id, result in incoming.items():
        saved = merged.get(subtask_id)
        if not saved or (result["generation"], result["attempts"]) > (
            saved["generation"], saved["attempts"]
        ):
            merged[subtask_id] = result
    return merged


class MultiState(TypedDict, total=False):
    task_id: str
    question: str
    scope: str
    limits: dict
    fixed_plan: list[dict]
    specs: list[dict]
    assignments: dict[str, dict]
    results: Annotated[dict[str, dict], merge_results]
    supplemented: bool
    supplement_rounds: int
    sources: list[dict]
    tool_errors: list[str]
    evidence_status: str
    report: str
    report_status: str
    research: dict
    trace: list[str]
    retail_plan: list[str]
    retail_results: Annotated[dict, operator.or_]
    erp_plan: list[dict]
    erp_registry: dict
    erp_results: Annotated[dict, operator.or_]
    business_report: str
    table_plan: dict
    analytics_registry: dict
    analytics_results: Annotated[dict, operator.or_]


def execution_limits(settings) -> dict:
    limits = {key: getattr(settings, key) for key in (
        "max_model_calls", "task_timeout_seconds", "step_timeout_seconds", "max_rounds",
        "max_sources", "multi_max_subtasks", "multi_max_concurrency",
    )}
    if settings.workbench_mode:
        limits.update(workbench_mode=True, max_supplement_rounds=settings.max_supplement_rounds)
    if settings.evidence_quality:
        limits["evidence_quality"] = True
    if settings.task_max_token_units or settings.task_max_estimated_usd:
        limits["reservation"] = model_reservation(settings)
    return limits


def comparison_targets(question: str) -> list[str]:
    """Recognize an explicit list of product identifiers before the comparison topic."""
    name = r"[A-Za-z][A-Za-z0-9_.+-]{0,49}"
    separator = r"\s*(?:、|，|,|和|与|及|/|\band\b|\bvs\b)\s*"
    match = re.search(rf"(?:比较|对比)\s*({name}(?:{separator}{name})+)(?=\s*(?:在|的|[。；？]|$))",
                      question, re.IGNORECASE)
    return list(dict.fromkeys(re.split(separator, match[1], flags=re.IGNORECASE))) if match else []


def requested_dimensions(scope: str) -> list[str]:
    match = re.search(r"维度\s*[：:]\s*([^；;。]+)", scope)
    if not match:
        return []
    dimensions = list(dict.fromkeys(part.strip() for part in re.split(r"[、，,]", match[1]) if part.strip()))
    return dimensions if len(dimensions) <= 8 and all(len(part) <= 100 for part in dimensions) else []


def plan_specs(task_id: str, plan: SupervisorPlan, limit: int, *, targets=(),
               dimensions=(), scope="") -> list[dict]:
    if len(plan.subtasks) > limit:
        raise ModelContractError("SUPERVISOR_SUBTASK_LIMIT")
    specs = {}
    planned = [item.model_dump() for item in plan.subtasks]
    if targets and len(targets) <= limit:
        by_target = {}
        for spec in planned:
            matches = [target for target in targets if re.search(
                rf"(?<![A-Za-z0-9_.+-]){re.escape(target)}(?![A-Za-z0-9_.+-])",
                spec["objective"], re.IGNORECASE
            )]
            if len(matches) == 1:
                by_target.setdefault(matches[0], spec)
        planned = [
            {"objective": target, "scope": scope[:300] or by_target.get(target, {}).get("scope", target),
             "dimensions": list(dimensions) or by_target.get(target, {}).get("dimensions", ["资料要点"]),
             "constraints": by_target.get(target, {}).get("constraints", []), "queries": [target],
             "search_target": target}
            for target in targets
        ]
    for spec in planned:
        spec["dimensions"] = list(dict.fromkeys(spec["dimensions"]))
        identity = json.dumps([spec["objective"].casefold(), spec["scope"].casefold(),
                               sorted(d.casefold() for d in spec["dimensions"])],
                              ensure_ascii=False)
        subtask_id = "R-" + hashlib.sha256(f"{task_id}:{identity}".encode()).hexdigest()[:20]
        specs.setdefault(subtask_id, {"id": subtask_id, **spec})
    return list(specs.values())


def cover_plan(plan: SupervisorPlan, projects: list[str], dimensions: list[str], scope: str, limit: int, mentions):
    """Reuse the model's project queries while enforcing coverage of explicit candidates."""
    if not 2 <= len(projects) <= limit:
        planned = [s.model_dump() for s in plan.subtasks[:limit]]
    else:
        planned = []
        for project in projects:
            ranked = sorted(plan.subtasks, key=lambda item: project not in mentions(item.objective))
            queries = list(dict.fromkeys(
                query for item in ranked for query in item.queries if set(mentions(query)) == {project}
            ))[:2]
            planned.append({"objective": project, "scope": scope[:300] or project,
                            "dimensions": dimensions or ["资料要点"], "constraints": [],
                            "queries": queries or [f"{project} {' '.join(dimensions)}"[:300]]})
    used = []
    distinct = []
    for spec in planned:
        fresh = new_queries(spec["queries"], used)
        if fresh:
            distinct.append({**spec, "queries": fresh})
            used.append({"queries": fresh})
    available = {d for item in distinct for d in item["dimensions"]}
    for d in dimensions:
        if d not in available:
            smallest = min(distinct, key=lambda item: len(item["dimensions"]))
            if len(smallest["dimensions"]) < 8:
                smallest["dimensions"].append(d)
    return SupervisorPlan.model_validate({"subtasks": distinct or planned[:1]})


def collect_evidence(specs: list[dict], results: dict, limit: int) -> list[dict]:
    # Interleave in plan order before assigning global IDs, independent of thread completion.
    pools = []
    for spec in specs:
        result = results[spec["id"]]
        cited = set(result.get("source_ids", []))
        pools.append(sorted(result["sources"], key=lambda source: source["source_id"] not in cited))
    candidates = [source for batch in itertools.zip_longest(*pools)
                  for source in batch if source is not None]
    return merge_sources([], candidates, limit)


def summarize_workers(state: MultiState) -> tuple[list[dict], list[str]]:
    summaries, gaps = [], []
    global_ids = {(s["locator"], s["excerpt"]): s["source_id"] for s in state["sources"]}
    for spec in state["specs"]:
        result = state["results"][spec["id"]]
        missing = missing_dimensions(spec, result)
        retained = [global_ids[(s["locator"], s["excerpt"])] for s in result["sources"]
                    if (s["locator"], s["excerpt"]) in global_ids]
        cited = {s["source_id"] for s in result["sources"] if
                 (s["locator"], s["excerpt"]) in global_ids}
        label = spec["objective"][:90]
        if missing:
            gaps.append(f"{label}：尚缺覆盖维度 {'、'.join(missing)[:160]}。")
        if result["status"] != "completed":
            code = result.get("error_code") or result["status"]
            gaps.append(f"{label}：子任务状态 {code}。")
        if set(result.get("source_ids", [])) - cited:
            gaps.append(f"{label}：部分引用证据未进入全局证据集合。")
        summaries.append({
            "id": spec["id"], "objective": label, "status": result["status"],
            "source_ids": retained, "missing_dimensions": missing,
            "covered_dimensions": result.get("covered_dimensions", []),
            "conclusion": result.get("conclusion", "")[:160],
            "open_questions": [q[:100] for q in result.get("open_questions", [])[:3]],
        })
    return summaries, gaps


def model_sources(sources: list[dict], excerpt_limit: int) -> list[dict]:
    allowance = min(excerpt_limit, 2000 // max(1, len(sources)))
    return [{**source, "excerpt": source["excerpt"][:allowance]}
            for source in evidence_payload(sources)]


def render_enterprise(report: EnterpriseReport, sources: list[dict], gaps: list[str],
                      question: str, scope: str, *, business=False, draft_limits=()) -> str:
    lines = [f"# {report.title}", ""]
    sections = SECTIONS
    if business:
        lines.extend(("## 执行摘要", ""))
        lines.extend(f"- {claim.text} [{claim.source_id}]" for claim in report.claims[:3])
        lines.append("")
        sections = {"candidates": "数据来源与统计口径", "comparison": "主要经营发现", "fit": "适用范围",
                    "risks": "风险及数据边界", "recommendation": "分析解释"}
    lines.extend(("## 调研背景与业务需求", "", f"证据结论：{report.answer_status}。", ""))
    for value in (question, scope):
        if value:
            lines.extend(f"> {html.escape(line).replace('[', '&#91;')}" for line in value.splitlines())
            lines.append("")
    for section, title in sections.items():
        claims = [c for c in report.claims if c.section == section]
        if claims:
            lines.extend(["", f"## {title}", "",
                          *[f"- {c.text} [{c.source_id}]" for c in claims]])
    lines.extend(["", "## 证据不足与待确认事项", ""])
    current = [item for item in report.limitations if item not in draft_limits] + gaps
    if draft_limits and not current:
        current = ["修订后的声明已核对，初稿所列限制尚未逐项解除。"]
    lines.extend(f"- {item}" for item in dict.fromkeys(current))
    if draft_limits:
        lines.extend(["", "### 修订前的初稿限制（保留供人工复核）", ""])
        lines.extend(f"- {item}" for item in dict.fromkeys(draft_limits))
    if report.claims:
        lines.extend(["", "## 参考来源及原文引用", ""])
        allowed = {s["source_id"]: s for s in sources}
        for source_id, quote in dict.fromkeys((claim.source_id, claim.quote) for claim in report.claims):
            source = allowed.get(source_id, {})
            lines.append(f"- [{source_id}] {source.get('title', '')}：{quote}")
    return "\n".join(lines)


def build_multi_graph(model, tools, checkpointer, store, io, interrupt_before=None, *, erp=None, share_erp=False,
                      sandbox=None, share_sandbox_plan=False, memory=None, analytics=None, retail=None, retail_knowledge=None):
    def attempt(state, stage, schema, instruction, payload, *, subtask_id=None, keep_calls=0):
        limits = state["limits"]
        number, remaining = store.reserve_model_call(
            state["task_id"], stage, limits["max_model_calls"], limits["task_timeout_seconds"],
            subtask_id=subtask_id, keep_calls=keep_calls, **limits.get("reservation", {}),
        )
        timeout = min(remaining, limits["step_timeout_seconds"])
        started = time.monotonic()
        status, usage = "failed", {}
        try:
            def invoke(remaining):
                store.check_cancelled(state["task_id"])
                return model.generate_multi(schema, instruction, payload, remaining)

            raw, usage = io.call(timeout, invoke)
            if time.monotonic() - started >= timeout:
                raise TimeoutError("MODEL_DEADLINE_EXCEEDED")
            parsed = schema.model_validate(raw, strict=True)
            status = "completed"
            return parsed
        except LengthFinishReasonError as exc:
            tokens = exc.completion.usage
            usage = {"finish_reason": "length"}
            if tokens is not None:
                usage.update(input_tokens=tokens.prompt_tokens, output_tokens=tokens.completion_tokens,
                             total_tokens=tokens.total_tokens)
            raise ProviderFailure("MODEL_OUTPUT_TRUNCATED", usage) from None
        except ModelContractError as exc:
            if str(exc) == "MODEL_OUTPUT_TRUNCATED":
                raise ProviderFailure("MODEL_OUTPUT_TRUNCATED", {"finish_reason": "length"}) from None
            raise
        except Exception as exc:
            usage = getattr(exc, "usage", usage)
            if limits.get("evidence_quality"):
                usage = {**usage, "error_code": getattr(exc, "code", type(exc).__name__)}
            raise
        finally:
            store.finish_model_call(state["task_id"], number, status,
                                    time.monotonic() - started, usage)

    def generate(state, stage, schema, instruction, payload, *, subtask_id=None, keep_calls=0):
        context = state.get("research", {}).get("skill", {}).get("prompt")
        if stage == "supervisor" and context:
            payload = {**payload, "skill_context": context}
        if stage == "supervisor" and memory and getattr(model, "structured_research", False):
            # Apply the reviewed policy after the proposal. Do not perturb model decomposition
            # with free-form strategy prose or let edits extend tool permissions.
            history = memory.planning_context(state)
            if history:
                from .memory_flow import PLAN_CONTRACTS

                payload = {**payload, "historical_memory": history}
                schema = PLAN_CONTRACTS[schema]
                instruction += "按 historical_memory.rule 处理历史上下文，history_refs 只列实际用于规划的 ID。"
        return retry_provider(lambda: attempt(state, stage, schema, instruction, payload,
                                              subtask_id=subtask_id, keep_calls=keep_calls),
                              state["limits"].get("evidence_quality"))

    def call_model(state, stage, operation):
        limits = state["limits"]
        number, remaining = store.reserve_model_call(state["task_id"], stage, limits["max_model_calls"],
                                                    limits["task_timeout_seconds"], **limits.get("reservation", {}))
        started = time.monotonic()
        status, usage = "failed", {}
        try:
            result, usage = io.call(min(remaining, limits["step_timeout_seconds"]), operation)
            status = "completed"
            return result
        except ProviderFailure as exc:
            usage = exc.usage
            raise
        finally:
            store.finish_model_call(state["task_id"], number, status, time.monotonic() - started, usage)

    worker = build_worker(tools, store, generate, io)

    def append(state, phase):
        return [*state.get("trace", []), phase]

    def supervisor(state: MultiState) -> dict:
        limit = state["limits"]["multi_max_subtasks"]
        quality = state["limits"].get("evidence_quality")
        targets = comparison_targets(state["question"])
        dimensions = requested_dimensions(state["scope"])
        fixed = state.get("fixed_plan")
        corpus = getattr(tools.local, "corpus", None)
        projects = list(corpus.project_mentions(state["question"])) if quality and corpus else []
        strategy = state["limits"].get("planning_strategy")
        if strategy:
            proposed = None
            origin = "generic_template" if strategy == "generic_fixed" else "controlled_model"
            if strategy == "controlled":
                try:
                    proposed = generate(
                        state, "supervisor", controlled.ControlledPlan, controlled.PLAN_INSTRUCTION,
                        {"question": state["question"], "scope": state["scope"],
                         "required_dimensions": dimensions, "required_entities": projects,
                         "templates": controlled.TEMPLATES}, keep_calls=3,
                    )
                except (ModelCallBudgetExceeded, ContextBudgetExceeded, ModelContractError):
                    origin = "controlled_template_fallback"
                except ProviderFailure as exc:
                    if exc.code not in {"MODEL_JSON_SCHEMA_INVALID", "MODEL_OUTPUT_TRUNCATED", "MODEL_EMPTY_RESPONSE"}:
                        raise
                    origin = "controlled_template_fallback"
            plan, groups, requirements = controlled.plan_work(
                state["question"], state["scope"], dimensions, projects, limit, proposed,
            )
            specs = plan_specs(state["task_id"], plan, limit)
            if len(specs) != len(groups):
                raise ModelContractError("DUPLICATE_CONTROLLED_SPECS")
            for spec, cells in zip(specs, groups, strict=True):
                spec["cells"] = cells
            guide = memory.experiences.guide(state, specs) if memory and strategy == "controlled" else {}
            return {"specs": specs, "assignments": {
                        spec["id"]: {"generation": 0, "queries": spec["queries"]} for spec in specs},
                    "research": {**(memory.attributed(state, getattr(proposed, "history_refs", [])) if memory else
                                    state.get("research", {})), "plan_origin": origin,
                                 "strategy": strategy, "requirements": requirements, **guide},
                    "trace": append(state, f"supervisor_{strategy}:{len(specs)}")}
        instruction = (
            "每个子任务负责可独立查证的对象或方向。用短查询词组，含产品和必要的英文术语。"
            "涉及多个明确的产品则覆盖全部产品，避免用一条查询同时检索多个项目。"
            "使用 scope 中原始维度名称，不增加新目标，也不安排综合总结子任务。"
            "每个子任务必填 objective、scope、dimensions、constraints、queries。"
            "无附加约束时 constraints 为空数组。queries 恰好一至两条，计划总数不超过 max_subtasks。"
        ) if quality else (
            "动态拆分企业研究问题。比较具名候选时优先按候选拆分，每个候选的所有要求维度放在同一子任务中，"
            "首条查询使用候选名称。没有具名候选时按相互独立的主题拆分。"
            "集中对比由汇总节点完成，计划中不要额外添加综合对比任务或重复候选。"
            "沿用用户的维度名称与约束，不新增技术指标、法规或时间限制。最多max_subtasks个子任务。"
        )
        origin = "fixed" if fixed else "model"
        if fixed:
            plan = SupervisorPlan.model_validate({"subtasks": fixed})
        else:
            try:
                plan = generate(
                    state, "supervisor", SupervisorPlan, instruction,
                    {"question": state["question"], "scope": state["scope"], "max_subtasks": limit,
                     "explicit_targets": projects or targets, "explicit_dimensions": dimensions},
                    keep_calls=2 + int(bool(quality)),
                )
            except ProviderFailure as exc:
                if not quality or exc.code not in {"MODEL_JSON_SCHEMA_INVALID", "MODEL_EMPTY_RESPONSE"}:
                    raise
                origin = "document_catalog_fallback"
                seeds = projects[:limit] or [state["question"][:240]]
                plan = SupervisorPlan.model_validate({"subtasks": [
                    {"objective": seed, "scope": state["scope"][:300] or seed,
                     "dimensions": dimensions or ["资料要点"], "constraints": [],
                     "queries": [f"{seed} {' '.join(dimensions)}"[:300]]}
                    for seed in seeds
                ]})
        notes = memory.attributed(state, getattr(plan, "history_refs", [])) if memory else state.get("research", {})
        if quality and not fixed and corpus is not None:
            plan = cover_plan(plan, projects, dimensions, state["scope"], limit, corpus.project_mentions)
        specs = plan_specs(state["task_id"], plan, limit, targets=targets if not fixed and not quality else (),
                           dimensions=dimensions, scope=state["scope"])
        if memory and not fixed:
            notes = {**notes, **memory.experiences.guide(state, specs)}
        assignments = {spec["id"]: {"generation": 0, "queries": spec["queries"]} for spec in specs}
        phase = {"fixed": "supervisor_fixed", "model": "supervisor",
                 "document_catalog_fallback": "supervisor_fallback"}[origin]
        return {"specs": specs, "assignments": assignments,
                **({"research": {**notes, "plan_origin": origin}} if quality or notes.get("memory") else {}),
                "trace": append(state, f"{phase}:{len(specs)}")}

    def dispatch(state: MultiState) -> dict:
        store.register_subtasks(state["task_id"], state["specs"])
        phase = "supplement" if state.get("supplemented") else "research"
        return {"trace": append(state, f"{phase}:{len(state['assignments'])}")}

    def sends(state: MultiState) -> list[Send]:
        return [
            Send("worker", {"task_id": state["task_id"], "limits": state["limits"], "spec": spec,
                            "assignment": state["assignments"][spec["id"]]})
            for spec in state["specs"] if spec["id"] in state["assignments"]
        ]

    def research(work: dict) -> dict:
        assignment = work["assignment"]
        worker_input = {k: work[k] for k in ("task_id", "limits", "spec")}
        worker_input["question"] = store.task(work["task_id"])["question"]
        result = worker(worker_input, assignment)
        return {"results": {work["spec"]["id"]: result}}

    def collect(state: MultiState) -> dict:
        sources = collect_evidence(state["specs"], state["results"], state["limits"]["max_sources"])
        research = state.get("research", {})
        if state["limits"].get("planning_strategy"):
            priority = controlled.priority_sources(
                state["question"], [source for result in state["results"].values() for source in result["sources"]])
            retained, facts = controlled.collect_facts(
                state["specs"], state["results"], research["requirements"]["dimensions"],
                state["limits"]["max_sources"], priority=priority,
            )
            sources = retained or sources
            retained_ids = {(s["locator"], s["excerpt"]): s["source_id"] for s in sources}
            fact_locations = {fact["locator"] for fact in facts}
            retention = [{"locator": s["locator"],
                          "source_id": retained_ids.get((s["locator"], s["excerpt"])),
                          "has_fact": s["locator"] in fact_locations} for s in priority]
            research = {**research, "facts": facts, "priority_evidence": retention}
        if state.get("business_report") and state["limits"].get("erp_with_documents"):
            selected = store.retrieval_options(state["task_id"])
            if selected.get("document_ids") and selected.get("snapshot_ids"):
                candidates = [source for result in state["results"].values() for source in result["sources"]]
                sources, materials = business_report_sections.retain_materials(
                    sources, candidates, selected, state["limits"]["max_sources"],
                )
                research = {**research, "business_source_ids": [source["source_id"] for source in materials]}
        errors = list(dict.fromkeys(error for result in state["results"].values()
                                    for error in result.get("errors", [])))
        if state.get("business_report"):
            errors = list(dict.fromkeys([*state.get("tool_errors", []), *errors]))
        return {"sources": sources, "tool_errors": errors, "research": research,
                "evidence_status": "unverified" if sources else "no_evidence",
                "trace": append(state, f"merge:{len(sources)}")}

    def still_in_time(state):
        try:
            store.check_task_deadline(state["task_id"], state["limits"]["task_timeout_seconds"])
        except TimeoutError:
            return False
        return True

    def retry_ids(state):
        return [key for key, result in state["results"].items()
                if result["status"] in RETRYABLE and result["attempts"] < MAX_ATTEMPTS
                and key in state["assignments"]]

    def after_collect(state):
        return "recover" if retry_ids(state) and still_in_time(state) else "review"

    def recover(state: MultiState) -> dict:
        pending = retry_ids(state)
        interrupt({"reason": "WORKER_RETRY_AVAILABLE", "subtask_ids": sorted(pending)})
        assignments = {key: state["assignments"][key] for key in pending} if still_in_time(state) else {}
        return {"assignments": assignments, "trace": append(state, f"recovery:{len(assignments)}")}

    def review_facts(state: MultiState) -> dict:
        research = state["research"]
        facts = research["facts"]
        dimensions = research["requirements"]["dimensions"]
        entities = research["requirements"]["entities"]
        missing_dimensions = [d for d in dimensions if not any(f["dimension"] == d for f in facts)]
        missing_entities = [e for e in entities if not any(f["entity"] == e for f in facts)]
        gaps = [f"尚无获证材料：{d}" for d in missing_dimensions]
        gaps += [f"尚无获证对象：{e}" for e in missing_entities]
        for entry in research.get("priority_evidence", []):
            if not entry["has_fact"]:
                gaps.append(f"高相关候选未进入可引用事实：{entry['locator']}")
        assignments = {}
        used = state.get("supplement_rounds", 0)
        histories = [entry for result in state["results"].values() for entry in result["rounds"]]
        budget = store.task(state["task_id"])["model_calls"]
        if (gaps and used < state["limits"].get("max_supplement_rounds", 0) and still_in_time(state)
                and budget < state["limits"]["max_model_calls"] - 2):
            for spec in state["specs"]:
                result = state["results"][spec["id"]]
                if len(result["rounds"]) >= state["limits"]["max_rounds"]:
                    continue
                for cell in spec["cells"]:
                    if cell["dimension"] not in missing_dimensions and cell["entity"] not in missing_entities:
                        continue
                    query = cell["alternate"].strip()
                    if not query or not new_queries([query], histories):
                        continue
                    target = cell["entity"]
                    if target and target.casefold() not in query.casefold():
                        query = f"{target} {query}"[:300]
                    if new_queries([query], histories):
                        assignments[spec["id"]] = {"generation": used + 1, "queries": [query],
                                                  "cells": [{**cell, "query": query}],
                                                  "reason": cell["dimension"]}
                        break
                if assignments:
                    break
        # A repeated attempt needs actual new evidence and new extracted facts.
        if used and not any(
            r.get("new_source_ids") and r.get("new_fact_count") for result in state["results"].values()
            for r in result["rounds"] if r["generation"] == used
        ):
            assignments = {}
        rounds = [entry | {"subtask_id": key} for key, result in state["results"].items()
                  for entry in result["rounds"] if entry["generation"] > 0]
        events = store.task(state["task_id"])["model_events"] if rounds else []
        for item in rounds:
            previous = next((r for r in research.get("supplement_outcomes", [])
                             if r["generation"] == item["generation"] and r["subtask_id"] == item["subtask_id"]), {})
            if previous:
                item["known_model_tokens"] = previous["known_model_tokens"]
            elif item["generation"] == used:
                prior = (research.get("review") or {}).get("supplement_start_call", 0)
                item["known_model_tokens"] = sum(e.get("total_tokens") or 0 for e in events
                                                 if e["call"] > prior and e.get("subtask_id") == item["subtask_id"])
        review = {"sufficient": bool(facts and not gaps), "gaps": gaps,
                  "missing_dimensions": missing_dimensions, "missing_entities": missing_entities,
                  "dispatched": len(assignments), "supplement_start_call": budget}
        return {"research": {**research, "review": review, "supplement_outcomes": rounds},
                "assignments": assignments, "supplemented": bool(used or assignments),
                "supplement_rounds": used + int(bool(assignments)),
                "trace": append(state, "review:sufficient" if review["sufficient"] else "review:insufficient")}

    def review(state: MultiState) -> dict:
        if state["limits"].get("planning_strategy"):
            return review_facts(state)
        summaries, gaps = summarize_workers(state)
        quality = bool(state["limits"].get("evidence_quality"))
        worker_gaps = gaps
        if quality:
            # Local observations remain visible; global coverage is decided from all retained sources.
            gaps = []
        focused_queries = {}
        for spec in state["specs"]:
            target = spec.get("search_target")
            if target:
                result = state["results"][spec["id"]]
                missing = set(missing_dimensions(spec, result))
                evidence_text = "\n".join(source["excerpt"] for source in result["sources"]).casefold()
                # A literal mismatch is a search hint, not proof that a dimension is unsupported.
                hints = [d for d in spec["dimensions"] if d.casefold() not in evidence_text]
                hints.extend(d for d in spec["dimensions"] if d in missing and d not in hints)
                if hints:
                    focused_queries[spec["id"]] = [f"{target} {dimension}" for dimension in hints[:2]]
        decision = None
        conflicts = []
        assignments = {}
        followups = []
        rejected_followups = 0
        try:
            decision = generate(
                state, "review", ReviewDecision,
                ("以 scope 所需对象和维度为准，从合并后的原文判断整体覆盖。"
                 "单个 Worker 的缺口可能已有其他来源覆盖，不能自动判全局不足。"
                 "可用各厂商官方文档得出带条件的对照，不需要一篇文档直接比较品牌。"
                 "用户不要求实测时，性能、费用、版本迁移等待测条件进入局限说明。"
                 "补查只为会改变决策且能从文档查证的关键未解决维度，提供可执行的短关键词查询。"
                 if quality else "") +
                "只按原问题和范围检查候选及维度。明确需要后续实测或确认本身可以是有效发现。"
                "不要将用户未要求的性能指标、法规、集成细节列作缺口。对同一事实的相反表述才是冲突。"
                "review_queries列出局部已识别的缺口。优先对这些任务补查，保持查询词简短。"
                "资料已说明试点如何安排时，未给通用实测数值可列为局限，无须补查。"
                "followups只用现有任务ID和用户已要求的维度。"
                "有缺口或冲突时sufficient为false。最多列3项缺口、2项冲突、3项补查；每项用短句。",
                {"question": state["question"], "scope": state["scope"], "subtasks": summaries,
                 "review_queries": focused_queries, "sources": evidence_payload(state["sources"]) if quality
                 else model_sources(state["sources"], 450)},
                keep_calls=1 + int(quality),
            )
        except ModelCallBudgetExceeded:
            gaps.append("调用额度已保留给报告，未完成本轮全局评估。")
        except TimeoutError:
            gaps.append("评估达到时间上限，未完成本轮全局评估。")
        except ContextBudgetExceeded:
            gaps.append("输入超过模型上下文限制，未完成本轮全局评估。")
        except ProviderFailure as exc:
            if exc.code != "MODEL_OUTPUT_TRUNCATED":
                raise
            gaps.append("全局评估输出达到长度上限，使用已有子任务结果披露缺口。")
        if decision is not None:
            followups = [item for item in decision.followups if item.subtask_id in state["results"]]
            rejected_followups = len(decision.followups) - len(followups)
            if rejected_followups:
                gaps.append("全局评估引用了未知子任务，相关补查未执行。")
            gaps.extend(decision.gaps)
            conflicts = decision.conflicts
            gaps.extend(f"模型标记的潜在资料冲突（待核对）：{item}" for item in conflicts)
            used_rounds = state.get("supplement_rounds", int(state.get("supplemented", False)))
            if used_rounds < state["limits"].get("max_supplement_rounds", 1) and still_in_time(state):
                # Align exploratory query wording with known coverage gaps. The review still
                # controls whether supplementation is needed and owns the no-follow-up path.
                candidates = {item.subtask_id: (item.queries, item.reason) for item in reversed(followups)}
                if candidates and focused_queries and not quality:
                    candidates = {key: (queries, "补查未覆盖的请求维度")
                                  for key, queries in focused_queries.items()}
                historical = [round_ for result in state["results"].values() for round_ in result["rounds"]]
                for subtask_id, (queries, reason) in candidates.items():
                    result = state["results"][subtask_id]
                    if result["status"] in RETRYABLE or len(result["rounds"]) >= state["limits"]["max_rounds"]:
                        continue
                    if quality and (decision.sufficient or (not decision.gaps and not decision.conflicts)
                                    or len(assignments) >= 2):
                        continue
                    if state["limits"].get("workbench_mode"):
                        from .research_agent import anchored_queries
                        spec = next(item for item in state["specs"] if item["id"] == subtask_id)
                        queries = anchored_queries(queries, spec["queries"], spec["dimensions"])
                    fresh = new_queries(queries, historical if quality else result["rounds"])
                    if fresh:
                        assignments[subtask_id] = {"generation": used_rounds + 1, "queries": fresh, "reason": reason}
                        historical.append({"queries": fresh})
            if not decision.sufficient or decision.followups:
                gaps.append("全局评估尚有未解决的研究要求。")
        sufficient = bool(decision and decision.sufficient and not gaps and state["sources"])
        if not state["sources"]:
            gaps.append("资料库没有返回可引用的证据。")
        research = {**state.get("research", {}),
                    "review": {"sufficient": sufficient, "gaps": list(dict.fromkeys(gaps)),
                               "conflicts": conflicts,
                               "followups": [item.model_dump() for item in followups],
                               "rejected_followup_count": rejected_followups,
                               **({"local_observations": worker_gaps, "dispatched": len(assignments),
                                   "supplement_rounds": state.get("supplement_rounds", 0) + int(bool(assignments))}
                                  if quality else {})},
                    "citation_valid": False, "facts_verified": False}
        return {"research": research, "assignments": assignments,
                "supplemented": bool(assignments) or state.get("supplemented", False),
                "supplement_rounds": state.get("supplement_rounds", int(state.get("supplemented", False)))
                + int(bool(assignments)),
                "trace": append(state, "review:sufficient" if sufficient else "review:insufficient")}

    def write(state: MultiState) -> dict:
        review = state["research"]["review"]
        if state["limits"].get("planning_strategy"):
            facts = state["research"]["facts"]
            requirements = state["research"]["requirements"]
            draft = None
            if facts:
                try:
                    draft = generate(state, "multi_write", controlled.FactDraft, controlled.WRITE_INSTRUCTION,
                                     {"question": state["question"], "scope": state["scope"],
                                      "requirements": requirements, "gaps": review["gaps"],
                                      "facts": [{k: fact[k] for k in ("id", "statement", "dimension", "entity",
                                                                     "qualification", "version", "source_id", "priority")
                                                 if k in fact and (fact[k] or k in ("dimension", "entity"))}
                                                for fact in facts]},
                                     keep_calls=(max(1, min(5, state["limits"]["max_model_calls"] - 5))
                                                 if getattr(model, "prepare_multi", None) else 1))
                except (ModelCallBudgetExceeded, TimeoutError, ContextBudgetExceeded,
                        ModelContractError, ProviderFailure):
                    pass  # Retain extracted facts, with incomplete quality, and still run the validator.
            report = controlled.report_from_facts(draft, facts, requirements["dimensions"],
                                                  requirements["entities"], review["gaps"], review["sufficient"])
            return {"report": render_enterprise(report, state["sources"], review["gaps"],
                                                state["question"], state["scope"]),
                    "trace": append(state, "write"),
                    "research": {**state["research"], "report": report.model_dump(),
                                 "writer_used_extractive_fallback": draft is None}}
        quality = bool(state["limits"].get("evidence_quality"))
        sources = evidence_payload(state["sources"]) if quality else model_sources(state["sources"], 700)
        try:
            report = generate(
                state, "multi_write", EnterpriseReport,
                "写中文企业技术选型报告。每项结论必须附原文摘录和匹配的来源ID。"
                "按候选、对比、适用条件、风险或建议分类。只有证据支持时才给建议。"
                "不得编造性能、费用或实验；sufficient为false时答复insufficient_evidence。"
                "整体不足时仍逐条保留有摘录支持的局部发现。只有没有任何可支持的发现才将claims留空。"
                "quote只能选用quote_options的完整字符串。优先呈现4条简短关键结论，每条text限一句。",
                {"question": state["question"], "scope": state["scope"],
                 "sufficient": review["sufficient"], "gaps": [g[:150] for g in review["gaps"][:6]],
                 "sources": sources}, keep_calls=int(quality),
            )
        except (ModelCallBudgetExceeded, TimeoutError, ContextBudgetExceeded, ProviderFailure) as exc:
            if isinstance(exc, ProviderFailure) and exc.code != "MODEL_OUTPUT_TRUNCATED":
                raise
            report = EnterpriseReport.model_validate({
                "title": "研究报告未形成获证结论", "answer_status": "insufficient_evidence",
                "claims": [],
                "limitations": ["报告生成达到预算、时间、上下文或输出长度上限，候选来源可在任务结果中查看。"],
            })
        markdown = render_enterprise(report, state["sources"], review["gaps"],
                                     state["question"], state["scope"])
        return {"report": markdown, "trace": append(state, "write"),
                "research": {**state["research"], "report": report.model_dump()}}

    def validate(state: MultiState) -> dict:
        research = state["research"]
        report = EnterpriseReport.model_validate(research["report"])
        reason = validate_structured_report(report, state["sources"], research["review"])
        if reason == "OK":
            ok, reason = validate_citations(state["report"], state["sources"])
            if reason == "MISSING_CITATIONS" and not report.claims and report.answer_status == "insufficient_evidence":
                ok, reason = True, "OK"
        else:
            ok = False
        results = {}
        if ok and state["limits"].get("evidence_quality"):
            from .grounding import (
                AUDIT_INSTRUCTIONS,
                BATCH_INSTRUCTIONS,
                RECONCILE_INSTRUCTIONS,
                GroundingAudit,
                check_report,
            )

            def audit_instruction(phase="legacy"):
                if phase == "reconcile":
                    return RECONCILE_INSTRUCTIONS
                instruction = AUDIT_INSTRUCTIONS
                if state["limits"].get("planning_strategy"):
                    instruction += (
                        "逐条核查 assignment_entity，若引用并不支持该对象的陈述则不得标记 supported。"
                        "比较所有获证结论，检查相同对象、版本及条件的冲突。gaps只收录原问题明确要求但仍未回答的核心项，"
                        "已明确给出适用边界的结论可以覆盖相应维度。推断性建议、新实测及未要求的集成细节不属于阻塞项。"
                    )
                return instruction + (BATCH_INSTRUCTIONS if phase == "claims" else "")

            prepare = getattr(model, "prepare_multi", None)
            def check(payload):
                return generate(state, "grounding", GroundingAudit,
                                audit_instruction("claims" if prepare else "legacy"), payload,
                                keep_calls=1 if prepare else 0)

            def reconcile(payload):
                return generate(state, "grounding_reconcile", GroundingAudit,
                                audit_instruction("reconcile"), payload)

            def preflight(payload, phase):
                return prepare(GroundingAudit, audit_instruction(phase), payload)[-1]

            requirements = research.get("requirements", {})
            original = report
            report, audit = check_report(report, state["sources"], state["question"], state["scope"],
                                         requirements.get("dimensions", requested_dimensions(state["scope"])), check,
                                         preflight=preflight if prepare else None, reconcile=reconcile,
                                         **({"facts": research["facts"], "required_entities": requirements["entities"]}
                                            if requirements else {}))
            sources = state["sources"]
            limits = state["limits"]
            if (requirements and prepare and not state.get("business_report") and audit["status"] == "completed"
                    and report.answer_status != "answered" and still_in_time(state)
                    and store.task(state["task_id"])["model_calls"] + 3 <= limits["max_model_calls"]):
                from .report_revision import INSTRUCTION, RepairDraft, revise

                def draft(payload, *, keep_calls):
                    return generate(state, "report_revision", RepairDraft, INSTRUCTION, payload, keep_calls=keep_calls)

                def lookup(queries):
                    options = store.retrieval_options(state["task_id"])
                    if getattr(tools, "cache", None):
                        options["_task_id"] = state["task_id"]
                    timeout = min(limits["step_timeout_seconds"],
                                  store.remaining_seconds(state["task_id"], limits["task_timeout_seconds"]))
                    return io.call(timeout, lambda _: tools.search(queries, limits["max_sources"], **options))

                def verify(candidate, evidence, additions):
                    verified, review = check_report(
                        candidate, evidence, state["question"], state["scope"], requirements["dimensions"],
                        check, preflight=preflight, reconcile=reconcile, facts=[*research["facts"], *additions],
                        required_entities=requirements["entities"], prior=audit["claims"])
                    if not research["review"]["sufficient"] or original.answer_status != "answered":
                        verified = verified.model_copy(update={"answer_status": "insufficient_evidence"})
                    return verified, review

                report, audit, sources, additions, ledger = revise(
                    state, original, report, audit, draft, lookup, verify,
                    allow_lookup=state.get("supplement_rounds", 0) < limits.get("max_supplement_rounds", 0))
                displaced = {s["source_id"] for s in ledger.get("displaced", [])}
                retained = [f for f in research["facts"] if f["source_id"] not in displaced]
                ledger["displaced_facts"] = [f for f in research["facts"] if f["source_id"] in displaced]
                research = {**research, "report_revision": ledger, "facts": [*retained, *additions]}
                results["sources"] = sources
                if ledger["queries"]:
                    results["supplement_rounds"] = state.get("supplement_rounds", 0) + 1
            research = {**research, "report": report.model_dump(), "grounding": audit}
            if requirements:
                research["facts"] = [{**fact, "support_status": audit["fact_verdicts"].get(
                    fact["id"], "not_selected_for_independent_support_check")} for fact in research["facts"]]
            revised = research.get("report_revision", {}).get("accepted")
            draft_limits = original.limitations if revised and original.answer_status != "answered" else ()
            results["report"] = render_enterprise(report, sources, research["review"]["gaps"],
                                                  state["question"], state["scope"],
                                                  draft_limits=draft_limits,
                                                  business=bool(research.get("business_source_ids")))
            if research.get("report_revision", {}).get("accepted"):
                reason = validate_structured_report(report, sources, research["review"])
                ok = reason == "OK"
                if ok:
                    ok, reason = validate_citations(results["report"], sources)
        quality = "insufficient" if not state["sources"] else (
            "full" if report.answer_status == "answered" else "partial"
        )
        if ok and state.get("business_report"):
            markdown = results.get("report", state["report"])
            if research.get("business_source_ids"):
                materials = [source for source in state["sources"]
                             if source["source_id"] in research["business_source_ids"]]
                allowed = set(research["business_source_ids"])
                recommendations = []
                try:
                    proposed = generate(state, "business_recommendations", business_report_sections.Recommendations,
                                        "提出至多三条具体的业务建议，用 source_id 标注支持建议的实际证据。"
                                        "action 只写行动和理由，不增加任何数字、财务估计或关于现状的断言。",
                                        {"question": state["question"], "sources": materials})
                    recommendations = [item for item in proposed.items if item.source_id in allowed
                                       and not any(character.isnumeric() for character in item.action)]
                except (ModelCallBudgetExceeded, TimeoutError, ContextBudgetExceeded,
                        ModelContractError, ProviderFailure):
                    pass
                research = {**research, "business_recommendations": [item.model_dump() for item in recommendations]}
                markdown += "\n\n" + business_report_sections.render_materials(materials, recommendations)
            results["report"] = markdown + "\n\n" + state["business_report"]
            ok, reason = validate_citations(results["report"], state["sources"])
            if research.get("business_quality") != "full" and quality == "full":
                quality = "partial"
        return {**results, "report_status": "completed" if ok else "failed",
                "trace": append(state, f"validate:{reason}"),
                "research": {**research, "quality": quality if ok else "invalid",
                             "citation_valid": ok, "validation_reason": reason}}

    builder = StateGraph(MultiState)
    for name, fn in (("supervisor", supervisor), ("dispatch", dispatch), ("worker", research),
                     ("collect", collect), ("recover", recover), ("review", review),
                     ("write", write), ("validate", validate)):
        builder.add_node(name, fn)
    entrypoints = ["supervisor"]
    builder.add_node("memory_retrieve", memory.retrieve if memory else lambda _: {})
    builder.add_node("memory_extract", memory.extract if memory else lambda _: {})
    if retail:
        from .retail_graph import install
        install(builder, retail, generate, retail_knowledge)
        entrypoints.append("retail_plan")
    if erp:
        from .erp_graph import erp_nodes

        plan_erp, send_erp, work_erp, report_erp = erp_nodes(erp, model, store, io, generate, call_model, share_erp)
        builder.add_node("erp_plan", plan_erp)
        builder.add_node("erp_worker", work_erp)
        builder.add_node("erp_report", report_erp)
        entrypoints.append("erp_plan")
        builder.add_conditional_edges("erp_plan", send_erp, ["erp_worker", "erp_report"])
        builder.add_edge("erp_worker", "erp_report")
        builder.add_conditional_edges("erp_report", lambda state: "supervisor" if state["limits"].get(
            "erp_with_documents") else finish(state), ["supervisor", "memory_extract", END])
    if sandbox:
        from .sandbox_graph import sandbox_nodes

        plan_table, analyze_table = sandbox_nodes(sandbox, store, generate, share_sandbox_plan)
        builder.add_node("sandbox_plan", plan_table)
        builder.add_node("sandbox_worker", analyze_table)
        builder.add_edge("sandbox_plan", "sandbox_worker")
        builder.add_edge("sandbox_worker", END)
        entrypoints.append("sandbox_plan")
    if analytics:
        from .analytics_graph import analytics_nodes

        plan, approval, dispatch_analytics, analyze, report_analytics = analytics_nodes(analytics, store, io, generate)
        builder.add_node("analytics_plan", plan)
        builder.add_node("analytics_approval", approval)
        builder.add_node("analytics_worker", analyze)
        builder.add_node("analytics_report", report_analytics)
        builder.add_conditional_edges("analytics_plan",
                                      lambda state: END if state.get("report_status") == "failed" else "analytics_approval",
                                      [END, "analytics_approval"])
        builder.add_conditional_edges("analytics_approval", dispatch_analytics, ["analytics_worker"])
        builder.add_edge("analytics_worker", "analytics_report")
        builder.add_edge("analytics_report", END)
        entrypoints.append("analytics_plan")

    def start(state):
        if retail and state["limits"].get("retail"):
            return "retail_plan"
        if analytics and (state["limits"].get("analytics_file") or state["limits"].get("analytics_erp")):
            return "analytics_plan"
        if sandbox and state["limits"].get("analysis_file"):
            return "sandbox_plan"
        if erp and state["limits"].get("use_erp"):
            return "erp_plan"
        return "supervisor"

    def finish(state):
        return "memory_extract" if memory and memory.enabled(state) and state.get("report_status") == "completed" else END

    builder.add_conditional_edges(START, lambda state: "memory_retrieve" if memory and memory.enabled(state) else start(state),
                                  ["memory_retrieve", *entrypoints])
    builder.add_conditional_edges("memory_retrieve", start, entrypoints)
    builder.add_edge("supervisor", "dispatch")
    builder.add_conditional_edges("dispatch", sends, ["worker"])
    builder.add_edge("worker", "collect")
    builder.add_conditional_edges("collect", after_collect, ["recover", "review"])
    builder.add_conditional_edges("recover", lambda state: "dispatch" if state["assignments"] else "review",
                                  ["dispatch", "review"])
    builder.add_conditional_edges("review", lambda state: "dispatch" if state["assignments"] else "write",
                                  ["dispatch", "write"])
    builder.add_edge("write", "validate")
    builder.add_conditional_edges("validate", finish, ["memory_extract", END])
    builder.add_edge("memory_extract", END)
    return builder.compile(checkpointer=checkpointer, interrupt_before=interrupt_before)
