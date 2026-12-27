"""Invitation and session storage. Only the operator receives raw invite codes."""

import asyncio
import hashlib
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException

HASH = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
COOKIE = "ml_session"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS players(uid TEXT PRIMARY KEY,name TEXT UNIQUE,password TEXT,disabled INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid TEXT,created REAL,seen REAL);
    CREATE INDEX IF NOT EXISTS user_sessions ON sessions(uid);
    CREATE TABLE IF NOT EXISTS auth_attempts(bucket TEXT PRIMARY KEY,until REAL,n INTEGER);
    """)


def operator(path, disable=None):
    db = sqlite3.connect(path)
    try:
        schema(db)
        with db:
            if disable is not None:
                if not db.execute(
                    "UPDATE players SET disabled=1 WHERE name=?", (disable.lower(),)
                ).rowcount:
                    raise ValueError("unknown player")
                db.execute(
                    "DELETE FROM sessions WHERE uid=(SELECT uid FROM players WHERE name=?)",
                    (disable.lower(),),
                )
                return "disabled"
            code = secrets.token_urlsafe(24)
            db.execute(
                "INSERT INTO invitations VALUES(?,?)",
                (digest(code), time.time() + 86400),
            )
            return code
    finally:
        db.close()


class Auth:
    def __init__(self, q):
        self.q = q
        schema(q.db)
        self.lock = asyncio.Lock()
        self.dummy = HASH.hash(secrets.token_hex())

    def current(self, token, touch=True):
        t = time.time()
        db = self.q.db
        row = db.execute(
            """SELECT uid,name FROM sessions JOIN players USING(uid)
            WHERE token=? AND seen>? AND created>? AND disabled=0""",
            (digest(token), t - 86400, t - 604800),
        ).fetchone()
        if not row:
            raise HTTPException(401, "SESSION")
        if touch:
            with db:
                db.execute(
                    "UPDATE sessions SET seen=? WHERE token=? AND seen<?",
                    (t, digest(token), t - 60),
                )
        return row

    async def login(self, name, password, ip, old, invite=None):
        db = self.q.db
        now = time.time()
        name = name.lower()
        with self.q.write():
            db.execute("DELETE FROM auth_attempts WHERE until<=?", (now,))
            for key, limit in [("ip:" + ip, 40), ("name:" + name, 8)]:
                db.execute(
                    "INSERT INTO auth_attempts VALUES(?,?,1) ON CONFLICT(bucket) DO UPDATE SET n=n+1",
                    (key, now + 300),
                )
                if (
                    db.execute(
                        "SELECT n FROM auth_attempts WHERE bucket=?", (key,)
                    ).fetchone()[0]
                    > limit
                ):
                    raise HTTPException(
                        429, "RATE_LIMIT", headers={"Retry-After": "300"}
                    )
        async with self.lock:
            if invite is not None:
                if not db.execute(
                    "SELECT 1 FROM invitations WHERE code=? AND expires>?",
                    (digest(invite), time.time()),
                ).fetchone():
                    raise HTTPException(403, "INVITE")
                hashed = await asyncio.to_thread(HASH.hash, password)
                uid = secrets.token_hex(16)
            else:
                row = db.execute(
                    "SELECT uid,password FROM players WHERE name=? AND disabled=0",
                    (name,),
                ).fetchone()
                try:
                    await asyncio.to_thread(
                        HASH.verify, row[1] if row else self.dummy, password
                    )
                except VerifyMismatchError:
                    raise HTTPException(401, "LOGIN") from None
                if not row:
                    raise HTTPException(401, "LOGIN")
                uid = row[0]
            token = secrets.token_urlsafe(32)
            now = time.time()
            with self.q.write():
                if invite is not None:
                    if not db.execute(
                        "DELETE FROM invitations WHERE code=? AND expires>?",
                        (digest(invite), now),
                    ).rowcount:
                        raise HTTPException(403, "INVITE")
                    if not db.execute(
                        "INSERT OR IGNORE INTO players(uid,name,password) VALUES(?,?,?)",
                        (uid, name, hashed),
                    ).rowcount:
                        raise HTTPException(409, "NAME")
                if not db.execute(
                    "SELECT 1 FROM players WHERE uid=? AND disabled=0", (uid,)
                ).fetchone():
                    raise HTTPException(401, "LOGIN")
                db.execute(
                    "DELETE FROM sessions WHERE token=? OR seen<=? OR created<=?",
                    (digest(old), now - 86400, now - 604800),
                )
                db.execute(
                    "INSERT INTO sessions VALUES(?,?,?,?)",
                    (digest(token), uid, now, now),
                )
                db.execute(
                    "DELETE FROM auth_attempts WHERE bucket=?", ("name:" + name,)
                )
            return token
