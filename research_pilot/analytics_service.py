"""Durable analytics datasets and human approvals, scoped to the local operator."""
from __future__ import annotations

import base64
import hashlib
import json
import time

from pydantic import BaseModel, ConfigDict, Field

from .analytics_plan import AnalyticsError, Rules
from .schema import FileUpload
from .store import now_iso


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


class CleaningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    rules: Rules


class AnalyticsApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class AnalyticsService:
    def __init__(self, store, runner, scope, erp):
        self.store, self.runner, self.scope, self.erp = store, runner, scope, erp
        with store.lock:
            store.conn.executescript("""
                CREATE TABLE IF NOT EXISTS analytics_files (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS analytics_cleaning (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, status TEXT NOT NULL,
                    preview TEXT NOT NULL, output TEXT, lease REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS analytics_approvals (
                    task_id TEXT PRIMARY KEY, digest TEXT NOT NULL, approved_at TEXT NOT NULL);
            """)

    def run(self, operation, file_id, params, *, timeout=25):
        if self.runner is None:
            raise AnalyticsError("ANALYTICS_FILE_SOURCE_DISABLED")
        return self.runner.copilot(operation, file_id, params, timeout=timeout)

    def save_file(self, metadata, quality, parent=None):
        item = {**metadata, "quality": quality, "parent": parent, "created_at": now_iso()}
        with self.store.lock, self.store.conn:
            self.store.conn.execute("INSERT INTO analytics_files VALUES (?,?,?)",
                                    (item["file_id"], self.scope, json.dumps(item, ensure_ascii=False)))
        return item

    def upload(self, body):
        if self.runner is None:
            raise AnalyticsError("ANALYTICS_FILE_SOURCE_DISABLED")
        meta = self.runner.upload(body)
        quality = self.run(meta["file_id"], meta["file_id"], {"action": "profile"})
        return self.save_file(meta, quality)

    def dataset(self, ident):
        with self.store.lock:
            row = self.store.conn.execute("SELECT payload FROM analytics_files WHERE id=? AND scope=?",
                                          (ident, self.scope)).fetchone()
        if not row:
            raise AnalyticsError("ANALYTICS_DATASET_NOT_FOUND")
        metadata, _ = self.runner.file(ident)
        dataset = json.loads(row["payload"])
        if metadata["sha256"] != dataset["sha256"]:
            raise AnalyticsError("ANALYTICS_DATASET_CHANGED")
        return dataset

    def cleaning(self, ident):
        with self.store.lock:
            row = self.store.conn.execute("SELECT * FROM analytics_cleaning WHERE id=? AND scope=?",
                                          (ident, self.scope)).fetchone()
        if not row:
            raise AnalyticsError("ANALYTICS_CLEANING_NOT_FOUND")
        return {**json.loads(row["preview"]), "status": row["status"], "attempts": row["attempts"],
                "output": json.loads(row["output"]) if row["output"] else None}

    def prepare_clean(self, request):
        source = self.dataset(request.file_id)
        rules = request.rules.model_dump()
        fingerprint = digest([source["file_id"], source["sha256"], rules])
        ident = fingerprint[:32]
        with self.store.lock:
            exists = self.store.conn.execute("SELECT 1 FROM analytics_cleaning WHERE id=?", (ident,)).fetchone()
        if not exists:
            preview = self.run(ident, source["file_id"], {"action": "preview_clean", "rules": rules})
            item = {**preview, "id": ident, "file_id": source["file_id"], "digest": fingerprint,
                    "rules": rules, "prepared_at": now_iso()}
            with self.store.lock, self.store.conn:
                self.store.conn.execute("""INSERT OR IGNORE INTO analytics_cleaning
                    (id,scope,status,preview) VALUES (?,?,'prepared',?)""",
                                        (ident, self.scope, json.dumps(item, ensure_ascii=False)))
        return self.cleaning(ident)

    def confirm_clean(self, ident, approval):
        item = self.cleaning(ident)
        if approval.digest != item["digest"]:
            raise AnalyticsError("ANALYTICS_APPROVAL_MISMATCH")
        self.dataset(item["file_id"])
        with self.store.lock, self.store.conn:
            claimed = self.store.conn.execute("""UPDATE analytics_cleaning
                SET status='running', lease=?, attempts=attempts+1 WHERE id=? AND scope=? AND attempts<2
                AND (status IN ('prepared','failed') OR (status='running' AND lease<?))""",
                                              (time.time() + 75, ident, self.scope, time.time())).rowcount
        if not claimed:
            return self.cleaning(ident)
        try:
            computed = self.run(ident, item["file_id"], {"action": "clean", "rules": item["rules"]})
            if computed["audit"] != item["audit"] or computed["after"] != item["after"]:
                raise AnalyticsError("ANALYTICS_CLEANING_PREVIEW_CHANGED")
            path = self.runner.copilot_asset(ident, "cleaned.csv")
            original = self.dataset(item["file_id"])
            body = FileUpload(name=f"cleaned-{ident[:8]}.csv",
                              content_base64=base64.b64encode(path.read_bytes()).decode())
            metadata = self.runner.upload(body)
            self.save_file(metadata, computed["after"], parent=original["file_id"])
            output = {"file_id": metadata["file_id"], "sha256": metadata["sha256"],
                      "finished_at": now_iso(), "audit": computed["audit"]}
            with self.store.lock, self.store.conn:
                self.store.conn.execute("UPDATE analytics_cleaning SET status='completed',output=? WHERE id=?",
                                        (json.dumps(output), ident))
        except (OSError, ValueError):
            with self.store.lock, self.store.conn:
                self.store.conn.execute("UPDATE analytics_cleaning SET status='failed' WHERE id=?", (ident,))
            raise
        return self.cleaning(ident)

    def approved(self, task_id, fingerprint):
        with self.store.lock:
            row = self.store.conn.execute("SELECT digest FROM analytics_approvals WHERE task_id=?",
                                          (task_id,)).fetchone()
        return bool(row and row["digest"] == fingerprint)

    def approve(self, task, approval):
        review = task["research"].get("analytics", {})
        if not review.get("digest") or review["digest"] != approval.digest:
            raise AnalyticsError("ANALYTICS_APPROVAL_MISMATCH")
        if self.approved(task["id"], approval.digest):
            return False
        if task["status"] != "interrupted":
            raise AnalyticsError("ANALYTICS_NOT_WAITING_APPROVAL")
        with self.store.lock, self.store.conn:
            accepted = self.store.conn.execute("INSERT OR IGNORE INTO analytics_approvals VALUES (?,?,?)",
                                                (task["id"], approval.digest, now_iso())).rowcount
            if accepted:
                self.store.conn.execute("UPDATE model_budgets SET started=started+? WHERE task_id=?",
                                        (max(0, time.time() - review["prepared_epoch"]), task["id"]))
            return bool(accepted)
