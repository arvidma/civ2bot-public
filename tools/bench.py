#!/usr/bin/env python3
"""A benchmark for the Strategist: fixed starting positions played for a fixed number of turns by a given copy of the
library, and the figures at the horizon compared between copies.

    tools/bench.py cases                         # the cases and what each is for
    tools/bench.py run --version V [--cases A,B] [--replicates 2] [--max 6]
                                                 # V: a deployed copy's name (arena/bulk/code/NAME; `current`), or
                                                 # `tree` for the working tree; the results go to arena/bench/V/
    tools/bench.py compare V1 V2 [V3 ...]        # a table of the cases' figures per version
    tools/bench.py show V                        # the runs of one version

A case is a save from the campaign at a turn before something went wrong (a war on an empire garrisoned for
peace, the hordes, a space race lost), or a fresh start with settings that bring the matter on quickly. The game's
chance makes every run its own, so a case is run `--replicates` times and the figures averaged; the game's score
exists only at a game's end, so the figures are the Strategist's own metrics record (its log, topic METRICS) at the
last turn played:
cities, citizens, units, advances known, gold, cities lost, and whether the seat survived.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena", "strategist")]   # the projects it imports

from civ2bot.botkit import KitTopic  # noqa: E402
from strategist.topics import Topic  # noqa: E402
from civ2arena import logstore  # noqa: E402
from civ2bot.logs import ApiTopic, Level, Stream  # noqa: E402
from bulk import STRATEGIST_GIVEN, bot_package  # noqa: E402  (tools/bulk.py: a copy's bot package)
ARENA = ROOT / "tools" / "arena.py"
CODE = ROOT / "arena" / "bulk" / "code"
BENCH = ROOT / "arena" / "bench"
PORT_BASE, PORT_STEP = 9000, 100
POLL_S = 30

#: name → how to start it (arena.py start's flags), the horizon, and what it tests
CASES: dict[str, dict] = {
    # the campaign's crises, from the save a few turns before them
    "war-at-peace": {"save": "b146-auto-t425.sav", "turns": 60, "note":
                     "38 cities garrisoned for peace; the Zulus and the Americans attack within ten turns (b146)"},
    "hordes-king": {"save": "b152-auto-t170.sav", "turns": 60, "note":
                    "raging hordes on King; Pompeii and Rome fell to landings from turn 180 (b152)"},
    "bloodlust": {"save": "b154-auto-t290.sav", "turns": 60, "note":
                  "bloodlust on a small archipelago; 14 cities down to 2 from turn 300 (b154)"},
    "democracy-riot": {"save": "b151-auto-t375.net", "people": "@1", "turns": 40, "note":
                       "a democracy of ten cities, one of them about to riot twice (b151's Babylonians)"},
    "space-race": {"save": "b148-auto-t350.net", "people": "@0", "turns": 60, "note":
                   "the Persians land on Alpha Centauri at turn 410 (b148): can we launch, or stop them?"},
    "late-blitz": {"save": "b163-auto-t420.net", "people": "@1", "turns": 50, "note":
                   "a republic of 30 cities with Riflemen in 1950; the Greeks take thirty cities in eleven turns from 441 (b163)"},
    "blitz-on": {"save": "b163-auto-t445.net", "people": "@1", "turns": 30, "note":
                 "the same, the Greeks' war already on and the first cities gone: what is held of 25 (b163)"},
    # the early game, from turn 5 of a Prince game on varied land: how fast the realm compounds (cities, citizens,
    # advances at turn 125)
    "early-a": {"save": "b131-auto-t005.net", "people": "@0", "turns": 120, "note":
                "the early game on Prince, varied land, five peoples (b131): cities, citizens and advances at turn 125"},
    "early-b": {"save": "b155-auto-t005.net", "people": "@0", "turns": 120, "note":
                "the same on another map (b155)"},
    # fresh starts (the map is the game's: run them more than once)
    "fresh-hordes": {"settings": ["--difficulty", "Prince", "--civs", "5", "--world-size", "Normal", "--land-form", "continents",
                                  "--land-mass", "normal", "--climate", "normal", "--temperature", "temperate", "--age", "middle",
                                  "--barbarians", "raging-hordes"], "turns": 150, "note":
                     "a normal start under raging hordes: expansion against landings"},
    "fresh-islands": {"settings": ["--difficulty", "Warlord", "--civs", "4", "--world-size", "Small", "--map-size", "40x25",
                                   "--land-form", "archipelago", "--land-mass", "small", "--climate", "normal", "--temperature", "temperate",
                                   "--age", "middle", "--barbarians", "roving-bands"], "turns": 150, "note":
                      "a small archipelago: settlers must be ferried"},
}

FIGURES = ("cities", "citizens", "units", "techs", "gold", "lost")


def library_of(version: str) -> str | None:
    """The copy of the library to run: None for the working tree."""
    if version == "tree":
        return None
    name = (CODE / "current").read_text().strip() if version == "current" else version
    path = CODE / name / "civ2bot"
    if not path.is_dir():
        sys.exit(f"no deployed copy {name!r} under {CODE}")
    return str(path)


def start_command(name: str, port: int, case: dict, bot: str = STRATEGIST_GIVEN) -> list[str]:
    """arena.py start for the case, the Strategist's seat given `bot`: the bot package of the copy that runs it."""
    cmd = [sys.executable, str(ARENA), "start", "--game-name", name, "--port-base", str(port), "-d",
           "--turns", str(case["turns"] + 1000)]           # the bot stops at the horizon; the referee is told a bound
    if "save" in case:
        cmd += ["--save", case["save"]]
        if case.get("people"):
            cmd += ["--people", case["people"]]
        if case["save"].lower().endswith(".net"):   # a network save with one seat of ours: the referee judges the
            cmd += ["--judged"]                       # others' turns, as the campaign's reprises do (bulk.py)
    else:
        cmd += case["settings"]
    return cmd + [bot]


def seat_log(match: str) -> list[logstore.Entry]:
    """The seat's log at INFO and above (tools/logs.py; the bench's matches have one seat)."""
    return logstore.read(logstore.Query(match, "seat1", Level.INFO))


def read_metrics(entries: list[logstore.Entry], horizon: int | None = None) -> dict | None:
    """The first and the last metrics record - the last one at the horizon (the first turn + `horizon`) where the game
    went on past it, so that versions are compared at the same turn."""
    rows = [dict(e.record.data) for e in entries if e.record.stream is Stream.BOT and e.record.about(Topic.METRICS)
            and "turn" in e.record.data]              # (a library of before STANDING and ADVISORS filed them here too)
    if not rows:
        return None
    first = rows[0]
    at = int(str(first["turn"])) + horizon if horizon else None
    last = next((r for r in rows if at is not None and int(str(r["turn"])) >= at), rows[-1])
    over = next((e.record.data for e in entries if e.record.about(KitTopic.GAME_OVER)), None)
    return {"first": first, "last": last, "score": over.get("score") if over else None,
            "destroyed": bool(over and over.get("destroyed")),
            "errors": sum(1 for e in entries if e.record.about(KitTopic.LOOP) and e.record.level >= Level.ERROR),
            "stuck": sum(1 for e in entries if e.record.about(KitTopic.STUCK))}


def run(args: argparse.Namespace) -> int:
    library = library_of(args.version)
    if args.version == "current":                    # the results are filed under the copy's own name, which stays
        args.version = (CODE / "current").read_text().strip()
    env = dict(os.environ)
    if library:
        env["CIV2BOT_LIBRARY"] = library
    else:
        env.pop("CIV2BOT_LIBRARY", None)
    out = BENCH / args.version
    out.mkdir(parents=True, exist_ok=True)
    cases = args.cases.split(",") if args.cases else list(CASES)
    if args.turns:
        for c in cases:
            CASES[c] = dict(CASES[c], turns=args.turns)
    todo = [(c, r) for c in cases for r in range(args.replicates) if not (out / f"{c}-{r}.json").exists() or args.again]
    running: dict[str, tuple[str, int, int, float]] = {}    # name → (case, replicate, slot, started)
    slots = set(range(args.max))
    while todo or running:
        for name, (case, r, slot, started) in list(running.items()):
            entries = seat_log(name)
            horizon = CASES[case]["turns"]
            turns = [t for e in entries if e.record.about(Topic.METRICS) and isinstance(t := e.record.data.get("turn"), int)]
            done = any(e.record.about(ApiTopic.RUNNER) and "done" in e.record.data
                       or e.record.about(KitTopic.GAME_OVER) for e in entries) \
                or gave_up(name) or bool(turns) and int(str(turns[-1])) - int(str(turns[0])) >= horizon
            # the watchdog gave the seat up: the game itself is gone (a crash)
            crashed = any(e.record.about(KitTopic.STUCK) and e.record.data.get("step") == 5 for e in entries)
            if done or crashed or time.time() - started > args.hours * 3600:
                figures = read_metrics(entries, horizon)
                record = {"case": case, "replicate": r, "version": args.version, "started": started,
                          "ended": time.time(), "timed_out": not (done or crashed), "crashed": crashed,
                          "metrics": figures, "note": CASES[case]["note"]}
                (out / f"{case}-{r}.json").write_text(json.dumps(record, indent=1))
                subprocess.call([sys.executable, str(ARENA), "down", "--game-name", name], cwd=ROOT,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print(f"{time.strftime('%H:%M:%S')} {name}: {'done' if done else 'crashed' if crashed else 'timed out'} "
                      f"{summary(figures)}", flush=True)
                slots.add(slot)
                del running[name]
        while todo and slots:
            case, r = todo.pop(0)
            slot = min(slots)
            slots.remove(slot)
            name = f"{args.tag}{case.replace('-', '')[:14]}{r}"   # a match's name: a letter and up to 15 letters or digits
            cmd = start_command(name, args.port_base + PORT_STEP * slot, CASES[case],
                                str(bot_package(Path(library).parent)) if library else STRATEGIST_GIVEN)
            with open(out / f"{case}-{r}.start.log", "w") as f:
                code = subprocess.call(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT, env=env)
            if code != 0:
                print(f"{name}: start failed ({code}); see {out / f'{case}-{r}.start.log'}", flush=True)
                slots.add(slot)
                (out / f"{case}-{r}.json").write_text(json.dumps({"case": case, "replicate": r, "version": args.version,
                                                                   "failed": code}))
                continue
            running[name] = (case, r, slot, time.time())
            print(f"{time.strftime('%H:%M:%S')} {name}: started on :{args.port_base + PORT_STEP * slot} "
                  f"({CASES[case]['turns']} turns, {args.version})", flush=True)
        if running:
            time.sleep(POLL_S)
    return 0


def gave_up(match: str) -> bool:
    """The seat's bot gave up (its heartbeat says so: an error that did not go away, or the game gone)."""
    try:
        return json.loads((ROOT / "arena" / f"{match}-seat1" / "heartbeat.json").read_text()).get("doing") == "gave up"
    except (OSError, ValueError):
        return False


def summary(figures: dict | None) -> str:
    if not figures:
        return "no metrics"
    last = figures["last"]
    return (f"t{last['turn']}: {last['cities']} cities, {last['citizens']} citizens, {last['units']} units, "
            f"{last['techs']} techs, {last['gold']} gold, {last['lost']} lost"
            + (f", score {figures['score']}" if figures.get("score") is not None else "")
            + (", destroyed" if figures.get("destroyed") else ""))


def load(version: str) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for f in sorted((BENCH / version).glob("*.json")):
        record = json.loads(f.read_text())
        if record.get("metrics") and not record.get("crashed"):     # a game that crashed says nothing of the version
            found.setdefault(record["case"], []).append(record)
    return found


def compare(args: argparse.Namespace) -> int:
    versions = args.versions
    data = {v: load(v) for v in versions}
    cases = [c for c in CASES if any(c in data[v] for v in versions)]
    width = max(len(c) for c in cases) if cases else 10
    print(f"{'case':<{width}}  {'version':<28} n  " + "  ".join(f"{f:>8}" for f in FIGURES) + "  survived")
    for case in cases:
        for v in versions:
            runs = data[v].get(case, [])
            if not runs:
                continue
            means = {f: statistics.mean(r["metrics"]["last"][f] for r in runs) for f in FIGURES}
            survived = sum(1 for r in runs if not r["metrics"].get("destroyed")) / len(runs)
            print(f"{case:<{width}}  {v:<28} {len(runs)}  " + "  ".join(f"{means[f]:>8.1f}" for f in FIGURES)
                  + f"  {survived:>5.0%}")
    return 0


def show(args: argparse.Namespace) -> int:
    for case, runs in load(args.version).items():
        for r in runs:
            print(f"{case}-{r['replicate']}: {summary(r['metrics'])}" + (" (timed out)" if r.get("timed_out") else ""))
    return 0


def cases(_: argparse.Namespace) -> int:
    for name, c in CASES.items():
        print(f"{name:<16} {c['turns']:>4} turns  {c['note']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    r.add_argument("--version", required=True, help="a deployed copy's name, `current`, or `tree`")
    r.add_argument("--cases", help="comma-separated; all by default")
    r.add_argument("--replicates", type=int, default=2)
    r.add_argument("--max", type=int, default=6, help="matches at once")
    r.add_argument("--hours", type=float, default=4.0, help="a run is cut off after this long")
    r.add_argument("--again", action="store_true", help="run cases that have results already")
    r.add_argument("--turns", type=int, help="play this many turns instead of the cases' own (a smoke test)")
    r.add_argument("--tag", default="x", help="a letter that begins the matches' names (two runs at once need two)")
    r.add_argument("--port-base", type=int, default=PORT_BASE, help="the first match's ports (a step of 100 per slot)")
    r.set_defaults(func=run)
    c = sub.add_parser("compare")
    c.add_argument("versions", nargs="+")
    c.set_defaults(func=compare)
    s = sub.add_parser("show")
    s.add_argument("version")
    s.set_defaults(func=show)
    sub.add_parser("cases").set_defaults(func=cases)
    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
