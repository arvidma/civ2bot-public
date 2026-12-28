"""Unit tests for the example ExpansionBot's settlers, without a game.

    tools/unit.py
"""
from __future__ import annotations

import unittest

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from civ2bot.bots.expansion import ExpansionBot
from civ2bot.units import UnitAction
from civ2bot.world import Position


class SettlerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.bot = ExpansionBot(MagicMock())
        self.orders: list[UnitAction] = []
        plan = self.bot.p.units.plan.return_value
        plan.order.side_effect = self.orders.append
        self.world: Any = SimpleNamespace(cities=(), known_cities=())

    def settler(self, at: Position) -> Any:
        unit = SimpleNamespace(id=47, kind="Settlers", position=at)
        return SimpleNamespace(unit=unit, can=lambda order: True, label_of=str)

    def test_a_founding_that_gave_nothing_is_not_ordered_again(self) -> None:
        """With the game's 255 cities in the world "Build New City" stays on the menu and does nothing."""
        here = self.settler(Position(125, 17))
        for _ in range(3):
            self.bot._settle(here, self.world)
        self.assertEqual(self.orders, [UnitAction.FOUND_CITY, UnitAction.AUTOMATE, UnitAction.AUTOMATE])

    def test_the_same_settler_founds_elsewhere(self) -> None:
        self.bot._settle(self.settler(Position(125, 17)), self.world)
        self.bot._settle(self.settler(Position(131, 17)), self.world)
        self.assertEqual(self.orders, [UnitAction.FOUND_CITY, UnitAction.FOUND_CITY])


if __name__ == "__main__":
    unittest.main()
