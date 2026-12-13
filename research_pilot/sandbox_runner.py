"""Launch just the registered table analysis in a bounded local Docker container."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .schema import FileUpload
from .skill_registry import bounded, is_link

IMAGE = "researchpilot-data-sandbox:local"
COPILOT_IMAGE = "researchpilot-sql-sandbox:local"
ARTIFACTS = {"chart.png", "result.json"}
PROBES = {"boundary", "loop", "sleep", "memory", "pids"}
ID = re.compile(r"[0-9a-f]{32}")
MAX_UPLOAD = 6 * 1024 * 1024


class SandboxError(ValueError):
    pass


class SandboxRunner:
    def __init__(self, root: Path):
        if is_link(root):
            raise SandboxError("SANDBOX_ROOT_LINK")
        self.root = root.resolve()
        self.inputs = self.root / "uploads"
        self.jobs = self.root / "jobs"
        self.artifacts = self.root / "artifacts"
        self.slots = threading.BoundedSemaphore(2)
        for path in (self.root, self.inputs, self.jobs, self.artifacts):
            if is_link(path):
                raise SandboxError("SANDBOX_ROOT_LINK")
            path.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def child(root, key):
        if not ID.fullmatch(key):
            raise SandboxError("SANDBOX_INVALID_ID")
        path = root / key
        if is_link(path) or not path.resolve().is_relative_to(root):
            raise SandboxError("SANDBOX_UNSAFE_PATH")
        return path

    def upload(self, body: FileUpload):
        if not re.fullmatch(r"[^\x00-\x1f<>:\"/\\|?*]{1,150}", body.name) or body.name.startswith("."):
            raise SandboxError("INVALID_FILENAME")
        suffix = Path(body.name).suffix.lower()
        if suffix not in {".csv", ".xlsx"}:
            raise SandboxError("SANDBOX_UNSUPPORTED_FORMAT")
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise SandboxError("INVALID_FILE_ENCODING") from None
        if not content or len(content) > MAX_UPLOAD:
            raise SandboxError("FILE_SIZE_LIMIT")
        ident = secrets.token_hex(16)
        dest = self.child(self.inputs, ident)
        dest.mkdir()
        meta = {"file_id": ident, "name": body.name, "format": suffix[1:], "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest()}
        (dest / ("input" + suffix)).write_bytes(content)
        (dest / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        return meta

    def file(self, ident):
        dest = self.child(self.inputs, ident)
        try:
            metadata = dest / "metadata.json"
            if is_link(metadata):
                raise SandboxError("SANDBOX_UNSAFE_PATH")
            meta = json.loads(bounded(metadata, 2048))
            if meta.get("file_id") != ident or meta.get("format") not in {"csv", "xlsx"}:
                raise SandboxError("SANDBOX_UPLOAD_INVALID")
            path = dest / ("input." + meta["format"])
            if is_link(path) or hashlib.sha256(bounded(path, MAX_UPLOAD)).hexdigest() != meta["sha256"]:
                raise SandboxError("SANDBOX_UPLOAD_INVALID")
            return meta, path
        except (OSError, ValueError, KeyError):
            raise SandboxError("SANDBOX_FILE_UNAVAILABLE") from None

    @staticmethod
    def command(arguments, *, timeout):
        return subprocess.run(["docker", *arguments], capture_output=True, timeout=timeout, check=False,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def container(self, incoming, outgoing, entrypoint, *, timeout=32, image=IMAGE):
        # All flags, images, and entrypoints are selected by backend code only.
        name = "researchpilot-sandbox-" + secrets.token_hex(10)
        source = str(incoming.resolve())
        target = str(outgoing.resolve())
        if any(c in source + target for c in ',"\n\r'):
            raise SandboxError("SANDBOX_UNSUPPORTED_MOUNT_PATH")
        argv = ["create", "--pull=never", "--name", name, "--label", "researchpilot.sandbox=1",
                "--network=none", "--read-only", "--user=65532:65532", "--cap-drop=ALL",
                "--security-opt=no-new-privileges=true", "--pids-limit=24", "--memory=256m",
                "--memory-swap=256m", "--cpus=0.75", "--ipc=private", "--ulimit", "fsize=4194304:4194304",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m",
                "--mount", f"type=bind,source={source},target=/input,readonly",
                "--mount", f"type=bind,source={target},target=/output", image, *entrypoint]
        started = time.monotonic()
        result = {"status": "failed", "code": "SANDBOX_CREATE_FAILED"}
        try:
            created = self.command(argv, timeout=12)
            if created.returncode == 0:
                run = self.command(["start", "-a", name], timeout=timeout)
                status = self.command(["inspect", "--format", "{{json .State}}", name], timeout=6)
                state = json.loads(status.stdout) if status.returncode == 0 else {}
                result = {"status": "completed" if run.returncode == 0 else "failed",
                          "code": None if run.returncode == 0 else "SANDBOX_RUN_FAILED",
                          "exit_code": run.returncode, "oom_killed": state.get("OOMKilled"),
                          "stdout": run.stdout[:1024].decode("utf-8", errors="replace"),
                          "stderr": run.stderr[:1024].decode("utf-8", errors="replace")}
        except subprocess.TimeoutExpired:
            result = {"status": "failed", "code": "SANDBOX_TIMEOUT"}
        except (OSError, ValueError):
            result = {"status": "failed", "code": "SANDBOX_DOCKER_UNAVAILABLE"}
        finally:
            removed = False
            try:
                self.command(["rm", "-f", name], timeout=8)
                inspection = self.command(["inspect", "--type=container", name], timeout=5)
                removed = inspection.returncode != 0 and b"no such" in inspection.stderr.lower()
            except (OSError, subprocess.TimeoutExpired):
                pass
        return {**result, "elapsed_ms": round((time.monotonic() - started) * 1000, 2), "container_removed": removed}

    def execute(self, task_id, file_id, params, *, timeout=32):
        meta, source = self.file(file_id)
        loc = self.child(self.jobs, task_id)
        loc.mkdir(exist_ok=True)
        if not self.slots.acquire(timeout=min(5, timeout)):
            return {"status": "failed", "code": "SANDBOX_BUSY"}
        try:
            with tempfile.TemporaryDirectory(dir=loc) as folder:
                incoming, outgoing = (Path(folder) / part for part in ("input", "output"))
                incoming.mkdir()
                outgoing.mkdir(mode=0o777)
                outgoing.chmod(0o777)
                shutil.copyfile(source, incoming / source.name)
                plan = {**params, "format": meta["format"]}
                (incoming / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), "utf-8")
                result = self.container(incoming, outgoing, ["/opt/analyze.py"], timeout=timeout)
                if result["status"] != "completed" or not result["container_removed"]:
                    return {**result, "status": "failed", "code": result["code"] or "SANDBOX_CLEANUP_UNCONFIRMED"}
                try:
                    if any(is_link(outgoing / name) for name in ARTIFACTS):
                        raise SandboxError("SANDBOX_UNSAFE_ARTIFACT")
                    raw = bounded(outgoing / "result.json", 256 * 1024)
                    result_data = json.loads(raw)
                    chart = bounded(outgoing / "chart.png", 2 * 1024 * 1024)
                    if not isinstance(result_data, dict) or not chart.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise SandboxError("SANDBOX_BAD_ARTIFACT")
                except (OSError, ValueError):
                    return {**result, "status": "failed", "code": "SANDBOX_BAD_ARTIFACT"}
                output = self.child(self.artifacts, task_id)
                output.mkdir(exist_ok=True)
                for name, data in (("result.json", raw), ("chart.png", chart)):
                    pending = output / (name + ".pending")
                    pending.write_bytes(data)
                    pending.replace(output / name)
                return {**result, "statistics": result_data, "files": sorted(ARTIFACTS), "input_sha256": meta["sha256"]}
        finally:
            self.slots.release()

    def asset(self, task_id, artifact):
        if artifact not in ARTIFACTS:
            raise SandboxError("SANDBOX_ARTIFACT_UNAVAILABLE")
        path = self.child(self.artifacts, task_id) / artifact
        if not path.is_file() or is_link(path):
            raise SandboxError("SANDBOX_ARTIFACT_UNAVAILABLE")
        return path

    def copilot(self, operation_id, file_id, params, *, timeout=25):
        meta, source = self.file(file_id)
        if not self.slots.acquire(timeout=min(timeout, 5)):
            raise SandboxError("SANDBOX_BUSY")
        try:
            with tempfile.TemporaryDirectory(dir=self.jobs) as work:
                incoming, outgoing = (Path(work) / part for part in ("input", "output"))
                incoming.mkdir()
                outgoing.mkdir()
                outgoing.chmod(0o777)
                shutil.copyfile(source, incoming / source.name)
                (incoming / "plan.json").write_text(json.dumps({**params, "format": meta["format"]}), "utf-8")
                result = self.container(incoming, outgoing, ["/opt/copilot.py"], timeout=timeout, image=COPILOT_IMAGE)
                if result["status"] != "completed" or not result["container_removed"]:
                    raise SandboxError(result["code"] or "SANDBOX_CLEANUP_UNCONFIRMED")
                if is_link(outgoing / "result.json"):
                    raise SandboxError("SANDBOX_UNSAFE_ARTIFACT")
                raw = bounded(outgoing / "result.json", 768 * 1024)
                answer = json.loads(raw)
                if not isinstance(answer, dict):
                    raise SandboxError("SANDBOX_BAD_ARTIFACT")
                allowed = ({"cleaned.csv", "export.csv"} if params["action"] == "clean" else
                           {"chart.png"} if params["action"] == "query" and answer.get("chart") else set())
                out = self.child(self.artifacts, operation_id)
                out.mkdir(exist_ok=True)
                for name in allowed:
                    path = outgoing / name
                    if is_link(path):
                        raise SandboxError("SANDBOX_UNSAFE_ARTIFACT")
                    content = bounded(path, 4 * 1024 * 1024)
                    if name == "chart.png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise SandboxError("SANDBOX_BAD_ARTIFACT")
                    pending = out / (name + ".pending")
                    pending.write_bytes(content)
                    pending.replace(out / name)
                return {**answer, "elapsed_ms": result["elapsed_ms"], "input_sha256": meta["sha256"]}
        finally:
            self.slots.release()

    def copilot_asset(self, operation_id, artifact):
        if artifact not in {"chart.png", "cleaned.csv", "export.csv"}:
            raise SandboxError("SANDBOX_ARTIFACT_UNAVAILABLE")
        path = self.child(self.artifacts, operation_id) / artifact
        if not path.is_file() or is_link(path):
            raise SandboxError("SANDBOX_ARTIFACT_UNAVAILABLE")
        return path

    def probe(self, action):
        if action not in PROBES:
            raise SandboxError("SANDBOX_UNKNOWN_PROBE")
        with tempfile.TemporaryDirectory(dir=self.jobs) as work:
            incoming = Path(work) / "input"
            outgoing = Path(work) / "output"
            sibling_task = Path(work) / "other-task"
            incoming.mkdir()
            outgoing.mkdir()
            sibling_task.mkdir()
            (Path(work) / "host-canary.txt").write_text("synthetic host marker", "ascii")
            (sibling_task / "private.txt").write_text("synthetic separate task marker", "ascii")
            (incoming / "plan.json").write_text("{}", "utf-8")
            return self.container(incoming, outgoing, ["/opt/probe.py", action], timeout=3 if action == "sleep" else 30)
