"""Run the same DeepSeek cases in a new namespace after evidence-pipeline changes."""

import argparse
import subprocess
import sys
from pathlib import Path

from scripts import context_deepseek_experiment as experiment
from scripts import context_deepseek_results as results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["preflight", "smoke", "verify", "six", "report", *experiment.CASES])
    args = parser.parse_args()
    suffix = {"smoke": "-smoke", "verify": "-smoke-verify"}.get(args.mode, "")
    results.OUT = experiment.OUT = Path("docs/demo/context-evidence-fix" + suffix)
    results.LAB = experiment.LAB = Path("data/context-evidence-fix" + suffix)
    if args.mode == "preflight":
        experiment.preflight()
    elif args.mode in {"smoke", "verify"}:
        experiment.replay("focused")
        results.main()
        if args.mode == "verify":
            run = experiment.read(experiment.OUT / "focused" / "run.json")
            audit = run["task"]["research"]["grounding"]
            if (audit["status"] != "completed" or not any(
                batch["phase"] == "reconcile" and batch["status"] == "completed" for batch in audit["batches"]
            ) or any(claim["verdict"] == "pending" for claim in audit["claims"])):
                raise SystemExit("Smoke verification failed. No six-group run was submitted.")
    elif args.mode == "report":
        results.main()
    elif args.mode == "six":
        for case in experiment.CASES:
            subprocess.run(
                [sys.executable, "-m", "scripts.context_evidence_trial", case], check=True
            )
            data = experiment.read(experiment.OUT / case / "run.json")
            if any(code >= 400 for code in data["transport"]["response_status_codes"]):
                raise SystemExit("DeepSeek API returned an error. No additional group submitted.")
        results.main()
    else:
        experiment.replay(args.mode)


if __name__ == "__main__":
    main()
