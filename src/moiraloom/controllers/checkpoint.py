"""Private state transfer at quiescent boundaries. No connections are retained."""
from dataclasses import dataclass
from typing import Callable

from ..contracts.internal import ControllerCheckpoint, Scope
from ..contracts.codec import plain
from .protocol import StatefulController


@dataclass(frozen=True)
class StateFormat:
    kind: str
    version: str
    config_digest: str
    schema: str

    def capture(self, controller: StatefulController, scope: Scope, position: int):
        if type(position) is not int or position < 0:
            raise ValueError("invalid position")
        return ControllerCheckpoint(scope, self.kind, self.version, self.config_digest,
                                    self.schema, controller.export_state(), position)

    def restore(self, saved: ControllerCheckpoint, scope: Scope,
                factory: Callable[[], StatefulController], *, authorized: bool,
                fork=False):
        """Host must verify current permissions before allowing any state transfer."""
        origin = saved.scope
        if authorized is not True or origin.world_id != scope.world_id or origin.role_id != scope.role_id:
            raise PermissionError("NOT_AVAILABLE")
        if (scope.branch_id != origin.branch_id) != fork:
            raise PermissionError("NOT_AVAILABLE")
        if self != StateFormat(saved.controller_kind, saved.implementation_version,
                               saved.config_digest, saved.state_schema):
            raise ValueError("incompatible controller state")
        instance = factory()
        instance.restore_state(plain(saved.state))
        # Forks start a new delivery stream after their inherited history.
        return instance, 0 if fork else saved.delivery_position
