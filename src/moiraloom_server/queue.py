"""Persistent single-host work queue. All transactions are synchronous and short."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass

from .storage import Conflict, Saves, encode


@dataclass(frozen=True)
class Ticket:
    game: str
    owner: str
    seq: int
    role: str
    generation: int
    fence: int


class Queue(Saves):
    def __init__(self, path, clock):
        super().__init__(path)
        self.clock = clock
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS worlds(
          game TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL,
          seq INTEGER NOT NULL, generation INTEGER NOT NULL DEFAULT 1,
          pause INTEGER NOT NULL DEFAULT 0, reason TEXT, created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS worlds_owner ON worlds(owner,state);
        CREATE UNIQUE INDEX IF NOT EXISTS one_running ON worlds(owner) WHERE state='RUNNING';
        CREATE TABLE IF NOT EXISTS commands(
          owner TEXT, scope TEXT, token TEXT, fingerprint TEXT, result BLOB NOT NULL,
          PRIMARY KEY(owner,scope,token));
        CREATE TABLE IF NOT EXISTS jobs(
          game TEXT REFERENCES worlds, seq INTEGER, role TEXT, state TEXT,
          ready REAL, generation INTEGER, fence INTEGER NOT NULL DEFAULT 0,
          deadline REAL, failures INTEGER NOT NULL DEFAULT 0,
          malformed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(game,seq));
        CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state,ready);
        CREATE UNIQUE INDEX IF NOT EXISTS one_lease ON jobs(state) WHERE state='LEASED';
        CREATE TABLE IF NOT EXISTS fairness(owner TEXT PRIMARY KEY, last_turn INTEGER);
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY, game TEXT REFERENCES worlds, seq INTEGER,
          kind TEXT, at REAL, detail BLOB);
        CREATE INDEX IF NOT EXISTS world_events ON events(game,id);
        CREATE TABLE IF NOT EXISTS attempts(
          game TEXT REFERENCES worlds, seq INTEGER, fence INTEGER, owner TEXT, day INTEGER,
          model TEXT, tariff BLOB, status TEXT, reserved INTEGER, amount INTEGER, usage BLOB,
          PRIMARY KEY(game,seq,fence));
        CREATE INDEX IF NOT EXISTS costs ON attempts(day,owner,game);
        CREATE TABLE IF NOT EXISTS caps(scope TEXT, subject TEXT, amount INTEGER,
          PRIMARY KEY(scope,subject));
        """)

    @contextmanager
    def write(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def world(self, owner, game):
        row = self.db.execute(
            "SELECT * FROM worlds WHERE owner=? AND game=?", (owner, game)
        ).fetchone()
        if not row:
            raise PermissionError("NOT_AVAILABLE")
        return row

    def event(self, game, seq, kind, **detail):
        self.db.execute(
            "INSERT INTO events(game,seq,kind,at,detail) VALUES(?,?,?,?,?)",
            (game, seq, kind, self.clock(), encode(detail)),
        )

    def prior(self, owner, scope, token, fingerprint):
        if not owner or not token or len(token) > 128:
            raise ValueError("invalid command key")
        row = self.db.execute(
            "SELECT fingerprint,result FROM commands WHERE owner=? AND scope=? AND token=?",
            (owner, scope, token),
        ).fetchone()
        if row:
            if row[0] != fingerprint:
                raise Conflict("KEY_CONFLICT")
            return json.loads(row[1])

    def remember(self, owner, scope, token, fingerprint, result):
        self.db.execute(
            "INSERT INTO commands VALUES(?,?,?,?,?)",
            (owner, scope, token, fingerprint, encode(result)),
        )

    def guard(self, t):
        row = self.db.execute(
            """SELECT j.* FROM jobs j JOIN worlds w USING(game)
            WHERE j.game=? AND j.seq=? AND j.generation=? AND j.fence=? AND j.state='LEASED'
            AND w.seq=j.seq AND w.generation=j.generation AND w.state='RUNNING' AND j.deadline>?""",
            (t.game, t.seq, t.generation, t.fence, self.clock()),
        ).fetchone()
        if not row:
            raise Conflict("LEASE_LOST")
        return row

    def renew(self, t, ttl):
        with self.write():
            self.guard(t)
            self.db.execute(
                "UPDATE jobs SET deadline=? WHERE game=? AND seq=?",
                (self.clock() + ttl, t.game, t.seq),
            )

    def enqueue(self, game, seq, role, generation):
        self.db.execute(
            """INSERT INTO jobs(game,seq,role,state,ready,generation)
           VALUES(?,?,?,'QUEUED',?,?)""",
            (game, seq, role, self.clock(), generation),
        )

    def recover(self):
        with self.write():
            row = self.db.execute(
                """SELECT j.*,w.owner FROM jobs j JOIN worlds w USING(game)
                WHERE j.state='LEASED' AND j.deadline<=?""",
                (self.clock(),),
            ).fetchone()
            if row:
                t = Ticket(
                    **{
                        k: row[k]
                        for k in ("game", "owner", "seq", "role", "generation", "fence")
                    }
                )
                self.release(t, "LEASE_EXPIRED", 0)
                return t

    def claim(self, ttl):
        self.recover()
        with self.write():
            if self.db.execute("SELECT 1 FROM jobs WHERE state='LEASED'").fetchone():
                return None
            row = self.db.execute(
                """SELECT j.*,w.owner FROM jobs j JOIN worlds w USING(game)
                LEFT JOIN fairness f ON f.owner=w.owner
                WHERE w.state='RUNNING' AND j.state='QUEUED' AND j.seq=w.seq
                AND j.generation=w.generation AND j.ready<=?
                ORDER BY coalesce(f.last_turn,0),j.ready,j.rowid LIMIT 1""",
                (self.clock(),),
            ).fetchone()
            if not row:
                return None
            t = Ticket(
                row["game"],
                row["owner"],
                row["seq"],
                row["role"],
                row["generation"],
                row["fence"] + 1,
            )
            self.db.execute(
                """UPDATE jobs SET state='LEASED',deadline=?,fence=? WHERE game=? AND seq=?""",
                (self.clock() + ttl, t.fence, t.game, t.seq),
            )
            self.db.execute(
                """INSERT OR REPLACE INTO fairness SELECT ?,coalesce(max(last_turn),0)+1 FROM fairness""",
                (t.owner,),
            )
            self.event(t.game, t.seq, "CLAIM", role=t.role, fence=t.fence)
            return t

    def release(self, t, reason, delay, *, block=False, malformed=False):
        """Inside a guarded write transaction or recovery of an expired lease."""
        row = self.db.execute(
            "SELECT * FROM jobs WHERE game=? AND seq=?", (t.game, t.seq)
        ).fetchone()
        candidate = self.db.execute(
            "SELECT 1 FROM candidate WHERE game=? AND seq=?", (t.game, t.seq)
        ).fetchone()
        key = (t.game, t.seq, t.fence)
        self.db.execute(
            """UPDATE attempts SET status='UNKNOWN' WHERE game=? AND seq=? AND fence=? AND status='RESERVED'""",
            key,
        )
        charged = self.db.execute(
            "SELECT 1 FROM attempts WHERE game=? AND seq=? AND fence=?", key
        ).fetchone()
        failures = row["failures"] + int(bool(charged))
        invalid = row["malformed"] + int(malformed)
        block = block or (not candidate and (failures >= 3 or invalid >= 2))
        pause = self.world(t.owner, t.game)["pause"]
        state = "BLOCKED" if block else "PAUSED" if pause else "RUNNING"
        self.db.execute(
            """UPDATE jobs SET state='QUEUED',deadline=NULL,ready=?,failures=?,malformed=? WHERE game=? AND seq=?""",
            (self.clock() + delay, failures, invalid, t.game, t.seq),
        )
        self.db.execute(
            "UPDATE worlds SET state=?,pause=0,reason=? WHERE game=?",
            (state, reason, t.game),
        )
        self.event(t.game, t.seq, state, reason=reason, fence=t.fence)
        return state
