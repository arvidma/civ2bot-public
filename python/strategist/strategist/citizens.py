"""Where a city's citizens work: an arrangement that serves the build, as long as the city is fed.

The game's own arrangement favours food and trade; a young city that should turn out settlers then makes a shield a
turn. `choose_tiles()` picks the tiles from their terrain and improvements as the city window shows them (yields
from the Civilopedia), weighting shields up while the city builds units, and then trades tiles until the food covers
the citizens with a surplus. The bot checks the result with the game's own totals (`cities.evaluate`) before it
commits it.
"""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace

from civ2bot.city import CityDetail, CityTile, Moods, TileOffset
from civ2bot import civilopedia
from civ2bot.civilopedia import Yield
from civ2bot.world import Government, Improvement, MapTile, Position, Terrain
from .value import Weights

FOOD_PER_CITIZEN = 2
MIN_SURPLUS = 1
FOOD_ROW = 10                        # food a row of the food box holds; the box has a row for each citizen and one more
GROWTH_HORIZON = 30                  # turns a citizen grown is counted for, in what a box of food is worth
HARBOUR_FOOD = 1                     # what a Harbour adds to every ocean tile its city works
MIN_PROMISE = 0.5                    # weighted yield an arrangement must promise before the game is asked: a young
                                     # city's one tile is worth asking for (at 1.5 b131's Rome, at size 2 on a fish and a
                                     # bare grassland, never traded the grassland for plains: a shield a turn for its
                                     # settler instead of two, twenty-seven turns of it)


def build_shield_worth(value: float, remaining: int, rate: int, discount: float) -> float:
    """What one more shield a turn is worth, a turn, while the city builds something worth `value` once done (shield
    equivalents) with `remaining` shields to go at `rate` a turn: the build had sooner - remaining/(rate+1) turns
    instead of remaining/rate - its worth brought forward, spread over the turns it then takes. b131's Rome, at two
    citizens on its first Settlers, weighed a shield at 2 and a food at 2.5, worked bare grassland over plains, and
    made a shield a turn for thirty turns: the city its settler would found, worth some 380, came fifteen turns
    later for it."""
    if value <= 0.0 or remaining <= 0:
        return 0.0
    rate = max(1, rate)
    now, sooner = remaining / rate, remaining / (rate + 1)
    return float(value * (discount ** sooner - discount ** now) / max(1.0, sooner))


def tile_yield(t: CityTile, government: Government | None = None, harbour: bool = False) -> Yield:
    """The tile's yield as the Civilopedia gives it for its terrain and the improvements on it, under the government -
    and with the city's `harbour`, a food more on the ocean."""
    return _land_yield(t.terrain, t.river, t.improvements, t.special, t.is_center, government, harbour)


def map_yield(t: MapTile, government: Government | None = None, harbour: bool = False) -> Yield:
    """`tile_yield` of a tile nobody's city stands on, read off the map."""
    return _land_yield(t.terrain, t.river, t.improvements, t.special, False, government, harbour)


def _land_yield(terrain: Terrain | None, river: bool, improvements: frozenset[Improvement], special: int, center: bool,
                government: Government | None, harbour: bool) -> Yield:
    if terrain is None:
        return Yield(0, 0, 0)
    y = civilopedia.tile_yield(terrain, river, improvements, city_center=center, special=special)
    if harbour and terrain is Terrain.OCEAN:
        y = replace(y, food=y.food + HARBOUR_FOOD)
    return civilopedia.govern(y, government)


@dataclass(frozen=True)
class LandSeen:
    """The land a city's citizens were arranged on: what each tile they could have worked gave (their own among them),
    under which government, and how it was weighed."""
    gives: Mapping[Position, Yield]
    government: Government | None
    weights: Weights                 # shields at what they counted for there

    def outdone(self, now: Mapping[Position, Yield], worked: Collection[Yield], government: Government | None) -> bool:
        """Whether a tile of `now`, those nobody works, has come to be worth more than the poorest of the `worked` ones
        since: improved, seen for the first time or let go by another city or a foreign unit - or anything, under
        another government, which changes what every tile gives. A tile that gave as much when the citizens were
        arranged was weighed then."""
        if not worked:
            return False
        poorest = min(self.weights.tile(y) for y in worked)
        return any(self.weights.tile(y) >= poorest + MIN_PROMISE
                   and (government is not self.government or p not in self.gives
                        or self.weights.tile(y) > self.weights.tile(self.gives[p]))
                   for p, y in now.items())


def eaten(city: CityDetail) -> int:
    """The food the city eats a turn: two a citizen, and its settlers' share as the window's totals count it (a hungry
    city's "Food" is what it has, its hunger beside it). Without the settlers' the tiles chosen left a city that keeps
    some hungry, and the game's totals turned the whole arrangement down."""
    citizens, totals = FOOD_PER_CITIZEN * city.size, city.totals
    return citizens if totals.food is None else max(citizens, totals.food - min(0, totals.food_surplus or 0))


def choose_tiles(city: CityDetail, weights: Weights, shield_weight: float,
                 taken: frozenset[TileOffset] = frozenset(), government: Government | None = None,
                 harbour: bool = False) -> frozenset[TileOffset]:
    """The tiles the city's land workers should work: the most valuable under the weights (shields counted with
    `shield_weight`), traded for food until the city is fed with a surplus. `taken` are tiles the game refused
    (worked by a neighbouring city, or an enemy stands there)."""
    workers = len(city.worked_tiles)
    options = [t for t in city.tiles if not t.is_center and t.terrain is not None
               and (t.worked or t.offset not in taken)]
    if workers == 0 or not options:
        return frozenset(t.offset for t in city.worked_tiles)
    yields = {t.offset: tile_yield(t, government, harbour) for t in options}

    def score(o: TileOffset) -> float:
        y = yields[o]
        return y.food * weights.food + y.shields * shield_weight + y.trade * weights.trade

    worked = {t.offset for t in city.worked_tiles}
    ranked = sorted(yields, key=lambda o: (-score(o), o not in worked, o.dx, o.dy))   # ties: the tile worked now
    chosen = ranked[:workers]
    center = next((tile_yield(t, government) for t in city.tiles if t.is_center), Yield(0, 0, 0))
    need = eaten(city) + MIN_SURPLUS

    def food(tiles: list[TileOffset]) -> int:
        return center.food + sum(yields[o].food for o in tiles)

    while food(chosen) < need:
        best: tuple[float, TileOffset, TileOffset] | None = None
        for out in chosen:
            for into in ranked:
                if into in chosen:
                    continue
                gain = yields[into].food - yields[out].food
                if gain <= 0:
                    continue
                cost = (score(out) - score(into)) / gain           # value lost per food gained
                if best is None or cost < best[0]:
                    best = (cost, out, into)
        if best is None:
            break                                    # no tile gives more food: the best we can do
        chosen = [best[2] if o == best[1] else o for o in chosen]
    return frozenset(chosen)


SETTLER_SOONER = 1.0                 # turns sooner a city of one must have its settler out for its citizen to move


def settler_turns(surplus: float, production: float, food_left: float, shields_left: float, second: float) -> float:
    """Turns until a city of one citizen has its settler out: the box filled to the second citizen at `surplus`
    (`food_left` to go; never with none), the shields made meanwhile at `production`, and the rest of `shields_left`
    at `production + second` once the second citizen works. A settler needs both, so the slower of the two sets the
    time: b722's Rome, size 1 on plains, hills and ocean, worked an ocean tile (1/0/2) rather than plains (1/1/0) -
    the food the same, +1 either way, a shield a turn less - for a settler every thirty turns instead of twenty."""
    if surplus <= 0:
        return math.inf
    grow = max(0.0, food_left) / surplus
    rest = max(0.0, shields_left - max(0.0, production) * grow)
    return grow + rest / max(1.0, production + second)


def settler_second(city: CityDetail, taken: frozenset[TileOffset] = frozenset(),
                   government: Government | None = None) -> int:
    """The shields the second citizen of a city of one is counted to add once it has grown: the most a free tile
    yields (`settler_turns`)."""
    return max((tile_yield(t, government).shields for t in city.tiles
                if not t.is_center and t.terrain is not None and (t.worked or t.offset not in taken)), default=0)


def settler_tiles(city: CityDetail, food_left: float, shields_left: float, taken: frozenset[TileOffset] = frozenset(),
                  government: Government | None = None) -> frozenset[TileOffset] | None:
    """Where the one citizen of a city building a settler works: the tile that has the settler out soonest
    (`settler_turns`), of tiles alike the one with the most trade. A tile's surplus and shields are the game's totals
    moved by its yield's difference from the tile worked now - the totals carry the units' upkeep and the special
    resources. The tile worked now unless another is SETTLER_SOONER turns sooner; None where the city is not one land
    worker or its totals are not shown (the weighed choice, `choose_tiles`, then)."""
    worked, totals = city.worked_tiles, city.totals
    if city.size != 1 or len(worked) != 1 or totals.food_surplus is None or totals.production is None:
        return None
    here = worked[0]
    options = [t for t in city.tiles if not t.is_center and t.terrain is not None and (t.worked or t.offset not in taken)]
    yields = {t.offset: tile_yield(t, government) for t in options}
    now = yields.get(here.offset) or tile_yield(here, government)
    second = settler_second(city, taken, government)
    surplus, production = totals.food_surplus, totals.production

    def turns(o: TileOffset) -> float:
        y = yields[o]
        return settler_turns(surplus + y.food - now.food, production + y.shields - now.shields, food_left,
                             shields_left, second)
    if not yields:
        return frozenset({here.offset})
    current = settler_turns(surplus, production, food_left, shields_left, second)
    best = min(yields, key=lambda o: (turns(o), -yields[o].trade, -yields[o].food, o != here.offset, o.dx, o.dy))
    if math.isinf(turns(best)) or turns(best) > current - SETTLER_SOONER:
        return frozenset({here.offset})
    return frozenset({best})


def growth_worth(size: int, citizen_yield: float, capped: bool, citizen: float = 0.0) -> float:
    """What a food of surplus is worth, in shields: a share of the citizen the box fills to, worth `citizen_yield` a
    turn for `GROWTH_HORIZON` turns - much in a small city, whose box is small, little in a big one; nothing where
    the city cannot grow (an aqueduct or a sewer missing). Weighed at a fixed weight, food lost to shields and trade
    tile by tile, and the realms' cities stood at two and three citizens for three hundred turns: a small city yields
    too little of everything.
    `citizen` (0: not counted): what that citizen is worth where the citizen a worker or a settler
    takes is priced (value.citizen_worth: its yield until the city stands at its gate, on the land's discount) - the
    food is its share of the box where that is more. At the horizon's price alone a city of two weighed a food at
    2.5 against a unit's shield at 2 and worked a forest before grassland, while the citizen a worker would take
    from it was priced at twice that a food: one city in seven stood at size 1-2 with its box at rest."""
    return 0.0 if capped else max(citizen_yield * GROWTH_HORIZON, citizen) / (FOOD_ROW * (size + 1))


def worth_trying(city: CityDetail, target: frozenset[TileOffset], weights: Weights, shield_weight: float,
                 government: Government | None = None, harbour: bool = False) -> bool:
    """Whether the target arrangement promises enough to ask the game (an evaluation opens the city: about a second).
    The Civilopedia's yields miss special resources, so a small promised gain is often none at all."""
    current = frozenset(t.offset for t in city.worked_tiles)
    if target == current:
        return False
    yields = {t.offset: tile_yield(t, government, harbour) for t in city.tiles}

    def total(tiles: frozenset[TileOffset]) -> tuple[float, int]:
        ys = [yields[o] for o in tiles if o in yields]
        return (sum(y.food * weights.food + y.shields * shield_weight + y.trade * weights.trade for y in ys),
                sum(y.food for y in ys))
    (now, food_now), (then, food_then) = total(current), total(target)
    center = next((tile_yield(t, government).food for t in city.tiles if t.is_center), 0)
    hungry = center + food_now < eaten(city) + MIN_SURPLUS
    return (hungry and food_then > food_now) or then - now >= MIN_PROMISE


def moves(current: frozenset[TileOffset], target: frozenset[TileOffset]) -> list[tuple[TileOffset, TileOffset]]:
    """Pairs (from, to) that turn the current arrangement into the target."""
    leaving = sorted(current - target, key=lambda o: (o.dx, o.dy))
    coming = sorted(target - current, key=lambda o: (o.dx, o.dy))
    return list(zip(leaving, coming))


def in_disorder(moods: Moods) -> bool:
    """The game's rule: a city riots when its unhappy citizens outnumber the happy ones (`Moods.in_disorder`)."""
    return moods.in_disorder


def release_order(city: CityDetail, weights: Weights, hungry: bool = False) -> list[TileOffset]:
    """The worked tiles in the order they are given up to make entertainers: the least valuable first, so a city
    in disorder loses as little as it can to end it. An entertainer brings two luxuries, which is what calms it. A
    hungry city gives up the tiles with food last: an entertainer taken off a farm starves it further, the famine
    shrinks it, and the game's own arrangement of the smaller city riots again - under a democracy, the second turn
    of disorder brought the government down (b077 Hannover)."""
    def worth(t: CityTile) -> float:
        y = tile_yield(t)
        return y.food * weights.food + y.shields * weights.shields + y.trade * weights.trade
    return [t.offset for t in sorted(city.worked_tiles,
                                     key=lambda t: (tile_yield(t).food if hungry else 0, worth(t), t.offset.dx, t.offset.dy))]


def feedable_entertainers(city: CityDetail, weights: Weights) -> int:
    """Entertainers the city's food surplus carries: tiles given up in `release_order` (as `calm` gives them up)
    while the surplus stays at zero or above. The peace plan's entertainer for a margin is not made where it would
    starve the city (secure_peace, "left to the luxury rate"), so the plan must not count it: b687 s2 t394 lowered
    the rate 20 → 0 % on 14 entertainers, three of them refused so, and 7 cities rioted at the turn's change."""
    surplus = city.totals.food_surplus or 0
    hungry = surplus < 2 * FOOD_PER_CITIZEN
    by_offset = {t.offset: t for t in city.worked_tiles}
    n = 0
    for offset in release_order(city, weights, hungry):
        tile = by_offset[offset]
        if tile.is_center:
            continue
        surplus -= tile_yield(tile).food
        if surplus < 0:
            break
        n += 1
    return n


def surplus_with_entertainers(city: CityDetail, weights: Weights, n: int) -> int | None:
    """The city's food surplus with `n` more of its workers made entertainers, the tiles given up in `release_order`
    as `calm` gives them up; None where it has fewer than `n` workers to give up (no calm of that many is made)."""
    surplus = city.totals.food_surplus or 0
    by_offset = {t.offset: t for t in city.worked_tiles}
    order = [o for o in release_order(city, weights, surplus < 2 * FOOD_PER_CITIZEN) if not by_offset[o].is_center]
    if len(order) < n:
        return None
    return surplus - sum(tile_yield(by_offset[o]).food for o in order[:n])


def release_order_free(city: CityDetail, weights: Weights) -> list[TileOffset]:
    """The explored tiles nobody works, least valuable first (the reverse of the order they are taken up in)."""
    def worth(t: CityTile) -> float:
        y = tile_yield(t)
        return y.food * weights.food + y.shields * weights.shields + y.trade * weights.trade
    return [t.offset for t in sorted((t for t in city.free_tiles if not t.is_center),
                                     key=lambda t: (worth(t), t.offset.dx, t.offset.dy))]
