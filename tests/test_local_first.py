"""No external requests, no model downloads and no paid calls."""
import secrets
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from research_pilot import ollama_host as host
from research_pilot.accounts import Credentials, create_account
from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.model_registry import Registry, admin_profiles
from research_pilot.runtime import ResearchRuntime


@pytest.fixture
def platform(tmp_path, monkeypatch):
    for name in ("PLATFORM_ENABLED", "ACCOUNTS", "LOCAL_FIRST", "MODEL_SWITCH"):
        monkeypatch.setenv("RESEARCH_"+name, "1")
    key = secrets.token_hex(32)
    monkeypatch.setenv("RESEARCH_OPENAI_API_KEY", key)
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    monkeypatch.setenv("DEMO_FRONTEND_PORT","5180")
    monkeypatch.setattr(host, "inspect_host", lambda:dict(models=[],api=False,preferred=None))
    rt = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True, model_backend="ollama",
                        model_name=host.PIN["model"],model_base_url=host.BASE+"/v1",corpus_enabled=True))
    password = secrets.token_urlsafe(20)
    with TestClient(create_app(rt),base_url="http://127.0.0.1:5180") as client:
        client.headers.update({"sec-fetch-site":"same-origin","x-rp-client":secrets.token_hex(16)})
        for name in ["owner","reader"]:
            create_account(rt,Credentials(username=name,password=password),first=name=="owner")
        yield client,rt,password,key
    rt.close()


def test_reader_cannot_select_paid_model(platform):
    client, rt, password, key = platform
    assert client.post("/api/account/login",json=dict(username="reader",password=password)).is_success
    catalog = client.get("/api/models")
    assert catalog.is_success and "cloud" not in catalog.json() and key not in catalog.text
    assert client.post("/api/models/cloud/deepseek").status_code==403
    assert client.post("/api/models/manage/delete",json={"name":"qwen"}).status_code==403
    for mode in ("single","multi"):
        for provider in ("openai","deepseek","mock"):
            r = client.post("/api/tasks",json=dict(provider=provider,mode=mode,
                            question="Explain workflow isolation",options={"cloud_consent":True}))
            assert r.status_code==403
    for ref in (None,"deepseek","local:unknown"):
        assert client.post("/api/tasks",json=dict(question="Explain workflow isolation",
                                                   model_ref=ref)).status_code==409


def test_admin_no_automatic_paid_fallback(platform,caplog):
    c, rt, password, key = platform
    assert c.post("/api/account/login",json=dict(username="owner",password=password)).is_success
    catalog = c.get("/api/models")
    assert catalog.json()["cloud"][0]["configured"]
    assert key not in catalog.text+c.get("/health").text+caplog.text
    assert not rt.settings.model_api_key and "deepseek" not in rt.profiles
    assert c.post("/api/tasks",json=dict(question="Explain workflow isolation")).status_code==409
    r=c.post("/api/tasks",json=dict(question="Explain workflow isolation",provider="deepseek"))
    assert r.status_code==400 and "CLOUD_CONSENT_REQUIRED" in r.text
    assert key not in r.text+caplog.text


def test_restore_rechecks_role_before_model_construction():
    for provider in ("deepseek","openai"):
        task={"research":{"model":{"provider":provider,"model":"some-model"}}}
        with pytest.raises(HTTPException) as exc:
            Registry().restore(None,{"role":"USER"},task)
        assert exc.value.status_code==403


def test_task_binding_immutable_and_digest_guard(platform,monkeypatch):
    _,rt,_,_=platform
    rows=[dict(name=m,ref="local:"+m,available=True,digest=str(i)*64) for i,m in enumerate(["one","two"])]
    monkeypatch.setattr(host,"inspect_host",lambda:dict(models=rows,preferred=rows[0]["ref"]))
    reg=Registry()
    user={"role":"USER"}
    a=reg.bind(rt,user,"ollama")
    b=reg.bind(rt,user,"ollama","local:two")
    assert a.settings.model_name=="one" and b.settings.model_name=="two"
    assert a.model is not b.model and a.store is b.store and not a.settings.model_api_key
    rows[0]["digest"]="a"*64
    with pytest.raises(HTTPException):
        reg.restore(rt,user,{"research":{"model":a.model_identity}})


def test_confirmation_owner_and_duplicate_download(monkeypatch):
    manager=host.HostManager()
    monkeypatch.setattr(host,"inspect_host",lambda:dict(api=True,models=[dict(name="one:latest")]))
    monkeypatch.setattr(host,"manifest_size",lambda _:123)
    with pytest.raises(ValueError,match="ALREADY"):
        manager.preview("pull","one","owner")
    for name in ("bad/../x","remote:cloud","http://other"):
        with pytest.raises(ValueError):
            manager.preview("pull",name,"owner")
    plan=manager.preview("pull","two","owner")
    assert plan["size"]==123
    with pytest.raises(ValueError):
        manager.confirm("other","two:latest",plan["confirmation"])
    with pytest.raises(ValueError):
        manager.confirm("owner","two:latest","wrong")


def test_cloud_key_separation(monkeypatch):
    monkeypatch.setenv("RESEARCH_OPENAI_API_KEY",secrets.token_hex(32))
    monkeypatch.delenv("RESEARCH_COMPAT_API_KEY",raising=False)
    monkeypatch.setenv("RESEARCH_COMPAT_BASE_URL","https://compat.example/v1")
    monkeypatch.setenv("RESEARCH_COMPAT_MODEL","example")
    profiles=list(admin_profiles())
    assert profiles[0][1]=="https://api.deepseek.com" and not profiles[1][3]
    monkeypatch.setenv("RESEARCH_COMPAT_BASE_URL","http://compat.example/v1")
    assert len(list(admin_profiles()))==1


def test_pull_progress_and_completion(monkeypatch):
    from contextlib import contextmanager
    manager=host.HostManager()
    manager.progress=dict(total=100,running=True)
    def events():
        yield '{"digest":"a","completed":30}'
        yield '{"digest":"a","completed":50}'
        yield '{"digest":"b","completed":40}'
        assert manager.progress["completed"]==90
        yield '{"status":"success"}'
    @contextmanager
    def stream(*args,**kwargs):
        yield SimpleNamespace(raise_for_status=lambda:None,iter_lines=events)
    monkeypatch.setattr(host.httpx,"stream",stream)
    manager._pull("foo")
    assert manager.progress==dict(total=100,running=False,completed=100,status="success")


def test_bootstrap_does_not_rekey_history(tmp_path,monkeypatch):
    from scripts.local_profile import prepare
    for name in ("RESEARCH_DATA_DIR","RESEARCH_DEPLOYMENT","RESEARCH_SKILLS_CONFIG"):
        monkeypatch.delenv(name,raising=False)
    history = tmp_path/"data/enterprise-platform"
    history.mkdir(parents=True)
    with pytest.raises(SystemExit):
        prepare(tmp_path)
    clean=tmp_path/"new"
    clean.mkdir()
    prepare(clean)
    profile=clean/".env.local-first"
    original=profile.read_bytes()
    prepare(clean)
    assert original==profile.read_bytes() and b"API_KEY" not in original


def test_catalog_runtime_and_local_only(monkeypatch):
    digest = "a"*64
    def respond(path,payload=None):
        if path=="/api/version":
            return {"version":"test"}
        if path=="/api/ps":
            return {"models":[dict(name="new:1",size_vram=0)]}
        if path=="/api/tags":
            return {"models":[dict(name=name,size=1,digest=digest) for name in ("new:1","other:cloud","remote")]}
        return {"capabilities":["completion"],"remote_host":payload["model"]=="remote"}
    monkeypatch.setattr(host,"read_json",respond)
    info=host.inspect_host()
    assert info["preferred"]=="local:new:1"
    assert [m["available"] for m in info["models"]]==[True,False,False]
    assert info["models"][0]["loaded"] and info["models"][0]["vram"]==0


def test_no_generation_on_cloud_directory_check(platform,monkeypatch):
    from research_pilot import model_registry
    c,rt,password,key=platform
    assert c.post("/api/account/login",json=dict(username="owner",password=password)).is_success
    hits=[]
    def directory(url,**kwargs):
        hits.append(url)
        assert kwargs["headers"]["Authorization"]=="Bearer "+key and not kwargs["follow_redirects"]
        return SimpleNamespace(is_success=True,json=lambda:{"data":[{"id":"deepseek-flash"}]})
    monkeypatch.setattr(model_registry.httpx,"get",directory)
    response=c.post("/api/models/cloud/deepseek")
    assert response.json()=={"ok":True}
    assert hits==["https://api.deepseek.com/models"]
    assert key not in c.get("/api/models").text
