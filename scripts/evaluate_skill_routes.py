"""Score the deterministic router on a frozen labeled set."""
import argparse
import json
from collections import Counter
from pathlib import Path

from research_pilot.skill_registry import SkillRegistry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    registry = SkillRegistry(Path(__file__).resolve().parents[1] / "research_pilot" / "skills")
    data = json.loads(args.cases.read_text("utf-8"))
    rows, expected, correct = [], Counter(), Counter()
    for question, gold in data:
        selected, diagnostics = registry.select(question)
        key = gold or "fallback"
        expected[key] += 1
        correct[key] += int(selected == gold)
        rows.append({"question": question, "expected": gold, "selected": selected, "correct": selected == gold,
                     "diagnostics": diagnostics})
    output = {"kind": "deterministic_rules_no_model", "cases": len(rows), "correct": sum(correct.values()),
              "accuracy": sum(correct.values()) / len(rows), "routing_model_calls": 0,
              "recall": {key: correct[key] / value for key, value in expected.items()},
              "false_trigger_rate": 1 - correct["fallback"] / expected["fallback"], "rows": rows}
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(f"{output['correct']}/{output['cases']} correct")


if __name__ == "__main__":
    main()
