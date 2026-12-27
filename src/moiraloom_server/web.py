"""Single-process REST and event gateway for the M2 scheduler."""

import argparse
import asyncio
import json
import os
import re
import secrets
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from moiraloom.contracts.codec import plain
from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import DecisionError
from moiraloom.information.model import SearchSpec

from .auth import COOKIE, Auth, digest, operator
from .billing import Pricing
from .housing import HOUSING
from .lightweight import ChatClient
from .service import Service
from .storage import Conflict


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{3,32}$")
    password: str = Field(min_length=12, max_length=128)


class Registration(Credentials):
    invite: str = Field(min_length=1, max_length=128)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_seq: int = Field(ge=0)
    request_id: str = Field(max_length=128)
    view_token: str = Field(max_length=128)
    action_id: str | None = Field(default=None, max_length=128)
    args: dict[str, str | int] | None = None


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_seq: int
    generation: int


class Demo:
    model = "demo"
    max_tokens = 500

    async def complete(self, messages):
        await asyncio.sleep(0.15)
        role = re.search(r"你只扮演 (\w+)", messages[0]["content"])[1]
        replies = {
            "A": "想找一套自住房，能帮我确认一下最早交付日吗？",
            "B": "请帮我比较一下在售房源的单价。",
            "S1": "可以谈。请问买家看中的是 H1 还是 H2？",
        }
        result = (
            {"action": "dm:M1", "text": replies[role]}
            if role in replies
            else {"action": "wait"}
        )
        return json.dumps(result, ensure_ascii=False), {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_cache_hit_tokens": 0,
        }


def status(row):
    return {
        k: row[k]
        for k in ("game", "seq", "state", "generation", "pause", "reason", "created")
    }


def create_app(path, origin, *, demo=False, config=None, static=None, worker=True):
    parsed = urlsplit(origin)
    secure = parsed.scheme == "https"
    if (
        not parsed.hostname
        or origin != f"{parsed.scheme}://{parsed.netloc}"
        or not secure
        and (
            parsed.hostname not in ("localhost", "127.0.0.1") or parsed.scheme != "http"
        )
    ):
        raise ValueError("HTTPS origin required except loopback")
    if demo and parsed.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("local demo only")
    streams = Counter()

    @asynccontextmanager
    async def lifespan(app):
        nonlocal s, auth
        async with AsyncExitStack() as stack:
            if demo:
                client = Demo()
                pricing = Pricing("demo", 2, 1, 3, 500000, 500)
                limits = {"daily": 10**9, "per_owner": 10**9, "per_game": 10**9}
            else:
                pricing = Pricing(**config["pricing"])
                limits = config["limits"]
                client = await stack.enter_async_context(
                    ChatClient(
                        os.environ["MODEL_ENDPOINT"],
                        os.environ["MODEL_NAME"],
                        Path(os.environ["MODEL_KEY_FILE"]).read_text().strip(),
                        max_tokens=pricing.max_output,
                    )
                )
            s = Service(path, HOUSING, client, pricing, **limits)
            stack.callback(s.close)
            auth = Auth(s.q)
            stop = asyncio.Event()
            task = asyncio.create_task(s.run(stop, idle=0.15)) if worker else None
            try:
                yield
            finally:
                stop.set()
                if task:
                    await task

    s = auth = None
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        h = request.headers
        if h.get("host") != parsed.netloc or (
            request.method not in ("GET", "HEAD") and h.get("origin") != origin
        ):
            return JSONResponse({"detail": "ORIGIN"}, 403)
        if request.method == "POST" and (
            not h.get("content-length", "").isdigit()
            or int(h["content-length"]) > 16384
            or h.get("transfer-encoding")
        ):
            return JSONResponse({"detail": "SIZE"}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(PermissionError)
    async def hidden(request, exc):
        return JSONResponse({"detail": "NOT_AVAILABLE"}, 404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        code = str(exc)
        if code in ("OWNER_BUSY", "QUEUE_FULL", "WORLD_LIMIT"):
            return JSONResponse({"detail": code}, 429, headers={"Retry-After": "5"})
        return JSONResponse({"detail": code}, 409)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    @app.exception_handler(DecisionError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "INVALID"}, 422)

    def token(request):
        return request.cookies.get(COOKIE, "")

    def csrf(t):
        return digest("csrf:" + t)

    async def player(request: Request):
        t = token(request)
        uid = auth.current(t)["uid"]
        if request.method != "GET" and not secrets.compare_digest(
            csrf(t).encode(), request.headers.get("x-csrf-token", "").encode()
        ):
            raise HTTPException(403, "CSRF")
        return uid

    api = APIRouter(prefix="/api/v1")

    async def enter(request, response, body):
        t = await auth.login(
            body.name,
            body.password,
            request.client.host,
            token(request),
            getattr(body, "invite", None),
        )
        response.set_cookie(
            COOKIE, t, secure=secure, httponly=True, samesite="lax", max_age=604800
        )
        return {"name": body.name.lower(), "csrf": csrf(t), "demo": demo}

    @api.post("/invitations/redeem")
    async def redeem(request: Request, response: Response, body: Registration):
        return await enter(request, response, body)

    @api.post("/sessions")
    async def login(request: Request, response: Response, body: Credentials):
        return await enter(request, response, body)

    @api.get("/sessions/current")
    async def current(request: Request):
        t = token(request)
        return {"name": auth.current(t)["name"], "csrf": csrf(t), "demo": demo}

    require_player = Depends(player)

    @api.delete("/sessions/current")
    async def logout(request: Request, response: Response, u=require_player):
        with s.q.write():
            s.q.db.execute(
                "DELETE FROM sessions WHERE token=?", (digest(token(request)),)
            )
        response.delete_cookie(COOKIE, secure=secure, httponly=True, samesite="lax")
        return {"ok": True}

    async def key(idempotency_key: str = Header(pattern=r"^[A-Za-z0-9_-]{1,64}$")):
        return idempotency_key

    require_key = Depends(key)

    @api.get("/games")
    async def games(
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=50),
        u=require_player,
    ):
        return [
            status(w)
            for w in s.q.db.execute(
                "SELECT * FROM worlds WHERE owner=? ORDER BY created DESC,game LIMIT ? OFFSET ?",
                (u, limit, offset),
            )
        ]

    @api.post("/games")
    async def new(k=require_key, u=require_player):
        return {"game": s.create(u, k)}

    base = "/games/{g}"

    @api.get(base)
    async def read(g: str, u=require_player):
        return status(s.status(u, g))

    def project(u, g):
        game = s.projection(u, g)
        return game.host, game.key

    def latest(g):
        return s.q.db.execute(
            "SELECT coalesce(max(id),0) FROM events WHERE game=?", (g,)
        ).fetchone()[0]

    @api.get(base + "/view")
    async def view(g: str, u=require_player):
        data = status(s.status(u, g))
        host, seat = project(u, g)
        r = plain(host.request(seat, u))
        data["incoming"] = [
            o["data"]["conversation"]
            for o in r["observations"]
            if o["schema"] in ("comm.speech.v1", "comm.reply.v1")
            and o["data"]["speaker"] != "M1"
        ]
        data.update(
            facts=r["view"]["facts"],
            after=latest(g),
            rooms=host.conversations(seat, u),
            width=s.width,
            days=s.spec.days,
        )
        if data["state"] == "READY":
            data.update(
                request_id=r["request_id"],
                view_token=r["view"]["token"],
                options=r["options"],
                can_wait=r["can_wait"],
            )
        return data

    @api.get(base + "/conversations")
    async def rooms(g: str, u=require_player):
        h, k = project(u, g)
        return h.conversations(k, u)

    @api.get(base + "/history")
    async def history(
        g: str,
        handle: str,
        cursor: str | None = None,
        limit: int = Query(50, ge=1, le=50),
        u=require_player,
    ):
        h, k = project(u, g)
        return plain(h.history(k, u, handle, cursor, limit))

    @api.get(base + "/information")
    async def info(
        g: str,
        q: str = Query("", max_length=128),
        subject: str = "",
        cursor: str = "",
        handle: str | None = None,
        limit: int = Query(10, ge=1, le=20),
        u=require_player,
    ):
        h, k = project(u, g)
        if handle:
            return plain(h.explain(k, u, handle))
        return plain(
            h.search(
                k, u, SearchSpec(query=q, subject=subject, limit=limit, cursor=cursor)
            )
        )

    @api.post(base + "/actions", status_code=202)
    async def act(g: str, body: Action, k=require_key, u=require_player):
        s.status(u, g)
        decision = Decision(
            body.request_id,
            body.view_token,
            "choose" if body.action_id else "wait",
            body.action_id,
            body.args,
        )
        try:
            receipt = s.submit(u, g, body.expected_seq, k, decision)
        except PermissionError:
            raise Conflict("VIEW_CHANGED") from None
        return {"command_id": k, "receipt": receipt}

    @api.get(base + "/commands/{command}")
    async def command(g: str, command: str, u=require_player):
        data = status(s.status(u, g))
        row = s.q.db.execute(
            "SELECT result FROM commands WHERE owner=? AND scope=? AND token=?",
            (u, g, command),
        ).fetchone()
        if not row:
            raise PermissionError
        return {"command_id": command, "receipt": json.loads(row[0]), "progress": data}

    @api.post(base + "/{operation}")
    async def manage(
        g: str, operation: str, body: Version, k=require_key, u=require_player
    ):
        if operation not in ("pause", "resume", "archive"):
            raise PermissionError
        s.change(u, g, operation, token=k, version=[body.expected_seq, body.generation])
        return {"command_id": k}

    @api.get(base + "/events")
    async def events(
        request: Request,
        g: str,
        after: int = Query(0, ge=0, le=2**63 - 1),
        last_event_id: int | None = Header(None, ge=0, le=2**63 - 1),
        u=require_player,
    ):
        s.status(u, g)
        if streams.get(u, 0) >= 3:
            raise HTTPException(429, "STREAM_LIMIT")
        cursor = last_event_id if last_event_id is not None else after
        t = token(request)

        async def feed():
            nonlocal cursor
            streams[u] += 1
            try:
                yield "retry: 1500\n\n"
                tick = 0
                while not await request.is_disconnected():
                    try:
                        auth.current(t, False)
                    except HTTPException:
                        yield "event: revoked\ndata: {}\n\n"
                        return
                    batch = s.events(u, g, cursor)
                    if len(batch) >= 100 or (
                        cursor
                        and not s.q.db.execute(
                            "SELECT 1 FROM events WHERE game=? AND id=?", (g, cursor)
                        ).fetchone()
                    ):
                        cursor = latest(g)
                        yield f"id: {cursor}\nevent: resync\ndata: {{}}\n\n"
                    else:
                        for e in batch:
                            cursor = e["id"]
                            payload = json.dumps({"seq": e["seq"], "kind": e["kind"]})
                            yield f"id: {cursor}\nevent: progress\ndata: {payload}\n\n"
                    if tick % 40 == 0:
                        yield ": heartbeat\n\n"
                    tick += 1
                    await asyncio.sleep(0.25)
            finally:
                streams[u] -= 1
                if not streams[u]:
                    del streams[u]

        return StreamingResponse(
            feed(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    app.include_router(api)
    if static:
        app.mount("/", StaticFiles(directory=static, html=True))
    return app


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["invite", "disable", "serve"])
    p.add_argument("database")
    p.add_argument("--name")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--origin")
    p.add_argument("--static", default="web/one-house/dist")
    p.add_argument("--config", type=Path)
    p.add_argument("--demo", action="store_true")
    a = p.parse_args()
    if a.command != "serve":
        if a.command == "disable" and not a.name:
            p.error("--name required")
        print(operator(a.database, a.name if a.command == "disable" else None))
        return
    if not a.demo and not (a.config and a.origin):
        p.error("--config and --origin required")
    app = create_app(
        a.database,
        a.origin or f"http://127.0.0.1:{a.port}",
        demo=a.demo,
        config=json.loads(a.config.read_text(encoding="utf8")) if a.config else None,
        static=a.static,
    )
    uvicorn.run(
        app, host="127.0.0.1", port=a.port, access_log=False, proxy_headers=False
    )


if __name__ == "__main__":
    main()
