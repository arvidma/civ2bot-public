"""LM2: where an attacker waiting for its campaign's strike ends its turn.

A stack in the open dies with its defender: one attack that wins takes every unit on the tile. In a city or a fortress
it does not - each unit there is fought on its own. A force that waits for its strike - the rest of it on the way,
the strike timed some turns ahead, or a pause with the target's owner holding it back (LM) - therefore waits in a city
of ours or a fortress where one lies near enough, and otherwise spread over tiles of its own rather than stacked on
one. b1025 t376: a force kept through a Babylonian cease-fire waited stacked, and the breach killed stacks of 6, 11
and 6 - 27 units in one turn.

That shelter is weighed against what the walk to it costs: the turns lost on the way back to the city. Only where the
walk does not hold the strike up - the unit, going by the shelter and waiting there, still stands beside the city
before the turn the strike is timed for (`via < when`) - does it go; where the strike is too near, it keeps its
stand. Each turn the timing is read again, so a unit in shelter leaves it as soon as the strike would wait for it.

Near the city the force already picks its own tiles round it (approach.py, its SPREAD): a unit within approach.REACH
of the city is left to that, unless a shelter takes it out of the ring.

`place` reckons the walks by the timing's own costed way, so the attacker the strike waits for closes. Rev 5 puts the waiting
to work (`raid`, `fort_post`) and prices a treaty's hold on the force (`TreatyHold`: break timed, release, hold).

Pure: `place()` from the belief and the waiting units.
"""
from __future__ import annotations

import heapq
import math
from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, Iterable, Mapping

from civ2bot.rulebook import Domain, UnitType
from civ2bot.world import Improvement, Position, Unit
from civ2bot import kit
from . import approach
from .belief import FORCE_FADE, Belief
from . import strike
from .knowledge import Role, UnitStats
from .operation import DISCOUNT, UPKEEP, field_loss

SHELTER_LEG = "shelter"              # the ATTACK task's leg of a unit sent to wait in a shelter or spread (tactics.act)
SHELTER_REACH = 8                    # tiles from the target within which a city of ours or a fortress is a shelter


class Choice(Enum):
    """Where the waiting unit ends its turn."""
    SHELTER = "shelter"              # a city of ours or a fortress (no stack dies there with its defender)
    SPREAD = "spread"                # a tile beside its stand with no unit of ours on it
    STAY = "stay"                    # its stand as the campaign gives it


class Reason(Enum):
    """Why the unit waits where it does."""
    SHELTERED = "sheltered"          # its stand is a city of ours or a fortress (a staging city to gather in)
    TAKEN = "taken"                  # a shelter or a free tile that does not hold the strike up
    ALONE = "alone"                  # no other unit of ours on its tile: nothing to spread
    RING = "ring"                    # beside the city's ring, which picks its own tile (approach.stand)
    NO_SLACK = "no slack"            # a shelter or a free tile there is, but the walk would hold the strike up
    NONE_NEAR = "none near"          # no shelter, nor a free tile, within its reach
    BINDING = "binding"              # H99 proto: the strike waits for this unit's own walk - it closes, no detour
    UNPLACED = "unplaced"            # H99 pre: no waiting placement at all (the campaign's stand, as before LM2)
    MUSTER = "muster"                # H99 proto: beyond SHELTER_REACH with slack - it walks on to the muster
    PILLAGE = "pillage"              # H99 proto (rev 3): spread to a tile it pillages while it waits
    RAID = "raid"                    # H99 proto (rev 5): beside a weak enemy in the open it beats, back in time
    FORTIFY = "fortify"              # H99 proto (rev 5): fortified on a guard post in front of the staging city
    NIGHT = "night"                  # H99 proto (rev 13): a binding unit's night out on the advance, on the tile of
                                     # its way it reaches this turn at no delay that is safest (night_stand)
    NIGHT_HOLD = "night hold"        # ... held a turn in its shelter: the night out's risk beyond a turn's delay
    NIGHT_BACK = "night back"        # H99 proto (rev 17): a force already in the open spends a risky night a turn back,
                                     # spread (night_back) - its risk and a turn's delay below the night out's risk
    WALK_NIGHT = "walk night"        # H99 proto (rev 14): a unit walking to the muster or the staging point with slack,
                                     # whose walk would end the turn in the enemy's reach, kept on a safer tile (walk_night)
    NUCLEAR = "nuclear"              # program b1113 (pass 587): sent from a shelter whose stack the nuclear strikes go
                                     # for (NUCLEAR_PER_CITY waiting there already) to another place in time
    NUCLEAR_KEPT = "nuclear kept"    # ... left in that stack: no other place it reaches in time


# the placements on a strike's own way: the strike waits for the unit's walk (binding, its night out on it, or the
# night a turn back the force in the open spends) - the retask wakes these first (bot.retask_worth)
BINDING_REASONS = frozenset({Reason.BINDING, Reason.NIGHT, Reason.NIGHT_HOLD, Reason.NIGHT_BACK})


@dataclass(frozen=True)
class Waiter:
    """A unit of a campaign whose strike is not this turn: its stand (the task's tile), the city it is for, its moves
    a turn, and the turn the strike is timed for (`when`, turns from now)."""
    unit: Unit
    stand: Position
    aim: Position
    pace: int
    when: int


@dataclass(frozen=True)
class Waiting:
    """Where a waiting unit ends its turn (`tile`), and the reckoning: the turns going by it adds to the unit's way
    to the city (`extra`) against the turns the strike's timing leaves it (`allowed`)."""
    unit: int
    aim: Position
    choice: Choice
    reason: Reason
    tile: Position
    extra: int
    allowed: int
    foe: Position | None = None          # rev 5: a raid's enemy (Reason.RAID), with the odds and gain it was taken at
    odds: float = 0.0
    gain: float = 0.0
    risk: float = 0.0                    # rev 13: the chance the unit dies in the night on its tile (night_risk)
    avoided: float = 0.0                 # rev 14: the night risk where its walk would have ended (Reason.WALK_NIGHT)

    @property
    def moves(self) -> bool:
        """Whether the unit is sent somewhere else than its stand."""
        return self.choice is not Choice.STAY or self.reason is Reason.ALONE


def turns_beside(belief: Belief, p: Position, aim: Position, pace: int) -> int:
    """The turns a unit of `pace` moves a turn takes from `p` to a tile beside the city (the tiles, not the roads)."""
    return -(-max(0, belief.distance(p, aim) - 1) // max(1, pace))


def sheltered(belief: Belief, p: Position) -> bool:
    """Whether a stack on the tile is safe from dying with its defender: a city of ours, or a fortress."""
    if belief.my_city_at(p) is not None:
        return True
    t = belief.tile(p)
    return t is not None and Improvement.FORTRESS in t.improvements


def shelters(belief: Belief, aim: Position) -> list[Position]:
    """The cities of ours and the fortresses within SHELTER_REACH of the city, on its land, none a foreign unit or
    city holds."""
    land = belief.continent(aim)
    out = []
    for p in belief.within(aim, SHELTER_REACH):
        t = belief.tile(p)
        if p == aim or t is None or not t.terrain.is_land or p in belief.foreign_occupied \
                or belief.continent(p) != land or not sheltered(belief, p):
            continue
        out.append(p)
    return out


# --- the waiting reckoned in the timing's own arithmetic -----------------------------------------------------------
#
# A test by tiles alone reads the walk in tiles (`turns_beside`, a whole turn a step) while the strike's timing
# (operation.decide) reads each attacker's arrival by the costed way in (Belief.walk_in: terrain, roads, the zones of
# control fought through) - and its `when` is read from where the units stand. A force sheltered where the costed way
# makes it the strike's last arrival sees `via < when` hold by construction (the tile walk is a turn shorter than the
# costed one): it waits in the shelter for a strike that waits for it (b1038 Madras, b1039 Zariqum, b1042 Byzantium,
# b1044 Viborg: 10-23 turns "strike in 2" with the force complete, dropped as "come no nearer"). `place` reckons
# every walk by the costed way, so an attacker whose own arrival is the strike's turn (`eta >= bound`) is binding and
# closes, and only one with slack (`eta < bound`) waits elsewhere - in a shelter it can still leave in time (a turn
# spent getting there, then the costed way in: `via <= bound`), else spread over free tiles in reach this turn, each
# tile priced by the stack on it (it dies with its defender), its ground, the enemy beside it and - while the strike
# is two turns or more off - the city's walls beside it.

H99_REV = 18                         # the prototype's revision, said in its arm line (iterated by the loop)
MIX_WHEN = 2                         # rev 8: the attackers beyond the minimal mix are cut only from a strike this many
                                     # turns off or nearer (its final advance) ...
MIX_TAKEN = 0.5                      # ... whose best assault takes the city at least this likely: rev 7 cut 127 of 522
                                     # times from a strike 5+ turns off (b1069 s1 Lutetia "2 of 3 beyond the mix of 1,
                                     # offered 0, the strike in 13" while no force was on its way) - a strike not in hand
                                     # has no stable mix, and the cut slowed its gathering
MIX_STABLE = 2                       # rev 7: turns running the best strike must stand above its minimal mix before the
                                     # attackers beyond it are offered only what they add (one turn's estimate wobbles)
WAIT_STACK = 3.0                     # another of ours on an open tile: more than a turn - the stack dies whole
WAIT_GROUND = 1.5                    # a step of defence from the ground (approach.ground)
WAIT_EXPOSED = 1.0                   # an enemy unit seen beside the tile this turn
WAIT_WALLS = 2.0                     # beside the target while the strike is two turns or more off: its sorties
WAIT_STEP = 0.5                      # a turn's moves spent getting to the tile (no shuttling for nothing)
WAIT_PULL = 0.5                      # a tile further from the staging point (the force waits round it, not strewn)
WAIT_NUCLEAR = 4.0                   # program b1113 (pass 587): a spread tile within a strike's blast (a tile) of a
                                     # stack the nuclear strikes go for - above WAIT_STACK: it dies with that stack
WAIT_PILLAGE = 1.0                   # rev 3: a tile the waiting unit pillages (land an enemy city works, improved): a
                                     # turn's work instead of an idle one (tactics._pillage carries it out)
IDLE_COST = 0.04                     # a waiting unit's idle turn, as a share of its shields (operation.WAIT_RISK's
                                     # scale), beside its upkeep (operation.UPKEEP): idle_price
LOAN_MARGIN = 0.15                   # rev 3: a campaign borrows a waiting unit when what it gains by striking sooner
                                     # (and the idle turns the loan saves) beats the lender's delay by this share
LOAN_MIN_SHARE = 0.05                # ... and is at least this share of the borrower's best strike (the estimates'
                                     # noise is no reason to move a unit)
LOAN_TRIES = 3                       # the units nearest the borrower by its way in weighed for each loan
LOAN_MAX = 2                         # loans a campaign takes in a turn
WAIT_SPREAD_TILES = 3                # tiles from the unit a spread tile may lie (this turn's moves bound it too)
STAGE_TILES = 5                      # rev 3: tiles from the target from which a staging point counts as clear of it
STAGE_NEAR = 0.75                    # ... each tile nearer than that: its sorties, its sight of the force
STAGE_ADVANCE = 1.0                  # ... each turn the final advance takes beyond the first (one coordinated move)
STAGE_OPEN = 2.0                     # ... a staging point that is no city of ours or fortress (the force spreads)
STAGE_FORT = 0.5                     # ... a fortress rather than a city of ours
STAGE_ENEMY = 1.0                    # ... each enemy unit seen within STAGE_ENEMY_REACH of it
STAGE_ENEMY_REACH = 3
STAGE_KEEP = 1.0                     # rev 4: the last turn's staging point is kept unless another beats it by more than
                                     # this - b1050 Madrid t401-t417 flipped (47,9)/(49,19)/(48,16)/(54,12) turn by turn
                                     # as the force's pace and the enemy seen changed, the waiters walking to and fro
ENOUGH_MARGIN = 0.25                 # rev 2: a strike that can go now goes when the best later one is worth no more
                                     # than this share over it (operation.WAIT_MARGIN 0.1 in the other cells): every
                                     # turn waited the garrison may grow and the estimate of the later one is less sure
ENOUGH_STUCK = 0.1                   # ... more a turn the strike's promise has stood no nearer (operation.missed) -
                                     # b1039 Zariqum: "now 2,300-3,200 with 3, best 3,000-4,850 in 2 with 5" 20 turns
ENOUGH_MAX = 0.5                     # ... up to this: half the best later strike's worth in hand goes
RAID_ODDS = 0.7                      # rev 5: the odds a waiting unit's raid needs (above tactics.attack_gain's floor)
RAID_SPARE = 1                       # ... the turns it keeps in hand after the raid's way back (a fight's wounds)
RAID_TILES = 2                       # ... the tiles from the unit within which an enemy in the open is raided this turn
FORT_GROUND = 1.5                    # rev 5: the ground's defence a guard post needs to be worth a waiting unit's stand
                                     # (approach.ground: hills, forest, jungle, swamp, mountains, a river or fortress)
FORT_REACH = 3                       # ... tiles from the staging point (a city of ours or a fortress) it may lie
FORT_DEFENCE = 2                     # ... the defence a unit needs to stand there alone (no siege engine out in front)
TREATY_HORIZON = 100                 # rev 5: the turns at most a treaty's hold is reckoned over (its expected length,
                                     # image.Ledger.expected_length, is some 400-700 turns for a people that broke none)
RELEASE_REGATHER = 3                 # ... the turns a released force takes to stand again at the staging point when the
                                     # pause ends: the strike's delay then, paid on the chance it ends in the horizon,
                                     # discounted to when it does (end_weight)
RELEASE_REGATHER_ALL = 8             # rev 9: the turns from the break to the strike after a whole force was released
                                     # (rev 7 seats: Edo 6, Kagoshima 11, Toledo 7) - the full release's delay;
                                     # RELEASE_REGATHER stays the kept mix's (it waits at the muster, further back)
RELEASE_MARGIN = 0.15                # ... the share by which releasing must beat holding (LOAN_MARGIN's scale)
NIGHT_SHELTER = 3.0                  # rev 13: a city of ours or a fortress for a binding unit's night out (no stack dies
                                     # there whole) - the worth of another of ours beside it on open ground (WAIT_STACK)
NIGHT_THREAT = 4.0                   # ... each enemy attacker that reaches the tile in a turn, for each unit of ours
                                     # it would kill there (the stack in the open, one in a shelter) - more than a
                                     # tile shared out of its reach (WAIT_STACK)
NIGHT_SEEN = 1                       # ... the turns a sighting of an enemy at war counts as a threat to the night out
                                     # whole; rev 15: an older one still remembered (kit.MEMORY_TURNS) counts faded by
                                     # belief.FORCE_FADE a turn since (the threat map's fading: one world model) -
                                     # "H99 night" read 0.0 on ~90 % of the nights on b1123 s1, b1125 s1, b1135 s1,
                                     # and 33 units of the campaigns were lost after such nights (b1135 s1 t200
                                     # Hladir: 7 on one tile at risk 0, 5 lost) while the guard posts beside the same
                                     # tiles read danger from the same sightings
NIGHT_OLD_REACH = 2                  # rev 15: ... an older sighting reaches this many turns of its moves (it may have
                                     # come a turn nearer since; not its whole age - where it went is unknown)
NIGHT_SORTIE = 0.5                   # rev 16: ... an enemy city at war the map flags occupied counts as one sortie of
                                     # its people's best attacker seen (Belief.arsenal), whole moves of reach, at this
                                     # weight (the chance one stands inside and comes out): its units are hidden
                                     # (KnownCity.occupied) - rev 15 still read 0.0 on 48 of 49 b1135 s1 nights
                                     # t257-288, 19 lost in 190 unit-nights beside Atlanta, Philadelphia and San
                                     # Francisco with hardly an attacker seen in the open there
NIGHT_SCALE = 0.3                    # rev 18: the night's expected cost weighed against a turn's delay at this share of
                                     # what the risk model reads - its fit (pass 532, the nights of revs 16-17 with a
                                     # campaign status line the turn after): 169 units read lost, 45 lost (0.27; 0.11
                                     # without the heaviest seat, b1143 s1 0.52, b1135 s1 0.14, b1142 s1 0.06); a
                                     # simple scale for now, refitted from the "H99 night after" lines
NIGHT_HOLD_MAX = 2                   # ... turns running a departing force holds in its shelter for a risky night: the
                                     # threat seen may move off or be struck (b1127 s2 t178 Canterbury: the Chariot
                                     # beside the city was struck the morning after), it is not waited out for ever
WALK_NIGHT_RISK = 0.25               # rev 14: the chance of dying where its walk ends the turn from which a walker to
                                     # the muster or the staging point takes a safer night (b1123 s1 t456-465 New
                                     # Ellipi: Howitzers ending alone in the open on their way, 11 lost in 5 nights)
STAGE_PAST = 4.0                     # rev 14: a staging point beyond the target from the force - its walk passes
                                     # the city - by the share of the force so placed (b1107 s1 t363-381
                                     # Barcelona: ~30 lost walking past the city to a point on its far side; b1123 s1
                                     # New Ellipi's (95,51)); more than a city of ours against the open (STAGE_OPEN)
STAGE_PAST_DETOUR = 1                # ... a walk by the city at most this many tiles longer than the shortest: past it
BREAK_NEXT = 1                       # ... a treaty's break goes (where the go-ahead allows it) only with the strike this
                                     # close: the force stands beside the city by the next turn (b1044 Viborg)


def idle_price(cost: float) -> float:
    """H99 proto (rev 3, principle (g)): what a turn a unit of `cost` shields stands idle waiting for its strike
    costs - its upkeep (operation.UPKEEP) and the work it could be doing (IDLE_COST of its shields)."""
    return IDLE_COST * max(0.0, cost) + UPKEEP


@dataclass(frozen=True)
class Loan:
    """H99 proto (rev 3): a waiting unit of one campaign (`lender`, its city) lent to another (`borrower`) that strikes
    sooner with it. `gain`: the borrower's best strike with the unit less without it; `loss`: the lender's best strike
    with the unit back only after the borrower's strike, less with it; `idle`: the idle turns at the lender the loan
    saves, priced (idle_price); `when_before`/`when_after`: the borrower's strike turn without and with it; `eta` the
    unit's arrival beside the borrower's city."""
    unit: int
    lender: Position
    borrower: Position
    gain: float
    loss: float
    idle: float
    best: float
    when_before: int
    when_after: int
    eta: int

    @property
    def net(self) -> float:
        return self.gain + self.idle - self.loss

    @property
    def pays(self) -> bool:
        """Whether the loan goes (principle (g)): the borrower strikes sooner, the unit beside its city by then, and
        what it gains (with the idle turns saved) beats the lender's loss by LOAN_MARGIN - a small threshold, so a
        small campaign does not strip a large one for nothing - and is no mere noise of the estimates
        (LOAN_MIN_SHARE of the borrower's best strike)."""
        return self.when_after < self.when_before and self.eta <= self.when_after \
            and self.gain + self.idle > (1.0 + LOAN_MARGIN) * max(0.0, self.loss) \
            and self.gain > 0.0 and self.gain >= LOAN_MIN_SHARE * abs(self.best)


def loan_back(when_after: int, way_back: float, pace: int) -> int:
    """The turn a lent unit stands beside its lender's city again: the turn after the borrower's strike, and its
    costed way from there (way_back, moves) at its pace."""
    return when_after + 1 + turns_for(way_back, pace)


def enough_margin(stuck: int) -> float:
    """H99 proto (rev 2, principle (e)): the share by which the best later strike must beat a strike now before the
    force waits for it - ENOUGH_MARGIN, widened by ENOUGH_STUCK for each turn the strike's promise has come no
    nearer (`stuck`, operation.missed), up to ENOUGH_MAX. A strike due with enough on hand goes."""
    return min(ENOUGH_MAX, ENOUGH_MARGIN + ENOUGH_STUCK * max(0, stuck))


def own_turn(etas: Iterable[int], when: int) -> int:
    """The turn a strike's own force (its minimal mix, operation.minimal_mix) can stand beside the city: its last
    arrival's (`etas`), at least the next turn, no later than the strike is timed (`when`). The timing goes by the last
    attacker that adds anything, and the mix leaves out the dearest and latest first: with that one's turn as every
    attacker's, nobody's walk was the strike's. t225p022b t159-181 Paris: 18 attackers, a mix of 17, "strike in 2" for
    22 turns, each a turn from the walls or beside them but one, and that one given a turn more."""
    return min(when, max(1, max(etas, default=when)))


def turns_for(moves: float, pace: int) -> int:
    """Turns a unit of `pace` moves a turn takes over `moves` (operation.arrival_eta's arithmetic, without the
    horizon); infinite moves: a large number."""
    if moves == float("inf"):
        return 99
    return int(-(-moves // max(1, pace)))


def moves_from(belief: Belief, start: Position, aim: Position, limit: float) -> dict[Position, float]:
    """The moves a land unit spends from `start` to each land tile within SHELTER_REACH + 1 of `aim` and `limit`
    moves (Belief.step_cost: a railroad's none, a road's a third), bounded to the tiles about the city so a railroad
    network costs nothing. Foreign cities are no way through."""
    cost = {start: 0.0}
    heap = [(0.0, start)]
    box = max(SHELTER_REACH + 1, belief.distance(start, aim))
    while heap:
        c, p = heapq.heappop(heap)
        if c > cost.get(p, float("inf")):
            continue
        for n in belief.world.map.adjacent(p):
            if belief.distance(n, aim) > box or belief.foreign_city_at(n) is not None:
                continue
            nc = c + belief.step_cost(p, n)
            if nc <= limit and nc < cost.get(n, float("inf")):
                cost[n] = nc
                heapq.heappush(heap, (nc, n))
    return cost


def place(belief: Belief, waiters: Iterable[Waiter], ways: Mapping[Position, dict[Position, float]],
          barred: "Callable[[int], frozenset[Position]] | None" = None,
          kept: "Mapping[Position, Position] | None" = None,
          posts: Iterable[Position] = (),
          nuclear: "Callable[[Position], float] | None" = None,
          hold_ground: bool = False) -> dict[int, Waiting]:
    """H99 proto: where each waiting unit ends its turn, by unit number. `ways`: each campaign city's costed ways in
    (bot._ways_in, Belief.travel from the city), the timing's own; a waiter's `when` is the turn the strike goes (the
    timing's, or a pause's hold). The most costly units are placed first, each tile one is sent to taken for the
    rest. `Waiting.extra` is the turns going by the tile adds to the unit's costed arrival, `allowed` its slack.
    `kept`: each campaign city's staging point of the turn before (rev 4, STAGE_KEEP). Rev 5: a unit with slack raids
    a weak enemy in the open within reach where it is back in time (`raid`), else fortifies an empty guard post
    (`posts`, defence.posts) in front of its campaign's staging point where it can stand there alone (`fort_post`).
    Program b1113 (pass 587): `nuclear`, the nuclear strikes a turn a stack of ours on a tile draws
    (air.stack_strike_rate). A shelter whose stack would lose a unit at NUCLEAR_SPREAD_LOSS or more over the wait
    (`nuclear_stack`) takes NUCLEAR_PER_CITY attackers at most; the rest go to another shelter or spread where they
    reach it in time (Reason.NUCLEAR) - a spread tile within a tile of such a stack priced WAIT_NUCLEAR more - else
    stay in it (Reason.NUCLEAR_KEPT). The slack bounds it as it bounds every other move: no strike is held up."""
    ours = Counter(u.position for u in belief.world.units)

    enemy = Counter(s.position for s in belief.sightings
                    if s.seen_turn == belief.turn and belief.at_war_with(s.owner))
    places: dict[Position, list[Position]] = {}
    stages: dict[Position, Position | None] = {}
    out: dict[int, Waiting] = {}
    spoiled: set[Position] = set()             # tiles a waiting unit is sent to pillage this turn (one a tile)
    raided: set[Position] = set()              # rev 5: enemies a waiting unit is sent at this turn (one a target)
    manned: set[Position] = set()              # ... guard posts a waiting unit is sent to this turn
    post_tiles = tuple(posts)
    waiters = list(waiters)
    waiting_ids = {w.unit.id for w in waiters}
    rates: dict[Position, float] = {}
    stacked: dict[Position, int] = {}          # attackers placed in (or standing, not waiting, in) each struck shelter

    def struck(p: Position, wait: int) -> bool:
        """Whether a stack on `p` waiting `wait` turns draws the nuclear strikes (nuclear_stack)."""
        if nuclear is None:
            return False
        if p not in rates:
            rates[p] = nuclear(p)
        return nuclear_stack(rates[p], wait)

    def full(p: Position, wait: int) -> bool:
        """Whether the shelter's stack is as large as the strikes leave it (NUCLEAR_PER_CITY attackers)."""
        if not struck(p, wait):
            return False
        if p not in stacked:
            stacked[p] = sum(1 for x in belief.world.units_at(p)
                             if x.id not in waiting_ids and belief.role(x) is Role.ATTACKER)
        return stacked[p] >= NUCLEAR_PER_CITY
    slowest: dict[Position, int] = {}
    origins: dict[Position, list[Position]] = {}
    for w in waiters:
        slowest[w.aim] = min(slowest.get(w.aim, w.pace), max(1, w.pace))
        origins.setdefault(w.aim, []).append(w.unit.position)

    def worth(w: Waiter) -> tuple[int, int]:
        st = belief.stats(w.unit)
        return (-(st.cost if st is not None else 0), w.unit.id)

    for w in sorted(waiters, key=worth):
        u = w.unit
        here = u.position
        way = ways.get(w.aim)
        pace = max(1, w.pace)

        def arrive(p: Position) -> int:
            if way is None:
                return turns_beside(belief, p, w.aim, pace)
            return turns_for(belief.walk_in(way, p), pace)

        eta = arrive(here)
        bound = w.when
        if eta >= bound:
            # the strike waits for this unit's own walk: any detour holds it up - but where its walk ends the turn
            # short of the strike, the night is spent on the safest tile of its way it reaches at no delay (rev 13)
            bars = barred(u.id) if barred is not None else frozenset()
            night = night_stand(belief, u, w.aim, pace, eta, bound, arrive, ours, enemy, bars)
            if night is None:
                out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.BINDING, w.stand, 0, 0)
            else:
                out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.NIGHT, night, 0, 0)
                ours[here] -= 1
                ours[night] += 1
            continue
        slack = bound - eta
        hit = raid(belief, u, arrive, bound, raided, w.aim)
        if hit is not None:
            spot, foe, odds, gain = hit
            raided.add(foe)
            out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.RAID, spot, max(0, 1 + arrive(spot) - eta), slack,
                                foe, odds, gain)
            ours[here] -= 1
            ours[spot] += 1
            continue
        bars = barred(u.id) if barred is not None else frozenset()
        if belief.distance(here, w.aim) > SHELTER_REACH:
            # far off with time to spare: it walks on towards the city, to wait at the staging point when there -
            # rev 14: a night out its walk would end in the enemy's reach is spent on a safer tile in time
            safer = walk_night(belief, u, w.aim, w.stand, pace, bound, arrive, ours, enemy, bars)
            if safer is not None:
                q, before = safer
                out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.WALK_NIGHT, q, max(0, 1 + arrive(q) - eta),
                                    slack, avoided=before)
                ours[here] -= 1
                ours[q] += 1
                continue
            out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.MUSTER, w.stand, 0, slack)
            continue
        if w.aim not in places:
            places[w.aim] = shelters(belief, w.aim)
            stages[w.aim] = staging_point(belief, w.aim, way, slowest.get(w.aim, 1),
                                          kept.get(w.aim) if kept is not None else None, origins.get(w.aim, ()))[0]
        stage = stages[w.aim]
        reach = moves_from(belief, here, w.aim, float(pace * bound))
        land = belief.continent(here)

        def via(p: Position) -> int | None:
            m = reach.get(p)
            return None if m is None else max(1, turns_for(m, pace)) + arrive(p)

        post = fort_post(belief, u, stage, post_tiles, lambda q: ours[q] == 0 and q not in manned or q == here,
                         via, bound, bars)
        if post is not None:
            manned.add(post)
            out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.FORTIFY, post, max(0, (via(post) or eta) - eta),
                                slack)
            ours[here] -= 1
            ours[post] += 1
            continue

        options = []
        for p in places[w.aim]:
            if p in bars or belief.continent(p) != land:
                continue
            if p != here and ours[p] >= belief.world.stack_shown(p):
                # rev 8: no more on a shelter than the game lets us pick there (units.activate: a fortress's "Select
                # Unit To Activate" shows 9, a city's window 18) - b1061 s1's Frankfurt fortress stack of 11-12: 35
                # "the game shows only the top 9" t198-t208, a Cannon left out of the Madrid strike
                continue
            v = via(p)
            if v is None or v > bound or (p != here and not belief.zone_reachable(u, p)):
                continue
            # H175 (`hold_ground`): no shelter that puts the unit farther from the city than it stands - a unit with
            # slack walked back to a staging point behind it, the strike's bound rose with each jolt (a joiner, a
            # night held, a staging re-chosen) and the force gave its ground back: b019 s5 Konigsberg t281-330,
            # "strike in 2-4" for 18 turns with nobody ever within a turn of the city; with none ahead it waits where
            # it stands or spreads beside it
            if hold_ground and arrive(p) > eta:
                continue
            options.append((p != stage, arrive(p), v, belief.my_city_at(p) is None, p))
        # (pass 587: the stack the nuclear strikes go for takes no more; the unit is pushed from it)
        crowded = min(options)[4] if options and full(min(options)[4], bound) else None
        pushed = crowded is not None
        options = [o for o in options if not full(o[4], bound)]
        if options:
            # the staging point where the unit reaches it in time (rev 3: chosen on safety against the advance,
            # staging_point), else the shelter nearest the city by the costed way that it reaches in time: the force
            # musters at its forward base, not in whichever city lies nearest each unit
            _, _, v, _, p = min(options)
            if p != here and reach.get(p, 0.0) > pace:
                # rev 14: not there tonight - a night its walk would end in the enemy's reach is spent safer
                safer = walk_night(belief, u, w.aim, p, pace, bound, arrive, ours, enemy, bars)
                if safer is not None:
                    q, before = safer
                    out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.WALK_NIGHT, q,
                                        max(0, 1 + arrive(q) - eta), slack, avoided=before)
                    ours[here] -= 1
                    ours[q] += 1
                    continue
            out[u.id] = Waiting(u.id, w.aim, Choice.SHELTER, Reason.NUCLEAR if pushed else Reason.TAKEN, p,
                                max(0, v - eta), slack)
            ours[here] -= 1
            ours[p] += 1
            if struck(p, bound):
                stacked[p] = stacked.get(p, 0) + 1
            continue
        # the stacks the strikes go for, each a tile's blast round it (a nuclear strike takes the tiles around too)
        blasts = [p for p, n in stacked.items() if n >= NUCLEAR_PER_CITY and struck(p, bound)]
        step = belief.zone_step(u)
        spots = []
        for q, m in reach.items():
            if m > pace or belief.distance(here, q) > WAIT_SPREAD_TILES or q in bars:
                continue
            t = belief.tile(q)
            if t is None or not t.terrain.is_land or (q != here and q in belief.foreign_occupied):
                continue
            if q != here:
                if belief.distance(here, q) == 1:
                    if step is not None and not step(here, q):
                        continue
                elif not belief.zone_reachable(u, q):
                    continue
            v = via(q)
            if v is None or v > bound:
                continue
            others = ours[q] - (1 if q == here else 0)
            stack = 0 if sheltered(belief, q) else others
            beside = sum(enemy[n] for n in belief.world.map.adjacent(q))
            walls = WAIT_WALLS if bound >= 2 and belief.distance(q, w.aim) <= 1 else 0.0
            spoil = pillageable(belief, q) and q not in spoiled
            score = WAIT_STACK * stack - WAIT_GROUND * approach.ground(belief, q) + WAIT_EXPOSED * beside + walls \
                + WAIT_STEP * m / pace + (WAIT_PULL * belief.distance(q, stage) if stage is not None else 0.0) \
                - (WAIT_PILLAGE if spoil else 0.0)
            if any(belief.distance(q, b) <= 1 for b in blasts):
                score += WAIT_NUCLEAR
            spots.append((score, belief.distance(q, w.aim), q != here, q, v, stack, spoil))
        if spots:
            _, _, _, q, v, stack, spoil = min(spots)
            if pushed and q == here == crowded:
                out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.NUCLEAR_KEPT, here, 0, slack)
                stacked[here] = stacked.get(here, 0) + 1
            elif pushed:
                # (where it stands, short of the stack, counts as sent there: it does not walk on into the stack)
                out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.NUCLEAR, q, max(0, v - eta), slack)
                ours[here] -= 1
                ours[q] += 1
            elif q == here and stack == 0:
                out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.ALONE, here, 0, slack)
            else:
                out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.PILLAGE if spoil else Reason.TAKEN, q,
                                    max(0, v - eta), slack)
                ours[here] -= 1
                ours[q] += 1
            if spoil:
                spoiled.add(q)
            continue
        if pushed:
            out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.NUCLEAR_KEPT, w.stand, 0, slack)
            if crowded is not None:
                stacked[crowded] = stacked.get(crowded, 0) + 1
            continue
        out[u.id] = Waiting(u.id, w.aim, Choice.STAY, Reason.NONE_NEAR, w.stand, 0, slack)
    # rev 13: the chance each unit sent out for the night dies there, its tile's stack as planned (rev 14: the
    # walkers kept from a night in the enemy's reach too)
    nights: dict[Position, list[Unit]] = {}
    for w in waiters:
        got = out.get(w.unit.id)
        if got is not None and got.reason in (Reason.NIGHT, Reason.WALK_NIGHT):
            nights.setdefault(got.tile, []).append(w.unit)
    for p, risk in night_risk(belief, nights).items():
        for x in nights[p]:
            out[x.id] = replace(out[x.id], risk=risk)
    return out


def night_stand(belief: Belief, u: Unit, aim: Position, pace: int, eta: int, bound: int,
                arrive: Callable[[Position], int], ours: "Counter[Position]", enemy: "Counter[Position]",
                barred: "frozenset[Position]" = frozenset(), toward: Position | None = None) -> Position | None:
    """H99 proto (rev 13; the user's rule for a waiting stack, LM2, carried into the advance): where a unit the
    strike waits for (binding: its own way in is the strike's turn, `eta` >= `bound`) ends a turn of its advance. Its
    walk alone would end wherever its moves run out on the way - every unit of the force on the same way ends on the
    same tile, one stack in the open that dies with its defender (b1127 s2 t177 Canterbury: 8 of 10 in one night,
    staged 4 tiles out; b1125 s1 t264 Cordoba: 9). Instead it ends on a tile it reaches this turn (its costed moves,
    moves_from) from which its way in still keeps its arrival (`1 + arrive(q) <= eta`: no delay), the best by the
    night's terms: a city of ours or a fortress (NIGHT_SHELTER, while the game still lets each be picked there),
    else the fewest of ours on it (WAIT_STACK each), the ground's defence (WAIT_GROUND), the enemy seen beside it
    (WAIT_EXPOSED), the enemy's attackers that reach it (NIGHT_THREAT for each unit of ours they would kill) and - the strike two turns or more off - the city's walls beside it (WAIT_WALLS); then the nearer the
    city (rev 14: `toward`, a walker's destination, where it is given). None where no tile keeps the arrival (the unit
    walks its way as before). Its own tile is one of the options where it keeps the arrival (a walker with slack)."""
    here = u.position
    reach = moves_from(belief, here, aim, float(pace))
    land = belief.continent(here)
    threats = night_threats(belief)
    options = []
    for q, m in reach.items():
        if q == aim or m > pace or q in barred:
            continue
        t = belief.tile(q)
        if t is None or not t.terrain.is_land or q in belief.foreign_occupied and q != here \
                or belief.continent(q) != land:
            continue
        if 1 + arrive(q) > eta:
            continue
        safe = sheltered(belief, q)
        if safe and q != here and ours[q] >= belief.world.stack_shown(q):
            continue
        beside = sum(enemy[n] for n in belief.world.map.adjacent(q))
        reached = sum(w for e, st, w, r in threats if belief.distance(e.position, q) <= r)
        walls = WAIT_WALLS if bound >= 2 and belief.distance(q, aim) <= 1 else 0.0
        others = ours[q] - (1 if q == here else 0)
        score = (-NIGHT_SHELTER if safe else WAIT_STACK * others) - WAIT_GROUND * approach.ground(belief, q) \
            + WAIT_EXPOSED * beside + NIGHT_THREAT * reached * (1 if safe else others + 1) + walls
        options.append((score, belief.distance(q, toward if toward is not None else aim), q))
    step = belief.zone_step(u)
    for _, _, q in sorted(options):
        if q == here:
            return q
        if belief.distance(here, q) == 1:
            if step is not None and not step(here, q):
                continue
        elif not belief.zone_reachable(u, q):
            continue
        return q
    return None


def night_back(belief: Belief, waiters: Iterable[Waiter], way: "dict[Position, float] | None",
               planned: Mapping[int, Waiting],
               barred: "Callable[[int], frozenset[Position]] | None" = None) -> dict[int, Waiting]:
    """H99 proto (rev 17): the night out of a force already in the open (none of it in a shelter to hold in), placed
    again with a turn's delay allowed - each unit on the tile night_stand picks from those it reaches this turn whose
    way in arrives at most a turn later than its own walk (`eta + 1`): further back, out of a sortie's reach, a city or
    a fortress, or spread over more tiles than the tiles that keep the arrival offer. rev 16's nights: b1143 s1 21
    risky nights out in the open, all gone on (t202 Carthage: 13 on 4 tiles, largest 7, 8.5 expected lost at a risk
    5120 against a turn's delay 593; 10 lost that night, 8 at t210), b1135 s1 11 (t386, t394 Jaipur: 5 and 4 lost),
    b1142 s1 4. `waiters`: the night units of one campaign (most costly placed first), `planned`: the whole placement
    (shelter.place) the others keep. Each unit's Waiting (Reason.NIGHT_BACK, extra 1) with its risk read on the new
    tiles (night_risk); empty where any of them finds no tile (the force is not split)."""
    ours = Counter(u.position for u in belief.world.units)
    for pl in planned.values():
        x = belief.world.unit(pl.unit)
        if x is not None and pl.moves:
            ours[x.position] -= 1
            ours[pl.tile] += 1
    enemy = Counter(s.position for s in belief.sightings
                    if s.seen_turn == belief.turn and belief.at_war_with(s.owner))

    def worth(w: Waiter) -> tuple[int, int]:
        st = belief.stats(w.unit)
        return (-(st.cost if st is not None else 0), w.unit.id)

    order = sorted(waiters, key=worth)
    for w in order:                                    # the re-placed leave the tiles planned for them
        got = planned.get(w.unit.id)
        if got is not None and got.moves:
            ours[got.tile] -= 1
            ours[w.unit.position] += 1
    out: dict[int, Waiting] = {}
    for w in order:
        u = w.unit
        pace = max(1, w.pace)

        def arrive(p: Position, pace: int = pace, aim: Position = w.aim) -> int:
            if way is None:
                return turns_beside(belief, p, aim, pace)
            return turns_for(belief.walk_in(way, p), pace)

        eta = arrive(u.position)
        bars = barred(u.id) if barred is not None else frozenset()
        q = night_stand(belief, u, w.aim, pace, eta + 1, w.when + 1, arrive, ours, enemy, bars)
        if q is None:
            return {}
        out[u.id] = Waiting(u.id, w.aim, Choice.SPREAD, Reason.NIGHT_BACK, q, 1, 0)
        ours[u.position] -= 1
        ours[q] += 1
    tiles: dict[Position, list[Unit]] = {}
    for w in order:
        tiles.setdefault(out[w.unit.id].tile, []).append(w.unit)
    risk = night_risk(belief, tiles)
    return {uid: replace(x, risk=risk[x.tile]) for uid, x in out.items()}


def walk_night(belief: Belief, u: Unit, aim: Position, toward: Position, pace: int, bound: int,
               arrive: Callable[[Position], int], ours: "Counter[Position]", enemy: "Counter[Position]",
               barred: "frozenset[Position]" = frozenset()) -> tuple[Position, float] | None:
    """H99 proto (rev 14): where a unit walking with slack to the muster (`toward` its stand) or to the staging point
    (`toward` that point) ends a turn its walk does not reach it. Its walk alone ends on the tile of its moves nearest
    `toward` - in the open, often alone, wherever the moves run out (b1123 s1 t456-465 New Ellipi: Howitzers arriving
    one to three at a time ended alone beside the enemy city on their way to the far side, 11 lost in 5 nights; the
    rev 13 night rule judged only the binding advance). Where that tile is no shelter and the night there is lost
    with WALK_NIGHT_RISK at least (night_risk, with ours already on it), the night is spent on the tile night_stand
    picks among those it reaches this turn - its own included - from which it still arrives by the strike's turn
    (`bound`), nearest `toward` among the equally safe, where that is safer. With the risk its walk would have run;
    None where the walk goes on as before."""
    here = u.position
    if here == toward or sheltered(belief, here) and belief.distance(here, toward) <= 1:
        return None
    reach = moves_from(belief, here, aim, float(pace))
    land = belief.continent(here)
    ends = []
    for q, m in reach.items():
        if m > pace or q == aim:
            continue
        t = belief.tile(q)
        if t is None or not t.terrain.is_land or belief.continent(q) != land \
                or q in belief.foreign_occupied and q != here:
            continue
        ends.append((belief.distance(q, toward), -m, q))
    if not ends:
        return None
    end = min(ends)[2]
    if sheltered(belief, end):
        return None

    def stack(p: Position) -> list[Unit]:
        return [x for x in belief.world.units if x.position == p and x.id != u.id] + [u]

    before = night_risk(belief, {end: stack(end)})[end]
    if before < WALK_NIGHT_RISK:
        return None
    night = night_stand(belief, u, aim, pace, bound, bound, arrive, ours, enemy, barred, toward)
    if night is None or night == end:
        return None
    if night_risk(belief, {night: stack(night)})[night] >= before:
        return None
    return night, before


def night_threats(belief: Belief) -> "list[tuple[kit.Sighting, UnitStats, float, int]]":
    """H99 proto (rev 13): the enemy's attackers that threaten a night out - ground units of a power at war with us
    with an attack (no settlers, traders, agents), each with its weight and its reach in tiles: seen within
    NIGHT_SEEN turns whole and within its moves; rev 15: one seen earlier and still remembered faded by FORCE_FADE a
    turn since, within NIGHT_OLD_REACH turns of its moves; rev 16: each enemy city at war flagged occupied, one sortie
    of its people's best attacker seen (sortie_kind) at NIGHT_SORTIE, within its moves."""
    out = []
    for s in belief.sightings:
        if not belief.at_war_with(s.owner):
            continue
        st = belief.knowledge.unit(s.kind)
        if st is None or st.attack <= 0 or st.domain is not Domain.GROUND \
                or st.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT):
            continue
        age = belief.turn - s.seen_turn
        if age <= NIGHT_SEEN:
            out.append((s, st, 1.0, max(1, st.moves)))
        else:
            out.append((s, st, FORCE_FADE ** age, max(1, st.moves) * NIGHT_OLD_REACH))
    for c in belief.world.known_cities:
        if not c.occupied or not belief.at_war_with(c.owner):
            continue
        best = sortie_kind(belief, c.owner)
        if best is not None:
            kind, st = best
            out.append((kit.Sighting(kind, c.owner, c.position, False, belief.turn), st, NIGHT_SORTIE,
                        max(1, st.moves)))
    return out


def sortie_kind(belief: Belief, owner: int) -> "tuple[UnitType, UnitStats] | None":
    """H99 proto (rev 16): the attacker a city of `owner` may send out at night - the ground attacker of the most
    attack among the kinds seen in its hands (Belief.arsenal, and those in sight); None where none was seen."""
    kinds = set(belief.arsenal.get(owner, {})) | {s.kind for s in belief.sightings if s.owner == owner}
    found = [(st.attack, st.name, k, st) for k in kinds if (st := belief.knowledge.unit(k)) is not None
             and st.attack > 0 and st.domain is Domain.GROUND and st.role is Role.ATTACKER]
    if not found:
        return None
    _, _, kind, st = max(found, key=lambda e: (e[0], e[1]))
    return kind, st


def night_sorties(belief: Belief, tiles: "Iterable[Position]") -> int:
    """H99 proto (rev 16): the enemy cities whose sortie (night_threats) reaches any of `tiles` - for the night's
    line."""
    ps = list(tiles)
    return sum(1 for s, _, w, reach in night_threats(belief)
               if w == NIGHT_SORTIE and belief.foreign_city_at(s.position) is not None
               and any(belief.distance(s.position, p) <= reach for p in ps))


def night_risk(belief: Belief, tiles: Mapping[Position, "Iterable[Unit]"],
               lasting: bool = False) -> dict[Position, float]:
    """H99 proto (rev 13): the chance a unit of ours spending the night on each tile dies there - the enemy at war
    seen within NIGHT_SEEN turns whose ground attackers reach the tile in a turn of their moves strike the stack
    (operation.field_loss, the strike's simulation with our units as the defenders): in the open the whole stack
    dies with the defender that loses, in a city of ours or a fortress one at a time. Rev 15: the attackers seen
    earlier (night_threats' faded ones) add what they would add to the loss, at their mean weight; rev 16: so do the
    sorties of the enemy's occupied cities in reach. `lasting`: only what stands in the enemy's cities - the part of the
    risk that a night waited for does not take away (bot.h99_night)."""
    seen = [e for e in night_threats(belief) if not lasting or belief.foreign_city_at(e[0].position) is not None]
    out: dict[Position, float] = {}
    for p, units in tiles.items():
        near = [(s, st, w) for s, st, w, reach in seen if belief.distance(s.position, p) <= reach]
        fresh = [strike.Attacker(0, st, s.veteran) for s, st, w in near if w >= 1.0]
        old = [(strike.Attacker(0, st, s.veteran), w) for s, st, w in near if w < 1.0]
        stats = sorted(((x, st) for x in units if (st := belief.stats(x)) is not None),
                       key=lambda e: (-e[1].defense, e[0].id))
        if not near or not stats:
            out[p] = 0.0
            continue
        t = belief.tile(p)
        g = strike.Garrison(tuple(strike.Defender(st, 1.0 if x.veteran else 0.0, x.damage) for x, st in stats),
                            terrain=t.terrain if t is not None else None, river=bool(t is not None and t.river),
                            source="ours", stack=not sheltered(belief, p))
        base = field_loss(g, fresh, 1.0)
        if old:
            more = field_loss(g, fresh + [a for a, _ in old], 1.0)
            base += max(0.0, more - base) * sum(w for _, w in old) / len(old)
        out[p] = min(1.0, base)
    return out


def pillageable(belief: Belief, p: Position) -> bool:
    """H99 proto (rev 3): whether a unit waiting on the tile has work there - land an enemy city at war with us works
    (within two tiles of it), improved: tactics._pillage's test, which carries it out on arrival."""
    from .tactics import PILLAGED, pillage_owner        # (tactics reads this module's SHELTER_LEG)
    t = belief.tile(p)
    if t is None or not t.terrain.is_land or not t.improvements & PILLAGED or belief.my_city_at(p) is not None:
        return False
    return pillage_owner(belief, p) is not None


def staging_point(belief: Belief, aim: Position, way: "dict[Position, float] | None",
                  pace: int = 1, keep: Position | None = None,
                  origins: Iterable[Position] = ()) -> tuple[Position | None, str]:
    """H99 proto: the campaign's staging point, where the force musters and waits (place sends each waiter with slack
    there first). Rev 3 (the user's design: a safe point about five tiles out): every land tile of the city's
    continent two to SHELTER_REACH tiles from it with a way in, priced by its safety against the turns the final
    advance takes at the force's slowest `pace` - STAGE_NEAR a tile nearer than STAGE_TILES (sorties, sight),
    STAGE_OPEN where it is no city of ours or fortress (less WAIT_GROUND a step of the ground's defence above the
    plain's, never below a fortress's), STAGE_FORT a fortress, STAGE_ENEMY for each enemy unit seen within STAGE_ENEMY_REACH - and STAGE_ADVANCE for each turn of the
    advance beyond the first (the force goes in with one coordinated move where it can); `keep`, the last turn's,
    less STAGE_KEEP (rev 4: no flipping between near-equal points); rev 14: STAGE_PAST by the share of the force on
    the city's land (`origins`, its units' tiles) whose shortest walk there passes the city (by the city it is at
    most STAGE_PAST_DETOUR tiles longer: the point lies beyond it; the user's design: a staging point on our side of
    the target). With what it is: "city", "fortress", "ground" or "none"."""
    def moves(p: Position) -> float:
        return belief.walk_in(way, p) if way is not None else float(max(0, belief.distance(p, aim) - 1))
    land = belief.continent(aim)
    seen = [s.position for s in belief.sightings
            if s.seen_turn >= belief.turn - 1 and belief.at_war_with(s.owner)]
    force = [(o, belief.distance(o, aim)) for o in origins if belief.continent(o) == land]
    best: tuple[float, float, Position] | None = None
    for q in belief.within(aim, SHELTER_REACH):
        d = belief.distance(q, aim)
        t = belief.tile(q)
        if d < 2 or t is None or not t.terrain.is_land or belief.continent(q) != land \
                or q in belief.foreign_occupied:
            continue
        m = moves(q)
        if m == float("inf"):
            continue
        city = belief.my_city_at(q) is not None
        safe = sheltered(belief, q)
        score = STAGE_NEAR * max(0, STAGE_TILES - d) + STAGE_ADVANCE * max(0, turns_for(m, max(1, pace)) - 1) \
            + STAGE_ENEMY * sum(1 for e in seen if belief.distance(e, q) <= STAGE_ENEMY_REACH)
        if not safe:
            score += max(STAGE_FORT, STAGE_OPEN - WAIT_GROUND * (approach.ground(belief, q) - 1.0))
        elif not city:
            score += STAGE_FORT
        if force:
            score += STAGE_PAST * sum(1 for o, d_aim in force if d_aim + d - belief.distance(o, q) <= STAGE_PAST_DETOUR)\
                / len(force)
        if q == keep:
            score -= STAGE_KEEP
        key = (score, m, q)
        if best is None or key < best:
            best = key
    if best is None:
        return None, "none"
    p = best[2]
    return p, "city" if belief.my_city_at(p) is not None else "fortress" if sheltered(belief, p) else "ground"


def raid(belief: Belief, u: Unit, arrive: Callable[[Position], int], bound: int,
         raided: "set[Position] | frozenset[Position]" = frozenset(),
         aim: Position | None = None) -> tuple[Position, Position, float, float] | None:
    """H99 proto (rev 5; the user, 2026-11-22: "troops shall be at work"): a short raid for a waiting unit with slack -
    an enemy unit of a power at war with us, in the open (no city, no fortress) within RAID_TILES, that the unit
    beats at RAID_ODDS or better from the tile it attacks from (tactics.attack_gain, the fight tactics' `_attack`
    takes when it stands beside it), reached this turn with a whole move left for the attack (a step within the
    zones of control: tactics.counter_approach) and left again in time: the raid's turn, the way in from there
    (`arrive`, the timing's costed way) and RAID_SPARE turns before the strike's turn (`bound`). One unit a target
    (`raided`). (the tile it attacks from, the enemy's tile, the odds, the gain) - the best gain - or None."""
    from .tactics import attack_gain, counter_approach   # (tactics reads this module's SHELTER_LEG)
    mine = belief.stats(u)
    if mine is None or mine.attack <= 0 or u.damage > mine.hit_points * 10 // 2:
        return None
    here = u.position
    best: tuple[float, Position, Position, float] | None = None
    for s in belief.sightings:
        if s.seen_turn != belief.turn or s.position in raided or not belief.at_war_with(s.owner):
            continue
        d = belief.distance(here, s.position)
        if not 1 <= d <= RAID_TILES:
            continue
        t = belief.tile(s.position)
        if t is None or Improvement.FORTRESS in t.improvements or belief.foreign_city_at(s.position) is not None:
            continue
        if d == 1:
            via = here
        else:
            ap = counter_approach(u, s.position, belief)
            if ap is None:
                continue
            via = ap.via
        if 1 + arrive(via) + RAID_SPARE >= bound:
            continue                                   # back too late: the strike would wait for it
        got = attack_gain(u, mine, s, belief, aim, at=via)
        if got is None or got[1] < RAID_ODDS:
            continue
        if best is None or (got[0], s.position) > (best[0], best[2]):
            best = (got[0], via, s.position, got[1])
    if best is None:
        return None
    return best[1], best[2], best[3], best[0]


def fort_post(belief: Belief, u: Unit, stage: Position | None, posts: Iterable[Position],
              free: Callable[[Position], bool], via: Callable[[Position], "int | None"], bound: int,
              barred: "frozenset[Position]" = frozenset()) -> Position | None:
    """H99 proto (rev 5): a guard post (defence.posts: ground a threat comes over, in front of a city of ours) to
    fortify while the unit waits, as a player puts his waiting troops on the hill before the staging city rather than
    idle in it: within FORT_REACH of the staging point - a city of ours or a fortress - free of others of ours,
    ground of FORT_GROUND or better (approach.ground), reached and left in time (`via`: the turns there and then in,
    no later than the strike's `bound`), within the zones' reach; the unit able to stand alone (FORT_DEFENCE). The
    best ground, then the nearest in time; None where there is none."""
    if stage is None or not sheltered(belief, stage):
        return None
    st = belief.stats(u)
    if st is None or st.defense < FORT_DEFENCE:
        return None
    best: tuple[float, int, Position] | None = None
    for q in posts:
        if q in barred or belief.distance(q, stage) > FORT_REACH or not free(q) or q in belief.foreign_occupied:
            continue
        t = belief.tile(q)
        g = approach.ground(belief, q)
        if t is None or not t.terrain.is_land or g < FORT_GROUND or belief.my_city_at(q) is not None:
            continue
        v = via(q)
        if v is None or v > bound or (q != u.position and not belief.zone_reachable(u, q)):
            continue
        key = (-g, v, q)
        if best is None or key < best:
            best = key
    return best[2] if best is not None else None


RESTAND_LIMIT = 400                  # rev 6: the tiles a search for another stand beside the city looks at


def restand(belief: Belief, u: Unit, city: Position, barred: Position,
            passable: Callable[[Position], bool]) -> tuple[Position, tuple[Position, ...]] | None:
    """H99 proto (rev 6, b1050 s1 t451-454 Madrid): another stand beside the campaign's city for an attacker whose walk
    to its own (`barred`) the zones of control bar - the tile beside the city the unit reaches by its own way under
    the zones as the game applies them (kit.route over `passable`, the walker's tiles, with Belief.zone_step), the
    nearest. Three Cannon at the staging city (47,9) found "no way of our own to (50,18)" turn after turn, gave the
    march up and were counted out; the campaign faded, the force was retagged to the next one (#12-#14). A tile of
    ours beside the city is entered whatever the zones, so the first to stand there opens it to the rest. (the
    tile, the route) or None where no tile beside the city is reached."""
    land = belief.continent(city)
    ring = {q for q in belief.world.map.adjacent(city)
            if q != barred and q not in belief.foreign_occupied and belief.continent(q) == land
            and (t := belief.tile(q)) is not None and t.terrain.is_land}
    if not ring or belief.continent(u.position) != land:
        return None
    if u.position in ring:
        return u.position, ()
    way = kit.route(belief.world.map, u.position, lambda q: q in ring, passable, limit=RESTAND_LIMIT,
                    step_ok=belief.zone_step(u))
    if not way:
        return None
    return way[-1], way


class HoldChoice(Enum):
    """H99 proto (rev 5): what a campaign whose strike a treaty holds does with its force."""
    BREAK = "break"                  # the go-ahead allows the break: it goes when the force stands beside next turn
    RELEASE = "release"              # the force released to other work, a cheap watch kept
    HOLD = "hold"                    # the force waits at the staging point (the pause expected to end soon enough)
    ASSEMBLY = "assembly"            # the force's own assembly holds the strike longer than the treaty: no choice
    KEEP_MIX = "keep_mix"            # rev 9: the minimal mix kept (and built up to) at the muster, the rest released


@dataclass(frozen=True)
class TreatyHold:
    """H99 proto (rev 5; the user, 2026-11-22: "troops shall be at work"): a campaign whose strike a treaty or pause
    with the city's owner holds - not its force's assembly - priced over the expected hold. `expected`: the turns the
    pause is expected to hold (a cease-fire's turns left; else the owner's expected treaty length by its record,
    image.Ledger.expected_length, at most TREATY_HORIZON); `when`: the force's own strike turn (the timing over every
    attacker); `ends`: end_weight - the chance the pause ends within the horizon, each end discounted to its turn;
    `idle`/`watch`: the idle price a turn of the force / of the cheapest one kept as a watch (idle_price); `delay`: a
    turn's delay of the strike (rev 10: on the city's worth, operation.delay_cost_of); `go_ahead`: the treaty's
    go-ahead (attack_worth: the break allowed only above nothing; None where it has no campaign on the people).
    `mix_idle` (rev 9): the idle price a turn of the mix kept through the hold (KEEP_MIX; rev 10: the campaign's force
    wanted), None where the campaign has no mix to keep."""
    expected: int
    when: int
    ends: float
    idle: float
    watch: float
    delay: float
    go_ahead: float | None
    mix_idle: float | None = None

    @property
    def beyond(self) -> int:
        """The turns the pause holds the force idle beyond its own assembly."""
        return max(0, self.expected - max(0, self.when))

    @property
    def hold_value(self) -> float:
        """Waiting it out: the force idle for the turns beyond its assembly."""
        return -self.idle * self.beyond

    @property
    def release_value(self) -> float:
        """Releasing it: the watch idle meanwhile, and - on the chance the pause ends in the horizon, discounted to
        when it does - the strike later by RELEASE_REGATHER_ALL turns while the force comes back and is built again
        (rev 9: measured 6-11 turns from the break to the strike; rev 5-8 priced it 3)."""
        return -self.watch * self.beyond - self.ends * RELEASE_REGATHER_ALL * (self.delay + self.idle)

    @property
    def keep_mix_value(self) -> float | None:
        """Rev 9: keeping the minimal mix at the muster (and building up to it), the rest released: the mix idle
        meanwhile, and on the chance the pause ends the strike later by RELEASE_REGATHER turns (the walk in from the
        muster) - None where there is no mix to keep."""
        if self.mix_idle is None:
            return None
        return -self.mix_idle * self.beyond - self.ends * RELEASE_REGATHER * self.delay

    @property
    def break_value(self) -> float | None:
        """The break, where the go-ahead allows it (timed to the force: BREAK_NEXT); None where it does not."""
        return self.go_ahead if self.go_ahead is not None and self.go_ahead > 0.0 else None

    @property
    def choice(self) -> HoldChoice:
        if self.break_value is not None:
            return HoldChoice.BREAK
        if self.beyond <= 0:
            return HoldChoice.ASSEMBLY
        bar = self.hold_value + RELEASE_MARGIN * abs(self.hold_value)
        options = [(self.release_value, HoldChoice.RELEASE)]
        if self.keep_mix_value is not None:
            options.append((self.keep_mix_value, HoldChoice.KEEP_MIX))
        value, best = max(options, key=lambda o: o[0])
        return best if value > bar else HoldChoice.HOLD


def expected_hold(truce_left: int | None, expected_length: float | None) -> int:
    """The turns a pause is expected to hold our strike back (TreatyHold.expected): a cease-fire's turns left before
    it expires into war; else the owner's expected treaty length (TREATY_HORIZON where it has no record), at most
    TREATY_HORIZON."""
    if truce_left is not None:
        return max(0, truce_left)
    if expected_length is None:
        return TREATY_HORIZON
    return int(min(float(TREATY_HORIZON), max(0.0, expected_length)))


def end_weight(hazard: float, horizon: int, truce_left: int | None = None) -> float:
    """The chance a pause ends within `horizon` turns, each end weighed by operation.DISCOUNT to its turn - the
    present worth of a cost paid when it ends (TreatyHold.release_value): a cease-fire ends into war at its turns
    left; a treaty by the owner's `hazard` a turn (image.Ledger.hazard: the reliability model), the integral of
    h e^(-ht) DISCOUNT^t over the horizon. A reliable partner's peace (hazard 0.0014) weighs some 0.04; a short pause
    (0.07 a turn) some 0.7."""
    if truce_left is not None:
        return float(DISCOUNT ** max(0, truce_left)) if truce_left <= horizon else 0.0
    h = max(0.0, hazard)
    r = h + math.log(1.0 / DISCOUNT)
    return h / r * (1.0 - math.exp(-r * max(0, horizon)))


def break_timed(when: int, strike_now: bool, ready: int) -> bool:
    """H99 proto (rev 5, record item 7): whether a treaty's break the go-ahead allows goes now - the strike due, or
    the force standing beside the city by the next turn (`when` <= BREAK_NEXT) with a force to strike with. A break
    earlier gives the owner the turns until the strike (b1044 Viborg: 8 + 10 turns of "strike in 3-9")."""
    return ready > 0 and (strike_now or when <= BREAK_NEXT)


NUCLEAR_HOLD_DELAY = 2               # turns a force held in its cities is assumed to take longer to stand gathered (the
                                     # walk in once the gathering ends; doubted - simple now, read from the lines)
NUCLEAR_SCATTER_REACH = 4            # tiles from the staging city within which a city of ours takes a unit out of it
NUCLEAR_PER_CITY = 2                 # units of a campaign sent out of the staging to one city of ours at most
NUCLEAR_SPREAD_LOSS = 0.05           # program b1113 (pass 587): the chance a stack waiting at a tile is struck over its
                                     # wait (1 - e^(-rate x wait), air.stack_strike_rate) from which a shelter takes
                                     # NUCLEAR_PER_CITY attackers at most (shelter.place): below it the spread is noise
NUCLEAR_WAIT = 10                    # turns a force is assumed to wait at the staging where no strike is timed yet


@dataclass(frozen=True)
class NuclearHold:
    """A gathering campaign's force under nuclear strikes at its staging city (air.stack_strike_rate): `loss`, what
    the force waiting stacked there `wait` turns is expected to lose, against `delay`, what holding it in its own
    cities takes off the city's worth (NUCLEAR_HOLD_DELAY turns at operation.DISCOUNT). Where the loss is the
    greater (`held`), each attacker in a city of ours away from the staging waits there, and those in the staging
    are sent to the cities near it (`waits`: unit → the city it waits in) - the gathering's end (the march share
    in, or a strike timed) brings them in."""
    staging: Position
    rate: float
    wait: int
    force: float
    loss: float
    delay: float
    waits: Mapping[int, Position]

    @property
    def held(self) -> bool:
        return self.loss > self.delay


def nuclear_hold(belief: Belief, staging: Position, attackers: Iterable[Unit], rate: float, wait: int,
                 force: float, worth: float) -> NuclearHold:
    """Whether a gathering force waits in its cities rather than stacked at `staging`, and where each of `attackers`
    (ours, on the staging's land) waits: one already in a city of ours two tiles or more from the staging stays
    there; one within a tile of the staging goes to the nearest city of ours 2..NUCLEAR_SCATTER_REACH tiles from it
    (NUCLEAR_PER_CITY a city, by unit number), else stays. `force`: the shields of the force the campaign gathers;
    `rate`: the strikes a turn on the staging (air.stack_strike_rate); `worth`: the city's. A nuclear strike takes
    every unit on the tile and around it - in a city as in the open."""
    wait = max(1, wait)
    loss = (1.0 - math.exp(-max(0.0, rate) * wait)) * max(0.0, force)
    delay = max(0.0, worth) * (1.0 - DISCOUNT ** NUCLEAR_HOLD_DELAY)
    waits: dict[int, Position] = {}
    if loss > delay:
        land = belief.continent(staging)
        near = sorted((belief.distance(c.position, staging), c.position) for c in belief.world.cities
                      if 2 <= belief.distance(c.position, staging) <= NUCLEAR_SCATTER_REACH
                      and belief.continent(c.position) == land)
        sent: Counter[Position] = Counter()
        for u in sorted(attackers, key=lambda x: x.id):
            if belief.continent(u.position) != land:
                continue
            if belief.my_city_at(u.position) is not None and belief.distance(u.position, staging) >= 2:
                waits[u.id] = u.position
            elif belief.distance(u.position, staging) <= 1:
                to = next((p for _, p in near if sent[p] < NUCLEAR_PER_CITY), None)
                if to is not None:
                    sent[to] += 1
                    waits[u.id] = to
    return NuclearHold(staging, rate, wait, force, loss, delay, waits)


def nuclear_stack(rate: float, wait: int) -> bool:
    """Whether a stack waiting `wait` turns (one at least) where the nuclear strikes come at `rate` a turn
    (air.stack_strike_rate) is struck at NUCLEAR_SPREAD_LOSS or more: then it is spread to NUCLEAR_PER_CITY a place
    (shelter.place). Each unit of the stack beyond that is lost at that chance with the rest - the strike takes the
    tile and the tiles round it - against a place elsewhere it reaches in time, which costs the strike nothing."""
    return rate > 0.0 and 1.0 - math.exp(-rate * max(1, wait)) >= NUCLEAR_SPREAD_LOSS
