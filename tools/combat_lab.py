#!/usr/bin/env python3
"""The combat lab: fights fought in the dev instance, each read for the blows both sides landed (~4 s a fight).

  tools/combat_lab.py run SAVE --target X,Y --kind Horsemen [--loads N] [--fights N] [--scenario NAME]
  tools/combat_lab.py report [FILE ...]          the rounds' chance per kind of fight, against the model's

`run` loads SAVE (a file on the host) in the dev instance in debug mode, as many times as `--loads` asks, and each
time sends every unit of ours of `--kind` beside the tile `--target` against it, one after another, until the tile
stands empty or `--fights` are fought (nobody walks in). Each fight is read raw - the defenders' hit points before
and after, which the game sent, the attacker's - with the setting (terrain, river, walls, the level) and appended to
arena/combatlab/NAME.jsonl. The game draws its random numbers anew on each load, so each load is a fresh sample.
`report` weighs them (civ2bot.dev.combatlab): the rounds' chance the fights show against civilopedia's A / (A + D).

Test setup, never play: the debug instance reads what a player does not see (the defenders inside a city).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from civ2bot import Civ2Client, Player                                   # noqa: E402
from civ2bot.dev.combatlab import Fight, Side, Stats, shown_multiple, tally, wear_per_loss   # noqa: E402
from civ2bot.rulebook import UnitType                                     # noqa: E402
from civ2bot.dev.ui import GameUI                                         # noqa: E402
from civ2bot.rulebook import ImprovementKey                               # noqa: E402
from civ2bot.world import Direction, Position, Terrain                    # noqa: E402

PORT, CONTAINER = 4940, "civ2-dev"
OUT = ROOT / "arena/combatlab"
FORTIFIED = 2                                    # the unit's orders byte: fortified


def stats(u: UnitType) -> Stats:
    return Stats(u.name, u.domain, u.attack, u.defense, u.hit_points, u.firepower, u.moves, u.abilities)


def load(save: Path) -> Player:
    ui = GameUI(CONTAINER, PORT)
    ui.connect()
    ui.restart({"CIV2BOT_DEBUG": "1"})
    ui.put_file(save)
    ui.load_save(save.name)
    ui.close()
    return Player(Civ2Client("127.0.0.1", PORT))


def on_tile(p: Player, at: Position) -> list[tuple[int, int, bool, int, int, int]]:
    """(id, type, veteran, hit points lost, orders, owner) of every unit on the tile, read raw."""
    return [(u.id, u.type, bool(u.attributes & 0x2000), u.hp_lost, u.orders, u.owner)
            for u in p._raw.units() if (u.x, u.y) == (at.x, at.y)]


def fight_once(p: Player, at: Position, kind: str, scenario: str, human: bool) -> Fight | None:
    raw = p._raw
    me = p.view.my_civ
    w = p.world.survey(with_map=False, foreign=False)
    ready = [u for u in w.units if u.kind.name == kind and u.position.distance_to(at) == 1 and u.damage == 0]
    before = on_tile(p, at)
    if not ready or not before:
        return None
    u = ready[0]
    mine = next(x for x in raw.units(owner=me) if x.index == u.id)
    tile = p.world.survey().map.tiles.get(at)
    city = next((c for c in raw.cities() if (c.x, c.y) == (at.x, at.y)), None)
    walls = city is not None and bool(city.improvements[ImprovementKey.CITY_WALLS.value // 8]
                                      & (1 << ImprovementKey.CITY_WALLS.value % 8))
    a = p.units.activate(u)
    step = next(d for d in Direction if u.position.step(d) == at)
    p.units.commit(p.units.plan(a).move(step))
    time.sleep(1.0)
    while (d := p.dialog()) is not None and not d.options and d.buttons:     # the battle's notices only
        p.answer(button=d.buttons[0])
        time.sleep(0.5)
    after = {x[0]: x for x in on_tile(p, at)}
    after_me = next((x for x in raw.units(owner=me) if x.index == u.id), None)
    moved = [b for b in before if b[0] not in after or after[b[0]][3] != b[3]]
    units = p.rulebook.unit_of
    if moved:
        chosen, seen = moved[0], True
    else:
        chosen, seen = max(before, key=lambda b: units(b[1]).defense * (1.5 if b[2] else 1.0)), False
    gone = chosen[0] not in after
    won = gone and after_me is not None
    return Fight(
        scenario=scenario,
        attacker=Side(stats(units(mine.type)), bool(mine.attributes & 0x2000), mine.hp_lost,
                      after_me.hp_lost if after_me is not None and (after_me.x, after_me.y) != (-1000, -1000) else None),
        defender=Side(stats(units(chosen[1])), chosen[2], chosen[3], None if gone else after[chosen[0]][3]),
        won=won, terrain=tile.terrain if tile is not None else Terrain.GRASSLAND, river=bool(tile and tile.river),
        walls=walls, in_city=city is not None, fortified=chosen[4] == FORTIFIED,
        difficulty=raw.game().difficulty, candidates=len(before), chosen_seen=seen, defender_human=human,
        attacker_moves_spent=mine.moves_spent)


def run(args: argparse.Namespace) -> int:
    x, y = (int(v) for v in args.target.split(","))
    at = Position(x, y)
    save = Path(args.save).resolve()
    scenario = args.scenario or save.stem
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{scenario}.jsonl"
    for n in range(args.loads):
        p = load(save)
        fought = 0
        while fought < args.fights:
            f = fight_once(p, at, args.kind, scenario, args.defender_human)
            if f is None:
                break
            fought += 1
            with out.open("a") as fh:
                fh.write(json.dumps(f.to_json()) + "\n")
            print(f"load {n + 1} fight {fought}: {'won' if f.won else 'lost'}, {f.defender.stats.name} "
                  f"{f.defender.hp_lost_before} -> {f.defender.hp_lost_after}, attacker {f.attacker.hp_lost_after}")
    print(f"{out.relative_to(ROOT)}")
    return 0


def read(path: Path) -> list[Fight]:
    return [Fight.from_json(json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def report(args: argparse.Namespace) -> int:
    paths = [Path(f) for f in args.files] or sorted(OUT.glob("*.jsonl"))
    groups: dict[tuple[object, ...], list[Fight]] = defaultdict(list)
    for f in (f for path in paths for f in read(path)):
        groups[f.key].append(f)
    for fs in groups.values():
        f0 = fs[0]
        r = tally(fs)
        lo, hi = r.interval()
        planned = f0.planned_chance
        to_lose = -(-f0.attacker.hp_whole // max(1, f0.defender.stats.firepower))
        a, d = f0.attacker, f0.defender
        print(f"{f0.scenario}: {a.stats.name}{' vet' if a.veteran else ''} -> {d.stats.name}"
              f"{' vet' if d.veteran else ''}{' dug in' if f0.fortified else ''} on "
              f"{f0.terrain.value}{' river' if f0.river else ''}{' walls' if f0.walls else ''}, level {f0.difficulty}"
              f"{', human' if f0.defender_human else ''}: {r.fights} fights, {r.won} won")
        print(f"  a round's chance {r.chance:.3f} [{lo:.3f}, {hi:.3f}] ({r.landed} landed, {r.lost} lost) - the "
              f"model's {planned:.3f}: the defence x{shown_multiple(r.chance, planned):.2f} the model's")
        print(f"  wear a lost fight leaves: {r.wear_per_loss:.2f} blows - the model's {wear_per_loss(planned, to_lose):.2f}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("save")
    r.add_argument("--target", required=True, help="X,Y of the defended tile")
    r.add_argument("--kind", required=True, help="the attackers' kind, e.g. Horsemen")
    r.add_argument("--loads", type=int, default=1)
    r.add_argument("--fights", type=int, default=100, help="at most this many fights a load")
    r.add_argument("--scenario", help="the record's name (default: the save's)")
    r.add_argument("--defender-human", action="store_true", help="the defender is a player's seat")
    rp = sub.add_parser("report")
    rp.add_argument("files", nargs="*")
    args = ap.parse_args()
    return run(args) if args.cmd == "run" else report(args)


if __name__ == "__main__":
    sys.exit(main())
