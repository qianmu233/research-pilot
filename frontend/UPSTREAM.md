# 账号版工作台参考记录

查阅日期为 2026-12-12。以下仓库链接固定到本轮实际读取的提交，在线文档和动图可能更新。本轮只参考交互与信息层级，未将三个项目的源码、截图、商标或样式文件打包进产品。没有新增 npm 依赖。

| 项目 | 实际查阅 | 本地实现 |
|---|---|---|
| LibreChat，MIT | [README](https://github.com/LibreChat-AI/LibreChat/blob/0587a819f4e5b535166fdb20699fe8c179679426/README.md) · [ChatView](https://github.com/LibreChat-AI/LibreChat/blob/0587a819f4e5b535166fdb20699fe8c179679426/client/src/components/Chat/ChatView.tsx) · [ChatForm](https://github.com/LibreChat-AI/LibreChat/blob/0587a819f4e5b535166fdb20699fe8c179679426/client/src/components/Chat/Input/ChatForm.tsx) · [官方文档](https://www.librechat.ai/docs/features/agents) · [界面](https://www.librechat.ai/images/features/agents/overview-light.png) | 主参考。借鉴空会话居中输入、附件入口、左侧导航和渐进展开设置，使用现有任务表单与任务 API。 |
| Open WebUI，含品牌保留要求 | [README](https://github.com/open-webui/open-webui/blob/f8e9e6cef585b4bb83029d717ac4bef47ddb2a28/README.md) · [模型选择器](https://github.com/open-webui/open-webui/blob/f8e9e6cef585b4bb83029d717ac4bef47ddb2a28/src/lib/components/chat/ModelSelector/Selector.svelte) · [用户菜单](https://github.com/open-webui/open-webui/blob/f8e9e6cef585b4bb83029d717ac4bef47ddb2a28/src/lib/components/layout/Sidebar/UserMenu.svelte) · [角色文档](https://docs.openwebui.com/features/authentication-access/rbac/roles/) · [动图](https://cdn.openwebui.com/open-webui-demo.gif) | 借鉴模型菜单、头像设置和管理员返回路径。未引入 Svelte、上游角色系统或品牌素材。 |
| RAGFlow，Apache-2.0 | [README](https://github.com/infiniflow/ragflow/blob/08663efb1c4cbb484e7a905244415c9fec7a497c/README.md) · [数据集布局](https://github.com/infiniflow/ragflow/blob/08663efb1c4cbb484e7a905244415c9fec7a497c/web/src/pages/dataset/index.tsx) · [引用组件](https://github.com/infiniflow/ragflow/blob/08663efb1c4cbb484e7a905244415c9fec7a497c/web/src/components/markdown-content/index.tsx) · [文档](https://ragflow.io/docs) · [切片动图](https://raw.githubusercontent.com/infiniflow/ragflow-docs/refs/heads/image/image/chunking.gif) | 借鉴目录与详情并排、证据定位，使用已有来源标识和原文链接。 |

新增交互在 `src/product.jsx` 与 `src/product.css`。继续使用已有 React、Lucide 图标、Radix 和下述组件。授权取决于 FastAPI，不依赖菜单隐藏。

# DeerFlow 复用

上游版本 `55576b21875ea9733d9c86b332d6d25b998574b9`，MIT。许可证随源码保存。[DeerFlow 源码](https://github.com/bytedance/deer-flow/tree/55576b21875ea9733d9c86b332d6d25b998574b9) · [许可证](LICENSE.upstream)

直接复用 `components/ui` 中的 Sidebar、Sheet、Tabs、Button、Card、Badge 等组件，及 `components/ai-elements/queue.tsx` 与相关依赖。提取原 WorkspaceContainer，去除外层文件的 Next.js 路由依赖。将 TodoList 连接到真实 Worker 状态，中文化标题。

上游完整工作区使用 Next.js 应用路由与 DeerFlow 的 LangGraph SDK、线程、产物及服务 API。当前工作区保留源组件，Vite 同源代理适配既有 FastAPI 任务、技能、授权、状态和产物接口。

## 登录与注册

继续使用上表锁定的参考版本。阅读了 LibreChat [登录表单](https://github.com/LibreChat-AI/LibreChat/blob/0587a819f4e5b535166fdb20699fe8c179679426/client/src/components/Auth/LoginForm.tsx)、[注册表单](https://github.com/LibreChat-AI/LibreChat/blob/0587a819f4e5b535166fdb20699fe8c179679426/client/src/components/Auth/Registration.tsx)及 Open WebUI [认证页](https://github.com/open-webui/open-webui/blob/f8e9e6cef585b4bb83029d717ac4bef47ddb2a28/src/routes/auth/%2Bpage.svelte)。借鉴单列布局、登录与注册切换、密码确认和错误就近提示。本地实现沿用 React、Lucide 与 FastAPI 会话，无上游代码或品牌素材复制。
