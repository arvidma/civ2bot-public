#!/usr/bin/env python3
"""Test fixtures made with the game's own Cheat menu in the dev instance, each from a fixture before it.

  tools/fixture.py NAME       build tools/fixtures/NAME.sav (restarts the dev instance in debug mode)
  tools/fixture.py --list     the recipes

A recipe is the steps a player in cheat mode would take (civ2bot.dev.cheat), and the fixture is what the API test
then plays from. Fixture building only, never play: the Cheat menu is offered in a debug instance alone.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from civ2bot import Civ2Client, Player            # noqa: E402
from civ2bot.dev.cheat import Cheat, export        # noqa: E402
from civ2bot.world import Government, Position     # noqa: E402

PORT = 4940
Recipe = Callable[[Player, Cheat], None]
RECIPES: dict[str, tuple[str, str, Recipe]] = {}


def recipe(name: str, base: str, what: str) -> Callable[[Recipe], Recipe]:
    def deco(fn: Recipe) -> Recipe:
        RECIPES[name] = (base, what, fn)
        return fn
    return deco


@recipe("senate", "airdefence.sav", "the Spanish a Democracy at peace with the Japanese, whose Phalanx stands two "
        "tiles from Toledo's fighter")
def senate(p: Player, cheat: Cheat) -> None:
    cheat.force_government("Spanish", Government.DEMOCRACY)
    cheat.treaty("Spanish", "Japanese", contact=True, war=False, cease_fire=False, peace=True)


@recipe("duel", "airdefence.sav", "for two seats of our own (the Spanish and the Japanese): a Spanish cruise missile "
        "in Toledo aimed at a Japanese Phalanx south-west of Kyoto, a Spanish diplomat beside Kyoto, a Japanese "
        "fighter in Osaka for a Spanish bomber to meet")
def duel(p: Player, cheat: Cheat) -> None:
    from civ2bot.world import Position
    cheat.create_unit("Cruise Msl.", Position(17, 23), "Spanish")         # Toledo
    cheat.create_unit("Diplomat", Position(13, 23), "Spanish")            # east of Kyoto (11,23)
    cheat.create_unit("Phalanx", Position(10, 24), "Japanese")            # south-west of Kyoto, in the open
    cheat.create_unit("Fighter", Position(4, 20), "Japanese")             # Osaka


@recipe("landing", "gs-auto-t105.sav", "long run G's gs match at turn 105 (the Romans: nine cities, factories, a ship "
        "begun, the race open): 30000 gold, and the Spanish - whose ship would land first - gone (Kill Civilization)")
def landing(p: Player, cheat: Cheat) -> None:
    cheat.set_gold("Roman", 30000)
    cheat.kill("Spanish")


@recipe("stacked", "senior.sav", "a Japanese Phalanx created onto the Japanese Settlers at (20,24) beside Toledo - a "
        "stack in the open, its top the Phalanx - and another Phalanx alone at (19,25)")
def stacked(p: Player, cheat: Cheat) -> None:
    cheat.create_unit("Phalanx", Position(20, 24), "Japanese")
    cheat.create_unit("Phalanx", Position(19, 25), "Japanese")


@recipe("afield", "senior.sav", "the Spanish a Republic, two Legions of Toledo's in the field beside it: the Happy panel's "
        "unit row makes one citizen unhappy (a republic's first unit out makes no one unhappy)")
def afield(p: Player, cheat: Cheat) -> None:
    cheat.force_government("Spanish", Government.REPUBLIC)
    cheat.create_unit("Legion", Position(18, 24), "Spanish")             # Create Unit homes it in the nearest city
    cheat.create_unit("Legion", Position(16, 24), "Spanish")


@recipe("lab-city", "senior.sav", "the combat lab's unwalled city (tools/combat_lab.py): Kyoto (plains, no river, no "
        "walls) holding three veteran Japanese Phalanx alone, at war with the Spanish, whose 24 Horsemen stand beside "
        "it at (12,22)")
def lab_city(p: Player, cheat: Cheat) -> None:
    kyoto = Position(11, 23)
    cheat.treaty("Spanish", "Japanese", contact=True, cease_fire=False, peace=False, war=True)
    cheat.destroy_units(kyoto)
    for _ in range(3):
        cheat.create_unit("Phalanx", kyoto, "Japanese", veteran=True)
    for _ in range(24):
        cheat.create_unit("Horsemen", Position(12, 22), "Spanish")


@recipe("lab-city-fortified", "senior.sav", "the combat lab's unwalled city with one defender dug in: Kyoto (plains, no "
        "river, no walls) holding one veteran Japanese Phalanx, fortified (Edit Unit), at war with the Spanish, whose "
        "24 Horsemen stand beside it at (12,22)")
def lab_city_fortified(p: Player, cheat: Cheat) -> None:
    kyoto = Position(11, 23)
    cheat.treaty("Spanish", "Japanese", contact=True, cease_fire=False, peace=False, war=True)
    cheat.destroy_units(kyoto)
    cheat.create_unit("Phalanx", kyoto, "Japanese", veteran=True)
    cheat.edit_unit(kyoto, "Fortify/Unfortify")
    if [u.orders for u in p._raw.units() if (u.x, u.y) == (kyoto.x, kyoto.y)] != [2]:
        raise RuntimeError("the Phalanx in Kyoto is not fortified")
    for _ in range(24):
        cheat.create_unit("Horsemen", Position(12, 22), "Spanish")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", nargs="?")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list or not args.name:
        for name, (base, what, _) in RECIPES.items():
            print(f"{name:12} from {base}: {what}")
        return 0
    base, _, build = RECIPES[args.name]
    source = ROOT / "saves" / base
    if not (ROOT / "tools/fixtures" / base).exists() and source.exists():      # a match's save: into the game directory
        from civ2bot.dev.host import ENGINE
        subprocess.check_call([ENGINE, "cp", str(source), f"civ2-dev:/home/civ/civ2/{base}"])
        subprocess.check_call([ENGINE, "exec", "-u", "root", "civ2-dev", "chown", "civ:civ", f"/home/civ/civ2/{base}"])
    subprocess.check_call([sys.executable, str(ROOT / "tools/quick.py"), "--no-build", "--debug", base])
    p = Player(Civ2Client("127.0.0.1", PORT))
    cheat = Cheat(p)
    cheat.clear()
    cheat.on()
    build(p, cheat)
    cheat.off()
    cheat.clear()
    if p.viewing_pieces():
        p.turn.resume_moving()
    out = ROOT / "tools/fixtures" / f"{args.name}.sav"
    export(p, out.name, out)
    print(f"{out.relative_to(ROOT)}: {RECIPES[args.name][1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
