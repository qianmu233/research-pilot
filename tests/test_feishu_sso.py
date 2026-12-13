"""Feishu private event to browser-session contracts with isolated local accounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import secrets

from fastapi.testclient import TestClient
import pytest

from research_pilot import feishu_sso
from research_pilot.accounts import Credentials, create_account
from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.retail_bot import RetailBot
from research_pilot.schema import CreateTask
from research_pilot.runtime import ResearchRuntime
from research_pilot.workbench_session import connect
from test_retail_final_acceptance import packet

BASE = "http://127.0.0.1:5180"
TENANT = "test-tenant"


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("RESEARCH_ACCOUNTS", "1")
    monkeypatch.setenv("RESEARCH_FEISHU_MODE", "mock")
    monkeypatch.setenv("RESEARCH_PLATFORM_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("DEMO_FRONTEND_PORT", "5180")
    root = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    profile = {"tenant": TENANT, "bindings": {}, "admin_bindings": {}}
    monkeypatch.setattr(feishu_sso, "load_saved_profile", lambda _: profile)
    app = create_app(root)
    password = secrets.token_urlsafe(18)

    def browser():
        return TestClient(app, base_url=BASE, client=("127.0.0.1",32100), headers={
            "Origin": BASE, "Sec-Fetch-Site": "same-origin", "X-RP-Client": secrets.token_hex(16)})

    with browser() as first:
        tasks = {}
        for index, actor in enumerate(("ou_admin", "ou_user", "ou_alt")):
            username = actor.removeprefix("ou_") + "-account"
            create_account(root, Credentials(username=username, password=password), first=index==0)
            with closing(connect(root)) as db:
                account, = db.execute("SELECT id FROM accounts WHERE username=?", (username,)).fetchone()
            profile["bindings"][actor] = account
            runtime = root if index==0 else first.app.state.spaces.resolve(account)
            tasks[actor] = runtime.store.create_task(CreateTask(question="2011年11月经营指标"),
                                                       research={"retail_query":{"kind":"sales"}})
        yield app.state.feishu_sso, browser, profile, tasks, password
    root.close()


def issue(issuer, profile, tasks, actor="ou_user"):
    url = issuer.issue(TENANT, actor, profile["bindings"][actor], tasks[actor])
    assert url.startswith(BASE+"/auth/feishu/launch#grant=")
    return url.rsplit("=",1)[1]


def post(client, grant, **kw):
    return client.post(feishu_sso.EXCHANGE, json={"grant":grant}, **kw)


def pair(issuer, client, grant, actor="ou_user"):
    pending = post(client, grant)
    assert pending.status_code == 202 and "HttpOnly" in pending.headers["set-cookie"]
    challenge = pending.json()["code"]
    assert issuer.approve(TENANT, actor, challenge)
    assert not issuer.approve(TENANT, actor, challenge)
    response = post(client, grant)
    assert response.status_code == 200
    return response


def test_first_use_then_trusted_browser_and_rbac(setup):
    issuer, browser, profile, tasks, _ = setup
    c = browser()
    grant = issue(issuer, profile, tasks)
    response = pair(issuer, c, grant)
    assert response.json() == {"task": tasks["ou_user"]}
    cookies = response.headers.get_list("set-cookie")
    assert any("rp_session_" in x and "HttpOnly" in x and "SameSite=strict" in x for x in cookies)
    previous = c.cookies.get("rp_session_5180")
    assert c.get("/api/account").json()["role"] == "USER"
    assert c.get("/api/admin/users").status_code == 403
    assert c.get("/api/tasks/"+tasks["ou_user"]).is_success
    assert c.get("/api/tasks/"+tasks["ou_alt"]).status_code == 404
    assert c.post("/api/tasks/"+tasks["ou_user"]+"/delivery/confirm", json={}).status_code == 403
    assert post(c, grant).status_code == 401
    assert post(c, issue(issuer, profile, tasks)).is_success
    assert c.cookies.get("rp_session_5180")!=previous
    assert c.post("/api/auth/feishu/forget").is_success
    assert c.delete("/api/session").is_success
    assert c.get("/api/tasks").status_code == 401
    assert post(c, issue(issuer, profile, tasks)).status_code==202


def test_forwarded_link_cannot_exchange_when_another_browser_is_approved(setup):
    issuer, browser, profile, tasks, _ = setup
    c, other = browser(), browser()
    grant = issue(issuer, profile, tasks)
    forwarded = post(other, grant)
    assert forwarded.status_code == 202
    code = forwarded.json()["code"]
    assert not issuer.approve(TENANT, "ou_alt", code)
    assert not issuer.approve("different-tenant", "ou_user", code)
    assert post(other, grant).json()=={"status":"pending"}
    assert pair(issuer, c, grant).status_code==200
    assert post(other, grant).status_code==401
    assert other.get("/api/tasks").status_code==401


def test_preview_expiry_post_body_and_task_binding(setup):
    issuer, browser, profile, tasks, _ = setup
    now = issuer.clock()
    issuer = replace(issuer, clock=lambda:now)
    c=browser()
    c.app.state.feishu_sso=issuer
    grant=issue(issuer,profile,tasks)
    assert c.get(feishu_sso.EXCHANGE).status_code==405
    assert post(c, grant, headers={"Sec-Purpose":"prefetch"}).status_code==401
    assert post(c, grant, headers={"Origin":"http://untrusted.invalid"}).status_code==403
    for field in ("role","user_id","task","return_url"):
        result=c.post(feishu_sso.EXCHANGE,json={"grant":grant,field:"injected"})
        assert result.status_code==422 and grant not in result.text
    assert issuer.issue(TENANT,"ou_user",profile["bindings"]["ou_user"],tasks["ou_alt"]) is None
    assert issuer.issue(TENANT,"unbound",profile["bindings"]["ou_user"],tasks["ou_user"]) is None
    pending=post(c,grant)
    assert pending.status_code==202
    c.app.state.feishu_sso=replace(issuer,clock=lambda:now+feishu_sso.TTL)
    assert not c.app.state.feishu_sso.approve(TENANT,"ou_user",pending.json()["code"])
    assert post(c,grant).status_code==401
    assert grant.encode() not in (issuer.root.settings.data_dir/"operator-sessions.sqlite3").read_bytes()


def test_concurrent_exchange_creates_exactly_one_session(setup):
    issuer, browser, profile, tasks, _ = setup
    c=browser()
    grant=issue(issuer,profile,tasks)
    pending=post(c,grant)
    assert issuer.approve(TENANT,"ou_user",pending.json()["code"])
    second=browser()
    second.headers.update({"X-RP-Client":c.headers["x-rp-client"]})
    second.cookies.update(c.cookies)
    with ThreadPoolExecutor(max_workers=2) as threads:
        statuses=sorted(threads.map(lambda a: post(a,grant).status_code,(c,second)))
    assert statuses==[200,401]
    with closing(connect(issuer.root)) as db:
        assert db.execute("SELECT count(*) FROM logins").fetchone()==(1,)


def test_existing_admin_approval_and_binding_revocation(setup):
    issuer, browser, profile, tasks, password = setup
    c=browser()
    admin=profile["bindings"]["ou_admin"]
    assert issuer.issue(TENANT,"ou_admin",admin,tasks["ou_admin"]) is None
    profile["admin_bindings"]["ou_admin"]=admin
    grant=issue(issuer,profile,tasks,"ou_admin")
    m=browser()
    pair(issuer,m,issue(issuer,profile,tasks))
    assert post(m,grant).status_code==409
    assert pair(issuer,c,grant,"ou_admin").json()=={"task":tasks["ou_admin"]}
    assert c.get("/api/admin/users").is_success
    task=tasks["ou_admin"]
    issuer.root.store.patch_task(task, status="completed", report="# 历史零售报告 [R1]",
        research={"retail_query":{"kind":"review"}, "citation_valid":True, "quality":"full"},
        sources=[{"source_id":"R1","excerpt":"历史交易统计"}])
    path="/api/tasks/"+task+"/delivery"
    created=c.post(path,json={"title":"测试经营报告","register_base":True})
    assert created.is_success and created.json()["status"]=="pending_approval"
    assert c.get(path).json()["delivery"]["status"]=="pending_approval"
    assert m.post(path+"/confirm",json={"digest":created.json()["digest"]}).status_code==403
    assert c.post(path+"/confirm",json={"digest":created.json()["digest"]}).json()["status"]=="completed"
    del profile["admin_bindings"]["ou_admin"]
    assert c.get("/api/admin/users").status_code==401
    assert c.post("/api/account/login",json={"username":"admin-account","password":password}).is_success
    assert c.get("/api/admin/users").is_success
    del profile["bindings"]["ou_user"]
    assert m.get("/api/tasks/"+tasks["ou_user"]).status_code==401


def test_pairing_only_in_same_tenant_private_chat(setup):
    issuer, browser, profile, tasks, _ = setup
    c = browser()
    grant = issue(issuer,profile,tasks)
    code = post(c,grant).json()["code"]
    bot = RetailBot(issuer.root,None,profile["bindings"],TENANT, sso=issuer)
    question="确认登录 "+code
    assert not bot.accept(packet("om_sso_case10000",question,actor="ou_user",tenant="wrong"))
    assert not bot.accept(packet("om_sso_case10001",question,actor="ou_alt",tenant=TENANT))
    assert not bot.accept(packet("om_sso_case10002",question,actor="ou_user",tenant=TENANT,chat="group"))
    value=packet("om_sso_case10003",question,actor="ou_user",tenant=TENANT)
    assert bot.accept(value) and not bot.accept(value)
    assert post(c,grant).status_code==200
    with closing(bot.db()) as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()==(0,)
