# MoiraLoom 通信模块技术选型与详细设计

**状态**　原始设计基线。首版已实现，实际接口、限制与测试结果见[通信验收记录](communication-acceptance.zh-CN.md)。目标版本 v1，适用于人类、脚本和外部 Agent。本文细化[角色通信草案](role-communication.zh-CN.md)，用[房产市场](real-estate-market.zh-CN.md)验收。基线为当前工作区，包含尚未提交的 Host、市场和 Runtime 接入代码。

## 1. 选型结论

在 World 中记录谁对谁说了什么。由 Visibility 决定当前角色能看到什么，Controller 使用现有决策协议收发。首版不引入 Evennia、Synapse、Matrix SDK 或消息中间件作为运行依赖。一次世界提交就能同时保存发言与发送时受众，不需要在 World 和独立聊天室之间处理双写失败。

| 候选 | 最有价值的能力 | 直接采用的代价 | 决策 |
|---|---|---|---|
| Evennia | 游戏频道、发言和收听权限、逐人过滤 | 引入 Django 模型、账号、Typeclass 和另一套权限及日志状态 | 采用交互语义与测试思路，不移植类 |
| Matrix 协议与 Synapse | 事件时成员资格、历史策略、请求去重、分页与私有回执 | 外部房间和用户要随世界分支复制，服务器顺序与世界版本要协调 | 采用规则设计，保留将来的人类客户端网关选项 |
| 现有 World + Visibility + Controller | 同一快照生成选项、校验权限、提交、投影 | 需要增补通信领域规则和角色投递进度 | 首选。没有新增常驻服务 |
| 独立消息代理 | 跨进程通知、重试 | 无法单独判断世界权限，首版没有跨进程消费需要 | 以后只传已提交记录的通知，接收端重新鉴权 |

**直接复用的边界**　这两个上游项目没有适合直接放进核心提交路径的独立模块。若将来明确要求真实 Matrix 客户端接入，可部署 Synapse 并复用其客户端同步与设备会话，网关只发布当前用户的授权投影。先做隔离验证，尤其是分支复制、账户切换和外部已缓存消息无法撤回的问题。没有直接复制上游代码。

## 2. 固定版本源码研究

只读核查上游 Python 源码、对应测试及本地接口，未启动上游服务器、运行上游测试或测量吞吐。Matrix 是协议，以下具体实现结论仅针对 Element 维护的 Synapse。链接固定到本次读取的提交。

### 2.1 Evennia · 98b9df2

| 路径与证据 | 源码行为 | 对本项目的影响 |
|---|---|---|
| [频道命令](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/commands/default/comms.py#L308-L322) 与 [DefaultChannel.connect](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/comms/comms.py#L354-L410) | 命令检查 send，加入检查 banlist 与 listen，再执行加入钩子和订阅变更 | 能收听不等于能发布。所有入口最终在可信 resolver 二次检查，不能只在 CLI 隐藏按钮 |
| [DefaultChannel.msg](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/comms/comms.py#L608-L687) | 从在线或全部订阅者中筛掉静音者，执行频道前置、逐人前置、接收与后置钩子，最后可写频道日志 | 分开“整条不允许发送”和“某个角色看不到”。避免把在线状态当历史权限，离线角色应可补收。首版静音只抑制提醒 |
| [Msg 的多类发送者与接收者](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/comms/models.py#L195-L320) 与 [CmdPage](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/commands/default/comms.py#L1410-L1428) | 私信持久化时为发送者和接收者设置访问锁，普通频道另有分发和日志路径 | 统一为世界中的消息和受众边。发送者取 Binding 中的角色，不暴露账号、管理员身份或 Agent 会话 |
| [订阅测试](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/comms/tests.py#L43-L65) 与 [逐接收人分发测试](https://github.com/evennia/evennia/blob/98b9df21c91b111dda7c51c8ab62f42faf4d9dae/evennia/comms/tests.py#L99-L123) | 一个接收人钩子返回假值不阻止其他人接收 | 转化为 C09。投影按角色执行，不在世界提交中调用 Agent |

关键差异是时序。若在发送钩子中直接唤醒接收者，世界提交失败后对方可能已看见消息。MoiraLoom 只在提交后从可见快照生成观察。场景钩子必须是同步、无外部副作用的纯规则。

### 2.2 Matrix / Synapse · 2c2045f

| 路径与证据 | 源码行为 | 对本项目的影响 |
|---|---|---|
| [事件鉴权](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/event_auth.py#L358-L462) 与 [成员变更](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/event_auth.py#L586-L730) | 事件鉴权依赖房间状态，成员事件有专门规则 | 将邀请、接受、退出、移除与普通发言分开校验。不能通过自填成员列表给第三方授权 |
| [消息事务查重](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/handlers/message.py#L918-L978) 与 [提交前鉴权](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/handlers/message.py#L1615-L1635) | 有设备 ID 时按房间、用户、设备和事务 ID 找已有事件，另有基于上下文的鉴权 | 保留已有 World 提案键。将来外部设备事务 ID 只在网关映射，不能替代角色绑定校验 |
| [客户端可见性](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/visibility.py#L379-L488)、[成员状态](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/visibility.py#L526-L603)、[历史策略](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/visibility.py#L651-L680) | 根据事件时的状态过滤，区分 joined、invited、shared、world_readable，对成员变更等事件有专门处理 | 受众按发送时固定，再叠加当前权限。不能只查现在的群成员。邀请通知通过单独受众投递 |
| [历史可见性测试](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/tests/test_visibility.py#L673-L732) | 用加入前、加入期间和离开后的事件验证边界 | 转化为 C05–C07。首版额外要求当前成员代次一致，严格于该测试的历史语义 |
| [同步批次](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/handlers/sync.py#L1247-L1263) 与 [同步令牌](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/handlers/sync.py#L2427-L2444) | 时间线窗口可能有缺口，使用 limited、prev_batch 和下一同步位置 | 未装进请求的消息仍须保留。在内部区分扫描位置与已确认位置 |
| [回执处理](https://github.com/element-hq/synapse/blob/2c2045facfb70de89bbaf98ab8d7f46bd4e6151a/synapse/handlers/receipts.py#L198-L258) | 先检查事件是否可见，再记录阅读状态，私有回执不按普通已读传播 | 发送受理、客户端消费、主动已读、同意交易四者独立。首版不向对方披露已读 |

[Matrix 历史可见性规范](https://spec.matrix.org/latest/client-server-api/#mroomhistory_visibility)允许多种历史策略。首版只采用下表中的有限语义，不宣称兼容 Matrix 客户端协议。

| 语义 | 首版处理 |
|---|---|
| joined | 私聊和群聊采用更严格的“发送时在场且当前仍为同一次加入”。退出即失去服务端历史查询权限，重入不恢复前一段历史 |
| invited | 受邀者只收到邀请卡片，不可读正文或之前的群聊 |
| shared | 新成员默认不继承历史。需要提供背景时由原成员主动转述 |
| world_readable | 公告仅对本世界分支发布时的指定角色公开，不向其他世界或外部用户开放。新角色补读公告另设未来策略 |

## 3. 接入点与缺口

| 模块 | 可以直接复用 | 必须补齐 |
|---|---|---|
| [World](../src/moiraloom/world/memory.py) | fork、prepare、commit、提案账本、快照、提交锁与二次检查 | 注册通信实体、边和一致性约束。commit 的 events 只是返回结果的一部分，不能当可回放的收件箱 |
| [World 查询](../src/moiraloom/world/query.py) | component、relation、按入边、出边、端点对查询 | 按角色查受众边，按会话序号排历史。不能用关系 ID 的字典序代替发送顺序 |
| [Contracts](../src/moiraloom/contracts/messages.py) 与 [Schemas](../src/moiraloom/contracts/schemas.py) | DecisionRequest、Decision、Receipt、Source、不可变值、闭合 schema | 注册动作和观察格式，处理正文长度、授权引用和语义。schema 只校验类型和精确字段集 |
| [Visibility](../src/moiraloom/visibility/projector.py) | EventRef.audience、authorized_channels、ObservationDraft、随机公开 ID、编码后登记 | 生成有权限的事件，提供渠道集合。旧 pending 会直接并入新请求，撤权必须先轮换 Delivery |
| [Delivery](../src/moiraloom/visibility/delivery.py) | 绑定内去重、确认、连续游标 | 新增角色级消费记录，跨重新绑定恢复，分支和存档处理见第 7 节 |
| [Registry](../src/moiraloom/controllers/runner.py) | 选项映射、claim、submit、complete、invoke、notify | 在人类和 AI 共用的提交路径上关联本批观察和消费确认。notify 是发件人回执，不能用于给收件人发信 |
| [WorldManager](../src/moiraloom/host/manager.py) | 顺序回合、当前世界、角色绑定、版本检查和统一提交 | _context 目前传空渠道，_request 传空事件，策略版本固定为 1。增加角色会话登记、刷新、轮换和历史入口 |
| [房产场景](../scenarios/real_estate/market.py) | 买卖双方现有可见性、offer 与 reprice | 增加联系人和频道配置，组合 options、observe、feedback、resolve。现有 observe 总返回 None，resolve 直接取 amount，必须先按动作分派 |
| [Mock](../scenarios/real_estate/mock.py) | 正式运行时回显测试 | 现策略把所有选项和房源按顺序配对。加入消息选项前先按 kind 分组，避免错配。CLI 也不能再对所有选项请求整数金额 |

## 4. 领域模型与存储

**Channel** 定义通信方式与权限规则，如私聊、谈判群、公告。**Conversation** 是一次具体的参与关系和消息序列。**Message** 是一次已提交的发言。渠道可被多场对话复用。参与者是角色，换玩家或控制器不会改变发言人。角色信念由控制器维护，不写入其他角色的事实视图。

```mermaid
flowchart LR
  R[角色] -->|comm_member| C[会话]
  C -->|comm_uses| H[渠道]
  M[消息] -->|comm_in| C
  M -->|comm_author| R
  M -->|comm_visible 含加入代次| V[受众角色]
  M -->|comm_reply 可选| P[父消息]
```

### 4.1 Catalog v1

下表为新增 schema。实体 ID 由宿主生成，WorldRef 提供世界和分支边界。组件字段全部必填，枚举由领域规则约束。边无数据时注册空对象。事实使用现有 CreateEntity、AddComponent、ReplaceComponent、AddRelation、ReplaceRelation 与 ChangeSet。

| 类型 | 字段或端点 | 约束 |
|---|---|---|
| comm_channel 组件 | kind:str，history:str，enabled:bool | kind 取 direct/group/announcement，history 首版固定 current_tenure |
| comm_conversation 组件 | title:str，state:str，last_seq:int | open/closed，序号从 0 起。关闭后禁止新发言，仍按权限查历史 |
| comm_message 组件 | seq:int，text:str，category:str，origin_branch:str，origin_revision:int，ordinal:int | 只追加。category 取 speech/notice/membership。分支与版本由提交方填写，单次提交内 ordinal 从 0 起 |
| comm_uses 边 | 会话 → 渠道 | max_out=1，场景约束保证恰好一条 |
| comm_member 边 | 角色 → 会话，state:str，rank:str，tenure:int，muted:bool | 端点对唯一，state 为 invited/joined/left/banned，rank 为 owner/member/publisher/reader。首次加入为 1，重入递增，离开保留边 |
| comm_in 边 | 消息 → 会话 | max_out=1，序号在会话内唯一 |
| comm_author 边 | 消息 → 角色 | max_out=1，系统通知使用预先登记的系统角色。禁止由请求指定作者 |
| comm_visible 边 | 消息 → 角色，tenure:int | 每个受众一条，含作者以便查历史。发件人默认不再收到自己的发言通知 |
| comm_reply 边 | 消息 → 既有消息 | max_out=1，同会话，父序号较小，发送者须能看见父消息。接收者无权查看时去掉引用及摘要 |
| comm_invite 组件 | state:str，tenure:int | 独立邀请实体，pending/accepted/declined/revoked。另设 comm_invitee、comm_inviter、comm_destination 三条单出边分别指向目标、发起者和会话 |

首版只预置频道与私聊关系。创建谈判群由场景授权的发起人执行，初始仅创建者加入，其他人必须接受邀请。私聊恰好两名固定成员，新增第三人另建群，禁止把原有私聊转成群。房源关联可增加场景边 market_topic 指向房源，由场景决定是否显示。历史引用端点使用 restrict，角色退出用状态修改，避免删除导致悬空。

**写入示例**　M1 在私聊中对 A 说“有人出到 93 万”。若会话 last_seq 为 7，则同一 ChangeSet 将其改为 8，创建消息、正文、所属会话、作者以及 M1 和 A 两条受众边。没有任何 offer 边变化。系统生成的邀请通过独立邀请实体投影给受邀者，不能借邀请读群消息。正式报价仍走市场 resolver，只有实际提交的报价才能标为 record。公告发布者的观点仍是 claim，不能只因渠道公开就升级为事实。

### 4.2 权限与状态变化

| 行动 | 前置条件 | 结果 |
|---|---|---|
| send_message / reply_message | 当前绑定有效，频道启用，会话开放，本代 joined，允许发言，引用合法 | 追加一条消息，受众为本次提交前有收听权的角色集合 |
| create_group | 场景授予建群资格，名称通过检查 | 创建独立会话与 owner。场景可限制同一房源的有效谈判群数量 |
| invite | 群主、开放群、联系人获准、目标非成员且非 banned，无待处理邀请 | 创建邀请并设 invited，不能提前加入正文受众 |
| accept / decline | 当前角色是目标，邀请未失效，群仍开放 | 接受时进入新代 joined，拒绝为 left。邀请状态同步更新 |
| leave / remove | 群成员自行退出，或群主管理普通成员 | left，禁止后续消息和历史查询。首版群主需先关闭群，不能留下无主管理的开放群 |
| ban / revoke_invite | 群主管理非群主成员或待处理邀请 | banned 或邀请 revoked，旧邀请和未处理动作同时失效 |
| close | 群主或场景管理规则 | closed，所有待处理邀请失效，历史仍受权限约束 |
| publish | 公告频道 publisher 或可信场景系统 | 只向范围内的订阅角色发布。reader 无发布权限。静音仅取消提醒，非撤权 |

读正文的必要条件为同一分支快照含该消息、接收者在受众边上、当前仍有收听权且 joined 代次匹配。历史、搜索、引用预览、未读计数和消息提醒都使用同一个判断。退群无法抹掉角色已经看见的文本。需要隔离新控制者时应关闭旧 Agent 会话，按新授权重建上下文。

## 5. 接口与调用顺序

建议新增 `src/moiraloom/communication/`，保持核心与具体游戏解耦。以下为拟新增接口草图，复用现有类型。宿主在创建场景时注入实例，未配置时保持原行为。

```python
class Communication(Protocol):
    def channels(self, root: Snapshot, scope: Scope) -> frozenset[str]: ...
    def options(self, ctx: ProjectionContext, view: View) -> tuple[OptionDraft, ...]: ...
    def resolve(self, root: Snapshot, proposal: BoundProposal) -> ChangeSet | None: ...
    def pending(self, root: Snapshot, scope: Scope,
                progress: Progress, limit: int) -> tuple[EventRef, ...]: ...
    def observe(self, ctx: ProjectionContext,
                event: EventRef) -> ObservationDraft | None: ...
    def history(self, root: Snapshot, binding: Binding,
                handle: str, cursor: str | None, limit: int) -> HistoryPage: ...

class ProgressStore(Protocol):
    def load(self, scope: Scope) -> Progress: ...
    def confirm(self, scope: Scope, event_ids: tuple[str, ...]) -> None: ...
```

- `catalog.py` 返回可合并的组件、边、约束定义。`policy.py` 处理成员和渠道权限。`actions.py` 编译 ChangeSet。`inbox.py` 负责受众、分页和进度。`projection.py` 组合场景策略。模块命名为建议，尚未创建。
- Host 从同一 root 调用 channels、现有 selector 和 pending。selector 只复制当前角色可见的联系人、邀请与会话摘要到内部上下文。组合策略分别生成市场事实和通信选项，禁止把内部 ID 连同 facts 原样暴露。现有 market.v1 是闭合 schema，需要新字段时新增 market.v2 或使用独立观察。
- `OptionDraft.target` 目前为单个字符串。单目标直接存服务端实体 ID；邀请等多目标使用宿主生成的内部索引，绑定同一请求和版本的不可变目标元组，过期销毁。外部只见随机 option_id。不能解析自然语言标签来定位房源或会话。
- 动作 schema 包含 `comm.text.v1 = {"text": str}`，`comm.title.v1 = {"title": str}`，`comm.empty.v1 = {}`。回复目标通过选项绑定，普通发送不接收 sender、audience、world、role 或 source_kind。文本去除首尾空白后 1–1000 个 Unicode 码点，标题 1–60，禁止 NUL，按 UTF-8 验证。消息按普通文本呈现，不执行正文内的指令。
- 观察 schema 采用 `comm.speech.v1 = {"conversation": str, "speaker": str, "text": str}`。conversation 是该绑定可用的公开句柄，speaker 是允许显示的身份。可见引用使用单独的 comm.reply.v1 增加 parent 句柄。邀请使用 comm.invite.v1，只含允许展示的邀请人和标题。Observation.id 与 Source.ref 均由 Projector 生成，不能当永久消息键。
- `HistoryPage` 含授权后的公开记录、next_cursor 和 has_more。游标由宿主保存，绑定 scope、绑定代次、策略版本、会话、快照及查询方向。换绑定或权限失效统一返回 NOT_AVAILABLE，旧快照也必须通过当前读权限。历史查询只读，不自动确认未读，不返回全局序号或隐藏消息总数。

**线上决策示例**　沿用现有 Codec 的 v1 封装。请求中的“私信买家 A”选项由服务端映射到 M1 与 A 的会话。以下仅示意响应和 A 收到的嵌套观察。

```json
{"v":1,"type":"decision","request_id":"r1","view_token":"v1","mode":"choose","option_id":"o7","args":{"text":"有人出到 93 万。"}}
```

```json
{"id":"obs8","schema":"comm.speech.v1","data":{"conversation":"t3","speaker":"中介 M1","text":"有人出到 93 万。"},"source":{"ref":"src4","kind":"claim","label":"中介 M1"}}
```

## 6. 发送、投递与确认

1. Host 固定世界快照，按当前角色生成授权渠道、可见事件和选项。先经 Projector 编码，再由 Registry.register 绑定请求和目标。
2. 人类通过 respond，AI 通过 invoke。Registry.claim 校验请求、视图令牌、选项及参数。每次决策仍只选一个动作，不允许一次模型回复绕过回合连续发送。
3. submit 后比较最新版本。过期返回 VIEW_CHANGED，不自动换目标重试。通信 resolver 重查成员、发言、邀请、引用和文本限制。拒绝返回 NOT_AVAILABLE，不区分不存在和无权访问。非法参数沿用 INVALID_INPUT。
4. 用 request_id 作为 ChangeSet.cause，消息 ID 由带命名空间的请求 ID 和 ordinal 确定性生成。受众排序后编译操作。禁止重试时重新随机生成 ID。调用 World.commit 并在 authorize 中检查绑定、当前策略版本。可附加仅含操作类型与记录 ID 的内部 events 字典，不能直接把含 Scope 的 EventRef 传给 commit。
5. 成功后再更新受影响角色的权限和待投递索引，生成发送方回执。首版沿用 RECORDED，含义仅为世界受理。禁止把发送成功映射为已读、同意或成交。回执通知失败只重试通知，不能重复执行发送。
6. 收件人下次决策从受众边取数，重新鉴权，生成 EventRef。audience 可仅填本次投影的 Scope，channel 取受控渠道 ID，data 只带必要公开字段。Projector 再做受众、渠道和重复事件检查。claim、record、result 分别表示角色说法、可核验记录和行动结果。
7. 首版约定角色提交并完成一项有效决策（含 wait）视为消费该请求中实际展示的观察。仅在 accepted 后确认。超时、拒绝、刷新、撤销和编码失败不确认。将来显式已读需要另设行动。玩家没有回复不影响其他独立世界。

**时序**　当前轮按 Host 顺序执行。先行动者的消息可以被后行动者在本轮看到，已经行动过的角色下一轮看到。角色之间没有递归调用。保留 Host 在玩家持有待决请求时阻止自动回合的约束。暂不引入时钟、网络延迟、消息代理或并行写入。

## 7. 一致性、恢复与容量

### 三种状态分别管理

| 状态 | 权威位置 | 重启或换绑 |
|---|---|---|
| 会话、消息、成员代次、受众和邀请 | World 实体与边 | 跟随快照。消息记录可重建收件箱，不依赖运行时记忆 |
| 已消费进度 Progress | 宿主按 Scope 保存的内部记录 | 同角色换控制器保留；跨世界、分支、角色禁止共享可变对象 |
| 观察 ID、会话句柄、未完成选项、Delivery | 当前 Binding 与 policy_revision | 换绑全部重建，旧令牌一律失效 |

**绑定内确认**　Projector 成功后，宿主按 Delivery.lookup(event_id) 建立请求内 observation_id → event_id 映射，包含旧 pending。只确认当前请求实际携带的 ID。先幂等写入 Progress，再调用 Delivery.confirm。首版使用已确认事件 ID 集合，不使用全局最大序号，避免乱序确认跳过早期消息。失败时可重复投递，不能静默丢失。暂不承诺跨进程恰好一次。

**撤权**　Host 须按 Scope 管理全部席位。成员、频道或可见性变化时暂停相关请求分发，先完成本次提交者的 Registry.complete，再递增受影响席位的 policy_revision，撤销旧绑定和 Delivery，使在途结果失效，清空旧 pending 与公开句柄，并从最新快照重建授权视图。退群动作若使本人失权，回执只给通用结果，不附带旧正文。发生异常时暂不发放新视图，直到重建完成。静音与在线状态不能替代鉴权。

**恢复**　当前 World.from_snapshot 只恢复事实，新分支 fork 的 revision 和 position 从零开始，账本不继承。子分支从分叉点继承消息、会话 last_seq 和受众边，投影时以子分支重建 Scope，后续写入只在各自快照可见。跨会话排序按分支祖先顺序、分支内提交 revision、ordinal 排列。存档必须另存分支谱系或可重建的排序表。首版若无谱系，改按会话分别分页，不能直接比较不同分支的 revision。宿主检查点配套保存快照版本、角色进度与分支。若进度缺失则重新投递可见历史，提示可能重复；不能把父分支最新进度复制给从历史版本派生的角色。旧请求不恢复，外部重试须先核对已提交记录。

**幂等**　当前分支账本使用角色与 request_id。相同授权下相同规范化意图返回已有提交，不同意图触发 KEY_CONFLICT。Host 应缓存本次绑定内已完成请求的回执，重复响应不重新决策；缓存失效时拒绝旧请求。跨存档不依赖内存账本，禁止复用旧绑定。内部提交成功后若派生索引失败，从事实重建，不回滚已提交的发言。

**容量**　首版建议每批最多 20 条新增观察，历史页最多 50 条，实际受 Codec 的 262144 字节、128 个选项上限约束。以编码后总大小为准，先扣除已 pending 和必要选项的体积。使用候选草稿试编码，成功前不推进任何进度，不丢弃已发出的观察。单条装不下时明确报错并保留记录。联系人过多时先选择会话再展示选项。小群发送写入 O(受众人数) 条边，查询从角色入边开始。面向大规模公告时另测共享日志与成员区间索引。当前无吞吐实测结论。

## 8. 验收清单

均为待实现测试。固定两个独立市场 W1、W2，均含 A、B、M1、S1。W1 预置 A–M1 私聊、M1 拥有的谈判群以及 M1 可发、A 只读的公告频道。每条用例独立建世界；除明确的检查点外不依赖其他用例。断言同时检查世界记录、角色可见的编码消息、回执和进度。

| ID | 场景与操作 | 必须观察到的结果 |
|---|---|---|
| C01 | M1 私信 A “有人出到 93 万” | A 得到一条 claim；B、S1 无正文、来源、计数或选项泄漏；offer 边数不变 |
| C02 | A 正式报价 89 万，M1 转述其他数字 | A 和 S1 按市场规则可核验真实报价；M1 不因参与私聊取得正式报价权限 |
| C03 | 用 A 的请求伪造 sender、频道、受众或替换 option_id | 闭合 schema 或 Registry 拒绝，世界版本和消息数不变 |
| C04 | A 收公告后尝试发布；M1 再向静音的 A 发公告 | A 无发布选择，伪造请求失败；静音不取消历史可见性 |
| C05 | M1 发群消息后邀请 S1，S1 尚未接受 | S1 仅看到邀请卡片，不见群消息及群历史摘要 |
| C06 | S1 接受后再发新消息，并尝试查询加入前的内容 | 仅新消息可见；历史页、未读和引用预览遵循同一边界 |
| C07 | S1 离开，期间发言，再邀请并重入 | 代次增加，前一代及离开期间消息不可见，重入后新消息可见 |
| C08 | 已生成含正文的请求后撤权，再交旧决策并生成新请求 | 旧决策无效；新请求不夹带原 Delivery.pending，旧游标失效 |
| C09 | 群内一人的 observe 返回 None，另一人为合法接收者 | 前者不收到正文，后者仍能收到一次，世界消息仅一条 |
| C10 | 同一提案重复提交，再用同键不同正文提交 | 同意图不新增消息或受众边；不同意图冲突；不得向无权旧绑定重发回执 |
| C11 | 生成发言选项后世界被其他动作推进 | 拿到 VIEW_CHANGED 或已失效请求错误，旧内容不自动提交 |
| C12 | 注入非法受众端点使提交失败 | 无半条消息、无序号递增、无新观察、无 Agent 调用 |
| C13 | 接收方超时后重试，随后有效 wait | 超时未推进进度，重试可见原消息，成功后不再进入未读 |
| C14 | 宿主提交后模拟通知失败并重建收件箱 | 不重复写入；授权接收者可补收；发送回执不表示已读 |
| C15 | 投递两条消息，进度层只确认第二条，再重复确认 | 第一条仍可见，第二条不重投，不跳过空缺 |
| C16 | 暂停恢复、切换人类与 Mock 控制器 | 已消费不重投，未消费可补收，旧令牌和旧会话句柄不可用 |
| C17 | W1 与 W2 角色同名，用 W1 的令牌、句柄和回复引用访问 W2 | 拒绝且不泄露目标存在性，W2 消息与进度独立 |
| C18 | 从消息 8 派生分支，两侧分别新增消息 9 | 共有前八条；各自只见本侧第九条，互不确认对方消息 |
| C19 | 导出快照后分别带匹配进度、无进度恢复 | 前者只补未消费，后者明确允许重投；不恢复旧请求 |
| C20 | 回复另一私聊消息，或转述给无权访问原文的人 | 非法引用拒绝；转述产生新的 claim，不附原始句柄、正文或身份链 |
| C21 | 发送空白、NUL、1000 和 1001 个汉字，以及带工具指令的合法文本 | 仅合法长度及格式通过；正文不提升权限，不自动调用工具 |
| C22 | 发送 21 条消息并模拟 Codec 容量不足 | 正常分批不漏；编码失败不登记半批、不跳游标；权限变更后旧分页令牌无效 |
| C23 | 关闭群、撤销邀请、使用旧邀请、尝试把私聊改为多人群 | 失效动作不能改变成员；私聊保持两人，其他人只能加入新群 |
| C24 | 人类 A、正式 Mock 插件驱动的 M1 与 S1 连续三次决策 | A 询价，M1 转述，A 可独立报价。检查各自请求只含授权内容，无递归唤醒，原报价及调价流程仍可用 |

### 交付顺序

1. **私聊闭环**　注册 schema、预置私聊、发送、受众边、角色观察、消费确认、CLI 与 Mock 适配。先通过 C01–C03、C09–C14、C21、C24，复跑原测试。
2. **群聊与公告**　邀请、退出、频道权限、历史分页、引用和撤权失效。覆盖 C04–C08、C20、C22–C23。
3. **恢复与隔离**　进度检查点、角色换绑和分支恢复。覆盖 C15–C19。World 用例对标准库分桶与可选 immutables.Map 两种后端执行。全部 24 项通过后才将 v1 标记为可用。

暂缓外部聊天网关、群体舆论传播、自动协商、多媒体、全文检索和仿真时钟。若产品后来需要让人类从真实聊天软件参加游戏，再单独验证 Matrix 网关及撤权边界。
