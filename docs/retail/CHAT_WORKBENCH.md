# 智能对话工作台

登录后，从左侧点「新建对话」或「智能对话」。输入首条消息后建立会话，刷新页面会恢复所选会话。侧栏可以按标题及消息内容搜索，也可以重命名或删除会话。「历史 Agent 任务」进入独立任务列表。

| 请求示例 | 执行路径 | 工作台结果 |
| --- | --- | --- |
| 什么是 RAG？接着追问它与微调的区别 | 本地模型和当前会话上下文 | 流式 Markdown 回答，可停止、复制、重试最近一轮 |
| 查询 2011 年 11 月的净销售额和有效订单数 | 零售语义层、只读快照 | 指标及统计周期 |
| 生成 2011 年 11 月经营复盘报告 | 现有零售 LangGraph 工作流 | 有状态的 Agent 任务卡和原有任务详情 |
| 今天天气怎么样？ | 数据能力检查 | 提示缺少实时数据源 |

「智能分流」先识别受支持的历史经营问题和明确的复杂任务，剩余请求作为对话提交。可在输入框旁切换「仅对话」或「Agent 任务」。固定经营指标及复盘计算沿用既有口径。历史月份以 Online Retail II 快照覆盖范围为准。

## 模型、文件和权限

工作台默认选择已安装的 Ollama 模型。管理员主动选择云端模型后，每条消息仍需勾选授权，才会发送该轮问题、相关上下文和附件片段。模型不可用时显示失败，等待用户调整模型或重新生成。

消息上下文不跨会话。系统在保守输入预算内保留最近的整轮对话，并按所选模型预留输出空间。附件沿用工作台的 PDF、TXT、Markdown 和 DOCX 提取，读取当前账号拥有的文本片段。对于长文档，使用已有本地索引或文档预览提供有限片段。扫描版 PDF 依赖现有提取能力。普通聊天没有联网、ERP 或其他工具执行入口。

新增 `chat_conversations` 和 `chat_messages` 存放在现有工作区的 `tasks.sqlite3`，由 SQLite 启动时增量建表。会话查询、重命名和删除依据登录身份及工作区执行。用户确认删除后只清理聊天记录。原有任务、报告、文件、长期记忆及飞书交付保留。停止生成会关闭当前流并保留已接收的文字。

## 接口

| 路径 | 操作 |
| --- | --- |
| `GET /api/chat/conversations` | 搜索和分页 |
| `GET /api/chat/conversations/{id}` | 读取会话和消息，可分页回看 |
| `PATCH /api/chat/conversations/{id}` | 重命名 |
| `DELETE /api/chat/conversations[/{id}]` | 删除单条或个人全部 |
| `POST /api/chat/conversations[/{id}]/messages` | 首次创建或追加一轮 |
| `POST /api/chat/conversations/{id}/regenerate` | 重新生成最后一条普通回答 |

这些接口使用工作台的账户会话。发消息和重新生成使用换行分隔的 JSON 流，事件为 `start`、`delta`、`end`。经营数据和任务 ID 由各自服务返回。聊天任务卡只保存引用的任务 ID。

## Chrome 实测

验收使用独立 SQLite 工作区、真实 Chrome、Ollama `qwen3:4b-instruct-2507-q4_K_M` 和现有 Online Retail II 去重快照。

- 首轮解释 RAG，第二轮用「它」追问微调对比，收到 Markdown 列表和 Python 高亮。两轮实际 111 / 60 和 213 / 200 输入 / 输出 Token。代码复制、刷新恢复、重命名、搜索及停止后重新生成在浏览器验证。
- 独立接口复验中，长回答发送了 748 个文本增量，Ollama 实际输出达到配置的 768 Token 上限。天气问题返回实时数据能力提示，删除该验收会话后原复盘任务仍可查询。
- 2011 年 11 月问数返回净销售额 **£1,456,145.80**、有效订单 **2,769**、正向成交客单价 **£543.1083**。聊天和标准问数没有写入 Agent 任务。随后复盘请求创建一条真实历史数据驱动的规则规划任务，状态完成，报告 `full`，含 4 个来源。
- Chrome 验证了删除二次确认界面。越权删除、个人清空、消息级联清理，以及保留任务、报告和模拟飞书交付回执由自动化测试验证。

[聊天首页](../assets/showcase/home.png) · [多轮追问和 Python 高亮](../assets/showcase/multiturn-code.png) · [会话管理](../assets/showcase/history.png) · [真实经营问数](../assets/showcase/retail.png) · [问数与任务分流](../assets/showcase/routing.png) · [经营复盘报告](../assets/showcase/report.png)

## 测试

新增聊天专项测试 11 项，全量 260 项通过。全量环境包含原 ERP 测试使用的 `jsonschema`。React 生产构建成功，Vite 仍提示主包大于 500 kB。测试中的飞书交付使用 Mock；本轮未发起远端交付或付费模型调用。

```powershell
python -m pytest -q tests/test_chat_workbench.py
python -m pytest -q
npm --prefix frontend run build
```
