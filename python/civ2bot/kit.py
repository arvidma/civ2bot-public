"""Helpers many bots want and no bot has to use: memory of what the fog hides, a guess at the unexplored, routes.

The API's snapshots say what the player sees *now*. A bot that plans over many turns needs more than that, and the
first things it needs are the same whatever it plays for. They are kept here, apart from the API itself, because
each holds a modelling choice - how long a sighting is worth remembering, how much the explored map says about the
unexplored - that a bot may want to make differently. All of it is pure and works only on what the player has seen.

  remember_sightings()   foreign units remembered after they disappear into the fog
  TerrainModel           what an unexplored tile is likely to be: land or sea, and which terrain
  route()                the shortest way over tiles a caller allows, on the known map - or a unit's way by the
                         rules of one step, as the game's Go To would take it
"""
from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

from . import civilopedia
from .rulebook import Ability, Domain, UnitType
from .world import Position, Terrain, Treaty, Unit, World, WorldMap, distance

# --- the fog: foreign units remembered ------------------------------------------------------------------------------
MEMORY_TURNS = 8                     # a sighting older than this is forgotten


@dataclass(frozen=True)
class Sighting:
    """A foreign unit as it was last seen."""
    kind: UnitType
    owner: int
    position: Position
    veteran: bool
    seen_turn: int
    damage: int = 0                  # hit points lost when it was seen: the health bar the map draws on the unit
    fortified: bool = False          # dug in when it was seen (the entrenchment the map draws)
    stacked: bool = False            # more units under it when it was seen (the doubled shield)


def remember_sightings(previous: Iterable[Sighting], world: World, moves: Callable[[UnitType], int],
                       memory_turns: int = MEMORY_TURNS) -> tuple[Sighting, ...]:
    """What we see of foreign units now, and what we still remember of those we saw before.

    A remembered unit is forgotten when it is older than `memory_turns`, when a unit of the same owner and kind is
    seen again within the distance it could have covered since (`moves(kind)` per turn - it is taken to be the same
    unit), when something of ours stands next to where it was (we would see it), when the city it stood in has
    become ours, or when its tile now shows a lone foreign unit (one shield, not the doubled shield of a stack: the
    tile holds that unit and nothing under it - L83 t115, a Mech. Inf. seen at (20,24) on t114 stood "remembered"
    under a Howitzer drawn alone there). The fresh sightings come first; each carries the stack's shield as the map
    draws it now, never an earlier sighting's."""
    turn = world.clock.turn
    fresh = [Sighting(s.kind, s.owner, s.position, s.veteran, turn, s.damage, s.fortified, s.stacked)
             for s in world.sighted_units
             if s.owner != world.my_civ]
    alone = {f.position for f in fresh if not f.stacked}
    # tiles we see right now: next to our units and cities (the game reveals at least one tile around them)
    watched = {u.position for u in world.units} | {c.position for c in world.cities}
    width = world.map.wrap
    kept: list[Sighting] = []
    for old in previous:
        age = turn - old.seen_turn
        if age <= 0 or age > memory_turns:
            continue
        reach = max(1, moves(old.kind)) * age
        if any(f.owner == old.owner and f.kind == old.kind and distance(f.position, old.position, width) <= reach
               for f in fresh):
            continue
        if any(distance(w, old.position, width) <= 1 for w in watched):
            continue
        if any(c.position == old.position for c in world.cities):
            continue
        if old.position in alone:
            continue
        kept.append(old)
    return tuple(fresh + kept)


# --- the unexplored ---------------------------------------------------------------------------------------------------
RADIUS = 4                           # explored tiles within this many moves inform an unexplored tile
PRIOR_WEIGHT = 2.0                   # how many "tiles" the map-wide share counts as next to the neighbourhood
BANDS = 4                            # latitude bands from the equator to the poles
DEFAULT_LAND_SHARE = 0.35            # before anything is explored: a normal Civ2 land mass
#: land terrain before anything is explored (a rough Civ2 world)
DEFAULT_MIX: Mapping[Terrain, float] = {
    Terrain.GRASSLAND: 0.22, Terrain.PLAINS: 0.2, Terrain.FOREST: 0.12, Terrain.HILLS: 0.1, Terrain.DESERT: 0.08,
    Terrain.MOUNTAINS: 0.07, Terrain.TUNDRA: 0.06, Terrain.SWAMP: 0.05, Terrain.JUNGLE: 0.05, Terrain.GLACIER: 0.05,
}
MIX_PRIOR_WEIGHT = 8.0               # tiles' worth of weight the map-wide mix gets in a latitude band


def _band(y: int, height: int) -> int:
    """0 at the equator, BANDS - 1 at the poles."""
    half = max(1.0, (height - 1) / 2)
    return min(BANDS - 1, int(abs(y - half) / half * BANDS))


@dataclass(frozen=True)
class TerrainModel:
    """What an unexplored tile is likely to be, learnt from the explored map only.

      p_land(position)          the probability that it is land: the share of land among the explored tiles around
                                it, weighted by nearness and pulled towards the share on the whole explored map when
                                little is known nearby - so the unknown beyond an explored coastline counts as sea, and
                                the unknown inside a continent as land;
      terrain_given_land(y)     the terrain mix of land at that latitude, from the explored land in the same latitude
                                band (the map generator puts glacier and tundra near the poles), pulled towards the mix
                                on the whole explored map;
      expected(position, value) a tile's value on average over what it may be, for a value the caller defines.
    """
    map: WorldMap = field(repr=False)
    land_share: float
    mixes: tuple[Mapping[Terrain, float], ...]          # per latitude band, terrain → share of land
    _p_land: dict[Position, float] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def learn(cls, world_map: WorldMap) -> "TerrainModel":
        tiles = world_map.tiles.values()
        land = [t for t in tiles if t.terrain.is_land]
        n = len(tiles)
        share = (len(land) + PRIOR_WEIGHT * DEFAULT_LAND_SHARE) / (n + PRIOR_WEIGHT)
        overall = _mix([t.terrain for t in land], DEFAULT_MIX, MIX_PRIOR_WEIGHT)
        mixes = tuple(_mix([t.terrain for t in land if _band(t.position.y, world_map.height) == b], overall,
                           MIX_PRIOR_WEIGHT) for b in range(BANDS))
        return cls(world_map, share, mixes)

    def p_land(self, position: Position) -> float:
        """Probability that the tile is land (1 or 0 when it is explored)."""
        t = self.map.get(position)
        if t is not None:
            return 1.0 if t.terrain.is_land else 0.0
        cached = self._p_land.get(position)
        if cached is None:
            cached = self._p_land[position] = self._estimate(position)
        return cached

    def _estimate(self, position: Position) -> float:
        weight = land = 0.0
        width, height = self.map.wrap, self.map.height
        for dy in range(-2 * RADIUS, 2 * RADIUS + 1):
            y = position.y + dy
            if not 0 <= y < height:
                continue
            for dx in range(-2 * RADIUS, 2 * RADIUS + 1):
                if (dx + dy) % 2:
                    continue
                q = Position((position.x + dx) % width if width else position.x + dx, y)
                known = self.map.get(q)
                if known is None:
                    continue
                d = distance(position, q, width)
                if d == 0 or d > RADIUS:
                    continue
                w = 1.0 / d
                weight += w
                land += w if known.terrain.is_land else 0.0
        return (land + PRIOR_WEIGHT * self.land_share) / (weight + PRIOR_WEIGHT)

    def terrain_given_land(self, y: int) -> Mapping[Terrain, float]:
        return self.mixes[_band(y, self.map.height)]

    def expected(self, position: Position, value: Callable[[Terrain, bool], float]) -> float:
        """`value(terrain, river)` of the tile - as it is where explored, on average over what it may be where not
        (an unexplored tile is counted without a river)."""
        t = self.map.get(position)
        if t is not None:
            return value(t.terrain, t.river)
        p = self.p_land(position)
        on_land = sum(share * value(terrain, False) for terrain, share in self.terrain_given_land(position.y).items())
        return p * on_land + (1 - p) * value(Terrain.OCEAN, False)


def _mix(observed: list[Terrain], prior: Mapping[Terrain, float], prior_weight: float) -> dict[Terrain, float]:
    counts = {t: prior.get(t, 0.0) * prior_weight for t in Terrain if t.is_land}
    for t in observed:
        counts[t] = counts.get(t, 0.0) + 1
    total = sum(counts.values()) or 1.0
    return {t: c / total for t, c in counts.items()}


# --- routes -----------------------------------------------------------------------------------------------------------
def route(world_map: WorldMap, start: Position, goal: Callable[[Position], bool],
          passable: Callable[[Position], bool] | None = None, limit: int = 3000,
          step_ok: Callable[[Position, Position], bool] | None = None, *,
          unit: Unit | None = None, world: World | None = None) -> tuple[Position, ...] | None:
    """The shortest route from `start` to the nearest tile `goal` accepts, over tiles `passable` allows (the start
    need not be), looking at no more than `limit` tiles. The route leaves out the start and ends on the goal; None
    when no goal is in reach. `step_ok` (from, to) rules out single steps between passable tiles - a zone of control
    forbids a step, not a tile.

    Without `unit` every step counts the same: for a caller that picks its own way one step at a time.

    With `unit` (and `world`, our snapshot) the route is the one the game's Go To would take, by the rules of one
    step (civilopedia): the fewest moves (`step_cost` - railroads, roads, the terrain; Alpine Troops), the zones of
    control for a unit they hold (`zone_owners` of every power not ourselves nor allied, `zone_step_allowed`), a
    ship on water or into a port of ours (`sailable`, the unknown not water) and one that must stay near land
    (the Trireme) from coast to coast (`near_land`) - never onto a tile a foreign unit or city holds but the goal.
    `passable` and `step_ok`, where given, rule out more. Nothing clever: no risk, no preference."""
    if unit is None:
        if passable is None:
            raise ValueError("route: passable is needed without a unit")
        return _breadth_first(world_map, start, goal, passable, limit, step_ok)
    if world is None:
        raise ValueError("route: a unit's route needs the world")
    allowed, ok, cost = _unit_rules(world, unit, goal)
    return _cheapest(world.map, start, goal, lambda q: allowed(q) and (passable is None or passable(q)),
                     lambda a, b: ok(a, b) and (step_ok is None or step_ok(a, b)), cost, limit)


def _unit_rules(world: World, unit: Unit, goal: Callable[[Position], bool]) \
        -> tuple[Callable[[Position], bool], Callable[[Position, Position], bool], Callable[[Position, Position], float]]:
    """The tiles, steps and step costs the game's Go To allows `unit`: civilopedia's rules of one step."""
    m, kind = world.map, unit.kind
    allied = {p.civ for p in world.powers if Treaty.ALLIANCE in p.treaties}
    foreign = {s.position for s in world.sighted_units if s.owner != world.my_civ} \
        | {c.position for c in world.known_cities if c.owner != world.my_civ}
    own_cities = {c.position for c in world.cities}
    cities = own_cities | {c.position for c in world.known_cities}

    def free(q: Position) -> bool:
        return q not in foreign or goal(q)

    if kind.domain is Domain.GROUND:
        zones: frozenset[Position] = frozenset()
        if civilopedia.heeds_zones(kind):
            zones = frozenset(civilopedia.zone_owners(m, world.sighted_units, world.known_cities,
                                                      lambda o: o != world.my_civ and o not in allied))
        held = {u.position for u in world.units}
        alpine = Ability.ALPINE in kind.abilities

        def on_land(q: Position) -> bool:
            t = m.get(q)
            return t is not None and t.terrain.is_land and free(q)
        return (on_land, lambda a, b: civilopedia.zone_step_allowed(a, b, zones, cities, held),
                lambda a, b: civilopedia.step_cost(m, a, b, cities, alpine))
    if kind.domain is Domain.SEA:
        coast = civilopedia.beside_land(m) if Ability.STAYS_NEAR_LAND in kind.abilities else None

        def afloat(q: Position) -> bool:
            return civilopedia.sailable(m, q, own_cities, unknown_is_water=False) and free(q) \
                and (coast is None or civilopedia.near_land(q, coast, own_cities))
        return afloat, lambda a, b: True, lambda a, b: 1.0
    return free, lambda a, b: True, lambda a, b: 1.0           # aloft: any tile (the fuel is the caller's)


def _breadth_first(world_map: WorldMap, start: Position, goal: Callable[[Position], bool],
                   passable: Callable[[Position], bool], limit: int,
                   step_ok: Callable[[Position, Position], bool] | None) -> tuple[Position, ...] | None:
    came: dict[Position, Position] = {start: start}
    queue = deque([start])
    found: Position | None = None
    while queue and len(came) < limit:
        here = queue.popleft()
        if here != start and goal(here):
            found = here
            break
        for n in world_map.adjacent(here):
            if n not in came and passable(n) and (step_ok is None or step_ok(here, n)):
                came[n] = here
                queue.append(n)
    return _path(came, start, found)


def _cheapest(world_map: WorldMap, start: Position, goal: Callable[[Position], bool],
              passable: Callable[[Position], bool], step_ok: Callable[[Position, Position], bool],
              cost: Callable[[Position, Position], float], limit: int) -> tuple[Position, ...] | None:
    """Dijkstra over the step costs; among equal costs the tile found first."""
    best: dict[Position, float] = {start: 0.0}
    came: dict[Position, Position] = {start: start}
    heap: list[tuple[float, int, Position]] = [(0.0, 0, start)]
    done: set[Position] = set()
    seq = 0
    while heap and len(done) < limit:
        d, _, here = heapq.heappop(heap)
        if here in done:
            continue
        done.add(here)
        if here != start and goal(here):
            return _path(came, start, here)
        for n in world_map.adjacent(here):
            if n in done or not passable(n) or not step_ok(here, n):
                continue
            c = cost(here, n)
            if c == float("inf"):
                continue
            if d + c < best.get(n, float("inf")):
                best[n], came[n] = d + c, here
                seq += 1
                heapq.heappush(heap, (d + c, seq, n))
    return None


def _path(came: dict[Position, Position], start: Position, found: Position | None) -> tuple[Position, ...] | None:
    if found is None:
        return None
    path = [found]
    while came[path[-1]] != start:
        path.append(came[path[-1]])
    return tuple(reversed(path))
