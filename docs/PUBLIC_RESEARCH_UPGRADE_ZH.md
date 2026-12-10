# ResearchPilot 公开资料升级验收

## 版本、范围与基线

本地项目为 `E:\codeplace\llm-agent\research-pilot`，远程为 [qianmu233/research-pilot](https://github.com/qianmu233/research-pilot)。审计起点为 `feature/multi-agent-research` 上的 `205d86a`，审计时的本地 `origin/main` 跟踪引用为 `4726e2a`。原工作树有 12 个修改文件与 5 个未跟踪文件。升级分支 `feature/real-research-upgrade` 在 `data/real-research-upgrade` 独立工作树中开发。提交 `469347f` 将既有工作台相关代码、测试和说明纳入该支，保留原工作树的文件和原分支。原快照的已跟踪差异存放在原项目 `data/upgrade-baseline.patch`。

| 核查项 | 现有能力 | 本轮验证与变更 |
| --- | --- | --- |
| LangGraph | 五节点单 Agent、Supervisor、Send 并行 Worker、Review 补查 | 固定方案也通过原主图调度，C/D 用同一路径仅切换补查上限 |
| 检索 | 词面检索，英文 384 维与中文 512 维 BGE，PgVector 分集合 | 增加固定提交语料、SQLite FTS5、RRF、词项重排和双语对照 |
| 引用 | ID 白名单、摘录锚定、报告结构校验 | 加入许可证、版本、原文行锚点和评测参考核查 |
| 持久化 | SQLite WAL、主图 checkpoint、Worker 游标、原子调用账 | 加入协作式取消、跨连接竞争验证，单与多模式共享有界 I/O 池 |
| HTTP | 本地 API、任务历史、文件接口、报告与恢复 | 增加 `/api/corpus`、取消、预算、检索耗时及公开资料专用工作台 |
| Provider | Mock、Ollama/Qwen、DeepSeek 结构化输出 | 本轮使用现有 CPU Qwen。DeepSeek 付费记录沿用历史文档作为历史证据 |

原工作树首次在容器关闭和回环限制条件下得到 108 通过、12 失败、7 错误。专用数据库启动并允许回环测试后，同一基线 **127 通过**。升级后的完整回归 **133 通过**，覆盖新增语料版本和引用、RRF、产品定位、固定多 Agent、SQLite 跨连接预算竞争、取消。回归包含真实 TCP HTTP、既有 PgVector 验证、LangGraph 多 Worker、超时、模型异常、单和多 Agent 独立进程崩溃恢复。这套自动化崩溃回归使用确定性测试模型。

## 架构与状态流

```mermaid
flowchart TD
    I[固定提交的官方文档] --> N[清洗、内容去重、原文行号]
    N --> K[(SQLite FTS5 与文档目录)]
    N --> V[(独立 PgVector 集合)]
    API[FastAPI 任务与轨迹] --> A[单 Agent 五节点图]
    API --> S[固定计划或动态 Supervisor]
    S --> D[LangGraph Send]
    D --> W1[Worker 子图 A]
    D --> W2[Worker 子图 B]
    W1 --> M[证据合并与 Review]
    W2 --> M
    M -->|允许补查且有新查询| D
    M --> P[报告与引用校验]
    A --> P
    A --> R[关键词、向量或 RRF]
    W1 --> R
    W2 --> R
    R --> K
    R --> V
    A -. 调用预占 .-> B[(SQLite 调用账)]
    W1 -. 调用预占 .-> B
    W2 -. 调用预占 .-> B
    M -. 检查点 .-> C[(SQLite Checkpointer)]
    W1 -. 检索与评估游标 .-> B
    W2 -. 检索与评估游标 .-> B
```

API 并发入口最多同时调度四个任务。任务内由 LangGraph 控制 Worker 并行，所有单、多 Agent 结构化模型和检索共用 Runtime 的有界 I/O 池。SQLite 以 `BEGIN IMMEDIATE` 原子预占调用，每次尝试留下阶段、状态、用时和实际返回的用量。达到调用预算或任务绝对时限后，保留已有证据并通过现有报告路径展示缺口。取消会持久化终态并阻止后续调用和发布，已交付提供方的请求可能继续运行。取消任务不能手动恢复。

初次向量建库与 Qwen 评测共用 SQLite 时发现写锁竞争。向量编码与 PgVector I/O 已移到 SQLite 发布事务外，目录发布仍原子完成。检索仅使用当前 SQLite 目录中已发布的向量文档，失败或替换遗留的向量行不会入选。评测运行使用稳定语料副本，杜绝试验过程中版本切换。早期另一次试跑发现 Windows PowerShell 输入编码损坏中文题面，已改用 UTF-8 写入并在运行前验证正则，相关输出不计入对照。

## 硬件、成本与计量

复用本机 Python 3.12、中文 BGE 权重、已下载 Qwen GGUF 和专用 PgVector 容器。RTX 5060 Laptop 8 GB 在审计时已被占用一部分，本轮使用 Ryzen 9 8945HX CPU 执行 BGE 和 Qwen。Ollama 0.40.6 本地冒烟响应为 HTTP 200，提供方记录 15 输入、2 输出 Token，`/api/ps` 返回 `size_vram=0`。未下载新大型权重。审计时 C 盘与 E 盘分别约余 29.8 GiB 和 24.4 GiB。

本轮模型 API 费用为 0。CPU 时间与耗电未计量。DeepSeek Flash 的官方峰值价按百万 Token 计为缓存命中输入 0.006 美元、未命中输入 0.30 美元、输出 1.20 美元。当前无为本轮提供的 API 密钥，未启动付费对照。任务预算计入应用预占尝试次数，包括失败请求，不能充当提供方扣费硬上限。超时、网络错误和进程崩溃的应用用量可能缺失，提供方仍可能计费。旧非结构化 OpenAI 入口沿用旧行为，首轮真实对照使用有持久账的结构化模式。 [DeepSeek 官方模型与计价](https://api-docs.deepseek.com/quick_start/pricing/)

## API 与演示验收

通过仓库内 `scripts/run_public_demo.bat` 启动本地服务。使用完整本地 Chrome 引擎和独立测试配置访问工作台，提交默认调研题后实际完成任务，返回进度、模型账、报告以及带固定提交和行号的官方来源。页面选择遵循验收环境的本地 Mock 配置。真实 Qwen 使用同一 Runtime 和独立评测入口。浏览器连接插件不可用，浏览器验收通过本地自动化测试完成。 [服务与浏览器原始记录](../benchmarks/public_research_v1/browser-acceptance.json)

同日使用独立数据目录运行原 `01_启动ResearchPilot.bat`。Mock 案例正常结案，完成 3 个子任务并记录 8 次调用预占。原工作台入口在仓库外的共享演示目录中，升级分支增加项目内入口。API 默认面向单实例、回环演示。服务进程间的自动调度和提供方 exactly-once 请求仍未实现。

## 真实 Qwen 四方案对照

使用同一份 115 篇语料、关键词检索、Top-3、最多 8 次模型尝试和 450 秒任务时限，对向量数据库选型与异步 AI 任务恢复各运行 A、B、C、D。真实调用使用本机 Qwen3 4B Instruct 2507 Q4_K_M，提供方为 Ollama 0.40.6。原始结果标识模型 GGUF、tokenizer revision、资料和题集哈希。四组统一题面、范围和评分。A 沿用单 Agent 的报告 Schema，B/C/D 沿用企业报告 Schema，写作提示和分节要求仍有差异。

| 方案 | 完成任务 | 参考事实命中 | 原文引用通过 | 调用 | Token | 平均耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A 单 Agent | 2/2 | 0/6 | 0 条 | 8 | 11,396 | 81.6 s |
| B 固定多 Agent | 2/2 | 3/6 | 8/8 | 10 | 14,783 | 160.7 s |
| C 动态拆分 | 2/2 | 1/6 | 8/8 | 15 | 27,749 | 281.6 s |
| D 动态拆分与定向补查 | 2/2 | 1/6 | 8/8 | 16 | 30,733 | 312.2 s |

共 49 次模型尝试，提供方返回 68,160 输入和 16,501 输出 Token，无超预算或计量缺失。八份报告均标记证据不足或部分完成。A 两次均没有生成结构化结论。D 两题各实际定向分发 3 个补查子任务，原评测口径的参考事实覆盖没有增加。B 在两道题里使用较窄的产品与术语查询，耗时低于 C/D 且金标覆盖更多。这组样本仅支持本环境下的权衡判断。 [真实模型逐次运行、报告与轨迹](../benchmarks/public_research_v1/qwen-keyword.json)

### 引用和结论核对

对模型实际写出的 24 条引用，使用抓取缓存重建原文切片并校验固定提交、内容 SHA-256、行号、摘录，24 条均通过。1/3 等事实命中分数按预先定义的文档路径和词项计算。开发侧源文复核发现如下质量差异，独立人工评审仍待开展。 [原文校验记录](../benchmarks/public_research_v1/citation-audit.json)

- 向量题 B 第 1 条正确描述近似索引扫描后再做过滤，以及可配置迭代扫描的边界。 [pgvector 0.8.1 原文](https://github.com/pgvector/pgvector/blob/778dacf20c07caf904557a88705142631818d8cb/README.md#L472-L486)
- 向量题 D 第 3 条正确识别内积能力，随后声称证据未提到余弦距离。同一引用切片明确列出 `vector_cosine_ops`。引用有效而该部分结论与证据冲突。 [pgvector 0.8.1 原文](https://github.com/pgvector/pgvector/blob/778dacf20c07caf904557a88705142631818d8cb/README.md#L340-L371)
- 恢复题 B 第 2 条关于确定性、幂等和副作用任务化的描述得到原文支持。 [LangGraph Durable Execution 原文](https://github.com/langchain-ai/langgraph/blob/c4144bb48f97e6afeaa002de318580cc41c19893/docs/docs/concepts/durable_execution.md#L15)
- 恢复题 D 第 3 条引述 FastAPI 中文文档，支持跨进程重型任务考虑 Celery 的结论。原金标指定的是同版英文页面，因此此条未计入固定路径命中，保留原分数。 [FastAPI 0.115.12 中文原文](https://github.com/fastapi/fastapi/blob/628c34e0cae200564d191c95d7edea78c88c4b5e/docs/zh/docs/tutorial/background-tasks.md#L116-L120)

### 精确产品定位复测

原恢复题 C/D 的最终 7 个证据切片均来自 FastAPI，即使部分查询只点名 LangGraph。新增可选的产品名称定位，查询唯一明确匹配清单中的一个项目时优先检索该项目，同时尊重用户选定文档的范围。对原 C 组中的两条 LangGraph 查询重跑，Top-3 从全部 FastAPI 文档变为全部 LangGraph 文档。

开启该选项后单独复跑恢复题 C，最终证据新增 1 个 LangGraph 切片，4 条引用均通过原文检查，参考事实仍为 0/3。其中一条 LangGraph 主张只有标题词 `Replay`，未形成可核查结论。调用数保持 8 次，Token 为 15,133，耗时 346.8 s。此轮定位提高了目标来源覆盖，报告仍为部分完成，纳入补充实验记录。 [检索复跑](../benchmarks/public_research_v1/targeted-query-check.json) · [真实模型复跑](../benchmarks/public_research_v1/qwen-targeted.json) · [复跑引用核查](../benchmarks/public_research_v1/targeted-citation-audit.json)

## 真实进程退出与恢复

使用同一 CPU Qwen，在 LangGraph 报告写作前的持久检查点等待 Worker 落盘，故障注入进程以代码 73 硬退出。在新进程打开相同 SQLite 任务库和 Checkpointer 继续运行。

| 指标 | 退出前 | 恢复完成后 |
| --- | ---: | ---: |
| 状态 | running | completed |
| 调用预占 | 2/4 | 3/4 |
| 输入 / 输出 Token | 2,106 / 521 | 3,438 / 863 |
| 完成 Worker | 1 | 1 |
| Worker 尝试 / 检索轮数 | 1 / 1 | 1 / 1 |

恢复仅新增 `multi_write` 一次模型调用。保存的 Worker ID、状态、证据数和轮数保持一致，已执行阶段重放次数为 0。该试验覆盖 Worker 结果已持久化后的退出点。进程在外部请求发出和结果落盘之间退出时，恢复仍可能使用一次新预占重放调用。 [真实模型恢复与原始调用账](../benchmarks/public_research_v1/qwen-recovery.json) · [自动化回归记录](../benchmarks/public_research_v1/regression-acceptance.json)

## 后续范围

首轮运行规模为 2 道题、四方案 8 次。CPU 上两道题的原始对照合计约 28 分钟，40 次全量和 30 至 50 道题扩展留待下一阶段。扩展语料暂用 SQLite 关键词索引。付费 DeepSeek、实时 Tavily、独立人工评审以及外部项目部署未执行。语料、检索题、企业任务和参考事实位于[公开技术调研基准](../benchmarks/public_research_v1/README.md)。开源选型、项目问答与简历表述见[面试资料](PUBLIC_RESEARCH_INTERVIEW_ZH.md)。
