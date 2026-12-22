"""Trusted role command boundary and deterministic system transitions."""

import json
import re
from collections import Counter
from dataclasses import asdict

from ..contracts.codec import plain
from ..contracts.schemas import Schemas
from ..visibility.policy import EventRef, ObservationDraft, OptionDraft
from ..world import WorldError, WorldRef
from .model import CLOCK, EVENT, RELATIONS, components, create, get, require, rows
from .rules import Batch, title


def signed(root, oid):
    return {root.relation(r).source for r in root.members("in", oid, "tx.consent")}


def canonical(cmd):
    return json.dumps(
        [cmd.kind, cmd.target, plain(cmd.validated_args)],
        sort_keys=True,
        separators=(",", ":"),
    )


def check_scope(root, scope):
    require(
        root.version.ref == WorldRef(scope.world_id, scope.branch_id), "INVALID_BINDING"
    )


def operation(root, actor, rid):
    return next(
        (
            v
            for _, v in rows(root, "tx.operation")
            if (v["actor"], v["op_id"]) == (actor, rid)
        ),
        None,
    )


class CommitmentService:
    relations = RELATIONS

    def __init__(
        self, templates, *, timed=True, version="1", allowed=lambda root, role: True
    ):
        templates = tuple(templates)
        self.templates = {t.key: t for t in templates}
        self.components = components(templates)
        require(
            len(self.templates) == len(templates)
            and all(
                re.fullmatch(r".+\.v[1-9][0-9]*", t.key) and not t.key.startswith("tx.")
                for t in templates
            )
        )
        self.clock_participants = ()
        self.timed = timed
        self.allowed = allowed
        self.manifest = (
            version,
            str(timed),
            *sorted(f"{t.key}:{t.unilateral}:{t.timed}" for t in templates),
        )
        self.schemas = {
            "tx.empty": {},
            "tx.evidence": {"evidence_ref": str},
            "tx.notice": EVENT,
            **{t.key: t.fields for t in templates},
        }
        self.codec = Schemas(self.schemas)

    def initial(self):
        return create(CLOCK, CLOCK, tick=0, seq=0, manifest=self.manifest)

    def validate(self, root, affected):
        require(get(root, CLOCK, CLOCK)["manifest"] == self.manifest, "RULE_VERSION")
        clock = get(root, CLOCK, CLOCK)
        require(
            clock["tick"] >= 0 and clock["seq"] == len(root.members("by", "tx.event")),
            "INVALID_CLOCK",
        )
        reserved = Counter()
        for participant in self.clock_participants:
            reserved.update(participant.reserved(root))
        seen = set()
        threads = set()
        for oid, o in rows(root, "tx.offer"):
            require(
                o["template"] in self.templates and root.component(oid, o["template"]),
                "RULE_VERSION",
            )
            require(
                o["state"]
                in {
                    "OPEN",
                    "SUPERSEDED",
                    "WITHDRAWN",
                    "DECLINED",
                    "REVOKED",
                    "EXPIRED",
                    "INVALIDATED",
                    "MATCHED",
                },
                "INVALID_STATE",
            )
            require(
                set(o["required"]) <= set(o["parties"])
                and all(root.entity(r) for r in o["parties"])
            )
            votes = signed(root, oid)
            require({o["author"]} <= votes <= set(o["required"]))
            if o["state"] == "OPEN":
                require(o["thread"] not in threads)
                threads.add(o["thread"])
            if o["state"] == "MATCHED":
                require(votes == set(o["required"]))
                status = get(root, oid, "tx.agreement")["state"]
                require(
                    status
                    in {"ACTIVE", "CONDITIONAL", "FULFILLED", "CANCELLED", "BREACHED"},
                    "INVALID_STATE",
                )
                active = status in (
                    "ACTIVE",
                    "CONDITIONAL",
                )
                for slot, leg in enumerate(o["legs"]):
                    i = f"{oid}.d{slot}"
                    d = get(root, i, "tx.duty")
                    require(
                        all(d[k] == v for k, v in leg.items()) and d["offer"] == oid
                    )
                    if active:
                        require(
                            d["state"]
                            in (
                                {"BLOCKED"}
                                if status == "CONDITIONAL"
                                else {"READY", "PREPARED"}
                            )
                            and d["done"] == 0
                        )
                    elif status == "FULFILLED":
                        require(d["state"] == "DONE" and d["done"] == d["quantity"])
                    else:
                        require(
                            d["state"] in {"CANCELLED", "BREACHED"} and d["done"] == 0
                        )
                    if leg["kind"] == "task":
                        continue
                    hold = (
                        "ACTIVE"
                        if active
                        else "CONSUMED"
                        if status == "FULFILLED"
                        else "RELEASED"
                    )
                    require(get(root, i, "tx.hold")["state"] == hold)
                    asset = leg["resource"]
                    if leg["kind"] == "asset":
                        require(
                            bool(root.members("pair", "tx.locks", i, asset)) == active,
                            "LOCKED",
                        )
                        if active:
                            title(root, asset, leg["debtor"])
                    elif active:
                        a = get(root, asset, "tx.balance")
                        require((a["owner"], a["unit"]) == (leg["debtor"], leg["unit"]))
                        reserved[asset] += leg["quantity"]
        for i, a in rows(root, "tx.balance"):
            key = (a["owner"], a["unit"])
            require(
                key not in seen
                and root.entity(a["owner"])
                and 0 <= a["held"] == reserved[i] <= a["total"],
                "BALANCE",
            )
            seen.add(key)
        ops = set()
        for _, op in rows(root, "tx.operation"):
            key = (op["actor"], op["op_id"])
            require(key not in ops, "KEY_CONFLICT")
            ops.add(key)

    def options(self, root, role):
        if not self.allowed(root, role):
            return
        now = get(root, CLOCK, CLOCK)["tick"]
        for t in self.templates.values():
            if self.timed or not t.timed:
                for target in t.targets(root, role):
                    yield OptionDraft("tx.propose", f"{target} {t.key}", t.key, target)
        for oid, o in rows(root, "tx.offer"):
            if (
                o["state"] != "OPEN"
                or role not in o["required"]
                or (o["expires"] and now >= o["expires"])
            ):
                continue
            if role == o["author"]:
                actions = ["withdraw"]
            elif role in signed(root, oid):
                actions = ["revoke"]
            else:
                actions = ["consent", "decline", "counter"]
            for action in actions:
                counter = action == "counter"
                label = oid + " " + o["target"] + (" 替代原提案" if counter else "")
                yield OptionDraft(
                    "tx." + action, label, o["template"] if counter else "tx.empty", oid
                )
        for i, d in rows(root, "tx.duty"):
            if d["debtor"] == role and d["state"] == "READY":
                yield OptionDraft(
                    "tx.submit_proof", i + " " + d["resource"], "tx.evidence", i
                )

    def lookup(self, root, scope, rid):
        check_scope(root, scope)
        require(self.allowed(root, scope.role_id))
        op = operation(root, scope.role_id, rid)
        if not op:
            return None
        return {
            "result": op["result"],
            "offer": op["offer"],
            "events": tuple(
                eid
                for eid in op["events"]
                if scope.role_id in get(root, eid, "tx.event")["audience"]
            ),
        }

    def replay(self, root, cmd):
        scope = cmd.binding.scope
        result = self.lookup(root, scope, cmd.request_id)
        if result:
            require(
                operation(root, scope.role_id, cmd.request_id)["command"]
                == canonical(cmd),
                "KEY_CONFLICT",
            )
        return result

    def resolve(self, root, cmd):
        role = cmd.binding.scope.role_id
        check_scope(root, cmd.binding.scope)
        require(cmd.base_revision == root.version.revision, "STALE_BASE")
        require(not self.replay(root, cmd), "KEY_CONFLICT")
        kind, target, args = cmd.kind, cmd.target, cmd.validated_args
        opts = [
            x for x in self.options(root, role) if x.kind == kind and x.target == target
        ]
        require(len(opts) == 1)
        schema = opts[0].args_schema
        try:
            self.codec.check(schema, args)
        except ValueError:
            raise WorldError("INVALID_TERMS") from None
        b = Batch(root, role, cmd.request_id)
        b.oid = target
        if kind in ("tx.propose", "tx.counter"):
            t = self.templates[schema]
            author = role
            subject = target
            previous = None
            if kind == "tx.counter":
                previous = target
                old = get(root, target, "tx.offer")
                subject = old["target"]
                author = get(root, old["thread"], "tx.offer")["author"]
                require(subject in t.targets(root, author))
            plan = t.expand(root, author, subject, args)
            if t.check_action:
                t.check_action(root, cmd, author, subject, args)
            require(
                t.timed or not (plan.due or plan.expires or plan.condition_by),
                "INVALID_TERMS",
            )
            b.propose(t, subject, args, plan, previous)
        elif kind == "tx.consent":
            offer = get(root, target, "tx.offer")
            votes = signed(root, target)
            if votes | {role} == set(offer["required"]):
                t = self.templates[offer["template"]]
                author = get(root, offer["thread"], "tx.offer")["author"]
                require(offer["target"] in t.targets(root, author), "CANNOT_MATCH")
                terms = get(root, target, t.key)
                plan = t.expand(root, author, offer["target"], terms)
                if t.check_action:
                    t.check_action(root, cmd, author, offer["target"], terms)
                require(
                    tuple(sorted(plan.required)) == offer["required"]
                    and tuple(map(asdict, plan.legs)) == offer["legs"]
                    and (plan.due, plan.expires, plan.condition_by)
                    == (offer["due"], offer["expires"], offer["condition_by"]),
                    "CANNOT_MATCH",
                )
            b.consent(target, votes)
        elif kind == "tx.submit_proof":
            d = get(root, target, "tx.duty")
            b.oid = d["offer"]
            t = self.templates[get(root, b.oid, "tx.offer")["template"]]
            require(t.verify(root, d, args["evidence_ref"]))
            b.proof(target, args["evidence_ref"])
        else:
            state = {
                "tx.decline": "DECLINED",
                "tx.withdraw": "WITHDRAWN",
                "tx.revoke": "REVOKED",
            }[kind]
            b.update(target, "tx.offer", state=state)
            b.event(target, state)
        result = next(
            b.read(e, "tx.event")["kind"]
            for e in reversed(b.events)
            if b.read(e, "tx.event")["offer"] == b.oid
        )
        b.new(
            b.events[0] + ".op",
            "tx.operation",
            actor=role,
            op_id=cmd.request_id,
            command=canonical(cmd),
            result=result,
            offer=b.oid,
            events=b.events,
        )
        return b.finish()

    def submit(self, world, cmd, authorize):
        scope = cmd.binding.scope
        ref = WorldRef(scope.world_id, scope.branch_id)
        require(authorize(cmd) is True, "BINDING_REVOKED")
        root = world.head(ref)
        saved = self.replay(root, cmd)
        if saved:
            return saved
        change = self.resolve(root, cmd)
        try:
            world.commit(change, proposal=cmd, authorize=authorize)
        except WorldError as error:
            if (
                str(error) != "STALE_BASE"
                or not authorize(cmd)
                or not self.replay(world.head(ref), cmd)
            ):
                raise
        return self.lookup(world.head(ref), scope, cmd.request_id)

    def decide_condition(self, root, oid, met):
        """Trusted scenario adjudication only. No controller route."""
        require(
            type(met) is bool
            and get(root, CLOCK, CLOCK)["tick"]
            < get(root, oid, "tx.offer")["condition_by"]
        )
        b = Batch(root, "system", "condition:" + oid)
        b.condition(oid, met)
        return b.finish()

    def next_due(self, root, to_tick):
        now = get(root, CLOCK, CLOCK)["tick"]
        require(
            self.timed and type(to_tick) is int and now <= to_tick < 2**53,
            "INVALID_TIME",
        )
        if now == to_tick:
            return None
        queue = []
        for oid, o in rows(root, "tx.offer"):
            if o["state"] == "OPEN" and o["expires"]:
                queue.append((o["expires"], oid, "EXPIRED"))
            elif o["state"] == "MATCHED":
                state = get(root, oid, "tx.agreement")["state"]
                if state == "ACTIVE" and o["due"]:
                    queue.append((o["due"], oid, "BREACHED"))
                elif state == "CONDITIONAL":
                    queue.append((o["condition_by"], oid, "CANCELLED"))
        deadlines = [
            at
            for participant in self.clock_participants
            for at in participant.deadlines(root)
        ]
        point = min([to_tick] + deadlines + [x[0] for x in queue])
        b = Batch(root, "system", f"tick:{point}")
        b.clock["tick"] = point
        for deadline, oid, state in sorted(queue):
            if deadline != point:
                continue
            if state == "EXPIRED":
                b.update(oid, "tx.offer", state=state)
                b.event(oid, state)
            elif state == "CANCELLED":
                b.condition(oid, False)
            else:
                b.close(oid, state)
        for participant in self.clock_participants:
            participant.at_tick(b, point)
        return b.finish()

    def advance(self, world, to_tick, ref=None):
        while change := self.next_due(world.head(ref), to_tick):
            world.commit(change)

    def events(self, root, scope, confirmed):
        check_scope(root, scope)
        if not self.allowed(root, scope.role_id):
            return
        for eid, e in sorted(rows(root, "tx.event"), key=lambda pair: pair[1]["seq"]):
            if eid not in confirmed and scope.role_id in e["audience"]:
                data = {k: e[k] for k in EVENT}
                if e["kind"] == "INVALIDATED":
                    data["actor"] = "system"
                yield EventRef(eid, {scope}, "tx", data)


class Policy:
    def __init__(self, base, service, root):
        self.base = base
        self.service = service
        self.root = root
        self.facts = base.facts
        self.feedback = base.feedback

    def options(self, ctx, view):
        yield from self.base.options(ctx, view)
        yield from self.service.options(self.root, ctx.binding.scope.role_id)

    def observe(self, ctx, event):
        if event.channel == "tx":
            return ObservationDraft("tx.notice", event.data, "record")
        return self.base.observe(ctx, event)
