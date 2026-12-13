from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask


def test_platform_case_joins_authorized_tasks_once_without_dispatching_delivery(tmp_path, monkeypatch):
    key = "platform-operator-fixture-local"
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", key)
    monkeypatch.setenv("RESEARCH_PLATFORM_ENABLED", "1")
    monkeypatch.setenv("RESEARCH_FEISHU_MODE", "mock")
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    headers = {"Authorization": "Bearer " + key}
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.post("/api/platform/cases", json={"title": "Retail quality study"}).status_code == 403
            ident = client.post("/api/platform/cases", headers=headers, json={"title": "Retail quality study"}).json()["id"]
            route = "/api/platform/cases/" + ident
            assert client.post(route + "/report", headers=headers).status_code == 409
            tasks = {}
            specs = {"research": None, "file": {"analytics_file": "1" * 32}, "erp": {"analytics_erp": True}}
            for stage, options in specs.items():
                task = runtime.store.create_task(CreateTask(question="Question for " + stage, mode="multi",
                                                             options=options), runtime.platform_scope)
                runtime.store.patch_task(task, status="completed", report=f"## {stage}\n\nSupported result [S1].",
                    research={"citation_valid": True, "quality": "partial" if stage == "research" else "full"},
                    sources=[{"source_id": "S1", "title": stage, "locator": f"fixture:{stage}",
                              "source_type": "local", "retrieved_at": "2026-12-12", "query": stage, "excerpt": stage}])
                tasks[stage] = task
            assert client.put(route + "/stages/file", headers=headers, json={"task_id": tasks["erp"]}).status_code == 409
            for stage, task in tasks.items():
                assert client.put(route + "/stages/" + stage, headers=headers, json={"task_id": task}).status_code == 200
            with ThreadPoolExecutor(2) as pool:
                reports = list(pool.map(lambda _: client.post(route + "/report", headers=headers).json(), range(2)))
            report_id = reports[0]["report_task_id"]
            assert reports[1]["report_task_id"] == report_id
            path = f"/api/tasks/{report_id}"
            assert client.get(path).status_code == 404
            result = client.get(path, headers=headers).json()
            assert result["research"]["quality"] == "partial"
            assert [source["source_id"] for source in result["sources"]] == ["S1", "S2", "S3"]
            assert all(f"[S{n}]" in result["report"] for n in range(1, 4))
            assert "> research [S1]" in result["report"]
            assert client.get(path + "/delivery", headers=headers).json()["delivery"] is None
            assert client.put(route + "/stages/file", headers=headers, json={"task_id": tasks["file"]}).status_code == 409
            assert client.get("/api/platform/overview").json()["items"] == []
            overview = client.get("/api/platform/overview", headers=headers).json()["items"]
            assert sum(item["kind"] == "case" for item in overview) == 1
    finally:
        runtime.close()
