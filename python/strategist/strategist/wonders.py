"""What each wonder does, how long it keeps doing it, and what that is worth now.

A wonder is the most expensive thing a city can build and it pays out slowly, so its worth turns on three questions
the rest of the bot never has to ask.

  **What it does.** Every wonder's effect is in the Civilopedia, and every effect can be put in the same currency as
  everything else: content citizens, shields, trade towards science, gold not spent. `effect()` is that table. A
  wonder whose effect the bot cannot price - the Manhattan Project, which hands nuclear weapons to everyone, or the
  United Nations - is priced at little rather than guessed at generously.

  **How long.** Many wonders end with an advance: the Great Library with Electricity, Leonardo's Workshop with the
  Automobile. The game knows which, and says so in the Civilopedia ("Expires with"), so the bot reads it from the
  rules rather than carrying a table of its own. What matters is not the advance but the turns until we are likely
  to have it, which follows from how many advances are still missing on the way to it and how fast we research.
  A wonder that will expire in fifteen turns is worth a fraction of one that will not expire at all.

  **How much bigger the realm will be.** A wonder that gives a content citizen in every city is worth more to a
  realm that is growing than to one that has stopped, and the bot can measure which it is. Growth enters as a
  smaller discount: a benefit that grows at g per turn is worth what a fixed one would be at a discount of
  `gamma * (1 + g)`. One number, measured from the realm's own totals, and the whole forward projection follows.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from civ2bot.civilopedia import tile_yield
from civ2bot.rulebook import Advance, ImprovementKey, ImprovementType
from civ2bot.rulebook import ImprovementKey as W
from civ2bot.world import City, Position
from .belief import Belief
from .knowledge import Knowledge
from .value import Weights, annuity

CONTENT = 0.6                        # a citizen kept content: about a worked tile that would otherwise be lost
ADVANCE = 90.0                       # what one civilization advance is worth in shields
GRANARY = 0.2                        # what a Granary in a city brings, per turn: it grows sooner to the size its land
                                     # feeds, and no larger (a model of 64 realms' own land over a hundred turns: 0.1 to
                                     # 0.3 shields and trade a city)
VETERAN = 0.5                        # a land unit made veteran, per turn
UPGRADE = 0.4                        # a unit kept up to date by Leonardo's Workshop, per turn
SHIP = 1.5                           # a ship made faster or veteran, per turn
INTELLIGENCE = 2.0                   # knowing what the others hold: embassies, a revealed map
UNPRICED = 0.5                       # an effect the bot cannot put in shields: priced low, not guessed at
HORIZON = 80                         # turns to look ahead when a wonder never expires
APOLLO_SHARE = 0.5                   # of the realm's shields a turn, what the Apollo Program is worth with no race on ...
APOLLO_RACE = 1.5                    # ... and what it adds at the race's full urgency: the realm's production to the ship
MAX_GROWTH = 0.03                    # the fastest growth the projection will believe, per turn
CARAVAN_LAG = 6.0                    # H227: turns before the first caravans built for a wonder walk into its city
WONDER_CITIES = 3                    # a wonder is offered to this many of our cities: those best suited to it
#: wonders whose effect is the building city's own trade: they go to the cities with the most of it
TRADE_WONDERS = frozenset({W.COLOSSUS, W.COPERNICUS_OBSERVATORY, W.ISAAC_NEWTONS_COLLEGE})


@dataclass(frozen=True)
class Realm:
    """The few numbers a wonder's worth depends on, measured rather than assumed."""
    cities: int
    trade: float                     # the realm's trade per turn
    shields: float                   # ... and its shields
    land_units: int
    ships: int
    coastal: int                     # cities on the coast
    unhappy_cities: int
    small_upkeep: float              # gold per turn for the buildings Adam Smith's Trading Co. would pay for: those of
                                     # ours that cost a gold, as the trade advisor counts them (bot.read_upkeep)
    science_share: float             # of trade, the part that goes to science
    at_war: bool
    turns_per_advance: float = 20.0  # how fast we research, from the science advisor
    growth: float = 0.0              # how fast the realm's totals have been growing, per turn
    space_urgency: float = 0.0       # how pressing the space race is, 0..1 (bot.space_urgency)
    walls_worth: float = 0.0         # what City Walls would be worth in our cities that have none, summed: each
                                     # city's own (defence.Standing.worth_of_walls, the walls' build reckoning)
    industry: float = 0.0            # the shields of our cities that have a Factory: what a plant's power multiplies
    gold_price: float = 1.0          # shields a gold is worth to the treasury as it is (bot.gold_worth), the price the
                                     # cities' works weigh their upkeep at
    caravans: float = 0.0            # H227: the shields a turn the yards about the building city would send it in
                                     # caravans (bot.caravans_for); 0 off the arm: the city builds the wonder alone


def trade_potential(belief: Belief, city: City) -> float:
    """What the city's tiles can turn over in trade: its own tile and its best tiles for its size (roads, rivers,
    ocean) as the map shows them - the city window's trade, read ahead from the land."""
    here = [tile_yield(t.terrain, t.river, t.improvements, special=t.special).trade
            for p in belief.world.map.city_radius(city.position)
            if p != city.position and (t := belief.tile(p)) is not None]
    own = belief.tile(city.position)
    centre = tile_yield(own.terrain, own.river, own.improvements, city_center=True, special=own.special).trade if own is not None else 0
    return float(centre + sum(sorted(here, reverse=True)[:city.size]))


def suited(wonder: ImprovementType, city: City, belief: Belief, cities: "list[City]",
           caravans: "Mapping[Position, float] | None" = None, cost: float = 300.0) -> bool:
    """Whether the city is among the WONDER_CITIES best placed for the wonder: for one that works on the city's own
    trade, those with the most trade; for any other, those that produce the most, and so finish it soonest. A wonder
    started in whichever city was looked at first (a size-4 city built Copernicus' Observatory) wastes the effect.
    `caravans` (H227): the shields a turn each city could count on from the yards about it - the soonest to have it stand
    are then those where they and the city together build it first, not the best yard on an island of its own."""
    if wonder.key in TRADE_WONDERS:
        rank = sorted(cities, key=lambda c: (-trade_potential(belief, c), c.position))
    elif caravans is not None:
        rank = sorted(cities, key=lambda c: (build_turns(cost, c.shields_per_turn, caravans.get(c.position, 0.0)),
                                             -c.shields_per_turn, -c.size, c.position))
    else:
        rank = sorted(cities, key=lambda c: (-c.shields_per_turn, -c.size, c.position))
    return city.position in {c.position for c in rank[:WONDER_CITIES]}


def build_turns(cost: float, own: float, caravans: float = 0.0) -> float:
    """Turns until a wonder of `cost` stands in a city that makes `own` shields a turn, `caravans` more coming in from
    CARAVAN_LAG turns on."""
    alone = cost / max(1.0, own)
    if caravans <= 0.0 or alone <= CARAVAN_LAG:
        return alone
    return (cost + caravans * CARAVAN_LAG) / (max(1.0, own) + caravans)


def effect(wonder: ImprovementType, city: City, realm: Realm, w: Weights, own_trade: float | None = None,
           size_ahead: float | None = None) -> tuple[float, float]:
    """What the wonder gives per turn, and what it gives once, in shields (the Civilopedia's effects). `own_trade`:
    the building city's trade, where the effect is the city's own (TRADE_WONDERS); the realm's average otherwise."""
    coastal = realm.coastal > 0
    city_trade = own_trade if own_trade is not None else realm.trade / max(1, realm.cities)
    per_advance = ADVANCE * w.science
    table: Mapping[ImprovementKey, tuple[float, float]] = {
        # --- the citizens' mood: the commonest effect, and the one that scales with the realm ------------------
        W.HANGING_GARDENS: (realm.cities * CONTENT * w.food, 0.0),
        W.CURE_FOR_CANCER: (realm.cities * CONTENT * w.food, 0.0),
        W.MICHELANGELOS_CHAPEL: (realm.cities * 3 * CONTENT * w.food, 0.0),
        W.JS_BACHS_CATHEDRAL: (realm.cities * 2 * CONTENT * w.food, 0.0),
        W.ORACLE: (realm.cities * CONTENT * w.food, 0.0),
        W.SHAKESPEARES_THEATRE: (city.size * CONTENT * w.food, 0.0),
        W.WOMENS_SUFFRAGE: (realm.cities * CONTENT * w.food * (1.0 if realm.at_war else 0.2), 0.0),
        # --- what a city yields -------------------------------------------------------------------------------
        # a Granary in every city (PEDIA.TXT): half the food box kept as a city grows, no shield in the city itself
        W.PYRAMIDS: (realm.cities * GRANARY * w.shields, 0.0),
        # a shield on every tile the city works - under H50 the tiles of the city it grows to (`size_ahead`)
        W.KING_RICHARDS_CRUSADE: ((size_ahead if size_ahead is not None else city.size) * w.shields, 0.0),
        W.COLOSSUS: ((own_trade if own_trade is not None else city.size * 0.6) * w.trade if coastal else 0.0, 0.0),
        # a Hydro Plant in every city (PEDIA.TXT): a quarter more where a Factory stands, nothing where none does
        W.HOOVER_DAM: (0.25 * 1.1 * realm.industry * w.shields, 0.0),
        # --- the space race: the Apollo Program opens it to everyone, and a spaceship that lands wins the game; the
        # realm's production can then go into the ship (space.py) - its worth is of the order of the realm's shields
        # (valued as a view of the map only, it was never built by a realm of 75 cities that knew every advance) - and
        # more as the race presses: no ship part can be built before it stands, and the realms waited 100-136 turns
        # from Space Flight to their own Apollo Program while the calendar ran out (b157, b161, b178)
        W.APOLLO_PROGRAM: ((APOLLO_SHARE + APOLLO_RACE * realm.space_urgency) * realm.shields * w.shields, 0.0),
        # --- research -----------------------------------------------------------------------------------------
        W.COPERNICUS_OBSERVATORY: (city_trade * realm.science_share * 0.5 * w.science, 0.0),
        W.ISAAC_NEWTONS_COLLEGE: (city_trade * realm.science_share * 1.0 * w.science, 0.0),
        W.SETI_PROGRAM: (realm.trade * realm.science_share * 0.5 * w.science, 0.0),
        # an advance now and then, from whatever two others already hold: about half our own rate
        W.GREAT_LIBRARY: (0.5 * per_advance / max(1.0, realm.turns_per_advance), 0.0),
        W.DARWINS_VOYAGE: (0.0, 2 * per_advance),
        # --- war ----------------------------------------------------------------------------------------------
        # City Walls in every city: what walls would be worth in each of ours that has none - the same reckoning
        # that prices a City Walls build there (a present value, taken a turn at a time at the discount, so the
        # wonder's span cuts it). A flat 8 shields a turn a city (0.4 at peace) read the Great Wall at 321-744
        # in b1113 t142-148 (h630a/d, h632b) against the Great Library's 72-90, while the same cities built no walls
        W.GREAT_WALL: (realm.walls_worth * (1.0 - w.discount), 0.0),
        W.SUN_TZUS_WAR_ACADEMY: (realm.land_units * VETERAN * w.security, 0.0),
        W.LEONARDOS_WORKSHOP: ((realm.land_units + realm.ships) * UPGRADE * w.security, 0.0),
        W.LIGHTHOUSE: (realm.ships * SHIP, 0.0),
        W.MAGELLANS_EXPEDITION: (realm.ships * SHIP, 0.0),
        # --- the treasury -------------------------------------------------------------------------------------
        # (a coin saved is worth what a work's coin of upkeep costs in the same treasury)
        W.ADAM_SMITHS_TRADING_CO: (realm.small_upkeep * realm.gold_price * w.gold, 0.0),
        # --- what the bot cannot put a price on ---------------------------------------------------------------
        W.MARCO_POLOS_EMBASSY: (INTELLIGENCE, 0.0),
        W.EIFFEL_TOWER: (UNPRICED, 0.0),
        W.STATUE_OF_LIBERTY: (UNPRICED, 0.0),
        W.UNITED_NATIONS: (UNPRICED, 0.0),
        W.MANHATTAN_PROJECT: (UNPRICED, 0.0),   # it arms everyone, not only us
    }
    return table.get(wonder.key, (UNPRICED, 0.0)) if wonder.key is not None else (UNPRICED, 0.0)


def advances_to(advance: Advance, knowledge: Knowledge, known: frozenset[Advance]) -> int:
    """How many advances are still missing before that one can be had, itself included."""
    seen: set[Advance] = set()

    def walk(name: Advance) -> int:
        if name in known or name in seen:
            return 0
        seen.add(name)
        return 1 + sum(walk(p) for p in knowledge.prerequisites.get(name, ()))
    return walk(advance)


def lifetime(wonder: ImprovementType, knowledge: Knowledge, known: frozenset[Advance], turns_per_advance: float) -> int:
    """Turns the wonder will go on working: until the advance that ends it is likely ours, or the full horizon.

    The game says which advance ends it (the Civilopedia's "Expires with"); what the bot works out is when that
    advance is likely to arrive, from how many are still missing on the way and how fast we research."""
    ends = knowledge.expires_with.get(wonder)
    if ends is None:
        return HORIZON
    if ends in known:
        return 0                                            # it would be born obsolete
    missing = advances_to(ends, knowledge, known)
    return min(HORIZON, max(0, round(missing * max(1.0, turns_per_advance))))


def worth(wonder: ImprovementType, city: City, realm: Realm, w: Weights, knowledge: Knowledge, known: frozenset[Advance],
          build_turns: float = 0.0, own_trade: float | None = None, size_ahead: float | None = None) -> float:
    """What the wonder is worth to this city now, in shields.

    Growth enters as a smaller discount: a benefit that grows at g per turn is worth what a fixed one would be at a
    discount of `gamma * (1 + g)`. The projection will not believe more than MAX_GROWTH, which keeps a realm that
    has just doubled from being valued as though it would double again for ever."""
    span = lifetime(wonder, knowledge, known, realm.turns_per_advance)
    if span <= 0:
        return 0.0
    per_turn, once = effect(wonder, city, realm, w, own_trade, size_ahead)
    growing = min(w.discount * (1.0 + max(0.0, min(MAX_GROWTH, realm.growth))), 0.999)
    return float(once * w.discount ** build_turns + annuity(per_turn, growing, start_in=build_turns, horizon=span))
