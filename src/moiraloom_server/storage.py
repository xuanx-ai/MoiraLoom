"""Single-host M1 store. No pickle, no open transaction while waiting for a model."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager


def encode(obj):
    return json.dumps(
        obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Conflict(RuntimeError):
    pass


class Saves:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=3)
        self.file = self.db.execute("PRAGMA database_list").fetchone()[2]
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS checkpoint(
            game TEXT, seq INTEGER, owner TEXT NOT NULL, body BLOB NOT NULL, checksum TEXT NOT NULL,
            PRIMARY KEY(game,seq));
          CREATE TABLE IF NOT EXISTS candidate(
            game TEXT PRIMARY KEY, seq INTEGER, fingerprint TEXT, body BLOB, checksum TEXT);
        """)

    @contextmanager
    def exclusive_step(self, game):
        """Local advisory lock, released by the OS even on process termination."""
        if not self.file:
            yield
            return
        path = self.file + "." + digest(game.encode()) + ".lock"
        with open(path, "a+b") as handle:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError) as exc:
                raise Conflict("BUSY") from exc
            yield

    def close(self):
        self.db.close()

    def current(self, game):
        return self.db.execute(
            "SELECT max(seq) FROM checkpoint WHERE game=?", (game,)
        ).fetchone()[0]

    def read(self, game, owner):
        row = self.db.execute(
            "SELECT seq,owner,body,checksum FROM checkpoint WHERE game=? ORDER BY seq DESC LIMIT 1",
            (game,),
        ).fetchone()
        if not row or row[1] != owner:
            raise PermissionError("NOT_AVAILABLE")
        seq, _, body, checksum = row
        if digest(body) != checksum:
            raise ValueError("corrupt checkpoint")
        state = json.loads(body)
        if (state["game"], state["owner"], state["seq"], state["format"]) != (
            game,
            owner,
            seq,
            1,
        ):
            raise ValueError("unexpected checkpoint")
        return state

    def _check_managed(self, game, on_write):
        if (
            on_write is None
            and self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worlds'"
            ).fetchone()
            and self.db.execute("SELECT 1 FROM worlds WHERE game=?", (game,)).fetchone()
        ):
            raise Conflict("MANAGED_WORLD")

    def commit(self, state, expected, *, on_write=None):
        game = state["game"]
        body = encode(state)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_managed(game, on_write)
            if self.current(game) != expected or state["seq"] != (
                0 if expected is None else expected + 1
            ):
                raise Conflict("STALE_STEP")
            self.db.execute(
                "INSERT INTO checkpoint VALUES(?,?,?,?,?)",
                (game, state["seq"], state["owner"], body, digest(body)),
            )
            self.db.execute(
                "DELETE FROM checkpoint WHERE game=? AND seq<?",
                (game, state["seq"] - 1),
            )
            self.db.execute("DELETE FROM candidate WHERE game=?", (game,))

            if on_write:
                on_write(state, expected)

    def lookup(self, game, seq, signature):
        row = self.db.execute(
            "SELECT fingerprint,body,checksum FROM candidate WHERE game=? AND seq=?",
            (game, seq),
        ).fetchone()
        if not row:
            return None
        fp, body, check = row
        if digest(body) != check:
            raise ValueError("corrupt candidate")
        if fp != signature:
            raise Conflict("CANDIDATE_CHANGED")
        return json.loads(body)

    def stage(self, game, seq, signature, answer, usage, *, on_write=None):
        body = encode([answer, usage])
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_managed(game, on_write)
            if (
                self.current(game) != seq
                or self.db.execute(
                    "SELECT 1 FROM candidate WHERE game=?", (game,)
                ).fetchone()
            ):
                raise Conflict("STALE_STEP")
            self.db.execute(
                "INSERT INTO candidate VALUES(?,?,?,?,?)",
                (game, seq, signature, body, digest(body)),
            )
            if on_write:
                on_write(usage)
