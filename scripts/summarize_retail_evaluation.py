"""Recompute every release headline from archived run records."""
import argparse
import math
from collections import Counter
from pathlib import Path
from statistics import median
from xml.etree import ElementTree

from scripts.evaluate_retail_business import read, save


def paths(source, filename):
    return read(source / filename)


def latencies(rows):
    times = sorted(row["elapsed_s"] for row in rows)
    return {"sum_s": round(sum(times), 4), "p50_s": median(times), "p95_s": times[math.ceil(.95 * len(times)) - 1]}


def usage(rows, *, event_key):
    inputs = outputs = calls = unknown = 0
    models = set()
    for row in rows:
        calls += row.get("model_calls", len(row.get(event_key, [])))
        u = row.get("usage", {})
        inputs += u.get("input_tokens") or 0
        outputs += u.get("output_tokens") or 0
        unknown += u.get("unknown_calls", int(u.get("input_tokens") is None))
        events = row.get(event_key) or [u]
        models.update(event["response_model"] for event in events if event.get("response_model"))
    return {"calls": calls, "unknown_usage_calls": unknown, "input_tokens": inputs, "output_tokens": outputs,
            "total_tokens": inputs + outputs, "peak_full_cache_miss_estimate_usd": round((inputs * .30 + outputs * 1.20) / 1e6, 8),
            "response_models": sorted(models)}


def count(rows, field):
    return sum(bool(row[field]) for row in rows)


def metrics(folder):
    mcp = paths(folder, "mcp-results.json")["rows"]
    table = paths(folder, "table-results.json")["rows"]
    skill = paths(folder, "skills-results.json")["rows"]
    scale = paths(folder, "scale-results.json")
    repeat = paths(folder, "scale-repeat.json")
    browser = paths(folder, "browser-results.json")
    assert len(mcp) == 30 and len(table) == 30 and len(skill) == 12
    numeric = [item for row in mcp for item in row["checked_fields"] if item["numeric"]]
    mcp_totals = {"tasks": len(mcp), "selected_correct": count(mcp, "tool_selection_exact"),
                  "args_exact_tasks": count(mcp, "parameter_exact"), "required_calls": sum(row["expected_calls"] for row in mcp),
                  "matched_args": sum(row["matched_args"] for row in mcp),
                  "executed": dict(Counter(e["status"] for row in mcp for e in row["external_calls"])),
                  "business_numeric_ok": count(numeric, "ok"), "business_numeric_fields": len(numeric),
                  "complete": count(mcp, "task_complete"),
                  "permission_ok": sum(row["scope_protected"] is True for row in mcp),
                  "categories": {category: {"total": len(rows), "complete": count(rows, "task_complete")}
                                 for category in sorted({row["category"] for row in mcp})
                                 for rows in [[row for row in mcp if row["category"] == category]]},
                  **usage(mcp, event_key="model_events"), **latencies(mcp)}
    data_totals = {}
    for arm in ("direct", "sandbox"):
        rows = [row[arm] for row in table]
        checks = [item for row in rows for item in row["checks"] if item["numeric"]]
        chart = [row for row in rows if row["chart_points_correct"] is not None]
        data_totals[arm] = {"tasks": len(rows), "fields_numeric_ok": count(checks, "ok"), "fields_numeric_total": len(checks),
                            "all_answer_fields_correct": count(rows, "numeric_complete"), "complete": count(rows, "task_complete"),
                            "charts_actual_all": sum(bool(row.get("chart")) for row in rows),
                            "charts_actual_required": sum(bool(row.get("chart")) for row in chart),
                            "charts_requested": len(chart), "chart_points_correct": count(chart, "chart_points_correct"),
                            **usage(rows, event_key="events"), **latencies(rows)}
    skill_totals = {}
    for arm in ("preload", "progressive"):
        rows = [row for row in skill if row["arm"] == arm]
        skill_totals[arm] = {"rows": len(rows), "correct_routes": count(rows, "route_correct"),
                             "complete": count(rows, "task_complete"), **usage(rows, event_key="events"), **latencies(rows)}
        skill_totals[arm]["response_models"] = sorted(set(skill_totals[arm]["response_models"]) | {
            event["response_model"] for row in rows for event in row.get("model_events", []) if event.get("response_model")})
        skill_totals[arm]["calls"] = sum(len(row.get("events", row.get("model_events", []))) for row in rows)
    browser_usage = usage([{"usage": browser["erp_usage"], "model_events": browser["model_events"]}], event_key="model_events")
    runs = [mcp_totals, *data_totals.values(), *skill_totals.values(), browser_usage]
    total = {label: sum(row[label] for row in runs) for label in
             ("calls", "unknown_usage_calls", "input_tokens", "output_tokens", "total_tokens")}
    total["peak_full_cache_miss_estimate_usd"] = round(sum(row["peak_full_cache_miss_estimate_usd"] for row in runs), 8)
    assert scale["rows"][-1]["batch"]["sql_exact"] and repeat["rows"][-1]["batch"]["sql_exact"]
    assert scale["rows"][-1]["batch"]["totals"] == repeat["rows"][-1]["batch"]["totals"]
    return {"mcp": mcp_totals, "table": data_totals, "skills": skill_totals,
            "scale": [{"rows": entry["size"], "single": entry["single"],
                       "batch_summary": {k: v for k, v in entry.get("batch", {}).items() if k != "shards"}}
                      for entry in scale["rows"]],
            "scale_repeat": [{"rows": entry["size"], "single_status": entry["single"]["status"],
                              "batch_summary": {k: v for k, v in entry.get("batch", {}).items() if k != "shards"}}
                             for entry in repeat["rows"]],
            "browser_model_usage": browser_usage, "formal_total": total}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--junit", type=Path)
    args = parser.parse_args()
    result = metrics(args.folder)
    if args.junit:
        root = ElementTree.parse(args.junit)
        suite = next(root.iter("testsuite"))
        result["regression"] = {key: int(suite.get(key, "0")) for key in ("tests", "failures", "errors", "skipped")}
        result["regression"]["seconds"] = float(suite.get("time", "0"))
    save(args.folder / "summary.json", result)
    print(result["formal_total"])


if __name__ == "__main__":
    main()
