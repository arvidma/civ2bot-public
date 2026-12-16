"""The log server: takes in every source's outbox, keeps what the rules say, and holds the last turns in full.

One runs on the host for all matches (`tools/logs.py serve`; `tools/arena.py` and `tools/bulk.py` start it when it
is not running: `ensure_running`). It reads the data directories under arena/ - a seat's, a referee's, a
supervisor's (`logstore.SOURCE_DIR`) - where each writer's records wait as JSON lines (`logs.Outbox`), and the stack
dumps beside them. The bots need no way out of their sandbox for it: the seat's data directory is already theirs.

Each record is filed twice over:
- in the recorder (MATCH/recent/SOURCE/TURN.jsonl), whatever its level: the last `RECORDER_TURNS` turns of each
  source in full, so that what led up to something odd can be read after it was seen;
- in the kept log (MATCH/SOURCE.jsonl) when the rules keep its level (rules.toml, read again when it changes).
A file of the outbox that a newer one follows and that has been read to its end is removed; the place reached in each
is kept in state.json, so that a server started again goes on where it was.
"""
from __future__ import annotations

import fcntl
import gzip
import json
import shutil
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from civ2bot.logs import TOPIC_NAME, ApiTopic, Level, OUTBOX_DIR, Record, Stream
from .arena import ARENA_DIR
from .logstore import (DEFAULT_MATCH, LOCK_FILE, LOGS_DIR, MATCH_BUDGET, RECENT_DIR, RECORDER_BYTES, RECORDER_TURNS,
                       RULES_FILE, SOURCE_DIR, STATE_FILE, TOPICS_FILE, LogServerTopic, Rule, RulesError, level_for,
                       read_rules, recorded, usage, data_dirs)
from civ2bot.dev.host import ROOT

POLL = 0.5                           # seconds between looks at the outboxes
BUDGET_EVERY = 300.0                 # seconds between looks at each match's disk use (logstore.usage)
CHUNK = 16 * 1024 * 1024             # bytes of an outbox file read at a time: a line longer than this is dropped
PASSES = 8                           # chunks of one outbox file read in one look
TOPICS_PER_STREAM = 200              # topics a stream may declare: a bot's outbox is written in its sandbox
STATE_EVERY = 5.0                    # seconds between writes of state.json
STACKS = re.compile(r"stacks-\d+\.txt")
SERVER_MATCH, SERVER_SOURCE = "_server", "logserver"


@dataclass
class _Source:
    match: str
    source: str
    outbox: Path
    kept: TextIO | None = None
    recent: dict[int, TextIO] = field(default_factory=dict)


class LogServer:
    def __init__(self) -> None:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.sources: dict[Path, _Source] = {}
        try:
            self.offsets: dict[str, int] = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.offsets = {}
        try:
            kept = json.loads(TOPICS_FILE.read_text(encoding="utf-8"))
            self.topics: dict[str, set[str]] = {k: set(v) for k, v in kept.items()}
        except (OSError, ValueError):
            self.topics = {}
        self.topics_changed = False
        self.rules: tuple[Rule, ...] = ()
        self.rules_mtime: float | None = -1.0
        self.state_written = 0.0
        self.own = _Source(SERVER_MATCH, SERVER_SOURCE, Path())
        self.budget_looked = 0.0
        self.budget_said: dict[str, float] = {}

    # --- the server's own word ---------------------------------------------------------------------------------
    def say(self, level: Level, topic: LogServerTopic, text: str, **data: object) -> None:
        r = Record(time.time(), level, Stream.LOGSERVER, topic.name, text, None, None, data)
        self._file(self.own, r, keep=True)
        if level >= Level.WARNING:
            print(r.as_text(), file=sys.stderr, flush=True)

    # --- the rules ---------------------------------------------------------------------------------------------
    def load_rules(self) -> None:
        try:
            mtime: float | None = RULES_FILE.stat().st_mtime
        except OSError:
            mtime = None
        if mtime == self.rules_mtime:
            return
        self.rules_mtime = mtime
        try:
            self.rules = read_rules()
            self.say(Level.INFO, LogServerTopic.RULES, f"{len(self.rules)} rules in force",
                     rules=[str(r) for r in self.rules])
        except RulesError as e:
            # the rules kept are those before the change: a wrong name must not turn the log off or up
            self.say(Level.ERROR, LogServerTopic.RULES, f"the rules file is refused, the rules before it hold: {e}")
            if not self.rules:
                from .logstore import DEFAULT_RULES
                self.rules = DEFAULT_RULES

    # --- intake ------------------------------------------------------------------------------------------------
    def scan(self) -> None:
        for d in ARENA_DIR.iterdir() if ARENA_DIR.is_dir() else ():
            m = SOURCE_DIR.fullmatch(d.name)
            if m is None or not (d / OUTBOX_DIR).is_dir():
                continue
            outbox = d / OUTBOX_DIR
            if outbox not in self.sources:
                self.sources[outbox] = _Source(m["match"] or DEFAULT_MATCH, m["source"], outbox)

    def take_in(self) -> int:
        """One look at every outbox: what has come is filed. The number of records filed."""
        n = 0
        for src in list(self.sources.values()):
            try:
                n += self._take_outbox(src)
            except OSError as e:
                self.say(Level.WARNING, LogServerTopic.INTAKE, f"{src.outbox}: {e}")
        return n

    def _take_outbox(self, src: _Source) -> int:
        if not src.outbox.is_dir():
            del self.sources[src.outbox]
            self._close(src)
            return 0
        if src.kept is not None and not (LOGS_DIR / src.match / f"{src.source}.jsonl").exists():
            self._close(src)                            # the match's log was set aside (logstore.archive)
        files = sorted(p for p in src.outbox.glob("*.jsonl"))
        n = 0
        for i, path in enumerate(files):
            key = str(path)
            at = self.offsets.get(key, 0)
            size = path.stat().st_size
            for _ in range(PASSES):                     # a writer that never stops is read again next time round
                if size <= at:
                    break
                with path.open("rb") as f:
                    f.seek(at)
                    chunk = f.read(min(size - at, CHUNK))
                complete = chunk[:chunk.rfind(b"\n") + 1]
                if not complete:
                    if len(chunk) < CHUNK:
                        break                           # a line being written: the rest comes later
                    complete = chunk                    # a line longer than any record: dropped
                    at += len(complete)
                    self.offsets[key] = at
                    continue
                at += len(complete)
                self.offsets[key] = at
                for line in complete.decode("utf-8", errors="replace").splitlines():
                    n += self._line(src, line)
                size = path.stat().st_size
            if i < len(files) - 1 and at >= path.stat().st_size:
                path.unlink(missing_ok=True)            # read to its end, and a newer one is being written
                self.offsets.pop(key, None)
        for path in src.outbox.glob("stacks-*.txt"):
            if STACKS.fullmatch(path.name):
                n += self._stacks(src, path)
        return n

    def _line(self, src: _Source, line: str) -> int:
        try:
            d = json.loads(line)
        except ValueError:
            return 0
        if isinstance(d, dict) and "declare" in d:
            stream, names = d["declare"], d.get("topics")
            if stream not in Stream.__members__ or not isinstance(names, list):
                return 0
            fresh = {t for t in names if isinstance(t, str) and TOPIC_NAME.fullmatch(t)}
            known = self.topics.setdefault(stream, set())
            if not fresh <= known and len(known | fresh) <= TOPICS_PER_STREAM:
                known |= fresh
                self.topics_changed = True
            return 0
        try:
            r = Record.from_json(line)
        except ValueError:
            return 0
        self._file(src, r)
        return 1

    def _stacks(self, src: _Source, path: Path) -> int:
        """A stack dump the watchdog had written: one record (stream API, topic WATCHDOG), and the file emptied."""
        try:
            with path.open("rb") as f:
                text = f.read(CHUNK).decode("utf-8", errors="replace")
        except OSError:
            return 0
        if not text.strip():
            if time.time() - path.stat().st_mtime > 86400:
                path.unlink(missing_ok=True)            # a process long gone
            return 0
        with path.open("r+") as f:
            f.truncate(0)
        turn = max(src.recent, default=None)
        r = Record(time.time(), Level.ERROR, Stream.API, ApiTopic.WATCHDOG.name,
                   "the bot's threads' stacks: it wrote nothing for a long while, or was asked (SIGUSR1)", turn, None,
                   {"stacks": text})
        self._file(src, r)
        return 1

    # --- filing ------------------------------------------------------------------------------------------------
    def _file(self, src: _Source, r: Record, keep: bool = False) -> None:
        line = r.to_json() + "\n"
        if r.turn is not None and src is not self.own:
            self._record(src, r.turn, line)
        if keep or r.level >= level_for(self.rules, src.match, src.source, r):
            if src.kept is None:
                folder = LOGS_DIR / src.match
                folder.mkdir(parents=True, exist_ok=True)
                src.kept = (folder / f"{src.source}.jsonl").open("a", encoding="utf-8", buffering=1)
            src.kept.write(line)

    def _record(self, src: _Source, turn: int, line: str) -> None:
        """Into the recorder. A turn's file is plain while the turn is among the last two (a turn's summary comes as
        the next begins) and compressed after; a late record for a compressed turn is added to it as it is."""
        f = src.recent.get(turn)
        if f is None:
            folder = LOGS_DIR / src.match / RECENT_DIR / src.source
            folder.mkdir(parents=True, exist_ok=True)
            packed = folder / f"{turn}.jsonl.gz"
            if packed.exists() and src.recent and turn < max(src.recent):
                with gzip.open(packed, "at", encoding="utf-8") as g:
                    g.write(line)
                return
            f = (folder / f"{turn}.jsonl").open("a", encoding="utf-8", buffering=1)
            src.recent[turn] = f
            self._trim(src, folder, turn)
        f.write(line)

    def _trim(self, src: _Source, folder: Path, newest: int) -> None:
        """The recorder's files of a source as a new turn begins: the plain ones but the last two compressed, and
        no more than RECORDER_TURNS turns or RECORDER_BYTES bytes held (the oldest go first, never the newest nor the
        one being written - a match resumed from a save writes turns below the newest held)."""
        for t in [t for t in src.recent if t < newest - 1]:
            src.recent.pop(t).close()
            plain = folder / f"{t}.jsonl"
            if plain.exists():
                with plain.open("rb") as fin, gzip.open(folder / f"{t}.jsonl.gz", "ab") as out:
                    shutil.copyfileobj(fin, out)
                plain.unlink()
        held = sorted(recorded(folder).items())
        count = len(held)
        total = sum(sum(p.stat().st_size for p in paths) for _, paths in held)
        for t, paths in held[:-1]:
            if count <= RECORDER_TURNS and total <= RECORDER_BYTES:
                break
            if t == newest:
                continue
            if t in src.recent:
                src.recent.pop(t).close()
            for path in paths:
                total -= path.stat().st_size
                path.unlink(missing_ok=True)
            count -= 1

    def _close(self, src: _Source) -> None:
        if src.kept is not None:
            src.kept.close()
            src.kept = None
        for f in src.recent.values():
            f.close()
        src.recent.clear()

    def close(self) -> None:
        """Every file the server holds open, closed."""
        for src in [*self.sources.values(), self.own]:
            self._close(src)

    # --- state -------------------------------------------------------------------------------------------------
    def write_state(self, force: bool = False) -> None:
        if not force and time.time() - self.state_written < STATE_EVERY:
            return
        self.state_written = time.time()
        live = {k: v for k, v in self.offsets.items() if Path(k).exists()}
        _write_json(STATE_FILE, live)
        if self.topics_changed:
            _write_json(TOPICS_FILE, {k: sorted(v) for k, v in self.topics.items()})
            self.topics_changed = False

    def check_budget(self) -> None:
        """Each match with a source being taken in, weighed against MATCH_BUDGET: one over it is said (an ERROR of
        the server's own) once an hour while it stays over."""
        now = time.time()
        if now - self.budget_looked < BUDGET_EVERY:
            return
        self.budget_looked = now
        for match in sorted({src.match for src in self.sources.values()}):
            use = usage(match)
            if use.total > MATCH_BUDGET and now - self.budget_said.get(match, 0.0) > 3600:
                self.budget_said[match] = now
                self.say(Level.ERROR, LogServerTopic.BUDGET, f"{match} holds {use.total / 1e6:.0f} MB of logs, saves "
                         f"and data, over its budget of {MATCH_BUDGET / 1e6:.0f} MB", match=match, **use.fields())

    def run(self) -> None:
        self.load_rules()
        while True:
            self.load_rules()
            self.scan()
            self.take_in()
            self.write_state()
            self.check_budget()
            time.sleep(POLL)


def _write_json(path: Path, value: object) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    tmp.replace(path)


def serve() -> int:
    """Runs the log server in this process until it is stopped. A second one refuses to start."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    lock = LOCK_FILE.open("a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("a log server is running already", file=sys.stderr)
        return 1
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    server = LogServer()
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        server.write_state(force=True)
        server.close()
    return 0


def drained(match: str, timeout: float = 60.0) -> bool:
    """Whether the log server has taken in everything the match's sources wrote (their outboxes read to the end, by
    its state.json), waiting up to `timeout` seconds. False at once when no log server runs."""
    end = time.time() + timeout
    while running_pid() is not None:
        try:
            offsets = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            offsets = {}
        waiting = [p for d in data_dirs(match) for p in (d / OUTBOX_DIR).glob("*.jsonl")
                   if p.stat().st_size > offsets.get(str(p), 0)]
        if not waiting:
            return True
        if time.time() > end:
            return False
        time.sleep(1.0)
    return False


def running_pid() -> int | None:
    """The running log server's process, or None."""
    if not LOCK_FILE.exists():
        return None
    with LOCK_FILE.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            text = lock.read().strip()
            return int(text) if text.isdigit() else -1
        fcntl.flock(lock, fcntl.LOCK_UN)
    return None


def ensure_running() -> int:
    """The log server's process: the one running, or one started now, detached, its stderr in arena/logs/server.err."""
    pid = running_pid()
    if pid is not None:
        return pid
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    err = (LOGS_DIR / "server.err").open("a")
    proc = subprocess.Popen([sys.executable, str(ROOT / "tools" / "logs.py"), "serve"], cwd=ROOT,
                            stdin=subprocess.DEVNULL, stdout=err, stderr=err, start_new_session=True)
    for _ in range(50):
        if running_pid() is not None:
            break
        time.sleep(0.1)
    return proc.pid
