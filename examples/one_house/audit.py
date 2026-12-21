"""Offline consistency checks for an open-market session (static membership)."""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from moiraloom.communication.catalog import edges, target
from moiraloom.world import World, WorldRef
from scenarios.real_estate.market import OPEN_MARKET


def require(condition, label):
    if not condition:
        raise ValueError(label)


def audit(path, *, allow_partial=False):
    rows = [
        json.loads(s)
        for s in (path / "events.jsonl").read_text(encoding="utf8").splitlines()
    ]
    facts = (path / "world.json").read_bytes()
    ref = WorldRef(**json.loads(facts)["version"]["ref"])
    scenario = OPEN_MARKET.build(ref)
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
            mine = {e.target for e in edges_of_kind(root, role, "owns")}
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
                == Counter((m["speaker"], m["text"]) for m in view["messages"]),
                "unexpected inbox",
            )
            seen[role].update(expected)
        if r["event"] != "commit":
            continue
        require(r["status"] == "RECORDED", "unaccepted decision")
        act = r["action"]
        if act != "wait":
            rev += 1
        require(rev == r["revision"], "unexpected revision")
        destination = r["target"]
        if act in ("send_message", "reply_message", "publish"):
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
        if act == "reprice":
            current[destination] = r["args"]["amount"]
        commits.append(
            dict(
                round=r["round"],
                role=role,
                action=act,
                to=destination,
                args=r["args"],
                revision=rev,
            )
        )
    rounds = max((c["round"] for c in commits), default=0)
    require(
        len(offers) == sum(c["action"] == "offer" for c in commits), "unexpected offer"
    )
    require(
        len(messages)
        == sum(
            c["action"] in ("send_message", "reply_message", "publish") for c in commits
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
    return dict(
        complete=complete,
        protocol=start.get("protocol", "indexed-v1"),
        inputs=len(inputs),
        message_checks=sum(map(len, seen.values())),
        model=start["model"],
        plugin=start["plugin"],
        runtime=start["runtime"],
        roles=roles,
        results=dict(Counter(r["status"] for r in rows if r["event"] == "result")),
        extra_calls=len(elapsed) - len(inputs),
        invalid=sum(
            r["event"] == "invalid" or r.get("reason") == "schema" for r in rows
        ),
        usage=usage or None,
        tool_calls=sum(r["tools"] for r in rows if r["event"] == "result"),
        last_action_sec=max(r["seconds"] for r in rows if r["event"] == "commit"),
        confirmed_cleanup=complete,
        act_seconds_by_round=[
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
        median_sec=round(median(elapsed), 2) if elapsed else None,
        max_sec=round(max(elapsed), 2) if elapsed else None,
        startup_sec=max(r["seconds"] for r in rows if r["event"] == "ready"),
        agent_sec=round(sum(elapsed), 2),
        total_sec=rows[-1]["seconds"],
        actions=dict(Counter(c["action"] for c in commits if c["role"] != "M1")),
        prices=current,
        commits=commits,
    )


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
