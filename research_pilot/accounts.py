"""Local workbench identities. Only the initial operator owns the legacy workspace."""
import hashlib
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .workbench_session import connect, digest, session_info, LIFETIME


# One-way input to the per-installation salted scrypt verifier. Never accepted as a password.
DEMO_DIGEST = bytes.fromhex("d6359c913ce850b6e4c9dff0d2c4e9cd24150113f9429813c59a4ee8d7fb1856")
HASH_SLOTS = threading.BoundedSemaphore(2)


def loopback_demo(host, env, config):
    if host != "127.0.0.1" or env.get("RESEARCH_DEPLOYMENT") != "local-demo":
        return False
    for values in (env, config):
        if any(values.get(k, "local-demo").lower() not in {"local-demo", "local", "demo", "development"}
               for k in ("RESEARCH_DEPLOYMENT", "RESEARCH_ENV", "APP_ENV", "ENVIRONMENT", "NODE_ENV")):
            return False
        if any(values.get(k, "127.0.0.1") != "127.0.0.1" for k in ("RESEARCH_HOST", "UVICORN_HOST", "HOST")):
            return False
    return True


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(StrictBody):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,40}$")
    password: SecretStr

    @field_validator("password")
    @classmethod
    def valid(cls, value):
        if not 6 <= len(value.get_secret_value().strip()) <= len(value.get_secret_value()) <= 128:
            raise ValueError("PASSWORD_LENGTH")
        return value


class Login(Credentials):
    remember: bool = True


class Password(StrictBody):
    password: SecretStr


class Change(Password):
    current: SecretStr = Field(max_length=128)


class Role(StrictBody):
    role: Literal["USER", "ADMIN"]


def policy(password, demo):
    raw = password.get_secret_value()
    if not (6 if demo else 12) <= len(raw.strip()) <= len(raw) <= 128:
        raise HTTPException(422, "PASSWORD_LENGTH")


def setup(rt):
    with closing(connect(rt)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts(
                id TEXT PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE,
                role TEXT NOT NULL CHECK(role IN ('ADMIN','USER')), salt BLOB, verifier BLOB,
                enabled INTEGER DEFAULT 1);
            CREATE TABLE IF NOT EXISTS logins(
                digest TEXT PRIMARY KEY, account TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS legacy_owner(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), account TEXT UNIQUE NOT NULL);
            CREATE TABLE IF NOT EXISTS demo_credentials(account TEXT PRIMARY KEY, seed INTEGER NOT NULL);
            INSERT OR IGNORE INTO legacy_owner SELECT 1,id FROM accounts WHERE role='ADMIN' ORDER BY rowid LIMIT 1;
        """)


def scrypt(raw, salt):
    with HASH_SLOTS:
        return hashlib.scrypt(raw, salt=salt, n=2**17, r=8, p=1, dklen=32, maxmem=192*1024*1024)


def derive(password, salt, seed=False):
    raw = password.get_secret_value().encode()
    return scrypt(hashlib.sha256(b"rp-demo-v1:" + raw).digest() if seed else raw, salt)


def bootstrap(rt):
    with closing(connect(rt)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM accounts").fetchone():
            return
        ident, salt = secrets.token_hex(16), secrets.token_bytes(16)
        db.execute("INSERT INTO accounts VALUES(?, 'admin01', 'ADMIN', ?, ?, 1)",
                   (ident, salt, scrypt(DEMO_DIGEST, salt)))
        db.execute("INSERT INTO legacy_owner VALUES(1,?)", (ident,))
        db.execute("INSERT INTO demo_credentials VALUES(?,1)", (ident,))


def mark_policy(db, ident, password):
    db.execute("DELETE FROM demo_credentials WHERE account=?", (ident,))
    if len(password.get_secret_value().strip()) < 12:
        db.execute("INSERT INTO demo_credentials VALUES(?,0)", (ident,))



def create_account(rt, body, *, first=False, demo=False, administrator=False):
    policy(body.password, demo)
    salt = secrets.token_bytes(16)
    verifier = derive(body.password, salt)
    with closing(connect(rt)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if first and db.execute("SELECT 1 FROM accounts").fetchone():
            raise HTTPException(409, "ALREADY_INITIALIZED")
        ident = secrets.token_hex(16)
        if not first and not db.execute("SELECT 1 FROM legacy_owner").fetchone():
            raise HTTPException(409, "NOT_INITIALIZED")
        try:
            db.execute("INSERT INTO accounts(id,username,role,salt,verifier) VALUES(?,?,?,?,?)",
                       (ident, body.username, "ADMIN" if first or administrator else "USER", salt, verifier))
            if first:
                db.execute("INSERT INTO legacy_owner VALUES(1,?)", (ident,))
            mark_policy(db, ident, body.password)
        except sqlite3.IntegrityError:
            raise HTTPException(409, "USERNAME_TAKEN") from None
    return {"username": body.username}


def active_account(request):
    info = session_info(request)
    if not info:
        return None
    rt, client, name = info
    value = request.cookies.get(name)
    if not value:
        return None
    session_digest = digest(rt, client, value)
    with closing(connect(rt)) as db:
        row = db.execute("""SELECT id,username,role,EXISTS(SELECT 1 FROM legacy_owner WHERE account=id)
            FROM accounts JOIN logins ON id=account
            WHERE enabled=1 AND digest=? AND expires>?""", (session_digest, time.time())).fetchone()
        if row:
            from .feishu_sso import account_session_valid
            if not account_session_valid(request, db, session_digest):
                return None
    if row:
        return {"id": row[0], "username": row[1], "role": row[2], "owner": bool(row[3])}
    return None


class Workspaces:
    def __init__(self, root, demo=False):
        self.root = root
        self.members = {}
        self.lock = threading.Lock()
        self.failures = {}
        self.login_lock = threading.Lock()
        setup(root)
        self.demo = demo
        if demo:
            bootstrap(root)
        else:
            with closing(connect(root)) as db:
                if db.execute("SELECT 1 FROM demo_credentials LIMIT 1").fetchone():
                    raise RuntimeError("Demo credentials detected. Rotate all short passwords locally before production.")

    def resolve(self, ident):
        from .runtime import ResearchRuntime
        with self.lock:
            if ident not in self.members:
                settings = replace(self.root.settings, data_dir=self.root.settings.data_dir / "members" / ident,
                                   retrieval_backend="lexical", search_backend="none")
                self.members[ident] = ResearchRuntime(settings, public_runtime=self.root)
            return self.members[ident]

    def close(self):
        for runtime in self.members.values():
            runtime.close()

    def authenticate(self, body, *, change=False):
        now = time.monotonic()
        with self.login_lock, closing(connect(self.root)) as db:
            self.failures = {k: v for k, v in self.failures.items() if now-v[1] < 60}
            key = body.username.lower()
            count = self.failures.get(key, (0,))[0]
            if count >= 5 or len(self.failures) >= 40:
                raise HTTPException(429, "LOGIN_THROTTLED")
            row = db.execute("""SELECT id,salt,verifier,COALESCE((SELECT seed FROM demo_credentials WHERE account=id),0)
                                FROM accounts WHERE enabled=1 AND username=?""",
                             (body.username,)).fetchone()
            check = derive(body.password, row[1] if row else bytes(16), row and row[3])
            if not row or not secrets.compare_digest(check, row[2]):
                self.failures[key] = (count+1, now)
                raise HTTPException(403 if change else 401, "INVALID_LOGIN")
            self.failures.pop(key, None)
            return row[0], row[2]



def rotate_account_session(db, request, info, account):
    rt, client, name = info
    value = secrets.token_urlsafe(32)
    now = time.time()
    old = digest(rt, client, request.cookies.get(name, ""))
    db.execute("DELETE FROM logins WHERE expires<=? OR digest=?", (now, old))
    db.execute("INSERT INTO logins VALUES(?,?,?)", (digest(rt, client, value), account, now + LIFETIME))
    return value


def session_response(request, name, value, remember, body):
    response = JSONResponse(body)
    response.set_cookie(name, value, max_age=LIFETIME if remember else None, httponly=True,
                        samesite="strict", secure=request.url.scheme == "https", path="/api")
    return response

def install_accounts(app):
    def admin(request):
        if getattr(request.state, "identity", {}).get("role") != "ADMIN":
            raise HTTPException(403, "ADMIN_REQUIRED")
        return app.state.runtime

    @app.get("/api/account")
    def me(request: Request):
        identity = getattr(request.state, "identity", {})
        with closing(connect(app.state.runtime)) as db:
            ready = bool(db.execute("SELECT 1 FROM accounts").fetchone())
        return {"initialized": ready, "minimum": 6 if app.state.spaces.demo else 12, **identity}

    @app.post("/api/account/register")
    def register(body: Credentials, request: Request):
        if not session_info(request) or getattr(request.state, "identity", None):
            raise HTTPException(403, "ORIGIN_REQUIRED")
        return create_account(app.state.runtime, body, demo=app.state.spaces.demo)

    @app.post("/api/account/login")
    def login(body: Login, request: Request):
        info = session_info(request)
        if not info:
            raise HTTPException(403, "ORIGIN_REQUIRED")
        rt, _, name = info
        policy(body.password, app.state.spaces.demo)
        ident, verified = app.state.spaces.authenticate(body)
        with closing(connect(rt)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM accounts WHERE id=? AND enabled=1 AND verifier=?", (ident, verified)).fetchone():
                raise HTTPException(401, "INVALID_LOGIN")
            value = rotate_account_session(db, request, info, ident)
        return session_response(request, name, value, body.remember, {"active": True})

    @app.get("/api/admin/users")
    def users(request: Request):
        with closing(connect(admin(request))) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT id,username,role,enabled,EXISTS(SELECT 1 FROM legacy_owner WHERE account=id) AS owner FROM accounts ORDER BY rowid")]

    @app.post("/api/admin/users")
    def add(body: Credentials, request: Request):
        return create_account(admin(request), body, demo=app.state.spaces.demo)

    @app.post("/api/admin/administrators")
    def add_admin(body: Credentials, request: Request):
        return create_account(admin(request), body, administrator=True, demo=app.state.spaces.demo)

    def update(request, ident, *, role=None, enabled=None, password=None, verified=None):
        personal = verified is not None
        rt = app.state.runtime if personal else admin(request)
        if password is not None:
            policy(password, app.state.spaces.demo)
            salt = secrets.token_bytes(16)
            verifier = derive(password, salt)
        with closing(connect(rt)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT role,enabled,verifier,EXISTS(
                SELECT 1 FROM legacy_owner WHERE account=id) FROM accounts WHERE id=?""", (ident,)).fetchone()
            if not row:
                raise HTTPException(404, "UNKNOWN_USER")
            current_role, active, old, owner = row
            if personal and (not active or not secrets.compare_digest(old, verified)):
                raise HTTPException(403, "INVALID_LOGIN")
            if active and current_role == "ADMIN" and (role == "USER" or enabled is False):
                if not db.execute("SELECT 1 FROM accounts WHERE enabled=1 AND role='ADMIN' AND id<>?", (ident,)).fetchone():
                    raise HTTPException(409, "LAST_ADMIN")
            if owner and not personal:
                raise HTTPException(403, "PROTECTED_OWNER")
            if password is not None:
                if not personal and ident == request.state.identity["id"]:
                    raise HTTPException(403, "USE_CHANGE_PASSWORD")
                db.execute("UPDATE accounts SET salt=?, verifier=? WHERE id=?", (salt, verifier, ident))
                mark_policy(db, ident, password)
            else:
                db.execute("UPDATE accounts SET role=?,enabled=? WHERE id=?",
                           (role or current_role, active if enabled is None else enabled, ident))
            db.execute("DELETE FROM logins WHERE account=?", (ident,))
        return {"ok": True}

    @app.post("/api/account/password")
    def change(body: Change, request: Request):
        who = request.state.identity
        if not getattr(request.state, "account_login", False):
            raise HTTPException(403, "ACCOUNT_REQUIRED")
        ident, verified = app.state.spaces.authenticate(
            SimpleNamespace(username=who["username"], password=body.current), change=True)
        if ident != who["id"]:
            raise HTTPException(403, "INVALID_LOGIN")
        return update(request, ident, verified=verified, password=body.password)

    @app.post("/api/admin/users/{ident}/password")
    def reset(ident: str, body: Password, request: Request):
        return update(request, ident, password=body.password)

    @app.post("/api/admin/users/{ident}/role")
    def set_role(ident: str, body: Role, request: Request):
        return update(request, ident, role=body.role)

    @app.post("/api/admin/users/{ident}/{action}")
    def enable(ident: str, action: str, request: Request):
        if action not in {"enable", "disable"}:
            raise HTTPException(404)
        return update(request, ident, enabled=action == "enable")


def initialize():
    from getpass import getpass
    import sys
    if not sys.stdin.isatty():
        raise SystemExit("Interactive console required")
    directory = Path(os.getenv("RESEARCH_DATA_DIR", "data/enterprise-platform")).resolve()
    if not (directory / "tasks.sqlite3").is_file():
        raise SystemExit("Historical data directory missing")
    print("Initialize local administrator in", directory)
    rt = SimpleNamespace(settings=SimpleNamespace(data_dir=directory))
    setup(rt)
    with closing(connect(rt)) as db:
        if db.execute("SELECT 1 FROM accounts").fetchone():
            raise SystemExit("Already initialized")
    username = input("Admin username (3-40 ASCII letters/digits/._-): ")
    password = getpass("Password (12-128 characters): ")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{3,40}", username) or not 12 <= len(password.strip()) <= 128:
        raise SystemExit("Invalid username or password length")
    if password != getpass("Confirm password: "):
        raise SystemExit("Passwords do not match")
    create_account(rt, Credentials(username=username, password=password), first=True)
    print("Administrator created")


if __name__ == "__main__":
    initialize()
