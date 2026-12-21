"""Deterministic market plugin. No network, global transcript or World access."""

import json
from dataclasses import dataclass

import agent_runtime as ar

from moiraloom.controllers.runtime import RuntimeBridge


@dataclass
class MarketBot:
    profile: str
    turns: int = 0
    last_receipt: str | None = None

    def decide(self, request):
        self.turns += 1
        view = request["view"]
        facts = view["facts"]
        reply = {
            "v": 1,
            "type": "decision",
            "request_id": request["request_id"],
            "view_token": view["token"],
            "mode": "wait",
        }
        if "agreements" in facts:
            for option in request["options"]:
                kind = option["kind"]
                label = option["label"]
                if (
                    self.profile == "B"
                    and kind == "tx.propose"
                    and label.startswith("H5 ")
                    and not facts["agreements"]
                ):
                    args = {
                        "amount": 850000,
                        "unit": "CNY",
                        "payment_mode": "cash",
                        "expires": 4,
                        "delivery_by": 31,
                    }
                elif (
                    self.profile == "S4"
                    and kind == "tx.consent"
                    and any(
                        a["id"] == label.split()[0]
                        and a["home"] == "H5"
                        and a["amount"] >= 850000
                        for a in facts["agreements"]
                    )
                ):
                    args = {}
                elif (
                    self.profile == "S4"
                    and kind == "tx.submit_proof"
                    and label.endswith(" H5")
                    and facts["tick"] >= 30
                ):
                    args = {"evidence_ref": "keys:H5"}
                else:
                    continue
                reply.update(mode="choose", option_id=option["id"], args=args)
                break
            return reply
        offers = facts["offers"]
        # MarketPolicy emits one option per eligible listing in view order.
        homes = [h for h in facts["homes"] if h["mine"]] or facts["homes"]
        for obs in request["observations"]:
            body = obs["data"]
            if obs["schema"] == "comm.invite.v1":
                action = next(
                    (o for o in request["options"] if o["kind"] == "accept"), None
                )
                if action:
                    reply.update(mode="choose", option_id=action["id"], args={})
                    return reply
            if obs["schema"] not in ("comm.speech.v1", "comm.reply.v1"):
                continue
            speaker = body["speaker"]
            answer = None
            if self.profile == "M1" and speaker == "A":
                answer = "有人说 H1 已出到 93 万，我没有核实。这不是正式报价。"
            elif self.profile == "M1" and speaker == "S1":
                answer = "收到，我会联系买家。"
            elif self.profile == "A" and speaker == "M1":
                answer = "我要在 60 天内入住。能确认 H1 的交房时间吗？"
            elif self.profile == "S1" and speaker == "M1":
                answer = "H1 预计 30 天可入住。价格可以谈，请让买家正式出价。"
            action = next(
                (
                    o
                    for o in request["options"]
                    if o["kind"] == "send_message" and o["label"] == "私信 " + speaker
                ),
                None,
            )
            if action and answer:
                reply.update(
                    mode="choose", option_id=action["id"], args={"text": answer}
                )
                return reply
        financial = [o for o in request["options"] if o["kind"] in ("offer", "reprice")]
        if not financial:
            return reply
        for option, home in zip(financial, homes, strict=True):
            if option["kind"] == "offer" and not offers:
                # Both buyers prefer H1 in this fixture.
                rate = 89 if self.profile == "A" else 85
                amount = home["price"] * rate // 100
            elif option["kind"] == "reprice":
                best = max(
                    (o["amount"] for o in offers if o["home"] == home["id"]), default=0
                )
                if not best or home["price"] <= best + 10000:
                    continue
                amount = (home["price"] + best) // 2
            else:
                continue
            reply.update(mode="choose", option_id=option["id"], args={"amount": amount})
            break
        return reply


class MockRuntime(RuntimeBridge):
    """Translate the official mock's ACK into a deterministic market decision."""

    def __init__(self):
        super().__init__(ar.RuntimeSpec(plugin_id="mock-runtime"))
        self.sessions = {}

    async def open_session(self, session_id, profile):
        await super().open_session(session_id, profile)
        self.sessions[session_id] = MarketBot(profile)

    async def send_turn(self, session_id, request_id, data):
        ack = await super().send_turn(session_id, request_id, data)
        if ack != b"ACK:" + data:
            raise ValueError("invalid mock echo")
        bot = self.sessions[session_id]
        *feedback, request = map(json.loads, ack[4:].splitlines())
        if feedback:
            bot.last_receipt = feedback[0]["code"]
        return json.dumps(bot.decide(request)).encode()

    async def close_session(self, session_id):
        self.sessions.pop(session_id, None)
        await super().close_session(session_id)


class MockPlugin:
    async def open_runtime(self):
        return MockRuntime()
