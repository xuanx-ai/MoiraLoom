"""Build an authorized batch before publishing any part of it."""
from secrets import token_urlsafe
from ..contracts.codec import Codec
from ..contracts.internal import ProjectionContext
from ..contracts.messages import ActionOption, DecisionRequest, Observation, Receipt, Source, View
from .delivery import Delivery
from .policy import ObservationPolicy


class Projector:
    def __init__(self, policy: ObservationPolicy, codec: Codec):
        self.policy = policy
        self.codec = codec

    def project(self, ctx: ProjectionContext, events, delivery: Delivery, *, can_wait=False):
        delivery.check(ctx)
        schema, facts = self.policy.facts(ctx)
        view = View(token_urlsafe(), schema, facts)
        self.codec.schemas.check(schema, view.facts)
        batch = {}
        for event in events:
            if (ctx.binding.scope not in event.audience
                    or event.channel not in ctx.authorized_channels
                    or event.event_id in batch or delivery.lookup(event.event_id)):
                continue
            draft = self.policy.observe(ctx, event)
            if draft is None:
                continue
            source = None
            if draft.source_kind:
                source = Source(token_urlsafe(), draft.source_kind, draft.source_label)
            batch[event.event_id] = Observation(token_urlsafe(), draft.schema, draft.data, source)

        options, targets = [], {}
        for item in self.policy.options(ctx, view):
            option = ActionOption(token_urlsafe(), item.kind, item.label, item.args_schema)
            options.append(option)
            targets[option.id] = item.target
        request = DecisionRequest(token_urlsafe(), view, delivery.pending() + tuple(batch.values()),
                                  tuple(options), can_wait)
        self.codec.encode(request)
        delivery.check(ctx)
        delivery.record(batch)
        return request, targets

    def receipt(self, ctx, delivery, request_id, result):
        delivery.check(ctx)
        draft = self.policy.feedback(ctx, result)
        ref = delivery.lookup(draft.event_id) if draft.event_id else None
        public = Receipt(request_id, result.status, draft.code, draft.detail, ref)
        self.codec.encode(public)
        return public
