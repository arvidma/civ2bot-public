"""Player – the bot API: what a human player sees and can do in the game's GUI.

  Information   PlayerView (view.py): own units/cities, visible foreign units, known map ...
  Dialogs       dialog() / answer(): the same text, options and buttons as shown on screen
  Actions       actions() / do(): the menu bar as it looks right now – only non-greyed items,
                with the game's own context-dependent labels ("Build New City", "Change to Forest")
  Movement      move(): the same numpad keys as in the GUI
  Turn          end_turn(), situation()

All input goes the same way as GUI input (WM_COMMAND, keys, clicks on controls);
so the game does all rule checks itself. The Cheat and Editor menus are not exposed.
"""
from __future__ import annotations

import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Sequence

from .logs import ActionKind, ApiTopic, Log, Stream, action
from . import coverage
from .client import (Civ2Client, Civ2Error, DialogInfo, DialogTimeout, MapXY, MenuItem, NotOnScreen, QuestionPending,
                     ScreenText, StaleDialog, WindowDisabled, WindowInfo)
from .plans import CityGone, DecisionPending, ModalWindowOpen
from .raw import City, RawState, Unit
from .view import PlayerView
from .world import CityRef, Position, Town, TownLookup, UnitOrders, World, city_position, distance
from .screen import ControlKind
from .census import Awaiting, Census, Evidence, SeenWindow, WindowRole, verdict
from .questions import Answer
from .words import HOLDING_SECTIONS, Line, Phrase, Section

if TYPE_CHECKING:
    from .raw import City as RawCity
    from .screen import Layer, Screen, State
    from .rulebook import People, Rulebook

VK_RETURN, VK_ESCAPE, VK_SPACE = 0x0D, 0x1B, 0x20
#: direction → numpad key (the map is isometric: N = straight up on screen)
DIRECTIONS = {"N": 0x68, "NE": 0x69, "E": 0x66, "SE": 0x63, "S": 0x62, "SW": 0x61, "W": 0x64, "NW": 0x67}
HIDDEN_MENUS = (Line.CHEAT, Line.EDITOR)
#: the password dialogs: the question, the warning after a new one, and a word the game will not take
PASSWORD_ASKED, PASSWORD_WARNING, PASSWORD_REJECTED = "PASSWORD1", "PASSWORD4", "PASSWORD0"
DLG_HAS_LISTBOX = 0x1000
MAP_STILL = 0.15                     # seconds a tile stays put on the map before a scroll counts as finished
OVER_AFTER_CLICK = 0.5               # seconds a dialog may stand after its button was clicked before what may have
                                     # opened over it since it was read is looked for (Player.answer)
QUESTION_SETTLES = 1.0               # seconds another dialog stands before it counts as the game's own question
CITY_WINDOW_HOLD = 2.0               # seconds no city window is opened after the game said it cannot proceed past one,
CITY_WINDOW_HOLD_MAX = 10.0          # doubled for each time again in the same turn, at most this
WALK_WAIT = 15.0                     # seconds a click on the map waits at most for the game to walk its Go To units
                                     # (a campaign's dozen Horsemen on Go To walked for more than 5 s: k014b t260)
WALK_POLL = 0.05
WALK_REST_MS = 100                   # ... and then for the game to rest this long (the view centred on the next unit),
WALK_REST_WAIT = 2.5                 # waited for at most this long - in a network game, which seldom rests, the
WALK_REST_WAIT_NET = 0.3             # shorter wait (units.KEY_REST_WAIT)
SAVE_DIALOG_WAIT = 10.0              # seconds a menu command waits once for a file dialog to go (the referee's save)
EDGE_PAUSE = 1.0                     # seconds the game is given after the clicks that took the view as far as it goes
#: the map's scales: a tile 8 px wide zoomed all the way out, 128 all the way in, 8 px a step of Zoom In/Out (64 is the
#: game's Standard Zoom, 40 its Medium Zoom Out); a tile is half as high as it is wide
TILE_W_MIN, TILE_W_MAX, ZOOM_STEP_PX = 8, 128, 8
RECENTRING_WORLD = 1.25              # a round world up to this many times as wide as the view: `recentres`
WORLD_PANEL_ADDR = 0x63C800          # the World window's geometry (game-internals, "The map and units")
WORLD_PANEL_MOVE = 0.6               # seconds a click on the World window is given to start the map's scroll
MOVE_PIECES_WAIT = 1.5               # seconds Move Pieces is given to bring back a unit or the End of Turn prompt
SAVE_PASSES = 5.0                    # seconds an action waits out a save in progress (the file box, "Game saved!") -
                                     # the referee's, answered by whoever saves - before it is refused
WORLD_PANEL_CLICKS = 3               # clicks on it at most for one tile: one, or one more where it had scrolled away


@dataclass
class Action:
    menu: str            # "Orders", "Kingdom" ...
    label: str           # "Build New City"
    shortcut: str        # "b"
    id: int
    checked: bool = False


CITY_WINDOW_ADDR, CITY_WINDOW_CITY_INDEX = 0x6A91B8, 0x159C
#: the city window's buttons; the lower block is two rows of three, the build box has Buy | Change
CITY_BUTTONS = (Line.BUY, Line.CHANGE, Line.INFO, Line.MAP, Line.RENAME, Line.HAPPY, Line.VIEW, Line.EXIT)
AUTO_BUILD = Line.AUTO_OFF          # the build button of a city that chooses its builds itself (it opens the same list)
#: the city window's buttons that open a dialog of their own: never pressed while a notice is up (`city_button`)
_OPENS_DIALOG = frozenset((Line.BUY, Line.CHANGE, Line.RENAME))


def city_button_hwnds(shown: dict[str, int]) -> dict[str, int]:
    """The city window's buttons by the names CITY_BUTTONS uses, two of them read under the game's other name for
    the same button: Change is "Auto Off" where the city chooses its builds itself, and Exit is "Proceed" where the
    game opened the window itself (a city grown, in disorder, a build done - b632 s1 t466, b629 s3: KeyError Line.EXIT
    and a bot that left four times running; the GUI's Proceed closes it as Exit does)."""
    out = dict(shown)
    if Line.CHANGE not in out and AUTO_BUILD in out:
        out[Line.CHANGE] = out[AUTO_BUILD]
    if Line.EXIT not in out and Line.PROCEED in out:
        out[Line.EXIT] = out[Line.PROCEED]
    return out


def _join_row(row: Sequence[ScreenText]) -> str:
    """One row of text, left to right: separate pieces two spaces apart, and text the game draws a letter at a time
    (the spaceship report) as the words it spells - letters that touch run together, a drawn space included."""
    out = ""
    for i, e in enumerate(row):
        if i and not (len(e["text"]) == 1 and len(row[i - 1]["text"]) == 1
                      and e["x"] - (row[i - 1]["x"] + row[i - 1]["w"]) <= 1):
            out += "  "
        out += e["text"]
    return out


@dataclass
@dataclass(frozen=True)
class Control:
    """A clickable control (button, arrow ...) in a game window."""
    label: str                   # the text on the button; empty for icon buttons
    rect: tuple[int, int, int, int]   # (x, y, w, h) relative to the window
    kind: ControlKind = ControlKind.BUTTON
    hwnd: int = field(repr=False, default=0)


class GameWindow:
    """A game window as the player sees it: all text with position, and the controls.

    kind: "map" | "status" | "world" | "city" | "dialog" | "chat" | "parley" | "other" (advisors, tax window etc.)
    `texts` ([{x, y, w, h, text}] in the window's coordinates) and `controls` are read from the game the first time
    they are used - most questions about the windows need only their kind.
    """

    def __init__(self, kind: str, title: str, rect: tuple[int, int, int, int], texts: list[ScreenText] | None = None,
                 controls: list[Control] | None = None, hwnd: int = 0,
                 load_texts: Callable[[], list[ScreenText]] | None = None,
                 load_controls: Callable[[], list[Control]] | None = None, covered: bool = False,
                 evidence: "Evidence | None" = None):
        self.kind, self.rect, self.hwnd = kind, rect, hwnd
        self.evidence = evidence                 # how the kind is known (census.Evidence)
        self.covered = covered                   # wholly under another of the game's windows: what is drawn there is
                                                 # not on the screen (the colour at a point is the window's above)
        self._title, self._texts, self._controls = title, texts, controls
        self._load_texts, self._load_controls = load_texts, load_controls
        if title and kind == "other":
            coverage.saw_window(title)

    @property
    def title(self) -> str:
        """The window's title, or its first line of text when it has none (the game's own windows draw theirs)."""
        if not self._title:
            self._title = self.texts[0]["text"] if self.texts else ""
            if self.kind == "other":
                coverage.saw_window(self._title)
        return self._title

    @property
    def texts(self) -> list[ScreenText]:
        if self._texts is None:
            self._texts = self._load_texts() if self._load_texts else []
        return self._texts

    @property
    def controls(self) -> list[Control]:
        if self._controls is None:
            self._controls = self._load_controls() if self._load_controls else []
        return self._controls

    def __repr__(self) -> str:
        return f"GameWindow(kind={self.kind!r}, hwnd={self.hwnd:x}, rect={self.rect})"

    def lines(self, tolerance: int = 6) -> list[str]:
        """The text row by row, top to bottom, left to right – as one reads the window."""
        rows: list[list[ScreenText]] = []
        for e in sorted(self.texts, key=lambda e: (e["y"], e["x"])):
            if rows and abs(rows[-1][0]["y"] - e["y"]) <= tolerance:
                rows[-1].append(e)
            else:
                rows.append([e])
        return [_join_row(sorted(r, key=lambda e: e["x"])) for r in rows]

    def again(self) -> "GameWindow":
        """The same window with its text to be read anew where it is next used: for a window known to stand whose
        repaint is awaited, without listing every window again for it."""
        return GameWindow(self.kind, self._title, self.rect, None, self._controls, self.hwnd, self._load_texts,
                          self._load_controls, self.covered, self.evidence)

    def control(self, label: str) -> Control:
        for c in self.controls:
            if c.label == label:
                return c
        raise Civ2Error(f"window {self.title!r} has no control {label!r}: {[c.label for c in self.controls]}")


@dataclass
class CityScreen:
    """The open city window: the city it shows and the buttons that can be pressed."""
    city: City | None            # raw.City (own city: complete information)
    buttons: tuple[str, ...] = CITY_BUTTONS
    _hwnds: dict[str, int] = field(repr=False, default_factory=dict)
    window: GameWindow | None = field(repr=False, default=None)
    builds_on_its_own: bool = False  # the build button reads "Auto Off": the city chooses its builds itself until a
                                     # player chooses one - which the same button (it opens the build list) does


@dataclass
class Dialog:
    section: str         # section in GAME.TXT ("?" = built in code, "-" = unknown type)
    title: str
    text: list[str]
    options: list[str]   # radio buttons/list rows
    selected: int        # preselected option
    checkboxes: list[tuple[str, bool]]
    buttons: list[str]
    edit: str | None = None   # the text field's contents if the dialog asks for text (e.g. a city name)
    params: dict[str, str | int] = field(default_factory=dict)   # the GAME.TXT template's placeholders: STRING0.., NUMBER0..
    # mypy is silenced below: the default is an empty dict, which TypedDict cannot express; Player.dialog() always fills it in
    _info: DialogInfo = field(repr=False, default_factory=dict)   # type: ignore[assignment]
    _wins: "list[WindowInfo]" = field(repr=False, compare=False, default_factory=list)   # the window list it was read from

    def __post_init__(self) -> None:
        coverage.saw_dialog(self.section)


#: window kinds whose kind and button labels stay the same for as long as the window object exists
_STABLE_KINDS = frozenset({"map", "status", "world", "city"})
#: the roles the bot server names by the game's object a window draws through (WINDOWS ROLES) that are kinds here
_ROLE_KINDS = frozenset({"map", "status", "world", "city"})
_DIALOG_ROLES = frozenset({"dialog", "dialog-below"})
#: the main window at 1280x960 (the frame 4 px beyond the screen's edges): STATUS_X and FULL_SCREEN were measured on
#: it, and scale with the main window on another screen (`_Frame.scaled`) - the same numbers at 1280x960
REFERENCE_MAIN = (1288, 968)
# a window this large with no more than the two zoom buttons is the map. Not scaled with the screen: the shape test
# also meets the windows of no role, and on a small screen the game's own pictures (the spaceship's 640x479 and the
# backdrop behind it) are that large for the screen - as maps they hid the spaceship report (space_test at 640x480)
MAP_AREA = 600000
STATUS_X = 900                            # the status panel stands right of this (a window the bot server names no role)
ZOOM_BUTTON = 24                          # the map's zoom buttons are at most this wide and high
#: an advisor's note the game shows beside a dialog (ADVICE.TXT's titles): it goes with the dialog
_ADVICE_TITLES = frozenset({Line.MILITARY_ADVISOR, Line.DOMESTIC_ADVISOR, Line.SCIENCE_ADVISOR})
_LAYER_KINDS = {"dialog": "DIALOG", "city": "CITY", "chat": "CHAT", "parley": "PARLEY", "map": "MAP", "status": "STATUS",
                "world": "WORLD"}
FULL_SCREEN = 1000 * 800                  # a window this large that is not the map is one of the game's pictures
_log = Log(Stream.API, ApiTopic)

_SITUATIONS = {"file dialog": "window", "dialog": "dialog", "report": "window", "city": "city", "parley": "parley",
               "chat": "chat", "unit": "unit", "end of turn": "idle", "viewing": "idle", "waiting": "idle"}
#: the city window's title line: the city's name and the date
CITY_TITLE = re.compile(r"^City of .+, (?:A\.D\.|B\.C\.) \d+")


@dataclass(frozen=True)
class _Frame:
    """One look at the window list and the dialog: what a question about the windows is answered from."""
    wins: "list[WindowInfo]"
    dlg: DialogInfo
    chat: set[int]
    dlg_buttons: set[int]
    children: "dict[int, list[WindowInfo]]"

    def scaled(self, measure: int, area: bool = True) -> float:
        """A size measured at 1280x960 (an area, or a length across) on this screen: in proportion to the main
        window's (REFERENCE_MAIN; as it is where no main window is listed). The game draws its map and panels to the
        screen's size, and its own pictures over all of it."""
        main = next((w["rect"] for w in self.wins if w["class"] == "MSWindowClass" and not w["parent"]), None)
        if main is None or main[2] <= 0 or main[3] <= 0:
            return float(measure)
        across = main[2] / REFERENCE_MAIN[0]
        return measure * (across * main[3] / REFERENCE_MAIN[1] if area else across)


def _picture_sized(frame: _Frame, gw: "GameWindow") -> bool:
    """Whether a window of no other kind is one of the game's full-screen pictures by its size: over FULL_SCREEN, or
    - on a smaller screen than 1280x960, where nothing is that large - as large for its screen and bare of text and
    controls (the black backdrop behind the spaceship picture at a launch); an advisor's report, which keeps its own
    size whatever the screen, has both."""
    area = gw.rect[2] * gw.rect[3]
    return area > FULL_SCREEN or (area > frame.scaled(FULL_SCREEN) and not gw.texts and not gw.controls)


TAX_SLIDERS = 3                           # the tax window's sliders: taxes, science, luxuries


def is_tax_text(texts: "Iterable[str]") -> bool:
    """Whether a window's texts are the tax window's: its title line, or its "Taxes:" figure."""
    return any(t == Line.DISTRIBUTE_THE_WEALTH or t.startswith(Line.TAXES) for t in texts)


def _children(wins: "list[WindowInfo]") -> "dict[int, list[WindowInfo]]":
    """Each window's controls and sliders, by its handle."""
    children: dict[int, list[WindowInfo]] = {}
    for k in wins:
        if k["class"] in ("MSControlClass", "MSScrollBarClass"):
            children.setdefault(k["parent"], []).append(k)
    return children


def _map_shaped(w: "WindowInfo", kids: "list[WindowInfo]", frame: "_Frame") -> bool:
    """For an older bot server, which does not name the map: whether a window that holds the dialog record's buttons
    is the map instead - as large as the map, its only controls small icon buttons (the zoom buttons) and those the
    record's. A dialog's own buttons are wide labelled ones."""
    held = [k for k in kids if k["hwnd"] in frame.dlg_buttons]
    return w["rect"][2] * w["rect"][3] > MAP_AREA and len(kids) <= 2 and bool(held) \
        and all(k["rect"][2] <= ZOOM_BUTTON and k["rect"][3] <= ZOOM_BUTTON for k in held)


def _covered(wins: "list[WindowInfo]", w: "WindowInfo") -> bool:
    """Whether a window lies wholly under another of the game's windows, where the player cannot see it: the one it
    belongs to (its ancestor among the main window's children) comes after a sibling in the z-ordered list, and that
    sibling's rectangle holds the window's own. A click on the map brings the map forward over a spaceship's report
    that is still typing, and the game goes on waiting for the report's OK: it is still there to answer."""
    by_hwnd = {x["hwnd"]: x for x in wins}
    top = w
    while top["parent"] in by_hwnd and by_hwnd[top["parent"]]["parent"]:
        top = by_hwnd[top["parent"]]
    x, y, width, height = w["rect"]
    for other in wins:
        if other is top:
            return False
        if other["parent"] == top["parent"] and other["class"] == "MSWindowClass":
            ox, oy, ow, oh = other["rect"]
            if ox <= x and oy <= y and x + width <= ox + ow and y + height <= oy + oh:
                return True
    return False


def _lies_over(wins: "list[WindowInfo]", buttons: "Sequence[int]") -> bool:
    """Whether anything may lie over the dialog whose buttons these are, from the window list alone: a Windows file
    box, or one of the game's windows listed before the dialog's own among its siblings (the list is in z-order, the
    topmost first). Only then is the screen read in full (`Screen.over_dialog`); a dialog on top costs nothing more."""
    if any(w["class"] == "#32770" for w in wins):
        return True
    by_hwnd = {w["hwnd"]: w for w in wins}
    owner = next((by_hwnd[b]["parent"] for b in buttons if b in by_hwnd), None)
    top = by_hwnd.get(owner) if owner is not None else None
    if top is None:
        return False
    while top["parent"] in by_hwnd and by_hwnd[top["parent"]]["parent"]:
        top = by_hwnd[top["parent"]]                # the dialog's ancestor among the main window's own
    for w in wins:
        if w is top:
            return False
        if w["parent"] == top["parent"] and w["class"] == "MSWindowClass":
            return True
    return False


_UNWRITTEN = "\u00cc" * 4                        # 0xCC, the fill of memory nobody has written (and the padding between functions)


def _legible(text: str) -> bool:
    """Text a dialog could show: no control characters (the line-break marker 0x1E aside) and no run of fill bytes."""
    return _UNWRITTEN not in text and all(c >= " " or c in "\x1e\t" for c in text)


def _chat_windows(wins: "list[WindowInfo]") -> set[int]:
    """The chat window is recognised by its two text fields (input and log). The title will not do: when the game
    opens the window for the recipient it has no window title."""
    parents = [w["parent"] for w in wins if w["class"] == "MSEditBoxClass"]
    return {p for p in parents if parents.count(p) >= 2}


def _click_point(m: "MapXY") -> "tuple[int, int] | None":
    """Where in the map window a click lands on the tile: its centre where that is shown - else, for a tile the view
    cannot bring further in (a row by the map's edge, half below the window), a point of the tile that is shown, well
    inside its diamond. None where too little of the tile is shown."""
    cx, cy = m["x"] + m["w"] // 2, m["y"] + m["h"] // 2
    if m["visible"]:
        return cx, cy
    if "view_w" not in m or "view_h" not in m:
        return None
    px, py = min(max(cx, 2), m["view_w"] - 3), min(max(cy, 2), m["view_h"] - 3)
    if abs(px - cx) / (m["w"] / 2) + abs(py - cy) / (m["h"] / 2) < 0.7:
        return px, py
    return None


def _shown_at_edge(where: "MapXY", moved: bool, same_point: bool) -> bool:
    """After a click on the World window: whether the tile is in view as far as the map goes - the click moved
    nothing, or the next would land on the same point of the panel and so move nothing either (the map stands at the
    world's edge) - and enough of it is shown to be clicked (`_click_point`)."""
    return (not moved or same_point) and _click_point(where) is not None


def _shown_tiles(ref: "MapXY", x: int, y: int, width: int) -> "Callable[[int, int], bool] | None":
    """Which tiles the map window shows, from where one tile (x, y) is drawn: a tile's column moves half a tile
    width per x, its row half a tile height per y, and the world wraps east to west. None where the shim does not
    report the view's size."""
    if "view_w" not in ref or "view_h" not in ref:
        return None
    cw, ch, vw, vh = ref["w"], ref["h"], ref["view_w"], ref["view_h"]
    ox, oy = ref["x"] - x * cw // 2, ref["y"] - y * ch // 2

    def shown(tx: int, ty: int) -> bool:
        cy = oy + ty * ch // 2 + ch // 2
        return 0 <= cy < vh and any(0 <= ox + sx * cw // 2 + cw // 2 < vw for sx in (tx, tx - width, tx + width))
    return shown


@dataclass(frozen=True)
class WorldPanel:
    """What the World window (the panel above the status panel) draws: the whole world, or as much of it as fits, at
    `tile_px` pixels a tile across and `row_px` a row down, from column `first_x` and row `first_y` on, centred in the
    rectangle `left`, `top`, `right`, `bottom` of the window. The player sees all of it: the world drawn small, and
    which part of it - where the world wraps, the panel keeps the map window's view in its middle."""
    tile_px: int
    row_px: int
    rows: int
    columns: int
    first_y: int
    first_x: int
    left: int
    top: int
    right: int
    bottom: int

    @staticmethod
    def parse(data: bytes) -> "WorldPanel":
        import struct
        v = struct.unpack("<15i", data[:60])
        return WorldPanel(tile_px=v[0], row_px=v[1], rows=v[2], columns=v[3], first_y=v[4], first_x=v[5],
                          left=v[11], top=v[12], right=v[13], bottom=v[14])

    def point(self, x: int, y: int, width: int, wraps: bool, nearest: bool = False) -> "tuple[int, int] | None":
        """Where in the window tile (x, y) is drawn - a click there centres the map window on it - or None where the
        panel does not show it (scrolled away from it, a geometry not read right). `nearest`: where it is not drawn,
        the drawn tile nearest it - a click there scrolls the panel towards it."""
        if self.tile_px <= 0 or self.row_px <= 0 or self.right <= self.left or self.bottom <= self.top \
                or self.columns <= 0 or self.rows <= 0:
            return None
        dx, dy = x - self.first_x, y - self.first_y
        if wraps and width > 0:
            dx %= width
        if nearest:
            dx, dy = min(max(dx, 0), 2 * self.columns - 1), min(max(dy, 0), self.rows - 1)
        if not (0 <= dx < 2 * self.columns and 0 <= dy < self.rows):
            return None
        ox = self.left + (self.right - self.left - self.columns * self.tile_px) // 2
        oy = self.top + (self.bottom - self.top - self.rows * self.row_px) // 2
        px, py = ox + (dx + 1) * self.tile_px // 2, oy + dy * self.row_px + self.row_px // 2
        if not (self.left <= px < self.right and self.top <= py < self.bottom):
            return None
        return px, py


def recentres(tile_w: int, view_w: int, map_w: int, wraps: bool) -> bool:
    """Whether the game centres the view anew on nearly every unit it brings up, at tiles `tile_w` px wide, though the
    unit is in view: on a round world a little wider than the view (`map_w` half tiles across), for the units of about
    half the world. Each centring scrolls the map, and a click made meanwhile is not heard: waking a unit took 2 to 4 s
    instead of 0.3. Seen at 1,200 px of world in a view of 996 (60 columns at 40 px, 100 at 24, 150 at 16), not at 1,280,
    not where the whole world is in view, and not on a flat world (game-internals, "The map's scales")."""
    return wraps and view_w < tile_w * map_w / 2 <= RECENTRING_WORLD * view_w


def fitting_tile_width(view_w: int, view_h: int, dx: int, dy: int) -> int:
    """The widest tile, a whole zoom step, at which two tiles `dx` (half tiles across) and `dy` (rows) apart are both
    shown a tile clear of the view's edges with the view centred on one of them (`units._fits_round`'s test)."""
    across = view_w / 2 / (abs(dx) / 2 + 1)
    down = view_h / (abs(dy) / 2 + 1)                    # half as high as wide: (h = w / 2) per half row
    w = int(min(across, down)) // ZOOM_STEP_PX * ZOOM_STEP_PX
    return max(TILE_W_MIN, min(TILE_W_MAX, w))


def _clickable(m: "MapXY") -> bool:
    """Whether a tile is drawn well inside the map window: a tile on the edge counts as visible, but a click on its
    centre can land on the window's frame or title (Pompeii, in a corner under "Roman Map", did not open for three
    turns). A tile a whole tile clear of the edges is clicked; one nearer is brought in first."""
    if not m["visible"]:
        return False
    if "view_w" not in m or "view_h" not in m:
        return True
    cx, cy = m["x"] + m["w"] // 2, m["y"] + m["h"] // 2
    return m["w"] <= cx <= m["view_w"] - m["w"] and m["h"] <= cy <= m["view_h"] - m["h"]


class Player:
    def __init__(self, client: Civ2Client):
        self.client = client
        self.view = PlayerView(client)
        self.last_drag: tuple[int, ...] | None = None    # the last drag's ends in the map window, and the view's size
        self._raw = self.view._raw                   # one reader: a snapshot (RawState.snapshot) holds for both
        self._menu_held: list[MenuItem] | None = None    # the menu bar read once inside `one_menu`
        self._menu_holding = False
        self._file_dialogs_waited: set[int] = set()     # file dialogs a menu command has waited on once (`do`)
        from .advisors import Council
        from .chat import Herald
        from .city import CityGovernor
        from .decisions import Chancellor
        from .diplomacy import ForeignOffice
        from .espionage import SecretService
        from .lobby import Lobby
        from .production import Foreman
        from .realm import Treasurer
        from .rulebook import Rulebook
        from .science import Academy
        from .space import SpaceRace
        from .turn import TurnKeeper
        from .units import Commander
        from .world import Atlas
        self._rulebook: Rulebook | None = None
        self._played_reread: frozenset[int] = frozenset()   # the peoples playing when the rulebook was last read anew
        self._kinds: dict[tuple[int, int, int, int, frozenset[int]], str] = {}          # window fingerprint → kind
        self._fixed_controls: dict[tuple[int, int, int, int, frozenset[int]], list[Control]] = {}
        self._tax_windows: set[tuple[int, int, int, int, frozenset[int]]] = set()   # fingerprints read as the tax window
        self._disabled: set[int] = set()       # windows that refused a click as taking no input (Layer.disabled)
        self._phantoms: set[tuple[int, str, int]] = set()   # dialog records read with buttons in no dialog, logged
        self._city_window_held_until = 0.0     # no city window opened before (hold_city_windows)
        self._city_window_holds: dict[int, int] = {}     # turn → times the game said it cannot proceed past one
        # The domains – see docs/api-design.md. Everything they do goes through the methods of this class.
        self.world = Atlas(self)               # map, units, cities, other powers
        self.turn = TurnKeeper(self)           # what the game is waiting for; hand over the turn
        self.decisions = Chancellor(self)      # the game's questions and the player's answers
        self.units = Commander(self)           # the unit awaiting orders: moves and orders
        self.cities = CityGovernor(self)       # citizens and land: inspect / evaluate / commit / survey
        self.production = Foreman(self)        # the city's build: build list, change, buy
        self.chat = Herald(self)               # Chat with Kings (network game)
        self.lobby = Lobby(self)               # the main menu: new game with choices
        self.advisors = Council(self)          # the advisors' lists as typed reports
        self.science = Academy(self)           # the science advisor: report, research goal
        self.space = SpaceRace(self)           # World → Spaceships: whose ships, each one's report
        self.diplomacy = ForeignOffice(self)   # the Foreign Minister, intelligence, audiences
        self.espionage = SecretService(self)   # diplomats and spies: what they can do to a city or a unit
        self.realm = Treasurer(self)           # treasury and rates: inspect / budget / evaluate / commit

    @property
    def rulebook(self) -> "Rulebook":
        """Names of unit types, buildings and advances, read from the game (read once)."""
        if self._rulebook is None:
            from .rulebook import Rulebook
            self._rulebook = Rulebook.read(self.client)
        return self._rulebook

    def rulebook_with(self, leaders: "Iterable[int]") -> "Rulebook":
        """The rulebook, read anew where a people plays that it did not hold in play when it was read: a
        civilization new to the game (a civil war's, one reborn as another people) brings names of its own. `leaders`:
        the peoples (leader numbers) the game's civilizations play now. Read anew once for each new set of them."""
        rules = self.rulebook
        played = frozenset(k for k in leaders if 0 <= k < len(rules.peoples))
        if rules.in_play and not played <= rules.in_play and played != self._played_reread:
            self._played_reread = played
            self._rulebook = None
            rules = self.rulebook
        return rules

    # --- state -----------------------------------------------------------
    def dialog(self) -> Dialog | None:
        info = self.client.dialog_info()
        if info["section"] == "-" or not info.get("self"):
            return self._prompt()
        if not info["buttons"] or any(b["hwnd"] == 0 for b in info["buttons"]):
            return None                      # the dialog is still being built; not clickable yet
        wins = self.client.windows()
        # A dialog the game builds in code can be read in the moment it is set up or torn down, when its fields still
        # point at whatever the memory held before: uninitialised fill, even the program's own code. What a player
        # could not read on the screen is not a question yet: buttons that are no windows, text that is no text.
        live = {w["hwnd"] for w in wins}
        words = [info["title"], *info["text"], *(i["text"] for i in info["items"]), *(b["text"] for b in info["buttons"])]
        if any(b["hwnd"] not in live for b in info["buttons"]) or not all(map(_legible, words)):
            return None
        if self._owned_by_tax_window(wins, _children(wins), info):
            return None
        if self._phantom_dialog(_Frame(wins, info, _chat_windows(wins), {b["hwnd"] for b in info["buttons"]},
                                       _children(wins)), info):
            return None
        for b in info["buttons"]:                   # standard buttons can have their own text on screen ("Start Game" for OK)
            try:
                shown = " ".join(e["text"] for e in self.client.screen_text(b["hwnd"])).strip()
            except Civ2Error:
                shown = ""
            if shown:
                b["text"] = shown
        self._blank_rows_back(info, wins)
        indexes = [i["index"] for i in info["items"]]
        selected = indexes.index(info["selected"]) if info["selected"] in indexes else -1
        chat = _chat_windows(wins)
        edit_box = next((w for w in wins if w["class"] == "MSEditBoxClass" and w["parent"] not in chat), None)
        if edit_box:                                # dialog with a text field (city name ...)
            info["edit_hwnd"] = edit_box["hwnd"]
        return Dialog(info["section"], info["title"], info["text"], [i["text"] for i in info["items"]],
                      selected, [(c["text"], c["checked"]) for c in info["checkboxes"]],
                      [b["text"] for b in info["buttons"]], edit=edit_box["title"] if edit_box else None,
                      params=dict(info.get("params", {})), _info=info, _wins=wins)

    def _prompt(self, wins: "list[WindowInfo] | None" = None) -> Dialog | None:
        """Text input dialogs (city name, network name ...) are shown differently from other dialogs:
        a named window with a text field and the buttons OK/Cancel."""
        wins = self.client.windows() if wins is None else wins
        edit = next((w for w in wins if w["class"] == "MSEditBoxClass"), None)
        if not edit:
            return None
        dlg = next((w for w in wins if w["hwnd"] == edit["parent"]), None)
        if edit["parent"] in _chat_windows(wins):                       # the chat window is not a question; see chat.py
            return None
        btns = sorted((w for w in wins if w["parent"] == edit["parent"] and w["class"] == "MSControlClass"),
                      key=lambda w: w["rect"][0])
        if not dlg or not btns:
            return None
        info: DialogInfo = {"buttons": [{"text": t, "hwnd": b["hwnd"]} for t, b in zip(("OK", "Cancel"), btns)],
                "items": [], "edit_hwnd": edit["hwnd"]}
        return Dialog("-", dlg["title"], [], [], -1, [], [b["text"] for b in info["buttons"]], edit=edit["title"],
                      _info=info, _wins=wins)

    # --- windows ------------------------------------------------------------
    # A window's kind is decided from the window list's structure where it can be (dialog, chat), and otherwise from
    # its text and its controls, read once: the kind is then remembered under the window's fingerprint - handle, class,
    # parent, size and the handles of its controls - which the same window object keeps as long as it exists. The
    # windows that are always there (map, status, world) and an open city window therefore cost no screen text at all
    # after the first look. Only the kind (and the fixed button labels of those windows) is remembered, never text
    # that shows the game's state; every question starts from a fresh window list.

    def _frame(self) -> "_Frame":
        wins = self.client.windows()
        dlg = self.client.dialog_info()
        return _Frame(wins, dlg, _chat_windows(wins), {b["hwnd"] for b in dlg["buttons"]}, _children(wins))

    def _read_texts(self, hwnd: int) -> list[ScreenText]:
        texts: list[ScreenText] = []
        seen: set[tuple[int, int, str]] = set()
        try:
            raw_texts = self.client.screen_text(hwnd)
        except Civ2Error:                          # the window was closed since the listing
            return texts
        for e in raw_texts:
            key = (e["x"], e["y"], e["text"])        # the same text exists both on the drawing surface and on screen
            if key not in seen:
                seen.add(key)
                texts.append(e)
        return texts

    def _read_controls(self, frame: "_Frame", w: WindowInfo) -> list[Control]:
        ox, oy = w["rect"][0], w["rect"][1]
        controls = []
        for k in frame.children.get(w["hwnd"], []):
            try:
                label = " ".join(e["text"] for e in self.client.screen_text(k["hwnd"]))
            except Civ2Error:
                continue
            kx, ky, kw, kh = k["rect"]
            controls.append(Control(label, (kx - ox, ky - oy, kw, kh), hwnd=k["hwnd"],
                                    kind=ControlKind.SCROLLBAR if k["class"] == "MSScrollBarClass" else ControlKind.BUTTON))
        return controls

    def _is_tax_window(self, children: "dict[int, list[WindowInfo]]", w: WindowInfo) -> bool:
        """Whether `w` is the tax window (Kingdom → Tax Rate): its three sliders, and its title line or "Taxes:"
        among what it draws. It is a report a player closes with OK, never a question of the game's - even when the
        dialog the bot server reads is the tax window's own memory: b764 s1 t345 listed it as a "dialog" by its
        buttons, the attention said DECISION with no question to read, `rates()` found no tax window, and nothing
        closed it until the seat was revived ten minutes on."""
        kids = children.get(w["hwnd"], [])
        if sum(k["class"] == "MSScrollBarClass" for k in kids) < TAX_SLIDERS:
            return False
        fingerprint = (w["hwnd"], w["parent"], w["rect"][2], w["rect"][3], frozenset(k["hwnd"] for k in kids))
        if fingerprint in self._tax_windows:
            return True
        if not is_tax_text(e["text"] for e in self._read_texts(w["hwnd"])):
            return False                            # not, or not drawn yet: read again at the next look
        if len(self._tax_windows) > 16:
            self._tax_windows.clear()
        self._tax_windows.add(fingerprint)
        return True

    def _owned_by_tax_window(self, wins: "list[WindowInfo]", children: "dict[int, list[WindowInfo]]",
                             info: DialogInfo) -> bool:
        """Whether the dialog read (`info`) has its buttons in the tax window: the window's memory, read as a
        dialog's, not a question standing."""
        by_hwnd = {x["hwnd"]: x for x in wins}
        owners = {by_hwnd[b["hwnd"]]["parent"] for b in info["buttons"] if b["hwnd"] in by_hwnd}
        return bool(owners) and all(o in by_hwnd and self._is_tax_window(children, by_hwnd[o]) for o in owners)

    def _iter_windows(self, frame: "_Frame") -> Iterator[GameWindow]:
        for w in frame.wins:
            if w["class"] != "MSWindowClass" or not w["parent"]:
                continue
            yield self._game_window(frame, w)

    def _game_window(self, frame: "_Frame", w: WindowInfo) -> GameWindow:
        """The window as a GameWindow of its kind, known by what it is: by the game's object it draws through where
        the bot server names it (WINDOWS ROLES: the map, the panels, the city window, a dialog), by its structure (the
        chat's two text fields, the tax window's sliders, a prompt's text field), by what it was known as before, and
        otherwise by its text and controls. A window is a dialog by being one - the bot server's dialog window, or
        the holder of the dialog's buttons that is none of the windows known otherwise: a dialog record whose buttons
        are the map's zoom buttons (b1204 s1 t378: a gone dialog's memory) does not make the map a dialog."""
        hwnd = w["hwnd"]
        kids = frame.children.get(hwnd, [])
        fingerprint = (hwnd, w["parent"], w["rect"][2], w["rect"][3], frozenset(k["hwnd"] for k in kids))
        texts: list[ScreenText] | None = None
        controls = self._fixed_controls.get(fingerprint)
        has_edit = any(k["class"] == "MSEditBoxClass" and k["parent"] == hwnd for k in frame.wins)
        role = w.get("role")                        # None: an older bot server, which does not name roles
        evidence: Evidence
        if hwnd in frame.chat:                      # structure alone: chat or negotiation
            evidence = Evidence.CHAT_FIELDS
            if w["title"]:
                kind = "parley" if w["title"].startswith(Phrase.NEGOTIATING_WITH) else "chat"
            else:
                texts = self._read_texts(hwnd)
                first = texts[0]["text"] if texts else ""
                kind = "parley" if first.startswith(Phrase.NEGOTIATING_WITH) else "chat"
        elif role in _ROLE_KINDS:
            kind, evidence = str(role), Evidence.GRAPHICS
            if fingerprint not in self._kinds:
                # its controls read once and kept with it - the city window's once its buttons are labelled
                controls = self._read_controls(frame, w)
                if kind != "city" or len(set(CITY_BUTTONS) & {c.label for c in controls}) >= 4:
                    self._remember(fingerprint, kind, controls)
        elif self._is_tax_window(frame.children, w):
            kind, evidence = "other", Evidence.TAX_SLIDERS     # whatever the dialog read says (_is_tax_window)
        elif role in _DIALOG_ROLES:
            kind, evidence = "dialog", Evidence.GRAPHICS
        elif has_edit:
            kind, evidence = "dialog", Evidence.TEXT_FIELD
        elif fingerprint in self._kinds:
            kind, evidence = self._kinds[fingerprint], Evidence.REMEMBERED
        elif any(k["hwnd"] in frame.dlg_buttons for k in kids) and not (role is None and _map_shaped(w, kids, frame)):
            kind, evidence = "dialog", Evidence.DIALOG_BUTTONS
        else:
            texts = self._read_texts(hwnd)
            controls = self._read_controls(frame, w)
            all_text = {e["text"] for e in texts}
            # its buttons by their labels - four of them will do: one is now and then drawn without its word
            # (Ribblehead's Change, Veii's three in long run C)
            labelled = len(set(CITY_BUTTONS) & {c.label for c in controls}) >= 4
            if labelled or CITY_TITLE.match(w["title"]):
                # the buttons, or the title line ("City of Pompeii, A.D. 1878, ...") the window is drawn with: a
                # city window just opened is as large as the map and its buttons are not labelled yet
                kind = "city"
                evidence = Evidence.CITY_BUTTONS if labelled else Evidence.CITY_TITLE
            elif w["rect"][0] > frame.scaled(STATUS_X, area=False) and (Line.STATUS in all_text or any(t.startswith((Phrase.A_D, Phrase.B_C)) for t in all_text)):
                # the panel's heading is not always among the texts it has drawn; the year line always is
                kind, evidence = "status", Evidence.STATUS_TEXT
            elif all_text == {Line.WORLD}:
                kind, evidence = "world", Evidence.WORLD_TEXT
            elif w["rect"][2] * w["rect"][3] > MAP_AREA and len(controls) <= 2:
                # the map has its two zoom buttons; a just-opened city window, as large, has many not yet labelled
                kind, evidence = "map", Evidence.MAP_SHAPE
            else:
                kind, evidence = "other", Evidence.NONE
            if kind in _STABLE_KINDS and (kind != "city" or labelled):     # its buttons are read again until labelled
                self._remember(fingerprint, kind, controls)
        return GameWindow(kind, w["title"], w["rect"], texts, controls, hwnd,
                          load_texts=lambda: self._read_texts(hwnd), load_controls=lambda: self._read_controls(frame, w),
                          covered=_covered(frame.wins, w), evidence=evidence)

    def _remember(self, fingerprint: tuple[int, int, int, int, frozenset[int]], kind: str,
                  controls: list[Control]) -> None:
        """A window of a stable kind remembered under its fingerprint, with its controls."""
        if len(self._kinds) > 256:                 # windows come and go: forget the old ones now and then
            self._kinds.clear()
            self._fixed_controls.clear()
        self._kinds[fingerprint] = kind
        self._fixed_controls[fingerprint] = controls

    def _phantom_dialog(self, frame: "_Frame", info: DialogInfo) -> bool:
        """Whether the dialog the bot server reads (`info`) has its buttons in a window that is known to be no
        dialog - the map, a panel, the city window: then no question stands, whatever the
        record says. b1204 s1 t378: a dialog "?" whose two buttons were the map's zoom buttons stood 40 minutes, the
        map taken for a dialog, the game for waiting on a decision, and nothing done. Logged once per record."""
        by_hwnd = {x["hwnd"]: x for x in frame.wins}
        owners = {by_hwnd[b["hwnd"]]["parent"] for b in info.get("buttons", []) if b["hwnd"] in by_hwnd}
        for o in owners:
            w = by_hwnd.get(o)
            if w is None or w["class"] != "MSWindowClass" or not w["parent"]:
                continue
            gw = self._game_window(frame, w)
            if gw.kind not in _STABLE_KINDS:
                # only a window known for certain to be no dialog: a dialog with text fields of its own (CUSTOMTRIBE's
                # names) has the chat's structure, and the tax window is _owned_by_tax_window's
                continue
            key = (int(info.get("self") or 0), str(info.get("section", "")), o)
            if key not in self._phantoms:
                self._phantoms.add(key)
                if len(self._phantoms) > 64:
                    self._phantoms = {key}
                _log.warning(ApiTopic.CENSUS, f"a dialog {info.get('section')!r} read with its buttons in the "
                             f"{gw.kind} window ({gw.evidence.value if gw.evidence else '?'}): no dialog stands - "
                             "the record is a gone dialog's", section=info.get("section"), window=gw.kind,
                             hwnd=o, evidence=gw.evidence.name if gw.evidence else None,
                             buttons=[b["hwnd"] for b in info.get("buttons", [])])
            return True
        return False

    def windows(self) -> list[GameWindow]:
        """All visible game windows, topmost first, with their text and their controls."""
        return list(self._iter_windows(self._frame()))

    def window(self, kind: str) -> GameWindow | None:
        return next((w for w in self._iter_windows(self._frame()) if w.kind == kind), None)

    @action(ActionKind.CLICK_CONTROL)
    def click_control(self, window: GameWindow, label: str) -> None:
        try:
            self.client.click(window.control(label).hwnd)
        except WindowDisabled:
            self._disabled.add(window.hwnd)
            raise

    @action(ActionKind.CLICK_IN)
    def click_in(self, window: GameWindow, x: int, y: int, double: bool = False, wait: float = 0.0) -> bool | None:
        """Click on a point in a window (the window's own coordinates, the same as GameWindow.texts). A window that
        takes no input (WindowDisabled) is remembered as such: `screen` marks its layer, and a dialog under it in the
        z-order is the one to answer. With `wait` (seconds) the call returns once the game has handled the click
        (True), or False when it had not within the wait; None from a bot server that does not say."""
        try:
            return self.client.click(window.hwnd, x, y, double=double, wait=wait)
        except WindowDisabled:
            self._disabled.add(window.hwnd)
            raise

    def scrollbar(self, control: Control) -> tuple[int, int, int]:
        """(position, min, max) for a slider/scrollbar."""
        return self.client.scrollbar(control.hwnd)

    @action(ActionKind.SCROLL)
    def scroll(self, control: Control, position: int) -> None:
        """Drags the slider/scrollbar to a position (like dragging the thumb with the mouse)."""
        self.client.scroll(control.hwnd, position)
        time.sleep(0.25)

    def tax_window(self) -> GameWindow | None:
        """The tax window if it is open and its figures are drawn (the "Taxes:" line among its texts)."""
        return next((w for w in self.windows() if w.kind == "other" and any(e["text"].startswith(Line.TAXES) for e in w.texts)),
                    None)

    def rates(self) -> dict[str, int] | None:
        """Reads the tax window (if it is open): {"Taxes": 30, "Science": 50, "Luxuries": 20, "max": 70}."""
        w = self.tax_window()
        if w is None:
            return None
        out: dict[str, int] = {}
        for e in w.texts:
            for key in ("Taxes", "Science", "Luxuries"):
                if e["text"].startswith(key + ":"):
                    out[key] = int(e["text"].split(":")[1].strip().rstrip("%"))
            if "Maximum Rate:" in e["text"]:
                out["max"] = int(e["text"].split("Maximum Rate:")[1].strip().rstrip("%"))
        return out

    @action(ActionKind.RATES)
    def set_rates(self, taxes: int, science: int, luxuries: int) -> dict[str, int]:
        """Opens the tax window (Kingdom → Tax Rate), drags the sliders with the arrows, confirms with OK.
        The values in percent, summing to 100. Returns what the window showed before OK."""
        if taxes + science + luxuries != 100 or any(v % 10 for v in (taxes, science, luxuries)):
            raise Civ2Error("the rates must be multiples of 10 summing to 100")
        if self.rates() is None:
            self.do(Line.TAX_RATE)
            end = time.time() + 5
            while self.rates() is None and time.time() < end:
                time.sleep(0.05)
        want = {"Taxes": taxes, "Science": science, "Luxuries": luxuries}
        for _ in range(3):                          # the sliders affect each other: repeat until it matches
            cur = self.rates()
            if cur is None:
                raise Civ2Error("the tax window did not open")
            if all(cur.get(k) == v for k, v in want.items()):
                break
            win = self.tax_window()
            if win is None:
                raise Civ2Error("the tax window did not open")
            bars = dict(zip(("Taxes", "Science", "Luxuries"),
                            sorted((c for c in win.controls if c.kind is ControlKind.SCROLLBAR), key=lambda c: c.rect[1])))
            for key in sorted(want, key=lambda k: want[k] - cur[k]):   # lower first, then raise
                self.scroll(bars[key], want[key] // 10)
        shown = self.rates()
        if shown is None:
            raise Civ2Error("the tax window did not open")
        win = self.tax_window()
        if win is None:
            raise Civ2Error("the tax window did not open")
        self.click_control(win, Line.OK)
        self.wait_gone(win.hwnd)
        return shown

    def city_screen(self) -> CityScreen | None:
        """The city window if it is open (opened by the game e.g. for a new city, via a map click or "Zoom to City").
        `window` has all the text shown (resources, improvements, trade ...) and all the controls."""
        w = self.window("city")
        if w is None:
            return None
        import struct
        (idx,) = struct.unpack("<i", self.client.read(CITY_WINDOW_ADDR + CITY_WINDOW_CITY_INDEX, 4))
        with self._raw.snapshot():                      # the game record once, and the one city's record
            city = self._raw.city(idx)
            if city is not None and city.owner != self._raw.game().human_civ:
                city = None
        hwnds = city_button_hwnds({c.label: c.hwnd for c in w.controls if c.label})
        automatic = AUTO_BUILD in hwnds
        return CityScreen(city, tuple(l for l in CITY_BUTTONS if l in hwnds), hwnds, w, automatic)

    def city_button(self, name: str, shown: "CityScreen | GameWindow | None" = None) -> None:
        """Presses a button in the city window: Buy, Change, Info, Map, Rename, Happy, View, Exit. `shown` is the
        city window as the caller has just looked it up (`city_screen`, `window("city")`): pressed without looking
        for it again - its buttons are the same windows as long as it stands."""
        if isinstance(shown, CityScreen):
            hwnds = shown._hwnds
        else:
            w = shown if shown is not None else self.window("city")
            if w is None:
                raise Civ2Error("the city window is not open")
            hwnds = city_button_hwnds({c.label: c.hwnd for c in w.controls if c.label})
        hwnd = hwnds.get(name)
        if hwnd is None:
            # a window read before its buttons are drawn (b629 s3: Exit missing twice on a simple seat, each a KeyError
            # that counted as a fault of the bot's): a refusal, which the loop asks again after
            raise Civ2Error(f"the city window shows no {name} button yet ({', '.join(hwnds) or 'no button'})")
        if name in _OPENS_DIALOG:
            # a notice of the game's that came up since the last look (WELOVEKING, CASUALTY, OURTURNTOMOVE): the
            # press would be taken inside the notice's loop and its dialog open over the notice, where it waits
            # unread (the production list "What shall we build in X?" over a notice, 8 of 11 OVER_DIALOG lines in
            # pass 213). A player reads the notice first; one DLGINFO when nothing is up
            info = self.client.dialog_info()
            if info["section"] != "-" and info.get("self") and (d := self.dialog()) is not None:
                raise QuestionPending(f"the game is waiting for a decision ({d.section}): {name} would open under it")
        self.client.click(hwnd)

    @action(ActionKind.CLICK_TILE)
    def click_tile(self, x: int, y: int, double: bool = False) -> None:
        """Clicks a map tile – as in the GUI: opens a city, activates a unit, picks the target for Go To.
        The tile must be visible in the map window."""
        m = self.client.map_xy(x, y)
        point = _click_point(m)
        if point is None:
            raise NotOnScreen(f"tile ({x}, {y}) is not visible in the map window")
        self._no_dialog_under("a click on the map")
        self.client.click(m["hwnd"], point[0], point[1], double=double)

    def pick_tile(self, x: int, y: int) -> None:
        """Clicks a map tile to pick what stands there - a unit, our city - and never to move. A click on a tile
        next to the unit awaiting orders where our own units stand moves that unit there (measured: a Phalanx in
        Madrid stepped out onto the Settlers it was to hand the turn to, its move spent, and the Settlers' orders
        came with the Phalanx's menu); a player looks first - View → View Pieces (v) - and then clicks. The click
        that picks a unit ends viewing mode by itself."""
        active = self.active_unit()
        if active is not None:
            w, _ = self.view.map_size()
            beside = distance(Position(active.x, active.y), Position(x, y), 0 if self.view.game().flat_world else w) == 1
            if beside and not self.viewing_pieces() and self.can(Line.VIEW_PIECES):
                self.do(Line.VIEW_PIECES)
        self.click_tile(x, y)

    @action(ActionKind.DRAG_TILE)
    def drag_tile(self, x1: int, y1: int, x2: int, y2: int) -> bool | None:
        """Holds the mouse button down on a map tile and drags to another – the GUI's Go To to an arbitrary tile
        when (x1, y1) is the active unit's tile. Both tiles must be shown in the map window - a tile in a row by the
        map's edge, half below the window, where it shows (`_click_point`). Whether the Go To cursor came (False: the
        press was a click on (x1, y1); None from a shim that does not say)."""
        a, b = self.client.map_xy(x1, y1), self.client.map_xy(x2, y2)
        pa, pb = _click_point(a), _click_point(b)
        if pa is None or pb is None:
            # where each was drawn, and the view's size and scale: b381's second seat was refused 286 times with
            # tiles 8 apart after four zooms out, which the bare refusal could not tell apart from a far target
            raise NotOnScreen(f"tiles ({x1}, {y1}) and ({x2}, {y2}) are not visible in the map window at the same time"
                              f" (drawn at ({a['x']}, {a['y']}) and ({b['x']}, {b['y']}), tiles {a['w']}x{a['h']},"
                              f" view {a.get('view_w', -1)}x{a.get('view_h', -1)})")
        self._no_dialog_under("a drag on the map")
        self.last_drag = (*pa, *pb, a.get("view_w", -1), a.get("view_h", -1))
        return self.client.drag(a["hwnd"], *pa, *pb)

    def _no_dialog_under(self, what: str) -> None:
        """A dialog that came up a moment ago - a unit's promotion after a battle - or a spaceship's report is waiting:
        a click on the map would bring the map forward over it, where the player never sees it again, and the game
        goes on waiting for it. A player reads it first."""
        from .screen import Gesture
        screen = self.screen(turn=False)
        if not screen.allows(Gesture.MAP_CLICK):
            top = screen.top
            if screen.dialog:                   # a question of the game's own: the caller answers it and goes on
                raise QuestionPending(f"the game is waiting for a decision ({screen.dialog}): {what} would bury it")
            raise Civ2Error(f"the game is waiting on {top.kind.value if top else 'a window'} "
                            f"({screen.dialog or (top.title if top else '')}): {what} would bury it")

    @action(ActionKind.CENTER_ON)
    def center_on(self, x: int, y: int, max_clicks: int = 8, zoom_in: int = 3) -> None:
        """Makes tile (x, y) visible, clear of the window's edges (`_clickable`). As in the GUI: a click on the World
        window centres the map window on the tile clicked there (`_centre_by_world`), however far away; what that
        leaves short - a row by the map's edge - and a view without the World window are done on the map itself: a
        click on an empty map tile centres the map there, so we click our way forward via the visible empty tile
        closest to the target. A tile whose click did not move
        the map is not clicked again: the next closest one is tried instead. Zoomed out, the view does not scroll as
        far towards the map's edges - the rows by the bottom edge stay below the window (b013: from row 97 down with
        tiles 48 px wide) - and a player zooms in: up to `zoom_in` times, each followed by another try. A view left
        at a zoom where the game keeps centring it (`recentres`) is taken further out first."""
        where = self.client.map_xy(x, y)
        calm = self.calm_tile_width(where)
        if calm != where["w"]:
            self.zoom_to(calm, x, y)
            where = self.client.map_xy(x, y)
        if _clickable(where):
            return
        if self._centre_by_world(x, y, where):
            return
        where = self.client.map_xy(x, y)
        busy = {(u.x, u.y) for u in self.view.my_units()} | {(c.x, c.y) for c in self.view.my_cities()} \
            | {(u.x, u.y) for u in self.view.visible_units()} | {(c.x, c.y) for c in self.view.known_cities()}
        w, h = self.view.map_size()
        # around the world where it wraps: measured straight across, the nearest tile to a target beyond the seam lay
        # the other way round, and the clicks took the view away from it (b005, (38, 28) from x 3768 px to 6528)
        wraps = not self.view.game().flat_world

        def across(tx: int) -> int:
            d = abs(tx - x)
            return min(d, w - d) if wraps else d
        tiles = sorted((across(tx) + abs(ty - y), ty, tx) for ty in range(h) for tx in range(ty % 2, w, 2)
                       if (tx, ty) not in busy)
        tried: set[tuple[int, int]] = set()
        # a click moves the view about half a window: as many as the way needs (b007, a flat world, the tile 4,600
        # px away - eight clicks did not get there)
        if "view_w" in where and "view_h" in where:
            far = max(abs(where["x"] - where["view_w"] // 2) / (where["view_w"] / 2.5),
                      abs(where["y"] - where["view_h"] // 2) / (where["view_h"] / 2.5))
            max_clicks = max(max_clicks, int(far) + 4)
        # Only a click that moved the view counts against max_clicks. Right after a scroll the game takes no click
        # for a moment - under load longer than the wait below - and that click goes for nothing; counted, every other
        # click was spent so (b023: a target 116 tiles away not reached, the view zoomed in for it again and again, a
        # turn of nine minutes). Clicks in a row that did not move the view are bounded as all clicks were before: fewer,
        # and a game slow to take the first clicks after an action was zoomed in on (duel_test failed six of six).
        moved, idle = 0, 0
        while moved < max_clicks and idle < max_clicks:
            shown = _shown_tiles(where, x, y, w)
            # nearest first. Where the shim reports the view's size, which tiles are shown is worked out from one
            # answer (the view is a linear map of the tiles) and only the choice is confirmed; otherwise the game is
            # asked tile by tile, which on a large map with the view far away is thousands of calls.
            best = next((t for t in tiles if (t[2], t[1]) not in tried and (shown is None or shown(t[2], t[1]))
                         and _clickable(self.client.map_xy(t[2], t[1]))), None)
            if best is None:
                break
            tried.add((best[2], best[1]))
            self.click_tile(best[2], best[1])
            idle += 1
            end = time.time() + 0.6                # the map scrolls: wait for the view, not for the clock
            while time.time() < end:
                now = self.client.map_xy(x, y)
                if _clickable(now):
                    self._map_still(x, y)
                    return
                if (now["x"], now["y"]) != (where["x"], where["y"]):
                    where = now                    # it moved, but not far enough: go on from the new view
                    moved, idle = moved + 1, 0
                    break
                time.sleep(0.03)
        if _click_point(self.client.map_xy(x, y)) is not None:
            # as far in as the map goes (a row by the pole never gets clear). The clicks that took the view there are
            # still being worked through for a moment: a click at once was not taken (b013's Samarra, by the bottom
            # edge, never opened - and did after a pause). A network game never rests, so a pause it is.
            if tried:
                time.sleep(EDGE_PAUSE)
            return
        if zoom_in > 0 and self.can(Line.ZOOM_IN):
            self._zoom(Line.ZOOM_IN, x, y)
            now = self.client.map_xy(x, y)
            if self.calm_tile_width(now) != now["w"]:
                self._zoom(Line.ZOOM_IN, x, y)     # past the zoom that would be left again at once
            return self.center_on(x, y, max_clicks, zoom_in - 1)
        raise Civ2Error(f"could not bring tile ({x}, {y}) into view")

    def world_panel(self) -> WorldPanel:
        """The World window's geometry: what the panel draws and where (`WorldPanel`)."""
        return WorldPanel.parse(self.client.read(WORLD_PANEL_ADDR, 60))

    def _centre_by_world(self, x: int, y: int, where: "MapXY") -> bool:
        """One click on the World window where it draws tile (x, y): the map window centres there, as a player brings
        a far part of the world into view (some eight clicks across the map before, 0.1-0.6 s each). Whether the tile
        is clickable afterwards, or shown as far as the view goes (a row by the world's edge); False where the panel is
        not shown or does not draw the tile, or the clicks left it short."""
        panel = self.window("world")
        if panel is None or panel.covered:
            return False
        w, _ = self.view.map_size()
        wraps = not self.view.game().flat_world
        clicked: tuple[int, int] | None = None
        for _ in range(WORLD_PANEL_CLICKS):
            try:
                geometry = self.world_panel()
            except Civ2Error:
                return False                         # a DLL before the panel's geometry was public
            # a tile the panel has scrolled away from (it keeps the view in its middle): its nearest drawn tile
            # first, and the panel, scrolled, then draws it
            point = geometry.point(x, y, w, wraps) or geometry.point(x, y, w, wraps, nearest=True)
            if point is None:
                return False
            if point == clicked:
                # the same point again moves nothing: the map stands at the world's edge. A tile shown as far as it
                # comes is taken, not clicked towards on a map that no longer scrolls (api_test's t_center_on at
                # 1280x960: 17 clicks and 9.6 s for four edge tiles, against 4 and 2.6 s at 1600x1200)
                if not _shown_at_edge(where, moved=False, same_point=True):
                    return False
                time.sleep(EDGE_PAUSE)
                return True
            self._no_dialog_under("a click on the World window")
            self.click_in(panel, *point)
            clicked, moved = point, False
            end = time.time() + WORLD_PANEL_MOVE
            while time.time() < end:
                now = self.client.map_xy(x, y)
                if (now["x"], now["y"], now["w"]) != (where["x"], where["y"], where["w"]):
                    self._map_still(x, y)
                    moved = True
                    break
                time.sleep(0.03)
            where = self.client.map_xy(x, y)
            if _clickable(where):
                return True
            if _shown_at_edge(where, moved=moved, same_point=False):
                # centred as far as the view goes: a row by the world's edge, shown as much as it ever is (clicks on
                # the map, each waited for in vain, took 4.5 s more for senior.sav's bottom row)
                time.sleep(EDGE_PAUSE)
                return True
        return False

    def calm_tile_width(self, where: "MapXY", tile_w: int | None = None) -> int:
        """`tile_w` (else the view's own, read in `where`), or the next zoom step out at which the game leaves the view
        alone (`recentres`)."""
        w = where["w"] if tile_w is None else tile_w
        if "view_w" not in where:
            return w
        across, wraps = self.view.map_size()[0], not self.view.game().flat_world
        while w > TILE_W_MIN and recentres(w, where["view_w"], across, wraps):
            w -= ZOOM_STEP_PX
        return w

    def zoom_to(self, tile_w: int, x: int, y: int, timeout: float = 2.0) -> int:
        """View → Zoom Out (or In) as many times as take the map to tiles `tile_w` px wide (`ZOOM_STEP_PX` a step,
        within the game's range), pressed in a row and then waited for once, as a player presses the key until the
        view is right. The zoom steps the map moved (out positive, in negative)."""
        before = self.client.map_xy(x, y)["w"]
        target = max(TILE_W_MIN, min(TILE_W_MAX, tile_w))
        steps = (before - target) // ZOOM_STEP_PX
        if steps == 0:
            return 0
        line = Line.ZOOM_OUT if steps > 0 else Line.ZOOM_IN
        item = next((a for a in self.actions() if a.label == line), None)
        if item is None:
            return 0
        for _ in range(abs(steps)):
            self.client.command(item.id)
        end = time.time() + timeout
        while time.time() < end and self.client.map_xy(x, y)["w"] != target:
            time.sleep(MAP_STILL / 3)
        self._map_still(x, y)
        return (before - self.client.map_xy(x, y)["w"]) // ZOOM_STEP_PX

    def _zoom(self, line: Line, x: int, y: int, timeout: float = 2.0) -> bool:
        """View → Zoom In or Zoom Out (`line`), and wait until the map is drawn at the new scale around tile (x, y):
        the game takes the menu's command in its own time, and under load the view was read at the old scale - b381's
        second seat zoomed out four times in a second for a Go To drag, read the tiles 72 px wide each time, and was
        refused "not visible in the map window at the same time" 286 times with the target eight tiles away."""
        before = self.client.map_xy(x, y)["w"]
        if before >= TILE_W_MAX if line == Line.ZOOM_IN else before <= TILE_W_MIN:
            return False                             # as far as it goes: the menu still offers it, and nothing comes
        self.do(line)
        end = time.time() + timeout
        while time.time() < end and self.client.map_xy(x, y)["w"] == before:
            time.sleep(MAP_STILL / 3)
        self._map_still(x, y)
        return self.client.map_xy(x, y)["w"] != before      # whether the scale changed (False: not taken in time)

    def _map_still(self, x: int, y: int, timeout: float = 2.0) -> None:
        """Waits until the map has stopped scrolling: the tile stands where it stood a moment ago. The game finishes a
        scroll over several of its steps; a click or drag measured in the middle of it lands on another tile."""
        end, last = time.time() + timeout, self.client.map_xy(x, y)
        while time.time() < end:
            time.sleep(MAP_STILL)
            now = self.client.map_xy(x, y)
            if (now["x"], now["y"]) == (last["x"], last["y"]):
                return
            last = now

    def _settle(self, done: "Callable[[], bool]", timeout: float = 0.6) -> bool:
        """Waits until the game shows the result of what was just clicked or typed, instead of pausing for a guess.
        A question of the game is also a synchronisation point with its thread, so a false answer means "not yet"."""
        end = time.time() + timeout
        while True:
            try:
                if done():
                    return True
            except Civ2Error:
                pass                               # the control is on its way out: the answer will not come
            if time.time() >= end:
                return False
            time.sleep(0.02)

    def _choose(self, wins: "Sequence[int]", idx: int, d: "Dialog", tries: int = 3) -> None:
        """Clicks option `idx` of a dialog's radio buttons until the game shows it selected, as a player looks before
        pressing OK: a click the game has not taken leaves the dialog's default (its first row) chosen, and OK then
        answers with that one - "Select Unit To Activate" brought the stack's top unit up instead of the one asked
        for (a Spy picked, the Diplomat above it activated, and taken for a Spy with no moves left). Refused
        (`StaleDialog`) where the choice never shows, so the wrong answer is never given. Only that dialog insists:
        the others (SPYMENU, REALLYCHEAT, PICKPLAYER) read as not chosen while their answers work, so their choice
        is looked at once, as before."""
        if d.title != Line.SELECT_UNIT_TO_ACTIVATE:
            self.client.click(wins[idx])
            self._settle(lambda: self._chosen(wins, idx, d))
            return
        for _ in range(tries):
            self.client.click(wins[idx])
            if self._settle(lambda: self._chosen(wins, idx, d)):
                return
        raise StaleDialog(f"option {idx} ({d.options[idx]!r}) of {d.section!r} would not be selected")

    def _chosen(self, wins: "Sequence[int]", idx: int, d: "Dialog") -> bool:
        """Whether option `idx` shows selected, read where the dialog keeps it: "Select Unit To Activate" keeps the
        chosen row's unit in its own record (`selected` against the `items`' indices, the units), while its
        controls' state reads 1 for every row; the others keep their record where it stood and the radio group's
        state follows the click."""
        if d.title == Line.SELECT_UNIT_TO_ACTIVATE:
            info = self.client.dialog_info()
            items = info.get("items") or []
            return len(items) == len(wins) and info.get("selected") == items[idx]["index"]
        return self.client.selected(wins[idx]) == idx

    def _typed(self, hwnd: int, text: str, stall: float = 0.6, limit: float = 30.0) -> bool:
        """Waits until the field holds `text`, for as long as what it holds keeps changing: a long name typed into a
        game under load arrives a character at a time (the file dialog kept 'Z' of a path when a fixed wait ran out
        and the next try wiped what was still arriving). False once it has stood still for `stall` seconds."""
        end, last, since = time.time() + limit, None, time.time()
        while time.time() < end:
            try:
                now = self.client.window_text(hwnd)
            except Civ2Error:
                return False                       # the field is gone
            if now == text:
                return True
            if now != last:
                last, since = now, time.time()
            elif time.time() - since > stall:
                return False
            time.sleep(0.02)
        return False

    def wait_dialog_gone(self, section: "str | None" = None, timeout: float = 0.5) -> bool:
        """Waits until the dialog just answered is off the screen: gone, or replaced by another one.

        `answer()` returns once the game has popped the dialog, but the window itself lingers for as long as the
        change takes to draw, and a caller that goes straight on can catch it. Asking the game is the answer to
        that - no dialog, or a different one - rather than pausing for as long as it usually takes."""
        end = time.time() + timeout
        while True:
            d = self.dialog()
            if d is None or (section is not None and d.section != section):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.03)

    def wait_gone(self, hwnd: int, timeout: float = 3.0) -> bool:
        """Waits until the window is no longer listed: what a click on its Close set in motion is done.

        The listing is also a synchronisation point with the game's thread, so this is the answer to "I pressed
        Close, when may I go on?" - a question that is otherwise answered with a guess at the game's speed."""
        end = time.time() + timeout
        while True:
            if not any(w["hwnd"] == hwnd for w in self.client.windows()):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.03)

    def town_lookup(self) -> TownLookup:
        """A lookup of the cities the game names in its texts (`Town`: the tile and owner where we know the city), by
        the world as it stands - read once, at the first name asked, so that a dialog with no city in it costs
        nothing. Handed to `Decision`, an `Audience`, a `Parley`, the reports."""
        towns: dict[str, Town] | None = None

        def look(name: str) -> Town:
            nonlocal towns
            if towns is None:
                # the cities alone, ours and the foreign ones we know, as `World.town_named` finds them - not a whole
                # survey of the units and the powers (one for each city read with its trade rows)
                towns = {}
                for called, x, y, owner in reversed(self.view.named_cities()):  # the first of a name wins: ours
                    towns[called] = Town(called, Position(x, y), owner)
            word = name.strip()
            return towns.get(word, Town(word))
        return look

    def people_of_civ(self, civ: int | None) -> "People | None":
        """The people a civilization of the game plays, by its number (a `Town`'s owner, a sighted unit's): the colour
        its cities and units are drawn in, which tells a player whose they are where a name does not (a tribe named
        blank, two named alike). None for the barbarians, an unknown owner or a civilization not in play."""
        if civ is None or civ <= 0:
            return None
        leader = next((c.leader for c in self._raw.civs() if c.index == civ), None)
        return self.rulebook.people(leader) if leader is not None else None

    def own_city(self, city: CityRef, at: "Position | None" = None) -> "RawCity":
        """Our city that `city` means: by its tile (a `Position`, or a snapshot of the city), or by name. Two of our
        cities can bear the same name (the game runs out of names and starts again); then a name alone is refused,
        and `at`, the city's tile, says which one is meant."""
        mine = self.view.my_cities()
        where = city_position(city) or at
        if where is not None:
            here = [c for c in mine if (c.x, c.y) == (where.x, where.y)
                    and (city_position(city) is not None or c.name == city)]
            if not here:
                raise CityGone(f"no own city at {where}" + (f" named {city!r}" if isinstance(city, str) else ""))
            return here[0]
        named = [c for c in mine if c.name == city]
        if not named:
            raise Civ2Error(f"no own city is named {city!r}")
        if len(named) > 1:
            raise Civ2Error(f"{len(named)} of our cities are named {city!r}: say which by its tile "
                            f"({', '.join(f'({c.x},{c.y})' for c in named)})")
        return named[0]

    def city_shown(self, city: CityRef, at: "Position | None" = None) -> "tuple[RawCity, CityScreen | None]":
        """`own_city`, and the city window as it stands (None when none is open). A city named by its tile that the
        open window shows is that window's record: our cities are not all read again for it (a visit asks this
        each time it reads or changes the city)."""
        screen = self.city_screen()
        where = city_position(city)
        if where is not None and screen is not None and screen.city is not None \
                and (screen.city.x, screen.city.y) == (where.x, where.y):
            return screen.city, screen                  # city_screen hands out only a city of ours
        return self.own_city(city, at), screen

    @action(ActionKind.CITY_OPEN)
    def hold_city_windows(self) -> float:
        """The game said it cannot proceed while a city window is open (CITYMODAL1): it is working through something -
        at the turn's start, the cities' reports - and a window opened again at once stops it again (b685 s1 t365:
        eighteen times in 13 s, each Close City Window followed by the next city's window). As a player waits for the
        game, no city window is opened for CITY_WINDOW_HOLD seconds, doubled each time again in the turn up to
        CITY_WINDOW_HOLD_MAX. Returns the hold."""
        try:
            turn = self.view.game().turn
        except Civ2Error:
            turn = -1
        n = self._city_window_holds.get(turn, 0) + 1
        self._city_window_holds = {turn: n}
        hold = min(CITY_WINDOW_HOLD * 2.0 ** (n - 1), CITY_WINDOW_HOLD_MAX)
        self._city_window_held_until = time.time() + hold
        return hold

    def _walks_over(self, timeout: float = WALK_WAIT, rest: bool = False) -> float:
        """Waits, as a player does, until the game has walked the units it moves by itself - the unit just given Go To,
        and each unit after it with a Go To of its own that the game hands the turn to and walks on at once - and a
        unit stands blinking for orders (or none is up), then for the game to rest a moment: it centres the view on
        that unit then. A click on the map before that is lost, or lands on a tile the view has since scrolled away
        from (k014b t141-166: 24 city windows "did not open", right after a Go To; on its t165 save, a city
        clicked at once after a Go To opened in 3 of 9 tries, after this wait in 20 of 20). With `rest` the rest is
        waited for even with no unit walking: a click already lost was lost to work the active unit does not show -
        a step by key that spent the unit's moves and handed the turn on, a walk that outlasted `timeout` (k014b t260:
        both clicks on Lutetia lost, the second sent at once). Returns the seconds waited for the walk (0.0 when no
        unit was walking)."""
        began = time.time()
        walked = False
        while time.time() - began < timeout:
            unit = self.active_unit()
            if unit is None or unit.orders_name != UnitOrders.GOING_TO.value:
                break
            walked = True
            time.sleep(WALK_POLL)
        waited = time.time() - began
        if walked or rest:
            self.client.settled(WALK_REST_MS, WALK_REST_WAIT_NET if self.view._raw.game().multi_type else WALK_REST_WAIT)
        return waited if walked else 0.0

    def open_city(self, city: CityRef, timeout: float = 5, at: "Position | None" = None) -> CityScreen:
        """Opens the city window by clicking the city on the map (`own_city` says which city `city` and `at` mean) -
        after the hold the game asked for, if any (`hold_city_windows`)."""
        target = self.own_city(city, at)
        if (held := self._city_window_held_until - time.time()) > 0:
            time.sleep(held)
        for attempt in range(2):                     # a click can get lost (right after loading, while the map scrolls)
            other = self.city_screen()
            if other is not None and other.window is not None:
                if other.city is not None and other.city.index == target.index:
                    return other
                # another city's window lies over the map: the click would land in it (the first click can open a
                # neighbour's, and a window left open by an earlier step does the same)
                self.city_button(Line.EXIT, other)
                self.wait_gone(other.window.hwnd)
            # a report or a picture over the map (an advance's Civilopedia page, an intelligence report) needs no
            # decision and keeps the click off the map: closed first (22 city operations refused in an hour of the
            # campaign with "the game is waiting on report")
            self.clear_for(f"opening {target.name}")
            self._walks_over(rest=attempt > 0)
            self.center_on(target.x, target.y)
            self.pick_tile(target.x, target.y)
            end = time.time() + timeout / 2
            while time.time() < end:
                cs = self.city_screen()
                if cs and cs.city and cs.city.index == target.index:
                    return cs
                if self.dialog() is not None:        # a question intervened: it must be answered first
                    raise DecisionPending(f"the city window for {target.name!r} did not open: the game is waiting for a decision")
                time.sleep(0.05)
            # a loaded machine's game may still be drawing it: the click is not repeated before the game is still
            # (b134's Hippo Regius, its window not open in time, rioted a second turn under a democracy)
            self.client.settled(80, timeout)
            cs = self.city_screen()
            if cs and cs.city and cs.city.index == target.index:
                return cs
        raise Civ2Error(f"the city window for {target.name!r} did not open")

    def _wait_dialog(self, section: str, timeout: float = 5.0) -> Dialog:
        """The dialog the operation opened. Another the game shows instead, and keeps showing, is its own question
        (QuestionPending): waiting it out only left the city window open behind it, the question asked again and
        again (258 times, and twenty build lists timed out, in one turn of long run big)."""
        end = time.time() + timeout
        other: tuple[str, float] | None = None
        while time.time() < end:
            d = self.dialog()
            if d and d.section == section:
                return d
            if d is not None and d.section not in ("-", "?"):
                if other is None or other[0] != d.section:
                    other = (d.section, time.time())
                elif time.time() - other[1] >= QUESTION_SETTLES:
                    raise QuestionPending(f"the game is waiting for a decision ({d.section}), not showing {section!r}")
            else:
                other = None
            time.sleep(0.05)
        raise DialogTimeout(f"timed out waiting for dialog {section!r}")

    @action(ActionKind.BUILD)
    def set_production(self, city: CityRef, item: str) -> None:
        """Opens the city, presses Change, picks the row starting with `item` and closes the city window."""
        target = self.own_city(city)
        screen = self.city_screen()
        if not (screen and screen.city and screen.city.index == target.index):
            screen = self.open_city(Position(target.x, target.y))
        self.city_button(Line.CHANGE, screen)
        self._wait_dialog(Section.PRODUCTION)
        self.answer(option=item)
        time.sleep(0.3)
        if self.city_screen():
            self.city_button(Line.EXIT)

    def active_unit(self) -> Unit | None:
        """The own unit awaiting orders (blinking on the map), else None."""
        with self._raw.snapshot():                      # the game record once (the units' count is in it too)
            g = self._raw.game()
            if g.active_unit < 0:
                return None
            for u in self._raw.units(owner=g.human_civ):
                if u.index == g.active_unit:
                    return u
            return None

    def _dialog_shown(self, frame: _Frame) -> bool:
        """Whether dialog() would find a dialog, decided from one look (dialog() also reads the buttons' text)."""
        info = frame.dlg
        if info.get("section", "-") == "-" or not info.get("self"):
            return self._prompt(frame.wins) is not None
        return bool(info["buttons"]) and all(b["hwnd"] != 0 for b in info["buttons"]) \
            and not self._owned_by_tax_window(frame.wins, frame.children, info) and not self._phantom_dialog(frame, info)

    def screen(self, turn: bool = True) -> "Screen":
        """The screen as a state (screen.py): every window in its z-order as a typed layer, from one look - the
        window list and the dialog, read again should the dialog change meanwhile. With `turn`, and only the map and
        its panels open, the menus and the status panel are asked about the turn too (a unit waiting, the End of
        Turn prompt, view mode)."""
        from .screen import Layer, LayerKind, Screen
        from .turn import is_spaceship_picture          # (turn → player: imported here)
        for _ in range(3):
            before = self.client.dialog()[0]
            frame = self._frame()
            if self.client.dialog()[0] == before:
                break
        layers: list[Layer] = []
        status: GameWindow | None = None
        for w in frame.wins:
            if w["class"] == "#32770":                  # Windows' own box, a window of its own above the game's
                layers.append(Layer(LayerKind.FILE_DIALOG, w["hwnd"], w["title"], w["rect"]))
        dialog_shown = self._dialog_shown(frame)
        for gw in self._iter_windows(frame):
            if gw.kind == "dialog" and not dialog_shown:
                continue                                # a dialog closing: its buttons already gone
            if gw.kind == "other":
                kind = LayerKind.PICTURE if is_spaceship_picture(gw.texts) or _picture_sized(frame, gw) \
                    else LayerKind.REPORT
            else:
                kind = LayerKind[_LAYER_KINDS[gw.kind]]
            if gw.kind == "status" and status is None:
                status = gw
            layers.append(Layer(kind, gw.hwnd, gw._title, gw.rect, gw.covered, gw.hwnd in self._disabled))
        if dialog_shown and not any(layer.kind is LayerKind.DIALOG for layer in layers):
            layers.insert(0, Layer(LayerKind.DIALOG, 0, frame.dlg.get("title", ""), (0, 0, 0, 0)))   # a prompt
        self._disabled &= {layer.hwnd for layer in layers}
        section = frame.dlg.get("section") if dialog_shown else None
        if frame.dlg.get("section") in HOLDING_SECTIONS:
            # the host's notice while a player joins a game in progress: no button, so no dialog to answer - and it
            # goes only once the game has had no input for 20 seconds (game-internals, "Network games")
            return Screen(tuple(layers), section, holding=True)
        if not turn or any(not layer.kind.panel for layer in layers):
            return Screen(tuple(layers), section)
        # Only the map and its panels are open - no dialog, no city window - so the turn's three questions are the
        # game record's and the menu's, asked once (end_of_turn_prompt and viewing_pieces each listed the windows
        # and the menu again: ~6 commands of every look at a turn, ~70 a second for a seat waiting on the others),
        # and view mode is read off the status panel of this look
        with self._raw.snapshot():
            offered = {a.label for a in self.actions()}
            up = self.active_unit()
            g = self._raw.game()
        ours = g.current_civ == g.human_civ
        unit = up is not None and Line.SKIP_TURN in offered
        end = not unit and ours and g.active_unit < 0 and Line.SKIP_TURN not in offered
        viewing = not unit and not end and ours and g.active_unit >= 0 and Line.MOVE_PIECES in offered \
            and status is not None and any(e["text"] == Line.VIEWING_PIECES for e in status.texts)
        return Screen(tuple(layers), section, unit, end, viewing)

    def census(self) -> Census:
        """Every window of the game - the main window, its children and their controls, Windows' own boxes and
        menus - in z-order, the topmost first, each known by what it is and by what evidence, and the verdict: which
        window, if any, waits for input, and how (census.py). One look, as `screen` takes it; the menus and the
        status panel are asked about the turn when only the map and its panels stand. A window it cannot name is
        UNKNOWN, with everything it shows; a screen with one awaits UNKNOWN - nothing on it is to be pressed."""
        from dataclasses import replace
        from .turn import host_quit_wait, is_spaceship_picture
        for _ in range(3):
            before = self.client.dialog()[0]
            frame = self._frame()
            if self.client.dialog()[0] == before:
                break
        info = frame.dlg
        live = info.get("section", "-") != "-" and bool(info.get("self")) and bool(info.get("buttons")) \
            and all(b["hwnd"] != 0 for b in info["buttons"])
        phantom = live and self._phantom_dialog(frame, info)
        shown = self._dialog_shown(frame)
        section = str(info.get("section")) if shown and info.get("section", "-") != "-" else None
        games = {gw.hwnd: gw for gw in self._iter_windows(frame)}
        status = next((gw for gw in games.values() if gw.kind == "status"), None)
        seen: list[SeenWindow] = []
        for depth, w in enumerate(frame.wins):
            cls, hwnd = w["class"], w["hwnd"]
            role, evidence = WindowRole.UNKNOWN, Evidence.NONE
            lines: tuple[str, ...] = ()
            labels: tuple[str, ...] = ()
            sect: str | None = None
            gw = games.get(hwnd)
            if cls == "#32770":
                role, evidence = WindowRole.FILE_DIALOG, Evidence.WINDOWS_CLASS
            elif cls == "#32768":
                role, evidence = WindowRole.MENU, Evidence.WINDOWS_CLASS
            elif cls in ("MSControlClass", "MSScrollBarClass", "MSEditBoxClass"):
                role, evidence = WindowRole.CONTROL, Evidence.CONTROL_CLASS
            elif cls == "MSWindowClass" and not w["parent"]:
                role, evidence = WindowRole.MAIN, Evidence.TOP_LEVEL
            elif gw is not None:
                evidence = gw.evidence or Evidence.NONE
                if gw.kind in ("chat", "parley") and shown and w.get("role") in _DIALOG_ROLES:
                    role, sect = WindowRole.DIALOG, section     # a dialog with text fields of its own (CUSTOMTRIBE)
                    evidence = Evidence.GRAPHICS
                elif gw.kind in ("map", "status", "world", "city", "chat", "parley"):
                    role = WindowRole(gw.kind)
                elif gw.kind == "dialog":
                    if not shown:
                        role = WindowRole.CLOSING          # its buttons already gone (screen() passes it over)
                    elif evidence is Evidence.TEXT_FIELD:
                        role = WindowRole.PROMPT
                    else:
                        role, sect = WindowRole.DIALOG, section
                elif evidence is Evidence.TAX_SLIDERS:
                    role = WindowRole.TAX_RATE
                else:
                    labels = tuple(c.label for c in gw.controls)
                    lines = tuple(gw.lines())
                    title = gw.title
                    if host_quit_wait([gw]) is not None:
                        role, evidence = WindowRole.HOST_QUIT, Evidence.HOST_QUIT_TITLE
                    elif is_spaceship_picture(gw.texts):
                        role, evidence = WindowRole.PICTURE, Evidence.SPACESHIP_TITLE
                    elif _picture_sized(frame, gw):
                        role, evidence = WindowRole.PICTURE, Evidence.PICTURE_SIZE
                    elif shown and title in _ADVICE_TITLES and not labels:
                        role, evidence = WindowRole.ADVICE, Evidence.ADVICE_TITLE
                    elif any(c.label in (Line.CLOSE, Line.OK, Line.CANCEL, Line.EXIT) for c in gw.controls) or any(
                            c.kind is ControlKind.BUTTON and c.rect[0] < 20 and c.rect[1] < 20 and c.rect[2] <= 32
                            and c.rect[3] <= 32 for c in gw.controls):
                        role, evidence = WindowRole.REPORT, Evidence.CLOSE_CONTROL
            elif cls == "MSWindowClass" or w["parent"]:
                role, evidence = WindowRole.CONTROL, Evidence.CONTROL_CLASS
            if role is WindowRole.UNKNOWN and gw is None:
                lines = tuple(e["text"] for e in self._read_texts(hwnd))
            seen.append(SeenWindow(depth, hwnd, w["parent"], cls, gw.title if gw is not None else w["title"],
                                   w["rect"], role, evidence, sect, gw.covered if gw is not None else False,
                                   hwnd in self._disabled, False, lines, labels))
        quiet = all(x.role in (WindowRole.MAIN, WindowRole.MAP, WindowRole.STATUS, WindowRole.WORLD,
                               WindowRole.CONTROL, WindowRole.CLOSING) for x in seen)
        g = self._raw.game()
        ours = g.current_civ == g.human_civ
        up = self.active_unit() if ours else None
        offered = {a.label for a in self.actions()} if quiet and ours else set()
        heading = {e["text"] for e in status.texts} if status is not None and quiet else set()
        # the turn's questions as `screen` asks them - the Orders menu's Skip Turn for a unit up, no unit active and
        # no Skip Turn for the End of Turn prompt, Move Pieces offered for view mode - each with the status panel's
        # word beside it: "Moving Units" over the unit's box, "End of Turn", "Viewing Pieces"
        skip = Line.SKIP_TURN in offered
        moving = Line.MOVING_UNITS in heading
        prompt = quiet and ours and (Line.END_OF_TURN in heading or (g.active_unit < 0 and not skip and bool(offered)))
        viewing = quiet and ours and g.active_unit >= 0 and Line.MOVE_PIECES in offered and Line.VIEWING_PIECES in heading
        awaiting, at = verdict(tuple(seen), ours, up.index if up is not None else None, skip, moving, prompt, viewing)
        if at:
            seen = [replace(x, awaits_input=True) if x.hwnd == at else x for x in seen]
        return Census(tuple(seen), awaiting, at, ours, section, phantom,
                      up.index if up is not None and awaiting is Awaiting.UNIT else None, moving, prompt, viewing, skip)

    def clear_for(self, what: str) -> None:
        """Before an action that needs the map or the menus (`what`, for the refusal): what stands in the way and
        needs no decision is closed (`turn.clear`: reports, pictures, the city window, the chat); a question of the
        game's, or the negotiation, is not the action's to answer - PlanRejected, answer it first."""
        from .plans import PlanRejected
        from .screen import State
        state = self.turn.clear()
        end = time.time() + SAVE_PASSES
        while time.time() < end and self._saving(state):
            # the referee saving the host's game: its file box and "Game saved!" are its own to answer and go in a
            # moment - the standing's reports read under one were refused a turn at a time (pass 291: 12 of 32)
            time.sleep(0.1)
            state = self.turn.clear()
        if state in (State.DIALOG, State.PARLEY, State.FILE_DIALOG, State.REPORT):
            d = self.dialog()
            raise DecisionPending(f"the game is waiting for {d.section if d else state.value}: {what} cannot be done now "
                               "- answer it first")

    def _saving(self, state: "State") -> bool:
        """A save in progress stands: Windows' file box, or the game's "Game saved!" (SAVEOK)."""
        from .screen import State
        if state is State.FILE_DIALOG:
            return True
        if state is State.DIALOG:
            d = self.dialog()
            return d is not None and d.section == Section.SAVEOK
        return False

    def situation(self, screen: "Screen | None" = None) -> str:
        """"dialog" | "city" (the city window is open) | "window" (another window is open: advisor, tax window, a
        picture, Windows' file box ...) | "parley" | "chat" | "unit" (an own unit awaits orders) | "idle" (nothing
        to do right now). The screen's state (`screen()`) in a word - of `screen`, a look the caller has just taken
        (`screen(turn=False)`), or of a new one."""
        from .screen import State
        state = (screen or self.screen(turn=False)).state
        if state is State.WAITING:                      # only the map open: is a unit of ours waiting?
            return "unit" if self.active_unit() and self.can(Line.SKIP_TURN) else "idle"
        return _SITUATIONS[state.value]

    # --- actions -----------------------------------------------------------
    @contextmanager
    def one_menu(self) -> Iterator[None]:
        """Within it the menu bar is read once, at the first question, and shared: a look at the unit up asked it for
        the orders, the greyed ones and the situation - a MENU command each, the costliest of a turn's looks (~3.7 ms
        under load, ~2,200 a late turn). Only for a look that does nothing to the game meanwhile. Nested, the
        outermost holds; a menu command given inside (`do`) has the next question read the menu again."""
        outer = not self._menu_holding
        self._menu_holding = True
        try:
            yield
        finally:
            if outer:
                self._menu_holding, self._menu_held = False, None

    def menu(self) -> list[MenuItem]:
        """The menu bar (`Civ2Client.menu`) - the one read held inside `one_menu`."""
        if not self._menu_holding:
            return self.client.menu()
        if self._menu_held is None:
            self._menu_held = self.client.menu()
        return self._menu_held

    def actions(self) -> list[Action]:
        out, top = [], ""
        for m in self.menu():
            text = m["text"].replace("&", "")
            if m["depth"] == 0:
                top = text
                continue
            if top in HIDDEN_MENUS or not m["enabled"] or not text.strip():
                continue
            label, _, shortcut = text.partition("|")
            out.append(Action(top, label.strip(), shortcut.strip(), m["id"], m["checked"]))
        return out

    def can(self, label: str) -> bool:
        return any(a.label == label for a in self.actions())

    @action(ActionKind.MENU)
    def do(self, label: str) -> None:
        """Picks a menu item by label, e.g. do("Fortify"). Error if the item does not exist or is greyed out;
        ModalWindowOpen, and nothing picked, while a window the game waits on stands (`Screen.allows(Gesture.MENU)`):
        the game would take the command inside that window's loop - b728's second tax window over the first;
        DecisionPending while a notice that goes by itself holds the game (`Screen.holding`)."""
        from .screen import Gesture, LayerKind
        screen = self.screen(turn=False)
        if screen.holding:
            # the host's notice while a player joins (no window the game waits on: `modal` may be empty) - it goes by
            # itself once nothing is pressed for 20 seconds; b051 s1 t302, an IndexError while seat 2 was revived
            raise DecisionPending(f"the game holds a notice that goes by itself ({screen.dialog}): {label!r} from "
                                  "the menu is not given now - wait until it is gone")
        if not screen.allows(Gesture.MENU) and screen.modal[0].kind is LayerKind.FILE_DIALOG \
                and self._wait_file_dialog(screen.modal[0].hwnd):
            screen = self.screen(turn=False)
        if not screen.allows(Gesture.MENU):
            w = screen.modal[0]
            raise ModalWindowOpen(f"the game is waiting on {w.kind.value} ({screen.dialog or w.title}): {label!r} "
                                  "from the menu is not given now - answer or close it first", w)
        for a in self.actions():
            if a.label == label:
                self._menu_held = None               # the command changes what the menu offers: read it again
                self.client.command(a.id)
                return
        raise Civ2Error(f"action {label!r} is not offered by the GUI right now")

    @action(ActionKind.MOVE_KEY)
    def move(self, direction: str) -> None:
        self.client.key(DIRECTIONS[direction.upper()])

    def end_of_turn_prompt(self) -> bool:
        """It is our turn, all units have moved and the game is waiting for Enter ("End of Turn")."""
        g = self._raw.game()
        return (g.current_civ == g.human_civ and g.active_unit < 0 and self.dialog() is None
                and self.window("city") is None and not self.can(Line.SKIP_TURN))   # (the window, not its city)

    def viewing_pieces(self) -> bool:
        """The map is in viewing mode ("Viewing Pieces" in the status panel) during our turn without the turn being
        over: units with moves left do not get their turn until the player picks View → Move Pieces. One ends up here
        by clicking a tile and then cancelling, or by picking a unit that cannot be activated."""
        g = self._raw.game()
        if g.current_civ != g.human_civ or g.active_unit < 0 or not self.can(Line.MOVE_PIECES):
            return False
        status = self.window("status")
        return status is not None and any(e["text"] == Line.VIEWING_PIECES for e in status.texts)

    def status_shows(self, word: Line) -> bool | None:
        """Whether the status panel shows `word` as one of its lines ("End of Turn", "Viewing Pieces", "Moving
        Units"); None without a status panel to read."""
        status = self.window("status")
        return None if status is None else any(e["text"] == word for e in status.texts)

    @action(ActionKind.END_TURN)
    def end_turn(self) -> None:
        """Ends our move as a player does: End Player Turn where the menu offers it (a unit up: the End of Turn prompt
        follows), else Enter at the End of Turn prompt - Enter only where the status panel shows that prompt, "End of
        Turn (Press ENTER)" (with no status panel to read, as ever): on a map without it Enter opens the city under
        the cursor (a simultaneous game's host pressed it for ten hours, the city opening and closing by turns). With
        "Viewing Pieces" and no prompt, View → Move Pieces first, as a player does: the prompt or a unit comes back,
        and the move is ended then. Where nothing comes back - our end has taken and the game waits on the others,
        or the game shows neither - nothing else is pressed, and the turn counts as handed over for
        `turn.ENDED_RECHECK` seconds (`TurnKeeper.handed_over`). Ended END_TRIES_WARN times in one turn, a
        warning (`TurnKeeper.count_press`)."""
        self.turn.handing_over()
        try:
            if self.can(Line.END_PLAYER_TURN):
                self._press_end(lambda: self.do(Line.END_PLAYER_TURN))
            elif self.status_shows(Line.END_OF_TURN) is not False:
                self._press_end(lambda: self.client.key(VK_RETURN))       # "End of Turn (Press ENTER)"
            elif self.status_shows(Line.VIEWING_PIECES) and self.can(Line.MOVE_PIECES):
                self.do(Line.MOVE_PIECES)
                end = time.time() + MOVE_PIECES_WAIT
                while time.time() < end and not self.status_shows(Line.END_OF_TURN) \
                        and self._raw.game().active_unit < 0:
                    time.sleep(0.1)
                if self.can(Line.END_PLAYER_TURN):
                    self._press_end(lambda: self.do(Line.END_PLAYER_TURN))
                elif self.status_shows(Line.END_OF_TURN):
                    self._press_end(lambda: self.client.key(VK_RETURN))
                else:
                    _log.debug(ApiTopic.TURN, "Move Pieces brought no End of Turn prompt back: the turn stands handed "
                               "over, nothing pressed")
            else:
                _log.warning(ApiTopic.TURN, f"no End of Turn prompt, no End Player Turn and no view mode to leave "
                             f"({self._status_lines()}): nothing pressed - Enter would open the city under the cursor")
        except BaseException:
            self.turn.handing_over(made=False)
            raise

    def _press_end(self, press: Callable[[], None]) -> None:
        """One End press (End Player Turn, or Enter at the prompt), counted; the END_TRIES_WARN-th in the turn said as
        a warning with what the status panel shows, and every tenth time that many after it (a network game's prompt
        can stand while the others move, and is pressed every `turn.REPRESS_AFTER` seconds). Once the game has said
        "Waiting on Humans to Move" this turn the presses are not counted (`TurnKeeper.waiting_on_humans`)."""
        from .turn import END_TRIES_WARN
        n = self.turn.count_press()
        if n > 0 and (n == END_TRIES_WARN or n % (10 * END_TRIES_WARN) == 0):
            _log.warning(ApiTopic.TURN, f"the turn ended {n} times without moving on ({self._status_lines()})",
                         presses=n)
        press()

    def _status_lines(self) -> str:
        status = self.window("status")
        return "no status panel" if status is None else \
            "the status panel: " + ", ".join(e["text"] for e in status.texts[4:])

    # --- dialogs -----------------------------------------------------------
    def _blank_rows_back(self, info: DialogInfo, wins: "list[WindowInfo]") -> None:
        """The rows with no word taken back among the options where each is a round button of its own: a tribe named
        blank is a row a player sees and can pick (its button, no word beside it) - "Pick A Player", "Select Human
        Player". Padding rows have no button, and stay out."""
        blank = info.get("blank_rows") or []
        if not blank or info.get("flags", 0) & DLG_HAS_LISTBOX:
            return
        if len(self._option_windows(info, wins)) != len(info["items"]) + len(blank):
            return
        rows = list(info["items"])
        for place, item in blank:
            rows.insert(place, item)
        info["items"] = rows
        info["blank_rows"] = []

    def _option_windows(self, info: DialogInfo, wins: "list[WindowInfo] | None" = None) -> list[int]:
        """The options' controls in the same order as the options (column-wise, from the top)."""
        wins = self.client.windows() if wins is None else wins
        buttons = {b["hwnd"] for b in info["buttons"]}
        # the dialog is the window its buttons stand in - not simply the first child window: a city window left open
        # behind a question is one too, and its thirteen buttons were taken for the question's two options
        parent = next((w["parent"] for w in wins if w["hwnd"] in buttons), None)
        dlg = next((w for w in wins if w["hwnd"] == parent), None) if parent else \
            next((w for w in wins if w["class"] == "MSWindowClass" and w["parent"]), None)
        if not dlg:
            return []
        ctl = [w for w in wins if w["parent"] == dlg["hwnd"] and w["class"] == "MSControlClass" and w["hwnd"] not in buttons]
        return [w["hwnd"] for w in sorted(ctl, key=lambda w: (w["rect"][0], w["rect"][1]))]

    @staticmethod
    def _find_option(d: Dialog, text: str) -> int:
        """Exact match, otherwise the option starting with the text ("Library" → "Library |(12 Turns ...")."""
        if text in d.options:
            return d.options.index(text)
        hits = [i for i, o in enumerate(d.options) if o.startswith(text)]
        if len(hits) != 1:
            raise Civ2Error(f"option {text!r} is not (unambiguously) in {d.section!r}: {d.options}")
        return hits[0]

    def _drawn_option(self, info: DialogInfo, text: str) -> "tuple[int, int, int] | None":
        """Where a row of a list the dialog draws itself stands: (the dialog's window, x, y), or None."""
        buttons = {b["hwnd"] for b in info["buttons"] if b["hwnd"]}
        owner = next((w["parent"] for w in self.client.windows() if w["hwnd"] in buttons), None)
        if owner is None:
            return None
        row = next((e for e in self.client.screen_text(owner) if e["text"] == text), None)
        return (owner, row["x"] + 4, row["y"] + row["h"] // 2) if row is not None else None

    def _select_in_listbox(self, pos: int) -> None:
        """Lists (research, production ...) are driven with keys as in the GUI; the selection is read back."""
        for attempt in range(3):
            self.client.key(0x24)                      # Home
            for _ in range(pos):
                self.client.key(0x28)                  # Down (the keys queue up in order; the selection is read back)
                if attempt:
                    time.sleep(0.03)                   # a retry goes slowly, as a hand would
            end = time.time() + 0.6
            while True:
                # the dialog's own record alone: which row is selected (as `dialog` reads it) needs no window list
                # and no button's text (four commands a look where one does)
                info = self.client.dialog_info()
                if info["section"] != "-" and info.get("self"):
                    rows = [i["index"] for i in info["items"]]
                    if info["selected"] in rows and rows.index(info["selected"]) == pos:
                        return
                if time.time() >= end:
                    break
                time.sleep(0.03)
        raise Civ2Error(f"could not select row {pos} in the list")

    def _dialog_fields(self, info: DialogInfo) -> list[int]:
        """The dialog's text fields, from the top down: the edit boxes in the window its buttons belong to."""
        buttons = [b["hwnd"] for b in info["buttons"] if b["hwnd"]]
        wins = self.client.windows()
        owner = next((w["parent"] for w in wins if buttons and w["hwnd"] == buttons[0]), None)
        return [w["hwnd"] for w in sorted((w for w in wins if w["parent"] == owner and "Edit" in w["class"]),
                                          key=lambda w: (w["rect"][1], w["rect"][0]))]

    @action(ActionKind.ANSWER)
    def answer(self, option: "int | str | Answer | None" = None, button: str | None = None, text: str | None = None,
               checkboxes: dict[str, bool] | None = None, fields: "Sequence[str | None] | None" = None) -> None:
        """Answers the active dialog: pick an option if given (index or text, or an `Answer` a question minted -
        `p.answer(q.confirm)` - which must be this dialog's), set checkboxes if given ({label: True/False}), type
        text if given - or, for a dialog with several text fields ("Map X Size:", "Map Y Size:"), `fields` into
        them from the top down (None leaves a field as it is) - and press the button. A report or another window
        lying over the dialog is closed first (`_clear_over_dialog`)."""
        d = self.dialog()
        if d is None:
            raise StaleDialog("no dialog to answer")
        if isinstance(option, Answer):
            if option.topic != d.section:
                raise StaleDialog(f"the answer belongs to {option.topic}; the dialog shown is {d.section}")
            button = button or option.button
            option = option.option
        d = self._clear_over_dialog(d)
        info = d._info
        if option is not None:
            idx: int | None
            idx = option if isinstance(option, int) else self._find_option(d, option)
            if not 0 <= idx < len(d.options):
                # the dialog read now is not the one the index was meant for: the game has moved on meanwhile
                raise StaleDialog(f"option {idx} does not exist in {d.section!r} now ({len(d.options)} options)")
            if info["flags"] & DLG_HAS_LISTBOX:
                self._select_in_listbox(idx)
                idx = None
        if option is not None and idx is not None:
            wins = self._option_windows(info)
            end = time.time() + 1.5
            while len(wins) != len(d.options) and time.time() < end:
                # a dialog on its way in has its text before its radio buttons (the game start's "Player 2:" list)
                time.sleep(0.1)
                again = self.dialog()
                if again is None or (again.section, again.title, again.options) != (d.section, d.title, d.options):
                    raise StaleDialog(f"{d.section!r} changed while its options were looked for")
                d, info = again, again._info
                wins = self._option_windows(info)
            spot = self._drawn_option(info, d.options[idx]) if not wins else None
            if spot is not None:                  # a list the dialog draws itself ("Select unit to offer Madrid"):
                self.client.click(*spot)          # the row is clicked where its words stand
            elif len(wins) != len(d.options):
                raise StaleDialog(f"cannot point out options in {d.section!r} ({len(wins)} controls, {len(d.options)} options)")
            else:
                self._choose(wins, idx, d)
        for label, want in (checkboxes or {}).items():
            box = next((c for c in info["checkboxes"] if c["text"] == label), None)
            if box is None:
                raise Civ2Error(f"checkbox {label!r} does not exist in {d.section!r}")
            if box["checked"] != want:
                hwnd = box["hwnd"]
                self.client.click(hwnd)
                self._settle(lambda: self.client.checked(hwnd) == want)
        if text is not None:
            if d.edit is not None:                # replace the suggested contents
                self.client.click(info["edit_hwnd"])
                self.client.key(0x23)              # End
                self.client.text("\b" * (len(d.edit) + 2))
            self.client.text(text)
            if d.edit is not None:
                # the field cleared and typed anew holds the text alone once every key has come: on a loaded machine
                # they arrive a few at a time, and an OK pressed after a fixed look (0.6 s) can come before the last
                # of them (load study: a rename "still not named 'Cordoba'" at a load of 45) - waited on for as long
                # as the field still changes
                self._typed(info["edit_hwnd"], text)
        if fields is not None:
            boxes = self._dialog_fields(info)
            if len(boxes) != len(fields):
                raise Civ2Error(f"{d.section!r} has {len(boxes)} text fields, not {len(fields)}")
            for hwnd, value in zip(boxes, fields):
                if value is None:
                    continue
                self.client.click(hwnd)
                self.client.key(0x23)              # End
                self.client.text("\b" * (len(self.client.window_text(hwnd)) + 2), into=hwnd)
                self.client.text(value, into=hwnd)
                self._settle(lambda: self.client.window_text(hwnd) == value)
        if button is None:                         # the dialog's first button: OK, or whatever it is called here ("Join Game")
            button = info["buttons"][0]["text"] if info["buttons"] else "OK"
        btn = next((b for b in info["buttons"] if b["text"] == button), None)
        if btn is None:
            raise Civ2Error(f"button {button!r} does not exist in {d.section!r}: {d.buttons}")
        if not btn["hwnd"]:                        # a control the dialog no longer owns: it is closing
            raise StaleDialog(f"the button {button!r} in {d.section!r} has no window: the dialog is on its way out")
        seq = self.client.dialog()[0]
        self.client.click(btn["hwnd"])
        clicked = time.time()
        end, looked = clicked + 10, False
        if d.section == "-":                       # text dialog: wait until the text field is gone
            while time.time() < end and any(w["hwnd"] == info["edit_hwnd"] for w in self.client.windows()):
                time.sleep(0.03)
            return
        while time.time() < end:                   # done when the dialog is gone or replaced
            now = self.client.dialog_info()
            if self.client.dialog()[0] != seq or now.get("self") != info.get("self") or now["section"] != d.section:
                return
            if not looked and time.time() - clicked > OVER_AFTER_CLICK:
                # a window that opened over the dialog after it was read (a menu command already in the question's
                # loop: the advisor's page that gave the question back before its report came) holds the click in
                # the game's queue: closed, the click lands
                looked = True
                over = self.screen(turn=False).over_dialog(keep_city=d.section == Section.CITYMODAL1)
                if over:
                    self._close_over(d, over, "after the answer")
            time.sleep(0.02)
        _log.warning(ApiTopic.GUI, f"{d.section}: the dialog still stands 10 s after {button!r} was pressed",
                     dialog=d.section, button=button)

    def _clear_over_dialog(self, d: Dialog) -> Dialog:
        """Before an answer: what lies over the dialog and needs no decision is closed, the topmost first, as a
        player would (`Screen.over_dialog`) - a report the game opened inside the question's own loop (a menu command
        given as the question came up: b777's Wonders of the World over a caravan's question, answered every 10 s
        for 20 minutes while the clicks waited in the queue). The city window stays for the question that is about
        it (CITYMODAL1). The window list the dialog was read from tells whether anything may lie over it, so a
        dialog on top costs no request more. Returns the dialog read again; StaleDialog if it changed meanwhile."""
        if not _lies_over(d._wins, [b["hwnd"] for b in d._info.get("buttons", []) if b["hwnd"]]):
            return d
        over = self.screen(turn=False).over_dialog(keep_city=d.section == Section.CITYMODAL1)
        if not over:
            return d
        self._close_over(d, over, "before the answer")
        again = self.dialog()
        if again is None or (again.section, again.title, again.options) != (d.section, d.title, d.options):
            raise StaleDialog(f"{d.section!r} changed while the windows over it were closed")
        return again

    def _close_over(self, d: Dialog, over: "Sequence[Layer]", when: str) -> None:
        """Closes the windows lying over the dialog `d`, the topmost first, each logged (OVER_DIALOG)."""
        from .screen import LayerKind
        for layer in over:
            texts = self._read_texts(layer.hwnd) if not layer.title and layer.hwnd else []
            title = layer.title or (texts[0]["text"] if texts else "")     # the heading the game draws in it
            closed = True
            if layer.kind is LayerKind.CITY:
                self.turn.close_city()
            elif layer.kind is LayerKind.CHAT:
                self.chat.close()
            elif layer.kind is LayerKind.FILE_DIALOG and layer.hwnd and self._wait_file_dialog(layer.hwnd):
                # the referee's save over the dialog: waited for once, as a menu command does (b1218 t205, EMISSARY)
                _log.info(ApiTopic.OVER_DIALOG, f"{layer.kind.value} {title!r} over {d.section}: gone {when}",
                          window=layer.kind.value, title=title, dialog=d.section, closed=True)
                continue
            else:                                   # (a file box within its grace is the referee's: left standing)
                closed = self.turn.close_window()
            _log.warning(ApiTopic.OVER_DIALOG, f"{layer.kind.value} {title!r} over {d.section}: "
                         f"{'closed ' + when if closed else 'not closed'}", window=layer.kind.value,
                         title=title, dialog=d.section, closed=closed)

    # --- save and load ---------------------------------------------------------
    def _fill_file_dialog(self, filename: str, timeout: float = 10) -> None:
        """The Windows file dialog (Select Game To Load / Save Game As): type the filename and press the default button.
        If the file already exists Windows asks whether to overwrite it – answer yes.

        A bare name is taken to mean the game's own directory. The dialog opens in whatever folder it was last used
        in, and the game's working directory follows it there, so a name on its own would mean a different file
        after every load; spelling it out from the game directory keeps it the file the caller asked for."""
        if not re.match(r"^([A-Za-z]:|\\\\)", filename):
            filename = f"{self.client.game_dir()}\\{filename}"
        end = time.time() + timeout
        while time.time() < end:
            wins = self.client.windows()
            parent = {w["hwnd"]: w["parent"] for w in wins}

            def inside(hwnd: int, box_hwnd: int) -> bool:
                for _ in range(4):
                    hwnd = parent.get(hwnd, 0)
                    if hwnd == box_hwnd:
                        return True
                return False
            # the file dialog: a dialog box with a Cancel button and a text field of its own (Edit in ComboBox in
            # ComboBoxEx32 in the box) - not any box and any field the game has up at the moment
            box = edit = None
            for b in (w for w in wins if w["class"] == "#32770"):
                field = next((w for w in wins if w["class"] == "Edit" and inside(w["hwnd"], b["hwnd"])), None)
                if field is not None and any(w["class"] == "Button" and w["parent"] == b["hwnd"]
                                             and w["title"].replace("&", "") == "Cancel" for w in wins):
                    box, edit = b, field
                    break
            if box is not None and edit is not None:
                break
            time.sleep(0.05)
        else:
            raise Civ2Error("timed out waiting for the file dialog")
        button = next(w for w in wins if w["class"] == "Button" and w["parent"] == box["hwnd"] and w["title"] != "Cancel")
        for attempt in range(3):                       # the field must hold the name before the button is worth pressing
            if not self._click_if_there(edit["hwnd"]):
                raise Civ2Error("the file dialog closed before the name was typed")
            time.sleep(0.15)                           # nothing in the GUI says a field has the keyboard
            if not self.client.has_focus(edit["hwnd"]) and self.client.version() >= (1, 2):
                continue                               # the click did not give the field the keyboard: again
            self.client.key(0x23)                      # End
            self.client.text("\b" * (len(self.client.window_text(edit["hwnd"])) + 2), into=edit["hwnd"])
            self.client.text(filename, into=edit["hwnd"])
            if self._typed(edit["hwnd"], filename):
                break
        else:
            raise Civ2Error(f"the file dialog kept {self.client.window_text(edit['hwnd'])!r} instead of {filename!r}")
        if not self._click_if_there(button["hwnd"]):
            raise Civ2Error(f"the file dialog closed before {button['title']!r} was pressed")
        end = time.time() + 10                         # the dialog stands while the game writes a large save
        while time.time() < end:                       # "... already exists. Do you want to replace it?"
            wins = self.client.windows()
            # the message boxes the press brought up: not the file dialog itself, which lingers while it closes
            boxes = [w for w in wins if w["class"] == "#32770" and w["hwnd"] != box["hwnd"]]
            dialog_up = any(w["hwnd"] == box["hwnd"] for w in wins)
            in_box = {b["hwnd"] for b in boxes}
            yes = next((w for w in wins if w["class"] == "Button" and w["title"].replace("&", "") == "Yes"
                        and w["parent"] in in_box), None)
            if yes is not None:
                self._click_if_there(yes["hwnd"])
                return
            ok = next((w for w in wins if w["class"] == "Button" and w["title"] == "OK" and w["parent"] in in_box), None)
            if not dialog_up and ok is None:
                return                                 # the file dialog is gone and nothing asks about it
            if self.client.dialog()[2] == "SAVEOK":
                return                                 # "Game saved!": whatever still stands, the file is written
            if ok is not None:                         # Windows reports an error, e.g. "File does not exist"
                message = " ".join(w["title"] for w in wins if w["class"] == "Static" and w["parent"] == ok["parent"]).strip()
                self.client.click(ok["hwnd"])
                time.sleep(0.3)
                cancel = next((w for w in self.client.windows() if w["class"] == "Button" and w["title"] == "Cancel"), None)
                if cancel is not None:
                    self.client.click(cancel["hwnd"])
                raise Civ2Error(f"file dialog: {message or 'unknown error'} ({filename})")
            time.sleep(0.05)
        # The dialog is still up: the button press did not take. Say so rather than leave it standing for the next
        # caller to trip over - the game is modal behind it and nothing else will work until it is gone.
        standing = [f"{w['class']} {w['title']!r}" for w in self.client.windows() if w["class"] in ("#32770", "Button")]
        raise Civ2Error(f"the file dialog did not close after {filename!r} was entered "
                        f"(dialog {self.client.dialog()[2]}; standing: {', '.join(standing[:8])})")

    def _click_if_there(self, hwnd: int) -> bool:
        """Clicks a window's button; False when the window went away in between (a dialog closing as it was listed:
        its buttons are there in one call and gone by the next). Any other refusal is an error."""
        try:
            self.client.click(hwnd)
            return True
        except Civ2Error:
            if any(w["hwnd"] == hwnd for w in self.client.windows()):
                raise
            return False

    def _file_dialog_up(self) -> bool:
        return self._file_dialog_hwnd() is not None

    def _wait_file_dialog(self, hwnd: int) -> bool:
        """Waits, once for each file dialog and at most SAVE_DIALOG_WAIT seconds, for the file dialog `hwnd` to go -
        a one-seat game's referee saves on the player's own turn on the same instance, and a player who sees the game
        saving waits for it before the next order (b1217 s1 had an order refused under the save at t68, t270 and t335).
        Whether it went."""
        if hwnd in self._file_dialogs_waited:
            return False
        self._file_dialogs_waited.add(hwnd)
        end = time.time() + SAVE_DIALOG_WAIT
        while time.time() < end:
            if self._file_dialog_hwnd() != hwnd:
                return True
            time.sleep(0.2)
        return False

    def _file_dialog_hwnd(self) -> int | None:
        return next((w["hwnd"] for w in self.client.windows() if w["class"] == "#32770"), None)

    def _open_file_dialog(self, label: str, timeout: float = 20) -> None:
        """Presses a menu item that opens the Windows file dialog, and sees that it opened.

        A command posted while the game is working through its own sequence - the moment after a game is loaded is
        the usual one - is dropped without a sound. A player who saw nothing happen presses again, and that is what
        this does; never while a dialog is up, so the second press cannot queue behind a modal loop and open the
        file dialog twice."""
        end = time.time() + timeout
        while time.time() < end:
            if self.dialog() is None and not self._file_dialog_up():
                self.do(label)
            waited = time.time() + 4
            while time.time() < min(waited, end):
                if self._file_dialog_up():
                    return
                time.sleep(0.05)
        raise Civ2Error(f"{label!r} did not bring up the file dialog"
                        + (f" (the game is waiting for {d.section})" if (d := self.dialog()) else ""))

    def _cancel_file_dialog(self, timeout: float = 5) -> bool:
        """Presses Cancel in a Windows file dialog if one is standing. True when one was."""
        end = time.time() + timeout
        while time.time() < end:
            wins = self.client.windows()
            cancel = next((w for w in wins if w["class"] == "Button" and w["title"].replace("&", "") == "Cancel"
                           and any(b["class"] == "#32770" and b["hwnd"] == w["parent"] for b in wins)), None)
            if cancel is not None:
                return self._click_if_there(cancel["hwnd"])   # a dialog already closing is not one left standing
            time.sleep(0.1)
        return False

    @action(ActionKind.SAVE)
    def save_game(self, filename: str, timeout: float = 15) -> None:
        """Game → Save Game. The file ends up in the game directory (an existing file is overwritten).

        "Game saved!" is also seen by a bot playing the same instance, which may answer it first: a SAVEOK seen and
        gone, or the game having moved on to a later dialog and back to none, counts as saved."""
        if self.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        try:
            self._save(filename, timeout)
        except Civ2Error:
            # A file dialog left standing is modal: the game does nothing else until it is gone, and nobody else
            # sees it for what it is (a bot answered the same notice for minutes behind one). Whoever opened it
            # closes it, the second one of a press that was taken twice as well.
            while self._cancel_file_dialog(timeout=1):
                time.sleep(0.3)
            raise
        if self._cancel_file_dialog(timeout=0.8):     # a second dialog of the same press, opened after the save
            time.sleep(0.3)

    def _save(self, filename: str, timeout: float) -> None:
        self._open_file_dialog(Line.SAVE_GAME)
        before = self.client.dialog()[0]
        self._fill_file_dialog(filename)
        end = time.time() + timeout
        while time.time() < end:
            seq, _, section = self.client.dialog()
            if section == Section.SAVEOK:
                try:
                    self.answer(button=Line.OK)
                except StaleDialog:
                    pass                           # answered by the bot at the same time: saved all the same
                return
            # SAVEOK shown and closed again by someone else: the count goes up by three (measured: 6 → 8 with SAVEOK
            # up, 9 once it is gone; the file dialog itself is not counted)
            if section == "-" and seq >= before + 3:
                return
            time.sleep(0.03)
        raise Civ2Error("timed out waiting for dialog 'SAVEOK'")

    @action(ActionKind.LOAD)
    def load_game(self, filename: str, timeout: float = 60, password: str | None = None) -> None:
        """Loads a saved single-player game: from the main menu ("Load a Game") or mid-game (Game → Load Game).

        A save whose seat is held by a password is asked for it where the game does not already know the player."""
        d = self.dialog()
        if d is not None and d.section == Section.MAINMENU:
            self.answer(option=Line.LOAD_A_GAME)
        elif d is None:
            self._open_file_dialog(Line.LOAD_GAME)
        else:
            raise DecisionPending(f"the game is waiting for a decision ({d.section}); answer it first")
        self._fill_file_dialog(filename)
        d = self._wait_any({"LOADOK", PASSWORD_ASKED}, timeout)   # "Difficulty Level: Prince ...", or the seat's password
        if d.section != Section.LOADOK:
            if password is None:
                self.answer(button=Line.CANCEL)
                raise Civ2Error(f"{filename} is held by a password: give one to load_game()")
            self.give_password(password)
            self._wait_dialog(Section.LOADOK, timeout)
        self.answer(button=Line.OK)

    # --- the game's own settings -------------------------------------------
    def options(self, which: str) -> "dict[str, bool]":
        """A settings dialog as it stands: `{label: ticked}`.

        `which` is the menu item - "Game Options", "Graphic Options", "City Report Options", "Multiplayer Options".
        The last one carries rule changes a game can be played under (double production, double movement); the
        others are the conveniences. Reading leaves them as they are."""
        d = self._open_options(which)
        shown = dict(d.checkboxes)
        self.answer(button=Line.CANCEL)
        self.wait_dialog_gone(d.section)
        return shown

    @action(ActionKind.SET_OPTIONS)
    def set_options(self, which: str, changes: "dict[str, bool]") -> "dict[str, bool]":
        """Ticks and unticks by label and presses OK; returns the dialog as it then stands.

        A label the dialog does not carry is refused rather than quietly ignored - the settings differ between
        the game's own versions, and a bot that thinks it turned something off should hear that it did not."""
        d = self._open_options(which)
        have = dict(d.checkboxes)
        unknown = [k for k in changes if k not in have]
        if unknown:
            self.answer(button=Line.CANCEL)
            raise Civ2Error(f"{which} has no such setting: {unknown} (it has {sorted(have)})")
        self.answer(checkboxes=changes, button=Line.OK)
        self.wait_dialog_gone(d.section)
        return self.options(which)

    def _open_options(self, which: str) -> Dialog:
        if self.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        if not self.can(which):
            raise Civ2Error(f"{which!r} is not offered by the GUI right now")
        self.do(which)
        end = time.time() + 5
        while time.time() < end:
            d = self.dialog()
            if d is not None and d.checkboxes:
                return d
            time.sleep(0.05)
        raise Civ2Error(f"timed out waiting for {which!r}")

    # --- passwords ---------------------------------------------------------
    @action(ActionKind.PASSWORD)
    def set_password(self, password: str) -> None:
        """Game → Set Password: the word the seat is held by, and the game's warning about forgetting it.

        The game shows what is typed - the field is its own and masks nothing - so a password here is as secret as
        the screen is. A forgotten one makes every save of that game unplayable, which is what the warning says."""
        if self.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        self.do(Line.SET_PASSWORD)
        self._wait_dialog(PASSWORD_ASKED, 5)
        self.answer(text=password)
        self._wait_dialog(PASSWORD_WARNING, 5)           # "Do NOT forget your password!"
        self.answer(button=Line.OK)
        self.wait_dialog_gone(PASSWORD_WARNING)

    @action(ActionKind.PASSWORD)
    def give_password(self, password: str) -> None:
        """Answers a password the game is asking for. A word it does not accept comes back as `PASSWORD_REJECTED`."""
        d = self.dialog()
        if d is None or d.edit is None or Phrase.PASSWORD not in d.title:
            raise Civ2Error("the game is not asking for a password")
        self.answer(text=password)
        rejected = self._settle(lambda: (nxt := self.dialog()) is not None and nxt.section == PASSWORD_REJECTED, 2.0)
        if rejected:
            self.answer(button=Line.OK)
            raise Civ2Error("the password was rejected")

    def _wait_any(self, sections: "set[str]", timeout: float) -> Dialog:
        end = time.time() + timeout
        while time.time() < end:
            d = self.dialog()
            if d is not None and d.section in sections:
                return d
            time.sleep(0.05)
        raise Civ2Error(f"timed out waiting for one of {sorted(sections)}")

    # --- waiting -----------------------------------------------------------
    def wait(self, timeout: float = 120, poll: float = 0.1) -> str:
        """Waits until something needs the player's attention; returns situation()."""
        end = time.time() + timeout
        while time.time() < end:
            s = self.situation()
            if s != "idle":
                return s
            time.sleep(poll)
        return "idle"
