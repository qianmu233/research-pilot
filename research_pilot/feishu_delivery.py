"""Immutable source snapshots and a durable, independently recoverable delivery."""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .feishu import FIELDS, FeishuError, canonical, sha
from .retrieval import overlap_score
from .store import now_iso


class AgentDeliveryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["none", "publish_document", "publish_and_register"]
    title: str = Field(max_length=80)


class ManualDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=80)
    register_base: bool = True


class DeliveryConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class SourceChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")


def expected_intent(question):
    value = question.casefold()
    return ("飞书" in value or "feishu" in value or "lark" in value) and any(
        word in value for word in ("发布", "交付", "同步", "写入", "登记", "生成飞书", "publish", "deliver", "register")
    )


class DeliveryService:
    lease_seconds = 120
    confirmation_window_seconds = 900

    def __init__(self, store, config, adapter):
        self.store, self.config, self.adapter = store, config, adapter
        with store.lock, store.conn:
            store.conn.executescript("""
                CREATE TABLE IF NOT EXISTS feishu_snapshots (
                    id TEXT PRIMARY KEY, config_key TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feishu_deliveries (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, config_key TEXT NOT NULL,
                    version TEXT NOT NULL, digest TEXT NOT NULL, plan TEXT NOT NULL, markdown TEXT NOT NULL,
                    status TEXT NOT NULL, lease_until REAL NOT NULL DEFAULT 0, doc_url TEXT,
                    record_id TEXT, delivered_at TEXT, error_code TEXT,
                    doc_attempts INTEGER NOT NULL DEFAULT 0, base_attempts INTEGER NOT NULL DEFAULT 0,
                    audit TEXT NOT NULL, last_confirmation TEXT,
                    UNIQUE(task_id, config_key, version)
                );
            """)

    def snapshot(self, alias):
        if alias not in self.config.sources:
            raise FeishuError("FEISHU_SOURCE_NOT_ALLOWED")
        payload = self.adapter.document(alias)
        fingerprint = sha(canonical([payload["revision"], payload["url"], payload["blocks"]]))
        ident = sha(self.config.identity + fingerprint)[:32]
        payload.update(id=ident, sha256=fingerprint, alias=alias, mode=self.config.mode)
        with self.store.lock, self.store.conn:
            self.store.conn.execute("INSERT OR IGNORE INTO feishu_snapshots VALUES(?,?,?)",
                                    (ident, self.config.identity, canonical(payload)))
        return self.snapshot_meta(self.load_snapshot(ident))

    @staticmethod
    def snapshot_meta(item):
        return {k: item[k] for k in ("id", "alias", "title", "revision", "sha256", "captured_at", "mode")}

    def load_snapshot(self, ident):
        with self.store.lock:
            row = self.store.conn.execute("SELECT payload FROM feishu_snapshots WHERE id=? AND config_key=?",
                                          (ident, self.config.identity)).fetchone()
        if not row:
            raise FeishuError("FEISHU_SNAPSHOT_NOT_FOUND")
        return json.loads(row["payload"])

    def search(self, query, ids, limit):
        hits = []
        for ident in ids:
            item = self.load_snapshot(ident)
            for block in item["blocks"]:
                for index in range(0, len(block["text"]), 850):
                    text = block["text"][index:index + 850]
                    score = overlap_score(query, text + " " + item["title"])
                    if score:
                        hits.append({"title": item["title"], "locator": item["url"] + "#" + block["id"],
                                     "excerpt": text, "query": query, "source_type": "local",
                                     "document_id": ident, "chunk_id": f"{ident}-{block['id']}-{index}",
                                     "retrieved_at": item["captured_at"], "score": score,
                                     "provenance": {"provider": "feishu", "version": str(item["revision"]), "heading": item["title"],
                                                    "snapshot_sha256": item["sha256"], "mode": item["mode"]}})
        return sorted(hits, key=lambda hit: -hit["score"])[:limit]

    @staticmethod
    def audit(row, action, error=None):
        return canonical([*json.loads(row["audit"]), {"at": now_iso(), "action": action, "code": error,
                                                       "actor": "local_operator"}][-40:])

    def current(self, task_id):
        with self.store.lock:
            row = self.lookup(task_id)
            return self.view(row)

    def lookup(self, task_id):
        return self.store.conn.execute("""SELECT * FROM feishu_deliveries WHERE task_id=? AND config_key=?
                                          ORDER BY rowid DESC LIMIT 1""", (task_id, self.config.identity)).fetchone()

    def view(self, row):
        if row is None:
            return None
        status = row["status"]
        if status.startswith("running_") and row["lease_until"] < time.time():
            status = "unknown_" + status.removeprefix("running_")
        challenge = self.challenge(row, status)
        return {"id": row["id"], "digest": challenge, "version": row["version"], "status": status,
                "mode": self.config.mode, "plan": json.loads(row["plan"]), "markdown": row["markdown"],
                "content_sha256": sha(row["markdown"]),
                "execution_identity": "user" if self.config.mode == "live" else "mock",
                "document_url": row["doc_url"] if self.config.mode == "live" else None,
                "document_created": bool(row["doc_url"]), "base_registered": bool(row["record_id"]),
                "error_code": row["error_code"], "delivered_at": row["delivered_at"],
                "events": json.loads(row["audit"]), "doc_attempts": row["doc_attempts"],
                "base_attempts": row["base_attempts"]}

    def challenge(self, row, status, *, previous=False):
        window = int(time.time()) // self.confirmation_window_seconds - int(previous)
        return sha(canonical([row["digest"], status, row["doc_attempts"], row["base_attempts"], window]))

    def current_challenge(self, row, view, digest):
        return digest in (view["digest"], self.challenge(row, view["status"], previous=True))

    def prepare(self, task, title, register_base, *, origin="manual"):
        if (task["status"] != "completed" or task["research"].get("citation_valid") is not True
                or not task["sources"] or not task.get("report")
                or task["research"].get("quality") in {"invalid", "insufficient"}):
            raise FeishuError("FEISHU_REPORT_NOT_ELIGIBLE")
        if self.config.mode == "live" and task["research"].get("model", {}).get("provider") == "mock":
            raise FeishuError("FEISHU_REPORT_NOT_ELIGIBLE")
        original = task["report"]
        version = sha(original)
        title = re.sub(r"[\x00-\x1f<>\x7f]", " ", title or task["question"]).strip()[:80] or "ResearchPilot"
        ident = uuid.uuid4().hex
        # Disable embedded assets and raw markup. Inline Markdown text and source citations remain.
        markdown = (original.replace("![", "图像 [").replace("<", "&lt;").replace(">", "&gt;")
                    + f"\n\nResearchPilot delivery {ident}\n")
        if len(markdown.encode()) > 96_000:
            raise FeishuError("FEISHU_REPORT_TOO_LARGE")
        plan = {"title": title, "remote_title": f"{title} [RP-{ident}]", "origin": origin,
                "tools": ["publish_document"] + (["register_base"] if register_base else []),
                "folder": ("专用测试文件夹 · …" + self.config.folder[-6:]) if self.config.mode == "live" else "本地模拟文件夹",
                "table": (("指定测试多维表格 · …" + self.config.table[-6:]) if self.config.mode == "live" else
                          "本地模拟表格") if register_base else None,
                "quality": task["research"].get("quality") or "引用已校验",
                "citation_count": len(task["sources"])}
        digest = sha(canonical([plan, markdown, self.config.identity]))
        with self.store.lock, self.store.conn:
            self.store.conn.execute("""INSERT OR IGNORE INTO feishu_deliveries
                (id,task_id,config_key,version,digest,plan,markdown,status,audit) VALUES (?,?,?,?,?,?,?,?,?)""",
                (ident, task["id"], self.config.identity, version, digest, canonical(plan), markdown,
                 "pending_approval", canonical([{"at": now_iso(), "action": "prepared", "code": None}])))
            return self.view(self.lookup(task["id"]))

    def checked(self, task):
        row = self.lookup(task["id"])
        if row is None or task["status"] != "completed" or sha(task.get("report") or "") != row["version"]:
            raise FeishuError("FEISHU_PREVIEW_CHANGED")
        return row

    def cancel(self, task, digest):
        with self.store.lock, self.store.conn:
            self.store.conn.execute("BEGIN IMMEDIATE")
            row = self.checked(task)
            if not self.current_challenge(row, self.view(row), digest):
                raise FeishuError("FEISHU_PREVIEW_CHANGED")
            if row["status"] not in {"pending_approval", "failed_doc", "failed_base", "base_pending"}:
                raise FeishuError("FEISHU_CANNOT_CANCEL")
            self.update(row, "cancelled", "rejected", last_confirmation=digest)
            return self.view(self.lookup(task["id"]))

    def update(self, row, status, event, *, error=None, lease=0, **fields):
        values = {"status": status, "lease_until": lease, "error_code": error,
                  "audit": self.audit(row, event, error), **fields}
        assignments = ",".join(f"{name}=?" for name in values)
        self.store.conn.execute(f"UPDATE feishu_deliveries SET {assignments} WHERE id=?", (*values.values(), row["id"]))

    def claim(self, task, digest, *, reconcile=False):
        with self.store.lock, self.store.conn:
            self.store.conn.execute("BEGIN IMMEDIATE")
            row = self.checked(task)
            view = self.view(row)
            status = view["status"]
            if not self.current_challenge(row, view, digest):
                if digest == row["last_confirmation"] and not reconcile:
                    return None, None
                raise FeishuError("FEISHU_PREVIEW_CHANGED")
            if reconcile:
                if status not in {"unknown_doc", "unknown_base"}:
                    raise FeishuError("FEISHU_RECONCILE_NOT_REQUIRED")
                step = status.removeprefix("unknown_")
                self.update(row, "running_" + step, "reconcile_" + step, lease=time.time() + self.lease_seconds)
            else:
                if status not in {"pending_approval", "failed_doc", "base_pending", "failed_base"}:
                    return None, None
                step = "base" if row["doc_url"] else "doc"
                attempts = step + "_attempts"
                if row[attempts] >= 2:
                    raise FeishuError("FEISHU_ATTEMPT_LIMIT")
                changes = {attempts: row[attempts] + 1, "last_confirmation": digest}
                if step == "base" and not row["delivered_at"]:
                    changes["delivered_at"] = now_iso()
                self.update(row, "running_" + step, "confirmed_" + step,
                            lease=time.time() + self.lease_seconds, **changes)
            return self.lookup(task["id"]), step

    @staticmethod
    def record_fields(row, plan):
        return dict(zip(FIELDS, (row["id"], row["task_id"], row["version"], plan["title"],
                                 row["doc_url"], f"{plan['quality']}；引用 {plan['citation_count']}",
                                 row["delivered_at"])))

    def complete_step(self, row, step, result, error, *, reconcile=False):
        follow = False
        with self.store.lock, self.store.conn:
            self.store.conn.execute("BEGIN IMMEDIATE")
            current = self.lookup(row["task_id"])
            if current["id"] != row["id"] or current["lease_until"] != row["lease_until"]:
                raise FeishuError("FEISHU_LOST_CLAIM")
            plan = json.loads(row["plan"])
            if result and step == "doc":
                follow = "register_base" in plan["tools"] and not reconcile
                status = ("running_base" if follow else "base_pending") if "register_base" in plan["tools"] else "completed"
                self.update(current, status, "document_verified", doc_url=result,
                            lease=time.time() + self.lease_seconds if follow else 0,
                            base_attempts=current["base_attempts"] + int(follow), delivered_at=now_iso())
            elif result:
                self.update(current, "completed", "record_verified", record_id=result)
            else:
                uncertain = reconcile or error.uncertain
                self.update(current, ("unknown_" if uncertain else "failed_") + step,
                            step + "_unconfirmed", error=error.code)
            return self.lookup(row["task_id"]), follow

    def perform(self, task, digest, *, reconcile=False):
        row, step = self.claim(task, digest, reconcile=reconcile)
        if row is None:
            return self.current(task["id"])
        for _ in range(2):
            plan = json.loads(row["plan"])
            error = None
            try:
                if step == "doc":
                    result = (self.adapter.find_document(plan["remote_title"], row["id"]) if reconcile else
                              self.adapter.create_document(plan["remote_title"], row["markdown"], row["id"]))
                else:
                    fields = self.record_fields(row, plan)
                    result = (self.adapter.find_record(fields) if reconcile else
                              self.adapter.create_record(fields, str(uuid.UUID(row["id"]))))
                if not result:
                    error = FeishuError("FEISHU_RECONCILE_NOT_FOUND")
            except FeishuError as exc:
                result, error = None, exc
            except (ValueError, TypeError, KeyError, OSError, AttributeError):
                result, error = None, FeishuError("FEISHU_INVALID_REMOTE_RESPONSE", uncertain=True)
            row, follow = self.complete_step(row, step, result, error, reconcile=reconcile)
            if not follow:
                return self.view(row)
            step = "base"
        return self.view(row)
