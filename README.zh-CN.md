# MoiraLoom

[English](README.md) · 简体中文

MoiraLoom 是一个开放式多主体交互仿真框架，目标是让人类与 AI 在同一个持续变化的世界中，依据各自有限的信息和权限做决定。

**当前进度：离线原型。** 已支持世界状态、角色观察、控制器请求和进程内多世界管理。

[框架整体架构](docs/target-architecture.zh-CN.md) · [房地产市场案例](docs/real-estate-market.zh-CN.md)

## One House（一套房）

中介说有人出价 93 万，你的租约还有 60 天到期。可以比较三个小区的六套房，以买家身份报价，或扮演卖家调整挂牌价。每位玩家拥有独立市场，可在进程内暂停和恢复。每次操作后，另外八个角色由规则驱动的 Mock Agent 依次行动。另有[真实 DeepSeek Harness 入口](examples/one_house/LIVE.zh-CN.md)和[实测复盘](docs/research/deepseek-market.zh-CN.md)。尚未实现时间推进或交易结算。

安装后在仓库根目录执行 `python -m examples.one_house --chat-demo`。[查看交互示例](examples/one_house/)。「众生局」仍作为独立游戏规划。

[通信模块验收与演示](docs/communication-acceptance.zh-CN.md)

## 本地开发

示例和 Agent 测试需要访问 AgentEval 仓库，或从交付的 agent-runtime 0.1.0 wheel 安装。[接入与验证说明](docs/agent-runtime.zh-CN.md)。

在仓库根目录使用 Python 3.10 或更高版本。以下命令适用于 Windows PowerShell。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install "git+https://github.com/sunpcn/netlive-cowork-eval.git@137baebb00931c262fa1af670e2232388ea7978d#subdirectory=packages/agent-runtime"
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m moiraloom --help
.\.venv\Scripts\python.exe -m moiraloom --version
.\.venv\Scripts\python.exe -m pytest -q
```

在 macOS 或 Linux 上，将第一行的 `python` 换成 `python3`，后续命令中的解释器换成 `.venv/bin/python`。首次安装需要获取构建与测试依赖，无需模型密钥。

## 目录与职责

- [`src/moiraloom/core`](src/moiraloom/core) — 世界状态、时序、角色视图与事件提交
- [`src/moiraloom/controllers`](src/moiraloom/controllers) — 人类输入、脚本、规则及后续模型适配
- [`src/moiraloom/cli`](src/moiraloom/cli) — 命令行入口
- [`scenarios/real_estate`](scenarios/real_estate) — 房产交易配置与规则
- [`examples/one_house`](examples/one_house) — 样例脚本与说明
- [`tests`](tests) — 自动化测试
- [`evals`](evals) — 角色行为评估
- [`docs/architecture.md`](docs/architecture.md) — 架构设计与扩展原则

## 开发路线

- **M1** 离线交易。用脚本驱动角色，在内存中验证个人视图、消息、正式报价、接受、结算和事件记录。
- **M2** 交互试玩。通过中文命令行选择角色，在期限内做决定。
- **M3** AI 角色。逐步替换规则控制器，检查越权、超时和无效行动。
- **M4** 存档与复盘。先重放已记录的决策，再从历史节点分支比较结果。

## 许可证

[Apache License 2.0](LICENSE)
