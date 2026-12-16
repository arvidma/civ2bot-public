"""How the Strategist stood over its games, from the log store: `tools/logs.py standing`.

The Strategist writes a STANDING record every ten turns - the score and its parts, every demographic's figure and
rank, the top five cities and the wonders by people, the peoples it knows, the level - and one for each historian's
report, with its place on the list; the closing score comes with GAME_OVER. Records of an older make are read too:
the demographics' ranks (`ranks`) and the score in the text of "Civilization Score: ... | Total Score: N", every 25
turns; their level comes from the campaign's books (arena/bulk/campaign.json).

`gather` reads them per seat and turn; `by_stage` sums them up per level and stage of the game (median ranks), so
that it shows where the bots fall behind; `seat_rows` is one seat's game turn by turn."""
from __future__ import annotations

import json
import re
import statistics
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from civ2bot.advisors import Measure
from civ2bot.lobby import Difficulty
from civ2bot.logs import Record
from . import logstore
from .arena import ARENA_DIR

STANDING_TOPIC, GAME_OVER_TOPIC = "STANDING", "GAME_OVER"
STRATEGIST = "strategist"                 # the bot whose records these are
CAMPAIGN_FILE = ARENA_DIR / "bulk" / "campaign.json"
STAGE_TURNS = 50                          # turns in a stage of the summary
_TOTAL = re.compile(r"Total Score: (-?\d+)")
#: the measures' short names, for the tables' columns
SHORT = {Measure.APPROVAL_RATING: "appr", Measure.POPULATION: "pop", Measure.GNP: "gnp", Measure.MFG_GOODS: "mfg",
         Measure.LAND_AREA: "land", Measure.LITERACY: "lit", Measure.DISEASE: "dis", Measure.POLLUTION: "poll",
         Measure.LIFE_EXPECTANCY: "life", Measure.FAMILY_SIZE: "fam", Measure.MILITARY_SERVICE: "mil",
         Measure.ANNUAL_INCOME: "inc", Measure.PRODUCTIVITY: "prod"}


@dataclass
class Standing:
    """One seat's standing at a turn: what its records of the turn said, merged."""
    match: str
    seat: str
    turn: int
    difficulty: Difficulty | None = None
    score: int | None = None
    ranks: dict[Measure, int] = field(default_factory=dict)
    values: dict[Measure, float] = field(default_factory=dict)              # our figure of each measure
    best_other: dict[Measure, tuple[str, float]] = field(default_factory=dict)   # (people, figure), with an embassy
    civs: int | None = None                       # the peoples known, ourselves among them
    top_cities_ours: int | None = None
    history: list[tuple[str, int | None, int]] = field(default_factory=list)   # (measure, our place, of how many)
    final: bool = False                           # the closing score


def _records(match: str, source: str) -> Iterator[Record]:
    """The source's STANDING and GAME_OVER records, kept and in the recorder."""
    return logstore.scan(match, source, (STANDING_TOPIC, GAME_OVER_TOPIC))


def campaign_levels(path: Path | None = None) -> dict[str, Difficulty]:
    """The level of each campaign match, from the campaign's books (a match started from a save has none there)."""
    try:
        books = json.loads((path or CAMPAIGN_FILE).read_text())
    except (OSError, ValueError):
        return {}
    out: dict[str, Difficulty] = {}
    for name, m in books.get("matches", {}).items():
        level = (m.get("settings") or {}).get("difficulty")
        found = next((d for d in Difficulty if level in (d.value, d.name)), None)
        if found is not None:
            out[name] = found
    return out


def _measures(d: object) -> dict[Measure, int]:
    if not isinstance(d, Mapping):
        return {}
    return {Measure[k]: int(v) for k, v in d.items() if k in Measure.__members__ and isinstance(v, (int, float))}


def _figures(d: object) -> dict[Measure, float]:
    if not isinstance(d, Mapping):
        return {}
    return {Measure[k]: float(v) for k, v in d.items() if k in Measure.__members__ and isinstance(v, (int, float))}


def _best_others(d: object) -> dict[Measure, tuple[str, float]]:
    if not isinstance(d, Mapping):
        return {}
    return {Measure[k]: (str(v[0]), float(v[1])) for k, v in d.items()
            if k in Measure.__members__ and isinstance(v, Sequence) and len(v) == 2 and isinstance(v[1], (int, float))}


def merge(match: str, source: str, records: Iterable[Record], level: Difficulty | None = None) -> list[Standing]:
    """A seat's records as its standings, one per turn that has any, in the order of the turns."""
    by_turn: dict[int, Standing] = {}
    for r in records:
        if r.turn is None or (r.bot is not None and r.bot != STRATEGIST):
            continue
        s = by_turn.setdefault(r.turn, Standing(match, source, r.turn, level))
        d = r.data
        if r.topic == GAME_OVER_TOPIC:
            if isinstance(d.get("score"), int):
                s.score, s.final = int(d["score"]), True    # type: ignore[call-overload]
            continue
        if "historian" in d:
            place, of = d.get("place"), d.get("of")
            s.history.append((str(d.get("ranking")), place if isinstance(place, int) else None,
                              of if isinstance(of, int) else 0))
            continue
        if isinstance(d.get("difficulty"), str) and d["difficulty"] in Difficulty.__members__:
            s.difficulty = Difficulty[str(d["difficulty"])]
        s.ranks |= _measures(d.get("ranks"))
        s.values |= _figures(d.get("values"))
        s.best_other |= _best_others(d.get("best_other"))
        for name in ("score", "civs", "top_cities_ours"):
            if isinstance(d.get(name), int):
                setattr(s, name, d[name])
        if s.score is None and (m := _TOTAL.search(r.text)):          # the older "Civilization Score: ..." text
            s.score = int(m[1])
    return [by_turn[t] for t in sorted(by_turn)]


def of_seat(match: str, source: str) -> list[Standing]:
    """One seat's standings, from its records in the log store."""
    return merge(match, source, _records(match, source))


def gather(matches: Iterable[str] | None = None, source: str | None = None) -> list[Standing]:
    """Every strategist seat's standings in the log store (or in the matches named), the level filled in from the
    campaign's books where the records do not carry it."""
    levels = campaign_levels()
    out: list[Standing] = []
    for match in (matches if matches is not None else logstore.matches()):
        if match.startswith("_"):
            continue
        for src in ([source] if source else [s for s in logstore.sources(match) if s.startswith("seat")]):
            standings = merge(match, src, _records(match, src), levels.get(match.split(".")[0]))
            if not any(s.ranks or s.score is not None for s in standings):
                continue                                              # not a strategist's seat, or no record yet
            level = next((s.difficulty for s in standings if s.difficulty is not None), None)
            for s in standings:
                s.difficulty = s.difficulty or level
            out += standings
    return out


@dataclass(frozen=True)
class Stage:
    """A level's stage of the game over all seats: the median of each measure's rank, of the score and of the peoples
    known; `seats` how many seats had a record in it; the historians' places as (place, of)."""
    difficulty: Difficulty | None
    first_turn: int
    seats: int
    score: float | None
    civs: float | None
    ranks: dict[Measure, float]
    history: tuple[tuple[int, int], ...]


def _median(xs: Sequence[float]) -> float | None:
    return float(statistics.median(xs)) if xs else None


def by_stage(standings: Iterable[Standing], measures: Sequence[Measure] = tuple(Measure),
             stage_turns: int = STAGE_TURNS) -> list[Stage]:
    """The standings summed up per level and stage (`stage_turns` turns): each seat counts once per stage, by its own
    median, so that a seat logged every ten turns weighs no more than one logged every 25."""
    groups: dict[tuple[Difficulty | None, int], dict[tuple[str, str], list[Standing]]] = {}
    for s in standings:
        if s.final:
            continue
        groups.setdefault((s.difficulty, s.turn // stage_turns * stage_turns), {}).setdefault((s.match, s.seat), []).append(s)
    out = []
    order = {d: i for i, d in enumerate(Difficulty)}
    for (level, first), seats in sorted(groups.items(), key=lambda kv: (order.get(kv[0][0], 99), kv[0][1])):   # type: ignore[arg-type]
        def per_seat(of: "Measure | str") -> list[float]:
            vals = []
            for rows in seats.values():
                xs = [float(x) for r in rows if (x := (r.ranks.get(of) if isinstance(of, Measure)
                                                        else getattr(r, of))) is not None]
                if xs:
                    vals.append(statistics.median(xs))
            return vals
        ranks = {m: med for m in measures if (med := _median(per_seat(m))) is not None}
        history = tuple((p, n) for rows in seats.values() for r in rows for _, p, n in r.history if p is not None)
        out.append(Stage(level, first, len(seats), _median(per_seat("score")), _median(per_seat("civs")),
                         ranks, history))
    return out


def stage_table(stages: Sequence[Stage], measures: Sequence[Measure] = tuple(Measure),
                stage_turns: int = STAGE_TURNS) -> list[str]:
    """The stages as text: a block per level, a line per stage; the ranks are medians (1 = first)."""
    lines: list[str] = []
    level: object = object()
    for st in stages:
        if st.difficulty != level:
            level = st.difficulty
            lines += ["", f"{st.difficulty.value if st.difficulty else 'level unknown'}",
                      f"{'turns':>9} {'seats':>5} {'score':>6} {'civs':>4} " + " ".join(f"{SHORT[m]:>5}" for m in measures)
                      + "  historian (ours/of)"]
        hist = (f"{statistics.median(p for p, _ in st.history):.0f}/{statistics.median(n for _, n in st.history):.0f}"
                f" ({len(st.history)})" if st.history else "")
        lines.append(f"{st.first_turn:>4}-{st.first_turn + stage_turns - 1:<4} {st.seats:>5} "
                     f"{_num(st.score, 0):>6} {_num(st.civs, 0):>4} "
                     + " ".join(f"{_num(st.ranks.get(m), 1):>5}" for m in measures) + f"  {hist}")
    return lines


def seat_rows(standings: Iterable[Standing], measures: Sequence[Measure] = tuple(Measure)) -> list[str]:
    """One seat's game turn by turn (the standings of one match and seat): score, ranks, our top cities, the
    historians' places."""
    rows = [f"{'turn':>5} {'score':>6} {'civs':>4} {'top5':>4} " + " ".join(f"{SHORT[m]:>5}" for m in measures)
            + "  historian"]
    for s in standings:
        hist = ", ".join(f"{k.lower().replace('_', ' ')} {p}/{n}" for k, p, n in s.history)
        rows.append(f"{s.turn:>5} {_num(s.score, 0):>6} {_num(s.civs, 0):>4} {_num(s.top_cities_ours, 0):>4} "
                    + " ".join(f"{_num(s.ranks.get(m), 0):>5}" for m in measures)
                    + (f"  {hist}" if hist else "") + ("  (closing score)" if s.final else ""))
    return rows


def _num(x: float | None, digits: int) -> str:
    return "-" if x is None else f"{x:.{digits}f}"
