"""The government as a cost function: what each government the realm knows would bring it a turn, as the realm stands
- its trade, its shields, its units, its luxuries, its wars - in shield equivalents, and the revolution weighed
against it.

A government is chosen like anything else the Strategist does: by what it is worth now and over the turns ahead,
not by a rule per posture. What changes between them, as the Civilopedia gives it (civilopedia.GOVERNMENT_RULES)
and the game plays it:

- trade: a republic and a democracy add a trade on every tile that makes any (TRADE_BONUS); despotism takes one
  from every yield above two; corruption takes a share by government, growing with the realm under the governments
  whose corruption grows with the distance to the palace (CORRUPTION, CORRUPTION_PER_CITY) - none under Communism
  and next to none under a democracy;
- science: Fundamentalism halves it and caps the rate at half (FUNDAMENTALISM_SCIENCE_RATE); what is not
  science is gold, worth little to a treasury that has more than it can spend (`glut`, GLUT_GOLD), and the
  tithes come with it (each city's Temple, Colosseum and Cathedral as the rules pay them, `civilopedia.tithes`);
- upkeep: each unit beyond a city's free ones costs a shield (as many free as the city's citizens under despotism,
  three under monarchy and Communism, ten under Fundamentalism, none under a republic or a democracy);
- contentment: the luxuries the realm spends to keep the peace are spent for nothing under Fundamentalism, which
  knows no unhappiness, and partly so where martial law keeps citizens content (MARTIAL_SAVE); a republic's
  units in the field make their cities unhappy, one citizen each after a city's first (H136), a democracy's two
  each (WEARINESS), each an entertainer's price;
- war: a senate (a republic's, a democracy's) overrules an attack on a treaty partner - a war of our own
  choosing is lost to it whole - and forces cease-fires on a war under way (SENATE_CEASEFIRE of its worth);
- fragility: a democracy falls after two turns of disorder in a city - the chance of it a turn, times the
  anarchy, and in danger the cities that anarchy may cost (`anarchy_danger`), as a revolution's does: the fall is
  a revolution not chosen.

The realm keeps the government it has unless another is worth more by enough, over HORIZON turns, to pay for the
revolution: ANARCHY_TURNS of next to nothing.

Pure: `values()` and `choose()` from a `Polity` the bot measures.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Iterable, Mapping, TypeVar

from civ2bot.civilopedia import GOVERNMENT_RULES, Yield, free_support, govern
from civ2bot.world import Government
from .value import Weights

TRADE_BONUS = 1.6                    # the trade a republic's or a democracy's tiles make against a monarchy's: a trade more
                                     # on every tile that makes one - a road's or a river's doubled, the ocean's half again
TILE_PRIOR = 10.0                    # H61: the trade (under a monarchy) TRADE_BONUS weighs as in the realm's own ratio
DESPOT_PENALTY = 0.7                 # ... and despotism's, one off every yield above two: the shields (its trade is
                                     # seldom above two a tile - H42 below), and the food of an irrigated grassland or a
                                     # special resource - the growth
# H42: the shares as measured - trade per citizen 12-35 turns either side of 1050 revolutions (b277-b601), both ways
# of each pair so the realm's growth cancels: a republic's TRADE_BONUS against a monarchy holds (1.13 and 1.08 of
# the model forth and back), a democracy kept 0.82 of what the model gave it against a monarchy (0.85 and 1.27) and
# against Communism (0.82 and 1.26) - its corruption a fifth, not 3 % - a Fundamentalism 1.5 times against either
# (1.45 and 1.67 forth, 0.75 back) - its corruption small and not growing with the realm - and despotism took no
# trade off (despotism → monarchy 0.63 of the model over 393 cases: its trade is seldom above two a tile; so the
# despotism's DESPOT_PENALTY is on its shields alone).
# Communism's 0.2 is an effective share, not the rules' corruption: RULES.TXT puts it at palace distance 0 (none),
# but with 0 there the democracy's two fits (against a monarchy and against Communism) cannot both hold - the
# measured trade under Communism behaves as a fifth lost, and is kept as fitted
CORRUPTION = {Government.DESPOTISM: 0.3, Government.MONARCHY: 0.2, Government.COMMUNISM: 0.2,
              Government.FUNDAMENTALISM: 0.05, Government.REPUBLIC: 0.15, Government.DEMOCRACY: 0.2,
              Government.ANARCHY: 0.5}
CORRUPTION_PER_CITY = 0.006          # ... and how it grows with the realm where it grows with the distance to the palace
DISTANT = frozenset({Government.DESPOTISM, Government.MONARCHY, Government.REPUBLIC})
CORRUPTION_MAX = 0.6
FUNDAMENTALISM_SCIENCE_RATE = GOVERNMENT_RULES[Government.FUNDAMENTALISM].science_cap   # the highest science rate
                                     # Fundamentalism allows (the rules')
TITHES = 2.0                         # gold a city a turn Fundamentalism's temples and the like bring, where the
                                     # cities' works are not known (Polity.tithes None)
                                     # (civilopedia.tithes: the rules' figures - b679 s1 netted +303 to +420 a turn
                                     # under Fundamentalism, 33 cities, ~11 a city, while TITHES valued it at 2 a city
                                     # and left it twice)
GLUT_GOLD = 0.3                      # what a gold is worth against a shield to a treasury that has more than it spends
MARTIAL_SAVE = {Government.DESPOTISM: 0.4, Government.MONARCHY: 0.4, Government.COMMUNISM: 0.7,
                Government.ANARCHY: 0.4}   # the share of the peace's luxuries martial law spares
WEARINESS = {g: r.war_weariness for g, r in GOVERNMENT_RULES.items() if r.war_weariness}   # unhappy citizens a unit
                                     # in the field makes (the rules')
ENTERTAINER = 2.5                    # shields a turn an entertainer costs: the tile it gives up
SENATE = frozenset(g for g, r in GOVERNMENT_RULES.items() if r.senate)
SENATE_CEASEFIRE = 0.3               # the share of a war's worth the senate's cease-fires cost a war under way
SENATE_LUXURY_UNDER = {Government.REPUBLIC: 0.10, Government.DEMOCRACY: 0.09}   # the luxury share a senate's guess
                                     # from another government reads low: the guess at the switch against the peace
                                     # rate 8-30 turns under it, republic 0 → 12 % (median +0.10, n 122), democracy
                                     # 20 → 22 % (+0.09, n 141; pass 289) - with the realm's own trade bonus (H61)
LUXURY_UNREAD = {Government.DEMOCRACY: 0.22}   # H210: the luxury share a government's valuation under Fundamentalism
                                     # misses - its cities show no discontent, so the guess reads the luxuries spent
                                     # there (none) and the measure of an earlier time: 16 switches Fundamentalism ->
                                     # Democracy in the bulk (b043-b099) ran 0.39 in their 5-30 turns after against a
                                     # forecast 0.18 (run - forecast median +0.22, 11 above +0.05, none below), and 7 of
                                     # 22 left it within 40 turns (Monarchy -> Democracy: 9 of 50); Communism's ran at
                                     # its forecast (+0.005, n 46), a Republic's is unmeasured (n 2)
ANARCHY_TURNS = 2.0                  # turns of anarchy a revolution costs, the Oedo years taken into account
COLLAPSE_TURNS = 5.0                 # turns of anarchy a Democracy's collapse costs a human seat (a bot's too): the
                                     # second machine's L12, a human seat stood in Anarchy about five turns after
                                     # one city's second turn of disorder (6 of 6 sites) before PICKGOVT - a fall is
                                     # no revolution chosen at a good moment, so no Oedo years shorten it. The calm's
                                     # price (bot.fall_cost) only: the government's choice (`value`'s fall) keeps
                                     # ANARCHY_TURNS, its fall rate measured on the realm as it was calibrated
STATUE_COLLAPSE_TURNS = 1.0          # ... where the realm holds the Statue of Liberty: the fall still comes, but PICKGOVT
                                     # follows in the same processing - at most 1 turn of Anarchy against ~5 (the second
                                     # machine's L14); a city left rioting brings it down again every turn
ANARCHY_KEPT = 0.3                   # what the realm still makes in them: shields, and no trade to speak of
ANARCHY_DANGER = 0.5                 # the share of the realm's worth at risk a revolution in danger costs besides
RACE_SCIENCE = 1.0                   # what the space race at full urgency adds to the worth of science, as a share
SETTLE_TURNS = 20                    # turns a government just taken is kept while its measures settle
SETTLE_DANGER = 0.2                  # ... unless danger presses that far (the cities taken of late, bot.polity's danger)
CHURN = 0.5                          # what each revolution in the last CHURN_TURNS adds to the next one's cost
CHURN_TURNS = 100
HORIZON = 40                         # turns a new government is counted on for when the revolution is weighed
LOSS_RATE_TURNS = 10                 # turns over which the cities taken from us of late make the realm's shrinking rate
LOSS_RATE_MAX = 0.5                  # ... at most this share of the realm a turn
FALL_RATE = 0.1                      # a turn's chance that a democracy falls, per unit of fragility: the measure (the
                                     # cities the peace plan cannot keep calm, the riots of late) is no chance a turn -
                                     # taken as one it charged 0.15 at the median, 0.5 at the worst, where 130
                                     # democracies over 8917 turns fell 16 times, 0.0018 a turn (b397-b540); this is
                                     # still several times what was measured
MEASURED_FALL_RATE = 0.012          # H42: the fall rate as measured - 0.0018 falls a democracy-turn at the median
                                     # fragility 0.15 (16 in 8917, b397-b540); FALL_RATE charged 8 times that, the
                                     # off arm's 1.0 80 times (b595 s2 t332: 349 a turn of a democracy worth -299)
MULTIPLIER_MAX = 4.0                 # the most the buildings multiply a city's science by, as read (Library, University,
                                     # Research Lab, Newton's, SETI)
READ_SHARE = 0.2                     # the share of the trade a column must have had for its multiplier to be read
TAX_MULTIPLIER_MAX = 2.5             # ... and its taxes: Marketplace, Bank and Stock Exchange, half each (the rules). Read
                                     # uncapped, b641's and b605's Fundamentalism had its tithes in the tax column: 4.0,
                                     # every government's gold four times over and the tithes four times again
TREASURY_STEPS = 8                   # points on the treasury's way over HORIZON at which its gold is damped (`treasury_worth`)
IDLE_GOLD = 10.0                     # reserves in the treasury at which a gold is worth half to the government's choice -
                                     # the same damping the rates review puts on an option's gold (broker.IDLE_GOLD): a
                                     # treasury that grows unspent is worth less a coin the more it holds, long before the
                                     # glut (b641: 1557 at t300, 7114 at t400, 15793 at t425, the glut read from t425)
LASTING_TRADE = 0.9                  # what trade and science are worth to a government, whatever the posture of the day
LASTING_SCIENCE = 1.2                # (BUILD_UP's weights): a government is kept for dozens of turns
LASTING_SHIELDS = 1.0                # ... and shields no more than their worth at peace


@dataclass(frozen=True)
class Polity:
    """The realm as the choice of a government sees it this turn."""
    now: Government                  # the government it has
    cities: int
    trade: float                     # the realm's trade a turn, under the government it has
    shields: float                   # its shields a turn, after the upkeep it pays now
    units: int                       # the units that cost upkeep beyond a city's free ones
    luxury: float = 0.0              # the share of the trade the peace takes without martial law (bot.polity: the
                                     # rate it takes now, less what martial law spares under the government there is)
    science: float = 0.6             # the share of the trade that goes to science
    attackers_out: int = 0           # military units in the field (outside our cities and their fortresses, with
                                     # a home): a republic's or a democracy's discontent, the game's rule
    war: float = 0.0                 # what the war we wage or are about to is expected to bring a turn
    breaking: bool = False           # ... against a treaty partner: a senate overrules it
    fragility: float = 0.0           # the chance a turn a city riots twice under a democracy (democracy's fall)
    glut: bool = False               # the treasury holds more than it can spend
    waiting: bool = False            # Fundamentalism is a few advances off: a war waits for it rather than a
                                     # revolution now and another when it comes (b204)
    revolutions: int = 0             # revolutions in the last CHURN_TURNS: a realm whose measures swing that far
                                     # will want another one soon, and the new government is counted on for less
    luxury_seen: Mapping[Government, float] = field(default_factory=dict)
                                     # the luxuries the peace took under each government the realm has had, as
                                     # measured there (bot.luxury_seen): what one government's measure says of
                                     # another's is a guess - b216 took a democracy for 1 % luxuries measured
                                     # under Communism, needed 30 % and went back twenty turns later
    luxury_guess: Mapping[Government, float] = field(default_factory=dict)
                                     # the share of the trade the peace plan would set under each other government,
                                     # the moods read now carried over to its rule (mood.rate_under): the guess
                                     # `luxury_seen_now` blends a measure with, or stands alone for one never held
    luxury_unread: Mapping[Government, float] = field(default_factory=dict)
                                     # H210: the luxury share added to each government's valuation that the moods
                                     # read now cannot show (LUXURY_UNREAD under Fundamentalism; empty off the arm)
    seen_citizens: Mapping[Government, float] = field(default_factory=dict)
                                     # the realm's citizens when each of those was measured (`luxury_seen_now`)
    citizens: int = 0                # the realm's citizens now
    race: float = 0.0                # how pressing the space race is (bot.science_urgency, 0..1): science counts for more
    since_revolution: int = 10 ** 6  # turns since the last revolution: a government just taken settles before it is judged
    worth: tuple[tuple[float, bool], ...] = ()   # each unit with a home: what its task is worth a turn, and whether it
                                     # is a settler (bot.polity) - the units are reckoned one by one (`_unit_costs`)
    settlers: int = 0                # settlers and engineers: each eats from its city, two from Communism on
    idle_guards: int = 0             # guards beyond what the cities need (their second and further, in no danger)
    wanted_units: int = 0            # units the realm's cities ask for besides (the guards missing): upkeep to come
    replacing: int = 0               # ... of them, the guards that replace one a city holds (obsolete, of another
                                     # age, to modernise): the old one is given up, so they add no upkeep
    wanted_worth: tuple[float, ...] = ()   # ... and the further guards the yards weigh against their keep
                                     # (bot.further_guards): what each would be worth a turn
    danger: float = 0.0              # the share of the realm's value at risk (defence.realm_risk)
    fall_rate: float = FALL_RATE     # a turn's chance a democracy falls, per unit of fragility
    trade_bonus: float = TRADE_BONUS # H61: a republic's tiles' trade against a monarchy's (tile_trade_bonus on the arm)
    no_anarchy: bool = False         # the realm's Statue of Liberty: a revolution without anarchy (H42's arm)
    science_made: float = 1.0        # H42: what the buildings make of the trade's science share (Library, University,
                                     # the wonders), as the windows read it: the beakers Fundamentalism halves
    tax_made: float = 1.0            # ... and of its taxes (Marketplace, Bank): the gold it gets in their place
    science_lasts: float = 1.0       # the share of a beaker's worth the turns left give it time for (bot.research_lasts)
    race_open: bool = False          # H42: the space race is still to be run (no bloodlust, no ship of ours on its way):
                                     # a government that halves the science is left again for it - a second anarchy
    idle: float = 0.0                # the treasury in purchase reserves (bot.polity): a gold is worth 1/(1 + idle/IDLE_GOLD)
    tithes: float | None = None      # the gold a turn the realm's Temples, Colosseums and Cathedrals would tithe under
                                     # Fundamentalism (`civilopedia.tithes` summed); None: TITHES a city
    waived: float = 0.0              # the gold a turn the realm's Temples, Colosseums and Cathedrals cost in upkeep, which
                                     # Fundamentalism waives ("require no maintenance", Describe.txt @@Fundamentalism)
    net_income: float | None = None  # the treasury's net gold a turn under the government there is (the tax window); with
                                     # it each government's gold is damped along the treasury it leads to (`treasury_worth`);
                                     # None: at the treasury there is
    reserve: float = 1.0             # the gold of one purchase reserve: `idle`'s unit
    held_view: Mapping[Government, tuple[float, int]] = field(default_factory=dict)
    out_in_guess: int = 0            # H102: the units out whose cities' moods `luxury_guess` reads (their home city's
                                     # window fresh): their discontent is in the guess's peace plan already
    guess_out_cost: Mapping[Government, float] = field(default_factory=dict)
                                     # H102: ... and under each senate what that plan adds for them besides its rate: the
                                     # entertainers, at ENTERTAINER (`units_out_cost`); empty off the arm
    home_cost: Mapping[Government, float] = field(default_factory=dict)
                                     # H109: under each senate the worth a turn of the tasks given up by the units out
                                     # its luxury guess brings home (worth less than their discontent); empty off the arm
    homes: tuple[int, ...] = ()      # H112: the units each city of ours supports (their home), one a city - each city
                                     # keeps its own free support (the city window's "Support"); empty: the free support
                                     # pooled over the realm (off the arm)
    homed: tuple[int, ...] = ()      # H112: for each unit in `worth`, the units its home city supports
    home_sizes: tuple[int, ...] = () # the size of each city of `homes` (despotism's free support is the city's size)
    homed_sizes: tuple[int, ...] = ()  # ... and of each unit's home city, in `homed`'s order
    out_by_city: tuple[int, ...] = ()  # H136: the military units in the field of each city of ours (`attackers_out`'s
                                     # count city by city) - a republic's first in each makes no one unhappy
    out_unguessed: tuple[int, ...] = ()  # H136: ... those of the cities whose moods `luxury_guess` does not read
    first_out_free: bool = False     # H136: a republic's first unit in the field of a city is reckoned free of discontent
    loss_rate: float = 0.0           # the share of the realm's cities taken from us a turn of late (bot.polity; famines
                                     # left out): the turns of a new government count for the realm left to enjoy them
                                     # each government the realm had before, with what was read under it of the
                                     # government there is now (`relative`, the one now over it, smoothed as read) and
                                     # the turns since: a revolution back is weighed by both readings (`gain`)


def lasting(w: Weights) -> Weights:
    """The weights a government is valued under. A posture lasts while the danger or the war does and its weights fit
    that: trade at 0.6, shields at 1.3-1.4. Valued under them a realm in "expand", "defend" or "conquer" kept its
    monarchy: at turn 300 46 of 55 Prince seats and 43 of 50 King, trade 267 and 178 against Chieftain's 645, while a
    seat that left it for a democracy made 2.5 times the trade a citizen and twice the advances a turn 35 turns on
    (50 cases against 256 that stayed: 0.95 times, the same advances; such seats were also the ones at peace)."""
    return replace(w, trade=max(w.trade, LASTING_TRADE), science=max(w.science, LASTING_SCIENCE),
                   shields=min(w.shields, LASTING_SHIELDS))


def _corruption(g: Government, cities: int) -> float:
    c = CORRUPTION.get(g, 0.2) + (CORRUPTION_PER_CITY * cities if g in DISTANT else 0.0)
    return min(CORRUPTION_MAX, c)


def _trade_factor(g: Government, cities: int, bonus: float = TRADE_BONUS) -> float:
    made = bonus if GOVERNMENT_RULES[g].trade_bonus else 1.0
    return made * (1.0 - _corruption(g, cities))


def trade_as_under(trade: float, measured_under: Government | None, now: Government | None, cities: int,
                   bonus: float = TRADE_BONUS) -> float:
    """A city's trade, read from its window under one government, as it stands under another: the window's
    figure keeps until the city is looked at again, and a revolution does not open every window. Taken as the new
    government's, a republic's trade credited to the monarchy it had just become made a democracy worth 61 a turn
    against the monarchy's 48 the turn after the revolution (b242, turn 416) - the grass greener on every side."""
    if measured_under is None or now is None or measured_under is now:
        return trade
    return trade * _trade_factor(now, cities, bonus) / max(0.01, _trade_factor(measured_under, cities, bonus))


def tile_trade_bonus(tiles: Iterable[Yield]) -> float:
    """H61: the trade a republic's (or a democracy's) worked tiles make against a monarchy's, as the realm's own tiles
    make it - the raw yields of the tiles its cities work, the centres too, each under both (civilopedia.govern: a
    trade more where there is any) - the same figure from either side of a revolution. Drawn towards TRADE_BONUS by
    TILE_PRIOR trade, so a young realm's few tiles do not swing it. 74 monarchy → republic/democracy revolutions
    (b6xx-b7xx, pass 210) made x2.26 the trade net of growth where TRADE_BONUS's model said x1.83: the bot's tiles
    mostly make one trade (a road, a river), which a republic doubles."""
    under_monarchy = under_republic = 0
    for y in tiles:
        under_monarchy += govern(y, Government.MONARCHY).trade
        under_republic += govern(y, Government.REPUBLIC).trade
    return (under_republic + TILE_PRIOR * TRADE_BONUS) / (under_monarchy + TILE_PRIOR)


def _luxuries(p: Polity) -> float:
    """The luxuries the peace takes a turn without martial law, in trade: the citizens it keeps content, two
    luxuries each, are as many under any government - a share of a despotism's trade is a smaller share of a
    republic's. Taken as the share itself, the 52 % b257's despotism of 25 cities paid on 44 trade was charged on
    the 115 a republic would have made, and the republic was worth 13 a turn against the despotism's 48 (t194)."""
    return p.luxury * p.trade


def by_city(p: Polity) -> bool:
    """H112: whether the units' support is reckoned city by city (each city's own free support) - on the arm, with the
    realm's homes read."""
    return bool(p.homes) and len(p.homed) == len(p.worth)


def free_in(g: Government, p: Polity, k: int | None = None, per_unit: bool = False) -> int:
    """The units a city supports free under the government (`civilopedia.free_support`): city `k` of `homes` (or the
    home city of unit `k` of `homed`, `per_unit`) by its size where it is known; else the realm's average city."""
    sizes = p.homed_sizes if per_unit else p.home_sizes
    if k is not None and k < len(sizes):
        return free_support(g, sizes[k])
    return free_support(g, round(p.citizens / p.cities) if p.cities and p.citizens else GOVERNMENT_RULES[g].free_units)


def wanted_paid(g: Government, p: Polity) -> float:
    """H112: the share of a unit the cities ask for that pays its upkeep under the government: the share of our cities
    whose free support it supports already fills (a new unit there pays), the cities beyond those read counted as having
    room (the sites to be founded)."""
    if GOVERNMENT_RULES[g].free_units == 0 and not GOVERNMENT_RULES[g].free_by_size:
        return 1.0
    return sum(1 for k, n in enumerate(p.homes) if n >= free_in(g, p, k)) / max(1, p.cities, len(p.homes))


def wanted_new(p: Polity) -> int:
    """The units the cities ask for that the realm does not have yet: the wanted less those that replace a unit it
    keeps now (a city asking for Musketeers in place of its Phalanx keeps one unit, not two - h136s3a's 3 -> 25
    units wanted as Musketeers came charged the republic 22 shields a turn more, and it went back to a monarchy)."""
    return max(0, p.wanted_units - p.replacing)


def upkeep(g: Government, p: Polity, wanted: bool = True) -> float:
    """Shields a turn for the units beyond the cities' free ones: those there are, and - `wanted` - those the
    cities ask for (a realm under attack needs more of them, and a government that keeps them free). Under a
    government that pays for every unit the guards beyond what the cities need are not kept: a realm keeps them
    where they cost nothing, and gives them up where they cost a shield each (the allocator's retirement) - counted
    as given up, or a monarchy's second and third Warriors in every city kept the republic out of reach for good
    (b223: 36 units, 40 shields)."""
    units = p.units + (wanted_new(p) if wanted else 0)
    if wanted and GOVERNMENT_RULES[g].free_units == 0 and not GOVERNMENT_RULES[g].free_by_size:
        units -= max(0, p.idle_guards)
    if p.homes:
        # H112: each city pays for the units it supports beyond its own free ones - a city of eight units under a
        # monarchy pays five though its neighbours keep one each (METRICS, b1140-b1187: the support paid under a
        # monarchy 1.7 times the pooled reckoning, and paid in 265 of 523 readings the pooled one read nothing)
        extra = units - p.units                         # the wanted, less a senate's idle guards
        return float(max(0.0, sum(max(0, n - free_in(g, p, k)) for k, n in enumerate(p.homes))
                         + extra * wanted_paid(g, p)))
    return float(max(0, units - free_in(g, p) * p.cities))


def _unit_costs(g: Government, p: Polity, w: Weights) -> float:
    """What the realm's units cost a turn under the government, after the realm has rebalanced them: each costs its
    share of the shields beyond the cities' free support and, a settler, its food - or, where that is more than its
    task is worth, the worth given up, for it is retired then (the allocator weighs every unit so each turn). The
    units the cities ask for besides cost their upkeep - a further guard worth less than its own that worth, for the
    yards do not build it then (`wanted_worth`, broker.guard_offers). Not the units there are priced anew: under a republic
    a monarchy's spare Warriors and a crowd of settlers on the roads are not kept at a shield and two food each, they
    are given up where they bring less (the user, 2026-10-15)."""
    total = 0.0
    for cost, per_turn in _each_unit(g, p, w):
        total += min(cost, max(0.0, per_turn))
    each = (wanted_paid(g, p) if by_city(p) else _paid_share(g, p)) * w.shields
    return total + wanted_new(p) * each - sum(max(0.0, each - per_turn) for per_turn in p.wanted_worth)


def _paid_share(g: Government, p: Polity) -> float:
    """The share of the units beyond the realm's free support, pooled (off H112's per-city reckoning)."""
    units = len(p.worth) + wanted_new(p)
    return 1.0 - min(1.0, free_in(g, p) * p.cities / max(1, units))


def _each_unit(g: Government, p: Polity, w: Weights) -> Iterable[tuple[float, float]]:
    """Each unit of `p.worth`: what keeping it costs a turn under the government (its share of the upkeep beyond the
    free support, a settler's food), and what its task is worth a turn."""
    rules = GOVERNMENT_RULES[g]
    paid = _paid_share(g, p)
    city_wise = by_city(p)
    for k, (per_turn, settler) in enumerate(p.worth):
        # (H112: the share of its home city's units beyond that city's free support)
        share = max(0, p.homed[k] - free_in(g, p, k, True)) / max(1, p.homed[k]) if city_wise else paid
        yield share * w.shields + (rules.settler_food * w.food if settler else 0.0), per_turn


def kept_units(g: Government, p: Polity, w: Weights) -> int:
    """The units the government's upkeep reckoning keeps (`_unit_costs`): those whose task is worth what they cost
    there - a monarchy keeps every unit inside its free support, a senate only those worth a shield and their food.
    Against the units there are it says how far the reckoning has the realm rebalance them (a human player keeps
    about one unit a city under a republic); the GOVERNMENT line's `kept`."""
    return sum(1 for cost, per_turn in _each_unit(g, p, w) if per_turn >= cost)


def _trade_under(g: Government, p: Polity) -> float:
    raw_trade = p.trade / max(0.01, _trade_factor(p.now, p.cities, p.trade_bonus))   # before any government
    return raw_trade * _trade_factor(g, p.cities, p.trade_bonus)


def _rates(g: Government, p: Polity, trade: float) -> tuple[float, float]:
    """The science rate and the tax share of the trade under the government: what the peace's luxuries leave."""
    if g is Government.FUNDAMENTALISM:
        rate = min(p.science, FUNDAMENTALISM_SCIENCE_RATE)
        return rate, 1.0 - rate
    # the share the peace would take there: the peace plan on the cities' moods as that government would leave them
    # (`luxury_guess`, bot.luxury_guesses) - else the luxuries spent now carried over as a share of its trade
    guess = p.luxury_guess[g] if g in p.luxury_guess \
        else min(1.0, _luxuries(p) * (1.0 - MARTIAL_SAVE.get(g, 0.0)) / max(0.01, trade))
    spent = min(1.0, luxury_seen_now(g, p, guess) + p.luxury_unread.get(g, 0.0))
    rate = min(p.science, 1.0 - spent)
    return rate, max(0.0, 1.0 - spent - rate)


SEEN_NEARNESS_POWER = 2               # how fast a government's measured luxuries stop speaking for a realm grown or shrunk
                                     # since (`luxury_seen_now`): the discontented are the citizens beyond each city's
                                     # fixed content, and grow faster than the citizens do


def luxury_seen_now(g: Government, p: Polity, guess: float) -> float:
    """The luxury share the peace takes under the government: as measured there (`luxury_seen`) for a realm of the size
    it was measured on, and for the rest what the luxuries the realm needs now say of it (`guess`) - weighted by how
    near the realm's citizens then are to its citizens now (the smaller over the larger, squared: SEEN_NEARNESS_POWER).
    The citizens the peace must keep content grow faster than the realm (a city's content are fixed, the rest of its
    people are not): b692's
    monarchy took 0-5 % luxuries at 132 citizens (t290), was wanted back at 224 under a democracy taking 56 % (t331-343:
    526 a turn against 469 at that 5 %), and ran 60 % luxuries, no science and 17 cities in disorder from t344.
    The measure bounds the rest on the side the realm moved: a realm grown since needs no smaller share than was
    measured on the smaller one, a realm shrunk no larger - the guess, read under the government in force, knows
    nothing of the other's own discontent. b685 s3 (Prince) t463 under a republic at 10 %: its democracy's 45 %,
    measured on ~200 citizens at t248-284, weighed 0.37 at 327 and blended with the republic's 10 % to 23 %; the
    democracy taken on that (+4 % a turn) ran 40-50 %."""
    if g not in p.luxury_seen:
        return guess
    seen = p.luxury_seen[g]
    then = p.seen_citizens.get(g, 0.0)
    if then <= 0.0 or p.citizens <= 0:
        return seen
    near = (min(then, float(p.citizens)) / max(then, float(p.citizens))) ** SEEN_NEARNESS_POWER
    rest = max(guess, seen) if p.citizens >= then else min(guess, seen)
    return near * seen + (1.0 - near) * rest


def science_share(g: Government, p: Polity) -> float:
    """The science rate the valuation counts under the government (`_rates`): the rate the realm runs now, less what
    the peace's luxuries there take - the GOVERNMENT line's `science_est`, what a revolution's science afterwards is
    read against (the taxes a deficit needs are not taken from it)."""
    return _rates(g, p, _trade_under(g, p))[0]


def luxury_share(g: Government, p: Polity) -> float:
    """The share of the trade the peace's luxuries take under the government, as the valuation reckons it: what a
    revolution's luxury afterwards is read against (f6a9e6d's metric; it was not logged)."""
    trade = _trade_under(g, p)
    science, taxes = _rates(g, p, trade)
    return 0.0 if g is Government.FUNDAMENTALISM else max(0.0, 1.0 - science - taxes)


def gold_made(g: Government, p: Polity) -> float:
    """The gold a turn the government brings in, before the upkeep: the taxes as the buildings make them, and under
    Fundamentalism the tithes (before the buildings: the temples' own) and the calming works' upkeep it waives."""
    trade = _trade_under(g, p)
    taxes = _rates(g, p, trade)[1] * trade * max(1.0, min(TAX_MULTIPLIER_MAX, p.tax_made))
    if g is Government.FUNDAMENTALISM:
        taxes += (TITHES * p.cities if p.tithes is None else p.tithes) + p.waived
    return taxes


def _damping_at(idle: float, glut: bool) -> float:
    if idle < 0.0:
        return 1.0                                       # spent beyond the reserves: every gold counts whole
    damped = 1.0 / (1.0 + idle / IDLE_GOLD)
    return min(damped, GLUT_GOLD) if glut else max(GLUT_GOLD, damped)


def net_forecast(g: Government, p: Polity) -> float | None:
    """The treasury's net gold a turn expected under the government: the net measured now (the tax window) moved by
    what the government makes besides (`gold_made`: the taxes, Fundamentalism's tithes and the upkeep it waives) -
    what `treasury_worth` damps, logged so a revolution's forecast can be read against the net 20 turns after it
    (L3: b927 s1 left Fundamentalism for Communism at +257 a turn and netted -93 to +35). None without a measure."""
    if p.net_income is None:
        return None
    return p.net_income + gold_made(g, p) - gold_made(p.now, p)


def treasury_worth(g: Government, p: Polity) -> float:
    """What the government's gold a turn is worth, in gold at a spent gold's worth: damped along the treasury it leads
    to over HORIZON turns (the treasury it has, plus what it nets a turn - the net measured now, moved by what the
    government makes besides), not at the one there is. Damped where it is, b679 s1's Monarchy (Fundamentalism's
    tithes gone, -67 to -86 a turn) was valued at its 3235 gold's 0.3 a coin, and ran it down to 160 in thirty turns.
    Without a measured net, the gold at the treasury there is (`gold_damping`)."""
    made = gold_made(g, p)
    if p.net_income is None:
        return made * gold_damping(p)
    net = p.net_income + made - gold_made(p.now, p)
    reserve = max(1.0, p.reserve)
    start, end = p.idle, p.idle + HORIZON * net / reserve
    steps = TREASURY_STEPS
    path = sum(_damping_at(start + (end - start) * (i + 0.5) / steps, p.glut) for i in range(steps)) / steps
    return net * path + (made - net) * gold_damping(p)     # the upkeep, the same under any government, where it is


@dataclass(frozen=True)
class Terms:
    """A government's worth a turn taken apart (`terms`): what the realm makes under it and each thing it costs, in
    shield equivalents - the GOVERNMENT line's `terms`, so that what keeps a government out (a senate's upkeep on
    every unit, its war, its discontent) is read from the log rather than guessed."""
    made: float                      # science and gold from the trade
    shields: float                   # the shields before any upkeep
    units: float                     # the units' upkeep and the settlers' food, each kept where worth it
    out: float                       # a senate's discontent over the units in the field, and the tasks given up for it
    senate: float                    # a senate's war: a war of our own on a treaty partner lost, cease-fires forced
    fall: float                      # a democracy's fall
    way_back: float                  # a second anarchy to leave a government that cuts the science in a space race

    @property
    def worth(self) -> float:
        """The worth a turn (`value`): the same sums in the same order."""
        return self.made + self.shields \
            - ((((self.units + self.out) + self.senate) + self.fall) + self.way_back)


def value(g: Government, p: Polity, w: Weights) -> float:
    """What the realm makes a turn under the government, in shield equivalents, less what the government costs it."""
    return terms(g, p, w).worth


def terms(g: Government, p: Polity, w: Weights) -> Terms:
    """`value` taken apart (Terms)."""
    trade = _trade_under(g, p)
    # ... more as the space race presses (RACE_SCIENCE): science is the ship's way, and b229's democracy of 37
    # cities was given up for Fundamentalism at turn 315, its science halved, for a few shields a turn more
    # ... and near the game's end only as far as the advance a beaker goes to has time to yield, as the rates review
    # counts it: of the 20 revolutions in the last 40 turns of 143 seats some six were for science that came too late
    # to pay for the anarchy (b179 s1, b161 s2, b164 s1)
    science = w.trade * w.science * (p.science_lasts + RACE_SCIENCE * p.race)
    # H42: a share of the trade as the realm's buildings make it - the beakers a Fundamentalism halves are those its
    # Libraries and Universities have multiplied (b595 s2 t332, 65 advances: halved at the trade's share alone)
    science *= max(1.0, p.science_made)
    rules = GOVERNMENT_RULES[g]
    rate = _rates(g, p, trade)[0]
    made = trade * rate * rules.science * science + w.trade * w.gold * treasury_worth(g, p)
    raw_shields = p.shields + upkeep(p.now, p, wanted=False)                   # before the upkeep paid now
    shields = raw_shields * (DESPOT_PENALTY if rules.tile_penalty else 1.0) * w.shields
    if p.worth:
        # the units one by one, each kept where it is worth its upkeep and its food under the government (`_unit_costs`)
        units = _unit_costs(g, p, w)
    else:
        units = upkeep(g, p) * w.shields
        # the settlers' food: one a turn under despotism or monarchy, two from Communism on (RULES.TXT, as the city
        # window shows it) - b228's democracy, its sixteen settlers at work on roads, was worth 199 a turn reckoned
        # without it, and given up for its riots and its empty food boxes twenty-four turns later
        units += p.settlers * GOVERNMENT_RULES[g].settler_food * w.food
    out = units_out_cost(g, p) + p.home_cost.get(g, 0.0)
    senate = (p.war if p.breaking and not p.waiting else p.war * SENATE_CEASEFIRE) if g in SENATE else 0.0
    # a fall is a revolution not chosen: its anarchy, and in danger what that anarchy may cost (b553 s1 held its
    # democracy at war at t462-471 against the revolution's danger and fell to a senate scandal at t472)
    fall = p.fragility * p.fall_rate * (ANARCHY_TURNS * (made + shields) + anarchy_danger(p, w)) \
        if g is Government.DEMOCRACY else 0.0
    back = way_back(p, w) if p.race_open and rules.science < 1.0 and g is not p.now else 0.0
    return Terms(made, shields, units, out, senate, fall, back)


def units_out_cost(g: Government, p: Polity) -> float:
    """What a senate's discontent over the units in the field costs a turn besides the luxuries: an entertainer
    (ENTERTAINER) for each citizen a unit out makes unhappy (WEARINESS). H102 (queue item LQ', loop pass 465): the
    luxury guess (`luxury_guess`, bot.luxury_guesses) reads the cities' moods with that discontent in them
    (mood.as_under's `from_units`), so its rate carries the part the peace plan meets with luxuries, and the
    entertainer price on top counted those units twice - under Monarchy the republic's guess rose from a median 10 %
    with 0-6 units out to 20 % at 7-14 and 50 % at 15+ (838 lines, b1030-b1072), each unit charged again at 2.5. With
    `guess_out_cost` the units the guess reads cost what its plan adds for them besides its rate (its entertainers),
    the others an entertainer a citizen as before."""
    weary = WEARINESS.get(g, 0)
    if not weary:
        return 0.0
    free = GOVERNMENT_RULES[g].weariness_free if p.first_out_free else 0
    if free and p.out_by_city:
        # H136: each city's first unit out makes no one unhappy under a republic (the Happy panel; game-internals)
        counted = p.out_by_city if g not in p.guess_out_cost else p.out_unguessed
        charged = sum(max(0, n - free) for n in counted)
        return charged * weary * ENTERTAINER + p.guess_out_cost.get(g, 0.0)
    if g not in p.guess_out_cost:
        return p.attackers_out * weary * ENTERTAINER
    return max(0, p.attackers_out - p.out_in_guess) * weary * ENTERTAINER + p.guess_out_cost[g]


def gold_damping(p: Polity) -> float:
    """What a gold is worth to the government's choice against a gold the realm spends: a treasury that holds more
    than it spends is worth less a coin the more it holds (IDLE_GOLD, as the rates review damps an option's gold), and
    GLUT_GOLD at the glut. Read as the glut alone, b641's Fundamentalism was worth 1309 a turn against a monarchy's 471
    at t300 (1557 gold, 316 a turn in) and 2261 against 997 at t400 (7114 gold, 783 in), its science halved, 39 advances
    at t300 - the glut (150 a city) read only from t425."""
    damped = 1.0 / (1.0 + max(0.0, p.idle) / IDLE_GOLD)
    return min(damped, GLUT_GOLD) if p.glut else max(GLUT_GOLD, damped)


def science_kept(g: Government | None) -> float:
    """The share of the science rate's beakers a government keeps (Fundamentalism half, anarchy none)."""
    return GOVERNMENT_RULES[g].science if g is not None and g in GOVERNMENT_RULES else 1.0


def made_by_buildings(read: float, share_of_trade: float, trade: float | None = None,
                      most: float = MULTIPLIER_MAX) -> float:
    """What the buildings make of a share of the trade (`read`: the beakers or the taxes the windows show, against the
    trade's share that went to them), 1 where too little was read to say - the share under READ_SHARE of the trade
    (`trade` given): each city's column rounds its coin up, so 50 cities at a 1 % tax share read 4.0 under a democracy
    at 49 % luxury (b644 s1 t418, b649 s1) - at most `most` (MULTIPLIER_MAX; the taxes TAX_MULTIPLIER_MAX)."""
    if share_of_trade < 1.0 or read <= 0.0 or (trade is not None and share_of_trade < READ_SHARE * trade):
        return 1.0
    return max(1.0, min(most, read / share_of_trade))


def way_back(p: Polity, w: Weights) -> float:
    """H42: what a government that halves the science (Fundamentalism: "research tends to languish") costs a turn
    while the space race is still to be run: it is left for the race - a second revolution, over the HORIZON it is
    counted on for. b595 s2 at war (t329-332, 33 cities, 65 advances) wanted Fundamentalism at 513-523 a turn against
    Communism's 427-433 for its free upkeep and tithes, with no reckoning of the way back."""
    return revolution_cost(p, w) / HORIZON


def available(known: Iterable[Government], p: Polity) -> set[Government]:
    """The governments the realm can have: those its advances open, despotism always, and the one it holds (not the
    anarchy) - held without its advance known under the Statue of Liberty, which offers every government. The second
    machine's L79 forced a Democracy on a realm that did not know it: `values` left it out, the senate's price
    (bot.senate_price) looked it up and failed, and `choose` found the government held unvalued."""
    return set(known) | {Government.DESPOTISM} | ({p.now} if p.now is not Government.ANARCHY else set())


def values(known: Iterable[Government], p: Polity, w: Weights) -> dict[Government, float]:
    """Every government the realm can have (`available`), with what it is worth a turn."""
    return {g: value(g, p, w) for g in sorted(available(known, p), key=lambda g: g.value)}


A = TypeVar("A")


def gains(opened: Mapping[A, Government], known: Iterable[Government], p: Polity, w: Weights) -> dict[A, float]:
    """What each advance not yet known (`opened`: the advance → the government it opens) would add a turn, as a
    share of what the best government the realm can have now makes - only those that add anything, and not a
    government it can have already."""
    have = available(known, p)
    now = max(values(have, p, w).values())
    out: dict[A, float] = {}
    for advance, g in opened.items():
        if g in have:
            continue
        gain = (value(g, p, w) - now) / max(1.0, abs(now))
        if gain > 0.0:
            out[advance] = gain
    return out


def anarchy_danger(p: Polity, w: Weights) -> float:
    """What anarchy in danger may cost besides its lost production: the cities those turns may cost the realm, no gold
    to buy a guard with and the government's units unsupported (ANARCHY_DANGER of the realm's worth at risk, over
    HORIZON) - whether the anarchy is a revolution's or a democracy's fall."""
    return p.danger * ANARCHY_DANGER * (p.trade * w.trade + p.shields * w.shields) * HORIZON


def revolution_cost(p: Polity, w: Weights, turns: float = ANARCHY_TURNS) -> float:
    """What a revolution costs: ANARCHY_TURNS (`turns`: COLLAPSE_TURNS for a Democracy's fall) in which the realm
    makes ANARCHY_KEPT of what it makes now - and, in danger, the cities those turns may cost it: no gold to buy a
    guard with, the government's units unsupported (ANARCHY_DANGER of the realm's worth at risk; b206 left Fundamentalism for a democracy at turn 399 with the
    Indians taking a city every other turn, and lost Rome three turns later)."""
    if p.no_anarchy and turns == ANARCHY_TURNS:
        return 0.0                                     # the Statue of Liberty: the new government at once
    if p.no_anarchy:
        turns = min(turns, STATUE_COLLAPSE_TURNS)      # ... and after a Democracy's fall the government chosen again
    now = p.trade * w.trade + p.shields * w.shields
    # ... dearer for each revolution of late (CHURN): b211 went monarchy, republic, democracy, republic and monarchy
    # again in 250 turns, each one worth it on the day
    return (turns * (1.0 - ANARCHY_KEPT) * now + anarchy_danger(p, w)) * (1.0 + CHURN * p.revolutions)


VIEW_MEMORY = CHURN_TURNS             # turns over which what a government read of another fades from the choice (`gain`)


def relative(a: float, b: float) -> float:
    """How much more `a` is worth than `b`, as a share of the larger of the two (a worth may be below nothing)."""
    return (a - b) / max(1.0, abs(a), abs(b))


def gain(g: Government, worth: Mapping[Government, float], p: Polity) -> float:
    """What a turn under `g` adds over the government there is: as read now - and, where the realm had `g` before, as
    read then too (`held_view`, fading over VIEW_MEMORY), the two shares averaged. Each government is valued from
    its own windows, its treasury and its units, and the others are guesses from them; where the guess from either
    side favours the other, the realm goes back and forth. b661 s2 (Prince) went republic → Fundamentalism → republic
    nine times from t321 to t553, a revolution every 24-28 turns: Fundamentalism +12 % read under the republic at
    t415 and t491, the republic +13 % and +43 % read under Fundamentalism at t463 and t515 (its gold piling past what it could
    spend there, short under the republic). 43 of 212 seats (b550-b702) went back to a government left within 60
    turns."""
    here = worth[g] - worth[p.now] if p.now in worth else worth[g]
    if g is p.now or p.now not in worth or g not in p.held_view:
        return here
    there, age = p.held_view[g]
    weight = max(0.0, 1.0 - age / VIEW_MEMORY)
    if weight <= 0.0:
        return here
    both = (relative(worth[g], worth[p.now]) - weight * there) / (1.0 + weight)
    return both * max(1.0, abs(worth[g]), abs(worth[p.now]))


def offered(worth: Mapping[Government, float], now: Government) -> tuple[Government, ...]:
    """The governments a realm under `now` chooses from: all of them, but no despotism where another than the one held is
    worth more as read now. Only a government held before has its gain drawn down by what was read under it (`gain`); a
    despotism is hardly ever read against, so it came out above a monarchy worth more than it. No revolution is begun for
    a despotism (bot.consider_revolution), so the realm then changed to nothing: b213 s1 (King), a republic whose war its
    senate forbade, wanted one from t156 at monarchy 245, despotism 193, republic 0, the monarchy's gain drawn to 158."""
    despotism = Government.DESPOTISM
    if now is despotism or despotism not in worth \
            or not any(v > worth[despotism] for g, v in worth.items() if g not in (now, despotism)):
        return tuple(worth)
    return tuple(g for g in worth if g is not despotism)


def choose(known: Iterable[Government], p: Polity, w: Weights,
           aim: Government | None = None) -> tuple[Government, Mapping[Government, float]]:
    """The government to have: the one worth most a turn, where it is worth the revolution over HORIZON turns (fewer
    for a realm being taken city by city, `counted_turns`) and gains more than the readings' noise (SWITCH_MARGIN; no
    margin from a government that is `failing`) - the government the realm has otherwise. `aim`, the change wanted
    on the turns before, is kept while the best is not worth more than it by that margin: L66's forced republics
    wanted Monarchy and Democracy by turns. A realm in anarchy is choosing already: the best, the revolution paid.
    A government taken within SETTLE_TURNS is kept while no danger presses (SETTLE_DANGER): its measures - the
    luxuries its peace takes, the windows read under the last - settle over its first turns, and b241 took a
    democracy at turn 407 and wanted its republic back at 415, b242 a monarchy at 415 and a democracy at 416.
    A despotism is no choice from another government where a third is worth more than it (`offered`)."""
    worth = values(known, p, w)
    if p.now in worth and p.now is not Government.ANARCHY and p.since_revolution < SETTLE_TURNS \
            and p.danger < SETTLE_DANGER:
        return p.now, worth
    # (a tie goes to the government whose cities make the more trade - the science)
    # ... each weighed by what it adds over the government there is, as read from both sides (`gain`)
    held = p.now in worth and p.now is not Government.ANARCHY
    choices = offered(worth, p.now) if held else tuple(worth)
    best = max(choices, key=lambda g: (round(gain(g, worth, p) if held else worth[g], 6),
                                       _trade_factor(g, p.cities, p.trade_bonus), g.value))
    # ... with no margin over it beyond the readings' noise (H42): the turns from turn to turn are the patience's to
    # sit out (a change wanted for `patience` turns), a swing back is the churn's cost (CHURN); a margin of 12 % a turn
    # over HORIZON was a bar above the revolution's cost that no measure asked for (b593's monarchy at t242 against a
    # democracy worth 19 % more a turn) - SWITCH_MARGIN is the noise alone
    # ... nor a change for a gain within the readings' noise (SWITCH_MARGIN), unless the government held is failing
    if aim is not None and aim in choices and aim is not best and aim is not p.now \
            and worth[best] - worth[aim] <= switch_margin(worth[best], worth[aim]):
        best = aim                                         # the change wanted before, while the other is not plainly more
    if p.now in worth and p.now is not best \
            and (gain(best, worth, p) * counted_turns(p, w.turns_left) <= revolution_cost(p, w)
                 or worth[best] < worth[p.now]
                 or (p.now is not Government.ANARCHY and not failing(p)
                     and gain(best, worth, p) <= switch_margin(worth[best], worth[p.now]))):
        return p.now, worth
    return best, worth


SWITCH_MARGIN = 0.06                 # the share of the larger worth a change of government must gain a turn (`choose`):
                                     # the gap between the two governments on top moves 0.7 % of the worth from one
                                     # turn to the next at the median, 2.6 % at p75 and 6.8 % at p90 (572 line pairs on
                                     # consecutive turns, b041-b067) - L66 (40 cities, t320-323) flipped between Monarchy
                                     # and Democracy by 1-15 of ~300 a line, all three forced republics revolted at t324
                                     # and the one into Democracy lost 8 cities to war weariness at 47 % luxury
FAILING_FRAGILITY = 0.3              # a democracy's fragility (two riots' fall a turn) at which it is failing: twice the
                                     # median measured (H42: 0.15)


def switch_margin(a: float, b: float) -> float:
    """The gain a turn within the readings' noise between governments worth `a` and `b` (SWITCH_MARGIN)."""
    return SWITCH_MARGIN * max(1.0, abs(a), abs(b))


def failing(p: Polity) -> bool:
    """Whether the government held is failing, so that a change from it needs no margin (`choose`): danger pressing
    (SETTLE_DANGER), cities being taken (`loss_rate`), a senate that overrules the war we wage, or a democracy near its
    fall (FAILING_FRAGILITY) - a margin is for the noise of the readings, not for a government that is losing the realm."""
    return p.danger >= SETTLE_DANGER or p.loss_rate > 0.0 \
        or (p.now in SENATE and p.breaking and p.war > 0.0) \
        or (p.now is Government.DEMOCRACY and p.fragility >= FAILING_FRAGILITY)


def conquest_overruled(p: Polity, w: Weights, delivery: float = 1.0) -> Polity:
    """The polity where, under bloodlust, the campaign the conquest begins at total peace goes against a partner a
    senate holds us to (bot.conquest_mandate): the conquest is the only win and the senate forbids its war, so a turn
    under a senate forecloses a turn of the victory, worth on the realm's scale all the realm makes over the turns left
    - a turn of it, what the realm makes a turn under the government it has (`value`, its war left out). b904's
    Democracy made 2622 a turn more than its Communism and was charged "war 17" for the conquest: it kept the senate,
    and the peace, for 270 turns with every advance known. H209: at the share of it the war has earned by what it
    delivers (`delivery`, campaign.senate_delivery; 1 off the arm)."""
    flow = value(p.now, replace(p, war=0.0, breaking=False), w) * delivery
    return replace(p, war=max(p.war, flow), breaking=True)


def last_resort_delay(stake: float, strike_in: int, deadline: int | None, assault: bool) -> float:
    """What a revolution's anarchy costs a last resort under way: its stake (the realm saved at its odds) times the
    chance the anarchy's turns - no gold to buy attackers with, the yards at ANARCHY_KEPT - push its strike past the
    rival's landing, read as the share of the slack before the landing that ANARCHY_TURNS take; the whole stake
    under an assault (the strike is on: replay2b237's two seats revolted mid-siege). b715 s1 held a democracy at 60 %
    luxury for 38 turns (t441-479) with Fundamentalism worth 1100-1250 a turn more, its strike 5-13 turns off and
    the landing 17-26: the anarchy cost the march a fifth of its stake at most."""
    if stake <= 0.0:
        return 0.0
    if assault:
        return stake
    if deadline is None:
        return stake * min(1.0, ANARCHY_TURNS / max(1.0, float(HORIZON - strike_in)))
    return stake * min(1.0, ANARCHY_TURNS / max(1.0, float(deadline - strike_in)))


def counted_turns(p: Polity, left: float = 1e9) -> float:
    """The turns over HORIZON a new government's gain counts for: each the share of the realm expected still ours by
    then, at the rate cities are being taken from us (`loss_rate`) - HORIZON at peace - and none past the game's end
    (`left`, the weights' turns_left, as `annuity` counts). The revolution's anarchy lands on the realm as it is now.
    b832 (b805 s1's reprise, Prince) lost a city a turn from t503 and took a democracy at t519 with 20 cities for 57 a
    turn more (2280 over HORIZON against a revolution of 1456): at that rate 16.6 turns of the 40 count (944) - its
    anarchy came amid the fall, and it was destroyed at t536. b1223 s1 (King) revolted twice in its last 70 turns
    (t403, t435) on gains counted over HORIZON whatever the calendar left."""
    n = max(0.0, min(float(HORIZON), left))
    r = min(LOSS_RATE_MAX, max(0.0, p.loss_rate))
    if r <= 0.0:
        return n
    return (1.0 - r) * (1.0 - math.pow(1.0 - r, n)) / r


def revolution_net(gain: float, cost: float) -> float:
    """What a revolution is worth over HORIZON turns of the gain, less what it costs (revolution_cost)."""
    return gain * HORIZON - cost


def patience(gain: float, cost: float, turns: int) -> int:
    """H42: the turns a change of government is wanted before the revolution, as a cost: the patience (`turns`) is
    for the swings of the posture, where a government wanted for a few turns is wanted back after - each turn of it a
    turn without the gain. Where the gain over HORIZON pays for the revolution several times over a swing back costs
    little against the turns lost, and the patience is that share of `turns`: b593 knew Democracy at t242, wanted it
    from then at 365-431 a turn against the monarchy's 284-293 (revolution 1115-1650), and revolted at t255."""
    if gain <= 0.0:
        return turns
    return max(1, min(turns, math.ceil(turns * cost / (gain * HORIZON))))


OEDO_PERIOD = 4                      # a revolution is begun only on every fourth turn (strategy.anarchy_ends_next_turn)


def rates_ahead(taxes: int, science: int, luxury: int, share: float, top: int) -> tuple[int, int, int] | None:
    """The rates set on the turn a one-turn revolution begins, so that the new government's first turn opens at the
    luxury its valuation reckons with (`share`, luxury_share): the cities are reckoned under it at the turn's change,
    at the rates left in force. Under the old government's rate the senate's first turns rioted - b017 s5 t220 7
    cities, t252 33, s2 t336 13 (luxury 10 % where the valuation read 30 %), t360 4 - and every one of those turns
    the rates review raised the rate after the riots. The luxury rounded up to a step of ten, at most `top` (the
    government in force's maximum rate); science gives way first, the taxes only where the luxury needs them too.
    None where the rate in force already carries the share."""
    wanted = min(top, int(math.ceil(share * 10 - 1e-9)) * 10)
    if wanted <= luxury:
        return None
    left = 100 - wanted
    keep_taxes = min(taxes, left, top)
    rest = left - keep_taxes
    if rest > top:                      # science above the ceiling: the taxes take what it cannot
        keep_taxes, rest = left - top, top
    return keep_taxes, rest, wanted


def patience_met(waited: int, patience: int) -> bool:
    """Whether a change wanted for `waited` turns has had its patience, asked on a turn a revolution can begin
    (the turn before an "Oedo year", one in OEDO_PERIOD): the next such turn is OEDO_PERIOD on, so the patience is
    counted to the one of the two nearer to it - the turns of gain lost either side of `patience` cost alike, and
    waiting for the later one cost b689 up to three turns more than its patience (pass 132: wanted from t221,
    patience 7, the turn of the revolution t231). On a tie the earlier: the swings the patience is for are as likely
    over by then."""
    return patience - waited <= OEDO_PERIOD // 2


WANT_LAPSE = 5                       # turns the government held must be wanted on end before a change's count begins anew


@dataclass(frozen=True)
class ChangeWanted:
    """Since when a change from the government held has been wanted, for the revolution's patience."""
    held: Government                 # the government the count is for
    wanted: Government               # the one wanted last
    since: int                       # the first turn of the spell in which a change has been wanted
    held_wanted_since: int | None    # the turn since which the government held has been wanted on end, or None


def change_wanted_since(before: ChangeWanted | None, wanted: Government, now: Government,
                        turn: int) -> ChangeWanted:
    """Since when a change from `now` has been wanted: the revolution's patience counts the turns a change has been
    wanted, not the turns of one choice - b559 s1 valued its democracy at -4700 a turn at war from t444 and never
    revolted, the choice swinging communism → fundamentalism → communism and the count beginning again each time,
    until the democracy fell into anarchy at t456. Nor does a want back to `now` for a turn or two end it: b587 s2
    wanted communism or monarchy over its democracy from t395 (786 against 617), the posture's swings brought the
    democracy back between, and it revolted at t439 after it fell back. The count begins anew only once `now` has
    been wanted WANT_LAPSE turns on end - a spell of the posture that wants the government held."""
    if before is None or before.held is not now:
        return ChangeWanted(now, wanted, turn, turn if wanted is now else None)
    if wanted is now:
        back = before.held_wanted_since if before.held_wanted_since is not None else turn
        return ChangeWanted(now, wanted, before.since, back)
    lapsed = before.held_wanted_since is not None and turn - before.held_wanted_since >= WANT_LAPSE
    return ChangeWanted(now, wanted, turn if lapsed else before.since, None)


# --- H236: an early senate held on trial -----------------------------------------------------------------------------
TRIAL_UNTIL = 200                    # the turn a senate taken on trial is held to
TRIAL_LOSSES = 2                     # ... unless this many cities were taken from us within LOSS_RATE_TURNS
TRIAL_SETTLE = 10                    # turns its disorder and its deficit have to settle in before they can end it: the
                                     # peace's luxuries and the units given up take the first ones
TRIAL_FUNDS = 5                      # turns of its deficit the treasury must cover


class TrialEnd(Enum):
    """Why a senate held on trial is held no longer: the choice of a government is the valuation's again."""
    HELD = "held its turns"
    CITIES_TAKEN = "cities taken from us"
    DANGER = "danger presses"
    DISORDER = "its cities cannot be kept calm"
    DEFICIT = "the treasury cannot pay for it"
    FELL = "the government fell"
    LEFT = "another government holds"
    NEVER_BEGUN = "too few turns left to begin it"


@dataclass(frozen=True)
class SenateTrial:
    """A senate taken on trial (H236): when it was first wanted and first held, and how the trial ended."""
    opened: int                      # the turn it was first wanted
    began: int | None = None         # the first turn under the senate
    ended: int | None = None
    end: TrialEnd | None = None

    @property
    def waiting(self) -> bool:
        """Whether the revolution to the senate is still to come."""
        return self.began is None and self.end is None


def trial_opens(p: Polity, war: bool) -> bool:
    """Whether a senate may be taken on trial now: from a government in force with no senate, with no war of ours
    under way (`war`: its cease-fires the senate's to force) nor one it would overrule (under bloodlust the conquest
    is one), and with neither danger nor cities being taken (`failing`)."""
    return p.now is not Government.ANARCHY and p.now not in SENATE and not war and not p.breaking and not failing(p)


def trial_over(p: Polity, held: int, turn: int) -> TrialEnd | None:
    """What ends a trial `held` turns into it at `turn`, or None: its turns done; a war forced on us that takes our
    cities or puts the realm in danger; and, once it has had TRIAL_SETTLE turns, cities in disorder the peace plan
    cannot calm (FAILING_FRAGILITY, under a republic as under a democracy) or a deficit the treasury does not cover."""
    if turn >= TRIAL_UNTIL:
        return TrialEnd.HELD
    if p.loss_rate * LOSS_RATE_TURNS * p.cities > TRIAL_LOSSES - 0.5:
        return TrialEnd.CITIES_TAKEN
    if p.danger >= SETTLE_DANGER:
        return TrialEnd.DANGER
    if held < TRIAL_SETTLE:
        return None
    if p.fragility >= FAILING_FRAGILITY:
        return TrialEnd.DISORDER
    if p.net_income is not None and p.net_income < 0.0 and p.idle * p.reserve + TRIAL_FUNDS * p.net_income < 0.0:
        return TrialEnd.DEFICIT
    return None


def senate_trial(trial: SenateTrial | None, p: Polity, turn: int, chosen: Government,
                 worth: Mapping[Government, float], revolting: bool,
                 war: bool = False) -> tuple[SenateTrial | None, Government]:
    """H236: the government to have with a senate on trial, and the trial as it stands after `turn`'s look (the same
    look twice gives the same answer). `chosen` is the valuation's own choice (`choose`), kept wherever it is a senate
    - the better of the two is still its to find - and again as soon as the trial is over: leaving the senate is then
    weighed against its revolution as ever, not forced. `revolting`: the anarchy there is, is a revolution of ours;
    `war`: a war of ours is under way. One trial a game, begun while SETTLE_TURNS or more of its turns are left (what
    a new government needs to settle); a seat that took its senate by itself has none."""
    if trial is not None and trial.end is not None:
        return trial, chosen
    senates = [g for g in worth if g in SENATE]
    if not senates:
        return trial, chosen
    wanted = chosen if chosen in SENATE else max(senates, key=lambda g: (worth[g], g.value))
    if p.now is Government.ANARCHY:
        if trial is None:
            return None, chosen
        if trial.began is not None and not revolting:
            return replace(trial, ended=turn, end=TrialEnd.FELL), chosen
        return trial, wanted
    if p.now in SENATE:
        if trial is None:
            return None, chosen
        if trial.began is None:
            trial = replace(trial, began=turn)
        assert trial.began is not None
        over = trial_over(p, turn - trial.began, turn)
        if over is not None:
            return replace(trial, ended=turn, end=over), chosen
        return trial, chosen if chosen in SENATE else p.now
    if trial is not None and trial.began is not None:
        return replace(trial, ended=turn, end=TrialEnd.LEFT), chosen
    if turn > TRIAL_UNTIL - SETTLE_TURNS:
        return replace(trial, ended=turn, end=TrialEnd.NEVER_BEGUN) if trial is not None else None, chosen
    if not trial_opens(p, war):
        return trial, chosen
    return trial or SenateTrial(turn), wanted
