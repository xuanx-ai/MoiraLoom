"""Closed component/edge schemas and explicit forward migrations."""

from dataclasses import dataclass
from types import MappingProxyType

from ..contracts.schemas import Schemas
from .records import WorldError, identifier, payload


@dataclass(frozen=True)
class ComponentSpec:
    fields: dict
    version: int = 1


@dataclass(frozen=True)
class RelationSpec(ComponentSpec):
    source_requires: tuple[str, ...] = ()
    target_requires: tuple[str, ...] = ()
    parallel: bool = False
    self_loop: bool = False
    acyclic: bool = False
    max_in: int | None = None
    max_out: int | None = None
    on_delete: str = "restrict"

    def __post_init__(self):
        for key in ("source_requires", "target_requires"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        if self.on_delete not in ("restrict", "detach"):
            raise WorldError("DELETE_POLICY")
        for limit in (self.max_in, self.max_out):
            if limit is not None and (type(limit) is not int or limit < 0):
                raise WorldError("CARDINALITY")


class Catalog:
    def __init__(self, components, relations, *, constraints=(), migrations=None):
        if set(components) & set(relations):
            raise WorldError("AMBIGUOUS_SCHEMA")
        self.components = MappingProxyType(dict(components))
        self.relations = MappingProxyType(dict(relations))
        specs = {**components, **relations}
        for key, spec in specs.items():
            identifier(key)
            if type(spec.version) is not int or spec.version < 1:
                raise WorldError("INVALID_VERSION")
        for spec in relations.values():
            if (
                not set(spec.source_requires + spec.target_requires)
                <= components.keys()
            ):
                raise WorldError("UNKNOWN_SCHEMA")
        self.manifest = MappingProxyType({k: v.version for k, v in specs.items()})
        self.schemas = Schemas({k: v.fields for k, v in specs.items()})
        self.constraints = tuple(constraints)
        self.migrations = MappingProxyType(dict(migrations or {}))

    def validate(self, key, version, data, *, edge=False):
        specs = self.relations if edge else self.components
        if (
            key not in specs
            or type(version) is not int
            or version != specs[key].version
        ):
            raise WorldError("UNKNOWN_SCHEMA")
        try:
            self.schemas.check(key, data)
        except ValueError as exc:
            raise WorldError("INVALID_VALUE") from exc

    def migrate(self, key, version, data):
        while version < self.manifest[key]:
            convert = self.migrations.get((key, version))
            if convert is None:
                raise WorldError("MISSING_MIGRATION")
            data = payload(convert(payload(data)))
            version += 1
        return data
