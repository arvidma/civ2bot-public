#!/usr/bin/env python3
"""What the matches and the API test have exercised, against everything there is.

  tools/coverage.py                  every record under arena/coverage/ (matches and the API test)
  tools/coverage.py DIR...           the records under these directories
  tools/coverage.py --missing        also list every public function and dialog never exercised
  tools/coverage.py --json FILE      write the whole comparison as JSON

The records are written by the library itself when CIV2BOT_COVERAGE names a directory (civ2bot/coverage.py): the
arena sets it for every bot and the referee, `tools/api_test.py --coverage` for the API test. "Everything there is"
is every public function and method of civ2bot outside dev/ and bots/, and every section of the game's GAME.TXT.
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import json
import pkgutil
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

import civ2bot                                   # noqa: E402
from civ2bot.coverage import api_name            # noqa: E402

from civ2bot.dev.host import game_file        # noqa: E402

GAME_TXT = game_file(ROOT / "resources/civ2mpg", "GAME.TXT")
#: sections no match can show: the Cheat menu and the editors (refused by the bot server; the map editor's analysis
#: and seed and its earth's shape - neither Flat World nor a premade world asks it -, the scenario's name, a unit's
#: damage, a king's last contacts, the events' actions and the units' abilities), play by e-mail, the hotseat,
#: the music and CD-ROM questions, the dial-up and IPX network, the simultaneous moves nobody can choose, and the
#: game's own failures to start
OUT_OF_PLAY = re.compile(r"^(EDIT|PBEM|EMAIL|PICKMUSIC|NOPICKMUSIC|CDROM|CODECNOTFOUND|HOTSEAT|COUNCILCHEAT|REALLYCHEAT"
                         r"|WONDERMOVIECHEAT|PASSWORDNOCHEAT|CITYEDIT|UNITEDIT|SETCITY|SETHOMECITY|DELETEITEM|COPYCITY"
                         r"|MAPSAVED|MAPYES|MAPNO|IPADDRESS|IPVERIFY|IPOFGAME|NOMODEMS|ELVISERR|VFWNOTREGISTERED"
                         r"|LOWMEMORY|DATAPATHFAIL|BADEVENTSFILE|WRONGVERSION|WRONGXDAEMONVERSION|TRIGGERS|SIMULTUT"
                         r"|FAILEDTOLOAD|LOADBADSAVE|LOADOLDSAVE|LOADNOTSAVE|LOADNEWSAVE|SCREWYSAVE|STOPDRAGGING"
                         r"|NEWCREDITS)|^(ANALYZEOK|RESEED|ADDCITY|SCENNAME|SCENOK|UNITHITPOINTS|LASTCONTACT|ACTIONS|ABILITIES|FLATEARTH)$")
#: sections the game replaced by windows of its own drawing, and the title each such window starts with: the advisors'
#: reports and the tax rates. A section counts as shown when its window was.
DRAWN = {"REPORTSCIENCE": "SCIENCE ADVISOR", "REPORTTRADE": "TRADE ADVISOR", "REPORTWONDER": "WONDERS OF",
         "REPORTATTITUDE": "ATTITUDE ADVISOR", "REPORTCITY": "CITY STATUS",
         "REPORTINTELL": "FOREIGN MINISTER - Intelligence Report",
         "CHANGETAX": "How Shall We Distribute The Wealth", "CHANGELUX": "How Shall We Distribute The Wealth"}
#: sections nothing in the game shows: placeholders ("Feature not yet implemented", "Insert end of game graphic
#: sequence here")
UNUSED = {"FEATURE", "INSERTHERE"}
#: shown only with Game Options' "Tutorial help." on, which every bot turns off (botkit QUIET_OPTIONS): the tutorial's
#: boxes ("Civ Tutorial: ..."). The rules explained ("Civ Rules: ...") come with the option off too.
HELP_TITLE = re.compile(r"^Civ Tutorial:")
DEFAULT = ROOT / "arena/coverage"


def api_functions() -> set[str]:
    """Every public function and method of the API, named as the records name them (`module:qualname`)."""
    found: set[str] = set()

    def add(obj: object) -> None:
        code = getattr(obj, "__code__", None)
        if code is not None:
            name = api_name(code.co_filename, code.co_qualname)
            if name is not None:
                found.add(name)

    for info in pkgutil.walk_packages(civ2bot.__path__, "civ2bot."):
        if info.name.split(".")[1] in ("dev", "bots", "__main__"):
            continue
        module = importlib.import_module(info.name)
        for _, obj in inspect.getmembers(module):
            if getattr(obj, "__module__", None) != module.__name__:
                continue
            if inspect.isfunction(obj):
                add(obj)
            elif inspect.isclass(obj) and not getattr(obj, "_is_protocol", False):   # a Protocol's members are never run
                for member in vars(obj).values():
                    if isinstance(member, (staticmethod, classmethod)):
                        member = member.__func__
                    if isinstance(member, property):
                        for f in (member.fget, member.fset):
                            add(f)
                    else:
                        add(member)
    return found


def game_dialogs() -> dict[str, str]:
    """Every dialog of GAME.TXT and its title: a section (`@NAME` on a line of its own) with a title or a width of its
    own. The sections without are lists and texts another dialog or screen takes in (PILLAGEMENU, the victory screens'
    CENTAURI texts), never shown as dialogs of their own."""
    text = GAME_TXT.read_text(encoding="cp1252", errors="replace").replace("\r", "")
    parts = re.split(r"^@([A-Z0-9_]+)\s*$", text, flags=re.M)
    found: dict[str, str] = {}
    for name, body in zip(parts[1::2], parts[2::2]):
        if name != "END" and ("@title" in body or "@width" in body):
            title = re.search(r"^@title=(.*)$", body, flags=re.M)
            found[name] = title.group(1).strip() if title else ""
    return found


def records(dirs: list[Path]) -> tuple[set[str], set[str], set[str], int]:
    functions: set[str] = set()
    dialogs: set[str] = set()
    windows: set[str] = set()
    n = 0
    for d in dirs:
        for f in sorted(d.rglob("*.json")):
            try:
                data = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            functions |= set(data.get("functions", ()))
            dialogs |= set(data.get("dialogs", ()))
            windows |= set(data.get("windows", ()))
            n += 1
    return functions, dialogs, windows, n


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="*", type=Path, default=[DEFAULT])
    ap.add_argument("--missing", action="store_true", help="list what was never exercised")
    ap.add_argument("--json", type=Path, metavar="FILE")
    args = ap.parse_args()

    called, shown, windows, n = records(args.dirs)
    if n == 0:
        print(f"no records under {', '.join(map(str, args.dirs))}")
        return 1
    every_function = api_functions()
    titles = game_dialogs() if GAME_TXT.exists() else {}
    every_dialog = set(titles)
    shown = shown | {name for name, title in DRAWN.items() if any(w.startswith(title) for w in windows)}

    by_module: dict[str, list[str]] = defaultdict(list)
    for name in every_function:
        by_module[name.split(":")[0]].append(name)
    print(f"{n} records\n")
    print(f"{'module':<22} {'called':>7} {'of':>5}")
    for module in sorted(by_module):
        names = by_module[module]
        hit = sum(1 for x in names if x in called)
        print(f"{module:<22} {hit:>7} {len(names):>5}  {100 * hit // len(names):>3} %")
    hit_f = len(every_function & called)
    print(f"{'API in all':<22} {hit_f:>7} {len(every_function):>5}  {100 * hit_f // max(1, len(every_function)):>3} %")
    hit_d = len(every_dialog & shown)
    help_only = {d for d in every_dialog if HELP_TITLE.match(titles[d])}
    in_play = {d for d in every_dialog if not OUT_OF_PLAY.match(d)} - UNUSED - help_only
    hit_p = len(in_play & shown)
    hit_h = len(help_only & shown)
    print(f"\ndialogs of GAME.TXT shown: {hit_p} of the {len(in_play)} a match can show ({100 * hit_p // max(1, len(in_play))} %);"
          f" {hit_h} of the {len(help_only)} shown only with Tutorial help on; {hit_d} of all {len(every_dialog)}")
    drawn = sorted(w for w in windows if not any(w.startswith(t) for t in DRAWN.values()))
    print(f"windows of the game's own drawing: {len(windows)} titles"
          + (f" (besides the reports: {', '.join(drawn[:20])}{' ...' if len(drawn) > 20 else ''})" if drawn else ""))
    elsewhere = sorted(shown - every_dialog)
    if elsewhere:
        print(f"dialogs from other files: {', '.join(elsewhere)}")
    if args.missing:
        print("\nfunctions never called:")
        for module in sorted(by_module):
            missing = sorted(x.split(":")[1] for x in by_module[module] if x not in called)
            if missing:
                print(f"  {module}: {', '.join(missing)}")
        print("\ndialogs a match can show, never shown:\n  " + " ".join(sorted(in_play - shown)))
        print("\ndialogs of Tutorial help, never shown:\n  " + " ".join(sorted(help_only - shown)))
    if args.json:
        args.json.write_text(json.dumps({
            "records": n,
            "functions": {"called": sorted(every_function & called), "missing": sorted(every_function - called)},
            "dialogs": {"shown": sorted(every_dialog & shown), "missing": sorted(in_play - shown),
                        "help_only": sorted(help_only), "out_of_play": sorted(every_dialog - in_play - help_only),
                        "other": elsewhere},
            "windows": sorted(windows),
        }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
