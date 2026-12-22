"""Pure action checks. Only the scenario policy may publish diagnostics."""

from dataclasses import dataclass

from .world import WorldError


@dataclass(frozen=True)
class TimeWindow:
    """World ticks in [start, stop), independent of decision rounds."""

    start: int
    stop: int

    def possible_at(self, now: int) -> bool:
        return max(now, self.start) < self.stop


class ActionRejected(WorldError):
    def __init__(self, code: str, **detail):
        super().__init__(code)
        self.detail = detail
