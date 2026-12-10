"""Hard-exit a process after durable Worker results and resume with the same local model."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, ResearchOptions, SubtaskSpec

CRASH_CODE = 73


def create_and_crash(cfg: Settings, marker: Path, strategy: str) -> None:
    runtime = ResearchRuntime(cfg, multi_interrupt_before=["write"])
    try:
        if not runtime.corpus.documents():
            raise RuntimeError("Public corpus is empty")
        request = CreateTask(
            question="依据 LangGraph 官方资料说明同一线程如何通过持久检查点恢复调研。",
            scope="维度：检查点恢复。注明证据缺口。", mode="multi",
            options=ResearchOptions(rounds=1, supplements=0, top_k=3,
                                    strategy=strategy,
                                    cloud_consent=cfg.model_backend == "deepseek", fixed_plan=[
                SubtaskSpec(objective="LangGraph", scope="持久执行", dimensions=["检查点恢复"],
                            constraints=[], queries=["LangGraph persistence checkpointer thread_id"]),
            ] if strategy == "legacy" else None),
        )
        task_id = runtime.create_task(request)
        marker.write_text(task_id, "ascii")
        runtime.run_task(task_id)
        progress = runtime.get_task(task_id)
        if progress["phase"] != "interrupted" or not progress["progress"]["subtasks"]:
            raise RuntimeError(f"Probe did not reach write checkpoint: {progress['status']}")
        runtime.store.patch_task(task_id, status="running", phase="review")
        os._exit(CRASH_CODE)
    finally:
        runtime.close()


def inspect(task: dict) -> dict:
    return {"status": task["status"], "phase": task["phase"], "trace": task["trace"],
            "model_calls": task["model_calls"], "usage": task["usage"],
            "events": task["model_events"], "error_code": task["error_code"],
            "workers": [{"id": worker["subtask_id"], "status": worker["status"],
                         "total_attempts": worker["total_attempts"], "sources": len(worker["sources"]),
                         "rounds": worker["retrieval_rounds"], "fact_ids": [f["id"] for f in worker.get("facts", [])]}
                        for worker in task["progress"]["subtasks"]]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--strategy", choices=("legacy", "controlled"), default="legacy")
    args = parser.parse_args()
    cfg = Settings.from_env()
    if cfg.model_backend not in {"ollama", "deepseek"} or not cfg.corpus_enabled or not cfg.workbench_mode:
        parser.error("Use a structured provider with the public corpus and workbench enabled")
    if cfg.model_backend == "deepseek" and not 0 < cfg.task_max_estimated_usd <= .20:
        parser.error("Paid recovery probe requires an estimated task ceiling up to USD 0.20")
    marker = args.output.with_suffix(".task-id")
    if args.child:
        create_and_crash(cfg, marker, args.strategy)
        return 1
    if args.output.exists() or marker.exists():
        parser.error("Use a fresh output path for each recovery probe")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    process = subprocess.run([sys.executable, "-m", "scripts.probe_public_recovery", "--child",
                              "--output", str(args.output.resolve()), "--strategy", args.strategy],
                             cwd=Path(__file__).resolve().parents[1],
                             timeout=cfg.task_timeout_seconds + 25, check=False)
    if process.returncode != CRASH_CODE:
        raise RuntimeError(f"Expected fault injection exit {CRASH_CODE}, got {process.returncode}")
    task_id = marker.read_text("ascii")
    runtime = ResearchRuntime(cfg)
    try:
        before = inspect(runtime.get_task(task_id))
        runtime.run_task(task_id)
        after = inspect(runtime.get_task(task_id))
        final = runtime.get_task(task_id)
        previous = {(row["stage"], row.get("subtask_id")) for row in before["events"]}
        appended = after["events"][len(before["events"]):]
        result = {"task_id": task_id, "child_exit_code": process.returncode, "strategy": args.strategy,
                  "model": runtime.model_identity, "before": before, "after": after,
                  "same_worker_state": before["workers"] == after["workers"],
                  "old_stages_replayed": [row["stage"] for row in appended
                                         if (row["stage"], row.get("subtask_id")) in previous],
                  "within_budget": after["model_calls"] <= cfg.max_model_calls,
                  "report_quality": final["research"].get("quality"),
                  "report": final["report"], "sources": final["sources"]}
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
        print(f"exit={process.returncode} calls={before['model_calls']}->{after['model_calls']} "
              f"status={after['status']} workers_reused={result['same_worker_state']}", flush=True)
        return int(not (after["status"] == "completed" and result["same_worker_state"]
                       and result["within_budget"] and not result["old_stages_replayed"]))
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
