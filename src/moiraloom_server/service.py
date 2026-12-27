"""Trusted, single-host M2 application service. Caller authenticates the owner."""

import asyncio
import time
from collections import OrderedDict
from contextlib import suppress

from moiraloom.contracts.codec import plain
from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError

from .billing import Ledger, Meter
from .game import Game
from .queue import Queue
from .storage import Conflict, digest, encode


class BoundStore:
    """Callbacks run inside the exact transactions that write the M1 records."""

    def __init__(self, queue, save=None, staged=None):
        self.queue = queue
        self.save = save
        self.staged = staged

    def current(self, game):
        return self.queue.current(game)

    def read(self, game, owner):
        return self.queue.read(game, owner)

    def exclusive_step(self, game):
        return self.queue.exclusive_step(game)

    def lookup(self, *args):
        return self.queue.lookup(*args)

    def stage(self, *args):
        return self.queue.stage(*args, on_write=self.staged)

    def commit(self, state, expected):
        if not self.save:
            raise Conflict("UNBOUND")
        return self.queue.commit(state, expected, on_write=self.save)


class Service:
    def __init__(
        self,
        path,
        spec,
        client,
        pricing,
        *,
        daily,
        per_owner,
        per_game,
        round_calls=24,
        worlds=3,
        capacity=3,
        clock=time.time,
        ttl=90,
        timeout=60,
    ):
        if worlds < 1 or capacity < 1 or ttl <= 0 or timeout <= 0:
            raise ValueError("invalid capacity")
        self.spec = spec
        self.manifest = spec.manifest()
        self.width = len(spec.roles) + 1
        self.q = Queue(path, clock)
        self.client = client
        self.ledger = Ledger(
            self.q,
            pricing,
            daily=daily,
            per_owner=per_owner,
            per_game=per_game,
            round_calls=round_calls,
        )
        self.worlds = worlds
        self.capacity = capacity
        self.ttl = ttl
        self.timeout = timeout
        self.views = OrderedDict()

    def _drop(self, game):
        item = self.views.pop(game, None)
        if item:
            item[2].close()

    def close(self):
        for game in list(self.views):
            self._drop(game)
        self.q.close()

    def create(self, owner, key):
        fp = digest(encode(self.manifest))
        q = self.q
        prior = q.prior(owner, "create", key, fp)
        if prior:
            return prior

        def save(state, expected):
            if q.prior(owner, "create", key, fp):
                raise Conflict("DUPLICATE")
            if (
                q.db.execute(
                    "SELECT count(*) FROM worlds WHERE owner=? AND state!='ARCHIVED'",
                    (owner,),
                ).fetchone()[0]
                >= self.worlds
            ):
                raise Conflict("WORLD_LIMIT")
            game = state["game"]
            q.db.execute(
                "INSERT INTO worlds(game,owner,state,seq,created) VALUES(?,?,'READY',0,?)",
                (game, owner, q.clock()),
            )
            q.remember(owner, "create", key, fp, game)
            q.event(game, 0, "CREATED")

        try:
            g = Game.create(BoundStore(q, save), self.spec, owner)
        except Conflict:
            result = q.prior(owner, "create", key, fp)
            if result:
                return result
            raise
        g.close()
        return g.id

    def list_worlds(self, owner):
        return [
            dict(x)
            for x in self.q.db.execute(
                "SELECT * FROM worlds WHERE owner=? ORDER BY created,game", (owner,)
            )
        ]

    def status(self, owner, game):
        return dict(self.q.world(owner, game))

    def events(self, owner, game, after=0):
        self.q.world(owner, game)
        return [
            dict(row)
            for row in self.q.db.execute(
                "SELECT id,seq,kind,at FROM events WHERE game=? AND id>? ORDER BY id LIMIT 100",
                (game, after),
            )
        ]

    def request(self, owner, game):
        row = self.q.world(owner, game)
        if row["state"] != "READY":
            raise Conflict("NOT_READY")
        return self.projection(owner, game).request()

    def projection(self, owner, game):
        """Read the last committed seat, separate from the running worker."""
        row = self.q.world(owner, game)
        now = self.q.clock()
        for gid, (at, gen, g) in list(self.views.items()):
            if now - at >= 600 or (
                game == gid and (gen != row["generation"] or g.seq != row["seq"])
            ):
                self._drop(gid)
        if game not in self.views:
            while len(self.views) >= 4:
                self._drop(next(iter(self.views)))
            g = Game.restore(BoundStore(self.q), self.spec, owner, game)
        else:
            g = self.views.pop(game)[2]
        self.views[game] = (now, row["generation"], g)
        return g

    def _admit(self, owner):
        n = self.q.db.execute(
            "SELECT count(*),count(case when owner=? then 1 end) FROM worlds WHERE state='RUNNING'",
            (owner,),
        ).fetchone()
        if n[1]:
            raise Conflict("OWNER_BUSY")
        if n[0] >= self.capacity:
            raise Conflict("QUEUE_FULL")

    def wait(self, owner, game, seq, key):
        self.q.world(owner, game)
        fp = digest(encode([seq, "wait"]))
        prior = self.q.prior(owner, game, key, fp)
        if prior:
            return prior
        req = self.request(owner, game)
        return self._submit(
            owner, game, seq, key, Decision(req.request_id, req.view.token, "wait"), fp
        )

    def submit(self, owner, game, seq, key, decision):
        return self._submit(
            owner, game, seq, key, decision, digest(encode([seq, plain(decision)]))
        )

    def _submit(self, owner, game, seq, key, decision, fp):
        q = self.q
        row = q.world(owner, game)
        prior = q.prior(owner, game, key, fp)
        if prior:
            return prior
        if game not in self.views:
            raise Conflict("VIEW_CHANGED")
        at, gen, g = self.views[game]
        if row["state"] != "READY" or gen != row["generation"] or q.clock() - at >= 600:
            raise Conflict("VIEW_CHANGED")

        # Reject an old tab before entering the destructive commit/eviction path.
        if seq != row["seq"] or g.seq != seq:
            raise Conflict("VIEW_CHANGED")
        request = g.request()
        if (
            decision.request_id != request.request_id
            or decision.view_token != request.view.token
        ):
            raise Conflict("VIEW_CHANGED")

        def save(state, expected):
            fresh = q.world(owner, game)
            if fresh["generation"] != gen or fresh["state"] != "READY":
                raise Conflict("VIEW_CHANGED")
            self._admit(owner)
            q.db.execute(
                "UPDATE worlds SET seq=?,state='RUNNING',reason=NULL WHERE game=?",
                (seq + 1, game),
            )
            q.enqueue(game, seq + 1, self.spec.roles[0], gen)
            q.remember(owner, game, key, fp, state["last"]["receipt"])
            q.event(game, seq + 1, "SUBMITTED")

        g.store.save = save
        try:
            return plain(g.respond(seq, decision))
        except Conflict:
            result = q.prior(owner, game, key, fp)
            if result:
                return result
            raise
        finally:
            self._drop(game)

    def change(self, owner, game, action, *, token=None, version=None):
        """Pause at a commit boundary. Resume or archive only detached seats."""
        q = self.q
        with q.write():
            w = q.world(owner, game)
            if token is not None:
                fp = digest(encode([action, version]))
                if q.prior(owner, game, token, fp):
                    return
                if version != [w["seq"], w["generation"]]:
                    raise Conflict("VIEW_CHANGED")
                q.remember(owner, game, token, fp, {"action": action})
            current = w["state"]
            seq = w["seq"]
            gen = w["generation"] + 1
            if current == "ARCHIVED":
                raise Conflict("ARCHIVED")
            if action == "pause" and current in ("READY", "RUNNING"):
                if q.db.execute(
                    "SELECT 1 FROM jobs WHERE game=? AND state='LEASED'", (game,)
                ).fetchone():
                    q.db.execute("UPDATE worlds SET pause=1 WHERE game=?", (game,))
                    q.event(game, seq, "PAUSE_REQUESTED")
                    return
                state = "PAUSED"
            elif action == "resume" and current == "PAUSED":
                state = "RUNNING" if seq % self.width else "READY"
                if state == "RUNNING":
                    self._admit(owner)
            elif action == "archive" and current != "RUNNING":
                state = "ARCHIVED"
                q.db.execute(
                    "UPDATE jobs SET state='CANCELLED' WHERE game=? AND state='QUEUED'",
                    (game,),
                )
                q.db.execute("DELETE FROM candidate WHERE game=?", (game,))
            else:
                raise Conflict("INVALID_TRANSITION")
            q.db.execute(
                "UPDATE worlds SET state=?,generation=?,pause=0,reason=NULL WHERE game=?",
                (state, gen, game),
            )
            q.db.execute(
                "UPDATE jobs SET generation=? WHERE game=? AND state='QUEUED'",
                (gen, game),
            )
            q.event(game, seq, state)
        self._drop(game)

    def unblock(self, game, *, discard_candidate=False):
        """Operator intervention required after the retry cap. Budgets stay charged."""
        q = self.q
        with q.write():
            w = q.db.execute(
                "SELECT * FROM worlds WHERE game=? AND state='BLOCKED'", (game,)
            ).fetchone()
            if not w:
                raise Conflict("NOT_BLOCKED")
            self._admit(w["owner"])
            if discard_candidate:
                q.db.execute("DELETE FROM candidate WHERE game=?", (game,))
                q.event(game, w["seq"], "CANDIDATE_DISCARDED")
            q.db.execute(
                "UPDATE worlds SET state='RUNNING',reason=NULL,generation=generation+1 WHERE game=?",
                (game,),
            )
            q.db.execute(
                "UPDATE jobs SET generation=generation+1,failures=0,malformed=0 WHERE game=? AND seq=?",
                (game, w["seq"]),
            )
            q.event(game, w["seq"], "UNBLOCKED")

    def _save(self, t, state, expected):
        q = self.q
        q.guard(t)
        if expected != t.seq or state["last"]["role"] != t.role:
            raise Conflict("STALE_STEP")
        seq = state["seq"]
        paused = q.world(t.owner, t.game)["pause"]
        q.db.execute(
            "UPDATE jobs SET state='DONE',deadline=NULL WHERE game=? AND seq=?",
            (t.game, t.seq),
        )
        if seq % self.width:
            status = "RUNNING"
            q.enqueue(t.game, seq, self.spec.roles[seq % self.width - 1], t.generation)
        elif seq == self.width * len(self.spec.days):
            status = "FINISHED"
        else:
            status = "READY"
        if paused and status != "FINISHED":
            status = "PAUSED"
        q.db.execute(
            "UPDATE worlds SET seq=?,state=?,pause=0,reason=NULL WHERE game=?",
            (seq, status, t.game),
        )
        q.event(
            t.game,
            seq,
            "STEP",
            role=t.role,
            code=state["last"]["receipt"]["code"],
            state=status,
        )

    async def _heartbeat(self, t):
        while True:
            await asyncio.sleep(min(20, self.ttl / 3))
            try:
                self.q.renew(t, self.ttl)
            except Conflict:
                return

    async def run_one(self):
        """Process at most one seat. Returns None if nothing can run right now."""
        if self.client is None:
            raise RuntimeError("MODEL_REQUIRED")
        q = self.q
        t = q.claim(self.ttl)
        if not t:
            return None
        meter = Meter(self, t, self.client)

        def staged(usage):
            q.guard(t)
            self.ledger.settle(t, usage)

        store = BoundStore(q, lambda state, seq: self._save(t, state, seq), staged)
        pulse = asyncio.create_task(self._heartbeat(t))
        try:
            g = Game.restore(store, self.spec, t.owner, t.game)
            if g.next_role != t.role:
                raise ValueError("role mismatch")
            try:
                await g.step(t.seq, meter, timeout=self.timeout)
            finally:
                g.close()
        except (ValueError, DecisionError, Conflict) as exc:
            try:
                with q.write():
                    row = q.guard(t)
                    candidate_failure = q.db.execute(
                        "SELECT 1 FROM candidate WHERE game=?", (t.game,)
                    ).fetchone() is not None and not isinstance(exc, Conflict)
                    if meter.usage is not None:
                        self.ledger.settle(t, meter.usage)
                    malformed = meter.returned and isinstance(exc, DecisionError)
                    reason = meter.reason or (
                        "INVALID_REPLY"
                        if malformed
                        else str(exc)
                        if isinstance(exc, (DecisionError, Conflict))
                        else "BAD_SAVE"
                    )
                    delay = max(meter.delay, 2 ** row["failures"])
                    q.release(
                        t,
                        reason,
                        delay,
                        block=meter.block
                        or candidate_failure
                        or isinstance(exc, ValueError),
                        malformed=malformed,
                    )
            except Conflict:
                # Never mutate a successor's step after losing the fence.
                pass
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
        return t

    async def run(self, stop, *, idle=0.5):
        while not stop.is_set():
            if not await self.run_one():
                try:
                    await asyncio.wait_for(stop.wait(), idle)
                except asyncio.TimeoutError:
                    pass
