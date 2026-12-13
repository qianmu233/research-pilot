"""Loopback discovery and explicit, role-gated task model binding."""
from dataclasses import replace
import os
import re
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import ollama_host as host
from .local_llm import LocalStructuredModel


class OllamaProvider(LocalStructuredModel):
    def preflight(self, timeout):
        host.installed(self.settings.model_name, self.identity["manifest_sha256"])

    def input_size(self, system, content):
        if self.byte_bound:
            return len((system + content).encode())
        try:
            return super().input_size(system, content)
        except (ModuleNotFoundError, FileNotFoundError):
            self.byte_bound = True
            return len((system + content).encode())


def admin_profiles():
    # Never send an existing DeepSeek key to a different origin.
    specs = [
        ("deepseek", "https://api.deepseek.com", "deepseek-flash", "RESEARCH_OPENAI_API_KEY"),
        ("openai", os.getenv("RESEARCH_COMPAT_BASE_URL",""), os.getenv("RESEARCH_COMPAT_MODEL",""),
         "RESEARCH_COMPAT_API_KEY"),
    ]
    for provider, base, model, key in specs:
        try:
            url = urlsplit(base)
            if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query
                    or url.fragment or url.port not in (None,443) or not re.fullmatch(r"[\w./-]{1,120}",model)
                    or not re.fullmatch(r"[/\w.-]*",url.path)):
                continue
        except ValueError:
            continue
        yield provider, base.rstrip("/"), model, os.getenv(key, "").strip()


def authorize(identity, provider):
    if identity["role"] != "ADMIN" and provider != "ollama":
        raise HTTPException(403, "MODEL_FORBIDDEN")


class Registry:
    def __init__(self):
        self.manager = host.HostManager()
        self.cloud_status = {}

    def bind(self, rt, identity, provider, ref=None, saved=None):
        cfg, model, info = self.resolve(rt, identity, provider, ref, saved)
        if provider == "mock":
            return rt.profiles["mock"]
        return rt.bind_model(cfg, model, info)

    def resolve(self, rt, identity, provider, ref=None, saved=None):
        provider = provider or "ollama"
        authorize(identity, provider)
        saved = saved or {}
        if provider == "mock" and ref in (None,"mock") and "mock" in rt.profiles:
            mock = rt.profiles["mock"]
            return mock.settings, mock.model, mock.model_identity
        if provider == "ollama":
            ref = ref or host.inspect_host()["preferred"]
            if not ref or not ref.startswith("local:"):
                raise HTTPException(409,"LOCAL_MODEL_UNAVAILABLE")
            try:
                item = host.installed(ref[6:], saved.get("manifest_sha256"))
            except ValueError:
                raise HTTPException(409,"LOCAL_MODEL_UNAVAILABLE_OR_CHANGED") from None
            cfg = replace(rt.settings, model_backend="ollama", model_name=item["name"],
                          model_base_url=host.BASE+"/v1", model_api_key="")
            model = OllamaProvider(cfg)
            model.byte_bound = item["digest"] != host.PIN["manifest_sha256"]
            pin = {} if model.byte_bound or item["name"] != host.PIN["model"] else host.PIN
            info = {**pin,"provider":"ollama","model":item["name"],"manifest_sha256":item["digest"],
                    "base_url":cfg.model_base_url, "ref":ref}
        else:
            from .deepseek import DeepSeekStructuredModel, OpenAICompatibleProvider
            profile = next((p for p in admin_profiles() if p[0]==provider and p[3]),None)
            if not profile or ref not in (None,provider):
                raise HTTPException(409,"MODEL_UNAVAILABLE")
            _, base, name, key = profile
            cfg = replace(rt.settings, model_backend=provider,model_name=name,model_base_url=base,
                          model_api_key=key,model_context_tokens=24576,task_max_token_units=120000,
                          task_max_estimated_usd=.055 if provider=="deepseek" else 0)
            model = (DeepSeekStructuredModel if provider=="deepseek" else OpenAICompatibleProvider)(cfg)
            info = {**model.identity, "ref":provider}
        if cfg.evidence_quality:
            info["evidence_profile"] = "v2"
        if any(k in saved and saved[k]!=info.get(k) for k in ("model","base_url","provider","ref","manifest_sha256")):
            raise HTTPException(409,"PINNED_MODEL_UNAVAILABLE")
        return cfg, model, info

    def restore(self, rt, identity, task):
        saved = task["research"].get("model") or {}
        provider = saved.get("provider") or ("ollama" if saved.get("manifest_sha256") else None)
        if not provider or not saved.get("model"):
            raise HTTPException(409,"PINNED_MODEL_UNAVAILABLE")
        ref = saved.get("ref") or ("local:"+saved["model"] if provider=="ollama" else provider)
        return self.bind(rt,identity,provider,ref,saved)


class LocalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1,max_length=200)
    confirmation: str = Field(default="",pattern="^[a-f0-9]{0,48}$")


def install(app, registry):
    manager = registry.manager

    @app.get("/api/models")
    def catalog(request: Request):
        admin = request.state.identity["role"] == "ADMIN"
        local = host.inspect_host()
        for m in local["models"]:
            m["check"] = manager.checks.get(m["digest"])
        data = dict(local=local, manage=admin)
        if admin:
            data.update(progress=manager.progress, cloud=[
                dict(provider=p,ref=p,name=name,configured=bool(key),status=registry.cloud_status.get(p))
                for p,_,name,key in admin_profiles()])
        return data

    @app.post("/api/models/check")
    def check(body: LocalInput):
        try:
            m = host.installed(body.name)
            start = time.monotonic()
            result = host.read_json("/api/generate",dict(model=body.name,prompt="请只回复 OK",stream=False,
                                    options={"num_predict":16,"temperature":0}),timeout=90)
            ok = bool(result.get("done") and result.get("response","").strip() and result.get("model")==body.name)
            record = dict(ok=ok,seconds=round(time.monotonic()-start,3),tokens=result.get("eval_count"))
            manager.checks[m["digest"]] = record
            return record
        except (ValueError,httpx.HTTPError,AttributeError):
            raise HTTPException(409,"LOCAL_INFERENCE_FAILED") from None

    @app.post("/api/models/cloud/{provider}")
    def test_cloud(provider: str, request: Request):
        authorize(request.state.identity, "cloud")
        for p, base, model, key in admin_profiles():
            if provider==p and key:
                try:
                    r = httpx.get(base+"/models",headers={"Authorization":"Bearer "+key},timeout=8,
                                  trust_env=False,follow_redirects=False)
                    ok = r.is_success and any(x["id"]==model for x in r.json()["data"])
                except (ValueError,KeyError,TypeError,httpx.HTTPError):
                    ok = False
                registry.cloud_status[p] = ok
                return {"ok":ok}
        raise HTTPException(409,"MODEL_UNAVAILABLE")

    @app.post("/api/models/start")
    def start(request: Request):
        authorize(request.state.identity, "manage")
        return host.start()

    @app.post("/api/models/manage/{action}")
    def manage(action: str, body: LocalInput, request: Request):
        actor = request.state.identity
        authorize(actor, "manage")
        try:
            if action=="confirm":
                return manager.confirm(actor["id"],body.name,body.confirmation)
            return manager.preview(action,body.name,actor["id"])
        except ValueError as e:
            code = str(e)
            raise HTTPException(409,code if re.fullmatch("[A-Z_]+",code) else "MODEL_OPERATION_FAILED") from None
        except (httpx.HTTPError,KeyError,TypeError):
            raise HTTPException(409,"MODEL_OPERATION_FAILED") from None
