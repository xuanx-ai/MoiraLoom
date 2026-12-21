"""Acceptance matrix for transaction-commitment-architecture.zh-CN.md."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    rule,
    run_state_machine_as_test,
)

from moiraloom.commitments import CommitmentService, Leg, Plan, Template
from moiraloom.commitments.model import CLOCK, get, rows
from moiraloom.commitments.service import signed
from moiraloom.contracts.internal import Binding, BoundProposal, Scope
from moiraloom.contracts.messages import Decision
from moiraloom.host import WorldManager
from moiraloom.world import World, WorldError, WorldRef
from moiraloom.world.changes import (
    AddRelation,
    ChangeSet,
    DeleteEntity,
    RemoveRelation,
    ReplaceComponent,
)
from scenarios.real_estate.market import TRADE_MARKET, build
from scenarios.real_estate.trading import PURCHASE, historical_offers, view

REF = WorldRef("town", "main")
TERMS = {
    "amount": 850000,
    "unit": "CNY",
    "payment_mode": "cash",
    "expires": 4,
    "delivery_by": 31,
}


def example_templates():
    def expand(root, author, target, args):
        task = Leg("task", "B", "A", "report")
        if target == "promise":
            return Plan(("B",), (task,), 8)
        if target == "swap":
            return Plan(
                ("S1", "S4"),
                (Leg("asset", "S1", "S4", "H1"), Leg("asset", "S4", "S1", "H5")),
                8,
                3,
            )
        if target == "team":
            return Plan(
                ("B", "S4", "A"), (task, Leg("task", "S4", "A", "deliver")), 8, 3
            )
        money = Leg("balance", "B", "A", "cash.B", 60, "CNY")
        if target == "double":
            return Plan(("B", "A"), (money, money, task), 8, 3)
        return Plan(("B", "A"), (money, task), 8, 3, 5)

    def verify(root, d, evidence):
        if d["kind"] == "asset":
            return evidence == "release"
        return evidence == "fact" and bool(root.members("pair", "owns", "B", "H2"))

    return [
        Template(
            "example.v1",
            {},
            lambda r, a: {"B": ["team", "double", "conditional"], "S1": ["swap"]}.get(
                a, ()
            ),
            expand,
            verify,
        ),
        Template(
            "promise.v1",
            {},
            lambda r, a: ["promise"] if a == "B" else [],
            expand,
            verify,
            True,
        ),
    ]


class Game:
    def __init__(self, backend, **kw):
        self.s = CommitmentService([PURCHASE, *example_templates()], **kw)
        self.w = build(REF, backend=backend, commitments=self.s).world
        self.n = 0
        self.ref = REF

    @property
    def root(self):
        return self.w.head(self.ref)

    def cmd(self, actor, kind, target, args=None):
        self.n += 1
        b = Binding(Scope(self.ref.world_id, self.ref.branch_id, actor), "p", "c", 1)
        return BoundProposal(
            b,
            "req" + str(self.n),
            self.root.version.revision,
            1,
            "tx." + kind,
            target,
            args or {},
        )

    def enable_chat(self):
        app = build(
            REF, chat=True, open_market=True, backend=self.w.backend, commitments=self.s
        )
        self.w = app.world
        self.chat = app.communication

    def say(self, buyer, text):
        room = "direct-" + buyer + "-S4"
        option = next(
            x
            for x in self.chat.options(self.root, "S4")
            if x.kind == "send_message" and json.loads(x.target) == [room]
        )
        p = replace(
            self.cmd("S4", "chat", option.target, {"text": text}), kind="send_message"
        )
        self.w.commit(
            self.chat.resolve(self.root, p), proposal=p, authorize=lambda _: True
        )

    def send(self, c):
        return self.s.submit(self.w, c, lambda p: True)

    def act(self, *a):
        return self.send(self.cmd(*a))["offer"]

    def propose(self, actor="B", home="H5", **kw):
        return self.act(actor, "propose", home, {**TERMS, **kw})

    def matched(self):
        i = self.propose()
        self.act("S4", "consent", i)
        return i

    def state(self, i, key="offer"):
        return get(self.root, i, "tx." + key)["state"]

    def advance(self, n):
        self.s.advance(self.w, n, self.ref)

    def amount(self, r="B"):
        a = get(self.root, "cash." + r, "tx.balance")
        return a["total"], a["held"]

    def restore(self):
        self.w = World.from_snapshot(
            self.w.catalog, self.w.export(self.root.version), backend=self.w.backend
        )

    def system(self, *ops):
        self.w.commit(
            ChangeSet(self.root.version, "sys" + str(self.root.version.revision), ops)
        )

    def deliver(self, i):
        return self.act("S4", "submit_proof", i + ".d1", {"evidence_ref": "keys:H5"})

    def deny(self, *a):
        before = self.root
        with pytest.raises(WorldError):
            self.act(*a)
        assert before is self.root


@pytest.fixture(params=["bucket", "map"])
def g(request):
    return Game(request.param)


def history(n):
    return json.loads(
        (
            Path(__file__).resolve().parents[1]
            / f"docs/research/deepseek-market-{n}.json"
        ).read_text(encoding="utf8")
    )


def test_T01():
    r = history(1)
    assert not r["complete"] and historical_offers(r) == ((22, "B", "H2", 880000),)


def test_T02():
    r = history(2)
    assert historical_offers(r) == ((31, "B", "H5", 850000),)
    assert [c["args"] for c in r["commits"] if c["action"] == "offer"] == [
        {"amount": 850000}
    ]


def test_T03(g):
    from scenarios.real_estate.market import resolve

    g.enable_chat()
    i = g.propose()
    g.say("B", "同意成交")
    p = replace(g.cmd("S4", "x", "H5", {"amount": 880000}), kind="reprice")
    g.w.commit(resolve(g.root, p))
    assert (
        get(g.root, i, "purchase.v1") == TERMS
        and signed(g.root, i) == {"B"}
        and g.amount()[1] == 0
    )
    assert not g.root.members("by", "tx.agreement")


def test_T04(g):
    for a in [
        {},
        {"amount": 1},
        {**TERMS, "role": "B"},
        dict(TERMS, unit="USD"),
        *[dict(TERMS, amount=n) for n in [-1, False, 2.3, 2**53]],
    ]:
        if a.get("amount") in (2.3, 2**53):
            with pytest.raises(ValueError, match="unsupported JSON"):
                g.cmd("B", "propose", "H5", a)
        else:
            g.deny("B", "propose", "H5", a)
    assert not g.root.members("by", "tx.offer")


def test_T05(g):
    g.enable_chat()
    i = g.propose()
    g.say("B", "希望提高到88万元")
    assert g.state(i) == "OPEN"
    g.deny("S4", "counter", i, {"amount": 880000})
    assert g.state(i) == "OPEN"
    j = g.act("S4", "counter", i, dict(TERMS, amount=880000))
    assert (
        signed(g.root, j) == {"S4"}
        and g.state(i) == "SUPERSEDED"
        and g.state(j) == "OPEN"
    )
    assert g.root.members("pair", "tx.revises", j, i)


def test_T06(g):
    i = g.propose()
    c = g.cmd("S4", "consent", i)
    j = g.act("S4", "counter", i, dict(TERMS, amount=880000))
    with pytest.raises(WorldError, match="STALE_BASE"):
        g.send(c)
    g.act("B", "decline", j)
    for oid in (i, j):
        g.deny("S4", "consent", oid)
    assert g.state(j) == "DECLINED"


def test_T07(g):
    i = g.propose()
    g.deny("S4", "withdraw", i)
    g.act("B", "withdraw", i)
    g.deny("B", "withdraw", i)
    assert [e["kind"] for _, e in rows(g.root, "tx.event")].count("WITHDRAWN") == 1


def test_T08(g):
    i = g.act("B", "propose", "team")
    g.act("A", "consent", i)
    assert not g.root.members("by", "tx.hold")
    g.act("A", "revoke", i)
    g.deny("S4", "consent", i)
    assert g.state(i) == "REVOKED"


def test_T09(g):
    i = g.act("B", "propose", "team")
    g.act("A", "consent", i)
    g.act("S4", "consent", i)
    g.deny("S4", "consent", i)
    assert g.root.members("by", "tx.agreement") == {i}
    assert {d["debtor"] for _, d in rows(g.root, "tx.duty")} == {"B", "S4"}


def test_T10(g):
    ids = [g.propose(r, amount=350000) for r in ("A", "B")]
    gate = Barrier(2)

    def accept(c):
        gate.wait()
        try:
            return g.send(c)["offer"]
        except WorldError as err:
            assert str(err) == "STALE_BASE"

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(accept, [g.cmd("S4", "consent", i) for i in ids]))
    assert results.count(None) == 1
    loser = results.index(None)
    g.deny("S4", "consent", ids[loser])
    assert len(g.root.members("in", "H5", "tx.locks")) == 1
    assert [x["id"] for x in view(g.root, "AB"[loser])["agreements"]] == [ids[loser]]


def test_T11(g):
    i = g.propose(home="H1")
    g.matched()
    g.deny("S1", "consent", i)
    assert signed(g.root, i) == {"B"} and not g.root.members("in", "H1", "tx.locks")


def test_T12(g):
    g.system(
        ReplaceComponent(
            "cash.B",
            "tx.balance",
            {"owner": "B", "unit": "CNY", "total": 100, "held": 0},
        )
    )
    i = g.act("B", "propose", "double")
    g.deny("A", "consent", i)
    assert g.amount() == (100, 0)


def test_T13(g):
    g.matched()
    for ops in [
        (RemoveRelation("title5"), AddRelation("x", "owns", "A", "H5", {})),
        (DeleteEntity("H5"),),
        (
            ReplaceComponent(
                "cash.B",
                "tx.balance",
                {"owner": "B", "unit": "CNY", "total": 800000, "held": 850000},
            ),
        ),
    ]:
        before = g.root
        with pytest.raises(WorldError):
            g.system(*ops)
        assert g.root is before


def test_T14(g):
    i = g.propose()
    g.advance(3)
    g.act("S4", "consent", i)
    assert g.amount() == (900000, 850000) and g.amount("S4") == (0, 0)
    assert (
        g.root.members("pair", "owns", "S4", "H5")
        and g.state(i + ".d0", "duty") == "PREPARED"
    )
    g.deny("S4", "submit_proof", i + ".d1", {"evidence_ref": "keys:H5"})


def test_T15(g):
    other = g.propose("A", amount=350000, expires=31)
    i = g.matched()
    g.advance(30)
    g.deliver(i)
    g.deny("S4", "submit_proof", i + ".d1", {"evidence_ref": "keys:H5"})
    assert g.amount() == (50000, 0) and g.amount("S4") == (850000, 0)
    assert g.root.members("pair", "owns", "B", "H5") and g.state(other) == "INVALIDATED"
    notices = list(g.s.events(g.root, Scope("town", "main", "A"), set()))
    assert notices[-1].data["actor"] == "system" and {
        e.data["offer"] for e in notices
    } == {other}
    assert g.state(i, "agreement") == "FULFILLED" and not g.root.members(
        "in", "H5", "tx.locks"
    )


def test_T16(g):
    i = g.matched()
    g.advance(30)
    c = g.cmd("S4", "submit_proof", i + ".d1", {"evidence_ref": "keys:H5"})
    change = g.s.resolve(g.root, c)
    before = g.w.export(g.root.version)
    with pytest.raises(WorldError, match="CARDINALITY"):
        g.w.commit(
            replace(
                change,
                operations=(
                    *change.operations,
                    AddRelation("bad", "owns", "A", "H5", {}),
                ),
            )
        )
    assert before == g.w.export(g.root.version)


def test_T17(g):
    i = g.matched()
    g.advance(31)
    g.deny("S4", "submit_proof", i + ".d1", {"evidence_ref": "keys:H5"})
    assert (
        g.state(i + ".d1", "duty") == "BREACHED"
        and g.state(i + ".d0", "duty") == "CANCELLED"
    )
    assert g.amount() == (900000, 0) and g.root.relation("title5")


def test_T18(g):
    i = g.propose()
    child = WorldRef("town", "fork")
    g.w.fork(g.root.version, child)
    g.advance(3)
    g.act("S4", "consent", i)
    g.ref = child
    g.advance(4)
    g.deny("S4", "consent", i)
    assert g.state(i) == "EXPIRED"


def test_T19(g):
    x = Game(g.w.backend, timed=False)
    x.deny("B", "propose", "H5", TERMS)
    with pytest.raises(WorldError):
        x.advance(1)
    assert get(x.root, CLOCK, CLOCK)["tick"] == 0


def test_T20(g):
    g.propose(home="H1", expires=2)
    g.propose(home="H2", expires=2)
    g.matched()
    g.w.commit(g.s.next_due(g.root, 40))
    assert get(g.root, CLOCK, CLOCK)["tick"] == 2
    g.restore()
    g.advance(40)
    before = g.root
    g.advance(40)
    assert before is g.root and g.amount() == (900000, 0)
    assert sorted(
        (e["tick"], e["seq"])
        for _, e in rows(g.root, "tx.event")
        if e["kind"] in ("EXPIRED", "BREACHED")
    ) == [(2, 5), (2, 6), (31, 7)]


def test_T21(g):
    i = g.act("B", "propose", "conditional")
    g.act("A", "consent", i)
    base = g.root.version
    for result in (True, False, None):
        g.ref = WorldRef("town", str(result))
        g.w.fork(base, g.ref)
        if result is None:
            g.advance(5)
        else:
            g.w.commit(g.s.decide_condition(g.root, i, result))
        assert g.state(i, "agreement") == ("ACTIVE" if result else "CANCELLED")
        assert g.amount()[1] == (60 if result else 0)


@pytest.mark.parametrize("timed", [True, False])
def test_standalone_promise(g, timed):
    from moiraloom.commitments import task_promise
    from moiraloom.world import Catalog, ComponentSpec
    from moiraloom.world.changes import AddComponent, CreateEntity

    def verify(root, duty, ref):
        fact = root.component(ref, "completion")
        return fact and fact.data == {
            "actor": duty["debtor"],
            "task": duty["resource"],
            "offer": duty["offer"],
        }

    template = task_promise(
        lambda root, actor: ["reader"] if actor == "writer" else [], verify, timed=timed
    )
    g.s = CommitmentService([template], timed=timed)
    catalog = Catalog(
        {
            **g.s.components,
            "completion": ComponentSpec({"actor": str, "task": str, "offer": str}),
        },
        g.s.relations,
        constraints=(g.s.validate,),
    )
    g.w = World(catalog, REF, backend=g.w.backend)
    g.system(CreateEntity("writer"), CreateEntity("reader"), *g.s.initial())
    args = {"task_id": "report"}
    if timed:
        args["due"] = 5
    i = g.act("writer", "propose", "reader", args)
    proof = ("writer", "submit_proof", i + ".d0", {"evidence_ref": "published"})
    g.deny(*proof)
    g.system(
        CreateEntity("published"),
        AddComponent(
            "published", "completion", {"actor": "writer", "task": "report", "offer": i}
        ),
    )
    g.act(*proof)
    assert g.state(i, "agreement") == "FULFILLED" and not g.root.members(
        "by", "tx.balance"
    )


def test_T22(g):
    i = g.act("B", "propose", "promise", {})
    assert g.state(i, "agreement") == "ACTIVE" and signed(g.root, i) == {"B"}
    assert not g.root.members("by", "tx.hold")
    assert list(g.s.events(g.root, Scope("town", "main", "A"), set()))


def test_T23(g):
    i = g.act("B", "propose", "promise")
    args = ("B", "submit_proof", i + ".d0", {"evidence_ref": "fact"})
    g.deny(*args)
    g.system(RemoveRelation("title2"), AddRelation("fact", "owns", "B", "H2", {}))
    g.act(*args)
    g.deny(*args)
    assert g.state(i, "agreement") == "FULFILLED"


def test_T24(g):
    i = g.act("S1", "propose", "swap")
    g.w.fork(g.root.version, WorldRef("town", "free"))
    g.matched()
    g.deny("S4", "consent", i)
    g.ref = WorldRef("town", "free")
    g.act("S4", "consent", i)
    assert len(g.root.members("by", "tx.hold")) == 2 and g.amount() == (900000, 0)
    g.act("S1", "submit_proof", i + ".d0", {"evidence_ref": "release"})
    assert g.root.relation("title1") and g.root.relation("title5")
    g.act("S4", "submit_proof", i + ".d1", {"evidence_ref": "release"})
    assert g.root.members("pair", "owns", "S4", "H1") and g.root.members(
        "pair", "owns", "S1", "H5"
    )


def test_T25(g):
    g.enable_chat()
    i = g.propose()
    g.say("A", "B 已提交85万元全款报价")
    assert not view(g.root, "A")["agreements"]
    assert not list(g.s.events(g.root, Scope("town", "main", "A"), set()))
    g.deny("A", "consent", i)
    g.deny("A", "consent", "missing")


def test_T26(g):
    g.enable_chat()
    i = g.propose()
    assert not list(g.s.options(g.root, "M1"))
    g.deny("M1", "consent", i)
    g.act("S4", "consent", i)


def test_T27(g):
    i = g.propose()
    c = g.cmd("S4", "consent", i)
    checks = iter([True, True, False])
    with pytest.raises(WorldError, match="BINDING_REVOKED"):
        g.s.submit(g.w, c, lambda _: next(checks))
    assert g.state(i) == "OPEN"
    g.s.allowed = lambda root, role: False
    assert not list(g.s.events(g.root, c.binding.scope, set()))


def test_T28(g):
    c = g.cmd("B", "propose", "H5", TERMS)
    saved = g.send(c)
    before = g.root
    assert g.send(c) == saved and before is g.root
    with pytest.raises(WorldError, match="KEY_CONFLICT"):
        g.send(replace(c, validated_args=dict(TERMS, amount=42)))
    g.restore()
    assert g.send(c) == saved


def test_T29(g):
    h = WorldManager()
    k = h.create(TRADE_MARKET, "p", "B")
    r = h.request(k, "p")
    opt = next(
        o for o in r.options if o.kind == "tx.propose" and o.label.startswith("H5 ")
    )
    assert (
        h.respond(
            k, "p", Decision(r.request_id, r.view.token, "choose", opt.id, TERMS)
        ).code
        == "RECORDED"
    )
    save = h.checkpoint(k, "p")
    h.close(k, "p")
    k = h.restore(TRADE_MARKET, "p", save, backend=g.w.backend)
    assert h.transaction_result(k, "p", r.request_id)["result"] == "OFFER_OPENED"
    req = h.request(k, "p")
    assert [o.data["kind"] for o in req.observations] == ["OFFER_OPENED"]
    h.respond(k, "p", Decision(req.request_id, req.view.token, "wait"))
    new = h.restore(
        TRADE_MARKET, "p", h.checkpoint(k, "p"), branch="child", backend=g.w.backend
    )
    assert not h.request(new, "p").observations


def test_T30(g):
    i = g.matched()
    g.ref = WorldRef("town", "child")
    g.w.fork(g.w.head().version, g.ref)
    g.advance(30)
    g.deliver(i)
    assert g.amount() == (50000, 0)
    g.ref = REF
    assert g.amount() == (900000, 850000)
    independent = build(
        WorldRef("other", "main"), backend=g.w.backend, commitments=g.s
    ).world
    assert not independent.head().members("by", "tx.agreement")
    with pytest.raises(WorldError):
        g.s.lookup(independent.head(), Scope("town", "main", "B"), "req1")


def test_T31(g):
    g.matched()
    other = Game(g.w.backend, version="2")
    with pytest.raises(WorldError, match="RULE_VERSION"):
        World.from_snapshot(other.w.catalog, g.w.export(g.root.version))
    g.restore()
    assert g.amount() == (900000, 850000)


class LedgerMachine(RuleBasedStateMachine):
    """One independent reference model drives identical commands on both stores."""

    def __init__(self):
        super().__init__()
        self.games = [Game("bucket"), Game("map")]
        self.day = 0
        self.state = "idle"
        self.price = 0
        self.oid = None
        self.parents = []
        self.terminal = {}

    @rule(
        action=st.sampled_from(
            [
                "propose",
                "consent",
                "counter",
                "withdraw",
                "decline",
                "proof",
                "restore",
                "fork",
                "wait",
            ]
        ),
        amount=st.integers(1, 950000),
        days=st.integers(0, 32),
    )
    def step(self, action, amount, days):
        if action == "propose" and self.state == "idle":
            self.price = amount
            self.expiry = self.day + 4
            self.due = self.day + 31
            ids = [
                g.propose(amount=amount, expires=self.expiry, delivery_by=self.due)
                for g in self.games
            ]
            assert ids[0] == ids[1]
            self.oid = ids[0]
            self.state = "OPEN"
        elif action == "counter" and self.state == "OPEN":
            ids = [
                g.act(
                    "S4",
                    "counter",
                    self.oid,
                    dict(
                        TERMS, amount=amount, expires=self.expiry, delivery_by=self.due
                    ),
                )
                for g in self.games
            ]
            self.terminal[self.oid] = "SUPERSEDED"
            self.oid = ids[0]
            self.price = amount
            self.state = "COUNTER"
        elif action in ("consent", "withdraw", "decline") and self.state in (
            "OPEN",
            "COUNTER",
        ):
            author, other = ("B", "S4") if self.state == "OPEN" else ("S4", "B")
            args = (author if action == "withdraw" else other, action, self.oid)
            if action == "consent" and self.price > 900000:
                for g in self.games:
                    g.deny(*args)
                return
            for g in self.games:
                g.act(*args)
            if action == "consent":
                self.state = "ACTIVE"
            else:
                self.terminal[self.oid] = (
                    "WITHDRAWN" if action == "withdraw" else "DECLINED"
                )
                self.state = "idle"
        elif action == "wait":
            self.day += days
            for g in self.games:
                g.advance(self.day)
            if self.state in ("OPEN", "COUNTER") and self.day >= self.expiry:
                self.terminal[self.oid] = "EXPIRED"
                self.state = "idle"
            elif self.state == "ACTIVE" and self.day >= self.due:
                self.terminal[self.oid] = "BREACHED"
                self.state = "idle"
        elif action == "proof" and self.state == "ACTIVE":
            for g in self.games:
                if self.day < 30:
                    g.deny(
                        "S4",
                        "submit_proof",
                        self.oid + ".d1",
                        {"evidence_ref": "keys:H5"},
                    )
                else:
                    g.deliver(self.oid)
            if self.day >= 30:
                self.state = "FULFILLED"
        elif action == "restore":
            for g in self.games:
                g.restore()
        elif action == "fork":
            for g in self.games:
                self.parents.append((g.w, g.ref, g.root))
                g.ref = WorldRef(
                    "town", "f" + str(len(self.parents) // 2 + (len(self.parents) % 2))
                )
                g.w.fork(self.parents[-1][2].version, g.ref)

    @invariant()
    def check(self):
        for world, ref, old in self.parents:
            assert world.head(ref) is old
        for g in self.games:
            paid = self.price if self.state == "FULFILLED" else 0
            held = self.price if self.state == "ACTIVE" else 0
            assert g.amount() == (900000 - paid, held) and g.amount("S4") == (paid, 0)
            assert len(g.root.members("in", "H5", "tx.locks")) == int(held > 0)
            assert g.root.members("pair", "owns", "B" if paid else "S4", "H5")
            assert get(g.root, CLOCK, CLOCK)["tick"] == self.day
            for i, state in self.terminal.items():
                assert (
                    g.state(i, "agreement" if state == "BREACHED" else "offer") == state
                )
            if self.state in ("OPEN", "COUNTER"):
                assert g.state(self.oid) == "OPEN"
            if self.state in ("ACTIVE", "FULFILLED"):
                assert g.state(self.oid, "agreement") == self.state
        a, b = self.games
        assert a.w.export(a.root.version) == b.w.export(b.root.version)


def test_T32():
    sequences = 0

    def factory():
        nonlocal sequences
        sequences += 1
        return LedgerMachine()

    run_state_machine_as_test(
        factory,
        settings=settings(
            max_examples=100,
            stateful_step_count=50,
            deadline=None,
            derandomize=True,
            database=None,
        ),
    )
    assert sequences >= 100
    print(f"T32 ran {sequences} paired state machines")
