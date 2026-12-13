"""Bounded process cache. Only digests, counters and timings enter the event ring."""

import copy
import hashlib
import json
import math
import os
import random
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Future

TTL = {"embedding": 900, "rag": 120, "sql": 180, "semantic": 60}


def key(*parts):
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


class CacheManager:
    def __init__(self, capacity=128, enabled=None):
        self.enabled = os.getenv("RESEARCH_CACHE", "1") == "1" if enabled is None else enabled
        self.capacity = capacity
        self.values = {n: OrderedDict() for n in TTL}
        self.generation = dict.fromkeys(TTL, 0)
        self.events = deque(maxlen=10000)
        self.inflight = {}
        self.lock = threading.RLock()

    def _read(self, name, digest):
        rows = self.values[name]
        if digest in rows:
            expiry, value = rows.pop(digest)
            if expiry > time.monotonic():
                rows[digest] = expiry, value
                return value
        return None

    def get(self, name, digest):
        with self.lock:
            return copy.deepcopy(self._read(name, digest))

    def set(self, name, digest, value, ttl=None):
        with self.lock:
            expiry = time.monotonic() + (TTL[name] if ttl is None else ttl) * random.uniform(
                0.90, 1
            )
            rows = self.values[name]
            rows[digest] = expiry, copy.deepcopy(value)
            rows.move_to_end(digest)
            if len(rows) > (min(16, self.capacity) if name == "sql" else self.capacity):
                rows.popitem(last=False)
                return True
            return False

    def delete(self, name, digest):
        with self.lock:
            self.generation[name] += 1
            self.values[name].pop(digest, None)

    def invalidate(self, name):
        with self.lock:
            self.values[name].clear()
            self.generation[name] += 1

    def run(self, name, digest, compute, *, task="", scope="", wait=30):
        start = time.perf_counter()
        status, evicted, failed = "bypass", False, False
        try:
            if not self.enabled or not scope:
                return compute()
            digest = key(scope, digest)
            with self.lock:
                version = self.generation[name]
                flight = (name, version, digest)
                value = self._read(name, digest)
                if value is not None:
                    status = "hit"
                    return copy.deepcopy(value)
                future = self.inflight.get(flight)
                if future is None:
                    self.inflight[flight] = future = Future()
                    status = "miss"
                else:
                    status = "joined"
            if status == "joined":
                return copy.deepcopy(future.result(timeout=wait))
            try:
                value = compute()
                with self.lock:
                    if self.generation[name] == version and value is not None:
                        short = isinstance(value, (list, dict)) and not value
                        evicted = self.set(name, digest, value, 4 if short else None)
                    future.set_result(copy.deepcopy(value))
                return value
            except BaseException as exc:
                future.set_exception(exc)
                raise
            finally:
                with self.lock:
                    self.inflight.pop(flight, None)
        except BaseException:
            failed = True
            raise
        finally:
            elapsed = (time.perf_counter() - start) * 1000
            with self.lock:
                self.events.append(
                    (name, time.time(), task, scope, status, elapsed, evicted, failed)
                )

    def stats(self, scopes, task="", seconds=86400, name=""):
        with self.lock:
            events = list(self.events)
        cutoff = time.time() - seconds
        result = []
        for category, ttl in TTL.items():
            if name and name != category:
                continue
            rows = [
                r
                for r in events
                if r[0] == category
                and r[1] >= cutoff
                and (not task or r[2] == task)
                and r[3] in scopes
            ]
            times = sorted(r[5] for r in rows)
            n = len(rows)
            hits = sum(r[4] in ("hit", "joined") and not r[7] for r in rows)
            misses = sum(r[4] == "miss" for r in rows)
            result.append(
                {
                    "name": category,
                    "requests": n,
                    "hits": hits,
                    "misses": misses,
                    "joined": sum(r[4] == "joined" for r in rows),
                    "errors": sum(r[7] for r in rows),
                    "computes": sum(r[4] in ("miss", "bypass") for r in rows),
                    "evictions": sum(r[6] for r in rows),
                    "ttl": ttl,
                    "avoided": hits,
                    "avg_ms": round(sum(times) / n, 4) if n else None,
                    "hit_rate": hits / n if n else None,
                    "miss_rate": misses / n if n else None,
                    "p50_ms": round(times[math.ceil(n * 0.5) - 1], 4) if n else None,
                    "p95_ms": round(times[math.ceil(n * 0.95) - 1], 4) if n else None,
                }
            )
        return result


class SemanticPilot:
    """Offline-only, reviewed extractive public QA. Never reuse a generated report."""

    def __init__(self, cache, embed, *, enabled=False):
        self.cache, self.embed, self.enabled = cache, embed, enabled

    def answer(self, question, reference, current, generate, *, task, scope, version):
        # Only a trusted registry of static FAQs supplies canonical questions & reviewed aliases.
        if (
            not self.enabled
            or not scope
            or not version
            or not reference.get("approved")
            or reference.get("kind") != "public_static_quote"
            or question not in [reference["question"], *reference["aliases"]]
            or reference["quote"] not in current
            or not reference["quote"]
        ):
            return generate()
        score = float(self.embed(question) @ self.embed(reference["question"]))
        if not 0.96 <= score <= 1.001:
            return generate()

        def checked():
            result = generate()
            if result != reference["quote"]:
                raise ValueError("UNVERIFIED_EXTRACTIVE_RESPONSE")
            return result

        return self.cache.run(
            "semantic", key(reference, current, version), checked, task=task, scope=scope
        )


def cached_search(manager, search, task, query, limit, filters, *, mode=None):
    """Public corpus only. Recheck both the document manifest and pgvector MVCC stamp."""
    from .retrieval import CorpusSearch

    if not isinstance(search, CorpusSearch):
        return search.search(query, limit, **filters)
    scope = task.get("access_scope") or "task:" + task["id"]
    if not manager.enabled:
        return manager.run(
            "rag",
            "",
            lambda: search.search(query, limit, mode=mode, **filters),
            scope=scope,
            task=task["id"],
        )
    requested = filters.get("document_ids")
    mode = mode or search.mode
    store = search.corpus.store
    with store.lock:
        manifest = [
            tuple(row)
            for row in store.conn.execute(
                "SELECT document_id,content_hash,chunk_count FROM corpus_documents ORDER BY document_id"
            )
        ]
    if requested and set(requested) - {row[0] for row in manifest}:
        return search.search(query, limit, **filters)
    vector = search.vector if mode != "keyword" else None
    index = None
    if vector:
        with vector.lock:
            stamp = vector.conn.execute(
                vector.statement("""
                SELECT md5(string_agg(chunk_id || ':' || xmin::text, ',' ORDER BY chunk_id COLLATE "C"))
                FROM {chunks} WHERE collection=%s"""),
                (vector.collection,),
            ).fetchone()[0]
        index = (
            vector.collection,
            vector.min_score,
            vector.model_fingerprint,
            getattr(vector.embedding, "query_prefix", ""),
            stamp,
        )
    digest = key(
        "fts5-rrf-v1",
        "terms-v1",
        query.strip(),
        query,
        mode,
        search.target_project,
        limit,
        filters,
        manifest,
        index,
    )

    def compute():
        from .vector import query_context

        token = query_context.set((manager, scope, task["id"]))
        try:
            return search.search(query, limit, mode=mode, **filters)
        finally:
            query_context.reset(token)

    return manager.run("rag", digest, compute, scope=scope, task=task["id"])


def cached_sql(service, task_id, artifact, file_id, query, timeout):
    """Called only after analytics_approval. Never memoize DDL, MCP, EXPLAIN or cleaning."""
    import tempfile

    from .sandbox_runner import COPILOT_IMAGE

    runner = service.runner
    data = service.dataset(file_id)
    manager = service.cache

    def execute():
        return service.run(artifact, file_id, {"action": "query", "query": query}, timeout=timeout)

    if not manager.enabled:
        return manager.run("sql", "", execute, task=task_id, scope=service.scope)
    if not query["sql"].startswith("SELECT ") or ";" in query["sql"]:
        return execute()
    import subprocess

    started = time.monotonic()
    try:
        inspect = runner.command(
            ["image", "inspect", "--format", "{{.Id}}", COPILOT_IMAGE], timeout=min(timeout, 4)
        )
    except (subprocess.TimeoutExpired, OSError):
        return execute()
    timeout -= time.monotonic() - started
    if timeout <= 0:
        raise TimeoutError("IMAGE_VERSION_CHECK_TIMEOUT")
    if inspect.returncode or not inspect.stdout.strip():
        return execute()
    digest = key(
        "compiler-v1",
        file_id,
        data["sha256"],
        data["format"],
        data["quality"]["columns"],
        query,
        inspect.stdout.decode().strip(),
    )
    computed = False

    def compute():
        nonlocal computed
        computed = True
        result = execute()
        image = (
            runner.copilot_asset(artifact, "chart.png").read_bytes()
            if result.get("chart")
            else None
        )
        return result, image

    started = time.monotonic()
    result, image = manager.run(
        "sql", digest, compute, task=task_id, scope=service.scope, wait=timeout
    )
    if image and not computed:
        folder = runner.child(runner.artifacts, artifact)
        folder.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
            temp.write(image)
        os.replace(temp.name, folder / "chart.png")
    if not computed:
        result["origin_elapsed_ms"] = result["elapsed_ms"]
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)
    return {**result, "cache_hit": not computed}
