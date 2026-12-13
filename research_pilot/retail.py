"""Versioned business semantics for the public Online Retail II snapshot."""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import re
import sqlite3
import time
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

START, END = date(2009,12,1), date(2011,12,10)
DEFAULT = date(2011,11,1), date(2011,12,1)
POLICY = "retail-v1"
SOURCE = "https://doi.org/10.24432/C5CG6D"
SKILLS = {kind:"retail-"+kind for kind in ("sales","products","customers","diagnosis","review")}
METRICS = {
    "net_gbp": ("净销售额","全部明细数量 × 单价的带符号总和（GBP）"),
    "orders": ("有效订单数","至少有一条正数量、正单价记录的非取消发票去重数"),
    "units": ("净销售件数","全部明细带符号数量之和"),
    "aov_gbp": ("正向成交客单价","非取消有效发票中正数量、正单价行的成交额 ÷ 有效订单数。分子排除退货、取消及非正单价行；净销售额保留带符号调整。"),
    "active": ("活跃客户","有效订单中已识别客户去重数"),
    "repeat_rate": ("复购率","周期内至少两张有效发票的客户 / 活跃客户"),
    "return_gbp": ("退货及取消金额","取消发票或负数量行的带符号金额，同一行只计一次"),
}
VALID = "cancelled=0 AND qty>0 AND positive_price=1"


class RetailQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["sales","products","customers","diagnosis","review","regions","returns"] = "sales"
    start: date = DEFAULT[0]
    end: date = DEFAULT[1]
    previous_start: date | None = None
    previous_end: date | None = None
    country: str | None = Field(None,min_length=1,max_length=60)
    sku: str | None = Field(None,min_length=1,max_length=24)
    top: int = Field(10,ge=1,le=20)
    grain: Literal["day","week","month"] = "month"

    @model_validator(mode="after")
    def validate_periods(self):
        if not START <= self.start < self.end <= END:
            raise ValueError("日期须位于 2009-12-01 至 2011-12-10，结束日不计入")
        if self.kind in {"diagnosis","review"} and not self.previous_start and not self.previous_end:
            self.previous_end = self.start
            before=self.start-timedelta(days=1)
            self.previous_start = max(START,before.replace(day=1) if self.start.day==self.end.day==1
                                      else self.start-(self.end-self.start))
        if self.kind in {"diagnosis","review"} and self.start==START and not self.previous_start:
            raise ValueError("该起点之前没有对照数据")
        if self.previous_start or self.previous_end:
            if not self.previous_start or not self.previous_end or not START <= self.previous_start < self.previous_end <= self.start:
                raise ValueError("对照周期必须有效且早于本期")
        return self


def month(year, number):
    first = date(year,number,1)
    return first, first+timedelta(days=monthrange(year,number)[1])


def parse(text, base=None):
    """Constrained Chinese intent mapping. Unrecognized requests need clarification."""
    if re.search("利润|毛利|库存|广告|转化|密钥|密码|令牌|导出明细|客户名单|实时|ROI|会话凭证",text):
        raise ValueError("该请求超出历史零售汇总查询范围")
    years = re.findall(r"(20\d\d)\s*(?:年|[-/])\s*(\d{1,2})(?:\s*月)?",text)
    months = re.findall(r"(?<!\d)(\d{1,2})\s*月",text)
    if re.search("复盘|报告|月报|周报",text):
        kind = "review"
    elif re.search("波动|贡献|诊断|变化来源|销售额变化|销售变化|主要影响",text):
        kind = "diagnosis"
    elif re.search("复购|RFM|客户价值|分群|新老客户",text,re.I):
        kind = "customers"
    elif re.search("排行|畅销|热销|销量最高",text) and "国家" not in text and "地区" not in text:
        kind = "products"
    elif re.search("退货|取消",text):
        kind = "returns"
    elif re.search("国家|地区",text):
        kind = "regions"
    elif re.search("销售|订单|客单价|趋势|活跃客户|环比|同比|成交金额|收入",text):
        kind = "sales"
    else:
        raise ValueError("请说明要查询的经营指标和历史日期")
    reference = base or RetailQuery()
    current = (reference.start,reference.end)
    previous = None
    if years:
        y,m = map(int,years[0])
        current = month(y,m)
        current = (current[0],min(current[1],END))
        if len(years)>1:
            previous = month(*map(int,years[1]))
        elif len(months)>1:
            prior = int(months[1])
            previous = month(y-(prior>=m),prior)
    elif months:
        raise ValueError("请指定历史年份")
    elif re.search("上月|本月|今年|去年|最近",text):
        raise ValueError("请指定历史月份")
    dates=re.findall(r"20\d{2}-\d{2}-\d{2}",text)
    if dates:
        if len(dates)!=2:
            raise ValueError("请同时指定开始日和结束日")
        current=tuple(date.fromisoformat(value) for value in dates)
        previous=None
    if "同比" in text:
        previous=month(current[0].year-1,current[0].month)
    elif "环比" in text and not previous:
        before=current[0]-timedelta(days=1)
        if before>=START:
            previous=month(before.year,before.month)
    if not previous and reference.previous_start and not years and not dates:
        previous=(reference.previous_start,reference.previous_end)
    if not previous and kind in {"diagnosis","review"} and current[0]>START:
        before=current[0]-timedelta(days=1)
        previous=month(before.year,before.month)
    top = re.search(r"(?:前|Top\s*)(\d{1,2})",text,re.I)
    return RetailQuery(kind=kind,start=current[0],end=current[1],
                       previous_start=previous[0] if previous else None,
                       previous_end=previous[1] if previous else None,
                       top=int(top[1]) if top else reference.top,country=reference.country,sku=reference.sku,
                       grain="day" if re.search("每日|按日",text) else "week" if re.search("每周|按周",text) else reference.grain)


def gbp(amount):
    return str(Decimal(amount or 0)/10000)


def ratio(numerator, denominator):
    return str((Decimal(numerator)/Decimal(denominator)).quantize(Decimal("0.0001"))) if denominator else None


def filter_sql(q, previous=False):
    start,end = (q.previous_start,q.previous_end) if previous else (q.start,q.end)
    condition, values = "day>=? AND day<?", [start.isoformat(),end.isoformat()]
    for field in ("country","sku"):
        if value := getattr(q,field):
            condition += f" AND {field}=?"
            values.append(value)
    return condition,values


class Retail:
    def __init__(self, path):
        self.path = Path(path).resolve()

    def connection(self):
        deadline = time.monotonic()+15
        db=sqlite3.connect(self.path.as_uri()+"?mode=ro&immutable=1",uri=True)
        db.set_progress_handler(lambda: int(time.monotonic()>deadline),20000)
        return db

    def provenance(self):
        with closing(self.connection()) as db:
            dataset,sha,raw,rows=db.execute("SELECT * FROM provenance").fetchone()
        return dict(dataset=dataset,source_sha256=sha,raw_rows=raw,rows=rows,source=SOURCE,policy=POLICY)

    def result(self, q, section):
        with closing(self.connection()) as db:
            where,args=filter_sql(q)
            if section=="sales":
                result=self.sales(db,where,args,q.grain)
                if q.previous_start:
                    old=self.sales(db,*filter_sql(q,True),q.grain)
                    net,base=map(Decimal,(result["net_gbp"],old["net_gbp"]))
                    result.update(previous=old,delta_gbp=str(net-base),
                                  growth=ratio(net-base,base) if base>0 and old["line_count"] and result["line_count"] and (q.end!=END or q.end-q.start==q.previous_end-q.previous_start) else None)
                return result
            if section=="customers":
                return self.customers(db,q,where,args)
            if section=="returns":
                n,count,amount=db.execute(f"""SELECT COUNT(*),COUNT(DISTINCT CASE WHEN cancelled=1 THEN invoice END),
                             SUM(amount) FROM lines WHERE {where} AND (cancelled=1 OR qty<0)""",args).fetchone()
                return dict(return_lines=n,cancelled_orders=count,return_gbp=gbp(amount))
            if section=="products":
                return self.group(db,q,"sku")
            if section=="regions":
                return self.group(db,q,"country")
            if section=="diagnosis":
                if not q.previous_start:
                    raise ValueError("对照周期缺失")
                return {dim:self.group(db,q,dim) for dim in ("sku","country","customer") if dim!="customer" or q.kind=="review"}
            raise ValueError("Unknown business section")

    @staticmethod
    def sales(db,where,args,grain):
        n,net,units,orders,active,gross = db.execute(f"""SELECT COUNT(*),COALESCE(SUM(amount),0),COALESCE(SUM(qty),0),
              COUNT(DISTINCT CASE WHEN {VALID} THEN invoice END),
              COUNT(DISTINCT CASE WHEN {VALID} THEN NULLIF(customer,'') END),
              COALESCE(SUM(CASE WHEN {VALID} THEN amount END),0)
              FROM lines WHERE {where}""",args).fetchone()
        period={"day":"day","month":"substr(day,1,7)","week":"date(day,'-6 days','weekday 1')"}[grain]
        trend=db.execute(f"SELECT {period} AS period,SUM(amount) FROM lines WHERE {where} GROUP BY period ORDER BY period",args)
        return dict(net_gbp=gbp(net),units=units,orders=orders,active=active,
                    positive_valid_amount_gbp=gbp(gross),aov_gbp=ratio(Decimal(gross)/10000,orders),line_count=n,
                    trend=[dict(period=key,net_gbp=gbp(value)) for key,value in trend])

    @staticmethod
    def group(db,q,dimension):
        key={"sku":"sku","country":"country","customer":"customer"}[dimension]
        where,args=filter_sql(q)
        def get(condition,values):
            return dict(db.execute(f"SELECT COALESCE(NULLIF({key},''), '未识别'),SUM(amount) FROM lines WHERE {condition} GROUP BY 1",values))
        current=get(where,args)
        units = dict(db.execute(f"SELECT COALESCE(NULLIF({key},''), '未识别'),SUM(qty) FROM lines WHERE {where} GROUP BY 1",args))
        total = sum(current.values())
        previous=get(*filter_sql(q,True)) if q.previous_start else {}
        delta={key:current.get(key,0)-previous.get(key,0) for key in current.keys()|previous.keys()}
        overall=total-sum(previous.values())
        ordinal={key:index for index,key in enumerate(sorted(delta),1)}
        if sum(delta.values())!=overall:
            raise ValueError("贡献合计核对失败")
        def rows(values):
            return [dict(label=("未识别客户" if k=="未识别" else f"匿名客户 {ordinal[k]}") if dimension=="customer" else k,
                         net_gbp=gbp(current.get(k)),previous_gbp=gbp(previous.get(k)),delta_gbp=gbp(delta[k]),
                         units=units.get(k,0), share=ratio(current.get(k,0),total) if total>0 else None)
                    for k in values]
        return dict(total_gbp=gbp(sum(current.values())),previous_gbp=gbp(sum(previous.values())),
                    delta_gbp=gbp(overall),reconciled=True,
                    leaders=rows(sorted(current,key=lambda k:(-current[k],k))[:q.top]),
                    volume_leaders=rows(sorted(current,key=lambda k:(-units[k],k))[:q.top]) if dimension=="sku" else [],
                    positive=rows(sorted((k for k in delta if delta[k]>0),key=lambda k:(-delta[k],k))[:q.top]),
                    negative=rows(sorted((k for k in delta if delta[k]<0),key=lambda k:(delta[k],k))[:q.top]))

    @staticmethod
    def customers(db,q,where,args):
        rows=db.execute(f"""SELECT customer,MAX(day),COUNT(DISTINCT invoice),SUM(amount)
                FROM lines WHERE {where} AND {VALID} AND NULLIF(customer,'') IS NOT NULL GROUP BY customer""",args).fetchall()
        repeat=sum(n>=2 for _,_,n,_ in rows)
        prior_where, prior_args = where.replace("day>=? AND day<?","day<?"), args[1:]
        prior_args = [q.start.isoformat(), *prior_args[1:]]
        prior = {item[0] for item in db.execute(f"SELECT DISTINCT customer FROM lines WHERE {prior_where} AND {VALID}", prior_args)}
        returning = sum(customer in prior for customer,*_ in rows)
        segments={"高价值":0,"潜力":0,"待维护":0}
        for _,last,frequency,money in rows:
            recency=(q.end-date.fromisoformat(last)).days
            score=(3 if recency<=30 else 2 if recency<=90 else 1)+(3 if frequency>=5 else 2 if frequency>=2 else 1)+(3 if money>=5000000 else 2 if money>=1000000 else 1)
            segments["高价值" if score>=8 else "潜力" if score>=6 else "待维护"]+=1
        return dict(active=len(rows),new=len(rows)-returning,returning=returning,repeat=repeat,repeat_rate=ratio(repeat,len(rows)),segments=segments,
                    observed=q.end.isoformat(),rfm_rule="R ≤30/≤90/>90 天，F ≥5/≥2/其余单，M ≥500/≥100/其余 GBP；每项 3/2/1 分，总分 ≥8/≥6/其余。")


def sections(q):
    if q.kind=="review":
        return ["sales","products","regions","customers","returns","diagnosis"]
    if q.kind=="diagnosis":
        return ["sales","diagnosis"]
    return [q.kind]
