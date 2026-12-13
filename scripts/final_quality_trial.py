"""Frozen public-document trials. Never retry or overwrite a started run."""
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts import context_deepseek_experiment as trial

HOLDOUT = {
    "defer": ("LangGraph Python 图里并行分支长短不同时，defer=True 如何改变节点执行时机？举例说明。",
              "并行分支的执行顺序"),
    "retry": ("LangGraph Python 如何为数据库节点与模型节点分别设置不同的 RetryPolicy？请说明示例中的条件。",
              "节点重试策略"),
}
RUN = os.getenv("RP_QUALITY_RUN", "final-quality")
if not re.fullmatch(r"final-quality(?:-[a-zA-Z0-9_-]+)?", RUN):
    raise ValueError("Use a fresh final-quality-<suffix> namespace")
trial.OUT = Path("docs/demo") / RUN
trial.LAB = Path("data") / RUN


def main(mode):
    if mode == "preflight":
        if trial.OUT.exists() or trial.LAB.exists():
            raise SystemExit("Use a fresh RP_QUALITY_RUN")
        trial.preflight()
        return
    if not (trial.OUT / "preflight.json").exists():
        raise SystemExit("Run preflight first")
    if mode == "batch":
        gate = trial.read(trial.OUT / "gate/focused/run.json")["task"]["research"]
        if not gate.get("report_revision", {}).get("accepted") or gate["grounding"]["status"] != "completed":
            raise SystemExit("Gate did not demonstrate verified revision")
        for name in [*trial.CASES, *HOLDOUT]:
            subprocess.run([sys.executable, "-B", "-m", "scripts.final_quality_trial", name], check=True)
        return
    if mode.startswith("probe-"):
        mode = mode.removeprefix("probe-")
        assert mode in {"control", "compact"}
        trial.OUT /= "probe"
        trial.LAB /= "probe"
    if mode in ("pilot", "verify", "gate"):
        trial.OUT /= mode
        trial.LAB /= mode
        mode = "control" if mode == "verify" else "focused"
    assert mode in trial.CASES or mode in HOLDOUT
    if mode in HOLDOUT:
        trial.LAB /= "holdout"
    trial.replay(mode, calls=16, independent=HOLDOUT.get(mode), supplements=1)
    run = trial.read(trial.OUT / mode / "run.json")
    assert all(code == 200 for code in run["transport"]["response_status_codes"])
    assert run["task"]["status"] == "completed"


if __name__ == "__main__":
    main(sys.argv[1])
