# Real estate / 房地产市场

[案例设计](../../docs/real-estate-market.zh-CN.md) · [运行 One House](../../examples/one_house/)

The MARKET template builds a fresh six-listing world for each player. The host handles ownership of the session and role binding. This package provides starting facts, observation policy, offer recording and repricing.

本场景独立于框架核心。报价只登记意图，不锁定资金，也不改变产权。场景中的买家本人和对应卖家可见报价。租期、传闻和开场陈述为静态信息，基础模板没有时间推进和外部模型。

`CHAT_MARKET` 在原有 `MARKET` 基础上增加 M1 与各角色的私聊、M1 和 A 的 H1 谈判群以及市场公告。房产策略独立决定报价的可见性。通信与报价共用世界版本，每回合只执行一项动作。详见[交互说明](../../examples/one_house/README.md)。


`OPEN_MARKET` 额外开放买卖双方及 M2 的私聊，供[真实多角色实测](../../examples/one_house/LIVE.zh-CN.md)使用。
