"""Feishu JSON 1.0 cards for the existing retail task results."""
from decimal import Decimal
from io import BytesIO
import re
from urllib.parse import urlsplit


TITLES = {"sales":"经营问数", "diagnosis":"销售波动诊断", "review":"经营复盘",
          "products":"商品经营分析", "regions":"地区经营分析", "customers":"客户经营分析",
          "returns":"退货及取消"}


def money(value, places=2):
    return "暂无数据" if value is None else f"£{Decimal(str(value)):,.{places}f}"


def number(value):
    return "暂无数据" if value is None else f"{int(value):,}"


def workbench_base(value):
    try:
        url = urlsplit(value)
        if (url.hostname and not url.username and not url.password and not url.query and not url.fragment
                and not re.search(r"[\s\\]", value) and url.path in ("", "/")
                and (url.scheme == "https" or url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"})):
            if url.port is None or url.port > 0:
                return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("RETAIL_BOT_WORKBENCH_URL_INVALID")


def plain(text):
    return {"tag":"plain_text", "content":text}


def line(text):
    return {"tag":"div", "text":plain(text)}


def card(title, text, template="blue"):
    return {"config":{"wide_screen_mode":True}, "header":{"template":template,"title":plain(title)},
            "elements":[line(text)]}


def links(value, base, ident, label, document=None, launch_url=None):
    task_url = launch_url or f"{base}/?task={ident}"
    loopback = urlsplit(base).hostname in {"127.0.0.1","localhost","::1"}
    pairs = [(label,task_url), ("经营工作台",base)]
    if document:
        pairs.insert(0, ("打开飞书正式文档",document))
    value["elements"].append({"tag":"action","actions":[
        {"tag":"button","text":plain(name),"url":url,"type":"primary" if i==0 else "default"}
        for i,(name,url) in enumerate(pairs)
    ]})
    if launch_url:
        value["elements"].append(line(f"免密入口约 60 秒有效。过期可私聊「打开任务 {ident[:10]}」。"))
    if loopback:
        value["elements"].append(line("工作台按钮只适用于运行服务的电脑；手机可查看卡片摘要和已发布文档。"))
    return value


def ack_card(query, ident, base, private, *, launch_url=None):
    value = card(TITLES.get(query.kind, "经营分析") + " · 已受理",
                 f"{query.start} 至 {query.end}（结束日不计） · 任务 {ident[:10]}")
    return links(value,base,ident,"查看任务",launch_url=launch_url) if private else value


def columns(pairs):
    return {"tag":"column_set", "flex_mode":"flow", "columns":[
        {"tag":"column","width":"weighted","weight":1,"elements":[line(label+"\n"+value)]}
        for label,value in pairs
    ]}


def contribution_rows(result):
    for dim, title in (("sku","商品"), ("country","地区")):
        group=result.get("diagnosis",{}).get(dim,{})
        yield title, [(direction, str(item["label"])[:45], item["delta_gbp"])
                      for direction in ("positive","negative") for item in group.get(direction,[])[:2]]


def result_card(query, task, base, *, private=False, delivery=None, launch_url=None):
    result=task.get("research",{}).get("retail_results",{})
    sales=result.get("sales",{})
    ident=task["id"]
    quality=task.get("research",{}).get("quality")
    partial=quality=="partial" or not task.get("report")
    label=TITLES.get(query.kind,"经营分析")
    if query.kind=="review" and private:
        label="零售经营复盘报告"
    value=card(label + (" · 部分完成" if partial else " · 已完成"),
               f"{query.start} 至 {query.end}（结束日不计） · UCI 公开历史数据 · 任务 {ident[:10]}",
               "orange" if partial else "green")
    elements=value["elements"]
    if not task.get("report"):
        elements.append(line("当前任务没有可用报告。"))
    if "net_gbp" in sales:
        change=money(sales.get("delta_gbp"))
        if sales.get("growth") is not None:
            change+=f"（{Decimal(sales['growth']):+.2%}）"
        elements.extend([columns([("净销售额",money(sales["net_gbp"])),("有效订单",number(sales["orders"]))]),
                         columns([("正向成交客单价",money(sales.get("aov_gbp"),4)),("较对照期变化",change)])])
    if query.kind in {"diagnosis","review"}:
        for name, rows in contribution_rows(result):
            if rows:
                details="\n".join(f"{'增长' if kind=='positive' else '下降'} · {label} · {money(amount)}"
                                  for kind,label,amount in rows)
                elements.append(line(f"{name}贡献\n{details}"))
        elements.append(line("每个维度分别对账。金额贡献表示分组差额。"))
    if query.kind in {"products","regions"}:
        rows=result.get(query.kind,{}).get("leaders",[])[:5]
        if rows:
            elements.append(line("\n".join(f"{i}. {row['label']} · {money(row['net_gbp'])}" for i,row in enumerate(rows,1))))
    if query.kind=="customers" and (clients:=result.get("customers",{})).get("segments"):
        elements.append(columns([("活跃客户",number(clients["active"])),("复购客户",number(clients["repeat"]))]))
        elements.append(line(" · ".join(f"{name} {number(total)}" for name,total in clients["segments"].items())))
    if query.kind=="returns" and "return_gbp" in (returns:=result.get("returns",{})):
        elements.append(columns([("取消发票",number(returns["cancelled_orders"])),("带符号金额",money(returns["return_gbp"]))]))
    document=delivery.get("url") if delivery else None
    if query.kind=="review":
        status={"completed":"已发布", "pending_approval":"待人工确认", "unknown_doc":"文档待回查",
                "unknown_base":"登记待回查", "retryable_base":"待继续登记", "cancelled":"已取消"}
        display=status.get(delivery.get("status"),"请在工作台查看") if delivery else "尚未审批交付"
        elements.append(line("报告交付 · "+display))
        if private and not document and task.get("report"):
            elements.append(line(f"审批后可私聊「查看报告 {ident[:10]}」获取最新状态。"))
    return links(value,base,ident,"查看完整报告" if query.kind=="review" else "查看详细数据",document,launch_url) if private else value


def contribution_png(result, font_path):
    """Plot up to two gains/losses per public dimension from the same signed aggregates."""
    sections=[(name,entries) for name,entries in contribution_rows(result) if entries]
    if not sections:
        return None
    from PIL import Image, ImageDraw, ImageFont
    font=ImageFont.truetype(str(font_path),18)
    title=ImageFont.truetype(str(font_path),24)
    image=Image.new("RGB",(860,76+sum(36+34*len(entries) for _,entries in sections)),"#f4f7f6")
    draw=ImageDraw.Draw(image)
    draw.text((24,18),"主要销售波动贡献（GBP）",font=title,fill="#17342a")
    y=65
    for name,entries in sections:
        draw.text((24,y),name,font=font,fill="#17342a")
        y+=36
        scale=max(abs(Decimal(amount)) for _,_,amount in entries) or Decimal(1)
        for _,label,amount in entries:
            signed=Decimal(amount)
            draw.text((24,y+3),label[:21],font=font,fill="#25463b")
            draw.line((530,y,530,y+24),fill="#a4b6ae")
            width=min(190,max(1,round(190*abs(signed)/scale)))
            left,right=(530-width,530) if signed<0 else (530,530+width)
            draw.rectangle((left,y+5,right,y+21),fill="#ad5448" if signed<0 else "#16856e")
            draw.text((737,y+3),f"{signed:+,.2f}",font=font,fill="#25463b")
            y+=34
    out=BytesIO()
    image.save(out,format="PNG")
    return out.getvalue()
