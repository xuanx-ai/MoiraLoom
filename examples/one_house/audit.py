"""Offline consistency checks for an open-market session (static membership)."""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from moiraloom import communication as comm
from moiraloom.actions import ActionRejected
from moiraloom.communication.catalog import edges, target
from moiraloom.contracts.codec import plain
from moiraloom.contracts.internal import Binding, BoundProposal, Scope
from moiraloom.contracts.messages import freeze
from moiraloom.world import World, WorldError, WorldRef
from scenarios.real_estate.market import OPEN_MARKET, TRADE_MARKET


def require(condition, label):
    if not condition:
        raise ValueError(label)


class TradeReplay:
    """Rebuild from the journal, including the exact ownership at each input."""

    def __init__(self, app):
        self.app = app
        self.world = app.world
        self.progress = defaultdict(comm.Progress)
        self.pending = {}
        self.permissions = {}

    def scope(self, role):
        ref = self.world.ref
        return Scope(ref.world_id, ref.branch_id, role)

    def check(self, role, view):
        root = self.world.head()
        scope = self.scope(role)
        require(
            plain(freeze(self.app.select(root, scope))) == view["facts"],
            "trade visibility",
        )
        progress = self.progress[role]
        events = list(self.app.commitments.events(root, scope, progress.confirmed))
        if self.app.information:
            events = (
                list(self.app.information.events(root, scope, progress.confirmed))
                + events
            )
        events.extend(comm.Inbox().events(root, scope, progress))
        # Delivery keeps unconfirmed observations in front after a rejected turn.
        permissions = (
            comm.access(root, role),
            self.app.commitments.allowed(root, role),
            self.app.information.permissions(root, role)
            if self.app.information
            else None,
        )
        previous = (
            self.pending.get(role, [])
            if self.permissions.get(role) == permissions
            else []
        )
        self.permissions[role] = permissions
        by_id = {e.event_id: e for e in events}
        batch = (
            [by_id[i] for i in previous]
            + [e for e in events if e.event_id not in previous]
        )[:20]

        def content(data):
            # Conversation handles rotate on every new binding.
            return {
                k: v for k, v in data.items() if k not in ("conversation", "parent")
            }

        require(
            [content(e.data) for e in batch] == [content(m) for m in view["messages"]],
            "trade inbox",
        )
        self.pending[role] = [e.event_id for e in batch]

    def apply(self, r):
        role = r["role"]
        kind = r["action"]
        root = self.world.head()
        p = BoundProposal(
            Binding(self.scope(role), "audit", "audit", 1),
            r["request_id"],
            root.version.revision,
            1,
            kind,
            r["target"],
            r["args"],
        )
        try:
            if kind.startswith("info."):
                self.app.information.submit(self.world, p, lambda _: True)
            elif kind.startswith("tx."):
                self.app.commitments.submit(self.world, p, lambda _: True)
            elif kind != "wait":
                resolver = (
                    self.app.communication.resolve
                    if kind in comm.KINDS
                    else self.app.resolve
                )
                change = resolver(root, p)
                if change is None:
                    raise WorldError("rejected")
                self.world.commit(change, proposal=p, authorize=lambda _: True)
        except WorldError as error:
            r["replay_reason"] = str(error)
            if isinstance(error, ActionRejected):
                require(r.get("detail") == error.detail, "unexpected rejection detail")
            require(
                r["status"]
                == (
                    str(error) if isinstance(error, ActionRejected) else "NOT_AVAILABLE"
                )
                and root is self.world.head(),
                "unexpected rejection",
            )
        else:
            require(r["status"] == "RECORDED", "unexpected success")
            self.progress[role].confirm(self.pending.pop(role))
        require(self.world.head().version.revision == r["revision"], "trade revision")


def audit(path, *, allow_partial=False):
    rows = [
        json.loads(s)
        for s in (path / "events.jsonl").read_text(encoding="utf8").splitlines()
    ]
    facts = (path / "world.json").read_bytes()
    ref = WorldRef(**json.loads(facts)["version"]["ref"])
    from scenarios.real_estate import INFORMATION_MARKET
    from scenarios.real_estate.investigation import CHECKED_MARKET

    checked = rows[0].get("protocol") == "info-v2"
    information = checked or rows[0].get("protocol") == "info-v1"
    trade = information or rows[0].get("protocol") == "trade-v1"
    scenario = (
        CHECKED_MARKET
        if checked
        else INFORMATION_MARKET
        if information
        else TRADE_MARKET
        if trade
        else OPEN_MARKET
    ).build(ref)
    replay = TradeReplay(scenario) if trade else None
    root = World.from_snapshot(scenario.world.catalog, facts).head()
    start = rows[0]
    roles = start["order"]
    pids = {r["role"]: r["pid"] for r in rows if r["event"] == "ready" and r["sandbox"]}
    require(
        set(pids) == set(roles) and len(set(pids.values())) == len(roles),
        "missing isolated seats",
    )
    complete = rows[-1]["event"] == "cleanup" and rows[-1]["status"] == "confirmed"
    require(complete or (allow_partial and rows[-1]["event"] == "error"), "cleanup")
    offers = [e for e in root.records("relation") if e.kind == "offer"]
    messages = {}
    for component in root.records("component"):
        if component.type_key != "comm_message":
            continue
        mid = component.entity_id
        room = target(root, mid, "in")
        audience = {e.target for e in edges(root, mid, "visible")}
        members = {
            e.source
            for e in edges(root, room, "member", "in")
            if e.data["state"] == "joined"
        }
        require(audience == members, "unexpected audience or changing membership")
        messages[component.data["origin_revision"]] = (
            target(root, mid, "author"),
            component.data["text"],
            room,
            audience,
        )
    seen = defaultdict(set)
    current = {
        h.entity_id: h.data["price"]
        for h in scenario.world.head().records("component")
        if h.type_key == "listing"
    }
    commits = []
    elapsed = []
    inputs = []
    usage = Counter()
    rev = 1
    for r in rows:
        role = r.get("role")
        if replay and r["event"] == "advance":
            scenario.commitments.advance(scenario.world, r["tick"])
            rev = scenario.world.head().version.revision
            require(rev == r["revision"], "advance revision")
        if r["event"] == "result":
            elapsed.append(r["elapsed"])
            usage.update(
                {
                    k: v or 0
                    for k, v in (r["usage"] or {}).items()
                    if k in ("prompt", "completion", "cache_read")
                }
            )
        if r["event"] == "input" or (r["event"] == "commit" and role == "M1"):
            if role == "M1":
                view = json.loads(
                    (path / f"view-{r['round']}.json").read_text(encoding="utf8")
                )
            else:
                view = r
                inputs.append((r["round"], role))
            f = view["facts"]
            require(
                f["context"] == root.component(role, "profile").data["context"],
                "wrong role context",
            )
            require(
                {h["id"]: h["price"] for h in f["homes"]} == current,
                "wrong listing prices",
            )
            if replay:
                replay.check(role, view)
            at_input = scenario.world.head() if replay else root
            mine = {e.target for e in edges_of_kind(at_input, role, "owns")}
            require({h["id"] for h in f["homes"] if h["mine"]} == mine, "ownership")
            visible = Counter(
                (e.source, e.target, e.data["amount"])
                for e in offers
                if e.last_change.revision <= rev
                and (role == e.source or e.target in mine)
            )
            require(
                visible
                == Counter((o["buyer"], o["home"], o["amount"]) for o in f["offers"]),
                "offer disclosure",
            )
            expected = {
                v: (author, text)
                for v, (author, text, _, aud) in messages.items()
                if v <= rev and role in aud and author != role and v not in seen[role]
            }
            require(
                Counter(expected.values())
                == Counter(
                    (m["speaker"], m["text"])
                    for m in view["messages"]
                    if "speaker" in m
                )
                or replay is not None,
                "unexpected inbox",
            )
            seen[role].update(expected)
        if r["event"] != "commit":
            continue
        if replay:
            replay.apply(r)
        else:
            require(r["status"] == "RECORDED", "unaccepted decision")
        act = r["action"]
        if act != "wait" and r["status"] == "RECORDED":
            rev += 1
        require(rev == r["revision"], "unexpected revision")
        destination = r["target"]
        if information and act.startswith("info."):
            destination = None
            if r["status"] == "RECORDED":
                from moiraloom.information.model import read

                op = read(
                    root, scenario.information.key(role, r["request_id"]), "operation"
                )
                step = read(root, op["result"], "step")
                destination = step["subject"]
                if act == "info.investigate":
                    destination += " " + step["channel"]
        if (
            act
            in ("send_message", "reply_message", "publish", "info.ask", "info.answer")
            and r["status"] == "RECORDED"
        ):
            sender, text, room, aud = messages[rev]
            require(
                sender == role and text == r["args"]["text"].strip(), "message mismatch"
            )
            destination = ",".join(sorted(aud - {sender}))
        if act == "offer":
            require(
                any(
                    e.source == role
                    and e.target == destination
                    and e.last_change.revision == rev
                    and e.data["amount"] == r["args"]["amount"]
                    for e in offers
                ),
                "offer mismatch",
            )
        if act == "reprice" and r["status"] == "RECORDED":
            current[destination] = r["args"]["amount"]
        commits.append(
            {
                "round": r["round"],
                "role": role,
                "action": act,
                "to": destination,
                **({"status": r["status"]} if information else {}),
                **(
                    {"replay_reason": r["replay_reason"]}
                    if "replay_reason" in r
                    else {}
                ),
                "args": r["args"],
                "revision": rev,
            }
        )
    if replay:
        require(
            scenario.world.export(scenario.world.head().version) == facts,
            "trade replay mismatch",
        )
    rounds = max((c["round"] for c in commits), default=0)
    require(
        len(offers) == sum(c["action"] == "offer" for c in commits), "unexpected offer"
    )
    require(
        len(messages)
        == sum(
            c["action"]
            in ("send_message", "reply_message", "publish", "info.ask", "info.answer")
            and c.get("status", "RECORDED") == "RECORDED"
            for c in commits
        ),
        "unexpected message",
    )
    expected_turns = [
        (i, role) for i in range(1, start["rounds"] + 1) for role in ["M1", *roles]
    ]
    expected_inputs = [t for t in expected_turns if t[1] != "M1"]
    require(inputs == expected_inputs[: len(inputs)], "turn sequence")
    require(
        [(r["round"], r["role"]) for r in commits] == expected_turns[: len(commits)],
        "commit sequence",
    )
    if complete:
        require(
            len(commits) == 9 * rounds and len(inputs) == len(roles) * rounds,
            "incomplete round",
        )
    require(
        root.version.revision == rev
        and all(
            root.component(k, "listing").data["price"] == v for k, v in current.items()
        ),
        "world mismatch",
    )
    return {
        "complete": complete,
        "protocol": start.get("protocol", "indexed-v1"),
        "inputs": len(inputs),
        "message_checks": (
            sum(len(p.confirmed) for p in replay.progress.values())
            if replay
            else sum(map(len, seen.values()))
        ),
        "model": start["model"],
        "plugin": start["plugin"],
        "runtime": start["runtime"],
        "roles": roles,
        "results": dict(Counter(r["status"] for r in rows if r["event"] == "result")),
        "extra_calls": len(elapsed) - len(inputs),
        "invalid": sum(
            r["event"] == "invalid" or r.get("reason") == "schema" for r in rows
        ),
        "usage": usage or None,
        "tool_calls": sum(r["tools"] for r in rows if r["event"] == "result"),
        "last_action_sec": max(r["seconds"] for r in rows if r["event"] == "commit"),
        "confirmed_cleanup": complete,
        "act_seconds_by_round": [
            round(
                sum(
                    r["elapsed"]
                    for r in rows
                    if r["event"] == "result" and r["round"] == i
                ),
                2,
            )
            for i in range(1, rounds + 1)
        ],
        "median_sec": round(median(elapsed), 2) if elapsed else None,
        "max_sec": round(max(elapsed), 2) if elapsed else None,
        "startup_sec": max(r["seconds"] for r in rows if r["event"] == "ready"),
        "agent_sec": round(sum(elapsed), 2),
        "total_sec": rows[-1]["seconds"],
        "actions": dict(Counter(c["action"] for c in commits if c["role"] != "M1")),
        "prices": current,
        "commits": commits,
    }


def edges_of_kind(root, role, kind):
    return (root.relation(i) for i in root.members("out", role, kind))


if __name__ == "__main__":
    print(
        json.dumps(
            audit(Path(sys.argv[1]), allow_partial="--partial" in sys.argv[2:]),
            ensure_ascii=False,
            indent=2,
        )
    )
