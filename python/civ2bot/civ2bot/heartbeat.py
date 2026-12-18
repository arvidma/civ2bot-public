"""The bot's heartbeat: what it is doing, and whether it gets anywhere.

A bot that waits for the others is well; a bot whose call to the game never comes back, or that goes round in its own
move without the game changing, is stuck - and a stuck seat stops the whole match. The heartbeat tells the two apart
within seconds:

- every call to the game is noted as it starts and ends (`Civ2Client.on_call`): a call in flight far beyond the client's
  own timeout is a call that hangs;
- the game's change counter, the turn and whose move it is are noted each round of the bot's loop (`observe`): in our
  own move, a counter that stands still is a bot going nowhere.

`stuck()` says which, if either. The bot's watchdog (`Watchdog`) asks it every couple of seconds and interrupts the bot's
loop (`BotStuck`, raised in the main thread), and the loop does something about it. The state is also written to
`heartbeat.json` in the seat's data directory, at most once a second and only from the bot's own loop - so a file
that stops changing is itself a sign - for `supervise` and whoever watches the match. The file is the seat's own: no
other bot sees it."""
from __future__ import annotations

import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Callable

CALL_STUCK = 60.0           # seconds one call to the game may be in flight (the client's own timeout is 10-30 s)
# seconds our own move may go without the game changing or the bot acting on it (planning a late turn: up to ~60 s);
# CIV2BOT_PROGRESS_STUCK sets it lower to try the steps out in a test match
PROGRESS_STUCK = float(os.environ.get("CIV2BOT_PROGRESS_STUCK", "180"))
NEXT_STEP = 30.0            # seconds after an interruption before the next, if nothing has moved on meanwhile
WRITE_EVERY = 1.0           # seconds between writes of heartbeat.json
LOOK_EVERY = 2.0            # seconds between the watchdog's looks
FROZEN_AFTER = 60.0         # seconds a watch's look may come late before its process counts as having stood frozen
# told the reason as a stall is first seen, before the interruption: the runner writes the threads' stacks there
# (run.py) - b853 s2 t346-348 stood 3-6 min a turn in its own reckoning three turns running, and the supervisor's
# restart (300 s) came before the silent dump (600 s): nothing said where it stood
ON_STUCK: "Callable[[str], None] | None" = None
#: the census's ask of the supervisor (census.ON_UNKNOWN, set by the runner): a window it cannot name, read twice -
#: {"stage": "screenshot" | "last resort", "at": when, "census": its verdict in words}; written into heartbeat.json
CENSUS_ASK: "dict[str, object] | None" = None


def thawed(slept: float, tick: float) -> bool:
    """Whether a watch's wait of `tick` seconds that took `slept` (time.monotonic) stood frozen meanwhile - its
    container paused (`tools/bulk.py pause`), the clock going on: the time is nobody's silence or stall, and the
    clocks timing them start anew. A machine under load makes a look late by seconds, not by a minute."""
    return slept > tick + FROZEN_AFTER


def census_asks(stage: str, words: str) -> None:
    """The census asks the supervisor for a picture of the screen ("screenshot") or, a screen still unknown long
    after, for its last resort ("last resort"); heartbeat.json carries it at the next write."""
    global CENSUS_ASK
    CENSUS_ASK = {"stage": stage, "at": time.time(), "census": words}


class BotStuck(BaseException):
    """Raised in the bot's main thread by the watchdog: the bot is stuck (`reason`). A BaseException, so that the
    library's and the bot's own `except Exception` let it through to the loop that deals with it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Heartbeat:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        now = time.time()
        self.call: str | None = None          # the call to the game in flight, and since when
        self.call_since = 0.0
        self.last_call = now                  # when a call last came back
        self.doing = "starting"
        self.turn = -1
        self.ours = False                     # our move (the game's current power is ours)
        self.changes: int | None = None
        self.simultaneous = False             # the game's humans move at once (its profile says so): for the supervisor
        self.progress_at = now                # when the game last changed, the turn turned, or it was not our move
        self.progressed = 0                   # how often it has (a counter for readers)
        self._written = 0.0

    # --- noted by the bot's own thread -----------------------------------------------------------------------------
    def on_call(self, name: str | None) -> None:
        """`Civ2Client.on_call`: a call starts (its command's name) or ends (None). A call that acts on the game - a
        click, a key, a menu command, an answer - is progress when it comes back: a bot governing forty cities in one
        long step reads the game's change counter only between steps, but presses all the way through."""
        from .client import _QUERIES
        now = time.time()
        if name is None:
            if self.call is not None and self.call not in _QUERIES:
                self.progress_at = now
                self.progressed += 1
            self.call, self.last_call = None, now
        else:
            self.call, self.call_since = name, now
        self.write()

    def note(self, doing: str) -> None:
        """What the bot is about, in a few words ("waiting on the others", "governing Babylon", "#212: Go To")."""
        self.doing = doing

    def observe(self, turn: int, ours: bool, changes: int | None) -> None:
        """The game as the bot's loop sees it each round."""
        if turn != self.turn or not ours or (changes is not None and changes != self.changes):
            self.progress_at = time.time()
            self.progressed += 1
        self.turn, self.ours, self.changes = turn, ours, changes
        self.write()

    def advanced(self) -> None:
        """Something of the bot's own came through (an order, an answer): progress, whatever the counter says."""
        self.progress_at = time.time()
        self.progressed += 1

    def thaw(self) -> None:
        """The process stood frozen (`thawed`): the call in flight and our move are timed from now."""
        now = time.time()
        self.progress_at = now
        if self.call is not None:
            self.call_since = now

    def write(self, force: bool = False) -> None:
        now = time.time()
        if self.path is None or (not force and now - self._written < WRITE_EVERY):
            return
        self._written = now
        state = {"at": now, "doing": self.doing, "call": self.call, "call_since": self.call_since if self.call else None,
                 "last_call": self.last_call, "turn": self.turn, "ours": self.ours, "progress_at": self.progress_at,
                 "progressed": self.progressed, "pid": os.getpid(), "simultaneous": self.simultaneous}
        if CENSUS_ASK is not None:
            state["census_ask"] = CENSUS_ASK
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            os.replace(tmp, self.path)
        except OSError:
            pass                              # a heartbeat that cannot be written must not stop the bot

    # --- read by the watchdog --------------------------------------------------------------------------------------
    def stuck(self, now: float | None = None) -> str | None:
        """Why the bot counts as stuck, or None."""
        now = time.time() if now is None else now
        if self.call is not None and now - self.call_since > CALL_STUCK:
            return f"the call {self.call} has not come back in {now - self.call_since:.0f} s"
        if self.ours and now - self.progress_at > PROGRESS_STUCK:
            return f"our move has gone {now - self.progress_at:.0f} s without the game changing ({self.doing})"
        return None


class Watchdog:
    """Looks at the heartbeat every LOOK_EVERY seconds from a thread of its own; a bot stuck is interrupted in its main
    thread with BotStuck - a signal, so that even a call blocked in the network is broken off. After an interruption the
    next comes NEXT_STEP later if nothing has moved on: the bot climbs its steps (`BotBase.unstick`) half a minute
    apart, and from the first sign to the last step takes a few minutes, not five times the first limit."""

    SIGNAL = signal.SIGUSR2

    def __init__(self, heartbeat: Heartbeat) -> None:
        self.hb = heartbeat
        self.reason: str | None = None
        self._stalled: float | None = None    # the progress clock a stall told ON_STUCK left, until the bot moves on
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="watchdog", daemon=True)

    def start(self) -> None:
        signal.signal(self.SIGNAL, self._interrupt)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        looked = time.monotonic()
        while not self._stop.wait(LOOK_EVERY):
            at = time.monotonic()
            slept, looked = at - looked, at
            if thawed(slept, LOOK_EVERY):
                self.hb.thaw()                # a pause, not a stall (b001 at the thaw of pass 18)
                continue
            if self._stalled is not None and self._stalled != self.hb.progress_at:
                self._stalled = None          # the bot moved on: a later stall is a new one
            reason = self.hb.stuck()
            if reason is None:
                continue
            self.reason = reason
            told = self._stalled is not None
            if not told and ON_STUCK is not None:
                try:
                    ON_STUCK(reason)          # where the main thread stands, before the interruption moves it
                except Exception:
                    pass
            # the clocks are set so that the next interruption comes NEXT_STEP later if nothing moves on meanwhile: the
            # first limit is cautious, the steps after it need not be
            now = time.time()
            self.hb.progress_at = now - max(0.0, PROGRESS_STUCK - NEXT_STEP)
            self.hb.call_since = now - max(0.0, CALL_STUCK - NEXT_STEP)
            self._stalled = self.hb.progress_at
            os.kill(os.getpid(), self.SIGNAL)

    def _interrupt(self, signum: int, frame: object) -> None:
        reason, self.reason = self.reason, None
        if reason is not None:
            raise BotStuck(reason)
