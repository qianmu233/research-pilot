"""Run separate real-provider sessions against the pinned public LangGraph corpus."""
import argparse
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from scripts.run_skills_demo import env_values, prepare_corpus


FIRST = "调研 LangGraph Send 如何按运行时列表动态拆分 Map-Reduce 子任务。请明确 Send 调度机制及如何汇总结果。"
SECOND = "LangGraph 采用 Send 并行 Worker 后，单个 Worker 失败时如何使用 Checkpointer 恢复？说明 thread_id、已完成节点复用及外部副作用的重放边界。"


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["first", "review", "approve", "second", "control"])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--approve-id")
    parser.add_argument("--provider", choices=["ollama", "deepseek"], default="deepseek")
    parser.add_argument("--question")
    args = parser.parse_args()
    config = env_values(Path(".env.skills-demo"))
    os.environ.update(RESEARCH_FEISHU_MODE="off", RESEARCH_ERP_MCP_URL="", RESEARCH_SANDBOX_ENABLED="0",
                      RESEARCH_OPERATOR_TOKEN=os.getenv("RESEARCH_OPERATOR_TOKEN") or config["RESEARCH_OPERATOR_TOKEN"],
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    data = args.data.resolve()
    data.mkdir(parents=True, exist_ok=True)
    prepare_corpus(config["RESEARCH_DEMO_CORPUS"], data)
    local = args.provider == "ollama"
    settings = Settings(data_dir=data, workbench_mode=True, corpus_enabled=True, evidence_quality=True,
        memory_enabled=True, memory_backend=os.getenv("RESEARCH_MEMORY_BACKEND", "bge"), memory_token_budget=1200,
        memory_top_k=2, model_backend=args.provider,
        model_name="qwen3:4b-instruct-2507-q4_K_M" if local else "deepseek-flash",
        model_base_url="http://127.0.0.1:11434/v1" if local else "https://api.deepseek.com",
        model_api_key="" if local else os.environ["RESEARCH_OPENAI_API_KEY"],
        model_context_tokens=8192 if local else 24576, model_output_tokens=1536,
        embedding_cache_dir=Path(os.getenv("RESEARCH_EMBEDDING_CACHE_DIR", "data/models")),
        embedding_model="BAAI/bge-small-zh-v1.5", max_model_calls=12, step_timeout_seconds=130 if local else 70,
        max_supplement_rounds=0, task_timeout_seconds=600 if local else 260,
        task_max_token_units=120000, task_max_estimated_usd=0 if local else .10)
    runtime = ResearchRuntime(settings)
    headers = {"Authorization": "Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"]}
    try:
        with TestClient(create_app(runtime)) as client:
            if args.operation in {"review", "approve"}:
                if args.operation == "approve":
                    if not args.approve_id:
                        parser.error("Provide an explicitly reviewed memory ID")
                    first = json.loads((data / "first.json").read_text("utf-8"))
                    item = client.get(f"/api/memories/{args.approve_id}", headers=headers).raise_for_status().json()
                    if (item["source_task_id"] != first["task"]["id"] or item["status"] != "pending"
                            or not all(ref["public"] for ref in item["evidence_refs"])):
                        parser.error("Only a pending candidate from this isolated public demo is eligible")
                    item = client.patch(f"/api/memories/{args.approve_id}", headers=headers,
                        json={"action": "approve"}).raise_for_status().json()
                    write(data / "approval.json", item)
                    print("Approved", item["memory_id"], "from", item["source_task_id"])
                    return
                result = client.get("/api/memories?status=pending", headers=headers).raise_for_status().json()
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return
            first = args.operation == "first"
            wanted = ({"docs/docs/how-tos/graph-api.md"} if first else
                      {"docs/docs/concepts/durable_execution.md", "docs/docs/concepts/persistence.md",
                       "docs/docs/how-tos/graph-api.md"})
            documents = [x for x in runtime.corpus.documents() if x["repository"] == "langchain-ai/langgraph" and x["path"] in wanted]
            if len(documents) != len(wanted):
                parser.error("Pinned public LangGraph evidence is missing")
            payload = {"mode": "multi", "question": args.question or (FIRST if first else SECOND),
                       "scope": "使用固定版本官方文档。聚焦核心机制，结论以本次证据为准。",
                       "options": {"memory": args.operation != "control", "cloud_consent": True,
                                   "rounds": 1, "supplements": 0, "strategy": "controlled",
                                   "document_ids": [x["document_id"] for x in documents]}}
            ident = client.post("/api/tasks", headers=headers, json=payload).raise_for_status().json()["task_id"]
            task = client.get(f"/api/tasks/{ident}", headers=headers).raise_for_status().json()
            report = {"process_id": os.getpid(), "task": task, "selected_documents": documents}
            if args.operation != "control":
                report["memory_view"] = client.get(f"/api/tasks/{ident}/memory", headers=headers).raise_for_status().json()
            write(data / (args.operation + ".json"), report)
            print(task["status"], task["id"], task["trace"], task["usage"])
            if task["status"] != "completed" or not task["research"].get("citation_valid"):
                raise SystemExit("Report not eligible; see recorded run")
            if args.operation == "second" and not task["research"].get("memory", {}).get("used"):
                raise SystemExit("The planner did not report a used memory; see recorded run")
    finally:
        runtime.close()


if __name__ == "__main__":
    main()
