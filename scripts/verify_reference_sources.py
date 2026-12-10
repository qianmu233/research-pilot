"""Check preregistered fact anchors in pinned source snapshots before running a matrix."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import quote

from research_pilot.corpus import sha256
from scripts.evaluate_public_research import source_matches


def verify(dataset, indexed, cache):
    checked = []
    for task in dataset["tasks"]:
        for fact in task["reference_facts"]:
            anchors = [re.compile(needle, re.IGNORECASE) for needle in fact["anchors"]]
            evidence = []
            for document in indexed:
                if not source_matches({"provenance": document}, fact["source"]):
                    continue
                path = quote(document["path"])
                url = f"https://raw.githubusercontent.com/{document['repository']}/{document['revision']}/{path}"
                entry = json.loads((cache / f"{sha256(url.encode())}.json").read_text("utf-8"))
                if entry["url"] != url or sha256(entry["raw"].encode()) != document["content_sha256"]:
                    raise ValueError("Reference source cache hash mismatch")
                lines = entry["raw"].splitlines()
                hit_positions = [[i for i, line in enumerate(lines, 1) if anchor.search(line)]
                                 for anchor in anchors]
                if not all(hit_positions):
                    continue
                match = min(
                    (sorted([start]+[min(group, key=lambda line: abs(line-start))
                                    for group in hit_positions[1:]]) for start in hit_positions[0]),
                    key=lambda hit: (hit[-1]-hit[0], hit[0]),
                )
                evidence.append({"source_url": document["source_url"],
                                 "anchor": f"{document['source_url']}#L{match[0]}-L{match[-1]}",
                                 "version": document["version"], "content_sha256": document["content_sha256"],
                                 "line_span": match[-1]-match[0]+1})
            checked.append({"case": task["id"], "dimension": fact["dimension"], "fact": fact["fact"],
                            "matched_sources": evidence, "human_review": "pending"})
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    dataset = args.tasks.read_bytes()
    indexed = json.loads(args.index.read_text("utf-8"))["documents"]
    rows = verify(json.loads(dataset), indexed, args.cache)
    unmatched = [{"case": row["case"], "dimension": row["dimension"]}
                 for row in rows if not row["matched_sources"]]
    output = {"tasks_sha256": sha256(dataset), "facts": len(rows), "unmatched": unmatched, "rows": rows}
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2)+"\n", "utf-8", newline="\n")
    print(f"{len(rows)-len(unmatched)}/{len(rows)} preregistered facts have pinned source anchors", flush=True)
    if unmatched:
        print(json.dumps(unmatched, ensure_ascii=False), flush=True)
    return int(bool(unmatched))


if __name__ == "__main__":
    raise SystemExit(main())
