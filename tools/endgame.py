#!/usr/bin/env python3
"""A start for end-game experiments: a new world in which every civilization knows every advance and is rich.

  tools/endgame.py                                  → tools/fixtures/endgame.sav
  tools/endgame.py --civs 7 --gold 30000 --land-form Continents --world-size Small --difficulty King --out FILE

Built in the dev instance (tools/quick.py --debug --menu) with the game's own Cheat menu, which only a debug instance
offers - fixture building, never play: a new single-player game with the world asked for, then for every
civilization Cheat → Edit Technologies → Give/Take All and Cheat → Change Money, cheat mode off again, and the game
saved. A network game can be hosted from the .sav (tools/arena.py start --save endgame.sav BOT BOT ...): the seats
take civilizations from it as from any save.

The game knows cheat mode was used (it says so in the score) - an end-game start is an experiment, not a judged match.
Give All also marks the rulebook's eleven empty slots as known ("Extra Advance 1..7", "User Def Tech A..C"), which the
editor does not list and so cannot take back: the Science Advisor shows them. They do nothing and nothing needs them.
Future Technology stays to be researched.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))

from civ2bot import Civ2Client, Dialog, Player         # noqa: E402
from civ2bot.dev.host import ENGINE                     # noqa: E402
from civ2bot.lobby import Difficulty, GameSetup, LandForm, LandMass, WorldSize   # noqa: E402

DEV, PORT, GAME_DIR = "civ2-dev", 4940, "/home/civ/civ2"
MAX_GOLD = 30000                                         # the treasury's field takes no more


def cheat(c: Civ2Client, label: str) -> None:
    """A Cheat menu item by its label (the bot server offers the menu only in a debug instance)."""
    item = next((m for m in c.menu() if m["text"].replace("&", "").split("|")[0] == label), None)
    if item is None or not item["enabled"]:
        raise SystemExit(f"the Cheat menu does not offer {label!r} (is the instance in debug mode?)")
    c.command(item["id"])
    time.sleep(0.6)


def dialog(p: Player, section: str, timeout: float = 5) -> Dialog:
    end = time.time() + timeout
    while time.time() < end:
        d = p.dialog()
        if d is not None and d.section == section:
            return d
        time.sleep(0.1)
    raise SystemExit(f"expected the dialog {section}, got {p.dialog()}")


def peoples(p: Player, c: Civ2Client) -> list[str]:
    cheat(c, "Edit Technologies")
    pick = dialog(p, "PICKPLAYER")
    p.answer(button="Cancel")
    time.sleep(0.4)
    return list(pick.options)


def give_all_advances(p: Player, c: Civ2Client, people: str) -> int:
    cheat(c, "Edit Technologies")
    dialog(p, "PICKPLAYER")
    p.answer(option=people, button="OK")
    listing = dialog(p, "EDITTECH")
    if sum(o.rstrip().endswith("*") for o in listing.options) < len(listing.options) - 1:
        p.answer(button="Give/Take All")                # a toggle: pressed only when not all are known
        dialog(p, "GAVETECH")
        p.answer(button="OK")
        listing = dialog(p, "EDITTECH")
    known = sum(o.rstrip().endswith("*") for o in listing.options)
    p.answer(button="Cancel")                           # OK would toggle the highlighted advance
    time.sleep(0.4)
    return known


def set_gold(p: Player, c: Civ2Client, people: str, gold: int) -> None:
    cheat(c, "Change Money")
    dialog(p, "PICKPLAYER")
    p.answer(option=people, button="OK")
    dialog(p, "MONEY")
    p.answer(text=str(gold), button="OK")
    time.sleep(0.4)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--civs", type=int, default=7, help="civilizations in all (3-7)")
    ap.add_argument("--gold", type=int, default=MAX_GOLD, help=f"every treasury (at most {MAX_GOLD})")
    ap.add_argument("--world-size", default="Small", choices=[w.value for w in WorldSize])
    ap.add_argument("--land-mass", default="Small", choices=[m.value for m in LandMass])
    ap.add_argument("--land-form", default="Continents", choices=[f.value for f in LandForm])
    ap.add_argument("--difficulty", default="King", choices=[d.value for d in Difficulty])
    ap.add_argument("--out", type=Path, default=ROOT / "tools/fixtures/endgame.sav")
    args = ap.parse_args()
    if not 0 <= args.gold <= MAX_GOLD:
        ap.error(f"--gold must be 0-{MAX_GOLD}")

    subprocess.check_call([sys.executable, str(ROOT / "tools/quick.py"), "--debug", "--menu"])
    c = Civ2Client("127.0.0.1", PORT)
    p = Player(c)
    setup = GameSetup(world_size=WorldSize(args.world_size), difficulty=Difficulty(args.difficulty),
                      competition=args.civs, land_mass=LandMass(args.land_mass), land_form=LandForm(args.land_form))
    p.lobby.new_game(setup)
    for _ in range(5):                                            # "In the Beginning ..." and what follows it
        d = p.dialog()
        if d is None:
            break
        p.answer(button=d.buttons[0])
        time.sleep(0.4)

    cheat(c, "Toggle Cheat Mode")
    dialog(p, "REALLYCHEAT")
    p.answer(option="Yes", button="OK")
    time.sleep(0.4)
    for people in peoples(p, c):
        known = give_all_advances(p, c, people)
        set_gold(p, c, people, args.gold)
        print(f"{people}: {known} advances known, {args.gold} gold")
    cheat(c, "Toggle Cheat Mode")                                 # off again: the bots see the game's own menus
    if p.dialog() is not None:
        p.answer(button=p.dialog().buttons[0])                    # type: ignore[union-attr]

    name = args.out.name
    p.save_game(name)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.check_call([ENGINE, "cp", f"{DEV}:{GAME_DIR}/{name}", str(args.out)])
    game = p.view.game()
    print(f"{args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}: turn {game.turn}, "
          f"{args.civs} civilizations, every advance, {args.gold} gold each")
    return 0


if __name__ == "__main__":
    sys.exit(main())
