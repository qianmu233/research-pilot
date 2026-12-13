"""Typed intent and a closed SQL compiler for an uploaded table."""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PRIVATE = re.compile(r"customer.?id|client.?id|e.?mail|phone|mobile|address|password|secret|token|姓名|手机|地址|客户编号|身份证|密码|密钥", re.I)
SALES = re.compile(r"sales|revenue|amount|turnover|net.?gbp|销售额|金额|净额", re.I)
DATE = re.compile(r"date|time|month|日期|时间|月份", re.I)
SKU = re.compile(r"sku|stock.?code|product|商品|产品", re.I)
COUNTRY = re.compile(r"country|region|国家|地区", re.I)
INVOICE = re.compile(r"invoice|order.?id|发票|订单号", re.I)


class AnalyticsError(ValueError):
    pass


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    measure: Literal["sum", "avg", "rows", "orders", "cancellation_rate", "repeat_customers"]
    value: str | None = Field(default=None, max_length=120)
    group: str | None = Field(default=None, max_length=120)
    month: str | None = Field(default=None, max_length=120)
    growth: bool = False
    date_column: str | None = Field(default=None, max_length=120)
    from_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    until_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    limit: int = Field(default=30, ge=1, le=100)
    chart: Literal["line", "bar", "pie", "ranking", "comparison"] = "bar"


class IntentList(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queries: list[Intent] = Field(min_length=1, max_length=3)


def planner_schema(fields):
    schema = IntentList.model_json_schema()
    properties = schema["$defs"]["Intent"]["properties"]
    public = [name for name, item in fields.items() if not item["sensitive"]]
    calendar = [name for name in public if fields[name]["kind"] == "date"]
    customers = [name for name in fields if re.search(r"customer.?id|客户编号", name, re.I)]
    for name, choices in {"value": public + customers, "group": public, "month": calendar,
                          "date_column": calendar}.items():
        properties[name] = {"enum": [None, *dict.fromkeys(choices)]}
    return schema


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trim: bool = True
    deduplicate: bool = True
    null_invalid: bool = True
    remove_empty: bool = True


def choose(question, schema):
    """Deterministic routing for the supported business vocabulary."""
    def pick(pattern, *, kind=None, private=False):
        return next((name for name, item in schema.items()
                     if pattern.search(name) and (kind is None or item["kind"] == kind)
                     and (private or not item["sensitive"])), None)

    def matches(pattern):
        return re.search(pattern, question, re.I) is not None

    value = pick(SALES, kind="number")
    if not value:
        value = next((col for col, info in schema.items() if info["kind"] == "number"
                      and not info["sensitive"] and col.casefold() in question.casefold()), None)
    invoice = pick(INVOICE)
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", question)
    if len(dates) not in {0, 2}:
        raise AnalyticsError("ANALYTICS_EXPLICIT_DATE_RANGE_REQUIRED")
    if matches(r"过去|最近|last\s+\d+|past\s+\d+") and not dates:
        relative = re.search(r"(?:过去|最近)\s*(\d+)\s*(?:个)?月|(?:last|past)\s+(\d+)\s+months?", question, re.I)
        months = int(relative[1] or relative[2]) if relative else 0
        if not 1 <= months <= 60:
            raise AnalyticsError("ANALYTICS_RELATIVE_DATE_REQUIRES_EXPLICIT_RANGE")
        today = datetime.now(timezone(timedelta(hours=8))).date()
        year, month = divmod(today.year * 12 + today.month - 1 - months, 12)
        first = date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))
        dates = [first.isoformat(), (today + timedelta(days=1)).isoformat()]
    window = {"date_column": pick(DATE, kind="date"), "from_date": dates[0], "until_date": dates[1]} if dates else {}
    if matches(r"复购|repeat customer"):
        column = pick(re.compile(r"customer.?id|客户编号", re.I), private=True)
        if not column or not invoice:
            raise AnalyticsError("ANALYTICS_CUSTOMER_ORDER_COLUMNS_REQUIRED")
        return [Intent(measure="repeat_customers", value=column, group=invoice, **window)]
    month = matches(r"月|趋势|trend|monthly")
    by_product = matches(r"商品|product|sku")
    by_country = matches(r"国家|地区|country|region")
    size = re.search(r"(?:前|top)\s*(\d+)", question, flags=re.I)
    limit = min(100, max(1, int(size[1]))) if size else 30
    measure = "sum"
    if matches(r"取消|cancel"):
        measure, value = "cancellation_rate", invoice
    elif matches(r"平均|average|\bavg\b"):
        measure = "avg"
    elif matches(r"订单数|订单增长|order count|count.*orders"):
        measure, value = "orders", invoice
    elif matches(r"行数|条数|多少条|row count|transaction count"):
        measure, value = "rows", None
    if measure != "rows" and value is None:
        raise AnalyticsError("ANALYTICS_METRIC_COLUMN_REQUIRED")
    result = []
    if month:
        column = pick(DATE, kind="date")
        if not column:
            raise AnalyticsError("ANALYTICS_DATE_COLUMN_REQUIRED")
        result.append(Intent(measure=measure, value=value, month=column, limit=100, chart="line",
                             growth=matches(r"增长|环比|growth"), **window))
    for selected, pattern in ((by_country, COUNTRY), (by_product, SKU)):
        if selected:
            column = pick(pattern)
            if not column:
                raise AnalyticsError("ANALYTICS_GROUP_COLUMN_REQUIRED")
            chart = "pie" if matches(r"饼图|pie") else "comparison" if matches(r"对比|compare") else "ranking"
            result.append(Intent(measure=measure, value=value, group=column, limit=limit, chart=chart, **window))
    return result or [Intent(measure=measure, value=value, **window)]


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def compile_query(intent, schema):
    """No SQL input crosses this boundary. All identifiers resolve against the current schema."""
    def column(name, *, kind=None, private=False):
        if (not name or name not in schema or schema[name]["sensitive"] and not private
                or kind and schema[name]["kind"] != kind):
            raise AnalyticsError("ANALYTICS_UNKNOWN_OR_RESTRICTED_COLUMN")
        return identifier(name)

    mode = intent.measure
    filters, params = [], []
    if any((intent.date_column, intent.from_date, intent.until_date)):
        date_field = column(intent.date_column, kind="date")
        try:
            first, until = date.fromisoformat(intent.from_date or ""), date.fromisoformat(intent.until_date or "")
        except ValueError:
            raise AnalyticsError("ANALYTICS_INVALID_DATE_RANGE") from None
        if first >= until:
            raise AnalyticsError("ANALYTICS_INVALID_DATE_RANGE")
        filters.extend((f"{date_field} >= ?", f"{date_field} < ?"))
        params.extend((first.isoformat(), until.isoformat()))
    if mode == "repeat_customers":
        customer = column(intent.value, private=True)
        invoice = column(intent.group)
        if intent.month or not PRIVATE.search(intent.value) or not INVOICE.search(intent.group):
            raise AnalyticsError("ANALYTICS_REPEAT_INTENT_INVALID")
        predicate = "".join(f" AND {expression}" for expression in filters)
        query = f"""SELECT 'eligible_customers' AS bucket, ROUND(100.0 * SUM(n > 1) / COUNT(*), 6) AS metric
FROM (SELECT COUNT(DISTINCT {invoice}) AS n FROM sales
WHERE {customer} IS NOT NULL AND {invoice} IS NOT NULL AND {invoice} NOT LIKE 'C%'{predicate} GROUP BY {customer})
HAVING COUNT(*) >= 5"""
        return {"sql": query, "params": params, "index_sql": None, "chart": "bar",
                "definition": "Percentage of identifiable customers with multiple distinct non-cancelled invoices; fewer than five customers suppressed."}
    if intent.month and intent.group:
        raise AnalyticsError("ANALYTICS_DIMENSION_INVALID")
    if intent.growth and not intent.month:
        raise AnalyticsError("ANALYTICS_GROWTH_REQUIRES_MONTH")
    field = intent.month or intent.group
    dim = column(field, kind="date" if intent.month else None) if field else None
    bucket = f"substr({dim},1,7)" if intent.month else dim or "'all'"
    if mode in {"sum", "avg"}:
        measure = column(intent.value, kind="number")
        calculation = f"ROUND({mode.upper()}({measure}), 6)"
        definition = f"{mode.upper()} of {intent.value}; missing and unparseable values excluded."
    elif mode == "rows":
        calculation, definition = "COUNT(*)", "Number of source rows."
    else:
        measure = column(intent.value)
        if not INVOICE.search(intent.value):
            raise AnalyticsError("ANALYTICS_INVOICE_COLUMN_REQUIRED")
        count = f"COUNT(DISTINCT {measure})"
        calculation = count if mode == "orders" else (
            f"ROUND(100.0 * COUNT(DISTINCT CASE WHEN {measure} LIKE 'C%' THEN {measure} END) / NULLIF({count},0),6)")
        definition = "Distinct invoice count." if mode == "orders" else (
            "Percentage of distinct invoices prefixed by C in each group, for Online Retail style sources.")
    sql = f"SELECT {bucket} AS bucket, {calculation} AS metric FROM sales"
    if dim:
        filters.append(f"{bucket} IS NOT NULL")
    if filters:
        sql += " WHERE " + " AND ".join(filters)
    index = None
    rewrite = None
    if dim:
        order = "bucket ASC" if intent.month else "metric DESC, bucket ASC"
        rewrite = f"{sql} GROUP BY 1 ORDER BY {order} LIMIT ?"
        sql += f" GROUP BY {bucket} ORDER BY {order}"
        index = f"CREATE INDEX analytics_group_probe ON sales ({bucket})"
    elif intent.date_column:
        index = f"CREATE INDEX analytics_group_probe ON sales ({date_field})"
    return {"sql": sql + " LIMIT ?", "params": [*params, intent.limit], "index_sql": index,
            "rewrite_sql": rewrite, "chart": intent.chart, "growth": intent.growth, "definition": definition}
