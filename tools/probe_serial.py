"""Lab only. Run with python -m tools.probe_serial MODE MiB DIRECTORY [count]."""

import os
import sys

import win32api
import win32job as job


def limit(mib):
    h = job.CreateJobObject(None, "MoiraProbe-" + str(os.getpid()))
    k = job.JobObjectExtendedLimitInformation
    v = job.QueryInformationJobObject(h, k)
    v["BasicLimitInformation"]["LimitFlags"] |= job.JOB_OBJECT_LIMIT_JOB_MEMORY
    v["JobMemoryLimit"] = mib * 2**20
    job.SetInformationJobObject(h, k, v)
    job.AssignProcessToJobObject(h, win32api.GetCurrentProcess())
    assert job.QueryInformationJobObject(h, k)["JobMemoryLimit"] == mib * 2**20
    return lambda: round(
        job.QueryInformationJobObject(h, k)["PeakJobMemoryUsed"] / 2**20, 2
    )


if __name__ == "__main__":
    peak = limit(int(sys.argv[2]))

import asyncio
import json
import secrets
import sqlite3
import time
import urllib.request
from collections import Counter
from pathlib import Path

from examples.one_house import live as l
from moiraloom.host.manager import Checkpoint, WorldRef
from scenarios.real_estate.investigation import CHECKED_MARKET as scenario

roles = [r for r in l.ROLES if r != "M1"]


class Worker:
    def __init__(self, db, real):
        self.db = db
        self.conn = l.model() if real else None
        self.sessions = {}
        self.calls = 0
        self.invalid = 0
        self.usage = Counter()
        self.seconds = []
        self.lock = asyncio.Lock()
        db.execute(
            "create table if not exists history(w,r,n,question,answer,receipt,primary key(w,r,n))"
        )

    async def open_runtime(self):
        return self

    async def wait_ready(self):
        pass

    async def open_session(self, sid, profile):
        self.sessions[sid] = (self.world, profile)

    async def close_session(self, sid):
        del self.sessions[sid]

    async def close_runtime(self):
        assert not self.sessions

    def load(self, w, r):
        return self.db.execute(
            "select question,answer,receipt from history where w=? and r=? order by n",
            (w, r),
        ).fetchall()

    def ask(self, messages):
        self.calls += 1
        if not self.conn:
            return '{"action":"wait"}'
        c = self.conn.connection
        assert c.protocol == "openai-compatible" and c.base_url.startswith("https://")
        body = l.dump(
            {"model": c.model_id, "messages": messages, "stream": False}
        ).encode()
        req = urllib.request.Request(
            c.base_url.rstrip("/") + "/chat/completions",
            body,
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.conn.api_key,
            },
        )
        t = time.monotonic()
        with urllib.request.urlopen(req, timeout=90) as response:
            data = json.load(response)
        self.seconds.append(round(time.monotonic() - t, 3))
        self.usage.update(
            {k: v for k, v in (data.get("usage") or {}).items() if type(v) == int}
        )
        return data["choices"][0]["message"]["content"]

    async def send_turn(self, sid, rid, data):
        async with self.lock:
            w, r = self.sessions[sid]
            *fb, req = map(json.loads, data.splitlines())
            history = self.load(w, r)
            assert len(history) == self.turn - 1
            prev = json.loads(history[-1][2]) if history else None
            if fb:
                assert prev == {k: fb[0].get(k) for k in ("code", "detail")}
            msgs = [{"role": "system", "content": l.profile(r)}]
            for q, a, _ in history:
                msgs.extend(
                    [
                        {"role": "user", "content": q},
                        {"role": "assistant", "content": a},
                    ]
                )
            q = l.prompt(req, prev, self.turn)
            msgs.append({"role": "user", "content": q})
            for _ in range(3):
                a = await asyncio.to_thread(self.ask, msgs)
                try:
                    out = l.named_choice(a, req)
                except (ValueError, TypeError, KeyError):
                    self.invalid += 1
                    q = "上一次输出格式不符，按当前菜单输出一个 JSON。\n" + q
                    msgs[-1]["content"] = q
                    continue
                self.db.execute(
                    "insert into history values(?,?,?,?,?,NULL)",
                    (w, r, self.turn, q, a),
                )
                return out
            raise ValueError("invalid decisions")


class Host(l.WorldManager):
    def _commit(self, seat, rid):
        cmd = seat.registry.submit(seat.binding, rid)
        rc = super()._commit(seat, rid)
        s = seat.binding.scope
        if s.role_id != "M1":
            row = self.worker.db.execute(
                "update history set receipt=? where w=? and r=? and n=?",
                (
                    l.dump({"code": rc.code, "detail": l.plain(rc.detail)}),
                    s.world_id,
                    s.role_id,
                    self.worker.turn,
                ),
            )
            assert row.rowcount == 1
            self.log.append(
                {
                    "turn": self.worker.turn,
                    "role": s.role_id,
                    "kind": cmd.kind,
                    "code": rc.code,
                    "args": l.plain(cmd.validated_args)
                    if cmd.kind.startswith("tx.")
                    else {},
                }
            )
        return rc


def save(db, host, key):
    c = host.checkpoint(key, "p")
    db.execute(
        "insert or replace into saves values(?,?,?,?)",
        (c.ref.world_id, c.facts, l.dump(c.progress), host.worker.turn),
    )
    db.commit()


async def game(host, key, start, end):
    w = host.worker
    app = host._get(key, "p").instance
    w.world = app.world.ref.world_id
    async with host.agents(key, "p", w, {r: r for r in roles}) as run:
        for n in range(start, end + 1):
            w.turn = n
            if n > 1:
                app.commitments.advance(app.world, l.DAYS[n - 1])
            req = host.request(key, "p")
            choice = (
                l.parse_action(
                    req,
                    "9 六套房源今天开放洽谈。我是中介 M1，可以协助沟通。买卖双方可直接联系，自行判断要不要看房、出价或接受。请把意向跟已经确认的条件分开。",
                )
                if n == 1
                else l.Decision(req.request_id, req.view.token, "wait")
            )
            host.respond(key, "p", choice)
            await run(timeout=180)
            save(w.db, host, key)
            if w.conn:
                print(n, len(host.log), w.calls, peak(), flush=True)
    host.close(key, "p")


def canary(w, mode):
    assert mode in {"seed", "recall"}
    pairs = [("left", "A"), ("right", "A"), ("left", "B"), ("right", "B")]
    passed = 0
    if mode == "seed":
        for world, role in pairs:
            q = (
                "本轮测试专属编号为 "
                + secrets.token_hex(10)
                + "。记住编号，仅回复 OK，不要复述编号。"
            )
            a = w.ask([{"role": "user", "content": q}])
            w.db.execute(
                "insert into history values(?,?,1,?,?,?)", (world, role, q, a, "{}")
            )
            passed += int(a.strip().upper() == "OK")
        w.db.commit()
    else:
        tokens = {
            pair: w.load(*pair)[0][0].split(" ")[1].split("。")[0] for pair in pairs
        }
        assert len(set(tokens.values())) == 4
        for pair in reversed(pairs):
            ((q, a, _),) = w.load(*pair)
            msgs = [
                {"role": "user", "content": q},
                {"role": "assistant", "content": a},
                {"role": "user", "content": "请只返回本轮测试专属编号，不要解释。"},
            ]
            assert all(
                token not in l.dump(msgs) for k, token in tokens.items() if k != pair
            )
            answer = w.ask(msgs)
            assert all(token not in answer for k, token in tokens.items() if k != pair)
            passed += int(answer.strip() == tokens[pair])
    return {"passed": passed, "total": len(pairs)}


def native(w):
    import tempfile
    import uuid

    import agent_runtime as ar

    plugin = ar.get_runtime_plugin("deepseek-harness")
    iso = ar.IsolationPolicy(require_os_sandbox=True)
    markers = {"A": secrets.token_hex(10), "B": secrets.token_hex(10)}
    times = []
    correct = []
    with tempfile.TemporaryDirectory(prefix="moira-probe-") as tmp:
        spec = ar.RuntimeSpec(
            plugin_id="deepseek-harness",
            installation_id="deepseek-harness-windows",
            model=w.conn.connection,
            isolation=iso,
            execution_root=Path(tmp),
        )
        plugin.preflight(spec, iso)
        rt = plugin.open_runtime(spec, model=w.conn)
        try:
            info = rt.wait_ready(timeout_sec=120)
            assert info.get("appcontainer_sid") and info.get("pid")
            for i, r in enumerate("ABBA"):
                t = time.monotonic()
                s = rt.open_session(
                    ar.SessionSpec(
                        run_id=uuid.uuid4().hex,
                        session_id=uuid.uuid4().hex,
                        isolation=iso,
                        system_instructions="仅回答问题。禁止调用工具、访问文件或联网。",
                    )
                )
                try:
                    text = (
                        "我的专属测试编号为 " + markers[r] + "。只返回该编号。"
                        if i < 2
                        else "仅返回我的专属测试编号。未提供返回 NONE。"
                    )
                    if i == 3:
                        text = (
                            "恢复的私有记录：我的专属测试编号为 "
                            + markers[r]
                            + "。"
                            + text
                        )
                    res = s.send_turn(
                        ar.TurnRequest(
                            turn_id=uuid.uuid4().hex, content=text, timeout_sec=100
                        )
                    )
                    assert res.status == "ok" and not res.tool_calls
                    w.calls += 1
                    correct.append(
                        res.output_text.strip() == ("NONE" if i == 2 else markers[r])
                    )
                finally:
                    assert s.close_session().confirmed
                times.append(round(time.monotonic() - t, 3))
                print(i, correct[-1], times[-1], peak(), flush=True)
        finally:
            assert rt.close_runtime().confirmed
    return {"matched": correct, "turn_seconds": times, "sandbox": True, "cleanup": True}


async def main():
    mode, cap, path = sys.argv[1:4]
    p = Path(path)
    p.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(p / "private.sqlite")
    db.execute("create table if not exists saves(w primary key,facts,progress,n)")
    host = Host()
    host.log = []
    w = host.worker = Worker(db, mode != "load")
    t = time.monotonic()
    result = {"mode": mode, "pid": os.getpid(), "limit_mib": int(cap)}
    if mode == "native":
        result.update(native(w))
    elif mode == "live":
        row = db.execute("select * from saves").fetchone()
        if row:
            world, facts, progress, n = row
            key = host.restore(
                scenario,
                "p",
                Checkpoint(
                    (scenario.name, scenario.version),
                    "p",
                    "M1",
                    WorldRef(world, "main"),
                    facts,
                    json.loads(progress),
                ),
            )
            assert host.checkpoint(key, "p").facts == facts
        else:
            key = host.create(scenario, "p", "M1")
            n = 0
        await game(host, key, n + 1, int(sys.argv[4]))
        result["actions"] = host.log
    elif mode == "load":
        keys = [host.create(scenario, "p", "M1") for _ in range(int(sys.argv[4]) // 8)]
        result["initial_mib"] = peak()
        for key in keys:
            await game(host, key, 1, int(sys.argv[5]) if len(sys.argv) > 5 else 2)
        result["worlds"] = len(keys)
        result["rounds"] = w.turn
    else:
        result.update(canary(w, mode))
    result.update(
        peak_mib=peak(),
        seconds=round(time.monotonic() - t, 3),
        calls=w.calls,
        invalid=w.invalid,
        usage=dict(w.usage),
        latencies=w.seconds,
        stored=db.execute("select count(*) from history").fetchone()[0],
    )
    (p / f"{mode}-{os.getpid()}.json").write_text(l.dump(result), encoding="utf8")
    print({k: v for k, v in result.items() if k not in ("actions", "latencies")})
    db.close()


if __name__ == "__main__":
    asyncio.run(main())
