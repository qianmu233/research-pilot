"""Retail branch of the existing LangGraph Supervisor–Worker workflow."""
from copy import copy
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3

from langgraph.types import Send

from .retail import METRICS, POLICY, SKILLS, RetailQuery, sections
from .schema import CreateTask, Evidence
from .skill_registry import SkillRegistry

LABELS = dict(sales="销售趋势",products="商品表现",regions="地区表现",
              customers="客户与复购",returns="退货及取消",diagnosis="销售波动诊断")
DIMENSIONS = dict(sku="商品",country="国家",customer="客户（匿名）")


def view(runtime):
    instance = copy(runtime)
    instance.model_identity = {"provider":"retail","model":POLICY}
    return instance


def create(runtime, query, question, task_id=None, *, model_plan=False):
    if runtime.retail is None:
        raise ValueError("RETAIL_DATA_UNAVAILABLE")
    registry = runtime.retail_skills
    name = SKILLS.get(query.kind,SKILLS["sales"])
    selected, route = registry.select(question,name)
    skill = registry.context(selected,question,route)
    data = CreateTask(question=question, mode="multi")
    return runtime.store.create_task(data,research={
        "model":runtime.model_identity if model_plan else view(runtime).model_identity,
        "retail_model_plan":model_plan,
        "retail_query":query.model_dump(mode="json"),
        "retail_source":runtime.retail.provenance(),
        "skill":skill},task_id=task_id)


def install(builder, retail, generate, knowledge):
    def plan(state):
        q=RetailQuery.model_validate(state["research"]["retail_query"])
        # The plan is selected by the registered skill and the user's validated intent.
        required=sections(q)
        origin="rules"
        if state["research"].get("retail_model_plan") and q.kind=="review":
            from .erp_mcp import ReportOrder
            from .erp_graph import MODEL_FAILURES
            try:
                selected=generate(state,"retail_priority",ReportOrder,
                    "Order the section IDs by relevance. Keep the given IDs exactly. Do not calculate values.",
                    {"question":state["question"],"allowed_sections":required})
                ranked=[item for item in selected.evidence_ids if item in required]
                required=list(dict.fromkeys([*ranked,*required]))
                origin="local_model"
            except MODEL_FAILURES:
                origin="rules_after_model_error"
        return {"retail_plan":required, "trace":["retail_supervisor",f"retail_plan:{origin}",f"retail_dispatch:{len(required)}"]}

    def dispatch(state):
        return [Send("retail_worker", {"section":name,"retail_query":state["research"]["retail_query"],
                     "retail_source":state["research"]["retail_source"]}) for name in state["retail_plan"]]

    def worker(state):
        name=state["section"]
        try:
            if state["retail_source"]!=retail.provenance():
                return {"retail_results":{name:{"error":"RETAIL_SNAPSHOT_CHANGED"}}}
            result=retail.result(RetailQuery.model_validate(state["retail_query"]),name)
            return {"retail_results":{name:result}}
        except (ValueError,sqlite3.Error):
            return {"retail_results":{name:{"error":"RETAIL_QUERY_FAILED"}}}

    def report(state):
        research=state["research"]
        q=RetailQuery.model_validate(research["retail_query"])
        results=state["retail_results"]
        errors=[f"{name}:{row['error']}" for name,row in results.items() if "error" in row]
        sales=results.get("sales",{})
        delta=sales.get("delta_gbp")
        if delta and any(row["delta_gbp"]!=delta for row in results.get("diagnosis",{}).values() if "error" not in row):
            errors.append("RETAIL_CONTRIBUTION_MISMATCH")
        if sales and "error" not in sales and not sales.get("line_count"):
            errors.append("RETAIL_EMPTY_PERIOD")
        if "previous" in sales and not sales["previous"]["line_count"]:
            errors.append("RETAIL_EMPTY_BASELINE")
        text=render(q,results,errors)
        source=research["retail_source"]
        citations=[Evidence(source_id="R1",title="UCI Online Retail II · ERP 去重快照",
            locator=source["source"],excerpt=f"{source['rows']:,} 条去重交易。统计口径 {POLICY}。",
            source_type="local",query=f"{q.start} / {q.end}",
            retrieved_at=datetime.now(timezone.utc).isoformat(),
            provenance={"dataset":source["dataset"],"metrics":POLICY}).model_dump()]
        if knowledge:
            criteria = LABELS.get(q.kind,"波动贡献 复购 指标口径")
            for number, hit in enumerate(knowledge.search(criteria,3),2):
                sid=f"R{number}"
                citations.append(Evidence(source_id=sid,**hit).model_dump())
                text += f"\n- [{sid}] {hit['title']} · {hit['provenance']['path']}"
        return {"report_status":"completed","report":text,"sources":citations,"tool_errors":errors,
                "evidence_status":"unverified","trace":[*state["trace"],"retail_reconcile","retail_report"],
                "research":{**research,"retail_results":results,"citation_valid":True,
                            "quality":"partial" if errors else "full"}}

    builder.add_node("retail_plan",plan)
    builder.add_node("retail_worker",worker)
    builder.add_node("retail_report",report)
    builder.add_conditional_edges("retail_plan",dispatch,["retail_worker"])
    builder.add_edge("retail_worker","retail_report")
    from langgraph.graph import END
    builder.add_edge("retail_report",END)


def rate(value):
    return f"{Decimal(value)*100:.2f}%" if value is not None else "无可比数据"


def cell(value):
    return str(value).replace("|","\\|").replace("\n"," ").replace("<","&lt;")


def render(q, results, errors):
    out=["# 零售经营"+("复盘" if q.kind=="review" else "分析"),
         f"历史区间 {q.start} 至 {q.end}（结束日不计）。币种 GBP。[R1]"]
    if q.previous_start:
        out.append(f"对照区间 {q.previous_start} 至 {q.previous_end}（结束日不计）。")
    if q.country or q.sku:
        out.append(f"筛选 · 国家 {cell(q.country or '全部')} · SKU {cell(q.sku or '全部')}")
    if q.end.day!=1 and q.end.month==12 and q.end.year==2011:
        out.append("2011 年 12 月数据仅覆盖到 9 日，应与同等长度的周期比较。")
    for name in sections(q):
        row=results[name]
        out.append("## "+LABELS[name])
        if "error" in row:
            out.append("查询失败，当前章节缺少数据。")
        elif name=="sales":
            out.append("\n".join(f"- {METRICS[k][0]} · {row[k] if row[k] is not None else '无数据'}"
                              for k in ("net_gbp","orders","units","aov_gbp","active")))
            if row.get("positive_valid_amount_gbp") is not None:
                out.append(f"正向成交客单价以 {row['positive_valid_amount_gbp']} GBP 正向成交额和 {row['orders']} 张有效订单计算。")
            if "previous" in row:
                out.append(f"上期净额 {row['previous']['net_gbp']} GBP，本期变化 {row['delta_gbp']} GBP（{rate(row['growth'])}）。")
            if row["trend"]:
                table=["| 周期 | 净销售额 GBP |","| --- | ---: |"]
                table.extend(f"| {s['period']} | {s['net_gbp']} |" for s in row["trend"])
                out.append("\n".join(table))
        elif name=="customers":
            out.append(f"活跃客户 {row['active']}，复购客户 {row['repeat']}，复购率 {rate(row['repeat_rate'])}。")
            out.append(f"新客 {row['new']}，历史老客 {row['returning']}（按相同筛选范围回查历史）。")
            out.append("、".join(f"{k} {v}" for k,v in row["segments"].items()))
            out.append(f"观察日 {row['observed']}。{row['rfm_rule']} 未识别客户排除。")
        elif name=="returns":
            out.append(f"涉及 {row['return_lines']} 条明细、{row['cancelled_orders']} 张取消发票，带符号金额 {row['return_gbp']} GBP。")
        else:
            dims=row.items() if name=="diagnosis" else [(name,row)]
            for dim, group in dims:
                out.append(f"**{DIMENSIONS.get(dim,LABELS[name])}** · 净额 {group['total_gbp']} GBP")
                if name=="diagnosis":
                    out.append(f"分组净变化 {group['delta_gbp']} GBP，含未识别项。每个维度独立对账。")
                groups=[("本期净额排名",group["leaders"])] if name!="diagnosis" else [
                    ("正向贡献",group["positive"]),("负向贡献",group["negative"])]
                if name=="products":
                    groups.append(("本期销量排名",group["volume_leaders"]))
                for label, entries in groups:
                    if entries:
                        table=[f"| {label} | 本期 GBP | 上期 GBP | 变化 GBP | 净件数 | 本期贡献率 |","| --- | ---: | ---: | ---: | ---: | ---: |"]
                        table.extend(f"| {cell(e['label'])} | {e['net_gbp']} | {e['previous_gbp']} | {e['delta_gbp']} | {e['units']} | {rate(e['share'])} |" for e in entries)
                        out.append("\n".join(table))
    if q.kind in {"review","diagnosis"}:
        out.append("## 后续核查")
        sku=results.get("diagnosis",{}).get("sku",{})
        for name in ("positive","negative"):
            if sku.get(name):
                driver=sku[name][0]
                out.append(f"核对 SKU {cell(driver['label'])} 的发票构成及取消明细。该 SKU 的变化额为 {driver['delta_gbp']} GBP。")
        out.append("贡献表示分组账面差额。历史数据缺少库存、广告和成本，无法据此归因。")
    if errors:
        out.append("## 数据缺口\n"+", ".join(errors))
    out.append("## 指标口径与来源\n"+ "\n".join(f"- {name} · {definition}" for name,definition in METRICS.values()))
    out.append("[R1] Daqing Chen, Online Retail II, UCI（CC BY 4.0）https://doi.org/10.24432/C5CG6D")
    return "\n\n".join(out)
