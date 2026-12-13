"""One real-model planning call. Uses public fixture text and no Feishu transport."""
import argparse
import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    token = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_FEISHU_MODE="mock", RESEARCH_WORKBENCH_MODE="1", RESEARCH_OPERATOR_TOKEN=token,
                      RESEARCH_ERP_MCP_URL="", RESEARCH_SANDBOX_ENABLED="0", RESEARCH_MAX_MODEL_CALLS="3",
                      RESEARCH_MODEL_OUTPUT_TOKENS="256", RESEARCH_MODEL_CONTEXT_TOKENS="4096",
                      RESEARCH_STEP_TIMEOUT_SECONDS="90",
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    os.environ["RESEARCH_TASK_MAX_ESTIMATED_USD"] = ".015" if os.getenv("RESEARCH_MODEL_BACKEND") == "deepseek" else "0"
    with TemporaryDirectory() as data:
        os.environ["RESEARCH_DATA_DIR"] = data
        settings = Settings.from_env()
        if settings.model_backend not in {"ollama", "deepseek"}:
            parser.error("Select an approved Ollama or DeepSeek profile")
        runtime = ResearchRuntime(settings)
        try:
            ident = runtime.create_task(CreateTask(question="调研公开历史零售销售趋势，然后将报告发布到飞书并登记多维表格。",
                                         options=ResearchOptions(feishu_agent=True, cloud_consent=True)),
                                        "Bearer " + token)
            plan = runtime.plan_feishu(runtime.store.task(ident))
            events = runtime.store.task(ident)["model_events"]
            report = {"provider": settings.model_backend, "model": settings.model_name, "plan": plan,
                      "model_events": events, "feishu_requests": 0}
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
            assert plan["operation"] == "publish_and_register" and len(events) == 1, plan
        finally:
            runtime.close()


if __name__ == "__main__":
    main()
