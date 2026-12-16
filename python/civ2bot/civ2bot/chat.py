"""Chat between rulers in a network game: the "Chat with Kings" window (Game menu, or opened by the game when someone writes).

The window has a box per other human player (Mute | Send), "Broadcast to All", a text field, Send/Clear, the log and
End Chat. The checkboxes keep their state between openings of the window, so `send()` reads them and clicks only what
needs changing.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Mapping

from .logs import ActionKind, action
from .rulebook import People
from .client import Civ2Error
from .plans import PlanRejected
from .words import Line, Phrase, Section

if TYPE_CHECKING:
    from .client import WindowInfo
    from .player import Control, GameWindow, Player

TITLE = Line.CHAT_WITH_KINGS
NO_ONE_MET = Section.NOFOREIGNHUMAN                 # the notice in place of the window before another human is met
_BUTTONS = (Line.END_CHAT, Line.SEND, Line.CLEAR)
_OPTIONS = (Line.REMAIN_ANONYMOUS, Line.MUTE_ANONYMOUS, Line.BROADCAST_TO_ALL)


@dataclass(frozen=True)
class ChatState:
    """The chat window as it looks: who gets the next message, who is muted, and the log."""
    sending_to: Mapping[People, bool]             # per people: the Send box is checked
    muted: Mapping[People, bool]                  # per people: the Mute box is checked
    broadcast: bool
    anonymous: bool
    log: tuple[str, ...]                          # "From Emperor Hammurabi (4000 B.C.): Hi" / "To Dictator Caesar ...: ..."

    @property
    def received(self) -> tuple[str, ...]:
        return tuple(line for line in self.log if line.startswith(Phrase.FROM))


class Herald:
    def __init__(self, player: "Player"):
        self._p = player

    def is_open(self) -> bool:
        return any(w.kind == "chat" for w in self._p.windows())

    @action(ActionKind.CHAT_OPEN)
    def open(self) -> ChatState:
        if not self.is_open():
            if not self._p.can(TITLE):
                raise PlanRejected("Chat with Kings only exists in network games")
            self._p.do(TITLE)
            if not self._opened(4):
                raise PlanRejected("no human player met yet: the game says it has no one to chat with")
        return self.read()

    def read(self) -> ChatState:
        window = self._window()
        boxes = {c.label: c for c in window.controls}
        end = time.time() + 3
        while not {"Broadcast to All", "Remain Anonymous"} <= set(boxes) and time.time() < end:
            time.sleep(0.1)                      # a window just opened labels its controls a moment later
            window = self._window()
            boxes = {c.label: c for c in window.controls}
        if not {"Broadcast to All", "Remain Anonymous"} <= set(boxes):
            raise Civ2Error(f"the chat window's check boxes are not there: {sorted(boxes)}")
        mute, send = self._people(window)
        checked = self._p.client.checked
        return ChatState({who: checked(c.hwnd) for who, c in send.items()}, {who: checked(c.hwnd) for who, c in mute.items()},
                         checked(boxes["Broadcast to All"].hwnd), checked(boxes["Remain Anonymous"].hwnd), self._log())

    @action(ActionKind.CHAT_SEND)
    def send(self, text: str, to: Iterable[People] | None = None) -> ChatState:
        """Sends a message to the listed peoples; None = to everyone."""
        if "\n" in text:
            raise PlanRejected("a chat message is one line")
        state, window = self.open(), self._window()
        _, send = self._people(window)
        wanted = set(send) if to is None else set(to)
        if not wanted <= set(send):
            raise PlanRejected(f"cannot write to {sorted(map(str, wanted - set(send)))}: only {sorted(map(str, send))} "
                               "are in the game")
        if to is None and not state.broadcast:
            self._tick(window.control(Line.BROADCAST_TO_ALL), True)
            # Broadcast checks the recipients itself, a moment later. Correcting them before they have followed
            # unchecks what is about to be checked, and a message to nobody is never sent.
            self._p._settle(lambda: all(self._p.client.checked(c.hwnd) for c in send.values()))
        for who, control in send.items():                                 # correct what is wrong, box by box
            self._tick(control, who in wanted)
        field = self._fields()[0]
        for _ in range(3):                             # a click that falls on the floor leaves the old line standing
            self._p.client.click(field["hwnd"])
            time.sleep(0.15)
            if self._p.client.window_text(field["hwnd"]):
                self._p.click_control(window, Line.CLEAR)
                self._p._settle(lambda: not self._p.client.window_text(field["hwnd"]))
                self._p.client.click(field["hwnd"])
            try:
                self._p.client.text(text, into=field["hwnd"], strict=True)   # never into the map (b143)
            except Civ2Error:
                continue                               # the field lost the focus: clicked again
            if self._p._settle(lambda: self._p.client.window_text(field["hwnd"]) == text):
                break
        else:
            raise Civ2Error(f"the line would not go into the field: {self._p.client.window_text(field['hwnd'])!r}")
        # What is sent must be the line that was written, so the log is waited for by its words and not by its length.
        self._p.click_control(window, Line.SEND)
        end = time.time() + 3
        while time.time() < end:
            if any(line.endswith(text) for line in self._log()):
                return self.read()
            time.sleep(0.05)
        raise Civ2Error("the message never appeared in the log")

    def _tick(self, box: "Control", want: bool) -> None:
        """Clicks a box until it stands as asked. A window that has just opened lets the first click fall on the
        floor, and a box that did not change is a message sent to nobody."""
        for _ in range(4):
            if self._p.client.checked(box.hwnd) == want:
                return
            self._p.client.click(box.hwnd)
            self._p._settle(lambda: self._p.client.checked(box.hwnd) == want)
        raise Civ2Error(f"the box {box.label!r} would not go {'on' if want else 'off'}")

    def available(self) -> bool:
        """Whether there is a chat at all: only a network game has one."""
        return self._p.can(TITLE)

    def players(self) -> tuple[People, ...]:
        """The other players at the table - people or bots, not the game's AI - as the chat window lists them:
        opened, read and closed again. Empty outside a network game, and before we have met any of
        them - the game then opens no window at all."""
        if not self.available():
            return ()
        was_open = self.is_open()
        if not was_open:
            self._p.do(TITLE)
            if not self._opened(3):
                return ()                        # nobody to talk to yet: the game opens no window
        state = self.read()
        if not was_open:
            self.close()
        return tuple(state.sending_to)

    @action(ActionKind.CHAT_CLOSE)
    def close(self) -> None:
        if self.is_open():
            self._p.click_control(self._window(), Line.END_CHAT)
            end = time.time() + 3
            while self.is_open() and time.time() < end:
                time.sleep(0.05)

    # --- internal ------------------------------------------------------------------
    def _opened(self, timeout: float) -> bool:
        """Waits for the chat window. Before any other human player is met the game answers with a notice instead
        ("We have not yet made contact with other human civilizations.", NOFOREIGNHUMAN), which is closed here."""
        end = time.time() + timeout
        while time.time() < end:
            if self.is_open():
                return True
            d = self._p.dialog()
            if d is not None and d.section == NO_ONE_MET:
                self._p.answer(button=d.buttons[0] if d.buttons else "OK")
                self._p.wait_dialog_gone(NO_ONE_MET)
                return False
            time.sleep(0.05)
        return self.is_open()

    def _window(self) -> "GameWindow":
        w = next((w for w in self._p.windows() if w.kind == "chat"), None)
        if w is None:
            raise PlanRejected("the chat window is not open")
        return w

    def _fields(self) -> "list[WindowInfo]":
        """The text fields from the top: [input, log]."""
        window = self._window()
        fields = [w for w in self._p.client.windows() if w["class"] == "MSEditBoxClass" and w["parent"] == window.hwnd]
        return sorted(fields, key=lambda w: w["rect"][1])

    def _log(self) -> tuple[str, ...]:
        fields = self._fields()
        if len(fields) < 2:
            return ()
        return tuple(line for line in self._p.client.window_text(fields[1]["hwnd"]).split("\n") if line.strip())

    def _people(self, window: "GameWindow") -> tuple[dict[People, "Control"], dict[People, "Control"]]:
        """Per people: (the Mute box, the Send box). Each other human player has a row below the options: the Mute
        box unlabelled, and to its right the Send box with the people's adjective - blank for a tribe named blank."""
        rules = self._p.rulebook
        mine = rules.people(self._p.view.me().leader)
        others = [p for p in rules.peoples if p.id in rules.in_play and p != mine]   # the window lists no one else
        boxes = [c for c in window.controls if c.label not in _BUTTONS + _OPTIONS and c.rect[1] > 60]
        mute: dict[People, "Control"] = {}
        send: dict[People, "Control"] = {}
        for mute_box, send_box in chat_rows(boxes):
            who = rules.people_told(send_box.label, among=others) or rules.people_shown(send_box.label)
            send[who] = send_box
            if mute_box is not None:
                mute[who] = mute_box
        return mute, send


def chat_rows(boxes: "Iterable[Control]") -> "list[tuple[Control | None, Control]]":
    """The chat window's player rows, from the top: (the Mute box, the Send box) - the boxes on one line, the
    rightmost the Send box (its label the people's adjective, which may be blank) and the one before it the Mute
    box; a line with a single box is a Send box alone."""
    lines: dict[int, list["Control"]] = {}
    for box in boxes:
        lines.setdefault(box.rect[1], []).append(box)
    rows: list[tuple["Control | None", "Control"]] = []
    for y in sorted(lines):
        line = sorted(lines[y], key=lambda c: c.rect[0])
        rows.append((line[-2] if len(line) > 1 else None, line[-1]))
    return rows
