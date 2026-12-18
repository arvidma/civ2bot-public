"""Science: the Science Advisor's report and the research goal.

Choosing the next advance is a question from the game (`Decision` with the topic RESEARCH) and belongs to `Player.decisions`.
Here is what the player can look up on their own: what is being researched, the pace, what we know – and the advisor's advice
on the way to a goal further ahead (the Goal button).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .logs import ActionKind, action
from .screen import ControlKind
from .client import Civ2Error
from .plans import DecisionPending, PlanRejected
from .rulebook import Advance, Rulebook
from .words import Line, Section

if TYPE_CHECKING:
    from .player import GameWindow, Player

_RULER_LINE = re.compile(r":\s*(\d+\s*B\.C\.|A\.D\.\s*\d+)\s*$")
_TITLE = Line.SCIENCE_ADVISOR_CAPS


@dataclass(frozen=True)
class ScienceReport:
    researching: Advance | None                   # None = nothing chosen right now
    turns_per_discovery: int | None               # "Discoveries Every 17 Turns"
    advances: tuple[Advance, ...]                 # everything we know, the whole list (the advisor shows one page at a time)
    turn: int


@dataclass(frozen=True)
class GoalAdvice:
    """The advisor's reply to a goal: "Then we should research The Republic." - or "No advances leading to
    Monotheism can be researched at this time." (no advance listed)."""
    goal: Advance
    research_next: tuple[Advance, ...]            # the advances leading towards the goal (none where none can be)
    message: str


def _advances(rules: Rulebook, names: "list[str] | tuple[str, ...]") -> tuple[Advance, ...]:
    """The advances a list names, in its order; a name the rules do not hold is left out."""
    return tuple(a for n in names if n.strip() and (a := rules.advance_named(n)) is not None)


class Academy:
    def __init__(self, player: "Player"):
        self._p = player

    @action(ActionKind.SCIENCE_REPORT)
    def report(self) -> ScienceReport:
        """Opens Advisors → Science Advisor, reads all pages and closes."""
        window = self._open()
        try:
            head = self._read(window)
            advances: list[str] = list(head[2])
            bar = next((c for c in window.controls if c.kind is ControlKind.SCROLLBAR), None)
            if bar is not None:
                start, low, high = self._p.scrollbar(bar)
                for position in range(low, high + 1):
                    if position == start:
                        continue
                    self._p.scroll(bar, position)
                    advances += [a for a in self._read(self._window())[2] if a not in advances]
                if self._p.scrollbar(bar)[0] != start:
                    self._p.scroll(bar, start)
            rules = self._p.rulebook
            known = tuple(sorted(_advances(rules, advances), key=lambda a: a.name))
            return ScienceReport(rules.advance_named(head[0]) if head[0] else None, head[1], known,
                                 self._p.view.game().turn)
        finally:
            self._close()

    @action(ActionKind.RESEARCH_GOALS)
    def goals(self) -> tuple[Advance, ...]:
        """The advances that can be set as a goal (everything we do not know yet)."""
        self._open()
        try:
            self._p.click_control(self._window(), Line.GOAL)
            d = self._p._wait_dialog(Section.RESEARCHGOAL)
            options = _advances(self._p.rulebook, d.options)
            self._p.answer(button=Line.CANCEL)
            self._p.wait_dialog_gone()
            return options
        finally:
            self._close()

    @action(ActionKind.RESEARCH_GOAL)
    def set_goal(self, advance: Advance) -> GoalAdvice:
        """Science Advisor → Goal → choose an advance. The game replies with what we should research next."""
        self._open()
        try:
            self._p.click_control(self._window(), Line.GOAL)
            d = self._p._wait_dialog(Section.RESEARCHGOAL)
            if advance.name not in d.options:
                self._p.answer(button=Line.CANCEL)
                self._p.wait_dialog_gone()
                raise PlanRejected(f"{advance} cannot be set as a goal (already known, or does not exist)")
            self._p.answer(option=advance.name)
            # the advice, or "No advances leading to X can be researched at this time." where the advisor finds
            # nothing on offer that leads there (RESEARCHNONE) - left standing, that kept the advisor open behind it
            # and the next report the bot asked for was refused (b011, b013: the trade advisor at t1 / t101)
            end = time.time() + 3
            shown = None
            while shown is None and time.time() < end:
                now = self._p.dialog()
                if now is not None and now.section in (Section.RESEARCHTHESE, Section.RESEARCHNONE):
                    shown = now
                else:
                    time.sleep(0.05)
            if shown is None:
                return GoalAdvice(advance, (), "")
            self._p.client.settled(80, 2.0)               # the text is built line by line: read it once the game is still
            reply = self._p.dialog() or shown
            message = " ".join(t.strip() for t in reply.text)
            self._p.answer(button=Line.OK)
            self._p.wait_dialog_gone()
            if reply.section == Section.RESEARCHNONE:
                return GoalAdvice(advance, (), message)
            listed = re.sub(r"^Then we should research\s*", "", message).rstrip(". ")
            return GoalAdvice(advance, _advances(self._p.rulebook, re.split(r",| and | or ", listed)), message)
        finally:
            self._close()

    # --- internal ------------------------------------------------------------------
    def _window(self) -> "GameWindow":
        w = next((w for w in self._p.windows() if w.title == _TITLE), None)
        if w is None:
            raise Civ2Error("the Science Advisor is not open")
        return w

    def _open(self) -> "GameWindow":
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision – answer it first")
        if not any(w.title == _TITLE for w in self._p.windows()):
            # what stands in the way goes first: the Civilopedia's page on an advance just found, which the game shows
            # at the start of a turn, kept the advisor from opening - 362 times in the campaign's network games,
            # and the realm went on with the advances it knew many turns before (its space program never began)
            self._p.clear_for("the Science Advisor")
            if not self._p.can(Line.SCIENCE_ADVISOR):
                raise PlanRejected("the Science Advisor cannot be called in right now")
            self._p.do(Line.SCIENCE_ADVISOR)
            end = time.time() + 8                    # a loaded machine's game takes its time to draw it
            while time.time() < end and not any(w.title == _TITLE for w in self._p.windows()):
                time.sleep(0.05)
            self._p.client.settled(80, 2.0)          # ... and once the game has finished drawing it
        return self._window()

    def _close(self) -> None:
        w = next((w for w in self._p.windows() if w.title == _TITLE), None)
        if w is not None and self._p.dialog() is None:
            self._p.click_control(w, Line.CLOSE)
            self._p.wait_gone(w.hwnd)

    @staticmethod
    def _read(window: "GameWindow") -> tuple[str | None, int | None, list[str]]:
        researching: str | None = None
        turns: int | None = None
        advances: list[str] = []
        body = False
        for line in window.lines():
            if m := re.match(r"Researching:\s*(.*)", line):
                researching = m[1].strip() or None
            elif m := re.match(r"Discoveries Every (\d+) Turns", line):
                turns, body = int(m[1]), True
                continue
            elif body:
                advances += [a.strip() for a in line.split("  ") if a.strip()]
            if line.startswith(Line.RESEARCHING):
                body = True                           # without ongoing research the "Discoveries Every" line is missing
            elif _RULER_LINE.search(line) and not body:
                body = True                           # ... and with every advance known, "Researching" is too: the list
                                                      # follows the ruler's line ("Dictator Caesar: 4000 B.C.")
        return researching, turns, advances
