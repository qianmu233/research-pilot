"""Isolated Chrome integration check. Refuses to run for live Feishu."""
import argparse
import json
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", choices=["http://127.0.0.1:5171", "http://127.0.0.1:5174"],
                        default="http://127.0.0.1:5174")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chrome", type=Path, default=Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    args = parser.parse_args()
    token = os.environ["RESEARCH_OPERATOR_TOKEN"]
    auth = {"Authorization": "Bearer " + token}
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True, args=["--disable-gpu"])
        page = browser.new_page(viewport={"width": 1440, "height": 1150})
        health = page.request.get(args.url + "/health").json()
        assert health["feishu_mode"] == "mock" and health["model_backend"] == "mock"
        page.goto(args.url)
        page.get_by_role("button", name="技能与运行环境").click()
        page.get_by_label("操作员令牌").fill(token)
        expect(page.get_by_text("飞书 · 本地模拟 · 可用")).to_be_visible()
        page.get_by_role("button", name="新建研究").click()
        page.get_by_label("研究问题").fill("比较历史零售销售额和订单数量，完成后发布到飞书并登记多维表格。")
        page.get_by_label("执行模式").select_option("single")
        page.get_by_label("Agent Skill").select_option("default")
        page.get_by_label("retail-brief").check()
        with page.expect_response(lambda response: response.url.endswith("/api/tasks")
                                  and response.request.method == "POST") as submitted:
            page.get_by_role("button", name="开始研究").click()
        assert submitted.value.ok, submitted.value.json().get("detail")
        ident = submitted.value.json()["task_id"]
        expect(page.get_by_role("button", name="确认交付")).to_be_visible(timeout=30_000)
        path = args.url + f"/api/tasks/{ident}/delivery"
        proposal = page.request.get(path, headers=auth).json()["delivery"]
        assert proposal["plan"]["origin"] == "agent_mock" and proposal["plan"]["tools"] == ["publish_document", "register_base"]
        assert not proposal["document_created"]
        assert page.request.get(args.url + f"/api/tasks/{ident}").status == 404
        panel = page.locator("section").filter(has=page.get_by_role("heading", name="飞书交付 · 本地模拟"))
        panel.screenshot(path=args.output / "preview.png")
        page.get_by_role("button", name="确认交付").click()
        expect(page.get_by_text("交付完成", exact=True)).to_be_visible(timeout=15_000)
        assert page.get_by_role("link", name="打开已发布云文档").count() == 0
        panel.screenshot(path=args.output / "completed.png")
        delivered = page.request.get(path, headers=auth).json()["delivery"]
        assert delivered["document_created"] and delivered["base_registered"]
        assert (delivered["doc_attempts"], delivered["base_attempts"]) == (1, 1)
        replay = page.request.post(path + "/confirm", headers=auth, data={"digest": proposal["digest"]}).json()
        assert (replay["doc_attempts"], replay["base_attempts"]) == (1, 1)
        page.get_by_role("button", name="新建研究").click()
        page.get_by_label("研究问题").fill("核对公开示例中的零售销售额与订单定义。")
        page.get_by_label("执行模式").select_option("single")
        page.get_by_label("Agent Skill").select_option("default")
        page.get_by_label("retail-brief").check()
        page.get_by_role("button", name="开始研究").click()
        preview = page.get_by_role("button", name="预览发布到飞书")
        expect(preview).to_be_visible(timeout=30_000)
        preview.click()
        page.get_by_role("button", name="取消剩余交付").click()
        expect(page.get_by_text("交付已取消", exact=True)).to_be_visible()
        browser.close()
    (args.output / "browser.json").write_text(json.dumps({
        "launcher": "scripts/run_feishu_demo.bat", "chrome": str(args.chrome.name), "mode": "mock",
        "snapshot_private": True, "agent_plan": True, "approval_before_write": True,
        "manual_preview_and_rejection": True,
        "document_steps": delivered["doc_attempts"], "base_steps": delivered["base_attempts"],
        "external_feishu_requests": 0,
    }, indent=2) + "\n", "utf-8", newline="\n")


if __name__ == "__main__":
    main()
