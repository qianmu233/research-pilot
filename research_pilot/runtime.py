"""Single-worker demonstrator with SQLite tasks and LangGraph checkpoints."""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import uuid
from collections import Counter
from pathlib import Path

from .config import Settings
from .erp_mcp import ErpConfig, ErpMcp, Operator
from .model import LangChainOpenAIResearchModel, MockResearchModel
from .retrieval import CorpusSearch, LocalSearch, NoExternalSearch, SearchTools, TavilySearch
from .schema import CreateTask, FileUpload, IngestText, ResearchOptions
from .store import LocalStore, TaskCancelled, now_iso


class ResearchRuntime:
    def __init__(self, settings: Settings, *, model=None, interrupt_before=None,
                 multi_interrupt_before=None):
        settings.validate()
        self.settings = settings
        erp = ErpConfig.from_env()
        sandbox_enabled = os.getenv("RESEARCH_SANDBOX_ENABLED") == "1"
        self.operator = Operator(os.getenv("RESEARCH_OPERATOR_TOKEN", ""))
        if (erp or sandbox_enabled) and (
            len(self.operator.key) < 24 or not self.operator.key.isascii() or not settings.workbench_mode
        ):
            raise ValueError("EXTERNAL_TOOLS_REQUIRE_WORKBENCH_AND_OPERATOR_TOKEN")
        self.erp = ErpMcp(erp) if erp else None
        self.erp_scope = self.operator.scope("erp:" + erp.identity) if erp else None
        self.skills = None
        if os.getenv("RESEARCH_SKILLS_ENABLED") == "1":
            from .skill_registry import SkillRegistry

            root = Path(os.getenv("RESEARCH_SKILLS_DIR", str(Path(__file__).with_name("skills"))))
            disabled = [item.strip() for item in os.getenv("RESEARCH_DISABLED_SKILLS", "").split(",") if item.strip()]
            self.skills = SkillRegistry(root, disabled)
        self.skill_preload = os.getenv("RESEARCH_SKILL_CONTEXT") == "preload"
        self.sandbox = None
        self.share_sandbox_plan = os.getenv("RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN") == "1"
        if sandbox_enabled:
            if self.skills is None:
                raise ValueError("SANDBOX_REQUIRES_SKILLS")
            from .sandbox_runner import SandboxRunner

            self.sandbox = SandboxRunner(settings.data_dir / "sandbox")
        self.sandbox_scope = self.operator.scope("sandbox:local-input-v1") if self.sandbox else None
        self.store = LocalStore(settings.data_dir / "tasks.sqlite3")
        os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
        from langgraph.checkpoint.sqlite import SqliteSaver

        from .workflow import build_graph
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(settings.data_dir / "checkpoints.sqlite3"),
                               check_same_thread=False)
        self.checkpoint_conn = conn
        self.checkpointer = SqliteSaver(conn)
        if model is None:
            if settings.model_backend == "ollama":
                from .local_llm import LocalStructuredModel, verify_local_model
                model = LocalStructuredModel(settings)
                model.identity = {**verify_local_model(settings), "provider": "ollama",
                                  "base_url": settings.model_base_url.rstrip("/")}
            elif settings.model_backend == "deepseek":
                from .deepseek import DeepSeekStructuredModel
                model = DeepSeekStructuredModel(settings)
            else:
                model = MockResearchModel() if settings.model_backend == "mock" else \
                    LangChainOpenAIResearchModel(settings.model_name, settings.model_api_key,
                                                 settings.model_base_url)
        self.model_identity = dict(getattr(model, "identity", {}))
        if settings.evidence_quality:
            self.model_identity["evidence_profile"] = "v2"
            model.identity = self.model_identity
        external = NoExternalSearch() if settings.search_backend == "none" else \
            TavilySearch(settings.tavily_api_key)
        self.local = LocalSearch(self.store)
        if settings.retrieval_backend != "lexical":
            from .vector import PgVectorSearch, create_embedding
            self.local = PgVectorSearch(settings.postgres_dsn,
                                        create_embedding(settings.embedding_cache_dir, settings.embedding_model,
                                                         query_instruction=settings.embedding_query_instruction),
                                        settings.vector_collection, settings.vector_min_score)
        from .multi_workflow import build_multi_graph
        from .research_agent import ResearchIO

        self.multi_io = ResearchIO(settings.multi_max_concurrency)
        self.corpus = None
        search = self.local
        if settings.corpus_enabled:
            from .corpus import CorpusIndex

            self.corpus = CorpusIndex(self.store)
            mode = {"lexical": "keyword", "pgvector": "vector", "hybrid": "hybrid"}[
                settings.retrieval_backend]
            if mode == "hybrid" and settings.corpus_rerank:
                mode = "rerank"
            vector = self.local if settings.retrieval_backend != "lexical" else None
            search = CorpusSearch(self.corpus, vector, mode, target_project=settings.corpus_targeting,
                                  attachments=self.local)
        self.search = search
        self.graph = build_graph(
            model, SearchTools(search, external, settings.retrieval_top_k), settings, self.checkpointer,
            interrupt_before=interrupt_before, model_budget=self.store, io=self.multi_io,
        )
        self.multi_graph = build_multi_graph(
            model, SearchTools(search, external, settings.retrieval_top_k),
            self.checkpointer, self.store, self.multi_io, multi_interrupt_before,
            erp=self.erp, share_erp=os.getenv("RESEARCH_ERP_SHARE_PUBLIC_RESULTS") == "1",
            sandbox=self.sandbox, share_sandbox_plan=self.share_sandbox_plan,
        )
        self.lock = threading.Lock()  # Protect the active-task set within one process.
        self.file_lock = threading.Lock()
        self.active: set[str] = set()

    def _on_step(self, name: str, state: dict) -> None:
        self.store.patch_task(state["task_id"], phase=name, trace=state.get("trace", []),
                              sources=state.get("sources", []),
                              tool_errors=state.get("tool_errors", []),
                              evidence_status=state.get("evidence_status", "unassessed"),
                              research=state.get("research", {}))

    def access_scopes(self, authorization):
        if not self.operator.lets_in(authorization):
            return ()
        return tuple(scope for scope in (self.erp_scope, self.sandbox_scope) if scope)

    def create_task(self, data: CreateTask, authorization=None) -> str:
        data, skill = self.select_skill(data)
        access_scope = None
        if data.options and data.options.analysis_file:
            if self.sandbox_scope not in self.access_scopes(authorization):
                raise PermissionError("OPERATOR_AUTH_REQUIRED")
            self.sandbox.file(data.options.analysis_file)
            if data.options.analysis_model_plan and (
                not self.share_sandbox_plan or not data.options.cloud_consent
                or self.settings.model_backend not in {"deepseek", "ollama"}
            ):
                raise ValueError("SANDBOX_MODEL_PLANNING_NOT_AUTHORIZED")
            access_scope = self.sandbox_scope
        if data.options and data.options.use_erp:
            if not self.erp:
                raise ValueError("ERP_MCP_DISABLED")
            if self.erp_scope not in self.access_scopes(authorization):
                raise PermissionError("OPERATOR_AUTH_REQUIRED")
            access_scope = self.erp_scope
        if data.options is not None or (self.settings.workbench_mode and self.settings.model_backend == "deepseek"):
            if not self.settings.workbench_mode:
                raise ValueError("WORKBENCH_OPTIONS_DISABLED")
            options = data.options.model_copy() if data.options else ResearchOptions()
            if (self.settings.model_backend == "deepseek" and not options.cloud_consent
                    and not options.analysis_file):
                raise ValueError("CLOUD_CONSENT_REQUIRED")
            with self.file_lock:
                allowed = {item["document_id"] for item in self.list_documents(5000)}
                allowed.update(item["document_id"] for item in self.store.list_files()
                               if item["status"] == "ready" and not item.get("archived"))
                if any(not re.fullmatch(r"[0-9a-f]{32}", key) or key not in allowed
                       for key in options.document_ids):
                    raise ValueError("SELECTED_DOCUMENT_UNAVAILABLE")
                ceilings = {"model_calls": self.settings.max_model_calls, "top_k": self.settings.retrieval_top_k,
                            "rounds": self.settings.max_rounds, "supplements": self.settings.max_supplement_rounds}
                for name, ceiling in ceilings.items():
                    value = getattr(options, name)
                    if value is None:
                        setattr(options, name, ceiling)
                    elif value > ceiling:
                        raise ValueError("WORKBENCH_LIMIT_EXCEEDED")
                options.document_ids = list(dict.fromkeys(options.document_ids))
                if options.fixed_plan:
                    if len(options.fixed_plan) > self.settings.multi_max_subtasks:
                        raise ValueError("FIXED_PLAN_SUBTASK_LIMIT")
                    options.supplements = 0
                if options.strategy in {"generic_fixed", "controlled"} and not self.settings.evidence_quality:
                    raise ValueError("CONTROLLED_RESEARCH_REQUIRES_EVIDENCE_QUALITY")
                if options.strategy == "generic_fixed":
                    options.supplements = 0
                data = data.model_copy(update={"options": options})
                return self._persist_task(data, access_scope, skill)
        return self._persist_task(data, access_scope, skill)

    def select_skill(self, data):
        requested = (data.options.skill if data.options else None) or "auto"
        if data.options and data.options.analysis_file and requested == "auto":
            requested = "data-analysis"
        if not self.skills:
            if requested != "auto" or data.options and (data.options.analysis_plan or data.options.analysis_model_plan):
                raise ValueError("SKILLS_DISABLED")
            return data, None
        text = data.question + "\n" + data.scope
        name, route = self.skills.select(text, requested)
        if not name:
            if data.options and (data.options.analysis_file or data.options.analysis_plan or data.options.analysis_model_plan):
                raise ValueError("SANDBOX_SKILL_REQUIRED")
            return data, {"route": route, "name": None}
        selected = self.skills.context(name, text, route, preload=self.skill_preload)
        capability = selected["capability"]
        options = data.options or ResearchOptions()
        if capability != "sandbox" and (options.analysis_file or options.analysis_plan or options.analysis_model_plan):
            raise ValueError("SANDBOX_SKILL_REQUIRED")
        if capability == "erp":
            options = (data.options or ResearchOptions()).model_copy(update={"use_erp": True})
            if options.fixed_plan:
                raise ValueError("ERP_SKILL_CANNOT_USE_FIXED_PLAN")
            data = data.model_copy(update={"options": options, "mode": "multi"})
        if capability == "sandbox":
            if not self.sandbox:
                raise ValueError("SANDBOX_DISABLED")
            if not options.analysis_file:
                raise ValueError("SANDBOX_FILE_REQUIRED")
            if options.use_erp or options.fixed_plan or options.document_ids or options.erp_with_documents:
                raise ValueError("SANDBOX_INCOMPATIBLE_OPTIONS")
            if options.analysis_plan is not None and options.analysis_model_plan:
                raise ValueError("SANDBOX_SELECT_ONE_PLAN_MODE")
            data = data.model_copy(update={"options": options, "mode": "multi"})
        return data, selected

    def _persist_task(self, data: CreateTask, access_scope=None, skill=None) -> str:
        research = {"model": self.model_identity} if self.model_identity else {}
        if skill is not None:
            research["skill"] = skill
        return self.store.create_task(data, access_scope, research)

    def get_task(self, task_id: str) -> dict | None:
        task = self.store.task(task_id)
        if task:
            task["external_calls"] = self.store.external_events(task_id)
            cap = (task.get("options") or {}).get("model_calls") or self.settings.max_model_calls
            task["budget"] = {"max_model_calls": cap, "remaining_model_calls": max(0, cap - task["model_calls"]),
                              "task_timeout_seconds": self.settings.task_timeout_seconds}
            events = task["model_events"]
            known = [event for event in events if isinstance(event.get("input_tokens"), int)
                     and isinstance(event.get("output_tokens"), int)]
            task["usage"] = {"known_calls": len(known), "unknown_calls": len(events) - len(known),
                             "input_tokens": sum(event["input_tokens"] for event in known) if known else None,
                             "output_tokens": sum(event["output_tokens"] for event in known) if known else None,
                             "estimated_usd_upper": None}
            if known and (self.settings.model_backend == "deepseek" or
                          task["research"].get("model", {}).get("provider") == "deepseek"):
                # Provider peak rates, USD per million. Unknown cache reads are treated as misses.
                amounts = []
                for event in known:
                    hits = event.get("cache_read_input_tokens")
                    inputs = event["input_tokens"]
                    hits = min(inputs, hits) if isinstance(hits, int) and hits > 0 else 0
                    amounts.append(hits * .006 + (inputs - hits) * .30 + event["output_tokens"] * 1.20)
                task["usage"].update(estimated_usd_upper=round(sum(amounts) / 1_000_000, 8),
                                     pricing="peak_usd_known_calls")
        if task and task["mode"] == "multi":
            subtasks = self.store.subtasks(task_id)
            calls = Counter(event.get("subtask_id") for event in task["model_events"])
            evidence = {(source["locator"], source["excerpt"]) for child in subtasks
                        for source in child["sources"]}
            task["progress"] = {
                "phase": task["phase"], "subtask_count": len(subtasks),
                "completed_subtask_count": sum(child["status"] == "completed" for child in subtasks),
                "settled_subtask_count": sum(child["status"] in {"completed", "insufficient",
                                                                "failed", "timed_out"} for child in subtasks),
                "evidence_count": len(evidence),
                "report_source_count": len(task["sources"]), "model_calls": task["model_calls"],
                "supplemented_subtask_count": sum(child["generation"] > 0 for child in subtasks),
                "report_status": (
                    "completed" if task["status"] == "completed" else
                    "failed" if task["status"] in {"failed", "timed_out", "cancelled"} else "pending"
                ),
                "quality": task["research"].get("quality"),
                "subtasks": [{**child, "subtask_id": child["id"],
                              "model_calls": calls[child["id"]],
                              "retrieval_rounds": len(child["rounds"])} for child in subtasks],
            }
        return task

    def is_active(self, task_id: str) -> bool:
        with self.lock:
            return task_id in self.active

    def ingest_text(self, data: IngestText) -> tuple[str, int]:
        if self.settings.retrieval_backend != "lexical":
            return self.local.ingest_text(data)
        return self.store.ingest_text(data)

    def list_documents(self, limit: int) -> list[dict]:
        if self.corpus is not None:
            return self.corpus.documents(limit)
        index = self.local if self.settings.retrieval_backend != "lexical" else self.store
        if not self.settings.workbench_mode:
            return index.list_documents(limit)
        files = {item["document_id"] for item in self.store.list_files()}
        return [item for item in index.list_documents(limit + 500)
                if item["document_id"] not in files][:limit]

    def upload_file(self, data: FileUpload) -> dict:
        from .files import attachment, extract

        metadata, content = attachment(data)
        with self.file_lock:
            previous = self.store.file_by_hash(metadata["sha256"])
            if previous:
                if previous.get("archived"):
                    previous["archived"] = False
                    self.store.save_file(previous)
                return previous | {"duplicate": True}
            if len(self.store.list_files()) >= 200:
                raise ValueError("FILE_LIBRARY_LIMIT")
            metadata.update(document_id=uuid.uuid4().hex, uploaded_at=now_iso(),
                            status="processing", chunks=0, archived=False)
            self.store.save_file(metadata)
        try:
            sections, preview, pages = extract(metadata, content)
            index = self.local if self.settings.retrieval_backend != "lexical" else self.store
            metadata.update(chunks=index.ingest_sections(metadata["document_id"], sections),
                            preview=preview, pages=pages, status="ready")
        except Exception as exc:  # noqa: BLE001 -- no document content or provider exceptions in API errors
            code = str(exc) if isinstance(exc, ValueError) else ""
            metadata.update(status="failed", error=code if re.fullmatch(r"[A-Z0-9_]{3,70}", code)
                            else "ATTACHMENT_INDEX_FAILED")
        with self.file_lock:
            self.store.save_file(metadata)
        return metadata

    def archive_file(self, document_id: str) -> None:
        with self.file_lock:
            item = next((file for file in self.store.list_files() if file["document_id"] == document_id), None)
            if not item or item["status"] == "processing":
                raise ValueError("SELECTED_DOCUMENT_UNAVAILABLE")
            # Keep immutable evidence for already submitted tasks and checkpoint resumes.
            self.store.save_file(item | {"archived": True})

    def run_task(self, task_id: str) -> None:
        # BackgroundTasks uses worker threads; suppress duplicate execution of the same task.
        with self.lock:
            if task_id in self.active:
                return
            self.active.add(task_id)
        current = {}
        graph = self.graph
        try:
            current = self.store.task(task_id)
            if not current or current["status"] in {"completed", "cancelled"}:
                return
            if current["access_scope"] and current["access_scope"] not in (self.erp_scope, self.sandbox_scope):
                return
            self.store.patch_task(task_id, status="running", phase="starting", error_code=None)
            self.store.check_cancelled(task_id)
            multi = current["mode"] == "multi"
            graph = self.multi_graph if multi else self.graph
            config = {"configurable": {"thread_id": task_id}, "recursion_limit": 40 if multi else 20}
            snapshot = graph.get_state(config)
            saved = snapshot.values.get("research", current.get("research", {})).get("model", {})
            if saved:
                # Legacy pinned Qwen tasks had no explicit provider/endpoint fields.
                provider = saved.get("provider", "ollama" if saved.get("manifest_sha256") else None)
                if (provider != self.model_identity.get("provider") or
                        saved.get("model") != self.model_identity.get("model") or
                        saved.get("base_url", self.model_identity.get("base_url")) !=
                        self.model_identity.get("base_url") or
                        saved.get("manifest_sha256") != self.model_identity.get("manifest_sha256") or
                        saved.get("evidence_profile") != self.model_identity.get("evidence_profile")):
                    from .local_llm import ProviderFailure
                    raise ProviderFailure("MODEL_IDENTITY_MISMATCH")
            elif snapshot.values and self.model_identity.get("provider") == "deepseek":
                from .local_llm import ProviderFailure
                raise ProviderFailure("MODEL_IDENTITY_MISSING")
            graph_input = None if snapshot.values else {
                "task_id": task_id, "question": current["question"], "scope": current["scope"],
                "research": current.get("research", {})}
            if graph_input is not None and current.get("options") and not multi:
                from .store import model_reservation

                graph_input["limits"] = {**current["options"], "reservation": model_reservation(self.settings)}
            if multi:
                from langgraph.types import Command

                from .multi_workflow import execution_limits

                self.store.start_budget(task_id)
                limits = snapshot.values.get("limits") or execution_limits(self.settings)
                if graph_input is not None and current.get("options"):
                    options = current["options"]
                    limits.update(max_model_calls=options["model_calls"], max_rounds=options["rounds"],
                                  max_supplement_rounds=options["supplements"])
                    if options.get("fixed_plan"):
                        graph_input["fixed_plan"] = options["fixed_plan"]
                    if options.get("strategy") in {"generic_fixed", "controlled"}:
                        limits["planning_strategy"] = options["strategy"]
                    if options.get("use_erp"):
                        limits["use_erp"] = True
                        limits["erp_with_documents"] = options.get("erp_with_documents", False)
                    for key in ("analysis_file", "analysis_plan", "analysis_model_plan"):
                        if options.get(key):
                            limits[key] = options[key]
                config["max_concurrency"] = limits["multi_max_concurrency"]
                if graph_input is not None:
                    graph_input["limits"] = limits
                elif any(task.interrupts for task in snapshot.tasks):
                    graph_input = Command(resume=True)
            if not snapshot.values or snapshot.next:
                # Stream only from the runtime thread. Timed-out node threads never update tasks.
                for state in graph.stream(graph_input, config, stream_mode="values",
                                          durability="sync"):
                    self.store.check_cancelled(task_id)
                    trace = state.get("trace", [])
                    phase = trace[-1].split(":")[0] if trace else "starting"
                    self._on_step(phase, state)
            snapshot = graph.get_state(config)
            result = snapshot.values
            if snapshot.next:
                awaiting_retry = multi and any(task.interrupts for task in snapshot.tasks)
                self.store.patch_task(task_id, status="interrupted",
                                      phase="waiting_for_retry" if awaiting_retry else "interrupted")
                return
            if result.get("report_status") == "completed":
                self.store.patch_task(task_id, status="completed", phase="complete",
                                      report=result["report"], sources=result.get("sources", []),
                                      trace=result.get("trace", []), error_code=None,
                                      tool_errors=result.get("tool_errors", []),
                                      evidence_status=result.get("evidence_status", "unassessed"),
                                      research=result.get("research", {}))
            else:
                self.store.patch_task(task_id, status="failed", phase="validation",
                                      error_code=result.get("research", {}).get("sandbox", {}).get("code")
                                      or "REPORT_CITATION_INVALID",
                                      sources=result.get("sources", []),
                                      trace=result.get("trace", []),
                                      tool_errors=result.get("tool_errors", []),
                                      research=result.get("research", {}))
        except TaskCancelled:
            return
        except Exception as exc:  # noqa: BLE001 -- worker boundary stores safe classifications only
            # Do not persist a raw exception, which might contain keys / prompts.
            fields = {}
            try:
                stable = graph.get_state({"configurable": {"thread_id": task_id}}).values
                fields = {"sources": stable.get("sources", []), "trace": stable.get("trace", []),
                          "tool_errors": stable.get("tool_errors", []),
                          "evidence_status": stable.get("evidence_status", "unassessed"),
                          "research": stable.get("research", current.get("research", {}))}
            except Exception:  # noqa: BLE001 -- preserve the original safe failure classification
                fields = {}  # Keep the last published state if the checkpoint cannot be read.
            from httpx import TimeoutException
            from openai import APITimeoutError
            timed_out = isinstance(exc, (TimeoutError, APITimeoutError, TimeoutException))
            from .local_llm import ProviderFailure
            if isinstance(exc, ProviderFailure):
                timed_out = exc.code == "MODEL_TIMEOUT"
            self.store.patch_task(task_id, status="timed_out" if timed_out else "failed",
                                  phase="timeout" if timed_out else "error",
                                  error_code=(exc.code if isinstance(exc, ProviderFailure) else
                                              "WORKFLOW_STEP_TIMEOUT" if timed_out else
                                              f"WORKFLOW_FAILURE_{type(exc).__name__}"), **fields)
        finally:
            with self.lock:
                self.active.discard(task_id)

    def close(self) -> None:
        self.multi_io.close()
        if self.settings.retrieval_backend != "lexical":
            self.local.close()
        self.store.close()
        self.checkpoint_conn.close()
