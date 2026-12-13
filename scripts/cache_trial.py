"""Run on isolated public corpus and CSV. No ERP, Feishu, uploads to remote LLMs or production DDL."""

import base64
import csv
import hashlib
import json
import math
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from scripts.context_trial import DATA, configure


def run(rt, csv_path):
    from research_pilot.analytics_plan import Intent, compile_query
    from research_pilot.analytics_service import AnalyticsService
    from research_pilot.cache_manager import CacheManager, cached_search, cached_sql, key
    from research_pilot.sandbox_runner import SandboxRunner
    from research_pilot.schema import FileUpload

    runner = SandboxRunner(DATA / "lab")
    source = csv_path.read_bytes()
    parsed = list(csv.DictReader(source.decode("utf-8-sig").splitlines()))
    values = [
        sum(Decimal(row["line_amount_gbp"]) for row in rows) for rows in (parsed, parsed[:-1])
    ]
    services = {}
    files = {}
    for scope, data in (("lab-a", source), ("lab-b", source)):
        service = services[scope] = AnalyticsService(rt.store, runner, scope, None)
        files[scope] = [
            service.upload(
                FileUpload(name="public.csv", content_base64=base64.b64encode(raw).decode())
            )
            for raw in (data, data[: data.rstrip().rfind(b"\n") + 1])
        ]
    schema = files["lab-a"][0]["quality"]["columns"]
    queries = [
        compile_query(Intent(measure="sum", value="line_amount_gbp", limit=k), schema)
        for k in (30, 10)
    ]
    q = "LangGraph Send map reduce"
    # Pass through to the actual PgVector connection, counting SELECTs separately.
    pg = rt.local.conn
    db_calls = []

    class Meter:
        def execute(self, statement, parameters):
            db_calls.append("revision" if "xmin" in statement.as_string(pg) else "vector")
            return pg.execute(statement, parameters)

        def close(self):
            pg.close()

    rt.local.conn = Meter()
    result = {
        "source_hash": hashlib.sha256(source).hexdigest(),
        "rows": len(parsed),
        "expected_signed_sum": list(map(str, values)),
        "cases": [],
    }
    for layer in ("embedding", "rag", "sql"):
        for on in (False, True):
            manager = CacheManager(enabled=on)
            samples, outputs = [], []
            db_calls.clear()

            def request(case, layer=layer, manager=manager, samples=samples, outputs=outputs):
                scope = "lab-b" if case == "permission" else "lab-a"
                revision = int(case == "changed")
                param = int(case == "parameter")
                start = time.perf_counter()
                if layer == "sql":
                    service = services[scope]
                    service.cache = manager
                    item = cached_sql(
                        service,
                        "benchmark",
                        uuid.uuid4().hex,
                        files[scope][revision]["file_id"],
                        queries[param],
                        30,
                    )
                    answer = item["rows"][0]["metric"]
                    assert abs(Decimal(str(answer)) - values[revision]) < Decimal("0.00001")
                elif layer == "rag":
                    filters = {}
                    if revision:
                        filters = {"document_ids": [rt.corpus.documents()[0]["document_id"]]}
                    x = cached_search(
                        manager,
                        rt.search,
                        {"id": "benchmark", "access_scope": scope},
                        q,
                        3 if param else 5,
                        filters,
                        mode="rerank",
                    )
                    answer = [row["chunk_id"] for row in x]
                else:
                    text = q + (" example" if param else "")
                    digest = key(rt.local.model_fingerprint, text, "preprocessor", revision)
                    x = manager.run(
                        layer, digest, lambda: rt.local.embedding.query(text), scope=scope
                    )
                    answer = hashlib.sha256(x.tobytes()).hexdigest()
                samples.append(
                    {
                        "case": case,
                        "ms": round((time.perf_counter() - start) * 1000, 3),
                        "response_hash": key(answer),
                    }
                )
                outputs.append(key(answer))

            for case in ("cold", "repeat", "parameter", "changed", "permission", "repeat"):
                request(case)
            manager.invalidate(layer)
            request("invalidate")
            manager.invalidate(layer)
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(request, ["concurrent"] * 2))
            times = sorted(s["ms"] for s in samples)
            stats = manager.stats(services.keys(), name=layer)[0]
            record = {
                "layer": layer,
                "on": on,
                "samples": samples,
                "stats": stats,
                "p50_ms": times[len(times) // 2],
                "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
            }
            record["pg_selects"] = {name: db_calls.count(name) for name in ("vector", "revision")}
            if layer == "sql":
                record["docker_query_jobs"] = stats["computes"]
            if on:
                assert [s["response_hash"] for s in result["cases"][-1]["samples"]] == outputs
            result["cases"].append(record)
            print(layer, on, stats, flush=True)
            (DATA / "cache.json").write_text(json.dumps(result, indent=2), "utf8")


if __name__ == "__main__":
    from research_pilot.runtime import ResearchRuntime

    settings = configure()
    runtime = ResearchRuntime(settings)
    try:
        run(
            runtime,
            Path(
                os.getenv("TRIAL_CSV", "data/integration-acceptance/uci-retail-original-2800.csv")
            ),
        )
    finally:
        runtime.close()
