"""Route clear requests without another model call."""
import re

from .retail import parse

BUSINESS = re.compile(r"销售(?:额|量|趋势|表现|变化|波动|贡献)?|(?:成交|有效)订单|订单(?:数|量|数量)|卖得最[好多]|畅销|热销|客单价|退货|复购|RFM|客户价值|活跃客户|经营(?:分析|表现|复盘|报告|月报|周报)", re.I)
ASK = re.compile(r"查询|统计|查看|列出|看看|多少|哪些|排名|排行|最高|最低|分析|对[比照]|比较|诊断|生成|复盘|给出|汇总")
COMPLEX = re.compile(r"原因|原因分析|下降|下滑|波动|变化来源|销售(?:额)?变化|差异|贡献|主要影响|经营(?:复盘|报告|月报|周报)|对[比照].*(?:经营|销售|地区|国家)")
CONCEPT = re.compile(r"什么是|是什么[？?。！! ]*$|如何(?:实现|编写|开发)|怎么(?:写|实现)|请?解释|帮我(?:写|改).*代码")
RESEARCH = re.compile(r"(?:调研|研究|综合分析|对比分析).*(?:报告|证据|多份|多个|引用)|(?:基于|根据).*(?:多个|多份|多篇).*(?:综合|分析|对比|报告)|^(?:请|帮我|请你)?(?:深入|系统|深度)?调研")
REALTIME = re.compile(r"天气|气温|降雨|(?:实时|今天|今日|现在|最新).{0,8}(?:股价|汇率|路况|航班)|实时(?:查|播报)")
DEFINITION = re.compile(r"天气.{0,9}(?:接口|API|程序|代码|系统|模型|算法)|模拟天气", re.I)
PRIVATE = re.compile(r"客户名单|客户明细|客户ID|客户编号|个人资料|账号|密码|密钥|令牌|导出明细", re.I)
FILTER = re.compile(r"仅(?:看|查|统计|限)|只(?:看|查|统计)|排除|剔除|不含|指定(?:商品|国家|地区)|SKU\s*[:：=]|(?:英国|法国|德国|中国|美国|日本|荷兰|澳大利亚)(?:的|市场|地区|商品|销售|订单)|(?:United Kingdom|France|Germany|China|Australia)", re.I)


def route(question, intent, attached=False):
    if (intent != "agent" and not attached and REALTIME.search(question)
            and not (DEFINITION.search(question) or CONCEPT.search(question))):
        return "notice", "当前没有实时天气或行情数据源，无法核实这类实时信息。"
    if intent == "chat":
        return "chat", None
    if re.search(r"(?:基于|根据).*(?:多份|多个|多篇).*(?:文档|文件|资料)", question) and RESEARCH.search(question):
        return "research", None
    business = not attached and BUSINESS.search(question) and ASK.search(question) and not CONCEPT.search(question)
    if business:
        if PRIVATE.search(question):
            return "notice", "经营问数只提供授权的历史汇总数据，请改用汇总指标。"
        if FILTER.search(question):
            return "notice", "这条问数包含单独的筛选条件，请在「经营分析」选择国家或商品，再查看对应结果。"
        if re.search(r"近(?:\s*\d+|[一二三四五六七八九十]+)\s*(?:天|周|月|年)|最近(?:几天|几周|几月)", question):
            return "notice", "请使用明确的历史起止日期或指定一个历史月份。"
        try:
            parsed = parse(question)
            if parsed.kind == "sales" and re.search(r"(?:商品|SKU).*(?:最高|最低|前\s*\d)", question, re.I):
                parsed = parsed.model_copy(update={"kind": "products"})
            if parsed.kind == "sales" and re.search("各国|各地", question):
                parsed = parsed.model_copy(update={"kind": "regions"})
            if re.search("最低|倒序|升序", question):
                return "notice", "当前快捷问数支持标准排行，暂不支持这条排序要求。"
            if parsed.kind in {"diagnosis", "review"} or COMPLEX.search(question):
                if parsed.kind not in {"diagnosis", "review"}:
                    parsed = type(parsed).model_validate({**parsed.model_dump(), "kind": "diagnosis"})
                return "retail_task", parsed
            return "retail", parsed
        except ValueError:
            return "notice", "请指定支持的经营指标和公开历史月份（例如 2011 年 11 月）。现有交易快照覆盖 2009 年 12 月至 2011 年 12 月。"
    if intent == "agent" or (not CONCEPT.search(question) and RESEARCH.search(question)):
        return "research", None
    return "chat", None
