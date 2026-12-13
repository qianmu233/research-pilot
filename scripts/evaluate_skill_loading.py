"""Use one corpus, fixed tasks, and bounded real models for a skill disclosure ablation."""
import argparse
import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, FileUpload, ResearchOptions

CASES = (
    ("technology-research", "做技术选型，比较 FastAPI 和 LangGraph 的后台任务及持久执行责任边界。",
     "维度：后台任务、持久执行。", ("FastAPI", "LangGraph")),
    ("academic-research", "根据导入的原始 RAG 论文综述其检索方法，区分序列级和 token 级并说明实验指标。",
     "维度：检索方法、实验指标。", ("sequence", "token")),
    ("technology-research", "对 Kafka 和 RabbitMQ 做技术选型，比较消费确认的语义与适用条件。",
     "维度：消费确认、适用条件。", ("Kafka", "RabbitMQ")),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--paper", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not os.getenv("RESEARCH_OPENAI_API_KEY"):
        parser.error("Existing DeepSeek key required")
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_MODEL_BACKEND="deepseek", RESEARCH_WORKBENCH_MODE="1",
                      RESEARCH_CORPUS_ENABLED="1", RESEARCH_EVIDENCE_QUALITY="1", RESEARCH_CORPUS_TARGETING="1",
                      RESEARCH_OPENAI_MODEL="deepseek-flash", RESEARCH_OPENAI_BASE_URL="https://api.deepseek.com",
                      RESEARCH_MAX_MODEL_CALLS="8", RESEARCH_MAX_SOURCES="8", RESEARCH_MODEL_CONTEXT_TOKENS="24576",
                      RESEARCH_MODEL_OUTPUT_TOKENS="1280", RESEARCH_TASK_MAX_ESTIMATED_USD="0.08",
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    pdf = args.paper.read_bytes()
    output = {"provider": "DeepSeek Flash", "model_alias": "deepseek-flash", "output_tokens": 1280,
              "max_model_calls": 8, "per_task_estimated_usd_ceiling": .08, "routing_model_calls": 0,
              "academic_source": "https://arxiv.org/abs/2005.11401v4", "paper_sha256": hashlib.sha256(pdf).hexdigest(),
              "rows": []}
    for index, (skill, question, scope, anchors) in enumerate(CASES, 1):
        for mode in (("preload", "progressive") if index % 2 else ("progressive", "preload")):
            with tempfile.TemporaryDirectory(dir=args.output.parent.resolve()) as data:
                db_path = Path(data) / "tasks.sqlite3"
                with (sqlite3.connect(args.corpus.resolve().as_uri() + "?mode=ro", uri=True) as source,
                      sqlite3.connect(db_path) as dest):
                    source.backup(dest)
                source.close()
                dest.close()
                os.environ.update(RESEARCH_SKILL_CONTEXT=mode, RESEARCH_DATA_DIR=data)
                runtime = ResearchRuntime(Settings.from_env())
                try:
                    docs = []
                    if skill == "academic-research":
                        file = runtime.upload_file(FileUpload(name="Lewis-arXiv-2005.11401v4.pdf",
                                                              content_base64=base64.b64encode(pdf).decode()))
                        if file["status"] != "ready":
                            raise RuntimeError(file.get("error", "PAPER_INGEST_FAILED"))
                        docs = [file["document_id"]]
                    req = CreateTask(question=question, scope=scope, mode="multi", options=ResearchOptions(
                        strategy="controlled", skill=skill, document_ids=docs, cloud_consent=True))
                    started = time.monotonic()
                    ident = runtime.create_task(req)
                    runtime.run_task(ident)
                    task = runtime.get_task(ident)
                    info = task["research"]
                    report = task.get("report") or ""
                    output["rows"].append({"case": index, "arm": mode, "skill": skill, "question": question,
                                           "status": task["status"], "quality": info.get("quality"),
                                           "error": task["error_code"], "elapsed": round(time.monotonic()-started, 3),
                                           "model_calls": task["model_calls"], "usage": task["usage"],
                                           "skill_context_bytes": info.get("skill", {}).get("prompt_bytes"),
                                           "context_resources": [r["path"] for r in info.get("skill", {}).get(
                                               "prompt", {}).get("resources", [])],
                                           "source_count": len(task["sources"]), "citation_valid": info.get("citation_valid"),
                                           "anchor_hits": [a for a in anchors if a.casefold() in report.casefold()],
                                           "trace": task["trace"], "events": task["model_events"], "report": report})
                finally:
                    runtime.close()
            args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
            print(index, mode, output["rows"][-1]["status"], flush=True)


if __name__ == "__main__":
    main()
