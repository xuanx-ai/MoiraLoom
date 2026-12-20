"""Strict v1 wire format. Action arguments additionally require a pending request."""
import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass

from .messages import ActionOption, Decision, DecisionRequest, Observation, Receipt, Source, View, freeze
from .schemas import Schemas


def plain(value):
    if is_dataclass(value):
        return {f.name: plain(x) for f in fields(value)
                if (x := getattr(value, f.name)) is not None}
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if type(value) is tuple:
        return [plain(x) for x in value]
    return value


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _make(cls, obj):
    if type(obj) is not dict or any(x is None for x in obj.values()):
        raise ValueError("expected message object")
    return cls(**obj)


class Codec:
    def __init__(self, schemas: Schemas, max_bytes=262144, max_options=128):
        self.schemas = schemas
        self.max_bytes = max_bytes
        self.max_options = max_options

    def _check(self, message):
        if type(message) is DecisionRequest:
            if len(message.options) > self.max_options:
                raise ValueError("too many options")
            self.schemas.check(message.view.schema, message.view.facts)
            for obs in message.observations:
                self.schemas.check(obs.schema, obs.data)
            for option in message.options:
                self.schemas.require(option.args_schema)
        elif type(message) is Receipt:
            self.schemas.check("receipt." + message.code,
                               {} if message.detail is None else message.detail)
        elif type(message) is not Decision:
            raise ValueError("unknown message")

    def encode(self, message):
        self._check(message)
        obj = dict(v=1, type=message.tag, **plain(message))
        freeze(obj)
        data = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode()
        if len(data) > self.max_bytes:
            raise ValueError("message too large")
        return data

    def decode(self, data):
        try:
            if type(data) is str:
                data = data.encode()
            if type(data) is not bytes or len(data) > self.max_bytes:
                raise ValueError
            obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
            freeze(obj)
            if type(obj) is not dict or type(obj.get("v")) is not int or obj.pop("v") != 1:
                raise ValueError
            cls = {t.tag: t for t in (DecisionRequest, Decision, Receipt)}[obj.pop("type")]
            if cls is DecisionRequest:
                obj["view"] = _make(View, obj["view"])
                if type(obj["observations"]) is not list or type(obj["options"]) is not list:
                    raise ValueError
                for obs in obj["observations"]:
                    if "source" in obs:
                        obs["source"] = _make(Source, obs["source"])
                obj["observations"] = tuple(_make(Observation, o) for o in obj["observations"])
                obj["options"] = tuple(_make(ActionOption, o) for o in obj["options"])
            message = _make(cls, obj)
            self._check(message)
            return message
        except (TypeError, ValueError, KeyError, RecursionError) as error:
            raise ValueError("INVALID_INPUT") from error
