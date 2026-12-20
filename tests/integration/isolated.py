"""Run with Python -I -S: no user paths, site packages or Agent dependencies."""
import asyncio
import sys
from pathlib import Path

here = Path(__file__).resolve()
sys.path[:0] = [str(here.parents[2] / "src"), str(here.parent)]

from fixture_host import Host, event
from moiraloom.controllers.scripted import ScriptedController

assert sys.version_info >= (3, 10)
assert not any("site-packages" in p for p in sys.path)
host = Host()
host.issue(event())
receipt = asyncio.run(host.run(ScriptedController("water.inspect")))
assert receipt.status == "accepted" and len(host.commits) == 1
print(sys.version.split()[0], receipt.code)
