"""No-tools model transport and a single-use role session. No ambient credentials."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx


class ProviderError(RuntimeError):
    def __init__(self, status, retry_after=None):
        super().__init__(f"MODEL_HTTP_{status}")
        self.status = status
        self.retry_after = retry_after


class ChatClient:
    """One shared inference slot. Every request supplies its entire context."""

    def __init__(
        self, endpoint, model, key, *, timeout=50, max_tokens=2048, transport=None
    ):
        url = urlsplit(endpoint)
        if not (
            url.scheme == "https"
            or (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"})
        ):
            raise ValueError("HTTPS required")
        if (
            not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not model
            or not key
        ):
            raise ValueError("invalid model configuration")
        self.endpoint = endpoint
        self.model = model
        self.max_tokens = max_tokens
        self.slot = asyncio.Lock()
        self.http = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            headers={"Authorization": "Bearer " + key},
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    async def complete(self, messages):
        async with self.slot:
            async with self.http.stream(
                "POST",
                self.endpoint,
                json={
                    "model": self.model,
                    "messages": messages,
                    "stream": False,
                    "max_tokens": self.max_tokens,
                },
            ) as response:
                if response.status_code != 200:
                    raise ProviderError(
                        response.status_code, response.headers.get("retry-after")
                    )
                raw = bytearray()
                async for part in response.aiter_bytes():
                    raw.extend(part)
                    if len(raw) > 1024 * 1024:
                        raise ValueError("response too large")
            result = json.loads(raw)
            choice = result["choices"][0]
            msg = choice["message"]
            if (
                choice.get("finish_reason") not in (None, "stop")
                or msg.get("tool_calls")
                or msg.get("function_call")
                or not isinstance(msg.get("content"), str)
            ):
                raise ValueError("expected text only")
            usage = {
                k: v
                for k, v in (result.get("usage") or {}).items()
                if type(v) is int and v >= 0
            }
            return msg["content"], usage


@dataclass(frozen=True)
class Dialogue:
    profile: Callable
    prompt: Callable
    decode: Callable
    version: str


class RoleTurn:
    """AgentPlugin + Runtime for one bound seat. The owner persists only committed turns."""

    def __init__(self, client, dialogue, role, turn, history, lookup, stage):
        self.client = client
        self.dialogue = dialogue
        self.role = role
        self.turn = turn
        self.history = history
        self.lookup = lookup
        self.stage = stage
        self.sid = None
        self.closed = False
        self.record = None

    async def open_runtime(self):
        if self.closed or self.sid is not None:
            raise RuntimeError("SESSION_CLOSED")
        return self

    async def wait_ready(self):
        pass

    async def open_session(self, session_id, profile):
        if self.closed or self.sid is not None or profile != self.role:
            raise ValueError("invalid seat")
        self.sid = session_id

    async def close_session(self, session_id):
        if self.sid != session_id:
            raise ValueError("invalid seat")
        self.sid = None
        self.closed = True

    async def close_runtime(self):
        self.closed = True

    async def send_turn(self, session_id, request_id, data):
        if (
            self.closed
            or self.sid != session_id
            or not session_id
            or self.record is not None
        ):
            raise ValueError("invalid seat")
        request = json.loads(data)
        if request["request_id"] != request_id:
            raise ValueError("request mismatch")
        messages = [{"role": "system", "content": self.dialogue.profile(self.role)}]
        previous = None
        for item in self.history:
            messages.extend(
                [
                    {"role": "user", "content": item["question"]},
                    {"role": "assistant", "content": item["answer"]},
                ]
            )
            previous = item["receipt"]
        question = self.dialogue.prompt(request, previous, self.turn)
        messages.append({"role": "user", "content": question})
        cached = self.lookup(messages)
        if cached is None:
            answer, usage = await self.client.complete(messages)
        else:
            answer, usage = cached
        if self.closed or self.sid != session_id:
            raise RuntimeError("SESSION_CLOSED")
        # Always bind to the newly issued menu, even if a candidate was recovered.
        decision = self.dialogue.decode(answer, request)
        if cached is None:
            self.stage(messages, answer, usage)
        self.record = {"question": question, "answer": answer, "usage": usage}
        return decision
