"""Immutable role-facing values. Only the codec crosses a trust boundary."""
from collections.abc import Mapping
from dataclasses import dataclass, fields
from types import MappingProxyType, UnionType
from typing import ClassVar, get_args, get_origin

Object = Mapping[str, object]


def freeze(value, depth=0):
    if depth > 16:
        raise ValueError("nesting limit")
    if value is None or type(value) is bool:
        return value
    if type(value) is str:
        value.encode("utf-8")
        return value
    if type(value) is int and abs(value) < 2**53:
        return value
    if type(value) in (list, tuple):
        return tuple(freeze(x, depth + 1) for x in value)
    if type(value) in (dict, MappingProxyType):
        result = {}
        for k, v in value.items():
            if type(k) is not str:
                raise ValueError("non-string key")
            result[freeze(k)] = freeze(v, depth + 1)
        return MappingProxyType(result)
    raise ValueError("unsupported JSON value")


class Value:
    __slots__ = ()

    def __post_init__(self):
        for f in fields(self):
            x = getattr(self, f.name)
            if x is None and f.default is None:
                continue
            expected = f.type
            if get_origin(expected) is UnionType:
                expected = get_args(expected)[0]
            if expected is str:
                if type(x) is not str or not x.strip():
                    raise ValueError(f.name)
                freeze(x)
            elif expected == Object:
                if type(x) not in (dict, MappingProxyType):
                    raise ValueError(f.name)
                object.__setattr__(self, f.name, freeze(x))
            elif get_origin(expected) is tuple:
                if type(x) not in (tuple, list) or any(
                    type(item) is not get_args(expected)[0] for item in x
                ):
                    raise ValueError(f.name)
                object.__setattr__(self, f.name, tuple(x))
            elif type(x) is not expected:
                raise ValueError(f.name)


@dataclass(frozen=True, slots=True)
class Source(Value):
    ref: str
    kind: str
    label: str | None = None

    def __post_init__(self):
        Value.__post_init__(self)
        if self.kind not in ("claim", "record", "result"):
            raise ValueError("source kind")


@dataclass(frozen=True, slots=True)
class Observation(Value):
    id: str
    schema: str
    data: Object
    source: Source | None = None


@dataclass(frozen=True, slots=True)
class View(Value):
    token: str
    schema: str
    facts: Object


@dataclass(frozen=True, slots=True)
class ActionOption(Value):
    id: str
    kind: str
    label: str
    args_schema: str


@dataclass(frozen=True, slots=True)
class DecisionRequest(Value):
    tag: ClassVar[str] = "decision_request"
    request_id: str
    view: View
    observations: tuple[Observation, ...]
    options: tuple[ActionOption, ...]
    can_wait: bool

    def __post_init__(self):
        Value.__post_init__(self)
        if not self.options and not self.can_wait:
            raise ValueError("no decision available")
        for group in (self.options, self.observations):
            if len({item.id for item in group}) != len(group):
                raise ValueError("duplicate local id")


@dataclass(frozen=True, slots=True)
class Decision(Value):
    tag: ClassVar[str] = "decision"
    request_id: str
    view_token: str
    mode: str
    option_id: str | None = None
    args: Object | None = None

    def __post_init__(self):
        Value.__post_init__(self)
        if self.mode == "choose" and self.option_id and self.args is not None:
            return
        if self.mode != "wait" or self.option_id is not None or self.args is not None:
            raise ValueError("decision variant")


@dataclass(frozen=True, slots=True)
class Receipt(Value):
    tag: ClassVar[str] = "receipt"
    request_id: str
    status: str
    code: str
    detail: Object | None = None
    observation_id: str | None = None

    def __post_init__(self):
        Value.__post_init__(self)
        if self.status not in ("accepted", "rejected", "refresh"):
            raise ValueError("receipt status")
