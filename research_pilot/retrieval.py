"""Bounded local retrieval + optional fixed-provider external search.

Local retrieval is lexical char-ngram scoring, not pretrained semantic embedding.
The runtime can instead select the neural embedding/pgvector adapter in vector.py.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from datetime import UTC, datetime
from math import sqrt

import httpx

from .store import LocalStore


def terms(value: str) -> Counter[str]:
    text = value.lower()
    counts: Counter[str] = Counter(re.findall(r"[a-z0-9_]{2,}", text))
    for sequence in re.findall(r"[\u4e00-\u9fff]+", text):
        counts.update(sequence[i:i + 2] for i in range(max(0, len(sequence) - 1)))
        if len(sequence) == 1:
            counts.update([sequence])
    return counts


def overlap_score(question: str, passage: str) -> float:
    """Local DEMO similarity: lexical n-gram cosine, not neural embeddings."""
    left, right = terms(question), terms(passage)
    if not left or not right:
        return 0.0
    dot = sum(count * right.get(term, 0) for term, count in left.items())
    norm_left = sqrt(sum(count ** 2 for count in left.values()))
    norm_right = sqrt(sum(count ** 2 for count in right.values()))
    return dot / (norm_left * norm_right)


class LocalSearch:
    def __init__(self, store: LocalStore):
        self.store = store

    def search(self, query: str, limit: int = 5, **scope) -> list[dict]:
        scored = [(overlap_score(query, item["content"]), item)
                  for item in self.store.list_chunks(**scope)]
        scored.sort(key=lambda item: item[0], reverse=True)
        timestamp = datetime.now(UTC).isoformat()
        return [{
            "title": item["title"], "locator": f"local:{item['chunk_id']}",
            "excerpt": item["content"][:900], "source_type": "local",
            "retrieved_at": timestamp, "query": query,
            "document_id": item["doc_id"], "chunk_id": item["chunk_id"],
            "source_ref": item["source_ref"], "score": score,
        } for score, item in scored[:limit] if score > 0]


def reciprocal_rank_fusion(*rankings: list[dict]) -> list[dict]:
    totals: dict[str, float] = {}
    passages = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            key = item["chunk_id"]
            passages.setdefault(key, item)
            totals[key] = totals.get(key, 0.0) + 1 / (60 + rank)
    return [{**passages[key], "score": totals[key]} for key in sorted(
        totals, key=lambda key: (-totals[key], key)
    )]


class CorpusSearch:
    def __init__(self, corpus, vector=None, mode: str = "keyword", *, target_project: bool = False,
                 attachments=None):
        self.corpus = corpus
        self.vector = vector
        self.mode = mode
        self.target_project = target_project
        self.attachments = attachments

    def search(self, query: str, limit: int = 5, *, document_ids=None,
               exclude_document_ids=(), mode: str | None = None, timing: dict | None = None) -> list[dict]:
        mode = mode or self.mode
        if document_ids and self.attachments:
            # Attachments are searched only when explicitly selected for this task.
            attached = [item["document_id"] for item in getattr(self.attachments, "store", self.corpus.store).list_files()
                        if item["document_id"] in document_ids]
            if attached:
                local = self.attachments.search(query, limit, document_ids=attached)
                public = set(document_ids) - set(attached)
                if public:
                    local.extend(self.rank(query, limit, sorted(public), exclude_document_ids, mode, timing))
                return local[:limit]
        if self.target_project:
            target = set(self.corpus.target_documents(query))
            target.difference_update(exclude_document_ids)
            if document_ids:
                target.intersection_update(document_ids)
            if target:
                targeted = self.rank(query, limit, sorted(target), (), mode, timing)
                if targeted:
                    return targeted
        return self.rank(query, limit, document_ids, exclude_document_ids, mode, timing)

    def rank(self, query, limit, document_ids, exclude_document_ids, mode, timing=None):
        pool = min(20, max(12, limit * 3))
        lex = self.corpus.search(query, pool, document_ids=document_ids,
                                 exclude_document_ids=exclude_document_ids) if mode != "vector" else []
        if mode == "keyword":
            return diversify(lex, limit)
        if self.vector is None:
            raise ValueError("CORPUS_VECTOR_INDEX_REQUIRED")
        active = {d["document_id"] for d in self.corpus.documents()}
        active.difference_update(exclude_document_ids)
        if document_ids:
            active.intersection_update(document_ids)
        if not active:
            return diversify(lex, limit)
        hits = self.vector.search(query, pool, document_ids=sorted(active))
        enriched = self.corpus.enrich(hits, query)
        by_chunk = {}
        for row in enriched:
            by_chunk.setdefault(row["chunk_id"], row)
        sem = list(by_chunk.values())
        if mode == "vector":
            return diversify(sem, limit)
        fused = reciprocal_rank_fusion(lex, sem)
        if mode == "rerank":
            from .corpus import search_tokens

            started = time.perf_counter()
            words = set(search_tokens(query))

            def relevance(row):
                body = set(search_tokens(row["excerpt"] + " " + row["provenance"]["heading"]))
                title = set(search_tokens(row["title"]))
                return row["score"] * (1 + (len(words & body) + len(words & title)) / max(1, len(words)))

            fused.sort(key=relevance, reverse=True)
            if timing is not None:
                timing["rerank_ms"] = round((time.perf_counter() - started) * 1000, 4)
        return diversify(fused, limit)


def diversify(ranking: list[dict], limit: int) -> list[dict]:
    first, rest = [], []
    seen: set[str] = set()
    for item in ranking:
        key = item["document_id"]
        (rest if key in seen else first).append(item)
        seen.add(key)
    return (first + rest)[:limit]


class NoExternalSearch:
    def search(self, query: str, limit: int = 5) -> list[dict]:
        return []


class TavilySearch:
    """Fixed API endpoint, bounded response. No arbitrary URL fetching."""
    ENDPOINT = "https://api.tavily.com/search"

    def __init__(self, api_key: str):
        self.api_key = api_key

    def search(self, query: str, limit: int = 5) -> list[dict]:
        with httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0), follow_redirects=False,
                          trust_env=False) as client:
            response = client.post(self.ENDPOINT, json={
                "api_key": self.api_key, "query": query[:400],
                "max_results": min(limit, 5), "search_depth": "basic",
            })
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise TypeError("SEARCH_RESPONSE_INVALID")
        results = []
        timestamp = datetime.now(UTC).isoformat()
        for item in payload["results"][:limit]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url", ""))[:500]
            if not url.startswith(("https://", "http://")):
                continue
            results.append({
                "title": str(item.get("title", "Untitled"))[:160],
                "locator": url,
                "excerpt": str(item.get("content", ""))[:900],
                "source_type": "external", "retrieved_at": timestamp, "query": query,
            })
        return results


class SearchTools:
    def __init__(self, local: LocalSearch, external: NoExternalSearch | TavilySearch, top_k: int = 5, *, snapshots=None):
        self.local = local
        self.external = external
        self.top_k = top_k
        self.snapshots = snapshots
        self.cache = None

    def search(self, queries: list[str], source_limit: int = 10, *, top_k=None, snapshot_ids=(), **scope) -> tuple[list[dict], list[str]]:
        seen: set[str] = set()
        out: list[dict] = []
        errors: list[str] = []
        task_id = scope.pop("_task_id", None)
        for query in queries[:3]:
            providers = [("local", self.local)] if snapshot_ids else [("local", self.local), ("external", self.external)]
            if snapshot_ids:
                if self.snapshots is None:
                    raise RuntimeError("FEISHU_SNAPSHOT_UNAVAILABLE")
                for item in self.snapshots.search(query, snapshot_ids, min(top_k or self.top_k, source_limit)):
                    if item["chunk_id"] not in seen:
                        seen.add(item["chunk_id"])
                        out.append(item)
                if len(out) >= source_limit:
                    return out[:source_limit], errors
            for name, provider in providers:
                try:
                    limit = min(top_k or self.top_k, source_limit)
                    if self.cache and task_id and name == "local" and not snapshot_ids:
                        from .cache_manager import cached_search
                        items = cached_search(self.cache, provider, self.store.task(task_id), query[:400], limit, scope)
                    else:
                        items = provider.search(query[:400], limit=limit, **(scope if name == "local" else {}))
                except (httpx.HTTPError, ValueError, TypeError) as exc:
                    if name == "local":
                        raise RuntimeError("LOCAL_RETRIEVAL_FAILED") from None
                    # Never dump the exception (can include URL/query/user data).
                    errors.append(f"{name}:SEARCH_FAILED:{type(exc).__name__}")
                    continue
                for item in items:
                    unique = f"{item['locator']}:{item['excerpt']}"
                    if unique in seen or not item["excerpt"].strip():
                        continue
                    seen.add(unique)
                    out.append(item)
                    if len(out) >= source_limit:
                        return out, errors
        return out, errors
