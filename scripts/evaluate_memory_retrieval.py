"""Run the fixed scoped-memory retrieval fixture using lexical and optional cached BGE."""
import argparse
import json
import math
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from research_pilot.memory import MemoryChange, MemoryService, Principal
from research_pilot.vector import ZH_MODEL_NAME, create_embedding


def fixture(text, *, provider="document"):
    return {"memory_type": "semantic", "title": "Retrieval fixture", "content": text, "confidence": .8,
            "evidence_refs": [{"source_id": "S1", "document_id": "fixture", "title": "Test only",
                               "locator": "local:fixture", "quote": text, "version": "1", "provider": provider,
                               "public": provider == "document"}]}


def evaluate(path, cases, embedding):
    source_open = True
    service = MemoryService(path, embedding=embedding, source_access=lambda *_: source_open)
    home = Principal("t1", "p1", "u1")
    actors = {"other_user": Principal("t1", "p1", "u2"), "other_project": Principal("t1", "p2", "u1"),
              "other_tenant": Principal("t2", "p1", "u1")}
    ids = {}
    try:
        data = cases["approved"] | cases["isolated"]
        for key, text in data.items():
            actor = actors.get(key, home)
            item = fixture(text, provider="feishu" if key == "feishu_denied" else "document")
            ident, = service.capture(actor, f"fixture-{key}", [item])
            ids[ident] = key
            if key != "pending":
                service.change(actor, ident, MemoryChange(action="approve"))
            if key == "expired":
                yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
                with service.conn:
                    service.conn.execute("UPDATE memories SET valid_until=? WHERE memory_id=?", (yesterday, ident))
        source_open = False
        probes = [{"query": text, "relevant": [], "probe": key} for key, text in cases["isolated"].items()]
        rows = []
        for case in [*cases["queries"], *probes]:
            start = time.perf_counter()
            recalled, budget = service.recall(home, case["query"], top_k=3, budget=1600)
            elapsed = (time.perf_counter() - start) * 1000
            returned = [ids[x["id"]] for x in recalled]
            hits = sum(x in case["relevant"] for x in returned)
            leakage = sum(x in cases["isolated"] for x in returned)
            rows.append({**case, "returned": returned, "recall_at_3": hits / len(case["relevant"]) if case["relevant"] else None,
                         "precision_at_3": hits / 3, "returned_relevance": hits / len(returned) if returned else 0,
                         "irrelevant": len(returned) - hits, "permission_leaks": leakage,
                         "elapsed_ms": elapsed, "context_token_upper_bound": budget})
        regular = rows[:len(cases["queries"])]
        latency = sorted(r["elapsed_ms"] for r in rows)
        return {"embedding_model": embedding.model_name if embedding else None,
                "embedding_dimension": embedding.dimensions if embedding else None, "top_k": 3, "cases": rows,
                "recall_at_3": mean(r["recall_at_3"] for r in regular if r["recall_at_3"] is not None),
                "precision_at_3": mean(r["precision_at_3"] for r in regular),
                "returned_relevance": mean(r["returned_relevance"] for r in regular),
                "irrelevant_results": sum(r["irrelevant"] for r in regular),
                "permission_leaks": sum(r["permission_leaks"] for r in rows),
                "p95_ms": latency[math.ceil(.95 * len(latency)) - 1],
                "peak_context_token_upper_bound": max(r["context_token_upper_bound"] for r in rows)}
    finally:
        service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lexical-only", action="store_true")
    args = parser.parse_args()
    cases = json.loads(Path("benchmarks/enterprise_memory/cases.json").read_text("utf-8"))
    with TemporaryDirectory() as folder:
        location = Path(folder)
        report = {"lexical": evaluate(location / "lexical.sqlite3", cases, None)}
        if not args.lexical_only:
            report["bge"] = evaluate(location / "bge.sqlite3", cases, create_embedding(Path("data/models"), ZH_MODEL_NAME))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8")
    for name, result in report.items():
        print(name, {key: result[key] for key in ("recall_at_3", "precision_at_3", "permission_leaks", "p95_ms")})
    if any(result["permission_leaks"] for result in report.values()):
        raise SystemExit("Memory scope leak")


if __name__ == "__main__":
    main()
