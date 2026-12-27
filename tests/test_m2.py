"""M2 acceptance: real SQLite, Host, roles and contracts. No paid requests."""

import asyncio
import json
import os
import subprocess
import sys

import pytest

from moiraloom.contracts.messages import Decision
from moiraloom_server.billing import Pricing
from moiraloom_server.housing import HOUSING
from moiraloom_server.lightweight import ProviderError
from moiraloom_server.service import Service
from moiraloom_server.storage import Conflict

PRICE = Pricing("test", 2, 1, 3, 200000, 500)
USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 30}
COST = 200
WAIT = '{"action":"wait"}'


class Clock:
    now = 100

    def __call__(self):
        return self.now


class Model:
    model = "fixture"
    max_tokens = 500

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def complete(self, messages):
        self.calls.append(messages)
        item = self.responses.pop(0) if self.responses else WAIT
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = await item()
        return item if isinstance(item, tuple) else (item, USAGE)


def new(path, client=None, **options):
    cfg = {
        "daily": 10**8,
        "per_owner": 10**8,
        "per_game": 10**8,
        "clock": Clock(),
        **options,
    }
    return Service(path, HOUSING, client or Model(), PRICE, **cfg)


@pytest.fixture
def service(tmp_path):
    s = new(tmp_path / "server.db")
    yield s
    s.close()


def waiting(s, owner, game):
    req = s.request(owner, game)
    return Decision(req.request_id, req.view.token, "wait")


def start(s, owner="p", key="one"):
    g = s.create(owner, key)
    s.submit(owner, g, 0, "wait", waiting(s, owner, g))
    return g


def run(s, n=1):
    async def drain():
        return [await s.run_one() for _ in range(n)]

    return asyncio.run(drain())


def test_o02_o04(service):
    s = service
    a = s.create("a", "first")
    assert s.create("a", "first") == a
    assert not s.list_worlds("b")
    for f in (s.status, s.request, s.events):
        with pytest.raises(PermissionError):
            f("b", a)
    d = waiting(s, "a", a)
    result = s.submit("a", a, 0, "cmd", d)
    assert s.submit("a", a, 0, "cmd", d) == result
    with pytest.raises(Conflict, match="KEY_CONFLICT"):
        s.submit("a", a, 1, "cmd", d)
    with pytest.raises(Conflict):
        s.submit("a", a, 0, "another", d)
    assert s.q.db.execute("select count(*) from jobs").fetchone()[0] == 1
    run(s, 8)
    assert s.status("a", a)["state"] == "READY"
    assert s.submit("a", a, 0, "cmd", d) == result
    assert len(s.client.calls) == 8
    assert s.ledger.totals("game", a) == {"SETTLED": 8 * COST}


def test_lifecycle(service):
    s = service
    a = start(s)
    b = s.create("p", "b")
    with pytest.raises(Conflict, match="OWNER_BUSY"):
        s.submit("p", b, 0, "go", waiting(s, "p", b))
    run(s, 2)
    s.change("p", a, "pause")
    assert run(s) == [None]
    s.submit("p", b, 0, "go", waiting(s, "p", b))
    with pytest.raises(Conflict, match="OWNER_BUSY"):
        s.change("p", a, "resume")
    s.change("p", b, "pause")
    s.change("p", a, "resume")
    assert run(s)[0].role == "S1"
    s.create("p", "c")
    with pytest.raises(Conflict, match="WORLD_LIMIT"):
        s.create("p", "d")
    s.change("p", b, "archive")
    assert s.create("p", "d")
    with pytest.raises(Conflict):
        s.request("p", b)


def test_o06(service):
    s = service
    for x in "abc":
        start(s, x)
    with pytest.raises(Conflict, match="QUEUE_FULL"):
        start(s, "d")
    turns = run(s, 9)
    assert "".join(t.owner for t in turns) == "abcabcabc"
    assert [t.role for t in turns[::3]] == ["A", "B", "S1"]


def test_backoff_yields_and_honors_retry_after(service):
    s = service
    s.client.responses = [ProviderError(429, "11")]
    a = start(s, "a")
    start(s, "b")
    assert [t.owner for t in run(s, 2)] == ["a", "b"]
    assert s.status("a", a)["reason"] == "HTTP_429"
    s.q.clock.now += 10
    assert run(s)[0].owner == "b"
    s.q.clock.now += 1
    assert run(s)[0].owner == "a"
    assert s.ledger.totals("game", a) == {"UNKNOWN": PRICE.reserve, "SETTLED": COST}


def test_o07_kill_after_four(service):
    s = service
    g = start(s)
    code = """
import asyncio,sys,os
from moiraloom_server.service import Service
from moiraloom_server.billing import Pricing
from moiraloom_server.housing import HOUSING
class Stub:
    model='fixture'
    max_tokens=500
    async def complete(self,m):
        return '{"action":"wait"}',dict(prompt_tokens=100,completion_tokens=10,prompt_cache_hit_tokens=30)
s=Service(sys.argv[1],HOUSING,Stub(),Pricing("test",2,1,3,200000,500),
 daily=10**8,per_owner=10**8,per_game=10**8,clock=lambda:100)
async def run():
    for _ in range(4):
        await s.run_one()
asyncio.run(run())
os._exit(77)
"""
    p = subprocess.run(
        [sys.executable, "-c", code, s.q.file],
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)),
        timeout=30,
        check=False,
    )
    assert p.returncode == 77
    assert s.status("p", g)["seq"] == 5
    assert [t.role for t in run(s, 4)] == ["S3", "S4", "S5", "M2"]
    assert len(s.client.calls) == 4
    assert s.ledger.totals("game", g) == {"SETTLED": 8 * COST}


def test_o08_crash_after_candidate(service, monkeypatch):
    s = service
    s.client.responses = ['{"action":"dm:S1","text":"once-only"}']
    g = start(s)

    def fault(*args):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(s, "_save", fault)
        with pytest.raises(OSError):
            run(s)
    assert s.status("p", g)["seq"] == 1
    assert run(s) == [None]
    s.q.clock.now += 91
    assert run(s)[0].fence == 2
    assert s.q.read(g, "p")["checkpoint"]["facts"].count("once-only") == 1
    assert len(s.client.calls) == 1
    assert s.ledger.totals("game", g) == {"SETTLED": COST}


def test_o09_stale_fence_and_unknown(service):
    s = service
    g = start(s)
    t = s.q.claim(90)
    s.ledger.reserve(t, "fixture", 9)
    s.q.clock.now += 89
    s.q.renew(t, 90)
    s.q.clock.now += 2
    assert not s.q.claim(90)
    s.q.clock.now += 90
    other = s.q.claim(90)
    assert other.fence == 2
    with pytest.raises(Conflict, match="LEASE_LOST"):
        s.q.guard(t)
    assert s.ledger.totals("game", g) == {"UNKNOWN": PRICE.reserve}
    s.ledger.reconcile(t, 300)
    with pytest.raises(Conflict, match="NOT_UNKNOWN"):
        s.ledger.reconcile(t, 300)
    assert s.ledger.totals("game", g) == {"SETTLED": 300}


@pytest.mark.parametrize("scope", ["owner", "global", "game"])
def test_o10_budget(service, scope):
    s = service
    g = start(s)
    subject = {"owner": "p", "global": "*", "game": g}[scope]
    s.ledger.set_cap(scope, subject, PRICE.reserve)
    run(s, 2)
    assert s.status("p", g)["reason"] == "BUDGET_" + scope.upper()
    assert len(s.client.calls) == 1
    assert s.status("p", g)["state"] == "BLOCKED"
    s.q.clock.now += 86400
    s.unblock(g)
    assert run(s)[0].role == "B"
    assert s.ledger.totals("game", g) == {"SETTLED": COST}


@pytest.mark.parametrize(
    "response,n", [(ProviderError(401), 1), (ProviderError(503), 3), ("bad", 2)]
)
def test_o10_retries(service, response, n):
    s = service
    s.client.responses = [response] * n
    g = start(s)
    for _ in range(n):
        run(s)
        s.q.clock.now += 10
    assert run(s) == [None]
    assert s.status("p", g)["state"] == "BLOCKED"
    assert s.status("p", g)["seq"] == 1
    assert len(s.client.calls) == n


def test_pause_during_call_and_only_one_slot(service):
    s = service
    g = start(s)
    start(s, "other")

    async def callback():
        assert await s.run_one() is None
        s.change("p", g, "pause")
        return WAIT

    s.client.responses = [callback]
    run(s)
    assert s.status("p", g)["state"] == "PAUSED"
    assert s.status("p", g)["seq"] == 2
    assert run(s)[0].owner == "other"


def test_missing_usage_and_round_limit(tmp_path):
    s = new(tmp_path / "r.db", Model((WAIT, {})), round_calls=1)
    g = start(s)
    run(s, 2)
    assert s.status("p", g)["reason"] == "ROUND_LIMIT"
    assert s.ledger.totals("game", g) == {"UNKNOWN": PRICE.reserve}
    s.close()


def test_o03_two_worlds_restart(service):
    s = service
    expected = {}
    for i in (1, 2):
        g = start(s, key=str(i))
        expected[g] = i
        s.client.responses = [json.dumps({"action": "dm:S1", "text": f"secret-{i}"})]
        run(s, 8)
        assert s.status("p", g)["seq"] == 9
    other = new(s.q.file)
    try:
        for w in other.list_worlds("p"):
            g = w["game"]
            i = expected[g]
            other.submit("p", g, 9, "next", waiting(other, "p", g))
            run(other)
            msg = str(other.client.calls[-1])
            assert f"secret-{i}" in msg and f"secret-{3 - i}" not in msg
            other.change("p", g, "pause")
    finally:
        other.close()


def test_o08_transaction_settled_once_after_failure(tmp_path, monkeypatch):
    from dataclasses import replace

    spec = replace(HOUSING, days=(0, 30))
    client = Model(
        WAIT,
        '{"action":"tx.propose:H5","amount":850000,"unit":"CNY","payment_mode":"cash","expires":4,"delivery_by":31}',
        WAIT,
        WAIT,
        WAIT,
        '{"action":"tx.consent:tx.o1"}',
    )
    s = Service(
        tmp_path / "deal.db",
        spec,
        client,
        PRICE,
        daily=10**8,
        per_owner=10**8,
        per_game=10**8,
        clock=Clock(),
    )
    try:
        g = start(s)
        run(s, 8)
        s.submit("p", g, 9, "second", waiting(s, "p", g))
        run(s, 5)

        def proof():
            msg = json.JSONDecoder().raw_decode(client.calls[-1][-1]["content"])[0]
            name = next(k for k in msg["actions"] if k.startswith("tx.submit_proof:"))
            return json.dumps({"action": name, "evidence_ref": "keys:H5"})

        async def keys():
            return proof()

        client.responses = [keys]
        save = s._save

        def crash(*args):
            save(*args)
            raise OSError("before commit")

        with monkeypatch.context() as mp:
            mp.setattr(s, "_save", crash)
            with pytest.raises(OSError):
                run(s)
        assert s.status("p", g)["seq"] == 15
        s.q.clock.now += 91
        run(s, 3)
        assert len(client.calls) == 16
        assert s.status("p", g)["state"] == "FINISHED"
        state = json.loads(s.q.read(g, "p")["checkpoint"]["facts"])
        assert [
            (x["source"], x["target"])
            for x in state["relation"]
            if x["kind"] == "owns" and x["target"] == "H5"
        ] == [("B", "H5")]
        assert (
            next(
                x["data"]["total"]
                for x in state["component"]
                if x["entity_id"] == "cash.S4" and x["type_key"] == "tx.balance"
            )
            == 850000
        )
        assert s.ledger.totals("game", g) == {"SETTLED": 16 * COST}
    finally:
        s.close()


def test_o09_real_late_model_response(service):
    s = service
    g = start(s)

    async def late():
        s.q.clock.now += 91
        assert s.q.recover()
        return WAIT

    s.client.responses = [late]
    run(s)
    assert s.status("p", g)["seq"] == 1
    assert s.ledger.totals("game", g) == {"UNKNOWN": PRICE.reserve}
    assert not s.q.db.execute("select * from candidate").fetchall()
    assert run(s)[0].fence == 2
    assert s.status("p", g)["seq"] == 2


def test_timeout_frees_next_owner(tmp_path):
    async def slow():
        await asyncio.sleep(10)

    s = new(tmp_path / "timeout.db", Model(slow), timeout=0.05)
    try:
        a = start(s, "a")
        start(s, "b")
        assert [t.owner for t in run(s, 2)] == ["a", "b"]
        assert s.status("a", a)["reason"] == "TIMEOUT"
        assert s.status("a", a)["seq"] == 1
    finally:
        s.close()


def test_bad_save_blocks_only_one_world(service):
    s = service
    g = start(s)
    start(s, "b")
    with s.q.write():
        s.q.db.execute("update checkpoint set checksum='broken' where game=?", (g,))
    assert run(s, 2)[1].owner == "b"
    assert s.status("p", g)["state"] == "BLOCKED"
    assert len(s.client.calls) == 1


def test_submit_rollback_and_old_menu(service, monkeypatch):
    s = service
    g = s.create("p", "new")
    d = waiting(s, "p", g)
    s.change("p", g, "pause")
    s.change("p", g, "resume")
    with pytest.raises(Conflict):
        s.submit("p", g, 0, "k", d)

    def bad(*args):
        raise OSError("full")

    with monkeypatch.context() as mp:
        mp.setattr(s.q, "enqueue", bad)
        with pytest.raises(OSError):
            s.submit("p", g, 0, "k", waiting(s, "p", g))
    assert s.q.current(g) == 0 and s.status("p", g)["state"] == "READY"
    s.submit("p", g, 0, "k", waiting(s, "p", g))
    assert s.q.current(g) == 1


def test_retry_repair_and_budget_rate(service):
    s = service
    s.client.responses = ["wrong", WAIT]
    g = start(s)
    run(s)
    s.q.clock.now += 2
    run(s)
    assert s.status("p", g)["seq"] == 2
    assert "JSON" in s.client.calls[-1][-1]["content"]
    assert s.ledger.totals("game", g) == {"SETTLED": 400}


def test_operator_restart_wait(service):
    s = service
    g = s.create("p", "1")
    result = s.wait("p", g, 0, "k")
    s2 = new(s.q.file)
    try:
        assert s2.wait("p", g, 0, "k") == result
        assert run(s2)[0].role == "A"
        assert s.status("p", g)["seq"] == 2
    finally:
        s2.close()


def test_input_cap_prevents_request(service):
    from dataclasses import replace

    service.ledger.pricing = replace(PRICE, max_input=10)
    g = start(service)
    run(service)
    assert service.status("p", g)["reason"] == "TOKEN_LIMIT"
    assert not service.client.calls
    assert not service.ledger.totals("global", "*")


def test_o06_whole_round_restarts(service):
    s = service
    gids = {owner: start(s, owner) for owner in "abc"}
    run(s, 2)
    other = new(s.q.file)
    try:
        turns = run(other, 22)
        assert "".join(t.owner for t in turns) == "c" + "abc" * 7
        for owner, g in gids.items():
            assert other.status(owner, g)["seq"] == 9
            assert other.ledger.totals("owner", owner) == {"SETTLED": 8 * COST}
    finally:
        other.close()
