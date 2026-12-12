"""Match suite: start, control, save and stop Civ2 instances in containers.

    m = Match(players=2)                    # one host + one client on their own podman network
    m.start(save="lanfix.net")              # or save=None → new game (with world building)
    host, client = m.players()              # Player objects (the bot API)
    ...
    m.save("my_game")                       # the host saves; the file is fetched to saves/
    m.stop()

The instances are named civ2-m<N>. Bot port 4960+N, noVNC 6090+N (http://localhost:609N/vnc.html),
VNC 5910+N. A match in a slot of its own (`Match(slot=K)`, the test suites) has a series of ports far above these
(`slot_shift`). Everything concerning menus before the game starts is driven by dev.ui.GameUI.
"""
from __future__ import annotations

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast

from .client import Civ2Client
from .dev.host import ENGINE, check_game_dir, container_screen, screen_env, volume
from .dev.ui import GameUI
from .lobby import GameSetup
from .player import Player

ROOT = Path(__file__).resolve().parents[2]
IMAGE, NETWORK = "civ2-base", "civ2-match"
GAME_DIR = "/home/civ/civ2"
BOT_PORT, NOVNC_PORT, VNC_PORT = 4960, 6090, 5910
#: a slot's ports lie this far above the match's own, SLOT_STEP apart: a series of the test suites' own, clear of
#: every port a match of the arena's takes (its noVNC from 6100, 100 a match; its status at +50; the game port 4993),
#: of bulk's and bench's matches (7000 and 9000 up) and of the ports a system hands out by itself (32768 up)
SLOT_PORTS, SLOT_STEP = 10000, 20


def slot_shift(slot: int) -> int:
    """What a slot's ports lie above the match's own (BOT_PORT, NOVNC_PORT, VNC_PORT): nothing for slot 0, the match
    itself; for slot 1 bot port 14980, noVNC 16110, VNC 15930, and SLOT_STEP more for each slot after it."""
    if slot < 0:
        raise ValueError(f"a slot is 0 or more, not {slot}")
    return SLOT_PORTS + SLOT_STEP * slot if slot else 0


def _run(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


class Instance:
    """A game instance in a container."""

    def __init__(self, index: int, slot: int = 0, screen: str | None = None):
        """`slot` > 0 gives separate names and ports (civ2-t<slot>-<N>, `slot_shift`) so that e.g. the test suite can
        run while a match is in progress - this module's or the arena's. `screen` (WIDTHxHEIGHT): the game's screen, None = the image's (1280x960)."""
        self.index = index
        self.screen = screen
        self.name = f"civ2-m{index}" if slot == 0 else f"civ2-t{slot}-{index}"
        self.shift = slot_shift(slot)
        self.port = BOT_PORT + self.shift + index
        self.ui: GameUI | None = None

    # --- container ---------------------------------------------------------
    def running(self) -> bool:
        return _run(ENGINE, "inspect", "-f", "{{.State.Running}}", self.name, check=False).stdout.strip() == "true"

    def reusable(self) -> bool:
        """Running, with the screen asked for: a container with another screen is started anew."""
        return self.running() and (self.screen is None or container_screen(self.name) == self.screen)

    def start(self, game_dir: Path, overlay: Path, view: bool = True) -> None:
        if self.reusable():
            return
        _run(ENGINE, "rm", "-f", self.name, check=False)
        _run(ENGINE, "run", "-d", "--name", self.name, "--hostname", self.name, "--network", NETWORK,
             "-e", f"CIV2_VIEW={int(view)}",             # the viewer stack (VNC/noVNC) costs ~35 MB per instance
             *screen_env(self.screen),
             "-p", f"127.0.0.1:{self.port}:4950", "-p", f"127.0.0.1:{NOVNC_PORT + self.shift + self.index}:6080",
             "-p", f"127.0.0.1:{VNC_PORT + self.shift + self.index}:5900",
             *volume(game_dir, "/opt/civ2-src", read_only=True), *volume(overlay, "/opt/civ2-overlay", read_only=True),
             *volume(ROOT / "config", "/opt/civ2-config", read_only=True), IMAGE)

    def stop(self) -> None:
        if self.ui:
            self.ui.close()
            self.ui = None
        _run(ENGINE, "rm", "-f", self.name, check=False)

    # --- game process ------------------------------------------------------
    def connect(self, restart: bool, env: dict[str, str] | None = None) -> GameUI:
        self.ui = GameUI(self.name, self.port)
        if env:                                          # the environment reaches the game only on a restart of the game process
            self.ui.connect()
            return self.ui.restart(env)
        return self.ui.restart() if restart else self.ui.connect()

    def player(self) -> Player:
        return Player(Civ2Client("127.0.0.1", self.port))

    # --- files and debugging ----------------------------------------------
    def put(self, src: Path) -> None:
        _run(ENGINE, "cp", str(src), f"{self.name}:{GAME_DIR}/")
        # cp keeps the source's permissions but makes root the owner: a file with mode 700 becomes unreadable for the game
        # ("Failed to load game: file is not a saved game").
        _run(ENGINE, "exec", "-u", "root", self.name, "chown", "civ:civ", f"{GAME_DIR}/{src.name}")

    def get(self, filename: str, dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        _run(ENGINE, "cp", f"{self.name}:{GAME_DIR}/{filename}", str(dest / filename))
        return dest / filename

    def screenshot(self, dest: Path) -> Path:
        _run(ENGINE, "exec", "-u", "civ", self.name, "import", "-display", ":0", "-window", "root", "/tmp/shot.png")
        _run(ENGINE, "cp", f"{self.name}:/tmp/shot.png", str(dest))
        return dest

    def log(self, which: str = "smeds.log") -> str:
        return subprocess.run([ENGINE, "exec", self.name, "cat", f"{GAME_DIR}/{which}"],
                              capture_output=True, text=True, errors="replace").stdout


class Match:
    def __init__(self, players: int = 2, game_dir: Path | None = None, overlay: Path | None = None, slot: int = 0,
                 screen: str | None = None):
        """`screen` (WIDTHxHEIGHT): every instance's screen, None = the image's (1280x960)."""
        if not 1 <= players <= 7:
            raise ValueError("1–7 players")
        self.slot = slot
        self.game_name = "civ2match" if slot == 0 else f"civ2match{slot}"   # several matches can share the network: join by name
        self.instances = [Instance(i, slot, screen) for i in range(players)]
        self.game_dir = game_dir or ROOT / "resources/civ2mpg"
        self.overlay = overlay or ROOT / "native/out"
        self.saves = ROOT / "saves"

    @property
    def host(self) -> Instance:
        return self.instances[0]

    @classmethod
    def attach(cls) -> "Match":
        """Attaches to already running instances (for the command-line tool)."""
        n = 0
        while Instance(n).running():
            n += 1
        if n == 0:
            raise RuntimeError("no match is running")
        return cls(players=n)

    # --- lifecycle -----------------------------------------------------------
    def start(self, save: str | Path | None = "lanfix.net", fresh: bool = False, civs: list[int] | None = None,
              debug: bool = False, env: dict[str, str] | None = None, view: bool = True,
              setup: GameSetup | None = None) -> None:
        """Starts the instances and takes all players into the same game.

        save   .net file (name in tools/fixtures or saves/, or a path); None = new game
        setup  the choices for a new game (world, difficulty, civilizations, barbarians ...); None = the game's defaults
        civs   which row in the "Player N:" list each player takes in a saved game (default 0, 1, 2 ...)
        """
        if not (self.overlay / "wsock32.dll").exists():
            raise RuntimeError("native/out/wsock32.dll is missing – build with: tools/quick.py --menu")
        check_game_dir(self.game_dir)
        _run(ENGINE, "network", "create", NETWORK, check=False)
        if fresh:
            self.stop(remove_network=False)
        reuse = [inst.reusable() for inst in self.instances]
        for inst in self.instances:
            inst.start(self.game_dir, self.overlay, view)
        with ThreadPoolExecutor(len(self.instances)) as pool:
            game_env = dict(env or {})                          # environment variables for the game process (measurement, debugging)
            if debug:
                game_env["CIV2BOT_DEBUG"] = "1"                 # without trust boundary: for sync checks and debugging
            list(pool.map(lambda a: a[0].connect(restart=a[1], env=game_env or None), zip(self.instances, reuse)))

        # connect() above has set ui on all instances
        host, clients = self.host.ui, cast("list[GameUI]", [i.ui for i in self.instances[1:]])
        assert host is not None
        if len(self.instances) == 1 and save and not str(save).lower().endswith(".net"):
            self.host.put(self._find(save))
            host.load_save(Path(save).name)              # single-player game from .sav
            return
        with ThreadPoolExecutor(len(self.instances)) as pool:
            navs = [pool.submit(c.goto_lan_menu) for c in clients]
            if save:
                path = self._find(save)
                self.host.put(path)
                host.host_saved_game(path.name, "host", self.game_name)
            else:
                host.host_new_game("host", self.game_name, setup or GameSetup())
            for n in navs:
                n.result()
        for i, c in enumerate(clients, 1):
            c.join_first_game(f"player{i}", at_lan_menu=True, game=self.game_name)
            self._wait_log(f"ID->{i}")
        host.start_game()
        civs = civs or list(range(len(self.instances)))
        pending, deadline = dict(zip(cast("list[GameUI]", [i.ui for i in self.instances]), civs)), time.time() + 180
        while pending:
            if time.time() > deadline:
                raise TimeoutError("the game start did not complete: " + ", ".join(f"{u.container}={u.screen()}" for u in pending))
            for ui in list(pending):
                if ui.setup_step(pick=pending[ui]):
                    del pending[ui]
            time.sleep(0.05)

    def players(self) -> list[Player]:
        return [inst.player() for inst in self.instances]

    def load(self, save: str | Path) -> None:
        """Switches save file in a running single-player game (Game → Load Game) – faster than restarting the instance."""
        if len(self.instances) != 1:
            raise RuntimeError("load() applies to single-player games; network games are started with start(save=...)")
        path = self._find(save)
        self.host.put(path)
        self.host.player().load_game(path.name)

    def sync_report(self, settle: float = 30.0) -> list[str]:
        """Compares each player's own units and cities as its own instance sees them with the host's view of the same
        civilization. Requires debug mode (otherwise the host does not see the others' records). Empty list = in sync.

        Every instance is first waited for: a snapshot taken while a game is working is not a state anyone is in,
        and two such snapshots disagree about units neither player owns even when the game is perfectly in step."""
        from .raw import RawState
        for inst in self.instances:
            inst.player().client.settled(still_ms=200, timeout=settle)
        host = RawState(self.host.player().client)
        host_units, host_cities = host.units(), host.cities()
        problems: list[str] = []
        for inst in self.instances[1:]:
            raw = RawState(inst.player().client)
            civ = raw.game().human_civ
            mine = {u.index: (u.x, u.y, u.type, u.hp_lost, u.orders) for u in raw.units(owner=civ)}
            theirs = {u.index: (u.x, u.y, u.type, u.hp_lost, u.orders) for u in host_units if u.owner == civ}
            for index in sorted(mine.keys() | theirs.keys()):
                if mine.get(index) != theirs.get(index):
                    problems.append(f"{inst.name} civ {civ} unit #{index}: client {mine.get(index)} ≠ host {theirs.get(index)}")
            own = {c.index: (c.name, c.size, c.building, c.build_progress) for c in raw.cities(owner=civ)}
            seen = {c.index: (c.name, c.size, c.building, c.build_progress) for c in host_cities if c.owner == civ}
            for index in sorted(own.keys() | seen.keys()):
                if own.get(index) != seen.get(index):
                    problems.append(f"{inst.name} civ {civ} city #{index}: client {own.get(index)} ≠ host {seen.get(index)}")
        return problems

    def slow_network(self, delay_ms: int) -> None:
        """Holds every send and receive back by `delay_ms` in all instances - a slow network, for testing.

        Requires debug mode. XDaemon has test hooks of its own (`XD_SetPacketDelay`), but they are compiled out of
        the shipped DLL; and since the game talks TCP, loss and reordering never reach it. Latency is what a bad
        network does to it, and latency is what this makes."""
        for inst in self.instances:
            inst.player().client.net_delay(delay_ms)

    def save(self, name: str) -> Path:
        """The host saves the game (Game → Save Game) and the file is fetched to saves/."""
        p = self.host.player()
        if p.dialog():
            # two separate calls: mypy cannot narrow the second one
            raise RuntimeError(f"the host has an open dialog ({p.dialog().section}); answer it first")   # type: ignore[union-attr]
        ext = ".net" if len(self.instances) > 1 or p.view._raw.game().multi_type else ".sav"
        filename = name if name.lower().endswith((".net", ".sav")) else name + ext
        p.save_game(filename)                            # via the bot server; an existing file is overwritten
        return self.host.get(filename, self.saves)

    def stop(self, remove_network: bool = True) -> None:
        for n in range(7):                           # only the own slot's instances
            Instance(n, self.slot).stop() if Instance(n, self.slot).running() or n < len(self.instances) else None
        if remove_network and self.slot == 0:
            _run(ENGINE, "network", "rm", NETWORK, check=False)

    def status(self) -> list[dict[str, object]]:
        out = []
        for inst in self.instances:
            row = {"instance": inst.name, "bot_port": inst.port, "novnc": f"http://localhost:{NOVNC_PORT + inst.shift + inst.index}/vnc.html"}
            try:
                p = inst.player()
                g, d = p.view.game(), p.dialog()
                row.update(civ=g.my_civ, turn=g.turn, year=g.year_text, situation=p.situation(),
                           dialog=d.section if d else None, units=len(p.view.my_units()), cities=len(p.view.my_cities()))
                if len(self.instances) > 1:      # a seat whose game has died is not announced: nobody is connected
                    peers, quiet, _unread = p.client.net_state()
                    row.update(peers=peers, quiet_s=quiet // 1000)
                p.client.close()
            except OSError as e:
                row["error"] = str(e)
            out.append(row)
        return out

    # --- internal --------------------------------------------------------------
    def _find(self, save: str | Path) -> Path:
        from .dev.host import game_file                  # the game's own saves come in any case (GL_AUTO.SAV, Gl_Auto.SAV)
        for cand in (Path(save), ROOT / "tools/fixtures" / str(save), self.saves / str(save), game_file(self.game_dir, str(save))):
            if cand.is_file():
                return cand
        raise FileNotFoundError(f"cannot find the save file {save}")

    def _wait_log(self, text: str, timeout: float = 40) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if text in self.host.log():
                return
            time.sleep(0.2)
        raise TimeoutError(f"the host never logged {text!r}")
