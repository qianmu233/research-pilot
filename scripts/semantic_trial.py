"""Isolated extractive-QA gate experiment. Public document only; no workbench write path."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel

from research_pilot.cache_manager import CacheManager, SemanticPilot
from research_pilot.runtime import ResearchRuntime
from scripts.context_trial import DATA, configure


class Quote(BaseModel):
    sentence_number: int


def run(rt):
    task = json.loads((DATA / "seed.json").read_text("utf8"))["task"]
    claim = task["research"]["report"]["claims"][0]
    source = next(x for x in task["sources"] if x["source_id"] == claim["source_id"])
    body = source["excerpt"]
    quote = claim["quote"].split(". ")[0] + "."
    assert quote in body and source["provenance"]["repository"] == "langchain-ai/langgraph"
    question = "Which LangGraph API supports map-reduce?"
    alias = question[:-1]
    reference = {
        "question": question,
        "aliases": [alias],
        "quote": quote,
        "kind": "public_static_quote",
        "approved": True,
        "locator": source["locator"],
    }
    model = rt.model
    version = [
        model.identity["manifest_sha256"],
        source["provenance"]["content_sha256"],
        "select-v2",
    ]
    records = []
    for on in (False, True):
        manager = CacheManager(enabled=on)
        candidate = SemanticPilot(manager, rt.local.embedding.query, enabled=True)
        calls, samples = [], []

        def request(case, candidate=candidate, samples=samples, calls=calls):
            scope = "lab-b" if case == "permission" else "lab-a"
            text = alias if case == "repeat" else question
            tag = [*version, int(case == "parameter")]
            current = body if case != "changed" else body.split("\n")[0]
            started = time.perf_counter()

            def generate():
                candidates = [current.split(". ")[0] + ".", "Here is an example of how to use it:"]
                if case in {"parameter", "changed"}:
                    candidates.reverse()
                data, usage = model.generate_multi(
                    Quote,
                    "Select the numbered original sentence that directly "
                    "answers the question. Use 1 or 2; use 0 if neither answers.",
                    {"question": text, "sentences": dict(enumerate(candidates, 1))},
                    90,
                )
                calls.append({"case": case, "usage": usage})
                return dict(enumerate(candidates, 1)).get(data["sentence_number"], "")

            result = candidate.answer(
                text, reference, current, generate, task="static", scope=scope, version=tag
            )
            samples.append(
                {
                    "case": case,
                    "ms": round((time.perf_counter() - started) * 1000, 3),
                    "matches": result == quote,
                    "response": result,
                }
            )

        for case in ("cold", "repeat", "parameter", "changed", "permission", "repeat"):
            request(case)
        manager.invalidate("semantic")
        request("invalidate")
        manager.invalidate("semantic")
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(request, ["concurrent"] * 2))
        stats = manager.stats(["lab-a", "lab-b"], name="semantic")[0]
        records.append(
            {
                "on": on,
                "calls": calls,
                "samples": samples,
                "reference": reference,
                "version": version,
                "stats": stats,
            }
        )
        (DATA / "semantic.json").write_text(json.dumps(records, indent=2), "utf8")
        print(stats, flush=True)


if __name__ == "__main__":
    runtime = ResearchRuntime(configure())
    try:
        run(runtime)
    finally:
        runtime.close()
