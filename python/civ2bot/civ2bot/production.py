"""The city's build: what is being built, what can be chosen, and purchases.

Changing the build and buying cannot be undone without cost, so there is no `evaluate()` here.
The price of a purchase, however, can be asked for without buying (`Foreman.price()`), since
the game shows it before you confirm.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .logs import ActionKind, action
from .client import Civ2Error, QuestionPending, StaleDialog
from .plans import NotAffordable, PlanRejected, PriceAboveLimit, Progress, StaleSnapshot
from .rulebook import Buildable, ImprovementKey, ImprovementType, Rulebook, UnitType
from .world import CityRef, Position, Town
from .words import Line, Phrase, Section

if TYPE_CHECKING:
    from .player import CityScreen, Dialog, Player
    from .raw import City


SPACESHIP_PARTS = frozenset({ImprovementKey.SS_STRUCTURAL, ImprovementKey.SS_COMPONENT, ImprovementKey.SS_MODULE})


def estimated_price(remaining: int, stored: int, wonder: bool = False, unit: bool = False) -> int:
    """What the game asks for the missing shields of a build, as the price `Foreman.price` reads would come out: two
    gold a shield for an improvement, four for a wonder or a spaceship part (an SS Structural of 80 shields, none
    in, costs 640), and for a unit twice the shields plus a twentieth of their square; twice that again for an empty
    box. (Measured: a Library with 56 shields missing cost 112, a wonder with 13 missing 52.) For planning only: the
    price paid is the one the game shows."""
    price = 2 * remaining + remaining * remaining // 20 if unit else (4 if wonder else 2) * remaining
    return price * (2 if stored <= 0 else 1)


def unit_price(shields: int) -> int:
    """A unit of `shields` bought in a city that has put a turn's shields into it, all of its shields counted."""
    return estimated_price(shields, 1, unit=True)


def build_category(item: Buildable) -> str:
    """The game's kinds of build, between which a change loses half the box: units, improvements, wonders - and the
    spaceship parts count with the wonders, not the improvements (game-internals, "The city screen": a wonder changed
    for a part or back loses nothing, 83 of 83 in b5xx-b8xx's build records)."""
    if isinstance(item, UnitType):
        return "unit"
    return "wonder" if item.key in SPACESHIP_PARTS or item.is_wonder else "improvement"


@dataclass(frozen=True)
class BuildOption:
    item: Buildable
    turns: int | None                            # the game's estimate, if shown
    detail: str                                  # the whole line, e.g. "(8 Turns)" or "(2 Turns, ADM: 3/2/1 HP: 1/1)"
    ended: bool = False                          # a wonder the list marks with a star: an advance somebody knows has ended
                                                 # its effect. It can be built all the same, and counts in the score


@dataclass(frozen=True)
class Production:
    city: Town                                   # the city, its tile in `position` too
    position: Position                           # ... and its tile, which the plan acts on (world.CityRef)
    building: Buildable
    shields_stored: int
    options: tuple[BuildOption, ...]             # empty if the list was not read (see Foreman.inspect)
    turn: int

    def option(self, item: Buildable) -> BuildOption | None:
        return next((o for o in self.options if o.item == item), None)


@dataclass(frozen=True)
class PurchaseOffer:
    item: Buildable | None                       # None: the offer named something the rules do not hold
    cost: int
    treasury: int

    @property
    def affordable(self) -> bool:
        return self.cost <= self.treasury


@dataclass(frozen=True)
class SaleOffer:
    """The game's offer for a building: "Do you want to sell your Colosseum for 100 gold?" """
    city: Town
    item: ImprovementType
    price: int


@dataclass(frozen=True)
class ChangeBuild:
    item: Buildable


@dataclass(frozen=True)
class Buy:
    """Buy what is being built outright, for at most `at_most` gold (None = whatever it costs)."""
    at_most: int | None = None


Step = ChangeBuild | Buy


class ProductionPlan:
    def __init__(self, production: Production):
        self.production = production
        self.steps: list[Step] = []

    def change(self, item: Buildable) -> "ProductionPlan":
        self.steps.append(ChangeBuild(item))
        return self

    def buy(self, at_most: int | None = None) -> "ProductionPlan":
        self.steps.append(Buy(at_most))
        return self

    @property
    def problems(self) -> tuple[str, ...]:
        out = []
        for s in self.steps:
            if isinstance(s, ChangeBuild) and self.production.options and not self.production.option(s.item):
                out.append(f"{self.production.city} cannot build {s.item} now")
        return tuple(out)

    def __repr__(self) -> str:
        return f"ProductionPlan({self.production.city}: {', '.join(map(str, self.steps)) or 'no steps'})"


ENDED_MARK = "*"                     # what the build list writes before a wonder whose effect has ended


def _label(line: str) -> str:
    """The name in a build list's row ("Library|(8 Turns)"), without the star of a wonder that has ended ("*Oracle |(9 Turns)")."""
    return line.partition("|")[0].strip().removeprefix(ENDED_MARK).strip()


def _option(line: str, rules: Rulebook) -> BuildOption | None:
    """A build list's row; None for a name the rules do not hold."""
    name, _, detail = line.partition("|")
    item = rules.buildable_named(_label(line))
    m = re.search(r"(\d+) Turns?", detail)
    return BuildOption(item, int(m.group(1)) if m else None, detail.strip(), name.strip().startswith(ENDED_MARK)) \
        if item is not None else None


WARNING_WAIT = 2.0                   # seconds a warning after a change of build may take to appear


def _offer(d: Dialog, rules: Rulebook) -> PurchaseOffer:
    """The price the Buy dialog (COMPLETE1) asks: "... complete Temple: 120 gold ... Treasury: 300"."""
    text = " ".join(d.text)
    cost, treasury = re.search(r"(\d+) gold", text), re.search(r"Treasury: (\d+)", text)
    item = re.search(r"complete (.+?):", text)
    return PurchaseOffer(rules.buildable_named(item.group(1)) if item else None, int(cost.group(1)) if cost else 0,
                         int(treasury.group(1)) if treasury else 0)


# --- why a production plan stopped (Progress.why) -----------------------------------------------------------------------
@dataclass(frozen=True)
class NotInBuildList:
    """The item is not in the city's build list right now (not known, not allowed here, or already built)."""
    item: Buildable

    def __str__(self) -> str:
        return f"{self.item} is not in the build list"


@dataclass(frozen=True)
class CannotBuy:
    """The build cannot be bought now (the game greys Buy: nothing is being built, or it was bought this turn)."""

    def __str__(self) -> str:
        return "the build cannot be bought now"


@dataclass(frozen=True)
class WrongBuild:
    """The change did not take: the city builds something else than the plan asked."""
    building: Buildable | None
    wanted: Buildable

    def __str__(self) -> str:
        return f"the city is building {self.building}, not {self.wanted}"


ProductionStop = NotInBuildList | CannotBuy | WrongBuild | PriceAboveLimit | NotAffordable


class Foreman:
    """Reads and controls the cities' builds through the city window (Change / Buy)."""

    def __init__(self, player: "Player"):
        self._p = player

    def _open(self, city: CityRef) -> tuple[Position, "CityScreen"]:
        """Opens the city's window unless it shows the city already; the city's tile and the window as found - its
        buttons pressed without looking for it again (`Player.city_button`)."""
        target, screen = self._p.city_shown(city)        # refuses a name two of our cities share
        here = Position(target.x, target.y)
        if not (screen and screen.city and screen.city.index == target.index):
            if screen:
                self._p.turn.close_city()            # waits until the window is gone
            screen = self._p.open_city(here)
        return here, screen

    def _city(self) -> "City":
        screen = self._p.city_screen()
        if screen is None or screen.city is None:
            raise Civ2Error("the city window is not open")
        return screen.city

    @action(ActionKind.BUILD_INSPECT)
    def inspect(self, city: CityRef, with_options: bool = True) -> Production:
        """Reads the city's build. `with_options` opens the build list (Change), reads it and closes without changing."""
        here, screen = self._open(city)
        if screen.city is not None:
            raw = screen.city
        else:
            # the window that looked open was closing (a notice about the city had just been answered): open it anew
            screen = self._p.open_city(here)
            raw = self._city() if screen.city is None else screen.city
        rules = self._p.rulebook
        building = rules.build_of(raw.building)
        options: tuple[BuildOption, ...] = ()
        if with_options:
            self._p.city_button(Line.CHANGE, screen)
            d = self._p._wait_dialog(Section.PRODUCTION)
            options = tuple(o for line in d.options if (o := _option(line, rules)) is not None)
            listed = 0 <= d.selected < len(d.options) and rules.buildable_named(_label(d.options[d.selected])) == building
            self._p.answer(button=Line.OK)              # the preselection is what is already being built: no change
                                                     # (answer() returns once the dialog is gone)
            if not listed:
                # A build the list no longer offers (a Temple the city has already) is not preselected, and OK takes
                # the first row - the list has no Cancel. What the city builds now is read again: the build as it is.
                # The game warns only where shields would be lost - a change of category with shields in the box -
                # and only then is the warning waited for (WARNING_WAIT, two seconds a city, a twentieth of a turn)
                first = options[0].item if options else None
                if raw.build_progress > 0 and (first is None or build_category(first) != build_category(building)):
                    self._keep(building)
                raw = self._city()
                building = rules.build_of(raw.building)
        game = self._p.view.game()
        return Production(Town(raw.name, here, game.my_civ), here, building, raw.build_progress, options, game.turn)

    def _keep(self, building: Buildable) -> None:
        """The list has no Cancel, and a build that is no longer in it (a wonder completed elsewhere, an improvement
        the city already has) is not preselected: OK takes the first row instead. A change of category asks first
        (PRODCHANGE), and "Continue producing" leaves the build as it was, as a human would answer."""
        end = time.time() + WARNING_WAIT
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section == Section.PRODCHANGE:
                keep = next((o for o in d.options if o.startswith(Phrase.CONTINUE_PRODUCING)), None)
                self._p.answer(option=keep, button=d.buttons[0])
                self._p.wait_dialog_gone()
                return
            if d is not None and d.section != "-":
                return                                   # something else asks: not ours to answer
            time.sleep(0.05)

    @action(ActionKind.PRICE)
    def price(self, city: CityRef) -> PurchaseOffer | None:
        """Asks what it costs to buy the build outright – without buying. None if it cannot be bought now."""
        _, screen = self._open(city)
        self._p.city_button(Line.BUY, screen)
        d: Dialog | None
        try:
            d = self._p._wait_dialog(Section.COMPLETE1, timeout=2)
        except QuestionPending:
            raise                                    # the game's own question: the caller answers it
        except Exception:                            # noqa: BLE001 – another dialog (e.g. already bought this turn)
            d = self._p.dialog()
            if d:
                self._p.answer(button=d.buttons[0])
            return None
        offer = _offer(d, self._p.rulebook)
        self._p.answer(option=Line.NEVER_MIND)
        return offer

    @action(ActionKind.SALE_OFFER)
    def sale_offer(self, city: CityRef, improvement: ImprovementType) -> SaleOffer | None:
        """Asks what a building yields when sold – without selling. None if it cannot be sold (the palace,
        wonders, or something already sold in the city this turn)."""
        offer = self._ask_to_sell(city, improvement)
        if offer is not None:
            self._p.answer(option=Line.NEVER_MIND)
            self._p.wait_dialog_gone()
        return offer

    @action(ActionKind.SELL)
    def sell(self, city: CityRef, improvement: ImprovementType, at_least: int | None = None) -> SaleOffer:
        """Sells the building (click on the row → "Sell it."). Rejected if the offer is lower than `at_least`."""
        offer = self._ask_to_sell(city, improvement)
        if offer is None:
            raise PlanRejected(f"{improvement} in {self._p.own_city(city).name} cannot be sold now")
        if at_least is not None and offer.price < at_least:
            self._p.answer(option=Line.NEVER_MIND)
            raise PlanRejected(f"the offer of {offer.price} gold is lower than the limit {at_least}")
        self._p.answer(option=Line.SELL_IT)
        self._p.wait_dialog_gone()
        return offer

    def _ask_to_sell(self, city: CityRef, improvement: ImprovementType) -> SaleOffer | None:
        here, _ = self._open(city)
        self._p.cities.click_improvement(here, improvement)
        end = time.time() + 3
        d = self._p.dialog()
        while d is None and time.time() < end:
            time.sleep(0.05)
            d = self._p.dialog()
        if d is not None and d.section == Section.HOCKTHIS:
            price = re.search(r"for (\d+) gold", " ".join(d.text))
            return SaleOffer(Town(self._city().name, here, self._p.view.game().my_civ), improvement,
                             int(price.group(1)) if price else 0)
        if d is not None:                            # CANTHOCKTHIS etc.: the game explains why it is not possible
            self._p.answer(button=d.buttons[0])
            self._p.wait_dialog_gone()
        return None

    def plan(self, city: CityRef) -> ProductionPlan:
        return ProductionPlan(self.inspect(city))


    @action(ActionKind.BUILD)
    def commit(self, plan: ProductionPlan) -> Progress[Production, Step]:
        if plan.problems:
            raise PlanRejected("; ".join(plan.problems))
        city = plan.production.position
        now = self.inspect(city, with_options=False)
        if now.building != plan.production.building:
            raise StaleSnapshot(f"{now.city} is no longer building {plan.production.building}")
        applied: list[Step] = []
        for step in plan.steps:
            why = self._apply(city, step)
            if why:
                return Progress(tuple(applied), step, str(why), self.inspect(city, with_options=False), why=why,
                                remaining=tuple(plan.steps[len(applied):]))
            applied.append(step)
        return Progress(tuple(applied), None, None, self.inspect(city, with_options=False))

    def _apply(self, city: Position, step: Step) -> "ProductionStop | None":
        _, screen = self._open(city)
        if isinstance(step, ChangeBuild):
            self._p.city_button(Line.CHANGE, screen)
            d: Dialog | None
            d = self._p._wait_dialog(Section.PRODUCTION)
            rules = self._p.rulebook
            row = next((i for i, o in enumerate(d.options) if rules.buildable_named(_label(o)) == step.item), None)
            if row is None:
                self._p.answer(button=Line.OK)
                return NotInBuildList(step.item)
            self._p.answer(option=row)
            # the game may warn about the shields lost on a change of category (PRODCHANGE), and it takes its time
            # about it: the window is watched until it shows the new build, and any warning on the way is answered
            end = time.time() + WARNING_WAIT
            built: Buildable | None = None
            while time.time() < end:
                d = self._p.dialog()
                if d is not None and d.section != "-":
                    try:
                        self._p.answer(button=d.buttons[0])
                    except StaleDialog:
                        pass                          # it closed by itself between the look and the click
                    continue
                built = rules.build_of(self._city().building)
                if built == step.item:
                    break
                time.sleep(0.05)
            return None if built == step.item else WrongBuild(built, step.item)
        # one look at the offer: bought at once where the price is within the limit, declined where it is not
        self._p.city_button(Line.BUY, screen)
        try:
            d = self._p._wait_dialog(Section.COMPLETE1, timeout=2)
        except QuestionPending:
            raise
        except Civ2Error:
            other = self._p.dialog()                  # e.g. already bought this turn
            if other:
                self._p.answer(button=other.buttons[0])
            return CannotBuy()
        offer = _offer(d, self._p.rulebook)
        refusal: ProductionStop | None = PriceAboveLimit(offer.cost, step.at_most) \
            if step.at_most is not None and offer.cost > step.at_most else \
            NotAffordable(offer.cost, offer.treasury) if not offer.affordable else None
        self._p.answer(option="Never mind." if refusal else "Complete it.")
        self._p.wait_dialog_gone()
        return refusal
