# 电商经营分析与企业知识协同智能体平台架构

![系统架构](docs/assets/showcase/architecture.svg)

[Mermaid 图源](docs/assets/showcase/architecture.mmd)

[聊天入口](research_pilot/chat_api.py)按身份选择工作区。普通对话使用私有会话，标准问数直接查询，复杂任务保存独立任务记录。清理聊天不会级联删除报告。
[飞书 SSO](docs/retail/FEISHU_SSO.md)在账号映射和浏览器确认后复用现有会话与角色。消息卡片只指向授权资源，发布仍需人工确认。
[模型注册表](research_pilot/model_registry.py)限制普通用户使用本地模型。复盘任务的规则规划和可选模型排序共用同一组确定性计算节点。


## 经营分析与通用调研

| 入口或模块 | 运行职责 |
| --- | --- |
| `frontend/src/retail.jsx`、`research_pilot/api.py` | React 工作台和 FastAPI API。身份校验及任务、检索数据和运行目录由账号工作区管理 |
| `retail_api.py`、`retail.py` | 校验经营任务意图，映射指标和周期，使用参数化固定 SQL 从只读历史快照读取聚合结果 |
| `multi_workflow.py`、`retail_graph.py` | 按任务类型进入不同图路径。零售复盘 Supervisor 确定章节，`Send` 派发 Worker 后核对聚合差额。通用调研执行规划、派发、取证、补查、生成及校验 |
| `skill_registry.py`、`retail_skills/` | 校验技能清单和版本。按匹配结果为任务装载相应指令及资源，实际工具权限由运行时限制 |
| `retrieval.py`、`corpus.py`、`vector.py` | 文档检索、公共技术语料和向量索引。零售经营知识有独立 BM25 检索空间 |
| `runtime.py`、`store.py` | 任务图、持久化检查点、结果及模型调用预算。审批与飞书交付状态独立管理 |
| `retail_bot.py`、`feishu_delivery.py` | 机器人 SDK 收件采用持久化查重后异步处理。App Secret 与身份映射由 DPAPI 加密保存。卡片读取既有计算结果，报告链接沿用账号路由。发布由工作台批准冻结版本，CLI 用户身份分步交付 |
