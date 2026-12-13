"""One bounded repair pass over controlled reports with intact validation history."""

import re

from pydantic import Field, ValidationError

from .controlled import priority_sources
from .grounding import deterministic_issue, identity
from .evidence import merge_sources
from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure, contextual_quotes
from .multi_schema import Contract, EnterpriseReport
from .research_agent import new_queries
from .retrieval import overlap_score
from .schema import Detail
from .store import ModelCallBudgetExceeded

INSTRUCTION = (
    "根据原问题和失败原因局部修订报告。只使用 excerpts 中的精确 quote_ref。"
    "重点回答用户请求的功能关系。解释代码中的输入、操作、目标和输出，并保留适用条件。"
    "ordinal 必须是待修目标的编号，0 表示补足明确缺口。直接给出来源完整支持的一项事实。"
    "修订目标沿用原维度，不能解决另一处缺口时仍要单独修订可以支持的声明。禁止把主题相关性或仅有函数名当作直接支持。"
    "若原声明离题，请替换成同一研究维度内直接解答原问题的具体事实，例如执行所需的输入、注册方式或分支条件。"
    "只提交有直接证据的 statement，uncertainty 固定留空。没有任何可用证据才返回空 edits。"
    "无充分原文时可给一条同范围技术文档检索词 followup_query，否则留空。"
)


class Edit(Contract):
    ordinal: int = Field(ge=0, le=8)
    quote_ref: str = Field(max_length=12)
    statement: Detail
    qualification: str = Field(default="", max_length=180)
    uncertainty: str = Field(default="", max_length=180)


class RepairDraft(Contract):
    edits: list[Edit] = Field(max_length=2)
    followup_query: str = Field(default="", max_length=200)


def failure_kind(claim, has_precise_evidence):
    code = claim.get("reason", "")
    if claim["verdict"] == "pending":
        return "verification_incomplete"
    if code.startswith(("UNKNOWN_", "QUOTE_", "SOURCE_")):
        return "citation_error"
    if claim["verdict"] in {"unsupported", "conflict"}:
        return "inference_or_conflict"
    return "insufficient_extraction" if has_precise_evidence else "insufficient_evidence"


def targets_for(audit, requirements, precise):
    failed = [row for row in audit["claims"] if row["verdict"] != "supported"]
    missing = [d for d in requirements["dimensions"] if d not in audit.get("covered_dimensions", [])]
    result = []
    for row in failed[:2]:
        dimension = row.get("assignment_dimension") or (missing or requirements["dimensions"] or [""])[0]
        result.append({"ordinal": row["ordinal"], "dimension": dimension,
                       "claim": row["text"], "reason": row["reason"][:160],
                       "kind": failure_kind(row, precise)})
    if len(audit["claims"]) < 8 and len(result) < 2 and (
        missing or (audit.get("gaps") and not failed)
    ):
        result.append({"ordinal": 0, "dimension": (missing or requirements["dimensions"] or [""])[0],
                       "kind": "insufficient_extraction" if precise else "insufficient_evidence"})
    return result


def repair_payload(state, audit, targets, sources):
    question = state["question"]
    priority = {s["source_id"] for s in priority_sources(question, sources)}
    word_pattern = r"[A-Za-z_][A-Za-z_0-9]+"
    tokens = set(re.findall(word_pattern, question.casefold()))
    ranked = sorted(sources, key=lambda s: (
        s["source_id"] not in priority,
        -overlap_score(question, s["excerpt"]),
    ))
    rows, references = [], {}
    for source in ranked[:6]:
        passages = sorted(contextual_quotes(source["excerpt"]),
                          key=lambda p: -len(tokens.intersection(re.findall(word_pattern, p.casefold()))))
        for quote in passages[:1]:
            sid = source["source_id"]
            ref = f"P{len(rows)+1}"
            rows.append({"quote_ref": ref, "source": sid, "excerpt": quote})
            references[ref] = source, quote
    return {"question": question, "scope": state["scope"], "targets": targets,
            "gaps": audit.get("gaps", [])[:3], "excerpts": rows}, references


def apply_edits(report, audit, targets, edits, refs, requirements):
    eligible = {t["ordinal"]: t for t in targets}
    claims = list(report.model_dump()["claims"])
    allowed = set(requirements["dimensions"])
    metadata, changes, modified = [], [], set()
    for edit in edits:
        if (edit.ordinal not in eligible or edit.ordinal in modified or eligible[edit.ordinal]["dimension"] not in allowed
                or edit.quote_ref not in refs or edit.uncertainty.strip()):
            continue
        source, quote = refs[edit.quote_ref]
        old = claims[edit.ordinal - 1] if edit.ordinal else None
        claim = {"text": edit.statement, "quote": quote, "source_id": source["source_id"],
                 "section": old["section"] if old else "comparison"}
        if claim == old or deterministic_issue(claim, source) or quote not in source["excerpt"]:
            continue
        if any(existing["text"] == claim["text"] and existing["quote"] == quote for existing in claims):
            continue
        if old:
            claims[edit.ordinal - 1] = claim
        elif len(claims) < 8:
            claims.append(claim)
        else:
            continue
        modified.add(edit.ordinal)
        entity = requirements["entities"]
        previous = audit["claims"][edit.ordinal - 1] if old else {}
        metadata.append({"id": identity(claim, source), "statement": edit.statement, "quote": quote,
                         "source_id": source["source_id"], "locator": source["locator"],
                         "entity": previous.get("assignment_entity") or (entity[0] if len(entity) == 1 else ""),
                         "dimension": eligible[edit.ordinal]["dimension"], "qualification": edit.qualification,
                         "uncertainty": edit.uncertainty, "answers_requirement": None})
        changes.append({"ordinal": edit.ordinal, "before": old, "after": claim,
                        "kind": eligible[edit.ordinal]["kind"]})
    if not changes:
        return None, [], []
    # An answered draft is a hypothesis. The unchanged Validator still checks
    # every required dimension, entity and claim, including cross-claim consistency.
    candidate = report
    return EnterpriseReport.model_validate({**candidate.model_dump(), "claims": claims,
                                           "answer_status": "answered"}), metadata, changes


def revise(state, original, grounded, audit, make_draft, search, verify, *, allow_lookup):
    research = state["research"]
    requirements = research["requirements"]
    existing = state["sources"]
    sources = list(existing)
    targets = targets_for(audit, requirements, bool(research.get("priority_evidence")))
    if not targets and len(audit["claims"]) < 8 and research["review"]["gaps"]:
        targets = [{"ordinal": 0, "dimension": requirements["dimensions"][0], "kind": "insufficient_extraction"}]
    ledger = {"attempted": bool(targets), "accepted": False, "targets": targets, "queries": [], "changes": [],
              "before": audit, "status": "no_repairable_target"}
    if not targets:
        return grounded, audit, existing, [], ledger
    handled = (ContextBudgetExceeded, ModelContractError, ProviderFailure, ModelCallBudgetExceeded, TimeoutError, ValidationError)
    def supplement(query):
        if not allow_lookup or not query or ledger["queries"]:
            return []
        histories = [row for result in state["results"].values() for row in result["rounds"]]
        fresh = new_queries([query], histories)
        if not fresh:
            return []
        protected = {row["source_id"] for row in audit["claims"]}
        protected.update(row["source_id"] for row in research.get("priority_evidence", []))
        free = [i for i, s in enumerate(existing) if s["source_id"] not in protected]
        limit = state["limits"]["max_sources"]
        if not free and len(existing) >= limit:
            return []
        ledger["queries"] = fresh
        found, errors = search(fresh)
        ledger["lookup_errors"] = errors
        ranked = [*priority_sources(state["question"], found), *found]
        additions = merge_sources(existing, ranked, len(existing) + 2)[len(existing):]
        for source in additions:
            if len(sources) < limit:
                sources[:] = merge_sources(sources, [source], len(sources) + 1)
            elif free:
                index = free.pop()
                sources[index] = {**source, "source_id": sources[index]["source_id"]}
        new = [s for s in sources if s not in existing]
        ledger["lookup_sources"] = new
        return new

    try:
        # A definition and a call site can be in separate chunks. Look for
        # co-occurrence before proposing a repair from unrelated definitions.
        symbols = list(dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", state["question"])))[:8]
        entities = {e.casefold() for e in requirements["entities"]}
        terms = [w for w in symbols if w.casefold() not in entities]
        if allow_lookup and len(terms) >= 3 and any(re.search("[a-z][A-Z]|_", w) for w in terms):
            if not any(sum(w in src["excerpt"] for w in terms) >= 3 for src in sources):
                supplement(" ".join(symbols)[:200])
        payload, refs = repair_payload(state, audit, targets, sources)
        draft = make_draft(payload, keep_calls=2)
        ledger["proposals"] = [draft.model_dump()]
        candidate, facts, changes = apply_edits(original, audit, targets, draft.edits, refs, requirements)
        if candidate is None:
            new = supplement(draft.followup_query)
            if new:
                payload, refs = repair_payload(state, audit, targets, new)
                draft = make_draft(payload, keep_calls=2)
                ledger["proposals"].append(draft.model_dump())
                candidate, facts, changes = apply_edits(original, audit, targets, draft.edits, refs, requirements)
        ledger["changes"] = changes
        if candidate is None:
            ledger["status"] = "evidence_gap"
            return grounded, audit, existing, [], ledger
        edited, new_audit = verify(candidate, sources, facts)
    except handled as exc:
        ledger["status"] = getattr(exc, "code", type(exc).__name__)
        return grounded, audit, existing, [], ledger
    old_supported = {c["claim_id"] for c in audit["claims"] if c["verdict"] == "supported"}
    new_supported = {c["claim_id"] for c in new_audit["claims"] if c["verdict"] == "supported"}
    gain = (edited.answer_status == "answered" or old_supported < new_supported
            or set(audit.get("covered_dimensions", [])) < set(new_audit.get("covered_dimensions", [])))
    ledger["after"] = new_audit
    ledger["accepted"] = gain and old_supported <= new_supported and new_audit["status"] == "completed"
    ledger["status"] = "accepted" if ledger["accepted"] else "no_verified_gain"
    if ledger["accepted"]:
        ledger["displaced"] = [s for s in existing if s not in sources]
        return edited, new_audit, sources, facts, ledger
    return grounded, audit, existing, [], ledger
