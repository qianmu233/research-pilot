"""SQLite task and document stores. SQLite remains local-demo storage, not HA."""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .schema import CreateTask, IngestText

_UNSET = object()


def model_reservation(settings) -> dict:
    unit = settings.model_context_tokens
    return {
        "reserved_token_units": unit if settings.task_max_token_units else 0,
        "token_ceiling": settings.task_max_token_units,
        "reserved_microusd": math.ceil(unit * .30 + settings.model_output_tokens * 1.20)
        if settings.task_max_estimated_usd else 0,
        "microusd_ceiling": math.floor(settings.task_max_estimated_usd * 1_000_000),
    }


def usage_charges(events: list[dict]) -> dict:
    tokens = cost = 0
    for event in events:
        actual = event.get("total_tokens")
        tokens += actual if isinstance(actual, int) and actual >= 0 else event.get("reserved_token_units", 0)
        inputs, outputs = event.get("input_tokens"), event.get("output_tokens")
        if isinstance(inputs, int) and inputs >= 0 and isinstance(outputs, int) and outputs >= 0:
            # Full uncached peak input is a conservative estimate; the provider receipt is separate.
            cost += math.ceil(inputs * .30 + outputs * 1.20)
        else:
            cost += event.get("reserved_microusd", 0)
    return {"token_units_or_reserved": tokens, "peak_microusd_or_reserved": cost}


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


class LocalStore:
    def __init__(self, filename: Path):
        filename.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(filename), check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                  id TEXT PRIMARY KEY, question TEXT NOT NULL, scope TEXT NOT NULL,
                  status TEXT NOT NULL, phase TEXT NOT NULL,
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                  error_code TEXT, report TEXT, sources_json TEXT NOT NULL DEFAULT '[]',
                  trace_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS chunks (
                  chunk_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL,
                  title TEXT NOT NULL, source_ref TEXT NOT NULL, content TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_subtasks (
                  task_id TEXT NOT NULL REFERENCES tasks(id), subtask_id TEXT NOT NULL,
                  ordinal INTEGER NOT NULL, spec_json TEXT NOT NULL, state_json TEXT NOT NULL,
                  PRIMARY KEY (task_id, subtask_id)
                );
                CREATE TABLE IF NOT EXISTS workbench_files (
                  document_id TEXT PRIMARY KEY, sha256 TEXT NOT NULL UNIQUE, metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chat_conversations (
                  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, model_id TEXT
                );
                CREATE INDEX IF NOT EXISTS chat_owner_date ON chat_conversations(user_id,updated_at);
                CREATE TABLE IF NOT EXISTS chat_messages (
                  id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES chat_conversations(id),
                  ordinal INTEGER NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL,
                  created_at TEXT NOT NULL, status TEXT NOT NULL, metadata_json TEXT NOT NULL,
                  lease_until REAL NOT NULL DEFAULT 0, UNIQUE(conversation_id,ordinal)
                );
            """)
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(tasks)")}
            if "tool_errors_json" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN tool_errors_json TEXT NOT NULL DEFAULT '[]'")
            if "evidence_status" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN evidence_status TEXT NOT NULL DEFAULT 'unassessed'")
            if "research_json" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN research_json TEXT NOT NULL DEFAULT '{}'")
            if "mode" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'single'")
            if "options_json" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN options_json TEXT")
            if "access_scope" not in columns:
                self.conn.execute("ALTER TABLE tasks ADD COLUMN access_scope TEXT")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS model_budgets (
                task_id TEXT PRIMARY KEY, started REAL NOT NULL, calls INTEGER NOT NULL,
                events_json TEXT NOT NULL)""")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS external_attempts (
                id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                kind TEXT NOT NULL, operation TEXT NOT NULL, name TEXT NOT NULL,
                started_at TEXT NOT NULL, status TEXT NOT NULL, outcome_json TEXT NOT NULL DEFAULT '{}'
            )""")
            self.conn.execute("CREATE INDEX IF NOT EXISTS external_attempt_task ON external_attempts(task_id,kind,id)")

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def create_task(self, data: CreateTask, access_scope=None, research=None, *, task_id=None) -> str:
        task_id = task_id or uuid.uuid4().hex
        timestamp = now_iso()
        with self.lock, self.conn:
            self.conn.execute(
                "INSERT INTO tasks(id,question,scope,status,phase,created_at,updated_at,mode,options_json,access_scope,research_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, data.question, data.scope, "pending", "created", timestamp, timestamp,
                 data.mode, data.options.model_dump_json() if data.options else None, access_scope,
                 json.dumps(research or {}, ensure_ascii=False)),
            )
        return task_id

    def task(self, task_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        options = item.pop("options_json")
        item["options"] = json.loads(options) if options else None
        item["sources"] = json.loads(item.pop("sources_json"))
        item["trace"] = json.loads(item.pop("trace_json"))
        item["tool_errors"] = json.loads(item.pop("tool_errors_json"))
        item["research"] = json.loads(item.pop("research_json"))
        with self.lock:
            budget = self.conn.execute("SELECT * FROM model_budgets WHERE task_id=?", (task_id,)).fetchone()
        item["model_calls"] = budget["calls"] if budget else 0
        item["model_events"] = json.loads(budget["events_json"]) if budget else []
        return item

    def start_budget(self, task_id: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO model_budgets VALUES (?,?,0,'[]')",
                              (task_id, time.time()))

    def list_tasks(self, limit: int, scopes=()) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT id, question, status, mode, created_at, updated_at FROM tasks "
                "WHERE access_scope IS NULL OR access_scope IN (SELECT value FROM json_each(?)) "
                "ORDER BY created_at DESC, id DESC LIMIT ?", (json.dumps(list(scopes)), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def begin_external(self, task_id, kind, operation, name, ceiling):
        """Reserve before I/O and reuse recorded success on graph replay."""
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.check_cancelled(task_id)
            rows = self.conn.execute("""SELECT * FROM external_attempts
                WHERE task_id=? AND kind=? ORDER BY id""", (task_id, kind)).fetchall()
            previous = [row for row in rows if row["operation"] == operation]
            replay = next((row for row in previous if row["status"] in {"completed", "rejected"}), None)
            if replay:
                return None, json.loads(replay["outcome_json"])
            if len(rows) >= ceiling or len(previous) >= 2:
                return None, {"status": "failed", "code": "EXTERNAL_BUDGET_EXHAUSTED"}
            cursor = self.conn.execute("""INSERT INTO external_attempts
                (task_id,kind,operation,name,started_at,status) VALUES (?,?,?,?,?,'reserved')""",
                (task_id, kind, operation, name, now_iso()))
            return cursor.lastrowid, None

    def finish_external(self, attempt, outcome):
        with self.lock, self.conn:
            self.conn.execute("UPDATE external_attempts SET status=?,outcome_json=? WHERE id=?",
                              (outcome["status"], json.dumps(outcome, ensure_ascii=False, allow_nan=False), attempt))

    def external_events(self, task_id):
        with self.lock:
            return [dict(row) for row in self.conn.execute("""SELECT kind,name,started_at,status
                FROM external_attempts WHERE task_id=? ORDER BY id""", (task_id,))]

    def file_by_hash(self, digest: str) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT metadata_json FROM workbench_files WHERE sha256=?", (digest,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_files(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT metadata_json FROM workbench_files ORDER BY rowid DESC").fetchall()
        return [json.loads(row[0]) for row in rows]

    def save_file(self, metadata: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO workbench_files VALUES (?,?,?) "
                              "ON CONFLICT(document_id) DO UPDATE SET metadata_json=excluded.metadata_json",
                              (metadata["document_id"], metadata["sha256"], json.dumps(metadata)))

    def retrieval_options(self, task_id: str) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT options_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row and row[0]:
                options = json.loads(row[0])
                scope = {"document_ids": options["document_ids"], "top_k": options["top_k"]}
                if options.get("feishu_snapshots"):
                    scope["snapshot_ids"] = options["feishu_snapshots"]
                return scope
            excluded = self.conn.execute("SELECT document_id FROM workbench_files").fetchall()
        return {"exclude_document_ids": [row[0] for row in excluded]}

    def reserve_model_call(self, task_id: str, stage: str, max_calls: int,
                           timeout_seconds: float, *, subtask_id: str | None = None,
                           keep_calls: int = 0, reserved_token_units: int = 0,
                           token_ceiling: int = 0, reserved_microusd: int = 0,
                           microusd_ceiling: int = 0) -> tuple[int, float]:
        """Reserve BEFORE network I/O, persist even on crash/failure/resume. No retries."""
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.check_cancelled(task_id)
            self.conn.execute("INSERT OR IGNORE INTO model_budgets VALUES (?,?,0,'[]')",
                              (task_id, time.time()))
            row = self.conn.execute("SELECT * FROM model_budgets WHERE task_id=?", (task_id,)).fetchone()
            remaining = timeout_seconds - (time.time() - row["started"])
            if remaining <= 0:
                raise TimeoutError("TASK_DEADLINE_EXCEEDED")
            if row["calls"] >= max_calls - keep_calls:
                raise ModelCallBudgetExceeded("MODEL_CALL_BUDGET_EXCEEDED")
            number = row["calls"] + 1
            events = json.loads(row["events_json"])
            if token_ceiling or microusd_ceiling:
                charged = usage_charges(events)
                if token_ceiling and charged["token_units_or_reserved"] + reserved_token_units * (
                        1 + keep_calls) > token_ceiling:
                    raise ModelCallBudgetExceeded("MODEL_TOKEN_BUDGET_EXCEEDED")
                if microusd_ceiling and charged["peak_microusd_or_reserved"] + reserved_microusd * (
                        1 + keep_calls) > microusd_ceiling:
                    raise ModelCallBudgetExceeded("MODEL_ESTIMATED_COST_BUDGET_EXCEEDED")
            event = {"call": number, "stage": stage, "status": "reserved", "at": now_iso()}
            if reserved_token_units or reserved_microusd:
                event.update(reserved_token_units=reserved_token_units, reserved_microusd=reserved_microusd)
            if subtask_id is not None:
                event["subtask_id"] = subtask_id
            events.append(event)
            self.conn.execute("UPDATE model_budgets SET calls=?,events_json=? WHERE task_id=?",
                              (number, json.dumps(events), task_id))
        return number, remaining

    def check_task_deadline(self, task_id: str, timeout_seconds: float) -> None:
        self.remaining_seconds(task_id, timeout_seconds)

    def remaining_seconds(self, task_id: str, timeout_seconds: float) -> float:
        with self.lock:
            self.check_cancelled(task_id)
            row = self.conn.execute("SELECT started FROM model_budgets WHERE task_id=?", (task_id,)).fetchone()
        remaining = timeout_seconds - (time.time() - row[0]) if row else timeout_seconds
        if remaining <= 0:
            raise TimeoutError("TASK_DEADLINE_EXCEEDED")
        return remaining

    def finish_model_call(self, task_id: str, number: int, status: str, elapsed: float,
                          usage: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute("SELECT events_json FROM model_budgets WHERE task_id=?", (task_id,)).fetchone()
            events = json.loads(row[0])
            events[number - 1].update(status=status, elapsed_seconds=round(elapsed, 4), **usage)
            self.conn.execute("UPDATE model_budgets SET events_json=? WHERE task_id=?",
                              (json.dumps(events), task_id))

    def register_subtasks(self, task_id: str, specs: list[dict]) -> None:
        with self.lock, self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO research_subtasks VALUES (?,?,?,?,?)",
                [(task_id, spec["id"], index, json.dumps(spec, ensure_ascii=False),
                  '{"status":"pending","generation":-1,"attempts":0,"rounds":[],"sources":[]}')
                 for index, spec in enumerate(specs)],
            )

    def subtasks(self, task_id: str) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM research_subtasks WHERE task_id=? ORDER BY ordinal",
                (task_id,),
            ).fetchall()
        result = []
        for row in rows:
            spec = json.loads(row["spec_json"])
            result.append({"task_id": task_id, **spec, "initial_queries": spec["queries"],
                           **json.loads(row["state_json"])})
        return result

    def subtask_state(self, task_id: str, subtask_id: str) -> dict:
        with self.lock:
            row = self.conn.execute(
                "SELECT state_json FROM research_subtasks WHERE task_id=? AND subtask_id=?",
                (task_id, subtask_id),
            ).fetchone()
        return json.loads(row[0])

    def save_subtask(self, task_id: str, subtask_id: str, state: dict) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE research_subtasks SET state_json=? WHERE task_id=? AND subtask_id=?",
                (json.dumps(state, ensure_ascii=False), task_id, subtask_id),
            )

    def patch_task(self, task_id: str, *, status: str | None = None,
                   phase: str | None = None, report: str | None = None,
                   error_code: str | None | object = _UNSET, sources: list | None = None,
                   trace: list[str] | None = None, tool_errors: list[str] | None = None,
                   evidence_status: str | None = None, research: dict | None = None) -> None:
        fields = {"updated_at": now_iso()}
        if status is not None:
            fields["status"] = status
        if phase is not None:
            fields["phase"] = phase
        if evidence_status is not None:
            fields["evidence_status"] = evidence_status
        if report is not None:
            fields["report"] = report
        if research is not None:
            fields["research_json"] = json.dumps(research, ensure_ascii=False)
        if error_code is not _UNSET:
            fields["error_code"] = error_code
        if sources is not None:
            fields["sources_json"] = json.dumps(sources, ensure_ascii=False)
        if trace is not None:
            fields["trace_json"] = json.dumps(trace, ensure_ascii=False)
        if tool_errors is not None:
            fields["tool_errors_json"] = json.dumps(tool_errors)
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE tasks SET " + ",".join(f"{key}=?" for key in fields)
                + " WHERE id=? AND status<>'cancelled'",
                (*fields.values(), task_id),
            )

    def cancel_task(self, task_id: str) -> str:
        with self.lock, self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            row = self.conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return "missing"
            if row["status"] in {"completed", "failed", "timed_out"}:
                return "finished"
            if row["status"] != "cancelled":
                self.conn.execute("UPDATE tasks SET status='cancelled', phase='cancelled', "
                                  "error_code=NULL, updated_at=? WHERE id=?", (now_iso(), task_id))
            return "cancelled"

    def check_cancelled(self, task_id: str) -> None:
        with self.lock:
            row = self.conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is not None and row["status"] == "cancelled":
            raise TaskCancelled()

    def ingest_text(self, document: IngestText, chunk_size: int = 700) -> tuple[str, int]:
        doc_id = uuid.uuid4().hex
        return doc_id, self.ingest_sections(doc_id, [document], chunk_size)

    @staticmethod
    def _split_document(document: IngestText, chunk_size: int) -> list[str]:
        # Minimal deterministic character chunker; NOT a tokenizer-aware embedding chunker.
        paragraphs = [part.strip() for part in document.content.splitlines() if part.strip()]
        chunks: list[str] = []
        current = ""
        for paragraph in paragraphs:
            for i in range(0, len(paragraph), chunk_size):
                segment = paragraph[i:i + chunk_size]
                if current and len(current) + len(segment) + 1 > chunk_size:
                    chunks.append(current)
                    current = segment
                else:
                    current = (current + "\n" + segment).strip()
        if current:
            chunks.append(current)
        return chunks

    def ingest_sections(self, doc_id: str, documents: list[IngestText], chunk_size: int = 700) -> int:
        chunks = [(item.title, item.source_ref, chunk) for item in documents
                  for chunk in self._split_document(item, chunk_size)]
        with self.lock, self.conn:
            self.conn.executemany(
                "INSERT INTO chunks(chunk_id,doc_id,title,source_ref,content) VALUES (?,?,?,?,?)",
                [(f"{doc_id}-{idx}", doc_id, title, ref, content)
                 for idx, (title, ref, content) in enumerate(chunks)],
            )
        return len(chunks)

    def list_chunks(self, limit: int = 5000, *, document_ids=None, exclude_document_ids=()) -> list[dict]:
        condition, args = "", []
        if document_ids is not None:
            condition = " WHERE doc_id IN (SELECT value FROM json_each(?))"
            args = [json.dumps(document_ids)]
        elif exclude_document_ids:
            condition = " WHERE doc_id NOT IN (SELECT value FROM json_each(?))"
            args = [json.dumps(exclude_document_ids)]
        with self.lock:
            rows = self.conn.execute(
                "SELECT chunk_id, doc_id, title, source_ref, content FROM chunks" + condition
                + " ORDER BY rowid DESC LIMIT ?", (*args, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_documents(self, limit: int) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT doc_id AS document_id, title, source_ref, COUNT(*) AS chunks FROM chunks "
                "GROUP BY doc_id, title, source_ref ORDER BY MAX(rowid) DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]


class ModelCallBudgetExceeded(RuntimeError):
    pass


class TaskCancelled(RuntimeError):
    pass
