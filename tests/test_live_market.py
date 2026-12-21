"""Offline checks for the real-agent command boundary. No model calls."""

import json

import pytest

from examples.one_house.live import decode_choice, prompt
from moiraloom.contracts.codec import plain
from moiraloom.host import WorldManager
from scenarios.real_estate.market import OPEN_MARKET


def request():
    host = WorldManager()
    key = host.create(OPEN_MARKET, "player", "A")
    seat = host._get(key, "player")
    return host, key, seat, plain(host.request(key, "player"))


def test_information_prompt_and_binding():
    from examples.one_house.live import actions, named_choice
    from scenarios.real_estate import INFORMATION_MARKET

    h = WorldManager()
    k = h.create(INFORMATION_MARKET, "p", "A")
    seat = h._get(k, "p")
    request = plain(h.request(k, "p"))
    menu = actions(request)
    label = "H2 现场"
    key = next(
        k
        for k, i in menu.items()
        if k.startswith("info.investigate:")
        and request["options"][i - 1]["label"].startswith(label)
    )
    assert "WX-1024" not in prompt(request, None, 1)
    args = {"action": key, "query": "检查厨房橱柜", "max_cost": 0, "max_ticks": 0}
    with pytest.raises(ValueError):
        named_choice(json.dumps({**args, "actor": "S1"}), request)
    raw = named_choice(json.dumps(args), request)
    assert h.respond(k, "p", seat.instance.codec.decode(raw)).code == "RECORDED"
    req = plain(h.request(k, "p"))
    assert "霉斑" in prompt(req, "RECORDED", 2)
    assert any(o["data"].get("status") == "OBSERVED" for o in req["observations"])


def test_model_selects_only_public_actions():
    host, key, seat, req = request()
    assert "dm:S1" in prompt(req, None, 1)
    assert "计划换房" not in prompt(req, None, 1)
    i = next(i for i, o in enumerate(req["options"], 1) if o["label"] == "私信 S1")
    raw = decode_choice(json.dumps({"i": i, "text": "H1?"}), req)
    reply = host.respond(key, "player", seat.instance.codec.decode(raw))
    assert reply.code == "RECORDED"
    world = seat.instance.world.head()
    assert len(world.members("in", "direct-A-S1", "comm_in")) == 1


def test_model_yuan():
    host, key, seat, req = request()
    d = seat.instance.codec.decode(decode_choice('{"i":1,"amount":925000}', req))
    host.respond(key, "player", d)
    assert host.request(key, "player").view.facts["offers"][0]["amount"] == 925000


@pytest.mark.parametrize(
    "response",
    [
        '{"i":true}',
        '{"i":0,"amount":1}',
        '{"i":-1}',
        '{"i":999}',
        '{"i":1,"amount":false}',
        '{"i":1,"amount":"90万"}',
        '{"i":1,"amount":1,"sender":"S1"}',
        "[]",
        "不是动作",
    ],
)
def test_reject_invalid_decisions(response):
    with pytest.raises(ValueError):
        decode_choice(response, request()[3])


def test_named_message_reaches_the_intended_owner():
    from examples.one_house.live import named_choice

    host, key, seat, req = request()
    raw = named_choice('{"action":"dm:S1","text":"Hello"}', req)
    host.respond(key, "player", seat.instance.codec.decode(raw))
    world = seat.instance.world.head()
    assert world.members("in", "direct-A-S1", "comm_in")
    assert not world.members("in", "direct-A-S2", "comm_in")


@pytest.mark.parametrize(
    "raw",
    [
        '{"action":"dm:B","text":"hello"}',
        '{"action":"offer:H9","amount":890000}',
        '{"action":"dm:S1","i":9,"text":"hello"}',
        '{"action":"reprice:H1","amount":1}',
    ],
)
def test_named_choice_cannot_expand_capabilities(raw):
    from examples.one_house.live import named_choice

    with pytest.raises(ValueError):
        named_choice(raw, request()[3])
