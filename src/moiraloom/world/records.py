"""World-local IDs resolve only against a pinned version."""

from dataclasses import dataclass

from ..contracts.messages import Object, freeze


class WorldError(ValueError):
    """Internal errors. Project a public reason before delivering to a role."""


def identifier(x):
    if type(x) is not str or not x.strip():
        raise WorldError("INVALID_ID")
    x.encode("utf8")
    return x


def payload(data):
    value = freeze(data)
    if not hasattr(value, "items"):
        raise WorldError("INVALID_VALUE")
    return value


@dataclass(frozen=True, slots=True)
class WorldRef:
    world_id: str
    branch_id: str

    def __post_init__(self):
        identifier(self.world_id)
        identifier(self.branch_id)


@dataclass(frozen=True, slots=True)
class VersionRef:
    ref: WorldRef
    revision: int

    def __post_init__(self):
        if (
            type(self.ref) is not WorldRef
            or type(self.revision) is not int
            or self.revision < 0
        ):
            raise WorldError("INVALID_VERSION")


@dataclass(frozen=True, slots=True)
class EntityRecord:
    entity_id: str
    created_at: VersionRef
    tags: tuple[str, ...] = ()

    def __post_init__(self):
        identifier(self.entity_id)
        if type(self.tags) not in (list, tuple):
            raise WorldError("INVALID_TAGS")
        object.__setattr__(
            self, "tags", tuple(sorted({identifier(t) for t in self.tags}))
        )


@dataclass(frozen=True, slots=True)
class ComponentRecord:
    entity_id: str
    type_key: str
    schema_version: int
    data: Object
    last_change: VersionRef

    def __post_init__(self):
        identifier(self.entity_id)
        identifier(self.type_key)
        object.__setattr__(self, "data", payload(self.data))


@dataclass(frozen=True, slots=True)
class RelationRecord:
    relation_id: str
    kind: str
    source: str
    target: str
    schema_version: int
    data: Object
    last_change: VersionRef

    def __post_init__(self):
        for name in (self.relation_id, self.kind, self.source, self.target):
            identifier(name)
        object.__setattr__(self, "data", payload(self.data))
