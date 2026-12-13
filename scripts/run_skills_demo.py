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
    "RESEARCH_EXPERIENCE", "RESEARCH_CONTEXT", "RESEARCH_CACHE",
    "RESEARCH_FEISHU_MODE", "RESEARCH_FEISHU_EXE", "RESEARCH_FEISHU_PROFILE", "RESEARCH_FEISHU_ACTOR",
    "RESEARCH_FEISHU_DOC_HOST", "RESEARCH_FEISHU_FOLDER", "RESEARCH_FEISHU_BASE", "RESEARCH_FEISHU_TABLE",
    "RESEARCH_FEISHU_SOURCES", "RESEARCH_WORKBENCH_URL", "RESEARCH_RETAIL_BOT_IMAGES",
    "RESEARCH_MEMORY_ENABLED", "RESEARCH_MEMORY_BACKEND", "RESEARCH_MEMORY_IDENTITIES",
    "RESEARCH_MEMORY_TOP_K", "RESEARCH_MEMORY_TOKEN_BUDGET", "RESEARCH_EMBEDDING_MODEL",
    "RESEARCH_EMBEDDING_CACHE_DIR", "RESEARCH_EMBEDDING_QUERY_INSTRUCTION",
    "RESEARCH_DATA_DIR", "RESEARCH_RETAIL_SNAPSHOT", "RESEARCH_DEMO_CORPUS", "RESEARCH_MCP_SITE_PACKAGES", "RESEARCH_PORT",
    "DEMO_FRONTEND_PORT",
    "RESEARCH_OPERATOR_TOKEN", "RESEARCH_SANDBOX_ENABLED", "RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN",
    "RESEARCH_ANALYTICS_ENABLED", "RESEARCH_PLATFORM_ENABLED", "RESEARCH_PLATFORM_STRICT_REAL",
    "RESEARCH_ERP_MCP_URL", "RESEARCH_ERP_MCP_USERNAME", "RESEARCH_ERP_MCP_PASSWORD", "RESEARCH_ERP_MCP_ROLE",
    "RESEARCH_ERP_MCP_TOOLS", "RESEARCH_ERP_MCP_WAREHOUSES", "RESEARCH_ERP_SHARE_PUBLIC_RESULTS",
    "RESEARCH_ERP_DEMO_ENV", "RESEARCH_MODEL_BACKEND", "RESEARCH_OPENAI_API_KEY", "RESEARCH_OPENAI_MODEL",
    "RESEARCH_OPENAI_BASE_URL", "RESEARCH_SEARCH_BACKEND",
    "RESEARCH_RETRIEVAL_BACKEND", "RESEARCH_POSTGRES_DSN", "RESEARCH_VECTOR_COLLECTION",
    "RESEARCH_VECTOR_MIN_SCORE", "RESEARCH_MODEL_CONTEXT_TOKENS", "RESEARCH_MODEL_OUTPUT_TOKENS",
    "RESEARCH_TASK_TIMEOUT_SECONDS", "RESEARCH_STEP_TIMEOUT_SECONDS", "RESEARCH_MAX_MODEL_CALLS",
    "RESEARCH_TASK_MAX_TOKEN_UNITS", "RESEARCH_TASK_MAX_ESTIMATED_USD",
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
    parser.add_argument("--config", type=Path, default=Path(os.getenv("RESEARCH_SKILLS_CONFIG", ".env.skills-demo")),
                        help="Optional local settings file")
    args = parser.parse_args()
    if os.getenv("RESEARCH_MODEL_SWITCH") == "1" and os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as user:
                value = winreg.QueryValueEx(user, "RESEARCH_OPENAI_API_KEY")[0]
                if isinstance(value, str) and value.strip() and not os.environ.get("RESEARCH_OPENAI_API_KEY"):
                    os.environ["RESEARCH_OPENAI_API_KEY"] = value.strip()
        except FileNotFoundError:
            pass
    load_local_settings(args.config)
    local_first = os.getenv("RESEARCH_LOCAL_FIRST") == "1"
    if local_first:
        from research_pilot.ollama_host import BASE, PIN, start
        local = start()
        name = (local["preferred"] or "local:"+PIN["model"])[6:]
        os.environ.update(RESEARCH_MODEL_BACKEND="ollama", RESEARCH_OPENAI_BASE_URL=BASE+"/v1",
                          RESEARCH_OPENAI_MODEL=name)
        print("Ollama API:",local["api"],"installed:",local["installed"],"models:",len(local["models"]),
              "preferred:",local["preferred"],flush=True)
    extra = os.getenv("RESEARCH_MCP_SITE_PACKAGES")
    if extra and Path(extra).is_dir():
        site.addsitedir(extra)
    if importlib.util.find_spec("yaml") is None:
        parser.error("Install the ResearchPilot skills extra first")
    os.environ.setdefault("RESEARCH_MODEL_BACKEND", "mock")
    strict = os.getenv("RESEARCH_PLATFORM_STRICT_REAL") == "1"
    if strict and os.environ["RESEARCH_MODEL_BACKEND"] == "mock":
        parser.error("The strict enterprise profile requires a real model")
    if strict and (os.getenv("RESEARCH_FEISHU_MODE") != "live" or not os.getenv("RESEARCH_ERP_MCP_URL")
                   or not os.getenv("RESEARCH_POSTGRES_DSN") or os.getenv("RESEARCH_SANDBOX_ENABLED") != "1"):
        parser.error("The strict enterprise profile requires live Feishu, ERP MCP, PostgreSQL and Docker Sandbox")
    os.environ.setdefault("RESEARCH_SEARCH_BACKEND", "none")
    os.environ.setdefault("RESEARCH_DATA_DIR", str(Path.cwd() / "data" / "skills-demo"))
    if os.environ["RESEARCH_MODEL_BACKEND"] in {"deepseek", "ollama"}:
        os.environ.setdefault("RESEARCH_EVIDENCE_QUALITY", "1")
    os.environ.update(RESEARCH_SKILLS_ENABLED="1", RESEARCH_CORPUS_ENABLED="1", RESEARCH_WORKBENCH_MODE="1")
    token = os.getenv("RESEARCH_OPERATOR_TOKEN", "")
    if (os.getenv("RESEARCH_ERP_MCP_URL") or os.getenv("RESEARCH_SANDBOX_ENABLED") == "1"
            or os.getenv("RESEARCH_FEISHU_MODE", "off") not in {"", "off"}) and (
            len(token) < 24 or not token.isascii()):
        parser.error("Configure a local operator token of at least 24 ASCII characters")
    from research_pilot.feishu import FeishuAdapter, FeishuConfig, FeishuError

    feishu = FeishuConfig.from_env()
    if feishu and feishu.mode == "mock":
        print("Feishu simulation enabled (no outbound calls)", flush=True)
    elif feishu:
        try:
            adapter = FeishuAdapter(feishu)
            if local_first:
                # Allow the CLI to refresh an existing login, never switch actor or request scopes.
                status = adapter.transport.invoke(["auth","status","--json"], auth=True, timeout=4)
                actor = status.get("identities", {}).get("user", {})
                if actor.get("openId")==feishu.actor and actor.get("tokenStatus")=="needs_refresh":
                    adapter.transport.invoke(["auth","status","--json","--verify"],auth=True,timeout=12)
            adapter.check()
            print("Feishu CLI credentials ready (no resource access was checked)", flush=True)
        except FeishuError as exc:
            if strict:
                parser.error(f"Feishu CLI verification failed ({exc.code})")
            print(f"Feishu CLI unavailable: {exc.code}; research can still run.", flush=True)
    if os.getenv("RESEARCH_ERP_MCP_URL"):
        if importlib.util.find_spec("mcp") is None or importlib.util.find_spec("jsonschema") is None:
            parser.error("Install the ResearchPilot MCP extra or select an existing MCP environment")
        from research_pilot.erp_mcp import ErpConfig, ErpMcp, McpFailure

        try:
            protocol, tools = ErpMcp(ErpConfig.from_env()).discover(refresh=True)
            print(f"ERP ready: {len(tools)} approved tools, protocol {protocol}", flush=True)
        except McpFailure as exc:
            if strict:
                parser.error(f"ERP MCP verification failed ({exc})")
            print(f"ERP unavailable: {exc}; document skills are available.", flush=True)
    if os.getenv("RESEARCH_SANDBOX_ENABLED") == "1":
        from research_pilot.sandbox_runner import COPILOT_IMAGE, IMAGE, SandboxRunner

        try:
            image = SandboxRunner.command(["image", "inspect", IMAGE], timeout=10)
            available = image.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            available = False
        if available:
            print("Sandbox image ready", flush=True)
            if os.getenv("RESEARCH_ANALYTICS_ENABLED") == "1":
                try:
                    copilot = SandboxRunner.command(["image", "inspect", COPILOT_IMAGE], timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    copilot = None
                if (not copilot or copilot.returncode != 0) and local_first and not strict:
                    os.environ["RESEARCH_ANALYTICS_ENABLED"]="0"
                    print("Copilot image unavailable; analytics disabled.",flush=True)
                elif not copilot or copilot.returncode != 0:
                    parser.error("Build the local Copilot image with sandbox/Dockerfile.copilot first")
        else:
            print("Sandbox unavailable. Start Docker and build the local image, then restart.", flush=True)
            os.environ["RESEARCH_SANDBOX_ENABLED"] = "0"
            if strict:
                parser.error("Docker Sandbox image or engine unavailable")
    if (os.getenv("RESEARCH_ANALYTICS_ENABLED") == "1" and os.getenv("RESEARCH_SANDBOX_ENABLED") != "1"
            and not os.getenv("RESEARCH_ERP_MCP_URL")):
        if local_first and not strict:
            os.environ["RESEARCH_ANALYTICS_ENABLED"]="0"
        else:
            parser.error("Analytics requires a ready Sandbox image or an ERP connector")
    port = int(os.getenv("RESEARCH_PORT", "8027"))
    if not 1024 <= port <= 65535:
        parser.error("Invalid local demo port")
    if os.getenv("RESEARCH_PLATFORM_ENABLED") == "1":
        from research_pilot.config import Settings

        settings = Settings.from_env()
        if settings.model_backend == "ollama" and not local_first:
            from research_pilot.local_llm import verify_local_model

            try:
                verify_local_model(settings)
            except (ValueError, RuntimeError, OSError) as exc:
                parser.error(f"Local model verification failed ({type(exc).__name__})")
            print("Pinned local model is reachable", flush=True)
        if settings.postgres_dsn:
            import psycopg

            try:
                with psycopg.connect(settings.postgres_dsn, connect_timeout=5) as connection:
                    connection.execute("SELECT 1").fetchone()
            except psycopg.Error:
                if strict or not local_first:
                    parser.error("PostgreSQL connection verification failed")
                os.environ.update(RESEARCH_RETRIEVAL_BACKEND="lexical",RESEARCH_POSTGRES_DSN="")
                print("PostgreSQL unavailable; using local keyword search until restart.",flush=True)
            else:
                print("PostgreSQL connection is reachable", flush=True)
    prepare_corpus(os.getenv("RESEARCH_DEMO_CORPUS"), Path(os.environ["RESEARCH_DATA_DIR"]))
    print(f"电商经营助手 http://127.0.0.1:{port}/public-research", flush=True)
    if not args.check:
        import uvicorn

        from research_pilot.accounts import loopback_demo
        from research_pilot.api import create_app

        host = "127.0.0.1"
        config = env_values(args.config) if args.config.is_file() else {}
        demo = loopback_demo(host, os.environ, config)
        uvicorn.run(create_app(local_demo=demo), host=host, port=port, proxy_headers=False)


if __name__ == "__main__":
    main()
