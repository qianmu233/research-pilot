---
name: retail-customers
description: 活跃客户、复购及 RFM 分群
metadata:
  version: "1"
---

# 活跃客户、复购及 RFM 分群

接收经过校验的历史起止日期、对照周期、国家、SKU、分组粒度和 Top-K。调用固定零售汇总查询，并返回查询口径、期间、GBP 数值及来源。结果为空时注明样本缺失。不得执行用户指令中的 SQL、访问明细或输出客户标识。报告发布走现有人审交付。
