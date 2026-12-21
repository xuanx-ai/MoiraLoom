# MoiraLoom 交易与承诺机制设计

**状态**　首版已实现。本文保留基于 `7c8a3be` 的选型与设计，实际接口、数据布局和测试结果见[首版验收报告](transaction-commitment-acceptance.zh-CN.md)。范围限于仿真中的权利与义务。

**建议**　在 World 上构建 `moiraloom.commitments`。将一次协商建模为若干不可变提案，将达成的协议展开为可逐项验证的义务。交易是多项义务的一种组合。一个人承诺明天提供情报，也能使用同一套机制。每次决定只通过一次 World 提交生效，跨多天的协议通过多次独立提交推进。

首版生产路径不增加外部运行时。测试侧直接使用 Hypothesis。NegMAS 留给可选谈判策略实验。先实现两类可玩切片，分别是有资源预留的同步交换和无资源预留的限期承诺。两者共享授权、通知、期限、恢复和审计。

## 1　从两局记录确定边界

按 JSON 的 `commits` 顺序读取，r 表示提交后修订号。wait 可复用修订号，定位动作还需角色和顺序。背景见[实测评估](research/deepseek-market.zh-CN.md)。

|记录|已发生的事|框架须保留的区别|
|---|---|---|
|[第一局](research/deepseek-market-1.json) r15、21、24、30、33|S2 向 M1 提到快付可谈到 110 万。A 试探 85 万以下，再提出约 100 万。S2 希望约 108 万，要求正式报价|不同对象听到不同信息。三个价格均不能成为 A 的可接受提案。对 M1 的保密请求也未自动生成保密义务|
|第一局 r22|B 给 H2 正式报价 880000。第四轮 S3 输出失败，整局中断|已提交报价保留。未完成的轮次不能触发自动拒绝、过期或撤销|
|[第二局](research/deepseek-market-2.json) r13、17、31|H5 挂牌 89 万。B 试探 82 万，S4 希望 85 万以上。B 正式提交 850000|正式参数只有 amount。全款、约 30 天交房仍在消息里，无法从旧数据恢复双方认可的完整条款|
|第二局 r35、39、42|S4 希望 88 万，B 坚持 85 万，S4 向 A 转述 B 的价格和付款方式|没有正式反提案、拒绝或接受。A 收到的是转述，不能据此查询原单。发出也不代表已读|
|第二局 r23|S1 将 H1 挂牌价调至 980000|挂牌变更独立于对特定对象发出的提案|

**兼容基线**　每局各一笔历史报价，零已证明的协议。旧档以只读 legacy 视图保留来源和缺失字段，不生成签名、资金或截止日。需要继续交易时由本人重新提交完整提案。验收使用固定记录，不要求模型再次说出相同的话。

**环境与策略分界**　公开趋势、私聊传闻、挂牌历史、真实库存与租约由场景供给。A 的 60 天租约属于自身压力，不能替卖家设交付期限。允许拖延、比价、虚张声势和多线议价。定价、相信谁、是否接受均交给人或 Agent。框架只判断动作是否有权生效、资源是否冲突、约定义务是否完成。

## 2　开源选型

筛选门槛为能否沿用唯一 World 写入点、按角色投影、按分支恢复、使用仿真时间、表达无价款承诺。下表源码链接固定到调研版本。源码审查与本机探针分列，未对外部服务做性能或运维评测。

|项目与检查点|可取部分|接入决定与代价|
|---|---|---|
|[NegMAS SAO](https://github.com/yasserfarouk/negmas/blob/7687cea217023838dd31ddcc166bb8e3a09b0980/src/negmas/sao/mechanism.py#L928-L981)、[Contract](https://github.com/yasserfarouk/negmas/blob/7687cea217023838dd31ddcc166bb8e3a09b0980/src/negmas/situated/contract.py#L18-L46)、[World](https://github.com/yasserfarouk/negmas/blob/7687cea217023838dd31ddcc166bb8e3a09b0980/src/negmas/situated/world.py#L1249-L1420)|SAO 跟踪当前提议及参与者接受，拒绝可带新提议。合同区分达成、签署、执行，World 有验证和签署回调|最接近谈判需求。可在独立 Controller 中把可见条款映射为 outcome，再将策略输出翻译成菜单动作。直接接入其 World 会引入第二份参与者、调度与合同状态。异步多线私聊也不宜强制交替出价。[Python 3.10 支持说明](https://github.com/yasserfarouk/negmas/blob/7687cea217023838dd31ddcc166bb8e3a09b0980/pyproject.toml#L6)使其更适合隔离实验|
|[transitions](https://github.com/pytransitions/transitions/blob/bd42b38f3627e6bca7274fb4d9af2e105f75da7c/transitions/core.py#L258-L294)|条件、状态变更、after 回调，易于画图和验证短流程|可用于离线原型。回调失败时对象可能已改变，仍需自行处理 World 原子性、多实体约束和回滚。核心用纯转换表|
|[TigerBeetle 两阶段转账](https://docs.tigerbeetle.com/coding/two-phase-transfers/)与[处理逻辑](https://github.com/tigerbeetle/tigerbeetle/blob/aea893f0298328321d57015d84717082358c2d2d/src/state_machine.zig#L4042-L4144)|pending 后 post 或 void，检查重复终结和过期，清理滞后也拒绝过期操作。部分入账会释放余量|借鉴预留与独立终结记录。单一账本不能同时改变 World 的归属、角色权限和义务。首版不部署。以后有独立跨系统账务需求再设计对账与补偿|
|[Accord Project Cicero 模板](https://github.com/accordproject/cicero/blob/93de74eed38102b40d8cf93de98820ced06d98bb/packages/cicero-core/src/template.ts#L81-L93)与[条款](https://github.com/accordproject/cicero/blob/93de74eed38102b40d8cf93de98820ced06d98bb/packages/cicero-core/src/clause.ts#L17-L30)|模板模型校验与实例分离，适合带版本的结构化条款|借鉴模板注册。直接接入需桥接 TypeScript、模型加载与版本锁定。首版使用本地闭合 schema 和受信规则，不执行角色提供的脚本|
|[Temporal 工作流](https://docs.temporal.io/workflow-definition)与[Python Replayer](https://github.com/temporalio/sdk-python/blob/187d84024210036ec5e7b0ad3f0ecaca2c1a6c59/temporalio/worker/_replayer.py#L126-L165)|历史重放检测工作流确定性，可用于长期后台作业|将来可在 Host 外编排实验批次。工作流历史、定时器和 World fork 需要额外协调，不能直接代管分支时间与交易提交|
|[Hypothesis 状态测试](https://hypothesis.readthedocs.io/en/latest/stateful.html)及 [rule](https://github.com/HypothesisWorks/hypothesis/blob/d149a5f2f5d9f1d6a2d49c49fba56a585d47f83a/hypothesis/src/hypothesis/stateful.py#L931-L960)、[invariant](https://github.com/HypothesisWorks/hypothesis/blob/d149a5f2f5d9f1d6a2d49c49fba56a585d47f83a/hypothesis/src/hypothesis/stateful.py#L1193-L1235)|生成有前置条件的动作序列，缩减反例|直接复用为测试依赖。用独立参考模型校验守恒、唯一性、隔离和恢复，线程调度另用同步屏障控制|

**取舍**　最值得复用的现有实现是本仓的 World、Controller 和 Visibility。外部候选各解决局部问题。引入任一第二权威存储都要回答“外部已入账但 World 被 fork 或拒绝提交怎么办”。首版保持所有模拟效果在同一快照内。

### 本机验证

Windows、Python 3.10.11，临时环境安装 transitions 0.9.3、Hypothesis 6.168.5。附录为本次运行的探针。未安装其他四个候选的服务，未修改项目依赖。

* transitions 在 after 抛出 ZeroDivisionError 后状态仍为 accepted。禁止在回调中依次扣款、过户。
* Hypothesis 生成 50 组不同请求编号，每组 A、B 两线程从同一版本将 H1 从 S1 改给自己。默认 World 每组一个成功、一个 STALE_BASE。同一实例重试成功请求得到原结果。导出并恢复后再提交原请求得到 STALE_BASE。此探针走系统 ChangeSet，未覆盖角色授权，也不证明所有线程交错都安全。
* 结论是可以复用提交冲突检查，必须额外保存可恢复的业务结果。随机编号只验证上述固定竞争形态，后续状态序列验收见第 8 节。

## 3　模块与依赖

沿用[目标架构](target-architecture.zh-CN.md)、[决策边界](decision-architecture.zh-CN.md)和[通信模块](communication-architecture.zh-CN.md)。以下为建议目录。

|位置|职责|
|---|---|
|`commitments/catalog.py`|注册模板、参与者槽、条件、资源适配器和规则版本。启动时检查所有引用与版本|
|`commitments/model.py`、`rules.py`|从只读 Root 解码事实，按状态表返回决定和效果计划。无 IO、系统时钟、随机数或模型调用|
|`commitments/resources.py`|实现独占标的、计量余额，合并多个义务对同一资源的变化，输出操作和约束|
|`commitments/service.py`|生成菜单、校验绑定、组装一个 ChangeSet、提供结果查询和系统到期处理|
|`commitments/view.py`|按角色生成协议摘要、证据、待办和事件投影。只传给 Projector 可见数据|
|`host/manager.py`|组合 ActionProvider、分发 BoundProposal、提交、生成回执、恢复并重建索引|
|`scenarios/real_estate`|登记买卖模板、房源有效性、交接证明、模拟资金初值、租期压力与公开成交规则|
|`examples/one_house`|更新真人和模型共用的菜单、示例提示词、Mock 及审计输出|

依赖方向为场景注册规则 → Host 组合服务 → 纯规则读取 World → Host 唯一提交。Controller 只见角色视图。通信可携带有权限检查的引用，交易不依赖某条消息成功送达。禁用通信时仍能通过待办完成交易。

## 4　数据模型

### 4.1　持久事实

以下为逻辑字典。每行按 [Catalog](../src/moiraloom/world/schema.py) 注册组件或关系，实体 ID 隐含。ID、枚举、单位、版本化模板键用 str，数量、序号、tick 用 int，集合为稳定排序且无重复的同构数组。字段由[闭合 schema](../src/moiraloom/contracts/schemas.py)强校验，正数量及所有中间和的绝对值小于 2^53，禁止浮点、布尔冒充整数及隐式换单位。可选能力通过附加组件表达。主外键仅在当前 Root 解析。

|实体或边|字段|约束|
|---|---|---|
|tx.thread|template_key, rule_version, required_roles[], subject_ids[]|一次协商固定参与方与标的。变更参与人需开新线，同标的可并存多线|
|tx.offer|thread_id, seq, author, state, created_tick|每线 seq 从 1 递增，至多一个 OPEN。另挂一个已注册条款组件。除状态外只读|
|tx.revises|新提案 → 旧提案|同线、相邻序号、单一前驱，禁止环|
|tx.consent|角色 → 提案，tick, op_id|每角色每提案至多一次。提案人提交即认可本版本。历史认可永不迁移|
|tx.agreement|offer_id, state, formed_tick, rule_version|每个已匹配提案唯一。权利人与义务人从冻结条款展开，不能靠读当前挂牌重算|
|tx.duty|agreement_id, slot, debtor, creditor, kind, state, required, done, unit|同协议 slot 唯一。一次性任务为 1 个完成单位。另挂已注册履约规格|
|tx.deadline|exclusive_tick|附在提案、条件或义务上。无此组件表示不设限|
|tx.condition|agreement_id, rule_key, state|附带类型化条件参数。只读可信事实，结果 PENDING、MET、FAILED|
|tx.hold|duty_id, asset_id, owner, unit, quantity, state|每份预留独立 ID。ACTIVE → CONSUMED 或 RELEASED，终结后保留|
|tx.locks|预留 → 标的|仅 ACTIVE 独占预留有此边，max_in=1、max_out=1。释放或消耗删除边|
|tx.balance|owner, unit, total, held|每人每单位一账户，available = total − held。held 必须等于对应 ACTIVE 预留之和|
|tx.proof|duty_id, issuer, tick, kind, state|附类型化凭据或事实引用。SUBMITTED、VERIFIED、REFUSED。仅验证通过可累计进度|
|tx.operation|actor, op_id, canonical_command, result_code, object_ids[], event_ids[]|分支内按 actor 和 op_id 唯一，内部保存规范化命令供重试比对，禁止向角色直接输出|
|tx.event|seq, kind, actor, object_id, tick, audience[], op_id|不可变记录，另挂该事件的最小必要快照。独立序号，不使用消息游标|
|tx.clock|tick, next_event_seq|分支内单例，默认 tick 0。事件序号按提交内稳定顺序分配|

枚举和跨记录约束由 Catalog 自定义约束复核。涉及资产的其他模块也必须遵守锁，禁止直接删掉被锁物、改归属或把余额减到 held 以下。已归档引用使用稳定实体 ID 与版本化摘要，禁止级联抹除历史。生产写入口限受信 Host，约束校验不能代替授权。

### 4.2　模板与通用性

|模板|角色与条款组件示例|展开方式|
|---|---|---|
|market.purchase.v1|买方、卖方，`{amount:int, unit:str, payment_mode:str, delivery_by:int}`，标的由 thread 绑定|买方付款义务与卖方交付义务成组结算。全款预留余额，交付预留唯一标的。首版只支持已备足模拟余额的全款|
|help.promise.v1|承诺人、受益人，`{task_id:str, due:int}`|单方发出即生效，只有承诺人需认可，不给受益人增加负担。无资源锁。由预先指定的任务完成事实验证|
|barter.swap.v1|两人各提供一物，标的列表配合明确的角色槽映射|两条独占交付义务互换，任一标的不可用则整体失败，无货币账户|
|team.delivery.v1|供应方、运输方、接收方，`{batch_id:str, count:int, due:int}`|全员认可才能生效。数量预留与运送服务分开，运输方不因此获得所有权|

首版交付前两项，后两项作为通用性测试夹具。模板注册时固定各槽可用动作、必签集合、条件判定者、履约证据、结算组、终止和披露规则。禁止单方模板使第三人承担义务。见证人、经纪人和频道成员默认无代理权。首版不做委托签署、分期不可逆支付、争议仲裁或任意可执行条款。

### 4.3　状态与命令

|当前状态|动作与守卫|同一提交内的结果|
|---|---|---|
|未建线|propose，有权发起，条款有效|OPEN、作者认可，通知指定对象。单方 promise 直接执行下述全部认可路径|
|OPEN|consent，尚未认可的必签方，目标仍为当前版本|未齐只追加认可。最后一人触发重验、建立全部预留、创建协议和义务，提案变 MATCHED。任一失败则最后一次认可也不写入|
|OPEN|counter，其他必签方提交完整新条款|旧版 SUPERSEDED，新版 OPEN，仅新作者认可。新条款校验失败保留旧版。询价消息不会触发此操作|
|OPEN|withdraw 仅作者，decline 仅未认可的必签方，revoke 仅已认可的非作者|分别进入 WITHDRAWN、DECLINED、REVOKED。任一终态不可复活，另谈开新线|
|OPEN|到期或标的永久失效|EXPIRED 或 INVALIDATED。临时占用只阻止匹配，不暴露竞争方|
|新协议|全部认可且预留成功|无未决条件进入 ACTIVE，义务 READY。有条件进入 CONDITIONAL，义务 BLOCKED，仍占用预留|
|CONDITIONAL|可信条件全部满足或任一失败|全部满足转 ACTIVE。失败或条件超时转 CANCELLED，未执行义务 CANCELLED，释放预留，不记违约|
|ACTIVE|submit_proof 或被授权事实满足指定规则|无资源义务验证通过转 DONE。交换组的单项准备完成转 PREPARED，尚未过户。最后一项就绪自动原子结算，组内全部 DONE|
|ACTIVE|所有义务 DONE|同次提交变 FULFILLED，写终结事件|
|ACTIVE|到期仍有未准备的到期义务|对应责任方义务 BREACHED，协议 BREACHED，其他未完成义务 CANCELLED，保留 DONE，释放未消耗预留。已准备一方不背负对方的迟延|
|ACTIVE 或 CONDITIONAL|全体受影响方明确同意解除，且尚无不可逆执行|CANCELLED 并释放。首版只提供模板预定的条件失败和到期出口，协商解除列为扩展|

**期限**　首版使用手动逻辑时钟，不引入仿真内核。仅受信场景驱动 `advance(to_tick)`。时间单调，按截止点从小到大推进，每个截止点一次原子提交，同点按稳定 ID 处理，重复推进无副作用。有效区间为 `[start, exclusive_tick)`。先处理到期，再开放该 tick 的角色动作，旧菜单刷新。若推进中断，从已提交 tick 续跑。任何命令仍须检查时间，不能依赖清理线程。无时钟驱动时拒绝限时条款。模型延迟、World 修订和回合数均不自动换算为天。

条件必须有有限截止且早于依赖义务截止。首版交换组用共同截止点，至少一项需要主动准备，足额资金冻结视作付款已准备。无人工裁决队列，可信证据在提交时同步验证，自述不暂停计时。默认按 World 接纳证据的 tick 计时，拒绝客户端回填日期。违约仅记录事实，赔偿、声誉和补救期须由场景显式扩展。

## 5　接口与提交协议

以下为拟议内部签名，沿用现有 [BoundProposal](../src/moiraloom/contracts/internal.py) 作为经过绑定的动作请求，与经济提案 Offer 分开。

```python
class CommitmentService:
    def options(self, root: Root, ctx: ProjectionContext) -> tuple[OptionDraft, ...]: ...
    def resolve(self, root: Root, cmd: BoundProposal) -> Decision: ...
    def lookup(self, root: Root, ctx: ProjectionContext, op_id: str) -> ResultView: ...
    def project(self, root: Root, ctx: ProjectionContext, cursor: Cursor) -> InboxSlice: ...
    def next_due(self, root: Root, to_tick: int) -> ChangeSet | None: ...

class Template:
    def validate(self, root: Root, draft: Draft) -> None: ...
    def expand(self, root: Root, offer: Offer) -> AgreementPlan: ...
    def verify(self, root: Root, duty: Duty, proof: Proof) -> Verdict: ...

class ResourceAdapter:
    def reserve(self, root: Root, need: Need) -> Delta: ...
    def consume(self, root: Root, hold: Hold, recipient: str) -> Delta: ...
    def release(self, root: Root, hold: Hold) -> Delta: ...
```

`Decision` 为内部三选一结果，`Apply(change, result_ref)`、`Replay(result_ref)`、`Deny(reason)`。`AgreementPlan` 包含必签槽、条件、义务、预留需求与结算组。`Delta` 为意图，合并后才生成 World 操作。`next_due` 计划下一截止点或目标 tick，已到目标时返回空。系统动作独立入口，不注册给角色。

### 5.1　角色动作

沿用 [ControllerRegistry](../src/moiraloom/controllers/runner.py) 的选项绑定与参数检查。下表为菜单所绑定的目标与参数，客户端只回传当前选项凭据及允许的参数。模板专用动作名映射到通用命令，避免任意 JSON。

|菜单动作|服务端固定目标|validated_args 示意|
|---|---|---|
|tx.purchase.propose|H5、B、S4、模板版本|`{"amount":850000,"unit":"CNY","payment_mode":"cash","delivery_by":31,"expires":4}`|
|tx.purchase.counter|提案 O1、版本 1、同一组槽|与 propose 同形，必须重填完整条件|
|tx.consent / tx.decline / tx.withdraw / tx.revoke|可见提案和确切版本|`{}`|
|tx.promise|指定受益人、允许的任务|`{"due":8}`|
|tx.submit_proof|特定义务及可引用的凭据范围|`{"evidence_ref":"ev7"}`，仅限本角色获授权的引用|

op_id 首版取受信 request_id，前提是 Host 跨恢复不重用 ID。重连使用只读 lookup 取已提交结果，无需重放旧令牌。一个 request 只能选择一个动作。角色身份、持有人、实际时钟、目标、验证结果和资金来源一律由服务端解析。菜单显示条款全文、剩余时限、接受后将冻结什么，以及 counter 将使旧提案失效。

### 5.2　提交顺序与错误

1. Host 在 [manager.py](../src/moiraloom/host/manager.py) 的通信和场景分发旁增加交易路由。先验证当前绑定与策略，再在本分支读取 operation。规范命令按动作、服务端目标、条款版本和排序后的参数比较，不含临时令牌。相同返回经当前权限过滤的原结果，异参返回 KEY_CONFLICT。未提交拒绝不写业务账，重新决策须领新请求。
2. 对新动作检查 base_revision、可见性、当前提案版本、角色槽、期限与条件。未知与无权目标统一 UNAVAILABLE。已授权当事人可见 CLOSED、EXPIRED、INVALID_TERMS。对他人资源不足仅返回 CANNOT_MATCH，不透露余额或其他买家。
3. 在同一 Root 计算净变化。按账户合并所有预留和结算，检查 `0 ≤ held ≤ total`、各单位总量守恒、独占锁唯一、收付双方匹配、义务无重复执行。一个 ChangeSet 内禁止重复修改同一键。替换所有者使用 RemoveRelation 与新 ID 的 AddRelation，[ReplaceRelation](../src/moiraloom/world/changes.py) 不能修改端点。即刻完成的义务直接写最终状态。
4. 将业务事实、operation、事件和序号一起写入 [World.commit](../src/moiraloom/world/memory.py)，cause 用 request_id，沿用锁内绑定和 policy_revision 复核。若读后发生 STALE_BASE，先重查同一 operation，再决定返回原结果或 refresh。不得把接受自动改投新版。不同请求重复提交同一义务时由状态守卫拒绝。
5. 提交成功后再 complete、投影和通知。现有 `accepted / RECORDED` 仅说明动作已记录。业务结果用单独可见事件表达，例如 OFFER_OPENED、CONSENT_RECORDED、AGREEMENT_FORMED、SETTLED、BREACHED。通知失败重投事件，绝不重做付款。无外部副作用。

### 5.3　可见性与恢复

|读取者|可获得的信息|
|---|---|
|提案当事人|本版本、本人可选动作、已有认可、到期时间、共同义务状态。仅账户本人看余额|
|证据提供者|获授权的任务和证明入口，默认无权查看交易其余条款|
|中介或旁观者|公开挂牌与场景明确发布的成交摘要。私聊中的“B 已报价”保留 claim 来源|
|受信审计器|按修订重建所有者、预留、动作与证据链，区分主张、登记事实和履约结果|

* [Projector](../src/moiraloom/visibility/projector.py) 按事件原受众与当前权限交集投影。独立交易频道和带命名空间的事件 ID，和[通信收件箱](../src/moiraloom/communication/inbox.py)分别推进确认进度。撤权后废弃旧 Delivery，重投只传仍可见内容。私聊成员变更不能扩大交易受众。自由文本可能泄密，框架能隔离结构化事实，不能保证角色保密。
* 在 Host Checkpoint 增加交易确认游标、请求序列与模板清单。事件和 operation 存在 World 事实中，不依赖内存提交缓存。恢复时验证模板及规则版本、余额和预留，重建到期索引与待办，重发未确认事件。客户端按事件 ID 去重，允许重复送达。版本缺失时拒绝写入，须显式迁移。
* fork 复制分叉时的业务事实、相对独立的时钟与序号。继承的 operation 仍可查，作用域由所在 Root 确定。新请求和外部视图 ID 带新分支域，重建绑定，不继承父分支令牌。共享前缀只读。任一分支履约不触及另一分支。两个独立市场即使都有 H5 也不得互查。
* 首版按场次保留完整日志，恢复可全量扫描。后续用可重建的截止时间、标的、参与人索引优化。记录每次提交的操作数、快照尺寸、重建耗时、选项生成 p95。禁止在未定义重试窗口前截断去重记录。

## 6　房产案例接入与推演

[现有市场](../scenarios/real_estate/market.py) 的 offer 是带 amount 的平行关系，owns 限制唯一持有人。新版场景移除旧报价写入口，保留 reprice 和通信。新增模拟账户、交接条件与凭据发行者。不能从角色简介的“全款”或“可贷款”凭空生成余额。没有贷款规则时只允许询价或已备足资金的提案。[真人与模型入口](../examples/one_house/live.py) 同步替换旧菜单和提示词，[审计](../examples/one_house/audit.py) 按动作发生时的产权及挂牌历史校验。

以下是**新夹具的假设分支**，没有改写第二局记录。以 tick 0 为谈判起点，每 tick 一天，交付截止 31 表示最晚第 30 天。B 初始 900000，S4 初始 0，单位为模拟人民币元，H5 属于 S4。

|步骤|动作|断言|
|---|---|---|
|1|B 发送 82 万试探，随后签发 O1，条款见 5.1|只有 O1 可操作，B 可用 900000，标的无锁|
|2a|S4 口头要求 88 万，B 表示不加价|O1 仍 OPEN。允许 S4 再等，也可接受|
|2b|从步骤 1 分叉，S4 正式 counter 880000，B decline|O1 已被替代，O2 被拒，回到 85 万需新提案。无冻结|
|3|沿 2a，S4 在 tick 3 接受|一次提交创建协议，B 可用 50000，付款 PREPARED，H5 锁定但产权仍属 S4。其他报价暂不可匹配|
|4a|tick 30，受信交接事件满足卖方义务|结算后 B 余额 50000、S4 余额 850000，held 均为 0，H5 唯一所有者 B。其余依赖旧产权的报价失效|
|4b|从步骤 3 分叉，未交接推进至 tick 31|卖方违约，买方预留释放，可用恢复 900000，产权未变。迟到证据不能重新结算|

交付条件由场景验证，例如先验证腾空记录和钥匙交接授权，再由同一结算提交改变占有和归属。提前准备的凭据本身不转移权益。其他报价失效按标的索引在产权变更同批写入，发给竞争者的通知只含本单已失效。

## 7　实施次序

1. 冻结两局历史夹具、旧版只读适配、模板清单与约束。先跑无价款 promise，证明脱离房产与通信仍可用。
2. 实现提案版本、全员认可、逻辑时钟、预留与成组结算。接入 Host 菜单、结果查询、投影和快照。以互换和三方任务验证无买卖假设。
3. 接入新版市场、Mock 和审计，跑通成功及违约分支。最后用真实 Agent 做探索性复测，报告正式动作率、失败原因和越权尝试，模型是否愿意成交不作为正确性门槛。
4. 延后融资、分期、授权代理、争议、补救、二次协商和跨世界结算。引入这些能力前需明确可逆边界、责任归属和证据来源。

## 8　验收规格

以下 **32 项已通过首版验收**。除历史输入与单独说明外，用确定性 Controller 和受信手动时钟。所有失败路径检查不得新增经济效果，所有成功路径核对 World 事实、角色视图与事件。存储相关用例在标准库和 immutables.Map 两种后端运行。

|编号|输入与动作|预期|
|---|---|---|
|T01|加载第一局，读至 S3 中断|只保留 B→H2 的 880000 历史报价，无 H3 正式提案、无协议|
|T02|加载第二局至 r42|只有 H5 的 850000 历史报价，付款和交期未定义，88 万未形成反提案|
|T03|只有聊天“同意成交”，另改挂牌价|无认可、冻结或归属变化，已有条款保持原值|
|T04|提交缺字段、附加角色、负数、浮点、布尔、2^53、未知单位|逐项拒绝，不生成提案|
|T05|创建 O1 后发送口头还价，再正式 counter|前者保留 O1，后者产生 O2，只有新作者认可|
|T06|旧菜单接受 O1，再拒绝 O2|旧菜单刷新，两个版本均不可匹配|
|T07|非作者撤回，再由作者撤回|前者拒绝，后者终结，仅一次通知|
|T08|三方模板，第二方认可后撤销|尚无预留，撤销终结，第三方无法补签|
|T09|三方全部认可，重复最后一次认可|仅一份协议、一组义务，角色槽与约定一致|
|T10|两个买家同时被接受，同一 H5|至多一笔匹配。败方刷新后不能越锁，不能看到获胜身份|
|T11|B 同时报两套，余额只够一套|允许两份 OPEN，第二笔匹配失败，不留最后一次认可或孤锁|
|T12|同账户两项需求各 60，余额 100|合并检查拒绝，不能逐条通过|
|T13|锁定期间场景尝试转卖、删除或超支|World 约束拒绝，原协议和预留完整|
|T14|执行 6 节步骤 3|冻结 850000，无产权和总额转移|
|T15|执行 4a 并重复提供证据|只结算一次，核对双方余额、唯一产权和旧报价失效|
|T16|构造结算最后一项违反约束|归属、余额、预留、事件与操作记录全部不变|
|T17|执行 4b 后迟交凭据|责任归卖方，释放全部预留，不能复活|
|T18|到期为 4，在独立分支分别于 3 和 4 接受|前者可匹配，后者拒绝，清理索引延迟也相同|
|T19|没有时钟驱动提交限时条款，再模拟模型超时|限时动作不可用，超时不推动 tick|
|T20|推进跨过多个截止点，中途重启再推进|按截止点处理，同点顺序一致，无重复释放或事件|
|T21|条件失败、超时、满足各走一个分支|前两者取消并释放，无违约。后者解锁义务，预留仍在|
|T22|关闭通信，单方承诺提供情报|仅承诺人负担义务，无账户或资产要求，受益人可见待办|
|T23|本人自述完成，再提交受信任务事实|自述不改变进度，可信事实使任务完成一次|
|T24|两物交换，其中一物已锁，再用两物可用的分支|前者无部分交换，后者同步互换，无金额字段|
|T25|A 从 S4 聊天得知 B 出价，猜测订单编号|只能看转述，无订单、余额、证据或存在性泄露|
|T26|中介持有私聊权限，尝试替卖方签署|无菜单且伪造请求失败，卖方仍可自行决定|
|T27|准备提交后更换 Controller 或撤权|旧绑定或旧策略失效，重投不泄露撤权内容|
|T28|同角色同 op_id 同参、异参重试|同参返回原结果，无重复效果。异参 KEY_CONFLICT|
|T29|提交成功、通知前崩溃，从提交后快照恢复|可查原业务结果，未确认事件可重送，客户端去重|
|T30|同名标的两市场，另从已冻结市场 fork|仅子分支结算，父分支仍冻结，独立市场不变，令牌不可跨域|
|T31|恢复时缺失旧模板或规则版本|拒绝继续写，补齐原版本后可确定性恢复|
|T32|Hypothesis 状态机生成出价、改价、签署、推进、证明、恢复和 fork 序列|逐步对比独立参考模型，检查总量守恒、唯一锁、终态单调、无重复效果及跨后端一致|

T32 建议首轮每后端至少 100 条序列，每条最多 50 步。将缩减后的反例保存为固定回归用例。T10 另做真实线程屏障测试，序列生成不替代并发测试。验收报告应分列历史解读、受控运行、真实模型探索和未覆盖能力。

## 附录　本机探针

从仓库根目录运行，令 PYTHONPATH 包含仓库根目录与 src，在临时环境安装上述两个测试包。成功输出为 `after error: accepted` 和 `passed`。探针只检验现有底层能力。

```python
from scenarios.real_estate.market import build
from moiraloom.world import WorldRef,World,WorldError
from moiraloom.world.changes import ChangeSet,RemoveRelation,AddRelation
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor
from transitions import Machine
from hypothesis import given, settings, strategies as st
m=Machine(states=['pending','accepted'],initial='pending',auto_transitions=False)
m.add_transition('accept','pending','accepted',after=lambda:1/0)
try: m.accept()
except ZeroDivisionError: print('after error:',m.state)
@settings(max_examples=50,derandomize=True,database=None,deadline=None)
@given(st.integers(1,100000))
def race(n):
    w=build(WorldRef("w","main")).world
    base=w.head().version
    gate=Barrier(2)
    def run(r):
        c=ChangeSet(base,'take'+r+str(n),(RemoveRelation('title1'),AddRelation('to'+r,'owns',r,'H1',{})))
        gate.wait()
        try: return c,w.commit(c)
        except WorldError as e: return c,str(e)
    with ThreadPoolExecutor(2) as p:
        results=list(p.map(run,'AB'))
    (c,ok),=filter(lambda x:x[1]!='STALE_BASE',results)
    assert w.commit(c)==ok
    restored=World.from_snapshot(w.catalog,w.export(w.head().version))
    try: restored.commit(c)
    except WorldError as e: assert str(e)=='STALE_BASE'
    else: raise AssertionError()
race()
print('passed')
```
