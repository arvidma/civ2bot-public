"""The last resort: when another people's spaceship is on its way and ours cannot beat it, take their capital.

A launched spaceship wins the game for its people when it lands - unless their capital falls first, which destroys
it. Nothing else the bot might do is worth anything once that ship is flying and our own cannot arrive sooner, so
the answer is all or nothing: every attacker and every coin against one city, with no campaign clock, no turning to
a better target and no treaty held sacred.

A capital across the sea is reached the way a war across the sea is (campaign.py): the force gathers at our port
nearest it and the transports land it - b229's Greeks launched from an island of their own, and a last resort that
knew only the land it stood on gave the game up at once. And the ship is seen coming: a rival's parts are announced
as they are built, so a people with half a ship (`PARTS_TO_FEAR`) is expected to launch (`expected_landing`), and
the odds are weighed with the turns until that landing - fifteen turns from a launch were never enough to raise and
ship a force.

It begins on its odds of destroying the rival's ship - taking the capital before the landing - at `BEGIN_ODDS`
(about a third, the user's guide), under the gate that a rival lands first and our ship is not the favourite; once
begun it stops for nothing but the loss of every chance (no treaty, war cost or third party holds it). It is
deliberately not an expected-value reckoning of score or war: its point is the dynamics it makes and the planning it
calls for. Its worth (`Assessment.worth`: the odds times the realm saved, against the chance of failing times the
war it provokes - bot.provoked_cost, for one blow of its stake, at most the realm - and the cost of trying,
`effort`) and the production the change turns (`begin_cost`, `end_cost`: half the stored shields, the game's rule)
are said in the log, never a brake. The
odds are honest: the attackers that stand within reach of the capital by the costed way over the land (roads,
railroads, terrain: Belief.travel), fought out as they are (their own type, veterancy and damage, strike.py), with
those the treasury buys and the yards build as copies of our best - b382 t393 counted 47 attackers as our best
against Armor and Mech. Inf. behind walls, "odds 100 %", with Riflemen, Cannon and Horsemen standing, broke its
treaty and lost 21 cities while "no force on its way" for forty turns. Once begun the attackers counted are those
the last resort has (its ATTACK assignments): a force that does not go is not counted as going, and the time it
stands idle is paid in the turns left to build and walk in, and in its upkeep (no decay of the odds by rule).
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING

from civ2bot.civilopedia import turns_between, years_after
from civ2bot.rulebook import Domain, ImprovementKey, People, UnitType
from civ2bot.space import Spaceship
from civ2bot.world import City, KnownCity, Position, Town, Unit
from . import approach, campaign, ferry, operation, space, strike
from .belief import Belief
from .campaign import MIN_LANDING, Campaign, Stage
from .garrison import grown
from .knowledge import Role, UnitStats
from .prices import unit_price

if TYPE_CHECKING:
    from .operation import Timing

SWITCH_LOSS = 0.5                    # the share of a city's stored shields lost when its build changes between a unit
                                     # and an improvement or wonder (the game's rule)
FAILED_WAR_BLOWS = 1.0               # blows of its stake the war a failed last resort provokes is counted for: the game
                                     # ends at the landing (war.rounds counts a war's whole length)
VALUE = 100000.0                     # what the campaign is worth to its timing and its errands: the game
BEGIN_ODDS = 0.33                    # the chance of destroying the rival's ship (its capital taken before the landing)
                                     # the last resort is begun at (user 2026-10-26)
STALL_GRACE = operation.STALL_GRACE  # turns past the soonest strike it promised a last resort stands without fading ...
STALL_HALF_LIFE = operation.STALL_HALF_LIFE   # ... then halved every this many turns (operation.stall_fade)
STALLED_HOLD_ODDS = 0.1              # the faded odds a stalled last resort is held at, at least: below them it is dropped
SATURATION_ODDS = 0.99               # the chance its force is sized for: its bid for units, builds and gold stops growing
                                     # there, the realm's other resources free for other campaigns (user 2026-10-26)
FORCE_MARGIN = 2                     # attackers wanted beyond what the city calls for: this attack must not fall short
BUILD_SHARE = 0.5                    # the share of the cities' shields the last resort's force is built with
ANARCHY_INCOME = 0.4                 # D8: the share of the treasury's income an anarchy leaves, and of the yards' shields -
ANARCHY_YARDS = 0.8                  # b148 s1 t412-416: income 81 -> 31, shields 149 -> 119-126 in the anarchy a breach
                                     # of the senate's treaty brought, back to 148 the turn the Republic came in
OEDO_PERIOD = 4                      # a government comes in only on every fourth turn (strategy.anarchy_ends_next_turn)
STAND_REACH = 3                      # tiles from a provisional target within which the force waits on a safe stand
LANDING_REACH = 3                    # tiles from an enemy capital within which a ship sets its force down
SEA_UNKNOWN = 10 ** 6                # sea steps to a port no known water joins to the capital's shore
SHIP_UNREADY = 99                    # turns before a transport is ready where none can be had
LANDING_TURNS = 2                    # turns a force across the sea spends boarding and landing beyond the voyage
FERRIED_OVER = 1.25                  # a target on a foothold's land is reckoned with the home yards' force shipped over
                                     # where that force is this much larger than the foothold's (ferried_better)
# the soonest arrivals a last resort's force is reckoned with: a ship expected 100-470 turns off counted every city's
# purchases and builds over the whole span - b853 s2 t346-348 and b859 s1 t337-347 (1040 "attackers" for 17 wanted)
# stood 3-6 min a turn in operation.decide (20000 arrivals over 467 turns: 150 s a call), interrupted by the watchdog
# each turn; no capital's garrison calls for a tenth of these
MAX_ARRIVALS = 200
PARTS_TO_FEAR = 10                   # parts of a ship seen built, from which a people is expected to launch (where no report is read)
FEARED_PAIRS = 5                     # component pairs a rival's ship is expected to fly with at least: a ten-year ship
PACE_FLOOR = 80.0                    # shields a turn a rival is expected to build at least (a structural a turn)
RUSH_PACE = 250.0                    # shields a turn a strong rival builds its ship at, racing: the soonest it can land
                                     # (h9m: the Indians from one structural to a launched ship of two pairs, 2560
                                     # shields, in ten turns)
ATTACKER_SHIELDS = 30.0              # shields an attacker is reckoned at where none can be bought (intelligence.ATTACKER_COST)
REPORT_EVERY = 3                     # turns between readings of the rivals' spaceship reports
RIVAL_READINGS = 4                   # H47: the expected landings of a rival's ship its band is read over (the last distinct ones)
RIVAL_PACE_WINDOW = 30               # turns a rival's build pace is measured over (its oldest reading within them): the
                                     # AI builds its parts in bursts, and over ten turns h9a's Indians were expected in
                                     # 1989, 1998, 2025 and 2008 at four readings - a last resort ended on the 2025 and
                                     # was wanted again three turns later with its force sent home

#: the capital each people of the standard game founds first: the first name of its list in the game's CITY.TXT,
#: where the Palace stands unless the city has fallen or the Palace was moved - knowledge any player of the game
#: has (by the plural, in lower case: a scenario's people of another name has none)
CAPITALS = {"romans": "Rome", "babylonians": "Babylon", "germans": "Berlin", "egyptians": "Thebes",
            "americans": "Washington", "greeks": "Athens", "indians": "Delhi", "russians": "Moscow",
            "zulus": "Zimbabwe", "french": "Paris", "aztecs": "Tenochtitlan", "chinese": "Beijing",
            "english": "London", "mongols": "Karakorum", "celts": "Cardiff", "japanese": "Kyoto",
            "vikings": "Trondheim", "spanish": "Madrid", "arabs": "Baghdad", "carthaginians": "Carthage",
            "sioux": "Little Bighorn"}


class CapitalBy(Enum):
    """What the capital guess rests on, the surest first."""
    EMBASSY = "named by the embassy"
    PALACE = "a Palace seen inside"
    FIRST_CITY = "their first city"
    LARGEST = "their largest city known"

    @property
    def sure(self) -> bool:
        """Sure enough to march on, not to wait beside (campaign_for's `known`)."""
        return self is not CapitalBy.LARGEST


@dataclass(frozen=True)
class Launch:
    """A spaceship on its way, as the Science Advisor announced it."""
    people: People
    arrival: int                     # the year it lands
    seen_turn: int
    earliest: int | None = None      # expected, not launched: the soonest year it could land (earliest_landing);
                                     # None: the landing announced, sure
    spread: float | None = None      # H47: years either way the expected landing is read to (rival_band); None: a
                                     # point, as the last reading says
    measured: bool = True            # expected at the rival's own pace (readings PACE_MIN turns apart, or a ship whose
                                     # parts make it whole): False, at PACE_FLOOR - an unlaunched ship's landing date
                                     # assumed, which the program's wait does not read (`pace_measured`)


@dataclass(frozen=True)
class Assessment:
    """What an all-out attack on the launching people's capital could do before the ship lands."""
    capital: KnownCity | None
    turns_left: int                  # turns until the ship lands
    reach_turns: int | None          # turns for the force to reach the capital; None: not on a continent of ours
    attackers: float                 # attackers that could be there in time: standing, bought and built
    force: int                       # attackers the city calls for
    odds: float
    saved: float = VALUE             # what averting the race saves: the realm
    war_cost: float = 0.0            # what the war a failed last resort provokes costs (at most the realm)
    effort: float = 0.0              # the cost of trying: shields expected lost in the assault, the force's upkeep
    begin_cost: float = 0.0          # what beginning wastes: production turned from works to attackers (SWITCH_LOSS)
    end_cost: float = 0.0            # what ending wastes: production turned back from attackers to works
    ready: int = 0                   # attackers in the strike the odds are of (its timing's)
    strike_in: int = 0               # turns to that strike
    staging: Position | None = None  # where the force gathers (Force.staging)
    voyage: int = 0                  # overseas: the sailing in the reach (Force.voyage)
    ship_wait: int = 0               # overseas: the wait for a transport in the reach (Force.ship_wait)
    early: int | None = None         # turns before the ship could land at the soonest, where it is only expected
    standing: int = 0                # of the strike's attackers: units of ours ...
    bought: int = 0                  # ... bought by the treasury ...
    built: int = 0                   # ... and built by the yards (operation.Source)
    stalled: int = 0                 # once begun: turns past the soonest strike it has promised, not struck
    attrition: float = 0.0           # the share of the force in the field the target's side kills a turn (Means.attrition)
    stripped: float = 0.0            # once begun: what the cities it leaves bare risk until its strike (stripped_cost)

    @property
    def fade(self) -> float:
        """How far a stalled last resort's estimate is still believed: whole for STALL_GRACE turns past the soonest
        strike it promised, then halved every STALL_HALF_LIFE turns."""
        return operation.stall_fade(self.stalled)

    @property
    def odds_now(self) -> float:
        """The odds as a stall leaves them believed (fade)."""
        return self.odds * self.fade

    @property
    def worth(self) -> float:
        """The last resort's expected value: what it saves at its odds, less the war it provokes where it fails, the
        cost of trying and the cities it leaves bare."""
        p = self.odds_now
        return p * self.saved - (1.0 - p) * min(self.war_cost, self.saved) - self.effort - self.stripped

    @property
    def stake(self) -> float:
        """What the strike is made for once begun: the realm saved at its odds, less what the cities it strips risk
        meanwhile (the user, 2026-11-05: a campaign pays for the garrisons it strips - b587 s1 lost 32 cities in
        t418-443 to a march that stood still). The war a failure leaves is in the worth, said, but holds nothing
        back - a treaty with the target is broken when the strike comes (attack_worth)."""
        return self.odds_now * self.saved - self.stripped

    @property
    def go(self) -> bool:
        """Begun: the odds of destroying the rival's ship - taking its capital before the landing, with the force
        its timing strikes with (the one estimate: berserk.force, berserk.timing) - at BEGIN_ODDS or better. The user
        (2026-10-26): about a third, 2 % too low; the last resort is deliberately not an expected-value reckoning of
        score or war (its point is the dynamics it makes and the planning it calls for), so its worth is said, never
        a brake. The gate before it - a rival lands first, our ship not the favourite - is the caller's."""
        return self.capital is not None and self.odds >= BEGIN_ODDS

    @property
    def held(self) -> bool:
        """Kept once begun while anything is left to win: odds at all, a stake above what the bare cities risk, and -
        stalled past STALL_GRACE - faded odds of STALLED_HOLD_ODDS (the user, 2026-11-05: its odds and value fade
        while it stalls without progress, so that it is dropped or refined)."""
        if self.capital is None or self.odds <= 0.0 or self.stake <= 0.0:
            return False
        return self.stalled <= STALL_GRACE or self.odds_now >= STALLED_HOLD_ODDS

    def __str__(self) -> str:
        where = f"{self.capital.name} {self.capital.position}" if self.capital else "no capital known"
        # the reach's terms across the sea, to tell which one moved: h28a's seat 2 read "reach 11", then 17 a turn
        # later, and the last resort ended at 0 % with 23 attackers counted the turn before
        way = (f" (from {self.staging}: a transport in {self.ship_wait}, sailing {self.voyage}, landing {LANDING_TURNS})"
               if self.voyage or self.ship_wait else "")
        left = f"{self.early}-{self.turns_left}" if self.early is not None and self.early < self.turns_left \
            else f"{self.turns_left}"
        # where the strike's force comes from: what the delivery of bought and built attackers is read against
        made = f": {self.standing} standing, {self.bought} bought, {self.built} built" \
            if self.standing + self.bought + self.built else ""
        return (f"{where}: {left} turns left, reach {self.reach_turns}{way}, {self.attackers:.0f} attackers "
                f"for {self.force} wanted ({self.ready} in the strike in {self.strike_in}{made}), odds {self.odds:.0%}, worth {self.worth:.0f} (saves {self.saved:.0f}, "
                f"a failure's war {self.war_cost:.0f}, effort {self.effort:.0f}, switching {self.begin_cost:.0f}/{self.end_cost:.0f}"
                + (f", stalled {self.stalled} (odds {self.odds_now:.0%})" if self.stalled else "")
                # what thins the force where its war is on or a break comes now: d8l3 t418-419 read 88 % then 0 %
                # with 12 attackers on hand and only the operation's line said "4% of the field lost a turn"
                + (f", {self.attrition:.0%} of the field lost a turn" if self.attrition > 0 else "")
                + (f", bare cities {self.stripped:.0f}" if self.stripped else "") + ")")


def capital_of(belief: Belief, owner: int, named: Town | None,
               not_capitals: "Set[Position]" = frozenset()) -> tuple[KnownCity, CapitalBy] | None:
    """The launching people's capital, and what the guess rests on: the one the intelligence report names (by its
    tile where we know it, else by its name); else the city of theirs where an agent last saw a Palace; else their
    first city (CAPITALS) where they still hold it; else their largest city we know - never one whose fall left
    their ship standing (`not_capitals`). The largest city alone was wrong three times in three (b303, b309, b313)."""
    theirs = [k for k in belief.world.known_cities if k.owner == owner and k.position not in not_capitals]
    if named is not None:
        # the report's city by its tile; one it named without a tile, by the world's lookup of the name (which gives
        # no tile where the name is blank or given twice)
        at = named.position if named.position is not None else belief.world.town_named(named.name).position
        hit = next((k for k in theirs if at is not None and k.position == at), None)
        if hit is not None:
            return hit, CapitalBy.EMBASSY
    seen = [(f.looked_turn, k) for k in theirs if (f := belief.facts.get(k.position)) is not None
            and f.looked_turn is not None and ImprovementKey.PALACE in f.buildings]
    if seen:
        return max(seen, key=lambda s: (s[0], s[1].position))[1], CapitalBy.PALACE
    power = next((p for p in belief.world.powers if p.civ == owner), None)
    first = CAPITALS.get(power.people.plural.lower()) if power is not None else None
    hit = next((k for k in theirs if first is not None and k.name.lower() == first.lower()), None)
    if hit is not None:
        return hit, CapitalBy.FIRST_CITY
    largest = max(theirs, key=lambda k: (k.size_when_seen, k.position), default=None)
    return (largest, CapitalBy.LARGEST) if largest is not None else None


def staging_for(belief: Belief, capital: KnownCity) -> tuple[Position | None, bool]:
    """Where the force gathers, and whether the capital lies across the sea: our city nearest it on its continent,
    else our port nearest it."""
    continent = belief.continent(capital.position)
    overseas = continent is None or continent not in belief.my_continents
    own = [c.position for c in belief.world.cities
           if (belief.is_coastal(c.position) if overseas else belief.continent(c.position) == continent)]
    if not own:
        return None, overseas
    if overseas:
        return _port_nearest(belief, capital, own), overseas
    return min(own, key=lambda p: (belief.distance(p, capital.position), p)), overseas


def _port_nearest(belief: Belief, capital: KnownCity, own: "Sequence[Position]") -> Position:
    """Of the ports `own`, the one nearest the capital by sea: the way round the land, from the water off the
    capital's shore - the straight distance sent replay3b237's force to a port on the far side of its continent."""
    shore = frozenset(p for p in belief.world.map.city_radius(capital.position)
                      if belief.distance(p, capital.position) <= LANDING_REACH
                      and (t := belief.tile(p)) is not None and not t.terrain.is_land)
    steps = belief.sea_reach(shore) if shore else {}
    return min(own, key=lambda p: (steps.get(p, SEA_UNKNOWN), belief.distance(p, capital.position), p))


def home_port(belief: Belief, capital: KnownCity) -> Position | None:
    """Where the home yards' force sails from to a capital on land where we hold only a foothold: our port nearest
    it by sea on our land with the most shields a turn besides the capital's own - None where the capital's land is
    not a foothold (no city of ours there, or as many shields there as on any other land of ours) or that land has
    no port. h572c/d (b1113-t400, 71 cities at 383 shields a turn): every target on the Japanese continent was
    reckoned with Punjab's and Nagasaki's 5 shields - "force 1-5 (standing 0-2, bought 1-3, built 0), overland" -
    and nothing was built for it in 100 turns."""
    continent = belief.continent(capital.position)
    if continent is None:
        return None
    yards: Counter[int] = Counter()
    foothold, there = False, 0
    for c in belief.world.cities:
        n = belief.continent(c.position)
        if n == continent:
            foothold, there = True, there + max(0, c.shields_per_turn)
        elif n is not None:
            yards[n] += max(0, c.shields_per_turn)
    if not foothold or not yards:
        return None
    home = min(yards, key=lambda n: (-yards[n], n))
    if yards[home] <= there:
        return None
    ports = [c.position for c in belief.world.cities
             if belief.continent(c.position) == home and belief.is_coastal(c.position)]
    return _port_nearest(belief, capital, ports) if ports else None


def ship_ready(belief: Belief, staging: Position, gold: int, shipyard: tuple[int, int] | None,
               hold: int = MIN_LANDING) -> int:
    """Turns before a transport is at the staging port: the nearest of ours on its seas sails there, or a port
    builds one - in a turn where the treasury buys it, else in the turns the best port's shields take. `hold`: the
    places a ship of ours must have to count (a war's landing; a colony's settlers take any hold)."""
    seas = belief.seas_at(staging)
    sailing = [(-(-n // max(1, st.moves))) for u in belief.world.units
               if (st := belief.stats(u)) is not None and st.role is Role.SHIP and st.hold >= hold
               and belief.seas_at(u.position) & seas
               and (n := belief.sea_steps(staging, u.position.__eq__)) is not None]
    if shipyard is None:
        return min(sailing, default=0)
    _, cost = shipyard
    if gold >= unit_price(cost):
        built = 1
    else:
        best = max((c.shields_per_turn for c in belief.world.cities if belief.seas_at(c.position) & seas), default=0)
        built = -(-cost // best) if best > 0 else SHIP_UNREADY
    return min([*sailing, built])


def transports_wanted(belief: Belief, staging: Position, force: int, hold: int) -> int:
    """The transports of `hold` places a campaign's force of `force` still wants built to cross from its staging
    port in one lift: those of ours on the port's seas counted (a Transport on another sea carries nobody -
    replay2b237's bought at Lisbon on the north coast while the force waited at Salzburg). The timing's voyage counts
    the wait for one (ship_ready: ours sailing there, or one built from now); the build side asks for the same ship
    while the force gathers and marches, not once it already waits at the port. A ship away from the port counts
    its places by what its empty way there keeps (ferry.sea_keep: hostile warships seen near it, ships of ours sunk
    near it lately), so a port whose ships die on their way is asked for one of its own - program b1113 F15: h594b
    lost six Transports t419-484 on their way to the war port (41,65) from 10-37 tiles off while no ship was built
    there."""
    seas = belief.seas_at(staging)
    places = sum(st.hold * (1.0 if belief.distance(u.position, staging) <= 1 else
                            ferry.sea_keep(belief, u.position, staging))
                 for u in belief.world.units
                 if (st := belief.stats(u)) is not None and st.role is Role.SHIP and belief.seas_at(u.position) & seas)
    return max(0, math.ceil(round(force - places, 6) / max(1, hold)))


@dataclass(frozen=True)
class Means:
    """What a last resort's force is raised and moved with, besides the attackers standing: the treasury, the
    attacker a city of ours would buy (`cheapest`: shields, moves), the transports (`fleet`: what ours carry at once,
    `ship_moves` theirs, `shipyard`: hold and shields of the best one a port builds), our arms against their walls,
    the share of the cities' shields that builds the force, and the drift of the odds a turn waited (0 while our
    Leonardo's Workshop keeps the force up to date: operation.decide)."""
    gold: int = 0
    cheapest: tuple[int, int] | None = None
    fleet: int = 0
    ship_moves: int = 1
    shipyard: tuple[int, int] | None = None
    arms: "campaign.Arms | None" = None
    builds: float = 0.0
    drift: float = operation.DRIFT
    income: int = 0                  # the treasury's net income a turn: what buys attackers after the gold at hand
    menace: float = 0.0              # what a turn waited costs the force in the field to wars others bring (operation.menace)
    attrition: float = 0.0           # the share of the force in the field the target's side kills a turn before the strike:
                                     # at war with it, or the break a last resort under a treaty brings (operation.thinned)
                                     # - its allies, known and unseen
    war_lead: int | None = None      # D10: under a treaty, the turns before the strike beyond the walk in that the break
                                     # comes (BREAK_LEAD): the attrition only from then; None: at war, from now
    stuck: frozenset[int] = frozenset()  # attackers whose march the game refused lately: no arrival until they move again
    stuck_at: frozenset[Position] = frozenset()   # tiles a march found no way from lately: their cities send no attacker
    passage: tuple[tuple[int, float], ...] = ()  # a third party's price of a step through its zones or units, in moves
                                     # (Belief.passage), by what its war would take off the odds: the force's way
                                     # avoids it where that is cheap and fights through where going round costs more
    anarchy: int = 0                 # D8: turns of anarchy ahead, from the next (anarchy_ahead): the senate's war on a
                                     # treaty partner brings one down, or one stands - in them the treasury brings
    anarchy_income: int = 0          # ... this a turn (`income` after them) ...
    anarchy_yards: float = 1.0       # ... and the yards make this share of the shields read, `yards` of it after them
    yards: float = 1.0               # (the realm's shields before the anarchy over those in it, where one stands)


@dataclass(frozen=True)
class Force:
    """The force a last resort can have beside the capital, one estimate for its odds (assess) and its strike's
    timing (timing): each attacker - standing, bought or built - by the turn it can stand beside the city, by the
    costed way (Belief.travel: terrain, roads, zones and units in the way) and across the sea by the transports'
    trips. Only those that get there before the ship lands are in it."""
    arrivals: tuple[operation.Arrival, ...]
    staging: Position | None
    overseas: bool
    reach: int | None                # turns before the first attackers can be there; None: no way there at all
    fleet: int                       # what the transports carry at once, those the ports build counted
    ways: dict[Position, float]      # the costed ways in, to the goal (the capital, or the staging port overseas)
    limit: float                     # the moves the ways were reckoned to
    voyage: int = 0                  # overseas: turns of sailing from the staging port to the capital's shore
    ship_wait: int = 0               # overseas: turns before a transport is at the staging port (ship_ready)
    crossing_keep: float = 1.0       # overseas: what a lift keeps of its riders over the crossing (crossing_keep)
    at_sea: tuple[tuple[int, float], ...] = ()   # overseas: (arrival turn, shields expected lost at sea) a lift sailed


def crossing_keep(belief: Belief, staging: Position, goal: Position, voyage: int) -> float:
    """What a lift from `staging` to `goal` over `voyage` turns at sea keeps of its riders: the hostile warships seen
    near the crossing and the ships of ours sunk near it lately (ferry.sea_keep), and the nuclear strikes on a stack
    at sea (convoy.crossing_strike) - the terms the war ferry's own plan weighs its crossing by (ferry.plan_to), so the
    campaign's prospect and its ferry read one crossing. Program b1113, pass 605: the slot's prospect counted every
    rider landed while its lifts were lost to strikes at the pickup and at sea, and the overseas campaign held the
    slot for 35-44 turns against the land targets beside it."""
    from .convoy import crossing_strike
    return ferry.sea_keep(belief, staging, goal) * (1.0 - crossing_strike(belief, staging, goal, voyage))


def lifts_kept(sailed: "Sequence[operation.Arrival]", keep: float) -> tuple[operation.Arrival, ...]:
    """The sailed attackers expected to land where a lift keeps `keep` of its riders: as many as are expected
    (rounded), the soonest to land kept - each later one has crossed no better."""
    if keep >= 1.0 or not sailed:
        return tuple(sailed)
    order = sorted(sailed, key=lambda a: (a.eta, -a.stats.attack, a.damage, a.uid))
    return tuple(order[:round(len(order) * max(0.0, keep))])


def force_account(f: Force, means: Means, left: float = 1.0) -> str:
    """A force's reckoning in a line: its arrivals by source and turn, the reach, the attacker the yards build and the
    share of the yards and treasury left to it - what tells a strike with no force on its way that is too far (the
    reach past the horizon), short of shields (no build or purchase in it) or only too weak (L4: l4a t166-176, every
    vet of a bloodlust conquest at total peace "strike 0 (no force on its way)" with 16 cities of ~2 citizens)."""
    by = Counter(a.source for a in f.arrivals)
    etas = [a.eta for a in f.arrivals]
    when = f" by t{min(etas)}-{max(etas)}" if etas else ""
    where = "no staging" if f.staging is None else ("overseas, fleet %d" % f.fleet if f.overseas else "overland")
    made = f"{means.cheapest[0]} shields" if means.cheapest is not None else "none buildable"
    crossing = f" (a lift keeps {f.crossing_keep:.2f}, {sum(l for _, l in f.at_sea):.0f} shields lost at sea)" \
        if f.overseas and f.crossing_keep < 1.0 else ""
    return (f"force {len(f.arrivals)}{when} (standing {by[operation.Source.STANDING]}, bought "
            f"{by[operation.Source.BOUGHT]}, built {by[operation.Source.BUILT]}), reach {f.reach}, {where}{crossing}; "
            f"cheapest {made}, gold {means.gold}, income {means.income}, left {left:.2f}"
            + (f", {means.anarchy} turn(s) of anarchy (income {means.anarchy_income}, yards {means.anarchy_yards:.2f}, "
               f"then {means.yards:.2f})" if means.anarchy else ""))


def _eta(moves: float, speed: int) -> int:
    return int(-(-moves // max(1, speed)))


def anarchy_ahead(turn: int, falls: int) -> int:
    """D8: the turns of anarchy from the turn after `turn` where the government falls on turn `falls` (this turn or
    the next): the anarchy holds until the next turn a government comes in (OEDO_PERIOD) after the first turn in it -
    b148 s1 fell at t412 (anarchy t413-415, the Republic t416), b141 s1 at t450 (anarchy t451, Communism t452)."""
    first = falls + 1
    comes_in = (first // OEDO_PERIOD + 1) * OEDO_PERIOD
    return max(0, comes_in - turn - 1)


def _income_turns(need: float, income: int, anarchy: int, anarchy_income: int) -> int | None:
    """The turns of income that bring `need` gold: `anarchy_income` a turn for the first `anarchy`, `income` after;
    None where they never do."""
    dry = anarchy_income * anarchy
    if anarchy_income > 0 and need <= dry:
        return int(-(-need // anarchy_income))
    if income <= 0:
        return None
    return anarchy + int(-(-(need - max(0, dry)) // income))


def _purchases(near: "list[tuple[int, City]]", price: float, gold: int, income: int, turns: int,
               anarchy: int = 0, anarchy_income: int = 0) -> list[int]:
    """The turns the treasury's purchases stand beside the goal: the gold at hand first, then each turn's income,
    one a city a turn, the nearest cities first, each with its walk. The gold at hand alone counted b382's reprise
    h9m none at 65 gold, while an income of 17-36 a turn bought eleven Artillery in eighteen turns (t393-411).
    D8: the first `anarchy` turns bring `anarchy_income` a turn (Means.anarchy)."""
    out: list[int] = []
    for k in range(len(near) * turns):
        need = (k + 1) * price - gold
        paid = _income_turns(need, income, anarchy, anarchy_income) if need > 0 else 0
        turn = 1 if need <= 0 else (1 + paid if paid is not None else turns + 1)
        turn = max(turn, 1 + k // len(near))
        if turn > turns:
            break
        out.append(turn + near[k % len(near)][0])
    return out


def _shield_turns(need: float, rate: float, anarchy: int, in_anarchy: float, after: float) -> int:
    """The turns a city making `rate` shields a turn takes to `need`: at `in_anarchy` of the rate for the first
    `anarchy` turns, `after` of it after them (Means.anarchy_yards, Means.yards)."""
    dry = rate * in_anarchy * anarchy
    if in_anarchy > 0 and need <= dry:
        return int(-(-need // (rate * in_anarchy)))
    return anarchy + int(-(-(need - dry) // (rate * after)))


def _builds(belief: Belief, near: "list[tuple[int, City]]", cost: int, builds: float, spent: float,
            turns: int, anarchy: int = 0, in_anarchy: float = 1.0, after: float = 1.0) -> list[int]:
    """The turns the attackers the cities build stand beside the goal, each city at its pace and with its walk: a
    city already building a ground attacker at its whole production, its first copy due with the shields it has
    stored (the build's lead); the others share `builds` of their shields as one pool, spent where the broker builds
    attackers - the nearest cities at their whole production first, as far as the pool goes. `spent`: shields the
    ports put into transports over the turns. Every first copy a whole build away, the stored shields uncounted, the
    forecast stood still turn after turn while the cities built; and the share spread over every city finished no
    attacker in the horizon where the cities are small (b581: barbarian Ravenna in the Roman core, 40 cities of 5-10
    shields at a quarter each - "0 with 0" - and ten campaigns dropped while gathering, t81-363). D8: the first
    `anarchy` turns at `in_anarchy` of each city's rate, the rest at `after` of it (Means.anarchy)."""
    a = min(anarchy, turns)
    span = in_anarchy * a + after * (turns - a)               # the turns' shields, in turns of the rate read
    pool = builds * sum(max(0, c.shields_per_turn) for _, c in near if not _on_attacker(belief, c))
    rates: list[tuple[int, City, float]] = []
    for walk, c in near:                                # nearest first (near is sorted by the walk)
        whole = float(max(0, c.shields_per_turn))
        if _on_attacker(belief, c):
            rates.append((walk, c, whole))
        else:
            take = min(whole, pool)
            pool -= take
            rates.append((walk, c, take))
    total = sum(r for _, _, r in rates) * span
    share = max(0.0, 1.0 - spent / total) if total > 0 else 0.0
    out: list[int] = []
    for walk, c, rate in rates:
        rate *= share
        if rate <= 0 or cost <= 0 or span <= 0:
            continue
        st = belief.knowledge.unit(c.building) if _on_attacker(belief, c) and isinstance(c.building, UnitType) else None
        first = max(0, st.cost - c.shields_stored) if st is not None else cost
        need = float(first)
        while need <= rate * span:
            out.append(walk + max(1, _shield_turns(need, rate, a, in_anarchy, after)))
            need += cost
    return sorted(out)


def _on_attacker(belief: Belief, c: City) -> bool:
    """Whether a city of ours is building a ground attacker now."""
    if not isinstance(c.building, UnitType):
        return False
    st = belief.knowledge.unit(c.building)
    return st is not None and st.role is Role.ATTACKER and st.domain is Domain.GROUND


def _over_the_sea(belief: Belief, capital: KnownCity, turns_left: int, means: Means,
                  force_ids: "Set[int] | None") -> tuple[list[operation.Arrival], dict[Position, float], float]:
    """The attackers of an overseas force (`force`) already across: those aboard a ship, straight to the capital's
    shore, and those landed on the capital's land, by the costed way from where they stand - with the ways in from
    the capital's land and the moves they were reckoned to."""
    continent = belief.continent(capital.position)
    out: list[operation.Arrival] = []
    ashore: list[tuple[Unit, UnitStats]] = []
    for u in belief.world.units:
        st = belief.stats(u)
        if belief.role(u) is not Role.ATTACKER or (force_ids is not None and u.id not in force_ids) \
                or st is None or st.domain is not Domain.GROUND:
            continue
        if ferry.aboard(belief, u):
            out.append(operation.Arrival(u.id, st, _eta(max(0, belief.distance(u.position, capital.position) - 1),
                                                        st.moves), u.veteran, u.damage))
        elif continent is not None and belief.continent(u.position) == continent:
            ashore.append((u, st))
    ways: dict[Position, float] = {}
    limit = 0.0
    if ashore:
        limit = float(max(1, turns_left) * max(1, max(st.moves for _, st in ashore)))
        ways = belief.travel(capital.position, limit, free=frozenset({capital.owner}),
                             prices=dict(means.passage) or None)
        for u, st in ashore:
            w = belief.walk_in(ways, u.position)
            if u.id in means.stuck and w > 0:
                continue
            if w < float("inf") and _eta(w, st.moves) <= turns_left:
                out.append(operation.Arrival(u.id, st, _eta(w, st.moves), u.veteran, u.damage))
    return out, ways, limit


def force(belief: Belief, capital: KnownCity, turns_left: int, means: Means,
          force_ids: "Set[int] | None" = None, beyond: bool = False, sails_after: bool = False) -> Force:
    """The last resort's force against `capital` (Force), raised with `means` in the `turns_left` before the ship
    lands. `force_ids`: once begun, the attackers it has (its ATTACK assignments) - only they stand in it; None:
    every attacker of ours, before it begins. The attackers the treasury buys and the yards build (as our best,
    `means.arms.attacker`) come one a city a turn, from the cities whose way in gets them there in time.

    One estimate of the force where both the odds and the timing once had their own: b382's reprise h9c counted
    "44 attackers for 15 wanted, odds 100 %" over the 61 turns left (standing, bought and built) while the strike's
    timing saw 1-8 of them over its fifteen turns, valued every assault below nothing and the force waited.

    `beyond`: a capital on land where we hold only a foothold is reckoned the better way (reckonings, ferried_better):
    overland from the foothold, or the home yards' force shipped from the home port (home_port).

    `sails_after`: `turns_left` is a campaign's build-and-walk horizon, not a deadline - a force that must sail is
    built and gathered at the port over the whole of it and sails after, its arrivals counted to `turns_left` and its
    reach (strike_horizon). The last resort's `turns_left` is the ship's landing, a deadline: built before the voyage."""
    overland, ferried = reckonings(belief, capital, turns_left, means, force_ids, beyond, sails_after)
    return ferried if ferried is not None and ferried_better(ferried, overland) else overland


def reckonings(belief: Belief, capital: KnownCity, turns_left: int, means: Means,
               force_ids: "Set[int] | None" = None, beyond: bool = True,
               sails_after: bool = False) -> "tuple[Force, Force | None]":
    """The force against `capital` from its staging (staging_for), and - `beyond`, where its land is a foothold of
    ours (home_port) - the force the home yards ship over from the home port, the foothold's attackers standing in
    it as those already across; or, across the sea from a port on a land of fewer yards (yards_port), the force the
    home yards ship from their own port. None where there is no such port. `sails_after`: as force."""
    staging, overseas = staging_for(belief, capital)
    first = _force_from(belief, capital, turns_left, means, force_ids, staging, overseas, sails_after)
    if beyond and staging is not None and overseas:
        # across the sea from a port on a land of few yards (an island, a foothold): the force the home yards build
        # and ship from their own port too
        port = yards_port(belief, capital, staging)
        return first, (_force_from(belief, capital, turns_left, means, force_ids, port, True, sails_after)
                       if port is not None else None)
    if not beyond or staging is None or overseas or (port := home_port(belief, capital)) is None:
        return first, None
    return first, _force_from(belief, capital, turns_left, means, force_ids, port, True, sails_after)


def yards_port(belief: Belief, capital: KnownCity, staging: Position) -> Position | None:
    """Where the home yards' force sails from to a capital across the sea whose nearest port of ours (`staging`,
    staging_for) stands on a land of fewer shields a turn than another land of ours: that land's port nearest the
    capital by sea - None where the staging's own land has the most shields, or the other land no port. Program
    b1113 F13: h594d t441-486 vetted Ise, Satsuma and Izumo "force 3 (standing 0, bought 3, built 0), overseas, fleet
    32" on 25 turns - the force reckoned at the port nearest them, on a land whose yards build nothing, while the home
    land made ~390 shields a turn."""
    here = belief.continent(staging)
    yards: Counter[int] = Counter()
    for c in belief.world.cities:
        n = belief.continent(c.position)
        if n is not None:
            yards[n] += max(0, c.shields_per_turn)
    if not yards:
        return None
    home = min(yards, key=lambda n: (-yards[n], n))
    if here is not None and (home == here or yards[home] <= yards.get(here, 0)):
        return None
    ports = [c.position for c in belief.world.cities
             if belief.continent(c.position) == home and belief.is_coastal(c.position)]
    return _port_nearest(belief, capital, ports) if ports else None


def strike_horizon(f: Force, turns_left: int, sails_after: bool) -> int:
    """The turns a force reckoned over `turns_left` (force) strikes within: a campaign's force that must sail
    (`sails_after`, overseas) is built over the whole of its horizon and lands its reach later - h573c-f (b1113-t400,
    383 shields a turn): the yards built only over the horizon less the voyage, landing and the ship's wait (15 less
    8), and every target on the Japanese land read "force 0-9 ... built 0-2, reach 8, overseas" - strike 0."""
    return turns_left + (f.reach or 0) if sails_after and f.overseas else turns_left


def sailing_turns(belief: Belief, staging: Position, target: Position, ship_moves: int) -> int:
    """Turns a transport sails from the port `staging` to the water within LANDING_REACH of `target` (not a city of
    ours): along the sea's way round the land (Belief.sea_steps), the straight distance where the sea is not known
    there. The one voyage of a force across the sea - the prospect's (_force_from) and the operation's timing
    (bot._ways_in) alike: h578a (b1113-t400) t443-452, Girba's operation read "strike in 7 with 3" over the straight
    distance while the prospect the campaign was kept on read "strike in 20-22 with 6-7" over the way round."""
    sail = belief.sea_steps(staging, lambda p: belief.distance(p, target) <= LANDING_REACH
                            and belief.my_city_at(p) is None)
    return _eta(sail if sail is not None else belief.distance(staging, target), ship_moves)


def ferried_better(ferried: Force, overland: Force) -> bool:
    """Whether the home yards' force shipped over beats the foothold's own: FERRIED_OVER times its arrivals and at
    least one more - the crossing's risks and the landing's turns are what the margin stands for, and it keeps a
    gathering force from turning between the two on a close count."""
    n = len(overland.arrivals)
    return len(ferried.arrivals) >= max(n + 1, FERRIED_OVER * n)


def _force_from(belief: Belief, capital: KnownCity, turns_left: int, means: Means, force_ids: "Set[int] | None",
                staging: Position | None, overseas: bool, sails_after: bool = False) -> Force:
    continent = belief.continent(capital.position)
    cheapest = means.cheapest
    moves = cheapest[1] if cheapest else 1
    fleet, spent = means.fleet, 0.0                       # spent: shields that go to transports
    voyage = ready = 0
    reach: int | None = None
    gather = turns_left
    if staging is not None and overseas:
        # the voyage along the sea's way round the land, not the straight distance (replay3b237: "reach 16" to a
        # capital thirty turns' sailing away), and the wait for a transport at the port: the nearest of ours on its
        # seas sails there, or a port builds one - bought at once where the treasury pays (one sat ten turns away)
        voyage = sailing_turns(belief, staging, capital.position, means.ship_moves)
        ready = ship_ready(belief, staging, means.gold, means.shipyard)
        reach = voyage + LANDING_TURNS + ready
        # the turns the force is built and gathered at the port in: the horizon less the way over where it is a
        # deadline; the whole horizon where the force sails after it (sails_after, strike_horizon)
        gather = turns_left if sails_after else turns_left - reach
        ports = [c for c in belief.world.cities if belief.is_coastal(c.position)]
        # the ports build transports while the force gathers, ready before it must sail - with shields that then
        # build no attackers
        if means.shipyard is not None and means.shipyard[0] > 0:
            shields = sum(max(0, c.shields_per_turn) for c in ports) * means.builds * max(0, gather - 1)
            ships = int(min(shields / max(1, means.shipyard[1]), len(ports)))
            if cheapest is not None:
                # ... no more than carry in one lift what the yards could build besides: a transport a port reckoned
                # every port's spare shields away (h572c/d's realm: dozens of ports, the yards' force left a sixth)
                lift = int(shields / max(1, cheapest[0])) + 1
                ships = min(ships, max(0, -(-(lift - fleet) // means.shipyard[0])))
            fleet += means.shipyard[0] * ships
            spent = float(ships * means.shipyard[1])
    strike_turns = turns_left + reach if sails_after and overseas and reach is not None else turns_left
    # the attackers already over the sea - aboard a ship, or landed on the capital's own land where no city of ours
    # stands (no staging there: a landing makes the land "ours", Belief.my_continents) - come by no port and no
    # transport of the fleet: they stand in the force whatever the ports hold. b913 t428-432 counted none of the three
    # Howitzers landed beside Verona: the prospect read "0 with 0", the campaign was kept at a value of 0, and 8
    # go-aheads at the operation's "strike now, odds 1.00" were cancelled under a cease-fire as "worth 0"
    over, there, within = _over_the_sea(belief, capital, strike_turns, means, force_ids) \
        if overseas or staging is None else ([], {}, 0.0)
    if staging is None or (overseas and fleet < MIN_LANDING):
        arrivals = tuple(sorted(over, key=lambda a: (a.eta, -a.stats.attack, a.damage, a.uid)))[:MAX_ARRIVALS]
        return Force(arrivals, staging, overseas, min((a.eta for a in arrivals), default=None), fleet, there, within,
                     voyage, ready)
    if overseas:
        # the attackers that can walk to the port in time, and the cities on its land that buy and build more: the
        # transports gather them there and land them trip by trip, one transport back and forth. Every attacker
        # of the realm, and every port's shields over sixty turns, made b280's, b313's and b316's "160 attackers
        # for 12 wanted, odds 100%" while the force never left the gather
        assert reach is not None
        home, goal, window = belief.continent(staging), staging, max(1, gather)
    else:
        home, goal, window = continent, capital.position, max(1, turns_left)
    towns = [c for c in belief.world.cities if belief.continent(c.position) == home]
    # the attackers standing on that land that can be at the goal in time by the costed way (roads, railroads,
    # terrain: the straight distance counted b382's force "reach 4" from across the mountains) - and those aboard
    ours = [(u, st) for u in belief.world.units if belief.role(u) is Role.ATTACKER
            and (force_ids is None or u.id in force_ids)
            and (st := belief.stats(u)) is not None and st.domain is Domain.GROUND]
    fastest = max((st.moves for _, st in ours), default=1)
    # the zones of control and units in the way priced (Belief.passage): the target's fought through, a third
    # party's gone round or fought at the price of its war
    limit = float(window * max(1, fastest, moves))
    ways = belief.travel(goal, limit, free=frozenset({capital.owner}), prices=dict(means.passage) or None)
    at_goal: list[tuple[int, operation.Arrival]] = []     # (turn at the goal, the attacker)
    landed: list[operation.Arrival] = list(over)          # over the sea already: aboard, or ashore on its land
    for u, st in ours:
        if overseas and (ferry.aboard(belief, u) or belief.continent(u.position) == continent):
            continue                                       # (in `over`)
        if ferry.aboard(belief, u):
            landed.append(operation.Arrival(u.id, st, _eta(max(0, belief.distance(u.position, capital.position) - 1),
                                                           st.moves), u.veteran, u.damage))
        elif belief.continent(u.position) == home:
            w = belief.walk_in(ways, u.position)
            if u.id in means.stuck and w > 0:
                continue
            if w < float("inf") and _eta(w, st.moves) <= window:
                at_goal.append((_eta(w, st.moves), operation.Arrival(u.id, st, 0, u.veteran, u.damage)))
    if not overseas and staging in ways:
        reach = _eta(ways[staging], moves)
    elif not overseas:
        reach = _eta(belief.distance(staging, capital.position), moves)
    assert reach is not None
    # and those the treasury buys in the cities whose way gets them there, one a city a turn, while there is time
    # to walk - and those the same cities build meanwhile with the shields they make
    made = means.arms.attacker if means.arms is not None else None
    if cheapest is not None and (gather >= 1 if overseas and sails_after else turns_left - 1 >= reach):
        price = unit_price(cheapest[0])
        stats = made if made is not None else next((st for _, st in ours), None)
        near = sorted(((_eta(w, moves), c) for c in towns if c.position not in means.stuck_at
                       and (w := belief.walk_in(ways, c.position) if c.position != goal else 0.0) < float("inf")),
                      key=lambda e: (e[0], e[1].position))
        turns = window if overseas and sails_after else turns_left - reach
        if stats is not None and near:
            buys = _purchases(near, price, means.gold, max(0, means.income), turns, means.anarchy,
                              max(0, means.anarchy_income))
            builds = _builds(belief, near, cheapest[0], means.builds, spent, turns, means.anarchy,
                             means.anarchy_yards, means.yards)
            for eta, source in sorted([(e, operation.Source.BOUGHT) for e in buys]
                                      + [(e, operation.Source.BUILT) for e in builds],
                                      key=lambda e: e[0])[:len(near) * turns]:
                if eta <= window:
                    at_goal.append((eta, operation.Arrival(0, stats, 0, source=source)))
    if overseas:
        # trip by trip: a transport takes on `fleet` at the port as they come, sails, lands, comes back
        at_goal.sort(key=lambda e: (e[0], -e[1].stats.attack, e[1].damage, e[1].uid))
        first = reach - voyage - LANDING_TURNS
        sailed = []
        for i, (t, a) in enumerate(at_goal):
            trip = i // max(1, fleet)
            sails = max(t, first + 2 * voyage * trip)
            sailed.append(replace(a, eta=sails + voyage + LANDING_TURNS))
        # ... and each lift keeps what its crossing keeps (crossing_keep): the riders lost on the way are not in the
        # strike, and their shields are lost (at_sea, charged by the timing: operation.decide's `sea`)
        sailed = [a for a in sailed if a.eta <= strike_turns]
        keep = crossing_keep(belief, staging, capital.position, voyage)
        at_sea = tuple((a.eta, (1.0 - keep) * a.stats.cost) for a in sailed) if keep < 1.0 else ()
        landed.extend(lifts_kept(sailed, keep))
    else:
        keep, at_sea = 1.0, ()
        landed.extend(replace(a, eta=t) for t, a in at_goal)
    arrivals = tuple(sorted((a for a in landed if a.eta <= strike_turns),
                            key=lambda a: (a.eta, -a.stats.attack, a.damage, a.uid)))[:MAX_ARRIVALS]
    return Force(arrivals, staging, overseas, reach, fleet, ways, limit, voyage, ready, keep, at_sea)


@dataclass(frozen=True)
class Estimate:
    """The one estimate of a last resort's force and its strike's timing, read once a turn: the BERSERK? assessment,
    the operation's timing and the allocator's offers all take it (h9j: "25 in the strike in 4" by one reckoning
    while the operation's said "strike in 33-46", and the break waited on the second)."""
    turn: int
    target: Position
    turns_left: int
    means: Means
    force: Force
    timing: "Timing | None"
    early: int | None = None         # turns before the ship could land at the soonest (operation.survival)


def estimate(belief: Belief, capital: KnownCity, turns_left: int, means: Means, early: int | None = None,
             force_ids: "Set[int] | None" = None) -> Estimate:
    """The force every attacker of ours (`force_ids` None: assigned or not - what the allocator's offers are made
    from), or the attackers tagged to the last resort (`force_ids`: its records' count, the one its odds and timing
    are read with), the treasury and the yards can have beside the capital before the landing (force), and its
    timing. `early`: the soonest the ship can land where it is only expected."""
    f = force(belief, capital, turns_left, means, force_ids)
    return Estimate(belief.turn, capital.position, turns_left, means, f,
                    timing(belief, capital, turns_left, means, f, early)
                    if f.reach is not None and f.reach <= turns_left else None, early)


def timing(belief: Belief, capital: KnownCity, turns_left: int, means: Means, f: Force,
           early: int | None = None) -> "Timing | None":
    """When the last resort's force strikes (operation.decide over the force as `force` reckons it, to the ship's
    landing), worth the game; None where the garrison is not fought out (no attacker or garrison known). `early`:
    the soonest the ship can land, where its landing is only expected - each strike weighed by the chance it comes
    first (operation.survival)."""
    arms = means.arms
    g = arms.garrisons.get(capital.position) if arms is not None else None
    if arms is None or arms.attacker is None or g is None:
        return None
    return operation.decide(g, f.arrivals, VALUE, deadline=turns_left, drift=means.drift, horizon=max(0, turns_left),
                            early=early, menace=means.menace, attrition=means.attrition, lead=means.war_lead)


def earliest_landing(parts: "Counter[ImprovementKey]", year: int, years_per_turn: float) -> int:
    """The soonest year a rival's ship can land, from the parts it has: the quickest of the designs (space.DESIGNS)
    to finish at RUSH_PACE and fly - a strong rival racing launches a small ship soon (h9m: the Indians, one
    structural at t393 and expected in 2004 by FEARED_PAIRS at PACE_FLOOR, launched two pairs ten turns later
    and landed in 1974)."""
    def soonest(d: space.Design) -> float:
        left = sum(space.COST[p] * max(0, n - parts[p]) for p, n in d.parts.items())
        mass = sum(space.MASS[p] * max(n, parts[p]) for p, n in d.parts.items())
        return years_after(year, left / RUSH_PACE, years_per_turn) - year + mass * 5.6 / space.SPEED[d.pairs]
    return year + round(min(soonest(d) for d in space.DESIGNS))


def wanted(g: "strike.Garrison", arrivals: "tuple[operation.Arrival, ...]", t: "Timing",
           attacker: "UnitStats | None", odds: float = campaign.FORCE_ODDS) -> int:
    """Attackers the last resort wants, by the one estimate its odds and its strike's timing are: those in the
    strike its timing picks (`t`, over `arrivals`), and where that strike falls short of campaign.FORCE_ODDS, as
    many copies of our best (`attacker`) beside them as bring it there (at most campaign.FORCE_CAP more), fought
    out against the garrison as it stands at the strike's turn - `odds` the chance it is sized for (the campaign's
    doctrine: the last resort's bid saturates at campaigns.SATURATION_ODDS). h9d t394: "36 attackers for 17 wanted (24 in the
    strike in 5), odds 2 %" - seventeen copies of our best at 75 % against a garrison the timing's own force took
    at 2 %: two readings of one fact, and the campaign built to the smaller."""
    ready = [a for a in arrivals if a.eta <= t.when]
    if t.taken >= odds or attacker is None:
        return max(1, len(ready))
    gt = grown(g, t.when)
    base = [strike.Attacker(a.uid, a.stats, a.veteran, a.damage) for a in ready]

    def takes(k: int) -> bool:
        more = base + [strike.Attacker(0, attacker)] * k
        return strike.simulate(gt, strike.order(gt, more), runs=operation.PLAN_RUNS).taken >= odds
    low, high = 1, campaign.FORCE_CAP              # the fewest that take it, the noise of the runs aside
    if not takes(high):
        return len(ready) + high
    while low < high:
        mid = (low + high) // 2
        if takes(mid):
            high = mid
        else:
            low = mid + 1
    return len(ready) + low


def assess(belief: Belief, owner: int, capital: KnownCity | None, turns_left: int, gold: int,
           cheapest_attacker: tuple[int, int] | None, *, war_cost: float = 0.0, saved: float = VALUE,
           force_ids: "Set[int] | None" = None, fleet: int = 0, ship_moves: int = 1, arms: "campaign.Arms | None" = None,
           builds: float = 0.0, shipyard: tuple[int, int] | None = None, drift: float = operation.DRIFT,
           reading: Estimate | None = None, early: int | None = None, income: int = 0,
           means: "Means | None" = None) -> Assessment:
    """The odds of taking the capital before the ship lands, and what the attempt is worth (Assessment.worth: what
    averting the race `saved`, the realm, against `war_cost`, what the war provoked costs where it fails).
    `cheapest_attacker`: (shields, moves) of the attacker a city of ours would buy. `fleet`: what one of our
    transports carries at once - the ships we have, not the one a city could build, which nobody builds while the
    force waits (b237: a Trireme of two to a capital of 1855) - `ship_moves` its moves: a capital across the sea is
    reached by ship, in trips of the fleet from our nearest port. `arms`: how our attackers match their defenders:
    the attackers standing are fought out as they are, those bought and built as our best (strike.py) - counted by
    number alone, b237's Archers and Horsemen of 1855 made 59 % against Riflemen, and as copies of our best b382's
    Riflemen, Cannon and Horsemen made 100 % against Armor behind walls. `builds`: the share of a city's shields
    that would go to the force (the rest keeps the realm): the yards build attackers while the force gathers, in the
    turns left before it must set out - the user's rule (2026-10-16): the force is built while the envoy and the
    ferries are got. replayb237's seat 2 refused at 11 % with six Cannon standing and sixteen turns to build in.
    `shipyard`: (hold, shields) of the best transport a port of ours builds - the ports build transports too while
    the force gathers (the same seat's six attackers were its one Caravel's three places, twice: the fleet capped
    the force however many attackers the yards built). `force_ids`: once begun, the attackers the last resort has
    (its ATTACK assignments) - only they are counted standing; None: every attacker of ours, before it begins.
    Where the garrison is fought out, the odds are those of the strike its timing picks (`timing`, the same one
    the campaign strikes by): the force as it arrives, to the landing. `reading`: this turn's one estimate of a
    last resort begun (Estimate), taken as it is - its force, means and timing - rather than reckoned again.
    `early`: the turns before the ship could land at the soonest, where the landing is only expected: the odds are
    those of taking the capital before it lands (the strike's chance by the chance the ship has not landed by then,
    operation.survival). `income`: the treasury's net income a turn (Means.income). `means`: the whole means where
    no reading is given - with the way's attrition, passage and menace, as the estimate once begun charges them -
    in place of those built from the fields above."""
    if capital is None:
        return Assessment(None, turns_left, None, 0.0, 0, 0.0, saved, war_cost)
    means = reading.means if reading is not None else means if means is not None \
        else Means(gold, cheapest_attacker, fleet, ship_moves, shipyard, arms, builds, drift, income)
    early = early if reading is None else reading.early
    arms, cheapest_attacker = means.arms, means.cheapest
    # the fewest that take it at campaign.FORCE_ODDS where the garrison is fought out (strike.py); by its size and
    # walls, and a margin, where it is not
    simulated = arms is not None and arms.attacker is not None and capital.position in arms.garrisons
    f = force(belief, capital, turns_left, means, force_ids) if reading is None else reading.force
    if f.reach is None:
        return Assessment(capital, turns_left, None, 0.0, campaign.force_wanted(belief, capital, arms)
                          + (0 if simulated else FORCE_MARGIN), 0.0, saved, war_cost)
    reach = f.reach
    attackers = float(len(f.arrivals))
    # the garrison the force meets is the one standing when it gets there, as a war's is reckoned (campaign.odds)
    force_n = campaign.force_wanted(belief, capital, arms, ahead=reach) + (0 if simulated else FORCE_MARGIN)
    unit_cost = float(cheapest_attacker[0]) if cheapest_attacker else ATTACKER_SHIELDS
    lost: float | None = None
    strike_in = min(reach, turns_left)
    t = (timing(belief, capital, turns_left, means, f, early) if reading is None else reading.timing) \
        if reach <= turns_left else None
    made = {s: 0 for s in operation.Source}
    if reach > turns_left:
        odds = 0.0
    elif t is not None:
        odds, lost, strike_in = t.taken * t.survival, t.lost, t.when
        for a in f.arrivals:
            if a.eta <= t.when:
                made[a.source] += 1
        g = arms.garrisons[capital.position] if arms is not None else None
        if g is not None and arms is not None:
            force_n = wanted(g, f.arrivals, t, arms.attacker, SATURATION_ODDS)
    elif arms is not None:
        odds = campaign.odds(arms, capital, max(0, int(attackers)), force_n, ahead=reach)
    else:
        odds = 1.0 - 0.5 ** (attackers / max(1, force_n))
    if lost is None:                 # not fought out: the force wanted is lost where it fails
        lost = (1.0 - odds) * min(attackers, float(force_n)) * unit_cost
    # the cost of trying: what the assault loses, and the force's upkeep while it walks or sails to the capital
    effort = lost * strike.LOSS_WORTH + operation.UPKEEP * attackers * strike_in if odds > 0.0 else 0.0
    # the production turned by the change: half the shields stored in each city whose build turns (at the share
    # of the realm's builds that go to the force)
    stored_works = sum(c.shields_stored for c in belief.world.cities if not isinstance(c.building, UnitType))
    stored_units = sum(c.shields_stored for c in belief.world.cities if isinstance(c.building, UnitType))
    return Assessment(capital, turns_left, reach, attackers, force_n, odds, saved, war_cost, effort,
                      begin_cost=SWITCH_LOSS * builds * stored_works, end_cost=SWITCH_LOSS * builds * stored_units,
                      ready=t.ready_best if t is not None else int(attackers), strike_in=strike_in,
                      staging=f.staging, voyage=f.voyage, ship_wait=f.ship_wait,
                      early=early if early is not None and early < turns_left else None,
                      standing=made[operation.Source.STANDING], bought=made[operation.Source.BOUGHT],
                      built=made[operation.Source.BUILT], attrition=means.attrition)


def safe_stand(belief: Belief, target: Position, staging: Position) -> Position:
    """Where a force waits near a target it is not sure of: the best defensive ground within STAND_REACH of it (a
    fortress, else mountains or hills - approach.ground), beside no foreign city and on no foreign unit; the siege
    tile where nothing better is found. The user (2026-10-16): a force put ashore before its capital is known must
    not be destroyed before it is complete."""
    options = [p for p in belief.within(target, STAND_REACH)
               if (t := belief.tile(p)) is not None and t.terrain.is_land and p != target
               and belief.foreign_city_at(p) is None and p not in belief.foreign_occupied
               and not any(belief.foreign_city_at(n) is not None for n in belief.world.map.adjacent(p))]
    if not options:
        return campaign.siege_tile(belief, target, staging)
    return max(options, key=lambda p: (approach.ground(belief, p), -belief.distance(p, target), -belief.distance(p, staging),
                                       -p.x, -p.y))


def campaign_for(belief: Belief, capital: KnownCity, force: int, known: bool = True) -> Campaign | None:
    """The all-out campaign against the capital: every attacker wanted, and worth the game - across the sea where
    the capital is, gathered at our port nearest it for the transports (the ferry's "war"). `known`: the capital is
    the one the intelligence names; a guess has the force wait on a safe stand near it (safe_stand) until the
    embassy names the capital, when the campaign turns onto it (retarget)."""
    staging, overseas = staging_for(belief, capital)
    if staging is None:
        return None
    # the force is what the capital calls for: the march starts at MARCH_SHARE of it, and every attacker there is
    # joins all the same (operations: the last resort's places are everyone's) - a force of everyone, forty-two in
    # the replay of b237, made the gather wait for them all with eleven turns left
    siege = campaign.siege_tile(belief, capital.position, staging) if known else safe_stand(belief, capital.position, staging)
    return Campaign(capital.name, capital.position, capital.owner, staging, siege, force,
                    Stage.GATHER, belief.turn, belief.turn, VALUE, overseas=overseas)


def retarget(c: Campaign, belief: Belief, capital: KnownCity) -> Campaign:
    """The campaign turned onto the capital the intelligence names, the force kept: from the march on, it marches
    again to the siege tile beside the real capital (b237: Neapolis taken, Pisae guessed next - Rome held the
    Palace)."""
    staging, overseas = staging_for(belief, capital)
    staging = staging if staging is not None else c.staging
    siege = campaign.siege_tile(belief, capital.position, staging)
    stage = Stage.MARCH if c.stage in (Stage.MARCH, Stage.ASSAULT) else c.stage
    return replace(c, city=capital.name, target=capital.position, owner=capital.owner, staging=staging, siege=siege,
                   stage=stage, stage_turn=belief.turn, progress=-1e9, progress_turn=belief.turn, overseas=overseas)


def parts_of(ship: Spaceship) -> "Counter[ImprovementKey]":
    """A ship's parts by kind, as its report counts them."""
    return Counter({space.STRUCTURAL: ship.structurals, space.COMPONENT: ship.propulsion + ship.fuel,
                    space.MODULE: ship.habitation + ship.life_support + ship.solar_panels})


def expected_from_report(ship: Spaceship, earlier: "tuple[int, Spaceship] | None", turn: int, year: int,
                         years_per_turn: float, read_turn: int | None = None) -> int | None:
    """The year a rival's ship is expected to land, from its report (the game's Spaceships screen shows every
    people's): the parts still wanted for a ship of FEARED_PAIRS pairs at least (a strong rival builds a fast ship),
    at the pace its parts have come between two readings (PACE_FLOOR at the least where the readings span fewer than
    space.PACE_MIN turns; none where they span more and the ship has not grown), then the flight - the report's
    own where the ship flies as it stands. Counted from the parts announced since we listened, the replay's
    estimates ran from a false 1884 for a ship of twelve cities to 1870 for one that landed in 1895. A structural
    is warning enough: six of nine rivals reported with one to three parts launched within five to thirty turns
    (b280, b281, b285, b309, b313, b305).

    `read_turn`: the turn the report was read (`turn` where omitted). The pace is the readings' own, and the turns
    since the reading are building time already gone: measured to the present turn instead, the pace fell and the
    landing slid later every turn between readings and jumped back at the next (b327: 1819, 1853, 1828, 1836)."""
    read_turn = turn if read_turn is None else read_turn
    parts = parts_of(ship)
    if sum(parts.values()) == 0:
        return None
    # flown as its report says it flies: with Fusion Power or without (d8l5: the Babylonians, without it, read 1985
    # at Fusion Power's pace and landed in 1994)
    design = space.Design(1, max(FEARED_PAIRS, min(8, parts[space.COMPONENT] // 2)), ship.fusion_powered)
    left = sum(space.COST[p] * max(0, n - parts[p]) for p, n in design.parts.items())
    built = sum(space.COST[p] * n for p, n in parts.items())
    pace = PACE_FLOOR
    if earlier is not None and read_turn > earlier[0]:
        before = sum(space.COST[p] * n for p, n in parts_of(earlier[1]).items())
        pace = (built - before) / (read_turn - earlier[0])
        if read_turn - earlier[0] < space.PACE_MIN:
            pace = max(PACE_FLOOR, pace)
        elif pace <= 0.0 and left > 0:
            # measured standing still: the floor would be a pace the report denies (b316's Spanish, one
            # structural for fifty turns, "expected" a year later at every reading)
            return None
    flight = ship.flight_years if ship.success >= 100 and ship.flight_years > 0 and left == 0 else design.flight_years
    # a ship with nothing left to build that stood still between the readings: no building time (b113 t511, 0 / 0)
    build = 0.0 if left == 0 else max(0.0, left / pace - max(0, turn - read_turn))
    return round(years_after(year, build, years_per_turn) + flight)


def launch_due(ship: Spaceship, earlier: "tuple[int, Spaceship] | None", read_turn: int) -> int | None:
    """The turn a rival's ship should launch by its report, at the pace measured between two readings (as
    `expected_from_report` reckons it: the parts still wanted for its design over the parts a turn since the earlier
    reading) - None where the pace is not measured (readings under space.PACE_MIN turns apart) or stands still. A
    launch overdue by PACE_MIN turns is a reading the rival has denied: b669 s2's program waited 37 turns on the
    Babylonians' "2-12 turns left" while they went on adding parts to a ship larger than our reading of it."""
    if earlier is None or read_turn - earlier[0] < space.PACE_MIN:
        return None
    parts = parts_of(ship)
    design = space.Design(1, max(FEARED_PAIRS, min(8, parts[space.COMPONENT] // 2)))
    left = sum(space.COST[p] * max(0, n - parts[p]) for p, n in design.parts.items())
    built = sum(space.COST[p] * n for p, n in parts.items())
    before = sum(space.COST[p] * n for p, n in parts_of(earlier[1]).items())
    pace = (built - before) / (read_turn - earlier[0])
    if pace <= 0.0:
        return None
    return read_turn + math.ceil(left / pace)


def overdue(due: int | None, turn: int) -> bool:
    """Whether a rival's launch, due by the earliest turn its readings gave (`launch_due`), is PACE_MIN turns late."""
    return due is not None and turn > due + space.PACE_MIN


def pace_measured(ship: Spaceship, earlier: "tuple[int, Spaceship] | None", read_turn: int) -> bool:
    """Whether a rival's report gives its landing from its own build pace (`expected_from_report`): readings at least
    space.PACE_MIN turns apart, or a ship whose parts already make one that could fly. Otherwise the landing is the
    parts at PACE_FLOOR, a structural a turn - an assumption, not a reading: b683 s1 (King) held its program back
    18 turns (t409-427) on the Chinese (1 structural, "lands 2020") and the Spanish (2 structurals, "2025") at the
    floor, and neither ship ever launched."""
    if earlier is not None and read_turn - earlier[0] >= space.PACE_MIN:
        return True
    parts = parts_of(ship)
    design = space.Design(1, max(FEARED_PAIRS, min(8, parts[space.COMPONENT] // 2)))
    return all(parts[p] >= n for p, n in design.parts.items())


def paced(ships: Mapping[People, Launch]) -> frozenset[People]:
    """The peoples whose ship's landing is read from their own pace (Launch.measured: launched, readings PACE_MIN
    turns apart, or parts that make a whole ship). A ship at PACE_FLOOR is an assumption that tells less than the
    prior it would replace - its people's advances, or the AI's measured race (space.unseen_landing): the race reads
    the sooner of the two until the pace is measured (h284a t359)."""
    return frozenset(p for p, l in ships.items() if l.measured)


def resort_targets(rivals: "Sequence[Launch]") -> list[Launch]:
    """The rivals' ships a last resort may be begun against, the soonest first: launched, or expected at their
    people's own pace (Launch.measured) - the program's wait reads the same. A landing at PACE_FLOOR is an assumption,
    and a last resort costs the program and a war: b683 s1's freeze was on two such ships that never launched."""
    return sorted((l for l in rivals if l.measured), key=lambda l: (l.arrival, str(l.people)))


def reports_due(heard: bool, revealed: bool, year: int, turn: int, last_read: int, embassies_changed: bool) -> bool:
    """Whether the rivals' Spaceships reports are read this turn: in the A.D. years, once a ship is heard of (parts
    seen built, a launch) or the Apollo Program stands (the map revealed: the screen then shows every ship begun -
    b640 s2's English, given Space Flight at t475-484 with their ship unseen, landed), every REPORT_EVERY turns and
    the turn an embassy is made."""
    return (heard or revealed) and year > 0 and (turn - last_read >= REPORT_EVERY or embassies_changed)


def rival_band(readings: "Sequence[int]") -> tuple[int, float]:
    """H47: a rival's expected landing read as a band, not a point - the median of its last RIVAL_READINGS distinct
    expected landings and half their range as the years either way (at least space.SIGMA_NOMINAL: an expected
    launch is never known better than our own nominal pace). A reading a module later jumps by 20-500 years (b611
    s1: 2044 → 2012 → 2029 → 2016 in 18 turns, a last resort begun and stood down twice; b625: 1922 → 2483 → 2007 →
    1944 for a ship that landed 1916), and the program's wait, the race's prices and a last resort's begin and end
    all keyed off the point."""
    last = sorted(readings[-RIVAL_READINGS:])
    if not last:
        raise ValueError("no reading")
    n = len(last)
    median = last[n // 2] if n % 2 else (last[n // 2 - 1] + last[n // 2]) // 2
    return median, max(space.SIGMA_NOMINAL, (last[-1] - last[0]) / 2.0)


def pace_readings(history: "list[tuple[int, Spaceship]]", turn: int) -> "list[tuple[int, Spaceship]]":
    """The readings of a rival's report its pace is measured over: those within RIVAL_PACE_WINDOW turns."""
    return [r for r in history if turn - r[0] <= RIVAL_PACE_WINDOW]


def expected_landing(parts: "Counter[ImprovementKey]", since_turn: int, turn: int, year: int,
                     years_per_turn: float) -> int | None:
    """The year a people's ship is expected to land, from the parts of it seen built: none before PARTS_TO_FEAR of
    them. The rest of a ship of FEARED_PAIRS pairs at least comes at the pace the parts' shields have come since
    the first - shields, not parts: structurals (80) come fast and made the modules (320) look as fast, and the
    Romans of replayb237 were expected in 1875 with two modules and six components to build; the flight is that
    ship's."""
    have = sum(parts.values())
    if have < PARTS_TO_FEAR:
        return None
    design = space.Design(1, max(FEARED_PAIRS, min(8, parts[space.COMPONENT] // 2)))
    left = sum(space.COST[p] * max(0, n - parts[p]) for p, n in design.parts.items())
    seen = sum(space.COST[p] * n for p, n in parts.items())
    pace = max(PACE_FLOOR, seen / max(1, turn - since_turn + 1))
    build = left / pace
    return round(years_after(year, build, years_per_turn) + space.flight_years(design, None))


def turns_until(arrival: int, year: int, years_per_turn: float) -> int:
    """Whole turns before a ship landing in `arrival` lands, by the calendar (`years_per_turn` its rate now)."""
    return max(0, int(turns_between(year, arrival, years_per_turn) + 1e-9))


def carry_on(c: Campaign, belief: Belief, force_ids: frozenset[int], timing: "Timing | None" = None) -> Campaign:
    """The campaign's next stage - never abandoned, never turned on another city: while the capital stands, the
    force gathers, marches and assaults again (by `timing` where the garrison is fought out, operation.py)."""
    nxt = campaign.advance(c, belief, force_ids, patient=True, timing=timing)
    return c if nxt is None else nxt                  # taken or gone the caller sees; out of time does not count


def stripped_cost(bare: "Sequence[tuple[float, float]]", force: int, strike_in: int, horizon: int) -> float:
    """What the cities a last resort leaves bare risk until its strike: each bare city's worth at stake times its risk
    seen (`bare`: (at_stake, risk) pairs, the risk over the threat's `horizon` turns), over the turns to the strike (at
    least one) and at most the city - the riskiest as many as the force has attackers, those it could give back."""
    turns = max(1, strike_in) / max(1, horizon)
    worst = sorted((min(stake, stake * risk * turns) for stake, risk in bare), reverse=True)[:max(0, force)]
    return sum(worst)
