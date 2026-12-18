"""A city's citizens and land: state, plans and execution.

Three parts with separate responsibilities:

  CityDetail      immutable snapshot of an own city, as the city window shows it:
                  the tiles in the city's radius, which are worked, the citizens and their roles, the totals.
  CityPlan        a pure description of desired changes, built against a CityDetail. Nothing happens in
                  the game; the plan computes the target state (`target`) and points out errors in advance (`problems`).
  CityGovernor    the only one that touches the game: `inspect()`, `evaluate(plan)`, `commit(plan)`, `survey()`.

Why so: a city can be rearranged any number of times at no cost in the game – that is exactly how
a human weighs alternatives, by moving a worker and reading off the totals. `evaluate()` does
just that and then puts everything back; `commit()` keeps the change and is atomic (all or nothing).
"""
from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Callable, Iterator, Sequence

from .logs import ActionKind, ApiTopic, Log, Stream, action
from .screen import ControlKind
from .client import Civ2Error, QuestionPending
from .plans import Outcome as _Outcome, PlanRejected, StaleSnapshot
from . import layout as _L
from .rulebook import Domain, ImprovementType, UnitType
from .world import AnyGood, CityRef, Improvement, Position, Terrain, Town, TownLookup, Treaty, decode_improvements, good_of
from .civilopedia import in_disorder
from .words import Line, Section

if TYPE_CHECKING:
    from .player import GameWindow, Player
    from .view import ForeignUnit
    from .world import Unit

_log = Log(Stream.API, ApiTopic)


# ----------------------------------------------------------------------------- concepts

class Specialist(Enum):
    """What a citizen who does not work the land does instead."""
    ENTERTAINER = 1      # yields luxury
    TAXMAN = 2           # yields tax
    SCIENTIST = 3        # yields science

    @property
    def next(self) -> "Specialist":
        """The role after a click on the citizen (the GUI cycles in this order)."""
        return {Specialist.ENTERTAINER: Specialist.TAXMAN, Specialist.TAXMAN: Specialist.SCIENTIST,
                Specialist.SCIENTIST: Specialist.ENTERTAINER}[self]


SPECIALIST_SIZE = 5         # the game makes taxmen and scientists only in a city of this size or more


def role_holds(wanted: Specialist, seen: Specialist, size: int) -> bool:
    """Whether a specialist seen as `seen` stands as `wanted`. In a city under SPECIALIST_SIZE the game keeps the
    taxmen and scientists it had (a city that shrank), but a click makes none: one taken onto the land comes back
    an entertainer, and no click on it gives the old role again (b071-auto-t325's Artaxata at size 4, pass 243) -
    so there an entertainer stands for the taxman or scientist it was."""
    return seen is wanted or (size < SPECIALIST_SIZE and wanted is not Specialist.ENTERTAINER
                              and seen is Specialist.ENTERTAINER)


def roles_hold(wanted: Sequence[Specialist], seen: Sequence[Specialist], size: int) -> bool:
    """`role_holds` for the city's specialists in any order: the same number, and every role the game can give
    where it was wanted."""
    if sorted(r.value for r in seen) == sorted(r.value for r in wanted):
        return True
    return (size < SPECIALIST_SIZE and len(seen) == len(wanted)
            and all(seen.count(r) <= wanted.count(r) for r in (Specialist.TAXMAN, Specialist.SCIENTIST)))


def bars_tile(unit: UnitType, land: bool, allied: bool) -> bool:
    """Whether a foreign unit the map draws on a tile of the city's keeps citizens off it, as far as the player can
    tell: on land, the unit drawn (a stack's top unit) can attack, and its people is not allied with us. A Diplomat,
    Settlers, a Caravan or an Explorer - alone or stacked - leaves a worked tile worked and a free one free to take,
    an ally's units bar nothing, and a ship on the ocean leaves its tile to the city (game-internals, "The city
    screen"). An air unit that can attack is taken to bar like a land unit (not yet measured)."""
    return land and not allied and unit.domain is not Domain.SEA and unit.attack > 0


class Mood(Enum):
    HAPPY = "happy"
    CONTENT = "content"
    UNHAPPY = "unhappy"


@dataclass(frozen=True, order=True)
class TileOffset:
    """A tile in the city's radius, given relative to the city's own tile (dx + dy is always even)."""
    dx: int
    dy: int

    def __post_init__(self) -> None:
        if (self.dx + self.dy) % 2 or abs(self.dx) > 3 or abs(self.dy) > 3 or abs(self.dx) + abs(self.dy) > 4:
            raise ValueError(f"({self.dx}, {self.dy}) is not within a city's radius")

    @property
    def is_center(self) -> bool:
        return self.dx == 0 and self.dy == 0

    def __str__(self) -> str:
        return f"({self.dx:+d},{self.dy:+d})"


CENTER = TileOffset(0, 0)


@dataclass(frozen=True)
class CityTile:
    offset: TileOffset
    x: int                                   # map coordinates
    y: int
    terrain: Terrain | None                  # None = unexplored land (shown black)
    river: bool
    improvements: frozenset[Improvement]     # as the player last saw them
    worked: bool                             # a citizen works here (the city's own tile is always worked)
    special: int = 0                         # the special resource the map draws (civilopedia.special_resource)
    barred: bool = False                     # a foreign unit the map draws here keeps citizens off it (`bars_tile`)

    @property
    def is_center(self) -> bool:
        return self.offset.is_center


@dataclass(frozen=True)
class Citizen:
    """A citizen in the order they are shown: working (happy, content, unhappy), then specialists."""
    index: int
    mood: Mood | None                        # None for specialists
    specialist: Specialist | None            # None for one who works the land

    @property
    def works_land(self) -> bool:
        return self.specialist is None


class Step(Enum):
    """The steps of the happiness calculation, in the order the city window's Happy panel draws them.

    The panel shows one row of faces per step that changes something, with an icon for the cause: a goblet for the
    luxuries, the building for the improvements, a unit for the martial law. Steps that change nothing are not drawn -
    they are the same row again."""
    BASE = 0             # contentment by difficulty and the number of cities
    LUXURIES = 1         # the luxury rate and the entertainers
    IMPROVEMENTS = 2     # temple, colosseum, cathedral ...
    MARTIAL_LAW = 3      # units standing in the city
    WONDERS = 4          # ... and with them the result the Citizens row shows


@dataclass(frozen=True)
class Moods:
    """How the citizens who work the land stand: specialists have no mood and are not counted."""
    happy: int
    content: int
    unhappy: int
    angry: int

    @property
    def in_disorder(self) -> bool:
        """The city riots: its unhappy citizens outnumber the happy ones (`civilopedia.in_disorder`)."""
        return in_disorder(self.happy, self.unhappy, self.angry)


@dataclass(frozen=True)
class Happiness:
    """The Happy panel in numbers: the citizens' moods after each step of the calculation.

    It answers what nothing else does - *why* a city stands as it does, and therefore what would change it. A city
    with two unhappy left after its improvements is one temple short; one that the martial law settles loses its
    peace the moment the garrison marches out."""
    steps: tuple[Moods, ...]                 # one per Step, in order

    def after(self, step: Step) -> Moods:
        return self.steps[step.value]

    def before(self, step: Step) -> Moods:
        """What the step starts from: the result of the one before it (for BASE, nobody is anything yet)."""
        return self.steps[step.value - 1] if step.value else Moods(0, 0, 0, 0)

    @property
    def final(self) -> Moods:
        """What the Citizens row shows."""
        return self.steps[-1]

    def settled(self, step: Step) -> int:
        """Unhappy citizens the step turns content (negative: it leaves more of them)."""
        return self.before(step).unhappy - self.after(step).unhappy if step.value else 0

    def cheered(self, step: Step) -> int:
        """Content citizens the step turns happy."""
        return self.after(step).happy - self.before(step).happy if step.value else 0


#: the scratch structure the game works a city out in; the Happy panel's rows are three arrays of five bytes in it
CITY_GLOBALS, CITY_GLOBALS_SIZE = 0x6A6528, 0x140
_UNHAPPY_ARRAY, _HAPPY_ARRAY, _ANGRY_ARRAY = 0xC8, 0xF8, 0x100


def parse_happiness(raw: bytes, working: int) -> Happiness | None:
    """The Happy panel's rows from the structure the game drew them from. None = the structure is not ours to read."""
    if len(raw) < CITY_GLOBALS_SIZE:
        return None
    steps = []
    for i in range(len(Step)):
        happy, unhappy, angry = raw[_HAPPY_ARRAY + i], raw[_UNHAPPY_ARRAY + i], raw[_ANGRY_ARRAY + i]
        steps.append(Moods(happy, max(0, working - happy - unhappy - angry), unhappy, angry))
    return Happiness(tuple(steps))


@dataclass(frozen=True)
class CityTotals:
    """The totals in the "City Resources" box, read from the city window. None = the row is not shown."""
    food: int | None = None                  # "Food: 13": what the city eats - two a citizen, and its settlers' share -
                                             # the wheat left of the surplus; it moves with the size, not the tiles
    food_surplus: int | None = None          # negative when starving ("Hunger")
    trade: int | None = None
    corruption: int | None = None
    tax: int | None = None
    luxury: int | None = None
    science: int | None = None
    support: int | None = None               # shields that go to unit upkeep
    production: int | None = None            # shields left for the build
    production_shortage: int | None = None   # "Shortage" – upkeep exceeds production

    @property
    def food_produced(self) -> int | None:
        """All the food the city's tiles yield: what it eats and what is left over (the row's wheat together)."""
        return None if self.food is None or self.food_surplus is None else self.food + self.food_surplus

    @property
    def shields(self) -> int | None:
        """All shields the city yields (upkeep + build)."""
        return None if self.production is None or self.support is None else self.production + self.support


@dataclass(frozen=True)
class TileYield:
    """What a tile yields when worked – measured by trying (see CityGovernor.survey)."""
    food: int
    shields: int
    trade: int


@dataclass(frozen=True)
class Arrangement:
    """How the city's citizens are arranged: which tiles are worked and the specialists' roles."""
    worked: frozenset[TileOffset]            # without the city's own tile
    specialists: tuple[Specialist, ...]

    @property
    def citizens(self) -> int:
        return len(self.worked) + len(self.specialists)


# --- why a city plan stopped: the plan's own ends, typed (Outcome.why) -------------------------------------------------
@dataclass(frozen=True)
class NotReleased:
    """The citizen on the tile could not be taken off it."""
    tile: TileOffset

    def __str__(self) -> str:
        return f"could not release {self.tile}"


@dataclass(frozen=True)
class NoFreeCitizen:
    """No idle citizen to put on the tile (a click now would make the game rearrange everything)."""
    tile: TileOffset

    def __str__(self) -> str:
        return f"no free citizen for {self.tile}"


@dataclass(frozen=True)
class TileTaken:
    """The tile cannot be worked: a neighbouring city's citizen or an enemy unit stands on it, as far as the screen says."""
    tile: TileOffset

    def __str__(self) -> str:
        return f"{self.tile} cannot be worked (occupied by another city or an enemy?)"


@dataclass(frozen=True)
class StaleWorker:
    """The tile is worked, and a foreign unit stands on it (`CityDetail.stale_tiles`): released, the game would not let
    the citizen back, so a trial (`evaluate`, `attempt`) that releases it is not made. A commit may release it."""
    tile: TileOffset

    def __str__(self) -> str:
        return f"{self.tile} is worked under a foreign unit: a release could not be undone"


@dataclass(frozen=True)
class SpecialistRefused:
    """The specialist could not be made what the plan asked (or there is no such specialist)."""
    index: int
    role: "Specialist | None"

    def __str__(self) -> str:
        return f"specialist {self.index} " + (f"cannot become {self.role.name.lower()}" if self.role else "does not exist")


@dataclass(frozen=True)
class Mismatch:
    """Every click was taken, and the city still does not stand as the plan says."""

    def __str__(self) -> str:
        return "the final state does not match the plan"


@dataclass(frozen=True)
class ChangedByGame:
    """The plan's undo met an arrangement neither the plan nor the city before it had made: the game's own pass
    through the city at the start of our turn (a worker moved off a tile a foreign unit stands on, the city grown,
    starved or celebrating) rearranged it while the plan was carried out or put back. There is nothing to put back:
    the city stands as the game left it, to be read again. `undo` is where the undo stopped, `plan` the plan's own
    stop (None: it was carried out). A role the game would not give (`SpecialistRefused` with a role) is no such
    change: that stays an error."""
    undo: "NotReleased | NoFreeCitizen | TileTaken | SpecialistRefused"
    plan: "CityStop | None" = None

    def __str__(self) -> str:
        return f"the game rearranged the city during the plan ({self.undo})"


CityStop = NotReleased | NoFreeCitizen | TileTaken | StaleWorker | SpecialistRefused | Mismatch | ChangedByGame


@dataclass(frozen=True)
class Commodity:
    """A commodity in the city's supply or demand (`world.Good`, or a `CustomGood`). The game puts the commodity in
    parentheses – "(Cloth)" – when it does not apply right now: the supply is tied up in an existing trade route, or
    the demand is already met."""
    good: AnyGood
    available: bool


@dataclass(frozen=True)
class TradeRoute:
    """ "Kyoto Cloth: +2" – trade route to `city` carrying `good`, worth `bonus` trade per turn."""
    city: Town
    good: AnyGood
    bonus: int


@dataclass(frozen=True)
class Commerce:
    """The city window's trade rows (the Info panel): up to three commodities each way and up to three routes."""
    supplies: tuple[Commodity, ...]
    demands: tuple[Commodity, ...]
    routes: tuple[TradeRoute, ...]

    def wants(self, commodity: "str | AnyGood") -> bool:
        wanted = good_of(commodity) if isinstance(commodity, str) else commodity
        return any(c.good == wanted and c.available for c in self.demands)


_ROUTE = re.compile(r"^(?P<city>.+?) (?P<commodity>Food Supplies|\S+): \+(?P<bonus>\d+)$")


def parse_commerce(lines: "list[str] | tuple[str, ...]", towns: TownLookup | None = None) -> Commerce | None:
    """The trade rows from the city window's text. None = the rows are not shown (a panel other than Info is up)."""
    def goods(prefix: str) -> tuple[Commodity, ...] | None:
        line = next((t for t in lines if t.startswith(prefix)), None)
        if line is None:
            return None
        names = [n.strip() for n in line[len(prefix):].split(",") if n.strip()]
        return tuple(Commodity(good_of(n.strip("()")), not n.startswith("(")) for n in names)

    supplies, demands = goods("Supplies:"), goods("Demands:")
    if supplies is None or demands is None:
        return None
    routes = tuple(TradeRoute((towns or Town)(m["city"]), good_of(m["commodity"]), int(m["bonus"]))
                   for m in map(_ROUTE.match, lines) if m)
    return Commerce(supplies, demands, routes)


@dataclass(frozen=True)
class CityDetail:
    name: str
    index: int = field(repr=False)
    x: int
    y: int
    size: int
    tiles: tuple[CityTile, ...] = field(repr=False)
    citizens: tuple[Citizen, ...] = field(repr=False)
    totals: CityTotals
    turn: int = field(repr=False)            # when the snapshot was taken; plans against old snapshots are rejected
    commerce: Commerce | None = None         # supply, demand, trade routes; None = the Info panel is not up
    happiness: Happiness | None = None       # the Happy panel's rows; None = the game holds no reckoning for this city

    @property
    def position(self) -> Position:
        """The city's tile - its handle in every operation that takes a city (`world.CityRef`)."""
        return Position(self.x, self.y)

    def tile(self, offset: TileOffset) -> CityTile:
        return next(t for t in self.tiles if t.offset == offset)

    @property
    def worked_tiles(self) -> tuple[CityTile, ...]:
        return tuple(t for t in self.tiles if t.worked and not t.is_center)

    @property
    def free_tiles(self) -> tuple[CityTile, ...]:
        """Explored tiles that nobody in this city works. (Such a tile may still be occupied by a neighbouring
        city or an enemy – that is not visible in the city window and is only discovered on trying.)"""
        return tuple(t for t in self.tiles if not t.worked and t.terrain is not None)

    @property
    def specialists(self) -> tuple[Citizen, ...]:
        return tuple(c for c in self.citizens if c.specialist)

    @property
    def stale_tiles(self) -> tuple[CityTile, ...]:
        """Worked tiles a foreign unit stands on. The game moves a worker off a tile as an enemy steps onto it, but
        only in the game that makes the move: in a network game another player's unit leaves the worker on the tile
        in ours. The game will not give such a tile back once it is released (game-internals, "The city screen")."""
        return tuple(t for t in self.worked_tiles if t.barred)

    @property
    def arrangement(self) -> Arrangement:
        return Arrangement(frozenset(t.offset for t in self.worked_tiles),
                           tuple(c.specialist for c in self.specialists))      # type: ignore[misc]

    def plan(self) -> "CityPlan":
        return CityPlan(self)


# ----------------------------------------------------------------------------- plans

@dataclass(frozen=True)
class Release:
    """Take a worker off a tile; they become an entertainer."""
    tile: TileOffset


@dataclass(frozen=True)
class Work:
    """Put a specialist to work on a tile."""
    tile: TileOffset


@dataclass(frozen=True)
class Assign:
    """Give specialist number `specialist` (0 = the first) a role."""
    specialist: int
    role: Specialist


Change = Release | Work | Assign


class CityPlan:
    """Desired changes to a city's arrangement. Pure data structure: nothing happens until a
    CityGovernor evaluates or commits it. The methods return the plan so that they can be chained:

        plan = city.plan().move(TileOffset(1, 1), TileOffset(2, 2)).assign(0, Specialist.SCIENTIST)
    """

    def __init__(self, city: CityDetail):
        self.city = city
        self.changes: list[Change] = []

    def release(self, tile: TileOffset) -> "CityPlan":
        self.changes.append(Release(tile))
        return self

    def work(self, tile: TileOffset) -> "CityPlan":
        self.changes.append(Work(tile))
        return self

    def move(self, source: TileOffset, destination: TileOffset) -> "CityPlan":
        return self.release(source).work(destination)

    def assign(self, specialist: int, role: Specialist) -> "CityPlan":
        self.changes.append(Assign(specialist, role))
        return self

    def _walk(self) -> tuple[Arrangement, tuple[str, ...]]:
        worked = set(self.city.arrangement.worked)
        roles = list(self.city.arrangement.specialists)
        problems: list[str] = []
        for ch in self.changes:
            if isinstance(ch, Release):
                if ch.tile.is_center:
                    problems.append("the city's own tile is always worked and cannot be released")
                elif ch.tile not in worked:
                    problems.append(f"nobody works {ch.tile}")
                else:
                    worked.remove(ch.tile)
                    roles.append(Specialist.ENTERTAINER)
            elif isinstance(ch, Work):
                if ch.tile.is_center or ch.tile in worked:
                    problems.append(f"{ch.tile} is already worked")
                elif self.city.tile(ch.tile).terrain is None:
                    problems.append(f"{ch.tile} is unexplored land")
                elif not roles:
                    problems.append(f"no free citizen to put on {ch.tile}; release someone first")
                else:
                    roles.pop()                  # the GUI takes the last specialist
                    worked.add(ch.tile)
            else:
                if not 0 <= ch.specialist < len(roles):
                    problems.append(f"there is no specialist number {ch.specialist}")
                elif ch.role is not Specialist.ENTERTAINER and self.city.size < SPECIALIST_SIZE:
                    problems.append("taxmen and scientists require a city of size 5 or more")
                else:
                    roles[ch.specialist] = ch.role
        return Arrangement(frozenset(worked), tuple(roles)), tuple(problems)

    @property
    def target(self) -> Arrangement:
        """The arrangement the plan leads to."""
        return self._walk()[0]

    @property
    def problems(self) -> tuple[str, ...]:
        """Errors visible already now. Empty = the plan is feasible as far as the city window shows."""
        return self._walk()[1]

    def __repr__(self) -> str:
        return f"CityPlan({self.city.name}: {', '.join(map(str, self.changes)) or 'no changes'})"


@dataclass(frozen=True)
class Outcome(_Outcome[CityDetail]):
    """The result of a city plan: the city before and after, and how the totals changed. `evicted` holds the tiles
    the undo could not put a citizen back on because a foreign unit stepped onto them meanwhile (`bars_tile`): the
    city stands as `before` without them, an entertainer at the end of the specialists in each one's place."""
    evicted: tuple[TileOffset, ...] = ()

    @property
    def delta(self) -> dict[str, int]:
        """How the totals changed, e.g. {"food_surplus": -2, "science": +3}."""
        out = {}
        for name in CityTotals.__dataclass_fields__:
            a, b = getattr(self.before.totals, name), getattr(self.after.totals, name)
            if a is not None and b is not None and a != b:
                out[name] = b - a
        return out


# ----------------------------------------------------------------------------- execution

_CITIES, _CITY_SIZE = 0x64F340, 0x58
FACES_SHOWN = 2                     # a foreign city record's number while the bot server hands out its citizens row
_CITY_TOTAL_SHIELDS = 0x51            # what the game has worked out, before the window has redrawn it
_SPIRAL_DX, _SPIRAL_DY = 0x628370, 0x6283A0
_CITY_SPRITES, _SPRITE_RESOURCE_MAP, _SPRITE_CITIZEN = 0x6A9490, 1, 2
_SPRITE_SUPPORTED_UNIT = 6
_SPRITE_PRESENT_UNIT = 3
_SPRITE_IMPROVEMENT_ROW = 4                  # 3 = unit present (units.py), 6 = supported unit (index = the unit's id)
_TOTAL_LABELS: dict[str, str] = {Line.FOOD: "food", Line.SURPLUS: "food_surplus", Line.HUNGER: "food_surplus",
                                 Line.TRADE: "trade", Line.CORRUPTION: "corruption", Line.TAX: "tax",
                                 Line.LUX: "luxury", Line.SCI: "science", Line.SUPPORT: "support",
                                 Line.PRODUCTION: "production", Line.SHORTAGE: "production_shortage"}


def _arrangement_holds(planned: Arrangement, seen: Arrangement, size: int) -> bool:
    """Whether the city still stands as the plan's snapshot read it: the same tiles, and each specialist as it was
    (`role_holds` - in a city under SPECIALIST_SIZE an evaluation that took a taxman onto the land leaves an
    entertainer in its place, and the plan read before it still holds)."""
    return (planned.worked == seen.worked and len(planned.specialists) == len(seen.specialists)
            and all(role_holds(w, r, size) for w, r in zip(planned.specialists, seen.specialists)))


class CityGovernor:
    """Reads and changes cities' arrangement through the city window – the same clicks a human makes."""

    def __init__(self, player: "Player"):
        self._p = player
        self._spiral: tuple[TileOffset, ...] | None = None

    # --- read ---------------------------------------------------------------
    @action(ActionKind.CITY_INSPECT)
    def inspect(self, city: CityRef, with_commerce: bool = False, at: "Position | None" = None) -> CityDetail:
        """Opens the city window (unless it already shows the city) and reads it.

        The trade rows - what the city supplies, what it demands, its routes - are written by the Info panel, and
        the window keeps whichever panel was last chosen. `with_commerce` asks for that panel, so `commerce` is
        what was wanted rather than what happened to be showing. `city` is the city's tile, a snapshot of it or its
        name (`world.CityRef`); `at` names the city by its tile where a name is given that two of ours share."""
        target, screen = self._p.city_shown(city, at)
        if not (screen is not None and screen.city is not None and screen.city.index == target.index):
            if screen:
                self._p.city_button(Line.EXIT, screen)
                if screen.window is not None:
                    self._p.wait_gone(screen.window.hwnd)
            screen = self._p.open_city(Position(target.x, target.y))
        assert screen.city is not None and screen.window is not None   # guaranteed by the condition above and by open_city() respectively
        window = screen.window
        if with_commerce:
            detail = self._read(screen.city.index, window)
            if detail.commerce is not None:
                return detail                              # the panel was already up
            self._p.city_button(Line.INFO, screen)
            # the same window drawn anew: its text read again, not every window listed for it
            shown = self._p._settle(lambda: parse_commerce([e["text"] for e in window.again().texts]) is not None)
            window = window.again() if shown else self._window()     # not shown: is the window still there?
        return self._read(screen.city.index, window)

    def commerce(self, city: CityRef) -> Commerce | None:
        """What the city supplies and demands, and its trade routes - asking for the Info panel if need be."""
        return self.inspect(city, with_commerce=True).commerce

    def _window(self) -> "GameWindow":
        """The city window as it stands - the window alone, not the city it shows (`city_screen` reads its record
        too: three reads more each of the ~1,600 looks of a late turn)."""
        window = self._p.window("city")
        if window is None:
            raise Civ2Error("the city window is not open")
        return window

    def improvements(self, city: CityRef) -> tuple[ImprovementType, ...]:
        """The city's buildings and wonders, as the "City Improvements" list shows them."""
        self.inspect(city)
        return self.improvements_shown()

    def citizens_shown(self) -> tuple[int, int] | None:
        """The happy and unhappy citizens of whatever city window is open - a foreign one an agent is investigating
        among them: the citizens row's faces (the bot server hands a foreign city's counts out only while the window
        shows it). None: nothing read."""
        from .player import CITY_WINDOW_ADDR, CITY_WINDOW_CITY_INDEX
        try:
            (idx,) = struct.unpack("<i", self._p.client.read(CITY_WINDOW_ADDR + CITY_WINDOW_CITY_INDEX, 4))
            if not 0 <= idx < 256:
                return None
            raw = self._p.client.read(_CITIES + idx * _CITY_SIZE, _CITY_SIZE)
        except Civ2Error:
            return None
        number = struct.unpack_from("<i", raw, 0x54)[0]
        if not number or (raw[8] != self._p._raw.game().human_civ and number != FACES_SHOWN):
            return None                                 # no city there, or a foreign city's faces withheld
        return raw[0x52], raw[0x53]

    def improvements_shown(self) -> tuple[ImprovementType, ...]:
        """The same, from whatever city window is open - a foreign one an agent is investigating among them (a row
        the rules do not name is left out)."""
        rules = self._p.rulebook
        return tuple(i for row in self._improvement_rows() if (i := rules.improvement_type(row)) is not None)

    def _improvement_rows(self) -> tuple[str, ...]:
        """The same, from whatever city window is open - a foreign one an agent is investigating among them. The
        list holds nine rows; the rest are read by dragging the scrollbar, one page at a time (the position is
        restored afterwards)."""
        rows = sorted((s for s in self._sprites() if s[4] == _SPRITE_IMPROVEMENT_ROW), key=lambda s: s[5])
        if not rows:
            return ()
        left, right = rows[0][0], rows[0][2]

        def visible() -> dict[int, str]:
            window = self._window()
            out = {}
            for e in window.texts:
                row = next((r[5] for r in rows if left <= e["x"] < right and r[1] - 4 <= e["y"] < r[3] - 4), None)
                if row is not None and row not in out:
                    out[row] = e["text"]
            return out

        bar = next((c for c in self._window().controls if c.kind is ControlKind.SCROLLBAR), None)
        if bar is None:
            return tuple(t for _, t in sorted(visible().items()))
        start, low, high = self._p.scrollbar(bar)
        found: dict[int, str] = {}
        for position in range(low, high + 1, len(rows)):
            if self._p.scrollbar(bar)[0] != position:
                self._p.scroll(bar, position)
            found.update({position + row: text for row, text in visible().items()})
        if self._p.scrollbar(bar)[0] != start:
            self._p.scroll(bar, start)
        return tuple(text for _, text in sorted(found.items()))

    @action(ActionKind.CITY_IMPROVEMENT_CLICK)
    def click_improvement(self, city: CityRef, improvement: ImprovementType) -> None:
        """Clicks a row in the City Improvements list (scrolling it into view first) – that is how one sells a
        building in the GUI. The game responds with a question; see Foreman.sale_offer/sell."""
        self.inspect(city)
        built = self._improvement_rows()
        if improvement.name not in built:
            raise PlanRejected(f"{self._p.own_city(city).name} has no {improvement}: {list(built)}")
        index = built.index(improvement.name)
        rows = sorted((s for s in self._sprites() if s[4] == _SPRITE_IMPROVEMENT_ROW), key=lambda s: s[5])
        bar = next((c for c in self._window().controls if c.kind is ControlKind.SCROLLBAR), None)
        position = 0
        if bar is not None:
            _, low, high = self._p.scrollbar(bar)
            position = max(low, min(high, index - len(rows) + 1)) if index >= len(rows) else low
            if self._p.scrollbar(bar)[0] != position:
                self._p.scroll(bar, position)
        row = rows[index - position]
        self._p.click_in(self._window(), (row[0] + row[2]) // 2, (row[1] + row[3]) // 2)

    @action(ActionKind.CITY_RENAME)
    def rename(self, city: CityRef, new_name: str, at: "Position | None" = None) -> None:
        """The city window's Rename button. The city window is left open on the renamed city. Two of ours sharing a
        name is the usual reason to rename one: give its tile (or `at` with the name)."""
        self.inspect(city, at=at)
        self._p.city_button(Line.RENAME)
        try:
            self._p._wait_dialog(Section.RENAMECITY)
        except QuestionPending:
            raise
        except Civ2Error:                            # the press went unheard (api_test at a load of 25): once more
            self._p.city_button(Line.RENAME)
            self._p._wait_dialog(Section.RENAMECITY)
        self._p.answer(text=new_name)
        if not self._until_named(new_name):
            raise PlanRejected(f"the city is still not named {new_name!r} (name too long?)")

    def _until_named(self, name: str, timeout: float = 3.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if any(c.name == name for c in self._p.view.my_cities()):
                return True
            time.sleep(0.05)
        return False

    @action(ActionKind.CITY_BROWSE)
    def browse(self, forward: bool = True) -> str:
        """The arrows in the city window: the next (or previous) own city. Returns the name of the city now shown."""
        screen = self._p.city_screen()
        if screen is None or screen.window is None or screen.city is None:
            raise PlanRejected("the city window is not open")
        before = screen.city.name
        arrows = sorted((c for c in screen.window.controls if not c.label and c.kind is ControlKind.BUTTON and c.rect[1] > 300),
                        key=lambda c: c.rect[1])
        if len(arrows) < 2:
            raise Civ2Error("cannot find the city window's arrows")
        self._p.client.click(arrows[0 if forward else 1].hwnd)       # the upper arrow = next city
        end = time.time() + 3
        while time.time() < end:
            now = self._p.city_screen()
            if now and now.city and now.city.name != before:
                return now.city.name
            time.sleep(0.05)
        return before                                                # only one city

    def present_unit_options(self, unit: "Unit") -> tuple[str, ...]:
        """The options the game offers for a unit present in an own city (click on the icon under Units Present):
        "Clear orders.", "Sleep / Board next ship.", "Fortify.", "Support From This City.", "Disband",
        "Activate Unit." ... – which exist depends on the unit's state. The window shows at most 18 units."""
        options = self._present_unit_dialog(unit)
        self._p.answer(button=Line.CANCEL)
        self._p.wait_dialog_gone()
        return options

    @action(ActionKind.CITY_UNIT_ORDER)
    def order_present_unit(self, unit: "Unit", option: str) -> None:
        options = self._present_unit_dialog(unit)
        if option not in options:
            self._p.answer(button=Line.CANCEL)
            raise PlanRejected(f"{option!r} is not offered for {unit.kind} #{unit.id}: {list(options)}")
        self._p.answer(option=option)
        self._p.wait_dialog_gone()

    def _present_unit_dialog(self, unit: "Unit") -> tuple[str, ...]:
        city = next((c for c in self._p.view.my_cities() if (c.x, c.y) == (unit.position.x, unit.position.y)), None)
        if city is None:
            raise PlanRejected(f"{unit.kind} #{unit.id} is not in an own city")
        order = self._p.units._stack_order(unit.position)
        if unit.id not in order or order.index(unit.id) >= 18:
            raise PlanRejected(f"{unit.kind} #{unit.id} is not shown among the city's units (the window holds 18)")
        self.inspect(Position(city.x, city.y))
        area = next((s for s in self._sprites() if s[4] == _SPRITE_PRESENT_UNIT and s[5] == order.index(unit.id)), None)
        if area is None:
            raise Civ2Error("cannot find the unit's icon in the city window")
        self._p.click_in(self._window(), (area[0] + area[2]) // 2, (area[1] + area[3]) // 2)
        return tuple(self._p._wait_dialog(Section.UNITOPTIONS).options)

    @action(ActionKind.CITY_RECALL)
    def recall(self, unit: "Unit") -> None:
        """Orders a supported unit home from the home city's window (the icon under Units Supported →
        "Order unit to return home."). The window shows at most eight supported units."""
        if unit.home_city is None:
            raise PlanRejected(f"{unit.kind} #{unit.id} has no home city")
        self.inspect(unit.home_city)
        area = next((s for s in self._sprites() if s[4] == _SPRITE_SUPPORTED_UNIT and s[5] == unit.id), None)
        if area is None:
            raise PlanRejected(f"{unit.kind} #{unit.id} is not shown among the units supported by {unit.home_city_name}")
        self._p.click_in(self._window(), (area[0] + area[2]) // 2, (area[1] + area[3]) // 2)
        self._p._wait_dialog(Section.CHILDCLICK)
        self._p.answer(option=Line.ORDER_UNIT_TO_RETURN_HOME)
        self._p.wait_dialog_gone()

    def _offsets(self) -> tuple[TileOffset, ...]:
        if self._spiral is None:
            c = self._p.client
            dx, dy = struct.unpack("<21b", c.read(_SPIRAL_DX, 21)), struct.unpack("<21b", c.read(_SPIRAL_DY, 21))
            self._spiral = tuple(TileOffset(a, b) for a, b in zip(dx, dy))
        return self._spiral

    def _arrangement(self, index: int) -> tuple[frozenset[TileOffset], tuple[Specialist, ...], bytes]:
        raw = self._p.client.read(_CITIES + index * _CITY_SIZE, _CITY_SIZE)
        (roles,), (workers,) = struct.unpack_from("<I", raw, 0x16), struct.unpack_from("<I", raw, 0x30)
        worked = frozenset(o for i, o in enumerate(self._offsets()) if workers >> i & 1 and not o.is_center)
        idle = workers >> 26
        return worked, tuple(Specialist((roles >> 2 * i) & 3 or 1) for i in range(idle)), raw

    def _happiness(self, working: int) -> Happiness | None:
        """The Happy panel's rows for the city the window shows. The game keeps them in one scratch structure, and
        the bot server hands out only what it computed for a city of ours, and only while that city is on screen -
        so a refusal here means the reckoning is not ours to read, not that something went wrong."""
        try:
            return parse_happiness(self._p.client.read(CITY_GLOBALS, CITY_GLOBALS_SIZE), working)
        except Civ2Error:
            return None

    def _read(self, index: int, window: "GameWindow") -> CityDetail:
        with self._p._raw.snapshot():               # one look: the game record and the map read once
            return self._read_once(index, window)

    def _read_once(self, index: int, window: "GameWindow") -> CityDetail:
        worked, roles, raw = self._arrangement(index)
        x, y = struct.unpack_from("<hh", raw, 0)
        size, happy, unhappy = struct.unpack_from("<b", raw, 9)[0], raw[0x52], raw[0x53]
        name = raw[0x20:0x30].split(b"\0", 1)[0].decode("cp1252", "replace")
        width, _ = self._p.view.map_size()
        offsets = sorted(self._offsets())
        # the city's own tiles only: the whole known world made for each city read was most of a turn's processor
        known = self._p.view.known_tiles(((x + o.dx) % width, y + o.dy) for o in offsets)
        drawn = self._foreign_units_on(x, y)
        allied = self._allies() if drawn else frozenset()
        tiles = []
        for o in offsets:
            tx, ty = (x + o.dx) % width, y + o.dy
            t = known.get((tx, ty))
            terrain = Terrain(_L.TERRAIN[t.terrain]) if t and t.terrain < len(_L.TERRAIN) else None
            barred = any(bars_tile(self._p.rulebook.unit_of(u.type), terrain is not None and terrain.is_land,
                                   u.owner in allied) for u in drawn.get(o, ()))
            tiles.append(CityTile(o, tx, ty, terrain, bool(t and t.river),
                                  decode_improvements(t.features) if t else frozenset(), o.is_center or o in worked,
                                  t.special if t else 0, barred))
        working = size - len(roles)
        content = max(0, working - happy - unhappy)
        moods = [Mood.HAPPY] * happy + [Mood.CONTENT] * content + [Mood.UNHAPPY] * unhappy
        citizens = [Citizen(i, m, None) for i, m in enumerate(moods[:working])]
        citizens += [Citizen(working + i, None, r) for i, r in enumerate(roles)]
        return CityDetail(name, index, x, y, size, tuple(tiles), tuple(citizens),
                          self._totals(window), self._p.view.game().turn,
                          parse_commerce([e["text"] for e in sorted(window.texts, key=lambda e: e["y"])], self._p.town_lookup()),
                          self._happiness(working))

    def _foreign_units_on(self, x: int, y: int) -> dict[TileOffset, list["ForeignUnit"]]:
        """The foreign units the map draws on the tiles of the city at (x, y), by tile."""
        width, _ = self._p.view.map_size()
        out: dict[TileOffset, list[ForeignUnit]] = {}
        for u in self._p.view.visible_units():
            dx, dy = (u.x - x + width // 2) % width - width // 2, u.y - y
            if (dx + dy) % 2 == 0 and abs(dx) <= 3 and abs(dy) <= 3 and abs(dx) + abs(dy) <= 4 and (dx, dy) != (0, 0):
                out.setdefault(TileOffset(dx, dy), []).append(u)
        return out

    def _barred_now(self, city: CityDetail, tile: TileOffset) -> bool:
        """Whether a foreign unit the map draws now keeps citizens off the city's tile (`bars_tile`)."""
        land = city.tile(tile).terrain
        drawn = self._foreign_units_on(city.x, city.y).get(tile, ())
        allied = self._allies() if drawn else frozenset()
        return any(bars_tile(self._p.rulebook.unit_of(u.type), land is not None and land.is_land, u.owner in allied)
                   for u in drawn)

    def _allies(self) -> frozenset[int]:
        """The peoples we are allied with, as the Foreign Minister lists the treaties: their units bar no tile."""
        return frozenset(f.index for f in self._p.view.foreign_civs()
                         if Treaty.ALLIANCE in {Treaty(t) for t in f.treaties})

    def _settled_totals(self, index: int, timeout: float = 1.0) -> CityTotals:
        """The totals once the window has caught up with the arrangement.

        The game works the city out the moment a citizen moves, but the window repaints a little later, and the text
        is all there is to read. The record the game keeps says what the answer must be: read the window until its
        shields agree with it. That is a question with an answer, rather than a guess at how long a repaint takes."""
        end = time.time() + timeout
        window = self._window()                      # listing the windows is a synchronisation point with the game
        while True:
            totals = self._totals(window)
            wanted = self._p.client.read(_CITIES + index * _CITY_SIZE + _CITY_TOTAL_SHIELDS, 1)[0]
            if totals.shields == wanted or time.time() >= end:
                return totals
            time.sleep(0.03)
            # the window's text alone read again: listing every window and reading the city for each look was six
            # commands where one does; a window gone meanwhile shows no text, and the listing then says so
            window = window.again()
            if not window.texts:
                window = self._window()

    @staticmethod
    def _totals(window: "GameWindow") -> CityTotals:
        values: dict[str, int] = {}
        for e in window.texts:
            label, sep, number = e["text"].rpartition(":")
            key = _TOTAL_LABELS.get(label.split("%")[-1].strip())
            if sep and key and number.strip().lstrip("-").isdigit():
                values[key] = -int(number) if label.strip() == Line.HUNGER else int(number)
        return CityTotals(**values)

    # --- click ----------------------------------------------------------------
    def _sprites(self) -> Iterator[tuple[int, int, int, int, int, int]]:
        raw = self._p.client.read(_CITY_SPRITES, 200 * 24 + 4)
        for i in range(min(200, struct.unpack_from("<i", raw, 4800)[0])):
            yield struct.unpack_from("<6i", raw, i * 24)

    # A click in the city window is answered by the game's thread handling it: the citizen moves, or the tile cannot
    # be worked (another city's citizen or an enemy on it) and nothing moves. `click_in(..., wait=)` returns once the
    # click is handled, so the arrangement is read once - with a bot server that cannot say, it is polled until the
    # change shows or the same time is up (half the clicks of a turn's arrangements asked for a tile the game would
    # not give, and each stood its full second).
    CLICK_WAIT = 1.0                                     # a tile to take or release
    RELEASE_WAIT = 2.0                                   # the game redraws the whole window when a citizen leaves the land

    def _resource_map(self) -> tuple[int, int, int, int]:
        """Where the window draws the city's tiles (x1, y1, x2, y2): it stays put while the window stands."""
        x1, y1, x2, y2, *_ = next(s for s in self._sprites() if s[4] == _SPRITE_RESOURCE_MAP)
        return x1, y1, x2, y2

    def _click_tile(self, window: "GameWindow", o: TileOffset, wait: float = CLICK_WAIT,
                    area: tuple[int, int, int, int] | None = None) -> bool | None:
        x1, y1, x2, y2 = area or self._resource_map()
        tw, th = (x2 - x1) // 4, (y2 - y1) // 4
        return self._p.click_in(window, x1 + (o.dx + 3) * tw // 2 + tw // 2, y1 + (o.dy + 3) * th // 2 + th // 2, wait=wait)

    def _click_citizen(self, window: "GameWindow", index: int, wait: float = CLICK_WAIT) -> bool | None:
        x1, y1, x2, y2, *_ = next(s for s in self._sprites() if s[4] == _SPRITE_CITIZEN and s[5] == index)
        return self._p.click_in(window, (x1 + x2) // 2, (y1 + y2) // 2, wait=wait)

    def _until(self, index: int, done: Callable[..., bool], timeout: float = RELEASE_WAIT,
               handled: bool | None = None) -> bool:
        """Whether the arrangement satisfies `done` once the click is handled: read once where the bot server said
        the click was handled (True) or not within the wait (False - the game is busy, and polling the same time over
        would find the same), polled up to `timeout` where it does not say (None)."""
        return self._until_seen(index, done, timeout, handled)[0]

    def _until_seen(self, index: int, done: Callable[..., bool], timeout: float = RELEASE_WAIT,
                    handled: bool | None = None) -> tuple[bool, tuple[frozenset[TileOffset], tuple[Specialist, ...]]]:
        """`_until`, and the arrangement it read last - the city as the click left it, for the next step to go on
        from rather than reading it again."""
        if handled is not None:
            worked, roles, _ = self._arrangement(index)
            return done(worked, roles), (worked, roles)
        end = time.time() + timeout
        while True:
            worked, roles, _ = self._arrangement(index)
            if done(worked, roles):
                return True, (worked, roles)
            if time.time() >= end:
                return False, (worked, roles)
            time.sleep(0.03)

    def _arrange(self, index: int, size: int, target: Arrangement) -> CityStop | None:
        """Drives the city window to `target`. Returns None, or what did not work (typed)."""
        window = self._window()
        worked, roles, _ = self._arrangement(index)
        # each step goes on from the arrangement the last click's answer was read from, and the tiles are clicked
        # where the window drew them at the first: the record and the window's sprites read again before every click
        # were a third of a city visit's reads
        seen = (worked, roles)
        area: tuple[int, int, int, int] | None = None
        for o in sorted(worked - target.worked):
            area = area or self._resource_map()
            handled = self._click_tile(window, o, wait=self.RELEASE_WAIT, area=area)
            ok, seen = self._until_seen(index, lambda w, r, o=o: o not in w, handled=handled)
            if not ok:
                return NotReleased(o)
        for o in sorted(target.worked - worked):
            if not seen[1]:
                return NoFreeCitizen(o)                  # a click now would make the game rearrange everything
            area = area or self._resource_map()
            handled = self._click_tile(window, o, area=area)
            ok, seen = self._until_seen(index, lambda w, r, o=o: o in w, timeout=self.CLICK_WAIT, handled=handled)
            if not ok:
                return TileTaken(o)
        for i, role in enumerate(target.specialists):
            for _ in range(3):
                current = seen[1]
                if i >= len(current):
                    return SpecialistRefused(i, None)
                if role_holds(role, current[i], size):
                    break
                handled = self._click_citizen(window, size - len(current) + i)
                ok, seen = self._until_seen(index, lambda w, r, i=i, c=current[i]: i < len(r) and r[i] is not c,
                                            timeout=self.CLICK_WAIT, handled=handled)
                if not ok:
                    return SpecialistRefused(i, role)
            else:
                return SpecialistRefused(i, role)
        worked, roles = seen
        if worked != target.worked or not roles_hold(target.specialists, roles, size):
            return Mismatch()
        return None

    # --- plans ----------------------------------------------------------------
    def _run(self, plan: CityPlan, keep_if: "Callable[[Outcome], bool]", trial: bool) -> Outcome:
        if plan.problems:
            raise PlanRejected("; ".join(plan.problems))
        before = self.inspect(plan.city.position)
        if not _arrangement_holds(plan.city.arrangement, before.arrangement, before.size) or before.size != plan.city.size:
            raise StaleSnapshot(f"{plan.city.name}: the state changed between reading and acting; read again")
        stale = sorted({t.offset for t in before.stale_tiles} - plan.target.worked)
        if trial and stale:
            return Outcome(before, before, committed=False, why=StaleWorker(stale[0]))   # nothing clicked
        try:
            failure = self._arrange(before.index, before.size, plan.target)
        except QuestionPending:
            # a question of the game's came up in the middle (a city's report, an emissary): nothing can be clicked
            # under it, so the city stands as the game left it, and the caller answers the question first
            from .turn import Attention, situation_of
            return Outcome(before, before, committed=False, by=situation_of(self._p, Attention.DECISION))
        self._settled_totals(before.index)                   # the window catches up with the arrangement
        after = self._read(before.index, self._window())
        keep = not failure and keep_if(Outcome(before, after, committed=True))
        evicted: tuple[TileOffset, ...] = ()
        if not keep:
            evicted, undo = self._restore(before)
            if isinstance(undo, (NotReleased, NoFreeCitizen, TileTaken)) \
                    or (isinstance(undo, SpecialistRefused) and undo.role is None):
                # a tile the undo could not release or take back, a specialist gone: the game's pass through the city
                # went over the plan (L132, b081 s2) - its own arrangement stands; what the undo stood on is recorded
                _log.debug(ApiTopic.CITY, f"{plan.city.name}: the undo met the game's arrangement ({undo}; "
                                          f"{self._restore_context(before, failure, undo)})", city=plan.city.name)
                return Outcome(before, before, committed=False, why=ChangedByGame(undo, failure), evicted=evicted)
            if undo:
                raise Civ2Error(f"{plan.city.name}: could not restore the arrangement ({undo}; "
                                f"{self._restore_context(before, failure, undo)})")
        return Outcome(before, after if not failure else before, committed=keep, why=failure, evicted=evicted)

    def _restore(self, before: CityDetail) -> tuple[tuple[TileOffset, ...], CityStop | None]:
        """Puts the city back as `before` read it. A tile it worked that a foreign unit has stepped onto since
        (`bars_tile`; another player's move, which in our game leaves the worker where it stood) the game will not
        give back: its citizen stays an entertainer, as the game makes one where it moves the worker itself. Returns
        those tiles, and what else stopped the undo."""
        target, evicted = before.arrangement, list[TileOffset]()
        while True:
            undo = self._arrange(before.index, before.size, target)
            if not (isinstance(undo, TileTaken) and undo.tile in target.worked and self._barred_now(before, undo.tile)):
                return tuple(evicted), undo
            evicted.append(undo.tile)
            target = Arrangement(target.worked - {undo.tile}, target.specialists + (Specialist.ENTERTAINER,))

    def _restore_context(self, before: CityDetail, failure: CityStop | None, undo: CityStop) -> str:
        """What a failed undo stood on, for the log: the citizens the record held before against the size (a record
        that does not add up loses a citizen to a release), the plan's own stop, the city as the undo left it, and
        the units the map shows on a tile the game would not give back."""
        worked, roles, _ = self._arrangement(before.index)
        a = before.arrangement
        parts = [f"size {before.size}, before {len(a.worked)} worked + {len(a.specialists)} specialists, "
                 f"now {len(worked)} + {len(roles)}", f"the plan {failure or 'done'}"]
        if isinstance(undo, TileTaken):
            width, _ = self._p.view.map_size()
            at = ((before.x + undo.tile.dx) % width, before.y + undo.tile.dy)
            units = [u for u in self._p.view.visible_units() if (u.x, u.y) == at]
            parts.append(f"foreign units on it {[(u.owner, u.type) for u in units]}" if units else "no foreign unit on it")
        return ", ".join(parts)

    @action(ActionKind.CITY_ARRANGE)
    def attempt(self, plan: CityPlan, keep_if: "Callable[[Outcome], bool]") -> Outcome:
        """Carries the plan out, reads the result, and keeps it where `keep_if` says so - else puts everything back.
        One arrangement less than `evaluate` followed by `commit`: each takes a click per tile and the game's answer
        to it (a turn of forty cities spent a minute arranging, half of it twice over). `committed` says which. A
        trial, as `evaluate`: a plan that releases a stale tile is not made (`StaleWorker`)."""
        return self._run(plan, keep_if, trial=True)

    @action(ActionKind.CITY_EVALUATE)
    def evaluate(self, plan: CityPlan) -> Outcome:
        """Tries the plan in the city window, reads the result and puts everything back - as far as the game lets a
        player: in a city under SPECIALIST_SIZE a taxman or scientist the plan took onto the land comes back an
        entertainer (`role_holds`). A plan that releases a tile worked under a foreign unit could not be put back, so
        it is not tried: `stopped` with `why` `StaleWorker`, nothing clicked. A tile a foreign unit steps onto during
        the trial stays lost (`Outcome.evicted`)."""
        return self._run(plan, lambda outcome: False, trial=True)

    @action(ActionKind.CITY_ARRANGE)
    def commit(self, plan: CityPlan) -> Outcome:
        """Commits the plan. Atomic: a step the game would not take puts the city back and the outcome says why
        (`stopped`, `why` a CityStop); a question in the middle ends it `interrupted` (`by`). A stale tile it
        releases (`CityDetail.stale_tiles`) is gone for good, also when a later step puts the rest back."""
        return self._run(plan, lambda outcome: True, trial=False)

    @action(ActionKind.CITY_AUTO_ARRANGE)
    def auto_arrange(self, city: CityRef) -> Outcome:
        """Lets the game arrange the citizens itself (click on the city's own tile). The result cannot be
        predicted, so there is no plan for it – read the outcome."""
        before = self.inspect(city)
        self._click_tile(self._window(), CENTER)
        time.sleep(0.1)                                  # a moment for the click to arrive ...
        self._p.client.settled(100, 3.0)                 # ... and then until the game has finished arranging
        return Outcome(before, self._read(before.index, self._window()), committed=True)

    def survey(self, ref: CityRef) -> dict[TileOffset, TileYield]:
        """Measures what each tile yields by letting a citizen try them one by one – the only way
        the game offers to learn the yield of a tile that is not worked. The city is left untouched, as far as the
        game lets it be: a tile worked under a foreign unit (`CityDetail.stale_tiles`) is not tried, nor a free one
        a foreign unit bars, and a worked tile a foreign unit steps onto meanwhile is left to an entertainer."""
        city = self.inspect(ref)
        original = city.arrangement
        stale = {t.offset for t in city.stale_tiles}
        window = self._window()
        borrowed: TileOffset | None = None
        if not original.specialists:
            if not original.worked - stale:
                return {}
            borrowed = sorted(original.worked - stale)[0]
            self._arrange(city.index, city.size, replace(original, worked=original.worked - {borrowed},
                                                          specialists=(Specialist.ENTERTAINER,)))
        def totals() -> CityTotals:
            return self._settled_totals(city.index)
        base, out = totals(), {}
        idle_arrangement = self._arrangement(city.index)
        for tile in [t for t in city.tiles if not t.is_center and t.terrain is not None and not t.barred]:
            if tile.offset in idle_arrangement[0]:
                continue                                      # worked by some other citizen: measured below
            handled = self._click_tile(window, tile.offset)
            if not self._until(city.index, lambda w, r, o=tile.offset: o in w, timeout=self.CLICK_WAIT, handled=handled):
                continue                                      # occupied tile
            now = totals()
            out[tile.offset] = TileYield((now.food_surplus or 0) - (base.food_surplus or 0), (now.shields or 0) - (base.shields or 0),
                                         (now.trade or 0) - (base.trade or 0))
            handled = self._click_tile(window, tile.offset, wait=self.RELEASE_WAIT)
            self._until(city.index, lambda w, r, o=tile.offset: o not in w, handled=handled)
        for o in sorted(idle_arrangement[0] - stale):         # already worked tiles: release, measure the difference, restore
            handled = self._click_tile(window, o, wait=self.RELEASE_WAIT)
            if self._until(city.index, lambda w, r, o=o: o not in w, handled=handled):
                now = totals()
                out[o] = TileYield((base.food_surplus or 0) - (now.food_surplus or 0), (base.shields or 0) - (now.shields or 0),
                                   (base.trade or 0) - (now.trade or 0))
                handled = self._click_tile(window, o)
                self._until(city.index, lambda w, r, o=o: o in w, timeout=self.CLICK_WAIT, handled=handled)
        _, undo = self._restore(city)
        if undo:
            raise Civ2Error(f"{city.name}: could not restore the arrangement after the survey ({undo})")
        return out
