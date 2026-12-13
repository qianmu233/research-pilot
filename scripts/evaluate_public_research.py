"""Compare four orchestrations against predeclared public-source facts."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/public_research_v1"
ARMS = ("A_single", "B_fixed", "C_dynamic", "D_supplement")
CONTROLLED_ARMS = ("B_generic", "E_controlled")


def source_matches(source: dict, target: str) -> bool:
    info = source.get("provenance") or {}
    if ":" in target:
        repo, target = target.split(":", 1)
        if info.get("repository") != repo:
            return False
    path = info.get("path", "")
    return path.startswith(target) if target.endswith("/") else path.endswith(target)


def anchors_match(text: str, anchors: list[str]) -> bool:
    return all(re.search(anchor, text, re.IGNORECASE) for anchor in anchors)


def evaluate(task, case, max_calls):
    report = task["research"].get("report", {})
    claims = report.get("claims", [])
    sources = {item["source_id"]: item for item in task["sources"]}
    citations = []
    for claim in claims:
        source = sources.get(claim["source_id"], {})
        quote_valid = bool(claim["quote"] and claim["quote"] in source.get("excerpt", ""))
        citations.append({"source_id": claim["source_id"], "exact_quote": quote_valid,
                          "official_locator": bool(source.get("provenance"))})
    facts, matched_dimensions = [], set()
    for fact in case["reference_facts"]:
        retrieved = [key for key, item in sources.items() if source_matches(item, fact["source"])]
        matched = [i + 1 for i, claim in enumerate(claims) if citations[i]["exact_quote"]
                   and claim["source_id"] in retrieved
                   and anchors_match(claim["text"] + "\n" + claim["quote"], fact["anchors"])]
        exact_passage = [i + 1 for i in matched if anchors_match(claims[i - 1]["quote"], fact["anchors"])]
        if matched:
            matched_dimensions.add(fact["dimension"])
        facts.append({**fact, "retrieved_ids": retrieved, "anchor_matched_claims": matched,
                      "quote_only_matched_claims": exact_passage})
    attempts = task["model_events"]
    tokens = [row.get("total_tokens") for row in attempts if isinstance(row.get("total_tokens"), int)]
    grounding = task["research"].get("grounding")
    return {
        "status": task["status"], "quality": task["research"].get("quality") or report.get("answer_status"),
        "error_code": task["error_code"], "total_claims": len(claims),
        "valid_citations": sum(row["exact_quote"] and row["official_locator"] for row in citations),
        "official_document_coverage": sum(bool(row["retrieved_ids"]) for row in facts),
        "reference_anchor_coverage": sum(bool(row["anchor_matched_claims"]) for row in facts),
        "quote_anchor_coverage": sum(bool(row["quote_only_matched_claims"]) for row in facts),
        "reference_facts": len(facts), "dimensions_with_reference_match": sorted(matched_dimensions),
        "total_dimensions": len(case["dimensions"]), "limitations": len(report.get("limitations", [])),
        "model_calls_reserved": task["model_calls"],
        "known_total_tokens": sum(tokens) if tokens else None,
        "attempts_without_token_usage": len(attempts) - len(tokens),
        "over_budget": task["model_calls"] > max_calls,
        "provider_reported_usage": task["usage"], "citations": citations, "fact_checks": facts,
        "grounding": (dict(Counter(claim["verdict"] for claim in grounding["claims"]))
                      if grounding is not None else None),
        "supplement_rounds": sum(node.startswith("supplement:") for node in task["trace"]),
        "failed_attempts": sum(event["status"] != "completed" for event in attempts),
        "human_review": "pending",
        **({"strict_complete": task["research"].get("quality") == "full"
                              and all(f["anchor_matched_claims"] for f in facts)
                              and all(c["exact_quote"] and c["official_locator"] for c in citations),
            "verified_dimension_count": len(set((grounding or {}).get("covered_dimensions", []))
                                            & set(case["dimensions"])),
            "verified_entity_count": len((grounding or {}).get("covered_entities", []))}
           if "progress" in task or grounding else {}),
    }


def run(runtime, case, arm):
    strategy = {"B_generic": "generic_fixed", "E_controlled": "controlled"}.get(arm, "legacy")
    options = ResearchOptions(supplements=int(arm in {"D_supplement", "E_controlled"}), strategy=strategy,
                              cloud_consent=runtime.settings.model_backend == "deepseek",
                              fixed_plan=case["fixed_plan"] if arm == "B_fixed" else None)
    request = CreateTask(question=case["question"], mode="single" if arm == "A_single" else "multi",
                         scope="维度：" + "、".join(case["dimensions"]) +
                         "。注明文档适用版本，说明证据缺口与需要实测的问题。", options=options)
    task_id = runtime.create_task(request)
    start = time.perf_counter()
    runtime.run_task(task_id)
    task = runtime.get_task(task_id)
    before = None
    if task["phase"] == "waiting_for_retry":
        before = task
        runtime.run_task(task_id)
        task = runtime.get_task(task_id)
    row = evaluate(task, case, runtime.settings.max_model_calls)
    row.update(case=case["id"], arm=arm, elapsed_seconds=round(time.perf_counter() - start, 3),
               task=task, before_retry=before)
    print(case["id"], arm, row["status"], row["model_calls_reserved"], row["known_total_tokens"],
          row["elapsed_seconds"], row["error_code"], flush=True)
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, default=ROOT / "tasks.json")
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--arms", nargs="+", choices=(*ARMS, *CONTROLLED_ARMS), default=ARMS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-mock", action="store_true")
    parser.add_argument("--max-estimated-usd", type=float)
    parser.add_argument("--resume-output", action="store_true")
    parser.add_argument("--stop-after", type=int, help="Limit new runs in this invocation")
    args = parser.parse_args()
    cfg = Settings.from_env()
    if cfg.model_backend not in {"ollama", "deepseek"} and not (cfg.model_backend == "mock" and args.allow_mock):
        parser.error("Select local Ollama, DeepSeek with an estimated cost cap, or explicitly requested Mock")
    if not cfg.corpus_enabled or not cfg.workbench_mode or cfg.search_backend != "none":
        parser.error("Enable the local public corpus and workbench, with external search disabled")
    dataset = args.tasks.read_bytes()
    cases = json.loads(dataset)["tasks"]
    for case in cases:
        for fact in case["reference_facts"]:
            for anchor in fact["anchors"]:
                try:
                    re.compile(anchor)
                except re.error as exc:
                    parser.error(f"{case['id']} has an invalid reference anchor: {exc}")
        if "????????" in case["question"]:
            parser.error(f"{case['id']} appears to contain a damaged question encoding")
    if args.cases:
        selected = set(args.cases)
        cases = [case for case in cases if case["id"] in selected]
        if len(cases) != len(selected):
            parser.error("Unknown research case")
    if args.stop_after is not None and args.stop_after <= 0:
        parser.error("--stop-after must be positive")
    if args.output.exists() and not args.resume_output:
        parser.error("Use a fresh output path or pass --resume-output")
    run_cap_usd = None
    if cfg.model_backend == "deepseek":
        # Application estimate using the official Flash peak, uncached price.
        run_cap_usd = cfg.max_model_calls * (
            cfg.model_context_tokens * .30 + cfg.model_output_tokens * 1.20
        ) / 1_000_000
        ceiling = run_cap_usd * len(cases) * len(args.arms)
        if not args.max_estimated_usd or not 0 < ceiling <= args.max_estimated_usd <= 20:
            parser.error(f"Set --max-estimated-usd for the matrix ceiling of USD {ceiling:.4f} (maximum 20)")
        try:
            with httpx.Client(base_url="https://api.deepseek.com", timeout=10, trust_env=False,
                              headers={"Authorization": f"Bearer {cfg.model_api_key}"}) as client:
                listing = client.get("/models").raise_for_status().json()
                balance = client.get("/user/balance").raise_for_status().json()
            if not balance.get("is_available") or cfg.model_name not in {row["id"] for row in listing["data"]}:
                parser.error("DeepSeek account is unavailable or does not list the configured model")
        except (httpx.HTTPError, ValueError, KeyError):
            parser.error("DeepSeek account/model preflight failed")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    runtime = ResearchRuntime(cfg)
    try:
        docs = runtime.corpus.documents()
        if not docs:
            parser.error("The corpus is empty")
        result = {"started_at": datetime.now(UTC).isoformat(), "provider": cfg.model_backend,
                  "model": runtime.model_identity, "task_dataset_sha256": hashlib.sha256(dataset).hexdigest(),
                  "corpus": runtime.corpus.summary(),
                  "corpus_sha256": hashlib.sha256("\n".join(d["content_sha256"] for d in docs).encode()).hexdigest(),
                  "configuration": {"retrieval": cfg.retrieval_backend, "rerank": cfg.corpus_rerank,
                                    "target_project": cfg.corpus_targeting,
                                    "evidence_quality": cfg.evidence_quality,
                                    "task_token_limit": cfg.task_max_token_units,
                                    "task_estimated_cost_limit_usd": cfg.task_max_estimated_usd,
                                    "model_calls": cfg.max_model_calls, "step_timeout_s": cfg.step_timeout_seconds,
                                    "task_timeout_s": cfg.task_timeout_seconds, "top_k": cfg.retrieval_top_k,
                                    "rounds": cfg.max_rounds, "max_sources": cfg.max_sources,
                                    "input_context": cfg.model_context_tokens,
                                    "output_tokens": cfg.model_output_tokens,
                                    "concurrency": cfg.multi_max_concurrency},
                  "planned_runs": len(cases) * len(args.arms), "rows": []}
        result["plan"] = [[case["id"], arm] for case in cases for arm in args.arms]
        result["configuration"]["estimated_peak_ceiling_per_run_usd"] = run_cap_usd
        if args.output.exists():
            previous = json.loads(args.output.read_text("utf-8"))
            for field in ("provider", "model", "task_dataset_sha256", "corpus_sha256", "configuration", "plan"):
                if previous.get(field) != result[field]:
                    parser.error(f"Cannot resume a matrix with modified {field}")
            result = previous
        completed = {(row["case"], row["arm"]) for row in result["rows"]}
        produced = 0
        for case in cases:
            for arm in args.arms:
                if (case["id"], arm) in completed:
                    continue
                result["rows"].append(run(runtime, case, arm))
                result["statuses"] = dict(Counter(row["status"] for row in result["rows"]))
                partial = args.output.with_suffix(".partial")
                partial.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
                partial.replace(args.output)
                produced += 1
                if args.stop_after == produced:
                    return 0
    finally:
        runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
