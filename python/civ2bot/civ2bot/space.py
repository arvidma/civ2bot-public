"""The space race: the spaceships as the game reports them (World → Spaceships).

The report is the spaceship picture - "R.S.S. Caesar (Roman)" over the ship - with the ship's figures typed out
beside it a letter at a time: the parts, the colonists, how well they are supported and powered, the mass, the fuel,
the flight time and the chance of success. Nothing of this is in a structure the game keeps for a window, so the
report is read from the drawn text.

The picture's buttons are drawn into it, not controls, in its bottom right corner: an OK alone - or, on our own ship
when it can fly, an OK and to its right a Launch, where the lone OK would be. So a click where the lone OK stands
launches a ship that is ready. Whether there is a Launch is seen as a player sees it, from the first letter on: the
button's face is red where the lone OK's is green (`launch_offered`, a pixel of the window); a face that is neither -
the picture under another window, or a pixel the bot server cannot read - says nothing. The report types itself a
letter at a time; a click on its OK finishes the typing, and a click on the typed report's OK closes it. A click where
the OK beside a Launch would be is safe whatever the picture shows - that OK, or bare picture where there is no
Launch (which moves the typing on) - so it is the click wherever the faces say nothing. The lone OK's place is clicked only where its face has been seen green, on another people's ship, which
never has a Launch, or where the report's text shows a component or module kind at 0 - a ship that cannot fly, whose
picture has no Launch (b827 s1 t442: the picture the game shows after a part is built, closed under load with a click
there after the safe one seemed not to take, launched a ship the bot had not chosen to). That last is what closes a
picture left under the map, where no face can be seen and a click beside the lone OK is bare picture that does not
bring it forward (h257a t445: twelve such clicks, the seat stopped); a ship that can fly closes there with the OK
beside its Launch. The picture takes no Escape. A launch shows the picture once more with "Estimated Arrival: A.D.
276" and an OK where the Launch was.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Mapping

from .logs import ActionKind, action
from .rulebook import ImprovementKey, People, Rulebook
from .client import Civ2Error
from .events import Year, year_of
from .plans import DecisionPending, PlanRejected
from .questions import SpaceshipPart
from .words import Line, Section

if TYPE_CHECKING:
    from .player import GameWindow, Player

#: "R.S.S. Caesar (Roman)": the people's initial, the ship's name (its leader) and the people's adjective
SPACESHIP_TITLE = re.compile(r"^(\w)\.S\.S\. (.+) \((.+)\)$")
#: the buttons drawn into the picture, their middles from the window's bottom right corner: the lone OK (or, on a ship
#: that can fly, the Launch), and the OK beside a Launch
SPACESHIP_OK = (55, 44)                     # the lone OK: 47 px wide, 562-609 in a 640-pixel picture
BESIDE_LAUNCH = (113, 44)                   # the OK beside a Launch: 504-551
LAUNCH = (46, 44)                           # the Launch: 564-625
LAUNCH_FACE = (46, 52)                      # a point on the Launch's face: red (0xB30000), where the lone OK is green
ARRIVAL = re.compile(r"Estimated Arrival:\s*(.+)$")
REPORT_DONE = Line.PROB_OF_SUCCESS            # the last line the report types
TYPING_CLICKS = 8                           # clicks at most to have the report typed to its end
CLOSE_TRIES = 4                             # safe clicks at most to close the typed report
_NUMBER = re.compile(r"-?[\d,]+(?:\.\d+)?")

# --- the physics of a ship (Civ2's rules, as the game's own reports confirm: 500 tons and no pair fly 28.0 years
# with Fusion Power, 37.5 without) ---
#: shields of each part (RULES.TXT: 8, 16, 32 x 10) and its mass in tons
PART_COST: Mapping[ImprovementKey, int] = {ImprovementKey.SS_STRUCTURAL: 80, ImprovementKey.SS_COMPONENT: 160,
                                           ImprovementKey.SS_MODULE: 320}
PART_MASS: Mapping[ImprovementKey, int] = {ImprovementKey.SS_STRUCTURAL: 100, ImprovementKey.SS_COMPONENT: 400,
                                           ImprovementKey.SS_MODULE: 1600}
#: the thrust F of 0 to 8 complete component pairs (a propulsion and a fuel component each)
THRUST = (100, 1100, 2100, 3100, 4100, 6100, 8100, 11100, 14100)
#: structurals the frame needs to join 1-4 module sets (rows: a habitation, a life support and a solar panel each)
#: and 1-8 component pairs (columns); a structural more only adds mass
FRAME_STRUCTURALS: Mapping[int, tuple[int, ...]] = {1: (15, 15, 15, 17, 21, 25, 29, 33),
                                                     2: (23, 23, 23, 23, 23, 25, 29, 33),
                                                     3: (31, 31, 31, 31, 31, 31, 31, 33),
                                                     4: (39, 39, 39, 39, 39, 39, 39, 39)}


def ship_mass(structurals: int, components: int, modules: int) -> int:
    """A ship's mass in tons: 100 a structural, 400 a component, 1600 a module."""
    return structurals * PART_MASS[ImprovementKey.SS_STRUCTURAL] + components * PART_MASS[ImprovementKey.SS_COMPONENT] \
        + modules * PART_MASS[ImprovementKey.SS_MODULE]


#: years of flight a ton per unit of thrust: a people that knows Fusion Power flies the faster (its report's fuel line
#: says "Fusion Powered!"); the reports of our matches' ships read 7.5 before that advance and 5.6 after it,
#: every seat of a match turning on the turn it learned Fusion Power (b100, b102, b123, b135, b097)
YEARS_PER_TON_FUSION = 5.6
YEARS_PER_TON_BARE = 7.5


def flight_years(mass: float, pairs: int, fusion: bool = True) -> float:
    """How long a ship of that mass flies with that many complete component pairs: mass x 5.6 / F(pairs) with
    Fusion Power, mass x 7.5 / F(pairs) without."""
    return mass * (YEARS_PER_TON_FUSION if fusion else YEARS_PER_TON_BARE) / THRUST[pairs]


def success_chance(habitation: int, life_support: int, solar_panels: int) -> float:
    """The chance the colonists arrive, 0..1: min(1, S/H) x min(1, 2P/(S+H)) with H habitation, S life support and P
    solar panel modules - whole sets keep it at 1."""
    if habitation <= 0:
        return 0.0
    return min(1.0, life_support / habitation) * min(1.0, 2 * solar_panels / (life_support + habitation))


@dataclass(frozen=True)
class Spaceship:
    """A spaceship as its report shows it."""
    people: People                          # whose ship: the title gives the people's adjective ("Roman")
    name: str                               # "Caesar"
    structurals: int
    propulsion: int                         # components of each kind
    fuel: int
    habitation: int                         # modules of each kind
    life_support: int
    solar_panels: int
    structure_incomplete: bool              # "Structural: 1*": a part is not yet joined to the frame
    population: int                         # colonists
    support: int                            # %: life support for the habitation
    energy: int                             # %: power for the modules
    mass: int                               # tons
    fuel_supply: int                        # %
    flight_years: float
    success: int                            # % chance of success
    lines: tuple[str, ...]                  # the report as read, for what the fields do not cover
    fusion_powered: bool = True             # "Fuel: 0% (Fusion Powered!)": its people knows Fusion Power, the ship
                                            # flies the faster (flight_years); a report read sets it, a ship made
                                            # otherwise counts as the faster

    @property
    def parts(self) -> int:
        return self.structurals + self.propulsion + self.fuel + self.habitation + self.life_support \
            + self.solar_panels

    @property
    def parts_by_kind(self) -> "Mapping[SpaceshipPart, int]":
        """The components and modules by kind, as `ChooseSpaceshipPart.built` counts them (the structurals are the
        frame, not a part of this kind)."""
        return {SpaceshipPart.PROPULSION: self.propulsion, SpaceshipPart.FUEL: self.fuel,
                SpaceshipPart.HABITATION: self.habitation, SpaceshipPart.LIFE_SUPPORT: self.life_support,
                SpaceshipPart.SOLAR_PANEL: self.solar_panels}


def spaceship_title(text: str) -> tuple[str, str] | None:
    """(people, ship's name) from the picture's title line, or None for any other text."""
    m = SPACESHIP_TITLE.match(text.strip())
    return (m[3], m[2]) if m else None


def _label_key(label: str) -> str:
    """A label as a key that holds whether or not the narrow letters were read: a game instance on an older shim
    loses an "i" or "l" typed within two pixels of the next letter ("Structura", "Habtaton")."""
    return "".join(c for c in label.lower() if c not in " il")


_LABELS = {_label_key(label): label for label in (
    "Structural", "Propulsion", "Fuel", "Habitation", "Life Support", "Solar Panel", "Population", "Support", "Energy",
    "Mass", "Flight Time", "Prob. of Success")}


def _typed(window: "GameWindow") -> bool:
    return any(line.startswith(REPORT_DONE) for line in window.lines())


#: the components and modules a ship needs one of each to fly: a Launch is drawn only when every one of them is there
_NEEDED = frozenset(_label_key(label) for label in ("Propulsion", "Fuel", "Habitation", "Life Support", "Solar Panel"))


def grounded(lines: "list[str] | tuple[str, ...]") -> bool:
    """Whether the report's text, as far as it is typed, already shows a ship that cannot fly: a component or module
    kind at 0 on a line the typing has moved past (the last line read may still be growing; the second Fuel line is
    the supply in per cent). Such a picture has no Launch, so its lone OK is safe to click whatever its face shows -
    the way to close it under the map, where the face cannot be seen (h257a t445)."""
    seen: set[str] = set()
    for line in list(lines)[1:-1]:
        label, colon, value = line.partition(":")
        key = _label_key(label)
        if not colon or key not in _NEEDED or key in seen:
            continue
        seen.add(key)
        if value.strip() == "0":
            return True
    return False


def launch_face(colour: int) -> bool | None:
    """What the face where the lone OK or the Launch stands shows (0xRRGGBB): True for the Launch's red (0xB30000),
    False for the lone OK's green (0x235737), None for anything else - a face not seen, which tells nothing."""
    r, g, b = colour >> 16, (colour >> 8) & 0xFF, colour & 0xFF
    if r >= 0x80 and g < 0x50 and b < 0x50:
        return True
    if g >= 0x40 and g > r + 0x18 and g > b + 0x10:
        return False
    return None


def _figure(value: str) -> float:
    m = _NUMBER.search(value)
    return float(m[0].replace(",", "")) if m else 0.0


def parse_report(title: str, lines: "list[str] | tuple[str, ...]", rules: Rulebook) -> Spaceship:
    """The report's lines ("Structural: 1*", "Mass: 0,500 tons", "Prob. of Success:  0%") as a Spaceship. The report
    names Fuel twice: the components first, then the supply in per cent."""
    seen = spaceship_title(title)
    if seen is None:
        raise Civ2Error(f"not a spaceship report: {title!r}")
    fields: dict[str, str] = {}
    for line in lines:
        label, colon, value = line.partition(":")
        if not colon:
            continue
        key = _LABELS.get(_label_key(label), " ".join(label.split()))
        if key == "Fuel" and "Fuel" in fields:
            key = "Fuel supply"
        fields.setdefault(key, value.strip())

    def whole(key: str) -> int:
        return int(_figure(fields.get(key, "0")))

    return Spaceship(
        people=rules.people_shown(seen[0]), name=seen[1],
        structurals=whole("Structural"), propulsion=whole("Propulsion"), fuel=whole("Fuel"),
        habitation=whole("Habitation"), life_support=whole("Life Support"), solar_panels=whole("Solar Panel"),
        structure_incomplete="*" in fields.get("Structural", ""),
        population=whole("Population"), support=whole("Support"), energy=whole("Energy"), mass=whole("Mass"),
        fuel_supply=whole("Fuel supply"), flight_years=_figure(fields.get("Flight Time", "0")),
        success=whole("Prob. of Success"), lines=tuple(lines),
        fusion_powered=_label_key(Line.FUSION_POWERED) in _label_key(fields.get("Fuel supply", "")))


class SpaceRace:
    """World → Spaceships: whose spaceships there are, and each one's report."""

    def __init__(self, player: "Player"):
        self._p = player

    def ships(self) -> tuple[People, ...]:
        """The peoples with a spaceship begun, in the game's order; empty before the race begins."""
        choice = self._open()
        if choice is None:
            return ()
        self._p.answer(button=Line.CANCEL)
        self._p.wait_dialog_gone()
        return tuple(self._p.rulebook.people_shown(name) for name in choice)

    def own(self) -> Spaceship | None:
        """Our own spaceship's report, or None while we have not begun one."""
        people = self._p.rulebook.people(self._p.view.me().leader)
        if people is None:
            raise Civ2Error("our people are not in the rules")
        listed = self.ships()
        return self.inspect(people) if people in listed else None

    @action(ActionKind.SPACESHIP_INSPECT)
    def inspect(self, people: People) -> Spaceship:
        """The report on one people's spaceship: opened, typed to its end, read and closed again - never launched."""
        window = self._report(people)
        ship = parse_report(window.lines()[0], window.lines()[1:], self._p.rulebook)
        self.dismiss(window)
        return ship

    @action(ActionKind.LAUNCH)
    def launch(self) -> Year:
        """Launches our spaceship (the Launch drawn beside the OK on our own report, when the ship can fly), and returns
        the year of arrival the game estimates ("Estimated Arrival: A.D. 276" → 276). Rejected where the report offers
        no Launch: the click then falls on the lone OK and only closes it."""
        people = self._p.rulebook.people(self._p.view.me().leader)
        if people is None:
            raise Civ2Error("our people are not in the rules")
        window = self._report(people)
        if self._launch_face(window) is False:
            self.dismiss(window)
            raise PlanRejected("our spaceship cannot be launched: the report offers no Launch")
        self._click(window, LAUNCH)                      # the Launch, where there is one; else the lone OK
        end = time.time() + 4
        while time.time() < end:
            shown = next((w for w in self._p.windows() if w.hwnd == window.hwnd), None)
            if shown is None:
                raise PlanRejected("our spaceship cannot be launched: the report offers no Launch")
            arrival = next((m[1].strip() for line in shown.lines() if (m := ARRIVAL.search(line))), None)
            if arrival is not None:
                self.dismiss(shown)
                year = year_of(arrival)
                if year is None:
                    raise Civ2Error(f"the launch's estimated arrival is not a year: {arrival!r}")
                return year
            time.sleep(0.2)
        raise Civ2Error("the launch showed no estimated arrival")

    def dismiss(self, window: "GameWindow") -> None:
        """Closes a spaceship picture without launching anything: the lone OK's place is clicked only where its face is
        seen green, on another people's ship, or where the report shows a ship that cannot fly (`grounded`); otherwise
        the safe place beside a Launch, until the picture is gone (the module's docstring has why)."""
        if any(ARRIVAL.search(line) for line in window.lines()):
            self._click(window, SPACESHIP_OK)            # the launch picture: its one OK stands where the Launch was
            self._p.wait_gone(window.hwnd, timeout=2)
            return
        window = self._typed_out(window)
        for _ in range(CLOSE_TRIES):
            lone = self._launch_face(window) is False or not self._ours(window) or grounded(window.lines())
            self._click(window, SPACESHIP_OK if lone else BESIDE_LAUNCH)
            if self._p.wait_gone(window.hwnd, timeout=2.0):
                return
            shown = next((w for w in self._p.windows() if w.hwnd == window.hwnd), None)
            if shown is None:
                return
            window = shown
        raise Civ2Error("the spaceship picture did not close with its OK (no click went where a Launch may stand)")

    # --- internal ------------------------------------------------------------------
    def _report(self, people: People) -> "GameWindow":
        """The people's spaceship report, open and typed to its end."""
        choice = self._open()
        row = next((name for name in choice or () if name in (people.plural, people.adjective)), None)
        if choice is None or row is None:
            if choice is not None:
                self._p.answer(button=Line.CANCEL)
                self._p.wait_dialog_gone()
            raise PlanRejected(f"no {people} spaceship: {list(choice or ())}")
        self._p.answer(option=row, button=Line.OK)
        return self._typed_out(self._picture())

    def launch_offered(self, window: "GameWindow") -> bool | None:
        """Whether the picture shows a Launch - its red face where the lone OK's is green; None where the face is
        neither, the bot server cannot say what a pixel shows, or the picture lies under another window (the colour
        there is that window's)."""
        if window.covered:
            return None
        try:
            colour = self._p.client.pixel(window.hwnd, window.rect[2] - LAUNCH_FACE[0], window.rect[3] - LAUNCH_FACE[1])
        except Civ2Error:
            return None
        return launch_face(colour)

    def _launch_face(self, window: "GameWindow", tries: int = 3) -> bool | None:
        """launch_offered, looked at again a moment later while it says nothing (a picture coming forward)."""
        for i in range(tries):
            seen = self.launch_offered(window)
            if seen is not None or i == tries - 1:
                return seen
            time.sleep(0.2)
            window = next((w for w in self._p.windows() if w.hwnd == window.hwnd), window)
        return None

    def _ours(self, window: "GameWindow") -> bool:
        """Whether the picture is our own ship's (only ours can carry a Launch); True where the title cannot tell."""
        seen = spaceship_title(window.lines()[0]) if window.lines() else None
        me = self._p.rulebook.people(self._p.view.me().leader)
        return seen is None or me is None or seen[0] in (me.adjective, me.plural)

    def _typed_out(self, window: "GameWindow") -> "GameWindow":
        """The report typed to its end: a click on its OK finishes the typing - the lone OK where its face is seen
        green, the OK beside the Launch where a Launch is seen; where the faces say nothing, the safe place beside a
        Launch (that OK, or bare picture that moves the typing on) - or the lone OK where the text typed so far shows
        a ship that cannot fly. Nothing is inferred from what a click did."""
        for _ in range(TYPING_CLICKS):
            window = self._still(window)
            if _typed(window):
                return window
            lone = self.launch_offered(window) is False or grounded(window.lines())
            self._click(window, SPACESHIP_OK if lone else BESIDE_LAUNCH)
            time.sleep(0.5)
            window = self._picture()
        window = self._still(window, timeout=10.0)
        if not _typed(window):
            raise Civ2Error(f"the spaceship report did not finish: {window.lines()}")
        return window

    def _open(self) -> list[str] | None:
        """World → Spaceships: the list to choose from, or None when "The space race has not yet begun!"."""
        if self._p.view.game().bloodlust:
            # the custom rule "Bloodlust (No spaceships allowed)": the World menu never offers Spaceships (b661's three
            # seats asked every turn from the Apollo Program on)
            raise PlanRejected("no spaceships under Bloodlust: the World menu does not offer Spaceships")
        self._p.clear_for("the spaceships' list")
        if not self._p.can(Line.SPACESHIPS):
            raise PlanRejected("Spaceships is not offered by the GUI right now")
        self._p.do(Line.SPACESHIPS)
        end = time.time() + 4
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section == Section.NOSPACESHIPS:
                self._p.answer()
                return None
            if d is not None and d.section == Section.SPACESHIPS:
                return list(d.options)
            if d is not None:
                # the game's own word first: "You must close the City Window before the game can proceed" (CITYMODAL1,
                # b669 s3 t332 and t342) - answered, the list is asked for again
                raise DecisionPending(f"the game asked {d.section} before the spaceships' list - answer it first")
            time.sleep(0.05)
        raise Civ2Error(f"World → Spaceships showed neither the list nor its absence: {self._p.dialog()}")

    def _picture(self, timeout: float = 4.0) -> "GameWindow":
        end = time.time() + timeout
        while True:
            window = next((w for w in self._p.windows() if w.kind == "other" and w.lines()
                           and spaceship_title(w.lines()[0]) is not None), None)
            if window is not None:
                return window
            if time.time() >= end:
                raise Civ2Error("the spaceship report did not appear")
            time.sleep(0.1)

    def _still(self, window: "GameWindow", quiet: float = 0.6, timeout: float = 5.0) -> "GameWindow":
        """The report once its text has stopped growing for a moment (or is done). Under another window its text grows
        no further: a click finishes it."""
        if window.covered:
            return window
        end, seen, since = time.time() + timeout, window.lines(), time.time()
        while time.time() < end and not _typed(window):
            time.sleep(0.15)
            window = self._picture()
            if window.lines() != seen:
                seen, since = window.lines(), time.time()
            elif time.time() - since >= quiet:
                break
        return window

    def _click(self, window: "GameWindow", button: tuple[int, int]) -> None:
        self._p.click_in(window, window.rect[2] - button[0], window.rect[3] - button[1])
