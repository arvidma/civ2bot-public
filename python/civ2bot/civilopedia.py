"""What a player knows from the Civilopedia and the game manual: terrain yields and the rules of combat.

The rulebook (`rulebook.py`) reads the unit, improvement and advance tables from the game itself. The terrain table
and the combat rules are not read: they are the ones the Civilopedia (Terrain) and the manual describe for the
standard rules. A scenario with changed terrain rules makes values computed here less accurate, not wrong in kind.

The game never shows the odds of a battle; a human player estimates them from the same numbers - attack, defence,
hit points, firepower, veteran status and the ground - so a bot may too.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Collection, Iterable, Mapping, Protocol

from .rulebook import Ability, Domain, UnitRules, UnitType
from .world import Government, Improvement, KnownCity, Position, Terrain, World, WorldMap

#: the unit kinds that found cities and improve the land (standard rules)
SETTLER_KINDS: tuple[str, ...] = ("Settlers", "Engineers")


@dataclass(frozen=True)
class Yield:
    food: int
    shields: int
    trade: int


#: Civilopedia → Terrain: food / shields / trade without improvements (standard rules, no special resource)
BASE_YIELD: Mapping[Terrain, Yield] = {
    Terrain.DESERT: Yield(0, 1, 0), Terrain.PLAINS: Yield(1, 1, 0), Terrain.GRASSLAND: Yield(2, 0, 0),
    Terrain.FOREST: Yield(1, 2, 0), Terrain.HILLS: Yield(1, 0, 0), Terrain.MOUNTAINS: Yield(0, 1, 0),
    Terrain.TUNDRA: Yield(1, 0, 0), Terrain.GLACIER: Yield(0, 0, 0), Terrain.SWAMP: Yield(1, 0, 0),
    Terrain.JUNGLE: Yield(1, 0, 0), Terrain.OCEAN: Yield(1, 0, 2),
}
#: Civilopedia → Terrain: the yield of a tile with a special resource (the terrain's first and second special, as the
#: map draws them): Oasis and Oil, Buffalo and Wheat, Pheasant and Silk ... A grassland's special is its shield.
SPECIAL_YIELD: Mapping[tuple[Terrain, int], Yield] = {
    (Terrain.DESERT, 1): Yield(3, 1, 0), (Terrain.DESERT, 2): Yield(0, 4, 0),          # Oasis, Oil
    (Terrain.PLAINS, 1): Yield(1, 3, 0), (Terrain.PLAINS, 2): Yield(3, 1, 0),          # Buffalo, Wheat
    (Terrain.GRASSLAND, 1): Yield(2, 1, 0),                                            # Resources (a shield)
    (Terrain.FOREST, 1): Yield(3, 2, 0), (Terrain.FOREST, 2): Yield(1, 2, 3),          # Pheasant, Silk
    (Terrain.HILLS, 1): Yield(1, 2, 0), (Terrain.HILLS, 2): Yield(1, 0, 4),            # Coal, Wine
    (Terrain.MOUNTAINS, 1): Yield(0, 1, 6), (Terrain.MOUNTAINS, 2): Yield(0, 4, 0),    # Gold, Iron
    (Terrain.TUNDRA, 1): Yield(3, 1, 0), (Terrain.TUNDRA, 2): Yield(2, 0, 3),          # Game, Furs
    (Terrain.GLACIER, 1): Yield(1, 1, 4), (Terrain.GLACIER, 2): Yield(0, 4, 0),        # Ivory, Oil
    (Terrain.SWAMP, 1): Yield(1, 4, 0), (Terrain.SWAMP, 2): Yield(3, 0, 4),            # Peat, Spice
    (Terrain.JUNGLE, 1): Yield(1, 0, 4), (Terrain.JUNGLE, 2): Yield(4, 0, 1),          # Gems, Fruit
    (Terrain.OCEAN, 1): Yield(3, 0, 2), (Terrain.OCEAN, 2): Yield(2, 1, 2),            # Fish, Whales
}


def special_resource(x: int, y: int, terrain: Terrain, no_resource: bool, seed: int) -> int:
    """Which special resource the map draws on tile (x, y): 0 none, 1 or 2 the terrain's first or second. The game
    places them by a fixed pattern of the coordinates and the map's resource seed (64 patterns: specials a
    knight's move apart in bands), except where the map marks a tile as having none; a grassland's shield follows a
    pattern of its own. What the player sees on the map, worked out as the game works it out (civ2.exe, the special
    and the grassland shield of a tile: 0x5B8EE1, 0x40BCB0)."""
    a = (x + y) >> 1
    b = x - a
    if terrain is Terrain.GRASSLAND:
        return 1 if (-x - a) & 2 == 0 else 0
    if no_resource:
        return 0
    if (b & 3) * 4 + (a & 3) != ((a >> 2) * 11 + (b >> 2) * 13 + seed) & 0xF:
        return 0
    m = 1 << ((seed >> 4) & 3)
    return 2 if m & a == m & b else 1


def hut(x: int, y: int, terrain: Terrain, visited: bool, seed: int) -> bool:
    """Whether the map draws a village (a hut) on tile (x, y): the game places them by the pattern of the special
    resources, one tile in thirty-two, on land nobody has set foot on - a tile keeps who last stood on it (the
    owner nibble of its sixth byte, nobody = 15), and the first visitor takes the hut. What the player sees on the
    map, worked out as the game works it out (civ2.exe, the village of a tile: 0x5B8FFA; the tile's last visitor:
    0x5B8A1D)."""
    if terrain is Terrain.OCEAN or visited:
        return False
    a = (x + y) >> 1
    b = x - a
    return (b & 3) * 4 + (a & 3) == ((a >> 2) * 11 + (b >> 2) * 13 + seed + 8) & 0x1F


#: Civilopedia → Terrain (the standard rules' terrain table): what irrigation and a mine add, and the settler-turns
#: they take; a road adds trade on desert, plains and grassland and takes the terrain's movement cost times two
IRRIGATION_BONUS: Mapping[Terrain, int] = {Terrain.DESERT: 1, Terrain.PLAINS: 1, Terrain.GRASSLAND: 1,
                                           Terrain.HILLS: 1, Terrain.TUNDRA: 1}
IRRIGATION_TURNS: Mapping[Terrain, int] = {Terrain.DESERT: 5, Terrain.PLAINS: 5, Terrain.GRASSLAND: 5,
                                           Terrain.HILLS: 10, Terrain.TUNDRA: 10}
MINE_BONUS: Mapping[Terrain, int] = {Terrain.DESERT: 1, Terrain.HILLS: 3, Terrain.MOUNTAINS: 1, Terrain.GLACIER: 1}
MINE_TURNS: Mapping[Terrain, int] = {Terrain.DESERT: 5, Terrain.HILLS: 10, Terrain.MOUNTAINS: 10, Terrain.GLACIER: 15}
#: Civilopedia → Terrain (the standard rules' terrain table, RULES.TXT @TERRAIN): the terrain the Irrigate and the Mine
#: key make of a terrain they change rather than improve ("Change to Forest" in the Orders menu), and the settler-turns
#: it takes; the irrigation, mine and farmland go with the old terrain, a road and railroad stay
IRRIGATION_CHANGE: Mapping[Terrain, tuple[Terrain, int]] = {Terrain.FOREST: (Terrain.PLAINS, 5),
                                                            Terrain.SWAMP: (Terrain.GRASSLAND, 15),
                                                            Terrain.JUNGLE: (Terrain.GRASSLAND, 15)}
MINE_CHANGE: Mapping[Terrain, tuple[Terrain, int]] = {Terrain.GRASSLAND: (Terrain.FOREST, 10),
                                                      Terrain.PLAINS: (Terrain.FOREST, 15),
                                                      Terrain.SWAMP: (Terrain.FOREST, 15),
                                                      Terrain.JUNGLE: (Terrain.FOREST, 15)}


def terrain_changes(terrain: Terrain) -> tuple[tuple[Terrain, int], ...]:
    """What the Irrigate and the Mine key can change the terrain to, each with its settler-turns (one per key)."""
    return tuple(c for table in (IRRIGATION_CHANGE, MINE_CHANGE) if (c := table.get(terrain)) is not None)


MOVE_COST: Mapping[Terrain, int] = {Terrain.DESERT: 1, Terrain.PLAINS: 1, Terrain.GRASSLAND: 1, Terrain.FOREST: 2,
                                    Terrain.HILLS: 2, Terrain.MOUNTAINS: 3, Terrain.TUNDRA: 1, Terrain.GLACIER: 2,
                                    Terrain.SWAMP: 2, Terrain.JUNGLE: 2}
ROAD_TRADE: frozenset[Terrain] = frozenset({Terrain.DESERT, Terrain.PLAINS, Terrain.GRASSLAND})
ROAD_TURNS_PER_MOVE = 2              # settler-turns a road takes, per move the terrain costs ...
RAILROAD_TURNS_PER_MOVE = 3          # ... and a railroad on the road


def road_turns(terrain: Terrain) -> int:
    """Settler-turns a road takes on the terrain: its movement cost times two."""
    return ROAD_TURNS_PER_MOVE * MOVE_COST.get(terrain, 1)


def railroad_turns(terrain: Terrain) -> int:
    """Settler-turns a railroad takes on a road on the terrain: its movement cost times three."""
    return RAILROAD_TURNS_PER_MOVE * MOVE_COST.get(terrain, 1)


#: Civilopedia → Terrain: defence multiplier
TERRAIN_DEFENSE: Mapping[Terrain, float] = {Terrain.HILLS: 2.0, Terrain.MOUNTAINS: 3.0, Terrain.FOREST: 1.5,
                                            Terrain.JUNGLE: 1.5, Terrain.SWAMP: 1.5}
RIVER_DEFENSE = 1.5


def tile_yield(terrain: Terrain, river: bool, improvements: frozenset[Improvement] = frozenset(),
               city_center: bool = False, special: int = 0) -> Yield:
    """A tile's yield from its terrain, its special resource (`special_resource`), its river and the improvements
    on it (no government's penalty - see `govern`). A city's own tile is irrigated by itself and makes at least one
    shield."""
    base = SPECIAL_YIELD.get((terrain, special), BASE_YIELD[terrain]) if special else BASE_YIELD[terrain]
    food, shields, trade = base.food, base.shields, base.trade
    if city_center or Improvement.IRRIGATION in improvements or Improvement.FARMLAND in improvements:
        food += IRRIGATION_BONUS.get(terrain, 0)
    if Improvement.MINING in improvements:
        shields += MINE_BONUS.get(terrain, 0)
    if (Improvement.ROAD in improvements or Improvement.RAILROAD in improvements) and terrain in ROAD_TRADE:
        trade += 1
    if river:
        trade += 1
    if city_center:
        shields = max(1, shields)
    if Improvement.RAILROAD in improvements:
        shields += shields // 2                   # a railroad adds half the shields
    if Improvement.POLLUTION in improvements:
        food, shields, trade = food - food // 2, shields - shields // 2, trade - trade // 2   # pollution halves them
    return Yield(food, shields, trade)


@dataclass(frozen=True)
class GovernmentRules:
    """Civilopedia → Governments: what a government does to the land, the realm's upkeep and its citizens."""
    tile_penalty: bool               # one less of any yield above two (despotism, anarchy)
    trade_bonus: bool                # one more trade on a tile that makes any (republic, democracy)
    settler_food: int                # food a settler eats a turn from its home city (two from Communism on: RULES.TXT
                                     # @COSMIC; the PEDIA's one for Communism is not what the city window shows)
    free_units: int                  # units a city keeps without paying shields (`free_support`)
    science: float                   # the share of the science rate's beakers that goes to research
    science_cap: float = 1.0         # the highest science rate allowed (Fundamentalism: half, RULES.TXT @COSMIC)
    martial_law: int = 0             # unhappy citizens each military unit in a city makes content (at most
                                     # MARTIAL_LAW_UNITS of them count) - the game's rule, in no rules file
    war_weariness: int = 0           # unhappy citizens each unit in the field (out of its city's reach) makes
    weariness_free: int = 0          # ... of a city's units in the field, the first that make no one unhappy (a republic's
                                     # first: "each military unit after the first", PEDIA.TXT, as the Happy panel shows)
    free_by_size: bool = False       # the free units are the city's size, not `free_units` (despotism, anarchy: "each
                                     # unit above the city size costs one shield", PEDIA.TXT, as the Support box shows)
    senate: bool = False             # a senate that forces cease-fires and peace
    rapture_growth: bool = False     # a celebrating city of RAPTURE_MIN_SIZE or more grows a citizen a turn
    tithes: bool = False             # the calming works pay gold instead (`tithes`), and no citizen is unhappy


GOVERNMENT_RULES: Mapping[Government, GovernmentRules] = {
    Government.ANARCHY: GovernmentRules(True, False, 1, 3, 0.0, martial_law=1, free_by_size=True),
    Government.DESPOTISM: GovernmentRules(True, False, 1, 3, 1.0, martial_law=1, free_by_size=True),
    Government.MONARCHY: GovernmentRules(False, False, 1, 3, 1.0, martial_law=1),
    Government.COMMUNISM: GovernmentRules(False, False, 2, 3, 1.0, martial_law=2),
    Government.FUNDAMENTALISM: GovernmentRules(False, False, 2, 10, 0.5, science_cap=0.5, tithes=True),
    Government.REPUBLIC: GovernmentRules(False, True, 2, 0, 1.0, war_weariness=1, weariness_free=1, senate=True,
                                         rapture_growth=True),
    Government.DEMOCRACY: GovernmentRules(False, True, 2, 0, 1.0, war_weariness=2, senate=True, rapture_growth=True),
}
MARTIAL_LAW_UNITS = 3                # the units in a city whose martial law counts, at most


def free_support(government: "Government", size: int) -> int:
    """The units a city of `size` supports without shields under the government, as the city window's Support box
    shows it: despotism and anarchy as many as the city's citizens (a city of 2 pays a shield for its third unit;
    measured, docs/reference/game-internals.md "Unit support and discontent"), the others their fixed number."""
    rules = GOVERNMENT_RULES[government]
    return size if rules.free_by_size else rules.free_units

#: Fundamentalism's tithes: the gold each calming work brings instead of the citizens it would make content
#: ("tithes equal to the number of citizens they would otherwise convert", Describe.txt; the figures, PEDIA.TXT)
TITHE_TEMPLE = 2                     # four with the Oracle
TITHE_COLOSSEUM = 3
TITHE_COLOSSEUM_ELECTRONICS = 4
TITHE_CATHEDRAL = 4                  # Michelangelo's Chapel a Cathedral in every city
TITHE_CATHEDRAL_COMMUNISM = 3


def tithes(temple: bool, colosseum: bool, cathedral: bool, oracle: bool = False, electronics: bool = False,
           communism: bool = False, michelangelo: bool = False) -> int:
    """The gold a city's calming works tithe a turn under Fundamentalism, as the city window's tax column shows it."""
    gold = 0
    if temple:
        gold += TITHE_TEMPLE * (2 if oracle else 1)
    if colosseum:
        gold += TITHE_COLOSSEUM_ELECTRONICS if electronics else TITHE_COLOSSEUM
    if cathedral or michelangelo:
        gold += TITHE_CATHEDRAL_COMMUNISM if communism else TITHE_CATHEDRAL
    return gold


# --- the citizens' mood ----------------------------------------------------------------------
LUXURIES_PER_STEP = 2                # luxuries that move a citizen one step (content → happy, unhappy → content);
                                     # an entertainer makes as many
RAPTURE_MIN_SIZE = 3                 # the smallest city that celebrates


def in_disorder(happy: int, unhappy: int, angry: int) -> bool:
    """A city riots when its unhappy citizens outnumber the happy ones (an angry one counts twice)."""
    return unhappy + 2 * angry > happy


def happy_to_celebrate(size: int) -> int:
    """The happy citizens a city needs to celebrate ("We Love the King Day"): half of them, rounded up."""
    return -(-size // 2)


def celebrates(size: int, happy: int, unhappy: int, angry: int) -> bool:
    """Whether a city celebrates: size RAPTURE_MIN_SIZE or more, at least half its citizens happy and none unhappy."""
    return size >= RAPTURE_MIN_SIZE and happy >= happy_to_celebrate(size) and unhappy == 0 and angry == 0


def govern(y: Yield, government: "Government | None") -> Yield:
    """A tile's yield under a government: despotism and anarchy take one from any yield above two, a republic and a
    democracy add one trade where there is any. None: no government's effect (the raw yield)."""
    rules = GOVERNMENT_RULES.get(government) if government is not None else None
    if rules is None:
        return y
    food, shields, trade = y.food, y.shields, y.trade
    if rules.tile_penalty:
        food, shields, trade = (v - 1 if v > 2 else v for v in (food, shields, trade))
    if rules.trade_bonus and trade > 0:
        trade += 1
    return Yield(food, shields, trade)


def despotism(y: Yield) -> Yield:
    """Despotism (and anarchy) take one from any yield above two."""
    return govern(y, Government.DESPOTISM)


# --- combat -------------------------------------------------------------------------------
#: the manual's multipliers of a defender's strength
VETERAN = 1.5                        # a veteran attacks and defends half as well again
FORTIFIED = 1.5                      # a defender dug in, or inside a city (where the walls do not count)
CITY_WALLS = 3.0                     # City Walls against ground attackers that do not ignore them; instead of FORTIFIED
COASTAL_FORTRESS = 2.0               # a Coastal Fortress against ships
SAM_BATTERY = 2.0                    # a SAM Missile Battery against aircraft (and missiles, which fly)
VS_AIR = 2.0                         # a unit with "double defense vs air" (the AEGIS Cruiser) against aircraft
VS_HORSE = 0.5                       # a unit with "double defense vs horse" (Pikemen) against a mounted attacker gains
                                     # half its defence (the game adds defence/2, not the x2 RULES.TXT's comment says)
#: a mounted attacker, as the game's combat tests it (civ2.exe 0x580616): a ground unit of two moves now and one hit
#: point (10): Horsemen, Chariot, Elephant, Crusaders, Knights - not Dragoons or Cavalry (2 hit points)
HORSE_MOVES = 2
HORSE_HIT_POINTS = 1
#: the rules' road multiplier: the steps a move buys along a road, in which the game also cuts a hurt unit's moves
MOVE_STEPS = 3


class Combatant(Protocol):
    """What a battle turns on; `rulebook.UnitType` has it, and so may a bot's own reduction of it."""
    @property
    def domain(self) -> Domain: ...
    @property
    def attack(self) -> int: ...
    @property
    def defense(self) -> int: ...
    @property
    def hit_points(self) -> int: ...
    @property
    def firepower(self) -> int: ...
    @property
    def moves(self) -> int: ...
    @property
    def abilities(self) -> frozenset[Ability]: ...


@dataclass(frozen=True)
class Fighter:
    strength: float          # attack for the attacker, defence (with all multipliers) for the defender
    hit_points: int          # remaining, in combat units (10 per Civilopedia hit point)
    firepower: int


def moves_now(unit: Combatant, damage: int) -> int:
    """A ground unit's moves a turn as hurt by `damage` (combat hit points lost, the health bar the map draws), by the
    game's move allowance (civ2.exe 0x5B2A39, normal combat): the type's steps x the hit points left / its hit points,
    rounded up to a whole move, at least one. Knights (2 moves, 10 hit points) move 2 down to 7 hit points left, 1
    below. Simplified Combat cuts nothing; this is normal combat."""
    full = unit.hit_points * 10
    if damage <= 0 or full <= 0:
        return unit.moves
    steps = unit.moves * MOVE_STEPS * max(0, full - damage) // full
    return max(1, -(-steps // MOVE_STEPS))


def is_mounted(unit: Combatant, damage: int = 0) -> bool:
    """An attacker "double defense vs horse" (Pikemen) holds against, by the game's own test (0x580616): a ground unit
    that attacks, of one hit point, moving exactly two now (`moves_now`) - a hurt Knights moving one is met by the
    Pikemen's plain defence."""
    return unit.domain is Domain.GROUND and unit.attack > 0 and unit.hit_points == HORSE_HIT_POINTS \
        and moves_now(unit, damage) == HORSE_MOVES


def walls_stop(attacker: Combatant) -> bool:
    """The attackers City Walls stand against: ground units that do not ignore them (the Howitzer does)."""
    return attacker.domain is Domain.GROUND and Ability.IGNORES_WALLS not in attacker.abilities


def coastal_stops(attacker: Combatant) -> bool:
    """... a Coastal Fortress: ships."""
    return attacker.domain is Domain.SEA


def sam_stops(attacker: Combatant) -> bool:
    """... a SAM Missile Battery: aircraft and missiles."""
    return attacker.domain is Domain.AIR


def shore_bombardment(attacker: Combatant, defender: Combatant) -> bool:
    """A ship attacking a unit ashore: both fight at a firepower of one."""
    return attacker.domain is Domain.SEA and defender.domain is not Domain.SEA


def whole_stack_dies(in_city: bool, fortress: bool) -> bool:
    """Whether the units on the tile all die with their defender when it loses: everywhere but in a city or a
    fortress."""
    return not in_city and not fortress


def attack_odds(attacker: Fighter, defender: Fighter) -> float:
    """Probability that the attacker wins (Civ2 combat: every round, the attacker wins it with probability
    A / (A + D), and the loser of the round loses the winner's firepower in hit points, until one side is at zero)."""
    if attacker.strength <= 0:
        return 0.0
    if defender.strength <= 0:
        return 1.0
    p = attacker.strength / (attacker.strength + defender.strength)
    a_rounds = -(-attacker.hit_points // defender.firepower)       # rounds the attacker can lose
    d_rounds = -(-defender.hit_points // attacker.firepower)
    return _win(round(p, 6), a_rounds, d_rounds)


@lru_cache(maxsize=4096)
def _win(p: float, a: int, d: int) -> float:
    """P(the defender's d lost rounds come before the attacker's a) – the negative binomial, iteratively."""
    # probability that the attacker wins exactly d rounds before losing a: Σ_{k<a} C(d-1+k, k) p^d (1-p)^k
    q = 1.0 - p
    total, term = 0.0, p ** d
    for k in range(a):
        total += term
        term *= q * (d + k) / (k + 1)
    return min(1.0, total)


def fight_out(rng: random.Random, attacker: Fighter, defender: Fighter) -> tuple[bool, int, int]:
    """One battle fought round by round as the game fights it (`attack_odds`'s model), on the caller's random
    numbers: (the attacker won, the attacker's hit points left, the defender's hit points left)."""
    p = attacker.strength / (attacker.strength + defender.strength) if attacker.strength > 0 else 0.0
    a_hp, d_hp = attacker.hit_points, defender.hit_points
    while a_hp > 0 and d_hp > 0:
        if rng.random() < p:
            d_hp -= attacker.firepower
        else:
            a_hp -= defender.firepower
    return d_hp <= 0, max(0, a_hp), max(0, d_hp)


def defense_strength(unit: Combatant, terrain: Terrain | None, river: bool = False, fortified: bool = False,
                     veteran: bool = False, walls: bool = False, in_city: bool = False, *,
                     attacker: Combatant | None = None, attacker_damage: int = 0, coastal: bool = False,
                     sam: bool = False) -> float:
    """A defender's strength with the ground, the river, veteran status and walls or fortification (the manual's
    multipliers; walls count for ground defenders only and replace fortification). Against a known `attacker` the
    rules that turn on it count too: the walls only against one they stop (`walls_stop`), a Coastal Fortress
    (`coastal`) against ships, a SAM Missile Battery (`sam`) against aircraft, "double defense vs air" against
    aircraft and "double defense vs horse" against a mounted attacker (`is_mounted`, hurt by `attacker_damage`)."""
    s = float(unit.defense)
    s *= TERRAIN_DEFENSE.get(terrain, 1.0) if terrain is not None else 1.0
    if river:
        s *= RIVER_DEFENSE
    if veteran:
        s *= VETERAN
    if attacker is not None:
        walls = walls and walls_stop(attacker)
        if coastal and coastal_stops(attacker):
            s *= COASTAL_FORTRESS
        if sam and sam_stops(attacker):
            s *= SAM_BATTERY
        if attacker.domain is Domain.AIR and Ability.DOUBLE_DEFENSE_VS_AIR in unit.abilities:
            s *= VS_AIR
        if Ability.DOUBLE_DEFENSE_VS_HORSE in unit.abilities and is_mounted(attacker, attacker_damage):
            s *= 1.0 + VS_HORSE
    if walls and unit.domain is Domain.GROUND:
        s *= CITY_WALLS
    elif fortified or in_city:
        s *= FORTIFIED
    return s


def strengths(attacker: Combatant, defender: Combatant, terrain: Terrain | None, *, river: bool = False,
              fortified: bool = False, walls: bool = False, coastal: bool = False, sam: bool = False,
              in_city: bool = False, attacker_veteran: bool = False, defender_veteran: bool = False,
              attacker_damage: int = 0, defender_damage: int = 0) -> tuple[Fighter, Fighter]:
    """The two sides of one battle as the game weighs them: the attack (veteran status), the defence
    (`defense_strength` against this attacker: the ground, fortification, the city's walls, Coastal Fortress and SAM
    Missile Battery where `walls`/`coastal`/`sam`, the defender's abilities), the hit points left (damage in combat
    hit points, 10 per Civilopedia hit point) and the firepower - one on both sides where a ship attacks the shore."""
    fire_a, fire_d = max(1, attacker.firepower), max(1, defender.firepower)
    if shore_bombardment(attacker, defender):
        fire_a = fire_d = 1
    a = Fighter(attacker.attack * (VETERAN if attacker_veteran else 1.0),
                max(1, max(1, attacker.hit_points) * 10 - attacker_damage), fire_a)
    d = Fighter(defense_strength(defender, terrain, river, fortified, defender_veteran, walls, in_city,
                                 attacker=attacker, attacker_damage=attacker_damage, coastal=coastal, sam=sam),
                max(1, max(1, defender.hit_points) * 10 - defender_damage), fire_d)
    return a, d


def fight(attacker: Combatant, defender: Combatant, terrain: Terrain | None, *, river: bool = False,
          fortified: bool = False, walls: bool = False, coastal: bool = False, sam: bool = False,
          in_city: bool = False, attacker_veteran: bool = False, defender_veteran: bool = False,
          attacker_damage: int = 0, defender_damage: int = 0) -> float:
    """The attacker's chance of winning one battle (`strengths`, `attack_odds`). `walls`, `coastal`, `sam`: the
    defences of the defender's city; each counts only against the attackers it stops."""
    return attack_odds(*strengths(attacker, defender, terrain, river=river, fortified=fortified, walls=walls,
                                  coastal=coastal, sam=sam, in_city=in_city, attacker_veteran=attacker_veteran,
                                  defender_veteran=defender_veteran, attacker_damage=attacker_damage,
                                  defender_damage=defender_damage))


def best_defender(battles: Iterable[tuple[Fighter, Fighter]]) -> int:
    """Which of a tile's defenders the game sends against an attacker: given each one's battle with it (`strengths`),
    the index of the one the attacker is least likely to beat - the first of equals. -1 for an empty tile."""
    best, chance = -1, 2.0
    for i, (a, d) in enumerate(battles):
        c = attack_odds(a, d)
        if c < chance:
            best, chance = i, c
    return best


# --- movement: one step, as the rules count it -----------------------------------------------------------------
class Placed(Protocol):
    """A unit somebody else owns, where it stands: `world.SightedUnit` and `kit.Sighting` have it."""
    @property
    def kind(self) -> UnitType: ...
    @property
    def owner(self) -> int: ...
    @property
    def position(self) -> Position: ...


def step_cost(world_map: WorldMap, a: Position, b: Position, cities: Collection[Position],
              alpine: bool = False) -> float:
    """The moves a land unit spends stepping from `a` to the next tile `b`: nothing along a railroad (both tiles have
    it, or a city at one end), a third (1 / MOVE_STEPS) along a road (both tiles have one; a city's tile is a road),
    else the terrain's cost (MOVE_COST) - a river changes nothing. `alpine` (Alpine Troops): every step as on a road,
    but the railroad's. Infinite where either tile is unknown or `b` is water. `cities`: every city's tile, ours and
    the ones we know."""
    ta, tb = world_map.get(a), world_map.get(b)
    if ta is None or tb is None or not tb.terrain.is_land:
        return float("inf")
    rail_a = Improvement.RAILROAD in ta.improvements
    rail_b = Improvement.RAILROAD in tb.improvements
    road_a = rail_a or Improvement.ROAD in ta.improvements or a in cities
    road_b = rail_b or Improvement.ROAD in tb.improvements or b in cities
    if (rail_a or a in cities) and (rail_b or b in cities) and (rail_a or rail_b):
        return 0.0
    if (road_a and road_b) or alpine:
        return 1.0 / MOVE_STEPS
    return float(MOVE_COST.get(tb.terrain, 1))


def heeds_zones(kind: UnitRules) -> bool:
    """Whether zones of control hold the unit: a land unit without "ignores zones of control" (GAME.TXT @ZOC; the
    Diplomat, the Caravan, the Explorer, Partisans ... ignore them, and air and sea units neither cast nor heed one)."""
    return kind.domain is Domain.GROUND and Ability.IGNORES_ZOC not in kind.abilities


def zone_owners(world_map: WorldMap, units: Iterable[Placed], cities: Iterable[KnownCity],
                binds: Callable[[int], bool]) -> dict[Position, frozenset[int]]:
    """Each tile in a zone of control, with the powers whose units cast it: the tiles next to a land unit of a power
    whose zone binds us (`binds`: not ourselves, not an ally - at peace too) and next to a foreign city the map flags
    as manned (`KnownCity.occupied`: the units inside are not drawn, but they cast their zone as any)."""
    zones: dict[Position, set[int]] = {}
    for u in units:
        if binds(u.owner) and u.kind.domain is Domain.GROUND:
            for q in world_map.adjacent(u.position):
                zones.setdefault(q, set()).add(u.owner)
    for c in cities:
        if c.occupied and binds(c.owner):
            for q in world_map.adjacent(c.position):
                zones.setdefault(q, set()).add(c.owner)
    return {q: frozenset(o) for q, o in zones.items()}


def zone_step_allowed(a: Position, b: Position, zones: Collection[Position], cities: Collection[Position],
                      held: Collection[Position]) -> bool:
    """Whether a unit the zones hold (`heeds_zones`) may step from `a` to `b`: never from one tile in a zone of
    control straight to another, unless into or out of a city ("any unit may freely enter or exit a city") or onto a
    tile a unit of ours holds (GAME.TXT @ZOC). `cities`: every city's tile; `held`: the tiles our units stand on."""
    return a not in zones or b not in zones or a in cities or b in cities or b in held


def sailable(world_map: WorldMap, p: Position, own_cities: Collection[Position], unknown_is_water: bool) -> bool:
    """Whether a ship may sail onto the tile: water, or a port of ours. A tile never seen counts as water where
    `unknown_is_water` (the ship takes a step and looks again), else not."""
    t = world_map.get(p)
    if t is None:
        return unknown_is_water
    return not t.terrain.is_land or p in own_cities


def beside_land(world_map: WorldMap) -> frozenset[Position]:
    """Every tile next to known land (worked out once a map: a search asks it of each tile it looks at)."""
    return frozenset(n for p, t in world_map.tiles.items() if t.terrain.is_land for n in world_map.adjacent(p))


def near_land(p: Position, coast: Collection[Position], own_cities: Collection[Position]) -> bool:
    """Where a ship that "must stay near land" (the Trireme) may end its turn without the risk of being lost at sea:
    water beside land (`coast`: `beside_land`) or a port of ours."""
    return p in own_cities or p in coast


# --- aircraft, paratroopers, the SDI, the spacing of cities ---------------------------------------
SDI_RADIUS = 3                       # tiles around an SDI Defense its shield covers (the city and everything within
                                     # three squares)
PARADROP_REACH = 10                  # tiles Paratroopers drop from a city of ours or an airbase
CITY_NEXT_TO_CITY = 2                # the nearest a new city may stand to another, in moves: no city next to another


def round_trip(aircraft: UnitRules, fuel: int, outbound: int, back: int, margin: int = 0) -> bool:
    """Whether an aircraft can fly `outbound` moves, strike, and come `back` to a base within `fuel` (moves aloft).

    A fighter (or an aircraft of one turn's range) strikes and flies on in the same turn. Any other aircraft's
    strike ends its turn where it struck from: it comes home on the fuel of the turns after (the tank counts down a
    move at a time, `moves` a turn), so the strike itself must fall within this turn's moves. A missile is spent by
    its strike and needs no way home. `margin`: moves the caller keeps in hand on a fighter's way."""
    if aircraft.is_missile:
        return outbound + 1 <= fuel
    if aircraft.attacks_air or aircraft.range <= 1:
        return outbound + 1 + back + margin <= fuel
    this_turn = (fuel - 1) % max(1, aircraft.moves) + 1
    later = fuel - this_turn
    return outbound + 1 <= this_turn and back + 1 <= later


def air_reach(aircraft: UnitRules, margin: int = 0) -> int:
    """How far out from a base the aircraft strikes on a full tank and still comes home (`round_trip`): for a fighter
    half its fuel less the strike; for a bomber a turn's moves out, the strike ending the turn, and the rest of the
    tank for the way home. 0 for what has no fuel or no strike within it."""
    fuel = aircraft.fuel
    if fuel is None or not round_trip(aircraft, fuel, 0, 0, margin):
        return 0
    return max(r for r in range(0, fuel + 1) if round_trip(aircraft, fuel, max(0, r - 1), r, margin))


def carriers_with_room(world: World) -> frozenset[Position]:
    """The tiles of our carriers ("carries air units") with room for another aircraft: fewer aboard than it holds."""
    out: set[Position] = set()
    for u in world.units:
        if Ability.CARRIES_AIR not in u.kind.abilities:
            continue
        aboard = sum(1 for o in world.units_at(u.position) if o.id != u.id and o.kind.domain is Domain.AIR)
        if aboard < max(1, u.kind.hold):
            out.add(u.position)
    return frozenset(out)


def air_bases(world: World, occupied: Collection[Position] = ()) -> frozenset[Position]:
    """Where our aircraft land and refuel: our cities, the airbases the map shows (save those in `occupied`, where a
    foreign unit stands), and our carriers with room aboard - where they are now."""
    fields = {p for p, t in world.map.tiles.items() if Improvement.AIRBASE in t.improvements}
    return frozenset({c.position for c in world.cities} | (fields - set(occupied)) | carriers_with_room(world))


# --- diplomacy -----------------------------------------------------------------------------
CEASE_FIRE_TURNS = 16                # turns a cease-fire runs before it expires - into war


def truce_left(signed: int, turn: int) -> int:
    """Turns a cease-fire signed (or first seen) on turn `signed` has left on turn `turn` before it expires into
    war."""
    return max(0, CEASE_FIRE_TURNS - max(0, turn - signed))


#: The manual's calendar: the game runs from 4000 B.C. to A.D. 2020 in a number of turns set by the difficulty
#: (0 Chieftain ... 5 Deity) and the world's size (its area in tiles) - the larger the world and the easier the game,
#: the more turns: (smallest area of the band, turns), largest band first.
GAME_TURNS: Mapping[int, tuple[tuple[int, int], ...]] = {
    0: ((0, 570),),
    1: ((3000, 570), (0, 520)),
    2: ((6000, 570), (3000, 520), (0, 470)),
    3: ((6000, 520), (3000, 470), (0, 420)),
    4: ((6000, 470), (0, 420)),
    5: ((0, 420),),
}
LAST_YEAR = 2020


def game_turns(difficulty: int, area: int) -> int:
    """How many turns the game runs (King on a world of 2000 tiles: 420, ended on turn 421)."""
    return next(turns for smallest, turns in GAME_TURNS.get(difficulty, ((0, 420),)) if area >= smallest)


#: The calendar's late bands, measured alike in games of every length and difficulty (b829, b837, b839, b841, b842's
#: notices): (from the year, years a turn). Before A.D. 1500 the bands differ with the game's length; once any
#: spaceship is launched the calendar goes a year a turn whatever the year.
LATE_CALENDAR: tuple[tuple[int, int], ...] = ((1500, 5), (1750, 2), (1850, 1))


def calendar_rate(year: float, rate_now: float) -> float:
    """Years a turn at `year` by the game's calendar: the late band's (LATE_CALENDAR) - never more than the rate the
    calendar goes at now (`rate_now`, measured between two turns: a year a turn once a ship is launched), which
    stands for the early bands, unknown here."""
    band = next((float(r) for start, r in reversed(LATE_CALENDAR) if year >= start), None)
    return max(1.0, rate_now if band is None else min(band, rate_now))


def years_after(year: float, turns: float, rate_now: float) -> float:
    """The year `turns` turns after `year`, by the calendar (calendar_rate): b841 at A.D. 1690 (five years a turn)
    read a landing 87 turns off as A.D. 2062, where the calendar slows to two years a turn at 1750 and one at 1850 -
    and its race read lost by two centuries."""
    left = max(0.0, turns)
    while left > 0.0:
        rate = calendar_rate(year, rate_now)
        bound = next((float(start) for start, _ in LATE_CALENDAR if start > year and calendar_rate(start, rate_now) < rate),
                     None)
        if bound is None or left * rate <= bound - year:
            return year + left * rate
        left -= (bound - year) / rate
        year = bound
    return year


def turns_between(year: float, later: float, rate_now: float) -> float:
    """The turns from `year` to the `later` year by the calendar (years_after's inverse); 0 where it is not later."""
    turns = 0.0
    while year < later:
        rate = calendar_rate(year, rate_now)
        bound = next((float(start) for start, _ in LATE_CALENDAR if start > year and calendar_rate(start, rate_now) < rate),
                     None)
        if bound is None or later <= bound:
            return turns + (later - year) / rate
        turns += (bound - year) / rate
        year = bound
    return turns


def turns_left(turn: int, year: int, difficulty: int, area: int) -> int:
    """Turns before the game ends: at its last turn, or at A.D. 2020 - whichever comes first. The calendar moves at
    least a year a turn, and once a spaceship is launched exactly one, so after a launch the year decides."""
    return max(0, min(game_turns(difficulty, area) + 1 - turn, LAST_YEAR - year))
