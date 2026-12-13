"""Windows-user protected bot credentials and application/workspace-scoped bindings."""
import ctypes
from ctypes import wintypes
from getpass import getpass
import json
import os
from pathlib import Path
import re
import tempfile
import sys

import httpx


class ProfileError(ValueError):
    pass


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]


def dpapi(value, encrypt):
    if os.name != "nt":
        raise ProfileError("RETAIL_BOT_PROFILE_REQUIRES_WINDOWS")
    buffer = ctypes.create_string_buffer(value)
    original = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    result = Blob()
    crypt = ctypes.WinDLL("Crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("Kernel32").LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    # CRYPTPROTECT_UI_FORBIDDEN, with the default CurrentUser scope.
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    try:
        if not operation(ctypes.byref(original), None, None, None, None, 1, ctypes.byref(result)):
            raise ProfileError("RETAIL_BOT_PROFILE_CRYPTO_FAILED")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buffer, 0, len(value))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            local_free(result.data)


def profile_path(workspace):
    return Path(workspace) / "retail-bot.dpapi"


def read_profile(workspace):
    path = profile_path(workspace)
    if not path.exists():
        return None
    try:
        if path.stat().st_size > 131_072:
            raise ValueError
        data = json.loads(dpapi(path.read_bytes(), False))
        if (data.get("version") != 1 or not isinstance(data.get("bindings"), dict)
                or not isinstance(data.get("tenant"), str)
                or not re.fullmatch(r"cli_[A-Za-z0-9]{10,40}", data.get("app_id", ""))
                or not data.get("secret")):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError, AttributeError):
        raise ProfileError("RETAIL_BOT_PROFILE_UNREADABLE") from None


def save_profile(workspace, profile):
    path = profile_path(workspace)
    encrypted = dpapi(json.dumps(profile, ensure_ascii=False).encode(), True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".bot-profile-", delete=False) as output:
        temporary = Path(output.name)
        output.write(encrypted)
        output.flush()
        os.fsync(output.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def verify_app(app_id, secret):
    try:
        with httpx.Client(timeout=8, trust_env=False) as client:
            response = client.post("https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                                   json={"app_id": app_id, "app_secret": secret})
            response.raise_for_status()
            data = response.json()
            if data.get("code") != 0 or not data.get("tenant_access_token"):
                raise ProfileError("RETAIL_BOT_CREDENTIALS_REJECTED")
    except (httpx.HTTPError, ValueError) as error:
        if isinstance(error, ProfileError):
            raise
        raise ProfileError("RETAIL_BOT_AUTH_UNAVAILABLE") from None


def configure(workspace):
    if not sys.stdin.isatty():
        raise ProfileError("RETAIL_BOT_CONFIG_NEEDS_LOCAL_CONSOLE")
    saved = read_profile(workspace)
    app_id = input("Feishu App ID: ").strip()
    if not re.fullmatch(r"cli_[A-Za-z0-9]{10,40}", app_id):
        raise ProfileError("RETAIL_BOT_APP_ID_INVALID")
    secret = getpass("Feishu App Secret (hidden): ").strip()
    if not 12 <= len(secret) <= 200:
        raise ProfileError("RETAIL_BOT_SECRET_INVALID")
    verify_app(app_id, secret)
    if saved and app_id != saved["app_id"] and input("Switch application and clear its local bindings? [y/N] ").strip().lower() != "y":
        raise ProfileError("RETAIL_BOT_APP_SWITCH_CANCELLED")
    data = saved if saved and app_id == saved["app_id"] else {"version": 1, "tenant": "", "bindings": {}}
    save_profile(workspace, {**data, "app_id": app_id, "secret": secret})
    print("Feishu credentials saved with Windows CurrentUser protection.")
    if not data["bindings"]:
        print("Run scripts\\run_retail_bot.bat bind after signing in to the workbench.")
