"""Minimal FastAPI contract for local research tasks."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from .analytics_plan import AnalyticsError
from .analytics_service import AnalyticsApproval, CleaningRequest
from .experience import Decision
from .feishu import FeishuError
from .feishu_delivery import DeliveryConfirm, ManualDelivery, SourceChoice
from .memory import MemoryChange, MemoryError, MemoryStatus, MemoryType
from .platform_case import CaseCreate, CaseError, Stage, StageLink
from .schema import CreateTask, FileUpload, IngestText, TaskView

if TYPE_CHECKING:
    from .runtime import ResearchRuntime


def create_app(runtime: ResearchRuntime | None = None, *, local_demo=False) -> FastAPI:
    import os
    from contextvars import ContextVar
    from .accounts import Workspaces, active_account, install_accounts
    from . import feishu_sso

    provided = runtime
    accounts = os.getenv("RESEARCH_ACCOUNTS") == "1"
    account_entry = {"/api/account", "/api/account/login", "/api/account/register", "/api/session",
                     feishu_sso.EXCHANGE, "/api/auth/feishu/forget"}
    workspace = ContextVar("request_workspace", default=None)

    def current_runtime():
        return workspace.get() or app.state.runtime

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if provided is None:
            from .config import Settings
            from .runtime import ResearchRuntime
            app.state.runtime = ResearchRuntime(Settings.from_env())
        else:
            app.state.runtime = provided
        app.state.task_slots = asyncio.Semaphore(4)
        if accounts:
            app.state.spaces = Workspaces(app.state.runtime, demo=local_demo)
            root = app.state.runtime
            app.state.feishu_sso = feishu_sso.Issuer(root, feishu_sso.local_origin(),
                                                     lambda: feishu_sso.load_saved_profile(root))
            app.state.feishu_sso.setup()
        yield
        if accounts:
            app.state.spaces.close()
        if provided is None:
            app.state.runtime.close()

    app = FastAPI(title="电商经营助手", version="0.1.0", lifespan=lifespan)

    from .workbench_session import install, restore
    install(app)
    if accounts:
        install_accounts(app)
        feishu_sso.install(app)
        from fastapi.exceptions import RequestValidationError
        from fastapi.exception_handlers import request_validation_exception_handler

        @app.exception_handler(RequestValidationError)
        async def private_inputs(request, exc):
            if request.url.path.startswith(("/api/account", "/api/admin/", "/api/auth/feishu/", "/api/chat/")):
                return JSONResponse({"detail": "INVALID_CREDENTIAL_FORMAT"}, status_code=422)
            return await request_validation_exception_handler(request, exc)

    registry = None
    if accounts and os.getenv("RESEARCH_LOCAL_FIRST") == "1":
        from .model_registry import Registry, install as install_models
        registry = Registry()
        install_models(app, registry)

    @app.middleware("http")
    async def disable_private_caching(request: Request, call_next):
        path = request.url.path
        if accounts and local_demo and (
            not request.client or request.client.host not in {"127.0.0.1", "::1"}
            or request.url.hostname != "127.0.0.1"
            or any(h in request.headers for h in ("forwarded", "x-forwarded-for", "x-real-ip"))
        ):
            return JSONResponse({"detail": "LOCAL_DEMO_ONLY"}, status_code=403)
        root = app.state.runtime
        selected = root
        if "x-rp-client" in request.headers:
            await run_in_threadpool(restore, request)
        if accounts and path != "/health":
            identity = None
            # restore() replaces ASGI headers. The middleware Request may still
            # cache its original Headers, so use the verified session flag too.
            if getattr(request.state, "operator_session", False) or root.operator.lets_in(request.headers.get("authorization")):
                identity = {"role": "ADMIN", "username": "operator", "id": "operator", "owner": True}
            elif "authorization" not in request.headers:
                identity = await run_in_threadpool(active_account, request)
                if identity:
                    request.state.account_login = request.state.operator_session = True
            if not identity and path not in account_entry:
                return JSONResponse({"detail": "SESSION_EXPIRED"}, status_code=401)
            request.state.identity = identity or {}
            bound = request.headers.get("x-rp-account")
            if bound and bound != request.state.identity.get("id"):
                return JSONResponse({"detail": "SESSION_EXPIRED"}, status_code=401)
            if identity and identity["role"] == "USER" and path not in {feishu_sso.EXCHANGE, "/api/auth/feishu/forget"}:
                import re
                if not re.fullmatch(r"/api/(?:account(?:/login|/password)?|session|retail(?:/tasks|/knowledge)?|models(?:/check)?|platform/overview|skills|corpus|documents|files(?:/[^/]+/archive)?|"
                                    r"chat/conversations(?:/messages|/[a-f0-9]{32}(?:/messages|/regenerate)?)?|"
                                    r"sandbox/uploads|analytics/(?:uploads(?:/[^/]+)?|cleaning(?:/[^/]+/(?:confirm|export))?)|memories(?:/[^/]+)?|tasks(?:/[^/]+(?:/(?:memory|report|cancel|resume|"
                                    r"artifacts/[^/]+|analytics/(?:confirm|artifacts/[^/]+)))?)?)", path):
                    return JSONResponse({"detail": "ADMIN_REQUIRED"}, status_code=403)
                if path == "/api/skills" and request.query_params:
                    return JSONResponse({"detail": "ADMIN_REQUIRED"}, status_code=403)
            if identity and not identity["owner"] and not path.startswith(("/api/admin/", "/api/models")):
                if path not in account_entry:
                    selected = await run_in_threadpool(app.state.spaces.resolve, identity["id"])
            if getattr(request.state, "account_login", False) and path not in account_entry:
                request.scope["headers"].append((b"authorization", b"Bearer " + selected.operator.key.encode()))
        elif ("x-rp-client" in request.headers and path != "/api/session"
              and not getattr(request.state, "operator_session", False)
              and "authorization" not in request.headers):
            return JSONResponse({"detail": "SESSION_EXPIRED"}, status_code=401)
        marker = workspace.set(selected)
        try:
            response = await call_next(request)
        finally:
            workspace.reset(marker)
        if accounts or "authorization" in request.headers or "x-rp-client" in request.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def execute(task_id: str, bound=None):
        async with app.state.task_slots:
            runtime = current_runtime()
            if bound is not None:
                runtime = bound
            elif len(getattr(runtime, "profiles", {})) > 1 or accounts:
                runtime = runtime.task_runtime(runtime.store.task(task_id))
            await run_in_threadpool(runtime.run_task, task_id)

    @app.get("/public-research", include_in_schema=False)
    def public_workbench():
        return FileResponse(Path(__file__).parent / "public_workbench.html", media_type="text/html")

    if accounts:
        from .retail_api import install as install_retail
        install_retail(app, current_runtime, execute, registry)

    @app.get("/health")
    def health():
        from .config import Settings
        settings = Settings.from_env() if provided is None else provided.settings
        rt = current_runtime()
        return {"retail_enabled": getattr(rt,"retail",None) is not None, "model_registry": bool(registry), "account_mode": accounts, "status": "ok", "model_backend": settings.model_backend,
                "profiles": {k: v.settings.model_name for k, v in getattr(rt, "profiles", {}).items()},
                "preferred": getattr(rt, "default_provider", settings.model_backend),
                "instance": getattr(rt, "instance", None),
                "search_backend": settings.search_backend,
                "retrieval_backend": settings.retrieval_backend,
                "embedding_model": settings.embedding_model,
                "model_name": settings.model_name,
                "max_model_calls": settings.max_model_calls,
                "workbench_mode": settings.workbench_mode,
                "corpus_enabled": settings.corpus_enabled,
                "erp_enabled": getattr(current_runtime(), "erp", None) is not None,
                "skills_enabled": getattr(current_runtime(), "skills", None) is not None,
                "memory_enabled": getattr(current_runtime(), "memory", None) is not None,
                "memory_backend": settings.memory_backend if settings.memory_enabled else "off",
                "sandbox_enabled": getattr(current_runtime(), "sandbox", None) is not None,
                "analytics_enabled": getattr(current_runtime(), "analytics", None) is not None,
                "platform_enabled": getattr(current_runtime(), "platform_cases", None) is not None,
                "feishu_mode": (current_runtime().feishu.config.mode if getattr(current_runtime(), "feishu", None) else "off"),
                "controlled_research": settings.workbench_mode and settings.evidence_quality,
                "max_rounds": settings.max_rounds, "retrieval_top_k": settings.retrieval_top_k,
                "max_supplement_rounds": settings.max_supplement_rounds,
                "warning": ("Mock results are deterministic fixtures, not verified research" if
                            settings.model_backend == "mock" else
                            "Model assessments and citation checks do not verify factual truth")}

    @app.post("/api/documents/text", status_code=201)
    def ingest(body: IngestText):
        doc_id, chunks = current_runtime().ingest_text(body)
        return {"document_id": doc_id, "chunks": chunks,
                "index_type": (("pgvector_bge_small_zh_v1.5_512" if
                                current_runtime().settings.embedding_model == "BAAI/bge-small-zh-v1.5" else
                                "pgvector_bge_small_en_v1.5_384") if
                               current_runtime().settings.retrieval_backend != "lexical" else
                               "lexical_ngram_demo_NOT_semantic_embedding")}

    @app.get("/api/documents")
    def documents(limit: int = Query(100, ge=1, le=200)):
        return current_runtime().list_documents(limit)

    @app.get("/api/corpus")
    def corpus():
        index = current_runtime().corpus
        if index is None:
            raise HTTPException(404, "CORPUS_DISABLED")
        return index.summary()

    @app.get("/api/tasks")
    def tasks(limit: int = Query(50, ge=1, le=200), authorization: str | None = Header(None)):
        runtime = current_runtime()
        return (runtime.store.list_tasks(limit, runtime.access_scopes(authorization)) if authorization
                else runtime.store.list_tasks(limit))

    def available_task(task_id, authorization):
        runtime = current_runtime()
        task = runtime.get_task(task_id)
        if task is None or (task.get("access_scope") and task["access_scope"] not in runtime.access_scopes(authorization)):
            raise HTTPException(404, "TASK_NOT_FOUND")
        case = task.get("research", {}).get("platform_case")
        if case and runtime.platform_cases:
            runtime.platform_cases.check_sources(case.get("snapshots", []))
        task.pop("access_scope", None)
        task.get("research", {}).pop("memory_owner", None)
        return task

    @app.get("/api/platform/overview")
    def platform_overview(authorization: str | None = Header(None)):
        rt = current_runtime()
        scopes = rt.access_scopes(authorization)
        items = []
        can_deliver = rt.feishu and rt.feishu_scope in scopes
        for item in rt.store.list_tasks(60, scopes):
            ident = item["id"]
            task = rt.get_task(ident)
            view = task["research"]
            options = task.get("options") or {}
            delivery = rt.feishu.current(ident) if can_deliver else None
            items.append({**item, "phase": task["phase"], "error_code": task["error_code"],
                          "provider": view.get("model", {}).get("provider"),
                          "model": view.get("model", {}).get("model"),
                          "kind": ("case" if view.get("platform_case") else "file" if options.get("analytics_file")
                                   else "erp" if options.get("analytics_erp") or options.get("use_erp")
                                   else "research"),
                          "duration_ms": 1000 * sum(e.get("elapsed_seconds", 0) or 0 for e in task.get("model_events", [])),
                          "model_calls": task.get("model_calls", 0), "usage": task.get("usage", {}),
                          "tool_calls": task.get("external_calls", []),
                          "delivery": {key: delivery.get(key) for key in ("status", "document_url")} if delivery else None})
        return {"items": items, "limit": 60}

    def case_access(authorization):
        rt = current_runtime()
        if not rt.platform_cases:
            raise HTTPException(404, "PLATFORM_CASES_DISABLED")
        scopes = rt.access_scopes(authorization)
        if rt.platform_scope not in scopes:
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        return rt.platform_cases, scopes

    @app.exception_handler(CaseError)
    async def case_error(request, exc):
        return JSONResponse(status_code=404 if str(exc) == "CASE_NOT_FOUND" else 409,
                            content={"detail": str(exc)})

    @app.get("/api/platform/cases")
    def list_cases(authorization: str | None = Header(None)):
        service, scopes = case_access(authorization)
        return service.recent(scopes)

    @app.post("/api/platform/cases", status_code=201)
    def create_case(body: CaseCreate, authorization: str | None = Header(None)):
        service, scopes = case_access(authorization)
        return service.create(body, scopes)

    @app.get("/api/platform/cases/{case_id}")
    def get_case(case_id: str, authorization: str | None = Header(None)):
        service, scopes = case_access(authorization)
        return service.view(case_id, scopes)

    @app.put("/api/platform/cases/{case_id}/stages/{stage}")
    def link_case(case_id: str, stage: Stage, body: StageLink, authorization: str | None = Header(None)):
        service, scopes = case_access(authorization)
        return service.link(case_id, stage, available_task(body.task_id, authorization), scopes)

    @app.post("/api/platform/cases/{case_id}/report")
    def prepare_case_report(case_id: str, authorization: str | None = Header(None)):
        service, scopes = case_access(authorization)
        return service.finalize(case_id, scopes)

    def memory_access(authorization):
        rt = current_runtime()
        if rt.memory is None:
            raise HTTPException(404, "MEMORY_DISABLED")
        actor = rt.memory_auth.resolve(authorization)
        if actor is None:
            raise HTTPException(403, "MEMORY_AUTH_REQUIRED")
        return rt, actor

    @app.exception_handler(MemoryError)
    async def memory_error(request, exc):
        from fastapi.responses import JSONResponse

        code = str(exc)
        status = {"MEMORY_NOT_FOUND": 404, "MEMORY_SOURCE_UNAVAILABLE": 404,
                  "MEMORY_VISIBILITY_DENIED": 403}.get(code, 409)
        return JSONResponse(status_code=status, content={"detail": code})

    def experience_access(authorization):
        rt, actor = memory_access(authorization)
        scopes = [actor.task_scope()]
        if rt.memory_auth.is_operator(actor):
            scopes.extend(s for s in (rt.analytics_scope, rt.analytics_erp_scope, actor.task_scope(rt.erp_scope),
                                      actor.task_scope(rt.sandbox_scope)) if s)
        return rt.memory_flow.experiences, set(scopes)

    @app.get("/api/cache/stats")
    def cache_stats(task_id: str = "", seconds: int = Query(86400, ge=1, le=604800),
                    name: str = "", authorization: str | None = Header(None)):
        rt = current_runtime()
        scopes = list(rt.access_scopes(authorization))
        if not scopes:
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        if task_id:
            available_task(task_id, authorization)
            scopes.append("task:" + task_id)
        return {"enabled": rt.cache.enabled, "rows": rt.cache.stats(scopes, task_id, seconds, name)}

    @app.get("/api/experiences")
    def experiences(authorization: str | None = Header(None)):
        ex, scopes = experience_access(authorization)
        return [item for scope in scopes for item in ex.list(scope)]

    def modify_experience(ident, authorization, decision=None):
        ex, scopes = experience_access(authorization)
        for scope in scopes:
            if any(x["experience_id"] == ident for x in ex.list(scope)):
                return ex.change(scope, ident, decision)
        raise HTTPException(404, "EXPERIENCE_NOT_FOUND")

    @app.patch("/api/experiences/{ident}")
    def review_experience(ident: str, body: Decision, authorization: str | None = Header(None)):
        return modify_experience(ident, authorization, body)

    @app.delete("/api/experiences/{ident}", status_code=204)
    def remove_experience(ident: str, authorization: str | None = Header(None)):
        modify_experience(ident, authorization)

    @app.get("/api/memories")
    def memories(status: MemoryStatus | None = None, kind: MemoryType | None = None,
                 q: str = Query("", max_length=200), limit: int = Query(100, ge=1, le=200),
                 authorization: str | None = Header(None)):
        rt, actor = memory_access(authorization)
        result = rt.memory.list(actor, status=status, kind=kind, query=q, limit=limit)
        return {**result, "project_id": actor.project_id, "user_id": actor.user_id}

    @app.get("/api/memories/{memory_id}")
    def memory_detail(memory_id: str, authorization: str | None = Header(None)):
        rt, actor = memory_access(authorization)
        return rt.memory.get(actor, memory_id)

    @app.patch("/api/memories/{memory_id}")
    def change_memory(memory_id: str, body: MemoryChange, authorization: str | None = Header(None)):
        rt, actor = memory_access(authorization)
        if body.action in {"edit", "approve"}:
            original = rt.memory.get(actor, memory_id)
            task = rt.store.task(original["source_task_id"])
            if not task or task["status"] != "completed" or rt.memory_flow.owner(task) != actor:
                raise HTTPException(409, "MEMORY_SOURCE_TASK_UNAVAILABLE")
        return rt.memory.change(actor, memory_id, body)

    @app.delete("/api/memories/{memory_id}", status_code=204)
    def delete_memory(memory_id: str, authorization: str | None = Header(None)):
        rt, actor = memory_access(authorization)
        rt.memory.delete(actor, memory_id)

    @app.get("/api/tasks/{task_id}/memory")
    def task_memory(task_id: str, authorization: str | None = Header(None)):
        rt, actor = memory_access(authorization)
        task = available_task(task_id, authorization)
        history = task["research"].get("memory", {})
        items = []
        for ident in history.get("recalled", []):
            try:
                item = rt.memory.get(actor, ident)
            except MemoryError:
                continue
            if item["status"] == "approved":
                items.append({**item, "used": ident in history.get("used", [])})
        return {"items": items, "token_upper_bound": history.get("token_upper_bound", 0)}

    def feishu_service(authorization):
        runtime = current_runtime()
        if runtime.feishu is None:
            raise HTTPException(404, "FEISHU_DISABLED")
        if runtime.feishu_scope not in runtime.access_scopes(authorization):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        return runtime.feishu

    @app.exception_handler(FeishuError)
    async def feishu_error(request, exc):
        from fastapi.responses import JSONResponse

        status = {
            "FEISHU_SOURCE_NOT_ALLOWED": 403, "FEISHU_PERMISSION_DENIED": 403,
            "FEISHU_SNAPSHOT_NOT_FOUND": 404, "FEISHU_INVALID_ARGUMENT": 400,
            "FEISHU_CLI_UNAVAILABLE": 503, "FEISHU_TIMEOUT": 504, "FEISHU_REMOTE_FAILURE": 502,
        }.get(exc.code, 409)
        return JSONResponse(status_code=status, content={"detail": exc.code})

    @app.get("/api/feishu")
    def feishu_status(authorization: str | None = Header(None)):
        service = feishu_service(authorization)
        try:
            service.adapter.check()
        except FeishuError as exc:
            return {"mode": service.config.mode, "available": False, "error": exc.code, "sources": []}
        return {"mode": service.config.mode, "available": True, "sources": sorted(service.config.sources)}

    @app.post("/api/feishu/snapshots", status_code=201)
    def feishu_snapshot(body: SourceChoice, authorization: str | None = Header(None)):
        return feishu_service(authorization).snapshot(body.alias)

    @app.get("/api/tasks/{task_id}/delivery")
    def get_delivery(task_id: str, authorization: str | None = Header(None)):
        service = feishu_service(authorization)
        task = available_task(task_id, authorization)
        return {"delivery": service.current(task_id), "agent_plan": task["research"].get("feishu_plan")}

    @app.post("/api/tasks/{task_id}/delivery")
    def prepare_delivery(task_id: str, body: ManualDelivery, authorization: str | None = Header(None)):
        service = feishu_service(authorization)
        return service.prepare(available_task(task_id, authorization), body.title, body.register_base)

    @app.post("/api/tasks/{task_id}/delivery/{action}")
    def change_delivery(task_id: str, action: str, body: DeliveryConfirm, authorization: str | None = Header(None)):
        service = feishu_service(authorization)
        task = available_task(task_id, authorization)
        if action == "cancel":
            return service.cancel(task, body.digest)
        if action in {"confirm", "reconcile"}:
            return service.perform(task, body.digest, reconcile=action == "reconcile")
        raise HTTPException(404, "FEISHU_ACTION_UNKNOWN")

    @app.get("/api/erp/tools")
    def erp_tools(refresh: bool = False, authorization: str | None = Header(None)):
        from .erp_mcp import McpFailure

        runtime = current_runtime()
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
        registry = current_runtime().skills
        if registry is None:
            return {"skills": [], "diagnostics": [], "changes": []}
        if refresh:
            registry.refresh()
        return {"skills": registry.catalog(), "diagnostics": registry.diagnostics, "changes": registry.changes}

    @app.post("/api/sandbox/uploads", status_code=201)
    def upload_table(body: FileUpload, authorization: str | None = Header(None)):
        runtime = current_runtime()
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
        runtime = current_runtime()
        if (runtime.sandbox is None or task["status"] != "completed"
                or artifact not in task["research"].get("sandbox", {}).get("files", [])):
            raise HTTPException(404, "SANDBOX_ARTIFACT_UNAVAILABLE")
        try:
            path = runtime.sandbox.asset(task_id, artifact)
        except ValueError:
            raise HTTPException(404, "SANDBOX_ARTIFACT_UNAVAILABLE") from None
        return FileResponse(path, media_type="image/png" if artifact == "chart.png" else "application/json",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def analytics_access(authorization):
        runtime = current_runtime()
        if runtime.analytics is None:
            raise HTTPException(404, "ANALYTICS_DISABLED")
        if runtime.analytics_scope not in runtime.access_scopes(authorization):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        return runtime.analytics

    @app.exception_handler(AnalyticsError)
    async def analytics_error(request, exc):
        code = str(exc)
        status = 404 if code.endswith(("NOT_FOUND", "DISABLED")) else 409
        return JSONResponse(status_code=status, content={"detail": code})

    def bounded_analytics(operation):
        from .sandbox_runner import SandboxError

        try:
            return operation()
        except SandboxError as exc:
            raise HTTPException(422, str(exc)) from None
        except (OSError, ValueError) as exc:
            if isinstance(exc, AnalyticsError):
                raise
            raise HTTPException(422, "ANALYTICS_FILE_PROCESSING_FAILED") from None

    @app.post("/api/analytics/uploads", status_code=201)
    def analytics_upload(body: FileUpload, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        return bounded_analytics(lambda: service.upload(body))

    @app.get("/api/analytics/uploads/{file_id}")
    def analytics_dataset(file_id: str, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        return bounded_analytics(lambda: service.dataset(file_id))

    @app.post("/api/analytics/cleaning")
    def analytics_clean_prepare(body: CleaningRequest, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        return bounded_analytics(lambda: service.prepare_clean(body))

    @app.post("/api/analytics/cleaning/{cleaning_id}/confirm")
    def analytics_clean_confirm(cleaning_id: str, body: AnalyticsApproval, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        return bounded_analytics(lambda: service.confirm_clean(cleaning_id, body))

    @app.get("/api/analytics/cleaning/{cleaning_id}/export")
    def analytics_clean_export(cleaning_id: str, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        if service.cleaning(cleaning_id)["status"] != "completed":
            raise HTTPException(409, "ANALYTICS_CLEANING_NOT_COMPLETED")
        path = bounded_analytics(lambda: service.runner.copilot_asset(cleaning_id, "export.csv"))
        return FileResponse(path, media_type="text/csv", filename="cleaned-redacted.csv",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def enforce_model(request, provider):
        if accounts and request.state.identity["role"] != "ADMIN" and provider != "ollama":
            if not registry and provider == "deepseek" and provider not in current_runtime().profiles:
                raise HTTPException(409, "MODEL_UNAVAILABLE")
            raise HTTPException(403, "MODEL_FORBIDDEN")

    @app.post("/api/tasks/{task_id}/analytics/confirm", status_code=202)
    def analytics_confirm(task_id: str, request: Request, body: AnalyticsApproval, background_tasks: BackgroundTasks,
                          authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        task = available_task(task_id, authorization)
        if accounts:
            enforce_model(request, task["research"].get("model", {}).get("provider", current_runtime().settings.model_backend))
        bound = registry.restore(current_runtime(),request.state.identity,task) if registry else None
        service.approve(task, body)
        if task["status"] == "interrupted":
            background_tasks.add_task(execute, task_id, bound)
        return {"task_id": task_id, "status": task["status"]}

    @app.get("/api/tasks/{task_id}/analytics/artifacts/{ordinal}")
    def analytics_chart(task_id: str, ordinal: int, authorization: str | None = Header(None)):
        service = analytics_access(authorization)
        task = available_task(task_id, authorization)
        result = task["research"].get("analytics", {}).get("results", {}).get(str(ordinal), {})
        if task["status"] != "completed" or not result.get("result", {}).get("chart"):
            raise HTTPException(404, "ANALYTICS_CHART_UNAVAILABLE")
        path = bounded_analytics(lambda: service.runner.copilot_asset(result["artifact"], "chart.png"))
        return FileResponse(path, media_type="image/png",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    def attachment_runtime():
        runtime = current_runtime()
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

    def submit_task(body, request, background_tasks, authorization):
        try:
            runtime = current_runtime()
            if accounts and not registry:
                enforce_model(request, body.provider or runtime.settings.model_backend)
            bound = None
            if registry:
                runtime = bound = registry.bind(runtime,request.state.identity,body.provider,body.model_ref)
            elif body.provider:
                if body.provider not in getattr(runtime, "profiles", {}):
                    raise HTTPException(409, "MODEL_UNAVAILABLE")
                if body.provider == "deepseek" and not runtime.operator.lets_in(authorization):
                    raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
                runtime = runtime.profiles[body.provider]
            task_id = (runtime.create_task(body, authorization) if authorization or body.options and body.options.use_erp
                       else runtime.create_task(body))
        except PermissionError as exc:
            raise HTTPException(403, "MEMORY_AUTH_REQUIRED" if str(exc) == "MEMORY_AUTH_REQUIRED"
                                else "OPERATOR_AUTH_REQUIRED") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        background_tasks.add_task(execute, task_id, bound)
        return task_id

    @app.post("/api/tasks", status_code=202)
    def create(body: CreateTask, request: Request, background_tasks: BackgroundTasks, authorization: str | None = Header(None)):
        task_id = submit_task(body, request, background_tasks, authorization)
        return {"task_id": task_id, "status": "pending"}

    if accounts:
        from .chat_api import install as install_chat
        install_chat(app, current_runtime, registry, execute, submit_task)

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
        result = current_runtime().store.cancel_task(task_id)
        if result == "missing":
            raise HTTPException(404, "TASK_NOT_FOUND")
        if result == "finished":
            raise HTTPException(409, "TASK_ALREADY_FINISHED")
        return {"task_id": task_id, "status": result}

    @app.post("/api/tasks/{task_id}/resume", status_code=202)
    def resume(task_id: str, request: Request, background_tasks: BackgroundTasks, authorization: str | None = Header(None)):
        task = available_task(task_id, authorization)
        if task["status"] == "completed":
            raise HTTPException(status_code=409, detail="TASK_ALREADY_COMPLETED")
        if task["status"] == "cancelled":
            raise HTTPException(status_code=409, detail="TASK_CANCELLED")
        runtime = current_runtime()
        if task["research"].get("model",{}).get("provider")=="retail":
            from .retail_graph import view
            if not runtime.retail:
                raise HTTPException(409, "RETAIL_DATA_UNAVAILABLE")
            if not runtime.is_active(task_id):
                background_tasks.add_task(execute,task_id,view(runtime))
            return {"task_id":task_id,"status":"resume_requested"}
        try:
            bound = registry.restore(runtime,request.state.identity,task) if registry else None
            settings = bound.settings if bound else (runtime.task_runtime(task).settings if hasattr(runtime, "task_runtime") else runtime.settings)
        except ValueError:
            raise HTTPException(409, "PINNED_MODEL_UNAVAILABLE") from None
        options = task.get("options") or {}
        if accounts:
            enforce_model(request, settings.model_backend)
        if (settings.workbench_mode and settings.model_backend in {"deepseek","openai"} and not options.get("cloud_consent")
                and not any(options.get(name) for name in ("analysis_file", "analytics_file", "analytics_erp"))):
            raise HTTPException(status_code=409, detail="CLOUD_CONSENT_REQUIRED")
        if task.get("mode") != "multi" or not current_runtime().is_active(task_id):
            background_tasks.add_task(execute, task_id, bound)
        return {"task_id": task_id, "status": "resume_requested"}

    return app


app = create_app()
