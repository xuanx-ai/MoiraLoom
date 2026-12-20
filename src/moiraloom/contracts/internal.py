"""Trusted host records. Never send these through the public codec."""
from dataclasses import dataclass
from .messages import Object, freeze


@dataclass(frozen=True, slots=True)
class Scope:
    world_id: str
    branch_id: str
    role_id: str


@dataclass(frozen=True, slots=True)
class Binding:
    scope: Scope
    principal_id: str
    controller_instance_id: str
    binding_epoch: int


@dataclass(frozen=True, slots=True)
class ProjectionContext:
    binding: Binding
    policy_revision: int
    base_revision: int
    readonly_snapshot: Object
    authorized_channels: frozenset[str]

    def __post_init__(self):
        object.__setattr__(self, "readonly_snapshot", freeze(self.readonly_snapshot))
        object.__setattr__(self, "authorized_channels", frozenset(self.authorized_channels))


@dataclass(frozen=True, slots=True)
class BoundProposal:
    binding: Binding
    request_id: str
    base_revision: int
    policy_revision: int
    kind: str
    target: str | None
    validated_args: Object

    def __post_init__(self):
        object.__setattr__(self, "validated_args", freeze(self.validated_args))

    @property
    def key(self):
        return self.binding.scope, self.request_id


@dataclass(frozen=True, slots=True)
class ControllerCheckpoint:
    scope: Scope
    controller_kind: str
    implementation_version: str
    config_digest: str
    state_schema: str
    state: Object
    delivery_position: int

    def __post_init__(self):
        object.__setattr__(self, "state", freeze(self.state))
