"""Persistent tables. Both backends accept a batch of already-frozen values."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

DELETE = object()


@dataclass(frozen=True, slots=True)
class Buckets(Mapping):
    parts: tuple = (MappingProxyType({}),) * 64

    def __getitem__(self, key):
        return self.parts[hash(key) % len(self.parts)][key]

    def __iter__(self):
        for part in self.parts:
            yield from part

    def __len__(self):
        return sum(map(len, self.parts))

    def patch(self, changes):
        touched = {}
        for key, value in changes.items():
            slot = hash(key) % len(self.parts)
            if slot not in touched:
                touched[slot] = dict(self.parts[slot])
            if value is DELETE:
                del touched[slot][key]
            else:
                touched[slot][key] = value
        return Buckets(
            tuple(
                MappingProxyType(touched[i]) if i in touched else p
                for i, p in enumerate(self.parts)
            )
        )


@dataclass(frozen=True, slots=True)
class Hamt(Mapping):
    data: Mapping

    def __getitem__(self, key):
        return self.data[key]

    def __iter__(self):
        return iter(self.data)

    def __len__(self):
        return len(self.data)

    def patch(self, changes):
        edit = self.data.mutate()
        for key, value in changes.items():
            if value is DELETE:
                del edit[key]
            else:
                edit[key] = value
        return Hamt(edit.finish())


def empty(backend):
    if backend == "bucket":
        return Buckets()
    if backend == "map":
        from immutables import Map

        return Hamt(Map())
    raise ValueError("unknown table backend")
