# Architecture / 架构设计

Design notes only. No stable SDK has been defined.  
以下为设计约定，尚未定义稳定的 SDK。

1. **View / 角色视图** — The runtime filters world facts and message recipients before a controller sees them.  
   运行时先按角色权限和消息接收范围过滤信息。角色的信念与世界事实分开保存。
2. **Proposal / 行动提案** — A session binds the actor. Each proposal carries an action ID and an expected world version.  
   会话绑定角色身份。提案携带行动 ID 和预期世界版本，控制器不能直接写入世界。
3. **Validation / 校验** — The runtime checks order, duplicates and versions. Scenario code checks domain rules.  
   运行时处理时序、幂等和版本冲突。场景负责预算、底价和报价有效性等业务规则。
4. **Commit / 提交** — Only the runtime commits a complete state transition and its events.  
   只有运行时能原子提交状态变化和事件。失败时不留下部分结算结果。

## Extension policy / 扩展原则

Keep interfaces internal until a second scenario demonstrates reuse. Evaluate replay with recorded decisions before adding branches.  
先用第二个场景验证接口的复用性，再考虑公开 SDK。先验证记录决策可以重放，再实现世界分支。
