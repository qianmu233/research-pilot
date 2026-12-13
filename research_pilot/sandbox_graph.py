"""Run the registered table-analysis tool from the durable supervisor graph."""
from __future__ import annotations

import hashlib
import json

from langgraph.types import interrupt

from .erp_graph import MODEL_FAILURES
from .sandbox_runner import SandboxError
from .schema import TableAnalysis


def render_table(data):
    lines = ["# 文件数据分析", "", f"- 原始行数：{data['raw_rows']}", f"- 清洗后行数：{data['rows']}",
             f"- 删除重复行：{data['duplicates_removed']}", "",
             "以下统计由注册的 Pandas 脚本计算。", ""]
    for title, key in (("缺失值", "missing_values"), ("描述性统计", "statistics"),
                       ("分类汇总", "grouped"), ("时间趋势", "trend")):
        if key in data:
            lines.extend([f"## {title}", "", "```json", json.dumps(data[key], ensure_ascii=False, indent=2), "```", ""])
    if data["warnings"]:
        lines.append("部分分析条件未满足：" + "、".join(data["warnings"]))
    return "\n".join(lines)


def sandbox_nodes(runner, store, generate, share_plan):
    def plan(state):
        limits = state["limits"]
        configured = TableAnalysis.model_validate(limits.get("analysis_plan", {}))
        errors = []
        if share_plan and limits.get("analysis_model_plan"):
            try:
                configured = generate(state, "sandbox_plan", TableAnalysis,
                                      "Choose optional exact column names ONLY from the request. Return null if unknown. "
                                      "Select day or month. The backend computes the statistics; never write code.",
                                      {"question": state["question"], "scope": state["scope"],
                                       "skill": state.get("research", {}).get("skill", {}).get("prompt")})
            except MODEL_FAILURES:
                errors.append("SANDBOX_MODEL_PLAN_FALLBACK")
        return {"table_plan": configured.model_dump(exclude_none=True), "trace": ["sandbox_supervisor"],
                "tool_errors": errors}

    def work(state):
        limits = state["limits"]
        task_id = state["task_id"]
        operation = hashlib.sha256(json.dumps([limits["analysis_file"], state["table_plan"]],
                                              sort_keys=True).encode()).hexdigest()
        attempt, outcome = store.begin_external(task_id, "sandbox", operation, "analyze_table", 2)
        if attempt:
            timeout = min(32, limits["step_timeout_seconds"], store.remaining_seconds(task_id, limits["task_timeout_seconds"]))
            try:
                outcome = (runner.execute(task_id, limits["analysis_file"], state["table_plan"], timeout=timeout)
                           if timeout >= 1 else {"status": "failed", "code": "SANDBOX_TIMEOUT"})
            except (OSError, SandboxError):
                outcome = {"status": "failed", "code": "SANDBOX_INPUT_UNAVAILABLE"}
            store.finish_external(attempt, outcome)
            if outcome.get("code") in {"SANDBOX_BUSY", "SANDBOX_DOCKER_UNAVAILABLE", "SANDBOX_CREATE_FAILED"}:
                uses = sum(event["kind"] == "sandbox" for event in store.external_events(task_id))
                if uses < 2:
                    # An explicit resume re-enters this node and uses the one remaining reservation.
                    interrupt({"code": outcome["code"], "retry": "resume", "remaining": 1})
        success = outcome["status"] == "completed"
        metadata = {key: outcome[key] for key in
                    ("status", "code", "elapsed_ms", "container_removed", "files", "input_sha256") if key in outcome}
        metadata["plan"] = state["table_plan"]
        warnings = outcome["statistics"]["warnings"] if success else [outcome["code"]]
        errors = state.get("tool_errors", []) + warnings
        return {"trace": [*state["trace"], "sandbox_worker", "sandbox_report"],
                "report_status": "completed" if success else "failed",
                "evidence_status": "unverified" if success else "no_evidence", "tool_errors": errors,
                "report": render_table(outcome["statistics"]) if success else "",
                "research": {**state["research"], "sandbox": metadata,
                             "quality": "partial" if success and errors else "full" if success else "insufficient"}}

    return plan, work
