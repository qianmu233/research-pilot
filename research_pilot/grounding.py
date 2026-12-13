"""Claim-level evidence checks for the public research quality profile."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .schema import Detail, Label

WRITE_INSTRUCTIONS = (
    "用中文写企业调研报告。逐个覆盖 scope 中的研究维度；每条结论只绑定一段可支持其全部事实的原文。"
    "选 quote_ref 后把事实写成完整中文陈述，保留产品、前提、版本、数值和适用范围。"
    "代码示例可支持接口和参数的事实。标题、关键词和命令名称不能单独作为结论。"
    "按证据比较和限定适用条件，禁止将待测项目写成通用性能或 SLA。"
    "资料未检到时描述尚缺什么；禁止从未检到推论产品没有能力。"
    "有证据缺口时保留相关且得到支持的局部发现，并把未回答维度写入 limitations。"
    "sufficient 为 false 时返回 insufficient_evidence。最多八条必要结论，优先覆盖不同维度和对象。"
)

AUDIT_INSTRUCTIONS = (
    "逐条核对编号结论和该条的原文摘录、上下文、版本。判断对用户问题是否相关及证据能否支持整条结论。"
    "逐项将结论标为 supported、related、unsupported 或 conflict，给出简短理由和已覆盖的要求维度。"
    "supported 要能从引用直接得出该事实，保留限定条件。"
    "related 表示有相关事实但没有支撑该结论。conflict 表示原文对同一版本和条件给出相反信息。"
    "不得把不同版本、环境或候选差异判为矛盾，也不要把标题、选项名、抽象名词当完整事实。"
    "使用合适的中英翻译和同义表达，避免依赖字面语言匹配。每条必须覆盖其 ordinal；缺口只列用户要求。"
)


class ClaimVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ordinal: int = Field(ge=1, le=8)
    verdict: Literal["supported", "related", "unsupported", "conflict"]
    reason: Detail
    dimensions: list[Label] = Field(max_length=8)


class GroundingAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdicts: list[ClaimVerdict] = Field(max_length=8)
    gaps: list[Detail] = Field(max_length=8)


QUANTITY = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s*(?:ms\b|s\b|%|Gi?B\b|Mi?B\b|TPS\b|QPS\b|秒|毫秒)",
    re.IGNORECASE,
)


def deterministic_issue(claim: dict, source: dict) -> str | None:
    if len(re.findall(r"\w+", claim["text"])) < 2 and len(claim["text"].strip()) < 12:
        return "CLAIM_FRAGMENT"
    if len(claim["quote"].strip()) < 18:
        return "QUOTE_TOO_SHORT_FOR_CLAIM"
    def normalized(text):
        return re.sub(r"\s+", "", text).casefold()

    exact_quantities = {normalized(m[0]) for m in QUANTITY.finditer(source["excerpt"])}
    if {normalized(m[0]) for m in QUANTITY.finditer(claim["text"])} - exact_quantities:
        return "QUANTITY_MISSING_FROM_CITED_PASSAGE"
    return None


def identity(claim, source):
    import hashlib
    import json
    key = [claim["text"], claim["source_id"], claim["quote"], source.get("locator"),
           source.get("excerpt"), source.get("provenance")]
    return hashlib.sha256(json.dumps(key, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def check_report(report, sources, question, scope, dimensions, check, *, facts=None, required_entities=(),
                 preflight=None, reconcile=None, prior=()):
    """Keep proposed claims in the audit ledger and publish claims with supported evidence."""
    proposed = report.model_dump()
    by_id = {s["source_id"]: s for s in sources}
    items, issues = [], {}
    bindings = {(fact["statement"], fact["source_id"], fact["quote"]): fact for fact in facts or []}
    mapped = {}
    for number, claim in enumerate(proposed["claims"], 1):
        source = by_id[claim["source_id"]]
        fact = bindings.get((claim["text"], claim["source_id"], claim["quote"]))
        if fact:
            mapped[number] = fact
        issue = deterministic_issue(claim, source)
        if issue:
            issues[number] = {"verdict": "unsupported", "reason": issue, "dimensions": [],
                              "method": "deterministic"}
        else:
            info = source.get("provenance") or {}
            items.append({"ordinal": number, "claim": claim["text"], "quote": claim["quote"],
                          "context": source["excerpt"], "title": source["title"],
                          "version": info.get("version"), "heading": info.get("heading"),
                          "source_id": claim["source_id"], "locator": source.get("locator"),
                          **({"assignment_entity": fact["entity"], "assignment_dimension": fact["dimension"],
                              "qualification": fact["qualification"]}
                             if fact else {})})
    gaps = []
    batches = []
    audit_status = "not_needed"
    if items and preflight is not None:
        base = {"question": question, "scope": scope, "dimensions": dimensions,
                **({"required_entities": required_entities} if facts is not None else {})}
        verified = {row["claim_id"]: row for row in prior if row["verdict"] == "supported"}
        changed, unchanged = [], []
        for item in items:
            n = item["ordinal"]
            previous = verified.get(identity(proposed["claims"][n - 1], by_id[item["source_id"]]))
            if previous and all(previous.get(k) == item.get(k) for k in
                                ("assignment_entity", "assignment_dimension", "qualification")):
                issues[n] = {k: previous[k] for k in ("verdict", "reason", "dimensions")}
                issues[n]["method"] = "unchanged_verified_claim"
                unchanged.append(item)
            else:
                changed.append(item)
        audit_status, gaps, batches = check_batches(base, changed, issues, check, preflight, reconcile, unchanged)
    elif items:
        from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure
        from .store import ModelCallBudgetExceeded

        try:
            result = check({"question": question, "scope": scope, "dimensions": dimensions,
                            "items": items, **({"required_entities": required_entities} if facts is not None else {})})
            verdicts = {row.ordinal: row for row in result.verdicts}
            requested = {item["ordinal"] for item in items}
            if requested != set(verdicts) or len(result.verdicts) != len(verdicts):
                raise ModelContractError("INCOMPLETE_GROUNDING_AUDIT")
            for num, row in verdicts.items():
                details = row.model_dump(exclude={"ordinal"})
                details["dimensions"] = [d for d in details["dimensions"] if d in dimensions]
                issues[num] = {**details, "method": "model_assisted"}
            gaps.extend(result.gaps)
            audit_status = "completed"
        except (ModelCallBudgetExceeded, ContextBudgetExceeded, ModelContractError,
                ProviderFailure, TimeoutError, ValidationError) as exc:
            audit_status = getattr(exc, "code", type(exc).__name__)
            for item in items:
                issues[item["ordinal"]] = {"verdict": "pending", "reason": audit_status,
                                           "dimensions": [], "method": "unreviewed"}
            gaps.append("引用可定位，结论的证据支持性仍待核对。")
    supported = [claim for number, claim in enumerate(proposed["claims"], 1)
                 if issues[number]["verdict"] == "supported"]
    covered = {d for row in issues.values() if row["verdict"] == "supported" for d in row["dimensions"]}
    missing = [d for d in dimensions if d not in covered]
    if missing:
        gaps.append("报告中缺少获证维度：" + "、".join(missing))
    covered_entities = {fact["entity"] for n, fact in mapped.items()
                        if issues[n]["verdict"] == "supported" and fact["entity"]}
    missing_entities = [entity for entity in required_entities if entity not in covered_entities]
    if missing_entities:
        gaps.append("报告中缺少获证对象：" + "、".join(missing_entities))
    if len(supported) != len(proposed["claims"]):
        gaps.append(f"{len(proposed['claims']) - len(supported)} 条候选结论待核对，详见引用支持性清单。")
    if not supported or gaps:
        proposed["answer_status"] = "insufficient_evidence"
    proposed["limitations"] = list(dict.fromkeys(gaps + proposed["limitations"]))[:5]
    audit = {"status": audit_status, "required_dimensions": dimensions, "covered_dimensions": sorted(covered),
             "gaps": gaps, "claims": [{"ordinal": n, **claim, **issues[n],
                                      "claim_id": identity(claim, by_id[claim["source_id"]]),
                                      "assignment_dimension": mapped.get(n, {}).get("dimension"),
                                      "assignment_entity": mapped.get(n, {}).get("entity"),
                                      "qualification": mapped.get(n, {}).get("qualification"),
                                      "uncertainty": mapped.get(n, {}).get("uncertainty", ""),
                                      "answers_requirement": mapped.get(n, {}).get("answers_requirement")}
                                     for n, claim in enumerate(proposed["claims"], 1)],
             "human_review": "pending"}
    if preflight is not None:
        audit["batches"] = batches
        for claim in audit["claims"]:
            claim["locator"] = by_id[claim["source_id"]].get("locator")
    if facts is not None:
        audit.update(required_entities=list(required_entities), covered_entities=sorted(covered_entities),
                     fact_verdicts={fact["id"]: issues[n]["verdict"] for n, fact in mapped.items()})
    proposed["claims"] = supported
    return type(report).model_validate(proposed), audit

BATCH_INSTRUCTIONS = (
    "evidence 按 source_id 索引。quote 是逐字摘录；如 context 缺省，摘录就是该来源完整上下文。"
    "按 ordinal 返回逐条判断和不确定性理由。gaps 只记录当前批次证据存在的可核问题。"
)

RECONCILE_INSTRUCTIONS = (
    "各项均已逐条核过原文。比较所有 items，检查同一对象、版本及条件下的冲突，"
    "再结合已确认的维度核对原问题是否仍有必要缺口。按给定版本和限定条件判断。"
    "只能维持 supported 或指出 conflict、related、unsupported。逐一返回全部 ordinal。"
    "gaps 只列阻塞原任务的问题。不同版本、条件、方案及未要求的细节不构成冲突或缺口。"
)


def batch_payload(base, items):
    evidence = {
        item["source_id"]: {k: item[k] for k in ("context", "title", "version", "heading", "locator")
                            if item.get(k) is not None}
        for item in items
    }
    rows = [{k: item[k] for k in ("ordinal", "claim", "quote", "source_id",
                                  "assignment_entity", "assignment_dimension", "qualification")
             if k in item} for item in items]
    for source_id, entry in evidence.items():
        if all(row["quote"] == entry.get("context") for row in rows if row["source_id"] == source_id):
            entry.pop("context", None)
    return {**base, "items": rows, "evidence": evidence}


def check_batches(base, items, issues, check, preflight, reconcile, unchanged=()):
    from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure
    from .store import ModelCallBudgetExceeded

    recoverable = (ModelCallBudgetExceeded, ContextBudgetExceeded, ModelContractError,
                   ProviderFailure, TimeoutError, ValidationError)
    ledger, gaps = [], []

    def pending(ordinals, reason):
        for number in ordinals:
            issues[number] = {"verdict": "pending", "reason": reason,
                              "dimensions": [], "method": "unreviewed"}

    def call(payload, ordinals, operation, phase):
        row = {"phase": phase, "ordinals": ordinals, "status": "pending", "attempted": False}
        ledger.append(row)
        try:
            row["budget"] = preflight(payload, phase)
            row["attempted"] = True
            response = operation(payload)
            verdicts = {verdict.ordinal: verdict for verdict in response.verdicts}
            if set(verdicts) != set(ordinals) or len(response.verdicts) != len(ordinals):
                row["status"] = "INCOMPLETE_GROUNDING_AUDIT"
                return None
            row["status"] = "completed"
            return verdicts, response.gaps
        except recoverable as exc:
            row["status"] = getattr(exc, "code", type(exc).__name__)
            if isinstance(exc, ContextBudgetExceeded):
                row["budget"] = getattr(exc, "usage", {}).get("context", row.get("budget"))
            return None

    def validate_batch(rows):
        ordinals = [row["ordinal"] for row in rows]
        response = call(batch_payload(base, rows), ordinals, check, "claims")
        if not response:
            last = ledger[-1]
            if not last["attempted"] and last["status"] == "ContextBudgetExceeded" and len(rows) > 1:
                last["status"] = "split"
                pivot = len(rows) // 2
                validate_batch(rows[:pivot])
                validate_batch(rows[pivot:])
                return
            pending(ordinals, last["status"])
            return
        verdicts, local_gaps = response
        for number, row in verdicts.items():
            details = row.model_dump(exclude={"ordinal"})
            details["dimensions"] = [d for d in details["dimensions"] if d in base["dimensions"]]
            issues[number] = {**details, "method": "model_assisted"}
        ledger[-1]["gaps"] = local_gaps

    # Bound the normal path to two validation calls. Only split oversized batches
    # before reserving an API call. Every claim keeps its original ordinal.
    for start in range(0, len(items), 4):
        validate_batch(items[start:start + 4])
    completed = [row for row in ledger if row["status"] == "completed"]
    all_checked = all(issues[row["ordinal"]]["verdict"] != "pending" for row in items)
    if len(completed) == 1 and all_checked and not unchanged:
        gaps.extend(completed[0]["gaps"])
    elif len(completed) > 1 or unchanged:
        relevant = [item for item in [*items, *unchanged] if issues[item["ordinal"]]["verdict"] == "supported"]
        if relevant:
            # Each batch already judged the claim against its full evidence. The
            # report-wide pass only compares supported claims, their scope and coverage.
            rows = [{k: item[k] for k in ("ordinal", "claim", "source_id", "version",
                                           "assignment_entity", "qualification") if item.get(k)}
                    | {"checked_dimensions": issues[item["ordinal"]]["dimensions"]} for item in relevant]
            payload = {**base, "items": rows}
            ordinals = [item["ordinal"] for item in rows]
            response = call(payload, ordinals, reconcile, "reconcile")
            if response:
                verdicts, global_gaps = response
                for number, row in verdicts.items():
                    if row.verdict != "supported":
                        issues[number] = {"verdict": row.verdict, "reason": row.reason,
                                          "dimensions": [], "method": "cross_batch_review"}
                gaps.extend(global_gaps)
            else:
                pending(ordinals, ledger[-1]["status"])
                all_checked = False
    if not all_checked:
        gaps.append("引用可定位，部分结论的证据支持性或跨批次一致性仍待核对。")
    return ("completed" if all_checked else "partial"), gaps, ledger
