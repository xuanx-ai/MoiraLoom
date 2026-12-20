# Agent Runtime 0.1.0 接入和实测

## 安装与离线演示

依赖来自 [AgentEval 提交 137baeb](https://github.com/sunpcn/netlive-cowork-eval/tree/137baebb00931c262fa1af670e2232388ea7978d/packages/agent-runtime)。使用该仓库的本地检出路径或对应 wheel。不要根据包名从不明来源安装同名包。框架核心无需 AgentEval 数据库。

```powershell
$evalRoot = 'E:\agent-eval\store\fix-appcontainer-realpath'
.\.venv\Scripts\python.exe -m pip install "$evalRoot\packages\agent-runtime" -e ".[dev]"
.\.venv\Scripts\python.exe -m examples.one_house --mock-demo
.\.venv\Scripts\python.exe -m examples.one_house --role S1
```

[RuntimeBridge](../src/moiraloom/controllers/runtime.py) 把角色适配器接到正式插件发现、预检、异步 Runtime、SessionSpec、TurnRequest 和 CleanupReport。仅接受 fresh，会话与轮次必须匹配。每个角色独享一个运行时，真实插件要求 OS 沙箱。外层超时会触发取消并等待底层调用退出，再释放 IPC。底层线程可能慢于外层截止时间。关闭未获确认会报错。

正式 mock-runtime 只回显普通文本。[场景](../scenarios/real_estate/mock.py) 校验 ACK 后从回传的角色视图计算动作。玩家 A 和八个 Mock 角色运行两轮，挂牌价从 100 万降至 94.5 万再到 91.75 万。A 只看到自己的 89 万报价，S1 还能看到 B 的 85 万报价。另测交互入口 A、S1、M1、暂停恢复和独立市场演示。

## 真实插件验证

Windows，DeepSeek Flash，AppContainer。两个角色先后打开，保持同时存活，再交错发送请求。这里检验会话并存，不测同时推理吞吐。每次只发送合成随机标记和测试指令。没有让真实模型代替八个 Mock 玩完整房产游戏。

| 插件 | 路径与实际观察 | 结论 |
| --- | --- | --- |
| deepseek-harness 0.1.6 | 公共包同步 API，两个常驻 PID 1360、13360，均报告 AppContainer SID。A、B 分别写入同名 note.txt。宿主核对两个文件，角色分别复述自己的标记并用工具读回正确内容。关闭两会话后在首个运行时打开 C，回答 CLEAN，工作区无旧文件。三次会话和两次运行时清理均确认，进程退出码 0。 | 双角色记忆与文件样例通过 |
| netlivecowork 0.2.46 | MoiraLoom 异步适配器，A、B 均确认记住标记，交错复述各自标记正确。全新 C 回答 CLEAN，关闭未报错，进程退出码 0。 | 无文件工具的双角色记忆样例通过 |
| netlivecowork 0.2.46 | 公共包同步 API 的文件测试多次返回 Cowork 会话执行失败。失败发生过在 B 写入及 A 读回阶段。两会话和两运行时清理确认，探针退出码 1。 | 文件隔离未验证通过。错误信息不足以定位原因，也未观察到串读 |

同一常驻实例不能按多会话并存使用。DeepSeek 脚本打开新会话会关闭旧活动会话，Cowork 的 active_session 会被覆盖。旧版常驻预设上试开第二个 DeepSeek 会话失败，A 清理未确认，运行时关闭确认，此实例未复用。后续测试使用本机 AgentEval 安装版预设。不能把旧预设上的失败推断为新版安装的具体故障。隔离结论限于本次合成数据与观察范围，不证明任意工具、恶意访问或远端账号的全面隔离。

## 复现真实测试

[探针](../tools/probe_agent_sessions.py) 独立依赖 AgentEval 与其真实插件。Windows 用户需有当前模型连接的使用权限，使用官方凭据解析器，密钥不进命令行。启动前设置 AGENTEVAL_MODEL_DB、AGENTEVAL_MODEL_NAME、AGENTEVAL_COWORK_LAUNCH_PRESETS、AGENTEVAL_EXTERNAL_TARGET_PRESETS。真实测试产生模型费用。安装项 ID 按本地预设调整。

```powershell
uv venv .venv-probe --python .venv/Scripts/python.exe
$python = '.\.venv-probe\Scripts\python.exe'
uv pip install --python $python "$evalRoot\packages\agent-runtime" "$evalRoot" "$evalRoot\plugins\netlivecowork" "$evalRoot\plugins\deepseek-harness" pywin32 -e .
$env:PROBE_BRIDGE = $null
& $python tools/probe_agent_sessions.py deepseek-harness deepseek-harness-windows
& $python tools/probe_agent_sessions.py netlivecowork cowork-windows
$env:PROBE_BRIDGE = '1'
& $python tools/probe_agent_sessions.py netlivecowork cowork-windows
```

文件探针对返回 error 的合成幂等指令最多重试一次并打印提示。游戏决策不自动重放。下一步的[角色通信设计](role-communication.zh-CN.md)由世界负责跨角色投递，避免共享 Agent 历史。
