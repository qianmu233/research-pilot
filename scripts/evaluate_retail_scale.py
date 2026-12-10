"""Read-only retail export, bounded Docker shards and exact additive SQL reconciliation."""
import argparse
import base64
import csv
import hashlib
import itertools
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from research_pilot.sandbox_runner import MAX_UPLOAD, SandboxError, SandboxRunner
from research_pilot.schema import FileUpload
from scripts.evaluate_retail_business import DATASET, database, save

CAP = 20_000
HEADER = ["line", "segment", "units", "net_micro_gbp"]
PLAN = {"group": "segment", "value": "net_micro_gbp", "period": "month"}
SIZES = [1_000, 10_000, 20_000, 100_000, 1_033_036]


def download(erp_env, file):
    from pymysql.cursors import SSCursor

    queries = {}
    with database(erp_env) as conn:
        with conn.cursor() as cur:
            for size in SIZES:
                cur.execute("""SELECT COUNT(*),SUM(micro_net),SUM(quantity) FROM (
                    SELECT quantity,CAST(quantity*unit_price*1000000 AS SIGNED) micro_net FROM retail_line
                    WHERE dataset_id=%s ORDER BY source_row LIMIT %s) sample""", (DATASET, size))
                rows, net, units = cur.fetchone()
                queries[size] = {"rows": rows, "net_micro_gbp": int(net), "units": int(units)}
        started = time.monotonic()
        with conn.cursor(SSCursor) as cur, file.open("w", encoding="utf-8", newline="") as output:
            cur.execute("""SELECT source_row,'all',quantity,CAST(quantity*unit_price*1000000 AS SIGNED)
                           FROM retail_line WHERE dataset_id=%s ORDER BY source_row""", (DATASET,))
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(HEADER)
            writer.writerows(cur)
        export_time = time.monotonic() - started
    return queries, export_time


def run_file(runner, file):
    started = time.monotonic()
    content = file.read_bytes()
    model = FileUpload.model_construct(name="retail-batch.csv", content_base64=base64.b64encode(content).decode())
    try:
        # Exercise the runner's real byte guard even when a large attempted input would also fail the API schema.
        upload = runner.upload(model)
    except SandboxError as exc:
        return {"status": "rejected", "code": str(exc), "bytes": len(content), "elapsed_s": round(time.monotonic()-started, 4)}
    result = runner.execute(uuid.uuid4().hex, upload["file_id"], PLAN)
    record = {key: result[key] for key in ("status", "elapsed_ms", "code", "container_removed", "oom_killed",
                                            "exit_code", "stdout") if key in result}
    record.update(bytes=len(content), elapsed_s=round(time.monotonic() - started, 4), input_sha256=upload["sha256"])
    if result["status"] == "completed":
        data = result["statistics"]
        direct = data["grouped"]["rows"][0]
        unit_stat = data["statistics"]["units"]
        record.update(rows=data["raw_rows"], net_micro_gbp=int(direct["sum"]),
                      units=round(unit_stat["count"] * unit_stat["mean"]), resources=data["execution_resources"])
    return record


def copy_rows(handle, target, max_rows):
    count = 0
    with target.open("w", encoding="utf-8", newline="") as part:
        part.write(",".join(HEADER) + "\n")
        for line in itertools.islice(handle, max_rows):
            part.write(line)
            count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--erp-env", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    final = {"dataset": DATASET, "single_file_row_cap": CAP, "single_file_byte_cap": MAX_UPLOAD,
             "shard_max_rows": CAP, "parallel_containers": 2, "memory_cap_mib_per_container": 256,
             "cpus_per_container": .75, "rows": []}
    with TemporaryDirectory(dir=args.output.parent.resolve()) as folder:
        root = Path(folder)
        file = root / "full.csv"
        expected, secs = download(args.erp_env, file)
        final.update(source_export_seconds=round(secs, 4), source_export_bytes=file.stat().st_size)
        with file.open("rb") as handle:
            final["source_export_sha256"] = hashlib.file_digest(handle, "sha256").hexdigest()
        runner = SandboxRunner(root / "sandbox")
        for size in SIZES:
            item = {"size": size, "expected": expected[size]}
            if size < SIZES[-1]:
                with file.open("r", encoding="utf-8", newline="") as handle:
                    next(handle)
                    assert copy_rows(handle, root / "prefix.csv", size) == size
                item["single"] = run_file(runner, root / "prefix.csv")
            else:
                item["single"] = run_file(runner, file)
            if size <= CAP:
                item["single_sql_exact"] = all(item["single"].get(key) == value for key, value in expected[size].items())
            else:
                started = time.monotonic()
                shards = []
                with file.open("r", encoding="utf-8", newline="") as handle:
                    next(handle)
                    for index, remaining in enumerate(range(size, 0, -CAP), 1):
                        part = root / f"{size}-{index:02d}.csv"
                        assert copy_rows(handle, part, min(CAP, remaining)) == min(CAP, remaining)
                        shards.append(part)
                split_s = time.monotonic() - started
                with ThreadPoolExecutor(max_workers=2) as batch:
                    results = list(batch.map(lambda part: run_file(runner, part), shards))
                totals = {key: sum(part.get(key, 0) for part in results) for key in expected[size]}
                peak = max((entry.get("resources", {}).get("cgroup_peak_bytes") or 0 for entry in results), default=0)
                item["batch"] = {"shards": results, "shard_count": len(shards), "totals": totals,
                                 "peak_container_bytes": peak or None,
                                 "cpu_seconds_sum": sum(entry.get("resources", {}).get("cpu_seconds", 0)
                                                        for entry in results),
                                 "split_seconds": round(split_s, 4), "wall_s": round(time.monotonic() - started, 4),
                                 "sql_exact": totals == expected[size] and all(
                                     entry["status"] == "completed" and entry["container_removed"] for entry in results)}
            final["rows"].append(item)
            save(args.output, final)
            print(size, item["single"]["status"], item.get("batch", {}).get("sql_exact"), flush=True)


if __name__ == "__main__":
    main()
