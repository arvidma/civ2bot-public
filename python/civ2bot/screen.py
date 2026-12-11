"""The screen as a state: every window of the game in its z-order, and the one state the whole of it is in.

What the player can do next depends on what is on top, and what is modal. A dialog of the game's, a report still
typing, a Windows file box or a city window each take the input for themselves, and a click meant for the map lands
elsewhere - or brings the map forward over the window the game is waiting on, where the player never sees it again
(a spaceship report buried so stood a match still for half an hour). So the screen is read in one look (`Player.
screen()`: the window list and the dialog, read again if the dialog changed meanwhile), each window becomes a
typed `Layer`, and the layers give exactly one `State` and the actions that state allows.

    screen = p.screen()
    screen.state                        # State.UNIT, State.DIALOG, State.REPORT ...
    screen.layers                       # topmost first: Layer(kind=LayerKind.DIALOG, ...), Layer(kind=LayerKind.MAP ...)
    screen.allows(Gesture.MAP_CLICK)    # the map on top and nothing modal anywhere
    screen.to_clear()                   # what stands between the player and the map, the topmost first

The state is decided from the layers and from what the game's menus and status panel say about the turn - the same
things a player looks at. The rules, in order: a Windows file box is modal over everything; a dialog of the game's
is answered unless a report or a picture lies over it (then that is closed first); then the city window, the
negotiation, the chat, a report or picture; and with only the map and its panels open, the turn: a unit awaiting
orders, the End of Turn prompt, the map left in view mode, or someone else's move.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class LayerKind(Enum):
    FILE_DIALOG = "file dialog"         # Windows' own Open/Save box: modal over the game's every window
    DIALOG = "dialog"                   # a dialog of the game's: a question, a notice (GAME.TXT's sections)
    PICTURE = "picture"                 # a picture the game draws and waits on: a spaceship's report, the throne room
    REPORT = "report"                   # an advisor's report, the tax window, an intelligence report
    CITY = "city"                       # the city window
    PARLEY = "parley"                   # the negotiation between two human players
    CHAT = "chat"                       # the chat window
    MAP = "map"
    STATUS = "status"                   # the status panel
    WORLD = "world"                     # the world map panel

    @property
    def modal(self) -> bool:
        """Whether the game waits on it before anything else: it must be answered or closed first."""
        return self in (LayerKind.FILE_DIALOG, LayerKind.DIALOG, LayerKind.PICTURE, LayerKind.REPORT)

    @property
    def panel(self) -> bool:
        """The map and its two panels: always there, never in the way."""
        return self in (LayerKind.MAP, LayerKind.STATUS, LayerKind.WORLD)


class ControlKind(Enum):
    """What a control in a game window is: a button (an arrow, an icon) or a scrollbar."""
    BUTTON = "button"
    SCROLLBAR = "scrollbar"


@dataclass(frozen=True)
class Layer:
    kind: LayerKind
    hwnd: int
    title: str
    rect: tuple[int, int, int, int]
    covered: bool = False               # wholly under another of the game's windows: not on the screen, but a modal
                                        # window so is still the one the game waits on
    disabled: bool = False              # refused a click as taking no input: a dialog it owns stands over it


class State(Enum):
    FILE_DIALOG = "file dialog"         # close the Windows box first
    DIALOG = "dialog"                   # answer the game's dialog (Player.decisions)
    REPORT = "report"                   # close the report or picture on top (Player.turn.close_window)
    CITY = "city"                       # the city window is open (Player.cities, production), then close it
    PARLEY = "parley"
    CHAT = "chat"
    UNIT = "unit"                       # a unit of ours awaits orders
    END_OF_TURN = "end of turn"         # every unit has moved: the End of Turn prompt
    VIEWING = "viewing"                 # the map in view mode while units wait
    WAITING = "waiting"                 # another power moves, or the game works


class Gesture(Enum):
    MAP_CLICK = "a click or a drag on the map"
    MENU = "a command from the menu bar"
    ANSWER = "an answer to the game's dialog"


@dataclass(frozen=True)
class Screen:
    """One look at the screen. `layers` topmost first; the rest is what the menus and the status panel said."""
    layers: tuple[Layer, ...]
    dialog: str | None = None           # the section of the game's dialog standing, where one does
    unit_waiting: bool = False          # the Orders menu offers Skip Turn for an active unit of ours
    end_of_turn: bool = False           # the End of Turn prompt: our turn, no unit active, nothing asked
    viewing: bool = False               # the status panel says "Viewing Pieces" while units wait
    holding: bool = False               # a notice the game takes down by itself stands, and input only keeps it up

    @property
    def windows(self) -> tuple[Layer, ...]:
        """The layers that are not the map and its panels, topmost first."""
        return tuple(layer for layer in self.layers if not layer.kind.panel)

    @property
    def top(self) -> Layer | None:
        """The topmost window that is not the map or a panel."""
        return next(iter(self.windows), None)

    @property
    def modal(self) -> tuple[Layer, ...]:
        """What the game waits on before anything else, topmost first - on the screen or buried under the map."""
        return tuple(layer for layer in self.layers if layer.kind.modal)

    @property
    def buried(self) -> tuple[Layer, ...]:
        """Modal windows under the map, where the player cannot see them and the game still waits on them."""
        return tuple(layer for layer in self.modal if layer.covered)

    @property
    def state(self) -> State:
        if self.holding:
            # "New Player Receiving Game State" has no button and goes when the game has stood untouched for 20
            # seconds: nothing is asked, and whatever the turn shows under it is not to be acted on
            return State.WAITING
        kinds = [layer.kind for layer in self.layers]
        if LayerKind.FILE_DIALOG in kinds:
            return State.FILE_DIALOG
        if LayerKind.DIALOG in kinds:
            # a report or picture over the dialog (the score over a tutorial box) is closed before it can be answered
            # - unless it takes no input: then the dialog is its own, modal over it (an emissary's request over the
            # audience's portrait)
            over = next(layer.kind for layer in self.layers if layer.kind in
                        (LayerKind.DIALOG, LayerKind.REPORT, LayerKind.PICTURE) and not layer.disabled)
            return State.DIALOG if over is LayerKind.DIALOG else State.REPORT
        for kind, state in ((LayerKind.CITY, State.CITY), (LayerKind.PARLEY, State.PARLEY),
                            (LayerKind.CHAT, State.CHAT)):
            if kind in kinds:
                return state
        if LayerKind.REPORT in kinds or LayerKind.PICTURE in kinds:
            return State.REPORT
        if self.unit_waiting:
            return State.UNIT
        if self.end_of_turn:
            return State.END_OF_TURN
        if self.viewing:
            return State.VIEWING
        return State.WAITING

    def allows(self, gesture: Gesture) -> bool:
        """Whether the gesture goes where it is meant to. A click on the map while the game waits on a window would
        bring the map forward over it (or land on it); a menu command is not taken then either; an answer needs the
        game's dialog on top. The city window, the negotiation and the chat wait on nobody: the caller closes them
        when it needs the map."""
        if self.holding:
            return False
        if gesture is Gesture.MAP_CLICK:
            return not self.modal
        if gesture is Gesture.MENU:
            return not self.modal
        return self.state is State.DIALOG

    def over_dialog(self, keep_city: bool = False) -> tuple[Layer, ...]:
        """What lies over the game's dialog and must go before it can be answered, the topmost first: a report, a
        picture, a Windows file box, the chat - and the city window unless `keep_city` (the dialog is about it).
        Clicks and keys meant for the dialog do not reach it while one of these stands over it: they wait in the
        game's queue and land when it closes. A window that takes no input stays (the dialog is its own, modal over
        it); with no dialog, nothing."""
        kinds = {LayerKind.FILE_DIALOG, LayerKind.REPORT, LayerKind.PICTURE, LayerKind.CHAT}
        if not keep_city:
            kinds.add(LayerKind.CITY)
        over: list[Layer] = []
        for layer in self.layers:
            if layer.kind is LayerKind.DIALOG:
                return tuple(over)
            if layer.kind in kinds and not layer.disabled:
                over.append(layer)
        return ()

    def to_clear(self) -> tuple[Layer, ...]:
        """What stands between the player and the map, in the order it is dealt with: the topmost first, and a
        modal window buried under the map with the rest - it holds the game up all the same."""
        return self.windows
