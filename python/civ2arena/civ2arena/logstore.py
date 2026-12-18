"""The log's store on the host: where the log server files the records, the rules it keeps them by, and how they are
read back (tools/logs.py, and every tool that looks at a match's log).

    arena/logs/
      rules.toml                     what is kept: the least level, by match, source, stream, bot and topic (`Rule`)
      topics.json                    the topics each stream has declared (checked against the rules)
      state.json                     the log server's place in each outbox
      server.lock                    held by the running log server
      MATCH/SOURCE.jsonl             the records kept by the rules
      MATCH/recent/SOURCE/TURN.jsonl every record of the last RECORDER_TURNS turns, whatever the rules (the recorder)

MATCH is the match's name (`DEFAULT_MATCH` for the match without one); SOURCE is `seatN`, `referee` or `supervisor`.
A record is read back with the match and source it came from (`Entry`). The turns the recorder holds are read from
it, the others from what was kept: reading a recent turn shows everything that happened in it.
"""
from __future__ import annotations

import fcntl
import fnmatch
import gzip
import json
import shutil
import re
import time
import tomllib
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from civ2bot.logs import ApiTopic, Level, Record, Stream, WireTopic
from .arena import ARENA_DIR, COVERAGE_DIR
from .arena import DEFAULT_MATCH as DEFAULT_MATCH, LOGS_DIR as LOGS_DIR   # the match without a name; the store

RULES_FILE = LOGS_DIR / "rules.toml"
TOPICS_FILE = LOGS_DIR / "topics.json"
STATE_FILE = LOGS_DIR / "state.json"
LOCK_FILE = LOGS_DIR / "server.lock"
RECENT_DIR = "recent"
FINISH_LOCK = ".finish.lock"        # held while a match's log is compacted (finish): one compaction at a time
RECORDER_TURNS = 5                   # turns of each source the recorder holds in full ...
RECORDER_BYTES = 60 * 1024 * 1024    # ... in no more than so many bytes (the oldest turns go first)
MATCH_BUDGET = 1_000_000_000         # bytes a running match may hold: logs, outboxes, data, saves (the log server warns)
FINISHED_BUDGET = 25_000_000         # ... and what may be left of it once it has ended in order (`finish`)
SAVES_DIR = ARENA_DIR.parent / "saves"
#: a source's data directory under arena/: its match's name (none for the default match) and the source
SOURCE_DIR = re.compile(r"(?:(?P<match>[a-z][a-z0-9]{0,15})-)?(?P<source>seat\d+|referee|supervisor)")


class LogServerTopic(Enum):
    """What the log server says of its own work (filed under the match `_server`, source `logserver`)."""
    RULES = "rules"              # the rules read, or refused
    INTAKE = "intake"            # an outbox that could not be read
    BUDGET = "budget"            # a match's disk use over its budget (MATCH_BUDGET)


@dataclass(frozen=True)
class Entry:
    """A record read back, with the match and the source it came from."""
    match: str
    source: str
    record: Record


@dataclass(frozen=True)
class Rule:
    """The least level kept of the records the rule's selectors match (None: any). The most specific rule - the one
    with the most selectors - decides; of two as specific, the later. `match` and `source` may be glob patterns."""
    level: Level
    match: str | None = None
    source: str | None = None
    stream: Stream | None = None
    bot: str | None = None
    topic: str | None = None

    @property
    def specificity(self) -> int:
        return sum(x is not None for x in (self.match, self.source, self.stream, self.bot, self.topic))

    def selects(self, match: str, source: str, r: Record) -> bool:
        return ((self.match is None or fnmatch.fnmatchcase(match, self.match))
                and (self.source is None or fnmatch.fnmatchcase(source, self.source))
                and (self.stream is None or self.stream is r.stream)
                and (self.bot is None or self.bot == r.bot)
                and (self.topic is None or self.topic == r.topic))

    def to_toml(self) -> str:
        lines = ["[[rule]]"]
        for name in ("match", "source", "bot", "topic"):
            v = getattr(self, name)
            if v is not None:
                lines.append(f"{name} = {json.dumps(v)}")
        if self.stream is not None:
            lines.append(f'stream = "{self.stream.name}"')
        lines.append(f'level = "{self.level.name}"')
        return "\n".join(lines)

    def __str__(self) -> str:
        sel = " ".join(f"{k}={v}" for k, v in (("match", self.match), ("source", self.source),
                                                ("stream", self.stream.name if self.stream else None),
                                                ("bot", self.bot), ("topic", self.topic)) if v is not None)
        return f"{sel or '(everything)'} → {self.level.name}"


#: what is kept where the rules file says nothing more specific: the decisions and what is graver, of every stream
#: but the commands to the game (the recorder holds those of the last turns)
DEFAULT_RULES = (Rule(Level.INFO), Rule(Level.FATAL, stream=Stream.WIRE))


class RulesError(ValueError):
    pass


def declared_topics() -> dict[Stream, set[str]]:
    """The topics of each stream: the library's own, and those the bots, the referee and the supervisor have declared."""
    out: dict[Stream, set[str]] = {s: set() for s in Stream}
    out[Stream.API] |= {t.name for t in ApiTopic}
    out[Stream.WIRE] |= {t.name for t in WireTopic}
    out[Stream.LOGSERVER] |= {t.name for t in LogServerTopic}
    try:
        kept = json.loads(TOPICS_FILE.read_text(encoding="utf-8"))
        for stream, names in kept.items():
            if stream in Stream.__members__:
                out[Stream[stream]] |= set(names)
    except (OSError, ValueError):
        pass
    return out


def parse_rules(text: str, topics: dict[Stream, set[str]] | None = None) -> tuple[Rule, ...]:
    """The rules of a rules file, every name checked: a level, a stream, a topic the stream has declared. A file with
    one wrong name is refused as a whole, with the names that would do."""
    topics = topics if topics is not None else declared_topics()
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise RulesError(f"the rules file is not TOML: {e}") from None
    unknown = set(doc) - {"rule"}
    if unknown:
        raise RulesError(f"the rules file holds {sorted(unknown)}: only [[rule]] tables")
    rules = []
    for i, d in enumerate(doc.get("rule", []), 1):
        extra = set(d) - {"level", "match", "source", "stream", "bot", "topic"}
        if extra:
            raise RulesError(f"rule {i}: no such selector {sorted(extra)} (level, match, source, stream, bot, topic)")
        level_name = d.get("level")
        if level_name not in Level.__members__:
            raise RulesError(f"rule {i}: level {level_name!r} is none of {', '.join(Level.__members__)}")
        stream = None
        if "stream" in d:
            if d["stream"] not in Stream.__members__:
                raise RulesError(f"rule {i}: stream {d['stream']!r} is none of {', '.join(Stream.__members__)}")
            stream = Stream[d["stream"]]
        topic = d.get("topic")
        if topic is not None:
            known = topics[stream] if stream is not None else set().union(*topics.values())
            if topic not in known:
                where = f"stream {stream.name}" if stream is not None else "any stream"
                raise RulesError(f"rule {i}: topic {topic!r} is not declared in {where}; known: {', '.join(sorted(known))}")
        rules.append(Rule(Level[level_name], d.get("match"), d.get("source"), stream, d.get("bot"), topic))
    return tuple(rules)


def read_rules() -> tuple[Rule, ...]:
    """The rules in force: the defaults, then the rules file's (a more specific rule overrides a default)."""
    try:
        text = RULES_FILE.read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_RULES
    return DEFAULT_RULES + parse_rules(text)


def level_for(rules: Iterable[Rule], match: str, source: str, r: Record) -> Level:
    """The least level kept of this record's kind: the most specific rule that selects it, the later of equals."""
    best: Rule | None = None
    for rule in rules:
        if rule.selects(match, source, r) and (best is None or rule.specificity >= best.specificity):
            best = rule
    return best.level if best is not None else Level.INFO


def write_rules(rules: Iterable[Rule]) -> None:
    """The rules file anew (the defaults are not written: they hold anyway)."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    header = ("# What the log server keeps: the least level of the records each rule's selectors match.\n"
              "# Selectors: match, source (globs), stream, bot, topic. The most specific rule wins; of equals, the later.\n"
              "# Defaults: everything at INFO, stream WIRE at FATAL (the recorder keeps the last turns in full).\n"
              "# Edit with tools/logs.py rules; a file with a name that is not known is refused whole.\n\n")
    text = header + "\n\n".join(r.to_toml() for r in rules if r not in DEFAULT_RULES) + "\n"
    parse_rules(text)
    tmp = RULES_FILE.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(RULES_FILE)


# --- reading back ------------------------------------------------------------------------------------------------

def match_dir(match: str) -> Path:
    return LOGS_DIR / match


def matches() -> list[str]:
    """The matches with a log, newest first."""
    if not LOGS_DIR.is_dir():
        return []
    found = [d for d in LOGS_DIR.iterdir() if d.is_dir() and not d.name.startswith(".")]
    return [d.name for d in sorted(found, key=lambda d: d.stat().st_mtime, reverse=True)]


def sources(match: str) -> list[str]:
    d = match_dir(match)
    names = {p.name.split(".")[0] for p in d.glob("*.jsonl*")} | {p.name for p in (d / RECENT_DIR).glob("*")
                                                                   if p.is_dir()}
    return sorted(names, key=lambda s: (not s.startswith("seat"), len(s), s))


def recorded(folder: Path) -> dict[int, list[Path]]:
    """The recorder's files in a source's folder by turn: TURN.jsonl while plain, TURN.jsonl.gz once compressed."""
    out: dict[int, list[Path]] = {}
    for p in folder.glob("*.jsonl*"):
        stem = p.name.split(".")[0]
        if stem.isdigit() and p.name in (f"{stem}.jsonl", f"{stem}.jsonl.gz"):
            out.setdefault(int(stem), []).append(p)
    return out


UNREADABLE = (OSError, EOFError, zlib.error)
"""What reading a kept log can raise: a file cut short or with blocks interleaved (b549 seat1, two compactions at
once before FINISH_LOCK) gives what came before the fault, not a traceback for the whole report."""


def recent_turns(match: str, source: str) -> list[int]:
    return sorted(recorded(match_dir(match) / RECENT_DIR / source))


def kept_files(match: str, source: str) -> list[Path]:
    """A source's kept log: compressed (a match finished) and plain."""
    d = match_dir(match)
    return [p for p in (d / f"{source}.jsonl.gz", d / f"{source}.jsonl") if p.exists()]


def _lines(path: Path) -> Iterator[Record]:
    try:
        with (gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open(encoding="utf-8")) as f:
            for line in f:
                if line.endswith("\n"):
                    try:
                        yield Record.from_json(line)
                    except (ValueError, KeyError):
                        continue
    except UNREADABLE:
        return


def scan(match: str, source: str, topics: Iterable[str]) -> Iterator[Record]:
    """A source's records of these topics, kept and in the recorder, in the order the files hold them - looked for in
    the raw lines first, which is what makes reading every match of a campaign quick. The recorder and the kept log
    hold a turn's INFO twice: each record comes once."""
    wanted = tuple(f'"topic":"{t}"'.encode() for t in topics)
    folder = match_dir(match)
    paths = kept_files(match, source) + [p for ps in recorded(folder / RECENT_DIR / source).values() for p in ps]
    seen: set[tuple[float, str]] = set()
    for path in paths:
        try:
            with (gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")) as f:
                for raw in f:
                    if not any(w in raw for w in wanted):
                        continue
                    try:
                        r = Record.from_json(raw.decode("utf-8", errors="replace"))
                    except (ValueError, KeyError):
                        continue
                    if (r.time, r.text) not in seen:
                        seen.add((r.time, r.text))
                        yield r
        except UNREADABLE:
            continue


@dataclass(frozen=True)
class Query:
    """Which records: every selector None is any. `turns` an inclusive range."""
    match: str
    source: str | None = None
    level: Level = Level.TRACE
    stream: Stream | None = None
    topic: str | None = None
    bot: str | None = None
    turns: tuple[int, int] | None = None
    since: float | None = None

    def wants(self, r: Record) -> bool:
        return (r.level >= self.level
                and (self.stream is None or r.stream is self.stream)
                and (self.topic is None or r.topic == self.topic)
                and (self.bot is None or r.bot == self.bot)
                and (self.turns is None or (r.turn is not None and self.turns[0] <= r.turn <= self.turns[1]))
                and (self.since is None or r.time >= self.since))


def read(q: Query) -> list[Entry]:
    """The records the query asks for, of each source, in the order of their time: the recorder's turns from the
    recorder (everything), the rest from what was kept."""
    out: list[Entry] = []
    for source in ([q.source] if q.source is not None else sources(q.match)):
        recent = set(recent_turns(q.match, source))
        if q.turns is not None:
            recent = {t for t in recent if q.turns[0] <= t <= q.turns[1]}
        for path in kept_files(q.match, source):
            for r in _lines(path):
                if (r.turn is None or r.turn not in recent) and q.wants(r):
                    out.append(Entry(q.match, source, r))
        held = recorded(match_dir(q.match) / RECENT_DIR / source)
        for t in sorted(recent):
            for path in held.get(t, []):
                for r in _lines(path):
                    if q.wants(r):
                        out.append(Entry(q.match, source, r))
    out.sort(key=lambda e: e.record.time)
    return out


def last(match: str, source: str, count: int, level: Level = Level.INFO) -> list[Entry]:
    """The last `count` records of a source at `level` and above."""
    return read(Query(match, source, level))[-count:]


def follow(q: Query, poll: float = 0.5) -> Iterator[Entry]:
    """The records as they are filed, from now on (the recorder's files, so every level can be followed whatever the
    rules keep). Runs until interrupted."""
    offsets: dict[Path, int] = {}
    start = time.time()
    while True:
        base = match_dir(q.match) / RECENT_DIR
        folders = [base / q.source] if q.source is not None else [p for p in base.glob("*") if p.is_dir()]
        batch: list[Entry] = []
        for folder in folders:
            for path in sorted(folder.glob("*.jsonl")):
                at = offsets.get(path)
                if at is None:
                    at = path.stat().st_size if path.stat().st_mtime < start else 0
                with path.open(encoding="utf-8") as f:
                    f.seek(at)
                    chunk = f.read()
                complete = chunk[:chunk.rfind("\n") + 1]
                offsets[path] = at + len(complete.encode("utf-8"))
                for line in complete.splitlines():
                    try:
                        r = Record.from_json(line)
                    except (ValueError, KeyError):
                        continue
                    if q.wants(r):
                        batch.append(Entry(q.match, folder.name, r))
        for e in sorted(batch, key=lambda e: e.record.time):
            yield e
        time.sleep(poll)


def archive(match: str) -> Path | None:
    """Sets a match's log aside (MATCH.YYYYmmdd-HHMMSS) before a new match of the same name begins; None if it had none."""
    d = match_dir(match)
    if not d.is_dir():
        return None
    dest = d.with_name(f"{match}.{time.strftime('%Y%m%d-%H%M%S')}")
    d.rename(dest)
    return dest


@dataclass(frozen=True)
class Usage:
    """What a match holds on the disk, in bytes: its log (kept, recorder), the outboxes and data directories of its
    sources, and its saves kept in saves/."""
    kept: int
    recorder: int
    data: int
    saves: int
    coverage: int = 0

    @property
    def total(self) -> int:
        return self.kept + self.recorder + self.data + self.saves + self.coverage

    def fields(self) -> dict[str, int]:
        return {"kept": self.kept, "recorder": self.recorder, "data": self.data, "saves": self.saves,
                "coverage": self.coverage}


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def data_dirs(match: str) -> list[Path]:
    """The match's sources' data directories under arena/ (seats, referee, supervisor)."""
    prefix = "" if match == DEFAULT_MATCH else f"{match}-"
    return [d for d in ARENA_DIR.glob(f"{prefix}*") if d.is_dir() and (m := SOURCE_DIR.fullmatch(d.name)) is not None
            and (m["match"] or DEFAULT_MATCH) == match]


def match_saves(match: str) -> list[Path]:
    """The match's saves kept in saves/ (NAME-auto-tNNN.net, -2 ... for a resumed match's)."""
    if match == DEFAULT_MATCH:
        return []
    return [p for p in SAVES_DIR.glob(f"{match}-auto-t*") if p.is_file()]


def usage(match: str) -> Usage:
    d = match_dir(match)
    recorder = _size(d / RECENT_DIR)
    return Usage(_size(d) - recorder, recorder, sum(_size(x) for x in data_dirs(match)),
                 sum(_size(p) for p in match_saves(match)), sum(_size(p) for p in coverage_of(match)))


def coverage_of(match: str) -> list[Path]:
    """The match's records of what it exercised (arena/coverage/: a directory a container, or the one file they are
    merged into when the match is finished)."""
    if match == DEFAULT_MATCH:
        return []
    return [p for p in COVERAGE_DIR.glob(f"{match}-*") if p.is_dir()] + \
        [p for p in (COVERAGE_DIR / f"{match}.json",) if p.exists()]


def merge_coverage(match: str) -> None:
    """A finished match's coverage records - a file a run of each container - merged into one (their union: what
    tools/coverage.py reads of them), the directories removed."""
    dirs = [p for p in coverage_of(match) if p.is_dir()]
    if not dirs:
        return
    seen: dict[str, set[str]] = {"functions": set(), "dialogs": set(), "windows": set()}
    for f in [f for d in dirs for f in d.rglob("*.json")] + [COVERAGE_DIR / f"{match}.json"]:
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for k in seen:
            seen[k] |= set(data.get(k, ()))
    (COVERAGE_DIR / f"{match}.json").write_text(json.dumps({k: sorted(v) for k, v in seen.items()}))
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)


SAVE_TURN = re.compile(r"auto-t(\d+)")
SAVES_EVERY = 25                     # a finished match keeps a save every so many turns ...
SAVES_LAST = 3                       # ... and its last few


def thin_saves(match: str) -> list[Path]:
    """A finished match's saves thinned out: one every SAVES_EVERY turns and the last SAVES_LAST are kept, the rest
    removed. The ones removed."""
    by_turn = sorted(((int(m.group(1)), p) for p in match_saves(match) if (m := SAVE_TURN.search(p.name))),
                     key=lambda tp: (tp[0], tp[1].name))
    keep = {p for _, p in by_turn[-SAVES_LAST:]} | {p for t, p in by_turn if t % SAVES_EVERY == 0}
    gone = [p for _, p in by_turn if p not in keep]
    for p in gone:
        p.unlink(missing_ok=True)
    return gone


def finish(match: str) -> Usage:
    """A match ended in order: its log compacted - the recorder gone, the kept log of each source compressed - its
    saves thinned, its coverage records merged, and its sources' data directories removed (what they held that is worth keeping, a revived seat's
    evidence, moved into the log's folder first). What is left of it."""
    d = match_dir(match)
    d.mkdir(parents=True, exist_ok=True)
    # one at a time: the bulk service takes an ended match down while a hand may too, and two compressions appending
    # to one .gz interleave their blocks (b549's seat1.jsonl.gz, unreadable past its first megabyte)
    with (d / FINISH_LOCK).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        shutil.rmtree(d / RECENT_DIR, ignore_errors=True)
        for plain in d.glob("*.jsonl"):
            with plain.open("rb") as fin, gzip.open(plain.with_name(plain.name + ".gz"), "ab") as out:
                shutil.copyfileobj(fin, out)
            plain.unlink()
        try:
            return _finish_rest(match, d)
        finally:
            (d / FINISH_LOCK).unlink(missing_ok=True)   # (one waiting on it goes on after, and finds nothing to pack)


BOT_LOG = "bot.log"           # an old runner's own log in the seat's data directory (kept by finish)


def _finish_rest(match: str, d: Path) -> Usage:
    """finish's second half, under its lock: the data directories' evidence kept, the saves thinned, the coverage
    merged."""
    for folder in data_dirs(match):
        evidence = [p for p in folder.glob("revived-*") if p.is_file()]
        if evidence:
            (d / "evidence" / folder.name).mkdir(parents=True, exist_ok=True)
            for p in evidence:
                shutil.move(str(p), d / "evidence" / folder.name / p.name)
        # the log of a bot whose library predates the log store (its runner writes bot.log in the data directory: an
        # older Strategist on its era's copy, arena.py start --seat-library) - the only record of its play
        own = folder / BOT_LOG
        if own.is_file():
            (d / "evidence" / folder.name).mkdir(parents=True, exist_ok=True)
            with own.open("rb") as fin, gzip.open(d / "evidence" / folder.name / f"{BOT_LOG}.gz", "ab") as out:
                shutil.copyfileobj(fin, out)
        shutil.rmtree(folder, ignore_errors=True)
    thin_saves(match)
    merge_coverage(match)
    return usage(match)


def match_name(arena_name: str | None) -> str:
    """The log's name of a match (tools/arena.py's --game-name; None or '' for the match without one)."""
    return arena_name or DEFAULT_MATCH
