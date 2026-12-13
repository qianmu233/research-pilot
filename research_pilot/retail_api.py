"""Authenticated access to the public retail aggregate snapshot."""
import sqlite3
from fastapi import Request
from fastapi import BackgroundTasks, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .retail import METRICS, RetailQuery, parse, sections
from .retail_graph import create, view


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field("",max_length=500)
    local_plan: bool = False
    model_ref: str | None = Field(None,max_length=200)
    query: RetailQuery = Field(default_factory=RetailQuery)


def query_results(rt, q):
    try:
        return {"query":q.model_dump(mode="json"),"source":rt.retail.provenance(),
                "results":{name:rt.retail.result(q,name) for name in sections(q)}}
    except sqlite3.Error:
        raise HTTPException(503,"RETAIL_QUERY_FAILED") from None


def start_report(rt, q, title, jobs, execute, *, bound=None):
    task = create(bound or rt, q, title, model_plan=bound is not None)
    jobs.add_task(execute, task, bound or view(rt))
    return task


def install(app, current, execute, registry):
    def runtime():
        rt = current()
        if not rt.retail:
            raise HTTPException(503,"RETAIL_DATA_UNAVAILABLE")
        return rt

    @app.get("/api/retail")
    def catalog():
        return {"source":runtime().retail.provenance(),"metrics":METRICS}

    @app.get("/api/retail/knowledge")
    def knowledge(query: str = "指标"):
        return [{"title":item["title"],"excerpt":item["excerpt"],"provenance":item["provenance"]["path"]}
                for item in runtime().retail_knowledge.search(query[:150],5)]

    @app.post("/api/retail")
    def ask(body: Ask):
        rt = runtime()
        try:
            q = parse(body.question,body.query) if body.question else body.query
        except (ValueError, ValidationError):
            raise HTTPException(422,"请指定受支持的经营指标和完整历史周期。") from None
        if q.kind == "review":
            raise HTTPException(422,"请通过经营报告任务生成多维复盘。")
        return query_results(rt, q)

    @app.post("/api/retail/tasks",status_code=202)
    def report(body: Ask, jobs: BackgroundTasks, request: Request):
        rt = runtime()
        try:
            q = parse(body.question,body.query) if body.question else body.query
            title = body.question if len(body.question)>=8 else f"{q.start} 至 {q.end} 历史零售经营报告"
            bound = None
            model_plan=body.local_plan and q.kind=="review"
            if model_plan:
                if not registry:
                    raise HTTPException(409,"LOCAL_MODEL_UNAVAILABLE")
                bound=registry.bind(rt,request.state.identity,"ollama",body.model_ref)
            task = start_report(rt, q, title, jobs, execute, bound=bound)
        except ValueError:
            raise HTTPException(422,"请核对分析周期、指标或技能配置。") from None
        return {"task_id":task}
