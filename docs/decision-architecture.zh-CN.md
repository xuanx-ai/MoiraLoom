# MoiraLoom 详细设计 · 公共数据契约、角色观察与控制器

设计评审稿 v0.1 · 基线 [82c7163](https://github.com/xuanx-ai/MoiraLoom/tree/82c7163) · Python ≥3.10

本文是三个模块的拟议实现规格。文中的接口、目录、错误码和测试编号尚未发布。设计依据包括[框架目标架构](https://github.com/xuanx-ai/MoiraLoom/blob/82c7163/docs/target-architecture.zh-CN.md)以及本地《组件复用与 Concordia 源码分析》。本阶段用内存夹具提供事实、身份和裁决结果，不选定仿真内核。

## 1. 一次决策的边界

角色收到一条消息：“水库还剩 100 单位水。”发送行为可以核验，储量可能为真也可能为假。控制器能看到原话和已公开的来源，能请求核验，也能选择等待。只有获得授权的测量结果才能更新它看到的储量。替换控制器或更换交互界面不会改变这些规则。

| 模块 | 唯一职责 | 对外产物 | 禁止依赖 |
|---|---|---|---|
| contracts | 定义能交换的数据及结构校验 | 不可变值、编解码器、协议版本 | 角色策略、领域实体类、存储与模型 SDK |
| visibility | 为指定角色计算本次可见事实、观察、来源、操作与反馈 | View、Observation、ActionOption、Receipt | 控制器实现、提示词模板、网络客户端 |
| controllers | 把授权输入交给当前控制器，收回一次决定，管理调用生命周期 | Decision、调用结果、可选私有状态 | 全局状态、原始事件日志、具体裁决器 |

**依赖方向。** visibility 和 controllers 各自依赖 contracts，互不导入。宿主在装配层连接两者，持有认证绑定、请求登记表与投递位置。受信任的场景提供字段策略和候选动作。框架外部的裁决方决定动作是否生效。

```mermaid
flowchart LR
    S["只读事实与场景策略"] --> V["visibility"]
    H["宿主绑定与授权"] --> V
    V -->|角色视图与选项| H
    H -->|DecisionRequest| D["控制器调用器"]
    D -->|授权输入| C["人类 / 脚本 / Agent"]
    C -->|Decision| D
    D -->|已校验的响应| H
    H -->|绑定身份的行动| J["裁决接口或测试替身"]
    J -->|内部结果| V
    V -->|Receipt| H
```

宿主只需五个外部能力：解析当前有效绑定、取得一致的只读输入、登记和原子领取请求、提交带身份的行动、保存投递进度。谁触发决策、世界怎样推进、动作的冲突优先级和存储引擎均不在本设计内。

## 2. 公共数据契约 contracts

### 2.1 分清三个数据范围

| 范围 | 典型字段 | 允许读取者 |
|---|---|---|
| 宿主内部 | world_id、branch_id、role_id、binding_epoch、policy_revision、base_revision、event_id、提交回执 | 经授权的宿主、投影器及裁决接口 |
| 角色可见 | 公开角色别名、局部对象引用、视图令牌、可见来源、请求与选项 ID | 当前角色的授权调用方 |
| 控制器私有 | 笔记、信念、计划、检索索引、外部模型所需的最小上下文 | 指定分支中该角色的当前控制器实例及受权恢复服务 |

“公共”表示多个模块能共同使用定义。只有明确列入角色协议的字段允许离开宿主。内部信封和公开消息采用不同类型与编码入口，禁止通过删除少数敏感字段来生成公开对象。

### 2.2 表示与版本

- 首版采用标准库 frozen dataclass、Enum、Protocol 和显式 JSON 编解码器。内部列表转 tuple，映射递归防御性复制并冻结。只冻结最外层对象不能隔离嵌套引用。
- 线上值限定为 UTF-8 JSON。允许 null、布尔、字符串、整数、数组和字符串键对象。跨语言整数限定在 ±(2⁵³−1) 内；高精度数由场景使用带单位的十进制字符串定义。布尔不得作为整数通过。拒绝重复键、非有限数、未知类型和任意 Python 对象。
- 每条顶层消息包含 v 和 type，首版 v 为整数 1。领域字段由带命名空间和版本的 schema 标识，如 water.reading.v1。注册表按精确版本查找，缺失则拒绝装配。协议破坏性变更升级 v。新增字段经双方版本协商后启用，v1 对未声明字段一律拒绝。
- 对外 ID 是宿主分配的不透明字符串，不编码全局序号、角色秘密或事件总量。请求 ID 用于关联，不是认证凭据。对象引用只在约定的角色和分支范围内解析。公开时间由场景声明，禁止默认附带内部时钟。
- 建议首版可配置解析上限为单消息 256 KiB、嵌套 16 层、单请求 128 个选项。按 UTF-8 字节计量，超限返回明确错误，不静默截断。原型阶段验证后再调整这些默认值。

### 2.3 角色侧字段字典

表中未标问号的字段均必填。嵌套值继承外层版本。Id 表示不透明字符串，Object 表示由注册表验证的 JSON 对象。

| 类型 | 字段 | 不变量 |
|---|---|---|
| Source | ref: Id、kind: claim / record / result、label?: str | ref 为局部引用。来源不可披露时省略整个 Source，不暴露缺失项数 |
| Observation | id: Id、schema: str、data: Object、source?: Source | 仅表达一次获准投递的观察。相同文本可来自不同事件 |
| View | token: Id、schema: str、facts: Object | 当前可见事实的完整快照。缺失不等于 false 或零 |
| ActionOption | id: Id、kind: str、label: str、args_schema: str | 选项仅在本次请求内有效。真实目标、约束与处理函数保存在宿主 |
| DecisionRequest | v、type=decision_request、request_id: Id、view: View、observations: Observation[]、options: ActionOption[]、can_wait: bool | 同一请求重投内容不变。无选项且不能等待时不得调用控制器 |
| Decision | v、type=decision、request_id: Id、view_token: Id、mode: choose / wait、option_id?: Id、args?: Object | choose 必须有 option_id 和 args；wait 两者均禁止，且要求 can_wait |
| Receipt | v、type=receipt、request_id: Id、status: accepted / rejected / refresh、code: str、detail?: Object、observation_id?: Id | accepted 仅在确认生效后签发。code 来自公开错误表，detail 按该代码的字段白名单投影 |

观察为增量，视图为当前快照。观察不会自动覆盖视图。控制器可以相信一条陈述，但无权把它写入 facts。选项表达可尝试的交互，最终执行仍需校验。界面文案不能被用作动作标识。

### 2.4 宿主内部记录

| 类型 | 关键字段 | 用途 |
|---|---|---|
| Scope | world_id、branch_id、role_id | 分隔角色事实、引用、投递和记忆 |
| Binding | scope、principal_id、controller_instance_id、binding_epoch | 将一次调用绑定到一个有效控制器实例。重绑递增代次 |
| ProjectionContext | scope、policy_revision、readonly_snapshot、authorized_channels | 由宿主构造，禁止从角色请求反序列化 |
| PendingDecision | binding、request_id、view_token、base_revision、policy_revision、option_map、delivery_ids、state | 固定输入与服务端选项映射，管理单次响应 |
| BoundProposal | scope、request_id、binding_epoch、base_revision、kind、target、validated_args | 宿主根据绑定和选项映射构造。公开 Decision 不能指定身份与真实目标 |
| ControllerCheckpoint | scope、controller_kind、implementation_version、config_digest、state_schema、state、delivery_position | 仅供私有恢复，禁止通过普通角色接口导出 |

首版每个角色每个分支最多一个待决请求，一个请求最多生成一个行动。以 scope 与 request_id 组成稳定的下游去重键。原子领取后保存已验证决定、绑定和待交付事实，避免“已消费响应却没有可重投行动”。下游需要按同一键去重。该约定不承诺网络恰好投递一次。

### 2.5 完整线协议样例

宿主为 inspect 选项私下绑定目标 reservoir-7，参数模式 water.empty.v1 只接受空对象。样例 ID 为便于阅读而缩短。

```json
{
  "v": 1,
  "type": "decision_request",
  "request_id": "rq_41",
  "view": {
    "token": "vt_m8",
    "schema": "water.view.v1",
    "facts": {"station": "North"}
  },
  "observations": [
    {"id": "ob_f2", "schema": "social.message.v1",
     "data": {"text": "水库还剩 100 单位水。"},
     "source": {"ref": "src_k3", "kind": "claim", "label": "巡查员"}}
  ],
  "options": [
    {"id": "op_p9", "kind": "water.inspect", "label": "请求核验",
     "args_schema": "water.empty.v1"}
  ],
  "can_wait": true
}
```

```json
{"v":1,"type":"decision","request_id":"rq_41","view_token":"vt_m8","mode":"choose","option_id":"op_p9","args":{}}
```

```json
{"v":1,"type":"receipt","request_id":"rq_41","status":"accepted","code":"REQUEST_RECORDED"}
```

回执仅确认核验请求已登记。核验结果在随后获准的 Observation 中交付。若响应额外携带 role_id、target 或 amount，分别由顶层解码器和空参数模式拒绝。将 mode 改为 wait 时须删除 option_id 与 args。

## 3. 角色观察机制 visibility

### 3.1 策略接口与执行顺序

策略由受信任的场景实现。投影器独占对源数据的只读访问；输出构造函数只接受白名单中的公开字段。接口草案如下，类型名对应前文或下文说明。

```python
class ObservationPolicy(Protocol):
    def facts(self, ctx: ProjectionContext) -> PublicFields: ...
    def observe(self, ctx: ProjectionContext, event: EventRef) -> ObservationDraft | None: ...
    def options(self, ctx: ProjectionContext, view: View) -> tuple[OptionDraft, ...]: ...
    def feedback(self, ctx: ProjectionContext, result: InternalResult) -> FeedbackDraft: ...
```

EventRef 是受信任的事件引用。PublicFields 与三种 Draft 是尚未编码的候选值，不能直接发给控制器。OptionDraft 同时含公开描述和私有绑定，只有公开部分进入 ActionOption。投影器统一执行下面的步骤。

1. **固定输入。** 在同一授权策略版本和同一只读切片上取事实、观察和选项。版本不一致则丢弃结果重建，不混合两个时点的字段。
2. **先筛受众。** 联合验证分支、角色、渠道和事件接收范围。缺少策略默认为不可见。无权获知事件存在时，不产生空观察、占位符或跳号。
3. **再筛字段和来源。** 每种 schema 显式声明可公开路径，包括数组元素和嵌套对象。只通过局部引用暴露已授权来源。授权某条陈述不表示授权其附件或原始证据。
4. **生成操作。** 先基于角色已知能力生成选项，隐藏条件留给裁决阶段。若某选项的出现会泄露未知资源是否存在，展示通用查询或保持相同选项，除非场景明确把可用性定义为公开事实。
5. **验证与复制。** 对公开结构按 schema 校验，阻止内部对象、任意属性与共享引用逸出。策略异常时整批失败，不向控制器回退原始输入。
6. **登记后投递。** 宿主保存私有选项映射、请求及其投递集合，再发布角色消息。人类界面、模型提示、自动摘要和订阅使用同一份授权结果。

### 3.2 可见性对照与失效规则

| 情况 | 角色 A 应看到 | 不能推出 |
|---|---|---|
| 仅收到巡查员陈述 | 文本、获准的发言者别名和 claim 标签 | 储量是否真实、其他人是否收到 |
| 获准查看测量记录 | 可见记录、测量时间与获准来源 | 未披露的附件或其他角色笔记 |
| 无关角色收到私信 | A 没有因此新增观察、提示或刷新 | 内部事件数量与分支全局版本 |
| 操作因保密约束失败 | 通用 NOT_AVAILABLE | 隐藏对象存在性、对方预算与策略表达式 |
| 查看权限撤销 | 后续视图移除字段，未发送的旧投影作废 | 已交付的信息能被接收方自动遗忘 |

**视图令牌。** 令牌由宿主生成并绑定到请求和当前授权范围。全局变化不能单独触发面向角色的刷新。提交前重新检查授权、目标版本与可见意图。若只有无关隐藏字段变化，交给裁决方判断原提案是否仍适用。若可见目标、参数含义或角色承诺改变，则取消旧请求并要求新决定。不得自动变更目标或替换金额。

**投递与重连。** 宿主为每个 scope 维护可见投递序列。逻辑观察 ID 依据内部来源与接收范围建立稳定映射，同一来源的重复投递复用 ID；同文不同来源保留两条。重试时使用原请求和观察 ID。控制器适配器记录已应用 ID，与私有状态一起保存。宿主在收到有效 Decision 或绑定通道的明确确认后推进已送达位置。投递确认与请求领取相互独立，按连续确认的前缀推进，不能跳过缺失项。断线重连先复核权限。只补发仍被允许的未确认内容，禁止简单重播旧缓存。

**权限缩小。** 使旧请求、旧令牌及缓存失效。旧控制器私有记忆可能包含已撤权字段，默认停止该实例，基于重新授权的数据重建；仅在有可验证过滤策略时允许迁移。已经交给人类或外部服务的信息无法保证收回。恢复旧快照也必须遵守当前授权。

**信息泄露验证。** 使用只在隐藏维度上不同的两个输入，比较角色实际收到的字段、数量、顺序、选项、回执与模型提示。对新生成的局部 ID 只做保持引用关系的一一重命名，不忽略条数和顺序。该测试覆盖逻辑数据流，未覆盖时序侧信道。进程内 Python 扩展属于可信代码。

## 4. 控制器接口 controllers

### 4.1 最小协议与可选能力

```python
from typing import Protocol

class Controller(Protocol):
    async def decide(self, request: DecisionRequest) -> Decision: ...

class ReceiptConsumer(Protocol):
    async def on_receipt(self, receipt: Receipt) -> None: ...

class StatefulController(Protocol):
    def export_state(self) -> PrivateState: ...
    def restore_state(self, state: PrivateState) -> None: ...

class ClosableController(Protocol):
    async def close(self) -> None: ...
```

这里只规定调用形状。PrivateState 为已版本化、可序列化的私有组件状态。是否支持导出、能否继续计算和是否允许分支，由注册清单明确声明，不能仅凭方法存在认定。每个绑定由工厂新建实例，禁止跨角色、跨分支共享有状态对象。

- **decide** 一次返回一个意图。允许等待是场景能力。连接中断、超时、取消、模型错误均不自动等价于 wait。async 只描述调用方式，不规定世界时间或调度机制。
- **on_receipt** 在权威结果可见后交付，以 request_id 防重。同一事实若也作为 Observation 出现，回执的 observation_id 与该观察的 id 相同以避免重复学习。回执投递失败只能重发反馈，不得再执行行动。没有此能力的控制器从后续授权观察得知结果。
- **export_state / restore_state** 仅在无进行中调用、观察缓冲已经应用、已确认反馈已记录的安全点调用。若需暂停一个人类请求，由宿主保存请求和投递状态，恢复时重发或重新请求，不能序列化连接或 Future。
- **close** 释放订阅、连接与资源。先撤销绑定，再释放资源。关闭失败不得重新授权旧实例。无此接口时由宿主管理外部资源。

### 4.2 请求状态与竞争处理

请求状态由宿主管理，控制器只能返回 Decision。下图的状态与模拟时间无关。

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Claimed: 有效响应且原子领取成功
    Pending --> Cancelled: 换绑、撤权或视图失效
    Pending --> Expired: 等待期限已到
    Pending --> Failed: 调用失败且不再重试
    Claimed --> Submitted: 按去重键交付
    Claimed --> Cancelled: 确认尚未交付且已撤权
    Submitted --> Submitted: 结果未知时查询或同键重投
    Submitted --> Closed: 获得确定结果
    Closed --> [*]
    Cancelled --> [*]
    Expired --> [*]
    Failed --> [*]
```

1. 调用器先验证解码结果、当前绑定、请求 ID、令牌、选项及参数。公开请求的上下文以宿主登记的版本为准。wait 也作为显式决定交付，是否消耗机会由外部规则定义。
2. 在同一原子操作中重新检查绑定代次和 Pending 状态，持久记录已领取的规范化响应。换绑和超时都竞争这一个状态转换。旧绑定即使猜中有效 ID 也不能领取。
3. 相同请求、相同决定重试时，已授权者得到当前处理状态或既有回执。规范化比较以解码后类型和值为准，忽略对象键顺序，保留数组顺序。同一请求的不同决定拒绝处理，不覆盖已领取内容。
4. 已领取后、实际生效前发生撤权，裁决方必须在提交边界再次检查绑定代次。若已生效，保留原结果，向重连用户重新投影。结果未知时不能另发冲突行动，先按去重键核查。
5. 宿主决定在失败时重试、暂停或换绑。重试同一请求时不得再次应用相同记忆。若组件失败后无法证明私有状态一致，应隔离实例，从最近安全点重建或显式终止。取消异步等待不能保证后台线程或远端服务已停下。

### 4.3 错误与反馈分层

| 内部原因 | 对外处理 | 请求处理 |
|---|---|---|
| 未知版本、非法字段、无效参数 | INVALID_INPUT，允许指出公开字段 | 未领取，可在原请求仍有效时更正 |
| 未知请求、错误角色、令牌不匹配、撤权 | 统一 NOT_AVAILABLE，不返回他人请求详情 | 不改变合法持有者的状态 |
| 合法调用者所见选项已变化 | refresh / VIEW_CHANGED | 废止旧请求，新建请求和令牌 |
| 同一合法请求提交不同决定 | ALREADY_DECIDED | 保留原决定 |
| 控制器超时、返回损坏、依赖失效 | 调用器内部错误，必要时显示 TEMPORARILY_UNAVAILABLE | 按调用策略有限重试或结束，禁止自动批准 |
| 领域规则拒绝 | rejected / NOT_AVAILABLE 或经批准的领域代码 | 关闭相应请求，不把内部异常文本传给角色 |

在领取之前返回的协议错误不构成业务 Receipt。禁止把堆栈、完整提示、内部版本、全局事件序号或其他身份标识作为错误详情。普通日志只记录脱敏关联号、耗时、结果类别和重试次数。

### 4.4 三种控制器共用一个入口

| 实现 | 输入与输出映射 | 验证重点 |
|---|---|---|
| 脚本 | 按场景 kind 与授权事实选取选项，返回该请求内的 ID | 不依赖随机 ID 值或全局对象，可作为确定性测试替身 |
| 人类 | CLI 或其他渠道展示视图和选项，输入在本地转换成 Decision | 断线后复核绑定；含歧义的不可逆意图要求明确确认 |
| Concordia | 将未应用的授权观察转换成 observe 文本，组合当前视图和候选项，act 后按局部编号回映 | 不依赖文字标签授权，不让模型指定身份，过滤提示日志，过期决定作废 |

Concordia 适配器先用结构化来源 ID 防重，再渲染文本。不能用同文去重代替事件身份。若允许等待，将它作为本次可见选项之一并映射到 mode=wait。只提供一个合法动作也不能绕过决策确认。模型生成的解释不进入事实表。初期以 ListMemory 和模拟模型做一致性对照，联想记忆的跨进程恢复另行验证。

### 4.5 控制器替换与分支

| 操作 | 保持 | 重新创建或验证 |
|---|---|---|
| 同一角色改用另一控制器 | 角色身份、已提交世界事实、授权历史 | 新实例与绑定代次，重新生成待决定请求；私有计划默认不移交 |
| 同版本恢复 | 兼容的私有状态与已应用投递位置 | 当前权限、配置摘要、组件版本、失联请求状态 |
| 派生分支 | 获准继承的历史与分叉点状态 | 新 scope、令牌、绑定、投递映射与独立记忆；不继承可执行的旧请求 |
| 无法恢复的控制器 | 已记录的决定与结果仍可用于历史展示 | 禁止声明可精确续算。若改用新控制器，显式记录干预 |

## 5. 建议目录与首批交付

```text
src/moiraloom/
  contracts/
    messages.py       公开消息与不可变值
    internal.py       宿主内部绑定与行动信封
    codec.py          严格编解码与版本分派
    schemas.py        场景载荷验证注册表
  visibility/
    policy.py         策略协议与草稿
    projector.py      受众、字段、来源与反馈投影
    delivery.py       局部引用、投递位置与缓存失效
  controllers/
    protocol.py       决策与可选能力
    runner.py         调用、超时、取消与响应检查
    scripted.py       首个无依赖实现
tests/
  contracts/
  visibility/
  controllers/
  integration/        内存宿主、裁决替身与跨模块对照
```

现有 cli 负责输入输出，具体场景自带 schema 和 policy。控制器适配器按需加载。核心包导入不能触发模型客户端初始化。宿主在首轮由测试夹具提供，不在三个模块内部各自复制一份请求登记表。

| 顺序 | 可独立交付的增量 | 完成条件 |
|---|---|---|
| 1 | 数据类型、严格解码和 schema 注册 | 第 2 节样例双向往返，非法输入稳定拒绝 |
| 2 | 角色投影与投递 | 两个领域的对照夹具验证默认拒绝、授权变化和字段隔离 |
| 3 | 控制器协议、调用器与脚本实现 | 一次请求得到一个可校验决定，覆盖取消、超时与重试 |
| 4 | 内存宿主贯通三模块 | 无模型、无数据库、无仿真内核即可跑通一次决策与回执 |
| 5 | 可选的人类及 Concordia 适配器 | 重用同一套契约测试，单独报告模拟模型和真实模型覆盖范围 |

## 6. 验收矩阵

以下是计划测试，尚未开发。所有测试先用固定数据与可控的调用完成顺序，不以实际睡眠制造竞争。

| 编号 | 输入或故障 | 断言 |
|---|---|---|
| C01 | 第 2 节三条消息、合法 wait | 往返字段与类型一致，wait 不携带选项 |
| C02 | 重复键、布尔冒充整数、未知版本、超深结构、伪造身份、额外参数 | 拒绝且不调用裁决方 |
| C03 | 修改源字典、嵌套列表和角色 A 的对象 | B 的视图和已登记请求不变 |
| V01 | 水库实际储量不同，巡查员发言相同 | 未授权角色的事实、操作、可见来源与实际提示等价 |
| V02 | 两位发送者使用相同文本；另一路重复发送同一事件 | 前者保留两条证据，后者只应用一次 |
| V03 | 私信、隐藏关系边、未授权附件与未知 schema | 无占位符、序号缺口、公开字段外泄或原始输入回退 |
| V04 | 用户撤权后重连，旧缓存和旧记忆仍存在 | 不发送旧缓存，原实例失效，按新权限重建 |
| V05 | One House 默认局与真实 93 万报价对照局 | A 收到相同中介陈述，无法从操作、原因或版本识别内部报价数 |
| D01 | 同一决定并发提交两次，又改选另一项 | 一次有效领取，重复请求复用回执，不同决定拒绝 |
| D02 | 换绑、超时与迟到决定交错 | 只有有效代次能提交，旧返回不能污染新实例 |
| D03 | 领取后失联、提交成功后通知失败 | 同键恢复只生效一次；补发反馈不重复行动 |
| D04 | 拒绝、显式等待、超时、模型异常 | 四者状态与反馈可区分，不能互相代替 |
| D05 | 原实例与恢复副本收到不同后续输入 | 私有记忆、订阅与投递位置互不污染 |
| I01 | 脚本、人类输入替身与模拟 Agent 执行同一合法决定 | 相同授权输入和领域提案，均无全局对象引用 |
| I02 | 在不安装第三方 Agent 库的 Python 3.10 环境导入三模块 | 仅依赖标准库即可完成基础闭环 |

## 7. 评审时需要确认的取舍

建议先采用三个可逆约束：每个角色每个分支只有一个待决请求；控制器只能选取宿主提供的动作模板并提交验证过的参数；换绑默认不迁移控制器私有记忆。这些约束简化首版对照测试。若以后需要并行意图、开放式工具生成或记忆继承，分别扩展请求分组、模板注册与授权迁移协议。

三模块的第一项集成里程碑是从同一消息生成两份权限不同的观察，由两个可替换控制器返回决定，最终得到经投影的回执。这个里程碑无需决定世界时钟、事件队列、联合仿真或数据库的实现。
