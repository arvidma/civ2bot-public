"""What a player knows from the Civilopedia and the game manual: terrain yields and the rules of combat.

The rulebook (`rulebook.py`) reads the unit, improvement and advance tables from the game itself. The terrain table
and the combat rules are not read: they are the ones the Civilopedia (Terrain) and the manual describe for the
standard rules. A scenario with changed terrain rules makes values computed here less accurate, not wrong in kind.

The game never shows the odds of a battle; a human player estimates them from the same numbers - attack, defence,
hit points, firepower, veteran status and the ground - so a bot may too.
"""
from __future__ import annotations

import math
import random
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from typing import Callable, Collection, Iterable, Iterator, Mapping, Protocol

from .rulebook import Ability, Domain, UnitKey, UnitRules, UnitType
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
    (Terrain.OCEAN, 1): Yield(3, 0, 2), (Terrain.OCEAN, 2): Yield(2, 2, 3),            # Fish, Whales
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
    on it (no government's penalty - see `govern`). A city's own tile is irrigated by itself, makes the trade of a road
    (the map shows none there) and at least one shield."""
    base = SPECIAL_YIELD.get((terrain, special), BASE_YIELD[terrain]) if special else BASE_YIELD[terrain]
    food, shields, trade = base.food, base.shields, base.trade
    if city_center or Improvement.IRRIGATION in improvements or Improvement.FARMLAND in improvements:
        food += IRRIGATION_BONUS.get(terrain, 0)
    if Improvement.MINING in improvements:
        shields += MINE_BONUS.get(terrain, 0)
    if (city_center or Improvement.ROAD in improvements or Improvement.RAILROAD in improvements) and terrain in ROAD_TRADE:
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
#: civ2.exe as shipped ignores a Coastal Fortress, SAM and SDI (x2 against missiles) in the city in record 0 of its
#: cities' table - one city a game (game-internals "Combat, measured"). The DLL fixes it (config city0fix, on), and
#: the Strategist does not model the bug on purpose (the user's decision); fights at that city in a game without
#: the fix are no evidence about these multipliers.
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

#: The measured model (`CombatModel.measured`): the rules as the combat lab read them from the game's fights
#: (game-internals "Combat, measured"; each figure below cites its measurement there). Prince unless named.
DRAW_SCALE = 8                       # a round: each side draws a whole number below 8 x its strength, the attacker's
                                     # strictly greater lands the blow (3,400 land fights: better than A / (A + D) by a
                                     # log-likelihood of 690; walled vet Phalanx vs Horsemen 0.102, the draw 0.104)
RIVER_ADD = 0.5                      # a river adds to the terrain's factor (hills + river: Catapult 0.440, x2.5 0.400)
FORTRESS = 2.0                       # a fortress, in place of dug in, not against air (Legion vs Phalanx 0.483, x2
                                     # 0.500; Bomber vs dug-in Musketeers on one 0.796, dug in alone 0.807)
SDI_VS_MISSILE = 2.0                 # an SDI Defense against missiles, nothing against air (Cruise 0.297, x2 0.333)
AEGIS_VS_AIR = 3.0                   # the AEGIS Cruiser's "double defense vs air": x3 against aircraft (Bomber 0.260,
AEGIS_VS_MISSILE = 5.0               # x3 0.25) and x5 against missiles (Cruise 0.203, x5 0.225)
SCRAMBLE_VS_AIR = 4.0                # a Fighter in a city against an air attacker not a fighter (Bomber vs three
SCRAMBLE_VS_FIGHTER = 2.0            # Fighters 0.493, x4 0.469) - and against a fighter, the Combat Guide's x2
HELICOPTER_VS_FIGHTER = 0.5          # a Helicopter a fighter attacks: half its defence, firepower 1 (vet 0.703, 0.72)
PARTISANS_VS_UNARMED = 8.0           # Partisans against a unit of attack 0 (Settlers, Caravan 0.978-0.989; x8 0.984)
BARBARIAN_ATTACK = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5)   # the barbarians' attack by level, Chieftain .. Deity (their
                                     # Legions vs our Musketeers 0.126 .. 0.736, the draw at these 0.146 .. 0.740)
BARBARIAN_ARCHERS_DEFENSE = 1        # barbarian Archers defend at 1 (Horsemen 0.746; D1 0.719, D2 0.469)
CHIEFTAIN_HUMAN_ATTACK = 2.0         # at Chieftain a human player's attack against the computer's units (best x2 over
CHIEFTAIN = 0                        # 287 fights; x1 at every other level, and where the defender is a human seat)
GREAT_WALL_VS_BARBARIANS = 2.0       # the Great Wall's owner attacks barbarians x2 (Horsemen vs their Phalanx 0.750)


@dataclass(frozen=True)
class CombatModel:
    """Which model of combat the functions below weigh fights by. `measured` False: the manual's (a round won with
    A / (A + D), every unit in a city fortified, a river x1.5). True: the combat lab's (`DRAW_SCALE` and the rest).
    `level`: the game's difficulty as the player chose it (0 Chieftain .. 5 Deity), None unknown; `great_wall`:
    our own Great Wall is in force. One per process - a seat's bot sets it once its arm and the game are known
    (`use_combat_model`); nothing else writes it."""
    measured: bool = False
    level: int | None = None
    great_wall: bool = False


_MODEL = CombatModel()


def combat_model() -> CombatModel:
    """The model the combat functions weigh fights by now."""
    return _MODEL


def use_combat_model(model: CombatModel) -> CombatModel:
    """Weigh fights by `model` from now on; returns the model it replaces."""
    global _MODEL
    was, _MODEL = _MODEL, model
    return was


@contextmanager
def combat_model_used(model: CombatModel) -> Iterator[CombatModel]:
    """`model` within the block, the one before it after."""
    was = use_combat_model(model)
    try:
        yield model
    finally:
        use_combat_model(was)


def terrain_defense(terrain: Terrain | None, river: bool) -> float:
    """The ground's multiple of a defence: the terrain's, and a river's - added (RIVER_ADD) by the measured model,
    multiplied (RIVER_DEFENSE) by the manual's."""
    base = TERRAIN_DEFENSE.get(terrain, 1.0) if terrain is not None else 1.0
    if _MODEL.measured:
        return base + (RIVER_ADD if river else 0.0)
    return base * (RIVER_DEFENSE if river else 1.0)


class Side(Enum):
    """Whose a unit in a fight is, where the measured model turns on it: our own, another people's (taken to be the
    computer's: a player cannot tell a human seat from the computer by its units), or the barbarians'."""
    OURS = "ours"
    RIVAL = "rival"
    BARBARIAN = "barbarian"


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


def draws(strength: float) -> int:
    """The numbers a side draws from in a round (the measured model): the whole numbers below DRAW_SCALE x its
    strength."""
    return max(0, int(DRAW_SCALE * strength + 1e-9))


def draw_chance(attack: float, defence: float) -> float:
    """A round's chance for the attacker by the game's draw (the measured model): each side draws a whole number
    below `draws` of its strength - a side of none always draws 0 - and the attacker lands the blow only with the
    strictly greater. Counted exactly: the pairs it wins over all pairs. About A / 2D where A <= D, 1 - D / 2A where
    A > D (Madrid x005a t270, Horsemen vs a veteran Phalanx dug in behind walls on a river: 0.069, measured 0.071)."""
    na, nd = draws(attack), draws(defence)
    if na <= 0:
        return 0.0
    if nd <= 0:
        return (na - 1) / na                         # defence 0 draws 0 (Warriors vs a Diplomat 0.871; 7/8)
    m = min(nd, na - 1)                              # the defender's numbers below the attacker's highest
    return (m * (na - 1) - m * (m - 1) // 2) / (na * nd)


def round_chance(attack: float, defence: float) -> float:
    """The attacker's chance of a round by the model in use (`combat_model`): the draw (`draw_chance`) measured,
    A / (A + D) the manual's."""
    if _MODEL.measured:
        return draw_chance(attack, defence)
    return attack / (attack + defence) if attack > 0 else 0.0


def attack_odds(attacker: Fighter, defender: Fighter) -> float:
    """Probability that the attacker wins (Civ2 combat: every round, the attacker wins it with the round's chance -
    `round_chance` - and the loser of the round loses the winner's firepower in hit points, until one side is at
    zero)."""
    if attacker.strength <= 0:
        return 0.0
    if defender.strength <= 0 and not _MODEL.measured:
        return 1.0
    p = round_chance(attacker.strength, defender.strength)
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


#: The reference duel a fight's odds set against the manual's model are read through (`odds_as_set`): a defence of
#: 3 - a Phalanx dug in (2 x FORTIFIED), the commonest city defender of the matches the Strategist's floors were set
#: on - and 10 hit points against firepower 1 on both sides (the ancient and medieval units).
REFERENCE_DEFENCE = 3.0
REFERENCE_ROUNDS = 10


def odds_as_set(odds: float) -> float:
    """The odds `odds` stands for by the model in use, where `odds` was set against the manual's model (a floor or
    a bar a fight's odds are held to, tuned on the manual's readings): the measured model's odds of the reference
    duel (REFERENCE_DEFENCE, REFERENCE_ROUNDS) at the strength ratio where the manual's model reads `odds` - the same
    fights pass the bar, whatever either model calls their odds. The manual's model: `odds` itself. The manual's
    A / (A + D) overrates the long odds and underrates the short ones (the combat lab: Madrid's round 0.129 against
    0.071 measured), so a bar of 0.3 is 0.094 measured and one of 0.7 is 0.771 (H125 rev 2)."""
    if not _MODEL.measured or odds <= 0.0 or odds >= 1.0:
        return odds
    return _as_measured(round(odds, 6))


@lru_cache(maxsize=256)
def _as_measured(odds: float) -> float:
    lo, hi = 1e-3, 1e3                               # the strength ratio A / D, by halves on its logarithm
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        if _win(round(mid / (1.0 + mid), 6), REFERENCE_ROUNDS, REFERENCE_ROUNDS) < odds:
            lo = mid
        else:
            hi = mid
    ratio = math.sqrt(lo * hi)
    p = draw_chance(ratio * REFERENCE_DEFENCE, REFERENCE_DEFENCE)
    return _win(round(p, 6), REFERENCE_ROUNDS, REFERENCE_ROUNDS)


def fight_out(rng: random.Random, attacker: Fighter, defender: Fighter) -> tuple[bool, int, int]:
    """One battle fought round by round as the game fights it (`attack_odds`'s model), on the caller's random
    numbers: (the attacker won, the attacker's hit points left, the defender's hit points left)."""
    if _MODEL.measured:
        p = round_chance(attacker.strength, defender.strength)
    else:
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
                     sam: bool = False, sdi: bool = False, fortress: bool = False, great_wall: bool = False,
                     barbarian: bool = False) -> float:
    """A defender's strength with the ground, the river, veteran status and walls or fortification (the manual's
    multipliers; walls count for ground defenders only and replace fortification). Against a known `attacker` the
    rules that turn on it count too: the walls only against one they stop (`walls_stop`), a Coastal Fortress
    (`coastal`) against ships, a SAM Missile Battery (`sam`) against aircraft, "double defense vs air" against
    aircraft and "double defense vs horse" against a mounted attacker (`is_mounted`, hurt by `attacker_damage`).
    The measured model (`combat_model`) weighs it by `measured_defense`; `sdi`, `fortress`, `great_wall` (the
    owner's Great Wall: walls in its cities) and `barbarian` (the defender's) count there only."""
    if _MODEL.measured:
        return measured_defense(unit, terrain, river, fortified, veteran, walls, in_city, attacker=attacker,
                                attacker_damage=attacker_damage, coastal=coastal, sam=sam, sdi=sdi,
                                fortress=fortress, great_wall=great_wall, barbarian=barbarian)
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


def _key(unit: Combatant) -> UnitKey | None:
    """The unit's type by its place in the game's table (`UnitType.key`), where the combatant carries one."""
    key = getattr(unit, "key", None)
    return key if isinstance(key, UnitKey) else None


def _is_missile(unit: Combatant) -> bool:
    return Ability.DESTROYED_AFTER_ATTACK in unit.abilities


def _is_helicopter(unit: Combatant) -> bool:
    """A Helicopter: the air unit that never runs out of fuel (range 0) and is no missile."""
    return _key(unit) is UnitKey.HELICOPTER or (unit.domain is Domain.AIR and getattr(unit, "range", -1) == 0
                                                 and not _is_missile(unit))


def measured_defense(unit: Combatant, terrain: Terrain | None, river: bool = False, fortified: bool = False,
                     veteran: bool = False, walls: bool = False, in_city: bool = False, *,
                     attacker: Combatant | None = None, attacker_damage: int = 0, coastal: bool = False,
                     sam: bool = False, sdi: bool = False, fortress: bool = False, great_wall: bool = False,
                     barbarian: bool = False) -> float:
    """A defender's strength as the combat lab measured the game weighing it (game-internals "Combat, measured"):

    - the ground: the terrain's factor plus RIVER_ADD for a river - none for a ship, which in port gets no river
      (Legion vs a Destroyer in Osaka on a river 0.470; D 4 0.484);
    - veteran x1.5;
    - City Walls x3 (`walls`, or the owner's `great_wall`: in its cities 0.104 over 281 fights, as walls) against
      what they stop, in place of dug in; else a `fortress` x2 against all but air, in place of dug in; else x1.5
      only where the unit is dug in (`fortified`) - being in a city is no fortification (three undug Phalanx 0.282,
      one dug in 0.212; the draw 0.31 and 0.21); ships and aircraft never dig in;
    - on top of these: a Coastal Fortress x2 against ships; against missiles a SAM x2 and an SDI x2 (both x4: Osaka
      0.138), an AEGIS Cruiser x5; against aircraft a SAM x2 (Bomber vs dug-in Mech. Inf. 0.340, x2 with dug in
      0.330), an AEGIS x3, a Fighter in a city x4 (x2 against a fighter); a Helicopter attacked by a fighter at half;
      Pikemen x1.5 against a mounted unit of one hit point (`is_mounted`: Knights 0.619, x1.5 0.625; Dragoons none);
    - barbarian Archers (`barbarian`) defend at 1."""
    base = BARBARIAN_ARCHERS_DEFENSE if barbarian and _key(unit) is UnitKey.ARCHERS else unit.defense
    s = float(base)
    if unit.domain is not Domain.SEA:
        s *= (TERRAIN_DEFENSE.get(terrain, 1.0) if terrain is not None else 1.0) + (RIVER_ADD if river else 0.0)
    if veteran:
        s *= VETERAN
    air = attacker is not None and attacker.domain is Domain.AIR
    walls = walls or great_wall
    if attacker is not None:
        walls = walls and walls_stop(attacker)
        if coastal and coastal_stops(attacker):
            s *= COASTAL_FORTRESS
        aegis = Ability.DOUBLE_DEFENSE_VS_AIR in unit.abilities
        if air and _is_missile(attacker):
            s *= (SAM_BATTERY if sam else 1.0) * (SDI_VS_MISSILE if sdi else 1.0) * (AEGIS_VS_MISSILE if aegis else 1.0)
        elif air:
            s *= (SAM_BATTERY if sam else 1.0) * (AEGIS_VS_AIR if aegis else 1.0)
            if in_city and unit.domain is Domain.AIR and Ability.ATTACKS_AIR in unit.abilities:
                s *= SCRAMBLE_VS_FIGHTER if Ability.ATTACKS_AIR in attacker.abilities else SCRAMBLE_VS_AIR
            if Ability.ATTACKS_AIR in attacker.abilities and _is_helicopter(unit):
                s *= HELICOPTER_VS_FIGHTER
        if Ability.DOUBLE_DEFENSE_VS_HORSE in unit.abilities and is_mounted(attacker, attacker_damage):
            s *= 1.0 + VS_HORSE
    if unit.domain is not Domain.GROUND:
        return s
    if walls:
        s *= CITY_WALLS
    elif fortress and not air and not in_city:
        s *= FORTRESS
    elif fortified:
        s *= FORTIFIED
    return s


def attack_multiple(attacker_side: Side | None, defender_side: Side | None) -> float:
    """What the measured model multiplies an attack by for whose the two sides are (1 by the manual's, or a side
    unknown): the barbarians' attack by the level (BARBARIAN_ATTACK), ours x2 at Chieftain against any people's but
    our own (CHIEFTAIN_HUMAN_ATTACK: the computer's - a human seat is not told apart), and ours x2 against barbarians
    while our Great Wall is in force."""
    m = _MODEL
    if not m.measured or attacker_side is None:
        return 1.0
    x = 1.0
    if attacker_side is Side.BARBARIAN and m.level is not None and 0 <= m.level < len(BARBARIAN_ATTACK):
        x *= BARBARIAN_ATTACK[m.level]
    if attacker_side is Side.OURS and defender_side in (Side.RIVAL, Side.BARBARIAN) and m.level == CHIEFTAIN:
        x *= CHIEFTAIN_HUMAN_ATTACK
    if attacker_side is Side.OURS and defender_side is Side.BARBARIAN and m.great_wall:
        x *= GREAT_WALL_VS_BARBARIANS
    return x


def strengths(attacker: Combatant, defender: Combatant, terrain: Terrain | None, *, river: bool = False,
              fortified: bool = False, walls: bool = False, coastal: bool = False, sam: bool = False,
              in_city: bool = False, attacker_veteran: bool = False, defender_veteran: bool = False,
              attacker_damage: int = 0, defender_damage: int = 0, sdi: bool = False, fortress: bool = False,
              great_wall: bool = False, attacker_side: Side | None = None,
              defender_side: Side | None = None) -> tuple[Fighter, Fighter]:
    """The two sides of one battle as the game weighs them: the attack (veteran status), the defence
    (`defense_strength` against this attacker: the ground, fortification, the city's walls, Coastal Fortress and SAM
    Missile Battery where `walls`/`coastal`/`sam`, the defender's abilities), the hit points left (damage in combat
    hit points, 10 per Civilopedia hit point) and the firepower - one on both sides where a ship attacks the shore.
    The measured model besides: a ship in a city attacked from land or air strikes with firepower 1 and its attacker
    with twice its own (MISC.TXT's "Pearl Harbor": a Bomber vs a Battleship in port 4 against 1); a Helicopter
    attacked by a fighter, and a Submarine by a ship, strike with 1 (read from the damage); Partisans attack a unit of
    attack 0 at PARTISANS_VS_UNARMED; and `attack_multiple` for whose the sides are."""
    fire_a, fire_d = max(1, attacker.firepower), max(1, defender.firepower)
    if shore_bombardment(attacker, defender):
        fire_a = fire_d = 1
    attack = attacker.attack * (VETERAN if attacker_veteran else 1.0)
    if _MODEL.measured:
        if in_city and defender.domain is Domain.SEA and attacker.domain is not Domain.SEA:
            fire_a, fire_d = 2 * fire_a, 1
        if (Ability.ATTACKS_AIR in attacker.abilities and _is_helicopter(defender)) \
                or (Ability.SUBMARINE in defender.abilities and attacker.domain is Domain.SEA):
            fire_d = 1
        if _key(attacker) is UnitKey.PARTISANS and defender.attack == 0:
            attack *= PARTISANS_VS_UNARMED
        attack *= attack_multiple(attacker_side, defender_side)
    a = Fighter(attack, max(1, max(1, attacker.hit_points) * 10 - attacker_damage), fire_a)
    d = Fighter(defense_strength(defender, terrain, river, fortified, defender_veteran, walls, in_city,
                                 attacker=attacker, attacker_damage=attacker_damage, coastal=coastal, sam=sam,
                                 sdi=sdi, fortress=fortress, great_wall=great_wall,
                                 barbarian=defender_side is Side.BARBARIAN),
                max(1, max(1, defender.hit_points) * 10 - defender_damage), fire_d)
    return a, d


def fight(attacker: Combatant, defender: Combatant, terrain: Terrain | None, *, river: bool = False,
          fortified: bool = False, walls: bool = False, coastal: bool = False, sam: bool = False,
          in_city: bool = False, attacker_veteran: bool = False, defender_veteran: bool = False,
          attacker_damage: int = 0, defender_damage: int = 0, sdi: bool = False, fortress: bool = False,
          great_wall: bool = False, attacker_side: Side | None = None, defender_side: Side | None = None) -> float:
    """The attacker's chance of winning one battle (`strengths`, `attack_odds`). `walls`, `coastal`, `sam` (and
    `sdi`): the defences of the defender's city; each counts only against the attackers it stops."""
    return attack_odds(*strengths(attacker, defender, terrain, river=river, fortified=fortified, walls=walls,
                                  coastal=coastal, sam=sam, in_city=in_city, attacker_veteran=attacker_veteran,
                                  defender_veteran=defender_veteran, attacker_damage=attacker_damage,
                                  defender_damage=defender_damage, sdi=sdi, fortress=fortress, great_wall=great_wall,
                                  attacker_side=attacker_side, defender_side=defender_side))


def best_defender(battles: Iterable[tuple[Fighter, Fighter]]) -> int:
    """Which of a tile's defenders the game sends against an attacker: given each one's battle with it (`strengths`),
    the index of the one the attacker is least likely to beat - the first of equals. -1 for an empty tile. The game
    itself ranks by the defence alone (times the share of health left): where two defend equally but differ in hit
    points whole, it sends the first, not the one with more (a Caravan before Settlers). (The measured model's choice
    is `defender_rank`'s, which does not turn on the attacker.)"""
    best, chance = -1, 2.0
    for i, (a, d) in enumerate(battles):
        c = attack_odds(a, d)
        if c < chance:
            best, chance = i, c
    return best


def defender_rank(defense: int, veteran: bool, dug_in: bool, hit_points_left: int, hit_points_whole: int) -> int:
    """The measured model's choice of defender: the game sends the one with the greatest rank, the first of equals -
    in whole numbers the defence x DRAW_SCALE, half again for a veteran, half again for being dug in, times the hit
    points left over the whole (213 of 216 choices in cities of three and four mixed defenders; the Pikemen's bonus
    left out of it: with it 194)."""
    v = max(0, defense) * DRAW_SCALE
    if veteran:
        v += v // 2
    if dug_in:
        v += v // 2
    return v * max(0, hit_points_left) // max(1, hit_points_whole)


#: Healing at the turn's change, the share of a unit's whole hit points (heal3, the measured model's table): by its
#: domain and where it stands. A Barracks (land), Port Facility (ships) or Airport (aircraft) in the city heals it
#: whole.
HEAL_OPEN = 0.1                      # land in the open, a ship at sea
HEAL_FORTRESS = 0.2                  # land in a fortress, or beside a city of ours
HEAL_BESIDE_BARRACKS = 0.3           # land beside a city of ours with a Barracks
HEAL_CITY = 0.4                      # land in a city
HEAL_CITY_SHIP_AIR = 0.2             # a ship or an aircraft in a city


def heal_share(domain: Domain, in_city: bool, works: bool = False, beside_city: bool = False,
               fortress: bool = False) -> float:
    """The share of its whole hit points a unit left still regains at the turn's change, by the measured table:
    `works` the city's Barracks / Port Facility / Airport for its kind (in a city: whole; beside it, land: 30 %)."""
    if in_city:
        if works:
            return 1.0
        return HEAL_CITY if domain is Domain.GROUND else HEAL_CITY_SHIP_AIR
    if domain is Domain.GROUND and beside_city:
        return HEAL_BESIDE_BARRACKS if works else HEAL_FORTRESS
    if domain is Domain.GROUND and fortress:
        return HEAL_FORTRESS
    return HEAL_OPEN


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
    Diplomat, the Caravan, the Explorer, Partisans ... ignore them, and air and sea units heed none)."""
    return kind.domain is Domain.GROUND and Ability.IGNORES_ZOC not in kind.abilities


def zone_owners(world_map: WorldMap, units: Iterable[Placed], cities: Iterable[KnownCity],
                binds: Callable[[int], bool]) -> dict[Position, frozenset[int]]:
    """Each land tile in a zone of control, with the powers whose units cast it: those next to a tile of land where a
    unit stands of a power whose zone binds us (`binds`: not ourselves, not an ally - at peace too), and next to a
    foreign city the map flags as manned (`KnownCity.occupied`: the units inside are not drawn, but they cast their
    zone as any). The game asks what tile the unit stands on, not what kind it is (civ2.exe 0x5B4C63): an aircraft over
    land casts a zone, a land unit aboard a ship none, and no zone lies on water - a landing is never barred by one."""
    zones: dict[Position, set[int]] = {}

    def cast(at: Position, owner: int) -> None:
        for q in world_map.adjacent(at):
            if (t := world_map.get(q)) is None or t.terrain.is_land:
                zones.setdefault(q, set()).add(owner)

    for u in units:
        if binds(u.owner) and (t := world_map.get(u.position)) is not None and t.terrain.is_land:
            cast(u.position, u.owner)
    for c in cities:
        if c.occupied and binds(c.owner):
            cast(c.position, c.owner)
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
