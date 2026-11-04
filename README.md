# ARIN5202 多智能体协作平台

当前完成 A 第一轮①：HKGAI 文本对话入口、两个角色的私聊／群聊。课程要求允许 CLI，不需要为本阶段开发网页前端。实现仅使用 Python 标准库，已在 Python 3.9.6 验证。

## 启动

在项目根目录执行：

```sh
python3 -m multiagent
```

本机 `.env` 已存在时直接使用；其他成员可参考 `.env.example` 新建自己的 `.env`，填入课程密钥。不要覆盖已有配置或提交真实密钥。系统环境变量优先于 `.env`。

交互示例：

```text
/dm analyst 帮我分析这两段文字的区别。
/dm reviewer 检查这段论证有没有遗漏。
/group 请分别说明你们能承担什么工作。
/quit
```

普通文本默认发送到群聊。单次运行也可使用：

```sh
python3 -m multiagent --to analyst --message '请简述你的职责。'
python3 -m multiagent --message '请分别说明你们的职责。'
```

每条人类消息产生一个根任务，每个接收角色产生一个子任务。屏幕显示任务编号、频道、角色、状态和实际回答。单次模式出现模型失败时返回退出码 1；交互模式保留会话，可继续输入。每次 HTTP 请求超时为 45 秒，不自动重试；两个角色按顺序请求，因此一次群聊可能等待两次请求。

## 角色与信息边界

- `analyst`：分析员；`reviewer`：审阅员。稳定编号供 B、C 接入，名称与职责集中在 `multiagent/chat.py` 的 `ROLES` 中。
- 每个角色的私聊是独立频道，群聊另有共享频道。私聊历史不会加入群聊请求，群聊历史也不会自动加入私聊。
- 两个角色收到相同的本轮群消息及此前群聊记录。本轮两人回答完成后，署名回复进入下一轮群聊上下文。
- 上下文仅保存在当前进程内，退出即清空；不属于第二轮的独立持久记忆。长会话目前没有自动截断策略，接口拒绝过长输入时显示失败。
- 当前没有执行工具、沙箱、自主转派、人工批准流程或正式评估器。固定群发不等同于自主分工；对话隔离不等同于文件系统隔离。

## HKGAI 接口依据

课程配置继续使用 `https://api1.hkgai.net` 和 `t2_hkgai-v3_fp8_1m_e7`。
[HKGAI Studio 公共模型文档](https://hkgai-studio.prod.hkchat.app/en/docs/modelhub) 展示了 Bearer 认证及 chat-completions 消息格式，但其服务地址不同，不能据此断言课程端点完全相同。

2026-11-04 已在课程地址实测确认：`POST /v1/chat/completions`、Bearer 认证、`model/messages/stream` 请求字段，以及 `choices[0].message.content` 返回字段可以完成本项目最小文本调用。未对其他接口或 SDK 兼容性作出保证。

适配器只向老师指定主机发送请求，并拒绝重定向；不调用 OpenAI 或 Anthropic 服务，也不安装其 SDK。错误信息不输出密钥或服务端原始错误正文。

## 验证

无需网络或密钥的回归测试：

```sh
python3 -m unittest discover -s tests -v
```

真实验收（调用 HKGAI 三次，会使用课程额度）：

```sh
python3 scripts/verify_live.py
```

该脚本先与分析员私聊，再向两个角色群发，检查真实发送给适配器的消息中没有私聊标记。失败时返回非零退出码。模型回答文字可变化；以成功状态、接收范围和隔离断言为准。离线测试另验证审阅员私聊、跨轮上下文、部分失败、参数和异常处理。

当前验收证据见 `PHASE1_A_ACCEPTANCE.md`；交接入口见 `HANDOFF.md`；课程范围对照见 `PHASE1_A_SCOPE.md`。
