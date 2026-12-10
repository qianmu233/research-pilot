# ResearchPilot 跨项目 ERP MCP

ResearchPilot 的 MCP 服务端来自本机 `publish/enterprise-rag-erp-assistant-docs-20261126` 工作树。分支 `feature/enterprise-retail-upgrade` 的 `ec525d7` 已通过 Spring AI 2.0 注册 `/api/retail/mcp` 和四个只读工具。Python 复用官方 MCP SDK 1.30.0，通过 Streamable HTTP 初始化、分批发现与调用。工具 Schema 由服务端提供，客户端强制额外字段拒绝、部署白名单和角色筛选，ERP 继续以认证主体实施业务与仓库权限。已有 REST、Function Calling 和三个项目的启动入口保留。

```mermaid
flowchart LR
  S[Supervisor 选择业务工具] --> B[共享模型预算]
  S --> F[LangGraph Send]
  F --> W[只读 MCP Worker]
  W --> J[Spring AI ERP 授权]
  J --> M[(MySQL 与 Redis)]
  W --> C[(SQLite 外部调用账本)]
  C --> R[结构化业务证据与报告]
```

这是本地单操作者演示。服务端从 `RESEARCH_ERP_MCP_*` 配置读取固定 ERP 账户和角色，从 `RESEARCH_OPERATOR_TOKEN` 校验 API Bearer。请求及模型无法指定身份，账户和策略变更会改变保护范围。受保护任务的历史、报告、轨迹与取消恢复都校验同一范围。ERP Basic 仅走回环地址。模型可以看到白名单工具描述和参数；仅显式设置 `RESEARCH_ERP_SHARE_PUBLIC_RESULTS=1` 时，可将公开历史和仿真工具结果送入模型做证据选择。报告中的业务数字直接渲染结构化响应，包含工具、查询条件、时间和 ERP Request ID。业务证据用 `B` 编号，文档引用仍用 `S` 编号。

每个任务最多四个逻辑查询、六次工具尝试。超时或连接失败可重试一次。已落盘成功和拒绝在恢复时复用。进程在远端应答与本地落盘之间退出时，允许重复执行只读请求。工具调用与共享模型预算分开计量。

## 实测证据

- Java 服务实际在 28088 启动，协商协议 `2025-11-25`，四项工具均可发现。已有只读 SDK、REST、SQL、授权与审计验证共 51 项通过。 [ERP 服务端复验](../benchmarks/skills_upgrade/erp-server-verification.json)
- ResearchPilot 四题分别覆盖销售与发票、销售排行、销售加库存和订单。规则选工具组为 4/4 正确、5/5 真实工具应答。DeepSeek Function Calling 组同样为 4/4、5/5。销售探针逐项核对 75,602.51 GBP、32,936 件、127 张发票。库存均标记仿真。 [规则选择与真实工具链](../benchmarks/skills_upgrade/mcp-mock-selection.json) · [DeepSeek 真实工具链](../benchmarks/skills_upgrade/mcp-real-selection.json)
- 客户端 Schema 拒绝伪造角色字段。自动化覆盖受保护历史、细节、报告、轨迹、取消恢复以及正常文档通道。模拟 MCP 停机时业务报告产生错误码，文档调研仍完成。
- 新工具刷新另用官方 SDK 启动独立测试服务。该客户端依部署白名单从一项扩展到两项，校验拒绝未授权工具与无效参数。此前存在的 ERP 服务保持运行。 [真实协议刷新与关闭测试](../benchmarks/skills_upgrade/mcp-discovery.json)
- 最终报告复跑四道题，共 8 次实际模型调用，7,653 个输入 Token、384 个输出 Token，四题累计 6.89 秒。按程序基于供应商用量记录计算，估算费用上界 0.00118 美元。 [最终逐题报告与调用轨迹](../benchmarks/skills_upgrade/mcp-final-deepseek.json)

新增只读工具时，服务端提供可校验的参数 Schema、只读注解和结构化响应。管理员将工具名加入 `RESEARCH_ERP_MCP_TOOLS`，再调用 `GET /api/erp/tools?refresh=true` 或在工作台刷新。额外工具依赖 ERP 服务端独立校验账户和业务权限。当前演示账户仅适用于本机公开历史数据与模拟数据。
