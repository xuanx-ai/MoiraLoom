"""Deterministic domain fixtures shared by acceptance and workload tests."""

from moiraloom.world import (
    Catalog,
    ComponentSpec,
    EdgeQuery,
    RelationSpec,
    World,
    WorldError,
    WorldRef,
)
from moiraloom.world.changes import (
    AddComponent,
    AddRelation,
    ChangeSet,
    CreateEntity,
    RemoveRelation,
    ReplaceComponent,
    ReplaceRelation,
)

MAIN = WorldRef("w1", "main")


def require_owner(root, affected):
    for eid in affected:
        if root.component(eid, "asset") and len(root.members("in", eid, "owns")) != 1:
            raise WorldError("OWNER_REQUIRED")
        balance = root.component(eid, "balance")
        if balance and balance.data["amount"] < 0:
            raise WorldError("NEGATIVE_BALANCE")


def property_market(backend, count=1):
    catalog = Catalog(
        {
            "asset": ComponentSpec({"price": int}),
            "balance": ComponentSpec({"amount": int}),
        },
        {
            "owns": RelationSpec(
                {}, source_requires=("balance",), target_requires=("asset",), max_in=1
            )
        },
        constraints=(require_owner,),
    )
    world = World(catalog, MAIN, backend=backend)
    ops = [CreateEntity("broker"), AddComponent("broker", "balance", {"amount": 0})]
    for i in range(count):
        for role, amount in [("seller", 0), ("buyer", 950000)]:
            name = f"{role}{i}"
            ops += [
                CreateEntity(name, (role,)),
                AddComponent(name, "balance", {"amount": amount}),
            ]
        ops += [
            CreateEntity(f"house{i}", ("listing",)),
            AddComponent(f"house{i}", "asset", {"price": 890000}),
            AddRelation(f"old{i}", "owns", f"seller{i}", f"house{i}", {}),
        ]
    world.commit(ChangeSet(world.head().version, "seed", ops))
    return world


def transfer(root, i=0):
    house = f"house{i}"
    price = root.component(house, "asset").data["price"]
    (owner,) = root.adjacent(EdgeQuery(house, "in", "owns")).items
    buyer = f"buyer{i}"
    if owner.source == buyer:
        raise WorldError("ALREADY_SOLD")
    fee = price * 2 // 100
    ops = [
        RemoveRelation(owner.relation_id),
        AddRelation(f"new{i}", "owns", buyer, house, {}),
    ]
    for party, delta in [(buyer, -price), (owner.source, price - fee), ("broker", fee)]:
        total = root.component(party, "balance").data["amount"] + delta
        ops.append(ReplaceComponent(party, "balance", {"amount": total}))
    return ChangeSet(root.version, f"sale{i}", ops)


def nonnegative(root, affected):
    for eid in affected:
        tank = root.component(eid, "stock")
        if tank and tank.data["units"] < 0:
            raise WorldError("LOW_STOCK")


def water(backend, stations=1, clients=2):
    catalog = Catalog(
        {"stock": ComponentSpec({"units": int})},
        {
            "supplies": RelationSpec(
                {"quota": int, "public": bool},
                parallel=True,
                source_requires=("stock",),
                target_requires=("stock",),
            )
        },
        constraints=(nonnegative,),
    )
    w = World(catalog, MAIN, backend=backend)
    ops = []
    for j in range(stations):
        ops += [
            CreateEntity(f"s{j}", ("station",)),
            AddComponent(f"s{j}", "stock", {"units": 100000}),
        ]
    for i in range(clients):
        ops += [
            CreateEntity(f"c{i}", ("client",)),
            AddComponent(f"c{i}", "stock", {"units": 0}),
        ]
        for k in (0, 1):
            ops.append(
                AddRelation(
                    f"link{i}.{k}",
                    "supplies",
                    f"s{i % stations}",
                    f"c{i}",
                    {"quota": 500, "public": k == 0},
                )
            )
    w.commit(ChangeSet(w.head().version, "seed", ops))
    return w


def supply(root, i, sequence):
    customer = f"c{i}"
    edges = root.adjacent(EdgeQuery(customer, "in", "supplies")).items
    edge = edges[sequence % 2]
    if edge.data["quota"] < 3:
        raise WorldError("LOW_QUOTA")
    ops = [
        ReplaceRelation(
            edge.relation_id, {**edge.data, "quota": edge.data["quota"] - 3}
        )
    ]
    for eid, delta in ((edge.source, -3), (edge.target, 3)):
        current = root.component(eid, "stock").data["units"]
        ops.append(ReplaceComponent(eid, "stock", {"units": current + delta}))
    return ChangeSet(root.version, f"supply{sequence}", ops)
