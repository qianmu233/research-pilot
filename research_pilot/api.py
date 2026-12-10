"""Minimal FastAPI contract for local research tasks."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from .schema import CreateTask, FileUpload, IngestText, TaskView

if TYPE_CHECKING:
    from .runtime import ResearchRuntime


def create_app(runtime: ResearchRuntime | None = None) -> FastAPI:
    provided = runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if provided is None:
            from .config import Settings
            from .runtime import ResearchRuntime
            app.state.runtime = ResearchRuntime(Settings.from_env())
        else:
            app.state.runtime = provided
        app.state.task_slots = asyncio.Semaphore(4)
        yield
        if provided is None:
            app.state.runtime.close()

    app = FastAPI(title="ResearchPilot", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def disable_private_caching(request: Request, call_next):
        response = await call_next(request)
        if "authorization" in request.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def execute(task_id: str):
        async with app.state.task_slots:
            await run_in_threadpool(app.state.runtime.run_task, task_id)

    @app.get("/public-research", include_in_schema=False)
    def public_workbench():
        return FileResponse(Path(__file__).parent / "public_workbench.html", media_type="text/html")

    @app.get("/health")
    def health():
        from .config import Settings
        settings = Settings.from_env() if provided is None else provided.settings
        return {"status": "ok", "model_backend": settings.model_backend,
                "search_backend": settings.search_backend,
                "retrieval_backend": settings.retrieval_backend,
                "embedding_model": settings.embedding_model,
                "model_name": settings.model_name,
                "max_model_calls": settings.max_model_calls,
                "workbench_mode": settings.workbench_mode,
                "corpus_enabled": settings.corpus_enabled,
                "erp_enabled": getattr(app.state.runtime, "erp", None) is not None,
                "skills_enabled": getattr(app.state.runtime, "skills", None) is not None,
                "sandbox_enabled": getattr(app.state.runtime, "sandbox", None) is not None,
                "controlled_research": settings.workbench_mode and settings.evidence_quality,
                "max_rounds": settings.max_rounds, "retrieval_top_k": settings.retrieval_top_k,
                "max_supplement_rounds": settings.max_supplement_rounds,
                "warning": ("Mock results are deterministic fixtures, not verified research" if
                            settings.model_backend == "mock" else
                            "Model assessments and citation checks do not verify factual truth")}

    @app.post("/api/documents/text", status_code=201)
    def ingest(body: IngestText):
        doc_id, chunks = app.state.runtime.ingest_text(body)
        return {"document_id": doc_id, "chunks": chunks,
                "index_type": (("pgvector_bge_small_zh_v1.5_512" if
                                app.state.runtime.settings.embedding_model == "BAAI/bge-small-zh-v1.5" else
                                "pgvector_bge_small_en_v1.5_384") if
                               app.state.runtime.settings.retrieval_backend != "lexical" else
                               "lexical_ngram_demo_NOT_semantic_embedding")}

    @app.get("/api/documents")
    def documents(limit: int = Query(100, ge=1, le=200)):
        return app.state.runtime.list_documents(limit)

    @app.get("/api/corpus")
    def corpus():
        index = app.state.runtime.corpus
        if index is None:
            raise HTTPException(404, "CORPUS_DISABLED")
        return index.summary()

    @app.get("/api/tasks")
    def tasks(limit: int = Query(50, ge=1, le=200), authorization: str | None = Header(None)):
        runtime = app.state.runtime
        return (runtime.store.list_tasks(limit, runtime.access_scopes(authorization)) if authorization
                else runtime.store.list_tasks(limit))

    def available_task(task_id, authorization):
        runtime = app.state.runtime
        task = runtime.get_task(task_id)
        if task is None or (task.get("access_scope") and task["access_scope"] not in runtime.access_scopes(authorization)):
            raise HTTPException(404, "TASK_NOT_FOUND")
        task.pop("access_scope", None)
        return task

    @app.get("/api/erp/tools")
    def erp_tools(refresh: bool = False, authorization: str | None = Header(None)):
        from .erp_mcp import McpFailure

        runtime = app.state.runtime
        if runtime.erp is None:
            raise HTTPException(404, "ERP_MCP_DISABLED")
        if runtime.erp_scope not in runtime.access_scopes(authorization):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        try:
            protocol, tools = runtime.erp.discover(refresh=refresh)
        except McpFailure as exc:
            raise HTTPException(503, str(exc)) from None
        return {"protocol": protocol, "tools": list(tools.values())}

    @app.get("/api/skills")
    def skills(refresh: bool = False):
        registry = app.state.runtime.skills
        if registry is None:
            return {"skills": [], "diagnostics": [], "changes": []}
        if refresh:
            registry.refresh()
        return {"skills": registry.catalog(), "diagnostics": registry.diagnostics, "changes": registry.changes}

    @app.post("/api/sandbox/uploads", status_code=201)
    def upload_table(body: FileUpload, authorization: str | None = Header(None)):
        runtime = app.state.runtime
        if runtime.sandbox is None:
            raise HTTPException(404, "SANDBOX_DISABLED")
        if runtime.sandbox_scope not in runtime.access_scopes(authorization):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        try:
            return runtime.sandbox.upload(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/tasks/{task_id}/artifacts/{artifact}")
    def table_artifact(task_id: str, artifact: str, authorization: str | None = Header(None)):
        task = available_task(task_id, authorization)
        runtime = app.state.runtime
        if (runtime.sandbox is None or task["status"] != "completed"
                or artifact not in task["research"].get("sandbox", {}).get("files", [])):
            raise HTTPException(404, "SANDBOX_ARTIFACT_UNAVAILABLE")
        try:
            path = runtime.sandbox.asset(task_id, artifact)
        except ValueError:
            raise HTTPException(404, "SANDBOX_ARTIFACT_UNAVAILABLE") from None
        return FileResponse(path, media_type="image/png" if artifact == "chart.png" else "application/json",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def attachment_runtime():
        runtime = app.state.runtime
        if not runtime.settings.workbench_mode:
            raise HTTPException(404, "WORKBENCH_OPTIONS_DISABLED")
        return runtime

    @app.get("/api/files")
    def files():
        return [item for item in attachment_runtime().store.list_files() if not item.get("archived")]

    @app.post("/api/files", status_code=201)
    def upload(body: FileUpload):
        try:
            return attachment_runtime().upload_file(body)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/files/{document_id}/archive")
    def archive(document_id: str):
        try:
            attachment_runtime().archive_file(document_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        return {"status": "archived"}

    @app.post("/api/tasks", status_code=202)
    def create(body: CreateTask, background_tasks: BackgroundTasks, authorization: str | None = Header(None)):
        try:
            runtime = app.state.runtime
            task_id = (runtime.create_task(body, authorization) if authorization or body.options and body.options.use_erp
                       else runtime.create_task(body))
        except PermissionError:
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        background_tasks.add_task(execute, task_id)
        return {"task_id": task_id, "status": "pending"}

    @app.get("/api/tasks/{task_id}", response_model=TaskView)
    def get_task(task_id: str, authorization: str | None = Header(None)):
        return available_task(task_id, authorization)

    @app.get("/api/tasks/{task_id}/report")
    def report(task_id: str, authorization: str | None = Header(None)):
        task = available_task(task_id, authorization)
        if task["status"] != "completed":
            raise HTTPException(status_code=409, detail="TASK_NOT_COMPLETED")
        return {"task_id": task_id, "markdown": task["report"], "sources": task["sources"],
                "tool_errors": task.get("tool_errors", []),
                "evidence_status": task.get("evidence_status", "unassessed"),
                "research": task.get("research", {}), "model_calls": task.get("model_calls", 0)}

    @app.get("/api/tasks/{task_id}/trace")
    def trace(task_id: str, authorization: str | None = Header(None)):
        task = available_task(task_id, authorization)
        return {"task_id": task_id, "phase": task["phase"], "events": task["trace"],
                "tool_errors": task.get("tool_errors", []),
                "research": task.get("research", {}), "model_events": task.get("model_events", []),
                "progress": task.get("progress"), "budget": task.get("budget", {}), "usage": task.get("usage", {}),
                "external_calls": task.get("external_calls", [])}

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: str, authorization: str | None = Header(None)):
        available_task(task_id, authorization)
        result = app.state.runtime.store.cancel_task(task_id)
        if result == "missing":
            raise HTTPException(404, "TASK_NOT_FOUND")
        if result == "finished":
            raise HTTPException(409, "TASK_ALREADY_FINISHED")
        return {"task_id": task_id, "status": result}

    @app.post("/api/tasks/{task_id}/resume", status_code=202)
    def resume(task_id: str, background_tasks: BackgroundTasks, authorization: str | None = Header(None)):
        task = available_task(task_id, authorization)
        if task["status"] == "completed":
            raise HTTPException(status_code=409, detail="TASK_ALREADY_COMPLETED")
        if task["status"] == "cancelled":
            raise HTTPException(status_code=409, detail="TASK_CANCELLED")
        settings = app.state.runtime.settings
        options = task.get("options") or {}
        if (settings.workbench_mode and settings.model_backend == "deepseek" and not options.get("cloud_consent")
                and not options.get("analysis_file")):
            raise HTTPException(status_code=409, detail="CLOUD_CONSENT_REQUIRED")
        if task.get("mode") != "multi" or not app.state.runtime.is_active(task_id):
            background_tasks.add_task(execute, task_id)
        return {"task_id": task_id, "status": "resume_requested"}

    return app


app = create_app()
