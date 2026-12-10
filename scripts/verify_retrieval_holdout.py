"""Validate new question labels against the frozen corpus without executing retrieval."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path


def read_tsv(path):
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file, delimiter="\t"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--queries", required=True, type=Path)
    parser.add_argument("--historical", required=True, type=Path, nargs="+")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    rows = read_tsv(args.queries)
    historical = [row for path in args.historical for row in read_tsv(path)]
    known_titles = {row["relevant_title"] for row in historical if row["relevant_title"]}
    seen = {row[key].strip().casefold() for row in historical for key in ("english_query", "chinese_query")}
    by_title = defaultdict(list)
    with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        for metadata, doc, chunk, excerpt, start, end in db.execute("""
            SELECT d.metadata,d.document_id,c.chunk_id,c.excerpt,c.first_line,c.last_line
            FROM corpus_chunks c JOIN corpus_documents d USING(document_id) ORDER BY c.first_line,c.chunk_id
        """):
            info = json.loads(metadata)
            by_title[info["title"]].append((info, doc, chunk, excerpt, start, end))
    counts, checked = Counter(), []
    for i, row in enumerate(rows, 1):
        title = row["relevant_title"]
        for field in ("english_query", "chinese_query"):
            query = row[field].strip().casefold()
            if not query or query in seen:
                parser.error(f"Pair {i} has an empty or duplicate query")
            seen.add(query)
        record = {"pair": i, "title": title, "classification": "corpus_scope_negative"}
        if title:
            matches = by_title[title]
            if title in known_titles or len({r[1] for r in matches}) != 1:
                parser.error(f"Pair {i}: historical, missing, or ambiguous title: {title}")
            known_titles.add(title)
            anchor = row["anchor"].strip().casefold()
            matched = next((r for r in matches if anchor and anchor in r[3].casefold()), None)
            if matched is None:
                parser.error(f"Pair {i} anchor missing in {title}")
            info, doc, chunk, _, start, end = matched
            record.update(classification="pinned_primary_document", anchor=row["anchor"], document_id=doc,
                          chunk_id=chunk, source_url=f"{info['source_url']}#L{start}-L{end}",
                          content_sha256=info["content_sha256"], version=info["version"],
                          repository=info["repository"], license=info["license"])
            counts[info["repository"]] += 1
        checked.append(record)
    result = {"labeling": "Developer-prepared source-based judgments; independent human review pending",
              "sha256": hashlib.sha256(args.queries.read_bytes()).hexdigest(), "queries": len(rows) * 2,
              "answerable_queries": sum(counts.values()) * 2, "pairs_by_repository": dict(counts),
              "rows": checked}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(f"Verified {sum(counts.values())} independent primary source pairs across {len(counts)} repositories")


if __name__ == "__main__":
    main()
