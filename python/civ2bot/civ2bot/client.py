"""Transport: line-based text protocol to the bot server (see botserver.c)."""
from __future__ import annotations

import os
import socket
import time
from dataclasses import dataclass
from typing import Any, Callable, NamedTuple, NotRequired, TypedDict, cast

from . import logs

DEFAULT_PORT = 4950
_log = logs.Log(logs.Stream.API, logs.ApiTopic)   # slow replies and reconnections: rare, and worth a record
FOCUS_WAIT = 2.0                                  # seconds a field is given to take the keyboard after a click

#: commands without side effects – the only ones that are re-issued automatically after a reconnection
_QUERIES = frozenset({"PING", "READ", "DIALOG", "DLGINFO", "WINDOWS", "SCREENTEXT", "WINTEXT", "MENU", "MAPXY", "IDLE",
                      "CHECKED", "SELECTED", "SCROLLBAR", "PEEKSTATS", "CHANGES", "WAIT", "SCORE"})
MAX_READ = 1 << 16                     # same cap as the server: large reads are split up


class DialogItem(TypedDict):
    index: int
    hwnd: int
    text: str


class DialogCheckbox(TypedDict):
    index: int
    hwnd: int
    checked: bool
    text: str


class DialogButton(TypedDict):
    n: NotRequired[int]          # absent for text input dialogs (Player._prompt)
    code: NotRequired[int]
    hwnd: int
    text: str


class DialogInfo(TypedDict):
    """See Civ2Client.dialog_info. Text input dialogs (Player._prompt) have only buttons, items and edit_hwnd."""
    section: NotRequired[str]
    title: NotRequired[str]
    flags: NotRequired[int]
    selected: NotRequired[int]
    text: NotRequired[list[str]]
    items: list[DialogItem]
    checkboxes: NotRequired[list[DialogCheckbox]]
    buttons: list[DialogButton]
    self: NotRequired[int]
    edit_hwnd: NotRequired[int]
    params: NotRequired[dict[str, str | int]]    # the template's placeholders: {"STRING0": "Cordoba", "NUMBER0": 12}
    #: the rows with no word, kept aside from `items` with their place among all the rows: padding as a rule, but
    #: a round button where a row names a tribe called blank (Player.dialog takes those back)
    blank_rows: NotRequired[list[tuple[int, DialogItem]]]


def _is_colour(fields: list[str]) -> bool:
    return bool(fields) and len(fields[0]) == 6 and all(c in "0123456789abcdef" for c in fields[0])


class ScreenText(TypedDict):
    x: int
    y: int
    w: int
    h: int
    colour: int                  # 0xRRGGBB, as the text is drawn; -1 where the shim is older than the field
    text: str


class InputState(NamedTuple):
    """GetForegroundWindow, the game thread's active, focus and capture windows and GUITHREADINFO flags (0x4 menu
    mode, 0x2 move/size, 0x10 popup menu), whether the system holds the left button down, and the map's gates that
    drop a press or a key now (MAP_GATE_*; -1 from an older server or an exe whose map the DLL does not know): what a
    player sees as the game not yet answering the mouse."""
    foreground: int
    active: int
    focus: int
    capture: int
    flags: int
    left_button_down: bool
    map_gate: int = -1


MAP_GATE_MODAL = 0x1        # a modal of the game's own is up: the map's press returns at once
MAP_GATE_HANDLING = 0x2     # a network game's map still handles a press, release or key (the last Go To's walk)
MAP_GATE_VIEWING = 0x4      # View Pieces: a press starts nothing
MAP_GATE_BUSY = 0x8         # the map in a busy state


class MapXY(TypedDict):
    hwnd: int
    x: int
    y: int
    w: int
    h: int
    visible: bool
    view_w: NotRequired[int]     # the size of the map's view (absent where the shim is older than the field)
    view_h: NotRequired[int]


class MenuItem(TypedDict):
    depth: int
    id: int
    text: str
    enabled: bool
    checked: bool
    submenu: bool
    separator: bool


# "class" is a reserved word, hence the functional form
# "role": what the bot server knows the window to be by the graphics object it draws through (WINDOWS ROLES, 1.6):
# "map", "status", "world", "city", "dialog" (the topmost dialog, the one DLGINFO describes), "dialog-below", or "-";
# absent from an older bot server
WindowInfo = TypedDict("WindowInfo", {"hwnd": int, "parent": int, "class": str,
                                      "rect": tuple[int, int, int, int], "title": str, "role": NotRequired[str]})
#: the bot server version that names each window's role (WINDOWS ROLES)
ROLES_VERSION = (1, 6)


class Civ2Error(RuntimeError):
    pass


#: the bot server's refusal of a click on a window that takes no input (botserver.c, CLICK and DRAG)
DISABLED = "the window is disabled"
#: the bot server's refusal of SCORE to anyone but the referee (botserver.c cmd_score)
SCORE_REFUSED = "the score of other peoples is not shown to a player"
NO_MAP_WINDOW = "no map window"                  # MAPXY: the main window has no visible map child (botserver.c)
MAP_WAIT = 2.0                                   # seconds `map_xy` waits for a missing map window to come back


_QUICKACK = getattr(socket, "TCP_QUICKACK", None)


class QuestionPending(Civ2Error):
    """The game asked something of its own while an operation waited for its dialog: a unit on its way asking
    "Continue moving unit?" in the middle of a city's build list. The operation stops at once - rather than wait out
    its time with the question up, and leave its window open behind it - and the caller answers the question
    (Player.decisions) and tries again. Its text says the game is waiting for a decision, as the city window's own
    refusal does."""


class ServerGone(Civ2Error):
    """The bot server does not answer, a reconnection included: the game is gone or being started again (a revive,
    a deploy)."""


class NotOnScreen(Civ2Error):
    """A tile to click is not in the map window (the map has not finished scrolling to it, or two tiles do not fit
    at once): centre it and try again."""


class DialogTimeout(Civ2Error):
    """The dialog an operation opened did not come within its time - the game slow under load, or a notice of its own
    (without a section to tell it by) came first: look at what stands and try again."""


class WindowDisabled(Civ2Error):
    """The window to click does not take input: a dialog of the game's is up over it (the dialog it owns stands
    elsewhere on the screen - a Spanish emissary's request over the audience's portrait, b385), or the control is not
    offered. Answer what stands first."""


class StaleDialog(Civ2Error):
    """The dialog was gone, or on its way out, by the time it was to be answered.

    A dialog change takes about half a second in the game, so a loop that looks and then answers can catch the same
    dialog twice: the second answer arrives when the window is already closing. Callers that poll the game's own
    sequence of dialogs - the start of a game, backing out of the setup, a warning after a change of build - treat
    this as "nothing to do this lap" and look again. Elsewhere it is an error like any other."""


class NoMapWindow(Civ2Error):
    """MAPXY found no map window: the main window had no visible child to draw the map in. Seen 1-5 times a match,
    at a turn's start and in the middle of a unit's moves, each time gone by the next try (`Civ2Client.map_xy` waits
    for it a moment)."""


class ScoreRefused(Civ2Error):
    """SCORE asked by anyone but the referee: the game shows no player another people's score (botserver.c)."""


@dataclass(frozen=True)
class CivScore:
    """One civilization's score as the game's score routine reckons it (score.c) - the referee's record of a match,
    never a player's: no player is shown another people's score. `total` leaves out a landed spaceship's points
    (`landed`; the closing page has them); `conquest` is the sole survivor's bonus, which replaces a smaller total.
    `cities` (no part of the score) is how many cities the civilization holds - the truth a bot's estimate of a
    rival's unseen cities is measured against (H108); None from a bot server before 1.5."""
    civ: int
    total: int
    citizens: int
    wonders: int
    future_advances: int
    peace: int
    pollution: int
    barbarians: int
    conquest: int
    landed: bool
    cities: int | None = None


@dataclass(frozen=True)
class ScoreBoard:
    """SCORE: every living civilization's score at a turn (`scenario`: the game scores a scenario's objectives
    instead, which these figures do not follow)."""
    turn: int
    scenario: bool
    scores: tuple[CivScore, ...]

    @staticmethod
    def parse(text: str) -> "ScoreBoard":
        words = text.split()
        turn, scenario, n = int(words[0]), words[1] == "1", int(words[2])
        scores = []
        for group in words[3:3 + n]:
            v = [int(x) for x in group.split(",")]
            scores.append(CivScore(civ=v[0], total=v[1], citizens=v[2], wonders=v[3], future_advances=v[4], peace=v[5],
                                   pollution=v[6], barbarians=v[7], conquest=v[8], landed=bool(v[9]),
                                   cities=v[10] if len(v) > 10 else None))
        if len(scores) != n:
            raise ValueError(f"SCORE: {n} civilizations announced, {len(scores)} given")
        return ScoreBoard(turn, scenario, tuple(scores))


class Civ2Client:
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT, timeout: float = 10.0,
                 token: str | None = None):
        """`token`: the bot server's token (the game's environment variable CIV2BOT_TOKEN). If omitted it is read from
        the client's own environment variable of the same name; a server without a token accepts anything."""
        self._address, self._timeout = (host, port), timeout
        self.last_drag_how = ""                  # how the last DRAG's press went, as the bot server tells it
        self._token = token if token is not None else os.environ.get("CIV2BOT_TOKEN")
        self._game_dir: str | None = None
        self._version: tuple[int, ...] | None = None
        # told as each call to the game starts (its command) and ends (None): the bot's heartbeat
        self.on_call: Callable[[str | None], None] | None = None
        self._connect()

    def _connect(self) -> None:
        self._broken = False
        self._version = None                         # a game started anew may run another bot server: asked again
        self._rows_due = False                       # a multi-line reply's header has been read, its rows not yet
        self._sock = socket.create_connection(self._address, timeout=self._timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._pending = b""                          # what has arrived beyond the last line read
        if self._token:
            self._exchange(f"AUTH {self._token}")    # a failure here leaves the connection broken (_exchange)

    def close(self) -> None:
        self._sock.close()

    @property
    def connected(self) -> bool:
        """Whether the connection stands as far as this side knows (an exchange that failed broke it)."""
        return not self._broken and self._sock.fileno() != -1

    def __enter__(self) -> "Civ2Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, line: str, rows: bool = False) -> str:
        """One command's reply line; `rows`: the reply is a count of rows that follow, read by `_rows`."""
        if self.on_call is None:
            return self._request_once(line, rows)
        self.on_call(line.split(" ", 1)[0])
        try:
            return self._request_once(line, rows)
        finally:
            self.on_call(None)

    def _rows(self, line: str) -> list[bytes]:
        """A command whose reply is a count, then that many rows. From the command until the last row the connection
        counts as owing rows (`_rows_due`): an interruption anywhere in between - the watchdog's BotStuck after the
        count came back but before the rows were read (b1189 / b1195 at the thaw of a 36-hour pause: the MENU count
        read, its rows left on the line, every later command read the reply before its own) - makes the next exchange
        reconnect instead of reading those rows as its reply."""
        return self._lines(int(self._request(line, rows=True)))

    def _request_once(self, line: str, rows: bool = False) -> str:
        """One command, one reply. If the connection breaks (the game was restarted, a reply was cut off by a timeout)
        the client reconnects – a multi-line reply read halfway would otherwise leave the protocol out of phase. Pure
        queries are then re-issued; input (clicks, keys, menu commands) is NEVER repeated automatically: the caller
        gets an error and reads the state again."""
        started = time.monotonic()
        try:
            reply = self._exchange(line, rows)
            logs.command(line, time.monotonic() - started, len(reply))
            if time.monotonic() - started > self._timeout / 2:
                _log.warning(logs.ApiTopic.CONNECTION, f"{line.split(' ', 1)[0]}: the reply took "
                             f"{time.monotonic() - started:.1f} s", seconds=time.monotonic() - started)
            return reply
        except (OSError, EOFError, ValueError) as e:    # ValueError: the connection closed after a failed reconnection
            _log.warning(logs.ApiTopic.CONNECTION, f"{line.split(' ', 1)[0]}: no reply after "
                         f"{time.monotonic() - started:.1f} s ({e}); reconnecting", error=e)
            self._reconnect(e)
            if line.split(" ", 1)[0] not in _QUERIES:
                raise Civ2Error(f"the connection broke during {line.split(' ', 1)[0]} ({e}); reconnected – read the state again") from None
            try:
                return self._exchange(line, rows)
            except (OSError, EOFError, ValueError) as again:
                raise ServerGone(f"the bot server does not answer {line.split(' ', 1)[0]} ({again})") from None

    def _reconnect(self, cause: BaseException) -> None:
        try:
            self.close()
        except OSError:
            pass
        try:
            self._connect()
        except (OSError, EOFError) as e:
            self._broken = True                      # the next exchange tries again from the start
            raise ServerGone(f"the bot server does not answer ({cause}; reconnection: {e})") from None

    def _lines(self, count: int) -> list[bytes]:
        """The rest of a multi-line reply. An interruption here makes the connection unusable: reconnect and report."""
        try:
            out = []
            for _ in range(count):
                row = self._readline()
                if not row:
                    raise EOFError("the server closed in the middle of a reply")
                out.append(row)
            self._rows_due = False
            return out
        except (OSError, EOFError) as e:
            self._reconnect(e)
            raise Civ2Error(f"the reply was cut off ({e}); reconnected – ask again") from None
        except BaseException:
            self._broken = True                          # interrupted halfway (BotStuck): the rest of the reply is still due
            raise

    def _readline(self) -> bytes:
        """One line of the reply, within the timeout as a whole. The socket's own timeout counts from the last byte
        received, so a reply that keeps trickling in would never time out; this one counts from the start of the
        line. Empty at the end of the connection."""
        deadline = time.monotonic() + self._timeout
        while b"\n" not in self._pending:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"the reply did not finish within {self._timeout:.0f} s")
            self._sock.settimeout(left)
            # Acknowledged at once: a bot server that writes a reply in two pieces (the text, then its newline) and
            # holds the second until the first is acknowledged (Nagle) met the kernel's delayed acknowledgement - 40 ms
            # on every such reply, most of a unit's step in a large game. Linux only, and not sticky: set every time.
            if _QUICKACK is not None:
                self._sock.setsockopt(socket.IPPROTO_TCP, _QUICKACK, 1)
            chunk = self._sock.recv(65536)
            if not chunk:
                line, self._pending = self._pending, b""
                return line
            self._pending += chunk
        line, _, self._pending = self._pending.partition(b"\n")
        return line + b"\n"

    def _exchange(self, line: str, rows: bool = False) -> str:
        try:
            data = line.encode("cp1252")             # the game's character set: Western European letters are fine; Cyrillic etc. are not
        except UnicodeEncodeError as e:
            raise Civ2Error(f"the character {line[e.start]!r} does not exist in the game's character set (Windows-1252)") from None
        # A connection whose last exchange failed is never used again: its reply may still come, late, and would be
        # read as the answer to the next command - out of phase from then on (a game frozen for 20 s: the reply to
        # AUTH came after its timeout and DLGINFO read "OK", int('') killed the referee and the bot gave up)
        if self._broken:
            self._reconnect(EOFError("the last exchange on this connection failed"))
        elif self._rows_due:
            self._reconnect(EOFError("the rows of the last reply on this connection were never read"))
        self._rows_due = rows                        # until `_lines` has read them
        try:
            self._sock.settimeout(self._timeout)
            self._sock.sendall(data + b"\n")
            resp = self._readline()
            if not resp:
                raise EOFError("the connection was closed by the server")
        except (OSError, EOFError):
            self._broken = True
            try:
                self._sock.close()
            except OSError:
                pass
            raise
        except BaseException:
            # interrupted otherwise - the watchdog's BotStuck raised in the middle of the wait (heartbeat.py): the reply
            # may still come and would answer the next command. b109's host bot, unstuck in a READ, read the game's
            # memory as the answer to every command after it until it gave up.
            self._broken = True
            raise
        text = resp.decode("cp1252", "replace").rstrip("\n")       # the game's character set, in both directions
        if text.startswith("OK"):
            return text[3:]
        self._rows_due = False                       # a refusal has no rows after it
        message = text[4:] if text.startswith("ERR ") else text
        if message.startswith("gone: "):                # the window left the screen between the look and this
            raise StaleDialog(message[6:])
        if message.startswith(DISABLED):
            raise WindowDisabled(message)
        if message.startswith(SCORE_REFUSED):
            raise ScoreRefused(message)
        if message.startswith(NO_MAP_WINDOW):
            raise NoMapWindow(message)
        raise Civ2Error(message)

    def ping(self) -> str:
        return self._request("PING")

    def clients(self) -> int | None:
        """Connections the bot server has open, this one included (None from a shim that does not say)."""
        for word in self.ping().split():
            if word.startswith("clients=") and word[8:].isdigit():
                return int(word[8:])
        return None

    def version(self) -> tuple[int, ...]:
        """The bot server's version, as numbers: ("OK civ2bot 1.0 pid=..." → (1, 0)). Asked once."""
        if self._version is None:
            words = self.ping().split()
            text = words[1] if len(words) > 1 else "0"
            self._version = tuple(int(n) for n in text.split(".") if n.isdigit()) or (0,)
        return self._version

    def changes(self) -> int | None:
        """How many changes a player would notice the game has made - windows made, gone, shown, hidden or retitled,
        dialogs up or down, the turn, whose move. None when the bot server does not count them (an older shim, or a
        game whose wait loop is not the shim's): then there is nothing to wait for, and the caller asks again."""
        if self.version() < (1, 1):
            return None
        try:
            return int(self._request("CHANGES"))
        except (Civ2Error, ValueError):
            return None

    def wait_for_change(self, seen: int, seconds: float) -> int | None:
        """Waits until the game's count of changes is no longer `seen`, or `seconds` have passed (kept well inside
        the connection's timeout), and returns the count; None when it is not counted."""
        ms = int(max(0.0, min(seconds, self._timeout / 3)) * 1000)
        try:
            return int(self._request(f"WAIT {seen} {ms}"))
        except (Civ2Error, ValueError):
            return None

    def knows_when_it_rests(self) -> bool:
        """Whether this shim's `IDLE` means "how long the game has been resting" (1.0) or the older "since the last
        burst of work", which never grows past the blinking cursor."""
        return self.version() >= (1, 0)

    def dialog(self) -> tuple[int, int, str]:
        """(seq, depth, section) for the active modal dialog; section "-" = none, "?" = built in code."""
        seq, depth, name = self._request("DIALOG").split(" ", 2)
        return int(seq), int(depth), name

    def dialog_info(self) -> DialogInfo:
        """The contents of the active dialog as the player sees it.

        {section, title, flags, selected, text: [..], items: [{index, hwnd, text}],
         checkboxes: [{index, hwnd, checked, text}], buttons: [{n, std, hwnd, text}]}
        """
        info: dict[str, Any] = {"section": "-", "title": "", "flags": 0, "selected": -1,
                "text": [], "items": [], "checkboxes": [], "buttons": [], "params": {}, "blank_rows": []}
        rows = 0
        for row in self._rows("DLGINFO"):
            key, _, val = row.decode("cp1252", "replace").rstrip("\n").partition(" ")
            if key in ("section", "title"):
                info[key] = val
            elif key == "self":
                info["self"] = int(val, 16)
            elif key == "flags":
                info[key] = int(val, 16)
            elif key == "selected":
                info[key] = int(val)
            elif key == "param":                      # the template's placeholders: STRING0 → text, NUMBER0 → integer
                name, _, value = val.partition(" ")
                # PEOPLE0 → the leader id of the people STRING0 names (the game's own pointer, dlgparams.c)
                info["params"][name] = int(value) if name.startswith(("NUMBER", "PEOPLE")) and value.lstrip("-").isdigit() else value
            elif key == "text":
                info["text"].append(val)
            elif key == "item":
                i, h, *t = val.split(" ", 2)
                item: DialogItem = {"index": int(i), "hwnd": int(h, 16), "text": t[0] if t else ""}
                if item["text"].strip():
                    info["items"].append(item)
                else:                                # empty rows are padding, not options - as a rule
                    info["blank_rows"].append((rows, item))
                rows += 1
            elif key == "checkbox":
                i, h, c, *t = val.split(" ", 3)
                info["checkboxes"].append({"index": int(i), "hwnd": int(h, 16), "checked": c != "0", "text": t[0] if t else ""})
            elif key == "button":
                n, std, h, *t = val.split(" ", 3)
                info["buttons"].append({"n": int(n), "code": int(std, 16), "hwnd": int(h, 16), "text": t[0] if t else ""})
        return cast(DialogInfo, info)

    def click(self, hwnd: int, x: int | None = None, y: int | None = None, double: bool = False,
              wait: float = 0.0) -> bool | None:
        """Clicks; with `wait` (seconds, a point given) the reply comes once the game has handled the click: True -
        what the click did is in the game's state now; False - not handled within the wait (the game is busy);
        None - this shim does not say (older than 1.3), or no wait was asked."""
        cmd = "DBLCLICK" if double else "CLICK"
        line = f"{cmd} {hwnd:x}" + (f" {x} {y}" if x is not None else "")
        if wait > 0 and x is not None:
            line += f" {int(wait * 1000)}"
        return {"1": True, "0": False}.get(self._request(line).strip())

    def idle_ms(self) -> int:
        """How long the game has been resting; 0 = it is working (another player's turn, combat, world building).

        A screen at rest is not quite still - the cursor blinks - so this counts how *often* the game works rather
        than whether it works at all: a game waiting for the player does some twenty-five short bursts a second,
        one thinking does ten times that."""
        return int(self._request("IDLE"))

    def settled(self, still_ms: int = 100, timeout: float = 5.0) -> bool:
        """Waits until the game has been resting for `still_ms`. What is read then is read between two of its own
        breaths, rather than in the middle of one.

        A shim older than 1.0 answers `IDLE` with the time since the last burst of work, which on a screen at rest
        is a millisecond or two whatever the game is doing. Waiting for it there would only burn the timeout, so
        against such a shim this says yes at once - the caller then has what it always used to have."""
        if not self.knows_when_it_rests():
            return True
        end = time.time() + timeout
        while time.time() < end:
            if self.idle_ms() >= still_ms:
                return True
            time.sleep(0.02)
        return False

    def checked(self, hwnd: int) -> bool:
        """Is the checkbox ticked (the tick visible in the box)?"""
        return self._request(f"CHECKED {hwnd:x}") == "1"

    def selected(self, hwnd: int) -> int:
        """The selected choice (0 = first) in the group of radio buttons the control belongs to."""
        return int(self._request(f"SELECTED {hwnd:x}"))

    def window_text(self, hwnd: int) -> str:
        """The whole text of a text field (windows() gives only the first line, truncated)."""
        return self._request(f"WINTEXT {hwnd:x}").replace("\x1e", "\n")

    def drag(self, hwnd: int, x1: int, y1: int, x2: int, y2: int) -> bool | None:
        """Holds the left button down at (x1, y1) until the map shows the Go To cursor, drags to (x2, y2) and releases.
        Whether the cursor came: False - the hold was not taken, and the press was a click on (x1, y1); None from a
        shim that does not say. How the press went - the map's gates still shut at it, the wait for them, whether
        the press was read and handled, a second press - is kept in `last_drag_how` ("" from an older shim)."""
        held, _, how = self._request(f"DRAG {hwnd:x} {x1} {y1} {x2} {y2}").strip().partition(" ")
        self.last_drag_how = how
        return {"1": True, "0": False}.get(held)

    def input_state(self) -> "InputState":
        """The game thread's input state, for a diagnostic of the gestures (a game process that stops taking dragged
        Go To for good), and whether the map takes a press or a key now - the hand's timing, nothing of the game's
        state the bot plays by."""
        fg, active, focus, capture, flags, lbutton, *rest = self._request("INPUT").split()
        gate = int(rest[0], 16) if rest else -1
        return InputState(int(fg, 16), int(active, 16), int(focus, 16), int(capture, 16), int(flags, 16),
                          lbutton == "1", -1 if gate == 0xFF else gate)

    def pixel(self, hwnd: int, x: int, y: int) -> int:
        """The colour on screen at a point of a visible window (client coordinates), 0xRRGGBB - what the player sees
        there. The game draws some of its buttons into pictures (the spaceship's Launch) rather than as controls."""
        return int(self._request(f"PIXEL {hwnd:x} {x} {y}"), 16)

    def screen_text(self, hwnd: int, sort: bool = True) -> list[ScreenText]:
        """All text currently drawn in the window: [{x, y, w, h, colour, text}] in reading order."""
        out: list[ScreenText] = []
        for row in self._rows(f"SCREENTEXT {hwnd:x}"):
            x, y, w, h, *rest = row.decode("cp1252", "replace").rstrip("\n").split(" ", 5)
            # A shim older than the colour field writes the text where the colour now stands, so the field counts
            # only when it looks like one: six hex digits. A game started before the field is not worth breaking for.
            colour, text = (int(rest[0], 16), rest[1] if len(rest) > 1 else "") if _is_colour(rest) else (-1, " ".join(rest))
            out.append({"x": int(x), "y": int(y), "w": int(w), "h": int(h), "colour": colour, "text": text})
        return sorted(out, key=lambda e: (e["y"] // 8, e["x"])) if sort else out

    def net_state(self) -> "tuple[int, int, int]":
        """(peer connections open, milliseconds since anything came from the network, bytes arrived and not read by
        the game - -1 from a bot server that does not say).

        A game whose counterpart has died is not told so - it waits without a word - so this is what says a seat
        is gone: nobody connected, or nothing heard for a long time. A game with bytes unread for long has stopped
        reading its network, whatever it shows (the campaign's "deaf" clients): the host's words pile up in the
        kernel, and the host's send blocks on the full window."""
        parts = self._request("NETSTAT").split()
        return int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) > 2 else -1

    def score(self) -> ScoreBoard | None:
        """Every living civilization's score as the game reckons it - the referee's only (ScoreRefused to a bot's
        token: no player sees it); None from a bot server too old to say (before 1.4)."""
        if self.version() < (1, 4):
            return None
        return ScoreBoard.parse(self._request("SCORE"))

    def threads(self) -> list[str]:
        """Where each of the game's threads stands: "<tid> <module+offset at its instruction pointer>;<return addresses
        on its stack that fall in a module>" - a poor man's backtrace, for a game that has stopped reading its network
        (no debugger can attach in its container)."""
        return [row.decode("cp1252", "replace").rstrip("\n") for row in self._rows("THREADS")]

    def net_delay(self, ms: int) -> None:
        """Testing (debug mode): holds every send and receive back by `ms`, to see what a slow network does."""
        self._request(f"NETSIM ours {ms} 0")

    def game_dir(self) -> str:
        """The directory civ2.exe was started from, as Windows spells it. Asked once and kept: it cannot change."""
        if self._game_dir is None:
            self._game_dir = self._request("GAMEDIR")
        return self._game_dir

    def map_xy(self, x: int, y: int) -> MapXY:
        """Where the map tile (x, y) is drawn in the map window: {hwnd, x, y, w, h, visible, view_w, view_h}.

        The map window is missing for a moment now and then (`NoMapWindow`: the bulk matches' "no map window", 1-5 a
        match, the unit's order lost for the turn); a player waits until the map is back, so this asks again for up
        to MAP_WAIT seconds - MAPXY is a pure query - and only then refuses, naming the windows that stood."""
        deadline = time.monotonic() + MAP_WAIT
        while True:
            try:
                reply = self._request(f"MAPXY {x} {y}")
                break
            except NoMapWindow:
                if time.monotonic() >= deadline:
                    standing = ", ".join(f"{w.get('role', '-')} {w['title']!r}" for w in self.windows()[:8])
                    raise NoMapWindow(f"no map window after {MAP_WAIT:.0f} s (standing: {standing or 'nothing'})") from None
                time.sleep(0.1)
        hwnd, wx, wy, cw, ch, vis, *view = reply.split()
        out: MapXY = {"hwnd": int(hwnd, 16), "x": int(wx), "y": int(wy), "w": int(cw), "h": int(ch), "visible": vis == "1"}
        if len(view) >= 2:
            out["view_w"], out["view_h"] = int(view[0]), int(view[1])
        return out

    def scrollbar(self, hwnd: int) -> tuple[int, int, int]:
        """(position, min, max) for a scrollbar/slider."""
        pos, lo, hi = self._request(f"SCROLLBAR {hwnd:x}").split()
        return int(pos), int(lo), int(hi)

    def scroll(self, hwnd: int, position: int) -> None:
        """Drags the scrollbar's thumb to a position."""
        self._request(f"SCROLL {hwnd:x} {position}")

    def has_focus(self, hwnd: int) -> bool:
        """Whether the field (or a window inside it) has the keyboard - before keys meant for it are pressed. An older
        bot server (before 1.2) cannot tell: False."""
        if self.version() < (1, 2):
            return False
        end = time.monotonic() + FOCUS_WAIT          # a click is handled in the game's own time: the focus follows
        while True:
            try:
                self._request(f"TEXTIN {hwnd:x}")
                return True
            except Civ2Error:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.05)

    def text(self, text: str, into: int | None = None, strict: bool = False) -> None:
        """Types text where the keyboard focus is. With `into`, only into that field: where it has lost the focus the
        bot server types nothing (Civ2Error), for a line meant for a field must never reach the map as orders. An
        older bot server (before 1.2) cannot check: a `strict` field is then refused, any other typed as before (a
        modal dialog's field, which keeps the focus)."""
        if into is None:
            self._request(f"TEXT {text}")
        elif self.version() >= (1, 2):
            if not self.has_focus(into):
                raise Civ2Error("the field does not have the focus: not typed")
            self._request(f"TEXTIN {into:x} {text}")
        elif strict:
            raise Civ2Error("the bot server cannot type into one field only (an older shim): not typed")
        else:
            self._request(f"TEXT {text}")

    def menu(self) -> list[MenuItem]:
        """The menu bar as the player sees it: [{depth, id, text, enabled, checked, submenu, separator}]."""
        out: list[MenuItem] = []
        for row in self._rows("MENU"):
            depth, mid, flags, *text = row.decode("cp1252", "replace").rstrip("\n").split(" ", 3)
            out.append({"depth": int(depth), "id": int(mid, 16), "text": text[0] if text else "",
                        "enabled": "G" not in flags, "checked": "C" in flags,
                        "submenu": "P" in flags, "separator": "S" in flags})
        return out

    def command(self, menu_id: int) -> None:
        """Selects a menu item (WM_COMMAND). The server refuses greyed-out items."""
        self._request(f"COMMAND {menu_id:x}")

    def key(self, vk: int) -> None:
        """Posts a keystroke (virtual key code) to the game's focused window."""
        self._request(f"KEY {vk:x}")

    def windows(self) -> list[WindowInfo]:
        """The game process's visible windows (incl. child windows), in z-order."""
        out: list[WindowInfo] = []
        seen: set[str] = set()
        roles = self.version() >= ROLES_VERSION
        for row in self._rows("WINDOWS ROLES" if roles else "WINDOWS"):
            hwnd, parent, cls, x, y, w, h, *rest = row.decode("cp1252", "replace").rstrip("\n").split(" ", 8 if roles else 7)
            if hwnd in seen:                           # child windows are enumerated from several directions
                continue
            seen.add(hwnd)
            info: WindowInfo = {"hwnd": int(hwnd, 16), "parent": int(parent, 16), "class": cls,
                                "rect": (int(x), int(y), int(w), int(h)), "title": ""}
            if roles:
                info["role"] = rest[0] if rest else "-"
                info["title"] = rest[1] if len(rest) > 1 else ""
            else:
                info["title"] = rest[0] if rest else ""
            out.append(info)
        return out

    def read(self, addr: int, length: int) -> bytes:
        """Reads raw memory from the game process."""
        out = bytearray()
        while length > 0:
            n = min(length, MAX_READ)
            out += bytes.fromhex(self._request(f"READ {addr:x} {n}"))
            addr += n
            length -= n
        return bytes(out)
