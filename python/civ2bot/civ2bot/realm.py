"""The realm: treasury, government and the split between taxes, science and luxuries.

The rates are reversible: `evaluate()` drags the sliders in the tax window, reads what the game then shows
(income, cost, rate of discoveries), puts them back and closes. `commit()` keeps the change.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from .logs import ActionKind, action
from .screen import ControlKind
from .rulebook import Advance
from .client import Civ2Error
from .plans import DecisionPending, Outcome, PlanRejected, StaleSnapshot
from .world import Government
from .words import Line, Section

if TYPE_CHECKING:
    from .player import GameWindow, Player


@dataclass(frozen=True)
class Rates:
    """Percentages, in steps of ten, summing to 100."""
    taxes: int
    science: int
    luxuries: int

    def problems(self, maximum: int | None = None) -> tuple[str, ...]:
        out = []
        values = (self.taxes, self.science, self.luxuries)
        if sum(values) != 100:
            out.append(f"the rates sum to {sum(values)} %, not 100 %")
        if any(v % 10 or v < 0 for v in values):
            out.append("the rates must be non-negative multiples of 10")
        if maximum is not None and any(v > maximum for v in values):
            out.append(f"the government allows at most {maximum} % per rate")
        return tuple(out)


@dataclass(frozen=True)
class Budget:
    """The tax window as read: the rates and what they yield."""
    rates: Rates
    maximum_rate: int
    government: Government | None        # None = a scenario has renamed the government; Realm.government applies then
    income: int
    cost: int
    discovery_turns: int | None          # None = no research in progress

    @property
    def net(self) -> int:
        return self.income - self.cost


@dataclass(frozen=True)
class Realm:
    gold: int
    government: Government
    rates: Rates
    advances: int
    researching: Advance | None
    turn: int


class RatesPlan:
    """Desired rates against a budget that has been read. Pure data structure."""

    def __init__(self, budget: Budget):
        self.budget = budget
        self.target: Rates = budget.rates

    def set(self, taxes: int, science: int, luxuries: int) -> "RatesPlan":
        self.target = Rates(taxes, science, luxuries)
        return self

    @property
    def problems(self) -> tuple[str, ...]:
        return self.target.problems(self.budget.maximum_rate)

    def __repr__(self) -> str:
        return f"RatesPlan({self.budget.rates} → {self.target})"


TAX_WINDOW_REDRAW = 1.5     # seconds the tax window opened may stand without its "Taxes:" line before it is read as gone


class Treasurer:
    """Reads the realm's state and changes the rates through the tax window (Kingdom → Tax Rate)."""

    def __init__(self, player: "Player"):
        self._p = player
        self._hwnd: int | None = None        # the tax window this treasurer opened and has not closed yet

    def inspect(self) -> Realm:
        me, g = self._p.view.me(), self._p.view.game()
        lux = 100 - 10 * (me.tax_rate + me.science_rate)
        return Realm(me.gold, Government.from_label(me.government_name) or Government.ANARCHY, Rates(me.tax_rate * 10, me.science_rate * 10, lux), me.techs,
                     self._p.rulebook.advance(me.researching), g.turn)

    @action(ActionKind.REVOLUTION)
    def start_revolution(self) -> None:
        """Kingdom → REVOLUTION → Yes. Irreversible: the realm goes into anarchy for a couple of turns, then the game asks
        for a new government (a `Decision` with the topic PICKGOVT and the governments we know as options)."""
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision – answer it first")
        if not self._p.can(Section.REVOLUTION):
            raise PlanRejected("revolution is not offered by the GUI right now (already anarchy, or not our turn)")
        self._p.do(Section.REVOLUTION)
        self._p._wait_dialog(Section.REVOLUTION)
        self._p.answer(option=Line.YES)
        try:
            self._p._wait_dialog(Section.STARTREV, timeout=3)      # "The Spanish are revolting!"
            self._p.answer(button=Line.OK)
        except Civ2Error:
            pass

    # --- the tax window ---------------------------------------------------------
    def _window(self) -> "GameWindow | None":
        """The tax window, known by its "Taxes:" line - or, while that line is not among its texts (the window being
        redrawn after a slider's move), by the window this treasurer opened, as long as it stands: b728 t479 took
        the window for closed between two drags, opened a second over it from the menu, and the first, its modal
        loop gone with the second's, never closed again (its OK no longer answers; the seat stood for good)."""
        end = time.time() + TAX_WINDOW_REDRAW
        while True:
            windows = self._p.windows()
            w = next((w for w in windows
                      if w.kind == "other" and any(e["text"].startswith(Line.TAXES) for e in w.texts)), None)
            if w is not None:
                self._hwnd = w.hwnd
                return w
            if self._hwnd is None:
                return None
            standing = next((w for w in windows if w.hwnd == self._hwnd), None)
            if time.time() >= end:
                if standing is None:
                    self._hwnd = None
                return standing
            time.sleep(0.05)

    def _open(self) -> "GameWindow":
        """Kingdom → Tax Rate. A question of the game's standing, or come up instead of the window (the turn's
        notices - WELOVEKING, FAMINE1, DISORDER - while b685 s2's democracy fell at t337, and the window never
        opened): DecisionPending, to be answered first and the window asked for again."""
        w = self._window()
        if w is None:
            self._p.clear_for("the tax window")
            self._p.do(Line.TAX_RATE)
            end = time.time() + 5
            while w is None and time.time() < end:
                time.sleep(0.05)
                w = self._window()
                if w is None and (d := self._p.dialog()) is not None:
                    raise DecisionPending(f"the game asked {d.section} before the tax window opened - answer it first")
        if w is None:
            raise Civ2Error("the tax window did not open")
        if not any(e["text"].startswith(Line.TAXES) for e in w.texts):
            raise Civ2Error("the tax window stands, but its figures are not drawn")
        return w

    def _close(self) -> None:
        w = self._window()
        self._hwnd = None
        if w:
            self._p.click_control(w, Line.OK)
            end = time.time() + 5
            while self._window() is not None and time.time() < end:
                time.sleep(0.05)

    @staticmethod
    def _read(w: "GameWindow") -> Budget:
        text = "\n".join(e["text"] for e in w.texts)
        def num(pattern: str) -> int | None:
            m = re.search(pattern, text)
            return int(m.group(1)) if m else None
        gov = re.search(r"Government: (\w+)", text)
        return Budget(Rates(num(r"Taxes: (\d+)%") or 0, num(r"Science: (\d+)%") or 0, num(r"Luxuries: (\d+)%") or 0),
                      num(r"Maximum Rate: (\d+)%") or 100, Government.from_label(gov.group(1)) if gov else None,
                      num(r"Total Income: (-?\d+)") or 0, num(r"Total Cost: (-?\d+)") or 0,
                      num(r"Discoveries: (\d+) Turns?"))

    def _drag(self, target: Rates) -> Budget:
        for _ in range(3):                           # the sliders affect each other: repeat until it matches
            w = self._open()
            now = self._read(w)
            if now.rates == target:
                return now
            bars = dict(zip(("taxes", "science", "luxuries"),
                            sorted((c for c in w.controls if c.kind is ControlKind.SCROLLBAR), key=lambda c: c.rect[1])))
            for name in sorted(bars, key=lambda n: getattr(target, n) - getattr(now.rates, n)):   # lower first
                self._p.scroll(bars[name], getattr(target, name) // 10)
        return self._read(self._open())

    def budget(self) -> Budget:
        """Opens the tax window, reads it and closes without changing anything."""
        b = self._read(self._open())
        self._close()
        return b

    def plan(self) -> RatesPlan:
        return RatesPlan(self.budget())

    def _run(self, plan: RatesPlan, keep: bool) -> Outcome[Budget]:
        if plan.problems:
            raise PlanRejected("; ".join(plan.problems))
        before = self._read(self._open())
        if before.rates != plan.budget.rates:
            self._close()
            raise StaleSnapshot("the rates changed after the plan was made; read again")
        after = self._drag(plan.target)
        ok = after.rates == plan.target
        if not ok or not keep:
            self._drag(before.rates)
        self._close()
        if not ok:
            raise PlanRejected(f"the game did not accept {plan.target} (got {after.rates}); the rates are restored")
        return Outcome(before, after, committed=keep)

    @action(ActionKind.RATES_EVALUATE)
    def evaluate(self, plan: RatesPlan) -> Outcome[Budget]:
        """Tries the rates in the tax window, reads income/cost/discovery rate and puts them back."""
        return self._run(plan, keep=False)

    @action(ActionKind.RATES_EVALUATE)
    def evaluate_each(self, plan: RatesPlan, targets: Sequence[Rates]) -> tuple[Outcome[Budget] | None, ...]:
        """Tries each of `targets` in turn in one open tax window - as a player drags the sliders through the options
        and reads the figures each time - and puts the rates back once at the end. The same figures as `evaluate` of
        each target; one window opened and one restoring drag instead of one per option (a rates review tried nine
        options at ~1.8 s each). An option the game does not accept (or that the plan's `problems` rule out) gives
        None in its place."""
        before = self._read(self._open())
        if before.rates != plan.budget.rates:
            self._close()
            raise StaleSnapshot("the rates changed after the plan was made; read again")
        out: list[Outcome[Budget] | None] = []
        try:
            for target in targets:
                if target.problems(before.maximum_rate):
                    out.append(None)
                    continue
                after = self._drag(target)
                out.append(Outcome(before, after, committed=False) if after.rates == target else None)
        finally:
            self._drag(before.rates)
            self._close()
        return tuple(out)

    @action(ActionKind.RATES)
    def commit(self, plan: RatesPlan) -> Outcome[Budget]:
        return self._run(plan, keep=True)
