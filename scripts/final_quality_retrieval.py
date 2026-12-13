"""Read-only diagnostic of the historical missed code block. No model generation."""
from pathlib import Path
import re

from research_pilot.runtime import ResearchRuntime
from scripts import context_deepseek_experiment as trial
from scripts.context_evidence_metrics import FROZEN_EXAMPLE


def main():
    root = Path("docs/demo")
    trial.LAB = Path("data/final-quality/diagnose")
    old = trial.read(root / "context-evidence-fix/control/run.json")["task"]
    new = trial.read(root / "final-quality/control/run.json")["task"]
    assert old["question"] == new["question"]
    queries = list(dict.fromkeys([
        *(q for task in (old, new) for sub in task["progress"]["subtasks"] for q in sub["initial_queries"]),
        " ".join(re.findall(r"[A-Za-z_][A-Za-z0-9_]+", new["question"])),
    ]))
    runtime = ResearchRuntime(trial.settings_for("control"))
    rows = []
    try:
        for query in queries:
            for mode in ("keyword", "vector", "hybrid", "rerank"):
                hits = runtime.search.search(query, 5, mode=mode, document_ids=old["options"]["document_ids"])
                rank = next((i for i, hit in enumerate(hits, 1) if hit["locator"].endswith(FROZEN_EXAMPLE)), None)
                rows.append({"query": query, "mode": mode, "rank_at_5": rank,
                             "lines": [s["locator"].split("#")[-1] for s in hits]})
    finally:
        runtime.close()
    trial.write(root / "final-quality/retrieval.json", rows)


if __name__ == "__main__":
    main()
