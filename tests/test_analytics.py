import base64
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from research_pilot.analytics_plan import AnalyticsError, Intent, choose, compile_query, planner_schema
from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.erp_mcp import ErpMcp
from research_pilot.runtime import ResearchRuntime
from research_pilot.sandbox_runner import SandboxRunner
from research_pilot.schema import CreateTask

SCHEMA = {"invoice_date": {"kind": "date", "sensitive": False}, "invoice_no": {"kind": "text", "sensitive": False},
          "country": {"kind": "text", "sensitive": False}, "stock_code": {"kind": "text", "sensitive": False},
          "net_amount": {"kind": "number", "sensitive": False}, "customer_id": {"kind": "text", "sensitive": True}}
BODY = {"name": "sales.csv", "content_base64": base64.b64encode(b"country,net_amount\nUK,12\n").decode()}
QUALITY = {"columns": SCHEMA, "rows": 1, "column_count": 6, "duplicates": 0, "sample": []}
QUESTION = "2011-01-01 到 2012-01-01 的月度销售额和商品排行"


@pytest.fixture
def operator(monkeypatch):
    key = "analytics-test-local-operator-only"
    for name, value in {"RESEARCH_OPERATOR_TOKEN": key, "RESEARCH_ANALYTICS_ENABLED": "1",
                        "RESEARCH_SKILLS_ENABLED": "1", "RESEARCH_SANDBOX_ENABLED": "1",
                        "RESEARCH_FEISHU_MODE": "mock"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RESEARCH_ERP_MCP_URL", raising=False)
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def sandbox(monkeypatch):
    calls = []

    def run(self, ident, file_id, params, *, timeout):
        action = params["action"]
        calls.append(action)
        if action == "profile":
            return QUALITY
        if action in {"preview_clean", "clean"}:
            if action == "clean":
                folder = self.child(self.artifacts, ident)
                folder.mkdir(exist_ok=True)
                for name in ("cleaned.csv", "export.csv"):
                    (folder / name).write_text("country,net_amount\nUK,12\n", "utf-8")
            return {"before": QUALITY, "after": QUALITY, "audit": {"deleted_rows": 0}}
        if action == "explain":
            return {"plan": ["SCAN sales"], "notes": []}
        folder = self.child(self.artifacts, ident)
        folder.mkdir(exist_ok=True)
        (folder / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        return {"rows": [{"bucket": "2011-01", "metric": 12}], "chart": "chart.png"}

    monkeypatch.setattr(SandboxRunner, "copilot", run)
    return calls


def test_closed_compiler_resolves_schema_and_binds_dates():
    month, rank = choose(QUESTION, SCHEMA)
    sql = compile_query(month, SCHEMA)
    assert 'substr("invoice_date",1,7)' in sql["sql"]
    assert sql["params"] == ["2011-01-01", "2012-01-01", 100]
    assert rank.group == "stock_code"
    for intent in (Intent(measure="sum", value="unknown"), Intent(measure="rows", group="customer_id"),
                   Intent(measure="sum", value="net_amount", date_column="invoice_date",
                          from_date="2012-01-01", until_date="2011-01-01")):
        with pytest.raises(AnalyticsError):
            compile_query(intent, SCHEMA)
    properties = planner_schema(SCHEMA)["$defs"]["Intent"]["properties"]
    assert properties["date_column"]["enum"] == [None, "invoice_date"]
    assert "customer_id" not in properties["group"]["enum"]
    assert "customer_id" in properties["value"]["enum"]
    assert "HAVING COUNT(*) >= 5" in compile_query(choose("Please measure repeat customer rates", SCHEMA)[0],
                                                  SCHEMA)["sql"]
    relative = choose("查询过去12个月的销售额", SCHEMA)[0]
    assert relative.from_date < relative.until_date and relative.date_column == "invoice_date"
    with pytest.raises(AnalyticsError, match="EXPLICIT_RANGE"):
        choose("查询过去100个月的销售额", SCHEMA)


def test_cleaning_preview_requires_matching_confirmation_and_reuses_output(tmp_path, operator, sandbox):
    with TestClient(create_app(runtime := ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True)))) as client:
        try:
            assert client.post("/api/analytics/uploads", json=BODY).status_code == 403
            original = client.post("/api/analytics/uploads", json=BODY, headers=operator).json()
            preview = client.post("/api/analytics/cleaning",
                                  json={"file_id": original["file_id"], "rules": {}}, headers=operator).json()
            path = f'/api/analytics/cleaning/{preview["id"]}'
            assert sandbox == ["profile", "preview_clean"]
            assert client.get(path + "/export", headers=operator).status_code == 409
            assert client.post(path + "/confirm", json={"digest": "0" * 64}, headers=operator).status_code == 409
            with ThreadPoolExecutor(2) as pool:
                confirms = list(pool.map(lambda _: client.post(path + "/confirm",
                    json={"digest": preview["digest"]}, headers=operator), range(2)))
            assert all(x.status_code == 200 for x in confirms)
            cleaned = client.post(path + "/confirm", json={"digest": preview["digest"]}, headers=operator).json()
            assert cleaned["status"] == "completed" and cleaned["attempts"] == 1
            assert cleaned["output"]["file_id"] != original["file_id"]
            assert sandbox.count("clean") == 1
            assert client.get(path + "/export", headers=operator).status_code == 200
            assert client.get(path + "/export").status_code == 403
            assert runtime.sandbox.file(original["file_id"])[0]["sha256"] == original["sha256"]
        finally:
            runtime.close()


def test_task_checkpoint_approval_parallel_results_and_mock_delivery(tmp_path, operator, sandbox):
    settings = Settings(data_dir=tmp_path, workbench_mode=True)
    first = ResearchRuntime(settings, multi_interrupt_before=["analytics_report"])
    with TestClient(create_app(first)) as client:
        file_id = client.post("/api/analytics/uploads", json=BODY, headers=operator).json()["file_id"]
        created = client.post("/api/tasks", json={"question": QUESTION, "mode": "multi",
                              "options": {"analytics_file": file_id}}, headers=operator)
        task = created.json()["task_id"]
        path = f"/api/tasks/{task}"
        pending = client.get(path, headers=operator).json()
        assert pending["status"] == "interrupted" and pending["phase"] == "analytics_approval"
        assert len(pending["research"]["analytics"]["jobs"]) == 2
        assert sandbox.count("query") == 0
        assert client.post(path + "/resume", headers=operator).status_code == 202
        assert sandbox.count("query") == 0
        assert client.post(path + "/analytics/confirm", json={"digest": "0" * 64}, headers=operator).status_code == 409
        body = {"digest": pending["research"]["analytics"]["digest"]}
        assert client.post(path + "/analytics/confirm", json=body).status_code == 403
        assert client.post(path + "/analytics/confirm", json=body, headers=operator).status_code == 202
        assert sandbox.count("query") == 2
    first.close()
    second = ResearchRuntime(settings)
    try:
        with TestClient(create_app(second)) as client:
            assert client.post(path + "/resume", headers=operator).status_code == 202
            result = client.get(path, headers=operator).json()
            assert result["status"] == "completed"
            assert len(result["sources"]) == 2 and result["research"]["citation_valid"]
            assert result["model_calls"] == 0
            assert client.get(path + "/analytics/artifacts/1", headers=operator).status_code == 200
            assert client.get(path + "/analytics/artifacts/1").status_code == 403
            assert client.post(path + "/analytics/confirm", json=body, headers=operator).status_code == 202
            assert sandbox.count("query") == 2
            preview = client.post(path + "/delivery", json={"title": "Retail report", "register_base": True},
                                  headers=operator)
            assert preview.status_code == 200
            assert preview.json()["status"] == "pending_approval"
            delivery = client.post(path + "/delivery/confirm", json={"digest": preview.json()["digest"]},
                                   headers=operator)
            assert delivery.status_code == 200 and delivery.json()["status"] == "completed"
    finally:
        second.close()


def test_erp_uses_discovered_schema_and_redacts_results(tmp_path, operator, monkeypatch):
    for key, value in {"RESEARCH_ERP_MCP_URL": "http://127.0.0.1:28088/api/retail/mcp",
                       "RESEARCH_ERP_MCP_ROLE": "finance", "RESEARCH_ERP_MCP_USERNAME": "finance",
                       "RESEARCH_ERP_MCP_PASSWORD": "fixture"}.items():
        monkeypatch.setenv(key, value)
    calls = []
    schema = {"type": "object", "properties": {"from": {"type": "string"}, "until": {"type": "string"}},
              "required": ["from", "until"], "additionalProperties": False}

    async def discover(self):
        tool = "query_sales"
        return "2025-11-25", {tool: {"name": tool, "description": "Historical sales", "parameters": schema}}

    async def call(self, name, arguments):
        calls.append(name)
        return {"status": "completed", "request_id": "r1", "data": {"netSales": 15.5, "customer_id": "private"}}

    monkeypatch.setattr(ErpMcp, "_discover", discover)
    monkeypatch.setattr(ErpMcp, "_call", call)
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        task_id = runtime.create_task(CreateTask(question=QUESTION, mode="multi", options={"analytics_erp": True}),
                                      operator["Authorization"])
        runtime.run_task(task_id)
        result = runtime.get_task(task_id)
        assert result["status"] == "interrupted" and calls == []
        with TestClient(create_app(runtime)) as client:
            path = f"/api/tasks/{task_id}"
            approval = {"digest": result["research"]["analytics"]["digest"]}
            assert client.post(path + "/analytics/confirm", headers=operator, json=approval).status_code == 202
            task = client.get(path, headers=operator).json()
            assert task["status"] == "completed" and calls == ["query_sales"]
            assert "15.5" in task["report"] and "customer_id" not in task["report"]
            assert "private" not in str(task["research"]["analytics"]["results"])
    finally:
        runtime.close()


def test_feature_opt_out_leaves_normal_research_available(tmp_path, monkeypatch):
    monkeypatch.delenv("RESEARCH_ANALYTICS_ENABLED", raising=False)
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.get("/health").json()["analytics_enabled"] is False
            assert client.post("/api/analytics/uploads", json=BODY).status_code == 404
            assert client.post("/api/tasks", json={"question": QUESTION, "mode": "multi",
                               "options": {"analytics_erp": True}}).status_code == 400
            normal = client.post("/api/tasks", json={"question": "Explain LangGraph checkpoint recovery"})
            assert normal.status_code == 202
            assert client.get(f"/api/tasks/{normal.json()['task_id']}").json()["status"] == "completed"
    finally:
        runtime.close()
