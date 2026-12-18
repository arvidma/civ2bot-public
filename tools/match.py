#!/usr/bin/env python3
"""Run Civ2 matches in containers.

  tools/match.py start [--players N] [--save FILE | --new] [--fresh]  start instances and enter the game
      with --new: [--world-size Small] [--difficulty Prince] [--civs 7] [--barbarians "Raging Hordes"]
                  [--land-mass Large] [--land-form Continents] [--climate ...] [--temperature ...] [--age ...]
  tools/match.py status                                               state per player
  tools/match.py sync                                                 compare the host's and the clients' picture (requires start --debug)
  tools/match.py save NAME                                            the host saves; the file lands in saves/
  tools/match.py screenshot [DIR]                                     screenshot per instance
  tools/match.py stop                                                 stop and remove the instances

--save takes a .net file (multiplayer) or, with --players 1, a .sav. Default: tools/fixtures/lanfix.net.
Watch an instance in the browser: http://localhost:6090/vnc.html (host), 6091 ... (clients).

Bots do not run here: they always run in sandboxes (tools/arena.py). This tool starts and inspects the instances.
"""
from __future__ import annotations

import argparse
import sys
import time
from enum import Enum
from pathlib import Path
from typing import TypeVar

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))

from civ2bot.lobby import (Age, Barbarians, Climate, Difficulty, GameSetup, LandForm, LandMass,   # noqa: E402
                           Temperature, WorldSize)
from civ2bot.match import Match                  # noqa: E402

E = TypeVar("E", bound=Enum)


def setup_from(args: argparse.Namespace) -> GameSetup:
    """The new game's choices from the command line; each value is matched against the dialog's words."""
    def pick(enum: type[E], text: str | None) -> E | None:
        if text is None:
            return None
        found = next((m for m in enum if str(m.value).lower().startswith(text.lower()) or m.name.lower() == text.lower()), None)
        if found is None:
            raise SystemExit(f"{text!r}: choose among {[m.value for m in enum]}")
        return found
    return GameSetup(world_size=pick(WorldSize, args.world_size), difficulty=pick(Difficulty, args.difficulty),
                     competition=args.civs, barbarians=pick(Barbarians, args.barbarians),
                     land_mass=pick(LandMass, args.land_mass), land_form=pick(LandForm, args.land_form),
                     climate=pick(Climate, args.climate), temperature=pick(Temperature, args.temperature),
                     age=pick(Age, args.age))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--players", type=int, default=2)
    s.add_argument("--save", default="lanfix.net")
    s.add_argument("--new", action="store_true", help="new game instead of a save file")
    s.add_argument("--fresh", action="store_true", help="restart the containers")
    s.add_argument("--debug", action="store_true", help="CIV2BOT_DEBUG=1 in all instances (required for sync)")
    s.add_argument("--no-view", action="store_true", help="without VNC/noVNC (saves ~35 MB per instance; `civ2ctl view on` later)")
    s.add_argument("--env", action="append", default=[], metavar="K=V", help="environment variable for the game processes")
    # the choices for a new game (--new); each takes the dialog's word, e.g. --difficulty Prince --land-form Continents
    for flag in ("world-size", "difficulty", "barbarians", "land-mass", "land-form", "climate", "temperature", "age"):
        s.add_argument(f"--{flag}")
    s.add_argument("--civs", type=int, help="civilizations in all (2-7); those without a player are the game's AI")
    sub.add_parser("sync")
    sub.add_parser("status")
    sv = sub.add_parser("save")
    sv.add_argument("name")
    sh = sub.add_parser("screenshot")
    sh.add_argument("dir", nargs="?", default=".")
    sub.add_parser("stop")
    args = ap.parse_args()

    t0 = time.time()
    if args.cmd == "start":
        m = Match(players=args.players)
        running = [i.name for i in Match(players=7).instances if i.running()]
        if running and not args.fresh:                   # a new start tears down the running match (same container names)
            print(f"a match is already running ({', '.join(running)}). Stop it with `tools/match.py stop`, or add "
                  "--fresh if you really want to replace it.")
            return 1
        m.start(save=None if args.new else args.save, fresh=args.fresh, debug=args.debug,
                env=dict(e.split("=", 1) for e in args.env), view=not args.no_view, setup=setup_from(args))
        print(f"match running after {time.time() - t0:.0f} s")
    else:
        m = Match.attach() if args.cmd != "stop" else Match(players=1)

    if args.cmd in ("start", "status"):
        for row in m.status():
            print("  " + "  ".join(f"{k}={v}" for k, v in row.items()))
    elif args.cmd == "sync":
        problems = m.sync_report()
        print("\n".join(problems[:40]) or "host and clients are in sync")
        return 1 if problems else 0
    elif args.cmd == "save":
        print("saved:", m.save(args.name))
    elif args.cmd == "screenshot":
        for inst in m.instances:
            print(inst.screenshot(Path(args.dir) / f"{inst.name}.png"))
    elif args.cmd == "stop":
        m.stop()
        print("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
