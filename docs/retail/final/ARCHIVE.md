# 经营助手实验与验收索引

## 真实飞书验收

在飞书测试企业私聊，管理员实际发起经营问数、销售波动诊断和六章经营复盘，3 条消息均收到受理与结果。另以独立普通账号发起一次经营问数，结果只写入该账号的任务库，模型调用为零。普通账号可执行经营查询。直接读取管理员用户列表和交付接口返回 403，访问其他账号的报告与任务返回 404。 [管理员的逐项记录](feishu/private-chat-admin.json) · [普通账号的事件及任务记录](feishu/private-chat-user.json) · [权限回查](feishu/ordinary-access.json)

一份已审批的 2011 年 11 月经营报告完成云文档发布和 Base 登记。回读时，远端可见正文与审批冻结正文一致，Base 7 个字段一致，目标目录和 Base 都只找到一份匹配记录，两个步骤各有一次写入尝试。回读是只读操作。 [审批界面](../../assets/retail/approval.png) · [脱敏交付凭证](feishu/delivery.json)

测试应用 App Secret 通过飞书后台轮换，在本机隐藏输入后重启监听，SDK 鉴权和真实私聊通过。云文档交付使用单独的 CLI 用户授权。真实群聊仍待验证。 [配置指南](../FEISHU_SETUP.md)

## 零售专项实验

- **指标正确性**。在同一 UCI 快照下，45 组周期和国家筛选使用独立 MySQL 查询作为参照。逐字段核对 225 个指标值，另核对 40 项贡献及客户、RFM、退货统计。日期范围取左闭右开，金额统一 GBP。 [原始对账](../../../benchmarks/retail_semantics/result.json) · [指标定义](../IMPLEMENTATION.md)
- **问数和复盘对照**。两组问数共用 12 道题及独立 MySQL 结果。复盘的顺序、规则并行和 Qwen 规划并行共用 3 道题。公开结果保留首次 SQL 执行的失败样本及本地模型冷加载。 [测试条件与复算说明](ACCEPTANCE.md) · [问数明细](text-to-sql.json) · [复盘明细](workflows.json)
- **全量自动化回归**。239 项通过，覆盖任务恢复、权限、消息去重、审批、交付幂等及异常恢复。公开版既有全量测试依赖本地缓存和测试 PgVector。 [最终回归日志](feishu/pytest.txt) · [公开快照环境说明](RELEASE.md) · [安全用例](SECURITY.md)

复算指标时，按部署说明准备专用只读 MySQL 账户及标准去重快照。运行 `python -m scripts.evaluate_retail_semantics` 会写回 `benchmarks/retail_semantics/result.json`，建议在隔离实验工作区执行。该脚本读取默认快照路径及进程中的 MySQL 配置。 [数据准备](../IMPLEMENTATION.md#数据与部署)

## 历史实验

- **通用 RAG 检索**。CPU 上比较同语料、同题集的多种检索方式，保留逐题排名、分组质量和延迟。237 项及更早的测试数出现在各自冻结记录中。 [240 道查询的复现步骤](../../../benchmarks/retrieval_resume_v1/README.md) · [早期检索口径](../../../benchmarks/zh_retrieval_v1/README.md)
- **工作流、Skills 和文件 Sandbox**。旧 ERP MCP 与 Qwen 调研实验有独立语料、运行配置和限制。 [调研工作流基准](../../../benchmarks/multi_agent_v1/README.md) · [Skills 与零售文件验收](../../../benchmarks/retail_final/README.md)
- **完整实验档案**保存在本地开发树。公开快照保留复算脚本、输入规格、去标识的排名/结果和验收汇总。运行数据库、历史平台回执和技术文档下载副本由部署者自行管理。 [第三方声明](../../../THIRD_PARTY_NOTICES.md)

## 图片来源

[展示素材清单](../../assets/retail/README.md)给出截图对应的实际任务和脱敏处理。
