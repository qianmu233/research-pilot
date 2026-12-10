"""Compare DeepSeek arithmetic with the same questions routed to registered Docker computation."""
import argparse
import base64
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, Field

from research_pilot.config import Settings
from research_pilot.deepseek import DeepSeekStructuredModel
from research_pilot.local_llm import ProviderFailure
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, FileUpload, ResearchOptions
from scripts.verify_sandbox import fixtures, measurements, write_sample


class Answers(BaseModel):
    values: list[float] = Field(min_length=8, max_length=8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not os.getenv("RESEARCH_OPENAI_API_KEY"):
        parser.error("Existing DeepSeek key required")
    operator = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_SANDBOX_ENABLED="1", RESEARCH_WORKBENCH_MODE="1",
                      RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN="1", RESEARCH_MODEL_BACKEND="deepseek",
                      RESEARCH_OPENAI_MODEL="deepseek-flash", RESEARCH_OPENAI_BASE_URL="https://api.deepseek.com",
                      RESEARCH_OPERATOR_TOKEN=operator, RESEARCH_MODEL_OUTPUT_TOKENS="1024",
                      RESEARCH_MODEL_CONTEXT_TOKENS="24576", RESEARCH_TASK_MAX_ESTIMATED_USD="0.02",
                      LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    result = {"model": "deepseek-flash", "direct_retry_limit": 0, "max_output_tokens": 1024, "rows": []}
    with tempfile.TemporaryDirectory(dir=args.output.parent.resolve()) as work:
        os.environ["RESEARCH_DATA_DIR"] = work
        settings = Settings.from_env()
        model = DeepSeekStructuredModel(settings)
        runtime = ResearchRuntime(settings, model=model)
        try:
            for case in fixtures():
                labels = case["table"][0]
                question = (f"Analyze a table with date column {labels[0]}, group column {labels[1]}, "
                            f"numeric value column {labels[2]}, by month. Remove duplicate rows then report row count, "
                            "duplicate count, missing numeric count, overall numeric mean, both group sums in "
                            "alphabetical order then both month sums chronologically. Ignore missing values for sums "
                            "and mean. Report eight numbers.")
                path = write_sample(case, Path(work))
                meta = runtime.sandbox.upload(FileUpload(name=path.name, content_base64=base64.b64encode(
                    path.read_bytes()).decode()))
                started = time.monotonic()
                try:
                    direct, usage = model.generate_multi(Answers, "Calculate directly from the synthetic table. "
                                                         "Return exactly eight numbers in the requested order.",
                                                         {"question": question, "table": case["table"]}, 20)
                    answers, error = direct["values"], None
                except ProviderFailure as exc:
                    answers, usage, error = [], exc.usage, exc.code
                direct_elapsed = round(time.monotonic() - started, 3)
                ident = runtime.create_task(CreateTask(question=question, options=ResearchOptions(
                    skill="data-analysis", analysis_file=meta["file_id"], analysis_model_plan=True, cloud_consent=True)),
                    "Bearer " + operator)
                started = time.monotonic()
                runtime.run_task(ident)
                task = runtime.get_task(ident)
                artifacts = task["research"].get("sandbox", {}).get("files", [])
                actual = (measurements(json.loads(runtime.sandbox.asset(ident, "result.json").read_text("utf-8")), case)
                          if "result.json" in artifacts else [])
                result["rows"].append({"fixture": case["file"], "question": question, "expected": case["expected"],
                                       "direct": {"values": answers, "usage": usage, "calls": 1,
                                                  "elapsed_s": direct_elapsed, "error": error},
                                       "sandbox": {"values": actual, "usage": task["usage"], "events": task["model_events"],
                                                   "calls": task["model_calls"], "tool_calls": task["external_calls"],
                                                   "elapsed_s": round(time.monotonic() - started, 3),
                                                   "status": task["status"], "error": task["error_code"],
                                                   "source": task["research"].get("sandbox"), "trace": task["trace"]}})
        finally:
            runtime.close()
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print([(row["fixture"], row["direct"]["values"] == row["expected"], row["sandbox"]["values"] == row["expected"])
           for row in result["rows"]])


if __name__ == "__main__":
    main()
