"""Start the enhanced loopback workbench with optional ERP and Docker checks."""
import argparse
import importlib.util
import os
import site
import sqlite3
import subprocess
import tempfile
from pathlib import Path

CONFIG_KEYS = {
    "RESEARCH_DATA_DIR", "RESEARCH_DEMO_CORPUS", "RESEARCH_MCP_SITE_PACKAGES", "RESEARCH_PORT",
    "RESEARCH_OPERATOR_TOKEN", "RESEARCH_SANDBOX_ENABLED", "RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN",
    "RESEARCH_ERP_MCP_URL", "RESEARCH_ERP_MCP_USERNAME", "RESEARCH_ERP_MCP_PASSWORD", "RESEARCH_ERP_MCP_ROLE",
    "RESEARCH_ERP_MCP_TOOLS", "RESEARCH_ERP_MCP_WAREHOUSES", "RESEARCH_ERP_SHARE_PUBLIC_RESULTS",
    "RESEARCH_ERP_DEMO_ENV", "RESEARCH_MODEL_BACKEND", "RESEARCH_OPENAI_API_KEY", "RESEARCH_OPENAI_MODEL",
    "RESEARCH_OPENAI_BASE_URL", "RESEARCH_SEARCH_BACKEND",
}


def env_values(path):
    return dict(line.strip().split("=", 1) for line in path.read_text("utf-8-sig").splitlines()
                if line and not line.lstrip().startswith("#") and "=" in line)


def load_local_settings(path):
    if path.is_file():
        for key, value in env_values(path).items():
            if key in CONFIG_KEYS:
                os.environ.setdefault(key, value)
    if os.getenv("RESEARCH_ERP_MCP_URL") and not os.getenv("RESEARCH_ERP_MCP_PASSWORD"):
        path = os.getenv("RESEARCH_ERP_DEMO_ENV")
        roles = {"admin": "RETAIL_ADMIN_PASSWORD", "finance": "RETAIL_FINANCE_PASSWORD",
                 "warehouse": "RETAIL_WAREHOUSE_PASSWORD"}
        if path and Path(path).is_file():
            key = roles.get(os.getenv("RESEARCH_ERP_MCP_ROLE"))
            password = env_values(Path(path)).get(key)
            if password:
                os.environ["RESEARCH_ERP_MCP_PASSWORD"] = password


def prepare_corpus(source, data):
    destination = data / "tasks.sqlite3"
    if not source or destination.exists():
        return
    origin = Path(source).resolve(strict=True)
    data.mkdir(parents=True, exist_ok=True)
    from research_pilot.corpus import CorpusIndex
    from research_pilot.store import LocalStore

    with tempfile.TemporaryDirectory(dir=data) as work:
        temporary = Path(work) / "corpus.sqlite3"
        mirror = LocalStore(temporary)
        try:
            CorpusIndex(mirror)
            with mirror.conn:
                mirror.conn.execute("ATTACH DATABASE ? AS origin", (origin.as_uri() + "?mode=ro",))
                # Copy only public corpus tables. Task and upload records never enter the demo.
                for table in ("corpus_documents", "corpus_chunks", "corpus_fts"):
                    mirror.conn.execute(f"INSERT INTO {table} SELECT * FROM origin.{table}")
        finally:
            mirror.close()
        try:
            os.link(temporary, destination)
        except FileExistsError:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Run service preflight without starting Uvicorn")
    parser.add_argument("--config", type=Path, default=Path(".env.skills-demo"), help="Optional local settings file")
    args = parser.parse_args()
    load_local_settings(args.config)
    extra = os.getenv("RESEARCH_MCP_SITE_PACKAGES")
    if extra and Path(extra).is_dir():
        site.addsitedir(extra)
    if importlib.util.find_spec("yaml") is None:
        parser.error("Install the ResearchPilot skills extra first")
    os.environ.setdefault("RESEARCH_MODEL_BACKEND", "mock")
    os.environ.setdefault("RESEARCH_SEARCH_BACKEND", "none")
    os.environ.setdefault("RESEARCH_DATA_DIR", str(Path.cwd() / "data" / "skills-demo"))
    if os.environ["RESEARCH_MODEL_BACKEND"] in {"deepseek", "ollama"}:
        os.environ.setdefault("RESEARCH_EVIDENCE_QUALITY", "1")
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_CORPUS_ENABLED="1", RESEARCH_WORKBENCH_MODE="1")
    token = os.getenv("RESEARCH_OPERATOR_TOKEN", "")
    if (os.getenv("RESEARCH_ERP_MCP_URL") or os.getenv("RESEARCH_SANDBOX_ENABLED") == "1") and (
            len(token) < 24 or not token.isascii()):
        parser.error("Configure a local operator token of at least 24 ASCII characters")
    if os.getenv("RESEARCH_ERP_MCP_URL"):
        if importlib.util.find_spec("mcp") is None or importlib.util.find_spec("jsonschema") is None:
            parser.error("Install the ResearchPilot MCP extra or select an existing MCP environment")
        from research_pilot.erp_mcp import ErpConfig, ErpMcp, McpFailure

        try:
            protocol, tools = ErpMcp(ErpConfig.from_env()).discover(refresh=True)
            print(f"ERP ready: {len(tools)} approved tools, protocol {protocol}", flush=True)
        except McpFailure as exc:
            print(f"ERP unavailable: {exc}; document skills are available.", flush=True)
    if os.getenv("RESEARCH_SANDBOX_ENABLED") == "1":
        from research_pilot.sandbox_runner import IMAGE, SandboxRunner

        try:
            image = SandboxRunner.command(["image", "inspect", IMAGE], timeout=10)
            available = image.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            available = False
        if available:
            print("Sandbox image ready", flush=True)
        else:
            print("Sandbox unavailable. Start Docker and build the local image, then restart.", flush=True)
            os.environ["RESEARCH_SANDBOX_ENABLED"] = "0"
    port = int(os.getenv("RESEARCH_PORT", "8027"))
    if not 1024 <= port <= 65535:
        parser.error("Invalid local demo port")
    prepare_corpus(os.getenv("RESEARCH_DEMO_CORPUS"), Path(os.environ["RESEARCH_DATA_DIR"]))
    print(f"ResearchPilot http://127.0.0.1:{port}/public-research", flush=True)
    if not args.check:
        import uvicorn

        uvicorn.run("research_pilot.api:app", host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
