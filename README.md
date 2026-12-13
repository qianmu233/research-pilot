# 电商经营分析与企业知识协同智能体平台

**Enterprise Intelligence & Retail Analytics Agent**

## 项目简介

运营人员想知道“11 月销售额为什么变了”，往往需要先对齐财务口径，再分别核对商品、地区和客户数据，最后把结论整理成团队可用的报告。平台把这些步骤连接到同一个 Web 工作台和飞书入口。

电商经营助手是平台在零售场景的应用。企业知识问答、跨文档调研、业务工具调用与经营复盘共用身份、模型、任务和交付机制。用户可以在聊天中追问概念，用只读查询核对金额，再将需要多方证据的问题交给多个 Worker。

[运行画面](docs/assets/showcase/README.md) · [经营复盘样例](docs/retail/review.md) · [部署指南](docs/retail/LOCAL_DEMO.md) · [实验依据](docs/SHOWCASE_EVIDENCE.md)

## 核心功能

| 用户需求 | 系统如何处理 | 用户拿到什么 |
| --- | --- | --- |
| 解释代码、追问上一轮回答、阅读附件 | 取本会话历史，直接调用模型 | 流式回答、代码高亮、可搜索的对话 |
| 查询历史净销售额、订单数或商品排名 | 解析日期、维度和筛选条件，执行固定口径查询 | 指标卡、趋势与查询条件 |
| 分析销售波动、生成跨维度复盘 | Supervisor 拆解章节，Worker 读取同一快照并行计算 | 可追溯报告、执行过程和独立任务 |
| 从技术资料中核实结论 | 检索原文，筛选证据，校验引用 | 带出处的报告及待核实问题 |
| 在飞书发起任务并交付 | 绑定身份、异步处理，授权人审核发布版本 | 结果卡片、云文档和多维表格登记 |

## 系统架构

平台采用分层架构，将普通 AI 对话、确定性经营问数和复杂 Agent 任务分离处理，并通过统一身份体系、模型适配层和持久化机制连接企业知识检索、业务工具与飞书协同。

### 1. 系统总体架构

```mermaid
flowchart TB
    subgraph ENTRY["用户入口"]
        WEB["React Web 工作台"]
        FEISHU["飞书机器人<br/>长连接接收消息"]
    end

    subgraph ACCESS["接入与安全"]
        API["FastAPI API"]
        AUTH["身份认证与 RBAC<br/>账号、角色和数据范围校验"]
        EVENT["飞书事件处理<br/>身份映射 / 消息去重"]
        SSO["短时一次性 SSO 凭证<br/>浏览器免密兑换"]
    end

    subgraph ROUTING["请求分流"]
        ROUTER["Chat API 路由"]
        CHAT["普通多轮对话"]
        QUERY["确定性经营问数"]
        AGENT["复杂 Agent 任务"]
        KNOWLEDGE["企业知识问答 / 技术调研"]
    end

    subgraph CORE["核心能力"]
        MODEL["统一模型适配层<br/>Ollama / OpenAI 兼容 API"]
        RAG["RAG 检索<br/>BM25 + BGE + RRF"]
        SKILLS["Agent Skills<br/>技能匹配 / 按需加载"]
        GRAPH["LangGraph Supervisor<br/>Send 并行调度 Worker"]
        MCP["MCP 企业业务工具"]
        SANDBOX["Docker Sandbox<br/>注册脚本隔离执行"]
    end

    subgraph DATA["数据与持久化"]
        RETAIL["零售数据快照<br/>SQLite / 只读查询"]
        VECTOR["知识文档与向量索引<br/>可选 PostgreSQL / pgvector"]
        ERP["Java ERP 服务"]
        STATE["SQLite 持久化<br/>会话 / 任务 / Checkpoint / 记忆"]
    end

    subgraph DELIVERY["结果与交付"]
        RESULT["流式回答 / 指标卡 / 分析报告"]
        APPROVAL["人工审批与版本确认"]
        FEISHU_DOC["飞书云文档 / 多维表格"]
    end

    WEB --> API
    API --> AUTH
    AUTH --> ROUTER

    FEISHU --> EVENT
    EVENT --> AUTH
    EVENT --> SSO
    SSO --> WEB

    ROUTER --> CHAT
    ROUTER --> QUERY
    ROUTER --> AGENT
    ROUTER --> KNOWLEDGE

    CHAT --> MODEL

    KNOWLEDGE --> RAG
    RAG --> VECTOR
    RAG --> MODEL

    QUERY --> RETAIL

    AGENT --> SKILLS
    SKILLS --> GRAPH

    GRAPH --> MODEL
    GRAPH --> RETAIL
    GRAPH --> RAG
    GRAPH --> MCP
    MCP --> ERP
    GRAPH --> SANDBOX

    API --> STATE
    GRAPH --> STATE

    CHAT --> RESULT
    QUERY --> RESULT
    GRAPH --> RESULT
    MODEL --> RESULT

    RESULT --> WEB
    RESULT --> FEISHU
    RESULT -.->|正式交付时| APPROVAL
    APPROVAL --> FEISHU_DOC
```

### 2. 核心请求执行流程

系统根据用户请求的类型选择不同的执行路径，避免所有请求都进入复杂 Agent 工作流。

```mermaid
flowchart TB
    USER["用户问题 / 飞书消息"]
    AUTH["身份认证与权限校验"]
    ROUTER{"Chat API 请求路由"}

    USER --> AUTH
    AUTH --> ROUTER

    subgraph CHAT["普通 AI 对话"]
        HISTORY["读取当前会话历史"]
        CHAT_MODEL["调用已配置模型"]
        CHAT_OUT["流式回答"]
        HISTORY --> CHAT_MODEL --> CHAT_OUT
    end

    subgraph QUERY["确定性经营问数"]
        PARSE["解析日期 / 指标 / 维度 / 筛选条件"]
        SEMANTIC["统一业务语义层"]
        READ["只读查询零售数据快照<br/>无需 LLM 生成 SQL"]
        VALIDATE["指标口径与结果校验"]
        KPI["指标卡 / 趋势 / 查询条件"]
        PARSE --> SEMANTIC --> READ --> VALIDATE --> KPI
    end

    subgraph AGENT["复杂经营分析与复盘"]
        SKILL["匹配并加载零售 Agent Skill"]
        SUPERVISOR["Supervisor 规划分析任务"]
        SEND["LangGraph Send 并行分发"]
        WORKERS["销售 / 商品 / 地区 / 客户<br/>退货 / 波动分析 Worker"]
        RECON["统一快照计算与贡献核对"]
        REPORT["结构化经营复盘报告"]

        SKILL --> SUPERVISOR
        SUPERVISOR --> SEND
        SEND --> WORKERS
        WORKERS --> RECON
        RECON --> REPORT
    end

    subgraph RAG["企业知识问答与技术调研"]
        RETRIEVE["BM25 + BGE 检索"]
        FUSION["RRF 融合与可选重排"]
        GENERATE["结合检索证据生成回答 / 报告"]
        VERIFY["原文证据与引用核验"]
        KNOWLEDGE_OUT["带出处的回答 / 调研报告"]

        RETRIEVE --> FUSION
        FUSION --> GENERATE
        GENERATE --> VERIFY
        VERIFY --> KNOWLEDGE_OUT
    end

    ROUTER -->|普通聊天| HISTORY
    ROUTER -->|标准经营指标| PARSE
    ROUTER -->|复杂经营复盘| SKILL
    ROUTER -->|知识问答 / 技术调研| RETRIEVE

    subgraph DELIVERY["结果持久化与协同交付"]
        STORE["SQLite<br/>会话 / 任务 / 执行状态"]
        GATE{"是否需要正式交付？"}
        APPROVAL["人工审批与版本确认"]
        FEISHU_DOC["飞书云文档发布<br/>多维表格登记"]
    end

    CHAT_OUT --> STORE
    KPI --> STORE
    REPORT --> STORE
    KNOWLEDGE_OUT --> STORE

    REPORT --> GATE
    GATE -->|否| STORE
    GATE -->|是| APPROVAL
    APPROVAL --> FEISHU_DOC
```

**架构说明：**

- 普通聊天直接使用模型适配层，支持多轮上下文。
- 标准经营问数通过确定性业务语义层完成，不依赖 LLM 生成 SQL。
- 复杂经营任务通过 Agent Skills 和 LangGraph Supervisor-Worker 工作流执行。
- RAG 为企业知识问答及调研任务提供检索证据与引用核验。
- MCP 和 Docker Sandbox 分别提供外部业务工具调用及隔离计算能力。
- 飞书入口与 Web 共用业务身份和任务体系，正式报告经过人工审批后交付。

## 真实运行截图

### 对话与企业知识

<img src="docs/assets/showcase/multiturn-code.png" width="900" alt="本地 Qwen 根据上一轮 RAG 问题生成 Python 示例">

本地 Qwen 延续上文回答，代码块可复制。[聊天首页](docs/assets/showcase/home.png) · [历史重命名](docs/assets/showcase/history.png) · [企业知识问答引用](docs/assets/showcase/knowledge-answer.png)

### 经营问数与诊断

<img src="docs/assets/showcase/routing.png" width="900" alt="同一会话中的直接经营指标与复盘任务卡">

同一会话先展示指标，再以独立任务卡承接完整复盘。[经营概览](docs/assets/showcase/workbench-overview.jpg) · [交易指标卡](docs/assets/showcase/retail.png)

<img src="docs/assets/showcase/workbench-diagnosis.jpg" width="820" alt="商品和地区销售变化的正负贡献">

商品和地区分别展示增减贡献。[多智能体报告详情](docs/assets/showcase/report.png) · [复盘正文与统计周期](docs/assets/showcase/workbench-review.jpg)

### 飞书私聊与交付

| 问数受理与结果 | 波动贡献表 | 复盘摘要与审批状态 |
| --- | --- | --- |
| <img src="docs/assets/showcase/feishu-sales.png" width="250" alt="飞书问数"> | <img src="docs/assets/showcase/feishu-diagnosis.png" width="250" alt="飞书诊断"> | <img src="docs/assets/showcase/feishu-review.png" width="250" alt="飞书复盘"> |

[打开任务的免密入口](docs/assets/showcase/feishu-launch.png) · [普通用户进入本人报告](docs/assets/showcase/user-report.png) · [人工审批前的目标预览](docs/assets/showcase/approval.png) · [正式交付回读凭证](docs/retail/final/feishu/delivery.json)

## 多智能体工作流

1. **分流**。[聊天接口](research_pilot/chat_api.py)区分普通对话、标准问数、零售任务与通用调研。对缺少必要日期的经营问题提示补充条件。
2. **规划与并行**。调研分支基于问题分配子任务。零售分支按业务要求选择章节，通过 LangGraph `Send` 分发给 Worker。规则负责确定必需章节，可选模型仅调整优先级。
3. **核对与汇总**。调研分支检查声明和原文支持关系，证据缺口保留在报告中。零售分支检查快照来源并汇总各章节的确定性结果。
4. **恢复与复用**。SQLite Checkpointer 保存执行进度，聊天历史单独管理。长期记忆与执行经验经过审核后才供后续任务使用。任务绑定模型，切换模型不会改写已运行任务。

## RAG 知识检索

[检索层](research_pilot/retrieval.py)支持关键词检索和向量召回。BM25 适合精确术语，BGE 提供语义匹配，混合路径通过 RRF 合并排序并可进一步重排。用户可沿报告引用定位原文。零售指标说明使用[独立经营知识空间](research_pilot/retail_knowledge.py)，避免把技术文档中的示例当作经营数据。

## MCP 企业业务工具

[Python MCP 客户端](research_pilot/erp_mcp.py)连接外部 Java ERP，读取工具定义及参数 Schema。模型提出销售、排行、订单或库存查询，运行时校验工具白名单、参数和业务范围，服务端继续执行授权。ERP 联调需要单独运行的服务。[接入指南](docs/ERP_MCP_INTEGRATION_ZH.md)

## Agent Skills

[Skill Registry](research_pilot/skill_registry.py)读取技能元数据，选中后再加载执行说明和所需资源。[零售技能](research_pilot/retail_skills)覆盖销售、商品、客户、波动诊断与复盘。技能描述提供业务步骤，访问权限由后端执行。

## Docker Sandbox 数据计算

上传 CSV 或 XLSX 后，文件分析分支可在受限容器内执行注册脚本，生成统计结果与图表。只读输入、网络隔离、资源上限和执行超时约束计算范围。[隔离设计与运行条件](docs/DATA_SANDBOX_ZH.md)

## 电商经营分析

**示例问题**　分析 2011 年 11 月相比 10 月的销售变化，找出主要商品和地区贡献。

- 11 月净销售额 **£1,456,145.80**，较 10 月增加 **£386,777.57**。净额保留退货、取消等带符号调整。
- 有效订单 **2,769** 张。正向成交客单价 **£543.1083**，分子是正向成交额 £1,503,866.78。直接使用净额会得到不同口径。
- 商品、地区和客户可以分别解释同一总额变化。各维度内部核平，各维度间不能叠加。贡献分析定位变化来源，库存、广告等原因仍需额外证据。
- 客户分析覆盖复购与 RFM 分群。缺失客户标识的交易保留在总体交易统计中，不用于识别个人复购。

[指标与数据准备](docs/retail/IMPLEMENTATION.md) · [业务计算](research_pilot/retail.py) · [复盘工作流](research_pilot/retail_graph.py)

## 飞书机器人与企业协同

飞书长连接收到消息后，以租户和用户身份查找授权账号，先返回受理状态，再异步推送结果卡片。群聊还需单独授权。飞书原生私聊与 Web 聊天历史分别保存，授权账号可查看对应任务及报告。

[免密入口](docs/retail/FEISHU_SSO.md)使用短时、一次性凭证。首次使用需在原私聊确认浏览器，兑换后沿用本地账号权限。普通用户不能借用管理员云端额度。回环地址只适用于运行工作台的设备。

[正式交付服务](research_pilot/feishu_delivery.py)冻结报告版本和发布目标，人工确认后创建云文档并登记 Base。两个步骤分别持久化，已有文档可续办登记，远端结果未知时先核对再处理。

## 关键实验成果

**[DeepSeek 经营复盘实测](docs/retail/final/DEEPSEEK_LIVE_ACCEPTANCE.md)**　一次结构化生成和一次六章经营复盘共发出两次请求，均返回成功，共 452 Token。复盘任务用时 1.234 秒。模型将商品和地区排在销售汇总之前，六个 Worker 在本地读取同一快照并核平变化金额。此处使用 Python 内部工作流显式绑定 DeepSeek。Web 复盘默认规则规划，可选本地 Ollama。

**模型选择**　日常对话优先使用本机 Ollama。截图中的多轮对话使用真实 Qwen。具备管理员权限且后端已配置时可在支持的聊天或调研入口选择 DeepSeek。Mock 用于离线演示和错误分支测试，不计入真实调用。

| 数据与条件 | 结果 |
| --- | --- |
| [技术检索独立集](benchmarks/retrieval_resume_v1/summary.json) · 533 篇文档、13,648 个切片 | 108 道新题中 104 道有标注。BM25 与英文 BGE 的 Recall@5 分别为 **65.38% 和 75.00%**，CPU P95 分别为 38.22 和 99.56 ms |
| [DeepSeek 与 Java ERP](benchmarks/retail_final/summary.json) · 30 道任务 | 工具选择完全匹配 **29/30（96.7%）**，实际请求 **35/35** 成功，返回数值 **213/213** 与独立 SQL 一致 |
| [12 道同题问数](docs/retail/final/text-to-sql.json) · 本地 Qwen 自由 SQL 与固定语义查询 | 正确率 **83.33% → 100%**，P50 **5.335 秒 → 约 32 毫秒**，模型 Token 总量 **3,648 → 0** |
| [历史快照与独立 MySQL](benchmarks/retail_semantics/result.json) | 45 组查询 **225/225** 个字段一致，商品和国家贡献各 20 项，共 **40/40** 一致 |
| [真实飞书私聊和交付](docs/retail/final/ARCHIVE.md) | 管理员 3/3、普通用户 1/1。独立卡片场景 3/3，普通用户免密兑换两次成功。正式报告正文匹配，Base 七个字段一致 |

12 题对照衡量两条完整执行路径，包含模型生成和本地缓存等差异。该结果适用于上述标准指标样本，复杂调研与报告生成有独立的执行成本。

## 技术栈

| 层次 | 实现 |
| --- | --- |
| 工作台与 API | React、Vite、FastAPI、Pydantic |
| 模型与编排 | Ollama、OpenAI 兼容接口、LangGraph、Agent Skills |
| 检索与数据 | BM25、BGE、RRF、可选 PostgreSQL / pgvector、SQLite |
| 业务与协同 | Java ERP MCP、只读 SQL、Docker、飞书 SDK 与 CLI |

## 本地启动

### Windows 工作台

准备 Python 3.11 或 3.12、Node.js 20.19+ 或 22.12+ 与 npm。在仓库根目录执行以下命令。首次安装可按提示创建专用虚拟环境。

```bat
scripts\setup_local_environment.bat
scripts\run_local_first.bat
```

启动器检查 Ollama、前端依赖和服务就绪状态。默认工作台地址为 http://127.0.0.1:5180/ ，后端端口为 8040。以终端实际输出为准。选择已安装的本地聊天模型即可对话。固定问数只依赖零售快照。

- **账号与配置**　首次本机演示按登录页提示进入，及时修改初始密码。自定义部署使用 `scripts\init_admin.bat` 初始化首个管理员。保留已有工作区和配套配置。全新安装可由启动器生成 `.env.local-first`。自定义配置使用 `RESEARCH_SKILLS_CONFIG` 指定，参见[配置示例](.env.example)。
- **零售数据**　已有快照时设置 `RESEARCH_RETAIL_SNAPSHOT`。若已在兼容的 ERP MySQL 中导入公开数据，在项目虚拟环境安装 `python -m pip install -e ".[retail-import]"`，按[只读导出说明](docs/retail/IMPLEMENTATION.md)配置专用账号，再运行 `python -m scripts.build_retail_snapshot`。默认输出 `data/retail-uci.sqlite3`。重启工作台启用。
- **可选服务**　向量检索需要匹配的 BGE 模型和 pgvector。ERP 工具需要外部 Java 服务。文件计算需要 Docker 及分析镜像。云端模型由管理员在后端单独配置。

### 飞书入口

在飞书开放平台自行创建企业自建应用，开启机器人能力和必要消息权限，配置长连接与接收消息事件。按[飞书配置指南](docs/retail/FEISHU_SETUP.md)完成应用发布和授权。在工作台已有可用账号后，用同一 Windows 用户和工作区运行以下命令。

```bat
python -m pip install -e ".[retail-bot]"
scripts\run_retail_bot.bat configure
scripts\run_retail_bot.bat bind
```

配置工具通过隐藏输入接收应用凭据，Windows DPAPI 保护本机配置。首次绑定需在原私聊完成确认。正式交付另需飞书 CLI 用户授权和指定发布目标。

| 操作 | 命令 |
| --- | --- |
| 单独启动已配置的机器人 | `scripts\run_retail_bot.bat` |
| 一键启动工作台和机器人 | `scripts\run_retail_demo.bat` |
| 仅停止机器人 | `scripts\run_retail_bot.bat stop` |
| 停止当前工作树管理的服务 | `scripts\stop_retail_demo.bat` |

### 常见问题

- **工作台没有零售入口**　核对快照路径、文件可读性和启动配置。原始 Excel 不能直接替代 SQLite 快照。
- **端口被占用或历史任务为空**　先确认 `DEMO_FRONTEND_PORT`、`RESEARCH_PORT` 与 `RESEARCH_DATA_DIR`。已有数据库应配套使用原配置。
- **手机打不开工作台链接**　回环地址指向手机自身。可在手机查看卡片或已获授权的飞书云文档。
- **机器人未配置**　可以单独运行 Web 工作台。详见[启动与故障排查](docs/retail/LOCAL_DEMO.md)。

## 测试说明

在项目虚拟环境中运行。下方三个下载命令仅在缺少固定资源时使用，已有完整缓存可直接复用。模型资源不随仓库分发。部分联调用例固定读取 data/models 并访问本机 15432 端口的演示库，请先按 [测试环境说明](docs/retail/final/RELEASE.md) 确认专用实例。完整测试前请准备[中文向量模型](docs/PHASE61_CHINESE_EMBEDDING.md)、[检索测试依赖](docs/PHASE6_CHINESE_RETRIEVAL.md)和独立的测试数据库。使用 `RESEARCH_TEST_POSTGRES_DSN` 指向专用测试实例，避免连接业务库。

```bat
python -m pip install -e ".[dev,skills,mcp,vector,retail-bot]" jsonschema
python scripts/download_embedding.py --model BAAI/bge-small-en-v1.5
python scripts/download_embedding.py --model BAAI/bge-small-zh-v1.5
python scripts/download_chat_tokenizer.py
python -m pytest -q tests/test_chat_workbench.py tests/test_feishu_sso.py
python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

[完整依赖环境回归](docs/retail/final/RELEASE.md) **260 项通过，114.44 秒**，覆盖聊天、模型契约、任务恢复、向量检索、权限与交付。自动化测试包含受控替身，独立于真实模型与飞书验收。[React 生产构建](docs/retail/CHAT_WORKBENCH.md)通过，主包有体积提示。

## 项目目录

| 目录 | 内容 |
| --- | --- |
| [frontend/src](frontend/src/) | 聊天、经营分析、模型选择及管理控制台 |
| [research_pilot](research_pilot/) | API、工作流、检索、模型适配、业务工具和持久化 |
| [scripts](scripts/) | 启动、数据准备、诊断及实验工具 |
| [benchmarks](benchmarks/) | 评测样本、检索排名和业务对照结果 |
| [tests](tests/) | 自动化回归和受控故障测试 |
| [docs/retail](docs/retail/) | 指标口径、协作流程与真实联调记录 |

## 数据集来源及许可

Daqing Chen 的 [UCI Online Retail II](https://doi.org/10.24432/C5CG6D) 按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用。数据覆盖 2009-12-01 至 2011-12-09，原始 1,067,371 行，经八字段完全去重得到 **1,033,036 行**历史交易明细。项目对交易做聚合与可视化，末月只覆盖部分日期。ERP 仿真库存单独标识。

项目代码采用 [MIT](LICENSE)。参见[前端上游许可](frontend/LICENSE.upstream)及[第三方声明](THIRD_PARTY_NOTICES.md)。运行数据库、私有配置、企业服务和模型权重由使用者自行准备。
