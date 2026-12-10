"""Build a blinded, offline review page and a separately stored decoding key."""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path


def read(path):
    return json.loads(path.read_text("utf-8"))


def text_json(payload):
    return json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c").replace(
        ">", "\\u003e").replace("&", "\\u0026")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, nargs="+", required=True)
    parser.add_argument("--reference-audit", type=Path, nargs="+", required=True)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=310762)
    args = parser.parse_args()
    references = {(item["case"], item["dimension"]): item["matched_sources"]
                  for path in args.reference_audit for item in read(path)["rows"]}
    reports = [(path.name, row) for path in args.matrix for row in read(path)["rows"]]
    random.Random(args.seed).shuffle(reports)
    blind, key = [], []
    for index, (file, row) in enumerate(reports, 1):
        ident = f"RP-{index:03d}"
        task = row["task"]
        sources = {s["source_id"]: s for s in task["sources"]}
        report = task["research"].get("report", {})
        audit = task["research"].get("grounding") or {}
        claims = audit.get("claims", report.get("claims", []))
        data = []
        for ordinal, claim in enumerate(claims, 1):
            source = sources.get(claim["source_id"], {})
            metadata = source.get("provenance") or {}
            data.append({"id": ordinal, "text": claim["text"], "quote": claim["quote"],
                         "source_id": claim["source_id"], "url": source.get("locator"),
                         "title": source.get("title"), "version": metadata.get("version"),
                         "repository": metadata.get("repository"), "license": metadata.get("license"),
                         "license_url": metadata.get("license_url"),
                         "document_id": source.get("document_id"), "context": source.get("excerpt"),
                         "automatic": claim.get("verdict"), "automatic_reason": claim.get("reason")})
        blind.append({"id": ident, "question": task["question"], "scope": task["scope"],
                      "report": task.get("report"), "claims": data,
                      "facts": [{"dimension": fact["dimension"], "text": fact["fact"],
                                 "sources": references.get((row["case"], fact["dimension"]), [])}
                                for fact in row["fact_checks"]]})
        key.append({"review_id": ident, "matrix": file, "case": row["case"], "arm": row["arm"],
                    "original_task_id": task["id"]})
    content = args.template.read_text("utf-8").replace("REVIEW_DATA_PLACEHOLDER", text_json(blind), 1)
    args.output.write_text(content, "utf-8", newline="\n")
    args.key.write_text(json.dumps({"seed": args.seed, "rows": key}, ensure_ascii=False, indent=2) + "\n",
                        "utf-8", newline="\n")
    print(f"Prepared {len(blind)} blinded reports; no human verdicts entered")


if __name__ == "__main__":
    main()
