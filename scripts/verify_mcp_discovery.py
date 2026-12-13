"""Prove tool refresh and authorization against an isolated official MCP SDK server."""
import argparse
import base64
import hmac
import json
import secrets
import socket
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from mcp import types
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from research_pilot.config import Settings
from research_pilot.erp_mcp import ErpConfig, ErpMcp, McpFailure
from research_pilot.runtime import ResearchRuntime
from research_pilot.schema import CreateTask

SCHEMA = {"type": "object", "properties": {"store": {"type": "integer", "minimum": 1}},
          "required": ["store"], "additionalProperties": False}


def serve(credentials):
    server = Server("researchpilot-mcp-fixture")
    changed = threading.Event()
    actual = []
    annotations = types.ToolAnnotations(readOnlyHint=True)
    expected = b"Basic " + base64.b64encode(credentials.encode("ascii"))

    @server.list_tools()
    async def tools():
        entries = [types.Tool(name="query_sales", description="Historical fixture", inputSchema=SCHEMA,
                              annotations=annotations)]
        if changed.is_set():
            entries.extend([types.Tool(name="query_store_hours", description="Synthetic fixture", inputSchema=SCHEMA,
                                       annotations=annotations),
                            types.Tool(name="query_unapproved", description="Unapproved fixture", inputSchema=SCHEMA,
                                       annotations=annotations)])
        return entries

    @server.call_tool()
    async def call(name, arguments):
        actual.append(name)
        return types.CallToolResult(content=[], structuredContent={"requestId": "fixture-protocol-1",
                                                                   "data": {"hours": "09:00-17:00", **arguments}})

    manager = StreamableHTTPSessionManager(server, stateless=True, json_response=True)

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            async with manager.run():
                await send({"type": "lifespan.startup.complete"})
                await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        if not hmac.compare_digest(dict(scope["headers"]).get(b"authorization", b""), expected):
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await manager.handle_request(scope, receive, send)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    http = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=http.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not http.started:
        if not thread.is_alive() or time.monotonic() >= deadline:
            raise RuntimeError("MCP fixture failed to start")
        time.sleep(.05)
    return http, thread, port, changed, actual


def error(operation):
    try:
        operation()
    except McpFailure as exc:
        return str(exc)
    raise AssertionError("Expected MCP failure")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    key = secrets.token_urlsafe(24)
    http, thread, port, changed, server_calls = serve("fixture:" + key)
    endpoint = f"http://127.0.0.1:{port}/api/retail/mcp"
    approved = frozenset({"query_sales", "query_store_hours"})
    client = ErpMcp(ErpConfig(endpoint, "fixture", key, "finance", approved), timeout=2)
    try:
        protocol, before = client.discover()
        changed.set()
        _, cached = client.discover()
        _, refreshed = client.discover(refresh=True)
        assert set(before) == set(cached) == {"query_sales"}
        assert set(refreshed) == approved
        malformed = error(lambda: client.call("query_store_hours", {"store": -1}, refreshed))
        denied = error(lambda: client.call("query_unapproved", {"store": 1}, refreshed))
        call = client.call("query_store_hours", {"store": 1}, refreshed)
        bad_auth = ErpMcp(ErpConfig(endpoint, "fixture", "invalid", "finance", approved), timeout=2)
        unauthorized = error(lambda: bad_auth.discover())
        assert (malformed, denied, unauthorized) == ("MCP_INVALID_ARGUMENT", "MCP_TOOL_NOT_ALLOWED", "MCP_UNAVAILABLE")
        assert call["data"] == {"hours": "09:00-17:00", "store": 1} and server_calls == ["query_store_hours"]
    finally:
        http.should_exit = True
        thread.join(timeout=8)
    stopped = error(lambda: client.discover(refresh=True))
    assert stopped in {"MCP_UNAVAILABLE", "MCP_TIMEOUT"}
    with TemporaryDirectory(dir=args.output.parent.resolve()) as work:
        runtime = ResearchRuntime(Settings(data_dir=Path(work)))
        try:
            task = runtime.create_task(CreateTask(question="Verify local document workflow when the MCP server is stopped"))
            runtime.run_task(task)
            status = runtime.get_task(task)["status"]
        finally:
            runtime.close()
    assert status == "completed"
    results = {"transport": "official MCP SDK 1.30.0 Streamable HTTP loopback fixture", "protocol": protocol,
               "initial": list(before), "cached_before_refresh": list(cached), "refreshed": list(refreshed),
               "tool_call": call, "invalid_argument": malformed, "unapproved": denied, "unauthenticated": unauthorized,
               "actual_fixture_calls": server_calls, "server_stopped": stopped, "legacy_document_status": status}
    args.output.write_text(json.dumps(results, indent=2) + "\n", "utf-8", newline="\n")
    print("MCP discovery, refresh, call, validation and outage verified")


if __name__ == "__main__":
    main()
