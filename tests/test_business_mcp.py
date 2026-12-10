import os

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.erp_mcp import ErpMcp, McpFailure, render_business
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask

pytest.importorskip("jsonschema")

SCHEMA = {"type": "object", "properties": {"from": {"type": "string"}, "until": {"type": "string"}},
          "required": ["from", "until"], "additionalProperties": False}
SALES = {"query_sales": {"name": "query_sales", "description": "Historical sales", "parameters": SCHEMA}}
BODY = {"question": "查询 2011-10-01 到 2011-10-04 的销售额", "mode": "multi", "options": {"use_erp": True}}


def test_reporting_disjoint_sales_windows_uses_exact_rounded_delta():
    def evidence(ident, first, end, sales):
        return {"id": ident, "tool": "query_sales", "arguments": {"from": first, "until": end},
                "queried_at": "2026-12-10", "request_id": "fixture",
                "data": {"currency": "GBP", "netSales": sales, "netUnits": 2, "invoices": 1}}

    earlier = evidence("B2", "2021-01-01", "2021-01-03", 40.02)
    later = evidence("B1", "2021-02-01", "2021-02-03", 30.01)
    report = render_business([later, earlier], [])
    assert "[B1] 相对 [B2] 变动 -10.01 GBP" in report
    assert "区间对照" not in render_business(
        [earlier, evidence("B1", "2021-01-02", "2021-01-04", 30.01)], [])


@pytest.fixture
def config(monkeypatch):
    key = "a-local-test-operator-secret-only"
    for name, value in {"RESEARCH_OPERATOR_TOKEN": key, "RESEARCH_ERP_MCP_URL":
                        "http://127.0.0.1:28088/api/retail/mcp", "RESEARCH_ERP_MCP_ROLE": "finance",
                        "RESEARCH_ERP_MCP_USERNAME": "finance", "RESEARCH_ERP_MCP_PASSWORD": "fixture"}.items():
        monkeypatch.setenv(name, value)
    return {"Authorization": f"Bearer {key}"}


def fake_erp(monkeypatch, calls):
    async def discover(self):
        return "2025-11-25", SALES

    async def call(self, name, args):
        calls.append((name, args))
        return {"status": "completed", "request_id": "test-ref-01", "data": {"netSales": 75602.51, "invoices": 127}}

    monkeypatch.setattr(ErpMcp, "_discover", discover)
    monkeypatch.setattr(ErpMcp, "_call", call)


def test_protected_business_data_and_legacy_routes(tmp_path, config, monkeypatch):
    calls = []
    fake_erp(monkeypatch, calls)
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.get("/api/erp/tools").status_code == 403
            assert client.get("/api/erp/tools?refresh=true", headers=config).json()["tools"][0]["name"] == "query_sales"
            assert client.post("/api/tasks", json=BODY).status_code == 403
            task = client.post("/api/tasks", json=BODY, headers=config).json()["task_id"]
            assert not client.get("/api/tasks").json()
            for route in ("", "/report", "/trace"):
                assert client.get(f"/api/tasks/{task}{route}").status_code == 404
            for action in ("resume", "cancel"):
                assert client.post(f"/api/tasks/{task}/{action}").status_code == 404
            view = client.get(f"/api/tasks/{task}", headers=config).json()
            assert view["status"] == "completed" and not view["sources"]
            assert len(view["external_calls"]) == 1 and view["model_calls"] == 0
            assert view["research"]["business_evidence"][0]["request_id"] == "test-ref-01"
            assert len(calls) == 1
            assert client.post("/api/tasks", json={"question": "Explain document checkpointing"}).status_code == 202
    finally:
        runtime.close()


def test_mcp_recovery_reuses_completed_tool_result(tmp_path, config, monkeypatch):
    calls = []
    fake_erp(monkeypatch, calls)
    settings = Settings(data_dir=tmp_path, workbench_mode=True)
    first = ResearchRuntime(settings, multi_interrupt_before=["erp_report"])
    task = first.create_task(CreateTask.model_validate(BODY), config["Authorization"])
    first.run_task(task)
    assert first.get_task(task)["status"] == "interrupted" and len(calls) == 1
    first.close()
    second = ResearchRuntime(settings)
    try:
        second.run_task(task)
        assert second.get_task(task)["status"] == "completed" and len(calls) == 1
        assert "75602.51" in second.get_task(task)["report"]
    finally:
        second.close()


def test_mcp_errors_do_not_prevent_document_work(tmp_path, config, monkeypatch):
    async def down(self):
        raise McpFailure("MCP_UNAVAILABLE")

    monkeypatch.setattr(ErpMcp, "_discover", down)
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        task = runtime.create_task(CreateTask.model_validate(BODY), config["Authorization"])
        runtime.run_task(task)
        assert runtime.get_task(task)["tool_errors"] == ["MCP_UNAVAILABLE"]
        normal = runtime.create_task(CreateTask(question="A local document research question"))
        runtime.run_task(normal)
        assert runtime.get_task(normal)["status"] == "completed"
        assert runtime.erp.config.role == os.environ["RESEARCH_ERP_MCP_ROLE"]
        with pytest.raises(McpFailure, match="MCP_INVALID_ARGUMENT"):
            runtime.erp.validate("query_sales", {"from": "x", "until": "x", "role": "admin"}, SALES)
    finally:
        runtime.close()
