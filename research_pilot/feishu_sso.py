"""Local, actor-bound Feishu launch grants and one-time browser enrollment."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field, SecretStr

from .accounts import StrictBody, rotate_account_session, session_response
from .workbench_session import LIFETIME, connect, digest, session_info

TTL = 60
EXCHANGE = "/api/auth/feishu/exchange"
DEVICE_PATH = "/api/auth/feishu"
INVALID = "FEISHU_LINK_EXPIRED_OR_USED"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
TASK = re.compile(r"[a-f0-9]{32}")


def hash_value(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def local_origin():
    return "http://127.0.0.1:" + os.getenv("DEMO_FRONTEND_PORT", "5180")


def approved_role(profile, actor, account, role):
    return role == "USER" or profile.get("admin_bindings", {}).get(actor) == account


class Exchange(StrictBody):
    # SecretStr prevents accidental rendering outside the route as well.
    grant: SecretStr = Field(min_length=43, max_length=43)


@dataclass(frozen=True)
class Issuer:
    root: object
    api_base: str
    load_profile: object
    clock: object = time.time

    def setup(self):
        with closing(connect(self.root)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS feishu_grants(
                    digest TEXT PRIMARY KEY, tenant TEXT NOT NULL, actor TEXT NOT NULL,
                    account TEXT NOT NULL, role TEXT NOT NULL, task TEXT NOT NULL,
                    route TEXT NOT NULL, origin TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feishu_browser_pairs(
                    grant_digest TEXT NOT NULL, browser TEXT NOT NULL, code TEXT UNIQUE NOT NULL,
                    approved INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(grant_digest,browser)
                );
                CREATE TABLE IF NOT EXISTS feishu_sessions(
                    digest TEXT PRIMARY KEY, tenant TEXT NOT NULL, actor TEXT NOT NULL,
                    account TEXT NOT NULL, role TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feishu_browser_trust(
                    digest TEXT PRIMARY KEY, tenant TEXT NOT NULL, actor TEXT NOT NULL,
                    account TEXT NOT NULL, role TEXT NOT NULL, expires REAL NOT NULL
                );
            """)

    def identity(self, db, tenant, actor):
        profile = self.load_profile() or {}
        if tenant != profile.get("tenant"):
            return None
        account = profile.get("bindings", {}).get(actor)
        row = db.execute("SELECT id,role,EXISTS(SELECT 1 FROM legacy_owner WHERE account=id) "
                         "FROM accounts WHERE id=? AND enabled=1", (account,)).fetchone()
        return row if row and approved_role(profile, actor, row[0], row[1]) else None

    def workspace_has_task(self, account, owner, task):
        folder = self.root.settings.data_dir
        if not owner:
            folder = folder / "members" / account
        path = Path(folder, "tasks.sqlite3").resolve()
        if not path.is_file():
            return False
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            return bool(db.execute("SELECT 1 FROM tasks WHERE id=? AND access_scope IS NULL "
                                   "AND json_type(research_json,'$.retail_query')='object'", (task,)).fetchone())

    def cleanup(self, db, now):
        db.execute("DELETE FROM feishu_grants WHERE expires<=?", (now,))
        db.execute("DELETE FROM feishu_browser_pairs WHERE grant_digest NOT IN (SELECT digest FROM feishu_grants)")
        db.execute("DELETE FROM feishu_browser_trust WHERE expires<=?", (now,))

    def issue(self, tenant, actor, account, task):
        if not TASK.fullmatch(task) or self.api_base != local_origin():
            return None
        value = secrets.token_urlsafe(32)
        with closing(connect(self.root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            who = self.identity(db, tenant, actor)
            if not who or who[0] != account or not self.workspace_has_task(account, who[2], task):
                return None
            now = self.clock()
            self.cleanup(db, now)
            db.execute("INSERT INTO feishu_grants VALUES(?,?,?,?,?,?,?,?,?)",
                       (hash_value(value), tenant, actor, account, who[1], task, "task", self.api_base, now + TTL))
        return self.api_base + "/auth/feishu/launch#grant=" + value

    def approve(self, tenant, actor, code):
        with closing(connect(self.root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            who = self.identity(db, tenant, actor)
            if not who:
                return False
            return bool(db.execute("""
                UPDATE feishu_browser_pairs SET approved=1 WHERE code=? AND approved=0
                AND grant_digest IN (SELECT digest FROM feishu_grants WHERE tenant=? AND actor=?
                   AND account=? AND role=? AND expires>?)
            """, (hash_value(code), tenant, actor, who[0], who[1], self.clock())).rowcount)

    def exchange(self, request, grant):
        info = session_info(request)
        if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
                or any(h in request.headers for h in ("forwarded", "x-forwarded-for", "x-real-ip"))):
            raise HTTPException(403, "ORIGIN_REQUIRED")
        if not info or request.headers.get("origin") != self.api_base or request.headers.get("authorization"):
            raise HTTPException(403, "ORIGIN_REQUIRED")
        if request.headers.get("sec-purpose") or request.headers.get("purpose") or not TOKEN.fullmatch(grant):
            raise HTTPException(401, INVALID)
        _, client, session_name = info
        device_name = "rp_feishu_" + session_name.removeprefix("rp_session_")
        browser_key = request.cookies.get(device_name, "")
        if not TOKEN.fullmatch(browser_key):
            browser_key = secrets.token_urlsafe(32)
        browser = hash_value(client + ":" + browser_key)
        grant_digest = hash_value(grant)
        now = self.clock()
        with closing(connect(self.root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT tenant,actor,account,role,task,route FROM feishu_grants "
                             "WHERE digest=? AND expires>? AND origin=?",
                             (grant_digest, now, self.api_base)).fetchone()
            if not row:
                raise HTTPException(401, INVALID)
            tenant, actor, account, role, task, route = row
            who = self.identity(db, tenant, actor)
            if (not who or who[:2] != (account, role) or route != "task" or not TASK.fullmatch(task)
                    or not self.workspace_has_task(account, who[2], task)):
                raise HTTPException(401, INVALID)
            current = getattr(request.state, "identity", None)
            if current and current.get("id") != account:
                raise HTTPException(409, "FEISHU_BROWSER_ACCOUNT_CONFLICT")
            trusted = db.execute("SELECT tenant,actor,account,role FROM feishu_browser_trust WHERE digest=? AND expires>?",
                                 (browser, now)).fetchone()
            target = (tenant, actor, account, role)
            if trusted and trusted != target:
                raise HTTPException(409, "FEISHU_BROWSER_ACCOUNT_CONFLICT")
            pair = db.execute("SELECT approved FROM feishu_browser_pairs WHERE grant_digest=? AND browser=?",
                              (grant_digest, browser)).fetchone()
            if trusted or (pair and pair[0]):
                db.execute("DELETE FROM feishu_grants WHERE digest=?", (grant_digest,))
                db.execute("DELETE FROM feishu_browser_pairs WHERE grant_digest=?", (grant_digest,))
                db.execute("INSERT OR REPLACE INTO feishu_browser_trust VALUES(?,?,?,?,?,?)",
                           (browser, *target, now + LIFETIME))
                value = rotate_account_session(db, request, info, account)
                db.execute("DELETE FROM feishu_sessions WHERE digest NOT IN (SELECT digest FROM logins)")
                db.execute("INSERT INTO feishu_sessions VALUES(?,?,?,?,?)",
                           (digest(self.root, client, value), *target))
                response = session_response(request, session_name, value, True, {"task": task})
            elif pair:
                return JSONResponse({"status": "pending"}, status_code=202)
            else:
                if db.execute("SELECT count(*) FROM feishu_browser_pairs WHERE grant_digest=?", (grant_digest,)).fetchone()[0] >= 5:
                    raise HTTPException(429, "FEISHU_USE_NEW_LINK")
                code = secrets.token_hex(6)
                db.execute("INSERT INTO feishu_browser_pairs(grant_digest,browser,code) VALUES(?,?,?)",
                           (grant_digest, browser, hash_value(code)))
                response = JSONResponse({"status": "pending", "code": code}, status_code=202)
        response.set_cookie(device_name, browser_key, max_age=LIFETIME,
                            httponly=True, samesite="strict", secure=request.url.scheme == "https", path=DEVICE_PATH)
        response.headers["Cache-Control"] = "no-store"
        return response


def load_saved_profile(runtime):
    from scripts.retail_bot_profile import ProfileError, read_profile
    try:
        return read_profile(runtime.settings.data_dir)
    except ProfileError:
        return None


def account_session_valid(request, db, session_digest):
    row = db.execute("SELECT tenant,actor,account,role FROM feishu_sessions WHERE digest=?",
                     (session_digest,)).fetchone()
    if not row:
        return True
    tenant, actor, account, role = row
    issuer = request.app.state.feishu_sso
    who = issuer.identity(db, tenant, actor)
    return bool(who and who[:2] == (account, role))


def forget_browser(request):
    info = session_info(request)
    if not info:
        raise HTTPException(403, "ORIGIN_REQUIRED")
    rt, client, session_name = info
    name = "rp_feishu_" + session_name.removeprefix("rp_session_")
    key = request.cookies.get(name, "")
    if TOKEN.fullmatch(key):
        with closing(connect(rt)) as db, db:
            db.execute("DELETE FROM feishu_browser_trust WHERE digest=?", (hash_value(client + ":" + key),))
    response = JSONResponse({"ok": True})
    response.delete_cookie(name, path=DEVICE_PATH, httponly=True, samesite="strict",
                           secure=request.url.scheme == "https")
    return response


def install(app):
    @app.post(EXCHANGE)
    def exchange(body: Exchange, request: Request):
        return request.app.state.feishu_sso.exchange(request, body.grant.get_secret_value())

    @app.post("/api/auth/feishu/forget")
    def forget(request: Request):
        return forget_browser(request)
