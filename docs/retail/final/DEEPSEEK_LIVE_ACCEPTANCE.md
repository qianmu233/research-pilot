# DeepSeek 真实调用与经营复盘

2026-12-13 · 本机隔离工作区 · UCI Online Retail II · 两次真实生成

## 调用明细

| 场景 | 请求与响应模型 | HTTPS | 输入 Token | 输出 Token | 合计 | HTTP 耗时 |
|---|---|---:|---:|---:|---:|---:|
| 结构化短生成 | deepseek-flash | 200 | 187 | 13 | 200 | 0.672 s |
| LangGraph 零售规划 retail_priority | deepseek-flash | 200 | 236 | 16 | 252 | 0.328 s |
| 合计 | 2 次成功 | 2/2 | 423 | 29 | 452 | — |

从现有管理员模型配置读取官方 HTTPS 端点和环境凭据。调用 [DeepSeekStructuredModel](../../../research_pilot/deepseek.py) 的 generate_multi，再由同一适配器执行 [ResearchRuntime](../../../research_pilot/runtime.py) 任务。通过 HTTP 客户端钩子核实请求目标、响应模型别名、状态码和 usage。表中时间从发出请求前至读完响应体，不含本地初始化。两次缓存命中输入 Token 都为零。服务未返回账单，未推算实际扣费。别名不能证明具体权重版本。

每次最多输出 256 Token，客户端自动重试为零，外层限制两次请求。未使用模拟响应、Ollama 或付费故障注入。仅提交公开示例及复盘需求和候选章节，未将交易行、用户历史或凭据放入提示词。没有发起飞书交付。

## 结果

1. 短生成从公开样例中正确提取 GBP 和 2011-11，结构及值校验通过。
2. 复盘问题为“生成2011年11月经营复盘报告，对比10月，重点说明商品和地区波动贡献，并包含销售、客户和退货。”
3. 使用 [retail_graph.create](../../../research_pilot/retail_graph.py) 的 model_plan=True 创建临时任务并 run_task。输入快照 1,033,036 行。默认章节以销售开头，真实模型优先返回 products、regions、sales、customers。ReportOrder 最多接收四项，Supervisor 补齐 returns、diagnosis，并通过 Send 分发六个 Worker。只调用一次模型。
4. 任务创建至完成耗时 **1.234 秒**（包含第二次 HTTP 请求）。轨迹为 retail_supervisor → retail_plan:local_model → retail_dispatch:6 → retail_reconcile → retail_report。local_model 是现有图对模型规划成功的固定标签；供应商以 HTTP 响应和任务模型事件 retail_priority completed 为准。未发生 rules_after_model_error 降级。
5. 报告状态 completed，质量 full，四个来源。销售、商品、地区、客户、退货和诊断由本机程序计算。11 月净额 £1,456,145.80，订单 2,769，较 10 月增加 £386,777.57。商品、地区、客户分组分别核平。对照[历史独立 SQL](../../../benchmarks/retail_semantics/result.json)，本次未重新执行 MySQL 基准。full 表示零售图内置检查通过，通用声明级验证状态仍为 unverified。

## 适用范围

这次验证覆盖内部真实模型接入、LangGraph 编排、只读快照查询、六章汇总和本地报告生成。Web [零售接口](../../../research_pilot/retail_api.py)默认按规则规划，local_plan 绑定 Ollama；未增加网页云端规划开关。无实际 HTTP 错误，未验证线上限流或超时。自动化测试数量独立统计。

