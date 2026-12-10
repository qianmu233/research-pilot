"""Restart a fresh process with the same task DB after an abrupt checkpointed exit."""
import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask, FileUpload, ResearchOptions
from scripts.run_skills_demo import env_values, load_local_settings
from scripts.verify_sandbox import fixtures, write_sample


def snapshot(task):
    return {"status": task["status"], "phase": task["phase"], "trace": task["trace"],
            "external_calls": task["external_calls"], "model_calls": task["model_calls"],
            "skill": task["research"].get("skill", {}).get("name")}


def child(action, protocol):
    if extra := os.getenv("RESEARCH_MCP_SITE_PACKAGES"):
        import site

        site.addsitedir(extra)
    data = Settings.from_env()
    file = data.data_dir / "recovery-state.json"
    if action == "interrupt":
        stop_before = "erp_report" if protocol == "mcp" else "sandbox_worker"
        runtime = ResearchRuntime(data, multi_interrupt_before=[stop_before])
        auth = "Bearer " + os.environ["RESEARCH_OPERATOR_TOKEN"]
        if protocol == "mcp":
            req = CreateTask(question="查询 2011-10-01 到 2011-10-04 的历史销售额和发票",
                             options=ResearchOptions(skill="business-analysis"))
        else:
            sample = write_sample(fixtures()[0], data.data_dir)
            upload = runtime.sandbox.upload(FileUpload(name=sample.name,
                                                       content_base64=base64.b64encode(sample.read_bytes()).decode()))
            req = CreateTask(question="请计算合成销售表的分类与月度统计", options=ResearchOptions(
                skill="data-analysis", analysis_file=upload["file_id"],
                analysis_plan=fixtures()[0]["plan"]))
        task_id = runtime.create_task(req, auth)
        runtime.run_task(task_id)
        before = snapshot(runtime.get_task(task_id))
        assert before["status"] == "interrupted"
        file.write_text(json.dumps({"task_id": task_id, "before": before}), "utf-8")
        os._exit(37)
    else:
        saved = json.loads(file.read_text("utf-8"))
        runtime = ResearchRuntime(data)
        try:
            runtime.run_task(saved["task_id"])
            task = runtime.get_task(saved["task_id"])
            after = snapshot(task)
            assert after["status"] == "completed" and after["skill"] == saved["before"]["skill"]
            assert len(after["external_calls"]) == 1
            if protocol == "mcp":
                assert saved["before"]["external_calls"] == after["external_calls"]
                assert task["research"]["business_evidence"][0]["data"]["netSales"] == 75602.51
            else:
                assert not saved["before"]["external_calls"] and task["research"]["sandbox"]["container_removed"]
            file.write_text(json.dumps({"before": saved["before"], "after": after}), "utf-8")
        finally:
            runtime.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--erp-env", type=Path)
    parser.add_argument("--child", choices=["interrupt", "resume"])
    parser.add_argument("--protocol", choices=["mcp", "sandbox"])
    args = parser.parse_args()
    if args.child:
        child(args.child, args.protocol)
        return
    if args.output is None or args.erp_env is None:
        parser.error("Specify both --output and --erp-env")
    load_local_settings(Path(".env.skills-demo"))
    os.environ.update(RESEARCH_OPERATOR_TOKEN=secrets.token_urlsafe(32), RESEARCH_SKILLS_ENABLED="1",
                      RESEARCH_SANDBOX_ENABLED="1", RESEARCH_WORKBENCH_MODE="1", RESEARCH_MODEL_BACKEND="mock",
                      RESEARCH_EVIDENCE_QUALITY="0", RESEARCH_ERP_MCP_ROLE="admin", RESEARCH_ERP_MCP_USERNAME="admin",
                      RESEARCH_ERP_MCP_URL="http://127.0.0.1:28088/api/retail/mcp",
                      RESEARCH_ERP_MCP_PASSWORD=env_values(args.erp_env)["RETAIL_ADMIN_PASSWORD"])
    result = {}
    for protocol in ("mcp", "sandbox"):
        with TemporaryDirectory(dir=args.output.parent.resolve()) as work:
            env = dict(os.environ, RESEARCH_DATA_DIR=work)
            start = [sys.executable, "-m", "scripts.verify_skills_recovery", "--protocol", protocol, "--child"]
            interrupted = subprocess.run([*start, "interrupt"], env=env, timeout=45, check=False)
            assert interrupted.returncode == 37
            subprocess.run([*start, "resume"], env=env, timeout=45, check=True)
            result[protocol] = {"child_exit_code": interrupted.returncode,
                                **json.loads((Path(work) / "recovery-state.json").read_text("utf-8"))}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print("ERP replay and Docker execution after abrupt process exits verified")


if __name__ == "__main__":
    main()
