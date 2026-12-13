"""Business evidence nodes inside ResearchPilot's durable supervisor graph."""
from __future__ import annotations

import json

from langgraph.types import Send

from .erp_mcp import McpFailure, ReportOrder, mock_selection, render_business
from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure
from .store import ModelCallBudgetExceeded

MODEL_FAILURES = (ProviderFailure, ModelCallBudgetExceeded, ContextBudgetExceeded, ModelContractError, TimeoutError)


def erp_nodes(erp, model, store, io, generate, call_model, share_results):
    def bounded(state, operation):
        limits = state["limits"]
        timeout = min(limits["step_timeout_seconds"],
                      store.remaining_seconds(state["task_id"], limits["task_timeout_seconds"]))
        return io.call(timeout, lambda _: operation())

    def plan(state):
        errors, registry, selected = [], {}, []
        try:
            _, registry = bounded(state, erp.discover)
            if registry and hasattr(model, "select_erp_tools"):
                skill = state.get("research", {}).get("skill", {}).get("prompt")
                scope = state["scope"] + ("\n" + json.dumps({"skill": skill}, ensure_ascii=False) if skill else "")
                selected = call_model(state, "mcp_tool_selection", lambda timeout: model.select_erp_tools(
                    state["question"], scope, list(registry.values()), timeout))
            elif registry:
                selected = mock_selection(state["question"], registry)
            if not selected:
                errors.append("MCP_NO_TOOL_SELECTED")
        except (McpFailure, *MODEL_FAILURES) as exc:
            errors.append(str(exc) if isinstance(exc, McpFailure) else getattr(exc, "code", "MCP_PLANNING_FAILED"))
        unique = {}
        for item in selected[:4]:
            try:
                erp.validate(item["name"], item["args"], registry)
            except (McpFailure, TypeError, ValueError):
                errors.append("MCP_INPUT_REJECTED")
                continue
            dedup = json.dumps([item["name"], item["args"]], sort_keys=True)
            unique.setdefault(dedup, item)
        return {"erp_plan": list(unique.values()), "erp_registry": registry, "tool_errors": errors,
                "trace": [*state.get("trace", []), "mcp_supervisor", f"mcp_dispatch:{len(unique)}"]}

    def sends(state):
        return [Send("erp_worker", {"task_id": state["task_id"], "limits": state["limits"],
                                    "item": item, "ordinal": index, "erp_registry": state["erp_registry"]})
                for index, item in enumerate(state["erp_plan"], 1)] or "erp_report"

    def worker(state):
        result = erp.worker(store, state["task_id"], state["item"], state["erp_registry"],
                            lambda operation: bounded(state, operation))
        return {"erp_results": {str(state["ordinal"]): result}}

    def report(state):
        results = state.get("erp_results", {})
        evidence = [results[key] | {"id": f"B{key}"} for key in sorted(results)
                    if results[key]["status"] == "completed"]
        errors = [*state.get("tool_errors", []), *(r.get("code", "MCP_REJECTED") for r in results.values()
                                                  if r["status"] != "completed")]
        # Only the explicit public/simulated demo setting permits exporting tool results to a model.
        used_model_results = False
        if share_results and evidence and hasattr(model, "select_erp_tools"):
            try:
                selected = generate(state, "mcp_evidence_review", ReportOrder,
                                    "Order the evidence IDs by relevance to the user's request. Do not add facts.",
                                    {"question": state["question"], "business_results": evidence})
                order = {key: i for i, key in enumerate(selected.evidence_ids)}
                evidence.sort(key=lambda item: order.get(item["id"], 4))
                used_model_results = True
            except MODEL_FAILURES:
                errors.append("MCP_MODEL_REVIEW_UNAVAILABLE")
        quality = "full" if evidence and not errors else "partial" if evidence else "insufficient"
        markdown = render_business(evidence, errors)
        return {"report": markdown, "business_report": markdown, "report_status": "completed", "tool_errors": errors,
                "evidence_status": "unverified" if evidence else "no_evidence",
                "research": {**state["research"], "business_evidence": evidence, "quality": quality, "business_quality": quality,
                             "mcp_model_review": used_model_results},
                "trace": [*state["trace"], "mcp_report"]}

    return plan, sends, worker, report
