import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.cache_manager import CacheManager, SemanticPilot, key
from research_pilot.config import Settings
from research_pilot.context_manager import pack
from research_pilot.local_llm import ContextBudgetExceeded
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask


def test_singleflight_invalidation_eviction_and_negative_ttl():
    cache = CacheManager(capacity=1, enabled=True)
    ready, go = Event(), Event()

    def work():
        ready.set()
        go.wait(4)
        return [1]

    def request():
        return cache.run("rag", "query", work, scope="A")

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(request)
        assert ready.wait(2)
        b = pool.submit(request)
        time.sleep(0.08)
        cache.invalidate("rag")
        go.set()
        assert a.result() == b.result() == [1]
    assert cache.stats(["A"], name="rag")[0]["joined"] == 1
    assert cache.run("rag", "query", lambda: [2], scope="A") == [2]
    assert cache.run("rag", "query", list, scope="B") == []
    assert cache.stats(["B"], name="rag")[0]["evictions"] == 1
    assert cache.run("rag", "query", lambda: [4], scope="B") == []
    cache.set("sql", "k", 1, ttl=0)
    assert cache.get("sql", "k") is None
    cache.set("sql", "k", 1)
    cache.delete("sql", "k")
    assert cache.get("sql", "k") is None


def test_failed_work_is_never_cached_and_keys_include_versions():
    cache = CacheManager(enabled=True)
    with pytest.raises(ValueError):
        cache.run("embedding", key("model", "v1"), lambda: int("invalid"), scope="project")
    for revision in ("v1", "v2"):
        assert (
            cache.run(
                "embedding",
                key("model", revision),
                lambda revision=revision: revision,
                scope="project",
            )
            == revision
        )
    assert cache.stats(["elsewhere"], name="embedding")[0]["requests"] == 0


def test_semantic_gate_ignores_high_similarity_if_unreviewed_or_stale():
    import numpy as np

    cache = CacheManager(enabled=True)
    pilot = SemanticPilot(cache, lambda _: np.array([1.0]), enabled=True)
    ref = {
        "question": "how",
        "aliases": ["how?"],
        "quote": "proof",
        "kind": "public_static_quote",
        "approved": True,
    }

    def ask(question, source, text, version="1", scope="a"):
        return pilot.answer(
            question, ref, source, lambda: text, task="t", scope=scope, version=version
        )

    assert ask("how", "proof", "proof") == ask("how?", "proof", "unused")
    assert ask("how?", "changed", "new") == "new"
    assert ask("live orders", "proof", "current") == "current"
    for version, scope in [("1", "b"), ("2", "a")]:
        with pytest.raises(ValueError):
            ask("how", "proof", "unsupported", version, scope)
    ref["approved"] = False
    assert ask("how", "proof", "fresh") == "fresh"


def test_packing_only_removes_whole_redundant_records_and_retains_constraints(monkeypatch):
    monkeypatch.setenv("RESEARCH_CONTEXT", "1")
    model = SimpleNamespace(
        settings=Settings(workbench_mode=True, model_context_tokens=540, model_output_tokens=80),
        input_size=lambda s, t: len(s + t),
    )
    fact = {"quote_ref": "P1", "cell_ids": ["A"], "excerpt": "exact original"}
    payload = {
        "question": "need",
        "scope": "must",
        "assignments": ["A"],
        "sources": [fact, fact],
        "history": ["x" * 500],
        "gaps": ["uncertain"],
        "trace": ["x"] * 200,
    }
    content, metrics = pack(model, "system", payload)
    body = json.loads(content)
    assert body["sources"] == [fact] and body["gaps"] == ["uncertain"]
    assert "history" not in body and body["scope"] == "must"
    assert metrics["after"] < metrics["before"] and metrics["evidence"] == ["P1"]
    assert len(payload["sources"]) == 2
    with pytest.raises(ContextBudgetExceeded):
        pack(model, "system", {**payload, "question": "x" * 600})


def test_experience_review_cross_process_feedback_and_scope(tmp_path, monkeypatch):
    identities = [
        {"user_id": u, "project_id": "p", "tenant_id": "t", "token": u * 32} for u in ("a", "b")
    ]
    monkeypatch.setenv("RESEARCH_MEMORY_IDENTITIES", json.dumps(identities))
    monkeypatch.setenv("RESEARCH_EXPERIENCE", "1")
    settings = Settings(data_dir=tmp_path, memory_enabled=True, workbench_mode=True)
    headers = {"Authorization": "Bearer " + "a" * 32}
    other = {"Authorization": "Bearer " + "b" * 32}
    rt = ResearchRuntime(settings)
    question = "LangGraph Send 如何分发多任务？"
    body = CreateTask(question=question, mode="multi", options={"memory": True})
    tid = rt.create_task(body, headers["Authorization"])
    rt.store.patch_task(tid, status="failed", error_code="MODEL_TIMEOUT")
    task = rt.store.task(tid)
    scope = task["access_scope"]
    ex = rt.memory_flow.experiences
    ex.finish(task, scope)
    ex.finish(task, scope)
    state = {"task_id": tid, "research": task["research"], "question": question}
    assert not ex.relevant(state)
    with TestClient(create_app(rt)) as client:
        (entry,) = client.get("/api/experiences", headers=headers).json()
        assert entry["status"] == "pending"
        endpoint = "/api/experiences/" + entry["experience_id"]
        assert client.get("/api/experiences", headers=other).json() == []
        assert (
            client.get("/api/cache/stats", headers=other, params={"task_id": tid}).status_code
            == 404
        )
        assert client.get("/api/cache/stats").status_code == 403
        assert client.delete(endpoint, headers=other).status_code == 404
        edit = {
            "action": "edit",
            "version": 1,
            "conditions": "LangGraph Send",
            "strategy": "password=abc",
        }
        assert client.patch(endpoint, headers=headers, json=edit).status_code == 409
        edit["strategy"] = "核对英文标识符"
        assert client.patch(endpoint, headers=headers, json=edit).status_code == 200
        assert (
            client.patch(
                endpoint, headers=headers, json={"action": "approve", "version": 1}
            ).status_code
            == 409
        )
        assert (
            client.patch(
                endpoint, headers=headers, json={"action": "approve", "version": 2}
            ).status_code
            == 200
        )
    rt.close()
    rt = ResearchRuntime(settings)
    try:
        ex = rt.memory_flow.experiences
        specs = [{"id": "w", "queries": ["LangGraph"], "cells": [{"query": "LangGraph"}]}]
        plan = ex.guide(state, specs)
        assert plan["experience"]["adopted"] == [entry["experience_id"]]
        assert specs[0]["cells"][0]["identifier_probe"] == "LangGraph Send"
        task["research"].update(plan)
        ex.finish(task, scope)
        ex.finish(task, scope)
        assert ex.list(scope)[0]["failure_count"] == 1
        with TestClient(create_app(rt)) as client:
            assert (
                client.patch(
                    endpoint, headers=headers, json={"action": "archive", "version": 3}
                ).status_code
                == 200
            )
            assert not ex.relevant(state)
            assert client.delete(endpoint, headers=headers).status_code == 204
            assert not ex.list(scope)
    finally:
        rt.close()


def test_data_and_tool_experiences_are_operational_only():
    from research_pilot.experience import profile

    task = {
        "status": "completed",
        "trace": [],
        "sources": [],
        "options": {"analytics_file": "file"},
        "research": {
            "citation_valid": True,
            "quality": "full",
            "analytics": {
                "jobs": [{"plan": {"plan": ["SCAN sales"]}}],
                "results": {
                    "1": {
                        "result": {
                            "optimization": {"result_matches": False},
                            "rows": ["private data"],
                        }
                    }
                },
            },
        },
    }
    kind, _, strategy, evidence = profile(task, [], [])
    assert kind == "sql" and evidence["scan_jobs"] == 1 and "不一致" in strategy
    assert "private data" not in str(evidence)
    task["options"] = {"use_erp": True}
    assert "失败调用" in profile(task, [], [{"name": "query_sales", "status": "failed"}])[2]
    task["options"] = {"feishu_snapshots": ["private"]}
    assert profile(task, [], []) is None


def test_cache_policy_versions_and_corpus_change(tmp_path):
    from datetime import date

    from research_pilot.cache_manager import cached_search
    from research_pilot.corpus import CorpusIndex, SourceDocument
    from research_pilot.retrieval import CorpusSearch
    from research_pilot.store import LocalStore

    store = LocalStore(tmp_path / "tiny.db")
    try:
        corpus = CorpusIndex(store)
        doc = SourceDocument(
            repository="demo/example",
            revision="a" * 40,
            version="1",
            path="guide.md",
            title="test",
            category="docs",
            license="MIT",
        )
        manager = CacheManager(enabled=True)
        s = CorpusSearch(corpus)

        def query():
            return cached_search(
                manager, s, {"id": "a", "access_scope": "tenant"}, "parallel", 2, {}
            )

        assert query() == []
        assert query() == []
        corpus.index(doc, b"Parallel workers execute distinct subtasks. " * 4, date.today())
        assert "distinct" in query()[0]["excerpt"]
        corpus.index(doc, b"Parallel workers can share context. " * 4, date.today())
        assert "share" in query()[0]["excerpt"]
        assert manager.stats(["tenant"], name="rag")[0]["computes"] == 3
    finally:
        store.close()
