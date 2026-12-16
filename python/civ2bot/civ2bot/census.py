"""The census of the screen: every window of the game, each known by what it is, and what - if anything - waits for
the player's input.

The bot API reads the screen many times a second and decides from it what the game waits for (`Player.screen`,
`TurnKeeper.attention`). That reading must never be surprised by the windows that are open or by how they lie. The
census is its second, slower look: it goes through every window - the game's main window, its children and their
controls, Windows' own boxes and menus - in z-order (the topmost first), says of each one what it is and by what
evidence, and decides which window, if any, awaits input and how. A window is known by what it is, never by being
none of the others: one the census cannot name is `WindowRole.UNKNOWN`, and a screen holding one is `Awaiting.UNKNOWN`
- nothing on it is pressed.

    census = p.census()
    census.awaiting                     # Awaiting.UNIT, Awaiting.DIALOG, Awaiting.UNKNOWN ...
    census.windows                      # topmost first: SeenWindow(role=WindowRole.DIALOG, section='PRODUCTION', ...)
    census.unit                         # the unit up for orders, where one is

The census is taken by the stall guard (`StallGuard`): when the game waits for us and nothing has moved for
STALL_SECONDS, `TurnKeeper.attention` takes it, logs it (stream API, topic CENSUS), and hands on what it found where it
differs from the quick reading. An unknown window is read again, then a picture of the screen is asked for
(`ON_UNKNOWN`, which the runner passes to the supervisor), and a screen that stays unknown is left to the supervisor's
last resort; the guard never guesses.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Callable

from .logs import ApiTopic, Log, Stream
from .words import WAIT_SECTIONS, Section

if TYPE_CHECKING:
    from .player import Player
    from .turn import Attention


class WindowRole(Enum):
    """What a window is."""
    MAIN = "main window"                 # the game's frame: its title and menu bar
    MAP = "map"
    STATUS = "status"                    # the status panel
    WORLD = "world"                      # the world map panel
    CITY = "city"                        # the city window
    DIALOG = "dialog"                    # a question or notice of the game's (a GAME.TXT section, or built in code)
    PROMPT = "prompt"                    # a dialog asking for a line of text (a city's name)
    ADVICE = "advice"                    # an advisor's note beside a dialog (ADVICE.TXT): goes with the dialog
    CHAT = "chat"
    PARLEY = "parley"                    # the negotiation between two human players
    TAX_RATE = "tax rate"                # the tax window
    REPORT = "report"                    # an advisor's report or another window closed by its own button
    PICTURE = "picture"                  # a picture the game waits on: a spaceship's report, the throne room
    HOST_QUIT = "host quit"              # the network game's "Host Quit Sequence" box
    FILE_DIALOG = "file dialog"          # Windows' own Open/Save box
    MENU = "menu"                        # a menu dropped down from the menu bar
    CONTROL = "control"                  # a button, slider or text field of the window it sits in
    CLOSING = "closing"                  # a dialog's window whose dialog is gone: on its way out
    UNKNOWN = "unknown"                  # none of the above by any evidence: never pressed


class Evidence(Enum):
    """How a window's role is known."""
    GRAPHICS = "graphics object"         # the bot server: the game's object the window draws through (WINDOWS ROLES)
    REMEMBERED = "remembered"            # the same window object, known so before (its fingerprint)
    CHAT_FIELDS = "two text fields"      # the chat window's input and log
    TAX_SLIDERS = "tax sliders"          # three sliders and the tax window's words
    DIALOG_BUTTONS = "dialog buttons"    # holds the buttons of the dialog the bot server reads
    TEXT_FIELD = "text field"            # a text field of its own: a prompt
    CITY_BUTTONS = "city buttons"        # the city window's labelled buttons
    CITY_TITLE = "city title"            # "City of Pompeii, A.D. 1878, ..."
    STATUS_TEXT = "status text"          # the year line at the panels' place
    WORLD_TEXT = "world text"            # the panel's heading alone
    MAP_SHAPE = "map shape"              # (an older bot server) as large as the map, its two zoom buttons
    WINDOWS_CLASS = "windows class"      # Windows' own class: a file box (#32770), a menu (#32768)
    CONTROL_CLASS = "control class"      # a button, slider or text field
    TOP_LEVEL = "top level"              # the process's own frame window
    ADVICE_TITLE = "advice title"        # an advisor's title (ADVICE.TXT) while a dialog stands
    SPACESHIP_TITLE = "spaceship title"  # "S.S.S. Philip II (Spanish)"
    PICTURE_SIZE = "picture size"        # larger than any window but the map
    CLOSE_CONTROL = "close control"      # Close, OK, Cancel, Exit, or the close box in its corner
    HOST_QUIT_TITLE = "host quit title"
    NONE = "none"                        # no evidence: UNKNOWN


class Awaiting(Enum):
    """What the game waits for, from the census."""
    FILE_DIALOG = "file dialog"          # Windows' box: Cancel, or the referee's save
    DIALOG = "dialog"                    # a question or notice: Player.decisions
    REPORT = "report"                    # a window to close: TurnKeeper.close_window
    CITY = "city"                        # the city window: its business, then TurnKeeper.close_city
    PARLEY = "parley"
    CHAT = "chat"
    UNIT = "unit"                        # a unit of ours waits for orders: Player.units
    END_OF_TURN = "end of turn"          # the status panel's End of Turn prompt
    VIEWING = "viewing"                  # the map in view mode while units wait: TurnKeeper.resume_moving
    IDLE = "idle"                        # our move, nothing up and no prompt: a unit to pick, or End Player Turn
    OTHERS = "others"                    # another power's move, or the game at work: nothing for us
    UNKNOWN = "unknown"                  # a window not known: nothing is pressed, the guard escalates


@dataclass(frozen=True)
class SeenWindow:
    """One window as the census found it. `depth` is its place in the z-order (0 the topmost); `section` a dialog's
    GAME.TXT section ("?" built in code); `lines` what it shows, read for the windows that need it (unknown ones,
    reports); `controls` the labels of its buttons where read."""
    depth: int
    hwnd: int
    parent: int
    window_class: str
    title: str
    rect: tuple[int, int, int, int]
    role: WindowRole
    evidence: Evidence
    section: str | None = None
    covered: bool = False                # wholly under another of the game's windows
    disabled: bool = False               # refused a click as taking no input
    awaits_input: bool = False           # the window the game waits on for input
    lines: tuple[str, ...] = ()
    controls: tuple[str, ...] = ()


@dataclass(frozen=True)
class Census:
    """Every window, topmost first, and the verdict: what awaits input (`awaiting`) and in which window
    (`awaiting_hwnd`, 0 for none or for the map's own states). `phantom_dialog` is a dialog the bot server reads whose
    buttons sit in a window that is no dialog (the map's zoom buttons, b1204): no question stands. `unit` is the id
    of our unit up for orders when `awaiting` is UNIT."""
    windows: tuple[SeenWindow, ...]
    awaiting: Awaiting
    awaiting_hwnd: int = 0
    ours: bool = False                   # our move: the game's current power is ours
    dialog_section: str | None = None
    phantom_dialog: bool = False
    unit: int | None = None
    unit_moves: bool = False             # the status panel shows "Moving Units" (the unit's box)
    end_of_turn_prompt: bool = False     # the status panel shows "End of Turn"
    viewing: bool = False                # the status panel shows "Viewing Pieces"
    skip_turn_offered: bool = False      # the Orders menu offers Skip Turn

    @property
    def unknown(self) -> tuple[SeenWindow, ...]:
        return tuple(w for w in self.windows if w.role is WindowRole.UNKNOWN)

    def of(self, role: WindowRole) -> tuple[SeenWindow, ...]:
        return tuple(w for w in self.windows if w.role is role)

    def describe(self) -> str:
        """One line: the verdict and the windows that are not controls, topmost first."""
        shown = ", ".join(f"{w.role.value}" + (f" {w.section}" if w.section else "") + (f" {w.title!r}" if w.title else "")
                          for w in self.windows if w.role not in (WindowRole.CONTROL, WindowRole.MAIN))
        unit = f" #{self.unit}" if self.unit is not None else ""
        return f"{self.awaiting.value}{unit}: {shown}"

    def fields(self) -> dict[str, object]:
        """The census as a log record's fields."""
        return {"awaiting": self.awaiting.name, "awaiting_hwnd": self.awaiting_hwnd, "ours": self.ours,
                "dialog": self.dialog_section, "phantom_dialog": self.phantom_dialog, "unit": self.unit,
                "unit_moves": self.unit_moves, "end_of_turn_prompt": self.end_of_turn_prompt, "viewing": self.viewing,
                "skip_turn": self.skip_turn_offered,
                "windows": [{"depth": w.depth, "hwnd": w.hwnd, "parent": w.parent, "class": w.window_class,
                             "title": w.title, "rect": list(w.rect), "role": w.role.name, "evidence": w.evidence.name,
                             "section": w.section, "covered": w.covered, "disabled": w.disabled,
                             "awaits_input": w.awaits_input, "lines": list(w.lines), "controls": list(w.controls)}
                            for w in self.windows if w.role is not WindowRole.CONTROL or w.awaits_input]}


#: the roles whose windows wait on the player before anything else, in the order a verdict takes them
_MODAL = (WindowRole.FILE_DIALOG, WindowRole.DIALOG, WindowRole.PROMPT, WindowRole.PICTURE, WindowRole.REPORT,
          WindowRole.TAX_RATE, WindowRole.HOST_QUIT)
#: roles that are always there or go with another window, and never wait on input themselves
_QUIET = (WindowRole.MAIN, WindowRole.MAP, WindowRole.STATUS, WindowRole.WORLD, WindowRole.CONTROL, WindowRole.ADVICE,
          WindowRole.CLOSING, WindowRole.MENU)


def verdict(windows: tuple[SeenWindow, ...], ours: bool, unit: int | None, skip_turn: bool, unit_moves: bool,
            end_of_turn_prompt: bool, viewing: bool) -> tuple[Awaiting, int]:
    """What awaits input, and in which window (0: none, or the map's own states), from the windows topmost first
    and what the menus, the status panel and the game record say of the turn. The order is the screen's
    (`Screen.state`): a file box over everything; then a window not known - nothing is decided over it; the game's
    dialog unless a report or picture that takes input lies over it; the city window, the negotiation, the chat, a
    report; and with only the map and its panels, the turn: a unit up, the End of Turn prompt, view mode."""
    roles = [w.role for w in windows]
    first = {r: next((w for w in windows if w.role is r), None) for r in WindowRole}
    if (w := first[WindowRole.FILE_DIALOG]) is not None:
        return Awaiting.FILE_DIALOG, w.hwnd
    if (w := first[WindowRole.UNKNOWN]) is not None:
        return Awaiting.UNKNOWN, w.hwnd
    if WindowRole.DIALOG in roles or WindowRole.PROMPT in roles:
        top = next(w for w in windows if w.role in _MODAL and not w.disabled)
        if top.role in (WindowRole.DIALOG, WindowRole.PROMPT):
            return Awaiting.DIALOG, top.hwnd
        return Awaiting.REPORT, top.hwnd
    for role, awaiting in ((WindowRole.CITY, Awaiting.CITY), (WindowRole.PARLEY, Awaiting.PARLEY),
                           (WindowRole.CHAT, Awaiting.CHAT)):
        if (w := first[role]) is not None:
            return awaiting, w.hwnd
    report = next((w for w in windows if w.role in _MODAL), None)
    if report is not None:
        return Awaiting.REPORT, report.hwnd
    if not ours:
        return Awaiting.OTHERS, 0
    if unit is not None and (skip_turn or unit_moves):
        return Awaiting.UNIT, 0
    if end_of_turn_prompt:
        return Awaiting.END_OF_TURN, 0
    if viewing:
        return Awaiting.VIEWING, 0
    return Awaiting.IDLE, 0


# --- the stall guard -------------------------------------------------------------------------------------------------
STALL_SECONDS = 10.0          # the game waiting for us and nothing moved this long: the census is taken
RECENSUS_SECONDS = 10.0       # ... and taken again this often while nothing moves
LAST_RESORT_SECONDS = 300.0   # a screen still unknown this long: the supervisor's last resort is asked for
#: told when the census finds a window it cannot name and a reading again did not either: (the census, the stage -
#: "screenshot" first, "last resort" once it has stood LAST_RESORT_SECONDS). The runner hands it to the supervisor,
#: which takes the picture of the screen (and, at the last resort, revives the seat); the API itself never guesses.
ON_UNKNOWN: "Callable[[Census, str], None] | None" = None

_log = Log(Stream.API, ApiTopic)


class StallGuard:
    """Watches `TurnKeeper.attention`'s readings in our move: while what the game shows stands still - the game's
    count of changes, the dialog's count, the turn, the unit up, its place and moves, the reading itself - for
    STALL_SECONDS of readings (a bot busy planning between two readings is not a stall), the census is taken. Where
    it names what waits for input and the quick reading said otherwise, its word is taken; where it finds a window it
    cannot name, it escalates: read again, a picture asked for, the supervisor's last resort. Every census is logged
    (CENSUS) with its windows and verdict."""

    def __init__(self, player: "Player") -> None:
        self._p = player
        self._key: tuple[object, ...] | None = None
        self._since = time.monotonic()
        self._last_look = 0.0
        self._next_census = 0.0
        self._unknown_since: float | None = None
        self._asked: set[str] = set()              # the escalation stages asked for in this stall
        self._logged: Awaiting | None = None
        self.last: Census | None = None            # the last census taken
        self._unit_state: tuple[int, int, int, int] | None = None
        self._taken: "Attention | None" = None     # the census's word over the reading, until the game moves
        self._overruled: "set[Attention]" = set()  # the words taken over the reading in this stall

    def _progress_key(self, a: "Attention") -> tuple[object, ...]:
        """What moves when the game does, cheaply: its count of changes (windows, dialogs, the turn, whose move), the
        dialogs' count, the turn, whose move, the unit up, and the reading. The unit's own steps are looked at only
        when this stands still (`_unit_moved`): the units' table is too large to read at every look."""
        p = self._p
        g = p._raw.game()
        return (p.client.changes(), p.client.dialog()[0], g.turn, g.current_civ, g.active_unit, a)

    def _unit_moved(self) -> bool:
        """Whether the unit up has moved or spent moves since the last time this was asked."""
        up = self._p.active_unit()
        state = (up.index, up.x, up.y, up.moves_spent) if up is not None else None
        moved = state != self._unit_state
        self._unit_state = state
        return moved

    def observe(self, a: "Attention") -> "Attention":
        """The reading `a` of `TurnKeeper.attention` in our move, or the census's where the screen has stood still
        past STALL_SECONDS and the census says otherwise."""
        from .client import Civ2Error
        now = time.monotonic()
        try:
            key = self._progress_key(a)
        except (Civ2Error, AttributeError):
            return a
        if key != self._key or now - self._last_look > STALL_SECONDS:
            # something moved - or nobody looked for a while (the bot planning): the clock starts again
            self._key, self._since, self._next_census = key, now, 0.0
            self._unknown_since, self._asked, self._logged, self._taken = None, set(), None, None
            self._overruled = set()
        self._last_look = now
        if now - self._since < STALL_SECONDS or now < self._next_census:
            return self._taken or a                 # the census's word holds until the game moves or it is taken anew
        try:
            if self._unit_moved():
                self._since = now                   # a unit stepping along is the game moving
                return a
        except (Civ2Error, AttributeError):
            return a
        self._next_census = now + RECENSUS_SECONDS
        return self._settle(a, now)

    def _settle(self, a: "Attention", now: float) -> "Attention":
        from .turn import Attention
        census = self._p.census()
        stalled = now - self._since
        if census.awaiting is Awaiting.UNKNOWN:
            # read again once the game rests: a window caught while it was drawn may be known then
            self._p.client.settled(still_ms=300, timeout=1.0)
            census = self._p.census()
        self.last = census
        verdict_a = attention_for(census.awaiting)
        self._taken = None
        if census.awaiting is Awaiting.UNKNOWN:
            self._unknown_since = self._unknown_since or now
            self._escalate(census, stalled, now)
            return a
        self._unknown_since = None
        if self._logged is not census.awaiting:
            self._logged = census.awaiting
            _log.info(ApiTopic.CENSUS, f"the game stood still {stalled:.0f} s in our move ({a.value}): census "
                      f"{census.describe()}", stalled=round(stalled, 1), reading=a.name, **census.fields())
        if verdict_a is not None and verdict_a is not a and census.awaiting is Awaiting.DIALOG \
                and (census.dialog_section in WAIT_SECTIONS or census.dialog_section == Section.PARLEYWAITING):
            # a dialog that waits on another player ("Awaiting Opponent's Response...", decisions.is_waiting_dialog):
            # its only button, Cancel, aborts - no decision, so the reading "waiting" stands. Taken as one, the bot
            # loop was handed it three times a second for minutes in a parley storm (b019 s1 t254: 64 times)
            return a
        if verdict_a is not None and verdict_a is not a:
            if verdict_a in self._overruled:
                # its word was taken once in this stall and the game did not move: not pressed on it again - the
                # reading stands, and the stall is left to the bot's watchdog and the supervisor
                _log.warning(ApiTopic.CENSUS, f"the census's word ({verdict_a.value}) did not move the game: the "
                             f"reading {a.value} stands", reading=a.name, taken=verdict_a.name,
                             stalled=round(stalled, 1), **census.fields())
                return a
            self._overruled.add(verdict_a)
            _log.warning(ApiTopic.CENSUS, f"the census overrules the reading {a.value}: {census.describe()}",
                         reading=a.name, taken=verdict_a.name, stalled=round(stalled, 1), **census.fields())
            self._taken = verdict_a
            return verdict_a
        return a

    def _escalate(self, census: Census, stalled: float, now: float) -> None:
        """A window the census cannot name, read twice: everything it can read about it logged, then a picture of
        the screen asked for, and after LAST_RESORT_SECONDS the supervisor's last resort. Nothing is pressed."""
        unknown = "; ".join(f"{w.window_class} {w.title!r} at {w.rect} lines {list(w.lines)[:6]} controls "
                            f"{list(w.controls)}" for w in census.unknown)
        stage = "screenshot"
        if self._unknown_since is not None and now - self._unknown_since >= LAST_RESORT_SECONDS:
            stage = "last resort"
        if stage in self._asked:
            return
        self._asked.add(stage)
        _log.warning(ApiTopic.CENSUS, f"the game stood still {stalled:.0f} s in our move with a window the census "
                     f"cannot name ({unknown}): {stage} asked for, nothing pressed", stage=stage,
                     stalled=round(stalled, 1), **census.fields())
        if ON_UNKNOWN is not None:
            try:
                ON_UNKNOWN(census, stage)
            except Exception as e:                  # noqa: BLE001 - the hook is the runner's; the game goes on
                _log.warning(ApiTopic.CENSUS, f"the census's hook failed: {e}", error=e)


def attention_for(awaiting: Awaiting) -> "Attention | None":
    """The `Attention` a verdict stands for (None: UNKNOWN, which stands for none)."""
    from .turn import Attention
    return {Awaiting.FILE_DIALOG: Attention.WINDOW, Awaiting.DIALOG: Attention.DECISION,
            Awaiting.REPORT: Attention.WINDOW, Awaiting.CITY: Attention.CITY_SCREEN, Awaiting.PARLEY: Attention.PARLEY,
            Awaiting.CHAT: Attention.CHAT, Awaiting.UNIT: Attention.UNIT, Awaiting.END_OF_TURN: Attention.END_OF_TURN,
            Awaiting.VIEWING: Attention.VIEWING, Awaiting.IDLE: Attention.WAITING,
            Awaiting.OTHERS: Attention.WAITING}.get(awaiting)
