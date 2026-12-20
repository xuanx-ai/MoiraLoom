"""Controller capabilities are independent; no framework-specific base class."""
from typing import Protocol
from ..contracts.messages import Decision, DecisionRequest, Object, Receipt


class Controller(Protocol):
    async def decide(self, request: DecisionRequest) -> Decision: ...


class ReceiptConsumer(Protocol):
    async def on_receipt(self, receipt: Receipt) -> None: ...


class StatefulController(Protocol):
    def export_state(self) -> Object: ...
    def restore_state(self, state: Object) -> None: ...


class ClosableController(Protocol):
    async def close(self) -> None: ...
