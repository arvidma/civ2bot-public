"""The scoreboard's model: each seat's records folded into a card.

What a bot tells the spectators is what it writes to its log, read from the match's kept log (`arena/logs/MATCH/
seatN.jsonl`, the log server's; docs/guides/logging.md) - the stream BOT only, never the library's or the game's:

- **its statements**: its records at IMPORTANT ("what changes the course of the match"), and those it marks for the
  spectators with the field `spectators=True` (`logs.SPECTATORS`), the latest `STATEMENTS`;
- **its figures**: the latest record of the topic METRICS, by its fields `people`, `government`, `cities`,
  `citizens`, `units` and `gold`;
- **its plan**: the text of its latest PLAN record, and that record's field `posture`;
- **its research**: the text of its latest RESEARCH record.

Any bot that logs these topics shows on the board (the Strategist does; `Shared` names them); one that logs none of
them shows its statements alone. The figures are the bot's own, read from the game's screens as any player's are:
the scoreboard never reads the game.

A seat's log is written in the bot's sandbox, so nothing in it is trusted: every field is checked for its kind, a
text has its control characters blanked and is cut at `TEXT_LIMIT`.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from civ2bot.logs import CONTROL, SPECTATORS, Level, Record, Stream

STATEMENTS = 6                       # statements kept on a card: the latest (the picture shows what fits)
STATEMENT_LEVEL = Level.IMPORTANT    # a bot's records at this level are its statements
TEXT_LIMIT = 300                     # characters of a text kept (the picture cuts it to its width anyway)
NAME_LIMIT = 40                      # characters of a name kept (a people, a government, a posture, a bot)
FIGURE_LIMIT = 10_000_000            # a figure above this is not one (a bot's log is not trusted)
_SPACES = re.compile(r"\s+")


class Shared(Enum):
    """The topics the scoreboard reads by name, besides the statements: any bot may log them (stream BOT)."""
    METRICS = "metrics"          # the turn's figures, in fields (`Figures`)
    PLAN = "plan"                # the turn's plan: its text is the plan line, its field `posture` the posture
    RESEARCH = "research"        # the research: its text


@dataclass(frozen=True)
class Figures:
    """A seat's headline figures, as its bot last logged them (METRICS). None: not logged."""
    people: str | None = None
    government: str | None = None
    cities: int | None = None
    citizens: int | None = None
    units: int | None = None
    gold: int | None = None


@dataclass(frozen=True)
class Statement:
    """One thing a bot said at STATEMENT_LEVEL: the turn it said it in, what about (its topic's name), the words."""
    turn: int | None
    topic: str
    text: str


@dataclass(frozen=True)
class SeatCard:
    """What the board shows of one seat: its bot's latest figures, plan, research and statements."""
    seat: int
    bot: str | None = None                 # the bot's name, as its records carry it
    turn: int | None = None                # the latest turn it wrote of
    figures: Figures = field(default_factory=Figures)
    posture: str | None = None
    plan: str | None = None
    research: str | None = None
    statements: tuple[Statement, ...] = ()

    def heard(self, r: Record) -> SeatCard:
        """The card with one more of the seat's records taken in (records of other streams change nothing)."""
        if r.stream is not Stream.BOT:
            return self
        later = r.turn is not None and (self.turn is None or r.turn > self.turn)
        card = replace(self, bot=_name(r.bot) or self.bot, turn=r.turn if later else self.turn)
        if r.topic == Shared.METRICS.name:
            card = replace(card, figures=_figures(r.data, self.figures))
        elif r.topic == Shared.PLAN.name:
            card = replace(card, plan=_text(r.text) or None, posture=_name(r.data.get("posture")) or self.posture)
        elif r.topic == Shared.RESEARCH.name:
            card = replace(card, research=_text(r.text) or None)
        if (r.level == STATEMENT_LEVEL or r.data.get(SPECTATORS) is True) and (said := _text(r.text)):
            card = replace(card, statements=(*self.statements, Statement(r.turn, r.topic, said))[-STATEMENTS:])
        return card


def fold(card: SeatCard, records: Iterable[Record]) -> SeatCard:
    """The card with the records taken in, in their order."""
    for r in records:
        card = card.heard(r)
    return card


@dataclass(frozen=True)
class Scoreboard:
    """The whole board: the match's name and one card per seat, seat 1 first."""
    match: str
    cards: tuple[SeatCard, ...]

    @property
    def turn(self) -> int | None:
        """The latest turn any seat wrote of."""
        return max((c.turn for c in self.cards if c.turn is not None), default=None)

    @property
    def bots(self) -> tuple[str, ...]:
        """The bots' names, each once, in seat order."""
        return tuple(dict.fromkeys(c.bot for c in self.cards if c.bot is not None))


# --- reading the match's log --------------------------------------------------------------------------------------

_WANTED = (f'"level":"{STATEMENT_LEVEL.name}"'.encode(), f'"{SPECTATORS}":true'.encode()) + tuple(f'"topic":"{t.name}"'.encode() for t in Shared)
_BOT = f'"stream":"{Stream.BOT.name}"'.encode()


class SeatLog:
    """A seat's kept log, followed: each `read` takes in the lines written since the last. Not a snapshot - it holds
    its place in the file; what it hands out (`card`) is one. A file begun again (another inode, or shorter than the
    place) is read from its start onto an empty card."""

    def __init__(self, folder: Path, seat: int) -> None:
        self.path = folder / f"seat{seat}.jsonl"
        self.card = SeatCard(seat)
        self._at = 0
        self._inode: int | None = None

    def read(self) -> SeatCard:
        try:
            st = self.path.stat()
        except OSError:
            return self.card
        if st.st_ino != self._inode or st.st_size < self._at:
            self.card, self._at, self._inode = SeatCard(self.card.seat), 0, st.st_ino
        if st.st_size == self._at:
            return self.card
        records: list[Record] = []
        try:
            with self.path.open("rb") as f:
                f.seek(self._at)
                for raw in f:
                    if not raw.endswith(b"\n"):
                        break                    # a line still being written: read whole next time
                    self._at += len(raw)
                    # the raw line looked at first: the kept log is mostly what the board does not show
                    if _BOT in raw and any(w in raw for w in _WANTED):
                        try:
                            records.append(Record.from_json(raw.decode("utf-8", errors="replace")))
                        except (ValueError, KeyError):
                            continue
        except OSError:
            pass
        self.card = fold(self.card, records)
        return self.card


class MatchLog:
    """The match's kept logs (one folder, `arena/logs/MATCH/`), one `SeatLog` per seat."""

    def __init__(self, folder: Path, match: str, seats: int) -> None:
        self.match = match
        self.seats = [SeatLog(folder, n) for n in range(1, seats + 1)]

    def read(self) -> Scoreboard:
        return Scoreboard(self.match, tuple(s.read() for s in self.seats))


# --- a field of an untrusted record --------------------------------------------------------------------------------

def _text(text: object, limit: int = TEXT_LIMIT) -> str:
    """A text to show: control characters blanked, white space made single, cut at `limit` characters."""
    if not isinstance(text, str):
        return ""
    clean = _SPACES.sub(" ", CONTROL.sub(" ", text[:limit * 2])).strip()
    return clean if len(clean) <= limit else clean[:limit - 1].rstrip() + "…"


def _name(v: object) -> str | None:
    return _text(v, NAME_LIMIT) or None


def _count(v: object) -> int | None:
    return v if type(v) is int and 0 <= v <= FIGURE_LIMIT else None


def _figures(data: Mapping[str, object], was: Figures) -> Figures:
    """The figures of a METRICS record; a field missing or not of its kind keeps what was known."""
    def count(key: str, old: int | None) -> int | None:
        new = _count(data.get(key))
        return old if new is None else new
    return Figures(_name(data.get("people")) or was.people, _name(data.get("government")) or was.government,
                   count("cities", was.cities), count("citizens", was.citizens), count("units", was.units),
                   count("gold", was.gold))

