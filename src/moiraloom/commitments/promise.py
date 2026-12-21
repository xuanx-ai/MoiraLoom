"""Unilateral task commitments. Scenarios issue and validate evidence."""

from .model import Leg, Plan, Template, require


def task_promise(targets, verify, *, timed=True):
    """targets(root, actor) yields eligible beneficiary IDs.

    verify(root, duty, evidence_ref) must check the authoritative completion
    record for this duty, including issuer, task and debtor.
    """

    def expand(root, actor, target, args):
        require(
            args["task_id"].strip() and (not timed or args["due"] > 0), "INVALID_TERMS"
        )
        return Plan(
            (actor,), (Leg("task", actor, target, args["task_id"]),), args.get("due", 0)
        )

    fields = {"task_id": str}
    if timed:
        fields["due"] = int
    return Template(
        "promise.v1" if timed else "pledge.v1",
        fields,
        targets,
        expand,
        verify,
        unilateral=True,
        timed=timed,
    )
