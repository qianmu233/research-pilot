"""Publish only provenance, measured counters, query paths and checked quote locations."""

import json
import sqlite3
from pathlib import Path

ROOT = Path("data/context-trial")
OUT = Path("docs/demo/context")


def write(name, data):
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8", newline="\n")


def read(path):
    return json.loads(path.read_text("utf8"))


def research(folder, mode):
    record = read(folder / (mode + ".json"))
    task = record["task"]
    view = task["research"]
    docs = {item["source_id"]: item for item in task["sources"]}
    events = task["model_events"]
    with sqlite3.connect(f"file:{folder}/tasks.sqlite3?mode=ro", uri=True) as db:
        citations = []
        for claim in view["report"]["claims"]:
            source = docs[claim["source_id"]]
            (text,) = db.execute(
                "SELECT excerpt FROM corpus_chunks WHERE chunk_id=? AND document_id=?",
                (source["chunk_id"], source["document_id"]),
            ).fetchone()
            citations.append(
                {
                    "source": source["locator"],
                    "claim": claim["text"],
                    "exact": claim["quote"] in text and claim["quote"] in source["excerpt"],
                }
            )
    workers = task["progress"]["subtasks"]
    return {
        "process": record["pid"],
        "task": task["id"],
        "question": task["question"],
        "scope": task["scope"],
        "seconds": record["seconds"],
        "status": task["status"],
        "quality": view["quality"],
        "valid": view["citation_valid"],
        "plan_origin": view["plan_origin"],
        "model": view["model"]["model"],
        "experience": view.get("experience"),
        "trace": task["trace"],
        "worker_queries": {w["id"]: [r["queries"] for r in w["rounds"]] for w in workers},
        "source_lines": [s["provenance"]["first_line"] for s in docs.values()],
        "claims": citations,
        "candidate_count": len(view["grounding"]["claims"]),
        "limitations": view["report"]["limitations"],
        "usage": task["usage"],
        "before": sum(e["context"]["before"] for e in events if "context" in e),
        "after": sum(e["context"]["after"] for e in events if "context" in e),
        "events": events,
    }


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    results = {
        mode: research(ROOT, mode) for mode in ("seed", "control", "compact", "guided", "focused")
    }
    results["focused_encoding_error"] = results.pop("focused")
    results["focused"] = research(Path("data/context-replication"), "focused")
    results["seed"]["before"] = results["seed"]["after"] = None
    write("runs.json", results)
    write("cache.json", read(Path("data/context-idle/cache.json")))
    for name, row in results.items():
        print(
            name,
            row["task"],
            row["quality"],
            row["seconds"],
            row["before"],
            row["after"],
            row["usage"]["input_tokens"],
            row["usage"]["output_tokens"],
            sum(x["exact"] for x in row["claims"]),
            len(row["claims"]),
            row["source_lines"],
        )
    write("approval.json", read(ROOT / "approval.json"))
    write("co_load.json", read(Path("data/context-cache-final/cache.json")))
    write("semantic.json", read(ROOT / "semantic.json"))
    write("preflight.json", read(ROOT / "cache-mismatch.json"))
    write("first-cache.json", read(ROOT / "cache.json"))
