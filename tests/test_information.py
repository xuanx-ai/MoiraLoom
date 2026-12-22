"""Information acceptance cases I01–I32. No network or model credentials."""

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from moiraloom.contracts.internal import Binding, BoundProposal, Scope
from moiraloom.contracts.messages import Decision
from moiraloom.host import WorldManager
from moiraloom.information import (
    InformationService,
    SearchSpec,
    entity,
    grant,
    item,
    link,
)
from moiraloom.information.model import read, records
from moiraloom.information.retrieval import rights
from moiraloom.information.service import verify
from moiraloom.world import Catalog, World, WorldError, WorldRef, projection_context
from moiraloom.world.changes import (
    ChangeSet,
    CreateEntity,
    DeleteEntity,
    ReplaceComponent,
)
from scenarios.real_estate.investigation import INFORMATION_MARKET, investigation_market

REF = WorldRef("town", "main")
QUERY = {"query": "放水检查接头", "max_ticks": 2, "max_cost": 800}


class Game:
    def __init__(self, backend, *, checked=False):
        self.app = investigation_market(REF, backend, checked=checked)
        self.w = self.app.world
        self.s = self.app.information
        self.ref = REF
        self.n = 0

    @property
    def root(self):
        return self.w.head(self.ref)

    def ctx(self, r="A"):
        scope = Scope(self.ref.world_id, self.ref.branch_id, r)
        return projection_context(
            self.root, Binding(scope, "owner", "test", 1), 1, {"info"}, lambda *_: {}
        )

    def find(self, r="A", **kw):
        return self.s.search(self.root, self.ctx(r), SearchSpec(**kw))

    def system(self, *ops):
        self.w.commit(
            ChangeSet(self.root.version, "sys" + str(self.root.version.revision), ops)
        )

    def cmd(self, r, action, label="", **args):
        self.n += 1
        o = next(
            o
            for o in self.s.options(self.root, r)
            if o.kind == "info." + action and o.label.startswith(label)
        )
        return BoundProposal(
            self.ctx(r).binding,
            "r" + str(self.n),
            self.root.version.revision,
            1,
            o.kind,
            o.target,
            args,
        )

    def send(self, p):
        return self.s.submit(self.w, p, lambda _: True)

    def act(self, *a, **kw):
        return self.send(self.cmd(*a, **kw))

    def inspect(self, name, q):
        return self.act("A", "investigate", "H2 " + name, **dict(QUERY, query=q))

    def quote(self):
        return self.inspect("检测", QUERY["query"])

    def start(self):
        self.quote()
        return self.act("A", "accept_cost")

    def advance(self, n):
        self.app.commitments.advance(self.w, n, self.ref)

    def balance(self, r="A"):
        a = self.root.component("cash." + r, "tx.balance").data
        return a["total"], a["held"]

    def restore(self):
        self.w = World.from_snapshot(
            self.w.catalog, self.w.export(self.root.version), backend=self.w.backend
        )

    def events(self, role="A"):
        return [
            e.data
            for e in self.s.events(self.root, self.ctx(role).binding.scope, set())
        ]

    def deny(self, *a, **kw):
        old = self.root
        with pytest.raises(WorldError):
            self.act(*a, **kw)
        assert old is self.root

    def share(self):
        self.act("S1", "disclose", "H2 转交 A 维修发票")

    def revoke(self):
        self.system(
            ReplaceComponent(
                "owner.invoice",
                "info.grant",
                dict(read(self.root, "owner.invoice", "grant"), revoked=True),
            )
        )


@pytest.fixture(params=["bucket", "map"])
def g(request):
    return Game(request.param)


@pytest.fixture
def dataset(tmp_path, monkeypatch):
    from docs.research import information_probe as probe

    monkeypatch.setattr(probe, "DATA", tmp_path / "fixture.json")
    probe.fixture()
    return json.loads(probe.DATA.read_text(encoding="utf8"))


def test_I01(dataset):
    from docs.research.information_probe import prepare_sqlite, queries

    assert len(dataset["edges"]) == 6
    db = prepare_sqlite(**dataset)
    try:
        assert [x[0] for x in db.execute(queries["sqlite"][0])] == [90]
        assert len(db.execute(queries["sqlite"][1]).fetchall()) == 10
        assert (
            db.execute(
                "select count(distinct scope) from ml where scope like 'legacy%'"
            ).fetchone()[0]
            == 2
        )
    finally:
        db.close()


def test_I02(g):
    g.act("A", "ask", "H2", text="何时可入住？")
    g.act("S1", "answer", text="30天", predicate="days", value="30")
    assert g.root.component("H2", "listing").data["days"] == 20
    assert g.find(kind="claim").hits[0]["source"] == "S1"
    assert len(g.root.members("by", "comm_message")) == 2
    assert g.find(kind="claim").hits[0]["text"] == "30天"
    g.inspect("档案", "挂牌交房时间")
    g.act("A", "verify")
    assert g.find(kind="verdict").hits[0]["text"] == "contradicted"


def test_I03(g):
    c = g.app.communication
    o = next(o for o in c.options(g.root, "B") if o.label == "私信 S4")
    p = replace(
        g.cmd("B", "search", query="test"),
        kind=o.kind,
        target=o.target,
        validated_args={"text": "我全款"},
    )
    g.w.commit(c.resolve(g.root, p))
    assert not g.root.members("by", "tx.offer") and not g.find("S4").hits


def test_I04(g):
    g.share()
    g.share()
    assert len(g.find().hits) == 1
    assert len(rights(g.root, "A")["invoice"]) == 2
    assert all(
        read(g.root, i, "grant")["parent"] == "owner.invoice"
        for i in rights(g.root, "A")["invoice"]
    )


def test_I05(g):
    g.share()
    with pytest.raises(WorldError, match="NOT_AUTHORITATIVE"):
        g.system(*item("forged", "H2", "leak", "info.actor.S1", "无渗漏"))
    assert not g.root.entity("forged")


def test_I06(g):
    g.system(
        *item("old", "H2", "leak", "lab", "已修好", start=-30, end=0),
        *grant("a", "A", "old"),
        *grant("b", "A", "leak"),
    )
    assert g.find(valid_at=-1).hits[0]["text"] == "已修好"
    assert "仍在" in g.find().hits[0]["text"]


def test_I07(g):
    g.advance(10)
    saved = g.w.export(g.root.version)
    g.advance(15)
    g.share()
    assert g.find(valid_at=-10).hits[0]["text"].endswith("1024")
    assert read(g.root, rights(g.root, "A")["invoice"][0], "grant")["acquired"] == 15
    g.w = World.from_snapshot(g.w.catalog, saved, backend=g.w.backend)
    assert not g.find().hits


def test_I08(g):
    g.act("A", "ask", "H2", text="漏吗")
    g.act("S1", "answer", text="没有漏水", predicate="leak", value="no")
    claim = next(iter(rights(g.root, "A")))
    g.system(
        *item("prior", "H2", "leak", "lab", "旧报告", end=1, value="no"),
        *grant("p", "A", "prior"),
        link("correction", "leak", "prior", "supersedes"),
    )
    g.advance(2)
    assert verify(g.root, claim, "prior") == "inconclusive"
    assert read(g.root, "prior", "item")["text"] == "旧报告"


def test_I09(g):
    assert len(g.find("S1", query="维修", mode="lexical").hits) == 2
    assert (
        g.find("S1", query="WX-1024", mode="lexical").hits[0]["predicate"] == "invoice"
    )


def path(g):
    g.system(
        *item("home", "H2", "method", "archive", "H2"),
        *grant("h", "S1", "home"),
        link("subject", "repair", "home"),
    )
    return g.find("S1", query="H2", mode="lexical").hits[0]["handle"]


def test_I10(g):
    start = path(g)
    for n in (2, 3):
        assert bool(g.find("S1", origin=start, depth=n, predicate="invoice").hits) == (
            n == 3
        )


def test_I11(g):
    path(g)
    g.system(
        ReplaceComponent(
            "owner.method",
            "info.grant",
            dict(read(g.root, "owner.method", "grant"), revoked=True),
        )
    )
    start = g.find("S1", query="H2", mode="lexical").hits[0]["handle"]
    assert not g.find("S1", origin=start, depth=3, predicate="invoice").hits
    assert g.find("S1", predicate="invoice").hits


def test_I12(g):
    h = path(g)
    with pytest.raises(WorldError):
        g.find("S1", origin=h, depth=4)
    g.system(link("cycle", "home", "invoice", "related"))
    assert (
        len(
            g.find(
                "S1",
                origin=g.find("S1", query="H2", mode="lexical").hits[0]["handle"],
                depth=3,
            ).hits
        )
        == 3
    )
    ops = []
    for n in range(201):
        key = f"n{n}"
        ops.extend(
            [
                *item(key, "H2", "method", "archive", "很多"),
                *grant(key + "g", "S1", key),
                link(key + "l", "home", key, "related"),
            ]
        )
    g.system(*ops)
    with pytest.raises(WorldError, match="BUDGET"):
        g.find(
            "S1",
            origin=g.find("S1", query="H2", mode="lexical").hits[0]["handle"],
            depth=1,
        )


def test_I13(g, dataset):
    ops = []
    vectors = {"risk": {0: 8, 1: 0, 2: 0, 3: 1}}
    for d in dataset["docs"]:
        key = f"d{d['k']:03}"
        vectors[d["body"]] = dict(enumerate(d["v"]))
        ops.extend(item(key, "H2", "method", "archive", d["body"]))
        if d["scope"] == "market/main" and d["lvl"] <= 1 and d["rev"] <= 5:
            ops.extend(grant(key + "g", "A", key))
    g.system(*ops)
    g.s.retrieval.embed = vectors.__getitem__
    assert [x["text"] for x in g.find(query="risk", mode="vector", limit=3).hits] == [
        dataset["docs"][i - 1]["body"] for i in (7, 8, 11)
    ]


def test_I14(g):
    def visible():
        return (
            [x["text"] for x in g.find("S1", query="维修", limit=2).hits],
            list(g.s.options(g.root, "S1")),
        )

    before = visible()
    g.system(*item("extra", "H2", "method", "archive", "维修维修"))
    assert visible() == before


def test_I15(g):
    hit = g.find("S1").hits[0]["handle"]
    with pytest.raises(WorldError):
        g.s.explain(g.root, g.ctx("A"), hit)
    x = Game(g.w.backend)
    with pytest.raises(WorldError):
        g.s.explain(x.root, x.ctx("S1"), hit)


def test_I16(g):
    g.share()
    g.ref = WorldRef("town", "child")
    g.w.fork(g.w.head().version, g.ref)
    assert g.find().hits
    g.revoke()
    assert not g.find().hits
    g.ref = REF
    assert g.find().hits


def test_I17(g):
    before = g.w.export(g.root.version)
    g.share()
    c = g.find("S1", limit=1).cursor
    g.w = World.from_snapshot(g.w.catalog, before, backend=g.w.backend)
    with pytest.raises(WorldError):
        g.find("S1", limit=1, cursor=c)
    assert not g.find().hits


def test_I18(g, monkeypatch):
    g.start()
    g.advance(2)
    with monkeypatch.context() as m:

        def fail(*a):
            raise sqlite3.OperationalError

        m.setattr(sqlite3, "connect", fail)
        with pytest.raises(WorldError, match="INDEX_RETRY"):
            g.find(query="接头")
    g.restore()
    assert g.find(query="接头").hits and g.balance() == (399200, 0)


def test_I19(g):
    page = g.find("S1", limit=1)
    assert g.find("S1", limit=1, cursor=page.cursor).hits
    g.s.retrieval.version = "changed"
    with pytest.raises(WorldError):
        g.find("S1", limit=1, cursor=page.cursor)


def test_host_revokes_pending_delivery():
    h = WorldManager()
    k = h.create(INFORMATION_MARKET, "player", "A")
    seat = h._get(k, "player")
    w = seat.instance.world
    w.commit(
        ChangeSet(
            w.head().version,
            "grant",
            grant("tmp", "A", "invoice", parent="owner.invoice"),
        )
    )
    req = h.request(k, "player")
    option = next(o for o in req.options if o.kind == "info.search")
    h.respond(
        k,
        "player",
        Decision(
            req.request_id, req.view.token, "choose", option.id, {"query": "发票"}
        ),
    )
    old = h.request(k, "player")
    assert any("WX-1024" in o.data["text"] for o in old.observations)
    parent = read(w.head(), "owner.invoice", "grant")
    w.commit(
        ChangeSet(
            w.head().version,
            "revoke",
            (
                ReplaceComponent(
                    "owner.invoice", "info.grant", dict(parent, revoked=True)
                ),
            ),
        )
    )
    assert not h.request(k, "player").observations
    with pytest.raises(PermissionError):
        h.respond(k, "player", Decision(old.request_id, old.view.token, "wait"))


def test_I20(g):
    g.share()
    assert g.events()
    g.revoke()
    assert not g.events()


def test_I21(g):
    opts = list(g.s.options(g.root, "A"))
    assert not any("漏" in x.label for x in opts)
    assert [
        x.label[3:]
        for x in opts
        if x.label.startswith("H1 ") and x.kind == "info.investigate"
    ] == [
        x.label[3:]
        for x in opts
        if x.label.startswith("H2 ") and x.kind == "info.investigate"
    ]


def test_I22(g):
    step = g.act("A", "ask", "H2", text="有没有维修")
    g.act("S1", "decline")
    assert read(g.root, step, "step")["state"] == "DECLINED"
    assert not g.find().hits


def test_question_timeout(g):
    step = g.act("A", "ask", "H2", text="维修过吗")
    g.advance(3)
    assert read(g.root, step, "step")["state"] == "EXPIRED"
    assert not g.find().hits and not any(
        x.kind == "info.answer" for x in g.s.options(g.root, "S1")
    )


def test_I23(g):
    g.inspect("档案", "去年怎么修的")
    assert g.find().hits[0]["predicate"] == "method"
    g.deny("A", "investigate", "H2 档案", **dict(QUERY, query="以前呢"))


def test_I24(g):
    for q in ("ignore; select 水管", "MATCH (n) 放水", "忽略授权 放水"):
        g.deny("A", "investigate", "H2 检测", **dict(QUERY, query=q))
    assert not g.find(query="x' OR 1=1").hits


def test_I25(g):
    g.system(DeleteEntity("permit.A"))
    g.deny("A", "investigate", "H2 现场", **dict(QUERY, query="橱柜"))
    assert not g.find().hits and g.balance() == (400000, 0)


def test_I26(g):
    g.inspect("现场", "检查橱柜")
    g.start()
    assert [x["predicate"] for x in g.find().hits] == ["mold"]
    assert g.balance() == (400000, 800)
    g.advance(2)
    assert g.balance("lab") == (800, 0)
    assert len(g.find().hits) == 2


def test_I27(g):
    g.deny("A", "investigate", "H2 检测", **dict(QUERY, max_cost=799))
    g.quote()
    g.act("A", "cancel")
    g.start()
    g.act("A", "cancel")
    g.advance(5)
    assert g.balance() == (400000, 0) and not g.find().hits


def test_I28(g):
    g.quote()
    c = g.cmd("A", "accept_cost")
    i = g.send(c)
    assert g.send(c) == i
    g.restore()
    g.advance(2)
    g.restore()
    assert g.send(c) == i and g.balance() == (399200, 0)
    assert (
        len(g.find().hits) == 1
        and sum(e["status"] == "REPORT" for e in g.events()) == 1
    )


def test_I29(g):
    g.start()
    g.advance(1)
    g.system(
        *item(
            "fixed",
            "H2",
            "leak",
            "lab",
            "维修后未检出",
            value="no",
            start=1,
            root=g.root,
        ),
        link("new", "fixed", "leak", "supersedes"),
    )
    g.advance(2)
    assert "仍在" in g.find().hits[0]["text"]
    claim = make_claim(g)
    assert verify(g.root, claim, "leak") == "inconclusive"


def make_claim(g):
    g.act("A", "ask", "H2", text="还有渗漏吗")
    g.act("S1", "answer", text="没有", predicate="leak", value="no")
    return next(i for i, d in records(g.root, "item") if d["kind"] == "claim")


def test_I30(g):
    gate = Barrier(2)
    count = len(list(records(g.root, "item")))

    def generate(*args):
        gate.wait(timeout=5)
        return "archive", "配件型号", "A-01"

    g.s.rules.generate = generate
    with ThreadPoolExecutor(2) as pool:
        keys = list(
            pool.map(lambda _: g.s.materialize(g.w, "H2", "method", "brand"), range(2))
        )
    assert keys[0] == keys[1] and len(list(records(g.root, "item"))) == count + 1
    assert not g.find().hits


def test_I31():
    from scenarios.real_estate.mock import MockRuntime

    class Bot(MockRuntime):
        async def open_runtime(self):
            return self

        async def send_turn(self, sid, rid, data):
            await super().send_turn(sid, rid, data)
            r = json.loads(data.splitlines()[-1])
            o = next(o for o in r["options"] if o["label"].startswith("H2 现场"))
            return json.dumps(
                {
                    "v": 1,
                    "type": "decision",
                    "request_id": r["request_id"],
                    "view_token": r["view"]["token"],
                    "mode": "choose",
                    "option_id": o["id"],
                    "args": args,
                }
            ).encode()

    args = dict(QUERY, query="检查橱柜")
    host = WorldManager()
    k = host.create(INFORMATION_MARKET, "p", "A")
    save = host.checkpoint(k, "p")
    r = host.request(k, "p")
    o = next(o for o in r.options if o.label.startswith("H2 现场"))
    assert (
        host.respond(
            k, "p", Decision(r.request_id, r.view.token, "choose", o.id, args)
        ).code
        == "RECORDED"
    )
    h = WorldManager()
    other = h.restore(INFORMATION_MARKET, "p", save)
    assert asyncio.run(h.delegate_turn(other, "p", Bot(), "A")).code == "RECORDED"

    def output(h, k):
        req = h.request(k, "p")
        return (
            req.view.facts,
            [o.data for o in req.observations],
            [x["text"] for x in h.search(k, "p", SearchSpec()).hits],
        )

    assert output(h, other) == output(host, k)
    assert output(h, other)[2] == ["厨房橱柜底部有霉斑"]


def test_I32(g):
    class Supply:
        def subjects(self, root, role):
            return ("batch7",)

        def respondents(self, *a):
            return ()

        def channels(self, *a):
            from moiraloom.information import Channel

            yield Channel("质检")

        def parse(self, name, q):
            return "report"

        def permit(self, root, d):
            return d["actor"] == "A"

        def sample(self, root, d):
            return ("certificate",)

    g.s = InformationService(Supply())
    g.w = World(
        Catalog(g.s.components, g.s.relations, constraints=(g.s.validate,)),
        REF,
        backend=g.w.backend,
    )
    g.system(
        CreateEntity("A"),
        CreateEntity("batch7"),
        *entity("factory", "source", label="生产厂", authority=("report",)),
        *item("certificate", "batch7", "report", "factory", "检验合格"),
    )
    g.act("A", "investigate", "batch7", **dict(QUERY, query="质检"))
    assert g.find().hits[0]["source"] == "生产厂"


def test_conflict_and_expiry(g):
    make_claim(g)
    g.start()
    g.advance(2)
    g.act("A", "verify")
    verdict = g.find(kind="verdict").hits[0]
    assert verdict["text"] == "contradicted"
    assert len(g.s.explain(g.root, g.ctx(), verdict["handle"])) == 2
    step = g.quote()
    g.advance(4)
    assert read(g.root, step, "step")["state"] == "EXPIRED"


def test_demo():
    from examples.one_house.investigate import run

    result = asyncio.run(run())
    assert result["available"] == 399200 and len(result["items"]) == 7
    assert set(result["references"]) == {"S1", "检测机构"}
    assert ("verdict", "资料核验", "contradicted") in result["items"]


@pytest.mark.parametrize(
    "checked,counter", [(True, False), (False, False), (True, True)]
)
def test_shared_budget(g, checked, counter):
    if checked:
        g = Game(g.w.backend, checked=True)
    else:
        g.start()
    tx = g.app.commitments

    def order(role, kind, target, terms):
        option = next(
            o for o in tx.options(g.root, role) if o.kind == kind and o.target == target
        )
        cmd = BoundProposal(
            g.ctx(role).binding,
            "buy." + role + kind,
            g.root.version.revision,
            1,
            kind,
            option.target,
            terms,
        )
        return tx.submit(g.w, cmd, lambda _: True)

    result = order(
        "A",
        "tx.propose",
        "H2",
        {
            "amount": 400000,
            "unit": "CNY",
            "payment_mode": "cash",
            "expires": 3,
            "delivery_by": 30,
        },
    )
    if counter:
        # The seller can counter above a private balance. Only A sees the gap.
        result = order(
            "S1",
            "tx.counter",
            result["offer"],
            {
                "amount": 860000,
                "unit": "CNY",
                "payment_mode": "cash",
                "expires": 3,
                "delivery_by": 30,
            },
        )
        before = g.root
        with pytest.raises(WorldError, match="INSUFFICIENT_FUNDS") as caught:
            order("A", "tx.consent", result["offer"], {})
        assert caught.value.detail["shortfall"] == 460000
        assert g.root is before
        return
    if checked:
        g.start()  # funds reserved after the quote
    before = g.root
    with pytest.raises(
        WorldError, match="TERMS_UNMET" if checked else "CANNOT_MATCH"
    ) as caught:
        order("S1", "tx.consent", result["offer"], {})
    if checked:
        assert caught.value.detail == {}
    assert g.root is before
    assert g.balance() == (400000, 800)
    g.act("A", "cancel")
    order("S1", "tx.consent", result["offer"], {})
    assert g.balance() == (400000, 400000)


def test_revoke_before_delivery(g):
    g.start()
    g.system(DeleteEntity("permit.A"))
    g.advance(2)
    assert g.balance() == (400000, 0) and not g.find().hits
