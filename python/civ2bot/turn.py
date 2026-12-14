"""The turn: what the game is waiting for right now, and handing over the turn."""
from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from enum import Enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from .logs import ActionKind, action
from .client import Civ2Error, WindowDisabled
from .decisions import is_waiting_dialog
from .screen import ControlKind, State
from .plans import PlanRejected
from .space import spaceship_title
from .words import Line, Section
from .world import UnitOrders

if TYPE_CHECKING:
    from .decisions import Decision
    from .diplomacy import Parley
    from .player import CityScreen
    from .units import ActiveUnit
    from .player import GameWindow, Player




def host_quit_wait(windows: "Sequence[GameWindow]") -> str | None:
    """The game's "Host Quit Sequence" box ("Please wait until the current players finish their moves."): "host" when
    the host is closing the game - it does so when a spaceship has arrived, and waits there for seats that have
    already gone back to the main menu, with nothing left to press - "client" when a client is told the host is moving
    to another machine and is to wait. None when no such box is shown. A bot server that names window roles reports
    the box as a dialog - it draws through a dialog's graphics object, with no button (b001: the host and three
    clients stood in it two hours after a spaceship's arrival, the box never recognised)."""
    box = next((w for w in windows if w.kind in ("other", "dialog") and w.title == Line.HOST_QUIT_SEQUENCE), None)
    if box is None:
        return None
    return "client" if any("transferring" in line for line in box.lines()) else "host"


def is_spaceship_picture(texts: Sequence[Mapping[str, object]]) -> bool:
    """The spaceship picture (a launch, or a spaceship's report): "S.S.S. Philip II (Spanish)", "R.S.S. Caesar
    (Roman)" over the ship. Its OK button is drawn into the picture, not a control."""
    return any(spaceship_title(str(t.get("text", ""))) is not None for t in texts[:2])


#: Called on every round of `TurnKeeper.wait` during another power's turn - civ2bot.run re-arms its watchdog with it,
#: so that a long wait for the others is not taken for a bot held up (a watchdog dump then means one really is).
WAITING_ON_OTHERS: "Callable[[], None] | None" = None


class Attention(Enum):
    """What requires the player's attention, in the order it must be handled."""
    DECISION = "decision"          # the game asks something           → Player.decisions
    CITY_SCREEN = "city screen"    # the city window is open           → Player.cities / production, then close_city()
    PARLEY = "parley"              # negotiation with a human player in progress → Player.diplomacy.parley()
    CHAT = "chat"                  # the chat window is open (someone wrote)  → Player.chat.read(), close()
    WINDOW = "window"              # an advisor or similar is open     → Player.windows(), close it
    UNIT = "unit"                  # a unit is waiting for orders      → Player.units
    VIEWING = "viewing"            # the map stays in view mode though units wait, after attention() tried resume_moving()
    END_OF_TURN = "end of turn"    # all units have moved              → end_turn()
    WAITING = "waiting"            # someone else's turn, or the game is working
    GAME_OVER = "game over"        # the game has run its course    → Lobby.closing_score(), then stop playing


# --- situations: where the bot stands, as one object with its payload ------------------------------------------------
# The closed set a bot's loop matches on (the situations-and-answers contract). `Attention` is the tag; a Situation
# carries what the bot needs to act on it - the unit up, the decision asked, the city window, the negotiation.
@dataclass(frozen=True)
class Situation:
    attention: Attention


@dataclass(frozen=True)
class Waiting(Situation):
    """Another power moves, or the game works: nothing to do but watch (and `TurnKeeper.clear` what stands)."""


@dataclass(frozen=True)
class UnitUp(Situation):
    """A unit of ours awaits orders: `unit.plan()` ... `Commander.commit`."""
    unit: "ActiveUnit"


@dataclass(frozen=True)
class EndOfTurn(Situation):
    """Every unit has moved: `TurnKeeper.end_turn`, or a unit activated for more."""


@dataclass(frozen=True)
class Asked(Situation):
    """The game asks something: `decision.question` is the typed question, with its answers (`Player.answer`)."""
    decision: "Decision"


@dataclass(frozen=True)
class Told(Situation):
    """The game tells something: `decision.event` is the typed message; acknowledged by `Chancellor.decide`."""
    decision: "Decision"


@dataclass(frozen=True)
class InCity(Situation):
    """The city window stands: the city's business (`Player.cities`, `production`), then `TurnKeeper.close_city`."""
    city: "CityScreen | None"


@dataclass(frozen=True)
class Negotiating(Situation):
    """The negotiation window with a human player: `ForeignOffice.parley_press` and the rest; `talk` is the window
    as read now (None for a moment while it opens)."""
    talk: "Parley | None"


@dataclass(frozen=True)
class ChatOpen(Situation):
    """The chat window is open (someone wrote): `Player.chat`."""


@dataclass(frozen=True)
class WindowUp(Situation):
    """An advisor's report or another window stands: `TurnKeeper.close_window`."""


@dataclass(frozen=True)
class Viewing(Situation):
    """The map stays in viewing mode though units wait: `TurnKeeper.resume_moving`."""


@dataclass(frozen=True)
class GameOver(Situation):
    """The game has run its course: the closing screens are up, or the main menu after them (`Lobby.closing_score`)."""


@dataclass(frozen=True)
class SeatLost(Situation):
    """A network seat without its host: the game dropped to the main menu and goes on without it, its people under
    the AI, until the referee joins it again (`Lobby.rejoin`). Nothing for the bot to do but wait - the referee walks
    the same menus, and a bot answering them too would fight it."""


@dataclass(frozen=True)
class Stuck(Situation):
    """The bot's own watchdog (`civ2bot.heartbeat`): a call to the game that hangs, or a move of ours going nowhere;
    `reason` in words. The way on is `BotBase.unstick`: something, anything, that moves the game."""
    reason: str


AnySituation = (Waiting | UnitUp | EndOfTurn | Asked | Told | InCity | Negotiating | ChatOpen | WindowUp | Viewing
                | GameOver | SeatLost | Stuck)


def situation_of(p: "Player", a: Attention) -> AnySituation:
    """The situation behind an `Attention`, its payload fetched: the unit up, the decision, the city window, the
    negotiation. One that has no payload any more (the unit moved on, the question went) is `Waiting`."""
    if a is Attention.UNIT:
        unit = p.units.active()
        return UnitUp(a, unit) if unit is not None else Waiting(Attention.WAITING)
    if a is Attention.DECISION:
        d = p.decisions.pending()
        if d is None:
            return Waiting(Attention.WAITING)
        return Told(a, d) if d.question is None else Asked(a, d)
    if a is Attention.CITY_SCREEN:
        return InCity(a, p.city_screen())
    if a is Attention.PARLEY:
        return Negotiating(a, p.diplomacy.parley())
    if a is Attention.CHAT:
        return ChatOpen(a)
    if a is Attention.WINDOW:
        return WindowUp(a)
    if a is Attention.VIEWING:
        return Viewing(a)
    if a is Attention.END_OF_TURN:
        return EndOfTurn(a)
    if a is Attention.GAME_OVER:
        return GameOver(a)
    return Waiting(a)


#: the game's own sections for "this game is finished": the announcement, and the menu it falls back to
GAME_ENDED = (Section.DORETIRE, Section.MAINMENU)
# the closing screens by their windows' titles: a spaceship's arrival ends the game with the power graph straight away, a
# dialog of no section of GAME.TXT and no title of its own (b023: the host stood in it half an hour, the referee
# following it as a seat still playing)
CLOSING_TITLES = (Line.CIVILIZATION_POWERGRAPH, Line.CIVILIZATION_SCORE_CAPS)
CHAT_LOOK_EVERY = 2.0                             # seconds between looks for a chat window while another power moves
FULL_LOOK_EVERY = 2.0                             # seconds between full reads while another power moves
LOOK_BACKSTOP = 30.0                              # ... where the game counts its changes: at every change, and this often
WAIT_SLICE = 4.0                                  # the longest single wait for a change
SETTLED_MS = 300                                  # the game at rest this long: a unit waiting is waiting indeed
SETTLE_LIMIT = 0.6                                # ... and at the latest after this long (a network game never rests)
FILE_DIALOG_GRACE = 30.0                          # seconds a file dialog stands before it counts as left standing
HOST_TRANSFER_LIMIT = 600.0                       # seconds a client waits for a host transfer before the game counts as over
REPRESS_AFTER = 3.0                               # seconds an End press is given to take before the turn is ended again
ENDED_RECHECK = 60.0                              # seconds our End press, taken, stands before the end is made again
END_TRIES_WARN = 5                                # End presses in one turn before the next is said as a warning


class TurnKeeper:
    def __init__(self, player: "Player"):
        self._p = player
        self._confirmed_turn = -1
        self._confirmed_up: tuple[int, int, int, int] | None = None   # (turn, unit, x, y) of a unit under Go To found waiting
        self._full_look = 0.0                       # when attention() last read the whole state during another's turn
        self._chat_look = 0.0                       # ... and when it last listed the windows looking for a chat
        self._chat_open = False
        self._dialog_seen: dict[int, float] = {}    # file dialog → when it was first seen standing
        self._seen_changes = -1                     # the game's count of changes at the last look (CHANGES)
        self._counted = False                       # ... and whether the game counts them at all
        self._look_due = True                       # something changed since the last full look
        self._others_turn = False                   # what the last attention() found: another power moves
        self._holding = False                       # ... or a notice that goes by itself stood (Screen.holding)
        self._transfer_since: float | None = None   # when a client was first told to wait for the host's transfer
        self._handed: tuple[int, int, float] | None = None   # (turn, active unit or -1, when) of our last End press
        self._presses: tuple[int, int] = (-1, 0)    # (turn, End presses made in it)
        self._humans_waited = -1                    # the turn "Waiting on Humans to Move" (WAITHUMANMOVES) was shown in
        from .census import StallGuard
        self._guard = StallGuard(player)            # the census when our move stands still (attention)
        # Whether the stall guard watches: a player who plays. An observer (the referee) reads a seat whose bot plans
        # for many seconds between moves - the game standing still there is the bot thinking, not a stall.
        self.guard_stalls = True

    def _someone_elses_turn(self) -> bool:
        """Cheap question (three short calls, no screen text): it is someone else's turn, no dialog is shown to us and
        neither chat nor negotiation is open. Then there is nothing to do – and no reason to read the whole state.
        A waiting bot that read everything 10–20 times/s kept its game instance busy; with seven players it showed."""
        from .player import _chat_windows
        g = self._p._raw.game()
        if g.current_civ == g.human_civ or self._p.client.dialog()[1] > 0:
            return False
        # Listing the windows is the costly part (~20 ms in the game process, most of a waiting bot's load), and a
        # chat window that opens can wait a second or two for an answer. Where the game counts its changes, a chat
        # window opening is one: the windows are listed then, and otherwise only as a backstop.
        now = time.time()
        changed = self._changed()
        if changed or now - self._chat_look >= (LOOK_BACKSTOP if self._counted else CHAT_LOOK_EVERY):
            self._chat_look = now
            self._chat_open = bool(_chat_windows(self._p.client.windows()))
        return not self._chat_open

    def _changed(self) -> bool:
        """Whether the game has changed since the last look, where it counts its changes (then `_counted`); True
        also marks a full look as due."""
        n = self._p.client.changes()
        self._counted = n is not None
        if n is None or n == self._seen_changes:
            return False
        self._seen_changes, self._look_due = n, True
        return True

    def at_game_end(self) -> bool:
        """Whether the game is at its end: its last turn, or A.D. 2020 (civilopedia.turns_left)."""
        from .civilopedia import turns_left
        try:
            g = self._p.view.game()
            return turns_left(g.turn, g.year, g.difficulty, g.map_area) <= 1
        except (Civ2Error, AttributeError):
            return False

    def attention(self) -> Attention:
        """What the game waits for now. In our move the stall guard watches the readings (census.StallGuard): where
        nothing has moved for STALL_SECONDS it takes the census of every window, logs it, and hands on what that found
        where it differs from this quick reading."""
        a = self._attention()
        if self._others_turn or self._holding or a is Attention.GAME_OVER or not self.guard_stalls:
            return a                                 # (a notice that goes by itself is no stall: Screen.holding)
        return self._guard.observe(a)

    def _attention(self) -> Attention:
        self._others_turn = self._someone_elses_turn()
        self._holding = False
        if self._others_turn:
            # The game can open a window for us during another power's turn (an intelligence report after an
            # exchange of embassies) and wait until we close it. The cheap question cannot see such a window, so the
            # whole state is read now and then - where the game counts its changes, after each one.
            now = time.time()
            if not self._look_due and now - self._full_look < (LOOK_BACKSTOP if self._counted else FULL_LOOK_EVERY):
                return Attention.WAITING
            self._full_look, self._look_due = now, False
            return Attention.WINDOW if self._p.situation() == "window" else Attention.WAITING
        screen = self._p.screen()
        state = screen.state
        self._holding = screen.holding
        if state is State.DIALOG:
            d = self._p.dialog()
            if d is not None and (d.section in GAME_ENDED or d.section == "?" and any(
                    w.kind == "dialog" and w.title in CLOSING_TITLES for w in self._p.windows())):
                # The last year is announced with a retirement, the score and the hall of fame follow, and the game
                # drops to the main menu with everything unloaded. A caller that answers on from there is setting up
                # somebody else's next game, so this is where playing stops.
                return Attention.GAME_OVER
            if d is not None and d.section == Section.WAITHUMANMOVES:
                self.waiting_on_humans()
            if d is not None and is_waiting_dialog(d.section, d.buttons):
                return Attention.WAITING                 # "Waiting for ...": nothing to decide, and Cancel aborts
            return Attention.DECISION
        if state is State.CITY:
            return Attention.CITY_SCREEN
        if state is State.PARLEY:
            return Attention.PARLEY
        if state is State.CHAT:
            return Attention.CHAT
        if state in (State.REPORT, State.FILE_DIALOG):
            quitting = host_quit_wait(self._p.windows())
            if quitting != "client":
                self._transfer_since = None
            elif self._transfer_since is None:
                self._transfer_since = time.time()
            waited = time.time() - self._transfer_since if self._transfer_since is not None else 0.0
            if quitting == "host" or (quitting == "client" and (self.at_game_end() or waited > HOST_TRANSFER_LIMIT)):
                # A client told the host moves to another machine goes on playing - unless the game is at its end:
                # the host that retired at the last turn "transfers" too, and waits for moves that will never come
                # (b010 at A.D. 2020: two seats stood in the box for hours, and the match with them) - and so does
                # the host that closed the game when a spaceship arrived: a transfer that does not come within
                # HOST_TRANSFER_LIMIT is the game's end (the winner of replay3b237 stood in the box for three hours)
                return Attention.GAME_OVER
            return Attention.WAITING if quitting == "client" else Attention.WINDOW
        if state is State.UNIT:
            # At the start of the turn the game goes through the cities and shows reports one at a time; between them the
            # state briefly looks as if a unit were waiting. The first time in a new turn the state is therefore
            # confirmed once more - as soon as the game rests (IDLE), and at the latest after SETTLE_LIMIT: a network
            # game polls its peers all the time, and never looks at rest.
            # Between the units it puts up, the game also carries our units under Go To on their way, each shown as
            # the unit up while it moves (api_test t_unit_plan: a Caravan under Go To read as waiting, then gone or
            # asking at a city - CARAVAN - by the time an order came). A unit up with Go To orders is confirmed the
            # same way: waiting only if it is still up, where it stood, once the game rests (and that once).
            turn = self._p.view.game().turn
            up = self._p.active_unit()
            carried = None
            if up is not None and UnitOrders.from_name(up.orders_name) is UnitOrders.GOING_TO:
                carried = (turn, up.index, up.x, up.y)
                if carried == self._confirmed_up:
                    carried = None
            if turn != self._confirmed_turn or carried is not None:
                self._p.client.settled(still_ms=SETTLED_MS, timeout=SETTLE_LIMIT)
                if self._p.screen().state is not State.UNIT:
                    return self._attention()
                if carried is not None:
                    later = self._p.active_unit()
                    if later is None or (turn, later.index, later.x, later.y) != carried:
                        return Attention.WAITING         # still on its way, or another one: asked again
                    self._confirmed_up = carried
                self._confirmed_turn = turn
            return Attention.UNIT
        if state is State.END_OF_TURN:
            # at the start of the turn no unit is active yet, while the game works through it: asked again
            self._p.client.settled(still_ms=SETTLED_MS, timeout=SETTLE_LIMIT)
            if self._p.end_of_turn_prompt():
                if self.handed_over():
                    # our End press of this turn has taken: the game waits on the other humans (a network game shows
                    # our move until they have ended theirs - at once in a simultaneous game, where our civilization
                    # moves for as long as the turn does), and nothing is to be pressed - Enter on a map with no
                    # prompt opens the city under the cursor
                    self._others_turn = True
                    self._changed()                  # wait() then waits on the game's next change, not at once
                    return Attention.WAITING
                return Attention.END_OF_TURN
        if state is State.VIEWING:
            # The map is in view mode though units wait (a click that activated nothing leaves it so): moving is
            # resumed here, for any caller. VIEWING is reported only where that did not help.
            self.resume_moving()
            return Attention.VIEWING if self._p.viewing_pieces() else self._attention()
        return Attention.WAITING

    def situation(self, a: "Attention | None" = None) -> AnySituation:
        """Where the bot stands now, as one object with what it needs (`situation_of`): the closed set a bot's loop
        matches on. `a` is the Attention already read, if any."""
        return situation_of(self._p, a if a is not None else self.attention())

    def wait(self, timeout: float = 120, poll: float = 0.05) -> Attention:
        """Waits until something other than WAITING applies (or the time runs out). During another power's turn a
        game that counts its changes is waited on (WAIT) rather than asked again and again: whatever could call for
        us then - our turn, a dialog, a window for us, a chat - is a change. The game's own work in our turn need not
        be one, so there the asking goes on."""
        end = time.time() + timeout
        while True:
            a = self.attention()
            left = end - time.time()
            hold = min(left, self._handed_hold(a))
            if hold > 0:
                # our End pressed a moment ago and the game where it left it: in a network game the turn is ours until
                # every player has ended theirs ("(Waiting for others...)"), and the press is not made again every
                # half-second (b821's seats pressed 72 times while the others moved, ~130 commands a second); a
                # change of the game's - their turns ending, a dialog, a chat - is looked at at once
                if WAITING_ON_OTHERS is not None:
                    WAITING_ON_OTHERS()
                seen = self._p.client.changes()
                if seen is None:
                    time.sleep(min(hold, 0.5))
                else:
                    self._p.client.wait_for_change(seen, min(hold, WAIT_SLICE))
                continue
            if a is not Attention.WAITING or left <= 0:
                return a
            if self._others_turn and WAITING_ON_OTHERS is not None:
                WAITING_ON_OTHERS()                  # a sign of life: silence while the others play is no holdup
            if self._others_turn and self._counted:
                self._p.client.wait_for_change(self._seen_changes, min(left, WAIT_SLICE))
            else:
                time.sleep(max(poll, 0.2) if self._others_turn else poll)   # others' turn: a fifth of a second will do

    def handing_over(self, made: bool = True) -> None:
        """Notes an End press of ours about to be made (End Player Turn, or Enter at the End of Turn prompt): the
        turn, the unit up before it and the time, for `wait` to give it REPRESS_AFTER seconds to take. Read before the
        press: End Player Turn with a unit up leads to the End of Turn prompt, which is pressed at once. `made`
        False: the press did not go through, and nothing is held."""
        self._handed = None
        if made:
            try:
                g = self._p._raw.game()
            except Civ2Error:
                return
            self._handed = (g.turn, g.active_unit, time.time())

    def waiting_on_humans(self) -> None:
        """Notes that the game said "Waiting on Humans to Move" (WAITHUMANMOVES) this turn: in a simultaneous game our
        end has taken and the other humans move, so the End presses that follow are no turn failing to move on."""
        try:
            self._humans_waited = self._p._raw.game().turn
        except Civ2Error:
            pass

    def count_press(self) -> int:
        """Counts an End press about to be made (End Player Turn, or Enter at the prompt): how many this turn has
        had, this one with them - a turn ended again and again without moving on shows in it. 0, and not counted,
        once the game has said "Waiting on Humans to Move" this turn (`waiting_on_humans`)."""
        try:
            now = self._p._raw.game().turn
        except Civ2Error:
            now = self._presses[0]
        if now == self._humans_waited:
            return 0
        turn, n = self._presses
        self._presses = (now, n + 1 if turn == now else 1)
        return self._presses[1]

    def handed_over(self) -> bool:
        """Whether our End press of this turn has taken: made less than ENDED_RECHECK seconds ago, and the game shows
        our move with no unit up and the status panel without its End of Turn prompt - the game waiting on the other
        humans (in a network game the move shows as ours until every player has ended; in a simultaneous game always).
        After ENDED_RECHECK it is not taken for granted any more: the end is made again (`Player.end_turn`, which
        presses Enter only at the prompt)."""
        h = self._handed
        if h is None or time.time() - h[2] > ENDED_RECHECK:
            return False
        try:
            g = self._p._raw.game()
        except Civ2Error:
            return False
        if g.turn != h[0] or g.current_civ != g.human_civ or g.active_unit >= 0:
            return False
        return self._p.status_shows(Line.END_OF_TURN) is False

    def _handed_hold(self, a: Attention) -> float:
        """How much longer `wait` holds before handing back `a`: what the game showed when we pressed End this turn
        (the End of Turn prompt, or the same unit up), less than REPRESS_AFTER seconds ago; 0 for anything else."""
        h = self._handed
        if h is None or a not in (Attention.END_OF_TURN, Attention.UNIT):
            return 0.0
        turn, unit, when = h
        left = REPRESS_AFTER - (time.time() - when)
        if left <= 0:
            return 0.0
        g = self._p._raw.game()
        if g.turn != turn:
            return 0.0
        same = unit < 0 if a is Attention.END_OF_TURN else unit >= 0 and g.active_unit == unit
        return left if same else 0.0

    @action(ActionKind.END_TURN)
    def end_turn(self) -> None:
        """Ends our turn. A city window left open is closed first: the game will not go on past it ("You must close
        the City Window before the game can proceed")."""
        self.close_city()
        a = self.attention()
        if a is Attention.UNIT and self._p.can(Line.END_PLAYER_TURN):
            self.handing_over()
            try:
                self.count_press()
                self._p.do(Line.END_PLAYER_TURN)        # hand over the turn although units have moves left
            except BaseException:
                self.handing_over(made=False)
                raise
        elif a is Attention.END_OF_TURN:
            self._p.end_turn()
        else:
            raise PlanRejected(f"the turn cannot be ended now: {a.value}")

    @action(ActionKind.RESUME_MOVING)
    def resume_moving(self) -> None:
        """Leaves view mode (View → Move Pieces, key v): the game returns to the unit that is waiting."""
        if self._p.can(Line.MOVE_PIECES):
            try:
                self._p.do(Line.MOVE_PIECES)
            except Civ2Error:                        # the menu changed between the look and the press: a unit woke
                return
            time.sleep(0.3)

    @action(ActionKind.CLEAR)
    def clear(self, limit: int = 10) -> State:
        """Closes what stands between the player and the map and needs no decision, the topmost first (the screen's
        `to_clear`): reports and pictures, a Windows file box left standing, the city window, the chat. It stops at
        what does - the game's dialog, the negotiation - and returns the state it leaves the screen in."""
        from .screen import LayerKind
        for _ in range(limit):
            screen = self._p.screen(turn=False)
            top = next(iter(screen.to_clear()), None)
            if top is None:
                return self._p.screen().state
            if top.kind in (LayerKind.REPORT, LayerKind.PICTURE, LayerKind.FILE_DIALOG):
                if not self.close_window():
                    # a window read as standing and gone by the time it was to be closed (an advisor's close still
                    # under way when the screen was read) leaves nothing in the way: look again - only a window
                    # still there (a file dialog within its grace, one that takes no input) ends the clearing
                    # still there, a file dialog within its grace, one that takes no input or one with a dialog
                    # come up over it ends the clearing; a report merely slow to go is closed again
                    again = self._p.screen(turn=False)
                    rest = again.to_clear()
                    still = next((layer for layer in rest if layer.hwnd == top.hwnd), None)
                    if still is not None and (still.kind is LayerKind.FILE_DIALOG or still.disabled
                                              or rest[0].hwnd != still.hwnd):
                        return again.state
            elif top.kind is LayerKind.CITY:
                self.close_city()
            elif top.kind is LayerKind.CHAT:
                self._p.chat.close()
            else:
                return screen.state
        return self._p.screen().state

    @action(ActionKind.CLOSE_CITY)
    def close_city(self) -> None:
        """Closes the city window. What stands over it is closed first: a Civilopedia page opened on top of the city
        window (after a discovery, bulk run b015) takes Exit's click, and a bot that only pressed Exit went round
        for five hours."""
        screen = self._p.window("city")
        if screen:
            self._p.city_button(Line.EXIT, screen)
            if not self._p.wait_gone(screen.hwnd):
                self.clear()                       # the topmost first: the page over it, then the city window

    @action(ActionKind.CLOSE_WINDOW)
    def close_window(self) -> bool:
        """Closes an open advisor/information window via its own button - or a Windows file dialog left standing
        (Cancel), which is modal over everything else. A file dialog is left alone until it has stood for
        FILE_DIALOG_GRACE seconds: it may be the referee's, saving the game on the same instance (a bot beginning its
        turn cancelled the referee's save three times in a row). Returns whether the window is gone: a Close pressed
        while a dialog of the game's came up over the window waits in the queue, and the window is still there."""
        file_dialog = self._p._file_dialog_hwnd()
        if file_dialog is not None:
            first = self._dialog_seen.setdefault(file_dialog, time.time())
            if time.time() - first >= FILE_DIALOG_GRACE and self._p._cancel_file_dialog(timeout=0.5):
                return True
            if time.time() - first < FILE_DIALOG_GRACE:
                return False
        w = self._p.window("other")
        if w is None:
            return False
        label = next((c.label for c in w.controls if c.label in (Line.CLOSE, Line.OK, Line.CANCEL, Line.EXIT)), None)
        # the small close box in the window's top left corner: there when the buttons' labels are not among the texts
        # (the Civilopedia page the game shows after a discovery), where a click in the middle would follow a link
        box = next((c for c in w.controls if c.kind is ControlKind.BUTTON and c.rect[0] < 20 and c.rect[1] < 20
                    and c.rect[2] <= 32 and c.rect[3] <= 32), None)
        try:
            if label is not None:
                self._p.click_control(w, label)
            elif box is not None and box.hwnd:
                self._p.client.click(box.hwnd)
            elif is_spaceship_picture(w.texts):
                self._p.space.dismiss(w)                 # its buttons are drawn, and one of them may be a Launch
                return True
            else:                                    # full-screen pictures without buttons (the throne room): "Click mouse to continue..."
                self._p.click_in(w, w.rect[2] // 2, w.rect[3] // 2)
        except WindowDisabled:
            # a dialog of the game's is up over it (the audience's portrait under an emissary's request, b385: the bot
            # clicked the portrait until its process gave up): the screen now names the dialog to answer first
            self._p._disabled.add(w.hwnd)
            return False
        return self._p.wait_gone(w.hwnd)        # a Close that waits behind a dialog of the game's has not closed it
