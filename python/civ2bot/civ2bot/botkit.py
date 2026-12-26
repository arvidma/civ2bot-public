"""Bot packages: the format bots are shared in, and how they are loaded.

A bot package is a directory with a manifest and ordinary Python code:

    my-bot/
      bot.toml        [bot] name, version, entry = "module:Class", api = "2", description, author
      bot.py          the class that `entry` points out
      ...             more modules are fine; only the standard library and civ2bot are available to import

The class is created as `Class(player, name)` and run with `play(until_turn)`. `BotBase` below has that form and
does everything a bot needs but does not want to write: the loop over what the game is waiting for, tolerance for a game
that changes under the bot's feet, the memory that survives a restart, and safe answers to the questions every bot
meets. A bot inherits from it and fills in the `on_*` methods; `civ2bot.bots.simple.SimpleBot` is the smallest example.

Each seat has a data directory of its own (`/data` in the container, `CIV2BOT_DATA`) that outlives the bot's container:
its log's records wait there for the log server (civ2bot.logs), and `BotMemory` keeps what the bot wants to carry over a
restart – plans that span many turns should not be lost because the container was restarted after a change in the code.

WARNING: `load_bot()` runs the package's code. Call it only inside the sandbox (`python -m civ2bot.run` in the botbox
container), never on the host. `read_manifest()` only reads text and is harmless.
"""
from __future__ import annotations

import importlib
import math
import os
import pickle
import re
import sys
import time
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from enum import Enum
from typing import Any, Callable, ClassVar, Generic, Protocol, TypeVar, assert_never

from . import logs
from .client import Civ2Error, QuestionPending, ServerGone
from .decisions import Decision
from .diplomacy import Parley
from .rulebook import People
from .events import (CityWindowInTheWay, CivilizationDestroyed, ConnectionLost, OurTurn, ParleyPending, SpaceshipArrived,
                     sections_of)
from .lobby import FinalScore, MoveOrder
from .advisors import score_of
from .plans import PlanRejected
from .player import Player
from .decisions import is_waiting_dialog
from .heartbeat import BotStuck, Heartbeat, Watchdog
from .census import Awaiting
from .turn import (GAME_ENDED, AnySituation, Asked, Attention, ChatOpen, EndOfTurn, GameOver, InCity, Negotiating,
                   SeatLost, Stuck, Told, UnitUp, Viewing, Waiting, WindowUp, host_quit_wait, situation_of)
from .questions import BribeOffer, ChooseSpaceshipPart, CityNews, ContinueMoving, Disembark, HighCouncil, NameCity, \
    TiredAttack
from .units import ActiveUnit, HoldMissed, NoPath, NotTaken, Step, UnitAction
from .civilopedia import MOVE_STEPS
from .plans import Progress
from .rulebook import Domain
from .world import Position, Unit
from .words import Line, Section

API_VERSION = "2"                                    # 2: the bot is made with (player, name); its log is civ2bot.logs
MANIFEST = "bot.toml"
DATA_ENV = "CIV2BOT_DATA"                            # the seat's data directory; set by the runner in the sandbox
MEMORY_FILE = "memory.pickle"
HEARTBEAT_FILE = "heartbeat.json"                    # the bot's heartbeat, in the seat's data directory (heartbeat.py)
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_ENTRY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


class BotError(Exception):
    """The package cannot be used (broken manifest, wrong API version, the entry class is missing)."""


@dataclass(frozen=True)
class BotManifest:
    name: str                                     # a–z, 0–9, - and _; used as directory and container name
    version: str
    entry: str                                    # "module:Class" relative to the package directory
    api: str                                      # which version of the bot API the package is written against
    description: str = ""
    author: str = ""


class Bot(Protocol):
    """What the runner requires of a bot."""

    def __init__(self, player: Player, name: str) -> None: ...

    def play(self, until_turn: int) -> None:
        """Play until the game's turn number reaches `until_turn` (or the game is over)."""


def read_manifest(package: Path, api: str = API_VERSION) -> BotManifest:
    """The package's manifest, checked; `api` is the bot API the library that will run it has (another copy's, for a
    seat that runs its own library: tools/arena.py start --seat-library)."""
    path = package / MANIFEST
    if not path.is_file():
        raise BotError(f"{package}: {MANIFEST} is missing")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8")).get("bot", {})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise BotError(f"{path}: cannot be read ({e})") from None
    missing = [k for k in ("name", "version", "entry", "api") if not isinstance(data.get(k), str)]
    if missing:
        raise BotError(f"{path}: [bot] lacks {', '.join(missing)}")
    manifest = BotManifest(data["name"], data["version"], data["entry"], data["api"],
                           str(data.get("description", "")), str(data.get("author", "")))
    if not _NAME.match(manifest.name):
        raise BotError(f"{path}: name must be a–z, 0–9, - or _ (at most 40 characters): {manifest.name!r}")
    if not _ENTRY.match(manifest.entry):
        raise BotError(f"{path}: entry must have the form \"module:Class\": {manifest.entry!r}")
    if manifest.api != api:
        raise BotError(f"{path}: written for bot API {manifest.api!r}, this installation has {api!r}")
    return manifest


def load_bot(package: Path) -> tuple[BotManifest, type[Bot]]:
    """Imports the package's entry class. RUNS THE PACKAGE'S CODE – only in the sandbox."""
    manifest = read_manifest(package)
    module_name, _, class_name = manifest.entry.partition(":")
    sys.path.insert(0, str(package))
    try:
        module = importlib.import_module(module_name)
    except Exception as e:                           # noqa: BLE001 – anything can go wrong in foreign code
        raise BotError(f"{manifest.name}: the module {module_name!r} could not be imported: {e!r}") from e
    cls = getattr(module, class_name, None)
    if not isinstance(cls, type) or not callable(getattr(cls, "play", None)):
        raise BotError(f"{manifest.name}: {manifest.entry} is not a class with a play() method")
    return manifest, cls


def data_dir() -> Path | None:
    """The seat's data directory, or None when the bot runs without one (tests, a bot run by hand)."""
    value = os.environ.get(DATA_ENV)
    return Path(value) if value else None


class Forgotten:
    """What a memory holds of a class the code no longer has (a hypothesis' record reverted): read as an empty object,
    so the rest of the memory is kept - b1022 lost its whole memory, a breaker's record with it, to H94's
    `DrawnGuard` removed while the match ran, and signed a peace with the Zulus as with a people that broke none."""

    def __new__(cls, *args: object, **kwargs: object) -> "Forgotten":
        return super().__new__(cls)

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __setstate__(self, state: object) -> None:
        pass


def moved_module(module: str, moved: Mapping[str, str]) -> str:
    """The module's name now, by the map of old package names to new ones (`BotBase.MEMORY_MOVED`): a module at or
    under an old name is read under the new one."""
    for old, new in moved.items():
        if module == old or module.startswith(old + "."):
            return new + module[len(old):]
    return module


class _MemoryUnpickler(pickle.Unpickler):
    """Reads a class from a module that has moved under its new name (`moved`); a class of the library's - or of the
    bot's own package (`forgiven`) - no longer there as `Forgotten` (and names it); any other class as pickle does."""

    def __init__(self, f: Any, moved: Mapping[str, str], forgiven: tuple[str, ...]):
        super().__init__(f)
        self.moved, self.forgiven = moved, forgiven
        self.forgotten: set[str] = set()

    def find_class(self, module: str, name: str) -> Any:
        module = moved_module(module, self.moved)
        try:
            return super().find_class(module, name)
        except (AttributeError, ImportError):
            if not any(module == p or module.startswith(p + ".") for p in self.forgiven):
                raise
            self.forgotten.add(f"{module}.{name}")
            return Forgotten


class BotMemory:
    """What a bot remembers across restarts of its container: one object, kept in the seat's data directory.

    `remember()` replaces what was kept (the file is written aside and then moved into place, so a restart in the middle
    of a write leaves the previous memory whole); `recall()` gives it back, or None when there is nothing to recall or
    the file cannot be read (`failure` says why). A class of the library or of the bot's own package removed since is
    read as `Forgotten` (`forgotten` names them), the rest kept; a class whose package was renamed (`moved`) is read
    under its new name. Without a data directory both do nothing.

    The file is pickled: it is the bot's own, written and read only inside the bot's sandbox – never on the host.
    """

    def __init__(self, path: Path | None, moved: Mapping[str, str] | None = None, own: str | None = None):
        self.path = path
        self.moved: Mapping[str, str] = moved or {}  # old module prefix → new (BotBase.MEMORY_MOVED)
        # the packages whose classes, gone, are read as Forgotten: the library's and the bot's own
        self.forgiven: tuple[str, ...] = ("civ2bot",) + ((own,) if own and own != "civ2bot" else ())
        self.failure: str | None = None              # why the last recall() read nothing from a file that was there
        self.forgotten: tuple[str, ...] = ()         # the classes the last recall() read as Forgotten

    @classmethod
    def for_seat(cls, moved: Mapping[str, str] | None = None, own: str | None = None) -> "BotMemory":
        folder = data_dir()
        return cls(folder / MEMORY_FILE if folder is not None else None, moved, own)

    def recall(self) -> object | None:
        if self.path is None or not self.path.is_file():
            return None
        self.failure, self.forgotten = None, ()
        try:
            with self.path.open("rb") as f:
                reader = _MemoryUnpickler(f, self.moved, self.forgiven)
                state: object = reader.load()
            self.forgotten = tuple(sorted(reader.forgotten))
            return state
        except Exception as e:                       # noqa: BLE001 – a memory that cannot be read is forgotten, and said
            self.failure = repr(e)
            return None

    def remember(self, state: object) -> None:
        if self.path is None:
            return
        spare = self.path.with_name(self.path.name + ".new")
        with spare.open("wb") as f:
            pickle.dump(state, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(spare, self.path)

    def forget(self) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)


# --- the base class -------------------------------------------------------------------------------------------------
NAME_LENGTH = 15                     # the longest city name the game keeps
OUR_TURN_IDLE = 60.0                 # seconds our move may stand with no unit active and the game at rest before one is picked
OUR_MOVE_WAIT = 150.0                # seconds a network seat's turn start waits at most for the game to give it its move
                                     # (the seats before ours move a minute or more each late in a match)
OUR_MOVE_POLL = 0.25                 # seconds between the looks while it waits
SIMULTANEOUS_GRACE = 10.0            # seconds a simultaneous game's turn start may show no move of ours before Move Pieces
RESUME_EVERY = 3.0                   # ... and seconds between Move Pieces presses while it still shows none
CITY_PASS_QUIET = 2.5                # seconds a unit up (or the End of Turn prompt) stands with no report of the game's
                                     # pass through our cities before the pass counts as through (the reports of a
                                     # 64-city pass come ~1 s apart, a unit seen up in the gaps: pass 686)
CITY_PASS_WAIT = 120.0               # seconds the turn's start waits at most for that pass (heartbeat advanced)
#: the game's word that our move begins: "It is our turn to move", or with a casualty report (one, or several)
TURN_WORDS = sections_of(OurTurn)


def name_taken(names: list[str], suggested: str) -> bool:
    """Whether the game's suggestion for a new city's name is already one of ours. While the question is up the new
    city already stands under the suggested name, so the name is taken only when another city bears it too (the
    game's list has run out and starts again)."""
    return names.count(suggested) >= 2


def unique_name(name: str, taken: set[str]) -> str:
    """A name for a city whose own is taken: "New Hamburg", then "Hamburg II", "Hamburg III" ..."""
    for candidate in [f"New {name}"] + [f"{name[:NAME_LENGTH - 1 - len(r)]} {r}" for r in ("II", "III", "IV", "V", "VI")]:
        if len(candidate) <= NAME_LENGTH and candidate not in taken:
            return candidate
    n = 2
    while f"{name[:NAME_LENGTH - 4]} {n}" in taken:
        n += 1
    return f"{name[:NAME_LENGTH - 4]} {n}"


_VERSION_KEY = "__memory_version__"


class KitTopic(Enum):
    """What the bot kit's own records are about (stream BOT): what `BotBase` does for every bot."""
    LOOP = "loop"                # the loop: errors, waiting, a seat lost and found again
    MEMORY = "memory"            # the memory over a restart
    STUCK = "stuck"              # the steps out of being stuck
    ANSWERS = "answers"          # the safe answers to the game's questions
    OPTIONS = "options"          # the game's options quieted
    CITIES = "cities"            # cities lost, named, renamed
    GAME_OVER = "game over"      # the game's end


class BotTopic(Enum):
    """Topics for a bot that has no enum of its own (`SimpleBot`): a bot of any size declares its own."""
    PLAN = "plan"
    UNITS = "units"
    CITIES = "cities"
    TURN = "turn"


T = TypeVar("T", bound=Enum)
R = TypeVar("R")


# --- the unit loop: a unit the game keeps bringing up ---------------------------------------------------------------
MAX_ACTIONS_PER_UNIT = 6             # asks a turn before a unit is put to rest (ask_limit: more on land and aloft)
STUCK_AFTER = 3                      # times a unit comes back after its rest was ordered before the turn is ended
SPENT_ASKS = 2                       # times a unit with no moves left is brought up before the turn is ended for it
HELD_UP_END_TURNS = 2                # rounds End Player Turn is pressed for a unit still held up before the unstick
                                     # steps are climbed
HELD_UP_PACE = 8.0                   # seconds each rung of the held-up ladder is given before the next is climbed
HELD_UP_NAP = 0.5                    # seconds the game is given before End Player Turn is pressed again on a rung
#: the game's notices about a parley (a request of ours or another player's) that may come one after another
PARLEY_NOTICES = frozenset({Section.PARLEYOK, Section.PARLEYGOAWAY, Section.PARLEYBUSY, Section.PARLEYCANCEL})
PARLEY_STORM_WAIT = 40.0             # a turn's seconds spent waiting out the parley notices that keep a unit from
                                     # being activated (wait_out_parley)
PARLEY_QUIET = 2.0                   # seconds with no parley notice nor window up: the parley is over
DRAG_MEMORY = 0.97                   # the tally of dragged Go To taken and refused keeps this much a try
DRAG_FAILING_AFTER = 5.0             # refusals in the tally before the drag is judged failing ...
DRAG_FAILING_SHARE = 0.1             # ... while fewer than this share of them were taken
DRAG_STREAK = 3                      # or this many refused in a row, none taken between


class Mover(Protocol):
    """What the unit loop reads of a unit's type: `rulebook.UnitType` has it, and so may a bot's reduction of it."""
    @property
    def domain(self) -> Domain: ...
    @property
    def moves(self) -> int: ...


def asks_counted(asks: int, seen: set[Position], here: Position) -> int:
    """The asks charged to a unit this turn, after one more on `here`: only an ask on a tile it has already been asked
    on counts, since a unit that reaches a new tile each time is getting on. A railroad costs no moves, so no limit on
    steps fits it (b541 t370: a Cannon on its way to attack, put to sleep at the far end of the rails, among 254
    "asked" warnings of seven seats on land units). `seen` is the turn's tiles, added to here."""
    charged = asks + 1 if not seen or here in seen else asks
    seen.add(here)
    return charged


def ask_limit(kind: Mover | None) -> int:
    """How many times a turn a unit is asked for before it is put to rest: an aircraft flies in single steps near its
    target and must not be put to sleep in the air; a unit on land takes a step an ask, MOVE_STEPS a move along a road
    (b381: Spies walking a road home were put to sleep after 7 steps)."""
    if kind is None:
        return MAX_ACTIONS_PER_UNIT
    if kind.domain is Domain.AIR:
        return max(MAX_ACTIONS_PER_UNIT, 2 * kind.moves + 4)
    if kind.domain is Domain.GROUND:
        return max(MAX_ACTIONS_PER_UNIT, MOVE_STEPS * kind.moves + 1)
    return MAX_ACTIONS_PER_UNIT


def held_up_step(asks: int, limit: int, waited: float = math.inf) -> int | None:
    """What a unit asked for `asks` times this turn gets once its rest (`ask_limit`) and STUCK_AFTER more asks are
    past: None while it is not that far; 0 for HELD_UP_END_TURNS rounds - End Player Turn; then the unstick step,
    0-based, one further each round, the last of which leaves the process to the runner. Bounded, where it was not:
    b625 s1 t380 - a Fanatics the game kept bringing up after Sleep was ordered, End Player Turn went unheard
    (attention UNIT, no dialog) and the loop went round for 40 minutes logging nothing; every press counted as
    progress to the heartbeat, so the watchdog saw nothing. Paced by time as well (`waited`: seconds since the
    ladder's first End Player Turn for the unit): rung k no sooner than k x HELD_UP_PACE - the game brings a unit up
    about ten times a second, and b669 s1/s3 climbed from End Player Turn to "leave" in 3-4 s, before the End of Turn
    prompt could follow, each costing a restart of 2-7 minutes."""
    over = asks - limit - STUCK_AFTER
    if over <= 0:
        return None
    by_asks = 0 if over <= HELD_UP_END_TURNS else over - HELD_UP_END_TURNS
    return by_asks if waited == math.inf else min(by_asks, int(waited // HELD_UP_PACE))


def network_wait_rung(step: int | None, moves_left: Fraction, networked: bool) -> int | None:
    """The rung of the held-up ladder (`held_up_step`) for a unit up with `moves_left`: in a network game a unit with
    no moves at all stays up after our End press until every other player has ended (b821 s2 t94-222) - waiting for
    the others is no holdup, and nothing above End Player Turn is pressed for it."""
    if step is not None and networked and moves_left <= 0:
        return 0
    return step


def spent_hold(moves_left: Fraction, asks: int) -> bool:
    """Whether a unit brought up `asks` times this turn with `moves_left` holds the turn on itself: no moves at all
    (the status panel's Moves: 0) and asked again past SPENT_ASKS - no order moves it, and the turn is ended for it
    rather than asked to its rest and beyond (b669 s3, b661 s3: Settlers asked seven times, put to sleep and asked
    again before the turn was ended)."""
    return moves_left <= 0 and asks > SPENT_ASKS


def rest_orders(sea: bool, aboard: bool, in_city: bool) -> tuple[UnitAction, ...]:
    """The orders a unit that keeps coming back is put to rest with, the first offered taken. Outside a city a ship -
    and a land unit on a ship's deck - is skipped first: the game wakes it from Sleep at once and offers it again
    (b111's Trireme held up three turns running; b651 s2's eight Engineers up again after their rest every turn
    until their ferry landed)."""
    if (sea or aboard) and not in_city:
        return (UnitAction.SKIP_TURN, UnitAction.SLEEP, UnitAction.FORTIFY)
    return (UnitAction.SLEEP, UnitAction.FORTIFY, UnitAction.SKIP_TURN)


def rest_choice(rest: tuple[UnitAction, ...], offered: frozenset[UnitAction], again: int) -> UnitAction | None:
    """The rest order for a unit put to rest for the `again`-th time this turn (0 the first): the next of `rest`
    offered each time, the last kept once they run out - a rest the game does not hold is not ordered again (b979 s2
    t200: Settlers on a Trireme's deck put to Sleep at every ask, up again each time; Skip Turn holds on a deck)."""
    choices = [o for o in rest if o in offered]
    return choices[min(again, len(choices) - 1)] if choices else None


@dataclass(frozen=True)
class HeldUp:
    """A unit held up past its rest (`BotBase.held_up_rung`): the rung of the ladder it gets - 0 End Player Turn,
    k the unstick step k - 1 - whether the ladder begins with this ask, and whether it is held for having no moves
    left at all (`spent_hold`)."""
    rung: int
    begun: bool
    spent: bool
    climbed: int                     # the highest rung climbed for it before this ask
    began: float                     # when its ladder began (monotonic)


@dataclass(frozen=True)
class ParleyWait:
    """What `BotBase.wait_out_parley` met: whether a parley was up at all, the notices answered and the moves made in
    the negotiation window, the seconds spent, and whether the way is clear now (no other question up)."""
    seen: bool
    notices: int
    windows: int
    seconds: float
    clear: bool


class GoToEnd(Enum):
    """What became of a Go To (`BotBase.go_to_target`)."""
    TAKEN = "taken"                  # the unit is on its way
    INTERRUPTED = "interrupted"      # a question of the game's came up on the way and was answered: the unit comes up
                                     # again - the Go To did not fail, it was never seen through
    MISSED = "missed"                # the drag's gesture failed (HoldMissed), not the target: a step of one's own
    NO_PATH = "no path"              # the game's path search found none, or the target was not taken (NoPath,
                                     # NotTaken): another way may be stepped along
    REFUSED = "refused"              # refused for another reason


@dataclass(frozen=True)
class GoToOutcome:
    end: GoToEnd
    progress: "Progress[ActiveUnit, Step]"
    dragged: bool = True             # False: taken by the Go To list to a city of ours


class BotBase(Generic[T]):
    """The frame of a bot: the loop, the memory and the safe answers. A bot fills in what it wants to decide.

    `play()` waits for what the game wants (`Attention`) and hands it to one method each:

        on_turn_start()     the first time the game waits for us in a new turn (before the first unit)
        on_unit(active)     a unit waits for orders                          default: Fortify / Sleep / Skip Turn,
                                                                             a unit held up past its rest the ladder
                                                                             (unit_held_up)
        on_city_screen()    the city window is open                          default: close it
        on_decision(d)      the game asks something                          default: the safe answers below, then
                                                                             the game's own default
        on_parley(talk)     a human player's negotiation window is open      default: End Negotiations
        on_chat()           the chat window is open                          default: log the last line, close it
        on_end_of_turn()    every unit has moved; the turn is ended after it default: nothing
        on_cities_lost(at)  cities of ours gone since our last turn (taken,  default: log them
                            or destroyed - a city of one is razed, and then
                            no notice names it)
        on_game_over(score) the game has run its course; playing stops       default: log the score

    The safe answers are what every bot needs to know about the game's questions, whatever it plays for. Each is a
    method of its own, so that a bot can answer differently:

        answer_long_move    "Continue moving unit?" - yes a few times, then the journey is called off (a unit already
                            where it was sent asks again the moment it is answered)
        answer_city_news    a city's news ("Rome builds Settlers") - Continue, not Zoom to City: the city window
                            it would open holds the turn up until it is closed
        answer_council      the High Council - No thanks: its screen covers the map
        answer_city_name    a new city's name - the game's suggestion unless another city of ours has it already:
                            the API addresses cities by name
        answer_unasked_bribe  a foreign unit's price met by an agent on its way - Forget it (the espionage API
                            answers the offers it asks for)
        answer_tired_attack an attack ordered with part of a move left - Charge: the attack was the bot's order
        answer_landfall     a unit aboard stepping ashore - Make Landfall: the step was the bot's order

    At the start of each turn cities that share a name are renamed (`rename_duplicate_cities`), and a city window
    left open is closed before the turn is ended (it would hold the next turn up).

    Errors: a `Civ2Error` means the game changed between reading and acting - the loop reads again. Any other error
    is logged and the loop goes on; twenty in a row end the bot, so that a bug that never goes away is seen.

    Log: `self.log` is the bot's own (stream BOT, the topics the bot was made with: an enum of its own, `BotTopic` for
    a small bot); `self.log.info(Topic.X, "text", field=value)`. What the kit does for the bot goes to `self.kit`
    (`KitTopic`). See civ2bot.logs.

    Memory: `remember()` keeps every attribute of the bot but the connection (`NOT_REMEMBERED`) in the seat's data
    directory at the start and the end of each turn; `play()` recalls it once, so a restarted bot goes on with its
    plans. Keep attributes picklable. A memory written under another `MEMORY_VERSION` is forgotten rather than
    taken up: raise it when the shape of what the bot keeps changes. (A renamed class makes the old memory
    unreadable, and it is forgotten too; a renamed package is named in `MEMORY_MOVED`, old prefix to new.)
    """

    # the connection, the runner's gifts - and the game options quieted: looked at once a run, so that options added
    # to QUIET_OPTIONS reach a bot whose memory says it quieted the game before (the Civilopedia on advances stayed on
    # in every campaign seat that had been quieted without it)
    NOT_REMEMBERED: frozenset[str] = frozenset({"p", "name", "log", "memory", "set_up_anew", "game_pid",
                                                "first_turn_seen", "quieted", "quiet_blocked", "heartbeat", "kit", "stuck_level",
                                                "stuck_progress", "last_active", "move_word_at", "parley_waiting",
                                                "city_pass_through", "city_pass_unsure",
                                                "awaiting_city_pass", "move_order", "move_order_read"})
    MEMORY_VERSION = 1               # the shape of what the bot keeps; a memory of another version is forgotten
    #: packages of the bot's whose classes a memory names under an old module name: old prefix → new
    MEMORY_MOVED: ClassVar[Mapping[str, str]] = {}
    LONG_MOVE_TRIES = 3              # times a unit's journey is continued in one turn before it is called off
    MAX_REFUSALS = 150               # Civ2Errors in a row (~1 min without a successful round): the game is gone
    MAX_FAILURES = 20                # other errors in a row: a bug that does not go away

    def __init__(self, player: Player, name: str, topics: type[T]):
        self.p, self.name = player, name
        self.log = logs.Log(logs.Stream.BOT, topics, bot=name)      # the bot's own record: its topics
        self.kit = logs.Log(logs.Stream.BOT, KitTopic, bot=name)    # ... and what the kit does for it
        self.memory = BotMemory.for_seat(self.MEMORY_MOVED, type(self).__module__.split(".")[0])
        folder = data_dir()
        self.heartbeat = Heartbeat(folder / HEARTBEAT_FILE if folder is not None else None)
        self.stuck_level = 0                         # how far up the steps out of being stuck (unstick) this stretch is
        self.stuck_progress = -1                     # ... and the heartbeat's progress when it was last climbed
        self.last_active = -1                        # the unit last awaiting orders (a new one is progress)
        self.turn_started = -1                             # the turn on_turn_start() last ran for
        self.ended_turn = -1                               # the turn on_end_of_turn() ran for, nothing done since
        self.turns_begun = 0                               # turns this seat has begun to play, restarts included
        self.set_up_anew = False                           # the world was retired before our first turn, for another
        self.first_turn_seen: int | None = None            # the game's turn when this process first looked at it
        self.game_pid: int | None = None                   # the game process we play in (PING): a new one was started again
        self.cities_held: frozenset[Position] = frozenset()   # our cities' tiles at the start of our last turn
        self.cities_held_turn = -1                         # ... and that turn
        self.long_moves: dict[int, int] = {}               # unit → times its journey was continued this turn
        self.game_over = False
        self.final_score: tuple[str, ...] = ()             # what the closing screens said
        self.quieted = False                        # the game options a practised player turns off, turned off
        self.quiet_blocked = False                  # ... and what held them up, said once
        self.asked: dict[tuple[int, str, str], int] = {}  # (turn, question) → times answered, to see a loop
        self.last_word: CivilizationDestroyed | SpaceshipArrived | None = None   # the notice that may have ended it
        self.last_word_turn = -1                     # ... and the turn it came in
        self.seat_lost = False                     # the host's connection is lost: waiting to be joined to the game again
        self.network_game = False                  # other humans play this game (seen at our turn's start)
        self.move_order: MoveOrder | None = None   # ... and whether they move one after another or at once (the game's
        self.move_order_read = False               # profile, read once a run: learn_move_order)
        self.move_word_at: float | None = None     # when "It is our turn to move" was last answered (monotonic)
        self.move_word_seen = False                # the game shows that word: a hosted game, with one human too
        self.city_pass_through = False             # the game's pass through our cities after the word waited for
        self.city_pass_unsure = False              # ... and its end not seen (the wait timed out)
        self.awaiting_city_pass = False            # within await_city_pass (answers given there do not wait again)
        self.our_people: People | None = None             # our people, seen at our turn's start
        self.idle_in_our_turn_since: float | None = None   # our move, the game at rest, and no unit of ours active
        self.actions: dict[int, int] = {}                  # unit → asks this turn (count_ask)
        self.asked_on: dict[int, set[Position]] = {}       # unit → the tiles it was asked on this turn (asks_counted)
        self.held_up: dict[int, tuple[float, int]] = {}    # unit → when its ladder began this turn, the last rung climbed
        self.parley_waited: tuple[int, float] = (-1, 0.0)  # (turn, seconds) spent waiting out parley notices
        self.parley_waiting = False                        # within wait_out_parley (answer_pending does not wait again)
        self.drag_record = (0.0, 0.0)                      # dragged Go To taken and refused, a decaying tally
        self.drag_tried = -1                               # the turn a dragged Go To was last asked for
        self.drag_streak = 0                               # dragged Go To refused since the last one taken

    # --- memory and log -------------------------------------------------------------------------------------------
    def remember(self) -> None:
        """Keeps the bot's whole state (every attribute but the connection) in the seat's memory."""
        try:
            self.memory.remember({**{k: v for k, v in vars(self).items() if k not in self.NOT_REMEMBERED},
                                  _VERSION_KEY: self.MEMORY_VERSION})
        except Exception as e:                         # noqa: BLE001 – a memory that cannot be written must not end the match
            self.kit.error(KitTopic.MEMORY, f"could not remember: {e!r}", error=e)

    def recall(self) -> None:
        """Takes up the state from the last `remember()`, if there is one. Called once, when `play()` starts."""
        state = self.memory.recall()
        failure: str | None = getattr(self.memory, "failure", None)
        forgotten: tuple[str, ...] = getattr(self.memory, "forgotten", ())
        if failure is not None:
            self.kit.error(KitTopic.MEMORY, f"could not recall its memory, starting without it: {failure}",
                           failure=failure)
        if forgotten:
            self.kit.warning(KitTopic.MEMORY, f"recalled its memory with classes the code no longer has read as empty: "
                             f"{', '.join(forgotten)}", forgotten=list(forgotten))
        if not isinstance(state, dict):
            return
        if state.get(_VERSION_KEY) != self.MEMORY_VERSION:
            self.kit.warning(KitTopic.MEMORY, f"forgot a memory of another shape (version {state.get(_VERSION_KEY)}, "
                             f"not {self.MEMORY_VERSION})")
            return
        if state.get("game_over"):
            # the game ended for the people this memory belongs to; a bot started again in the same seat plays
            # another - the game fills a destroyed people's place anew, and the referee joins the seat to it (b046's
            # seventh seat: the Americans destroyed, and the Americans born again from a settler) - so it starts fresh
            self.kit.info(KitTopic.MEMORY, f"the memory is of a game that ended for its people (turn "
                          f"{state.get('turn_started')}): starting anew")
            self.memory.forget()
            return
        for k, v in state.items():
            if k in self.NOT_REMEMBERED or k == _VERSION_KEY:
                continue
            # the attribute's kind is the code's, its contents the memory's: a plain dict remembered by an earlier
            # version fills the dict subclass the bot holds now (strategist.recent.Recent) rather than replacing it
            mine = vars(self).get(k)
            if isinstance(mine, dict) and isinstance(v, dict) and type(mine) is not type(v):
                mine.clear()
                mine.update(v)
            else:
                vars(self)[k] = v
        last = getattr(self, "last_word", None)
        if last is not None and not isinstance(getattr(last, "people", None), People):
            self.last_word = None                      # a notice remembered before its peoples were People objects
        if not isinstance(getattr(self, "our_people", None), (People, type(None))):
            self.our_people = None                     # remembered as names by an earlier version: read anew
        self.after_recall()
        self.kit.info(KitTopic.MEMORY, f"recalled its memory ({len(state) - 1} items)")

    def after_recall(self) -> None:
        """For a bot to bring a memory written by an earlier version up to the shapes the API gives now."""

    # --- the loop --------------------------------------------------------------------------------------------------
    def play(self, until_turn: int, timeout: float | None = None) -> None:
        """Plays until the turn number reaches `until_turn`, the game is over, or `timeout` seconds have passed."""
        end = time.time() + timeout if timeout is not None else float("inf")
        failures = refusals = 0
        gave_up = False
        self.recall()
        self.game_pid = self._game_pid()
        watchdog = None
        if self.heartbeat.path is not None:          # a seat of a match: the heartbeat, and the watchdog on it
            self.p.client.on_call = self.heartbeat.on_call
            watchdog = Watchdog(self.heartbeat)
            watchdog.start()
        try:
            while time.time() < end:
                try:
                    try:
                        if self.game_over or self.set_up_anew:
                            return
                        turn = self.p.world.clock().turn
                        if self.first_turn_seen is None:
                            self.first_turn_seen = turn
                        if turn >= until_turn:
                            return
                        self._observe(turn)
                        a = self.p.turn.wait(timeout=4.0)           # waiting on the game's changes where it counts them
                        self.act(situation_of(self.p, a))
                        failures = refusals = 0
                    except Civ2Error as e:             # the state changed between reading and acting
                        refusals += 1
                        if refusals >= self.MAX_REFUSALS:
                            raise
                        # a bot server that does not answer is a game being started again (a revive, a deploy): a
                        # look a second, said every tenth time - said every third of a second it was the campaign's
                        # commonest log line (6,759 "Name or service not known" in a week)
                        gone = isinstance(e, ServerGone)
                        if not gone or refusals % 10 == 1:
                            (self.kit.warning if gone else self.kit.debug)(
                                KitTopic.LOOP, f"waiting: {e}" + (f" ({refusals} looks)" if gone and refusals > 1 else ""),
                                refusals=refusals)
                        time.sleep(1.0 if gone else 0.3)
                    except Exception:                  # noqa: BLE001 – an error in the bot's logic must not end the match
                        failures += 1
                        self.kit.exception(KitTopic.LOOP, f"unexpected error ({failures} in a row)", failures=failures)
                        if failures >= self.MAX_FAILURES:
                            raise
                        time.sleep(min(5.0, 0.5 * failures))
                except BotStuck as stuck:
                    try:
                        self.act(Stuck(Attention.WAITING, stuck.reason))
                    except BotStuck:
                        pass                           # stuck while getting unstuck: the next round climbs on
        except BaseException:
            gave_up = True                             # an error that did not go away, or the game gone
            raise
        finally:
            if watchdog is not None:
                watchdog.stop()
            # the last word: no move of ours goes on, whatever the last look saw - a file left saying "our move" read as a
            # bot gone quiet in it (b022's fourth seat, after the game's end)
            # "gave up" is not "done": the supervisor starts a bot that gave up again (the bot of b109's host gave up on
            # a memory of an older shape and, its heartbeat saying "done" at the turn its game stood at, was taken for
            # one that had played to the end - the match stood an hour)
            self.heartbeat.ours, self.heartbeat.call = False, None
            self.heartbeat.note("gave up" if gave_up else "done")
            self.heartbeat.write(force=True)

    def _observe(self, turn: int) -> None:
        """The heartbeat's look at the game each round: the turn, whose move (`heartbeat.ours`, read by the rest of
        the round too), the game's change counter. The turn is the log's too: the records from here on belong to it."""
        logs.set_turn(turn)
        try:
            g = self.p._raw.game()
            # our move: the game shows it as ours, and our End has not taken (a network game shows our move until the
            # other humans have ended theirs - a simultaneous one always)
            ours = g.current_civ == g.human_civ and not self.p.turn.handed_over()
            self.heartbeat.observe(turn, ours, self.p.client.changes())
        except (Civ2Error, AttributeError):
            pass

    def unstick(self, reason: str, step: int | None = None) -> None:
        """What a player does when the game seems to have stopped: something, anything, that moves it on. A bot whose
        call to the game hangs, or whose move goes nowhere (heartbeat.py), climbs UNSTICK_STEPS one interruption at a
        time; progress in the game starts it from the bottom again. The last step ends the bot's process: the runner
        (`supervise`) starts it again, with what it remembers. A bot that counts its own tries names the step (0-based):
        a unit the game keeps bringing up although End Player Turn was pressed is progress by the heartbeat's count
        (every press comes back), and the count from the bottom would never climb."""
        if step is not None:
            level = min(step, len(self.UNSTICK_STEPS) - 1)
        else:
            if self.heartbeat.progressed != self.stuck_progress:
                self.stuck_level = 0
            level = min(self.stuck_level, len(self.UNSTICK_STEPS) - 1)
            self.stuck_level += 1
            self.stuck_progress = self.heartbeat.progressed
        what, climb = self.UNSTICK_STEPS[level]
        # said without asking the game (say() reads the turn from it): a game that does not answer is a likely cause
        self.kit.warning(KitTopic.STUCK, f"STUCK: {reason} - step {level + 1}: {what}", step=level + 1)
        try:
            climb(self)
        except Exception as e:                       # noqa: BLE001 - a step that fails leaves the next one to try
            self.kit.warning(KitTopic.STUCK, f"that step did not go through: {e}", step=level + 1, error=e)

    def _unstick_clear(self) -> None:
        self.p.turn.clear()
        self.answer_pending()

    def _unstick_close(self) -> None:
        self.p.turn.close_city()
        self.p.turn.resume_moving()
        d = self.p.dialog()
        if d is not None and d.buttons and not is_waiting_dialog(d.section, d.buttons):
            self.p.answer(button=d.buttons[0])

    def _unstick_unit(self) -> None:
        active = self.p.units.active()
        if active is not None:
            self.p.units.commit(self.p.units.plan(active).order(UnitAction.SKIP_TURN))
        else:
            self.pick_a_unit()

    def _unstick_end_turn(self) -> None:
        if self.p.can(Line.END_PLAYER_TURN):
            self.p.do(Line.END_PLAYER_TURN)

    def _unstick_leave(self) -> None:
        raise SystemExit("stuck: the steps are climbed")

    #: the steps out of being stuck, one per interruption while nothing moves on: each does more than the one before
    UNSTICK_STEPS: tuple[tuple[str, Callable[["BotBase[Any]"], None]], ...] = (
        ("clear the screen and answer what is asked", _unstick_clear),
        ("close windows, leave view mode, answer a dialog", _unstick_close),
        ("set the active unit aside, or pick one", _unstick_unit),
        ("end the turn", _unstick_end_turn),
        ("leave: the runner starts the bot again", _unstick_leave))

    def _game_pid(self) -> int | None:
        """The game process's id, as the bot server's PING gives it."""
        try:
            m = re.search(r"pid=(\d+)", self.p.client.ping())
        except Civ2Error:
            return None
        return int(m[1]) if m else None

    def step(self, a: Attention) -> None:
        """One round: hands what the game waits for to the method for it (`act`, on the situation behind `a`)."""
        self.act(situation_of(self.p, a))

    def act(self, s: AnySituation) -> None:
        """One round of the loop: the situation, one object of a closed set with its payload, handed to the method
        for it. A bot that wants to handle a situation itself overrides the hook (`on_unit`, `on_decision` ...) or
        this, matching on the situation."""
        a = s.attention
        self.heartbeat.note(a.value)
        if isinstance(s, Stuck):
            self.unstick(s.reason)
            return
        if isinstance(s, SeatLost):
            time.sleep(2.0)                        # the referee's to join again; the loop looks again after a moment
            return
        if self.seat_lost:
            # Lost the host: the game dropped to the main menu, and goes on without this seat, its people under the AI.
            # The referee joins it again (Lobby.rejoin) through the same menus; a bot answering them too would fight it.
            if not self.p.lobby.in_game():
                self.act(SeatLost(Attention.WAITING))   # one level: SeatLost is handled above, before this check
                return
            self.seat_lost = False
            self.kit.info(KitTopic.LOOP, "back in the game")
        if a is Attention.GAME_OVER and host_quit_wait(self.p.windows()) is not None and not self._ended_for_us() \
                and not self.p.turn.at_game_end():
            # The host's quit box without the game having ended for us: the host's own people were destroyed, and the
            # game moves its hosting to another seat ("The Host is transferring to a new machine") and goes on. Long
            # run E's fourth seat stopped playing there, and the match stood.
            return
        if a is Attention.GAME_OVER and self.game_pid is not None and self._game_pid() not in (None, self.game_pid):
            # Our game was started again (supervise revives a seat whose game crashed or fell out of step): its main
            # menu is not the game's end. The referee joins the seat to the match again; the bot waits for that.
            self.game_pid = self._game_pid()
            self.seat_lost = True
            self.kit.warning(KitTopic.LOOP, "our game was started again: waiting to be joined to the match again")
            return
        if a is Attention.GAME_OVER and self.network_game and not self._ended_for_us() \
                and not self.p.turn.at_game_end() and self.p.lobby.at_main_menu():
            # A network game's main menu before its end, our people not destroyed: the connection to the host lost
            # without our seeing it said (b021's second seat was governing its cities). The game goes on, our people
            # under the AI, and the referee joins the seat again; the bot waits for that.
            self.seat_lost = True
            self.kit.warning(KitTopic.LOOP, "the game left for the main menu before its end: waiting to be joined to the game again")
            return
        if a is Attention.GAME_OVER and self.turns_begun <= 1 and self._at_the_opening():
            # Before our first turn, or on it, in a world at its opening: the world is being set up anew - the referee
            # retires a start that placed too few peoples and makes another, and may do so after the bot has begun its
            # first turn (b074). No new game is over at its first turn. Its closing screens are the referee's to
            # answer; the runner waits for the next. A game loaded late (a reprise from a save at or past the game's
            # end) is over for real at our first turn: it goes on to GameOver below, and the bot is done.
            self.set_up_anew = True
            return
        if isinstance(s, (UnitUp, EndOfTurn)) and self.p.world.clock().turn != self.turn_started:
            if self.await_city_pass() == "interrupted":
                return                                 # something else up: the loop's to handle, then back here
            self.start_turn()
            return
        match s:
            case GameOver():
                # The game ends at the last year and goes back to the main menu by itself. A bot that answers on
                # cannot win anything: it would be setting up somebody else's next game.
                score = self.p.lobby.closing_score()
                self.game_over = True
                self.final_score = tuple(score.lines)
                self.on_game_over(score)
                self.remember()                        # the score kept with the memory, for whoever reads it later
            case Asked(decision=d) | Told(decision=d):
                self.ended_turn = -1
                self._note_last_word(d)
                self.on_decision(d)
                if isinstance(d.event, ConnectionLost) and d.event.player is None:
                    self.seat_lost = True
                    self.kit.warning(KitTopic.LOOP, "the connection to the host is lost: waiting to be joined to the game again")
                self.break_a_loop(d.topic, d.message)
            case InCity():
                self.on_city_screen()
            case Negotiating(talk=talk):
                if talk is not None:
                    self.on_parley(talk)
            case ChatOpen():
                self.on_chat()
            case WindowUp():
                self.p.turn.close_window()
            case Viewing():
                self.p.turn.resume_moving()
            case UnitUp(unit=active):
                # no city window stays open past the city's own business: behind it the game's questions come back
                # as soon as they are answered, and its menus are shut (the class of stall of long run big, t257, t425)
                self.p.turn.close_city()
                if active.unit.id != self.last_active:   # another unit up: the turn goes on, whatever the counter says
                    self.last_active = active.unit.id
                    self.heartbeat.advanced()
                self.heartbeat.note(f"#{active.unit.id} {active.unit.kind}")
                self.ended_turn = -1
                self.on_unit(active)
            case EndOfTurn():
                if self.ended_turn != self.turn_started:
                    # once a turn, unless something was done since: in a network game the prompt stands until every
                    # player has ended their turn, and the whole memory was written at every press (b821)
                    self.on_end_of_turn()
                    self.remember()
                    self.ended_turn = self.turn_started
                self.move_word_at = None               # our move is over: the next word is the next turn's
                self.p.turn.end_turn()
                time.sleep(0.5)
            case Waiting():
                if self._idle_in_our_turn():
                    self.pick_a_unit()
                elif isinstance(self.last_word, SpaceshipArrived) and host_quit_wait(self.p.windows()) == "client":
                    # a spaceship has landed and the host has closed the game: a client is told to wait for a host
                    # that is "transferring to a new machine", which never comes - the game is over here too
                    self.act(GameOver(Attention.GAME_OVER))
            case SeatLost() | Stuck():
                pass                                   # handled above, before the screen's own situations
            case _ as never:
                assert_never(never)

    def _profiled(self, what: Callable[[], None]) -> None:
        """Runs `what` - under cProfile where CIV2BOT_PROFILE is set, the statistics of each turn written to the seat's
        data directory (profile-tNNN.pstats) for `python -m pstats`."""
        folder = data_dir()
        if not os.environ.get("CIV2BOT_PROFILE") or folder is None:
            what()
            return
        import cProfile
        profile = cProfile.Profile()
        try:
            profile.runcall(what)
        finally:
            profile.dump_stats(str(folder / f"profile-t{self.turn_started:03d}.pstats"))

    def _idle_in_our_turn(self) -> bool:
        """Our move, nothing on the screen, the game at rest - and no unit of ours active, for OUR_TURN_IDLE seconds.
        After a Disband the game sometimes activates no other unit (b022's Egyptians, turn 250: 22 minutes, while the
        host waited on them)."""
        try:                               # whose move it is was read this round (_observe)
            ours = self.heartbeat.ours and self.p.dialog() is None and self.p.client.idle_ms() >= 5000
        except (Civ2Error, AttributeError):
            ours = False
        if not ours:
            self.idle_in_our_turn_since = None
            return False
        self.idle_in_our_turn_since = self.idle_in_our_turn_since or time.time()
        return time.time() - self.idle_in_our_turn_since >= OUR_TURN_IDLE

    def await_our_move(self) -> str:
        """Before the turn's first order to a unit: in a network game the turn begins - the counter moved on, our
        cities' reports answered - before the game gives us our move ("It is our turn to move", OURTURNTOMOVE, once
        the players before us have moved). Until then no unit is up and a unit clicked comes up with no moves: its
        order refused and its task given up for the turn (b821 s2: 15 such refusals in 6 of 26 turns). A player sees
        it so: in our move the game puts up a unit, or - none left to move - the status panel's "End of Turn (Press
        ENTER)"; before it the panel shows neither, only "Viewing Pieces" (b821 s2 t310, a second client: 51 s so,
        then 12 s with the turn ours, the notice coming, before the first unit; the record's moves and the notice
        tell it apart less well - the notice comes in a fifth of the turns). That is waited out (the game's questions
        answered as they come), OUR_MOVE_WAIT at most. Says how it ended: "single" (not a network game), "moving" (no
        wait), "given" (the move came), "timeout"."""
        if not self._shows_move_word():
            return "single"
        began, waited, resumed = time.monotonic(), False, 0.0
        while True:
            a = self.p.turn.attention()
            if a is Attention.DECISION and time.monotonic() - began < OUR_MOVE_WAIT:
                self.answer_pending()
                continue
            if a not in (Attention.END_OF_TURN, Attention.WAITING) or self._end_of_turn_shown():
                break
            now = time.monotonic()
            if a is Attention.END_OF_TURN and self.move_order is MoveOrder.SIMULTANEOUS \
                    and (self._word_answered() or now - began >= SIMULTANEOUS_GRACE) and now - resumed >= RESUME_EVERY \
                    and self.p.status_shows(Line.VIEWING_PIECES):
                # a simultaneous game shows our move for as long as the turn lasts, and its map can stand in view mode
                # with no unit up and no End of Turn prompt while the move is ours (following the other human's
                # units): a player leaves it with View → Move Pieces, and the unit or the prompt comes up (simon2 t31
                # waited out the whole OUR_MOVE_WAIT)
                resumed = now
                self.p.turn.resume_moving()
                continue
            if not waited:
                self.heartbeat.advanced()      # the wait is the game's, bounded below the watchdog's PROGRESS_STUCK
            waited = True
            if time.monotonic() - began >= OUR_MOVE_WAIT:
                self.kit.info(KitTopic.LOOP, f"our move not given in {OUR_MOVE_WAIT:.0f} s (no unit up, no End of "
                                             "Turn prompt): going on", waited=OUR_MOVE_WAIT, ending="timeout")
                return "timeout"
            self.heartbeat.note("waiting for our move")
            time.sleep(OUR_MOVE_POLL)
        if not waited:
            return "moving"
        seconds = time.monotonic() - began
        self.kit.info(KitTopic.LOOP, f"our move given after {seconds:.1f} s ({a.value})", waited=round(seconds, 1),
                      ending="given")
        return "given"

    def _shows_move_word(self) -> bool:
        """Whether the game gives our move with its word: a network game, or a hosted game with one human seat (its
        word shows as a client's, b1232) - known once the word has been seen."""
        return self.network_game or self.move_word_seen

    def _word_answered(self) -> bool:
        """The word that our move begins was answered within OUR_MOVE_WAIT, in this move (EndOfTurn forgets it)."""
        at = self.move_word_at
        return at is not None and time.monotonic() - at < OUR_MOVE_WAIT

    def await_city_pass(self) -> str:
        """After the word that our move begins, the game goes through our cities - a bought box delivered, the turn's
        shields added, each report (BUILT, CARAVANBUILT, BADBUILD, DISORDER, SUPPORT) holding the rest until answered -
        for the host as for a client (pass 686, measured on duel.sav hosted). Between two reports the state reads
        for a moment as a unit up: a turn started there reads cities not yet gone through. A player sees the pass
        end when a unit is put up and stays up (or the End of Turn prompt shows): that is waited for - a unit up or
        the prompt across CITY_PASS_QUIET with no new report, the reports answered as they come - CITY_PASS_WAIT at
        most, the heartbeat advanced ("API never stuck"). Once per word. Says how it ended: "none" (no word answered
        in this move, or seen through already), "through", "timeout", "interrupted" (another situation up: a window,
        a city screen - the loop's to handle; asked again at the next unit up)."""
        if not self._shows_move_word() or not self._word_answered() or self.city_pass_through \
                or self.awaiting_city_pass:
            return "none"
        began = time.monotonic()
        quiet_since: float | None = None
        reports = 0
        self.awaiting_city_pass = True
        self.heartbeat.advanced()                      # the wait is the game's, bounded below the watchdog's PROGRESS_STUCK
        try:
            while True:
                now = time.monotonic()
                if now - began >= CITY_PASS_WAIT:
                    self.city_pass_through = self.city_pass_unsure = True   # not waited again this move; read as
                                                                            # before it (waiting_for_move)
                    self.kit.warning(KitTopic.LOOP, f"the game's pass through our cities not seen through in "
                                     f"{CITY_PASS_WAIT:.0f} s ({reports} reports): the turn begins",
                                     waited=CITY_PASS_WAIT, reports=reports, ending="timeout")
                    return "timeout"
                a = self.p.turn.attention()
                if a is Attention.DECISION:
                    self.answer_pending()
                    reports += 1
                    quiet_since = None
                    self.heartbeat.advanced()          # the game's reports: progress
                    continue
                if a is Attention.UNIT or (a is Attention.END_OF_TURN and self._end_of_turn_shown()):
                    quiet_since = quiet_since if quiet_since is not None else now
                    if now - quiet_since >= CITY_PASS_QUIET:
                        break
                elif a in (Attention.WAITING, Attention.VIEWING, Attention.END_OF_TURN):
                    quiet_since = None                 # the game still at work between two reports
                else:
                    return "interrupted"
                self.heartbeat.note("waiting for the pass through our cities")
                time.sleep(OUR_MOVE_POLL)
        finally:
            self.awaiting_city_pass = False
        self.city_pass_through = True
        seconds = time.monotonic() - began
        self.kit.info(KitTopic.LOOP, f"the pass through our cities seen through in {seconds:.1f} s ({reports} "
                      "reports answered)", waited=round(seconds, 1), reports=reports, ending="through")
        return "through"

    def await_turn_begun(self) -> bool:
        """Before the turn's first city plan (citizens moved, a specialist's role set): in a network game whose move is
        not yet given, waits for the move (await_our_move) and for the game's pass through our cities after it
        (await_city_pass). That pass rearranges a city as the game sees fit - a worker off a tile a foreign unit
        stands on, a city grown, starved or celebrating - and a plan or its undo half done in a city it reaches is
        left standing on an arrangement it did not make (b081 s2 t355-t363: the cities governed 6-26 s before the
        word, "could not release" in the second of the word and 8 s after it). A city window open defers the game's
        start of the turn (CITYMODAL1), so governing first lengthens the wait it races. Says whether it waited: the
        world read before is then the one before the pass."""
        if not self.waiting_for_move():
            return False
        self.await_our_move()
        self.await_city_pass()
        return True

    def waiting_for_move(self) -> bool:
        """Whether a network game has not yet given us our move (await_our_move's test, once): the game has not gone
        through our cities - a bought box is delivered, and the turn's shields added, only after "It is our turn to
        move" (measured on duel.sav), for the host as for a client. The word answered and its pass not seen through
        (await_city_pass) is before the move too."""
        if not self._shows_move_word():
            return False
        if self._word_answered() and (not self.city_pass_through or self.city_pass_unsure):
            return True
        try:
            a = self.p.turn.attention()
            if a is Attention.DECISION:
                # the word itself still up: the game goes through our cities once it is answered (b839 t170 Ur's
                # Phalanx, 10 of 20 + 10, read under the notice and changed to a Caravan, "10 of 10 lost") - the
                # word by its event, with a casualty report too (CASUALTY, CASUALTIES)
                d = self.p.dialog()
                return d is not None and d.section in TURN_WORDS
        except Civ2Error:
            return False
        return a in (Attention.END_OF_TURN, Attention.WAITING) and not self._end_of_turn_shown()

    def _end_of_turn_shown(self) -> bool:
        """The status panel shows the End of Turn prompt - the game's word that our move is on and no unit is left to
        move (with no status panel to read, taken as shown: nothing to wait on)."""
        status = self.p.window("status")
        return status is None or any(e["text"] == Line.END_OF_TURN for e in status.texts)

    def pick_a_unit(self) -> None:
        """What a player does when the game activates no unit in their turn: clicks one that still awaits orders - or,
        where none will be activated, ends the turn."""
        from .world import UnitOrders
        self.idle_in_our_turn_since = None
        for unit in self.p.world.survey(with_map=False).units:
            if unit.orders is not UnitOrders.NONE:
                continue
            try:
                self.p.units.activate(unit)
                self.kit.warning(KitTopic.LOOP, f"no unit was active in our turn: #{unit.id} {unit.kind} picked")
                return
            except Civ2Error:
                continue                           # no moves left, or the click did not take: the next one
        # Before the turn is ended as if no unit were active: the census of every window. b1204 s1 t378 ended "no
        # unit active" 37 times in 40 minutes while a Trireme stood up for orders under a dialog read that was none
        # (the map's zoom buttons in a gone dialog's memory). A unit up goes back to the loop, which gives it its
        # orders; a window that waits, or one the census cannot name, is no ground for ending the turn either.
        try:
            census = self.p.census()
        except Civ2Error:
            return
        if census.awaiting is Awaiting.UNIT:
            self.kit.warning(KitTopic.LOOP, f"no unit was active by the quick reading, but the census finds "
                             f"#{census.unit} up for orders: handed to the loop, the turn not ended",
                             unit=census.unit, census=census.awaiting.name)
            return
        if census.awaiting not in (Awaiting.IDLE, Awaiting.END_OF_TURN):
            self.kit.warning(KitTopic.LOOP, f"no unit was active, and none would be picked - but the census says "
                             f"{census.describe()}: the turn not ended", census=census.awaiting.name)
            return
        if self.p.can(Line.END_PLAYER_TURN):
            self.kit.warning(KitTopic.LOOP, "no unit was active in our turn, and none would be picked: the turn is ended")
            self.on_end_of_turn()
            self.remember()
            self.p.do(Line.END_PLAYER_TURN)

    def break_a_loop(self, topic: str, message: str = "") -> None:
        """The same question asked again and again in a turn, with a city window open behind it: the game asks it
        anew each time it is answered while the window stands (the tutorial's irrigation box 120 times, "Continue
        moving unit?" 258). A player closes the window; so does this. The same question means the same words as
        well: five cities founded in a turn are five notices, not one asked five times."""
        turn = self.p.world.clock().turn
        key = (turn, topic, message)
        self.asked[key] = self.asked.get(key, 0) + 1
        if self.asked[key] >= self.LOOP_ASKS and self.p.window("city") is not None:
            self.kit.warning(KitTopic.ANSWERS, f"{topic} asked {self.asked[key]} times this turn with a city window open: closing it")
            self.p.turn.close_city()
        if len(self.asked) > 64:
            self.asked = {k: v for k, v in self.asked.items() if k[0] == turn}

    #: the last turn a world can be retired for another: a new game's opening (the referee's retirement, b074)
    OPENING_TURN = 1

    def _at_the_opening(self) -> bool:
        """Whether the game this process began in stood at a new world's opening when it first looked. Unknown (the
        loop never looked) counts as the opening: the retirement's case, which must not end the bot."""
        return self.first_turn_seen is None or self.first_turn_seen <= self.OPENING_TURN

    def _ended_for_us(self) -> bool:
        """Whether the game's last word ends it for us: a spaceship arrived, or our own people destroyed."""
        e = self.last_word
        if isinstance(e, SpaceshipArrived):
            return True
        if isinstance(e, CivilizationDestroyed):
            # our people as seen at the turn's start: in the main menu the game has none to read (b015's second
            # seat, destroyed: twenty errors in a row, and the bot gave up)
            if self.our_people is None:
                return False
            return self._ours(e.people)
        return False

    def start_turn(self) -> None:
        """The start of our turn. The turn counts as started before on_turn_start() runs, so that an error in the
        bot's plan does not hold up the turn; a Civ2Error (the game changed under the plan) lets it be tried again."""
        self.turn_started = self.p.world.clock().turn
        logs.set_turn(self.turn_started)               # the game may have turned since the loop's round began (_observe)
        self.turns_begun += 1
        try:
            self.network_game = bin(self.p._raw.game().human_civs).count("1") > 1   # the players' list shows them
            me = self.p.rulebook.people(self.p.view.me().leader)
            self.our_people = me if me is not None else self.our_people
        except (Civ2Error, AttributeError, StopIteration):
            pass
        self.long_moves.clear()                        # a new turn: every journey gets its chances again
        self.forget_unit_asks()                        # ... and every unit its asks
        try:
            self.p.turn.close_city()                   # a window left open blocks the menus a plan needs
            self.answer_pending()
            self.quiet_the_game()
            self.learn_move_order()
            self.notice_lost_cities()
            self.rename_duplicate_cities()
            self._profiled(self.on_turn_start)
            # and again once the turn is planned: at its start a question of the game's is nearly always up in a
            # network game (the research, our turn to move), and the options wait for it - they had never been set
            self.quiet_the_game()
        except Civ2Error:
            self.turn_started = -1
            raise
        self.remember()                                # plans may span many turns: a restart must not lose them

    def _note_last_word(self, d: Decision) -> None:
        """A notice that may end the game for us - wherever it is answered: a spaceship's arrival answered among the
        turn start's questions left the bot taking the end for a lost seat (b029's sixth seat). And the network
        game's word that our move begins (OURTURNTOMOVE), for `settle_for_menus`."""
        if isinstance(d.event, OurTurn):
            self.move_word_at = time.monotonic()
            self.move_word_seen = True
            self.city_pass_through = self.city_pass_unsure = False   # the game goes through our cities now
        if isinstance(d.event, (CivilizationDestroyed, SpaceshipArrived)):
            try:
                turn = self.p.world.clock().turn
            except Civ2Error:
                turn = self.heartbeat.turn
            self.last_word, self.last_word_turn = d.event, turn

    #: questions answered in one go at most: a turn's start brings a caravan's two questions for each one built and a
    #: notice for each city in disorder or grown (b381: four answered of 14 at t485, 700 reads lost in a match)
    PENDING_ROUNDS = 40
    #: the same question this often in a row is one the answer did not close: left to the loop's own guard
    PENDING_REPEATS = 6

    def answer_pending(self, rounds: int = PENDING_ROUNDS) -> None:
        """Answers the questions the game has put up, through on_decision(), until none is left; for a plan that
        needs the menus, which wait for the questions.

        A parley's notice among them (PARLEYOK: a request of ours granted late) opens the negotiation window behind
        it, and every city and unit refuses while it stands: the window is played at once (`wait_out_parley`).
        b1189 s1 t401: the Babylonians' grant came in the economy step, and 106 city actions - builds, citizens,
        sales, entertainers - were refused one by one for 44 s until the turn's plan was done and the window met."""
        last, repeats = None, 0
        parley = False
        for _ in range(rounds):
            d = self.p.decisions.pending()
            if d is None:
                break
            if d.topic in GAME_ENDED:                  # the end of the game is the loop's to see
                return
            key = (d.topic, d.text, d.options)
            repeats = repeats + 1 if key == last else 1
            if repeats > self.PENDING_REPEATS:
                return
            last = key
            parley = parley or d.topic in PARLEY_NOTICES
            self._note_last_word(d)
            self.on_decision(d)
            time.sleep(0.3)            # an answer is often followed by the game's next message (a revolution's notice)
        if parley and not self.parley_waiting:
            self.wait_out_parley(self.p.world.clock().turn)

    def settle_for_menus(self) -> None:
        """Before a read through the menus (an advisor, the game options): in a network game whose word that our
        move begins was answered within OUR_MOVE_WAIT and whose move is not yet given, waits for it
        (await_our_move: the first unit up or the End of Turn prompt). Between the word and the move the game goes
        through our cities, each report holding the rest, and its menus are not whole: the Foreign Minister read
        then timed out or found no menu item, the trade advisor and the options met a report (b839 s1 t168, s2 t79,
        b837 t221; ~1 in 150 seat-turns). Before the word - the players before us still moving - the menus answer
        and the reads go on at once: the planning made during that wait is kept."""
        if not self._shows_move_word() or not self._word_answered():
            return
        try:
            if not self.city_pass_through:
                self.await_city_pass()
            elif self.waiting_for_move():
                self.await_our_move()
        except Civ2Error:
            pass

    def after_pending(self, read: Callable[[], R], tries: int = 3) -> R:
        """`read()` - an advisor or a menu - once the game's questions are answered; asked again while a question
        comes up in between (DecisionPending: the turn's OURTURNTOMOVE, a caravan's CARACONFIRM shown just after
        answer_pending found none - b389 and b381 skipped the Foreign Minister 190 times so), or met on the way
        (QuestionPending: b549 s3 left a duplicate city name unrenamed 42 times, OURTURNTOMOVE up as the window
        opened). The last refusal is raised."""
        for attempt in range(tries):
            self.answer_pending()
            self.settle_for_menus()
            try:
                return read()
            except QuestionPending:
                if attempt == tries - 1:
                    raise
        raise AssertionError("tries must be at least 1")

    def notice_lost_cities(self) -> None:
        """Compares our cities with those of our last turn. A city taken is announced, but one razed (a city of one
        is destroyed when taken) leaves only a casualty report: the list of cities is what tells."""
        held = frozenset(Position(c.x, c.y) for c in self.p.view.my_cities())
        turn = self.turn_started
        if 0 <= turn < self.cities_held_turn:
            # the game went back: the match resumed from a save older than our last turn, and the cities founded or
            # taken since that save are not there - not lost (b773 seat 1, resumed at t425 after t429: "(88,44) fell")
            self.kit.important(KitTopic.CITIES, f"the game went back from turn {self.cities_held_turn} to {turn} (a "
                               "resume from a save): the cities held then that are not here are not counted lost",
                               back_from=self.cities_held_turn, turn=turn, not_counted=len(self.cities_held - held))
            lost: frozenset[Position] = frozenset()
        else:
            lost = self.cities_held - held
        self.cities_held, self.cities_held_turn = held, turn
        if lost:
            self.on_cities_lost(tuple(sorted(lost)))

    # --- the unit loop: a unit the game keeps bringing up, a question in the way, the Go To ----------------------------
    def forget_unit_asks(self) -> None:
        """The asks counted this turn, the ladders begun: counted again from here (at the turn's start, and where a
        network game gives our units their moves only after the turn was planned)."""
        self.actions.clear()
        self.asked_on.clear()
        self.held_up.clear()

    def count_ask(self, unit: Unit) -> int:
        """One more ask for the unit this turn, as `asks_counted` charges it (a new tile is getting on): the count."""
        n = asks_counted(self.actions.get(unit.id, 0), self.asked_on.setdefault(unit.id, set()), unit.position)
        self.actions[unit.id] = n
        return n

    def held_up_rung(self, active: ActiveUnit, asks: int, limit: int) -> HeldUp | None:
        """Where the unit stands on the held-up ladder after `asks` asks this turn against its `limit` (`ask_limit`):
        None while it is not held up; else the rung to climb (`climb_held_up`) - End Player Turn first, given its time
        (`held_up_step`), at once for a unit with no moves left asked again (`spent_hold`), and in a network game never
        above End Player Turn for one (`network_wait_rung`). Reads only: the bot may say why before it climbs."""
        u = active.unit
        began, climbed = self.held_up.get(u.id, (time.monotonic(), 0))
        step = held_up_step(asks, limit, time.monotonic() - began)
        spent = False
        if step is None and spent_hold(active.moves_left, asks):
            step, spent = 0, True
        step = network_wait_rung(step, active.moves_left, self.network_game)
        if step is None:
            return None
        return HeldUp(step, u.id not in self.held_up, spent, climbed, began)

    def unit_held_up(self, active: ActiveUnit) -> bool:
        """The unit loop's guard for a bot that says nothing of its own about it: the ask counted, and a unit the game
        keeps bringing up past its rest (`ask_limit` asks and STUCK_AFTER more) gets its rung of the ladder - True
        where it did, and the bot gives no order."""
        held = self.held_up_rung(active, self.count_ask(active.unit), ask_limit(active.unit.kind))
        if held is None:
            return False
        self.climb_held_up(active, held)
        return True

    def climb_held_up(self, active: ActiveUnit, held: HeldUp) -> None:
        """The rung `held_up_rung` gave: End Player Turn (a city window left open closed first; again after
        HELD_UP_NAP on a rung climbed already), or the unstick step it names."""
        u = active.unit
        self.held_up[u.id] = (held.began, max(held.climbed, held.rung))
        if held.rung == 0 or held.rung <= held.climbed:
            if not held.begun:
                time.sleep(HELD_UP_NAP)
            self.p.turn.close_city()
            self.p.end_turn()
        else:
            self.unstick(f"#{u.id} {u.kind} is still held up after End Player Turn {HELD_UP_END_TURNS} times",
                         step=held.rung - 1)

    def activate_answering(self, unit: Unit, turn: int) -> ActiveUnit:
        """A unit activated, a question the game raised meanwhile answered first (a strike's attacks come one after
        another, and each one won may bring up its notice - PROMOTED, ACTIVATEALLY - b364: 22 counterstrikes not made
        so), and a parley's notices waited out (`wait_out_parley`). `NoMovesLeft` and the units domain's other
        refusals are the caller's."""
        try:
            return self.p.units.activate(unit)
        except QuestionPending:
            self.answer_pending()
            try:
                return self.p.units.activate(unit)
            except QuestionPending:
                if not self.wait_out_parley(turn).clear:
                    raise
                return self.p.units.activate(unit)

    def wait_out_parley(self, turn: int) -> ParleyWait:
        """A parley's notices up one after another while a unit is activated: they are answered (`on_decision`) and the
        negotiation window, where one opens, played (`on_parley`), until neither has been up for PARLEY_QUIET seconds -
        within PARLEY_STORM_WAIT a turn. b1125 s1 t430: a request the game made of our second seat was granted, and
        PARLEYBUSY came every second for 22 s - each answered, the next already up as the next unit was activated: 7
        counterstrikes and 41 retasks failed unit by unit. `parley_waited_out` hears what was met."""
        if self.parley_waited[0] != turn:
            self.parley_waited = (turn, 0.0)
        self.parley_waiting = True
        try:
            return self._wait_out_parley(turn)
        finally:
            self.parley_waiting = False

    def _wait_out_parley(self, turn: int) -> ParleyWait:
        start = time.monotonic()
        budget = PARLEY_STORM_WAIT - self.parley_waited[1]
        seen, notices, windows = False, 0, 0
        quiet_since = start
        while budget > 0 and time.monotonic() - start < budget:
            d = self.p.decisions.pending()
            talk = self.p.diplomacy.parley() if d is None else None
            if d is not None and d.topic == Section.PARLEYWAITING:
                seen = True                                 # our request (the game's) waits for its answer: withdrawn
                if not self.answer_parley_pending(d):       # where nothing would be talked about, else waited out
                    time.sleep(0.3)
            elif d is not None and d.topic in PARLEY_NOTICES:
                seen, notices = True, notices + 1
                self.on_decision(d)
            elif d is not None:
                break                                       # another question: the caller's to raise
            elif talk is not None:
                seen, windows = True, windows + 1
                self.on_parley(talk)
            elif time.monotonic() - quiet_since >= PARLEY_QUIET:
                break
            else:
                time.sleep(0.2)
                continue
            quiet_since = time.monotonic()
        spent = time.monotonic() - start
        self.parley_waited = (turn, self.parley_waited[1] + spent)
        waited = ParleyWait(seen, notices, windows, spent, seen and self.p.decisions.pending() is None)
        self.parley_waited_out(waited)
        return waited

    def parley_waited_out(self, waited: ParleyWait) -> None:
        """What `wait_out_parley` met; said where a parley was up."""
        if waited.seen:
            self.kit.info(KitTopic.LOOP, f"a parley waited out before the next unit: {waited.notices} notice(s), "
                          f"{waited.windows} move(s) in the window, {waited.seconds:.1f} s", notices=waited.notices,
                          windows=waited.windows, seconds=round(waited.seconds, 1))

    def go_to_target(self, active: ActiveUnit, target: Position, turn: int, by_list: bool = False) -> GoToOutcome:
        """The game's Go To for the unit, and what became of it (`GoToOutcome`). `by_list`: the target is a city of
        ours, asked first by the Go To list (Orders → Go To), which the game takes where a drag on the map may not
        (b014: four drags in five refused late in a game) - then by the drag. Each drag the game takes or refuses
        goes into the seat's tally (`drag_failing`). A question of the game's met on the way is answered."""
        plan = self.p.units.plan
        if by_list:
            r = self.p.units.commit(plan(active).go_to_city(target))
            if r.complete:
                return GoToOutcome(GoToEnd.TAKEN, r, dragged=False)
        r = self.p.units.commit(plan(active).go_to(target))
        self.drag_tried = turn
        if r.complete:
            self.drag_record = (self.drag_record[0] * DRAG_MEMORY + 1, self.drag_record[1] * DRAG_MEMORY)
            self.drag_streak = 0
            return GoToOutcome(GoToEnd.TAKEN, r)
        if r.why is None and r.by is not None:
            self.answer_pending()
            return GoToOutcome(GoToEnd.INTERRUPTED, r)
        self.tally_drag(r.why)
        if isinstance(r.why, HoldMissed):
            return GoToOutcome(GoToEnd.MISSED, r)
        if isinstance(r.why, (NoPath, NotTaken)):
            return GoToOutcome(GoToEnd.NO_PATH, r)
        return GoToOutcome(GoToEnd.REFUSED, r)

    def tally_drag(self, why: object) -> None:
        """A dragged Go To refused, in the tally of the gesture: a hold the game took (the order set and dropped, or
        the target refused once the Go To cursor came) counts as taken - it is the target that failed, not the drag."""
        held = isinstance(why, NoPath) or isinstance(why, NotTaken) and why.held is True
        self.drag_record = (self.drag_record[0] * DRAG_MEMORY + held, self.drag_record[1] * DRAG_MEMORY + (not held))
        self.drag_streak = 0 if held else self.drag_streak + isinstance(why, (HoldMissed, NotTaken))

    def drag_failing(self, turn: int) -> bool:
        """Whether this seat's dragged Go To have nearly all been refused lately (a decaying tally): then they are not
        to be asked for, but for one a turn that tells whether they take again. A few refused in a row are enough: a
        game process whose hold timer has gone silent takes no drag again (b355, b357, b359, h7a), and the tally took
        dozens of refusals at 3 s each to see it."""
        taken, refused = self.drag_record
        return self.drag_tried == turn and (self.drag_streak >= DRAG_STREAK
                                            or refused >= DRAG_FAILING_AFTER and taken < refused * DRAG_FAILING_SHARE)

    # --- what a bot fills in ----------------------------------------------------------------------------------------
    def on_turn_start(self) -> None:
        """The first time the game waits for us in a new turn. Read the world and plan here."""

    def on_unit(self, active: ActiveUnit) -> None:
        if self.unit_held_up(active):
            return
        order = next((o for o in (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN) if active.can(o)), None)
        if order is not None:                          # otherwise the menu changed meanwhile: the loop reads again
            self.p.units.commit(self.p.units.plan(active).order(order))

    def on_city_screen(self) -> None:
        self.p.turn.close_city()

    LOOP_ASKS = 5                                   # the same question this often in a turn is a loop
    #: what a practised player turns off: the tutorial's and the advisors' unasked-for boxes
    QUIET_OPTIONS = {"Game Options": {"Tutorial help.": False, "Instant advice.": False},
                     # the Civilopedia's page on every advance found, shown over the map at the start of the turn:
                     # nothing to decide, and in the way of the advisors until it is closed
                     "Graphic Options": {"Civilopedia for Advances": False}}

    def learn_move_order(self) -> None:
        """In a network game, once: whether its humans move one after another or at once, as a player looks it up -
        Game → Game Profile, "Chieftan (Simultaneous)" (`Lobby.game_profile`). Told to the supervisor through the
        heartbeat (a simultaneous game shows every seat's own move at once). Tried again at the next turn's start
        where the menu was not to be had."""
        if not self.network_game or self.move_order_read:
            return
        try:
            profile = self.after_pending(self.p.lobby.game_profile)
        except (Civ2Error, PlanRejected) as e:
            self.kit.info(KitTopic.LOOP, f"the game profile could not be read ({e}): asked again next turn")
            return
        self.move_order, self.move_order_read = profile.move_order, True
        self.heartbeat.simultaneous = profile.move_order is MoveOrder.SIMULTANEOUS
        self.kit.info(KitTopic.LOOP, f"the humans move: {profile.move_order.value if profile.move_order else '?'}",
                      move_order=profile.move_order.name if profile.move_order else None)

    def quiet_the_game(self) -> None:
        """Game → Game Options: the tutorial's help and the advisors' instant advice off, and the Civilopedia on advances
        (Graphic Options), once a run. Left on, the
        tutorial asks the same thing again and again (a settler on a field to irrigate: 120 times in one turn of a
        fifty-city realm) and a turn never ends."""
        if self.quieted:
            return
        try:
            # a city window left open keeps the tutorial's box coming back as soon as it is answered (and the menus
            # shut): closed first, the box goes with it
            self.p.turn.close_city()
            self.answer_pending()                        # the menus wait until the game's questions are answered
            self.settle_for_menus()
            d = self.p.dialog()
            if d is not None:
                if not self.quiet_blocked:
                    self.kit.info(KitTopic.OPTIONS, f"game options wait for {d.section} {d.title!r}")
                    self.quiet_blocked = True
                return
            for menu, quiet in self.QUIET_OPTIONS.items():
                now = self.p.options(menu)
                wanted = {k: v for k, v in quiet.items() if k in now and now[k] != v}
                if wanted:
                    self.p.set_options(menu, wanted)
                    self.kit.info(KitTopic.OPTIONS, f"{menu.lower()}: {', '.join(wanted)} off")
            self.quieted = True
        except (Civ2Error, PlanRejected) as e:
            self.kit.warning(KitTopic.OPTIONS, f"game options could not be set ({e})")

    def on_decision(self, d: Decision) -> None:
        """The safe answers first, then the game's default (the default option and the first button)."""
        for answer in (self.answer_parley_pending, self.answer_long_move, self.answer_city_news, self.answer_council,
                       self.answer_city_name, self.answer_spaceship_part, self.answer_unasked_bribe, self.answer_tired_attack,
                       self.answer_landfall, self.answer_city_window_in_the_way):
            if answer(d):
                return
        # the typed event or question, where the API has one: the log then says what the bot was handed
        typed = d.event if d.event is not None else d.question
        what = typed if typed is not None else f"{d.title!r}: {d.message[:70]!r} {list(d.options[:4])}"
        self.kit.info(KitTopic.ANSWERS, f"{d.kind.value} {d.topic} {what} → {d.buttons[0] if d.buttons else '-'}",
                      decision=d.kind, section=d.topic, typed=typed is not None and not type(typed).__name__.startswith("Unknown"))
        if d.topic in ("?", "-", "") and not d.title and not d.message and not d.options:
            # a dialog with nothing to go on (seen as our people is destroyed): what the screen holds, to name it
            try:
                self.kit.warning(KitTopic.ANSWERS, f"  nothing to go on - the dialog: {self.p.client.dialog_info()}; the windows: "
                         f"{[(w['class'], w['title'], w['rect']) for w in self.p.client.windows()]}")
            except Civ2Error:
                pass
        self.p.decisions.decide(d)
        if d.title.startswith(Line.CIV_TUTORIAL):
            self.quiet_the_game()

    def on_parley(self, talk: Parley) -> None:
        """A human player wants to negotiate: the default is to decline politely."""
        self.kit.info(KitTopic.ANSWERS, f"negotiation with {talk.counterpart}: {talk.message or talk.status} → End Negotiations")
        self.p.diplomacy.parley_press(talk, talk.end)

    def on_chat(self) -> None:
        for line in self.p.chat.read().received[-1:]:
            self.kit.info(KitTopic.ANSWERS, f"chat: {line}")
        self.p.chat.close()

    def on_cities_lost(self, at: tuple[Position, ...]) -> None:
        """Cities of ours that were there at our last turn and are not now."""
        self.kit.important(KitTopic.CITIES, f"cities lost since the last turn: {', '.join(str(p) for p in at)}")

    def on_end_of_turn(self) -> None:
        """Every unit has moved; the turn is ended when this returns."""

    def _ours(self, people: People) -> bool:
        """Whether a people named in a notice is ours, as seen at the turn's start: the same people of the rules (its
        number in the leader table), never a name - a tribe's name may be blank or given twice."""
        return self.our_people is not None and people.id >= 0 and people.id == self.our_people.id

    def on_game_over(self, score: FinalScore) -> None:
        # a notice from turns ago is not what ended the game (a people destroyed long before the landing)
        e = self.last_word if self.last_word_turn >= self.turn_started - 1 else None   # the game is unloaded by now
        # whose spaceship ended the game: the closing score does not say whether ours did (b375's landing read as
        # "survived"); the seat whose ship it is is told the voyage (CENTAURI), the others the arrival
        space = ({"spaceship_landed": e.people.plural, "space_won": e.topic == Section.CENTAURI or self._ours(e.people)}
                 if isinstance(e, SpaceshipArrived) else {})
        if score.total is None:                    # a player destroyed, or a network game's seat, is shown no score
            said = (f"the {e.people} civilization destroyed by the {e.destroyed_by}" if isinstance(e, CivilizationDestroyed)
                    else f"the {e.people} spaceship arrived on Alpha Centauri" if isinstance(e, SpaceshipArrived)
                    else "no closing screens")
            # the last rival destroyed ends the game with the closing lines and no total (b882: a conquest read as
            # our own end); a people of ours destroyed is shown none
            conquered = isinstance(e, CivilizationDestroyed) and bool(score.lines) and not self._ours(e.people)
            self.kit.important(KitTopic.GAME_OVER, f"THE GAME IS OVER without a score ({' | '.join(score.lines) or said})",
                               destroyed=isinstance(e, CivilizationDestroyed) and not conquered, conquered=conquered,
                               lines=score.lines, **space)
        else:
            # every line of the score: a realm of seventy-seven citizens read "Total Score: 0" (b036), and six lines
            # did not say why
            parts = {part.item: part.points for part in score_of(score.lines).parts}
            self.kit.important(KitTopic.GAME_OVER, f"THE GAME IS OVER: {score.total} points, {score.rating_percent}% "
                               f"({' | '.join(score.lines)})", score=score.total, rating=score.rating_percent,
                               lines=score.lines, score_parts=parts, **space)

    # --- the safe answers ------------------------------------------------------------------------------------------
    def answer_long_move(self, d: Decision) -> bool:
        """"Continue moving unit?" - the game asks before a journey that takes more than this turn. A unit that is
        already where it was sent asks again the moment it is answered, and nothing in the exchange counts as
        progress: the turn goes round on the question for as long as anyone answers it. Yes a few times, then the
        unit's journey is called off."""
        q = d.question
        if not isinstance(q, ContinueMoving):
            return False
        unit = self.p.active_unit()
        who = unit.id if unit is not None else -1
        self.long_moves[who] = self.long_moves.get(who, 0) + 1
        if self.long_moves[who] > self.LONG_MOVE_TRIES:
            self.kit.debug(KitTopic.ANSWERS, f"#{who}: the journey is going nowhere ({self.long_moves[who]} asks); calling it off")
            self.p.decisions.decide(d, option=q.no)
        else:
            self.p.decisions.decide(d, option=q.yes)
        return True

    def answer_city_news(self, d: Decision) -> bool:
        """A city's news ("Civil Disorder in Rome", "Rome builds Settlers"): Continue. Zooming opens the city window,
        which holds the turn up until it is closed."""
        q = d.question
        if not isinstance(q, CityNews):
            return False
        self.kit.debug(KitTopic.ANSWERS, f"{d.kind.value} {d.topic} {d.event if d.event is not None else d.message[:70]!r} → Continue")
        self.p.decisions.decide(d, option=q.carry_on)
        return True

    def answer_parley_pending(self, d: Decision) -> bool:
        """"Awaiting Opponent's Response..." (PARLEYWAITING, `ParleyPending`): the request for an audience the game
        makes by itself where a unit of ours steps next to a human player's. It stands until the counterpart answers
        (h204d s1 t453: the first of a burst 10 s), and the window it opens is where treaties with a player are made:
        withdrawn at once - its one button, Cancel, named - only where `withdraw_audience` says nothing would be
        talked about. False (left standing) otherwise."""
        e = d.event
        if not isinstance(e, ParleyPending) or Line.CANCEL not in d.buttons or not self.withdraw_audience(e.people):
            return False
        self.kit.info(KitTopic.ANSWERS, f"our audience with the {e.people} withdrawn: nothing to talk about with them",
                      section=d.topic)
        self.p.decisions.decide(d, button=Line.CANCEL)
        return True

    def withdraw_audience(self, people: People) -> bool:
        """Whether a request for an audience with `people` that the game made for us is withdrawn at once
        (`answer_parley_pending`); the kit's default lets it stand."""
        return False

    def answer_city_window_in_the_way(self, d: Decision) -> bool:
        """"You must close the City Window before the game can proceed" (CITYMODAL1): Close City Window, as a player
        would. Its OK leaves the window open and the game held: b685 s2 answered OK eight times at t337 while the
        turn's notices (WELOVEKING, DISORDER) waited behind it, the tax window never opened, and its democracy fell."""
        if not isinstance(d.event, CityWindowInTheWay) or Line.CLOSE_CITY_WINDOW not in d.buttons:
            return False
        self.kit.info(KitTopic.ANSWERS, f"{d.kind.value} {d.topic} {d.event} → {Line.CLOSE_CITY_WINDOW}",
                      decision=d.kind, section=d.topic, typed=True)
        self.p.decisions.decide(d, button=Line.CLOSE_CITY_WINDOW)
        return True

    def answer_council(self, d: Decision) -> bool:
        """"The High Council is meeting ... Consult High Council / No thanks": the council's screen covers the map the
        rest of the turn is played on, and says nothing the advisors do not."""
        q = d.question
        if not isinstance(q, HighCouncil):
            return False
        self.kit.debug(KitTopic.ANSWERS, f"{d.topic}: no thanks")
        self.p.decisions.decide(d, option=q.decline)
        return True

    def answer_spaceship_part(self, d: Decision) -> bool:
        """A spaceship component or module just finished: the kind the ship has fewest of, and of a module beyond
        whole sets the kind that keeps the chance of success (`ChooseSpaceshipPart.best`). A ship flies on pairs of a
        propulsion and a fuel component and carries whole sets of modules; the game's default (the first kind) built
        three propulsion components and no fuel."""
        q = d.question
        if not isinstance(q, ChooseSpaceshipPart):
            return False
        self.kit.info(KitTopic.ANSWERS, f"{d.topic}: {d.options[q.best].split('(')[0].strip()} ({dict(q.built)} so far)")
        self.p.decisions.decide(d, option=q.best)
        return True

    def answer_unasked_bribe(self, d: Decision) -> bool:
        q = d.question
        if not isinstance(q, BribeOffer):
            return False
        self.kit.info(KitTopic.ANSWERS, f"{d.topic}: {q.owner.adjective if q.owner else '?'} {q.unit_kind} for "
                                        f"{q.price} gold, met on the way - forget it")
        self.p.decisions.decide(d, option=q.forget)
        return True

    def answer_tired_attack(self, d: Decision) -> bool:
        q = d.question
        if not isinstance(q, TiredAttack):
            return False
        self.kit.debug(KitTopic.ANSWERS, f"{d.topic}: {q.strength}/{q.full} strength - charge")
        self.p.decisions.decide(d, option=q.charge)
        return True

    def answer_landfall(self, d: Decision) -> bool:
        q = d.question
        if not isinstance(q, Disembark):
            return False
        self.kit.debug(KitTopic.ANSWERS, f"{d.topic}: make landfall")
        self.p.decisions.decide(d, option=q.land)
        return True

    def answer_city_name(self, d: Decision) -> bool:
        """A new city's name: the game's suggestion, unless another city of ours bears it already (the game's list
        runs out on a long list of cities and starts again at the top)."""
        q = d.question
        if not isinstance(q, NameCity):
            return False
        names = [c.name for c in self.p.view.my_cities()]
        suggested = q.suggested
        if not name_taken(names, suggested):
            return False
        name = unique_name(suggested, set(names))
        self.kit.info(KitTopic.CITIES, f"{d.topic}: {suggested!r} is taken; the city is named {name}")
        self.p.decisions.decide(d, text=name)
        return True

    def rename_duplicate_cities(self) -> None:
        """Renames a city that shares its name with another of ours (the older city keeps it). Everything a player -
        or the API - does with a city goes by its name."""
        cities = sorted(self.p.view.my_cities(), key=lambda c: c.index)
        taken, seen = {c.name for c in cities}, set[str]()
        renamed = False
        for c in cities:
            if c.name not in seen:
                seen.add(c.name)
                continue
            new = unique_name(c.name, taken)
            renamed = True                             # the city window is open now, whatever comes of it
            try:
                self.after_pending(lambda: self.p.cities.rename(Position(c.x, c.y), new))
                taken.add(new)
                self.kit.info(KitTopic.CITIES, f"{c.name} at ({c.x},{c.y}) renamed {new}: the name was taken")
            except (Civ2Error, PlanRejected) as e:
                self.kit.warning(KitTopic.CITIES, f"could not rename the second {c.name} ({e})")
        if renamed:
            self.p.turn.close_city()
