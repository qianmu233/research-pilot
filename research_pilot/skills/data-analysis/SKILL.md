---
name: data-analysis
description: 对用户提供的 CSV 或 XLSX 做清理、缺失统计、分类汇总和趋势绘图，通过登记脚本获取计算结果。
metadata:
  version: "1.0"
  researchpilot-keywords: "csv,xlsx,excel,缺失值,描述性统计,上传表格,数据分析,data analysis,spreadsheet,missing values"
  researchpilot-priority: "50"
---
# 表格数据分析

输入为已授权上传的 CSV 或 XLSX 和需要分析的字段。先确认可识别列、时间单位和计算口径，再调用注册的 Sandbox 分析脚本。仅使用脚本产生的数值和图表。

- 输出行数、列类型、重复行、各列缺失值、数值摘要及适用的分组或趋势。保留清理规则、错误和缺失列。
- 文件解析失败或 Sandbox 未启用时说明限制。技能资源只在受控执行器注册后可用，模型及输入文件没有宿主执行权限。
