#!/usr/bin/env python3
"""The processor first to the seat whose move it is.

A network game moves one power at a time (docs/reference/game-internals.md, "One power moves at a time"): while one
seat of a match plays, the others only wait - yet on a loaded machine their games' wait loops and their bots' polls
compete with it for the processor, and the seat whose move it is spends about as long on the run queue as running.
This tool gives the game and bot containers of that seat a high cgroup `cpu.weight` and the waiting seats' a low one
(an operating-system priority: the game's state is not touched), read from each seat's `heartbeat.json` ("ours").
Matches compete with each other as before (their pods' weights are left alone); a match with one seat is left alone.

  tools/seat_priority.py measure SECONDS      the active seats' main threads: time run and time waiting to run
  tools/seat_priority.py run [--seconds S]    apply the weights (until stopped, or S seconds), and measure as above

The weights are put back to the default (100) when `run` ends.
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CGROUP = Path("/sys/fs/cgroup")
DEFAULT = 100
LOOK_EVERY = 0.5          # seconds between looks at the heartbeats
REFRESH_EVERY = 30.0      # seconds between listings of the containers
FRESH = 30.0              # seconds a heartbeat counts for


def containers() -> dict[str, Path]:
    """The bulk matches' game and bot containers, by name, with their cgroup."""
    names = [n for n in subprocess.run(["podman", "ps", "--format", "{{.Names}}"], capture_output=True,
                                       text=True).stdout.split()
             if n.startswith("civ2-b") and ("-game" in n or "-bot" in n)]
    if not names:
        return {}
    out = subprocess.run(["podman", "inspect", "--format", "{{.Name}} {{.State.CgroupPath}}"] + names,
                         capture_output=True, text=True).stdout
    return {n: CGROUP / p.lstrip("/") for n, p in (line.split() for line in out.splitlines() if line.strip())}


def main_thread(cg: Path) -> str | None:
    try:
        for pid in (cg / "container" / "cgroup.procs").read_text().split():
            if Path(f"/proc/{pid}/comm").read_text().strip() == "civ2.exe":
                return pid
    except OSError:
        pass
    return None


def schedstat(pid: str) -> tuple[int, int] | None:
    """Nanoseconds run and waited on the run queue by the thread."""
    try:
        run, wait, _ = Path(f"/proc/{pid}/task/{pid}/schedstat").read_text().split()
        return int(run), int(wait)
    except (OSError, ValueError):
        return None


def set_weight(cg: Path, weight: int) -> None:
    try:
        f = cg / "cpu.weight"
        if f.read_text().strip() != str(weight):
            f.write_text(str(weight))
    except OSError:
        pass                  # a container gone between two listings


def ours(match: str, seat: int) -> bool:
    try:
        beat = json.loads((ROOT / "arena" / f"{match}-seat{seat}" / "heartbeat.json").read_text())
    except (OSError, ValueError):
        return False
    return bool(beat.get("ours")) and time.time() - float(beat.get("at", 0)) < FRESH


def loop(seconds: float | None, apply: bool, active: int, waiting: int) -> None:
    cs: dict[str, Path] = {}
    listed = 0.0
    last: dict[tuple[str, int], tuple[int, int, bool]] = {}
    acc: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    end = None if seconds is None else time.time() + seconds
    try:
        while end is None or time.time() < end:
            if time.time() - listed > REFRESH_EVERY:
                cs, listed = containers(), time.time()
            seats: dict[str, list[int]] = collections.defaultdict(list)
            for name in cs:
                if "-game" in name:
                    match, number = name[len("civ2-"):].rsplit("-game", 1)
                    seats[match].append(int(number))
            for match, numbers in seats.items():
                if len(numbers) < 2:
                    continue
                for n in numbers:
                    playing = ours(match, n)
                    game = cs.get(f"civ2-{match}-game{n}")
                    if apply:
                        for cg in (game, cs.get(f"civ2-{match}-bot{n}")):
                            if cg is not None:
                                set_weight(cg, active if playing else waiting)
                    pid = main_thread(game) if game is not None else None
                    st = schedstat(pid) if pid is not None else None
                    if st is None:
                        continue
                    before = last.get((match, n))
                    if before is not None and before[2]:
                        acc[match][0] += st[0] - before[0]
                        acc[match][1] += st[1] - before[1]
                    last[(match, n)] = (st[0], st[1], playing)
            time.sleep(LOOK_EVERY)
    except KeyboardInterrupt:
        pass
    finally:
        if apply:
            for cg in containers().values():
                set_weight(cg, DEFAULT)
        run_all = sum(a[0] for a in acc.values())
        wait_all = sum(a[1] for a in acc.values())
        for match, (run, wait) in sorted(acc.items()):
            print(f"{match}: the active seat's main thread ran {run / 1e9:6.1f} s, waited {wait / 1e9:6.1f} s "
                  f"({wait / max(run, 1):.2f})")
        print(f"all: ran {run_all / 1e9:.1f} s, waited {wait_all / 1e9:.1f} s ({wait_all / max(run_all, 1):.2f})",
              flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("measure", help="the active seats' run and run-queue wait, weights untouched")
    m.add_argument("seconds", type=float)
    r = sub.add_parser("run", help="weight the seat whose move it is first")
    r.add_argument("--seconds", type=float, default=None)
    r.add_argument("--active", type=int, default=500, help="cpu.weight of the playing seat's containers (500)")
    r.add_argument("--waiting", type=int, default=50, help="cpu.weight of the waiting seats' containers (50)")
    args = ap.parse_args()
    if args.cmd == "measure":
        loop(args.seconds, False, DEFAULT, DEFAULT)
    else:
        loop(args.seconds, True, args.active, args.waiting)
    return 0


if __name__ == "__main__":
    sys.exit(main())
