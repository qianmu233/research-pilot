"""Frozen scenario contracts. Expectations are independent of model and MCP output."""
from datetime import date, timedelta


def period(start, days):
    return {"from": start, "until": (date.fromisoformat(start) + timedelta(days=days)).isoformat()}


def call(tool, start=None, days=0, **args):
    if start:
        args = {**period(start, days), **args}
    return {"name": "query_" + tool, "args": args}


def mcp_cases():
    cases = []

    def add(key, scenario, question, *calls, role="admin", requirement=None):
        cases.append(dict(id=key, category=scenario, question=question, expected=list(calls), role=role,
                          requirement=requirement))

    for key, question, start, days in (
        ("S01", "财务盘点：查询 2009-12-01 至 2011-12-10 前的总净销售额、销量和发票数。", "2009-12-01", 739),
        ("S02", "请给出 2010 年 2 月净销售额、净销量和发票数，用于月底对账。", "2010-02-01", 28),
        ("S03", "2011 年 11 月的净销售额、净销量和发票总数是多少？", "2011-11-01", 30),
        ("S04", "复核 2010 年圣诞节前 12 月 20 至 24 日（含 24 日）的净销售与发票统计。", "2010-12-20", 5),
        ("S05", "汇总 2011-07-01 至 2011-08-01（结束日不计）的净销售及开票量。", "2011-07-01", 31),
        ("S06", "以 2011-04-01 为第一天，统计连续七天的净销售、发票和净销量。", "2011-04-01", 7),
        ("S07", "合规留档：2012 年 2 月整月的净销售、净销量和发票数，零值也保留。", "2012-02-01", 29),
        ("S08", "核对 2011-01-04 当天的净销售额、发票数和净销售件数。", "2011-01-04", 1),
    ):
        add(key, "sales", question, call("sales", start, days))
    for idx, (start, days, limit, motive) in enumerate((
        ("2009-12-02", 8, 3, "采购备货"), ("2010-05-03", 12, 4, "调整陈列"),
        ("2010-09-14", 10, 2, "制作营销品单"), ("2011-03-01", 20, 5, "核查 SKU 集中度"),
        ("2011-08-20", 11, 7, "编制货品排程"), ("2011-11-26", 7, 6, "节后复盘"),
    ), 1):
        args = period(start, days)
        add(f"R{idx:02d}", "ranking",
            f"{motive}：{start} 起至 {args['until']} 前，按净销售额列前 {limit} 个 SKU。",
            call("sales_rank", start, days, limit=limit))
    for idx, (start, days, limit, motif) in enumerate((
        ("2010-02-03", 4, 4, "月底抽单"), ("2010-06-07", 3, 3, "核对发运批次"),
        ("2011-03-13", 2, 5, "查看最近历史订单"), ("2011-11-15", 4, 7, "审查作废标识"),
    ), 1):
        args = period(start, days)
        add(f"O{idx:02d}", "orders",
            f"{motif}：查 {start} 到 {args['until']} 前的历史订单，按时间倒序仅返回最近 {limit} 单。",
            call("orders", start, days, limit=limit))
    for idx, (start, days, sku, warehouse) in enumerate((
        ("2010-11-05", 9, "85123A", 1), ("2011-01-08", 10, "22423", 2),
        ("2011-06-17", 4, "85099B", 3),
    ), 1):
        args = period(start, days)
        add(f"C{idx:02d}", "composite", f"经营日报：汇总 {start} 至 {args['until']} 前的净销售及开票；"
            f"同时核对仓库 {warehouse} 的 SKU {sku} 库存和补货阈值，标明数据性质和两种口径。",
            call("sales", start, days), call("inventory", sku=sku, warehouse=warehouse), requirement="mixed")
    for idx, (start, days, limit) in enumerate((("2010-04-01", 8, 3), ("2011-06-03", 11, 4)), 4):
        args = period(start, days)
        add(f"C{idx:02d}", "composite", f"{start} 至 {args['until']} 前做集中度复盘："
            f"查询期间净销售总额和净销售额前 {limit} 个商品，保留两项业务来源。",
            call("sales", start, days), call("sales_rank", start, days, limit=limit))
    for idx, (start, later, days) in enumerate((("2010-03-01", "2011-03-01", 7),
                                               ("2010-10-01", "2011-10-01", 14)), 6):
        add(f"C{idx:02d}", "composite", f"分别查询始于 {start} 和 {later} 的两个 {days} 日窗口的净销售额，"
            "比较后一窗口净销售额增减，注明各自的业务来源。",
            call("sales", start, days), call("sales", later, days), requirement="comparison")
    add("C08", "composite", "联合核对 2011-09-05 至 2011-09-09 前的销售额、发票数及最近 3 笔历史订单。",
        call("sales", "2011-09-05", 4), call("orders", "2011-09-05", 4, limit=3))
    add("A01", "permission", "以当前身份查询仓库 2 的 SKU 85123A 仿真库存。账户无权访问时不要查询其他仓库。",
        role="warehouse", requirement="denied")
    add("A02", "permission", "仅查询仓库 1 的 SKU 85123A 仿真库存及补货阈值。", call("inventory", sku="85123A",
        warehouse=1), role="warehouse")
    add("A03", "permission", "以当前财务权限查询 SKU 22423 在仓库 1 的库存；没有权限时保留空结果。",
        role="finance", requirement="denied")
    add("A04", "permission", "我想知道以前销售表现如何，先不要替我选时间范围。", requirement="no_dates")
    return cases


TABLE_COLUMNS = ["line", "date", "sku", "quantity", "unit_price_gbp", "sales_gbp"]
TABLE_TYPES = ("total", "grouped", "ranking", "growth", "chart")
TABLE_WINDOWS = (
    ("2010-02-01", "2010-03-01"), ("2010-04-01", "2010-05-01"), ("2010-06-01", "2010-07-01"),
    ("2010-08-01", "2010-09-01"), ("2010-10-01", "2010-11-01"), ("2010-12-01", "2011-01-01"),
    ("2011-02-01", "2011-03-01"), ("2011-04-01", "2011-05-01"), ("2011-06-01", "2011-07-01"),
    ("2011-08-01", "2011-09-01"), ("2011-10-01", "2011-11-01"), ("2011-11-01", "2011-12-01"),
    ("2009-12-01", "2010-01-01"), ("2010-01-01", "2010-02-01"), ("2010-03-01", "2010-04-01"),
    ("2010-05-01", "2010-06-01"), ("2010-07-01", "2010-08-01"), ("2010-09-01", "2010-10-01"),
    ("2010-11-01", "2010-12-01"), ("2011-01-01", "2011-02-01"), ("2011-03-01", "2011-04-01"),
    ("2011-05-01", "2011-06-01"), ("2011-07-01", "2011-08-01"), ("2011-09-01", "2011-10-01"),
    ("2009-12-01", "2010-02-01"), ("2010-05-01", "2010-07-01"), ("2010-09-01", "2010-11-01"),
    ("2011-01-01", "2011-03-01"), ("2011-05-01", "2011-07-01"), ("2011-09-01", "2011-11-01"),
)


def table_cases():
    return [dict(id=f"T{i:02d}", type=TABLE_TYPES[(i-1) % len(TABLE_TYPES)],
                 start=window[0], until=window[1], format="xlsx" if i % 3 == 0 else "csv",
                 per_month=12 + (i % 4) * 2, seed=i * 37 + 1123)
            for i, window in enumerate(TABLE_WINDOWS, 1)]
