"""In-memory, single-binding delivery cursor. Rotate on authorization changes."""
from ..contracts.messages import Observation
from ..contracts.internal import Binding


class Delivery:
    def __init__(self, binding: Binding, policy_revision: int):
        self.binding = binding
        self.policy_revision = policy_revision
        self.position = 0
        self._ids = {}
        self._pending = {}
        self._order = []
        self._confirmed = set()
        self._active = True

    def check(self, ctx):
        if (not self._active or ctx.binding != self.binding
                or self.policy_revision != ctx.policy_revision):
            raise PermissionError("NOT_AVAILABLE")

    def revoke(self):
        self._active = False
        self._pending.clear()
        self._ids.clear()
        self._order.clear()
        self._confirmed.clear()

    def lookup(self, event_id):
        return self._ids.get(event_id)

    def pending(self):
        return tuple(self._pending.values())

    def record(self, entries: dict[str, Observation]):
        for event_id, observation in entries.items():
            self._ids[event_id] = observation.id
            self._pending[observation.id] = observation
            self._order.append(observation.id)

    def confirm(self, ctx, ids):
        self.check(ctx)
        for oid in ids:
            if self._pending.pop(oid, None) is not None:
                self._confirmed.add(oid)
        while self.position < len(self._order) and self._order[self.position] in self._confirmed:
            self._confirmed.remove(self._order[self.position])
            self.position += 1
