import asyncio
import json

import pytest

from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError
from moiraloom.host import WorldManager
from scenarios.real_estate import MARKET, ROLES
from scenarios.real_estate.mock import MockRuntime


class Probe(MockRuntime):
    def __init__(self):
        super().__init__()
        self.views = {}

    async def open_runtime(self):
        return self

    async def send_turn(self, session_id, request_id, data):
        role = self.sessions[session_id].profile
        self.views[role] = json.loads(data.splitlines()[-1])["view"]["facts"]
        return await super().send_turn(session_id, request_id, data)


def test_market():
    async def run():
        host = WorldManager()
        key = host.create(MARKET, "player", "A")
        probe = Probe()
        profiles = {r: r for r in ROLES if r != "A"}
        async with host.agents(key, "player", probe, profiles) as turn:
            req = host.request(key, "player")
            with pytest.raises(RuntimeError):
                await turn()
            host.respond(
                key,
                "player",
                Decision(
                    req.request_id,
                    req.view.token,
                    "choose",
                    req.options[0].id,
                    {"amount": 890000},
                ),
            )
            await turn()
            assert len(probe.sessions) == 8
            assert probe.views["B"]["offers"] == []
            assert {o["buyer"] for o in probe.views["S1"]["offers"]} == {"A", "B"}
            assert all(not probe.views[r]["offers"] for r in profiles if r != "S1")
            assert all(
                v["context"] != req.view.facts["context"] for v in probe.views.values()
            )
            req = host.request(key, "player")
            assert req.view.facts["homes"][0]["price"] == 945000
            assert [o["buyer"] for o in req.view.facts["offers"]] == ["A"]
            host.respond(
                key, "player", Decision(req.request_id, req.view.token, "wait")
            )
            await turn()
            assert all(
                b.turns == 2 and b.last_receipt == "RECORDED"
                for b in probe.sessions.values()
            )
            assert len(probe.views["S1"]["offers"]) == 2
        assert probe.closed and not probe.sessions
        with pytest.raises(RuntimeError):
            await turn()
        host.close(key, "player")

    asyncio.run(run())


def test_restart_and_world_isolation():
    async def run():
        host = WorldManager()
        ids = set()
        for _ in range(2):
            key = host.create(MARKET, "p", "S1")
            for i in range(2):
                probe = Probe()
                async with host.agents(key, "p", probe, {"B": "B"}) as turn:
                    assert ids.isdisjoint(probe.sessions)
                    ids.update(probe.sessions)
                    await turn()
                    assert next(iter(probe.sessions.values())).turns == 1
                    assert len(probe.views["B"]["offers"]) == i
                host.pause(key, "p")
                host.resume(key, "p")
            host.close(key, "p")

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["timeout", "invalid", "startup"])
def test_agent_failure(failure):
    class Broken(Probe):
        async def open_session(self, sid, profile):
            if failure == "startup" and profile == "B":
                raise ValueError("startup")
            await super().open_session(sid, profile)

        async def send_turn(self, sid, rid, data):
            if failure == "timeout":
                await asyncio.sleep(5)
            reply = json.loads(await super().send_turn(sid, rid, data))
            reply["option_id"] = "forged"
            return json.dumps(reply).encode()

    async def run():
        host = WorldManager()
        key = host.create(MARKET, "p", "S1")
        probe = Broken()
        error = {
            "timeout": "TIMEOUT",
            "invalid": "INVALID_INPUT",
            "startup": "startup",
        }[failure]
        with pytest.raises((ValueError, DecisionError), match=error):
            async with host.agents(key, "p", probe, {"A": "A", "B": "B"}) as turn:
                await turn(timeout=0.1)
        assert probe.closed and not probe.sessions
        async with host.agents(key, "p", Probe(), {"A": "A"}) as turn:
            await turn()
        assert len(host.request(key, "p").view.facts["offers"]) == 1
        host.close(key, "p")

    asyncio.run(run())


def test_role_ownership():
    async def run():
        host = WorldManager()
        key = host.create(MARKET, "p", "A")
        for role in ("A", "unknown"):
            with pytest.raises(ValueError):
                async with host.agents(key, "p", Probe(), {role: role}):
                    pytest.fail()
        with pytest.raises(PermissionError):
            async with host.agents(key, "other", Probe(), {"B": "B"}):
                pytest.fail()
        host.close(key, "p")

    asyncio.run(run())


def test_official_mock_role_isolation(tmp_path):
    import agent_runtime as ar

    from moiraloom.controllers.runtime import RuntimePlugin

    async def run():
        plugin = RuntimePlugin(
            ar.RuntimeSpec(plugin_id="mock-runtime", execution_root=tmp_path)
        )
        bridge = await plugin.open_runtime()
        await bridge.wait_ready()
        try:
            for name in ("a", "b"):
                await bridge.open_session(name, name)
            paths = [session.workspace_path for session in bridge.handles.values()]
            assert len(set(paths)) == 2
            for name in ("a", "b"):
                await bridge.send_turn(
                    name, "write", f"WRITE_FILE:note.txt:{name}".encode()
                )
                await bridge.send_turn(name, "save", f"SAVE_MEMORY:{name}".encode())
            for name in ("a", "b"):
                assert (
                    await bridge.send_turn(name, "read", b"READ_FILE:note.txt")
                    == name.encode()
                )
                assert (
                    await bridge.send_turn(name, "recall", b"READ_MEMORY")
                    == name.encode()
                )
            assert await bridge.send_turn("a", "echo", b"check") == b"ACK:check"
        finally:
            await bridge.close_runtime()
        assert not bridge.handles
        assert all(not path.exists() for path in paths)

    asyncio.run(run())


def test_cleanup_failure_propagates():
    import agent_runtime as ar

    from moiraloom.controllers.runtime import RuntimeBridge

    async def run():
        bridge = RuntimeBridge(
            ar.RuntimeSpec(
                plugin_id="mock-runtime",
                plugin_settings={"simulate_cleanup_failure": "true"},
            )
        )
        await bridge.wait_ready()
        await bridge.open_session("role", "test")
        with pytest.raises(ar.CleanupUnconfirmedError):
            await bridge.close_runtime()
        assert bridge.closed
        with pytest.raises(ValueError):
            await bridge.open_session("next", "test")

    asyncio.run(run())


def test_sandbox_request_fails_closed_for_mock():
    import agent_runtime as ar

    from moiraloom.controllers.runtime import RuntimeBridge

    spec = ar.RuntimeSpec(
        plugin_id="mock-runtime", isolation=ar.IsolationPolicy(require_os_sandbox=True)
    )
    with pytest.raises(ar.IsolationUnavailableError):
        asyncio.run(RuntimeBridge(spec).wait_ready())


def test_wrong_turn_rejected(monkeypatch):
    import agent_runtime as ar

    from moiraloom.controllers.runtime import RuntimeBridge

    async def wrong(self, request):
        return ar.TurnResult(session_id=self.session_id, turn_id="other", status="ok")

    async def run():
        bridge = RuntimeBridge(ar.RuntimeSpec(plugin_id="mock-runtime"))
        await bridge.wait_ready()
        await bridge.open_session("a", "test")
        try:
            with pytest.raises(ValueError, match="misrouted"):
                await bridge.send_turn("a", "current", b"check")
        finally:
            await bridge.close_runtime()

    monkeypatch.setattr(ar.AsyncAgentSession, "send_turn", wrong)
    asyncio.run(run())
