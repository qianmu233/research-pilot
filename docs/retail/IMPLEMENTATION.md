# 经营分析实现与验收

## 数据与部署

1. 使用已有 UCI Online Retail II 的 Java ERP MySQL 导入。安装项目可选依赖 `python -m pip install -e ".[retail-import]"`。以专用 MySQL **SELECT 账号**在当前进程注入 `RETAIL_SNAPSHOT_MYSQL_PORT`、`RETAIL_SNAPSHOT_MYSQL_USER`、`RETAIL_SNAPSHOT_MYSQL_PASSWORD`。导出固定公开数据集 ID，不接受任意 SQL。
2. 在项目根目录运行 `python -m scripts.build_retail_snapshot`。默认写入 Git 忽略的 `data/retail-uci.sqlite3`。可用 `--out` 指定新路径。已有快照不会覆盖。若使用其他位置，设 `RESEARCH_RETAIL_SNAPSHOT` 为该文件的绝对路径。
3. 运行 `scripts\run_local_first.bat`。快照缺失时原工作台可用，零售入口在数据就绪后重启启用。导出验证使用本机已有隔离 ERP 副本及只读事务，没有重新下载数据或重导 ERP。分析运行仅针对不可变快照读取。

| 证据 | 实测 |
| --- | --- |
| 数据集 | uci-v1-full-572e36277c2390fb |
| 原始 ZIP 与数据库一致的 SHA-256 | 572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb |
| 导出聚合口径 | 1,067,371 原始行，1,033,036 去重行；53,628 张发票，5,304 个 SKU |
| 日期与净额 | 2009-12-01 至 2011-12-09；全期 £18,855,533.698 |
| 数据署名 | Daqing Chen, Online Retail II, UCI Machine Learning Repository，[DOI](https://doi.org/10.24432/C5CG6D)，CC BY 4.0 |

快照保留交易行与 ERP 发票关系、国家、SKU、数量和取消标记。客户编号仅在本地统计使用，响应及卡片只呈现汇总或单次分析内匿名序号。原数据库导入按发票、商品、商品描述、数量、日期、单价、客户和国家八字段去重。CSV/XLSX 单独使用原 Sandbox 与 SQL Copilot。

## 指标字典

时间交集为 `[start,end)`。默认分析 2011 年 11 月。所有过滤使用绑定参数，时间窗口、前后周期与 Top-K 由 Pydantic 校验，执行超时 15 秒。

| 指标 | 公式和范围 |
| --- | --- |
| 净销售额 | 数量 × 单价的带符号合计，保留取消和负数量。金额存储单位为 0.0001 GBP |
| 有效订单 | 按不同发票计数。发票未取消，至少一条正数量、正价格交易。过滤后计数 |
| 正向成交客单价 | 非取消有效发票中正数量、正单价行金额 ÷ 有效发票数。分母为零返回空值。净销售额保留带符号调整，两种金额口径分别展示 |
| 件数 | 带符号数量；商品净额排名和销量排名分别提供 |
| 活跃客户、复购率 | 有效订单中已识别客户。复购要求周期内两张不同有效发票，分母是活跃客户 |
| 新老客 | 相同筛选条件下，当前期之前已有有效订单的客户为老客，受数据起点限制 |
| RFM | 观察日取区间结束日，R 从最后一次有效消费起算，F 为不同有效发票，M 为正向成交额。R 按 ≤30、≤90、>90 天，F 按 ≥5、≥2、其他，M 按 ≥500、≥100、其他 GBP，分别计 3、2、1。总分 ≥8 为高价值，≥6 为潜力，其余待维护 |
| 环比、同比 | 净差额 / 参考期净额，基准为零或负值、空周期及截尾不可比时不给增长率。2011 年 12 月仅覆盖 1–9 日 |
| 商品、地区、客户贡献 | 两期分组并集，缺项补零，计算各成员净额变化。客户缺失项独立保留，每个维度各自与总差额核对 |
| 退货及取消 | 取消发票或负数量，集合去重，另列取消发票数。该历史集无法可靠拆分物流退货状态与取消原因 |

MCP 原 `query_sales` 的发票数是发票总数，不能用作有效订单的同义指标。新增固定 SQL 用于分组汇总、客户分群和完整差额核对。现有 Java 服务和 SQL Copilot 接口均沿用。

## 代码与安全边界

- `retail.py` 解析有限中文业务表达和年月，支持结构化筛选及无答案处理。`retail_api.py` 提供直接查询、指标检索和任务提交，使用原账号中间件和任务身份。
- `retail_skills` 的五项技能由原 Skill Registry 校验、版本锁定和加载。经营意图决定技能，技能文本与模型输出不产生权限。复盘在既有 LangGraph 中按业务章节并行查询，使用原任务表、Checkpoint、预算和恢复入口。可选择一次本地模型规划章节优先级，程序保留全部必需章节。
- `retail_knowledge` 的指标、客户及贡献三篇方法资料使用独立 CorpusIndex/BM25，检索和引用不混入技术语料。原 BGE、PgVector、混合检索和技术文档索引适用于原任务。零售资料未单独构建向量索引。
- 经营快照仅接受固定 SQL，数据库 URL 不传给模型，客户编号不出库到飞书。用户问题、业务技能和工具数据均不能转换成任意 SQL 或飞书权限。复盘模型固定使用本机 Ollama。技术调研、Sandbox 和付费模型的权限仍由原入口执行。
- 飞书交付复用原来绑定目标、内容哈希、版本、状态及确认凭据的流程。真实写入需要本地账号在工作台审批。经营复盘的已审批交付及回读见 [最终验收](final/ARCHIVE.md)。

## 飞书机器人

最小权限、应用创建、账号映射及执行步骤见 [飞书接入](FEISHU_SETUP.md)。

需要独立的企业自建应用，CLI 的 user 凭据用于资料与发布流程。机器人通过官方 Python SDK 连接飞书。

1. 在企业自建应用打开机器人能力并命名为「经营分析助手」。事件订阅选「使用长连接接收事件」，订阅 `im.message.receive_v1`。按控制台提示启用读取机器人单聊消息以及机器人发送消息权限。需支持群消息时再申请群内 @ 相关权限。设置应用可用范围后发布。 [官方长连接文档](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events) · [官方 SDK](https://github.com/larksuite/oapi-sdk-python)
2. 安装 `python -m pip install -e ".[retail-bot]"`。使用受保护的本机环境注入 `RESEARCH_RETAIL_BOT_APP_ID`、`RESEARCH_RETAIL_BOT_APP_SECRET`、`RESEARCH_RETAIL_BOT_TENANT` 和 `RESEARCH_RETAIL_BOT_BINDINGS`。绑定值是 JSON 对象，键为本应用的用户 open ID，值为原账号库中已启用的账号 ID。由操作者在本机核实映射后设置，严禁发送密钥或配置文件到公开渠道。
3. 双击 `scripts\run_retail_bot.bat`，或明示 `RESEARCH_RETAIL_BOT=1` 后统一启动。连接失败不影响 Web。默认只处理私聊。群聊另设 `RESEARCH_RETAIL_BOT_GROUPS` 为获授权群 ID 列表，并设 `RESEARCH_RETAIL_BOT_OPEN_ID` 校验真实 @。仅专门获准接收该公开数据的群可加入列表。
4. 事件回调只校验并写入独立本地队列，按消息唯一 ID 去重。后台重新检查账号状态并创建同一类型的零售任务，使用确定性任务 ID 防止因重投重复创建。卡片通过原消息回复，展示汇总和本地任务编号。审批在原工作台完成。发送异常记为失败，无法确认远端状态时需人工检查，避免重新发送重复结果。
5. 真实私聊及工作台交付结果见 [最终验收](final/ARCHIVE.md)。卡片仅回传摘要及本机任务指引，审批在工作台完成。群聊仍待真实联调。

## 公开资料与设计参考

- Shopify Sidekick 的经营问答与图表应用于概览和快捷问题。 [官方文档](https://help.shopify.com/en/manual/ai-powered-tools/sidekick/help-and-guidance)
- Quick BI 小Q的多周期诊断思路用于商品、地区贡献及独立对账。 [官方文档](https://help.aliyun.com/zh/quick-bi/user-guide/chat-bi-overview)
- Databricks Genie 的业务上下文及基准题用于指标注册和独立 SQL 核对。 [官方文档](https://answers.databricks.com/databricks-genie)
- Data-Analysis-Agent 提供问数到图表的交互参考，DA Multi-Agent Workflow 与 cross-border-ai-platform 提供电商数据治理及飞书闭环参考。 [Data-Analysis-Agent](https://github.com/Zafer-Liu/Data-Analysis-Agent) · [DA Multi-Agent Workflow](https://github.com/liuchaoqi-7/DA_Multi_Agent_Workflow) · [跨境运营平台](https://github.com/lbh1nb/cross-border-ai-platform)
- ai-presales-via-feishu-cli 与 lark-workflow-feishu-cli 提供技能组织和文档交付参考。 [售前技能](https://github.com/jasonshao/ai-presales-via-feishu-cli) · [飞书工作流](https://github.com/liangdabiao/lark-workflow-feishu-cli)
- DB-GPT、DeerFlow 与 WeKnora 用于检查数据交互、编排和知识空间的组织方式。零售实现沿用本项目的 SQL、LangGraph 和 RAG 组件。 [DB-GPT](https://github.com/eosphoros-ai/DB-GPT) · [DeerFlow](https://github.com/bytedance/deer-flow) · [WeKnora](https://github.com/Tencent/WeKnora)

未引入这些参考项目的第三方源码。

## 实验和公开发布

- [45 组实测数据](../../benchmarks/retail_semantics/result.json) 用 `scripts/evaluate_retail_semantics.py` 复算。225 个字段经独立 MySQL 验证一致，另核对 40 项贡献、活跃及复购客户计数、3 档 RFM 与退货。2011 年 11 月有 540 名复购客户，复购率 32.45%。RFM 高价值、潜力、待维护依次为 350、1,238 和 76 人。这是确定性指标正确性评估，未进行通用 Text-to-SQL 与语义层各 45 次的 LLM 公平对照。
- [ERP 工具记录](erp-crosscheck.json) 来自现有 Java 服务真实调用。工作台复盘查询使用分析快照，MCP 调用于独立交叉核对。
- [同题规划对照](planner-pair.json) 仅 1 对。规则方案与 Qwen 方案的六章业务数值及 4 条来源完全相同，均完整。Chrome 观测耗时约 1.53 秒和 32.44 秒，输入加输出 Token 分别为 0 和 217。保留规则规划为默认。
- [本地模型和并行阶段](review-run.json)、[复盘报告](review.md)、[交付预览状态](delivery-preview.json)。预览留待后续审批，远端写入次数为零。
[公开版本核对](final/RELEASE.md)


## 安全回归

| 场景 | 验收 |
| --- | --- |
| 未授权飞书账号、错误租户、群未 @、重复消息 | 离线事件测试拒绝，授权群且 @ 的合规事件可落队列 |
| 请求密钥、无明确日期的相对月份、缺失业务指标 | 解析拒绝并请求澄清 |
| 固定查询参数、SQLite 数据写入 | 测试确认筛选值按字面匹配，快照连接拒绝写入 |
| 用户付费额度、历史数据隔离 | 全量套件中的原模型和账号权限回归通过 |
| 飞书重复确认、报告版本和交付恢复 | 原飞书测试通过，真实新报告仅预览 |
| 单次真实 Qwen 复盘和固定查询 | Chrome 发起，记录 1 次模型调用及六个实际章节 |
| 初版零售回归 | 237 项通过，包含既有 232 项与当时新增 5 项。 [历史日志](pytest.txt) |
