"""Run with python -m examples.one_house from the repository root."""

import argparse
import asyncio

from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError
from moiraloom.host import WorldManager
from scenarios.real_estate import CHAT_MARKET, MARKET, ROLES
from scenarios.real_estate.mock import MockPlugin


def show(request, rooms=None):
    facts = request.view.facts
    print(facts["context"])
    print(facts["news"])
    for obs in request.observations:
        body = obs.data
        if obs.schema == "comm.invite.v1":
            print("邀请", body["inviter"], body["title"])
        else:
            room = (rooms or {}).get(body["conversation"], "会话")
            print(f"[{obs.source.kind}] {room} · {body['speaker']}：{body['text']}")
    for h in facts["homes"]:
        marker = "（我的房源）" if h["mine"] else ""
        print(
            f"{h['id']} {h['district']} {h['price'] / 10000:g}万 "
            f"{h['area']}㎡ 通勤{h['commute']}分钟 {h['finish']} "
            f"预计{h['days']}天可入住{marker}"
        )
    for offer in facts["offers"]:
        print(f"{offer['buyer']} 对 {offer['home']} 报价 {offer['amount']} 元")


def choose(request, index, amount):
    if not 1 <= index <= len(request.options):
        raise ValueError
    return Decision(
        request.request_id,
        request.view.token,
        "choose",
        request.options[index - 1].id,
        {"amount": amount},
    )


def demo():
    host = WorldManager()
    first = host.create(MARKET, "alice", "A")
    second = host.create(MARKET, "bob", "A")
    request = host.request(first, "alice")
    show(request)
    reply = host.respond(first, "alice", choose(request, 1, 890000))
    host.pause(first, "alice")
    host.resume(first, "alice")
    print("甲对 H1 报价 89 万，回执", reply.code)
    for name, key, user in (("甲", first, "alice"), ("乙", second, "bob")):
        print(
            name,
            "的独立市场，可见正式报价数",
            len(host.request(key, user).view.facts["offers"]),
        )
        host.close(key, user)


async def market(role, scripted):
    host = WorldManager()
    key = host.create(CHAT_MARKET, "local", role)
    profiles = {r: r for r in ROLES if r != role}
    print(f"玩家 {role} · Mock Agent {len(profiles)} 名 · 金额单位为元，退出后不保存")
    try:
        while True:
            async with host.agents(key, "local", MockPlugin(), profiles) as run_round:
                while True:
                    request = host.request(key, "local")
                    conversations = host.conversations(key, "local")
                    show(request, conversations)
                    if not scripted:
                        print(
                            "历史",
                            "  ".join(
                                f"h {i} {title}"
                                for i, title in enumerate(conversations.values(), 1)
                            ),
                        )
                    for i, option in enumerate(request.options, 1):
                        if not scripted:
                            print(i, option.label)
                    raw = (
                        next(scripted)
                        if scripted
                        else input(
                            "编号 [金额或正文] / h 会话序号 / w 等待 / p 暂停 / q 退出 > "
                        ).strip()
                    )
                    if raw == "q":
                        return
                    if raw == "p":
                        break
                    try:
                        if raw.startswith("h "):
                            pos = int(raw[2:]) - 1
                            rooms = list(host.conversations(key, "local"))
                            if not 0 <= pos < len(rooms):
                                raise ValueError
                            cursor = None
                            while True:
                                page = host.history(key, "local", rooms[pos], cursor)
                                for msg in page.items:
                                    print(msg["speaker"], msg["text"], msg["id"][:8])
                                cursor = page.next_cursor
                                if not cursor:
                                    break
                            continue
                        if raw.startswith("ask "):
                            raw = "dm M1 " + raw[4:]
                        if raw.startswith("dm "):
                            _, recipient, text = raw.split(" ", 2)
                            idx = next(
                                (
                                    i
                                    for i, o in enumerate(request.options, 1)
                                    if o.kind == "send_message"
                                    and o.label == "私信 " + recipient
                                ),
                                None,
                            )
                            if idx is None:
                                raise ValueError
                            raw = f"{idx} {text}"
                        if raw == "w":
                            decision = Decision(
                                request.request_id, request.view.token, "wait"
                            )
                        else:
                            decision = parse_action(request, raw)
                        reply = host.respond(key, "local", decision)
                    except (DecisionError, ValueError):
                        print("请输入操作编号及对应的金额或文本，无参数操作只需编号。")
                        continue
                    print("玩家操作", raw, reply.code)
                    await run_round()
                    print("Mock 角色已依次行动，以下仅显示玩家可见信息。")
            host.pause(key, "local")
            input("已暂停，回车恢复市场并新建 Agent 会话。")
            host.resume(key, "local")
    except EOFError:
        pass
    finally:
        host.close(key, "local")


def parse_action(request, raw):
    first, _, value = raw.partition(" ")
    index = int(first)
    if not 1 <= index <= len(request.options):
        raise ValueError
    option = request.options[index - 1]
    if option.args_schema == "money.v1":
        return choose(request, index, int(value))
    if option.args_schema == "comm.empty.v1":
        if value:
            raise ValueError
        args = {}
    else:
        args = {"title" if option.args_schema == "comm.title.v1" else "text": value}
    return Decision(request.request_id, request.view.token, "choose", option.id, args)


def main():
    parser = argparse.ArgumentParser(description="One House · 离线市场")
    parser.add_argument("--role", choices=ROLES, default="A")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true")
    mode.add_argument(
        "--mock-demo", action="store_true", help="自动演示买家 A 与八名 Mock 角色"
    )
    mode.add_argument("--chat-demo", action="store_true", help="询价、转述与正式报价")
    mode.add_argument(
        "--broker-demo", action="store_true", help="中介分别联系买家和卖家"
    )
    args = parser.parse_args()
    if args.demo:
        demo()
        return
    try:
        if args.broker_demo:
            asyncio.run(
                market(
                    "M1",
                    iter(
                        [
                            "dm A 您最晚什么时候需要入住？",
                            "dm S1 H1 什么时候可以交房？",
                            "q",
                        ]
                    ),
                )
            )
        elif args.chat_demo:
            asyncio.run(
                market("A", iter(["ask H1 有其他人出价吗？", "1 890000", "w", "q"]))
            )
        elif args.mock_demo:
            asyncio.run(market("A", iter(["1 890000", "w", "q"])))
        else:
            asyncio.run(market(args.role, None))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
