"""Trusted read API. A cursor is bound to one version and query."""

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

from .records import EntityRecord, VersionRef, WorldError


@dataclass(frozen=True)
class Cursor:
    version: VersionRef
    signature: tuple
    after: str


@dataclass(frozen=True)
class Page:
    version: VersionRef
    items: tuple
    cursor: Cursor | None

    @property
    def truncated(self):
        return self.cursor is not None


@dataclass(frozen=True)
class EntityQuery:
    all_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    limit: int = 100
    cursor: Cursor | None = None


@dataclass(frozen=True)
class EdgeQuery:
    entity_id: str
    direction: str = "both"
    kind: str | None = None
    limit: int = 100
    cursor: Cursor | None = None


@dataclass(frozen=True, slots=True, eq=False)
class Snapshot:
    version: VersionRef
    parent_version: VersionRef | None
    position: int
    _table: Mapping = field(repr=False)

    def entity(self, entity_id):
        return self._table.get(("entity", entity_id))

    def component(self, entity_id, key):
        return self._table.get(("component", entity_id, key))

    def relation(self, relation_id):
        return self._table.get(("relation", relation_id))

    def members(self, *key):
        return self._table.get(key, frozenset())

    def records(self, kind):
        if kind not in ("entity", "component", "relation", "retired"):
            raise WorldError("UNKNOWN_KIND")
        for key in sorted(k for k in self._table if k[0] == kind):
            yield self._table[key]

    def _page(self, ids, query, signature, read):
        if type(query.limit) is not int or not 1 <= query.limit <= 10000:
            raise WorldError("LIMIT")
        cursor = query.cursor
        if cursor and (cursor.version != self.version or cursor.signature != signature):
            raise WorldError("STALE_CURSOR")
        keys = sorted(k for k in ids if cursor is None or k > cursor.after)
        tail = (
            Cursor(self.version, signature, keys[query.limit - 1])
            if len(keys) > query.limit
            else None
        )
        return Page(self.version, tuple(read(k) for k in keys[: query.limit]), tail)

    def select(self, q):
        required = tuple(sorted(set(q.all_of)))
        excluded = tuple(sorted(set(q.none_of)))
        tags = tuple(sorted(set(q.tags)))
        choices = [self.members("by", key) for key in required]
        pool = min(choices, key=len) if choices else self.members("ids")
        ids = (
            eid
            for eid in pool
            if all(eid in s for s in choices)
            and not any(eid in self.members("by", k) for k in excluded)
            and all(tag in self.entity(eid).tags for tag in tags)
        )
        return self._page(ids, q, ("select", required, excluded, tags), self.entity)

    def adjacent(self, q):
        if q.direction not in ("in", "out", "both"):
            raise WorldError("DIRECTION")
        if self.entity(q.entity_id) is None:
            raise WorldError("MISSING_ENDPOINT")
        sides = ("in", "out") if q.direction == "both" else (q.direction,)
        ids = set()
        for side in sides:
            ids.update(self.members(side, q.entity_id, q.kind))
        return self._page(
            ids, q, ("adjacent", q.entity_id, q.direction, q.kind), self.relation
        )

    def reachable(self, start, *, kind=None, allow, depth=3, max_nodes=1000, limit=100):
        """Bounded outward traversal. Filter before discovery, including intermediates."""
        if self.entity(start) is None:
            raise WorldError("MISSING_ENDPOINT")
        if any(type(v) is not int or v < 1 for v in (depth, max_nodes, limit)):
            raise WorldError("LIMIT")
        queue = deque([(start, 0)])
        seen = {start}
        results = []
        truncated = False
        while queue:
            eid, level = queue.popleft()
            for rid in sorted(self.members("out", eid, kind)):
                edge = self.relation(rid)
                if edge.target in seen or not allow(edge):
                    continue
                if level >= depth or len(seen) >= max_nodes or len(results) >= limit:
                    truncated = True
                    continue
                seen.add(edge.target)
                results.append(self.entity(edge.target))
                queue.append((edge.target, level + 1))
        return Traversal(tuple(results), truncated)


@dataclass(frozen=True, slots=True)
class Traversal:
    items: tuple[EntityRecord, ...]
    truncated: bool
