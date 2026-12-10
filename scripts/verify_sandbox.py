"""Measure the registered script against frozen table answers and fixed Docker probes."""
import argparse
import base64
import json
import shutil
import tempfile
import uuid
from pathlib import Path
from zipfile import ZipFile

from research_pilot.sandbox_runner import SandboxRunner
from research_pilot.schema import FileUpload

FIXTURE = Path(__file__).resolve().parents[1] / "benchmarks" / "skills_upgrade" / "table-fixtures.json"


def excel(rows, target):
    ns = "http://schemas.openxmlformats.org"
    cells = []
    for line, row in enumerate(rows, 1):
        contents = []
        for col, value in enumerate(row):
            coord = f"{chr(65 + col)}{line}"
            if isinstance(value, str):
                from xml.sax.saxutils import escape

                contents.append(f'<c r="{coord}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            elif value is not None:
                contents.append(f'<c r="{coord}" t="n"><v>{value}</v></c>')
        cells.append(f'<row r="{line}">{"".join(contents)}</row>')
    with ZipFile(target, "w") as out:
        out.writestr("[Content_Types].xml", f'<Types xmlns="{ns}/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                     '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        for path, kind, part in (("_rels/.rels", "officeDocument", "xl/workbook.xml"),
                                 ("xl/_rels/workbook.xml.rels", "worksheet", "worksheets/sheet1.xml")):
            out.writestr(path, f'<Relationships xmlns="{ns}/package/2006/relationships">'
                         f'<Relationship Id="rId1" Type="{ns}/officeDocument/2006/relationships/{kind}" Target="{part}"/>'
                         '</Relationships>')
        out.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}/spreadsheetml/2006/main" '
                     f'xmlns:r="{ns}/officeDocument/2006/relationships"><sheets>'
                     '<sheet name="Fixture" sheetId="1" r:id="rId1"/></sheets></workbook>')
        out.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{ns}/spreadsheetml/2006/main">'
                     f'<sheetData>{"".join(cells)}</sheetData></worksheet>')


def fixtures():
    return json.loads(FIXTURE.read_text("utf-8"))


def write_sample(case, root):
    file = root / case["file"]
    if file.suffix == ".xlsx":
        excel(case["table"], file)
    else:
        import csv

        with file.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(case["table"])
    return file


def measurements(data, case):
    labels = case["table"][0]
    return [data["rows"], data["duplicates_removed"], data["missing_values"][labels[2]],
            data["statistics"][labels[2]]["mean"], *[row["sum"] for row in data["grouped"]["rows"]],
            *[row["sum"] for row in data["trend"]["rows"]]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--probes", action="store_true")
    parser.add_argument("--sample-dir", type=Path, help="Also write the two reproducible synthetic inputs")
    args = parser.parse_args()
    results = {"tables": [], "checks": []}
    with tempfile.TemporaryDirectory(dir=args.output.parent.resolve()) as work:
        root = Path(work)
        runner = SandboxRunner(root / "sandbox")
        inspect = runner.command(["image", "inspect", "--format", "{{.Id}}",
                                  "researchpilot-data-sandbox:local"], timeout=10)
        results["image"] = inspect.stdout.decode().strip() if inspect.returncode == 0 else None
        if args.probes:
            for name in ("boundary", "pids", "memory", "sleep", "loop"):
                result = runner.probe(name)
                if name == "boundary":
                    payload = json.loads(result.get("stdout") or "{}")
                    passed = result["status"] == "completed" and len(payload) == 9 and all(payload.values())
                elif name == "pids":
                    passed = json.loads(result.get("stdout") or "{}").get("process_limit_denied") is True
                elif name == "memory":
                    passed = result.get("oom_killed") is True
                elif name == "sleep":
                    passed = result.get("code") == "SANDBOX_TIMEOUT"
                else:
                    passed = result.get("exit_code") == 137 and result.get("oom_killed") is False
                results["checks"].append({"probe": name, "passed": passed and result["container_removed"], **result})
        for index, case in enumerate(fixtures()):
            path = write_sample(case, root)
            if args.sample_dir:
                args.sample_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, args.sample_dir / path.name)
            upload = runner.upload(FileUpload(name=path.name, content_base64=base64.b64encode(path.read_bytes()).decode()))
            task = uuid.uuid4().hex
            outcome = runner.execute(task, upload["file_id"], case["plan"])
            measured = measurements(outcome["statistics"], case) if outcome["status"] == "completed" else []
            results["tables"].append({"file": path.name, "expected": case["expected"], "actual": measured,
                                      "passed": measured == case["expected"], "input": upload, **outcome})
            if index == 0 and outcome["status"] == "completed":
                shutil.copyfile(runner.asset(task, "chart.png"), args.output.parent / "sandbox-chart.png")
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print([(row.get("file") or row.get("probe"), row["passed"])
           for row in results["tables"] + results["checks"]])
    return int(not all(row["passed"] for row in results["tables"] + results["checks"]))


if __name__ == "__main__":
    raise SystemExit(main())
