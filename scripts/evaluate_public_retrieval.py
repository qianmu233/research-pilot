"""Measure document Recall@K, MRR@K and latency for a versioned corpus."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import statistics
import time
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.corpus import CorpusIndex
from research_pilot.retrieval import CorpusSearch
from research_pilot.store import LocalStore
from research_pilot.vector import PgVectorSearch, create_embedding

DEFAULT = Path(__file__).resolve().parents[1] / "benchmarks/public_research_v1/retrieval-pairs.tsv"


def query_rows(path, documents):
    by_title = {}
    for doc in documents:
        by_title.setdefault(doc["title"], []).append(doc)
    rows = []
    with path.open(encoding="utf-8", newline="") as file:
        for item in csv.DictReader(file, delimiter="\t"):
            title = item["relevant_title"]
            relevant = by_title.get(title, []) if title else []
            if title and len(relevant) != 1:
                raise ValueError(f"Missing or ambiguous labeled document: {title}")
            gold = [doc["document_id"] for doc in relevant]
            for lang, field in (("en", "english_query"), ("zh", "chinese_query")):
                rows.append({"id": f"Q{len(rows) + 1:03d}", "language": lang, "query": item[field],
                             "gold": gold, "relevant_title": title,
                             "expected_version": relevant[0]["version"] if relevant else None,
                             "expected_repository": relevant[0]["repository"] if relevant else None})
    return rows


def metrics(rows):
    answered = [r for r in rows if r["gold"]]
    unanswered = [r for r in rows if not r["gold"]]
    output = {"answerable": len(answered), "no_answer": len(unanswered)}
    for k in (1, 3, 5, 10):
        recalls, reciprocal = [], []
        for row in answered:
            ranked = [r["document_id"] for r in row["ranked"][:k]]
            gold = set(row["gold"])
            recalls.append(len(gold.intersection(ranked)) / len(gold))
            reciprocal.append(next((1 / i for i, item in enumerate(ranked, 1) if item in gold), 0))
        output[f"recall@{k}"] = statistics.fmean(recalls) if recalls else None
        output[f"mrr@{k}"] = statistics.fmean(reciprocal) if reciprocal else None
    output["median_ms"] = statistics.median(r["elapsed_ms"] for r in rows) if rows else None
    output["p95_ms"] = sorted(r["elapsed_ms"] for r in rows)[int(0.95 * (len(rows) - 1))] if rows else None
    output["no_answer_with_candidate"] = sum(bool(r["ranked"]) for r in unanswered)
    output["version_mismatch_at_5"] = sum(r.get("version_mismatch_at_5", False) for r in answered)
    for field in ("rerank_ms", "context_chars_at_5", "context_bge_tokens_at_5"):
        values = [r[field] for r in rows if r.get(field) is not None]
        output[f"median_{field}"] = statistics.median(values) if values else None
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, default=DEFAULT)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--small", type=int, default=50)
    parser.add_argument("--keyword-only", action="store_true")
    parser.add_argument("--only-full", action="store_true")
    args = parser.parse_args()
    settings = Settings.from_env()
    store = LocalStore(settings.data_dir / "tasks.sqlite3")
    vector = None
    try:
        corpus = CorpusIndex(store)
        docs = corpus.documents()
        if not args.only_full and not 0 < args.small < len(docs):
            parser.error("--small must be between one and one less than the full corpus size")
        rows = query_rows(args.queries, docs)
        small = sorted(docs, key=lambda doc: hashlib.sha256(doc["source_url"].encode()).digest())[:args.small]
        smaller = {d["document_id"] for d in small}
        comparable = {r["id"] for r in rows if not r["gold"] or set(r["gold"]) <= smaller}
        modes = ["keyword"]
        if not args.keyword_only:
            vector = PgVectorSearch(settings.postgres_dsn,
                                    create_embedding(settings.embedding_cache_dir, settings.embedding_model,
                                                     query_instruction=settings.embedding_query_instruction),
                                    settings.vector_collection, settings.vector_min_score)
            coverage = vector.corpus_coverage([d["document_id"] for d in docs])
            if coverage["documents"] != len(docs):
                parser.error(f"Keyword and vector document scopes differ: {len(docs)} vs {coverage['documents']}")
            modes.extend(["vector", "hybrid", "rerank"])
        search = CorpusSearch(corpus, vector)
        output = {"dataset_sha256": hashlib.sha256(args.queries.read_bytes()).hexdigest(),
                  "questions": len(rows), "corpus": corpus.summary(),
                  "embedding": settings.embedding_model if vector else None,
                  "embedding_min_score": settings.vector_min_score if vector else None,
                  "vector_coverage": coverage if vector else None,
                  "candidate_depth_per_backend": 20, "hardware_processor": platform.processor(),
                  "vector_collection": settings.vector_collection if vector else None, "runs": []}
        subsets = [("full", docs)] if args.only_full else [("small", small), ("full", docs)]
        for label, subset in subsets:
            ids = sorted(doc["document_id"] for doc in subset)
            for mode in modes:
                hits = []
                for row in rows:
                    if label == "small" and row["id"] not in comparable:
                        continue
                    start = time.perf_counter()
                    timing = {}
                    candidates = search.search(row["query"], 10, document_ids=ids, mode=mode, timing=timing)
                    elapsed = (time.perf_counter() - start) * 1000
                    seen = set()
                    ranked = []
                    for item in candidates:
                        if item["document_id"] not in seen:
                            info = item["provenance"]
                            ranked.append({**{key: item[key] for key in ("document_id", "title", "locator", "score")},
                                           "version": info["version"], "repository": info["repository"]})
                        seen.add(item["document_id"])
                    context = [item["excerpt"] for item in candidates[:5]]
                    mismatch = any(item["repository"] == row["expected_repository"] and
                                   item["version"] != row["expected_version"] for item in ranked[:5])
                    context_tokens = (sum(len(vector.embedding.tokenizer.encode(x, add_special_tokens=False).ids)
                                          for x in context) if vector else None)
                    hits.append(row | {"ranked": ranked, "elapsed_ms": round(elapsed, 4),
                                       "version_mismatch_at_5": mismatch, **timing,
                                       "context_chars_at_5": sum(map(len, context)),
                                       "context_bge_tokens_at_5": context_tokens})
                summary = metrics(hits)
                output["runs"].append({"scale": label, "documents": len(subset),
                                       "chunks": sum(d["chunks"] for d in subset), "mode": mode,
                                       "metrics": summary,
                                       "bilingual": {lang: metrics([r for r in hits if r["language"] == lang])
                                                     for lang in ("en", "zh")},
                                       "matched_scale_metrics": metrics([r for r in hits if r["id"] in comparable]),
                                       "rows": hits})
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
                print(label, mode, summary, flush=True)
    finally:
        if vector is not None:
            vector.close()
        store.close()


if __name__ == "__main__":
    main()
