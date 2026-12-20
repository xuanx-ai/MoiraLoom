"""Acceptance criteria W01–W14, parameterized over both storage engines."""

import asyncio
import json
import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest

from moiraloom.contracts.codec import Codec
from moiraloom.contracts.internal import Binding, BoundProposal, Scope
from moiraloom.contracts.schemas import Schemas
from moiraloom.controllers.runner import Registry
from moiraloom.controllers.scripted import ScriptedController
from moiraloom.visibility.delivery import Delivery
from moiraloom.visibility.policy import FeedbackDraft, InternalResult, OptionDraft
from moiraloom.visibility.projector import Projector
from moiraloom.world import (
    Catalog,
    ComponentSpec,
    EdgeQuery,
    EntityQuery,
    RelationSpec,
    World,
    WorldError,
    WorldRef,
    projection_context,
)
from moiraloom.world.changes import (
    AddComponent,
    AddRelation,
    ChangeSet,
    CreateEntity,
    DeleteEntity,
    RemoveComponent,
    RemoveRelation,
    ReplaceComponent,
    ReplaceRelation,
)

from .scenarios import MAIN, property_market, supply, transfer, water


@pytest.fixture(params=["bucket", "map"])
def backend(request):
    if request.param == "map":
        pytest.importorskip("immutables")
    return request.param


def update(w, cause, *ops):
    return w.commit(ChangeSet(w.head().version, cause, ops)).root


def test_W01_scope_and_retired_ids(backend):
    w = World(Catalog({}, {}), MAIN, backend=backend)
    base = update(w, "create", CreateEntity("a"))
    child = w.fork(base.version, WorldRef("w1", "alt"))
    change = ChangeSet(child.version, "delete", (DeleteEntity("a"),))
    with pytest.raises(WorldError, match="STALE_BASE"):
        w.prepare(base, change)
    with pytest.raises(WorldError, match="INVALID_BRANCH"):
        w.fork(base.version, WorldRef("w2", "alt"))
    w.commit(change)
    assert w.head().entity("a") and not w.head(child.version.ref).entity("a")
    with pytest.raises(WorldError, match="ID_REUSED"):
        w.commit(
            ChangeSet(w.head(child.version.ref).version, "again", (CreateEntity("a"),))
        )


def test_W02_deep_immutability(backend):
    w = World(
        Catalog({"data": ComponentSpec({"nested": ({"n": int},)})}, {}),
        MAIN,
        backend=backend,
    )
    data = {"nested": [{"n": 1}]}
    base = update(w, "init", CreateEntity("a"), AddComponent("a", "data", data))
    child = w.fork(base.version, WorldRef("w1", "alt"))
    data["nested"][0]["n"] = 3
    update(w, "write", ReplaceComponent("a", "data", data))
    for root in (child, base):
        assert root.component("a", "data").data["nested"][0]["n"] == 1
        with pytest.raises(TypeError):
            root.component("a", "data").data["nested"][0]["n"] = 8
    assert w.head().component("a", "data").data["nested"][0]["n"] == 3


def test_W03_multiedge(backend):
    w = water(backend, clients=1)
    old = w.head()
    after = update(w, "unlink", RemoveRelation("link0.0"))
    for node, side in [("s0", "out"), ("c0", "in")]:
        q = EdgeQuery(node, side, "supplies")
        assert len(old.adjacent(q).items) == 2
        assert after.adjacent(q).items == (old.relation("link0.1"),)
    assert after.relation("link0.0") is None
    with pytest.raises(WorldError, match="ID_REUSED"):
        update(
            w,
            "reinsert",
            AddRelation(
                "link0.0", "supplies", "s0", "c0", {"quota": 1, "public": True}
            ),
        )


def test_W04_final_constraints(backend):
    w = World(
        Catalog(
            {"parent": ComponentSpec({})},
            {
                "contains": RelationSpec(
                    {}, source_requires=("parent",), acyclic=True, max_in=1
                )
            },
        ),
        MAIN,
        backend=backend,
    )
    base = update(
        w,
        "init",
        *(CreateEntity(e) for e in "abcd"),
        *(AddComponent(e, "parent", {}) for e in "abc"),
    )

    def link(x, y, rid=None):
        return AddRelation(rid or x + y, "contains", x, y, {})

    for error, ops in [
        ("CYCLE", (link("a", "b"), link("b", "c"), link("c", "a"))),
        ("ENDPOINT_TYPE", (link("d", "a"),)),
        ("DUPLICATE_PAIR", (link("a", "b"), link("a", "b", "dup"))),
        ("CARDINALITY", (link("a", "b"), link("c", "b"))),
        ("MISSING_ENDPOINT", (link("a", "z"),)),
        ("SELF_LOOP", (link("a", "a"),)),
    ]:
        with pytest.raises(WorldError, match=error):
            update(w, error, *ops)
        assert w.head() is base
    update(w, "ok", link("a", "b"))
    update(w, "swap", link("a", "b", "new"), RemoveRelation("ab"))


def test_W05_delete_policy(backend):
    w = water(backend)
    with pytest.raises(WorldError, match="DELETE_RESTRICTED"):
        update(w, "del", DeleteEntity("c1"))
    with pytest.raises(WorldError, match="ENDPOINT_TYPE"):
        update(w, "remove", RemoveComponent("s0", "stock"))
    w = World(
        Catalog({}, {"f": RelationSpec({}, on_delete="detach", self_loop=True)}),
        MAIN,
        backend=backend,
    )
    update(
        w,
        "i",
        CreateEntity("a"),
        CreateEntity("b"),
        AddRelation("x", "f", "a", "b", {}),
        AddRelation("y", "f", "b", "b", {}),
        AddRelation("z", "f", "b", "a", {}),
    )
    final = update(w, "d", DeleteEntity("b"))
    assert (
        not list(final.records("relation")) and not final.adjacent(EdgeQuery("a")).items
    )
    assert not final.members("pair", "f", "b", "b")


def test_W06_sale_rollback(backend):
    w = property_market(backend)
    before = w.head()
    sale = transfer(before)
    for index in range(len(sale.operations) + 1):
        ops = list(sale.operations)
        ops.insert(index, RemoveRelation("no-such-edge"))
        with pytest.raises(WorldError, match="NOT_FOUND"):
            w.commit(replace(sale, operations=ops))
        assert w.head() is before
    with pytest.raises(WorldError, match="OWNER_REQUIRED"):
        update(w, "bad", RemoveRelation("old0"))
    with pytest.raises(WorldError, match="NEGATIVE_BALANCE"):
        w.commit(
            replace(
                sale,
                operations=(
                    *sale.operations[:-1],
                    ReplaceComponent("broker", "balance", {"amount": -1}),
                ),
            )
        )
    assert w.head() is before and before.relation("old0")
    after = w.commit(sale).root
    assert after.version.revision == before.version.revision + 1
    assert after.adjacent(EdgeQuery("house0", "in")).items[0].source == "buyer0"
    balances = [
        after.component(name, "balance").data["amount"]
        for name in ("buyer0", "seller0", "broker")
    ]
    assert balances == [60000, 872200, 17800] and sum(balances) == 950000


def test_W07_competing_writers(backend):
    gate = Barrier(2, timeout=5)

    def sync(root, affected):
        gate.wait()

    w = World(Catalog({}, {}, constraints=[sync]), MAIN, backend=backend)
    version = w.head().version

    def write(name):
        try:
            w.commit(ChangeSet(version, name, (CreateEntity(name),)))
            return "ok"
        except WorldError as e:
            return str(e)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, "ab")) == ["STALE_BASE", "ok"]
    assert len(w.head().select(EntityQuery()).items) == 1


def test_W08_replay_and_authorization(backend):
    w = property_market(backend)
    change = transfer(w.head())
    binding = Binding(Scope("w1", "main", "seller"), "p", "c", 1)
    p = BoundProposal(
        binding, change.cause, change.base.revision, 1, "accept", "house0", {}
    )
    live = {binding}

    def submit(proposal):
        return w.commit(
            change,
            proposal=proposal,
            authorize=lambda req: req.binding in live,
            events=({"type": "sold"},),
        )

    def deliver(result):
        raise ConnectionError

    with pytest.raises(ConnectionError):
        deliver(submit(p))
    current = w.head()
    assert submit(p).root is current and current.version.revision == 2
    with pytest.raises(WorldError, match="KEY_CONFLICT"):
        submit(replace(p, target="house1"))
    live.clear()
    with pytest.raises(WorldError, match="BINDING_REVOKED"):
        submit(p)
    assert w.head() is current


def test_W09_load_migration(backend):
    w = water(backend)
    data = w.export(w.head().version)
    restored = World.from_snapshot(w.catalog, data, backend=backend)
    assert restored.export(restored.head().version) == data
    assert restored.head().adjacent(EdgeQuery("s0")) == w.head().adjacent(
        EdgeQuery("s0")
    )
    bad = json.loads(data)
    del bad["manifest"]
    with pytest.raises(WorldError):
        w.restore(json.dumps(bad))
    assert w.export(w.head().version) == data
    new = Catalog(
        {"stock": ComponentSpec({"litres": int}, 2)},
        w.catalog.relations,
        migrations={("stock", 1): lambda d: {"litres": d["units"]}},
    )
    migrated = World.from_snapshot(new, data, backend=backend)
    assert migrated.head().component("s0", "stock").data["litres"] == 100000
    with pytest.raises(WorldError, match="MISSING_MIGRATION"):
        World.from_snapshot(
            Catalog(new.components, new.relations), data, backend=backend
        )


def test_W10_order_and_branch(backend):
    w = water(backend)
    parent = w.head()
    child = w.fork(parent.version, WorldRef("w1", "copy"))
    w.commit(supply(parent, 0, 0))
    w.commit(supply(child, 1, 1))
    assert w.head().component("c1", "stock").data["units"] == 0
    assert w.head(child.version.ref).component("c0", "stock").data["units"] == 0
    assert child.parent_version == parent.version
    path = Path(__file__).resolve()
    code = (
        "from scenarios import water;from moiraloom.world import EntityQuery;"
        f"w=water('{backend}',clients=12);"
        "print([x.entity_id for x in w.head().select(EntityQuery()).items]);"
        "print(w.export(w.head().version))"
    )
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join([str(path.parent), str(path.parents[2] / "src")]),
    )
    outputs = [
        subprocess.check_output(
            [sys.executable, "-c", code], env=dict(env, PYTHONHASHSEED=seed)
        )
        for seed in ("1", "42")
    ]
    assert outputs[0] == outputs[1]


class WaterPolicy:
    def facts(self, ctx):
        return "water.view", ctx.readonly_snapshot

    def options(self, ctx, view):
        return (OptionDraft("take", "Request supply", "empty", "c0"),)

    def feedback(self, ctx, result):
        return FeedbackDraft("OK" if result.status == "accepted" else "NOT_AVAILABLE")

    def observe(self, ctx, event):
        return None


def selector(root, scope):
    # Follow only public edges before counting, paginating or exploring paths.
    result = root.reachable(
        scope.role_id, kind="supplies", allow=lambda e: e.data["public"]
    )
    assert not result.truncated
    clients = sorted(e.entity_id for e in result.items)
    return {"first": clients[:1], "pages": len(clients)}


def prepare_actor(root):
    codec = Codec(
        Schemas(
            {
                "water.view": {"first": (str,), "pages": int},
                "empty": {},
                "receipt.OK": {},
                "receipt.NOT_AVAILABLE": {},
            }
        )
    )
    registry = Registry(codec)
    projector = Projector(WaterPolicy(), codec)
    binding = Binding(Scope("w1", "main", "s0"), "principal", "agent", 1)
    registry.bind(binding, 1)
    ctx = projection_context(root, binding, 1, (), selector)
    delivery = Delivery(binding, 1)
    request, targets = projector.project(ctx, [], delivery)
    registry.register(ctx, request, targets)
    return registry, projector, binding, ctx, delivery, request


def test_W11_hidden_paths(backend):
    visible = []
    for hidden in (False, True):
        w = water(backend)
        if hidden:
            update(
                w,
                "secret",
                CreateEntity("c-1"),
                AddComponent("c-1", "stock", {"units": 700}),
                AddRelation(
                    "hidden", "supplies", "s0", "c-1", {"quota": 2, "public": False}
                ),
                AddRelation(
                    "secret-path", "supplies", "c-1", "s0", {"quota": 3, "public": True}
                ),
                ReplaceComponent("c0", "stock", {"units": 44}),
            )
        reg, proj, _b, ctx, d, r = prepare_actor(w.head())
        response = proj.receipt(
            ctx, d, r.request_id, InternalResult("rejected", str(hidden), {})
        )
        data = json.loads(reg.codec.encode(r))
        data.pop("request_id")
        data["view"].pop("token")
        for option in data["options"]:
            option.pop("id")
        visible.append((data, response.code, response.detail))
    assert visible[0] == visible[1]
    assert visible[0][0]["view"]["facts"] == {"first": ["c0"], "pages": 2}


def test_W12_scan_oracle(backend):
    rng = random.Random(917)
    w = World(
        Catalog(
            {"t": ComponentSpec({"n": int})},
            {"r": RelationSpec({"n": int}, parallel=True, on_delete="detach")},
        ),
        MAIN,
        backend=backend,
    )
    update(w, "start", *(CreateEntity(str(i)) for i in range(8)))
    seen = set()
    for n in range(180):
        root = w.head()
        nodes = [e.entity_id for e in root.records("entity")]
        edges = list(root.records("relation"))
        x, y = rng.sample(nodes, 2)
        ops = [CreateEntity(f"x{n}"), AddRelation(f"e{n}", "r", x, y, {"n": n})]
        if len(nodes) > 4:
            ops.append(DeleteEntity(x))
        if root.component(x, "t"):
            ops.extend([ReplaceComponent(x, "t", {"n": n}), RemoveComponent(x, "t")])
        else:
            ops.append(AddComponent(x, "t", {"n": n}))
        if edges:
            edge = rng.choice(edges)
            ops.extend(
                [
                    ReplaceRelation(edge.relation_id, {"n": n}),
                    RemoveRelation(edge.relation_id),
                ]
            )
        op = rng.choice(ops)
        seen.add(type(op))
        after = update(w, f"x{n}", op)
        actual = after.select(EntityQuery(all_of=("t",))).items
        expected = tuple(
            e for e in after.records("entity") if after.component(e.entity_id, "t")
        )
        assert actual == expected
        edges = list(after.records("relation"))
        for node in after.records("entity"):
            for side in ("in", "out", "both"):
                page = after.adjacent(EdgeQuery(node.entity_id, side, "r"))
                assert list(page.items) == [
                    e
                    for e in edges
                    if (side != "in" and e.source == node.entity_id)
                    or (side != "out" and e.target == node.entity_id)
                ]
    assert len(seen) == 8
    page = w.head().select(EntityQuery(limit=1))
    assert page.truncated
    following = w.head().select(EntityQuery(limit=1, cursor=page.cursor))
    assert following.items[0].entity_id > page.items[0].entity_id
    update(w, "another", CreateEntity("last"))
    with pytest.raises(WorldError, match="STALE_CURSOR"):
        w.head().select(EntityQuery(cursor=page.cursor))


def test_W13_controller_bridge(backend):
    for withdraw in (False, True):
        w = water(backend)
        before = w.head()
        reg, projector, b, ctx, d, r = prepare_actor(before)
        asyncio.run(reg.invoke(b, r.request_id, ScriptedController("take")))
        proposal = reg.submit(b, r.request_id)
        assert proposal.target == "c0"
        change = replace(supply(before, 0, 0), cause=proposal.request_id)
        checks = []

        def live(p, checks=checks, withdraw=withdraw, reg=reg, b=b, ctx=ctx):
            checks.append(p)
            if withdraw and len(checks) == 2:
                reg.revoke(b)
            return (
                reg.is_current(p.binding) and ctx.policy_revision == p.policy_revision
            )

        if withdraw:
            with pytest.raises(WorldError, match="BINDING_REVOKED"):
                w.commit(change, proposal=proposal, authorize=live)
            assert w.head() is before and len(checks) == 2
        else:
            result = w.commit(change, proposal=proposal, authorize=live)
            assert result.root.component("c0", "stock").data["units"] == 3
            receipt = projector.receipt(
                ctx, d, r.request_id, InternalResult("accepted", "", {})
            )
            reg.complete(proposal, receipt)
            assert receipt.code == "OK"


def test_W14_domain_independence(backend):
    for maker, rule in [
        (water, lambda r: supply(r, 0, 1)),
        (property_market, transfer),
    ]:
        w = maker(backend)
        prepared = w.prepare(w.head(), rule(w.head()))
        assert prepared.version.revision == 2 and w.head().version.revision == 1
        assert w.commit(rule(w.head())).root.version == prepared.version
    if backend == "bucket":
        path = Path(__file__).resolve()
        program = f"import sys;sys.path[:0]=[{str(path.parent)!r},{str(path.parents[2] / 'src')!r}];"
        program += (
            "from scenarios import *;w=water('bucket');w.commit(supply(w.head(),0,0));"
        )
        program += "m=property_market('bucket');m.commit(transfer(m.head()))"
        subprocess.run([sys.executable, "-I", "-S", "-c", program], check=True)


def test_bounded_traversal_and_cross_backend_restore(backend):
    world = water(backend, clients=3)
    root = world.head()
    short = root.reachable("s0", allow=lambda edge: True, limit=1)
    assert short.truncated and len(short.items) == 1
    assert not root.reachable("s0", allow=lambda edge: False, limit=1).truncated
    if backend == "map":
        raw = world.export(root.version)
        copy = World.from_snapshot(world.catalog, raw, backend="bucket")
        assert copy.export(root.version) == raw
        assert copy.head().adjacent(EdgeQuery("s0")) == root.adjacent(EdgeQuery("s0"))
