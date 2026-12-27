# MoiraLoom 在线服务架构与 DigitalOcean 单机部署方案

状态为设计提案，代码基线为 `0a3f73b`。目标是在一台 1 vCPU、2 GiB RAM、50 GiB SSD 的 Basic Droplet 上运行邀请制、单人独立市场内测。本文定义待实现的服务契约和人工部署流程，仓库当前尚无可上线的 API、Web 镜像和部署清单。

## 1. 决策与边界

| 决策 | 首版 | 约束及退出条件 |
|---|---|---|
| 玩家关系 | 多个账号，每人可拥有多个世界，每个世界一个人类席位 | 不开放多人共管同一世界、访客旁观、客户端导入任意快照 |
| 运行单元 | 一个 Caddy 容器，一个应用容器，单进程单事件循环 | 前端静态产物由 Caddy 提供。API、世界管理器与逻辑 Worker 共进程，不启第二个 ASGI worker |
| 持久化 | 单机本地 SQLite WAL，短写事务和单写队列 | 先不部署 PostgreSQL、Redis、消息代理。拆到多机前迁移数据库 |
| AI | 一个全局模型请求名额，每个世界至多一个在途动作 | 仅文本模型，无工具、无 Shell。独立沙箱模式留在其他运行环境 |
| 时间 | 玩家主动推进，AI 在规定机会行动，离线不按墙钟补演 | 使用场景提供的日程，暂不绑定通用仿真内核 |
| 运维 | 手工开机配置、发布、备份、恢复和扩容 | 不依赖云初始化脚本、CI 自动发布、付费自动备份或自动扩容。游戏自动存档与 HTTPS 续证保留 |

按 [Droplet 价格表](https://www.digitalocean.com/pricing/droplets) 的 Basic 常规档，1 vCPU / 2 GiB / 50 GiB、2,000 GiB 流量额度为 **12 美元/月**。模型、域名、超额流量、异地副本、税费另计。选区前从实际玩家网络测 HTTPS 延迟，从目标区域测模型连通性和延迟。

### 已知容量与未知项

[轻量执行器实测](research/serial-runtime.zh-CN.md) 中，八个角色的真实市场走完 14 轮，两个进程分段运行的峰值分别为 28.59、30.57 MiB。112 次决策调用 113 次，合计 1,249,071 token，平均每轮 19.9 秒。100 个世界、800 个逻辑角色的长测峰值 59.32 MiB，模型固定返回等待。上述均为 Windows 作业提交内存，未覆盖 Linux、HTTP、浏览器连接、生产数据库负载或 100 个同时推理的世界。

按该样本粗估，一个名额每分钟约能处理 3 个完整市场轮次。若三个世界同时推进并公平轮转，最后一个约一分钟才完成，首条进度应在排队后立即可见。**初始只发 5 个邀请，每账号最多 3 个未归档世界、1 个推进中世界，全站最多 3 个推进中世界**。这是可调整的准入策略，不是已验证容量。超额在动作受理前提示，不默默积压付费任务。

## 2. 物理部署与模块边界

```mermaid
flowchart TB
    Browser[玩家浏览器] -->|HTTPS / REST / SSE| Edge
    subgraph VM[DigitalOcean / Ubuntu 24.04 LTS]
      Edge[Caddy + 静态前端] -->|内部网络 app:8000| API
      subgraph Server[单个 Python 进程]
        API[FastAPI / 身份与授权] --> Hub[世界目录与每世界串行执行]
        Hub --> Host[WorldManager / Registry / Visibility]
        Host --> Game[场景规则 / World / 消息 / 信息 / 承诺]
        Hub --> Scheduler[公平调度器]
        Scheduler --> Controller[AgentController / 轻量适配器]
        Controller -->|决策送回 Host 校验| Host
        Hub --> Store[存档与任务仓储]
        Scheduler --> Store
        Store --> Events[已提交事件与进度]
        Events --> API
      end
      Store --> DB[(宿主机本地 SQLite)]
    end
    Controller -->|出站 HTTPS| Model[模型服务]
```

同进程部署使浏览器看到的菜单与后续提交命中同一份 Host 绑定。当前 Host 的 pending、Registry、Delivery 和句柄都在内存中。直接水平复制 API 会产生同一世界多个所有者和无效菜单。网络请求异步等待，SQLite 写入由专用线程拥有的单连接串行执行，读取使用短期只读连接。所有 Host 操作留在所属事件循环，禁止跨线程传递活的 World。模型调用期间不占数据库事务，其他世界仍能读取或提交。

| 仓库已有能力 | 服务层要补的部分 |
|---|---|
| [WorldManager](../src/moiraloom/host/manager.py) 的 create、pause、resume、request、respond、checkpoint、restore | 持久世界目录、授权、活动实例缓存、单步 AI 入口、可恢复的调度进度 |
| [控制器协议](../src/moiraloom/controllers/agent.py) 和 [隔离运行时](../src/moiraloom/controllers/runtime.py) | 复用 AgentPlugin、Runtime 和 AgentController 契约，单独实现无工具 HTTP 插件，保留原沙箱要求 |
| [串行探针](../tools/probe_serial.py) | 拆除 win32job、手工测试入口和本地 AgentEval 数据库依赖，改用部署密钥、异步客户端、超时、配额和权限重建 |
| [场景](../scenarios/real_estate/investigation.py) 的 CHECKED_MARKET、[交易](../scenarios/real_estate/trading.py) 与 [时间推进](../src/moiraloom/commitments/service.py) | 场景注册表绑定 information_market 0.2、规则清单、角色顺序、时间策略和结局判定 |
| [Information 检索](../src/moiraloom/information/retrieval.py) 的临时 SQLite 和已有 World 状态 | 临时索引按角色可见集合重建，服务数据库独立保存权威快照，禁止混用两者 |
| [第四局审计](research/deepseek-market-4.zh-CN.md) 和 [重放工具](../examples/one_house/audit.py) | 持久化服务动作序列、时间变化及结果，离线重放不再请求模型 |

建议新增 `src/moiraloom_server/`（api、identity、worlds、scheduler、runtime、storage、events、ops）、`web/one-house/`、`deploy/droplet/` 和 `tests/server/`。领域规则仍归 scenarios，核心框架不导入 FastAPI。现有 [打包配置](../pyproject.toml) 从 src 找包，镜像必须显式打包或复制 scenarios，抽出 live.py 中的菜单转换与提示构造，不能依赖开发机的 examples、tools 或 .venv-probe。首版只交付 Linux 轻量路径。

## 3. 多用户、多世界与访问控制

### 身份

管理员通过本地管理命令生成一次性、有失效时间的随机邀请，库内只存摘要。兑换时在事务中占用邀请码并创建账号，设置登录名和密码。使用成熟库的 Argon2id，实测参数和限制并发登录以免耗尽内存。登录成功轮换随机会话，服务端存摘要；Cookie 使用 Secure、HttpOnly、SameSite=Lax，写操作校验 Origin 和 CSRF 令牌。初始建议空闲 24 小时、绝对 7 天过期。退出或封禁立即撤销会话，断开 SSE。登录限速按账号与来源同时执行。参照 [OWASP 会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)。

账号 ID 稳定映射到 Host principal。浏览器只得到不可预测的公开游戏 ID。服务端按登录账号查找 membership，再解析 WorldRef、角色、权限代次和内部会话 key。不能接收浏览器提供的 principal、actor、内部 key、模型 URL 或 WorldRef 作为授权依据。无权访问与不存在统一返回 404。管理员默认只见指标和脱敏失败原因，调阅私有对局需另行授权并记入审计。邀请页说明模型处理、对局日志、保留期限及删除方式，提示不输入真实身份和房产资料。

### 世界标识及寿命

- 公开 game_id 指向唯一 (world_id, branch_id)。玩家可以同时保存多个市场，H4、B 等场景内标识跨局重复，不能单独作为存储键。
- 创建以用户和幂等键去重。场景从服务器白名单选择，首版人类 M1，AI 为 A、B、S1–S5、M2。调用 create 后先存初始 Checkpoint、成员、规则版本和首事件，再返回 201。
- 内存 key 只放在活动目录。按需 restore，同一游戏只有一个装载任务，跨世界轮转。建议最多 4 个热世界，闲置 10 分钟在安全点 checkpoint 后 close；待决策、在途或存档未确认的世界禁止淘汰。界面长时间停留后允许重新申请菜单。
- 读档默认从最后提交点继续。主动回到历史存档时创建新分支与新 game_id，原分支只读保留。复制截至该点的已授权上下文，重新生成所有动作令牌。内测可先只开放最新续玩，分支恢复由管理员操作。
- 暂停只在无运行中 Agent、无附着运行组时执行。断开浏览器不撤销已受理动作，已批准的一轮可完成，之后不启动下一轮。显式暂停设置 pause_requested，当前角色安全提交后释放运行组并保存游标，恢复时先完成本轮剩余角色。
- 归档先停止领取任务、增加代次、撤销菜单、断开推送并保存终态。归档默认只读。删除先禁止访问，再按保留策略清除历史、索引、作业及备份中的到期副本。建议内测私有日志 14 天、归档世界 30 天，删除窗口与手动备份清单一并记录。

| 状态 | 可接受操作 | 后续状态 |
|---|---|---|
| READY | 看视图、提交一次动作或等待、暂停、归档 | RUNNING / PAUSED / ARCHIVED |
| RUNNING | 查看最近已提交投影、订阅进度、申请暂停 | READY / PAUSED / BLOCKED / FINISHED |
| PAUSED | 恢复、归档 | 原 READY 或 RUNNING |
| BLOCKED | 查看安全原因、恢复预算或人工处理 | RUNNING / PAUSED |
| FINISHED | 查看结算、归档 | ARCHIVED |
| ARCHIVED | 查看历史、请求删除 | 删除 |

缓存是否驻留与业务状态分开。暂停时保存 resume_state。浏览器掉线不等同于世界暂停、退出账号或删除游戏。

## 4. 浏览器协议与一次行动的完整路径

同源 REST + SSE，所有地址以 `/api/v1` 开头。SSE 只通知“哪个游戏有新进度”，由浏览器按当前权限重新读取。禁止把世界快照、AI 私信、模型原文、内部错误或后台任务负载推给前端。

| 方法和路径 | 契约 |
|---|---|
| POST /invitations/redeem、/sessions；DELETE /sessions/current | 注册、登录、注销 |
| GET、POST /games | 分页列本人的游戏；幂等创建 |
| GET /games/{g}、/view | 读状态、日历及玩家投影。READY 时由 Host.request 签发当前菜单；运行时只返回已提交且权限仍有效的只读投影 |
| POST /games/{g}/actions | 提交当前菜单选择，含等待。必须携带 Idempotency-Key。返回 202 和 command_id |
| GET /games/{g}/commands/{id} | 查询受理、玩家回执、本轮进度、完成或阻塞原因 |
| GET /games/{g}/events | SSE 以游戏内 seq 排序，支持 Last-Event-ID、心跳与重连 |
| GET /games/{g}/conversations、/history、/information | 使用 Host 的 conversations、history、search、explain，校验作用域和限页，句柄失效时重新获取 |
| POST /games/{g}/pause、/resume、/archive | 管理状态变化也走幂等命令与版本检查 |

示例请求体，外层服务负责把 action_id 映射为当前菜单项，最终经 Codec 和 Registry 校验。

```json
{
  "expected_seq": 47,
  "request_id": "current-request",
  "view_token": "current-view",
  "action_id": "current-option",
  "args": {"text": "请确认目前可公开的交房条件。"}
}
```

1. 认证和成员校验后，先以 (game_id, user_id, idempotency_key) 查旧命令。同键同载荷返回原 command_id，不被新的 seq 拒绝；同键不同载荷返回 409。旧回执仍按当前权限投影。
2. 锁定游戏，校验 READY、权限代次、expected_seq 和菜单。多标签页竞争只有一个能推进。过期菜单返回 409 VIEW_CHANGED；格式错误 422；配额或队列满返回 429 与 Retry-After。受理前失败不扣行动机会。
3. 在内存调用 respond，生成玩家结果、候选快照、进度及后续作业。一个短事务按原 seq 条件更新，写入命令、快照、动作日志、首个任务和通知，成功后才返回 202。若落盘失败，丢弃已推进的内存实例，从持久版本重建。提交结果未知时先按幂等键查询。
4. 区分“协议层未受理”和“规则层拒绝”。后者沿用场景规则，占用一次机会，保留私有回执；等待、拒绝均可能不改 World revision，但调度 seq 必须前进。前端不能把 RECORDED 显示成签约或交割。
5. SSE 仅在事务提交后发送，按 seq 去重。断线重连只补当前可读事件；游标过旧返回 resync，重新取投影。限制每账号连接数，慢客户端丢弃并重连，禁止长时间持有 SQLite 读事务。浏览器关闭后通过 GET 查询即可恢复进度。

## 5. Agent 调度、时间和费用

### 5.1 从整轮推进改为逐角色提交

现有 WorldManager.agents 在同一异步任务里遍历所有 seat，运行时禁止 checkpoint。不能在每次调用后从浏览器进程直接保存，也不能简单把整轮包装成可重试任务。建议在 Host 内新增公开的单角色步骤接口，复用现有绑定、投影、决策校验、_commit、通知和确认逻辑。返回安全的步骤结果后退出 running 区间，再生成 checkpoint。连接上下文的进入和退出由同一任务负责，服务代码不直接操作私有 _Session。

```text
玩家动作提交 → 固定本轮角色序列和日历 → 排入首个角色
领取一个世界的下一步 → 检查代次、预算和角色权限 → 构造 DecisionRequest
加载该角色已授权历史和上一回执 → 单次模型调用 → 暂存候选
重新校验游戏 seq、规则版本、权限和选项 → 经 Host 应用
事务提交快照、历史、回执、费用、任务游标和事件 → 释放名额
仍有角色则世界回到队尾，否则进入时间推进或下一次玩家决策
```

- 每账号最多一个推进中的世界，账号间轮转，每次只执行一个 AI 步骤。按最早 ready_at 选可运行账号，最近被服务的排最后。退避期间让出名额。多世界不得同时借用同一角色上下文。
- 默认每世界并发 1，全局 1。单次成功步骤只创建下一个步骤。任务唯一键为 (game_id, generation, round_no, step_no)。租约使用 UTC 时间和递增 fence，领取时原子递增。默认 HTTP 总超时 60 秒，租约 90 秒，每 20 秒续租。晚到结果若 fence 或 generation 不符只记审计，不能更新世界。
- 模型请求不持有写锁。连接失败、429 和临时 5xx 遵守 Retry-After 或抖动退避。每步骤最多 3 次请求，含至多一次格式修正；鉴权失败、无余额或多次失败转 BLOCKED，允许管理员修复后继续。禁止伪造模型行动或自动改成同意交易。主动等待只由角色或明确版本化的超时策略产生。
- 固定日程对照版保留第四局顺序，第一步 M1，此后 A、B、S1 到 S5、M2。新内测版独立定义日程版本。后续按新消息、预约、调查完成、合约期限及角色主动计划唤醒，先通过对照测试再替换全员轮转。

### 5.2 三种时间

现实 UTC 用于会话、租约和计费。round_no 用于调度。世界 tick 用于领域规则。进程重启、夜间休眠、模型超时均不能自行推动 tick。

场景提供下一决策日和最早到期点，复用 CommitmentService.next_due / advance 处理调查与交易的中间事件。next_due 负责规则到点执行，不替角色安排决策。若有待回应的报价且下一轮将在失效日或之后，应在最后一个仍有效的 tick 插入受限回应机会，或明确告知本次为最后机会。无更晚合法整数 tick 时不能倒退时间或自动续期。一个事件对同一角色最多触发一次额外机会，限制每个世界日的行动数，防止无限协商。

**H4 回归样例。** 第 15 日提交、第 17 日失效，下一常规日是 20。菜单应显示当前及下一次可行动日；若策略允许，应在第 16 日提供额外机会。第 30 日签署、最早 60 日交钥匙、截止日 65 的合同，交钥匙窗口为 [60,65)。第 30 日可结束新撮合，不能直接结算未完合同。显式进入履约阶段，玩家确认推进后在 60 日唤醒卖方，等待时仍可安排 62、64 日机会。卖方提交证据才可结算，65 日仍未履行交领域规则处理。测试夹具使用第四局条件，禁止把天数写死在通用 Host。

### 5.3 记忆和费用控制

角色上下文按 (租户、世界、分支、角色、授权代次) 分区。每次创建新请求，加载固定角色提示、当前可见事实、已确认的私有历史、最新动作回执、未完成事项和当前菜单。旧动作 ID 不可重用。历史中标记来源和可见范围，权限变动时丢弃旧摘要与旧句柄，从仍授权的事件重建。Information 的世界记录、角色陈述和角色自己的推测分别存放，摘要不得提升事实等级。禁止向模型提供数据库凭据、其他世界数据和系统管理工具。

首版先以完整历史验证可比性，再设上下文上限与滑动窗口，保留开放合同、证据引用和近期谈判。按配置的输入缓存命中、未命中和输出费率计算费用。每次调用前预留预计上限，返回后按实际 usage 对账；无用量标记未知并保留保守预留。按账号、世界及全局设置日预算和单轮次数上限。预算触顶暂停，不删除已有进度。串行降低资源压力，不能消除全历史重传的费用。

## 6. 数据模型与一致性

首版数据库 `/data/service.sqlite3`，仅 app 挂载本地目录。启用 foreign_keys、WAL、synchronous=FULL 和有限 busy_timeout。使用单写者，禁止模型调用或网络推送跨事务。WAL 要求同主机访问，不能用网络共享盘作为多机数据库，见 [SQLite WAL](https://www.sqlite.org/wal.html)。

| 表或记录 | 关键字段与约束 |
|---|---|
| users、invites、sessions | user_id、状态、凭据摘要、expires_at、revoked_at；邀请码兑换唯一 |
| games、members | game_id、owner_id、world_id、branch_id、scenario、version、manifest、state、resume_state、seq、revision、tick、generation、head_save_id；唯一 world + branch，首版唯一游戏人类席位 |
| saves | save_id、game_id、seq、checkpoint_version、facts_blob、progress、principal、role、ref、round、step、calendar_version、context_highwater、digest；唯一 game + seq |
| commands | game_id、user_id、key、payload_hash、command_id、status、receipt_ref、accepted_seq；按游戏、用户、键唯一 |
| jobs、attempts | step_id、game_id、generation、round、step、actor、base_seq、ready_at、lease_until、fence、state；attempt_id、input_digest、candidate、usage、错误分类。索引 state + ready_at |
| role_history | game_id、role、access_epoch、step_id、seq、prompt_version、visible_refs、answer、receipt、计划与摘要版本；同一步只追加一次 |
| events、outbox | game_id、seq、ordinal、内部动作、前后版本和校验摘要；通知仅存安全事件类型与作用域；按游戏序号增量获取 |
| budgets、usage | 按账号、世界和 UTC 日预留与结算；attempt_id 唯一，记录模型、缓存用量、计价版本及未知用量 |
| schema_migrations、audit | 数据格式版本、执行时间、操作人、对象和结果，不写密钥或聊天正文 |

游戏 seq 是服务提交序号，不能由世界 revision 推导。一次动作可以无世界变化，时间推进也可以产生多个世界变化。存档指针、动作事件、上下文高水位、下一任务和通知必须原子切换。工作租约、候选暂存和计费预留单独短事务处理，不推进游戏 seq。所有子表按 game_id 建外键和查询索引。持久快照用版本化数据格式，拒绝加载不受信任的 pickle。

### 恢复协议

1. 启动检查迁移版本、规则清单和本地磁盘，扫描 RUNNING 任务，未过期租约等待或由已确认退出的单机实例安全移交。只有领取新 fence 的执行者能继续。
2. 取 head_save，校验摘要、ref、成员、场景与规则版本、上下文高水位和进度。Host.restore 后核对重新导出结果。重新签发 binding、request_id、选项和视图令牌。不可把历史 session key 当作有效钥匙。
3. 读取下一个未完成 step，按当前权限重建观察。已存候选只在输入语义、领域目标、规则与权限仍匹配时使用，用稳定逻辑目标重新绑定。无法唯一匹配时丢弃候选并重新决策，禁止重放临时菜单编号。
4. 同一事务内写入动作结果、更新 head_save、标记任务完成并加入下一步骤。条件更新必须命中预期 seq、generation 和 fence。写失败时销毁内存副本并从最后提交点恢复。模型可能重复计费，世界效果必须去重。
5. 每步保存最新恢复点，保留前一个完好版本及每轮边界。建议先保留最近 14 轮，压缩前验证可从检查点和已采纳事件恢复；损坏时隔离游戏，按最新完好点重放并校验，无法证明完整时转人工，禁止静默丢回合。

| 故障注入点 | 预期行为 |
|---|---|
| 接收后响应丢失 | 相同键查到同一个 command_id，不重复扣费或创建任务 |
| 调用模型前崩溃 | 过期租约重新领取，前序七个已完成角色不重跑 |
| 提供商已收请求，候选尚未落盘 | 记录费用未知，受限重试，不能保证外部请求恰好一次 |
| 候选已保存，应用前崩溃 | 校验并重新绑定候选，成功时不再调用模型 |
| 已修改内存，数据库事务失败 | 丢弃内存副本；从持久点恢复，不能向浏览器发布未提交结果 |
| 已提交，SSE 尚未送达 | 从 outbox 继续发送；断线客户端可重取状态 |
| 规则不兼容、磁盘满或快照校验失败 | 停止接收推进，保留可读数据和诊断，不以空世界覆盖 |

## 7. 单机手工部署手册

以下为服务实现后的交付约定，命令中的镜像、域名、管理入口和文件需由后续开发提供。当前不创建云资源、不运行线上命令。首版不在 Droplet 编译前端或构建大型镜像。

### 7.1 初始资源预算

| 项 | 初始预算 | 调整依据 |
|---|---:|---|
| Caddy 和前端 | 内存上限 128 MiB | 静态资源、TLS、SSE 连接峰值 |
| app，含 API、SQLite、调度和模型客户端 | 内存上限 1,024 MiB | 单进程、全局推理并发 1，限制请求体、上下文与连接数 |
| Ubuntu、Docker、文件缓存及余量 | 约 896 MiB | 只是预算差额，需看主机可用内存和 OOM 事件 |
| 系统和镜像 | 约 15 GiB | 保留当前及上一个可回退版本 |
| 主库、历史、WAL | 约 18 GiB | 监控 WAL 积压、事件保留和单局大小 |
| 本机临时备份、日志 | 约 10 GiB | 在线备份前检查实际库大小与可用空间，超过预算改用外部存储或先扩盘 |
| 磁盘余量 | 约 7 GiB | 实际以 df 为准，容量不足时先拒绝新局 |

单核共享，不给每个角色启动进程。CPU 争用时优先保证 API 响应和落盘。限制后台压缩、清理与备份，避开活跃对局。镜像使用不可变摘要和固定依赖，验证 Linux amd64、Python 版本、SQLite FTS5、证书链、时区和非 root 写权限。

### 7.2 准备与网络

1. 在控制台手工创建 Ubuntu 24.04 LTS Basic Droplet，选择上述规格和 SSH 公钥。不勾选付费自动备份。保留控制台应急入口，建立专用部署账号、验证第二个 SSH 会话后再收紧密码与 root 登录。Docker 管理权限仅给受信主机管理员。
2. 云防火墙入站仅 80/443 TCP 面向玩家，22 TCP 限制管理来源；配置 IPv6 时同步检查。数据库、应用 8000 和 Docker API 不发布公网端口。检查实际 IPv4/IPv6 暴露面，[Docker 端口发布可能绕过 ufw](https://docs.docker.com/engine/network/packet-filtering-firewalls/)。
3. 手动安装 [Docker Engine 与 Compose 插件](https://docs.docker.com/engine/install/ubuntu/)。将测试域名 A 指向公网 IPv4；仅在 IPv6 可用时配置 AAAA。Caddy 使用持久化证书目录，[自动 HTTPS](https://caddyserver.com/docs/automatic-https) 负责申请和续期。
4. 准备 `/opt/moiraloom/` 下的 compose.yaml、.env、Caddyfile、data/、caddy-data/、secrets/、backups/。data/ 归应用 UID，证书目录按网关镜像权限设置；secrets/ 与 backups/ 仅授权用户可读。模型令牌与会话密钥分别以只读文件交给 app，不将本机 AgentEval 数据库、插件预设、开发 SSH 私钥或 .runs 上传。配置只允许管理员设置模型服务地址。
5. 在开发机或独立构建机制作网关镜像（Caddy 加静态 dist）与 app 镜像，推送到受控镜像仓库或手动传输镜像归档，记录源码提交、镜像摘要、数据库版本和场景清单。人工填写 .env 中的 EDGE_IMAGE、APP_IMAGE、PLAY_DOMAIN。数据库和密钥不进入镜像层。

### 7.3 建议交付的 Compose 和 Caddy 配置

```yaml
services:
  app:
    image: ${APP_IMAGE:?use a pinned app image}
    user: "10001:10001"
    command: ["uvicorn", "moiraloom_server.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
    environment:
      DB_PATH: /data/service.sqlite3
      MODEL_CONCURRENCY: "1"
      MODEL_KEY_FILE: /run/secrets/model
      SESSION_KEY_FILE: /run/secrets/session
    volumes:
      - ./data:/data
      - ./secrets/model:/run/secrets/model:ro
      - ./secrets/session:/run/secrets/session:ro
    mem_limit: 1024m
    stop_grace_period: 100s
    restart: unless-stopped
    logging:
      driver: local
      options: {max-size: "10m", max-file: "3"}
  edge:
    image: ${EDGE_IMAGE:?use a pinned web image}
    environment:
      PLAY_DOMAIN: ${PLAY_DOMAIN:?set the test domain}
    ports: ["80:80", "443:443"]
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./caddy-data:/data
    mem_limit: 128m
    restart: unless-stopped
    logging:
      driver: local
      options: {max-size: "10m", max-file: "3"}
```

```caddyfile
{$PLAY_DOMAIN} {
    handle /api/* {
        reverse_proxy app:8000
    }
    handle {
        root * /srv
        try_files {path} /index.html
        file_server
    }
}
```

模型端点、名称、价格和预算通过服务配置文件或非敏感环境变量补全，缺配置时阻止付费任务。内网应用只信任网关提供的转发信息。Caddyfile 保留 /api 路径；管理命令通过 SSH 执行，不开放公网管理端。持久目录必须在部署前建立，特别是 bind mount 的密钥必须是普通文件，容器 UID 必须可读。

### 7.4 首次启动、升级和回滚

约定应用镜像提供下列管理 CLI。首次部署依次执行，每步检查返回码。启动前确认当前目录、镜像摘要、空库或既有库版本，禁止将空挂载误判为新安装。

```bash
cd /opt/moiraloom
docker compose config --quiet
docker compose pull
docker compose run --rm --no-deps app python -m moiraloom_server.ops migrate
docker compose up -d app edge
docker compose ps
docker compose exec app python -m moiraloom_server.ops status
docker compose exec app python -m moiraloom_server.ops invite --uses 1 --ttl 24h
```

从外部网络验证 HTTPS、证书链、前端资源、登录、SSE 首事件、创建世界、一次真实决策和断线续玩。首次邀请仅发给管理员测试账号。私有 readiness 检查数据库、迁移版本、只读状态、调度器心跳与密钥可用性，不触发模型调用。存活探针只检查进程能否响应。模型不可用时保留只读和登录能力，禁止重启风暴。

**手动升级**。记录旧镜像摘要和数据库版本，开启维护模式，拒绝新推进，调度器停止领取并等待进行中的步骤提交或过期。保存并校验备份后停止旧 app，更新镜像、单独迁移、启动并执行冒烟测试。确认恢复有效再解除维护。单机升级有中断，维护时明确提示玩家，不承诺无停机。

**手动备份**。每个内测日结束、迁移前及扩容前，使用管理命令调用 [SQLite Online Backup API](https://www.sqlite.org/backup.html) 生成一致副本，不单独复制活库主文件。对副本执行 integrity_check、foreign_key_check，并恢复一个样例世界核验 revision、产权和游标。记录时间、大小、摘要、应用与规则版本，加密后复制到主机之外；恢复材料与密钥分开保存。本地副本不能抵御整机丢失。无自动备份时，整机损失最多可恢复到最近一次成功外部副本；手动漏做就没有固定恢复点保证。

**回滚与灾难恢复**。兼容迁移可切回旧镜像；不兼容时维持维护，保留故障库，使用匹配版本和备份在新目录恢复，确认未混入旧 WAL/SHM，轮换会话并隔离历史在途请求。先禁用付费推理，核对存档后再启用。若已有新提交，先评估变更损失，禁止直接覆盖。单机故障时在替代 Droplet 上恢复相同目录和密钥、验证后切换 DNS，并确保旧节点不能继续消费任务。

## 8. 观测与后续扩容

只记录短期关联 ID、队列深度、每阶段耗时、世界数、错误分类、模型用量、重试、预算、存档耗时、WAL 大小和主机资源。禁止在访问日志记录邀请码、完整请求体、私信、模型原文或 Cookie。运维首版通过 SSH 查看 compose ps、stats、受限日志和 ops status；主机指标用 free、df、vmstat。日志轮转和容量预警与数据保留分开。

下列为初始决策阈值，压测后校准。区分排队、推理和存储延迟，不能把模型限流当成 CPU 不足。

| 连续观测信号 | 优先动作 | 再升级 |
|---|---|---|
| 15 分钟内排队 P95 超过 5 秒，CPU 低于 60%，无明显 429 | 降低无效唤醒，测试跨世界并发从 1 到 2，再到 4 | 增加 Worker，按世界分配 |
| 模型 429 或每局费用超预算 | 退避、缩短上下文、控制角色唤醒、限制准入 | 调整模型配额，避免盲目加进程 |
| CPU 持续超过 75%、API P95 超 1 秒（排除推理）或内存超过 80% | 检查慢查询、阻塞、缓存和泄漏 | 停机升至 2 核 4 GiB 等兼容规格 |
| SQLite 写等待 P95 超 100 ms、繁忙错误或 WAL 持续增长 | 缩短事务、关闭长读、检查 checkpoint | 迁移 PostgreSQL，并拆分服务 |
| 磁盘使用超过 75% 或不足以生成下一份备份 | 限新局、转移已验证备份、清理到期副本 | 评估独立存储或扩盘 |

### 演进次序

1. **单机调优**。压测单世界顺序不变、跨世界并发 2，设置上游限流和每人公平预算。即使扩容，也不要在 SQLite 上直接开多个独立 Host 所有者。
2. **垂直扩容**。维护、排空、校验备份、正常关机后手动 Resize。优先仅改 CPU 和内存，目标套餐须容纳原磁盘，磁盘扩大会永久改变最小可选规格。按实际磁盘占用预留停机时间，见 [DigitalOcean 调整规格](https://docs.digitalocean.com/products/droplets/how-to/resize/)。
3. **换库**。保持 Store 接口，维护窗口内冻结写入，迁移账号、世界、快照、上下文、去重键、任务、事件和计费。核对行数、快照摘要、外键与重放，切换唯一主库，旧库只读保留。PostgreSQL 领取任务时用行锁与条件更新，租约和 fence 仍生效。
4. **拆分多机**。API 只管认证、路由和投影读取。每世界由一个 Worker 持有 Host，菜单和决策请求都路由到该 Worker；切换所有者必须重发菜单。先拆无状态推理执行器也可，远端只接收已授权上下文并返回候选，不能写 World。私网传输、双向服务认证、全局模型配额与逐世界单写不变。云负载均衡和独立消息代理按实际瓶颈再引入。

## 9. 开发里程碑与验收

| 阶段 | 可交付范围 | 放行标准 |
|---|---|---|
| M1 | Linux 轻量插件、单角色 Host 步骤、版本化场景和快照 | 不依赖 Windows 与本机模型库；第七轮切进程后继续 |
| M2 | SQLite 仓储、任务恢复、预算、公平队列 | 注入失败后无重复世界效果，不跨账号复用上下文 |
| M3 | 邀请制 API、SSE、玩家工作台 | 两个浏览器各自游戏、断线、续玩、旧页面提交 |
| M4 | 镜像、管理 CLI、手工部署与恢复演练 | 目标机实测通过后才发外部邀请码 |

实施结果见 [M2 验收](m2-acceptance.zh-CN.md) 和 [M3 验收及本地启动](m3-acceptance.zh-CN.md)。下表为验收要求，未在报告中验证的部分仍待验收。每项保存环境、镜像摘要、场景版本、请求与任务关联 ID、结果和资源采样；真实模型和固定响应分开出报告。

| ID | 操作 | 必须观察到 |
|---|---|---|
| O01 | 两路并发兑换同一邀请码 | 只创建一个账号 |
| O02 | 账号甲访问乙的视图、历史、事件、命令和调查句柄 | 均不可获取数据，连存在性也不披露 |
| O03 | 同用户两世界同角色写入不同随机标记，重启再查询 | 输入与输出均不含另一局标记 |
| O04 | 两标签页同时提交，网络重发同一请求 | 同键同响应、异载荷冲突，只有一次玩家动作 |
| O05 | 角色撤权或恢复后使用旧菜单、旧 SSE 与历史摘要 | 旧令牌失效，无越权重发 |
| O06 | 三账号同时推进，某世界超时退避 | 每世界至多一个动作，全局一个调用，其他账号可继续 |
| O07 | 单轮第 4 个角色完成后终止进程 | 从下一个角色继续，无重复收费记录或世界动作 |
| O08 | 模型返回后、提交前后分别崩溃 | 已存候选可安全复用，未知调用单独对账，产权只转一次 |
| O09 | 旧租约持有者迟到、重试任务重复领取 | 旧 fence 被拒，只有新持有者可写 |
| O10 | 模拟 429、畸形输出、欠费和日预算用尽 | 次数受限、可暂停恢复，无自动代签 |
| O11 | 关闭浏览器、重连和事件游标过旧 | 可续玩，无离线自行推进、重复通知或事件泄漏 |
| O12 | H4 第 15 日短报价，第 30 日签约后跨至第 60 日 | 无无声跨过回应机会；第 62 日可交割，第 65 日不可用旧期限交割 |
| O13 | 使用固定决策重放第四局及已记录履约步骤 | H4 归 B，S3 收 775,000，B 余额 124,200，无冻结；不请求模型 |
| O14 | 模拟磁盘满、损坏快照、错误规则版本 | 阻断写入、拒绝错误版本，不覆盖完好存档 |
| O15 | 从异机副本恢复到空目录并回退版本 | 账号、存档、历史、交易及调度游标核对一致 |
| O16 | 外网检查、证书与日志抽查 | 仅预期端口可达，无模型密钥、会话或私信泄漏 |
| O17 | 目标机 1、2、3 个活跃世界，各 14 轮固定响应，再做经预算批准的真实推理 | 记录 CPU、内存、队列、首事件、整轮等待、token 与费用，无 OOM、无丢档；普通 API P95 目标低于 1 秒 |
| O18 | 单机升级、关闭旧进程并恢复新版本 | 维护期不收新任务、无双写，旧客户端重新同步 |

O13 需要私有初始快照与可重放日志或等价的受控夹具。公开的 [第四局脱敏记录](research/deepseek-market-4.json) 用于核对结果，不能单独恢复完整私有观察。上线前优先验证 O02、O04、O07–O10、O15、O17；任一隔离、资金一致性或恢复用例失败时不开放外部访问。
