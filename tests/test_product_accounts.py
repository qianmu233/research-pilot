import base64
import secrets
from contextlib import closing

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from research_pilot.accounts import Credentials, create_account
from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.workbench_session import connect

BASE = "http://127.0.0.1:5180"


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    for name in ("PLATFORM_ENABLED", "ACCOUNTS", "SKILLS_ENABLED", "SANDBOX_ENABLED", "ANALYTICS_ENABLED"):
        monkeypatch.setenv("RESEARCH_"+name, "1")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("DEMO_FRONTEND_PORT", "5180")
    rt = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True, memory_enabled=True, corpus_enabled=True))
    app = create_app(rt)
    password = secrets.token_urlsafe(20)
    with TestClient(app, base_url=BASE) as client:
        client.headers.update({"sec-fetch-site": "same-origin", "x-rp-client": secrets.token_hex(16)})
        for name in ["owner", "reader", "colleague"]:
            create_account(rt, Credentials(username=name, password=password), first=name=="owner")
        yield client, rt, password
    rt.close()


def login(c, name, password):
    r = c.post("/api/account/login", json={"username":name, "password":password})
    assert r.is_success and "HttpOnly" in r.headers["set-cookie"] and "SameSite=strict" in r.headers["set-cookie"]
    assert password not in r.text
    return c.get("/api/account").json()


def test_init_and_hash(accounts):
    c, rt, password = accounts
    with pytest.raises(HTTPException):
        create_account(rt, Credentials(username="again", password=password), first=True)
    with closing(connect(rt)) as db:
        rows = db.execute("select salt,verifier from accounts").fetchall()
        assert len(set(v for _,v in rows)) == 3
        assert all(password.encode() not in v for _,v in rows)
    assert c.get("/api/tasks").status_code == 401
    assert c.post("/api/account/login", json={"username":"reader","password":password+"1"}).status_code == 401
    assert login(c,"owner",password)["role"] == "ADMIN"
    assert c.get("/api/admin/users").is_success
    assert c.post("/api/admin/users",json={"username":"other","role":"ADMIN","password":password}).status_code==422


def test_user_route_policy(accounts):
    c, rt, password = accounts
    assert login(c,"reader",password)["role"]=="USER"
    for path in ["admin/users","platform/cases","erp/tools","feishu","cache/stats","experiences",
                 "tasks/abcd/trace","tasks/abcd/delivery","skills?refresh=1"]:
        assert c.get("/api/"+path,headers={"X-Role":"ADMIN"}).status_code == 403
    assert c.post("/api/tasks/abcd/delivery/confirm",json={}).status_code==403
    assert c.post("/api/tasks",json={"question":"Explain access scopes", "provider":"mock"}).status_code==403
    assert c.post("/api/tasks",json={"question":"Explain access scopes", "provider":"deepseek"}).status_code==409
    assert c.get("/api/platform/overview").json()["items"]==[]
    assert c.get("/api/memories").status_code==200
    assert c.delete("/api/session").status_code==200
    assert c.get("/api/files").status_code==401


def test_isolated_files_tasks_and_memory(accounts):
    c, root, password = accounts
    from research_pilot.schema import CreateTask
    legacy=root.create_task(CreateTask(question="Owner only question"))
    a=login(c,"reader",password)
    assert c.get("/api/tasks/"+legacy).status_code==404
    payload={"name":"evidence.txt","content_base64":base64.b64encode(b"Private source on business planning. "*6).decode()}
    doc=c.post("/api/files",json=payload).json()["document_id"]
    left=c.app.state.spaces.members[a["id"]]
    tid=left.create_task(CreateTask(question="Private reader research"))
    assert c.get("/api/tasks/"+tid).is_success
    assert len(c.get("/api/files").json())==1
    actor = left.memory_auth.resolve("Bearer "+left.operator.key)
    mid = left.memory.capture(actor, tid, [dict(title="Account only", content="Private source on business planning.",
        memory_type="semantic", confidence=.9, evidence_refs=[dict(document_id=doc, version="1",
        public=False, provider="local")])])[0]
    assert c.get("/api/memories/"+mid).is_success
    left.cache.set("rag","private","private data")
    b=login(c,"colleague",password)
    assert c.get("/api/memories/"+mid).status_code == 404
    assert c.get("/api/tasks",headers={"x-rp-account":a["id"]}).status_code == 401
    assert c.get("/api/tasks/"+tid).status_code==404
    assert c.get("/api/files").json()==[]
    assert c.post("/api/files/"+doc+"/archive").status_code>=400
    right=c.app.state.spaces.members[b["id"]]
    assert right.cache.get("rag","private") is None
    assert left.memory is not right.memory and left.cache is not right.cache
    assert left.settings.data_dir != right.settings.data_dir and left.erp is left.feishu is None
    assert left.store is not root.store and right.checkpointer is not left.checkpointer
    login(c,"owner",password)
    assert c.get("/api/tasks/"+legacy).is_success
    assert c.get("/api/tasks/"+tid).status_code==404


def test_refresh_revoke_and_origin(accounts):
    c, rt, password = accounts
    member=login(c,"reader",password)
    cookie=dict(c.cookies)
    with TestClient(create_app(rt),base_url=BASE,headers=dict(c.headers),cookies=cookie) as other:
        assert other.get("/api/account").json()==member
        assert other.get("/api/tasks",headers={"origin":"http://localhost:5181"}).status_code==401
        c.cookies.clear()
        login(c,"owner",password)
        assert c.post("/api/admin/users/"+member["id"]+"/disable").is_success
        assert other.get("/api/tasks").status_code==401
        assert c.post("/api/admin/users/"+member["id"]+"/enable").is_success
        assert other.get("/api/tasks").status_code==401
    assert c.get("/api/tasks",headers={"Authorization":"Bearer "+rt.operator.key}).is_success


def test_schema_rejection_never_echoes_password(accounts):
    c, root, password = accounts
    assert not c.get("/api/account").json().get("role")
    denied = c.post("/api/account/login",json={"username":"guest", "password":password, "role":"ADMIN"})
    assert denied.status_code == 422 and password not in denied.text
    login(c,"owner",password)
    assert c.post("/api/admin/users", json={"username":"fourth","password":password}).is_success
    row=c.get("/api/admin/users").json()[-1]
    assert row["role"]=="USER" and "verifier" not in row
    assert c.post("/api/admin/users/"+row["id"]+"/disable").is_success
    c.delete("/api/session")
    assert c.post("/api/account/login",json={"username":"fourth","password":password}).status_code==401


def test_original_bearer_session_and_browser_admin(accounts):
    c, root, password = accounts
    token = root.operator.key
    response = c.post("/api/session", headers={"authorization":"Bearer "+token})
    assert response.status_code==200 and token not in response.text
    assert c.get("/api/account").json()["role"]=="ADMIN"
    assert c.get("/api/admin/users").is_success
    assert c.delete("/api/session").is_success
    assert c.get("/api/admin/users").status_code == 401
    assert c.get("/api/admin/users",headers={"authorization":"Bearer invalid"}).status_code==401
