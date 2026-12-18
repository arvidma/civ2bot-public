"""The log: one way to write it, for the library, the bots, the referee and the supervisor.

Every line is a `Record`: when, how grave (`Level`), which flow (`Stream`), what about (a topic: a member of the
stream's own enum), the turn it belongs to, a text for a human and the values behind it as fields (`data`). A
writer holds a `Log` bound to its stream and its topics and calls the level's method:

    from civ2bot import logs
    _log = logs.Log(logs.Stream.API, logs.ApiTopic)
    _log.warning(logs.ApiTopic.UNITS, "the unit did not come up", unit=unit.id, at=unit.position)

A bot gets its log from `BotBase` (`self.log`, its stream BOT, its topics the class's `TOPICS`). The topic is always a
member of the enum the log was made with, the level always the method's name: misspelt, either fails at once.

Where the records go is the process's business, set once (`configure`), not the writer's: in a match every record,
down to TRACE, goes to the outbox in the seat's data directory (`Outbox`), and the log server decides what is kept
(civ2arena.logserver; read with tools/logs.py). Outside a match - a test, a script of your own - the records at
CIV2BOT_LOG_LEVEL (a `Level`'s name; WARNING if unset) and above go to stderr as text.

The library writes three kinds of record by itself, for every bot:
- each command to the game (stream WIRE, TRACE): the command, its time, the size of the reply;
- each action on the game (`action`, stream API, DEBUG): what was asked, how it ended, its time, the commands it took;
- each turn's summary (stream API, topic SUMMARY, INFO): the actions and commands of the turn by kind, with the
  refusals and the slowest, written when the turn changes (`set_turn`).

The levels are those of rvid.log (MIT): TRACE 5 below DEBUG, IMPORTANT 35 between WARNING and ERROR, FATAL 50.
"""
from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
import sys
import threading
import time
import traceback
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any, Callable, Generic, Iterable, ParamSpec, Protocol, TextIO, TypeVar

LEVEL_ENV = "CIV2BOT_LOG_LEVEL"          # outside a match: the least grave level written to stderr
OUTBOX_DIR = "log"                       # in a seat's data directory: where its records wait for the log server
OUTBOX_ROLL = 8 * 1024 * 1024            # bytes an outbox file grows to before the next is begun
OUTBOX_CAP = 160 * 1024 * 1024           # bytes an outbox may hold untaken (no log server): beyond, only INFO and up
OUTBOX_LOOK = 2000                       # records left out between looks at whether the outbox has room again
STACKS_FILE = "stacks-{pid}.txt"         # in the outbox: the watchdog's stack dumps (faulthandler writes them)
TEXT_LIMIT = 4000                        # characters of a text or a value's text kept in a record
ITEMS_LIMIT = 30                         # items of a sequence or a mapping kept in a record
DEPTH_LIMIT = 4                          # levels of nested values kept in a record
SLOWEST = 5                              # the slowest actions named in a turn's summary
TOPIC_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,39}")    # a topic's name: an enum member's
SPECTATORS = "spectators"                # a BOT record's field: True shows the record to spectators (the scoreboard)
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # what a terminal would take for a command


class Level(IntEnum):
    TRACE = 5            # each command to the game
    DEBUG = 10           # each action on the game; the alternatives weighed and left
    INFO = 20            # decisions; a turn's summary
    WARNING = 30         # something unexpected that was dealt with: a refusal, a retry
    IMPORTANT = 35       # what changes the course of the match: war, a city taken or lost, a campaign begun or ended
    ERROR = 40           # a turn or an action that failed; an error caught
    FATAL = 50           # the process cannot go on


class Stream(Enum):
    API = "api"              # the library: its actions on the game, the bot runner, the connection (ApiTopic)
    WIRE = "wire"            # each command to the game (WireTopic)
    BOT = "bot"              # the bot's own: its plans and decisions (its topics), and the bot kit's (botkit.KitTopic)
    REFEREE = "referee"      # the referee of a match (civ2bot.referee.RefereeTopic)
    SUPERVISOR = "supervisor"  # the supervisor of a match on the host (civ2arena.arena.SupervisorTopic)
    LOGSERVER = "logserver"  # the log server's own word on its work (civ2arena.logstore.LogServerTopic)
    SCOREBOARD = "scoreboard"  # the spectators' scoreboard (civ2arena.scoreboard.ScoreboardTopic)


class ApiTopic(Enum):
    """What a record of the library's is about: a domain of the API, or the runner and the connection."""
    CONNECTION = "connection"    # the bot server: slow replies, reconnections
    RUNNER = "runner"            # the bot runner: start, the game awaited, the end
    WATCHDOG = "watchdog"        # the stacks of a bot that wrote nothing for long (the runner's dump)
    UNITS = "units"
    CITY = "city"
    PRODUCTION = "production"
    REALM = "realm"
    SCIENCE = "science"
    DIPLOMACY = "diplomacy"
    ESPIONAGE = "espionage"
    TURN = "turn"
    LOBBY = "lobby"
    SPACE = "space"
    CHAT = "chat"
    GUI = "gui"                  # the player's plain gestures: clicks, keys, menu choices, dialogs answered, saves
    OVER_DIALOG = "over dialog"  # a window over the game's question, closed before the answer (Player.answer): rare
    CENSUS = "census"            # every window known by what it is, and what waits for input (census.py): the stall
                                 # guard's look, and a dialog record that is no dialog
    SUMMARY = "summary"          # a turn's actions and commands, counted


class WireTopic(Enum):
    CALL = "call"                # one command to the game and its reply


class ActionKind(Enum):
    """Every action on the game the library offers, with the domain it belongs to."""
    # units
    UNIT_ACTIVATE = ApiTopic.UNITS, "activate"
    UNIT_ORDERS = ApiTopic.UNITS, "orders"
    UNIT_ENTER = ApiTopic.UNITS, "enter"
    UNIT_DELIVER = ApiTopic.UNITS, "deliver"
    # cities
    CITY_ARRANGE = ApiTopic.CITY, "arrange"
    CITY_AUTO_ARRANGE = ApiTopic.CITY, "auto arrange"
    CITY_RENAME = ApiTopic.CITY, "rename"
    CITY_UNIT_ORDER = ApiTopic.CITY, "order a unit present"
    CITY_RECALL = ApiTopic.CITY, "recall a unit"
    CITY_IMPROVEMENT_CLICK = ApiTopic.CITY, "click an improvement"
    CITY_BROWSE = ApiTopic.CITY, "browse"
    CITY_OPEN = ApiTopic.CITY, "open"
    CITY_INSPECT = ApiTopic.CITY, "look into"
    CITY_EVALUATE = ApiTopic.CITY, "try an arrangement"
    # production
    BUILD = ApiTopic.PRODUCTION, "build"
    SELL = ApiTopic.PRODUCTION, "sell"
    BUILD_INSPECT = ApiTopic.PRODUCTION, "look at the build"
    PRICE = ApiTopic.PRODUCTION, "ask the price"
    SALE_OFFER = ApiTopic.PRODUCTION, "ask a sale price"
    # the realm, science
    RATES = ApiTopic.REALM, "rates"
    REVOLUTION = ApiTopic.REALM, "revolution"
    RATES_EVALUATE = ApiTopic.REALM, "try rates"
    SCIENCE_REPORT = ApiTopic.SCIENCE, "read the report"
    RESEARCH_GOALS = ApiTopic.SCIENCE, "read the goals"
    RESEARCH_GOAL = ApiTopic.SCIENCE, "research goal"
    # diplomacy
    ATTITUDE = ApiTopic.DIPLOMACY, "attitude"
    FOREIGN_MINISTER = ApiTopic.DIPLOMACY, "ask the foreign minister"
    INTELLIGENCE = ApiTopic.DIPLOMACY, "read an intelligence report"
    AUDIENCE_REQUEST = ApiTopic.DIPLOMACY, "request an audience"
    AUDIENCE_SAY = ApiTopic.DIPLOMACY, "say in an audience"
    AUDIENCE_END = ApiTopic.DIPLOMACY, "end an audience"
    PARLEY_REQUEST = ApiTopic.DIPLOMACY, "request a parley"
    PARLEY_AMOUNT = ApiTopic.DIPLOMACY, "parley: amount"
    PARLEY_CHOOSE = ApiTopic.DIPLOMACY, "parley: choose"
    PARLEY_PICK = ApiTopic.DIPLOMACY, "parley: pick"
    PARLEY_SAY = ApiTopic.DIPLOMACY, "parley: say"
    PARLEY_PRESS = ApiTopic.DIPLOMACY, "parley: press"
    PARLEY_BARTER = ApiTopic.DIPLOMACY, "parley: build a barter"
    PARLEY_MAPS = ApiTopic.DIPLOMACY, "parley: build a map exchange"
    # espionage
    MISSION = ApiTopic.ESPIONAGE, "mission"
    MISSION_ACCEPT = ApiTopic.ESPIONAGE, "accept a price"
    MISSION_DECLINE = ApiTopic.ESPIONAGE, "decline a price"
    INVESTIGATE = ApiTopic.ESPIONAGE, "investigate"
    MISSION_OFFERED = ApiTopic.ESPIONAGE, "missions offered"
    MISSION_PRICE = ApiTopic.ESPIONAGE, "ask a price"
    # the turn
    END_TURN = ApiTopic.TURN, "end the turn"
    RESUME_MOVING = ApiTopic.TURN, "resume moving"
    CLEAR = ApiTopic.TURN, "clear the screen"
    CLOSE_CITY = ApiTopic.TURN, "close the city window"
    CLOSE_WINDOW = ApiTopic.TURN, "close a window"
    # the lobby
    NEW_GAME = ApiTopic.LOBBY, "new game"
    START_OVER = ApiTopic.LOBBY, "start over"
    BEGIN_SCENARIO = ApiTopic.LOBBY, "begin a scenario"
    HOST_GAME = ApiTopic.LOBBY, "host a network game"
    START_GAME = ApiTopic.LOBBY, "start the network game"
    JOIN = ApiTopic.LOBBY, "join"
    REJOIN = ApiTopic.LOBBY, "rejoin"
    BACK_TO_MENU = ApiTopic.LOBBY, "back to the main menu"
    GAME_PROFILE = ApiTopic.LOBBY, "read the game profile"
    RETIRE = ApiTopic.LOBBY, "retire"
    QUIT = ApiTopic.LOBBY, "quit"
    # space, chat
    LAUNCH = ApiTopic.SPACE, "launch"
    SPACESHIP_INSPECT = ApiTopic.SPACE, "look at a ship"
    CHAT_SEND = ApiTopic.CHAT, "send"
    CHAT_OPEN = ApiTopic.CHAT, "open"
    CHAT_CLOSE = ApiTopic.CHAT, "close"
    # the player's gestures
    ANSWER = ApiTopic.GUI, "answer a dialog"
    MENU = ApiTopic.GUI, "menu choice"
    CLICK_TILE = ApiTopic.GUI, "click a tile"
    DRAG_TILE = ApiTopic.GUI, "drag on the map"
    CENTER_ON = ApiTopic.GUI, "bring a tile into view"
    CLICK_CONTROL = ApiTopic.GUI, "click a control"
    CLICK_IN = ApiTopic.GUI, "click in a window"
    SCROLL = ApiTopic.GUI, "scroll"
    MOVE_KEY = ApiTopic.GUI, "move by key"
    SET_OPTIONS = ApiTopic.GUI, "set options"
    PASSWORD = ApiTopic.GUI, "password"
    SAVE = ApiTopic.GUI, "save the game"
    LOAD = ApiTopic.GUI, "load a game"
    ADVISOR = ApiTopic.GUI, "read an advisor's report"

    @property
    def topic(self) -> ApiTopic:
        topic: ApiTopic = self.value[0]
        return topic

    @property
    def label(self) -> str:
        label: str = self.value[1]
        return label


class Ending(Enum):
    """How an action ended."""
    DONE = "done"                    # every step went through
    SPENT = "spent"                  # the unit came to the end of its moves (or is gone) before the plan's end:
                                     # the rest is the next turn's (units.NotActive)
    STOPPED = "stopped"              # the plan's own end: a step the game would not take (`why`)
    INTERRUPTED = "interrupted"      # the world broke in: a question came up (`by`)
    REFUSED = "refused"              # refused before anything was done (a PlanRejected)
    FAILED = "failed"                # an error


T = TypeVar("T", bound=Enum)
P = ParamSpec("P")
R = TypeVar("R")


@dataclass(frozen=True)
class Record:
    """One line of the log. `topic` is the topic's name (its enum member's), `turn` None where no turn is known."""
    time: float
    level: Level
    stream: Stream
    topic: str
    text: str
    turn: int | None = None
    bot: str | None = None
    data: Mapping[str, object] = field(default_factory=dict)

    def about(self, topic: Enum) -> bool:
        """Whether the record is about this topic."""
        return self.topic == topic.name

    def to_json(self) -> str:
        out: dict[str, object] = {"time": round(self.time, 3), "level": self.level.name, "stream": self.stream.name,
                                  "topic": self.topic, "text": self.text}
        if self.turn is not None:
            out["turn"] = self.turn
        if self.bot is not None:
            out["bot"] = self.bot
        if self.data:
            out["data"] = self.data
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def from_json(line: str) -> "Record":
        """A record from its JSON line. A seat's outbox is written in the bot's sandbox: every field is checked, and
        a line that is not a record raises ValueError."""
        d = json.loads(line)
        if not isinstance(d, dict):
            raise ValueError("not a record")
        when, topic, text, turn, bot, data = (d.get("time"), d.get("topic"), d.get("text", ""), d.get("turn"),
                                              d.get("bot"), d.get("data") or {})
        if not (isinstance(when, (int, float)) and isinstance(topic, str) and TOPIC_NAME.fullmatch(topic)
                and isinstance(text, str) and (turn is None or type(turn) is int and 0 <= turn < 100_000)
                and (bot is None or isinstance(bot, str) and len(bot) <= 40) and isinstance(data, dict)):
            raise ValueError("a record's fields are not of their kinds")
        try:
            level, stream = Level[d["level"]], Stream[d["stream"]]
        except (KeyError, TypeError):
            raise ValueError("no such level or stream") from None
        return Record(float(when), level, stream, topic, text, turn, bot, data)

    def as_text(self, with_data: bool = True) -> str:
        """The line for a human: time, level, stream and topic, turn, text, fields. Control characters are shown as
        escapes: a record from a bot's outbox must not drive the reader's terminal."""
        stamp = time.strftime("%H:%M:%S", time.localtime(self.time))
        turn = f" t{self.turn}" if self.turn is not None else ""
        who = f" {self.bot}" if self.bot is not None else ""
        line = f"{stamp} {self.level.name:<9} {self.stream.name.lower()}.{self.topic.lower()}{who}{turn} {self.text}"
        if with_data and self.data:
            line += "  " + " ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in self.data.items())
        return CONTROL.sub(lambda m: m.group().encode("unicode_escape").decode(), line)


@dataclass(frozen=True)
class Declaration:
    """A log's stream and the names of its topics, told to the sinks once when the log is made: the log server
    checks its rules' topic names against what has been declared."""
    stream: Stream
    topics: tuple[str, ...]
    bot: str | None = None

    def to_json(self) -> str:
        return json.dumps({"declare": self.stream.name, "topics": list(self.topics), "bot": self.bot})


class Sink(Protocol):
    def write(self, record: Record) -> None: ...

    def declare(self, declaration: Declaration) -> None: ...


# --- values as fields --------------------------------------------------------------------------------------------

def value(v: object, depth: int = 0) -> object:
    """A value as JSON can hold it: an enum by its member's name, a dataclass by its fields, a rulebook object by its
    name (its str), sequences and mappings item by item - each cut at the limits."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v if len(v) <= TEXT_LIMIT else v[:TEXT_LIMIT] + "…"
    if isinstance(v, Enum):
        return v.name
    if isinstance(v, BaseException):
        return f"{type(v).__name__}: {v}"[:TEXT_LIMIT]
    if depth >= DEPTH_LIMIT:
        return str(v)[:TEXT_LIMIT]
    if type(v).__str__ is not object.__str__:
        # a type that says how it reads (its own __str__: the rulebook's objects, a path) is that text
        return str(v)[:TEXT_LIMIT]
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: value(getattr(v, f.name), depth + 1) for f in dataclasses.fields(v)}
    if isinstance(v, Mapping):
        items = list(v.items())
        out = {_key(k): value(x, depth + 1) for k, x in items[:ITEMS_LIMIT]}
        if len(items) > ITEMS_LIMIT:
            out["…"] = len(items) - ITEMS_LIMIT
        return out
    if isinstance(v, (Sequence, set, frozenset)) and not isinstance(v, (bytes, bytearray)):
        seq = list(v)
        kept: list[object] = [value(x, depth + 1) for x in seq[:ITEMS_LIMIT]]
        if len(seq) > ITEMS_LIMIT:
            kept.append(f"…{len(seq) - ITEMS_LIMIT} more")
        return kept
    return repr(v)[:TEXT_LIMIT]


def _key(k: object) -> str:
    shown = value(k, DEPTH_LIMIT)
    return shown if isinstance(shown, str) else json.dumps(shown)


# --- the process's sinks and context -----------------------------------------------------------------------------

class TextSink:
    """Records at `level` and above to a text stream (stderr outside a match). `brief`: the text without the fields."""

    def __init__(self, stream: TextIO, level: Level, brief: bool = False) -> None:
        self.stream, self.level, self.brief = stream, level, brief
        self._lock = threading.Lock()

    def write(self, record: Record) -> None:
        if record.level >= self.level:
            with self._lock:
                self.stream.write(record.as_text(with_data=not self.brief) + "\n")
                self.stream.flush()

    def declare(self, declaration: Declaration) -> None:
        pass


class Outbox:
    """Every record, as a JSON line, to files in `folder` that the log server takes in and removes: a file is
    begun at each start of the process and every OUTBOX_ROLL bytes, named so that their names sort in the order
    they were written. Line-buffered: what was written before a crash is there.

    The outbox is bounded: where the log server has not taken in OUTBOX_CAP bytes (it is not running), the records
    below INFO are left out - counted, and said in a WARNING - until it has room again."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._declared: list[Declaration] = []
        self._file: TextIO | None = None
        self._size = 0
        self._full = False                         # the cap reached: only INFO and up
        self._left_out = 0

    def _held(self) -> int:
        try:
            return sum(p.stat().st_size for p in self.folder.glob("*.jsonl"))
        except OSError:
            return 0

    def _room(self) -> bool:
        """Whether a record below INFO may be written: looked at when a file is begun, and every OUTBOX_LOOK records
        left out while the outbox is full."""
        if not self._full:
            return True
        self._left_out += 1
        if self._left_out % OUTBOX_LOOK == 0 and self._held() < OUTBOX_CAP // 2:
            self._full = False
            self._put(Record(time.time(), Level.WARNING, Stream.API, ApiTopic.RUNNER.name,
                             f"the outbox has room again: {self._left_out} records below INFO were left out", _turn,
                             None, {"left_out": self._left_out}).to_json())
            self._left_out = 0
            return True
        return False

    def _begin(self) -> TextIO:
        if self._file is not None:
            self._file.close()
        path = self.folder / f"{time.time_ns():020d}-{os.getpid()}.jsonl"
        self._file = path.open("a", encoding="utf-8", buffering=1)
        self._size = 0
        for d in self._declared:                       # each file stands alone: the declarations again
            self._put(d.to_json())
        return self._file

    def _put(self, line: str) -> None:
        f = self._file if self._file is not None else self._begin()
        f.write(line + "\n")
        self._size += len(line) + 1

    def write(self, record: Record) -> None:
        with self._lock:
            if self._file is None or self._size > OUTBOX_ROLL:
                self._begin()
                if not self._full and self._held() > OUTBOX_CAP:
                    self._full = True
                    self._put(Record(time.time(), Level.WARNING, Stream.API, ApiTopic.RUNNER.name,
                                     "the outbox is full (is the log server running?): records below INFO are left "
                                     "out until it has room", _turn, None, {"cap": OUTBOX_CAP}).to_json())
            if record.level < Level.INFO and not self._room():
                return
            self._put(record.to_json())

    def declare(self, declaration: Declaration) -> None:
        with self._lock:
            self._declared.append(declaration)
            if self._file is not None:
                self._put(declaration.to_json())

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    def stacks_path(self) -> Path:
        """Where faulthandler writes this process's stack dumps; the log server takes each in as a record."""
        return self.folder / STACKS_FILE.format(pid=os.getpid())


class Memory:
    """Records kept in a list: for tests."""

    def __init__(self) -> None:
        self.records: list[Record] = []
        self.declarations: list[Declaration] = []

    def write(self, record: Record) -> None:
        self.records.append(record)

    def declare(self, declaration: Declaration) -> None:
        self.declarations.append(declaration)


def _default_sinks() -> list[Sink]:
    name = os.environ.get(LEVEL_ENV, Level.WARNING.name).upper()
    try:
        level = Level[name]
    except KeyError:
        sys.stderr.write(f"{LEVEL_ENV}={name}: no such level; the levels are {', '.join(l.name for l in Level)}\n")
        level = Level.WARNING
    return [TextSink(sys.stderr, level)]


_sinks: list[Sink] = _default_sinks()
_declared: list[Declaration] = []
_turn: int | None = None
_least = min(getattr(s, "level", Level.TRACE) for s in _sinks)


def configure(*sinks: Sink) -> None:
    """Where every record of this process goes from now on (the bot runner: the seat's outbox)."""
    global _sinks, _least
    _sinks = list(sinks)
    _least = min((getattr(s, "level", Level.TRACE) for s in _sinks), default=Level.FATAL + 1)
    for d in _declared:
        for s in _sinks:
            s.declare(d)


@contextmanager
def captured() -> Iterator[Memory]:
    """For a test: every record goes to a list for the while, from no turn and an empty ledger; the sinks, the turn
    and the ledger are as they were after."""
    global _turn, _ledger
    before, turn_before, ledger_before, memory = list(_sinks), _turn, _ledger, Memory()
    _turn, _ledger = None, _Ledger()
    configure(memory)
    try:
        yield memory
    finally:
        configure(*before)
        _turn, _ledger = turn_before, ledger_before


def sinks() -> tuple[Sink, ...]:
    return tuple(_sinks)


def wanted(level: Level) -> bool:
    """Whether a record at `level` goes anywhere: for a writer whose record is costly to make."""
    return level >= _least


def turn() -> int | None:
    return _turn


def set_turn(now: int) -> None:
    """The turn the records from here on belong to. When it changes, the turn that ended has its summary written."""
    global _turn
    if _turn is not None and now != _turn:
        _ledger.summarise(_turn)
    _turn = now


def _emit(record: Record) -> None:
    for s in _sinks:
        try:
            s.write(record)
        except Exception:                          # noqa: BLE001 - a log that fails must not end the bot
            pass


class Log(Generic[T]):
    """A writer's log: bound to its stream and its topics (`T`, an enum), and for a bot to its name. One method a
    level; the topic first, then the text, then the values behind it as named fields."""

    def __init__(self, stream: Stream, topics: type[T], bot: str | None = None) -> None:
        self.stream, self.topics, self.bot = stream, topics, bot
        d = Declaration(stream, tuple(m.name for m in topics), bot)
        _declared.append(d)
        for s in _sinks:
            s.declare(d)

    def write(self, level: Level, topic: T, text: str, data: Mapping[str, object]) -> None:
        if level < _least:
            return
        if not isinstance(topic, self.topics):
            raise TypeError(f"{topic!r} is not one of {self.topics.__name__}")
        _emit(Record(time.time(), level, self.stream, topic.name, text, _turn, self.bot,
                     {k: value(v) for k, v in data.items()}))

    def trace(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.TRACE, topic, text, data)

    def debug(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.DEBUG, topic, text, data)

    def info(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.INFO, topic, text, data)

    def warning(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.WARNING, topic, text, data)

    def important(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.IMPORTANT, topic, text, data)

    def error(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.ERROR, topic, text, data)

    def fatal(self, topic: T, text: str, **data: object) -> None:
        self.write(Level.FATAL, topic, text, data)

    def exception(self, topic: T, text: str, **data: object) -> None:
        """An error caught, at ERROR, with the traceback of the exception being handled as the field `traceback`."""
        self.write(Level.ERROR, topic, text, {**data, "traceback": traceback.format_exc()})


_api = Log(Stream.API, ApiTopic)
_wire = Log(Stream.WIRE, WireTopic)


# --- the library's own records: the commands, the actions, the turn's summary -----------------------------------

@dataclass
class _Tally:
    count: int = 0
    seconds: float = 0.0
    calls: int = 0
    endings: dict[str, int] = field(default_factory=dict)


class _Ledger:
    """What the turn has seen: actions by kind (the outermost only: an order's clicks are the order's), commands by
    name, and the slowest actions."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.actions: dict[ActionKind, _Tally] = {}
        self.commands: dict[str, _Tally] = {}
        self.slowest: list[tuple[float, str]] = []
        self.calls = 0

    def command(self, name: str, seconds: float) -> None:
        with self.lock:
            t = self.commands.setdefault(name, _Tally())
            t.count += 1
            t.seconds += seconds
            self.calls += 1

    def action(self, kind: ActionKind, ending: Ending, seconds: float, calls: int, text: str) -> None:
        with self.lock:
            t = self.actions.setdefault(kind, _Tally())
            t.count += 1
            t.seconds += seconds
            t.calls += calls
            t.endings[ending.name] = t.endings.get(ending.name, 0) + 1
            self.slowest.append((seconds, text))
            self.slowest.sort(reverse=True)
            del self.slowest[SLOWEST:]

    def summarise(self, turn: int) -> None:
        with self.lock:
            actions, commands, slowest = self.actions, self.commands, self.slowest
            self.reset()
        if not actions and not commands:
            return
        seconds = sum(t.seconds for t in commands.values())
        acting = sum(t.seconds for t in actions.values())
        n = sum(t.count for t in actions.values())
        not_done = sum(c for t in actions.values() for e, c in t.endings.items()
                       if e not in (Ending.DONE.name, Ending.SPENT.name))
        by_topic: dict[str, float] = {}
        for k, t in actions.items():
            by_topic[k.topic.name] = by_topic.get(k.topic.name, 0.0) + t.seconds
        rec = Record(time.time(), Level.INFO, Stream.API, ApiTopic.SUMMARY.name,
                     f"turn {turn}: {n} actions ({not_done} not done) in {acting:.1f} s; "
                     f"{sum(t.count for t in commands.values())} commands, {seconds:.1f} s waiting for replies", turn, None,
                     {"actions": {k.name: {"count": t.count, "seconds": round(t.seconds, 2), "calls": t.calls,
                                           "endings": t.endings} for k, t in actions.items()},
                      "commands": {c: {"count": t.count, "seconds": round(t.seconds, 2)} for c, t in commands.items()},
                      "action_seconds": round(acting, 2), "reply_seconds": round(seconds, 2),
                      "seconds_by_topic": {k: round(v, 2) for k, v in by_topic.items()},
                      "slowest": [{"seconds": round(s, 2), "action": a} for s, a in slowest]})
        _emit(rec)


_ledger = _Ledger()


def command(line: str, seconds: float, reply: int) -> None:
    """A command to the game and its reply (the client): counted for the turn, and a TRACE record. The bot server's
    AUTH carries its token: never written."""
    name = line.split(" ", 1)[0]
    _ledger.command(name, seconds)
    if Level.TRACE >= _least:
        shown = name if name == "AUTH" else line[:200]
        _emit(Record(time.time(), Level.TRACE, Stream.WIRE, WireTopic.CALL.name, shown, _turn, None,
                     {"seconds": round(seconds, 4), "reply": reply}))


def _ending(result: object) -> tuple[Ending, dict[str, object]]:
    """How a plan's result ended (plans.Outcome, plans.Progress: `why`, `by`, `events`), and what to keep of it."""
    why, by = getattr(result, "why", None), getattr(result, "by", None)
    kept: dict[str, object] = {}
    if why is not None:
        kept["why"] = why
    if by is not None:
        kept["by"] = by
    events = getattr(result, "events", None)
    if events:
        kept["events"] = events
    if why is not None:
        from .units import NotActive
        return (Ending.SPENT if isinstance(why, NotActive) else Ending.STOPPED), kept
    if by is not None:
        return Ending.INTERRUPTED, kept
    if result is None or isinstance(result, (bool, int, float, str, Enum)):
        kept["result"] = result
    return Ending.DONE, kept


def action(kind: ActionKind) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Marks a method of the API as an action on the game. Each call is written (stream API, the kind's topic, DEBUG,
    however it ended: a refusal is the game's word, the bot judges it) with its arguments, how it ended, its time and
    the commands it took, and counted for the turn's summary. An action within an action (a click within an order)
    is written too, marked `within` the outer, and counted as part of the outer only."""
    def wrap(fn: Callable[P, R]) -> Callable[P, R]:
        @functools.wraps(fn)
        def run(*args: P.args, **kwargs: P.kwargs) -> R:
            from .plans import PlanRejected
            stack = _within.stack
            outer = stack[-1] if stack else None
            stack.append(kind)
            start, calls = time.monotonic(), _ledger.calls
            ending: Ending = Ending.FAILED
            kept: dict[str, object] = {}
            try:
                result = fn(*args, **kwargs)
                ending, kept = _ending(result)
                return result
            except PlanRejected as e:
                ending, kept = Ending.REFUSED, {"error": e}
                raise
            except BaseException as e:
                kept = {"error": e}
                raise
            finally:
                stack.pop()
                seconds, used = time.monotonic() - start, _ledger.calls - calls
                text = f"{kind.label}: {ending.value}"
                if outer is None:
                    _ledger.action(kind, ending, seconds, used, text)
                if Level.DEBUG >= _least:
                    named = _arguments(fn, args, kwargs)
                    fields: dict[str, object] = {"action": kind.name, "ending": ending.name,
                                                 "seconds": round(seconds, 3), "calls": used, **named, **kept}
                    if outer is not None:
                        fields["within"] = outer.name
                    _emit(Record(time.time(), Level.DEBUG, Stream.API, kind.topic.name, text, _turn, None,
                                 {k: value(v) for k, v in fields.items()}))
        return run
    return wrap


class _Within(threading.local):
    def __init__(self) -> None:
        self.stack: list[ActionKind] = []


_within = _Within()                      # the actions under way, each thread its own (an order's clicks are its own)


def _arguments(fn: Callable[..., Any], args: Iterable[object], kwargs: Mapping[str, object]) -> dict[str, object]:
    """The call's arguments by their names, the bound instance (self) left out."""
    code = fn.__code__
    names = code.co_varnames[:code.co_argcount]
    out = {n: a for n, a in zip(names, args) if n != "self"}
    out.update(kwargs)
    return out


def text_sink_level() -> Level:
    """The level stderr is written at outside a match (CIV2BOT_LOG_LEVEL)."""
    return next((s.level for s in _sinks if isinstance(s, TextSink)), Level.WARNING)


__all__ = ["Level", "Stream", "ApiTopic", "WireTopic", "ActionKind", "Ending", "Record", "Declaration", "Log",
           "Outbox", "TextSink", "Memory", "configure", "captured", "set_turn", "turn", "wanted", "action", "command", "value"]
