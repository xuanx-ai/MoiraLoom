from dataclasses import replace

import pytest

from moiraloom.contracts.messages import Decision
from moiraloom.host import WorldManager
from scenarios.real_estate import MARKET, ROLES


def action(request, amount=890000):
    return Decision(
        request.request_id,
        request.view.token,
        "choose",
        request.options[0].id,
        {"amount": amount},
    )


def test_independent_markets_and_reconnect():
    host = WorldManager()
    a = host.create(MARKET, "alice", "A")
    b = host.create(MARKET, "bob", "A")
    assert a != b
    first = host.request(a, "alice")
    assert host.request(a, "alice") is first
    assert first.view.facts == host.request(b, "bob").view.facts
    assert not first.view.facts["offers"] and "93万" in first.view.facts["context"]
    assert host.respond(a, "alice", action(first)).status == "accepted"
    stale = host.request(a, "alice")
    host.pause(a, "alice")
    with pytest.raises(RuntimeError, match="PAUSED"):
        host.respond(a, "alice", action(stale))
    assert not host.request(b, "bob").view.facts["offers"]
    host.resume(a, "alice")
    fresh = host.request(a, "alice")
    assert fresh.view.token != stale.view.token
    assert fresh.view.facts["offers"][0]["amount"] == 890000
    with pytest.raises(PermissionError):
        host.respond(a, "alice", action(stale))
    assert host.respond(a, "alice", action(fresh, 0)).status == "rejected"
    assert len(host.request(a, "alice").view.facts["offers"]) == 1


def test_owner_boundary_and_close():
    host = WorldManager()
    a = host.create(MARKET, "alice", "S1")
    b = host.create(MARKET, "alice", "S1")
    first = host.request(a, "alice")
    host.request(b, "alice")
    for op in (host.request, host.pause, host.resume, host.close):
        with pytest.raises(PermissionError):
            op(a, "bob")
    with pytest.raises(PermissionError):
        host.respond(a, "bob", action(first))
    with pytest.raises(PermissionError):
        host.respond(b, "alice", action(first))
    assert len(first.options) == 2
    host.respond(a, "alice", action(first, 1120000))
    assert host.request(a, "alice").view.facts["homes"][0]["price"] == 1120000
    assert host.request(b, "alice").view.facts["homes"][0]["price"] == 1000000
    host.close(a, "alice")
    with pytest.raises(PermissionError):
        host.request(a, "alice")


@pytest.mark.parametrize("role", ROLES)
def test_role_views(role):
    host = WorldManager()
    key = host.create(MARKET, "p", role)
    r = host.request(key, "p")
    assert len(r.view.facts["homes"]) == 6
    assert ("租约" in r.view.facts["context"]) == (role == "A")
    assert len(r.options) == (
        6
        if role in ("A", "B")
        else 2
        if role == "S1"
        else 0
        if role.startswith("M")
        else 1
    )
    assert (
        host.respond(key, "p", Decision(r.request_id, r.view.token, "wait")).status
        == "accepted"
    )


def test_reject_invalid_role_or_template():
    host = WorldManager()
    with pytest.raises(ValueError):
        host.create(MARKET, "p", "unknown")
    with pytest.raises(ValueError):
        host.create(
            replace(MARKET, build=lambda ref: replace(MARKET.build(ref), roles=())),
            "p",
            "A",
        )
