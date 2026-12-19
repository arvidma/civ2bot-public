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
import dataclasses
import json
import math
import subprocess
from dataclasses import dataclass
from typing import Any
import sys
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))

from civ2bot import Civ2Client, Player                                   # noqa: E402
from civ2bot.dev.combatlab import (Fight, SaveLayout, Side, Stats, draw_chance, set_difficulty,   # noqa: E402
                                   expected_loss_wear, seen_firepower, set_city_size, set_improvement, set_terrain, set_unit, shown_multiple, tally)
from civ2bot.rulebook import UnitType                                     # noqa: E402
from civ2bot.dev.ui import GameUI                                         # noqa: E402
from civ2bot.rulebook import ImprovementKey                               # noqa: E402
from civ2bot.world import Direction, Position, Terrain                    # noqa: E402
from civ2bot.words import Line                                            # noqa: E402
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
    # the bits as the city has them: without the DLL's city0fix the game ignores all three in the city in record 0
    # (senior.sav's Kyoto), so a site there measured nothing of them (game-internals "Combat, measured")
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
    if moved and not (len(before) > 1 and not after):
        chosen, seen = moved[0], True
    else:
        chosen, seen = max(before, key=lambda b: units(b[1]).defense * (1.5 if b[2] else 1.0)), False
    gone = chosen[0] not in after
    won = gone                                           # a missile is spent either way
    alive_me = after_me is not None and (after_me.x, after_me.y) != (-1000, -1000)
    owner = next((b[5] for b in before if b[0] == chosen[0]), None)
    return Fight(
        scenario=scenario,
        attacker=Side(stats(units(mine.type)), bool(mine.attributes & 0x2000), mine.hp_lost,
                      after_me.hp_lost if after_me is not None and (after_me.x, after_me.y) != (-1000, -1000) else None),
        defender=Side(stats(units(chosen[1])), chosen[2], chosen[3], None if gone else after[chosen[0]][3]),
        won=won, terrain=Terrain(TERRAINS[rt.terrain]), river=rt.river,
        walls=walls, in_city=city is not None, fortified=chosen[4] == FORTIFIED,
        difficulty=raw.game().difficulty, candidates=len(before), chosen_seen=seen, defender_human=human,
        attacker_moves_spent=mine.moves_spent, ended=ended, defences=defences, fortress=city is None and bool(rt.features & FORTRESS_BIT)
        and not rt.features & AIRBASE_BIT, killed=len(before) - len(after),
        attacker_vet_after=bool(after_me.attributes & 0x2000) if alive_me and after_me is not None else None,
        defender_vet_after=None if gone else _vet_of(p, chosen[0]),
        defender_owner=owner, pool=tuple((units(b[1]).name, b[2], b[3], b[4] == FORTIFIED) for b in before))


def _vet_of(p: Player, unit_id: int) -> bool | None:
    u = next((u for u in p._raw.units() if u.id == unit_id), None)
    return None if u is None else bool(u.attributes & 0x2000)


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
    people: str | None = None            # the defenders' people where not the grid's (a city's owner, "Barbarians");
                                         # a city site without defenders shares the garrison an earlier site made
    airbase: bool = False                # an airbase on the defended tile (open sites)
    attacker_people: str | None = None   # the attackers' people where not ours (`defend`: the computer attacks)
    ship: str | None = None              # a ship of ours made first on the staging tile, the attackers aboard
    empty: bool = False                  # a city site left with no unit at all (`capture`: walked into)


def _o(name: str, defender: str, attacker: str, n: int = 10, *, d_vet: bool = False, dug: bool = False,
       a_vet: bool = False, a_hurt: int = 0, terrain: str | None = "grassland", river: bool = False,
       fortress: bool = False, where: str = "land", d_hurt: int = 0, people: str | None = None) -> Site:
    return Site(name, ((defender, d_vet, dug, d_hurt),), (attacker, n, a_vet, a_hurt), terrain, river, fortress,
                where=where, people=people)


def copies(n: int, *sites: Site) -> tuple[Site, ...]:
    """Each open site `n` times over ("name#2" ...), one cell: a lone defender in the open dies with the first
    attack it loses, so a load fights each site once or twice."""
    return tuple(dataclasses.replace(s, name=s.name if i == 0 else f"{s.name}#{i + 1}") for s in sites
                 for i in range(n))


def _c(name: str, city: str, people: str, attacker: str, n: int, defenders: tuple[tuple[str, bool, bool, int], ...]
       = (), where: str = "land", walls: bool = False, size: int | None = None) -> Site:
    """A city site: `defenders` made in `city` of `people` (none: the garrison an earlier site made there)."""
    return Site(name, defenders, (attacker, n, False, 0), None, city=city, walls=walls, where=where, people=people,
                size=size)


MECH4 = (("Mech. Inf.", False, True, 0),) * 4


@dataclass(frozen=True)
class Prep:
    """What a grid's base is given before its sites are made, the way a player would: `buys` (people, city, build)
    bought in the city's window with the people the human player (Set Human Player) and completed at the turn's
    change; `techs` per people (give all, given, taken) through Edit Technologies first."""
    buys: tuple[tuple[str, str, str], ...] = ()
    techs: tuple[tuple[str, bool, tuple[str, ...], tuple[str, ...]], ...] = ()


PREPS: dict[str, Prep] = {
    "def3": Prep(buys=(("Japanese", "Kyoto", "Coastal Fortress"), ("Japanese", "Edo", "SAM Missile Battery"),
                       ("Japanese", "Osaka", "SDI Defense")),
                 techs=(("Japanese", True, (), ()),)),
    "gw3": Prep(buys=(("Spanish", "Madrid", "Great Wall"), ("Spanish", "Seville", "Sun Tzu's War Academy")),
                techs=(("Spanish", False, ("Masonry", "Construction", "Feudalism"), ("Metallurgy",)),)),
    "def3b": Prep(buys=(("Japanese", "Kyoto", "SAM Missile Battery"), ("Japanese", "Kyoto", "SDI Defense"),
                        ("Japanese", "Edo", "Coastal Fortress")),
                  techs=(("Japanese", True, (), ()),)),
    "def3c": Prep(buys=(("Japanese", "Kyoto", "Coastal Fortress"),), techs=(("Japanese", True, (), ()),)),
    # Kyoto's bought defences showed nothing (def3, def3b, def3c), Edo's and Osaka's did: the same defences in
    # Kyoto, Edo and Osaka side by side, and again with the Palace bought in Edo (is it the capital?)
    "def3d": Prep(buys=(("Japanese", "Kyoto", "Coastal Fortress"), ("Japanese", "Edo", "Coastal Fortress"),
                        ("Japanese", "Osaka", "SAM Missile Battery"), ("Japanese", "Osaka", "SDI Defense")),
                  techs=(("Japanese", True, (), ()),)),
    "def3f": Prep(buys=(("Japanese", "Edo", "Coastal Fortress"),), techs=(("Japanese", True, (), ()),)),
    "def3e": Prep(buys=(("Japanese", "Kyoto", "Coastal Fortress"), ("Japanese", "Edo", "Coastal Fortress"),
                        ("Japanese", "Osaka", "SAM Missile Battery"), ("Japanese", "Osaka", "SDI Defense"),
                        ("Japanese", "Edo", "Palace")),
                  techs=(("Japanese", True, (), ()),)),
    "heal3": Prep(buys=(("Spanish", "Valencia", "Barracks"), ("Spanish", "Barcelona", "Port Facility"),
                        ("Spanish", "Valladolid", "Airport")), techs=(("Spanish", True, (), ()),)),
    "gwj3": Prep(buys=(("Japanese", "Osaka", "Great Wall"),),
                 techs=(("Japanese", False, ("Masonry", "Construction"), ("Metallurgy",)),)),
}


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
    # pass 3: city defences bought in the city's window (PREPS), ships against land units that live, the defender a
    # city sends, special defenders, barbarians, the Great Wall and Sun Tzu, air stacks and carriers
    "def3": ("senior.sav", "Spanish", "Japanese", (
        _c("cf-destroyer", "Kyoto", "Japanese", "Destroyer", 8, MECH4, where="shore"),     # Coastal Fortress
        _c("cf-battleship", "Kyoto", "Japanese", "Battleship", 6, where="shore"),
        _c("ctl-destroyer", "Hamburg", "German", "Destroyer", 8, MECH4, where="shore"),    # no Coastal Fortress
        _c("ctl-battleship", "Hamburg", "German", "Battleship", 6, where="shore"),
        _c("sam-fighter", "Edo", "Japanese", "Fighter", 8, MECH4 * 2),                      # SAM Missile Battery
        _c("sam-bomber", "Edo", "Japanese", "Bomber", 6),
        _c("sam-cruise", "Edo", "Japanese", "Cruise Msl.", 6),
        _c("ctl-fighter", "Samarkand", "Mongol", "Fighter", 8, MECH4 * 2),                  # no SAM
        _c("ctl-bomber", "Samarkand", "Mongol", "Bomber", 6),
        _c("ctl-cruise", "Samarkand", "Mongol", "Cruise Msl.", 6),
        _c("sdi-cruise", "Osaka", "Japanese", "Cruise Msl.", 8, MECH4),                     # SDI Defense
        _c("sdi-fighter", "Osaka", "Japanese", "Fighter", 6),
        _o("aegis-fighter", "AEGIS Cruiser", "Fighter", 8, terrain=None, where="coast"),
        _o("aegis-cruise", "AEGIS Cruiser", "Cruise Msl.", 8, terrain=None, where="coast"),
        _o("aegis-helicopter", "AEGIS Cruiser", "Helicopter", 8, terrain=None, where="coast"),
        _o("cruiser-cruise", "Cruiser", "Cruise Msl.", 8, terrain=None, where="coast"),
        _o("cruiser-fighter", "Cruiser", "Fighter", 8, terrain=None, where="coast"),
    )),
    "ship3": ("senior.sav", "Spanish", "Japanese", (
        _o("battleship-hills", "Mech. Inf.", "Battleship", 6, dug=True, terrain="hills", where="shore"),
        _o("cruiser-hills", "Mech. Inf.", "Cruiser", 8, dug=True, terrain="hills", where="shore"),
        _o("destroyer-mech", "Mech. Inf.", "Destroyer", 8, where="shore"),
        _o("battleship-mech", "Mech. Inf.", "Battleship", 6, where="shore"),
        _o("ironclad-musketeers-hills", "Musketeers", "Ironclad", 8, dug=True, terrain="hills", where="shore"),
        _o("cruise-battleship", "Battleship", "Cruise Msl.", 8, terrain=None, where="coast"),   # firepower 3, lives
        _o("cruise-mech3", "Mech. Inf.", "Cruise Msl.", 8, terrain="mountains", dug=True),
    )),
    "choice3": ("senior.sav", "Spanish", "Japanese", (
        _c("choice-foot", "Karakorum", "Mongol", "Catapult", 12,
           (("Warriors", False, True, 0), ("Phalanx", False, True, 0), ("Pikemen", True, True, 0),
            ("Musketeers", True, True, 0))),
        _c("choice-horse", "Bokhara", "Mongol", "Knights", 12,
           (("Warriors", False, True, 0), ("Phalanx", False, True, 0), ("Pikemen", True, True, 0),
            ("Musketeers", False, True, 0))),
        _c("choice-hurt", "Nishapur", "Mongol", "Legion", 12,
           (("Phalanx", False, True, 0), ("Musketeers", False, True, 15), ("Musketeers", False, True, 0))),
    )),
    "misc3": ("senior.sav", "Spanish", "Japanese", (
        *copies(2, _o("barb-r1", "Phalanx", "Horsemen", 6, people="Barbarians"),
                _o("barb-legion", "Legion", "Legion", 6, people="Barbarians"),
                _o("diplomat", "Diplomat", "Warriors", 4),
                _o("caravan", "Caravan", "Warriors", 6),
                _o("settlers", "Settlers", "Warriors", 6),
                _o("explorer", "Explorer", "Warriors", 6),
                _o("jungle", "Phalanx", "Horsemen", 8, terrain="jungle")),
        _o("hurt-phalanx", "Phalanx", "Horsemen", 10, d_hurt=5),
        _o("hurt-musketeers", "Musketeers", "Legion", 10, d_hurt=10),
        _o("hurt-musketeers-horse", "Musketeers", "Horsemen", 12, d_hurt=10),
    )),
    "air3": ("senior.sav", "Spanish", "Japanese", (
        *copies(2, _o("fighter-heli-vet", "Helicopter", "Fighter", 5, d_vet=True),
                _o("fighter-heli-hurt", "Helicopter", "Fighter", 5, d_hurt=10),
                _o("fighter-stealth-bomber", "Stlth Bmbr.", "Fighter", 6),
                _o("fighter-bomber-vet", "Bomber", "Fighter", 5, d_vet=True),
                _o("stealth-fighter-bomber", "Bomber", "Stlth Ftr.", 4),
                Site("stack-bomber-musketeers", (("Bomber", False, False, 0), ("Musketeers", False, False, 0),
                                                 ("Musketeers", False, False, 0)), ("Fighter", 5, False, 0)),
                Site("stack-fighter-bomber", (("Fighter", False, False, 0), ("Bomber", False, False, 0)),
                     ("Fighter", 5, False, 0)),
                Site("stack-heli-musketeers", (("Helicopter", False, False, 0), ("Musketeers", False, False, 0)),
                     ("Legion", 8, False, 0))),
        Site("carrier-battleship", (("Carrier", False, False, 0), ("Fighter", False, False, 0),
                                    ("Fighter", False, False, 0)), ("Battleship", 6, False, 0), None, where="sea"),
        Site("carrier-bomber", (("Carrier", False, False, 0), ("Fighter", False, False, 0),
                                ("Fighter", False, False, 0)), ("Bomber", 8, False, 0), None, where="coast"),
    )),
    "special3": ("senior.sav", "Spanish", "Japanese", (         # MISC.TXT's "special combat cases"
        _o("partisans-settlers", "Settlers", "Partisans", 6),
        _o("partisans-diplomat", "Diplomat", "Partisans", 6),
        _o("partisans-caravan", "Caravan", "Partisans", 6),
        _o("partisans-explorer", "Explorer", "Partisans", 6),
        _o("partisans-warriors", "Warriors", "Partisans", 6, d_vet=True, dug=True, terrain="hills"),  # control
        _o("legion-caravan", "Caravan", "Legion", 8),                                               # control
        _c("port-legion-battleship", "Kyoto", "Japanese", "Legion", 12, (("Battleship", False, False, 0),) * 3),
        _c("port-bomber-battleship", "Kyoto", "Japanese", "Bomber", 6),
        _c("port-destroyer-cruiser", "Osaka", "Japanese", "Destroyer", 8, (("Cruiser", False, False, 0),) * 3,
           where="shore"),
        _c("port-fighter-cruiser", "Osaka", "Japanese", "Fighter", 8),
        _o("open-bomber-battleship", "Battleship", "Bomber", 6, terrain=None, where="coast"),     # control at sea
    )),
    # the hypotheses of "The Complete Civilization II Combat Guide" v1.1 (civfanatics.com/civ2/strategy/combatguide)
    "cfg3": ("senior.sav", "Spanish", "Japanese", (
        _o("river-hills", "Musketeers", "Catapult", 12, terrain="hills", river=True),        # river +0.5 or x1.5
        _o("river-mountains", "Musketeers", "Catapult", 12, terrain="mountains", river=True),
        _o("river-forest", "Musketeers", "Catapult", 12, terrain="forest", river=True),
        _o("hills-catapult", "Musketeers", "Catapult", 12, terrain="hills"),
        *copies(3, _o("barb-archers", "Archers", "Horsemen", 6, people="Barbarians"),       # barbarian Archers D1?
                _o("archers", "Archers", "Horsemen", 6),
                ),
        *copies(2, Site("airbase-stack", (("Phalanx", False, False, 0),) * 3, ("Legion", 6, False, 0), airbase=True)),
        _c("scramble-bomber", "Leipzig", "German", "Bomber", 8, (("Fighter", False, False, 0),) * 3),
        _c("scramble-fighter", "Leipzig", "German", "Fighter", 8),
        _c("scramble-stealth-bomber", "Leipzig", "German", "Stlth Bmbr.", 6),
        _c("fighter-in-city-legion", "Hamburg", "German", "Legion", 10, (("Fighter", False, False, 0),) * 2),
    )),
    "def3c": ("senior.sav", "Spanish", "Japanese", (                # the Coastal Fortress against firepower 2 ships
        _c("cf-cruiser", "Kyoto", "Japanese", "Cruiser", 8, MECH4, size=16),
        _c("cf-battleship2", "Kyoto", "Japanese", "Battleship", 6),
        _c("ctl-cruiser", "Hamburg", "German", "Cruiser", 8, MECH4, size=16),
        _c("ctl-battleship2", "Hamburg", "German", "Battleship", 6),
        _c("ctl-cruise2", "Bokhara", "Mongol", "Cruise Msl.", 8, MECH4, size=16),
        _c("scramble-fighter2", "Leipzig", "German", "Fighter", 8, (("Fighter", False, False, 0),) * 6, size=16),
        _c("scramble-stealth2", "Leipzig", "German", "Stlth Bmbr.", 5),
    )),
    "def3d": ("senior.sav", "Spanish", "Japanese", (
        Site("k-cf-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city="Kyoto",
             where="shore", people="Japanese", size=16),
        Site("e-cf-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city="Edo",
             where="shore", people="Japanese", size=16),
        Site("h-ctl-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None,
             city="Hamburg", where="shore", people="German", size=16),
        _c("o-samsdi-cruise", "Osaka", "Japanese", "Cruise Msl.", 8, MECH4 * 2, size=16),
        _c("o-samsdi-bomber", "Osaka", "Japanese", "Bomber", 6),
    )),
    # a capture's cost in size (H125's open question): rival cities emptied and walked into, outside record 0
    "capture3": ("senior.sav", "Spanish", "Japanese", (
        Site("e-empty-3", (), ("Horsemen", 2, False, 0), None, city="Edo", people="Japanese", size=3, empty=True),
        Site("o-empty-2", (), ("Horsemen", 2, False, 0), None, city="Osaka", people="Japanese", size=2, empty=True),
        Site("h-empty-5", (), ("Horsemen", 2, False, 0), None, city="Hamburg", people="German", size=5, empty=True),
    )),
    # attack above defence in a city (H125's residual: every earlier city cell was Horsemen, A <= D): Knights against
    # Phalanx and Archers dug in, plain and veteran, in size-4 cities on grassland; Dragoons and Cannon against veteran
    # Phalanx dug in behind walls - run at King (--difficulty 3), none in record 0 (Kyoto)
    "city4ad": ("senior.sav", "Spanish", "Japanese", tuple(
        Site(name, ((defender, vet, True, 0),) * 3, (attacker, n, False, 0), "grassland", city=city, people=people,
             walls=walls, size=4)
        for name, city, people, defender, vet, attacker, n, walls in (
            ("knights-phalanx", "Edo", "Japanese", "Phalanx", False, "Knights", 8, False),
            ("knights-phalanx#2", "Hamburg", "German", "Phalanx", False, "Knights", 8, False),
            ("knights-phalanx-vet", "Osaka", "Japanese", "Phalanx", True, "Knights", 8, False),
            ("knights-phalanx-vet#2", "Leipzig", "German", "Phalanx", True, "Knights", 8, False),
            ("knights-archers", "Bokhara", "Mongol", "Archers", False, "Knights", 8, False),
            ("knights-archers-vet", "Samarkand", "Mongol", "Archers", True, "Knights", 8, False),
            ("dragoons-walls-vet", "Karakorum", "Mongol", "Phalanx", True, "Dragoons", 8, True),
            ("cannon-walls-vet", "Nishapur", "Mongol", "Phalanx", True, "Cannon", 6, True)))),
    "def3e": ("senior.sav", "Spanish", "Japanese", (
        Site("k-cf-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city="Kyoto",
             where="shore", people="Japanese", size=16),
        Site("e-cf-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city="Edo",
             where="shore", people="Japanese", size=16),
        Site("h-ctl-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None,
             city="Hamburg", where="shore", people="German", size=16),
        _c("o-samsdi-cruise", "Osaka", "Japanese", "Cruise Msl.", 8, MECH4 * 2, size=16),
        _c("o-samsdi-bomber", "Osaka", "Japanese", "Bomber", 6),
    )),
    "def3f": ("senior.sav", "Spanish", "Japanese", (              # the Coastal Fortress and dug in: on top or instead
        Site("e-cf-frigate-dug", (("Musketeers", False, True, 0),) * 6, ("Frigate", 10, False, 0), None, city="Edo",
             where="shore", people="Japanese", size=16),
        Site("h-ctl-frigate-dug", (("Musketeers", False, True, 0),) * 6, ("Frigate", 10, False, 0), None,
             city="Hamburg", where="shore", people="German", size=16),
    )),
    # the first city record (index 0): rec0base.sav is senior.sav with Kyoto (record 0) shrunk to size 1 and taken,
    # so destroyed, then three Spanish cities founded - Saragossa took record 0, Cadiz 26, Bilbao 27 - Coastal
    # Fortresses bought in Saragossa, Bilbao and Barcelona (18), and the Japanese the human player
    "rec0": ("rec0base.sav", "Japanese", "Spanish", tuple(
        Site(f"{tag}-frigate", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city=city,
             where="shore", people="Spanish", size=16)
        for tag, city in (("r0-cf", "Saragossa"), ("r27-cf", "Bilbao"), ("r18-cf", "Barcelona"),
                          ("r26-none", "Cadiz")))),
    # healing at the turn's change (`heal`): hurt units of ours, defenders on the site's tile and "attackers" beside it
    "heal3": ("senior.sav", "Spanish", "Japanese", (
        Site("heal-open", (("Mech. Inf.", False, True, 25),) * 2, ("Mech. Inf.", 0, False, 0), people="Spanish"),
        Site("heal-fortress", (("Mech. Inf.", False, True, 25),) * 2, ("Mech. Inf.", 0, False, 0), fortress=True,
             people="Spanish"),
        Site("heal-city", (("Mech. Inf.", False, True, 25),) * 2, ("Mech. Inf.", 2, False, 25), None,
             city="Salamanca", people="Spanish"),                    # in the city; beside it
        Site("heal-barracks", (("Mech. Inf.", False, True, 25),) * 2, ("Mech. Inf.", 2, False, 25), None,
             city="Valencia", people="Spanish"),
        Site("heal-port", (("Destroyer", False, False, 25),) * 2, ("Destroyer", 2, False, 25), None,
             city="Barcelona", people="Spanish", where="shore"),     # Port Facility; a ship beside it at sea
        Site("heal-port-none", (("Destroyer", False, False, 25),) * 2, ("Destroyer", 2, False, 25), None,
             city="Cordoba", people="Spanish", where="shore"),
        Site("heal-sea", (("Destroyer", False, False, 25),) * 2, ("Destroyer", 0, False, 0), None, where="sea",
             people="Spanish"),
        Site("heal-airport", (("Fighter", False, False, 15),) * 2, ("Fighter", 0, False, 0), None,
             city="Valladolid", people="Spanish"),
        Site("heal-air-city", (("Fighter", False, False, 15), ("Bomber", False, False, 15)), ("Fighter", 0, False, 0),
             None, city="Seville", people="Spanish"),
    )),
    "cfg3p": ("senior.sav", "Spanish", "Japanese", (            # the guide's Pikemen condition; fortress against air
        *copies(3, _o("pikemen-knights", "Pikemen", "Knights", 6),                          # move 2, hp 1, fp 1
                _o("pikemen-dragoons", "Pikemen", "Dragoons", 5),                          # move 2, hp 2
                _o("pikemen-chariot", "Pikemen", "Chariot", 6),
                _o("pikemen-elephant", "Pikemen", "Elephant", 6),
                _o("bomber-fortress", "Musketeers", "Bomber", 4, dug=True, fortress=True),
                _o("fighter-fortress", "Musketeers", "Fighter", 5, dug=True, fortress=True)),
    )),
    "def3b": ("senior.sav", "Spanish", "Japanese", (                # SAM and SDI together; Marines from a ship
        # each defender killed in a city takes a size point; a city of 2 is gone after two (seen in Kyoto)
        _c("samsdi-cruise", "Kyoto", "Japanese", "Cruise Msl.", 8, MECH4 * 2, size=16),
        _c("samsdi-bomber", "Kyoto", "Japanese", "Bomber", 6),
        _c("samsdi-fighter", "Kyoto", "Japanese", "Fighter", 6),
        Site("cf-frigate-undug", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None, city="Edo",
             where="shore", people="Japanese", size=16),
        Site("cf-marines", (), ("Marines", 3, False, 0), None, city="Edo", where="shore", people="Japanese",
             ship="Transport"),
        Site("ctl-frigate-undug", (("Musketeers", False, False, 0),) * 6, ("Frigate", 10, False, 0), None,
             city="Hamburg", where="shore", people="German", size=16),
        Site("ctl-marines", (), ("Marines", 3, False, 0), None, city="Hamburg", where="shore", people="German",
             ship="Transport"),
    )),
    # the computer attacks: barbarian Legions beside Musketeers of ours, fought out at the turn's change (`defend`)
    "barbatk": ("senior.sav", "Spanish", "Japanese", tuple(
        Site(f"barb-legion-{i}", (("Musketeers", False, False, 0),), ("Legion", 1, False, 0), people="Spanish",
             attacker_people="Barbarians") for i in range(12))),
    "gw3": ("senior.sav", "Spanish", "Japanese", (                  # the Great Wall and Sun Tzu ours (PREPS)
        _o("barb-r1", "Phalanx", "Horsemen", people="Barbarians"),
        _o("barb-legion", "Legion", "Legion", people="Barbarians"),
        _o("r1", "Phalanx", "Horsemen"),
        _o("suntzu-legion", "Warriors", "Legion", 12),
    )),
    "gwj3": ("senior.sav", "Spanish", "Japanese", (                 # the Great Wall the defenders' (PREPS)
        _c("gw-city", "Kyoto", "Japanese", "Horsemen", 24, (("Phalanx", True, True, 0),) * 3),
        _o("gw-open", "Phalanx", "Horsemen", dug=True),
        _c("gw-city-ship", "Osaka", "Japanese", "Frigate", 10, (("Phalanx", False, True, 0),) * 2, where="shore"),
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
    fixture = ROOT / "tools/fixtures" / base
    p = load(fixture if fixture.is_file() else OUT / base)
    cheat = Cheat(p)
    cheat.clear()
    cheat.on()
    if args.grid in PREPS:
        prepare(p, cheat, PREPS[args.grid], ours)
    for people in sorted({s.people or theirs for s in sites} - {"Barbarians", ours}):
        cheat.treaty(ours, people, contact=True, cease_fire=False, peace=False, war=True)
    cities = {c.name: Position(c.x, c.y) for c in p._raw.cities()}
    open_sites = [s for s in sites if s.city is None]
    pairs = iter(site_tiles(p, [s.where for s in open_sites], set()))
    placed: dict[str, tuple[Position, Position]] = {}
    for site in sites:
        if site.city is not None:
            d = cities[site.city]
            afloat = site.where == "shore"
            m = p._raw.map()
            s = next(t for t in (Position(d.x + 1, d.y - 1), Position(d.x + 1, d.y + 1), Position(d.x - 1, d.y - 1),
                                 Position(d.x - 1, d.y + 1), Position(d.x + 2, d.y), Position(d.x - 2, d.y),
                                 Position(d.x, d.y - 2), Position(d.x, d.y + 2))
                     if 0 <= t.x < m.width and 0 <= t.y < m.height
                     and not any((u.x, u.y) == (t.x, t.y) for u in p._raw.units())
                     and (m.tile(t.x, t.y).terrain == TERRAINS.index("ocean")) == afloat)
            if site.defenders or site.empty:
                cheat.destroy_units(d)
        else:
            d, s = next(pairs)
        placed[site.name] = (d, s)
        for kind, _, _, _ in site.defenders:
            cheat.create_unit(kind, d, site.people or theirs)
        if site.ship is not None:
            for _ in range(-(-site.attackers[1] // 8)):
                cheat.create_unit(site.ship, s, ours)
        for _ in range(site.attackers[1]):
            cheat.create_unit(site.attackers[0], s, site.attacker_people or ours)
        if site.fortress:
            cheat.terrain_features(d, fortress=True)
        if site.airbase:
            cheat.terrain_features(d, airbase=True)
        print(f"{site.name}: {d} from {s}")
    cheat.off()
    cheat.clear()
    if p.viewing_pieces():
        p.turn.resume_moving()
    out = OUT / f"{args.grid}.sav"
    OUT.mkdir(parents=True, exist_ok=True)
    export(p, out.name, out, container=str(INSTANCE["name"]))
    layout = find_layout(p, out.read_bytes())
    save = bytearray(out.read_bytes())
    raw = p._raw
    for site in sites:
        d, s = placed[site.name]
        if site.terrain is not None and site.where in ("land", "shore"):     # a city site's too where it names one
            set_terrain(save, layout, d.x, d.y, TERRAINS.index(site.terrain), site.river)
        here = sorted((u for u in raw.units() if (u.x, u.y) == (d.x, d.y)), key=lambda u: u.id)
        for u, (_, vet, dug, hurt) in zip(here, site.defenders if site.defenders else ()):
            set_unit(save, layout, u.id, veteran=vet, hp_lost=hurt, orders=FORTIFIED if dug else -1)
        for u in (u for u in raw.units() if (u.x, u.y) == (s.x, s.y)):
            set_unit(save, layout, u.id, veteran=site.attackers[2], hp_lost=site.attackers[3])
        if site.city is not None:
            index = next(c.index for c in raw.cities() if c.name == site.city)   # the record, free slots counted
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


def sent_away(options: Sequence[str]) -> str:
    """The EMISSARY question's "No. Send ... away." - not the last option, which where an embassy stands is "Check
    Intelligence" (the Foreign Minister's report then blocks the turn)."""
    return next(o for o in options if o.strip().strip('"').startswith(Line.NO))


def end_turn(p: Player) -> None:
    """Ends the turn and answers the turn's change until the player may move again: notices acknowledged, a city's
    news continued, a finished build's next choice left as the game offers it."""
    turn = p._raw.game().turn
    p.turn.end_turn()
    end = time.time() + 600
    while time.time() < end:
        a = p.turn.wait(timeout=5)
        d = p.dialog()
        if d is not None:
            if "Continue" in d.options:
                p.answer(option="Continue", button=d.buttons[0])
            elif d.section == "EMISSARY":                # a king asks for an audience: sent away
                p.answer(option=sent_away(d.options), button=d.buttons[0])
            elif d.section in ("PRODUCTION", "RESEARCH") or not d.options and d.buttons:
                p.answer(button=d.buttons[0])
            else:
                raise RuntimeError(f"a question at the turn's change: {d.section} {d.title!r} {d.options}")
            time.sleep(0.3)
            continue
        if p._raw.game().turn != turn and a.name in ("UNIT", "END_OF_TURN", "VIEWING"):
            p.turn.clear()
            return
        if p._raw.game().turn == turn and a.name == "END_OF_TURN":
            p.turn.end_turn()                    # End Player Turn with units left leads to the End of Turn prompt
    raise RuntimeError("the turn did not come back")


def prepare(p: Player, cheat: Any, prep: Prep, ours: str) -> None:
    """The base given `prep` (`Prep`): each people's advances, then its buys - one a city and turn, the people the
    human player until the turn's change (a build bought in a city the computer runs was not finished: Kyoto's
    Coastal Fortress, 96 of 80 shields, stayed unbuilt) - and the human player `ours` again."""
    for people in dict.fromkeys([t[0] for t in prep.techs] + [b[0] for b in prep.buys]):
        cheat.set_human(people)              # first: a computer's people given advances sends emissary after emissary
        for who, give_all, give, take in prep.techs:
            if who == people:
                cheat.techs(people, give_all=give_all, give=give, take=take)
        cheat.set_gold(people, 30000)
        cheat.clear()
        left = [(city, item) for who, city, item in prep.buys if who == people]
        while left:
            now, later = [], []
            for city, item in left:
                (later if any(c == city for c, _ in now) else now).append((city, item))
            for city, item in now:
                for attempt in range(3):         # the build read anew where it changed under the plan
                    try:
                        plan = p.production.plan(city).change(p.rulebook.buildable_named(item)).buy()
                        p.production.commit(plan)
                        break
                    except Exception as e:       # noqa: BLE001 - StaleSnapshot: the city's build moved meanwhile
                        print(f"  {city}: {type(e).__name__}: {e}; again", flush=True)
                        p.turn.close_city()
                        time.sleep(1)
                p.turn.close_city()
                print(f"{people} buy {item} in {city}", flush=True)
            cheat.off()
            end_turn(p)
            cheat.on()
            for city, item in now:
                c = next(c for c in p._raw.cities() if c.name == city)
                i = next(i for i, t in enumerate(p.rulebook.improvement_types) if t.name == item)
                got = i < len(c.improvements) * 8 and bool(c.improvements[i // 8] & (1 << i % 8))
                print(f"  {city}: {item} {'built' if got else 'not in the city bits (a wonder?)'}", flush=True)
            left = later
    cheat.set_human(ours)
    cheat.clear()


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
                    f = fight_once(p, at, site["kind"], f"{args.grid}/{name.split('#')[0]}", args.defender_human,
                                   staging)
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


def run_defend(args: argparse.Namespace) -> int:
    """The grid's sites fought by the computer: our units are its defenders (each site's `people` ours), its
    attackers the computer's, and the turn is ended while the sites' units are read raw again and again; each
    site's fight is recorded as it stood at the last read before our own turn began (our units heal then)."""
    sites = json.loads((OUT / f"{args.grid}.sites.json").read_text())
    save = OUT / f"{args.grid}.sav"
    if args.difficulty is not None:
        patched = bytearray(save.read_bytes())
        set_difficulty(patched, args.difficulty)
        save = OUT / f"{args.grid}-l{args.difficulty}.sav"
        save.write_bytes(bytes(patched))
    out = OUT / f"{args.grid}.jsonl"
    units = None
    for n in range(args.loads):
        p = load(save)
        raw = p._raw
        units = p.rulebook.unit_of
        me = p.view.my_civ
        level = raw.game().difficulty
        pairs = {name: (Position(*v["target"]), Position(*v["staging"])) for name, v in sites.items()}
        first = {name: (on_tile(p, d), on_tile(p, a)) for name, (d, a) in pairs.items()}
        last = dict(first)
        turn = raw.game().turn
        p.turn.end_turn()
        pressed = time.time()
        end = time.time() + 600
        while time.time() < end:
            try:
                g = raw.game()
                if g.turn != turn and g.current_civ == me:
                    break
                if g.turn == turn and time.time() > pressed + 3 and p.turn.attention().name == "END_OF_TURN":
                    p.turn.end_turn()            # End Player Turn with units left leads to the End of Turn prompt
                    pressed = time.time()
                q = p.dialog()
                if q is not None:                # the turn's notices (a unit lost, a city's news) answered
                    if "Continue" in q.options:
                        p.answer(option="Continue", button=q.buttons[0])
                    elif q.section == "EMISSARY":
                        p.answer(option=sent_away(q.options), button=q.buttons[0])
                    elif not q.options and q.buttons:
                        p.answer(button=q.buttons[0])
                snap = {name: (on_tile(p, d), on_tile(p, a)) for name, (d, a) in pairs.items()}
            except Exception:                    # noqa: BLE001 - a read torn by the game's own work: read again
                continue
            last = snap
            time.sleep(0.05)
        records = 0
        for name, ((d0, a0), (d1, a1)) in ((k, (first[k], last[k])) for k in pairs):
            if not d0 or not a0:
                continue
            dd, aa = d0[0], a0[0]
            d_after = next((x for x in d1 if x[0] == dd[0]), None)
            a_after = next((x for x in a1 + d1 if x[0] == aa[0]), None)
            moved = d_after is None or d_after[3] != dd[3] or a_after is None or a_after[3] != aa[3]
            if not moved:
                continue
            ua, ud = units(aa[1]), units(dd[1])
            f = Fight(scenario=f"{args.grid}/{name.rsplit('-', 1)[0]}",
                      attacker=Side(stats(ua), aa[2], aa[3], None if a_after is None else a_after[3]),
                      defender=Side(stats(ud), dd[2], dd[3], None if d_after is None else d_after[3]),
                      won=d_after is None, terrain=Terrain(TERRAINS[raw.map().tile(pairs[name][0].x,
                                                                                  pairs[name][0].y).terrain]),
                      river=raw.map().tile(pairs[name][0].x, pairs[name][0].y).river, walls=False, in_city=False,
                      fortified=dd[4] == FORTIFIED, difficulty=level, defender_human=True, defender_owner=me,
                      attacker_vet_after=None if a_after is None else a_after[2])
            with out.open("a") as fh:
                fh.write(json.dumps(f.to_json()) + "\n")
            records += 1
        print(f"load {n + 1} (level {level}): {records} fights of the computer's", flush=True)
    return 0


def run_heal(args: argparse.Namespace) -> int:
    """Our hurt units on the grid's tiles read raw before and after the turn's change: the hit points each healed
    (arena/combatlab/GRID-heal.jsonl, one line a unit)."""
    sites = json.loads((OUT / f"{args.grid}.sites.json").read_text())
    out = OUT / f"{args.grid}-heal.jsonl"
    for n in range(args.loads):
        p = load(OUT / f"{args.grid}.sav")
        me = p.view.my_civ
        tiles = {(name, role): Position(*v[key]) for name, v in sites.items()
                 for role, key in (("on", "target"), ("beside", "staging"))}
        before = {k: [u for u in on_tile(p, t) if u[5] == me] for k, t in tiles.items()}
        end_turn(p)
        rows = 0
        for (name, role), t in tiles.items():
            now = {u[0]: u for u in on_tile(p, t)}
            for u in before[(name, role)]:
                if u[3] == 0:
                    continue
                kind = p.rulebook.unit_of(u[1])
                a = now.get(u[0])
                with out.open("a") as fh:
                    fh.write(json.dumps({"site": name, "where": role, "kind": kind.name, "domain": kind.domain.value,
                                         "hp": kind.hit_points * 10, "lost_before": u[3],
                                         "lost_after": None if a is None else a[3]}) + "\n")
                rows += 1
        print(f"load {n + 1}: {rows} units read", flush=True)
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
    b.add_argument("--instance", type=int, default=0, help="0 the dev instance; N its own lab container")
    g = sub.add_parser("grid", help="fight a grid's sites, load after load")
    g.add_argument("grid")
    g.add_argument("--loads", type=int, default=1)
    g.add_argument("--fights", type=int, default=30, help="at most this many fights a site and load")
    g.add_argument("--difficulty", type=int, help="the level written into the save: 0 Chieftain .. 5 Deity")
    g.add_argument("--only", help="these sites alone, by name, comma-separated")
    g.add_argument("--defender-human", action="store_true")
    dfn = sub.add_parser("defend", help="the computer attacks the grid's sites at the turn's change")
    dfn.add_argument("grid")
    dfn.add_argument("--loads", type=int, default=1)
    dfn.add_argument("--difficulty", type=int)
    dfn.add_argument("--instance", type=int, default=0)
    hl = sub.add_parser("heal", help="our hurt units on the grid's tiles before and after the turn's change")
    hl.add_argument("grid")
    hl.add_argument("--loads", type=int, default=1)
    hl.add_argument("--instance", type=int, default=0)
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
    if args.cmd in ("run", "grid", "build", "defend", "heal"):
        use_instance(args.instance)
    if args.cmd == "build":
        if args.list or not args.grid:
            for name, (base, ours, theirs, sites) in GRIDS.items():
                print(f"{name}: {len(sites)} sites from {base}, {ours} against {theirs}: "
                      + ", ".join(s.name for s in sites))
            return 0
        return build(args)
    return {"run": run, "report": report, "grid": run_grid, "bvb": run_bvb, "defend": run_defend,
            "heal": run_heal}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
