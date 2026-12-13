import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.feishu import FeishuError
from research_pilot.memory import MemoryChange, MemoryError, MemoryService, Principal, proposals
from research_pilot.memory_flow import MemoryFlow
from research_pilot.runtime import ResearchRuntime

ALICE = Principal("tenant-a", "agent-project", "alice")
BOB = Principal("tenant-a", "agent-project", "bob")
OTHER_PROJECT = Principal("tenant-a", "other-project", "alice")
OTHER_TENANT = Principal("tenant-b", "agent-project", "alice")
STATEMENT = "LangGraph Send dispatches one worker for each item in a dynamic task list."


def finding(content=STATEMENT, *, private=False, document="doc1"):
    return {"memory_type": "semantic", "title": "LangGraph Send", "content": content, "confidence": .8,
            "evidence_refs": [{"source_id": "S1", "document_id": document,
                               "locator": "https://example.org/official#worker", "title": "Official guide",
                               "provider": "feishu" if private else "document", "version": "3",
                               "public": not private, "quote": content}]}


@pytest.fixture
def memory(tmp_path):
    db = MemoryService(tmp_path / "memory.sqlite3")
    yield db
    db.close()


def approve(memory, actor, ident, **fields):
    return memory.change(actor, ident, MemoryChange(action="approve", **fields))


def test_lifecycle_and_permissions(memory):
    ident, = memory.capture(ALICE, "task1", [finding()])
    assert not memory.recall(ALICE, "LangGraph dynamic Send workers")[0]
    assert not memory.capture(ALICE, "task1", [finding()])
    assert approve(memory, ALICE, ident)["status"] == "approved"
    items, usage = memory.recall(ALICE, "LangGraph dynamic Send workers", budget=768)
    assert [r["id"] for r in items] == [ident] and 0 < usage <= 768
    assert not memory.recall(ALICE, "LangGraph dynamic Send workers", budget=128)[0]
    for other in (BOB, OTHER_PROJECT, OTHER_TENANT):
        assert not memory.recall(other, "LangGraph dynamic Send workers")[0]
        with pytest.raises(MemoryError, match="NOT_FOUND"):
            memory.get(other, ident)
    row = memory.get(ALICE, ident)
    assert row["source_task_id"] == "task1" and row["evidence_refs"][0]["document_id"] == "doc1"
    memory.mark_used("task2", [ident]); memory.mark_used("task2", [ident])
    assert memory.get(ALICE, ident)["usage_count"] == 1
    replacement = memory.change(ALICE, ident, MemoryChange(action="edit", title="Updated title"))
    assert replacement["status"] == "pending" and replacement["supersedes_id"] == ident
    approve(memory, ALICE, replacement["memory_id"], visibility_scope="project")
    assert memory.get(ALICE, ident)["status"] == "archived"
    assert memory.get(BOB, replacement["memory_id"])["visibility_scope"] == "project"
    with pytest.raises(MemoryError, match="NOT_FOUND"):
        memory.delete(BOB, replacement["memory_id"])
    memory.delete(ALICE, replacement["memory_id"])
    assert not memory.recall(BOB, "LangGraph dynamic Send workers")[0]
    assert not memory.recall(ALICE, "LangGraph dynamic Send workers")[0]


def test_conflicts_expiry_and_rejection(memory):
    old = "LangGraph Send allows up to 50 parallel research workers in this project profile."
    new = old.replace("50", "12")
    existing, = memory.capture(ALICE, "A", [finding(old)])
    approve(memory, ALICE, existing)
    proposed, = memory.capture(ALICE, "B", [finding(new)])
    assert memory.get(ALICE, proposed)["conflict_ids"] == [existing]
    with pytest.raises(MemoryError, match="CONFLICT"):
        approve(memory, ALICE, proposed)
    approve(memory, ALICE, proposed, supersedes_id=existing)
    assert memory.get(ALICE, existing)["status"] == "archived"
    with memory.conn:
        memory.conn.execute("UPDATE memories SET valid_until=? WHERE memory_id=?",
                            ((datetime.now(UTC) - timedelta(days=1)).isoformat(), proposed))
    assert not memory.recall(ALICE, "LangGraph parallel workers")[0]
    pending, = memory.capture(ALICE, "C", [finding("A separate Redis task queue tracks completion acknowledgements.")])
    assert memory.change(ALICE, pending, MemoryChange(action="reject"))["status"] == "rejected"
    with pytest.raises(MemoryError, match="TRANSITION"):
        approve(memory, ALICE, pending)


def test_private_document_access_is_fail_closed(memory):
    granted = True
    checks = []

    def source_access(actor, ref):
        checks.append((actor, ref["document_id"], ref["version"]))
        return granted

    memory.source_access = source_access
    ident, = memory.capture(ALICE, "task1", [finding(private=True)])
    with pytest.raises(MemoryError, match="VISIBILITY"):
        approve(memory, ALICE, ident, visibility_scope="project")
    approve(memory, ALICE, ident)
    assert memory.recall(ALICE, "LangGraph Send task workers")[0]
    assert not memory.recall(ALICE, "LangGraph Send task workers", allow_private=False)[0]
    granted = False
    assert not memory.recall(ALICE, "LangGraph Send task workers", ids=[ident])[0]
    assert memory.list(ALICE)["counts"]["approved"] == 0
    with pytest.raises(MemoryError, match="SOURCE_UNAVAILABLE"):
        memory.get(ALICE, ident)
    assert checks[-1] == (ALICE, "doc1", "3")


def test_feishu_rechecks_configured_alias_identity_and_revision():
    current = {"revision": 3, "enabled": True}

    def meta(token):
        assert token == "doc1"
        if not current["enabled"]:
            raise FeishuError("FEISHU_PERMISSION_DENIED")
        return {"revision_id": current["revision"]}

    adapter = SimpleNamespace(check=lambda: None, document_meta=meta)
    feishu = SimpleNamespace(config=SimpleNamespace(mode="live", sources={"approved": "doc1"},
        url=lambda token: f"https://example.feishu.cn/docx/{token}"), adapter=adapter,
        load_snapshot=lambda _: {"alias": "approved", "revision": 3})
    flow = MemoryFlow(None, None, None, SimpleNamespace(is_operator=lambda actor: actor == ALICE), feishu)
    ref = {"document_id": "snapshot1", "version": "3", "locator": "https://example.feishu.cn/docx/doc1#block1"}
    assert flow.source_access(ALICE, ref)
    assert not flow.source_access(BOB, ref)
    assert not flow.source_access(ALICE, {**ref, "locator": ref["locator"].replace("doc1", "other")})
    current["revision"] = 4
    assert not flow.source_access(ALICE, ref)
    current.update(revision=3, enabled=False)
    assert not flow.source_access(ALICE, ref)


def test_candidate_provenance_and_credential_filter():
    source = {"source_id": "S1", "document_id": "d", "title": "Official", "locator": "local:d", "excerpt": STATEMENT}
    report = {"title": "LangGraph planning", "claims": [{"source_id": "S1", "quote": STATEMENT, "text": STATEMENT}]}
    state = {"report_status": "completed", "research": {"report": report, "citation_valid": True},
             "sources": [source], "report": STATEMENT + " [S1]"}
    result = proposals(state)
    assert [row["memory_type"] for row in result] == ["episodic", "semantic"]
    assert result[1]["evidence_refs"][0]["quote"] == STATEMENT
    report["claims"][0]["text"] = "The application will support much greater throughput without verification."
    assert [row["memory_type"] for row in proposals(state)] == ["episodic"]
    secret = "Example API_KEY=sk-my-secret-credentials-not-for-storage"
    source["excerpt"] = secret
    report["claims"][0].update(text=secret, quote=secret)
    assert not proposals(state)


def test_reopen_across_new_task_ids_and_auth(tmp_path, monkeypatch):
    token = "alice-local-token-for-memory-testing"
    other = "bob-local-token-for-memory-testing"
    monkeypatch.setenv("RESEARCH_MEMORY_IDENTITIES", json.dumps([
        {"tenant_id": "tenant-a", "project_id": "agents", "user_id": "alice", "token": token},
        {"tenant_id": "tenant-a", "project_id": "agents", "user_id": "bob", "token": other},
    ]))
    headers = {"Authorization": "Bearer " + token}
    bob = {"Authorization": "Bearer " + other}
    settings = Settings(data_dir=tmp_path, workbench_mode=True, memory_enabled=True, min_evidence=1)
    runtime = ResearchRuntime(settings)
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.get("/api/memories").status_code == 403
            response = client.post("/api/documents/text", json={"title": "LangGraph Send", "content": STATEMENT * 3})
            assert response.status_code == 201
            req = {"mode": "single", "question": "Explain LangGraph Send when launching dynamic workers",
                   "options": {"memory": True, "document_ids": [response.json()["document_id"]]}}
            assert client.post("/api/tasks", json=req).status_code == 403
            first = client.post("/api/tasks", headers=headers, json=req).json()["task_id"]
            assert client.get(f"/api/tasks/{first}", headers=bob).status_code == 404
            entries = client.get("/api/memories", headers=headers).json()["items"]
            assert entries and all(x["status"] == "pending" for x in entries)
            assert client.get(f"/api/tasks/{first}/memory", headers=headers).json()["items"] == []
            ident = entries[0]["memory_id"]
            assert client.patch(f"/api/memories/{ident}", headers=headers, json={"action": "approve"}).status_code == 200
            assert client.get(f"/api/memories/{ident}", headers=bob).status_code == 404
    finally:
        runtime.close()
    runtime = ResearchRuntime(settings)
    try:
        with TestClient(create_app(runtime)) as client:
            req.update(question="LangGraph dynamic Send worker dispatch design for a parallel pipeline")
            second = client.post("/api/tasks", headers=headers, json=req).json()["task_id"]
            assert second != first
            row = client.get(f"/api/tasks/{second}", headers=headers).json()
            assert row["status"] == "completed" and row["sources"] and "memory_retrieve:1" in row["trace"]
            response = client.get(f"/api/tasks/{second}/memory", headers=headers).json()
            assert response["items"][0]["source_task_id"] == first
            assert len(response["items"]) == 1 and response["token_upper_bound"] <= settings.memory_token_budget
            assert client.delete(f"/api/memories/{ident}", headers=headers).status_code == 204
            assert client.get(f"/api/tasks/{second}/memory", headers=headers).json()["items"] == []
    finally:
        runtime.close()


def test_disabled_memory_is_compatible(tmp_path):
    runtime = ResearchRuntime(Settings(data_dir=tmp_path))
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.get("/api/memories").status_code == 404
            result = client.post("/api/tasks", json={"question": "Default workflow still runs"})
            assert result.status_code == 202
            task = client.get("/api/tasks/" + result.json()["task_id"]).json()
            assert task["status"] == "completed" and not any(x.startswith("memory_") for x in task["trace"])
    finally:
        runtime.close()
