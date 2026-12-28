"""The settlement plan: where new cities should go, decided for the realm as a whole.

A city in Civ2 works its own tile and, over the coming turns, about WORKED_TILES of the 21 tiles in its radius. Two
cities cannot work the same tile. The plan therefore values a set of sites together: the tiles of the radii are
handed out best first, each to a city that still has room for it, and the realm's value is what the cities then
work (known tiles by their terrain, unexplored ones by the terrain model's expectation), less the corruption that
grows with the distance to the capital.

Sites are added greedily by the gain they bring to that total - so the spacing of cities falls out of the land
instead of a fixed rule - until the gain drops below MIN_GAIN. The sites planned the turn before are tried first, so
the plan does not wander from turn to turn and settlers are not sent after moving targets.

Pure: `plan()` takes the belief and gives the sites with their gains.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Iterable, Mapping

from civ2bot.civilopedia import TERRAIN_DEFENSE
from civ2bot.world import Position
from .belief import CITY_NEXT_TO_CITY, DEFENCE_AT_HOME, DEFENCE_VALUE, Belief
from .knowledge import Role
from .value import Weights

WORKED_TILES = 12                    # tiles a city works over the horizon: the aqueduct lets it grow past 8, and
                                     # counted at 8, cities two tiles apart looked free - 72 of 75 cities stood so,
                                     # and ten of them starved at sizes 4-11, every tile shared with a neighbour
MIN_GAIN = 8.0                       # a site adding less per turn is not worth a settler: a floor for the worthless
                                     # (glacier, desert), not a bar - under despotism the best site on a land of forest
                                     # added 13.6 a turn, and a floor of 15 left a free settler wandering for fifty
                                     # turns; whether a site beats other work is the allocator's question
FIRST_CITY_GAIN = 0.5                # ... and before the first city the floor drops to this: any city beats none. b010 s5
                                     # (Chieftain, one Settlers on a five-tile islet of glacier and tundra) held its
                                     # settler asleep for 160 turns with no city, no research and no ship - the tundra
                                     # site beside it read +6.2 a turn, under MIN_GAIN
MIN_DISTANCE = CITY_NEXT_TO_CITY     # the game allows no city next to another
SPACIOUS_BAND = 3.0                  # ... and how far beyond it the room must go before the spacing changes
SPACIOUS = 8.0                       # land room (sites per contender) from which the plan spaces its sites PLAN_SPACING
PLAN_SPACING = 3                     # ... and the plan puts its sites no nearer than this to any city: two moves apart,
                                     # cities shared most of their land, and the realms of b211, b213 and b219 stood at
                                     # two moves from their nearest neighbour for three cities in four - many cities of
                                     # two or three, their growth capped by the land, and the unhappiness of a large
                                     # empire on every one
MAX_REACH = 14                       # moves from our nearest city: a site further away is not planned
CORRUPTION_PER_MOVE = 0.02           # share of a city's value lost per move from the capital
MAX_SITES = 12                       # sites planned at a time
FOUNDS_MORE_SITES = 24               # ... and by a realm that founds more (H239, `plan`'s `most`): with land to spare the
                                     # list of twelve is full and each open site on it has its yard already
NEAR_FIRST = 0.95                    # a site's gain counts this much less per move from our nearest city
CAPITAL_NEAR = 0.8                   # ... and per move from the settler before the first city: a clearly better place
OVERLAP = 4                          # a city whose centre is this near shares radius tiles with a site (radius 2 each)
                                     # a few moves off is worth the turns (Rome among the forests never grew)
FOOD_PER_CITIZEN = 2                 # what each citizen eats
SUPER_TILES = 20                     # a SuperCity is planned to work its whole radius: the city that builds the wonders
                                     # and, once they come, the expensive things quickly
SUPER_GAIN = 8.0                     # ... when its room is worth this much a turn (tiles 13-20, as long as they can be used):
                                     # grassland and plains early in the game, not forest or hills
SUPER_GROW = 30                      # turns a city takes to grow into a tier of its room once the advance allows it
GREAT_ROOM = 4.0                     # sites of free land per contender on our continents from which one city - the
                                     # capital, or one of clearly better land - keeps its whole radius to grow into:
                                     # below it the land race leaves no room for anything but cities
GREAT_BETTER = 1.25                  # ... another city's land must be worth this many times the capital's to be the one
LAND_PER_SITE = 8                    # land tiles a new city takes, for counting the free land in sites
STARVED_YOUNG = 10                   # a city of ours that went hungry and was gone this soon after it was founded
                                     # starved there: what the plan believed the site fed it did not
STARVED_KEEP = 0.25                  # ... and the site's gain is kept at this share for each time it happened: b359's
                                     # (120,6) was founded ten times, rated +18 to +30 a turn, and each city starved
                                     # within five turns (born in disorder, its one citizen an entertainer off the land)
STARVED_MEMORY = 50                  # ... for this many turns after the last, doubled with each time more: the realm
                                     # changes (a temple's content, the government, a granary nearby)


@dataclass(frozen=True)
class SuperOutlook:
    """When a city can grow into its room, and how long the game has left to use it: the tiles past twelve need an
    Aqueduct's growth (13-16), those past sixteen a Sewer System's (17-20)."""
    aqueduct: float = 0.0            # turns until a city can grow past 12 (the advance, and the growth)
    sewer: float = 0.0               # ... past 16
    turns_left: float = 400.0        # turns the game has left

    def available(self, start: float) -> float:
        """The share of what is left of the game in which room usable from `start` on is used."""
        return max(0.0, self.turns_left - start) / self.turns_left if self.turns_left > 0 else 0.0


@dataclass(frozen=True)
class Starved:
    """A site where a city of ours starved soon after it was founded: how often, and the turn of the last."""
    times: int
    turn: int

    def again(self, turn: int) -> "Starved":
        return Starved(self.times + 1, turn)

    def keep(self, turn: int) -> float:
        """The share of the site's gain the plan believes now: STARVED_KEEP for each time, until it is forgotten."""
        if turn - self.turn >= STARVED_MEMORY * 2 ** (self.times - 1):
            return 1.0
        return float(STARVED_KEEP ** self.times)


def starved_here(founded: int | None, lost: int, hungry: bool) -> bool:
    """Whether a city lost at `lost` starved on its site: it went hungry, and was gone within STARVED_YOUNG turns of
    its founding (a city starved down to nothing leaves no notice: only the list of cities tells)."""
    return hungry and founded is not None and lost - founded <= STARVED_YOUNG


@dataclass(frozen=True)
class Site:
    position: Position
    gain: float                      # shield equivalents per turn the city adds to the realm
    super: bool = False              # planned as a SuperCity: room kept to grow into its whole radius
    unique: int = 0                  # radius tiles (besides its own) no other city's radius holds, ours or theirs,
    shared: int = 0                  # ... and those another's radius holds too, when it was planned


@dataclass(frozen=True)
class SettlementPlan:
    sites: tuple[Site, ...]
    great: Position | None = None    # the city whose radius is kept for it to grow into (GREAT_ROOM)
    land_room: float = 0.0           # sites of free land per contender on our continents
    spacing: int = MIN_DISTANCE       # the spacing the sites were planned at (PLAN_SPACING where the land is ample)

    def gain(self, position: Position) -> float | None:
        return next((s.gain for s in self.sites if s.position == position), None)


class _Realm:
    """The cities (existing and planned) and the tiles they work: the value of a set of sites."""

    def __init__(self, belief: Belief, weights: Weights, capital: Position | None,
                 supers: "set[Position] | None" = None):
        self.b, self.w, self.capital = belief, weights, capital
        self.supers: set[Position] = supers if supers is not None else set()
        self._tile_value: dict[Position, float] = {}
        self._centre: dict[Position, float] = {}
        self._tile_food: dict[Position, float] = {}
        self._radius: dict[Position, tuple[Position, ...]] = {}

    def radius(self, p: Position) -> tuple[Position, ...]:
        """A city's radius at `p`, kept: the plan asks for the same few hundred again and again (profiled)."""
        r = self._radius.get(p)
        if r is None:
            r = self._radius[p] = tuple(self.b.world.map.city_radius(p))
        return r

    def centre_value(self, p: Position) -> float:
        """The city's own tile: what it yields to the city on it (irrigated and with a road's trade of itself, and at least
        one shield: a site on a grassland without one loses nothing by it), plus what the ground is worth to its defenders where the place is
        exposed (belief.exposure) - a city on hills at the border is worth the poorer fields."""
        v = self._centre.get(p)
        if v is None:
            t = self.b.tile(p)
            defence = (TERRAIN_DEFENSE.get(t.terrain, 1.0) - 1.0 + (0.5 if t.river else 0.0)) if t is not None else 0.0
            v = self.b.centre_value(p, self.w) + DEFENCE_VALUE * defence * (DEFENCE_AT_HOME + self.b.exposure(p))
            self._centre[p] = v
        return v

    def tile_value(self, p: Position) -> float:
        v = self._tile_value.get(p)
        if v is None:
            v = self.b.tile_value(p, self.w)
            self._tile_value[p] = v
        return v

    def total(self, cities: Iterable[Position], blocked: "frozenset[Position] | set[Position]" = frozenset()) -> float:
        """What the cities work: every radius tile, best first, to a city with room left for it - none of the
        `blocked` tiles, which cities outside the reckoning work."""
        value, _ = self.allocate(cities, blocked)
        return sum(v * self._kept(c) for c, v in value.items())

    def allocate(self, cities: Iterable[Position], blocked: "frozenset[Position] | set[Position]" = frozenset()
                 ) -> tuple[dict[Position, float], dict[Position, Position]]:
        """Each city's value (its own tile and the tiles it works) and which city works each tile."""
        centres = list(cities)
        room = {c: SUPER_TILES if c in self.supers else WORKED_TILES for c in centres}
        claims: list[tuple[float, Position, Position]] = []
        for c in centres:
            for p in self.radius(c):
                if p != c and p not in room and p not in blocked:   # another city's own tile is not workable
                    claims.append((self.tile_value(p), p, c))
        # a SuperCity has the first pick of its tiles
        claims.sort(key=lambda t: (t[2] not in self.supers, -t[0], t[1], t[2]))
        taken: dict[Position, Position] = {}
        value = {c: self.centre_value(c) for c in centres}
        # A city works no more tiles than its food feeds: each citizen eats FOOD_PER_CITIZEN, and the centre and the
        # tiles worked must cover them. Rome among forests and ocean (a food each) stayed a city of one for fifty
        # turns - and never made a settler - while the plan had valued it for eight tiles of shields.
        food = {c: self.centre_food(c) for c in centres}
        worked = {c: 0 for c in centres}
        for _ in range(2):                             # a tile unfed at first may be fed once richer tiles are in
            for v, p, c in claims:
                if p in taken or room[c] == 0:
                    continue
                f = self.tile_food(p)
                if food[c] + f < FOOD_PER_CITIZEN * (worked[c] + 1):
                    continue
                taken[p] = c
                room[c] -= 1
                worked[c] += 1
                food[c] += f
                value[c] += v
        return value, taken

    def tile_food(self, p: Position) -> float:
        f = self._tile_food.get(p)
        if f is None:
            f = self.b.tile_food(p)
            self._tile_food[p] = f
        return f

    def centre_food(self, p: Position) -> float:
        """The city tile's food (a city's own tile is irrigated where it can be), and a surplus's worth of room."""
        return self.tile_food(p)

    def _kept(self, city: Position) -> float:
        if self.capital is None:
            return 1.0
        return max(0.3, 1.0 - CORRUPTION_PER_MOVE * self.b.distance(city, self.capital))


def plan(belief: Belief, weights: Weights, previous: SettlementPlan | None = None,
         excluded: frozenset[Position] = frozenset(), outlook: SuperOutlook = SuperOutlook(),
         starved: Mapping[Position, Starved] | None = None, most: int | None = None) -> SettlementPlan:
    """The sites worth founding on the continents where we have cities, best gain first; a site where a city of
    ours starved (`starved`) is believed to bring that much less (Starved.keep). A site must bring MIN_GAIN a turn -
    FIRST_CITY_GAIN while we have no city: the capital is founded on poor land rather than not at all. `most`: the
    sites listed at the most, MAX_SITES where nothing is said."""
    most = MAX_SITES if most is None else most
    own = [c.position for c in belief.world.cities]
    foreign = [c.position for c in belief.world.known_cities]
    # before the first city the settlers themselves are where the realm starts - and so on a continent where a
    # colony has landed and has no city yet
    ashore = [u.position for u in belief.world.units if belief.role(u) is Role.SETTLER]
    settled = {belief.continent(c) for c in own}
    anchors = own + [p for p in ashore if (n := belief.continent(p)) is not None and n not in settled] \
        if own else ashore
    if not anchors:
        return SettlementPlan(())
    capital = own[0] if own else None
    floor = MIN_GAIN if own else FIRST_CITY_GAIN
    home = {belief.continent(c) for c in anchors}
    room = land_room(belief, own, foreign)
    # the spacing follows the land race: with room to spare cities PLAN_SPACING apart grow into their land (bench
    # early-a: as many cities, 40 % more citizens); where the land is short every site taken is one a rival does not
    # take (early-b: three cities fewer and five advances behind at turn 200), and the game's own limit stands
    # ... held until the land room is clearly on the other side (SPACIOUS_BAND): the room moves from turn to turn,
    # a spacing that flipped with it moved the planned sites, and settlers on their way turned from one site to
    # another and back (a bench realm founded twelve cities from fifty-one settle orders)
    was = previous.spacing if previous is not None else None
    if was == PLAN_SPACING:
        spacing = PLAN_SPACING if room >= SPACIOUS - SPACIOUS_BAND else MIN_DISTANCE
    elif was == MIN_DISTANCE:
        spacing = PLAN_SPACING if room >= SPACIOUS + SPACIOUS_BAND else MIN_DISTANCE
    else:
        spacing = PLAN_SPACING if room >= SPACIOUS else MIN_DISTANCE
    candidates = [p for p, c in belief.continents.items() if c in home and p not in excluded
                  and belief.can_found_city(p, spacing)
                  and min(belief.distance(p, o) for o in anchors) <= MAX_REACH]
    realm = _Realm(belief, weights, capital)
    realm.supers.update(super_cities(realm, own, foreign, outlook))
    great = great_city(realm, own, foreign, previous.great if previous else None) if room >= GREAT_ROOM else None
    if great is not None:
        realm.supers.add(great)
    # no city inside a SuperCity's radius: the room it will grow into
    candidates = [p for p in candidates if all(belief.distance(p, c) > 2 for c in realm.supers)]
    # foreign cities take their tiles too
    cities = own + foreign
    base = realm.total(cities)
    chosen: list[Site] = []
    # nearer sites first: the realm grows outward from where it is, and the capital goes where the settler stands
    closeness = NEAR_FIRST if own else CAPITAL_NEAR

    turn = belief.turn
    kept = {p: k for p, r in (starved or {}).items() if (k := r.keep(turn)) < 1.0}


    def near(p: Position) -> float:
        return float(closeness ** min(belief.distance(p, a) for a in anchors)) * kept.get(p, 1.0)

    local_totals: dict[tuple[Position, ...], tuple[float, frozenset[Position]]] = {}
    # which city works each tile in the realm as planned so far: a neighbour that gives tiles up to a new city falls
    # back only on tiles no city beyond the reckoning works. Reckoned among the neighbours alone, a neighbour took up
    # the tiles of the cities past it as if free, and a site packed among cities read 1.2-4x its true marginal yield
    # (pass 631: 3.2 against 0.7 a turn on a lattice three apart) - the overlap paid for twice, the spacing packed
    held = realm.allocate(cities)[1]

    def gain(p: Position) -> float:
        # what a city at p adds is decided among the cities whose radius overlaps its own (within OVERLAP): those
        # alone are reckoned, not the whole realm for every site tried - forty-three cities, two hundred sites, eight
        # seconds a turn - with the tiles the cities beyond them work held as they are
        around = tuple(c for c in cities + [s.position for s in chosen] if belief.distance(c, p) <= OVERLAP)
        if around not in local_totals:
            inside = set(around)
            blocked = frozenset(t for t, c in held.items() if c not in inside)
            local_totals[around] = (realm.total(around, blocked), blocked)
        base_around, blocked = local_totals[around]
        return (realm.total(around + (p,), blocked) - base_around) * near(p)

    current = base
    # the previous plan first: its sites stay while they still pay
    def take(p: Position, g: float) -> None:
        nonlocal current, held
        others = cities + [s.position for s in chosen]
        great = super_gain(realm, p, others, outlook) >= SUPER_GAIN
        unique, shared = overlap(realm, p, others)
        chosen.append(Site(p, g, great, unique, shared))
        if great:                                       # its room is kept: nothing else is planned inside it
            realm.supers.add(p)
            current = realm.total(cities + [s.position for s in chosen])
        else:
            current += g / near(p)
        held = realm.allocate(cities + [s.position for s in chosen])[1]
        local_totals.clear()

    for s in previous.sites if previous else ():
        if s.position in candidates and all(belief.distance(s.position, c.position) >= spacing for c in chosen) \
                and all(belief.distance(s.position, c) > 2 for c in realm.supers):
            g = gain(s.position)
            if g >= floor:
                take(s.position, g)
    # then the best gain first ("lazy greedy": a site's gain only shrinks as cities are added, so its last known gain
    # bounds the real one; the top of the heap is recomputed and taken when it still beats the next bound)
    heap = [(-(realm.centre_value(p) + _best_tiles(realm, p)) * near(p), p) for p in candidates
            if all(p != s.position for s in chosen)]
    heapq.heapify(heap)
    while heap and len(chosen) < most:
        bound, p = heapq.heappop(heap)
        if -bound < floor:
            break
        if any(belief.distance(p, s.position) < spacing for s in chosen) \
                or any(belief.distance(p, c) <= 2 for c in realm.supers):
            continue
        g = gain(p)
        if heap and g < -heap[0][0]:
            heapq.heappush(heap, (-g, p))              # no longer the best: back in line with its real gain
            continue
        if g >= floor:
            take(p, g)
    return SettlementPlan(tuple(sorted(chosen, key=lambda s: (-s.gain, s.position))), great, room, spacing)


def overlap(realm: _Realm, p: Position, others: Iterable[Position]) -> tuple[int, int]:
    """A city at `p`: its radius tiles (besides its own) in no other city's radius, and those in another's too."""
    near = [o for o in others if o != p and realm.b.distance(o, p) <= OVERLAP]
    theirs = {q for o in near for q in realm.radius(o)}
    tiles = [q for q in realm.radius(p) if q != p]
    shared = sum(1 for q in tiles if q in theirs)
    return len(tiles) - shared, shared


def land_room(belief: Belief, own: list[Position], foreign: list[Position]) -> float:
    """How much land the race for it leaves us: the free land on the continents where we have cities - known tiles
    outside every city's radius, and the land expected beyond the explored edge - in sites, shared between us and
    with the other peoples there by their cities: ours of all the cities seen on those continents (one more of ours
    counted, so a realm of one is not alone). A small world crowded with peoples fills before twenty cities; a large
    one alone on its continent has room to spare. Shared by the count of peoples, one foreign city seen far off
    halved the room at a stroke (a bench realm's 10.7 to 5.1 in a turn), the plan's spacing flipped and its sites
    with it; by their cities a lone outpost moves it a little, a neighbour of twenty cities a lot."""
    home = {n for c in own if (n := belief.continent(c)) is not None}
    if not home:
        return 0.0
    claimed = {q for c in own + foreign for q in belief.world.map.city_radius(c)}
    free = sum(1 for p, n in belief.continents.items() if n in home and p not in claimed)
    theirs = sum(1 for k in belief.world.known_cities if belief.continent(k.position) in home
                 and k.owner != belief.my_civ)
    share = (len(own) + 1) / (len(own) + 1 + theirs)
    return (free + belief.hidden_land(home)) / LAND_PER_SITE * share


def great_city(realm: _Realm, own: list[Position], foreign: list[Position],
               previous: Position | None = None) -> Position | None:
    """The city to grow great: the one that already is (`previous`), else the capital, unless another of ours has
    clearly better land (GREAT_BETTER) - the worth of the radius tiles no other city's centre stands on, beyond the
    food of the citizens who work them. Weighed against the city that already is, not the capital: measured against
    the capital alone, Rome and Pompeii took turns, and Rome built settlers on Pompeii's (early-a)."""
    b = realm.b
    centres = set(own + foreign)
    eats = FOOD_PER_CITIZEN * realm.w.food

    def land(c: Position) -> float:
        return sum(max(0.0, realm.tile_value(q) - eats) for q in b.world.map.city_radius(c)
                   if q != c and q not in centres)
    if not own:
        return None
    best = max(own, key=lambda c: (land(c), c))
    incumbent = previous if previous in own else realm.capital if realm.capital in own else None
    if incumbent is None or land(best) > GREAT_BETTER * land(incumbent):
        return best
    return incumbent


def super_gain(realm: _Realm, p: Position, others: Iterable[Position], outlook: SuperOutlook) -> float:
    """What a city at `p` gains a turn from room to grow into: its best tiles past twelve that no other city's radius
    takes (another city founded in the area - ours or theirs - takes the room away), each tier counted for the share
    of the game in which it can be used."""
    b = realm.b
    taken = {q for o in others if o != p for q in b.world.map.city_radius(o)}
    # a tile is worth what it gives beyond the food of the citizen who works it: a big city of tundra is no richer
    eats = FOOD_PER_CITIZEN * realm.w.food
    free = sorted((max(0.0, realm.tile_value(q) - eats) for q in b.world.map.city_radius(p)
                   if q != p and q not in taken), reverse=True)
    return sum(free[12:16]) * outlook.available(outlook.aqueduct) + sum(free[16:20]) * outlook.available(outlook.sewer)


def super_cities(realm: _Realm, own: list[Position], foreign: list[Position], outlook: SuperOutlook) -> set[Position]:
    """Our cities whose room is worth keeping (SUPER_GAIN): looked at anew each time, so a city loses the standing
    when a neighbour takes its land, or when the game has too little left to grow into it. The oldest first: the
    capital, founded on the best land around, is the first to have room kept."""
    supers: set[Position] = set()
    for c in own:
        if super_gain(realm, c, [o for o in own + foreign if o != c], outlook) >= SUPER_GAIN:
            supers.add(c)
    return supers


def _best_tiles(realm: _Realm, p: Position) -> float:
    values = sorted((realm.tile_value(q) for q in realm.b.world.map.city_radius(p) if q != p), reverse=True)
    return sum(values[:WORKED_TILES])
