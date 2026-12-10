# ResearchPilot：多技能、多智能体自主调研与分析平台

基于 Python、FastAPI、LangChain 和 LangGraph 构建的多智能体应用平台，支持技术选型、文献调研、企业经营分析及表格数据分析。

通过多智能体协作、Agent Skills、RAG、Function Calling、MCP 和 Docker Sandbox，实现从任务规划、资料检索、业务工具调用、数据计算到报告生成与引用校验的完整执行流程。

`Python` `FastAPI` `LangChain` `LangGraph` `Multi-Agent` `Agent Skills` `MCP` `Function Calling` `Docker Sandbox` `RAG` `BGE` `PgVector` `SQLite`

## 1. 项目展示

<img width="2505" height="1242" alt="image" src="https://github.com/user-attachments/assets/652beea8-207e-412a-8b6a-69a5d97b894e" />


基于 [DeerFlow](https://github.com/bytedance/deer-flow) 开源前端进行二次开发，支持研究任务管理、多智能体执行状态、技能选择、工具调用、报告预览、数据分析和历史评测展示。

## 2. 核心功能

| 功能 | 实现说明 |
|---|---|
| Multi-Agent | 基于 Supervisor-Worker 架构动态拆分任务，通过 LangGraph Send 和独立子图并行执行 |
| Agent Skills | 支持技能发现、动态路由、渐进式加载及技能版本恢复 |
| RAG | 支持 BM25、BGE 向量检索及混合检索，提供结构化证据和来源引用 |
| Function Calling | 模型自主选择业务工具并生成结构化调用参数 |
| MCP | 通过 Streamable HTTP 连接 Java ERP 服务，实现跨语言业务工具调用 |
| Docker Sandbox | 通过受限容器执行注册分析脚本，支持 CSV、Excel 数据计算和图表生成 |
| 预算控制 | 通过 SQLite 原子操作管理多智能体共享模型调用预算 |
| 任务恢复 | 结合 LangGraph Checkpointer 和子任务持久化，实现进程中断后的执行恢复 |
| 引用校验 | 核对来源 ID 与原文摘录，保留证据来源及校验结果 |

## 3. 应用场景

### 企业技术选型

对比 PostgreSQL + pgvector、Milvus 和 Elasticsearch 等技术方案，围绕检索能力、部署成本、维护难度和适用场景展开并行研究，生成具有证据依据的技术选型报告。

### 学术文献调研

基于已导入的论文和相关资料，完成研究方法比较、实验指标整理、证据分析及文献综述生成。

### 企业经营分析

通过 MCP 调用 Java ERP 提供的销售、库存、订单和销售排行工具，结合真实历史零售交易数据生成经营分析报告。

关联项目：[企业知识库与 ERP 智能问答平台](https://github.com/qianmu233/enterprise-rag-erp-assistant)

### 表格数据分析

支持上传 CSV 或 Excel 文件，通过 Docker Sandbox 执行注册的数据分析脚本，完成数值计算、数据汇总、趋势分析及图表生成。

## 4. 系统架构

```mermaid
flowchart TD
    U["用户研究任务 / CSV / Excel"] --> API["FastAPI"]
    API --> SK["Skill Registry / Router / Loader"]
    SK --> S["LangGraph Supervisor"]
    S --> W1["Worker 1"]
    S --> W2["Worker 2"]
    S --> WN["Worker N"]

    W1 --> T["检索与工具执行"]
    W2 --> T
    WN --> T

    T --> R["RAG 检索"]
    T --> M["MCP Client"]
    T --> B["Docker Sandbox"]

    R --> DB[("BM25 / BGE / PgVector")]
    M --> ERP["Java ERP MCP Server"]
    ERP --> SQL[("MySQL / Redis")]
    B --> F["统计结果 / 图表"]

    R --> E["证据汇总与去重"]
    M --> E
    F --> E

    E --> REV["Review 全局评估"]
    REV --> WR["Writer 报告生成"]
    WR --> V["Validator 引用与证据校验"]
    V --> O["研究报告 / 分析产物"]

    S -.-> P[("SQLite 共享预算与持久化状态")]
    T -.-> P
    REV -.-> P
```

系统保留单 Agent 基线及 Supervisor-Worker 多 Agent 执行模式，通过共享预算、独立子任务状态、持久化执行结果及检查点实现长任务管理。

## 5. 核心技术实现

### 5.1 多智能体工作流

使用 LangGraph Send 实现动态任务分发，每个 Worker 独立维护检索查询、证据和评估状态。主图负责结果合并、证据去重、全局评估和报告生成。

支持在证据不足时进行定向补充检索，并通过调用预算和执行边界限制重复研究。

### 5.2 Agent Skills 与上下文管理

采用标准 SKILL.md 格式封装不同业务场景的执行规则，支持技能注册、自动选择、显式选择及按需加载。

将技能信息和执行版本纳入任务状态，支持中断恢复后的技能复用。

### 5.3 MCP 跨系统工具调用

通过 MCP Client 动态发现 Java ERP 提供的业务工具，将工具名称、描述和参数结构提供给模型。

模型通过 Function Calling 选择工具，运行时执行参数及权限校验，再通过 MCP 获取真实业务数据。

支持销售查询、库存查询、订单查询及销售排行查询。

### 5.4 Docker Sandbox

通过注册的数据分析脚本完成确定性计算，减少模型直接进行复杂数值计算时产生的错误。

容器执行受到文件访问、资源及执行时间等约束，支持分析结果和图表产物导出。

单文件处理上限为20,000行，百万行数据处理通过分片和并行容器实现。

### 5.5 任务持久化与中断恢复

通过 SQLite 保存共享调用预算、子任务执行状态及已经完成的工具结果，并结合 LangGraph Checkpointer 恢复工作流。

恢复时复用已经持久化的子任务和工具结果，减少重复执行。外部调用与本地结果持久化之间仍存在故障窗口，不保证所有外部操作严格 Exactly-once。

## 6. 实验与工程成果

### 6.1 RAG 检索评测

知识库扩展至533篇公开技术文档，共13,648个文本分片。

在104道独立可回答检索题上，对比 BM25 与英文 BGE 向量检索：

| 指标 | BM25 | English BGE |
|---|---:|---:|
| Recall@5 | 65.38% | **75.00%** |
| MRR@5 | 50.70% | **59.10%** |

检索指标反映相关证据召回与排序效果，不等同于最终问答准确率。

### 6.2 MCP 跨系统经营分析

基于1,033,036条公开历史零售交易明细，使用真实 DeepSeek 模型开展30道经营分析与权限评测。

| 评测指标 | 实际结果 |
|---|---:|
| 模型工具选择正确 | **29/30** |
| 实际 MCP 调用成功 | **35/35** |
| 业务数值字段与独立 SQL 一致 | **213个字段** |
| 模型提出的越权查询 | 1次，已被运行时拦截 |

该实验验证了 Python Agent、MCP 协议及 Java 企业业务服务的跨系统集成能力。

### 6.3 Sandbox 表格数据分析对照实验

基于30道同源 CSV / Excel 对照任务：

| 指标 | 模型直接计算 | Docker 脚本计算 |
|---|---:|---:|
| 数值准确率 | 78.5% | **97.3%** |
| 总 Token 消耗 | 基线 | **减少35.7%** |
| 端到端 P95 | 0.91 s | 3.27 s |

引入确定性脚本后，数值准确率提升18.8个百分点，同时减少了 Token 消耗，但增加了端到端执行耗时。

### 6.4 百万行分片处理

| 指标 | 实际结果 |
|---|---:|
| 总处理行数 | **1,033,036** |
| 单文件行数上限 | 20,000 |
| 分片数量 | 52 |
| 并行容器数量 | 2 |
| 第一轮执行耗时 | **66.50 s** |
| 第二轮执行耗时 | **69.22 s** |
| 单容器内存峰值 | 约73 MiB |

行数、净销量和净金额均与独立 MySQL SQL 计算结果一致。

### 6.5 Agent Skills 渐进式加载

在6组真实模型配对任务中，两组技能路由均为6/6，完整任务均为4/6。

渐进式加载使输入 Token 减少0.77%，总 Token 增加1.30%。当前主要体现技能复用、按需加载及版本恢复能力，尚未证明显著的 Token 节省或任务质量提升。

### 6.6 系统可靠性与测试

- 完成157项自动化回归测试。
- 验证多智能体子任务级进程中断恢复。
- 验证 ERP MCP 工具结果的持久化与恢复复用。
- 验证 Sandbox 执行恢复及隔离限制。
- 完成真实 DeepSeek、Java ERP、Docker 分析及浏览器交互验收。

上述结果来自不同专项评测，不应混合解释为同一次实验的结果。

## 7. 技术栈

| 技术 | 用途 |
|---|---|
| Python / FastAPI | 后端服务与 HTTP API |
| LangChain / LangGraph | 模型交互、多智能体工作流及状态编排 |
| Pydantic | 结构化输出与数据校验 |
| Agent Skills | 技能定义、路由、按需加载 |
| Function Calling / MCP | 模型工具选择、跨系统工具发现及调用 |
| PostgreSQL / PgVector | 向量存储与语义检索 |
| BGE / BM25 / RRF | 文档检索与证据召回 |
| SQLite | 任务状态、原子预算、检查点及结果持久化 |
| Docker | 受限脚本执行及分片数据分析 |
| Pandas / Matplotlib | 数据计算与图表生成 |
| DeepSeek / Qwen / Ollama | 真实模型及本地模型适配 |
| DeerFlow | 开源前端组件及工作台二次开发 |
| pytest | 自动化测试及功能回归 |

## 8. 快速启动

### 环境要求

- Python 3.12
- Node.js
- Docker Desktop / Docker Compose（使用容器及相关服务时需要）
- PostgreSQL + PgVector（使用向量检索时需要）
- DeepSeek API Key 或本地 Ollama 模型（真实模型模式）

### Windows 一键启动

克隆项目：

```bash
git clone https://github.com/qianmu233/research-pilot.git
cd research-pilot
```

完成必要依赖及本地环境配置后，使用项目提供的启动脚本：

```text
data/skills-mcp-sandbox/启动ResearchPilot.bat
```

默认演示前端地址：

```text
http://127.0.0.1:5171
```

支持 Mock 离线演示、本地模型及真实模型配置。使用 ERP MCP 经营分析功能时，需要启动相应的 ERP 业务服务。

模型密钥及本地认证配置不包含在公开仓库中，需要自行配置。

具体依赖安装及环境配置以项目实际启动脚本和配置文件为准。


本项目的主要开发工作集中在多智能体编排、检索与证据管理、Agent Skills、MCP 集成、受限数据分析、任务恢复及系统评测。
