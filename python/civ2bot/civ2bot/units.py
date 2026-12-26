"""Units: the unit awaiting orders, which orders it can get, and plans of moves and orders.

Movement and orders cannot be undone, and every move can change the state (battle, hut, new dialog).
A UnitPlan is therefore run step by step and stops at the first obstacle; Progress says how far it got.
"""
from __future__ import annotations

import re
import time
from enum import Enum
from dataclasses import dataclass, field, replace
from fractions import Fraction
from collections.abc import Sequence
from typing import TYPE_CHECKING, Callable

from . import logs
from .logs import ActionKind, action
from .client import MAP_GATE_BUSY, MAP_GATE_HANDLING, MAP_GATE_MODAL, Civ2Error, MapXY, NotOnScreen, StaleDialog
from .plans import DecisionPending, NoMovesLeft, NotActivated, NotPickable, NotBeside, PlanRejected, Progress, StaleSnapshot
from .questions import Delivery as Delivery
from .rulebook import Ability, UnitRole, Domain, UnitType
from .world import (CITY_PRESENT_ICONS as CITY_PRESENT_ICONS, STACK_DIALOG_ROWS as STACK_DIALOG_ROWS, CityRef,
                    Direction, Improvement, Position, Terrain, Unit, UnitOrders, World, city_position, decode_improvements,
                    stack_orders, stack_shown)
from .words import Fit, Line, Phrase, Section, game_words

_log = logs.Log(logs.Stream.API, logs.ApiTopic)   # the first dragged Go To refused after one taken

if TYPE_CHECKING:
    from .decisions import Decision
    from .player import Dialog
    from .player import Player
    from .raw import City as RawCity


@game_words(Fit.LINE)
class UnitAction(Enum):
    """What the Orders menu offers a unit, named by what it does rather than by the menu's words.

    The value is the game's label (MENU.TXT, and LABELS.TXT for the rewritten lines). The game rewrites some lines for
    the unit and its tile - "Join City" where "Build New City" would stand, "Build RR Track" on a road, "Improve
    Farmland" on irrigated land - and each rewrite is an
    action of its own, since it does something else. A line with a terrain in it ("Transform to Hills") is known by
    its beginning. The Irrigate and Mine keys' lines on a terrain they change rather than improve ("Change to Forest"
    on grassland, LABELS.TXT) are CHANGE_TERRAIN; a jungle offers two of them, one per key, so such a line is
    ordered by its whole label (`terrain_change`). What has no name here (a scenario's own orders) is still offered,
    by its label: `ActiveUnit.can` and `UnitPlan.order` take the label as well."""
    FOUND_CITY = "Build New City"
    JOIN_CITY = "Join City"
    BUILD_ROAD = "Build Road"
    BUILD_RAILROAD = "Build RR Track"
    IRRIGATE = "Build Irrigation"
    BUILD_FARMLAND = "Improve Farmland"
    MINE = "Build Mines"
    TRANSFORM = "Transform to"                   # "Transform to Hills": the line begins so
    CHANGE_TERRAIN = "Change to"                 # "Change to Forest" (Irrigate or Mine key): the line begins so
    BUILD_AIRBASE = "Build Airbase"
    BUILD_FORTRESS = "Build Fortress"
    AUTOMATE = "Automate Settler"
    CLEAN_POLLUTION = "Clean Up Pollution"
    PILLAGE = "Pillage"
    UNLOAD = "Unload"
    GO_TO = "Go To"                              # these three need a target: UnitPlan.go_to, paradrop, airlift
    PARADROP = "Paradrop"
    AIRLIFT = "Airlift"
    GO_HOME = "Go Home To Nearest City"          # not in MENU.TXT: the game adds it for a unit away from home
    SET_HOME_CITY = "Set Home City"
    FORTIFY = "Fortify"
    SLEEP = "Sleep"
    DISBAND = "Disband"
    ACTIVATE = "Activate Unit"
    WAIT = "Wait"
    SKIP_TURN = "Skip Turn"

    def offered_as(self, label: str) -> bool:
        """Whether a line of the Orders menu is this action."""
        return label.startswith(self.value) if self in _BY_BEGINNING else label == self.value

    @staticmethod
    def of(label: str) -> "UnitAction | None":
        """The action a line of the Orders menu is, or None where it has no name here."""
        return next((a for a in UnitAction if a.offered_as(label)), None)


_BY_BEGINNING = frozenset({UnitAction.TRANSFORM, UnitAction.CHANGE_TERRAIN})   # the lines that end in a terrain


def terrain_change(terrain: Terrain) -> str:
    """The Orders menu's whole line that changes the tile to `terrain` by the Irrigate or Mine key ("Change to
    Forest"): the game completes CHANGE_TERRAIN with the terrain's name (the standard rules' names)."""
    return f"{UnitAction.CHANGE_TERRAIN.value} {terrain.value.capitalize()}"


def changed_to(label: str) -> Terrain | None:
    """The terrain a CHANGE_TERRAIN line of the Orders menu changes the tile to ("Change to Forest" → FOREST), None
    for another line or a name the standard rules do not have."""
    if not UnitAction.CHANGE_TERRAIN.offered_as(label):
        return None
    name = label[len(UnitAction.CHANGE_TERRAIN.value):].strip().lower()
    return next((t for t in Terrain if t.value == name), None)


#: the orders whose work, once on the tile, the game refuses to do again though its menu offers them
_DONE_BY = {UnitAction.MINE: Improvement.MINING}
SPENT_BY_ATTACK = Ability.DESTROYED_AFTER_ATTACK  # the rules' ability of a missile
CARRIES_AIR = Ability.CARRIES_AIR               # the rules' ability of a ship aircraft land on
#: the orders whose key, where the menu greys the line, brings up the rule and changes nothing
_ASKABLE = frozenset({UnitAction.FOUND_CITY, UnitAction.JOIN_CITY, UnitAction.BUILD_ROAD, UnitAction.BUILD_RAILROAD,
                      UnitAction.IRRIGATE, UnitAction.BUILD_FARMLAND, UnitAction.MINE, UnitAction.TRANSFORM,
                      UnitAction.BUILD_AIRBASE, UnitAction.BUILD_FORTRESS, UnitAction.CLEAN_POLLUTION,
                      UnitAction.AIRLIFT, UnitAction.PARADROP})
_NEEDS_TARGET = {UnitAction.GO_TO: "go_to", UnitAction.PARADROP: "paradrop", UnitAction.AIRLIFT: "airlift"}


@dataclass(frozen=True)
class Order:
    """An item in the Orders menu, with the game's own label for this particular unit and tile."""
    label: str                                   # "Build New City", "Change to Forest", "Fortify" ...
    shortcut: str

    @property
    def action(self) -> UnitAction | None:
        return UnitAction.of(self.label)


@dataclass(frozen=True)
class ActiveUnit:
    """The unit awaiting orders right now, and what it may do."""
    unit: Unit
    orders: tuple[Order, ...]
    turn: int
    moves_spent: int = field(default=0, repr=False)      # in thirds; compared to see that a move took effect
    moves_left: Fraction = Fraction(0)                   # the status panel's "Moves:" – "1", "2/3", "1 1/3" – as an exact number
    fuel_left: Fraction | None = None                    # an air unit's fuel, the "(24)" in "Moves: 12 (24)": the
                                                         # movement it has before it must be in a city or on a
                                                         # carrier. None for anything that does not run out of fuel.
    greyed: tuple[Order, ...] = field(default=(), repr=False)   # the menu's lines shown greyed for this unit and tile

    @property
    def whole_moves_left(self) -> int:
        """Whole moves left (the fraction does not count: with 2/3 left a move into rough terrain can fail)."""
        return int(self.moves_left)

    @property
    def actions(self) -> frozenset[UnitAction]:
        """What the Orders menu offers the unit right now, by name (lines without one are in `orders`)."""
        return frozenset(a for o in self.orders if (a := o.action) is not None)

    @property
    def terrain_changes(self) -> frozenset[Terrain]:
        """The terrains the Orders menu offers to change the unit's tile to by the Irrigate or Mine key (its
        "Change to ..." lines); each is ordered by `terrain_change(terrain)`."""
        return frozenset(t for o in self.orders if (t := changed_to(o.label)) is not None)

    def can(self, action: "UnitAction | str") -> bool:
        """Whether the Orders menu offers this - an action, or a line by its label."""
        return any(self._is(o, action) for o in self.orders)

    def label_of(self, action: "UnitAction | str") -> str | None:
        """The menu's own words for the action on this unit and tile ("Transform to Hills"), None if not offered."""
        return next((o.label for o in self.orders if self._is(o, action)), None)

    @staticmethod
    def _is(order: Order, action: "UnitAction | str") -> bool:
        return action.offered_as(order.label) if isinstance(action, UnitAction) else order.label == action


def parse_moves(text: str) -> "tuple[Fraction, Fraction | None]":
    """The status panel's "Moves:" line as numbers: what is left this turn, and an air unit's fuel.

    "1 1/3" → (4/3, None). "12 (24)" → (12, 24): the panel writes an air unit's remaining fuel in brackets, the
    movement it has before it must be in a city or on a carrier. Text that is not a number (an empty panel) → 0."""
    fuel: Fraction | None = None
    if (bracket := re.search(r"\(([^)]*)\)", text)) is not None:
        fuel = _sum_of(bracket[1])
        text = text[:bracket.start()]
    return _sum_of(text), fuel


def _sum_of(text: str) -> Fraction:
    try:
        return sum((Fraction(part) for part in text.split()), Fraction(0))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


@dataclass(frozen=True)
class Move:
    direction: Direction


@dataclass(frozen=True)
class Command:
    order: "UnitAction | str"                    # resolved to the menu's own words when carried out


@dataclass(frozen=True)
class GoTo:
    """Go To to an arbitrary tile – in the GUI: hold the mouse button on the unit and drag to the target.
    The game picks the path and the unit goes as far as its moves allow, now and in coming turns."""
    destination: Position


@dataclass(frozen=True)
class GoToCity:
    """Go To to a city from the list that Orders → Go To shows: the cities the unit can reach, by name ("Rome", or
    "Rome (Airport)"), in alphabetical order. Two of ours with the same name cannot be told apart there, and the step
    is refused - as a player would walk the unit there instead."""
    city: CityRef


@dataclass(frozen=True)
class Airlift:
    """Airlift to another own city with an airport (Orders → Airlift → the city list). Costs the unit's moves.
    The list names cities only, but in a fixed order - the cities' order in the game, the order they were founded in
    as a rule - so of two with the same name, the one founded first comes first, as a player learns by trying.
    Where enemy fighters are based near our cities the game warns first ("They could intercept our air transport
    mission!"): `despite_fighters` goes on, else the airlift is cancelled there."""
    city: CityRef
    despite_fighters: bool = False


@dataclass(frozen=True)
class Paradrop:
    """Paradrop: Orders → Paradrop, then a click on the target tile. The unit must have started the turn in an own
    city or airbase; otherwise the game explains the rule in a dialog."""
    destination: Position


@dataclass(frozen=True)
class Battle:
    """A move onto a tile with an enemy. The game shows the battle on the map; this is what could be seen afterwards."""
    target: Position
    defender: UnitType | None                     # the visible unit on the tile; None = a city (the defenders are not visible)
    attacker_survived: bool
    damage_taken: int | None                      # the hit points our attacker lost; None where it died (nothing to read)
    defender_destroyed: bool | None               # None when it cannot be seen (a city, or more units in the stack)


# --- why a plan stopped: the plan's own ends, typed (Progress.why) ----------------------------------------------------
@dataclass(frozen=True)
class StepRefused:
    """The move did not happen: the unit stands where it stood. The game does not say why (a zone of control, a
    tile it may not enter, a unit without attack before a foreign one); the screen only shows the unit unmoved."""
    direction: Direction

    def __str__(self) -> str:
        return f"the move {self.direction.name} did not happen (blocked tile?)"


@dataclass(frozen=True)
class NotTaken:
    """The Go To was not accepted: the drag or the list left the unit without orders. `held`: whether the drag's hold
    was taken (the Go To cursor came), so that it is the target the game would not have - None from the list, or from
    a shim that does not say."""
    destination: Position | None
    held: bool | None = None

    def __str__(self) -> str:
        return "the unit did not accept Go To (impassable target, or blocked by enemy zone of control?)"


@dataclass(frozen=True)
class HoldMissed:
    """The drag's hold on the unit was not taken - the Go To cursor never came - and the press was a click on the
    unit's tile: the gesture failed, not the target (game-internals, "Go To to an arbitrary tile")."""
    destination: Position

    def __str__(self) -> str:
        return "the game did not take the hold on the unit (no Go To cursor): the press was a click"


@dataclass(frozen=True)
class DragTally:
    """The dragged Go To this process has made (`Commander.drag_tally`): `drags` gestures sent to the game, of which
    `holds_missed` had their hold not taken (HoldMissed) - the miss rate of the gesture, and `held_seconds` how long
    the missed ones' gestures took (the hand holds on DRAG_HOLD_MAX_MS for the Go To cursor: a miss that took that long
    is a game too busy to handle the press, one much quicker a press the game read as a click). `gate_waits`: the
    presses the hand held back until the map took presses again (a network game's map drops a press while the last
    Go To's release still walks its unit), `pressed_again`: the presses the game dropped and the hand made again."""
    drags: int = 0
    holds_missed: int = 0
    held_seconds: float = 0.0
    gate_waits: int = 0
    pressed_again: int = 0


def drag_how(how: str) -> dict[str, int]:
    """The bot server's account of a DRAG's press ("gate=2 waited=340 unread=0 handled=1 again=0", the gates in hex)
    as numbers; {} from an older server. `gate` the map's gates still shut at the last press (1 a modal of the game's
    own, 2 another press, release or key still handled in a network game, 4 View Pieces, 8 the map busy), `waited`
    the milliseconds waited for them, `unread` 1 when the press never reached the map's Shift read, `handled` 1 when
    the game's thread took it (-1 not counted), `again` 1 for a second press."""
    out: dict[str, int] = {}
    for part in how.split():
        key, eq, value = part.partition("=")
        if eq:
            try:
                out[key] = int(value, 16 if key == "gate" else 10)
            except ValueError:
                continue
    return out


@dataclass(frozen=True)
class NoPath:
    """The game took the Go To and found no path: it dropped the order at once."""
    destination: Position | None

    def __str__(self) -> str:
        return "the game found no path there (blocked by another power's unit or impassable land)"


@dataclass(frozen=True)
class NotOffered:
    """The order is not on the unit's menu right now; `says` is the game's own rule where it gives one."""
    order: "UnitAction | str"
    says: str | None = None

    def __str__(self) -> str:
        return f"the order {self.order!r} is not offered by the GUI right now" + (f"; the game says: {self.says}" if self.says else "")


@dataclass(frozen=True)
class Refused:
    """The game refused the step in its own words ("Only Fighters may attack enemy air units.")."""
    says: str

    def __str__(self) -> str:
        return f"the game says: {self.says}"


@dataclass(frozen=True)
class NoAttack:
    """A unit without attack strength does not move onto a foreign unit (the game would offer it its menu instead)."""
    unit_kind: UnitType
    enemy_kind: UnitType

    def __str__(self) -> str:
        return f"a {self.unit_kind} has no attack: it cannot move onto the {self.enemy_kind} there"


@dataclass(frozen=True)
class NotActive:
    """The unit no longer awaits orders - its moves spent, or it is gone, or the game shows another's - as far as the
    screen says (`says`)."""
    says: str

    def __str__(self) -> str:
        return self.says


@dataclass(frozen=True)
class Cancelled:
    """The step was called off at the game's warning (an airlift with enemy fighters about), as the plan asked."""
    says: str

    def __str__(self) -> str:
        return f"cancelled: {self.says}"


StopReason = StepRefused | NotTaken | HoldMissed | NoPath | NotOffered | Refused | NoAttack | NotActive | Cancelled

CARAVAN_MENU = Section.CARAVANMENU
#: the game delivered without asking: its report
CARAVAN_DONE = frozenset({Section.CARAVAN, Section.CARAVANOTHER, Section.FOODCARAVAN})
ROUTE_REPORTS = frozenset({Section.CARAVAN, Section.CARAVANOTHER})      # GAME.TXT: "... trade route established."


@dataclass(frozen=True)
class Delivered:
    """What came of a caravan's delivery: whether a trade route was set up (the game's report CARAVAN or
    CARAVANOTHER), and the game's own words."""
    route: bool
    said: str

    def __str__(self) -> str:
        return self.said

Step = Move | Command | GoTo | GoToCity | Airlift | Paradrop
#: items that are not unit orders but belong to the turn/the rest of the menu
_NOT_UNIT_ORDERS = (Line.END_PLAYER_TURN, Line.ACTIVATE_UNIT)
_SELECT_UNIT = Line.SELECT_UNIT_TO_ACTIVATE
_MAX_ZOOM_OUT = 7                            # the game's farthest zoom out from its own default
_DRAG_VIEW_TRIES = 2                         # a Go To drag's view made again where the game moved it meanwhile
_ACTIVATE_AND_CLOSE = Line.ACTIVATE_UNIT_AND_CLOSE_CITY_SCREEN


_VIEWING_SETTLED = 1.0                               # s another unit stands up after a click made in viewing mode
                                                     # before it is read as the game's no: no moves left
_VIEWING_REST_MS = 500                               # ... the game resting this long by then, in a game of one seat
_FIRST_CLICK = 1.5                                   # s a first click on a unit in the field is waited on: in the
                                                     # bulk (load ~30 on 6 cores) a unit that came up on its first
                                                     # click did so within 1.12 s (p95 0.72 s, 101 of 128)


class _Picked(Enum):
    """What a click on a unit's icon in the city screen came to."""
    ACTIVATED = "activated"                          # "Activate Unit and Close City Screen." chosen
    NO_MOVES = "no moves left"                       # its Unit Information, without that option
    NOT_SHOWN = "not shown"                          # no icon, no dialog, or another unit's
_SPRITE_PRESENT_UNIT = 3                     # the city window's hit areas (TCitySprites): icon for a unit present


def _midway(a: Position, b: Position, width: int, wraps: bool) -> Position:
    """The tile halfway between `a` and `b` - round the shorter way where the world wraps east to west: the plain
    mean of tiles either side of the seam is the far side of the world."""
    x = (a.x + b.x) // 2
    if wraps and width > 0 and abs(a.x - b.x) > width // 2:
        x = (x + width // 2) % width
    return Position(x, (a.y + b.y) // 2)


def _fits_round(m: MapXY, here: Position, there: Position, width: int, wraps: bool) -> bool:
    """Whether `there` would be shown, a tile clear of the edges, in a view centred on `here` at the scale `m` (here's
    tile as the map draws it) - True where the view's size is not known."""
    if "view_w" not in m or "view_h" not in m:
        return True
    dx = there.x - here.x
    if wraps and width > 0:
        dx = (dx + width // 2) % width - width // 2
    w, h = m["w"], m["h"]
    return abs(dx) * w / 2 + w <= m["view_w"] / 2 and abs(there.y - here.y) * h / 2 + h <= m["view_h"] / 2


class UnitPlan:
    def __init__(self, active: ActiveUnit):
        self.active = active
        self.steps: list[Step] = []

    def move(self, *directions: Direction) -> "UnitPlan":
        self.steps.extend(Move(d) for d in directions)
        return self

    def order(self, action: "UnitAction | str") -> "UnitPlan":
        """An order from the Orders menu: an action, or a line by its label (a rewritten line such as "Change to
        Forest", or a scenario's own). The three that need a target have plan steps of their own."""
        if action in _NEEDS_TARGET:
            raise PlanRejected(f"{action} needs a target: use UnitPlan.{_NEEDS_TARGET[action]}()")
        self.steps.append(Command(action))
        return self

    def go_to(self, destination: Position) -> "UnitPlan":
        self.steps.append(GoTo(destination))
        return self

    def airlift(self, city: CityRef, despite_fighters: bool = False) -> "UnitPlan":
        self.steps.append(Airlift(city, despite_fighters))
        return self

    def paradrop(self, destination: Position) -> "UnitPlan":
        self.steps.append(Paradrop(destination))
        return self

    def go_to_city(self, city: CityRef) -> "UnitPlan":
        self.steps.append(GoToCity(city))
        return self

    @property
    def problems(self) -> tuple[str, ...]:
        """Only the first step can be judged in advance: the menu shows what applies here and now."""
        first = self.steps[0] if self.steps else None
        if isinstance(first, Command) and not self.active.can(first.order):
            return (f"{self.active.unit.kind} cannot get the order {first.order!r} here: "
                    f"{[o.label for o in self.active.orders]}",)
        if isinstance(first, GoTo) and first.destination == self.active.unit.position:
            # A journey to where the unit already stands is not an order: the game takes it and then asks, every time
            # the unit comes up, whether to continue moving, and the answer never brings it anywhere. This catches
            # the plan that was wrong when it was made. A unit that *arrives* while the order is on its way is a
            # different thing and is not an error - commit treats that step as done.
            return (f"{self.active.unit.kind} #{self.active.unit.id} already stands on {first.destination}: "
                    "a Go To to a unit's own tile leaves the game asking whether to continue moving",)
        return ()

    def __repr__(self) -> str:
        return f"UnitPlan(#{self.active.unit.id} {self.active.unit.kind}: {', '.join(map(str, self.steps))})"


#: what the game says *after* an attack has happened, as against what it asks before letting one happen. A report
#: means the step was taken; it is left standing, because reading it is the caller's business (`events.py`).
DISBAND_ORDER, DISBAND_QUESTION = UnitAction.DISBAND.value, Section.DISBAND   # the order, and the question before it
FOUGHT_REPORTS = (Section.CITYCAPTURE, Section.DESTROYED, Section.CASUALTY, Section.CASUALTIES, Section.PROMOTED,
                  Section.MULTIPLEWIN)
AIRLIFT_AT_RISK = Section.ENEMYFIGHTERS             # "Enemy fighters are based near our cities ..." before an airlift
RULES_TITLE = Phrase.CIV_RULES                # a rule explained, in place of what was asked ("Civ Rules: Airpower")
REPORT_WAIT = 1.5                             # seconds a battle's reports are waited for at most
BATTLE_REREADS = 3                            # times an attacker missing after a fight is looked for again ...
BATTLE_SETTLE_MS = 200                        # ... each once the game has rested this long
BATTLE_OFF_MAP_WAIT = 4.0                     # seconds an attacker's record off the map is waited for (the battle)
BATTLE_PAUSE_WAIT = 5.0                       # seconds the game's pause after a battle is waited out at most
MENU_REBUILT_S = 1.0                          # how long the Orders menu may lag a new unit put up (0.05-0.11 s idle;
                                              # 0.3 s left stale menus in matches under load)
MENU_REST_S = 0.15                            # ... and how long a changed menu must rest to be taken as rebuilt
WHY_WAIT = 1.0                                # seconds for the rule a greyed order's key brings up
VIEWING_WAIT = 3.0                            # seconds a Go To's drag waits for the map to leave View Pieces (a stack pick)
KEY_REST_MS = 100                             # how long the game rests before a move key is pressed ...
KEY_REST_WAIT = 0.3                           # ... waited for at most (a busy network game: the key goes in anyway)
DRAG_REST_WAIT = 2.5                          # seconds a Go To's drag waits for the game to rest (KEY_REST_MS) before its
                                              # press, in a game of one seat: the unit of the Go To before walks in the
                                              # game's own time, and a press made meanwhile is not held (b596: 20-30 % of
                                              # drags missed at 2.3 s each, 0.34-0.45 s after a Go To taken); a network
                                              # game never rests for long - KEY_REST_WAIT there
KEY_LOST_SLACK_MS = 150                       # rest short of the time since the key that still says it never came
KEY_LOST_AFTER = 0.6                          # seconds of rest since a move key that already say it never came (a key
                                              # taken sets the game to work within 0.1 s): pressed again then, not
                                              # after the whole wait (b721: 2.1 s a lost key, 1-2 a turn)
MAP_GATE_WAIT = 15.0                          # seconds the hand waits at most for the map to take a press or key again
                                              # (h267a: a network seat's map held a press for over 3 s after a Go To)
MAP_GATE_POLL = 0.05
MAP_GATE_SLOW = 1.0                           # a wait this long is logged (INFO), to measure the gate
MAP_GATE_DIALOG_LOOK = 0.5                    # seconds between looks for a dialog while the gate is shut: a battle's
                                              # report (PROMOTED, MULTIPLEWIN) stands inside the handler and keeps the
                                              # gate shut until answered (b829 t448: two 15 s waits on one)
MOVE_SHOWN_WAIT = 0.5                         # seconds a changed unit may take to show on its new tile
MOVE_SETTLE_WAIT = 3.0                        # seconds a unit its own Go To still carries is waited for to come to rest
MOVE_SETTLE_STILL_MS = 150                    # rest of the game that, with the tile unchanged, says the move is over


class Commander:
    def __init__(self, player: "Player"):
        self._p = player
        self._drag_taken = False             # the last dragged Go To was taken (for the record of the first refused)
        self._drag_zoom = 0                  # how far the view was zoomed out for the last drag
        self._drag_held: bool | None = None  # whether the last drag's hold was taken (None: the shim does not say)
        self._drag_seconds = 0.0             # how long the last drag's gesture took
        self._drag_rest = 0                  # how long the game had rested (ms) at the last drag's press
        self._drag_mode = ""                 # the map's mode just before the last drag's press (for a miss's warning)
        self._drags = DragTally()
        # the Orders menu's lines (label, id) → the unit first read with them: a menu read again for another unit is
        # the last unit's still (`why_not`)
        self._menu_owner: dict[tuple[tuple[str, int], ...], int] = {}

    def drag_tally(self) -> DragTally:
        """The dragged Go To this process has made, and how many had their hold missed (T2's miss rate per drag)."""
        return self._drags

    def active(self) -> ActiveUnit | None:
        """The unit that blinks and awaits orders – None if the game is not waiting for any unit.

        What stands between the player and the map and needs no decision - a city window left open by a change of
        build, a report - is closed first (`turn.clear`), and view mode left on is ended: while either lasts no unit
        awaits orders, and neither step changes anything in the game."""
        return self._active(resume=True)

    def _active(self, resume: bool) -> ActiveUnit | None:
        """`active`; with `resume` False view mode is left as it is - inside `activate`'s wait, where the game's own
        end of view mode is its answer to the click and a Move Pieces of ours would forge it (b592 #113: a Riflemen
        with its moves left read as spent, our Move Pieces pressed 0.3 s after each click)."""
        # one look at the screen serves both: a second and a third (turn.clear's own) cost a fifth of a second each
        # in a large game under load, and a unit's step asks for the active unit three times
        screen = self._p.screen(turn=False)
        if next(iter(screen.to_clear()), None) is not None:
            self._p.turn.clear()
            screen = self._p.screen(turn=False)
        # the menu read once for the whole look - whether a unit is up, its orders and the greyed ones (Move Pieces,
        # a command, has it read again)
        with self._p.one_menu():
            situation = self._p.situation(screen)
            if resume and situation != "unit" and self._p.viewing_pieces():   # view mode left on by a click that
                                                                              # activated nothing
                self._p.turn.resume_moving()
                situation = self._p.situation()
            if situation != "unit":
                return None
            raw = self._p.active_unit()
            if raw is None:
                return None
            world = self._p.world.survey(with_map=False, foreign=False)
            unit = world.unit(raw.index)
            if unit is None:
                return None
            orders = tuple(Order(a.label, a.shortcut) for a in self._p.actions()
                           if a.menu == "Orders" and a.label not in _NOT_UNIT_ORDERS)
            greyed = self._greyed_orders()
            self._note_menu_owner(unit.id)
        refused = self._refused_orders(unit, world)
        orders = tuple(o for o in orders if o.action not in refused)
        status = self._p.window("status")
        moves = next((e["text"].split(":", 1)[1].strip() for e in (status.texts if status else [])
                      if e["text"].startswith(Line.MOVES)), "")
        left, fuel = parse_moves(moves)
        return ActiveUnit(unit, orders, world.clock.turn, raw.moves_spent, left, fuel, greyed)

    def rebuilt(self, unit: ActiveUnit, timeout: float = MENU_REBUILT_S) -> ActiveUnit:
        """The unit as the game shows it once its Orders menu has been rebuilt for it - for an order its menu did not
        offer where the plan expected one.

        The game puts the next unit up (its record, the situation) a moment before it rebuilds the Orders menu, and
        the menu read in between is the last unit's line for line, ids and all (b381/b382: "Build Road" not offered
        to a Settlers on a roadless tile, the menu offering "Join City" from the city the last unit stood in;
        reproduced in a dev game, the menu changing 0.05-0.27 s after the unit was up). A rebuilt menu has new ids
        (some of them: a menu of the same shape is not rebuilt at all), so this waits for the ids to change - up to
        `timeout`, which an up-to-date menu costs in full - then for the menu to rest (it can change twice: a unit
        put up and passed over at once), and reads the unit again. The same `unit` back if another is up by then."""
        def lines() -> tuple[tuple[str, int], ...]:
            return tuple((a.label, a.id) for a in self._p.actions() if a.menu == "Orders")
        start = time.monotonic()
        first, end = lines(), start + timeout
        changed = False
        while time.monotonic() < end:
            if lines() != first:
                changed = True
                break
            time.sleep(0.02)
        if changed:
            # the game may change the menu more than once on the way (a unit put up and passed over at once, a
            # label replaced after the rest): read on until it rests
            last, rest_end = lines(), time.monotonic() + MENU_REST_S
            while time.monotonic() < min(rest_end, end + MENU_REST_S):
                time.sleep(0.02)
                now_lines = lines()
                if now_lines != last:
                    last, rest_end = now_lines, time.monotonic() + MENU_REST_S
        now = self.active()
        same = now is not None and now.unit.id == unit.unit.id
        _log.info(logs.ApiTopic.UNITS, f"{unit.unit.kind} #{unit.unit.id}: the Orders menu "
                  + (f"rebuilt after {time.monotonic() - start:.2f} s" if changed else f"unchanged in {timeout:.1f} s")
                  + ("" if same else " (another unit up by then)"),
                  unit=unit.unit.id, changed=changed, lag=round(time.monotonic() - start, 2), same=same,
                  gained=sorted(o.label for o in now.orders if o not in unit.orders) if now is not None and same else [])
        return now if now is not None and same else unit

    def _refused_orders(self, unit: Unit, world: "World") -> frozenset[UnitAction]:
        """The orders the menu offers and the game then refuses ("Civ Rules: Orders - That function cannot be
        performed here.", "... beyond 8."), left out of the unit's orders so that no plan asks for them: a settler
        does not join a city of the size an Aqueduct is needed past; outside a city a ship does not fortify, and an
        aircraft neither sleeps nor fortifies - on a carrier it sleeps."""
        kind = unit.kind
        city = world.city_at(unit.position)
        if kind is not None and kind.domain is Domain.GROUND and city is not None \
                and city.size >= self._p.rulebook.aqueduct_size:
            # "Settlers and Engineers may not be used to increase the size of a city beyond 8." - the menu offers
            # Join City in a city of that size and not beyond, and the game refuses it there
            return frozenset({UnitAction.JOIN_CITY})
        if kind is not None and kind.domain is Domain.GROUND and city is None:
            # "This square already has mining." - the menu offers the order again where its work is done
            tile = self._p.view.known_tile(unit.position.x, unit.position.y)
            has = decode_improvements(tile.features) if tile is not None else frozenset()
            return frozenset(a for a, done in _DONE_BY.items() if done in has)
        if kind is None or kind.domain is Domain.GROUND or city is not None:
            return frozenset()
        if kind.domain is Domain.SEA:
            return frozenset({UnitAction.FORTIFY})
        carried = any((t := u.kind) is not None and CARRIES_AIR in t.abilities
                      for u in world.units_at(unit.position) if u.id != unit.id)
        return frozenset({UnitAction.FORTIFY} if carried else {UnitAction.SLEEP, UnitAction.FORTIFY})

    def _orders_menu(self) -> tuple[tuple[str, int], ...]:
        """The Orders menu's lines, greyed ones too, with their ids - what tells a rebuilt menu from the last one."""
        out, top = [], ""
        for m in self._p.menu():
            if m["depth"] == 0:
                top = m["text"].replace("&", "")
            elif top == "Orders":
                out.append((m["text"], m["id"]))
        return tuple(out)

    def _note_menu_owner(self, unit_id: int) -> int:
        """The unit the Orders menu as it stands was first read with (`unit_id` if none was)."""
        if len(self._menu_owner) > 256:
            self._menu_owner.clear()
        return self._menu_owner.setdefault(self._orders_menu(), unit_id)

    def _greyed_orders(self) -> tuple[Order, ...]:
        """The Orders menu's lines the game shows greyed: an order it knows of but will not take here."""
        out, top = [], ""
        for m in self._p.menu():
            text = m["text"].replace("&", "")
            if m["depth"] == 0:
                top = text
            elif top == "Orders" and not m["enabled"] and text.strip():
                label, _, shortcut = text.partition("|")
                if label.strip() not in _NOT_UNIT_ORDERS:
                    out.append(Order(label.strip(), shortcut.strip()))
        return tuple(out)

    def why_not(self, unit: ActiveUnit, action: "UnitAction | str") -> str | None:
        """Why the game will not take an order it shows greyed, in its own words - or None where it does not say.

        The menu only greys the line; the order's key, pressed as a player would, brings up the rule that forbids
        it ("Civ Rules: Cities - Cities cannot be built in adjacent squares."), which is read and closed. Only a key
        of one letter that no other line of the menu shares is pressed, and only for the orders whose key does
        nothing but explain when the line is greyed (`_ASKABLE`): Unload's wakes the units on the tile regardless."""
        line = next((o for o in unit.greyed if ActiveUnit._is(o, action)), None)
        if line is None or line.action not in _ASKABLE or len(line.shortcut) != 1 or not line.shortcut.isalpha():
            return None
        if sum(o.shortcut.lower() == line.shortcut.lower() for o in unit.orders + unit.greyed) != 1:
            return None
        now = self.active()
        if now is None or now.unit.id != unit.unit.id or self._p.dialog() is not None:
            return None
        if self._note_menu_owner(now.unit.id) != now.unit.id:
            # the menu is the last unit's still (the game puts a unit up a moment before it rebuilds the menu): the
            # line greyed there may be an order this unit takes, and its key would give it (modern.sav: an Engineers
            # read with a Paratroopers' menu, its "r" built a road)
            again = self.rebuilt(now)
            if again is now or self._p.dialog() is not None:
                return None                          # another unit up by then
            now = again
            self._menu_owner[self._orders_menu()] = now.unit.id   # the menu as it rests is this unit's
        line = next((o for o in now.greyed if ActiveUnit._is(o, action)), None)
        if line is None or line.action not in _ASKABLE or len(line.shortcut) != 1 or not line.shortcut.isalpha() \
                or sum(o.shortcut.lower() == line.shortcut.lower() for o in now.orders + now.greyed) != 1:
            return None                              # not greyed for this unit after all
        self._p.client.key(ord(line.shortcut.upper()))
        found: list["Dialog"] = []

        def said() -> bool:
            d = self._p.dialog()
            if d is not None:
                found.append(d)
            return bool(found)
        if not self._wait(said, WHY_WAIT):
            return None
        d = found[0]
        if not d.title.startswith(RULES_TITLE) or d.options:
            return None                              # not the rule: someone else's question, left for the caller
        self._p.answer(button=d.buttons[0] if d.buttons else "OK")
        self._p.wait_dialog_gone()
        return " ".join(t.strip() for t in d.text if t.strip())

    @action(ActionKind.UNIT_ACTIVATE)
    def activate(self, unit: Unit, timeout: float = 6) -> ActiveUnit:
        """Picks a unit by clicking its tile. If several stand there the game asks which one
        ("Select Unit To Activate": one row per unit with type and home city); in a city the choice goes via the city
        window. Both show only the tile's top units (9 and 18 respectively) without scrolling or "More". A unit below
        them that awaits orders is reached as a player reaches it, through the game's own turn of the units awaiting
        orders (`_through_the_queue`); one that rests (fortified, asleep, at work) cannot be picked."""
        now = self.active()
        if now and now.unit.id == unit.id:
            return now
        order = self._stack_order(unit.position)
        if unit.id not in order:
            raise StaleSnapshot(f"{unit.kind} #{unit.id} is no longer at {unit.position}: the state changed between reading and acting; read again")
        place = order.index(unit.id)
        world = self._p.world.survey(with_map=False, foreign=False)
        city = next((c for c in world.cities if c.position == unit.position), None)
        shown = stack_shown(city is not None)
        if place >= shown and unit.orders is UnitOrders.NONE:
            waiting = sum(1 for u in world.units if u.orders is UnitOrders.NONE)
            if (reached := self._through_the_queue(unit, waiting, timeout)) is not None:
                return reached
        if place >= shown:
            raise NotPickable(f"{unit.kind} #{unit.id} cannot be picked: the game shows only the top {shown} of "
                              f"the tile's {len(order)} units (this one is no. {place + 1}); move some away first")
        unpicked = ""
        for attempt in range(3):                     # the map may scroll (the next unit is centred) just as we click,
                                                     # and under load a click can go unheard (duel_test at a load of 30)
            looking = False                          # the click made in viewing mode
            if city is not None:
                self._gate_before(unit, "click on its city")
                if self._pick_in_city(unit, city.position, place, timeout) is _Picked.NO_MOVES:
                    # said at once: waited out, b592's takeover spent ~8 s on each of ~80 units with no moves left
                    if self._p.city_screen():
                        self._p.turn.close_city()
                    self._p.turn.resume_moving()
                    raise NoMovesLeft(f"{unit.kind} #{unit.id} at {unit.position} has no moves left this turn "
                                      f"(the city screen offers no Activate Unit)")
            else:
                if attempt and (a := self._active(resume=False)) is not None and a.unit.id == unit.id:
                    return a                         # the last click was heard late
                if attempt:
                    # A click on a unit with no moves left changes nothing while another unit moves, so a player
                    # looks first (View Pieces): then the click ends viewing mode either way - the unit clicked
                    # comes up if it can, else the one that moved before (measured in senior.sav: Settlers and
                    # Archers with their moves spent, three clicks waited out, 19 s each)
                    if not self._p.viewing_pieces() and self._p.can(Line.VIEW_PIECES):
                        self._p.do(Line.VIEW_PIECES)
                        self._wait(self._p.viewing_pieces, 2)
                self._p.center_on(unit.position.x, unit.position.y)
                looking = bool(attempt) and self._p.viewing_pieces()
                # the click goes to the map's press like a drag's (0x410BC3): in a network game one made while the
                # map still handles the last press, release or key (the Go To before) is dropped, and the attempt
                # waited out (pass 268)
                self._gate_before(unit, "click")
                try:
                    self._p.pick_tile(unit.position.x, unit.position.y)
                except NotOnScreen:
                    # the centring had not taken effect yet (the game scrolls in steps, and under load late): the
                    # tile is centred again on the next attempt - raised at once, a Transport off the map window
                    # missed its ferry for twenty turns (replay4b237)
                    if attempt == 2:
                        raise
                    time.sleep(0.3)
                    continue
            # the first click in the field is given less time: a unit with its moves left comes up within a second,
            # and the next click, made in viewing mode, says whether the game heard it
            end = time.time() + (timeout if attempt or city is not None else min(timeout, _FIRST_CLICK))
            asked = False
            refused: float | None = None             # since when another unit has been up after the click
            while time.time() < end:
                d = self._p.dialog()
                if d and d.title == _SELECT_UNIT:
                    asked = True
                    row = self._pick_row(tuple(d.options), place, unit)
                    if row is None:
                        unpicked = (f"no row of the stack's {len(d.options)} is it at no. {place + 1}: "
                                    f"{list(d.options)[:STACK_DIALOG_ROWS]}")
                        self._p.answer(button=Line.CANCEL)
                        break
                    try:
                        self._p.answer(option=row)
                    except StaleDialog:
                        # the row never showed chosen (Player._choose): the stack dialog is sent away and the map
                        # left as it was, so the refusal leaves nothing open for the next unit
                        if (left := self._p.dialog()) is not None and left.title == _SELECT_UNIT:
                            self._p.answer(button=Line.CANCEL)
                            self._p.wait_dialog_gone()
                        if self._p.viewing_pieces():
                            self._p.turn.resume_moving()
                        raise
                    self._p.wait_dialog_gone()       # the dialog stays visible a moment longer while closing
                    end = time.time() + timeout
                    # the click on a stack put the map in viewing mode; the row chosen ends it either way - the
                    # unit comes up if it can, else the one that moved before stays (measured in senior.sav: a
                    # Phalanx walked onto a Settlers' tile, then picked from the dialog; the bulk waited 6 s on each)
                    looking = city is None
                    continue
                # looked at without ending view mode: the game ends it by itself in answer to the click (measured
                # in senior.sav: a spent unit clicked, view mode for ~50 ms, then the unit that moved before; a unit
                # with moves comes up), and our own Move Pieces, pressed 40-300 ms after each click in the bulk, is
                # what read as the game's no
                a = self._active(resume=False)
                if a and a.unit.id == unit.id:
                    return a
                if d is not None:                    # another question has appeared (battle report, event ...)
                    raise DecisionPending(f"the game is waiting for a decision ({d.section}: {' '.join(d.text)}); answer it first")
                # the click made in viewing mode ended it (the game heard it), and another unit than ours is up:
                # ours has no moves left
                if looking and a is not None and not self._p.viewing_pieces():
                    refused = refused or time.time()
                    if time.time() - refused >= _VIEWING_SETTLED and self._answered():
                        raise NoMovesLeft(f"{unit.kind} #{unit.id} at {unit.position} has no moves left this turn "
                                          f"({'picked from the stack' if asked else 'clicked in View Pieces'}, "
                                          f"{a.unit.kind} #{a.unit.id} came up instead)")
                else:
                    refused = None
                time.sleep(0.1)
            if asked or city is not None:            # the game responded but the unit did not become active: nothing to retry
                break
            # no Move Pieces between the attempts: the next one looks (View Pieces) where view mode has ended, and
            # clicks in it where it has not
        if self._p.city_screen():
            self._p.turn.close_city()
        self._p.turn.resume_moving()                 # a click without activation leaves the map in viewing mode
        raise NotActivated(f"could not activate {unit.kind} #{unit.id} at {unit.position} "
                           f"({unpicked or 'no moves left?'})")

    def _answered(self) -> bool:
        """Whether the game has had its say on the click: in a game of one seat, it has rested _VIEWING_REST_MS since
        (a network game never rests for long: there the time alone, _VIEWING_SETTLED). On a loaded machine the unit
        picked comes up seconds after the stack's row was chosen, the one before it up all that while: read on the
        time alone, a Spy with its moves was refused as spent (load study, t_nuclear at a load of 45)."""
        if self._p.view._raw.game().multi_type or not self._p.client.knows_when_it_rests():
            return True
        return self._p.client.idle_ms() >= _VIEWING_REST_MS

    def _through_the_queue(self, unit: Unit, waiting: int, timeout: float) -> ActiveUnit | None:
        """`unit` made the active one by the game's own turn of the units awaiting orders: Wait (`w`) hands the turn
        to the next, the units of the active one's tile first - every one of them, the stack dialog's limit or not
        (measured: a stack of fourteen Warriors, Wait went through all fourteen in the stack's order from the bottom).
        None when the turn has come round to where it began, or `waiting` + 1 Waits have not brought it."""
        if self._p.viewing_pieces():
            self._p.turn.resume_moving()
        first: int | None = None
        for _ in range(waiting + 1):
            a = self.active()
            if a is None or a.unit.id == unit.id:
                return a
            if a.unit.id == first:
                return None                          # round: the unit is not in the game's turn
            first = a.unit.id if first is None else first
            label = a.label_of(UnitAction.WAIT)
            if label is None:
                return None
            self._p.do(label)
            before = a.unit.id
            if not self._wait(lambda: (n := self.active()) is None or n.unit.id != before, timeout):
                return None
        a = self.active()
        return a if a is not None and a.unit.id == unit.id else None

    def _stack_order(self, position: Position) -> list[int]:
        """The tile's own units from top to bottom – the order in which the game draws them in the status panel,
        lists them in "Select Unit To Activate" and lays them out as icons in the city window."""
        mine = self._p._raw.units(owner=self._p.view.my_civ)     # those off the map too: still linked (stack_orders)
        return stack_orders(mine).get((position.x, position.y), [])

    def _pick_in_city(self, unit: Unit, city: Position, place: int, timeout: float) -> _Picked:
        """In a city a map click opens the city window; the units present are shown there as icons. A click on an
        icon gives "Unit Information" (type and home city) with the option "Activate Unit and Close City Screen.",
        which the game offers only while the unit has moves left."""
        screen = self._p.open_city(city)
        area = next((s for s in self._p.cities._sprites() if s[4] == _SPRITE_PRESENT_UNIT and s[5] == place), None)
        if area is None or screen.window is None:
            return _Picked.NOT_SHOWN
        self._p.click_in(screen.window, (area[0] + area[2]) // 2, (area[1] + area[3]) // 2)
        try:
            d = self._p._wait_dialog(Section.UNITOPTIONS, timeout)
        except Civ2Error:
            return _Picked.NOT_SHOWN
        named = self._names(d.text[0], unit) and d.text[1] == f"Home City: {unit.home_city_name or 'NONE'}"
        if named and _ACTIVATE_AND_CLOSE in d.options:
            self._p.answer(option=_ACTIVATE_AND_CLOSE)
            return _Picked.ACTIVATED
        self._p.answer(button=Line.CANCEL)
        self._p.wait_dialog_gone()
        return _Picked.NO_MOVES if named else _Picked.NOT_SHOWN

    @staticmethod
    def _pick_row(rows: tuple[str, ...], place: int, unit: Unit) -> int | None:
        """The row of "Select Unit To Activate" that is `unit`, no. `place` of its tile's stack: that row where it
        names the unit; else the one row that does, where only one does - the dialog's rows in another order than
        the tile's (b379 #211, a stack at a guard post, refused in four turns of ten); else, by its type alone, the
        row at its place or the one row of its type - the home city read otherwise than the dialog writes it (b379
        #141, one Riflemen beside Engineers: "Roman Riflemen (Seleucia)" refused). None where no row is plainly it."""
        def by_type(row: str) -> bool:
            return Commander._names(row.partition(" (")[0], unit)
        for matches in (lambda r: Commander._row_matches(r, unit), by_type):
            if place < len(rows) and matches(rows[place]):
                return place
            if len(found := [i for i, r in enumerate(rows) if matches(r)]) == 1:
                return found[0]
        return None

    @staticmethod
    def _row_matches(row: str, unit: Unit) -> bool:
        """The row looks like "Spanish Caravan (Salamanca, Wine)" or "Spanish Archers (NONE)"."""
        head, _, tail = row.partition(" (")
        return Commander._names(head, unit) and tail.rstrip(")").split(",")[0] == (unit.home_city_name or "NONE")

    @staticmethod
    def _names(text: str, unit: Unit) -> bool:
        """"Persian Veteran Howitzer" – the people's adjective, possibly Veteran, the unit type."""
        return text.partition(" ")[2] in (unit.kind.name, "Veteran " + unit.kind.name)

    @action(ActionKind.UNIT_ENTER)
    def enter(self, unit: Unit, target: Position, timeout: float = 10.0) -> "Decision":
        """Walks the unit one step onto `target` and gives back what the game asks there: a `Decision`, with the
        question typed (`CaravanArrives`, an agent's menu ...) - an action whose normal end is a question.

        Several units act by arriving rather than by an order: a caravan reaching a city, a diplomat or a spy
        reaching one, either of them meeting a lone unit in the open. In each case the game raises a menu of what
        applies here and now - which is the only honest account of what is possible - and the caller answers it.
        Refused before the game is touched when the unit is not beside the target (`NotBeside`), and when the step
        was not taken (`PlanRejected` with the reason: the unit stands where it stood)."""
        active = self.activate(unit)
        width = self._p.view.map_size()[0]
        towards = next((d for d in Direction if active.unit.position.step(d, width) == target), None)
        if towards is None:
            raise NotBeside(f"{unit.kind} #{unit.id} at {active.unit.position} is not next to {target}",
                            active.unit.position)
        r = self.commit(self.plan(active).move(towards))
        if r.stopped:
            raise PlanRejected(f"{unit.kind} #{unit.id} did not get onto {target}: {r.reason}")
        end = time.time() + timeout
        while time.time() < end:
            d = self._p.decisions.pending()
            if d is not None:
                return d
            time.sleep(0.05)
        raise PlanRejected(f"{unit.kind} #{unit.id} was asked nothing at {target}")

    @action(ActionKind.UNIT_DELIVER)
    def deliver(self, unit: Unit, city: Position, what: "Delivery" = None) -> Delivered:   # type: ignore[assignment]
        """Walks a caravan into the city and does what it came for: help with the wonder, or set up a trade route.

        The options depend on the city - a wonder only where one is being built, a trade route only where one pays -
        so `Delivery` says what is wanted and the game is asked whether it applies. Gives back what came of it: a
        route set up or not, and the game's own report."""
        wanted = Delivery.WONDER if what is None else what
        d = self.enter(unit, city)
        if d.topic in CARAVAN_DONE:
            # with nothing to choose the game sets up the route (or the feast) at once and only says so: the caravan
            # has delivered - b015's caravans were told this some 120 times, and taken for refused
            told = " ".join(t.strip() for t in d.text if t.strip())
            self._p.answer(button=d.buttons[0] if d.buttons else "OK")
            self._p.wait_dialog_gone()
            return Delivered(d.topic in ROUTE_REPORTS, told or d.topic)
        if d.topic != CARAVAN_MENU:
            raise PlanRejected(f"{unit.kind} #{unit.id} was offered {d.topic}, not a caravan's choices")
        option = next((o for o in d.options if o.lower().startswith(wanted.value.lower())), None)
        if option is None:
            self._p.answer(option=next((o for o in d.options if o.startswith(Phrase.KEEP)), 0))
            self._p.wait_dialog_gone()
            raise PlanRejected(f"{wanted.value!r} is not offered in that city: {d.options}")
        self._p.answer(option=option)
        said: list[str] = []
        route = False
        for _ in range(4):
            time.sleep(0.4)
            self._p.client.windows()
            report = self._p.dialog()
            if report is None:
                break
            said += [t.strip() for t in report.text if t.strip()]
            route = route or report.section in ROUTE_REPORTS
            self._p.answer(button=report.buttons[0] if report.buttons else "OK")
        return Delivered(route, " ".join(said) or option)

    def plan(self, unit: "ActiveUnit | None" = None) -> UnitPlan:
        """A plan for the unit awaiting orders - or for `unit`, the one the caller was handed.

        The two differ more often than one would think: the game can move on to the next unit while a bot is
        deciding, and a plan made for whoever is active *now* is a plan for a unit nobody meant to command. Passing
        the unit in makes `commit` say so (StaleSnapshot) instead of giving the wrong unit the wrong order."""
        a = unit if unit is not None else self.active()
        if a is None:
            raise StaleSnapshot("no active unit: the game has moved on; read again")
        return UnitPlan(a)

    @action(ActionKind.UNIT_ORDERS)
    def commit(self, plan: UnitPlan, settle: float = 2.0) -> Progress[ActiveUnit, Step]:
        if plan.problems:
            first = plan.steps[0] if plan.steps else None
            why = self.why_not(plan.active, first.order) if isinstance(first, Command) else None
            raise PlanRejected("; ".join(plan.problems) + (f"; the game says: {why}" if why else ""))
        # a walk needs only to know its unit is up where the plan has it (its record and the situation); an order needs
        # the full look, the menu's lines with it
        now = self._still_up(plan.active) if plan.steps and isinstance(plan.steps[0], Move) else self.active()
        if now is None or now.unit.id != plan.active.unit.id or now.unit.position != plan.active.unit.position:
            if now is not None and now.unit.id == plan.active.unit.id:
                # the same unit on another tile: a Go To given a moment ago still carries it, tile by tile, and a look
                # now reads it under way - the next read waits for it to come to rest (l2e t402: a Settlers ordered
                # to Go To was read on five tiles in two seconds, each plan refused, and was put to sleep as a unit
                # that kept coming back - 96 such refusals in 400 seat-turns)
                self._settle_move(now)
            raise StaleSnapshot("a unit or state other than the plan's is now awaiting orders: the state changed between reading and acting; read again")
        applied: list[Step] = []
        battles: list[Battle] = []
        cur: ActiveUnit | None = now

        def stopped(step: Step, why: StopReason, after: ActiveUnit | None) -> Progress[ActiveUnit, Step]:
            """The plan's own end at `step`."""
            return Progress(tuple(applied), step, str(why), after, tuple(battles), why=why,
                            remaining=tuple(plan.steps[len(applied):]))

        def interrupted(step: Step, after: ActiveUnit | None) -> Progress[ActiveUnit, Step]:
            """The world broke in at `step`: the dialog shown wants an answer - the situation, as the loop sees it."""
            from .turn import Attention, situation_of        # turn names this module for its types only
            return Progress(tuple(applied), step, "the game is waiting for a decision", after, tuple(battles),
                            by=situation_of(self._p, Attention.DECISION), remaining=tuple(plan.steps[len(applied):]))

        for n, step in enumerate(plan.steps):
            if n > 0:
                # a move after a move needs only to know the unit is still up and where it stands: the full look
                # (the world, the menu, the status panel - some seventy calls) made each step of a walk cost a second
                cur = self._still_up(cur) if cur is not None and isinstance(step, Move) \
                    and isinstance(plan.steps[n - 1], Move) else self.active()
            if cur is None or cur.unit.id != plan.active.unit.id:
                after = self.active() if cur is None else cur
                situation = self._p.situation()
                if situation == "dialog":
                    return interrupted(step, after)
                return stopped(step, NotActive(self._why_not_active(situation)), after)
            if isinstance(step, GoTo) and cur.unit.position == step.destination:
                applied.append(step)                 # the unit walked there while the order was on its way: arrived
                continue
            if isinstance(step, (GoTo, GoToCity)):
                self._drag_held = None
                why = self._go_to(cur, step)
                if why:
                    return stopped(step, Refused(why), self.active())
                if isinstance(step, GoTo) and self._drag_held is False:
                    # the press was a click on the unit's tile: nothing to wait for (a stack's list may stand open).
                    # A game process whose hold timer has gone silent takes no drag again (timerdll's race, the
                    # DLL's timerfix); with the fix in, a game busy for longer than the hand holds on
                    tally = self._drags = replace(self._drags, holds_missed=self._drags.holds_missed + 1,
                                                  held_seconds=self._drags.held_seconds + self._drag_seconds)
                    if self._drag_taken:
                        _log.warning(logs.ApiTopic.UNITS, f"a dragged Go To's hold not taken after one was: "
                                     f"{cur.unit.kind} {cur.unit.position} → {step.destination}, drag "
                                     f"{self._p.last_drag} in {self._drag_seconds:.2f} s, zoomed out {self._drag_zoom}, "
                                     f"rested {self._drag_rest} ms, before the press {self._drag_mode}, "
                                     f"dialog {self._p.dialog()}, input "
                                     f"{self._input_state()}, press {self._p.client.last_drag_how or '?'}; "
                                     f"{tally.holds_missed} of {tally.drags} drags missed",
                                     drags=tally.drags, missed=tally.holds_missed, seconds=round(self._drag_seconds, 2),
                                     rested_ms=self._drag_rest)
                    self._drag_taken = False
                    return stopped(step, HoldMissed(step.destination), self.active())
                if not self._wait(lambda: self._sent(cur) or self._p.dialog() is not None, settle):
                    if isinstance(step, GoTo) and self._drag_taken and self._drag_held is None:
                        # a shim that does not say whether the hold was taken: the first refusal's gesture is kept
                        # beyond the recent window - a process whose hold timer has gone silent takes none again
                        _log.warning(logs.ApiTopic.UNITS, f"a dragged Go To not taken after one was: {cur.unit.kind} "
                                     f"{cur.unit.position} → {step.destination}, drag {self._p.last_drag}, zoomed out "
                                     f"{self._drag_zoom}, dialog {self._p.dialog()}, input {self._input_state()}")
                    self._drag_taken = self._drag_taken and not (isinstance(step, GoTo) and self._drag_held is None)
                    return stopped(step, NotTaken(getattr(step, "destination", None),
                                                  self._drag_held if isinstance(step, GoTo) else None), self.active())
                if isinstance(step, GoTo):
                    self._drag_taken = True
                if not self._sent(cur):
                    return interrupted(step, self.active())
                if self._bounced(cur):
                    return stopped(step, NoPath(getattr(step, "destination", None)), self.active())
            elif isinstance(step, (Airlift, Paradrop)):
                ended = self._fly(cur, step)
                if ended:
                    return stopped(step, ended, self.active())
            elif isinstance(step, Command):
                label = cur.label_of(step.order)
                if label is None:
                    again = self.rebuilt(cur)         # a menu read before the game rebuilt it for this unit
                    if again is cur:                  # ... or the game passed over it: another unit is up
                        raise StaleSnapshot(f"{cur.unit.kind} #{cur.unit.id} is no longer awaiting orders: the game "
                                            "passed over it; read again")
                    label = again.label_of(step.order)
                    if label is None:
                        return stopped(step, NotOffered(step.order, self.why_not(again, step.order)), again)
                self._p.do(label)
                if label == DISBAND_ORDER:
                    why = self._confirm_disband(settle)
                    if why:
                        return stopped(step, Refused(why), self.active())
                self._wait(lambda: self._changed(cur), settle)
                d = self._p.dialog()
                if d is not None and d.title.startswith(RULES_TITLE) and not d.options:
                    # an order the menu offers and the game then refuses ("That function cannot be performed
                    # here." - Sleep for a missile away from a city): read, closed, and the step not taken
                    self._p.answer(button=d.buttons[0] if d.buttons else "OK")
                    self._p.wait_dialog_gone()
                    return stopped(step, Refused(" ".join(t.strip() for t in d.text if t.strip())), self.active())
            else:
                with self._p._raw.snapshot():           # one look: the game record, the units, the cities read once
                    enemy = self._enemy_at(cur.unit.position.step(step.direction, self._p.view.map_size()[0]))
                kind = cur.unit.kind
                if enemy is not None and enemy[1] is not None and kind is not None and kind.attack == 0 \
                        and kind.role is not UnitRole.DIPLOMACY:
                    # "Units such as Settlers, Caravans, and Diplomats, which have a combat strength of zero,
                    # cannot attack" (Civ Rules: Combat Units) - an agent meeting a lone unit is offered its menu
                    return stopped(step, NoAttack(cur.unit.kind, enemy[1]), cur)
                # A key that comes while the game is still bringing the unit up is lost: the unit stays up, the game
                # rests, and the step reads as refused (b367: a third of a network seat's keys pressed at once after
                # the activation, none after 0.1 s of rest; the bulk's strikes ended 479 times so, at their first
                # attacker). The hand waits for the game to rest before the plan's first key (the unit just brought
                # up), and presses again when the game did nothing at all with a key - a key taken makes the game
                # work, so a second press never doubles a step.
                if n == 0:
                    self._map_answers(MAP_GATE_HANDLING)
                    self._p.client.settled(still_ms=KEY_REST_MS, timeout=KEY_REST_WAIT)
                pressed = time.time()
                self._p.move(step.direction.name)
                woke = self._wait(lambda: self._changed(cur) or (time.time() - pressed >= KEY_LOST_AFTER
                                                                 and self._key_lost(cur, pressed)), settle)
                taken = woke and self._changed(cur)
                if woke and not taken and not self._key_lost(cur, pressed):
                    # The wait gave the key up as lost (the game rested since it), and at the next look the game is
                    # at work or the unit changed: the key is taken late. On a loaded machine its effect comes
                    # KEY_LOST_AFTER and more after it; read as refused, the step was made all the same and the bot
                    # took the tile for out of reach (load study: Diplomats' steps under a load of 45).
                    taken = self._wait(lambda: self._changed(cur), settle)
                    if taken:
                        _log.info(logs.ApiTopic.UNITS, f"{kind} #{cur.unit.id} {cur.unit.position}: the "
                                  f"{step.direction.name} key was taken {time.time() - pressed:.2f} s after it",
                                  unit=cur.unit.id)
                if not taken:
                    if not self._key_lost(cur, pressed):
                        return stopped(step, StepRefused(step.direction), cur)
                    focus = self._focus_kind()
                    _log.info(logs.ApiTopic.UNITS, f"{kind} #{cur.unit.id} {cur.unit.position}: the {step.direction.name} "
                              f"key was not taken (the game rested all along; the keyboard with the {focus} window) - "
                              "pressed again", unit=cur.unit.id, focus=focus)
                    self._p.move(step.direction.name)
                    if not self._wait(lambda: self._changed(cur), settle):
                        focus = self._focus_kind()
                        _log.info(logs.ApiTopic.UNITS, f"{kind} #{cur.unit.id} {cur.unit.position}: the second "
                                  f"{step.direction.name} key was not taken either (the keyboard with the {focus} "
                                  "window)", unit=cur.unit.id, focus=focus)
                        return stopped(step, StepRefused(step.direction), cur)
                if enemy is None and not self._moved_on(cur):
                    self._await_move_shown(cur, step.direction)
                self._let_battle_finish(cur, enemy[0] if enemy is not None else None)
                if enemy is not None:
                    # the battle's reports - a promotion, the losses - come a moment after it: the step is over
                    # when the game rests (a network game never does: at most REPORT_WAIT)
                    self._p.client.settled(still_ms=300, timeout=REPORT_WAIT)
                d = self._p.dialog()
                if enemy is not None and d is not None and d.section not in FOUGHT_REPORTS:
                    # The game asks before it lets the attack happen - a treaty to break, most often - or refuses
                    # it by a rule ("Only Fighters may attack enemy air units."). Nothing has been settled, so the
                    # step is reported as stopped rather than as a battle that did not occur.
                    if d.options:
                        return interrupted(step, self.active())
                    if d.title.startswith(RULES_TITLE):
                        return stopped(step, Refused(" ".join(d.text)), self.active())
                if enemy is not None and self._fought(cur):
                    self._await_battle_pause(cur)
                    battles.append(self._battle(cur, *enemy))
            applied.append(step)
        return Progress(tuple(applied), None, None, self.active(), tuple(battles))

    def _confirm_disband(self, timeout: float) -> str | None:
        """Disband asks first ("Really disband Cannon?", DISBAND) with No preselected: the order is the player's
        answer, so it is confirmed here, while it is known whose question it is. Returns why not, else None."""
        found: list["Dialog"] = []

        def asked() -> bool:
            d = self._p.dialog()
            if d is not None and d.section == DISBAND_QUESTION:
                found.append(d)
            return bool(found)
        if not self._wait(asked, timeout):
            return None                              # nothing asked: the unit is broken up (or the state says why not)
        d = found[0]
        yes = next((o for o in d.options if o.strip().lower().startswith(Phrase.YES)), None)
        if yes is None:
            return f"the game's question {d.section} has no Yes: {list(d.options)}"
        self._p.answer(option=yes, button=d.buttons[0] if d.buttons else "OK")
        self._p.wait_dialog_gone()
        return None

    def _enemy_at(self, target: Position) -> tuple[Position, UnitType | None] | None:
        """(tile, visible defender) if the tile has a foreign unit or city – a move there is an attack. The tile is
        beside the unit, so in sight: a foreign city there is one the map draws (known to us), without the whole map
        read to ask whether the tile is visible (`known_cities` reads it for every city)."""
        unit = next((u for u in self._p.view.visible_units() if (u.x, u.y) == (target.x, target.y)), None)
        if unit is not None:
            return target, self._p.rulebook.unit_of(unit.type)
        me = self._p.view.my_civ
        if any((c.x, c.y) == (target.x, target.y) and c.owner != me and c.known_to & (1 << me)
               for c in self._p._raw.cities()):
            return target, None
        return None

    @action(ActionKind.UNIT_ORDERS)
    def attack_answered(self, before: ActiveUnit, direction: Direction, answer: Callable[[], bool]) -> Battle | None:
        """The battle of a move onto an enemy that the game asked about first (`commit` interrupted by ConfirmAttack:
        a treaty to break, tribute, contact): `answer()` gives the caller's answer to the question - True when it let
        the attack go ahead - and the battle is read as `commit` reads one. None when the attack was called off or
        nothing was fought (a counterstrike read "no fight" whenever its treaty question was answered later, the battle
        coming at the next unit's activation: b535 t440, b544 t482)."""
        target = before.unit.position.step(direction, self._p.view.map_size()[0])
        enemy = self._enemy_at(target)                 # read while the question is up: after the fight it may be gone
        if not answer() or enemy is None:
            return None
        self._let_battle_finish(before, enemy[0])
        self._p.client.settled(still_ms=300, timeout=REPORT_WAIT)
        if not self._fought(before):
            return None
        self._await_battle_pause(before)
        return self._battle(before, *enemy)

    def _await_battle_pause(self, before: ActiveUnit, timeout: float = BATTLE_PAUSE_WAIT) -> None:
        """After a battle the game holds the attacker up, its status panel not yet redrawn, for a moment before it
        goes on - and takes no input meanwhile: a map click then is lost, and one just before the game goes on too
        (b722's dev copy, a Musketeers' won attack from Eburacum: the record still a second, the attacker up with
        "Moves: 1" for 1.1-2.2 s, a click on Seleucia in that time and one at 1.5 s never answered, one at 2.5 s
        opened the city; in the network game 59 city windows did not open in 145 turns, nearly all the first click
        after a won strike, on a small world whose cities the view shows without a scroll to take up the time). The
        pause is over when the player sees it so: another unit awaits orders (the attacker's moves spent, or it
        fell), the panel shows the moves the attack left it, or the game asks something. Units under orders the game
        moves first are part of its work, and a click in their moves was lost as well (the dev copy: Go To's #81 up
        for 0.1 s before #80 awaited orders); none up at all for a moment is a step between two, half a second the
        end of the units to move."""
        gone: list[float] = []

        def over() -> bool:
            if self._p.dialog() is not None:
                return True
            raw = self._p.active_unit()
            if raw is None:
                gone.append(time.time())
                return time.time() - gone[0] >= 0.5
            gone.clear()
            if raw.index != before.unit.id:
                return raw.orders_name == "none"
            status = self._p.window("status")
            moves = next((e["text"].split(":", 1)[1].strip() for e in (status.texts if status else [])
                          if e["text"].startswith(Line.MOVES)), None)
            return moves is not None and parse_moves(moves)[0] != before.moves_left
        self._wait(over, timeout)

    def _fought(self, before: ActiveUnit) -> bool:
        """The battle took place: the unit is gone, damaged or has spent moves without moving.

        Not while the game is still asking something. A treaty to break, a long move to continue - nothing has
        happened yet, and the question can cost the unit a move on its own, which otherwise reads as a fight. A
        report of what just happened is another matter: the attack is over, and the game is telling us how it went."""
        d = self._p.dialog()
        if d is not None and d.section not in FOUGHT_REPORTS and (d.options or d.title.startswith(RULES_TITLE)):
            return False                             # a question, or a rule that refused the attack
        mine = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
        return mine is None or mine.hp_lost != before.unit.damage or mine.moves_spent != before.moves_spent

    def _battle(self, before: ActiveUnit, target: Position, defender: UnitType | None) -> Battle:
        kind = before.unit.kind
        spent = kind is not None and SPENT_BY_ATTACK in kind.abilities
        mine = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
        rereads, end = 0, time.time() + BATTLE_OFF_MAP_WAIT
        while mine is None and not spent:
            # The attacker's record stands off the map while the battle plays out ((-1000, -1000) at the first
            # look, frontier.sav probe: back on its tile 0.01 s later, the rounds' damage shown over 2 s) - such a
            # record is a battle still under way, not a unit lost (l2d: one Cannon "lost" at odds 1.00 three turns
            # running, 0.54 s from the plan to the reading). A lost unit's record is freed. Read in the middle of
            # the fight the attacker can also be missing for a moment: a quarter of the b237 replays' battles read
            # "attacker lost, no damage", the same unit attacking again the moment after - looked for again.
            me = self._p.view.my_civ
            raw = next((u for u in self._p._raw.units(owner=me) if u.index == before.unit.id), None)
            off_map = raw is not None and (raw.x < 0 or raw.y < 0)
            if off_map and time.time() >= end:
                _log.warning(logs.ApiTopic.UNITS, f"{kind} #{before.unit.id}: its record stood off the map "
                             f"{BATTLE_OFF_MAP_WAIT:.0f} s after the attack on {target} - read as lost", unit=before.unit.id)
                break
            if not off_map:
                if rereads >= BATTLE_REREADS:
                    break
                rereads += 1
            self._p.client.settled(still_ms=BATTLE_SETTLE_MS, timeout=1.5 if not off_map else 0.5)
            mine = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
        if spent:
            mine = None                              # a missile is gone with its strike, whatever its record says
        still_there = any((u.x, u.y) == (target.x, target.y) for u in self._p.view.visible_units())
        return Battle(target, defender, mine is not None, (mine.hp_lost - before.unit.damage) if mine else None,
                      None if defender is None else (not still_there or None))

    def _fly(self, cur: ActiveUnit, step: Airlift | Paradrop) -> StopReason | None:
        """Airlift and Paradrop as in the GUI; returns why it did not work (typed), else None."""
        order = "Airlift" if isinstance(step, Airlift) else "Paradrop"
        if not cur.can(order):
            return NotOffered(order)
        if isinstance(step, Airlift):
            try:
                target = self._p.own_city(step.city)
            except Civ2Error as e:
                return Refused(str(e))
            self._p.do(order)
            try:
                if self._wait(lambda: self._p.dialog() is not None, 3.0) and (said := self._p.dialog()) is not None \
                        and said.section != Section.AIRLIFTSELECT:
                    return Refused(" ".join(said.text))   # the rule the airlift breaks (ALREADYAIRLIFT)
                d = self._p._wait_dialog(Section.AIRLIFTSELECT)
                row, why = self._airlift_row(d.options, target, cur.unit.position)
                if row is None:
                    self._p.answer(button=Line.CANCEL)
                    return Refused(why or "no row for the city in the airlift's list")
                self._p.answer(option=row)
                # with enemy fighters about, the game warns once the city is chosen: go on, or cancel there
                if self._wait(lambda: (d := self._p.dialog()) is not None and d.section == AIRLIFT_AT_RISK, 1.5):
                    said = self._p.dialog()
                    assert said is not None
                    self._p.answer(option="Proceed." if step.despite_fighters else "Cancel airlift.")
                    if not step.despite_fighters:
                        return Cancelled(" ".join(said.text))
            except Civ2Error as e:
                return Refused(str(e))
        else:
            there = step.destination
            try:
                if not self._p.client.map_xy(there.x, there.y)["visible"]:
                    self._p.center_on(there.x, there.y)
                self._p.do(order)
                time.sleep(0.5)
                if self._p.dialog() is None:             # otherwise the game explains why the jump is not possible
                    self._p.click_tile(there.x, there.y)
            except Civ2Error as e:
                return Refused(str(e))
        if not self._wait(lambda: self._moved(cur) or self._p.dialog() is not None, 4.0):
            return Refused(f"{order} was not accepted")
        said = self._p.dialog()
        if not self._moved(cur):
            return Refused(" ".join(said.text) if said is not None else f"{order} was not accepted")
        raw = next((u for u in self._p.view.my_units() if u.index == cur.unit.id), None)
        if isinstance(step, Airlift):
            if raw is not None and Position(raw.x, raw.y) != Position(target.x, target.y):
                return Refused(f"flown to ({raw.x},{raw.y}), not to {target.name} at ({target.x},{target.y})")
        elif raw is not None and Position(raw.x, raw.y) != step.destination:
            return Refused(f"landed at ({raw.x},{raw.y}), not at {step.destination}")
        return None

    def _airlift_row(self, rows: "Sequence[str]", target: "RawCity", source: Position) -> tuple[int | None, str]:
        """The row of the airlift list that is `target`. The list holds our other cities with an airport in the
        game's own order of cities (founding order, as a rule), so of several with one name the first founded comes
        first. None, and why, when the list does not look as expected."""
        same = [i for i, row in enumerate(rows) if row == target.name]
        airport = self._p.rulebook.improvement_type("Airport")
        def has_airport(c: "RawCity") -> bool:
            return airport is not None and bool(c.improvements[airport.id // 8] >> (airport.id % 8) & 1)
        namesakes = sorted((c for c in self._p.view.my_cities() if c.name == target.name and has_airport(c)
                            and Position(c.x, c.y) != source), key=lambda c: c.index)
        if not same:
            return None, f"{target.name} cannot be flown to (no airport, or already used this turn): {list(rows)}"
        if [c.index for c in namesakes].count(target.index) != 1 or len(namesakes) != len(same):
            return None, (f"{len(same)} row(s) named {target.name!r} in the airlift list, {len(namesakes)} such cities "
                          f"of ours with an airport: cannot tell which row is {target.name} at ({target.x},{target.y})")
        return same[[c.index for c in namesakes].index(target.index)], ""

    def _moved(self, before: ActiveUnit) -> bool:
        raw = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
        return raw is None or Position(raw.x, raw.y) != before.unit.position

    def _listed_name(self, city: CityRef) -> tuple[str | None, str]:
        """The name the Go To list shows for the city, or (None, why not). The list writes names only, in
        alphabetical order, so a name two of our cities share points at neither: a player walks the unit instead."""
        if city_position(city) is None:
            return str(city), ""
        try:
            name = self._p.own_city(city).name
        except Civ2Error as e:
            return None, str(e)
        if sum(c.name == name for c in self._p.view.my_cities()) > 1:
            return None, f"two of our cities are named {name!r}, and the game's list shows names only: rename one"
        return name, ""

    def _centre_halfway(self, mid: Position, zoom_in: int = 3) -> None:
        """The view centred halfway between a drag's ends, as near as the map goes: a tile on the map's last row may
        be out of the view's reach at some zoom (senior.sav, one step out: the bottom row drawn below the window
        whatever the scroll) - the drag's next zoom step brings it in, so that is no refusal of the Go To (b829: 39
        Settlers' Go Tos along the bottom row refused "could not bring tile (51, 99) into view")."""
        try:
            self._p.center_on(mid.x, mid.y, zoom_in=zoom_in)
        except Civ2Error:
            pass                                     # both ends' visibility decides, read after it

    def _go_to(self, cur: ActiveUnit, step: GoTo | GoToCity) -> str | None:
        """Gives Go To as in the GUI; returns why it did not work, else None."""
        if not cur.can(Line.GO_TO):
            return "the order 'Go To' is not offered by the GUI right now"
        if cur.moves_left <= 0:
            return "the unit has no moves left this turn (the status panel's Moves: 0)"
        if isinstance(step, GoToCity):
            name, why = self._listed_name(step.city)
            if name is None:
                return why
            self._p.do(Line.GO_TO)
            try:
                d = self._p._wait_dialog(Section.GOTO)
                # a city with an airport is listed as "Rome (Airport)"
                row = next((i for i, o in enumerate(d.options) if o in (name, f"{name} (Airport)")), None)
                if row is None:
                    self._p.answer(button=Line.CANCEL)
                    return f"{name} is not in the Go To list (out of reach for this unit): {list(d.options)}"
                self._p.answer(option=row)
            except Civ2Error as e:
                if self._p.dialog():
                    self._p.answer(button=Line.CANCEL)
                return str(e)
            return None
        here, there = cur.unit.position, step.destination
        if here == there:
            return "the unit is already on the target tile"
        raw = next((u for u in self._p.view.my_units() if u.index == cur.unit.id), None)
        if raw is not None and raw.orders_name == UnitOrders.GOING_TO.value and (raw.goto_x, raw.goto_y) == (there.x, there.y):
            # the order stands: the record names the unit up a moment after its Go To was taken, until the game has
            # walked it - and, the turn's last unit walked, beside the End of Turn's View Pieces, where a drag is no
            # longer taken. Ordered again, that Go To was refused and the Strategist gave the target up (b1130, b1131:
            # early Settlers retargeted, 9 refusals in b1130's first 110 turns, one city until t50)
            _log.info(logs.ApiTopic.UNITS, f"{cur.unit.kind} #{cur.unit.id}: already on its Go To to ({there.x},{there.y}) - "
                      "not ordered again", unit=cur.unit.id)
            return None
        from .player import _click_point, fitting_tile_width   # player imports this module
        def both_visible() -> bool:
            return all(_click_point(self._p.client.map_xy(t.x, t.y)) is not None for t in (here, there))

        width, wraps = self._p.view.map_size()[0], not self._p.view.game().flat_world
        mid = _midway(here, there, width, wraps)

        def fits_round_the_unit() -> bool:
            # the target still shown were the view centred on the unit: the game centres it on the unit it activates
            # in its own time, after both were seen (b381's second seat: tiles 96 px wide, the target eight tiles off)
            return _fits_round(self._p.client.map_xy(here.x, here.y), here, there, width, wraps)
        zoomed_out = 0
        try:
            self._drag_zoom = 0
            seen = self._p.client.map_xy(here.x, here.y)
            if "view_w" in seen and "view_h" in seen:
                # like a human: zoomed out as far as the way needs, in one go (each step waited for, and every one
                # given back after the drag, made a Go To 30 tiles long take 4 s: h34g's 94 cities spent a third of
                # their time moving the view). The view stays so: the next Go To mostly needs no zoom at all.
                dx = there.x - here.x
                if wraps and width > 0:
                    dx = (dx + width // 2) % width - width // 2
                fitting = min(seen["w"], fitting_tile_width(seen["view_w"], seen["view_h"], dx, there.y - here.y))
                fitting = self._p.calm_tile_width(seen, fitting)    # not where the game keeps centring the view
                if fitting < seen["w"]:
                    zoomed_out = max(0, self._p.zoom_to(fitting, here.x, here.y))
            for _ in range(_DRAG_VIEW_TRIES):
                if not both_visible():
                    # the map is centred halfway so that both unit and target fit (a click on the World window)
                    self._centre_halfway(mid)
                while not (both_visible() and fits_round_the_unit()) and zoomed_out < _MAX_ZOOM_OUT \
                        and self._p.can(Line.ZOOM_OUT):
                    # the estimate one step short (a view by the world's edge): one step further out
                    if not self._p._zoom(Line.ZOOM_OUT, here.x, here.y):
                        break                        # the game took no zoom: as far out as it goes, or busy
                    zoomed_out += 1
                    if not both_visible():           # the zoom keeps its own centre: halfway between the two again
                        self._centre_halfway(mid, zoom_in=0)
                self._p._map_still(here.x, here.y)   # the scroll of a centring or zoom finished, or the drag lands elsewhere
                # and looked at again once the map stands: the game centres the view on the unit it activates in its
                # own time, after both were seen - b381's second seat dragged with the unit centred and the target
                # eight tiles off the window's edge, not zoomed out at all ("drawn at (512, 466) and (7136, 466)")
                if both_visible():
                    break
            self._drag_zoom = zoomed_out
            # the map back in Move Pieces: in View Pieces the map takes no press at all (0x410BC3), and the release on
            # the target is a click there - a pick from "Select Unit To Activate" passes through View Pieces, and a
            # loaded game hands the unit over before it leaves it (b825: 7 of 9 drags right after a stack pick missed)
            waited = self._moving_pieces()
            if waited is None and self._p.can(Line.MOVE_PIECES):
                # still in View Pieces (a simultaneous game's map can stand there with our unit up, following the
                # other human's units): View → Move Pieces, as a player does, and the drag only for the same unit up
                self._p.turn.resume_moving()
                waited = self._moving_pieces()
                if waited is not None and self._p.view._raw.game().active_unit != cur.unit.id:
                    return (f"Move Pieces brought #{self._p.view._raw.game().active_unit} up, not "
                            f"{cur.unit.kind} #{cur.unit.id}: no drag")
            if waited is None:
                return (f"the map is in View Pieces (the status panel's \"{Line.VIEWING_PIECES}\"): a press on the "
                        "unit is not taken there")
            if waited > 0:
                _log.info(logs.ApiTopic.UNITS, f"{cur.unit.kind} #{cur.unit.id}: the map left View Pieces "
                          f"{waited:.2f} s after the unit came up; then the Go To's drag", seconds=round(waited, 2))
            # the game at rest before the press: a unit that walks its Go To keeps the game busy, and the press made
            # then is read as a click (DRAG_REST_WAIT)
            self._p.client.settled(still_ms=KEY_REST_MS,
                                   timeout=KEY_REST_WAIT if self._p.view._raw.game().multi_type else DRAG_REST_WAIT)
            gated = self._map_answers(MAP_GATE_MODAL | MAP_GATE_HANDLING | MAP_GATE_BUSY, dialog_ends=True)
            if gated is None or gated >= MAP_GATE_SLOW:
                _log.info(logs.ApiTopic.UNITS, f"{cur.unit.kind} #{cur.unit.id}: the map " +
                          (f"still dropped presses after {MAP_GATE_WAIT:.0f} s" if gated is None else
                           f"held by a dialog {gated:.2f} s after the unit came up" if self._p.dialog() is not None else
                           f"took presses again {gated:.2f} s after the unit came up") + "; then the Go To's drag",
                          seconds=MAP_GATE_WAIT if gated is None else round(gated, 2))
            self._drag_rest = self._p.client.idle_ms()
            self._drag_mode = self._map_mode(cur)
            began = time.time()
            self._drag_held = self._p.drag_tile(here.x, here.y, there.x, there.y)
            self._drag_seconds = time.time() - began
            how = drag_how(self._p.client.last_drag_how)
            self._drags = replace(self._drags, drags=self._drags.drags + 1,
                                  gate_waits=self._drags.gate_waits + (how.get("waited", 0) > 0),
                                  pressed_again=self._drags.pressed_again + how.get("again", 0))
        except Civ2Error as e:
            return str(e)
        return None

    def _moving_pieces(self, timeout: float | None = None) -> float | None:
        """How long the map took to leave View Pieces - the status panel's "Viewing Pieces" gone (0.0 when it was
        not in it) - or None when it is still there after `timeout` (VIEWING_WAIT)."""
        timeout = VIEWING_WAIT if timeout is None else timeout
        began = time.time()
        while self._viewing_shown():
            if time.time() - began >= timeout:
                return None
            time.sleep(0.1)
        return time.time() - began if time.time() - began > 0.05 else 0.0

    def _viewing_shown(self) -> bool:
        """The status panel says "Viewing Pieces" (one read of its text; `Player.viewing_pieces` also asks the menu)."""
        status = self._p.window("status")
        return status is not None and any(e["text"] == Line.VIEWING_PIECES for e in status.texts)

    def _let_battle_finish(self, before: ActiveUnit, target: Position | None = None, quiet: float = 0.8,
                           timeout: float = 15) -> None:
        """A move onto an enemy is a battle that the game plays out round by round; meanwhile the damage changes
        continuously. Wait until the unit's state - and the defender's, as the map shows it on `target` - has held
        still for a while (or the game asks something). An attacker that takes no hit holds still from the start,
        while the defender goes on losing: the fighter's first look at a bomber's fall came with 16 of its 20 lost."""
        if target is None:
            # A move onto a tile with no foreign unit or city in sight is no attack: nothing to let finish. Waiting for
            # the unit to hold still cost a client seat of a network game 0.8 s a step - its unit's record moves
            # only when the host has taken the move, often later than that (replay7b237: 35-45 s a turn) - and the
            # next step goes in either way. A unit that took damage met something unseen after all: then the wait.
            mine = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
            if mine is None or mine.hp_lost == before.unit.damage:
                return
        def state() -> tuple[int, int, int, int, tuple[int, ...]] | None:
            raw = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
            there = tuple(sorted(u.hp_lost for u in self._p.view.visible_units()
                                 if target is not None and (u.x, u.y) == (target.x, target.y)))
            return None if raw is None else (raw.x, raw.y, raw.hp_lost, raw.moves_spent, there)
        first = state()
        if first is None or (first[0], first[1]) != (before.unit.position.x, before.unit.position.y):
            return                                   # an ordinary move, or the unit is already gone
        last: tuple[int, int, int, int, tuple[int, ...]] | None
        last, since, end = first, time.time(), time.time() + timeout
        while time.time() < end and time.time() - since < quiet:
            if self._p.dialog() is not None:
                return
            now = state()
            if now != last:
                last, since = now, time.time()
            if now is None:
                return
            time.sleep(0.1)

    def _map_mode(self, cur: ActiveUnit) -> str:
        """The map's mode as a player sees it before a drag's press - which of View's Move Pieces / View Pieces the
        menu offers, the status panel's "Viewing Pieces", and whether the game's active unit is still `cur` - for the
        warning on a hold not taken (b829 s3: ships picked from a stack missed the hold, and the keys after it too,
        with no "Viewing Pieces" on the panel)."""
        try:
            g = self._p.view._raw.game()
            return (f"move pieces {'offered' if self._p.can(Line.MOVE_PIECES) else 'greyed'}, view pieces "
                    f"{'offered' if self._p.can(Line.VIEW_PIECES) else 'greyed'}, panel "
                    f"{'viewing' if self._viewing_shown() else 'moving'}, active "
                    f"{'ours' if g.active_unit == cur.unit.id else f'#{g.active_unit}'}")
        except Civ2Error as e:
            return f"mode unread ({e})"

    def _gate_before(self, unit: Unit, what: str) -> None:
        """Waits for the map to take a press again before the click that activates `unit` (the handling and busy
        gates; a modal is the dialog checks' business, View Pieces takes the click), logging a wait over a second."""
        gated = self._map_answers(MAP_GATE_HANDLING | MAP_GATE_BUSY, dialog_ends=True)
        if gated is None or gated >= MAP_GATE_SLOW:
            _log.info(logs.ApiTopic.UNITS, f"{unit.kind} #{unit.id}: the map " +
                      (f"still dropped presses after {MAP_GATE_WAIT:.0f} s" if gated is None else
                       f"held by a dialog after {gated:.2f} s" if self._p.dialog() is not None else
                       f"took presses again after {gated:.2f} s") + f"; then the {what} to activate it",
                      seconds=MAP_GATE_WAIT if gated is None else round(gated, 2))

    def _map_answers(self, gates: int, timeout: float = MAP_GATE_WAIT, dialog_ends: bool = False) -> float | None:
        """Waits for the map to answer the mouse and keys again - none of `gates` shut (InputState.map_gate): in a
        network game a press or key made while the map still handles the last one (the Go To before walking its unit)
        is dropped, the press read as a click. The seconds waited (0.0 at once, or where the server does not say),
        or None when the gates still stood after `timeout`. With `dialog_ends`, a dialog seen standing ends the wait
        (the seconds so far): it holds the gate until answered, and the gesture's own check (`_no_dialog_under`)
        hands it to the caller."""
        began = looked = time.time()
        while True:
            try:
                gate = self._p.client.input_state().map_gate
            except (Civ2Error, ValueError):
                return 0.0
            now = time.time()
            if gate < 0 or not gate & gates:
                return now - began
            if now - began >= timeout:
                return None
            if dialog_ends and now - looked >= MAP_GATE_DIALOG_LOOK:
                looked = now
                if self._p.dialog() is not None:
                    return now - began
            time.sleep(MAP_GATE_POLL)

    def _input_state(self) -> str:
        """The game thread's input state as the record shows it - or why it cannot be read (a DLL before INPUT)."""
        try:
            return str(self._p.client.input_state())
        except (Civ2Error, ValueError) as e:
            return f"unread ({e})"

    def _sent(self, before: ActiveUnit) -> bool:
        """Go To was accepted: the unit is on its way (or already there, or gone)."""
        raw = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
        return raw is None or Position(raw.x, raw.y) != before.unit.position or raw.orders_name == "goto"

    def _not_taken(self, cur: ActiveUnit, step: "GoTo | GoToCity") -> str:
        """Why a Go To left the unit where it was. The game takes the order and drops it at once where it finds no
        path (the unit keeps the target it was given, and stands); otherwise the gesture itself did not take."""
        raw = next((u for u in self._p.view.my_units() if u.index == cur.unit.id), None)
        if isinstance(step, GoTo) and raw is not None and (raw.goto_x, raw.goto_y) == (step.destination.x, step.destination.y):
            return ("the game found no path there (it took the Go To and dropped it: an unreachable target, or a way "
                    "shut by another power's units)")
        read = f"; its Go To target reads ({raw.goto_x},{raw.goto_y})" if raw is not None and raw.goto_x >= 0 else ""
        return f"the unit did not accept Go To (impassable target, or blocked by enemy zone of control?{read})"

    def _bounced(self, before: ActiveUnit, watch: float = 0.8) -> bool:
        """The game accepts Go To, searches for a path and drops the order again if there is none: the unit then stays
        active, without orders and with its moves untouched. (E.g. when the only land route is blocked by a foreign unit.)"""
        end, raw = time.time() + watch, None
        while time.time() < end:
            raw = next((u for u in self._p.view.my_units() if u.index == before.unit.id), None)
            if raw is None or Position(raw.x, raw.y) != before.unit.position or raw.moves_spent != before.moves_spent:
                return False                         # it is moving (or is there/gone)
            time.sleep(0.1)
        active = self._p.active_unit()
        return (raw is not None and raw.orders_name != "goto" and active is not None and active.index == before.unit.id
                and self._p.dialog() is None)

    def _still_up(self, before: ActiveUnit) -> "ActiveUnit | None":
        """The unit of `before` as it stands now, if it still awaits orders - read from its record alone; None when the
        game has gone on to something else (another unit, a question, the end of its moves)."""
        with self._p._raw.snapshot():                   # the situation reads the active unit too: once
            if self._p.situation() != "unit":
                return None
            raw = self._p.active_unit()
        if raw is None or raw.index != before.unit.id:
            return None
        unit = replace(before.unit, position=Position(raw.x, raw.y), orders=UnitOrders.from_name(raw.orders_name),
                       damage=raw.hp_lost)
        return replace(before, unit=unit, moves_spent=raw.moves_spent)

    def _settle_move(self, seen: ActiveUnit) -> None:
        """Waits (at most MOVE_SETTLE_WAIT) until the unit `seen` under way has come to rest: the game resting and the
        unit on the same tile at two readings, or the game gone on to something else."""
        end = time.time() + MOVE_SETTLE_WAIT
        last = seen.unit.position
        while time.time() < end:
            self._p.client.settled(MOVE_SETTLE_STILL_MS, timeout=max(0.0, end - time.time()))
            now = self._still_up(seen)
            if now is None or now.unit.position == last:
                return
            last = now.unit.position
            time.sleep(0.05)

    def _focus_kind(self) -> str:
        """The kind of the game's window that has the keyboard (`GameWindow.kind`; "none", or "unlisted" for a window
        the list does not show): a diagnostic of the keys the game does not take."""
        try:
            focus = self._p.client.input_state().focus
        except Civ2Error:
            return "unknown"
        if not focus:
            return "none"
        return next((w.kind for w in self._p.windows() if w.hwnd == focus), "unlisted")

    def _key_lost(self, before: ActiveUnit, pressed: float) -> bool:
        """The key pressed at `pressed` never reached the game: it has rested since (a move, an attack, a question all
        make it work), and the unit is still up as it was, nothing asked. Against a shim that cannot say how long the
        game has rested, never - a second press could then be a second step."""
        if not self._p.client.knows_when_it_rests():
            return False
        if self._p.client.idle_ms() < (time.time() - pressed) * 1000 - KEY_LOST_SLACK_MS:
            return False
        return not self._changed(before) and self._p.dialog() is None

    def _moved_on(self, before: ActiveUnit) -> bool:
        """The step is over as the map shows it: the unit stands on another tile, another unit is up, or the game asks
        something. A record off the map ((-400, -400), `PlayerView.my_units`) is a move still under way."""
        with self._p._raw.snapshot():
            if self._p.situation() != "unit":
                return True
            raw = self._p.active_unit()
        if raw is None or raw.index != before.unit.id:
            return True
        return raw.x >= 0 and raw.y >= 0 and Position(raw.x, raw.y) != before.unit.position

    def _await_move_shown(self, before: ActiveUnit, direction: Direction) -> None:
        """A move key has changed the unit (`_changed`) but the unit is not yet shown on another tile: the game can
        spend the move or take the unit off the map a moment before it puts it down on the new tile, and a look then
        read a step taken as refused (b383 seat 2: 137 legal Trireme steps in 95 turns "did not move it", the ship on
        the new tile at the next look). Waited for at most MOVE_SHOWN_WAIT; what the game showed is logged."""
        raw = self._p.active_unit()
        first = f"{(raw.x, raw.y)} moves {raw.moves_spent}" if raw is not None else "none"
        start = time.time()
        if self._wait(lambda: self._moved_on(before), MOVE_SHOWN_WAIT):
            _log.info(logs.ApiTopic.UNITS, f"{before.unit.kind} #{before.unit.id} {before.unit.position}: the "
                      f"{direction.name} step was shown {time.time() - start:.2f} s after the unit changed "
                      f"(first {first})", unit=before.unit.id)
        else:
            _log.debug(logs.ApiTopic.UNITS, f"{before.unit.kind} #{before.unit.id} {before.unit.position}: the "
                       f"{direction.name} key changed the unit without moving it (first {first}, moves spent before "
                       f"{before.moves_spent})", unit=before.unit.id)

    def _changed(self, before: ActiveUnit) -> bool:
        """Something happened: the unit moved/got orders, another unit became active, or the game asks something."""
        with self._p._raw.snapshot():                   # the situation reads the active unit too: once
            if self._p.situation() != "unit":
                return True
            raw = self._p.active_unit()
        if raw is None or raw.index != before.unit.id:
            return True
        # An attack does not move the unit: it shows in spent moves and damage (the status panel, the health bar).
        return (Position(raw.x, raw.y) != before.unit.position or UnitOrders.from_name(raw.orders_name) != before.unit.orders
                or raw.hp_lost != before.unit.damage or raw.moves_spent != before.moves_spent)

    @staticmethod
    def _wait(done: Callable[[], bool], timeout: float) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if done():
                return True
            time.sleep(0.05)
        return False

    def _why_not_active(self, situation: str | None = None) -> str:
        s = situation if situation is not None else self._p.situation()
        return {"dialog": "the game is waiting for a decision", "city": "the city window is open",
                "window": "a window is open"}.get(s, "the unit is no longer active (out of moves, or gone)")
