"""A skeleton for your own bot. Copy the directory, change the name in bot.toml and fill in the decisions.

The bot gets a `Player` (the bot API) and its name, and writes its log with `self.log` (civ2bot.logs); `play()` must
play until the turn number reaches `until_turn`. `BotBase` does that: it runs the loop, keeps the bot's attributes over a restart of its container,
answers the questions every bot meets safely and calls the `on_*` methods below. Fill in the ones you need; the
others have sensible defaults (see civ2bot/botkit.py). Only the standard library and `civ2bot` can be imported in
the sandbox.
"""
from __future__ import annotations

from enum import Enum

from civ2bot import Player
from civ2bot.botkit import BotBase
from civ2bot.decisions import Decision
from civ2bot.units import ActiveUnit, UnitAction


class Topic(Enum):
    """What the bot's log records are about: name your own (the log server's rules and tools/logs.py use the names)."""
    PLAN = "plan"
    UNITS = "units"


class MyBot(BotBase[Topic]):
    def __init__(self, player: Player, name: str) -> None:
        super().__init__(player, name, Topic)
        self.plan: dict[int, str] = {}              # attributes are remembered over a restart: keep them picklable

    def on_turn_start(self) -> None:
        """Once per turn, before the first unit: read the world and plan."""
        world = self.p.world.survey()
        self.log.info(Topic.PLAN, f"{len(world.cities)} cities, {len(world.units)} units",
                      cities=len(world.cities), units=len(world.units))

    def on_unit(self, active: ActiveUnit) -> None:
        """THIS is where the bot's strategy lives: one unit waits for orders."""
        order = next((o for o in (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN) if active.can(o)), None)
        if order:
            self.p.units.commit(self.p.units.plan(active).order(order))

    def on_decision(self, d: Decision) -> None:
        """The game asks something. Answer what you care about; the rest gets BotBase's safe answers."""
        super().on_decision(d)
