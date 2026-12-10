"""Rebuild cited passages from original sources and verify version, lines, and exact excerpts."""
from __future__ import annotations

import argparse
import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from research_pilot.corpus import sha256, split_document


def audit(runs: list[dict], cache: Path) -> dict:
    @lru_cache(maxsize=128)
    def original(repository: str, revision: str, path: str, expected_hash: str) -> dict:
        raw_url = f"https://raw.githubusercontent.com/{repository}/{revision}/{quote(path)}"
        item = json.loads((cache / f"{sha256(raw_url.encode())}.json").read_text("utf-8"))
        raw = item["raw"].encode("utf-8")
        if item["url"] != raw_url or sha256(raw) != expected_hash:
            raise ValueError("CITED_SOURCE_HASH_MISMATCH")
        chunks = split_document(raw.decode("utf-8-sig"), html_source=path.endswith(".html"))
        return {(c["first_line"], c["last_line"], c["excerpt"]): c for c in chunks}

    audited = []
    for run in runs:
        task = run["task"]
        sources = {source["source_id"]: source for source in task["sources"]}
        for ordinal, claim in enumerate(task["research"].get("report", {}).get("claims", []), 1):
            source = sources.get(claim["source_id"]) or {}
            meta = source.get("provenance") or {}
            reason = None
            if not meta:
                reason = "CITED_SOURCE_MISSING_PROVENANCE"
            else:
                try:
                    chunks = original(meta["repository"], meta["revision"], meta["path"], meta["content_sha256"])
                    first, last = meta["first_line"], meta["last_line"]
                    expected = (f"https://github.com/{meta['repository']}/blob/{meta['revision']}/"
                                f"{quote(meta['path'])}#L{first}-L{last}")
                    if expected != source["locator"] or (first, last, source["excerpt"]) not in chunks:
                        reason = "CITED_LINES_MISMATCH"
                    elif not claim["quote"] or claim["quote"] not in source["excerpt"]:
                        reason = "CITED_QUOTE_MISMATCH"
                except (FileNotFoundError, KeyError, ValueError) as exc:
                    reason = type(exc).__name__
            audited.append({"case": run["case"], "arm": run["arm"], "claim": ordinal,
                            "source_id": claim["source_id"], "locator": source.get("locator"),
                            "literal_check": "passed" if reason is None else reason,
                            "semantic_entailment": "unreviewed"})
    return {"run_count": len(runs), "claims": len(audited),
            "verified_source_and_quote": sum(row["literal_check"] == "passed" for row in audited),
            "details": audited}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runs = json.loads(args.results.read_text("utf-8"))["rows"]
    result = audit(runs, args.cache)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(f"Exact raw-source citations: {result['verified_source_and_quote']}/{result['claims']}")
    return int(result["verified_source_and_quote"] != result["claims"])


if __name__ == "__main__":
    raise SystemExit(main())
