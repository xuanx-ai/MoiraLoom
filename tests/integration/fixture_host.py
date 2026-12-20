"""Trusted test host. No simulation clock, transaction engine or external services."""
from moiraloom.contracts.codec import Codec
from moiraloom.contracts.schemas import Schemas
from moiraloom.contracts.internal import Binding, Scope, ProjectionContext
from moiraloom.contracts.messages import Decision
from moiraloom.controllers.runner import Registry
from moiraloom.visibility.delivery import Delivery
from moiraloom.visibility.policy import EventRef, FeedbackDraft, InternalResult, ObservationDraft, OptionDraft
from moiraloom.visibility.projector import Projector

A = Scope("world", "main", "A")
B = Scope("world", "main", "B")
CODEC = Codec(Schemas({
    "water.view.v1": {"station": str},
    "house.view.v1": {"budget": int, "price": int},
    "social.message.v1": {"text": str},
    "water.empty.v1": {},
    "offer.v1": {"amount": int},
    "receipt.REQUEST_RECORDED": {},
    "receipt.NOT_AVAILABLE": {},
    "receipt.VIEW_CHANGED": {},
}))


def event(eid="e1", text="100 units remain", recipient=A, sender="inspector", **other):
    return EventRef(eid, frozenset([recipient]), "mail",
                    {"text": text, "sender": sender, **other})


class Policy:
    def facts(self, ctx):
        snap = ctx.readonly_snapshot
        if "price" in snap:
            return "house.view.v1", {"budget": snap["budget"], "price": snap["price"]}
        return "water.view.v1", {"station": "North"}

    def observe(self, ctx, event):
        if event.data.get("hidden"):
            return None
        return ObservationDraft("social.message.v1", {"text": event.data["text"]},
                                "claim", event.data["sender"])

    def options(self, ctx, view):
        if view.schema == "house.view.v1":
            return (OptionDraft("offer", "Offer", "offer.v1", "listing-1"),)
        return (OptionDraft("water.inspect", "Inspect", "water.empty.v1", "reservoir-7"),)

    def feedback(self, ctx, result):
        return FeedbackDraft({"accepted": "REQUEST_RECORDED", "rejected": "NOT_AVAILABLE",
                              "refresh": "VIEW_CHANGED"}[result.status])


class Host:
    def __init__(self, snapshot=None, scope=A, revision=1):
        self.registry = Registry(CODEC)
        self.projector = Projector(Policy(), CODEC)
        self.commits = {}
        self.scope = scope
        self.revision = revision
        self.snapshot = snapshot or {}
        self.bind(1)

    def bind(self, epoch, channels=("mail",)):
        if hasattr(self, "delivery"):
            self.delivery.revoke()
        self.binding = Binding(self.scope, "person", f"ctl-{epoch}", epoch)
        self.ctx = ProjectionContext(self.binding, epoch, self.revision,
                                     self.snapshot, frozenset(channels))
        self.registry.bind(self.binding, epoch)
        self.delivery = Delivery(self.binding, epoch)

    def issue(self, *events, can_wait=True):
        request, targets = self.projector.project(self.ctx, events, self.delivery,
                                                  can_wait=can_wait)
        self.item = self.registry.register(self.ctx, request, targets)
        self.request = request
        return request

    def choose(self, args=None):
        r = self.request
        return Decision(r.request_id, r.view.token, "choose", r.options[0].id, args or {})

    def acknowledge(self):
        self.delivery.confirm(self.ctx, [o.id for o in self.request.observations])

    def apply(self, proposal, status="accepted"):
        if proposal.key not in self.commits:
            if not self.registry.is_current(proposal.binding):
                status = "rejected"
            self.commits[proposal.key] = InternalResult(status, "secret", {"private": 850000})
        return self.commits[proposal.key]

    def finish(self, status="accepted"):
        proposal = self.registry.submit(self.binding, self.request.request_id)
        result = self.apply(proposal, status)
        receipt = self.projector.receipt(self.ctx, self.delivery, proposal.request_id, result)
        self.registry.complete(proposal, receipt)
        return receipt

    async def run(self, controller):
        await self.registry.invoke(self.binding, self.request.request_id, controller)
        self.acknowledge()
        return self.finish()
