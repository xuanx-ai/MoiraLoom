"""Exercise the web boundary against the actual single-writer service."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from moiraloom_server.auth import operator
from moiraloom_server.web import create_app

URL = "https://localhost"
LOGIN = {"name": "alice", "password": "test-password-123"}


@pytest.fixture
def db(tmp_path):
    return tmp_path / "game.db"


def client(db, worker=False):
    return TestClient(
        create_app(db, URL, demo=True, worker=worker),
        base_url=URL + "/api/v1/",
        headers={"Origin": URL},
    )


def register(c, db, name="alice"):
    r = c.post(
        "invitations/redeem", json={**LOGIN, "name": name, "invite": operator(db)}
    )
    assert r.status_code == 200, r.text
    c.headers.update({"X-CSRF-Token": r.json()["csrf"], "Idempotency-Key": "first"})
    return r


def game(c):
    r = c.post("games")
    assert r.status_code == 200, r.text
    return "games/" + r.json()["game"]


def action(v):
    return {
        "expected_seq": v["seq"],
        "request_id": v["request_id"],
        "view_token": v["view_token"],
    }


def test_race(db):
    data = dict(LOGIN, invite=operator(db))
    with client(db) as c, ThreadPoolExecutor(2) as ex:
        assert sorted(
            ex.map(
                lambda i: (
                    c.post(
                        "invitations/redeem", json={**data, "name": "test" + str(i)}
                    ).status_code
                ),
                range(2),
            )
        ) == [200, 403]
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT count(*) FROM players").fetchone()[0] == 1


def test_sessions(db):
    with client(db) as c:
        r = register(c, db)
        assert all(
            x in r.headers["set-cookie"] for x in ("Secure", "HttpOnly", "SameSite=lax")
        )
        old = c.cookies.get("ml_session")
        assert c.post("games", headers={"Origin": "https://other"}).status_code == 403
        assert c.post("games", headers={"X-CSRF-Token": "bad"}).status_code == 403
        assert c.delete("sessions/current").is_success
        assert (
            c.get("games", headers={"cookie": "ml_session=" + old}).status_code == 401
        )
        assert c.post("sessions", json=LOGIN).is_success
        assert c.cookies.get("ml_session") != old
        operator(db, "alice")
        assert c.get("games").status_code == 401


def test_isolation(db):
    with client(db) as c:
        register(c, db)
        g = game(c)
        v = c.get(g + "/view").json()
        handle = next(iter(v["rooms"]))
        assert c.get(g + "/history", params={"handle": handle}).is_success
        assert c.get(g + "/information?q=H2").is_success
        assert c.post(g + "/actions", json=action(v)).status_code == 202
        register(c, db, "bob")
        other = game(c)
        assert g != other
        for route in (
            "",
            "/view",
            "/history?handle=" + handle,
            "/information?handle=x",
            "/events",
            "/commands/first",
            "/conversations",
        ):
            assert c.get(g + route).status_code == 404
        assert c.get(other + "/history?handle=" + handle).status_code == 404
        assert c.post(g + "/actions", json=action(v)).status_code == 404
        assert len(c.get("games").json()) == 1


def test_commands(db):
    with client(db) as c:
        register(c, db)
        g = game(c)
        assert game(c) == g
        v = c.get(g + "/view").json()
        a = action(v)
        assert c.post(g + "/actions", json=dict(a, role="S1")).status_code == 422
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: c.post(g + "/actions", json=a), range(2)))
        assert replies[0].status_code == 202 and replies[0].json() == replies[1].json()
        assert c.post(g + "/actions", json=dict(a, expected_seq=9)).status_code == 409
        assert (
            c.post(
                g + "/actions", json=a, headers={"Idempotency-Key": "second"}
            ).status_code
            == 409
        )
        assert c.get(g + "/commands/first").json()["progress"]["seq"] == 1
        assert "options" not in c.get(g + "/view").json()


def test_pause(db):
    with client(db) as c:
        register(c, db)
        g = game(c)
        v = c.get(g + "/view").json()
        version = {"expected_seq": 0, "generation": v["generation"]}
        for _ in range(2):
            assert c.post(g + "/pause", json=version).is_success
        c.headers["Idempotency-Key"] = "resume"
        assert c.post(g + "/resume", json=version).status_code == 409
        version.update(generation=c.get(g).json()["generation"])
        assert c.post(g + "/resume", json=version).is_success
        assert c.get(g + "/view").json()["view_token"] != v["view_token"]
        c.headers["Idempotency-Key"] = "stale"
        assert c.post(g + "/actions", json=action(v)).status_code == 409


def test_round(db):
    with client(db, True) as c:
        register(c, db)
        g = game(c)
        v = c.get(g + "/view").json()
        a = dict(action(v), action_id=v["options"][0]["id"], args={"text": "你好"})
        r = c.post(g + "/actions", json=a)
        assert r.status_code == 202, r.text
        for _ in range(100):
            w = c.get(g).json()
            if w["state"] != "RUNNING":
                break
            time.sleep(0.1)
        assert w["state"] == "READY" and w["seq"] == 9, w
    with client(db) as c:
        assert c.post("sessions", json=LOGIN).is_success
        v = c.get(g + "/view").json()
        handle = next(k for k, l in v["rooms"].items() if l == "私信 A")
        messages = c.get(g + "/history?handle=" + handle).json()["items"]
        assert {i["speaker"] for i in messages} == {"A", "M1"}, messages


def test_expiry_and_abuse(db):
    code = operator(db)
    with client(db) as c:
        with sqlite3.connect(db) as con:
            con.execute("UPDATE invitations SET expires=0")
        assert (
            c.post("invitations/redeem", json=dict(LOGIN, invite=code)).status_code
            == 403
        )
        register(c, db)
        with sqlite3.connect(db) as con:
            assert (
                con.execute("SELECT password FROM players")
                .fetchone()[0]
                .startswith("$argon2id$")
            )
            assert con.execute("SELECT token FROM sessions").fetchone()[
                0
            ] != c.cookies.get("ml_session")
            con.execute("UPDATE sessions SET seen=0")
        assert c.get("games").status_code == 401
        assert c.post("sessions", json=LOGIN).is_success
        with sqlite3.connect(db) as con:
            con.execute("UPDATE sessions SET created=0")
        assert c.get("games").status_code == 401
        for _ in range(8):
            assert (
                c.post(
                    "sessions", json=dict(LOGIN, password="not-the-password")
                ).status_code
                == 401
            )
        assert c.post("sessions", json=LOGIN).status_code == 429


def test_archive_and_redaction(db):
    with client(db) as c:
        register(c, db)
        g = game(c)
        v = c.get(g + "/view").json()
        r = c.post(g + "/actions", json={"password": "private"})
        assert r.status_code == 422 and "private" not in r.text
        assert c.post(
            g + "/archive", json={"expected_seq": 0, "generation": v["generation"]}
        ).is_success
        w = c.get(g + "/view").json()
        assert w["state"] == "ARCHIVED" and "view_token" not in w
        assert (
            c.post(
                g + "/actions", json=action(v), headers={"Idempotency-Key": "latest"}
            ).status_code
            == 409
        )
