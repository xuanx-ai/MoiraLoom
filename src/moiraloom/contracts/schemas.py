"""Exact, closed object schemas. A one-element tuple denotes an array."""
from collections.abc import Mapping
from .messages import freeze


def _validate(spec, value):
    if isinstance(spec, Mapping):
        if not isinstance(value, Mapping) or spec.keys() != value.keys():
            raise ValueError("unexpected or missing fields")
        for key, child in spec.items():
            _validate(child, value[key])
    elif type(spec) is tuple:
        if type(value) is not tuple:
            raise ValueError("expected array")
        for child in value:
            _validate(spec[0], child)
    elif type(value) is not spec:
        raise ValueError("wrong field type")


def _compile(spec):
    if isinstance(spec, dict):
        return {key: _compile(v) for key, v in spec.items()}
    if type(spec) is tuple and len(spec) == 1:
        return (_compile(spec[0]),)
    if spec in (int, bool, str, type(None)):
        return spec
    raise ValueError("invalid schema")


class Schemas:
    def __init__(self, definitions):
        self._definitions = _compile(definitions)

    def require(self, name):
        if name not in self._definitions:
            raise ValueError("unknown schema")

    def check(self, name, data):
        self.require(name)
        _validate(self._definitions[name], freeze(data))
