"""Server-side action plans and visibility. No agent-generated facts are trusted."""

import json
from collections import Counter
from dataclasses import replace

from ..contracts.codec import plain
from ..contracts.schemas import Schemas
from ..visibility.policy import EventRef, ObservationDraft, OptionDraft
from ..world import WorldError, WorldRef
from ..world.changes import ChangeSet, ReplaceComponent
from .model import (
    COMPONENTS,
    RELATIONS,
    check,
    entity,
    grant,
    item,
    link,
    read,
    records,
    tick,
    valid,
)
from .retrieval import Retrieval, rights

TEXT = {"text": str}
SCHEMAS = {
    "info.query": {"query": str, "max_cost": int, "max_ticks": int},
    "info.question": TEXT,
    "info.search": {"query": str},
    "info.answer": {"text": str, "predicate": str, "value": str},
    "info.empty": {},
    "info.notice": {
        "subject": str,
        "status": str,
        "text": str,
        "source": str,
        "tick": int,
    },
}


def event(key, role, step, status, now, doc=""):
    return entity(key, "event", holder=role, step=step, status=status, item=doc, at=now)


def deliver(key, role, step, status, now, samples):
    ops = []
    for n, doc in enumerate(samples):
        tag = f"{key}.{n}"
        ops.extend(grant(tag, role, doc, at=now))
        ops.extend(event(tag + ".event", role, step, status, now, doc))
    return ops or event(key + ".event", role, step, "NO_FINDING", now)


def superseded(root, i, at):
    return any(
        valid(read(root, root.relation(r).source, "item"), at)
        for r in root.members("in", i, "info.supersedes")
    )


def verify(root, claim, evidence):
    a, b = read(root, claim, "item"), read(root, evidence, "item")
    check(a["kind"] == "claim" and b["kind"] == "evidence")
    check((a["subject"], a["predicate"]) == (b["subject"], b["predicate"]))
    now = tick(root)
    if not all(
        valid(d, now) and d["value"] not in ("", "unknown") for d in (a, b)
    ) or superseded(root, evidence, now):
        return "inconclusive"
    return "corroborated" if a["value"] == b["value"] else "contradicted"


class InformationService:
    components = COMPONENTS
    relations = RELATIONS
    schemas = SCHEMAS

    def __init__(self, rules, *, communication=None, retrieval=None):
        self.rules = rules
        self.communication = communication
        self.retrieval = retrieval or Retrieval()
        self.codec = Schemas(SCHEMAS)

    def materialize(self, world, subject, predicate, slot, *, ref=None):
        """Trusted scene only. Resolve a historical slot once, before projection."""
        key = "info.slot/" + json.dumps([subject, predicate, slot])
        root = world.head(ref)
        if not root.entity(key):
            generate = getattr(self.rules, "generate", None)
            check(generate and root.entity(subject))
            source, text, value = generate(root, subject, predicate, slot)
            change = ChangeSet(
                root.version,
                key,
                item(
                    key,
                    subject,
                    predicate,
                    source,
                    text,
                    value=value,
                    root=root,
                    start=tick(root),
                ),
            )
            try:
                world.commit(change)
            except WorldError as exc:
                if str(exc) not in ("STALE_BASE", "KEY_CONFLICT") or not world.head(
                    ref
                ).entity(key):
                    raise
        return key

    def validate(self, root, affected):
        for _, d in records(root, "item"):
            check(root.entity(d["subject"]) and (not d["end"] or d["start"] < d["end"]))
            source = read(root, d["source"], "source")
            check(d["kind"] in ("claim", "evidence", "event", "verdict"))
            if d["kind"] != "claim":
                check(d["predicate"] in source["authority"], "NOT_AUTHORITATIVE")
        for i, g in records(root, "grant"):
            read(root, g["item"], "item")
            check(g["holder"] == "*" or root.entity(g["holder"]))
            parent = g["parent"]
            seen = {i}
            while parent:
                check(parent not in seen)
                seen.add(parent)
                p = read(root, parent, "grant")
                check(p["share"] and g["item"] == p["item"])
                parent = p["parent"]
        for _, d in records(root, "step"):
            check(d["fee"] >= 0 and d["duration"] >= 0)
            check(
                d["state"]
                in (
                    "QUOTED",
                    "RUNNING",
                    "COMPLETED",
                    "CANCELLED",
                    "EXPIRED",
                    "AWAITING_REPLY",
                    "DECLINED",
                )
            )
            if d["state"] == "RUNNING":
                check(d["due"] > tick(root))
                if d["fee"]:
                    check(
                        root.component(d["account"], "tx.balance")
                        and root.component(d["payee"], "tx.balance")
                    )
                for i in d["samples"]:
                    read(root, i, "item")
        for _, e in records(root, "event"):
            read(root, e["step"], "step")
            if e["item"]:
                read(root, e["item"], "item")
        for i, op in records(root, "operation"):
            check(i == self.key(op["actor"], op["request"]))
            read(root, op["result"], "step")

    @staticmethod
    def key(role, rid):
        return "info/" + json.dumps([role, rid], separators=(",", ":"))

    def permissions(self, root, role):
        return (
            tuple((i, tuple(ids)) for i, ids in rights(root, role).items()),
            self.rules.permissions(root, role),
        )

    def search(self, root, ctx, spec):
        return self.retrieval.search(root, ctx, spec)

    def explain(self, root, ctx, handle):
        return self.retrieval.explain(root, ctx, handle)

    def options(self, root, role):
        # Targets are private, server-bound values, never raw Cypher or SQL.
        def opt(kind, label, target, schema="info.empty"):
            return OptionDraft(
                "info." + kind, label, schema, json.dumps(target, ensure_ascii=False)
            )

        yield opt("search", "回查已获资料", [], "info.search")
        for subject in self.rules.subjects(root, role):
            for channel in self.rules.channels(root, role, subject):
                yield opt(
                    "investigate",
                    f"{subject} {channel.name} {channel.fee}/{channel.duration}",
                    [subject, channel.name],
                    "info.query",
                )
            for other in self.rules.respondents(root, role, subject):
                yield opt(
                    "ask", f"{subject} 询问 {other}", [subject, other], "info.question"
                )
        for i, d in records(root, "step"):
            if d["state"] == "AWAITING_REPLY" and d["recipient"] == role:
                label = f"{d['subject']} {d['actor']} {d['query']}"
                yield opt("answer", label, [i], "info.answer")
                yield opt("decline", label, [i])
            if d["actor"] == role and d["state"] in ("QUOTED", "RUNNING"):
                label = f"{d['subject']} {d['channel']} {d['fee']}/{d['duration']} {d['query']}"
                if d["state"] == "QUOTED":
                    yield opt("accept_cost", label, [i])
                yield opt("cancel", label, [i])
        access = rights(root, role)
        for i, ids in access.items():
            d = read(root, i, "item")
            share = next((k for k in ids if read(root, k, "grant")["share"]), None)
            if share:
                for r in self.rules.contacts(root, role):
                    yield opt(
                        "disclose",
                        f"{d['subject']} 转交 {r} {d['text'][:50]}",
                        [share, r],
                    )
            if d["kind"] == "claim":
                for j in access:
                    b = read(root, j, "item")
                    if b["kind"] == "evidence" and (b["subject"], b["predicate"]) == (
                        d["subject"],
                        d["predicate"],
                    ):
                        yield opt(
                            "verify",
                            f"{d['subject']} {d['text'][:40]} / {b['text'][:40]}",
                            [i, j],
                        )

    def events(self, root, scope, confirmed):
        check(root.version.ref == WorldRef(scope.world_id, scope.branch_id))
        role = scope.role_id
        access = rights(root, role)
        for i, e in records(root, "event"):
            if e["holder"] != role or i in confirmed:
                continue
            step = read(root, e["step"], "step")
            subject = step["subject"]
            text, source = "", ""
            if e["item"]:
                if e["item"] not in access:
                    continue
                d = read(root, e["item"], "item")
                subject = d["subject"]
                text = d["text"]
                source = read(root, d["source"], "source")["label"]
            status = "CLAIM" if e["item"] and d["kind"] == "claim" else e["status"]
            yield EventRef(
                i,
                {scope},
                "info",
                {
                    "subject": subject,
                    "status": status,
                    "text": text,
                    "source": source,
                    "tick": e["at"],
                },
            )

    def message(self, root, p, recipient, text):
        if not self.communication:
            return []
        opt = next(
            (
                o
                for o in self.communication.options(root, p.binding.scope.role_id)
                if o.kind == "send_message" and o.label == "私信 " + recipient
            ),
            None,
        )
        check(opt)
        change = self.communication.resolve(
            root,
            replace(
                p, kind="send_message", target=opt.target, validated_args={"text": text}
            ),
        )
        check(change)
        return list(change.operations)

    def resolve(self, root, p):
        scope = p.binding.scope
        role = scope.role_id
        check(
            root.version.ref == WorldRef(scope.world_id, scope.branch_id)
            and p.base_revision == root.version.revision,
            "STALE_BASE",
        )
        args = p.validated_args
        opt = next(
            (
                o
                for o in self.options(root, role)
                if (o.kind, o.target) == (p.kind, p.target)
            ),
            None,
        )
        check(opt)
        try:
            self.codec.check(opt.args_schema, args)
        except ValueError:
            raise WorldError("INVALID_ARGUMENT") from None
        for value in args.values():
            if isinstance(value, str):
                check(0 < len(value.strip()) <= 512 and value.isprintable())
        key = self.key(role, p.request_id)
        i = key + ".step"
        now = tick(root)
        ops = []
        target = json.loads(opt.target)
        kind = p.kind.split(".")[1]
        d = {
            "actor": role,
            "recipient": "",
            "subject": "",
            "query": "",
            "channel": kind,
            "intent": "",
            "state": "COMPLETED",
            "fee": 0,
            "duration": 0,
            "due": 0,
            "account": "",
            "payee": "",
            "samples": (),
            "case": "",
            "sampled_at": now,
        }
        if kind == "search":
            docs = {i: read(root, i, "item") for i in rights(root, role)}
            visible = {k: v["text"] for k, v in docs.items() if valid(v, now)}
            results = self.retrieval.ranked(visible, args["query"], "hybrid")[:10]
            d.update(query=args["query"], samples=results)
            for n, k in enumerate(results):
                status = "CLAIM" if docs[k]["kind"] == "claim" else "RETRIEVED"
                ops.extend(event(key + f".notice{n}", role, i, status, now, k))
            if not results:
                ops.extend(event(key + ".notice", role, i, "NO_FINDING", now))
        elif kind == "investigate":
            subject, name = target
            channel = next(
                c for c in self.rules.channels(root, role, subject) if c.name == name
            )
            check(
                args["max_cost"] >= channel.fee
                and args["max_ticks"] >= channel.duration
            )
            query = args["query"]
            intent = self.rules.parse(name, query)
            check(intent, "CLARIFY")
            d.update(subject=subject, channel=name, query=query, intent=intent)
            if channel.duration or channel.fee:
                check(root.component("tx.clock", "tx.clock") and channel.duration > 0)
                d.update(
                    fee=channel.fee,
                    duration=channel.duration,
                    account=self.rules.account(role),
                    payee=channel.payee,
                    state="QUOTED",
                    due=now + channel.quote_ttl,
                )
                ops.extend(event(key + ".notice", role, i, "QUOTED", now))
            else:
                samples = self.sample(root, d)
                d.update(samples=samples)
                ops.extend(deliver(key + ".grant", role, i, "OBSERVED", now, samples))
        elif kind == "ask":
            subject, other = target
            d.update(
                subject=subject,
                recipient=other,
                state="AWAITING_REPLY",
                due=now + self.rules.reply_ttl
                if getattr(self.rules, "reply_ttl", 0)
                else 0,
                query=args["text"],
            )
            ops.extend(self.message(root, p, other, args["text"]))
            ops.extend(event(key + ".notice", other, i, "QUESTION", now))
        elif kind in ("answer", "decline", "accept_cost", "cancel"):
            i = target[0]
            d = dict(read(root, i, "step"))
            if kind in ("answer", "decline"):
                if kind == "answer":
                    check(
                        self.rules.claim_allowed(
                            d["subject"], args["predicate"], args["value"]
                        )
                    )
                    ops.extend(self.message(root, p, d["actor"], args["text"]))
                    doc = key + ".claim"
                    ops.extend(
                        item(
                            doc,
                            d["subject"],
                            args["predicate"],
                            "info.actor." + role,
                            args["text"],
                            value=args["value"],
                            kind="claim",
                            root=root,
                            start=now,
                        )
                    )
                    ops.extend(grant(key + ".own", role, doc, at=now))
                    ops.extend(
                        deliver(key + ".grant", d["actor"], i, "CLAIM", now, (doc,))
                    )
                    d.update(state="COMPLETED", samples=(doc,))
                else:
                    d.update(state="DECLINED")
                    ops.extend(event(key + ".notice", d["actor"], i, "DECLINED", now))
            else:
                check(now < d["due"])
                diff = 0
                if kind == "cancel":
                    diff = -d["fee"] if d["state"] == "RUNNING" else 0
                    d.update(state="CANCELLED")
                else:
                    samples = self.sample(root, d)
                    diff = d["fee"]
                    d.update(
                        state="RUNNING",
                        due=now + d["duration"],
                        samples=samples,
                        sampled_at=now,
                    )
                if diff:
                    a = root.component(d["account"], "tx.balance")
                    b = root.component(d["payee"], "tx.balance")
                    check(
                        a
                        and b
                        and a.data["owner"] == role
                        and a.data["unit"] == b.data["unit"]
                        and d["account"] != d["payee"]
                    )
                    held = a.data["held"] + diff
                    check(0 <= held <= a.data["total"])
                    ops.append(
                        ReplaceComponent(
                            d["account"], "tx.balance", dict(a.data, held=held)
                        )
                    )
                ops.extend(event(key + ".notice", role, i, d["state"], now))
        elif kind == "disclose":
            parent, other = target
            doc = read(root, parent, "grant")["item"]
            d.update(
                subject=read(root, doc, "item")["subject"],
                recipient=other,
                samples=(doc,),
            )
            ops.extend(grant(key + ".copy", other, doc, at=now, parent=parent))
            ops.extend(event(key + ".notice", other, i, "DISCLOSED", now, doc))
        elif kind == "verify":
            claim, evidence = target
            result = verify(root, claim, evidence)
            doc = key + ".verdict"
            d.update(subject=read(root, claim, "item")["subject"], samples=(doc,))
            ops.extend(
                item(
                    doc,
                    d["subject"],
                    "verification",
                    "info.verifier",
                    result,
                    kind="verdict",
                    root=root,
                    start=now,
                )
            )
            for n, ref in enumerate(target):
                ops.append(link(key + ".ref" + str(n), doc, ref, audience=(role,)))
            ops.extend(deliver(key + ".grant", role, i, "VERDICT", now, (doc,)))
        else:
            check(False)
        if root.entity(i):
            ops.append(ReplaceComponent(i, "info.step", d))
        else:
            d["case"] = json.dumps([role, d["subject"]])
            ops.extend(entity(i, "step", **d))
        ops.extend(
            entity(
                key,
                "operation",
                actor=role,
                request=p.request_id,
                command=self.command(p),
                result=i,
            )
        )
        return ChangeSet(root.version, p.request_id, ops)

    def sample(self, root, d):
        check(self.rules.permit(root, d))
        ids = tuple(self.rules.sample(root, d))
        for i in ids:
            doc = read(root, i, "item")
            check(doc["subject"] == d["subject"] and valid(doc, tick(root)))
        return ids

    @staticmethod
    def command(p):
        return json.dumps([p.kind, p.target, plain(p.validated_args)], sort_keys=True)

    def submit(self, world, p, authorize):
        scope = p.binding.scope
        ref = WorldRef(scope.world_id, scope.branch_id)
        check(authorize(p) is True, "BINDING_REVOKED")
        root = world.head(ref)
        key = self.key(scope.role_id, p.request_id)
        if root.entity(key):
            op = read(root, key, "operation")
            check(op["command"] == self.command(p), "KEY_CONFLICT")
            return op["result"]
        check(root.version.revision == p.base_revision, "STALE_BASE")
        change = self.resolve(root, p)
        try:
            world.commit(change, proposal=p, authorize=authorize)
        except WorldError as error:
            if (
                str(error) != "STALE_BASE"
                or not world.head(ref).entity(key)
                or not authorize(p)
            ):
                raise
            check(
                read(world.head(ref), key, "operation")["command"] == self.command(p),
                "KEY_CONFLICT",
            )
        return read(world.head(ref), key, "operation")["result"]

    def reserved(self, root):
        balances = Counter()
        for _, d in records(root, "step"):
            if d["state"] == "RUNNING" and d["fee"]:
                balances[d["account"]] += d["fee"]
        return balances

    def deadlines(self, root):
        return [
            d["due"]
            for _, d in records(root, "step")
            if d["due"] and d["state"] in ("QUOTED", "RUNNING", "AWAITING_REPLY")
        ]

    def at_tick(self, batch, now):
        for i, d in records(batch.root, "step"):
            if (
                d["state"] not in ("QUOTED", "RUNNING", "AWAITING_REPLY")
                or d["due"] != now
            ):
                continue
            if d["state"] in ("QUOTED", "AWAITING_REPLY"):
                status = "EXPIRED"
            else:
                ok = self.rules.permit(batch.root, d)
                status = "COMPLETED" if ok else "CANCELLED"
                fee = d["fee"]
                if fee:
                    account = d["account"]
                    a = batch.read(account, "tx.balance")
                    batch.update(
                        account,
                        "tx.balance",
                        held=a["held"] - fee,
                        total=a["total"] - (fee if ok else 0),
                    )
                    if ok:
                        b = batch.read(d["payee"], "tx.balance")
                        batch.update(d["payee"], "tx.balance", total=b["total"] + fee)
            batch.update(i, "info.step", state=status)
            if status == "COMPLETED":
                batch.ops.extend(
                    deliver(i + ".result", d["actor"], i, "REPORT", now, d["samples"])
                )
            else:
                batch.ops.extend(event(i + ".end", d["actor"], i, status, now))


class Policy:
    def __init__(self, base, service, root):
        self.base, self.service, self.root = base, service, root
        self.facts = base.facts
        self.feedback = base.feedback

    def options(self, ctx, view):
        yield from self.base.options(ctx, view)
        yield from self.service.options(self.root, ctx.binding.scope.role_id)

    def observe(self, ctx, event):
        if event.channel != "info":
            return self.base.observe(ctx, event)
        claim = event.data["status"] == "CLAIM"
        return ObservationDraft(
            "info.notice",
            event.data,
            "claim" if claim else "record",
            event.data["source"] if claim else None,
        )
