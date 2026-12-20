"""A deterministic policy driven only by public option kinds."""
from ..contracts.messages import Decision, DecisionRequest, freeze


class ScriptedController:
    def __init__(self, kind: str, args=None):
        self.kind = kind
        self.args = freeze({} if args is None else args)

    async def decide(self, request: DecisionRequest) -> Decision:
        for option in request.options:
            if option.kind == self.kind:
                return Decision(request.request_id, request.view.token, "choose",
                                option.id, self.args)
        if request.can_wait:
            return Decision(request.request_id, request.view.token, "wait")
        raise ValueError("no matching action")
