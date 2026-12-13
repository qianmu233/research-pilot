"""Explicitly authorized, read-only Streamable HTTP access to the local ERP."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from .store import now_iso

TOOL_ROLES = {
    "query_sales": {"finance", "admin"}, "query_sales_rank": {"finance", "admin"},
    "query_orders": {"finance", "admin"}, "query_inventory": {"warehouse", "admin"},
}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
ERRORS = {"INVALID_ARGUMENT", "WAREHOUSE_OUT_OF_SCOPE", "FORBIDDEN", "UNAVAILABLE", "AUDIT_UNAVAILABLE"}


class McpFailure(ValueError):
    pass


class ReportOrder(BaseModel):
    evidence_ids: list[str] = Field(max_length=4)


@dataclass(frozen=True)
class Operator:
    key: str = field(repr=False)

    def lets_in(self, authorization: str | None) -> bool:
        prefix, _, supplied = (authorization or "").partition(" ")
        return bool(self.key and prefix.lower() == "bearer" and supplied.isascii()
                    and hmac.compare_digest(supplied, self.key))

    def scope(self, identity: str) -> str:
        return hmac.new(self.key.encode(), identity.encode(), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class ErpConfig:
    url: str
    username: str
    password: str = field(repr=False)
    role: str
    tools: frozenset[str]
    warehouses: frozenset[int] = frozenset()

    @classmethod
    def from_env(cls):
        url = os.getenv("RESEARCH_ERP_MCP_URL", "")
        if not url:
            return None
        endpoint = urlsplit(url)
        if (endpoint.scheme, endpoint.hostname, endpoint.path) != ("http", "127.0.0.1", "/api/retail/mcp") or (
            endpoint.username or endpoint.password or endpoint.query or endpoint.fragment or not endpoint.port
        ):
            raise ValueError("ERP_MCP_LOOPBACK_ENDPOINT_REQUIRED")
        username = os.getenv("RESEARCH_ERP_MCP_USERNAME", "")
        password = os.getenv("RESEARCH_ERP_MCP_PASSWORD", "")
        role = os.getenv("RESEARCH_ERP_MCP_ROLE", "")
        raw_tools = os.getenv("RESEARCH_ERP_MCP_TOOLS", ",".join(TOOL_ROLES)).split(",")
        tools = frozenset(name.strip() for name in raw_tools if name.strip())
        warehouses = frozenset(int(n) for n in os.getenv("RESEARCH_ERP_MCP_WAREHOUSES", "").split(",") if n)
        if (not username or not password or role not in {"finance", "warehouse", "admin"}
                or not tools or any(not NAME.fullmatch(name) for name in tools)
                or warehouses - {1, 2, 3} or role == "warehouse" and not warehouses):
            raise ValueError("ERP_MCP_CONFIG_INVALID")
        return cls(url, username, password, role, tools, warehouses)

    def permits(self, name):
        # Additional names require an explicit deployment allowlist. The ERP still authenticates the account.
        return name in self.tools and self.role in TOOL_ROLES.get(name, {self.role})

    @property
    def identity(self):
        values = [self.url, self.username, self.role, sorted(self.tools), sorted(self.warehouses)]
        return json.dumps(values, separators=(",", ":"))


def _schema(value):
    if not isinstance(value, dict) or value.get("type") != "object" or value.get("additionalProperties") is not False:
        return False
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if set(item) & {"$ref", "$dynamicRef", "$recursiveRef", "$id"}:
                return False
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return True


class ErpMcp:
    def __init__(self, config: ErpConfig, timeout: float = 8):
        self.config = config
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cached = None

    @asynccontextmanager
    async def _session(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        auth = (self.config.username, self.config.password)
        async with (asyncio.timeout(self.timeout),
                    httpx.AsyncClient(auth=auth, timeout=self.timeout, trust_env=False,
                                      follow_redirects=False) as client,
                    streamable_http_client(self.config.url, http_client=client,
                                           terminate_on_close=False) as (read, write, _),
                    ClientSession(read, write) as session):
            hello = await session.initialize()
            yield hello, session

    async def _discover(self):
        from jsonschema import Draft202012Validator

        async with self._session() as (hello, session):
            found = {}
            cursor = None
            for _ in range(4):
                page = await session.list_tools(cursor=cursor)
                for tool in page.tools:
                    if not self.config.permits(tool.name) or not (tool.annotations and tool.annotations.readOnlyHint):
                        continue
                    schema = tool.inputSchema
                    if len(json.dumps(schema).encode()) > 8192 or not _schema(schema):
                        continue
                    Draft202012Validator.check_schema(schema)
                    if tool.name in found:
                        raise McpFailure("MCP_DUPLICATE_TOOL")
                    found[tool.name] = {"name": tool.name, "description": (tool.description or "")[:400],
                                        "parameters": schema}
                cursor = page.nextCursor
                if not cursor:
                    return hello.protocolVersion, found
            raise McpFailure("MCP_TOOL_LIST_LIMIT")

    @staticmethod
    def _run(operation, failure):
        try:
            return asyncio.run(operation())
        except McpFailure:
            raise
        except Exception as exc:  # noqa: BLE001 -- SDK exceptions can include protected request data
            code = "MCP_TIMEOUT" if isinstance(exc, TimeoutError) else failure
            raise McpFailure(code) from None

    def discover(self, *, refresh=False):
        with self._lock:
            if refresh or not self._cached or time.monotonic() - self._cached[0] > 30:
                self._cached = (time.monotonic(), *self._run(self._discover, "MCP_UNAVAILABLE"))
            return self._cached[1], self._cached[2]

    def validate(self, name, arguments, tools):
        from jsonschema import Draft202012Validator

        if not isinstance(name, str) or name not in tools or not self.config.permits(name):
            raise McpFailure("MCP_TOOL_NOT_ALLOWED")
        if not isinstance(arguments, dict) or len(json.dumps(arguments, allow_nan=False).encode()) > 4096:
            raise McpFailure("MCP_INVALID_ARGUMENT")
        if not Draft202012Validator(tools[name]["parameters"]).is_valid(arguments):
            raise McpFailure("MCP_INVALID_ARGUMENT")
        if (name == "query_inventory" and self.config.role == "warehouse"
                and arguments.get("warehouse") not in self.config.warehouses):
            raise McpFailure("MCP_WAREHOUSE_OUT_OF_SCOPE")

    async def _call(self, name, arguments):
        async with self._session() as (_, session):
            reply = await session.call_tool(name, arguments)
            payload = reply.structuredContent
            if reply.isError:
                code = ((payload or {}).get("error") or {}).get("code") if isinstance(payload, dict) else None
                return {"status": "rejected", "code": code if code in ERRORS else "MCP_SERVER_REJECTED",
                        "request_id": safe_request_id(payload)}
            if (not isinstance(payload, dict) or not isinstance(payload.get("data"), (dict, list))
                    or not safe_request_id(payload) or len(json.dumps(payload, ensure_ascii=False).encode()) > 24_000):
                raise McpFailure("MCP_INVALID_RESULT")
            return {"status": "completed", "data": payload["data"], "request_id": safe_request_id(payload)}

    def call(self, name, arguments, tools):
        self.validate(name, arguments, tools)
        return self._run(lambda: self._call(name, arguments), "MCP_UNAVAILABLE")

    def worker(self, store, task_id, work, registry, run, *, sanitize=None):
        name, args = work["name"], work["args"]
        try:
            self.validate(name, args, registry)
        except (ValueError, TypeError):
            # Rejected arguments can contain injected credentials. Never include them in an audit payload.
            return {"status": "rejected", "code": "MCP_INPUT_REJECTED", "tool": name if name in registry else "unregistered"}
        operation = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
        for _ in range(2):
            attempt, saved = store.begin_external(task_id, "mcp", operation, name, 6)
            if attempt is None:
                return saved | {"tool": name}
            started = time.monotonic()
            try:
                result = run(lambda: self.call(name, args, registry))
            except TimeoutError:
                result = {"status": "failed", "code": "MCP_TIMEOUT"}
            except McpFailure as exc:
                result = {"status": "failed", "code": str(exc)}
            result = {**result, "tool": name, "arguments": args, "queried_at": now_iso(),
                      "duration_ms": round((time.monotonic() - started) * 1000, 2),
                      "data_nature": {"query_inventory": "simulated_inventory", "query_sales": "historical_retail",
                                       "query_sales_rank": "historical_retail", "query_orders": "historical_retail"}
                                      .get(name, "service_reported")}
            if sanitize:
                result = sanitize(result)
            store.finish_external(attempt, result)
            if result.get("code") not in {"MCP_TIMEOUT", "MCP_UNAVAILABLE"}:
                break
        return result


def mock_selection(question, tools):
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", question)
    selected = []
    for name, markers in {"query_sales_rank": ("排行", "畅销", "rank"), "query_sales": ("销售额", "净销售", "sales"),
                          "query_orders": ("订单", "发票明细", "orders")}.items():
        if name in tools and len(dates) >= 2 and any(word in question.lower() for word in markers):
            selected.append({"name": name, "args": {"from": dates[0], "until": dates[1]}})
    sku = re.search(r"\bSKU\s*[:：=]?\s*([a-z0-9][a-z0-9._/-]{0,31})\b", question, re.IGNORECASE)
    warehouse = re.search(r"(?:仓库\s*|warehouse\s*)([1-3])\b", question, re.IGNORECASE)
    if "query_inventory" in tools and sku and warehouse:
        selected.append({"name": "query_inventory", "args": {"sku": sku[1], "warehouse": int(warehouse[1])}})
    return selected


def render_business(evidence, errors):
    lines = ["# 企业经营分析", "", "销售及订单源于历史零售数据。库存来源为仿真。"]
    for item in evidence:
        data = item["data"]
        lines.extend(["", f"## {item['id']} · {item['tool']}",
                      f"时间 {item['queried_at']} · ERP 请求 {item['request_id']}",
                      "查询条件 " + json.dumps(item["arguments"], ensure_ascii=False)])
        if item["tool"] == "query_sales" and isinstance(data, dict):
            if (type(data.get("netSales")) in (float, int) and type(data.get("invoices")) is int
                    and type(data.get("netUnits")) is int and data.get("currency") == "GBP"):
                lines.append(f"历史区间净销售额 {data['netSales']} GBP，共 {data['invoices']} 张发票，净销售 {data['netUnits']} 件。")
        if item["tool"] == "query_sales_rank" and isinstance(data, dict) and data.get("rows"):
            lead = data["rows"][0]
            if isinstance(lead, dict) and type(lead.get("netGbp")) in (float, int):
                lines.append(f"ERP 返回的首位 SKU 为 {lead.get('sku')}，净销售额 {lead['netGbp']} GBP。")
        if item["tool"] == "query_orders" and isinstance(data, dict) and isinstance(data.get("orders"), list):
            more = "结果还有下一页。" if data.get("next") else "服务未返回下一页游标。"
            lines.append(f"本页包含 {len(data['orders'])} 条历史订单。{more}")
        if item["tool"] == "query_inventory" and isinstance(data, dict):
            for row in data.get("rows", []):
                stock, point = row.get("on_hand"), row.get("reorder_point")
                if type(stock) is int and type(point) is int:
                    condition = "已触达补货阈值，宜复核补货需求。" if stock <= point else "尚未触达补货阈值。"
                    lines.append(f"仿真库存 {stock} 件，阈值 {point} 件。{condition}")
        lines.extend(["```json", json.dumps(data, ensure_ascii=False, indent=2), "```"])
    if {item["tool"] for item in evidence} >= {"query_sales", "query_inventory"}:
        lines.extend(["", "## 联合解读", "",
                      "销售证据是历史区间的整体汇总，库存证据是单 SKU 的仿真快照。评估该 SKU 的周转需补充同期间的 SKU 销量和真实库存。"])
    windows = sorted((item for item in evidence if item["tool"] == "query_sales"
                      and isinstance(item["data"], dict) and item["data"].get("currency") == "GBP"
                      and type(item["data"].get("netSales")) in (int, float)),
                     key=lambda item: item["arguments"]["from"])
    if len(windows) == 2 and windows[0]["arguments"]["until"] <= windows[1]["arguments"]["from"]:
        earlier, later = (Decimal(str(item["data"]["netSales"])) for item in windows)
        delta = later - earlier
        summary = f"[{windows[1]['id']}] 相对 [{windows[0]['id']}] 变动 {delta:.2f} GBP。"
        if earlier > 0:
            summary += f"按前一窗口净销售额计算，变化率 {delta / earlier:.2%}。"
        lines.extend(["", "## 区间对照", "", summary])
    if errors:
        lines.extend(["", "## 未获业务证据", *(f"- {error}" for error in errors)])
    return "\n".join(lines)


def safe_request_id(payload):
    value = payload.get("requestId") if isinstance(payload, dict) else None
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else None
