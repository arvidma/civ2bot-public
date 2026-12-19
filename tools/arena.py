#!/usr/bin/env python3
"""Run a match with bots in sandboxes: one seat per bot package given, 1-7 seats.

  tools/arena.py start BOT [BOT ...]   a new match; BOT = directory with bot.toml, in seat order. The same directory given
                                       twice takes two seats. One bot plays the game's AI; several play a network game.
  tools/arena.py restart SEAT ...      restart the bots in these seats (after a change in their code); they recall
                                       their memory from arena/seat<N>/ and play on in the same match; --referee
                                       makes the referee anew too, following the running match
  tools/arena.py revive SEAT ...       start the game again in these seats whose game has died, and their bots: the
                                       referee joins a seat that is not the host to the match again
  tools/arena.py supervise             revive seats whose game crashes or hangs, for as long as the match runs
  tools/arena.py suspend              pause the match to go on with it later: the referee saves the turn standing,
                                       the containers go, and the seats' memory, the referee's data and the compose
                                       file stay (--no-save: on its latest save instead, for a match already stopped)
  tools/arena.py resume                start the match again from its newest save, with the same seats, bots and
                                       settings: a suspended match, or one whose host is lost; a seat for a person is
                                       waited for in the lobby again
  tools/arena.py shell SEAT            a shell in the bot's container
  tools/arena.py fetch FILE            fetch a save file from a seat's game directory to saves/
  tools/arena.py put FILE              put one into the running match's game directories
  tools/arena.py start --save FILE ... a new match from a save (saves/ or tools/fixtures/)
  tools/arena.py start --human BOT ... a match with a seat for you: join it from your own Civilization II MGE
                                       (Multiplayer Game → Internet Game → Join a Multiplayer Game → 127.0.0.1), or
                                       with --human-browser play it at the noVNC of a game instance of the match
                                       (docs/guides/play-against-the-bots.md)
  tools/arena.py down                  stop and remove the match (the referee's saves are kept in saves/ first)

  start: --turns N  --world-size Small|Normal|Large  --difficulty Prince ...  --civs N  --barbarians ...
         --map-size XxY  --land-mass ...  --land-form ...  --climate ...  --temperature ...  --age ...
         --rules bloodlust,flat-world,...  --starting-year '3200 B.C.'
         --save-every N  --save FILE  --judged  --engine podman|docker  -d  --allow-changed  --port-base PORT
         --no-scoreboard   (no scoreboard tile in the spectators' grid)
         --seat-library SEAT=DIR   (that seat's bot on a copy of civ2bot of its own: an older bot on its era's library)
         --human | --human-browser  --human-wait SECONDS   (a seat for a person, beside the bots')
         --screen WxH   (every game's screen, 4:3 from 640x480 to 1920x1440; default 1280x960)

  e.g. seven civilizations on a young, wet world of 32x32 squares with large continents and no spaceships:
         start --civs 7 --map-size 32x32 --age young --climate wet --land-form continents --land-mass large \
               --rules bloodlust BOT

Several matches can run side by side: `--game-name NAME` (every command) gives a match containers, data files
(arena/NAME-seat<N>/, arena/NAME-compose.json) and a compose project of its own, and `start --port-base PORT` its
ports. `start` refuses a name whose match is running, and ports another program holds. With more than one match
running, the other commands refuse to act until told which (`--game-name NAME`, or `--game-name ''` for the match
without a name). Without these options everything is as below.

Creates random tokens for the bot servers in docker/.env the first time and writes the match's compose file to
arena/compose.json. Each seat's bot runs in a container without network (except its own game instance), without
capabilities and with a read-only root; its package is mounted read-only (a change on the host is seen at the next
restart) and arena/seat<N>/ is its data directory (its log's outbox, its memory). The bot code NEVER runs on the host.
The match's log - the bots', the library's, the referee's, the supervisor's - is read with tools/logs.py (the log
server, started here when it is not running, takes it in: docs/guides/logging.md).
Watch all seats in one picture: http://localhost:6100/ (click a seat or press 1-9 to focus it), or one at a time:
http://localhost:6101/vnc.html (seat 1), :6102 (seat 2) ... The picture's last tile is the scoreboard: what each
seat's bot is telling us, from the match's log (--no-scoreboard leaves it out).
"""
from __future__ import annotations

import argparse
import json
import urllib.request
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena")]   # the projects it imports

from civ2arena.arena import (DEFAULT_PORT_BASE, GAME_PORT, HUMAN_WAIT, LIBRARY_IN_IMAGE, LOCALHOST,   # noqa: E402
                               MAX_SEATS, ARENA_SOURCE, Arena, ArenaError, Human, MatchSettings, Suspension, build_lock,
                               choose_arena, compose_spec, human_seat, joining, newest_save, prepare_data, save_turn,
                               seats, seats_for_people, token_names)
from civ2bot.dev.host import check_game_dir, compose_env, volume   # noqa: E402  (our code, stdlib only)
from civ2arena.arena import compose_line, terminal_line   # noqa: E402
from civ2arena.arena import HEARTBEAT_QUIET, OWN_MOVES_FILE, STATUS_TOKEN, Cure, Look, SeatView, SupervisorTopic, Watch, free_port, stack_cycles, stack_exits   # noqa: E402
from civ2arena import logserver, logstore   # noqa: E402
from civ2bot import logs   # noqa: E402
from civ2bot.referee import Rejoin, RefereeTopic   # noqa: E402

_log = logs.Log(logs.Stream.SUPERVISOR, SupervisorTopic)   # supervise's records (its outbox: Arena.supervisor_data)

ENV = ROOT / "docker/.env"
GAME_DIR = "/home/civ/civ2"
GAME_DIR_WAIT = 90.0                    # seconds a started game container is given to make its directory


def tokens() -> dict[str, str]:
    """The bot servers' tokens (docker/.env), made the first time. Several arena commands run at once (a supervisor
    per match): the file is read and, only where a token is missing, written under a lock and in one piece - a
    reader that caught it half written once made new tokens for matches that were running with the old ones."""
    import fcntl
    ENV.parent.mkdir(parents=True, exist_ok=True)
    with open(ENV.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        have = dict(line.split("=", 1) for line in ENV.read_text().splitlines() if "=" in line) if ENV.exists() else {}
        missing = [key for key in token_names() if key not in have]
        if missing:
            for key in missing:
                have[key] = secrets.token_urlsafe(24)
            tmp = ENV.with_suffix(".tmp")
            tmp.write_text("".join(f"{k}={v}\n" for k, v in have.items()))
            tmp.chmod(0o600)
            tmp.replace(ENV)
        return have


def seat_number(text: str) -> int:
    n = int(text)
    if not 1 <= n <= MAX_SEATS:
        raise argparse.ArgumentTypeError(f"a seat is 1-{MAX_SEATS}")
    return n


def find_save(given: Path) -> Path | None:
    """A save file as given, or by its name in saves/ or tools/fixtures/."""
    return given if given.is_file() else next(
        (c for c in (ROOT / "saves" / given.name, ROOT / "tools/fixtures" / given.name) if c.is_file()), None)


def _containers(engine: str, every: bool = False) -> list[dict[str, str]]:
    """The containers of any match (running, or `every` one), as {name, project, service}."""
    listing = subprocess.run([engine, "ps", *(["-a"] if every else []), "--format", "json"], capture_output=True, text=True)
    try:
        rows = json.loads(listing.stdout or "[]")
    except json.JSONDecodeError:                       # docker prints one object a line
        rows = [json.loads(line) for line in listing.stdout.splitlines() if line.strip()]
    out = []
    for row in rows:
        labels = row.get("Labels") or {}
        if isinstance(labels, str):                    # docker: "a=b,c=d"
            labels = dict(kv.split("=", 1) for kv in labels.split(",") if "=" in kv)
        names = row.get("Names")
        name = names[0] if isinstance(names, list) else str(names)
        project = labels.get("com.docker.compose.project", "")
        if Arena.of_project(project) is not None:
            out.append({"name": name, "project": project, "service": labels.get("com.docker.compose.service", "")})
    return out


def running_arenas(engine: str) -> list[Arena]:
    """The matches that have a container running, the unnamed one first."""
    found = {c["project"] for c in _containers(engine)}
    return sorted((_with_its_ports(a) for p in found if (a := Arena.of_project(p)) is not None),
                  key=lambda a: a.name or "")


def _with_its_ports(arena: Arena) -> Arena:
    """A running match with the port base it was started on, read from its compose file (the picture of every seat
    is published on the base itself): the project's name does not carry it. Without it every supervisor of a bulk
    match asked the default base for the referee's status, got nothing and looked at each seat with podman exec."""
    import dataclasses
    try:
        ports = json.loads(arena.compose_file.read_text())["services"]["vncgrid"]["ports"]
        base = next(int(p.split(":")[1]) for p in ports if p.endswith(":6080"))
    except (OSError, ValueError, KeyError, StopIteration):
        return arena
    return dataclasses.replace(arena, port_base=base)


def game_containers(engine: str, arena: Arena) -> list[str]:
    """The match's game instances, seat 1 first."""
    games = [c for c in _containers(engine, every=True)
             if c["project"] == arena.project and re.fullmatch(r"game\d", c["service"])]
    return [c["name"] for c in sorted(games, key=lambda c: int(c["service"][4:]))]


def which_arena(engine: str, name: str | None, given: bool) -> Arena:
    return _with_its_ports(choose_arena(running_arenas(engine), name, given))


def free_name(folder: Path, name: str) -> Path:
    """`name` in `folder`, or with -2, -3 ... before its suffix when a file of that name is already there."""
    target, n = folder / name, 1
    while target.exists():
        n += 1
        target = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
    return target


def keep_saves(engine: str, arena: Arena, stamped: bool = False) -> list[str]:
    """The referee's saves live in the game directory of the seat it follows (seat 1's, until that player's game is
    over), inside containers that `down` removes: they are copied to saves/, named after the match (NAME-auto-tNNN.net,
    or .sav for one seat). A save already kept is not kept again; another of the same name (a match resumed from an
    earlier save) takes the next free name. A stopped container's directory is copied out whole: after a reboot the
    games stand stopped, and a listing by exec found nothing - five matches went back as far as 150 turns. The names
    kept now."""
    import filecmp
    import tempfile
    kept = []
    saves = ROOT / "saves"
    saves.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for game in game_containers(engine, arena):
            here = Path(tmp) / game
            here.mkdir()
            if _running(engine, game):
                listing = subprocess.run([engine, "exec", game, "sh", "-c", f"ls {GAME_DIR}/auto-t*.* 2>/dev/null"],
                                         capture_output=True, text=True)
                for name in (Path(line).name for line in listing.stdout.split()):
                    subprocess.call([engine, "cp", f"{game}:{GAME_DIR}/{name}", str(here / name)])
            else:
                subprocess.call([engine, "cp", f"{game}:{GAME_DIR}/.", str(here)], stdout=subprocess.DEVNULL)
            for save in sorted(here.glob("auto-t*.*")):
                stem, suffix = Path(arena.prefix + save.name).stem, save.suffix
                if any(filecmp.cmp(save, old, shallow=False)
                       for old in saves.glob(f"{stem}*{suffix}") if re.fullmatch(rf"{re.escape(stem)}(-\d+)?", old.stem)):
                    continue
                target = free_name(saves, arena.prefix + save.name)
                shutil.copyfile(save, target)
                kept.append(target.name)
    if kept and stamped:                              # the supervisor's: a record of its log
        _log.info(SupervisorTopic.SAVES, f"kept in saves/: {', '.join(sorted(kept))}", saves=sorted(kept))
    elif kept:
        print(f"kept in saves/: {', '.join(sorted(kept))}", flush=True)
    return kept


def latest_save(arena: Arena) -> Path | None:
    """The match's save in saves/ that a resume goes on from (`newest_save`)."""
    found = {p.name: p for p in (ROOT / "saves").glob(f"{arena.prefix}auto-t*.*")}
    name = newest_save([(n, p.stat().st_mtime) for n, p in found.items()])
    return found[name] if name is not None else None


SUSPEND_WAIT = 600.0                  # seconds suspend gives the referee to save the turn standing


def _referee(arena: Arena, path: str, method: str = "GET") -> dict[str, object]:
    """The referee's status server asked on the host's localhost, with the status token."""
    request = urllib.request.Request(f"http://127.0.0.1:{arena.status_port}{path}", method=method,
                                     headers={"Authorization": f"Bearer {tokens().get(STATUS_TOKEN, '')}"})
    with urllib.request.urlopen(request, timeout=30) as r:
        got: dict[str, object] = json.loads(r.read())
        return got


def save_now(arena: Arena, wait: float) -> tuple[str, int] | str:
    """The referee asked to save the turn standing (POST /save), as it makes a turn's save - through the host's
    menus at the first moment its screen is free (another seat's move): the save file and its turn, or why there is
    none."""
    try:
        ask = int(str(_referee(arena, "/save", "POST")["ask"]))
    except (OSError, ValueError, KeyError) as e:
        # (urllib's HTTPError is an OSError: a referee from before suspend answers 501)
        return f"the referee does not take the request ({e})"
    print(f"the referee is asked to save the turn standing (it waits for the host's screen to be free; up to "
          f"{wait:.0f} s)", flush=True)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        time.sleep(3)
        try:
            match = _referee(arena, "/match")
        except (OSError, ValueError):
            continue
        if int(str(match.get("answered", 0))) >= ask:
            return str(match.get("saved_file", "")), int(str(match.get("saved", -1)))
    return f"no save in {wait:.0f} s"


def suspend(engine: str, arena: Arena, compose: list[str], env: dict[str, str], wait: float, fresh: bool) -> int:
    """Takes the match down to be gone on with later: the referee saves the turn standing (`save_now`; `fresh`
    False: the latest save is taken as it is), the saves are kept in saves/, the containers go - and the seats' data
    directories (the bots' memory), the referee's and the compose file stay. `resume` starts it again from that save."""
    flag = f" --game-name {arena.name}" if arena.name else ""
    if not arena.compose_file.exists():
        print(f"no match has been started ({arena.compose_file.relative_to(ROOT)} is missing)", file=sys.stderr)
        return 1
    if (was := Suspension.read(arena.suspended_file)) is not None:
        print(f"the match is suspended already, at turn {was.turn} ({was.save}): tools/arena.py resume{flag}",
              file=sys.stderr)
        return 1
    host = arena.container("game1")
    if fresh:
        if not _running(engine, host):
            print(f"the match is not running: no save of the turn standing can be made. `tools/arena.py suspend{flag} "
                  "--no-save` suspends it on its latest save", file=sys.stderr)
            return 1
        made = save_now(arena, wait)
        if isinstance(made, str):
            print(f"error: {made} - the match runs on as it was. Try again, or `tools/arena.py suspend{flag} --no-save` "
                  "suspends it on its latest save", file=sys.stderr)
            return 1
    keep_saves(engine, arena)
    latest = latest_save(arena)
    if latest is None:
        print(f"no save of this match in saves/ ({arena.prefix}auto-t*): nothing to resume from - the match runs on "
              "as it was", file=sys.stderr)
        return 1
    if fresh and save_turn(latest.name) != made[1]:
        print(f"error: the save made ({made[0]}) is not the newest in saves/ ({latest.name}) - the match runs on as "
              "it was", file=sys.stderr)
        return 1
    if quietly(compose + ["down"], env):
        return 1
    turn = save_turn(latest.name) or 0
    arena.suspended_file.write_text(Suspension(latest.name, turn, time.time()).to_json())
    kept = [str(d.relative_to(ROOT)) for d in sorted(ROOT.glob(f"arena/{arena.prefix}seat*")) if d.is_dir()]
    print(f"suspended at turn {turn}, on saves/{latest.name}; the bots' memory is kept in {', '.join(kept)}. "
          f"Go on with it: tools/arena.py resume{flag}", flush=True)
    return 0


def resume(engine: str, arena: Arena, compose: list[str], env: dict[str, str]) -> int:
    """Starts the match again from its newest save (`latest_save`), with the same seats, bots and settings: its saves
    are kept first (saves/NAME-auto-tNNN), the containers go, and the referee loads that save and hosts it anew; the
    bots recall their memory from their data directories, which stay. What a match does when its host is lost, and
    how a suspended one goes on (`suspend`) - a seat for a person is waited for in the lobby again, as at the start."""
    if not arena.compose_file.exists():
        print(f"no match has been started ({arena.compose_file.relative_to(ROOT)} is missing)", file=sys.stderr)
        return 1
    suspended = arena.suspended_file.exists()
    spec = json.loads(arena.compose_file.read_text())
    person = human_seat(spec)
    if suspended:
        # its ports were let go: another match (or program) may hold them now
        instances = sum(1 for s in spec["services"] if re.fullmatch(r"game\d|human", s))
        taken = [p for p in arena.ports(instances) if not free_port(p)]
        if person is not None and person[0] is Human.NATIVE and not free_port(GAME_PORT):
            taken.append(GAME_PORT)
        if taken:
            print(f"error: ports {taken} are in use: the suspended match cannot come back on its ports until they "
                  "are free", file=sys.stderr)
            return 2
    keep_saves(engine, arena)
    latest = latest_save(arena)
    if latest is None:
        print(f"no save of this match in saves/ ({arena.prefix}auto-t*): nothing to resume from", file=sys.stderr)
        return 1
    if not suspended:                     # (a suspended match has no containers to take down)
        subprocess.call(compose + ["down"], env=env)
    spec = json.loads(arena.compose_file.read_text())
    command = spec["services"]["referee"]["command"]
    while "--attach" in command:          # a referee made anew to follow the match (bulk.py deploy): now it loads
        command.remove("--attach")
    if "--save" in command:
        command[command.index("--save") + 1] = latest.name
    else:
        command += ["--save", latest.name]
    arena.compose_file.write_text(json.dumps(spec, indent=2) + "\n")
    games = sorted((s for s in spec["services"] if re.fullmatch(r"game\d", s)), key=lambda s: int(s[4:]))
    # a match taken down has lost its data directories: made anew by Podman they are the host user's, and the
    # referee and the bots (another user in the container) die on their first write - the bots' memory is gone with them
    for folder in [arena.referee_data(), *(arena.data(int(g[4:])) for g in games)]:
        if not folder.exists():
            print(f"{folder.relative_to(ROOT)} is gone (the match was taken down): starting it empty", file=sys.stderr)
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o777)
    if subprocess.call(compose + ["up", "-d", *games], env=env):
        return 1
    for game in games:
        if subprocess.call([engine, "cp", str(latest), f"{arena.container(game)}:{GAME_DIR}/{latest.name}"]):
            return 1
    print(f"resuming from {latest.name}", flush=True)
    if (code := subprocess.call(compose + ["up", "-d"], env=env)) != 0:
        return code
    arena.suspended_file.unlink(missing_ok=True)
    if person is not None:
        print(joining(*person), flush=True)
    return 0


def revive(engine: str, arena: Arena, seats: list[int]) -> int:
    """Starts the game again in the seats' containers, and their bots after it.

    The game container outlives its game (the entrypoint waits for good): the game is started in it again, at the
    main menu, and the bot after it. The referee sees the seat in the main menu with its people under the AI and
    joins it to the match again (Lobby.rejoin). Seat 1 hosts the network game: when its game dies, the match is over
    for every seat - start a new one from the referee's last save (start --save)."""
    for n in seats:
        if n == 1:
            print("seat 1 hosts the game: its loss ends the match for everyone - "
                  "start again from the last save (tools/arena.py start --save FILE ...)", file=sys.stderr)
            continue
        # Wine's debugger holds a crashed game's sockets open, and the host then never lets the seat go: it goes too
        subprocess.call([engine, "exec", arena.container(f"game{n}"), "pkill", "-9", "-f", "winedbg"],
                        stderr=subprocess.DEVNULL)
        if subprocess.call([engine, "exec", arena.container(f"game{n}"), "civ2ctl", "restart"]):
            return 1
    guests = [n for n in seats if n != 1]
    return subprocess.call([engine, "restart", *(arena.container(f"bot{n}") for n in guests)]) if guests else 1


#: asked in the seat's own network, as its bot would: how long the game has rested, and heard nothing from the others
_PROBE = """
import os, sys
sys.path.insert(0, "/py/civ2bot")
from civ2bot.client import Civ2Client
from civ2bot import Player
c = Civ2Client(sys.argv[1], 4950, token=os.environ[sys.argv[2]], timeout=10)
p = Player(c)
g = p._raw.game()
print(c.idle_ms(), *c.net_state(), p.view.game().turn if p.lobby.in_game() else -1, g.current_civ, g.human_civ)   # 7 numbers
"""


_THREADS = """
import os, sys, time
sys.path.insert(0, "/py/civ2bot")
from civ2bot.client import Civ2Client
c = Civ2Client(sys.argv[1], 4950, token=os.environ[sys.argv[2]], timeout=20)
print(c._request("PING"))                  # which patches this game process runs (the DLL it loaded at its start)
print(*c.net_state())
for sample in range(3):                    # a thread caught in a loop stands in it at every sample
    if sample:
        time.sleep(0.2)
    print(f"sample {sample + 1}")
    print("\\n".join(c.threads()))
units = c.read(0x6560F0, 0x20 * 2048)       # the units table (layout.UNITS_ADDR): the stack chains the game walks
print("units table (hex):", units.hex())    # kept whole: the chains can be read again when a cycle is found elsewhere
"""
UNITS_HEX = "units table (hex): "


def _stack_chains(threads: str) -> str:
    """The _THREADS answer with the units table's stack chains read on this side (the arena's code is not in the bot's
    sandbox): their cycles and the fields pointing out of the table, before the table itself."""
    lines = threads.splitlines(keepends=True)
    at = next((i for i, line in enumerate(lines) if line.startswith(UNITS_HEX)), None)
    if at is None:
        return threads
    units = bytes.fromhex(lines[at][len(UNITS_HEX):].strip())
    said = []
    for free_slots in (False, True):
        cycles = stack_cycles(units, free_slots)
        said.append(f"stack chains from {'every slot' if free_slots else 'the units in use'}: {len(cycles)} cycle(s)"
                    + "".join(f"; {x.chain} {x.indices}" for x in cycles) + "\n")
    exits = stack_exits(units)
    said.append(f"stack chain fields pointing out of the table: {len(exits)}"
                + "".join(f"; {x.chain} of {x.index} -> {x.to}" for x in exits[:12]) + "\n")
    return "".join(lines[:at] + said + lines[at:])


def _running(engine: str, container: str) -> bool:
    out = subprocess.run([engine, "inspect", container, "--format", "{{.State.Running}}"], capture_output=True, text=True)
    return out.stdout.strip() == "true"


def _ask_game(engine: str, arena: Arena, n: int, script: str) -> "subprocess.CompletedProcess[str]":
    """`script` run against seat n's game from its bot container where it runs, otherwise from a passing botbox
    container on the bot's network: a bot that has left (b711 s1 t380, its STUCK ladder's "leave") must not leave
    the revive's evidence without the game's threads."""
    bot = arena.container(f"bot{n}")
    if _running(engine, bot):
        return subprocess.run([engine, "exec", "--env-file", str(ENV), bot, "python", "-c", script, f"game{n}",
                               f"CIV2_TOKEN_{n}"], capture_output=True, text=True, timeout=60)
    return subprocess.run([engine, "run", "--rm", "--network", f"{arena.project}_bot{n}", "--env-file", str(ENV),
                           *volume(ROOT / "python", "/py", read_only=True), "--entrypoint", "python",
                           "civ2-botbox", "-c", script, f"game{n}", f"CIV2_TOKEN_{n}"],
                          capture_output=True, text=True, timeout=60)


def _seat_state(engine: str, arena: Arena, n: int) -> tuple[str, tuple[int, int, int] | None, int, int, int]:
    """How the seat's game is ("crashed": no game, or Wine's debugger standing; "starting": its container is starting
    it; "?": it does not answer; "" for one that runs), where it stands - (turn, whose move it shows, its own people),
    None outside a game (the main menu of a seat lost or destroyed, the referee's to see to) - how long its game
    has rested and heard nothing (ms; -1 unknown), and the bytes it has not read from its network (-1 unknown)."""
    # One exec for both questions, and the network asked from the seat's own bot container where it runs: a campaign
    # of fifty seats, each looked at every two minutes, made a container every four seconds and filled the journal
    game = arena.container(f"game{n}")
    status = subprocess.call([engine, "exec", game, "sh", "-c",
                              "civ2ctl status; s=$?; pgrep -f '[w]inedbg' >/dev/null && exit 9; exit $s"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if status == 3:                        # being started: the container copies the game in first
        return "starting", None, -1, -1, -1
    if status != 0:                        # no game, or Wine's debugger standing (9)
        return "crashed", None, -1, -1, -1
    probe = _ask_game(engine, arena, n, _PROBE)
    try:
        idle, _peers, quiet, unread, turn, moving, own = (int(v) for v in probe.stdout.split())
    except ValueError:
        return "?", None, -1, -1, -1
    return "", ((turn, moving, own) if turn >= 0 else None), idle, quiet, unread


class RefereeLog:
    """The referee's word on the match read from its log (the log store: stream REFEREE), for a match whose referee
    serves no status (no status token): what the status server's GET /match and the seats' `rejoin` say otherwise.
    Reads what came since the last look."""

    #: the referee's rejoin records the supervisor acts on, by their `why`
    TOLD = (Rejoin.NO_BOT, Rejoin.BLIND, Rejoin.PLAYING)

    def __init__(self, match: str) -> None:
        self.match = match
        self.since = time.time()
        self.saved = 0                                        # saves seen
        self.stall: tuple[int, float, float] | None = None
        self.rejoin: dict[int, str] = {}

    def read(self, host_turn: int | None) -> None:
        said = logstore.read(logstore.Query(self.match, "referee", logs.Level.INFO, logs.Stream.REFEREE,
                                            since=self.since))
        for e in said:
            r, d = e.record, e.record.data
            self.since = max(self.since, r.time + 1e-3)
            if r.about(RefereeTopic.SAVE) and "filename" in d:
                self.saved += 1
            elif r.about(RefereeTopic.STALL):
                self.stall = (int(str(d["turn"])), r.time, float(str(d["seconds"])))
            elif r.about(RefereeTopic.REJOIN) and str(d.get("why")) in {w.name for w in self.TOLD}:
                self.rejoin[int(str(d["seat"]))] = Rejoin[str(d["why"])].value
        # a host that does not answer is a host still standing where it was reported (b032)
        if self.stall is not None and host_turn is not None and host_turn != self.stall[0]:
            self.stall = None


def _seat_views(engine: str, arena: Arena, seats: int, running: set[str], log: RefereeLog, referee: str | None) \
        -> tuple[dict[int, SeatView], tuple[int, float, float] | None, object]:
    """Every seat's view (`SeatView`), asked of the referee in one request (GET /seats, the status token) - a seat
    that does not answer there, or every seat of a referee without the status server, looked at in its containers
    (`_seat_state`) - with the referee's word on the match (GET /match, or its log): the turn standing, and a mark
    that changes with every save."""
    answers: dict[int, dict] = {}
    match: dict = {}
    token = tokens().get(STATUS_TOKEN, "")
    if token:
        for path in ("/seats", "/match"):
            request = urllib.request.Request(f"http://127.0.0.1:{arena.status_port}{path}",
                                             headers={"Authorization": f"Bearer {token}"})
            try:
                with urllib.request.urlopen(request, timeout=60) as r:
                    got = json.loads(r.read())
            except (OSError, ValueError):
                continue
            if path == "/seats":
                answers = {a["seat"]: a for a in got}
            else:
                match = got
    served = bool(match)
    if not served and referee is not None:
        host_turn = next((a["turn"] for a in answers.values() if a.get("seat") == 1 and a.get("turn", -1) >= 0), None)
        log.read(host_turn)
    views = {}
    for n in range(1, seats + 1):
        a = answers.get(n)
        if a is None or "error" in a:
            state, where, idle, quiet, unread = _seat_state(engine, arena, n)
        else:
            state, idle, quiet, unread = "", a["idle_ms"], a["quiet_ms"], a.get("unread", -1)
            where = (a["turn"], a["moving"], a["own"]) if a["turn"] >= 0 else None
        word = (a or {}).get("rejoin") or log.rejoin.get(n, "")
        heartbeat_age, done_at = _heartbeat(arena, n)
        views[n] = SeatView(n, state, where, idle, quiet, unread, bot_running=arena.container(f"bot{n}") in running,
                            heartbeat_age=heartbeat_age, bot_done_at=done_at, plays_until=_until_turn(arena, n),
                            rejoin=word, census_ask=_census_ask(arena, n), simultaneous=_simultaneous(arena, n))
    if served:
        stall = match.get("stall")
        return views, ((stall["turn"], stall["since"], stall["limit"]) if stall else None), match.get("saved")
    return views, log.stall, log.saved


REFEREE_GRACE = 90.0                  # seconds a stopped referee is given before its match counts as over
STACKS_WAIT = 3.0                     # seconds a stuck bot is given to write its stacks before it is started again


def _keep_evidence(engine: str, arena: Arena, n: int) -> str:
    """What the seat's game showed before it is revived: a picture of its screen, the end of its bot's log and the
    network's state, in the seat's data directory (revived-<time>.png/.log/.net) - for finding out later why it stopped."""
    game, stamp = arena.container(f"game{n}"), time.strftime("%Y%m%d-%H%M%S")
    folder = arena.data(n)
    subprocess.call([engine, "exec", "-u", "civ", game, "import", "-display", ":0", "-window", "root", "/tmp/revived.png"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.call([engine, "cp", f"{game}:/tmp/revived.png", str(folder / f"revived-{stamp}.png")],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # the bot's last words before the revive (Wine's own log held nothing but the sound system's complaints)
    tail = [e.record.as_text() for e in logstore.last(logstore.match_name(arena.name), f"seat{n}", 120)]
    (folder / f"revived-{stamp}.log").write_text("\n".join(tail) + "\n")
    # ... and the network's side of it: the seat's TCP connections with the kernel's counters (bytes received, when
    # last, retransmissions, queue lengths) and the host's view of its peers - whether the host's words stopped
    # coming or stopped being read is the question behind a client that hears nothing (findings: clients that lose
    # step with the host)
    look = "date; cat /proc/net/snmp | grep -E '^(Tcp|Udp):'; grep -E '^TcpExt' /proc/net/netstat; ss -tinp"
    net = []
    for who, c in (("seat", game), ("host", arena.container("game1"))):
        out = subprocess.run([engine, "exec", c, "sh", "-c", look], capture_output=True, text=True)
        net.append(f"--- {who} ({c})\n{out.stdout}{out.stderr}")
    # ... and where the game's threads stand (THREADS: the module at each one's instruction pointer and the return
    # addresses on its stack, three samples), and whether the units' stack chains have a cycle - asked from the seat's
    # bot container as the probe is: a game that has stopped reading its network is caught in the act, since no
    # debugger can attach in the game's container
    try:
        out = _ask_game(engine, arena, n, _THREADS)
        net.append(f"--- the game's threads, and its units' stack chains\n{_stack_chains(out.stdout)}{out.stderr}")
    except subprocess.TimeoutExpired:
        net.append("--- the game's threads: no answer in 60 s")
    (folder / f"revived-{stamp}.net").write_text("\n".join(net))
    return f"{folder.relative_to(ROOT)}/revived-{stamp}.*"


def supervise(engine: str, arena: Arena, every: float, hung: float,
              resume_host: tuple[list[str], dict[str, str]] | None = None) -> int:
    """Watches a match's seats and cures what it sees, as `civ2arena.arena.Watch` judges it (the rules are
    `RULES` there, with their patience): a seat whose game is gone or hung, or stands out of step with the host, is
    revived - as a player would restart a game that stopped answering and join again (`revive`); a bot that left or
    whose heartbeat stands still is started again; a seat whose game finds no game to join is started anew on the
    referee's word. Seat 1, the host, is only reported - its loss ends the match - unless `resume_host` (compose
    command and environment) is given: then the match is started again from the referee's latest save (`resume`),
    as it is when a turn stands twice the referee's limit. Runs until the match is gone or over (the referee has left).

    A person's seat (`start --human`, `--human-browser`) is none of its seats: it has no bot, and its game is the
    person's own, never looked at, revived or restarted here. The bots of such a match are watched and cured as in any
    match; the match itself is never started again from a save on its own, `resume_host` or not - that takes the
    host's game down and the person out of theirs - so what would resume it is reported, and left to the person
    (`tools/arena.py resume`, and they join again)."""
    folder = arena.supervisor_data()
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o777)
    logs.configure(logs.Outbox(folder / logs.OUTBOX_DIR))
    print(f"supervising; its log: tools/logs.py follow --match {logstore.match_name(arena.name)!r} --source supervisor",
          flush=True)
    try:
        people = seats_for_people(json.loads(arena.compose_file.read_text()))
    except (OSError, ValueError):
        people = 0
    if people:
        _log.important(SupervisorTopic.MATCH, "a person plays in this match: its bots are watched as ever, and the "
                       "match is not started again from a save on its own", people=people)
    try:
        return _supervise(engine, arena, every, hung, None if people else resume_host, people=people)
    except Exception:
        _log.exception(SupervisorTopic.MATCH, "the supervisor failed")
        raise


def _supervise(engine: str, arena: Arena, every: float, hung: float,
               resume_host: tuple[list[str], dict[str, str]] | None, people: int = 0) -> int:
    # the own-move clocks survive the supervisor's restart (every deploy makes one): Watch.with_own_moves
    clocks = arena.supervisor_data() / OWN_MOVES_FILE
    try:
        watch = Watch().with_own_moves(clocks.read_text())
    except OSError:
        watch = Watch()
    kept_clocks = watch.own_moves_json()
    log = RefereeLog(logstore.match_name(arena.name))
    kept_for: object = None                                   # the referee's save mark the saves were last kept for
    pictured: set[tuple[int, float]] = set()                  # the census asks whose picture was taken (seat, when)
    while True:
        games = game_containers(engine, arena)
        running = {c["name"] for c in _containers(engine)}
        if not any(g in running for g in games):
            _log.important(SupervisorTopic.MATCH, "the match is gone")
            return 0
        referee = next((c["name"] for c in _containers(engine, every=True)
                        if c["project"] == arena.project and c["service"] == "referee"), None)
        if referee is not None and referee not in running:
            # A referee being made anew (bulk.py deploy remakes them to follow the match) stands stopped for a moment:
            # taken for one that had left, it had two matches taken down (b001, b005). Looked at again after a while.
            time.sleep(REFEREE_GRACE)
            again = next((c["name"] for c in _containers(engine, every=True)
                          if c["project"] == arena.project and c["service"] == "referee"), None)
            if again is None or again in {c["name"] for c in _containers(engine)}:
                continue
        if referee is not None and referee not in running:
            # it leaves when every seat's game is over: a game that has ended works on at its closing screens and
            # would look hung
            _log.important(SupervisorTopic.MATCH, "the referee has left: the match is over")
            return 0
        views, stall, save_mark = _seat_views(engine, arena, len(games), running, log, referee)
        if save_mark != kept_for:
            # the referee's saves kept as they come: a reboot stops the games, and what stood only in their
            # containers is gone with them
            kept_for = save_mark
            keep_saves(engine, arena, stamped=True)
        host = views.get(1)
        if host is not None and host.where is not None:
            logs.set_turn(host.where[0])
        _census_pictures(engine, arena, views, pictured)
        look = Look(views, time.time(), int(hung * 1000), stall, _a_bot_playing(arena, len(games)))
        for v in watch.judge(look):
            if v.cure is Cure.RESUME or (v.cure is Cure.REVIVE and v.seat == 1):
                if resume_host is None:
                    _log.warning(SupervisorTopic.HOST, f"seat 1 (the host) {v.rule}: {v.detail} - start again from the "
                                 "last save" + (" (tools/arena.py resume; the person joins again)" if people else ""),
                                 seat=1, rule=v.rule, detail=v.detail, cure=v.cure)
                    continue
                evidence = _keep_evidence(engine, arena, 1)
                _log.important(SupervisorTopic.RESUME, f"{'seat 1 (the host) ' if v.seat == 1 and v.cure is not Cure.RESUME else ''}"
                               f"{v.rule}: {v.detail} - the match again from its latest save ({evidence})",
                               seat=v.seat, rule=v.rule, detail=v.detail, cure=v.cure, evidence=evidence)
                resume(engine, arena, *resume_host)
                watch.acted(v, look)
                break
            if v.cure is Cure.REVIVE:
                evidence = _keep_evidence(engine, arena, v.seat)
                _log.warning(SupervisorTopic.REVIVE, f"seat {v.seat} {v.rule}: {v.detail} - reviving it ({evidence})",
                             seat=v.seat, rule=v.rule, detail=v.detail, cure=v.cure, evidence=evidence)
                revive(engine, arena, [v.seat])
            elif v.cure in (Cure.RESTART_BOT, Cure.START_BOT):
                _log.warning(SupervisorTopic.BOT, f"seat {v.seat} {v.rule}: {v.detail} - starting it again",
                             seat=v.seat, rule=v.rule, detail=v.detail, cure=v.cure)
                if v.cure is Cure.RESTART_BOT:
                    _ask_stacks(engine, arena, v.seat)
                _bot_anew(engine, arena, v.seat)
            watch.acted(v, look)
        if (now_clocks := watch.own_moves_json()) != kept_clocks:
            try:
                clocks.parent.mkdir(parents=True, exist_ok=True)
                clocks.write_text(now_clocks)
                kept_clocks = now_clocks
            except OSError:
                pass
        time.sleep(every)


def _ask_stacks(engine: str, arena: Arena, seat: int) -> None:
    """The bot about to be started again asked for its threads' stacks first (SIGUSR1 to the runner, PID 1 of its
    container: run.py writes them to its outbox, the log server files them): b853 s2 stood silent 390-406 s in its own
    move at t346-348 and was restarted three times with nothing to say where it stood."""
    subprocess.call([engine, "kill", "--signal", "SIGUSR1", arena.container(f"bot{seat}")],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(STACKS_WAIT)


def _bot_anew(engine: str, arena: Arena, seat: int) -> None:
    """The seat's bot container made anew from the match's compose file and started: a plain start would take up the
    mounts it was made with - the code of a deploy before (b109's host bot, stopped across three deploys, was started
    on the code of the first, whose bug had stopped it)."""
    compose = [engine, "compose", "-f", str(arena.compose_file), "--env-file", str(ENV)]
    subprocess.call(compose + ["up", "-d", "--no-deps", "--force-recreate", f"bot{seat}"],
                    env=dict(os.environ, **tokens(), **compose_env()), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _a_bot_playing(arena: Arena, seats: int) -> bool:
    """Whether a seat's bot is in its own move and its heartbeat shows progress within HEARTBEAT_QUIET."""
    now = time.time()
    for n in range(1, seats + 1):
        try:
            beat = json.loads((arena.data(n) / "heartbeat.json").read_text())
        except (OSError, ValueError):
            continue
        if beat.get("ours") and now - float(beat.get("at", 0)) < 60 and now - float(beat.get("progress_at", 0)) < HEARTBEAT_QUIET:
            return True
    return False


def _heartbeat(arena: Arena, n: int) -> tuple[float | None, int | None]:
    """The seat's bot's heartbeat (heartbeat.json in its data directory): seconds since it was written, and the turn
    the bot finished its game at when it did ("done"); (None, None) without one."""
    try:
        state = json.loads((arena.data(n) / "heartbeat.json").read_text())
        age = time.time() - float(state["at"])
        done_at = int(state["turn"]) if state.get("doing") == "done" and state.get("turn", -1) >= 0 else None
        return age, done_at
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def _census_ask(arena: Arena, n: int) -> tuple[float, str, str] | None:
    """The seat's bot's census ask (heartbeat.json "census_ask"): when, the stage, the census in words; None without."""
    try:
        ask = json.loads((arena.data(n) / "heartbeat.json").read_text()).get("census_ask")
        return (float(ask["at"]), str(ask["stage"]), str(ask.get("census", ""))) if ask else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _simultaneous(arena: Arena, n: int) -> bool:
    """Whether the seat's bot has read in the game's profile that the humans move at once (heartbeat.json)."""
    try:
        return json.loads((arena.data(n) / "heartbeat.json").read_text()).get("simultaneous") is True
    except (OSError, ValueError, AttributeError):
        return False


def _census_pictures(engine: str, arena: Arena, views: dict[int, SeatView], taken: set[tuple[int, float]]) -> None:
    """A picture of each seat's screen its bot's census asked for (a window it cannot name, read twice): taken once
    per ask, the documented way (import on the game's display), kept as census-<time>.png in the seat's data
    directory - the evidence for naming the window next time."""
    for n, v in views.items():
        ask = v.census_ask
        if ask is None or ask[1] != "screenshot" or (n, ask[0]) in taken or time.time() - ask[0] > 600:
            continue
        taken.add((n, ask[0]))
        game, stamp = arena.container(f"game{n}"), time.strftime("%Y%m%d-%H%M%S")
        subprocess.call([engine, "exec", "-u", "civ", game, "import", "-display", ":0", "-window", "root",
                         "/tmp/census.png"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        dest = arena.data(n) / f"census-{stamp}.png"
        subprocess.call([engine, "cp", f"{game}:/tmp/census.png", str(dest)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _log.warning(SupervisorTopic.CENSUS, f"seat {n}: its census cannot name a window ({ask[2]}) - the screen "
                     f"kept ({dest.relative_to(ROOT)})", seat=n, census=ask[2], picture=str(dest.relative_to(ROOT)))


def _until_turn(arena: Arena, n: int) -> int:
    """The turn the seat's bot plays until (run.json in its data directory; kept across restarts)."""
    try:
        return int(json.loads((arena.data(n) / "run.json").read_text()).get("until_turn", 1 << 30))
    except (OSError, ValueError, TypeError):
        return 1 << 30


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=os.environ.get("CIV2_ENGINE") or ("podman" if shutil.which("podman") else "docker"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    named = argparse.ArgumentParser(add_help=False)
    named.add_argument("--game-name", metavar="NAME", default=None,
                       help="the match's name: several matches can run side by side, each with its own containers, "
                            "data files (arena/NAME-seat<N>/) and ports; without it, the match without a name")
    s = sub.add_parser("start", parents=[named], help="a new match: one seat per bot package given")
    s.add_argument("--port-base", type=int, default=DEFAULT_PORT_BASE, metavar="PORT",
                   help=f"the match's ports: all seats in one picture on PORT, seat N on PORT+N (default {DEFAULT_PORT_BASE})")
    s.add_argument("bots", nargs="+", type=Path, metavar="BOT")
    s.add_argument("--turns", type=int, default=500)
    s.add_argument("--world-size", default="Small")
    s.add_argument("--difficulty", default="Prince")
    s.add_argument("--civs", type=int, help="civilizations in all (3-7, at least one per seat); the rest are the game's AI")
    s.add_argument("--barbarians", help="villages-only, roving-bands, restless-tribes, raging-hordes")
    s.add_argument("--map-size", metavar="XxY", help="a custom world, e.g. 32x32 (each side 20-250, x·y 1000-10000)")
    s.add_argument("--land-mass", help="small, normal, large")
    s.add_argument("--land-form", help="archipelago, varied, continents")
    s.add_argument("--climate", help="arid, normal, wet")
    s.add_argument("--temperature", help="cool, temperate, warm")
    s.add_argument("--age", help="young, middle, old")
    s.add_argument("--rules", metavar="RULE,...", help="custom rules: bloodlust (no spaceships), flat-world, "
                   "simplified-combat, no-restart, accelerated-startup")
    s.add_argument("--starting-year", metavar="YEAR", help="an accelerated start: '3600 B.C.' or '3200 B.C.'")
    s.add_argument("--judged", action="store_true",
                   help="one seat played as a network game: saving and loading are the referee's alone")
    s.add_argument("--people", metavar="PEOPLE,...",
                   help="with --save: the people each seat takes over, in seat order (Spanish,Zulus - the adjective or "
                        "the plural the game's list begins the row with; @k: the k-th people still alive)")
    s.add_argument("--save-every", type=int, default=0, metavar="N", help="the referee saves every N turns (auto-tNNN)")
    s.add_argument("--save", type=Path, metavar="FILE",
                   help="start from this save (.net for several seats, .sav for one), looked for in saves/ too")
    s.add_argument("--no-scoreboard", dest="scoreboard", action="store_false",
                   help="leave out the spectators' scoreboard (the grid's last tile: what each bot is telling us)")
    s.add_argument("--detach", "-d", action="store_true")
    s.add_argument("--allow-changed", action="store_true", help="run even if a package does not match bots.lock")
    s.add_argument("--seat-library", action="append", default=[], metavar="SEAT=DIR",
                   help="the seat's bot runs this copy of civ2bot instead of the match's (an older bot on its era's "
                        "library); the referee and the other seats keep the match's")
    s.add_argument("--human", dest="human", action="store_const", const=Human.NATIVE,
                   help="a seat for you beside the bots', waited for in the game's lobby: the host's game port "
                        f"({GAME_PORT}) is published on this machine's localhost and you join from your own Civilization "
                        "II MGE (Multiplayer Game, Internet Game, Join a Multiplayer Game, 127.0.0.1)")
    s.add_argument("--human-browser", dest="human", action="store_const", const=Human.BROWSER,
                   help="the seat for you is a game instance of the match with no bot, played in the browser at its "
                        "noVNC; no port of the game's is published")
    s.add_argument("--screen", metavar="WxH",
                   help="every game's screen size, 4:3 from 640x480 to 1920x1440 (default: the image's, 1280x960)")
    s.add_argument("--human-wait", type=float, default=HUMAN_WAIT, metavar="SECONDS",
                   help=f"with --human or --human-browser: how long the referee waits for you in the lobby (default {HUMAN_WAIT:.0f}); after "
                        "that the game starts without you, and joining it later takes over a civilization of the AI's")
    r = sub.add_parser("restart", parents=[named], help="restart bots after a change in their code; they keep their memory")
    r.add_argument("seats", nargs="*", type=seat_number, metavar="SEAT")
    r.add_argument("--referee", action="store_true",
                   help="the referee too, made anew to follow the running match (--attach): it takes up the copy")
    r.add_argument("--recreate", action="store_true",
                   help="make the containers anew from the match's compose file (a changed mount), not only restart them")
    r.add_argument("--library", type=Path, metavar="DIR",
                   help="run this copy of civ2bot (a deployed copy, tools/bulk.py deploy): the compose file is pointed at "
                        "it and the containers made anew (every seat's when none is named); the file is the one read, not "
                        "CIV2BOT_LIBRARY, after a start")
    rv = sub.add_parser("revive", parents=[named],
                        help="start the game again in seats whose game has died, and their bots; the referee rejoins them")
    rv.add_argument("seats", nargs="+", type=seat_number, metavar="SEAT")
    sp = sub.add_parser("suspend", parents=[named],
                        help="pause the match: saved now and taken down, the bots' memory kept, to be resumed later")
    sp.add_argument("--wait", type=float, default=SUSPEND_WAIT, metavar="S",
                    help=f"seconds the referee is given to save the turn standing (default {SUSPEND_WAIT:.0f})")
    sp.add_argument("--no-save", dest="fresh", action="store_false",
                    help="no save now: suspended on the match's latest save (a match already stopped)")
    sub.add_parser("resume", parents=[named],
                   help="start the match again from its newest save (suspended, or its host lost): same seats, same "
                        "bots, their memory")
    sv = sub.add_parser("supervise", parents=[named],
                        help="revive the seats whose game crashes or hangs, for as long as the match runs")
    sv.add_argument("--every", type=float, default=120, metavar="S", help="seconds between looks (default 120)")
    sv.add_argument("--resume", action="store_true",
                    help="when the host's game crashes or hangs, start the match again from the latest save")
    sv.add_argument("--hung", type=float, default=1800, metavar="S",
                    help="a game working this long with nothing heard from the network has hung (default 1800: a "
                         "network game never looks at rest, and a bot's own turn has taken twelve minutes)")
    sh = sub.add_parser("shell", parents=[named], help="a shell in a seat's bot container")
    sh.add_argument("seat", type=seat_number)
    lg = sub.add_parser("logs", parents=[named], help="(read the log with tools/logs.py)")
    lg.add_argument("seat", nargs="?", type=seat_number)
    f = sub.add_parser("fetch", parents=[named], help="fetch a save file from a seat's game directory to saves/")
    f.add_argument("file")
    pu = sub.add_parser("put", parents=[named], help="put a save file into the running match's game directories")
    pu.add_argument("file", type=Path)
    sub.add_parser("down", parents=[named], help="stop and remove the match")
    args = ap.parse_args()

    engine = args.engine
    name = args.game_name or None
    try:
        arena = Arena(name, args.port_base) if args.cmd == "start" else \
            which_arena(engine, name, args.game_name is not None)
    except ArenaError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    compose = [engine, "compose", "-f", str(arena.compose_file), "--env-file", str(ENV)]
    env = dict(os.environ, **tokens(), **compose_env())
    if args.cmd == "logs":
        where = f" --match {arena.name}" if arena.name else " --match ''"
        source = f" --source seat{args.seat}" if args.seat else ""
        print(f"the match's log is read with tools/logs.py: tools/logs.py follow{where}{source}", file=sys.stderr)
        return 2
    if args.cmd in ("start", "restart", "revive", "supervise", "resume"):
        logserver.ensure_running()                    # the outboxes are taken in by it (docs/guides/logging.md)
    if args.cmd == "restart":
        if args.library is not None:
            # the compose file pins the library copy a match started with; CIV2BOT_LIBRARY is read only when the file
            # is written (replayb237 ran its first copy through seven "deployed" fixes)
            library = args.library.resolve()
            if not (library / "__init__.py").is_file():
                print(f"error: {library} is not a copy of civ2bot", file=sys.stderr)
                return 2
            spec = json.loads(arena.compose_file.read_text())
            # the match's copy: the referee's; a seat on a copy of its own (start --seat-library) keeps it
            mount = re.compile(r"^([^:]*)(?=:" + re.escape(LIBRARY_IN_IMAGE) + ":)")
            match_copy = next((m[1] for v in spec["services"]["referee"].get("volumes", []) if (m := mount.match(v))), None)
            for service in spec["services"].values():
                service["volumes"] = [mount.sub(str(library), v) if (m := mount.match(v)) and m[1] == match_copy else v
                                      for v in service.get("volumes", [])]
            arena.compose_file.write_text(json.dumps(spec, indent=1))
            args.recreate = True
            if not args.seats:
                # the copy is the whole match's: a referee alone made anew left l2c's bots on the copy before (pass 8)
                args.seats = sorted(int(m.group(1)) for name in spec["services"]
                                    if (m := re.fullmatch(r"bot(\d+)", name)))
        if not args.seats and not args.referee:
            print("error: name the seats to restart, or --referee", file=sys.stderr)
            return 2
        services = [f"bot{n}" for n in args.seats]
        if args.referee:
            # a referee made anew must follow the match that runs, not wait for a main menu to start one (it did, and
            # left replay7b237 without saves): --attach, as bulk.py's deploy gives it
            spec = json.loads(arena.compose_file.read_text())
            referee = spec["services"]["referee"]
            if "--attach" not in referee["command"]:
                referee["command"] = referee["command"] + ["--attach"]
                arena.compose_file.write_text(json.dumps(spec, indent=1))
            services.append("referee")
            args.recreate = True
        if args.recreate:                  # made anew from the compose file: its mounts are taken up (bulk.py deploy)
            return subprocess.call(compose + ["up", "-d", "--no-deps", "--force-recreate", *services], env=env)
        return subprocess.call([engine, "restart", *(arena.container(f"bot{n}") for n in args.seats)])
    if args.cmd == "revive":
        return revive(engine, arena, args.seats)
    if args.cmd == "supervise":
        return supervise(engine, arena, args.every, args.hung, (compose, env) if args.resume else None)
    if args.cmd == "resume":
        return resume(engine, arena, compose, env)
    if args.cmd == "suspend":
        return suspend(engine, arena, compose, env, args.wait, args.fresh)
    if args.cmd == "shell":
        return subprocess.call([engine, "exec", "-it", arena.container(f"bot{args.seat}"), "sh"])
    if args.cmd == "fetch":                     # from the first seat whose game directory has it
        (ROOT / "saves").mkdir(exist_ok=True)
        for game in game_containers(engine, arena):
            if subprocess.call([engine, "exec", game, "test", "-f", f"{GAME_DIR}/{args.file}"]) == 0:
                return subprocess.call([engine, "cp", f"{game}:{GAME_DIR}/{args.file}", str(ROOT / "saves" / args.file)])
        print(f"{args.file}: in no seat's game directory", file=sys.stderr)
        return 1
    if args.cmd == "put":
        # Every seat gets it: the host loads the game and the others join, but a client that is handed the file
        # itself can be started from it too, and a match begun from a save is worth being able to repeat.
        path = find_save(args.file)
        if path is None:
            print(f"{args.file}: no such file (looked in saves/ and tools/fixtures/ too)", file=sys.stderr)
            return 1
        games = [g for g in game_containers(engine, arena) if g in {c["name"] for c in _containers(engine)}]
        if not games:
            print("no match is running", file=sys.stderr)
            return 1
        for game in games:
            if subprocess.call([engine, "cp", str(path), f"{game}:{GAME_DIR}/{path.name}"]):
                return 1
        print(f"{path.name} → {', '.join(games)}")
        return 0
    if args.cmd == "down":
        if not arena.compose_file.exists():
            print(f"no match has been started ({arena.compose_file.relative_to(ROOT)} is missing)")
            return 0
        keep_saves(engine, arena)
        code = subprocess.call(compose + ["down"], env=env)
        if code == 0:
            arena.suspended_file.unlink(missing_ok=True)      # a suspended match ends here too
            # the match has ended in order: its log taken in to the last record and compacted, its saves thinned,
            # its data directories removed (docs/guides/logging.md: what is kept)
            match = logstore.match_name(arena.name)
            if not logserver.drained(match):
                print("the log server has not taken everything in: the log is left as it is (tools/logs.py status)")
                return code
            left = logstore.finish(match)
            print(f"what is left of {match}: {left.total / 1e6:.1f} MB (log {left.kept / 1e6:.1f}, saves "
                  f"{left.saves / 1e6:.1f})" + (f" - over the {logstore.FINISHED_BUDGET / 1e6:.0f} MB it may leave"
                                                if left.total > logstore.FINISHED_BUDGET else ""))
        return code

    save = None
    if args.save is not None:
        save = find_save(args.save)
        if save is None:
            print(f"{args.save}: no such file (looked in saves/ and tools/fixtures/ too)", file=sys.stderr)
            return 1
    # Nothing is started over a match that runs or is suspended, nor on ports another program (or match) holds
    if arena.suspended_file.exists():
        what = f"a match named {arena.name!r}" if arena.name else "the match without a name"
        flag = f" --game-name {arena.name}" if arena.name else ""
        was = Suspension.read(arena.suspended_file)
        print(f"error: {what} is suspended{f' at turn {was.turn}' if was else ''}: go on with it (tools/arena.py "
              f"resume{flag}), take it down for good first (tools/arena.py down{flag}), or give another --game-name",
              file=sys.stderr)
        return 2
    if arena.project in {a.project for a in running_arenas(engine)}:
        what = f"a match named {arena.name!r}" if arena.name else "the match without a name"
        flag = f" --game-name {arena.name}" if arena.name else ""
        print(f"error: {what} is running: take it down first (tools/arena.py down{flag}), or give another "
              "--game-name", file=sys.stderr)
        return 2
    try:
        from civ2bot.referee import _choice, _map_size, _rules    # the referee's own reading: refused here, not later
        from civ2bot import lobby
        for text, parse in ((args.map_size, _map_size), (args.rules, _rules), (args.land_mass, _choice(lobby.LandMass)),
                            (args.land_form, _choice(lobby.LandForm)), (args.climate, _choice(lobby.Climate)),
                            (args.temperature, _choice(lobby.Temperature)), (args.age, _choice(lobby.Age))):
            if text:
                parse(text)
    except argparse.ArgumentTypeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        libraries: dict[int, Path] = {}
        for given in args.seat_library:
            number, sep, folder = given.partition("=")
            if not sep or not number.isdigit():
                raise ArenaError(f"--seat-library takes SEAT=DIR, not {given!r}")
            libraries[int(number)] = Path(folder)
        match = seats(args.bots, arena, libraries)
        settings = MatchSettings(turns=args.turns, world_size=args.world_size, difficulty=args.difficulty,
                                 civs=args.civs, barbarians=args.barbarians, map_size=args.map_size,
                                 land_mass=args.land_mass, land_form=args.land_form, climate=args.climate,
                                 temperature=args.temperature, age=args.age, rules=args.rules,
                                 starting_year=args.starting_year, save_every=args.save_every,
                                 save=save.name if save else None, judged=args.judged, people=args.people,
                                 human=args.human, human_wait=args.human_wait, screen=args.screen)
        spec = compose_spec(match, settings, compose_env()["CIV2_MOUNT_OPTS"], scoreboard=args.scoreboard)
    except ArenaError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    locked = json.loads((ROOT / "bots.lock").read_text()) if (ROOT / "bots.lock").exists() else {}
    for seat in match:
        if seat.bot.name in locked and seat.bot.parent == ROOT / "bots" and not args.allow_changed:
            if subprocess.call([sys.executable, str(ROOT / "tools/bots.py"), "verify", seat.bot.name]) != 0:
                sys.exit(f"{seat.bot.name} has changed since it was locked in bots.lock – review it again (or --allow-changed)")
    instances = len(match) + (settings.human is Human.BROWSER)
    taken = [p for p in arena.ports(instances) if not free_port(p)]
    if taken:
        print(f"error: ports {taken} are in use: give another --port-base (the match needs "
              f"{arena.grid_vnc_port}, {arena.grid_port}-{arena.novnc_port(instances)})", file=sys.stderr)
        return 2
    if settings.human is Human.NATIVE and not free_port(GAME_PORT):
        # the game dials this port and no other, so it cannot be moved: one match with a seat for a person's own game
        # at a time on a machine
        print(f"error: {LOCALHOST}:{GAME_PORT} cannot be published - the game's own port is in use (another match "
              "with --human, or a Civilization II hosting a game on this machine)", file=sys.stderr)
        return 2
    check_game_dir(ROOT / "resources/civ2mpg")
    if not (ROOT / "native/out/wsock32.dll").exists():
        say("building the DLL (native/out/wsock32.dll)")
        subprocess.check_call([engine, "compose", "-f", str(ROOT / "docker/compose.yaml"), "--profile", "build",
                               "run", "--rm", "build"], env=env)
    if arena.compose_file.exists():                      # a stopped match of this name goes first: its data is reused
        keep_saves(engine, arena)
        say("removing the containers of the last match named so")
        quietly(compose + ["down"], env)
    archived = logstore.archive(logstore.match_name(arena.name))     # the last match of this name: its log set aside
    if archived is not None:
        say(f"the log of the last match named so: {archived.relative_to(ROOT)}")
    arena.log_dir.mkdir(parents=True, exist_ok=True)   # the scoreboard's mount: there before the log server makes it
    try:
        prepare_data(match)
    except ArenaError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    arena.compose_file.write_text(json.dumps(spec, indent=2) + "\n")
    for seat in match:
        say(f"seat {seat.index}: {seat.manifest.name} {seat.manifest.version}  ({seat.bot})  data: {seat.data}"
            + (f"  library: {seat.library}" if seat.library else ""))
    say(f"watch: http://localhost:{arena.grid_port}/ (all seats)" + (f"  match: {arena.name}" if arena.name else ""))
    if settings.human is not None:
        say(joining(settings.human, settings.human_wait,
                    arena.novnc_port(instances) if settings.human is Human.BROWSER else None))
    # The images are built once each, one service per image, before anything comes up: `up --build` builds every
    # service's image on its own and in parallel, and six builds of the same civ2-botbox at once raced in the layer
    # store ("Error: committing container for step ...", b065's start). Matches started side by side build one at a
    # time (build_lock): eight starts after a change to civ2-base's Dockerfile each built it anew and filled the disk.
    one_each = [f"game{match[0].index}", f"bot{match[0].index}", "vncgrid"] + (["scoreboard"] if args.scoreboard else [])
    say("building the images (a few seconds when nothing has changed; the first time, many minutes)")
    began = time.monotonic()
    with build_lock(waiting=lambda: say("waiting for another match's start to finish building the images")):
        if quietly(compose + ["build", *one_each], env):
            say("the images could not be built: the build's output is above", logs.Level.ERROR)
            return 1
    say(f"the images are built ({time.monotonic() - began:.0f} s); starting the containers")
    if save is not None:
        # The game directories live in the containers: the games come up first and get the file, then the rest
        games = [f"game{seat.index}" for seat in match]
        if quietly(compose + ["up", "-d", "--remove-orphans", *games], env):
            return 1
        for game in games:
            # The container's start makes the directory: on a loaded machine the first copy came too early, the start
            # gave up with only the game up and nothing said so but one line (h19b, seen twice in a row)
            container = arena.container(game)
            deadline = time.monotonic() + GAME_DIR_WAIT
            while subprocess.call([engine, "exec", container, "test", "-d", GAME_DIR], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) and time.monotonic() < deadline:
                time.sleep(1)
            if subprocess.call([engine, "cp", str(save), f"{container}:{GAME_DIR}/{save.name}"]):
                print(f"error: {save.name} could not be put in {container}: the match is not started", file=sys.stderr)
                return 1
        say(f"{save.name} → {', '.join(games)}")
    if args.detach:
        if code := quietly(compose + ["up", "--remove-orphans", "-d"], env):
            return code
        say(f"the match runs in the background; its log: tools/logs.py follow --match {arena.name or ''!r}")
        return 0
    return up_until_stopped(compose, env, arena)


def say(text: str, level: logs.Level = logs.Level.INFO) -> None:
    """A line of the script's own in the terminal of a match that is starting or running."""
    print(terminal_line(level.name, ARENA_SOURCE, text), file=sys.stderr if level >= logs.Level.ERROR else sys.stdout,
          flush=True)


def quietly(command: list[str], env: dict[str, str]) -> int:
    """Run a command whose output matters only when it fails: shown then, whole."""
    done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace")
    if done.returncode:
        sys.stderr.write(done.stdout)
    return done.returncode


def up_until_stopped(compose: list[str], env: dict[str, str], arena: Arena) -> int:
    """The match in the foreground, its output in this terminal, until it ends or Ctrl-C stops it.

    Compose runs in a session of its own, so the terminal's Ctrl-C reaches this script alone, which then stops the
    containers with `compose stop` and waits for the output to end. Left to the terminal, the SIGINT went to every
    process at once: the compose provider began a teardown of its own, each container's attach passed the signal
    on into the container, and this script was gone before any of them had finished (their output then came after
    the prompt, with errors about a terminal no longer theirs to read)."""
    # compose's output is read here and written a line at a time in the terminal's form (compose_line);
    # PYTHONUNBUFFERED: podman-compose is Python, and would hold lines back from a pipe
    up = subprocess.Popen(compose + ["up", "--remove-orphans"], env=dict(env, PYTHONUNBUFFERED="1"),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace", start_new_session=True)
    assert up.stdout is not None

    def relay() -> int:
        for raw in up.stdout or ():
            if (line := compose_line(raw)) is not None:
                print(line, flush=True)
        return up.wait()

    try:
        return relay()
    except KeyboardInterrupt:
        pass
    print()                                # the terminal's own "^C" has no line end
    say("stopping the match (Ctrl-C again: without waiting for it)")
    try:
        quietly(compose + ["stop"], env)
        relay()
    except KeyboardInterrupt:
        up.terminate()
        return 130
    named = f" --game-name {arena.name}" if arena.name else ""
    say(f"the match is stopped; `tools/arena.py down{named}` removes its containers and keeps its saves")
    return 130


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:              # Ctrl-C in any other command (supervise, a build): an end, not an error
        sys.exit(130)
