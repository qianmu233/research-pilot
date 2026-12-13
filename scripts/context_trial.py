"""Offline Qwen. Run each condition in a fresh Python process. Approval is a separate operator action."""

import json
import os
import sys
import time
from pathlib import Path

from scripts.run_skills_demo import load_local_settings, prepare_corpus

DATA = Path(os.getenv("TRIAL_DIR", "data/context-trial")).resolve()


def configure():
    load_local_settings(Path(".env.enterprise-integration-live"))
    os.environ.update(
        RESEARCH_DATA_DIR=str(DATA),
        RESEARCH_MEMORY_ENABLED="1",
        RESEARCH_FEISHU_MODE="off",
        RESEARCH_ERP_MCP_URL="",
        RESEARCH_SANDBOX_ENABLED="0",
        RESEARCH_CORPUS_ENABLED="1",
        RESEARCH_WORKBENCH_MODE="1",
        RESEARCH_EVIDENCE_QUALITY="1",
        OMP_NUM_THREADS="2",
        HF_HUB_OFFLINE="1",
        LANGSMITH_TRACING="false",
    )
    from research_pilot.config import Settings

    settings = Settings.from_env()
    assert settings.model_backend == "ollama" and settings.retrieval_backend == "hybrid"
    prepare_corpus(os.environ["RESEARCH_DEMO_CORPUS"], DATA)
    return settings


def main(mode):
    assert mode in {"seed", "control", "compact", "guided", "focused"}
    os.environ.update(
        RESEARCH_EXPERIENCE="0" if mode in {"control", "compact"} else "1",
        RESEARCH_CONTEXT="0" if mode in {"seed", "control"} else "1",
    )
    settings = configure()
    from research_pilot.runtime import ResearchRuntime
    from research_pilot.schema import CreateTask

    file = DATA / (mode + ".json")
    if file.exists():
        raise FileExistsError(file)
    runtime = ResearchRuntime(settings)
    try:
        docs = [
            x["document_id"]
            for x in runtime.corpus.documents()
            if x["repository"] == "langchain-ai/langgraph"
            and x["path"] == "docs/docs/how-tos/graph-api.md"
        ]
        assert len(docs) == 1
        question = (
            "LangGraph 中 Send 如何实现 map-reduce 动态分发？请举出文档中的示例。"
            if mode == "seed"
            else "LangGraph 如何用 Send 将 subjects 列表动态分发到多个 generateJoke Worker？请说明映射过程。"
        )
        task = CreateTask(
            mode="multi",
            question=question,
            scope="动态分发机制",
            options={
                "memory": True,
                "rounds": 1,
                "supplements": 0,
                "strategy": "controlled",
                "document_ids": docs,
            },
        )
        started = time.monotonic()
        ident = runtime.create_task(task, "Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"])
        print(ident, flush=True)
        runtime.run_task(ident)
        result = runtime.get_task(ident)
        result.pop("access_scope", None)
        result["research"].pop("memory_owner", None)
        report = {
            "pid": os.getpid(),
            "mode": mode,
            "seconds": round(time.monotonic() - started, 3),
            "task": result,
        }
        file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
        print(result["status"], result["trace"], result.get("usage"), result.get("error_code"))
    finally:
        runtime.close()


if __name__ == "__main__":
    main(sys.argv[1])
