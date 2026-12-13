"""Versioned public documentation index and reproducible source locations."""
from __future__ import annotations

import hashlib
import html
import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SourceDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    repository: str = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    version: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=240)
    title: str = Field(min_length=1, max_length=160)
    category: str = Field(min_length=1, max_length=80)
    license: str = Field(min_length=1, max_length=80)
    license_path: str = "LICENSE"
    language: str = Field(default="en", pattern=r"^(en|zh)$")

    @field_validator("path", "license_path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or any(part in {".", ".."} for part in value.split("/")) or "\\" in value:
            raise ValueError("Use a repository-relative path")
        return value

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repository}/blob/{self.revision}/{quote(self.path)}"

    @property
    def raw_url(self) -> str:
        return f"https://raw.githubusercontent.com/{self.repository}/{self.revision}/{quote(self.path)}"

    @property
    def license_url(self) -> str:
        return f"https://github.com/{self.repository}/blob/{self.revision}/{quote(self.license_path)}"

    @property
    def source_key(self) -> str:
        return f"{self.repository}:{self.version}:{self.path}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split_document(raw: str, width: int = 640, *, html_source: bool = False) -> list[dict]:
    """Clean Markdown and AsciiDoc while keeping original 1-based line numbers."""
    parts = []
    lines = raw.splitlines()
    front_matter = bool(lines and lines[0].strip() == "---")
    fenced = False
    comment = False
    heading = ""
    buffer: list[str] = []
    first = last = 0
    length = 0

    def flush():
        nonlocal buffer, length
        if buffer:
            parts.append({"excerpt": "\n".join(buffer), "first_line": first, "last_line": last,
                          "heading": heading})
            buffer = []
            length = 0

    for number, line in enumerate(lines, start=1):
        line = line.strip()
        if front_matter:
            if number > 1 and line in {"---", "..."}:
                front_matter = False
            continue
        if comment:
            if "-->" not in line:
                continue
            line = line.split("-->", 1)[1]
            comment = False
        if "<!--" in line:
            before, tail = line.split("<!--", 1)
            comment = "-->" not in tail
            line = before if comment else before + tail.split("-->", 1)[1]
        if html_source:
            line = re.sub(r"<h([1-6])\b[^>]*>", lambda m: "#" * int(m[1]) + " ", line)
            line = html.unescape(re.sub(r"<[^>]+>", " ", line)).strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not line or line in {"----", "===="} or line.startswith(("<!--", "include::", "image::")):
            continue
        section = re.match(r"^(?:#{1,6}|={1,6})\s+(.+)", line) if not fenced else None
        if section:
            flush()
            heading = section[1].strip()[:160]
            continue
        if not fenced:
            line = re.sub(r"!?\[([^\]]*)\]\([^)]+\)", r"\1", line)
            line = re.sub(r"xref:[^\[]+\[([^\]]*)\]", r"\1", line)
            line = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line)
        while line:
            if length + len(line) + bool(buffer) > width and buffer:
                flush()
            cut = len(line) if len(line) <= width else line.rfind(" ", width // 2, width + 1)
            cut = cut if cut > 0 else width
            segment, line = line[:cut].strip(), line[cut:].strip()
            if not buffer:
                first = number
            last = number
            buffer.append(segment)
            length += len(segment) + 1
            if line:
                flush()
    flush()
    return [part for part in parts if any(character.isalnum() for character in part["excerpt"])]


def search_tokens(value: str) -> list[str]:
    tokens = []
    for word in re.findall(r"[a-z0-9]+(?:[_.+-][a-z0-9]+)*|[\u3400-\u9fff]+", value.casefold()):
        if "\u3400" <= word[0] <= "\u9fff":
            tokens.extend(word[i:i + 2] for i in range(max(1, len(word) - 1)))
        else:
            # Keep component names and version notation searchable alongside the exact form.
            if re.search(r"[_.+-]", word):
                tokens.append("exact" + word.encode("ascii").hex())
                tokens.extend(re.split(r"[_.+-]", word))
            else:
                tokens.append(word)
    return tokens


def indexed_terms(value: str) -> str:
    return " ".join(search_tokens(value))


class CorpusIndex:
    def __init__(self, store):
        self.store = store
        with store.lock, store.conn:
            store.conn.executescript("""
                CREATE TABLE IF NOT EXISTS corpus_documents (
                    document_id TEXT PRIMARY KEY, source_key TEXT UNIQUE NOT NULL,
                    content_hash TEXT UNIQUE NOT NULL, metadata TEXT NOT NULL, chunk_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS corpus_chunks (
                    chunk_id TEXT PRIMARY KEY, document_id TEXT NOT NULL,
                    excerpt TEXT NOT NULL, heading TEXT NOT NULL, first_line INTEGER NOT NULL,
                    last_line INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS corpus_chunks_document ON corpus_chunks(document_id);
                CREATE VIRTUAL TABLE IF NOT EXISTS corpus_fts USING fts5(
                    title, heading, content, chunk_id UNINDEXED, tokenize='unicode61'
                );
            """)

    def matching_documents(self, source_key: str, content_hash: str):
        return self.store.conn.execute(
            "SELECT document_id, source_key, content_hash, metadata, chunk_count FROM corpus_documents "
            "WHERE source_key=? OR content_hash=? ORDER BY source_key<>?",
            (source_key, content_hash, source_key),
        ).fetchall()

    def index(self, source: SourceDocument, raw: bytes, fetched_at: date, vector=None) -> dict:
        content_hash = sha256(raw)
        chunks = split_document(raw.decode("utf-8-sig"), html_source=source.path.endswith(".html"))
        if sum(len(part["excerpt"]) for part in chunks) < 100:
            raise ValueError("CORPUS_DOCUMENT_TOO_SHORT")
        metadata = {**source.model_dump(), "source_url": source.url, "license_url": source.license_url,
                    "fetched_at": fetched_at.isoformat(), "content_sha256": content_hash,
                    "cleaned_sha256": sha256("\n".join(c["excerpt"] for c in chunks).encode())}
        document_id = sha256(f"{source.source_key}\0{source.revision}\0{content_hash}".encode())[:32]
        rows = [dict(chunk, chunk_id=f"rpdoc-{document_id}-{i}", document_id=document_id)
                for i, chunk in enumerate(chunks)]
        if vector is not None:
            with self.store.lock:
                existing = self.matching_documents(source.source_key, content_hash)
            duplicate = next((row for row in existing if row["source_key"] != source.source_key
                              and row["content_hash"] == content_hash), None)
            if duplicate:
                return {"status": "duplicate", "document_id": duplicate["document_id"], "chunks": 0, **metadata}
            # Embedding and database I/O may take seconds. Keep SQLite's write lock out of both.
            vectors = vector.index_corpus_chunks(source, rows)
        else:
            vectors = {"vector_chunks": None}
        with self.store.lock, self.store.conn:
            conn = self.store.conn
            conn.execute("BEGIN IMMEDIATE")
            existing = self.matching_documents(source.source_key, content_hash)
            if any(row["source_key"] != source.source_key and row["content_hash"] == content_hash
                   for row in existing):
                return {"status": "duplicate", "document_id": next(
                    row["document_id"] for row in existing if row["content_hash"] == content_hash),
                    "chunks": 0, **metadata}
            old = existing[0] if existing else None
            if old and old["document_id"] == document_id:
                return {"status": "unchanged", "document_id": document_id,
                        "chunks": old["chunk_count"], **vectors,
                        **json.loads(old["metadata"])}
            if old:
                conn.execute("""DELETE FROM corpus_fts WHERE chunk_id IN
                    (SELECT chunk_id FROM corpus_chunks WHERE document_id=?)""", (old["document_id"],))
                conn.execute("DELETE FROM corpus_chunks WHERE document_id=?", (old["document_id"],))
                conn.execute("DELETE FROM corpus_documents WHERE document_id=?", (old["document_id"],))
            conn.execute("INSERT INTO corpus_documents VALUES (?,?,?,?,?)",
                         (document_id, source.source_key, content_hash,
                          json.dumps(metadata, ensure_ascii=False), len(rows)))
            conn.executemany("INSERT INTO corpus_chunks VALUES (?,?,?,?,?,?)",
                             [(r["chunk_id"], document_id, r["excerpt"], r["heading"],
                               r["first_line"], r["last_line"]) for r in rows])
            conn.executemany("INSERT INTO corpus_fts VALUES (?,?,?,?)",
                             [(indexed_terms(source.title + " " + source.repository),
                               indexed_terms(r["heading"]), indexed_terms(r["excerpt"]), r["chunk_id"])
                              for r in rows])
        return {"status": "updated" if old else "indexed", "document_id": document_id,
                "chunks": len(rows), **vectors, **metadata}

    def documents(self, limit: int = 10000) -> list[dict]:
        with self.store.lock:
            rows = self.store.conn.execute(
                "SELECT * FROM corpus_documents ORDER BY source_key LIMIT ?", (limit,)
            ).fetchall()
        return [{"document_id": r["document_id"], "chunks": r["chunk_count"],
                 **json.loads(r["metadata"])} for r in rows]

    def project_mentions(self, query: str) -> dict[str, list[str]]:
        """Match complete project names from the catalog against the supplied text."""
        normalized_query = " " + re.sub(r"[^a-z0-9]+", " ", query.casefold()).strip() + " "
        with self.store.lock:
            rows = self.store.conn.execute(
                "SELECT document_id, json_extract(metadata, '$.repository') FROM corpus_documents"
            ).fetchall()
        matches = {}
        for document_id, repository in rows:
            owner, project = repository.casefold().split("/", 1)
            if project in {"docs", "documentation"}:
                project = owner.removesuffix("-ai")
            for suffix in ("-docs", "-site", "-website"):
                project = project.removesuffix(suffix)
            name = re.sub(r"[^a-z0-9]+", " ", project).strip()
            if name and f" {name} " in normalized_query:
                matches.setdefault(name, []).append(document_id)
        return matches

    def target_documents(self, query: str) -> list[str]:
        matches = self.project_mentions(query)
        return next(iter(matches.values())) if len(matches) == 1 else []

    def search(self, query: str, limit: int = 10, *, document_ids=None, exclude_document_ids=()) -> list[dict]:
        stop = {"the", "to", "in", "a", "an", "of", "is", "do", "does", "what", "how",
                "with", "when", "and", "for", "which", "on", "can", "的", "和", "是"}
        tokens = [t for t in dict.fromkeys(search_tokens(query)) if t not in stop][:48]
        if not tokens:
            return []
        match = " OR ".join(f'"{token}"' for token in tokens)
        filters, params = [], [match]
        for ids, operator in ((document_ids, "IN"), (exclude_document_ids, "NOT IN")):
            if ids:
                filters.append(f"AND c.document_id {operator} (SELECT value FROM json_each(?))")
                params.append(json.dumps(list(ids)))
        with self.store.lock:
            rows = self.store.conn.execute(f"""
                SELECT c.*, d.metadata, bm25(corpus_fts, 2.0, 2.0, 1.0) AS rank
                FROM corpus_fts JOIN corpus_chunks c ON corpus_fts.chunk_id=c.chunk_id
                JOIN corpus_documents d ON c.document_id=d.document_id
                WHERE corpus_fts MATCH ? {' '.join(filters)}
                ORDER BY rank,c.chunk_id LIMIT ?
            """, (*params, limit)).fetchall()
        return [self.evidence(dict(row), query, -row["rank"]) for row in rows]

    @staticmethod
    def evidence(row: dict, query: str, score: float) -> dict:
        info = json.loads(row["metadata"])
        href = f"{info['source_url']}#L{row['first_line']}-L{row['last_line']}"
        return {"title": info["title"], "locator": href, "excerpt": row["excerpt"],
                "source_type": "local", "retrieved_at": datetime.now(UTC).isoformat(), "query": query,
                "document_id": row["document_id"], "chunk_id": row["chunk_id"], "score": score,
                "source_ref": info["source_url"], "provenance": {**info, "heading": row["heading"],
                    "first_line": row["first_line"], "last_line": row["last_line"]}}

    def enrich(self, candidates: list[dict], query: str) -> list[dict]:
        canonical_ids = [c["chunk_id"].rsplit(":", 1)[-1].split("~", 1)[0] for c in candidates]
        with self.store.lock:
            rows = self.store.conn.execute("""
                SELECT c.*, d.metadata FROM corpus_chunks c JOIN corpus_documents d
                ON c.document_id=d.document_id WHERE c.chunk_id IN (SELECT value FROM json_each(?))
            """, (json.dumps(canonical_ids),)).fetchall()
        by_id = {r["chunk_id"]: dict(r) for r in rows}
        return [self.evidence(by_id[key], query, item["score"])
                for key, item in zip(canonical_ids, candidates, strict=True) if key in by_id]

    def summary(self) -> dict:
        documents = self.documents()
        return {"documents": len(documents), "chunks": sum(d["chunks"] for d in documents),
                "repositories": dict(Counter(d["repository"] for d in documents)),
                "languages": dict(Counter(d["language"] for d in documents))}
