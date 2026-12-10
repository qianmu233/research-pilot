"""Reproduce ResearchPilot's read-only retail MCP acceptance with public history."""
import argparse
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.erp_mcp import McpFailure
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions

EXAMPLES = (
    ("请汇总 2011-10-01 到 2011-10-04 的净销售额及发票数量，结束日不计。", {"query_sales"}),
    ("请查询 2011-10-01 到 2011-10-09 的畅销商品排行，结束日不计。", {"query_sales_rank"}),
    ("查询 2011-10-01 到 2011-10-04 的销售额，并核对仓库 1 SKU 85123A 的补货阈值。",
     {"query_sales", "query_inventory"}),
    ("查询 2011-10-01 到 2011-10-04 的历史订单明细，结束日不计。", {"query_orders"}),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--erp-env", type=Path, required=True)
    parser.add_argument("--live-model", action="store_true")
    args = parser.parse_args()
    config = dict(line.strip().split("=", 1) for line in args.erp_env.read_text("utf-8-sig").splitlines()
                  if line and not line.lstrip().startswith("#") and "=" in line)
    token = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_OPERATOR_TOKEN=token, RESEARCH_WORKBENCH_MODE="1", RESEARCH_MAX_MODEL_CALLS="5",
                      RESEARCH_ERP_MCP_URL="http://127.0.0.1:28088/api/retail/mcp", RESEARCH_ERP_MCP_ROLE="admin",
                      RESEARCH_ERP_MCP_USERNAME="admin", RESEARCH_ERP_MCP_PASSWORD=config["RETAIL_ADMIN_PASSWORD"],
                      RESEARCH_MODEL_BACKEND="deepseek" if args.live_model else "mock",
                      RESEARCH_ERP_SHARE_PUBLIC_RESULTS="1" if args.live_model else "0")
    if args.live_model:
        os.environ.update(RESEARCH_OPENAI_MODEL="deepseek-flash", RESEARCH_OPENAI_BASE_URL="https://api.deepseek.com",
                          RESEARCH_MODEL_CONTEXT_TOKENS="12288", RESEARCH_TASK_MAX_ESTIMATED_USD="0.04",
                          LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    items = []
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent.resolve()) as work:
        os.environ["RESEARCH_DATA_DIR"] = work
        runtime = ResearchRuntime(Settings.from_env())
        try:
            protocol, catalog = runtime.erp.discover(refresh=True)
            assert set(catalog) >= {"query_sales", "query_orders", "query_sales_rank", "query_inventory"}
            try:
                runtime.erp.validate("query_sales", {"role": "admin"}, catalog)
            except McpFailure as exc:
                invalid = str(exc)
            else:
                raise AssertionError("additional role argument accepted")
            for question, expected in EXAMPLES:
                begun = time.monotonic()
                req = CreateTask(question=question, mode="multi", options=ResearchOptions(
                    use_erp=True, cloud_consent=args.live_model))
                ident = runtime.create_task(req, "Bearer " + token)
                runtime.run_task(ident)
                result = runtime.get_task(ident)
                info = result["research"]
                evidence = info.get("business_evidence", [])
                selected = {r["tool"] for r in evidence}
                correct = None
                if evidence and expected == {"query_sales"}:
                    data = evidence[0]["data"]
                    correct = (data["netSales"], data["netUnits"], data["invoices"]) == (75602.51, 32936, 127)
                items.append({"question": question, "expected_tools": sorted(expected), "actual_tools": sorted(selected),
                              "correct_selection": selected == expected, "known_sales_result_exact": correct,
                              "ok_calls": sum(e["status"] == "completed" for e in result["external_calls"]),
                              "attempts": len(result["external_calls"]), "task_status": result["status"],
                              "quality": info.get("quality"), "errors": result["tool_errors"],
                              "trace": result["trace"], "model_calls": result["model_calls"], "usage": result["usage"],
                              "model_events": result["model_events"], "report": result["report"],
                              "seconds": round(time.monotonic() - begun, 4), "evidence": evidence,
                              "model_result_review": info.get("mcp_model_review")})
        finally:
            runtime.close()
    record = {"selection": "deepseek_function_calling" if args.live_model else "mock_rule_selection",
              "transport": "real_java_erp_streamable_http", "protocol": protocol,
              "catalog": list(catalog.values()), "invalid_argument_code": invalid, "cases": items}
    args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(json.dumps({"cases": len(items), "selection_correct": sum(c["correct_selection"] for c in items),
                      "tool_calls": sum(c["attempts"] for c in items),
                      "successful": sum(c["ok_calls"] for c in items)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
