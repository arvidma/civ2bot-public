"""The tactical level: a unit's task and its situation become concrete actions.

`act()` is pure. It returns the actions to try in order; the bot carries out the first that the game accepts
(an order must be on the unit's Orders menu, which the bot passes in as `offered`).
"""
from __future__ import annotations

import heapq
import itertools
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from typing import Union

from typing import Callable, Collection

from civ2bot.rulebook import Ability, Domain
from civ2bot.civilopedia import Side, fight
from civ2bot.kit import Sighting
from civ2bot.units import UnitAction
from civ2bot import kit
from civ2bot.world import CityEra, Direction, Improvement, Position, Terrain, Unit, UnitOrders
from . import air, approach, campaign, intelligence, shelter
from . import garrison as garrisons
from . import belief as belief_mod
from .belief import Belief
from .knowledge import Role, UnitStats
from .operations import Leg, Task, TaskKind, Voyage, agent_in_reach, unseen_stage
from .opponents import Opponent

ATTACK_FLOOR = 0.3                   # odds below which no attack is worth its expected value however rich the prize
THREAT_REACH = 3                     # moves from one of our cities within which an enemy is a threat to it ...
THREAT_WORTH = 1.0                   # ... and what that adds to the worth of killing it, as a share of its cost
IN_THE_WAY = 0.5                     # ... and what standing on our way adds
SIEGE_FLOOR = 0.6                    # the odds a siege engine (attack thrice its defence) needs for a fight of its own choosing
LOSS_WORTH = 1.5                     # what our unit lost is worth against its cost: its veterancy, its place in a force
LAST_GUARD_ODDS = 0.9                # the odds the last unit of ours inside a city of ours needs to attack out of it
GOTO_REACH = 8                       # moves a single Go To is given; a farther target is reached in legs
SEA_ROUTE_LIMIT = 20000              # tiles a ship's own route search across the map's edge may look at: the whole sea
ARRIVAL_TURNS = 2                    # H198: turns within which an enemy stack's walk to a city of ours makes it a threat
FLEE_THREAT = 2.0                    # a civilian outside a city flees when the threat next turn exceeds this


@dataclass(frozen=True)
class Order:
    action: UnitAction               # an item on the Orders menu
    label: str = ""                  # its whole label where the action has more than one line ("Change to Forest")


@dataclass(frozen=True)
class GoTo:
    target: Position


@dataclass(frozen=True)
class Step:
    direction: Direction
    why: str = ""
    costed: bool = False             # a step of the costed way (or round the zones): the unit keeps to it (COSTED)


@dataclass(frozen=True)
class Failed:
    """The task cannot be carried out from here; the bot gives the unit something else to do this turn - or, where
    the unit is `boxed` in (no step it may take from where it stands), it holds this turn on the same task: the
    target is not at fault, and every other task would fail the same way."""
    reason: str
    boxed: bool = False


Action = Union[Order, GoTo, Step, Failed]

HOLD_ORDERS = (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN)
Offered = Collection[UnitAction]     # what the unit's Orders menu offers now (ActiveUnit.actions)


def _hold(offered: Offered) -> tuple[Action, ...]:
    return tuple(Order(o) for o in HOLD_ORDERS if o in offered) or (Order(UnitAction.SKIP_TURN),)


def work_shown(leg: str, offered: Offered, labels: Collection[str]) -> bool:
    """Whether the Orders menu shows the line a WORK task's leg orders: a change of terrain by its whole label (the
    menu read a moment before the game rebuilt it for this unit is the last unit's, and a "Change to Plains" there
    is no "Change to Forest" here - b102 s1 t253-267: three refused on Plains while the menu was a forest's), any
    other work by its action."""
    job = UnitAction.of(leg)
    if job is UnitAction.CHANGE_TERRAIN:
        return leg in labels
    return job is not None and job in offered


PILLAGED = frozenset({Improvement.FARMLAND, Improvement.IRRIGATION, Improvement.MINING, Improvement.RAILROAD,
                      Improvement.ROAD, Improvement.AIRBASE})


def _pillage(unit: Unit, offered: Offered, belief: Belief) -> tuple[Action, ...]:
    """Pillage, where the unit stands on land an enemy city works (within two tiles of it) and the land is improved:
    what its fields, mines and roads gave the city is gone until its settlers rebuild it."""
    if UnitAction.PILLAGE not in offered:
        return ()
    tile = belief.tile(unit.position)
    if tile is None or not tile.improvements & PILLAGED or pillage_owner(belief, unit.position) is None:
        return ()
    return (Order(UnitAction.PILLAGE),)


def pillage_owner(belief: Belief, p: Position) -> int | None:
    """Whose land the tile is for pillaging: the owner of the nearest foreign city within two tiles, where every
    foreign city within two is at war with us - land a city of a people we hold a treaty with may work is left alone
    (H99 rev 4: the first city found decided it, so a tile beside both a war enemy's city and a treaty partner's
    could be pillaged)."""
    near = [(belief.distance(k.position, p), k.owner) for k in belief.world.known_cities
            if k.owner != belief.my_civ and belief.distance(k.position, p) <= 2]
    if not near or not all(belief.at_war_with(o) for _, o in near):
        return None
    return min(near)[1]


def _step_out(unit: Unit, belief: Belief) -> Step | None:
    """A step from the city to a free tile of land beside it - along a road or railroad where there is one, so the
    way back in costs little."""
    around = [(d, t) for d, t in belief.world.map.neighbours(unit.position).items()
              if t.terrain.is_land and t.position not in belief.foreign_occupied]
    if not around:
        return None
    d, _ = min(around, key=lambda dt: (Improvement.RAILROAD not in dt[1].improvements,
                                       Improvement.ROAD not in dt[1].improvements, dt[0].name))
    return Step(d, "out of the city, to walk in again with its goods")


ZOC_REACH = 8                        # tiles from the target within which a ground unit walks round the enemy's zone of control
ZOC_REACH_LIMIT = 4000               # tiles no_way_cause looks at
ZOC_SEARCH = 600                     # tiles that search looks at


def _in_zoc(belief: Belief, p: Position) -> bool:
    """Whether an enemy unit or city stands next to `p`: the game's zone of control (a step from such a tile to
    another such tile is refused, unless a unit or city of ours stands on it)."""
    return any(n in belief.foreign_occupied for n in belief.world.map.adjacent(p))


class NoWay(Enum):
    """Why a land unit has no way to a tile, by what must be lifted for one to appear (no_way_cause)."""
    NO_LAND = "no land joins them"               # no way even over every land tile: across water, or uncharted
    FOREIGN_TILES = "foreign units or cities bar it"   # a way only over tiles foreign units or cities stand on
    ZONES = "the zones of control bar it"        # a way over free tiles, but the zones forbid its steps
    REFUSED = "only steps refused lately bar it"   # a way the rules allow: the game refused its steps (BLOCKED, shut)


def no_way_cause(unit: Unit, target: Position, belief: Belief) -> NoWay:
    """What keeps `unit` from any way over land to `target`: the first of the rules that, added in turn, closes the
    way. Said where a way is not found, since "boxed in" and "no way" were said of them all alike: b545 by t309,
    145 tasks given up "boxed in by the enemy's zone of control", Caravans among them, which no zone holds."""
    from collections import deque
    tiles = belief.world.map.tiles
    occupied = belief.foreign_occupied
    allowed = belief.zone_step(unit)

    def reached(free_only: bool, zones: bool) -> bool:
        start = unit.position
        seen = {start}
        queue = deque([start])
        while queue and len(seen) < ZOC_REACH_LIMIT:
            a = queue.popleft()
            for b in belief.world.map.adjacent(a):
                t = tiles.get(b)
                if b in seen or t is None or not t.terrain.is_land:
                    continue
                if free_only and b in occupied and b != target:
                    continue
                if zones and allowed is not None and not allowed(a, b):
                    continue
                if b == target:
                    return True
                seen.add(b)
                queue.append(b)
        return False

    if not reached(False, False):
        return NoWay.NO_LAND
    if not reached(True, False):
        return NoWay.FOREIGN_TILES
    if not reached(True, True):
        return NoWay.ZONES
    return NoWay.REFUSED


BLOCKED: set[tuple[Position, Position]] = set()   # steps the game refused this turn and the last (bot.note_blocked)
#: units that took a step of the costed way this turn (the bot notes them; cleared at the turn's start): they keep to
#: it for the rest of the turn. The game's Go To does not know the zones of control or the costed way's reasons, and
#: a unit stepped out of the costed regime was walked straight back by it: b717 s1 t445, two Mech. Inf. pickets
#: stepped E into Cyrene by the costed way, then sent by Go To to (135,81) through the zoned (135,83), stopped there,
#: and stepped E again - four times a turn, ~5 s each; b717 s2's Spies, Diplomats and Engineers the same west of
#: (112,86), ~8 s a seat-turn on both seats. Kept only while a foreign unit or city stands within KEPT_NEAR (the zones
#: the Go To would walk it back into) and the target within ROUTE_REACH: away from them the costed way is a step a
#: command where the Go To is one (b717 s1 t452: a Diplomat walked 36 rail steps by it, ~10 s) - or while the costed
#: way has led it no nearer the target than where it took the first costed step this turn (a detour round the zones:
#: b717 s2 t458-459, a Diplomat stepped NW and W round them to (111,93), out of KEPT_NEAR, and the Go To to (116,92)
#: walked it back E - three times a turn). The unit's id -> where it took that first step.
COSTED: dict[int, Position] = {}
KEPT_NEAR = 2
#: the tiles each unit has left by a step of the costed way this turn (the bot notes them with COSTED). A way that
#: turns back onto one of them from a tile it has left before as well goes round in a circle: the picture flips with
#: the unit's place (b717 s2 t464-468: Engineers #617 stepped SW from (109,93) "0.0 turns" and NE back "1.0 turns",
#: eight steps a turn, ~7 s, until "asked 8 times - Sleep") - one turn back is new knowledge, a second the circle.
LEFT: dict[int, set[Position]] = {}


def zoc_step(unit: Unit, target: Position, belief: Belief) -> Direction | None:
    """The first step of the shortest way over land to `target` that the zone of control allows: from a tile beside
    the enemy only to a tile not beside the enemy, or onto a tile of ours. None when there is no such way within
    ZOC_SEARCH tiles. (Seven Cannon landed four tiles from Rome among its units gave up on every refused step -
    replay2b237.)"""
    from collections import deque
    tiles = belief.world.map.tiles
    allowed = belief.zone_step(unit)
    start = unit.position
    before: dict[Position, Position] = {start: start}
    queue = deque([start])
    seen = 0
    while queue and seen < ZOC_SEARCH:
        a = queue.popleft()
        seen += 1
        for b in belief.world.map.adjacent(a):
            if b in before:
                continue
            t = tiles.get(b)
            if t is None or not t.terrain.is_land or (b in belief.foreign_occupied and b != target):
                continue
            # the zones hold a step onto the target too where it is a free tile (a stand beside a city), not a
            # fight: h9o t411-413, steps from one tile beside Delhi to another refused turn after turn
            if (b != target or b not in belief.foreign_occupied) and allowed is not None and not allowed(a, b):
                continue
            if (a, b) in BLOCKED:                          # refused by the game lately: the rule is not all known
                continue
            before[b] = a
            if b == target:
                while before[b] != start:
                    b = before[b]
                return belief.world.map.direction_towards(start, b)
            queue.append(b)
    return None


ROUTE_REACH = 12                     # tiles from the target within which a ground unit's way is costed (way_cost)
ROUTE_SEARCH = 1500                  # tiles that search looks at
ENEMY_NEAR = 3                       # an enemy within this many tiles: the way is costed, not left to the game's Go To
AGENT_STEPWISE = 4                   # an agent this many tiles from its target walks a step at a time (_walk stepwise)
LOST_TURNS = belief_mod.CLEAR_LOST_TURNS   # what losing the unit costs, in turns of its time (about its build time) - the
                                     # costed way's too (Belief.clearing_moves): one estimate of a fight on the way
FIGHT_FLOOR = belief_mod.CLEAR_FLOOR   # odds under which a fight on the way is not a way
THIRD_PARTY_TURNS = 20.0             # what a war with a people we are not at war with costs a way through its city, in
                                     # turns: its armies turned on us, and every people reading the deed


def way_cost(unit: Unit, target: Position, belief: Belief) -> "tuple[Direction, float] | None":
    """`_way` without cities to take on the way: the first step and its cost in turns."""
    found = _way(unit, target, belief, through_cities=False)
    return (found[0], found[1]) if found is not None else None


def _fighter(unit: Unit, belief: Belief) -> bool:
    """A unit that attacks its way open, as the allocator reads it (Belief.zone_reach): an attack, and no settler."""
    stats = belief.stats(unit)
    return stats is not None and stats.attack > 0 and belief.role(unit) is not Role.SETTLER


def cities_on_the_way(unit: Unit, target: Position, belief: Belief) -> tuple[Position, ...]:
    """The foreign cities the cheapest way to `target` takes, where taking them may be part of the way (the user,
    2026-10-17: it can be rational to take or crush cities on the way, third parties' included): empty where the
    way round is cheaper, or no way is found."""
    found = _way(unit, target, belief, through_cities=True)
    return found[2] if found is not None else ()


def _way(unit: Unit, target: Position, belief: Belief,
         through_cities: bool) -> "tuple[Direction, float, tuple[Position, ...], bool] | None":
    """The first step and the cost in turns of the cheapest way over land to `target` for `unit` - the user
    (2026-10-17): sneak or fight through, by terrain, road and railroad and the resistance placed. A step costs
    its moves (belief.step_cost) over the unit's; a tile with an enemy on it costs the fights to clear it (one
    attempt a turn at the odds the Civilopedia gives, the loss weighed at LOST_TURNS) and no fight under
    FIGHT_FLOOR is a way; the zone of control rules out a step from beside the enemy to beside the enemy unless a
    unit or city of ours stands there; cities are not walked through but the target's. None when no way is found
    within ROUTE_SEARCH tiles. A unit that can attack steps onto the enemies it clears whatever the zones - an
    attack, which the zones never refuse (GAME.TXT @ZOC rules moves) - and from a tile it cleared on to a tile no
    other unit's zone holds, as the allocator reads a fighter's reach (Belief.zone_reach opens every zone cast only by
    units of peoples at war): two war units side by side are no wall to it (b924 t439-443). The last of the answer
    says whether the way takes such a step the zones' rule refuses."""
    import heapq
    mine = belief.stats(unit)
    if mine is None:
        return None
    fighting = _fighter(unit, belief)
    moves = max(1, mine.moves)
    tiles = belief.world.map.tiles
    allowed = belief.zone_step(unit)                   # the zones of control as the game rules them (GAME.TXT @ZOC)
    enemies: dict[Position, list[Sighting]] = {}
    # a foreign unit we are not at war with stands where no step goes: a move there is the game's question (a
    # diplomat's bribe, an attack that breaks the peace), and the step is not taken - b379's diplomat stepped into
    # one seven times a turn, every turn
    bystanders: set[Position] = set()
    for s in belief.sightings:
        if s.seen_turn == belief.turn and (belief.at_war_with(s.owner) or s.position == target or s.owner in belief.fought_through):
            enemies.setdefault(s.position, []).append(s)
        elif s.seen_turn == belief.turn:
            bystanders.add(s.position)

    def clearing(p: Position) -> float | None:
        """Turns to clear the enemies on `p`, None when the fight is no way."""
        t = belief.tile(p)
        if t is None:
            return None
        total = 0.0
        city = belief.foreign_city_at(p)
        walls, coastal, sam = intelligence.city_defences(belief, city) if city is not None else (False, False, False)
        fortress = city is None and Improvement.FORTRESS in t.improvements
        for s in enemies.get(p, ()):
            theirs = belief.knowledge.unit(s.kind)
            if theirs is None or mine.attack == 0:
                return None
            side = Side.BARBARIAN if s.owner == belief_mod.BARBARIANS else Side.RIVAL
            odds = fight(mine, theirs, t.terrain, river=t.river, attacker_veteran=unit.veteran,
                         attacker_damage=unit.damage, defender_veteran=s.veteran, defender_damage=s.damage,
                         fortified=theirs.role is Role.DEFENDER, in_city=city is not None, walls=walls,
                         coastal=coastal, sam=sam, fortress=fortress, attacker_side=Side.OURS, defender_side=side)
            if (cover := covering_defender(belief, s)) is not None:
                odds = min(odds, fight(mine, cover, t.terrain, river=t.river, attacker_veteran=unit.veteran,
                                       attacker_damage=unit.damage, fortified=cover.role is Role.DEFENDER,
                                       in_city=city is not None, walls=walls, coastal=coastal, sam=sam,
                                       fortress=fortress, attacker_side=Side.OURS, defender_side=side))
            if odds < FIGHT_FLOOR:
                return None
            total += 1.0 / odds + (1.0 - odds) * LOST_TURNS
        return total

    def taking(p: Position) -> float | None:
        """Turns to take the foreign city on `p` by the attacks of this unit's kind: its garrison expected, each
        defender at the odds behind its walls, and - a people we are not at war with - the war it starts
        (THIRD_PARTY_TURNS); None where a treaty forbids it or the odds are no way."""
        from . import garrison
        k = belief.foreign_city_at(p)
        t = belief.tile(p)
        if k is None or t is None or mine.attack == 0:
            return None
        war = belief.at_war_with(k.owner)
        if not war and belief.under_treaty(k.owner) and k.owner not in belief.fought_through:
            return None
        g = belief.garrisons.get(p) or garrison.estimate(belief, k, mine)
        if g is None or not g.defenders:
            return 1.0 + (0.0 if war else THIRD_PARTY_TURNS)
        theirs = g.defenders[0].stats
        odds = fight(mine, theirs, t.terrain, river=t.river, attacker_veteran=unit.veteran,
                     attacker_damage=unit.damage, defender_veteran=g.defenders[0].veteran >= 0.5, fortified=True,
                     in_city=True, walls=g.walls >= 0.5, coastal=g.coastal >= 0.5, sam=g.sam >= 0.5,
                     sdi=g.sdi >= 0.5, attacker_side=Side.OURS,
                     defender_side=Side.BARBARIAN if g.barbarian else Side.RIVAL)
        if odds < FIGHT_FLOOR:
            return None
        return g.expected * (1.0 / odds + (1.0 - odds) * LOST_TURNS) + (0.0 if war else THIRD_PARTY_TURNS)

    def lifted(a: Position, b: Position) -> bool:
        """H83: whether the step from `a`, a tile whose enemies the way cleared, to `b` is free of the zones - no
        other unit we see casts one on `b`, and no city (Belief.city_zones: no fight clears a zone a city casts)."""
        if a == start or a not in enemies or b in belief.city_zones or b in belief.felt_zones:
            return False
        return not any(n != a and n in belief.foreign_occupied for n in belief.world.map.adjacent(b))

    start = unit.position
    best: dict[Position, float] = {start: 0.0}
    first: dict[Position, Direction | None] = {start: None}
    back: dict[Position, Position] = {}
    exempt: dict[Position, bool] = {start: False}      # H83: the way to the tile takes a step the zones' rule refuses
    heap = [(0.0, start.x, start.y, start)]
    seen = 0
    while heap and seen < ROUTE_SEARCH:
        cost, _, _, a = heapq.heappop(heap)
        if cost > best.get(a, float("inf")):
            continue
        seen += 1
        if a == target:
            d = first[a]
            if d is None:
                return None
            on_the_way = []
            p = a
            while p in back:
                p = back[p]
                if p != start and belief.foreign_city_at(p) is not None:
                    on_the_way.append(p)
            return d, cost, tuple(reversed(on_the_way)), exempt[a]
        for b in belief.world.map.adjacent(a):
            t = tiles.get(b)
            if t is None or not t.terrain.is_land:
                continue
            city_cost = 0.0
            if belief.foreign_city_at(b) is not None and b != target:
                if not through_cities:
                    continue                           # a city in the way is a campaign of its own
                taken = taking(b)
                if taken is None:
                    continue
                city_cost = taken                      # ... or a node with its price (cities_on_the_way)
            freed = False
            if (b != target or b not in belief.foreign_occupied) and allowed is not None and not allowed(a, b) \
                    and not city_cost:
                if not fighting or not (b in enemies or lifted(a, b)):
                    continue
                freed = True                           # H83: an attack, or a zone the way's own fight lifted
            if (a, b) in BLOCKED or b in bystanders and b not in enemies and not city_cost:
                continue
            step = max(belief.step_cost(a, b), 1.0 / moves) / moves if belief.step_cost(a, b) > 0 else 0.0
            step = min(step, 1.0)                      # a unit with its moves takes at least one step a turn
            fights = clearing(b) if b in enemies and not city_cost else 0.0
            if fights is None:
                continue
            c = cost + step + fights + city_cost
            if c < best.get(b, float("inf")):
                best[b] = c
                back[b] = a
                first[b] = first[a] if first[a] is not None else belief.world.map.direction_towards(a, b)
                exempt[b] = exempt[a] or freed
                heapq.heappush(heap, (c, b.x, b.y, b))
    return None


def _enemy_near(belief: Belief, p: Position, reach: int) -> bool:
    return any(s.seen_turn == belief.turn and belief.distance(s.position, p) <= reach
               and (belief.at_war_with(s.owner) or s.owner in belief.fought_through) for s in belief.sightings)


def _foreign_near(belief: Belief, p: Position, reach: int) -> bool:
    return any(belief.distance(q, p) <= reach for q in belief.foreign_occupied)


def night_stop(unit: Unit, target: Position, belief: Belief, home: Position,
               moves_left: int | None = None) -> Position | None:
    """H132 rev 8: where an exploring non-combat unit (a Diplomat, a Spy, an Explorer) walking to `target` ends this
    turn, where that is not where its walk would. The walk is free to pass beside a treaty partner's cities and units
    - an expulsion comes only in their turn, never on our step - so only the night is priced: the walk's end (the
    tile of its moves this turn nearest the target, over the roads) is sent home to `home` with the chance
    `Belief.expulsion_risk`, the rest of the way then from there; a tile of the turn's moves with no such chance is
    taken instead where its way left is shorter than the walk's expected one - (1 - risk) x the walk's end's way
    left + risk x the way from home, in tiles. None: the walk ends where it would (no risk there, or no safe tile
    worth the delay).

    With its whole moves left the unit stops only nearer its goal than it stands. A stop where it began the turn is
    no delay of one night: the next turn is the same turn again, and the last tile beside a treaty partner's city is
    at risk every night - L157's b086 #40 skipped twenty turns running two tiles from its goal, and of the turns the
    scouts of the memories on file were sent out, one in seven to t200 and half after it stood so."""
    stats = belief.stats(unit)
    whole = max(1, stats.moves if stats else 1)
    moves = float(moves_left if moves_left is not None else whole)
    land = belief.continent(unit.position)
    ends = []
    for q, m in belief.travel(unit.position, moves).items():
        t = belief.tile(q)
        if t is None or not t.terrain.is_land or belief.continent(q) != land \
                or q != unit.position and q in belief.foreign_occupied:
            continue
        ends.append((belief.distance(q, target), -m, q))
    if not ends:
        return None
    left, _, end = min(ends)
    risk = belief.expulsion_risk(end)
    if risk <= 0.0:
        return None
    expected = (1.0 - risk) * left + risk * belief.distance(home, target)
    if moves >= whole:
        expected = min(expected, float(belief.distance(unit.position, target)))
    # the safe tiles nearest the target first, of those the fewest moves away: a stop reached holds there
    for d, m, q in sorted((d, -m, q) for d, m, q in ends):
        if d >= expected:
            break
        if belief.expulsion_risk(q) <= 0.0:
            return q
    return None


def _walk(unit: Unit, target: Position, belief: Belief, moves_left: int | None = None,
          stepwise: bool = False) -> Action:
    """The unit's next action toward `target`: the game's Go To, or a step at a time where the way is costed.
    `stepwise`: an agent's walk - within AGENT_STEPWISE tiles of its target it is a step at a time on the costed way,
    each step asked again from where it got (the second machine's L50 / L54: four Diplomats sent one two-step Go To
    to a city stopped a tile short and died to the hunter's next turn; walked step by step they arrived 8 of 8)."""
    if Ability.STAYS_NEAR_LAND in unit.kind.abilities:
        return _along_the_coast(unit, target, belief, moves_left)
    ground = belief.role(unit) not in (Role.SHIP, Role.AIR)
    about = ground and belief.distance(unit.position, target) <= ROUTE_REACH \
        and (_in_zoc(belief, unit.position) or _enemy_near(belief, unit.position, ENEMY_NEAR))
    steps = stepwise and ground and belief.distance(unit.position, target) <= AGENT_STEPWISE
    start = COSTED.get(unit.id) if ground else None
    kept = start is not None and belief.distance(unit.position, target) <= ROUTE_REACH \
        and (_foreign_near(belief, unit.position, KEPT_NEAR)  # on the costed way this turn, the zones still about
             or belief.distance(unit.position, target) >= belief.distance(start, target))   # or on its detour
    if (about or kept or steps) \
            and (target not in belief.foreign_occupied or belief.distance(unit.position, target) > 1):
        # the enemy about: the way is costed - round the zone of control, over roads, through what can be
        # cleared - where the game's Go To is refused or blind
        left = LEFT.get(unit.id, set())
        costed = way_cost(unit, target, belief)
        d = costed[0] if costed is not None else zoc_step(unit, target, belief)
        if d is not None and unit.position in left and unit.position.step(d, belief.wrap) in left:
            return Order(UnitAction.SKIP_TURN)        # the way goes round in a circle this turn (LEFT): next turn
        if costed is not None:
            return Step(costed[0], f"the costed way ({costed[1]:.1f} turns)", costed=True)
        if d is not None:
            return Step(d, "round the zone of control", costed=True)
        if about:
            cause = no_way_cause(unit, target, belief)
            return Failed(f"boxed in by the enemy's zone of control ({cause.value}, from {unit.position})", boxed=True)
        # kept (or an agent's steps), but beyond the costed way's search with the enemy not about: the game's Go To
    if belief.distance(unit.position, target) == 1:
        if target in belief.foreign_occupied and belief.my_city_at(target) is None:
            # a step onto a foreign unit or city is an attack, or a question about a treaty - never a walk: wait
            return Order(UnitAction.SKIP_TURN)
        d = belief.world.map.direction_towards(unit.position, target)
        if d is not None:
            return Step(d, "last step")
    if crosses_the_seam(unit.position, target, belief.wrap):
        # the game's Go To goes astray across the map's edge (x = 0, where the world wraps): step by step instead,
        # along a way over land (the straight step east from (78,12) was the sea) - or for a ship over the sea and
        # through our ports (a Caravel on a ferry was sent the land way, and held where it stood, b197)
        tiles = belief.world.map.tiles
        at_sea = belief.role(unit) is Role.SHIP

        def passable(q: Position) -> bool:
            if q in belief.foreign_occupied and q != target:
                return False
            if at_sea:
                # a tile not seen is open water (sailable): the sea beyond the edge is seldom charted, and b237's
                # Transport of eight found "no way over the sea" for four turns with its force aboard
                return belief.sailable(q)
            t = tiles.get(q)
            return t is not None and t.terrain.is_land
        # (a ship's search looks at the whole sea: at the default limit of 3000 tiles a Transport found "no way"
        # across a hundred tiles of ocean on a world of ten thousand, its force for a capital aboard - b237)
        way = kit.route(belief.world.map, unit.position, lambda q: q == target, passable,
                        limit=SEA_ROUTE_LIMIT if at_sea else 3000)
        if not way and not at_sea:
            # the free land to the target is held by foreign units - a front across the way, or every tile beside
            # the city taken (k009a t194-208: fourteen Horsemen and a Chariot held 3-13 turns short of Kaupang by
            # "no way over land") - so the way through them: the first step never onto one, and once the enemy is
            # about the costed way above takes over, as the game's Go To would walk up to them on this side
            def through(q: Position) -> bool:
                t = tiles.get(q)
                return t is not None and t.terrain.is_land \
                    and (q not in belief.foreign_occupied or q == target or belief.distance(unit.position, q) > 1)
            way = kit.route(belief.world.map, unit.position, lambda q: q == target, through, limit=3000)
        d = belief.world.map.direction_towards(unit.position, way[0]) if way else None
        if d is not None:
            return Step(d, "across the map's edge")
        return Failed(f"no way over {'the sea' if at_sea else 'land'} across the map's edge")
    if belief.distance(unit.position, target) > GOTO_REACH:
        waypoint = _waypoint(unit, target, belief)
        if waypoint is not None:
            return GoTo(waypoint)
    return GoTo(target)


def crosses_the_seam(a: Position, b: Position, width: int) -> bool:
    """Whether the short way from `a` to `b` goes over the map's edge, where the world wraps round (x = 0)."""
    return bool(width) and abs(a.x - b.x) > width - abs(a.x - b.x)


COAST_SEARCH = 20000                 # tiles a trireme's route search looks at: the whole coast of a world of ten thousand


def _coastal_route(unit: Unit, belief: Belief, goal: "Callable[[Position], bool]",
                   moves_left: int | None = None) -> Action:
    """The first step of the shortest route through known coastal water and our own ports to the nearest tile
    `goal` accepts, or Failed when none is in reach.

    The route may cross a strait of open water no wider than the ship can cross in one turn's moves and land beside
    the coast again: the sea takes a trireme only when it ends a turn away from land. Such a crossing is begun only
    from the coast with the moves to finish it (`moves_left`, the status panel's "Moves:"); short of them the ship
    waits for the next turn. Once out on open water it goes on to the far coast."""
    stats = belief.stats(unit)
    reach = max(1, stats.moves if stats is not None else 1)
    path = belief.coastal_path(unit.position, goal, reach, COAST_SEARCH)
    if path is None:
        return Failed("nothing in reach along the coast")
    coastal = belief.coastal_water
    first = path[0]
    if not coastal(first) and coastal(unit.position):
        # a crossing: begun only with the moves to reach the far coast this turn - where the moves are known (the
        # panel's "Moves:" read); unknown or read as none at the turn's start, the ship's full moves are assumed, or
        # it skipped every turn and never sailed (replayb237's Trireme, sixteen turns beside the coast)
        span = next((i + 1 for i, p in enumerate(path) if coastal(p)), len(path))
        known = moves_left if moves_left else reach
        if known < span:
            return Order(UnitAction.SKIP_TURN)
    d = belief.world.map.direction_towards(unit.position, first)
    return Step(d, "along the coast" if coastal(first) else "across the strait") if d is not None \
        else Failed("already there")


def _along_the_coast(unit: Unit, target: Position, belief: Belief, moves_left: int | None = None) -> Action:
    """A ship the sea may swallow (a trireme) goes one step at a time and only by sea next to land, so that wherever
    its moves run out it ends the turn beside the coast. The game's Go To takes the shortest way, across open water."""
    return _coastal_route(unit, belief, lambda p: p == target, moves_left)


def _explore_the_coast(unit: Unit, belief: Belief, moves_left: int | None = None) -> Action:
    """A trireme exploring heads for the nearest coastal water that borders the unknown, measured along the coast
    and chosen afresh at every step: each step then leads towards something new. A fixed target is no good here -
    every step reveals tiles, the shortest way to it changes side, and the ship goes back and forth."""
    return _coastal_route(unit, belief, lambda p: any(belief.tile(n) is None
                                                      for n in belief.world.map.adjacent(p)), moves_left)


def _waypoint(unit: Unit, target: Position, belief: Belief) -> Position | None:
    """A known tile within GOTO_REACH of the unit, on its continent (or sea), as near the target as possible: the GUI's
    Go To is a drag between two tiles the map window shows at once, so a far target is reached in legs."""
    here = belief.continent(unit.position)
    if belief.role(unit) is Role.SHIP:
        # a ship follows its way over the sea, round the capes: the tile nearest the target as the crow flies was
        # often behind a coast, no nearer by sea, and the far target was asked of Go To at once - refused, turn after
        # turn ("not visible in the map window at the same time"), with a war's force waiting at the port (b203)
        # through uncharted water too (sailable), as every voyage is reckoned: Go To takes the ship to the last
        # known tile of the way in reach, and its own steps go on into the unknown from there (b333)
        def sea(q: Position) -> bool:
            return belief.sailable(q) and (q not in belief.foreign_occupied or q == target)
        way = kit.route(belief.world.map, unit.position, lambda q: q == target, sea, limit=SEA_ROUTE_LIMIT)
        if way:
            leg = list(itertools.takewhile(lambda q: belief.tile(q) is not None
                                           and belief.distance(unit.position, q) <= GOTO_REACH, way))
            return leg[-1] if leg and leg[-1] != target else None
    else:
        # a land unit follows the way our own steps take (bot._step_towards: known land, round foreign units and the
        # zones of control): the tile nearest the target as the crow flies lay back up a peninsula the walk had left,
        # and six Freights of b965 s1 went to and fro between (125,79) and the steps south of it for sixty turns -
        # the leg north, our own way south, every turn. As the crow flies only where our map knows no way
        def land(q: Position) -> bool:
            t = belief.tile(q)
            return t is not None and t.terrain.is_land and (q not in belief.foreign_occupied or q == target)
        way = kit.route(belief.world.map, unit.position, lambda q: q == target, land, step_ok=belief.zone_step(unit))
        if way:
            leg = list(itertools.takewhile(lambda q: belief.distance(unit.position, q) <= GOTO_REACH, way))
            return leg[-1] if leg and leg[-1] != target else None
    if here is not None:
        area = [p for p, c in belief.continents.items() if c == here]
    else:
        seas = belief.seas_at(unit.position)
        area = [p for p, c in belief.seas.items() if c in seas]
    near = [p for p in area if 1 < belief.distance(unit.position, p) <= GOTO_REACH]
    if not near:
        return None
    best = min(near, key=lambda p: (belief.distance(p, target), -belief.distance(unit.position, p), p))
    return best if belief.distance(best, target) < belief.distance(unit.position, target) else None


def stack_arrives(belief: Belief, at: Position, moves: int, turns: int = ARRIVAL_TURNS) -> bool:
    """H198 stage A: whether an enemy stack at `at` whose slowest attacker has `moves` moves can stand at a city of
    ours within `turns` turns - over the known land and its roads and railways (`Belief.travel`, the zones left
    out: the enemy's walk, not ours). Reach is time, not tiles (the project owner, 2026-12-12): a Howitzer stack on a
    railway is one turn off from twenty tiles, a Cannon in the hills three tiles off is two."""
    if moves <= 0 or turns <= 0:
        return False
    ways = belief.travel(at, moves * turns + 1e-6)
    return any(c.position in ways for c in belief.world.cities)


def counter_walk(belief: Belief, start: Position, target: Position, budget: float) -> tuple[Position, ...] | None:
    """H198 stage A: our own way from `start` to a tile beside the enemy stack at `target` within `budget` moves -
    the tiles stepped onto, the last the one the unit strikes from; None where none is in reach. Our steps
    (`Belief.step_cost`, roads and railways), round the zones of control (`Belief.passage` with no fight: `detour`),
    never onto a foreign unit or city; the tile struck from is land and has no other enemy unit seen beside it - the
    unit that wins stands there in the open when the enemy's turn comes. The cheapest such tile; of equals the
    first in the map's order."""
    if budget <= 0 or belief.distance(start, target) <= 1:
        return None
    free = frozenset({p.civ for p in belief.world.powers if belief.at_war_with(p.civ)} | {belief_mod.BARBARIANS})
    occupied = belief.foreign_occupied
    others = frozenset(s.position for s in belief.sightings
                       if s.seen_turn == belief.turn and s.position != target and belief.at_war_with(s.owner))
    beside = frozenset(belief.world.map.adjacent(target))
    cost: dict[Position, float] = {start: 0.0}
    came: dict[Position, Position] = {}
    heap: list[tuple[float, Position]] = [(0.0, start)]
    while heap:
        c, p = heapq.heappop(heap)
        if c > cost.get(p, float("inf")):
            continue
        if p in beside:
            if not any(q in others for q in belief.world.map.adjacent(p)):
                way = [p]
                while way[-1] in came:
                    way.append(came[way[-1]])
                return tuple(reversed(way[:-1]))
            continue                                   # in the stack's zone: no step on along it
        for n in belief.world.map.adjacent(p):
            t = belief.tile(n)
            if n == target or t is None or not t.terrain.is_land or n in occupied \
                    or belief.foreign_city_at(n) is not None:
                continue
            nc = c + belief.step_cost(p, n)
            if nc > budget:
                continue
            nc += belief.passage(p, n, free, detour=True)
            if nc <= budget and nc < cost.get(n, float("inf")):
                cost[n] = nc
                came[n] = p
                heapq.heappush(heap, (nc, n))
    return None


def covering_defender(belief: Belief, s: Sighting) -> UnitStats | None:
    """The defender to expect under the top unit of a foreign stack (`Sighting.stacked`: the map's doubled shield
    shows that more stand there, not what): the best ground defender of the owner's seen - in sight now or in its
    arsenal (Belief.arsenal), as a city's garrison is reckoned (garrison.owners_best) - else the best of our own -
    peoples stand near each other in the race of arms. The game sends the tile's best defender out, so a Settlers on
    top says nothing of the Pikemen under it (b826 t263: two Cannon of a campaign at "odds 1.00" on a stacked
    Settlers, both lost). On the kinds in sight alone, b1221 s2 t439 took the Mech. Inf. under seat 1's Artillery at
    (22,50), out of sight that turn, for Riflemen and lost 14 fights at odds 0.87-0.99. None for a lone unit, or where
    no defender of anyone's is known.

    The stronger of its best seen and the defender its era is drawn in (`_era_defender`: the visible era style of its
    cities, garrison.ERA_DEFENDER; where none of its cities is known and no kind of its of Role.DEFENDER was seen,
    our own best) - as a city's garrison is reckoned (garrison.best_defender): a
    people that fields Howitzers covers them with something. The second machine's L87 (hx2 r2 t115): a Mech. Inf.
    walked out of Cordoba at "2.0 defenders (Howitzer) odds 0.92" - the stack's hidden unit priced as a second Howitzer,
    the only kind of theirs seen in that run - against a Mech. Inf. under the Howitzer; the fight was lost with no hit
    point taken off, and Cordoba fell. The era's defender stands beside the kinds seen also where a defender of the
    owner's was seen before (its arsenal keeps the Musketeers of three eras ago): L89 hx2 r1 / hg2 r0 t115 read the
    host's [Mech. Inf., Howitzer(, Howitzer)] as "2.0 defenders (Howitzer)" - a Howitzer's defence value beat the
    old defenders seen, the era was not asked - and lost at odds 0.95. The era is also the one the kinds seen imply
    (`garrison.implied_era`): a people fielding Howitzers holds the advances of the Mech. Inf.'s era whatever its
    cities were drawn in (L91). Barbarians are left to the kinds seen: their bands are raiders, and no city of theirs
    draws an era."""
    if not s.stacked:
        return None
    k = belief.knowledge

    def ground(st: UnitStats | None, roles: tuple[Role, ...]) -> bool:
        return st is not None and st.defense > 0 and st.domain is Domain.GROUND and st.role in roles
    kinds = {x.kind for x in belief.sightings if x.owner == s.owner} | set(belief.arsenal.get(s.owner, {}))
    seen = [st for kind in kinds if ground(st := k.unit(kind), (Role.DEFENDER, Role.ATTACKER)) and st is not None]
    ours = [st for u in belief.world.units if ground(st := belief.stats(u), (Role.DEFENDER,)) and st is not None]
    theirs = seen or ours
    if seen and s.owner != belief_mod.BARBARIANS:
        theirs = list(seen)
        if (era := _era_defender(belief, s.owner, seen)) is not None:
            theirs.append(era)
        if ours and not any(c.owner == s.owner for c in belief.world.known_cities) \
                and not any(st.role is Role.DEFENDER for st in seen):
            theirs.append(max(ours, key=lambda st: (st.defense_value, st.cost)))
    return max(theirs, key=lambda st: (st.defense_value, st.cost), default=None)


def _era_defender(belief: Belief, owner: int, seen: "Collection[UnitStats]" = ()) -> UnitStats | None:
    """The defender of the most advanced era `owner` is known to stand in (garrison.ERA_DEFENDER): the era its known
    cities are drawn in (what the map shows every player, civ2.exe 0x56D410), or the one its kinds `seen` imply
    (garrison.implied_era: a Howitzer's advances hold Automobile and Electronics) where that is later; None where
    neither says more than the ancient era and none of its cities is known. The second machine's L91: in its
    fixtures the Mongols' cities were drawn ancient while they fielded Howitzers (units set in by the Cheat menu),
    and 4 of 11 stacks of a Howitzer over a Mech. Inf. read "2.0 defenders (Howitzer)" - the era's Pikemen lost to
    the Howitzer's defence value."""
    eras = [c.drawn_era for c in belief.world.known_cities if c.owner == owner]
    implied = [garrisons.implied_era(st) for st in seen]
    if not eras and all(e is CityEra.ANCIENT for e in implied):
        return None
    return belief.knowledge.unit(garrisons.ERA_DEFENDER[max((*eras, *implied), key=lambda e: garrisons.ERA_RANK[e])])


ATTACK_WHY = "attack at odds"        # the reason of an attack step: the bot logs its fight at INFO


def _attack(unit: Unit, belief: Belief, target: Position | None = None) -> Step | None:
    """An enemy next to us whose death is worth more than the risk to ours (only powers we are at war with, and never
    into a city, where the defenders cannot be seen): the odds times what killing it brings - its shields, the whole
    stack in the open (all die with their defender), more where it threatens a city of ours (THREAT_REACH) or stands
    on our way to `target` - against the odds of losing ours, at LOSS_WORTH of its shields. A stack (the doubled
    shield) is fought at the odds against its likely best defender (`covering_defender`) and kills that one too. A
    unit on its way does not walk round what it can kill for profit, nor attack what it would better go round."""
    mine = belief.stats(unit)
    if mine is None or mine.attack == 0 or belief.role(unit) not in (Role.ATTACKER, Role.DEFENDER):
        return None
    best: tuple[float, Direction, float, str] | None = None
    for s in belief.sightings:
        if s.seen_turn != belief.turn or belief.distance(unit.position, s.position) != 1:
            continue
        got = attack_gain(unit, mine, s, belief, target)
        if got is None:
            continue
        gain, odds, what = got
        d = belief.world.map.direction_towards(unit.position, s.position)
        if d is None:
            continue
        if best is None or gain > best[0]:
            best = (gain, d, odds, what)
    return Step(best[1], f"{ATTACK_WHY} {best[2]:.2f} {best[3]}") if best else None


def attack_gain(unit: Unit, mine: UnitStats, s: Sighting, belief: Belief, target: Position | None = None,
                at: Position | None = None) -> tuple[float, float, str] | None:
    """What attacking the sighted enemy is worth to the unit (`_attack`'s arithmetic, from `at` - the tile it attacks
    from, its own by default): (gain, odds, what) where the fight is worth having - a power at war with us, on land
    and out of a city, the odds above the floor (SIEGE_FLOOR for a siege engine, LAST_GUARD_ODDS for the last unit
    inside a city of ours: `last_inside`) and the gain above nothing - else
    None. H99 rev 5's raids weigh the same fight a waiting unit would take from the tile beside it."""
    if s.seen_turn != belief.turn or not belief.at_war_with(s.owner) or belief.foreign_city_at(s.position) is not None:
        return None
    theirs = belief.knowledge.unit(s.kind)
    tile = belief.tile(s.position)
    if theirs is None or tile is None or not tile.terrain.is_land:
        return None
    if theirs.role is Role.AIR and not mine.attacks_air:
        return None                                   # "Only Fighters may attack enemy air units."
    # A defensive unit is taken to be fortified: the sighting does not say, and one that is defends half as
    # well again (a Catapult attacked Pikemen on hills at 0.81 unfortified - 0.50 fortified - and died)
    fortress = Improvement.FORTRESS in tile.improvements
    side = Side.BARBARIAN if s.owner == belief_mod.BARBARIANS else Side.RIVAL
    odds = fight(mine, theirs, tile.terrain, river=tile.river, attacker_veteran=unit.veteran,
                 defender_veteran=s.veteran, attacker_damage=unit.damage, defender_damage=s.damage,
                 fortified=theirs.role is Role.DEFENDER, fortress=fortress, attacker_side=Side.OURS,
                 defender_side=side)
    prize = float(theirs.cost)
    under = ""
    if (cover := covering_defender(belief, s)) is not None:
        hidden = fight(mine, cover, tile.terrain, river=tile.river, attacker_veteran=unit.veteran,
                       attacker_damage=unit.damage, fortified=cover.role is Role.DEFENDER, fortress=fortress,
                       attacker_side=Side.OURS, defender_side=side)
        odds = min(odds, hidden)
        prize += cover.cost               # all die with the defender that loses
        under = f", a stack: {cover.name} likely under the {theirs.name}"
    elif s.stacked:
        under = ", a stack"
    # a siege engine is the force, not a skirmisher: it does not throw itself at a Partisans in the open at one
    # chance in three (two Cannon of the last resort by Rome, replay2b237)
    floor = SIEGE_FLOOR if mine.attack >= 3 * max(1, mine.defense) else ATTACK_FLOOR
    if last_inside(unit, belief):
        # the last guard of a city does not throw it away on a fight it may lose: h188s2a t262, #255 Musketeers, the
        # one unit inside Londinium at danger 1.00, attacked out at 0.63 and died - the city fell held by nobody next
        # turn. Its own shields are not the whole price of losing it
        floor = max(floor, LAST_GUARD_ODDS)
    if odds < floor:
        return None
    if any(belief.distance(s.position, c.position) <= THREAT_REACH for c in belief.world.cities):
        prize *= 1.0 + THREAT_WORTH
    start = unit.position if at is None else at
    if target is not None and belief.distance(s.position, target) < belief.distance(start, target):
        prize *= 1.0 + IN_THE_WAY
    gain = odds * prize - (1.0 - odds) * mine.cost * LOSS_WORTH
    if gain <= 0:
        return None
    return gain, odds, f"on the {theirs.name} (worth {gain:.0f}{under})"


def last_inside(unit: Unit, belief: Belief) -> bool:
    """The unit stands in a city of ours and no other ground unit of ours able to defend stands there with it: lost
    in a fight out of the city, it leaves the city held by nobody."""
    if belief.world.city_at(unit.position) is None:
        return False
    for other in belief.world.units_at(unit.position):
        st = belief.stats(other)
        if other.id != unit.id and st is not None and st.defense > 0 and st.domain is Domain.GROUND:
            return False
    return True


COUNTER_EXPOSURE = 0.3               # the share of an attacker's shields lost where it stays out beside the stack's tile


@dataclass(frozen=True)
class Approach:
    """A counterstrike from two tiles: the step beside the enemy stack, what it spends, and the cost of the stand the
    unit is left in when it cannot step back home after the attack (`counter_approach`)."""
    via: Position
    spent: float
    returns: bool
    exposure: float


def counter_approach(unit: Unit, target: Position, belief: Belief) -> Approach | None:
    """How a ground unit two tiles from an enemy stack reaches it this turn (H46's arm): one step onto a free land
    tile beside the stack that the zones of control allow and that leaves a whole move for the attack (`spent <=
    moves - 1`, a damaged unit's moves cut by its health as the game cuts them), by rail or road the cheapest. Where
    the moves left after the attack do not carry it back, the stand in the open is a cost: COUNTER_EXPOSURE of its
    shields. None where no such step exists."""
    st = belief.stats(unit)
    if st is None or st.attack <= 0 or st.domain.value != "ground" or belief.distance(unit.position, target) != 2:
        return None
    hp = st.hit_points * 10
    moves = float(st.moves) * max(0, hp - unit.damage) / hp if hp > 0 else float(st.moves)
    allowed = belief.zone_step(unit)
    occupied = belief.foreign_occupied
    best: Approach | None = None
    for d in Direction:
        n = unit.position.step(d, belief.wrap)
        t = belief.tile(n)
        if t is None or not t.terrain.is_land or n in occupied or belief.distance(n, target) != 1 \
                or (allowed is not None and not allowed(unit.position, n)):
            continue
        spent = belief.step_cost(unit.position, n)
        if spent > moves - 1:
            continue
        returns = spent + 1 + belief.step_cost(n, unit.position) <= moves
        a = Approach(n, spent, returns, 0.0 if returns else COUNTER_EXPOSURE * st.cost)
        if best is None or (a.exposure, a.spent, a.via) < (best.exposure, best.spent, best.via):
            best = a
    return best


def _sheltered(unit: Unit, belief: Belief) -> bool:
    """In one of our cities, or with a defender on its tile: where a civilian does not flee from."""
    return belief.my_city_at(unit.position) is not None or bool(belief.defenders_at(unit.position))


def _flee(unit: Unit, belief: Belief) -> Action | None:
    """A civilian in the open with danger close: back to the nearest own city the zones of control let it walk to
    (Belief.zone_reachable). b1141 s1 t444-506: Engineers in a pocket of enemy zones fled to the nearest city beyond
    them, were refused the Go To and fled again, two refusals a unit a turn; with no city in reach it stays on its task
    (or waits out the danger where it is)."""
    if _sheltered(unit, belief):
        return None
    if belief.threat(unit.position, horizon=1) < FLEE_THREAT:
        return None
    here = belief.continent(unit.position)
    cities = [c.position for c in belief.world.cities if belief.continent(c.position) == here
              and belief.zone_reachable(unit, c.position)]
    if not cities:
        return None
    return _walk(unit, min(cities, key=lambda c: (belief.distance(unit.position, c), c)), belief)


def _step_onto(unit: Unit, target: Position, belief: Belief, why: str) -> Action | None:
    d = belief.world.map.direction_towards(unit.position, target)
    return Step(d, why) if d is not None and belief.distance(unit.position, target) == 1 else None


def _ferry(voyage: Voyage, unit: Unit, offered: Offered, belief: Belief,
           moves_left: int | None = None) -> tuple[Action, ...]:
    """The legs of a ferry (ferry.tasks): the ship waits, sails and unloads; a passenger walks, boards, rides, lands.
    `moves_left` goes to the ship's way: a trireme begins a strait only with the moves to cross it - without them,
    45 of 77 colony ferries given up before t200 (b5xx) ended with their trireme lost at sea, a crossing begun on the
    last move of the turn as if the ship had all three."""
    sleep = tuple(Order(o) for o in (UnitAction.SLEEP, UnitAction.SKIP_TURN) if o in offered) \
        or (Order(UnitAction.SKIP_TURN),)
    if belief.role(unit) is Role.SHIP and len(belief.world.units_at(unit.position)) > \
            belief.world.stack_shown(unit.position):
        # A ship resting below the units the game shows of its tile cannot be picked again (only one awaiting orders
        # is reached, through the game's own turn of the units): b1165 s1's two Transports slept at sea under their
        # nine riders, nos. 10 and 11 of the tile, and "cannot be picked" every turn from t254 - the war force
        # stranded. It skips the turn instead, and comes up again next turn.
        sleep = (Order(UnitAction.SKIP_TURN),)
    # Unload wakes whoever sleeps aboard; once nobody does, the ship has nothing more to do this turn (asked again it
    # would unload an empty hold until its actions ran out). Only its own ferry's riders count: the game's Unload
    # wakes neither another ship asleep on the tile nor that ship's riders - b1221 s1 t430-434: Transports #355,
    # #232 and #418 unloaded seven times a turn beside Hamburg over a Transport asleep after its own landing, or
    # #405 asleep with its eight riders bound home
    asleep_aboard = any(u.orders is UnitOrders.SLEEPING and u.id in voyage.cargo
                        for u in belief.world.units_at(unit.position) if u.id != unit.id)
    unload = (Order(UnitAction.UNLOAD),) if UnitAction.UNLOAD in offered and asleep_aboard else ()
    if voyage.leg in (Leg.WAIT, Leg.SAIL, Leg.WALK):
        if unit.position == voyage.to:
            if voyage.leg is Leg.SAIL:
                return unload + sleep
            if voyage.leg is Leg.WAIT and belief.role(unit) is Role.SHIP:
                # the ship at its pickup skips the turn rather than sleeps: it comes up by itself each turn of the
                # gathering, and sails the turn its last riders step on (bot.board_and_sail, ferry.boarded) - not
                # the turn after, loaded overnight outside the port
                return (Order(UnitAction.SKIP_TURN),)
            return sleep
        return (_walk(unit, voyage.to, belief, moves_left),) + sleep
    if voyage.leg is Leg.UNLOAD:
        return unload + sleep
    if voyage.leg in (Leg.BOARD, Leg.LAND):
        to: Position | None = voyage.to
        if voyage.leg is Leg.LAND and (unit.position, voyage.to) in BLOCKED:
            # the game refused the step ashore there: another free tile of that shore beside the ship, else the rider
            # skips the turn aboard - not Sleep, which the ship's Unload wakes to the same refused step (b1221 s2
            # t402-412: two Cannon and a Diplomat on #290 at (39,49), the step E to (41,49) refused, asked seven
            # times a turn for eleven turns)
            to = _landing_round(unit.position, voyage.to, belief)
            if to is None:
                return (Order(UnitAction.SKIP_TURN),)
        step = _step_onto(unit, to, belief, voyage.leg.value) if to is not None else None
        return ((step,) if step else ()) + sleep
    return sleep                                          # ride


def _landing_round(aboard: Position, landing: Position, belief: Belief) -> Position | None:
    """Another tile to step ashore on from `aboard`, the step onto `landing` refused: land of the landing's own shore
    beside the ship that no foreign unit or city holds and no refused step leads to, the nearest the landing first."""
    shore = belief.continents.get(landing)
    free = [n for n in belief.world.map.adjacent(aboard)
            if n != landing and (t := belief.tile(n)) is not None and t.terrain.is_land
            and (shore is None or belief.continents.get(n) == shore)
            and n not in belief.foreign_occupied and (aboard, n) not in BLOCKED]
    return min(free, key=lambda n: (belief.distance(n, landing), n)) if free else None


def _fly_towards(unit: Unit, target: Position, belief: Belief, why: str, beside: bool = False) -> Action:
    """An aircraft on its way to `target` (to the tile beside it, with `beside`: a strike is flown from there). Far
    off, the game's own Go To flies it there in one order - round the enemy, over land and sea alike; the last moves
    are single steps, round any tile an enemy stands on (a step onto one is an attack)."""
    here = unit.position
    left = belief.distance(here, target)
    if beside and left > 2:
        free = [n for n in belief.world.map.adjacent(target) if n not in belief.foreign_occupied]
        if free:
            spot = min(free, key=lambda n: (belief.distance(here, n), n))
            if 1 < belief.distance(here, spot) <= GOTO_REACH:
                return GoTo(spot)
    elif not beside and 2 < left <= GOTO_REACH:
        return GoTo(target)
    steps = sorted(Direction, key=lambda d: (belief.distance(here.step(d, belief.wrap), target), d.name))
    for d in steps:
        n = here.step(d, belief.wrap)
        if n == target or (n not in belief.foreign_occupied and belief.distance(n, target) <= left):
            return Step(d, why)
    return Failed("no way through")


def _sleep(offered: Offered, aloft: bool = False) -> tuple[Action, ...]:
    """Rest for the turn. An aircraft in the air neither sleeps nor fortifies (the units domain does not offer it),
    and Skip Turn there brings it down at once: it waits, and the turn ends with it where it is."""
    if aloft:
        return tuple(Order(o) for o in (UnitAction.WAIT,) if o in offered)
    return tuple(Order(o) for o in (UnitAction.SLEEP, UnitAction.SKIP_TURN) if o in offered) \
        or (Order(UnitAction.SKIP_TURN),)


def _fly(task: Task, unit: Unit, offered: Offered, belief: Belief, fuel_left: int | None) -> tuple[Action, ...]:
    """An aircraft's task as moves. Before anything else, the fuel: one that could not reach a base later flies home
    now. A strike flies out to the target and attacks it from the tile beside; with the target gone (or struck), the
    aircraft goes home to the base the plan named, and a station is a base to stand at, asleep until needed."""
    stats = belief.stats(unit)
    fuel = fuel_left if fuel_left is not None else (stats.fuel if stats else None)
    base = task.city if task.kind is TaskKind.SORTIE and task.city is not None \
        else air.nearest_base(belief, unit.position)

    def can_strike(target: Position) -> bool:
        """The strike from here, and the way home after it, within the fuel left."""
        return stats is not None and fuel is not None and base is not None and air.round_trip(
            stats, fuel, max(0, belief.distance(unit.position, target) - 1), belief.distance(target, base))

    homes = air.bases(belief)
    aloft = unit.position not in homes

    def rest() -> tuple[Action, ...]:
        return _sleep(offered, aloft)

    sortie = task.kind is TaskKind.SORTIE and task.target is not None
    # a foreign city is there to strike with its garrison unseen this turn (the strike's estimate of it is "prior"):
    # read off the sightings alone, every aircraft of a strike on a city flew home without a fight (b1123 s1 t496).
    # A people a treaty binds us to is no target unless a campaign fights through it (as `taking` on land): the
    # game's "would break the peace" is cancelled and the aircraft, still beside it, asked again - b1155 s2 t481 one
    # Bomber's sortie seven times in a turn.

    def struck(owner: int) -> bool:
        return belief.at_war_with(owner) or not belief.under_treaty(owner) or owner in belief.fought_through

    city_there = belief.foreign_city_at(task.target) if sortie and task.target is not None else None
    there = sortie and task.target is not None and (
        any(x.position == task.target and x.seen_turn == belief.turn and struck(x.owner) for x in belief.sightings)
        or (city_there is not None and struck(city_there.owner)))
    home = air.must_return(belief, unit.position, fuel_left)
    if home is not None and not (there and task.target is not None and can_strike(task.target)):
        return (_fly_towards(unit, home, belief, "home before the fuel runs out"),) + rest()
    if sortie and task.target is not None:
        if there and belief.distance(unit.position, task.target) == 1 and can_strike(task.target):
            d = belief.world.map.direction_towards(unit.position, task.target)
            if d is not None:
                return (Step(d, "air strike"),)
        if there and can_strike(task.target):
            return (_fly_towards(unit, task.target, belief, "out on a strike", beside=True),) + rest()
        if base is not None and unit.position != base:
            return (_fly_towards(unit, base, belief, "home from the strike"),) + rest()
        return rest()
    if task.kind is TaskKind.STATION and unit.position in homes and task.target not in homes:
        return rest()                           # its carrier has sailed on, with it aboard: still at a base
    target = task.target if task.kind is TaskKind.STATION else None
    if target is None or task.kind is TaskKind.RETIRE:
        target = task.target if task.kind is TaskKind.RETIRE else air.nearest_base(belief, unit.position)
    if target is not None and unit.position != target:
        return (_fly_towards(unit, target, belief, "to its base"),) + rest()
    if task.kind is TaskKind.RETIRE:
        return tuple(Order(o) for o in (UnitAction.DISBAND,) if o in offered) + rest()
    return rest()


CIVILIANS = (Role.SETTLER, Role.TRADER, Role.DIPLOMAT, Role.EXPLORER)


def _waits_out_danger(task: Task, unit: Unit, belief: Belief) -> bool:
    """A civilian sheltered where it stands (a city, a fortress, a guard beside it) with its task elsewhere, and danger
    close by: it waits the danger out instead of stepping out to flee back - engineers stepped to and fro between a
    city and their job all turn long, free along the railroad, until their actions ran out (b008, b014). The same where
    the danger is on the tile it would step out to: from there it would flee straight back (b379 seat 2 t396-t433:
    Settlers between a city and their fortress job beside it, NW and SE until "asked 7 times this turn", every turn -
    the city itself under the flee threat, the job tile over it)."""
    if task.target is None or task.target == unit.position or not _sheltered(unit, belief):
        return False
    if belief.threat(unit.position, horizon=1) >= FLEE_THREAT:
        return True
    going = _walk(unit, task.target, belief)
    if isinstance(going, Step):
        to = unit.position.step(going.direction, belief.wrap)
        return belief.my_city_at(to) is None and not belief.defenders_at(to) \
            and belief.threat(to, horizon=1) >= FLEE_THREAT
    return False


def stays_resting(task: Task, unit: Unit, belief: Belief) -> bool:
    """Whether a civilian resting (asleep, fortified) would only be put to rest again if woken for its task now: it
    waits out the danger in its shelter (`act`). b737 s1 t457-460: seven Settlers asleep in their cities at war, their
    jobs a tile away under threat, woken every turn as astray and put to sleep again - 7-9 activations a turn,
    ~0.8 s each."""
    return task.voyage is None and belief.role(unit) in CIVILIANS \
        and unit.orders in (UnitOrders.SLEEPING, UnitOrders.FORTIFIED, UnitOrders.FORTIFYING) \
        and not _agent_goes_in(task, unit, belief) \
        and _flee(unit, belief) is None and _waits_out_danger(task, unit, belief)


def _agent_goes_in(task: Task, unit: Unit, belief: Belief, moves_left: int | None = None) -> bool:
    """An agent whose errand's city its moves (`moves_left`, else its whole moves) reach from where it rests (operations.agent_in_reach: roads and
    railroads counted): it acts on arrival and ends no turn in the open, so the danger about its shelter is no reason
    to keep it resting (h183r2s2a t428-431: a Diplomat asleep in Tarentum, Leptis Parva's revolt worth 15330 three
    road tiles off, "waits out the danger" four turns until the errand was dropped)."""
    if task.kind not in (TaskKind.SUBVERT, TaskKind.ESPIONAGE, TaskKind.LOOK) or task.target is None:
        return False
    stats = belief.stats(unit)
    moves = moves_left if moves_left is not None else stats.moves if stats is not None else 1
    return agent_in_reach(belief, unit.position, task.target, moves)


def _stage(task: Task, unit: Unit, belief: Belief, moves_left: int | None) -> Position | None:
    """H183 rev 5 (L41): where an agent on an errand to a player's city whose owner killed a stack of ours lately
    waits out the turns it cannot get in - a tile out of the sight of all of theirs we see, from which its whole moves
    reach the city (operations.unseen_stage) - or None: it walks to the city (rev 4 prices such a walk at nought
    where there is no stage; the AI's hunters found the agents out of sight all the same). Only on H183's arm
    (`belief.stack_hunters` is set there alone)."""
    if task.kind is not TaskKind.ESPIONAGE or task.target is None or not belief.stack_hunters:
        return None
    city = belief.foreign_city_at(task.target)
    if city is None or city.owner not in belief.stack_hunters or belief.ruler(city.owner) is not Opponent.PLAYER \
            or _agent_goes_in(task, unit, belief, moves_left):
        return None
    stats = belief.stats(unit)
    return unseen_stage(belief, task.target, stats.moves if stats is not None else 1, unit.position)


def rests_while_boxed(task: Task) -> bool:
    """Whether a unit resting on `task` is left resting while the zones of control box it in (boxed_in), its boxed
    turns counted without waking it: a worker's job, a settler's site, and a passenger's walk to its ferry's port -
    b131 s1's eight Horsemen, Archers and Elephants boxed in at (47,11) were woken for the walk to the port at (45,5)
    each turn t243-334 (~200 "astray on its ferry leg" wakings), to hold again."""
    return task.doing in (TaskKind.WORK, TaskKind.SETTLE) \
        or task.voyage is not None and task.voyage.leg is Leg.WALK


def boxed_in(task: Task, unit: Unit, belief: Belief) -> str | None:
    """Why a land unit's walk to its task's target is boxed in by the zones of control where it stands (the reason
    `act` fails it with, `Failed.boxed`), or None where it has a step to take or nothing to walk to: asked before a
    resting worker is woken for its task."""
    if task.where is None or task.where == unit.position or belief.role(unit) in (Role.SHIP, Role.AIR):
        return None
    going = _walk(unit, task.where, belief)
    return going.reason if isinstance(going, Failed) and going.boxed else None


def act(task: Task, unit: Unit, offered: Offered, belief: Belief, moves_left: int | None = None,
        fuel_left: int | None = None, labels: Collection[str] = (), home: Position | None = None) -> tuple[Action, ...]:
    """The actions to try, best first. `moves_left`: the unit's whole moves this turn, where known (a trireme
    crosses open water only with the moves to reach the far coast); `fuel_left`: an aircraft's moves aloft;
    `labels`: the Orders menu's lines as it writes them (a change of terrain is ordered by its whole label);
    `home`: where an expelled non-combat unit of ours lands, our capital - H132's night stop for an exploring agent
    (`night_stop`); None: no such stop."""
    role = belief.role(unit)
    if task.voyage is not None:                       # carried for its task: the ferry's leg is what it does now
        return _ferry(task.voyage, unit, offered, belief, moves_left)
    if role is Role.AIR:
        return _fly(task, unit, offered, belief, fuel_left)
    if role is Role.SHIP and task.kind is TaskKind.STATION and task.target is not None:
        # a carrier on its way to where its aircraft reach the enemy, and waiting there
        if unit.position == task.target:
            return tuple(Order(o) for o in (UnitAction.SLEEP, UnitAction.SKIP_TURN) if o in offered) \
                or (Order(UnitAction.SKIP_TURN),)
        return (_walk(unit, task.target, belief, moves_left), Order(UnitAction.SKIP_TURN))
    if role is Role.SHIP and task.kind is TaskKind.CONVOY and task.target is not None:
        # an escort sails to its ferry's ship and stands stacked with it - Skip Turn, not Sleep: it comes up by itself
        # each turn to follow the ship (bot.convoy_leg)
        if unit.position == task.target:
            return (Order(UnitAction.SKIP_TURN),)
        return (_walk(unit, task.target, belief, moves_left), Order(UnitAction.SKIP_TURN))
    if role in (Role.ATTACKER, Role.DEFENDER):
        attack = _attack(unit, belief, task.city if task.kind is TaskKind.ATTACK else task.target)
        # the first defender of a city and the escort of a force do not leave their post
        holds_post = task.kind in (TaskKind.GARRISON, TaskKind.PICKET) and unit.position == task.target \
            and (task.slot == 0 or task.kind is TaskKind.PICKET)
        if attack is not None and not holds_post \
                and task.kind is not TaskKind.ESCORT:
            return (attack,)
        if task.kind is TaskKind.ATTACK and task.city is not None and task.target is not None \
                and unit.position != task.target and role is Role.ATTACKER \
                and _in_zoc(belief, unit.position) and zoc_step(unit, task.target, belief) is None:
            # boxed in by the zone of control of the enemy's cities (seven Cannon landed between Antium and
            # Lugdunum, every neighbour beside one of them - replay2b237): the city in the way is attacked, as a
            # player would - taken, it opens the way and gives a base
            aim_city = belief.foreign_city_at(task.city)
            for beside in belief.world.map.adjacent(unit.position):
                blocker = belief.foreign_city_at(beside)
                # ... never the target itself: it is struck by the gathered force (execute_strike), not by each
                # attacker that comes up beside it - h9i t400-401 sent Artillery, Riflemen and Cannon one by one at
                # Delhi's 6.5 Mech. Inf. behind walls as "Delhi in the way", 7 lost, none won (h9c 5 the same way)
                if blocker is not None and aim_city is not None and blocker.owner == aim_city.owner \
                        and beside != task.city:
                    towards = belief.world.map.direction_towards(unit.position, beside)
                    if towards is not None:
                        return (Step(towards, f"{blocker.name} in the way"),) + _hold(offered)
    if role in CIVILIANS:
        flee = _flee(unit, belief)
        if flee is not None:
            return (flee,) + _hold(offered)
        if _waits_out_danger(task, unit, belief) and not _agent_goes_in(task, unit, belief, moves_left):
            return _hold(offered)

    if task.kind is TaskKind.SETTLE:
        assert task.target is not None
        if unit.position == task.target:
            if UnitAction.FOUND_CITY in offered:
                return (Order(UnitAction.FOUND_CITY),)
            return (Failed("the game does not offer Build New City here"),) + _hold(offered)
        return (_walk(unit, task.target, belief),) + _hold(offered)

    if task.kind is TaskKind.ESCORT and task.city is not None and belief.my_city_at(task.target or task.city) is None \
            and belief.distance(unit.position, task.city) <= approach.REACH:
        # round the city the escort goes to the attackers that stand without a defender, the most of them first
        guarded = {u.position for u in belief.world.units if u.id != unit.id and belief.role(u) is Role.DEFENDER}
        bare = Counter(u.position for u in belief.world.units if belief.role(u) is Role.ATTACKER
                       and belief.distance(u.position, task.city) == 1 and u.position not in guarded)
        if unit.position in bare or (belief.distance(unit.position, task.city) == 1 and not bare):
            return _hold(offered)
        if bare:
            best = max(bare, key=lambda p: (bare[p], -belief.distance(unit.position, p), p))
            return (_walk(unit, best, belief),) + _hold(offered)
    if task.kind in (TaskKind.GARRISON, TaskKind.ESCORT, TaskKind.PICKET, TaskKind.WATCH, TaskKind.INTERCEPT,
                     TaskKind.COVER):
        assert task.target is not None
        if unit.position == task.target:
            return _hold(offered)
        return (_walk(unit, task.target, belief),) + _hold(offered)

    if task.kind is TaskKind.EXPLORE and Ability.STAYS_NEAR_LAND in unit.kind.abilities:
        return (_explore_the_coast(unit, belief, moves_left),) + _hold(offered)

    if task.kind is TaskKind.EXPLORE:
        assert task.target is not None
        target = task.target
        # A ship's target is a sea-frontier tile; one no longer on the frontier (every neighbour known) counts as
        # reached, so the next goal is taken from where the ship stands. The goal picked on the target was not kept:
        # off the target the ship was walked back to it and the trail rule (bot._drive) stopped it there - one tile
        # out and back each turn (b1179 s1 #403 t405-406, a Transport crawling a tile a turn).
        cleared = role is Role.SHIP and all(belief.tile(n) is not None for n in belief.world.map.adjacent(target))
        if unit.position == target or cleared:
            if role is Role.SHIP:
                rest = [p for sea in belief.seas_at(unit.position) for p in belief.sea_frontier(sea)
                        if p != unit.position and p not in belief.foreign_occupied
                        and (Ability.STAYS_NEAR_LAND not in unit.kind.abilities or belief.is_coast(p))]
            else:
                here = belief.continent(unit.position)
                rest = [p for p in belief.frontier(here) if p != unit.position] if here is not None else []
            if not rest:
                return (Failed("nothing left to explore here"),) + _hold(offered)
            target = min(rest, key=lambda p: (belief.distance(unit.position, p), p))
            # a ship searching for an unseen people goes on to the next unknown worth its sail, not the nearest edge
            search = campaign.rival_search(belief) if task.leg == campaign.SEARCH_LEG and role is Role.SHIP else None
            if search is not None:
                target = campaign.search_target(belief, unit.position, rest, unit.kind.moves, search) or target
        if home is not None and role in (Role.DIPLOMAT, Role.EXPLORER):
            stop = night_stop(unit, target, belief, home, moves_left)
            if stop == unit.position:
                return (Order(UnitAction.SKIP_TURN),)
            if stop is not None:
                return (_walk(unit, stop, belief), Order(UnitAction.SKIP_TURN))
        return (_walk(unit, target, belief),) + _hold(offered)

    if task.kind is TaskKind.CONTACT:
        assert task.target is not None and task.city is not None
        if belief.distance(unit.position, task.city) <= 1:
            return _hold(offered)                        # beside their city: the game introduces us
        return (_walk(unit, task.target, belief, moves_left),) + _hold(offered)

    if task.kind in (TaskKind.DELIVER, TaskKind.SUBVERT):
        assert task.target is not None
        # the last step walks into the city, where the game asks what the caravan or agent came for (bot._deliver,
        # bot._subvert)
        if unit.position == task.target:
            # Already inside - brought there by a Go To whose question was answered Keep moving, or on its way
            # through: the game asks only a caravan that walks in. It steps out, to walk in again (b009: fourteen
            # Freight stood fortified in the city they were sent to).
            out = _step_out(unit, belief)
            return ((out,) if out is not None else ()) + _hold(offered)
        if belief.distance(unit.position, task.target) <= 1:
            return _hold(offered)
        return (_walk(unit, task.target, belief, stepwise=role is Role.DIPLOMAT),) + _hold(offered)

    if task.kind in (TaskKind.LOOK, TaskKind.ESPIONAGE):
        assert task.target is not None
        # The last step is not a step: walking into a foreign city is what the game asks the agent's errand about,
        # and the bot answers it (`_look`). Until the agent stands next to the city, this is a walk like any other.
        if belief.distance(unit.position, task.target) <= 1:
            return _hold(offered)
        stage = _stage(task, unit, belief, moves_left)
        if stage == unit.position:
            return _hold(offered)                        # H183 rev 5: out of the hunter's sight until it can go in
        return (_walk(unit, stage or task.target, belief, stepwise=True),) + _hold(offered)

    if task.kind is TaskKind.ATTACK:
        assert task.target is not None
        aim = task.aim
        # Near the city the force closes round it rather than on one tile: each attacker picks the tile it ends its
        # turn on (approach.py - an attack this turn, the steps, the ground and a fortress, the others of ours there,
        # the enemy next to it) and attacks from there - from every side
        # (a unit sent to wait in a shelter or spread - shelter.py, LM2 - goes there and holds: not the ring)
        ring = approach.stand(unit, aim, belief, moves_left) if aim is not None and task.leg != shelter.SHELTER_LEG \
            and belief.my_city_at(task.target) is None and belief.distance(unit.position, aim) <= approach.REACH else None
        if ring is not None and aim is not None and unit.position != ring \
                and not (task.assault and belief.distance(unit.position, aim) == 1):
            return (_walk(unit, ring, belief),) + _hold(offered)
        if (unit.position == task.target or unit.position == ring) and not (
                task.assault and aim is not None and belief.distance(unit.position, aim) == 1):
            # waiting on the rally point for the rest of the force: the enemy city's land is broken up meanwhile
            return _pillage(unit, offered, belief) + _hold(offered)
        if task.assault and aim is not None and belief.distance(unit.position, aim) == 1:
            stats = belief.stats(unit)
            healthy = stats is None or unit.damage <= stats.hit_points * 10 // 2
            d = belief.world.map.direction_towards(unit.position, aim)
            if healthy and d is not None:
                return (Step(d, "assault"),) + _hold(offered)
            return _hold(offered)                        # heal before attacking again
        if unit.position == task.target:
            return _hold(offered)
        return (_walk(unit, task.target, belief),) + _hold(offered)

    if task.kind is TaskKind.WORK:
        assert task.target is not None
        if unit.position == task.target:
            job = UnitAction.of(task.leg)                  # the leg is the menu's word, kept as it is written
            if job is not None and work_shown(task.leg, offered, labels):
                # (a change of terrain by its whole label: one of two such lines on a jungle)
                return (Order(job, task.leg) if job is UnitAction.CHANGE_TERRAIN else Order(job),)
            # said with what the menu does offer: 3,200 railroads and farmlands a week were refused on their tile,
            # and the line did not say why (a road or irrigation missing after all, the river without a bridge ...)
            orders = sorted(o.value for o in offered)
            # a change of terrain is offered by its whole label ("Change to Plains"): the action's word alone hides which
            changes = sorted(x for x in labels if UnitAction.CHANGE_TERRAIN.offered_as(x))
            if changes:
                orders = [o for o in orders if o != UnitAction.CHANGE_TERRAIN.value] + changes
            return (Failed(f"the game does not offer {task.leg!r} here (offered: {', '.join(orders) or 'nothing'})"),) + _hold(offered)
        return (_walk(unit, task.target, belief),) + _hold(offered)

    if task.kind is TaskKind.IMPROVE:
        # never the game's Automate Settler: an automated engineer on a blocked journey asked "Continue moving unit?"
        # for ever, whatever the answer, and the turn could not end (long run big, t425). A task from before waits.
        return _hold(offered)

    if task.kind is TaskKind.RETIRE:
        assert task.target is not None
        if unit.position != task.target:
            return (_walk(unit, task.target, belief),) + _hold(offered)
        # In the city at last: join its people if the game offers that, and otherwise be broken up for shields.
        # Either way the unit is gone and stops costing anything to keep.
        return tuple(Order(o) for o in (UnitAction.JOIN_CITY, UnitAction.DISBAND) if o in offered) + _hold(offered)

    # HOLD
    if role is Role.SHIP:
        # at sea a ship is not put to sleep: the game refuses it there ("That function cannot be performed here" -
        # h290b's two Triremes given up mid-voyage, six refusals each every turn for 40 turns)
        rests: tuple[UnitAction, ...] = (UnitAction.SLEEP, UnitAction.SKIP_TURN) if belief.my_city_at(unit.position) is not None \
            else (UnitAction.SKIP_TURN,)
        if task.target is not None and unit.position != task.target:
            # called into a port of ours from the sea (operations.PORT_HOLD)
            return (_walk(unit, task.target, belief), Order(UnitAction.SKIP_TURN))
        return tuple(Order(o) for o in rests if o in offered) or (Order(UnitAction.SKIP_TURN),)
    if task.target is not None and unit.position != task.target:
        # an idle fighter sent from the open to wait in a city of ours (operations.SHELTER_HOLD)
        return (_walk(unit, task.target, belief),) + _hold(offered)
    return _hold(offered)

