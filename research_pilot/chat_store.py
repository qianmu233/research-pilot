"""Private chat history in the existing workspace SQLite database."""
import json
import time
import uuid

from fastapi import HTTPException

from .store import now_iso

LEASE_SECONDS = 150
LIST_PAGE = 40


class ChatHistory:
    def __init__(self, store, user_id):
        self.store = store
        self.user_id = user_id

    def list(self, search, offset):
        with self.store.lock:
            pattern = "%" + search.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            rows = self.store.conn.execute("""
                SELECT c.id,c.title,c.created_at,c.updated_at,c.model_id FROM chat_conversations c
                WHERE c.user_id=? AND (?='' OR lower(c.title) LIKE ? ESCAPE '\\' OR EXISTS (
                    SELECT 1 FROM chat_messages m WHERE m.conversation_id=c.id AND lower(m.content) LIKE ? ESCAPE '\\'
                )) ORDER BY c.updated_at DESC,c.id LIMIT ? OFFSET ?
            """, (self.user_id, search, pattern, pattern, LIST_PAGE + 1, offset)).fetchall()
        return {"items": [dict(row) for row in rows[:LIST_PAGE]], "more": len(rows) > LIST_PAGE}

    def own(self, db, ident):
        row = db.execute("SELECT id,title,created_at,updated_at,model_id FROM chat_conversations "
                         "WHERE id=? AND user_id=?", (ident, self.user_id)).fetchone()
        if row is None:
            raise HTTPException(404, "CHAT_NOT_FOUND")
        return dict(row)

    def reap(self, db, ident):
        db.execute("UPDATE chat_messages SET status='stopped',lease_until=0 "
                   "WHERE conversation_id=? AND status='generating' AND lease_until<=?", (ident, time.time()))

    @staticmethod
    def unpack(row):
        item = dict(row)
        item["metadata"] = json.loads(item.pop("metadata_json"))
        item.pop("lease_until", None)
        return item

    def messages(self, db, ident, before=None):
        rows = db.execute("SELECT * FROM chat_messages WHERE conversation_id=? AND ordinal<? "
                          "ORDER BY ordinal DESC LIMIT 61", (ident, before if before is not None else 100000)).fetchall()
        return [self.unpack(row) for row in reversed(rows[:60])], len(rows) > 60

    def detail(self, ident, before=None):
        with self.store.lock, self.store.conn as db:
            item = self.own(db, ident)
            self.reap(db, ident)
            items, more = self.messages(db, ident, before)
        return {**item, "messages": items, "more": more}

    def rename(self, ident, title):
        with self.store.lock, self.store.conn as db:
            self.own(db, ident)
            db.execute("UPDATE chat_conversations SET title=? WHERE id=? AND user_id=?",
                       (title, ident, self.user_id))
            return self.own(db, ident)

    def delete(self, ident=None):
        with self.store.lock, self.store.conn as db:
            db.execute("BEGIN IMMEDIATE")
            if ident:
                self.own(db, ident)
            clause, params = ("user_id=? AND id=?", (self.user_id, ident)) if ident else ("user_id=?", (self.user_id,))
            db.execute(f"DELETE FROM chat_messages WHERE conversation_id IN "
                       f"(SELECT id FROM chat_conversations WHERE {clause})", params)
            db.execute(f"DELETE FROM chat_conversations WHERE {clause}", params)

    def begin(self, ident, content, metadata, answer_meta, model_id, *, regenerate=False):
        now = now_iso()
        with self.store.lock, self.store.conn as db:
            db.execute("BEGIN IMMEDIATE")
            if ident:
                item = self.own(db, ident)
                self.reap(db, ident)
                previous, _ = self.messages(db, ident)
            else:
                ident = uuid.uuid4().hex
                title = " ".join(content.split())
                title = title[:30] + ("…" if len(title) > 30 else "")
                db.execute("INSERT INTO chat_conversations VALUES(?,?,?,?,?,?)",
                           (ident, self.user_id, title, now, now, model_id))
                item, previous = self.own(db, ident), []
            if previous and previous[-1]["status"] == "generating":
                raise HTTPException(409, "CHAT_ALREADY_GENERATING")
            if regenerate:
                if len(previous) < 2 or previous[-1]["metadata"].get("route") != "chat":
                    raise HTTPException(409, "CHAT_REGENERATE_UNAVAILABLE")
                question = previous[-2]
                assistant = previous[-1]
                replacement = uuid.uuid4().hex
                db.execute("UPDATE chat_messages SET id=?,content='',created_at=?,status='generating',metadata_json=?,"
                           "lease_until=? WHERE id=?",
                           (replacement, now, json.dumps(answer_meta), time.time() + LEASE_SECONDS, assistant["id"]))
                assistant = {"id": replacement}
                previous = previous[:-2]
            else:
                ordinal = previous[-1]["ordinal"] + 1 if previous else 1
                if ordinal > 2000:
                    raise HTTPException(409, "CHAT_CONVERSATION_LIMIT")
                ids = [uuid.uuid4().hex, uuid.uuid4().hex]
                db.executemany("INSERT INTO chat_messages VALUES(?,?,?,?,?,?,?,?,?)", (
                    (ids[0], ident, ordinal, "user", content, now, "completed", json.dumps(metadata), 0),
                    (ids[1], ident, ordinal + 1, "assistant", "", now, "generating",
                     json.dumps(answer_meta), time.time() + LEASE_SECONDS),
                ))
                rows = db.execute("SELECT * FROM chat_messages WHERE conversation_id=? AND ordinal>=? ORDER BY ordinal",
                                  (ident, ordinal)).fetchall()
                question, assistant = map(self.unpack, rows)
            db.execute("UPDATE chat_conversations SET updated_at=?,model_id=COALESCE(?,model_id) WHERE id=?",
                       (now, model_id, ident))
            assistant = self.unpack(db.execute("SELECT * FROM chat_messages WHERE id=?", (assistant["id"],)).fetchone())
        return {**item, "updated_at": now, "model_id": model_id or item["model_id"]}, question, assistant, previous

    def save(self, ident, message, content, status, metadata):
        lease = time.time() + LEASE_SECONDS if status == "generating" else 0
        with self.store.lock, self.store.conn as db:
            result = db.execute(
                "UPDATE chat_messages SET content=?,status=?,metadata_json=?,lease_until=? "
                "WHERE id=? AND status='generating' AND conversation_id IN "
                "(SELECT id FROM chat_conversations WHERE id=? AND user_id=?)",
                (content, status, json.dumps(metadata, ensure_ascii=False), lease, message, ident, self.user_id))
            if result.rowcount and status != "generating":
                db.execute("UPDATE chat_conversations SET updated_at=? WHERE id=?", (now_iso(), ident))
        return bool(result.rowcount)
