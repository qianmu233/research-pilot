"""Run the real Chrome workflow up to an operator's Feishu publication approval."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import time
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

TITLE = "Online Retail II 真实历史零售经营分析与知识调研"


def save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")


def expected(csv_path):
    with csv_path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    keys = [name for name in rows[0] if name != "source_row"]
    unique = {}
    for row in rows:
        unique.setdefault(tuple(row[key].strip() for key in keys), row)
    totals = [defaultdict(Decimal) for _ in range(3)]
    for row in unique.values():
        for target, value in zip(totals, (row["invoice_date"][:7], row["country"], row["stock_code"]), strict=True):
            if value and row["line_amount_gbp"]:
                target[value] += Decimal(row["line_amount_gbp"])
    start = min(row["invoice_date"][:10] for row in rows if row["invoice_date"])
    end = max(row["invoice_date"][:10] for row in rows if row["invoice_date"])
    end = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    ranked = [sorted(totals[0].items()), *[sorted(group.items(), key=lambda pair: (-pair[1], pair[0]))[:10]
                                            for group in totals[1:]]]
    return len(rows), len(unique), start, end, ranked


def workflow(page, client, args, expected_result):
    expect.set_options(timeout=110_000)
    page.set_default_timeout(110_000)
    nav = page.get_by_role("navigation", name="产品导航")
    page.goto(args.url)
    expect(page.get_by_role("heading", name="工作台", exact=True)).to_be_visible()
    page.get_by_role("button", name="技能与运行环境").click()
    page.get_by_label("操作员令牌").fill(os.environ["RESEARCH_OPERATOR_TOKEN"])
    nav.get_by_role("button", name="工作台", exact=True).click()
    expect(page.get_by_role("heading", name="数据与记忆")).to_be_visible()
    page.screenshot(path=args.out / "workspace.png")
    nav.get_by_role("button", name="综合验收").click()
    raw, dedup, start, end, reference = expected_result
    if args.resume_case:
        case = args.resume_case
        endpoint = "/api/platform/cases/" + case
        saved = client.get(endpoint).raise_for_status().json()["stages"]
        research_id, file_id, erp_id = (saved[key]["task_id"] for key in ("research", "file", "erp"))
    else:
        page.get_by_label("案例名称").fill(TITLE)
        with page.expect_response(lambda response: response.url.endswith("/api/platform/cases")
                                  and response.request.method == "POST") as created:
            page.get_by_role("button", name="创建案例").click()
        case = created.value.json()["id"]
        endpoint = "/api/platform/cases/" + case

        def launch(stage):
            page.locator(".case-stage").filter(has_text=stage).get_by_role("button", name="发起阶段").click()

        def task(submit):
            with page.expect_response(lambda response: response.url.endswith("/api/tasks")
                                      and response.request.method == "POST") as action:
                submit.click()
            return action.value.json()["task_id"]

        launch("背景调研与来源")
        checkbox = page.locator('input[name="feishu-source"][value="uci-retail"]')
        expect(checkbox).to_be_visible()
        checkbox.check()
        page.get_by_label("执行模式").select_option("controlled")
        page.get_by_label("研究问题").fill("调研 UCI Online Retail II 历史交易数据的来源、数据清洗口径和负数交易含义。"
                                        "核对去重前后行数及数据日期，再说明样本趋势为何不能当作实时经营预测。")
        page.get_by_label("范围与约束").fill("只采用原始数据说明和本次检索证据。区分公开历史交易与企业内部实时数据。")
        research_id = task(page.get_by_role("button", name="开始研究"))
        # Task opens only after its phase is persisted on the case.
        expect(page.get_by_text("任务详情", exact=True)).to_be_visible()
        nav.get_by_role("button", name="综合验收").click()
        launch("文件分析与 SQL")
        page.get_by_label("上传 CSV 或 XLSX").set_input_files(args.csv)
        expect(page.get_by_role("heading", name="数据质量", exact=False)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        with page.expect_response(lambda response: response.url.endswith("/api/analytics/cleaning")
                                  and response.request.method == "POST") as preview:
            page.get_by_role("button", name="预览清洗").click()
        assert preview.value.ok
        page.get_by_role("heading", name="清洗计划").scroll_into_view_if_needed()
        page.screenshot(path=args.out / "data-quality.png")
        with page.expect_response(lambda response: "/api/analytics/cleaning/" in response.url
                                  and response.request.method == "POST") as approval:
            page.get_by_role("button", name="确认清洗并生成新文件").click()
        clean = approval.value.json()
        save(args.out / "cleaning-proof.json", {"status": clean["status"], "audit": clean["audit"],
             "before_rows": clean["before"]["rows"], "after_rows": clean["after"]["rows"],
             "rules": clean["rules"], "file_id": clean["file_id"], "new_file_id": clean["output"]["file_id"]})
        assert clean["status"] == "completed" and clean["before"]["rows"] == raw and clean["after"]["rows"] == dedup
        assert clean["audit"]["duplicate_rows_removed"] == raw - dedup
        assert clean["before"]["columns"]["quantity"]["distribution"]["min"] < 0
        assert clean["after"]["columns"]["quantity"]["distribution"]["min"] < 0
        expect(page.get_by_role("button", name="下载脱敏清洗结果")).to_be_visible()
        page.get_by_label("经营分析问题").fill(f"请分析 {start} 至 {end} 的月度销售额、国家排名和前10商品排行")
        file_id = task(page.get_by_role("button", name="生成分析计划"))
        sql_approval = page.get_by_role("button", name="确认执行已预览查询")
        expect(sql_approval).to_be_enabled()
        page.get_by_role("heading", name="SQL 与执行计划").scroll_into_view_if_needed()
        page.screenshot(path=args.out / "sql-review.png")
        sql_approval.click()
        expect(page.get_by_role("img", name="查询图表 3")).to_be_visible()
        page.get_by_role("heading", name="SQL 与执行计划").scroll_into_view_if_needed()
        page.screenshot(path=args.out / "analysis-chart.png")
        page.get_by_role("button", name="表格", exact=True).click()
        expect(page.get_by_role("table").first).to_be_visible()

        nav.get_by_role("button", name="综合验收").click()
        launch("ERP 经营核对")
        page.get_by_label("经营分析问题").fill("请查询 2011-11-01 至 2011-12-01 的销售额、商品排行和订单")
        erp_id = task(page.get_by_role("button", name="生成分析计划"))
        expect(sql_approval).to_be_enabled()
        sql_approval.click()
        expect(page.get_by_role("heading", name="经营数据分析报告")).to_be_visible()
        page.screenshot(path=args.out / "erp-result.png")

    data = {}
    for name, ident in (("research", research_id), ("file", file_id), ("erp", erp_id)):
        deadline = time.monotonic() + 605
        while True:
            data[name] = client.get("/api/tasks/" + ident).raise_for_status().json()
            if data[name]["status"] not in {"pending", "running"} or time.monotonic() >= deadline:
                break
            time.sleep(2)
        save(args.out / (name + "-task.json"), data[name])
        if data[name]["status"] != "completed":
            raise RuntimeError(f"{name} phase ended with {data[name]['status']}: {data[name]['error_code']}")
    for idx, items in enumerate(reference, 1):
        result = data["file"]["research"]["analytics"]["results"][str(idx)]["result"]
        actual = [(row["bucket"], Decimal(str(row["metric"]))) for row in result["rows"]]
        assert actual == items and result["optimization"]["result_matches"]
        chart = client.get(f"/api/tasks/{file_id}/analytics/artifacts/{idx}").raise_for_status().content
        assert chart.startswith(b"\x89PNG\r\n\x1a\n")
        (args.out / f"chart-{idx}.png").write_bytes(chart)
    sales = data["erp"]["research"]["analytics"]["results"]
    after_quality = data["file"]["research"]["analytics"]["dataset"]
    source_quality = client.get("/api/analytics/uploads/" + after_quality["parent"]).raise_for_status().json()
    assert source_quality["sha256"] == hashlib.sha256(args.csv.read_bytes()).hexdigest()
    assert source_quality["quality"]["rows"] == raw and after_quality["quality"]["rows"] == dedup
    assert after_quality["quality"]["columns"]["quantity"]["distribution"]["min"] < 0
    assert len(sales) == 3 and all(record["status"] == "completed" for record in sales.values())
    if args.erp_proof:
        proof = json.loads(args.erp_proof.read_text("utf-8-sig"))["independent_sql"]
        result = {row["tool"]: row["data"] for row in sales.values()}
        aggregate = result["query_sales"]
        assert Decimal(str(aggregate["netSales"])) == Decimal(proof["sales"]["amount"])
        assert aggregate["invoices"] == proof["sales"]["invoices"]
        assert aggregate["netUnits"] == int(proof["sales"]["units"])
        actual_rank = [(row["sku"], Decimal(str(row["netGbp"]))) for row in result["query_sales_rank"]["rows"]]
        assert actual_rank == [(row["sku"], Decimal(row["amount"])) for row in proof["rankings"]]
        assert len(result["query_orders"]["orders"]) == proof["orders"]
    else:
        raise RuntimeError("An independent ERP SQL comparison is required for the integrated acceptance")
    assert data["research"]["model_calls"] > 0
    assert data["research"]["research"]["model"]["provider"] == "ollama"
    assert data["research"]["progress"]["subtask_count"] > 1
    assert any("feishu.cn/docx/" in source["locator"] for source in data["research"]["sources"])

    uploads = client.post("/api/analytics/uploads", json={"name": args.xlsx.name,
        "content_base64": base64.b64encode(args.xlsx.read_bytes()).decode()}).raise_for_status().json()
    assert uploads["quality"]["rows"] == raw and uploads["quality"]["duplicates"] == raw - dedup
    nav.get_by_role("button", name="综合验收").click()
    page.get_by_label("打开已有案例").select_option(case)
    expect(page.get_by_role("button", name="生成综合报告")).to_be_enabled()
    page.screenshot(path=args.out / "case-stages.png")
    with page.expect_response(lambda response: response.url.endswith(endpoint + "/report")
                              and response.request.method == "POST") as finalized:
        page.get_by_role("button", name="生成综合报告").click()
    report_id = finalized.value.json()["report_task_id"]
    report_route = "/api/tasks/" + report_id
    report = client.get(report_route).raise_for_status().json()
    assert report["research"]["citation_valid"] and report["status"] == "completed"
    expect(page.get_by_role("button", name="预览发布到飞书")).to_be_visible()
    page.get_by_label("发布标题").fill(TITLE)
    page.get_by_role("button", name="预览发布到飞书").click()
    expect(page.get_by_role("button", name="确认交付", exact=True)).to_be_visible()
    page.get_by_role("heading", name="飞书交付").scroll_into_view_if_needed()
    page.screenshot(path=args.out / "feishu-approval.png")
    receipt = client.get(report_route + "/delivery").raise_for_status().json()["delivery"]
    assert receipt["status"] == "pending_approval" and receipt["execution_identity"] == "user"
    assert not receipt["document_created"] and not receipt["base_registered"]
    receipt.pop("digest", None)
    save(args.out / "delivery-preview.json", receipt)
    (args.out / "report.md").write_text(report["report"] + "\n", "utf-8", newline="\n")
    result = {"case_id": case, "research_task": research_id, "file_task": file_id, "erp_task": erp_id,
              "report_task": report_id, "source_rows": raw, "cleaned_rows": dedup, "xlsx_rows": raw,
              "file_matches": [len(items) for items in reference], "negative_rows_retained": True,
              "source_sha256": hashlib.sha256(args.csv.read_bytes()).hexdigest(), "feishu": receipt["status"],
              "quality": report["research"]["quality"], "citation_valid": True}
    save(args.out / "browser-acceptance.json", result)
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--xlsx", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--erp-proof", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:5180")
    parser.add_argument("--resume-case", help="Verify and assemble saved completed stages without running them again")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=args.url, timeout=100,
        headers={"Authorization": "Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"]}) as client:
        health = client.get("/health").raise_for_status().json()
        assert health["model_backend"] == "ollama" and health["feishu_mode"] == "live"
        assert all(health.get(key) for key in ("platform_enabled", "analytics_enabled", "sandbox_enabled",
                                               "erp_enabled", "memory_enabled", "corpus_enabled"))
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            try:
                workflow(page, client, args, expected(args.csv))
            finally:
                if not page.is_closed():
                    page.screenshot(path=args.out / "last-browser-state.png")
                browser.close()


if __name__ == "__main__":
    main()
