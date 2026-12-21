"""World schemas. One item is one independently disclosable field group."""

from dataclasses import dataclass

from ..world import ComponentSpec, RelationSpec, WorldError
from ..world.changes import AddComponent, AddRelation, CreateEntity


def check(value, reason="UNAVAILABLE"):
    if not value:
        raise WorldError(reason)


def read(root, i, k):
    v = root.component(i, "info." + k)
    check(v)
    return v.data


def records(root, k):
    for i in sorted(root.members("by", "info." + k)):
        yield i, read(root, i, k)


def entity(i, k, **data):
    return [CreateEntity(i), AddComponent(i, "info." + k, data)]


def tick(root):
    clock = root.component("tx.clock", "tx.clock")
    return clock.data["tick"] if clock else 0


FIELDS = {
    "source": {"label": str, "authority": (str,)},
    "item": {
        "subject": str,
        "predicate": str,
        "kind": str,
        "source": str,
        "text": str,
        "value": str,
        "start": int,
        "end": int,
        "recorded": int,
        "branch": str,
        "revision": int,
    },
    "grant": {
        "holder": str,
        "item": str,
        "share": bool,
        "acquired": int,
        "expires": int,
        "parent": str,
        "revoked": bool,
    },
    "step": {
        "actor": str,
        "subject": str,
        "channel": str,
        "query": str,
        "intent": str,
        "recipient": str,
        "state": str,
        "fee": int,
        "duration": int,
        "due": int,
        "account": str,
        "payee": str,
        "samples": (str,),
        "case": str,
        "sampled_at": int,
    },
    "event": {"holder": str, "item": str, "step": str, "status": str, "at": int},
    "operation": {"actor": str, "request": str, "command": str, "result": str},
}
COMPONENTS = {"info." + k: ComponentSpec(v) for k, v in FIELDS.items()}
RELATIONS = {
    "info." + k: RelationSpec(
        {"audience": (str,)},
        source_requires=("info.item",),
        target_requires=("info.item",),
        acyclic=k in ("from", "supersedes"),
    )
    for k in ("from", "supersedes", "supports", "contradicts", "related")
}


def link(key, child, parent, kind="from", audience=("*",)):
    return AddRelation(key, "info." + kind, child, parent, {"audience": audience})


def item(
    i,
    subject,
    predicate,
    source,
    text,
    *,
    kind="evidence",
    value="",
    start=0,
    end=0,
    root=None,
):
    return entity(
        i,
        "item",
        subject=subject,
        predicate=predicate,
        source=source,
        text=text,
        kind=kind,
        value=value,
        start=start,
        end=end,
        recorded=tick(root) if root else 0,
        branch=root.version.ref.branch_id if root else "main",
        revision=root.version.revision + 1 if root else 1,
    )


def grant(i, holder, key, *, share=False, at=0, expires=0, parent=""):
    return entity(
        i,
        "grant",
        holder=holder,
        item=key,
        share=share,
        acquired=at,
        expires=expires,
        parent=parent,
        revoked=False,
    )


def valid(d, at):
    return d["start"] <= at and (not d["end"] or at < d["end"])


@dataclass(frozen=True)
class Channel:
    name: str
    fee: int = 0
    duration: int = 0
    payee: str = ""
    quote_ttl: int = 2


@dataclass(frozen=True)
class SearchSpec:
    query: str = ""
    subject: str = ""
    predicate: str = ""
    kind: str = ""
    valid_at: int | None = None
    mode: str = "hybrid"
    limit: int = 10
    cursor: str = ""
    origin: str = ""
    depth: int = 0
    source: str = ""


@dataclass(frozen=True)
class Page:
    hits: tuple
    cursor: str = ""
