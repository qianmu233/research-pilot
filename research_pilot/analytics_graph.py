"""Analytics nodes within the existing Supervisor–Worker graph."""
from __future__ import annotations

import html
import json
import re
import time
from datetime import date

from langgraph.types import Send, interrupt

from .analytics_plan import AnalyticsError, IntentList, PRIVATE, choose, compile_query
from .analytics_service import digest
from .erp_mcp import McpFailure, mock_selection
from .evidence import validate_citations
from .local_llm import ContextBudgetExceeded, ModelContractError, ProviderFailure
from .store import ModelCallBudgetExceeded, now_iso

EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")


def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items() if not PRIVATE.search(key)}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return EMAIL.sub("[REDACTED]", value) if isinstance(value, str) else value


def cell(value):
    return html.escape(EMAIL.sub("[REDACTED]", str(value))).replace("|", "&#124;").replace("[", "&#91;").replace(
        "]", "&#93;").replace("\n", " ").replace("\r", " ")


def analytics_nodes(service, store, io, generate):
    def remaining(state):
        limits = state["limits"]
        return min(25, limits["step_timeout_seconds"],
                   store.remaining_seconds(state["task_id"], limits["task_timeout_seconds"]))

    def plan(state):
        task_id, limits = state["task_id"], state["limits"]
        registry, dataset, gaps = {}, None, []
        protocol = None
        mode = "erp" if limits.get("analytics_erp") else "file"
        trace = [*state.get("trace", []), "analytics_supervisor"]
        try:
            if mode == "erp":
                protocol, registry = io.call(remaining(state), lambda _: service.erp.discover())
                dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", state["question"])
                if len(dates) != 2 or date.fromisoformat(dates[0]) >= date.fromisoformat(dates[1]):
                    raise AnalyticsError("ANALYTICS_ERP_EXPLICIT_DATE_RANGE_REQUIRED")
                if re.search(r"排行|rank", state["question"], re.I) and re.search(
                    r"国家|地区|country|region", state["question"], re.I
                ):
                    raise AnalyticsError("ANALYTICS_ERP_COUNTRY_RANK_UNAVAILABLE")
                if re.search(r"复购|取消率|精确取消|repeat customer|cancellation rate", state["question"], re.I):
                    raise AnalyticsError("ANALYTICS_ERP_METRIC_UNAVAILABLE")
                jobs = [item for item in mock_selection(state["question"], registry)
                        if item["name"] in {"query_sales", "query_sales_rank", "query_orders"}]
                if not jobs:
                    raise AnalyticsError("ANALYTICS_ERP_NO_SUPPORTED_TOOL")
                requested_limit = re.search(r"(?:前|top\s*)(\d+)", state["question"], re.I)
                for item in jobs:
                    if requested_limit and item["name"] == "query_sales_rank":
                        item["args"]["limit"] = int(requested_limit[1])
                    service.erp.validate(item["name"], item["args"], registry)
                if re.search(r"排行|rank", state["question"], re.I) and not any(
                    item["name"] == "query_sales_rank" for item in jobs
                ):
                    gaps.append("ANALYTICS_ERP_RANK_TOOL_UNAVAILABLE")
                if re.search(r"趋势|月度|trend|monthly", state["question"], re.I):
                    gaps.append("ANALYTICS_ERP_MONTHLY_BREAKDOWN_UNAVAILABLE")
            else:
                dataset = service.dataset(limits["analytics_file"])
                schema = dataset["quality"]["columns"]
                if limits.get("analytics_model_plan"):
                    response = generate(state, "analytics_plan", IntentList,
                        "Generate typed analytical intents for the supplied schema only. "
                        "Use bare literal field names from the schema enum. Use null for any unused fields. "
                        "For SUM use measure=sum and the numerical field as value. Group only by the requested field. "
                        "Keep both boundaries for explicit date windows, with end exclusive. "
                        "Use invoice IDs only for order counts, and customer IDs only for aggregate repeat rates.",
                        {"question": state["question"], "fields": {
                            name: {"kind": info["kind"], "sensitive": info["sensitive"]} for name, info in schema.items()}})
                    intents = response.queries
                else:
                    intents = choose(state["question"], schema)
                jobs = []
                seen = set()
                for intent in intents:
                    query = compile_query(intent, schema)
                    fingerprint = digest(query)
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    number = str(len(jobs) + 1)
                    ident = digest([task_id, number, query])[:32]
                    preview = service.run(ident, dataset["file_id"], {"action": "explain", "query": query},
                                          timeout=remaining(state))
                    jobs.append({"query": query, "artifact": ident, "plan": preview})
            frozen = {"source": mode, "dataset": dataset, "jobs": jobs, "gaps": gaps, "protocol": protocol}
            review = {**frozen, "digest": digest([task_id, frozen]), "prepared_epoch": time.time()}
            return {"analytics_registry": registry, "research": {**state["research"], "analytics": review},
                    "trace": [*trace, f"analytics_planned:{len(jobs)}"]}
        except (ValueError, TimeoutError, OSError, ContextBudgetExceeded, ModelCallBudgetExceeded,
                ModelContractError, ProviderFailure) as exc:
            code = (str(exc) if isinstance(exc, (AnalyticsError, McpFailure)) else
                    "ANALYTICS_PLAN_TIMEOUT" if isinstance(exc, TimeoutError) else "ANALYTICS_PLAN_FAILED")
            return {"report_status": "failed", "research": {**state["research"], "analytics": {"error": code}},
                    "tool_errors": [code], "trace": [*trace, "analytics_plan_failed"]}

    def permission(state):
        review = state["research"].get("analytics", {})
        if not service.approved(state["task_id"], review["digest"]):
            interrupt({"code": "ANALYTICS_APPROVAL_REQUIRED", "digest": review["digest"]})
        if not service.approved(state["task_id"], review["digest"]):
            raise AnalyticsError("ANALYTICS_APPROVAL_REQUIRED")
        return {"trace": [*state["trace"], "analytics_approved"]}

    def sends(state):
        review = state["research"]["analytics"]
        return [Send("analytics_worker", {"task_id": state["task_id"], "limits": state["limits"],
            "registry": state.get("analytics_registry", {}), "ordinal": str(i), "job": job,
            "source": review["source"], "file_id": (review["dataset"] or {}).get("file_id")})
                for i, job in enumerate(review["jobs"], 1)]

    def worker(state):
        task_id, job = state["task_id"], state["job"]
        if state["source"] == "erp":
            outcome = service.erp.worker(store, task_id, job, state["registry"],
                                         lambda call: io.call(remaining(state), lambda _: call()), sanitize=redact)
        else:
            outcome = {"status": "failed", "code": "ANALYTICS_SANDBOX_FAILED"}
            for _ in range(2):
                attempt, prior = store.begin_external(task_id, "analytics", job["artifact"], "sandbox_sql", 6)
                if attempt is None:
                    outcome = prior
                    break
                try:
                    from .cache_manager import cached_sql
                    result = cached_sql(service, task_id, job["artifact"], state["file_id"], job["query"], remaining(state))
                    outcome = {"status": "completed", "result": result, "artifact": job["artifact"],
                               "queried_at": now_iso()}
                except TimeoutError:
                    outcome = {"status": "failed", "code": "ANALYTICS_QUERY_TIMEOUT"}
                except (ValueError, OSError):
                    outcome = {"status": "failed", "code": "ANALYTICS_SANDBOX_FAILED"}
                store.finish_external(attempt, outcome)
                if outcome["status"] == "completed":
                    break
        return {"analytics_results": {state["ordinal"]: outcome}}

    def report(state):
        review = state["research"]["analytics"]
        data = review["dataset"]
        results = state["analytics_results"]
        lines = ["# 经营数据分析报告", "", "## 分析背景", cell(state["question"]), "", "## 数据来源与质量"]
        if data:
            quality = data["quality"]
            lines += [f"{cell(data['name'])} · SHA-256 `{data['sha256']}`",
                      f"记录 {quality['rows']} 行、{quality['column_count']} 列，完全重复记录 {quality['duplicates']} 行。",
                      "数值空缺或无法解析的值不参加相应的聚合。异常标记使用 IQR，不自动删除异常值。"]
        else:
            lines += ["ERP 只读 MCP · UCI Online Retail II 公开历史交易。查询日期含起始日，截止日不含。"]
        sources, errors = [], list(review["gaps"])
        for key, job in enumerate(review["jobs"], 1):
            item = results.get(str(key), {})
            if item.get("status") != "completed":
                errors.append(item.get("code", "ANALYTICS_RESULT_MISSING"))
                continue
            sid = f"S{len(sources) + 1}"
            lines += ["", f"## 指标 {key} [{sid}]"]
            if data:
                result = item["result"]
                title, args = "Sandbox SQLite", job["query"]["params"]
                lines += [cell(job["query"]["definition"]), "", "```sql", job["query"]["sql"], "```",
                          "绑定参数 " + cell(args), "", "| 分组 | 指标 |", "|---|---:|"]
                lines.extend(f"| {cell(row['bucket'])} | {cell(row['metric'])} |" for row in result["rows"][:40])
                if not result["rows"]:
                    lines += ["当前口径没有可展示的记录。"]
                valid = [row for row in result["rows"] if row["metric"] is not None]
                if len(valid) > 1:
                    highest = max(valid, key=lambda row: row["metric"])
                    lowest = min(valid, key=lambda row: row["metric"])
                    lines += ["", f"返回范围内最高的是 {cell(highest['bucket'])}（{cell(highest['metric'])}），"
                              f"最低的是 {cell(lowest['bucket'])}（{cell(lowest['metric'])}）。[{sid}]"]
                    if job["query"]["chart"] == "line":
                        levels = "▁▂▃▄▅▆▇█"
                        start, stop = lowest["metric"], highest["metric"]
                        chart = "".join(levels[int(7 * (row["metric"] - start) / (stop - start))] if stop != start
                                        else levels[3] for row in valid[:40])
                        lines += [f"月度走势 `{chart}`（按时间排序的有效月份）"]
                if result.get("chart"):
                    lines += ["", f"图表 {key} 可在工作台的任务详情查看，使用相同查询结果生成。"]
                if result.get("growth"):
                    lines += ["", "连续月份环比 = (本月 − 上月) ÷ |上月|。缺少上月或基数为零时留空。",
                              "", "| 月份 | 环比 % |", "|---|---:|"]
                    lines.extend(f"| {cell(row['bucket'])} | {cell(row['metric'])} |" for row in result["growth"][:40])
                excerpt = json.dumps(result["rows"][:3], ensure_ascii=False)
            else:
                title, args = item["tool"], item["arguments"]
                delivered = item["data"]
                if isinstance(delivered, dict):
                    delivered = {k: v[:15] if isinstance(v, list) else v for k, v in delivered.items()}
                elif isinstance(delivered, list):
                    delivered = delivered[:15]
                excerpt = json.dumps(delivered, ensure_ascii=False)
                lines += [f"{title} · {cell(args)} · 审计 ID {cell(item['request_id'])}", "",
                          "工具返回摘要", "", cell(excerpt[:2100])]
            sources.append({"source_id": sid, "title": title, "locator": f"analytics:{state['task_id']}:{key}",
                            "excerpt": excerpt[:320], "source_type": "local", "retrieved_at": item["queried_at"],
                            "query": str(args), "source_ref": data["sha256"] if data else item["request_id"]})
        lines += ["", "## 数据限制与建议", "按同一口径复核异常月份和头部分类。历史数据仅用于观察历史交易，"
                  "取消单、币种、客户覆盖和时间窗口应列入核查。成本及利润需要独立数据来源。"]
        if errors:
            lines += ["", "未完成指标 " + ", ".join(errors)]
        markdown = "\n".join(lines)
        ok, reason = validate_citations(markdown, sources)
        ok = ok and bool(sources)
        return {"report": markdown, "report_status": "completed" if ok else "failed", "sources": sources,
                "tool_errors": errors, "evidence_status": "unverified" if ok else "no_evidence",
                "research": {**state["research"], "analytics": {**review, "results": results},
                             "quality": ("partial" if errors else "full") if ok else "insufficient",
                             "citation_valid": ok, "validation_reason": reason if sources else "NO_ANALYTICS_EVIDENCE"},
                "trace": [*state["trace"], f"analytics_workers:{len(results)}", "analytics_validate"]}

    return plan, permission, sends, worker, report
