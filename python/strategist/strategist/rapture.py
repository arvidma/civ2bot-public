"""Celebrations that grow the cities: "We Love the King Day" under a republic or a democracy.

A celebrating city (size three or more, half its citizens happy and none unhappy) grows by one every turn under a
republic or a democracy while it has food to spare - size three to eight in six turns, where a granary and a
harbour take thirty. The guides call it the main growth engine of the middle game, and the price is the luxury
rate: 40-60 % for a few turns, science and taxes halved meanwhile. The realm celebrates in bursts: the rate goes up
when enough cities stand to grow, the game's own word on who celebrates (the WELOVEKING notices) says whether the
rate is enough, and it comes down when the cities have reached the size they cannot pass without an Aqueduct or a
Sewer System they lack, or the burst has run its course. The pure part is here; the bot reads the game and sets the rate.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable, Mapping

from civ2bot import civilopedia
from civ2bot.world import City, Government, Position
from .mood import MARGIN_GROWING, RATE_MAX, RATE_STEP, CityMood
from .strategy import Posture
from .value import Weights, citizen_worth

RAPTURE_LUXURY = 40          # the luxury rate a burst begins at (the guides: "10 tax / 50 science / 40 luxury")
RAPTURE_LUXURY_MORE = 60     # ... and what it is raised to when too few cities celebrate at the first
RAPTURE_LOOK = 2             # turns before the celebrations are judged (the first notices come the turn after)
RAPTURE_SHARE = 0.25         # share of the cities that stood to grow at the start that must have celebrated since,
                             # or the rate is raised, then given up
RAPTURE_TURNS = 10           # turns a burst lasts at most: a city of three is eight by then
RAPTURE_PAUSE = 20           # turns between bursts: the aqueducts and sewers get built, the treasury recovers
RAPTURE_MIN_CITIES = 3       # cities that stand to grow before a burst is worth the realm's luxuries
RAPTURE_TAPER = 2            # turns the luxury rate stays at RAPTURE_TAPER_RATE after a burst: dropped from 60 % to
RAPTURE_TAPER_RATE = 20      # nothing in one turn, a wave of disorder followed, and under a democracy a city in
                             # disorder two turns running brings the government down (b057 Pithom, b059 Bergen)
CELEBRATING_GOVERNMENTS = tuple(g for g, r in civilopedia.GOVERNMENT_RULES.items() if r.rapture_growth)   # the rules'
CELEBRATE_ODDS = 0.6         # the share of the cities that stand to grow that celebrate at the rate, where a city's
                             # mood has not been read lately (b207: 2 of 3)
CARRY_UNKNOWN = 1.3          # citizens a burst grows past the aqueduct's gate in a city whose mood is not known (H185
                             # rev 2; the second machine's L44: 6 cities at 7-8 given an Aqueduct, 60 % luxury, 30
                             # turns: +8 against no Aqueduct, 0-4 a city, the bursts ended at the happiness margin)
CARRY_PER_FOOD = 2.0         # citizens a burst grows past the gate at most for each food of the city's surplus there
                             # (H185 rev 3; the second machine's L48: the burst stops at the food, not the luxury)


@dataclass(frozen=True)
class Rapture:
    """A burst of celebration: when it began (None between bursts), the luxury rate it runs at, and the turn the
    next may begin."""
    since: int | None = None
    rate: int = 0
    pause_until: int = -1
    growing: int = 0             # the cities that stood to grow when the burst began: the celebrations' measure
    taper: int = 0               # turns left of the taper after a burst (the rate then is RAPTURE_TAPER_RATE)

    @property
    def on(self) -> bool:
        return self.since is not None


def gate(city: City, aqueduct_size: int, sewer_size: int) -> int:
    """The size the city cannot pass, read from its size: above the aqueduct's size it has the Aqueduct, at it or
    below it is taken to lack it, and the Sewer System too. (Read from the city's window instead - which works it
    has - the bursts grew fewer citizens for more luxury turns: H129.)"""
    return aqueduct_size if city.size <= aqueduct_size else sewer_size


def grows(city: City, aqueduct_size: int, sewer_size: int) -> bool:
    """Whether a celebration would grow the city: size three or more, and below the size that gates it."""
    return civilopedia.RAPTURE_MIN_SIZE <= city.size < gate(city, aqueduct_size, sewer_size)


def growers(cities: Iterable[City], aqueduct_size: int, sewer_size: int) -> list[City]:
    return [c for c in cities if grows(c, aqueduct_size, sewer_size)]


def reaches(mood: CityMood, rate: int) -> bool:
    """Whether the luxury rate makes the city celebrate: more than half its citizens happy and none unhappy - the
    margin at the rate (happy less unhappy) at least half the city, the new citizens' discontent counted."""
    return bool(mood.margin_at(rate) - MARGIN_GROWING >= civilopedia.happy_to_celebrate(mood.size))


def burst_gain(growers: Iterable[City], aqueduct_size: int, sewer_size: int, w: Weights,
               moods: "Mapping[Position, CityMood] | None" = None, rate: int = RAPTURE_LUXURY) -> float:
    """What the citizens a burst is expected to grow are worth, in shield equivalents: the cities that stand to grow
    (each up to the size that gates it (`gate`), a citizen a turn for the turns a burst runs), each citizen worth what a citizen of that city is
    (value.citizen_worth) - counted where the rate reaches the city (`reaches`, by its mood as last read;
    CELEBRATE_ODDS of the cities whose mood is not known)."""
    gained = 0.0
    for c in growers:
        cap = gate(c, aqueduct_size, sewer_size)
        mood = (moods or {}).get(c.position)
        odds = (1.0 if reaches(mood, rate) else 0.0) if mood is not None else CELEBRATE_ODDS
        grown = min(cap - c.size, RAPTURE_TURNS - RAPTURE_LOOK)
        gained += grown * odds \
            * citizen_worth(c.size, cap, w.discount, left=w.turns_left) * w.discount ** (RAPTURE_TURNS / 2)
    return gained


def past_the_gate(size: int, sewer_size: int, w: Weights, mood: CityMood | None = None,
                  rate: int = RAPTURE_LUXURY, surplus: int | None = None) -> float:
    """What a burst would grow in a city standing at its aqueduct's gate once the Aqueduct stands (H185 rev 2): the
    citizens the city's happiness can still carry while it celebrates (`carried`), up to the Sewer System's gate -
    each at what a citizen of the city is worth (value.citizen_worth) - not yet discounted to the burst. The burst
    ends at the happiness margin, not at the Sewer's gate (the second machine's L44: an Aqueduct bought at the cap
    grew 1.3 citizens a city in 30 turns at 60 % luxury, 0-4 by city, nearly all in the first 4-5 turns; rev 1's
    min(sewer - 8, 8) x 0.6 = 4.8 overstated it 3.5 times) - and at the food the city has to grow on (`surplus`, its
    surplus at the gate: H185 rev 3, `carried`)."""
    if size >= sewer_size or size < civilopedia.RAPTURE_MIN_SIZE:
        return 0.0
    grown = min(float(sewer_size - size), RAPTURE_TURNS - RAPTURE_LOOK, carried(mood, rate, surplus))
    return float(grown * citizen_worth(size, sewer_size, w.discount, left=w.turns_left)
                 * w.discount ** (RAPTURE_TURNS / 2))


def carried(mood: CityMood | None, rate: int = RAPTURE_LUXURY, surplus: int | None = None) -> float:
    """The citizens a celebrating city's happiness can carry past its present size (H185 rev 2): its margin one
    luxury step above the burst's rate (`margin_at`; the rates review raises a burst's rate a step where too few
    celebrate) less the happy citizens celebration needs at its size - each new citizen asks half a happy one
    more and comes no happier itself; none where the margin falls short. CARRY_UNKNOWN where the mood has not been
    read (L44's mean). H185 rev 3: and no more than the food carries - none where the city's food `surplus` at the
    gate is 0 or less, else at most CARRY_PER_FOOD citizens a food (the second machine's L48: luxury raised to 90 %
    doubled the turns celebrating and grew one citizen more; two of six cities celebrated at size 8 with an Aqueduct
    and never grew). `surplus` None: not read, the happiness side alone."""
    if surplus is not None and surplus <= 0:
        return 0.0
    if mood is None:
        happy = CARRY_UNKNOWN
    else:
        happy = float(max(0, mood.margin_at(min(rate + RATE_STEP, RATE_MAX))
                          - civilopedia.happy_to_celebrate(mood.size)))
    return happy if surplus is None else min(happy, CARRY_PER_FOOD * surplus)


def burst_cost(realm_trade: float, w: Weights, rate: int = RAPTURE_LUXURY, paid: int = 0) -> float:
    """What a burst costs: the luxury rate's share of the realm's trade for the turns it runs - beyond `paid`, the rate
    the peace alone takes: the rates review sets the higher of the two (`Strategist.review_rates`), so what
    the peace pays anyway is no cost of the burst. Charged whole, a democracy running 40 % for its peace (b001 s1,
    t167-305, 119 of 139 turns above 0 %, median 40 %) was charged the 40 % again for a burst and began none."""
    return max(0, rate - paid) / 100 * realm_trade * w.trade * RAPTURE_TURNS


def burst_worth(growers: Iterable[City], aqueduct_size: int, sewer_size: int, realm_trade: float, w: Weights,
                moods: "Mapping[Position, CityMood] | None" = None, rate: int = RAPTURE_LUXURY,
                paid: int = 0) -> float:
    """What a burst is expected to bring against what it costs, in shield equivalents: the citizens the cities that
    stand to grow would gain (`burst_gain`) against the luxury rate's share of the realm's trade for those turns
    (`burst_cost`). b207 ran 40 % luxuries a third of the time from
    turn 160 for three cities of sixteen that stood to grow; the campaign's realms ran 40 % and more a third of
    their turns for cities of four trade that the rate gave no face at all. `paid`: the rate the peace alone
    takes - the burst runs at the higher of the two, and costs only what it adds (`burst_cost`)."""
    return burst_gain(growers, aqueduct_size, sewer_size, w, moods, max(rate, paid)) \
        - burst_cost(realm_trade, w, rate, paid)


def next_rapture(r: Rapture, turn: int, government: Government | None, posture: Posture, growing: int,
                 celebrated: int, at_war: bool, gold: int, reserve: int,
                 worth: float | None = None) -> tuple[Rapture, str | None]:
    """The burst's state at this turn, and a word for the log when it changes: begun, raised, or over. `growing`
    is the cities that stand to grow now, `celebrated` those that have celebrated at any time since the burst
    began - a city that celebrated and grew to the size its aqueduct gates has done what the burst is for, and a
    city whose celebration ended has grown meanwhile; both count. `worth`: what a burst is expected to bring
    against its cost (`burst_worth`) - a burst begins only where it is positive; without it, where
    RAPTURE_MIN_CITIES stand to grow."""
    unfit = [why for why, so in (("the government", government not in CELEBRATING_GOVERNMENTS),
                                 (f"the posture ({posture.value})", posture not in (Posture.BUILD_UP, Posture.EXPAND)),
                                 ("a war", at_war),
                                 (f"{growing} cities to grow", growing < RAPTURE_MIN_CITIES and not r.on
                                  and worth is None),
                                 (f"a burst worth {worth or 0.0:.0f}", worth is not None and worth <= 0 and not r.on),
                                 # a burst under way is not ended for a treasury that dips below the reserve the
                                 # turn after it began at it (b058: bursts of a turn or two at 0 % taxes)
                                 (f"{gold} gold against a reserve of {reserve}",
                                  gold < (reserve // 2 if r.on else reserve))) if so]
    fit = not unfit
    if not r.on:
        if r.taper > 0:                # the luxuries come down in steps, not at once
            left = r.taper - 1
            return Rapture(None, RAPTURE_TAPER_RATE if left > 0 else 0, r.pause_until, 0, left), None
        if fit and turn >= r.pause_until:
            return Rapture(turn, RAPTURE_LUXURY, r.pause_until, growing), \
                f"rapture: luxury {RAPTURE_LUXURY} % for {growing} cities that stand to grow"
        return r, None
    assert r.since is not None
    if r.growing == 0:                 # a burst remembered from before the measure: it begins afresh here
        return Rapture(turn, r.rate, r.pause_until, growing), None
    elapsed = turn - r.since
    share = celebrated / r.growing
    over = Rapture(None, RAPTURE_TAPER_RATE, turn + RAPTURE_PAUSE, 0, RAPTURE_TAPER)
    if not fit:
        return over, f"rapture over: {', '.join(unfit)}"
    if elapsed >= RAPTURE_TURNS:
        return over, f"rapture over after {elapsed} turns ({celebrated} of {r.growing} celebrated)"
    look = RAPTURE_LOOK if r.rate < RAPTURE_LUXURY_MORE else RAPTURE_LOOK + 1
    if elapsed >= look and share < RAPTURE_SHARE:
        if r.rate < RAPTURE_LUXURY_MORE:
            return replace(r, rate=RAPTURE_LUXURY_MORE, since=turn), \
                f"rapture: {celebrated} of {r.growing} celebrated at {r.rate} %: luxury {RAPTURE_LUXURY_MORE} %"
        return over, f"rapture over: {celebrated} of {r.growing} celebrated at {r.rate} %"
    return r, None
