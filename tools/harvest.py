#!/usr/bin/env python3
"""What the matches ran into, gathered from every seat's log and grouped: the edge cases in the API to look at.

  tools/harvest.py                 every match's log: the seats', the referee's, the supervisor's (arena/logs/, tools/logs.py)
  tools/harvest.py --new           only what has not been seen by an earlier harvest
  tools/harvest.py --all           also the untyped decisions and waits seen only once
  tools/harvest.py --json FILE     the whole harvest as JSON

Four kinds of finding, each grouped by a signature in which numbers, names in quotes and positions are blanked:

  error     a bot's "unexpected error" (the kit's LOOP, ERROR): the exception and the innermost frame in civ2bot
  silent    a bot that has written nothing for ten minutes (the runner's stack dump, API WATCHDOG): where it is held up
  wait      a Civ2Error the bot waited out (the kit's LOOP, "waiting: ..."): the state changed between reading and acting
  untyped   a decision the bot answered that the API hands out without a typed event (the kit's ANSWERS, typed false):
            a GAME.TXT topic worth a type
  match     the referee's stall reports and failures, the supervisor's revivals and resumptions

For each: how often, in how many matches, the first time (match, seat, turn) and the referee's save nearest before it
(saves/NAME-auto-tNNN), from which the situation can be played again. The signatures seen are remembered in
arena/bulk/signatures.json with the time they first were: `--new` shows only those since the previous harvest.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena")]   # the projects it imports

from civ2bot.botkit import KitTopic  # noqa: E402
from civ2arena import logstore  # noqa: E402
from civ2bot.logs import ApiTopic, Level  # noqa: E402
from civ2bot.referee import Rejoin, RefereeTopic  # noqa: E402

ARENA = ROOT / "arena"
BULK = ARENA / "bulk"
SAVES = ROOT / "saves"
SEEN = BULK / "signatures.json"

FRAME = re.compile(r'File "(.+?)", line (\d+), in (\S+)')


@dataclass
class Finding:
    kind: str
    signature: str
    count: int = 0
    matches: set[str] = field(default_factory=set)
    first: tuple[str, int, int | None, str] | None = None    # match, seat, turn, the log line's time
    example: str = ""

    def add(self, match: str, seat: int, turn: int | None, stamp: str, example: str) -> None:
        self.count += 1
        self.matches.add(match)
        if self.first is None:
            self.first, self.example = (match, seat, turn, stamp), example


def blank(text: str) -> str:
    """The signature of a message: what varies from one occurrence to the next blanked out."""
    text = re.sub(r"'[^']*'|\"[^\"]*\"", "'…'", text)
    text = re.sub(r"\(\d+, ?\d+\)|\(\d+,\d+\)", "(x,y)", text)
    text = re.sub(r"0x[0-9a-fA-F]+", "0x…", text)
    text = re.sub(r"\d+(\.\d+)?", "N", text)
    return text.strip()[:200]


def where(frames: list[tuple[str, str, str]]) -> str:
    """The innermost frame in the library or the Strategist (in the sandbox its package is /bot/strategist/; an older
    copy's was civ2bot/bots/strategist/), else in the bot."""
    for wants in (("/civ2bot/", "/bot/strategist/"), ("/bots/", "/bot/")):
        for path, line, fn in reversed(frames):
            if any(want in path for want in wants) and "/dev/" not in path:
                short = path.split("/python/")[-1].split("/bots/")[-1].split("/bot/")[-1]
                return f"{short}:{fn}"
    return "?"


READERS = ("/raw.py", "/view.py", "/world.py")   # modules that only read the game's state


def read_seat_log(match: str, seat: int, entries: list[logstore.Entry], found: dict) -> None:
    for e in entries:
        r = e.record
        stamp = time.strftime("%H:%M:%S", time.localtime(r.time))
        stacks = r.data.get("stacks")
        if r.about(ApiTopic.WATCHDOG) and isinstance(stacks, str):
            # the runner's faulthandler dump: the bot has written nothing for its SILENT_DUMP - held up, not slow; the
            # innermost frame of the main thread (the last thread dumped) says where
            main = stacks.split("Thread ")[-1]
            frames = re.findall(r'File "(.+?)", line (\d+) in (\S+)', main)[::-1]   # most recent call first there
            caller = [f for f in frames if not f[0].endswith("/client.py")]    # who waits, not the socket read
            # a read of the game's state is not where anyone waits: named by who reads (the bot's loop waiting for a
            # turn that does not come reads the clock between waits - its game hung, not the bot: b011 seat 3)
            while len(caller) > 1 and caller[-1][0].endswith(READERS):          # outermost first
                caller = caller[:-1]
            # whatever the waiting loops read while they wait is their way of waiting (the situation, the active unit):
            # named by the loop - held up in turn.py:wait is a turn of the others that is long, not a new place
            loop = next((k for k, f in enumerate(caller)
                         if (f[0].endswith("/turn.py") and f[2] == "wait") or (f[0].endswith("/botkit.py") and f[2] == "play"
                                                                               and k == len(caller) - 1)), None)
            if loop is not None and all(f[0].endswith(READERS + ("/player.py", "/turn.py")) for f in caller[loop + 1:]):
                caller = caller[:loop + 1]
            get(found, "silent", f"held up in {where(caller)}").add(match, seat, r.turn, stamp,
                                                                     "\n".join(stacks.splitlines()[-12:]))
        elif r.about(KitTopic.LOOP) and r.level >= Level.ERROR and isinstance(r.data.get("traceback"), str):
            tb = str(r.data["traceback"]).splitlines()
            frames = FRAME.findall("\n".join(tb))
            last = next((x.strip() for x in reversed(tb) if x.strip()), "?")
            get(found, "error", f"{blank(last)} @ {where(frames)}").add(match, seat, r.turn, stamp, "\n".join(tb[-14:]))
        elif r.about(KitTopic.LOOP) and r.text.startswith("waiting: "):
            get(found, "wait", blank(r.text.removeprefix("waiting: "))).add(match, seat, r.turn, stamp, r.text)
        elif r.about(KitTopic.ANSWERS) and r.data.get("typed") is False:
            get(found, "untyped", str(r.data.get("section"))).add(match, seat, r.turn, stamp, r.text)


def read_match_log(match: str, source: str, entries: list[logstore.Entry], found: dict) -> None:
    """The referee's and the supervisor's records: the stall reports with every seat's state, and what went wrong
    (WARNING and graver; a seat that lost the host and is joined again is routine)."""
    for e in entries:
        r = e.record
        stamp = time.strftime("%H:%M:%S", time.localtime(r.time))
        if r.about(RefereeTopic.STALL):
            seats = r.data.get("seats")
            detail = " | ".join(f"attention={x.get('attention')} dialog={x.get('dialog')} windows={x.get('windows')}"
                                for x in seats if isinstance(x, dict)) if isinstance(seats, list) else ""
            get(found, "match", "stall: " + blank(detail)).add(match, 0, r.turn, stamp, r.text)
        elif r.level >= Level.WARNING and not (r.about(RefereeTopic.REJOIN)
                                                and r.data.get("why") in (Rejoin.LOST.name, Rejoin.PLAYING.name)):
            get(found, "match", f"{source}: {blank(r.text)}").add(match, 0, r.turn, stamp, r.text)


def get(found: dict, kind: str, sig: str) -> Finding:
    key = (kind, sig)
    if key not in found:
        found[key] = Finding(kind, sig)
    return found[key]


def nearest_save(match: str, turn: int | None) -> str | None:
    if turn is None or match == "-":
        return None
    best = None
    for p in SAVES.glob(f"{match}-auto-t*.*"):
        m = re.search(r"auto-t(\d+)", p.name)
        if m and int(m.group(1)) <= turn and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), p.name)
    return best[1] if best else None


def harvest() -> dict:
    found: dict = {}
    for match in logstore.matches():
        for source in logstore.sources(match):
            if source.startswith("seat"):
                entries = logstore.read(logstore.Query(match, source, Level.INFO))
                read_seat_log(match, int(source.removeprefix("seat")), entries, found)
            elif source in ("referee", "supervisor"):
                entries = logstore.read(logstore.Query(match, source, Level.INFO))
                read_match_log(match, source, entries, found)
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", metavar="FILE")
    args = ap.parse_args()
    found = harvest()
    try:
        seen = json.loads(SEEN.read_text())
    except (OSError, ValueError):
        seen = {}
    now = time.strftime("%Y-%m-%d %H:%M")
    for (kind, sig) in found:
        seen.setdefault(f"{kind}|{sig}", now)
    last = max((t for t in seen.values() if t != now), default="")
    BULK.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, indent=1, ensure_ascii=False))

    rows = []
    for f in sorted(found.values(), key=lambda f: ("error silent wait untyped match".split().index(f.kind), -f.count)):
        new = seen[f"{f.kind}|{f.signature}"] == now and bool(last)
        if args.new and not new:
            continue
        if not args.all and f.kind in ("wait", "untyped") and f.count < 2 and not new:
            continue
        match, seat, turn, stamp = f.first or ("-", 0, None, "")
        rows.append({"kind": f.kind, "signature": f.signature, "count": f.count, "matches": sorted(f.matches),
                     "first": {"match": match, "seat": seat, "turn": turn, "time": stamp},
                     "save": nearest_save(match, turn), "new": new, "example": f.example})
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    kind = None
    for r in rows:
        if r["kind"] != kind:
            kind = r["kind"]
            print(f"\n== {kind}")
        first = r["first"]
        at = f"{first['match']} seat {first['seat']} t{first['turn']}" + (f" ({r['save']})" if r["save"] else "")
        print(f"{'NEW ' if r['new'] else ''}{r['kind']:7} {r['count']:4}× {len(r['matches']):2} match(es)  {r['signature']}")
        print(f"          first: {at}")
        if kind in ("error", "silent"):
            print("          " + r["example"].replace("\n", "\n          "))
    if not rows:
        print("nothing found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
