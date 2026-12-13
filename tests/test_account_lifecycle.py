"""Account lifecycle tests. The public bootstrap password is never stored in the tree."""
from contextlib import closing
import hashlib
import secrets

from fastapi.testclient import TestClient
import pytest

from research_pilot import accounts
from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.workbench_session import connect

BASE = "http://127.0.0.1:5180"
SIGN = "/api/account/"
USERS = "/api/admin/users"


@pytest.fixture
def rt(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_ACCOUNTS", "1")
    monkeypatch.setenv("RESEARCH_PLATFORM_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("DEMO_FRONTEND_PORT", "5180")
    root = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True, memory_enabled=True))
    yield root
    root.close()


def client(rt, demo=True):
    return TestClient(create_app(rt, local_demo=demo), base_url=BASE, client=("127.0.0.1", 32100),
                      headers={"sec-fetch-site": "same-origin", "x-rp-client": secrets.token_hex(16)})


@pytest.fixture
def seed(monkeypatch):
    password = secrets.token_hex(4)
    monkeypatch.setattr(accounts, "DEMO_DIGEST", hashlib.sha256(b"rp-demo-v1:" + password.encode()).digest())
    return {"username": "admin01", "password": password}


def test_local_only():
    env = {"RESEARCH_DEPLOYMENT": "local-demo"}
    assert accounts.loopback_demo("127.0.0.1", env, {})
    assert not accounts.loopback_demo("0.0.0.0", env, {})
    assert not accounts.loopback_demo("127.0.0.1", {}, {})
    for key in ["RESEARCH_DEPLOYMENT", "RESEARCH_ENV", "APP_ENV", "ENVIRONMENT", "NODE_ENV"]:
        assert not accounts.loopback_demo("127.0.0.1", env, {key:"production"})
        assert not accounts.loopback_demo("127.0.0.1", {**env, key:"prod"}, {})
    assert not accounts.loopback_demo("127.0.0.1", env, {"RESEARCH_HOST":"0.0.0.0"})


def test_no_demo_in_production(rt):
    with client(rt, False) as c:
        assert c.get("/api/account").json() == {"minimum":12, "initialized":False}
        accounts.create_account(rt, accounts.Credentials(username="original", password=secrets.token_hex(10)), first=True)
        assert c.post(SIGN+"register",json={"username":"newuser","password":secrets.token_hex(3)}).status_code==422
    with client(rt), closing(connect(rt)) as db:
        assert db.execute("SELECT username FROM accounts").fetchall() == [("original",)]


def test_one_time_and_cookie(rt, seed):
    with client(rt) as c:
        assert c.get("/api/account", headers={"host":"external.example"}).status_code==403
        assert c.get("/api/account", headers={"x-forwarded-for":"192.0.2.1"}).status_code==403
        resp = c.post(SIGN+"login",json={**seed,"remember":False})
        assert resp.is_success and "max-age" not in resp.headers["set-cookie"].lower()
        assert c.get("/api/account").json()["owner"]
        with closing(connect(rt)) as db:
            before = db.execute("select id,salt,verifier from accounts").fetchall()
        accounts.bootstrap(rt)
        with closing(connect(rt)) as db:
            assert before == db.execute("select id,salt,verifier from accounts").fetchall()
        assert seed["password"].encode() not in (rt.settings.data_dir/"operator-sessions.sqlite3").read_bytes()
        updated = secrets.token_hex(4)
        assert c.post(SIGN+"password",json={"current":"invalid","password":updated}).status_code==403
        assert c.post(SIGN+"password",json={"current":seed["password"],"password":updated}).is_success
        assert c.get(USERS).status_code==401
    with client(rt) as fresh:
        assert fresh.post(SIGN+"login",json=seed).status_code==401
        assert fresh.post(SIGN+"login",json={**seed,"password":updated}).is_success
    with pytest.raises(RuntimeError, match="Demo credentials"), client(rt,False):
        pass


def test_public_signup_cannot_promote(rt, seed):
    with client(rt) as c:
        member = {"username":"reader","password":secrets.token_hex(3)}
        for key in ("role","owner","administrator","id"):
            assert c.post(SIGN+"register",json={**member,key:"ADMIN"}).status_code==422
        assert c.post(SIGN+"register",json=member).is_success
        assert c.post(SIGN+"register",json=member).status_code==409
        assert c.post(SIGN+"login",json=member).is_success
        me=c.get("/api/account").json()
        assert me["role"]=="USER" and not me["owner"]
        assert c.post(USERS+"/"+me["id"]+"/role",json={"role":"ADMIN"}).status_code==403
        assert c.post("/api/admin/administrators",json=member).status_code==403


def test_protected_owner_and_admin_workspace(rt,seed):
    from research_pilot.schema import CreateTask
    history=rt.create_task(CreateTask(question="Original private task"))
    with client(rt) as c:
        assert c.post(SIGN+"login",json=seed).is_success
        owner = c.get("/api/account").json()["id"]
        path = USERS+"/"+owner
        assert c.post(path+"/disable").status_code==409
        assert c.post(path+"/role", json={"role":"USER"}).status_code==409
        other = {"username":"manager","password":secrets.token_hex(8)}
        assert c.post("/api/admin/administrators",json=other).is_success
        assert c.post(SIGN+"login",json=other).is_success
        assert c.get(USERS).is_success
        assert c.get("/api/tasks/"+history).status_code==404
        assert c.post(path+"/password",json={"password":secrets.token_hex(9)}).status_code==403
        assert c.post(path+"/disable").status_code==403
        isolated = c.app.state.spaces.members[c.get("/api/account").json()["id"]]
        assert isolated.erp is isolated.feishu is None
        assert isolated.memory is not rt.memory
        assert isolated.store is not rt.store


def test_revocation_and_role_change_preserve_member(rt,seed):
    with client(rt) as c:
        member = {"username":"reader","password":secrets.token_hex(4)}
        assert c.post(SIGN+"register",json=member).is_success
        assert c.post(SIGN+"login",json=member).is_success
        who = c.get("/api/account").json()["id"]
        path=USERS+"/"+who
        assert c.get("/api/tasks").is_success
        original=c.app.state.spaces.members[who]
        with client(rt) as manager:
            assert manager.post(SIGN+"login",json=seed).is_success
            assert manager.post(path+"/role",json={"role":"ADMIN"}).is_success
            assert c.get(USERS).status_code==401
            assert c.post(SIGN+"login",json=member).is_success
            assert c.get(USERS).is_success and c.get("/api/tasks").is_success
            assert original is c.app.state.spaces.members[who]
            assert manager.post(path+"/role",json={"role":"USER"}).is_success
            assert c.get(USERS).status_code==401
            assert c.post(SIGN+"login",json=member).is_success
            password=secrets.token_hex(8)
            assert manager.post(path+"/password",json={"password":password}).is_success
            assert c.get("/api/tasks").status_code==401
            assert manager.post(path+"/disable").is_success
            assert manager.post(path+"/enable").is_success
        assert c.post(SIGN+"login",json=member).status_code==401
        assert c.post(SIGN+"login",json={**member,"password":password}).is_success
        assert c.get(USERS).status_code==403
