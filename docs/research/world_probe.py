"""World selection probes. Run as a script in a fresh, isolated environment."""
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from statistics import median
import sys
import copy
import gc
import tracemalloc

import esper
import networkx as nx
import rustworkx as rx
import tcod.ecs
from immutables import Map


def relics_probe():
    from pydantic.dataclasses import dataclass
    from relics import World, Component, Edge
    from relics.persistence import save_relic, load_relic

    @dataclass(frozen=True)
    class Stock(Component):
        units: int

    @dataclass(frozen=True)
    class Supply(Edge):
        quota: int

    w = World()
    w.register_prefab("entity", {})
    a, b = w.spawn("entity"), w.spawn("entity")
    a.add_component(Stock(9))
    for quota in (2, 7):
        a.add_relationship(Supply(quota), b.id)
    out = a.get_relationships(Supply)
    assert len(out) == 1 and out[0][0].quota == 7
    assert len(b.get_incoming_relationships(Supply)) == 1
    with TemporaryDirectory() as directory:
        save_relic(w, "baseline", Path(directory))
        child = World()
        load_relic(child, "baseline", Path(directory), {"Stock": Stock}, {"Supply": Supply})
        clone = child.get_entity(a.id)
        assert clone.get_component(Stock).units == 9
        assert clone.get_relationships(Supply)[0][0].quota == 7
        child.remove(b.id)
        assert not clone.get_relationships(Supply)
        assert len(a.get_relationships(Supply)) == 1
    print("Relics: one edge, last value 7, JSON restored; child removal isolated")


def ecs():
    esper.switch_world("A")
    first = esper.create_entity(9)
    esper.switch_world("B")
    second = esper.create_entity(3)
    assert esper.component_for_entity(second, int) == 3
    esper.switch_world("A")
    assert esper.component_for_entity(first, int) == 9
    print("esper: contexts A and B ids", first, second)
    reg = tcod.ecs.Registry()
    a, b = reg["a"], reg["b"]
    b.components[int] = 9
    for quota in (2, 7):
        a.relation_components[int][b] = quota
    assert a.relation_components[int][b] == 7
    assert set(reg.Q.all_of(relations=[(int, b)])) == {a}
    b.clear()
    assert b in a.relation_components[int]
    print("tcod-ecs: one value 7, incoming reference survives target.clear()")


def graphs():
    graph = nx.MultiDiGraph()
    for key in ("first", "second"):
        graph.add_edge("a", "b", key=key, quota={"value": 2})
    assert graph.number_of_edges() == 2
    clone = graph.copy()
    clone["a"]["b"]["first"]["quota"]["value"] = 7
    assert graph["a"]["b"]["first"]["quota"]["value"] == 7
    independent = copy.deepcopy(graph)
    independent["a"]["b"]["first"]["quota"]["value"] = 4
    assert graph["a"]["b"]["first"]["quota"]["value"] == 7
    rw = rx.PyDiGraph(multigraph=True)
    a, b = rw.add_nodes_from(["a", "b"])
    rw.add_edge(a, b, 2)
    rw.add_edge(a, b, 7)
    assert rw.num_edges() == 2
    rw.remove_node(b)
    assert rw.num_edges() == 0
    new = rw.add_node("c")
    print("NetworkX: parallel edges, copy shares nested dict, deepcopy isolated")
    print("rustworkx: parallel edges, removed index", b, "next index", new)


def trial(kind, n, updates, measure=False):
    # Immutable integer keys and values. Retain every version.
    table = dict.fromkeys(range(n), 0)
    if kind == "hamt":
        table = Map(table)
    elif kind == "bucket":
        table = tuple({i: 0 for i in range(j, n, 64)} for j in range(64))
    history = [table]
    gc.collect()
    if measure:
        tracemalloc.start()
    start = perf_counter()
    for i in range(updates):
        k = (i * 7919) % n
        if kind == "dict":
            table = table.copy()
            table[k] = i + 1
        elif kind == "bucket":
            j = k % 64
            bucket = table[j].copy()
            bucket[k] = i + 1
            table = table[:j] + (bucket,) + table[j+1:]
        else:
            table = table.set(k, i + 1)
        history.append(table)
    elapsed = (perf_counter() - start) * 1000
    peak = None
    if measure:
        peak = tracemalloc.get_traced_memory()[1] / 1048576
        tracemalloc.stop()
    def get(t, k):
        return t[k % 64][k] if kind == "bucket" else t[k]
    for i in range(updates):
        k = (i * 7919) % n
        assert get(history[i], k) == 0 and get(table, k) == i + 1
    return elapsed, peak


if __name__ == "__main__":
    print(sys.version.split()[0])
    for pkg in ("esper", "tcod-ecs", "networkx", "rustworkx", "immutables"):
        print(pkg, version(pkg))
    ecs()
    graphs()
    if sys.version_info >= (3, 11):
        print("relics-ecs", version("relics-ecs"))
        relics_probe()
    for n in (1000, 20000):
        for kind in ("dict", "bucket", "hamt"):
            ms = median(trial(kind, n, 128)[0] for _ in range(5))
            peak = trial(kind, n, 128, True)[1]
            print(n, kind, f"{ms:.3f} ms {peak:.3f} MiB")
