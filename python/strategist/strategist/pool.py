"""H198 stage B: the active-defence pool - how many mobile attackers a cluster of our cities keeps, and where.

The project owner's design (2026-12-12, stage B decided 2026-12-13): no attacker kept in every city, but a shared,
unlocked offensive pool for each cluster of cities within reach of each other, reach measured in turns to arrival
over the real roads and railways. Any offensive unit near enough counts, whatever its task. Where the pool is short
of what the cluster wants, the cluster builds one - at peace too: barbarians and the pillage of costly works count.
A poor, safe cluster may want none; a rich, threatened one more than one, stationed for good.

The number comes from a cost function, in the same units as guards and buildings (shields):

- **the worth at stake** of each city (`PoolCity.worth`): its stake as the standings read it, its works (the shields
  of its buildings and of the land works around it) and some turns of its production;
- **the threat**: the quiet one - raids expected a turn (the barbarians' rate, the hazard of the neighbours bound by
  no treaty), each taking the city at the duel's chance against the strongest attacker it may meet and otherwise
  wrecking a share of its works - valued over POOL_HORIZON; and the seen one - the chance a turn the city falls on
  the evidence (units seen, powers at war) - valued over SEEN_HORIZON;
- **the k-th unit's relief** (`relief`): CATCH of the loss it is left to meet. The seen loss is shared over the
  stacks seen in reach (one striker each first, then a second each, ...); the quiet loss comes a raid at a time;
- **against** its price (`unit_price`): its shields and its upkeep over POOL_HORIZON.

The k-th unit is wanted while its relief exceeds its price (`wanted`). The constants are the initial values (pass
199); each names what it is meant to be refit from.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

from civ2bot import civilopedia
from civ2bot.rulebook import UnitType
from civ2bot.world import Improvement, Position
from . import garrison
from .belief import BARBARIANS, Belief
from .defence import ASSAULTS_PER_ATTACKER, ATTACKER_MEMORY, COVER, ERA_ATTACK_SHARE, VETERAN, Standing, _strongest_shown
from .knowledge import Role
from .opponents import Opponent
from .value import annuity

POOL_HORIZON = 20        # turns the quiet threat (barbarians, neighbours bound by no treaty) is valued over: a
                         # stationed unit's term before the cluster is read again. Refit: the turns a pool unit
                         # stands in the second machine's L106 before its first strike, and the bulk's POOL lines
SEEN_HORIZON = 3         # turns the seen threat (the standings' evidence) is valued over: tactics.ARRIVAL_TURNS
                         # and the turn of the strike. Refit: L106's turns from a stack seen to its fight
CATCH = 0.7              # the share of a raid's (or a seen stack's) damage one pool unit in reach averts: L103's
                         # counterstrikes won 0.97 of their fights, times the share that comes in time (guessed
                         # 0.7). Refit: L106's raids met before they did damage, over the raids
RAID_WORKS_SHARE = 0.25  # of a city's works (in shields), what a raid left unmet wrecks - tiles pillaged, a building
                         # sabotaged or lost with the city. Refit: L106 scenario 1's works lost with no pool
RAID_ATTACKERS = 2.0     # the attackers a raid brings (a barbarian band: L88 b's bands, 2-4 units and a Leader): its
                         # chance of taking a city is the city's duel against as many of the strongest attacker it
                         # may meet (defence.Standing.fall). Refit: the bands' sizes in L106
RAID_FALL_UNKNOWN = 0.1  # ... where no attacker is known (the duel is not fought). Refit: as RAID_ATTACKERS
PRODUCTION_TURNS = 10.0  # turns of a city's production counted in its worth: the build lost with it and the turns to
                         # retake it. Refit: none planned - a weight, the owner's "productive" in his words
LAND_WORK_SHIELDS = 10.0  # shields a tile improvement around a city (irrigation, mine, farmland, road, railroad) is
                          # worth: about a Settlers' turns on it. Refit: the shields' worth of the work in L106
LAND_WORKS = frozenset({Improvement.IRRIGATION, Improvement.MINING, Improvement.FARMLAND, Improvement.ROAD,
                        Improvement.RAILROAD})   # the land works counted in a city's works (each LAND_WORK_SHIELDS)
MAX_POOL = 6             # units a cluster is weighed for at most


def raid_fall(st: "Standing", attacker: float | None = None) -> float:
    """The chance a raid left unmet takes the city `st`: its guards' duel (Standing.fall) against RAID_ATTACKERS of
    `attacker` (the raiders' strongest, `raid_attackers`), an assault each; None: the strongest attacker the city may
    meet, any power's, at the seen stacks' ASSAULTS_PER_ATTACKER (L109 read 0.69-0.997 that way against two fortified
    Mech. Inf.) - RAID_FALL_UNKNOWN where none is known."""
    a = st.attacker if attacker is None else attacker
    if a <= 0.0:
        return RAID_FALL_UNKNOWN
    if attacker is None:
        return st.fall(st.guards, evidence=RAID_ATTACKERS * a / (COVER * st.attacker_scale))
    # a raid is one event of the hazard's count: its attackers make an assault each (a band's units fight once and
    # are spent or stand), not the ASSAULTS_PER_ATTACKER a seen stack is read to make over the threat's horizon
    return st.fall(st.guards, attacker=a, evidence=RAID_ATTACKERS * a / (COVER * st.attacker_scale
                                                                         * ASSAULTS_PER_ATTACKER))


def raid_attackers(belief: Belief, era_attack: float, floor: bool = True) -> tuple[float, float]:
    """The attack of the strongest attacker each kind of raider the quiet threat counts may bring (pass 204, L109: a
    barbarian raid had been fought as the strongest attacker any power showed - a peace partner's Howitzers - so two
    fortified Mech. Inf. read 0.69-0.997 to fall to it): the barbarians' - the strongest kind of theirs shown within
    defence.ATTACKER_MEMORY, its attack scaled by the level as the game scales it (civilopedia.attack_multiple), 0
    where none is shown - and the neighbours' that operations.front_hazard counts (bound by no treaty, or a player
    under one short of an alliance): the strongest of them, each at the strongest attacker it showed, or `era_floor`
    where it has shown none (pass 205, L111 (a): Japan, 21 advances against our 98, showed Legions at most and raided
    none of ~2000 city-turns - our own era's floor fought its raids as 0.75 of our Howitzer). `floor` False: the share
    of our own best alone, `era_floor`'s cap not applied (the bulk's shadow reading, bot.say_raid_floor). Parity: only
    the units the player saw, the eras the map draws, and the level it chose."""
    barbarian = shown_attack(belief, BARBARIANS)
    barbarians = 0.0 if barbarian is None else \
        barbarian * civilopedia.attack_multiple(civilopedia.Side.BARBARIAN, civilopedia.Side.OURS)

    def unbound(civ: int) -> bool:
        return civ != BARBARIANS and (not belief.under_treaty(civ) or belief.ruler(civ) is Opponent.PLAYER)
    neighbours = 0.0
    for civ in sorted({p.civ for p in belief.world.powers} - {BARBARIANS, belief.world.my_civ}):
        if unbound(civ):
            shown = shown_attack(belief, civ)
            unseen = era_floor(belief, civ, era_attack) if floor else ERA_ATTACK_SHARE * era_attack
            neighbours = max(neighbours, unseen if shown is None else shown)
    return barbarians, neighbours


def era_floor(belief: Belief, civ: int, era_attack: float) -> float:
    """What a neighbour that has shown no attacker is presumed to raid with: ERA_ATTACK_SHARE of our own best, but no
    more than the strongest attacker of the era its cities are drawn in (garrison.ERA_ATTACKER; the map draws every
    known city's era, civ2.exe 0x56D410) - the visible era style, not our own (pass 207, L116: a neighbour at war that
    had shown nothing read three quarters of our own best attacker, our era rather than its). The share alone where
    none of its cities is known."""
    share = ERA_ATTACK_SHARE * era_attack
    eras = [k.drawn_era for k in belief.world.known_cities if k.owner == civ]
    if not eras:
        return share
    kind = belief.knowledge.unit(garrison.ERA_ATTACKER[max(eras, key=lambda e: garrison.ERA_RANK[e])])
    return share if kind is None else min(share, kind.attack_value)


def shown_attack(belief: Belief, civ: int) -> float | None:
    """The attack of the strongest attacker `civ` has shown within defence.ATTACKER_MEMORY turns: in sight or
    remembered on the map (`_strongest_shown`, veterans counted), or a kind of its arsenal (Belief.arsenal, the last
    turn each kind was seen in its hands; a veteran's where one was seen within the memory, Belief.veterans) - a unit
    killed or gone out of sight is still what its people field (pass
    206, L114: the neighbour's raider fell to 3 when its Howitzer stack died and back to the era's floor once nothing
    was in view). None where it has shown none. Parity: what the player saw, and remembers."""
    seen = _strongest_shown(belief, owner=frozenset({civ}).__contains__)
    best = seen[2] if seen is not None else None
    veterans = belief.veterans.get(civ, {})
    for kind, turn in belief.arsenal.get(civ, {}).items():
        if belief.turn - turn > ATTACKER_MEMORY:
            continue
        stats = belief.knowledge.unit(kind)
        if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT, Role.SHIP):
            continue
        # a kind a veteran of which was seen within the memory is what the people fields at its best, whichever of
        # them is in view now (L116 ar3 t134: the raider fell from 9 to 6 when a green Catapult replaced a veteran's)
        value = stats.attack_value * (VETERAN if belief.turn - veterans.get(kind, -10**9) <= ATTACKER_MEMORY else 1.0)
        if best is None or value > best:
            best = value
    return best


def raid_mix(st: "Standing", barbarian_rate: float, front_rate: float, attackers: tuple[float, float]) -> float:
    """The chance a raid left unmet takes the city `st`, over the raids the quiet threat expects there: the
    barbarians' (`barbarian_rate` a turn, against their strongest) and the unbound neighbours' (`front_rate`, against
    theirs), each by its share of the raids (`raid_attackers`' pair)."""
    total = barbarian_rate + front_rate
    if total <= 0.0:
        return raid_fall(st, attackers[0])
    return (barbarian_rate * raid_fall(st, attackers[0]) + front_rate * raid_fall(st, attackers[1])) / total


def per_turn(risk: float, horizon: int) -> float:
    """The chance a turn of a risk read over `horizon` turns (the risk curve's horizon, belief.THREAT_HORIZON)."""
    if risk <= 0.0:
        return 0.0
    return 1.0 - float((1.0 - min(1.0, risk)) ** (1.0 / max(1, horizon)))


@dataclass(frozen=True)
class PoolCity:
    """A city of ours as the pool weighs it."""
    position: Position
    worth: float         # what is lost with it: its stake, its works, PRODUCTION_TURNS of its production
    works: float         # the shields of its buildings and the land works around it (what a raid wrecks)
    hazard: float        # raids expected to reach it a turn (the barbarians' rate, the unbound neighbours' hazard)
    raid_fall: float     # the chance a raid left unmet takes it (its guards' duel against RAID_ATTACKERS)
    fall_seen: float     # the chance a turn it falls on the evidence (units seen, powers at war)

    @property
    def quiet_loss(self) -> float:
        """What the raids expected cost it a turn: the city with the chance one takes it, else its works' share."""
        return self.hazard * (self.raid_fall * self.worth + (1.0 - self.raid_fall) * RAID_WORKS_SHARE * self.works)

    @property
    def seen_loss(self) -> float:
        """What the threat seen costs it a turn: the city at the chance it falls on the evidence."""
        return self.fall_seen * self.worth


@dataclass(frozen=True)
class Cluster:
    """Our cities a pool unit standing at `hub` reaches within tactics.ARRIVAL_TURNS (`clusters`)."""
    hub: Position
    cities: tuple[PoolCity, ...]
    stacks: int = 0      # the hostile stacks seen that reach its cities within ARRIVAL_TURNS

    @property
    def worth(self) -> float:
        return sum(c.worth for c in self.cities)

    @property
    def quiet_loss(self) -> float:
        return sum(c.quiet_loss for c in self.cities)

    @property
    def seen_loss(self) -> float:
        return sum(c.seen_loss for c in self.cities)

    @property
    def positions(self) -> tuple[Position, ...]:
        return tuple(c.position for c in self.cities)


def clusters(cities: Sequence[PoolCity], reaches: Mapping[Position, frozenset[Position]]) -> tuple[Cluster, ...]:
    """Our cities grouped by reach: the city that reaches the most worth not yet grouped (`reaches`: each city's
    cities within ARRIVAL_TURNS of a pool unit standing in it, itself among them) is a hub, and the cities it reaches
    its cluster; then the next among the rest. Every city in a cluster is within reach of its hub - single linkage
    would chain a cluster along a road farther than any one unit reaches in time. Of equal worth the first in the
    map's order."""
    by_at = {c.position: c for c in cities}
    left = set(by_at)
    out: list[Cluster] = []
    while left:
        def reached(p: Position) -> list[Position]:
            return sorted(q for q in reaches.get(p, frozenset({p})) | {p} if q in left)
        hub = min(left, key=lambda p: (-sum(by_at[q].worth for q in reached(p)), p))
        members = reached(hub)
        out.append(Cluster(hub, tuple(by_at[q] for q in members)))
        left -= set(members)
    return tuple(out)


def relief(cluster: Cluster, k: int, discount: float, left: float = 1e9) -> float:
    """What the k-th pool unit of the cluster (k from 1) takes off its losses, at present value: CATCH of the loss
    the units before it leave. The seen loss is shared over the stacks seen in reach (at least one): the first unit
    of each stack meets its share, a second one CATCH of what the first misses, and so on; it is valued over
    SEEN_HORIZON. The quiet loss comes a raid at a time, the k-th unit meeting what k - 1 miss, over POOL_HORIZON."""
    if k < 1:
        return 0.0
    stacks = max(1, cluster.stacks)
    rank = (k - 1) // stacks
    seen = annuity(cluster.seen_loss / stacks, discount, horizon=SEEN_HORIZON, left=left)
    quiet = annuity(cluster.quiet_loss, discount, horizon=POOL_HORIZON, left=left)
    return CATCH * (1.0 - CATCH) ** rank * seen + CATCH * (1.0 - CATCH) ** (k - 1) * quiet


def unit_price(cost: float, upkeep: float, discount: float, left: float = 1e9) -> float:
    """A pool unit's price: its shields and its upkeep (shields a turn) over POOL_HORIZON."""
    return cost + keep(upkeep, discount, left)


def keep(upkeep: float, discount: float, left: float = 1e9) -> float:
    """A pool unit's upkeep (shields a turn) over POOL_HORIZON, at present value."""
    return annuity(upkeep, discount, horizon=POOL_HORIZON, left=left)


def wanted(cluster: Cluster, cost: float, upkeep: float, discount: float, left: float = 1e9) -> int:
    """How many pool units the cluster wants: the k-th while its relief exceeds its price, MAX_POOL at most."""
    price = unit_price(cost, upkeep, discount, left)
    k = 0
    while k < MAX_POOL and relief(cluster, k + 1, discount, left) > price:
        k += 1
    return k


def fill_score(attack_value: float, moves: int, cost: int) -> float:
    """How well a kind serves the pool, to choose the one a cluster builds: its attack and its reach (moves) a
    shield - the broker's attacker by attack over the root of its cost, its moves counted as reach."""
    return attack_value * math.sqrt(max(1, moves)) / math.sqrt(max(1, cost))


@dataclass(frozen=True)
class Reading:
    """One cluster's pool this turn: what it wants and has, and where it builds the next."""
    cluster: Cluster
    wanted: int
    have: tuple[int, ...]            # the ids of our attackers that reach it within ARRIVAL_TURNS, any task
    places: tuple[float, ...]        # the k-th place's worth at the hub (the allocator's claim), k = 1 .. wanted
    offer: Position | None = None    # the city that builds the next one, where the pool is short
    offer_worth: float = 0.0         # ... worth its relief less its upkeep

    @property
    def short(self) -> int:
        return max(0, self.wanted - len(self.have))

    @property
    def backed(self) -> bool:
        """Whether a hostile stack seen within reach backs the places (the owner's option (b), 2026-12-13): backed,
        they claim any attacker at their full worth; valued by the quiet threat alone, they yield to the campaigns -
        only a unit no campaign counts on is claimed (operations.allocate) - until a stack seen re-claims them."""
        return self.cluster.stacks > 0


@dataclass(frozen=True)
class Places:
    """A cluster's pool places as the allocator offers them at its hub (Reading.places, Reading.backed)."""
    worths: tuple[float, ...]        # the k-th place's worth, k = 1 .. wanted
    backed: bool                     # a stack seen backs them: claimed at their worth from a campaign too


def fill_city(cluster: Cluster, production: Mapping[Position, int],
              held: frozenset[Position] = frozenset()) -> Position:
    """The cluster's city that builds its next pool unit: the one with the most production among those whose build
    the broker weighs, the hub of equals. `held`: the cities whose build is decided before the broker's offers are
    weighed (bot.review_build: a spaceship plan's yard, a wonder kept for the shields in it) - an offer there is
    never weighed at all (L106: Barcelona, the cluster's best producer, took the Apollo Program by the space plan
    and the pool's Howitzer offered to it went unbuilt for ten turns of war). Where every city is held, the best
    producer still."""
    free = [p for p in cluster.positions if p not in held] or list(cluster.positions)
    return min(free, key=lambda p: (-production.get(p, 0), p != cluster.hub, p))


def read(cluster: Cluster, have: Sequence[int], cost: float, upkeep: float, discount: float,
         production: Mapping[Position, int], left: float = 1e9,
         held: frozenset[Position] = frozenset()) -> Reading:
    """The cluster's pool: the units it wants, the places the allocator offers at its hub (each its relief), and
    the build offered where it has fewer than it wants - the next unit's relief less its upkeep (its shields are the
    build's cost), in the cluster's city with the most production whose build the broker weighs (`fill_city`)."""
    k = wanted(cluster, cost, upkeep, discount, left)
    places = tuple(relief(cluster, i, discount, left) for i in range(1, k + 1))
    if len(have) >= k:
        return Reading(cluster, k, tuple(have), places)
    worth = relief(cluster, len(have) + 1, discount, left) - keep(upkeep, discount, left)
    return Reading(cluster, k, tuple(have), places, fill_city(cluster, production, held), worth)


@dataclass(frozen=True)
class PoolOffer:
    """The build a short pool offers its fill city (broker: Purpose.POOL)."""
    hub: Position
    kind: UnitType
    worth: float
