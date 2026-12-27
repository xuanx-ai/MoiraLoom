"""Linux wheel acceptance: run outside the repo with the package installed."""

import asyncio
import json
import resource
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from moiraloom_server.billing import Pricing
from moiraloom_server.housing import HOUSING
from moiraloom_server.service import Service


class Stub:
    model = "deterministic"
    max_tokens = 500

    async def complete(self, msgs):
        return '{"action":"wait"}', {
            "prompt_tokens": 100,
            "completion_tokens": 10,
            "prompt_cache_hit_tokens": 30,
        }


async def main(path):
    cfg = Pricing("test", 2, 1, 3, 500000, 500)
    opts = {"daily": 10**9, "per_game": 10**9, "per_owner": 10**9}
    c = path / "cfg.json"
    c.write_text(json.dumps({"pricing": asdict(cfg), "limits": opts}))
    db = path / "lab.db"

    def invoke(*args):
        return json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "moiraloom_server.worker",
                    str(db),
                    str(c),
                    *args,
                ]
            )
        )

    ids = {}
    for owner in "abc":
        g = invoke("create", "--owner", owner, "--key", "1")
        ids[owner] = g
        invoke("wait", "--owner", owner, "--game", g, "--seq", "0", "--key", "turn")
    t = time.monotonic()
    for n in range(14):
        s = Service(db, HOUSING, Stub(), cfg, **opts)
        if n:
            for o, g in ids.items():
                s.wait(o, g, 9 * n, str(n))
        turns = [await s.run_one() for _ in range(24)]
        assert "".join(t.owner for t in turns) == "abc" * 8
        assert await s.run_one() is None
        s.close()
    print(
        "duration",
        round(time.monotonic() - t, 3),
        "rss KiB",
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    for o in ids:
        w = invoke("list", "--owner", o)[0]
        bill = invoke("costs", "--owner", o)
        print(o, w["state"], w["seq"], bill)
        assert (
            w["seq"] == 126 and w["state"] == "FINISHED" and bill == {"SETTLED": 22400}
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(main(Path(tmp)))
