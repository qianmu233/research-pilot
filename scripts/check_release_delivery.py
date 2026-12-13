"""Read-only check of the previously approved retail delivery. No publish or retry path."""
import json
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from research_pilot.feishu import FeishuAdapter, FeishuConfig, sha
from research_pilot.feishu_delivery import DeliveryService
from scripts.run_skills_demo import load_local_settings


def require(condition, label):
    if not condition:
        raise ValueError(label)


def visible(text):
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def markdown_text(markdown):
    # Only the syntax present in the frozen report. Keep values and order intact.
    lines = []
    for line in markdown.splitlines():
        if line.startswith(("```", "|---")):
            continue
        if line.startswith("|"):
            lines.extend(line.strip("|").split("|"))
        else:
            lines.append(re.sub(r"^(?:#+ |- |\d+\. )", "", line).replace("`", ""))
    return visible("\n".join(lines))


def verify_unique(config, row):
    query = {"logic": "or", "conditions": [
        ["任务 ID", "intersects", row["task_id"]], ["交付编号", "intersects", row["id"]]
    ]}
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run([
            str(config.exe), "--profile", config.profile, "base", "+record-list",
            "--base-token", config.base, "--table-id", config.table,
            "--field-id", "任务 ID", "--field-id", "交付编号",
            "--filter-json", json.dumps(query, ensure_ascii=False),
            "--format", "ndjson", "--output", "./proof.ndjson", "--as", "user"
        ], cwd=work, capture_output=True, timeout=20)
        require(result.returncode == 0, "BASE_QUERY_FAILED")
        records = [json.loads(line) for line in (Path(work) / "proof.ndjson").read_text("utf8").splitlines()]
        require(json.loads(result.stdout)["has_more"] is False and
                [r["record_id"] for r in records] == [row["record_id"]], "BASE_NOT_UNIQUE")


def main():
    receipt = json.loads(Path("docs/demo/release/receipt.json").read_bytes())
    load_local_settings(Path(".env.enterprise-integration-live"))
    cfg = FeishuConfig.from_env()
    db = sqlite3.connect("file:data/enterprise-platform/tasks.sqlite3?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        tid = receipt["fields"]["任务 ID"]
        rows = db.execute("SELECT * FROM feishu_deliveries WHERE task_id=?", (tid,)).fetchall()
        require(len(rows) == 1, "LOCAL_NOT_UNIQUE")
        row = rows[0]
        report = db.execute("SELECT report FROM tasks WHERE id=?", (tid,)).fetchone()[0]
    finally:
        db.close()
    require(cfg.mode == "live" and cfg.identity == row["config_key"], "CONFIG_CHANGED")
    require(row["status"] == "completed" and row["doc_attempts"] == row["base_attempts"] == 1, "CHECK_ATTEMPTS")
    require(sha(report) == receipt["report_sha256"] == row["version"] and
            sha(row["markdown"]) == receipt["markdown_sha256"], "REPORT_CHANGED")
    adapter = FeishuAdapter(cfg)
    plan = json.loads(row["plan"])
    doc = receipt["document_id"]
    require(adapter.find_document(plan["remote_title"], row["id"]) == row["doc_url"] == cfg.url(doc),
            "DOCUMENT_NOT_UNIQUE")
    require(adapter.document_meta(doc)["revision_id"] == receipt["revision"], "REVISION_CHANGED")
    raw = adapter.api("GET", f"docx/v1/documents/{doc}/raw_content")["content"]
    require(sha(raw) == receipt["remote_raw_sha256"] and
            visible(raw.split("\n", 1)[1]) == markdown_text(row["markdown"]), "REMOTE_TEXT_CHANGED")
    record = adapter.api("GET", adapter.base_path() + "/" + receipt["record_id"])["record"]
    require(record["record_id"] == row["record_id"] and
            record["fields"] == receipt["fields"] == DeliveryService.record_fields(row, plan), "BASE_CHANGED")
    verify_unique(cfg, row)
    print("Verified report, Docx revision and text, 7 fields, one document and one record.")


if __name__ == "__main__":
    main()
