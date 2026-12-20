"""In-memory decision registry and controller invocation, owned by one event loop.

Registry transitions are synchronous and never await user code. A persistent
host must transact claim + outbox together and deduplicate by proposal.key.
"""
import asyncio
from dataclasses import dataclass
from typing import Mapping
from types import MappingProxyType

from ..contracts.codec import Codec
from ..contracts.internal import Binding, BoundProposal, ProjectionContext
from ..contracts.messages import Decision, DecisionRequest, Receipt
from .protocol import Controller


class DecisionError(Exception):
    """A public error code, never an exception message from a controller."""


@dataclass
class PendingDecision:
    binding: Binding
    policy_revision: int
    base_revision: int
    request: DecisionRequest
    targets: Mapping[str, str]
    state: str = "pending"
    response: bytes | None = None
    proposal: BoundProposal | None = None
    receipt: Receipt | None = None
    notified: bool = False
    invoking: bool = False
    notifying: bool = False


def _consume_late(task):
    if not task.cancelled():
        task.exception()


async def _decide(controller, request, timeout):
    # A controller that catches cancellation must never win a timeout race.
    if timeout is not None and timeout <= 0:
        raise asyncio.TimeoutError
    task = asyncio.create_task(controller.decide(request))
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        return task.result()
    finally:
        task.add_done_callback(_consume_late)
        if not task.done():
            task.cancel()


class Registry:
    def __init__(self, codec: Codec):
        self.codec = codec
        self._active = {}
        self._current = {}
        self._records = {}

    def bind(self, binding: Binding, policy_revision: int):
        scope = binding.scope
        previous = self._active.get(scope)
        if previous and binding.binding_epoch <= previous[0].binding_epoch:
            raise DecisionError("NOT_AVAILABLE")
        old = self._current.get(scope)
        if old and old.state in ("pending", "claimed"):
            old.state = "cancelled"
        self._active[scope] = binding, policy_revision

    def revoke(self, binding):
        if self.is_current(binding):
            old = self._current.get(binding.scope)
            if old and old.state in ("pending", "claimed"):
                old.state = "cancelled"
            self._active[binding.scope] = binding, None

    def is_current(self, binding):
        current = self._active.get(binding.scope)
        return current is not None and current[0] == binding and current[1] is not None

    def register(self, ctx: ProjectionContext, request: DecisionRequest, targets):
        b = ctx.binding
        if not self.is_current(b) or self._active[b.scope][1] != ctx.policy_revision:
            raise DecisionError("NOT_AVAILABLE")
        old = self._current.get(b.scope)
        if old and old.state in ("pending", "claimed", "submitted"):
            raise DecisionError("BUSY")
        if request.request_id in self._records or set(targets) != {o.id for o in request.options}:
            raise DecisionError("INVALID_INPUT")
        self.codec.encode(request)
        record = PendingDecision(b, ctx.policy_revision, ctx.base_revision, request,
                                 MappingProxyType(dict(targets)))
        self._current[b.scope] = self._records[request.request_id] = record
        return record

    def _get(self, binding, rid):
        item = self._records.get(rid)
        if (not item or item.binding != binding or not self.is_current(binding)
                or item.state in ("expired", "cancelled", "failed")):
            raise DecisionError("NOT_AVAILABLE")
        return item

    def end(self, item, reason):
        if reason not in ("expired", "cancelled", "failed"):
            raise ValueError("invalid terminal state")
        if item.state == "pending":
            item.state = reason

    def claim(self, binding: Binding, decision: Decision):
        if type(decision) is not Decision:
            raise DecisionError("INVALID_INPUT")
        item = self._get(binding, decision.request_id)
        request = item.request
        if decision.view_token != request.view.token:
            raise DecisionError("NOT_AVAILABLE")
        try:
            canonical = self.codec.encode(decision)
        except ValueError:
            raise DecisionError("INVALID_INPUT") from None
        if item.response is not None:
            if canonical != item.response:
                raise DecisionError("ALREADY_DECIDED")
            return item

        if decision.mode == "wait":
            if not request.can_wait:
                raise DecisionError("INVALID_INPUT")
            kind, target, args = "wait", None, {}
        else:
            option = next((o for o in request.options if o.id == decision.option_id), None)
            if option is None:
                raise DecisionError("INVALID_INPUT")
            try:
                self.codec.schemas.check(option.args_schema, decision.args)
            except ValueError:
                raise DecisionError("INVALID_INPUT") from None
            kind, target, args = option.kind, item.targets[option.id], decision.args

        item.proposal = BoundProposal(binding, request.request_id, item.base_revision,
                                      item.policy_revision, kind, target, args)
        item.response = canonical
        item.state = "claimed"
        return item

    def submit(self, binding, rid):
        item = self._get(binding, rid)
        if item.state not in ("claimed", "submitted"):
            raise DecisionError("NOT_AVAILABLE")
        item.state = "submitted"
        return item.proposal

    def complete(self, proposal: BoundProposal, receipt: Receipt):
        """Trusted acknowledgement, including reconciliation after a rebind."""
        item = self._records[proposal.request_id]
        if (item.state != "submitted" or proposal != item.proposal
                or type(receipt) is not Receipt or receipt.request_id != proposal.request_id):
            raise DecisionError("NOT_AVAILABLE")
        self.codec.encode(receipt)
        item.receipt = receipt
        item.state = "closed"

    async def notify(self, binding, rid, consumer):
        item = self._get(binding, rid)
        if item.state != "closed":
            raise DecisionError("NOT_AVAILABLE")
        if item.notified or item.notifying:
            return
        item.notifying = True
        try:
            await consumer.on_receipt(item.receipt)
            item.notified = True
        finally:
            item.notifying = False

    async def invoke(self, binding, rid, controller: Controller, *, timeout=None):
        item = self._get(binding, rid)
        if item.state != "pending" or item.invoking:
            raise DecisionError("NOT_AVAILABLE")
        item.invoking = True
        try:
            try:
                result = await _decide(controller, item.request, timeout)
            except asyncio.CancelledError:
                self.end(item, "cancelled")
                raise
            except asyncio.TimeoutError:
                self.end(item, "expired")
                raise DecisionError("TIMEOUT") from None
            except Exception:
                self.end(item, "failed")
                raise DecisionError("CONTROLLER_FAILED") from None
            if type(result) is not Decision or result.request_id != rid:
                self.end(item, "failed")
                raise DecisionError("INVALID_INPUT")
            return self.claim(binding, result)
        finally:
            item.invoking = False
