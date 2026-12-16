"""The world as the player knows it: map, own and sighted units, own and known cities, other powers.

Everything here is immutable snapshots. The information is filtered by PlayerView (view.py): foreign
units only if the game draws them for us, foreign cities with their last SEEN size, the map with the
improvements last seen, facts about other powers only after contact (and more only with an embassy).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Mapping, Protocol, Union

from . import layout as L
from .rulebook import Advance, ImprovementType, People, UnitType

if TYPE_CHECKING:
    from .player import Player
    from .raw import Unit as RawUnit


class Terrain(Enum):
    DESERT = "desert"
    PLAINS = "plains"
    GRASSLAND = "grassland"
    FOREST = "forest"
    HILLS = "hills"
    MOUNTAINS = "mountains"
    TUNDRA = "tundra"
    GLACIER = "glacier"
    SWAMP = "swamp"
    JUNGLE = "jungle"
    OCEAN = "ocean"

    @property
    def is_land(self) -> bool:
        return self is not Terrain.OCEAN


class Improvement(Enum):
    """Terrain improvements as they appear on the map."""
    IRRIGATION = "irrigation"
    MINING = "mining"
    FARMLAND = "farmland"
    ROAD = "road"
    RAILROAD = "railroad"
    FORTRESS = "fortress"
    AIRBASE = "airbase"                  # where air units land and refuel, and paratroopers jump from
    POLLUTION = "pollution"


class Direction(Enum):
    """The map's eight directions (N = straight up on the screen) with their displacement and numpad key."""
    N = (0, -2, 0x68)
    NE = (1, -1, 0x69)
    E = (2, 0, 0x66)
    SE = (1, 1, 0x63)
    S = (0, 2, 0x62)
    SW = (-1, 1, 0x61)
    W = (-2, 0, 0x64)
    NW = (-1, -1, 0x67)

    @property
    def dx(self) -> int:
        return self.value[0]

    @property
    def dy(self) -> int:
        return self.value[1]

    @property
    def key(self) -> int:
        return self.value[2]


@dataclass(frozen=True, order=True)
class Position:
    x: int
    y: int

    def __hash__(self) -> int:
        # a plain number, not the dataclass's tuple: positions are the keys of every map the bots keep, hashed
        # millions of times a turn (profiled: a fifth of the settlement plan's time)
        return self.x * 65536 + self.y

    def step(self, direction: Direction, map_width: int | None = None) -> "Position":
        x = self.x + direction.dx
        return Position(x % map_width if map_width else x, self.y + direction.dy)

    def distance_to(self, other: "Position", map_width: int | None = None) -> int:
        """Number of moves between two tiles. A diagonal move changes (x, y) by (±1, ±1), a straight one by (±2, 0) or
        (0, ±2) – so every move reduces |dx| + |dy| by two. With `map_width`, dx is taken the short way around the
        world (the map wraps around in x); `WorldMap.distance` does that for the map at hand."""
        return distance(self, other, map_width or 0)

    def __str__(self) -> str:
        return f"({self.x},{self.y})"


#: the 21 tiles of a city's radius as (dx, dy) from the city tile (the set `city.TileOffset` allows)
CITY_RADIUS: tuple[tuple[int, int], ...] = tuple(
    (dx, dy) for dy in range(-3, 4) for dx in range(-3, 4)
    if (dx + dy) % 2 == 0 and abs(dx) + abs(dy) <= 4)


# --- geometry on a map that wraps around in x ---------------------------------------------------------------------
# Coordinates are the game's: x counts half tiles and x + y is always even. A width of 0 means "does not wrap".
def wrap(position: Position, width: int) -> Position:
    return Position(position.x % width, position.y) if width else position


def distance(a: Position, b: Position, width: int) -> int:
    """Moves between two tiles, the short way around the world."""
    dx = abs(a.x - b.x)
    if width:
        dx = min(dx, width - dx)
    return (dx + abs(a.y - b.y)) // 2


def adjacent(position: Position, width: int, height: int, wraps: bool = True) -> Iterator[Position]:
    """The (up to) eight tiles one move away that lie on the map. A flat world (`wraps` False) ends at its sides."""
    for d in Direction:
        n = position.step(d, width if wraps else 0)
        if 0 <= n.y < height and (wraps or 0 <= n.x < width):
            yield n


def direction_towards(a: Position, b: Position, width: int) -> Direction | None:
    """The single step from `a` that brings us closest to `b` (None when a == b). `width` 0: the map does not wrap."""
    if a == b:
        return None
    return min(Direction, key=lambda d: (distance(a.step(d, width), b, width), d.name))


def city_radius(center: Position, width: int, height: int, wraps: bool = True) -> Iterator[Position]:
    """The tiles in a city's radius around `center` that lie on the map."""
    for dx, dy in CITY_RADIUS:
        p = wrap(Position(center.x + dx, center.y + dy), width if wraps else 0)
        if 0 <= p.y < height and (wraps or 0 <= p.x < width):
            yield p


def decode_improvements(features: int) -> frozenset[Improvement]:
    out: set[Improvement] = set()
    if features & 0x0C == 0x0C:
        out.add(Improvement.FARMLAND)
    elif features & 0x04:
        out.add(Improvement.IRRIGATION)
    elif features & 0x08:
        out.add(Improvement.MINING)
    if features & 0x30 == 0x30:
        out.add(Improvement.RAILROAD)
    elif features & 0x10:
        out.add(Improvement.ROAD)
    if features & 0x42 == 0x42:            # an airbase is the fortress bit with the city bit, away from a city
        out.add(Improvement.AIRBASE)
    elif features & 0x40:
        out.add(Improvement.FORTRESS)
    if features & 0x80:
        out.add(Improvement.POLLUTION)
    return frozenset(out)


@dataclass(frozen=True)
class MapTile:
    position: Position
    terrain: Terrain
    river: bool
    improvements: frozenset[Improvement]          # as we last saw them
    special: int = 0                              # the special resource the map draws: 0 none, 1 or 2 (civilopedia)
    hut: bool = False                             # a village the map draws: gold, an advance, a unit, a tribe or
                                                  # barbarians to whoever sets foot there first (HutOutcome)


@dataclass(frozen=True)
class WorldMap:
    """The explored part of the map. `width` is counted in half-tiles: valid (x, y) have x + y even."""
    width: int
    height: int
    tiles: Mapping[Position, MapTile]
    wraps: bool = True                        # False on a flat world ("Customize Rules" → Flat World): it has sides

    @property
    def wrap(self) -> int:
        """The width to go round the world by: 0 on a flat world, which does not wrap."""
        return self.width if self.wraps else 0

    def get(self, position: Position) -> MapTile | None:
        """None = unexplored (or outside the map)."""
        return self.tiles.get(position)

    def neighbours(self, position: Position) -> dict[Direction, MapTile]:
        """The explored tiles next to `position`, by direction."""
        out = {}
        for d in Direction:
            t = self.get(position.step(d, self.wrap))
            if t:
                out[d] = t
        return out

    # --- geometry: the map wraps around in x (unless the world is flat), and every distance here takes that into account ---
    def distance(self, a: Position, b: Position) -> int:
        """Moves between two tiles, the short way around the world."""
        return distance(a, b, self.wrap)

    def adjacent(self, position: Position) -> Iterator[Position]:
        """The positions one move away that lie on the map, explored or not."""
        return adjacent(position, self.width, self.height, self.wraps)

    def direction_towards(self, a: Position, b: Position) -> Direction | None:
        """The single step from `a` that brings us closest to `b` (None when a == b)."""
        return direction_towards(a, b, self.wrap)

    def city_radius(self, center: Position) -> Iterator[Position]:
        """The positions in a city's radius around `center` that lie on the map."""
        return city_radius(center, self.width, self.height, self.wraps)

    def is_coastal(self, position: Position) -> bool:
        """Whether known ocean lies next to the tile."""
        return any((t := self.get(n)) is not None and t.terrain is Terrain.OCEAN for n in self.adjacent(position))

    def regions(self, land: bool = True) -> dict[Position, int]:
        """Flood fill over the known land (with land=False: the known ocean): every tile gets the number of its
        continent (or sea). Unexplored tiles belong to none, so two regions may turn out to be one once the gap
        between them is explored."""
        out: dict[Position, int] = {}
        label = 0
        for start, tile in sorted(self.tiles.items()):
            if start in out or tile.terrain.is_land is not land:
                continue
            label += 1
            out[start] = label
            stack = [start]
            while stack:
                p = stack.pop()
                for n in self.adjacent(p):
                    t = self.get(n)
                    if t is not None and t.terrain.is_land is land and n not in out:
                        out[n] = label
                        stack.append(n)
        return out


class UnitOrders(Enum):
    """What the unit is doing – the letter on the shield (F, S, R, I ...)."""
    NONE = "none"
    FORTIFYING = "fortify"                        # fortifying; done next turn
    FORTIFIED = "fortified"
    SLEEPING = "sleep"
    BUILDING_FORTRESS = "fortress"
    BUILDING_ROAD = "road"
    IRRIGATING = "irrigate"
    MINING = "mine"
    TRANSFORMING = "transform"
    CLEANING_POLLUTION = "clean"
    BUILDING_AIRBASE = "airbase"
    GOING_TO = "goto"
    OTHER = "other"                               # an order code we do not recognise

    @classmethod
    def from_name(cls, name: str) -> "UnitOrders":
        return next((o for o in cls if o.value == name), cls.OTHER)

    @property
    def is_working(self) -> bool:
        """True for settler work (road, irrigation, mine ...)."""
        return self in _WORK


_WORK = frozenset({UnitOrders.BUILDING_FORTRESS, UnitOrders.BUILDING_ROAD, UnitOrders.IRRIGATING, UnitOrders.MINING,
                   UnitOrders.TRANSFORMING, UnitOrders.CLEANING_POLLUTION, UnitOrders.BUILDING_AIRBASE})


@dataclass(frozen=True)
class Unit:
    """One of our own units."""
    id: int                                       # the game's unit number – stable as long as the unit lives
    kind: "UnitType"
    position: Position
    veteran: bool
    damage: int                                   # hit points lost
    orders: UnitOrders
    home_city: Position | None                    # the city that supports it (its tile: see CityRef), None = none
    home_city_name: str | None = None             # ... and its name, as the game's lists write it
    stack_place: int = 0                          # its place in the tile's stack, top first: the order the city
                                                  # window's icons and "Select Unit To Activate" show (the GUI's limits:
                                                  # STACK_DIALOG_ROWS, CITY_PRESENT_ICONS - World.pickable)


@dataclass(frozen=True)
class SightedUnit:
    """A foreign unit visible on the map right now."""
    kind: "UnitType"
    position: Position
    owner: int
    veteran: bool
    damage: int
    fortified: bool = False                       # dug in: the map draws the entrenchment round it (Civ2 counts the
                                                  # fortified defence only once it shows, not while it fortifies)
    stacked: bool = False                         # more units stand under it, unseen: the map draws the shield
                                                  # doubled. The best of them defends the tile, and all die with it


@dataclass(frozen=True)
class City:
    """One of our own cities in overview (details: Player.cities.inspect)."""
    name: str
    position: Position
    size: int
    building: "UnitType | ImprovementType"
    shields_stored: int
    food_stored: int
    shields_per_turn: int = 0                     # the city window's production (before unit support)


class CityEra(Enum):
    """The style the map draws a people's cities in, by the advances its owner holds (civ2.exe 0x56D410): every city
    of a people shows the same, read live - so it tells whoever sees one of them that the owner holds
    Industrialization (INDUSTRIAL) or Automobile and Electronics (MODERN). ANCIENT is the people's own culture style."""
    ANCIENT = "ancient"
    INDUSTRIAL = "industrial"
    MODERN = "modern"


@dataclass(frozen=True)
class KnownCity:
    """A foreign city we know of, with the size it had when we last saw it."""
    name: str
    position: Position
    owner: int
    size_when_seen: int
    walled: bool = False                     # the City Walls the map draws: read live, also on a fogged tile
    occupied: bool = False                   # the map's flag beside a city with units inside, as last seen: its
                                             # units are hidden, their zone of control is not (GAME.TXT @ZOC)
    drawn_era: CityEra = CityEra.ANCIENT     # the era its owner's cities are drawn in, read live
    in_disorder: bool = False                # civil disorder: the raised fist the map draws in place of the size
                                             # box, read live, also on a fogged tile


@dataclass(frozen=True)
class Town:
    """A city as the game names it in a notice, a list or a report: its name and - where we know the city - its tile
    and its owner (a civilization number, `World.my_civ` for our own). The tile is a city's identity in the game: a
    city never moves and no two share one, whereas names are given twice (the game runs out of them, and
    `BotBase` renames a second city of ours). `position` None: a city the game names that we have never seen - the
    name is all a player has too."""
    name: str
    position: Position | None = None
    owner: int | None = None

    def __str__(self) -> str:
        return self.name

    @property
    def known(self) -> bool:
        """Whether we know where the city is (and whose it is)."""
        return self.position is not None


#: a lookup of the cities the game names in its texts: `World.town_named`, or `Town` itself for the name alone
TownLookup = Callable[[str], Town]


class Located(Protocol):
    """Anything that stands on a tile: City, KnownCity, CityDetail, Production ..."""
    @property
    def position(self) -> Position: ...


#: How the API is told which city is meant. A city never moves and no two cities share a tile, so the tile is the
#: city's handle: pass a `Position`, or any snapshot of the city (`City`, `KnownCity`, `CityDetail`, `Production`).
#: A name is accepted too, and refused when two of our cities bear it (the game's list of names runs out and starts
#: again). The game's own messages name cities only by name (`events.py`): `World.city(name)` finds the snapshot.
CityRef = Union[Position, Located, Town, str]


def city_position(city: CityRef) -> Position | None:
    """The tile a city reference points at; None for a name, or a Town we have not seen."""
    if isinstance(city, str):
        return None
    if isinstance(city, Position):
        return city
    return city.position


class Treaty(Enum):
    CONTACT = "contact"
    CEASE_FIRE = "cease-fire"
    PEACE = "peace"
    ALLIANCE = "alliance"
    VENDETTA = "vendetta"
    WAR = "war"

    @classmethod
    def from_label(cls, text: str) -> "Treaty | None":
        """The Foreign Minister's word ("Allied", "Peace", "Cease Fire", "War", "Contact") → the treaty; None = unknown word."""
        return _TREATY_LABELS.get(text.strip().lower())


_TREATY_LABELS = {"allied": Treaty.ALLIANCE, "alliance": Treaty.ALLIANCE, "peace": Treaty.PEACE, "cease fire": Treaty.CEASE_FIRE,
                  "cease-fire": Treaty.CEASE_FIRE, "war": Treaty.WAR, "contact": Treaty.CONTACT, "vendetta": Treaty.VENDETTA}


class Good(Enum):
    """The trade goods of the game (a caravan's cargo, a city's supply and demand), as the game names them. A
    scenario's or a mod's own good that is none of these is a `CustomGood` (see `good_of`)."""
    HIDES = "Hides"
    WOOL = "Wool"
    BEADS = "Beads"
    FURS = "Furs"
    DYE = "Dye"
    SALT = "Salt"
    SILK = "Silk"
    SILVER = "Silver"
    SPICE = "Spice"
    WINE = "Wine"
    GEMS = "Gems"
    GOLD = "Gold"
    CLOTH = "Cloth"
    COAL = "Coal"
    COPPER = "Copper"
    OIL = "Oil"
    URANIUM = "Uranium"
    FOOD = "Food Supplies"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class CustomGood:
    """A trade good the game's own list does not have: a scenario's or a mod's, by the name the game writes."""
    name: str

    def __str__(self) -> str:
        return self.name


AnyGood = Good | CustomGood


def good_of(name: str) -> AnyGood:
    """The good the game names, parentheses and spaces aside: a `Good`, or a `CustomGood` for a name not in the
    game's own list."""
    plain = name.strip().strip("()").strip()
    for g in Good:
        if g.value.lower() == plain.lower():
            return g
    return CustomGood(plain)


class Government(Enum):
    ANARCHY = "anarchy"
    DESPOTISM = "despotism"
    MONARCHY = "monarchy"
    COMMUNISM = "communism"
    FUNDAMENTALISM = "fundamentalism"
    REPUBLIC = "republic"
    DEMOCRACY = "democracy"

    @classmethod
    def from_label(cls, text: str) -> "Government | None":
        """The screen's word ("Monarchy") → the government; None when a scenario has renamed it."""
        return next((g for g in cls if g.value == text.strip().lower()), None)


@dataclass(frozen=True)
class Intelligence:
    """What an embassy reveals about another power."""
    government: Government
    gold: int
    advances: int
    researching: Advance | None


@dataclass(frozen=True)
class ForeignPower:
    civ: int
    people: People                                # the people it plays: plural, adjective, leader, its number
    treaties: frozenset[Treaty]
    intelligence: Intelligence | None             # None without an embassy made (one a wonder gives every people,
                                                  # the United Nations', shows in the Foreign Minister's list alone)


@dataclass(frozen=True)
class Clock:
    turn: int
    year: int

    def __str__(self) -> str:
        return f"{-self.year} B.C." if self.year < 0 else f"A.D. {self.year}"


#: the GUI's limits on picking one of a tile's units - what does not fit is not shown and cannot be picked (no
#: scrolling, no "More"): the rows of "Select Unit To Activate" and the city window's icons for the units present
STACK_DIALOG_ROWS = 9
CITY_PRESENT_ICONS = 18


def stack_shown(in_city: bool) -> int:
    """How many of a tile's units, top first, the game lets the player pick one by one: the city window's icons in a
    city of ours, the rows of "Select Unit To Activate" elsewhere."""
    return CITY_PRESENT_ICONS if in_city else STACK_DIALOG_ROWS


@dataclass(frozen=True)
class World:
    clock: Clock
    my_civ: int
    map: WorldMap
    units: tuple[Unit, ...]
    cities: tuple[City, ...]
    sighted_units: tuple[SightedUnit, ...]
    known_cities: tuple[KnownCity, ...]
    powers: tuple[ForeignPower, ...]

    def unit(self, unit_id: int) -> Unit | None:
        return next((u for u in self.units if u.id == unit_id), None)

    def city(self, name: str) -> City | None:
        """Our city of that name (the first, should two share it: `BotBase` renames such a city)."""
        return next((c for c in self.cities if c.name == name), None)

    def town_named(self, name: str) -> Town:
        """The city a text names, as far as this world knows it: one of ours, else a foreign city we have seen, else
        the name alone. Ours come first (`BotBase` renames a city of ours whose name another of ours bears); a blank
        name, or one that more than one foreign city we know bears, is the name alone: a text that names a city this
        way does not say which (the game gives names twice once it runs out of them)."""
        word = name.strip()
        if not word:
            return Town(word)
        mine = self.city(word)
        if mine is not None:
            return Town(word, mine.position, self.my_civ)
        known = [k for k in self.known_cities if k.name == word]
        if len(known) != 1:
            return Town(word)
        return Town(word, known[0].position, known[0].owner)

    def city_at(self, position: Position) -> City | None:
        """Our city on that tile."""
        return next((c for c in self.cities if c.position == position), None)

    def known_city_at(self, position: Position) -> KnownCity | None:
        """A foreign city we know of on that tile."""
        return next((c for c in self.known_cities if c.position == position), None)

    def units_at(self, position: Position) -> tuple[Unit, ...]:
        return tuple(u for u in self.units if u.position == position)

    def stack_shown(self, at: Position) -> int:
        """How many of our units on the tile, top first, the game lets us pick one by one (`stack_shown`: 18 in a
        city of ours, 9 elsewhere)."""
        return stack_shown(self.city_at(at) is not None)

    def pickable(self, unit: Unit) -> bool:
        """Whether the game lets us pick the unit from its tile: it stands among the units the city window or
        "Select Unit To Activate" shows (`Unit.stack_place`). One below them is reached only while it awaits orders,
        through the game's own turn of the units (`Commander.activate`); one that rests cannot be activated."""
        return unit.stack_place < self.stack_shown(unit.position)

    def power_named(self, name: str | None) -> ForeignPower | None:
        """The power a text names, in any of the game's forms: "Germans", "German", "the Germans", any case - as a
        question's title, a proposal or the negotiation window writes it. None when no power we know is meant, or when
        the name is blank or more than one power's (a tribe's name may be given blank or twice): `power_of` with the
        People is the way to a power."""
        key = _people_key(name or "")
        found = [p for p in self.powers if key and key in (_people_key(p.people.plural), _people_key(p.people.adjective))]
        return found[0] if len(found) == 1 else None

    def power_of(self, people: People | None) -> ForeignPower | None:
        """The power that plays the people (an event's, a question's): the same object, no name looked up. None when
        we know no such power (not met, destroyed, ourselves)."""
        return next((p for p in self.powers if p.people == people), None) if people is not None else None


def stack_orders(units: "Iterable[RawUnit]") -> dict[tuple[int, int], list[int]]:
    """Each tile's own units from top to bottom by the game's stack links (prev_in_stack/next_in_stack): the order
    the status panel draws, "Select Unit To Activate" lists and the city window lays out as icons. `units` are our
    unit records, those off the map too: for a moment during a move a unit stands off the map (-400, -400) while
    still linked in its stack, and a walk that stopped there would split the stack in two.
    The game walks `prev_in_stack` to the top - the unit whose prev is -1 or itself (GetTopUnitInStack) - and draws
    the stack from there along `next_in_stack`: that chain comes first. Units its walk does not reach (a chain split
    or left in a cycle) come after it, by their own fragments, never ahead of the top the game draws: each was read
    as the top and pickable (b057 s1 t413-422, a stack of ~120: 35 activations refused "no longer at")."""
    linked = {u.index: u for u in units}
    by_tile: dict[tuple[int, int], dict[int, RawUnit]] = {}
    for u in linked.values():
        if u.x >= 0 and u.y >= 0:
            by_tile.setdefault((u.x, u.y), {})[u.index] = u

    def passes(i: int, here: Mapping[int, "RawUnit"]) -> bool:      # a link the walk follows: the tile's or off the map
        return i in here or (i in linked and (linked[i].x < 0 or linked[i].y < 0))

    def top_of(i: int, here: Mapping[int, "RawUnit"], known: dict[int, tuple[bool, int]]) -> tuple[bool, int]:
        """Where the walk up from unit i ends: (False, top) at a true top (prev -1 or itself), (True, unit) at a
        split chain's fragment or in a cycle - the true top sorts first."""
        been = [i]
        while True:
            prev = linked[i].prev_in_stack
            if prev in known:
                end = known[prev]
                break
            if prev < 0 or prev == i:
                end = (False, i)
                break
            if not passes(prev, here) or prev in been:
                end = (True, i)
                break
            been.append(prev)
            i = prev
        known.update((j, end) for j in been)
        return end

    orders: dict[tuple[int, int], list[int]] = {}
    for tile, here in by_tile.items():
        known: dict[int, tuple[bool, int]] = {}
        tops = sorted({top_of(i, here, known) for i in here})
        order: list[int] = []
        seen: set[int] = set()
        for _, i in tops:                        # the true top first, the fragments after
            while i not in seen and passes(i, here):
                seen.add(i)
                if i in here:
                    order.append(i)
                if (nxt := linked[i].next_in_stack) == i:
                    break
                i = nxt
        orders[tile] = order + sorted(set(here) - seen)   # links that disagree (next not back to prev): last
    return orders


def _stack_places(units: "Iterable[RawUnit]") -> dict[int, int]:
    """Each unit's place in its tile's stack, top first (`stack_orders`)."""
    return {i: place for order in stack_orders(units).values() for place, i in enumerate(order)}


def _people_key(text: str) -> str:
    return text.strip().lower().removeprefix("the ").strip()


class Atlas:
    """Reads the world. Pure reading – has no plans."""

    def __init__(self, player: "Player"):
        self._p = player

    def clock(self) -> Clock:
        g = self._p.view.game()
        return Clock(g.turn, g.year)

    def _people(self, leader: int) -> People:
        people = self._p.rulebook.people(leader)
        return people if people is not None else People(leader, "", "", "")

    def survey(self, with_map: bool = True, foreign: bool = True) -> World:
        """A coherent snapshot of everything the player knows. `with_map=False` skips the map (faster), and
        `foreign=False` too the foreign units, cities and powers - what the active unit's look needs is ours alone.
        Each part of the state is read once (`RawState.snapshot`)."""
        with self._p._raw.snapshot():
            return self._survey(with_map, foreign)

    def _survey(self, with_map: bool, foreign: bool) -> World:
        v = self._p.view
        # a civilization new to the game since the rulebook was read (a civil war's) is read with its names
        rules = self._p.rulebook_with(f.leader for f in v.foreign_civs()) if foreign else self._p.rulebook
        g = v.game()
        my_cities = v.my_cities()
        by_index = {c.index: c for c in my_cities}
        mine = v.my_units()
        places = _stack_places(self._p._raw.units(owner=v.my_civ))   # those off the map too: still linked
        units = tuple(Unit(u.index, rules.unit_of(u.type), Position(u.x, u.y), u.veteran, u.hp_lost,
                           UnitOrders.from_name(u.orders_name),
                           Position(home.x, home.y) if (home := by_index.get(u.home_city)) else None,
                           home.name if home else None, places.get(u.index, 0)) for u in mine)
        cities = tuple(City(c.name, Position(c.x, c.y), c.size, rules.build_of(c.building),
                            c.build_progress, c.food_storage, c.total_shields) for c in my_cities)
        sighted = tuple(SightedUnit(rules.unit_of(f.type), Position(f.x, f.y), f.owner, f.veteran, f.hp_lost,
                                        f.orders_name == "fortified", f.stacked)
                        for f in v.visible_units()) if foreign else ()
        known = tuple(KnownCity(k.name, Position(k.x, k.y), k.owner, k.size, k.walled, k.occupied,
                                CityEra(k.drawn_era), k.in_disorder)
                      for k in v.known_cities()) if foreign else ()
        powers = tuple(ForeignPower(f.index, self._people(f.leader), frozenset(Treaty(t) for t in f.treaties),
                                    Intelligence(Government.from_label(f.government or "") or Government.ANARCHY, f.gold or 0, f.techs or 0,
                                                 rules.advance(f.researching if f.researching is not None else -1))
                                    if f.embassy else None) for f in v.foreign_civs()) if foreign else ()
        tiles: dict[Position, MapTile] = {}
        width, height = v.map_size()
        if with_map:
            for (x, y), t in v.known_map().items():
                terrain = Terrain(L.TERRAIN[t.terrain]) if t.terrain < len(L.TERRAIN) else Terrain.OCEAN
                tiles[Position(x, y)] = MapTile(Position(x, y), terrain, t.river,
                                                decode_improvements(t.features), t.special, t.hut)
        return World(Clock(g.turn, g.year), g.my_civ, WorldMap(width, height, tiles, wraps=not g.flat_world),
                     units, cities, sighted, known, powers)
