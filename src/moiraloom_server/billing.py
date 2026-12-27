"""Integer nanounits of a single configured currency. Prices are per token."""

import math
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime

from .lightweight import ProviderError
from .storage import Conflict, encode


@dataclass(frozen=True)
class Pricing:
    version: str
    input_rate: int
    cached_rate: int
    output_rate: int
    max_input: int
    max_output: int

    def __post_init__(self):
        values = (
            self.input_rate,
            self.cached_rate,
            self.output_rate,
            self.max_input,
            self.max_output,
        )
        if (
            not self.version
            or any(type(v) != int or v < 0 for v in values)
            or not self.max_input
            or not self.max_output
            or self.reserve >= 2**63
        ):
            raise ValueError("invalid rates")

    @property
    def reserve(self):
        return (
            self.max_input * max(self.input_rate, self.cached_rate)
            + self.max_output * self.output_rate
        )

    def price(self, usage):
        p = usage.get("prompt_tokens")
        c = usage.get("completion_tokens")
        hit = usage.get("prompt_cache_hit_tokens", 0)
        if any(type(x) != int or x < 0 for x in (p, c, hit)) or hit > p:
            return None
        cost = (
            (p - hit) * self.input_rate + hit * self.cached_rate + c * self.output_rate
        )
        return cost if cost < 2**63 else None


class Ledger:
    def __init__(self, q, pricing, *, daily, per_owner, per_game, round_calls):
        self.q = q
        self.pricing = pricing
        self.limits = {"global": daily, "owner": per_owner, "game": per_game}
        self.round_calls = round_calls
        if any(
            type(n) != int or not 0 <= n < 2**63
            for n in (*self.limits.values(), round_calls)
        ):
            raise ValueError("invalid limits")

    def set_cap(self, scope, subject, amount):
        if (
            scope not in self.limits
            or type(amount) != int
            or not 0 <= amount < 2**63
            or (scope == "global" and subject != "*")
        ):
            raise ValueError("invalid cap")
        with self.q.write():
            self.q.db.execute(
                "INSERT OR REPLACE INTO caps VALUES(?,?,?)", (scope, subject, amount)
            )

    def totals(self, scope, subject, day=None):
        clause = {"global": "1", "owner": "owner=?", "game": "game=?"}[scope]
        args = [int(self.q.clock() // 86400) if day is None else day]
        if scope != "global":
            args.append(subject)
        rows = self.q.db.execute(
            "SELECT status,sum(amount) FROM attempts WHERE day=? AND "
            + clause
            + " GROUP BY status",
            args,
        )
        return dict(rows)

    def reserve(self, t, model, width):
        with self.q.write():
            self.q.guard(t)
            day = int(self.q.clock() // 86400)
            for scope, subject in [
                ("global", "*"),
                ("owner", t.owner),
                ("game", t.game),
            ]:
                cap = self.q.db.execute(
                    "SELECT amount FROM caps WHERE scope=? AND subject=?",
                    (scope, subject),
                ).fetchone()
                limit = cap[0] if cap else self.limits[scope]
                if (
                    sum(self.totals(scope, subject, day).values())
                    + self.pricing.reserve
                    > limit
                ):
                    raise Conflict("BUDGET_" + scope.upper())
            start = t.seq // width * width
            if (
                self.q.db.execute(
                    "SELECT count(*) FROM attempts WHERE game=? AND seq>=? AND seq<?",
                    (t.game, start, start + width),
                ).fetchone()[0]
                >= self.round_calls
            ):
                raise Conflict("ROUND_LIMIT")
            self.q.db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,'RESERVED',?,?,NULL)",
                (
                    t.game,
                    t.seq,
                    t.fence,
                    t.owner,
                    day,
                    model,
                    encode(asdict(self.pricing)),
                    self.pricing.reserve,
                    self.pricing.reserve,
                ),
            )

    def settle(self, t, usage):
        amount = self.pricing.price(usage)
        status = "UNKNOWN" if amount is None else "SETTLED"
        self.q.db.execute(
            """UPDATE attempts SET status=?,amount=?,usage=?
            WHERE game=? AND seq=? AND fence=? AND status='RESERVED'""",
            (
                status,
                self.pricing.reserve if amount is None else amount,
                encode(usage),
                t.game,
                t.seq,
                t.fence,
            ),
        )

    def reconcile(self, t, amount):
        """Trusted operator only. Settle an ambiguous attempt exactly once."""
        if type(amount) != int or not 0 <= amount < 2**63:
            raise ValueError("invalid amount")
        with self.q.write():
            if (
                self.q.db.execute(
                    """UPDATE attempts SET status='SETTLED',amount=? WHERE game=? AND seq=? AND fence=? AND status='UNKNOWN'""",
                    (amount, t.game, t.seq, t.fence),
                ).rowcount
                != 1
            ):
                raise Conflict("NOT_UNKNOWN")
            self.q.event(t.game, t.seq, "RECONCILED", fence=t.fence, amount=amount)


def retry_after(value, now):
    if value:
        try:
            if value.isdecimal():
                return min(int(value), 86400)
            return max(0, math.ceil(parsedate_to_datetime(value).timestamp() - now))
        except (TypeError, ValueError, OverflowError):
            pass
    return 0


class Meter:
    def __init__(self, service, t, client):
        self.service = service
        self.t = t
        self.client = client
        self.model = client.model
        self.reason = None
        self.delay = 0
        self.usage = None
        self.block = False
        self.returned = False

    async def complete(self, messages):
        ledger = self.service.ledger
        try:
            if ledger.q.guard(self.t)["malformed"]:
                messages = [
                    *messages,
                    {
                        "role": "user",
                        "content": "上次回复不符合菜单格式。只返回一个有效的 JSON 动作，不使用工具。",
                    },
                ]
            if (
                len(encode(messages)) > ledger.pricing.max_input
                or self.client.max_tokens > ledger.pricing.max_output
            ):
                raise Conflict("TOKEN_LIMIT")
            ledger.reserve(self.t, self.model, self.service.width)
        except Conflict as exc:
            self.reason = str(exc)
            self.block = True
            raise
        try:
            answer, self.usage = await self.client.complete(messages)
            self.returned = True
            return answer, self.usage
        except ProviderError as exc:
            self.reason = f"HTTP_{exc.status}"
            self.block = exc.status not in (408, 429) and exc.status < 500
            self.delay = retry_after(exc.retry_after, ledger.q.clock())
            raise
