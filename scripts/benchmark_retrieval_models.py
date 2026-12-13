"""Compare the two pinned BGE models and existing lexical/fusion paths on identical passages."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import random
import time
from collections import Counter
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.corpus import CorpusIndex
from research_pilot.retrieval import CorpusSearch
from research_pilot.store import LocalStore
from research_pilot.vector import (
    MODEL_NAME,
    ZH_MODEL_NAME,
    PgVectorSearch,
    create_embedding,
    model_manifest,
)
from scripts.evaluate_public_retrieval import metrics, query_rows

MODELS = {"en": MODEL_NAME, "zh": ZH_MODEL_NAME}
COLLECTION = "public-retrieval-canonical-v1"
MODES = {"keyword": ("keyword", None), "bge_en": ("vector", "en"), "bge_zh": ("vector", "zh"),
         "rrf_zh": ("hybrid", "zh"), "rrf_zh_rerank": ("rerank", "zh")}


def corpus_passages(store):
    query = """SELECT c.chunk_id,c.document_id,c.excerpt,c.first_line,c.last_line,d.metadata
               FROM corpus_chunks c JOIN corpus_documents d ON d.document_id=c.document_id ORDER BY c.chunk_id"""
    return [(key, doc, text, start, end, json.loads(meta))
            for key, doc, text, start, end, meta in store.conn.execute(query)]


def passage_manifest(rows):
    return {"documents": len({row[1] for row in rows}), "canonical_chunks": len(rows),
            "passage_sha256": hashlib.sha256(json.dumps(
                [[key, doc, text, start, end, meta["content_sha256"]] for key, doc, text, start, end, meta in rows],
                ensure_ascii=False, separators=(",", ":"),
            ).encode()).hexdigest()}


def expected_passages(vector, rows):
    return {f"{vector.collection}:{key}": (doc, meta["title"], meta["source_url"], excerpt)
            for key, doc, excerpt, _, _, meta in rows}


def read_passages(vector, collection):
    return {key: values for key, *values in vector.conn.execute(vector.statement("""
        SELECT chunk_id,doc_id,title,source_ref,content FROM {chunks} WHERE collection=%s
    """), (collection,))}


def verify_passages(vector, expected, *, complete=True):
    present = read_passages(vector, vector.collection)
    if any(expected.get(key) != tuple(values) for key, values in present.items()):
        raise ValueError("Benchmark vector collection contains a different source or passage")
    if complete and len(present) != len(expected):
        raise ValueError(f"{vector.embedding.model_name}: expected {len(expected)} vectors, found {len(present)}")
    return present


def prepare_vectors(vector, rows, old_collection):
    start = time.perf_counter()
    expected = expected_passages(vector, rows)
    present = verify_passages(vector, expected, complete=False)
    todo = set(expected) - set(present)
    reused = {}
    if vector.embedding.model_name == ZH_MODEL_NAME:
        old = read_passages(vector, old_collection)
        for key in sorted(todo):
            source_id = f"{old_collection}:{key.split(':', 1)[1]}~0"
            if expected[key] == tuple(old.get(source_id, ())):
                reused[key] = source_id
        with vector.conn.transaction(), vector.conn.cursor() as cursor:
            cursor.executemany(vector.statement("""
                INSERT INTO {chunks} (chunk_id,doc_id,collection,title,source_ref,content,embedding)
                SELECT %s,doc_id,%s,title,source_ref,content,embedding FROM {chunks}
                WHERE chunk_id=%s AND collection=%s ON CONFLICT (chunk_id) DO NOTHING
            """), [(key, vector.collection, source_key, old_collection) for key, source_key in reused.items()])
    missing = sorted(todo - reused.keys())
    for offset in range(0, len(missing), 96):
        keys = missing[offset:offset + 96]
        embeddings = vector.embedding.documents([expected[key][3] for key in keys])
        with vector.conn.transaction(), vector.conn.cursor() as cursor:
            cursor.executemany(vector.statement("""
                INSERT INTO {chunks} (chunk_id,doc_id,collection,title,source_ref,content,embedding)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (chunk_id) DO NOTHING
            """), [(key, expected[key][0], vector.collection, *expected[key][1:], embedding)
                   for key, embedding in zip(keys, embeddings, strict=True)])
        if offset % (96 * 10) == 0 or offset + 96 >= len(missing):
            print(vector.embedding.model_name, f"encoded {offset + len(keys)}/{len(missing)}", flush=True)
    verify_passages(vector, expected)
    return {"model": vector.embedding.model_name, "already_present": len(present),
            "copied_from_existing_complete_vector_library": len(reused), "newly_encoded": len(missing),
            "canonical_chunks": len(expected), "seconds": round(time.perf_counter() - start, 3)}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    pending.replace(path)


def benchmark(corpus, docs, vectors, args):
    datasets, queries = [], []
    for spec in args.dataset:
        name, path = spec.split("=", 1)
        path = Path(path)
        rows = query_rows(path, docs)
        if any(not r["query"].strip() for r in rows):
            raise ValueError(f"Empty query in {name}")
        datasets.append({"name": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                         "queries": len(rows), "answerable": sum(bool(r["gold"]) for r in rows)})
        queries.extend(dict(r, id=f"{name}-{r['id']}", dataset=name) for r in rows)
    if len({r["id"] for r in queries}) != len(queries):
        raise ValueError("Benchmark datasets must be named uniquely")
    searchers = {name: CorpusSearch(corpus, vectors.get(lang), mode)
                 for name, (mode, lang) in MODES.items()}
    ids = sorted(d["document_id"] for d in docs)
    # A short unrelated warmup uses the same execution path and is outside the denominator.
    for query in ("database configuration reference", "运行环境与配置参数", "API library documentation"):
        for searcher in searchers.values():
            searcher.search(query, 10, document_ids=ids)
    ordered = queries[:]
    random.Random(args.seed).shuffle(ordered)
    timing_samples = {name: {} for name in MODES}
    ranked = {name: {} for name in MODES}
    for repeat in range(args.repeats):
        for i, row in enumerate(ordered):
            names = list(MODES)
            rotation = (i + repeat) % len(names)
            for name in names[rotation:] + names[:rotation]:
                started = time.perf_counter_ns()
                timing = {}
                hits = searchers[name].search(row["query"], 10, document_ids=ids, timing=timing)
                duration = (time.perf_counter_ns() - started) / 1_000_000
                timing_samples[name].setdefault(row["id"], []).append(round(duration, 4))
                if repeat == 0:
                    seen = set()
                    orders = []
                    for item in hits:
                        if item["document_id"] not in seen:
                            seen.add(item["document_id"])
                            orders.append({key: item[key] for key in ("document_id", "chunk_id", "title", "locator", "score")})
                    ranked[name][row["id"]] = {"ranked": orders, **timing}
            if (i + 1) % 40 == 0:
                print(f"pass {repeat + 1}/{args.repeats}: {i + 1}/{len(queries)} queries", flush=True)
    runs = []
    for name in MODES:
        rows = [row | ranked[name][row["id"]] | {
            "elapsed_ms": timing_samples[name][row["id"]][0], "elapsed_samples_ms": timing_samples[name][row["id"]],
        } for row in queries]

        def measured(subset):
            raw = metrics(subset)
            fields = ("answerable", "no_answer", "recall@5", "recall@10", "mrr@5", "no_answer_with_candidate")
            durations = sorted(sample for row in subset for sample in row["elapsed_samples_ms"])
            eligible = [row for row in subset if row["gold"]]
            precision = sum(sum(hit["document_id"] in row["gold"] for hit in row["ranked"][:5])
                            for row in eligible) / (5 * len(eligible)) if eligible else None
            return {field: raw[field] for field in fields} | {
                "precision@5": precision,
                "p95_ms": durations[math.ceil(.95 * len(durations)) - 1] if durations else None,
                "latency_trials": len(durations),
            }

        runs.append({"mode": name, "total": measured(rows),
                     "by_dataset": {d["name"]: measured([r for r in rows if r["dataset"] == d["name"]])
                                    for d in datasets},
                     "by_language": {lang: measured([r for r in rows if r["language"] == lang]) for lang in ("en", "zh")},
                     "new_by_language": {lang: measured([r for r in rows if r["language"] == lang
                                                         and r["dataset"] == "new_holdout"]) for lang in ("en", "zh")},
                     "rows": rows})
    return {"datasets": datasets, "language_counts": dict(Counter(r["language"] for r in queries)),
            "method": {"candidate_depth": 20, "output_depth": 10, "vector_min_score": -1,
                       "retrieval_repeats": args.repeats, "p95": "nearest rank across measured trials",
                       "query_shuffle_seed": args.seed, "project_targeting": False,
                       "cpu_threads": os.environ.get("OMP_NUM_THREADS"), "platform": platform.platform(),
                       "processor": platform.processor()}, "runs": runs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--legacy-zh-collection", default="public-research-v1-20261205")
    parser.add_argument("--dataset", action="append", metavar="NAME=FILE")
    parser.add_argument("--repeats", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument("--seed", type=int, default=14783)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.prepare and not args.dataset:
        parser.error("Provide at least one --dataset NAME=FILE")
    settings = Settings.from_env()
    if not settings.postgres_dsn:
        parser.error("Configure the dedicated PgVector connection through RESEARCH_POSTGRES_DSN")
    store = LocalStore(settings.data_dir / "tasks.sqlite3")
    vectors = {}
    try:
        corpus = CorpusIndex(store)
        docs, rows = corpus.documents(), corpus_passages(store)
        snapshot = passage_manifest(rows)
        if (snapshot["documents"], snapshot["canonical_chunks"]) != (533, 13648):
            parser.error("This protocol requires the frozen full public corpus")
        snapshot["corpus_sha256"] = hashlib.sha256("\n".join(d["content_sha256"] for d in docs).encode()).hexdigest()
        result = {"snapshot": snapshot, "vector_collection": COLLECTION,
                  "models": {lang: model_manifest(name) for lang, name in MODELS.items()}, "indexing": {}}
        for lang, model in MODELS.items():
            embedding = create_embedding(settings.embedding_cache_dir, model)
            vectors[lang] = PgVectorSearch(settings.postgres_dsn, embedding, COLLECTION, min_score=-1)
            if args.prepare:
                result["indexing"][lang] = prepare_vectors(vectors[lang], rows, args.legacy_zh_collection)
                write_json(args.output, result)
            else:
                verify_passages(vectors[lang], expected_passages(vectors[lang], rows))
        if not args.prepare:
            result.update(benchmark(corpus, docs, vectors, args))
            write_json(args.output, result)
    finally:
        for vector in vectors.values():
            vector.close()
        store.close()


if __name__ == "__main__":
    main()
