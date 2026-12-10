---
name: business-analysis
description: 从授权 ERP 查询历史销售、畅销商品、订单明细和仿真库存并形成可追溯经营报告。
metadata:
  version: "1.0"
  researchpilot-keywords: "销售额,净销售,订单明细,库存,畅销商品,销售排行,经营分析,erp,historical sales,inventory,order details"
  researchpilot-priority: "25"
---
# 企业经营分析

先提取用户已给的历史日期范围、仓库和 SKU。使用运行时提供的只读 ERP 工具。日期采用包含开始日、不包含结束日，库存在报告中显示为仿真。缺少必要参数时报告需要补充的字段。

- 根据问题选择销售汇总、销售排行、订单或库存。组合分析同时保留各自查询条件和有效范围。
- 使用结果中的货币、净额、净销量及发票数，明确销售额与发票去重口径。不要估计缺失值或冒充生产实时数。
- 报告保留 ERP Request ID、查询时间、工具及参数。权限拒绝或服务不可用时列出获证项和失败项，继续保留独立文档通道。
