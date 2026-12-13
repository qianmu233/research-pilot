"""Reviewed process knowledge. No report text, raw arguments or arbitrary tool directives."""

import json
import os
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .memory import MemoryError, _safe, fingerprint
from .retrieval import overlap_score, terms
from .store import now_iso


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "reject", "archive", "edit"]
    version: int = Field(ge=1)
    conditions: str = Field(default="", max_length=200)
    strategy: str = Field(default="", max_length=280)


def profile(task, children, external):
    research = task["research"]
    options = task.get("options") or {}
    success = task["status"] == "completed" and research.get("citation_valid")
    if options.get("feishu_snapshots") or options.get("feishu_agent"):
        return  # No derivative of a private document goes into this index.
    if options.get("analytics_file"):
        kind, topic = "sql", "文件 SQL 汇总"
        strategy = "审核字段和执行计划，固定文件哈希与参数后复用只读聚合，不对原表建索引。"
    elif options.get("analytics_erp") or options.get("use_erp"):
        kind, topic = "tool", "ERP MCP"
        strategy = "重新发现只读工具，按原请求核验日期和权限，每次重新调用并保存审计标识。"
    elif options.get("analysis_file"):
        kind, topic = "data", "表格分析"
        strategy = "先核对缺失值和重复行，再用受控脚本聚合，保留原文件。"
    else:
        public = [s for s in task["sources"] if (s.get("provenance") or {}).get("repository")]
        if len(public) != len(task["sources"]) or not _safe(task["question"]):
            return
        topic = " ".join(dict.fromkeys(re.findall(r"[a-zA-Z][a-zA-Z0-9_]{2,}", task["question"])))[
            :100
        ]
        if not topic:
            return
        kind = "failure" if not success else "rag" if children else "planning"
        strategy = "从本次问题提取英文标识符，给最相关的 Worker 增加一次独立精准检索，保留原查询并核对新出处。"
    refs = {
        "plan": research.get("plan_origin"),
        "quality": research.get("quality"),
        "validation": research.get("validation_reason"),
        "error": task.get("error_code"),
        "workers": len(children),
        "worker_completed": sum(c["status"] == "completed" for c in children),
        "facts": sum(len(c.get("facts", [])) for c in children),
        "rounds": sum(len(c.get("rounds", [])) for c in children),
        "sources": [s["source_id"] for s in task["sources"]],
        "tools": [[e["name"], e["status"]] for e in external],
        "trace_steps": len(task["trace"]),
        "sql_jobs": len(research.get("analytics", {}).get("jobs", [])),
    }
    # Persist operational outcomes only, not returned data or SQL literals.
    if kind == "sql":
        analytics = research.get("analytics", {})
        plans = [
            str(job.get("plan", {}).get("plan", "")).upper() for job in analytics.get("jobs", [])
        ]
        refs["scan_jobs"] = sum("SCAN" in plan for plan in plans)
        refs["index_checks"] = [
            r["result"]["optimization"]["result_matches"]
            for r in analytics.get("results", {}).values()
            if r.get("result", {}).get("optimization")
        ]
        if refs["scan_jobs"]:
            strategy = "发现扫描计划，先在隔离副本比较索引前后的结果一致性与中位耗时。" + strategy
        if False in refs["index_checks"]:
            strategy = "索引对照结果不一致，拒绝复用优化方案，先核对排序和并列项。"
    if kind == "tool" and any(e["status"] != "completed" for e in external):
        strategy = "有失败调用，先按审计编号核对已完成项，只恢复失败的只读请求。" + strategy
    if kind in {"failure", "rag", "planning"}:
        refs["unsupported"] = sum(
            r.get("verdict") != "supported"
            for r in (research.get("grounding") or {}).get("claims", [])
        )
        refs["diagnosis"] = (
            "workflow_error"
            if not success
            else "no_sources"
            if not refs["sources"]
            else "support_gap"
            if refs["unsupported"]
            else "coverage_gap"
            if refs["quality"] != "full"
            else "validated"
        )
    if not success:
        strategy = "先核对上一轮失败阶段与证据缺口，再执行。" + strategy
    return kind, topic, strategy, refs


class Experiences:
    def __init__(self, flow):
        self.flow = flow
        self.enabled = os.getenv("RESEARCH_EXPERIENCE", "1") == "1"
        self.memory = flow.memory
        self.db, self.lock = self.memory.conn, self.memory.lock
        with self.lock, self.db:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS strategies(
              id TEXT PRIMARY KEY, scope TEXT NOT NULL, signature TEXT NOT NULL, payload TEXT NOT NULL,
              embedding BLOB, model TEXT, UNIQUE(scope,signature));
            CREATE TABLE IF NOT EXISTS strategy_feedback(
              id TEXT NOT NULL, task TEXT NOT NULL, PRIMARY KEY(id,task));
            """)

    def _rows(self, scope):
        return self.db.execute("SELECT * FROM strategies WHERE scope=?", (scope,)).fetchall()

    def list(self, scope):
        with self.lock:
            return sorted(
                [json.loads(r["payload"]) for r in self._rows(scope)],
                key=lambda x: x["updated_at"],
                reverse=True,
            )

    def save(self, item):
        self.db.execute(
            "UPDATE strategies SET payload=? WHERE id=?",
            (json.dumps(item, ensure_ascii=False), item["experience_id"]),
        )

    def finish(self, task, scope):
        if (
            not self.enabled
            or not scope
            or task["status"] not in {"completed", "failed", "timed_out"}
        ):
            return
        store = self.flow.tasks
        tid = task["id"]
        proposal = profile(task, store.subtasks(tid), store.external_events(tid))
        if not proposal:
            return
        kind, topic, strategy, refs = proposal
        good = (
            task["status"] == "completed"
            and task["research"].get("citation_valid")
            and refs["quality"] == "full"
        )
        vector = self.memory._vector(topic)
        signature = fingerprint(kind + "|" + topic + "|" + strategy)
        stamp = now_iso()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for row in self._rows(scope):
                item = json.loads(row["payload"])
                used = item["experience_id"] in task["research"].get("experience", {}).get(
                    "adopted", []
                )
                if (
                    used
                    and self.db.execute(
                        "INSERT OR IGNORE INTO strategy_feedback VALUES (?,?)", (row["id"], tid)
                    ).rowcount
                ):
                    item["success_count" if good else "failure_count"] += 1
                    item["confidence"] = round(
                        min(0.95, max(0.05, item["confidence"] + (0.04 if good else -0.12))), 3
                    )
                    item["updated_at"] = stamp
                    self.save(item)
                if row["signature"] == signature:
                    item["observations"] = list(dict.fromkeys([*item["observations"], tid]))[-32:]
                    self.save(item)
            ident = uuid.uuid4().hex
            item = {
                "experience_id": ident,
                "experience_type": kind,
                "content": f"{topic} · {refs['quality'] or '未完成'}",
                "applicable_conditions": topic,
                "recommended_strategy": strategy,
                "source_task_id": tid,
                "evidence_refs": refs,
                "confidence": 0.72 if good else 0.48,
                "success_count": 0,
                "failure_count": 0,
                "created_at": stamp,
                "updated_at": stamp,
                "status": "pending",
                "version": 1,
                "observations": [tid],
                "policy": "identifier_probe"
                if kind in {"rag", "planning", "failure"}
                else "review_only",
            }
            self.db.execute(
                "INSERT OR IGNORE INTO strategies VALUES(?,?,?,?,?,?)",
                (
                    ident,
                    scope,
                    signature,
                    json.dumps(item, ensure_ascii=False),
                    vector,
                    getattr(self.memory.embedding, "model_name", None),
                ),
            )

    def change(self, scope, ident, decision=None):
        vector = None
        if decision and decision.action == "edit":
            if not all(_safe(s) for s in (decision.conditions, decision.strategy)):
                raise MemoryError("UNSAFE_OR_EMPTY_EXPERIENCE")
            vector = self.memory._vector(decision.conditions)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = {r["id"]: json.loads(r["payload"]) for r in self._rows(scope)}
            if ident not in rows:
                raise MemoryError("MEMORY_NOT_FOUND")
            if not decision:
                self.db.execute("DELETE FROM strategies WHERE id=?", (ident,))
                self.db.execute("DELETE FROM strategy_feedback WHERE id=?", (ident,))
                return
            item = rows[ident]
            if item["version"] != decision.version:
                raise MemoryError("STALE_VERSION")
            if decision.action == "edit":
                if item["status"] != "pending":
                    raise MemoryError("ARCHIVE_AND_PROPOSE_NEW_VERSION")
                item.update(
                    applicable_conditions=decision.conditions.strip(),
                    recommended_strategy=decision.strategy.strip(),
                )
                self.db.execute("UPDATE strategies SET embedding=? WHERE id=?", (vector, ident))
            elif decision.action == "archive":
                item["status"] = "archived"
            else:
                if item["status"] != "pending":
                    raise MemoryError("ALREADY_REVIEWED")
                if decision.action == "approve" and any(
                    other["status"] == "approved"
                    and other["policy"] == item["policy"]
                    and fingerprint(other["applicable_conditions"])
                    == fingerprint(item["applicable_conditions"])
                    for other in rows.values()
                ):
                    raise MemoryError("CONFLICT_ARCHIVE_PREVIOUS_FIRST")
                item["status"] = "approved" if decision.action == "approve" else "rejected"
            item.update(version=item["version"] + 1, updated_at=now_iso())
            self.save(item)
            return item

    def relevant(self, state):
        if not self.enabled or not self.flow.enabled(state):
            return []
        task = self.flow.tasks.task(state["task_id"])
        actor = self.flow.owner(task)
        if (
            not actor
            or task["access_scope"] != actor.task_scope()
            or not _safe(state["question"])
            or self.flow.settings.model_backend in {"deepseek", "openai"}
            and not task["options"].get("memory_cloud_consent")
        ):
            return []
        question = state["question"]
        with self.lock:
            rows = self._rows(task["access_scope"])
        matches = []
        vector = None
        for row in rows:
            item = json.loads(row["payload"])
            if item["status"] != "approved" or item["policy"] != "identifier_probe":
                continue
            topic = item["applicable_conditions"]
            if not terms(question).keys() & terms(topic).keys():
                continue
            if vector is None:
                vector = self.memory._vector(question, query=True)
            semantic = self.memory._similarity(
                {
                    "embedding": row["embedding"],
                    "embedding_model": row["model"],
                    "embedding_dimension": len(row["embedding"] or b"") // 4,
                },
                vector,
            )
            score = max(0, semantic) + overlap_score(question, topic)
            if score >= 0.12:
                matches.append((score * item["confidence"], item))
        return [item for _, item in sorted(matches, key=lambda pair: -pair[0])[:3]]

    def guide(self, state, specs):
        items = self.relevant(state)
        if not items:
            return {}
        audit = {
            "recalled": [i["experience_id"] for i in items],
            "adopted": [],
            "ignored": {},
            "tool_changed": False,
            "split_changed": False,
            "retrieval_changed": False,
        }
        identifiers = list(
            dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", state["question"]))
        )
        probe = " ".join(identifiers[:8])[:200]
        for item in items:
            ident = item["experience_id"]
            if item["confidence"] < 0.3:
                audit["ignored"][ident] = "LOW_OUTCOME_CONFIDENCE"
            elif len(identifiers) < 2 or not specs:
                audit["ignored"][ident] = "NO_PRECISE_IDENTIFIERS"
            elif audit["adopted"] or any(
                probe.casefold() in [q.casefold() for q in s["queries"]] for s in specs
            ):
                audit["ignored"][ident] = "REDUNDANT_PROBE"
            else:
                worker = max(specs, key=lambda s: overlap_score(probe, " ".join(s["queries"])))
                if not worker.get("cells") and len(worker["queries"]) >= 2:
                    audit["ignored"][ident] = "QUERY_LIMIT"
                    continue
                audit.update(
                    adopted=[ident],
                    worker=worker["id"],
                    retrieval_changed=True,
                    original_count=len(worker["queries"]),
                    extra_query_hash=fingerprint(probe),
                )
                worker["queries"] = [*worker["queries"], probe]
                if worker.get("cells"):
                    worker["cells"][0]["identifier_probe"] = probe
        return {"experience": audit}
