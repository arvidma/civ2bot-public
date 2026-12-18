"""The land-improvement plan: which tiles to irrigate, mine or give a road, for the realm as a whole.

A tile is worth improving when a city will work it. The plan hands the tiles of the cities' radii out best first -
ranked by what they give once improved -
each to a city with room for it - a city works its size plus a little growth, at most settlement.WORKED_TILES - and
values each improvement on those tiles as

    what it adds per turn (under the weights, under the government planned for) × the turns it is worked, discounted,

from the moment it is done. A settler takes the job with the best value per turn of work (the walk counts too);
the allocator assigns the jobs (operations.py) with the same inertia as every other task.

Only what the player knows is used: the explored map (terrain, river, improvements already there) and the
Civilopedia's terrain table (knowledge.py).
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Sequence

from civ2bot import civilopedia
from civ2bot.units import UnitAction, changed_to, terrain_change as terrain_change
from civ2bot.civilopedia import (IRRIGATION_BONUS, IRRIGATION_TURNS, MINE_BONUS, MINE_TURNS, ROAD_TRADE, Yield, railroad_turns,
                            road_turns)
from civ2bot.world import Direction, Government, Improvement, MapTile, Position, Terrain, Unit, UnitOrders
from .belief import Belief
from .defence import REINFORCE
from .knowledge import best_developed
from .settlement import WORKED_TILES
from .value import Weights, annuity

GROWTH = 2                            # tiles beyond its size a city is expected to work over the horizon
HORIZON = 40                          # turns what a job adds is counted for. Program F1 (pass 604): 60 (a city's works'
                                      # broker.HORIZON) raised the next worker's forecast from ~280 to 294-346 against
                                      # ~180 kept and asked the cap of 12 more workers at t405 (h607a/b), the pass 587
                                      # workforce bloat (45-55 workers, 30-40 shields a turn given up): kept at 40
RAILROAD, CLEAN = UnitAction.BUILD_RAILROAD.value, UnitAction.CLEAN_POLLUTION.value
FARMLAND, TRANSFORM = UnitAction.BUILD_FARMLAND.value, UnitAction.TRANSFORM.value
FORTRESS = UnitAction.BUILD_FORTRESS.value
AIRBASE = UnitAction.BUILD_AIRBASE.value
AIRBASE_TURNS = 3                     # settler-turns of work (Civilopedia: Radio)
FORTRESS_TURNS = 3                    # settler-turns of work (Civilopedia: Construction)
FORTRESS_SHARE = 0.5                  # of a guard post's worth, what a fortress under it adds: the guard's defence
                                      # doubled, and a stack beaten there no longer dies whole
FARMLAND_TURNS = 5                    # settler-turns, as irrigation on the plains
#: Civilopedia → Terrain: what an engineer's Transform makes of a terrain (standard rules), and about how long it
#: takes; the irrigation, mine and farmland on the tile go with the old terrain, the road stays
TRANSFORMS: dict[Terrain, Terrain] = {
    Terrain.DESERT: Terrain.PLAINS, Terrain.PLAINS: Terrain.GRASSLAND, Terrain.GRASSLAND: Terrain.HILLS,
    Terrain.FOREST: Terrain.GRASSLAND, Terrain.HILLS: Terrain.PLAINS, Terrain.MOUNTAINS: Terrain.HILLS, Terrain.TUNDRA: Terrain.DESERT,
    Terrain.GLACIER: Terrain.TUNDRA, Terrain.SWAMP: Terrain.PLAINS, Terrain.JUNGLE: Terrain.PLAINS}
TRANSFORM_TURNS = 20
# Program F1 (b1113): a transform is valued with the work that follows it on the new terrain - Grassland made Hills
# is 1/0/0 until it is mined (1/3/0, RULES.TXT), so priced on its own it never paid; with its mine it is the land's
# one way to more shields where the hills are mined already (b1113 s1: 11-12 of its 15 hills or mountains mined).
POLLUTION_WORTH = 8.0                 # a polluted tile's share in global warming, per turn, beyond what it loses itself
CLEAN_TURNS = 3
IRRIGATE, MINE, ROAD = UnitAction.IRRIGATE.value, UnitAction.MINE.value, UnitAction.BUILD_ROAD.value   # as the
                                                                             # menu writes them: kept in the memory

#: the works that remake the tile's land - its terrain, or the irrigation, farmland or mine on it - and so undo one
#: another: a tile takes one of them at a time (`reshapes`). Several workers may share that one (the game's joint
#: work); a road, a railroad, a fortress, an airbase or a clean-up goes beside it. (b099 s1 t341: five settlers on
#: one tile took Change to Forest, Build Irrigation and Build Road, and an Engineer was sent to Transform it the
#: next turn; the forest made, the next "Change to Forest" was refused.)
RESHAPING = frozenset({UnitAction.IRRIGATE, UnitAction.MINE, UnitAction.BUILD_FARMLAND, UnitAction.TRANSFORM,
                       UnitAction.CHANGE_TERRAIN})
#: ... and the letters on a unit's shield that show one of them under way on its tile (the Irrigate key, the Mine
#: key, Transform): what the map shows of a work in progress
RESHAPING_SHOWN = frozenset({UnitOrders.IRRIGATING, UnitOrders.MINING, UnitOrders.TRANSFORMING})


def reshapes(order: str) -> bool:
    """Whether a job's order (the menu's line) remakes the tile's land (RESHAPING)."""
    return UnitAction.of(order) in RESHAPING


class Reshaping:
    """The one remaking of the land (RESHAPING) each tile has in a turn's assignment of the workers: a job that
    remakes a tile is taken only where none other is under way or taken already. None for a tile where the map shows
    one under way that the plan does not know (a unit it does not move, at work by the Irrigate or Mine key or
    Transform): no other is given there."""

    def __init__(self, orders: "Mapping[Position, str | None] | None" = None) -> None:
        self._orders: dict[Position, str | None] = dict(orders or {})

    def admits(self, p: Position, order: str) -> bool:
        """Whether `order` may be taken on tile `p`: it does not remake the land, or it is the remaking there."""
        if not reshapes(order) or p not in self._orders:
            return True
        return self._orders[p] == order

    def take(self, p: Position, order: str) -> None:
        """`order` taken on tile `p`: the tile's remaking, if it is one and the tile had none."""
        if reshapes(order):
            self._orders.setdefault(p, order)


def reshaping_under_way(crews: "Iterable[tuple[Position, str]]", others: "Iterable[Unit]") -> Reshaping:
    """The tiles' remakings under way as a turn's assignment starts: the jobs of the workers kept at their work
    (`crews`: tile and order), and the tiles where a unit the plan does not move shows one by the letter on its
    shield (RESHAPING_SHOWN) - which of them the letter does not tell, so the tile takes no other."""
    orders: dict[Position, str | None] = {}
    for p, order in crews:
        if reshapes(order):
            orders.setdefault(p, order)
    for u in others:
        if u.orders in RESHAPING_SHOWN and u.position not in orders:
            orders[u.position] = None
    return Reshaping(orders)


LINK_REACH = 6                        # own cities this many tiles apart are linked by road (railroad once known)
LINK_WORTH = 6.0                      # a link bringing a neighbour's whole garrison to the door, per turn, both ways
LINK_AT_WAR = 2.0                     # ... this much more while a war is on

MAX_CREW = 3                          # settlers that may share one job
FOOD_URGENCY = 3.0                    # food for a starving city (its store fell since the last turn) counts this much more
TRADE_URGENCY = 2.0                   # trade counts this much more while the treasury runs short
CAPPED_FOOD = 0.25                    # the share of its weight a food counts on the tiles of a city that cannot grow
                                      # (jobs `capped`): its box throws the surplus away until an Aqueduct or Sewer
                                      # comes (a doubted constant: the work outlasts the cap, which a build may lift)
POST_MEMORY = 20                      # turns over which a guard post's presence is counted (post_presence)
# The b1113 program (F1, the main session's decision under the user's delegation, 2026-11-27): a job on a city's tile
# is discounted at that city's own chance of being kept (`city_land_discount`), not the posture's rate - under DEFEND
# (0.9) a 30-turn transform and its mine kept 0.9^30 = 4 % of its worth in interior cities no enemy could reach, and
# 15-39 workers for 66-72 cities left 230-240 jobs open. H33/H50/H74 raised the land's discount realm-wide (and sized
# the workforce at it) and were reverted for fewer cities founded and citizens lost to workers; here the workforce's
# keep stays on the posture's scale and a threatened city's jobs stay as steep as the posture.
LAND_SAFE = 0.985                     # a job's discount in a city with no evidence of a threat (a doubted constant)
LAND_RISK_TURNS = 5.0                 # the turns over which a city's risk of loss on the evidence (Standing.risk_seen)
                                      # is read as a chance a turn: risk 0.4 (broker.UNDER_ATTACK) → 0.89, 0.1 → 0.964


def city_land_discount(posture: float, risk: float) -> float:
    """The discount a job on the city's tiles is reckoned at (F1): LAND_SAFE by the chance a turn the city is kept
    (its risk of loss on the evidence spread over LAND_RISK_TURNS), never steeper than the posture's own."""
    kept = max(0.0, 1.0 - min(1.0, max(0.0, risk))) ** (1.0 / LAND_RISK_TURNS)
    return float(max(posture, LAND_SAFE * kept))


def post_presence(history: "Sequence[frozenset[Position]]", p: Position) -> float:
    """The share of the last POST_MEMORY turns `p` stood a guard post (H33): a fortress serves a post for as long as
    the threat holds it there, and the posts come and go with the threat map's three turns."""
    return sum(1 for posts in list(history)[-POST_MEMORY:] if p in posts) / POST_MEMORY


def fortress_worths(posts: "Iterable[tuple[Position, float]]", history: "Sequence[frozenset[Position]]") -> dict[Position, float]:
    """What a fortress under each guard post is worth a turn before FORTRESS_SHARE (`jobs` `fortresses`): the post's
    worth for the share of the last POST_MEMORY turns it has stood (post_presence). A fortress lasts, but serves only
    while a guard holds the post; half the posts of b1113 h604-h605 stood 1-3 turns, and at the post's whole worth
    their fortresses read 100-340 against a road's ~166, taking 15-20 of ~70 job assignments in ten turns."""
    return {p: worth * post_presence(history, p) for p, worth in posts}


@dataclass(frozen=True)
class Job:
    position: Position
    order: str                        # IRRIGATE, MINE or ROAD
    value: float                      # present value with one settler, shield equivalents
    turns: int                        # settler-turns of work
    gain: float = 0.0                 # what it adds per turn once done, under the weights (and the urgency)
    discount: float = 0.95
    left: float = 1e9                 # turns the game has left
    horizon: float = HORIZON          # turns what it adds is counted for
    city: Position | None = None      # the city whose tile it is (None: a link, a fortress or an airbase no city works)
    shields: int = 0                  # the shields it adds that city a turn once done (a mine, a railroad, a transform)

    def crew_value(self, crew: int) -> float:
        """Present value when `crew` settlers share the work: several settlers on one job finish it sooner."""
        return annuity(self.gain, self.discount, start_in=self.turns / max(1, crew), horizon=self.horizon, left=self.left)

    def marginal(self, crew: int) -> float:
        """What the crew-th settler adds (1 = the first)."""
        return self.crew_value(crew) - (self.crew_value(crew - 1) if crew > 1 else 0.0)


FORECAST_TURNS = 30                   # how far ahead the workers' work is forecast when another is weighed
MAX_EXTRA_WORKERS = 12                # ... and how many more are weighed at most (the gains fall long before)


@dataclass(frozen=True)
class Worker:
    """A worker as the forecast sees it: how fast it works (an engineer does two settler-turns a turn) and walks."""
    rate: float = 1.0
    moves: int = 1


def _schedule(jobs: "tuple[Job, ...]", workers: "tuple[Worker, ...]", walk: "Mapping[Position, int]",
              horizon: float) -> "list[tuple[Job, float, float]]":
    """The jobs `workers` get done within `horizon` turns: each with the turn it is done on and the share of its work
    done within the horizon - best first, by what they add per turn of work and walk, the crew taking them in that
    order as a pool. A job starts once the crew has worked off the jobs before it - their time over the crew's
    number, less the k - 1 other workers' jobs still half to do when it is taken up (each half of the mean time of
    the jobs taken so far and this one; one worker takes the jobs in turn exactly) - and takes its own walk and work
    at the crew's mean pace. A job that starts within the horizon and ends beyond it counts the share of its work
    done by then.

    A pool, not a lane per worker: the lanes (each job to the worker free soonest, a job that would not end within
    the horizon left out) made the worth of one more worker - the difference of two such schedules - jump by a
    quarter to a half from a turn's small changes in the jobs' gains, and rise and fall with the crew's size, so the
    worker need flipped from plan to plan (12 times in 956 plans, pass 13 of round 3; 84 times in 6632 plans of
    21 seats, with 1641 turn pairs of steady inputs moving the next worker's gross by more than 12 % in a quarter
    of them, pass 23 of round 3). The pool's worth moves with its inputs, and falls as the crew grows."""
    if not workers:
        return []
    k = len(workers)
    rate = max(0.1, sum(w.rate for w in workers) / k)
    moves = max(1.0, sum(w.moves for w in workers) / k)
    order = sorted(jobs, key=lambda j: (-j.gain / (j.turns + walk.get(j.position, 0)), j.position, j.order))
    times = [walk.get(j.position, 0) / moves + j.turns / rate for j in order]
    out: list[tuple[Job, float, float]] = []
    queued = 0.0
    for i, (job, t) in enumerate(zip(order, times)):
        # (the other k - 1 workers are each half through a job like those taken so far and this one, on average)
        start = (queued - (k - 1) * (queued + t) / (i + 1) / 2) / k
        if start >= horizon:
            break
        done = max(0.0, start + t)
        queued += t
        out.append((job, done, 1.0 if done <= horizon or t <= 0 else (horizon - start) / t))
    return out


def forecast_value(jobs: "tuple[Job, ...]", workers: "tuple[Worker, ...]", walk: "Mapping[Position, int]",
                   horizon: int = FORECAST_TURNS) -> float:
    """What `workers` get done of `jobs` within `horizon` turns, in present value: each job worth what it adds from the
    turn it is done on (for the job's horizon, as `Job.value` counts it), times the share of it done within the
    horizon, in the order `_schedule` takes them. `walk` is each job's tile's distance from the nearest city, in
    tiles (a worker comes from a city, or from the job before, about as far)."""
    return sum(share * annuity(job.gain, job.discount, start_in=done, horizon=job.horizon, left=job.left)
               for job, done, share in _schedule(jobs, workers, walk, horizon))


def job_walks(belief: Belief, jobs: "Iterable[Job]") -> dict[Position, int]:
    """Each job's tile's distance from the nearest city of ours on its landmass (the forecast's `walk`)."""
    return {j.position: min((belief.distance(j.position, c.position) for c in belief.world.cities
                             if belief.continent(c.position) == belief.continent(j.position)), default=0)
            for j in jobs}


def shields_to_come(jobs: "tuple[Job, ...]", crew: "tuple[Worker, ...]", walk: "Mapping[Position, int]",
                    span: float, horizon: int = FORECAST_TURNS) -> dict[Position, float]:
    """The shields a turn the land plan adds each city on average over the `span` turns a work is valued for (H50):
    the shields of the jobs on its tiles the crew gets done within the forecast's horizon (`_schedule`), each from
    the turn it is done on - the city's industry as the workers will have made it, where a Factory multiplies it."""
    out: dict[Position, float] = {}
    for job, done, share in _schedule(jobs, crew, walk, horizon):
        if job.city is None or job.shields <= 0 or done >= span:
            continue
        out[job.city] = out.get(job.city, 0.0) + share * job.shields * (span - done) / span
    return out


def worker_gains(jobs: "tuple[Job, ...]", workers: "tuple[Worker, ...]", new: Worker, walk: "Mapping[Position, int]",
                 cost: float, horizon: int = FORECAST_TURNS, limit: int = MAX_EXTRA_WORKERS) -> tuple[float, ...]:
    """What each further worker is worth, the first further one first: the forecast's value with it less the value
    without it - the jobs it gets done sooner, and those nobody would get to within the horizon - less `cost`, what
    keeping it costs over the horizon (its upkeep, the food it eats, the citizen it takes). Only the ones that pay;
    the gains fall as the workers grow many and the jobs few."""
    out: list[float] = []
    crew = tuple(workers)
    before = forecast_value(jobs, crew, walk, horizon)
    for _ in range(limit):
        crew = crew + (new,)
        after = forecast_value(jobs, crew, walk, horizon)
        gain = after - before - cost
        if gain <= 0:
            break
        out.append(gain)
        before = after
    return tuple(out)


def _govern(y: Yield, government: Government | None) -> Yield:
    """Despotism takes one from any yield above two."""
    return civilopedia.govern(y, government)


def tile_yield(t: MapTile) -> Yield:
    """The tile's yield with the improvements it has (no special resources: the map does not tell them)."""
    return civilopedia.tile_yield(t.terrain, t.river, t.improvements, special=t.special)


#: the map grid's own neighbours (the screen's diagonals): irrigation takes its water only from these
WATER_SIDES = (Direction.NE, Direction.SE, Direction.SW, Direction.NW)


def _water_nearby(belief: Belief, t: MapTile) -> bool:
    """Irrigation needs water on one of the tile's four sides: a river, the ocean, or irrigated land (farmland is
    irrigated land: the map holds it as farmland alone)."""
    if t.river:
        return True
    for d in WATER_SIDES:
        m = belief.tile(t.position.step(d, belief.wrap))
        if m is not None and (m.terrain is Terrain.OCEAN or m.river
                              or m.improvements & {Improvement.IRRIGATION, Improvement.FARMLAND}):
            return True
    return False


@dataclass(frozen=True)
class Means:
    """The advances that open work beyond irrigation, mines and roads (each is what the game asks for before its
    Orders menu offers the job)."""
    bridges: bool = False                 # Bridge Building: a road on a river tile
    railroad: bool = False                # Railroad: a railroad on a road
    farmland: bool = False                # Refrigeration: farmland on irrigated land
    transform: bool = False               # Explosives: engineers remake the terrain
    fortress: bool = False                # Construction
    airbase: bool = False                 # Radio


#: what the Orders menu still offers on a city's own tile (measured: Join City, Set Home City, Transform to - no road,
#: irrigation, mine or fortress: the city has them of itself)
ON_A_CITY = frozenset({TRANSFORM, CLEAN})


def workable(belief: Belief, p: Position, order: str, means: Means, engineer: bool = True) -> bool:
    """Whether the game offers the job on tile `p` as we know the tile: its terrain, what is built on it already,
    a city on it, water beside it, the advances known and the worker's kind. The plan takes up no other job, and a
    worker arriving at a tile that has moved on since (a crew mate finished the job a moment ago, a city was founded
    there) is given another one without asking the game."""
    t = belief.tile(p)
    if t is None or not t.terrain.is_land:
        return False
    if p in belief.all_cities and order not in ON_A_CITY:
        return False
    has = t.improvements
    river_ok = means.bridges or not t.river
    if order == IRRIGATE:
        return bool(IRRIGATION_BONUS.get(t.terrain)) and not has & {Improvement.IRRIGATION, Improvement.FARMLAND,
                                                                     Improvement.MINING} and _water_nearby(belief, t)
    if order == MINE:
        return bool(MINE_BONUS.get(t.terrain)) and not has & {Improvement.MINING, Improvement.IRRIGATION}
    if order == ROAD:
        return river_ok and not has & {Improvement.ROAD, Improvement.RAILROAD}
    if order == RAILROAD:
        return means.railroad and river_ok and Improvement.ROAD in has and Improvement.RAILROAD not in has
    if order == FARMLAND:
        return means.farmland and Improvement.IRRIGATION in has and Improvement.FARMLAND not in has
    if order == TRANSFORM:
        return means.transform and engineer and t.terrain in TRANSFORMS
    if order == FORTRESS:
        return means.fortress and Improvement.FORTRESS not in has
    if order == AIRBASE:
        return means.airbase and Improvement.AIRBASE not in has
    if order == CLEAN:
        return Improvement.POLLUTION in has
    if (into := changed_to(order)) is not None:
        return any(made is into for made, _ in civilopedia.terrain_changes(t.terrain))
    return False


def changed(belief: Belief, p: Position, t: MapTile, into: Terrain, turns: int) -> list[tuple[Yield, int]]:
    """What the Irrigate or Mine key's change of terrain ("Change to Forest", civilopedia.terrain_changes) makes of
    the tile, as it stands and with the irrigation or mine the new terrain takes after it, each with the settler-turns
    of the whole: the road and railroad stay, the irrigation, mine and farmland go. The map draws a grassland's
    shield by a pattern of its own (civilopedia.special_resource): a tile made grassland has it where the pattern
    says, one made something else from grassland is taken to have no special (the map's resource seed is not kept
    with the tile), and between the other terrains the special stays where the map drew it."""
    kept = t.improvements & {Improvement.ROAD, Improvement.RAILROAD}
    if into is Terrain.GRASSLAND:
        special = civilopedia.special_resource(p.x, p.y, Terrain.GRASSLAND, False, 0)
    else:
        special = 0 if t.terrain is Terrain.GRASSLAND else t.special
    out = [(civilopedia.tile_yield(into, t.river, kept, special=special), turns)]
    if MINE_BONUS.get(into):
        out.append((civilopedia.tile_yield(into, t.river, kept | {Improvement.MINING}, special=special),
                    turns + MINE_TURNS[into]))
    if IRRIGATION_BONUS.get(into) and _water_nearby(belief, t):
        out.append((civilopedia.tile_yield(into, t.river, kept | {Improvement.IRRIGATION}, special=special),
                    turns + IRRIGATION_TURNS[into]))
    return out


def transformed(belief: Belief, t: MapTile) -> list[tuple[Yield, int]]:
    """What an engineer's Transform makes of the tile (TRANSFORMS), as it stands and with the mine or irrigation the
    new terrain takes after it, each with the settler-turns of the whole: the road and railroad stay, the irrigation,
    mine and farmland go with the old terrain (Civilopedia)."""
    into = TRANSFORMS[t.terrain]
    kept = t.improvements & {Improvement.ROAD, Improvement.RAILROAD}
    out = [(civilopedia.tile_yield(into, t.river, kept, special=t.special), TRANSFORM_TURNS)]
    if MINE_BONUS.get(into):
        out.append((civilopedia.tile_yield(into, t.river, kept | {Improvement.MINING}, special=t.special),
                    TRANSFORM_TURNS + MINE_TURNS[into]))
    if IRRIGATION_BONUS.get(into) and _water_nearby(belief, t):
        out.append((civilopedia.tile_yield(into, t.river, kept | {Improvement.IRRIGATION}, special=t.special),
                    TRANSFORM_TURNS + IRRIGATION_TURNS[into]))
    return out


def worked_tiles(belief: Belief, weights: Weights, government: Government | None) -> dict[Position, Position]:
    """The tiles our cities will work over the horizon → the city (its tile) working each."""
    cities = belief.world.cities
    room = {c.position: min(WORKED_TILES, c.size + GROWTH) for c in cities}
    centres = {c.position for c in cities} | {k.position for k in belief.world.known_cities}
    claims: list[tuple[float, Position, Position]] = []
    for c in cities:
        for p in belief.world.map.city_radius(c.position):
            t = belief.tile(p)
            if t is not None and p not in centres:          # ranked by what the tile gives once improved
                claims.append((weights.tile(best_developed(t.terrain, t.river, weights, government)), p, c.position))
    claims.sort(key=lambda x: (-x[0], x[1], x[2]))
    out: dict[Position, Position] = {}
    for _, p, city in claims:
        if p not in out and room[city] > 0:
            out[p] = city
            room[city] -= 1
    return out


def jobs(belief: Belief, weights: Weights, government: Government | None, excluded: frozenset[tuple[Position, str]] = frozenset(),
         starving: frozenset[Position] = frozenset(), gold_short: bool = False, bridges: bool = False,
         railroad: bool = False, farmland: bool = False, transform: bool = False,
         fortresses: Mapping[Position, float] | None = None,
         airbases: Mapping[Position, float] | None = None,
         city_discount: Mapping[Position, float] | None = None,
         supermarkets: frozenset[Position] | None = None,
         food_surplus: Mapping[Position, int] | None = None,
         capped: frozenset[Position] = frozenset()) -> tuple[Job, ...]:
    """Every improvement worth making on a tile a city will work, best value first. Food on a starving city's tiles
    and trade while gold runs short count more (the urgency factors). `bridges`: Bridge Building is known - without
    it the game offers no road on a river tile. `railroad`: the advance is known, and a road can be made a railroad.
    `farmland`: Refrigeration is known - irrigated land becomes farmland, half its food again with a Supermarket.
    `transform`: engineers can remake the terrain (TRANSFORMS), valued with its best follow-up (`transformed`). `fortresses`: the guard posts (defence.posts) and what each is worth a turn - with
    Construction known, a fortress under the guard is a job there (FORTRESS_SHARE of the post's worth, which the caller
    counts for the share of the last POST_MEMORY turns the post has stood, post_presence: half the posts stand 1-3
    turns, b1113 h604-h605, and a fortress counted for the job's horizon at the post's worth read 100-340). `airbases`:
    where an airbase would carry our bombers to a campaign's target (air.airbase_site), and what that is worth a turn.
    Pollution is cleaned up anywhere in our cities' radius: it halves a tile and warms the world.
    `city_discount` (F1): the discount of the jobs on each city's tiles (city_land_discount), where longer than the
    land's own; the fortresses, airbases and links no city works stay at the land's.
    `supermarkets` (program F1, pass 587): the cities with a Supermarket - farmland gives its half again only there
    (Civilopedia), so it is a job only on their tiles; None: on every city's (the farmland reckoned as if each had one,
    56 farmland jobs open in h588b t430 beside the transforms, and the next worker read 401 over 30 turns).
    The Irrigate and Mine keys' changes of terrain ("Change to Forest", `changed`) are jobs like the others, valued by
    the same reckoning: the shields a forest adds against the food it takes, at the city's own weight of food - little
    where the city cannot grow, much where it is small or starving. `food_surplus` (program F1): each city's food
    surplus as its window last showed it - the changes that take food are jobs while the city's surplus covers their
    loss, spent tile by tile in the order the tiles are claimed: one beyond it would starve the city.
    `capped` (program F1, pass 602): the cities that cannot grow (bot.capped_cities: at an Aqueduct's or Sewer's size
    with none built) - food on their tiles counts CAPPED_FOOD of its weight, gained or lost: their surplus is thrown
    away. At the full weight a forest's +2 shields against its -1 food on such a city's grassland read 59-73 against a
    road's 166-267 (h604a-d t404-410: 125-143 "Change to Forest" jobs open, 1-2 taken and given up for roads), though
    0.71 shields a citizen and 61-78 food a turn wasted in 10-11 capped cities were the realm's (pass 600).

    (The game's own Automate Settler is never used - it went astray and could not be stopped - so these are all the
    work the settlers and engineers are given.)"""
    out: list[Job] = []
    discount = weights.discount
    horizon = HORIZON

    def food_weight(city: Position) -> float:
        return weights.food * CAPPED_FOOD if city in capped else weights.food

    worked = worked_tiles(belief, weights, government)
    # what of each city's food surplus is left to the changes of terrain that take food (food_surplus): spent tile by
    # tile in the order the tiles are claimed, so the same tiles keep their job from turn to turn
    spare: dict[Position, int] = {c: max(0, f) for c, f in (food_surplus or {}).items()}
    polluted = {p: c.position for c in belief.world.cities for p in belief.world.map.city_radius(c.position)
                if (m := belief.tile(p)) is not None and Improvement.POLLUTION in m.improvements and p not in worked}
    linked = links(belief, bridges, railroad)
    for p, city in list(worked.items()) + list(polluted.items()):
        t = belief.tile(p)
        if t is None or not t.terrain.is_land:
            continue
        base = tile_yield(t)                          # the improvement adds to this; the government's effect after
        now = _govern(base, government)
        options: list[tuple[str, Yield, int]] = []
        has = t.improvements
        if IRRIGATION_BONUS.get(t.terrain) and Improvement.IRRIGATION not in has and Improvement.FARMLAND not in has \
                and Improvement.MINING not in has and _water_nearby(belief, t):
            options.append((IRRIGATE, Yield(base.food + IRRIGATION_BONUS[t.terrain], base.shields, base.trade),
                            IRRIGATION_TURNS[t.terrain]))
        if MINE_BONUS.get(t.terrain) and Improvement.MINING not in has and Improvement.IRRIGATION not in has:
            options.append((MINE, Yield(base.food, base.shields + MINE_BONUS[t.terrain], base.trade), MINE_TURNS[t.terrain]))
        if belief.joins_foreign(p):
            pass                                      # no road where it opens our network to a foreign one
        elif t.terrain in ROAD_TRADE and Improvement.ROAD not in has and Improvement.RAILROAD not in has \
                and (bridges or not t.river):
            options.append((ROAD, Yield(base.food, base.shields, base.trade + 1), road_turns(t.terrain)))
        if railroad and Improvement.ROAD in has and Improvement.RAILROAD not in has and (bridges or not t.river) \
                and not belief.joins_foreign(p):
            options.append((RAILROAD, Yield(base.food, base.shields + base.shields // 2, base.trade),
                            railroad_turns(t.terrain)))
        if farmland and Improvement.IRRIGATION in has and Improvement.FARMLAND not in has \
                and (supermarkets is None or city in supermarkets):
            options.append((FARMLAND, Yield(base.food + base.food // 2, base.shields, base.trade), FARMLAND_TURNS))
        if transform and t.terrain in TRANSFORMS:
            options.extend((TRANSFORM, made, turns) for made, turns in transformed(belief, t))
        if p not in belief.all_cities:
            for into, turns in civilopedia.terrain_changes(t.terrain):
                options.extend((terrain_change(into), made, total) for made, total in changed(belief, p, t, into, turns))
        warming = 0.0
        if Improvement.POLLUTION in has:
            clean = civilopedia.tile_yield(t.terrain, t.river, has - {Improvement.POLLUTION}, special=t.special)
            options.append((CLEAN, clean, CLEAN_TURNS))
            warming = POLLUTION_WORTH
        best: dict[str, Job] = {}                     # (a transform is offered once: with its best follow-up)
        for order, raw, turns in options:
            if (p, order) in excluded:
                continue
            after = _govern(raw, government)
            lost = now.food - after.food if changed_to(order) is not None else 0
            if lost > 0 and food_surplus is not None and city in food_surplus and lost > spare.get(city, 0):
                continue                              # what is left of the city's surplus does not cover the loss
            food = (after.food - now.food) * food_weight(city) * (FOOD_URGENCY if city in starving else 1.0)
            shields = (after.shields - now.shields) * weights.shields
            trade = (after.trade - now.trade) * weights.trade * (TRADE_URGENCY if gold_short else 1.0)
            gain = food + shields + trade + (warming if order == CLEAN else 0.0) + linked.pop((p, order), 0.0)
            if gain <= 0:
                continue
            kept = max(discount, city_discount.get(city, discount)) if city_discount else discount
            value = annuity(gain, kept, start_in=turns, horizon=horizon, left=weights.turns_left)
            if order not in best or value > best[order].value:
                if lost > 0 and order not in best and city in spare:
                    spare[city] -= lost               # the city's surplus spent on this tile's change
                best[order] = Job(p, order, value, turns, gain, kept, weights.turns_left, horizon, city,
                                  after.shields - now.shields)
        out.extend(best.values())
    for p, worth in (fortresses or {}).items():
        t = belief.tile(p)
        if t is None or not t.terrain.is_land or Improvement.FORTRESS in t.improvements or (p, FORTRESS) in excluded \
                or belief.my_city_at(p) is not None:
            continue
        gain = worth * FORTRESS_SHARE
        out.append(Job(p, FORTRESS, annuity(gain, discount, start_in=FORTRESS_TURNS, horizon=horizon, left=weights.turns_left),
                       FORTRESS_TURNS, gain, discount, weights.turns_left, horizon))
    for p, worth in (airbases or {}).items():
        t = belief.tile(p)
        if t is None or not t.terrain.is_land or Improvement.AIRBASE in t.improvements or (p, AIRBASE) in excluded:
            continue
        out.append(Job(p, AIRBASE, annuity(worth, discount, start_in=AIRBASE_TURNS, horizon=horizon, left=weights.turns_left),
                       AIRBASE_TURNS, worth, discount, weights.turns_left, horizon))
    for (p, order), gain in linked.items():          # the links' tiles no city works: worth their defence alone
        t = belief.tile(p)
        if t is None or (p, order) in excluded or any(j.position == p and j.order == order for j in out):
            continue
        turns = road_turns(t.terrain) if order == ROAD else railroad_turns(t.terrain)
        out.append(Job(p, order, annuity(gain, discount, start_in=turns, horizon=horizon, left=weights.turns_left), turns, gain,
                       discount, weights.turns_left, horizon))
    # the plan's own rules above weigh the jobs; whether the game offers each is asked of one rule, the same that
    # a worker arriving at its tile is held to (`workable`)
    means = Means(bridges, railroad, farmland, transform, fortress=fortresses is not None, airbase=airbases is not None)
    out = [j for j in out if workable(belief, j.position, j.order, means)]
    return tuple(sorted(out, key=lambda j: (-j.value / j.turns, j.position, j.order)))


def _link_work(belief: Belief, p: Position, bridges: bool, railroad: bool) -> tuple[str, int] | None:
    """What a link through `p` still needs there - the order and its settler-turns ("", 0: nothing) - or None when no
    link may pass: water, a river without Bridge Building, a junction with a foreign network."""
    t = belief.tile(p)
    if t is None or not t.terrain.is_land:
        return None
    if p in belief.all_cities:
        return "", 0
    has = t.improvements
    if Improvement.RAILROAD in has or (Improvement.ROAD in has and not railroad):
        return "", 0
    if (t.river and not bridges) or belief.joins_foreign(p):
        return None
    if Improvement.ROAD in has:
        return RAILROAD, railroad_turns(t.terrain)
    return ROAD, road_turns(t.terrain)


def links(belief: Belief, bridges: bool, railroad: bool) -> dict[tuple[Position, str], float]:
    """The roads (railroads once known) that link each pair of our cities on one landmass within LINK_REACH tiles:
    the cheapest route to build, and what each missing piece is worth per turn - the link's share of the garrisons it
    brings nearer (a neighbour's strength counts REINFORCE per move away in the defence, a road's move a third, a
    railroad's none; `defence.standings`), shared among the pieces still to build. A route never passes a junction
    with a foreign network (`Belief.joins_foreign`): a road that brings help also brings the enemy."""
    at_war = any(belief.at_war_with(p.civ) for p in belief.world.powers)
    worth = LINK_WORTH * (LINK_AT_WAR if at_war else 1.0)
    cities = sorted(c.position for c in belief.world.cities)
    out: dict[tuple[Position, str], float] = {}
    work: dict[Position, tuple[str, int] | None] = {}
    for i, a in enumerate(cities):
        for b in cities[i + 1:]:
            if belief.distance(a, b) > LINK_REACH or belief.continent(a) != belief.continent(b):
                continue
            route = _cheapest_route(belief, a, b, lambda p: work[p] if p in work else
                                     work.setdefault(p, _link_work(belief, p, bridges, railroad)))
            if route is None:
                continue
            before = belief.city_travel.get(a, {}).get(b, float("inf"))
            after = 0.0 if railroad else (len(route) - 1) / civilopedia.MOVE_STEPS
            gain = worth * (REINFORCE ** after - REINFORCE ** before)
            missing = [(p, w[0]) for p in route if (w := work.get(p)) and w[0]]
            if gain <= 0 or not missing:
                continue
            for key in missing:
                out[key] = out.get(key, 0.0) + gain / len(missing)
    return out


def _cheapest_route(belief: Belief, a: Position, b: Position, work_at: Callable[[Position], tuple[str, int] | None]) \
        -> list[Position] | None:
    """The route from city `a` to city `b` that takes the least work to link (a step costs one besides, so that of
    equal work the shorter wins), within LINK_REACH + 1 tiles of `a`."""
    cost = {a: 0}
    back: dict[Position, Position] = {}
    heap = [(0, a)]
    while heap:
        c, p = heapq.heappop(heap)
        if p == b:
            route = [b]
            while route[-1] != a:
                route.append(back[route[-1]])
            return route[::-1]
        if c > cost[p]:
            continue
        for n in belief.world.map.adjacent(p):
            if belief.distance(a, n) > LINK_REACH + 1:
                continue
            work = work_at(n)
            if work is None:
                continue
            nc = c + 1 + work[1]
            if nc < cost.get(n, 1 << 30):
                cost[n], back[n] = nc, p
                heapq.heappush(heap, (nc, n))
    return None
