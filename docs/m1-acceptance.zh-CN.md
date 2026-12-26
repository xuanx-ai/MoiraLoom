# M1 验收 · Linux 轻量运行时、单角色执行与逐步恢复

基线 0a3f73b。按[在线架构设计](online-service-architecture.zh-CN.md)交付可嵌入的单机服务组件和受信 CLI。本次没有部署 Droplet 或开放网络入口。

## 实现与调用约定

- [轻量插件](../src/moiraloom_server/lightweight.py) 对接现有 AgentController。共享一个 ChatClient 时，异步锁限制一次只发一个请求。兼容非流式 chat/completions。仅接受 HTTPS（本机环回测试除外），禁用重定向，不继承环境代理，不注册工具，不接受工具调用或截断回复。密钥由调用方从文件或内存提供。没有原生 Harness 沙箱，不能接入可执行工具。
- [Host](../src/moiraloom/host/manager.py) 新增 agent_step、advance 和受信 role_permissions。每次恰好绑定一位 AI，沿用原有观察、选项、权限、控制器、规则和回执链，离开上下文后可存档。旧的 agents 整轮入口保留。角色在新步骤使用新 binding 和临时句柄。
- [Game](../src/moiraloom_server/game.py) 与 [GameSpec](../src/moiraloom_server/housing.py) 管理场景版本、日程、角色顺序、当前 seq、角色历史与上次回执。seq 是提交步数，和 World revision 不同。等待、领域拒绝都占用一次机会。上一步提交后按序号推导下一位，轮末同时推进至下一世界日。[提示词和动作映射](../scenarios/real_estate/dialogue.py) 与原生入口共用。日程结束后 next_role 为 None，只表示对照日程用尽，不自动结算未履行的合同。
- [SQLite 仓储](../src/moiraloom_server/storage.py) 使用 WAL、FULL 和短事务。每个游戏独立保存版本化 JSON 信封，包含 owner、场景清单、WorldRef、世界快照、已读进度、游标、按角色区分的问答、费用用量及回执。保留最近两个提交点，校验摘要，权限戳变化时不沿用旧历史。完整历史会增加磁盘写放大与输入 token，尚未做压缩或增量化。
- 每步按游戏持有同机文件锁，进程退出时释放，存档更新比较原 seq；数据库事务不跨模型请求。锁文件放在数据库旁，使用本地持久目录，运行期间不得删除或替换锁文件。重复请求返回 Conflict，不提供 M2 的持久命令回执缓存。不同游戏需复用同一 ChatClient 才共享推理名额。
- 通过菜单解码的候选先落盘，成功提交时与存档切换一起清除。恢复时以游戏、owner、序号、角色、权限、模型名、规则清单和完整模型输入的摘要匹配，再按新菜单解码。摘要不同则阻断，禁止套用旧编号。若提供商已响应但候选还没落盘就崩溃，外部调用可能重复计费。数据库写失败后废弃内存实例，必须 restore；损坏或版本不符不会自动回退覆盖。

## 使用

在项目根目录执行。构建机需要 Python 3.10+ 与 pip 或 uv，轻量路径只需 lightweight 可选依赖。测试过 Python 3.11.15。CLI 的 owner 由受信操作者指定，不提供互联网身份认证。生产接入必须从认证会话推导。密钥文件、存档与备份仅限运行账号访问。

```bash
python -m pip install '.[lightweight]'
mkdir -p .runs/m1
python -m moiraloom_server .runs/m1/service.db create --owner alpha
# 将上条输出中的 game 保存到 GAME
python -m moiraloom_server .runs/m1/service.db wait --owner alpha --game "$GAME" --seq 0
export MODEL_ENDPOINT='https://your-provider.example/v1/chat/completions'
export MODEL_NAME='your-model'
export MODEL_KEY_FILE='/run/secrets/model'
# 换成实际配置后，step 会产生一次付费调用
python -m moiraloom_server .runs/m1/service.db step --owner alpha --game "$GAME" --seq 1
python -m moiraloom_server .runs/m1/service.db status --owner alpha --game "$GAME"
```

CLI 的 wait 模拟玩家主动等待。实际游戏使用 Game.request() 获取玩家当前菜单，构造框架 Decision，再用 Game.respond(expected_seq, decision) 提交。AI 每次 await game.step(expected_seq, client)。暂停消费时无需保持模型会话，重新以 Game.restore(store, HOUSING, owner, game_id) 读取。玩家需重取菜单。仓储为同步 M1 接口，M2 接入异步服务时还需线程归属与写队列设计。

## 结果

| 运行目标 | 实际结果 |
|---|---|
| Windows 项目虚拟环境，python -m pytest -q --tb=short | 303 passed，43.35 秒，退出码 0 |
| Ubuntu 24.04.4 LTS，WSL2 x86_64，Python 3.11.15 | uv build --wheel，独立虚拟环境安装 wheel，在仓库外运行 [test_m1.py](../tests/test_m1.py)，19 passed，8.23 秒，退出码 0 |
| Linux 依赖与 CLI | uv pip check 通过，确认 agent_runtime 未安装，create → wait → status 跨进程读取 seq=1、next_role=A |
| Linux 最终 wheel SHA-256 | 723c24ed7ab7db5ef9a8765422d5d98719b3ab1484d319f87f4e4b76fe650bfd |
| Linux 真实 DeepSeek Flash 冒烟 | 3 个进程，9 次模型决策全部 RECORDED。该项在增加同机文件锁前执行，最终包另跑全部 19 项确定性验收 |

真实模型验证通过开发机既有 AgentEval 连接解析器取出同一兼容模型配置，通过子进程标准输入传入 WSL，Linux 模型客户端直接出站，未安装 AgentEval，不把密钥写入存档。M1 玩家仅等待。进程 933890 运行 A、B、S1、S2 后停在 seq 5，下一位 S3；进程 934441 恢复并运行 S3、S4、S5、M2，seq 9 轮到玩家；进程 934688 再次恢复，玩家等待后 A 完成第二次行动，seq 11 下一位 B。九次返回的 total_tokens 合计 20,628。该冒烟不等同于完整真实交易或目标云主机压测。

### 专项用例映射

| 验收点 | 验证内容 |
|---|---|
| Host 步进与权限 | 非玩家阶段拒绝玩家请求，检查旧视图、旧 seq、跨账号拒绝、私信只送达目标角色 |
| O03 / O05 的 M1 部分 | 两世界同名角色隔离，恢复后权限戳变化清空上下文。未覆盖浏览器或 SSE |
| O07 | 第七轮落盘后继续至第八轮第四名 AI；子进程以 os._exit(73) 强制结束，恢复 seq 68 后从 S3 继续，核对剩余四次调用、历史和上次回执 |
| O08 / O14 的 M1 部分 | 候选已保存、最终落盘注入磁盘写入异常，恢复后不再请求模型、消息仅写一次；损坏校验和规则版本不符拒绝加载 |
| O09 / O10 的 M1 部分 | 同机双执行者只调用一次；超时、迟到响应、429、非法工具与错误格式不擅自推进。分布式租约、配额和退避属于 M2 |
| 领域连续性 | 资金拒绝详情只给本人；跨进程边界恢复报价和签约，确认一份协议及 85 万冻结；14 轮固定动作 126 步、112 次 AI 决策、时间与终点一致 |
| 传输 | 真实环回 HTTP 请求与用量记录，共享客户端并发串行，拒绝工具调用、截断或空回复 |

确定性验收不需要模型凭据。Linux 复跑时把测试文件复制到虚拟环境外的临时测试目录，切换到该目录运行，确保导入安装产物。以下用 uv 创建隔离环境。

```bash
T=$(mktemp -d)
uv venv "$T/venv" --python 3.11
uv build --wheel --out-dir "$T/dist"
uv pip install --python "$T/venv/bin/python" "$T"/dist/*.whl httpx pytest
cp tests/test_m1.py "$T/"
(cd "$T" && "$T/venv/bin/python" -m pytest -q test_m1.py)
```

尚未实现 Web、多用户身份服务、持久任务队列、预算与重试调度、自动履约日程、分布式所有权及云部署。完整 O01–O18 仍按阶段推进。本报告仅覆盖 M1。
