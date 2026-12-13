"""Verify file analytics with an existing UCI Retail II sample and a running local workbench."""
import argparse
import base64
import csv
import hashlib
import json
import os
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import httpx
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

FIELDS = ("source_row", "invoice_no", "invoice_date", "stock_code", "country", "quantity", "line_amount_gbp")
QUESTION = "请分析 2009-12-01 至 2011-12-10 的月度销售额和前10商品排行"


def fixture(sample, out):
    archive = sample.read_bytes()
    original = json.loads(archive.decode("utf-8-sig"))["sample"]
    rows = [{key: item[key] for key in FIELDS} for item in original]
    assert len(rows) == 1000 and len({row["source_row"] for row in rows}) == len(rows)
    csv_path = out / "uci-retail-sample-quality-fixture.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, FIELDS)
        writer.writeheader()
        writer.writerows(rows)
        writer.writerow(rows[0])
        writer.writerow({**rows[0], "source_row": "quality-fixture", "invoice_no": "",
                         "invoice_date": "invalid-date", "line_amount_gbp": "invalid-amount", "quantity": ""})
    xlsx_path = out / "uci-retail-sample.xlsx"
    workbook = Workbook()
    workbook.active.append(FIELDS)
    for row in rows:
        workbook.active.append([row[key] for key in FIELDS])
    workbook.save(xlsx_path)
    month, product = defaultdict(Decimal), defaultdict(Decimal)
    for row in rows:
        amount = Decimal(row["line_amount_gbp"])
        month[row["invoice_date"][:7]] += amount
        product[row["stock_code"]] += amount
    expected = (sorted(month.items()), sorted(product.items(), key=lambda pair: (-pair[1], pair[0]))[:10])
    return csv_path, xlsx_path, expected, hashlib.sha256(archive).hexdigest()


def browser_flow(url, token, file, out, mock_delivery):
    expect.set_options(timeout=90_000)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1080})
        page.set_default_timeout(90_000)
        page.goto(url)
        page.get_by_role("button", name="技能与运行环境", exact=True).click()
        page.get_by_label("操作员令牌").fill(token)
        page.get_by_role("button", name="智能数据分析", exact=True).click()
        page.get_by_label("上传 CSV 或 XLSX").set_input_files(file)
        expect(page.get_by_role("heading", name="数据质量", exact=False)).to_be_visible()
        page.get_by_role("button", name="预览清洗").click()
        expect(page.get_by_role("button", name="确认清洗并生成新文件")).to_be_enabled()
        page.screenshot(path=out / "workbench-quality.png")
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and "/api/analytics/cleaning/" in response.url) as cleaning:
            page.get_by_role("button", name="确认清洗并生成新文件").click()
        clean = cleaning.value.json()
        assert clean["status"] == "completed" and clean["audit"]["deleted_rows"] == 1
        expect(page.get_by_role("button", name="下载脱敏清洗结果")).to_be_visible()
        page.get_by_label("经营分析问题").fill(QUESTION)
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/api/tasks")) as created:
            page.get_by_role("button", name="生成分析计划").click()
        task_id = created.value.json()["task_id"]
        confirm = page.get_by_role("button", name="确认执行已预览查询")
        expect(confirm).to_be_enabled()
        page.screenshot(path=out / "workbench-sql-approval.png")
        confirm.click()
        expect(page.get_by_role("img", name="查询图表 2")).to_be_visible()
        page.get_by_role("heading", name="SQL 与执行计划").scroll_into_view_if_needed()
        page.screenshot(path=out / "workbench-results.png")
        if mock_delivery:
            expect(page.get_by_role("heading", name="飞书交付 · 本地模拟")).to_be_visible()
        browser.close()
    return task_id, clean


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:5178")
    parser.add_argument("--mock-delivery", action="store_true", help="Allow the existing simulated delivery only")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    token = os.environ["RESEARCH_OPERATOR_TOKEN"]
    file, xlsx, expected, source_sha = fixture(args.sample, args.out)
    with httpx.Client(base_url=args.url, headers={"Authorization": f"Bearer {token}"}, timeout=90) as client:
        def get(path):
            return client.get(path).raise_for_status().json()

        health = get("/health")
        assert health["analytics_enabled"] and health["sandbox_enabled"]
        mock = args.mock_delivery and health["feishu_mode"] == "mock"
        if args.mock_delivery and not mock:
            raise RuntimeError("The demo will only confirm explicitly simulated delivery")
        task_id, clean = browser_flow(args.url, token, file, args.out, mock)
        path = f"/api/tasks/{task_id}"
        task = get(path)
        assert task["status"] == "completed" and task["research"]["citation_valid"]
        assert task["model_calls"] == 0 and len(task["external_calls"]) == 2
        assert clean["before"]["rows"] == 1002 and clean["after"]["rows"] == 1001
        assert clean["before"]["columns"]["invoice_date"]["invalid_format"] == 1
        assert clean["after"]["columns"]["invoice_date"]["invalid_format"] == 0
        assert clean["before"]["columns"]["line_amount_gbp"]["invalid_format"] == 1
        assert clean["after"]["columns"]["line_amount_gbp"]["invalid_format"] == 0
        assert get(f"/api/analytics/uploads/{clean['file_id']}")["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
        analytics = task["research"]["analytics"]
        results = []
        for i, independent in enumerate(expected, 1):
            result = analytics["results"][str(i)]["result"]
            actual = [(row["bucket"], Decimal(str(row["metric"]))) for row in result["rows"]]
            assert actual == independent
            assert result["optimization"]["result_matches"] and result["rewrite"]["result_matches"]
            image = client.get(f"{path}/analytics/artifacts/{i}").raise_for_status().content
            assert image.startswith(b"\x89PNG\r\n\x1a\n")
            (args.out / f"chart-{i}.png").write_bytes(image)
            results.append({k: v for k, v in result.items() if k != "input_sha256"})
        upload = client.post("/api/analytics/uploads", json={"name": xlsx.name,
                             "content_base64": base64.b64encode(xlsx.read_bytes()).decode()}).raise_for_status().json()
        assert upload["quality"]["rows"] == 1000 and upload["quality"]["column_count"] == len(FIELDS)
        assert upload["quality"]["columns"]["invoice_date"]["kind"] == "date"
        delivery = None
        if mock:
            target = path + "/delivery"
            review = client.post(target, json={"title": "UCI Sample Analytics", "register_base": True})
            approval = review.raise_for_status().json()
            assert approval["status"] == "pending_approval"
            delivery = client.post(target + "/confirm", json={"digest": approval["digest"]}).raise_for_status().json()
            assert delivery["status"] == "completed"
        evidence = {"dataset": "UCI Online Retail II verified phase-1 1000-row deterministic sample",
                    "source_archive_sha256": source_sha, "file_input_sha256": analytics["dataset"]["sha256"],
                    "task_id": task_id, "before_rows": clean["before"]["rows"], "after_rows": clean["after"]["rows"],
                    "duplicates_removed": clean["audit"]["duplicate_rows_removed"],
                    "fixture": "One intentional exact duplicate and one additional malformed quality row in CSV only.",
                    "xlsx_rows": upload["quality"]["rows"], "model_calls": task["model_calls"],
                    "queries": [job["query"] for job in analytics["jobs"]], "results": results,
                    "trace": task["trace"], "external_calls": task["external_calls"],
                    "feishu": {"mode": "mock", "status": delivery["status"]} if delivery else None}
        (args.out / "summary.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), "utf-8")
        (args.out / "report.md").write_text(task["report"], "utf-8")
        print(json.dumps({"task_id": task_id, "verified_groups": [len(q) for q in expected],
                          "xlsx_rows": upload["quality"]["rows"], "mock_delivery": bool(delivery)}))


if __name__ == "__main__":
    main()
