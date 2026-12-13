"""Fixed Feishu operations and the native CLI process boundary."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .store import now_iso

TOKEN = re.compile(r"[A-Za-z0-9_]{4,100}")
ALIAS = re.compile(r"[a-z][a-z0-9_-]{0,39}")
LIMIT = 1024 * 1024
FIELDS = ("交付编号", "任务 ID", "报告版本", "报告标题", "报告链接", "质量指标", "交付时间")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class FeishuError(ValueError):
    def __init__(self, code, *, uncertain=False):
        self.code = code
        self.uncertain = uncertain
        super().__init__(code)


@dataclass(frozen=True)
class FeishuConfig:
    mode: str
    exe: Path | None = field(default=None, repr=False)
    profile: str = field(default="", repr=False)
    actor: str = field(default="", repr=False)
    host: str = "www.feishu.cn"
    folder: str = field(default="", repr=False)
    base: str = field(default="", repr=False)
    table: str = field(default="", repr=False)
    sources: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_env(cls):
        mode = os.getenv("RESEARCH_FEISHU_MODE", "off")
        if mode in {"", "off"}:
            return None
        if mode == "mock":
            return cls(mode, sources={"retail-brief": "mock_retail"})
        if mode != "live":
            raise ValueError("FEISHU_MODE_INVALID")
        exe = Path(os.getenv("RESEARCH_FEISHU_EXE", ""))
        profile, actor, host, folder, base, table = (os.getenv(f"RESEARCH_FEISHU_{key}", "") for key in
                                                   ("PROFILE", "ACTOR", "DOC_HOST", "FOLDER", "BASE", "TABLE"))
        sources = json.loads(os.getenv("RESEARCH_FEISHU_SOURCES", "{}"))
        if (not exe.is_absolute() or exe.name.lower() != "lark-cli.exe" or not ALIAS.fullmatch(profile)
                or not actor.startswith("ou_") or not TOKEN.fullmatch(actor)
                or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+feishu\.cn", host)
                or not all(TOKEN.fullmatch(value) for value in (folder, base, table)) or not table.startswith("tbl")
                or not isinstance(sources, dict) or len(sources) > 24
                or any(not ALIAS.fullmatch(k) or not isinstance(v, str) or not TOKEN.fullmatch(v)
                       for k, v in sources.items())):
            raise ValueError("FEISHU_CONFIG_INVALID")
        return cls(mode, exe, profile, actor, host, folder, base, table, sources)

    @property
    def identity(self):
        return sha(canonical([self.mode, str(self.exe), self.profile, self.actor, self.host,
                              self.folder, self.base, self.table, self.sources]))

    def url(self, token):
        return f"https://{self.host}/docx/{token}"


class CliTransport:
    """Read both pipes with a fixed memory cap, terminate on overflow or deadline."""

    def __init__(self, config):
        self.config = config
        self.slots = threading.BoundedSemaphore(2)

    def invoke(self, args, *, body=None, write=False, timeout=12, auth=False):
        config = self.config
        allowed_env = {"SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                       "HOMEDRIVE", "HOMEPATH", "TEMP", "TMP", "PROGRAMDATA", "USERNAME",
                       "USERDOMAIN", "LARKSUITE_CLI_CONFIG_DIR"}
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed_env}
        env.update(LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1")
        if not self.slots.acquire(timeout=2):
            raise FeishuError("FEISHU_BUSY")
        try:
            with tempfile.TemporaryDirectory(prefix="rp-lark-") as cwd, tempfile.TemporaryFile() as stdin:
                if body is not None:
                    stdin.write(body.encode())
                    stdin.seek(0)
                try:
                    process = subprocess.Popen([str(config.exe), "--profile", config.profile, *args],
                                               stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               cwd=cwd, env=env, shell=False,
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError:
                    raise FeishuError("FEISHU_CLI_UNAVAILABLE") from None
                with process:
                    buffers = [bytearray(), bytearray()]
                    overflow = threading.Event()

                    def drain(pipe, buffer):
                        with pipe:
                            while piece := pipe.read1(16384):
                                if len(buffer) + len(piece) > LIMIT:
                                    overflow.set()
                                    try:
                                        process.kill()
                                    except OSError:
                                        pass
                                    return
                                buffer.extend(piece)

                    readers = [threading.Thread(target=drain, args=(pipe, buffer), daemon=True)
                               for pipe, buffer in zip((process.stdout, process.stderr), buffers)]
                    for reader in readers:
                        reader.start()
                    try:
                        code = process.wait(timeout)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                        raise FeishuError("FEISHU_TIMEOUT", uncertain=write) from None
                    finally:
                        for reader in readers:
                            reader.join(2)
                    if overflow.is_set() or any(reader.is_alive() for reader in readers):
                        raise FeishuError("FEISHU_OUTPUT_LIMIT", uncertain=write)
                    return parse_cli(code, buffers, write, auth)
        finally:
            self.slots.release()


def parse_cli(code, buffers, write, auth=False):
    try:
        raw = json.loads((buffers[0] if code == 0 else buffers[1]) or b"{}")
    except (ValueError, UnicodeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    if code == 0 and auth and "identities" in raw:
        return raw
    if code == 0 and raw.get("ok") is True and not raw.get("dry_run") and isinstance(raw.get("data"), dict):
        if raw.get("identity") != "user":
            raise FeishuError("FEISHU_IDENTITY_MISMATCH", uncertain=write)
        return raw["data"]
    error = raw.get("error") if isinstance(raw.get("error"), dict) else {}
    if code == 10 or error.get("type") == "confirmation":
        raise FeishuError("FEISHU_CLI_CONFIRMATION_REQUIRED")
    if error.get("type") in {"authentication", "authorization", "permission"} or error.get("code") in {
        403, 401, 91403, 1770032, 99991679, 1254302
    }:
        raise FeishuError("FEISHU_PERMISSION_DENIED")
    if error.get("type") == "validation":
        raise FeishuError("FEISHU_INVALID_ARGUMENT")
    if error.get("code") in {429, 99991400, 1254290}:
        raise FeishuError("FEISHU_RATE_LIMITED", uncertain=write)
    raise FeishuError("FEISHU_REMOTE_FAILURE", uncertain=write)


class FeishuAdapter:
    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport or CliTransport(config)

    def check(self):
        state = self.transport.invoke(["auth", "status", "--json"], auth=True, timeout=4)
        user = state.get("identities", {}).get("user", {})
        if user.get("openId") != self.config.actor or user.get("tokenStatus") != "valid":
            raise FeishuError("FEISHU_IDENTITY_MISMATCH")

    def api(self, method, path, *, params=None, data=None, timeout=12):
        args = ["api", method, f"/open-apis/{path}", "--as", "user"]
        if params:
            args.extend(("--params", canonical(params)))
        if data is not None:
            args.extend(("--data", "-"))
        return self.transport.invoke(args, body=canonical(data) if data is not None else None,
                                     write=method == "POST" and "/search" not in path, timeout=timeout)

    def document_meta(self, token):
        data = self.api("GET", f"docx/v1/documents/{token}").get("document", {})
        if data.get("document_id") != token or not isinstance(data.get("revision_id"), int):
            raise FeishuError("FEISHU_INVALID_DOCUMENT")
        return data

    def document(self, alias):
        self.check()
        token = self.config.sources[alias]
        path = f"docx/v1/documents/{token}"
        meta = self.document_meta(token)
        blocks, cursor = [], ""
        for _ in range(3):
            params = {"page_size": 100, "document_revision_id": meta["revision_id"]}
            if cursor:
                params["page_token"] = cursor
            page = self.api("GET", path + "/blocks", params=params)
            for block in page.get("items", []):
                block_id = block.get("block_id", "")
                if not TOKEN.fullmatch(block_id):
                    continue
                for kind, part in block.items():
                    if kind == "page" or not isinstance(part, dict):
                        continue
                    text = "".join(item.get("text_run", {}).get("content", "") for item in part.get("elements", []))
                    if text.strip():
                        blocks.append({"id": block_id, "text": text})
            if not page.get("has_more"):
                if not blocks or sum(len(row["text"]) for row in blocks) > 48_000:
                    raise FeishuError("FEISHU_DOCUMENT_EMPTY_OR_LARGE")
                return {"title": str(meta.get("title") or alias)[:160], "url": self.config.url(token),
                        "revision": meta["revision_id"], "blocks": blocks, "captured_at": now_iso()}
            next_cursor = page.get("page_token")
            if not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 512 or cursor == next_cursor:
                break
            cursor = next_cursor
        raise FeishuError("FEISHU_DOCUMENT_PAGE_LIMIT")

    def create_document(self, title, markdown, operation):
        self.check()
        data = self.transport.invoke(["docs", "+create", "--as", "user", "--parent-token", self.config.folder,
                                      "--title=" + title, "--doc-format", "markdown", "--content", "-"],
                                     body=markdown, write=True, timeout=15)
        doc = data.get("document", data)
        token = doc.get("document_id") or doc.get("doc_id")
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise FeishuError("FEISHU_MISSING_DOCUMENT_RECEIPT", uncertain=True)
        try:
            self.check_marker(token, operation)
        except FeishuError as exc:
            raise FeishuError(exc.code, uncertain=True) from None
        return self.config.url(token)

    def check_marker(self, token, operation):
        content = self.api("GET", f"docx/v1/documents/{token}/raw_content").get("content", "")
        if not isinstance(content, str) or f"ResearchPilot delivery {operation}" not in content:
            raise FeishuError("FEISHU_RECONCILE_MARKER_MISMATCH")

    def find_document(self, title, operation):
        self.check()
        page = self.api("GET", "drive/v1/files", params={"folder_token": self.config.folder, "page_size": 100})
        if page.get("has_more"):
            raise FeishuError("FEISHU_RECONCILE_SCOPE_TOO_LARGE")
        matches = [item for item in page.get("files", []) if item.get("name") == title and item.get("type") == "docx"]
        if len(matches) > 1:
            raise FeishuError("FEISHU_RECONCILE_MULTIPLE")
        if not matches:
            return None
        token = matches[0].get("token", "")
        if not TOKEN.fullmatch(token):
            raise FeishuError("FEISHU_INVALID_DOCUMENT")
        self.check_marker(token, operation)
        return self.config.url(token)

    def base_path(self):
        return f"bitable/v1/apps/{self.config.base}/tables/{self.config.table}/records"

    def create_record(self, fields, token):
        self.check()
        record = self.api("POST", self.base_path(), params={"client_token": token},
                          data={"fields": fields}).get("record", {})
        ident = record.get("record_id")
        if not isinstance(ident, str) or not TOKEN.fullmatch(ident):
            raise FeishuError("FEISHU_MISSING_RECORD_RECEIPT", uncertain=True)
        return ident

    def find_record(self, fields):
        self.check()
        data = self.api("POST", self.base_path() + "/search", params={"page_size": 10},
                        data={"field_names": list(fields), "filter": {"conjunction": "and", "conditions": [
                            {"field_name": FIELDS[0], "operator": "is", "value": [fields[FIELDS[0]]]}
                        ]}})
        items = data.get("items", [])
        if data.get("has_more") or len(items) > 1:
            raise FeishuError("FEISHU_RECONCILE_MULTIPLE")
        if not items:
            return None
        row = items[0]
        observed = row.get("fields", {})
        def text(value):
            if isinstance(value, list) and all(isinstance(part, dict) and part.get("type") == "text" for part in value):
                return "".join(part.get("text", "") for part in value)
            return value
        if any(text(observed.get(k)) != v for k, v in fields.items()) or not TOKEN.fullmatch(row.get("record_id", "")):
            raise FeishuError("FEISHU_RECONCILE_RECORD_MISMATCH")
        return row["record_id"]


class MockFeishu:
    """Local simulation. Receipts use a reserved hostname and are never shown as links."""

    def check(self):
        pass

    def document(self, alias):
        return {"title": "合成零售分析资料（模拟）", "url": "https://feishu.invalid/docx/mock_retail",
                "revision": 1, "captured_at": now_iso(), "blocks": [
                    {"id": "mock_block", "text": "零售销售额用净金额与已完成订单数衡量。比较两个同长度历史区间时应标明日期与币种。"}
                ]}

    def create_document(self, title, markdown, operation):
        return "https://feishu.invalid/docx/mock_" + operation

    def find_document(self, title, operation):
        return None

    def create_record(self, fields, token):
        return "mock_" + token

    def find_record(self, fields):
        return None
