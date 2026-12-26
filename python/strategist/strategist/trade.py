"""What a trade route is worth: the caravan's payment on arrival and the route's trade
for years after, in the common currency (value.py: shield equivalents now).

Rough by design. The shape is what players worked out for Civ2 (Apolyton, "Calculating Caravan and Freight Delivery
Payments"; CivFanatics, "The caravan trade formula"):

    payment   = (distance + 10) * (trade of both cities) / 24
                * 2 to another continent, / 2 between two cities of one people, * 3/2 by Freight,
                * the commodity's bonus where the city demands it, * 2/3 after Railroad and * 2/3 again after Flight
    per turn  = (trade of both cities + 4) / 8, halved between two cities of one people, the fraction dropped each time

The payment comes twice: "Revenue: N gold" goes into the treasury and N beakers into the research under way, one for
one whatever the city, the distance or the owner (docs/reference/game-internals.md, the caravan's entry). Only the gold
is counted: the beakers priced as well (H128, round 3: more routes and twice the revenue) gave no more advances by
turn 250 and fewer cities by turn 150.

What the bot cannot see is guessed: a city's trade from its size, the chance that the other city wants the goods. The
constants are to be refitted against the payments the game reports ("Revenue: N gold") and the routes' bonuses the
city window lists (`Commerce.routes`).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Mapping, Sequence

from civ2bot.world import AnyGood, Good, Position
from .value import GOLD_IN_SHIELDS, Weights, annuity

ROUTE_HORIZON = 50                   # turns a route is counted for: cities fall, routes are replaced
TRADE_BASE, TRADE_PER_CITIZEN = 1.0, 1.2   # a city's trade guessed from its size (the overview does not show it)
COASTAL_TRADE = 1.0                  # ... and the ocean's arrows of a coastal city
DEMAND_BONUS = 2.0                   # the payment where the goods are wanted: 2 for hides, salt, wool ... up to 4
DEMAND_ROUTE_BONUS = 1.5             # ... and the route's own trade, a guess
DEMAND_CHANCE = 0.2                  # a city wants 3 of the 16 commodities: the chance where its wants are not known
ROUNDED_OFF = 7 / 16                 # what dropping the fraction of a sum of whole arrows over 8 takes on the average,
ROUNDED_OFF_OWN = 15 / 32            # ... and of half that, dropped again, at each end between two cities of one people
FREIGHT_BONUS = 1.5
AGE_CUT = 2 / 3                      # after Railroad, and again after Flight
HOME_PACE, ABROAD_PACE = 0.53, 0.82  # turns a step our caravans take to a city of ours and to a foreign one, over what roads there are:
                                     # the middle of 463 and 68 deliveries at turns 100 to 199 (H238)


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
    partner_trade: float | None = None   # the other city's trade arrows, where its window shows them: one of ours

    @property
    def both(self) -> float:
        """The trade of the two cities together."""
        return self.home_trade + (self.partner_trade if self.partner_trade is not None else estimated_trade(self.partner_size))


def payment(r: Route) -> float:
    """The gold the game pays when the route is set up."""
    gold = (r.distance + 10) * r.both / 24
    if r.other_continent:
        gold *= 2
    if not r.foreign:
        gold /= 2
    if r.freight:
        gold *= FREIGHT_BONUS
    gold *= 1 + r.demanded * (DEMAND_BONUS - 1)
    return gold * AGE_CUT ** r.ages


def trade_per_turn(r: Route) -> float:
    """The trade arrows the route brings us each turn: halved between two cities of ours, but then both are ours. The
    game drops the fractions at each step - nothing at all until two cities of ours make twelve arrows together - and
    the cities' trade is a guess here, so what the rounding takes on the average is taken off (ROUNDED_OFF)."""
    whole = (r.both + 4) / 8
    arrows = max(0.0, whole - ROUNDED_OFF) if r.foreign else 2 * max(0.0, whole / 2 - ROUNDED_OFF_OWN)
    return arrows * (1 + r.demanded * (DEMAND_ROUTE_BONUS - 1))


def worth(r: Route, w: Weights, arrive_in: float) -> float:
    """The route in shield equivalents now: the payment's gold on arrival and its trade for ROUTE_HORIZON turns after."""
    now: float = payment(r) * GOLD_IN_SHIELDS * w.gold * w.discount ** max(0.0, arrive_in)
    return now + annuity(trade_per_turn(r) * w.trade, w.discount, start_in=arrive_in, horizon=ROUTE_HORIZON)


def as_paid(r: Route, w: Weights, steps: float) -> float:
    """H238: the route in shield equivalents by what the game pays for it: the payment in gold and as many beakers, and the
    whole arrows its rounding leaves (none between two cities of ours that make under twelve together), after a walk of `steps`
    at the pace caravans keep."""
    arrive_in = steps * (ABROAD_PACE if r.foreign else HOME_PACE)
    now: float = payment(r) * (GOLD_IN_SHIELDS * w.gold + w.science) * w.discount ** max(0.0, arrive_in)
    whole = int(r.both + 4) // 8
    arrows = whole if r.foreign else whole // 2 * 2
    return now + annuity(arrows * w.trade, w.discount, start_in=arrive_in, horizon=ROUTE_HORIZON)


def as_shown(r: Route, home: int | None, partner: int | None) -> Route:
    """H238: the route with the trade our cities' windows last showed in place of the guess from their size; None: no window
    read, or not a city of ours."""
    return replace(r, home_trade=r.home_trade if home is None else float(home),
                   partner_trade=None if partner is None or r.foreign else float(partner))


def reordered(offers: "Sequence[tuple[float, Position]]", paid: "Mapping[Position, float]") -> list[tuple[float, Position]]:
    """H238: a caravan's trade cities in the order of what they pay (as_paid), the best of them offered at what the best was
    offered at before and the others in proportion: where a caravan goes with its goods is changed, not whether it takes them
    to a city rather than to a wonder."""
    top, best = max((v for v, _ in offers), default=0.0), max((paid[p] for _, p in offers), default=0.0)
    if best <= 0.0:
        return list(offers)
    return [(top * paid[p] / best, p) for _, p in offers]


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
    trades: Mapping[Position, int] = field(default_factory=dict)     # H238: our city → the trade its window last showed
    as_paid: bool = False            # H238: a caravan's trade cities ordered by what the game pays (trade.reordered)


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
