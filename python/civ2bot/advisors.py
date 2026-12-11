"""The advisors as typed reports: City Status (F1), Defense Minister (F2) and Trade Advisor (F5).

The advisors' windows have no structure in the game's memory; the reports are built from the text that is drawn,
column by column. The lists are longer than the window: every report pages through the whole list with the
scrollbar and then closes the window. That costs a good second per page – read a report when it is needed, not
every move.

(The Foreign Minister lives in diplomacy.py and the Science Advisor in science.py. The Attitude Advisor shows only
faces, no text, and is therefore absent here; a city's mood is in CityDetail.citizens.)
"""
from __future__ import annotations

import re
from enum import Enum
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Iterator

from .logs import ActionKind, action
from .screen import ControlKind
from .rulebook import Buildable, ImprovementType, People, Rulebook, UnitType
from .client import Civ2Error, QuestionPending
from .world import AnyGood, Town, TownLookup, good_of
from .plans import DecisionPending, PlanRejected
from .words import Fit, Line, Section, game_words

if TYPE_CHECKING:
    from .client import ScreenText
    from .player import Dialog, GameWindow, Player

_NAME_COLUMN, _ROW_HEIGHT, _FIRST_ROW_Y = 148, 15, 80


@dataclass(frozen=True)
class CityStatus:
    """A row in City Status."""
    city: Town
    size: int | None
    food: int                                     # the three numbers after the name: food, shields, trade
    shields: int
    trade: int
    building: Buildable | None                    # None: a name the rules do not hold
    shields_stored: int | None                    # "(45/600)"
    shields_needed: int | None


@dataclass(frozen=True)
class UnitTypeStatus:
    """A row at the Defense Minister: a unit type we have or are building."""
    kind: UnitType
    attack: int
    defense: int
    moves: int
    hit_points: int
    firepower: int
    active: int
    in_production: int


@dataclass(frozen=True)
class CityTrade:
    city: Town
    size: int | None
    taxes: int                                    # the column with the coin
    science: int                                  # the column with the flask


@dataclass(frozen=True)
class Maintenance:
    """ "48 Barracks (Cost: 144)" – number of buildings of one kind and what they cost per turn together."""
    building: ImprovementType
    count: int
    cost: int


@dataclass(frozen=True)
class TradeReport:
    cities: tuple[CityTrade, ...]
    maintenance: tuple[Maintenance, ...]
    total_cost: int | None
    total_income: int | None
    total_science: int | None
    discovery_turns: int | None


@dataclass(frozen=True)
class AdvisorPage:
    """An advisor or report window as text: all pages, line by line, as they stand on the screen."""
    title: str
    lines: tuple[str, ...]


@game_words(Fit.LINE)
class Measure(Enum):
    """The Demographics report's measures (LABELS.TXT)."""
    APPROVAL_RATING = "Approval Rating"
    POPULATION = "Population"
    GNP = "GNP"
    MFG_GOODS = "Mfg. Goods"
    LAND_AREA = "Land Area"
    LITERACY = "Literacy"
    DISEASE = "Disease"
    POLLUTION = "Pollution"
    LIFE_EXPECTANCY = "Life Expectancy"
    FAMILY_SIZE = "Family Size"
    MILITARY_SERVICE = "Military Service"
    ANNUAL_INCOME = "Annual Income"
    PRODUCTIVITY = "Productivity"


@dataclass(frozen=True)
class Demographic:
    """ "Literacy:  32%  2nd  (Romans: 40%)": the measure, its figure in the measure's own unit (percent, citizens,
    square miles, years ...), and where we stand among the civilizations (1 = first; every living civilization
    counts, met or not). The best other people and its figure are on the line only with an embassy with them, or
    with Marco Polo's Embassy or the United Nations (game-internals "The Demographics"): the leader where we are
    behind, the runner-up where we lead."""
    measure: Measure
    value: float | None
    rank: int | None
    best_other: People | None = None
    best_other_value: float | None = None


_FIGURE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_BEST_OTHER = re.compile(r"\((.+?):\s*(.*)\)$")


def _figure(text: str) -> float | None:
    found = _FIGURE.search(text)
    return float(found[0].replace(",", "")) if found else None


def demographics_of(lines: Iterable[str], rules: Rulebook) -> tuple[Demographic, ...]:
    """The Demographics page's lines as its rows: "Literacy:  32%  2nd", with "(Romans: 40%)" after it where the
    best other people is shown."""
    out = []
    for line in lines:
        r = re.split(r"\s{2,}", line.strip())
        measure = next((m for m in Measure if len(r) in (3, 4) and r[0].rstrip(":") == m.value), None)
        if measure is None:
            continue
        rank = re.match(r"(\d+)", r[2])
        best = _BEST_OTHER.match(r[3]) if len(r) == 4 else None
        out.append(Demographic(measure, _figure(r[1]), int(rank[1]) if rank else None,
                               rules.people_shown(best[1]) if best else None, _figure(best[2]) if best else None))
    return tuple(out)


@game_words(Fit.PHRASE)
class ScoreItem(Enum):
    """The Civilization Score's parts (LABELS.TXT; Future Technology is the rules' advance, counted)."""
    CITIZENS = "Citizens"                         # "Roman Citizens (181)"
    ACHIEVEMENTS = "Achievements"                 # "Roman Achievements (60)": the wonders
    SPACESHIP = "Spaceship"                       # "Spaceship: (+N)", or "Spaceship: (100 possible)" while in flight
    PEACE = "Peace"
    POLLUTION = "Pollution"
    FUTURE_TECHNOLOGY = "Future Technology"
    BARBARIANS = "Barbarians"
    BONUS = "Bonus Score"


@dataclass(frozen=True)
class ScorePart:
    item: ScoreItem
    points: int


@dataclass(frozen=True)
class CivilizationScore:
    """World → Civilization Score (and the closing score, the same page): the parts as the page lists them, our
    wonders by name between the citizens and the achievements, the spaceship's points while it is in flight
    ("Spaceship: (100 possible)") and the total."""
    parts: tuple[ScorePart, ...]
    wonders: tuple[ImprovementType, ...]
    total: int | None
    spaceship_possible: int | None = None

    def points(self, item: ScoreItem) -> int | None:
        return next((p.points for p in self.parts if p.item is item), None)


_SCORE_PART = re.compile(r"([A-Za-z][A-Za-z ]*?):? \(([+-]?\d+)( possible)?\)")


SCROLL_TOP = 0xFFFF                            # the farthest position a SCROLL takes (a WORD in WM_VSCROLL's wParam)


def scroll_stops(low: int, high: int, per_page: int) -> tuple[int, ...]:
    """The positions a window's scrollbar is dragged to, a page at a time after the first page, within what SCROLL
    takes: a bar whose range reads outside 0..SCROLL_TOP or upside down (SBM_GETRANGE on the Wonders window's bar on
    24 seats since b249 - the SCROLL was refused as "usage: SCROLL" and the read lost that turn) is not scrolled."""
    if not 0 <= low <= high <= SCROLL_TOP:
        return ()
    return tuple(range(low + per_page, high + 1, per_page))


def score_of(lines: "Iterable[str]", rules: Rulebook | None = None) -> CivilizationScore:
    """The score page's lines (`AdvisorPage.lines`, `FinalScore.lines`) as a CivilizationScore. The first line - the
    ruler, the people and the year - is the page's heading; a label the API does not name is left out. The wonders
    are the rules' (none without `rules`: the closing score is read with the game unloaded)."""
    parts: list[ScorePart] = []
    wonders: list[ImprovementType] = []
    total = possible = None
    among_wonders = False
    for line in lines:
        if m := re.match(r"\s*Total Score: (-?\d+)", line):
            total = int(m[1])
            continue
        found = list(_SCORE_PART.finditer(line))
        for f in found:
            label = f[1].strip()
            item = next((i for i in ScoreItem if label == i.value or label.endswith(" " + i.value)), None)
            if item is ScoreItem.SPACESHIP and f[3]:
                possible = int(f[2])
            elif item is not None:
                parts.append(ScorePart(item, int(f[2])))
            among_wonders = item is ScoreItem.CITIZENS
        if not found and among_wonders and rules is not None:
            wonders += [w for w in (rules.improvement_type(n) or rules.improvement_type(n.removeprefix("The "))
                                    for n in re.split(r"\s{2,}", line.strip()) if n) if w is not None]
    return CivilizationScore(tuple(parts), tuple(wonders), total, possible)


@dataclass(frozen=True)
class TopCity:
    rank: int
    city: Town
    people: People
    size: int | None


@dataclass(frozen=True)
class Wonder:
    """A wonder of the world as the advisor lists it: the rulebook's wonder, its city and whose it is."""
    wonder: ImprovementType
    city: Town
    people: People


@dataclass(frozen=True)
class CommodityTrader:
    """A row in "Cities Trading In Cloth": "Carthage(Carthaginian, 5) Demands Cloth" or "Cordoba(6) Demands Cloth"."""
    city: Town
    people: People | None                         # None = one of our own cities
    size: int | None
    supplies: bool                                # True = the city supplies the commodity, False = it demands it


_TRADER = re.compile(r"^(?P<city>.+?)\((?:(?P<people>[^,()]*), )?(?P<size>\d+)\) (?P<verb>Supplies|Demands) ")


def parse_traders(rows: "tuple[str, ...] | list[str]", rules: Rulebook,
                  towns: TownLookup | None = None) -> tuple[CommodityTrader, ...]:
    """The rows of "Cities Trading In ...": a foreign city's people by its tribe's word - a blank word (a tribe named
    blank) the one people in play so named (`Rulebook.people_told`), else an unknown people (id -1); none for ours."""
    found = (_TRADER.match(row) for row in rows)
    return tuple(CommodityTrader((towns or Town)(m["city"]),
                                 None if m["people"] is None
                                 else rules.people_told(m["people"]) or rules.people_shown(m["people"]),
                                 int(m["size"]), m["verb"] == "Supplies") for m in found if m)


#: the Defense Minister's two pages, titled "DEFENSE MINISTER: <page>" - the game joins the two lines of LABELS.TXT
DEFENSE_STATISTICS = f"{Line.DEFENSE_MINISTER_CAPS}: {Line.STATISTICS}"
DEFENSE_CASUALTIES = f"{Line.DEFENSE_MINISTER_CAPS}: {Line.CASUALTY_TIMELINE}"
#: menu item → the window's title (starts with), for page()
REPORTS: dict[str, str] = {Line.WONDERS_OF_THE_WORLD: "WONDERS OF", Line.TOP_5_CITIES: Line.TOP_FIVE_CITIES,
                           Line.CIVILIZATION_SCORE: Line.CIVILIZATION_SCORE_CAPS, Line.DEMOGRAPHICS: "",
                           Line.ATTITUDE_ADVISOR: Line.ATTITUDE_ADVISOR_CAPS,
                           Line.CASUALTY_TIMELINE: DEFENSE_CASUALTIES,
                           Line.CITY_STATUS: Line.CITY_STATUS_CAPS, Line.DEFENSE_MINISTER: Line.DEFENSE_MINISTER_CAPS,
                           Line.TRADE_ADVISOR: Line.TRADE_ADVISOR_CAPS}


class Council:
    def __init__(self, player: "Player"):
        self._p = player

    @action(ActionKind.ADVISOR)
    def city_status(self) -> tuple[CityStatus, ...]:
        rows: dict[str, CityStatus] = {}
        town = self._p.town_lookup()
        for texts in self._pages(Line.CITY_STATUS, Line.CITY_STATUS_CAPS):
            for name, size, cells in _rows(texts):
                numbers = [int(c) for c in cells if c.isdigit()]
                words = [c for c in cells if not c.isdigit()]
                progress = next((re.match(r"\((\d+)/(\d+)\)", w) for w in words if re.match(r"\(\d+/\d+\)", w)), None)
                # the rules write Capitalization in brackets of its own: the name as the row has it first
                building = next((w.strip() for w in words if not re.match(r"\(\d+/\d+\)", w)), "")
                rules = self._p.rulebook
                if len(numbers) >= 3 and name not in rows:
                    rows[name] = CityStatus(town(name), size, numbers[0], numbers[1], numbers[2],
                                            (rules.buildable_named(building) or rules.buildable_named(building.strip("() ")))
                                            if building else None,
                                            int(progress[1]) if progress else None, int(progress[2]) if progress else None)
        return tuple(rows.values())

    @action(ActionKind.ADVISOR)
    def defense(self) -> tuple[UnitTypeStatus, ...]:
        rows: dict[str, UnitTypeStatus] = {}
        for texts in self._pages(Line.DEFENSE_MINISTER, DEFENSE_STATISTICS):
            for name, _, cells in _rows(texts):
                adm = next((re.fullmatch(r"(\d+)/(\d+)/(\d+)", c) for c in cells if re.fullmatch(r"\d+/\d+/\d+", c)), None)
                hpf = next((re.fullmatch(r"(\d+)/(\d+)", c) for c in cells if re.fullmatch(r"\d+/\d+", c)), None)
                kind = self._p.rulebook.unit_type(name.strip())
                if adm is None or hpf is None or name in rows or kind is None:
                    continue
                active = next((int(m[1]) for c in cells if (m := re.search(r"(\d+) active", c))), 0)
                building = next((int(m[1]) for c in cells if (m := re.search(r"(\d+) in prod", c))), 0)
                rows[name] = UnitTypeStatus(kind, int(adm[1]), int(adm[2]), int(adm[3]), int(hpf[1]), int(hpf[2]),
                                            active, building)
        return tuple(rows.values())

    @action(ActionKind.ADVISOR)
    def trade(self) -> TradeReport:
        cities: dict[str, CityTrade] = {}
        upkeep: dict[str, Maintenance] = {}
        town = self._p.town_lookup()
        totals: dict[str, int] = {}
        for texts in self._pages(Line.TRADE_ADVISOR, Line.TRADE_ADVISOR_CAPS):
            for e in texts:
                if m := re.match(r"(Total Cost|Total Income|Total Science|Discoveries): (\d+)", e["text"]):
                    totals[m[1]] = int(m[2])
                elif (m := re.match(r"(\d+) (.+?) \(Cost: (\d+)", e["text"])) \
                        and (kind := self._p.rulebook.improvement_type(m[2])) is not None:
                    upkeep.setdefault(m[2], Maintenance(kind, int(m[1]), int(m[3])))
            for name, size, cells in _rows(texts):
                numbers = [int(c) for c in cells if c.isdigit()]
                if len(numbers) >= 2 and ":" not in name and name not in cities:
                    cities[name] = CityTrade(town(name), size, numbers[0], numbers[1])
        return TradeReport(tuple(cities.values()), tuple(upkeep.values()), totals.get("Total Cost"),
                           totals.get("Total Income"), totals.get("Total Science"), totals.get("Discoveries"))

    @action(ActionKind.ADVISOR)
    def supply_and_demand(self, commodity: "str | AnyGood") -> tuple[CommodityTrader, ...]:
        """The Trade Advisor's Supply and Demand: known cities that supply or demand `commodity` (`Good.CLOTH`, or
        the name as the game writes it)."""
        commodity = str(commodity) if not isinstance(commodity, str) else commodity
        for _ in self._pages(Line.TRADE_ADVISOR, Line.TRADE_ADVISOR_CAPS):
            window = self._wait(Line.TRADE_ADVISOR_CAPS)
            self._p.click_control(window, Line.SUPPLY_AND_DEMAND)
            d = self._search()
            if commodity not in d.options:
                self._p.answer(button=Line.CANCEL)
                raise PlanRejected(f"{commodity!r} is not a trade commodity: {list(d.options)}")
            self._p.answer(option=commodity)     # _dialog() polls for what comes next
            shown = self._dialog(Section.SUPPLYSHOW, Section.SUPPLYNONE)
            traders = parse_traders(shown.options, self._p.rulebook, self._p.town_lookup())
            self._p.answer(button=Line.OK)
            # The game may ask about the next commodity: decline. The question comes while the game handles the OK,
            # so it is there once the window list (a synchronisation point with the game's thread) has been read -
            # a fixed pause missed it when the machine was busy. A second look after a moment is kept as a margin.
            for pause in (0.0, 0.3):
                time.sleep(pause)
                self._p.client.windows()
                back = self._p.dialog()
                if back is not None and back.section == Section.SUPPLYSEARCH:
                    self._p.answer(button=Line.CANCEL)
                    break
            return traders                               # the generator closes the advisor's window
        return ()

    def trade_goods(self) -> tuple[AnyGood, ...]:
        """The trade commodities as Supply and Demand lists them (`world.Good`, or a `CustomGood` for a scenario's)."""
        for _ in self._pages(Line.TRADE_ADVISOR, Line.TRADE_ADVISOR_CAPS):
            self._p.click_control(self._wait(Line.TRADE_ADVISOR_CAPS), Line.SUPPLY_AND_DEMAND)
            d = self._search()
            self._p.answer(button=Line.CANCEL)
            self._p.wait_dialog_gone()
            return tuple(good_of(o) for o in d.options)
        return ()

    def _search(self) -> "Dialog":
        """The question Supply and Demand asks: which commodity. Early in a game the button answers nothing at all -
        no question, no notice (seen at turn 25 of a Chieftain game; later it asks) - and that is a refusal, not a
        failure: there is nothing to list yet."""
        try:
            return self._dialog(Section.SUPPLYSEARCH)
        except Civ2Error:
            if self._p.dialog() is None:
                raise PlanRejected("Supply and Demand answers nothing yet: no commodity to ask about") from None
            raise

    def _dialog(self, *sections: str, timeout: float = 4.0) -> "Dialog":
        end = time.time() + timeout
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section in sections:
                return d
            time.sleep(0.05)
        raise Civ2Error(f"timed out waiting for {sections}, got {self._p.dialog()}")

    @action(ActionKind.ADVISOR)
    def page(self, report: str) -> AdvisorPage:
        """Any report from the Advisors and World menus (see REPORTS), as text. The typed reports above and below
        are preferable where they exist; this covers the rest (Casualty Timeline, Civilization Score ...)."""
        if report not in REPORTS:
            raise PlanRejected(f"unknown report {report!r}: {sorted(REPORTS)}")
        self._p.clear_for(report)
        if not self._p.can(report):
            raise PlanRejected(f"{report} is not offered by the GUI right now")
        self._p.do(report)
        end, window = time.time() + 4, None
        while time.time() < end and window is None:
            window = next((w for w in self._p.windows() if w.kind == "other" and w.title.startswith(REPORTS[report])
                           and len(w.texts) > 1), None)
            if window is not None:
                break
            d = self._p.dialog()
            if d is not None:
                if d.options or len(d.buttons) > 1 or self._p.screen(turn=False).over_dialog():
                    # a question of the game's came up as the menu command was given, and the command was taken
                    # inside its loop: the report opens over it (b777's Wonders over a caravan's question). Not the
                    # report's to answer: close what lies over it and leave the question to the caller
                    self._p.turn.clear()
                    raise QuestionPending(f"the game is waiting for a decision ({d.section}): {report} not read")
                self._p.answer()                         # the report's own word: "The space race has not yet begun!"
                return AdvisorPage(d.title, tuple(d.text))
            time.sleep(0.05)
        if window is None:
            raise Civ2Error(f"{report} did not appear")
        title, lines = window.title, list(window.lines()[1:])
        bar = next((c for c in window.controls if c.kind is ControlKind.SCROLLBAR), None)
        if bar is not None:
            _, low, high = self._p.scrollbar(bar)
            for position in range(low + 1, high + 1):
                self._p.scroll(bar, position)
                # the window is found by its handle: a list's window is titled by its top row, which the scroll moves
                # (the Wonders of the World: "WONDERS OF THE ANCIENT WORLD", then each row in turn - found by the
                # first title alone, every row past the first page was lost), and that top row is one of the lines
                shown = next((w for w in self._p.windows() if w.hwnd == window.hwnd), None)
                seen = [shown.title, *shown.lines()[1:]] if shown is not None else []
                lines += [line for line in seen if line not in lines and line != title]
        self._p.turn.close_window()
        return AdvisorPage(title, tuple(lines))

    @action(ActionKind.ADVISOR)
    def demographics(self) -> tuple[Demographic, ...]:
        return demographics_of(self.page("Demographics").lines, self._p.rulebook)

    @action(ActionKind.ADVISOR)
    def civilization_score(self) -> CivilizationScore:
        """World → Civilization Score, typed."""
        return score_of(self.page(Line.CIVILIZATION_SCORE).lines, self._p.rulebook)

    @action(ActionKind.ADVISOR)
    def top_cities(self) -> tuple[TopCity, ...]:
        out: list[TopCity] = []
        town = self._p.town_lookup()
        for line in self.page("Top 5 Cities").lines:
            if m := re.match(r"(\d)\.\s+(.+?) \((.*)\)", line):
                where = town(m[2])
                out.append(TopCity(int(m[1]), where, self._people_of(m[3], where), None))
            elif line.strip().isdigit() and out and out[-1].size is None:
                out[-1] = TopCity(out[-1].rank, out[-1].city, out[-1].people, int(line))
        return tuple(out)

    @action(ActionKind.ADVISOR)
    def wonders(self) -> tuple[Wonder, ...]:
        # "The Great Wall of Madrid (Spanish)", and without the article "Sun Tzu's War Academy in Seville (Spanish)"
        found = (re.match(r"(.+) (?:of|in) (.+?) \((.*)\)$", line.strip())
                 for line in self.page("Wonders of the World").lines)
        town, rules = self._p.town_lookup(), self._p.rulebook
        rows = []
        for m in found:
            if m is None:
                continue
            wonder = rules.improvement_type(m[1].strip()) or rules.improvement_type(m[1].strip().removeprefix("The "))
            if wonder is not None:                   # a wonder the rules do not name is left out
                where = town(m[2])
                rows.append(Wonder(wonder, where, self._people_of(m[3], where)))
        return tuple(rows)

    def _people_of(self, word: str, town: Town) -> People:
        """The people a report's row names in brackets after a city: by its name where that tells it, else by the
        owner of the city (a tribe named blank, two named alike: the colour the city is drawn in tells a player),
        else an unknown people of that name (`Rulebook.people_shown`)."""
        rules = self._p.rulebook
        return rules.people_named(word) or self._p.people_of_civ(town.owner) or People.named(word)

    # --- internal ------------------------------------------------------------------
    def _pages(self, menu_label: str, title: str) -> Iterator[list["ScreenText"]]:
        """Opens the advisor and yields the text page by page; closes the window afterwards."""
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision – answer it first")
        if not self._p.can(menu_label):
            raise PlanRejected(f"{menu_label} is not offered by the GUI right now")
        self._p.do(menu_label)
        window = self._wait(title)
        try:
            yield window.texts
            bar = next((c for c in window.controls if c.kind is ControlKind.SCROLLBAR), None)
            if bar is None:
                return
            per_page = max(1, sum(1 for _ in _rows(window.texts)))
            _, low, high = self._p.scrollbar(bar)
            for position in scroll_stops(low, high, per_page):
                self._p.scroll(bar, position)
                yield self._wait(title).texts
        finally:
            w = next((w for w in self._p.windows() if w.title == title), None)
            if w is not None:
                self._p.click_control(w, Line.CLOSE)
                self._p.wait_gone(w.hwnd)

    def _wait(self, title: str, timeout: float = 4.0) -> "GameWindow":
        end = time.time() + timeout
        while time.time() < end:
            w = next((w for w in self._p.windows() if w.title == title), None)
            if w is not None and len(w.texts) > 3:
                return w
            time.sleep(0.05)
        raise Civ2Error(f"the advisor {title!r} did not appear")


def _rows(texts: list["ScreenText"]) -> Iterator[tuple[str, int | None, list[str]]]:
    """The list's rows: (name, the city's size if it is written on the city icon, remaining cells from left to right)."""
    names = sorted((e for e in texts if e["x"] == _NAME_COLUMN and e["h"] == _ROW_HEIGHT and e["y"] > _FIRST_ROW_Y),
                   key=lambda e: e["y"])
    for i, name in enumerate(names):
        below = names[i + 1]["y"] if i + 1 < len(names) else name["y"] + 32
        cells = sorted((e for e in texts if e["x"] > _NAME_COLUMN and abs(e["y"] - name["y"]) <= 4), key=lambda e: e["x"])
        size = next((int(e["text"]) for e in texts
                     if e["x"] < _NAME_COLUMN - 8 and name["y"] <= e["y"] < below and e["text"].isdigit()), None)
        yield name["text"], size, [c["text"].strip() for c in cells if c["text"].strip() not in ("", ")")]
