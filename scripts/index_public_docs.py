"""Fetch the pinned manifest and incrementally index official technical documents."""
from __future__ import annotations

import argparse
import json
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx

from research_pilot.config import Settings
from research_pilot.corpus import CorpusIndex, SourceDocument, sha256
from research_pilot.store import LocalStore

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "benchmarks/public_research_v1/sources.json"
MAX_BYTES = 1_500_000


def load_manifest(path: Path) -> list[SourceDocument]:
    config = json.loads(path.read_text("utf-8"))
    rows = []
    for project in config["projects"]:
        fields = {k: v for k, v in project.items() if k != "documents"}
        rows.extend(SourceDocument.model_validate(fields | doc) for doc in project["documents"])
    if len({row.source_key for row in rows}) != len(rows):
        raise ValueError("Manifest contains duplicate source keys")
    return rows


def archive_catalog(directory: Path | None) -> dict:
    catalog = {}
    if directory:
        for archive in sorted(directory.glob("*.zip")):
            with zipfile.ZipFile(archive) as bundle:
                revision = bundle.comment.decode("ascii")
                if re.fullmatch(r"[0-9a-f]{40}", revision):
                    catalog[revision] = archive
    return catalog


def read_archive(archive: Path, source: SourceDocument) -> bytes:
    with zipfile.ZipFile(archive) as bundle:
        members = [m for m in bundle.infolist() if m.filename.partition("/")[2] == source.path]
        if len(members) != 1 or members[0].file_size > MAX_BYTES:
            raise ValueError("Missing, ambiguous or oversize documentation archive member")
        return bundle.read(members[0])


def fetch(client: httpx.Client, source: SourceDocument, cache: Path, offline: bool, archive=None):
    key = sha256(source.raw_url.encode())
    filename = cache / f"{key}.json"
    if filename.exists():
        entry = json.loads(filename.read_text("utf-8"))
        data = entry["raw"].encode("utf-8")
        if sha256(data) != entry["sha256"] or entry["url"] != source.raw_url:
            raise ValueError("Cached source integrity check failed")
        return data, date.fromisoformat(entry["fetched_at"])
    if archive:
        data = read_archive(archive, source)
        fetched_at = date.fromtimestamp(archive.stat().st_mtime)
    elif offline:
        raise FileNotFoundError("Pinned source missing from cache")
    else:
        data = bytearray()
        with client.stream("GET", source.raw_url) as response:
            response.raise_for_status()
            for part in response.iter_bytes():
                data.extend(part)
                if len(data) > MAX_BYTES:
                    raise ValueError("Source exceeds byte limit")
        fetched_at = date.today()
    entry = {"url": source.raw_url, "sha256": sha256(data), "fetched_at": fetched_at.isoformat(),
             "raw": data.decode("utf-8")}
    partial = filename.with_suffix(".partial")
    partial.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
    partial.replace(filename)
    return bytes(data), fetched_at


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--archives", type=Path, help="Read pinned GitHub ZIPs by their commit comment")
    parser.add_argument("--vector", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--retries", type=int, choices=range(4), default=2)
    args = parser.parse_args()
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    sources = load_manifest(args.manifest)[:args.limit]
    archives = archive_catalog(args.archives)
    cfg = Settings.from_env()
    args.cache.mkdir(parents=True, exist_ok=True)
    store = LocalStore(cfg.data_dir / "tasks.sqlite3")
    vector = None
    results, failures = [], []
    started = time.perf_counter()
    retryable = (httpx.TransportError,)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save(complete):
        report = {"requested": len(sources), "processed": len(results) + len(failures),
                  "complete": complete, "summary": index.summary(), "documents": results,
                  "failures": failures, "elapsed_seconds": round(time.perf_counter() - started, 3),
                  "embedding_model": cfg.embedding_model if vector else None,
                  "vector_collection": cfg.vector_collection if vector else None}
        if vector is not None:
            report["vector_work"] = {key: sum(row.get(key) or 0 for row in results)
                                     for key in ("vector_chunks", "vector_reused", "vector_encoded")}
            report["vector_work"]["reused_documents"] = sum(
                bool(row.get("vector_chunks")) and not row.get("vector_encoded") for row in results)
            report["vector_work"]["encoded_documents"] = sum(bool(row.get("vector_encoded")) for row in results)
        partial = args.output.with_suffix(".partial")
        partial.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
        partial.replace(args.output)

    def retry(operation):
        nonlocal vector
        for attempt in range(args.retries + 1):
            try:
                return operation()
            except retryable as exc:
                if attempt == args.retries:
                    raise
                time.sleep(.4 * 2**attempt)
                if vector is not None and not isinstance(exc, httpx.HTTPError) and vector.conn.closed:
                    vector = PgVectorSearch(cfg.postgres_dsn, embedding, cfg.vector_collection, cfg.vector_min_score)

    try:
        index = CorpusIndex(store)
        if args.vector:
            import psycopg

            from research_pilot.vector import PgVectorSearch, create_embedding

            if not cfg.postgres_dsn:
                parser.error("--vector requires RESEARCH_POSTGRES_DSN")
            embedding = create_embedding(cfg.embedding_cache_dir, cfg.embedding_model,
                                         query_instruction=cfg.embedding_query_instruction)
            vector = PgVectorSearch(cfg.postgres_dsn, embedding, cfg.vector_collection, cfg.vector_min_score)
            retryable += (psycopg.OperationalError, psycopg.errors.SerializationFailure)
        with httpx.Client(timeout=httpx.Timeout(24, connect=8), follow_redirects=False,
                          headers={"User-Agent": "ResearchPilot public-documentation benchmark"},
                          limits=httpx.Limits(max_connections=3)) as client, ThreadPoolExecutor(3) as pool:
            downloads = [pool.submit(retry, lambda source=source: fetch(
                client, source, args.cache, args.offline, archives.get(source.revision))) for source in sources]
            for ordinal, (source, future) in enumerate(zip(sources, downloads, strict=True), 1):
                try:
                    raw, fetched_at = future.result()
                    row = retry(lambda s=source, data=raw, date_=fetched_at: index.index(s, data, date_, vector))
                    results.append(row)
                    print(row["status"], source.repository, source.path, row["chunks"], flush=True)
                except (ValueError, OSError, httpx.HTTPError, zipfile.BadZipFile, *retryable) as exc:
                    failures.append({"url": source.url, "error": type(exc).__name__,
                                     "reason": str(exc) if isinstance(exc, ValueError) else None})
                if ordinal % 25 == 0:
                    save(False)
        save(True)
        print(json.dumps(index.summary(), ensure_ascii=False), flush=True)
        return int(bool(failures))
    except KeyboardInterrupt:
        save(False)
        return 130
    finally:
        if vector is not None:
            vector.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
