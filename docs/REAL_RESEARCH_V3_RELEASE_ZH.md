# ResearchPilot 第三轮质量定稿

15 次 DeepSeek 独立调研全部发布。受控动态 E 有 2/3 份通过应用质量门，其中 1/3 同时命中全部预列参考事实并通过引用核对。其余四组严格完整均为 0/3。原动态 C 的参考命中最高，为 6/9。受控 E 命中 5/9，总 Token 比 C 少 33.6%。公开资料工作台在启用真实模型质量配置时默认选 E，定向补查由用户选择。原 API 默认保持单 Agent，原动态模式仍可选。样本量为每组 3，取舍只适用于这轮可复现对照。

[冻结协议](../benchmarks/public_research_v3/protocol.md) · [逐题原始结果](../benchmarks/public_research_v3/final-matrix.json) · [汇总](../benchmarks/public_research_v3/final-summary.json)

## 第二轮的 40 份失败归因

逐份联查任务、模型事件、Worker 查询与候选、Writer 来源、逐条支持判定和冻结参考事实。逐题记录完整保留 40 条任务与 120 条参考事实判断。 [历史归因原始记录](../benchmarks/public_research_v3/round2-failure-audit.json) · [旧矩阵](../benchmarks/public_research_v2/deepseek-final.json)

| 原始可观测阶段 | 参考事实数 | 能确定的原因 |
| --- | ---: | --- |
| 已命中 | 53 | 预列路径与词项联合命中 |
| 语料中有匹配段落，检索结果未保留 | 56 | 召回、查询表达、候选排序或 Worker 容量中的一处丢失。第二轮未记录被截断候选，无法逐条区分 |
| Worker 有匹配段落，全局 Writer 来源池未保留 | 7 | 合并前后切片对比确认了证据传递损失 |
| Writer 来源池有匹配段落，发布无可计分结论 | 4 | 可能是 Writer 取舍、局部摘要未明确或支持性过滤，旧 Worker 没有逐事实账本 |

第二轮金标涉及的文档都在语料中，不能用语料不足解释上述 67 次未命中。另一方面，许多题的完整要求超出了三条金标，涉及指定版本、跨组件实际组合或故障演练。那些资料缺失独立保留在每次运行的 `review_gaps`、`grounding_gaps` 和 `published_limitations` 中。旧版 Review 的 `sufficient=false` 会先限制 Writer 的答案状态，随后 Validator 只能进一步降低结果。不能借三条金标命中推断这些额外要求已完成，也不能把所有局部待实测事项算成全局阻塞。已发表第二轮候选没有模型标记的直接冲突，独立冲突率未知。

## 受控动态执行路径

```mermaid
flowchart TD
    U[用户问题与必要维度] --> S[Supervisor 模板及动态计划]
    S --> G[覆盖检查与实体 / 维度分组]
    G --> L[LangGraph Send]
    L --> W[并行 Worker 关键词检索]
    W --> X[按查询保留段落并抽取结构化事实]
    X --> M[全局事实表及保留原文]
    M --> R[可检索局部缺口检查]
    R -->|已允许且备用查询未执行| L
    R --> F[Writer 选择事实与报告段落]
    F --> V[Validator 逐条核对原文与事实支持]
    V --> O[发布获证报告与未确认信息]
    S -.-> B[(SQLite 原子预算)]
    W -.-> B
    F -.-> B
    W -.-> C[(Worker 游标与 LangGraph Checkpointer)]
```

模板覆盖选型、原理、部署及故障分析。规划保留用户明确维度和语料目录识别出的研究对象，去除重复工作。Worker 保留各查询的候选链接和本轮用于事实提取的片段，结构化事实记录对象、维度、文档与切片 ID、连续原文、适用版本与条件。事实表按维度交错选取证据，保留对正式结论必要的来源。Writer 选择事实 ID，程序补入原本容易遗漏的重要维度和对象。Validator 再查引用、数字、条件、结论支持与冲突。计划和事实提取错误有有限重试，应用完整性仍要求支持核对、必要维度和对象覆盖以及无阻塞事项。

保留原 Supervisor–Worker、`Send` 并行、SQLite、Checkpointer 和关键词默认检索。通用固定 B 与受控 E 共用新事实链路，B 根据输入结构确定性地制定通用计划。第二轮固定组使用按题预写的方向和查询，属于人工指导基线。

## 实验结果

开发集 4 道题、20 次真实运行均发布。单 Agent、通用固定、新版使用的原动态 C、原动态加补查 D、受控 E 分别为 3/12、0/12、3/12、4/12、5/12。受控 E 获证维度 12/12，4 份仍部分完成。修复前的单次冒烟发现模型未按段落 ID 返回，修复显式编号和引用归属后进入开发对照。独立题和算法在正式运行前由 `875e9a1` 冻结。 [冒烟原始记录](../benchmarks/public_research_v3/development-smoke.json) · [开发矩阵](../benchmarks/public_research_v3/development.json)

| 独立五组 | 发布 | 应用完整 | 严格完整 | 参考命中 | 获证维度 | 原文核查 | 调用 | Token | 用时中位数 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A 单 Agent | 3/3 | 0/3 | 0/3 | 2/9 | 9/9 | 17/17 | 14 | 31,776 | 17.67 秒 |
| B 通用固定 | 3/3 | 0/3 | 0/3 | 0/9 | 2/9 | 11/11 | 13 | 22,395 | 14.57 秒 |
| C 原动态 | 3/3 | 0/3 | 0/3 | **6/9** | 9/9 | 23/23 | 22 | 58,105 | 25.23 秒 |
| D 原动态加补查 | 3/3 | 0/3 | 0/3 | 5/9 | 9/9 | 19/19 | 28 | 73,970 | 35.21 秒 |
| E 受控动态 | 3/3 | **2/3** | **1/3** | 5/9 | 9/9 | 24/24 | 18 | 38,555 | 21.26 秒 |

正式实验 95 次模型尝试、224,801 Token、1 次失败尝试，未出现调用预算超限。使用 `deepseek-flash` 非思考模式与固定词法语料，按服务方峰时价估算 0.08442043 美元，服务响应记录别名，官方页面对应 `DeepSeek-V4.1-Flash-1017`。实际扣费未取得按实验归属的账单。 [官方模型及计价资料](https://api-docs.deepseek.com/quick_start/pricing/)

Redis 报告应用级完整，严格得分 2/3。输出实际陈述了 Redis 6.2 的 `XAUTOCLAIM` 会将所有权转移给消费者，预列词项模式没有匹配该排列。保留冻结分数。Kafka 受控 E 的结论覆盖了通用维度，但漏了刷新触发条件及 Processor API 的下游旁路语义，保留部分完成。Spring AI 报告通过严格判定，包含 20 条默认窗口、JDBC 存储与 `CONVERSATION_ID` 的证据。 [Redis 手册](https://github.com/redis/docs/blob/3392098d490c87615f10ecc7ff08ad7368396b5a/content/develop/data-types/streams/_index.md#L646-L654) · [Spring AI 实际报告](../benchmarks/public_research_v3/demo-report.md)

原 D 三道独立题都补查，用量较 C 多 15,865 Token，合计少命中 1 条事实。E 的开发集只补查一次，新增 2 个来源、2 条尚待支持核对的局部事实，增加 2,260 Token，最终仍缺 SGLang 的获证结论。独立集中 E 均未触发补查。现有证据支持将补查设为可选。

94 条发布引用全部通过固定上游文件哈希、行号与连续摘录核验。自动语义支持流程的 103 条候选中，94 条获证、4 条仅相关、5 条未获证、0 条标记为冲突。发布分母经过过滤。这些数字分别反映原文一致和模型辅助支持判定，独立人工准确率、支持率与事实冲突率仍未知。 [原文审计](../benchmarks/public_research_v3/final-citation-audit.json) · [55 份报告的匿名复核页](../benchmarks/public_research_v3/review.html)

## 恢复及运行验收

真实 DeepSeek 子进程在 Worker 完成后硬退出，退出码 73。另起进程复用同一个 Worker、3 条来源、6 条结构化事实和唯一一次已完成检索。调用由 2 次变为 4 次，Token 由 2,515 增至 7,093。只执行 Writer 和 Validator，旧阶段重放 0 次。本次演练发生在 Worker 结果已落盘之后，请求发送但还未落盘的供应商侧执行状态无法回溯。 [恢复原始记录](../benchmarks/public_research_v3/controlled-recovery.json)

保留 533 篇文档、13,648 个可引用切片、14,300 条向量和第二轮全部原始产物。144 项回归通过，包含原有并行、原子预算、真实持久化和两类质量门，以及新增受控计划、证据约束、恢复与完整度用例。对工作台的验收流程在交付记录中保存。 [第三轮复现](../benchmarks/public_research_v3/README.md)

新版 BAT 从本机 8027 启动真实 DeepSeek 服务。Chrome 从任务历史打开 Spring AI 报告，核对默认策略、关闭的补查选项、13 条结构化事实及原文链接，再通过页面提交一个公开问题。新任务在 4 次模型调用后发布部分完成的报告，单独计费和存档。实际读到任务、轨迹及报告接口，55 样本审核页可浏览和导出未评分的空 JSON。旧 BAT 在核对并释放上一轮专用验收进程后重新启动，完成三 Worker、8 次 Mock 调用的离线案例。 [工作台截图](../benchmarks/public_research_v3/workbench.png) · [Chrome 验收](../benchmarks/public_research_v3/browser-acceptance.json) · [回归与启动记录](../benchmarks/public_research_v3/release-checks.json) · [GitHub 发布前检查](GITHUB_RELEASE_PREFLIGHT_ZH.md)
