"""python -m civ2bot [--host H] [--port P] [--rules RULES.TXT] [--map]

Shows the game as the human player in the instance sees it (PlayerView).
--raw instead dumps the whole internal state – for development only.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

from . import Civ2Client, PlayerView
from .client import DEFAULT_PORT
from .raw import Game, RawState
from .rules import improvement_names, unit_names
from .view import GameInfo


def main() -> None:
    ap = argparse.ArgumentParser(prog="civ2bot")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--rules", type=Path, help="RULES.TXT for names of unit types etc.")
    ap.add_argument("--map", action="store_true", help="draw the known map as ASCII")
    ap.add_argument("--raw", action="store_true", help="DEBUG: unfiltered internal state for all civilizations")
    args = ap.parse_args()

    unames = unit_names(args.rules) if args.rules else []
    inames = improvement_names(args.rules) if args.rules else []
    uname: Callable[[int], str] = lambda t: unames[t] if t < len(unames) else f"type{t}"

    with Civ2Client(args.host, args.port) as c:
        print("server:", c.ping())
        if args.raw:
            raw = RawState(c)
            g: Game | GameInfo
            g = raw.game()
            print(f"RAW DATA (debug) – turn {g.turn}, {g.year_text}; units {g.total_units}, cities {g.total_cities}")
            for v in raw.civs():
                print(f"  civ {v.index}: gold {v.gold}, {v.government_name}, advances {v.techs}, "
                      f"{len(raw.units(owner=v.index))} units, {len(raw.cities(owner=v.index))} cities")
            return

        pv = PlayerView(c)
        g, me = pv.game(), pv.me()
        print(f"turn {g.turn}, {g.year_text}; I am civ {g.my_civ}: gold {me.gold}, {me.government_name}, "
              f"tax/science {me.tax_rate * 10}/{me.science_rate * 10} %, advances {me.techs}")

        print("\nMy cities:")
        for ct in pv.my_cities():
            b = ct.building
            what = uname(b) if b >= 0 else (inames[-b] if -b < len(inames) else f"improvement{-b}")
            print(f"  {ct.name:16s} ({ct.x:3d},{ct.y:3d}) size {ct.size:2d}  building {what} ({ct.build_progress} shields)")

        print("\nMy units:")
        for u in pv.my_units():
            print(f"  #{u.index:<4d} {uname(u.type):14s} ({u.x:3d},{u.y:3d}) orders {u.orders_name}{' vet' if u.veteran else ''}")

        print("\nVisible foreign units:")
        for f in pv.visible_units():
            print(f"  civ {f.owner} {uname(f.type):14s} ({f.x:3d},{f.y:3d}) {f.orders_name}")

        print("\nKnown foreign cities:")
        for k in pv.known_cities():
            print(f"  civ {k.owner} {k.name:16s} ({k.x:3d},{k.y:3d}) seen size {k.size}")

        print("\nKnown civilizations:")
        for fc in pv.foreign_civs():
            extra = f"; embassy: {fc.government}, gold {fc.gold}, advances {fc.techs}" if fc.embassy else ""
            print(f"  civ {fc.index}: {', '.join(fc.treaties)}{extra}")

        if args.map:
            w, h = pv.map_size()
            tiles = pv.known_map()
            print(f"\nKnown map ({len(tiles)} of {w // 2 * h} tiles):")
            glyph = "dpgfhmtGsj~"
            for y in range(h):
                row = [" " if y % 2 else ""]
                for x in range(y % 2, w, 2):
                    t = tiles.get((x, y))
                    row.append((glyph[t.terrain] if t and t.terrain < len(glyph) else " ") + " ")
                print("".join(row).rstrip())


if __name__ == "__main__":
    main()
