#!/usr/bin/env python3
"""Inner development loop: build the DLL → restart the game → load a save file → show the player's view.

  tools/quick.py                  build, restart, load senior.sav, print a summary
  tools/quick.py maggie.sav       another save file (tools/fixtures/, else the game directory)
  tools/quick.py --no-build
  tools/quick.py --menu           stay in the main menu
  tools/quick.py --debug          without the trust boundary (CIV2BOT_DEBUG=1): raw memory, the Cheat menu
  tools/quick.py --screen 1024x768   another screen size than the image's 1280x960 (the container started anew)

The container (civ2-dev, bot port 4940, noVNC http://localhost:6070/vnc.html) is started
when needed and reused after that; only the game process is restarted (~2 s).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))

from civ2bot import PlayerView                      # noqa: E402
from civ2bot.dev.host import build_dll_command, check_game_dir, container_screen, screen_env, screen_size, volume   # noqa: E402
from civ2bot.dev.ui import ENGINE, GameUI           # noqa: E402

NAME, PORT, VNC, NOVNC = "civ2-dev", 4940, 5890, 6070   # own ports: no clash with compose (4950/4951 ...)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("save", nargs="?", default="senior.sav")
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--menu", action="store_true")
    ap.add_argument("--debug", action="store_true",
                    help="CIV2BOT_DEBUG=1: raw memory, POST/SEND and the Cheat menu (fixture building, debugging)")
    ap.add_argument("--screen", type=screen_size, metavar="WxH",
                    help="the game's screen size, e.g. 1024x768 (default: the image's, 1280x960)")
    args = ap.parse_args()
    t0 = time.time()
    lap = lambda what: print(f"[{time.time() - t0:5.1f} s] {what}")

    check_game_dir(ROOT / "resources/civ2mpg")
    if not args.no_build:
        r = subprocess.run(build_dll_command(), capture_output=True, text=True)
        if r.returncode:
            print(r.stdout + r.stderr)
            return 1
        lap("DLL built")

    state = subprocess.run([ENGINE, "inspect", "-f", "{{.State.Running}}", NAME], capture_output=True, text=True)
    ui = GameUI(NAME, PORT)
    env = {"CIV2BOT_DEBUG": "1"} if args.debug else None
    if state.stdout.strip() == "true" and (args.screen is None or container_screen(NAME) == args.screen):
        ui.restart(env)
    else:
        subprocess.run([ENGINE, "rm", "-f", NAME], capture_output=True)
        subprocess.run([ENGINE, "run", "-d", "--name", NAME, *screen_env(args.screen),
                        "-p", f"127.0.0.1:{PORT}:4950", "-p", f"127.0.0.1:{NOVNC}:6080", "-p", f"127.0.0.1:{VNC}:5900",
                        *volume(ROOT / "resources/civ2mpg", "/opt/civ2-src", read_only=True),
                        *volume(ROOT / "native/out", "/opt/civ2-overlay", read_only=True),
                        *volume(ROOT / "config", "/opt/civ2-config", read_only=True), "civ2-base"],
                       check=True, capture_output=True)
        ui.connect()
        if env:
            ui.restart(env)
    lap("game started, main menu" + (" (debug mode)" if env else ""))
    if not args.menu:
        fixture = ROOT / "tools/fixtures" / args.save
        if fixture.is_file():                     # the fixtures go in first; any other name is the game directory's
            ui.put_file(fixture)
        ui.load_save(args.save)
        pv = PlayerView(ui.client)
        g, me = pv.game(), pv.me()
        lap(f"{args.save}: turn {g.turn}, {g.year_text}, civ {g.my_civ}, gold {me.gold}, "
            f"{len(pv.my_units())} units, {len(pv.my_cities())} cities")
    ui.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
