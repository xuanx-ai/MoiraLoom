"""Simulation-only cash purchase and handover policy."""

from moiraloom.commitments import CommitmentService, Leg, Plan, Template, account
from moiraloom.commitments.model import CLOCK, get, require, rows
from moiraloom.commitments.service import signed

FIELDS = {
    "amount": int,
    "unit": str,
    "payment_mode": str,
    "delivery_by": int,
    "expires": int,
}
TRADE_VIEW = {
    "tick": int,
    "available": int,
    "held": int,
    "agreements": (
        dict(
            id=str,
            home=str,
            author=str,
            version=int,
            parties=(str,),
            signed=(str,),
            state=str,
            **FIELDS,
        ),
    ),
}


def targets(root, role):
    if role in ("A", "B"):
        for home, _ in rows(root, "listing"):
            if not root.members("pair", "owns", role, home) and root.members(
                "in", home, "owns"
            ):
                yield home


def expand(root, buyer, home, args):
    seller = root.relation(next(iter(root.members("in", home, "owns")))).source
    amount = args["amount"]
    require(
        args["unit"] == "CNY"
        and args["payment_mode"] == "cash"
        and amount > 0
        and args["expires"] > 0
        and args["delivery_by"] > 0,
        "INVALID_TERMS",
    )
    return Plan(
        (buyer, seller),
        (
            Leg("balance", buyer, seller, "cash." + buyer, amount, "CNY"),
            Leg("asset", seller, buyer, home),
        ),
        args["delivery_by"],
        args["expires"],
    )


def verify(root, duty, evidence):
    # The listing's simulated vacancy day and the bound owner's key release are both needed.
    home = duty["resource"]
    return (
        evidence == "keys:" + home
        and get(root, CLOCK, CLOCK)["tick"] >= get(root, home, "listing")["days"]
        and bool(root.members("pair", "owns", duty["debtor"], home))
    )


PURCHASE = Template("purchase.v1", FIELDS, targets, expand, verify)


def service():
    return CommitmentService([PURCHASE])


def balances(roles):
    for role in roles:
        yield from account(
            "cash." + role, role, "CNY", {"A": 400000, "B": 900000}.get(role, 0)
        )


def view(root, role):
    a = get(root, "cash." + role, "tx.balance")
    agreements = []
    for i, o in rows(root, "tx.offer"):
        if role not in o["parties"]:
            continue
        state = (
            get(root, i, "tx.agreement")["state"]
            if o["state"] == "MATCHED"
            else o["state"]
        )
        agreements.append(
            dict(
                id=i,
                home=o["target"],
                author=o["author"],
                version=o["seq"],
                parties=o["parties"],
                signed=sorted(signed(root, i)),
                state=state,
                **get(root, i, o["template"]),
            )
        )
    return {
        "tick": get(root, CLOCK, CLOCK)["tick"],
        "available": a["total"] - a["held"],
        "held": a["held"],
        "agreements": agreements,
    }


def historical_offers(record):
    """Read-only legacy report. Speech cannot supply omitted terms."""
    return tuple(
        (c["revision"], c["role"], c["to"], c["args"]["amount"])
        for c in record["commits"]
        if c["action"] == "offer"
    )
