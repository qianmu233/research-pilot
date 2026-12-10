import base64

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.sandbox_runner import SandboxRunner

BODY = {"name": "test.csv", "content_base64": base64.b64encode(b"group,amount\nA,12\n").decode()}


@pytest.fixture
def auth(monkeypatch):
    key = "sandbox-test-operator-placeholder"
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", key)
    monkeypatch.setenv("RESEARCH_SANDBOX_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_SKILLS_ENABLED", "1")
    for name in ("RESEARCH_ERP_MCP_URL", "RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN"):
        monkeypatch.delenv(name, raising=False)
    return {"Authorization": f"Bearer {key}"}


def submit(client, auth, **options):
    fid = client.post("/api/sandbox/uploads", json=BODY, headers=auth).json()["file_id"]
    body = {"question": "Analyze the attached CSV", "options": {"analysis_file": fid, **options}}
    return client.post("/api/tasks", json=body, headers=auth)


def successful_fixture(self, task_id, file_id, params, timeout):
    folder = self.child(self.artifacts, task_id)
    folder.mkdir()
    (folder / "result.json").write_text("{}", "utf-8")
    return {"status": "completed", "container_removed": True, "files": ["result.json"],
            "statistics": {"raw_rows": 1, "rows": 1, "duplicates_removed": 0, "warnings": [],
                           "statistics": {"amount": {"mean": 12}}}}


def test_sandbox_permissions_and_bounded_analysis(tmp_path, auth, monkeypatch):
    monkeypatch.setattr(SandboxRunner, "execute", successful_fixture)
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.post("/api/sandbox/uploads", json=BODY).status_code == 403
            for unsafe in ("../test.csv", "C:\\test.csv", "test.py", "test.xls"):
                assert client.post("/api/sandbox/uploads", json=BODY | {"name": unsafe}, headers=auth).status_code == 400
            assert client.post("/api/sandbox/uploads", json=BODY | {"content_base64": "坏"}, headers=auth).status_code == 400
            assert submit(client, auth, analysis_model_plan=True).status_code == 400
            response = submit(client, auth, analysis_plan={"value": "amount", "group": "group"})
            ident = response.json()["task_id"]
            view = client.get(f"/api/tasks/{ident}", headers=auth).json()
            assert view["status"] == "completed"
            assert view["research"]["sandbox"]["plan"]["value"] == "amount"
            assert view["model_calls"] == 0 and len(view["external_calls"]) == 1
            assert client.get(f"/api/tasks/{ident}/artifacts/result.json").status_code == 404
            assert client.get(f"/api/tasks/{ident}/artifacts/result.json", headers=auth).json() == {}
            assert client.get(f"/api/tasks/{ident}/artifacts/input.csv", headers=auth).status_code == 404
            assert client.get("/api/tasks").json() == []
    finally:
        runtime.close()


def test_sandbox_restart_after_transient_docker_error(tmp_path, auth, monkeypatch):
    attempts = []

    def flaky(self, task_id, file_id, params, timeout):
        attempts.append(task_id)
        if len(attempts) == 1:
            return {"status": "failed", "code": "SANDBOX_DOCKER_UNAVAILABLE"}
        return successful_fixture(self, task_id, file_id, params, timeout)

    monkeypatch.setattr(SandboxRunner, "execute", flaky)
    settings = Settings(data_dir=tmp_path, workbench_mode=True)
    runtime = ResearchRuntime(settings)
    with TestClient(create_app(runtime)) as client:
        ident = submit(client, auth).json()["task_id"]
        assert client.get(f"/api/tasks/{ident}", headers=auth).json()["status"] == "interrupted"
    runtime.close()
    reopened = ResearchRuntime(settings)
    try:
        with TestClient(create_app(reopened)) as client:
            assert client.post(f"/api/tasks/{ident}/resume", headers=auth).status_code == 202
            view = client.get(f"/api/tasks/{ident}", headers=auth).json()
            assert view["status"] == "completed" and view["model_calls"] == 0
            assert [event["status"] for event in view["external_calls"]] == ["failed", "completed"]
            assert len(attempts) == 2
    finally:
        reopened.close()
