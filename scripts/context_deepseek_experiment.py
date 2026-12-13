"""Replay six saved Qwen conditions with the existing DeepSeek provider and current graph."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.corpus import CorpusIndex
from research_pilot.store import LocalStore, usage_charges
from scripts.run_skills_demo import env_values, prepare_corpus

HISTORY = Path("data/context-trial")
BASELINE = Path("docs/demo/context/runs.json")
APPROVAL = Path("docs/demo/context/approval.json")
OUT = Path("docs/demo/context-deepseek")
LAB = Path("data/context-deepseek")
CONFIG = Path(".env.enterprise-integration-live")
TASK_BUDGET = 0.055

CASES = {
    "seed": (HISTORY / "seed.json", False, True, 0),
    "control": (HISTORY / "control.json", False, False, 0),
    "compact": (HISTORY / "compact.json", True, False, 0),
    "guided": (HISTORY / "guided.json", True, True, 1),
    "focused_encoding_error": (HISTORY / "focused.json", True, True, 2),
    "focused": (Path("data/context-replication/focused.json"), True, True, 2),
}

RETRIEVAL_ENV = (
    "RESEARCH_POSTGRES_DSN",
    "RESEARCH_VECTOR_COLLECTION",
    "RESEARCH_VECTOR_MIN_SCORE",
    "RESEARCH_EMBEDDING_CACHE_DIR",
    "RESEARCH_EMBEDDING_MODEL",
    "RESEARCH_EMBEDDING_QUERY_INSTRUCTION",
    "RESEARCH_MEMORY_BACKEND",
)


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf8", newline="\n")


def validate_history():
    baseline = read(BASELINE)
    manifest = {}
    for mode, (path, compact, experience, snapshot) in CASES.items():
        task = read(path)["task"]
        saved = baseline[mode]
        for field in ("question", "scope"):
            assert task[field] == saved[field], mode
        assert task["id"] == saved["task"] and task["budget"]["max_model_calls"] == 12, mode
        assert task["usage"] == saved["usage"], mode
        opts = task["options"]
        assert (
            opts["document_ids"],
            opts["top_k"],
            opts["rounds"],
            opts["supplements"],
            opts["strategy"],
        ) == (["df200b817386cfeeecfbbe7f624f5e38"], 5, 1, 0, "controlled"), mode
        assert not any(opts[k] for k in ("use_erp", "feishu_snapshots", "analysis_file")), mode
        manifest[mode] = {
            "source_task": task["id"],
            "context": compact,
            "experience_enabled": experience,
            "approved_experience_snapshot": snapshot,
        }
    return manifest


def settings_for(case, *, preflight=False, calls=12):
    _, context, experience, _ = CASES.get(case, CASES["compact"])
    # Load only public-retrieval settings from local config. The API credential is environment-only.
    config = env_values(CONFIG)
    for name in RETRIEVAL_ENV:
        if name in config:
            os.environ[name] = config[name]
        else:
            os.environ.pop(name, None)
    os.environ.pop("RESEARCH_MEMORY_IDENTITIES", None)
    os.environ.update(
        RESEARCH_DATA_DIR=str((LAB / case).resolve()),
        RESEARCH_WORKBENCH_MODE="1",
        RESEARCH_CORPUS_ENABLED="1",
        RESEARCH_EVIDENCE_QUALITY="1",
        RESEARCH_RETRIEVAL_BACKEND="hybrid",
        RESEARCH_MEMORY_ENABLED="1",
        RESEARCH_MODEL_BACKEND="deepseek",
        RESEARCH_OPENAI_MODEL="deepseek-flash",
        RESEARCH_OPENAI_BASE_URL="https://api.deepseek.com",
        RESEARCH_SEARCH_BACKEND="none",
        RESEARCH_MODEL_CONTEXT_TOKENS="8192",
        RESEARCH_MODEL_OUTPUT_TOKENS="1536",
        RESEARCH_TASK_TIMEOUT_SECONDS="600",
        RESEARCH_STEP_TIMEOUT_SECONDS="135",
        RESEARCH_MAX_MODEL_CALLS=str(calls),
        RESEARCH_TASK_MAX_TOKEN_UNITS="120000",
        RESEARCH_TASK_MAX_ESTIMATED_USD=str(TASK_BUDGET),
        RESEARCH_FEISHU_MODE="off",
        RESEARCH_ERP_MCP_URL="",
        RESEARCH_ANALYTICS_ENABLED="0",
        RESEARCH_PLATFORM_ENABLED="0",
        RESEARCH_SKILLS_ENABLED="0",
        RESEARCH_SANDBOX_ENABLED="0",
        RESEARCH_CONTEXT=str(int(context)),
        RESEARCH_EXPERIENCE=str(int(experience)),
        RESEARCH_CORPUS_TARGETING="0",
        RESEARCH_CORPUS_RERANK="0",
        RESEARCH_RETRIEVAL_TOP_K="5",
        RESEARCH_MAX_ROUNDS="2",
        RESEARCH_MAX_SOURCES="10",
        RESEARCH_MAX_SUPPLEMENT_ROUNDS="1",
        RESEARCH_MIN_EVIDENCE="2",
        RESEARCH_MULTI_MAX_SUBTASKS="4",
        RESEARCH_MULTI_MAX_CONCURRENCY="3",
        RESEARCH_MEMORY_TOP_K="4",
        RESEARCH_MEMORY_TOKEN_BUDGET="1024",
        RESEARCH_CACHE="1",
        HF_HUB_OFFLINE="1",
        OMP_NUM_THREADS="2",
        LANGSMITH_TRACING="false",
        LANGCHAIN_TRACING_V2="false",
    )
    # Use the trial's identity scope, so the public reviewed strategy can be replayed.
    os.environ["RESEARCH_OPERATOR_TOKEN"] = config["RESEARCH_OPERATOR_TOKEN"]
    if preflight:
        return
    # One fixture per case; older checkpoints, reports and model response caches stay outside.
    settings = Settings.from_env()
    settings.validate()
    prepare_corpus(HISTORY / "tasks.sqlite3", settings.data_dir)
    return settings


def seed_approval(runtime, snapshot):
    if not snapshot:
        return
    approved = read(APPROVAL)
    ident = approved["experience_id"]
    ex = runtime.memory_flow.experiences
    actor = runtime.memory_auth.resolve("Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"])
    scope = actor.task_scope()
    with sqlite3.connect(
        (HISTORY / "memory.sqlite3").resolve().as_uri() + "?mode=ro", uri=True
    ) as original:
        record = original.execute(
            "SELECT scope,signature,embedding,model FROM strategies WHERE id=?", (ident,)
        ).fetchone()
    assert record is not None and record[0] == scope
    approval_state = {**approved}
    if snapshot == 2:
        approval_state.update(confidence=0.36, failure_count=1)
    with ex.lock, ex.db:
        assert not ex.db.execute("SELECT 1 FROM strategies LIMIT 1").fetchone()
        ex.db.execute(
            "INSERT INTO strategies VALUES (?,?,?,?,?,?)",
            (ident, scope, record[1], json.dumps(approval_state), record[2], record[3]),
        )


def public_corpus(docs, document_ids):
    selected = [doc for doc in docs if doc["document_id"] in document_ids]
    assert len(selected) == len(document_ids)
    assert all(
        doc["repository"] == "langchain-ai/langgraph"
        and doc["revision"] == "c4144bb48f97e6afeaa002de318580cc41c19893"
        and doc["path"] == "docs/docs/how-tos/graph-api.md"
        for doc in selected
    )
    identities = [(doc["document_id"], doc["content_sha256"], doc["chunks"]) for doc in docs]
    return selected, hashlib.sha256(json.dumps(identities).encode()).hexdigest()


def preflight():
    settings_for("seed", preflight=True)
    source = (HISTORY / "tasks.sqlite3").resolve()
    db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    try:
        raw_rows = db.execute(
            "SELECT document_id, metadata, chunk_count FROM corpus_documents ORDER BY source_key"
        ).fetchall()
        documents = [
            {**json.loads(metadata), "document_id": ident, "chunks": chunks}
            for ident, metadata, chunks in raw_rows
        ]
    finally:
        db.close()

    trial_fixture, digest = public_corpus(documents, ["df200b817386cfeeecfbbe7f624f5e38"])
    import psycopg
    from pgvector.psycopg import register_vector

    from research_pilot.vector import create_embedding

    embedding = create_embedding(
        Path(os.environ["RESEARCH_EMBEDDING_CACHE_DIR"]),
        os.environ["RESEARCH_EMBEDDING_MODEL"],
        query_instruction=os.getenv("RESEARCH_EMBEDDING_QUERY_INSTRUCTION") == "1",
    )
    vector = embedding.query("LangGraph Send subjects generateJoke Worker")
    assert embedding.dimensions == 512
    with psycopg.connect(os.environ["RESEARCH_POSTGRES_DSN"], connect_timeout=5) as pg:
        pg.execute("SET TRANSACTION READ ONLY")
        pg.execute("SET LOCAL statement_timeout = '10s'")
        register_vector(pg)
        revision = pg.execute(
            """
            SELECT COUNT(*), md5(string_agg(chunk_id || ':' || xmin::text, ','
                 ORDER BY chunk_id COLLATE "C"))
            FROM researchpilot_vector_chunks_512
            WHERE collection=%s AND doc_id=%s
            """,
            (os.environ["RESEARCH_VECTOR_COLLECTION"], trial_fixture[0]["document_id"]),
        ).fetchone()
        top = pg.execute(
            """
            SELECT chunk_id FROM researchpilot_vector_chunks_512 WHERE collection=%s AND doc_id=%s
            ORDER BY embedding <=> %s, source_ref, chunk_id LIMIT 5
            """,
            (os.environ["RESEARCH_VECTOR_COLLECTION"], trial_fixture[0]["document_id"], vector),
        ).fetchall()
    assert revision[0] and len(top) == 5
    report = {
        "at": datetime.now(UTC).isoformat(),
        "cases": validate_history(),
        "fixture": trial_fixture,
        "public_vector_check": {
            "dimension": embedding.dimensions,
            "indexed_chunks": revision[0],
            "index_stamp": revision[1],
            "top5": [item[0] for item in top],
        },
        "corpus_manifest_sha256": digest,
        "documents": len(documents),
        "api_key_present": bool(os.getenv("RESEARCH_OPENAI_API_KEY", "").strip()),
        "model": "deepseek-flash",
        "max_calls_per_task": 12,
        "max_calls": 72,
        "usd_budget_per_task": TASK_BUDGET,
        "usd_budget_total": 0.33,
    }
    write(OUT / "preflight.json", report)
    print(
        "Preflight: six fixture records, public corpus manifest, API environment variable",
        "present" if report["api_key_present"] else "missing",
    )


def replay(case, *, calls=12, independent=None, supplements=0):
    if not os.getenv("RESEARCH_OPENAI_API_KEY", "").strip():
        raise SystemExit("RESEARCH_OPENAI_API_KEY is absent. No model call was made.")
    import httpx

    from research_pilot.deepseek import DeepSeekStructuredModel
    from research_pilot.runtime import ResearchRuntime
    from research_pilot.schema import CreateTask

    output = OUT / case
    lab = LAB / case
    validate_history()
    if lab.exists() or output.exists():
        raise SystemExit(
            "Case already initialized. Inspect its checkpoint and ledger before any retry."
        )
    fixture = "compact" if independent else case
    settings = settings_for(case, calls=calls)
    task0 = read(CASES[fixture][0])["task"]
    task0["options"].update(model_calls=calls, supplements=supplements)
    if independent:
        task0.update(id=None, question=independent[0], scope=independent[1])
    with LocalStoreForPreflight(settings.data_dir / "tasks.sqlite3") as store:
        selected, digest = public_corpus(
            CorpusIndex(store).documents(), task0["options"]["document_ids"]
        )
    requests_sent = []
    responses = []

    def track_request(request):
        requests_sent.append({"method": request.method, "path": request.url.path})

    def track_response(response):
        responses.append(response.status_code)

    client = httpx.Client(
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [track_request], "response": [track_response]},
    )
    runtime = None
    try:
        runtime = ResearchRuntime(
            settings, model=DeepSeekStructuredModel(settings, http_client=client)
        )
        seed_approval(runtime, CASES[fixture][3])
        # Cloud consent is required by the existing API. Only vetted public data and the explicit
        # reviewed public strategy are in the isolated store.
        options = {
            **task0["options"],
            "cloud_consent": True,
            "memory_cloud_consent": bool(CASES[fixture][3]),
        }
        task = CreateTask(
            mode=task0["mode"], question=task0["question"], scope=task0["scope"], options=options
        )
        started = time.monotonic()
        task_id = runtime.create_task(task, "Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"])
        print(case, task_id, flush=True)
        runtime.run_task(task_id)
        elapsed = round(time.monotonic() - started, 3)
        result = runtime.get_task(task_id)
        result.pop("access_scope", None)
        result["research"].pop("memory_owner", None)
        budget = usage_charges(result["model_events"])
        payload = {
            "role": case,
            "from_qwen_task": task0["id"],
            "started_process": os.getpid(),
            "wall_seconds": elapsed,
            "corpus_manifest": digest,
            "selected_documents": selected,
            "budget_charges": budget,
            "transport": {"requests": requests_sent, "response_status_codes": responses},
            "task": result,
        }
        write(output / "run.json", payload)
        markdown = result["report"]
        if markdown:
            (output / "report.md").write_text(markdown + "\n", "utf8", newline="\n")
        print(
            case,
            result["status"],
            result["research"].get("quality"),
            result["model_calls"],
            result.get("error_code"),
            elapsed,
            flush=True,
        )
    finally:
        if runtime is not None:
            runtime.close()
        client.close()


class LocalStoreForPreflight:
    def __init__(self, path):
        self.store = LocalStore(path)

    def __enter__(self):
        return self.store

    def __exit__(self, *_exc):
        self.store.close()


def run_all():
    if not os.getenv("RESEARCH_OPENAI_API_KEY", "").strip():
        raise SystemExit("RESEARCH_OPENAI_API_KEY is absent. No model call was made.")
    if any((LAB / case).exists() or (OUT / case).exists() for case in CASES):
        raise SystemExit(
            "Suite already started. Check existing ledgers before running any outstanding case."
        )
    fatal = {"MODEL_AUTHENTICATION_FAILED", "MODEL_PERMISSION_DENIED", "MODEL_HTTP_ERROR"}
    try:
        for case in CASES:
            subprocess.run(
                [sys.executable, "-m", "scripts.context_deepseek_experiment", case], check=True
            )
            task = read(OUT / case / "run.json")["task"]
            if task.get("error_code") in fatal or any(
                e.get("error_code") in fatal for e in task["model_events"]
            ):
                raise SystemExit(
                    "DeepSeek rejected the request. Remaining cases were not submitted."
                )
    finally:
        subprocess.run([sys.executable, "-m", "scripts.context_deepseek_results"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["preflight", "all", *CASES])
    mode = parser.parse_args().mode
    if mode == "preflight":
        preflight()
    elif mode == "all":
        run_all()
    else:
        replay(mode)


if __name__ == "__main__":
    main()
