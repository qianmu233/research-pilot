"""Summarize real replay records and verify final quotes against frozen SQLite sources."""

import json
import sqlite3
from decimal import Decimal

from scripts.context_deepseek_experiment import BASELINE, CASES, LAB, OUT, read, write

API_ERRORS = {
    "MODEL_AUTHENTICATION_FAILED",
    "MODEL_PERMISSION_DENIED",
    "MODEL_CONNECTION_ERROR",
    "MODEL_SERVER_ERROR",
    "MODEL_HTTP_ERROR",
    "MODEL_RATE_LIMITED",
    "MODEL_TIMEOUT",
}


def summarize_case(case, payload):
    task = payload["task"]
    view = task["research"]
    sources = {s["source_id"]: s for s in task["sources"]}
    final = (view.get("report") or {}).get("claims", [])
    audit = view.get("grounding") or {}
    audit_candidates = audit.get("claims", [])
    against_corpus = []
    candidate_quotes = []
    with sqlite3.connect(
        (LAB / case / "tasks.sqlite3").resolve().as_uri() + "?mode=ro", uri=True
    ) as db:
        for claim, checks in [
            *((claim, against_corpus) for claim in final),
            *((claim, candidate_quotes) for claim in audit_candidates),
        ]:
            source = sources.get(claim["source_id"], {})
            frozen = db.execute(
                "SELECT excerpt FROM corpus_chunks WHERE document_id=? AND chunk_id=?",
                (source.get("document_id"), source.get("chunk_id")),
            ).fetchone()
            quote = claim["quote"]
            checks.append(
                {
                    "source_id": claim["source_id"],
                    "locator": source.get("locator"),
                    "exact": bool(
                        quote and frozen and quote in frozen[0] and quote in source["excerpt"]
                    ),
                }
            )
    workers = (task.get("progress") or {}).get("subtasks") or []
    events = task["model_events"]
    counts = {}
    for entry in audit.get("claims", []):
        verdict = entry["verdict"]
        counts[verdict] = counts.get(verdict, 0) + 1
    known = [e for e in events if "input_tokens" in e and "output_tokens" in e]
    cache_input = sum(e.get("cache_read_input_tokens") or 0 for e in known)
    input_tokens = sum(e["input_tokens"] for e in known)
    output_tokens = sum(e["output_tokens"] for e in known)
    peak_cost = (
        cache_input * Decimal("0.006")
        + (input_tokens - cache_input) * Decimal("0.30")
        + output_tokens * Decimal("1.20")
    ) / 1_000_000
    http_attempts = len(payload["transport"]["requests"])
    context_blocks = [e["stage"] for e in events if e.get("error_code") == "ContextBudgetExceeded"]
    return {
        "task": task["id"],
        "task_status": task["status"],
        "report_exists": bool(task["report"]),
        "quality": view.get("quality"),
        "model": view.get("model", {}).get("model"),
        "returned_models": sorted({e["response_model"] for e in events if e.get("response_model")}),
        "seconds": payload["wall_seconds"],
        "calls_reserved": len(events),
        "http_requests_attempted": http_attempts,
        "http_responses": payload["transport"]["response_status_codes"],
        "known_usage_calls": len(known),
        "ledger_events_without_usage": len(events) - len(known),
        "pre_dispatch_context_blocks": context_blocks,
        "http_attempts_without_usage": http_attempts - len(known),
        "input_tokens": task["usage"]["input_tokens"],
        "output_tokens": task["usage"]["output_tokens"],
        "cache_read_input_tokens": cache_input,
        "estimated_usd_for_reported_usage_at_peak": str(peak_cost) if known else None,
        "estimated_usd_for_reported_usage_off_peak": str(peak_cost / 2) if known else None,
        "conservative_charges_including_unknown": payload["budget_charges"],
        "guard_size_unit": "utf8_byte_bound",
        "guard_before": sum(e["context"]["before"] for e in events if e.get("context")),
        "guard_after": sum(e["context"]["after"] for e in events if e.get("context")),
        "guard_measured_calls": sum(bool(e.get("context")) for e in events),
        "planner": {
            "origin": view.get("plan_origin"),
            "requirements": view.get("requirements"),
            "experience": view.get("experience"),
        },
        "retriever": {
            "source_count": len(sources),
            "source_lines": sorted(
                {s["provenance"]["first_line"] for s in sources.values() if s.get("provenance")}
            ),
            "tool_errors": task["tool_errors"],
        },
        "workers": [
            {
                "id": w.get("id") or w.get("subtask_id"),
                "status": w["status"],
                "initial_queries": w["initial_queries"],
                "rounds": w["rounds"],
                "facts": len(w.get("facts") or []),
                "error": w.get("error_code"),
            }
            for w in workers
        ],
        "writer": {
            "extractive_fallback": view.get("writer_used_extractive_fallback"),
            "limitations": (view.get("report") or {}).get("limitations"),
        },
        "validator": {
            "status": audit.get("status"),
            "verdict_counts": counts,
            "covered_dimensions": audit.get("covered_dimensions"),
            "required_dimensions": audit.get("required_dimensions"),
            "gaps": audit.get("gaps"),
            "citation_valid": view.get("citation_valid"),
            "final_claim_quotes": against_corpus,
            "candidate_claim_quotes": candidate_quotes,
        },
        "errors": [
            {
                "stage": e["stage"],
                "code": e.get("error_code"),
                "phase": "transport"
                if e.get("error_code") in API_ERRORS
                else "application_or_guard",
            }
            for e in events
            if e["status"] != "completed"
        ],
        "task_error": task.get("error_code"),
    }


def main():
    qwen = read(BASELINE)
    pairs = {}
    for case in CASES:
        old = qwen[case]
        baseline = {
            "task": old["task"],
            "quality": old["quality"],
            "seconds": old["seconds"],
            "input_tokens": old["usage"]["input_tokens"],
            "output_tokens": old["usage"]["output_tokens"],
            "calls_reserved": len(old["events"]),
            "cited_quotes": len(old["claims"]),
            "exact_quotes": sum(c["exact"] for c in old["claims"]),
            "source_lines": old["source_lines"],
            "experience": old["experience"],
        }
        path = OUT / case / "run.json"
        pairs[case] = {
            "qwen": baseline,
            "deepseek": summarize_case(case, read(path)) if path.is_file() else None,
            "historical_workflow_differs": case in {"guided", "focused_encoding_error"},
        }
    write(OUT / "comparison.json", pairs)
    for case, pair in pairs.items():
        print(
            case,
            json.dumps(
                pair["deepseek"]
                and {
                    k: pair["deepseek"][k]
                    for k in (
                        "quality",
                        "seconds",
                        "calls_reserved",
                        "input_tokens",
                        "output_tokens",
                    )
                }
            ),
        )


if __name__ == "__main__":
    main()
