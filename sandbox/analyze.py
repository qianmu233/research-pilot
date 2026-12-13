"""Registered deterministic CSV/XLSX analysis. Runs only in the Sandbox image."""
from __future__ import annotations

import json
import math
import time
import zipfile
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

SOURCE = Path("/input")
OUTPUT = Path("/output")
MAX_ROWS = 20_000
MAX_COLUMNS = 64


def load_data(path, *, preserve_text=False):
    options = {"dtype": object, "keep_default_na": False, "na_values": [""]} if preserve_text else {}
    if path.suffix == ".csv":
        return pd.read_csv(path, encoding="utf-8-sig", nrows=MAX_ROWS + 1, **options)
    if path.suffix != ".xlsx":
        raise ValueError("UNSUPPORTED_FILE_FORMAT")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > 500 or sum(member.file_size for member in members) > 48 * 1024 * 1024:
            raise ValueError("XLSX_EXPANSION_LIMIT")
    return pd.read_excel(path, sheet_name=0, engine="openpyxl", nrows=MAX_ROWS + 1, **options)


def clean_value(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def aggregate(data, groups, value, limit=30):
    numeric = pd.to_numeric(data[value], errors="coerce").replace([np.inf, -np.inf], np.nan)
    frame = pd.DataFrame({"key": groups, "quantity": numeric}).dropna()
    grouped = frame.groupby("key", sort=True)["quantity"].agg(["count", "sum", "mean"])
    rows = [{"key": str(key)[:120], **{name: clean_value(row[name]) for name in ("count", "sum", "mean")}}
            for key, row in grouped.head(limit).iterrows()]
    return {"rows": rows, "included_input_rows": len(frame), "excluded_input_rows": len(data) - len(frame),
            "total_groups": len(grouped), "omitted_groups": max(0, len(grouped) - limit)}


def analyze(data, plan):
    if len(data) > MAX_ROWS or len(data.columns) > MAX_COLUMNS or len(data.columns) == 0:
        raise ValueError("TABLE_DIMENSION_LIMIT")
    data.columns = [str(name).strip()[:120] for name in data.columns]
    if len(set(data.columns)) != len(data.columns) or not all(data.columns):
        raise ValueError("TABLE_COLUMN_NAMES_INVALID")
    raw_rows = len(data)
    for column in data.select_dtypes(include=["object", "string"]):
        data[column] = data[column].map(lambda value: value.strip() or None if isinstance(value, str) else value)
    data = data.replace([np.inf, -np.inf], np.nan).drop_duplicates(ignore_index=True)
    numeric = {}
    for column in data.select_dtypes(include="number"):
        series = data[column]
        numeric[column] = {name: clean_value(value) for name, value in series.describe().items()}
    result = {"raw_rows": raw_rows, "rows": len(data), "duplicates_removed": raw_rows - len(data),
              "columns": {name: str(dtype) for name, dtype in data.dtypes.items()},
              "missing_values": {name: int(count) for name, count in data.isna().sum().items()},
              "statistics": numeric, "sheet_index": 0 if plan["format"] == "xlsx" else None,
              "warnings": []}
    value = plan.get("value")
    for name in ("group", "date"):
        field = plan.get(name)
        if not field:
            continue
        if value not in data.columns or field not in data.columns:
            result["warnings"].append(f"{name.upper()}_COLUMN_NOT_FOUND")
            continue
        groups = data[field]
        if name == "date":
            units = {"day": "%Y-%m-%d", "month": "%Y-%m"}
            parsed = pd.to_datetime(groups, errors="coerce", utc=True)
            groups = parsed.dt.strftime(units[plan.get("period", "month")])
        result["trend" if name == "date" else "grouped"] = aggregate(data, groups, value)
    return result


def draw(result):
    values = (result.get("trend") or result.get("grouped") or {}).get("rows", [])
    if not values:
        values = [{"key": name, "sum": val} for name, val in result["missing_values"].items()]
    values = values[:20]
    kinds = "Trend" if result.get("trend") else "Group totals" if result.get("grouped") else "Missing values"
    fig, axis = plt.subplots(figsize=(8, 4), layout="constrained")
    axis.bar(range(len(values)), [row["sum"] or 0 for row in values], color="#17606d")
    axis.set_xticks(range(len(values)), [row["key"][:24] for row in values], rotation=30, ha="right")
    axis.set_title(kinds)
    fig.savefig(OUTPUT / "chart.png", dpi=105)
    plt.close(fig)


def main():
    started = time.process_time()
    try:
        plan = json.loads((SOURCE / "plan.json").read_text("utf-8"))
        data = load_data(SOURCE / f"input.{plan['format']}")
        result = analyze(data, plan)
        draw(result)
        peak = Path("/sys/fs/cgroup/memory.peak")
        result["execution_resources"] = {"cpu_seconds": round(time.process_time() - started, 6),
                                         "cgroup_peak_bytes": int(peak.read_text()) if peak.is_file() else None}
        (OUTPUT / "result.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), "utf-8")
        print("TABLE_ANALYSIS_COMPLETE")
    except (KeyError, ValueError, OSError, zipfile.BadZipFile):
        print("TABLE_ANALYSIS_INVALID_INPUT", flush=True)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
