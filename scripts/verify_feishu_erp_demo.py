"""Exercise real read-only Java ERP and simulated Feishu in one ResearchPilot task."""
import argparse
import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from research_pilot.api import create_app
from research_pilot.config import Settings
from research_pilot.runtime import ResearchRuntime
from scripts.run_skills_demo import env_values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--erp-env", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    auth = env_values(args.erp_env)
    operator = secrets.token_urlsafe(32)
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_FEISHU_MODE="mock",
                      RESEARCH_OPERATOR_TOKEN=operator, RESEARCH_ERP_MCP_ROLE="admin",
                      RESEARCH_ERP_MCP_USERNAME="admin", RESEARCH_ERP_MCP_PASSWORD=auth["RETAIL_ADMIN_PASSWORD"],
                      RESEARCH_ERP_MCP_URL="http://127.0.0.1:28088/api/retail/mcp",
                      RESEARCH_ERP_SHARE_PUBLIC_RESULTS="0", RESEARCH_SANDBOX_ENABLED="0")
    headers = {"Authorization": "Bearer " + operator}
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as folder:
        runtime = ResearchRuntime(Settings(data_dir=Path(folder), workbench_mode=True, max_model_calls=8))
        try:
            with TestClient(create_app(runtime)) as client:
                snapshot = client.post("/api/feishu/snapshots", json={"alias": "retail-brief"}, headers=headers)
                snapshot.raise_for_status()
                req = {"question": "按零售销售额与订单口径，统计 2011-10-01 至 2011-10-04 前的净销售额，"
                                   "注明 GBP 币种，随后发布到飞书并登记多维表格。",
                       "mode": "multi", "options": {"skill": "business-analysis", "erp_with_documents": True,
                                                    "feishu_snapshots": [snapshot.json()["id"]]}}
                sub = client.post("/api/tasks", headers=headers, json=req).raise_for_status().json()
                path = f"/api/tasks/{sub['task_id']}"
                result = client.get(path, headers=headers).json()
                assert result["status"] == "completed", result.get("error_code")
                info = result["research"]
                assert info.get("citation_valid") and any(item.get("provenance", {}).get("provider") == "feishu"
                                                         for item in result["sources"])
                assert info["business_evidence"][0]["data"]["netSales"] == 75602.51
                assert any(event.startswith("supervisor") for event in result["trace"])
                plan = client.get(path + "/delivery", headers=headers).json()["delivery"]
                assert plan["status"] == "pending_approval" and plan["mode"] == "mock"
                delivered = client.post(path + "/delivery/confirm", headers=headers,
                                        json={"digest": plan["digest"]}).json()
                assert delivered["status"] == "completed" and not delivered["document_url"]
                report = {"erp_transport": "real_java_mcp", "research_model": "mock",
                          "feishu_transport": "mock", "sales_gbp": 75602.51, "citation_valid": True,
                          "research_trace": result["trace"], "erp_events": result["external_calls"],
                          "delivery_tools": delivered["plan"]["tools"], "delivery_events": delivered["events"],
                          "doc_attempts": delivered["doc_attempts"], "base_attempts": delivered["base_attempts"]}
                (args.output / "erp-demo.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                        "utf-8", newline="\n")
        finally:
            runtime.close()


if __name__ == "__main__":
    main()
