"""What a trade route is worth: the caravan's payment on arrival - gold, and as many beakers - and the route's trade
for years after, in the common currency (value.py: shield equivalents now).

Rough by design. The shape is what players worked out for Civ2 (Apolyton, "Calculating Caravan and Freight Delivery
Payments"; CivFanatics, "The caravan trade formula"):

    payment   = (distance + 10) * (trade of both cities) / 24
                * 2 to another continent, / 2 between two cities of one people, * 3/2 by Freight,
                * the commodity's bonus where the city demands it, * 2/3 after Railroad and * 2/3 again after Flight
    per turn  = (trade of both cities + 4) / 8, halved between two cities of one people

The payment comes twice: "Revenue: N gold" goes into the treasury and N beakers into the research under way, one for
one whatever the city, the distance or the owner (docs/reference/game-internals.md, the caravan's entry). The advance comes at
the next turn's reckoning, and what the box held beyond its cost is lost with it.

What the bot cannot see is guessed: a city's trade from its size, the chance that the other city wants the goods. The
constants are to be refitted against the payments the game reports ("Revenue: N gold") and the routes' bonuses the
city window lists (`Commerce.routes`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping

from ...world import AnyGood, Good, Position
from .value import GOLD_IN_SHIELDS, Weights, annuity

ROUTE_HORIZON = 50                   # turns a route is counted for: cities fall, routes are replaced
TRADE_BASE, TRADE_PER_CITIZEN = 1.0, 1.2   # a city's trade guessed from its size (the overview does not show it)
COASTAL_TRADE = 1.0                  # ... and the ocean's arrows of a coastal city
DEMAND_BONUS = 2.0                   # the payment where the goods are wanted: 2 for hides, salt, wool ... up to 4
DEMAND_ROUTE_BONUS = 1.5             # ... and the route's own trade, a guess
DEMAND_CHANCE = 0.2                  # a city wants 3 of the 16 commodities: the chance where its wants are not known
FREIGHT_BONUS = 1.5
AGE_CUT = 2 / 3                      # after Railroad, and again after Flight


def estimated_trade(size: int, coastal: bool = False) -> float:
    """A city's trade arrows, from its size."""
    return TRADE_BASE + size * TRADE_PER_CITIZEN + (COASTAL_TRADE if coastal else 0.0)


@dataclass(frozen=True)
class Route:
    """A route a caravan could set up from its home city."""
    distance: int                    # tiles between the two cities
    home_trade: float                # the home city's trade arrows
    partner_size: int                # the other city's size (as last seen)
    foreign: bool                    # the other city is another people's
    demanded: float = DEMAND_CHANCE  # the chance the other city wants the caravan's goods
    other_continent: bool = False
    freight: bool = False
    ages: int = 0                    # of Railroad and Flight, how many we know


def payment(r: Route) -> float:
    """The gold the game pays when the route is set up."""
    gold = (r.distance + 10) * (r.home_trade + estimated_trade(r.partner_size)) / 24
    if r.other_continent:
        gold *= 2
    if not r.foreign:
        gold /= 2
    if r.freight:
        gold *= FREIGHT_BONUS
    gold *= 1 + r.demanded * (DEMAND_BONUS - 1)
    return gold * AGE_CUT ** r.ages


def trade_per_turn(r: Route) -> float:
    """The trade arrows the route brings us each turn: halved between two cities of ours, but then both are ours."""
    arrows = (r.home_trade + estimated_trade(r.partner_size) + 4) / 8
    return arrows * (1 + r.demanded * (DEMAND_ROUTE_BONUS - 1))


def research(r: Route, advance: float = math.inf) -> float:
    """The beakers the payment adds to the research under way: as many as its gold, but none beyond the advance - the
    box is emptied when the advance comes. `advance` is what an advance costs, in beakers; how full the box stands
    when the caravan arrives is not known, so the room left is taken as anywhere from nothing to all of it: the
    expected min(payment, room)."""
    paid = payment(r)
    if math.isinf(advance):
        return paid
    if advance <= 0.0:
        return 0.0
    return paid - paid * paid / (2 * advance) if paid <= advance else advance / 2


def worth(r: Route, w: Weights, arrive_in: float, beaker: float = 0.0, advance: float = math.inf) -> float:
    """The route in shield equivalents now: the payment on arrival - its gold, and its beakers at `beaker` shields each
    (the price the rates review weighs a beaker at) - and its trade for ROUTE_HORIZON turns after."""
    now: float = (payment(r) * GOLD_IN_SHIELDS * w.gold + research(r, advance) * beaker) * w.discount ** max(0.0, arrive_in)
    return now + annuity(trade_per_turn(r) * w.trade, w.discount, start_in=arrive_in, horizon=ROUTE_HORIZON)


def demand_chance(supplies: "frozenset[AnyGood] | None", demands: "frozenset[AnyGood] | None") -> float:
    """The chance a caravan from a city that supplies `supplies` carries what a city demanding `demands` wants: the
    game loads one of its home city's goods. Unknown on either side: DEMAND_CHANCE."""
    if not supplies or demands is None:
        return DEMAND_CHANCE
    return len(supplies & demands) / len(supplies)


@dataclass(frozen=True)
class TradeOutlook:
    """What the bot knows that the routes' worth depends on and the map does not show."""
    ages: int = 0                    # of Railroad and Flight, how many we know
    freight: bool = False            # our cities build Freight rather than Caravans
    supplies: Mapping[Position, frozenset[AnyGood]] = field(default_factory=dict)   # our city → the goods it supplies,
    demands: Mapping[Position, frozenset[AnyGood]] = field(default_factory=dict)    # ... and those it demands (Info panel)
    beaker: float = 0.0              # what a beaker is worth, in shields (the rates review's price): a payment's research
    advance: float = math.inf        # the beakers an advance costs at the present pace: no payment adds more


def choose_goods(offered: tuple[AnyGood, ...], demands: Mapping[Position, frozenset[AnyGood]]) -> AnyGood:
    """The goods a city should load its caravan with: of those on offer, the one most of the cities whose demands
    we have read (ours from the Info panels, foreign ones from the notices as our caravans look at them) ask for;
    the first on offer when none is asked for - but Food Supplies last: a food caravan feeds a city and sets up no
    route (it helps a wonder like any other). The demanded good doubles a route's payment."""
    wanted: dict[AnyGood, int] = {}
    for asked in demands.values():
        for good in asked:
            wanted[good] = wanted.get(good, 0) + 1
    return max(offered, key=lambda g: (wanted.get(g, 0), g is not Good.FOOD, -offered.index(g)))
