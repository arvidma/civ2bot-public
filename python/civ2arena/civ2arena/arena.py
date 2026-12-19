"""The arena on the host side: which bots take part, and the compose file that runs them in sandboxes.

A match is the list of bot packages given, in seat order; the same package given twice takes two seats. Seat i gets
a game instance `game<i>`, a sandboxed bot `bot<i>` that reaches only that instance, and a data directory
`arena/seat<i>/` mounted as `/data` in the bot's container - the bot's log and memory, which outlive the container.
One seat is a single-player game against the game's AI; several seats are a network game hosted by seat 1.

A match can have one seat more for a person (`Human`, `MatchSettings.human`): a seat with no bot, which the referee
waits for in the game's lobby. The person plays it from their own copy of the game, joining through the host
instance's game port published on the machine's localhost, or in the browser, in a game instance of the match that
has no bot. Either way the bots' sandbox is as it is without one: a bot reaches its own game instance and nothing else.

Several matches can run side by side, each under a name of its own (`Arena`): the name goes into the compose project,
the containers' names and the data files (`arena/<name>-seat<i>/`, `arena/<name>-compose.json`), and each match has
its own ports from a port base. The match without a name is the one that has always been: `civ2-arena`, `civ2-game1`,
`arena/seat1/`, ports from 6100.

Only `read_manifest()` is used on the host: the bots' code is never imported here.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import socket
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import IO, Any, Callable, Mapping

from civ2bot.botkit import BotError, BotManifest, read_manifest
from civ2bot.dev.host import ROOT, SCREEN
from civ2bot.logs import CONTROL, Level

MAX_SEATS = 7                         # the game's network game has seven seats
MIN_CIVS = 3                          # the fewest civilizations the game's setup offers
ARENA_DIR = ROOT / "arena"            # the generated compose file and the seats' data directories (ignored by git)
COVERAGE_DIR = ARENA_DIR / "coverage"   # what each bot and referee exercised, kept across matches (tools/coverage.py)
COMPOSE_FILE = ARENA_DIR / "compose.json"
LOGS_DIR = ARENA_DIR / "logs"         # the log server's store (civ2arena.logstore): a folder per match
BUILD_LOCK = ARENA_DIR / ".build.lock"  # held while a start builds the images (build_lock)
DEFAULT_MATCH = "_default"           # the log's name of the match without a name
PROJECT = "civ2-arena"
DEFAULT_PORT_BASE = 6100              # seat i's noVNC: base+i; all seats in one picture: base
STATUS_OFFSET = 50                    # the referee's status of the seats: base+50
GRID_VNC_OFFSET = -191                # ... and the picture's raw VNC: base-191 (5909 by default; 5910+ are tools/match.py's)
_NAME = re.compile(r"[a-z][a-z0-9]{0,15}")
LIBRARY_IN_IMAGE = "/usr/local/lib/python3.13/site-packages/civ2bot"   # where docker/botbox/Dockerfile puts civ2bot
GAME_PORT = 4993                      # the game's own network game (TCP): the one port a joining player's game dials,
                                      # and it dials no other - so it is published under its own number
LOCALHOST = "127.0.0.1"
#: a match's screen size (start --screen): 4:3, from the game's documented minimum to the largest the bot API's checks
#: have passed at (tools/api_test.py --screen; notes: the resolution experiment)
SCREEN_MIN, SCREEN_MAX = (640, 480), (1920, 1440)
HUMAN_WAIT = 900.0                    # seconds the referee waits in the lobby for the person, before it starts without


class Human(Enum):
    """How the match's seat for a person is played."""
    NATIVE = "native"                 # from the person's own copy of the game, through the host's published game port
    BROWSER = "browser"               # in a game instance of the match that has no bot, through its noVNC


def free_port(port: int) -> bool:
    """Whether nothing listens on the port on this machine's localhost (the published ports are bound there)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((LOCALHOST, port))
        except OSError:
            return False
    return True


@contextmanager
def build_lock(path: Path = BUILD_LOCK, waiting: Callable[[], None] | None = None) -> Iterator[None]:
    """Held while a match's start builds its images, so that matches started side by side build one at a time: the
    first builds what changed (civ2-base after a change to its Dockerfile), the rest find it in the image cache. Each
    start building at once made as many full builds of the same image, which filled the disk. `waiting` is called
    once when another start holds the lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        if not _try_lock(f):
            if waiting is not None:
                waiting()
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _try_lock(f: IO[str]) -> bool:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


class ArenaError(Exception):
    """The match cannot be started as asked (count of bots, a path, the number of civilizations)."""


@dataclass(frozen=True)
class Arena:
    """Where a match lives: its compose project, its containers, its data files and its ports. `name` None is the
    match of old - the names and ports it has always had."""
    name: str | None = None
    port_base: int = DEFAULT_PORT_BASE

    def __post_init__(self) -> None:
        if self.name is not None and not _NAME.fullmatch(self.name):
            raise ArenaError(f"a match's name is a lower-case letter and up to 15 more letters or digits, "
                             f"not {self.name!r}")
        if not 1024 - GRID_VNC_OFFSET <= self.port_base <= 65535 - MAX_SEATS:
            raise ArenaError(f"the port base must be {1024 - GRID_VNC_OFFSET}-{65535 - MAX_SEATS}, not {self.port_base}")

    @property
    def project(self) -> str:
        return PROJECT if self.name is None else f"{PROJECT}-{self.name}"

    @property
    def prefix(self) -> str:
        """What the match's data files begin with."""
        return "" if self.name is None else f"{self.name}-"

    def container(self, service: str) -> str:
        """The container of a service ("game1", "bot2", "referee", "vncgrid")."""
        return f"civ2-{service}" if self.name is None else f"civ2-{self.name}-{service}"

    @property
    def compose_file(self) -> Path:
        return ARENA_DIR / f"{self.prefix}compose.json"

    def data(self, seat: int) -> Path:
        return ARENA_DIR / f"{self.prefix}seat{seat}"

    def supervisor_data(self) -> Path:
        """The supervisor's (tools/arena.py supervise, on the host): the outbox of its log."""
        return ARENA_DIR / f"{self.prefix}supervisor"

    def referee_data(self) -> Path:
        """What the referee keeps across a restart of its container (the peoples the seats play: Rejoiner)."""
        return ARENA_DIR / f"{self.prefix}referee"

    @property
    def suspended_file(self) -> Path:
        """There while the match is suspended (tools/arena.py suspend): the save it goes on from (`Suspension`)."""
        return ARENA_DIR / f"{self.prefix}suspended.json"

    @property
    def log_dir(self) -> Path:
        """The match's folder in the log's store (`logstore.match_dir`): what the scoreboard reads."""
        return LOGS_DIR / (self.name or DEFAULT_MATCH)

    def coverage(self, service: str) -> Path:
        """Where a container's record of what it exercised goes ("seat1", "referee"). Unlike a seat's data it is
        kept from match to match: `tools/coverage.py` reads them all."""
        return COVERAGE_DIR / f"{self.prefix}{service}"

    def novnc_port(self, seat: int) -> int:
        return self.port_base + seat

    @property
    def grid_port(self) -> int:
        return self.port_base

    @property
    def grid_vnc_port(self) -> int:
        return self.port_base + GRID_VNC_OFFSET

    @property
    def status_port(self) -> int:
        """The referee's status of the seats (GET /seats, with the status token), on the host's localhost."""
        return self.port_base + STATUS_OFFSET

    def ports(self, seats: int) -> list[int]:
        """Every port the match publishes on the host's localhost from its port base, for this many game instances
        (the bots' seats, and one more for a person playing in the browser). The game port of a match with a seat
        for a person's own game is not among them: `GAME_PORT`, on the address asked for."""
        return [self.grid_port, self.grid_vnc_port, self.status_port] + [self.novnc_port(i) for i in range(1, seats + 1)]

    def ports_free(self, seats: int = MAX_SEATS) -> bool:
        """Whether nothing listens on any port the match would publish."""
        return all(free_port(p) for p in self.ports(seats))

    @staticmethod
    def of_project(project: str) -> "Arena | None":
        """The arena a compose project belongs to, or None when it is not a match's."""
        if project == PROJECT:
            return Arena()
        if project.startswith(PROJECT + "-") and _NAME.fullmatch(project[len(PROJECT) + 1:]):
            return Arena(project[len(PROJECT) + 1:])
        return None


def choose_arena(running: list[Arena], name: str | None, given: bool) -> Arena:
    """The match a command other than `start` is about: the one named (`given`, `name` None for the one without a
    name); else the only one running, or the one without a name when none runs. With more than one running, the
    command must say which - a restart or a `down` of the wrong match is not undone."""
    if given:
        return Arena(name)
    if len(running) > 1:
        names = ", ".join(a.name or "(no name)" for a in running)
        raise ArenaError(f"{len(running)} matches are running ({names}): say which with --game-name NAME "
                         "(--game-name '' for the one without a name)")
    return running[0] if running else Arena()


@dataclass(frozen=True)
class Seat:
    index: int                        # 1 = the host of a network game
    bot: Path                         # the bot package's directory
    manifest: BotManifest
    arena: Arena = field(default_factory=Arena)
    library: Path | None = None       # a copy of civ2bot of the seat's own (an older bot on its era's library), else the match's

    @property
    def data(self) -> Path:
        return self.arena.data(self.index)


@dataclass(frozen=True)
class MatchSettings:
    turns: int = 500
    world_size: str = "Small"
    difficulty: str = "Prince"
    civs: int | None = None           # civilizations in all; None = the game's choice (at least the number of seats)
    barbarians: str | None = None
    map_size: str | None = None       # a custom world, "32x32"
    land_mass: str | None = None      # the world (Customize World): small, normal, large
    land_form: str | None = None      # archipelago, varied, continents
    climate: str | None = None        # arid, normal, wet
    temperature: str | None = None    # cool, temperate, warm
    age: str | None = None            # young, middle, old
    rules: str | None = None          # custom rules: "bloodlust,flat-world" ...
    starting_year: str | None = None  # with an accelerated start: "3200 B.C."
    save_every: int = 0               # the referee saves the game every N turns (0 = never)
    save: str | None = None           # a save file in the game directory to start from, instead of a new game
    judged: bool = False              # one seat played as a network game: saving and loading the referee's alone
    people: str | None = None         # a saved game: the people each seat takes, in seat order ("Spanish,Zulus")
    human: Human | None = None        # one seat more, for a person: from their own game, or in the browser
    human_wait: float = HUMAN_WAIT    # seconds the referee waits for the person in the lobby before it starts without
    screen: str | None = None         # every game's screen, "1600x1200" (4:3); None = the image's (1280x960)

    def __post_init__(self) -> None:
        if self.human_wait < 0:
            raise ArenaError(f"the wait for the person must be 0 or more seconds, not {self.human_wait}")
        if self.screen is not None:
            match_screen(self.screen)

    @property
    def humans(self) -> int:
        """Seats for people: the referee waits for this many players beside the bots' in the lobby."""
        return 1 if self.human is not None else 0


def match_screen(text: str) -> tuple[int, int]:
    """A match's screen size given as WIDTHxHEIGHT, checked: 4:3 (what the grid lays the games out by) and within
    SCREEN_MIN..SCREEN_MAX. The width and height."""
    found = re.fullmatch(r"(\d+)x(\d+)", text)
    if found is None:
        raise ArenaError(f"a screen size is WIDTHxHEIGHT, not {text!r}")
    width, height = int(found[1]), int(found[2])
    if width * 3 != height * 4:
        raise ArenaError(f"the screen must be 4:3 (the grid lays the games out so), not {text}")
    if not (SCREEN_MIN[0] <= width <= SCREEN_MAX[0]):
        raise ArenaError(f"the screen must be {SCREEN_MIN[0]}x{SCREEN_MIN[1]} to {SCREEN_MAX[0]}x{SCREEN_MAX[1]}, "
                         f"not {text}")
    return width, height


def seats_for_people(spec: dict[str, Any]) -> int:
    """How many seats of a match are people's (`start --human`, `--human-browser`), read from its compose file: the
    referee's `--humans`. Such a match is never started again from a save on its own (tools/arena.py supervise): that
    takes every game down, the person's connection with them, and their seat is theirs alone to take again."""
    command = spec.get("services", {}).get("referee", {}).get("command", [])
    try:
        return int(command[command.index("--humans") + 1])
    except (ValueError, IndexError, TypeError):
        return 0


def human_seat(spec: dict[str, Any]) -> "tuple[Human, float, int | None] | None":
    """The seat for a person in a match's compose file (`start --human`, `--human-browser`): how it is played, how
    long the referee waits for the person in the lobby, and the noVNC port of a browser seat's game on the host
    (None for the person's own game); None when the match has no such seat. What `resume` tells the person again."""
    if not seats_for_people(spec):
        return None
    command = spec["services"]["referee"]["command"]
    try:
        wait = float(command[command.index("--human-wait") + 1])
    except (ValueError, IndexError):
        wait = HUMAN_WAIT
    browser = spec["services"].get("human")
    if browser is None:
        return Human.NATIVE, wait, None
    port = next((int(p.split(":")[1]) for p in browser.get("ports", []) if p.endswith(":6080")), None)
    return Human.BROWSER, wait, port


def joining(human: Human, wait: float, novnc_port: int | None) -> str:
    """What the person is told to do to take their seat, when the referee hosts the match (a start or a resume)."""
    if human is Human.NATIVE:
        return (f"your seat: when the referee says it is waiting for you (about a minute from now), in your own "
                f"Civilization II MGE choose Multiplayer Game, Internet Game, Join a Multiplayer Game, give a net name, "
                f"and the address {LOCALHOST}. It waits {wait:.0f} s (docs/guides/play-against-the-bots.md)")
    return (f"your seat: http://localhost:{novnc_port}/vnc.html - when the referee says it is waiting for you (about a "
            "minute from now), choose Multiplayer Game, Network Game, TCP/IP, Join a Multiplayer Game, give a net name "
            f"and pick the game. It waits {wait:.0f} s (docs/guides/play-against-the-bots.md)")


_SAVE_TURN = re.compile(r"auto-t(\d+)")


def save_turn(name: str) -> int | None:
    """The turn of a referee's save by its name (NAME-auto-tNNN.net, NAME-auto-tNNN-2.net), None for another file."""
    found = _SAVE_TURN.search(name)
    return int(found[1]) if found else None


def newest_save(saves: "list[tuple[str, float]]") -> str | None:
    """Of a match's saves (name, modification time), the one a resume goes on from: the latest turn, and of one
    turn the file kept last - a save asked for at once (`suspend`) is kept after the turn's own and is the later
    state of it."""
    turned = [(t, mtime, name) for name, mtime in saves if (t := save_turn(name)) is not None]
    return max(turned)[2] if turned else None


@dataclass(frozen=True)
class Suspension:
    """A match taken down to be gone on with later (tools/arena.py suspend): the save it goes on from, its turn, when.
    Kept as `Arena.suspended_file` until the match is resumed or taken down."""
    save: str
    turn: int
    at: float

    def to_json(self) -> str:
        return json.dumps({"save": self.save, "turn": self.turn, "at": self.at}) + "\n"

    @staticmethod
    def read(path: Path) -> "Suspension | None":
        """The suspension kept at `path`; None when there is none (or it cannot be read: the match is not resumable
        from what it says, and is treated as not suspended)."""
        try:
            d = json.loads(path.read_text())
            return Suspension(str(d["save"]), int(d["turn"]), float(d["at"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None


_API_VERSION = re.compile(r'^API_VERSION = "([^"]+)"', re.M)


def library_api(library: Path) -> str:
    """The bot API a copy of civ2bot runs (its botkit's API_VERSION), read as text: its code is not imported here."""
    try:
        found = _API_VERSION.search((library / "botkit.py").read_text(encoding="utf-8"))
    except OSError:
        found = None
    if not (library / "__init__.py").is_file() or found is None:
        raise ArenaError(f"{library} is not a copy of civ2bot")
    return found[1]


def seats(bots: list[Path], arena: Arena | None = None, libraries: dict[int, Path] | None = None) -> list[Seat]:
    """Checks the bot packages given and gives them seats in the order given; `libraries` gives a seat a copy of
    civ2bot of its own (seat → the copy's directory), whose bot API its package is checked against."""
    if not 1 <= len(bots) <= MAX_SEATS:
        raise ArenaError(f"give 1-{MAX_SEATS} bots (one per seat), not {len(bots)}")
    libraries = libraries or {}
    if any(not 1 <= n <= len(bots) for n in libraries):
        raise ArenaError(f"a seat's library is given for a seat beyond the {len(bots)} there are")
    out = []
    for i, given in enumerate(bots, 1):
        bot = given.expanduser().resolve()
        if not bot.is_dir():
            raise ArenaError(f"seat {i}: {given} is not a directory")
        library = libraries[i].expanduser().resolve() if i in libraries else None
        try:
            api = library_api(library) if library is not None else None
            manifest = read_manifest(bot, api) if api is not None else read_manifest(bot)
            out.append(Seat(i, bot, manifest, arena or Arena(), library))
        except BotError as e:
            raise ArenaError(f"seat {i}: {e}") from None
        except ArenaError as e:
            raise ArenaError(f"seat {i}: {e}") from None
    return out


def civilizations(count: int, civs: int | None) -> int | None:
    """The number of civilizations to ask the game for: every seat needs one, and the setup offers 3-7."""
    if civs is None:
        return count if count > MIN_CIVS else None
    if not max(count, MIN_CIVS) <= civs <= MAX_SEATS:
        raise ArenaError(f"--civs must be {max(count, MIN_CIVS)}-{MAX_SEATS} with {count} seats, not {civs}")
    return civs


def prepare_data(match: list[Seat]) -> None:
    """Empties the seats' data directories: a new match starts without the previous one's memory. The directories are
    writable for everyone, since the bot's user in the container is not the host's user. Only the match's own go: another
    match's (another name) are left alone."""
    arena = match[0].arena if match else Arena()
    for old in [*ARENA_DIR.glob(f"{arena.prefix}seat*"), arena.referee_data(), arena.supervisor_data()]:
        if not old.exists():
            continue
        try:
            shutil.rmtree(old)
        except OSError as e:
            raise ArenaError(f"cannot empty {old} ({e}); remove it by hand (rootless Podman: podman unshare rm -rf {old})")
    for seat in match:
        seat.data.mkdir(parents=True)
        seat.data.chmod(0o777)
    arena.referee_data().mkdir(parents=True)
    arena.referee_data().chmod(0o777)
    for service in [f"seat{seat.index}" for seat in match] + ["referee"]:
        path = arena.coverage(service)
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o777)


#: the referee's own token: it may save and load where a bot may not (the checkpoints are the referee's)
REFEREE_TOKEN = "CIV2_REFEREE"
#: what the supervisor shows the referee to learn the seats' state (never given to a bot: they share a network with it)
STATUS_TOKEN = "CIV2_STATUS"


def token_names(count: int = MAX_SEATS) -> list[str]:
    return [f"CIV2_TOKEN_{i}" for i in range(1, count + 1)] + [REFEREE_TOKEN, STATUS_TOKEN]


def _token(i: int) -> str:
    return "${CIV2_TOKEN_%d:?run tools/arena.py, or set CIV2_TOKEN_%d in docker/.env}" % (i, i)


def _referee_token() -> str:
    return "${%s:?run tools/arena.py, or set %s in docker/.env}" % (REFEREE_TOKEN, REFEREE_TOKEN)


#: the settings of whoever starts the match a seat's bot never gets: the tokens and paths the arena gives it
PRIVATE_SETTINGS = frozenset({"CIV2BOT_TOKEN", "CIV2BOT_DATA", "CIV2BOT_COVERAGE", "CIV2BOT_LIBRARY", "CIV2BOT_REFEREE",
                              "CIV2BOT_TOKENS", "CIV2BOT_STATUS_TOKEN", "CIV2BOT_PORT"})
SEAT_SETTING = re.compile(r"CIV2BOT_SEAT(\d+)_(\w+)")


def seat_environment(environ: Mapping[str, str], seat: int) -> dict[str, str]:
    """The CIV2BOT_* settings seat `seat`'s bot gets of whoever starts the match: those for every seat, and those
    for this seat alone - CIV2BOT_SEAT<seat>_X given as CIV2BOT_X, over the one for every seat (a bulk match's
    persona: CIV2BOT_SEAT3_PERSONA). Another seat's own settings it never sees: what one bot is told of itself
    stays its own."""
    out = {k: v for k, v in environ.items()
           if k.startswith("CIV2BOT_") and k not in PRIVATE_SETTINGS and not SEAT_SETTING.fullmatch(k)}
    for k, v in environ.items():
        if (m := SEAT_SETTING.fullmatch(k)) is not None and int(m.group(1)) == seat \
                and f"CIV2BOT_{m.group(2)}" not in PRIVATE_SETTINGS:
            out[f"CIV2BOT_{m.group(2)}"] = v
    return out


def compose_spec(match: list[Seat], settings: MatchSettings, mount_opts: str = "",
                 scoreboard: bool = True) -> dict[str, Any]:
    """The compose file for a match (JSON is valid YAML: `podman compose` and `docker compose` read it alike).

    `mount_opts` is appended to every bind mount's options (`,z` relabels for SELinux; see dev.host.compose_env).
    `scoreboard`: the spectators' scoreboard as the grid's last tile (its log folder, `Arena.log_dir`, must exist
    before the match is brought up)."""
    n = len(match)
    arena = match[0].arena if match else Arena()
    if n + settings.humans > MAX_SEATS:
        raise ArenaError(f"{n} bots and a seat for a person are {n + settings.humans} seats: the game has {MAX_SEATS}")
    if settings.humans and settings.judged:
        raise ArenaError("--judged is a match of one bot alone in its network game: not with a seat for a person")
    civs = civilizations(n + settings.humans, settings.civs)
    # CIV2BOT_LIBRARY: a copy of the library to run instead of the working tree (tools/bulk.py deploy), so that work
    # on python/ reaches a long campaign only when it is deployed - not half-edited, to a bot revived meanwhile
    source = os.environ.get("CIV2BOT_LIBRARY") or str(ROOT / "python/civ2bot/civ2bot")
    library = f"{source}:{LIBRARY_IN_IMAGE}:ro{mount_opts}"
    # every game of the match at the screen asked for (the entrypoint sets Xvfb and the Wine desktop from it); none
    # asked for, nothing is set and the image's own (SCREEN) holds
    screen = {} if settings.screen in (None, SCREEN) else {"SCREEN_GEOMETRY": f"{settings.screen}x24"}
    game = {
        "image": "civ2-base",
        "build": str(ROOT / "docker/civ2-base"),
        "volumes": [f"{ROOT / 'resources/civ2mpg'}:/opt/civ2-src:ro{mount_opts}",
                    # wsock32.dll is the socket buffer fix XDaemon requires; without it the connection hangs in the handshake
                    f"{ROOT / 'native/out'}:/opt/civ2-overlay:ro{mount_opts}",
                    f"{ROOT / 'config'}:/opt/civ2-config:ro{mount_opts}"],      # the instance's settings (civ2bot.cfg)
        "cpus": 1.5,                   # in case the CPU fix in the DLL is missing (then every instance takes a whole core)
        "cap_drop": ["ALL"],
        "cap_add": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL"],   # the entrypoint copies and switches user
        "security_opt": ["no-new-privileges:true"],
        "pids_limit": 512,
        "mem_limit": "2g",
    }
    sandbox = {                        # UNTRUSTED code runs here (and the referee, which is ours)
        "image": "civ2-botbox",
        "build": {"context": str(ROOT), "dockerfile": "docker/botbox/Dockerfile"},
        "read_only": True,
        "tmpfs": ["/tmp:size=16m,noexec,nosuid,nodev"],
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "user": "10001:10001",
        "pids_limit": 64,
        "mem_limit": "256m",
        "cpus": 0.5,
        "restart": "no",
    }
    services: dict[str, Any] = {}
    networks: dict[str, Any] = {"view": {}, "status": {}}    # only to publish ports on the host's localhost
    browser = settings.human is Human.BROWSER
    lan = n > 1 or browser
    if lan:
        networks["lan"] = {"internal": True}     # the game instances among themselves (the game's own network game)
    for seat in match:
        i = seat.index
        networks[f"bot{i}"] = {"internal": True}  # seat i: its game instance, its bot and the referee; no way out
        services[f"game{i}"] = {
            **game,
            "container_name": arena.container(f"game{i}"),
            "hostname": arena.container(f"game{i}"),
            # Two tokens: the seat's bot, and the referee - who alone may save and load once the game is on the network;
            # and the CIV2BOT_CFG_* overrides of civ2bot.cfg of whoever starts the match (trying a setting in one match)
            "environment": {**{k: v for k, v in os.environ.items() if k.startswith("CIV2BOT_CFG_")}, **screen,
                            "CIV2BOT_PORT": "4950", "CIV2BOT_TOKEN": _token(i), "CIV2BOT_REFEREE": _referee_token()},
            "networks": (["lan"] if lan else []) + [f"bot{i}", "view"],
            "ports": [f"127.0.0.1:{arena.novnc_port(i)}:6080"],
        }
        if i == 1 and settings.human is Human.NATIVE:
            # The person's own game dials the host's game port, published like the noVNC ports (through `view`) on the
            # host machine's localhost - or on the address asked for. `lan` stays internal, and nothing else of the
            # match is opened: a bot is on its `bot<i>` network alone, which has no way to the host machine.
            services["game1"]["ports"].append(f"{LOCALHOST}:{GAME_PORT}:{GAME_PORT}")
        services[f"bot{i}"] = {
            **sandbox,
            "container_name": arena.container(f"bot{i}"),
            "command": ["--bot", "/bot", "--host", f"game{i}", "--turns", str(settings.turns)],
            # ... and the CIV2BOT_* settings of whoever starts the match (CIV2BOT_PROGRESS_STUCK, CIV2BOT_PROFILE,
            # CIV2BOT_HOLD_END: for trying things in a test match), never its tokens or paths; a setting for one seat
            # alone (CIV2BOT_SEAT<i>_X, seat_environment) reaches that seat as CIV2BOT_X and no other seat
            "environment": {**seat_environment(os.environ, i),
                            "CIV2BOT_TOKEN": _token(i), "CIV2BOT_DATA": "/data", "CIV2BOT_COVERAGE": "/coverage"},
            "volumes": [f"{seat.bot}:/bot:ro{mount_opts}", f"{seat.data}:/data:rw{mount_opts}",
                        library if seat.library is None else f"{seat.library}:{LIBRARY_IN_IMAGE}:ro{mount_opts}",
                        f"{arena.coverage(f'seat{i}')}:/coverage:rw{mount_opts}"],
            "networks": [f"bot{i}"],
            "depends_on": [f"game{i}"],
        }
    if browser:
        # A game instance with no bot and on no bot's network: the referee does not reach it, nothing drives it but
        # the person at its noVNC, who joins the host's game from its menus as any player on the game's network would.
        # Its bot server listens all the same (the DLL's); the token keeps it shut to what shares `lan` and `view`.
        services["human"] = {
            **game,
            "container_name": arena.container("human"),
            "hostname": arena.container("human"),
            "environment": {**{k: v for k, v in os.environ.items() if k.startswith("CIV2BOT_CFG_")}, **screen,
                            "CIV2BOT_PORT": "4950", "CIV2BOT_TOKEN": _referee_token()},
            "networks": ["lan", "view"],
            "ports": [f"127.0.0.1:{arena.novnc_port(n + 1)}:6080"],
        }
    command = [arg for seat in match for arg in ("--game", f"game{seat.index}:4950")]
    command += ["--world-size", settings.world_size, "--difficulty", settings.difficulty, "--watch"]
    if civs is not None:
        command += ["--competition", str(civs)]
    if settings.barbarians:
        command += ["--barbarians", settings.barbarians]
    for flag, value in (("--map-size", settings.map_size), ("--land-mass", settings.land_mass),
                        ("--land-form", settings.land_form), ("--climate", settings.climate),
                        ("--temperature", settings.temperature), ("--age", settings.age),
                        ("--rules", settings.rules), ("--starting-year", settings.starting_year)):
        if value:
            command += [flag, value]
    if settings.save_every:
        command += ["--save-every", str(settings.save_every)]
    if settings.save:
        command += ["--save", settings.save]
    if settings.judged and n == 1:
        command += ["--judged"]
    if settings.people:
        command += ["--people", settings.people]
    if settings.humans:
        command += ["--humans", str(settings.humans), "--human-wait", f"{settings.human_wait:g}"]
    services["referee"] = {
        **sandbox,
        "container_name": arena.container("referee"),
        "entrypoint": ["python", "-m", "civ2bot.referee"],
        "command": command,
        "environment": {"CIV2BOT_TOKENS": ",".join(_token(seat.index) for seat in match),
                        "CIV2BOT_REFEREE": _referee_token(), "CIV2BOT_COVERAGE": "/coverage", "CIV2BOT_DATA": "/data",
                        "CIV2BOT_STATUS_TOKEN": "${%s:-}" % STATUS_TOKEN},
        "volumes": [library, f"{arena.coverage('referee')}:/coverage:rw{mount_opts}",
                    f"{arena.referee_data()}:/data:rw{mount_opts}"],
        # "status" only to publish the seats' state on the host's localhost (as "view" the pictures)
        "networks": [f"bot{seat.index}" for seat in match] + ["status"],
        "ports": [f"127.0.0.1:{arena.status_port}:8080"],
        "depends_on": [f"game{seat.index}" for seat in match],
    }
    hardened = {"read_only": True, "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"],
                "user": "65534:65534"}
    grid_sources = [arg for seat in match for arg in ("--source", f"game{seat.index}=game{seat.index}:5900")]
    if browser:
        grid_sources += ["--source", "human=human:5900"]
    if scoreboard:
        # what the bots are telling us, from the match's kept log (read-only); on a network with vncgrid alone and
        # no way out: it reaches no game, no bot and no referee, and nothing reaches it but the grid
        networks["scoreboard"] = {"internal": True}
        services["scoreboard"] = {
            **hardened,
            "image": "civ2-scoreboard",
            "build": {"context": str(ROOT), "dockerfile": "docker/scoreboard/Dockerfile"},
            "container_name": arena.container("scoreboard"),
            "pids_limit": 32,
            "mem_limit": "128m",
            "cpus": 0.25,
            "command": ["--match", arena.name or "arena", "--seats", str(n)],
            "environment": {"CIV2BOT_LOG_LEVEL": "INFO"},
            "volumes": [f"{arena.log_dir}:/logs:ro{mount_opts}"],
            "networks": ["scoreboard"],
        }
        grid_sources += ["--source", "scoreboard=scoreboard:5900,fit"]     # drawn at its tile's size
    services["vncgrid"] = {            # every seat in one picture; watches the VNC servers and cannot send them input
        "image": "civ2-vncgrid",
        "build": str(ROOT / "vncgrid"),
        "container_name": arena.container("vncgrid"),
        **hardened,
        "pids_limit": 64,
        "mem_limit": "256m",
        "cpus": 1.0,
        "command": grid_sources,
        "networks": ["view"] + (["scoreboard"] if scoreboard else []),
        "ports": [f"127.0.0.1:{arena.grid_port}:6080", f"127.0.0.1:{arena.grid_vnc_port}:5900"],
        "depends_on": [f"game{seat.index}" for seat in match] + (["human"] if browser else [])
        + (["scoreboard"] if scoreboard else []),
    }
    return {"name": arena.project, "services": services, "networks": networks}


def out_of_step(seat: "tuple[int, int, int] | None", host: "tuple[int, int, int] | None",
                simultaneous: bool = False) -> bool:
    """Whether a client's game stands out of step with the host's, each given as (turn, whose move it shows, its own
    people): a turn behind, or showing its own move where the host shows another's (the host gone on to the AI's
    moves while the client still waits for its player's orders - and drops every one of them). None: not in a game.
    In a `simultaneous` game every seat's game shows its own move for as long as the humans move, so only the turn
    is compared."""
    if seat is None or host is None:
        return False
    turn, moving, own = seat
    if simultaneous:
        return turn < host[0]
    return turn < host[0] or (turn == host[0] and moving == own and host[1] != own)


# --- what supervise sees, and what it does about it -------------------------------------------------------------------
# A match must never stop. `tools/arena.py supervise` looks at every seat every couple of minutes (`SeatView`), and
# `Watch.judge` says what is wrong and what cures it (`Verdict`): the rules are data (`RULES`), each with how long its
# sign must hold before the cure. The tools do the looking and the curing; this decides, so that it can be tested.

OUT_OF_STEP = 180.0              # seconds a client may stand out of step with the host (a turn's change itself)
FAR_BEHIND = 2                   # turns behind the host past any turn's change: revived at the first look
BEHIND_AND_DEAF = 180_000        # ms a client showing another move than the host may hear nothing before it counts
                                 # as stuck (b003 seat 3: civilization 5's move where the host showed 6's, 25 min)
OTHERS_HEARING = 60_000          # ms: another client that heard the game this recently shows the game is talking
WAITED_ON = 1200.0               # seconds the host may show a seat's move while that seat's game rests untouched
WAITED_ON_SHOWN = 180.0          # ... and seconds the host must have shown that move: a seat with no city and one unit
                                 # asleep does no work in its game for twenty minutes at a time, so its rest alone said
                                 # nothing - b010 s5 was revived three times seconds into a move its bot ended at once
HOST_ON_ONE_SEAT = 1800.0        # seconds the host may show one seat's move at all, whatever that seat does
STILL_WAITED_ON = 1800.0         # ... and seconds after that seat's revive before the match goes again from a save
OWN_MOVE_MAX = 2400.0            # seconds a seat may stand in its own move of one turn, by its game, before it is held
                                 # stuck: the longest own moves measured were 6-13 minutes (b102's three seats late in
                                 # the game); b109's host held a Pikemen it would not let go for 23 minutes, its bot
                                 # busy all the while, and no rule saw it
OWN_MOVES_FILE = "own_moves.json"   # in the supervisor's directory: its own-move clocks, kept across its restarts
BOT_LEFT_TIMES = 3               # times a seat's bot may leave in its own move of one turn before the game is held stuck:
                                 # b711's host t380 held a Mech. Inf. that took no order (Moves 3 after Sleep, End
                                 # Player Turn unheard - the host's game outside its turn loop), its bot left at the end
                                 # of its STUCK ladder and was started 17 times in 33 minutes before the stall rule
HEARTBEAT_QUIET = 300.0          # seconds a bot's heartbeat may stand still in its own move before it is restarted
DEAF_UNREAD = 60.0               # seconds a game may leave bytes from the network unread before it counts as deaf

UNIT_SIZE, PREV_IN_STACK, NEXT_IN_STACK, UNIT_ID = 0x20, 0x16, 0x18, 0x1A   # layout.UNIT, repeated: no game here


@dataclass(frozen=True)
class ChainCycle:
    """A cycle in the units' stack chain: following `chain` ("prev_in_stack" or "next_in_stack") from any of
    `indices` comes back to it. The game walks a unit's chain to its end (the first of a tile's stack is the one
    whose prev is -1 or itself) and a cycle of two or more holds it forever - the deaf client's first `THREADS`
    (b047's second seat) stood in that walk."""
    chain: str
    indices: tuple[int, ...]


@dataclass(frozen=True)
class ChainExit:
    """A stack chain field pointing out of the units table: `chain` of the unit at `index` is `to`, beyond the last
    slot. The game's walk reads on past the table there, into whatever memory follows - a cycle in that is one no
    scan of the table finds (b052's second seat: the walk stood still in three samples, the table had no cycle)."""
    chain: str
    index: int
    to: int


def stack_exits(units: bytes) -> tuple[ChainExit, ...]:
    """The stack chain fields of every slot (free or not) that point beyond the table."""
    count = len(units) // UNIT_SIZE
    found: list[ChainExit] = []
    for chain, at in (("prev_in_stack", PREV_IN_STACK), ("next_in_stack", NEXT_IN_STACK)):
        for i in range(count):
            to = int.from_bytes(units[i * UNIT_SIZE + at:i * UNIT_SIZE + at + 2], "little", signed=True)
            if to >= count:
                found.append(ChainExit(chain, i, to))
    return tuple(found)


def stack_cycles(units: bytes, free_slots: bool = False) -> tuple[ChainCycle, ...]:
    """The cycles in the units table's stack chains (`units`: the table as read from the game, 32 bytes a unit),
    each reported once, by the lowest index in it; a chain ending in a unit pointing at itself or at -1 is sound.
    Walked from the units in use, or with `free_slots` from every slot: the game's walk does not ask whether the
    unit it starts from is alive, and a freed slot keeps its old chain fields."""
    count = len(units) // UNIT_SIZE
    found: list[ChainCycle] = []
    for chain, at in (("prev_in_stack", PREV_IN_STACK), ("next_in_stack", NEXT_IN_STACK)):
        seen_in_cycle: set[int] = set()
        for start in range(count):
            if not free_slots and \
                    int.from_bytes(units[start * UNIT_SIZE + UNIT_ID:start * UNIT_SIZE + UNIT_ID + 4], "little") == 0:
                continue                                   # a free slot
            path: dict[int, int] = {}
            i = start
            while 0 <= i < count and i not in path:
                path[i] = len(path)
                nxt = int.from_bytes(units[i * UNIT_SIZE + at:i * UNIT_SIZE + at + 2], "little", signed=True)
                if nxt == i:
                    i = -1                                 # the chain's sound end: a unit pointing at itself
                    break
                i = nxt
            if 0 <= i < count and i in path and i not in seen_in_cycle:
                cycle = tuple(sorted(k for k, order in path.items() if order >= path[i]))
                seen_in_cycle.update(cycle)
                found.append(ChainCycle(chain, cycle))
    return tuple(found)
ACT_AGAIN = 300.0                # seconds before the same cure is given the same seat again, where its sign lingers


@dataclass(frozen=True)
class SeatView:
    """One seat as supervise sees it at one look: how its game is (`state`: "" for one that runs, "crashed" for no
    game process or Wine's debugger standing, "starting" for a container still copying the game in, "?" for one
    that did not answer), where it stands (`where`: the turn, whose move it shows, its own people - None outside a
    game), how long its game has rested (0: working) and heard nothing, its bot, and the referee's word on it."""
    seat: int
    state: str
    where: tuple[int, int, int] | None
    idle_ms: int = -1
    quiet_ms: int = -1
    unread: int = -1                         # bytes from the network its game has not read (-1: a bot server that does not say)
    bot_running: bool = False
    heartbeat_age: float | None = None       # seconds since its bot wrote heartbeat.json
    bot_done_at: int | None = None           # the turn its bot finished its game at (heartbeat.json "done"), if it did
    plays_until: int = 10 ** 9               # the turn its bot plays until (run.json)
    rejoin: str = ""                         # referee.Rejoin.value, where the referee says
    census_ask: tuple[float, str, str] | None = None   # its bot's census asks (when, "screenshot" | "last resort",
                                             # the census in words): a window it cannot name (heartbeat.json)
    simultaneous: bool = False               # its bot read in the game's profile that the humans move at once
                                             # (heartbeat.json)


class SupervisorTopic(Enum):
    """What the supervisor's records are about (stream SUPERVISOR; tools/arena.py supervise)."""
    MATCH = "match"              # the match gone or over: the supervisor leaves
    HOST = "host"                # the host's trouble, reported where it is not cured
    REVIVE = "revive"            # a seat's game started again (fields seat, rule, detail, evidence)
    RESUME = "resume"            # the match again from the referee's latest save
    BOT = "bot"                  # a seat's bot started again
    SAVES = "saves"              # the referee's saves kept in saves/
    CENSUS = "census"            # a picture of a seat's screen its bot's census asked for (a window it cannot name)


class Cure(Enum):
    REVIVE = "revive"                        # the seat's game again, its bot after it - the host: the match again from the save
    RESTART_BOT = "restart the bot"
    START_BOT = "start the bot"
    RESUME = "the match again from the latest save"


@dataclass(frozen=True)
class Verdict:
    seat: int
    rule: str
    cure: Cure
    detail: str = ""


@dataclass
class Look:
    """One look at the match: every seat, the time, and what the referee says of the match."""
    views: dict[int, SeatView]
    now: float
    hung_ms: int                                       # a game working this long with nothing heard is hung
    stall: tuple[int, float, float] | None = None      # the referee's: (turn standing, since when reported, its limit)
    a_bot_playing: bool = False                        # a bot in its own move, getting somewhere by its heartbeat
    watch: "Watch | None" = None

    @property
    def simultaneous(self) -> bool:
        """Whether the match's humans move at once: a seat's bot has read so in the game's profile, at this look or
        an earlier one (`Watch.simultaneous`) - every game then shows its own seat's move while the humans move."""
        return any(v.simultaneous for v in self.views.values()) or (self.watch is not None and self.watch.simultaneous)

    @property
    def host(self) -> SeatView | None:
        return self.views.get(1)

    def hearing(self, seat: int) -> list[int]:
        """How long the other clients in a game have heard nothing (ms)."""
        return [v.quiet_ms for k, v in self.views.items() if k > 1 and k != seat and v.where is not None
                and v.quiet_ms >= 0]


Sign = Callable[[SeatView, Look], "str | None"]


@dataclass(frozen=True)
class Rule:
    name: str
    cure: Cure
    sign: Sign                               # what is wrong, in a few words - or None
    patience: float = 0.0                    # seconds the sign must hold before the cure
    guests_only: bool = False                # not for seat 1, the host
    again: float = 0.0                       # seconds before the same seat gets this cure again (a sign that lingers)


def _gone(v: SeatView, look: Look) -> str | None:
    return "no game process, or Wine's debugger standing" if v.state == "crashed" else None


def _hung(v: SeatView, look: Look) -> str | None:
    # a network game never looks at rest, and a bot's own turn has taken twelve minutes: the limit is long. A host
    # hears nothing from the network for as long as its only guest's people are gone (b064: the Babylonians
    # destroyed, the host played on for 85 minutes with its turns advancing and was taken for hung), so the sign
    # needs the referee's word that the turn stands, or a bot that has gone quiet, besides
    if v.state == "" and v.idle_ms == 0 and v.quiet_ms > look.hung_ms \
            and (look.stall is not None or v.heartbeat_age is None or v.heartbeat_age > HEARTBEAT_QUIET):
        return f"working on end, nothing heard for {v.quiet_ms // 1000} s"
    return None


def _deaf(v: SeatView, look: Look) -> str | None:
    """The game has bytes from the network it has not read: it has stopped reading its socket, whatever move it shows
    and however busy it looks (b046 seat 2: 91 kB unread, the host's send blocked on its full window for 195 s). A
    game reading normally drains its socket within milliseconds, so this is the sharp sign the quiet rules below
    approximate."""
    if v.where is not None and v.unread > 0:
        return f"{v.unread} bytes from the network unread - shows {v.where}, quiet {v.quiet_ms // 1000} s, idle {v.idle_ms} ms"
    return None


def _out_of_step(v: SeatView, look: Look) -> str | None:
    """A client that takes no command at all while the host waits on it: a turn behind the host, or showing its own
    move where the host shows another's; one that shows another move than the host and hears nothing (a message lost
    on the way - a lagging client keeps hearing the AI's moves); one working and hearing nothing while the other
    clients hear the game go on (b007 seat 2: cut off, whatever move it shows). In a simultaneous game (`Look.
    simultaneous`) every game shows its own seat's move: only the turn and the hearing say anything there."""
    host = look.host.where if look.host else None
    if v.where is None:
        return None
    hearing = look.hearing(v.seat)
    why = None
    together = look.simultaneous
    if out_of_step(v.where, host, together):
        why = "out of step"
    elif host is not None and v.where[0] == host[0] and v.where[1] != host[1] and not together \
            and v.quiet_ms > BEHIND_AND_DEAF:
        why = "deaf behind"
    elif v.quiet_ms > BEHIND_AND_DEAF and v.idle_ms == 0 and hearing and min(hearing) < OTHERS_HEARING:
        why = "deaf alone"
    if why is None:
        return None
    return (f"{why} - shows {v.where}, host {host}, quiet {v.quiet_ms // 1000} s, idle {v.idle_ms} ms, "
            f"others quiet {sorted(h // 1000 for h in hearing)} s")


def _far_behind(v: SeatView, look: Look) -> str | None:
    """A client FAR_BEHIND turns or more behind the host: no turn's change explains it, so it waits no patience. b763
    s2 rejoined at t492 out of step while the host went on; the deploy started the supervisor again, its patience with
    it, and the seat was revived at t501 - its capital fallen meanwhile and the empire split by civil war."""
    host = look.host.where if look.host else None
    if v.where is None or host is None or v.where[0] > host[0] - FAR_BEHIND or not v.bot_running \
            or _finished(v, look):
        return None
    return f"{host[0] - v.where[0]} turns behind - shows {v.where}, host {host}"


def _waited_on(v: SeatView, look: Look) -> str | None:
    """The host shows this seat's move while the seat's game rests untouched for WAITED_ON (its end of turn never
    reached the host, or its bot stands still: b005, both sides waited on each other for two hours), or has shown it
    for HOST_ON_ONE_SEAT however busy the seat looks (a seat whose end of turn does not reach the host presses End
    Turn again and again, and never rests). Either sign must hold WAITED_ON_SHOWN (the rule's patience)."""
    watch = look.watch
    host = look.host.where if look.host else None
    if watch is None or host is None or v.where is None or host[1] != v.where[2] or v.seat in watch.revived_waited_on:
        return None
    since = watch.on_it_since.get(v.seat, (look.now, host[0]))[0]
    if v.idle_ms > WAITED_ON * 1000:
        return f"the host has shown its move while its game rested {v.idle_ms // 1000} s"
    if look.now - since > HOST_ON_ONE_SEAT:
        return f"the host has shown its move for {look.now - since:.0f} s"
    return None


CENSUS_ASK_FRESH = 180.0          # seconds a census's last-resort ask stands for the stall it was made in


def _census_last_resort(v: SeatView, look: Look) -> str | None:
    # its bot's census has found a window it cannot name, read it again and had its picture taken, and the screen
    # has stood so for census.LAST_RESORT_SECONDS: the API never guesses at a window, so the game goes again from
    # its save (seat 1) or is revived (a guest) - long before "own move too long" (b1204 s1 t378 stood 40 minutes)
    ask = v.census_ask
    if ask is not None and ask[1] == "last resort" and look.now - ask[0] < CENSUS_ASK_FRESH \
            and v.where is not None and v.where[1] == v.where[2]:
        return f"its census cannot name a window ({ask[2]})"
    return None


def _heartbeat_still(v: SeatView, look: Look) -> str | None:
    # its loop is frozen past what its own watchdog could break (heartbeat.py)
    if v.state == "" and v.where is not None and v.where[1] == v.where[2] and v.bot_running \
            and v.heartbeat_age is not None and v.heartbeat_age > HEARTBEAT_QUIET:
        return f"its bot has given no heartbeat for {v.heartbeat_age:.0f} s in its own move"
    return None


END_TURN_PAST = 1                 # turns the game's clock may stand past a bot's last at the game's end (_finished)


def _finished(v: SeatView, look: Look) -> bool:
    """Whether the seat's bot finished its game (its heartbeat says "done" at a turn) and the game has not gone on
    since: the game's end - a spaceship's arrival, the last turn - where a bot started again finds nothing to play
    (b041: three bots started anew into a game over, the referee joining them again for good). A people destroyed
    and the game going on without it is not that: its bot is started again, for its people may be reborn (b047).
    The game's clock may stand END_TURN_PAST the bot's last turn: the last turn's end moves it on before the game
    ends (b007: "done" at t570, every seat's clock at 571, five bots started again into a game over)."""
    if v.bot_done_at is None or v.bot_done_at <= 1:   # "done" at the first turn: a world retired for another, not an end
        return False
    if v.where is not None:
        return v.where[0] <= v.bot_done_at + END_TURN_PAST
    host = look.host
    return host is None or host.where is None or host.where[0] <= v.bot_done_at + END_TURN_PAST


def match_finished(look: Look) -> bool:
    """Whether every seat's bot finished its game (its heartbeat says "done") and none runs: the game's end, which
    the referee closes - not a stall to play again from a save (b041: the game over by a spaceship's arrival was
    taken for a standing turn and played again from its latest save, to end the same way, for good)."""
    return bool(look.views) and all(v.bot_done_at is not None and not v.bot_running for v in look.views.values())


def _bot_left(v: SeatView, look: Look) -> str | None:
    # its turns would stand for ever (a bot that gave up on a world the referee then made anew, b012); one whose
    # people is gone stands in the main menu (where None), and one that has played to its last turn is left alone
    if v.state == "" and v.where is not None and not v.bot_running and v.where[0] < v.plays_until \
            and not _finished(v, look):
        return f"its bot has left while its game goes on (turn {v.where[0]})"
    return None


def _no_bot(v: SeatView, look: Look) -> str | None:
    # the referee joins a lost seat again only while it has a bot; one whose bot left there stood six hours (b015)
    if v.rejoin == "no bot" and not v.bot_running and not _finished(v, look):
        return "the referee says it has no bot, its people under the AI"
    return None


def _blind(v: SeatView, look: Look) -> str | None:
    # a fresh game process sees the host's game where the old one did not (b034 seat 3)
    return "its game finds no game to join (the referee's word)" if v.rejoin == "blind" else None


#: in order: the first whose sign holds long enough gives the seat's verdict
RULES: tuple[Rule, ...] = (
    Rule("gone", Cure.REVIVE, _gone),
    Rule("hung", Cure.REVIVE, _hung),
    Rule("deaf", Cure.REVIVE, _deaf, patience=DEAF_UNREAD, guests_only=True),
    Rule("far behind", Cure.REVIVE, _far_behind, guests_only=True, again=ACT_AGAIN),
    Rule("out of step", Cure.REVIVE, _out_of_step, patience=OUT_OF_STEP, guests_only=True),
    Rule("waited on", Cure.REVIVE, _waited_on, patience=WAITED_ON_SHOWN, guests_only=True),
    Rule("blind", Cure.REVIVE, _blind, guests_only=True, again=ACT_AGAIN),
    Rule("census unknown", Cure.REVIVE, _census_last_resort, again=CENSUS_ASK_FRESH),
    Rule("heartbeat still", Cure.RESTART_BOT, _heartbeat_still),
    Rule("bot left", Cure.START_BOT, _bot_left),
    Rule("no bot", Cure.START_BOT, _no_bot),
)


@dataclass
class Watch:
    """What supervise keeps between looks: since when each sign holds, when each cure was last given, since when the
    host shows each seat's move, and the seats revived for being waited on (the host must let them go)."""
    suspect_since: dict[tuple[int, str], float] = field(default_factory=dict)
    acted_at: dict[tuple[int, str], float] = field(default_factory=dict)
    on_it_since: dict[int, tuple[float, int]] = field(default_factory=dict)        # seat → (since, the host's turn)
    revived_waited_on: dict[int, tuple[float, int, int]] = field(default_factory=dict)   # seat → (when, turn, moving)
    own_move_since: dict[int, tuple[float, int]] = field(default_factory=dict)      # seat → (since, the turn) in its move
    bot_left_in: dict[int, tuple[int, int]] = field(default_factory=dict)          # seat → (the turn, its bot's starts) in its move
    simultaneous: bool = False                       # a seat's bot has read that the match's humans move at once

    def judge(self, look: Look) -> list[Verdict]:
        """The verdicts of one look: at most one per seat, the match's own first (a resume supersedes the rest)."""
        look.watch = self
        self.simultaneous = look.simultaneous           # the move order does not change within a game
        host = look.host.where if look.host else None
        self._note_who_is_waited_on(look, host)
        self._note_own_moves(look)
        # a seat whose own move of one turn has gone on past OWN_MOVE_MAX is stuck in it, however busy its bot looks:
        # the host goes again from the latest save, a guest is revived (b109: the game would not end the host's turn)
        for n, (since, turn) in sorted(self.own_move_since.items()):
            if look.now - since > OWN_MOVE_MAX and not match_finished(look):
                self.own_move_since.pop(n, None)
                detail = f"its own move of turn {turn} has gone on {look.now - since:.0f} s"
                return [Verdict(n, "own move too long", Cure.RESUME if n == 1 else Cure.REVIVE, detail)]
        # a seat whose bot leaves again and again in its own move of one turn: its game holds it there, and a bot
        # started anew finds the same (the STUCK ladder ends in "leave") - the host goes again from the latest save,
        # a guest is revived, at the BOT_LEFT_TIMES-th leave rather than at the own-move or stall limit
        for n, (turn, starts) in sorted(self.bot_left_in.items()):
            v = look.views.get(n)
            if v is None or v.where is None or v.where[0] != turn or v.where[1] != v.where[2]:
                del self.bot_left_in[n]
            elif starts >= BOT_LEFT_TIMES - 1 and _bot_left(v, look) is not None and not match_finished(look):
                del self.bot_left_in[n]
                return [Verdict(n, "bot leaves", Cure.RESUME if n == 1 else Cure.REVIVE,
                                f"its bot has left {starts + 1} times in its own move of turn {turn}")]
        # a seat revived because the host waited on it: the host lets it go (a new turn, another's move), or after
        # STILL_WAITED_ON the match goes again from its latest save - the host holds the people as human, and the
        # referee's rejoin waits for the game to hand it to the AI, which a host stuck on it does not (b005)
        for n, (when, turn, moving) in list(self.revived_waited_on.items()):
            if host is None or (host[0], host[1]) != (turn, moving):
                del self.revived_waited_on[n]
            elif look.now - when > STILL_WAITED_ON:
                return [Verdict(1, "still waited on", Cure.RESUME,
                                f"the host still waits on seat {n} {look.now - when:.0f} s after its revive")]
        # the last resort: a turn the referee has reported standing (its stall_limit) that still stands as long again
        # goes again from the latest save, whatever holds it - the rules see to the causes known, this to the rest.
        # Not while a bot is playing its move and getting somewhere: a long turn of many seats is no stall
        if look.stall is not None and look.now - look.stall[1] > look.stall[2] and not look.a_bot_playing \
                and not match_finished(look):
            return [Verdict(1, "stall", Cure.RESUME,
                            f"turn {look.stall[0]} has stood twice the referee's limit ({2 * look.stall[2]:.0f} s)")]
        verdicts = []
        for n, v in sorted(look.views.items()):
            for rule in RULES:
                key = (n, rule.name)
                sign = None if rule.guests_only and n == 1 else rule.sign(v, look)
                if sign is None:
                    self.suspect_since.pop(key, None)
                    continue
                since = self.suspect_since.setdefault(key, look.now)
                if look.now - since < rule.patience or look.now - self.acted_at.get(key, -math.inf) < rule.again:
                    break                                    # its sign holds: no lesser rule speaks for it meanwhile
                verdicts.append(Verdict(n, rule.name, rule.cure, sign))
                break
        return verdicts

    def own_moves_json(self) -> str:
        """The own-move clocks (`own_move_since`) as JSON, for `with_own_moves` in the next supervisor's watch."""
        return json.dumps({str(n): [since, turn] for n, (since, turn) in sorted(self.own_move_since.items())})

    def with_own_moves(self, text: str) -> "Watch":
        """The own-move clocks a supervisor before this one kept (`own_moves_json`): a seat still in the same turn's move
        is timed from when it began, not from this supervisor's start. Every deploy starts the supervisors again, and
        a clock that started anew each time never reached OWN_MOVE_MAX (b695 s1: the host's turn 250 stood 70 minutes
        under four deploys, its End Player Turn unheard, and no resume). Unreadable text keeps nothing."""
        try:
            kept = json.loads(text)
            self.own_move_since.update({int(n): (float(since), int(turn)) for n, (since, turn) in kept.items()})
        except (ValueError, TypeError, AttributeError):
            pass
        return self

    def _note_own_moves(self, look: Look) -> None:
        for n, v in look.views.items():
            own = v.state == "" and v.where is not None and v.where[1] == v.where[2]
            if not own or v.where is None:
                self.own_move_since.pop(n, None)
            elif self.own_move_since.get(n, (0.0, -1))[1] != v.where[0]:
                self.own_move_since[n] = (look.now, v.where[0])

    def _note_who_is_waited_on(self, look: Look, host: tuple[int, int, int] | None) -> None:
        for n, v in look.views.items():
            on_it = n > 1 and host is not None and v.where is not None and host[1] == v.where[2]
            if not on_it or host is None:
                self.on_it_since.pop(n, None)
            elif self.on_it_since.get(n, (0.0, -1))[1] != host[0]:
                self.on_it_since[n] = (look.now, host[0])

    def acted(self, verdict: Verdict, look: Look) -> None:
        """The cure was given: what follows from it between looks."""
        key = (verdict.seat, verdict.rule)
        self.acted_at[key] = look.now
        self.suspect_since.pop(key, None)
        host = look.host.where if look.host else None
        seen = look.views.get(verdict.seat)
        if verdict.rule == "bot left" and seen is not None and seen.where is not None and seen.where[1] == seen.where[2]:
            turn, starts = self.bot_left_in.get(verdict.seat, (seen.where[0], 0))
            self.bot_left_in[verdict.seat] = (seen.where[0], starts + 1 if turn == seen.where[0] else 1)
        elif verdict.cure is Cure.RESUME or (verdict.cure is Cure.REVIVE and verdict.seat == 1):
            self.bot_left_in.clear()                         # the match again from its save
        elif verdict.cure is Cure.REVIVE:
            self.bot_left_in.pop(verdict.seat, None)
        if verdict.rule == "waited on" and host is not None:
            self.revived_waited_on[verdict.seat] = (look.now, host[0], host[1])
            self.on_it_since.pop(verdict.seat, None)
        if verdict.cure is Cure.RESUME or verdict.seat == 1:
            self.suspect_since.clear()
            self.revived_waited_on.clear()
            self.on_it_since.clear()


# --- What a match in the foreground writes in the terminal -----------------------------------------------------------

#: the script's own name as a line's source
ARENA_SOURCE = "arena.py"
#: compose's own lines (not a container's) as a line's source
COMPOSE_SOURCE = "compose"
_COLOUR = re.compile(r"\x1b\[[0-9;]*m")
# "[game1]   | text" (podman-compose) and "civ2-game1  | text" (docker compose)
_FROM_SERVICE = re.compile(r"^\[?([A-Za-z0-9][\w.-]*)\]?\s*\| ?(.*)$")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")
_LEVELS = "|".join(level.name for level in Level)
_RECORD = re.compile(rf"^\d\d:\d\d:\d\d ({_LEVELS})\s+(.*)$")          # logs.Record.as_text
_CLOCKED = re.compile(r"^\d\d:\d\d:\d\d (.*)$")                         # vncgrid's lines
_ENTRYPOINT = re.compile(r"^\[entrypoint\] (.*)$")                        # the game image's entrypoint


def terminal_line(level: str, source: str, text: str, now: float | None = None) -> str:
    """A line of the match's terminal: "[2026-01-02 13:37:31] INFO [arena.py] the text". Control characters are shown
    as escapes: a bot's output must not drive the reader's terminal."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    return CONTROL.sub(lambda m: m.group().encode("unicode_escape").decode(), f"[{stamp}] {level} [{source}] {text}")


def compose_line(raw: str, now: float | None = None) -> str | None:
    """A line of `compose up`'s output as a line of the match's terminal, or None for one that says nothing (an empty
    line, the id of a container made).

    The source is the service the line came from. A log record keeps its level; the game image's entrypoint and the
    grid say what they do (INFO). Anything else a container writes is not a message of ours - a traceback, a
    program's complaint - and is shown as a WARNING, whole. A line of compose's own is INFO."""
    line = _COLOUR.sub("", raw).rstrip()
    if not line or _CONTAINER_ID.match(line):
        return None
    if (from_service := _FROM_SERVICE.match(line)) is None:
        return terminal_line(Level.INFO.name, COMPOSE_SOURCE, line, now)
    source, text = from_service.group(1), from_service.group(2).rstrip()
    if not text:
        return None
    if (record := _RECORD.match(text)) is not None:
        return terminal_line(record.group(1), source, record.group(2), now)
    if (said := _ENTRYPOINT.match(text) or _CLOCKED.match(text)) is not None:
        return terminal_line(Level.INFO.name, source, said.group(1), now)
    return terminal_line(Level.WARNING.name, source, text, now)
