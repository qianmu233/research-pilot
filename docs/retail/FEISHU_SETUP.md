# 经营分析助手飞书接入

## 自建应用与最小权限

1. 登录[飞书开放平台开发者后台](https://open.feishu.cn/app)，选择**创建企业自建应用**，名称填写「经营分析助手」。在**应用能力 → 添加应用能力**中添加**机器人**。
2. 在**开发配置 → 权限管理**申请应用身份权限。私聊首验开启 `im:message.p2p_msg:readonly`（读取用户发给机器人的单聊消息）和 `im:message:send_as_bot`（以应用身份发消息）。群聊验收时才追加 `im:message.group_at_msg:readonly`（接收群聊中 @ 机器人消息事件）。初次验收的可用范围仅纳入本人和测试人员。 [飞书权限说明](https://open.feishu.cn/document/develop-robots/add-bot-to-external-group)
3. 在**开发配置 → 凭证与基础信息**查看 App ID 和 App Secret，仅保存在本机受保护环境。到**开发配置 → 事件与回调 → 事件配置**，选择**使用长连接接收事件**，添加「接收消息」`im.message.receive_v1`。如果保存时要求检测已连接客户端，先运行下文的本机监听，再回平台保存。 [官方长连接说明](https://open.feishu.cn/document/server-side-sdk/python--sdk/handle-events)
4. 到**版本管理与发布 → 创建版本**提交发布。没有发布权限时由租户管理员审批。文档发布权限继续由已有 CLI 用户身份管理，机器人接收消息所需权限不包括文档、Base 或通讯录权限。

## 本机首次配置

在项目的 Python 环境安装 `python -m pip install -e ".[retail-bot]"`。先启动工作台并登录，创建用于验收的普通账号。随后在本机终端运行：

```bat
scripts\run_retail_bot.bat configure
scripts\run_retail_bot.bat bind
scripts\run_retail_bot.bat
```

`configure` 以隐藏输入接收 Secret，通过飞书应用鉴权后，以 Windows 当前用户 DPAPI 加密保存到同一工作区的 `retail-bot.dpapi`。App ID、Secret、测试租户和账号映射均在加密配置内。后续运行直接读取该配置。配置与账号库需由同一 Windows 用户在同一工作区使用。该配置与飞书 CLI 用户授权彼此独立。

`bind` 开启临时事件监听。操作者在 120 秒内发送本机窗口的一次性短句到测试机器人的私聊，随后选择一个已启用的本地账号。优先选择普通账号；绑定已有管理员还需在本机输入该账号名确认。重复短句不会覆盖原绑定，已绑定身份重启后直接复用，禁用账号下次处理事件时会被拒绝。新租户、应用切换及重新绑定由本机操作员核对。绑定前，先停止同一飞书应用的旧监听。

启用群收件时另配 `RESEARCH_RETAIL_BOT_GROUPS` 与应用内 `RESEARCH_RETAIL_BOT_OPEN_ID`。群聊卡片只含允许的汇总，任务直达和正式文档按钮只在私聊中生成。可选图片需要 `im:resource`。 [演示入口及诊断图](LOCAL_DEMO.md)

## 密钥轮换

在测试应用的「凭证与基础信息」重置 App Secret，停止机器人并重新运行 `configure`。同一应用保留原租户和账号映射。重启后通过测试私聊验证受理及结果。CLI 用户授权单独管理。

## 交付验收

报告发布使用工作台中的「飞书交付」审批区。先检查冻结内容、文件夹、多维表格及版本，随后由报告所有者确认。 [真实验收](final/ARCHIVE.md)

## 卡片免密入口

保留已绑定的租户和账号。首次在新浏览器打开卡片，按页面短句完成一次私聊确认。后续新卡片可直接打开同一账号的任务。 [免密流程与权限](FEISHU_SSO.md)
