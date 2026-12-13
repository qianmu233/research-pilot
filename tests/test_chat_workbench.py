import asyncio
import base64
import json
import secrets

import pytest
from fastapi.testclient import TestClient

from research_pilot.accounts import Credentials, create_account
from research_pilot.api import create_app
from research_pilot.chat_api import context
from research_pilot.chat_routing import route
from research_pilot.chat_store import ChatHistory
from research_pilot.config import Settings
from research_pilot.model import MockResearchModel
from research_pilot.runtime import ResearchRuntime
from test_retail_vertical import snapshot  # noqa: F401

URL = "/api/chat/conversations"
BASE = "http://127.0.0.1:5180"


@pytest.fixture
def workbench(tmp_path, monkeypatch, snapshot):
    monkeypatch.setenv("RESEARCH_ACCOUNTS", "1")
    monkeypatch.setenv("RESEARCH_PLATFORM_ENABLED", "1")
    monkeypatch.setenv("DEMO_FRONTEND_PORT", "5180")
    monkeypatch.setenv("RESEARCH_FEISHU_MODE", "mock")
    monkeypatch.setenv("RESEARCH_LOCAL_FIRST", "0")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    settings = Settings(data_dir=tmp_path / "workbench", workbench_mode=True)
    rt = ResearchRuntime(settings)
    password = secrets.token_urlsafe(20)
    with TestClient(create_app(rt), base_url=BASE) as client:
        client.headers.update({"sec-fetch-site": "same-origin", "x-rp-client": secrets.token_hex(16)})
        for username in ("chat-admin", "chat-member"):
            create_account(rt, Credentials(username=username, password=password), first=username == "chat-admin")
        yield client, rt, password
    rt.close()


def login(client, password, username="chat-admin"):
    assert client.post("/api/account/login", json={"username": username, "password": password}).is_success
    return client.get("/api/account").json()


def turn(client, text, ident="", **fields):
    path = URL + ("/" + ident if ident else "") + "/messages"
    body = {"content": text, "provider": "mock", **fields}
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in response.text.splitlines()]


def test_routes_do_not_invoke_model_for_standard_questions():
    tests = {
        "你好": "chat", "什么是 Spring Boot？": "chat", "帮我写一段 Python 代码": "chat",
        "请解释这段 SQL 的销售额列": "chat", "分析这段程序": "chat",
        "今天天气怎么样？": "notice", "查询2011年11月净销售额": "retail",
        "查询本月的有效订单数": "notice", "哪些商品销售额最高？": "retail",
        "查询2011年11月英国的净销售额": "notice",
        "生成2011年11月经营复盘报告": "retail_task",
        "分析商品销售下降的原因": "retail_task", "对比不同地区的经营表现": "retail_task",
        "调研最新 Agent 技术并生成报告": "research",
        "基于多个知识文档完成综合分析": "research",
    }
    assert {text: route(text, "auto")[0] for text in tests} == tests


def test_multi_turn_stream_context_and_regenerate(workbench, monkeypatch):
    c, rt, password = workbench
    seen = []

    async def spy(self, messages, *args, **kwargs):
        seen.append(messages)
        yield "## 回复", {}
        yield "\n\n```python\nprint(42)\n```", {"input_tokens": 17, "output_tokens": 8}

    monkeypatch.setattr(MockResearchModel, "chat", spy)
    login(c, password)
    first = turn(c, "什么是 RAG？")
    assert [x["event"] for x in first] == ["start", "delta", "delta", "end"]
    ident = first[0]["conversation"]["id"]
    second = turn(c, "它与 Fine-tuning 的区别？", ident)
    assert ("human", "什么是 RAG？") in seen[1]
    assert seen[1][-2][0] == "ai"
    assert second[-1]["message"]["metadata"]["usage"] == {"input_tokens": 17, "output_tokens": 8}
    assert len(c.get(URL + "/" + ident).json()["messages"]) == 4
    assert turn(c, "另一个会话")[0]["conversation"]["id"] != ident
    assert len(seen[2]) == 2
    regenerated = c.post(URL + "/" + ident + "/regenerate", json={"provider": "mock"})
    assert regenerated.is_success and "print(42)" in regenerated.text
    refreshed = c.get(URL + "/" + ident).json()["messages"]
    assert len(refreshed) == 4 and refreshed[-1]["id"] != second[-1]["message"]["id"]
    assert rt.store.list_tasks(50) == []


def test_history_search_rename_and_cross_account_cleanup(workbench):
    c, rt, password = workbench
    login(c, password)
    left = turn(c, "唯一历史词 token%abc")
    ident = left[0]["conversation"]["id"]
    assert c.get(URL, params={"q": "%abc"}).json()["items"][0]["id"] == ident
    assert c.get(URL, params={"q": "%%%%"}).json()["items"] == []
    assert c.patch(URL + "/" + ident, json={"title": "调整后的标题"}).json()["title"] == "调整后的标题"
    assert c.get(URL, params={"q": "调整后的"}).json()["items"][0]["id"] == ident
    login(c, password, "chat-member")
    assert c.get(URL).json()["items"] == []
    assert c.get(URL + "/" + ident).status_code == 404
    assert c.patch(URL + "/" + ident, json={"title": "other"}).status_code == 404
    assert c.delete(URL + "/" + ident).status_code == 404
    assert c.delete(URL).is_success
    login(c, password)
    assert len(c.get(URL + "/" + ident).json()["messages"]) == 2
    assert c.delete(URL + "/" + ident).is_success
    assert c.get(URL + "/" + ident).status_code == 404
    assert rt.store.conn.execute("SELECT count(*) FROM chat_messages").fetchone()[0] == 0


def test_cloud_authorization_and_no_implicit_cloud_fallback(workbench):
    c, _, password = workbench
    login(c, password, "chat-member")
    assert c.post(URL + "/messages", json={"content": "你好", "provider": "deepseek",
                                          "cloud_consent": True}).status_code == 403
    assert c.post(URL + "/messages", json={"content": "你好", "provider": "mock"}).status_code == 403
    assert c.post(URL + "/messages", json={"content": "你好"}).status_code == 409
    login(c, password)
    assert c.post(URL + "/messages", json={"content": "你好", "provider": "deepseek"}).json() == {
        "detail": "CHAT_CLOUD_CONSENT_REQUIRED"}
    assert c.get(URL).json()["items"] == []


def test_weather_and_business_query_do_not_add_tasks(workbench):
    c, rt, password = workbench
    login(c, password, "chat-member")
    weather = turn(c, "今天天气怎么样？", provider="ollama")[-1]["message"]
    assert "没有实时" in weather["content"] and weather["metadata"]["route"] == "notice"
    metrics = turn(c, "查询2011年11月净销售额及有效订单数", provider="ollama")[-1]["message"]["metadata"]
    assert metrics["retail"]["results"]["sales"]["net_gbp"] == "16"
    assert metrics["retail"]["results"]["sales"]["orders"] == 3
    assert "provider" not in metrics
    assert c.get("/api/tasks").json() == [] and rt.store.list_tasks(40) == []


def test_launch_retail_and_research_then_delete_chat(workbench):
    c, rt, password = workbench
    login(c, password)
    review = turn(c, "生成2011年11月经营复盘报告")
    ident = review[0]["conversation"]["id"]
    task_id = review[-1]["message"]["metadata"]["task_id"]
    assert rt.store.task(task_id)["research"]["quality"] == "full"
    general = turn(c, "调研向量数据库的索引策略并生成报告", ident)
    general_id = general[-1]["message"]["metadata"]["task_id"]
    assert rt.store.task(general_id)["mode"] == "multi"
    report_before = c.get("/api/tasks/" + task_id + "/report").json()["markdown"]
    delivery_path = "/api/tasks/" + task_id + "/delivery"
    preview = c.post(delivery_path, json={"title": "复盘验收", "register_base": True}).json()
    assert preview["status"] == "pending_approval"
    assert c.post(delivery_path + "/confirm", json={"digest": preview["digest"]}).json()["status"] == "completed"
    receipt = c.get(delivery_path).json()["delivery"]
    assert c.delete(URL).is_success
    assert c.get("/api/tasks/" + task_id + "/report").json()["markdown"] == report_before
    assert c.get(delivery_path).json()["delivery"] == receipt
    assert rt.store.task(general_id)


def test_attachments_use_private_file_parser_and_same_conversation(workbench, monkeypatch):
    c, _, password = workbench
    login(c, password)
    payload = {"name": "private.txt", "content_base64": base64.b64encode(b"Private matter content about RAG.").decode()}
    doc = c.post("/api/files", json=payload).json()["document_id"]
    observed = []

    async def spy(self, messages, *args, **kwargs):
        observed.append(messages[-1][1])
        yield "a", {}

    monkeypatch.setattr(MockResearchModel, "chat", spy)
    r = turn(c, "总结这个文件", document_id=doc)
    ident = r[0]["conversation"]["id"]
    turn(c, "文件还有哪些信息？", ident)
    turn(c, "我们在讨论哪个文件？")
    assert all("Private matter" in item for item in observed[:2])
    assert "Private matter" not in observed[2]
    login(c, password, "chat-member")
    assert c.post(URL + "/messages", json={"content": "总结", "document_id": doc}).status_code == 404


def test_stream_disconnect_persists_partial_and_prevents_stale_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCH_ACCOUNTS", "1")
    monkeypatch.setenv("RESEARCH_LOCAL_FIRST", "0")
    monkeypatch.setenv("RESEARCH_OPERATOR_TOKEN", secrets.token_hex(32))
    rt = ResearchRuntime(Settings(data_dir=tmp_path, workbench_mode=True))
    app = create_app(rt)

    async def stalled(self, messages, *args, **kwargs):
        yield "partial", {}
        await asyncio.sleep(30)

    monkeypatch.setattr(MockResearchModel, "chat", stalled)

    async def exercise():
        async with app.router.lifespan_context(app):
            from starlette.requests import Request

            endpoint = next(r.endpoint for r in app.routes if r.path == URL + "/messages")
            app.state.identity = {"id": "isolated", "role": "ADMIN"}
            scope = {"type": "http", "state": {"identity": app.state.identity}, "headers": []}
            # Invoke the real iterator and close it at the same boundary used for disconnection.
            from fastapi import BackgroundTasks
            from research_pilot.chat_api import Send

            body = Send(content="流式测试", provider="mock")
            stream = (await endpoint(body, Request(scope), BackgroundTasks())).body_iterator
            first = json.loads(await anext(stream))
            assert json.loads(await anext(stream))["text"] == "partial"
            await stream.aclose()
            ledger = ChatHistory(rt.store, "isolated")
            ident = first["conversation"]["id"]
            stopped = ledger.detail(ident)["messages"][-1]
            assert stopped["status"] == "stopped" and stopped["content"] == "partial"
            _, _, new, _ = ledger.begin(ident, "", {}, {"route": "chat"}, "mock", regenerate=True)
            assert not ledger.save(ident, stopped["id"], "stale", "completed", {})
            assert new["id"] != stopped["id"]

    try:
        asyncio.run(exercise())
    finally:
        rt.close()


def test_context_discards_whole_old_turns_and_bounds_attachment():
    cfg = Settings(model_context_tokens=2048)
    previous = [{"content": "旧" * 600}, {"status": "completed", "content": "old", "metadata": {"route": "chat"}},
                {"content": "最近的一轮"}, {"status": "completed", "content": "recent", "metadata": {"route": "chat"}}]
    msgs = context(cfg, previous, {"content": "接着说"}, {"name": "context.txt", "preview": "测试" * 3300})
    assert "旧" not in str(msgs) and "接着说" in msgs[-1][1]
    assert sum(len(x[1].encode()) for x in msgs) + cfg.model_output_tokens < cfg.model_context_tokens


def test_model_change_preserves_earlier_messages_and_model_history(workbench, monkeypatch):
    c, rt, password = workbench
    login(c, password)
    first = turn(c, "保留第一轮原回答")
    ident = first[0]["conversation"]["id"]

    async def alternate(self, messages, *args, **kwargs):
        assert ("human", "保留第一轮原回答") in messages
        yield "第二轮", {"input_tokens": 10}

    monkeypatch.setattr(MockResearchModel, "chat", alternate)
    from research_pilot import chat_api

    monkeypatch.setattr(chat_api, "resolve", lambda *args: (rt.settings, rt.model, {"model": "test-second-model"}))
    result = turn(c, "继续解释", ident, model_ref="test-second-model")
    assert result[-1]["message"]["metadata"]["model"] == "test-second-model"
    reloaded = c.get(URL + "/" + ident).json()
    assert reloaded["model_id"] == "test-second-model"
    assert reloaded["messages"][1] == first[-1]["message"]


def test_ollama_stream_sends_supported_output_limit():
    from langchain_core.messages import AIMessageChunk
    from research_pilot.model import LangChainOpenAIResearchModel

    class Client:
        def bind(self, **opts):
            assert opts["extra_body"] == {"max_tokens": 128}
            assert "max_completion_tokens" not in opts
            return self

        async def astream(self, messages):
            yield AIMessageChunk(content="OK")

    model = object.__new__(LangChainOpenAIResearchModel)
    model.client = Client()

    async def consume():
        return [part async for part in model.chat([("human", "Hi")], 128, 2, provider="ollama")]

    assert asyncio.run(consume()) == [("OK", {})]
