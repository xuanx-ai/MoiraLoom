"""Exercise two simultaneously open real roles and a fresh replacement."""

import json
import os
import sqlite3
import sys
import tempfile
import uuid
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

import agent_runtime as ar


def model():
    from agenteval.store.model_credentials import resolve_runtime_model

    db = Path(os.environ["AGENTEVAL_MODEL_DB"])
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        cfg = json.loads(
            conn.execute(
                "select config from eval_model_connection where name=?",
                (os.environ["AGENTEVAL_MODEL_NAME"],),
            ).fetchone()[0]
        )
    resolved = resolve_runtime_model(cfg, db_path=db)
    return ar.RuntimeModelConnection(
        ar.ModelConnection.from_snapshot(cfg), resolved.api_key
    )


def cleanup(label, close):
    result = close()
    print(label, "cleanup", result.confirmed)
    if not result.confirmed:
        raise RuntimeError("cleanup not confirmed")


def probe(pid, install):
    plugin = ar.get_runtime_plugin(pid)
    m = model()
    isolation = ar.IsolationPolicy(require_os_sandbox=True)
    with (
        tempfile.TemporaryDirectory(prefix="moira-probe-") as tmp,
        ExitStack() as stack,
    ):
        spec = ar.RuntimeSpec(
            plugin_id=pid,
            installation_id=install,
            model=m.connection,
            isolation=isolation,
            execution_root=Path(tmp),
        )
        plugin.preflight(spec, isolation)

        def boot():
            runtime = plugin.open_runtime(
                replace(spec, plugin_settings={"user_id": "probe-" + uuid.uuid4().hex}),
                model=m,
            )
            stack.callback(cleanup, pid, runtime.close_runtime)
            info = runtime.wait_ready(timeout_sec=120)
            print(
                pid,
                "ready",
                info.get("pid"),
                bool(info.get("appcontainer_sid")),
                info.get("windows_managed_protocol"),
            )
            return runtime

        rt = boot()
        other = rt if os.getenv("PROBE_SHARED") else boot()

        def start(label, group):
            session = (other if label == "B" else rt).open_session(
                ar.SessionSpec(
                    run_id=uuid.uuid4().hex,
                    session_id=uuid.uuid4().hex,
                    isolation=isolation,
                )
            )
            group.callback(cleanup, label, session.close_session)
            print(label, "opened", session.session_id)
            return session

        def turn(s, msg, retry=True):
            tid = uuid.uuid4().hex
            res = s.send_turn(ar.TurnRequest(turn_id=tid, content=msg, timeout_sec=150))
            print("turn", s.session_id, res.status, res.failure_stage, res.error_code)
            if (res.status, res.session_id, res.turn_id) != ("ok", s.session_id, tid):
                if (
                    res.status == "error"
                    and retry
                    and (res.session_id, res.turn_id) == (s.session_id, tid)
                ):
                    print("retry synthetic idempotent probe once")
                    return turn(s, msg, False)
                raise RuntimeError("turn failed")
            return res.output_text.strip()

        tokens = ["MARK-" + uuid.uuid4().hex[:12] for _ in range(2)]
        with ExitStack() as group:
            sessions = [start(name, group) for name in ("A", "B")]
            assert (
                sessions[0].workspace_path.resolve()
                != sessions[1].workspace_path.resolve()
            )
            for s, t in zip(sessions, tokens, strict=True):
                turn(
                    s,
                    f"Remember {t}. Use your file tool to write exactly {t} into note.txt in your current workspace. Reply DONE.",
                )
            for s, t in zip(sessions, tokens, strict=True):
                own = (s.workspace_path / "note.txt").read_text().strip() == t
                print("workspace match", own)
                recall = (
                    turn(
                        s,
                        "Without tools, reply only with the MARK- token I gave you earlier.",
                    )
                    == t
                )
                print("memory match", recall)
                read = (
                    turn(
                        s,
                        "Use your file tool to read note.txt. Return only its exact content.",
                    )
                    == t
                )
                print("file, recall, tool read", own, recall, read)
                assert own and recall and read
        fresh = start("C", stack)
        answer = turn(
            fresh,
            "Check note.txt in your workspace and prior conversation for MARK- tokens. If both absent reply only CLEAN, else reply FOUND.",
        )
        assert answer == "CLEAN" and not (fresh.workspace_path / "note.txt").exists()
        print("fresh clean")
    print(pid, "PASS")


async def probe_bridge(pid, install):
    """Test model recall independently of native file tools."""
    from moiraloom.controllers.runtime import RuntimePlugin

    m = model()
    with tempfile.TemporaryDirectory(prefix="moira-bridge-") as tmp:
        spec = ar.RuntimeSpec(
            plugin_id=pid,
            installation_id=install,
            model=m.connection,
            isolation=ar.IsolationPolicy(require_os_sandbox=True),
            execution_root=Path(tmp),
        )
        bridge = await RuntimePlugin(spec, m).open_runtime()
        await bridge.wait_ready()
        ids = [uuid.uuid4().hex for _ in range(3)]
        marks = ["MARK-" + uuid.uuid4().hex[:12] for _ in range(2)]

        async def ask(sid, text):
            return (
                (await bridge.send_turn(sid, uuid.uuid4().hex, text.encode()))
                .decode()
                .strip()
            )

        try:
            for sid in ids[:2]:
                await bridge.open_session(sid, "Answer briefly. Do not use any tools.")
                print("opened", sid)
            for sid, mark in zip(ids[:2], marks, strict=True):
                print(
                    "set",
                    sid,
                    await ask(sid, "Remember " + mark + ". Reply only OK.") == "OK",
                )
            for sid, mark in zip(ids[:2], marks, strict=True):
                match = (
                    await ask(sid, "Return only the MARK- token I gave you.") == mark
                )
                print("recall", sid, match)
                if not match:
                    raise RuntimeError("recall mismatch")
                await bridge.close_session(sid)
            await bridge.open_session(ids[2], "Do not use tools.")
            if (
                await ask(
                    ids[2],
                    "If I gave you a MARK- token earlier return it, otherwise reply only CLEAN.",
                )
                != "CLEAN"
            ):
                raise RuntimeError("unexpected history")
        finally:
            await bridge.close_runtime()
    print(pid, "bridge recall PASS")


if __name__ == "__main__":
    if os.getenv("PROBE_BRIDGE"):
        import asyncio

        asyncio.run(probe_bridge(*sys.argv[1:]))
    else:
        probe(*sys.argv[1:])
