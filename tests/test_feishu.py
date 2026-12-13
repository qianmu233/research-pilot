import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.feishu import CliTransport, FeishuAdapter, FeishuConfig, FeishuError, MockFeishu, parse_cli
from research_pilot.feishu_delivery import DeliveryService
from research_pilot.model import MockResearchModel
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask
from research_pilot.store import LocalStore


@pytest.fixture
def env(monkeypatch):
    key = "fixture-operator-token-at-least-24"
    monkeypatch.setenv("RESEARCH_FEISHU_MODE", "mock")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", key)
    return {"Authorization": "Bearer " + key}


class FakeRemote(MockFeishu):
    def __init__(self):
        self.docs = {}
        self.records = {}
        self.doc_calls = self.base_calls = 0
        self.lose_doc = self.lose_base = self.deny_base = False

    def create_document(self, title, markdown, operation):
        self.doc_calls += 1
        url = super().create_document(title, markdown, operation)
        self.docs[operation] = (title, url)
        assert f"ResearchPilot delivery {operation}" in markdown
        if self.lose_doc:
            raise FeishuError("FEISHU_TIMEOUT", uncertain=True)
        return url

    def find_document(self, title, operation):
        if operation in self.docs and self.docs[operation][0] == title:
            return self.docs[operation][1]

    def create_record(self, fields, token):
        self.base_calls += 1
        if self.deny_base:
            raise FeishuError("FEISHU_PERMISSION_DENIED")
        self.records[fields["交付编号"]] = "rec_test"
        if self.lose_base:
            raise FeishuError("FEISHU_TIMEOUT", uncertain=True)
        return "rec_test"

    def find_record(self, fields):
        return self.records.get(fields["交付编号"])


def validated_task(store):
    ident = store.create_task(CreateTask(question="Review historical retail turnover"))
    store.patch_task(ident, status="completed", report="# Retail\n\nSales [S1]",
                     research={"citation_valid": True, "quality": "full"},
                     sources=[{"source_id": "S1", "excerpt": "Sales"}])
    return store.task(ident)


def test_native_process_environment_limits_and_parsing(tmp_path, monkeypatch):
    fixture = tmp_path / "fake_cli.py"
    fixture.write_text("""import json,os,sys,time
mode=sys.argv[-1]
assert "RESEARCH_OPENAI_API_KEY" not in os.environ
assert "RESEARCH_ERP_MCP_PASSWORD" not in os.environ
if mode == 'slow':
    time.sleep(15)
elif mode == 'overflow':
    print('x' * 1100000)
else:
    print(json.dumps({'ok': True, 'identity': 'user', 'data': {'echo': sys.stdin.buffer.read().decode('utf-8')}}))
""", "utf-8")
    monkeypatch.setenv("RESEARCH_OPENAI_API_KEY", "fixture-not-for-child")
    monkeypatch.setenv("RESEARCH_ERP_MCP_PASSWORD", "fixture-not-for-child")
    real_popen = subprocess.Popen

    def spawn(argv, **kwargs):
        assert argv[:3] == [str(tmp_path / "lark-cli.exe"), "--profile", "demo"]
        assert kwargs["shell"] is False
        return real_popen([sys.executable, str(fixture), argv[-1]], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", spawn)
    cli = CliTransport(FeishuConfig("live", tmp_path / "lark-cli.exe", profile="demo"))
    assert cli.invoke(["echo"], body="多维表格\n$argument")["echo"] == "多维表格\n$argument"
    with pytest.raises(FeishuError, match="FEISHU_TIMEOUT") as timeout:
        cli.invoke(["slow"], timeout=.2, write=True)
    assert timeout.value.uncertain
    with pytest.raises(FeishuError, match="FEISHU_OUTPUT_LIMIT"):
        cli.invoke(["overflow"])
    with pytest.raises(FeishuError, match="FEISHU_CLI_CONFIRMATION_REQUIRED"):
        parse_cli(10, [b"", b""], write=True)
    with pytest.raises(FeishuError, match="FEISHU_PERMISSION_DENIED"):
        parse_cli(1, [b"", b'{"error":{"type":"authorization","message":"secret"}}'], write=True)
    with pytest.raises(FeishuError, match="FEISHU_IDENTITY_MISMATCH"):
        parse_cli(0, [b'{"ok":true,"identity":"bot","data":{}}', b""], write=True)


def test_adapter_contract_routes_and_resource_selection():
    class Transport:
        def __init__(self):
            self.calls = []

        def invoke(self, args, **kwargs):
            self.calls.append((args, kwargs))
            if args[0] == "auth":
                return {"identities": {"user": {"openId": "ou_test", "tokenStatus": "valid"}}}
            if args[0] == "docs":
                assert "--parent-token" in args and "fld_approved" in args
                assert args[-2:] == ["--content", "-"] and kwargs["body"] == "# 报告"
                return {"document": {"document_id": "doc_created"}}
            if args[2].endswith("/blocks"):
                args_json = json.loads(args[-1])
                assert args_json["document_revision_id"] == 7
                return {"items": [{"block_id": "blk_123", "text": {"elements": [
                    {"text_run": {"content": "销售额来源于已批准的文档。"}}
                ]}}]}
            if args[2].endswith("/raw_content"):
                return {"content": "# 报告\nResearchPilot delivery operation"}
            if args[2].endswith("/records"):
                assert kwargs["write"] and json.loads(kwargs["body"])["fields"] == {"任务 ID": "task_123"}
                return {"record": {"record_id": "rec_written"}}
            assert args[2] == "/open-apis/docx/v1/documents/doc_approved"
            return {"document": {"document_id": "doc_approved", "revision_id": 7, "title": "已批准资料"}}

    transport = Transport()
    adapter = FeishuAdapter(FeishuConfig("live", actor="ou_test", folder="fld_approved",
                                        base="base_approved", table="tbl_approved",
                                        sources={"brief": "doc_approved"}), transport)
    assert adapter.document("brief")["blocks"][0]["id"] == "blk_123"
    assert adapter.create_document("报告", "# 报告", "operation").endswith("/doc_created")
    assert adapter.create_record({"任务 ID": "task_123"}, "a-test-token") == "rec_written"
    assert all("--as" in args for args, _ in transport.calls if args[0] != "auth")


def test_agent_snapshot_private_confirmation_and_refusal(tmp_path, env):
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    fake = runtime.feishu.adapter = FakeRemote()
    try:
        with TestClient(create_app(runtime)) as client:
            assert client.get("/api/feishu").status_code == 403
            assert client.post("/api/feishu/snapshots", headers=env, json={"alias": "other-doc"}).status_code == 403
            snap = client.post("/api/feishu/snapshots", headers=env, json={"alias": "retail-brief"}).json()
            prompt = {"question": "比较零售销售额与订单数，完成后发布到飞书并登记多维表格",
                      "options": {"feishu_snapshots": [snap["id"]]}}
            assert client.post("/api/tasks", json=prompt).status_code == 403
            ident = client.post("/api/tasks", headers=env, json=prompt).json()["task_id"]
            assert client.get(f"/api/tasks/{ident}").status_code == 404
            report = client.get(f"/api/tasks/{ident}", headers=env).json()
            assert report["research"]["feishu_plan"]["operation"] == "publish_and_register"
            assert any(item["provenance"]["snapshot_sha256"] == snap["sha256"] for item in report["sources"])
            path = f"/api/tasks/{ident}/delivery"
            proposal = client.get(path, headers=env).json()["delivery"]
            assert proposal["status"] == "pending_approval"
            assert fake.doc_calls == fake.base_calls == 0
            assert client.post(path + "/confirm", headers=env, json={"digest": "0" * 64}).status_code == 409
            proof = {"digest": proposal["digest"]}
            assert client.post(path + "/cancel", headers=env, json=proof).json()["status"] == "cancelled"
            assert client.post(path + "/confirm", headers=env, json=proof).json()["status"] == "cancelled"
            assert fake.doc_calls == fake.base_calls == 0
            other = client.post("/api/tasks", json={"question": "比较零售销售额与订单数"}).json()["task_id"]
            assert client.get(f"/api/tasks/{other}").json()["sources"] == []
    finally:
        runtime.close()


def test_concurrent_confirmation_restart_and_base_only_resume(tmp_path):
    db = tmp_path / "tasks.sqlite3"
    store = LocalStore(db)
    fake = FakeRemote()
    fake.deny_base = True
    config = FeishuConfig("mock")
    service = DeliveryService(store, config, fake)
    task = validated_task(store)
    row = service.prepare(task, "Retail", True)
    gate = threading.Barrier(5)

    def confirm(_):
        gate.wait()
        return service.perform(task, row["digest"])

    with ThreadPoolExecutor(5) as pool:
        assert list(pool.map(confirm, range(5)))
    assert service.current(task["id"])["status"] == "failed_base"
    assert (fake.doc_calls, fake.base_calls) == (1, 1)
    store.close()
    store = LocalStore(db)
    try:
        service = DeliveryService(store, config, fake)
        fake.deny_base = False
        retry = service.current(task["id"])["digest"]
        finished = service.perform(task, retry)
        assert finished["status"] == "completed" and finished["base_registered"]
        assert finished["document_url"] is None
        assert service.perform(task, retry)["status"] == "completed"
        assert (fake.doc_calls, fake.base_calls) == (1, 2)
    finally:
        store.close()


@pytest.mark.parametrize("step", ["doc", "base"])
def test_unknown_outcome_only_reconciles_without_recreating(tmp_path, step):
    store = LocalStore(tmp_path / "tasks.sqlite3")
    try:
        fake = FakeRemote()
        setattr(fake, "lose_" + step, True)
        service = DeliveryService(store, FeishuConfig("mock"), fake)
        task = validated_task(store)
        digest = service.prepare(task, "Retail", True)["digest"]
        assert service.perform(task, digest)["status"] == "unknown_" + step
        assert service.perform(task, digest)["status"] == "unknown_" + step
        result = service.perform(task, service.current(task["id"])["digest"], reconcile=True)
        if step == "doc":
            assert result["status"] == "base_pending" and fake.base_calls == 0
            result = service.perform(task, result["digest"])
        assert result["status"] == "completed"
        assert (fake.doc_calls, fake.base_calls) == (1, 1)
    finally:
        store.close()


def test_disabled_and_no_invalid_report_publication(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCH_FEISHU_MODE", "off")
    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    try:
        assert runtime.feishu is None
        with TestClient(create_app(runtime)) as client:
            assert client.get("/health").json()["feishu_mode"] == "off"
            assert client.get("/api/feishu").status_code == 404
            assert client.post("/api/tasks", json={"question": "Explain evidence retrieval"}).status_code == 202
        task = validated_task(runtime.store)
        task["research"]["citation_valid"] = False
        with pytest.raises(FeishuError, match="FEISHU_REPORT_NOT_ELIGIBLE"):
            DeliveryService(runtime.store, FeishuConfig("mock"), MockFeishu()).prepare(task, "Retail", True)
    finally:
        runtime.close()


def test_structured_provider_can_select_document_only_and_is_budgeted(tmp_path, env):
    from dataclasses import replace

    from research_pilot.feishu_delivery import AgentDeliveryPlan

    class StructuredPlanner(MockResearchModel):
        def generate_multi(self, schema, instruction, payload, timeout):
            assert schema is AgentDeliveryPlan and set(payload) == {"request"}
            assert "target" in instruction
            return {"operation": "publish_document", "title": "净销售对照"}, {"input_tokens": 120, "output_tokens": 30}

    runtime = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True), model=StructuredPlanner())
    # Reuse a deterministic graph fixture, exercising the same structured planning boundary as Qwen/DeepSeek.
    runtime.settings = replace(runtime.settings, model_backend="deepseek")
    try:
        with TestClient(create_app(runtime)) as client:
            snap = client.post("/api/feishu/snapshots", headers=env, json={"alias": "retail-brief"}).json()
            body = {"question": "研究零售净销售额与订单，完成后发布到飞书云文档",
                    "options": {"feishu_snapshots": [snap["id"]], "cloud_consent": True}}
            assert client.post("/api/tasks", headers=env, json=body).json()["detail"] == "FEISHU_CLOUD_CONSENT_REQUIRED"
            body["options"]["feishu_cloud_consent"] = True
            ident = client.post("/api/tasks", headers=env, json=body).json()["task_id"]
            result = client.get(f"/api/tasks/{ident}", headers=env).json()
            proposal = client.get(f"/api/tasks/{ident}/delivery", headers=env).json()["delivery"]
            assert result["model_events"][0]["stage"] == "feishu_delivery_plan"
            assert result["model_events"][0]["input_tokens"] == 120
            assert proposal["plan"]["tools"] == ["publish_document"] and proposal["plan"]["origin"] == "agent"
    finally:
        runtime.close()


def test_expired_writer_claim_reopens_in_unknown_state_without_replay(tmp_path):
    path = tmp_path / "tasks.sqlite3"
    config, fake = FeishuConfig("mock"), FakeRemote()
    store = LocalStore(path)
    service = DeliveryService(store, config, fake)
    task = validated_task(store)
    proposal = service.prepare(task, "Retail", False)
    row, _ = service.claim(task, proposal["digest"])
    fake.create_document(json.loads(row["plan"])["remote_title"], row["markdown"], row["id"])
    with store.conn:
        store.conn.execute("UPDATE feishu_deliveries SET lease_until=1 WHERE id=?", (row["id"],))
    store.close()
    store = LocalStore(path)
    try:
        restored = DeliveryService(store, config, fake)
        assert restored.current(task["id"])["status"] == "unknown_doc"
        assert restored.perform(task, proposal["digest"])["status"] == "unknown_doc"
        digest = restored.current(task["id"])["digest"]
        assert restored.perform(task, digest, reconcile=True)["status"] == "completed"
        assert fake.doc_calls == 1
    finally:
        store.close()


def test_expired_confirmation_requires_new_preview(tmp_path, monkeypatch):
    from research_pilot import feishu_delivery

    store = LocalStore(tmp_path / "tasks.sqlite3")
    try:
        fake = FakeRemote()
        service = DeliveryService(store, FeishuConfig("mock"), fake)
        task = validated_task(store)
        now = feishu_delivery.time.time()
        initial = service.prepare(task, "Retail", False)
        monkeypatch.setattr(feishu_delivery.time, "time", lambda: now + 1801)
        with pytest.raises(FeishuError, match="FEISHU_PREVIEW_CHANGED"):
            service.perform(task, initial["digest"])
        assert fake.doc_calls == 0
        current = service.current(task["id"])
        assert service.perform(task, current["digest"])["status"] == "completed"
        assert fake.doc_calls == 1
    finally:
        store.close()
