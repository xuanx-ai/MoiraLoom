"""Run from the repository root: python -m examples.one_house.investigate."""

import asyncio
import json

from moiraloom.contracts.messages import Decision
from moiraloom.host import WorldManager
from moiraloom.information import SearchSpec
from scenarios.real_estate import INFORMATION_MARKET
from scenarios.real_estate.mock import MockRuntime


class Seller(MockRuntime):
    """A scripted reply carried by the official mock transport, without World access."""

    async def open_runtime(self):
        return self

    async def send_turn(self, session_id, request_id, data):
        await super().send_turn(session_id, request_id, data)
        request = json.loads(data.splitlines()[-1])
        option = next(
            o
            for o in request["options"]
            if o["kind"] == "info.answer" and o["label"].startswith("H2 ")
        )
        return json.dumps(
            {
                "type": "decision",
                "v": 1,
                "request_id": request["request_id"],
                "view_token": request["view"]["token"],
                "mode": "choose",
                "option_id": option["id"],
                "args": {
                    "text": "我认为修好后就不漏了。",
                    "predicate": "leak",
                    "value": "no",
                },
            }
        ).encode()


async def run():
    host = WorldManager()
    key = host.create(INFORMATION_MARKET, "player", "A")

    def act(kind, prefix="", **args):
        req = host.request(key, "player")
        option = next(
            o
            for o in req.options
            if o.kind == "info." + kind and o.label.startswith(prefix)
        )
        receipt = host.respond(
            key,
            "player",
            Decision(req.request_id, req.view.token, "choose", option.id, args),
        )
        if receipt.code != "RECORDED":
            raise RuntimeError(receipt.code)

    def inspect(channel, query):
        act("investigate", "H2 " + channel, query=query, max_ticks=2, max_cost=800)

    try:
        async with host.agents(key, "player", Seller(), {"S1": "S1"}) as turn:
            act("ask", "H2", text="厨房现在还有漏水吗？")
            await turn()
        inspect("档案", "去年有没有报修？")
        inspect("档案", "当时是怎么修的？")
        inspect("档案", "有维修发票吗？")
        inspect("现场", "查看橱柜底部是否有霉斑")
        inspect("检测", "放水检查接头是否渗漏")
        act("accept_cost", "H2")
        # Only the trusted scenario driver advances time.
        app = host._get(key, "player").instance
        app.commitments.advance(app.world, 2)
        act("verify", "H2")
        page = host.search(key, "player", SearchSpec(subject="H2"))
        verdict = next(h for h in page.hits if h["kind"] == "verdict")
        sources = host.explain(key, "player", verdict["handle"])
        return {
            "items": [(h["kind"], h["source"], h["text"]) for h in page.hits],
            "references": [h["source"] for _, h in sources],
            "available": host.request(key, "player").view.facts["available"],
        }
    finally:
        host.close(key, "player")


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run()), ensure_ascii=False, indent=2))
