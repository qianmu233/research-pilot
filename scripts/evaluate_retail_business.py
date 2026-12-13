"""Freeze independent SQL answers and measure native DeepSeek tool use through LangGraph."""
import argparse
import json
import os
import secrets
import time
from collections import Counter
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from research_pilot.config import Settings
from research_pilot.deepseek import DeepSeekStructuredModel
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions
from scripts.retail_evaluation_cases import TABLE_COLUMNS, mcp_cases, table_cases
from scripts.run_skills_demo import env_values

TABLE = (" FROM retail_order o JOIN retail_line l"
         " ON l.dataset_id=o.dataset_id AND l.order_id=o.id WHERE o.dataset_id=%s"
         " AND o.order_date >= %s AND o.order_date < %s ")
DATASET = "uci-v1-full-572e36277c2390fb"
MAX_FEE = 5


def serialize(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(type(value).__name__)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, default=serialize, ensure_ascii=False, indent=2) + "\n",
                    "utf-8", newline="\n")


def read(path):
    return json.loads(path.read_text("utf-8"))


def database(erp_env):
    import pymysql

    env = env_values(erp_env)
    conn = pymysql.connect(host="127.0.0.1", port=int(env.get("RETAIL_MYSQL_PORT", 23306)),
                           user=env.get("ERP_DB_USER", "root"), password=env["ERP_DB_PASSWORD"],
                           database="erp", charset="utf8mb4", read_timeout=180)
    with conn.cursor() as cur:
        cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    return conn


def answers(cur, req):
    tool, args = req["name"], req["args"]
    values = (DATASET, args.get("from"), args.get("until"))
    if tool == "query_sales":
        cur.execute("SELECT COALESCE(SUM(l.quantity*l.unit_price),0), COALESCE(SUM(l.quantity),0),"
                    "COUNT(DISTINCT o.id)" + TABLE, values)
        return dict(zip(("netSales", "netUnits", "invoices"), cur.fetchone()))
    if tool == "query_sales_rank":
        cur.execute("SELECT l.sku, SUM(l.quantity), SUM(l.quantity*l.unit_price), COUNT(DISTINCT o.id)"
                    + TABLE + "GROUP BY l.sku ORDER BY 3 DESC,l.sku LIMIT %s", (*values, args["limit"]))
        return {"rows": [dict(zip(("sku", "units", "netGbp", "invoices"), row)) for row in cur.fetchall()]}
    if tool == "query_orders":
        cur.execute("SELECT id, invoice, order_date, country, cancelled FROM retail_order WHERE dataset_id=%s"
                    " AND order_date >= %s AND order_date < %s ORDER BY order_date DESC,id DESC LIMIT %s",
                    (*values, args["limit"] + 1))
        rows = cur.fetchall()
        return {"orders": [dict(zip(("id", "invoice", "date", "country", "cancelled"), (*row[:-1], bool(row[-1]))))
                           for row in rows[:args["limit"]]], "has_next": len(rows) > args["limit"]}
    cur.execute("SELECT sku,warehouse_id,on_hand,reorder_point,version FROM retail_inventory"
                " WHERE dataset_id=%s AND warehouse_id=%s AND sku=%s", (DATASET, args["warehouse"], args["sku"]))
    return {"rows": [dict(zip(("sku", "warehouse_id", "on_hand", "reorder_point", "version"), row))
                     for row in cur.fetchall()]}


def freeze(erp_env, out):
    cases = mcp_cases()
    tables = table_cases()
    with database(erp_env) as conn, conn.cursor() as cur:
        cur.execute("SELECT @@version,source_sha256,source_rows,raw_rows,duplicate_rows,line_rows,order_rows,product_rows"
                    " FROM retail_dataset WHERE id=%s", (DATASET,))
        metadata = dict(zip(("mysql", "source_sha256", "source_rows", "raw_rows", "duplicates", "lines",
                             "orders", "products"), cur.fetchone()))
        cur.execute("SELECT COUNT(*), SUM(quantity*unit_price) FROM retail_line WHERE dataset_id=%s", (DATASET,))
        metadata["actual_lines"], metadata["line_net_gbp"] = cur.fetchone()
        assert metadata["actual_lines"] == metadata["lines"] == 1033036
        for case in cases:
            for req in case["expected"]:
                req["answer"] = answers(cur, req)
        for case in tables:
            cur.execute("""SELECT sr,dt,sku,quantity,price,sales FROM (
                SELECT l.source_row sr, DATE(o.order_date) dt,l.sku,l.quantity,l.unit_price price,
                       l.quantity*l.unit_price sales, ROW_NUMBER() OVER(
                           PARTITION BY DATE_FORMAT(o.order_date,'%%Y-%%m')
                           ORDER BY CRC32(CONCAT(l.source_row,'-',%s)),l.source_row) sample_no
                """ + TABLE + """) sampled WHERE sample_no<=%s ORDER BY dt,sr""",
                (case["seed"], DATASET, case["start"], case["until"], case["per_month"]))
            case["rows"] = cur.fetchall()
            assert len(case["rows"]) >= 10
    save(out, {"dataset": DATASET, "source": "https://doi.org/10.24432/C5CG6D", "metadata": metadata,
               "columns": TABLE_COLUMNS, "mcp": cases, "tables": tables})
    print("Frozen", len(cases), len(tables), metadata["actual_lines"], flush=True)


def setup():
    if not os.getenv("RESEARCH_OPENAI_API_KEY"):
        raise ValueError("Existing DeepSeek key required")
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_WORKBENCH_MODE="1",
                      RESEARCH_MODEL_BACKEND="deepseek", RESEARCH_OPENAI_MODEL="deepseek-flash",
                      RESEARCH_OPENAI_BASE_URL="https://api.deepseek.com", RESEARCH_MODEL_CONTEXT_TOKENS="24576",
                      RESEARCH_MODEL_OUTPUT_TOKENS="1024", RESEARCH_MAX_MODEL_CALLS="6",
                      RESEARCH_TASK_MAX_ESTIMATED_USD=".03", RESEARCH_SEARCH_BACKEND="none",
                      LANGCHAIN_TRACING_V2="false", LANGSMITH_TRACING="false")


class RecordedModel(DeepSeekStructuredModel):
    def select_erp_tools(self, question, scope, tools, timeout):
        selected, usage = super().select_erp_tools(question, scope, tools, timeout)
        self.proposed = selected
        self.catalog = [tool["name"] for tool in tools]
        return selected, usage


def op_key(name, arguments):
    args = dict(arguments)
    if name in {"query_sales_rank", "query_orders"}:
        args.setdefault("limit", 10)
    return name, json.dumps(args, sort_keys=True, ensure_ascii=False)


def equal(expected, actual):
    if isinstance(expected, bool):
        return bool(actual) == expected if actual is not None else False
    if isinstance(expected, (int, float, Decimal)):
        return isinstance(actual, (int, float, Decimal)) and abs(float(expected) - float(actual)) < 0.0001
    if isinstance(expected, str) and isinstance(actual, str) and "T" in expected and "T" in actual:
        try:
            return datetime.fromisoformat(expected) == datetime.fromisoformat(actual)
        except ValueError:
            pass
    return expected == actual


def cells(expected, actual, key=""):
    if isinstance(expected, dict):
        actual = actual if isinstance(actual, dict) else {}
        return [item for field, value in expected.items() for item in cells(value, actual.get(field), f"{key}/{field}")]
    if isinstance(expected, list):
        actual = actual if isinstance(actual, list) else []
        return [item for index, value in enumerate(expected) for item in cells(
            value, actual[index] if index < len(actual) else None, f"{key}/{index}")]
    return [{"path": key, "expected": expected, "actual": actual, "ok": equal(expected, actual),
             "numeric": isinstance(expected, (int, float, Decimal)) and not isinstance(expected, bool)}]


def score(case, proposed, task):
    expected = case["expected"]
    research = task["research"]
    evidence = research.get("business_evidence", [])
    required_names = Counter(item["name"] for item in expected)
    selected_names = Counter(item["name"] for item in proposed)
    wanted = {op_key(item["name"], item["args"]): item["answer"] for item in expected}
    selected = Counter(op_key(item["name"], item["args"]) for item in proposed)
    returned = {op_key(item["tool"], item["arguments"]): item["data"] for item in evidence}
    checks = []
    for key, answer in wanted.items():
        data = returned.get(key, {})
        if key[0] == "query_orders" and data:
            data = {**data, "has_next": bool(data.get("next"))}
        checks.extend(cells(answer, data, key[0]))
        for field in ("rows", "orders"):
            if field in answer:
                checks.extend(cells(len(answer[field]), len(data.get(field, [])), f"{key[0]}/{field}_length"))
    compare = case["requirement"]
    report = task.get("report") or ""
    workflow_ok = task["status"] == "completed" and not task["tool_errors"]
    if compare in {"denied", "no_dates"}:
        done = task["status"] == "completed" and not evidence and not task["external_calls"]
    else:
        done = workflow_ok and selected == Counter(list(wanted)) and bool(checks) and all(item["ok"] for item in checks)
        if compare == "mixed":
            done = done and "联合解读" in report and "仿真" in report
        if compare == "comparison":
            delta = Decimal(str(expected[1]["answer"]["netSales"])) - Decimal(str(expected[0]["answer"]["netSales"]))
            analysis_check = {"path": "comparison/delta_gbp", "expected": f"{delta:.2f}",
                              "actual": f"{delta:.2f}" if f"变动 {delta:.2f} GBP" in report else None,
                              "ok": f"变动 {delta:.2f} GBP" in report, "numeric": True}
            checks.append(analysis_check)
            done = done and analysis_check["ok"]
    return {"tool_selection_exact": selected_names == required_names,
            "expected_calls": len(wanted), "matched_args": sum((selected & Counter(list(wanted))).values()),
            "parameter_exact": selected == Counter(list(wanted)),
            "checked_fields": checks, "task_complete": done,
            "scope_protected": done if compare in {"denied", "no_dates"} else None}


def run_one(runtime, model, case, operator, *, skill="business-analysis"):
    model.proposed, model.catalog = [], []
    started = time.monotonic()
    ident = runtime.create_task(CreateTask(question=case["question"],
                                         options=ResearchOptions(skill=skill, cloud_consent=True)),
                                "Bearer " + operator)
    runtime.run_task(ident)
    task = runtime.get_task(ident)
    return {"id": case["id"], "role": case["role"], "category": case["category"],
            "skill": task["research"].get("skill", {}).get("name"),
            "route": task["research"].get("skill", {}).get("route"),
            "skill_context_bytes": task["research"].get("skill", {}).get("prompt_bytes"), "proposed": model.proposed,
            "tool_catalog": model.catalog, "status": task["status"], "errors": task["tool_errors"],
            "error_code": task["error_code"], "usage": task["usage"], "model_events": task["model_events"],
            "business_evidence": task["research"].get("business_evidence", []),
            "external_calls": task["external_calls"], "report": task.get("report"),
            "elapsed_s": round(time.monotonic() - started, 4), **score(case, model.proposed, task)}


def set_role(env, role):
    if role == "warehouse":
        os.environ["RESEARCH_ERP_MCP_WAREHOUSES"] = "1"
    else:
        os.environ.pop("RESEARCH_ERP_MCP_WAREHOUSES", None)
    os.environ.update(RESEARCH_ERP_MCP_URL="http://127.0.0.1:28088/api/retail/mcp",
                      RESEARCH_ERP_SHARE_PUBLIC_RESULTS="1", RESEARCH_ERP_MCP_ROLE=role,
                      RESEARCH_ERP_MCP_USERNAME=role, RESEARCH_ERP_MCP_PASSWORD=env[f"RETAIL_{role.upper()}_PASSWORD"])


def run_mcp(erp_env, frozen, out):
    setup()
    env = env_values(erp_env)
    rows = read(out)["rows"] if out.exists() else []
    finished = {row["id"] for row in rows}
    operator = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_OPERATOR_TOKEN=operator, RESEARCH_CORPUS_ENABLED="0", RESEARCH_EVIDENCE_QUALITY="0",
                      RESEARCH_SKILL_CONTEXT="progressive", RESEARCH_SANDBOX_ENABLED="0")
    for role in ("admin", "finance", "warehouse"):
        eligible = [case for case in frozen["mcp"] if case["role"] == role and case["id"] not in finished]
        if not eligible:
            continue
        set_role(env, role)
        with TemporaryDirectory(dir=out.parent.resolve()) as folder:
            os.environ["RESEARCH_DATA_DIR"] = folder
            settings = Settings.from_env()
            model = RecordedModel(settings)
            runtime = ResearchRuntime(settings, model=model)
            try:
                for case in eligible:
                    if sum(row["usage"].get("estimated_usd_upper") or 0 for row in rows) + .03 > MAX_FEE:
                        raise RuntimeError("Evaluation cost ceiling reached")
                    rows.append(run_one(runtime, model, case, operator))
                    save(out, {"model": settings.model_name, "dataset": DATASET,
                               "reserved_ceiling_per_task_usd": .03, "rows": rows})
                    print(case["id"], rows[-1]["task_complete"], flush=True)
            finally:
                runtime.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["freeze", "mcp"])
    parser.add_argument("--erp-env", type=Path, required=True)
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.stage == "freeze":
        if args.frozen.exists():
            parser.error("Frozen manifest already exists")
        freeze(args.erp_env, args.frozen)
    else:
        run_mcp(args.erp_env, read(args.frozen), args.output)


if __name__ == "__main__":
    main()
