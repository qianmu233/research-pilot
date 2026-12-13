import secrets

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime


@pytest.fixture
def platform(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("RESEARCH_PLATFORM_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", key)
    monkeypatch.setenv("DEMO_FRONTEND_PORT", "5180")
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    client = TestClient(create_app(runtime), base_url="http://127.0.0.1:5180")
    headers = {"sec-fetch-site": "same-origin", "x-rp-client": secrets.token_hex(16)}
    with client:
        yield runtime, client, headers, key
    runtime.close()


def test_session_survives_app_restart_and_revokes(platform):
    rt, client, headers, key = platform
    endpoint = "/api/session"
    assert client.post(endpoint, headers=headers).status_code == 403
    result = client.post(endpoint, headers={**headers, "Authorization": "Bearer " + key})
    assert result.status_code == 200 and "HttpOnly" in result.headers["set-cookie"]
    assert key not in result.headers["set-cookie"] and key not in result.text
    with TestClient(create_app(rt), base_url="http://127.0.0.1:5180") as fresh:
        fresh.cookies.update(client.cookies)
        assert fresh.get("/api/platform/cases", headers=headers).status_code == 200
        assert fresh.delete(endpoint, headers=headers).status_code == 200
    assert client.get("/api/platform/cases", headers=headers).status_code == 401


@pytest.mark.parametrize("override", [
    {"sec-fetch-site": "same-site"}, {"origin": "http://127.0.0.1:5196"},
    {"host": "localhost:5180"}, {"x-rp-client": "0" * 32},
])
def test_session_cannot_be_used_from_another_client(platform, override):
    _, c, h, key = platform
    assert c.post("/api/session", headers={**h, "Authorization": "Bearer " + key}).is_success
    assert c.get("/api/platform/cases", headers={**h, **override}).status_code == 401


def test_provider_rejects_unavailable_and_never_falls_back(platform):
    rt, c, _, _ = platform
    request = {"question": "Explain the graph API", "provider": "deepseek"}
    assert c.post("/api/tasks", json=request).status_code == 409
    assert c.post("/api/tasks", json={**request, "provider": "unknown"}).status_code == 422
    assert not rt.store.list_tasks(10, ())


def test_provider_uses_task_identity_and_shared_lock(platform):
    rt, _, _, _ = platform
    other = object()
    rt.profiles["ollama"] = other
    old = {"research": {"model": {"provider": "ollama"}}}
    rt.default_provider = "mock"
    assert rt.task_runtime(old) is other
    with pytest.raises(ValueError, match="PINNED_MODEL_UNAVAILABLE"):
        rt.task_runtime({"research": {"model": {"provider": "deepseek"}}})
