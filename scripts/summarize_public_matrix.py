"""Summarize a preregistered matrix and export a claim-by-claim human review queue."""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path


def summarize(result: dict, tasks: list[dict]) -> tuple[dict, list[dict]]:
    cases = {case["id"]: case for case in tasks}
    plan = [tuple(entry) for entry in result["plan"]]
    indexed = {(row["case"], row["arm"]): row for row in result["rows"]}
    if len(indexed) != len(result["rows"]) or not indexed.keys() <= set(plan):
        raise ValueError("Matrix contains duplicate or unplanned rows")
    arms, review = {}, []
    for arm in dict.fromkeys(arm for _, arm in plan):
        expected = [case for case, item in plan if item == arm]
        rows = [indexed[(case, arm)] for case in expected if (case, arm) in indexed]
        proposed = Counter()
        for row in rows:
            source_by_id = {item["source_id"]: item for item in row["task"]["sources"]}
            ledger = row["task"]["research"].get("grounding", {}).get("claims", [])
            for claim in ledger:
                source = source_by_id.get(claim["source_id"], {})
                proposed[claim["verdict"]] += 1
                review.append({"case": row["case"], "arm": arm, "task_id": row["task"]["id"],
                               "claim": claim["text"], "quote": claim["quote"], "source_id": claim["source_id"],
                               "source_url": source.get("locator"),
                               "version": (source.get("provenance") or {}).get("version"),
                               "automation_verdict": claim["verdict"], "automation_reason": claim["reason"],
                               "human_verdict": None, "reviewer": None, "review_notes": None})
        total_tokens = sum(row["known_total_tokens"] or 0 for row in rows)
        facts = sum(row["reference_anchor_coverage"] for row in rows)
        arms[arm] = {
            "planned": len(expected), "recorded": len(rows),
            "completed": sum(row["status"] == "completed" for row in rows),
            "full_report": sum(row["quality"] == "full" for row in rows),
            "qualities": dict(Counter(row["quality"] or row["status"] for row in rows)),
            "reference_anchor_hits": facts,
            "reference_fact_denominator": sum(len(cases[case]["reference_facts"]) for case in expected),
            "strict_quote_anchor_hits": sum(row["quote_anchor_coverage"] for row in rows),
            "reference_hits_per_1000_known_tokens": facts * 1000 / total_tokens if total_tokens else None,
            "reference_dimension_hits": sum(len(row["dimensions_with_reference_match"]) for row in rows),
            "dimension_denominator": sum(len(cases[case]["dimensions"]) for case in expected),
            "valid_published_citations": sum(row["valid_citations"] for row in rows),
            "published_claims": sum(row["total_claims"] for row in rows),
            "proposal_verdicts": dict(proposed),
            "model_calls": sum(row["model_calls_reserved"] for row in rows),
            "failed_attempts": sum(row["failed_attempts"] for row in rows),
            "unknown_usage_attempts": sum(row["attempts_without_token_usage"] for row in rows),
            "input_tokens": sum(row["provider_reported_usage"]["input_tokens"] or 0 for row in rows),
            "output_tokens": sum(row["provider_reported_usage"]["output_tokens"] or 0 for row in rows),
            "known_total_tokens": total_tokens,
            "peak_estimated_usd_known_usage": round(sum(
                row["provider_reported_usage"].get("estimated_usd_upper") or 0 for row in rows), 8),
            "seconds_p50": statistics.median(row["elapsed_seconds"] for row in rows) if rows else None,
            "seconds_mean": statistics.fmean(row["elapsed_seconds"] for row in rows) if rows else None,
            "over_budget": sum(row["over_budget"] for row in rows),
            "supplement_rounds": sum(row["supplement_rounds"] for row in rows),
            "plan_fallbacks": sum(row["task"]["research"].get("plan_origin") == "document_catalog_fallback"
                                  for row in rows),
        }
        if any("strict_complete" in row for row in rows):
            arms[arm].update(
                strict_complete=sum(row.get("strict_complete", False) for row in rows),
                audit_dimension_hits=sum(row.get("verified_dimension_count", 0) for row in rows),
                identified_conflict_candidates=proposed["conflict"],
                proposed_claims=sum(proposed.values()),
                human_fact_accuracy=None, human_citation_support=None,
            )
    paired = []
    for case in cases:
        control, treatment = indexed.get((case, "C_dynamic")), indexed.get((case, "D_supplement"))
        if control and treatment:
            paired.append({"case": case, "supplement_rounds": treatment["supplement_rounds"],
                           "reference_hit_delta": treatment["reference_anchor_coverage"]
                           - control["reference_anchor_coverage"],
                           "token_delta_known": (treatment["known_total_tokens"] or 0)
                           - (control["known_total_tokens"] or 0),
                           "seconds_delta": round(treatment["elapsed_seconds"]-control["elapsed_seconds"], 3)})
    return {"arms": arms, "paired_D_minus_C": paired, "pending_human_review": len(review),
            "actual_billed_usd": None}, review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("tasks", "results", "summary", "review"):
        parser.add_argument(f"--{arg}", required=True, type=Path)
    args = parser.parse_args()
    result = json.loads(args.results.read_text("utf-8"))
    tasks = json.loads(args.tasks.read_text("utf-8"))["tasks"]
    summary, review = summarize(result, tasks)
    for path, value in ((args.summary, summary), (args.review, review)):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
