"""Optional LangGraph integration. History guides planning; RAG supplies the report's evidence."""
from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from pydantic import Field, StringConstraints

from .controlled import ControlledPlan
from .feishu import FeishuError
from .memory import CONTEXT_RULE, Principal, proposals
from .multi_schema import SupervisorPlan
from .schema import ResearchPlan

HistoryId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class HistoryResearchPlan(ResearchPlan):
    history_refs: list[HistoryId] = Field(default_factory=list, max_length=8)


class HistorySupervisorPlan(SupervisorPlan):
    history_refs: list[HistoryId] = Field(default_factory=list, max_length=8)


class HistoryControlledPlan(ControlledPlan):
    history_refs: list[HistoryId] = Field(default_factory=list, max_length=8)


PLAN_CONTRACTS = {SupervisorPlan: HistorySupervisorPlan, ControlledPlan: HistoryControlledPlan}


class MemoryFlow:
    def __init__(self, settings, tasks, memory, auth, feishu):
        from .experience import Experiences
        self.settings, self.tasks, self.memory, self.auth, self.feishu = settings, tasks, memory, auth, feishu
        self.experiences = Experiences(self) if memory else None

    @staticmethod
    def enabled(state):
        return bool(state.get("research", {}).get("memory_owner"))

    def owner(self, task):
        value = task.get("research", {}).get("memory_owner")
        actor = Principal(**value["principal"]) if value else None
        capability = value.get("capability") if value else None
        if (actor and any(actor == configured for _, configured in self.auth.entries)
                and (not capability or self.auth.is_operator(actor))
                and task.get("access_scope") == actor.task_scope(capability)):
            return actor
        return None

    @staticmethod
    def binding(actor, capability):
        return {"principal": asdict(actor), "capability": capability}

    def source_access(self, actor, reference):
        if not (self.feishu and self.feishu.config.mode == "live" and self.auth.is_operator(actor)):
            return False
        try:
            snapshot = self.feishu.load_snapshot(reference["document_id"])
            token = self.feishu.config.sources.get(snapshot["alias"])
            if not token or str(snapshot["revision"]) != reference["version"]:
                return False
            if not reference["locator"].startswith(self.feishu.config.url(token) + "#"):
                return False
            self.feishu.adapter.check()
            return str(self.feishu.adapter.document_meta(token)["revision_id"]) == reference["version"]
        except (FeishuError, ValueError, KeyError, TypeError, OSError):
            return False

    def candidates(self, state, ids=None):
        task = self.tasks.task(state["task_id"])
        actor = self.owner(task)
        if actor is None:
            return [], 0
        options = task.get("options") or {}
        private = self.settings.model_backend not in {"deepseek", "openai"} or options.get("memory_cloud_consent")
        return self.memory.recall(actor, state["question"], top_k=self.settings.memory_top_k,
                                  budget=self.settings.memory_token_budget, allow_private=private, ids=ids)

    def retrieve(self, state):
        matches, budget = self.candidates(state)
        result = {"recalled": [item["id"] for item in matches], "used": [], "token_upper_bound": budget}
        return {"research": {**state["research"], "memory": result},
                "trace": [*state.get("trace", []), f"memory_retrieve:{len(matches)}"]}

    def planning_context(self, state):
        ids = state.get("research", {}).get("memory", {}).get("recalled", [])
        if not ids:
            return {}
        matches, _ = self.candidates(state, ids=ids)
        return {"rule": CONTEXT_RULE, "items": matches} if matches else {}

    def attributed(self, state, refs):
        research = state.get("research", {})
        memory = research.get("memory")
        if not memory or not refs:
            return research
        matches = self.planning_context(state).get("items", [])
        used = [item["id"] for item in matches if item["id"] in refs]
        return {**research, "memory": {**memory, "used": used}}

    def extract(self, state):
        task = self.tasks.task(state["task_id"])
        actor = self.owner(task)
        if not actor:
            return {}
        memory = state["research"].get("memory", {})
        matches, _ = self.candidates(state, ids=memory.get("used", []))
        used = [item["id"] for item in matches]
        pending = self.memory.capture(actor, task["id"], proposals(state))
        self.memory.mark_used(task["id"], used)
        result = {"trace": [*state.get("trace", []), f"memory_extract:{len(pending)}"],
                  "research": {**state["research"], "memory": {**memory, "used": used}}}
        if used:
            footer = "\n\n## 历史记忆与本次发现\n\n"
            footer += "下列历史记忆仅用于规划。上文结论使用本次检索或业务查询证据。\n"
            for item in matches:
                footer += f"\n- 记忆 {item['id']} · 原任务 {item['source_task_id']} · {item['saved_at'][:10]}"
            if len(state["report"]) + len(footer) <= 20000:
                result["report"] = state["report"] + footer
        return result
