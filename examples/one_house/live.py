"""Supervised single-player market with isolated DeepSeek Harness seats."""

import argparse
import asyncio
import json
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

import agent_runtime as ar

from moiraloom.contracts.codec import plain
from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runtime import RuntimeBridge
from moiraloom.host import WorldManager
from scenarios.real_estate.dialogue import (
    DAYS,
    actions,
    decode_choice,
    dump,
    named_choice,
    profile,
    prompt,
)
from scenarios.real_estate.market import ROLES, TRADE_MARKET
from tools.probe_agent_sessions import model

from .__main__ import parse_action

__all__ = ["RecordedHost", "actions", "decode_choice", "named_choice", "prompt"]


class Journal:
    def __init__(self, path):
        path.mkdir(parents=True, exist_ok=False)
        self.path = path
        self.turn = 0
        self.start = time.monotonic()

    def log(self, event, **fields):
        row = dict(
            event=event,
            round=self.turn,
            seconds=round(time.monotonic() - self.start, 2),
            **fields,
        )
        with (self.path / "events.jsonl").open("a", encoding="utf8") as out:
            print(dump(row), file=out)
        if event in ("ready", "commit", "result", "cleanup", "error"):
            print(
                event,
                self.turn,
                fields.get("role"),
                fields.get("status", ""),
                flush=True,
            )


class Live(RuntimeBridge):
    def __init__(self, spec, connection, journal):
        super().__init__(spec, connection)
        self.j = journal
        self.roles = {}

    async def open_runtime(self):
        return self

    async def open_session(self, sid, role):
        self.roles[sid] = role
        await super().open_session(sid, profile(role))

    def on_ready(self, sid, info):
        if not info.get("appcontainer_sid"):
            raise RuntimeError("missing AppContainer")
        self.j.log("ready", role=self.roles[sid], pid=info["pid"], sandbox=True)

    def on_result(self, sid, result):
        self.j.log(
            "result",
            role=self.roles[sid],
            status=result.status,
            usage=plain(result.tokens) if result.tokens else None,
            tools=len(result.tool_calls),
            elapsed=result.elapsed_sec,
        )

    async def send_turn(self, sid, rid, data):
        *feedback, req = map(json.loads, data.splitlines())
        content = prompt(
            req,
            {k: feedback[0].get(k) for k in ("code", "detail")} if feedback else None,
            self.j.turn,
        )
        role = self.roles[sid]
        self.j.log(
            "input",
            role=role,
            facts=req["view"]["facts"],
            messages=[o["data"] for o in req["observations"]],
            menu=[[o["kind"], o["label"]] for o in req["options"]],
        )
        for attempt in range(3):
            try:
                raw = await super().send_turn(
                    sid,
                    rid if not attempt else rid + f"-retry{attempt}",
                    content.encode(),
                )
            except RuntimeError as exc:
                if attempt or str(exc) != "unsuccessful agent turn":
                    raise
                self.j.log("retry", role=role, reason="runtime")
                continue
            try:
                return named_choice(raw.decode(), req)
            except ValueError as err:
                self.j.log(
                    "invalid", role=role, reason=type(err).__name__, length=len(raw)
                )
                content = (
                    "上一条不符合格式，未执行。请严格按本轮菜单重新返回一个 JSON。\n"
                    + content
                )
        raise ValueError("no valid agent decision")


class RecordedHost(WorldManager):
    def __init__(self, journal):
        super().__init__()
        self.j = journal

    def _commit(self, seat, rid):
        req = seat.pending
        proposal = seat.registry.submit(seat.binding, rid)
        receipt = super()._commit(seat, rid)
        root = seat.instance.world.head()
        self.j.log(
            "commit",
            role=seat.binding.scope.role_id,
            action=proposal.kind,
            request_id=rid,
            target=proposal.target,
            args=plain(proposal.validated_args),
            status=receipt.code,
            detail=plain(receipt.detail) if receipt.detail is not None else None,
            revision=root.version.revision,
            observations=len(req.observations),
        )
        return receipt


async def read_player(args, turn):
    if args.interactive:
        return input("M1 > ").strip()
    command = args.output / f"player-{turn}.txt"
    for _ in range(600):
        if command.exists() and command.stat().st_size:
            return command.read_text(encoding="utf-8-sig").strip()
        await asyncio.sleep(1)
    raise TimeoutError("no player input")


async def play(args):
    connection = model()
    journal = Journal(args.output)
    host = RecordedHost(journal)
    from scenarios.real_estate.investigation import CHECKED_MARKET

    key = host.create(
        CHECKED_MARKET if args.information else TRADE_MARKET, "player", "M1"
    )
    order = [r for r in ROLES if r != "M1"]
    journal.log(
        "start",
        model=connection.connection.model_id,
        plugin=version("agenteval-deepseek-harness"),
        runtime=ar.__version__,
        order=order,
        rounds=args.rounds,
        protocol="info-v2" if args.information else "trade-v1",
        days_per_round=args.days_per_round,
    )
    with tempfile.TemporaryDirectory(prefix="moira-live-") as tmp:
        spec = ar.RuntimeSpec(
            plugin_id="deepseek-harness",
            installation_id=args.installation,
            model=connection.connection,
            execution_root=Path(tmp),
            isolation=ar.IsolationPolicy(require_os_sandbox=True),
        )
        plugin = Live(spec, connection, journal)
        try:
            async with host.agents(key, "player", plugin, {r: r for r in order}) as run:
                for turn in range(1, args.rounds + 1):
                    journal.turn = turn
                    app = host._get(key, "player").instance
                    if turn > 1 and (args.days_per_round or args.information):
                        day = (
                            DAYS[turn - 1]
                            if args.information
                            else (turn - 1) * args.days_per_round
                        )
                        app.commitments.advance(app.world, day)
                        journal.log(
                            "advance",
                            tick=day,
                            revision=app.world.head().version.revision,
                        )
                    req = host.request(key, "player")
                    view = {
                        "facts": plain(req.view.facts),
                        "messages": [plain(o.data) for o in req.observations],
                        "menu": [o.label for o in req.options],
                    }
                    (args.output / f"view-{turn}.json").write_text(
                        dump(view), encoding="utf8"
                    )
                    print("PLAYER", turn, dump(view["messages"]), flush=True)
                    if args.interactive:
                        print(dump(view["facts"]))
                        for i, label in enumerate(view["menu"], 1):
                            print(i, label)
                    while True:
                        raw = await read_player(args, turn)
                        if raw == "q":
                            break
                        try:
                            if raw == "w":
                                decision = Decision(
                                    req.request_id, req.view.token, "wait"
                                )
                            else:
                                decision = parse_action(req, raw)
                            break
                        except ValueError:
                            if not args.interactive:
                                raise
                            print("请按菜单输入编号以及需要的正文，或输入 w / q。")
                    if raw == "q":
                        break
                    host.respond(key, "player", decision)
                    await run(timeout=180)
        except BaseException as exc:
            journal.log("error", status=type(exc).__name__)
            raise
        finally:
            world = host._get(key, "player").instance.world
            (args.output / "world.json").write_bytes(world.export(world.head().version))
            host.close(key, "player")
    journal.log("cleanup", status="confirmed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument(
        "--days-per-round",
        type=int,
        default=0,
        help="Explicit simulation clock step (default paused)",
    )
    parser.add_argument("--installation", default="deepseek-harness-windows")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Enter M1 actions via stdin instead of player-N.txt files",
    )
    parser.add_argument("--information", action="store_true")
    args = parser.parse_args()
    if args.information and (args.days_per_round or args.rounds > len(DAYS)):
        parser.error("information uses its own calendar (up to 14 rounds)")
    if args.days_per_round < 0:
        parser.error("--days-per-round must be nonnegative")
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    asyncio.run(play(args))
