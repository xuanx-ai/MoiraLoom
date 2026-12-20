"""Run from the checkout with Python, no server or simulation clock required."""

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
from importlib.metadata import version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from moiraloom.world import WorldRef
from moiraloom.world.changes import AddRelation, ChangeSet, RemoveRelation
from scenarios import MAIN, property_market, supply, transfer, water


def run(case, backend, measure):
    if backend == "map":
        __import__("immutables")
    if measure:
        tracemalloc.start()
    t = time.perf_counter_ns()
    if case == "market":
        world = property_market(backend, 512)
    else:
        world = water(backend, 1 if case == "hotspot" else 64, 1024)
    seed = world.head()
    branches = [MAIN]
    if case == "branches":
        for i in range(1, 8):
            child = WorldRef("w1", f"branch{i}")
            world.fork(seed.version, child)
            branches.append(child)
    end = time.perf_counter_ns()
    if measure:
        initial = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
    timings = []
    for i in range(128):
        start = time.perf_counter_ns()
        root = world.head(branches[i % len(branches)])
        if case == "market":
            change = transfer(root, i)
        else:
            if case == "hotspot":
                old = root.relation(f"link{i}.0")
                change = ChangeSet(
                    root.version,
                    f"renew{i}",
                    (
                        RemoveRelation(old.relation_id),
                        AddRelation(
                            f"renewed{i}",
                            old.kind,
                            old.source,
                            old.target,
                            {"quota": 497, "public": True},
                        ),
                    ),
                )
            else:
                change = supply(root, (i * 73) % 1024, i)
        world.commit(change, events=({"kind": case, "seq": i},))
        timings.append(time.perf_counter_ns() - start)
    if measure:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    hashes = []
    for branch in branches:
        root = world.head(branch)
        count = 128 // len(branches)
        assert root.version.revision == count + int(branch == MAIN)
        if case == "market":
            assert root.component("broker", "balance").data["amount"] == 17800 * count
            assert (
                sum(
                    c.data["amount"]
                    for c in root.records("component")
                    if c.type_key == "balance"
                )
                == 512 * 950000
            )
        else:
            assert sum(c.data["units"] for c in root.records("component")) == (
                (1 if case == "hotspot" else 64) * 100000
            )
            assert (
                sum(r.data["quota"] for r in root.records("relation"))
                == 2048 * 500 - count * 3
            )
        hashes.append(hashlib.sha256(world.export(root.version)).hexdigest())
    assert world.read(seed.version) is seed
    raw = world.export(root.version)
    before = time.perf_counter_ns()
    restored = world.restore(raw)
    restore_ms = (time.perf_counter_ns() - before) / 1e6
    assert restored.version == root.version
    from moiraloom.world.snapshot import dump

    assert dump(restored, world.catalog) == raw
    return {
        "setup_ms": (end - t) / 1e6,
        "commits_s": 128e9 / sum(timings),
        "p95_ms": sorted(timings)[121] / 1e6,
        "restore_ms": restore_ms,
        "snapshot_bytes": len(raw),
        "digests": hashes,
        "peak_mib": peak / 1048576 if measure else None,
        "extra_mib": (peak - initial) / 1048576 if measure else None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--worker", nargs=3)
    args = parser.parse_args()
    if args.worker:
        case, backend, mode = args.worker
        print(json.dumps(run(case, backend, mode == "memory")))
        return
    rows = []
    for case in ("market", "branches", "hotspot"):
        expected = None
        for n in range(args.rounds + 1):
            mode = "memory" if n == args.rounds else "speed"
            for backend in ("bucket", "map") if n % 2 == 0 else ("map", "bucket"):
                cmd = [sys.executable, __file__, "--worker", case, backend, mode]
                row = json.loads(
                    subprocess.check_output(
                        cmd, env=dict(os.environ, PYTHONHASHSEED="41")
                    )
                )
                if expected is None:
                    expected = row["digests"]
                assert row["digests"] == expected
                rows.append(
                    dict(case=case, backend=backend, mode=mode, iteration=n, **row)
                )
    summary = []
    for case in ("market", "branches", "hotspot"):
        for backend in ("bucket", "map"):
            group = [r for r in rows if r["case"] == case and r["backend"] == backend]
            stats = {
                k: round(
                    statistics.median(r[k] for r in group if r["mode"] == "speed"), 3
                )
                for k in ("setup_ms", "commits_s", "p95_ms", "restore_ms")
            }
            summary.append(
                dict(
                    case=case,
                    backend=backend,
                    **stats,
                    extra_mib=round(group[-1]["extra_mib"], 3),
                    peak_mib=round(group[-1]["peak_mib"], 3),
                )
            )
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "immutables": version("immutables"),
                "rounds": args.rounds,
                "summary": summary,
                "rows": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
