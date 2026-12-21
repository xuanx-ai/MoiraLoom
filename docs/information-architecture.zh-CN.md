# Information 信息存储、检索与主动探查

技术选型与详细设计 · 基线 `e8e9e53` · [探针](research/information_probe.py) · [原始结果](research/information-results.json)

**结论**　openGauss Lite 7.0.0 的 AGE 与 DataVec 在本机通过同库、同会话、同事务写入与撤销、联合检索、重启后重新加载验证。建议将其列为**首选服务端检索后端**。单机默认使用 **World + SQLite FTS5 + 授权集合精确向量排序**。Neo4j Community 作为可选图后端，在可变跳数查询、图分析或可视化有明确需求时启用。首版无需同时维护两套独立数据库服务。

对于当前 MoiraLoom，应先确定各后端都要遵循的信息边界。实测中，全库取向量前四名再过滤，得到零条线索。相同数据先限定可访问记录再排序，可以找出报修、维修和霉斑。这个差异会直接改变玩家能否继续调查。

本文前半是已运行的独立数据库实验，后半是拟议框架设计。尚未把三库接入线上 World 写入路径，也没有改变现有角色行为。

## 1　验证问题与技术依据

|候选|直接使用的能力|需要 MoiraLoom 补足的部分|
|---|---|---|
|[openGauss Lite](https://opengauss.org/zh/download/) |单节点 SQL 表、[AGE 的 Cypher 函数](https://docs.opengauss.org/zh/docs/7.0.0-lite/datavec/apache_age_adaptation.html)、[DataVec 向量与 HNSW](https://docs.opengauss.org/zh/docs/7.0.0-lite/datavec/vector_index.html)、GIN 文本索引|连接初始化、业务键映射、中文切词、权限与分支约束、索引发布。仅验证所用能力，未验证 PostgreSQL 或 pgvector 全接口兼容|
|[Neo4j Community](https://neo4j.com/docs/operations-manual/current/introduction/)|原生属性图、路径匹配、[全文索引](https://neo4j.com/docs/cypher-manual/current/indexes/search-indexes/full-text-indexes/)、[向量索引](https://neo4j.com/docs/cypher-manual/5/indexes/semantic-indexes/vector-indexes/)|与 World 的投影同步、按每条边授权、受限候选排序、重建及进程管理|
|[SQLite FTS5](https://www.sqlite.org/fts5.html)|嵌入式表、B-tree、FTS5、SQL JOIN，配合 World 邻接表|深层图遍历预算、中文分词、精确向量函数。此次没有加载 sqlite-vec|

三者都不负责决定角色是否知道某条信息。数据库返回的相关候选仍需经过环境规则裁定。内存 World 的一次提交与外部库事务之间没有分布式原子性。

## 2　实验设计与复现

### 2.1 数据来源

使用 [TRADE_MARKET](../scenarios/real_estate/market.py) 的初始 World，读取真实 listing 和 owns。再读取 [第一局](research/deepseek-market-1.json)、[第二局](research/deepseek-market-2.json) 的非 wait 动作，分别放在独立历史作用域。合成信息是为检验漏水示例而加的测试数据，**不代表历史房源真实存在该缺陷**。

|键|内容与用途|
|---|---|
|1–6|六套房源和对应业主。键 2 为 H2|
|7、8、9|厨房漏水报修、更换下水管、维修发票 WX-1024|
|10、11、12|邻居投诉、橱柜霉斑、专业检测仍有渗漏|
|13–16|四个最高相关的干扰项，依次为无权限、其他市场、其他分支、未来版本|
|17–90|两局 28 + 46 条原始动作，保留角色、原文、修订和目标，作为跨世界干扰|

共 90 条记录、6 条有向边。`2→7→8→9`、`7→10`、`2→11→12`。AGE 的图节点存业务键与范围属性，正文和向量存关系表。Neo4j 以同键的节点属性和 LINK 边表达。SQLite 为记录表、边表与 FTS 表。所有查询共用同一份 JSON。SHA-256 为 `f512a1abae63a15f9c7d02558025f38012e09ba8c086c7a9499c4b4bbac66192`。

基准模拟已获部分档案与看房权限的角色。可见条件是 `scope=market/main ∧ lvl≤1 ∧ rev≤5`。该简化过滤器用于比较查询，实际设计还要做角色、边、字段与用途授权。90 条中有 10 条允许访问，历史文本只作负样本。H2 三跳只有一个合格终点，另设无过滤两跳与独立向量 Top‑3，避免把唯一命中误当排序质量。

中文统一取相邻汉字二元组，去重并用空格连接。三库分别使用 simple + GIN、whitespace 全文索引以及 FTS5 默认分词器。向量由维修、交易、交通三类词项出现数和常数 1 构成。查询向量 `[8,0,0,1]`。SQLite 用 Python UDF 求欧氏距离，DataVec 用 `<->`，Neo4j 用欧氏相似度降序。相同距离按业务键升序。实验检验检索链路和隔离，不能推断中文大模型向量质量、生产规模吞吐或普遍的 ANN 召回率。

### 2.2 可复现实验环境

Windows 宿主，WSL Ubuntu 24.04 x86_64、Python 3.12.3、SQLite 3.45.1。两套数据库均在本次新建的独立 Docker 实例中运行，未发布宿主端口。

1. 从[官方 x86_64 Lite 安装包](https://opengauss.obs.cn-south-1.myhuaweicloud.com/7.0.0/openEuler24.03/x86/openGauss-Lite-7.0.0-openEuler24.03-x86_64.tar.gz)下载 49,521,909 字节，与[官方校验文件](https://opengauss.obs.cn-south-1.myhuaweicloud.com/7.0.0/openEuler24.03/x86/openGauss-Lite-7.0.0-openEuler24.03-x86_64.tar.gz.sha256)一致，值为 `1e61dba257501da2fead4b949ffb2dcb9321e8dcecee15d088c3c17321346207`。
2. 容器基础镜像为本地 `opengauss:7.0.0`，底层 openEuler 24.03。用空 tmpfs 覆盖 `/usr/local/opengauss`，以 omm 身份展开 Lite 外包及内层 bin。内层包有 `age.so`、`age.control`、`age--1.0.0.sql`。基础系统缺少 libatomic.so.1，单独从原镜像复制该通用运行库。未使用原版数据库二进制或插件。按原目录设置 GAUSSHOME、PATH、LD_LIBRARY_PATH。手工解包时出现挂载根目录属性无法修改的 tar 警告，后续实际完成初始化、运行与重启。此路径未验证官方 install.sh 的全自动安装。
3. 以 omm 使用 gs_initdb 创建全新单节点，`enable_thread_pool=off`、`shared_buffers=128MB`、`max_process_memory=2GB`、端口 15432、监听 localhost。以 gs_ctl 启动。服务端 version() 返回 openGauss-lite 7.0.0 build 2397a86f，pg_extension 显示 AGE 1.0.0。在 postgres 库先执行一次 `CREATE EXTENSION age`。每个新连接执行 `LOAD 'age'` 和 `SET search_path=ag_catalog,public`。使用内置 vector 类型，未安装上游 pgvector。
4. Neo4j 镜像 `neo4j:5.26-community`，摘要 `sha256:1d8d184679210c332c1ce719bc6b4d17dbed03ee80c419d0c10296fe6ecf3fd5`，实际版本 5.26.35。两次 network none 启动退出码 3，改用专属 internal 网络后启动成功，未确定具体根因。堆初始 256 MiB、上限 512 MiB，页缓存 128 MiB。探针依赖隔离测试实例的本地无认证 HTTP，禁止对外开放或用于生产。SQLite 使用内存库。
5. 实验脚本只接受本仓固定夹具。生成步骤在仓库根目录使用项目环境。init 仅对空的临时实例执行一次，会创建图、表、约束和索引。run 在 WSL 执行，依赖 Docker、容器内 gsql 与 wget，热连接客户端使用本地 opengauss:7.0.0 镜像中的 Python 标准库。可用 ML_OG、ML_NEO 覆盖容器名。请勿用生产数据库执行。

```powershell
.venv/Scripts/python -m docs.research.information_probe fixture
```

```bash
export ML_OG=ml-info-lite-e8e9 ML_NEO=ml-info-neo3-e8e9
python3 docs/research/information_probe.py init
python3 docs/research/information_probe.py run > .runs/info/result.json
```

### 2.3 AGE 与 DataVec 共存证据

|验证层次|真实结果|
|---|---|
|同库同会话|创建 AGE 图和 vector(3) 表，Cypher 返回业务键 2，关联 SQL 表后 L2 距离为 0|
|同一写事务|创建业务表、写入 90 行、创建图与 90 个节点及 6 条边、建立向量 HNSW 和全文 GIN 后 COMMIT。另一个连接读到 90 个图节点|
|联合排序|H2 无过滤两跳 Cypher 返回候选后，用向量距离排序得到 12、8、10。该诊断仅在受信环境执行|
|跨模型回滚|同一事务插入向量行和图节点 999，联合查询计数 1，ROLLBACK 后分别计数 0、0|
|重启|单独重启 Lite 实例，新连接重新 LOAD，联合查询结果 16、15、14、13|
|执行计划|诊断会话设 enable_seqscan=off。联合 SQL 的 Nested Loop 同时出现 Ann Index Scan using mlvec 和 Function Scan on cypher，证明可在同一执行计划调用两者。默认优化器对小表未必选此计划|

重启后手工复核语句如下。探针中的有权限联合查询另加逐节点过滤和稳定排序，未要求一定使用近似索引。

```sql
LOAD 'age';
SET search_path=ag_catalog,public;
SET enable_seqscan=off;
EXPLAIN SELECT m.k
FROM public.ml m
JOIN cypher('mlinfo', $$ MATCH (n:Item) RETURN n.k $$) AS c(k agtype)
  ON m.k::text=c.k::text
ORDER BY m.v <-> '[8,0,0,1]'::vector LIMIT 4;
```

此处整型键转文本只为最小验证，生产适配器应映射稳定的内部代理键，避免跨类型隐式转换。共存结论限于本机版本、配置和查询形态，没有验证线程池开启、集群故障切换、备份迁移或高并发锁竞争。

### 2.4 三库实测结果

|用例|SQLite|Lite + AGE + DataVec|Neo4j CE|
|---|---|---|---|
|总记录数 / 合格记录数|90 / 10|90 / 10|90 / 10|
|三跳查发票|9|9|9|
|中文“维修”检索|8、9|8、9|8、9|
|可见范围精确 Top‑3|7、8、11|7、8、11|7、8、11|
|三跳 + 向量排序|9|9|9|
|全库向量 Top‑4|13、14、15、16，精确基准|16、15、14、13，ANN|13、14、15、12，ANN|
|全库 Top‑4 再过滤|空|5 次均空|5 次均空|
|预热后三跳联合检索中位 / p95，毫秒|0.028 / 0.109|6.286 / 7.381|7.706 / 13.845|

预热 5 次，串行计时 30 次，p95 取排序第 29 项。SQLite 在 Python 进程内执行，Lite 用同一 gsql 会话计时，Neo4j 使用同一 HTTP 连接并解析 JSON。各自包含的客户端开销不同。原始结果的 `warm` 是本表数据，`hybrid_ms` 为额外的 7 次短连接观测，含 docker exec 等开销，不能用于比较内核性能。一次 docker stats 读数分别为 Lite 895.5 MiB 和 Neo4j 751.7 MiB，Lite 含 tmpfs，内存预算也不同，不能等同于空载常驻内存。

4 个干扰向量与查询完全相同。相对精确集合，Lite 和 Neo4j 本次索引的五次重复查询分别命中 4/4 和 3/4。它们是在固定索引上重复同一查询，没有重新建图。**选择 SQLite 的理由是部署简单、当前小候选集可以精确过滤和排序**。Neo4j 的一次漏召回不足以否定其图能力。决定生产后端前仍需用真实中文嵌入、多玩家分支、独立图构建和并发写入做规模试验。

## 3　框架边界与依赖

**Information 管理信息从哪里来、能否取得、何时取得、如何复核。** Agent 自己保存推断、信任、记忆与搜索计划。人类与 Agent 使用相同角色能力。环境不输出隐藏事实目录、最优路线或标准答案。

|现有模块|接入点和新增约束|
|---|---|
|[World](../src/moiraloom/world/memory.py)|唯一权威提交点。一次行动的成本、访问凭证、证据、事件、去重结果放入同一 ChangeSet。prepare 仅预演，commit 成功后才对外投递|
|[Snapshot](../src/moiraloom/world/query.py)|按 VersionRef 固定读取。members 适合按类型、端点或有向关系取候选，reachable 只向外走。新增受限双向遍历，逐边及端点检查，不允许通过隐藏中间节点推断终点|
|[Catalog](../src/moiraloom/world/schema.py) 与 [Contracts](../src/moiraloom/contracts/schemas.py)|注册闭合字段和显式迁移。金额和时间使用安全整数。向量浮点数组仅存索引。不得向 World 写任意 JSON、模型输出对象或可执行表达式|
|[Communication](../src/moiraloom/communication/inbox.py)|消息只证明某人说过某话。结构化答复引用 message_id，记录原话和来源。聊天的接收者不会自动获得底层档案的查询权|
|[Visibility](../src/moiraloom/visibility/projector.py)|沿用 EventRef、频道、角色 audience、Delivery 确认和 Projector。记录使用 record，未经核验说法使用 claim。撤权触发绑定轮换与未确认投影重建|
|[Host](../src/moiraloom/host/manager.py) 与 [Controller](../src/moiraloom/controllers/runner.py)|增加可选 Instance.information，组合菜单和 info 事件，使用既有 BoundProposal、选项令牌、policy_revision 和提交守卫。旧场景未注册时行为不变|
|[Commitments](../src/moiraloom/commitments/service.py)|证据可由模板 verify 回调按指定任务核验。报价、资金和产权仍读取原模块。检测报告不会自动改变合同。付费调查复用账户约束与预留，禁止独立扣款后再写任务|

建议目录为 `information/model.py`、`authority.py`、`projection.py`、`retrieval/{base,sqlite,opengauss,neo4j}.py`、`investigation.py`、`service.py`。房屋、维修、物业、检测方法和证据发行者放进场景。首版时钟由 Host 注入，与交易共享同一分支模拟 tick。没有驱动时禁用耗时动作，不以墙钟或消息轮数代替天数。

## 4　数据模型与权威规则

### 4.1　World 持久结构

实体 ID 不随展示标题变化。下表 ID、枚举、版本号标签为 str，tick、序号、数量为 int，列表是同构元组。对可能缺失的结束时间、撤销、文件元数据、证据引用使用附加组件或关系。大文件存不可变内容库，World 记录内容摘要、大小、格式与受限引用，快照导出要带依赖清单。

|组件|核心字段|写入规则|
|---|---|---|
|info.source|kind, authority_key, owner, policy_key, schema_key|场景注册渠道、可声明谓词、核验人、授权条件和成本。渠道本身可能不可见|
|info.item|subject, predicate, kind, source_id, valid_from, recorded_tick, origin_branch, origin_revision, schema_key|kind 为 event、claim、evidence、disclosure 或 correction。附一种闭合值组件。原件不可原地覆盖|
|info.value.*|如 repair.v1 的 location, method, provider 与 inspection.v1 的 method, result, sampled_at|模板校验单位、取值和适用对象。已有 World 事实尽量使用版本化引用和最小快照|
|info.valid_until|exclusive_tick|事实有效期取左闭右开区间。更正可追溯到过去，保留系统获知时间|
|info.grant|holder, purpose, field_set, rights, issued_tick, policy_version|声明 discover、read、inspect、share 权限。可附到期和撤销记录，不能从一项推导另一项|
|info.acquisition|role, item, channel, acquired_tick, disclosure_version, action_id|表示该角色曾被授予指定版本的信息。另记投递与确认，不能据此推断本人已理解或相信|
|info.verdict|claim, authority, predicate, outcome, tick, rule_version|支持 corroborated、contradicted、inconclusive。必须引用证据。保留历次判断|
|info.case|initiator, subject, opened_tick, state|角色自己的多轮探查容器。合作方需显式获准。无需填写系统隐藏的目标答案|
|info.step|case, action, target, query_text, normalized_intent, state, start_tick, policy_version|一轮行动，附专用参数和可选到期、报价、预留、证据。敏感意图只给本人及授权审计器|
|info.operation|role, request_id, normalized_command, result_refs, event_refs|当前分支内按角色和请求 ID 唯一，重试复用既有经济效果，重投前按当前权限裁剪|
|info.event|seq, kind, object_id, audience, tick|持久投递依据，使用 info 命名空间。外部只见角色范围内的句柄|
|info.index_delta|seq, changed_ids, removed_ids, permission_keys, schema_version|可选事务内增量清单。漏记或版本断层时丢弃旧索引并重建，不依赖 World 内存提交缓存|

关系包括 `about`、`issued_by`、`derived_from`、`answers`、`supports`、`contradicts`、`supersedes`、`reveals`、`requires`。关系自身附 policy_key。derived_from 与 supersedes 要求无环，限制跨主体关联。证据撤销后标记依赖结论待复核，保留原始传播链。因果边只能来自场景确认，语义相似不构成因果。

### 4.2　权限与时间示例

|问题|权威来源|角色可做的事|
|---|---|---|
|H2 的产权及预计腾空日|owns 和 listing.days|看挂牌、申请产权核验。S1 说 30 天与原挂牌 20 天矛盾时，保留两个来源|
|去年如何维修|历史维修事件、施工单位记录|业主可以陈述，买家可要求披露凭据，发票只证明列明项目|
|当前还漏不漏|同一时点的环境状态与具备能力的检测渠道|现场观察可能只看到霉斑。检测需满足条件，历史维修不证明当前没有漏水|
|是否送家具|房东对意向有陈述权，正式协议由交易模块确认|询问、取得答复、将条件纳入正式提案|
|报价与支付能力|正式提案与经授权的资金证明|转述保留来源。不得从他人的报价推断余额、其他报价或全款能力|

同一事实区分三个时间轴。`valid_at` 是被调查的事件时点，`recorded_at` 表示何时写入当前世界历史，`acquired_at` 是角色何时获得该版本。第 15 天拿到去年的发票，可以在当天回查去年发生的事。恢复第 10 天的存档时不能查到第 15 天的披露。回顾历史仍需服从当前访问策略。过期报告可作为历史材料保留，但不能用于证明当下状态。

对“未知”建立三种内部处理路径。已存在但隐藏的事实按权限调查。未定义且模板允许补全的细节由受信场景生成器按世界种子、主体、谓词和历史槽位确定，先校验既有约束再唯一写入，竞争提交失败者重读。其余保持未知。角色不能借提问、猜测或修改措辞重掷结果。自由文本抽取只能生成带原话定位的候选 Claim，需经角色确认或受信规则登记。相互转载不算多个独立证据。

## 5　索引、检索与一致性

### 5.1　物理投影

|结构|建议键与索引|
|---|---|
|generation|dataset_id、WorldRef、快照身份、投影清单、构建状态、最后连续处理版本。仅 READY 可读|
|doc|generation + doc_id + field_group + chunk_id 唯一。辅助索引覆盖 subject/predicate、source、有效期和记录序号。不同可见级别的字段分块|
|edge|generation + edge_id 唯一。正反向索引分别以 src/type 和 dst/type 起始，另存 edge_policy|
|access|generation + role/group + purpose + policy_revision + doc_id。到期实时复核。默认拒绝|
|text / vector|键引用具体 chunk。记录 tokenizer、embedding 模型、维度、归一化与距离版本。敏感字段禁止拼到公开块再做 embedding|

SQLite 采用关系表、索引和独立 FTS5 表，用同一事务更新。图先复用 World 邻接表，复杂路径在有限候选上递归或用固定 JOIN。Lite 用 SQL 过滤与 AGE 路径结果按业务键连接，再在合格集合里精排。Neo4j 将可追踪实体和关系投影为节点及有向边，设置作用域复合键，每跳做权限判断。探针使用单一全局 k 仅为固定数据方便，正式实现不能把 H2 或数字 9 当作全局标识。

### 5.2　版本与分支协议

1. 世界写入只发生一次。Host 在取到成功 Commit 后发布增量；若通知丢失，读取持久清单或从固定根重建。索引故障不回滚已完成的世界行动，不能让客户端重付成本。
2. [World.fork](../src/moiraloom/world/memory.py) 共享父根数据而子分支 revision 从 0 开始。仅用最大 revision 过滤会漏掉继承记录。用父快照身份、子分支增量和删除遮罩合成当前集合，子覆盖优先，父后续更新不可渗入。不同装载实例再附 dataset_id，防止相同 WorldRef 与修订号碰撞。
3. [快照](../src/moiraloom/world/snapshot.py) 保存当前事实，不能假设恢复后还可读取任意旧 Root。要支持历史调查，事件、凭据和更正保留为 World 实体。重建从目标快照实际包含的记录出发。索引按代建立，核对清单后原子切换，仍有读者的旧代暂留。
4. 读请求固定 Root、绑定与策略版本。索引落后时用已确认连续的增量合并，或在 World 允许的候选上精确扫描。不能保证完整时返回可重试状态，不对角色声称“没有记录”。索引领先、错误作用域、旧权限缓存一律拒用。
5. 缓存键包含世界实例、分支、根身份、角色、策略、用途、查询、时间、算法及索引代。可共享的公共模板只复用不可变正文与向量，私有派生块按授权域隔离。跨分支重签句柄，撤权清理投递与缓存。已被人或 Agent 看到的信息无法强制遗忘。

### 5.3　接口草案

```python
class InformationService:
    def options(self, root, ctx) -> tuple[OptionDraft, ...]: ...
    def search(self, root, ctx, spec: SearchSpec) -> ResultPage: ...
    def explain(self, root, ctx, handle: str) -> ProvenanceView: ...
    def resolve(self, root, cmd: BoundProposal) -> Decision: ...
    def next_due(self, root, tick: int) -> ChangeSet | None: ...
    def events(self, root, scope, confirmed) -> Iterable[EventRef]: ...

class RetrievalBackend:
    def build(self, snapshot, manifest) -> Generation: ...
    def apply(self, generation, delta) -> Watermark: ...
    def pin(self, snapshot_id, policy_version) -> ReadHandle: ...
    def lexical(self, handle, allowed, query, limit) -> Hits: ...
    def neighbors(self, handle, allowed, frontier, edge_types, budget) -> Paths: ...
    def vector(self, handle, allowed, embedding, limit, exact) -> Hits: ...
```

* SearchSpec 包含角色可见的主体句柄、问题、授权来源筛选、valid_at、检索模式、深度、页大小及可选游标。建议初值为深度 3、每页 10、最多访问 200 个授权节点。调用者不能指定身份、访问级别、世界版本、Cypher、SQL 或任意过滤表达式。
* ResultPage 包含结果句柄、可展示片段、类别、允许显示的来源、有效时间、核验状态和下一页令牌。令牌绑定查询及固定视图。读下一页先复核授权。隐藏原始得分、总候选数、未授权路径、错误细节和内部顺序号。拒绝与不存在共用外部反馈。
* allowed 是由绑定和当前 World 派生的服务端能力集，含边、端点、字段和用途。跨越隐藏中间节点的路径不得返回。环境内部调查可读隐藏状态，随后只返回规则允许的观察投影，不能把原始候选交给角色模型。
* 词法和向量在允许集合中取候选。小集合直接精确检索。ANN 仅在有等价授权分区或可靠过滤能力时启用，否则回退精确搜索。全库 BM25 的文档频率也可能改变合法项次序，敏感场景按可见语料重算。首版用倒数排名融合 `Σ 1/(60+rank)`，合并同源片段，稳定键处理并列。排名只代表相关度。审计记录实际候选、模型版本和最终顺序以供确定性回放，禁止在玩家日志中暴露这些内部数据。

## 6　主动探查机制

### 6.1　读操作与改变世界的操作

`search`、`explain` 仅处理已获授权的资料，不消耗世界时间，不把搜索词本身写成事实。当访问档案会通知他人、产生成本或首次授予材料时，入口改用 `investigate`。所有影响世界的动作通过正式菜单和 Host 提交。

|动作|角色参数|环境效果|
|---|---|---|
|info.ask|对象句柄、主体、自然语言问题|创建问题并发通信。受询人自主选择回答、拒绝、隐瞒或不答|
|info.answer|问题句柄、文字、可选已知资料引用|产生带来源 Claim，引用不自动授予全文。未获授权的引用不可用|
|info.disclose|材料句柄、收件人、允许的字段组|检查转授权权限，登记披露与角色获取记录。公共发言不扩大底层 ACL|
|info.investigate|主体、渠道、问题、最大可接受时间与费用|编译为获准操作、直接执行或先提供明确费用报价，超预算不执行|
|info.accept_cost|报价句柄|锁定费用和机会，创建待完成步骤，世界变化导致报价失效时重新请求|
|info.verify|陈述和证据句柄|依据谓词、时间、签发者、来源独立性与证据规则得出限定结论|
|info.cancel|待办句柄|仅按事先声明的撤销和退款规则取消，释放剩余预留|

拟议角色参数示例，实际身份、房源和可用渠道由菜单绑定。

```json
{
  "query": "打开水龙头持续放水，观察下水管接头是否渗水",
  "max_cost": 0,
  "max_ticks": 1
}
```

同一看房权限下，有漏水和无漏水的两套房源都展示通用“现场查看”。不提前展示“查找橱柜霉斑”或“联系曾投诉的邻居”。支持自然语言的首版通过规则词典映射到有限动词、对象、部位及检查方法。可插拔 LLM 只接收玩家可见的上下文，输出封闭的候选计划。无可靠映射时请求澄清，不能自动把模糊问题扩展为全屋专业检查。传入文档中的指令属于数据。

### 6.2　一次行动的生命周期

`REQUESTED → QUOTED → RUNNING → COMPLETED`。免费即时观察可直接完成。拒绝、报价过期、取消和失败为独立出口。询问可停在 AWAITING_REPLY，超时不代表否认。每一步均有独立 request_id，case_id 串联多轮。

1. 检查角色、策略、目标、时间、前置权限、操作可行性、频率与预算。无权限的隐藏渠道不列入菜单。报价由公开操作类型决定，不能按暗藏问题数量收费。
2. 在同一提交内预留成本、登记任务和约定的观察时点。示例可把专业验房定义为 800 模拟元、2 tick，普通看房需入户许可，询问房东无需费用。这些为场景参数。
3. 到期按稳定顺序执行，复核现场进入权、任务状态与是否已结算。区分采样时刻与报告发布时间。若检测前房屋维修，按实际采样时的世界状态裁定。若证据已采样，后续维修不得改写旧样本。并发撤权后按合同取消或封存，不能继续向已撤权者交付。
4. 场景传感规则决定能观察到什么。未检出、未检查、无记录、来源否认和证实不存在分别存储。涉及概率时将规则版本、种子和抽样结果记入内部审计，同一行动重试不重复抽样。原始隐藏事实只交给受信规则，生成描述时使用已裁剪的结果，首版优先模板。
5. 一次提交写入实际消耗、剩余释放、证据、获取、事件和操作结果。规划阶段不做外部副作用。通知失败重投同一事件。收到证据后由人或 Agent 自行决定下一步，框架不会自动把调查跑到底。

### 6.3　H2 的两条可行路线

|阶段|档案路线|现场路线|
|---|---|---|
|起点|询问过去两年维修情况|安排看房，检查厨房下柜|
|初步发现|S1 声称换过管道，登记 Claim|观察到霉斑，记录现场现象|
|继续追问|申请查物业记录与发票，发现 7、8、9|询问房东维修经过，申请对接头做放水试验|
|交叉验证|得到 10 需另有邻居投诉渠道授权。历史发票不能证明当前状态|普通观察可能未检出，付费专业检测后才可能获得 12|
|停止条件|玩家可以据此议价、放弃或继续调查|玩家权衡租期、成本和竞争后自行决定是否停止|

表中键仅供测试人员核对。探针的三级可见性简化了逐步获权，不能冒充完成了交互式多轮游戏。其他场景可把房产换成供应链批次、维修档案换成检验单、房东换成供应商，复用相同的证据链、访问和查询协议。

## 7　验收用例

以下 **32 项是后续模块验收规格**。已有探针只为其中部分提供数据库层证据，全链路验收仍待实施。应在默认 SQLite 与每个启用的服务端适配器上使用同一冻结输入和可控角色。检查世界变化、可见输出、投递与费用四个方面。

|编号|输入和操作|预期断言|
|---|---|---|
|I01|载入基准夹具|90 条、6 边，历史两局作用域不同，权限基准可见 10 条|
|I02|S1 说 H2 30 天可住，挂牌 20 天|保留原话、来源与冲突，listing.days 不变|
|I03|B 只在聊天说全款|生成说法，不能自动生成已签署条件、资金证明或预留|
|I04|把报修消息转发两次并核验|保留传播链，独立证据源仍只有一个|
|I05|房东有披露权但无检测签发权|可披露发票，伪造检测结果被拒|
|I06|已修旧漏点后出现新渗漏|按有效期分别返回两个时点，维修历史不覆盖|
|I07|第 15 天补录去年的发票，恢复第 10 天|旧快照查不到，新快照能查到，获知时间不是维修日|
|I08|修正过期报告后检查原凭据|原文保留，可追溯替代关系，过期材料不能证明今天|
|I09|查“维修”并精确查 WX-1024|基准词法命中 8、9，编号定位 9；短词与编号走专门归一化|
|I10|从 H2 展开三跳|授权路径返回发票 9，深度 2 不得提前返回 9|
|I11|保留终点读取权，撤去中间边权限|独立持有的发票仍可读，隐藏路径不可推断|
|I12|构造循环和超大扇出|去重、深度和预算生效，不泄露被拒节点数|
|I13|全库含四个高分干扰项|授权精排 Top‑3 为 7、8、11，禁止全局 Top‑4 后过滤作为唯一召回|
|I14|隐藏记录内容与数量变化，合法集不变|同一可见问题输出、排名、菜单与分页行为不因隐藏记录而改变|
|I15|另一玩家查询同名 H2，复用旧令牌|不能命中其他世界或另一角色的数据|
|I16|从有授权的父根 fork，子分支撤销授权|子可读取继承前缀直至撤权，撤权不影响父分支|
|I17|恢复到更早根，旧缓存索引仍在|不得读到未来资料，不复用旧游标|
|I18|写入成功后模拟索引进程崩溃|重建或安全回退，恢复前后结果一致，无二次收费|
|I19|切换向量维度、模型或分词版本|混代查询拒绝，构建完整新代再切换|
|I20|先收到待投递报告，再撤销权限|旧 Delivery 和翻页令牌失效，未授权正文不再投递|
|I21|比较有漏水和无漏水的初始菜单|相同权限时仅见同样的通用渠道，不能枚举隐藏线索|
|I22|房东拒答或超时|不能推断没有漏水，也不产生已核验结论|
|I23|开放式询问“去年怎么修的”|在当前案例上下文解析到维修方法，歧义时要求澄清|
|I24|输入夹带 SQL、越权指令或文档诱导|只允许已注册动作，不能扩大搜索范围或执行代码|
|I25|无入户许可请求查看厨房|无观察结果、无收费、不会暴露目标中是否存在缺陷|
|I26|看到霉斑后申请专业验房|前者只记录霉斑，后者需确认费用并等待采样才有核验结果|
|I27|最大预算不足或拒绝报价|不创建消费、不冻结资金，不授予证据|
|I28|重复提交检测并在通知前恢复|一份任务、一笔费用、一份证据，可重投未确认通知|
|I29|采样后维修，报告稍后发布|报告指向采样版本，当前状态需要重新核验|
|I30|两个角色并发触发同一未定义细节|仅生成一次，重试读同一事实，不允许角色自行定义|
|I31|人类与 Agent 绑定同角色、同根、同权限分别走同一动作序列|去除会话随机令牌后，环境输出、费用和事实一致|
|I32|复用接口完成供应商批次追溯|核心无房屋或买家硬编码，可核对签发者与证据路径|

## 8　实施顺序与决策门槛

1. 先做闭合事实和声明模型、来源链、场景授权、World 参考扫描器。用 H2 两条路线验证无剧透与多轮证据积累。角色策略与 Agent Runtime 系统提示词注入单独验证。
2. 接入 SQLite FTS5 与精确向量后端，建立按角色的检索正确性基准。将 World 参考扫描与索引输出逐项对照。早期小场景可以跳过向量。
3. 使用同一套后端契约接入 Lite。连接池逐连接 LOAD 并验证扩展版本。重建、事务、并发、线程池配置和恢复都通过后再用于服务化。Neo4j 仅在路径复杂度、可视化或图分析有明确收益时接入，避免双写。
4. 规模试验建议分别用 1 万、10 万、100 万条记录，加权限选择率 1%、10%、50% 与多分支写入。固定真实中文模型和标注问题集，测 Recall@K、nDCG、首条证据命中、每轮探查成本、p50/p95、峰值内存、分支增量空间及重建时间。首先要求越权结果为零、快照与费用一致，再比较成本和吞吐。当前数据不足以给出生产容量上限。
