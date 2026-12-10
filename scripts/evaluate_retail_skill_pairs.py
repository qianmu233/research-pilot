"""Real paired ablation with two ERP, two Sandbox and two document tasks."""
import argparse
import base64
import hashlib
import os
import secrets
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, FileUpload, ResearchOptions
from scripts.evaluate_retail_business import RecordedModel, read, run_one, save, set_role, setup
from scripts.evaluate_retail_tables import export, grade, request, run_sandbox
from scripts.evaluate_skill_loading import CASES
from scripts.run_skills_demo import env_values, prepare_corpus

SELECTION = (
    ("C01", "business-analysis"), ("T05", "data-analysis"), ("technology-1", "technology-research"),
    ("C06", "business-analysis"), ("T18", "data-analysis"), ("academic-1", "academic-research"),
)


def document(runtime, kind, paper):
    idx = 1 if kind == "academic-1" else 0
    skill, question, scope, anchors = CASES[idx]
    started = time.monotonic()
    ident = runtime.create_task(CreateTask(question=question, scope=scope, mode="multi",
                                         options=ResearchOptions(skill="auto", strategy="controlled",
                                                                 document_ids=[paper] if idx else [], cloud_consent=True)))
    runtime.run_task(ident)
    task = runtime.get_task(ident)
    info = task["research"]
    hits = [mark for mark in anchors if mark.casefold() in (task.get("report") or "").casefold()]
    complete = (task["status"] == "completed" and info.get("citation_valid") is True
                and info.get("quality") == "full" and len(hits) == len(anchors))
    return {"skill": info.get("skill", {}).get("name"), "route": info.get("skill", {}).get("route"),
            "skill_context_bytes": info.get("skill", {}).get("prompt_bytes"), "task_complete": complete,
            "quality": info.get("quality"), "source_count": len(task["sources"]), "anchors": hits,
            "elapsed_s": round(time.monotonic() - started, 4), "error": task["error_code"],
            "usage": task["usage"], "events": task["model_events"], "trace": task["trace"], "report": task["report"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("erp-env", "frozen", "references", "paper", "corpus", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    choices = read(args.frozen)
    keys = read(args.references)
    erp = {case["id"]: case for case in choices["mcp"]}
    tables = {case["id"]: case for case in choices["tables"]}
    setup()
    token = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_OPERATOR_TOKEN=token, RESEARCH_CORPUS_ENABLED="1", RESEARCH_EVIDENCE_QUALITY="1",
                      RESEARCH_CORPUS_TARGETING="1", RESEARCH_SANDBOX_ENABLED="1", RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN="1",
                      RESEARCH_STEP_TIMEOUT_SECONDS="32", RESEARCH_MAX_MODEL_CALLS="8", RESEARCH_MAX_SOURCES="8",
                      RESEARCH_TASK_MAX_ESTIMATED_USD=".08")
    set_role(env_values(args.erp_env), "admin")
    content = args.paper.read_bytes()
    report = {"model": "deepseek-flash", "selection": SELECTION, "routing_model_calls": 0,
              "academic_source": "https://arxiv.org/abs/2005.11401v4", "paper_sha256": hashlib.sha256(content).hexdigest(),
              "rows": []}
    if args.output.exists():
        report = read(args.output)
    seen = {(row["case"], row["arm"]) for row in report["rows"]}
    with TemporaryDirectory(dir=args.output.parent.resolve()) as folder:
        root = Path(folder)
        os.environ["RESEARCH_DATA_DIR"] = folder
        prepare_corpus(str(args.corpus), root)
        settings = Settings.from_env()
        model = RecordedModel(settings)
        runtime = ResearchRuntime(settings, model=model)
        try:
            paper = runtime.upload_file(FileUpload(name="Lewis-arXiv-2005.11401v4.pdf",
                                                  content_base64=base64.b64encode(content).decode()))
            if paper["status"] != "ready":
                raise RuntimeError(paper.get("error", "PAPER_INGEST_FAILED"))
            for index, (label, expected_skill) in enumerate(SELECTION):
                for arm in (("preload", "progressive") if index % 2 == 0 else ("progressive", "preload")):
                    if (label, arm) in seen:
                        continue
                    runtime.skill_preload = arm == "preload"
                    if label in erp:
                        result = run_one(runtime, model, erp[label], token, skill="auto")
                    elif label in tables:
                        sample = tables[label]
                        fields = keys[label]
                        source = export(sample, choices["columns"], root)
                        result = run_sandbox(runtime, sample, fields, request(sample, fields), source, token, args.output,
                                             samples=False)
                        result["checks"] = grade(fields["expected"], result["values"])
                        result["task_complete"] = all(check["ok"] for check in result["checks"]) and (
                            not fields["requires_chart"] or result["chart"])
                    else:
                        result = document(runtime, label, paper["document_id"])
                    record = {"case": label, "arm": arm, "expected_skill": expected_skill, **result,
                              "route_correct": result["skill"] == expected_skill}
                    report["rows"].append(record)
                    save(args.output, report)
                    print(label, arm, record["route_correct"], record["task_complete"], flush=True)
        finally:
            runtime.close()


if __name__ == "__main__":
    main()
