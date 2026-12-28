"""The production broker: which build each city should have.

Every candidate - a defender for a city that lacks one, a settler for a free site, a library - gets a present value in
shield equivalents (value.py) and is ranked by value per shield. The broker works on the names the city's build list
offers right now (`available`), so it never proposes something the city cannot build; an improvement the city
already has is not on the list at all.

Inertia: a city keeps its current build unless another is clearly better, and a switch between a unit and an
improvement (which costs half the stored shields in the game) is charged for that loss.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Callable, Iterable, Mapping, Sequence

from civ2bot.rulebook import Ability, Advance, AdvanceKey, Buildable, Domain, ImprovementKey, ImprovementType, UnitKey, UnitType
from civ2bot.rulebook import ImprovementKey as I
from civ2bot.city import CityTotals
from civ2bot.world import City, Improvement, Position, Government, Terrain
from .mood import RIOT_COST, CityMood, calming_worth
from .belief import Belief
from .knowledge import Knowledge, Role, UnitStats
from . import air, defence, operation, space
from . import intelligence, operations
from .defence import REINFORCE_REACH, Standing
from .operations import AGE_GUARD_WORTH, FREE_ROLES, RETIRE_RISK, holds_city, keep_worth, CARAVAN_SHIELDS, CONTEMPORARY_SHARE, DISBAND_SHARE, HELP_SHARE, CampaignNeed, Needs, StrikeDue, WonderHelp, settler_food, settler_site, expansion_premium
from .strategy import GrandStrategy, Posture
from civ2bot.production import build_category
from . import rapture, wonders
from .value import CITIZEN_YIELD, FOOD_ROW, GOLD_IN_SHIELDS, SURPLUS, Weights, annuity, citizen_worth, regrow_worth
from .citizens import growth_worth
from .prices import estimated_price

MARGIN = 0.25
MIN_RATIO = 0.05                     # a build worth less per shield than this is not worth starting
INDUSTRY_SEEN: "dict[Position, tuple[float, float, str]]" = {}
                                     # by city, at its last choose_build with a Factory on its list: the Factory's worth
                                     # per shield, the chosen build's and what that was (the "industry weighed" line;
                                     # program F1: no Factory in 66 cities, and why not was not logged)
SWITCH_LOSS = 0.5                    # share of the stored shields lost when switching between unit and improvement
TURN_BACK_FADE = 0.85                # H164: the shields a build's turn lost, charged to a turn back - a turn (half gone in
                                     # four; build_turn_back_cost)
HORIZON = 60                         # turns an improvement is valued over
POLLUTION_ADVANCES = (AdvanceKey.INDUSTRIALIZATION, AdvanceKey.AUTOMOBILE, AdvanceKey.MASS_PRODUCTION, AdvanceKey.PLASTICS)
POLLUTION_WORTH = 0.5             # a point of a city's pollution chance (a percent a turn): a polluted tile halves
                                  # its yields until engineers clean it, and every one warms the world
SLOW_RESEARCH_TURNS = 8.0         # turns an advance may take before science buildings are pushed ...
SCIENCE_PUSH_MAX = 2.0            # ... up to twice their worth (at sixteen turns an advance)
#: what a gold of upkeep costs more while the treasury runs into the red (`deficit` 1): every coin a new building
#: costs then is a coin the game sells something else for - b257 ran 30 to 90 gold a turn short at its highest
#: tax rate from turn 300, and went on building Colosseums and Cathedrals at a gold of upkeep a shield
UPKEEP_PRESS = 2.0
#: H84 (H79 refined, loop pass 361): the programme's share of a calming work counts up to this many times the work's
#: upkeep - it pays the keep and as much again, no more. At 1x the arm is inert while the luxury is not priced as
#: science (H41 off: `freed` 0), the share then never lifting a work above its upkeep
PROGRAMME_UPKEEP_CAP = 2.0
WONDER_SCORE = 0.1                   # shield equivalents per turn for the score a wonder brings: the score is a measure and
                                     # hardly a target, so it parts two builds alike and orders nothing by itself (at most
                                     # some 3 shields for a wonder of 200, a third of MIN_RATIO)
BARRACKS_SHARE = 0.5                 # barracks help only the guards built after them
UNDER_ATTACK = 0.4                   # risk of loss on the evidence at which a city builds for its own defence only
CARAVAN_REACH = 12                   # tiles a city sends a caravan to a wonder over
SAM_PER_SIZE = 0.8                   # a turn and a citizen, what a SAM battery is worth where enemy aircraft come near
PARATROOPERS = 2                     # paratroopers a campaign wants among its attackers
AIRPORT_PER_SIZE = 0.5               # ... and an Airport in a hub of the realm: defenders flown where they are needed
AIRPORT_REALM = 8                    # a realm this large, or on more than one landmass, wants its cities joined by air
AIRPORT_HUBS = 2                     # the largest cities of each landmass that get one
BOMBER_FLOOR = 40.0                  # the least a bomber for a war is worth, per unit of the campaign's force
FIGHTER_WORTH = 60.0                 # a fighter where enemy aircraft have been seen near our cities
CARRIER_PLACES = 8                   # the places of a transport that count towards a campaign's force
ATTACK_SCALE_CAP = 1.5               # H30: an attacker's share of its campaign's worth is scaled by its strength at most
                                     # this much (attack_scale)
EMPTY_CITY_GUARD = 40.0              # the least a guard for a city with nobody in it is worth (operations.FIRST_GUARD_WORTH)


class Purpose(Enum):
    """What a build is for; the needs it answers are counted against what other cities already build."""
    DEFEND = "defender"
    SETTLE = "settler for a new city"
    IMPROVE_LAND = "settler to improve the land"
    ATTACK = "attacker for the campaign"
    SHIP = "ship to explore the sea"
    CARRY = "transport for the campaign's force"
    ESCORT = "warship to escort the war ferries"
    EXPLORE = "explorer"
    LOOK = "agent to look inside a foreign city"
    BUY = "agent to buy a foreign city"
    WATCH = "agent to stand watch against foreign agents"
    HELP_WONDER = "caravan to help build a wonder"
    TRADE_ROUTE = "caravan for a trade route"
    AIR_STRIKE = "bomber for the war"
    AIR_DEFENCE = "fighter against enemy aircraft"
    SABOTEUR = "spy to go in for the walls of the campaign's city"   # H148 (strike_gain of a Spy)
    POOL = "attacker for the cluster's pool"   # H198 stage B (Needs.pool, pool.read)
    IMPROVEMENT = "improvement"


@dataclass(frozen=True)
class BuildChoice:
    item: Buildable
    value: float                     # present value in shield equivalents
    cost: int
    purpose: Purpose
    detail: str = ""
    city: Position | None = None     # the city a guard is built for (this one or a neighbour)
    bought_for: int = 0              # the gold its purchase was reckoned at, where buying it weighed in (`bought_now`)
    aim: Position | None = None      # the target of the further campaign an attacker is built for (None: the slot's)
    site: Position | None = None     # the site a settler is built for, where it was valued by one
    waited: float = 0.0              # the turns of its own building `value` is discounted over already: an improvement's
                                     # and a worker's from nothing, 0 for any other unit, whose worth is as it comes out

    @property
    def reason(self) -> str:
        return f"{self.purpose.value} {self.detail}".strip()

    @property
    def ratio(self) -> float:
        return self.value / max(1, self.cost)

    def once_done(self, discount: float) -> float:
        """What the build is worth the turn it stands: its value without the turns of its own building. A wonder's stays as
        reviewed: it is discounted on a clock of its own (wonders.worth), and another people may complete it first."""
        if isinstance(self.item, ImprovementType) and self.item.is_wonder:
            return self.value
        return float(self.value * discount ** -self.waited)


def delivery(distance: int, moves: int) -> float:
    """The turns an attacker built `distance` tiles from where it gathers takes to get there at its `moves` (S3): the
    discount counted one turn a tile, so a yard far off lost as much on an Armor as on a Musketeers. Over land only so
    far; carried over sea is the rest of S3."""
    return distance / max(1, moves)


def walks_in(belief: Belief, way: "Mapping[Position, tuple[float, int | None]] | None", staging: Position,
             at: Position) -> bool:
    """Whether a ground attacker built at `at` gets to the campaign without being carried: on the staging city's
    continent, or (program F6 (C), pass 587) where the campaign's way in (Needs.attack_way, bot.attack_ways) walks it
    from there with no voyage - a foothold taken on the target's own land, which was never offered an attacker for the
    city beside it while the staging port stood across the sea."""
    if belief.continent(staging) == belief.continent(at):
        return True
    e = way.get(at) if way is not None else None
    return e is not None and e[1] is None


def arrival(way: "Mapping[Position, tuple[float, int | None]] | None", at: Position, distance: int,
            moves: int) -> float | None:
    """The turns an attacker built at `at` takes to stand beside the campaign's city: by the timing's way in where it
    is reckoned (`way`, Needs.attack_way: operation.arrival_eta) - None where it does not get there within the
    timing's horizon, an attacker the timing would give no share and the allocator no task (h34c: Howitzers built
    for New Dublin, past the horizon by the timing's walk to the port, broken up as they were built) - else the
    straight `distance` (delivery)."""
    if way is None:
        return delivery(distance, moves)
    e = way.get(at)
    if e is None:
        return None
    eta = operation.arrival_eta(e[0], moves, e[1])
    return float(eta) if eta <= operation.HORIZON else None


def missed_strike(gain: float, turns: float, due: StrikeDue | None) -> float:
    """What an attacker built for a campaign adds to its assault, where the strike is timed (`due`): the whole of
    `gain` where it can stand beside the city by the strike - out of the city next turn at the soonest (bought now),
    then its way in (`turns`) - else only where that strike fails and the force goes again, at the chance it fails.
    The gain was reckoned as the strike with it among the force; a strike due before it is out is fought without
    it. Pass 204: of the bulk's campaign attacker orders where a strike was timed (P/K b720-b772), 82 of 136 came
    with that strike due this turn or the next - b721 s1 t392 six cities switched to Artillery (four at half their
    boxes) for a strike due that turn at odds 1.0, b766 s1 t443 Freight to Artillery for Sparta's strike that turn
    (taken t444, the Artillery broken up as it came out). A strike promised and not made (`due.believed` below 1:
    b766 s1 Lyons "strike in 1" for sixteen turns) is believed the less: what it would take, the less it is."""
    if due is None or max(1, math.ceil(turns)) <= due.turns:
        return gain
    return gain * (1.0 - due.taken * due.believed)


def timely(gain: float, w: Weights, turns: float, box: float, ready_in: int | None, idle: float = 0.0) -> float:
    """What an attacker built for a campaign is worth to the city weighing it: what it adds to the strike (`gain`)
    from the turn it stands beside the city (`turns`, its way in). H58 item 4 (`ready_in`, the turn the force wanted
    is there; None off the arm): from the turn the strike can use it, less its upkeep for the turns it would stand
    waiting once built (`box`, the turns its shields take) - an attacker is built just in time, and the yard's other
    builds go first meanwhile. b754 s1 ordered 35 Artillery with 18-19 of the 19-20 wanted waiting outside any
    campaign; 98 % of the campaign attacker orders of pass 198 came while every campaign read odds 0. H99 proto (rev
    3): `idle`, shields a turn of waiting costs beside the upkeep (Needs.idle_share of the unit's shields) - the
    arrivals converge, and a build that would idle many turns goes later unless later costs more."""
    if ready_in is None:
        return float(gain * w.shields * w.discount ** turns)
    early = max(0.0, ready_in - turns - box)
    return float(gain * w.shields * w.discount ** max(turns, ready_in)
                 - (operation.waiting_cost(turns, box, ready_in) + idle * early) * w.shields)


def _estimate_trade(city: City, belief: Belief) -> float:
    """The city's trade, estimated from its size (the city overview does not show it)."""
    return 1.0 + city.size * 1.2 + (1.0 if belief.is_coastal(city.position) else 0.0)


GREAT_WORKER = 0.25                  # what a worker from the city kept to grow great is worth, as a share: its citizen
                                     # is the one whose growth compounds there (settlement.great_city); it builds no settler
AQUEDUCT_SIZE = 8                    # the size a city exceeds only with an Aqueduct (RULES.TXT's)
SEWER_SIZE = 12                      # the size a city exceeds only with a Sewer System (RULES.TXT's, unchanged in play)
CITIZEN_FOOD = 2                     # what a citizen eats a turn (the city window's "Food" row: two a citizen)
SETTLER_TRIP = 8                     # turns a settler is about before it founds its city and its home stops feeding it


def freed_food(yields: "CityTotals | None", size: int, workers: int | None) -> float:
    """What the city's surplus gains when one of its citizens leaves with a settler or a worker: the two food he ate
    (Civilopedia, City Growth) less what he made - nothing where a specialist goes (the city keeps one past its worked
    tiles), else the food of a worked square on average, the city's own square counted (`yields.food_produced` over
    the workers and the centre; the game re-arranges the shrunk city itself). Unknown yields: nothing either way."""
    produced = yields.food_produced if yields is not None else None
    if produced is None:
        return 0.0
    working = size if workers is None else min(size, workers)
    if working < size:
        return float(CITIZEN_FOOD)
    return CITIZEN_FOOD - produced / (working + 1)


SETTLER_WAIT = 6                     # turns from a settler's shields to the city it founds
GROWTH_WAIT_UNREAD = 6               # the turns a city of one is counted to wait for its second citizen where its
                                     # surplus is not read
GROWTH_WAIT_MAX = 40                 # ... and at most, a city that does not grow


def growth_wait(city: City, yields: "CityTotals | None", shields_left: float) -> float:
    """The turns a settler from `city` waits for the citizen it takes beyond the turns its shields take: a city of
    one fills its food box to two first (Civilopedia, Settlers), at the surplus the city window shows - the shields
    made meanwhile. Counted at a flat six turns, a city of one at +1 food and three shields a turn was worth a settler
    as much as one at +3: b722's realm built its settlers from cities of one at +1, Rome among them, eleven cities at
    t150. Nothing for a city of two or more."""
    if city.size >= CITIZEN_COST_SIZE:
        return 0.0
    surplus = yields.food_surplus if yields is not None else None
    if surplus is None:
        return float(GROWTH_WAIT_UNREAD)
    if surplus <= 0:
        return float(GROWTH_WAIT_MAX)
    grow = max(0, FOOD_ROW * (city.size + 1) - city.food_stored) / surplus
    make = shields_left / max(1, city.shields_per_turn)
    return min(float(GROWTH_WAIT_MAX), max(0.0, grow - make))


def fed_share(yields: "CityTotals | None", stored: int, food: int, turns: float, freed: float = 0.0) -> float:
    """The share of a settler's or a worker's worth its home city can feed it for: the unit eats `food` a turn from
    the city's surplus (the city window's, after the units it feeds already), and where the surplus falls short the
    food box (`stored`) runs down and the game disbands the unit when it is empty (b172, King: 44 settlers and
    engineers lost to famine by turn 330). All of it while the box lasts `turns`; the part it lasts otherwise.
    `freed`: what the surplus gains as the unit's citizen leaves the city (`freed_food`). Unknown yields: all of it."""
    if yields is None or yields.food_surplus is None:
        return 1.0
    short = food - yields.food_surplus - freed
    if short <= 0:
        return 1.0
    lasts = max(0, stored) / short
    return min(1.0, lasts / turns)


def _of_its_day(guard: UnitStats, defenders: Sequence[UnitStats]) -> bool:
    """Whether a guard on the build list is of its day (H26): no siege engine, and at its share of the best there.
    Under a floor on the worth alone the cheapest guard won: Warriors and Cannon were built "for" cities at t350."""
    best = max((g.defense_value for g in defenders if not g.is_siege), default=0.0)
    return not guard.is_siege and guard.defense_value >= CONTEMPORARY_SHARE * best


def attack_scale(attack_value: float, per: float) -> float:
    """What an attacker's share of its campaign's worth is multiplied by for its strength (`attack_value / per`) -
    capped at ATTACK_SCALE_CAP (H30). Uncapped, a Howitzer (12 x 2 x 2 over 4) took twelve times its share: b525 s3
    valued one at 1891 for a campaign worth 408, b556 s1 at 17351, and walls, SAM batteries and the second guard a
    threatened city was asked for (worth 40-150) were changed for them."""
    return min(ATTACK_SCALE_CAP, attack_value / per)


def force_share(worth: float, short: int, whole: int) -> float:
    """An attacker's share of its campaign's worth where no assault is fought out (no strike_gain): the worth over the
    force it wants whole - `worth` being what the campaign brings with that force come (campaign.reconsider: the
    prospect of the force on hand and to come, at its odds) - not over the shortfall still left. Over the shortfall,
    as the other cities' builds took the want down (remaining_needs), the last attacker carried the whole campaign:
    b716 s1 t326 Corfinium valued Artillery at 1457 for Pompeii (kept at 498, wanted 7, its odds at the force on hand
    0.00) over an SDI Defense at ~280 and walls, while five counter campaigns took the yards for 30 turns."""
    return worth / max(1, short, whole)


def _may_guard(units: Iterable[UnitStats]) -> list[UnitStats]:
    """The ground units among `units` that can hold a city."""
    return [s for s in units if s.domain is Domain.GROUND and s.role in (Role.DEFENDER, Role.ATTACKER) and s.defense > 0]


@dataclass(frozen=True)
class GuardOffer:
    """A guard the city could build for a city that wants one (`at`), priced: `worth` what it takes off the risk of
    losing it, `keep` what the yard would pay for it over the time it stands (0 where nothing is charged), `value` what
    it is built at (`worth` less `keep`, or a floor). `refused`: it is worth less than breaking it up gives as it comes
    out, for its keep alone - it is not built."""
    guard: UnitStats
    at: Position
    city: str
    worth: float
    keep: float
    value: float
    refused: bool = False


def keep_charged(target: Standing, belief: Belief, needs: Needs) -> bool:
    """Whether one more guard in the city `target` is weighed against its keep: not one that replaces a guard that goes
    (`Needs.replacing`: the units stay as many), nor the first guard of a city nobody holds, nor in a city where no guard is
    given up for its keep (operations.allocate's veto: danger near it, or short of defence at RETIRE_RISK) or that is about
    to fall."""
    return not (target.position in needs.replacing or target.strength <= 0.0 or belief.threatened(target.position)
                or target.under_attack(UNDER_ATTACK) or (target.shortfall > 0 and target.risk() >= RETIRE_RISK))


def guard_keep(yard: Position, target: Standing, guard: UnitStats, belief: Belief, needs: Needs, w: Weights) -> float:
    """What a guard built in `yard` for the city `target` is charged for its keep - the price its break-up is credited
    (operations.keep_worth): nothing where the yard has free support left (`Needs.full_homes`) or the kind is free under
    the government, nor where it is not weighed against it (`keep_charged`). What it holds content by martial law pays
    its share."""
    free = belief.government is Government.FUNDAMENTALISM and Ability.FREE_UNDER_FUNDAMENTALISM in guard.abilities
    if yard not in needs.full_homes or free or not keep_charged(target, belief, needs):
        return 0.0
    return max(0.0, keep_worth(1.0, w) - needs.contents.get(target.position, 0.0))


def guard_offers(city: City, belief: Belief, w: Weights, needs: Needs, units: Mapping[UnitType, UnitStats],
                 standings: Mapping[Position, Standing] | None) -> list[GuardOffer]:
    """The guards the city could build for itself, or for a city nearby on the same continent: each worth what it takes
    off the risk of losing the city (defence.py), so a musketeer is weighed against two warriors by what each adds, not
    by number, less what its keep costs."""
    defenders = _may_guard(units.values())
    stand = standings.get(city.position) if standings is not None else None
    if not defenders or standings is None or stand is None:
        return []
    missing_here = needs.defenders.get(city.position, 0)
    if missing_here:
        target, walk = stand, 0
    else:                                             # the nearest city that still wants one
        here = belief.continent(city.position)
        nearby = [c for c in belief.world.cities if c.position != city.position and needs.defenders.get(c.position, 0) > 0
                  and belief.continent(c.position) == here and belief.distance(c.position, city.position) <= REINFORCE_REACH]
        if not nearby:
            return []
        other = min(nearby, key=lambda c: belief.distance(c.position, city.position))
        if (there := standings.get(other.position)) is None:
            return []
        target, walk = there, belief.distance(other.position, city.position)
    empty = missing_here and stand.strength <= 0.0
    out: list[GuardOffer] = []
    for guard in defenders:
        if needs.best_guard > 0.0 and not _of_its_day(guard, defenders):   # H26: a guard of another age is not built
            continue
        added = defence.strength_of(guard, target.ground, target.walls, horse=target.horse)
        # (H107's arm: the duel's worth where it is more - one more life against the assaults: further_worth)
        worth = target.further_worth(added) * w.discount ** walk * (1.0 if missing_here else 0.8)
        keep = guard_keep(city.position, target, guard, belief, needs, w)
        value, floored = worth - keep, False
        if empty:                                     # nobody inside: the first guard comes before anything else
            value = max(value, EMPTY_CITY_GUARD)
        if missing_here and city.position in needs.modernise and guard.kind == needs.modernise[city.position][0]:
            # H38: the kind that nets most there, worth what it takes off the chance of losing the city against
            # its threat, the shields its old guards give back and the keep they save - not a floor (one more unit's
            # keep is in it: defence.remedies)
            value, floored = max(value, needs.modernise[city.position][1]), True
        elif missing_here and city.position in needs.of_another_age:
            value, floored = max(value, AGE_GUARD_WORTH), True
        back = DISBAND_SHARE * guard.cost * w.shields
        if not missing_here and worth < back:
            # a guard for a neighbour worth less than its break-up: the allocator breaks it up as it comes out,
            # its place there outbid (b814 s1 Agrippina bought Riflemen "for Seleucia" every other turn at t421-426
            # and broke each up at 32; 7 of 32 built for a neighbour retired within a turn after d764f7a)
            continue
        # ... and one whose keep makes it so, the city's own too, but for the one under way: its box is in it, and it
        # is weighed on at what it is worth
        under_way = guard.kind == city.building and city.shields_stored > 0
        refused = keep > 0.0 and not floored and not under_way and value < back
        out.append(GuardOffer(guard, target.position, target.city, worth, keep, value, refused))
    return out


def guard_refused(offers: "Sequence[GuardOffer]") -> GuardOffer | None:
    """The guard its keep kept from being built: the best of `offers` before the keep, where none is left with it -
    none where one is offered still, or where it was not worth building before (MIN_RATIO)."""
    if not offers or any(not o.refused for o in offers):
        return None
    best = max(offers, key=lambda o: o.worth / max(1, o.guard.cost))
    return best if best.worth >= MIN_RATIO * best.guard.cost else None


def _unit_candidates(city: City, belief: Belief, strategy: GrandStrategy, needs: Needs,
                     units: Mapping[UnitType, UnitStats],
                     standings: Mapping[Position, Standing] | None = None,
                     yields: "CityTotals | None" = None, great: bool = False,
                     mood: "CityMood | None" = None) -> list[BuildChoice]:
    w = strategy.weights
    out: list[BuildChoice] = []
    ground = {n: s for n, s in units.items() if s.domain is Domain.GROUND}
    out += [BuildChoice(o.guard.kind, o.value, o.guard.cost, Purpose.DEFEND, f"for {o.city}", o.at)
            for o in guard_offers(city, belief, w, needs, units, standings) if not o.refused]
    here = belief.continent(city.position)
    # settlers for a free site (the city gives one of its people; at size 1 it waits until it has grown)
    settler = next((s for k in (UnitKey.SETTLERS, UnitKey.ENGINEERS) for s in units.values() if s.key is k), None)
    if settler is not None:
        eats = settler_food(belief.government)
        kept = GREAT_WORKER if great else 1.0
        workers = mood.workers if mood is not None and mood.size == city.size else None
        freed = freed_food(yields, city.size, workers)   # the citizen who leaves with it eats no more
        # ... and the settler under way with shields in its box where the count of settlers wanted is used up by what
        # the other cities build or fell since it was begun (`needs.settlers` 0 for this city): it stays in the
        # running at what the allocator would offer it as it comes out - the best open site no other city builds
        # for, after the walk, or else kept for the site to come (`needs.settler_kept`, the allocator's hold) - so
        # it is given up only for a build worth more with the box lost counted (the score, `switch_gain`), not
        # because the count went to another yard for a turn (b002 s1 Rome t404-406: Settlers at 69 for a site,
        # a Caravan at 8 the turn the plan's sites fell from 9 to 4, Settlers again the turn after)
        # (not where it is offered as one more worker: that worth is the allocator's too)
        begun = needs.settlers <= 0 and not (needs.workers > 0 and city.size >= 2) and city.shields_stored > 0 \
            and isinstance(city.building, UnitType) and city.building in units \
            and units[city.building].role is Role.SETTLER
        if begun and isinstance(city.building, UnitType):
            settler = units[city.building]
        if (needs.settlers > 0 or begun) and not great:
            # a city of one must grow before the settler leaves: the turns the growth takes beyond the shields
            growth = growth_wait(city, yields, to_pay(settler.kind, settler.cost, city))
            sent = settler_site(belief, city.position, needs.open_sites, settler.moves)
            if sent is None and begun:
                site, trip = None, float(SETTLER_TRIP)
                wait = growth
                founded = needs.settler_kept * w.discount ** growth
                detail = "kept for a site to come, its box in it"
            elif sent is not None:
                # the site it would be sent to (operations.settler_site): the city founded there as the allocator
                # values it for a settler - the site's own gain on the land's clock, the realm's premium - after the
                # walk from this city, and the growth it waits for. So the city near a good site builds its settler
                # and none is built for a site that is poor or far: at one flat price a city ten moves from the
                # only site left valued its settler as the city beside it did
                site, there, trip = sent
                wait = trip + growth
                founded = there * w.discount ** growth
                detail = f"at {site.position}"
            else:
                # no site known on this city's land (the need is for land still hidden, or across the sea): a young
                # city yields about a third of a grown one
                site, trip = None, float(SETTLER_TRIP)
                wait = SETTLER_WAIT + growth
                founded = annuity(20.0 * 0.3 * w.expansion, w.discount, start_in=wait, horizon=HORIZON,
                                  left=w.turns_left) * expansion_premium(len(belief.world.cities))
                detail = ""
            # ... less the citizen the city gives for it: its yield until the city has grown it back - a box of food at
            # the size it falls to, at the surplus it has (b213: 66 cities of two, each giving its citizens away as
            # fast as it grew them, 140 citizens at turn 250 on Chieftain)
            surplus = max(1, yields.food_surplus or 1) if yields is not None else 2
            citizen = regrow_worth(city.size, w.discount, surplus, start_in=wait, left=w.turns_left) * w.shields
            worth = founded - citizen
            out.append(BuildChoice(settler.kind, worth * fed_share(yields, city.food_stored, eats, max(1.0, trip), freed),
                                   settler.cost, Purpose.SETTLE, detail,
                                   site=site.position if site is not None else None))
        if needs.workers > 0 and city.size >= 2:      # also while expanding: some settlers are held back for work
            # what the next worker adds to the work in hand over the forecast (operations: improvements.worker_gains),
            # from the turn it is built - an engineer where the city can build one, working twice as fast
            worker = next((s for s in units.values() if s.key is UnitKey.ENGINEERS), settler)
            per_turn_shields = max(1, city.shields_per_turn or city.size)
            ready = w.discount ** (worker.cost / per_turn_shields)
            worth = needs.worker_gains[0] * ready if needs.worker_gains else \
                annuity(1.5 * w.food, w.discount, start_in=4, horizon=HORIZON, left=w.turns_left)
            # (a worker is fed by its home city for as long as it works: over the forecast's horizon)
            worth *= kept * fed_share(yields, city.food_stored, eats, HORIZON, freed)
            out.append(BuildChoice(worker.kind, worth, worker.cost, Purpose.IMPROVE_LAND,
                                   waited=worker.cost / per_turn_shields if needs.worker_gains else 0.0))
    # H198 stage B: the attacker for the cluster's pool where it is short, in the city the pool reading chose - at
    # the next unit's relief less its upkeep; its shields are the build's cost (pool.read)
    if (offer := needs.pool.get(city.position)) is not None and offer.kind in units and offer.worth > 0.0:
        out.append(BuildChoice(offer.kind, offer.worth, units[offer.kind].cost, Purpose.POOL,
                               f"at {offer.hub}", offer.hub))
    # attackers for a campaign, from cities on the staging city's continent
    gains = {n: g for n, g in needs.strike_gain.items() if g > 0 and n in units}
    if needs.attackers > 0 and needs.staging is not None and gains:
        # what each kind adds to the assault fought out (strike.py) - the artillery where the walls stand, the
        # bomber where the SAM battery does not, the cheap one to walk in once enough are there: the force's
        # make-up chosen by what it does to the chance of taking the city, per shield
        d = belief.distance(city.position, needs.staging)
        for n, gain in gains.items():
            st = units[n]
            if st.domain is Domain.GROUND and not walks_in(belief, needs.attack_way, needs.staging, city.position):
                continue                                  # it would have to be carried
            turns = arrival(needs.attack_way, city.position, d, st.moves) if st.domain is Domain.GROUND \
                else delivery(d, st.moves)
            if turns is None:
                continue                                  # the timing would not count it: no share, no task
            out.append(BuildChoice(n, timely(missed_strike(gain, turns, needs.strike_due), w, turns,
                                             to_pay(n, st.cost, city) / max(1, city.shields_per_turn or 1),
                                             needs.ready_in, needs.idle_share * st.cost),
                                   st.cost, Purpose.AIR_STRIKE if st.domain is Domain.AIR
                                   else Purpose.SABOTEUR if st.role is Role.DIPLOMAT else Purpose.ATTACK))
    elif needs.attackers > 0 and needs.staging is not None \
            and walks_in(belief, needs.attack_way, needs.staging, city.position):
        strikers = [s for s in ground.values() if s.role is Role.ATTACKER]
        if strikers:
            best_attacker = max(strikers, key=lambda s: (s.attack_value / s.cost ** 0.5, s.attack, -s.cost))
            d = belief.distance(city.position, needs.staging)
            turns = arrival(needs.attack_way, city.position, d, best_attacker.moves)
            v = missed_strike(force_share(needs.campaign_value, needs.attackers, needs.campaign_force), turns,
                              needs.strike_due) * 1.5 * w.shields * w.discount ** turns if turns is not None else 0.0
            scale = attack_scale(best_attacker.attack_value, 4.0)
            if v > 0.0:
                out.append(BuildChoice(best_attacker.kind, v * scale, best_attacker.cost,
                                       Purpose.ATTACK))
            # a few paratroopers among them: they drop beside the target from a city within their reach (bot.py), past
            # the rivers, hills and zones of control an attacker walks through
            para = next((s for s in units.values() if Ability.PARADROPS in s.abilities), None)
            if para is not None and v > 0.0 and sum(1 for u in belief.world.units if u.kind == para.kind) < PARATROOPERS:
                out.append(BuildChoice(para.kind, v * scale, para.cost, Purpose.ATTACK,
                                       "to drop beside the target"))
    # S2: the further campaigns' attackers, each from the cities of its staging city's continent, by what one more
    # adds to its assault where that is fought out, else by its worth over the force it wants whole (force_share)
    for cn in needs.campaigns:
        if cn.attackers <= 0 or not walks_in(belief, cn.way, cn.staging, city.position):
            continue
        d = belief.distance(city.position, cn.staging)
        side_gains = {n: g for n, g in cn.strike_gain.items() if g > 0 and n in ground}
        if side_gains:
            for n, gain in side_gains.items():
                turns = arrival(cn.way, city.position, d, ground[n].moves)
                if turns is None:
                    continue
                out.append(BuildChoice(n, timely(missed_strike(gain, turns, cn.strike_due), w, turns,
                                                 to_pay(n, ground[n].cost, city) / max(1, city.shields_per_turn or 1),
                                                 cn.ready_in, needs.idle_share * ground[n].cost),
                                       ground[n].cost, Purpose.ATTACK, f"for {cn.target}", aim=cn.target))
        else:
            strikers = [s for s in ground.values() if s.role is Role.ATTACKER]
            if strikers:
                pick = max(strikers, key=lambda s: (s.attack_value / s.cost ** 0.5, s.attack, -s.cost))
                turns = arrival(cn.way, city.position, d, pick.moves)
                if turns is None:
                    continue
                v = missed_strike(force_share(cn.value, cn.attackers, cn.force), turns, cn.strike_due) \
                    * 1.5 * w.shields * w.discount ** turns
                out.append(BuildChoice(pick.kind, v * attack_scale(pick.attack_value, 4.0), pick.cost, Purpose.ATTACK,
                                       f"for {cn.target}", aim=cn.target))
    # the air arm: bombers for a war with a campaign, fighters against enemy aircraft seen near our cities
    fliers = [s for s in units.values() if s.domain is Domain.AIR and s.attack > 0 and not s.is_missile
              and s.fuel is not None]
    strikers = [s for s in fliers if not s.attacks_air]
    if needs.bombers > 0 and strikers:
        bomber = max(strikers, key=lambda s: (s.attack_value / s.cost ** 0.5, s.fuel or 0, -s.cost))
        v = max(BOMBER_FLOOR, force_share(needs.campaign_value, needs.attackers + needs.bombers,
                                          needs.campaign_force + needs.bombers)) * 1.5 * w.shields
        out.append(BuildChoice(bomber.kind, v * attack_scale(bomber.attack_value, 12.0), bomber.cost,
                               Purpose.AIR_STRIKE))
    interceptors = [s for s in fliers if s.attacks_air]
    if needs.fighters > 0 and interceptors:
        fighter = max(interceptors, key=lambda s: (s.attack_value / s.cost ** 0.5, -s.cost))
        out.append(BuildChoice(fighter.kind, FIGHTER_WORTH * w.security, fighter.cost, Purpose.AIR_DEFENCE))
    # transports for a campaign's force across the sea, from a port on the staging port's seas: worth the share of the
    # campaign its places carry - valued as a ship to explore the sea (25), the last resort's one Transport was
    # switched away to Engineers and bought ten turns late, the force waiting at the port (replay3b237)
    if needs.carriers > 0 and needs.staging is not None and belief.seas_at(city.position) & needs.carrier_seas:
        holds = [s for s in units.values() if s.role is Role.SHIP and s.hold > 0
                 and Ability.STAYS_NEAR_LAND not in s.abilities]
        if holds:
            carrier = max(holds, key=lambda s: (min(s.hold, CARRIER_PLACES) * s.moves / s.cost, -s.cost))
            per_place = force_share(needs.campaign_value, needs.attackers + needs.carriers * CARRIER_PLACES,
                                    needs.campaign_force + needs.carriers * CARRIER_PLACES)
            sail = belief.distance(city.position, needs.staging) / max(1, carrier.moves)
            out.append(BuildChoice(carrier.kind, per_place * min(carrier.hold, CARRIER_PLACES) * w.shields
                                   * w.discount ** sail, carrier.cost, Purpose.CARRY))
    # a warship to sail stacked with the war ferries and defend them, from a port on their seas: worth what it saves
    # of the lifts' cargo and ships against the raiders seen near the crossing, net of itself lost with the stack and
    # its keep (convoy.best_offer, bot.escort_needs) - the kind the reckoning chose; the sail to the port discounted
    if needs.escorts > 0 and needs.escort_kind is not None and needs.escort_kind in units \
            and belief.seas_at(city.position) & needs.escort_seas:
        # a warship already in the box stays the yard's escort whatever kind the crossings read best this turn (a
        # unit-to-unit switch keeps the box but adds the dearer kind's shields: h601a Veii AEGIS → Battleship t411,
        # due in 20); priced at the build's turns left and the sail to the nearest crossing's port, so a slow yard's
        # escort, due after the lifts have sailed, is worth less than a fast one's (h601a t412: "Battleship at Veii
        # due in 20 ... saved 512 vs delay 4230")
        under_way = units.get(city.building) if isinstance(city.building, UnitType) else None
        escort = under_way if under_way is not None and city.shields_stored > 0 and _escort_able(under_way) \
            else units[needs.escort_kind]
        due = escort_turns(city, escort.cost, escort.kind == city.building,
                           escort_sail(belief, city.position, needs.escort_ports, escort.moves))
        out.append(BuildChoice(escort.kind, needs.escort_worth * w.discount ** due, escort.cost, Purpose.ESCORT))
    # a ship to explore the sea, from a port
    if needs.ships > 0 and (belief.seas_at(city.position) & needs.open_seas or not needs.open_seas
                            and belief.seas_at(city.position)):
        boats = sorted((s for s in units.values() if s.role is Role.SHIP
                        and (belief.seas_at(city.position) & needs.coastal_seas
                             or Ability.STAYS_NEAR_LAND not in s.abilities)),
                       key=lambda s: (s.hold == 0, s.cost, -s.moves))
        if boats:
            worth = (60.0 if belief.isolated else 25.0) * w.expansion
            # (H67 (d): under bloodlust the search for the rivals' cities we have not seen - needs.finding)
            # ... less, for a ship that can attack, what its city pays in unhappiness while it is out under a
            # republic or a democracy (needs.weary_away: the allocator's own charge on the task it would be given -
            # c001's Caravels built "to explore the sea" at 32 and offered the sea at -107 to -162): the hull that
            # costs no mood where there is one, none where the exploring is not worth the mood
            weary_cost = needs.weary_away.get(city.position, 0.0)
            hull = min(boats, key=lambda s: weary_cost if s.attack > 0 else 0.0)   # (the first of the order at a tie)
            net = max(worth, needs.finding) - (weary_cost if hull.attack > 0 else 0.0)
            if net > 0.0:
                out.append(BuildChoice(hull.kind, net, hull.cost, Purpose.SHIP))
    # an agent to walk into a foreign city and count what the map does not show
    # (H132, `needs.hidden`: worth the errand the one built here would be offered, `needs.errands` - the look or the
    # embassy after its walk; the flat price only where no city of ours has one in its walk, the embassy overseas)
    if needs.agents > 0 and (needs.hidden is None or not needs.errands or city.position in needs.errands):
        agents = sorted((s for s in ground.values() if s.role is Role.DIPLOMAT), key=lambda s: s.cost)
        if agents:
            out.append(BuildChoice(agents[0].kind, needs.errands.get(city.position,
                                                                     intelligence.AGENT_COST * 1.5 * w.security),
                                   agents[0].cost, Purpose.LOOK))
    # an agent to stand watch in a city of ours: what it stops there and what it may do later (operations.watch_worth)
    # (needs.watch: per city of ours, what one built there is kept for - the realm's best watch elsewhere was built
    # for in b648's Gordion and retired as it came out, a Spy a turn)
    if needs.watch.get(city.position, 0.0) > 0.0:
        agents = sorted((s for s in ground.values() if s.role is Role.DIPLOMAT), key=lambda s: s.cost)
        if agents:
            out.append(BuildChoice(agents[0].kind, needs.watch[city.position], agents[0].cost, Purpose.WATCH))
    # an agent to buy a city with the gold at hand (operations.buyable_cities): a city for its price is cheaper than
    # a siege, and a treasury of 20000 at peace bought nothing (b185); built only in a city from which the one built
    # can walk to a city worth buying net of its bribe (needs.buy, per city of ours: b649 s1 bought 48 Diplomats on
    # the wrong landmass)
    if needs.buyers > 0 and needs.buy.get(city.position, 0.0) > 0.0:
        # a spy first: it is offered more of the ways to pay, and walks away from more of them
        agents = sorted((s for s in ground.values() if s.role is Role.DIPLOMAT),
                        key=lambda s: (s.kind.key is not UnitKey.SPY, s.cost))
        if agents:
            out.append(BuildChoice(agents[0].kind, needs.buy[city.position], agents[0].cost, Purpose.BUY))
    # a caravan for a wonder under way in another city on the continent: its shields go into the wonder, worth what
    # a shield of the wonder is worth there, less the walk
    if needs.wonders:
        traders = sorted((s for s in ground.values() if s.role is Role.TRADER), key=lambda s: s.cost)
        reach = [(c, h) for c, h in needs.wonders.items() if c != city.position and belief.continent(c) == here
                 and belief.distance(c, city.position) <= CARAVAN_REACH]
        if traders and reach:
            trader = traders[0]
            best = max(reach, key=lambda ch: ch[1].per_shield * w.discount ** belief.distance(ch[0], city.position))
            trip = belief.distance(best[0], city.position) / max(1, trader.moves)
            out.append(BuildChoice(trader.kind, trader.cost * best[1].per_shield * HELP_SHARE * w.discount ** trip,
                                   trader.cost, Purpose.HELP_WONDER, f"for the wonder in {best[0]}"))
    # a caravan for a trade route of this city's own, worth what the best route it could set up is worth (trade.py:
    # the payment on arrival and the route's trade for years, the walk counted)
    route = needs.trade_routes.get(city.position)
    if route is not None:
        traders = sorted((s for s in ground.values() if s.role is Role.TRADER), key=lambda s: s.cost)
        if traders:
            out.append(BuildChoice(traders[0].kind, route.worth, traders[0].cost, Purpose.TRADE_ROUTE,
                                   f"to {route.partner}"))
    # an explorer: one that explores for good - an Explorer, or an agent, which walks two tiles a turn past every zone
    # of control - before the cheapest guard, which its city calls back the turn after (H132, `needs.hidden`): the one that explores for good is built for an open frontier of the city's land no
    # explorer is at, worth what the land it would open is taken to hold after the walk (operations.explore_worth:
    # the allocator's offer to the one built) and, for an agent, the errand or the watch it would then be kept for,
    # the walk out and back later; the kind worth most, the cheaper at a tie. Each further one built is offered the
    # next frontier (`remaining_needs`), and none where the map is known.
    # ... and where no frontier pays for one, none is built at the flat price either: a guard explores only for a
    # realm with neither kind to build.
    # (H204, folded in: a city exposed with its own guard asked leaves the realm's share of the hidden to a safe yard -
    # realm_share_elsewhere)
    scout = scout_choice(city.position, needs, ground, w,
                         standings is not None and realm_share_elsewhere(city.position, needs, standings))
    priced = needs.hidden is not None and any(s.role in (Role.EXPLORER, Role.DIPLOMAT) for s in ground.values())
    if scout is not None:
        out.append(scout)
    elif needs.explorers > 0 and not priced:
        scouts = sorted((s for s in ground.values() if s.role is Role.EXPLORER),
                        key=lambda s: (s.cost, s.kind.name)) or \
            sorted(_may_guard(units.values()), key=lambda s: s.cost)
        if scouts:
            out.append(BuildChoice(scouts[0].kind, GUARD_SCOUT_WORTH * w.expansion, scouts[0].cost, Purpose.EXPLORE))
    return out


GUARD_SCOUT_WORTH = 25.0             # a guard built to explore, by the posture's expansion: the land's nearest edge, until it is called home


def exposed_yard(at: Position, needs: Needs, standings: Mapping[Position, Standing]) -> bool:
    """Whether the city at `at` is exposed (H204) - a guard of its own still asked (`needs.defenders`) where its whole
    pressure's risk (`Standing.risk`: the latent and unseen counted, not the evidence alone `under_attack` reads)
    stands at UNDER_ATTACK or more."""
    st = standings.get(at)
    return st is not None and needs.defenders.get(at, 0) > 0 and st.risk() >= UNDER_ATTACK


def realm_share_elsewhere(at: Position, needs: Needs, standings: Mapping[Position, Standing]) -> bool:
    """Whether the realm's share of what the hidden land holds (`operations.explore_worth`'s `brake x found`:
    the peoples not met, their embassies, the rivals' search) belongs to another yard than `at`: the city is exposed
    (exposed_yard) and another city of ours with an open frontier of its own (`needs.scouts`) is not. That share is
    the realm's, not one window's: offered whole to whichever city reviews first, a scout outbid a border city's own
    guard by an order of magnitude (VM2's L123/L124: Salamanca, risk 0.45-0.52 with a guard asked, chose a Spy at
    849 / 30 = 28 a shield, 960 of it `brake x found`, against its Mech. Inf. at 3.6-4.7 - and fell; the round's bulk,
    pass 212: 96 explorers chosen in cities at risk short of their guards, median 18 a shield, the guards beside them
    3.3). Where a safe yard can build the scout, the exposed one is offered only what its own frontier opens."""
    return exposed_yard(at, needs, standings) and any(
        c != at and spots and not exposed_yard(c, needs, standings) for c, spots in needs.scouts.items())


def scout_choice(city: Position, needs: Needs, units: Mapping[UnitType, UnitStats], w: "Weights",
                 realm_elsewhere: bool = False) -> BuildChoice | None:
    """The unit a city builds to explore for good, and what it is worth (H132): for the best open frontier of the
    city's land (`needs.scouts`), each kind at `operations.explore_worth` after its walk - an agent with what it is
    kept for afterwards beside (`needs.errands`, `needs.watch`: the allocator's offers to it, put off by the walk out
    and back). None for a Needs without the hidden land reckoned, with no frontier left for this city, with neither kind to build, or where the one
    built would be worth no more than broken up (c001b s2's Telloh built one at 9 for a frontier 11 turns off and
    broke it up as it came out). `realm_elsewhere` (H204, realm_share_elsewhere): the realm's share of the hidden is a
    safe yard's - this city is offered the land its frontier opens alone (no brake on its share)."""
    spots = needs.scouts.get(city, ())
    if needs.hidden is None or not spots:
        return None
    spot = spots[0]
    brake = 0.0 if realm_elsewhere else operations.agent_brake(needs.agents_have, needs.agents_wanted)
    best: tuple[float, int, str, UnitStats] | None = None
    for st in units.values():
        if st.role not in (Role.EXPLORER, Role.DIPLOMAT):
            continue
        agent = st.role is Role.DIPLOMAT
        walk = spot.tiles / max(1, st.moves)
        worth = (spot.plain + operations.explore_worth(spot.opened, needs.hidden, w, st.moves, agent, brake)) \
            * w.discount ** walk
        if agent:
            worth += max(needs.errands.get(city, 0.0), needs.watch.get(city, 0.0)) * w.discount ** (2 * walk)
        if best is None or (-worth, st.cost, st.kind.name) < (-best[0], best[1], best[2]):
            best = (worth, st.cost, st.kind.name, st)
    if best is None or best[0] <= DISBAND_SHARE * best[1] * max(1.0, w.shields):
        # (worth less after this city's walk than broken up as it comes out, by the allocator's measure or by the
        # review's own - `_broken_up`: one chosen between the two was given up at the next review, c001b s1 Veii at 14)
        return None
    return BuildChoice(best[3].kind, best[0], best[1], Purpose.EXPLORE, f"for the land beyond {spot.spot}")


PLANT_ADVANCES = frozenset({AdvanceKey.REFINING, AdvanceKey.ELECTRONICS})   # a Power or a Hydro Plant to be had
PLANT_STEP_SHARE = 0.5               # the share of a plant's own net gain a Factory is credited with: the step it opens,
                                     # a build and a while later


def factory_gain(made: float, w_shields: float, upkeep_gold: float, plant_upkeep: "int | None",
                 built: "frozenset[ImprovementKey]") -> float:
    """What a Factory adds a turn before its own upkeep: a quarter of the city's shields over the work's years (`made`:
    today's as the city grows - the other works' `grows` - and under H50 the land plan's mines and railroads on its
    tiles, `industry_ahead`), the step it opens to a plant - a quarter more, net of the plant's upkeep
    (`plant_upkeep`; None where no plant can be had), at PLANT_STEP_SHARE - less the pollution the shields beyond
    twenty bring (`pollution`, POLLUTION_WORTH a point; `built`: the works that clean it). b581: one Factory in 57
    cities - the size gate, no growth, no plant and no pollution in its worth, its upkeep of 4 against a quarter of
    today's shields."""
    gain = made * 0.25 * w_shields
    if plant_upkeep is not None:
        gain += PLANT_STEP_SHARE * max(0.0, made * 0.25 * w_shields - plant_upkeep * upkeep_gold)
    return gain - added_smoke(made, 1.25, built) * POLLUTION_WORTH


def added_smoke(made: float, factor: float, built: "frozenset[ImprovementKey]") -> float:
    """The pollution points a work multiplying the city's `made` shields by `factor` adds (`pollution`)."""
    before, _ = pollution(round(made), 0, frozenset(), built)
    after, _ = pollution(round(made * factor), 0, frozenset(), built)
    return after - before


def industry_ahead(shields_now: float, grows: float, land_shields: float) -> float:
    """The city's shields a turn over the works' years (H50): today's as the city grows (`grows`, the other works'
    measure) and what the land plan's workers add on its tiles (`land_shields`, improvements.shields_to_come). A
    Factory, a plant, a Manufacturing Plant and the ship's yard multiply these, not today's: b677 s1's cities made
    3-4 shields at t300 with the hills unmined, and a Factory priced on today's never paid its upkeep of 4."""
    return shields_now * grows + max(0.0, land_shields)


def pollution(shields: int, size: int, known: "frozenset[Advance] | set[Advance]", built: "frozenset[ImprovementKey]") \
        -> tuple[float, float]:
    """The city's pollution chance in points (a percent a turn), as the smokestacks of its window show it, in two
    parts: from production - the shields beyond twenty, a Hydro or Nuclear Plant halving them, a Solar Plant
    sparing them all, a Recycling Center two thirds - and from the people: a quarter of a point a citizen for each
    of Industrialization, Automobile, Mass Production and Plastics known, none with a Mass Transit. (b064: a realm
    of 283 citizens cleaned 699 tiles and had 85 cities polluted in fifty turns, its Mass Transits begun after.)"""
    smoke = float(max(0, shields - 20))
    if I.SOLAR_PLANT in built:
        smoke = 0.0
    elif I.HYDRO_PLANT in built or I.NUCLEAR_PLANT in built:
        smoke *= 0.5
    if I.RECYCLING_CENTER in built:
        smoke /= 3
    learnt = {a.key for a in known}
    soot = 0.0 if I.MASS_TRANSIT in built else size * 0.25 * sum(1 for a in POLLUTION_ADVANCES if a in learnt)
    return smoke, soot


def _farmland(city: City, belief: Belief) -> int:
    """Farmland tiles in the city's radius, as the map shows them."""
    return sum(1 for p in belief.world.map.city_radius(city.position)
               if (t := belief.tile(p)) is not None and Improvement.FARMLAND in t.improvements)


FARMLAND_TO_COME = 0.5               # an irrigated tile's share of a farmland's worth to a Supermarket: the work to come


def _irrigated(city: City, belief: Belief) -> int:
    """Irrigated tiles (not yet farmland) in the city's radius, as the map shows them."""
    return sum(1 for p in belief.world.map.city_radius(city.position)
               if (t := belief.tile(p)) is not None and Improvement.IRRIGATION in t.improvements
               and Improvement.FARMLAND not in t.improvements)


RADIUS_TILES = 20                    # the tiles a city's citizens can work besides its own


def ocean_worked(city: City, belief: Belief, size: float | None = None) -> float:
    """The ocean tiles the city's citizens work, reckoned from the map: its ocean share of the radius times its size,
    no more than the ocean there is - what an Offshore Platform adds a shield to (the Civilopedia). Program F1: b1113
    s1's radii were 44 % ocean (its rivals' 29-35 %), worked at no shield at all, and the Platform was valued at
    `size * 0.3` from size 10. `size`: the size the city is reckoned at (its own by default)."""
    ocean = sum(1 for p in belief.world.map.city_radius(city.position)
                if p != city.position and (t := belief.tile(p)) is not None and t.terrain is Terrain.OCEAN)
    return min(float(ocean), (city.size if size is None else size) * ocean / RADIUS_TILES)


def _airport_hub(city: City, belief: Belief) -> bool:
    """Whether the city is one of the AIRPORT_HUBS largest of its landmass in a realm that spans more than one, or has
    AIRPORT_REALM cities: where an airport joins the realm."""
    cities = belief.world.cities
    lands = {belief.continent(c.position) for c in cities}
    if len(cities) < AIRPORT_REALM and len(lands) < 2:
        return False
    here = belief.continent(city.position)
    same = sorted((c for c in cities if belief.continent(c.position) == here), key=lambda c: (-c.size, c.name))
    return city.position in {c.position for c in same[:AIRPORT_HUBS]}


SDI_STACK = 3                        # attackers in a city from which its guards and they are priced as a stack an
                                     # SDI Defense shields (sdi_worth): what a nuclear strike goes for
STAGED_SHARE = 0.5                   # the share of a war ferry's service its port holds a loaded stack (sdi_terms'
                                     # `staged`; a doubted constant: the lifts load there, sail and come back)


def sdi_worth(belief: Belief, at: Position, security: float, shielded: frozenset[Position],
              staged: Mapping[Position, float] | None = None) -> float:
    """What an SDI Defense at `at` spares a turn: the nuclear strikes to be expected (air.nuclear_rate) times what
    each takes besides the fall (defence.strike_loss) on every city of ours under its shield - itself and those
    within air.SDI_RADIUS - but those another SDI Defense covers already (`shielded`: our cities that hold one).
    Counted on the city alone, a shield over three cities was valued as one. `staged`: the war ferries' ports and
    the shields of the lifts they load there (sdi_terms)."""
    terms = sdi_terms(belief, at, security, shielded, staged)
    return terms.powers + terms.sighted + terms.stack


@dataclass(frozen=True)
class SdiTerms:
    """What an SDI Defense spares a turn (sdi_worth), by its parts: the powers' strikes shared among the cities they
    reach (`powers`), the nuclear weapons sighted near (`sighted`, gone with the sighting), the stacks of attackers
    inside or loaded there by a war ferry over its service (`stack`) - and the cities under its shield where strikes
    are expected (`cities`)."""
    powers: float
    sighted: float
    stack: float
    cities: int


def sdi_terms(belief: Belief, at: Position, security: float, shielded: frozenset[Position],
              staged: Mapping[Position, float] | None = None) -> SdiTerms:
    """sdi_worth's parts (SdiTerms). `staged`: for each port a war ferry serves, the shields of the ship and the lift
    it loads there (bot.staged_stacks) - priced at STAGED_SHARE of the striker's whole rate over the city's while the
    ferry serves it, not only on the turns the lift stands inside: h602d Cyrene (52,82) ordered an SDI at t451 at a
    stack worth 103 a turn and gave it up at t458, the stack 0 as the lift sailed, 19 of 42 shields lost; h603c the
    same at t433-444 (110 → 0, for a University worth 21). A port of 2-4 shields never finished one."""
    powers = sighted = stack = 0.0
    cities = 0
    for c in belief.world.cities:
        if belief.distance(c.position, at) > air.SDI_RADIUS or air.sdi_covered(c.position, shielded, belief.distance):
            continue
        seen, shared = air.nuclear_rate_parts(belief, c.position)
        rate = seen + shared
        if rate > 0.0:
            cities += 1
            inside = [g for u in belief.defenders_at(c.position) if (g := belief.stats(u)) is not None]
            loss = defence.strike_loss(c.size, security, sum(float(g.cost) for g in inside))
            powers += shared * loss
            sighted += seen * loss
            here = sum(float(g.cost) for g in inside) if sum(1 for g in inside if g.role is Role.ATTACKER) >= SDI_STACK \
                else 0.0
            lifts = STAGED_SHARE * (staged or {}).get(c.position, 0.0)
            if here > 0.0 or lifts > 0.0:
                # a stack of attackers in it is struck at the striker's whole rate, not the city's share by size
                # (air.stack_strike_rate): h586a t426 a nuclear strike on the foothold (28,38) took 11 units and the
                # city, h586b t429-430 18, h586d t433 13 - the campaigns' attackers 14-15 → 2-4 in ten turns
                stack += max(0.0, air.stack_strike_rate(belief, c.position) - rate) * max(here, lifts)
    return SdiTerms(powers, sighted, stack, cities)


@dataclass(frozen=True)
class GateGrowth:
    """H185 (given on its arm): what prices the Aqueduct of a city standing at its gate by the citizens it lets in -
    the Sewer System's gate (the rulebook's), and the turns until the realm's next burst of celebration may begin
    (None where none can: a government that does not celebrate, a posture that runs none)."""
    sewer_size: int = SEWER_SIZE
    burst_in: float | None = None


def gate_aqueduct(size: int, surplus: int | None, w: Weights, land_discount: float, gate: GateGrowth,
                  mood: "CityMood | None" = None) -> tuple[float, float]:
    """H185: the Aqueduct of a city at its gate (the size it cannot pass without one) priced by the citizens it lets
    in, as (a turn's worth, a lump): the food surplus the gate throws away each turn at what it would grow
    (citizens.growth_worth on the city's citizen to the Sewer's gate, on its land's discount, as a Harbour's food is
    priced), and the citizens the realm's next burst would grow past the gate (rapture.past_the_gate), discounted to
    the burst. Off the arm the Aqueduct is a flat 2 x CITIZEN_YIELD a turn whatever the city wastes: b037 t250-300 had
    10.8 cities capped on average, 26 at t260, and ranked the Aqueduct (value 8-37) under a Bank (11-96)."""
    grown = 0.0
    if surplus is not None and surplus > 0:
        citizen = citizen_worth(size, gate.sewer_size, land_discount, surplus, left=w.turns_left) \
            if land_discount > 0 else 0.0
        grown = surplus * growth_worth(size, CITIZEN_YIELD, False, citizen)
    lump = 0.0
    if gate.burst_in is not None:
        lump = rapture.past_the_gate(size, gate.sewer_size, w, mood, surplus=surplus) \
            * w.discount ** max(0.0, gate.burst_in)
    return grown, lump


def _improvement_candidates(city: City, belief: Belief, strategy: GrandStrategy, available: frozenset[Buildable],
                            knowledge: Knowledge, unhappy: bool,
                            standings: Mapping[Position, Standing] | None = None,
                            realm: "wonders.Realm | None" = None,
                            known: frozenset[Advance] = frozenset(),
                            yields: "CityTotals | None" = None, mood: "CityMood | None" = None, rate: int = 0,
                            short: bool = False, deficit: float = 0.0,
                            fortify: "Mapping[Position, tuple[ImprovementKey, float]] | None" = None,
                            race_shield: float = 0.0,
                            race_turns: float = 0.0, palace: float = 0.0, race_yard: float = 0.0,
                            relief: Mapping[int, float] | None = None,
                            land_shields: float | None = None,
                            shielded: frozenset[Position] = frozenset(),
                            staged: Mapping[Position, float] | None = None,
                            programme: Mapping[int, float] | None = None,
                            gold_price: float = 1.0, research_share: float = 1.0,
                            land_discount: float = 0.0,
                            gate_growth: GateGrowth | None = None) -> list[BuildChoice]:
    w = strategy.weights
    # a gold of upkeep at what the treasury's state makes it (UPKEEP_PRESS): `deficit`, 0..1, how far it runs short -
    # and at what a gold buys (`gold_price`, shields a gold: bot.gold_worth, the price the rates review sets the taxes
    # by). At a gold a shield, a Factory's upkeep of 4 ate a quarter of the shields of any city under sixteen: b1113
    # s1 had none in 66 cities at t400, the best city at 13 shields (program F1)
    upkeep_gold = w.gold * gold_price * (1.0 + UPKEEP_PRESS * max(0.0, min(1.0, deficit)))
    # ... and a gold the city's coin works add (a Marketplace, a Bank, a Stock Exchange) at the same price: the coin
    # in is the coin out. Priced at w.gold while their upkeep went at w.gold x gold_price, a rich treasury (gold_price
    # at its floor GOLD_IN_SHIELDS) read their yield at twice their keep, a poor one (GOLD_WORTH_MAX) a fifth under
    coin_gold = w.gold * gold_price
    # The works' years at the posture's own discount, the clock every other build of the city is weighed on: a
    # Library on the land's 0.975 against Settlers and Caravans on EXPAND's 0.93 read 5.7x its worth at 20 turns to
    # build - b1113 from t075 (h628a/b) built Libraries and Marketplaces in cities of two and three where the original
    # built Settlers and Caravans, and stood 10-27 % fewer citizens at t200 (pass 633, decision 34). A Factory too
    # slow to build under DEFEND is too slow against the guards it competes with as well (F1: 0 orders either way).
    # The size the city grows to over the work's years (half the horizon on, at its food surplus, no further than
    # the gate it stands below): an improvement is built for the city it serves, not the city of today - valued at
    # today's two citizens, the realms' cities built caravans and fallbacks, and their first Harbors at turn 215
    gate = AQUEDUCT_SIZE if city.size <= AQUEDUCT_SIZE else SEWER_SIZE
    surplus = max(1, yields.food_surplus or 0) if yields is not None and yields.food_surplus is not None else SURPLUS
    ahead = float(city.size)
    for _ in range(HORIZON // 2):
        if ahead >= gate:
            break
        ahead = min(float(gate), ahead + surplus / (FOOD_ROW * (int(ahead) + 1)))
    grows = ahead / max(1, city.size)                  # what the city's trade and shields grow by, by then
    # (`land_discount` given): ... the citizen at the price of the one a worker takes
    food = max(w.food, growth_worth(city.size, CITIZEN_YIELD, city.size >= gate,
                                    citizen_worth(city.size, gate, land_discount, left=w.turns_left)
                                    if land_discount > 0 else 0.0))

    def keep(name: ImprovementKey) -> float:
        """H84's cap on the programme's share: PROGRAMME_UPKEEP_CAP times the work's upkeep at the treasury's price."""
        work = as_built(name, available)
        return PROGRAMME_UPKEEP_CAP * (knowledge.improvement_upkeep.get(work, 1) if work is not None else 1) * upkeep_gold

    def calming(steps: int, fallback: float, works: bool = True, upkeep: float = 0.0) -> float:
        """What a work that keeps `steps` citizens content is worth: by the city's mood where its window has been
        seen lately (mood.py: the steps it will be short over the turns ahead, at an entertainer's price each,
        and its whole output where entertainers cannot keep it at peace), else the rule of thumb. A calming work
        (`works`: not the Police Station, which takes the units' unhappiness) is worth nothing to a city whose
        panel leaves nobody unhappy after its improvements: what makes it riot comes after them."""
        if mood is None:
            return fallback
        reach = mood.reach_at(rate) if works else None
        if reach is not None and reach <= 0:
            return 0.0
        steps = steps if reach is None else min(steps, reach)
        # a city in disorder this turn keeps at least the rule of thumb's worth: its mood is read after the
        # entertainers that calmed it, and b113's Cyrene, calmed to the edge, put its Temple aside for Freight
        by_mood = calming_worth(mood, steps, rate, works=works) + (mood.output * RIOT_COST if short else 0.0)
        # ... and at least what the peace plan saves a turn with the steps taken over (mood.work_relief): the
        # rate the city's shortfall carries for the realm, which the steps short at that rate (0 there) never read
        by_mood = max(by_mood, (relief or {}).get(steps, 0.0))
        # ... and (H84, `programme` given on its arm) at least the city's share of what the works in every city
        # holding the rate up save the realm, up to PROGRAMME_UPKEEP_CAP times the work's upkeep: H79 priced the
        # share uncapped and the realms built calming works at a cost in advances (techs t400 -7 %); capped, the
        # share pays the work's keep and as much again
        by_mood = max(by_mood, min((programme or {}).get(steps, 0.0), upkeep))
        return max(by_mood, fallback) if unhappy else by_mood
    trade = _estimate_trade(city, belief)
    science_share, tax_share = 0.5, 0.4
    # What the city actually makes, from its window (`yields`), where the bot has looked at it: a library adds half
    # of the city's science, a marketplace half of its tax and luxuries, a courthouse takes half the corruption -
    # and a city of one arrow gets nothing from any of them, whatever its size says. Without the window, the
    # estimate from the size stands in.
    science_now = float(yields.science) if yields is not None and yields.science is not None else trade * science_share
    tax_now = float(yields.tax) if yields is not None and yields.tax is not None else trade * tax_share
    luxury_now = float(yields.luxury) if yields is not None and yields.luxury is not None else 0.0
    corruption_now = float(yields.corruption) if yields is not None and yields.corruption is not None else trade * 0.8
    coin = tax_now + luxury_now
    stand = standings.get(city.position) if standings else None
    # the realm's few numbers (wonders.py), for the wonders below and for how badly science buildings are wanted
    here = realm if realm is not None else wonders.Realm(
        len(belief.world.cities), trade * len(belief.world.cities), 0.0, 0, 0,
        1 if belief.is_coastal(city.position) else 0, 0, 0.0, science_share, False)
    # Science buildings are worth more to a realm whose research is slow: b058's realms of 12-18 cities took
    # five to ten turns an advance in the middle game with four to six libraries among them (the guides: a library
    # and a marketplace in every city by size five, universities after)
    science_push = min(SCIENCE_PUSH_MAX, max(1.0, here.turns_per_advance / SLOW_RESEARCH_TURNS))
    # ... and only `research_share` of it once only Future Technology is left to research (bot.research_left: it buys
    # no unit, work or rule - program F2)
    science_push *= research_share
    shields_now = max(1, city.shields_per_turn) if city.shields_per_turn else 1 + city.size
    factory_built = as_built(I.FACTORY, available) is None
    # off the build list: built, or not yet known - the city's pollution as it stands
    industry = frozenset(n for n in (I.MASS_TRANSIT, I.HYDRO_PLANT, I.NUCLEAR_PLANT, I.SOLAR_PLANT, I.RECYCLING_CENTER)
                         if as_built(n, available) is None)
    smoke, soot = pollution(shields_now, city.size, known, industry)
    # H50 (`land_shields` given): the industry works multiply the shields to come (industry_ahead), no size gate - the
    # upkeep weighs a small city's; off the arm, today's shields as the city grows (the Factory) or today's from size 8
    made = industry_ahead(shields_now, grows, land_shields) if land_shields is not None else shields_now * grows
    plant_base = made if land_shields is not None else (shields_now if city.size >= 8 else 0.0)
    plant_base = plant_base if factory_built else 0.0
    per_turn: dict[ImprovementKey, float] = {
        # a city in disorder makes nothing at all: its temple is worth the whole of its output while it riots
        # (Verona kept its Freight, value 18, over a Temple of 4, and brought a democracy down)
        I.TEMPLE: calming(2, max(2.0 * w.shields * 2, shields_now * w.shields + trade * w.trade) if unhappy
                          else max(0.0, ahead - 3) * 1.2, upkeep=keep(I.TEMPLE)),
        I.LIBRARY: science_now * grows * 0.5 * w.science * science_push,
        I.MARKETPLACE: coin * coin_gold * grows * 0.5
                       + (1.0 if ahead >= 6 else 0.0),
        I.GRANARY: 0.8 if city.size >= 4 else 0.2,
        # a food on each ocean tile worked (about half the city's), worth the growth it buys (citizens.growth_worth)
        # a food on each ocean tile worked at the size ahead (ocean_worked; program F1: it was half the size ahead
        # whatever the ocean, under a city with two ocean tiles as under one with eleven)
        I.HARBOR: ocean_worked(city, belief, ahead) * food if belief.is_coastal(city.position) else 0.0,
        # farmland gives its half again only with a Supermarket: about a food for every farmland tile worked (ten
        # cities of the realm starved on farmland that gave nothing, none with a Supermarket built)
        # (program F1, pass 587: farmland is a job only where a Supermarket stands - improvements.jobs - so the
        # irrigated tiles count too, as farmland to come at FARMLAND_TO_COME: else neither was ever begun)
        I.SUPERMARKET: min(city.size, _farmland(city, belief) + FARMLAND_TO_COME * _irrigated(city, belief)) * 1.0 * w.food,
        I.CITY_WALLS: 0.0,                        # valued as present value below, not per turn
        # the citizens the gate would turn away: wanted as the city nears it, built by the time it stands there
        I.AQUEDUCT: 2 * CITIZEN_YIELD * w.shields if city.size >= AQUEDUCT_SIZE - 2 else 0.0,
        I.COLOSSEUM: calming(3, max(4.0, shields_now * w.shields + trade * w.trade) if unhappy
                             else max(0.0, city.size - 7) * 1.0, upkeep=keep(I.COLOSSEUM)),
        # a Cathedral keeps three citizens content: valued like a Colosseum (none was ever built - it was not on this
        # list at all - while the realms rioted, lived on 30-40 % luxuries and gave their democracies up)
        I.CATHEDRAL: calming(3, max(4.0, shields_now * w.shields + trade * w.trade) if unhappy
                             else max(0.0, city.size - 7) * 1.0, upkeep=keep(I.CATHEDRAL)),
        # ... and under a democracy a content citizen made happy (PEDIA.TXT), a step against any unhappiness in the
        # city - the units' in the field too, so not bounded by the works' reach. b611 s1 (King, democracy, t400):
        # 60 % luxury, 22 of 51 cities short at 0 % by 44 steps with Michelangelo's; Temples and Colosseums close 20,
        # a Courthouse in each city still short 15 of the other 24 - and one stood in 1 of 51, priced by corruption
        # alone (b743 s1 10 of its 17 left)
        I.COURTHOUSE: corruption_now * grows * 0.5 * w.trade
                      + (calming(1, 0.0, works=False, upkeep=keep(I.COURTHOUSE))
                         if belief.government is Government.DEMOCRACY else 0.0),
        # a realm whose capital fell: the trade a Palace here would save across it (palace_trade)
        I.PALACE: palace * w.trade,
        I.BARRACKS: 0.0,
        # the air defence: a SAM Missile Battery where enemy aircraft come near, an SDI Defense against the nuclear
        # strikes to be expected (it stops them outright): their rate a turn times what one takes besides the city's
        # fall (half its citizens, its guards - defence.strike_loss; the fall is the H38 remedy's, `fortify`)
        I.SAM_MISSILE_BATTERY: SAM_PER_SIZE * city.size * w.security * min(1.0, air.air_menace(belief, city.position) / 2),
        I.SDI_DEFENSE: sdi_worth(belief, city.position, w.security, shielded, staged),
        I.BANK: coin * 0.5 * coin_gold if city.size >= 8 else 0.0,
        # a University half the city's science again, a Research Lab half again (the Civilopedia): on the build list
        # they stand on a Library (and a University), whose half is in the science read - no size gate, the upkeep
        # weighs a small city's (the University was gated at size 6, and no Research Lab was ever valued or chosen)
        I.UNIVERSITY: science_now / 1.5 * 0.5 * grows * w.science * science_push,
        I.RESEARCH_LAB: science_now / 2.0 * 0.5 * grows * w.science * science_push,
        # a Sewer System lets a city grow past twelve (RULES.TXT): wanted as it nears that, not three sizes after it
        # (none was ever built: the gate stood at fifteen)
        I.SEWER_SYSTEM: 5.0 * w.food if city.size >= SEWER_SIZE - 1 else 0.0,
        # The industry of a grown city: a Factory adds a quarter of its shields (a Power/Hydro/Nuclear/Solar Plant a
        # quarter more where a Factory stands - "Factory" off the build list says it is built or not yet known), and
        # the plants, a Recycling Center and a Mass Transit take the city's pollution chance down by what they spare
        # of it (`pollution`, POLLUTION_WORTH a point), a Stock Exchange and a Police Station their keep in a big
        # city. None of these were valued before, so none was ever chosen on value.
        I.FACTORY: factory_gain(made, w.shields, upkeep_gold,
                                next((u for t, u in knowledge.improvement_upkeep.items() if t.key is I.POWER_PLANT), 4)
                                if {a.key for a in known} & PLANT_ADVANCES else None, industry),
        I.POWER_PLANT: plant_base * 0.25 * w.shields * 0.8,
        I.HYDRO_PLANT: plant_base * 0.25 * w.shields * 1.1 + smoke * 0.5 * POLLUTION_WORTH,
        I.NUCLEAR_PLANT: plant_base * 0.25 * w.shields + smoke * 0.5 * POLLUTION_WORTH,
        I.SOLAR_PLANT: plant_base * 0.25 * w.shields * 1.2 + smoke * POLLUTION_WORTH,
        # a Manufacturing Plant a quarter more again on a Factory (H50 only: off the arm it was never valued)
        I.MANUFACTURING_PLANT: (made * 0.25 * w.shields - added_smoke(made * 1.25, 1.2, industry) * POLLUTION_WORTH)
        if land_shields is not None and factory_built else 0.0,
        I.RECYCLING_CENTER: smoke * (2 / 3) * POLLUTION_WORTH,
        I.MASS_TRANSIT: soot * POLLUTION_WORTH,
        I.STOCK_EXCHANGE: coin * 0.5 * coin_gold if city.size >= 10 else 0.0,
        # under a republic or a democracy the units away from home are what makes a city unhappy: a Police Station
        # takes that away, worth half the rioting city's output
        I.POLICE_STATION: (calming(1, (shields_now * w.shields + trade * w.trade) * 0.5 if unhappy else 0.0, works=False,
                                   upkeep=keep(I.POLICE_STATION))
                           if belief.government in (Government.REPUBLIC, Government.DEMOCRACY)
                           else 1.5 if unhappy and city.size >= 8 else 0.0),
        # a shield on each ocean tile worked (ocean_worked), a quarter more where a Factory stands
        I.OFFSHORE_PLATFORM: ocean_worked(city, belief) * w.shields * (1.25 if factory_built else 1.0)
        if belief.is_coastal(city.position) else 0.0,
        # airlift: a unit flown between two cities with an airport in a move - the realm's cities joined across the
        # sea and the miles, a defender where the threat is (the airlift in bot.py)
        I.AIRPORT: AIRPORT_PER_SIZE * city.size * w.security if _airport_hub(city, belief) else 0.0,
    }
    # H185 (`gate_growth` given): at the gate, the Aqueduct by the citizens it lets in where that is more than the flat
    gate_lump = 0.0
    if gate_growth is not None and city.size == AQUEDUCT_SIZE:
        grown, gate_lump = gate_aqueduct(city.size, yields.food_surplus if yields is not None else None, w,
                                         land_discount, gate_growth, mood)
        per_turn[I.AQUEDUCT] = max(per_turn[I.AQUEDUCT], grown)
    out: list[BuildChoice] = []
    for wonder in knowledge.wonders & available:
        cost = knowledge.improvement_cost.get(wonder, 300)
        own = wonders.trade_potential(belief, city) if wonder.key in wonders.TRADE_WONDERS else None
        stands = cost / max(1.0, shields_now)
        value = wonders.worth(wonder, city, here, w, knowledge, known, build_turns=stands, own_trade=own,
                              size_ahead=ahead if land_shields is not None else None)
        value += annuity(WONDER_SCORE, w.discount, start_in=stands, horizon=wonders.HORIZON)
        if value > 0:
            out.append(BuildChoice(wonder, value, cost, Purpose.IMPROVEMENT, "wonder", waited=stands))
    if stand is not None:
        # walls multiply what already stands in the city; barracks make what it builds next veteran
        # ... and in the duel (H29) a SAM battery and a Coastal Fortress multiply them against aircraft and ships
        # ... and under H38 the work the city's remedies chose, at what it takes off the chance of losing the city
        chosen = (fortify or {}).get(city.position)
        # each work as (its worth on the risk curve, its worth in the duel): the duel's part - a life lent each guard
        # against the assaults the evidence stands for - is a remedy against the same assaults as one more guard and
        # is weighed as the guard is (`_unit_candidates`' further_worth, defence.remedies): what it takes off the
        # chance of losing the city, its shields counted once by the per-shield ranking, not also discounted over its
        # build turns. Discounted so, City Walls lost every duel to a guard: H120's gate named 28 cities in danger
        # (passes 676-677) and they ordered 46 guards and 1 walls, Kish and Jerusalem turning walls back to Riflemen
        # the turn after, while the walls took Kish's fall from 0.68 to 0.001 and a Riflemen to 0.46. The curve's
        # part (and the Barracks', paid out over the veterans to come) stays discounted as an improvement's is.
        walls_duel = 0.0 if stand.walls else stand.works_worth(defence.WALLS, stand.walled_attacker)
        walls_curve = 0.0 if stand.walls else stand.worth(stand.strength * (defence.WALLS - 1.0))
        for name, curve, duel in ((I.CITY_WALLS, walls_curve, walls_duel),
                                  (I.BARRACKS, stand.worth(stand.strength * (defence.VETERAN - 1.0)) * BARRACKS_SHARE,
                                   0.0),
                                  (I.SAM_MISSILE_BATTERY, 0.0, stand.works_worth(defence.SAM, stand.air_attacker)),
                                  (I.COASTAL_FORTRESS, 0.0, stand.works_worth(defence.COASTAL, stand.sea_attacker)),
                                  (I.SDI_DEFENSE, 0.0, 0.0)):
            if chosen is not None and chosen[0] is name:
                duel = max(duel, chosen[1])              # the remedies' worth is the duel's
            work = as_built(name, available)
            cost = knowledge.improvement_cost.get(work, 60) if work is not None else 60
            upkeep = knowledge.improvement_upkeep.get(work, 1) if work is not None else 1
            waited = cost / shields_now
            value = max(curve * w.discount ** waited, duel) - annuity(upkeep * upkeep_gold, w.discount, 0, HORIZON)
            if work is not None and value > 0:
                out.append(BuildChoice(work, value, cost, Purpose.DEFEND, f"for {city.name}",
                                       waited=waited if curve * w.discount ** waited > duel else 0.0))
    for name, benefit in per_turn.items():
        building = as_built(name, available)
        if building is None or benefit <= 0:
            continue
        cost = knowledge.improvement_cost.get(building, 60)
        upkeep = knowledge.improvement_upkeep.get(building, 1)
        v = annuity(benefit - upkeep * upkeep_gold, w.discount, start_in=cost / shields_now, horizon=HORIZON,
                    left=w.turns_left)
        if name is I.AQUEDUCT and gate_lump > 0 and gate_growth is not None:
            # the burst's citizens come once the work stands: discounted on to its building where that is later
            v += gate_lump * w.discount ** max(0.0, cost / shields_now - (gate_growth.burst_in or 0.0))
        if v > 0:
            out.append(BuildChoice(building, v, cost, Purpose.IMPROVEMENT, waited=cost / shields_now))
    # The ship's yards: in an open race bound by the yards, a Factory adds a quarter to the city's shields for parts
    # (every city builds parts, a Factory or none: b845 s3's 33 yards had none) and a Power Plant a quarter more where
    # one stands - each at what a part shield moves our landing (space.Race.shield_worth), over the turns to it, less
    # its upkeep, no size gate; and while no city can build a part at all, a Factory in a city the landing counts on
    # is worth the share of the landing its quarter adds (`race_yard`, space.Race.yard_worth). The work's own worth
    # comes on top.
    if race_turns > 0.0 and (race_shield > 0.0 or race_yard > 0.0):
        for name, share in ((I.FACTORY, space.FACTORY_GAIN - 1.0), (I.POWER_PLANT, 0.25 if factory_built else 0.0)):
            building = as_built(name, available)
            if building is None or share <= 0.0:
                continue
            cost = knowledge.improvement_cost.get(building, 200)
            upkeep = knowledge.improvement_upkeep.get(building, 4)
            start = cost / shields_now
            if start >= race_turns:                    # the race over before the work stands
                continue
            v = annuity((made if land_shields is not None else shields_now) * share * race_shield - upkeep * upkeep_gold,
                        w.discount, start_in=start,
                        horizon=HORIZON, left=race_turns)
            if name is I.FACTORY and race_yard > 0.0:
                v = max(v, race_yard * w.discount ** start - annuity(upkeep * upkeep_gold, w.discount, start_in=start,
                                                                     horizon=HORIZON, left=race_turns))
            if v > 0:
                out = [c for c in out if c.item != building] + [BuildChoice(building, v + next(
                    (c.value for c in out if c.item == building), 0.0), cost, Purpose.IMPROVEMENT, "for the ship",
                    waited=start)]
    return out


def choose_build(city: City, belief: Belief, strategy: GrandStrategy, needs: Needs, available: frozenset[Buildable],
                 unhappy: bool = False, standings: Mapping[Position, Standing] | None = None,
                 realm: "wonders.Realm | None" = None, known: frozenset[Advance] = frozenset(),
                 yields: "CityTotals | None" = None, mood: "CityMood | None" = None, rate: int = 0,
                 short: bool = False, great: bool = False, deficit: float = 0.0,
                 spare: "SpareGold | None" = None, race_shield: float = 0.0,
                 race_turns: float = 0.0, palace: float = 0.0, race_yard: float = 0.0,
                 relief: Mapping[int, float] | None = None, land_shields: float | None = None,
                 shielded: frozenset[Position] = frozenset(),
                 programme: Mapping[int, float] | None = None, gold_price: float = 1.0,
                 research_share: float = 1.0, held: BuildChoice | None = None,
                 staged: Mapping[Position, float] | None = None,
                 land_discount: float = 0.0,
                 turned_from: "tuple[Buildable, float] | None" = None,
                 gate_growth: GateGrowth | None = None) -> BuildChoice | None:
    """The best build for the city among `available` (what its build list offers), or None when nothing is worth it.
    `deficit` (0..1): how far the treasury runs short at the rates there are - a building's upkeep weighs the more.
    Builds are ranked by their worth per shield still to pay, the box counted towards them (`to_pay`); an attacker
    valued by its share of the campaign is scaled by its strength at most ATTACK_SCALE_CAP (`attack_scale`, H30).
    `land_discount` (0: not counted): the discount the city's land is reckoned at - the food a
    Harbour adds is priced at the citizen it grows (citizens.growth_worth's `citizen`).
    `spare`: the treasury the turn's purchases may draw on - an improvement is worth, besides its value, what buying it
    at once adds (`bought_now`): gold idle above the reserve switches a city to a Library or a University and buys it.
    `race_shield`, `race_turns` (H43): what a part shield a turn is worth in an open race bound by the yards, and the
    turns to our landing - a Factory and a Power Plant valued by it; `race_yard`: what a Factory here is worth as a yard
    the landing counts on while no city can build a part (space.Race.yard_worth). `land_shields` (H50): the shields a
    turn the land plan's workers add the city (improvements.shields_to_come) - the industry works valued by the shields
    to come (industry_ahead); None off the arm. `gold_price`: shields a gold is worth (bot.gold_worth) - a work's
    upkeep priced by it; `research_share`: what research is still worth (bot.research_left) - the science works'
    worth by it. `programme` (H84): the city's share of what a calming step in every
    city holding the luxury rate up saves the realm (mood.programme_relief), by steps - a calming work worth at least
    that, up to its upkeep; None off the arm. `held` (program F14, `held_attacker`): an attacker under way that a
    running campaign still short of attackers counts on, in the running at the worth it was ordered at where this
    review does not offer it - so the build under way is given up only for one worth more by `switch_gain` (the box
    lost and the campaign's delay), not because the slot was counted to another yard. `staged`: the ports our war
    ferries serve and the shields of their lifts (bot.staged_stacks) - an SDI Defense there valued by them.
    `turned_from` (H164, bot.build_turn_back): the build the city turned from lately across the game's kinds and the
    shields that turn lost, faded - a change back to that kind is charged them besides its own loss, so a build
    turned for a threat is turned back only where the worths move by more than both changes lose (b017 Cairo: Pikemen
    -> Walls t193 -> Pikemen t198, 16 of 33 lost -> Walls t200; Tarentum four changes t183-191).
    `gate_growth` (H185, None off the arm): an Aqueduct in a city at its gate priced by the citizens it lets in
    (gate_aqueduct) where that is more than the flat worth. An exposed city leaves the realm's share of a scout's worth
    to a safe yard (H204, realm_share_elsewhere)."""
    knowledge = belief.knowledge
    if standings is None:                        # the bot passes the picture it read; on its own we work it out here
        standings = defence.standings(belief, frozenset(), strategy.weights)
    units = {n: s for n, s in knowledge.units.items() if n in available}
    raw = _unit_candidates(city, belief, strategy, needs, units, standings, yields, great, mood) \
        + _improvement_candidates(city, belief, strategy, available, knowledge, unhappy, standings,
                                  realm, known, yields, mood, rate, short, deficit, needs.fortify,
                                  race_shield, race_turns, palace, race_yard, relief,
                                  land_shields, shielded, staged, programme, gold_price, research_share,
                                  land_discount, gate_growth)
    if held is not None and held.item == city.building \
            and not any(c.item == held.item and c.purpose is Purpose.ATTACK for c in raw):
        raw.append(held)
    at_hand = agent_under_way(city, needs, units)
    if at_hand is not None and not any(c.item == at_hand.item for c in raw):
        raw.append(at_hand)
    factory = next((c for c in raw if isinstance(c.item, ImprovementType) and c.item.key is I.FACTORY), None)
    offers_factory = as_built(I.FACTORY, available) is not None
    INDUSTRY_SEEN.pop(city.position, None)
    candidates = [c for c in raw if c.ratio >= MIN_RATIO or (c.item == city.building and not _broken_up(c))]
    # (the build under way stays in the running whatever its worth: given up, its box may be lost, and only the
    # comparison below charges that - b566 s1 gave up City Walls of value 2 for a Caravan of value 4 at 22 of 44
    # shields, the walls struck off before the loss was weighed - except a unit worth less than its break-up: built,
    # the allocator would disband it the turn it came out, b591 s1's "Mech. Inf. (defender for Veii, value 0)")
    # A wonder that has ended is finished for its points where nothing else is worth building, and only there: five shields
    # from done it would else go before useful work for the little it lacks.
    idle = idle_wonder(city, available, knowledge, known, realm.ended if realm is not None else frozenset())
    if idle:
        candidates = [c for c in candidates if c.item != city.building] or candidates
    # A city at real risk on the evidence, short of what it needs, builds for its own defence and nothing else: Kish
    # kept its Temple at 52 % and Nineveh turned to Settlers at 49 %, and both fell to the Chinese within the turn.
    st = standings.get(city.position)
    if st is not None and st.under_attack(UNDER_ATTACK):
        # (an SDI Defense under way against the nuclear strikes to be expected is its defence too: a strike empties
        # the city whatever its guards - program b1113 pass 593: 43-53 of 51-73 SDI orders a run given up, 58 times
        # for a Mech. Inf. "defender for" the city, and Rome, Lauriacum, Treveri fell to a nuclear strike and a
        # paradrop within turns of turning their SDI to a guard)
        own = [c for c in candidates if (c.purpose is Purpose.DEFEND and c.city in (None, city.position))
               or sdi_under_way(c, city)]
        if own:
            candidates = own
        else:
            guards = sorted((s for s in units.values() if s.role in (Role.DEFENDER, Role.ATTACKER) and s.defense > 0
                             and s.domain is Domain.GROUND and not s.is_siege),
                            key=lambda s: (-s.defense / max(1, s.cost), -s.defense, s.cost, s.kind.id))
            if guards:
                g = guards[0]
                return BuildChoice(g.kind, EMPTY_CITY_GUARD, g.cost, Purpose.DEFEND, "under attack", city.position)
    if not candidates:
        return None
    # what buying each improvement at once adds (b600 held 1581-3753 gold at t527-546 while its purchases went to
    # Freight and Spies, the cities on Capitalization with no science work under way to buy)
    buying = {i: bought_now(c.item, c.value, c.cost, city, spare, c.waited) for i, c in enumerate(candidates)}

    def score(i: int, c: BuildChoice) -> float:
        # a change across the game's kinds of build loses SWITCH_LOSS of the box, charged off the change's worth
        # (b565 s1, H20 on, gave up City Walls at 57 shields for Pikemen of value 4, 28 lost); each build is weighed by
        # what is still to pay (re-weighed whole each turn, a half-built SDI Defense lost to every Mech. Inf.: program F5)
        # - and what is left of the box beyond the new build's cost is thrown away as it comes out (change_loss)
        switching = city.building is not None and build_category(c.item) != build_category(city.building)
        loss = 0.0 if idle else change_loss(c.item, c.cost, city)
        if switching and turned_from is not None and build_category(c.item) == build_category(turned_from[0]):
            loss += turned_from[1]                  # H164: back to the kind turned from - the first change's loss too
        worth = c.value + buying[i][0]
        if c.item == city.building:
            return worth / to_pay(c.item, c.cost, city) * (1 + MARGIN)
        return (worth - loss) / to_pay(c.item, c.cost, city)

    # a change worth less than the shields it loses is no change at all (b566 s1: 16 walls given up at a net worth
    # below nothing, 237 shields lost; the best of the rest was taken however far below zero)
    worth_it = [(i, c) for i, c in enumerate(candidates) if c.item == city.building or score(i, c) > 0.0]
    if not worth_it:
        return None
    i, best = max(worth_it, key=lambda ic: (score(*ic), _order(ic[1].item)))
    if best.purpose is Purpose.EXPLORE and needs.hidden is not None:
        # H132: the opening first - where the city would otherwise build a settler for a site, or a guard for itself
        # standing empty or at risk on the evidence, the scout waits for it: what the unknown holds is still there
        # the turn after, the site and the city may not be
        rest = [ic for ic in worth_it if ic[1].purpose is not Purpose.EXPLORE]
        if rest:
            j, second = max(rest, key=lambda ic: (score(*ic), _order(ic[1].item)))
            if second.purpose is Purpose.SETTLE or (
                    second.purpose is Purpose.DEFEND and second.city == city.position and st is not None
                    and (st.strength <= 0.0 or st.risk_seen() > 0.0)):
                i, best = j, second
    if offers_factory:
        INDUSTRY_SEEN[city.position] = (factory.ratio if factory is not None else 0.0, best.ratio, str(best.item))
    under_way = next((c for c in candidates if c.item == city.building), None)
    if under_way is not None and best.item != city.building and buying[i][1] <= 0 \
            and (best.purpose not in ORDER_EXEMPT or sdi_under_way(under_way, city) or sdi_worth_having(best)) \
            and not idle and change_loss(best.item, best.cost, city) > 0.0 \
            and switch_gain(under_way, best, city, strategy.weights.discount) <= 0.0:
        return under_way
    if buying[i][1] <= 0:
        return best
    return replace(best, bought_for=buying[i][1], detail=f"{best.detail}, bought now".lstrip(", "))


def idle_wonder(city: City, available: frozenset[Buildable], knowledge: "Knowledge", known: frozenset[Advance],
                ended: frozenset[ImprovementType]) -> bool:
    """Whether the city's box stands in a wonder that will bring it nothing: one that has ended (wonders.over), or one no
    longer to be had (completed elsewhere, or about to be). What a change takes of such a box is no loss: left where it is
    all of it goes for nothing."""
    now = city.building
    return isinstance(now, ImprovementType) and now.is_wonder \
        and (now not in available or wonders.over(now, knowledge, known, ended))


def build_turn_back_cost(turned: "tuple[int, Buildable, int] | None", turn: int) -> "tuple[Buildable, float] | None":
    """H164: the build a city turned from (`turned`: the turn, the build left, the shields the change lost) and those
    shields faded by TURN_BACK_FADE a turn - what a change back to its kind is charged (choose_build's `turned_from`);
    None where nothing was lost or it has faded under a shield."""
    if turned is None:
        return None
    when, was, lost = turned
    left = lost * TURN_BACK_FADE ** max(0, turn - when)
    return (was, left) if left >= 1.0 else None


def agent_under_way(city: City, needs: Needs, units: Mapping[UnitType, UnitStats]) -> BuildChoice | None:
    """The agent `city` has under way with shields in its box, at what it is kept for as it comes out whatever
    became of the errand it was begun for (`Needs.agent_at_hand`: the option an agent in service holds, the
    allocator's own offer to it) - in the running where this review names the city no errand, so the build is given
    up only for one worth more by the score and by `switch_gain`, the box lost counted, and not because the need
    went to another for a turn. A look, a watch and a frontier are named a city while nobody has them and no longer
    the turn an agent at hand takes them or another comes out: c001a s2's Telloh began a Diplomat for a watch at 31
    (t275) and turned it to a MarketPlace three turns later, 5 of 10 shields lost, Ebla's for a frontier to an
    Aqueduct in two, 6 of 12 lost; 36-60 % of the agents and explorers chosen in eight seats were given up within
    three turns, b002's Diplomat chosen 13 times and never built. None where the one built would be broken up."""
    st = units.get(city.building) if isinstance(city.building, UnitType) else None
    if st is None or st.role is not Role.DIPLOMAT or city.shields_stored <= 0 \
            or needs.agent_at_hand.get(city.position, 0.0) <= DISBAND_SHARE * st.cost:
        return None                              # (worth no more than broken up as it comes out: `_broken_up`)
    return BuildChoice(st.kind, needs.agent_at_hand[city.position], st.cost, Purpose.WATCH, "at hand as it comes out, its box in it")


def switch_gain(current: BuildChoice, other: BuildChoice, city: City, discount: float) -> float:
    """What changing the build to `other` now gains over finishing `current` first and building `other` after it,
    where the change throws shields away (change_loss: half the box across the game's kinds of build, and what is left of it
    beyond the cost of `other`): each build's worth
    discounted to the turn it comes out, at the city's production. Finished first, `current` asks only what its box
    lacks; begun after the change it asks its whole cost again, while `other` starts with the half box kept. The per
    shield ranking (`score`) charges the lost half off the new build's worth once, but credits the kept half to its
    price, so a cheap build ranks first from a big box: b839/b842 (t330-430) turned 66 works to Settlers "for a new
    city" in four hours, 1163 shields lost, Cremona's Granary at 45 of 60 for Settlers five turns after it had turned
    from them (b839 s2 t411-416), Nineveh's Bank at 62 (t430). Negative where the change does not pay.
    A build's worth may count its own building already (`BuildChoice.waited`: an improvement's is discounted over the
    turns it takes from nothing, a unit's is as it comes out), so what is discounted here is the turn it stands less
    those turns. Discounted over them twice, a wonder of 400 shields at 11 a turn went before a Freight from an empty
    box only at 33 times the Freight's worth, at 0.93, where 2.4 times is enough.
    With both built the yard is behind by the shields the change lost, and all it builds after them is as much later:
    charged a shield for a shield from the turn both stand. Left out, Settlers took the yard from a Harbour of 50 shields
    in 60 at five a turn, two turns from done, for an order worth three shields more and 25 thrown away. A box too full for
    the build turned to is lost the same way: Settlers of 39 in 40 made way for a Diplomat of 30, a turn before they came out."""
    per_turn = max(1.0, float(city.shields_per_turn or 0))
    stored = max(0, city.shields_stored)

    def takes(c: BuildChoice, box: float) -> float:
        """The turns `c` takes from `box` shields already paid."""
        return max(1.0, c.cost - box) / per_turn

    def worth(c: BuildChoice, stands: float) -> float:
        return float(c.value * discount ** (stands - c.waited))

    first_current, first_other = takes(current, stored), takes(other, box_kept(other.item, city))
    both = first_other + takes(current, 0.0)
    kept = worth(current, first_current) + worth(other, first_current + takes(other, 0.0))
    behind = change_loss(other.item, other.cost, city) * discount ** both
    return float(worth(other, first_other) + worth(current, both) - behind - kept)


ORDER_EXEMPT = frozenset({Purpose.DEFEND}) | frozenset({Purpose.ATTACK, Purpose.AIR_STRIKE, Purpose.CARRY,
                                                        Purpose.ESCORT})
# (a guard or a campaign's unit is wanted by a turn the order of builds does not see: their worth is not a lasting
# yield discounted at the posture's rate)


def sdi_under_way(c: BuildChoice, city: City) -> bool:
    """Whether `c` is an SDI Defense under way in `city` worth something (sdi_worth: nuclear strikes to be expected
    there): a guard or a campaign's unit does not take its yard without the change paying for the box it loses
    (switch_gain), and a city under attack keeps it among its own defence (program b1113, pass 593)."""
    return isinstance(c.item, ImprovementType) and c.item.key is I.SDI_DEFENSE and c.item == city.building \
        and c.value > 0.0


def sdi_worth_having(c: BuildChoice) -> bool:
    """Whether `c` is an SDI Defense worth something: a lasting work whose worth the order of builds sees, as the
    change away from one under way does (sdi_under_way) - the change to it from a guard or a campaign's unit under
    way pays for the box it loses by switch_gain too. Weighed on that side alone, by the per-shield score that reckons
    a unit under way from its whole cost, b1232 s1 (t500-538) ordered 15 SDIs and gave up 17 at the same threat:
    Ravenna Mech. Inf. → SDI t509 and back t510, again t520 / t523, and at t530 a Mech. Inf. one turn from done."""
    return isinstance(c.item, ImprovementType) and c.item.key is I.SDI_DEFENSE and c.value > 0.0


def _broken_up(c: BuildChoice) -> bool:
    """Whether a unit under way is worth less than the shields its break-up gives back (operations.DISBAND_SHARE):
    the allocator's RETIRE would take it as it came out."""
    return isinstance(c.item, UnitType) and c.value < DISBAND_SHARE * c.cost


CAMPAIGN_BUILDS = frozenset({Purpose.ATTACK, Purpose.AIR_STRIKE, Purpose.CARRY, Purpose.ESCORT})


def box_kept(item: Buildable, city: City) -> float:
    """The shields the city's box holds for `item`: all of them within the kind of what is under way, SWITCH_LOSS less across
    the kinds (the game's rule)."""
    same_kind = city.building is not None and build_category(item) == build_category(city.building)
    return max(0, city.shields_stored) * (1.0 if same_kind else 1.0 - SWITCH_LOSS)


def change_loss(item: Buildable, cost: int, city: City) -> float:
    """The shields a change of the city's build to `item` throws away: what the game takes across its kinds of build, and what
    the box then holds beyond the cost - whatever is built, the box starts from nothing after it. Within a kind the change
    was reckoned free: in 177 seats one shield in a hundred made before turn 120 went so (Settlers of 39 in 40 to a Diplomat of 30, a
    Caravan of 40 to a Phalanx of 20), half of it a turn before the build under way would have come out."""
    kept = box_kept(item, city)
    return max(0, city.shields_stored) - kept + max(0.0, kept - cost)


def to_pay(item: Buildable, cost: int, city: City) -> float:
    """The shields a build still asks of the city: its cost less what the box holds for it - all of it within the
    build's kind, SWITCH_LOSS less across kinds (the game's rule) - and at least a turn's production, since a box
    overfull for a cheap build gains no more than the turn it takes to finish."""
    return max(1.0, float(city.shields_per_turn or 0), cost - box_kept(item, city))


FALLBACK_IMPROVEMENTS = (I.LIBRARY, I.MARKETPLACE, I.HARBOR, I.GRANARY, I.TEMPLE)
NO_CAPITAL_REACH = 32                # the distance at which a Palace saves nothing of a city's corruption: a realm with
                                     # no capital pays its cities' corruption as if the capital were this far (an estimate:
                                     # b602 lost Rome at t72 and ran 150 turns at 0 beakers, its trade corrupted)


def palace_trade(at: Position, corruption: Mapping[Position, float], distance: "Callable[[Position, Position], int]") -> float:
    """The trade a turn a Palace at `at` would save a realm that has none (its capital taken): each city's corruption
    (`corruption`, as its window shows it) less the share its distance to `at` leaves (NO_CAPITAL_REACH). Nothing
    valued a Palace: b602's realm of eight cities under despotism made no beaker from t75 to its end at t239."""
    return sum(c * max(0.0, 1.0 - distance(at, p) / NO_CAPITAL_REACH) for p, c in corruption.items())


SCIENCE_WORKS = frozenset({I.LIBRARY, I.UNIVERSITY, I.RESEARCH_LAB})   # what they multiply is the science rate's
NEVER_FALLBACK = frozenset({I.PALACE, I.COURTHOUSE})   # the Palace moves the capital; a Courthouse is worth its upkeep
                                             # only far from it - both are for choose_build to weigh, never a stopgap
MILITARY_WORKS = frozenset({I.CITY_WALLS, I.BARRACKS, I.COASTAL_FORTRESS, I.SAM_MISSILE_BATTERY, I.SDI_DEFENSE,
                            I.PORT_FACILITY, I.AIRPORT})   # worth what the defence model says (choose_build), never a stopgap


def as_built(key: ImprovementKey, available: "frozenset[Buildable]") -> ImprovementType | None:
    """The improvement at the key's place, where the build list offers it."""
    return next((n for n in available if isinstance(n, ImprovementType) and n.key is key), None)


def _order(item: Buildable) -> tuple[bool, int]:
    """A fixed order among builds, for ties: improvements before units, then by their place in the rules."""
    return isinstance(item, UnitType), item.id


def _works(item: Buildable, keys: "frozenset[ImprovementKey]") -> bool:
    return isinstance(item, ImprovementType) and item.key in keys


def _unit_of(available: "frozenset[Buildable]", *keys: UnitKey) -> UnitType | None:
    """The first of the unit types (by key) the build list offers."""
    return next((n for k in keys for n in available if isinstance(n, UnitType) and n.key is k), None)
SPARE_SETTLER_SIZE = 3               # a city of this size gives a settler nobody asks for (it keeps two); a bigger
                                     # one builds improvements
CITIZEN_COST_SIZE = 2                # a settler or an engineer costs a citizen: a city of one cannot pay it
COINAGE = I.CAPITALIZATION            # shields turned into gold
SHORT_KEEP_TURNS = 2                 # under a short treasury, the turns of a work's upkeep weighed against the half box
                                     # a switch to a unit would lose (fallback_build): finished, a work that buys
                                     # nothing is sold back for its shields within a turn or two (worthless_work)


def can_finish(item: Buildable, knowledge: Knowledge, size: int) -> bool:
    """Whether the city is big enough to pay for the build.

    A settler or an engineer costs a citizen, so a city of one can never finish one: its box full, the game asks
    whether to disband the city, and the answer that keeps it empties the box (`settler_box_lost`)."""
    stats = knowledge.unit(item) if isinstance(item, UnitType) else None
    return not (stats is not None and stats.role is Role.SETTLER and size < CITIZEN_COST_SIZE)


def settler_box_lost(city: City, cost: int, coming: int, surplus: int) -> bool:
    """Whether a settler of `cost` shields in the yard loses its box as the game next goes through the cities: a city of
    one full with the `coming` shields before its food box, at `surplus` a turn, gives it the second citizen (it grows
    past a full food box, and before the build is delivered). The game then asks whether the settler may disband the
    city, and "Delay Settler production" empties the box: b187 s4's Nineveh, a citizen at no surplus, made four times
    forty shields so, t51 to t81, and no settler; 443 of 444 such boxes read in the logs."""
    return city.size < CITIZEN_COST_SIZE and city.shields_stored + coming >= cost \
        and city.food_stored + surplus <= FOOD_ROW * (city.size + 1)


LEAST_FOOD = 1                       # the food of the tile a shrinking city gives up, at the least: its poorest that feeds anyone


def settler_starved(stored: int, surplus: int, eats: int) -> bool:
    """Whether a settler that comes out of a city is disbanded before it can found or work: the city, a citizen smaller, has
    `stored` food in its box and gains `surplus` a turn before the settler's `eats`. Its box is under nothing the turn the settler
    stands there, and the game takes the settler as it next goes through the cities (FAMINE0). A city grown to two on plains
    makes three food with one citizen: under a republic, where a settler eats two, it loses the settler (b194 five of its fifteen
    to turn 105, b138 s1 six of thirteen; 28 of 228 built under a senate to turn 120, all from an empty box)."""
    return stored + surplus - eats < 0


def box_holder(units: Iterable[UnitStats], city: City, coming: int, surplus: int) -> UnitStats | None:
    """The unit whose yard keeps a settler's full box until the city of one has grown: the cheapest dearer than what the
    box holds by then - a change between units loses no shield, and the settler is taken up again at two citizens.
    None where no unit is dear enough, or the city does not grow."""
    if surplus <= 0:
        return None
    passes = (FOOD_ROW * (city.size + 1) - city.food_stored) // surplus + 1
    held = city.shields_stored + max(1, passes) * coming
    return min((s for s in units if s.role is not Role.SETTLER and s.cost > held), key=lambda s: (s.cost, s.kind.id), default=None)


def growth_passes(city: City, surplus: int) -> int | None:
    """The passes of the game through our cities until the city has its next citizen: it grows once its food box would go
    past full. None where it gains no food."""
    return max(0, FOOD_ROW * (city.size + 1) - city.food_stored) // surplus + 1 if surplus > 0 else None


def settler_out(stored: int, cost: int, coming: int, grown: int) -> int:
    """The passes until a settler of `cost` shields begun with `stored` in its box leaves a city of one that grows in
    `grown`: the box full and the city grown, and a box that is full before that is lost and begun again (`settler_box_lost`)."""
    out = max(1, math.ceil((cost - stored) / coming))
    while out < grown:
        out += math.ceil(cost / coming)
    return out


def unit_first(units: Iterable[UnitStats], city: City, cost: int, coming: int, surplus: int, free_left: int) -> frozenset[UnitType]:
    """The units one of which, built before a settler of `cost` shields, brings it sooner out of a city of one that grows
    later than the settler's box fills: the time to the growth makes the unit, and the settler begun after it fills its box no
    sooner than the city has grown. Of those that do, the ones with the settler soonest. At a food and three shields a turn, 3 of
    20 food in the box, the 40 shields are there at the fourteenth pass and the citizen at the eighteenth: Settlers begun at
    once lose the box and leave at the twenty-eighth, with Warriors first they leave at the eighteenth.
    None where one unit is not enough and the settler's box would be lost all the same, and none the city does not keep for
    nothing (`free_left`: how many more it does): a shield a turn of three is dearer than the wait."""
    grown = growth_passes(city, surplus)
    if city.size >= CITIZEN_COST_SIZE or grown is None or coming <= 0 or math.ceil((cost - city.shields_stored) / coming) >= grown:
        return frozenset()
    after = math.ceil(cost / coming)
    outs = {s.kind: there + after for s in units if s.role is not Role.SETTLER and (s.role in FREE_ROLES or free_left > 0)
            and (there := max(1, math.ceil((s.cost - city.shields_stored) / coming))) + after >= grown}
    best = min(outs.values(), default=None)
    if best is None or best >= settler_out(city.shields_stored, cost, coming, grown):
        return frozenset()
    return frozenset(k for k, out in outs.items() if out == best)


SWITCH_KEEPS = 0.5                   # the share of the box the game keeps when a build changes between a unit and an
                                     # improvement (coinage included): half
FALLBACK_WAIT_PRICE = 0.25           # what a stopgap improvement loses a shield of the caravan built before it: it is
                                     # only put off, and the caravan's shields go whole into a wonder or a route


def box_loss(current: Buildable, item: Buildable, stored: int) -> float:
    """The shields the game takes when the build changes from `current` to `item`: half the box across the game's
    kinds of build - units, improvements, wonders with the spaceship parts (`build_category`) - nothing within one."""
    if stored <= 0 or build_category(current) == build_category(item):
        return 0.0
    return stored * (1.0 - SWITCH_KEEPS)


def worker_box_kept(current: Buildable, stored: int, knowledge: Knowledge) -> bool:
    """Whether a worker under way is finished although nothing asks for it any more: the switch to a work loses half
    its box at once (`box_loss`), while a worker nobody wants costs only the shields still to make - it joins a city
    back (the citizen it took returns) or waits for the land's next job, which `needs.workers` brings back within a
    few turns as often as not. Kept where the half box is at least what is still to make (Settlers of 30 from 20
    shields on). b829/b839/b841 (t300-534): 226 worker → work switches lost 1865 shields, 96 of them from a box of
    20+, many turned back to a worker within a few turns as `needs.workers` flipped (b839 s1 t383-399)."""
    stats = knowledge.unit(current) if isinstance(current, UnitType) else None
    if stats is None or stats.role is not Role.SETTLER or stored <= 0:
        return False
    return stored * (1.0 - SWITCH_KEEPS) >= max(0, stats.cost - stored)


def keeps_box_in_caravan(current: Buildable, item: Buildable, stored: int, caravan_cost: int) -> bool:
    """Whether a unit's box is better kept whole in a caravan than carried across into the stopgap `item`: the half
    box `item` loses (`box_loss`) against what waiting costs it - nothing for coinage, which only turns this turn's
    shields into gold; for an improvement the caravan's shields still to make at FALLBACK_WAIT_PRICE."""
    loss = box_loss(current, item, stored)
    if loss <= 0:
        return False
    if isinstance(item, ImprovementType) and item.key is COINAGE:
        return True
    return loss > max(0, caravan_cost - stored) * FALLBACK_WAIT_PRICE


ARMS_EVERYONE = frozenset({I.MANHATTAN_PROJECT})   # wonders whose effect arms every people (wonders.py prices it
                                                  # UNPRICED): never a stopgap for a wonder's box

def fallback_build(available: frozenset[Buildable], knowledge: Knowledge, current: Buildable, posture: Posture,
                   needs: Needs, city: Position, size: int, guarded: bool = True, quiet: bool = False,
                   stored: int = 0, short: bool = False, land_jobs: bool = True,
                   science_idle: bool = False, ended: frozenset[ImprovementType] = frozenset()) -> Buildable | None:
    """Something sensible when no candidate is worth it.

    Three rules hold whatever else happens. A city with nobody in it builds a guard first (the cheapest the list
    offers). A city is never left building what it cannot finish (`can_finish`). And a unit nobody needs is not
    built as a stopgap: it would only be given up again for half its shields, turn after turn - an improvement, or
    coinage, keeps what the shields are worth.

    A unit's box (`stored` shields) given up for an improvement or coinage loses half to the game's switch; where a
    caravan is on offer (the caller offers one only with a wonder in reach or a route to set up) the box goes into
    the caravan instead, whole, when the half lost outweighs what the wait costs the stopgap (`keeps_box_in_caravan`)
    - whatever the posture or the city's size: b7xx lost 1,700 shields in 190 such switches, Freight, Engineers and
    guards to Capitalization.

    A treasury running short (`short`: the highest taxes do not cover the costs, bot.deficit) takes on no work that
    costs gold every turn as a stopgap - no candidate was worth it at its upkeep, and each new coin of upkeep is one
    the game sells a building for: b839 s1 (King, 27-32 cities) built 58 fallback works t252-312 (Granary 21, Aqueduct
    11, MarketPlace 7, Bank 6, Colosseum 5) while its costs rose 74 → 155 a turn against an income of 73 → 113, taxes
    at their 70 % ceiling and science at 0 from t306. Before coinage is on the list (The Corporation) the stopgap is
    a caravan on offer, then a worker the land has work for (`needs.workers`: b839 s1 t335-343 built ~20 Settlers
    while 13-20 workers stood on hold for want of a job), then the cheapest upkeep; a work begun stays where the
    half box a switch loses is worth more than SHORT_KEEP_TURNS of its upkeep - a work finished that buys nothing
    is sold for its shields one for one (`worthless_work`, bot.sell_to_pay), so building it is coinage at a turn or
    two of upkeep, where the switch loses half the box at once (b839 s1 t390-392: Tarentum's Bank of 54 shields to
    Settlers and back, 45 lost).

    A worker is the stopgap only where the city's own land has a job open (`land_jobs`): `needs.workers` is the
    realm's, and a worker built on land with nothing to do stands there eating (b839 s1 t350-360: 41-49 Settlers on
    hold "no job on its land", joined back into their cities at t356 for 30 shields each, Rome beginning another).
    Nor, short and with the science rate at nothing (`science_idle`), a work that multiplies science: its upkeep
    buys nothing at all (b839 s1 t357-377, science 0 %: four Universities and six Libraries begun as stopgaps).

    A wonder that has ended (`ended`) is a stopgap like another for a yard already on it, for the points it brings;
    a box looking for a wonder goes to one that still works before it goes to such a one."""
    pick = _fallback_build(available, knowledge, current, posture, needs, city, size, guarded, quiet, short, stored,
                           land_jobs, science_idle, ended)
    caravan = _unit_of(available, UnitKey.FREIGHT, UnitKey.CARAVAN)
    if pick is not None and caravan is not None and isinstance(current, UnitType):
        stats = knowledge.unit(caravan)
        cost = stats.cost if stats is not None else 0
        if keeps_box_in_caravan(current, pick, stored, cost):
            return caravan
    return pick


def _fallback_build(available: frozenset[Buildable], knowledge: Knowledge, current: Buildable, posture: Posture,
                    needs: Needs, city: Position, size: int, guarded: bool, quiet: bool,
                    short: bool = False, stored: int = 0, land_jobs: bool = True,
                    science_idle: bool = False, ended: frozenset[ImprovementType] = frozenset()) -> Buildable | None:
    """`fallback_build`'s choice before the box is weighed."""
    if not guarded:
        # the most defence per shield, and of two alike the stronger: a Phalanx rather than two turns' less of
        # Warriors - a lone Warriors did not hold a single city against a landing party
        # (with nobody about yet - the first turns, or the opening with no threat seen - the cheapest: out in half
        # the time; a new city of one shield a turn spent fourteen turns on a Phalanx before its first settler)
        guards = sorted((s for n, s in knowledge.units.items() if n in available
                         and s.role in (Role.DEFENDER, Role.ATTACKER) and s.defense > 0 and s.domain is Domain.GROUND),
                        key=lambda s: (s.cost, -s.defense, s.kind.id) if quiet else
                        (-s.defense / max(1, s.cost), -s.defense, s.cost, s.kind.id))
        if guards:
            return guards[0].kind
    def costs_gold(n: Buildable) -> bool:
        return isinstance(n, ImprovementType) and knowledge.improvement_upkeep.get(n, 1) > 0

    def upkeep_dearer_than_box(n: Buildable) -> bool:
        # under a short treasury a work begun is given up only where its upkeep over SHORT_KEEP_TURNS outweighs the
        # half box the switch to a unit loses: finished, the game sells a building it cannot pay for, shields back as
        # gold one for one (b839 s1 t336-343: Banks, a University, Libraries of 50-118 shields turned Settlers, 25-59
        # shields lost each)
        return isinstance(n, ImprovementType) and costs_gold(n) \
            and knowledge.improvement_upkeep.get(n, 1) * SHORT_KEEP_TURNS >= stored * (1.0 - SWITCH_KEEPS)

    workers = needs.workers > 0 and land_jobs          # a worker wanted, and work for it on this land
    a_worker = isinstance(current, UnitType) and knowledge.role(current) is Role.SETTLER
    wanted = still_needed(current, knowledge, needs, city) and not (a_worker and needs.settlers <= 0 and not workers)
    keep = current in available and not _works(current, MILITARY_WORKS) and not _works(current, NEVER_FALLBACK) \
        and (wanted or worker_box_kept(current, stored, knowledge)) \
        and can_finish(current, knowledge, size) and not (short and upkeep_dearer_than_box(current))
    if keep:
        return current
    if stored > 0 and build_category(current) == "wonder":
        # a wonder's box (a race lost, a part no longer wanted) goes whole into another wonder on the list, the
        # cheapest to finish, rather than half into a stopgap of another kind: b017 s4 Edfu t285 "Copernicus'
        # Observatory -> Bank (fallback), 112 of 225 shields lost"; 17 such losses in b017 (Berlin 116, Capua 93)
        # - never the Manhattan Project: it arms every people with the bomb, not only us (b133 t400, far ahead at
        # Future Tech: Hlobane's Apollo Program box of 599 went into it, and two rivals nuked the realm from t416;
        # 95 cities fell to 19)
        others = [n for n in available if n != current and build_category(n) == "wonder"
                  and not (isinstance(n, ImprovementType) and n.key in ARMS_EVERYONE)]
        if others:
            return min(others, key=lambda n: (n in ended, max(0, knowledge.cost_of(n) - stored), str(n)))
    coinage = as_built(COINAGE, available)
    settler = _unit_of(available, UnitKey.SETTLERS, UnitKey.ENGINEERS)
    if short:
        # coinage before the land's work: no coinage on the list yet (it waits for The Corporation), a caravan for
        # the wonder or route it is offered for, then a worker - the land's work pays and costs no gold
        caravan = _unit_of(available, UnitKey.FREIGHT, UnitKey.CARAVAN)
        if coinage is None and caravan is not None and size >= CITIZEN_COST_SIZE:
            return caravan
        if coinage is None and settler is not None and size >= max(2, CITIZEN_COST_SIZE) and workers:
            return settler
        if coinage is not None:
            available = frozenset(n for n in available if not costs_gold(n))
        elif science_idle:
            available = frozenset(n for n in available if not _works(n, SCIENCE_WORKS))
    if settler is not None and size >= CITIZEN_COST_SIZE \
            and ((posture is Posture.EXPAND and needs.settlers > 0) or (workers and size >= 2)):
        return settler
    lasting: list[Buildable] = [item for n in FALLBACK_IMPROVEMENTS for item in (as_built(n, available),) if item]
    if short:
        # with no coinage yet, the cheapest upkeep first (a Library before a Bank or a Colosseum)
        lasting.sort(key=lambda n: knowledge.improvement_upkeep.get(n, 1) if isinstance(n, ImprovementType) else 0)
    if lasting and size > SPARE_SETTLER_SIZE:
        return lasting[0]
    if settler is not None and size == SPARE_SETTLER_SIZE:
        return settler                               # improves land, which always pays and costs no gold
    # a small city takes on nothing that costs gold every turn to keep
    free = next((n for n in lasting if isinstance(n, ImprovementType) and knowledge.improvement_upkeep.get(n, 1) == 0), None)
    if free is not None:
        return free
    # "If you don't know what to build, build a caravan": its shields go whole into a wonder or a trade route,
    # where coinage turns them into gold one for one and a unit given up returns half
    caravan = _unit_of(available, UnitKey.FREIGHT, UnitKey.CARAVAN)
    if caravan is not None and size >= CITIZEN_COST_SIZE and posture is not Posture.DEFEND:
        return caravan
    if coinage is not None:
        return coinage
    if lasting:
        return lasting[0]
    if current in available and isinstance(current, ImprovementType) and not _works(current, MILITARY_WORKS) \
            and not _works(current, NEVER_FALLBACK):
        return current
    payable = sorted((n for n in available if can_finish(n, knowledge, size)), key=_order)
    works = [n for n in payable if isinstance(n, ImprovementType) and not _works(n, MILITARY_WORKS)
             and not _works(n, NEVER_FALLBACK)]
    if works:
        return min(works, key=lambda n: (knowledge.improvement_upkeep.get(n, 1) if short else 0,
                                         knowledge.improvement_cost.get(n, 999), n.id))
    # nothing peaceful to build yet (the opening): the cheapest guard, which escorts, garrisons or gives half its
    # shields back to the city it is broken up in - Barracks would cost gold every turn and do nothing; of a fuller box than
    # its cost, the guard that throws the least of it away
    box = stored if isinstance(current, UnitType) else stored * SWITCH_KEEPS
    guards = sorted((s for n, s in knowledge.units.items() if n in payable
                     and s.role in (Role.DEFENDER, Role.ATTACKER) and s.defense > 0 and s.domain is Domain.GROUND),
                    key=lambda s: (max(0, box - s.cost), s.cost, -s.defense, s.kind.id))
    if guards:
        return guards[0].kind
    # the last resort is never the Palace or a Courthouse (NEVER_FALLBACK): with nothing else on the list the build is
    # kept (b017 s1 t328-331: Syracuse "Riflemen -> Palace (fallback)" and Aurelianorum "Settlers -> Palace
    # (fallback)", both bought, the capital moved twice and 39 shields lost turning the second back)
    rest = [n for n in payable if not _works(n, NEVER_FALLBACK)] \
        or sorted((n for n in available if not _works(n, NEVER_FALLBACK)), key=_order)
    return rest[0] if rest else None


TAX_WORKS = (I.MARKETPLACE, I.BANK, I.STOCK_EXCHANGE)   # each adds TAX_WORK_SHARE of the city's base tax and luxury
TAX_WORK_SHARE = 0.5
TOP_RATE = 0.6        # the government's top rate where the tax window has not shown it (Monarchy's 70 %, Despotism's 60 %)


def worthless_work(built: "Iterable[ImprovementType]", totals: CityTotals, knowledge: Knowledge,
                   barracks: bool = True, top_rate: float = TOP_RATE) -> ImprovementType | None:
    """The building whose upkeep buys the city nothing, to sell when the treasury runs dry (bot.sell_to_pay): the
    human's coinage before The Corporation - the game pays a building's shields back as gold one for one, and its
    upkeep stops. The dearest upkeep first of: Barracks (`barracks`: not where a war's guards are being built), a
    science work in a city that would make no science at any rate (no trade left over its corruption, no scientist),
    a Bank or a Stock Exchange whose share of the tax and luxury the city would make at the government's top rate
    (`top_rate`, or the window's own where it is more) is less than its upkeep (b839 s1: Banks in cities of 3 trade).
    The rates of the moment are no measure: a science rate of 0 % or taxes cut low for a while leave the window's row
    empty, and a Library or a Bank sold for that is rebuilt later at its whole price for the sale's half of it.
    None where every building earns its keep."""
    have = {b.key: b for b in built}
    def upkeep(b: ImprovementType) -> int:
        return knowledge.improvement_upkeep.get(b, 1)
    idle: list[ImprovementType] = []
    if barracks and I.BARRACKS in have:
        idle.append(have[I.BARRACKS])
    net_trade = None if totals.trade is None else totals.trade - (totals.corruption or 0)
    if totals.science == 0 and net_trade is not None and net_trade <= 0:
        idle.extend(have[k] for k in SCIENCE_WORKS if k in have)
    if totals.tax is not None and totals.luxury is not None:
        multiplier = 1.0 + TAX_WORK_SHARE * sum(1 for k in TAX_WORKS if k in have)
        at_top = (net_trade or 0) * top_rate * multiplier
        share = max(totals.tax + totals.luxury, at_top) * TAX_WORK_SHARE / multiplier
        # the Marketplace stays: a Bank stands on it, and it halves the luxury a calm city needs
        idle.extend(have[k] for k in (I.BANK, I.STOCK_EXCHANGE) if k in have and share < upkeep(have[k]))
    idle = [b for b in idle if upkeep(b) > 0]
    return max(idle, key=lambda b: (upkeep(b), b.key is I.BARRACKS)) if idle else None


def _escort_able(stats: UnitStats) -> bool:
    """A warship under way answers the escort want whatever kind the reckoning reads best this turn: the crossings'
    kind moved with the raider mix (h600a t410-412 Battleship, AEGIS, Battleship) and each yard on the other kind was
    turned to Howitzers or Engineers, its escort never finished (convoy.is_warship: any joins a ferry)."""
    from .convoy import is_warship
    return is_warship(stats)


def fallback_purpose(item: Buildable, knowledge: Knowledge, needs: Needs) -> Purpose:
    """What a fallback build is for, so that the other cities count it against the needs."""
    stats = knowledge.unit(item) if isinstance(item, UnitType) else None
    if stats is None:
        return Purpose.IMPROVEMENT
    if stats.role is Role.SETTLER:
        return Purpose.SETTLE if needs.settlers > 0 else Purpose.IMPROVE_LAND
    if stats.role is Role.SHIP:
        if needs.escorts > 0 and _escort_able(stats):
            return Purpose.ESCORT
        return Purpose.CARRY if needs.carriers > 0 and stats.hold > 0 else Purpose.SHIP
    if stats.role is Role.EXPLORER:
        return Purpose.EXPLORE
    if stats.role is Role.TRADER:
        return Purpose.HELP_WONDER if needs.wonders else Purpose.TRADE_ROUTE
    return Purpose.DEFEND


def purpose_holds(purpose: Purpose, needs: Needs, city: Position) -> bool:
    """Whether what a caravan, an agent or an attacker is built for is still there to do: a route this city has room
    for (the allocator's offer, not the city's goods alone), a wonder in reach, a city to look inside, to buy, a
    watch nobody stands, a campaign short of attackers or a war that wants bombers. b589 s2 bought 9 Caravans "for a trade route" at t403-404 that its cities had no route for, and
    retired them into their cities at t405."""
    if purpose is Purpose.TRADE_ROUTE:
        return city in needs.trade_routes
    if purpose is Purpose.HELP_WONDER:
        return bool(needs.wonders)
    if purpose is Purpose.LOOK:
        return needs.agents > 0 and (needs.hidden is None or not needs.errands or city in needs.errands)
    if purpose is Purpose.BUY:
        return needs.buyers > 0 and city in needs.buy
    if purpose is Purpose.WATCH:
        return needs.watch.get(city, 0.0) > 0.0
    if purpose is Purpose.ATTACK:
        # a campaign still short of attackers, the first or a further one: b766 s1 bought an Artillery "for the
        # campaign" at t445 the turn after Sparta, its strike, was taken - no campaign left - and broke it up at t446
        return needs.attackers > 0 or any(cn.attackers > 0 for cn in needs.campaigns)
    if purpose is Purpose.AIR_STRIKE:
        return needs.bombers > 0
    if purpose is Purpose.ESCORT:
        return needs.escorts > 0
    if purpose is Purpose.POOL:
        return city in needs.pool
    return True


def still_needed(building: Buildable, knowledge: Knowledge, needs: Needs, city: Position) -> bool:
    """Whether a unit being built still answers a need (an improvement always counts as needed)."""
    stats = knowledge.unit(building) if isinstance(building, UnitType) else None
    if stats is None:
        return True
    role = stats.role
    if role is Role.SETTLER:
        return needs.settlers > 0 or needs.workers > 0
    if role is Role.EXPLORER:
        return (needs.explorers > 0 and needs.hidden is None) or bool(needs.scouts.get(city))
    if role is Role.DIPLOMAT:
        # (H148 / H179 rev 4: one for the walls of the campaign's city, while it adds to the strike - bot.strike_gains)
        return needs.agents > 0 or (needs.buyers > 0 and city in needs.buy) or needs.watch.get(city, 0.0) > 0.0 \
            or bool(needs.scouts.get(city)) \
            or (isinstance(building, UnitType) and needs.strike_gain.get(building, 0.0) > 0.0)
    if role is Role.SHIP:
        return needs.ships > 0 or (needs.carriers > 0 and stats.hold > 0) \
            or (needs.escorts > 0 and _escort_able(stats))
    if role is Role.TRADER:
        return bool(needs.wonders) or city in needs.trade_routes
    if role is Role.ATTACKER:
        # ... where it adds to a strike worth its war (bot.strike_gains), as far as that is fought out: kept as the
        # fallback for a shortfall nothing fills, each one came out and was broken up (b589 s2 t396-398, six Catapults
        # "new → retire" while Salamis and Naples kept Catapults "(fallback)")
        def adds(gains: Mapping[UnitType, float]) -> bool:
            return not gains or gains.get(building, 0.0) > 0.0 if isinstance(building, UnitType) else False
        if needs.attackers > 0 and adds(needs.strike_gain) \
                or any(cn.attackers > 0 and adds(cn.strike_gain) for cn in needs.campaigns):
            return True
    if role is Role.ATTACKER and city in needs.pool:
        return True                                   # H198 stage B: the cluster's pool is short
    if role is Role.AIR:
        return needs.bombers > 0 or needs.fighters > 0
    if role in (Role.DEFENDER, Role.ATTACKER):
        return bool(needs.defenders) or needs.explorers > 0
    return True



def _sides_left(needs: Needs, building: int) -> "tuple[CampaignNeed, ...]":
    """The further campaigns' attackers left once `building` attackers are under way elsewhere: the first
    campaign's want filled first, then each further one's in turn (a build is not tagged to a campaign yet)."""
    left = max(0, building - needs.attackers)
    out = []
    for cn in needs.campaigns:
        taken = min(left, cn.attackers)
        left -= taken
        out.append(replace(cn, attackers=cn.attackers - taken))
    return tuple(out)


ATTACKER_REF_COST = 60               # the shields an attacker is reckoned at when the yards are ranked (attack_behind):
                                     # about an Artillery or a Howitzer's, the late game's siege arms
ATTACK_KEEP = 0.5                    # an attacker under way is reckoned this share of its turns against a yard that has
                                     # none (attack_behind): it keeps its slot unless the other would put one out in less
                                     # than half the time - h583a t401-409, 14 of 19 Howitzers begun were given up as
                                     # faster yards took the slots, 36 shields lost


def attack_turns(city: "City", building_attacker: bool) -> float:
    """The turns `city` takes to put out an attacker of ATTACKER_REF_COST: its box counted where it builds one."""
    left = ATTACKER_REF_COST - (city.shields_stored if building_attacker else 0)
    return max(0, left) / max(1, city.shields_per_turn)


def attack_behind(cities: "Iterable[City]", purposes: Mapping[Position, Purpose], at: Position) -> frozenset[Position]:
    """The cities building an attacker that would put it out later than `at` would (attack_turns; of two alike, the
    one at the lower position goes first): their attacker slots are not counted against `at` - the campaigns'
    attackers are given to the yards that make them soonest, whatever the order the cities are reviewed in. Program F3: b1113 s1's slots went one to one to the first cities that claimed
    them, however slow, and the rest of the realm built Freight and Capitalization with campaigns "N short" for 95
    turns. A yard with an attacker under way is reckoned at ATTACK_KEEP of its turns against one that has none, so a
    slot changes hands only for a yard much faster."""
    listed = list(cities)
    here = next((c for c in listed if c.position == at), None)
    if here is None:
        return frozenset()
    building = purposes.get(at) is Purpose.ATTACK
    mine = (attack_turns(here, building) * (ATTACK_KEEP if building else 1.0), at)
    return frozenset(c.position for c in listed if c.position != at and purposes.get(c.position) is Purpose.ATTACK
                     and (attack_turns(c, True) * ATTACK_KEEP, c.position) > mine)


ESCORT_KEEP = ATTACK_KEEP            # an escort under way is reckoned this share of its turns against a yard that has
                                     # none (escort_behind), as an attacker is


def escort_sail(belief: Belief, at: Position, ports: Iterable[Position], moves: int) -> float:
    """The turns a warship from `at` sails to the nearest of the crossings' `ports` (none known: nothing)."""
    return min((belief.distance(at, p) for p in ports), default=0) / max(1, moves)


def escort_turns(city: "City", cost: int, building_escort: bool, sail: float) -> float:
    """The turns `city` takes to put an escort of `cost` at a crossing's port: its build left (its box counted where
    it builds one) and the sail."""
    left = cost - (city.shields_stored if building_escort else 0)
    return max(0, left) / max(1, city.shields_per_turn) + sail


def escort_behind(cities: "Iterable[City]", purposes: Mapping[Position, Purpose], at: Position,
                  cost: Callable[["City"], int], sail: Callable[[Position], float]) -> frozenset[Position]:
    """The cities building an escort that would put it at the crossing's port later than `at` would (escort_turns at
    `cost`, a city's warship under way or else the kind wanted, `sail` the turns from a city to the nearest port; of
    two alike, the lower position goes first): their escort
    slots are not counted against `at`, as attack_behind gives the attackers. Program F6: h601a's escorts went to
    Veii (8 shields a turn) and Curia (3), h601b's to Augustadorum (2), 20-40 turns out, while faster ports on the
    same seas built Freight. An escort under way is reckoned at ESCORT_KEEP of its turns against a yard that has
    none."""
    listed = list(cities)
    here = next((c for c in listed if c.position == at), None)
    if here is None:
        return frozenset()
    building = purposes.get(at) is Purpose.ESCORT
    mine = (escort_turns(here, cost(here), building, sail(at)) * (ESCORT_KEEP if building else 1.0), at)
    return frozenset(c.position for c in listed if c.position != at and purposes.get(c.position) is Purpose.ESCORT
                     and (escort_turns(c, cost(c), True, sail(c.position)) * ESCORT_KEEP, c.position) > mine)


AGENT_PURPOSES = (Purpose.EXPLORE, Purpose.LOOK, Purpose.WATCH, Purpose.BUY)   # what an agent (or an Explorer) is
                                     # built for: one under way elsewhere counts against the next (operations.agent_brake)


def remaining_needs(needs: Needs, purposes_elsewhere: Iterable[Purpose],
                    guards_elsewhere: Iterable[Position] = (), sites_elsewhere: Iterable[Position] = (),
                    sites_here: int = 0) -> Needs:
    """The needs left for one city once what the other cities already build for them is counted. `guards_elsewhere`:
    the cities other cities build a guard for, one entry per guard; `sites_elsewhere`: the sites other cities build
    a settler for. `sites_here`: the open sites on the city's own land that no settler under way there is left for - a
    settler ordered on another land for no site by name takes none of their places (b185 s1 t150-162, three lands: five
    such orders filled the count of four to seven, and the yards beside five sites worth 215 to 650 were offered none)."""
    count = Counter(purposes_elsewhere)
    guards = Counter(guards_elsewhere)
    taken = frozenset(sites_elsewhere)
    # H148: one spy for the walls built at a time (the next is reckoned with it under way: bot.strike_gains)
    gain = {n: g for n, g in needs.strike_gain.items() if not (count[Purpose.SABOTEUR] and n.key is UnitKey.SPY)}
    defenders = {c: n - guards[c] for c, n in needs.defenders.items() if n - guards[c] > 0}
    settlers = max(0, needs.settlers - count[Purpose.SETTLE], min(sites_here, needs.settlers - len(taken)))
    return replace(needs, defenders=defenders, strike_gain=gain, settlers=settlers,
                   open_sites=tuple(s for s in needs.open_sites if s.position not in taken),
                   workers=max(0, needs.workers - count[Purpose.IMPROVE_LAND]),
                   worker_gains=needs.worker_gains[count[Purpose.IMPROVE_LAND]:],
                   explorers=max(0, needs.explorers - count[Purpose.EXPLORE]),
                   scouts={c: spots[count[Purpose.EXPLORE]:] for c, spots in needs.scouts.items()
                           if len(spots) > count[Purpose.EXPLORE]},
                   agents_have=needs.agents_have + sum(count[p] for p in AGENT_PURPOSES),
                   errands=needs.errands if count[Purpose.LOOK] < needs.agents else {},
                   ships=max(0, needs.ships - count[Purpose.SHIP]),
                   carriers=max(0, needs.carriers - count[Purpose.CARRY]),
                   escorts=max(0, needs.escorts - count[Purpose.ESCORT]),
                   attackers=max(0, needs.attackers - count[Purpose.ATTACK]),
                   campaigns=_sides_left(needs, count[Purpose.ATTACK]),
                   agents=max(0, needs.agents - count[Purpose.LOOK]),
                   buyers=max(0, needs.buyers - count[Purpose.BUY]),
                   watch=needs.watch if count[Purpose.WATCH] == 0 else {},
                   bombers=max(0, needs.bombers - count[Purpose.AIR_STRIKE]),
                   fighters=max(0, needs.fighters - count[Purpose.AIR_DEFENCE]),
                   wonders=_less_help(needs.wonders, count[Purpose.HELP_WONDER] * CARAVAN_SHIELDS))


def _less_help(wonders: "Mapping[Position, WonderHelp]", shields: int) -> "dict[Position, WonderHelp]":
    """The wonders still short once `shields` more are on their way in caravans (the dearest shields filled first)."""
    out: dict[Position, WonderHelp] = {}
    left = shields
    for c, h in sorted(wonders.items(), key=lambda ch: -ch[1].per_shield):
        taken = min(left, h.shields)
        left -= taken
        if h.shields - taken >= CARAVAN_SHIELDS:
            out[c] = WonderHelp(h.per_shield, h.shields - taken)
    return out


BUY_RESERVE = 20                     # gold kept back, plus this much per city, for a city suddenly attacked
BUY_RESERVE_PER_CITY = 3
GOLD_PER_SHIELD = 2.0                # what a shield of a build is worth in gold: about what the game asks for the last few
IDLE_GOLD = 10.0                     # reserves in the treasury at which gold's worth per coin has halved
GOLD_WORTH_MAX = 1.2                 # shields a gold is worth at most (gold_worth): below the reserve, every coin -
                                     # about a beaker's weight, so taxes rise while purchases worth making wait and
                                     # fall when none does. At 1.5 the rates went 80 % taxes at turn 99 and the bench
                                     # realms had 26 advances at turn 207 for 30; at 0.8 they went 10 % and the
                                     # shield-poor start (early-b) bought no settler, 15 cities for 21
LOW_GOLD_INERTIA = 4.0               # how steeply the bar for a purchase that is not urgent rises as gold nears the reserve


class Urgency(Enum):
    EMERGENCY = "emergency"          # a guard for a city under threat: may spend everything
    URGENT = "urgent"                # the first guard of a city with nobody in it: bought with the gold above the reserve
    NORMAL = "normal"                # anything else: bought where its gain is worth the gold, as the treasury stands


@dataclass(frozen=True)
class PurchaseCandidate:
    """A city's build as a purchase: what it would bring, and what it costs."""
    city: Position
    item: Buildable
    purpose: Purpose
    urgency: Urgency
    value: float                     # what the build is worth once done, in shield equivalents (the review's value,
                                     # its own building not discounted: BuildChoice.once_done)
    turns: int                       # turns the city would take to finish it on its own
    price: int                       # the game's price, or `estimated_price` before it is asked
    empty: bool = False              # nothing in the box yet: the game asks twice what a turn's shields make it
    fills: bool = True               # ... and a turn puts shields in it (not where the city's units take all it makes)
    change_from: Buildable | None = None   # what the city builds now, where `item` is a guard chosen in its place
    why: str = ""                    # ... and why that guard
    gain: float | None = None        # what buying now brings, in shield equivalents, where it is known outright (the
                                     # Apollo Program: the landing it brings forward) - else `value` had now, discounted
    relay_to: Position | None = None # a guard bought here to walk to this city of ours, empty with no shield to spare


@dataclass
class PurchaseRound:
    """A turn's purchases as they go: the treasury, the reserve kept, the cities' purchases not yet decided (the
    overview's, as each visit leaves them), those made, and how many came out otherwise than planned. Mutable: one
    turn's bookkeeping, not a snapshot."""
    gold_before: int
    gold: int
    reserve: int
    besieged: bool                   # a city of ours at real risk (the guards in danger are bought first)
    pending: dict[Position, PurchaseCandidate]
    bought: list[PurchaseCandidate] = field(default_factory=list)
    misplanned: int = 0
    income: int = 0                  # the treasury's net a turn (the tax window): how soon a guard saved for is bought


def purchase_gain(c: PurchaseCandidate, discount: float) -> float:
    """What buying now is worth in gold: the build's value, had now rather than in `turns` turns."""
    if c.gain is not None:
        return c.gain * GOLD_PER_SHIELD
    return c.value * (1.0 - discount ** c.turns) * GOLD_PER_SHIELD


def worth_waiting(c: PurchaseCandidate, discount: float) -> bool:
    """Whether a purchase is better made next turn: the box is empty, and the game asks twice for an empty one - the
    build a turn sooner is worth less than the half of the price a turn's shields save. A guard in danger never waits
    here: its wait is weighed against the city's danger before it comes to the plan (bot.guard_waits). Nor does one wait where the city's units take every shield it makes: its box is as empty next turn (t230f006 t324-350, a democracy with
    12 000 gold: New Viroconium's Colosseum, worth 400 for 400 gold, waited to the end for a shield that never came)."""
    if not c.empty or not c.fills or c.urgency is not Urgency.NORMAL or c.turns <= 1:
        return False
    sooner = c.gain / c.turns * GOLD_PER_SHIELD if c.gain is not None \
        else c.value * (discount ** (c.turns - 1) - discount ** c.turns) * GOLD_PER_SHIELD
    return sooner < c.price / 2


SAVE_REACH = 2.0                       # a guard in danger left unbought for want of gold is saved for (plan_purchases)
                                       # while its price is within this many times the treasury


def hurdle(gold_after: int, reserve: int) -> float:
    """How much gain a purchase that is not urgent must bring per gold. Nearing the reserve, steeply more than the gold
    - the reserve is there for a city attacked out of nowhere, and a treasury spent on a Library has nothing left for
    it; below the reserve, nothing is bought but guards in danger. Far above it, less and less: gold that lies idle
    earns nothing, and a treasury of many reserves is worth little more per coin than what it can buy (30000 gold
    stood unspent while two purchases a turn were made)."""
    if gold_after < reserve:
        return float("inf")
    times = gold_after / max(1, reserve)
    return (1.0 + LOW_GOLD_INERTIA / times ** 2) / (1.0 + times / IDLE_GOLD)


def treasury_damping(treasury: float, net: float, scale: float, look: int) -> float:
    """What a coin of a rates option's net is worth, as a share, against the treasury it piles up: gold that lies idle
    earns nothing (as `hurdle`), halved at `scale` (IDLE_GOLD reserves); the whole net is damped by the treasury
    `look` turns on."""
    return 1.0 / (1.0 + max(0.0, treasury + look * net) / scale)


def earmarked_gold(candidates: "Iterable[PurchaseCandidate]", bought: "Iterable[PurchaseCandidate]",
                   discount: float) -> int:
    """The gold the guards in danger left unbought would take, those worth their price (purchase_gain at least the
    price): gold the treasury would spend at once, which `treasury_damping` must not count as lying idle. b835 s1
    t377-381 (a democracy losing two cities a turn): Seleucia's Mech. Inf. 218 gold for a gain of 644, Caesaraugusta's
    184 for 608, Curia's 197 for 610 stood unbought with 30-176 gold in the treasury, and the rates held 20 % taxes,
    50-60 % science - 50/20's net of 454 a turn damped to a fifth as if it piled up for ten turns."""
    return sum(c.price for c in _earmarked(candidates, bought, discount))


def danger_gold(candidates: "Iterable[PurchaseCandidate]", bought: "Iterable[PurchaseCandidate]") -> int:
    """H214: the gold every guard in danger left unbought would take, worth its price or not - `plan_purchases` buys
    each one the treasury can pay for, whatever its gain, so gold coming in up to this sum is spent at once, not left
    idle (earmarked_gold counts only those worth their price). b158 s1 t392-412 (a democracy at war, 60 % luxury):
    Augustadorum's, Capua's and Genoa's Riflemen 320 gold each stood unbought, none of them earmarked, while the rates
    kept 20/20 (net 0-9) over 30/10 (net ~115) with 9-33 gold in the treasury; seven cities fell t402-414."""
    taken = list(bought)
    return sum(c.price for c in candidates if c not in taken and c.urgency is Urgency.EMERGENCY and c.price > 0)


def _earmarked(candidates: "Iterable[PurchaseCandidate]", bought: "Iterable[PurchaseCandidate]",
               discount: float) -> list[PurchaseCandidate]:
    taken = list(bought)
    return [c for c in candidates if c not in taken and c.urgency is Urgency.EMERGENCY and c.price > 0
            and purchase_gain(c, discount) >= c.price]


def earmark_worth(candidates: "Iterable[PurchaseCandidate]", bought: "Iterable[PurchaseCandidate]",
                  discount: float) -> float:
    """Shields a gold of the earmark (earmarked_gold) is worth: the unbought guards' gain over their price, as
    `gold_worth` prices a build - but not capped at GOLD_WORTH_MAX, which is the worth of a coin below the reserve
    with no particular purchase waiting on it. 0 with nothing earmarked."""
    waiting = _earmarked(candidates, bought, discount)
    price = sum(c.price for c in waiting)
    return sum(purchase_gain(c, discount) for c in waiting) / price / GOLD_PER_SHIELD if price > 0 else 0.0


def shortfall_filled(net: float, shortfall: float, look: int) -> float:
    """The part of a rates option's net a turn that makes up the treasury's `shortfall` for the guards in danger
    worth their price (earmarked_gold less the treasury) within `look` turns - the gold that buys them as it comes in,
    at their gain per gold (earmark_worth) rather than at a coin's worth below the reserve. b839 s2 t128-138: Izibia's
    Phalanx in danger, 52 gold for a gain of 253, unbought for want of 33 gold for ten turns while the rates kept
    30/70 (net 1) against 50/50 (net 11) by half a point; each was a gold at GOLD_WORTH_MAX."""
    return min(max(0.0, net) * look, max(0.0, shortfall)) / max(1, look)


def gold_worth(candidates: "Iterable[PurchaseCandidate]", bought: "Iterable[PurchaseCandidate]", gold: int,
               reserve: int, discount: float) -> float:
    """What a gold is worth in shields, from what it could buy: the best gain per gold among the builds not bought
    this turn (purchase_gain, in gold, over GOLD_PER_SHIELD), GOLD_IN_SHIELDS at the least - and GOLD_WORTH_MAX
    while the treasury stands below its reserve, where every coin is the next guard's. The tax rates are set by it
    (bot.review_rates): gold had no price, the rates were the most science the treasury allowed, and 44 % of all
    the gold spent went to guards bought in an emergency."""
    if gold < reserve:
        return GOLD_WORTH_MAX
    taken = list(bought)
    # only the builds the treasury cannot pay for: one left for its hurdle, or to wait a turn for its empty box,
    # would not be bought with more gold either - priced by those, the rates raised taxes for gold that lay idle
    # (264 gold at turn 207 for 110, and fewer cities, in the bench)
    short = [c for c in candidates if c not in taken and c.price > 0
             and gold - c.price < (0 if c.urgency is not Urgency.NORMAL else reserve)
             and not worth_waiting(c, discount)]
    best = max((purchase_gain(c, discount) / c.price / GOLD_PER_SHIELD for c in short), default=0.0)
    return min(GOLD_WORTH_MAX, max(GOLD_IN_SHIELDS, best))


def plan_purchases(candidates: "Iterable[PurchaseCandidate]", gold: int, reserve: int, discount: float,
                   income: int = 0) -> list[PurchaseCandidate]:
    """What to buy this turn, looking at every city's build at once: the guards in danger first (with all there is),
    then the empty cities' first guards (above the reserve), then the rest by gain per gold, each while its gain is
    worth what it costs as the treasury then stands. There is no count of purchases a turn: a rich treasury buys every
    build worth having now, a poor one keeps its reserve for the day a city is attacked. A guard in danger the
    treasury falls short of, which the turn's `income` buys sooner than its city builds it, is saved for: a lesser
    guard is bought before it only where its gain beats what the delay costs the one saved for (saving_cost)."""
    rank = {Urgency.EMERGENCY: 0, Urgency.URGENT: 1, Urgency.NORMAL: 2}
    ordered = sorted(candidates, key=lambda c: (rank[c.urgency], -purchase_gain(c, discount) / max(1, c.price),
                                                c.city))
    ordered = danger_first(ordered, gold, discount, income)
    out: list[PurchaseCandidate] = []
    start = gold
    saving = float("inf")                             # the cheapest guard in danger the treasury falls short of
    saved: PurchaseCandidate | None = None            # the guard in danger worth most a gold that the income reaches
    for c in ordered:
        after = gold - c.price
        if c.urgency is Urgency.EMERGENCY and c.price > 0 and after < 0:
            saving = min(saving, c.price)
            if saved is None and income > 0 and c.price <= SAVE_REACH * start \
                    and -(-(c.price - gold) // income) < c.turns:
                saved = c
        if c.price <= 0 or after < 0 or worth_waiting(c, discount):
            continue
        if c.urgency is Urgency.EMERGENCY and saved is not None \
                and purchase_gain(c, discount) < saving_cost(saved, c.price, income, discount):
            continue
        # the gold a guard in danger waits for is kept for it, within SAVE_REACH of the treasury (b734 t353-358:
        # Settlers bought while Antium's Musketeers stood unbought at 90 of 54 gold, the city empty)
        kept = reserve if c.urgency is Urgency.EMERGENCY or saving > SAVE_REACH * start else max(reserve, round(saving))
        if c.urgency is Urgency.EMERGENCY \
                or (c.urgency is Urgency.URGENT and after >= kept) \
                or purchase_gain(c, discount) >= c.price * hurdle(after, kept):
            out.append(c)
            gold = after
    return out


def danger_first(ordered: "Sequence[PurchaseCandidate]", gold: int, discount: float,
                 income: int) -> list[PurchaseCandidate]:
    """The purchases in `plan_purchases`' order with the guards in danger that are worth most together within the
    treasury put first: the set of the most gain the gold buys (a knapsack over the few guards in danger), not the
    best gain a gold first until the gold runs out. b134 t392: Veii, Tarentum and Pompeii's guards (gain 278, 188 and
    147 for 150 of 155 gold) went before Rome's Mech. Inf. (gain 626 at 105) - Rome and Veii's (904 at 146) fitted,
    and Rome, the capital with the ship, fell empty that turn. A guard in danger the treasury falls short of that the
    income soon buys (as `plan_purchases` saves for it) keeps out of the set those worth less than the delay costs it
    (`saving_cost`). The rest keep their order behind the set."""
    danger = [c for c in ordered if c.urgency is Urgency.EMERGENCY and c.price > 0]
    if sum(c.price for c in danger) <= gold:
        return list(ordered)                          # every guard in danger is bought: the order is the plan's
    saved = next((c for c in danger if c.price > gold and income > 0 and c.price <= SAVE_REACH * gold
                  and -(-(c.price - gold) // income) < c.turns), None)
    fits = [i for i, c in enumerate(ordered) if c.urgency is Urgency.EMERGENCY and 0 < c.price <= gold
            and (saved is None or purchase_gain(c, discount) >= saving_cost(saved, c.price, income, discount))]
    # the Pareto front of (gold spent → the most gain, the guards taken): a handful of guards, a few states
    front: dict[int, tuple[float, tuple[int, ...]]] = {0: (0.0, ())}
    for i in fits:
        c = ordered[i]
        gain = max(0.0, purchase_gain(c, discount))
        for spent, (got, taken) in list(front.items()):
            now = spent + c.price
            if now <= gold and (now not in front or front[now][0] < got + gain):
                front[now] = (got + gain, taken + (i,))
        kept: dict[int, tuple[float, tuple[int, ...]]] = {}
        most = -1.0
        for spent in sorted(front):                   # a state that spends more for no more gain is dropped
            if front[spent][0] > most:
                kept[spent], most = front[spent], front[spent][0]
        front = kept
    best = max(front.values(), key=lambda v: (v[0], -sum(ordered[i].price for i in v[1])))[1]
    chosen = set(best)
    return [ordered[i] for i in sorted(chosen)] + [c for i, c in enumerate(ordered) if i not in chosen]


def saving_cost(saved: PurchaseCandidate, price: int, income: int, discount: float) -> float:
    """What spending `price` costs the guard in danger saved for: its purchase put off by the turns the income takes to
    make the gold up again, each turn its gain had now spread over the turns its city would take. b763 s2 t507-510:
    Samarra's Mech. Inf. at 218-450 gold (gain 382, 17 turns) was left while guards of gain 7, 7 and 15 were bought
    for 34, 64 and 131 gold elsewhere; Samarra fell at t512."""
    return purchase_gain(saved, discount) / max(1, saved.turns) * price / max(1, income)


def max_price(c: PurchaseCandidate, gold: int, reserve: int, discount: float) -> int:
    """The most the purchase is worth paying as the treasury stands - the limit a single look at the game's offer is
    bought within (0: not worth buying at any price)."""
    low, high = 0, gold
    while low < high:                                 # the acceptable prices run from 1 up to some bound
        mid = (low + high + 1) // 2
        if plan_purchases([replace(c, price=mid)], gold, reserve, discount):
            low = mid
        else:
            high = mid - 1
    return low


@dataclass(frozen=True)
class SpareGold:
    """The treasury as a build review may draw on it: the gold the turn's reviews have not already reckoned on buying
    with, the reserve the purchases keep (`plan_purchases`), and what a turn sooner is worth."""
    gold: int
    reserve: int
    discount: float
    box_a_turn: int | None = None    # H232: the shields a turn puts in the reviewed city's box, its units' keep taken off;
                                     # None (off the arm, or no keep read): its production


NOT_BOUGHT_SO = frozenset({I.CAPITALIZATION, I.SS_STRUCTURAL, I.SS_COMPONENT, I.SS_MODULE})   # never finished; the
                                                                     # ship's parts bought by the space plan's own reckoning


def bought_now(item: Buildable, value: float, cost: int, city: City, spare: SpareGold | None,
               waited: float = 0.0) -> tuple[float, int]:
    """What buying an improvement at once - the city switched to it and the build bought, or the build under way
    bought - adds to its worth over building it, in shield equivalents, and the price reckoned; (0, 0) where the
    purchase plan would not buy it. The same reckoning as `plan_purchases`: the build had `turns` sooner
    (`purchase_gain`) against its price at the hurdle the treasury left stands at - the box as the change leaves it
    (SWITCH_LOSS across the game's kinds of build), and from an empty box, where the game asks twice, bought the turn
    after at the single price where that is worth more (`worth_waiting`'s reasoning). `value` counts `waited` turns of
    the work's own building already (`BuildChoice.waited`), which are what the purchase saves and are
    taken off it."""
    if spare is None or not isinstance(item, ImprovementType) or item.is_wonder or item.key in NOT_BOUGHT_SO \
            or value <= 0.0:
        return 0.0, 0
    same = city.building is not None and build_category(item) == build_category(city.building)
    kept = city.shields_stored if same else int(city.shields_stored * (1.0 - SWITCH_LOSS))
    fills = spare.box_a_turn is None or spare.box_a_turn > 0
    per_turn = max(1, (city.shields_per_turn or 0) if spare.box_a_turn is None else spare.box_a_turn)
    done = float(value * spare.discount ** -waited)
    best = (0.0, 0)
    for wait in ((0, 1) if kept <= 0 and fills else (0,)):
        box = kept + wait * per_turn
        remaining = cost - box
        if remaining <= 0:
            break
        price = estimated_price(remaining, box)
        after = spare.gold - price
        if after < spare.reserve:
            continue
        turns = -(-remaining // per_turn)
        c = PurchaseCandidate(city.position, item, Purpose.IMPROVEMENT, Urgency.NORMAL, done, turns, price,
                              empty=box <= 0, fills=fills)
        if worth_waiting(c, spare.discount):
            continue                                   # the plan waits a turn for this one: the next pass weighs it
        net = (purchase_gain(c, spare.discount) - price * hurdle(after, spare.reserve)) * spare.discount ** wait
        if net / GOLD_PER_SHIELD > best[0]:
            best = (net / GOLD_PER_SHIELD, price)
    return best


def price_floor(city: City, knowledge: Knowledge) -> int:
    """A floor under what the game asks for the rest of the city's build: one gold per missing shield. The manual's
    game asks at least twice that; the margin keeps a purchase from being skipped on a wrong guess."""
    b = city.building
    cost = knowledge.units[b].cost if isinstance(b, UnitType) and b in knowledge.units \
        else knowledge.improvement_cost.get(b, 0) if isinstance(b, ImprovementType) else 0
    return max(0, cost - city.shields_stored)
