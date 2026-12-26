"""How each seat of a campaign match ended, one row a seat: `tools/bulk.py report`, and the row the campaign files
for every match it archives (arena/bulk/results.jsonl).

A row is read from the seat's own log - the Strategist's metrics record of every turn (topic METRICS), its standings
(`standing`) and the closing score (GAME_OVER), the bot kit's errors (LOOP at ERROR) - and from the campaign's books:
the settings it was started with. The copies of the library it ran (<time>-<commit>) are its runner's own word (RUNNER).
`from_records` is the reading itself, without files, for the tests."""
from __future__ import annotations

import json
import re
import statistics
import time
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import asdict, dataclass, field, replace
from enum import Enum

from civ2bot import civilopedia
from civ2bot.advisors import Measure, ScoreItem, score_of
from civ2bot.botkit import KitTopic
from civ2bot.lobby import Difficulty
from civ2bot.logs import ApiTopic, Level, Record, Stream
from . import logstore, standing


class Shared(Enum):
    """The topics any bot may log (stream BOT) that a row is read from, by name: the Strategist's METRICS, SPACE and
    STANDING records."""
    METRICS = "metrics"          # the turn's figures, in fields
    SPACE = "space"              # the spaceship: its launch and arrival
    STANDING = "standing"        # the score and the demographics, every ten turns (`standing`)


#: the turns the advances are compared at (early-game-compounding: the deficit is made before turn 300)
TECH_TURNS = (175, 300)
#: the demographics that compare against the AI (game-internals "The Demographics"); the rest mislead
RANKED = (Measure.POPULATION, Measure.MFG_GOODS)
COPY_TIME = "%Y%m%d-%H%M%S"                # arena/bulk/code/<time>-<commit>
COPY_TIME_LEN = len("20261022-084230")
#: the measure our place among the civilizations is read by: the game shows no other people's score, and of the
#: Demographics' ranks Population orders our own seats' scores best (87 % of pairs at a turn, pass 187; Approval and
#: GNP 80 %, Mfg. Goods 75 %); every living civilization is ranked, met or not, and one destroyed counts as last
PLACED_BY = Measure.POPULATION
#: a placement read this many turns or more before the seat's last turn is stale (the STANDING lines come every ten;
#: before pass 187 a row with the best other people shown was not read at all)
PLACEMENT_STALE = 20
CITIZENS_PART = "CITIZENS"                 # the closing score's part for the citizens: none left, none of ours


class End:
    """How a seat's game ended."""
    WON = "won"                            # its spaceship landed on Alpha Centauri
    OUTRACED = "outraced"                  # another people's spaceship landed: the game ended, lost to it
    DESTROYED = "destroyed"                # its last city lost
    SURVIVED = "survived"                  # the closing score, with cities left
    CONQUERED = "conquered"                # every rival destroyed: the game won by conquest
    UNSCORED = "unscored"                  # over without closing screens (a reprise, a host gone)
    CUT_OFF = "cut off"                    # the match ended without the seat's game ending (a referee gone)
    STOPPED = "stopped"                    # at the turn its seats were started to stop at (a targeted match)
    RUNNING = "running"                    # no end logged yet


@dataclass(frozen=True)
class SeatResult:
    match: str
    seat: str
    level: str | None
    end: str
    turn: int | None                       # the last turn with figures
    score: int | None                      # the closing screen's; where none was shown (UNSCORED, a landing in a
                                           # network game, cut off), the referee's last fresh reading (score_reading)
    rating: int | None                     # percent, as the closing screen gives it
    ranks: dict[str, int] = field(default_factory=dict)       # RANKED at the last standing: 1 is first
    civs: int | None = None                # the match's civilizations at its start, ours among them (its settings)
    placement: int | None = None           # our place among them at the end, 1 first (PLACED_BY; destroyed: last)
    placement_turn: int | None = None      # the turn of the reading it comes from (None for a seat destroyed)
    population_share: float | None = None  # our Population as a share of the leader's at that reading (1.0 first;
                                           # None where the leader's figure is not shown: no embassy)
    placed_by: str | None = None           # PLACED_BY_SCORE, or PLACED_BY's name where no fresh score reading
    score_share: float | None = None       # our score as a share of the leader's at the score reading (1.0 first)
    cities_max: int = 0
    cities: int = 0
    citizens: int = 0
    techs_at: dict[int, int] = field(default_factory=dict)    # TECH_TURNS → advances known
    lost: int = 0                          # cities lost over the game
    governments: list[tuple[int, str]] = field(default_factory=list)   # (turn, government) at each change
    errors: int = 0
    versions: list[str] = field(default_factory=list)          # the copies of the library it ran, the first first
    settings: dict[str, object] = field(default_factory=dict)
    spoiled: str | None = None             # why the framework spoiled the seat's play (filed by hand): its row is
                                           # left out of the summaries (b773 s2, b791: a resume on another people)

    @property
    def citizens_per_city(self) -> float | None:
        return self.citizens / self.cities if self.cities else None

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))


@dataclass(frozen=True)
class Placement:
    """Where a seat ended among the match's civilizations (SeatResult's fields of the same names)."""
    civs: int | None = None
    placement: int | None = None
    placement_turn: int | None = None
    population_share: float | None = None
    placed_by: str | None = None
    score_share: float | None = None


#: the place read from the referee's record of every civilization's score (referee.ScoreKeeper, topic SCORE) - the
#: game's own end score, which no player is shown; ahead of PLACED_BY wherever a reading is fresh
PLACED_BY_SCORE = "score"
SCORE_TOPIC = "SCORE"


#: the parts of a civilization's score in the referee's reading; their sum is the total, but the game shows none under 0
SCORE_PARTS = ("citizens", "wonders", "future_advances", "peace", "pollution", "barbarians", "conquest")


def points_before_floor(score: Mapping[str, object]) -> int | None:
    """A civilization's points in a score reading, below zero where its parts are: the world's pollution is charged
    every civilization alike, and with enough of it all of them close on 0 (b206), however unlike they are. A reading
    without the parts gives the total."""
    total = score.get("total")
    if not isinstance(total, int):
        return None
    parts = [v for name in SCORE_PARTS if isinstance(v := score.get(name), int)]
    return total if total > 0 or not parts else min(0, sum(parts))


def placement_by_score(readings: Sequence[Mapping[str, object]], seat: int, end: str, placed: Placement,
                       last_turn: int | None) -> Placement:
    """`placed` (by PLACED_BY) with the place taken from the last of the referee's score readings that names the
    seat's civilization alive, where it is fresh (within PLACEMENT_STALE turns of the seat's last turn): 1 + the
    civilizations scoring more, those shown 0 apart by their parts (points_before_floor; a tie shares the place). A
    seat destroyed stays last."""
    if end == End.DESTROYED:
        return placed
    read = score_reading(readings, seat, last_turn)
    if read is None:
        return placed
    turn, mine, others = read
    leader = max([mine, *others])
    return Placement(placed.civs, 1 + sum(t > mine for t in others), turn, placed.population_share,
                     PLACED_BY_SCORE, round(max(mine, 0) / leader, 3) if leader > 0 else None)


def score_reading(readings: Sequence[Mapping[str, object]], seat: int,
                  last_turn: int | None) -> tuple[int, int, list[int]] | None:
    """The last of the referee's score readings that names the seat's civilization alive, where it is fresh (within
    PLACEMENT_STALE turns of the seat's last turn): (its turn, the seat's points, every other civilization's), each
    before the game's floor at 0 (points_before_floor)."""
    for d in reversed(readings):
        seats, scores, turn = d.get("seats"), d.get("scores"), d.get("turn")
        if not (isinstance(seats, list) and isinstance(scores, list) and isinstance(turn, int)) or seat > len(seats):
            continue
        civ = seats[seat - 1]
        totals = {s.get("civ"): points_before_floor(s) for s in scores if isinstance(s, Mapping)}
        mine = totals.get(civ) if civ is not None else None
        if not isinstance(mine, int):
            continue
        if last_turn is not None and last_turn - turn >= PLACEMENT_STALE:
            return None
        return turn, mine, [t for c, t in totals.items() if c != civ and isinstance(t, int)]
    return None


def placement_of(standings: Sequence[standing.Standing], end: str, civs: object) -> Placement:
    """The seat's place from its last reading of PLACED_BY's rank - last where it was destroyed - and our figure
    as a share of the leader's where the leader's is shown."""
    n = civs if isinstance(civs, int) else None
    if end == End.DESTROYED:
        return Placement(n, n)
    placed = next((s for s in reversed(standings) if PLACED_BY in s.ranks), None)
    if placed is None:
        return Placement(n)
    share = None
    if placed.ranks[PLACED_BY] == 1:
        share = 1.0
    elif PLACED_BY in placed.best_other and placed.values.get(PLACED_BY) and placed.best_other[PLACED_BY][1] > 0:
        share = round(placed.values[PLACED_BY] / placed.best_other[PLACED_BY][1], 3)
    return Placement(n, placed.ranks[PLACED_BY], placed.turn, share, PLACED_BY.name)


def from_records(match: str, seat: str, records: Iterable[Record], level: str | None = None,
                 versions: Sequence[str] = (), settings: Mapping[str, object] | None = None,
                 finished: bool = False, scores: Sequence[Mapping[str, object]] = ()) -> SeatResult:
    """A seat's row from its METRICS, STANDING, GAME_OVER and LOOP records; `finished` the match is over; `scores` the
    referee's score readings of the match (their records' data, the first first)."""
    records = sorted(records, key=lambda r: r.time)
    metrics = [r.data for r in records if r.about(Shared.METRICS)]
    over = [r.data for r in records if r.about(KitTopic.GAME_OVER)]
    standings = standing.merge(match, seat, (r for r in records if r.topic in (standing.STANDING_TOPIC,
                                                                               standing.GAME_OVER_TOPIC)))
    ranked = next((s for s in reversed(standings) if s.ranks), None)
    if level is None:
        level = next((s.difficulty.value for s in standings if s.difficulty is not None), None)

    def num(d: Mapping[str, object], key: str) -> int:
        v = d.get(key)
        return v if isinstance(v, int) else 0

    governments: list[tuple[int, str]] = []
    for d in metrics:
        g = d.get("government")
        if isinstance(g, str) and (not governments or governments[-1][1] != g):
            governments.append((num(d, "turn"), g))
    techs_at: dict[int, int] = {}
    for t in TECH_TURNS:
        before = [d for d in metrics if num(d, "turn") <= t]
        if before and num(metrics[-1], "turn") >= t:
            techs_at[t] = num(before[-1], "techs")
    last = metrics[-1] if metrics else {}
    score = next((d["score"] for d in reversed(over) if isinstance(d.get("score"), int)), None)
    rating = next((d["rating"] for d in reversed(over) if isinstance(d.get("rating"), int)), None)
    parts = next((d["score_parts"] for d in reversed(over) if isinstance(d.get("score_parts"), Mapping)), {})
    assert isinstance(parts, Mapping)
    # the last metrics record comes before the last city falls: a people with no citizens at the close has none left
    gone = parts.get(CITIZENS_PART) == 0 or (bool(metrics) and num(last, "cities") == 0)
    end = (End.CUT_OFF if finished else End.RUNNING) if not over else End.UNSCORED if score is None else End.DESTROYED if gone else End.SURVIVED
    landed = next((d["space_won"] for d in reversed(over) if isinstance(d.get("space_won"), bool)), None)
    if landed is None and end == End.SURVIVED:
        # a close logged before it named the landing (b375, b376): only a people with a spaceship of its own is
        # shown its line, "Spaceship: (100)" or "(100 possible)" at the landing turn - the game ends at the first
        lines = next((v for d in reversed(over) if isinstance(v := d.get("lines"), list)), [])
        own = score_of([str(x) for x in lines])
        landed = True if own.spaceship_possible or any(p.item is ScoreItem.SPACESHIP for p in own.parts) else None
        # ... but a ship still in flight when the calendar ends the game is shown the same line (b1044 s1: launched
        # t465 for A.D. 2025, the game over in A.D. 2020 with "Spaceship: (100 possible)" - read as a win)
        # (our launch's line: IMPORTANT, no people named - a rival's landing lines name theirs)
        arrival = next((a for r in reversed(records) if r.about(Shared.SPACE) and r.level is Level.IMPORTANT
                        and "people" not in r.data and isinstance(a := r.data.get("arrival"), int)), None)
        closing = re.search(r"A\.D\. (\d+)", str(lines[0])) if lines else None
        if landed and arrival is not None and closing is not None and arrival > int(closing.group(1)):
            landed = None
    # a landing ends the game whether or not a score is shown: a network game's arrival drops every seat to the main
    # menu with none (b701: "without a score (the Carthaginians spaceship arrived ...)" read as unscored)
    if landed is not None and not gone:
        end = End.WON if landed else End.OUTRACED
    if end == End.UNSCORED and conquered(over) or end == End.SURVIVED and landed is None \
            and "bloodlust" in str((settings or {}).get("rules") or "") and closed_early(over):
        end = End.CONQUERED
    seat_number = int(seat[4:]) if seat[4:].isdigit() else 0
    last_turn = num(last, "turn") if metrics else None
    if score is None and end != End.RUNNING \
            and (refereed := score_reading(scores, seat_number, last_turn)) is not None:
        # over without closing screens (b017 s1 / s4 / s5: told the game was over ten seconds before the other seats
        # were shown theirs; b174 s2 / s4: a rival's landing in a network game, shown none): the points the referee
        # read last, no closer to the end than PLACEMENT_STALE turns
        score = max(refereed[1], 0)
    return SeatResult(
        match=match, seat=seat, level=level, end=end, turn=last_turn,
        score=score if isinstance(score, int) else None, rating=rating if isinstance(rating, int) else None,
        ranks={standing.SHORT[m]: ranked.ranks[m] for m in RANKED if ranked and m in ranked.ranks},
        **asdict(placement_by_score(scores, seat_number, end,
                                    placement_of(standings, end, (settings or {}).get("civs")), last_turn)),
        cities_max=max((num(d, "cities") for d in metrics), default=0), cities=num(last, "cities"),
        citizens=num(last, "citizens"), techs_at=techs_at, lost=num(last, "lost"), governments=governments,
        errors=sum(1 for r in records if r.about(KitTopic.LOOP) and r.level >= Level.ERROR),
        versions=list(versions), settings=dict(settings or {}))


def conquered(over: Sequence[Mapping[str, object]]) -> bool:
    """Whether the game ended with the last rival destroyed: logged so, or (before the flag, b882) a close without a
    total whose lines still count citizens of ours - a people of ours destroyed is shown no lines."""
    flag = next((d["conquered"] for d in reversed(over) if isinstance(d.get("conquered"), bool)), None)
    if flag is not None:
        return bool(flag)
    last = over[-1] if over else {}
    lines = last.get("lines")
    if last.get("destroyed") is not True or not isinstance(lines, list) or not lines:
        return False
    return any(p.item is ScoreItem.CITIZENS and p.points > 0 for p in score_of([str(x) for x in lines]).parts)


def closed_early(over: Sequence[Mapping[str, object]]) -> bool:
    """Whether a close with a score came before the calendar's end (A.D. 2020): under bloodlust (no spaceships) the
    last rival destroyed. A conquest whose total beats the conquest bonus is shown the plain score (b1088 at A.D. 2006,
    b1092 at A.D. 1992 read "survived"); our seats never retire. Without bloodlust a rival's landing closes early too
    (b376's losers, logged before the landing was named), so it is not read there."""
    lines = next((v for d in reversed(over) if isinstance(v := d.get("lines"), list) and v), [])
    first = str(lines[0]) if lines else ""
    if re.search(r"\d+ B\.C\.", first):
        return True
    year = re.search(r"A\.D\. (\d+)", first)
    return year is not None and int(year.group(1)) < civilopedia.LAST_YEAR


def copies_during(deployed: Iterable[str], started: float, finished: float | None) -> list[str]:
    """The copies of the library a match ran, of those the campaign was given (named <time>-<commit>): the one
    deployed last before it started, and every one after, up to its end (a deploy points the running matches at the
    new copy) - read only for a log whose runner names none."""
    stamped: list[tuple[float, str]] = []
    for name in deployed:
        try:
            stamped.append((time.mktime(time.strptime(name[:COPY_TIME_LEN], COPY_TIME)), name))
        except ValueError:
            continue
    stamped.sort()
    first = [name for t, name in stamped if t <= started][-1:]
    return first + [name for t, name in stamped if started < t <= (finished or time.time())]


def copies_run(records: Iterable[Record]) -> list[str]:
    """The copies of the library a seat ran, each once in the order it began on them: its runner names its own at every
    start. A deploy to new matches only reaches no running seat, so the campaign's list of copies does not say it (b202
    was filed as played on three copies and ran the first throughout)."""
    said = (r.data.get("library") for r in sorted(records, key=lambda r: r.time) if r.about(ApiTopic.RUNNER))
    return list(dict.fromkeys(copy for copy in said if isinstance(copy, str) and copy))


def seat_results(match: str, books: Mapping[str, object], deployed: Sequence[str]) -> list[SeatResult]:
    """Every Strategist seat's row of a match, from its log and its entry in the campaign's books."""
    settings = books.get("settings") if isinstance(books.get("settings"), Mapping) else {}
    assert isinstance(settings, Mapping)
    level = settings.get("difficulty")
    started, finished = books.get("started"), books.get("finished")
    versions = copies_during(deployed, float(started), float(finished) if isinstance(finished, (int, float)) else None) \
        if isinstance(started, (int, float)) else []
    topics = (Shared.METRICS.name, Shared.STANDING.name, KitTopic.GAME_OVER.name, KitTopic.LOOP.name, Shared.SPACE.name,
              ApiTopic.RUNNER.name)
    scores = score_readings(match)
    out = []
    landed: set[str] = set()                      # the peoples whose ships the seats were told arrived
    peoples: dict[str, str] = {}                  # each seat's people, by its last METRICS
    for seat in (s for s in logstore.sources(match) if s.startswith("seat")):
        records = list(logstore.scan(match, seat, topics))
        landed |= {d for r in records if r.about(KitTopic.GAME_OVER)
                   and isinstance(d := r.data.get("spaceship_landed"), str)}
        people = next((d for r in sorted(records, key=lambda r: r.time, reverse=True) if r.about(Shared.METRICS)
                       and isinstance(d := r.data.get("people"), str) and d), None)
        if people is not None:
            peoples[seat] = people
        if any(r.about(Shared.METRICS) for r in records):           # a Strategist's seat
            out.append(from_records(match, seat, records, level if isinstance(level, str) else None,
                                    copies_run(records) or versions, settings, isinstance(finished, (int, float)), scores))
    return [stopped_as_asked(won_by_landing(r, peoples.get(r.seat), landed), settings.get("stopped_at")) for r in out]


#: a seat started to stop at turn N (arena.py's --turns) says its last figures a turn or two before it
STOPPED_WITHIN = 2


def stopped_as_asked(row: SeatResult, stopped_at: object) -> SeatResult:
    """A seat of a match started to stop at a turn (the settings' `stopped_at`: a targeted match) that played to it:
    stopped, not cut off - nothing went wrong, and its place is the reading at that turn."""
    if row.end == End.CUT_OFF and isinstance(stopped_at, int) and row.turn is not None \
            and row.turn >= stopped_at - STOPPED_WITHIN:
        return replace(row, end=End.STOPPED)
    return row


def targeted_word(r: SeatResult) -> str:
    """How a targeted match's row is marked: its series, hypothesis and arm (the settings' `targeted`), or ""."""
    t = r.settings.get("targeted")
    return f"targeted {t.get('spec')} {t.get('hypothesis')} {t.get('arm')}" if isinstance(t, Mapping) else ""


def won_by_landing(row: SeatResult, people: str | None, landed: "Set[str]") -> SeatResult:
    """A seat cut off whose own ship's arrival the other seats were told of: won; one cut off where another people's
    ship landed: outraced. In a network game the arrival drops the other seats to the main menu, and the winner, left
    in a game whose host is gone, is never told it ended (b853 s3, the Germans, landed at t361 and was read "cut
    off")."""
    if row.end == End.CUT_OFF and people is not None and people in landed:
        return replace(row, end=End.WON)
    if row.end == End.CUT_OFF and people is not None and landed:
        # another people's ship landed and the seat was never told: the host, whose closing ("Host Quit Sequence")
        # follows the arrival's notice (b174 s1, the Americans of seat 3 landed at t436)
        return replace(row, end=End.OUTRACED)
    return row


def score_readings(match: str) -> list[Mapping[str, object]]:
    """The referee's readings of every civilization's score in a match (their records' data, the first first)."""
    records = sorted(logstore.scan(match, "referee", (SCORE_TOPIC,)), key=lambda r: r.time) \
        if "referee" in logstore.sources(match) else []
    return [r.data for r in records if r.topic == SCORE_TOPIC and r.stream is Stream.REFEREE]


def row(r: SeatResult) -> str:
    """One line of the report."""
    def opt(v: object) -> str:
        return "-" if v is None else str(v)
    techs = "/".join(opt(r.techs_at.get(t)) for t in TECH_TURNS)
    ranks = " ".join(f"{k} {v}" for k, v in r.ranks.items()) or "-"
    govs = " ".join(f"{g}@{t}" for t, g in r.governments[1:]) or (r.governments[0][1] if r.governments else "-")
    per = f"{r.citizens_per_city:.1f}" if r.citizens_per_city is not None else "-"
    first = r.versions[0].rsplit("-", 1)[-1] if r.versions else "-"
    place = f"{opt(r.placement)}/{opt(r.civs)}" + ("s" if r.placed_by == PLACED_BY_SCORE else "")
    return (f"{r.match:5} {r.seat:5} {opt(r.level):9} {r.end:9} t{opt(r.turn):4} {opt(r.score):>5} pts "
            f"{opt(r.rating):>3}%  {ranks:13}  place {place:5} cities {r.cities:2}/{r.cities_max:<2} lost {r.lost:2}  "
            f"citizens {r.citizens:3} ({per}/city)  techs t{TECH_TURNS[0]}/t{TECH_TURNS[1]} {techs:7}  "
            f"errors {r.errors:3}  code {first}+{max(0, len(r.versions) - 1)}  {govs}"
            + (f"  {targeted_word(r)}" if targeted_word(r) else "")
            + ("  SPOILED (left out of the summaries)" if r.spoiled else ""))


def summary(rows: Sequence[SeatResult]) -> list[str]:
    """Per level: the seats, how many won, were outraced, ended destroyed or survived, and the median score and cities lost."""
    out = []
    for level in [d.value for d in Difficulty] + [None]:
        mine = [r for r in rows if r.level == level and r.end != End.RUNNING and r.spoiled is None]
        if not mine:
            continue
        scores = [r.score for r in mine if r.score is not None]
        out.append(f"{level or '?':9} {len(mine):3} seat(s): {sum(r.end == End.WON for r in mine)} won, "
                   f"{sum(r.end == End.CONQUERED for r in mine)} conquered, "
                   f"{sum(r.end == End.OUTRACED for r in mine)} outraced, {sum(r.end == End.DESTROYED for r in mine)} destroyed, "
                   f"{sum(r.end == End.SURVIVED for r in mine)} survived, {sum(r.end == End.UNSCORED for r in mine)} "
                   f"unscored, {sum(r.end == End.STOPPED for r in mine)} stopped, {sum(r.end == End.CUT_OFF for r in mine)} cut off; median score {statistics.median(scores) if scores else '-'}, "
                   f"median cities lost {statistics.median(r.lost for r in mine)}")
    return out


def placed_fresh(r: SeatResult) -> bool:
    """The seat's place is read at its end: destroyed (last), or from a reading within PLACEMENT_STALE turns of it."""
    return r.placement is not None and (r.end == End.DESTROYED or (
        r.placement_turn is not None and r.turn is not None and r.turn - r.placement_turn < PLACEMENT_STALE))


def placement_summary(rows: Sequence[SeatResult], fresh_only: bool = False) -> list[str]:
    """Per level, over the seats ended without a win (the tertiary goal, notes/improvement-loop.md): how often last,
    the median place, how many in the top third, how many placed by the referee's score reading (the rest by
    PLACED_BY), and our median Population as a share of the leader's."""
    out = []
    for level in [d.value for d in Difficulty] + [None]:
        mine = [r for r in rows if r.level == level and r.end not in (End.RUNNING, End.WON, End.CONQUERED) and r.placement is not None
                and r.spoiled is None
                and r.civs and (placed_fresh(r) or not fresh_only)]
        if not mine:
            continue
        last = sum(r.placement == r.civs for r in mine)
        third = sum(r.placement is not None and r.civs is not None and 3 * r.placement <= r.civs for r in mine)
        shares = [r.population_share for r in mine if r.population_share is not None]
        by_score = sum(r.placed_by == PLACED_BY_SCORE for r in mine)
        out.append(f"{level or '?':9} {len(mine):3} not won, placed: last {last} ({100 * last / len(mine):.0f} %), "
                   f"median place {statistics.median(r.placement or 0 for r in mine)} of "
                   f"{statistics.median(r.civs or 0 for r in mine)}, top third {third} ({100 * third / len(mine):.0f} %), "
                   f"{by_score} by the score"
                   + (f"; Population share of the leader's median {statistics.median(shares):.2f} ({len(shares)})"
                      if shares else ""))
    return out


def rules_kind(r: SeatResult) -> str:
    """The match's rules as the outcome rates are split by: simplified-combat (left out of every reading), bloodlust
    (conquest the only win) or neither."""
    rules = str(r.settings.get("rules") or "")
    return "simplified-combat" if "simplified-combat" in rules else "bloodlust" if "bloodlust" in rules else "non-bloodlust"


def match_summary(rows: Sequence[SeatResult]) -> list[str]:
    """Per level and rules kind, the outcome rates per match, judged by our best seat (the user's convention,
    2026-11-26): a win by any of our seats makes the match a win; otherwise our best-placed seat counts - destroyed
    when it was destroyed (every seat was), last when it came last."""
    seats: dict[tuple[str | None, str, str], list[SeatResult]] = {}
    for r in rows:
        if r.end != End.RUNNING and r.spoiled is None:
            seats.setdefault((r.level, rules_kind(r), r.match), []).append(r)
    out = []
    for level in [d.value for d in Difficulty] + [None]:
        for kind in ("non-bloodlust", "bloodlust", "simplified-combat"):
            matches = [mine for (lv, k, _), mine in seats.items() if lv == level and k == kind]
            if not matches:
                continue
            won = sum(any(r.end in (End.WON, End.CONQUERED) for r in mine) for mine in matches)
            best = [min(mine, key=lambda r: (r.end == End.DESTROYED, r.placement or 99)) for mine in matches
                    if not any(r.end in (End.WON, End.CONQUERED) for r in mine)]
            destroyed = sum(r.end == End.DESTROYED for r in best)
            last = sum(r.placement is not None and r.placement == r.civs for r in best)
            places = [r.placement for r in best if r.placement is not None]
            out.append(f"{level or '?':9} {kind:17} {len(matches):3} match(es): won {won} ({100 * won / len(matches):.0f} %); "
                       f"not won {len(best)}: best seat destroyed {destroyed}, last {last}"
                       + (f", median best place {statistics.median(places)}" if places else ""))
    return out


CAMPAIGN_EVENT = re.compile(r"CAMPAIGN #(\d+) (\w+) (BEGUN|DROPPED|REFINED|DONE)\b:? ?(.*)", re.S)
GOOD_DROP_TURNS = 20         # a drop counts good where a campaign of the seat's takes a city within this many turns
REBEGUN_TURNS = 2            # a campaign begun on a city this soon after one on it was dropped: the plan going round
BEGUN_ON = re.compile(r"against (.+?) \(")
REFINED_TO = re.compile(r"\bto (.+?) \(")


@dataclass
class CampaignTally:
    """How a seat's (or several's) campaigns went by their events (notes/campaigns-design.md, section 13): what was
    begun and on what, how soon it was given up, and whether the changes of plan led anywhere. Berserk is left out:
    it has its own readings."""
    seat_turns: int = 0
    begun: int = 0
    begun_no_odds: int = 0      # odds 0 in the account at BEGUN with a force in its strike
    begun_no_force: int = 0     # odds 0 at BEGUN because no attacker is tagged yet: the reckoning is the tagged force's,
                                # the vet's prospect (the force on hand and to come) is not in it - pass 372
    begun_unreckoned: int = 0   # no timing read yet at BEGUN: says nothing of the force
    taken: int = 0              # DONE, its city taken
    dropped: int = 0
    dropped_young: int = 0      # at age 2 or less
    rebegun: int = 0            # begun on a city a campaign on it was dropped from within REBEGUN_TURNS
    stage_over: int = 0
    refined_good: int = 0       # the last change of a campaign that took its city
    refined_bad: int = 0        # any change of a campaign that took none
    dropped_good: int = 0       # a city taken by a campaign of the seat's within GOOD_DROP_TURNS
    dropped_bad: int = 0

    def add(self, o: "CampaignTally") -> None:
        for k, v in vars(o).items():
            setattr(self, k, getattr(self, k) + v)

    def lines(self) -> list[str]:
        per100 = 100 / self.seat_turns if self.seat_turns else 0.0
        return [f"{self.seat_turns} seat-turns; begun {self.begun} ({self.begun * per100:.1f} per 100), at odds 0 "
                f"{self.begun_no_odds}, no force tagged yet {self.begun_no_force}, unreckoned {self.begun_unreckoned}; taken {self.taken} "
                f"({self.taken * per100:.2f} per 100, {self.taken / self.begun if self.begun else 0:.2f} per begun)",
                f"dropped {self.dropped}, at age <= 2 {self.dropped_young}, begun again on the city {self.rebegun}, stage over {self.stage_over}; good/bad "
                f"changes: refined {self.refined_good}/{self.refined_bad}, dropped {self.dropped_good}/{self.dropped_bad}"]


def _rebegun(events: Mapping[int, Sequence[tuple[str, int, str, Mapping[str, object]]]]) -> int:
    """The campaigns begun on a city within REBEGUN_TURNS of one on it being dropped."""
    drops: dict[str, list[int]] = {}
    for es in events.values():
        city = None
        for ev, turn, text, _ in es:
            found = BEGUN_ON.search(text) if ev == "BEGUN" else REFINED_TO.search(text) if ev == "REFINED" else None
            city = found[1] if found is not None else city
            if ev == "DROPPED" and city is not None:
                drops.setdefault(city, []).append(turn)
    count = 0
    for es in events.values():
        for ev, turn, text, _ in es:
            found = BEGUN_ON.search(text) if ev == "BEGUN" else None
            count += found is not None and any(0 <= turn - d <= REBEGUN_TURNS for d in drops.get(found[1], ()))
    return count


def _no_force(account: Mapping[str, object]) -> bool:
    """Whether a reckoning had no attacker in its strike: its `force` where logged, else (older logs) nothing to
    lose and no turn to wait - a strike with anyone in it costs losses or upkeep."""
    if "a_force" in account:
        return account["a_force"] == 0
    return account.get("a_to_complete") == 0 and account.get("a_strike_in") == 0


def campaign_tally(records: Iterable[Record]) -> CampaignTally:
    """The tally of one seat's records, in the order of their time."""
    turns: set[int] = set()
    events: dict[int, list[tuple[str, int, str, Mapping[str, object]]]] = {}
    for r in records:
        if r.about(Shared.METRICS) and r.turn is not None:
            turns.add(r.turn)
        m = CAMPAIGN_EVENT.match(r.text) if r.text.startswith("CAMPAIGN #") else None
        if m is not None and m[2] != "berserk":
            events.setdefault(int(m[1]), []).append((m[3], r.turn or 0, m[4], r.data or {}))
    t = CampaignTally(seat_turns=len(turns))
    t.rebegun = _rebegun(events)
    done = [turn for es in events.values() for ev, turn, text, _ in es if ev == "DONE" and "taken" in text[:70]]
    for es in events.values():
        taken = any(ev == "DONE" and "taken" in text[:70] for ev, _, text, _ in es)
        t.taken += taken
        refined = [e for e in es if e[0] == "REFINED"]
        t.refined_good += bool(taken and refined)
        t.refined_bad += 0 if taken else len(refined)
        for ev, turn, text, data in es:
            if ev == "BEGUN":
                t.begun += 1
                t.begun_unreckoned += data.get("a_reckoned") is False
                if data.get("a_odds") == 0:
                    if _no_force(data):
                        t.begun_no_force += 1
                    else:
                        t.begun_no_odds += 1
            elif ev == "DROPPED":
                t.dropped += 1
                age = data.get("a_age")
                t.dropped_young += isinstance(age, int) and age <= 2
                t.stage_over += "stage over" in text
                if any(turn <= d <= turn + GOOD_DROP_TURNS for d in done):
                    t.dropped_good += 1
                else:
                    t.dropped_bad += 1
    return t
