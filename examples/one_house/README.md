# One House · 一套房

[市场场景设计](../../docs/real-estate-market.zh-CN.md) · [Scenario](../../scenarios/real_estate/)

Run from the repository root after installation. The default examples are offline. The separate [DeepSeek Harness run](LIVE.zh-CN.md) requires a configured model and makes billable calls.

[真实 AI 运行指南](LIVE.zh-CN.md) · [两局实测与复盘](../../docs/research/deepseek-market.zh-CN.md)

在仓库根目录运行。前两条演示一个玩家席位与八个 Mock 角色的通信，随后是价格与世界隔离演示，最后两条进入手动交互。

```powershell
.\.venv\Scripts\python.exe -m examples.one_house --chat-demo
.\.venv\Scripts\python.exe -m examples.one_house --broker-demo
.\.venv\Scripts\python.exe -m examples.one_house --mock-demo
.\.venv\Scripts\python.exe -m examples.one_house --demo
.\.venv\Scripts\python.exe -m examples.one_house --role A
.\.venv\Scripts\python.exe -m examples.one_house --role S1
```

输入操作编号和金额（元），例如 `1 890000`。买家 A、B 可报价，卖家 S1–S5 可调整自己房源的挂牌价，M1 可联系各角色、建群和发公告，M2 可以联系 M1。输入 `p` 暂停，回车恢复；`q` 退出并释放世界。每次启动都是新市场。

输入 `w` 等待一轮。每次提交后，其余八个角色按场景顺序各行动一次，每次都从最新世界重新生成该角色的视图。暂停会关闭所有 Mock 会话，恢复时保留市场状态并创建新会话。退出不存档。

## Mock demo

The demo scripts the human input (A offers 890,000 for H1, then waits). Use `--role A` for live input. Buyer B offers 85% of the first listing price once. S1 moves halfway toward the highest visible bid each round until the gap is at most 10,000. H1 moves from 1,000,000 to 945,000 to 917,500. A sees only A's bid. Play S1 and enter `w` to see both bids. Brokers currently wait. No model calls, simulated time or settlement.

## 运行时边界

[Host](../../src/moiraloom/host/manager.py) 的 `async with host.agents(key, principal, plugin, profiles) as run_round` 由可信宿主调用。角色映射按插入顺序执行。先处理玩家未完成的请求，再在同一任务中调用 `await run_round()`。退出上下文后才能暂停或关闭世界。失败时保留此前已提交的行动，当前组停止，退出上下文释放资源。

[AgentController](../../src/moiraloom/controllers/agent.py) 将上一轮回执和当前决策请求编码为 JSON Lines。[RuntimeBridge](../../src/moiraloom/controllers/runtime.py) 通过 agent-runtime 0.1.0 的正式异步 API 打开独立会话，校验结果归属与清理报告。公共 Mock 返回 ACK，[市场策略](../../scenarios/real_estate/mock.py) 校验回传内容后生成决策。运行前请按[接入说明](../../docs/agent-runtime.zh-CN.md)安装公共包。

## 通信 / Messaging

[通信模块验收记录](../../docs/communication-acceptance.zh-CN.md)

- 买家开局输入 `dm M1 H1 有人出价吗？` 或 `ask H1 有人出价吗？`。中介的 93 万说法标为 claim。输入 `1 890000` 才会正式报价。
- 用 `--role M1` 扮演中介，先输入 `dm A 您的入住期限？`，再输入 `dm S1 H1 什么时候交房？`。两条私聊独立投递。用 `h 1` 查看第一个会话的历史，按界面列出的会话编号切换。
- 频道发言、引用和建群输入操作编号加正文或群名。邀请、接受、撤销、退出及群管理只输入操作编号。每轮选项可能变化。回复选项后的短标识可与历史中的消息对应。
- `--chat-demo` scripts a buyer inquiry, a broker claim and a formal offer. `--broker-demo` contacts two parties privately. The official runtime mock echoes each request. Local deterministic policies generate replies, without an LLM.
