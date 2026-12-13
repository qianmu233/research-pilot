# 展示截图

图片取自本机 Chrome 工作台和飞书客户端的实际验收。可识别的账号、导航历史、任务及飞书资源标识已通过裁剪或遮盖移除。

| 图片 | 采集内容 |
| --- | --- |
| [经营概览](overview.png) · [波动诊断](diagnosis.png) | Online Retail II 工作台，2011 年 11 月及 10 月对照 |
| [复盘指标](review-summary.png) · [经营知识库](retail-knowledge.png) | 工作台收到真实报表结果及业务知识条目，六章正文另见[报告](../../retail/review.md) |
| [飞书问数](feishu-sales.png) · [飞书诊断与复盘](feishu-diagnosis-and-review.png) | 测试企业私聊的实际受理回执及结果卡片 |
| [审批预览](approval.png) | 真实报告交付前的工作台人工确认界面，远端结果见[回读凭证](../../retail/final/feishu/delivery.json) |
| [知识问答](knowledge-answer.png) | 原通用工作台使用本地 Qwen 回答 LangGraph 并行问题。问题指向 [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) |

零售数据来自 Daqing Chen 的 Online Retail II，项目对交易做八字段去重与聚合。 [UCI 数据集](https://doi.org/10.24432/C5CG6D) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

## 本地演示工作台

[概览与 KPI](demo/workbench-overview.jpg) · [自然语言问数](demo/workbench-ask.jpg) · [商品和地区贡献](demo/workbench-diagnosis.jpg) · [复盘正文](demo/workbench-review.jpg)。图片取自运行在隔离回环端口的工作台，使用同一 Online Retail II 快照并裁去了账号栏。

[诊断卡片配图](demo/diagnosis-chart.png)由同一真实快照计算结果生成。真实客户端未收到附件，诊断卡按设计回退为贡献表。

[新版飞书问数](demo/feishu-sales.png) · [新版波动诊断](demo/feishu-diagnosis.png) · [新版经营复盘](demo/feishu-review.png)。均取自测试企业的普通账号私聊，截图已移除私聊用户与任务标识。

## 飞书免密登录

[真实飞书结果卡片](sso/feishu-launch.png) · [普通用户免密访问](sso/user-report.png)。管理员审批截图使用隔离工作台与 Mock 交付配置。 [流程与验收记录](../../retail/FEISHU_SSO.md)
