"""Compare SQLite business results against independent MySQL queries on the same UCI import."""
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import time

from research_pilot.retail import Retail, RetailQuery
from scripts.build_retail_snapshot import DATASET


def fixed_cases():
    # Keep these inputs separate from UI examples.
    return [(year,month,None) for year in (2010,2011) for month in range(1,11)] + [
        (2011,m,country) for country in ("Germany","France","United Kingdom","EIRE","Netherlands")
        for m in (2,4,6,8,10)]


def evaluate(connection, retail):
    cases=[]
    with connection.cursor() as cursor:
        cursor.execute("START TRANSACTION READ ONLY")
        cursor.execute("""SELECT COUNT(*),COUNT(DISTINCT order_id),COUNT(DISTINCT sku),SUM(quantity*unit_price)
                          FROM retail_line WHERE dataset_id=%s""",(DATASET,))
        total,invoices,sku,net=cursor.fetchone()
        cursor.execute("SELECT MIN(order_date),MAX(order_date) FROM retail_order WHERE dataset_id=%s",(DATASET,))
        date_range=cursor.fetchone()
        for year,month,country in fixed_cases():
            start,end=date(year,month,1),date(year,month+1,1)
            t=time.perf_counter()
            q=RetailQuery(start=start,end=end,country=country)
            summary=retail.result(q,"sales")
            reference_sql="""SELECT
                ROUND(SUM(l.quantity*l.unit_price),4),
                SUM(l.quantity),
                COUNT(DISTINCT IF(o.cancelled=0 AND l.quantity>0 AND l.unit_price>0,o.invoice,NULL)),
                SUM(IF(o.cancelled=0 AND l.quantity>0 AND l.unit_price>0,l.quantity*l.unit_price,0)),
                COUNT(DISTINCT IF(o.cancelled=0 AND l.quantity>0 AND l.unit_price>0,o.customer_code,NULL))
            FROM retail_line AS l JOIN retail_order AS o USING (dataset_id)
            WHERE o.id=l.order_id AND o.dataset_id=%s AND o.order_date>=%s AND o.order_date<%s"""
            args=[DATASET,start,end]
            if country:
                reference_sql+=" AND o.country=%s"
                args.append(country)
            cursor.execute(reference_sql,args)
            raw_n, units, orders, gross, active = cursor.fetchone()
            expected=dict(net_gbp=str(raw_n or 0),units=units or 0,orders=orders,active=active,
                          aov_gbp=str((gross/orders).quantize(Decimal("0.0001"))) if orders else None)
            fields={k: summary[k] is expected[k] if expected[k] is None else
                    Decimal(summary[k])==Decimal(expected[k]) for k in expected}
            cases.append(dict(question=f"{year}年{month}月{country or '全站'}的销售、件数、订单、客单价及活跃客户",
                query=q.model_dump(mode="json"),expected=expected,observed={k:summary[k] for k in expected},
                checks=fields,seconds=round(time.perf_counter()-t,5)))
        special=RetailQuery(kind="review")
        monthly=retail.result(special,"sales")
        comps=retail.result(special,"diagnosis")
        # Independently aggregate separate current/prior rows, rather than reusing the service's group function.
        cursor.execute("""SELECT DATE_FORMAT(o.order_date,'%%Y-%%m'),l.sku,o.country,SUM(l.quantity*l.unit_price)
            FROM retail_line l JOIN retail_order o ON o.dataset_id=l.dataset_id AND o.id=l.order_id
            WHERE o.dataset_id=%s AND o.order_date>='2011-10-01' AND o.order_date<'2011-12-01'
            GROUP BY 1,2,3""",(DATASET,))
        from collections import defaultdict
        groups={k:defaultdict(Decimal) for k in ("sku","country")}
        for period,code,country,value in cursor:
            sign=1 if period=="2011-11" else -1
            groups["sku"][code] += sign*value
            groups["country"][country] += sign*value
        contribution={}
        for dimension,values in groups.items():
            actual=comps[dimension]
            contribution[dimension]={"delta":str(sum(values.values())),
                "matches_total":Decimal(actual["delta_gbp"])==sum(values.values())==Decimal(monthly["delta_gbp"]),
                "entries_checked":len(actual["positive"])+len(actual["negative"]),
                "entries_equal":sum(Decimal(item["delta_gbp"])==values[item["label"]] for item in actual["positive"]+actual["negative"])}
        cursor.execute("""SELECT COUNT(*),SUM(n>=2) FROM (
            SELECT o.customer_code,COUNT(DISTINCT o.invoice) n
            FROM retail_order o JOIN retail_line l ON o.dataset_id=l.dataset_id AND o.id=l.order_id
            WHERE o.dataset_id=%s AND o.order_date>='2011-11-01' AND o.order_date<'2011-12-01'
            AND o.cancelled=0 AND l.quantity>0 AND l.unit_price>0 AND o.customer_code IS NOT NULL AND o.customer_code<>''
            GROUP BY o.customer_code) clients""",(DATASET,))
        active,repeat=cursor.fetchone()
        customers=retail.result(special,"customers")
        cursor.execute("""WITH client AS (
            SELECT o.customer_code,MAX(DATE(o.order_date)) last_day,COUNT(DISTINCT o.invoice) frequency,
                SUM(l.quantity*l.unit_price) spend
            FROM retail_order o JOIN retail_line l ON o.dataset_id=l.dataset_id AND o.id=l.order_id
            WHERE o.dataset_id=%s AND o.order_date>='2011-11-01' AND o.order_date<'2011-12-01'
                AND o.cancelled=0 AND l.quantity>0 AND l.unit_price>0 AND NULLIF(o.customer_code,'') IS NOT NULL
            GROUP BY o.customer_code
        ), scores AS (
            SELECT CASE WHEN DATEDIFF('2011-12-01',last_day)<=30 THEN 3
                WHEN DATEDIFF('2011-12-01',last_day)<=90 THEN 2 ELSE 1 END
                +CASE WHEN frequency>=5 THEN 3 WHEN frequency>=2 THEN 2 ELSE 1 END
                +CASE WHEN spend>=500 THEN 3 WHEN spend>=100 THEN 2 ELSE 1 END AS score
            FROM client
        )
        SELECT SUM(score>=8),SUM(score BETWEEN 6 AND 7),SUM(score<6) FROM scores""",(DATASET,))
        rfm=dict(zip(("高价值","潜力","待维护"),cursor.fetchone()))
        cursor.execute("""SELECT COUNT(*),COUNT(DISTINCT IF(o.cancelled=1,o.invoice,NULL)),SUM(l.quantity*l.unit_price)
            FROM retail_order o JOIN retail_line l ON o.dataset_id=l.dataset_id AND o.id=l.order_id
            WHERE o.dataset_id=%s AND o.order_date>='2011-11-01' AND o.order_date<'2011-12-01'
                AND (l.quantity<0 OR o.cancelled=1)""",(DATASET,))
        lines,cancelled,returned=cursor.fetchone()
        returns=retail.result(special,"returns")
        return_match=(lines,cancelled,returned)==(returns["return_lines"],returns["cancelled_orders"],Decimal(returns["return_gbp"]))
    connection.rollback()
    return dict(source=retail.provenance(),date_range=date_range,lines=total,invoices=invoices,sku=sku,net_gbp=net,
                cases=cases,contribution=contribution,november=monthly,customers=customers,
                customer_checks={"active":active==customers["active"],"repeat":repeat==customers["repeat"]},
                rfm={k:int(v) for k,v in rfm.items()},rfm_matches=rfm==customers["segments"],
                returns=returns,returns_match=return_match,
                fields_correct=sum(sum(c["checks"].values()) for c in cases),fields_total=len(cases)*5)


def main():
    import pymysql
    with pymysql.connect(host="127.0.0.1",port=int(os.environ["RETAIL_SNAPSHOT_MYSQL_PORT"]),
                         user=os.environ["RETAIL_SNAPSHOT_MYSQL_USER"],password=os.environ["RETAIL_SNAPSHOT_MYSQL_PASSWORD"],
                         database="erp",read_timeout=120) as connection:
        report=evaluate(connection,Retail(Path("data/retail-uci.sqlite3")))
    path=Path("benchmarks/retail_semantics/result.json")
    path.parent.mkdir(exist_ok=True)
    path.write_bytes((json.dumps(report,indent=2,ensure_ascii=False,default=str)+"\n").encode("utf8"))
    print(report["fields_correct"],report["fields_total"],report["contribution"],report["customer_checks"])


if __name__=="__main__":
    main()
