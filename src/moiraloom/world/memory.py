"""Single-process, multi-branch world store with optimistic publication."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from threading import RLock

from ..contracts.codec import plain
from ..contracts.internal import BoundProposal, ProjectionContext
from . import snapshot
from .changes import Builder
from .constraints import validate
from .query import Snapshot
from .records import VersionRef, WorldError, WorldRef, payload
from .tables import empty


@dataclass(frozen=True, slots=True)
class Commit:
    root: Snapshot
    cause: str
    events: tuple
    affected: frozenset


@dataclass(frozen=True, slots=True)
class Head:
    root: Snapshot
    ledger: Mapping


def canonical(change, events, proposal):
    ops = [(type(op).__name__, plain(op)) for op in change.operations]
    body = [plain(change.base), change.cause, ops, plain(events), plain(proposal)]
    return json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


class World:
    """Keep pinned roots for the lifetime of this store. No automatic eviction."""

    def __init__(self, catalog, ref: WorldRef, *, backend="bucket"):
        self.catalog = catalog
        self.backend = backend
        self.ref = ref
        self._lock = RLock()
        initial = Snapshot(VersionRef(ref, 0), None, 0, empty(backend))
        self._heads = {ref: Head(initial, empty(backend))}
        self._history = {initial.version: initial}

    def head(self, ref=None):
        with self._lock:
            try:
                return self._heads[ref or self.ref].root
            except KeyError:
                raise WorldError("VERSION_UNAVAILABLE") from None

    def read(self, version):
        with self._lock:
            try:
                return self._history[version]
            except KeyError:
                raise WorldError("VERSION_UNAVAILABLE") from None

    def fork(self, source, child):
        with self._lock:
            root = self.read(source)
            if child.world_id != self.ref.world_id or child in self._heads:
                raise WorldError("INVALID_BRANCH")
            new = Snapshot(VersionRef(child, 0), root.version, 0, root._table)
            self._heads[child] = Head(new, empty(self.backend))
            self._history[new.version] = new
            return new

    def _candidate(self, base, change):
        if base.version != change.base or self.read(base.version) is not base:
            raise WorldError("STALE_BASE")
        version = VersionRef(base.version.ref, base.version.revision + 1)
        b = Builder(base._table, self.catalog, version)
        for op in change.operations:
            b.apply(op)
        candidate = Snapshot(version, base.version, base.position + 1, b.finish())
        validate(candidate, self.catalog, b.affected, b.cycles, b.check_edges)
        return candidate, frozenset(b.affected)

    def prepare(self, base, changes):
        """Preview only. commit always builds its own validated candidate."""
        return self._candidate(base, changes)[0]

    def commit(
        self,
        change,
        *,
        proposal: BoundProposal | None = None,
        authorize=None,
        events=(),
    ):
        """Trusted system changes omit proposal. Role changes require a live guard.

        The guard must check binding and policy revision synchronously without
        side effects. The host serializes rebind/revoke with this boundary.
        """
        ref = change.base.ref
        key = ("system", change.cause)
        if proposal is not None:
            scope = proposal.binding.scope
            if (
                WorldRef(scope.world_id, scope.branch_id) != ref
                or change.cause != proposal.request_id
                or proposal.base_revision != change.base.revision
                or authorize is None
            ):
                raise WorldError("INVALID_BINDING")
            key = ("role", scope.role_id, proposal.request_id)
        events = tuple(payload(event) for event in events)
        intent = canonical(change, events, proposal)

        def check():
            if proposal is not None and authorize(proposal) is not True:
                raise WorldError("BINDING_REVOKED")
            current = self._heads.get(ref)
            if not current:
                raise WorldError("VERSION_UNAVAILABLE")
            saved = current.ledger.get(key)
            if saved:
                if saved[0] != intent:
                    raise WorldError("KEY_CONFLICT")
                return current, saved[1]
            if current.root.version != change.base:
                raise WorldError("STALE_BASE")
            return current, None

        with self._lock:
            head, saved = check()
            if saved:
                return saved
        candidate, affected = self._candidate(head.root, change)
        result = Commit(candidate, change.cause, events, affected)
        new = Head(candidate, head.ledger.patch({key: (intent, result)}))
        with self._lock:
            current, saved = check()
            if saved:
                return saved
            if current is not head:
                raise WorldError("STALE_BASE")
            self._history[candidate.version] = candidate
            self._heads[ref] = new
        return result

    def export(self, version):
        return snapshot.dump(self.read(version), self.catalog)

    def restore(self, raw):
        """Decode and validate offline. Never overwrite an active branch."""
        return snapshot.load(raw, self.catalog, self.backend)

    @classmethod
    def from_snapshot(cls, catalog, raw, *, backend="bucket"):
        """Create an independent facts-only store, without in-flight requests."""
        root = snapshot.load(raw, catalog, backend)
        ref = root.version.ref
        store = cls(catalog, ref, backend=backend)
        store._heads = {ref: Head(root, empty(backend))}
        store._history = {root.version: root}
        return store


def projection_context(root, binding, policy_revision, channels, selector):
    """Use a trusted selector to copy only policy inputs from one pinned root."""
    scope = binding.scope
    if root.version.ref != WorldRef(scope.world_id, scope.branch_id):
        raise WorldError("INVALID_BINDING")
    return ProjectionContext(
        binding,
        policy_revision,
        root.version.revision,
        selector(root, scope),
        frozenset(channels),
    )
