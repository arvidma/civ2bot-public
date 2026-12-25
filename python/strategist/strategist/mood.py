"""Contentment as a quantity: how far each city stands from disorder, what a step of it costs, and the cheapest way
to keep the realm at peace - a luxury rate for the whole realm against entertainers city by city - with the turns
ahead in view.

The game's rule is simple: a city riots when its unhappy citizens outnumber the happy ones (an angry one counting
twice), so the city's *margin*, happy minus unhappy, is the one number that matters, and the Happy panel of its
window gives it together with the reasons. Two luxuries move one citizen a step, so a city with much trade answers
strongly to the realm's luxury rate and a poor one hardly at all, while an entertainer is always a step (two
luxuries) at the price of the tile given up. That is the whole trade-off: the rate costs the realm's trade in
proportion and reaches every city, the entertainers cost per city and hit exactly where needed. `plan_peace`
chooses the cheapest of the two for the realm as it stands, with a price on moving the rate so that it does not
swing from one extreme to the other turn by turn; `calming_worth` prices a temple or a colosseum by the steps a
city will be short over the turns ahead, so that a city on the edge builds against its riots before they come and
a contented one does not.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Mapping, Sequence

from civ2bot import civilopedia
from civ2bot.world import Government, Position
from .value import Weights

STEP_LUXURIES = civilopedia.LUXURIES_PER_STEP   # luxuries that move one citizen a step: the game's rule, two a face
MARGIN_AT_PEACE = 0          # happy minus unhappy a city needs to stay out of disorder
MARGIN_UNITS_OUT = 1         # ... one more under a republic or a democracy: the units a city supports move out during
                             # the turn and each one away adds unhappiness at the turn's end (b086 Issus)
MARGIN_GROWING = 1           # ... one more while the city grows a citizen a turn (celebrating): the new one comes unhappy
HORIZON = 20                 # turns the forecast for the builds looks ahead
RATE_STEP = 10               # the tax window's step
RATE_MAX = 60                # the most luxury worth considering
RATE_CHANGE_COST = 0.15      # the cost of moving the rate, as a share of the luxuries the move itself costs: a rate
                             # that swung 40, 0, 40 set off the riots it had just settled (b077, b079, b082, b086)
RIOT_COST = 1.5              # a city in disorder makes nothing at all: its whole output, and more for the harm
TILE_TRADE = 1.0             # the trade a worked tile gives up for an entertainer, where the trade is priced besides
FAMINE_TILES = 4.0           # H77: an entertainer the city's food does not carry, a turn, in its tiles: the tile given up
                             # and the citizen the famine takes (pass 66: one entertainer, the tiles worked stay) over the
                             # turns its food box lasts
FAMINE_MIN_SIZE = 3          # ... never in a city smaller: a calm whose famines reach its size starves it away (b359, b686)


@dataclass(frozen=True)
class CityMood:
    """A city's contentment as its window last showed it, and what moves it."""
    at: Position
    size: int
    workers: int                     # citizens working the land; the rest are specialists, who have no mood
    margin: int                      # happy - unhappy - 2 * angry at the rate in force (the panel's Citizens row)
    luxury_per_point: float          # luxuries a point of the rate gives the city (its trade a hundredth, a Marketplace's half again)
    tile_worth: float                # what the poorest worked tile yields a turn: an entertainer's price
    output: float                    # what the whole city yields a turn: a riot's price
    rate_now: int                    # the luxury rate the margin was read at
    units_out_risk: bool = False     # a republic or a democracy: the units it supports move out
    growing: bool = False            # celebrating, and able to grow a citizen a turn
    turns_to_grow: int | None = None  # by its food surplus, where positive
    unhappy_at_base: bool = False    # the panel's base row has unhappy citizens: the next citizen will be one too
    fragile: int = 0                 # entertainers a famine at the turn's end will undo: the game arranges the
                                     # shrunk city itself, and they are back on the land (b097 Antium)
    from_units: int = 0              # citizens its units in the field make unhappy (a republic's, a democracy's)
    martial: int = 0                 # citizens the units standing in it keep content (martial law)
    held_worth: float = 0.0          # what a turn of a citizen martial law holds is worth set free: the better
                                     # government the realm's luxuries keep it from, shared out (bot.held_worth)
    feedable: int | None = None      # entertainers its food surplus carries (citizens.feedable_entertainers): one
                                     # that would starve the city is not made for a margin (secure_peace)
    reach: int | None = None         # unhappy citizens (angry twice) the panel leaves after its improvements, and its
                                     # specialists, who may come back to work unhappy: the most a further calming work
                                     # settles now; None = not read. The units in the field make
                                     # theirs after the works (b707 s2 t289: Hispalis, three citizens with a Temple and
                                     # a Colosseum, rioting for its Caravel away under a democracy, bought a Cathedral
                                     # for 222 gold - and the democracy fell at the change)
    never_unhappy: bool = False      # read under Fundamentalism ("Under Fundamentalism, no citizen is ever unhappy!",
                                     # PEDIA.TXT): the rate's steps only make content citizens happy, and taken away
                                     # leave them content - the margin never falls below MARGIN_AT_PEACE
    government: Government | None = None   # the government it was read under (None: not known) - `current`
    out_starves: bool = False        # H211: under a democracy, one more of its units in the field leaves it in a
                                     # disorder whose only calm starves it away (calm_empties) or none ends

    @property
    def required(self) -> int:
        return MARGIN_AT_PEACE + (MARGIN_UNITS_OUT if self.units_out_risk else 0) + (MARGIN_GROWING if self.growing else 0)

    def margin_at(self, rate: int) -> int:
        """The margin at another luxury rate, by the rule of two luxuries a step - under Fundamentalism
        (`never_unhappy`) never below MARGIN_AT_PEACE: b707 s1 (King) read its windows at 40 % luxury, the steps'
        happy citizens taken away at 0 % as unhappy ones, and ran 40 → 10 % luxury for 40 turns t300-347 for
        nobody's content ("at 0 %: 34 entertainer(s), 16 short")."""
        now = int(self.luxury_per_point * self.rate_now) // STEP_LUXURIES
        then = int(self.luxury_per_point * rate) // STEP_LUXURIES
        margin = self.margin - self.fragile + then - now
        return max(MARGIN_AT_PEACE, margin) if self.never_unhappy else margin

    def entertainers_at(self, rate: int) -> int:
        """Entertainers to add at the rate for the required margin, each a step, as many as there are workers."""
        return max(0, min(self.free_workers, self.required - self.margin_at(rate)))

    def short_at(self, rate: int) -> int:
        """Steps short of the required margin at the rate even with every worker an entertainer."""
        return max(0, self.required - self.margin_at(rate) - self.free_workers)

    @property
    def starvable(self) -> int:
        """H77: workers beyond `free_workers` that could be made entertainers at a famine's price - none in a city a
        famine is about to shrink already, nor in one so small that its famines would starve it away."""
        if self.fragile or self.size < FAMINE_MIN_SIZE:
            return 0
        return max(0, self.workers - self.free_workers)

    def famine_at(self, rate: int) -> int:
        """H77: the steps short of the required margin at the rate that only entertainers the food does not carry
        would make up."""
        return min(self.short_at(rate), self.starvable)

    @property
    def free_workers(self) -> int:
        """Workers that can be made entertainers and stay so: none in a city a famine is about to shrink, no more
        than its food surplus carries."""
        if self.fragile:
            return 0
        return self.workers if self.feedable is None else min(self.workers, self.feedable)

    def forecast_deficit(self, rate: int, horizon: int = HORIZON) -> int:
        """Steps the city will be short over the horizon at the rate: what it lacks now, and the citizens to come
        who will be unhappy - every one of them where the base row has unhappy citizens already, else those beyond
        what the base keeps content."""
        return max(0, self.required - self.margin_at(rate)) + self.to_come(horizon)

    def to_come(self, horizon: int = HORIZON) -> int:
        """The citizens to come over the horizon who will be unhappy: every one of them where the base row has unhappy
        citizens already, else those beyond what the base keeps content."""
        growth = 0
        if self.turns_to_grow:
            growth = horizon // self.turns_to_grow
        elif self.growing:
            growth = min(horizon, 5)
        return growth if self.unhappy_at_base else max(0, growth - 1)

    def reach_at(self, rate: int, horizon: int = HORIZON) -> int | None:
        """The citizens a further calming work (Temple, Colosseum, Cathedral) can settle over the horizon at the rate, at
        most: those the improvements leave unhappy now and the specialists (`reach`), those the rate's lost steps would
        leave so, and the citizens to come - None where the panel was not read. The unhappiness of the units in the
        field comes after the works, and no work of theirs reaches it (a Police Station does)."""
        if self.reach is None:
            return None
        now = int(self.luxury_per_point * self.rate_now) // STEP_LUXURIES
        then = int(self.luxury_per_point * rate) // STEP_LUXURIES
        return self.reach + max(0, now - then) + self.to_come(horizon)


@dataclass(frozen=True)
class Peace:
    """The cheapest way to keep the realm at peace: the luxury rate, the entertainers to add per city, and what it
    costs a turn in shield equivalents; `unmet` are the cities that stay short even so (their temples' business)."""
    rate: int
    entertainers: Mapping[Position, int] = field(default_factory=dict)
    cost: float = 0.0
    unmet: Mapping[Position, int] = field(default_factory=dict)
    famine: Mapping[Position, int] = field(default_factory=dict)   # H77: of `entertainers`, those the food does not carry
    riots: float = 0.0               # of `cost`, what the cities short even so cost (their output, the unmet penalty)

    @property
    def entertainers_added(self) -> int:
        return sum(self.entertainers.values())


def peace_at(cities: Sequence[CityMood], rate: int, realm_trade: float, weights: Weights, rate_before: int,
             unmet_penalty: float = 0.0, trade_price: float = 0.0, famine: bool = False, fall_once: bool = False) -> Peace:
    """The peace at one luxury rate and what it costs (`plan_peace`'s reckoning for each rate it weighs). With
    `famine` (H77) the steps a city lacks for want of food are entertainers at a famine's price (FAMINE_TILES of its
    tile) rather than its riot: under a democracy a city short so was priced at half the realm's trade a step, and
    h308a held 60 % luxury 60 turns "0 below their margin" (pass 309) - while a riot's calm starves the city all the
    same (H32), and the famine takes an entertainer and leaves the city calm (pass 66). `fall_once` (H234): `unmet_penalty`, the price of
    the government falling, is paid once for a city short even so, not once a step it lacks."""
    luxuries = rate / 100 * realm_trade * (weights.trade + trade_price)
    hungry = {c.at: c.famine_at(rate) for c in cities} if famine else {}
    ents = {c.at: c.entertainers_at(rate) + hungry.get(c.at, 0) for c in cities}
    unmet = {c.at: n for c in cities if (n := c.short_at(rate) - hungry.get(c.at, 0)) > 0}
    riots = sum((c.output + c.luxury_per_point * 100 * trade_price) * RIOT_COST
                + unmet_penalty * (1 if fall_once else unmet[c.at])
                for c in cities if c.at in unmet)
    cost = luxuries \
        + sum((c.tile_worth + TILE_TRADE * trade_price) * c.entertainers_at(rate) for c in cities) \
        + sum((c.tile_worth * FAMINE_TILES + TILE_TRADE * trade_price) * hungry.get(c.at, 0) for c in cities) \
        + riots \
        + abs(rate - rate_before) / 100 * realm_trade * weights.trade * RATE_CHANGE_COST
    return Peace(rate, {at: n for at, n in ents.items() if n}, cost, unmet, {at: n for at, n in hungry.items() if n},
                 riots)


def plan_peace(cities: Sequence[CityMood], realm_trade: float, weights: Weights, rate_before: int,
               floor: int = 0, unmet_penalty: float = 0.0, trade_price: float = 0.0, famine: bool = False,
               fall_once: bool = False) -> Peace:
    """The luxury rate and the entertainers that keep every city at its required margin for the least: the rate's
    cost is the realm's trade it takes, an entertainer's the tile it gives up, a step the rate moves a share of the
    luxuries it costs (hysteresis), and a city short even so its output. `floor` is a rate wanted for other
    reasons (a celebration). `unmet_penalty` is paid for each step a city stays short: a city short even so at
    every rate is nearer its riot at a lower one (b207 lowered 40 % to 20 % with three cities short at either, and
    Nimrud rioted the government down two turns later). `trade_price` is what a unit of trade is worth besides its
    weight (H43: the turns it moves our landing in an open space race) - on the luxuries, on the tile an entertainer
    gives up and on a rioting city's trade alike. `famine`: H77, `fall_once`: H234 (`peace_at`)."""
    best: Peace | None = None
    for rate in range(max(0, floor - floor % RATE_STEP), RATE_MAX + 1, RATE_STEP):
        if rate < floor:
            continue
        peace = peace_at(cities, rate, realm_trade, weights, rate_before, unmet_penalty, trade_price, famine, fall_once)
        if best is None or peace.cost < best.cost - 1e-9:
            best = peace
    return best if best is not None else Peace(floor)


def charged_once(peace: Peace, unmet_penalty: float) -> float:
    """What the peace would cost with `unmet_penalty` paid once for a city short even so, however many steps it lacks:
    a city two steps short riots no more than one a single step short. The log's figure; the plan pays it a step, or so
    too on H234's arm (`peace_at`'s `fall_once`)."""
    return peace.cost - unmet_penalty * sum(n - 1 for n in peace.unmet.values())


def trade_point_worth(beakers_per_trade: float, beaker: float, gold_per_trade: float, coin: float, taxes: int,
                      science: int, top: int) -> float:
    """H73: what a point of the realm's trade taken by the luxury rate is worth in the rates review's own currency -
    the science or the taxes it would be: with the taxes at the government's ceiling it can only be science, with the
    science there only gold, else the better of the two. b839 s1 (King, pass 286) ran taxes 70 % (the monarchy's
    ceiling), science 0 and luxury 30 % "(the peace plan)" t296-t469, no advance in 176 turns: the plan priced its
    luxuries at the trade's weight (0.7) while each of them was a beaker the review read at ~1.3."""
    as_science = beakers_per_trade * beaker
    as_gold = gold_per_trade * coin
    if taxes >= top > science:
        return as_science
    if science >= top > taxes:
        return as_gold
    return max(as_science, as_gold)


def as_under(city: CityMood, martial: int, units_out_risk: bool, trade_ratio: float, from_units: int = 0) -> CityMood:
    """The city's mood as another government would leave it, read off the window under the government there is: at
    no luxury rate (the luxuries it takes in now taken out), without the martial law it has now (`city.martial` back
    unhappy) and the unhappiness its units in the field make now, with the other government's: its martial law
    (`martial`: citizens its units standing there would keep content - never more than leaves the city at peace),
    its units in the field's (`from_units`: a republic's one a unit, a democracy's two - as the measure of a
    government held counts them), its risk of units moving out (a senate's margin), and its trade - the luxuries a
    point of the rate gives - as that government makes it (`trade_ratio`). Not celebrating, no famine pending."""
    base = city.margin_at(0) + city.fragile + city.from_units - city.martial - from_units
    margin = min(base + martial, max(base, 0)) if martial > 0 else base
    return replace(city, margin=margin, luxury_per_point=city.luxury_per_point * trade_ratio, rate_now=0, never_unhappy=False,
                   units_out_risk=units_out_risk, growing=False, fragile=0, from_units=from_units,
                   martial=min(martial, margin - base))


def rate_under(cities: Sequence[CityMood], realm_trade: float, weights: Weights, unmet_penalty: float = 0.0) -> float:
    """The share of the trade the peace plan would set under another government, the cities' moods as it would
    leave them (`as_under`): what a government never held is valued at, on the plan's own reckoning - each city
    reached by the one rate in proportion to its trade, the poorest setting it. Taken as the luxuries the government
    in force spends (its martial law's steps added back at two luxuries each) carried over as a share of the other's
    trade, every first republic and democracy was valued at a few per cent: 73 monarchies into a democracy estimated
    at 2 % (median) ran 23 % 10-25 turns on, outside a celebration; 53 republics 0 % against 20 %; b713 s1 (King)
    took a republic at 12 % and ran 30-43 % (passes 148, 149)."""
    return shares_under(cities, realm_trade, weights, unmet_penalty)[0]


def shares_under(cities: Sequence[CityMood], realm_trade: float, weights: Weights,
                 unmet_penalty: float = 0.0) -> tuple[float, float]:
    """`rate_under`'s share, and beside it (H78) the share the peace costs with the riots it leaves: the cities short
    even at the plan's rate priced as the trade they are worth (`Peace.riots` over the trade at its weight), capped at
    the whole trade. The rate alone read a government under which 30-47 cities stay short at 60 % and at 0 % alike
    as 0 % (h308a's Monarchy at t400; v01a's v5 at t461, which then ran 53-61 % under it, pass 313)."""
    peace = plan_peace(cities, realm_trade, weights, 0, unmet_penalty=unmet_penalty)
    rate = peace.rate / 100
    riots = peace.riots / max(0.01, realm_trade * weights.trade)
    return rate, min(1.0, rate + riots)


def current(moods: Mapping[Position, tuple[int, CityMood]], turn: int, government_turn: int,
            fresh: int, government: Government | None = None) -> dict[Position, tuple[int, CityMood]]:
    """The moods that speak for the realm as it is: read within `fresh` turns and under the government in force
    (since `government_turn`, and where `government` is given and the mood knows its own, under that one). A window
    read under another government counts another rule's unhappiness - b693 s3 ran 50 % then 40 % luxury for ten turns
    after its revolution to Fundamentalism ("NO CITIZEN IS EVER UNHAPPY", PEDIA.TXT), the plan still reading 26
    cities short at 0 % from the democracy's windows at 60 %. The turn alone let through the windows read earlier on
    the change's own turn (on the revolution turn the monarchy's windows spoke for the new government)."""
    return {at: (t, m) for at, (t, m) in moods.items() if turn - t <= fresh and t >= government_turn
            and (government is None or m.government is None or m.government is government)}


def unseen_at_cut(cities: Sequence[Position], seen: Mapping[Position, int], turn: int, fresh: int, rate_now: int,
                  rate_planned: int) -> list[Position]:
    """The cities the peace plan leaves out when it lowers the luxury rate: those whose windows have not been seen
    within `fresh` turns (or never). Their mood is unknown, and the cut reaches them as well - their windows are read
    before the rate comes down (b687 s2 t394: 20 -> 0 % on 37 of 56 cities read, and Nimrud, Verona, Zamua, none of
    them in the plan, rioted at the turn's change). Nothing where the rate does not come down."""
    if rate_planned >= rate_now:
        return []
    return [at for at in cities if at not in seen or turn - seen[at] > fresh]


def work_relief(cities: Sequence[CityMood], at: Position, steps: int, realm_trade: float, weights: Weights,
                rate_before: int, floor: int = 0, unmet_penalty: float = 0.0, trade_price: float = 0.0) -> float:
    """What a work that keeps `steps` citizens of the city at `at` content saves the realm a turn by the peace
    plan's own reckoning: the plan's cost as it stands less its cost with the city's margin raised by the steps -
    the luxury rate the city's shortfall carries for the whole realm, the entertainers it would add, the riot it
    would leave. `calming_worth` prices the steps a city is short *at the rate in force*: a city the rate carries
    reads as content there, and its Temple as worth nothing, while the plan paid half the realm's trade a step for
    it under a democracy (b641 60 %, b605 and b587 50-60 %: "4 short even so" at 0 %)."""
    before = plan_peace(cities, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price).cost
    relieved = [replace(c, margin=c.margin + steps) if c.at == at else c for c in cities]
    after = plan_peace(relieved, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price).cost
    return max(0.0, before - after)


def unit_out_cost(cities: Sequence[CityMood], at: Position, steps: int, realm_trade: float, weights: Weights,
                  rate_before: int, floor: int = 0, unmet_penalty: float = 0.0, trade_price: float = 0.0,
                  home: bool = False) -> float:
    """H213: what a unit of the city at `at` out in the field costs the realm a turn by the peace plan's own reckoning
    (famine counted, as the plan is made): the `steps` citizens it makes unhappy at home (a senate's war weariness)
    lowering the city's margin - the plan's cost so less its cost as it stands; with `home`, for a unit out now, what
    bringing it home saves (the margin raised by the steps). Under a democracy a city the plan leaves short is the
    government's fall (`unmet_penalty`), so the plan carries it with the whole realm's luxury rate: b137 s3 (King, 89
    cities) ran 60 % luxury t399-471 with 3-4 cities short even so, 13 of the 18 disorders read put there by the units
    row (Turin, New Ghent, size 11: content after the improvements, 5-6 unhappy from units away), while the allocator
    charged such a unit an entertainer's tile or its city's output."""
    before = plan_peace(cities, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price, famine=True).cost
    moved = [replace(c, margin=c.margin + (steps if home else -steps)) if c.at == at else c for c in cities]
    after = plan_peace(moved, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price, famine=True).cost
    return max(0.0, before - after) if home else max(0.0, after - before)


def programme_relief(cities: Sequence[CityMood], steps: int, realm_trade: float, weights: Weights, rate_before: int,
                     floor: int = 0, unmet_penalty: float = 0.0, trade_price: float = 0.0) -> tuple[float, frozenset[Position]]:
    """H79: what a programme of calming works saves the realm a turn by the peace plan's own reckoning, a holder's
    share - the holders being the cities short at the floor rate (those that hold the luxury rate up), each given
    `steps` more by its next calming work - and the holders. `work_relief` prices one city's work alone: where 30-47
    cities hold the rate up, one more Temple lets it fall by nothing and reads ~0, though the works in all of them
    would let it fall to the floor (h308a: 60 % luxury over 60 turns, Temple 14, Colosseum 9, Cathedral ~1 built in
    66 cities; pass 313's finding (2)). The saving is shared evenly among the holders."""
    holders = frozenset(c.at for c in cities if c.margin_at(floor) < c.required)
    if not holders:
        return 0.0, holders
    before = plan_peace(cities, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price).cost
    relieved = [replace(c, margin=c.margin + steps) if c.at in holders else c for c in cities]
    after = plan_peace(relieved, realm_trade, weights, rate_before, floor, unmet_penalty, trade_price).cost
    return max(0.0, before - after) / len(holders), holders


def calming_worth(city: CityMood, steps: int, rate: int, horizon: int = HORIZON, works: bool = True) -> float:
    """What a work that keeps `steps` citizens content is worth to the city a turn: the steps it would otherwise
    be short over the horizon, each at the price of an entertainer's tile - nothing for a city content and stable,
    its whole need for one on the edge or growing towards it. A calming work (`works`) settles no more than the
    improvements' row leaves unhappy (`reach_at`)."""
    reach = city.reach_at(rate, horizon) if works else None
    if reach is not None:
        steps = min(steps, reach)
    # ... and the citizens martial law holds content, each a share of the better government a realm that leans on
    # martial law is kept from: under a monarchy a temple calms nobody martial law does not, and was never built -
    # and a republic stayed out of reach for its luxuries (bench early-a: a monarchy from turn 131 to 206)
    held = min(steps, city.martial) * city.held_worth
    short = min(steps, city.forecast_deficit(rate, horizon))
    return short * city.tile_worth + held


FOOD_EATEN = 2               # food each citizen eats: a famine that takes an entertainer takes this much off the deficit


def famines(surplus: int) -> int:
    """The famines a calm that leaves the city `surplus` food a turn short brings: the game's famine takes an
    entertainer and leaves the worked tiles as they are (pass 66's experiment), so each one eats FOOD_EATEN less and
    the deficit closes by that much - none for a city that is fed."""
    return -(surplus // FOOD_EATEN) if surplus < 0 else 0


def calm_empties(size: int, surplus: int) -> bool:
    """Whether a calm at `surplus` food starves the city away: its famines reach its size before the deficit closes
    (b686: Hispalis, three entertainers at -5 food, gone in two turns; Neapolis, one at -1, the same turn)."""
    return surplus < 0 and famines(surplus) >= size


class CalmRemedy(Enum):
    """What answers a disorder that only a calm emptying the city would end."""
    STARVE = "starve"        # the entertainers all the same: the city is lost to the famines
    LUXURY = "luxury"        # a step of the realm's luxury rate, the calm tried again with it
    RIOT = "riot"            # left in disorder: its output - under a democracy, the government's fall
    BUY = "buy"              # the calming work it builds bought, the city left in disorder for the one turn


@dataclass(frozen=True)
class CalmPrices:
    """The prices of the remedies for a calm that empties a city, in the defence model's present value."""
    city: float                      # the city starved away: its whole stake (defence.Standing.at_stake)
    luxury: float | None             # a step of the luxury rate held RIOT_HOLD turns; None where the rate is at its ceiling
    riot: float                      # the disorder left: under a democracy its fall (the revolution's cost), else the
                                     # city's output for the turns it riots
    buy: float | None = None         # the calming work the city builds bought (its price at what a gold is worth) and
                                     # one turn of its output in disorder - "you may need to Buy the building, since no
                                     # production takes place during civil disorder" (TUTORIAL.TXT @DISORDER2); None where
                                     # the city builds none or the treasury above its reserve does not pay for it
    luxury_taken: float = 0.0        # the steps already raised this turn for this city's calm, at a step's price: the
                                     # luxury path costs them and the next together, and they are undone where another
                                     # remedy is taken (b692 t302: Eburacum, 272, took two steps at 147 each, found the
                                     # rate at its ceiling and starved all the same - 294 spent for nothing)

    def cheapest(self) -> CalmRemedy:
        # the city starved away last: on a tie it is the remedy no player takes (b019 s3 Detroit: the city 178
        # against a luxury step 178, starved away two turns on)
        options = [(self.riot, CalmRemedy.RIOT)]
        if self.luxury is not None:
            options.append((self.luxury + self.luxury_taken, CalmRemedy.LUXURY))
        if self.buy is not None:
            options.append((self.buy, CalmRemedy.BUY))
        options.append((self.city, CalmRemedy.STARVE))
        return min(options, key=lambda o: o[0])[1]


def steps_to_peace(city: CityMood, rate: int, top: int) -> int | None:
    """The fewest RATE_STEPs above `rate` (to `top` at most) whose luxuries alone bring the city to MARGIN_AT_PEACE -
    None where no rate to the top does. A city of one at two or three trade takes no luxury from a step: b737 (King,
    t239-256) priced Bergen's starving calm at one step against its disorder, raised the realm's rate for it each
    turn, and found the city in disorder all the same."""
    for k in range(1, (top - rate) // RATE_STEP + 1):
        if city.margin_at(rate + k * RATE_STEP) >= MARGIN_AT_PEACE:
            return k
    return None


def luxury_step_cost(realm_trade: float, weights: Weights, turns: int) -> float:
    """What a step of the luxury rate takes from the realm over `turns`: RATE_STEP of its trade a turn at the
    trade's weight (the peace plan's price of the rate, its moving cost included)."""
    return RATE_STEP / 100 * realm_trade * weights.trade * (turns + RATE_CHANGE_COST)
