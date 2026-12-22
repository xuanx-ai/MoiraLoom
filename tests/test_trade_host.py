"""Exercise the same command and event boundary used by the live driver."""

import asyncio
import json

import pytest

from examples.one_house.audit import TradeReplay
from examples.one_house.live import RecordedHost, named_choice, prompt
from moiraloom.contracts.codec import plain
from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError
from moiraloom.host import WorldManager
from scenarios.real_estate.market import ROLES, TRADE_MARKET
from scenarios.real_estate.mock import MockPlugin


class Trace:
    def log(self, event, **row):
        assert event == "commit"
        self.replay.apply(row)


class CheckedHost(RecordedHost):
    def _commit(self, seat, rid):
        req = seat.pending
        self.j.replay.check(
            seat.binding.scope.role_id,
            {
                "facts": plain(req.view.facts),
                "messages": [plain(o.data) for o in req.observations],
            },
        )
        return super()._commit(seat, rid)


def test_mock_delivery_and_replay():
    async def play():
        trace = Trace()
        h = CheckedHost(trace)
        k = h.create(TRADE_MARKET, "p", "M1")
        app = h._get(k, "p").instance
        replay = trace.replay = TradeReplay(TRADE_MARKET.build(app.world.ref))
        async with h.agents(
            k, "p", MockPlugin(), {r: r for r in ROLES if r != "M1"}
        ) as run:
            request = plain(h.request(k, "p"))
            raw = named_choice(
                json.dumps({"action": "dm:S4", "text": "同意成交"}), request
            )
            h.respond(k, "p", app.codec.decode(raw))
            assert not app.world.head().members("by", "tx.agreement")
            await run()
            root = app.world.head()
            assert root.members("in", "H5", "tx.locks") and root.relation("title5")
            for a in (app, replay.app):
                a.commitments.advance(a.world, 30)
            await run()
            root = app.world.head()
            assert root.members("pair", "owns", "B", "H5")
            assert root.component("cash.S4", "tx.balance").data["total"] == 850000
            assert replay.world.export(root.version) == app.world.export(root.version)
            assert not h.request(k, "p").view.facts["agreements"]

    asyncio.run(play())


def test_live_choice_revocation_and_timeout():
    host = WorldManager()
    key = host.create(TRADE_MARKET, "p", "B")
    seat = host._get(key, "p")
    req = plain(host.request(key, "p"))
    assert "tx.propose:H5" in prompt(req, None, 1)
    fields = {
        "action": "tx.propose:H5",
        "amount": 850000,
        "unit": "CNY",
        "payment_mode": "cash",
        "expires": 4,
        "delivery_by": 31,
    }
    with pytest.raises(ValueError):
        named_choice(json.dumps(dict(fields, role="S4")), req)
    decision = seat.instance.codec.decode(named_choice(json.dumps(fields), req))
    host.respond(key, "p", decision)
    visible = host.request(key, "p")
    assert visible.observations and visible.view.facts["agreements"]
    seat.instance.commitments.allowed = lambda root, role: False
    denied = host.request(key, "p")
    assert not denied.observations and not denied.view.facts["agreements"]
    with pytest.raises(PermissionError):
        host.respond(key, "p", Decision(visible.request_id, visible.view.token, "wait"))
    before = seat.instance.world.head()
    with pytest.raises(DecisionError, match="TIMEOUT"):
        asyncio.run(
            seat.registry.invoke(seat.binding, denied.request_id, None, timeout=0)
        )
    assert before is seat.instance.world.head()


@pytest.mark.parametrize(
    "role,amount,deadline,code",
    [
        ("A", 860000, 31, "INSUFFICIENT_FUNDS"),
        ("B", 840000, 25, "DELIVERY_WINDOW_INVALID"),
        ("B", 840000, 30, "DELIVERY_WINDOW_INVALID"),
        ("B", 840000, 31, "RECORDED"),
    ],
)
def test_live_preflight(role, amount, deadline, code):
    from scenarios.real_estate.investigation import CHECKED_MARKET

    h = WorldManager()
    key = h.create(CHECKED_MARKET, "p", role)
    app = h._get(key, "p").instance
    before = app.world.head()
    req = plain(h.request(key, "p"))
    facts = req["view"]["facts"]
    home = next(x for x in facts["homes"] if x["id"] == "H5")
    assert home["earliest_delivery_day"] == 30 and "days" not in home
    assert facts["current_day"] == 0

    def offer(req, price, day):
        raw = named_choice(
            json.dumps(
                {
                    "action": "tx.propose:H5",
                    "amount": price,
                    "unit": "CNY",
                    "payment_mode": "cash",
                    "expires": 3,
                    "delivery_by": day,
                }
            ),
            req,
        )
        return h.respond(key, "p", app.codec.decode(raw))

    receipt = offer(req, amount, deadline)
    assert receipt.code == code
    if code != "RECORDED":
        assert app.world.head() is before
        if role == "A":
            assert receipt.detail == {
                "available": 400000,
                "required": 860000,
                "shortfall": 460000,
            }
        else:
            assert receipt.detail == {
                "earliest_delivery_day": 30,
                "deadline_exclusive": deadline,
            }
        assert offer(plain(h.request(key, "p")), 390000, 31).code == "RECORDED"
