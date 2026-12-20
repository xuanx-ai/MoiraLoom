# MoiraLoom World 模块技术选型与详细架构设计

2026-12-19 · 评审稿 0.1 · [代码基线 d2cd264](https://github.com/xuanx-ai/MoiraLoom/tree/d2cd26425c0941a3ebb2e33fc7fce089fc2b5038) · [框架目标架构](https://github.com/xuanx-ai/MoiraLoom/blob/d2cd26425c0941a3ebb2e33fc7fce089fc2b5038/docs/target-architecture.zh-CN.md)

**评审结论：建议使用实体、不可变组件和有独立身份的有向关系，共用一份版本化状态。** 首版以 Python 标准库实现小型内存后端。把关系存成一等记录，按需生成图算法输入。保留替换内部表结构的能力，暂不引入完整 ECS 运行时或图数据库。该建议仍需通过第 11 节的验收与对照实验，尚未写入产品代码。

## 1. 决策依据与范围

假设机构 A 和 B 之间存在两份供水协议。两份协议方向、关系类型、端点都相同，却有不同额度、签署时间和披露范围。一次操作只能撤销其中一份。另一条世界分支应保留原来两份，普通观察者甚至无权知道第二份存在。

这个案例同时要求组件组合、同类型平行边、稳定身份、原子修改、分支隔离和角色投影。仅有高效的组件遍历或最短路径查询，无法回答上述问题。

| 决策 | 首版建议 | 改变选择的条件 |
|---|---|---|
| 领域表示 | Entity + Component + Relation。规则由场景提供 | 持续出现高频同构数值更新时，允许专用模型维护内部数组 |
| 权威存储 | 按分支发布不可变根，初版用分桶字典写时复制 | 若实测维护成本或历史驻留内存过高，对照 immutables.Map |
| 关系查询 | 关系表加双向邻接索引。支持稳定边 ID、按类型的唯一性和基数约束 | 多跳分析超出基本遍历时，导出 NetworkX 或 rustworkx |
| 现成 ECS | Relics 作为功能最接近的对照，tcod-ecs 作为 Python 3.10 的对照 | 真实第二场景证明其查询、存档和维护收益大于适配成本 |
| 持久化 | 定义快照与提交格式，首轮做内存和 JSON 往返 | 需要崩溃恢复时优先验证 SQLite 事务；图数据库按查询需求独立评估 |
| 可见性 | 复用现有 visibility，原始状态限于可信边界 | 所有面向角色的出口始终执行字段投影 |

World 管理“哪个版本有哪些事实，怎样一致地改变它们”。不负责时间推进、行动调度、模型决策、网络连接或自然语言解释。本稿不恢复仿真内核选型。文中 **实测** 表示附带脚本可重现，**源码** 表示固定发布物或仓库中的实现，**建议** 表示 MoiraLoom 的待实现设计。

## 2. ECS 方案比较

ECS 可以分别复用数据组织、查询索引和系统执行。MoiraLoom 现阶段只需要前两项。以组件组合代替大量实体子类，不要求场景实现每帧更新或把所有操作改造成 System。

| 候选 | 可直接使用或借鉴的机制 | 持有权威状态的代价 | 定位 |
|---|---|---|---|
| [esper 3.9](https://pypi.org/project/esper/3.9/) · MIT · Python ≥3.8 | 组件增删、多组件查询、[多世界上下文](https://github.com/benmoran56/esper/blob/master/README.md) | 模块级活动上下文需切换。两个世界首实体实测均为 1。需要额外隔离并发访问、关系和历史 | 单个辅助模型或简易基准 |
| [tcod-ecs 5.6.0](https://pypi.org/project/tcod-ecs/5.6.0/) · MIT · Python ≥3.10 | 显式 Registry、关系组件、查询交集、实体继承 | 同一关系键与目标只对应一个值。clear 后入向引用仍在。需自定义删除、平行边、版本提交 | 最合适的 3.10 ECS 对照 |
| [Relics 0.1.1](https://pypi.org/project/relics-ecs/0.1.1/) · MIT · Python ≥3.11 | [预制体、组件、带属性的边、正反索引、观察器和快照](https://github.com/ssube/relics) | 默认边键不能独立标识同类型平行边。公开写接口直接改变 World。需约束写入口并解决解释器下限 | 最接近需求的完整 Python 实现，值得保留为对照 |
| [Flecs](https://www.flecs.dev/flecs/Relationships.html) | 关系对、通配匹配、排他关系、删除规则 | 采用原生运行库还涉及跨语言绑定、句柄映射与快照版本 | 借鉴关系声明与约束 |
| [EnTT](https://github.com/skypjack/entt/blob/main/docs/md/entity.md) | 稀疏集合、实体版本、快照加载和实体映射 | C++ 注册表及序列化边界需要适配 | 借鉴稳定引用、装载和重映射 |
| [Bevy ECS](https://docs.rs/bevy_ecs/latest/bevy_ecs/relationship/trait.Relationship.html) | 关系源与目标集合配对、钩子维护反向关系 | Rust 组件类型与运行环境需要整合 | 借鉴单一事实来源和反向索引维护 |

后三项为官方文档调研，未编译、压测或审计原生依赖。Python 候选按本次发行文件和运行行为比较，未按星标数给出成熟度分数。Relics 功能接近不代表已验证长期兼容性。

### 2.1 现成 ECS 能解决到哪一步

- **esper** 的 `esper/__init__.py:188,341,419,563` 分别提供世界切换、实体删除、添加组件与联合查询。若包装成后端，不能在切换上下文与完成读取之间挂起异步调用。目标是避免调用方依赖全局活动世界。
- **tcod-ecs** 的 `tcod/ecs/entity.py:112–122,241–257` 明确区分清空实体自己的数据与清除指向它的关系。可把每份协议提升为一个单独实体连接 A、B，也可给关系键加入协议编号。前者增加节点和查询跳数，后者会把业务实例 ID 混入类型索引。两种都应与一等边记录对照。
- **Relics** 的 `relics/world.py:368–422` 先验证端点和 Edge.validate，再按源、边类型、目标写入正反索引。删除实体时会清理入边和出边。其 JSON 快照可直接用于独立 Relics 世界。框架仍须另外处理授权、分支范围、操作去重、私有状态和恢复能力。

## 3. Bunnyland 源码剖析

固定 [thalismind/bunnyland-server 87824d3](https://github.com/thalismind/bunnyland-server/tree/87824d3c56a32ad91c522dbc242939b11592af05)。[项目配置](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/pyproject.toml#L1-L40) 声明 Python ≥3.12 且 <3.15，AGPL-3.0-or-later；[锁文件](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/uv.lock#L2618-L2621) 使用 relics-ecs 0.1.1。本次阅读 Bunnyland 上层源码并实际运行独立 Relics 包，未启动 Bunnyland 服务。

### 3.1 一次变化怎样穿过世界

| 环节 | 源码证据 | 设计启发 |
|---|---|---|
| 构建实体 | [core/ecs.py](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/ecs.py#L12-L54) 注册空预制体，创建后组合组件；封装移除后重新添加的替换操作 | 实体创建可统一为 ID 加初始组件。替换操作应对外表现为一个变化 |
| 表达关系 | [core/edges.py](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/edges.py#L1-L79) 以 Contains 表示位置或占有，Holding、Wearing 为额外语义，ControlledBy 带代次 | 每个事实选择一个权威表示。派生关系以约束维持，避免在多个字段同时记录归属 |
| 查询 | [core/graph_query.py](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/graph_query.py#L48-L177) 限制查询形状，通过注册表解析组件和边，再绑定变量 | 先支持限定类型与方向的查询，跨组件组合无需先引入通用图语言 |
| 提交入口 | [WorldActor.submit](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/world_actor.py#L372-L400) 初筛并入队；[执行处](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/world_actor.py#L1212-L1235) 合并动作与成本，构建事件 | 接收、执行和生效应区分。资源消耗与业务变化应同批处理 |
| 变更与补偿 | [MutationPlan](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/mutations.py#L414-L524) 先预检、逐项应用、检查约束并构造结果；异常时逆序执行补偿。终态删除另行提交 | 借鉴声明式变更计划。MoiraLoom 在候选根内完成删除与校验，失败丢弃候选，避免维护每个操作的逆操作 |
| 持久化 | [persistence.py](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/persistence.py#L311-L341) 逐实体导出组件与关系，附世界元信息 | 序列化稳定数据，恢复时重建索引。实体快照不能单独代表一次可恢复运行 |

### 3.2 三个不能直接照搬的细节

1. [AddEdge](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/mutations.py#L277-L306) 会查找同类型同目标的旧边，以便补偿恢复。这个语义适合单值关系。对两份相互独立的协议，覆盖其中一份会丢失信息。
2. [核心校验](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/mutations.py#L422-L469) 要求唯一世界时钟、位置和控制者上限，并检查行动点等数值。通用 World 只应提供规则注册与校验机制。位置、行动点和时钟属于场景或宿主。其相关实体计算还读取 Relics 私有邻接表，MoiraLoom 应提供显式的入边、出边接口。
3. [删除逻辑](https://github.com/thalismind/bunnyland-server/blob/87824d3c56a32ad91c522dbc242939b11592af05/src/bunnyland/core/mutations.py#L379-L404) 延迟删除，执行计划限制删除与自定义不变量组合。不能从补偿代码推断跨进程崩溃时的持久原子性。MoiraLoom 需保证读者只见旧根或新根，存储事务另行验证。

**复用边界。** 可直接依赖独立发布的 Relics 做隔离对照。Bunnyland 应用层只参考设计行为，独立实现。未复制其源码或资源，也未据许可名称推导具体再分发结论。

## 4. 属性图与存储选择

按[属性图的节点、关系和属性语义](https://neo4j.com/docs/getting-started/graph-database/)，实体对应节点，组件是分组且有模式的属性，关系是可携带属性的有向边。核心需要关系身份、邻接和有限遍历。是否引入图数据库取决于查询和运维需求。

| 技术 | 直接复用点 | 限制与选择 |
|---|---|---|
| 标准库 dict、tuple、frozenset | 组件索引、双向邻接、不可变记录、分桶复制 | 自行维护变更与索引一致性。首版默认 |
| [NetworkX MultiDiGraph](https://networkx.org/documentation/stable/reference/classes/generated/networkx.MultiDiGraph.copy.html) · BSD-3-Clause | 用 relation_id 作为边 key，复用连通性、路径和传播算法 | 普通 copy 共享嵌套属性。只传入独立、按用途裁剪的图。3.10 实测 3.4.2，3.12 实测 3.7 |
| [rustworkx PyDiGraph](https://www.rustworkx.org/stable/0.18/apiref/rustworkx.PyDiGraph.html) 0.18.1 · Apache-2.0 | 计算密集的图遍历候选，支持多重边 | 节点位置可复用。映射仅在本次投影有效，需实测转换开销后决定是否引入 |
| [immutables.Map](https://github.com/MagicStack/immutables) 0.21 · Apache-2.0 | 哈希数组映射树，更新时共享旧结构 | 实测适合稀疏历史更新。不能自动冻结值对象。作为首个可替换表实现 |
| [SQLite](https://sqlite.org/isolation.html) | 事务内落盘提交批次、幂等回执、快照位置，用索引支持恢复 | `sqlite3` 随 Python 提供。适合后续单机持久化验证，本次未做故障实验 |
| [Neo4j 与模式约束](https://neo4j.com/docs/getting-started/cypher/schema/) | 多跳模式检索、独立图查询服务 | 当跨版本分析需求明确时做只读投影。首版不维护两份可写状态，也不作数据库部署选型 |

## 5. 可复现实验

### 5.1 语义验证

| 实验 | 实测结果 | 对架构的影响 |
|---|---|---|
| esper 两个世界分别创建首实体 | 两次返回 ID 1，各自读取的值不同 | 身份必须带世界与分支上下文 |
| tcod-ecs 两次写同关系键，再 clear 目标 | 额度仅剩 7，来源仍引用该目标 | 删除规则必须显式声明，不能把 clear 等同于销毁 |
| Relics 先写额度 2 再写 7 | 出边和入边各一条；JSON 还原后额度 7、组件值 9；删除副本目标未改变原图 | 可复用基本存档，需额外表达平行边。仅验证小型示例 |
| NetworkX 两个键表示两份协议 | 关联两条边；修改普通副本嵌套字典影响原图，深复制对照隔离 | 对角色或分支传递独立不可变值 |
| rustworkx 两条边后删除目标并创建新目标 | 边数从 2 到 0，删除与新建索引均为 1 | 数组位置不适合作为跨版本引用 |

### 5.2 历史保留的微基准

Windows；字典包含 20,000 个整数键，执行 128 次不同键的单点更新，保留初始表和全部 128 个新版本。每行时间为五轮总耗时的中位数，另跑一轮用 tracemalloc 记录额外峰值，排除初表构造。对每次更新检查历史值与最终值。分桶方案为 64 个按整数取模的表，每次只复制一个桶和根元组。

| 方法 | Python 3.10.11 耗时 | 额外峰值 | Python 3.12.14 耗时 | 额外峰值 |
|---|---:|---:|---:|---:|
| 每次全表浅复制 | 19.753 ms | 72.013 MiB | 18.727 ms | 72.012 MiB |
| 64 桶写时复制 | 0.460 ms | 1.208 MiB | 0.489 ms | 1.207 MiB |
| immutables.Map | 0.128 ms | 0.129 MiB | 0.137 ms | 0.129 MiB |

**结论与限制。** 稀疏更新且保留大量版本时，应避免逐次复制整个表。Map 在本实验中表现最好。建议以分桶实现建立无依赖的语义基准，并尽早将 Map 纳入同一批真实场景测试。不能从整数表推断完整 World 的吞吐，tracemalloc 也不等同于进程总驻留内存。这组实验没有计入关系热点、嵌套载荷、索引、规则、事件和磁盘开销。脚本还包含 1,000 键对照。

## 6. World 的模块边界

```mermaid
flowchart TB
    C["controllers.Registry"] -->|BoundProposal| H["可信宿主与提交协调器"]
    H -->|固定读取版本| R["场景规则"]
    W["已发布 WorldSnapshot"] --> R
    R -->|ChangeSet 与事件草稿| H
    H --> P["World.prepare"]
    W --> P
    T["模式注册表与约束"] --> P
    P -->|候选根和事实差异| H
    H -->|唯一发布入口| S["分支提交单元"]
    S -->|下一版本| W
    W -->|限定读取| V["场景投影策略"]
    V -->|只读字段切片| A["ProjectionContext 与 visibility"]
    W -->|固定版本导出| G["可选图分析器"]
```

| 边界 | 有权做什么 | 无权做什么 |
|---|---|---|
| World | 保存权威事实，创建固定版本读视图，构建并验证候选根 | 直接调用控制器、决定行动是否合法或发布角色消息 |
| 场景与 Actions | 判断意图、目标、领域前提，生成数据化变化与事件草稿 | 保留可写实体引用、直接修改已发布根 |
| 提交协调器 | 复核身份和版本，将新根、事件、去重及待通知记录共同发布 | 对失败操作留下部分变化 |
| Visibility | 按受众和字段策略产生观察与回执 | 向角色交付全量图、可遍历的世界对象或其他角色记忆 |
| 图与群体模型 | 在授权投影上计算，带来源版本提出建议 | 将图节点位置当持久身份或直接写回底层存储 |

World 不是角色本身。角色可控制零个、一个或多个实体，授权由现有 Binding 与场景策略共同决定。领域中的控制关系可以作为事实记录，但不能仅凭一条边取得调用权限。

## 7. 数据模型与约束

### 7.1 标识与记录

| 记录 | 建议字段 | 关键约定 |
|---|---|---|
| WorldRef | world_id、branch_id | 与现有 Scope 前两项相同；角色 ID 不属于世界主键 |
| VersionRef | world_ref、revision | 每个分支单调递增；不同分支的相同数字不可直接比较 |
| EntityRecord | entity_id、created_at、tags | ID 不携带权限、显示名和可复用内存位置。标签只表达类别，动态数据进组件 |
| ComponentRecord | entity_id、type_key、schema_version、data、last_change | 每个实体同一逻辑类型最多一份；升级版本不会产生第二个同类型组件 |
| RelationRecord | relation_id、kind、source、target、schema_version、data、last_change | 独立 ID、方向明确、允许属性；端点必须同时存活并属于本快照 |
| WorldRoot | version、parent_version、schema_manifest、entities、components、relations、retired_ids、indexes | 数据和索引一起冻结。parent_version 是完整引用，支持追溯分叉来源 |
| ChangeSet | base、cause、operations | 全部操作针对同一分支和基准版本，顺序显式，不保存可执行闭包 |
| PreparedChange | base、candidate、delta、affected_ids | 只可交给可信提交协调器。未发布前不可投递、不可外部读取 |

**身份分配。** ID 用不透明字符串。外部实体引用必须携带 WorldRef。分叉时保留既有实体与边的 ID；新分配的 ID 进入提交记录，重放沿用原值。已删除 ID 在同一历史内禁止复用，首版可用墓碑集合并计入快照成本。created_at、last_change 保存完整 VersionRef，避免子分支从零编号后误读祖先版本。继承数据中的实体引用按本快照解析，跨分支对照由实验工具处理。

**值语义。** 组件和关系共享现有 contracts 的严格 JSON 值约束，递归冻结后再存入根。建议 type_key 为稳定的命名空间名称，schema_version 为正整数，投影或注册时组合为已有的字符串模式名。禁止以 Python 类名或对象地址作为长期标识。精确金额使用整数最小单位并声明单位。凡需随删除维护的实体引用优先使用显式关系，首版禁止在未声明的普通属性中嵌入具有引用语义的 ID。

### 7.2 数据应放在哪里

| 需求 | 建议表示 | 原因 |
|---|---|---|
| 一个蓄水池的容量与库存 | water.stock 组件 | 同生命周期的单体数值 |
| 组织之间的授权、信任、供应关系 | 带类型和属性的有向边 | 需要独立查询正向与反向 |
| 同方向的两份独立供水协议 | 两个 agreement 边 ID | 能逐份撤销、修改与投影 |
| 合同有三方、附件、审批及付款实例 | 合同实体加多条参与关系 | 边自身也需被其他实体引用时将其提升为实体 |
| 当前产权 | 一个 owns 边，目标最多一条同类入边 | 反向查询从索引派生，不另存可写 owner 字段 |
| “某人声称储量为 100” | 已发送的消息事件、接收者的私有信念 | 不覆盖水库的实测库存 |
| 路径长度、中心性与群体估计 | 带输入版本的派生结果 | 不自动写入事实，持久化须显式提交 |

### 7.3 注册表与关系约束

场景装配时注册 ComponentSpec 和 RelationSpec。每项包含类型键、版本、载荷模式、迁移路径与可选纯校验函数。关系额外声明端点所需组件、是否允许自环、重复策略、每端基数、删除策略和可选无环约束。未注册类型不能写入。字段可见性仍由投影策略决定。

| 关系 | 同端点同类型 | 基数和额外约束 | 默认删除策略 |
|---|---|---|---|
| contains | 唯一 | 每个目标至多一个父节点，禁止自环与有向环 | restrict |
| supplies | 允许平行 | 每条协议有独立额度与标识；额度非负 | restrict |
| owns | 唯一 | 本例要求资产恰有一个拥有者，在最终候选根校验 | restrict |
| follows | 唯一 | 可多入多出，禁止自环 | detach |

这些是示例场景配置，不能在核心中判断类型字符串。缺省使用 restrict。detach 只删除关联边，不连带删除相邻实体。删除实体时同时检查入边、出边和端点组件依赖，删除组件也要检查仍依赖它的关系。自动级联删除实体暂缓。自环去重后处理一次。对于有向无环约束，新增 u→v 时检查候选图中是否存在 v 到 u 的路径。一次创建多条边时须在最终状态验证整批。

## 8. 内存结构与查询 API

### 8.1 一份数据，多个派生索引

| 结构 | 键 → 值 |
|---|---|
| entities | entity_id → EntityRecord |
| components | (entity_id, type_key) → ComponentRecord |
| relations | relation_id → RelationRecord |
| by_component | type_key → 实体 ID 集合 |
| entity_types | entity_id → 组件类型集合 |
| outgoing / incoming | (实体 ID, kind) → 关系 ID 集合 |
| incident | 实体 ID → 关联边 ID 集合，支持删除和无类型邻接 |
| unique_pairs | (kind, source, target) → relation_id，仅唯一型关系需要 |

关系表持有属性，索引只存 ID。所有集合都必须不可变，候选构建器在单批内仅复制首次触及的桶，批末冻结。64 桶是实验参数，不能据此固定公开协议。高出度节点或大类型集合仍可能发生整集合复制，建议以分片成员表或持久集合对照。分桶使用进程内哈希时不得将桶号、遍历次序或内存布局写入快照。

**查询成本。** 单条记录按键查询期望常数时间。多组件过滤从最小成员集合开始，再检查其余成员。指定类型和方向的邻接读取只扫描对应边。稳定返回顺序另计排序成本。跨多跳查询默认设置深度、访问节点与结果条数上限，达到上限显式返回截断标志。所有分页游标绑定版本、查询签名与位置，不能跨版本续用。

### 8.2 建议接口

```python
from typing import Protocol

class WorldReader(Protocol):
    @property
    def version(self) -> VersionRef: ...
    def entity(self, entity_id: str) -> EntityRecord | None: ...
    def component(self, entity_id: str, key: str) -> ComponentRecord | None: ...
    def relation(self, relation_id: str) -> RelationRecord | None: ...
    def select(self, query: EntityQuery) -> EntityPage: ...
    def adjacent(self, query: EdgeQuery) -> EdgePage: ...

class WorldBackend(Protocol):
    def read(self, version: VersionRef) -> WorldReader: ...
    def prepare(self, base: WorldReader, changes: ChangeSet) -> PreparedChange: ...
    def restore(self, snapshot: SnapshotData) -> WorldReader: ...
    def fork(self, source: VersionRef, child: WorldRef) -> PreparedBranch: ...

class CommitPort(Protocol):
    def publish(self, batch: CommitBatch) -> CommitResult: ...
```

以上为接口草案。EntityQuery 包含 all_of、none_of、标签、limit 与 cursor。EdgeQuery 包含起点、方向、可选类型、limit 与 cursor。Page 返回版本、有序结果、下一游标与截断信息。默认按稳定 ID 词典序，路径并列时按边 ID 解开并列。read 固定版本，不能跟随最新分支头自动漂移。过期版本不可用时返回 VERSION_UNAVAILABLE，禁止悄悄改读最新状态。

WorldReader 仅供场景和可信投影器调用。对普通角色必须先投影再计算可见总量和分页；若先取全图前十条再过滤，会因空位和页数泄露隐藏关系。对外部图算法应明确计算范围：在授权诱导子图上求最短路，与计算全图最短路再隐藏节点可能给出不同结果。后者只有在场景显式授权发布汇总结果时才可使用。

## 9. 变更计划和一致提交

首版只需八种操作：CreateEntity、DeleteEntity、AddComponent、ReplaceComponent、RemoveComponent、AddRelation、ReplaceRelation、RemoveRelation。新增已存在记录或替换不存在记录均报错。ReplaceRelation 只更新属性，不变更 kind 或端点；改变端点时显式移除旧边、新增新边。已分配 ID 不重复使用。

### 9.1 一次产权转移

假设在 main 分支版本 42，资产 X 只有一条 seller→X 的 owns 边。经场景裁决后形成下列简化数据。金额单位由模式指定，成交价 890000，佣金 17800。示例忽略其他领域字段。

```json
{
  "base": {"world_id":"w1","branch_id":"main","revision":42},
  "cause": {"role_id":"seller","request_id":"rq7"},
  "operations": [
    {"op":"RemoveRelation","id":"old-owner"},
    {"op":"AddRelation","id":"new-owner","kind":"asset.owns","source":"buyer","target":"X","schema_version":1,"data":{}},
    {"op":"ReplaceComponent","entity":"buyer","type_key":"finance.balance","schema_version":1,"data":{"amount":60000}},
    {"op":"ReplaceComponent","entity":"seller","type_key":"finance.balance","schema_version":1,"data":{"amount":872200}},
    {"op":"ReplaceComponent","entity":"broker","type_key":"finance.balance","schema_version":1,"data":{"amount":17800}}
  ]
}
```

买家原有 950000，卖家与中介原有 0。场景检查总额守恒、余额下限、价格和资格。World 验证模式、引用和登记的拥有者唯一性。移除旧边后的中间状态不会被其他读者观察，最终候选必须恰有一位所有者。操作失败时仍读到版本 42，成功后才整批转为 43。

### 9.2 发布过程

1. 宿主根据当前绑定鉴权，按 BoundProposal.key 查询已处理请求。相同规范化意图复用原结果，并按当前权限重新投影。相同键不同内容拒绝。不能让旧绑定借重试读取新角色数据。
2. 固定读取根，检查分支与基准版本。场景从该版本生成 ChangeSet。旧请求遇到版本差异时，框架内部先判断是否可在新根重新校验，不能把隐藏事实或全局版本返回给角色。
3. 校验操作类型、模式与可解析 ID，在私有工作区依序写入变更并维护索引。允许引用同一批已创建实体。首版禁止同一记录重复写入和删除再创建同 ID。
4. 校验候选终态。先做引用、基数及拓扑检查，再运行场景注册的纯约束。涉及全图的约束不得只检查直接邻居。任何失败丢弃候选，禁止用户回调产生外部副作用。
5. 可信协调器在提交临界区重新检查绑定、权限代次、分支头和去重记录。以比较并交换的方式共同发布新根、提交位置、事件与去重回执。内存版一次替换聚合根引用；未来持久版使用同一存储事务。两名写者不能同时成功推进同一基准版本。
6. 发布后按授权生成回执并通知订阅者。通知失败从提交记录恢复，不重复消费行动。只读决策或无变化拒绝可以记录处理结果，但不得伪造世界变化。提交记录位置与事实版本分开计数。

| 内部错误 | 处理原则 |
|---|---|
| UNKNOWN_SCHEMA、INVALID_VALUE | 拒绝计划，保留可信字段路径供诊断 |
| MISSING_ENDPOINT、ID_REUSED、DELETE_RESTRICTED | 不生成悬空引用，禁止自动补建 |
| CARDINALITY、CYCLE、INVARIANT_FAILED | 丢弃候选及其索引，公开原因由 visibility 另行决定 |
| STALE_BASE、BINDING_REVOKED | 重新授权和检查语义，不能自动替换原目标 |
| COMMIT_UNKNOWN | 按原去重键查询，未确认前不得分配新键重试 |

### 9.3 与现有模块的具体连接

- [contracts/internal.py](https://github.com/xuanx-ai/MoiraLoom/blob/d2cd26425c0941a3ebb2e33fc7fce089fc2b5038/src/moiraloom/contracts/internal.py) 已有 Scope、ProjectionContext、BoundProposal。WorldRef 从 Scope 提取世界和分支。ControllerCheckpoint 与角色记忆不得放进可查询实体。
- ProjectionContext 当前递归冻结 JSON 对象。直接传入 WorldReader 或关系图既不符合现有数据契约，也会扩大读取面。新增可信 SnapshotSelector，在同一 VersionRef 上读取策略需要的最小字段，构造 readonly_snapshot，base_revision 来自同一读取根。
- [visibility/projector.py](https://github.com/xuanx-ai/MoiraLoom/blob/d2cd26425c0941a3ebb2e33fc7fce089fc2b5038/src/moiraloom/visibility/projector.py) 继续分离公开选项与真实目标。若定位到具体关系，宿主将其局部选项 ID 映射到内部目标，不能要求模型填写全局端点。
- [controllers/runner.py](https://github.com/xuanx-ai/MoiraLoom/blob/d2cd26425c0941a3ebb2e33fc7fce089fc2b5038/src/moiraloom/controllers/runner.py) 现有 Registry.submit 返回提案，Registry.complete 记录回执。两者之间接提交协调器。Registry 的内存记录不能代替世界提交账本；若提交成功后调用 complete 前中断，应用原键查回结果。

## 10. 分支、快照与适配器

**分叉。** 从 w1/main@42 创建 w1/alternative@0，父引用为完整的 w1/main@42。只共享不可变数据与索引，后续修改隔离。应用层重新创建可执行请求、绑定、授权令牌和投递流。父分支的操作键不能在子分支生效。保存历史版本要有保留策略，活跃读视图和分叉祖先必须在回收前受到保护。

**世界快照。** 保存格式版本、WorldRef、revision、父引用、最后提交位置、类型清单、实体、组件、关系、墓碑和必要的 ID 分配状态。以稳定字段与记录顺序编码。恢复顺序为校验清单 → 显式模式迁移 → 建立实体 → 装载组件和边 → 重建索引 → 检查全局约束 → 发布新根。未知类型或缺失迁移应停止加载，原根保持不变。不要序列化 Python 类、数据库连接或图下标。

**恢复范围。** 世界快照只保证事实恢复。完整运行检查点还需单独保存宿主去重记录、待办事项、模型状态、随机源与控制器状态，并与世界提交位置对齐。当前尚未实现这些能力。重放只应用已记录变化，不能重发外部请求。

**图适配。** 导出时记录输入 VersionRef、被选关系类型、授权范围和属性清单。NetworkX 的边 key 使用 relation_id；rustworkx 使用本次导出独有的双向映射。算法结果必须携带输入版本。若分析期间世界已变化，结果可作为旧版本报告保留，写回必须重新核对。禁止把可变图对象缓存成权威事实来源。

## 11. 工程拆分与验收

建议在 src/moiraloom/world/ 下设 records.py、schema.py、query.py、changes.py、constraints.py、snapshot.py、memory.py 和 ports.py。先实现语义基准，图算法与可选表后端放入 adapters/，测试从同一套后端契约启动。

| 编号 | 验证情形 | 验收要求 |
|---|---|---|
| W01 | 不同分支引用同 ID；删除后尝试复用 | 读取范围隔离，禁止复用与错误分支写入 |
| W02 | 嵌套组件、外部源字典与旧根 | 任一外部修改不污染已发布根和子分支 |
| W03 | 两条相同方向同类型协议，撤销一条 | 另一条及入出索引保留且属性正确 |
| W04 | 唯一边、端点类型与整批形成的环 | 终态违反约束时整批拒绝 |
| W05 | 删除实体、删除必需组件、自环与入边 | restrict 与 detach 行为符合声明，无孤儿索引 |
| W06 | 产权转移及任一中间步骤失败 | 成功只产生一个事实版本，失败保持旧根与原始余额 |
| W07 | 两个写者使用相同基准版本 | 至多一个成功，另一个内部冲突 |
| W08 | 重复提案、异内容同键、提交后通知失败 | 不重复转移，回执按现时授权返回 |
| W09 | 快照恢复、清单缺失、旧模式迁移 | 等价读结果与重建索引；失败时原状态未改动 |
| W10 | 父子分支独立编辑、不同进程哈希种子 | 查询排序与编码稳定，分支不共享可变数据 |
| W11 | 两世界只改变隐藏边、私有属性和隐含路径 | 角色输入、操作、可见页数及拒绝理由无未授权差异 |
| W12 | 同一查询在内存索引与全表扫描上对照 | 随机创建、更新、删除后结果完全一致 |
| W13 | 与现有脚本控制器贯通；提交前撤权 | 使用真实投影与绑定校验，旧控制器响应不能生效 |
| W14 | 水资源与产权两个独立场景 | 核心无需增加领域分支或依赖图工具即可运行 |

**建议顺序。** 先完成记录、类型注册、只读查询与全表扫描参考实现。随后实现变化、终态约束、原子发布与双向索引。再做快照、分叉和现有三模块联调。最后使用真实分布比较标准库分桶与 Map，并用 tcod-ecs 或 Relics 试做同一查询集。若平行协议全部升格为实体且不再要求 Python 3.10，重新评估 Relics 作为主后端。

真实负载应同时覆盖大量只读角色、小比例写入、集中在单个热点节点的边、大批量更新和多分支保留。记录端到端吞吐、P95 延迟、进程驻留内存、快照体积、索引重建时间和适配代码量。先通过一致性测试，再考虑性能。W01–W14 是待实现验收计划，本次只执行第 5 节的独立库实验。

## 附录 · 复现实验

下载同目录的 [world_probe.py](world_probe.py)。使用两个独立的 Python 环境，在 PowerShell 执行以下命令。安装阶段需要联网，运行脚本无需外部服务。版本号对应本次测试，未锁定传递依赖。

```powershell
uv venv --python 3.10 .world310
uv pip install --python .world310/Scripts/python.exe esper==3.9 tcod-ecs==5.6.0 networkx==3.4.2 rustworkx==0.18.1 immutables==0.21
.\.world310\Scripts\python.exe world_probe.py

uv venv --python 3.12 .world312
uv pip install --python .world312/Scripts/python.exe esper==3.9 tcod-ecs==5.6.0 networkx==3.7 rustworkx==0.18.1 immutables==0.21 relics-ecs==0.1.1
.\.world312\Scripts\python.exe world_probe.py
```

脚本使用临时目录测试 Relics 存档，Python 3.10 环境跳过 Relics。运行时间随机器和后台负载变化。请以语义断言和同机重复测量为依据。
