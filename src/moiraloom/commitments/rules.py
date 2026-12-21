"""Plan one atomic change, coalescing writes before passing them to World."""

from dataclasses import asdict

from ..world.changes import (
    AddComponent,
    AddRelation,
    ChangeSet,
    CreateEntity,
    RemoveRelation,
    ReplaceComponent,
)
from .model import CLOCK, get, require, rows


def title(root, asset, owner):
    edges = root.members("in", asset, "owns")
    require(len(edges) == 1, "CANNOT_MATCH")
    edge = root.relation(next(iter(edges)))
    require(edge.source == owner, "CANNOT_MATCH")
    return edge


class Batch:
    def __init__(self, root, actor, rid):
        self.root = root
        self.actor = actor
        self.rid = rid
        self.clock = dict(get(root, CLOCK, CLOCK))
        self.ops = []
        self.changes = {}
        self.events = []
        self.oid = ""

    def read(self, i, key):
        if (i, key) in self.changes:
            return self.changes[i, key]
        return get(self.root, i, key)

    def put(self, i, key, **data):
        self.changes[i, key] = data

    def update(self, i, key, **data):
        self.changes[i, key] = {**self.read(i, key), **data}

    def new(self, i, key, **data):
        self.ops.append(CreateEntity(i))
        self.put(i, key, **data)

    def event(self, oid, kind):
        self.clock["seq"] += 1
        eid = f"tx.e{self.clock['seq']}"
        self.events.append(eid)
        self.new(
            eid,
            "tx.event",
            seq=self.clock["seq"],
            kind=kind,
            actor=self.actor,
            offer=oid,
            audience=self.read(oid, "tx.offer")["parties"],
            tick=self.clock["tick"],
            op_id=self.rid,
        )

    def finish(self):
        self.put(CLOCK, CLOCK, **self.clock)
        for (i, key), data in self.changes.items():
            op = ReplaceComponent if self.root.component(i, key) else AddComponent
            self.ops.append(op(i, key, data))
        return ChangeSet(self.root.version, self.rid, tuple(self.ops))

    def propose(self, t, target, args, plan, previous=None):
        now = self.clock["tick"]
        required = tuple(sorted(set(plan.required)))
        require(self.actor in required and len(required) == len(plan.required))
        require(len(required) == 1 if t.unilateral else len(required) > 1)
        # Zero means no deadline. Timed and timeless templates share one state machine.
        require(
            plan.legs
            and (plan.due == 0 or now < plan.due)
            and (not plan.condition_by or now < plan.condition_by < plan.due),
            "INVALID_TERMS",
        )
        require(
            plan.expires == 0 or now < plan.expires <= (plan.condition_by or plan.due),
            "INVALID_TERMS",
        )
        parties = set(required)
        for leg in plan.legs:
            require(
                leg.debtor in required
                and leg.creditor != leg.debtor
                and (t.unilateral or leg.creditor in required)
            )
            require(
                leg.kind in ("asset", "balance", "task")
                and 0 < leg.quantity < 2**53
                and (leg.kind == "balance" or leg.quantity == 1),
                "INVALID_TERMS",
            )
            parties.add(leg.creditor)
        require(all(self.root.entity(i) for i in parties))
        oid = f"tx.o{self.clock['seq'] + 1}"
        self.oid = oid
        seq = 1
        thread = oid
        if previous:
            old = get(self.root, previous, "tx.offer")
            require(
                required == old["required"] and tuple(sorted(parties)) == old["parties"]
            )
            require(
                tuple(l.resource for l in plan.legs)
                == tuple(l["resource"] for l in old["legs"])
            )
            seq = old["seq"] + 1
            thread = old["thread"]
            self.update(previous, "tx.offer", state="SUPERSEDED")
            self.event(previous, "SUPERSEDED")
        self.new(
            oid,
            "tx.offer",
            seq=seq,
            thread=thread,
            author=self.actor,
            state="OPEN",
            created=now,
            template=t.key,
            target=target,
            parties=tuple(sorted(parties)),
            required=required,
            expires=plan.expires,
            due=plan.due,
            condition_by=plan.condition_by,
            legs=tuple(map(asdict, plan.legs)),
        )
        self.put(oid, t.key, **args)
        if previous:
            self.ops.append(AddRelation(oid + ".prev", "tx.revises", oid, previous, {}))
        self.event(oid, "OFFER_OPENED")
        self.consent(oid, set())

    def consent(self, oid, signed):
        offer = self.read(oid, "tx.offer")
        require(self.actor not in signed)
        self.ops.append(
            AddRelation(
                f"{oid}.c{len(signed)}",
                "tx.consent",
                self.actor,
                oid,
                {"tick": self.clock["tick"], "op_id": self.rid},
            )
        )
        if signed | {self.actor} != set(offer["required"]):
            if signed:
                self.event(oid, "CONSENT_RECORDED")
            return
        blocked = bool(offer["condition_by"])
        self.update(oid, "tx.offer", state="MATCHED")
        self.put(
            oid,
            "tx.agreement",
            state="CONDITIONAL" if blocked else "ACTIVE",
            formed=self.clock["tick"],
            condition="PENDING" if blocked else "MET",
        )
        locked = set()
        for slot, leg in enumerate(offer["legs"]):
            i = f"{oid}.d{slot}"
            state = "PREPARED" if leg["kind"] == "balance" else "READY"
            self.new(
                i,
                "tx.duty",
                offer=oid,
                slot=slot,
                done=0,
                state="BLOCKED" if blocked else state,
                **leg,
            )
            asset = leg["resource"]
            if leg["kind"] == "asset":
                title(self.root, asset, leg["debtor"])
                require(
                    asset not in locked
                    and not self.root.members("in", asset, "tx.locks"),
                    "CANNOT_MATCH",
                )
                locked.add(asset)
                self.ops.append(AddRelation(i + ".lock", "tx.locks", i, asset, {}))
            elif leg["kind"] == "balance":
                a = self.read(asset, "tx.balance")
                require(
                    a["owner"] == leg["debtor"]
                    and a["unit"] == leg["unit"]
                    and a["total"] - a["held"] >= leg["quantity"],
                    "CANNOT_MATCH",
                )
                self.destination(leg)
                self.update(asset, "tx.balance", held=a["held"] + leg["quantity"])
            else:
                continue
            self.put(i, "tx.hold", state="ACTIVE")
        self.event(oid, "AGREEMENT_FORMED")
        if not blocked:
            self.try_settle(oid)

    def destination(self, d):
        for i, a in rows(self.root, "tx.balance"):
            if (a["owner"], a["unit"]) == (d["creditor"], d["unit"]):
                return i
        require(False, "CANNOT_MATCH")

    def group(self, oid):
        for slot in range(len(self.read(oid, "tx.offer")["legs"])):
            i = f"{oid}.d{slot}"
            yield i, self.read(i, "tx.duty")

    def condition(self, oid, met):
        require(self.read(oid, "tx.agreement")["state"] == "CONDITIONAL")
        if not met:
            self.update(oid, "tx.agreement", condition="FAILED")
            self.close(oid, "CANCELLED")
            return
        self.update(oid, "tx.agreement", condition="MET", state="ACTIVE")
        for i, d in self.group(oid):
            self.update(
                i, "tx.duty", state="PREPARED" if d["kind"] == "balance" else "READY"
            )
        self.event(oid, "CONDITION_MET")
        self.try_settle(oid)

    def proof(self, i, evidence):
        d = self.read(i, "tx.duty")
        oid = d["offer"]
        due = self.read(oid, "tx.offer")["due"]
        require(d["state"] == "READY" and (not due or self.clock["tick"] < due))
        self.put(
            i, "tx.proof", issuer=self.actor, tick=self.clock["tick"], evidence=evidence
        )
        self.update(i, "tx.duty", state="PREPARED")
        self.event(oid, "VERIFIED")
        self.try_settle(oid)

    def try_settle(self, oid):
        if all(d["state"] == "PREPARED" for _, d in self.group(oid)):
            self.close(oid, "FULFILLED")

    def close(self, oid, state):
        settle = state == "FULFILLED"
        self.update(oid, "tx.agreement", state=state)
        moved = set()
        for i, d in self.group(oid):
            failed = state == "BREACHED" and d["state"] == "READY"
            self.update(
                i,
                "tx.duty",
                state="DONE" if settle else "BREACHED" if failed else "CANCELLED",
                done=d["quantity"] if settle else 0,
            )
            if d["kind"] == "task":
                continue
            self.update(i, "tx.hold", state="CONSUMED" if settle else "RELEASED")
            asset = d["resource"]
            if d["kind"] == "asset":
                self.ops.append(RemoveRelation(i + ".lock"))
                if settle:
                    edge = title(self.root, asset, d["debtor"])
                    self.ops.extend(
                        (
                            RemoveRelation(edge.relation_id),
                            AddRelation(
                                i + ".title",
                                "owns",
                                d["creditor"],
                                asset,
                                edge.data,
                                edge.schema_version,
                            ),
                        )
                    )
                    moved.add(asset)
            else:
                a = self.read(asset, "tx.balance")
                n = d["quantity"]
                self.update(
                    asset,
                    "tx.balance",
                    held=a["held"] - n,
                    total=a["total"] - (n if settle else 0),
                )
                if settle:
                    dest = self.destination(d)
                    total = self.read(dest, "tx.balance")["total"] + n
                    require(total < 2**53, "CANNOT_MATCH")
                    self.update(dest, "tx.balance", total=total)
        self.event(oid, "SETTLED" if settle else state)
        if moved:
            for other, o in rows(self.root, "tx.offer"):
                if (
                    other != oid
                    and o["state"] == "OPEN"
                    and any(
                        l["kind"] == "asset" and l["resource"] in moved
                        for l in o["legs"]
                    )
                ):
                    self.update(other, "tx.offer", state="INVALIDATED")
                    self.event(other, "INVALIDATED")
