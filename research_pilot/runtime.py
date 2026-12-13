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
                 multi_interrupt_before=None, public_runtime=None):
        settings.validate()
        from .cache_manager import CacheManager
        self.cache = CacheManager()
        self.settings = settings
        self.instance = os.getenv("RESEARCH_INSTANCE")
        erp = None if public_runtime else ErpConfig.from_env()
        sandbox_enabled = os.getenv("RESEARCH_SANDBOX_ENABLED") == "1"
        self.operator = Operator(os.getenv("RESEARCH_OPERATOR_TOKEN", ""))
        if public_runtime:
            self.operator = Operator(public_runtime.operator.scope("member:" + settings.data_dir.name))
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
        self.platform_cases = self.platform_scope = None
        if os.getenv("RESEARCH_PLATFORM_ENABLED") == "1":
            from .platform_case import PlatformCases

            if len(self.operator.key) < 24 or not self.operator.key.isascii() or not settings.workbench_mode:
                raise ValueError("PLATFORM_REQUIRES_WORKBENCH_AND_OPERATOR_TOKEN")
            self.platform_scope = self.operator.scope("platform-cases:v1")
            self.platform_cases = PlatformCases(self.store, self.platform_scope, self.check_case_snapshots)
        self.analytics = self.analytics_scope = self.analytics_erp_scope = None
        if os.getenv("RESEARCH_ANALYTICS_ENABLED") == "1":
            from .analytics_service import AnalyticsService

            if not (self.sandbox or self.erp):
                raise ValueError("ANALYTICS_REQUIRES_SANDBOX_OR_ERP")
            self.analytics_scope = self.operator.scope("analytics:v1")
            if erp:
                self.analytics_erp_scope = self.operator.scope("analytics-erp:" + erp.identity)
            self.analytics = AnalyticsService(self.store, self.sandbox, self.analytics_scope, self.erp)
        from .feishu import FeishuAdapter, FeishuConfig, MockFeishu
        from .feishu_delivery import DeliveryService

        feishu = None if public_runtime else FeishuConfig.from_env()
        self.feishu = None
        self.feishu_scope = None
        if feishu:
            if len(self.operator.key) < 24 or not self.operator.key.isascii() or not settings.workbench_mode:
                raise ValueError("FEISHU_REQUIRES_WORKBENCH_AND_OPERATOR_TOKEN")
            self.feishu = DeliveryService(self.store, feishu, MockFeishu() if feishu.mode == "mock" else FeishuAdapter(feishu))
            self.feishu_scope = self.operator.scope("feishu:" + feishu.identity + (self.erp_scope or ""))
        os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")
        from langgraph.checkpoint.sqlite import SqliteSaver

        settings.data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(settings.data_dir / "checkpoints.sqlite3"),
                               check_same_thread=False)
        self.checkpoint_conn = conn
        self.checkpointer = SqliteSaver(conn)
        if model is None:
            if settings.model_backend == "ollama":
                from .local_llm import LocalStructuredModel, verify_local_model
                model = LocalStructuredModel(settings)
                pin = {} if os.getenv("RESEARCH_LOCAL_FIRST")=="1" else verify_local_model(settings)
                model.identity = {**pin, "provider": "ollama",
                                  "base_url": settings.model_base_url.rstrip("/")}
            elif settings.model_backend == "deepseek":
                from .deepseek import DeepSeekStructuredModel
                model = DeepSeekStructuredModel(settings)
            else:
                model = MockResearchModel() if settings.model_backend == "mock" else \
                    LangChainOpenAIResearchModel(settings.model_name, settings.model_api_key,
                                                 settings.model_base_url)
        from .retail import Retail
        snapshot = Path(os.getenv("RESEARCH_RETAIL_SNAPSHOT", "data/retail-uci.sqlite3"))
        self.retail = Retail(snapshot) if snapshot.is_file() else None
        self.retail_skills = None
        self.retail_knowledge = None
        self.owns_retail_knowledge = not public_runtime
        if self.retail:
            from .skill_registry import SkillRegistry
            self.retail_skills = SkillRegistry(Path(__file__).with_name("retail_skills"))
            from .retail_knowledge import open_knowledge
            self.retail_knowledge = public_runtime.retail_knowledge if public_runtime else open_knowledge(settings.data_dir)
        self.model_identity = dict(getattr(model, "identity", {}))
        self.model = model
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
        self.memory = self.memory_auth = self.memory_flow = None
        memory_path = settings.data_dir / "memory.sqlite3"
        identities = "" if public_runtime else os.getenv("RESEARCH_MEMORY_IDENTITIES", "")
        existing_identity = bool(identities or len(self.operator.key) >= 24 and self.operator.key.isascii())
        if settings.memory_enabled or (memory_path.is_file() and existing_identity):
            from .memory import MemoryAuth

            self.memory_auth = MemoryAuth(self.operator, identities)
        if settings.memory_enabled:
            from .memory import MemoryService
            from .memory_flow import MemoryFlow

            embedding = None
            if settings.memory_backend == "bge":
                from .vector import create_embedding

                embedding = getattr(self.local, "embedding", None) or create_embedding(
                    settings.embedding_cache_dir, settings.embedding_model,
                    query_instruction=settings.embedding_query_instruction)
            self.memory = MemoryService(memory_path, embedding=embedding)
            self.memory_flow = MemoryFlow(settings, self.store, self.memory, self.memory_auth, self.feishu)
            self.memory.source_access = self.memory_flow.source_access
        from .research_agent import ResearchIO

        self.multi_io = ResearchIO(settings.multi_max_concurrency)
        self.corpus = None
        search = self.local
        if settings.corpus_enabled:
            from .corpus import CorpusIndex

            self.corpus = public_runtime.corpus if public_runtime else CorpusIndex(self.store)
            mode = {"lexical": "keyword", "pgvector": "vector", "hybrid": "hybrid"}[
                settings.retrieval_backend]
            if mode == "hybrid" and settings.corpus_rerank:
                mode = "rerank"
            vector = self.local if settings.retrieval_backend != "lexical" else None
            if public_runtime:
                # CorpusSearch constrains vectors to public document IDs. Private attachments stay local.
                vector, mode = public_runtime.search.vector, public_runtime.search.mode
            search = CorpusSearch(self.corpus, vector, mode, target_project=settings.corpus_targeting,
                                  attachments=self.local)
        self.search = search
        tools = SearchTools(search, external, settings.retrieval_top_k, snapshots=self.feishu)
        tools.cache, tools.store = self.cache, self.store
        if self.analytics:
            self.analytics.cache = self.cache
        self._tools = tools
        self._bind_graphs(interrupt_before, multi_interrupt_before)
        self.profiles = {settings.model_backend: self}
        self.default_provider = settings.model_backend
        self.lock = threading.Lock()  # Protect the active-task set within one process.
        self.file_lock = threading.Lock()
        self.active: set[str] = set()

        if self.platform_scope and os.getenv("RESEARCH_MODEL_SWITCH") == "1":
            self._configure_profiles(public_runtime)
        # Role checks for isolated administrators and users are enforced at task submission.
        if public_runtime and os.getenv("RESEARCH_ACCOUNTS") != "1":
            self.profiles.pop("mock", None)

    def _bind_graphs(self, interrupt_before=None, multi_interrupt_before=None):
        from .workflow import build_graph
        from .multi_workflow import build_multi_graph
        model, tools, settings = self.model, self._tools, self.settings
        self.graph = build_graph(
            model, tools, settings, self.checkpointer,
            interrupt_before=interrupt_before, model_budget=self.store, io=self.multi_io,
            memory=self.memory_flow,
        )
        self.multi_graph = build_multi_graph(
            model, tools,
            self.checkpointer, self.store, self.multi_io, multi_interrupt_before,
            erp=self.erp, share_erp=os.getenv("RESEARCH_ERP_SHARE_PUBLIC_RESULTS") == "1",
            sandbox=self.sandbox, share_sandbox_plan=self.share_sandbox_plan,
            memory=self.memory_flow, analytics=self.analytics, retail=self.retail,
            retail_knowledge=self.retail_knowledge,
        )

    def bind_model(self, settings, model, identity):
        from copy import copy
        from .memory_flow import MemoryFlow

        settings.validate()
        view = copy(self)
        view.settings, view.model = settings, model
        view.model_identity = model.identity = identity
        if self.memory_flow:
            view.memory_flow = MemoryFlow(settings, self.store, self.memory, self.memory_auth, self.feishu)
        view._bind_graphs()
        return view

    def _configure_profiles(self, public_runtime=None):
        from dataclasses import replace
        if self.settings.model_backend == "ollama":
            config = replace(self.settings, model_backend="mock", model_name="mock", model_api_key="",
                             model_base_url="", evidence_quality=False)
            self.profiles["mock"] = self.bind_model(config, MockResearchModel(),
                                                     {"provider":"mock","model":"mock"})
        # Cloud adapters are created only after the role check on explicit selection.

    def task_runtime(self, task):
        provider = task["research"].get("model", {}).get("provider")
        if provider and provider not in self.profiles and (len(self.profiles) > 1 or os.getenv("RESEARCH_ACCOUNTS") == "1"):
            raise ValueError("PINNED_MODEL_UNAVAILABLE")
        return self.profiles.get(provider, self)

    def _on_step(self, name: str, state: dict) -> None:
        self.store.patch_task(state["task_id"], phase=name, trace=state.get("trace", []),
                              sources=state.get("sources", []),
                              tool_errors=state.get("tool_errors", []),
                              evidence_status=state.get("evidence_status", "unassessed"),
                              research=state.get("research", {}))

    def check_case_snapshots(self, snapshots):
        from .feishu import FeishuError

        if not self.feishu or self.feishu.config.mode != "live":
            return False
        try:
            self.feishu.adapter.check()
            for ident in snapshots:
                snapshot = self.feishu.load_snapshot(ident)
                token = self.feishu.config.sources[snapshot["alias"]]
                if str(self.feishu.adapter.document_meta(token)["revision_id"]) != str(snapshot["revision"]):
                    return False
        except (FeishuError, KeyError, OSError, ValueError):
            return False
        return True

    def access_scopes(self, authorization):
        capabilities = self._capabilities() if self.operator.lets_in(authorization) else ()
        actor = self.memory_auth.resolve(authorization) if self.memory_auth else None
        memory_scopes = tuple(actor.task_scope(scope) for scope in (None, *capabilities)) if actor else ()
        return (*capabilities, *memory_scopes)

    def _capabilities(self):
        return tuple(scope for scope in (self.erp_scope, self.sandbox_scope, self.feishu_scope,
                                         self.analytics_scope, self.analytics_erp_scope, self.platform_scope) if scope)

    def _execution_scopes(self):
        capabilities = self._capabilities()
        scopes = list(capabilities)
        if self.memory_auth:
            for _, actor in self.memory_auth.entries:
                scopes.append(actor.task_scope())
                if self.memory_auth.is_operator(actor):
                    scopes.extend(actor.task_scope(scope) for scope in capabilities)
        return scopes

    def create_task(self, data: CreateTask, authorization=None) -> str:
        from .feishu_delivery import expected_intent

        if data.options and (data.options.analytics_file or data.options.analytics_erp):
            if not self.analytics:
                raise ValueError("ANALYTICS_DISABLED")
            if self.analytics_scope not in self.access_scopes(authorization):
                raise PermissionError("OPERATOR_AUTH_REQUIRED")
            if data.options.analytics_model_plan and self.settings.model_backend != "ollama":
                raise ValueError("ANALYTICS_MODEL_PLAN_REQUIRES_LOCAL_OLLAMA")
            if data.options.analytics_file:
                self.analytics.dataset(data.options.analytics_file)
            elif not self.erp:
                raise ValueError("ERP_MCP_DISABLED")
            options = data.options.model_copy(update={
                "model_calls": self.settings.max_model_calls,
                "rounds": self.settings.max_rounds, "supplements": self.settings.max_supplement_rounds})
            scope = self.analytics_erp_scope if options.analytics_erp else self.analytics_scope
            return self._persist_task(data.model_copy(update={"options": options}), scope)
        data, skill = self.select_skill(data)
        actor = None
        if data.options and data.options.memory:
            if not self.memory:
                raise ValueError("MEMORY_DISABLED")
            actor = self.memory_auth.resolve(authorization)
            if actor is None:
                raise PermissionError("MEMORY_AUTH_REQUIRED")
        if self.feishu and self.operator.lets_in(authorization) and expected_intent(data.question):
            options = (data.options or ResearchOptions()).model_copy(update={"feishu_agent": True})
            data = data.model_copy(update={"options": options})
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
        if data.options and (data.options.feishu_agent or data.options.feishu_snapshots):
            if not self.feishu:
                raise ValueError("FEISHU_DISABLED")
            if self.feishu_scope not in self.access_scopes(authorization):
                raise PermissionError("OPERATOR_AUTH_REQUIRED")
            if data.options.analysis_file:
                raise ValueError("FEISHU_SANDBOX_COMBINATION_UNSUPPORTED")
            if (data.options.feishu_snapshots and self.settings.model_backend in {"deepseek", "openai"}
                    and not data.options.feishu_cloud_consent):
                raise ValueError("FEISHU_CLOUD_CONSENT_REQUIRED")
            for ident in data.options.feishu_snapshots:
                self.feishu.load_snapshot(ident)
            access_scope = self.feishu_scope
        if data.options is not None or (self.settings.workbench_mode and self.settings.model_backend in {"deepseek","openai"}):
            if not self.settings.workbench_mode:
                raise ValueError("WORKBENCH_OPTIONS_DISABLED")
            options = data.options.model_copy() if data.options else ResearchOptions()
            if (self.settings.model_backend in {"deepseek","openai"} and not options.cloud_consent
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
                return self._persist_task(data, access_scope, skill, actor)
        return self._persist_task(data, access_scope, skill, actor)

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

    def _persist_task(self, data: CreateTask, access_scope=None, skill=None, memory_actor=None) -> str:
        research = {"model": self.model_identity} if self.model_identity else {}
        if skill is not None:
            research["skill"] = skill
        if memory_actor:
            research["memory_owner"] = self.memory_flow.binding(memory_actor, access_scope)
            access_scope = memory_actor.task_scope(access_scope)
        return self.store.create_task(data, access_scope, research)

    def plan_feishu(self, task):
        import time

        from .feishu_delivery import AgentDeliveryPlan
        from .store import model_reservation

        options = task.get("options") or {}
        question = task["question"]
        if self.settings.model_backend == "mock":
            text = question.casefold()
            return {"operation": "publish_and_register" if any(term in text for term in ("登记", "多维表格", "base"))
                    else "publish_document", "title": question[:80], "origin": "agent_mock"}
        settings = self.settings
        usage = {}
        number = None
        started = time.monotonic()
        state = "failed"
        try:
            number, remaining = self.store.reserve_model_call(task["id"], "feishu_delivery_plan", options["model_calls"],
                                                              settings.task_timeout_seconds, **model_reservation(settings))
            raw, usage = self.multi_io.call(min(remaining, settings.step_timeout_seconds), lambda timeout:
                self.model.generate_multi(AgentDeliveryPlan,
                    "Select none if the user does not want actual Feishu delivery; select publish_document for a "
                    "Feishu document or publish_and_register if they also request a Base entry. Propose a plain title. "
                    "These are draft actions. The user must approve and target/identity/credentials cannot be chosen.",
                    {"request": question}, timeout))
            result = AgentDeliveryPlan.model_validate(raw)
            state = "completed"
            return {**result.model_dump(), "origin": "agent"}
        except Exception as exc:  # Provider diagnostics can include protected text.
            usage = getattr(exc, "usage", usage)
            return {"operation": "none", "error": "FEISHU_AGENT_PLAN_UNAVAILABLE", "origin": "agent"}
        finally:
            if number is not None:
                self.store.finish_model_call(task["id"], number, state, time.monotonic() - started, usage)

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
            if known and task["research"].get("model", {}).get("model","deepseek-flash")=="deepseek-flash" and (self.settings.model_backend == "deepseek" or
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

    def experience_scope(self, task):
        if not self.memory_flow:
            return None
        actor = self.memory_flow.owner(task)
        if actor:
            return task["access_scope"]
        if task.get("access_scope") in (self.analytics_scope, self.analytics_erp_scope) and task.get("access_scope"):
            return task["access_scope"]
        return None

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
            if current["access_scope"] and current["access_scope"] not in self._execution_scopes():
                return
            review = current["research"].get("analytics", {})
            if (current["status"] in {"interrupted", "running"} and review.get("digest")
                    and (not self.analytics or not self.analytics.approved(task_id, review["digest"]))):
                self.store.patch_task(task_id, status="interrupted", phase="analytics_approval")
                return
            self.store.patch_task(task_id, status="running", phase="starting", error_code=None)
            self.store.check_cancelled(task_id)
            multi = current["mode"] == "multi"
            graph = self.multi_graph if multi else self.graph
            config = {"configurable": {"thread_id": task_id}, "recursion_limit": 40 if multi else 20}
            snapshot = graph.get_state(config)
            if (self.feishu and not snapshot.values and (current.get("options") or {}).get("feishu_agent")
                    and "feishu_plan" not in current["research"]):
                current["research"]["feishu_plan"] = self.plan_feishu(current)
                self.store.patch_task(task_id, research=current["research"])
            saved = snapshot.values.get("research", current.get("research", {})).get("model", {})
            if saved:
                # Legacy pinned Qwen tasks had no explicit provider/endpoint fields.
                provider = saved.get("provider", "ollama" if saved.get("manifest_sha256") else None)
                if (saved.get("ref") and saved["ref"] != self.model_identity.get("ref") or
                        provider != self.model_identity.get("provider") or
                        saved.get("model") != self.model_identity.get("model") or
                        saved.get("base_url", self.model_identity.get("base_url")) !=
                        self.model_identity.get("base_url") or
                        saved.get("manifest_sha256") != self.model_identity.get("manifest_sha256") or
                        saved.get("evidence_profile") != self.model_identity.get("evidence_profile")):
                    from .local_llm import ProviderFailure
                    raise ProviderFailure("MODEL_IDENTITY_MISMATCH")
            elif snapshot.values and self.model_identity.get("provider") in {"deepseek", "openai"}:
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
                if current["research"].get("retail_query"):
                    limits["retail"] = True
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
                    for key in ("analysis_file", "analysis_plan", "analysis_model_plan",
                                "analytics_file", "analytics_erp", "analytics_model_plan"):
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
                phase = ("analytics_approval" if result.get("research", {}).get("analytics", {}).get("digest")
                         else "waiting_for_retry" if awaiting_retry else "interrupted")
                self.store.patch_task(task_id, status="interrupted", phase=phase)
                return
            if result.get("report_status") == "completed":
                self.store.patch_task(task_id, status="completed", phase="complete",
                                      report=result["report"], sources=result.get("sources", []),
                                      trace=result.get("trace", []), error_code=None,
                                      tool_errors=result.get("tool_errors", []),
                                      evidence_status=result.get("evidence_status", "unassessed"),
                                      research=result.get("research", {}))
                plan = result.get("research", {}).get("feishu_plan", {})
                if self.feishu and plan.get("operation") in {"publish_document", "publish_and_register"}:
                    from .feishu import FeishuError

                    try:
                        self.feishu.prepare(self.store.task(task_id), plan["title"],
                                            plan["operation"] == "publish_and_register", origin=plan["origin"])
                    except FeishuError as exc:
                        self.store.patch_task(task_id, research={**result["research"],
                                              "feishu_plan": {**plan, "error": exc.code}})
            else:
                self.store.patch_task(task_id, status="failed", phase="validation",
                                      error_code=result.get("research", {}).get("sandbox", {}).get("code")
                                      or result.get("research", {}).get("analytics", {}).get("error")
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
            try:
                if self.memory_flow and current and current.get("status") not in {"completed", "cancelled"}:
                    task = self.store.task(task_id)
                    if task:
                        self.memory_flow.experiences.finish(task, self.experience_scope(task))
            except Exception:  # noqa: BLE001 - secondary learning must not alter task success
                import logging
                logging.getLogger(__name__).warning("EXPERIENCE_CAPTURE_FAILED task=%s", task_id[:32])
            finally:
                with self.lock:
                    self.active.discard(task_id)

    def close(self) -> None:
        if self.retail_knowledge and self.owns_retail_knowledge:
            self.retail_knowledge.store.close()
        self.multi_io.close()
        if self.memory:
            self.memory.close()
        if self.settings.retrieval_backend != "lexical":
            self.local.close()
        self.store.close()
        self.checkpoint_conn.close()
