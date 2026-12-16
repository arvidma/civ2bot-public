"""Quick UI control of a Civ2 container for tests.

All input goes through the bot server (KEY/TEXT/CLICK), and instead of fixed pauses we wait for the game's
window set to change (the bot server's WINDOWS command). CIV2_XDOTOOL=1 selects the X channel (xdotool) for debugging.
"""
from __future__ import annotations

import os
import subprocess
import time

from typing import TYPE_CHECKING

from ..client import Civ2Client, Civ2Error
from ..lobby import GameSetup
from ..raw import RawState
from .host import ENGINE

if TYPE_CHECKING:
    from ..lobby import Lobby
    from ..player import Player


#: windows (hwnd, rect) and the dialog counter ("dialog", seq)
Signature = frozenset[tuple[int, tuple[int, int, int, int]] | tuple[str, int]]


_USE_XDOTOOL = os.environ.get("CIV2_XDOTOOL") == "1"

class GameUI:
    def __init__(self, container: str, port: int, host: str = "127.0.0.1", token: str | None = None):
        """`token`: the bot server's token for a game started with one (else the environment's, Civ2Client)."""
        self.container, self.host, self.port, self.token = container, host, port, token
        self.client: Civ2Client | None = None
        self._idle_since: float | None
        self._setup_begun, self._idle_since = False, None
        self._xdo: subprocess.Popen[str] | None = None
        self._player: Player | None = None          # keeps the lobby's state between setup_step calls

    # --- process control -------------------------------------------------
    def connect(self, timeout: float = 60) -> "GameUI":
        """Waits until the bot server answers and the main window exists."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                self.client = Civ2Client(self.host, self.port, timeout=3, token=self.token)
                if self.client.windows():
                    self.wait_stable()
                    return self
                self.client.close()
            except (OSError, EOFError, Civ2Error):     # EOF: the port is forwarded before the game listens
                pass
            time.sleep(0.1)
        raise TimeoutError(f"{self.container}: the bot server does not answer on port {self.port} (is native/out/wsock32.dll built, and is civ2.exe 5.4.0f Patch 3? `{ENGINE} logs {self.container}`, /tmp/civ2.log in the container)")

    def put_file(self, src: str | os.PathLike[str]) -> None:
        """Copies a file (e.g. a save file from tools/fixtures) to the game directory."""
        subprocess.run([ENGINE, "cp", str(src), f"{self.container}:/home/civ/civ2/"], check=True)

    def restart(self, env: dict[str, str] | None = None) -> "GameUI":
        """Restarts the game (with a freshly built DLL, if any) without restarting the container."""
        if self.client:
            self.client.close()
        self._setup_begun, self._idle_since, self._player = False, None, None
        envargs = [a for k, v in (env or {}).items() for a in ("-e", f"{k}={v}")]
        subprocess.run([ENGINE, "exec", *envargs, self.container, "civ2ctl", "restart"], check=True)
        return self.connect()

    # --- input -----------------------------------------------------------
    # All input goes through ONE channel so that the order between keys and text is preserved: the bot server's
    # KEY/TEXT/CLICK (the same path the bots use; no X dependency). Mixing the channels scrambles the order (Enter
    # before the text) and drops arrow keys. CIV2_XDOTOOL=1 selects the X channel for the whole flow, for debugging.
    _VK = {"Return": 0x0D, "Escape": 0x1B, "Up": 0x26, "Down": 0x28, "Left": 0x25, "Right": 0x27, "End": 0x23,
           "Home": 0x24, "space": 0x20}

    def _key(self, name: str) -> None:
        if _USE_XDOTOOL:
            self._xdotool(f"key {name}")
            return
        assert self.client is not None
        self.client.key(self._VK[name])

    def _xdotool(self, line: str) -> None:
        if self._xdo is None or self._xdo.poll() is not None:      # started only once X is up
            self._xdo = subprocess.Popen([ENGINE, "exec", "-i", "-u", "civ", self.container, "xdotool", "-"],
                                         stdin=subprocess.PIPE, text=True)
        assert self._xdo.stdin is not None             # stdin=PIPE above
        self._xdo.stdin.write(line + "\n")
        self._xdo.stdin.flush()

    def signature(self) -> Signature:
        """Window set + dialog counter: changes when something new is shown."""
        # Only dialog/main windows: controls inside a dialog can be recreated continuously
        # (e.g. the game list in "Multiplayer Games", which the network search updates).
        assert self.client is not None
        return frozenset((w["hwnd"], w["rect"]) for w in self.client.windows() if w["class"] != "MSControlClass") \
            | {("dialog", self.client.dialog()[0])}

    def dialog(self) -> str:
        """The active dialog's section name in GAME.TXT ("-" = no modal dialog, "?" = built in code)."""
        assert self.client is not None
        return self.client.dialog()[2]

    def screen(self) -> tuple[str, str]:
        """(section, title) for what is shown on top: the dialog's GAME.TXT section and the window title."""
        section = self.dialog()
        assert self.client is not None
        tops = [w for w in self.client.windows() if w["class"] == "MSWindowClass" and w["parent"]]
        return section, (tops[0]["title"] if tops else "")

    def expect(self, *names: str, timeout: float = 30) -> str:
        """Waits until one of the named dialogs is shown; guards against pressing keys in the wrong dialog."""
        end = time.time() + timeout
        while time.time() < end:
            d = self.dialog()
            if d in names:
                self.wait_stable(quiet=0.1)
                return d
            time.sleep(0.05)
        raise TimeoutError(f"{self.container}: timed out waiting for dialog {names}, have {self.dialog()!r}")

    def wait_stable(self, quiet: float = 0.4, timeout: float = 30) -> Signature:
        """Waits until the window set has been unchanged (and non-empty) for `quiet` s."""
        end, last, since = time.time() + timeout, None, time.time()
        while time.time() < end:
            sig = self.signature()
            if sig != last:
                last, since = sig, time.time()
            elif sig and time.time() - since >= quiet:
                return sig
            time.sleep(0.05)
        raise TimeoutError(f"{self.container}: the windows did not stabilise within {timeout} s")

    def wait_change(self, before: Signature, timeout: float = 30) -> Signature:
        """Waits until the window set differs from `before` and is stable."""
        end = time.time() + timeout
        while time.time() < end:
            if self.signature() != before:
                return self.wait_stable(quiet=0.15, timeout=max(1.0, end - time.time()))
            time.sleep(0.05)
        raise TimeoutError(f"{self.container}: the windows did not change within {timeout} s")

    def keys(self, *names: str) -> None:
        """Keys that do not switch dialog (arrows etc.)."""
        if _USE_XDOTOOL:
            for k in names:
                self._key(k)
            time.sleep(0.06 * len(names) + 0.05)
            return
        for k in names:                                # posted keys can be dropped if they come too close together
            self._key(k)
            time.sleep(0.12)

    def _top_dialog(self) -> int:
        assert self.client is not None
        tops = [w for w in self.client.windows() if w["class"] == "MSWindowClass" and w["parent"]]
        return tops[0]["hwnd"] if tops else 0

    def ok(self, key: str = "Return", timeout: float = 30) -> None:
        """Press a key that closes/switches the dialog and wait for the next one.

        Fast path: the dialog counter (1 ms per query) shows that a new modal dialog has opened
        and its window exists. Fallback for what is not a tracked dialog
        (file dialog, text input, the map): the window set changes.
        """
        assert self.client is not None
        before_sig, before_top = self.signature(), self._top_dialog()
        before_seq = self.client.dialog()[0]
        self._key(key)
        end, n = time.time() + timeout, 0
        while time.time() < end:
            seq, depth, _ = self.client.dialog()
            if seq != before_seq and depth > 0:
                while time.time() < end:
                    top = self._top_dialog()
                    if top and top != before_top:
                        time.sleep(0.05)               # the window exists; give it a moment to take focus
                        return
                    time.sleep(0.01)
            n += 1
            if n % 20 == 0 and self.signature() != before_sig and self.client.dialog()[1] == 0:
                self.wait_stable(quiet=0.15, timeout=max(1.0, end - time.time()))
                return
            time.sleep(0.005)
        raise TimeoutError(f"{self.container}: nothing happened after {key} within {timeout} s ({self.screen()!r})")

    def enter_text(self, text: str, timeout: float = 30) -> None:
        """Replace the contents of the focused text field and confirm with Enter."""
        if not _USE_XDOTOOL:
            self._enter_text_via_server(text, timeout)
            return
        self._xdotool("key End")
        self._xdotool("key --delay 5 --repeat 40 BackSpace")
        self._xdotool(f"type --delay 10 '{text}'")
        self.ok(timeout=timeout)

    def _enter_text_via_server(self, text: str, timeout: float) -> None:
        from ..player import Player
        assert self.client is not None
        edit, end = None, time.time() + 5
        while edit is None and time.time() < end:                           # the field appears shortly after the previous dialog
            wins = self.client.windows()
            if any(w["class"] == "#32770" for w in wins):                   # Windows file dialog
                before = self.signature()
                Player(self.client)._fill_file_dialog(text)
                self.wait_change(before, timeout=timeout)
                return
            edit = next((w for w in wins if w["class"] == "MSEditBoxClass"), None)
            if edit is None:
                time.sleep(0.05)
        if edit is None:
            raise RuntimeError(f"{self.container}: no text field to type into ({self.screen()!r})")
        self.client.click(edit["hwnd"])
        self.client.key(self._VK["End"])
        self.client.text("\b" * (len(edit["title"]) + 2))
        self.client.text(text)
        time.sleep(0.15)
        self.ok(timeout=timeout)

    # --- flows: every step checks which dialog is shown before anything is pressed ---
    def at(self, section: str, then_keys: tuple[str, ...] = (), timeout: float = 30) -> None:
        """Wait for the dialog `section`, move the cursor if requested and confirm with Enter."""
        self.expect(section, timeout=timeout)
        if then_keys and not _USE_XDOTOOL and all(k in ("Up", "Down") for k in then_keys):
            # Select the row directly (click on the option + OK) instead of stepping with arrows: nothing can be dropped.
            from ..player import Player
            assert self.client is not None
            p = Player(self.client)
            d = p.dialog()
            if d is not None and d.section == section and d.options:
                start = d.selected if d.selected >= 0 else 0
                row = max(0, min(len(d.options) - 1, start + sum(1 if k == "Down" else -1 for k in then_keys)))
                before = self.signature()
                p.answer(option=row)
                self.wait_change(before, timeout=timeout)
                return
        if then_keys:
            self.keys(*then_keys)
        self.ok()

    def expect_title(self, prefix: str, timeout: float = 30) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if prefix in self.screen()[1]:
                self.wait_stable(quiet=0.1)
                return
            time.sleep(0.05)
        raise TimeoutError(f"{self.container}: timed out waiting for title {prefix!r}, have {self.screen()!r}")

    def load_save(self, name: str) -> None:
        """Loads a single-player game from the main menu – entirely via the bot server (no X input)."""
        from ..player import Player
        assert self.client is not None
        self.expect("MAINMENU")
        Player(self.client).load_game(name)
        self.wait_game()

    # The network game flows live in the public API (civ2bot.lobby); here they are merely bound to a container.
    def _lobby(self) -> "Lobby":
        from ..player import Player
        assert self.client is not None
        if self._player is None or self._player.client is not self.client:
            self._player = Player(self.client)
        return self._player.lobby

    def goto_lan_menu(self) -> None:
        self.expect("MAINMENU")
        self._lobby().open_lan_menu()

    def host_new_game(self, net_name: str = "host", game_name: str = "civ2test", setup: GameSetup = GameSetup()) -> None:
        self.expect("MAINMENU")
        self._lobby().host_new_game(setup, net_name, game_name)

    def host_saved_game(self, save: str, net_name: str = "host", game_name: str = "civ2test") -> None:
        """Host: load a saved network game (.net in the game directory) – skips setup and world building."""
        self.expect("MAINMENU", "LAN1")
        self._lobby().host_saved_game(save, net_name, game_name)

    def join_first_game(self, net_name: str = "client", at_lan_menu: bool = False, game: str | None = None) -> None:
        """Joins the game `game` (None = the first in the list – only safe when no other game is advertised on the network)."""
        if not at_lan_menu:
            self.goto_lan_menu()
        end = time.time() + 30
        while True:
            games = self._lobby().find_games(net_name, wait=max(1.0, end - time.time()))
            if games and (game is None or any(g.name == game for g in games)):
                break
            if time.time() > end:
                raise TimeoutError(f"{self.container}: did not find the game {game or '(any)'}: {[g.name for g in games]}")
            time.sleep(0.5)
        self._lobby().join(game)
        self.expect("WAITINGFORSERVER")

    def start_game(self) -> None:
        self._lobby().start_game()

    def setup_step(self, pick: int = 0) -> bool:
        """One step of the game start; True when the game is running. `pick` = row in the "Player N:" list."""
        return self._lobby().setup_step(GameSetup(), pick)

    def wait_game(self, timeout: float = 60) -> None:
        """Waits until a game is loaded: a map in memory, and the game's calendar set (the map comes first - a check
        that read the game at once got turn 0 of the year 0, which the calendar never has)."""
        assert self.client is not None
        raw, end = RawState(self.client), time.time() + timeout
        while time.time() < end:
            m = raw.map()
            if m.width > 0 and m.raw and raw.game().year != 0:
                return
            time.sleep(0.1)
        raise TimeoutError(f"{self.container}: no game was loaded within {timeout} s")

    def close(self) -> None:
        if self.client:
            self.client.close()
        if self._xdo and self._xdo.poll() is None:
            assert self._xdo.stdin is not None
            self._xdo.stdin.close()
            self._xdo.wait(timeout=5)
