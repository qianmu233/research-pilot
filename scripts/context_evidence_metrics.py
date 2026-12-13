"""Compute the context audit and quality metrics from saved DeepSeek run records."""

from collections import Counter
from decimal import Decimal
from math import ceil
from pathlib import Path

from scripts.context_deepseek_experiment import CASES, read, write

ROOT = Path("docs/demo")
FROZEN_EXAMPLE = "#L2165-L2185"


def measure(directory):
    comparison = read(directory / "comparison.json")
    totals = Counter()
    rows = {}
    costs = Decimal(0)
    for case in CASES:
        run = read(directory / case / "run.json")
        task = run["task"]
        research = task["research"]
        audit = research["grounding"]
        events = task["model_events"]
        score = comparison[case]["deepseek"]
        workers = task["progress"]["subtasks"]
        candidate_sources = {
            loc
            for worker in workers
            for turn in worker["rounds"]
            for loc in turn["candidate_locators"]
        }
        assert not any(e >= 400 for e in run["transport"]["response_status_codes"])
        assert (
            run["corpus_manifest"]
            == read(ROOT / "context-deepseek" / case / "run.json")["corpus_manifest"]
        )
        counts = Counter(
            full=int(research["quality"] == "full"),
            candidates=len(audit["claims"]),
            verified=sum(claim["verdict"] != "pending" for claim in audit["claims"]),
            supported=sum(claim["verdict"] == "supported" for claim in audit["claims"]),
            exact_final_quotes=sum(
                ref["exact"] for ref in score["validator"]["final_claim_quotes"]
            ),
            example_retrieved=int(any(loc.endswith(FROZEN_EXAMPLE) for loc in candidate_sources)),
            example_retained=int(
                any(s["locator"].endswith(FROZEN_EXAMPLE) for s in task["sources"])
            ),
            workers=len(workers),
            worker_context_skips=sum(w["error_code"] == "WORKER_CONTEXT_LIMIT" for w in workers),
            writer_fallbacks=int(research["writer_used_extractive_fallback"]),
            validators_reached=int(
                any(e["stage"] == "grounding" and e.get("input_tokens") for e in events)
            ),
            validators_completed=int(audit["status"] == "completed"),
            claim_batches_completed=sum(
                b["phase"] == "claims" and b["status"] == "completed"
                for b in audit.get("batches", [])
            ),
            global_checks_completed=sum(
                b["phase"] == "reconcile" and b["status"] == "completed"
                for b in audit.get("batches", [])
            ),
            calls_reserved=len(events),
            http_requests=len(run["transport"]["requests"]),
            input_tokens=task["usage"]["input_tokens"],
            output_tokens=task["usage"]["output_tokens"],
            ledger_microusd=run["budget_charges"]["peak_microusd_or_reserved"],
        )
        assert counts["supported"] == len(research["report"]["claims"])
        totals.update(counts)
        cost = Decimal(score["estimated_usd_for_reported_usage_off_peak"])
        costs += cost
        rows[case] = {
            **counts,
            "task_id": task["id"],
            "status": task["status"],
            "quality": research["quality"],
            "seconds": run["wall_seconds"],
            "off_peak_estimated_usd": str(cost),
            "verdicts": dict(Counter(c["verdict"] for c in audit["claims"])),
            "priority_evidence": research.get("priority_evidence", []),
            "validator_status": audit["status"],
            "validator_gaps": audit["gaps"],
            "retained_quote_checks": score["validator"]["final_claim_quotes"],
            "node_context_audit": [
                {
                    k: event[k]
                    for k in (
                        "call",
                        "stage",
                        "status",
                        "subtask_id",
                        "context",
                        "input_tokens",
                        "output_tokens",
                        "error_code",
                        "elapsed_seconds",
                    )
                    if k in event
                }
                for event in events
            ],
            "validator_batch_audit": audit.get("batches", []),
        }
    delays = sorted(r["seconds"] for r in rows.values())
    return {
        "groups": rows,
        "totals": dict(totals),
        "p95_seconds_nearest_rank": delays[ceil(0.95 * len(delays)) - 1],
        "off_peak_estimated_usd": str(costs),
    }


if __name__ == "__main__":
    output = ROOT / "context-evidence-fix"
    write(
        output / "metrics.json",
        {
            "original_deepseek": measure(ROOT / "context-deepseek"),
            "fixed_deepseek": measure(output),
        },
    )
