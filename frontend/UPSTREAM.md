# DeerFlow 复用

上游版本 `55576b21875ea9733d9c86b332d6d25b998574b9`，MIT。许可证随源码保存。[DeerFlow 源码](https://github.com/bytedance/deer-flow/tree/55576b21875ea9733d9c86b332d6d25b998574b9) · [许可证](LICENSE.upstream)

直接复用 `components/ui` 中的 Sidebar、Sheet、Tabs、Button、Card、Badge 等组件，及 `components/ai-elements/queue.tsx` 与相关依赖。提取原 WorkspaceContainer，去除外层文件的 Next.js 路由依赖。将 TodoList 连接到真实 Worker 状态，中文化标题。

上游完整工作区使用 Next.js 应用路由与 DeerFlow 的 LangGraph SDK、线程、产物及服务 API。当前工作区保留源组件，Vite 同源代理适配既有 FastAPI 任务、技能、授权、状态和产物接口。
