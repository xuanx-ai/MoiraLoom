# M3 在线服务与《一套房》验收

对应[在线架构 M3](online-service-architecture.zh-CN.md)。本次范围为单进程、单机 SQLite 和同源浏览器。演示模式使用固定决策，真实执行 Host、观察与通信、存档、队列、计量及调度。演示余额与用量是测试输入，不代表真实费用。未访问付费模型、部署 Droplet 或发放外部邀请。

## 本机启动

从仓库根目录运行，使用项目虚拟环境，前端实测 Node 24。已有依赖和生产包可跳过安装与构建。

```sh
python -m pip install -e ".[web]"
npm --prefix web/one-house ci
npm --prefix web/one-house run build
python -c "from pathlib import Path; Path('.runs').mkdir(exist_ok=True)"
python -m moiraloom_server.web invite .runs/house-demo.db
python -m moiraloom_server.web serve .runs/house-demo.db --demo
```

打开 [本地游戏](http://127.0.0.1:8765)，点“使用邀请码注册”。邀请码只在创建时输出，24 小时内可用一次。给第二位玩家再生成一枚，使用另一个浏览器配置文件。账号支持 3–32 位英文字母、数字、下划线或连字符，不区分大小写，密码 12–128 位。封禁命令为 `python -m moiraloom_server.web disable .runs/house-demo.db --name alice`，立即撤销该账号全部会话。

新建游戏后扮演中介 M1。查看六套房源、联系初始房主、向买家发消息、操作谈判群、回查资料或等待。每轮一次行动。调查页只检索已获资料，交易页只显示 M1 可见的报价与协议，不提供代签。演示中 A、B、S1 发固定消息，另五个角色等待，适合验证消息送达与存档。真实谈判质量需另测。

## 服务与安全边界

- [Web 网关](../src/moiraloom_server/web.py) 与 [M2 Service](../src/moiraloom_server/service.py) 使用同一事件循环。单个应用实例启动一个调度任务。不要对同库再启动 worker 或多个 Uvicorn 进程。演示和真实模型各用独立数据库，避免历史任务被不同模型继续执行。
- 真实模式去掉 `--demo`，使用 `--origin https://你的域名 --config 配置文件路径`，按 [M2 配置说明](m2-acceptance.zh-CN.md) 设置 pricing、limits、MODEL_ENDPOINT、MODEL_NAME、MODEL_KEY_FILE。CLI 仅监听 127.0.0.1，适用于宿主同机代理；容器网络、证书、外网限流和备份归 M4。反代应保留 Host、Origin，关闭 SSE 缓冲。当前 CLI 不信任转发头，同机代理后的来源限额由所有用户共享，部署前要在受信任网关落实按客户端来源限流。
- [账号存储](../src/moiraloom_server/auth.py) 在短事务中兑换邀请、建号及签发随机会话，数据库仅持邀请和会话摘要。密码按 [OWASP 密码存储建议](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) 使用 Argon2id（19 MiB、2 次、并行度 1），单进程每次只运行一个密码计算，在线程中执行。按账号及来源分别限制 5 分钟内 8 次连续失败和 40 次尝试。
- Cookie 为 HttpOnly、SameSite=Lax，HTTPS 时启用 Secure。空闲 24 小时、绝对 7 天过期，SSE 心跳不续期。登录轮换会话，写操作校验 Origin，已登录写操作另校验 X-CSRF-Token。参见 [会话管理](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) 和 [CSRF 防护](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)。
- REST 前缀为 `/api/v1`。GET /sessions/current 恢复用户名、CSRF 和演示标识。POST /games 发送空 JSON。创建、行动和状态变更须传 Idempotency-Key。/actions 传 expected_seq、request_id、view_token，选择菜单时再带 action_id、args；省略后两项表示等待。/pause、/resume、/archive 传 expected_seq、generation。回执和当前进度可以按 /games/{g}/commands/{id} 查询。玩家视图与历史由 Host 按账号和游戏重新投影，非 READY 不下发菜单。角色由场景固定，不能由请求体指定。
- /events 每账号最多三条连接，按持久事件 ID 排序，同一步可有多个状态变化。首次用视图的 after，重连优先 Last-Event-ID。只发送 seq 和 kind，10 秒心跳，游标不存在或积压达 100 条时通知 resync。浏览器重新获取授权视图。退出或封禁后发送 revoked 并终止。进度流不包含私信、凭证或模型文本。

## 验收证据

| 环境与操作 | 结果 |
|---|---|
| Windows，Python 3.10.11，`python -m pytest -q` | 336 通过，61.80 秒。2 条依赖弃用警告，来自 OpenTelemetry 与 Starlette TestClient |
| WSL Ubuntu 24.04，Python 3.11.15，构建 wheel，安装到独立 Linux 环境，离开源码树执行 M1–M3 测试 | 52 通过，28.12 秒，1 条 TestClient 弃用警告，uv pip check 通过 |
| Vue 3、TypeScript、Vite，`npm --prefix web/one-house run build` | 类型检查与生产构建通过 |
| Windows Chrome 159，Playwright 两个隔离上下文及一个旧标签页，1320×900 与 390×900 | 注册、分别建局、跨账号拒绝、消息收发、旧页冲突、暂停恢复、关闭重开、调查交易页、封禁和退出通过 |
| 独立 HTTP 流客户端 | 首次收到 CREATED，按 Last-Event-ID 重连不重复，越界游标收到 resync，消息标记未进入事件流 |
| 单用户完整日历，TestClient 对每一轮提交等待，直到调度器返回 READY 或 FINISHED | 第 0、1、2、3、4、5、6、7、8、10、15、20、25、30 日共 14 轮，14 次玩家行动和 112 次角色步骤。关闭应用后从同库重开，FINISHED，seq=126，第 30 日，无菜单 |

[API 测试](../tests/test_m3.py) 可用 `python -m pytest tests/test_m3.py -q` 重跑。[浏览器联测](../tools/probe_web.py) 使用临时数据库和随机回环端口；安装 `.[web,browser]` 后运行 `python tools/probe_web.py`。可设置 CHROME_PATH，或通过 Playwright 安装 Chromium。截图输出到 .runs/m3/，数据库与服务在退出时清理。

| 架构用例 | 观察 |
|---|---|
| O01 | 两个线程用同一枚邀请码注册不同账号，返回 200 和 403，库内一个账号 |
| O02 | 另一个账号无法读取游戏、视图、会话、历史、调查、命令或事件，也无法提交行动。把会话句柄移到另一个世界同样失败 |
| O04 | 同键同载荷并发只前进一次，异载荷返回 409。浏览器旧页被拒后新页仍可行动。修复了旧页原先会驱逐有效菜单的问题 |
| O05 的 Web 范围 | 暂停恢复后原菜单无效，封禁后已有流断开、后续读取返回 401。未扩展场景内动态角色转授权 |
| O11 | 玩家离线时只完成已受理轮次，重新打开仍停在下一次玩家决策点。流重连与游标失效单独通过 HTTP 验证 |

这些结果不覆盖公网 TLS、异机恢复、目标机容量、真实 Agent 成本及网络故障下的模型表现。移动端检查采用桌面 Chrome 窄视口，未在真机执行。
