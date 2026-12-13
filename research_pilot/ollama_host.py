"""Fixed loopback Ollama host and owner-confirmed local model management."""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time

import httpx

BASE = "http://127.0.0.1:11434"
ROOT = Path(__file__).resolve().parents[3] / "data"
PACKAGE = ROOT / "tools/ollama-v0.40.6/ollama.exe"
PIN = json.loads(Path(__file__).with_name("chat-model.lock.json").read_text("utf8"))
NAME = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}(?::[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99})?"


def executable():
    candidates = [PACKAGE, Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "Programs/Ollama/ollama.exe"]
    found = shutil.which("ollama")
    if found:
        candidates.append(Path(found))
    return next((p for p in candidates if p.is_absolute() and p.is_file()), None)


def local_name(name):
    return bool(re.fullmatch(NAME, name) and "cloud" not in name.lower() and ".." not in name)


def read_json(path, payload=None, timeout=3):
    with httpx.Client(base_url=BASE, timeout=timeout, trust_env=False, follow_redirects=False) as client:
        response = client.get(path) if payload is None else client.post(path, json=payload)
        response.raise_for_status()
        return response.json()


def inspect_host():
    result = dict(installed=bool(executable()), running=False, api=False, models=[], preferred=None)
    try:
        version = read_json("/api/version")["version"]
        result.update(running=True, version=version)
        tags = read_json("/api/tags")["models"]
        running = {m["name"]:m for m in read_json("/api/ps")["models"]}
        for tag in tags:
            name = tag["name"]
            digest = tag["digest"].removeprefix("sha256:")
            ok = local_name(name) and not tag.get("remote_host") and bool(re.fullmatch("[a-f0-9]{64}",digest))
            if ok:
                try:
                    meta = read_json("/api/show", {"model":name})
                    ok = "completion" in meta.get("capabilities", []) and not meta.get("remote_host") and not meta.get("remote_model")
                except (httpx.HTTPError, ValueError, TypeError):
                    ok = False
            if name == PIN["model"] and digest != PIN["manifest_sha256"]:
                ok = False
            result["models"].append(dict(name=name, size=tag["size"], digest=digest, loaded=name in running,
                                         vram=running.get(name,{}).get("size_vram"),
                                         available=ok, ref="local:"+name))
        available = [m for m in result["models"] if m["available"]]
        available.sort(key=lambda m:(m["name"]!=PIN["model"], "qwen" not in m["name"].lower(), m["size"]))
        result.update(api=True,preferred=available[0]["ref"] if available else None)
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        result.update(error="OLLAMA_API_UNAVAILABLE", models=[])
    return result


def start():
    status = inspect_host()
    exe = executable()
    if status["running"] or not exe or os.name != "nt":
        return status
    env = {k:os.environ[k] for k in ("SystemRoot","USERPROFILE","LOCALAPPDATA","APPDATA","PATH","TEMP","TMP",
                                     "OLLAMA_MODELS","WINDIR") if k in os.environ}
    if exe == PACKAGE:
        home = ROOT / "ollama-home"
        env.update(USERPROFILE=str(home), LOCALAPPDATA=str(home/"AppData/Local"),
                   APPDATA=str(home/"AppData/Roaming"), OLLAMA_MODELS=str(ROOT/"ollama-models"))
    env.update(OLLAMA_HOST=BASE.removeprefix("http://"), OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1",
               OLLAMA_MAX_LOADED_MODELS="1", CUDA_VISIBLE_DEVICES="-1", ROCR_VISIBLE_DEVICES="-1",
               OLLAMA_CONTEXT_LENGTH="8192")
    try:
        process = subprocess.Popen([str(exe),"serve"], env=env, cwd=exe.parent, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(18):
            time.sleep(.5)
            status = inspect_host()
            if status["api"] or process.poll() is not None:
                break
    except OSError:
        status["error"] = "OLLAMA_START_FAILED"
    return status


def installed(name, digest=None):
    hit = next((m for m in inspect_host()["models"] if m["name"]==name and m["available"]),None)
    if not hit or digest and hit["digest"]!=digest:
        raise ValueError("LOCAL_MODEL_UNAVAILABLE_OR_CHANGED")
    return hit


def manifest_size(name):
    repo, _, tag = name.partition(":")
    with httpx.Client(trust_env=False, timeout=8) as client:
        url = "https://registry.ollama.ai/v2/library/"+repo+"/manifests/"+(tag or "latest")
        response = client.get(url)
        response.raise_for_status()
        data = response.json()
        return sum(int(x["size"]) for x in [*data["layers"],data["config"]])


class HostManager:
    def __init__(self):
        self.lock = threading.RLock()
        self.plan = None
        self.progress = {}
        self.checks = {}

    def preview(self, action, name, actor):
        if not local_name(name) or action not in {"pull","delete"}:
            raise ValueError("INVALID_LOCAL_MODEL")
        if ":" not in name:
            name += ":latest"
        state = inspect_host()
        if not state["api"]:
            raise ValueError("OLLAMA_API_UNAVAILABLE")
        model = next((m for m in state["models"] if m["name"]==name),None)
        if action=="pull":
            if model:
                raise ValueError("MODEL_ALREADY_INSTALLED")
            try:
                size = manifest_size(name)
                if size <= 0:
                    raise ValueError
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                raise ValueError("MODEL_SIZE_UNKNOWN") from None
        else:
            if not model or model["loaded"]:
                raise ValueError("MODEL_MISSING_OR_LOADED")
            size = model["size"]
        plan = dict(action=action, name=name, size=size, confirmation=secrets.token_hex(24))
        with self.lock:
            self.plan = (actor, time.monotonic()+120, plan, model)
        return plan

    def confirm(self, actor, name, confirmation):
        with self.lock:
            if not self.plan or self.progress.get("running"):
                raise ValueError("PLAN_EXPIRED_OR_BUSY")
            who, until, plan, old = self.plan
            if (actor!=who or until<time.monotonic() or name!=plan["name"]
                    or not secrets.compare_digest(confirmation,plan["confirmation"])):
                raise ValueError("INVALID_CONFIRMATION")
            self.plan = None
            state = inspect_host()
            if not state["api"] or old!=next((m for m in state["models"] if m["name"]==name),None):
                raise ValueError("MODEL_STATE_CHANGED")
            if old:
                with httpx.Client(base_url=BASE,trust_env=False,timeout=20) as c:
                    c.request("DELETE","/api/delete",json={"model":name}).raise_for_status()
                self.progress = dict(name=name, running=False, status="deleted")
                return self.progress
            if manifest_size(name)!=plan["size"]:
                raise ValueError("MODEL_STATE_CHANGED")
            self.progress = dict(name=name, running=True, total=plan["size"], completed=0, status="pulling")
            threading.Thread(target=self._pull, args=(name,),daemon=True).start()
            return self.progress

    def _pull(self,name):
        chunks = {}
        until = time.monotonic()+3600
        try:
            with httpx.stream("POST",BASE+"/api/pull",json={"model":name,"stream":True},
                              timeout=90,trust_env=False) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    data = json.loads(line)
                    if data.get("error") or time.monotonic()>until:
                        break
                    if data.get("digest") and "completed" in data:
                        chunks[data["digest"]] = int(data["completed"])
                        self.progress["completed"] = sum(chunks.values())
                    if data.get("status")=="success":
                        self.progress.update(status="success", completed=self.progress["total"], running=False)
                        return
        except Exception:
            pass
        self.progress.update(status="failed",running=False)
