"""Task requirements and source-backed facts for the controlled multi-agent strategy."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from itertools import zip_longest
from typing import Literal

from pydantic import Field

from .evidence import merge_sources
from .grounding import deterministic_issue
from .local_llm import evidence_payload, source_passages
from .multi_schema import Contract, EnterpriseReport, SupervisorPlan
from .research_agent import new_queries
from .schema import Detail, Label, Query

TEMPLATES = {
    "selection": {"候选及能力": "capabilities features", "适用条件": "requirements constraints",
                  "限制与取舍": "limitations tradeoffs"},
    "mechanism": {"运行机制": "design behavior", "适用条件": "configuration requirements",
                  "边界及异常": "limitations failure behavior"},
    "deployment": {"部署先决条件": "deployment requirements", "配置与验证": "configuration verification",
                   "运行与恢复": "operations recovery"},
    "incident": {"故障表征": "symptoms failure", "诊断与边界": "troubleshooting diagnostics",
                 "恢复与验证": "recovery verification"},
}

PLAN_INSTRUCTION = (
    "选择通用任务类别，按照用户给出的维度逐一提出可检索方向。每条填写 dimension、entity、query、alternate。"
    "dimension 使用 required_dimensions 的原文，可以附少量必要细化。给定 required_entities 时覆盖全部对象，"
    "entity 只能是给定对象或空字符串。依问题分配对象与维度，须逐对象比较各维度时才展开相应组合。"
    "query 用一项独立可验证机制的官方文档检索词，保留产品名，优先简短英文术语和准确参数名，不拼接多个问题。"
    "alternate 为指向同一项的不同文档词组，留待定向补查；无有效备选时用空字符串。最多八条。"
)

EXTRACT_INSTRUCTION = (
    "从给定 passage 逐项提取可直接查证的事实，尤其是能够回答 assignments 的机制、适用前提和限制。"
    "facts 每条填 cell_id、quote_ref、statement、qualification。只使用给定 cell_id 与 quote_ref，"
    "statement 为一句简洁中文陈述且指明对象，连同版本及条件一起保留。qualification 填已知适用条件，"
    "没有额外适用条件时用空字符串。最多六条，每个分配项优先取至少一条原文直接支持的事实。"
    "代码需说明实际输入如何经操作映射到目标及其输出。无法确认填 uncertainty，仅主题相关填 answers_requirement=false。"
    "标题、索引、待验证推断、其他产品材料不可充当该分配项的事实。"
)

WRITE_INSTRUCTION = (
    "从已抽取 facts 中选用 fact_id 并分配到 section，以回答原问题。先覆盖全部重要维度，再补充相互独立的事实。"
    "不要另外生成事实正文。limitations 只列用户明确要求而材料未解决的事项，默认可空。"
    "只有证据覆盖了请求的必要结论才将 answer_status 填 answered。最多八条 picks。"
)


class PlanCell(Contract):
    dimension: Label
    entity: str = Field(max_length=100)
    query: Query
    alternate: str = Field(max_length=200)


class ControlledPlan(Contract):
    template: Literal["selection", "mechanism", "deployment", "incident"]
    cells: list[PlanCell] = Field(max_length=8)


class ExtractedFact(Contract):
    cell_id: str = Field(max_length=12)
    quote_ref: str = Field(max_length=18)
    statement: Detail
    qualification: str = Field(max_length=180)
    uncertainty: str = Field(default="", max_length=160)
    answers_requirement: bool = True


class FactExtraction(Contract):
    facts: list[ExtractedFact] = Field(max_length=6)


class FactPick(Contract):
    fact_id: str = Field(max_length=20)
    section: Literal["candidates", "comparison", "fit", "risks", "recommendation"]


class FactDraft(Contract):
    title: Label
    answer_status: Literal["answered", "insufficient_evidence"]
    picks: list[FactPick] = Field(max_length=8)
    limitations: list[Detail] = Field(max_length=5)


def task_template(question):
    for name, markers in (("selection", ("比较", "对比", "选型", "compare", "versus", " vs ")),
                          ("incident", ("排障", "故障分析", "排查", "troubleshoot")),
                          ("deployment", ("部署", "上线", "滚动更新", "deploy"))):
        if any(marker in question.casefold() for marker in markers):
            return name
    return "mechanism"


def plan_work(question, scope, dimensions, projects, limit, model_plan=None):
    template = model_plan.template if model_plan else task_template(question)
    required = list(dimensions) or list(TEMPLATES[template])
    entities = list(projects)[:8]
    focus = " ".join(entities) if entities else question[:92]
    proposed = [cell.model_dump() for cell in model_plan.cells] if model_plan else []
    entity_names = {entity.casefold(): entity for entity in entities}
    grouped = defaultdict(list)
    seen_pairs, seen_queries = set(), []

    def add(dimension, entity, query, alternate=""):
        key = (dimension, entity)
        if key in seen_pairs or len(seen_pairs) >= 12:
            return
        if entity and entity.casefold() not in query.casefold():
            query = f"{entity} {query}"[:300]
        if not new_queries([query], [{"queries": seen_queries}]):
            query = f"{query[:195]} {dimension}"[:300]
        if not new_queries([query], [{"queries": seen_queries}]):
            return
        seen_pairs.add(key)
        seen_queries.append(query)
        group = entity if len(entities) > 1 and entity else dimension
        grouped[group].append({"id": f"R{len(seen_pairs)}", "dimension": dimension,
                               "entity": entity, "query": query, "alternate": alternate})

    # Keep the requested rows first so a verbose planner cannot exhaust the row budget.
    for dimension in required:
        choices = [c for c in proposed if c["dimension"] == dimension]
        if choices:
            row = choices[0]
            add(dimension, entity_names.get(row["entity"].casefold(), ""), row["query"], row["alternate"])
        else:
            entity = entities[0] if len(entities) == 1 else ""
            keyword = TEMPLATES[template].get(dimension, dimension)
            add(dimension, entity, f"{focus} {keyword}"[:300])
    for entity in entities:
        if any(e == entity for _, e in seen_pairs):
            continue
        chosen = next((c for c in proposed if c["entity"].casefold() == entity.casefold()), None)
        if chosen:
            add(chosen["dimension"], entity, chosen["query"], chosen["alternate"])
        else:
            dimension = required[entities.index(entity) % len(required)]
            add(dimension, entity, f"{entity} {TEMPLATES[template].get(dimension, dimension)}")
    for row in proposed:
        add(row["dimension"], entity_names.get(row["entity"].casefold(), ""), row["query"], row["alternate"])

    # A translated plan can lose literal API names. Anchor one existing
    # mechanism query on omitted user symbols without adding another worker.
    symbols = list(dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_]+", question)))
    if template == "mechanism" and len(entities) <= 1 and grouped:
        primary = next(iter(grouped.values()))[0]
        missing = [w for w in symbols if ("_" in w or re.search("[a-z][A-Z]", w))
                   and w.casefold() not in primary["query"].casefold()]
        if missing:
            primary["query"] = (" ".join(missing[:3])[:100] + " " + primary["query"])[:300]
    groups = list(grouped.items())
    if len(groups) > limit:
        groups = [*groups[:limit - 1], ("其他请求维度", [cell for _, group in groups[limit - 1:] for cell in group])]
    subtasks, details = [], []
    for objective, cells in groups:
        subtasks.append({"objective": objective, "scope": (scope or question)[:300],
                         "dimensions": list(dict.fromkeys(c["dimension"] for c in cells))[:8],
                         "constraints": [], "queries": [c["query"] for c in cells[:2]]})
        details.append(cells)
    return SupervisorPlan.model_validate({"subtasks": subtasks}), details, {
        "template": template, "dimensions": required, "entities": entities,
    }


def retain_worker_candidates(previous, pools, facts, limit, *, priority=()):
    # The source and exact quotation of already extracted facts survive subsequent rounds.
    used = {(fact["locator"], fact["quote"]) for fact in facts}
    pinned = [source for source in previous if any(
        locator == source["locator"] and quote in source["excerpt"] for locator, quote in used)]
    interleaved = [source for batch in zip_longest(*pools) for source in batch if source is not None]
    return merge_sources([], [*pinned, *priority, *interleaved, *previous], limit)


def extraction_payload(spec, sources, cells, candidates):
    passages, refs = source_passages(evidence_payload(sources), contextual=True)
    keys = {s["source_id"]: s.get("chunk_id") or s["locator"] for s in sources}
    flattened, references = [], {}
    for source in passages:
        for original, excerpt in source["passages"].items():
            ref = f"P{len(flattened) + 1}"
            references[ref] = refs[original]
            sid = refs[original][0]
            flattened.append({"quote_ref": ref, "excerpt": excerpt, "title": source["title"],
                              "version": source.get("version"), "heading": source.get("heading"),
                              "cell_ids": [c["id"] for c in cells if keys[sid] in candidates.get(c["id"], [])]})
    assignments = [{"cell_id": c["id"], "entity": c["entity"], "dimension": c["dimension"]} for c in cells]
    return {"objective": spec["objective"], "scope": spec["scope"], "assignments": assignments,
            "sources": [row for row in flattened if row["cell_ids"]]}, references


def extract_facts(result, refs, cells, sources, seen_by_cell):
    by_cell = {c["id"]: c for c in cells}
    by_source = {s["source_id"]: s for s in sources}
    facts, rejected = [], []
    for raw in result.facts:
        cell, reference = by_cell.get(raw.cell_id), refs.get(raw.quote_ref)
        if not cell or not reference:
            rejected.append("UNKNOWN_CELL" if not cell else "UNKNOWN_PASSAGE")
            continue
        key, quote = reference
        source = by_source[key]
        identity = source.get("chunk_id") or source["locator"]
        if identity not in seen_by_cell.get(cell["id"], []):
            rejected.append("PASSAGE_OUTSIDE_ASSIGNED_QUERY")
            continue
        if deterministic_issue({"text": raw.statement, "quote": quote}, source):
            rejected.append("DETERMINISTIC_EVIDENCE_CHECK_FAILED")
            continue
        if not raw.answers_requirement or raw.uncertainty.strip():
            rejected.append("UNCERTAIN_OR_OFF_TARGET")
            continue
        statement_key = " ".join(raw.statement.casefold().split())
        fact_id = hashlib.sha256(f"{cell['id']}\n{identity}\n{quote}\n{statement_key}".encode()).hexdigest()[:16]
        facts.append({"id": fact_id, "claim_id": fact_id, "uncertainty": raw.uncertainty,
                      "answers_requirement": raw.answers_requirement, "cell_id": raw.cell_id, "dimension": cell["dimension"],
                      "entity": cell["entity"], "statement": raw.statement, "qualification": raw.qualification,
                      "document_id": source.get("document_id"), "chunk_id": source.get("chunk_id"),
                      "locator": source["locator"], "quote": quote,
                      "version": (source.get("provenance") or {}).get("version"),
                      "support_status": "source_checked_model_extracted"})
    return facts, rejected


def priority_sources(question, candidates):
    """Prefer retrieved passages matching multiple concrete identifiers from the request."""
    identifiers = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]+", question.casefold()))
    distinct = {(s["locator"], s["excerpt"]): s for s in candidates}
    terms = {key: identifiers & set(re.findall(r"[A-Za-z_][A-Za-z0-9_]+", s["excerpt"].casefold()))
             for key, s in distinct.items()}
    frequency = Counter(word for words in terms.values() for word in words)
    ranked = sorted(terms, key=lambda key: (-sum(1 / frequency[word] for word in sorted(terms[key])),
                                         -len(terms[key])))
    return [distinct[key] for key in ranked if len(terms[key]) >= 2][:1]


def collect_facts(specs, results, required, limit, *, priority=()):
    pools, sources = defaultdict(list), {}
    for spec in specs:
        result = results[spec["id"]]
        passages = {s.get("chunk_id") or s["locator"]: s for s in result["sources"]}
        for fact in result.get("facts", []):
            source = passages.get(fact["chunk_id"] or fact["locator"])
            if source and fact["quote"] in source["excerpt"]:
                sources[(source["locator"], source["excerpt"])] = source
                pools[fact["dimension"]].append((fact, source))
    priority_keys = {(s["locator"], s["excerpt"]) for s in priority}
    for pool in pools.values():
        pool.sort(key=lambda pair: (pair[1]["locator"], pair[1]["excerpt"]) not in priority_keys)
    ordered = [*required, *(d for d in pools if d not in required)]
    pairs = [item for batch in zip_longest(*(pools[d] for d in ordered)) for item in batch if item]
    # Preserve the leading source for each required dimension as well as
    # high-specificity retrieved candidates, even if extraction yielded no fact.
    anchors = [pools[d][0][1] for d in required if pools[d]]
    evidence = merge_sources([], [*anchors, *priority, *(source for _, source in pairs)], limit)
    by_identity = {(s["locator"], s["excerpt"]): s["source_id"] for s in evidence}
    facts = {}
    for fact, source in pairs:
        sid = by_identity.get((source["locator"], source["excerpt"]))
        key = (fact["dimension"], fact["entity"], " ".join(fact["statement"].casefold().split()))
        if sid:
            facts.setdefault(key, {**fact, "source_id": sid,
                                   "priority": (source["locator"], source["excerpt"]) in priority_keys})
    return evidence, list(facts.values())[:16]


def report_from_facts(draft, facts, dimensions, entities, gaps, enough):
    picks = {pick.fact_id: pick.section for pick in draft.picks} if draft else {}
    ordered = sorted(facts, key=lambda fact: fact["id"] not in picks)
    first = [next((f for f in ordered if f["dimension"] == dim), None) for dim in dimensions]
    first += [next((f for f in ordered if f["entity"] == entity), None) for entity in entities]
    selected = {}
    priority = [fact for fact in ordered if fact.get("priority")]
    chosen = [f for f in ordered if f["id"] in picks]
    for fact in [*first, *priority, *(chosen or ordered)]:
        if fact:
            key = (fact["statement"], fact["source_id"], fact["quote"])
            selected.setdefault(key, fact)
    claims = [{"section": picks.get(f["id"], "comparison"), "text": f["statement"],
               "source_id": f["source_id"], "quote": f["quote"]} for f in list(selected.values())[:8]]
    limitations = list(dict.fromkeys(gaps + (draft.limitations if draft else [])))[:5]
    return EnterpriseReport(title=draft.title if draft else "技术调研与证据汇总",
                            answer_status="answered" if (draft and draft.answer_status == "answered"
                                                         and enough and claims) else "insufficient_evidence",
                            limitations=limitations or ["本报告基于列出的来源、版本和适用条件。"], claims=claims)
