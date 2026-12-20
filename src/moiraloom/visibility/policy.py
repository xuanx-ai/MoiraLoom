"""Scenario hooks run inside the trusted boundary."""
from dataclasses import dataclass
from typing import Protocol
from ..contracts.internal import ProjectionContext, Scope
from ..contracts.messages import Object, View, freeze


@dataclass(frozen=True, slots=True)
class EventRef:
    event_id: str
    audience: frozenset[Scope]
    channel: str
    data: Object

    def __post_init__(self):
        object.__setattr__(self, "audience", frozenset(self.audience))
        object.__setattr__(self, "data", freeze(self.data))


@dataclass(frozen=True)
class ObservationDraft:
    schema: str
    data: Object
    source_kind: str | None = None
    source_label: str | None = None


@dataclass(frozen=True)
class OptionDraft:
    kind: str
    label: str
    args_schema: str
    target: str


@dataclass(frozen=True)
class FeedbackDraft:
    code: str
    detail: Object | None = None
    event_id: str | None = None


@dataclass(frozen=True)
class InternalResult:
    status: str
    reason: str
    data: Object


class ObservationPolicy(Protocol):
    def facts(self, ctx: ProjectionContext) -> tuple[str, Object]: ...
    def observe(self, ctx: ProjectionContext, event: EventRef) -> ObservationDraft | None: ...
    def options(self, ctx: ProjectionContext, view: View) -> tuple[OptionDraft, ...]: ...
    def feedback(self, ctx: ProjectionContext, result: InternalResult) -> FeedbackDraft: ...
