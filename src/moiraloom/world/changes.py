"""Declarative changes. Mutable builders are private to one preparation."""

from dataclasses import dataclass

from ..contracts.messages import Object
from .records import (
    ComponentRecord,
    EntityRecord,
    RelationRecord,
    VersionRef,
    WorldError,
    identifier,
    payload,
)
from .tables import DELETE


@dataclass(frozen=True)
class CreateEntity:
    entity_id: str
    tags: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "tags", tuple(self.tags))


@dataclass(frozen=True)
class DeleteEntity:
    entity_id: str


@dataclass(frozen=True)
class AddComponent:
    entity_id: str
    type_key: str
    data: Object
    schema_version: int = 1

    def __post_init__(self):
        object.__setattr__(self, "data", payload(self.data))


@dataclass(frozen=True)
class ReplaceComponent(AddComponent):
    pass


@dataclass(frozen=True)
class RemoveComponent:
    entity_id: str
    type_key: str


@dataclass(frozen=True)
class AddRelation:
    relation_id: str
    kind: str
    source: str
    target: str
    data: Object
    schema_version: int = 1

    def __post_init__(self):
        object.__setattr__(self, "data", payload(self.data))


@dataclass(frozen=True)
class ReplaceRelation:
    relation_id: str
    data: Object
    schema_version: int = 1

    def __post_init__(self):
        object.__setattr__(self, "data", payload(self.data))


@dataclass(frozen=True)
class RemoveRelation:
    relation_id: str


@dataclass(frozen=True)
class ChangeSet:
    base: VersionRef
    cause: str
    operations: tuple

    def __post_init__(self):
        identifier(self.cause)
        object.__setattr__(self, "operations", tuple(self.operations))
        if not self.operations:
            raise WorldError("EMPTY_CHANGE")


class Builder:
    def __init__(self, table, catalog, version):
        self.table = table
        self.catalog = catalog
        self.version = version
        self.writes = {}
        self.sets = {}
        self.touched = set()
        self.affected = set()
        self.cycles = set()
        self.check_edges = set()
        self.deleted = set()

    def get(self, key):
        value = self.writes.get(key, self.table.get(key))
        return None if value is DELETE else value

    def edit(self, *key):
        if key not in self.sets:
            self.sets[key] = set(self.table.get(key, ()))
        return self.sets[key]

    def once(self, key):
        if key in self.touched:
            raise WorldError("DUPLICATE_WRITE")
        self.touched.add(key)

    def require_entity(self, eid):
        if not self.get(("entity", identifier(eid))):
            raise WorldError("MISSING_ENDPOINT")

    def insert(self, record):
        if isinstance(record, EntityRecord):
            eid = record.entity_id
            key = ("entity", eid)
            if self.get(key) or self.get(("retired", *key)):
                raise WorldError("ID_REUSED")
            self.edit("ids").add(eid)
            self.affected.add(eid)
        elif isinstance(record, ComponentRecord):
            eid, kind = record.entity_id, record.type_key
            key = ("component", eid, kind)
            self.require_entity(eid)
            self.catalog.validate(kind, record.schema_version, record.data)
            if self.get(key):
                raise WorldError("ALREADY_EXISTS")
            self.edit("by", kind).add(eid)
            self.edit("types", eid).add(kind)
            self.affected.add(eid)
        else:
            key = ("relation", record.relation_id)
            if self.get(key) or self.get(("retired", *key)):
                raise WorldError("ID_REUSED")
            self.require_entity(record.source)
            self.require_entity(record.target)
            self.catalog.validate(
                record.kind, record.schema_version, record.data, edge=True
            )
            self.link(record, True)
        self.writes[key] = record

    def link(self, r, add):
        self.affected.update((r.source, r.target))
        spec = self.catalog.relations[r.kind]
        if add:
            self.check_edges.add(r.relation_id)
        if not spec.parallel:
            pair = self.edit("pair", r.kind, r.source, r.target)
            if add:
                pair.add(r.relation_id)
            else:
                pair.remove(r.relation_id)
        if add and spec.acyclic:
            self.cycles.add(r.kind)
        for side, eid in (("out", r.source), ("in", r.target)):
            for kind in (r.kind, None):
                group = self.edit(side, eid, kind)
                if add:
                    group.add(r.relation_id)
                else:
                    group.remove(r.relation_id)

    def unlink(self, rid):
        key = ("relation", rid)
        self.once(key)
        old = self.get(key)
        if not old:
            raise WorldError("NOT_FOUND")
        self.link(old, False)
        self.writes[key] = DELETE
        self.writes[("retired", *key)] = key

    def drop_component(self, eid, kind):
        key = ("component", eid, kind)
        if not self.get(key):
            raise WorldError("NOT_FOUND")
        if eid not in self.deleted:
            for side in ("in", "out"):
                k = (side, eid, None)
                self.check_edges.update(self.sets.get(k, self.table.get(k, ())))
        self.edit("by", kind).remove(eid)
        self.edit("types", eid).remove(kind)
        self.writes[key] = DELETE
        self.affected.add(eid)

    def apply(self, op):
        if type(op) in (CreateEntity, DeleteEntity):
            eid = identifier(op.entity_id)
            self.once(("entity", eid))
            if type(op) is CreateEntity:
                self.insert(EntityRecord(eid, self.version, op.tags))
            else:
                self.require_entity(eid)
                self.deleted.add(eid)
        elif type(op) in (AddComponent, ReplaceComponent, RemoveComponent):
            eid, kind = identifier(op.entity_id), identifier(op.type_key)
            key = ("component", eid, kind)
            self.once(key)
            if type(op) is RemoveComponent:
                self.drop_component(eid, kind)
            else:
                record = ComponentRecord(
                    eid, kind, op.schema_version, op.data, self.version
                )
                if type(op) is AddComponent:
                    self.insert(record)
                else:
                    if not self.get(key):
                        raise WorldError("NOT_FOUND")
                    self.catalog.validate(kind, op.schema_version, op.data)
                    self.writes[key] = record
                    self.affected.add(eid)
        elif type(op) is AddRelation:
            self.once(("relation", op.relation_id))
            self.insert(
                RelationRecord(
                    op.relation_id,
                    op.kind,
                    op.source,
                    op.target,
                    op.schema_version,
                    op.data,
                    self.version,
                )
            )
        elif type(op) is ReplaceRelation:
            key = ("relation", identifier(op.relation_id))
            self.once(key)
            old = self.get(key)
            if old is None:
                raise WorldError("NOT_FOUND")
            self.catalog.validate(old.kind, op.schema_version, op.data, edge=True)
            self.writes[key] = RelationRecord(
                old.relation_id,
                old.kind,
                old.source,
                old.target,
                op.schema_version,
                op.data,
                self.version,
            )
            self.affected.update((old.source, old.target))
        elif type(op) is RemoveRelation:
            self.unlink(identifier(op.relation_id))
        else:
            raise WorldError("UNKNOWN_OPERATION")

    def finish(self):
        # Deletion is checked against the final batch, including explicit unlinks.
        for eid in sorted(self.deleted):
            for rid in sorted(self.edit("out", eid, None) | self.edit("in", eid, None)):
                r = self.get(("relation", rid))
                if self.catalog.relations[r.kind].on_delete != "detach":
                    raise WorldError("DELETE_RESTRICTED")
                self.unlink(rid)
            for kind in sorted(self.edit("types", eid)):
                self.once(("component", eid, kind))
                self.drop_component(eid, kind)
            key = ("entity", eid)
            self.writes[key] = DELETE
            self.writes[("retired", *key)] = key
            self.edit("ids").remove(eid)
            self.affected.add(eid)
        for key, values in self.sets.items():
            if values:
                self.writes[key] = frozenset(values)
            elif key in self.table:
                self.writes[key] = DELETE
        return self.table.patch(self.writes)
