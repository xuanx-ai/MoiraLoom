# 使用真实 DeepSeek Harness 运行 One House

本入口会产生真实模型费用。默认为玩家中介 M1，其余八个角色均通过独立 DeepSeek Harness 运行时调用 AgentEval 的模型连接。按顺序启动八个 Windows AppContainer，每个角色一条新会话，跨轮保留本角色历史。角色消息只通过世界投递。

## 准备

使用与[运行时验证](../../docs/agent-runtime.zh-CN.md)相同的 Windows 安装、AgentEval 提交和私有环境。安装公共包、AgentEval、agenteval-deepseek-harness 插件、pywin32，并确保当前 Windows 用户能访问已配置的模型。已有 .venv-probe 时可直接使用。以下路径是示例，模型连接使用已有名称。不要把密钥写入项目。

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path src).Path
$env:AGENTEVAL_MODEL_DB = 'E:\agent-eval\store\agenteval.sqlite3'
$env:AGENTEVAL_MODEL_NAME = 'DeepSeek Flash'
$env:AGENTEVAL_EXTERNAL_TARGET_PRESETS = "$env:LOCALAPPDATA\AgentEval\external-presets.json"
$python = '.\.venv-probe\Scripts\python.exe'
& $python -m examples.one_house.live --output .runs/my-session --rounds 5 --interactive
```

从仓库根目录运行，输出目录需不存在。安装 ID 默认 deepseek-harness-windows。模型通过 AgentEval 的 resolve_runtime_model 解析，勿将数据库或预设提交。未使用 Mock 降级。如运行时未报告 AppContainer 身份则阻止启动。

## 玩家操作

按当前菜单输入编号和文本，例如选择“发布 市场公告”后提醒双方核实报价。w 等待，q 提前结束。每次有效玩家操作后，八个 AI 依次各行动一次。不要将玩家视图以外的审计记录用作谈判情报。

不加 --interactive 时，宿主写出 view-N.json 后等待同目录的 player-N.txt，N 从 1 开始，每个文件一条命令，最长等待 600 秒。真实复测使用此模式逐轮代入玩家。不要用其他局的序号盲目重放。

## 审计

```powershell
& $python -m examples.one_house.audit .runs/my-session
```

events.jsonl 保存角色输入、选项、调用状态和实际落地动作，world.json 是最终快照。默认要求正常清理。诊断中断局可追加 --partial，仅检查已执行部分。审计器适用于这次成员固定的私聊和公告，若加入动态群成员需按事件发生时的成员状态扩展。输出文件含全局私聊和角色私有信息，应仅供可信宿主使用。审核报告可导出脱敏的提交时间线，不能替代原始快照。

AI 使用 dm:S1、offer:H1、reprice:H1、wait 等具名动作。模型只接收角色视图、公开房主目录、上轮回执和可选动作。宿主还原 request_id、view_token 和 option_id，由 Registry 与 World 做最终校验。具名接口暂不提供建群、引用回复或其他成员管理动作。格式不合法时有限重试，失败则整组停止并保存已提交事实，不代替 AI 选择行动。

## 带信息探查和报价预检的市场

在原启动命令中加入 `--information --rounds 14`，为每次运行指定新的输出目录。此入口使用 `CHECKED_MARKET` 和 `info-v2`。旧的 `info-v1`、`trade-v1` 记录仍按原规则审计。未加 `--information` 的交易演示仍使用旧规则。

- 决策轮次 round 与世界日 current_day 分开。tick 是兼容字段，和 current_day 相同。房源 earliest_delivery_day 为最早交钥匙的世界日，包含当天。expires、delivery_by 均为排他上界。H5 第 30 天可交钥匙，截止日最早填 31，实际履约还需要可行动的轮次。
- 全款提议、反报价和最后签署复用交易模板的 check_action。检查顺序为有效期、交付窗口、资金，每次返回首个问题。检查在提交路径上执行，拒绝仍占用一次决策机会，不产生报价、冻结或世界写入。提议通过不保证资金在签署时仍可用。
- 买家收到 INSUFFICIENT_FUNDS 时可查看自己的 available、required 和 shortfall。卖方反报价不查询买家余额，签署时无法满足资金条件只返回 TERMS_UNMET。该回执仍可能让卖方推断交易条件，不能保证完全消除推断。其他未知错误保持 NOT_AVAILABLE。
- 本机日志保留回执详情用于重放。公开审计摘要不导出私人回执明细。若改变检查语义，需同步更新交易规则版本与审计协议。
