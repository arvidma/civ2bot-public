#!/usr/bin/env python3
"""A campaign of bot matches side by side: as many as the computer carries, for as long as it runs, each with other
settings - to reach the situations in the API that a short check never does.

  tools/bulk.py run [--max N] [--reserve-gb G] [--hours H] [--seed S]   start matches while there is room, supervise
                                                                         them, and archive each one that ends
  tools/bulk.py capacity [--days D]                                      turns per hour by seats running: what sets --max-seats
  tools/bulk.py status                                                   the campaign's matches and the machine's load
  tools/bulk.py queue [NAME --seats N --until T --env K=V -- ARENA_ARGS]  a reprise ahead of the next match, within the cap
  tools/bulk.py target SPEC|--arm HNNN [--save FILE] [--turns T] [--pairs N]
                                                                         on/off pairs of a targeted series into the queue:
                                                                         a TARGETED spec or an open experiment's switch,
                                                                         on new worlds of one kind or from one save
  tools/bulk.py plan [N]                                                 the next N settings the campaign would start
  tools/bulk.py turns [--csv FILE]                                       every turn's length, and how referee.stall_limit
                                                                         fits them (for tuning it)
  tools/bulk.py deploy [--only-new]                                      the working tree's library to the running
                                                                         matches' bots, and to the matches started next
  tools/bulk.py campaigns MATCH ... [--since T]                          how the campaigns went: begun, dropped, good and bad changes
  tools/bulk.py report [MATCH ...] [--hours H] [--level L]               how each seat of the matches over ended: one
                                                                         row a seat, and a summary by level

Every match is an ordinary `tools/arena.py` match with a name of its own (b001, b002 ...) and ports of its own
(7000 + 100·slot). The settings walk through the difficulties - Prince 40 %, King 30 %, Warlord 20 %, Chieftain,
Emperor and Deity 3 % each (LEVEL_SHARES) - seat count 1-7, world sizes and custom maps, land
forms, climates, ages, barbarians and rules, so that the extremes come early: seven bots on a large world and one bot
on the smallest map there is. `tools/arena.py supervise --resume` watches each match; when it returns the match is
over, `down` keeps its saves in saves/. The match's log - the bots', the referee's, the supervisor's - is in the log
store (arena/logs/NAME/, read with tools/logs.py); `tools/harvest.py` reads all of it.

The bots run a copy of the code (arena/bulk/code/<time>-<commit>/: the library, civ2bot/, and the Strategist's bot
package, strategist/), not the working tree: a game revived while a change was half written took the half with it
once. `deploy` makes a new copy, points the running matches at it and makes their bots anew; the games and referees go
on (a referee takes the copy when its match is resumed).

Every eighth match (REPRISE_EVERY) goes on from a late save of an earlier one instead of a new world (`reprise`): the
end of a game is where the rare things happen, and a match takes a day to get there. The seats of a network save take
peoples that rotate with each reprise of it; the game's chance makes every reprise its own.
No match runs with simplified-combat: the mix never picks it, no reprise goes on from a save of a match that had it,
and `queue` refuses it.

A new match starts only when the last one has had time to come up, the memory available stays above the reserve
after the new match's estimated share, and the campaign's games stay within --max-seats less the seats kept for the
reprise queue (--reprise-seats); the other games (reprises, a test game) count against the campaign only beyond that
reserve. Queued reprises go first and may fill the whole cap; reprises
queued on the same save (an on/off pair) start together or not at all. Idle cores are
no test: the games poll the network, so the cores stay busy however little more seats cost (`tools/bulk.py capacity`
measures that in turns per hour, which is what sets --max-seats). The state is in
arena/bulk/campaign.json: `run` started again adopts the matches it left, and one whose games are no longer running
(the computer restarted) is started again from the referee's latest save (`tools/arena.py resume`) - a queued reprise
too, on its own library, when it has a save of its own (else its mark is filed with the reason). To have the
campaign go on after a restart, run it as a systemd user service with lingering on (`loginctl enable-linger`):

  [Service]
  WorkingDirectory=%h/civ2bot
  ExecStart=/usr/bin/python3 tools/bulk.py run
  Restart=on-failure
  [Install]
  WantedBy=default.target
"""
from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
ARENA = ROOT / "tools" / "arena.py"
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena", "strategist")]   # the projects it imports
from civ2arena.arena import DEFAULT_PORT_BASE, STATUS_OFFSET, STATUS_TOKEN, Arena, SupervisorTopic, free_port   # noqa: E402  (the referee's status port and token's name)
from strategist.experiments import Experiment   # noqa: E402
from strategist import persona as personas   # noqa: E402
from strategist.topics import Topic   # noqa: E402
from civ2arena import capacity, logserver, logstore, results, standing   # noqa: E402
from civ2bot.lobby import Difficulty   # noqa: E402
from civ2bot.logs import ApiTopic, Level, Stream   # noqa: E402
from civ2bot.referee import RefereeTopic   # noqa: E402
from civ2bot.run import BUILD_FILE   # noqa: E402
BULK = ROOT / "arena" / "bulk"
STATE = BULK / "campaign.json"
QUEUE = BULK / "queue.json"                  # reprises to start ahead of the next match (`queue`)
# matches paused (`pause`): {"campaign": no new campaign match starts while true, "matches": {name: {"at": time}}} -
# a paused match's containers stand frozen (podman pause), its supervisor stopped; the run neither adopts nor archives it
PAUSED = BULK / "paused.json"
UNPAUSE_GRACE_S = 180.0              # after unpausing, before the match is supervised again: the turn under way moves on
REPRISE_MARK = "queued-reprise.json"         # in a reprise's directory once the queue started it: taken down when done
REPRISE_DONE = REPRISE_MARK + ".done"        # the mark of one taken down: its result is filed (file_results)
CODE = BULK / "code"                 # the library the campaign's bots run: a copy per deploy (see deploy)
DEPLOYED = CODE / "deployed"         # every copy the campaign was given, one name a line (a bench's copies are not)
RESULTS = BULK / "results.jsonl"     # how each seat of each archived match ended (civ2arena.results)
LIBRARY_IN_IMAGE = "/usr/local/lib/python3.13/site-packages/civ2bot"
LIBRARY_TREE = ROOT / "python" / "civ2bot" / "civ2bot"      # the library in the working tree
STRATEGIST_TREE = ROOT / "python" / "strategist"            # the Strategist's bot package in the working tree ...
STRATEGIST_GIVEN = "bots/strategist"                        # ... as the campaign's books and the queue name it (a link)
#: a copy made while the Strategist lived inside the library (civ2bot/bots/strategist): the bot package of that time,
#: written beside it when a match is started on it (`bot_package`)
OLD_BOT_TOML = """[bot]
name = "strategist"
version = "0.1.0"
entry = "bot:StrategistBot"
api = "2"
description = "Plans on three levels: posture and research, operations with reconsidered unit tasks, tactics per unit."
author = "civ2bot"
"""
OLD_BOT_PY = """from civ2bot.bots.strategist import StrategistBot

__all__ = ["StrategistBot"]
"""
LOAD = BULK / "load.csv"                     # the machine's load every LOAD_EVERY s, with the seats running then
LOAD_EVERY = 600.0
TURNS = BULK / "turns.csv"                   # every turn measured, kept across the referees' restarts (bulk.py turns)
ENGINE = os.environ.get("CIV2_ENGINE", "podman")
BOTBOX_IMAGE = "civ2-botbox"         # the image of the bots and the referees (docker/botbox/Dockerfile)
DLL_NAME = "wsock32.dll"             # the game's DLL, mounted from native/out into each game (the overlay)
CONFIRM_S = 600.0                    # seconds a deploy waits for every bot made anew to say it runs the new copy

PORT_BASE, PORT_STEP = 7000, 100
GB_PER_SEAT, GB_PER_MATCH = 0.5, 0.4        # a game and its bot; the referee and the picture of all seats
# games at most at once, reprises included (tools/bulk.py capacity). 14: with the DLL working out an AI's move without
# sleeping (809a513) the cores are busy for real - at 19-20 seats the same matches' turns ran 1.0-1.8x longer than
# before it (seat-turns/h 898 → 697), the cores at ~85 % and load 30-36 on 6
MAX_SEATS = 14
# of those, kept for the reprise queue: a new campaign match starts only within the rest, so a targeted reprise - the
# loop's fastest answer - finds room as soon as a match or reprise ends instead of waiting hours behind matches that
# filled every seat (h253a, h252c, h252d at 14 of 14: 13 campaign seats and one reprise). Running matches are never stopped.
RESERVED_FOR_REPRISES = 3
SETTLE_S = 180                               # between two starts: a match's game start is its heaviest moment
POLL_S = 30
KEEP_TURNS_EVERY = 1800                      # seconds between keeping the referees' turn times (a resume clears their log)

# the aim is to win at Prince always and at King sometimes, with conquest at Warlord: those three are nine matches in
# ten; Chieftain, Emperor and Deity are a few each (a lost match at Emperor or Deity reaches few new situations, a
# Chieftain match few the bots are not already won in)
LEVEL_SHARES = {"Chieftain": 3, "Warlord": 20, "Prince": 40, "King": 30, "Emperor": 3, "Deity": 3}


def level_cycle(shares: dict[str, int]) -> list[str]:
    """The difficulties in a cycle as long as the shares' sum, each as often as its share and spread out evenly
    (smooth weighted round robin): the rare levels come once in a stretch, not all together."""
    total = sum(shares.values())
    credit = dict.fromkeys(shares, 0)
    cycle = []
    for _ in range(total):
        for level, share in shares.items():
            credit[level] += share
        level = max(credit, key=lambda k: credit[k])
        credit[level] -= total
        cycle.append(level)
    return cycle


DIFFICULTIES = level_cycle(LEVEL_SHARES)
SEATS = [7, 1, 4, 2, 6, 3, 5, 1, 2, 7, 3, 1]
SEATS_FILE = BULK / "seats.txt"              # a cycle of seat counts to use instead, read at every draw ("1,1,2,3"):
                                             # the campaign's investigations steer what the next matches look like


def seat_cycle() -> list[int]:
    """The seat counts the matches cycle through: SEATS, or those in arena/bulk/seats.txt while it exists."""
    try:
        counts = [int(x) for x in SEATS_FILE.read_text().replace("\n", ",").split(",") if x.strip()]
        if counts and all(1 <= c <= 7 for c in counts):
            return counts
    except (OSError, ValueError):
        pass
    return SEATS
WORLDS = [("Large", None), ("Small", "40x25"), ("Normal", None), ("Small", None), ("Large", "100x100"),
          ("Small", "50x50"), ("Normal", "120x40"), ("Small", "30x60")]
LAND_FORMS = ["archipelago", "varied", "continents"]
LAND_MASSES = ["small", "normal", "large"]
CLIMATES = ["arid", "normal", "wet"]
TEMPERATURES = ["cool", "temperate", "warm"]
AGES = ["young", "middle", "old"]
BARBARIANS = ["villages-only", "roving-bands", "restless-tribes", "raging-hordes"]
# never "simplified-combat" (the user, 2026-11-26): the Strategist does not handle it and no test or bulk match runs
# with it; the API still selects and shows it (api_test). Seven entries kept: the cycle stays prime to the others'.
RULES = [None, None, "bloodlust", "flat-world", None, "accelerated-startup", "flat-world,bloodlust"]
BARRED_RULE = "simplified-combat"


def barred_rules(settings: dict) -> bool:
    """Whether a match's settings carry a rule no match of ours runs with (BARRED_RULE): a reprise from its save would
    carry it too."""
    return BARRED_RULE in str(settings.get("rules") or "")
OTHER_BOTS = ["bots/expansion", "bots/simple"]
REPRISE_EVERY = 8                    # every eighth match goes on from a late save of an earlier one (reprise): more, and
                                     # the late game's lost causes hid the early and middle game the bots are won there
REPRISE_MIN_TURN = 250               # ... late enough to be in the game's last part
REPRISE_BACK = 60                    # ... and this many turns before the match's latest save: the last saves of a match
                                     # that ended are a turn or two before its end (b014: t520 of 521)
REPRISE_SEATS = [1, 1, 2, 2, 3]      # seats of a reprise from a network save (a single-player save: one)
SAVE_NAME = re.compile(r"^(b\d{3,})-auto-t(\d+)\.(net|sav)$", re.IGNORECASE)   # b001 ... b999, b1000 ...


def settings(n: int, rng: random.Random, seats: int | None = None) -> dict:
    """The n-th match's settings (0-based). The first two are the extremes; after that the lists are walked in steps
    of different lengths, so that the combinations keep changing, with the rest drawn at random. `seats`: the seat
    count in place of the cycle's (`swap_seats`)."""
    if n == 0:
        return {"bots": ["bots/strategist"] * 7, "civs": 7, "difficulty": "Chieftain", "world_size": "Large",
                "map_size": None, "land_form": "continents", "land_mass": "normal", "climate": "normal",
                "temperature": "temperate", "age": "middle", "barbarians": "restless-tribes", "rules": None,
                "judged": False}
    if n == 1:
        return {"bots": ["bots/strategist"], "civs": 3, "difficulty": "Deity", "world_size": "Small",
                "map_size": "40x25", "land_form": "varied", "land_mass": "small", "climate": "arid",
                "temperature": "cool", "age": "old", "barbarians": "villages-only", "rules": None, "judged": False}
    if seats is None:
        cycle = seat_cycle()
        seats = cycle[n % len(cycle)]
    bots = ["bots/strategist"] * seats
    if seats >= 3 and rng.random() < 0.4:            # the simpler bots use other parts of the API
        bots[-1] = rng.choice(OTHER_BOTS)
    world_size, map_size = WORLDS[n % len(WORLDS)]
    rules = RULES[n % len(RULES)]
    difficulty = DIFFICULTIES[n % len(DIFFICULTIES)]
    return {"bots": bots, "civs": rng.randint(max(3, seats), 7), "difficulty": difficulty,
            "world_size": world_size, "map_size": map_size, "land_form": LAND_FORMS[n % len(LAND_FORMS)],
            "land_mass": rng.choice(LAND_MASSES), "climate": rng.choice(CLIMATES),
            "temperature": rng.choice(TEMPERATURES), "age": rng.choice(AGES),
            "barbarians": BARBARIANS[(n // 2) % len(BARBARIANS)], "rules": rules,
            "judged": seats == 1 and rng.random() < 0.5}


SWAP_WAIT_S = 12 * 3600             # the longest a match's seat count is passed on before the campaign waits for its room


def swap_seats(n: int, cycle: list[int], swap: dict | None, fits: Callable[[int], bool], now: float) \
        -> tuple[int, dict | None] | None:
    """The seat count the n-th match starts with, and the swap left after it (None: wait). A match whose seats do not
    fit beside those running trades its count with the next match's where that one fits (`swap`: {"n", "seats",
    "since"} - the next match takes the count passed on): b021 over at 12:50 on 12-08, match 21 wanted 7 seats beside
    b017's 6 and the reserve, and the campaign stood at one match for the day b017 still had to go. The counts stay
    the cycle's, one match later; a count passed on for SWAP_WAIT_S is waited for, so a large match is never starved."""
    owed = swap is not None and swap["n"] == n
    due = swap["seats"] if owed else cycle[n % len(cycle)]
    if fits(due):
        return due, None if owed else swap
    if owed and now - swap["since"] > SWAP_WAIT_S:
        return None
    alt = cycle[(n + 1) % len(cycle)]
    if alt < due and fits(alt):
        return alt, {"n": n + 1, "seats": due, "since": swap["since"] if owed else now}
    return None


def reprise(state: dict, rng: random.Random) -> dict | None:
    """Settings that go on from the latest late save of an earlier match: the end of a game is where the rare things
    happen (the space race, airlifts, the last wars, the game's end), and a match takes a day to get there. The save
    least gone on from so far is taken; the game's chance makes each reprise its own. From a network save the seats
    take peoples that rotate with every reprise of it ("@k": the k-th still alive) - the bots play the others' part
    and the game's AI theirs; a single-player save goes on with the people it was saved with. None: no save is late
    enough yet."""
    saves: dict[str, list[tuple[int, str]]] = {}
    for f in (ROOT / "saves").iterdir():
        m = SAVE_NAME.match(f.name)
        if m:
            saves.setdefault(m.group(1), []).append((int(m.group(2)), f.name))
    latest: dict[str, tuple[int, str]] = {}
    for match, found in saves.items():
        # not from a reprise's own saves: each one would be the save least gone on from, and the campaign went down a
        # single lineage of one-seat worlds (b038 → b039 → b042 → b045) - the matches started from scratch are the stock
        if (state["matches"].get(match, {}).get("settings") or {}).get("save"):
            continue
        if barred_rules(state["matches"].get(match, {}).get("settings") or {}):
            continue                                   # a save carries its rules: none from a simplified-combat match
        aim = max(REPRISE_MIN_TURN, max(t for t, _ in found) - REPRISE_BACK)
        early = [ts for ts in found if REPRISE_MIN_TURN <= ts[0] <= aim]
        if early:
            latest[match] = max(early)
    if not latest:
        return None
    done = state.setdefault("reprises", {})
    source = min(latest, key=lambda k: (done.get(k, 0), -latest[k][0], k))
    turn, save = latest[source]
    network = save.lower().endswith(".net")
    seats = rng.choice(REPRISE_SEATS) if network else 1
    base = dict(state["matches"].get(source, {}).get("settings") or settings(0, rng))
    shift = done.get(source, 0)
    return dict(base, bots=["bots/strategist"] * seats, judged=network and seats == 1, save=save, source=source,
                people=[f"@{shift + i}" for i in range(seats)] if network else [])


# more turns than a game has: the game ends by itself in its last year (retirement, score, main menu), and a bot that
# stopped at a number of its own left the match standing for good (b014 at turn 500)
MATCH_TURNS = 1000
# turns between the referee's saves: a crash or a stall played again from the save costs at most this many (the save is
# made while the host waits on another's move, so it costs the match next to nothing)
SAVE_EVERY = 5


def seat_personas(name: str, s: dict) -> dict[str, str]:
    """The personas of a fresh match's Strategist seats (strategist/persona.py): seat number → the persona's encoding,
    for the seats that play one. The first Strategist seat plays the standard, the second too where the match has
    three or more (personas.standard_seats), so that each persona has a standard seat of its own world to be read
    against; every other draws its own (personas.draw, by the match's name and the seat). A match from a save (a
    reprise) and every seat outside the campaign's fresh matches play the standard."""
    if s.get("save"):
        return {}
    seats = [i + 1 for i, bot in enumerate(s["bots"]) if bot == STRATEGIST_GIVEN]
    out: dict[str, str] = {}
    for seat in seats[personas.standard_seats(len(seats)):]:
        drawn = personas.draw(name, seat)
        if not drawn.standard:
            out[str(seat)] = drawn.encode()
    return out


def persona_environment(s: dict) -> dict[str, str]:
    """The settings that give each persona seat its persona (arena.seat_environment: CIV2BOT_SEAT<i>_PERSONA)."""
    return {f"CIV2BOT_SEAT{seat}_PERSONA": code for seat, code in (s.get("personas") or {}).items()}


def start_command(name: str, port: int, s: dict) -> list[str]:
    if s.get("save"):                                # a reprise: the world, the difficulty and the rest are the save's
        cmd = [sys.executable, str(ARENA), "start", "--game-name", name, "--port-base", str(port), "-d",
               "--turns", str(MATCH_TURNS), "--save-every", str(SAVE_EVERY), "--save", s["save"]]
        if s.get("people"):
            cmd += ["--people", ",".join(s["people"])]
        return cmd + (["--judged"] if s["judged"] else []) + s["bots"]
    cmd = [sys.executable, str(ARENA), "start", "--game-name", name, "--port-base", str(port), "-d",
           "--turns", str(MATCH_TURNS), "--save-every", str(SAVE_EVERY), "--difficulty", s["difficulty"], "--civs", str(s["civs"]),
           "--world-size", s["world_size"], "--land-form", s["land_form"], "--land-mass", s["land_mass"],
           "--climate", s["climate"], "--temperature", s["temperature"], "--age", s["age"],
           "--barbarians", s["barbarians"]]
    if s["map_size"]:
        cmd += ["--map-size", s["map_size"]]
    if s["rules"]:
        cmd += ["--rules", s["rules"]]
    if s["judged"]:
        cmd += ["--judged"]
    return cmd + s["bots"]


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"next": 0, "matches": {}}


def save_state(state: dict) -> None:
    BULK.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


def mem_available_gb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024 / 1024
    return 0.0


def cpu_times() -> tuple[int, int]:
    """(idle, total) jiffies since boot, all cores. The load average is no measure here: every game in a network match
    wakes a thousand times a second, so the run queue is rarely empty while half the machine stands idle."""
    fields = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
    return fields[3] + fields[4], sum(fields[:8])


class IdleCores:
    """The cores left idle over the last WINDOW_S seconds, from samples of /proc/stat."""
    WINDOW_S = 300

    def __init__(self) -> None:
        self.samples: list[tuple[float, int, int]] = []

    def sample(self) -> float | None:
        now = time.time()
        self.samples.append((now, *cpu_times()))
        self.samples = [x for x in self.samples if now - x[0] <= self.WINDOW_S]
        t0, idle0, total0 = self.samples[0]
        if now - t0 < self.WINDOW_S * 0.9:
            return None                          # not long enough to judge
        _, idle1, total1 = self.samples[-1]
        return (os.cpu_count() or 1) * (idle1 - idle0) / max(1, total1 - total0)


def games_split() -> tuple[int, int] | None:
    """The games on the machine: the campaign's (its matches b<N>) and the others beside them - the reprises, a test
    game (None: the engine does not answer)."""
    try:
        # a paused match's games (`pause`) are frozen: they take no core
        out = subprocess.run([ENGINE, "ps", "--filter", "status=running", "--format", "{{.Names}}"], capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    games = [name for name in out.stdout.split() if re.fullmatch(r"civ2-.+-game\d+", name)]
    campaign = sum(1 for name in games if re.fullmatch(r"civ2-b\d+-game\d+", name))
    return campaign, len(games) - campaign


def games_running() -> int | None:
    """The games on the machine, the campaign's and the others together (None: the engine does not answer)."""
    split = games_split()
    return None if split is None else sum(split)


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().split()[2] != "Z"


def container_running(name: str) -> bool:
    out = subprocess.run([ENGINE, "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True)
    return out.stdout.strip() == "true"


def supervise(name: str) -> int:
    # its records go to the log store (source supervisor); what the process itself writes - a crash before its log
    # is set up - to supervise.err
    err = open(BULK / name / "supervise.err", "a")
    p = subprocess.Popen([sys.executable, str(ARENA), "supervise", "--game-name", name, "--resume"],
                         stdout=subprocess.DEVNULL, stderr=err, cwd=ROOT, start_new_session=True)
    return p.pid


def finish(name: str, m: dict) -> None:
    """The match is over (or gone): keep the games' own logs, and take it down (its saves go to saves/; its log is in
    the log store already)."""
    out = BULK / name
    for seat in range(1, len(m["settings"]["bots"]) + 1):
        with open(out / f"game{seat}.log", "w") as f:
            subprocess.call([ENGINE, "exec", f"civ2-{name}-game{seat}", "sh", "-c", "tail -n 400 /tmp/civ2.log"],
                            stdout=f, stderr=subprocess.STDOUT)
    with open(out / "down.log", "w") as f:
        subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], stdout=f,
                        stderr=subprocess.STDOUT, cwd=ROOT)
    m["finished"] = time.time()


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def library() -> Path:
    """The copy of the library the campaign runs now - made from the working tree if there is none yet."""
    current = CODE / "current"
    if current.exists() and (CODE / current.read_text().strip() / "civ2bot").is_dir():
        return CODE / current.read_text().strip() / "civ2bot"
    return copy_library()


def copy_library() -> Path:
    """A copy of the library (python/civ2bot/civ2bot) as it is now, named by the time and the commit, made the current
    one - and beside it the Strategist's bot package (bot.toml, bot.py, strategist/), so that the bot's code is frozen
    with the library's (`bot_package`)."""
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "python"], cwd=ROOT, capture_output=True, text=True).stdout
    version = f"{time.strftime('%Y%m%d-%H%M%S')}-{sha or 'nogit'}{'-dirty' if dirty.strip() else ''}"
    dest = CODE / version / "civ2bot"
    shutil.copytree(LIBRARY_TREE, dest, ignore=shutil.ignore_patterns("__pycache__"))
    bot = CODE / version / "strategist"
    shutil.copytree(STRATEGIST_TREE / "strategist", bot / "strategist", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("bot.toml", "bot.py"):
        shutil.copy2(STRATEGIST_TREE / name, bot / name)
    (dest / BUILD_FILE).write_text(version + "\n")         # the bots say it when they start: a deploy checks it
    (CODE / "current").write_text(version + "\n")
    with DEPLOYED.open("a") as f:
        f.write(version + "\n")
    return dest


def bot_package(copy: Path) -> Path:
    """The Strategist's bot package that goes with a copy of the code (CODE/<version>): the one copied with it, or - for
    a copy made while the Strategist lived inside the library - the bot package of that time, written beside it once
    (CODE/<version>/bot)."""
    own = copy / "strategist"
    if (own / "bot.toml").is_file() or not (copy / "civ2bot" / "bots" / "strategist").is_dir():
        return own
    shim = copy / "bot"
    if not (shim / "bot.toml").is_file():
        shim.mkdir(exist_ok=True)
        (shim / "bot.py").write_text(OLD_BOT_PY)
        (shim / "bot.toml").write_text(OLD_BOT_TOML)
    return shim


def on_copy(start: list[str], copy: Path) -> list[str]:
    """arena.py start's arguments with the Strategist, as the books name it (bots/strategist), given as the bot package
    of the copy the match runs (`bot_package`): its code is the copy's, not the working tree's."""
    out, i = list(start), 0
    while i < len(out):
        if out[i].startswith("-"):
            i += 1 if out[i] in ARENA_FLAGS or "=" in out[i] else 2
            continue
        if out[i].rstrip("/") == STRATEGIST_GIVEN:
            out[i] = str(bot_package(copy))
        i += 1
    return out


def mounted(container: str) -> str:
    """Where the container's library comes from."""
    out = subprocess.run(["podman", "inspect", container, "--format",
                          "{{range .Mounts}}{{if eq .Destination \"" + LIBRARY_IN_IMAGE + "\"}}{{.Source}}{{end}}{{end}}"],
                         capture_output=True, text=True).stdout
    return out.strip()


def referee_up_to_date(referee: dict, name: str) -> None:
    """A running match's referee service as a match started today would have it - what the code since the match began
    expects of its compose entry: following the running match rather than starting one (--attach; a resume takes it
    out again), a data directory for what it keeps across a remake (the seats' peoples: referee.Rejoiner), the
    campaign's save interval."""
    if "--attach" not in referee["command"]:
        referee["command"] = referee["command"] + ["--attach"]
    data = ROOT / "arena" / f"{name}-referee"
    data.mkdir(exist_ok=True)
    data.chmod(0o777)
    volumes = referee.setdefault("volumes", [])
    if not any(isinstance(v, str) and ":/data:" in v for v in volumes):
        cover = next((v for v in volumes if isinstance(v, str) and ":/coverage:" in v), "")
        opts = cover.split(":/coverage:rw", 1)[1] if ":/coverage:rw" in cover else ""   # as its other mounts
        volumes.append(f"{data}:/data:rw{opts}")
    referee.setdefault("environment", {})["CIV2BOT_DATA"] = "/data"
    cmd = referee["command"]
    if "--save-every" in cmd and cmd[cmd.index("--save-every") + 1] != str(SAVE_EVERY):
        cmd[cmd.index("--save-every") + 1] = str(SAVE_EVERY)


def campaign_copy(source: str) -> bool:
    """Whether a library mount's source is one a deploy moves on: a copy of the campaign's (CODE) or the working tree's.
    Anything else is a seat's library of its own (arena.py start --seat-library: an older bot on its era's copy), which
    no deploy may change."""
    path = Path(source)
    return path in (LIBRARY_TREE, ROOT / "python" / "civ2bot") or CODE in path.parents


def campaign_bot(source: str) -> bool:
    """Whether a bot mount's source is the Strategist a deploy moves on: the working tree's (python/strategist, or
    bots/strategist when it was a directory of its own) or a copy's (CODE). Any other bot is left alone."""
    path = Path(source)
    return path in (STRATEGIST_TREE, ROOT / STRATEGIST_GIVEN) or (CODE in path.parents and (path / "bot.toml").is_file())


def point_at(compose: Path, dest: Path) -> dict[str, Any]:
    """The match's compose file with every service's library mount on the copy `dest` - a seat's library of its own
    left alone (`campaign_copy`) - and the Strategist's bot mount on the copy's bot package (`bot_package`), written
    back; the spec."""
    ours = re.compile(r"^([^:]+)(:" + re.escape(LIBRARY_IN_IMAGE) + r":.*)$")
    bot = re.compile(r"^([^:]+)(:/bot:.*)$")
    package = bot_package(dest.parent)
    spec: dict[str, Any] = json.loads(compose.read_text())
    for service in spec["services"].values():
        volumes = service.get("volumes", [])
        if own_library(service):                     # a seat on a library of its own keeps its bot too
            continue
        volumes = [ours.sub(lambda v: f"{dest}{v.group(2)}" if campaign_copy(v.group(1)) else v.group(0), v)
                   if isinstance(v, str) else v for v in volumes]
        service["volumes"] = [bot.sub(lambda v: f"{package}{v.group(2)}" if campaign_bot(v.group(1)) else v.group(0), v)
                              if isinstance(v, str) else v for v in volumes]
    compose.write_text(json.dumps(spec, indent=2) + "\n")
    return spec


def own_library(service: dict[str, Any]) -> bool:
    """Whether a service mounts a library of its own (`campaign_copy` says no): a deploy leaves its bot as it is."""
    ours = re.compile(r"^([^:]+):" + re.escape(LIBRARY_IN_IMAGE) + r":")
    return any(isinstance(v, str) and (m := ours.match(v)) is not None and not campaign_copy(m.group(1))
               for v in service.get("volumes", []))


def deploy(args: argparse.Namespace) -> int:
    """The working tree's library to every match the campaign started: copied (copy_library), each running match's
    bots - the campaign's own and the queue's reprises and targeted pairs (`deploy_names`) - pointed at the copy and
    started again; a reprise keeps its arms, they are its compose file's environment. The games go on, the referees
    are made anew to follow them. Copies no compose file names any more are removed."""
    dest = copy_library()
    # the image the bots and referees are made from: its Python and the library it carries beneath the mounted copy -
    # built again (from its cache, as a rule) so that a container made anew takes what changed there too
    if subprocess.call([ENGINE, "build", "-q", "-f", str(ROOT / "docker/botbox/Dockerfile"), "-t", BOTBOX_IMAGE, str(ROOT)],
                       stdout=subprocess.DEVNULL) != 0:
        log(f"deploy stopped: the image {BOTBOX_IMAGE} could not be built")
        return 1
    began = time.time()
    restarted: list[tuple[str, int]] = []
    if args.only_new:
        log(f"deployed {dest.parent.name} for the matches started from now on")
        return 0
    for name in deploy_names(load_state()["matches"], reprises_started()):
        compose = ROOT / "arena" / f"{name}-compose.json"
        if not compose.exists() or not container_running(f"civ2-{name}-game1"):
            continue
        spec = point_at(compose, dest)
        # a seat on a library of its own stays as it is: its bot is not made anew
        bots = [s for s in spec["services"] if re.fullmatch(r"bot\d", s) and not own_library(spec["services"][s])]
        seats = sorted(int(s[3:]) for s in bots if container_running(f"civ2-{name}-{s}"))
        # The referee too, made anew to follow the running match (--attach) rather than start one: it runs the new
        # copy from then on (its client, its status server, how it sees a game's end). A resume takes --attach out.
        referee = spec["services"].get("referee")
        if referee is not None and container_running(f"civ2-{name}-referee"):
            referee_up_to_date(referee, name)
            compose.write_text(json.dumps(spec, indent=2) + "\n")
            subprocess.call([ENGINE, "compose", "-f", str(compose), "--env-file", str(ROOT / "docker" / ".env"),
                             "up", "-d", "--no-deps", "--force-recreate", "referee"],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"{name}: referee {'on the new copy' if mounted(f'civ2-{name}-referee') == str(dest) else 'NOT on the new copy'}")
        # podman-compose reports success and still leaves some containers as they were (12 of 53 the first time):
        # each is looked at, and made anew again while it mounts another copy
        left = seats
        for _ in range(3):
            if not left:
                break
            subprocess.call([sys.executable, str(ARENA), "restart", "--recreate", "--game-name", name, *map(str, left)],
                            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            left = [n for n in left if mounted(f"civ2-{name}-bot{n}") != str(dest)]
        if seats:
            print(f"{name}: seats {seats} " + (f"- NOT on the new copy: {left}" if left else "on the new copy"))
        # a stopped bot is not made anew (its seat may be over for good), and started again as it is it runs the old
        # copy: x005a's, stopped by a fault the deploy fixed, came back on it - said, to restart with --recreate
        stopped = sorted(int(s[3:]) for s in bots if int(s[3:]) not in seats)
        if stopped:
            print(f"{name}: seats {stopped} stopped, left on their copy (tools/arena.py restart --recreate "
                  f"--game-name {name} SEAT to start one on the new)")
        restarted += [(name, n) for n in seats if n not in left]
        stale = stale_dll(name)
        if stale:
            print(f"{name}: {stale}")
            log(f"{name}: {stale}")
    named = " ".join(p.read_text() for p in (ROOT / "arena").glob("*compose.json"))
    # ... and every copy a container still mounts, stopped ones too: a bot left stopped across a deploy (it had given up
    # waiting for its game) could not be started again once its copy was gone (b034's third and fifth seats)
    ids = subprocess.run([ENGINE, "ps", "-aq"], capture_output=True, text=True).stdout.split()
    if ids:
        named += subprocess.run([ENGINE, "inspect", "--format", "{{range .Mounts}}{{.Source}} {{end}}", *ids],
                                capture_output=True, text=True).stdout
    for old in CODE.iterdir():
        if old.is_dir() and old.name != dest.parent.name and str(old) not in named:
            shutil.rmtree(old, ignore_errors=True)
    unconfirmed = confirm_build(restarted, dest.parent.name, began)
    for name, seat in unconfirmed:
        print(f"{name}: seat {seat} has not said it runs {dest.parent.name} within {CONFIRM_S:.0f} s")
    log(f"deployed {dest.parent.name}" + (f"; {len(restarted) - len(unconfirmed)} of {len(restarted)} seats confirmed it"
                                          if restarted else ""))
    return 0


def reprises_started() -> list[str]:
    """The queued reprises and targeted pairs this campaign started and has not taken down: the directories holding a
    REPRISE_MARK (moved aside when the reprise is done)."""
    return sorted(d.name for d in BULK.iterdir() if (d / REPRISE_MARK).is_file()) if BULK.is_dir() else []


def deploy_names(matches: dict[str, dict], reprises: list[str]) -> list[str]:
    """The matches a deploy reaches, the campaign's first: its matches not finished, then the reprises the queue
    started (`reprises_started`). c001a / c001b, a targeted pair, stayed on the copy they began on while the
    campaign's matches took two deploys - the pair's seats without the later experiments' arms and figures."""
    campaign = [name for name, m in matches.items() if not m.get("finished")]
    return campaign + [name for name in reprises if name not in matches]


def confirm_build(seats: list[tuple[str, int]], build: str, since: float) -> list[tuple[str, int]]:
    """The seats that have not said - in their runner's first record, through the log store - that they run `build`,
    waiting up to CONFIRM_S: the mount is where the copy lies, this is what the bot's process took up."""
    waiting = set(seats)
    end = time.time() + CONFIRM_S
    while waiting and time.time() < end:
        for name, seat in list(waiting):
            said = logstore.read(logstore.Query(match=name, source=f"seat{seat}", level=Level.INFO, stream=Stream.API,
                                                topic=ApiTopic.RUNNER.name, since=since))
            if any(e.record.data.get("library") == build for e in said):
                waiting.discard((name, seat))
        if waiting:
            time.sleep(10)
    return sorted(waiting)


def stale_dll(name: str) -> str:
    """What is said when the match's games run an older DLL than native/out holds: the overlay is read when a game's
    process starts, so a DLL built since then reaches the game only when it is started again (a resume from its save)
    - "" when every game is up to date."""
    dll = ROOT / "native" / "out" / DLL_NAME
    if not dll.exists():
        return ""
    built = dll.stat().st_mtime
    older = []
    for n in range(1, 8):
        out = subprocess.run([ENGINE, "inspect", f"civ2-{name}-game{n}", "--format", "{{.State.StartedAt.Unix}}"],
                             capture_output=True, text=True)
        started = out.stdout.strip()
        if out.returncode == 0 and started.isdigit() and int(started) < built:
            older.append(n)
    return f"games {older} run a DLL older than native/out's - resume the match from its save to take it up" if older else ""


def run(args: argparse.Namespace) -> int:
    os.environ["CIV2BOT_LIBRARY"] = str(library())          # the matches started from here run the deployed copy
    state = load_state()
    rng = random.Random(args.seed + state["next"])
    end = time.time() + args.hours * 3600 if args.hours else None
    last_start = 0.0
    load_noted = 0.0
    cores = IdleCores()
    was_paused: set[str] = set(paused()["matches"])
    measured = 0.0                                   # when the turns were last kept (keep_turns)
    for name, m in state["matches"].items():                 # adopted: a supervisor for each match still running
        if m.get("finished") or alive(m.get("supervisor")) or name in paused()["matches"]:
            continue
        if m.pop("starting", False):                         # a start the last run did not live to record
            if container_running(f"civ2-{name}-referee") and container_running(f"civ2-{name}-game1"):
                m["supervisor"] = supervise(name)
                log(f"{name}: its start was cut short in the books, the match runs - adopted, supervising")
            else:
                log(f"{name}: its start was interrupted; taking down what is left")
                subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], cwd=ROOT,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                m["finished"] = time.time()
                m["failed"] = "interrupted start"
            continue
        if not container_running(f"civ2-{name}-game1"):      # the computer restarted: the match from its latest save
            # ... on the copy the campaign runs now: a deploy cut off by the restart (pass 218: the reboot at 04:00
            # stopped 3408ac4's deploy after b787, and b790-b794 came back on the copy before it) left it unwritten
            compose = ROOT / "arena" / f"{name}-compose.json"
            if compose.exists():
                point_at(compose, library())
            with open(BULK / name / "resume.log", "a") as f:
                code = subprocess.call([sys.executable, str(ARENA), "resume", "--game-name", name], cwd=ROOT,
                                       stdout=f, stderr=subprocess.STDOUT)
            if code != 0:
                log(f"{name}: could not be resumed ({code}; see arena/bulk/{name}/resume.log); archiving")
                finish(name, m)
                m["failed"] = f"resume {code}"
                continue
            m["resumed"] = m.get("resumed", 0) + 1
            log(f"{name}: resumed from its latest save")
        m["supervisor"] = supervise(name)
        log(f"{name}: adopted, supervising again")
    save_state(state)
    for name, what in reconcile_reprises():
        log(f"{name}: its queued start was cut short by the last run's stop - {what}")
    for name, what in revive_reprises():
        log(f"{name}: queued reprise found stopped (the computer restarted) - "
            f"{'resumed from its latest save' if what == 'resumed' else f'taken down, its mark filed: {what}'}")
    while True:
        if logserver.running_pid() is None:
            # it takes in every match's outbox: gone (a fault of its own - arena/logs/server.err), the logs pile up
            # unread and a match that ends keeps its log uncompressed
            log(f"the log server was not running; started again, pid {logserver.ensure_running()}")
        if time.time() - measured > KEEP_TURNS_EVERY:
            measured = time.time()
            try:
                keep_turns()
            except (OSError, ValueError) as e:
                log(f"the turns could not be kept: {e}")
        running = {n: m for n, m in state["matches"].items() if not m.get("finished")}
        hold = paused()
        for name, m in running.items():
            if name in hold["matches"]:
                was_paused.add(name)
                continue
            if name in was_paused and not alive(m.get("supervisor")):
                # unpaused (`unpause`) while this run went on: supervised again
                was_paused.discard(name)
                m["supervisor"] = supervise(name)
                save_state(state)
                log(f"{name}: unpaused, supervising again")
                continue
            if not alive(m.get("supervisor")):
                log(f"{name}: over after {(time.time() - m['started']) / 3600:.1f} h; archiving")
                finish(name, m)
                save_state(state)
                file_results(name, m)
        running = {n: m for n, m in state["matches"].items() if not m.get("finished")}
        take_down_done_reprises()
        supervise_reprises()
        if end and time.time() > end:
            if not running:
                log("the campaign's time is up and every match is over")
                return 0
            time.sleep(POLL_S)
            continue
        due = state["next"] % REPRISE_EVERY == REPRISE_EVERY - 1
        s = (reprise(state, rng) if due else None) or settings(state["next"], rng)
        swap = state.get("swap")
        if not s.get("save") and (split := games_split()) is not None:
            def fits(k: int) -> bool:
                return (mem_available_gb() - (GB_PER_MATCH + GB_PER_SEAT * k) > args.reserve_gb
                        and campaign_room(campaign_games(split[0], running, paused()["matches"]), split[1], k,
                                          args.max_seats, args.reprise_seats))
            picked = swap_seats(state["next"], seat_cycle(), swap, fits, time.time())
            if picked is not None and picked[0] != len(s["bots"]):
                s = settings(state["next"], rng, seats=picked[0])
            swap = picked[1] if picked is not None else swap
        elif swap is not None and swap["n"] == state["next"]:
            swap = dict(swap, n=state["next"] + 1)         # a reprise goes first: the count passed on waits for the next
        need = GB_PER_MATCH + GB_PER_SEAT * len(s["bots"])
        idle = cores.sample()
        if time.time() - load_noted > LOAD_EVERY:    # for weighing what goes wrong against how loaded the machine was
            load_noted = time.time()
            seats_running = sum(len(m.get("settings", {}).get("bots", [])) for m in running.values())
            with LOAD.open("a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')},{os.getloadavg()[0]:.2f},{idle if idle is not None else ''},"
                        f"{len(running)},{seats_running}\n")
        room = (not start_queued(args.max_seats, args.reserve_gb, campaign_games(0, running, paused()["matches"]))
                and not hold["campaign"]
                and len(running) < args.max and time.time() - last_start > SETTLE_S
                and mem_available_gb() - need > args.reserve_gb
                and (games := games_split()) is not None
                and campaign_room(campaign_games(games[0], running, paused()["matches"]), games[1], len(s["bots"]),
                                  args.max_seats, args.reprise_seats))
        if room:
            used = {m["slot"] for m in running.values()}
            name = f"b{state['next'] + 1:03d}"
            # a slot whose ports something else holds - a match of the arena's own outside the campaign (replay7b237
            # on :7500) - is passed over: taken, seven starts failed on it in a row, each a match number spent
            slot = next(i for i in itertools.count() if i not in used and Arena(name, PORT_BASE + PORT_STEP * i).ports_free())
            (BULK / name).mkdir(parents=True, exist_ok=True)
            os.environ["CIV2BOT_LIBRARY"] = str(library())    # the copy deployed last, also since run began
            if (drawn := seat_personas(name, s)):
                s = dict(s, personas=drawn)                   # filed with the match: the persona reader's split
            cmd = on_copy(start_command(name, PORT_BASE + PORT_STEP * slot, s), library().parent)
            # The match is written down before its containers are made: a start takes minutes, and a run stopped
            # meanwhile (a deploy) left a match running that no state knew of - its name given out again, the next
            # start refused, seven seats playing six hours unsupervised (b061). Adopted or taken down at the next run.
            state["next"] += 1
            if swap is not None and swap != state.get("swap") and not s.get("save"):
                log(f"{name}: {len(s['bots'])} seat(s), its {swap['seats']} passed on to the next match (no room)")
            state["swap"] = swap
            if s.get("source"):
                state.setdefault("reprises", {})[s["source"]] = state["reprises"].get(s["source"], 0) + 1
            state["matches"][name] = {"settings": s, "slot": slot, "started": time.time(), "starting": True}
            save_state(state)
            with open(BULK / name / "start.log", "w") as f:
                # the match's salt: the Strategist's open experiments draw their arms from it, match by match
                code = subprocess.call(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT,
                                       env={**os.environ, "CIV2BOT_AB_SALT": str(state["next"]),
                                            **persona_environment(s)})
            last_start = time.time()
            cores.samples.clear()                    # judged anew from the time the new match plays in
            if code != 0:
                log(f"{name}: start failed ({code}); see arena/bulk/{name}/start.log")
                state["matches"][name] = {"settings": s, "slot": slot, "started": last_start,
                                          "finished": last_start, "failed": code}
                subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], cwd=ROOT,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                state["matches"][name] = {"settings": s, "slot": slot, "started": last_start,
                                          "supervisor": supervise(name)}
                log(f"{name}: started on :{PORT_BASE + PORT_STEP * slot} - {describe(s)}")
            save_state(state)
            continue
        time.sleep(POLL_S)


def describe(s: dict) -> str:
    bots = ",".join(b.split("/")[-1] for b in s["bots"])
    if s.get("save"):
        return (f"{len(s['bots'])} seat(s) [{bots}] from {s['save']}"
                + (f" as {','.join(s['people'])}" if s.get("people") else "") + (", judged" if s["judged"] else ""))
    world = s["map_size"] or s["world_size"]
    extra = [x for x in (s["rules"], "judged" if s["judged"] else None) if x] \
        + [f"seat {seat} persona {code}" for seat, code in sorted((s.get("personas") or {}).items())]
    return (f"{len(s['bots'])} seat(s) [{bots}], {s['civs']} civs, {s['difficulty']}, {world} {s['land_form']} "
            f"{s['land_mass']} {s['climate']} {s['temperature']} {s['age']}, {s['barbarians']}"
            + (f", {' '.join(extra)}" if extra else ""))


def referee_records(name: str, topic: RefereeTopic) -> list[logstore.Entry]:
    return logstore.read(logstore.Query(name, "referee", Level.INFO, Stream.REFEREE, topic.name))


def referee_turn(name: str) -> str:
    turns = referee_records(name, RefereeTopic.TURN)
    return turns[-1].record.text if turns else "-"


def seats_health(port_base: int) -> tuple[list[dict], dict]:
    """What a running match's referee serves of its seats and of the match (GET /seats, GET /match; the status
    token from docker/.env) - ([], {}) where it does not answer."""
    import urllib.request
    env = ROOT / "docker" / ".env"
    token = dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line).get(STATUS_TOKEN, "") \
        if env.exists() else ""
    if not token:
        return [], {}
    got: dict[str, object] = {}
    for path in ("/seats", "/match"):
        request = urllib.request.Request(f"http://127.0.0.1:{port_base + STATUS_OFFSET}{path}",
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(request, timeout=20) as r:
                got[path] = json.loads(r.read())
        except (OSError, ValueError):
            pass
    seats = got.get("/seats")
    match = got.get("/match")
    return (seats if isinstance(seats, list) else []), (match if isinstance(match, dict) else {})


def seat_word(a: dict, seats: int = 2) -> str:
    """One seat in a word or two: its turn (or the main menu), the referee's word, how long it has heard nothing
    (a match of several seats: one alone hears nobody), bytes unread from its network."""
    if "error" in a:
        return f"s{a['seat']} ?"
    where = f"t{a['turn']}" if a.get("turn", -1) >= 0 else "menu"
    bits = [f"s{a['seat']} {where}"]
    if a.get("rejoin") and a["rejoin"] != "playing":
        bits.append(a["rejoin"])
    if seats > 1 and where != "menu" and a.get("quiet_ms", 0) > 120_000:   # in the menu it hears nothing by design
        bits.append(f"quiet {a['quiet_ms'] // 1000}s")
    if a.get("unread", -1) > 0:
        bits.append(f"unread {a['unread']}")
    return " ".join(bits)


def status(_: argparse.Namespace) -> int:
    """The campaign at a glance: the machine, and every match with its turn, how long its last turns took, what the
    referee says of each seat, and the supervisor's last word."""
    state = load_state()
    idle0, total0 = cpu_times()
    time.sleep(2)
    idle1, total1 = cpu_times()
    idle = (os.cpu_count() or 1) * (idle1 - idle0) / max(1, total1 - total0)
    print(f"{idle:.1f} of {os.cpu_count()} cores idle, load {Path('/proc/loadavg').read_text().split()[:3]}, "
          f"{mem_available_gb():.1f} GB available")
    for name, m in state["matches"].items():
        hours = ((m.get("finished") or time.time()) - m["started"]) / 3600
        port = PORT_BASE + PORT_STEP * m["slot"]
        where = "failed" if m.get("failed") else "over" if m.get("finished") else referee_turn(name)
        print(f"{name} :{port} {hours:5.1f} h  {where:32} {describe(m['settings'])}")
        if m.get("finished") or m.get("failed"):
            continue
        seats, match = seats_health(port)
        if seats:
            stall = match.get("stall") if isinstance(match.get("stall"), dict) else None
            standing = f"  turn {stall['turn']} standing since {time.strftime('%H:%M', time.localtime(stall['since']))}" \
                if stall else ""
            print(f"      {' | '.join(seat_word(a, len(seats)) for a in seats)}{standing}")
        said = [e for e in logstore.read(logstore.Query(name, "supervisor", Level.INFO, Stream.SUPERVISOR))
                if not e.record.about(SupervisorTopic.SAVES)]
        if said:
            r = said[-1].record
            print(f"      last: {time.strftime('%H:%M:%S', time.localtime(r.time))} {r.text[:140]}")
    return 0


def plan(args: argparse.Namespace) -> int:
    state = load_state()
    rng = random.Random(args.seed + state["next"])
    for n in range(state["next"], state["next"] + args.n):
        print(f"b{n + 1:03d}: {describe(settings(n, rng))}")
    return 0


def turn_times() -> list[tuple[str, int, int, int, float]]:
    """(match, seats, tiles, turn, seconds) for every turn the referees logged (the log store). The map comes from the
    referee's record of the match (field tiles) or arena/bulk/NAME/map.txt (width height), taken for matches from
    before it. Turns measured before the log store are kept in TURNS (keep_turns)."""
    rows = []
    for name, m in load_state()["matches"].items():
        seats = len(m["settings"]["bots"])
        tiles = next((int(str(e.record.data["tiles"])) for e in referee_records(name, RefereeTopic.SETUP)
                      if "tiles" in e.record.data), None)
        if tiles is None and (BULK / name / "map.txt").exists() and \
                len(wh := (BULK / name / "map.txt").read_text().split()) == 2:
            tiles = int(wh[0]) * int(wh[1]) // 2
        if tiles is None:
            continue
        for e in referee_records(name, RefereeTopic.TURN):
            d = e.record.data
            rows.append((name, seats, tiles, int(str(d["turn"])), float(str(d["seconds"]))))
    return rows


def keep_turns() -> list[tuple[str, int, int, int, float]]:
    """Every turn measured so far: the referees' logs begin again when a match is resumed, so what they said before is
    kept in TURNS and merged with what they say now."""
    rows = turn_times()
    kept = {}
    if TURNS.exists():
        for line in TURNS.read_text().splitlines()[1:]:
            name, seats, tiles, turn, secs, *_ = line.split(",")
            kept[(name, int(turn))] = (name, int(seats), int(tiles), int(turn), float(secs))
    kept.update({(r[0], r[3]): r for r in rows})
    rows = sorted(kept.values())
    TURNS.write_text("match,seats,tiles,turn,seconds\n" + "".join(f"{r[0]},{r[1]},{r[2]},{r[3]},{r[4]:.0f}\n" for r in rows))
    return rows


def turns(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(ROOT / "python/civ2bot"))
    from civ2bot.referee import stall_limit
    rows = keep_turns()
    if args.csv:
        Path(args.csv).write_text("match,seats,tiles,turn,seconds,limit\n" + "".join(
            f"{r[0]},{r[1]},{r[2]},{r[3]},{r[4]:.0f},{stall_limit(r[1], r[2], r[3]):.0f}\n" for r in rows))
    over = [r for r in rows if r[4] > stall_limit(r[1], r[2], r[3])]
    print(f"{len(rows)} turns in {len({r[0] for r in rows})} matches; {len(over)} longer than stall_limit")
    for name in sorted({r[0] for r in rows}):
        mine = sorted(r[4] for r in rows if r[0] == name)
        last = max((r for r in rows if r[0] == name), key=lambda r: r[3])
        worst = max((r for r in rows if r[0] == name), key=lambda r: r[4] / stall_limit(r[1], r[2], r[3]))
        print(f"{name} {last[1]} seat(s) {last[2]:5} tiles  turns {len(mine):3}  median {mine[len(mine) // 2]:4.0f} s  "
              f"p95 {mine[int(len(mine) * 0.95)]:4.0f} s  max {mine[-1]:5.0f} s (t{worst[3]}: "
              f"{worst[4] / stall_limit(worst[1], worst[2], worst[3]):.1f}x the limit)")
    return 0


def deployed() -> list[str]:
    """The copies the campaign was given, the oldest first."""
    try:
        return DEPLOYED.read_text().split()
    except OSError:
        return []


def file_results(name: str, m: dict) -> None:
    """The ended match's row for each seat, filed (RESULTS) and said: what a match is read for at its end."""
    try:
        rows = results.seat_results(name, m, deployed())
    except (OSError, ValueError) as e:
        log(f"{name}: no results ({e})")
        return
    with RESULTS.open("a") as f:
        for r in rows:
            f.write(r.to_json() + "\n")
    for r in rows:
        log("result " + results.row(r))


def report(args: argparse.Namespace) -> int:
    """How each seat of the matches over ended (or of the matches named, running or not), with a summary by level."""
    matches = all_books()
    since = time.time() - args.hours * 3600
    names = args.matches or sorted((n for n, m in matches.items() if m.get("finished", 0) >= since
                                    and not m.get("failed")), key=lambda n: matches[n]["finished"])
    copies = deployed()
    rows = [r for n in names if n in matches for r in results.seat_results(n, matches[n], copies)
            if args.level is None or r.level == args.level]
    for n in names:
        if n not in matches:
            print(f"{n}: not one of the campaign's matches")
    for r in rows:
        print(results.row(r))
    for line in results.summary(rows):
        print(line)
    for line in results.placement_summary(rows):
        print("placement " + line)
    for line in results.match_summary(rows):
        print("per match " + line)
    return 0


def placement(args: argparse.Namespace) -> int:
    """The tertiary goal's baseline over the filed rows (RESULTS): our place among each match's civilizations at the
    end, for the seats not won, per level and per period of the match's start; rows filed before the placement was
    read get it from the logs, and unscored rows the referee's points (--write files them into them, keeping the old
    file as .bak)."""
    books = all_books()
    rows, filled = [], 0
    lines = RESULTS.read_text().splitlines()
    out_lines = []
    for line in lines:
        d = json.loads(line)
        if "placement" not in d or "placed_by" not in d:
            settings = d.get("settings") or {}
            got = results.placement_by_score(
                results.score_readings(d["match"]), int(d["seat"][4:]) if d["seat"][4:].isdigit() else 0, d["end"],
                results.placement_of(standing.of_seat(d["match"], d["seat"]), d["end"], settings.get("civs")),
                d.get("turn"))
            d |= dataclasses.asdict(got)
            filled += 1
        if d.get("end") == results.End.UNSCORED and d.get("score") is None and (read := results.score_reading(
                results.score_readings(d["match"]), int(d["seat"][4:]) if d["seat"][4:].isdigit() else 0,
                d.get("turn"))) is not None:
            d["score"] = read[1]                  # over without closing screens: the referee's points (from_records)
            filled += 1
        out_lines.append(json.dumps(d, separators=(",", ":")))
        d["ranks"], d["techs_at"] = d.get("ranks") or {}, {int(k): v for k, v in (d.get("techs_at") or {}).items()}
        d["governments"] = [tuple(g) for g in d.get("governments") or []]
        rows.append(results.SeatResult(**{k: v for k, v in d.items()
                                          if k in results.SeatResult.__dataclass_fields__}))
    if args.write and filled:
        shutil.copy(RESULTS, RESULTS.with_suffix(".jsonl.bak"))
        RESULTS.write_text("\n".join(out_lines) + "\n")
    print(f"{len(rows)} rows, {filled} placed from the logs" + (" and filed" if args.write and filled else ""))

    def started(r: results.SeatResult) -> float:
        return float((books.get(r.match) or {}).get("started") or 0)
    cuts = [time.mktime(time.strptime(c, "%Y-%m-%d")) for c in args.periods.split(",") if c] if args.periods else []
    edges = [0.0, *cuts, float("inf")]
    for lo, hi in zip(edges, edges[1:]):
        mine = [r for r in rows if lo <= started(r) < hi and (args.reprises or not r.settings.get("save"))
                and (args.bloodlust or "bloodlust" not in str(r.settings.get("rules") or ""))]
        name = (time.strftime("%m-%d", time.localtime(lo)) if lo else "...") + ".." + (
            time.strftime("%m-%d", time.localtime(hi)) if hi != float("inf") else "now")
        for fresh in (False, True):
            for text in results.placement_summary(mine, fresh_only=fresh):
                print(f"{name} {'fresh' if fresh else 'any  '} {text}")
    return 0


# Targeted series (`target`): an A/B arm whose situation random worlds rarely make, measured on worlds made for it -
# each pair of matches on the same settings, one with the arm's switch "on", the other "off". A series is a spec below
# or any open experiment (`--arm HNNN`, its switch from the registry), on new worlds or from one save (`--save`). The
# matches go through the queue (started within the cap, taken down when done, like a reprise) and are filed in
# TARGETED_FILE.
_TARGET_WORLD = ["--world-size", "Normal", "--land-form", "varied", "--land-mass", "normal",
                 "--climate", "normal", "--temperature", "temperate", "--age", "middle",
                 "--barbarians", "roving-bands"]
TARGETED: dict[str, dict[str, Any]] = {
    # H136 (a republic's first unit out of each city is free of discontent): a realm under a republic to t300 - on
    # the levels the goal names, one seat a match, so that a pair fits beside the campaign's matches within the seats
    # kept for the queue
    "republic": {"hypothesis": "H136", "switch": "CIV2BOT_FIRST_OUT_FREE", "prefix": "f", "seats": 1, "civs": 7,
                 "levels": ["Prince", "King"], "turns": 305, "world": _TARGET_WORLD},
    # H125 (fights weighed by the combat lab's measured model; reverted, its switch gone): city strikes and
    # counterstrikes past t250 - a war is not in every match, under bloodlust it is the way to win; one seat a match.
    # Kept so that the k series' rows still read their seats
    "war": {"hypothesis": "H125", "switch": "CIV2BOT_COMBAT_MEASURED", "prefix": "k", "seats": 1, "civs": 7,
            "levels": ["Prince", "King"], "turns": 305, "world": [*_TARGET_WORLD, "--rules", "bloodlust"]},
    # H140 (a city bought under a treaty is a betrayal, not war; adopted, its switch gone): cities bought and lost
    # while treaties stand - King, where the AI's agents and our own reach treaty partners' cities; no bloodlust, so
    # that treaties are made. Kept so that the e series' rows still read their seats
    "betrayal": {"hypothesis": "H140", "switch": "CIV2BOT_BOUGHT_BETRAYAL", "prefix": "e", "seats": 1, "civs": 7,
                 "levels": ["King"], "turns": 305, "world": _TARGET_WORLD},
    # H139 (the government's upkeep counts only the units a realm will pay for; adopted, its switch gone): the
    # senate's choices to t300 - on the levels the goal names, no bloodlust (a bloodlust realm seldom has a senate to
    # keep); one seat a match. Kept so that the u series' rows still read their seats
    "upkeep": {"hypothesis": "H139", "switch": "CIV2BOT_UPKEEP_AS_PAID", "prefix": "u", "seats": 1, "civs": 7,
               "levels": ["Prince", "King"], "turns": 305, "world": _TARGET_WORLD},
    # H137 (a democracy's city left short is penalised once, not by the step): a democracy's luxury rate, disorder
    # and falls to t300 - on the levels the goal names, no bloodlust (a bloodlust realm seldom has a democracy); one
    # seat a match
    "luxury": {"hypothesis": "H137", "switch": "CIV2BOT_UNMET_BY_CITY", "prefix": "d", "seats": 1, "civs": 7,
               "levels": ["Prince", "King"], "turns": 305, "world": _TARGET_WORLD},
}
TARGETED_FILE = BULK / "targeted.json"          # name → {"spec", "hypothesis", "arm", "difficulty", "settings"}
TARGET_PORTS = range(8600, 9000, 100)           # the reprises' ports (the loop's targeted range)


def targeted() -> dict[str, dict]:
    """The targeted series' matches filed so far (`target`)."""
    return json.loads(TARGETED_FILE.read_text()) if TARGETED_FILE.exists() else {}


SAVE_AT = re.compile(r"-t(\d+)\.(net|sav)$", re.IGNORECASE)   # a save's turn in its name (w1-t000.sav)
ARM_TURNS = 305                                 # an arm's series played to t305, so that a t300 checkpoint is read


def arm_series(name: str, seats: int = 1, levels: Iterable[str] = ("Prince", "King"), turns: int = ARM_TURNS,
               barbarians: str | None = None) -> dict[str, Any]:
    """A targeted series for an open experiment named by its hypothesis (`target --arm H192`), the shape of a TARGETED
    spec: the switch the experiments' registry gives it (`Experiment`, as the campaign draws it), its matches named
    t<number>p<pair><a|b> (t192p001a), on TARGETED's world kind unless the barbarians are given."""
    try:
        e = Experiment[name.upper()]
    except KeyError:
        raise ValueError(f"{name} is no experiment of the registry ({', '.join(x.name for x in Experiment)})") from None
    world = list(_TARGET_WORLD)
    if barbarians is not None:
        if barbarians not in BARBARIANS:
            raise ValueError(f"--barbarians {barbarians}: one of {', '.join(BARBARIANS)}")
        world[world.index("--barbarians") + 1] = barbarians
    return {"hypothesis": e.name, "switch": e.value, "prefix": f"t{e.name[1:]}p", "seats": seats, "civs": 7,
            "levels": list(levels), "turns": turns, "world": world}


def save_level(save: Path, books: dict[str, dict[str, Any]]) -> tuple[str | None, str]:
    """The level and the rules of the match a save is of, where the books know it (a campaign match's or a queued
    one's save, NAME-auto-tNNN): (None, "") for a save of no match known, whose level the caller is to say."""
    m = re.match(r"^(.+?)-auto-t\d+", save.name, re.IGNORECASE)
    settings = (books.get(m.group(1)) or {}).get("settings") or {} if m else {}
    level = settings.get("difficulty")
    return (str(level) if level else None), str(settings.get("rules") or "")


def target_start(spec: dict[str, Any], level: str, save: Path | None, until: int | None) -> list[str]:
    """arena.py start's arguments for one match of a series, without ports and bots: a new world of the spec's kind
    at `level`, or the save given, played to the turn `until` (the series' turns when None). From a save its
    level, peoples and world are the save's; --turns counts from the save's turn (`reprise_turns`)."""
    last = spec["turns"] if until is None else until
    if save is None:
        return ["--turns", str(last), "--save-every", str(SAVE_EVERY), "--difficulty", level,
                "--civs", str(spec["civs"]), *spec["world"]]
    start = ["--save", str(save)]
    return [*start, *reprise_turns(start, last), "--save-every", str(SAVE_EVERY)]


def target(args: argparse.Namespace) -> int:
    """`--pairs` on/off pairs of a targeted series put in the queue: a TARGETED spec, or an open experiment's
    (`--arm`); on new worlds (the levels taken in turn) or from one save (`--save`, its level the save's). The arm by
    the series' switch ("on" in a, "off" in b), the two halves on the same start and salt, each on ports no running
    or queued match holds; filed in TARGETED_FILE with the series, its hypothesis, the arm and the level. Where the
    ports run out, the pairs that fit are queued and the rest skipped (said on stderr); none fitting is an error."""
    try:
        if (args.spec is None) == (args.arm is None):
            raise ValueError("give a SPEC or --arm HNNN, one of the two")
        levels = args.level or None
        if args.spec is not None:
            spec = dict(TARGETED[args.spec])
            name = args.spec
            if args.barbarians is not None:
                raise ValueError("--barbarians goes with --arm (a SPEC carries its world)")
        else:
            spec = arm_series(args.arm, barbarians=args.barbarians)
            name = spec["hypothesis"]
        if levels:
            for lv in levels:
                if lv not in [d.value for d in Difficulty]:
                    raise ValueError(f"--level {lv}: one of {', '.join(d.value for d in Difficulty)}")
            spec["levels"] = levels
        save: Path | None = None
        rules = ""
        if args.save is not None:
            save = Path(args.save).resolve()
            if not save.is_file():
                raise ValueError(f"{args.save} is no file")
            if args.barbarians is not None:
                raise ValueError("--barbarians goes with new worlds (a save carries its own)")
            if SAVE_AT.search(save.name) is None:
                raise ValueError(f"{save.name}: a save whose name carries its turn (-tNNN.sav) - --turns counts to it")
            known, rules = save_level(save, all_books())
            if BARRED_RULE in rules:
                raise ValueError(f"{save.name} is a save of a {BARRED_RULE} match: no series from it")
            if known is not None and levels and levels != [known]:
                raise ValueError(f"{save.name} is a {known} save, not {', '.join(levels)}")
            if known is None and (not levels or len(levels) != 1):
                raise ValueError(f"{save.name}: say its level (--level LEVEL, one): no match known makes it")
            spec["levels"] = [known] if known is not None else [levels[0]] if levels else []
        start_of = {lv: target_start(spec, lv, save, args.turns) for lv in spec["levels"]}
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    filed = targeted()
    entries = queued()
    up = starts_under_way()
    n = 1 + max((int(m.group(1)) for x in filed if (m := re.fullmatch(rf"{spec['prefix']}(\d+)[ab]", x))),
                default=0)
    placed = 0
    for k in range(args.pairs):
        level = spec["levels"][(n + k - 1) % len(spec["levels"])]
        start = start_of[level]
        pair = f"{spec['prefix']}{n + k:03d}"
        halves = pair_entries(pair, spec, start, [*entries, *up])
        if halves is None:
            # what fits is queued; a pair goes whole or not at all
            print(f"no free ports for {pair} in {TARGET_PORTS}: {args.pairs - k} pair(s) of {args.pairs} skipped",
                  file=sys.stderr)
            break
        for entry, arm in zip(halves, ("on", "off")):
            entries.append(entry)
            filed[entry["name"]] = target_row(name, spec, arm, level, start, rules)
            print(f"{entry['name']}: {level}, {spec['switch']}={arm}, {' '.join(entry['args'])}")
        placed += 1
    if placed == 0:
        print("error: nothing queued", file=sys.stderr)
        return 2
    write_queue(entries)
    tmp = TARGETED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(filed, indent=1))
    tmp.replace(TARGETED_FILE)
    return 0


def starts_under_way() -> list[dict[str, Any]]:
    """The entries of the reprises the queue is starting now (their REPRISE_MARK says "starting", no "started" yet).
    They are out of the queue some ten seconds before their games publish the ports: seen by neither the queue nor
    `free_port`, t219p015b's ports went to t219p016b, whose start was refused and left its pair without a half."""
    out: list[dict[str, Any]] = []
    for name in reprises_started():
        try:
            mark = json.loads((BULK / name / REPRISE_MARK).read_text())
        except (OSError, ValueError):               # taken down or written anew meanwhile
            continue
        if "starting" in mark and mark.get("entry"):
            out.append(mark["entry"])
    return out


def pair_entries(pair: str, spec: dict[str, Any], start: list[str],
                 entries: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The queue entries of an on/off pair ("on" in a, "off" in b), each on the first of TARGET_PORTS that no running
    or queued match holds (`entries`, the halves placed before it and the starts under way counted) - None when either half finds none."""
    out: list[dict[str, Any]] = []
    for half, arm in (("a", "on"), ("b", "off")):
        for base in TARGET_PORTS:
            # the pair's salt filed with the entry: the two halves draw every other experiment alike, whichever
            # run starts them
            entry = {"name": pair + half, "seats": spec["seats"], "pair": pair,
                     "env": {spec["switch"]: arm, "CIV2BOT_AB_SALT": pair},
                     "args": [*start, "--port-base", str(base), *["bots/strategist"] * spec["seats"]]}
            if ports_clash(entry, [*entries, *out]) is None:
                out.append(entry)
                break
        else:
            return None
    return out


def target_row(name: str, spec: dict[str, Any], arm: str, level: str, start: list[str], rules: str) -> dict[str, Any]:
    """A series' match as TARGETED_FILE files it (read by `books_of` and the arms' counts): the series, its hypothesis
    and arm, the level, the start's arguments (a save's --turns counts from its turn) and the seats; from a save, the
    rules of the match it is of where known (the save carries them; the start does not say them)."""
    row = {"spec": name, "hypothesis": spec["hypothesis"], "arm": arm, "difficulty": level, "settings": start,
           "seats": spec["seats"], "queued": time.time()}
    return row | ({"rules": rules} if rules else {})


def queued() -> list[dict]:
    """The reprises waiting ahead of the campaign's next match, first first (`queue`)."""
    return json.loads(QUEUE.read_text()) if QUEUE.exists() else []


def queue(args: argparse.Namespace) -> int:
    """A reprise put ahead of the campaign's next match: `run` starts nothing new until it has gone, which it does as
    soon as the games on the machine leave room for it within --max-seats. Without a name: what is waiting."""
    entries = queued()
    if args.name:
        start = list(args.start)
        try:
            start += reprise_turns(start, args.until)
            bots = bots_given(start)
            if not bots:   # h205 was queued with none and failed at its turn ("the following arguments are required: BOT")
                raise ValueError("no BOT given (after --, e.g. bots/strategist)")
            if any(BARRED_RULE in a for a in start):
                raise ValueError(f"no match runs with {BARRED_RULE} (the user, 2026-11-26)")
            for a in start:
                m = re.match(r"^(b\d+)-auto-t\d+\.(net|sav)$", Path(a).name, re.IGNORECASE)
                if m and barred_rules((load_state()["matches"].get(m.group(1)) or {}).get("settings") or {}):
                    raise ValueError(f"{a} is a save of a {BARRED_RULE} match: no reprise from it")
            for bot in bots:
                if not (ROOT / bot).is_dir():   # arena.py starts from ROOT: found at the start, not hours later
                    raise ValueError(f"{bot} is not a bot directory (from the repo's root, e.g. bots/strategist)")
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        entry = {"name": args.name, "seats": args.seats, "args": start}
        clash = ports_clash(entry, entries)
        if clash:
            print(f"error: {clash}: give another --port-base", file=sys.stderr)
            return 2
        env = dict(e.split("=", 1) for e in args.env)
        entries.append({"name": args.name, "seats": args.seats, "env": env, "args": start})
        write_queue(entries)
    for e in entries:
        print(f"{e['name']}: {e['seats']} seat(s), {e['env']} - {' '.join(e['args'])}")
    return 0


def reprise_ports(entry: dict) -> set[int]:
    """Every port a queued reprise's match publishes (Arena.ports: base, base+1.., base+50 and the grid's VNC), from
    its `--port-base` (arena.py's default without one)."""
    start = entry["args"]
    base = DEFAULT_PORT_BASE
    for i, a in enumerate(start):
        if a == "--port-base" and i + 1 < len(start):
            base = int(start[i + 1])
        elif a.startswith("--port-base="):
            base = int(a.split("=", 1)[1])
    return set(Arena(entry["name"], base).ports(entry["seats"]))


def ports_clash(entry: dict, entries: list[dict]) -> str | None:
    """Why a reprise cannot be queued on its ports, or None: a port another queued reprise's match publishes, or one
    in use now (a running match or reprise). h201b was queued on h201a's referee port (8650 = 8600+50) and
    `start_queued` dropped it when its turn came (\"ports [8650] are in use\")."""
    mine = reprise_ports(entry)
    for other in entries:
        if other["name"] == entry["name"]:
            return f"{entry['name']} is queued already"
        both = mine & reprise_ports(other)
        if both:
            return f"ports {sorted(both)} are also {other['name']}'s (queued)"
    taken = sorted(p for p in mine if not free_port(p))
    return f"ports {taken} are in use" if taken else None


ARENA_FLAGS = {"--judged", "--detach", "-d", "--allow-changed"}   # arena.py start's options that take no value


def bots_given(start: list[str]) -> list[str]:
    """The BOT arguments among arena.py start's: the words that are neither an option nor an option's value. h14k/h14l
    were queued with a bare `strategist` and failed when their turn came."""
    bots, i = [], 0
    while i < len(start):
        if start[i].startswith("-"):
            i += 1 if start[i] in ARENA_FLAGS or "=" in start[i] else 2
        else:
            bots.append(start[i])
            i += 1
    return bots


def reprise_turns(start: list[str], until: int | None) -> list[str]:
    """The `--turns` a queued reprise is to be started with: arena.py's --turns counts the turns played from the save's
    turn (the seat stops at the save's turn + N; without it, 500 turns), so a reprise "to t170" from a t100 save is
    `--until 170`, read off the save's name (`...-tNNN.net`). One of the two is required: h23b was queued with
    `--turns 170` and played to t271."""
    given = "--turns" in start
    if given and until is not None:
        raise ValueError("give --until or arena's --turns, not both")
    if given:
        return []
    if until is None:
        raise ValueError("a reprise needs --until TURN (or arena's --turns N, the turns played from the save)")
    save = start[start.index("--save") + 1] if "--save" in start[:-1] else ""
    at = re.search(r"-t(\d+)\.(net|sav)$", save, re.IGNORECASE)
    if at is None:
        raise ValueError(f"--until needs a --save whose name carries its turn (-tNNN.net), not {save or 'none'}")
    if until <= int(at.group(1)):
        raise ValueError(f"--until {until} is not after the save's turn {at.group(1)}")
    return ["--turns", str(until - int(at.group(1)))]


def campaign_games(seen: int, running: dict[str, dict], frozen: Iterable[str]) -> int:
    """The campaign's games for its room: those seen running, or - where more - the seats of its matches not finished
    and not paused, whose games a resume has down for a minute (b001's resume at 19:51 showed 4 campaign games of 11,
    and b004 started into the seats it was to take back, leaving the H134 pair queued behind a full cap for hours)."""
    held = set(frozen)
    booked = sum(len(m.get("settings", {}).get("bots", [])) for name, m in running.items() if name not in held)
    return max(seen, booked)


def campaign_room(campaign: int, others: int, seats: int, max_seats: int, reserved: int) -> bool:
    """Whether a new campaign match of `seats` fits beside the `campaign` games running and the `others` (reprises,
    a test game): the campaign within --max-seats less the seats kept for the reprise queue (RESERVED_FOR_REPRISES).
    The others count against the campaign only beyond that reserve - the queue may fill the whole cap. Pass 294: with
    every game counted against the campaign's 11, a reprise pair's 2 games kept a 2-seat match from 9 campaign seats."""
    return campaign + seats + max(reserved, others) <= max_seats


def save_of(entry: dict) -> str | None:
    """The save a queued reprise goes on from (its arena `--save`), or None."""
    start = entry["args"]
    for i, a in enumerate(start):
        if a == "--save" and i + 1 < len(start):
            return str(start[i + 1])
        if a.startswith("--save="):
            return a.split("=", 1)[1]
    return None


def next_group(entries: list[dict]) -> list[dict]:
    """The reprises to start next: the queue's first and every other queued on the same save, or of the same targeted
    pair (`target`'s "pair", a new world without a save) - the arms of one A/B comparison (an on/off pair), started
    together or not at all. One arm run without the other answers nothing, and the arm that waits plays on another
    copy of the library and in another load of the machine: i002a (on) started at 04:25 on the room one 1-seat match
    left, i002b (off) two hours later."""
    if not entries:
        return []
    # (on the same save and of the same series - the name less its arm's letter: h151s1a / h151s1b and h149s2a /
    # h149s2b from one save are two comparisons, and grouped as one their four seats waited behind a cap that had
    # room for two)
    save, pair, series = save_of(entries[0]), entries[0].get("pair"), entries[0]["name"][:-1]
    return [entries[0]] + [e for e in entries[1:]
                           if (save and save_of(e) == save and e["name"][:-1] == series)
                           or (pair and e.get("pair") == pair)]


def group_fits(games: int | None, group: list[dict], max_seats: int, memory_gb: float, reserve_gb: float) -> bool:
    """Whether every reprise of `group` fits at once: the games within --max-seats (the whole cap, the reserved share
    included) and the memory above the reserve after each one's match and seats."""
    seats = sum(e["seats"] for e in group)
    need = sum(GB_PER_MATCH + GB_PER_SEAT * e["seats"] for e in group)
    return games is not None and games + seats <= max_seats and memory_gb - need > reserve_gb


def queue_games(split: tuple[int, int] | None, booked: int) -> int | None:
    """The games the queue's head is counted against: the campaign's as `campaign_games` books them (a match whose games
    are down in a resume, or not yet up after its start, keeps its seats) and the others. Counted as seen alone, a
    reprise - or the reference series' run, which goes first in the queue - could start into a resuming match's seats
    and take the machine past --max-seats once its games came back."""
    return None if split is None else max(split[0], booked) + split[1]


def start_queued(max_seats: int, reserve_gb: float, booked: int = 0) -> bool:
    """The reprises first in the queue (`next_group`) started where there is room for all of them, the campaign's
    `booked` seats counted (`queue_games`). Whether any is still waiting: the campaign's next match waits behind it,
    or a match started at every free slot would keep it out for good."""
    group = next_group(queued())
    if not group:
        return False
    if not group_fits(queue_games(games_split(), booked), group, max_seats, mem_available_gb(), reserve_gb):
        return True
    # The group's marks written and its entries out of the queue before any start: a run stopped mid-start (a deploy,
    # pass 260) left h257a playing unmarked - never taken down when done - and both arms still queued.
    # `reconcile_reprises` settles a start cut short at the next run's beginning: adopted or queued again.
    for e in group:
        (BULK / e["name"]).mkdir(parents=True, exist_ok=True)
        (BULK / e["name"] / REPRISE_MARK).write_text(json.dumps({"starting": time.time(), "entry": e}))
    names = {e["name"] for e in group}
    write_queue([x for x in queued() if x["name"] not in names])
    for e in group:
        with open(BULK / e["name"] / "start.log", "w") as f:
            # The salt (the experiments' arms other than a pair's own switch) is the pair's: its two halves differ
            # in that switch alone.
            # Detached, always: an attached start blocks the campaign's loop for as long as the reprise plays (h14k,
            # h14l - and the queue entry outlived the loop's restart, so it was started a second time)
            code = subprocess.call([sys.executable, str(ARENA), "start", "--game-name", e["name"], "-d",
                                    *on_copy(e["args"], library().parent)],
                                   cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                                   env={**os.environ, "CIV2BOT_AB_SALT": e.get("pair", e["name"]), **e["env"],
                                        "CIV2BOT_LIBRARY": str(library())})
        log(f"{e['name']}: queued reprise {'started' if code == 0 else f'failed to start ({code})'}"
            + (f" (with {', '.join(x['name'] for x in group if x is not e)})" if len(group) > 1 else ""))
        if code == 0:
            (BULK / e["name"] / REPRISE_MARK).write_text(json.dumps({"started": time.time(), "entry": e}))
        else:
            (BULK / e["name"] / REPRISE_MARK).unlink(missing_ok=True)
    return bool(queued())


def paused() -> dict:
    """The pause in force (PAUSED): whether new campaign matches wait, and the matches frozen."""
    try:
        data = json.loads(PAUSED.read_text())
    except (OSError, ValueError):
        data = {}
    return {"campaign": bool(data.get("campaign")), "matches": dict(data.get("matches") or {})}


def write_paused(data: dict) -> None:
    tmp = PAUSED.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(PAUSED)


def match_containers(name: str) -> list[str]:
    out = subprocess.run([ENGINE, "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True)
    return [c for c in out.stdout.split() if c.startswith(f"civ2-{name}-")]


def pause(args: argparse.Namespace) -> int:
    """New campaign matches held back (the queue's reprises still start), and each match named frozen whole: written
    down first (the run then neither adopts nor archives it), its supervisor stopped, then every container of it -
    game, referee, bots, picture - paused together, so no clock of one runs out waiting on another."""
    data = paused()
    data["campaign"] = True
    state = load_state()
    for name in args.names:
        m = state["matches"].get(name)
        if m is None or m.get("finished"):
            print(f"{name}: no running match of the campaign")
            continue
        data["matches"][name] = {"at": time.time()}
        write_paused(data)
        if alive(m.get("supervisor")):
            os.kill(m["supervisor"], signal.SIGTERM)
        for pid in subprocess.run(["pgrep", "-f", f"arena.py supervise --game-name {name} "], capture_output=True,
                                  text=True).stdout.split():
            os.kill(int(pid), signal.SIGTERM)
        frozen = [c for c in match_containers(name)
                  if subprocess.call([ENGINE, "pause", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0]
        print(f"{name}: paused ({', '.join(frozen) or 'no container'})")
    write_paused(data)
    print("new campaign matches held back" if data["campaign"] else "")
    return 0


def unpause(args: argparse.Namespace) -> int:
    """Each match named thawed: its containers unpaused, and after UNPAUSE_GRACE_S (the turn that stood frozen moves on,
    so the referee's stall clock does not read the pause as a stall) taken off the list - the running campaign then
    supervises it again. --campaign lets new campaign matches start again."""
    data = paused()
    for name in args.names:
        if name not in data["matches"]:
            print(f"{name}: not paused")
            continue
        for c in match_containers(name):
            subprocess.call([ENGINE, "unpause", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"{name}: unpaused; supervised again in {UNPAUSE_GRACE_S:.0f} s", flush=True)
    if any(n in data["matches"] for n in args.names):
        time.sleep(UNPAUSE_GRACE_S)
    data = paused()
    for name in args.names:
        data["matches"].pop(name, None)
    if args.campaign:
        data["campaign"] = False
    write_paused(data)
    print(f"paused still: {', '.join(data['matches']) or 'none'}; new campaign matches "
          f"{'held back' if data['campaign'] else 'start again'}")
    return 0


def write_queue(entries: list[dict]) -> None:
    tmp = QUEUE.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries, indent=1))
    tmp.replace(QUEUE)


def start_whole(name: str, seats: int, states: dict[str, str]) -> bool:
    """Whether a reprise's start went through: its referee and each seat's game and bot exist (`states`: container
    name to state, `ps -a` - a bot done since, or a machine restarted since, still counts as started)."""
    want = [f"civ2-{name}-referee"] + [f"civ2-{name}-{kind}{i}" for kind in ("game", "bot") for i in range(1, seats + 1)]
    return all(w in states for w in want)


def requeued(entries: list[dict], entry: dict) -> list[dict]:
    """The queue with a reprise whose start was cut short put back first (once: not if it is queued already)."""
    return entries if any(e["name"] == entry["name"] for e in entries) else [entry] + entries


def container_states() -> dict[str, str] | None:
    try:
        out = subprocess.run([ENGINE, "ps", "-a", "--format", "{{.Names}} {{.State}}"],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return dict(line.split(None, 1) for line in out.stdout.splitlines() if " " in line)


def reconcile_reprises(states: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Each reprise whose start a stopped run cut short (its mark still `starting`): adopted when its containers are
    all there (the mark becomes `started`), else what is left taken down and its entry queued again first. What was
    done, (name, "adopted" | "queued again")."""
    if not BULK.is_dir():
        return []
    if states is None:
        states = container_states()
        if states is None:
            return []
    done: list[tuple[str, str]] = []
    for d in sorted(BULK.iterdir()):
        mark = d / REPRISE_MARK
        if not mark.is_file():
            continue
        try:
            m = json.loads(mark.read_text())
        except ValueError:
            continue
        if "starting" not in m or "entry" not in m:
            continue
        entry = m["entry"]
        if start_whole(d.name, int(entry["seats"]), states):
            mark.write_text(json.dumps({"started": m["starting"], "entry": entry}))
            done.append((d.name, "adopted"))
        else:
            if any(n.startswith(f"civ2-{d.name}-") for n in states):
                with open(d / "down.log", "a") as f:
                    subprocess.call([sys.executable, str(ARENA), "down", "--game-name", d.name], cwd=ROOT,
                                    stdout=f, stderr=subprocess.STDOUT)
            write_queue(requeued(queued(), entry))
            mark.unlink()
            done.append((d.name, "queued again"))
    return done


def stopped_reprises(marks: dict[str, dict[str, Any]], states: dict[str, str]) -> list[str]:
    """The queued reprises started (their REPRISE_MARK says `started`) whose match stands stopped - its first game
    there, none of its containers running: what the machine's nightly power-off leaves of a reprise (bk1211w3 and
    h188s1a/b stood dead with their marks until a pass found them; the campaign's own matches were resumed)."""
    return sorted(n for n, mark in marks.items()
                  if "started" in mark and "finished" not in mark and f"civ2-{n}-game1" in states
                  and not any(state == "running" for c, state in states.items() if c.startswith(f"civ2-{n}-")))


def own_saves(name: str, files: Iterable[str]) -> list[str]:
    """The saves in `files` the match `name` wrote itself (NAME-auto-tNNN, and -2 ... for a name taken already):
    what `arena.py resume` loads, as against the save it was started from."""
    return sorted(f for f in files if re.fullmatch(rf"{re.escape(name)}-auto-t\d+(-\d+)?\.(sav|net)", f))


def revive_reprises(states: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Each queued reprise the machine's stop left stopped (`stopped_reprises`) started again from its latest save of
    its own (`arena.py resume`: its compose file keeps the reprise's arguments and pinned library, unlike a campaign
    match's, which `run` points at the current copy). One with no save of its own (stopped before its first) or whose
    resume fails is taken down and its mark filed as REPRISE_DONE with the reason (`stopped`): nothing to file as a
    result. What was done, (name, "resumed" | the reason)."""
    if not BULK.is_dir():
        return []
    if states is None:
        states = container_states()
        if states is None:
            return []
    marks: dict[str, dict[str, Any]] = {}
    for d in BULK.iterdir():
        try:
            marks[d.name] = json.loads((d / REPRISE_MARK).read_text())
        except (OSError, ValueError):
            continue
    done: list[tuple[str, str]] = []
    for name in stopped_reprises(marks, states):
        with open(BULK / name / "resume.log", "a") as f:
            code = subprocess.call([sys.executable, str(ARENA), "resume", "--game-name", name], cwd=ROOT,
                                   stdout=f, stderr=subprocess.STDOUT)
        mark = BULK / name / REPRISE_MARK
        if code == 0:
            mark.write_text(json.dumps(marks[name] | {"resumed": int(marks[name].get("resumed", 0)) + 1}))
            done.append((name, "resumed"))
            continue
        saves = ROOT / "saves"
        reason = ("stopped before a save of its own" if not own_saves(name, (p.name for p in saves.iterdir())
                                                                       if saves.is_dir() else ())
                  else f"its resume failed ({code}; see arena/bulk/{name}/resume.log)")
        with open(BULK / name / "down.log", "a") as f:
            subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], cwd=ROOT,
                            stdout=f, stderr=subprocess.STDOUT)
        mark.write_text(json.dumps(marks[name] | {"finished": time.time(), "stopped": reason}))
        mark.rename(BULK / name / REPRISE_DONE)
        done.append((name, reason))
    return done


def reprises_done() -> list[str]:
    """The queued reprises this campaign started (REPRISE_MARK) whose seats have all stopped well - each bot's container
    exited 0 at the turn its --turns set - while the rest still stands: the referee and the games kept a cap slot
    with nothing playing (h23b, 4 h after its seat said "done on turn 271")."""
    try:
        out = subprocess.run([ENGINE, "ps", "-a", "--format", "{{.Names}} {{.State}} {{.ExitCode}}"],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode != 0:
        return []
    marked = {d.name for d in BULK.iterdir() if (d / REPRISE_MARK).is_file()} if BULK.is_dir() else set()
    return done_of(out.stdout.splitlines(), marked)


def done_of(lines: list[str], marked: set[str]) -> list[str]:
    """`reprises_done` on `ps -a` lines "NAME STATE EXITCODE": every bot exited 0 while the match still stands - its
    referee or a game still running. A machine shut down stops the bots with 0 too, and the referee and the games with
    them: h314a, cut at t216 of t240 by a reboot, was taken down as done (pass 315). A game over (a ship landed) stops
    the referee with the bots, the games standing: h317b, won at t380 of t390, kept its cap slot (pass 318). A reprise
    loaded from a save past its game's end stops its referee too, but its bots exit 1 (no game to play): with the
    referee gone and every bot stopped, whatever their codes, nothing plays there any more - done (the second
    machine's H204 pairs from t470 of a game over at t462 kept their seats counted)."""
    bots: dict[str, list[tuple[str, str]]] = {}
    standing: set[str] = set()
    referee_gone: set[str] = set()
    for line in lines:
        parts = line.split()
        if len(parts) != 3:
            continue
        if (m := re.fullmatch(r"civ2-(.+)-bot\d+", parts[0])) is not None:
            bots.setdefault(m.group(1), []).append((parts[1], parts[2]))
        elif (m := re.fullmatch(r"civ2-(.+)-(?:referee|game\d+)", parts[0])) is not None and parts[1] == "running":
            standing.add(m.group(1))
        if (m := re.fullmatch(r"civ2-(.+)-referee", parts[0])) is not None and parts[1] == "exited":
            referee_gone.add(m.group(1))
    return sorted(n for n in marked & set(bots) & standing
                  if all(state == "exited" and code == "0" for state, code in bots[n])
                  or (n in referee_gone and all(state == "exited" for state, _ in bots[n])))


REPRISE_SUPERVISORS: set[int] = set()       # the reprises' supervisors this run started (`supervise_reprises`)


def unsupervised(marks: dict[str, dict], standing: set[str], supervised: set[str]) -> list[str]:
    """The queued reprises started (their REPRISE_MARK says `started`) whose match stands (`standing`: its host game
    running) with no supervisor of their own (`supervised`)."""
    return sorted(n for n, mark in marks.items() if "started" in mark and n in standing and n not in supervised)


def supervise_reprises() -> None:
    """Each queued reprise standing without a supervisor given one (`arena.py supervise --resume`, as a campaign
    match's): a bot that ends its STUCK ladder in "leave" expects to be started again, and a game that holds a unit
    no order moves is played again from its save. k003a t220 stood 27 min with its bot exited 1: a Caravan with 1/3
    moves taking no Sleep, Skip Turn or End Player Turn (b711's shape, which the supervisor cures). The supervisor
    ends by itself when the reprise is taken down (the match gone)."""
    for pid in list(REPRISE_SUPERVISORS):            # those that ended reaped (no zombie left to the campaign's run)
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                REPRISE_SUPERVISORS.discard(pid)
        except ChildProcessError:
            REPRISE_SUPERVISORS.discard(pid)
    if not BULK.is_dir():
        return
    marks: dict[str, dict] = {}
    for d in BULK.iterdir():
        try:
            marks[d.name] = json.loads((d / REPRISE_MARK).read_text())
        except (OSError, ValueError):
            continue
    if not marks:
        return
    standing = {n for n in marks if container_running(f"civ2-{n}-game1")}
    supervised = {n for n in standing
                  if subprocess.run(["pgrep", "-f", f"arena.py supervise --game-name {n} "], capture_output=True,
                                    text=True).stdout.split()}
    for name in unsupervised(marks, standing, supervised):
        pid = supervise(name)
        REPRISE_SUPERVISORS.add(pid)
        log(f"{name}: queued reprise supervised (pid {pid})")


def take_down_done_reprises() -> None:
    """Each queued reprise whose seats are done, taken down (`arena.py down`) and its mark moved aside."""
    for name in reprises_done():
        with open(BULK / name / "down.log", "a") as f:
            code = subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], cwd=ROOT,
                                   stdout=f, stderr=subprocess.STDOUT)
        log(f"{name}: queued reprise done, its seats stopped - {'taken down' if code == 0 else f'take-down failed ({code})'}")
        mark = BULK / name / REPRISE_MARK
        try:
            mark.write_text(json.dumps(json.loads(mark.read_text()) | {"finished": time.time()}))
        except (OSError, ValueError):
            pass
        mark.rename(BULK / name / REPRISE_DONE)
        books = queued_books(name)
        if books is not None:
            file_results(name, books)


def start_settings(start: list[str]) -> dict:
    """arena.py start's arguments as a campaign match's settings (`settings`' keys, where given): what the result rows
    and their summaries are told about a match."""
    out: dict = {"bots": bots_given(start)}
    names = {"--difficulty": "difficulty", "--civs": "civs", "--world-size": "world_size", "--map-size": "map_size",
             "--land-form": "land_form", "--land-mass": "land_mass", "--climate": "climate",
             "--temperature": "temperature", "--age": "age", "--barbarians": "barbarians", "--rules": "rules",
             "--save": "save", "--turns": "turns"}
    i = 0
    while i < len(start):
        flag, eq, value = start[i].partition("=")
        if flag in names and (eq or i + 1 < len(start)):
            out[names[flag]] = value if eq else start[i + 1]
        i += 1 if eq or flag in ARENA_FLAGS or not flag.startswith("-") else 2
    for key in ("civs", "turns"):
        if str(out.get(key, "")).isdigit():
            out[key] = int(out[key])
    out["judged"] = "--judged" in start
    return out


def books_of(mark: dict, filed: dict | None, done_at: float | None) -> dict | None:
    """A queued match's entry as the campaign's books hold one for a match of its own (settings, started, finished),
    from its mark (REPRISE_MARK: when it started, the queue's entry, when it was taken down) and its row among the
    targeted series (TARGETED_FILE), where it has one: the settings say `targeted` - the series, its hypothesis and
    the arm - and `stopped_at`, the turn the seats were started to stop at (a save's turn, read from its name, plus
    --turns: h137s1a/b read "cut off" at the t305 they were sent to). `done_at`: when the mark was
    moved aside, for a mark that does not say. None: nothing says how it was started."""
    entry = mark.get("entry") or {}
    start = list(entry.get("args") or (filed or {}).get("settings") or [])
    if not start and filed is None:
        return None
    s = start_settings(start)
    if filed is not None:
        s.setdefault("difficulty", filed.get("difficulty"))
        s["targeted"] = {"spec": filed.get("spec"), "hypothesis": filed.get("hypothesis"), "arm": filed.get("arm")}
        if not s["bots"]:                    # the row files the start without its bots: the series' seats
            s["bots"] = ["bots/strategist"] * int(filed.get("seats")
                                                  or (TARGETED.get(str(filed.get("spec"))) or {}).get("seats") or 0)
    if entry.get("env"):
        s["env"] = dict(entry["env"])
    if "turns" in s and not s.get("save"):
        s["stopped_at"] = s["turns"]
    elif "turns" in s and (saved := logstore.SAVE_TURN.search(str(s["save"])) or SAVE_AT.search(str(s["save"]))):
        # --turns counts from the save's
        s["stopped_at"] = int(saved[1]) + s["turns"]
    books = {"settings": s, "started": mark.get("started") or (filed or {}).get("queued"), "queued": True}
    finished = mark.get("finished") or done_at
    return books | ({"finished": finished} if finished else {})


def queued_books(name: str) -> dict | None:
    """`books_of` the queued match `name`, from its directory: running, or taken down."""
    for file, done in ((BULK / name / REPRISE_MARK, False), (BULK / name / REPRISE_DONE, True)):
        try:
            mark = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        return books_of(mark, targeted().get(name), file.stat().st_ctime if done else None)   # the rename's time
    return None


def all_books() -> dict[str, dict]:
    """Every match's entry: the campaign's own (STATE) and the queued ones (`queued_books`)."""
    books = dict(load_state()["matches"])
    if BULK.is_dir():
        for d in sorted(BULK.iterdir()):
            if d.name not in books and (got := queued_books(d.name)) is not None:
                books[d.name] = got
    return books


def file_queued(args: argparse.Namespace) -> int:
    """The result rows of queued matches taken down, filed where they are not (RESULTS): the matches named, or every
    one over. `run` files each as it takes it down; this is for those a run before that took down."""
    have = {json.loads(line)["match"] for line in RESULTS.read_text().splitlines()} if RESULTS.exists() else set()
    books = {n: m for n, m in all_books().items() if m.get("queued")}
    for name in args.matches or sorted(n for n, m in books.items() if m.get("finished")):
        if name not in books:
            print(f"{name}: not a queued match")
        elif not books[name].get("finished"):
            print(f"{name}: not taken down yet")
        elif name in have:
            print(f"{name}: filed already")
        else:
            file_results(name, books[name])
    return 0


def campaigns_tally(args: argparse.Namespace) -> int:
    """How the campaigns of these matches went since a time: results.CampaignTally, match by match and in all."""
    total = results.CampaignTally()
    topics = (Topic.METRICS.name, Topic.OPERATION.name)
    arms: dict[str, results.CampaignTally] = {}
    arm_lines = {h: re.compile(rf"experiment: {h} arm (\w+)") for h in ("H25", "H26", "H27", "H28", "H29", "H30")}   # a seat before it: "unknown"
    held: dict[tuple[str, str], list[int]] = {}               # (hypothesis, arm) → seat-turns, cities lost
    for name in args.matches:
        tally = results.CampaignTally()
        for source in logstore.sources(name):
            if source.startswith("seat"):
                seat = results.campaign_tally(r for r in logstore.scan(name, source, topics) if r.time >= args.since)
                tally.add(seat)
                # the arm in force at each turn's figures: the last arm line before them (an arm can change at a deploy)
                said = {h: "unknown" for h in arm_lines}
                lost_before: int | None = None
                for r in logstore.scan(name, source, (Topic.STRATEGY.name, Topic.METRICS.name)):
                    if r.topic == Topic.STRATEGY.name:
                        for h, line in arm_lines.items():
                            if (m := line.match(r.text)) is not None:
                                said[h] = m.group(1)
                        continue
                    if (m := re.search(r" lost=(\d+)", r.text)) is None:
                        continue
                    lost = int(m.group(1))
                    if r.time >= args.since:
                        for h, arm in said.items():
                            row = held.setdefault((h, arm), [0, 0])
                            row[0] += 1
                            row[1] += lost - lost_before if lost_before is not None else 0
                        lost_before = lost
                arms.setdefault(said["H25"], results.CampaignTally()).add(seat)
        total.add(tally)
        print(f"{name}: " + "; ".join(tally.lines()))
    for arm, seats in sorted(arms.items()):
        print(f"H25 {arm}: " + "; ".join(seats.lines()))
    for (h, arm), (turns, lost) in sorted(held.items()):
        print(f"{h} {arm}: {turns} seat-turns, {lost} cities lost, {100 * lost / max(1, turns):.2f} per 100")
    print("in all: " + "; ".join(total.lines()))
    return 0


WORKERS = ("Settlers", "Engineers")             # the units a change to or from is told apart (builds_tally)


def builds_tally(args: argparse.Namespace) -> int:
    """What changing builds costs in these matches since a time, by H20's arm: changes, those that lost shields, the
    shields lost, per 100 seat-turns (only lines that carry `lost`) - and by the kind of change, a worker (Settlers,
    Engineers) turned to anything else or anything turned to a worker (pass 283's measure of a14e615's switch_gain)."""
    arms: dict[str, list[int]] = {}
    kinds: dict[str, list[int]] = {}             # kind → [changes, shields lost, changes losing 20 or more]
    arm_line = re.compile(r"experiment: H20 arm (\w+)")
    for name in args.matches:
        for source in logstore.sources(name):
            if not source.startswith("seat"):
                continue
            arm, changes, losing, lost = "unknown", 0, 0, 0
            turns: set[int | None] = set()
            for r in logstore.scan(name, source, (Topic.BUILD.name, Topic.STRATEGY.name)):
                if (m := arm_line.match(r.text)) is not None:
                    arm = m.group(1)                 # the seat's arm, even where it was logged before --since
                if r.time < args.since:
                    continue
                turns.add(r.turn)
                if "lost" in r.data:
                    changes += 1
                    losing += 1 if int(str(r.data["lost"])) > 0 else 0
                    lost += int(str(r.data["lost"]))
                    if "was" in r.data:
                        was, item = str(r.data["was"]), str(r.data.get("item", ""))
                        kind = "worker -> other" if was in WORKERS and item not in WORKERS else \
                            "other -> worker" if item in WORKERS and was not in WORKERS else "other"
                        k = kinds.setdefault(kind, [0, 0, 0])
                        k[0] += 1
                        k[1] += int(str(r.data["lost"]))
                        k[2] += 1 if int(str(r.data["lost"])) >= 20 else 0
            row = arms.setdefault(arm, [0, 0, 0, 0])
            for i, v in enumerate((len(turns), changes, losing, lost)):
                row[i] += v
    for arm, (seat_turns, changes, losing, lost) in sorted(arms.items()):
        per = 100 / max(1, seat_turns)
        print(f"{arm}: {seat_turns} seat-turns; per 100: {changes * per:.0f} changes, {losing * per:.0f} losing shields, "
              f"{lost * per:.0f} shields lost")
    seat_turns = max(1, sum(row[0] for row in arms.values()))
    for kind, (changes, lost, big) in sorted(kinds.items()):
        print(f"  {kind}: {changes} changes, {lost} shields lost ({100 * lost / seat_turns:.0f} per 100 seat-turns), "
              f"{big} of 20 or more")
    return 0


def capacity_report(args: argparse.Namespace) -> int:
    """What sets --max-seats: every match's turns of the last days, reprises included."""
    since = time.time() - args.days * 86400
    done = []
    for name in logstore.matches():
        if (logstore.match_dir(name) / "referee.jsonl").exists() or (logstore.match_dir(name) / "referee.jsonl.gz").exists():
            if max(p.stat().st_mtime for p in logstore.match_dir(name).glob("referee.jsonl*")) < since:
                continue
            seats = sum(1 for source in logstore.sources(name) if source.startswith("seat"))
            q = logstore.Query(name, "referee", Level.INFO, Stream.REFEREE, RefereeTopic.TURN.name, since=since)
            done += [capacity.TurnDone(name, seats, e.record.time, int(str(e.record.data["turn"])),
                                       float(str(e.record.data["seconds"]))) for e in logstore.read(q)]
    print(f"{len(done)} turns of {len({t.match for t in done})} matches in {args.days:g} days")
    print("seats running  hours  matches  turns/h  seat-turns/h")
    for b in capacity.bands(done):
        print(f"{b.seats:6d}-{b.seats + capacity.SEATS_BIN - 1:<6d} {b.hours:6d} {b.matches:8.1f} {b.turns_per_hour:8.1f} "
              f"{b.seat_turns_per_hour:13.1f}")
    e = capacity.elasticity(done)
    print("elasticity of a turn's length to seats running, within a match's stage: "
          + ("not known" if e is None else f"{e:.2f} (under 1: more seats finish more turns in all)"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--max", type=int, default=12, help="matches at most at once")
    r.add_argument("--reserve-gb", type=float, default=2.0, help="memory left free")
    r.add_argument("--max-seats", type=int, default=MAX_SEATS,
                   help="start no match that takes the games on the machine, reprises included, over this")
    r.add_argument("--reprise-seats", type=int, default=RESERVED_FOR_REPRISES,
                   help="of --max-seats, kept for the reprise queue: a new campaign match starts only within the rest")
    r.add_argument("--hours", type=float, default=0, help="start no new match after this long (0: never stop)")
    r.add_argument("--seed", type=int, default=1)
    sub.add_parser("status")
    q = sub.add_parser("queue", help="a reprise to start ahead of the next match, as soon as the cap leaves room")
    q.add_argument("name", nargs="?")
    q.add_argument("--seats", type=int, default=1)
    q.add_argument("--env", action="append", default=[], metavar="CIV2BOT_X=Y")
    q.add_argument("--until", type=int, metavar="TURN", help="the game turn the reprise stops at (from the save's -tNNN)")
    q.add_argument("start", nargs="*", help="after --: what tools/arena.py start takes, besides the name")
    cp = sub.add_parser("capacity", help="turns per hour across all matches by seats running")
    cp.add_argument("--days", type=float, default=7.0, help="the last D days")
    d = sub.add_parser("deploy", help="the working tree's library to the running matches' bots (and the next matches)")
    d.add_argument("--only-new", action="store_true", help="to the matches started from now on only")
    t = sub.add_parser("turns")
    t.add_argument("--csv", metavar="FILE")
    rp = sub.add_parser("report", help="how each seat of the matches over ended")
    rp.add_argument("matches", nargs="*", metavar="MATCH", help="these matches (default: those over in --hours)")
    rp.add_argument("--hours", type=float, default=24.0, help="the matches over in the last H hours")
    rp.add_argument("--level", choices=[d.value for d in Difficulty], help="one level only")
    c = sub.add_parser("campaigns", help="how the campaigns of these matches went: begun, dropped, good and bad changes")
    c.add_argument("matches", nargs="+", metavar="MATCH")
    c.add_argument("--since", type=float, default=0.0, help="from this time on (seconds since the epoch)")
    bt = sub.add_parser("builds", help="what changing builds costs in these matches, by H20's arm")
    bt.add_argument("matches", nargs="+", metavar="MATCH")
    bt.add_argument("--since", type=float, default=0.0, help="from this time on (seconds since the epoch)")
    fq = sub.add_parser("file", help="the result rows of queued matches taken down, where none is filed")
    fq.add_argument("matches", nargs="*", help="queued matches (default: every one taken down)")
    pl = sub.add_parser("placement", help="the seats not won: our place among the civilizations at the end")
    pl.add_argument("--periods", default="", metavar="YYYY-MM-DD,...", help="split by the match's start at these days")
    pl.add_argument("--reprises", action="store_true", help="matches started from a save too")
    pl.add_argument("--bloodlust", action="store_true", help="matches under bloodlust too")
    pl.add_argument("--write", action="store_true", help="file the placements read from the logs into the rows")
    tg = sub.add_parser("target", help="on/off pairs of a targeted series into the queue (a TARGETED spec, or --arm)")
    tg.add_argument("spec", nargs="?", choices=sorted(TARGETED))
    tg.add_argument("--arm", metavar="HNNN", help="an open experiment's series, its switch from the registry")
    tg.add_argument("--save", metavar="FILE", help="every pair from this save (its name says its turn: -tNNN.sav)")
    tg.add_argument("--turns", type=int, metavar="T", help="the turn the matches stop at (default: the series')")
    tg.add_argument("--level", action="append", metavar="LEVEL",
                    help="the level (repeated: taken in turn); from a save, its level where no match known says it")
    tg.add_argument("--barbarians", choices=BARBARIANS, help="an --arm series' barbarians (default roving-bands)")
    tg.add_argument("--pairs", type=int, default=1)
    pa = sub.add_parser("pause", help="hold new campaign matches back, and freeze the matches named whole")
    pa.add_argument("names", nargs="*")
    up = sub.add_parser("unpause", help="thaw the matches named (--campaign: new campaign matches start again)")
    up.add_argument("names", nargs="*")
    up.add_argument("--campaign", action="store_true")
    p = sub.add_parser("plan")
    p.add_argument("n", type=int, nargs="?", default=12)
    p.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    return {"run": run, "status": status, "plan": plan, "turns": turns, "deploy": deploy,
            "report": report, "campaigns": campaigns_tally, "builds": builds_tally, "capacity": capacity_report, "queue": queue,
            "placement": placement, "file": file_queued, "target": target, "pause": pause, "unpause": unpause}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
