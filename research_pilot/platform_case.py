"""Operator-owned dossiers linking durable tasks without adding a second Agent graph."""
from __future__ import annotations

import json
import html
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .evidence import CITATION_PATTERN, validate_citations
from .schema import CreateTask
from .store import now_iso

Stage = Literal["research", "file", "erp"]
STAGES = {"research": "背景调研与来源", "file": "文件与 SQL 分析", "erp": "ERP 经营核对"}


class CaseError(ValueError):
    pass


class CaseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=8, max_length=160, pattern=r"^[^\r\n]+$")


class StageLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class PlatformCases:
    def __init__(self, store, scope, snapshot_access=None):
        self.store, self.scope = store, scope
        self.snapshot_access = snapshot_access
        with store.lock:
            store.conn.executescript("""
                CREATE TABLE IF NOT EXISTS platform_cases (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, title TEXT NOT NULL,
                    stages TEXT NOT NULL DEFAULT '{}', report_task_id TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
            """)

    def row(self, ident):
        row = self.store.conn.execute("SELECT * FROM platform_cases WHERE id=? AND scope=?",
                                      (ident, self.scope)).fetchone()
        if row is None:
            raise CaseError("CASE_NOT_FOUND")
        return row

    def view(self, ident, scopes):
        with self.store.lock:
            row = self.row(ident)
            linked = {}
            for stage, task_id in json.loads(row["stages"]).items():
                task = self.store.task(task_id)
                if task is None or task["access_scope"] and task["access_scope"] not in scopes:
                    linked[stage] = {"status": "unavailable"}
                    continue
                linked[stage] = {"task_id": task_id, "status": task["status"], "phase": task["phase"],
                                 "quality": task["research"].get("quality")}
            return {"id": row["id"], "title": row["title"], "stages": linked, "updated_at": row["updated_at"],
                    "report_task_id": row["report_task_id"]}

    def recent(self, scopes):
        with self.store.lock:
            rows = self.store.conn.execute("SELECT id FROM platform_cases WHERE scope=? ORDER BY updated_at DESC LIMIT 30",
                                           (self.scope,)).fetchall()
            return [self.view(row["id"], scopes) for row in rows]

    def create(self, request, scopes):
        ident, now = uuid.uuid4().hex, now_iso()
        with self.store.lock, self.store.conn:
            self.store.conn.execute("INSERT INTO platform_cases(id,scope,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                                    (ident, self.scope, request.title, now, now))
        return self.view(ident, scopes)

    def link(self, ident, stage, task, scopes):
        options = task.get("options") or {}
        research = task["research"]
        kind = ("file" if options.get("analytics_file") else "erp" if options.get("analytics_erp")
                else "research" if not research.get("platform_case") and not options.get("analysis_file")
                else None)
        if kind != stage:
            raise CaseError("CASE_STAGE_TYPE_MISMATCH")
        with self.store.lock, self.store.conn:
            self.store.conn.execute("BEGIN IMMEDIATE")
            row = self.row(ident)
            if row["report_task_id"]:
                raise CaseError("CASE_REPORT_ALREADY_FROZEN")
            stages = json.loads(row["stages"])
            stages[stage] = task["id"]
            self.store.conn.execute("UPDATE platform_cases SET stages=?,updated_at=? WHERE id=?",
                                    (json.dumps(stages), now_iso(), ident))
        return self.view(ident, scopes)

    def compile_report(self, ident, row, scopes, snapshots):
        linked = self.view(ident, scopes)["stages"]
        if set(linked) != set(STAGES) or any(x["status"] != "completed" for x in linked.values()):
            raise CaseError("CASE_STAGES_INCOMPLETE")
        chunks = ["# " + row["title"], "", "三项任务的报告摘要。完整报告、图表、模型和工具记录留存在关联任务。"]
        combined, audits = [], {}
        for stage, name in STAGES.items():
            task_id = linked[stage]["task_id"]
            task = self.store.task(task_id)
            quality = task["research"].get("quality")
            if (task["research"].get("citation_valid") is not True or quality not in {"full", "partial"}
                    or not task["report"] or not task["sources"]):
                raise CaseError("CASE_REPORT_NOT_ELIGIBLE")
            audits[stage] = {"task_id": task_id, "quality": quality}
            chunks.extend(("", "## " + name, f"任务 `{task_id}` · 质量 `{quality}`", ""))
            source_map = {source["source_id"]: source for source in task["sources"]}
            excerpt = (self.partial_research_excerpt(task, source_map)
                       if stage == "research" and quality == "partial" else task["report"])
            if len(excerpt) > 4500:
                prefix = excerpt[:4500]
                excerpt = prefix[:prefix.rfind("\n")] if "\n" in prefix else prefix
                # Keep the extract structurally valid when cutting between code fences.
                if excerpt.count("```") % 2:
                    excerpt = excerpt.rsplit("```", 1)[0]
                excerpt += "\n\n其余内容见关联任务。"
            remap = {}
            for key in dict.fromkeys(CITATION_PATTERN.findall(excerpt)):
                if key not in source_map:
                    raise CaseError("CASE_CITATION_INVALID")
                remap[key] = f"S{len(combined) + 1}"
                combined.append({**source_map[key], "source_id": remap[key]})
            if not remap:
                raise CaseError("CASE_CITATIONS_MISSING_FROM_EXCERPT")
            chunks.append(CITATION_PATTERN.sub(lambda match: f"[{remap[match[1]]}]", excerpt))
        markdown = "\n".join(chunks)
        ok, _ = validate_citations(markdown, combined)
        if not ok:
            raise CaseError("CASE_CITATION_INVALID")
        quality = "partial" if any(x["quality"] == "partial" for x in audits.values()) else "full"
        return markdown, combined, {"citation_valid": True, "quality": quality,
                                     "platform_case": {"id": ident, "stages": audits, "snapshots": snapshots}}

    @staticmethod
    def partial_research_excerpt(task, source_map):
        def quoted_text(text):
            return html.escape(" ".join(text.split())[:480]).replace("[", "&#91;").replace("]", "&#93;")

        referenced = list(dict.fromkeys(CITATION_PATTERN.findall(task["report"])))
        lines = ["背景调研仍有证据缺口。以下保留原始资料摘录，模型推断可在关联任务中继续审核。"]
        for key in referenced[:5]:
            if key not in source_map:
                raise CaseError("CASE_CITATION_INVALID")
            lines.extend(("", f"> {quoted_text(source_map[key]['excerpt'])} [{key}]"))
        gaps = task["research"].get("grounding", {}).get("gaps", [])
        if gaps:
            lines.extend(("", "该调研阶段仍待核对的事项"))
            lines.extend("- " + quoted_text(gap) for gap in gaps[:6])
        return "\n".join(lines)

    def check_sources(self, snapshots):
        if snapshots and (not self.snapshot_access or not self.snapshot_access(snapshots)):
            raise CaseError("CASE_SOURCE_ACCESS_UNVERIFIED")

    def finalize(self, ident, scopes):
        initial = self.view(ident, scopes)
        if initial["report_task_id"]:
            return initial
        snapshots = []
        for linked in initial["stages"].values():
            if linked.get("task_id"):
                child = self.store.task(linked["task_id"])
                snapshots.extend((child.get("options") or {}).get("feishu_snapshots", []))
        snapshots = list(dict.fromkeys(snapshots))
        self.check_sources(snapshots)
        # The immutable report and its case pointer commit together. Delivery still uses the existing approval.
        with self.store.lock, self.store.conn:
            self.store.conn.execute("BEGIN IMMEDIATE")
            row = self.row(ident)
            if not row["report_task_id"]:
                if json.loads(row["stages"]) != {key: value.get("task_id") for key, value in initial["stages"].items()}:
                    raise CaseError("CASE_STAGES_CHANGED")
                markdown, sources, research = self.compile_report(ident, row, scopes, snapshots)
                task_id, now = uuid.uuid4().hex, now_iso()
                request = CreateTask(question=row["title"], mode="multi")
                self.store.conn.execute("""INSERT INTO tasks
                    (id,question,scope,status,phase,created_at,updated_at,mode,access_scope,
                     report,sources_json,research_json,trace_json,evidence_status)
                    VALUES (?,?,?,'completed','complete',?,?,?,?,?,?,?,?,'unverified')""",
                    (task_id, request.question, request.scope, now, now, request.mode, self.scope,
                     markdown, json.dumps(sources, ensure_ascii=False), json.dumps(research, ensure_ascii=False),
                     json.dumps(["platform_case:assembled", "platform_case:citations_checked"])))
                self.store.conn.execute("UPDATE platform_cases SET report_task_id=?,updated_at=? WHERE id=?",
                                        (task_id, now, ident))
        return self.view(ident, scopes)
