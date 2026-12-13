"""Registered, offline quality and SQL operations for uploaded files."""
from __future__ import annotations

import json
import math
import re
import runpy
import sqlite3
import time
from datetime import date
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

raw = runpy.run_path("/opt/analyze.py")
SOURCE, OUTPUT = raw["SOURCE"], raw["OUTPUT"]
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")
SAFE_FUNCTIONS = {"substr", "sum", "avg", "round", "count", "like", "nullif"}
FORMULA = re.compile(r"^[=+@-]")
PRIVATE = re.compile(r"customer.?id|client.?id|e.?mail|phone|mobile|address|password|secret|token|姓名|手机|地址|客户编号|身份证|密码|密钥", re.I)
NUMBER_FORMAT = r"[+-]?[£$]?(?:\d{1,3}(?:,\d{3})+|\d+|(?=\.\d))(?:\.\d*)?(?:[eE][+-]?\d+)?"


def column_roles(names):
    result = {}
    for name in names:
        if PRIVATE.search(name):
            result[name] = "private"
        elif re.search(r"date|time|month|日期|时间|月份", name, re.I):
            result[name] = "date"
        elif re.search(r"invoice|stock.?code|sku|country|order.?id|^source_row$|发票|订单号|商品编号", name, re.I):
            result[name] = "text"
        elif re.search(r"sales|revenue|amount|turnover|net.?gbp|销售额|金额|净额|quantity|price|销量|数量|单价", name, re.I):
            result[name] = "number"
    return result


def number(values):
    text = values.astype("string").str.strip()
    normalized = text.where(text.str.fullmatch(NUMBER_FORMAT)).str.replace(r"[,£$]", "", regex=True)
    return pd.to_numeric(normalized, errors="coerce").replace([np.inf, -np.inf], np.nan)


def dates(values):
    text = values.astype("string").where(values.astype("string").str.contains(r"[-/]", na=False))
    return pd.to_datetime(text, errors="coerce", format="mixed", utc=True)


def shown(value, spec):
    if pd.isna(value):
        return None
    if spec["sensitive"]:
        return "[REDACTED]"
    if isinstance(value, (str, date)):
        text = str(value)[:120]
        return "[REDACTED]" if EMAIL.search(text) else text
    if isinstance(value, np.generic):
        value = value.item()
    return value if not isinstance(value, float) or math.isfinite(value) else None


def duplicate_rows(data):
    # Row provenance travels with the retained source row and is not a business field.
    columns = [name for name in data if name != "source_row"]
    return data.duplicated(subset=columns or None)


def profile(data, roles):
    columns = {}
    for name in data:
        values = data[name]
        role = roles.get(name)
        nonempty = int(values.notna().sum())
        numeric = number(values)
        sample = values.dropna().head(32)
        date_sample = not role and len(sample) and dates(sample).notna().mean() >= .9
        parsed = dates(values) if role == "date" or date_sample else None
        kind = ("text" if role in {"private", "text"} else "date" if parsed is not None else
                "number" if role == "number" or (nonempty and numeric.notna().sum() / nonempty >= .9)
                else "text")
        parsed = numeric if kind == "number" else parsed
        invalid = nonempty - int(parsed.notna().sum()) if parsed is not None else 0
        result = {"kind": kind, "sensitive": role == "private", "null": len(data) - nonempty,
                  "null_ratio": round((len(data) - nonempty) / max(1, len(data)), 5),
                  "unique": int(values.nunique()), "invalid_format": invalid, "outliers": 0}
        if role != "private" and kind == "number" and numeric.notna().any():
            q1, q3 = numeric.quantile([.25, .75]).tolist()
            span = q3 - q1
            unusual = (numeric < q1 - 1.5 * span) | (numeric > q3 + 1.5 * span)
            result.update(outliers=int(unusual.sum()), distribution={k: float(v) for k, v in
                {"min": numeric.min(), "p25": q1, "median": numeric.median(), "p75": q3, "max": numeric.max()}.items()})
        elif role != "private" and kind == "date" and parsed.notna().any():
            result["distribution"] = {"first": parsed.min().isoformat(), "last": parsed.max().isoformat()}
        elif role != "private":
            result["distribution"] = {"distinct": result["unique"], "non_null": nonempty}
        columns[name] = result
    return {"rows": len(data), "column_count": len(data.columns), "duplicates": int(duplicate_rows(data).sum()),
            "columns": columns, "outlier_method": "Tukey IQR 1.5; flagged only"}


def samples(data, columns, limit=8):
    return [{"row": int(index) + 1, "values": {name: shown(value, columns[name]) for name, value in row.items()}}
            for index, row in data.head(limit).iterrows()]


def clean(data, columns, rules):
    output = data.copy()
    audit = {}
    if rules["trim"]:
        for name in output:
            output[name] = output[name].map(lambda x: x.strip() or None if isinstance(x, str) else x)
    if rules["null_invalid"]:
        for name, spec in columns.items():
            if spec["kind"] == "date":
                output[name] = dates(output[name]).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            if spec["kind"] == "number" and not spec["sensitive"]:
                output[name] = number(output[name])
    before = data.astype("string").fillna("")
    after = output.astype("string").fillna("")
    changed = (before != after).any(axis=1)
    audit["modified_rows"] = int(changed.sum())
    audit["modified_by_column"] = (before != after).sum().astype(int).to_dict()
    empty = output.isna().all(axis=1) if rules["remove_empty"] else pd.Series(False, index=output.index)
    duplicate = pd.Series(False, index=output.index)
    if rules["deduplicate"]:
        duplicate.loc[~empty] = duplicate_rows(output.loc[~empty])
    deleted = empty | duplicate
    audit.update(deleted_rows=int(deleted.sum()), duplicate_rows_removed=int(duplicate.sum()),
                 empty_rows_removed=int(empty.sum()))
    return output.loc[~deleted], audit, data.loc[changed], output.loc[changed], data.loc[deleted]


def sqlite_copy(data, columns):
    # New database derives only from the approved immutable upload. ERP never uses this path.
    db = sqlite3.connect("/tmp/analysis.sqlite3")
    table = data.copy()
    for name, spec in columns.items():
        if spec["kind"] == "number" and not spec["sensitive"]:
            table[name] = number(table[name]).astype(float)
        elif spec["kind"] == "date":
            table[name] = dates(table[name]).dt.strftime("%Y-%m-%d")
        else:
            table[name] = table[name].astype("string").replace({pd.NA: None}).astype(object)
    table.to_sql("sales", db, if_exists="fail", index=False)
    return db


def authorize(action, first, second, _dbname, _trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and first == "sales":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second in SAFE_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def explain(db, sql, params):
    return [row[-1] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params)]


def plan_notes(details):
    details_upper = " ".join(details).upper()
    notes = []
    if "SCAN" in details_upper and "USING INDEX" not in details_upper:
        notes.append("Full table scan observed; exact aggregates may require all visible rows.")
    if "TEMP B-TREE" in details_upper:
        notes.append("Temporary B-tree observed for grouping, distinct values or ordering.")
    if "JOIN" in details_upper:
        notes.append("Review join order and ensure joins preserve the intended row grain.")
    return notes


def draw(rows, chart):
    rows = [row for row in rows if row["metric"] is not None]
    if not rows:
        return None
    labels = [str(item["bucket"])[:28] for item in rows[:40]]
    values = [item["metric"] for item in rows[:40]]
    fig, axis = plt.subplots(figsize=(8, 4), layout="constrained")
    if chart == "pie" and all(v >= 0 for v in values) and sum(values) and len(rows) <= 12:
        axis.pie(values, labels=labels, autopct="%1.1f%%")
    elif chart == "line":
        axis.plot(range(len(values)), values, color="#17606d", marker="o")
        positions = range(0, len(values), max(1, len(values) // 12))
        axis.set_xticks(list(positions), [labels[i] for i in positions], rotation=35, ha="right")
    elif chart == "ranking":
        axis.barh(labels[::-1], values[::-1], color="#17606d")
    else:
        axis.bar(range(len(labels)), values, color="#17606d")
        axis.set_xticks(range(len(labels)), labels, rotation=35, ha="right")
    axis.set_title("Query result")
    fig.savefig(OUTPUT / "chart.png", dpi=105)
    plt.close(fig)
    return "chart.png"


def perform_query(data, columns, query, *, preview):
    db = sqlite_copy(data, columns)
    deadline = time.monotonic() + 4
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    query_sql, params = query["sql"], query["params"]
    db.set_authorizer(authorize)
    observed = explain(db, query_sql, params)
    reply = {"plan": observed, "notes": plan_notes(observed)}
    if preview:
        db.close()
        return reply
    def execute(sql):
        samples = []
        rows = []
        for _ in range(5):
            start = time.perf_counter()
            rows = db.execute(sql, params).fetchmany(101)
            samples.append((time.perf_counter() - start) * 1000)
        return rows, median(samples)
    rows, elapsed = execute(query_sql)
    reply.update(rows=[{"bucket": shown(group, {"sensitive": False}), "metric": metric}
                       for group, metric in rows], median_ms=round(elapsed, 5), trials=5)
    rewrite = query.get("rewrite_sql")
    if rewrite:
        rewrite_plan = explain(db, rewrite, params)
        rewritten, rewrite_ms = execute(rewrite)
        reply["rewrite"] = {"sql": rewrite, "plan": rewrite_plan, "median_ms": round(rewrite_ms, 5),
                            "result_matches": rewritten == rows,
                            "reason": "Group by projected bucket ordinal. Use for readability only if equivalent."}
    if query.get("index_sql"):
        # This index exists only in this ephemeral Sandbox database.
        db.set_authorizer(None)
        db.execute(query["index_sql"])
        db.set_authorizer(authorize)
        updated = explain(db, query_sql, params)
        indexed_rows, indexed_ms = execute(query_sql)
        reply["optimization"] = {"proposed_index": query["index_sql"], "plan": updated,
                                 "median_ms": round(indexed_ms, 5), "result_matches": indexed_rows == rows,
                                 "delta_ms": round(indexed_ms - elapsed, 5), "trial_scope": "isolated SQLite copy"}
    if query.get("growth"):
        growth = []
        previous_key, previous = None, None
        for row in reply["rows"]:
            year, month = map(int, row["bucket"].split("-"))
            key = 12 * year + month
            current = row["metric"]
            rate = round(100 * (current - previous) / abs(previous), 6) if (
                previous_key is not None and key == previous_key + 1 and previous and current is not None
            ) else None
            growth.append({"bucket": row["bucket"], "metric": rate})
            previous_key, previous = key, current
        reply["growth"] = growth
    reply["chart"] = draw(reply["rows"], query["chart"])
    db.close()
    return reply


def main():
    payload = json.loads((SOURCE / "plan.json").read_text("utf-8"))
    data = raw["load_data"](SOURCE / f"input.{payload['format']}", preserve_text=True)
    data.columns = [str(x).strip() for x in data.columns]
    if (len(data) > raw["MAX_ROWS"] or not 0 < len(data.columns) <= raw["MAX_COLUMNS"]
            or len(set(data.columns)) != len(data.columns)
            or any(not name or len(name) > 120 or any(ord(ch) < 32 for ch in name) for name in data.columns)):
        raise ValueError("ANALYTICS_DIMENSION_LIMIT")
    roles = column_roles(data.columns)
    current = profile(data, roles)
    if payload["action"] == "profile":
        reply = current | {"sample": samples(data, current["columns"])}
    elif payload["action"] in {"preview_clean", "clean"}:
        new, audit, changed, processed, deleted = clean(data, current["columns"], payload["rules"])
        reply = {"before": current, "after": profile(new, roles), "audit": audit,
                 "original": samples(data, current["columns"]), "preview": samples(new, current["columns"]),
                 "modified_before": samples(changed, current["columns"]),
                 "modified_after": samples(processed, current["columns"]), "deleted": samples(deleted, current["columns"])}
        if payload["action"] == "clean":
            new.to_csv(OUTPUT / "cleaned.csv", index=False, encoding="utf-8")
            export = new.copy()
            for name in export:
                if current["columns"][name]["sensitive"]:
                    export[name] = export[name].map(lambda x: "[REDACTED]" if pd.notna(x) else None)
                else:
                    export[name] = export[name].map(lambda x: neutralize(x) if isinstance(x, str) else x)
            export.columns = [neutralize(name) for name in export.columns]
            export.to_csv(OUTPUT / "export.csv", index=False, encoding="utf-8-sig")
    else:
        reply = perform_query(data, current["columns"], payload["query"], preview=payload["action"] == "explain")
    (OUTPUT / "result.json").write_text(json.dumps(reply, ensure_ascii=False, allow_nan=False), "utf-8")


def neutralize(text):
    return "[REDACTED]" if EMAIL.search(text) else "'" + text if FORMULA.search(text.lstrip()) else text


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, sqlite3.Error):
        print("COPILOT_INVALID_OR_BOUNDED_INPUT", flush=True)
        raise SystemExit(2) from None
