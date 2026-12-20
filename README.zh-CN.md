# MoiraLoom

[English](README.md) · 简体中文

MoiraLoom 是一个开放式多主体交互仿真框架，目标是让人类与 AI 在同一个持续变化的世界中，依据各自有限的信息和权限做决定。

**当前进度：工程骨架。** 可安装 Python 包、查看命令行帮助和版本、运行冒烟测试。仿真运行时和可玩样例尚未实现。

[框架整体架构](docs/target-architecture.zh-CN.md)

## 第一个样例 · One House（一套房）

中介说有人出价 93 万。谁听到了这句话？是否真的有人正式报价？卖家现在能接受哪份报价？这三个问题的答案可能不同。样例将用一套房、五个角色和七天期限，展示消息、角色认知和世界事实之间的区别。

[One House](examples/one_house/) 是框架的教学样例。「众生局」是计划独立发行的游戏，玩法和发行代码独立维护。

## 本地开发

在仓库根目录使用 Python 3.10 或更高版本。以下命令适用于 Windows PowerShell。

```powershell
python -m venv .venv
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
