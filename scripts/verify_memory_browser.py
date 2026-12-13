"""Run the isolated memory workbench UI acceptance with Mock and real SQLite."""
import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from scripts.run_skills_demo import env_values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume-fixture", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    token = env_values(Path(".env.skills-demo"))["RESEARCH_OPERATOR_TOKEN"]
    headers = {"Authorization": "Bearer " + token}
    url = "http://127.0.0.1:5176"
    product = "企业级多智能体知识管理与智能分析平台"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1450, "height": 1080})
        health = page.request.get(url + "/health").json()
        assert health["model_backend"] == "mock" and health["memory_enabled"] and health["feishu_mode"] == "off"
        existing = page.request.get(url + "/api/memories", headers=headers).json()["items"]
        assert not existing or args.resume_fixture
        page.goto(url)
        expect(page).to_have_title(product)
        expect(page.get_by_role("heading", name=product)).to_be_visible()
        page.get_by_role("button", name="技能与运行环境").click()
        page.get_by_label("操作员令牌").fill(token)

        def submit(question):
            page.get_by_role("button", name="新建研究").click()
            page.get_by_label("研究问题").fill(question)
            page.get_by_label("执行模式").select_option("single")
            page.get_by_label("Agent Skill").select_option("default")
            expect(page.get_by_label("召回历史记忆，并在完成后提取待审核候选")).to_be_checked()
            with page.expect_response(lambda r: r.url.endswith("/api/tasks") and r.request.method == "POST") as task:
                page.get_by_role("button", name="开始研究").click()
            assert task.value.status == 202, task.value.json()
            expect(page.get_by_role("button", name="导出报告")).to_be_visible(timeout=30000)
            return task.value.json()["task_id"]

        topic = "LangGraph Send map-reduce dynamic parallel branches and workers"
        if existing:
            assert len(existing) == 1 and existing[0]["status"] == "pending"
            first = existing[0]["source_task_id"]
            earlier = page.request.get(url + f"/api/tasks/{first}", headers=headers).json()
            assert earlier["question"] == topic and earlier["status"] == "completed"
        else:
            first = submit(topic)
        page.get_by_role("button", name="记忆中心").click()
        expect(page.get_by_role("heading", name="记忆中心")).to_be_visible()
        approve = page.get_by_role("button", name="批准", exact=True)
        expect(approve).to_be_visible()
        page.locator("section").filter(has=page.get_by_role("heading", name="记忆中心")).screenshot(path=args.output / "pending.png")
        approve.click()
        expect(page.get_by_text("当前筛选下没有记忆。", exact=True)).to_be_visible()
        second = submit("LangGraph Send dynamic branches and checkpoint for parallel workers")
        assert first != second
        page.get_by_role("tab", name="历史记忆").click()
        expect(page.get_by_role("heading", name="本次召回的历史记忆")).to_be_visible()
        expect(page.get_by_text("已召回", exact=False)).to_be_visible()
        page.get_by_role("tabpanel").screenshot(path=args.output / "recalled.png")
        data = page.request.get(url + f"/api/tasks/{second}/memory", headers=headers).json()
        assert len(data["items"]) == 1 and data["items"][0]["source_task_id"] == first
        assert not data["items"][0]["used"]  # Mock does not claim model-assisted attribution.
        result = {"product_title": product, "model": "mock", "first_task": first, "second_task": second,
                  "approved_from_ui": True, "recalled_from_new_task": True, "remote_feishu": False}
        (args.output / "ui.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8")
        browser.close()


if __name__ == "__main__":
    main()
