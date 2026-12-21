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
