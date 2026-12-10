# Agent Skill 开发与恢复

启用工作台和 `RESEARCH_SKILLS_ENABLED=1` 后，工作台可通过 `GET /api/skills` 取得能力目录。任务的 `options.skill` 支持 `auto`、`default` 或技能名。没匹配到技能时沿用原调研流程。技能路由使用元数据与本地规则，不请求模型。技术和学术技能使用原有调研图，经营分析接入 ERP 节点；开启 `erp_with_documents` 可继续执行文档调研。学术技能可以引用用户选中的本地论文。

1. 在 `research_pilot/skills` 下增加与技能名一致的目录，写入含 `name` 与 `description` 的 `SKILL.md`。正文写明输入、步骤、工具、输出和异常处理。
2. 在可信管理员维护的 `policy.json` 中配置能力、路由词及允许按需读取的资源。现有执行能力可以复用；新增底层执行器需要在运行时注册。发布或刷新文件前应运行 `pytest -q tests/test_skill_registry.py`。
3. 用 `GET /api/skills?refresh=true` 刷新目录。禁用配置为 `RESEARCH_DISABLED_SKILLS`。变更事件包含前后摘要。已有任务从 SQLite 和 Checkpointer 恢复选中版本及已加载内容。

权限来自可信服务配置。技能正文以及模型、文献、工具输出都不能授予工具访问权。正文只在相应规划阶段提供给模型，资源加载同时检查相对路径、链接、文件类型及长度。数据分析技能由 Docker 执行器单独启用。

冻结的本地规则测试共 30 道，包含歧义和默认回退。逐题结果见 `benchmarks/skills_upgrade/skill-routing.json`。该结果对应确定性路由器，模型加载消融单独运行。

真实消融使用相同 DeepSeek Flash、问题、执行参数及语料，三道题各执行两次。两组各 17 次调用，包含零次模型路由。预加载组使用 31,971 输入 Token、37,611 总 Token，渐进组使用 31,066 输入 Token、36,733 总 Token，输入下降 2.83%，总量下降 2.33%。两组分别交付 1/3 和 2/3 份达到现有完整标准的报告，三对报告的主题词均命中，引用结构校验均通过。记录的是单次小样本，未进行人工事实审阅。学术任务实际导入原版 RAG 论文，保留 DOI/arXiv 来源与文件摘要。逐题输入、输出、调用与报告见 `benchmarks/skills_upgrade/skill-ablation.json`。

规范参考 [Agent Skills Specification](https://agentskills.io/specification)。
