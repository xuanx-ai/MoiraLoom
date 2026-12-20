# 通信模块首版验收记录

[架构与用例原文](communication-architecture.zh-CN.md) · [测试源码](../tests/test_communication.py) · [One House 操作说明](../examples/one_house/README.md)

## 复现

在安装了 agent-runtime 0.1.0、pytest 和 immutables 的项目虚拟环境运行。未装 immutables 时 map 组会跳过，不能据此认定两个后端均通过。

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_communication.py -v
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m examples.one_house --chat-demo
.\.venv\Scripts\python.exe -m examples.one_house --broker-demo
.\.venv\Scripts\python.exe -m examples.one_house --role A
```

本机 Python 3.10，24 个编号各在 bucket、map 上运行一次，48 通过，无跳过。全仓 120 通过。CLI 两段演示使用预置玩家输入，另经标准输入验证交互入口、历史、暂停和恢复。每次启动新建独立世界。未调用外部模型。

| 用例 | 复核重点 | bucket | map |
|---|---|---|---|
| C01–C04 | 私聊与报价分离、伪造选项、只读公告和静音历史 | 4/4 | 4/4 |
| C05–C09 | 邀请、加入代次、撤权、旧游标、单人通知过滤 | 5/5 | 5/5 |
| C10–C15 | 幂等、过期、提交失败、超时重投、通知故障、乱序确认 | 6/6 | 6/6 |
| C16–C19 | 人类与 Mock 交接、世界隔离、分支、检查点和缺失进度 | 4/4 | 4/4 |
| C20–C23 | 引用隐藏、文本限制、21 条消息分批、邀请撤销和群管理 | 4/4 | 4/4 |
| C24 | 八个正式 Mock 会话，买家与中介两种玩家视角 | 1/1 | 1/1 |

C01–C23 主要通过可信测试驱动直接操控独立席位，复用真实 World、Registry 和投影器。C24 捕获各个正式 Mock 会话收到的请求并断言内容。买家向中介询价，中介回复未经核实的 93 万。随后买家正式报价 89 万，卖家可看到 A 的 89 万和 B 的 85 万，中介无权读取私人报价。中介视角下 A 只收到入住期限问题，S1 只收到交房时间问题，其余角色没有收到这些私聊。

## 实现和限制

- [领域层](../src/moiraloom/communication/) 注册消息、会话、渠道、邀请、成员和受众边。每次发言与受众一起提交，历史读取检查当前成员代次。公告和普通发言均为 claim，邀请是 record。角色静音保留历史和收件箱，没有额外的系统提醒。notify 钩子只过滤通知，不能代替历史权限。
- [Host](../src/moiraloom/host/manager.py) 使用 conversations、history、checkpoint、restore、delegate_turn，角色权限在下次访问时同步。授权变化轮换旧绑定、待处理消息和句柄。旧控制器已获知的信息无法撤回。角色消费进度与绑定内 Delivery 分离。
- checkpoint 是宿主可信内存对象，包含快照和角色进度。restore 可指定新分支；同一宿主禁止重复打开相同 WorldRef。没有新增磁盘存档服务、数据库或跨进程恰好一次保证。CLI 退出后不自动保存。
- 收件箱按会话分组、会话内按序号投递，不提供跨会话全局时间顺序。每批至多 20 条，历史每页至多 50 条。历史游标随快照变化失效。当前限制每个创建者同时管理 5 个开放群，显示最多 10 个可回复选项，仍受 Codec 总容量限制。原 MARKET 用作无通信基线，交互入口使用 CHAT_MARKET。
- Mock 由公共插件回显请求，场景规则选择动作。消息不触发任意代码或自动工具调用。未验证真实大模型对不可信文本的响应，也未压测大规模群聊。
