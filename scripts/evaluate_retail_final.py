"""Reproduce the retail comparisons with a local model and public historical data."""
import argparse
from contextlib import closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

import httpx

from research_pilot.retail import METRICS, Retail, RetailQuery, parse, sections
from research_pilot.ollama_host import BASE, PIN

OUT = Path("docs/retail/final")
SNAPSHOT = Path("data/retail-uci.sqlite3")


def write(file, value):
    OUT.mkdir(parents=True,exist_ok=True)
    (OUT/file).write_bytes((json.dumps(value,ensure_ascii=False,indent=2)+"\n").encode())


def allow_read(op, table, column, _db, _trigger):
    if op==sqlite3.SQLITE_SELECT or (op==sqlite3.SQLITE_READ and table=="lines"):
        return sqlite3.SQLITE_OK
    if op==sqlite3.SQLITE_FUNCTION and column.lower() in {"sum","count","round","coalesce","nullif","avg","cast","total","abs","min","max"}:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def comparable(actual, expected):
    return actual is None if expected is None else actual is not None and abs(Decimal(str(actual))-Decimal(str(expected)))<=Decimal("0.00005")


def text_to_sql():
    reference=json.loads(Path("benchmarks/retail_semantics/result.json").read_text("utf8"))["cases"]
    retail=Retail(SNAPSHOT)
    results=[]
    for index in (0,2,4,6,8,10,19,20,23,25,30,44):
        case=reference[index]
        q=RetailQuery.model_validate(case["query"])
        field=("net_gbp","orders","units","aov_gbp","active")[len(results)%5]
        label,formula=METRICS[field]
        question=f"查询{q.start:%Y年%m月}{q.country or '全站'}的{label}"
        expected=case["expected"][field]
        # Both routes receive the same date, country and business definition. The SQL
        # route has the database schema. The semantic route dispatches registered metrics.
        conditions=f"day >= '{q.start}' and day < '{q.end}'"
        if q.country:
            conditions+=f" and country = '{q.country}'"
        system=("Generate one SQLite SELECT producing exactly one numeric value. Return JSON with only the key sql. "
                "The exact SQL table name is lines. Actual schema: CREATE TABLE lines(day TEXT, invoice INTEGER, "
                "sku TEXT, country TEXT, customer TEXT, qty INTEGER, amount INTEGER, cancelled INTEGER, positive_price INTEGER); "
                "Amount is already the signed line total in 1/10000 GBP. Do not multiply it by qty. "
                "A valid positive row has cancelled=0, qty>0, positive_price=1. Empty customer strings are unknown. "
                "For sign-adjusted sales or units use all rows in scope. For valid orders count distinct invoice. "
                "For basket value divide positive amount by distinct invoice. Return GBP using division by 10000.0.")
        prompt=f"{question}\n定义：{formula}\n范围：{conditions}\n"
        start=time.perf_counter()
        raw=httpx.post(BASE+"/api/chat",json={"model":PIN["model"],"format":"json","stream":False,
             "think":False,"messages":[{"role":"system","content":system},{"role":"user","content":prompt}],
             "options":{"temperature":0,"num_predict":300,"num_ctx":4096}},timeout=120,trust_env=False)
        raw.raise_for_status()
        model=raw.json()
        row=dict(case=index,question=question,field=field,expected=expected,
                 model=model["model"],prompt_tokens=model.get("prompt_eval_count"),output_tokens=model.get("eval_count"))
        try:
            sql=json.loads(model["message"]["content"])["sql"]
            row["sql"]=sql
            if not isinstance(sql,str) or len(sql)>2000:
                raise ValueError("Invalid SQL response")
            with closing(retail.connection()) as con:
                con.set_authorizer(allow_read)
                data=con.execute(sql).fetchmany(2)
                if len(data)!=1 or len(data[0])!=1:
                    raise ValueError("Expected one scalar")
            row.update(sql_result=data[0][0],sql_ok=True,sql_correct=comparable(data[0][0],expected))
        except (sqlite3.Error,ValueError,KeyError,TypeError) as exc:
            row.update(sql_ok=False,sql_correct=False,error=type(exc).__name__)
        row["sql_seconds"]=round(time.perf_counter()-start,4)
        start=time.perf_counter()
        parsed=parse(question,q)
        result=retail.result(parsed,"sales")
        row.update(semantic_action="retail-sales", semantic_tokens=0,semantic_result=result[field],
                   semantic_correct=comparable(result[field],expected),
                   semantic_seconds=round(time.perf_counter()-start,4))
        results.append(row)
        write("text-to-sql.json",results)
        print(len(results),row["sql_correct"],row["semantic_correct"],flush=True)


def workflows():
    from research_pilot.config import Settings
    from research_pilot.runtime import ResearchRuntime
    from research_pilot.model_registry import Registry
    from research_pilot.retail_graph import create, render, view
    os.environ["RESEARCH_LOCAL_FIRST"]="1"
    results=[]
    runtime_args=dict(model_backend="ollama",model_name=PIN["model"],model_base_url=BASE+"/v1",
                      step_timeout_seconds=145,task_timeout_seconds=300,model_context_tokens=8192,
                      embedding_cache_dir=Path("../models").resolve())
    for year,month in ((2010,4),(2010,9),(2011,11)):
        question=f"生成{year}年{month}月经营复盘报告，覆盖销售、商品、地区、客户、退货及变化来源"
        query=parse(question)
        with tempfile.TemporaryDirectory(dir="data") as isolated:
            runtime=ResearchRuntime(Settings(data_dir=Path(isolated),**runtime_args))
            try:
                started=time.perf_counter()
                single={name:runtime.retail.result(query,name) for name in sections(query)}
                text=render(query,single,[])
                trial=dict(question=question,query=query.model_dump(mode="json"),
                           single=dict(executor="one sequential dispatcher",report_bytes=len(text.encode()),
                                       coverage=len(single),seconds=round(time.perf_counter()-started,4),
                                       tokens=0,tool_count=len(single)))
                for use_model in (False,True):
                    rt=(Registry().bind(runtime,{"role":"USER"},"ollama","local:"+PIN["model"])
                        if use_model else view(runtime))
                    ident=create(rt,query,question,model_plan=use_model)
                    start=time.perf_counter()
                    rt.run_task(ident)
                    task=rt.get_task(ident)
                    observed=task["research"].get("retail_results",{})
                    trial["qwen_parallel" if use_model else "rules_parallel"]=dict(status=task["status"],
                        same_sections=single==observed,coverage=len(observed),quality=task["research"].get("quality"),
                        trace=task["trace"],usage=task["usage"],calls=task["model_calls"],
                        seconds=round(time.perf_counter()-start,4),error=task.get("error_code"))
                results.append(trial)
                write("workflows.json",results)
                print(year,month,trial["rules_parallel"]["status"],trial["qwen_parallel"]["trace"],flush=True)
            finally:
                runtime.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("suite",choices=("sql","workflows"))
    args=parser.parse_args()
    (text_to_sql if args.suite=="sql" else workflows)()
