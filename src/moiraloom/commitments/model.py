"""Closed World schemas and trusted, scenario-supplied agreement plans."""

from collections.abc import Callable
from dataclasses import dataclass

from ..world import ComponentSpec, RelationSpec, WorldError
from ..world.changes import AddComponent, CreateEntity

CLOCK = "tx.clock"
EVENT = {"seq": int, "kind": str, "actor": str, "offer": str, "tick": int}
LEG = {
    "kind": str,
    "debtor": str,
    "creditor": str,
    "resource": str,
    "quantity": int,
    "unit": str,
}
FIELDS = {
    CLOCK: {"tick": int, "seq": int, "manifest": (str,)},
    "tx.balance": {"owner": str, "unit": str, "total": int, "held": int},
    "tx.offer": {
        "thread": str,
        "seq": int,
        "author": str,
        "state": str,
        "created": int,
        "template": str,
        "target": str,
        "parties": (str,),
        "required": (str,),
        "expires": int,
        "due": int,
        "condition_by": int,
        "legs": (LEG,),
    },
    "tx.agreement": {"state": str, "formed": int, "condition": str},
    "tx.duty": dict(offer=str, slot=int, state=str, done=int, **LEG),
    "tx.hold": {"state": str},
    "tx.proof": {"issuer": str, "tick": int, "evidence": str},
    "tx.event": dict(**EVENT, audience=(str,), op_id=str),
    "tx.operation": {
        "actor": str,
        "op_id": str,
        "command": str,
        "result": str,
        "offer": str,
        "events": (str,),
    },
}
RELATIONS = {
    "tx.locks": RelationSpec({}, source_requires=("tx.hold",), max_in=1, max_out=1),
    "tx.revises": RelationSpec(
        {},
        source_requires=("tx.offer",),
        target_requires=("tx.offer",),
        max_in=1,
        max_out=1,
    ),
    "tx.consent": RelationSpec(
        {"tick": int, "op_id": str}, target_requires=("tx.offer",)
    ),
}


@dataclass(frozen=True)
class Leg:
    """A balance account, an exclusive asset or a verifiable task."""

    kind: str
    debtor: str
    creditor: str
    resource: str
    quantity: int = 1
    unit: str = "item"


@dataclass(frozen=True)
class Plan:
    required: tuple[str, ...]
    legs: tuple[Leg, ...]
    due: int
    expires: int = 0
    condition_by: int = 0


@dataclass(frozen=True)
class Template:
    key: str
    fields: dict
    targets: Callable  # (root, actor) -> iterable of server-bound targets
    expand: Callable  # (root, actor, target, args) -> Plan
    verify: Callable  # (root, duty, evidence_ref) -> bool
    unilateral: bool = False
    timed: bool = True
    # Called with root, command, original author, subject and terms.
    check_action: Callable | None = None


def require(ok, code="UNAVAILABLE"):
    if not ok:
        raise WorldError(code)


def get(root, eid, key):
    record = root.component(eid, key)
    require(record is not None)
    return record.data


def rows(root, key):
    for eid in sorted(root.members("by", key)):
        yield eid, get(root, eid, key)


def create(eid, key, **data):
    return (CreateEntity(eid), AddComponent(eid, key, data))


def account(eid, owner, unit, total):
    return create(eid, "tx.balance", owner=owner, unit=unit, total=total, held=0)


def components(templates):
    return {
        k: ComponentSpec(v)
        for k, v in {**FIELDS, **{t.key: t.fields for t in templates}}.items()
    }
