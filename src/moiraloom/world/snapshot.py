"""Canonical fact snapshots. Host journals and controller state are separate."""

import json

from ..contracts.codec import plain
from .changes import Builder
from .constraints import validate
from .query import Snapshot
from .records import (
    ComponentRecord,
    EntityRecord,
    RelationRecord,
    VersionRef,
    WorldError,
    WorldRef,
    identifier,
)
from .tables import empty


def dump(root, catalog):
    body = {
        "format": 1,
        "version": plain(root.version),
        "parent": plain(root.parent_version),
        "position": root.position,
        "manifest": dict(catalog.manifest),
    }
    for name in ("entity", "component", "relation", "retired"):
        body[name] = [plain(r) for r in root.records(name)]
    return json.dumps(
        body, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise WorldError("INVALID_SNAPSHOT")
    return obj


def _version(obj):
    return VersionRef(WorldRef(**obj["ref"]), obj["revision"])


def load(raw, catalog, backend):
    try:
        return _restore(json.loads(raw, object_pairs_hook=_unique), catalog, backend)
    except WorldError:
        raise
    except (KeyError, TypeError, ValueError, RecursionError, AttributeError) as exc:
        raise WorldError("INVALID_SNAPSHOT") from exc


def _restore(body, catalog, backend):
    if (
        set(body)
        != {
            "format",
            "version",
            "parent",
            "position",
            "manifest",
            "entity",
            "component",
            "relation",
            "retired",
        }
        or type(body["format"]) is not int
        or body["format"] != 1
    ):
        raise WorldError("INVALID_SNAPSHOT")
    version = _version(body["version"])
    parent = _version(body["parent"]) if body["parent"] is not None else None
    pos = body["position"]
    if type(pos) is not int or pos < version.revision:
        raise WorldError("INVALID_POSITION")
    if version.revision:
        if parent != VersionRef(version.ref, version.revision - 1):
            raise WorldError("INVALID_PARENT")
    elif parent and (
        parent.ref.world_id != version.ref.world_id or parent.ref == version.ref
    ):
        raise WorldError("INVALID_PARENT")
    manifest = body["manifest"]
    if not isinstance(manifest, dict) or manifest.keys() != catalog.manifest.keys():
        raise WorldError("UNKNOWN_SCHEMA")
    for key, old in manifest.items():
        if type(old) is not int or not 1 <= old <= catalog.manifest[key]:
            raise WorldError("UNKNOWN_SCHEMA")
        for step in range(old, catalog.manifest[key]):
            if (key, step) not in catalog.migrations:
                raise WorldError("MISSING_MIGRATION")
    b = Builder(empty(backend), catalog, version)
    for name in ("retired", "entity", "component", "relation"):
        if type(body[name]) is not list:
            raise WorldError("INVALID_SNAPSHOT")
    for item in body["retired"]:
        kind, eid = item
        if kind not in ("entity", "relation"):
            raise WorldError("INVALID_TOMBSTONE")
        k = ("retired", kind, identifier(eid))
        b.once(k)
        b.writes[k] = (kind, eid)
    for name, cls in (
        ("entity", EntityRecord),
        ("component", ComponentRecord),
        ("relation", RelationRecord),
    ):
        for data in body[name]:
            field = "created_at" if name == "entity" else "last_change"
            stamp = _version(data[field])
            if (
                stamp.ref.world_id != version.ref.world_id
                or stamp.ref == version.ref
                and stamp.revision > version.revision
            ):
                raise WorldError("INVALID_VERSION")
            data[field] = stamp
            if name != "entity":
                key = data["kind" if name == "relation" else "type_key"]
                old = data["schema_version"]
                if type(old) is not int or old != manifest[key]:
                    raise WorldError("UNKNOWN_SCHEMA")
                data["data"] = catalog.migrate(key, old, data["data"])
                data["schema_version"] = catalog.manifest[key]
            b.insert(cls(**data))
    root = Snapshot(version, parent, pos, b.finish())
    validate(root, catalog, b.affected, b.cycles, b.check_edges)
    return root
