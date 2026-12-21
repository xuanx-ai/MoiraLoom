# Information 首版实现与验收

[原设计与用例编号](information-architecture.zh-CN.md) · [核心代码](../src/moiraloom/information/) · [测试](../tests/test_information.py) · [房产规则](../scenarios/real_estate/investigation.py) · [可运行示例](../examples/one_house/investigate.py)

## 复现

在仓库根目录，使用安装了 dev 依赖的 Python 3.10+ 环境，需 SQLite FTS5 和 agent-runtime Mock 插件。I01、I13 还使用[调研探针的夹具生成器](research/information_probe.py)和已入库的两局历史 JSON，测试写入 pytest 临时目录，无需启动 Docker。

```powershell
.venv/Scripts/python -X utf8 -m examples.one_house.investigate
.venv/Scripts/python -m pytest -q tests/test_information.py
.venv/Scripts/python -m pytest -q
```

## 运行结果

Windows 本机执行 32 个编号用例与附加测试，Information 共 72 个 pytest 测试实例通过，包含 bucket 与 map 两个 World 后端。全仓 275 项通过，耗时 36.45 秒。改动文件 Ruff 检查通过。

示例使用单独的 `INFORMATION_MARKET`，不改变旧版 MARKET、OPEN_MARKET 或 TRADE_MARKET。H2 的漏水经历和相应凭据为本次测试设定，不能据此推断历史两局确有维修。买家 A 使用脚本控制的人类席位，房东 S1 使用 Mock 传输与固定回答，未调用 DeepSeek。

1. A 询问现在是否漏水。S1 回复维修后应该不漏，结构化值为 no。私聊与角色陈述在同一提交保存。
2. A 逐次查询物业报修、维修方法和发票，获得三项材料，再现场查看橱柜，发现霉斑。此时没有当前渗漏的检测结论。
3. A 接受 800 元检测报价，冻结费用并记录采样。场景驱动交易时钟推进 2 tick，确认仍允许交付后结算，余额从 400000 降到 399200。
4. 验证动作比较同一主体与谓词的结构化值。报告值为 yes，结论 contradicted。回查得到 1 条陈述、5 条证据和 1 条结论。explain 从结论回溯到 S1 与检测机构。结论不判断房东是否故意欺骗。

## 接入方式

* 构建时将 InformationService 的组件、关系、约束与菜单 schema 加入既有 Catalog 和 Codec。场景定义主体、联系人、问答字段、可用渠道、意图词典、许可、证据来源和成本。可选 generate 回调只接受受信环境调用。未提供时不生成缺失信息。
* `WorldManager.search(key, principal, SearchSpec(...))` 与 `explain(key, principal, handle)` 是只读接口。结果提供授权片段、来源、类型与有效时间。句柄和游标绑定具体快照对象、角色绑定、策略和投影版本。新会话或世界提交后重新查询。接口使用已有 Host 的身份认证边界，不能向角色开放原始 World。
* 人类和 Agent 共用选项。`info.search` 通过正式决策回查，结果作为下一轮通知投递，因此会记录行动。`ask / answer / decline` 用于询问，`investigate / accept_cost / cancel` 管理探查，`disclose / verify` 管理材料和核验。使用 Registry 绑定目标。普通聊天只作为原话保留，未自动转为结构化事实。
* 授权粒度为一份独立材料。拆分敏感字段后单独授权。转交沿父授权追溯，过期或撤销会阻断派生访问。多个来源指向同一个 item 时检索去重。资料曾被阅读后，撤销不能消除角色已有记忆。
* 场景可设置问答期限，本例 3 tick。检测报价 2 tick 后失效。样本引用在接受时固定，报告到期复核入户许可。未交付前取消或撤权会释放预留。复用 Commitments 的 clock_participants 扩展以聚合预留、截止和余额更新。用同一个 World 提交处理同一时刻的交易及调查，避免余额重复写入。
* 单机路线在固定 Root 上先筛授权，按次创建内存 SQLite FTS5，在可见文档上使用 BM25。向量默认是汉字及相邻字、英文和编号的词频稀疏向量，使用精确平方距离。可注入同一版本的特征函数。混合检索使用倒数排名融合。双向关系扩展最多 3 跳、200 个可见节点，每页最多 10 条。SQLite 故障返回 INDEX_RETRY，不把故障当成空集。

## 测试覆盖

|编号|核对点|
|---|---|
|I01–I05|90 条夹具、原始私聊和挂牌冲突、全款表态、披露去重、禁止无权签发|
|I06–I08|有效区间、存档恢复、取得日期、失效证据与更正关系|
|I09–I14|中文、编号、路径深度、隐藏中间节点、循环与扇出、受限向量排序及隐藏项干扰|
|I15–I20|角色与快照句柄、父子分支、游标、索引异常恢复、版本和撤权|
|I21–I25|防剧透菜单、拒答、词典解析、非法意图、入户许可|
|I26–I30|分阶段探查、预算、预留、取消、重复提交、采样时点、并发补全|
|I31–I32|相同场景下模拟人类与 Mock 输出对照、独立供应链批次检索|
|附加回归|问答超时、Host 待投递撤权、证据冲突与报价过期、检测前撤权、购房和验房共用资金、完整示例|

## 限制

首版仅交付单机路径。openGauss Lite 和 Neo4j 仍处于独立探针阶段。没有持久增量索引、外部文件管理、生成式语义解析、独立仿真内核或真实模型复测。当前场景以主体和角色归组探查，未实现跨角色协作案件。材料与结论用通用 item 编码，授权同时记录取得时间。核验针对受约束的声明值，不能自动证明自然语言全文真实。房产场景只提供固定渠道和示例许可，未将所有潜在调查建模。规模、长期日志增长和多进程竞争有待后续验证。
