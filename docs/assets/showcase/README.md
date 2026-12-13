# 面向飞书协同的电商经营分析 Agent

在工作台询问一个指标，查看销售变化的商品和地区贡献，再发起完整经营复盘。飞书私聊也能创建任务，用户可从卡片进入本人工作区查看结果。正式发布需要在工作台确认。

![从标准问数到独立经营复盘任务](routing.png)

## 实际运行画面

| 场景 | 可查看的界面 | 证据范围 |
| --- | --- | --- |
| 日常对话 | [首页](home.png) · [追问与代码高亮](multiturn-code.png) · [重命名会话](history.png) | Chrome 和本地 Qwen，独立验收工作区 |
| 经营问数 | [经营概览](workbench-overview.jpg) · [聊天内指标](retail.png) | 2011 年 11 月，净销售额 £1,456,145.80。正向成交客单价的分子为正向成交额 |
| 波动诊断 | [商品和地区贡献](workbench-diagnosis.jpg) | 对比 10 月与 11 月。两个维度分别解释同一变化，不能相加 |
| 多智能体复盘 | [任务卡](routing.png) · [报告详情](report.png) · [复盘正文](workbench-review.jpg) | 规则规划、分章并行计算，见[聊天验收](../../retail/CHAT_WORKBENCH.md) |
| 飞书测试企业私聊 | [问数](feishu-sales.png) · [诊断](feishu-diagnosis.png) · [复盘](feishu-review.png) | 真实普通用户卡片，诊断采用贡献表 |
| 飞书免密入口 | [飞书卡片](feishu-launch.png) · [普通用户进入查询报告](user-report.png) | 已绑定账号，首次浏览器需在原私聊确认。[免密验收](../../retail/FEISHU_SSO.md) |
| 人工审批与正式交付 | [审批前预览](approval.png) · [交付后回读记录](../../retail/final/feishu/delivery.json) | 图片只展示待确认状态。正式交付的证据为独立验收记录 |
| 企业知识问答 | [基于官方文档的回答与引用](knowledge-answer.png) | 原通用工作台本地 Qwen 示例 |

## 系统架构

[架构说明](../../../ARCHITECTURE.md) · [Mermaid](architecture.mmd) · [SVG](architecture.svg)

## 成果与实验边界

- **历史数据**　Daqing Chen 的 [UCI Online Retail II](https://doi.org/10.24432/C5CG6D)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。2009-12-01 至 2011-12-09，原始 1,067,371 行，按八字段去重后 1,033,036 行，保留带符号调整。截图使用历史聚合结果。
- **独立核对**　[逐题记录](../../../benchmarks/retail_semantics/result.json)共 45 组，225/225 个字段与独立 MySQL 一致。商品 20/20、国家 20/20 项贡献一致。两个维度的全量变化各自核平至 £386,777.57。
- **同题问数**　[12 题原始记录](../../retail/final/text-to-sql.json)来自上述题集子集。[同一快照和指标定义](../../retail/final/ACCEPTANCE.md)下，本地 Qwen 生成只读 SQL 正确 10/12（83.33%），耗时中位数 5.335 秒，3,648 模型 Token。固定语义查询正确 12/12（100%），中位数 0.032 秒，0 模型 Token。耗时包含各自路径的计算与模型开销，仅代表这组本机样本。
- **真实私聊**　[管理员](../../retail/final/feishu/private-chat-admin.json)三项完成，[普通用户](../../retail/final/feishu/private-chat-user.json)一项完成。另一次[普通用户卡片验收](../../retail/final/feishu/demo-live-cards.json)三条任务均有受理卡和结果卡。真实免密验收两次兑换成功，分别进入报告和问数任务。
- **真实交付**　历史回执显示云文档与 Base 各尝试一次，正文可见文本匹配，登记 7 个字段一致，文档和登记唯一。与聊天验收中的模拟交付分开记录。
- **自动化回归**　[聊天工作台验收记录](../../retail/CHAT_WORKBENCH.md)记载全量 260 项通过，含 11 项聊天专项。历史阶段的测试数不累加。以上为已有结果复核。


[DeepSeek 真实复盘规划](../../retail/final/DEEPSEEK_LIVE_ACCEPTANCE.md) · [测试环境](../../retail/final/RELEASE.md)
