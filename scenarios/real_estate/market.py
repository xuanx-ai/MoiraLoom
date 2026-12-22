"""Housing rules and initialization live outside the framework."""

from moiraloom import communication as comm
from moiraloom.contracts.codec import Codec
from moiraloom.contracts.schemas import Schemas
from moiraloom.host import Instance, Scenario
from moiraloom.visibility.policy import FeedbackDraft, OptionDraft
from moiraloom.world import Catalog, ComponentSpec, RelationSpec, World
from moiraloom.world.changes import (
    AddComponent,
    AddRelation,
    ChangeSet,
    CreateEntity,
    ReplaceComponent,
)

from . import trading

ROLES = ("A", "B", "S1", "S2", "S3", "S4", "S5", "M1", "M2")
HOMES = (
    ("阳光花园", 100, 90, 30, 12, "精装", 30, "S1"),
    ("阳光花园", 96, 85, 30, 12, "普通", 20, "S1"),
    ("湖畔公馆", 115, 105, 45, 5, "精装", 15, "S2"),
    ("城市家园", 82, 75, 20, 22, "老旧", 60, "S3"),
    ("城市家园", 89, 88, 25, 18, "普通", 30, "S4"),
    ("湖畔公馆", 98, 80, 45, 5, "毛坯", 90, "S5"),
)
LISTING = {
    "district": str,
    "price": int,
    "area": int,
    "commute": int,
    "age": int,
    "finish": str,
    "days": int,
}
AMOUNT = {"amount": int}
VIEW = {
    "homes": ({"id": str, "mine": bool, **LISTING},),
    "offers": ({"home": str, "buyer": str, "amount": int},),
    "context": str,
    "news": str,
}


def select(root, scope):
    role = scope.role_id
    homes = []
    offers = []
    for home in root.records("entity"):
        listing = root.component(home.entity_id, "listing")
        if listing is None:
            continue
        mine = bool(root.members("pair", "owns", role, home.entity_id))
        homes.append({"id": home.entity_id, "mine": mine, **listing.data})
        for rid in sorted(root.members("in", home.entity_id, "offer")):
            edge = root.relation(rid)
            if mine or edge.source == role:
                offers.append({"home": edge.target, "buyer": edge.source, **edge.data})
    return {
        **(trading.view(root, role) if root.entity("tx.clock") else {}),
        "homes": homes,
        "offers": offers,
        "context": root.component(role, "profile").data["context"],
        "news": "社交平台传闻：湖畔公馆附近可能修建地铁，尚未核实。",
    }


class MarketPolicy:
    def facts(self, ctx):
        if "current_day" in ctx.readonly_snapshot:
            return "market.v3", ctx.readonly_snapshot
        return (
            "market.v2" if "tick" in ctx.readonly_snapshot else "market.v1"
        ), ctx.readonly_snapshot

    def options(self, ctx, view):
        for home in view.facts["homes"]:
            key = home["id"]
            if "tick" not in view.facts and ctx.binding.scope.role_id in ("A", "B"):
                yield OptionDraft("offer", f"向 {key} 正式报价", "money.v1", key)
            if home["mine"]:
                yield OptionDraft("reprice", f"调整 {key} 挂牌价", "money.v1", key)

    def feedback(self, ctx, result):
        if result.status == "rejected" and result.reason in trading.DIAGNOSTICS:
            return FeedbackDraft(result.reason, result.data)
        return FeedbackDraft(
            {
                "accepted": "RECORDED",
                "refresh": "VIEW_CHANGED",
                "rejected": "NOT_AVAILABLE",
            }[result.status]
        )

    def observe(self, ctx, event):
        return None


def resolve(root, proposal):
    role = proposal.binding.scope.role_id
    home = proposal.target
    amount = proposal.validated_args["amount"]
    listing = root.component(home, "listing")
    if amount <= 0 or not listing:
        return None
    if proposal.kind == "offer" and role in ("A", "B") and not root.entity("tx.clock"):
        # Offers express intent. No loan approval, payment or title transfer here.
        op = AddRelation(proposal.request_id, "offer", role, home, {"amount": amount})
    elif proposal.kind == "reprice" and root.members("pair", "owns", role, home):
        op = ReplaceComponent(home, "listing", {**listing.data, "price": amount})
    else:
        return None
    return ChangeSet(root.version, proposal.request_id, (op,))


def build(
    ref,
    *,
    chat=False,
    backend="bucket",
    open_market=False,
    commitments=None,
    information=None,
    checked=False,
):
    tx = commitments
    if information and tx:
        tx.clock_participants = (information,)
    catalog = Catalog(
        {
            **(comm.COMPONENTS if chat else {}),
            **(tx.components if tx else {}),
            **(information.components if information else {}),
            "listing": ComponentSpec(LISTING),
            "profile": ComponentSpec({"context": str}),
        },
        {
            **(comm.RELATIONS if chat else {}),
            **(tx.relations if tx else {}),
            **(information.relations if information else {}),
            "owns": RelationSpec({}, target_requires=("listing",), max_in=1),
            "offer": RelationSpec(AMOUNT, parallel=True, target_requires=("listing",)),
        },
        constraints=((comm.validate,) if chat else ())
        + ((tx.validate,) if tx else ())
        + ((information.validate,) if information else ()),
    )
    world = World(catalog, ref, backend=backend)
    ops = []
    for role, context in zip(
        ROLES,
        (
            "自住。现金40万，潜在贷款60万。租约剩60天。中介 M1 称 H1 已有人出价93万，未核实。",
            "投资。可投资资金150万。",
            "计划换房。",
            "需要资金周转。",
            "考虑投资变现。",
            "准备异地工作。",
            "处置继承房产。",
            "资深中介，重视长期信誉。",
            "新中介，正在积累客户。",
        ),
        strict=True,
    ):
        if tx and role == "B":
            context = "投资。本局模拟账户90万元。"
        ops.extend(
            [CreateEntity(role), AddComponent(role, "profile", {"context": context})]
        )
    for i, (*fields, owner) in enumerate(HOMES, 1):
        home = f"H{i}"
        data = dict(zip(LISTING, fields, strict=True))
        data["price"] *= 10000
        ops.extend(
            [
                CreateEntity(home),
                AddComponent(home, "listing", data),
                AddRelation(f"title{i}", "owns", owner, home, {}),
            ]
        )
    communication = None
    if chat:
        contacts = {"M1": tuple(r for r in ROLES if r != "M1")}
        communication = comm.Communication(contacts, ("M1",))
        ops.extend(comm.channel_ops())
        for role in contacts["M1"]:
            ops.extend(
                comm.room_ops(
                    "dm-" + role, "direct", "私聊", {"M1": "member", role: "member"}
                )
            )
        if open_market:
            for buyer in ("A", "B"):
                for seller in ("S1", "S2", "S3", "S4", "S5"):
                    ops.extend(
                        comm.room_ops(
                            f"direct-{buyer}-{seller}",
                            "direct",
                            "私聊",
                            {buyer: "member", seller: "member"},
                        )
                    )
            for role in ROLES:
                if role not in ("M1", "M2"):
                    ops.extend(
                        comm.room_ops(
                            "broker-" + role,
                            "direct",
                            "私聊",
                            {"M2": "member", role: "member"},
                        )
                    )
        ops.extend(
            comm.room_ops("talk", "group", "H1 谈判群", {"M1": "owner", "A": "member"})
        )
        ops.extend(
            comm.room_ops(
                "news",
                "announcement",
                "市场公告",
                {r: "publisher" if r == "M1" else "reader" for r in ROLES},
            )
        )
    if tx:
        ops.extend(tx.initial())
        ops.extend(trading.balances(ROLES))
    if information:
        information.communication = communication
        ops.extend(information.rules.initial(ROLES))
    world.commit(ChangeSet(world.head().version, "init", ops))
    extra = {}
    if checked:
        home = dict(VIEW["homes"][0])
        home["earliest_delivery_day"] = home.pop("days")
        extra["market.v3"] = {
            **VIEW,
            **trading.TRADE_VIEW,
            "homes": (home,),
            "current_day": int,
        }
        extra.update({"receipt." + k: v for k, v in trading.DIAGNOSTICS.items()})
    codec = Codec(
        Schemas(
            {
                **(comm.SCHEMAS if chat else {}),
                **extra,
                "market.v1": VIEW,
                **(information.schemas if information else {}),
                **(
                    {"market.v2": {**VIEW, **trading.TRADE_VIEW}, **tx.schemas}
                    if tx
                    else {}
                ),
                "money.v1": AMOUNT,
                "receipt.RECORDED": {},
                "receipt.VIEW_CHANGED": {},
                "receipt.NOT_AVAILABLE": {},
            }
        )
    )

    def project(root, scope):
        facts = select(root, scope)
        if checked:
            facts["current_day"] = facts["tick"]
            for home in facts["homes"]:
                home["earliest_delivery_day"] = home.pop("days")
        if tx and not tx.allowed(root, scope.role_id):
            facts.update(agreements=[], available=0, held=0)
        return facts

    return Instance(
        world,
        ROLES,
        codec,
        MarketPolicy(),
        project,
        resolve,
        communication,
        tx,
        information,
    )


TRADE_MARKET = Scenario(
    "trade_market",
    "0.2",
    lambda ref: build(ref, chat=True, open_market=True, commitments=trading.service()),
)


MARKET = Scenario("real_estate", "0.1", build)

CHAT_MARKET = Scenario("real_estate_chat", "0.1", lambda ref: build(ref, chat=True))

OPEN_MARKET = Scenario(
    "open_market", "0.1", lambda ref: build(ref, chat=True, open_market=True)
)
