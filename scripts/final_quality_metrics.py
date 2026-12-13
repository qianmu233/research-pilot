"""Compute quality and cost from frozen runs and corresponding local corpus snapshots."""
from pathlib import Path
from scripts import context_deepseek_results as results
from scripts.final_quality_trial import trial, HOLDOUT

CORE = {"defer": "#L1904-L1905", "retry": "#L1272-L1293"}


def measure(name):
    payload = trial.read(trial.OUT / name / "run.json")
    case = name.split("/")[-1]
    results.LAB = trial.LAB / ("holdout" if case in HOLDOUT else Path(name).parent)
    checked = results.summarize_case(case, payload)
    t = payload["task"]
    r = t["research"]
    a = r["grounding"]
    fix = r.get("report_revision", {})
    initial = fix.get("before", a)
    core = CORE.get(case, "#L2165-L2185")
    quotes = checked["validator"]["final_claim_quotes"]
    assert len(quotes) == sum(c["verdict"] == "supported" for c in a["claims"])
    return dict(
        task_id=t["id"], question=t["question"], model=checked["returned_models"], quality=r["quality"],
        verified=a["status"], claims=len(a["claims"]), supported=len(quotes),
        before_claims=len(initial["claims"]), before_supported=sum(c["verdict"] == "supported" for c in initial["claims"]),
        exact=sum(q["exact"] for q in quotes), dimensions=len(a["required_dimensions"]),
        covered=len(a["covered_dimensions"]), core=core,
        core_found=int(any(s["locator"].endswith(core) for s in t["sources"])),
        core_cited=int(any(q["locator"].endswith(core) for q in quotes)),
        searches=len(fix.get("queries", [])) + r["review"].get("dispatched", 0),
        revision=fix.get("status", "none"), edits=len(fix.get("changes", [])),
        accepted=int(fix.get("accepted", False)), changes=fix.get("changes", []),
        gaps=a["gaps"], review_gaps=r["review"]["gaps"],
        rejected=[c["reason"] for c in a["claims"] if c["verdict"] != "supported"],
        calls=len(payload["transport"]["requests"]), seconds=payload["wall_seconds"],
        peak_usd=t["usage"]["estimated_usd_upper"], input=t["usage"]["input_tokens"],
        output=t["usage"]["output_tokens"], exact_checks=quotes,
        skips=sum(s["error_code"] == "WORKER_CONTEXT_LIMIT" for s in t["progress"]["subtasks"]),
        fallback=int(r["writer_used_extractive_fallback"]),
    )


def main():
    metrics = {}
    for group, names in {"pilot": ["pilot/focused", "verify/control", "gate/focused"],
                         "probe": ["probe/control", "probe/compact"],
                         "replay": trial.CASES, "independent": HOLDOUT}.items():
        if group == "pilot":
            names = [name for name in names if (trial.OUT / name / "run.json").exists()]
        rows = {name: measure(name) for name in names}
        totals = {k: round(sum(row[k] for row in rows.values()), 8)
                  for k in next(iter(rows.values())) if isinstance(next(iter(rows.values()))[k], (int, float))}
        totals["full"] = sum(r["quality"] == "full" for r in rows.values())
        metrics[group] = dict(totals=totals, rows=rows)
        print(group, totals)
        for name, r in rows.items():
            print(name, *(r[k] for k in ("quality", "supported", "claims", "covered", "core_found",
                                         "core_cited", "revision", "edits", "calls", "seconds", "input", "output")))
    trial.write(trial.OUT / "metrics.json", metrics)


if __name__ == "__main__":
    main()
