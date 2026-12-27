"""Trusted M2 operator commands; invoke with python -m moiraloom_server.worker."""

import argparse
import asyncio
import json
import os
import signal
from contextlib import AsyncExitStack
from dataclasses import asdict
from pathlib import Path

from .billing import Pricing
from .housing import HOUSING
from .lightweight import ChatClient
from .service import Service


async def execute(args):
    config = json.loads(args.config.read_text(encoding="utf8"))
    pricing = Pricing(**config["pricing"])
    async with AsyncExitStack() as stack:
        client = None
        if args.command in ("once", "run"):
            key = Path(os.environ["MODEL_KEY_FILE"]).read_text(encoding="utf8").strip()
            client = await stack.enter_async_context(
                ChatClient(
                    os.environ["MODEL_ENDPOINT"],
                    os.environ["MODEL_NAME"],
                    key,
                    max_tokens=pricing.max_output,
                )
            )
        service = Service(args.database, HOUSING, client, pricing, **config["limits"])
        stack.callback(service.close)
        if args.command == "once":
            ticket = await service.run_one()
            return asdict(ticket) if ticket else None
        if args.command == "run":
            stop = asyncio.Event()
            if os.name == "posix":
                for sig in (signal.SIGINT, signal.SIGTERM):
                    asyncio.get_running_loop().add_signal_handler(sig, stop.set)
            await service.run(stop)
            return "stopped"
        if args.command == "create":
            return service.create(args.owner, args.key)
        if args.command == "list":
            return service.list_worlds(args.owner)
        if args.command == "costs":
            return service.ledger.totals("owner", args.owner)
        if args.command == "wait":
            # No client token is persisted: the durable wait command is keyed by owner and seq.
            return service.wait(args.owner, args.game, args.seq, args.key)
        if args.command == "unblock":
            service.unblock(args.game)
            return "unblocked"
        service.change(args.owner, args.game, args.command)
        return service.status(args.owner, args.game)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument(
        "command",
        choices=(
            "create",
            "list",
            "costs",
            "wait",
            "once",
            "run",
            "pause",
            "resume",
            "archive",
            "unblock",
        ),
    )
    parser.add_argument("--owner")
    parser.add_argument("--key")
    parser.add_argument("--game")
    parser.add_argument("--seq", type=int)
    args = parser.parse_args()
    if args.command not in ("once", "run", "unblock") and not args.owner:
        parser.error("--owner required")
    if args.command in ("create", "wait") and not args.key:
        parser.error("--key required")
    if (
        args.command in ("pause", "resume", "archive", "unblock", "wait")
        and not args.game
    ):
        parser.error("--game required")
    if args.command == "wait" and args.seq is None:
        parser.error("--seq required")
    if args.command != "create" and not args.database.is_file():
        parser.error("missing database")
    if os.name == "posix":
        os.umask(0o077)
    print(json.dumps(asyncio.run(execute(args)), ensure_ascii=False))


if __name__ == "__main__":
    main()
