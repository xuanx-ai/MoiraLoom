"""Host-facing role adapter. Runtime plugins exchange opaque bytes."""

from dataclasses import dataclass
from typing import Protocol

from ..contracts.codec import Codec
from ..contracts.messages import Decision, DecisionRequest, Receipt


class Runtime(Protocol):
    async def wait_ready(self) -> None: ...
    async def open_session(self, session_id: str, profile: str) -> None: ...
    async def send_turn(
        self, session_id: str, request_id: str, data: bytes
    ) -> bytes: ...
    async def close_session(self, session_id: str) -> None: ...
    async def close_runtime(self) -> None: ...


class AgentPlugin(Protocol):
    async def open_runtime(self) -> Runtime: ...


@dataclass
class AgentController:
    runtime: Runtime
    session_id: str
    codec: Codec
    _receipt: Receipt | None = None

    async def on_receipt(self, receipt: Receipt) -> None:
        self._receipt = receipt

    async def decide(self, request: DecisionRequest) -> Decision:
        # One inference per decision. Include the previous receipt with the next turn.
        data = self.codec.encode(request)
        if self._receipt is not None:
            data = self.codec.encode(self._receipt) + b"\n" + data
        raw = await self.runtime.send_turn(self.session_id, request.request_id, data)
        result = self.codec.decode(raw)
        if type(result) is not Decision:
            raise ValueError("expected decision")
        return result
