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
import math
import subprocess
from dataclasses import dataclass
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from civ2bot import Civ2Client, Player                                   # noqa: E402
from civ2bot.dev.combatlab import (Fight, SaveLayout, Side, Stats, draw_chance, set_difficulty,   # noqa: E402
                                   expected_loss_wear, seen_firepower, set_city_size, set_improvement, set_terrain, set_unit, shown_multiple, tally)
from civ2bot.rulebook import UnitType                                     # noqa: E402
from civ2bot.dev.ui import GameUI                                         # noqa: E402
from civ2bot.rulebook import ImprovementKey                               # noqa: E402
from civ2bot.world import Direction, Position, Terrain                    # noqa: E402
from civ2bot.layout import TERRAIN as TERRAINS                            # noqa: E402

PORT, CONTAINER = 4940, "civ2-dev"
OUT = ROOT / "arena/combatlab"
FORTIFIED = 2                                    # the unit's orders byte: fortified
BATTLE_WAIT = 15.0                               # seconds a battle may take to play out on the map
FORTRESS_BIT, AIRBASE_BIT = 0x40, 0x02           # a tile's improvement byte (checked against the Cheat menu's boxes)


class NoFight(Exception):
    """The attack did not happen: nothing changed on either side."""


def stats(u: UnitType) -> Stats:
    return Stats(u.name, u.domain, u.attack, u.defense, u.hit_points, u.firepower, u.moves, u.abilities)


INSTANCE: dict[str, str | int] = {"name": CONTAINER, "port": PORT}   # where this process fights (--instance N)


def use_instance(n: int) -> None:
    """Instance 0 is the dev instance (tools/quick.py's); N > 0 a lab container of its own, civ2-lab<N> on bot port
    4960 + N, started from the dev instance's image and mounts where it is not running - several labs side by side."""
    if n == 0:
        return
    from civ2bot.dev.host import ENGINE, volume
    name, port = f"civ2-lab{n}", 4960 + n
    INSTANCE.update(name=name, port=port)
    state = subprocess.run([ENGINE, "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True)
    if state.stdout.strip() != "true":
        subprocess.run([ENGINE, "rm", "-f", name], capture_output=True)
        subprocess.run([ENGINE, "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:4950",
                        *volume(ROOT / "resources/civ2mpg", "/opt/civ2-src", read_only=True),
                        *volume(ROOT / "native/out", "/opt/civ2-overlay", read_only=True),
                        *volume(ROOT / "config", "/opt/civ2-config", read_only=True), "civ2-base"],
                       check=True, capture_output=True)


def load(save: Path) -> Player:
    ui = GameUI(str(INSTANCE["name"]), int(INSTANCE["port"]))
    ui.connect()
    ui.restart({"CIV2BOT_DEBUG": "1"})
    ui.put_file(save)
    ui.load_save(save.name)
    ui.close()
    return Player(Civ2Client("127.0.0.1", int(INSTANCE["port"])))


def on_tile(p: Player, at: Position) -> list[tuple[int, int, bool, int, int, int]]:
    """(id, type, veteran, hit points lost, orders, owner) of every unit on the tile, read raw."""
    return [(u.id, u.type, bool(u.attributes & 0x2000), u.hp_lost, u.orders, u.owner)
            for u in p._raw.units() if (u.x, u.y) == (at.x, at.y)]


def fight_once(p: Player, at: Position, kind: str, scenario: str, human: bool,
               staging: Position | None = None) -> Fight | None:
    """One of ours of `kind` beside `at` (on `staging` where given, hurt or whole, with its moves) attacks it; None
    where nobody is left to attack or nobody to attack."""
    raw = p._raw
    me = p.view.my_civ
    w = p.world.survey(with_map=False, foreign=False)
    fresh = {u.index for u in raw.units(owner=me) if u.moves_spent == 0}
    ready = [u for u in w.units if u.kind.name == kind and u.id in fresh
             and (u.position == staging if staging is not None
                  else u.position.distance_to(at) == 1 and u.damage == 0)]
    before = on_tile(p, at)
    if not ready or not before:
        return None
    u = min(ready, key=lambda r: r.stack_place)          # the top of the stack: the game lists nine
    mine = next(x for x in raw.units(owner=me) if x.index == u.id)
    rt = raw.map().tile(at.x, at.y)
    city = next((c for c in raw.cities() if (c.x, c.y) == (at.x, at.y)), None)
    walls = city is not None and bool(city.improvements[ImprovementKey.CITY_WALLS.value // 8]
                                      & (1 << ImprovementKey.CITY_WALLS.value % 8))
    defences = tuple(k.name for k in (ImprovementKey.COASTAL_FORTRESS, ImprovementKey.SAM_MISSILE_BATTERY,
                                      ImprovementKey.SDI_DEFENSE)
                     if city is not None and city.improvements[k.value // 8] & (1 << k.value % 8))
    a = p.units.activate(u)
    step = next(d for d in Direction if u.position.step(d) == at)
    p.units.commit(p.units.plan(a).move(step))
    # the battle is over when one side is gone (no fight leaves both standing): read until then, the notices answered
    end = time.time() + BATTLE_WAIT
    while True:
        while (d := p.dialog()) is not None and not d.options and d.buttons:     # the battle's notices only
            p.answer(button=d.buttons[0])
            time.sleep(0.5)
        after = {x[0]: x for x in on_tile(p, at)}
        after_me = next((x for x in raw.units(owner=me) if x.index == u.id), None)
        alive = after_me is not None and (after_me.x, after_me.y) != (-1000, -1000)
        if not alive or len(after) < len(before) or time.time() > end:
            break
        time.sleep(0.3)
    if alive and len(after) == len(before) and after_me is not None and after_me.hp_lost == mine.hp_lost \
            and all(after[b[0]][3] == b[3] for b in before):
        raise NoFight(f"{kind} from {u.position} onto {at}: no fight (the move refused or nothing happened)")
    ended = not alive or len(after) < len(before)
    moved = [b for b in before if b[0] not in after or after[b[0]][3] != b[3]]
    units = p.rulebook.unit_of
    if moved:
        chosen, seen = moved[0], True
    else:
        chosen, seen = max(before, key=lambda b: units(b[1]).defense * (1.5 if b[2] else 1.0)), False
    gone = chosen[0] not in after
    won = gone                                           # a missile is spent either way
    return Fight(
        scenario=scenario,
        attacker=Side(stats(units(mine.type)), bool(mine.attributes & 0x2000), mine.hp_lost,
                      after_me.hp_lost if after_me is not None and (after_me.x, after_me.y) != (-1000, -1000) else None),
        defender=Side(stats(units(chosen[1])), chosen[2], chosen[3], None if gone else after[chosen[0]][3]),
        won=won, terrain=Terrain(TERRAINS[rt.terrain]), river=rt.river,
        walls=walls, in_city=city is not None, fortified=chosen[4] == FORTIFIED,
        difficulty=raw.game().difficulty, candidates=len(before), chosen_seen=seen, defender_human=human,
        attacker_moves_spent=mine.moves_spent, ended=ended, defences=defences, fortress=city is None and bool(rt.features & FORTRESS_BIT)
        and not rt.features & AIRBASE_BIT)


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


# --- grids: many sites in one save, each a defended tile and a stack of ours beside it ------------------------------
@dataclass(frozen=True)
class Site:
    """One cell's setting: `defenders` (kind, veteran, dug in, hit points lost) of the defending people on a tile
    of `terrain` (a river or not, a fortress or not) - or in the city `city` with `walls` - and `attackers` of ours
    (kind, how many, veteran, hit points lost) beside it."""
    name: str
    defenders: tuple[tuple[str, bool, bool, int], ...]
    attackers: tuple[str, int, bool, int]
    terrain: str | None = "grassland"
    river: bool = False
    fortress: bool = False
    city: str | None = None
    walls: bool = False
    improvements: tuple[str, ...] = ()   # a city's further defences by ImprovementKey name (COASTAL_FORTRESS, ...)
    size: int | None = None              # the city's size written into the save
    where: str = "land"                  # the defended tile and ours: land/land, "sea" sea/sea, "shore" land/sea
                                         # (ours afloat), "coast" sea/land (ours ashore)


def _o(name: str, defender: str, attacker: str, n: int = 10, *, d_vet: bool = False, dug: bool = False,
       a_vet: bool = False, a_hurt: int = 0, terrain: str | None = "grassland", river: bool = False,
       fortress: bool = False, where: str = "land") -> Site:
    return Site(name, ((defender, d_vet, dug, 0),), (attacker, n, a_vet, a_hurt), terrain, river, fortress,
                where=where)


GRIDS: dict[str, tuple[str, str, str, tuple[Site, ...]]] = {
    # name: (base save, our people, the defending people, sites)
    "land1": ("senior.sav", "Spanish", "Japanese", (
        _o("r0.5", "Phalanx", "Warriors", 12),                     # A1 vs D2
        _o("r1", "Phalanx", "Horsemen"),                           # A2 vs D2
        _o("r2", "Warriors", "Horsemen"),                          # A2 vs D1
        _o("r4", "Warriors", "Legion"),                            # A4 vs D1
        _o("r1.33-hp20", "Musketeers", "Legion"),                  # A4 vs D3, 20 hit points
        _o("fp2-hp20", "Musketeers", "Artillery", 6),              # A10 fp2 hp20 vs D3 hp20
        _o("vet-attacker", "Phalanx", "Horsemen", a_vet=True),     # A3 vs D2
        _o("vet-defender", "Phalanx", "Legion", d_vet=True),       # A4 vs D3
        _o("hurt-attacker", "Warriors", "Horsemen", a_hurt=5),     # A2 at half health vs D1
        _o("dug-in", "Phalanx", "Horsemen", dug=True),
        _o("hills", "Phalanx", "Legion", terrain="hills"),
        _o("mountains", "Phalanx", "Legion", terrain="mountains"),
        _o("forest", "Phalanx", "Horsemen", terrain="forest"),
        _o("swamp", "Phalanx", "Horsemen", terrain="swamp"),
        _o("river", "Phalanx", "Horsemen", river=True),
        _o("fortress", "Phalanx", "Legion", fortress=True),
        _o("pikemen-horse", "Pikemen", "Horsemen"),
        _o("pikemen-foot", "Pikemen", "Legion"),
        Site("city-walls", (("Phalanx", True, True, 0),) * 3, ("Horsemen", 24, False, 0), None, city="Kyoto",
             walls=True),
    )),
    "land2": ("senior.sav", "Spanish", "Japanese", (
        Site("stack3-open", (("Phalanx", False, False, 0),) * 3, ("Legion", 10, False, 0)),
        _o("alpine", "Alpine Troops", "Cavalry", 8),                   # A8 vs D5, 20 hp each
        _o("partisans", "Partisans", "Knights", 10),                    # A4 vs D4
        _o("musketeers-armor", "Musketeers", "Armor", 6),               # A10 hp30 vs D3 hp20
        _o("mech-armor", "Mech. Inf.", "Armor", 8, dug=True),           # A10 vs D6 x1.5, both 30 hp
        _o("hurt-r1", "Phalanx", "Horsemen", 12, a_hurt=5),             # A2 at half health vs D2
        _o("hurt-legion", "Warriors", "Legion", 12, a_hurt=5),          # A4 at half health vs D1
        _o("hurt-cannon", "Musketeers", "Cannon", 8, a_hurt=10),        # A8 at half of 20 vs D3
        _o("catapult-hills", "Phalanx", "Catapult", 10, terrain="hills", dug=True),
        Site("choice-city", (("Pikemen", False, True, 0), ("Musketeers", False, True, 0), ("Phalanx", True, True, 0),
                             ("Musketeers", False, True, 12)), ("Horsemen", 20, False, 0), None, city="Osaka"),
        Site("big-city", (("Phalanx", True, True, 0),) * 3, ("Horsemen", 24, False, 0), None, city="Kyoto", size=12),
        Site("howitzer-walls", (("Musketeers", False, True, 0),) * 3, ("Howitzer", 8, False, 0), None, city="Edo",
             walls=True),
    )),
    "sea1": ("senior.sav", "Spanish", "Japanese", (
        _o("destroyer-destroyer", "Destroyer", "Destroyer", 8, terrain=None, where="sea"),       # A4 vs D4, hp30
        _o("cruiser-destroyer", "Destroyer", "Cruiser", 6, terrain=None, where="sea"),          # A6 fp2 vs D4
        _o("sub-cruiser", "Cruiser", "Submarine", 6, terrain=None, where="sea"),                # A10 fp2 vs D6 fp2
        _o("destroyer-sub", "Submarine", "Destroyer", 8, terrain=None, where="sea"),            # A4 vs D2
        _o("frigate-trireme", "Trireme", "Frigate", 6, terrain=None, where="sea"),              # A4 vs D1
        _o("battleship-shore", "Musketeers", "Battleship", 4, where="shore"),                   # A12 fp2 vs D3 ashore
        _o("frigate-shore", "Phalanx", "Frigate", 8, where="shore"),                            # A4 vs D2 ashore
        _o("legion-ship", "Trireme", "Legion", 4, terrain=None, where="coast"),                 # a land unit at sea
        Site("coastal-fortress", (("Phalanx", False, False, 0),) * 2, ("Frigate", 10, False, 0), None, city="Kyoto",
             improvements=("COASTAL_FORTRESS",), where="shore"),
        Site("ship-in-port", (("Destroyer", False, False, 0),), ("Legion", 10, False, 0), None, city="Osaka"),
    )),
    "sea2": ("senior.sav", "Spanish", "Japanese", (
        _o("cruiser-sub", "Submarine", "Cruiser", 6, terrain=None, where="sea"),            # A6 fp2 vs D2 sub
        _o("frigate-transport", "Transport", "Frigate", 8, terrain=None, where="sea"),      # A4 vs D3
        _o("battleship-carrier", "Carrier", "Battleship", 4, terrain=None, where="sea"),    # A12 fp2 vs D9 hp40
        _o("ironclad-frigate", "Frigate", "Ironclad", 6, terrain=None, where="sea"),        # A4 hp30 vs D2 hp20
        _o("destroyer-shore-dug", "Musketeers", "Destroyer", 6, dug=True, where="shore"),
        Site("battleship-coastal", (("Musketeers", False, True, 0),) * 2, ("Battleship", 6, False, 0), None,
             city="Kyoto", improvements=("COASTAL_FORTRESS",), where="shore"),
        Site("frigate-city", (("Phalanx", False, True, 0),) * 2, ("Frigate", 10, False, 0), None, city="Osaka",
             where="shore"),
        _o("cruise-mech", "Mech. Inf.", "Cruise Msl.", 8, terrain="mountains", dug=True),  # a defender that lives
    )),
    "air2": ("senior.sav", "Spanish", "Japanese", (
        _o("legion-helicopter", "Helicopter", "Legion", 10),                # a helicopter defending against ground
        _o("bomber-dug", "Musketeers", "Bomber", 6, dug=True),              # the dug-in bonus against air
        _o("fighter-ground", "Musketeers", "Fighter", 8),                   # A4 fp2 vs D3
        _o("bomber-fighter", "Fighter", "Bomber", 6),                       # a bomber attacking a fighter in the air
        _o("stealth-bomber", "Mech. Inf.", "Stlth Bmbr.", 6),
        Site("fighter-sam", (("Musketeers", False, True, 0),) * 2, ("Fighter", 10, False, 0), None, city="Kyoto",
             improvements=("SAM_MISSILE_BATTERY",)),
        Site("bomber-city", (("Musketeers", False, True, 0),) * 2, ("Bomber", 8, False, 0), None, city="Osaka"),
        Site("bomber-sam-dug", (("Musketeers", False, True, 0),) * 2, ("Bomber", 8, False, 0), None, city="Edo",
             improvements=("SAM_MISSILE_BATTERY",)),
    )),
    "air1": ("senior.sav", "Spanish", "Japanese", (
        _o("fighter-bomber", "Bomber", "Fighter", 6),                       # A4 fp2 vs D1 in the air
        _o("fighter-helicopter", "Helicopter", "Fighter", 6),               # A4 vs D3
        _o("fighter-fighter", "Fighter", "Fighter", 6),                     # A4 vs D3, both fp2
        _o("bomber-ground", "Musketeers", "Bomber", 4),                     # A12 fp2 vs D3
        _o("helicopter-ground", "Musketeers", "Helicopter", 6),             # A10 fp2 vs D3
        _o("cruise-ground", "Musketeers", "Cruise Msl.", 6),                # A18 fp3, spent
        _o("bomber-aegis", "AEGIS Cruiser", "Bomber", 6, terrain=None, where="coast"),   # vs D8, x2 against air
        _o("bomber-cruiser", "Cruiser", "Bomber", 6, terrain=None, where="coast"),       # vs D6
        Site("bomber-sam", (("Musketeers", False, False, 0),) * 2, ("Bomber", 8, False, 0), None, city="Kyoto",
             improvements=("SAM_MISSILE_BATTERY",)),
        Site("cruise-sam", (("Musketeers", False, False, 0),) * 2, ("Cruise Msl.", 8, False, 0), None, city="Osaka",
             improvements=("SAM_MISSILE_BATTERY",)),
    )),
}


def site_tiles(p: Player, wheres: list[str], taken: set[Position]) -> list[tuple[Position, Position]]:
    """A pair (the defended tile, ours beside it to the south-east) for each of `wheres` ("land": both land, "sea":
    both sea, "shore": land defended from the sea, "coast": sea defended from the land), with no unit or city
    within two tiles of either and five tiles between sites; scanned from the north-west."""
    raw = p._raw
    m = raw.map()
    ocean = TERRAINS.index("ocean")
    busy = {Position(u.x, u.y) for u in raw.units()} | {Position(c.x, c.y) for c in raw.cities()} | taken
    want = {"land": (False, False), "sea": (True, True), "shore": (False, True), "coast": (True, False)}
    out: list[tuple[Position, Position]] = []
    for where in wheres:
        found = None
        for y in range(2, m.height - 2):
            for x in range(2, m.width - 2):
                if (x + y) % 2:
                    continue
                d, s = Position(x, y), Position(x + 1, y + 1)
                if (m.tile(d.x, d.y).terrain == ocean, m.tile(s.x, s.y).terrain == ocean) != want[where]:
                    continue
                if any(b.distance_to(t) <= 2 for b in busy for t in (d, s)):
                    continue
                if any(o.distance_to(d) <= 5 for o, _ in out):
                    continue
                found = (d, s)
                break
            if found:
                break
        if found is None:
            raise RuntimeError(f"no room for a {where} site after {len(out)}")
        out.append(found)
    return out


def build(args: argparse.Namespace) -> int:
    """The grid's save: its sites' units made with the Cheat menu, then the rest (terrain, river, veterans, dug
    in, hit points, walls) written into the saved file."""
    from civ2bot.dev.cheat import Cheat, export
    base, ours, theirs, sites = GRIDS[args.grid]
    subprocess.check_call([sys.executable, str(ROOT / "tools/quick.py"), "--no-build", "--debug", base])
    p = Player(Civ2Client("127.0.0.1", PORT))
    cheat = Cheat(p)
    cheat.clear()
    cheat.on()
    cheat.treaty(ours, theirs, contact=True, cease_fire=False, peace=False, war=True)
    cities = {c.name: Position(c.x, c.y) for c in p._raw.cities()}
    open_sites = [s for s in sites if s.city is None]
    pairs = iter(site_tiles(p, [s.where for s in open_sites], set()))
    placed: dict[str, tuple[Position, Position]] = {}
    for site in sites:
        if site.city is not None:
            d = cities[site.city]
            afloat = site.where == "shore"
            s = next(t for t in (Position(d.x + 1, d.y - 1), Position(d.x + 1, d.y + 1), Position(d.x - 1, d.y - 1),
                                 Position(d.x - 1, d.y + 1), Position(d.x + 2, d.y), Position(d.x - 2, d.y),
                                 Position(d.x, d.y - 2), Position(d.x, d.y + 2))
                     if not any((u.x, u.y) == (t.x, t.y) for u in p._raw.units())
                     and (p._raw.map().tile(t.x, t.y).terrain == TERRAINS.index("ocean")) == afloat)
            cheat.destroy_units(d)
        else:
            d, s = next(pairs)
        placed[site.name] = (d, s)
        for kind, _, _, _ in site.defenders:
            cheat.create_unit(kind, d, theirs)
        for _ in range(site.attackers[1]):
            cheat.create_unit(site.attackers[0], s, ours)
        if site.fortress:
            cheat.terrain_features(d, fortress=True)
        print(f"{site.name}: {d} from {s}")
    cheat.off()
    cheat.clear()
    if p.viewing_pieces():
        p.turn.resume_moving()
    out = OUT / f"{args.grid}.sav"
    OUT.mkdir(parents=True, exist_ok=True)
    export(p, out.name, out)
    layout = find_layout(p, out.read_bytes())
    save = bytearray(out.read_bytes())
    raw = p._raw
    for site in sites:
        d, s = placed[site.name]
        if site.city is None and site.terrain is not None and site.where in ("land", "shore"):
            set_terrain(save, layout, d.x, d.y, TERRAINS.index(site.terrain), site.river)
        here = sorted((u for u in raw.units() if (u.x, u.y) == (d.x, d.y)), key=lambda u: u.id)
        for u, (_, vet, dug, hurt) in zip(here, site.defenders):
            set_unit(save, layout, u.id, veteran=vet, hp_lost=hurt, orders=FORTIFIED if dug else -1)
        for u in (u for u in raw.units() if (u.x, u.y) == (s.x, s.y)):
            set_unit(save, layout, u.id, veteran=site.attackers[2], hp_lost=site.attackers[3])
        if site.city is not None:
            index = next(i for i, c in enumerate(raw.cities()) if c.name == site.city)
            set_improvement(save, layout, index, ImprovementKey.CITY_WALLS.value, site.walls)
            for name in site.improvements:
                set_improvement(save, layout, index, ImprovementKey[name].value, True)
            if site.size is not None:
                set_city_size(save, layout, index, site.size)
    out.write_bytes(bytes(save))
    (OUT / f"{args.grid}.sites.json").write_text(json.dumps(
        {site.name: {"target": [d.x, d.y], "staging": [s.x, s.y], "kind": site.attackers[0]}
         for site in sites for d, s in [placed[site.name]]}, indent=1))
    print(out.relative_to(ROOT))
    return 0


def find_layout(p: Player, save: bytes) -> SaveLayout:
    """Where the save holds the map, the units and the cities: the game's memory matched in the file."""
    from civ2bot import layout as L
    raw = p._raw
    m = raw.map()
    map_at = save.find(m.raw)
    count = raw.game().total_units
    first = p.client.read(L.UNITS_ADDR, L.UNIT_SIZE)
    units_at = save.find(first)
    cities_at = save.find(p.client.read(L.CITIES_ADDR, L.CITY_SIZE))
    if min(map_at, units_at, cities_at) < 0:
        raise RuntimeError(f"the save's arrays not found: map {map_at}, units {units_at}, cities {cities_at}")
    return SaveLayout(map_at, m.width, units_at, count, cities_at)


def run_grid(args: argparse.Namespace) -> int:
    sites = json.loads((OUT / f"{args.grid}.sites.json").read_text())
    if args.only:
        sites = {k: v for k, v in sites.items() if k in args.only.split(",")}
    save = OUT / f"{args.grid}.sav"
    if args.difficulty is not None:
        patched = bytearray(save.read_bytes())
        set_difficulty(patched, args.difficulty)
        save = OUT / f"{args.grid}-l{args.difficulty}.sav"
        save.write_bytes(bytes(patched))
    out = OUT / f"{args.grid}.jsonl"
    for n in range(args.loads):
        p = load(save)
        level = p._raw.game().difficulty
        tally_: dict[str, int] = {}
        for name, site in sites.items():
            at, staging = Position(*site["target"]), Position(*site["staging"])
            fought = 0
            while fought < args.fights:
                try:
                    f = fight_once(p, at, site["kind"], f"{args.grid}/{name}", args.defender_human, staging)
                except Exception as e:                   # noqa: BLE001 - one site's trouble is not the load's
                    print(f"  {name}: {type(e).__name__}: {e}", flush=True)
                    break
                if f is None:
                    break
                fought += 1
                with out.open("a") as fh:
                    fh.write(json.dumps(f.to_json()) + "\n")
            tally_[name] = fought
        print(f"load {n + 1} (level {level}): " + ", ".join(f"{k} {v}" for k, v in tally_.items()), flush=True)
    return 0


def run_bvb(args: argparse.Namespace) -> int:
    """The grid fought with the defenders a player's seat: its save hosted as a network game (civ2bot.match, slot
    --slot) with our people the host and the defending people a second seat that only acknowledges what it is told."""
    from civ2bot.match import Match
    sites = json.loads((OUT / f"{args.grid}.sites.json").read_text())
    if args.only:
        sites = {k: v for k, v in sites.items() if k in args.only.split(",")}
    save = OUT / f"{args.grid}.sav"
    if args.difficulty is not None:
        patched = bytearray(save.read_bytes())
        set_difficulty(patched, args.difficulty)
        save = OUT / f"{args.grid}-l{args.difficulty}.sav"
        save.write_bytes(bytes(patched))
    out = OUT / f"{args.grid}.jsonl"
    rows = [int(r) for r in args.rows.split(",")]

    def acknowledge(p: Player) -> None:
        for _ in range(20):
            d = p.decisions.pending()
            if d is None or d.options:
                return
            p.decisions.decide(d)
            time.sleep(0.2)

    for n in range(args.loads):
        m = Match(players=2, slot=args.slot)
        m.start(save=save, fresh=True, civs=rows, debug=True)
        ours, theirs = m.players()
        for q in (ours, theirs):
            acknowledge(q)
        tally_: dict[str, int] = {}
        for name, site in sites.items():
            at, staging = Position(*site["target"]), Position(*site["staging"])
            fought = 0
            while fought < args.fights:
                try:
                    f = fight_once(ours, at, site["kind"], f"{args.grid}/{name}", True, staging)
                except Exception as e:                   # noqa: BLE001 - one site's trouble is not the load's
                    print(f"  {name}: {type(e).__name__}: {e}", flush=True)
                    break
                acknowledge(theirs)
                if f is None:
                    break
                fought += 1
                with out.open("a") as fh:
                    fh.write(json.dumps(f.to_json()) + "\n")
            tally_[name] = fought
        print(f"load {n + 1} (network, defenders a seat): " + ", ".join(f"{k} {v}" for k, v in tally_.items()),
              flush=True)
        m.stop()
    return 0


def read(path: Path) -> list[Fight]:
    return [Fight.from_json(json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def report(args: argparse.Namespace) -> int:
    paths = [Path(f) for f in args.files] or sorted(OUT.glob("*.jsonl"))
    groups: dict[tuple[object, ...], list[Fight]] = defaultdict(list)
    cells: dict[tuple[str, str, str], list[Fight]] = defaultdict(list)
    for f in (f for path in paths for f in read(path)):
        cells[(f.scenario, f.attacker.stats.name, f.defender.stats.name)].append(f)
    for kind in cells.values():
        for f in seen_firepower(kind):
            groups[f.key].append(f)
    if args.markdown:
        print("| Cell | Fights (won) | Round chance [95 %] | Model | Candidate | Wear per lost fight [95 %] | Model | "
              "Candidate |")
        print("|---|---|---|---|---|---|---|---|")
        for fs in groups.values():
            f0, r = fs[0], tally(fs)
            if not r.fights:
                continue
            lo, hi = r.interval()
            wlo, whi = r.wear_interval()
            a, d = f0.attacker, f0.defender
            cell = (f"{f0.scenario.split('/')[-1]}: {a.stats.name}{' vet' if a.veteran else ''}"
                    f"{' hurt ' + str(a.hp_lost_before) if a.hp_lost_before else ''} → {d.stats.name}"
                    f"{' vet' if d.veteran else ''}{' dug in' if f0.fortified else ''}, {f0.terrain.value}"
                    f"{' river' if f0.river else ''}{' walls' if f0.walls else ''}{' fortress' if f0.fortress else ''}"
                    f"{''.join(' ' + x.lower() for x in f0.defences)}, L{f0.difficulty}"
                    f"{', human' if f0.defender_human else ''}")
            if f0.firepower is not None:
                cell += f", firepower seen {f0.firepower[0]}/{f0.firepower[1]}"
            wear = "-" if math.isnan(r.wear_per_loss) else f"{r.wear_per_loss:.2f} [{wlo:.2f}, {whi:.2f}]"
            em = expected_loss_wear(fs, lambda f: f.planned_chance)
            ec = expected_loss_wear(fs, lambda f: f.candidate_chance)
            print(f"| {cell} | {r.fights} ({r.won}) | {r.chance:.3f} [{lo:.3f}, {hi:.3f}] | {f0.planned_chance:.3f} | "
                  f"{f0.candidate_chance:.3f} | {wear} | {'-' if math.isnan(em) else f'{em:.2f}'} | "
                  f"{'-' if math.isnan(ec) else f'{ec:.2f}'} |")
        return 0
    for fs in groups.values():
        f0 = fs[0]
        r = tally(fs)
        lo, hi = r.interval()
        planned = f0.planned_chance
        to_lose = -(-f0.attacker.hp_whole // max(1, f0.defender.stats.firepower))
        a, d = f0.attacker, f0.defender
        print(f"{f0.scenario}: {a.stats.name}{' vet' if a.veteran else ''} -> {d.stats.name}"
              f"{' vet' if d.veteran else ''}{' dug in' if f0.fortified else ''} on "
              f"{f0.terrain.value}{' river' if f0.river else ''}{' walls' if f0.walls else ''}{' fortress' if f0.fortress else ''}{' (hurt ' + str(a.hp_lost_before) + ')' if a.hp_lost_before else ''}, level {f0.difficulty}"
              f"{', human' if f0.defender_human else ''}: {r.fights} fights, {r.won} won")
        cand = f0.candidate_chance
        to_lose_c = -(-f0.attacker.hp_whole // max(1, d.stats.firepower))
        print(f"  a round's chance {r.chance:.3f} [{lo:.3f}, {hi:.3f}] ({r.landed} landed, {r.lost} lost); the "
              f"model's {planned:.3f} (defence x{shown_multiple(r.chance, planned):.2f}); the candidate's {cand:.3f}")
        wlo, whi = r.wear_interval()
        print(f"  wear a lost fight leaves: {r.wear_per_loss:.2f} [{wlo:.2f}, {whi:.2f}] blows; the model's "
              f"{expected_loss_wear(fs, lambda f: f.planned_chance):.2f}, the candidate's "
              f"{expected_loss_wear(fs, lambda f: f.candidate_chance):.2f}")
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
    rp.add_argument("--markdown", action="store_true", help="one table row a kind of fight")
    b = sub.add_parser("build", help="a grid's save (--list: the grids)")
    b.add_argument("grid", nargs="?")
    b.add_argument("--list", action="store_true")
    g = sub.add_parser("grid", help="fight a grid's sites, load after load")
    g.add_argument("grid")
    g.add_argument("--loads", type=int, default=1)
    g.add_argument("--fights", type=int, default=30, help="at most this many fights a site and load")
    g.add_argument("--difficulty", type=int, help="the level written into the save: 0 Chieftain .. 5 Deity")
    g.add_argument("--only", help="these sites alone, by name, comma-separated")
    g.add_argument("--defender-human", action="store_true")
    v = sub.add_parser("bvb", help="fight a grid's sites with the defenders a second seat of ours (a network game)")
    v.add_argument("grid")
    v.add_argument("--loads", type=int, default=1)
    v.add_argument("--fights", type=int, default=30)
    v.add_argument("--difficulty", type=int)
    v.add_argument("--only")
    v.add_argument("--slot", type=int, default=7, help="the network match's slot (its containers and ports)")
    v.add_argument("--rows", default="3,1", help="the Player N rows our people and the defenders take")
    for sp in (r, g):
        sp.add_argument("--instance", type=int, default=0, help="0 the dev instance; N its own lab container")
    args = ap.parse_args()
    if args.cmd in ("run", "grid"):
        use_instance(args.instance)
    if args.cmd == "build":
        if args.list or not args.grid:
            for name, (base, ours, theirs, sites) in GRIDS.items():
                print(f"{name}: {len(sites)} sites from {base}, {ours} against {theirs}: "
                      + ", ".join(s.name for s in sites))
            return 0
        return build(args)
    return {"run": run, "report": report, "grid": run_grid, "bvb": run_bvb}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
