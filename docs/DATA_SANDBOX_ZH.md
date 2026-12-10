# CSV 与 Excel 受控分析

增强启动入口可启用本地 Docker 执行器。操作者将 CSV 或 XLSX 上传到 `POST /api/sandbox/uploads`，提交任务时传入 `options.analysis_file`。系统分配受保护的任务 ID，在现有 LangGraph 中固定分析计划，用注册脚本生成统计和 PNG，通过任务报告及独立授权的附件接口呈现。现有文档工作流仍可独立使用。

- CSV 使用 UTF-8，可带 BOM。Excel 读取第一个工作表，不运行宏或公式。清洗去重、缺失值和描述统计由 Pandas 计算。传入 `options.analysis_plan` 的 `group`、`value`、`date` 可生成分类汇总和按日或按月的时间趋势。输入最多 6 MiB、20,000 行、64 列。分类与趋势返回最多 30 组，图表显示前 20 组并保留原始计数。
- 默认计划和执行都在本地。启用 `RESEARCH_SANDBOX_SHARE_PUBLIC_PLAN=1` 后，可以在明确云端同意的任务中使用 `analysis_model_plan`。模型只收到题面、范围及技能说明。请只在题面写可外发的列名和分析目标。模型返回列名和周期，统一计入现有模型预算。文件、计算结果和图表保留在本机。
- 后端只运行受控镜像中的注册脚本。每次挂载独立输入和输出，仅允许已知图表与统计产物。容器使用 UID 65532、禁用网络、只读根文件系统、删除 capabilities、禁止提升权限。资源限制为 0.75 CPU、256 MiB 内存、24 个进程及 20 秒容器执行时间，宿主有独立超时和清理。后端每进程最多两个分析容器；工具次数独立审计。
- 工具成功写入 SQLite 之后，恢复会复用结果。Docker 暂时不可用时可显式恢复一次。外部执行与写回之间发生崩溃时可能重新执行。容器内超时可以终止遗留运行，若 Docker 服务中断导致确认失败，检查本服务生成的 `researchpilot-sandbox-*` 容器。
- Docker Desktop 提供面向本机可信操作者的隔离原型，仍依赖容器内核、Docker 守护进程、文件解析器和镜像供应链。本实现只开放注册脚本，不开放模型生成代码、任意命令或探针入口。上传与结果保存在专用数据目录；请在本机管理文件保留周期。

## 实际验收

使用 Docker Desktop 29.8.1 验证两种输入格式，16/16 个预设数值匹配，2/2 张图生成，七次容器运行均确认回收。隔离探针验证非 root、禁止写入根文件系统或输入、无 Docker socket、无外部网络、禁止提权、进程限制、内存限制、宿主超时和容器内无限循环终止。进程探针在启动 22 个子进程后被阻止，内存探针记录 `OOMKilled=true`，无限循环在约 21 秒被终止。API 测试使用替身验证路径检查、鉴权和重启后有限重试。

真实 DeepSeek Flash 小样本每组两道题、16 个数值。模型直接计算正确 13/16；模型根据相同问题作计划并调用注册脚本，正确 16/16，两张图均通过。两组使用相同合成表，直接组在提示词中读表格，执行组通过文件挂载由程序读取。每题两组各一次模型调用，工具组每题一次容器执行。样本只能说明这两次运行的计算差异。

```powershell
docker build -t researchpilot-data-sandbox:local sandbox
python -m scripts.verify_sandbox --probes --output benchmarks/skills_upgrade/sandbox-acceptance.json
python -m scripts.evaluate_sandbox_model --output benchmarks/skills_upgrade/sandbox-deepseek.json
```

原始样本、镜像 ID、探针输出、计算结果及模型计量均在 `benchmarks/skills_upgrade`。
