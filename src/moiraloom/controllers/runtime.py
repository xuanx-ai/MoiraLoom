"""Adapter for agent-runtime 0.1.0. A resident has one active native session."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace

import agent_runtime as ar


async def confirmed(close):
    report = await close()
    if not report.confirmed:
        raise ar.CleanupUnconfirmedError("Agent cleanup unconfirmed")


@dataclass(frozen=True)
class RuntimePlugin:
    spec: ar.RuntimeSpec
    model: ar.RuntimeModelConnection | None = None

    async def open_runtime(self):
        return RuntimeBridge(self.spec, self.model)


class RuntimeBridge:
    def __init__(self, spec, model=None):
        self.spec = spec
        self.model = model
        self.plugin = ar.get_runtime_plugin(spec.plugin_id)
        self.resources = AsyncExitStack()
        self.handles = {}
        self.closed = False
        self.locks = {}

    async def wait_ready(self):
        if self.closed:
            raise RuntimeError("closed")
        if self.spec.isolation.mode != "fresh":
            raise ValueError("only fresh role sessions are supported")
        if (
            self.spec.plugin_id != "mock-runtime"
            and not self.spec.isolation.require_os_sandbox
        ):
            raise ValueError("real role requires OS isolation")
        self.plugin.preflight(self.spec, self.spec.isolation)

    async def open_session(self, session_id, profile):
        if self.closed or session_id in self.handles:
            raise ValueError("closed or duplicate session")
        # Do not multiplex native sessions on a single resident.
        spec = self.spec
        if spec.plugin_id == "netlivecowork":
            spec = replace(
                spec, plugin_settings={**spec.plugin_settings, "user_id": session_id}
            )
        runtime = await ar.open_async_runtime(self.plugin, spec, model=self.model)
        self.resources.push_async_callback(confirmed, runtime.close_runtime)
        ready = await runtime.wait_ready()
        self.on_ready(session_id, ready)
        session = await runtime.open_session(
            ar.SessionSpec(
                run_id=session_id,
                session_id=session_id,
                isolation=self.spec.isolation,
                system_instructions=profile,
            )
        )
        self.locks[session_id] = asyncio.Lock()
        self.handles[session_id] = session
        self.resources.push_async_callback(self.close_session, session_id)
        if session.session_id != session_id:
            raise ValueError("wrong session")

    def on_ready(self, session_id, info):
        """Optional host diagnostics. Never forward ready_info to the model."""

    def on_result(self, session_id, result):
        """Optional host diagnostics for a correlated result."""

    async def send_turn(self, session_id, request_id, data):
        session = self.handles[session_id]
        async with self.locks[session_id]:
            # The async SDK uses a thread. Drain it before closing the IPC channel.
            task = asyncio.create_task(
                session.send_turn(
                    ar.TurnRequest(turn_id=request_id, content=data.decode("utf8"))
                )
            )
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await session.cancel_turn(request_id)
                finally:
                    await asyncio.gather(task, return_exceptions=True)
                raise
        if (result.session_id, result.turn_id) != (session_id, request_id):
            raise ValueError("misrouted result")
        self.on_result(session_id, result)
        if result.status == "timeout":
            raise asyncio.TimeoutError
        if result.status != "ok":
            raise RuntimeError("unsuccessful agent turn")
        return result.output_text.encode()

    async def close_session(self, session_id):
        session = self.handles.pop(session_id, None)
        if session is not None:
            async with self.locks.pop(session_id):
                await confirmed(session.close_session)

    async def close_runtime(self):
        self.closed = True
        await self.resources.aclose()
