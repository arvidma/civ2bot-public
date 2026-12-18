"""The runner in the bot sandbox: connects a bot package to a game instance and lets it play.

    python -m civ2bot.run --bot /bot --host game1 [--port 4950] [--turns 500]

The token for the bot server is read from the environment variable CIV2BOT_TOKEN. The program waits until the bot server
answers and a game is running (the referee or a human sets it up), and then hands over to the bot.

With a data directory (CIV2BOT_DATA, `/data` in the arena) every record of the log goes to the outbox there
(`logs.Outbox`, taken in by the log server), and the turn to play until is kept in `run.json`: a restarted container
picks up the same match where it stands, and the bot recalls its memory (`botkit.BotMemory`) from the same directory.
Without one, the log goes to stderr (civ2bot.logs).

A bot that writes no record at INFO or above for `SILENT_DUMP` seconds while the game runs has its threads' stacks
written to the outbox's stacks file (and again every `SILENT_DUMP` seconds while it stays silent); `kill -USR1` asks
for the same at any time. The log server takes each dump in as a record (stream API, topic WATCHDOG).
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import FrameType
from typing import Callable, TextIO

from . import heartbeat, logs
from .botkit import BotError, data_dir, load_bot
from .client import Civ2Client, Civ2Error
from .player import Player
from .words import Section

BUILD_FILE = "BUILD"                 # in a deployed copy of the library: the copy's name (tools/bulk.py deploy)
WORKING_TREE = "working tree"        # the build of a library that is no deployed copy
WRONG_PEOPLE_GRACE = 60.0            # seconds a loaded game may name another people before it is believed (h220: 4 s)
WRONG_PEOPLE_LOOK = 30.0             # seconds between looks at a game that puts the seat on another people
PEOPLE_STEADY = 10.0                 # seconds the first reading of the seat's people must hold before it is kept
                                     # as the seat's own (b960 seat 2, from a one-seat save: kept the Romans, the
                                     # host's, while it played the Germans - refused after its first restart)
PEOPLE_LOOK = 2.0                    # ... read this often
# seconds without a record at INFO or above before the stacks are written out; CIV2BOT_SILENT_DUMP sets it lower to try
# the dump out in a test match
SILENT_DUMP = float(os.environ.get("CIV2BOT_SILENT_DUMP", "600"))
SILENT_LOOK = 10.0                   # seconds between the silence watch's looks

_log = logs.Log(logs.Stream.API, logs.ApiTopic)


class Pulse:
    """A sink that counts a record at INFO or above as a sign of life, and the watch on the silence between them: a
    thread of its own looks every SILENT_LOOK seconds and writes the threads' stacks out after SILENT_DUMP seconds
    without one while `watching` (again every SILENT_DUMP while it lasts). A look that came far later than asked
    (`heartbeat.thawed`: the container stood paused) starts the silence anew. faulthandler's own timer
    (`dump_traceback_later`) runs on in C and could not tell: at the thaw of a pause longer than SILENT_DUMP it dumped
    every seat, and walking the threads as they ran again crashed one (b001-bot2, 139)."""

    def __init__(self, dumps: TextIO, clock: Callable[[], float] = time.monotonic) -> None:
        self.dumps, self.watching, self.clock = dumps, False, clock
        self.since = self.looked = clock()               # the last sign of life; the last look

    def write(self, record: logs.Record) -> None:
        if record.level >= logs.Level.INFO:
            self.alive()

    def declare(self, declaration: logs.Declaration) -> None:
        pass

    def alive(self) -> None:
        self.since = self.clock()

    def look(self) -> bool:
        """One look of the watch: whether the stacks are to be written out now."""
        now = self.clock()
        frozen = heartbeat.thawed(now - self.looked, SILENT_LOOK)
        self.looked = now
        if frozen or not self.watching:
            self.since = now
            return False
        if now - self.since < SILENT_DUMP:
            return False
        self.since = now
        return True

    def start(self) -> None:
        threading.Thread(target=self._run, name="silence watch", daemon=True).start()

    def _run(self) -> None:
        while True:
            time.sleep(SILENT_LOOK)
            if self.look():
                faulthandler.dump_traceback(file=self.dumps, all_threads=True)
                self.dumps.flush()


def library_build() -> str:
    """Which deployed copy of the library this is, by its name - what a deploy checks its bots run; WORKING_TREE where
    the library is no deployed copy (the image's own, a test)."""
    try:
        return (Path(__file__).resolve().parent / BUILD_FILE).read_text(encoding="utf-8").strip() or WORKING_TREE
    except OSError:
        return WORKING_TREE


def connect(host: str, port: int, timeout: float) -> Civ2Client:
    end = time.time() + timeout
    while True:
        try:
            return Civ2Client(host, port)
        except OSError:
            if time.time() > end:
                raise
            time.sleep(1.0)


INIT_CALM = 5.0                      # seconds a new world's first notice must stand before the bot takes it over
START_CALM = 30.0                    # seconds a first turn without that notice must hold: a referee may be retiring it


def wait_for_game(player: Player, timeout: float) -> None:
    """Waits until a game runs (`Lobby.in_game`) and has done so for a moment: the gaps between a game start's
    dialogs look like a running game for a moment. A new world is taken over while its first notice ("In the
    Beginning", INIT) stands unanswered - the referee leaves it for the bot of the world it keeps (but where it saves
    a new one-seat world's start first) and answers it at once in a world it retires for another (too few
    civilizations placed); a first turn without it is taken over
    only after START_CALM seconds, time for such a retirement to reach the main menu. A bot that took over a world
    being retired played its first turn into the referee's Retire, and neither the closing screens nor the next
    world came (b354, b378: the match ended at turn 1)."""
    end = time.time() + timeout
    calm = 0.0
    while time.time() < end:
        if player.lobby.in_game():
            calm = calm or time.time()
            if time.time() - calm > _calm_needed(player):
                return
        else:
            calm = 0.0
        time.sleep(0.5)
    raise TimeoutError("no game got started")


def _calm_needed(player: Player) -> float:
    d = player.dialog()
    if d is not None and d.section == Section.INIT:
        return INIT_CALM
    return START_CALM if player.world.clock().turn <= 1 else INIT_CALM


def wait_for_no_game(player: Player, timeout: float) -> None:
    """Waits until the game that is being retired has gone (its closing screens answered by whoever retired it)."""
    end = time.time() + timeout
    while time.time() < end:
        if not player.lobby.in_game():
            return
        time.sleep(0.5)
    raise TimeoutError("the retired game did not go")


def _run_record(folder: Path) -> dict[str, object]:
    try:
        kept = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        return kept if isinstance(kept, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep_run_record(folder: Path, **fields: object) -> None:
    (folder / "run.json").write_text(json.dumps({**_run_record(folder), **fields}), encoding="utf-8")


def until_turn(folder: Path | None, wanted: int) -> int:
    """The turn to play until: the first start of the seat decides it, and a restart keeps it."""
    if folder is None:
        return wanted
    kept = _run_record(folder).get("until_turn")
    if isinstance(kept, int):
        return kept
    _keep_run_record(folder, until_turn=wanted)
    return wanted


def people_played(player: Player) -> str | None:
    """The people this seat's game shows as ours (its plural), None when it cannot be named."""
    try:
        people = player.rulebook.people(player.view.me().leader)
    except (Civ2Error, StopIteration):
        return None
    return people.plural if people is not None else None


def steady_people(read: Callable[[], str | None], first: str | None, steady: float = PEOPLE_STEADY,
                  within: float = WRONG_PEOPLE_GRACE, look: float = PEOPLE_LOOK,
                  clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> str | None:
    """The people a game names once its naming has held for `steady` seconds (at most `within`): a game still taking
    in a loaded save can name another people at first (h220: 4 s), and the first reading becomes the seat's own."""
    start = since = clock()
    last = first
    while clock() - since < steady and clock() - start < within:
        sleep(look)
        now = read()
        if now != last:
            last, since = now, clock()
    return last


def not_our_people(folder: Path | None, playing: str | None) -> str | None:
    """The seat's own people when the game puts it on another (`playing`), else None. The first game the seat plays
    makes its people its own (kept in `run.json`); a restart, a revive or a resume from the match's save must hand
    the seat that people again - b773's second seat, resumed on a one-city civilization of the AI's, played it to
    its destruction, and b791's two seats swapped peoples, each taking the other's cities for its own losses."""
    if folder is None or playing is None:
        return None
    own = _run_record(folder).get("people")
    if not isinstance(own, str):
        _keep_run_record(folder, people=playing)
        return None
    return own if own != playing else None


def finished_turn(folder: Path | None) -> int | None:
    """The turn the seat's last bot finished its game at (its heartbeat's "done" past the first turn: a people
    destroyed, the game's end), None when it did not. Read before a fresh start's heartbeat replaces it."""
    from .botkit import HEARTBEAT_FILE
    if folder is None:
        return None
    try:
        state = json.loads((folder / HEARTBEAT_FILE).read_text(encoding="utf-8"))
        turn = state.get("turn")
        return turn if state.get("doing") == "done" and isinstance(turn, int) and turn > 1 else None
    except (OSError, ValueError, AttributeError):
        return None


class Stopped(SystemExit):
    """The process was asked to stop - Ctrl-C at the match's terminal, the container's stop: an end, not an error."""

    def __init__(self, signum: int) -> None:
        super().__init__(128 + signum)              # the shell's exit code for a process ended by a signal
        self.signal = signal.Signals(signum)


def stop_on_signals() -> None:
    """Let SIGINT and SIGTERM end the process as `Stopped`: without a traceback (Python's own answer to SIGINT), and
    at once (as PID 1 in its container the process would otherwise ignore SIGTERM, and be killed when the stop gives up)."""
    def stop(signum: int, frame: FrameType | None) -> None:
        raise Stopped(signum)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m civ2bot.run", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bot", type=Path, default=Path("/bot"), help="the bot package's directory (with bot.toml)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4950)
    ap.add_argument("--turns", type=int, default=500, help="play at most this many turns")
    ap.add_argument("--wait", type=float, default=900, help="seconds to wait for a game to get started")
    args = ap.parse_args(argv)

    folder = data_dir()
    if folder is not None:
        os.umask(0)                                  # the host's user must be able to read and remove what the bot writes
        outbox = logs.Outbox(folder / logs.OUTBOX_DIR)
        dumps: TextIO = outbox.stacks_path().open("a", encoding="utf-8")
        pulse = Pulse(dumps)
        logs.configure(outbox, pulse)
    else:
        dumps = sys.stderr
        pulse = Pulse(dumps)
        logs.configure(*logs.sinks(), pulse)

    pulse.start()

    def waiting_on_others() -> None:
        pulse.alive()

    from . import turn as turn_module
    turn_module.WAITING_ON_OTHERS = waiting_on_others

    def stalled(reason: str) -> None:
        faulthandler.dump_traceback(file=dumps, all_threads=True)
        dumps.flush()

    from . import heartbeat as heartbeat_module
    heartbeat_module.ON_STUCK = stalled
    # a window the census cannot name: the supervisor takes a picture of the screen, and at the last resort revives
    from . import census as census_module
    census_module.ON_UNKNOWN = lambda found, stage: heartbeat_module.census_asks(stage, found.describe())
    faulthandler.register(signal.SIGUSR1, file=dumps, all_threads=True)

    try:
        manifest, bot_class = load_bot(args.bot)
    except BotError as e:
        _log.fatal(logs.ApiTopic.RUNNER, f"the bot cannot be loaded: {e}", error=e)
        return 2
    build = library_build()
    _log.info(logs.ApiTopic.RUNNER, f"bot {manifest.name} {manifest.version} ({manifest.entry}) → {args.host}:{args.port}, "
                                    f"library {build}", bot=manifest.name, version=manifest.version, library=build)
    ended = finished_turn(folder)
    if folder is not None:                          # a fresh start: the last process's heartbeat no longer holds
        from .botkit import HEARTBEAT_FILE
        from .heartbeat import Heartbeat
        fresh = Heartbeat(folder / HEARTBEAT_FILE)
        fresh.note("waiting for a game")
        fresh.write(force=True)
    player = Player(connect(args.host, args.port, args.wait))
    while True:
        try:
            wait_for_game(player, args.wait)
        except TimeoutError:
            if ended is None or folder is None:
                raise
            # a match resumed from a save after this seat's people was destroyed: the referee leaves the seat out
            # (its people is not in the save), and the bot ends as it did then - "done", which the supervisor knows
            _log.info(logs.ApiTopic.RUNNER, f"no game to play: this seat's game ended on turn {ended}", done=ended)
            fresh.turn = ended
            fresh.note("done")
            fresh.write(force=True)
            return 0
        playing = people_played(player)
        if folder is not None and not isinstance(_run_record(folder).get("people"), str):
            playing = steady_people(lambda: people_played(player), playing)
        settle = time.time() + WRONG_PEOPLE_GRACE
        while not_our_people(folder, playing) is not None and time.time() < settle:
            time.sleep(2.0)                             # a game still taking in its state can name another at first
            playing = people_played(player)
        if (own := not_our_people(folder, playing)) is not None:
            # not played: the seat's record would be another people's. The game waits on our moves meanwhile, which
            # the referee reports standing - the supervisor's revive or resume hands the seat its own people again
            _log.error(logs.ApiTopic.RUNNER, f"the game puts this seat on the {playing}, not its own {own}: not played",
                       own=own, playing=playing)
            while people_played(player) == playing and player.lobby.in_game():
                time.sleep(WRONG_PEOPLE_LOOK)
            continue
        start = player.world.clock().turn
        until = until_turn(folder, start + args.turns)
        pulse.watching = True
        _log.info(logs.ApiTopic.RUNNER, f"the game is running (turn {start}); the bot takes over and plays until turn "
                  f"{until}", start=start, until=until)
        bot = bot_class(player, manifest.name)
        bot.play(until)
        if not getattr(bot, "set_up_anew", False):      # BotBase's; a bot of its own making plays as it will
            break
        pulse.watching = False
        if folder is not None:                          # the next world's people is the seat's own
            _keep_run_record(folder, people=None)
        _log.info(logs.ApiTopic.RUNNER, "the world was retired before our first turn, for another: waiting for the new one")
        wait_for_no_game(player, args.wait)
    done = player.world.clock().turn
    _log.info(logs.ApiTopic.RUNNER, f"done on turn {done}", done=done)
    return 0


if __name__ == "__main__":
    stop_on_signals()
    try:
        sys.exit(main())
    except Stopped as e:
        _log.info(logs.ApiTopic.RUNNER, f"stopped ({e.signal.name})", signal=e.signal.name)
        raise
    except Exception:
        _log.exception(logs.ApiTopic.RUNNER, "the process ends on an error")     # the log's word, not only the container's
        raise
