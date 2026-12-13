"""Create an operator scope only on a clean, local-only installation."""
from pathlib import Path
import os
import secrets


def prepare(root):
    profile = root / ".env.local-first"
    if profile.is_file() or os.getenv("RESEARCH_SKILLS_CONFIG"):
        return
    if any((root / name).exists() for name in (".env.enterprise-integration-live", ".env.enterprise-platform")):
        return
    if (os.getenv("RESEARCH_DATA_DIR") or (root/"data/enterprise-platform").exists()
            or os.getenv("RESEARCH_DEPLOYMENT","local-demo") != "local-demo"):
        raise SystemExit("Existing workspace or custom deployment. Set RESEARCH_SKILLS_CONFIG; no credentials replaced.")
    with profile.open("x", encoding="ascii") as out:
        out.write("RESEARCH_OPERATOR_TOKEN="+secrets.token_hex(32)+"\n")
        out.write("RESEARCH_RETRIEVAL_BACKEND=lexical\nRESEARCH_MODEL_CONTEXT_TOKENS=8192\n"
                  "RESEARCH_STEP_TIMEOUT_SECONDS=135\nRESEARCH_TASK_TIMEOUT_SECONDS=600\n"
                  "RESEARCH_MAX_MODEL_CALLS=12\n")
    print("Initialized private local profile. Keep .env.local-first with its database.")


if __name__ == "__main__":
    prepare(Path(__file__).resolve().parents[1])
