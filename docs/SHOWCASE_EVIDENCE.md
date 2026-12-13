# 展示数据与复现边界

[项目主页](../README.md) · [截图逐项说明](assets/showcase/README.md) · [可编辑架构图](assets/showcase/architecture.mmd) · [离线 SVG](assets/showcase/architecture.svg)

## 历史技术基准

| 范围 | 原始依据与计算方式 |
| --- | --- |
| 技术语料 | [索引验收](../benchmarks/retrieval_resume_v1/index-acceptance.json) 的 snapshot 记录 533 篇与 13,648 个可引用切片。 |
| 双语检索 | [逐题排名](../benchmarks/retrieval_resume_v1/paired-results.json)与[分组汇总](../benchmarks/retrieval_resume_v1/summary.json)的 new_holdout 共 108 题，4 道无答案单列。前五命中率为 BM25 68/104、英文 BGE 78/104，差 9.62 个百分点。P95 按各 324 次计时统计。240 题合并结果另见[协议](../benchmarks/retrieval_resume_v1/protocol.md)。 |
| Java ERP MCP | [逐题记录](../benchmarks/retail_final/mcp-results.json)和[汇总](../benchmarks/retail_final/summary.json)分别统计任务、实际请求和业务数值。30 题中有一次模型提出越权查询，发往 Java 前被拒绝。工具选择 29/30，已发请求成功 35/35，213/213 数值与 SQL 一致。含仿真库存字段。[实验条件](../benchmarks/retail_final/README.md) |

## 经营专项

- [快照与逐字段对照](../benchmarks/retail_semantics/result.json)记录原始 1,067,371 行与去重 1,033,036 行。45 组 checks 共 225 项为真。contribution 下 sku 和 country 各 20 项相等，两个 matches_total 均为真。
- [问数明细](retail/final/text-to-sql.json)共 12 条，分别汇总 sql_correct、semantic_correct 得到 10 和 12。对两列 seconds 各取中位数，得到 5.33485 秒和 0.0324 秒。后者为 32.4 毫秒。Qwen 输入与输出合计 3,648 Token，语义路径合计 0。沿用[固定样本及字段定义](retail/final/ACCEPTANCE.md)，不把子集计为新增独立题。
- [11 月指标复核](retail/metric-audit.json)和[经营报告](retail/review.md)分别说明计算与展示。

## 真实服务与自动化

| 场景 | 结果与证据 |
| --- | --- |
| 飞书真实私聊 | [管理员](retail/final/feishu/private-chat-admin.json)三项完成，[普通用户](retail/final/feishu/private-chat-user.json)一项完成。[新版卡片](retail/final/feishu/demo-live-cards.json)单独记录 3 条受理和 3 条结果。 |
| 身份与权限 | [真实普通账号免密](retail/FEISHU_SSO.md)两次兑换成功。管理员审批演示为隔离环境，不列作真实 SSO。[普通账号权限结果](retail/final/feishu/ordinary-access.json)记录管理接口和交付被拒绝、其他账号资源不可见。 |
| 正式交付 | [脱敏回读凭证](retail/final/feishu/delivery.json)显示文档、Base 各一次尝试，正文可见文本匹配，7 个字段一致，目标和登记唯一。审批前画面仅说明操作入口。 |
| 本机启动 | [冷启动记录](retail/final/demo-startup.txt)使用 Windows、Python 3.12.3、Node 24.17.0，前后端端口为 5191 和 8051。重复启动复用机器人进程，重启可读取持久配置。 |
| 聊天工作台 | [已有运行记录](retail/CHAT_WORKBENCH.md)载明 Chrome 与真实本地 Qwen 验证、React 构建通过及主包超过 500 kB 的提示。全量 260 项通过，含 11 项聊天测试，自动化交付使用模拟环境。公开候选的隔离复测用时 114.44 秒。239、249 是不同阶段的全量记录，不累加。 |


### 可复现条件

[全量回归与模型依赖](retail/final/RELEASE.md) · [两次 DeepSeek 实测](retail/final/DEEPSEEK_LIVE_ACCEPTANCE.md)

对外数据保留统计值和判定。公开记录中的运行任务、子任务与请求追踪标识采用一致的别名，公共语料标注保留检索键，便于核对关联。自动化替身数据不计入真实 API 指标。
