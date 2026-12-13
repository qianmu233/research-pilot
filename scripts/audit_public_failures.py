"""Attribute each frozen v2 reference miss to the earliest observable stage."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path

from scripts.evaluate_public_research import anchors_match, source_matches


def matching(sources, fact):
    return [s for s in sources if source_matches(s, fact["source"])]


def attribution(row, fact, corpus):
    task = row["task"]
    workers = (task.get("progress") or {}).get("subtasks", [])
    cached = matching(corpus, fact)
    available = [s for s in cached if anchors_match(s["excerpt"], fact["anchors"])]
    merged = matching(task["sources"], fact)
    cited = [s for s in merged if anchors_match(s["excerpt"], fact["anchors"])]
    local = [(w, s) for w in workers for s in matching(w["sources"], fact)]
    local_passages = [(w, s) for w, s in local if anchors_match(s["excerpt"], fact["anchors"])]
    seen = {(s["locator"], s["excerpt"]) for s in merged}
    passed = [(w, s) for w, s in local_passages if (s["locator"], s["excerpt"]) in seen]
    used = [(w, s) for w, s in passed if s["source_id"] in w.get("source_ids", [])]
    dimension = fact["dimension"]
    assigned = [w["id"] for w in workers if dimension in w["dimensions"]]
    claims = (task["research"].get("grounding") or {}).get("claims", [])
    source_ids = {s["source_id"] for s in merged}
    related = [c for c in claims if c["source_id"] in source_ids and
               (dimension in c["dimensions"] or anchors_match(c["text"] + c["quote"], fact["anchors"]))]
    if fact["anchor_matched_claims"]:
        stage = "reference_hit"
    elif not cached:
        stage = "reference_document_absent"
    elif any(c["verdict"] == "conflict" for c in related):
        stage = "claim_conflict_flagged"
    elif local_passages and not cited:
        stage = "passage_lost_between_worker_and_writer"
    elif cited and passed and not used and not related:
        stage = "matching_passage_not_selected_by_worker"
    elif cited:
        stage = "matching_passage_in_writer_pool_no_published_hit"
    elif not available:
        stage = "no_single_passage_matches_all_reference_anchors"
    elif workers and not assigned:
        stage = "planned_dimension_missing_or_renamed"
    else:
        stage = "matching_passage_not_retained_by_retrieval"
    return {"dimension": dimension, "expected_source": fact["source"], "category": stage,
            "assigned_workers": assigned, "corpus_reference_passages": len(cached),
            "corpus_full_anchor_passages": len(available), "worker_source_matches": len(local),
            "worker_full_anchor_passages": [{"worker": w["id"], "locator": s["locator"]}
                                            for w, s in local_passages],
            "worker_selected_passages": [s["locator"] for w, s in used],
            "writer_source_matches": [s["locator"] for s in merged],
            "writer_full_anchor_passages": [s["locator"] for s in cited],
            "related_proposals": [{"ordinal": c["ordinal"], "verdict": c["verdict"]} for c in related]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    db = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro")
    with db:
        rows = db.execute("""SELECT d.metadata, c.excerpt FROM corpus_documents d
            JOIN corpus_chunks c ON c.document_id = d.document_id ORDER BY d.source_key""").fetchall()
        hashes = db.execute("SELECT metadata FROM corpus_documents ORDER BY source_key").fetchall()
    db.close()
    corpus = [{"provenance": json.loads(meta), "excerpt": excerpt} for meta, excerpt in rows]
    raw = args.matrix.read_bytes()
    matrix = json.loads(raw)
    corpus_hash = hashlib.sha256("\n".join(json.loads(meta)["content_sha256"]
                                           for (meta,) in hashes).encode()).hexdigest()
    if corpus_hash != matrix["corpus_sha256"]:
        parser.error("Historical corpus snapshot does not match the matrix")
    runs, counts = [], Counter()
    for row in matrix["rows"]:
        task = row["task"]
        review = task["research"].get("review", {})
        grounding = task["research"].get("grounding", {})
        workers = (task.get("progress") or {}).get("subtasks", [])
        facts = [attribution(row, fact, corpus) for fact in row["fact_checks"]]
        counts.update(f["category"] for f in facts)
        runs.append({"case": row["case"], "arm": row["arm"], "task_id": task["id"],
                     "quality": row["quality"], "trace": task["trace"], "facts": facts,
                     "plan_origin": task["research"].get("plan_origin"),
                     "worker_queries": [{"objective": w["objective"], "dimensions": w["dimensions"],
                                         "rounds": w["rounds"]} for w in workers],
                     "single_queries": task["research"].get("retrieval_rounds", []),
                     "review_gaps": review.get("gaps", []), "grounding_gaps": grounding.get("gaps", []),
                     "published_limitations": task["research"].get("report", {}).get("limitations", []),
                     "completion_gate": {"review_sufficient": review.get("sufficient"),
                                         "covered_dimensions": grounding.get("covered_dimensions", []),
                                         "required_dimensions": grounding.get("required_dimensions", [])},
                     "supplements": row["supplement_rounds"],
                     "worker_candidates_before_truncation_unavailable": True})
    summary = {"source_sha256": hashlib.sha256(raw).hexdigest(), "corpus_sha256": corpus_hash,
               "runs": runs, "reference_outcomes": counts,
               "interpretation": "Exact source and reference-pattern evidence, not a semantic or human verdict."}
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(dict(counts))


if __name__ == "__main__":
    main()
