"""Remember a verified local operator without storing their Bearer key in the browser."""
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

LIFETIME = 7 * 86400


def session_info(request):
    rt = request.app.state.runtime
    port = os.getenv("DEMO_FRONTEND_PORT", "5180")
    host = "127.0.0.1:" + port
    origin = "http://" + host
    client = request.headers.get("x-rp-client", "")
    if (not getattr(rt, "platform_scope", None) or request.headers.get("host") != host
            or request.headers.get("origin", origin) != origin
            or request.headers.get("sec-fetch-site") != "same-origin"
            or not re.fullmatch("[0-9a-f]{32}", client)):
        return None
    return rt, client, "rp_session_" + port


def digest(rt, client, value):
    return rt.operator.scope("session-v1:" + client + ":" + hashlib.sha256(value.encode()).hexdigest())


def connect(rt):
    return sqlite3.connect(rt.settings.data_dir / "operator-sessions.sqlite3", timeout=2)


def restore(request):
    if "authorization" in request.headers or not request.url.path.startswith("/api/"):
        return
    info = session_info(request)
    if not info:
        return
    rt, client, name = info
    value = request.cookies.get(name)
    if not value:
        return
    with closing(connect(rt)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
            return
        found = db.execute("SELECT 1 FROM sessions WHERE digest=? AND expires>?",
                           (digest(rt, client, value), time.time())).fetchone()
    if found:
        request.scope["headers"] = [*request.scope["headers"],
                                    (b"authorization", b"Bearer " + rt.operator.key.encode())]
        request.state.operator_session = True


def install(app):
    @app.get("/api/session")
    def current(request: Request):
        return {"active": getattr(request.state, "operator_session", False)}

    @app.post("/api/session")
    def remember(request: Request):
        info = session_info(request)
        if (not info or getattr(request.state, "operator_session", False)
                or not info[0].operator.lets_in(request.headers.get("authorization"))):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        rt, client, name = info
        value = secrets.token_urlsafe(32)
        with closing(connect(rt)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, expires REAL NOT NULL)")
            db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?",
                       (time.time(), digest(rt, client, request.cookies.get(name, ""))))
            db.execute("INSERT INTO sessions VALUES (?,?)", (digest(rt, client, value), time.time()+LIFETIME))
        response = JSONResponse({"active": True})
        response.set_cookie(name, value, max_age=LIFETIME, httponly=True, samesite="strict", path="/api")
        return response

    @app.delete("/api/session")
    def forget(request: Request):
        info = session_info(request)
        if not info or not getattr(request.state, "operator_session", False):
            raise HTTPException(403, "OPERATOR_AUTH_REQUIRED")
        rt, client, name = info
        with closing(connect(rt)) as db, db:
            table = "logins" if getattr(request.state, "account_login", False) else "sessions"
            db.execute(f"DELETE FROM {table} WHERE digest=?", (digest(rt, client, request.cookies[name]),))
        response = JSONResponse({"active": False})
        response.delete_cookie(name, path="/api")
        return response
