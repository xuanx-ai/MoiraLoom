"""Checked housing scenario, versioned schedule and text protocol."""

from scenarios.real_estate import dialogue
from scenarios.real_estate.investigation import CHECKED_MARKET
from scenarios.real_estate.market import ROLES

from .game import GameSpec
from .lightweight import Dialogue

HOUSING = GameSpec(
    CHECKED_MARKET,
    "M1",
    tuple(r for r in ROLES if r != "M1"),
    dialogue.DAYS,
    Dialogue(dialogue.profile, dialogue.prompt, dialogue.named_choice, "info-v2"),
)
