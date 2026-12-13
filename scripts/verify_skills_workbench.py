"""Integration test against two already running loopback launchers and an isolated Chrome."""
import argparse
import base64
import csv
import itertools
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import httpx
from websockets.sync.client import connect

from scripts.verify_sandbox import fixtures, write_sample
from scripts.evaluate_retail_business import op_key, read


def poll(operation, seconds=25):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        value = operation()
        if value:
            return value
        time.sleep(.25)
    raise RuntimeError("Timed out waiting for workbench assertion")


def exercise(page, client, legacy, token, work, output, retail=None):
    seq = itertools.count(1)
    base = str(client.base_url).rstrip("/")
    auth = {"Authorization": "Bearer " + token}

    def cdp(method, **params):
        identifier = next(seq)
        page.send(json.dumps({"id": identifier, "method": method, "params": params}))
        while True:
            event = json.loads(page.recv(timeout=20))
            if event.get("id") == identifier:
                if "error" in event:
                    raise RuntimeError(event["error"])
                return event.get("result", {})

    def js(source):
        result = cdp("Runtime.evaluate", expression=source, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise RuntimeError("Workbench JavaScript raised an exception")
        return result["result"].get("value")

    def screenshot(name):
        output.with_name(name).write_bytes(base64.b64decode(cdp("Page.captureScreenshot", format="png")["data"]))

    def selected_task(previous=""):
        return js("el('history').value") if js("el('history').value") != previous else ""

    cdp("Page.enable")
    cdp("DOM.enable")
    cdp("Emulation.setDeviceMetricsOverride", width=1450, height=1080, deviceScaleFactor=1, mobile=False)
    old_health = legacy.get("/health").raise_for_status().json()
    assert old_health["model_backend"] == "mock" and not old_health["skills_enabled"]
    cdp("Page.navigate", url=str(legacy.base_url).rstrip("/") + "/public-research")
    poll(lambda: js("document.getElementById('environment')?.textContent?.includes('Mock')"))
    assert js("el('skill-fields').hidden")
    assert legacy.get("/api/tasks").status_code == 200
    cdp("Page.navigate", url=base + "/public-research")
    poll(lambda: js("document.querySelectorAll('#skill option').length >= 6"))
    assert client.get("/api/erp/tools").status_code == 403

    js("el('operator-tools').open=true;el('operator-token').value=" + json.dumps(token) +
       ";el('erp-refresh').click()")
    poll(lambda: js("el('erp-catalog').children.length === 4"))
    if retail:
        assert client.get("/health").raise_for_status().json()["model_backend"] == "deepseek"
        return exercise_retail(cdp, js, screenshot, selected_task, client, auth, work, output, retail)
    js("el('skill').value='business-analysis';el('skill').dispatchEvent(new Event('change'));"
       "el('question').value='请查询 2011-10-01 到 2011-10-04 的销售额和发票数量';el('scope').value='';"
       "el('create').requestSubmit()")
    business_id = poll(selected_task)
    poll(lambda: js("!el('business-output').hidden && el('report').textContent.includes('75602.51')"))
    sales = client.get(f"/api/tasks/{business_id}", headers=auth).raise_for_status().json()
    assert sales["research"]["skill"]["name"] == "business-analysis"
    assert sales["research"]["business_evidence"][0]["data"]["invoices"] == 127
    assert client.get(f"/api/tasks/{business_id}").status_code == 404
    assert client.get(f"/api/tasks/{business_id}/trace", headers=auth).headers["Cache-Control"] == "no-store"
    screenshot("workbench-erp.png")

    js("el('skill').value='data-analysis';el('skill').dispatchEvent(new Event('change'));"
       "el('question').value='请对上传表格做缺失值、月度趋势和分类统计';"
       "el('table-value').value='amount';el('table-group').value='category';el('table-date').value='date'")
    command = cdp("DOM.getDocument")["root"]["nodeId"]
    control = cdp("DOM.querySelector", nodeId=command, selector="#table-file")["nodeId"]
    cdp("DOM.setFileInputFiles", nodeId=control, files=[str(write_sample(fixtures()[0], work).resolve())])
    js("el('create').requestSubmit()")
    table_id = poll(lambda: selected_task(business_id))
    poll(lambda: js("!el('sandbox-output').hidden && el('execution-chart').naturalWidth > 0"), 40)
    table = client.get(f"/api/tasks/{table_id}", headers=auth).raise_for_status().json()
    stats = client.get(f"/api/tasks/{table_id}/artifacts/result.json", headers=auth).raise_for_status().json()
    assert stats["rows"] == 5 and stats["statistics"]["amount"]["mean"] == 25
    assert table["research"]["sandbox"]["container_removed"]
    assert client.get(f"/api/tasks/{table_id}/artifacts/chart.png").status_code == 404
    screenshot("workbench-sandbox.png")
    return {"legacy_bat_http": True, "enhanced_bat_http": True, "skills_visible": 4, "catalog_tools": 4,
            "public_corpus": client.get("/api/corpus").raise_for_status().json(), "erp_selection": "mock",
            "erp_actual_transport": sales["external_calls"], "erp_result_id": sales["research"]["business_evidence"][0]["request_id"],
            "sandbox_actual_execution": table["external_calls"], "chart_browser_rendered": True, "unauthorized_access_rejected": True}


def exercise_retail(cdp, js, screenshot, selected_task, client, auth, work, output, retail):
    row = next(case for case in read(retail)["mcp"] if case["id"] == "C06")
    js("el('skill').value='business-analysis';el('skill').dispatchEvent(new Event('change'));"
       "el('cloud-consent').checked=true;el('scope').value='';el('question').value=" + json.dumps(row["question"])
       + ";el('create').requestSubmit()")
    business_id = poll(selected_task)
    poll(lambda: js("!el('business-output').hidden && el('report').textContent.includes('区间对照')"), 60)
    result = client.get(f"/api/tasks/{business_id}", headers=auth).raise_for_status().json()
    observed = sorted(result["research"]["business_evidence"], key=lambda item: item["arguments"]["from"])
    assert len(observed) == 2 and result["model_calls"] > 0
    assert [op_key(e["tool"], e["arguments"]) for e in observed] == [
        op_key(e["name"], e["args"]) for e in row["expected"]]
    assert [e["data"]["netSales"] for e in observed] == [a["answer"]["netSales"] for a in row["expected"]]
    assert client.get(f"/api/tasks/{business_id}").status_code == 404
    screenshot("retail-live-erp.png")

    sample = work / "erp-sales-periods.csv"
    with sample.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["period", "net_gbp", "invoice_count", "request_id"])
        writer.writerows((item["arguments"]["from"], item["data"]["netSales"], item["data"]["invoices"],
                          item["request_id"]) for item in observed)
    js("el('skill').value='data-analysis';el('skill').dispatchEvent(new Event('change'));"
       "el('question').value='分析 ERP 两段历史销售的真实导出，按月绘制净销售额趋势';"
       "el('table-value').value='net_gbp';el('table-date').value='period';el('cloud-consent').checked=false")
    root = cdp("DOM.getDocument")["root"]["nodeId"]
    control = cdp("DOM.querySelector", nodeId=root, selector="#table-file")["nodeId"]
    cdp("DOM.setFileInputFiles", nodeId=control, files=[str(sample.resolve())])
    js("el('create').requestSubmit()")
    table_id = poll(lambda: selected_task(business_id))
    poll(lambda: js("!el('sandbox-output').hidden && el('execution-chart').naturalWidth > 0"), 60)
    table = client.get(f"/api/tasks/{table_id}", headers=auth).raise_for_status().json()
    stats = client.get(f"/api/tasks/{table_id}/artifacts/result.json", headers=auth).raise_for_status().json()
    chart = client.get(f"/api/tasks/{table_id}/artifacts/chart.png", headers=auth).raise_for_status()
    assert client.get(f"/api/tasks/{table_id}/artifacts/chart.png").status_code == 404
    assert [point["sum"] for point in stats["trend"]["rows"]] == [entry["data"]["netSales"] for entry in observed]
    assert table["research"]["sandbox"]["container_removed"]
    screenshot("retail-live-sandbox.png")
    output.with_name("retail-live-chart.png").write_bytes(chart.content)
    output.with_name("retail-live-report.md").write_text(
        result["report"] + "\n\n## 来源关联\n\n将上述两项 ERP 响应导出为 CSV 后上传至 Sandbox。"
        "Docker 图表使用该 CSV 的两条原始统计，数值与独立 SQL 一致。\n\n"
        "![ERP 区间净销售图](retail-live-chart.png)\n\n" + table["report"].rstrip() + "\n", "utf-8", newline="\n")
    return {"case": row["id"], "model": "deepseek-flash", "legacy_bat_http": True, "enhanced_bat_http": True,
            "erp_skill": result["research"]["skill"]["name"], "sandbox_skill": table["research"]["skill"]["name"],
            "erp_task": business_id, "sandbox_task": table_id, "erp_requests": result["external_calls"],
            "erp_source_ids": [item["request_id"] for item in observed], "sandbox_requests": table["external_calls"],
            "sandbox_source": table["research"]["sandbox"], "erp_usage": result["usage"], "model_events": result["model_events"],
            "observed_net_gbp": [entry["data"]["netSales"] for entry in observed], "matches_sql": True,
            "chart_browser_rendered": True, "unauthorized_access_rejected": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, default=Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    parser.add_argument("--port", type=int, default=8027)
    parser.add_argument("--legacy-port", type=int, default=8029)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--retail", type=Path, help="Run real retail evidence-to-Docker Chrome acceptance")
    args = parser.parse_args()
    token = os.environ["RESEARCH_OPERATOR_TOKEN"]
    with tempfile.TemporaryDirectory(dir=args.output.parent.resolve(), ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        profile = work / "chrome"
        process = subprocess.Popen([str(args.chrome), "--headless=new", "--disable-gpu", "--no-first-run",
                                    "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = profile / "DevToolsActivePort"
            poll(port_file.is_file)
            devtools = port_file.read_text().splitlines()[0]
            with (httpx.Client(base_url=f"http://127.0.0.1:{devtools}", trust_env=False) as debug,
                  httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False) as client,
                  httpx.Client(base_url=f"http://127.0.0.1:{args.legacy_port}", trust_env=False) as legacy):
                browser = debug.get("/json/version").raise_for_status().json()["Browser"]
                endpoint = next(item["webSocketDebuggerUrl"] for item in debug.get("/json/list").raise_for_status().json()
                                if item["type"] == "page")
                with connect(endpoint, open_timeout=10, max_size=16_000_000) as page:
                    checked = exercise(page, client, legacy, token, work, args.output, args.retail)
        finally:
            process.terminate()
            process.wait(timeout=12)
    args.output.write_text(json.dumps({"browser": browser, **checked}, ensure_ascii=False, indent=2) + "\n",
                           "utf-8", newline="\n")
    print(browser, "legacy and enhanced workbenches verified")


if __name__ == "__main__":
    main()
