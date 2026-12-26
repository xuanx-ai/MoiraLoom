"""One loaded world per handle, one durable transition per human or agent action."""

import asyncio
from dataclasses import dataclass
from uuid import uuid4

from moiraloom.contracts.codec import plain
from moiraloom.host import Checkpoint, Scenario, WorldManager
from moiraloom.world import WorldRef

from .lightweight import Dialogue, RoleTurn
from .storage import Conflict, digest, encode


@dataclass(frozen=True)
class GameSpec:
    scenario: Scenario
    player: str
    roles: tuple[str, ...]
    days: tuple[int, ...]
    dialogue: Dialogue

    def manifest(self):
        if (
            not self.roles
            or len(set(self.roles)) != len(self.roles)
            or self.player in self.roles
            or not self.days
            or self.days[0] != 0
            or any(type(t) != int or t < 0 for t in self.days)
            or list(self.days) != sorted(self.days)
        ):
            raise ValueError("invalid schedule")
        return [
            self.scenario.name,
            self.scenario.version,
            self.player,
            list(self.roles),
            list(self.days),
            self.dialogue.version,
        ]


class Game:
    def __init__(self, store, spec, owner):
        if not owner:
            raise ValueError("missing principal")
        self.store = store
        self.spec = spec
        self.owner = owner
        self.host = WorldManager()
        self.lock = asyncio.Lock()
        self.closed = False

    @classmethod
    def create(cls, store, spec, owner):
        g = cls(store, spec, owner)
        g.id = uuid4().hex
        g.key = g.host.create(spec.scenario, owner, spec.player)
        for role in spec.roles:
            g.host.role_permissions(g.key, owner, role)
        g.state = {
            "format": 1,
            "game": g.id,
            "owner": owner,
            "manifest": spec.manifest(),
            "seq": 0,
            "memory": {},
            "last": None,
        }
        g._save(None)
        return g

    @classmethod
    def restore(cls, store, spec, owner, game):
        g = cls(store, spec, owner)
        g.id = game
        g.state = store.read(game, owner)
        if g.state["manifest"] != spec.manifest() or not 0 <= g.seq <= g.total:
            raise ValueError("incompatible rules")
        c = g.state["checkpoint"]
        cp = Checkpoint(
            (spec.scenario.name, spec.scenario.version),
            owner,
            spec.player,
            WorldRef(**c["ref"]),
            c["facts"].encode(),
            c["progress"],
        )
        g.key = g.host.restore(spec.scenario, owner, cp)
        if g.checkpoint().facts != cp.facts:
            raise ValueError("snapshot mismatch")
        return g

    @property
    def seq(self):
        return self.state["seq"]

    @property
    def order(self):
        return (self.spec.player, *self.spec.roles)

    @property
    def total(self):
        return len(self.order) * len(self.spec.days)

    @property
    def next_role(self):
        return self.order[self.seq % len(self.order)] if self.seq < self.total else None

    @property
    def round_no(self):
        return self.seq // len(self.order) + 1

    def _check(self, expected):
        if (
            self.closed
            or self.seq != expected
            or self.store.current(self.id) != expected
        ):
            raise Conflict("STALE_STEP")
        if self.next_role is None:
            raise Conflict("SCHEDULE_EXHAUSTED")

    def checkpoint(self):
        if self.closed or self.lock.locked():
            raise Conflict("BUSY")
        return self.host.checkpoint(self.key, self.owner)

    def _save(self, expected):
        cp = self.host.checkpoint(self.key, self.owner)
        self.state["checkpoint"] = {
            "ref": plain(cp.ref),
            "facts": cp.facts.decode(),
            "progress": cp.progress,
        }
        self.store.commit(self.state, expected)

    def request(self):
        self._check(self.seq)
        if self.lock.locked() or self.next_role != self.spec.player:
            raise Conflict("NOT_PLAYER_TURN")
        return self.host.request(self.key, self.owner)

    def _finish(self, role, receipt):
        expected = self.seq
        self.state["last"] = {"role": role, "receipt": plain(receipt)}
        self.state["seq"] += 1
        if self.next_role == self.spec.player:
            self.host.advance(self.key, self.owner, self.spec.days[self.round_no - 1])
        self._save(expected)

    def respond(self, expected, decision):
        self._check(expected)
        if self.lock.locked() or self.next_role != self.spec.player:
            raise Conflict("NOT_PLAYER_TURN")
        receipt = self.host.respond(self.key, self.owner, decision)
        try:
            self._finish(self.spec.player, receipt)
        except BaseException:
            self.close()
            raise
        return receipt

    async def step(self, expected, client, *, timeout=60):
        async with self.lock:
            with self.store.exclusive_step(self.id):
                return await self._run_step(expected, client, timeout)

    async def _run_step(self, expected, client, timeout):
        self._check(expected)
        role = self.next_role
        if role == self.spec.player:
            raise Conflict("PLAYER_REQUIRED")
        stamp = digest(
            encode(plain(self.host.role_permissions(self.key, self.owner, role)))
        )
        memory = self.state["memory"]
        if memory.get(role, {}).get("stamp") != stamp:
            memory[role] = {"stamp": stamp, "history": []}
        history = memory[role]["history"]

        def signature(messages):
            return digest(
                encode(
                    [
                        self.id,
                        self.owner,
                        expected,
                        role,
                        stamp,
                        self.state["manifest"],
                        getattr(client, "model", None),
                        messages,
                    ]
                )
            )

        def lookup(messages):
            return self.store.lookup(self.id, expected, signature(messages))

        def stage(messages, answer, usage):
            self.store.stage(self.id, expected, signature(messages), answer, usage)

        plugin = RoleTurn(
            client, self.spec.dialogue, role, self.round_no, history, lookup, stage
        )
        try:
            receipt = await self.host.agent_step(
                self.key, self.owner, plugin, role, role, timeout=timeout
            )
            history.append(
                {
                    **plugin.record,
                    "receipt": {
                        "code": receipt.code,
                        "detail": plain(receipt.detail),
                    },
                }
            )
            self._finish(role, receipt)
            return receipt
        except BaseException:
            self.closed = True
            self.host.close(self.key, self.owner)
            raise

    def close(self):
        if self.lock.locked():
            raise Conflict("BUSY")
        if not self.closed:
            self.host.close(self.key, self.owner)
            self.closed = True
