"""Paired DeepSeek arithmetic and registered-container evaluation on the same real exported samples."""
import argparse
import base64
import csv
import hashlib
import os
import secrets
import time
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel

from research_pilot.config import Settings
from research_pilot.deepseek import DeepSeekStructuredModel
from research_pilot.local_llm import ProviderFailure
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, FileUpload, ResearchOptions
from scripts.evaluate_retail_business import read, save, setup
from scripts.verify_sandbox import excel


class Answers(BaseModel):
    values: dict[str, str | float | int | None]


def reference(case):
    pairs = defaultdict(lambda: Decimal(0))
    daily = defaultdict(lambda: Decimal(0))
    total = Decimal(0)
    for _, day, sku, _, _, amount in case["rows"]:
        number = Decimal(str(amount))
        total += number
        pairs[sku] += number
        daily[day] += number
    points = sorted(daily)[:2]
    spec = {"rows": "number of rows", "sales_total": "sum of net sales in GBP", "sales_mean": "average net sales per row"}
    expected = {"rows": len(case["rows"]), "sales_total": total, "sales_mean": total / len(case["rows"])}
    kind = case["type"]
    if kind == "grouped":
        for i, sku in enumerate(sorted(pairs)[:2], 1):
            spec[f"group_{i}_total"] = f"total net sales for SKU {sku}"
            expected[f"group_{i}_total"] = pairs[sku]
    if kind == "ranking":
        for i, sku in enumerate(sorted(pairs, key=lambda s: (-pairs[s], s))[:2], 1):
            spec.update({f"rank_{i}_sku": f"SKU at rank {i} by descending net sales, ASCII SKU order on ties",
                         f"rank_{i}_sales": f"GBP net sales of ranked SKU {i}"})
            expected.update({f"rank_{i}_sku": sku, f"rank_{i}_sales": pairs[sku]})
    if kind in {"growth", "chart"}:
        for i, key in enumerate(points, 1):
            spec[f"day_{i}_sales"] = f"sum of net sales in GBP on {key}"
            expected[f"day_{i}_sales"] = daily[key]
    if kind == "growth":
        before, after = (daily[key] for key in points)
        spec["delta"] = "day_2_sales minus day_1_sales"
        spec["growth_percent"] = "100 * delta / day_1_sales when day_1_sales is positive, otherwise null"
        expected.update(delta=after - before, growth_percent=100 * (after - before) / before if before > 0 else None)
    assert len(points) == 2
    return {"id": case["id"], "expected": expected, "fields": spec, "days": points,
            "group_skus": sorted(pairs)[:2], "requires_chart": kind == "chart"}


def request(case, keys):
    return ("Analyze these sampled historical retail lines. Keep negative values and every distinct line. Compute "
            "using numerical sales_gbp. Use sku for group aggregation and date for day-level sums. "
            "Produce the requested fields using GBP, reporting numbers to at least two decimals."
            + (" Draw a day-by-day chart." if keys["requires_chart"] else "")
            + " Requested fields: " + "; ".join(f"{name}: {description}" for name, description in keys["fields"].items()))


def export(case, columns, root):
    name = f"{case['id']}.{case['format']}"
    file = root / name
    values = [columns, *case["rows"]]
    if case["format"] == "xlsx":
        excel(values, file)
    else:
        with file.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(values)
    return file


def measure_tool(stats, keys, kind):
    column = stats["statistics"].get("sales_gbp", {})
    values = {"rows": stats["rows"]}
    if column.get("count") and column.get("mean") is not None:
        values.update(sales_total=round(column["count"] * column["mean"], 6), sales_mean=column["mean"])
    groups = {item["key"]: item["sum"] for item in stats.get("grouped", {}).get("rows", [])}
    if kind == "grouped":
        values.update({f"group_{i}_total": groups.get(sku) for i, sku in enumerate(keys["group_skus"], 1)})
    if kind == "ranking" and stats.get("grouped", {}).get("omitted_groups") == 0:
        ranked = sorted(groups, key=lambda s: (-groups[s], s))
        for i, sku in enumerate(ranked[:2], 1):
            values.update({f"rank_{i}_sku": sku, f"rank_{i}_sales": groups[sku]})
    dates = {item["key"]: item["sum"] for item in stats.get("trend", {}).get("rows", [])}
    if kind in {"chart", "growth"}:
        one, two = (dates.get(day) for day in keys["days"])
        values.update(day_1_sales=one, day_2_sales=two)
        if kind == "growth" and one is not None and two is not None:
            delta = two - one
            values.update(delta=delta, growth_percent=100 * delta / one if one > 0 else None)
    return values


def grade(expected, values):
    result = []
    for name, target in expected.items():
        value = values.get(name)
        if target is None or isinstance(target, str):
            correct = name in values and value == target
        else:
            correct = (isinstance(value, (int, float)) and not isinstance(value, bool)
                       and abs(float(target) - float(value)) <= .0051)
        result.append({"field": name, "expected": target, "actual": value, "ok": correct,
                       "numeric": target is not None and not isinstance(target, str)})
    return result


def direct(model, case, question, columns):
    started = time.monotonic()
    try:
        out, usage = model.generate_multi(Answers, "Compute all requested fields directly from the provided rows. "
                                         "Return each requested field in values. Keep SKU codes as strings.",
                                         {"question": question, "columns": columns, "rows": case["rows"]}, 25)
        values, failure = out["values"], None
    except ProviderFailure as exc:
        values, usage, failure = {}, exc.usage, exc.code
    return {"values": values, "usage": usage, "error": failure, "model_calls": 1,
            "elapsed_s": round(time.monotonic() - started, 4)}


def run_sandbox(runtime, case, keys, question, file, token, output, *, samples=True):
    started = time.monotonic()
    raw = file.read_bytes()
    info = runtime.sandbox.upload(FileUpload(name=file.name, content_base64=base64.b64encode(raw).decode()))
    task_id = runtime.create_task(CreateTask(question=question, options=ResearchOptions(
        analysis_file=info["file_id"], analysis_model_plan=True, cloud_consent=True)), "Bearer " + token)
    runtime.run_task(task_id)
    task = runtime.get_task(task_id)
    sandbox = task["research"].get("sandbox", {})
    artifact = "result.json" in sandbox.get("files", [])
    stats = read(runtime.sandbox.asset(task_id, "result.json")) if artifact else {}
    values = measure_tool(stats, keys, case["type"]) if artifact else {}
    if samples and artifact and case["id"] in {"T05", "T18", "T29"}:
        output.with_name(f"{case['id']}-chart.png").write_bytes(runtime.sandbox.asset(task_id, "chart.png").read_bytes())
        output.with_name(f"{case['id']}-report.md").write_text(task["report"], "utf-8", newline="\n")
    skill = task["research"].get("skill", {})
    return {"values": values, "usage": task["usage"], "events": task["model_events"],
            "tool_events": task["external_calls"], "elapsed_s": round(time.monotonic() - started, 4),
            "model_calls": task["model_calls"], "status": task["status"], "errors": task["tool_errors"],
            "error": task["error_code"], "sandbox": sandbox, "skill": skill.get("name"), "route": skill.get("route"),
            "skill_context_bytes": skill.get("prompt_bytes"),
            "chart": "chart.png" in sandbox.get("files", []), "sample_sha256": hashlib.sha256(raw).hexdigest(),
            "stats": stats}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["freeze", "run"])
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--references", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    frozen = read(args.frozen)
    if args.stage == "freeze":
        if args.references.exists():
            parser.error("Reference file exists")
        save(args.references, {case["id"]: reference(case) for case in frozen["tables"]})
        return
    setup()
    token = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_SANDBOX_ENABLED="1", RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN="1",
                      RESEARCH_OPERATOR_TOKEN=token, RESEARCH_EVIDENCE_QUALITY="0", RESEARCH_CORPUS_ENABLED="0",
                      RESEARCH_ERP_MCP_URL="", RESEARCH_SKILL_CONTEXT="progressive", RESEARCH_STEP_TIMEOUT_SECONDS="32")
    rows = read(args.output)["rows"] if args.output.exists() else []
    finished = {row["id"] for row in rows}
    refs = read(args.references)
    with TemporaryDirectory(dir=args.output.parent.resolve()) as folder:
        os.environ["RESEARCH_DATA_DIR"] = folder
        config = Settings.from_env()
        model = DeepSeekStructuredModel(config)
        runtime = ResearchRuntime(config, model=model)
        try:
            for idx, case in enumerate(frozen["tables"]):
                if case["id"] in finished:
                    continue
                keys = refs[case["id"]]
                question = request(case, keys)
                file = export(case, frozen["columns"], Path(folder))
                operations = [("direct", lambda: direct(model, case, question, frozen["columns"])),
                              ("sandbox", lambda: run_sandbox(runtime, case, keys, question, file, token, args.output))]
                row = {"id": case["id"], "type": case["type"], "format": case["format"], "question": question,
                       "same_input_rows": len(case["rows"])}
                for arm, operation in operations[::1 if idx % 2 == 0 else -1]:
                    result = operation()
                    checks = grade(keys["expected"], result["values"])
                    result["checks"] = checks
                    result["numeric_complete"] = all(check["ok"] for check in checks)
                    # Direct model emits numeric chart points; rendering is supplied only by the registered tool.
                    result["chart_points_correct"] = (all(check["ok"] for check in checks if check["field"].startswith("day_"))
                                                      if keys["requires_chart"] else None)
                    result["task_complete"] = result["numeric_complete"] and (
                        not keys["requires_chart"] or bool(result.get("chart")))
                    row[arm] = result
                rows.append(row)
                save(args.output, {"model": config.model_name, "tolerance": .0051, "rows": rows})
                print(case["id"], row["direct"]["numeric_complete"], row["sandbox"]["numeric_complete"], flush=True)
        finally:
            runtime.close()


if __name__ == "__main__":
    main()
