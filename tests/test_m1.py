"""M1 acceptance. Real Host, SQLite and request codecs; deterministic model responses."""

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace

import httpx
import pytest

from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError
from moiraloom_server.game import Game
from moiraloom_server.housing import HOUSING
from moiraloom_server.lightweight import ChatClient
from moiraloom_server.storage import Conflict, Saves


class Model:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    async def complete(self, messages):
        self.calls.append(messages)
        return self.answers.pop(0) if self.answers else '{"action":"wait"}', {
            "total_tokens": 3
        }


@pytest.fixture
def db(tmp_path):
    store = Saves(tmp_path / "data.db")
    yield store
    store.close()


def player(g):
    req = g.request()
    g.respond(g.seq, Decision(req.request_id, req.view.token, "wait"))


def step(g, model):
    return asyncio.run(g.step(g.seq, model))


def test_one_role_stale_and_resume(db):
    g = Game.create(db, HOUSING, "p")
    with pytest.raises(Conflict):
        step(g, Model())
    player(g)
    old = Game.restore(db, HOUSING, "p", g.id)
    with pytest.raises(Conflict):
        g.request()
    m = Model('{"action":"dm:S1","text":"请提供维修记录"}')
    assert step(g, m).code == "RECORDED"
    assert g.next_role == "B"
    with pytest.raises(Conflict):
        step(old, m)
    assert len(m.calls) == 1
    before = g.checkpoint()
    g.close()
    restored = Game.restore(db, HOUSING, "p", g.id)
    assert before.facts == restored.checkpoint().facts
    step(restored, m)
    step(restored, m)
    assert "请提供维修记录" in m.calls[-1][-1]["content"]
    assert "请提供维修记录" not in m.calls[1][-1]["content"]


def test_o03_isolation(db):
    games = [Game.create(db, HOUSING, "p") for i in range(2)]
    for i, g in enumerate(games):
        player(g)
        m = Model(json.dumps({"action": "dm:S1", "text": f"private-{i}"}))
        for _ in range(8):
            step(g, m)
        g.close()
    for i, old in enumerate(games):
        with pytest.raises(PermissionError):
            Game.restore(db, HOUSING, "other", old.id)
        g = Game.restore(db, HOUSING, "p", old.id)
        player(g)
        m = Model()
        step(g, m)
        step(g, m)
        assert f"private-{i}" in str(m.calls[0])
        assert f"private-{1 - i}" not in str(m.calls[0])
        assert "private-" not in str(m.calls[1])


def test_o07_process_death(db):
    code = """
import asyncio,os,sys
from moiraloom_server.game import Game
from moiraloom_server.housing import HOUSING
from moiraloom_server.storage import Saves
from moiraloom.contracts.messages import Decision
class M:
    async def complete(self,msgs): return '{"action":"wait"}',{}
d=Saves(sys.argv[1])
g=Game.create(d,HOUSING,"p")
for n in range(8):
    r=g.request()
    g.respond(g.seq,Decision(r.request_id,r.view.token,"wait"))
    for i in range(4 if n==7 else 8):asyncio.run(g.step(g.seq,M()))
print(g.id,flush=True)
os._exit(73)
"""
    path = db.db.execute("PRAGMA database_list").fetchone()[2]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    child = subprocess.run(
        [sys.executable, "-c", code, path],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert child.returncode == 73, child.stderr
    g = Game.restore(db, HOUSING, "p", child.stdout.strip())
    assert (g.seq, g.round_no, g.next_role) == (68, 8, "S3")
    m = Model()
    for _ in range(4):
        step(g, m)
    assert g.next_role == "M1" and len(m.calls) == 4
    assert all(len(c) == 16 for c in m.calls)
    assert all(
        json.JSONDecoder().raw_decode(c[-1]["content"])[0]["previous"]["code"]
        == "RECORDED"
        for c in m.calls
    )
    assert g.request().view.facts["current_day"] == 8


def test_o08_candidate(db, monkeypatch):
    g = Game.create(db, HOUSING, "p")
    player(g)
    m = Model('{"action":"dm:S1","text":"only-once"}')
    before = g.checkpoint()

    def fail(*args):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(db, "commit", fail)
        with pytest.raises(OSError):
            step(g, m)
    restored = Game.restore(db, HOUSING, "p", g.id)
    assert restored.checkpoint().facts == before.facts
    step(restored, m)
    assert len(m.calls) == 1
    assert restored.checkpoint().facts.count(b"only-once") == 1
    assert not db.db.execute("select * from candidate").fetchall()


def test_o14_manifest_and_checksum(db):
    g = Game.create(db, HOUSING, "p")
    with pytest.raises(ValueError, match="incompatible"):
        Game.restore(db, replace(HOUSING, days=(0, 1)), "p", g.id)
    db.db.execute("update checkpoint set body=x'00'")
    with pytest.raises(ValueError, match="corrupt"):
        Game.restore(db, HOUSING, "p", g.id)


def test_invalid_decision_does_not_advance(db):
    g = Game.create(db, HOUSING, "p")
    player(g)
    with pytest.raises(DecisionError):
        step(g, Model('{"role":"B","action":"wait"}'))
    assert Game.restore(db, HOUSING, "p", g.id).next_role == "A"
    assert not db.db.execute("select * from candidate").fetchall()


def test_feedback(db):
    g = Game.create(db, HOUSING, "p")
    player(g)
    m = Model(
        '{"action":"tx.propose:H5","amount":860000,"unit":"CNY","payment_mode":"cash","expires":3,"delivery_by":31}'
    )
    assert step(g, m).code == "INSUFFICIENT_FUNDS"
    g = Game.restore(db, HOUSING, "p", g.id)
    for _ in range(7):
        step(g, m)
    player(g)
    step(g, m)
    assert "460000" in m.calls[-1][-1]["content"]
    assert "460000" not in m.calls[1][-1]["content"]


def test_transport_serial_and_no_tools():
    async def run():
        active = 0

        async def respond(request):
            nonlocal active
            assert "tools" not in json.loads(request.content)
            assert request.headers["Authorization"] == "Bearer test"
            active += 1
            await asyncio.sleep(0.01)
            assert active == 1
            active -= 1
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "ok"}}]}
            )

        async with ChatClient(
            "https://example.invalid/chat",
            "model",
            "test",
            transport=httpx.MockTransport(respond),
        ) as c:
            assert await asyncio.gather(c.complete([]), c.complete([])) == [
                ("ok", {}),
                ("ok", {}),
            ]

    asyncio.run(run())


def test_recovery_timeout_and_expired_view(db):
    g = Game.create(db, HOUSING, "p")
    req = g.request()
    g = Game.restore(db, HOUSING, "p", g.id)
    g.request()
    with pytest.raises(PermissionError):
        g.respond(0, Decision(req.request_id, req.view.token, "wait"))
    player(g)
    with pytest.raises(DecisionError, match="TIMEOUT"):
        asyncio.run(g.step(g.seq, Model(), timeout=0))
    restored = Game.restore(db, HOUSING, "p", g.id)
    assert restored.next_role == "A"
    assert step(restored, Model()).code == "RECORDED"


def test_late_reply_discarded(db):
    class Late:
        async def complete(self, messages):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                return '{"action":"wait"}', {}

    async def run():
        g = Game.create(db, HOUSING, "p")
        player(g)
        with pytest.raises(DecisionError, match="TIMEOUT"):
            await g.step(1, Late(), timeout=0.02)
        await asyncio.sleep(0.05)
        assert not db.db.execute("select * from candidate").fetchall()

    asyncio.run(run())


@pytest.mark.parametrize(
    "reply",
    [
        {"message": {"tool_calls": [{"name": "read"}], "content": "ok"}},
        {"message": {"content": "partial"}, "finish_reason": "length"},
        {"message": {"content": None}},
    ],
)
def test_untrusted_response(reply):
    async def run():
        async def send(req):
            return httpx.Response(200, json={"choices": [reply]})

        async with ChatClient(
            "https://example.invalid/chat",
            "model",
            "test",
            transport=httpx.MockTransport(send),
        ) as c:
            with pytest.raises(ValueError):
                await c.complete([])

    asyncio.run(run())


def test_live_http_loopback(db):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert self.path == "/chat/completions" and payload["model"] == "fixture"
            assert payload["messages"][0]["role"] == "system"
            assert self.headers["Authorization"] == "Bearer mock"
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [{"message": {"content": '{"action":"wait"}'}}],
                        "usage": {"total_tokens": 5},
                    }
                ).encode()
            )

    async def run(server):
        g = Game.create(db, HOUSING, "p")
        player(g)
        async with ChatClient(
            f"http://127.0.0.1:{server.server_port}/chat/completions", "fixture", "mock"
        ) as c:
            await g.step(1, c)
        assert db.read(g.id, "p")["memory"]["A"]["history"][0]["usage"] == {
            "total_tokens": 5
        }

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run(server))
        finally:
            server.shutdown()
            thread.join()


def test_two_owners_only_one_call(db):
    from contextlib import closing

    class Slow:
        async def complete(self, messages):
            entered.set()
            await finish.wait()
            return '{"action":"wait"}', {}

    async def run():
        g = Game.create(db, HOUSING, "p")
        player(g)
        with closing(Saves(db.file)) as other:
            clone = Game.restore(other, HOUSING, "p", g.id)
            task = asyncio.create_task(g.step(1, Slow()))
            await asyncio.wait_for(entered.wait(), 2)
            m = Model()
            try:
                with pytest.raises(Conflict, match="BUSY"):
                    await clone.step(1, m)
            finally:
                finish.set()
                await task
            with pytest.raises(Conflict, match="STALE"):
                await clone.step(1, m)
            assert not m.calls and other.current(g.id) == 2

    entered = asyncio.Event()
    finish = asyncio.Event()
    asyncio.run(run())


def test_checked_purchase_after_crash(db):
    g = Game.create(db, HOUSING, "p")
    player(g)
    step(g, Model())
    step(
        g,
        Model(
            '{"action":"tx.propose:H5","amount":850000,"unit":"CNY","payment_mode":"cash","expires":4,"delivery_by":31}'
        ),
    )
    saved = g.checkpoint()
    g.close()
    g = Game.restore(db, HOUSING, "p", g.id)
    assert saved.facts == g.checkpoint().facts
    for _ in range(3):
        step(g, Model())
    assert g.next_role == "S4"
    assert step(g, Model('{"action":"tx.consent:tx.o1"}')).code == "RECORDED"
    g.close()
    restored = Game.restore(db, HOUSING, "p", g.id)
    rows = json.loads(restored.checkpoint().facts)["component"]
    assert sum(x["type_key"] == "tx.agreement" for x in rows) == 1
    assert (
        next(
            x["data"]["held"]
            for x in rows
            if x["entity_id"] == "cash.B" and x["type_key"] == "tx.balance"
        )
        == 850000
    )


def test_calendar_and_end(db):
    g = Game.create(db, HOUSING, "p")
    m = Model()
    for day in HOUSING.days:
        assert g.request().view.facts["current_day"] == day
        player(g)
        for r in HOUSING.roles:
            assert g.next_role == r
            step(g, m)
    assert g.seq == 126 and len(m.calls) == 112 and g.next_role is None
    with pytest.raises(Conflict, match="EXHAUSTED"):
        Game.restore(db, HOUSING, "p", g.id).request()


def test_o05_changed_permissions_drop_history(db, monkeypatch):
    g = Game.create(db, HOUSING, "p")
    m = Model()
    player(g)
    for _ in range(8):
        step(g, m)
    player(g)
    monkeypatch.setattr(g.host, "role_permissions", lambda *_: ("rotated",))
    step(g, m)
    assert len(m.calls[-1]) == 2
    assert (
        json.JSONDecoder().raw_decode(m.calls[-1][-1]["content"])[0]["previous"] is None
    )


def test_o10_http_429_no_action(db):
    async def run():
        async def busy(req):
            return httpx.Response(429)

        g = Game.create(db, HOUSING, "p")
        player(g)
        before = g.checkpoint()
        async with ChatClient(
            "https://example.invalid/chat",
            "x",
            "test",
            transport=httpx.MockTransport(busy),
        ) as client:
            with pytest.raises(DecisionError):
                await g.step(1, client)
        recovered = Game.restore(db, HOUSING, "p", g.id)
        assert recovered.checkpoint().facts == before.facts
        assert recovered.seq == 1 and recovered.next_role == "A"

    asyncio.run(run())
