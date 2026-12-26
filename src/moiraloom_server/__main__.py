"""Trusted CLI for validating single-world steps. No user-facing network service."""

import argparse
import asyncio
import json
import os
from contextlib import closing
from pathlib import Path

from moiraloom.contracts.codec import plain
from moiraloom.contracts.messages import Decision

from .game import Game
from .housing import HOUSING
from .lightweight import ChatClient
from .storage import Saves


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("command", choices=["create", "status", "wait", "step"])
    parser.add_argument("--owner", required=True)
    parser.add_argument("--game")
    parser.add_argument("--seq", type=int)
    args = parser.parse_args()
    if (args.command == "create") == bool(args.game):
        parser.error("supply --game except when creating")
    if args.command in {"wait", "step"} and args.seq is None:
        parser.error("supply --seq for changes")
    if args.command != "create" and not args.database.is_file():
        parser.error("missing save database")
    if os.name == "posix":
        os.umask(0o077)
    with closing(Saves(args.database)) as store:
        game = (
            Game.restore(store, HOUSING, args.owner, args.game)
            if args.game
            else Game.create(store, HOUSING, args.owner)
        )
        try:
            if args.command == "wait":
                req = game.request()
                game.respond(args.seq, Decision(req.request_id, req.view.token, "wait"))
            if args.command == "step":
                asyncio.run(infer(game, args.seq))
            print(
                json.dumps(
                    {
                        "game": game.id,
                        "seq": game.seq,
                        "next_role": game.next_role,
                        "round": game.round_no if game.next_role else None,
                        "last_code": game.state["last"]["receipt"]["code"]
                        if game.state["last"]
                        else None,
                        "ref": plain(game.checkpoint().ref),
                    }
                )
            )
        finally:
            game.close()


async def infer(game, seq):
    secret = Path(os.environ["MODEL_KEY_FILE"]).read_text(encoding="utf8").strip()
    async with ChatClient(
        os.environ["MODEL_ENDPOINT"], os.environ["MODEL_NAME"], secret
    ) as client:
        await game.step(seq, client)


if __name__ == "__main__":
    main()
