# M2 验收与操作说明 · 单机多世界调度

基线 a6886dc。对应[在线服务设计](online-service-architecture.zh-CN.md)的 M2，沿用[M1 的执行和存档语义](m1-acceptance.zh-CN.md)。本次验证在开发机 Windows 与 Ubuntu 24.04 WSL2 上完成。未部署到 DigitalOcean，未调用付费模型。

## 可用入口

- [Service](../src/moiraloom_server/service.py) 面向可信宿主。创建时传入 SQLite 本地文件、GameSpec、共享模型客户端、费率和预算。调用方验证 owner，玩家不可自行指定别人的 owner。list_worlds、status、events、request、submit、wait 和 change 用于玩家交互。控制面操作 unblock、设置额度和对账只供受信管理员使用。
- [Queue](../src/moiraloom_server/queue.py) 维护世界目录、命令去重、租约、事件、账号服务次序和任务游标。[仓储](../src/moiraloom_server/storage.py) 在提交候选和快照的原事务中调用 M2 写入钩子。M1 的直接写入入口不能推进已纳管世界。试验使用新数据库，未导入历史 M1 存档。
- [Ledger](../src/moiraloom_server/billing.py) 管理费率、预留、结算和不确定请求。[Worker](../src/moiraloom_server/worker.py) 支持手动单步、持续消费和优雅停止。作为库时，在一个事件循环中复用 Service 和 ChatClient，使用 await service.run_one() 或 await service.run(stop_event)。等待网络时 SQLite 不持有写事务。停止后先等当前步退出，再关闭 Service、模型客户端。
- 使用独立本地目录存放 WAL、数据库与锁文件，不跨网络文件系统共享。CLI 和单进程库使用同步短事务。Web 接入前仍要测磁盘抖动和事件循环延迟，再决定是否把同步仓储与 Host 放进独立执行线程。没有部署跨机分布式队列。

## 生命周期与持久性

| 场景 | 约束 |
|---|---|
| 创建与提交 | 默认每人 3 个未归档世界，每人最多 1 个 RUNNING，全站最多 3 个。创建与玩家动作按 owner、作用域和幂等键去重。同键不同载荷冲突；受理成功后重发返回已保存的回执 |
| 世界缓存 | 仅缓存等待玩家决策的实例，最多 4 个，访问时淘汰空闲 600 秒的菜单。失效后重新取菜单。AI 每步恢复已提交快照，用完即关闭 |
| 轮转 | 每次只领取一个角色，按账号上次获服务的次序选择已到期任务，再按 ready 时间和入队顺序打破平局。退避中的游戏让出名额。数据库唯一索引约束同时只有一个有效领取槽 |
| 暂停与归档 | READY 可暂停；运行中正在模型调用时设置暂停标志，安全提交后生效。暂停不会清空下一角色。恢复要重新满足准入限制。归档需先脱离 RUNNING，取消未执行任务；日程耗尽标 FINISHED，仅表示本日程结束 |
| 原子提交 | 玩家快照、回执、幂等记录和首任务一起提交。AI 快照、历史、回执、任务完成、下一任务和进度事件一起提交。事件按持久 ID 增量拉取，不返回私有正文 |
| 故障恢复 | 默认租约 90 秒，心跳最多间隔 20 秒，决策超时 60 秒。过期后在下一次领取前回收。每次重领增加 fence，核对 generation、seq、deadline 和实际租约。迟到结果无权覆盖新状态。进程终止后重新启动 Worker 即可接续 |
| 候选恢复 | 成功解码的候选和计费在同一事务持久化。落盘后中断可从候选继续，重新校验签名和当下菜单。若模型名或输入变化，禁止套用旧候选，人工核查后才可显式丢弃 |
| 边界 | 只承诺受保护的世界提交去重。外部服务已收到请求、候选尚未进入库时仍可能重发和产生额外费用。超时、SIGKILL、磁盘故障的恢复都依赖完好的本地卷。数据库 I/O 异常可令消费进程退出，修复后需重启 |

## 预算与阻断

每次实际请求以 (game, seq, fence) 唯一记账，保留模型名、费率版本、UTC 日、用量和金额。计价单位为单一币种的十亿分之一，价格为整数每 token。示例中每百万 token 价格 1 个货币单位，配置值应为 1000。不要跨币种混用数据库。

1. 先检查输入序列化字节数与输出上限。输入采用保守字节门槛，未使用模型方精确分词器。再用 max_input × max(input_rate, cached_rate) + max_output × output_rate 预留。检查全站、账号、世界当日额度及单轮调用上限，任一不足不调用模型。
2. 调用返回后按普通输入、缓存命中、输出实际用量结算。缺失有效用量或中断的请求记 UNKNOWN，保留全部预留，含无法确认费用的 429。使用 ledger.reconcile(ticket, amount) 对照供应商账单一次性修正。额度按尝试发起日计算，账本不是供应商发票。配置错误、计量差异和外部重试仍可能造成实际账单偏差。
3. 当前单步默认最多尝试 3 次，格式不符只额外修正 1 次。429、临时错误按 Retry-After 和退避延迟重试。401 等永久失败、超限、坏档和用尽重试转 BLOCKED。修复后由管理员 unblock，保留已发生费用和单轮调用计数；跨日不自动放行。set_cap 可改持久额度，调整单轮上限需更新服务配置。所有进程使用同一配置。

## 手动试用

安装轻量 wheel 和 httpx。创建私有工作目录，将下列**演示费率**保存为 limits.json。它们只用于复现实验，不是 DeepSeek 价格。启用真实服务前填写实际费率、模型配置和可承受的预算。

```json
{
  "pricing": {
    "version": "fixture-v1",
    "input_rate": 2, "cached_rate": 1, "output_rate": 3,
    "max_input": 500000, "max_output": 500
  },
  "limits": {
    "daily": 1000000000, "per_owner": 1000000000, "per_game": 1000000000,
    "round_calls": 24, "worlds": 3, "capacity": 3
  }
}
```

```bash
python -m moiraloom_server.worker service.db limits.json create --owner alpha --key new1
# 将上一步返回的游戏 ID 赋给 GAME
python -m moiraloom_server.worker service.db limits.json wait --owner alpha --game "$GAME" --seq 0 --key turn1
python -m moiraloom_server.worker service.db limits.json list --owner alpha
python -m moiraloom_server.worker service.db limits.json costs --owner alpha
```

只有 once 和 run 需要 MODEL_ENDPOINT（完整 HTTPS 接口）、MODEL_NAME、MODEL_KEY_FILE，且会产生实际费用。CLI 玩家动作只演示等待。集成端使用 service.request(owner, game) 取菜单并通过 service.submit(owner, game, seq, key, decision) 提交。管理命令 pause、resume、archive 使用 --owner 和 --game。unblock 使用 --game。不要把 CLI 当成公网鉴权入口。

## 验收记录

| 目标 | 结果 |
|---|---|
| Windows 全量 | 328 passed，54.51 秒，退出码 0 |
| Linux 独立 wheel，Python 3.11.15，仓库外执行 M1 + M2 | 44 passed，20.48 秒，其中 M2 新增 25 项。uv pip check 成功 |
| Linux 最终 wheel SHA-256 | 6c1a108503006db5ab8daf4886e3b87a81cd322a702b7ef2c920207f58d0899d |
| [三世界联测](../tools/probe_m2.py) | 三个账号各 14 轮，每轮重新打开 Service、按 abc 顺序轮转 8 次。每世界 126 步、112 次模型桩决策、22,400 测试金额单位。全局 336 次，三个世界均 FINISHED，队列无剩余可领任务 |
| 资源观测 | Linux 联测主循环 19.831 秒，探针主进程峰值 RSS 39,988 KiB。固定等待响应，不含真实推理、Web 和子进程内存，不能当作云服务器容量 |

[专项测试](../tests/test_m2.py)覆盖以下验收点。

| 编号 | 已验证部分 |
|---|---|
| O02–O05 | 跨账号不可访问；同账号两世界私有标记按实际游戏 ID 核对；旧菜单失效；同键重试去重；首次入队失败整笔回滚 |
| O06 | 三账号交替、单一名额、每人和全局上限、退避让行、重启后保持公平顺序 |
| O07 | 子进程提交四名 AI 动作后 os._exit(77)，重新领取从 S3 开始，完成首轮仅八笔已结算 |
| O08 | 候选后写盘失败，模型不重调；另在 H5 交割提交前中断，恢复后仅一次产权变化，卖家到账 850,000。未知调用保留预留并防止重复对账 |
| O09 | 续租、过期重领、旧 fence 拒写，迟到模型返回后无候选进入新步骤 |
| O10 | 模拟 429、503、401、格式不符、超时、输入上限、缺失 usage、日额度和轮次上限。未自动代签 |
| O11、O14 部分 | 进行中暂停、归档、恢复、校验失败只阻断对应世界。浏览器重连与实际磁盘灾难演练留待 M3/M4 |

复跑时先用 uv build --wheel 构建，再在独立 Linux 环境安装该 wheel、httpx 和 pytest，复制 tests/test_m1.py 和 tests/test_m2.py 到仓库外执行 python -m pytest -q。回到项目根目录运行 python -I tools/probe_m2.py 以确保使用已安装版本。探针依赖 Linux resource 模块，使用临时库和固定响应，无需模型凭据。
