"""Headless installed Chrome, using the isolated public Qwen run. Start Vite preview on 5193."""

import json
import os
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from research_pilot.api import create_app
from research_pilot.cache_manager import cached_search
from research_pilot.runtime import ResearchRuntime
from scripts.context_trial import DATA, configure

OUT = Path("docs/demo/context")
OUT.mkdir(parents=True, exist_ok=True)
runtime = ResearchRuntime(configure())
server = uvicorn.Server(
    uvicorn.Config(create_app(runtime), host="127.0.0.1", port=8053, log_level="error")
)
thread = threading.Thread(target=server.run, daemon=True)
try:
    ident = json.loads((DATA / "guided.json").read_text("utf8"))["task"]["id"]
    task = runtime.store.task(ident)
    # Diagnostic replay of a real query under its source task scope; never repeat the model task.
    query = next(q for child in runtime.store.subtasks(ident) for q in child["initial_queries"])
    for k in (5, 5, 3):
        cached_search(
            runtime.cache,
            runtime.search,
            task,
            query,
            k,
            {"document_ids": task["options"]["document_ids"]},
        )
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 940})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)[:100]))
        page.goto("http://127.0.0.1:5193")
        page.get_by_role("button", name="技能与运行环境").click()
        page.get_by_label("操作员令牌").fill(os.environ["RESEARCH_OPERATOR_TOKEN"])
        nav = page.get_by_role("navigation", name="产品导航")
        for label, target, check in [
            ("经验中心", "experiences", "已批准"),
            ("上下文监控", "context", "worker_facts"),
            ("缓存看板", "cache", "RAG 检索"),
        ]:
            nav.get_by_role("button", name=label, exact=True).click()
            if target == "context":
                page.get_by_label("选择任务").select_option(ident)
            expect(page.locator(".op-page")).to_contain_text(check)
            if target == "cache":
                page.get_by_label("选择任务").select_option(ident)
                expect(page.locator(".op-page")).to_contain_text("33.3%")
            for width in (1280, 390, 1440):
                page.set_viewport_size({"width": width, "height": 940})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                    label,
                    width,
                )
            page.screenshot(path=OUT / (target + ".png"), full_page=True)
        assert not errors, errors
        print("Chrome", browser.version, "verified", ident)
        browser.close()
finally:
    server.should_exit = True
    if thread.is_alive():
        thread.join(5)
    runtime.close()
