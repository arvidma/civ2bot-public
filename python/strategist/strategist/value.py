"""The common currency: every proposal is valued in shield equivalents now.

A benefit that arrives later is worth less (the discount γ per turn), and one that may not arrive at all is weighted by
its probability. The strategy never changes the formulas here - only the weights and the discount.
"""
from __future__ import annotations

from dataclasses import dataclass

from civ2bot.civilopedia import Yield

#: The exchange rate between gold and the common currency: the game sells the last shields of a build for about two gold
#: each, so a coin is worth half a shield. Trade arrows are weighed by the strategy (`Weights.trade`): an arrow is a coin,
#: a beaker or a smile, as the rates split it.
GOLD_IN_SHIELDS = 0.5


@dataclass(frozen=True)
class Weights:
    """How much one unit of each kind of benefit is worth, in shields, under the current strategy."""
    food: float = 1.2
    shields: float = 1.0
    trade: float = 0.7
    science: float = 1.0          # multiplies trade's share that goes to science
    gold: float = 1.0
    security: float = 1.0         # multiplies the value of defence
    expansion: float = 1.0        # multiplies the value of new cities
    discount: float = 0.95        # γ per turn
    turns_left: float = 1e9       # turns the game has left: nothing is worth anything after it (annuity's `left`)

    def tile(self, y: Yield) -> float:
        return y.food * self.food + y.shields * self.shields + y.trade * self.trade


def annuity(per_turn: float, discount: float, start_in: float = 0.0, horizon: float = 60, left: float = 1e9) -> float:
    """The present value of `per_turn` every turn from `start_in` turns from now, for `horizon` turns - and no
    further than `left`, the turns the game has left: a city founded ten turns from the end yields ten turns, not
    the sixty one founded with two hundred and fifty left is valued over."""
    horizon = min(horizon, left - max(0.0, start_in))
    if per_turn == 0 or horizon <= 0:
        return 0.0
    first = float(discount ** max(0.0, start_in))
    return per_turn * first * (1 - float(discount ** horizon)) / (1 - discount)


def beaker_lasts(left: float, to_advance: float, discount: float) -> float:
    """The share of a beaker's worth the game has time for. A beaker is worth nothing in itself: it brings an advance
    nearer, which yields a turn once it is known (`to_advance` turns from now) and no further than the game's last
    turn. The weight of science is that yield over `annuity`'s whole horizon; here is the part of it that fits in the
    `left` turns: 1 far from the end, 0 where no advance comes before it. A coin buys a guard the same turn, and what
    that is worth counts the end already. b194 s1 gave 90 % of its trade to science on the game's last turn, and lost
    five cities in the twenty before it with their guards unbought for want of gold."""
    whole = annuity(1.0, discount, start_in=to_advance)
    return annuity(1.0, discount, start_in=to_advance, left=left) / whole if whole > 0.0 else 0.0


CITIZEN_YIELD = 2.5                  # what a citizen yields a turn, in shields: the tile it works, less the food it eats
FOOD_ROW = 10                        # food a row of the food box holds; the box has a row for each citizen and one more
SURPLUS = 2                          # the food surplus a growing city is counted to have where none is read
REGROW_MAX = 40                      # turns at most a city is counted to take to grow back the citizen a settler took


def regrow_worth(size: int, discount: float, surplus: float = SURPLUS, start_in: float = 0.0, left: float = 1e9) -> float:
    """What the citizen a settler or a worker takes from a city of `size` costs, in shields: its yield until the city
    has grown it back - a box of food at the size it falls to, at the surplus it has, REGROW_MAX turns at most (the
    broker's price of a settler's citizen, and of a worker's)."""
    regrow = min(REGROW_MAX, size * FOOD_ROW / max(1.0, surplus))
    return annuity(CITIZEN_YIELD, discount, start_in=start_in, horizon=regrow, left=left)


def citizen_worth(size: int, cap: int, discount: float, surplus: float = SURPLUS, left: float = 1e9) -> float:
    """What a citizen of a city of `size` is worth, in shields: taken from the city (a settler, a worker), the city
    grows on from one size lower and stands a citizen short until it reaches the size it cannot pass (`cap`, the
    gate of an aqueduct or a sewer) - its yield for the turns the city takes to grow from `size` to the gate. Much in
    a young city on its way, little in one at its gate. Given to a city (a worker joining), the same the other way.
    Priced at a fixed 14 to 44 shields, the realms built some 360 workers a seat, a citizen each, and broke up or
    starved most of them while their cities stood at two and three citizens."""
    growing = sum(FOOD_ROW * (s + 1) for s in range(max(1, size), cap)) / max(1.0, surplus)
    return annuity(CITIZEN_YIELD, discount, 0.0, growing, left)

