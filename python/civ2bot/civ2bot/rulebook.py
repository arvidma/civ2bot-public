"""The rulebook: what the Civilopedia shows – unit types, city improvements and wonders, advances, the peoples' names.

Read from the game's own tables, so it follows the scenario's rules and needs no RULES.TXT alongside. Everything here
is public to a human player (the Civilopedia menu; the Defense Minister shows the same A/D/M and HP/FP numbers), and
the bot server hands out the tables without sanitising.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Mapping

from .client import Civ2Client, Civ2Error

if TYPE_CHECKING:
    from .world import Government

_STRING_POOL_PTR = 0x63E4C8                       # NUL-separated strings; index = ordinal
_UNIT_TYPES, _UNIT_TYPE_SIZE, _UNIT_TYPE_COUNT = 0x64B1B8, 0x14, 62
_IMPROVEMENTS, _IMPROVEMENT_SIZE, _IMPROVEMENT_COUNT = 0x64C488, 0x08, 67
_ADVANCES, _ADVANCE_SIZE, _ADVANCE_COUNT = 0x627680, 0x10, 100
_LEADERS, _LEADER_SIZE, _LEADER_COUNT = 0x6554F8, 0x30, 21          # TLeaders[1..21]
_COSMIC, _COSMIC_SIZE = 0x64BCC8, 0x16
_COSMIC_AQUEDUCT, _COSMIC_SEWER = 9, 10          # the bytes of "Aqueduct needed to exceed this size" and the Sewer's
_COSMIC_FIRST_UNHAPPY, _COSMIC_RIOT_FACTOR = 7, 8  # "City size for first unhappiness at Chieftain level", "Riot factor based on # cities"
_FIRST_WONDER = 39                                # improvements 1–38 are buildings, 39– wonders
#: the advance that ends each wonder's effect, one byte per wonder from the first ("Expiration advancements for
#: Wonders of the World" in RULES.TXT; 0xFF = never). The Civilopedia shows it as the wonder's "Expires with".
_WONDER_EXPIRY, _EXPIRY_NEVER = 0x64BA28, 0xFF
_NO_PREREQUISITE, _NEVER = -1, -2                 # "nil" and "no" respectively in RULES.TXT


class AdvanceKey(Enum):
    """Which advance of the game's table: its place there, the same in every game (a scenario may rename it).
    Compare an `Advance` by its `key`; the comment is the standard rules' name."""
    ADVANCED_FLIGHT = 0                  # Advanced Flight
    ALPHABET = 1                         # Alphabet
    AMPHIBIOUS_WARFARE = 2               # Amphibious Warfare
    ASTRONOMY = 3                        # Astronomy
    ATOMIC_THEORY = 4                    # Atomic Theory
    AUTOMOBILE = 5                       # Automobile
    BANKING = 6                          # Banking
    BRIDGE_BUILDING = 7                  # Bridge Building
    BRONZE_WORKING = 8                   # Bronze Working
    CEREMONIAL_BURIAL = 9                # Ceremonial Burial
    CHEMISTRY = 10                       # Chemistry
    CHIVALRY = 11                        # Chivalry
    CODE_OF_LAWS = 12                    # Code of Laws
    COMBINED_ARMS = 13                   # Combined Arms
    COMBUSTION = 14                      # Combustion
    COMMUNISM = 15                       # Communism
    COMPUTERS = 16                       # Computers
    CONSCRIPTION = 17                    # Conscription
    CONSTRUCTION = 18                    # Construction
    CORPORATION = 19                     # The Corporation
    CURRENCY = 20                        # Currency
    DEMOCRACY = 21                       # Democracy
    ECONOMICS = 22                       # Economics
    ELECTRICITY = 23                     # Electricity
    ELECTRONICS = 24                     # Electronics
    ENGINEERING = 25                     # Engineering
    ENVIRONMENTALISM = 26                # Environmentalism
    ESPIONAGE = 27                       # Espionage
    EXPLOSIVES = 28                      # Explosives
    FEUDALISM = 29                       # Feudalism
    FLIGHT = 30                          # Flight
    FUNDAMENTALISM = 31                  # Fundamentalism
    FUSION_POWER = 32                    # Fusion Power
    GENETIC_ENGINEERING = 33             # Genetic Engineering
    GUERRILLA_WARFARE = 34               # Guerrilla Warfare
    GUNPOWDER = 35                       # Gunpowder
    HORSEBACK_RIDING = 36                # Horseback Riding
    INDUSTRIALIZATION = 37               # Industrialization
    INVENTION = 38                       # Invention
    IRON_WORKING = 39                    # Iron Working
    LABOR_UNION = 40                     # Labor Union
    LASER = 41                           # The Laser
    LEADERSHIP = 42                      # Leadership
    LITERACY = 43                        # Literacy
    MACHINE_TOOLS = 44                   # Machine Tools
    MAGNETISM = 45                       # Magnetism
    MAP_MAKING = 46                      # Map Making
    MASONRY = 47                         # Masonry
    MASS_PRODUCTION = 48                 # Mass Production
    MATHEMATICS = 49                     # Mathematics
    MEDICINE = 50                        # Medicine
    METALLURGY = 51                      # Metallurgy
    MINIATURIZATION = 52                 # Miniaturization
    MOBILE_WARFARE = 53                  # Mobile Warfare
    MONARCHY = 54                        # Monarchy
    MONOTHEISM = 55                      # Monotheism
    MYSTICISM = 56                       # Mysticism
    NAVIGATION = 57                      # Navigation
    NUCLEAR_FISSION = 58                 # Nuclear Fission
    NUCLEAR_POWER = 59                   # Nuclear Power
    PHILOSOPHY = 60                      # Philosophy
    PHYSICS = 61                         # Physics
    PLASTICS = 62                        # Plastics
    PLUMBING = 63                        # Plumbing
    POLYTHEISM = 64                      # Polytheism
    POTTERY = 65                         # Pottery
    RADIO = 66                           # Radio
    RAILROAD = 67                        # Railroad
    RECYCLING = 68                       # Recycling
    REFINING = 69                        # Refining
    REFRIGERATION = 70                   # Refrigeration
    REPUBLIC = 71                        # The Republic
    ROBOTICS = 72                        # Robotics
    ROCKETRY = 73                        # Rocketry
    SANITATION = 74                      # Sanitation
    SEAFARING = 75                       # Seafaring
    SPACE_FLIGHT = 76                    # Space Flight
    STEALTH = 77                         # Stealth
    STEAM_ENGINE = 78                    # Steam Engine
    STEEL = 79                           # Steel
    SUPERCONDUCTOR = 80                  # Superconductor
    TACTICS = 81                         # Tactics
    THEOLOGY = 82                        # Theology
    THEORY_OF_GRAVITY = 83               # Theory of Gravity
    TRADE = 84                           # Trade
    UNIVERSITY = 85                      # University
    WARRIOR_CODE = 86                    # Warrior Code
    WHEEL = 87                           # The Wheel
    WRITING = 88                         # Writing
    FUTURE_TECHNOLOGY = 89               # Future Technology

    @property
    def standard_name(self) -> str:
        """The name the standard rules give it (a scenario may give another: the rulebook's object has it)."""
        return _STANDARD_ADVANCE[self.value]


_STANDARD_ADVANCE: dict[int, str] = {
    0: 'Advanced Flight',
    1: 'Alphabet',
    2: 'Amphibious Warfare',
    3: 'Astronomy',
    4: 'Atomic Theory',
    5: 'Automobile',
    6: 'Banking',
    7: 'Bridge Building',
    8: 'Bronze Working',
    9: 'Ceremonial Burial',
    10: 'Chemistry',
    11: 'Chivalry',
    12: 'Code of Laws',
    13: 'Combined Arms',
    14: 'Combustion',
    15: 'Communism',
    16: 'Computers',
    17: 'Conscription',
    18: 'Construction',
    19: 'The Corporation',
    20: 'Currency',
    21: 'Democracy',
    22: 'Economics',
    23: 'Electricity',
    24: 'Electronics',
    25: 'Engineering',
    26: 'Environmentalism',
    27: 'Espionage',
    28: 'Explosives',
    29: 'Feudalism',
    30: 'Flight',
    31: 'Fundamentalism',
    32: 'Fusion Power',
    33: 'Genetic Engineering',
    34: 'Guerrilla Warfare',
    35: 'Gunpowder',
    36: 'Horseback Riding',
    37: 'Industrialization',
    38: 'Invention',
    39: 'Iron Working',
    40: 'Labor Union',
    41: 'The Laser',
    42: 'Leadership',
    43: 'Literacy',
    44: 'Machine Tools',
    45: 'Magnetism',
    46: 'Map Making',
    47: 'Masonry',
    48: 'Mass Production',
    49: 'Mathematics',
    50: 'Medicine',
    51: 'Metallurgy',
    52: 'Miniaturization',
    53: 'Mobile Warfare',
    54: 'Monarchy',
    55: 'Monotheism',
    56: 'Mysticism',
    57: 'Navigation',
    58: 'Nuclear Fission',
    59: 'Nuclear Power',
    60: 'Philosophy',
    61: 'Physics',
    62: 'Plastics',
    63: 'Plumbing',
    64: 'Polytheism',
    65: 'Pottery',
    66: 'Radio',
    67: 'Railroad',
    68: 'Recycling',
    69: 'Refining',
    70: 'Refrigeration',
    71: 'The Republic',
    72: 'Robotics',
    73: 'Rocketry',
    74: 'Sanitation',
    75: 'Seafaring',
    76: 'Space Flight',
    77: 'Stealth',
    78: 'Steam Engine',
    79: 'Steel',
    80: 'Superconductor',
    81: 'Tactics',
    82: 'Theology',
    83: 'Theory of Gravity',
    84: 'Trade',
    85: 'University',
    86: 'Warrior Code',
    87: 'The Wheel',
    88: 'Writing',
    89: 'Future Technology',
}


class ImprovementKey(Enum):
    """Which improvement or wonder of the game's table, by its place (0, Nothing, is none); the game
    ties each one's effect to its place, whatever a scenario calls it. The comment is the standard rules' name."""
    PALACE = 1                           # Palace
    BARRACKS = 2                         # Barracks
    GRANARY = 3                          # Granary
    TEMPLE = 4                           # Temple
    MARKETPLACE = 5                      # MarketPlace
    LIBRARY = 6                          # Library
    COURTHOUSE = 7                       # Courthouse
    CITY_WALLS = 8                       # City Walls
    AQUEDUCT = 9                         # Aqueduct
    BANK = 10                            # Bank
    CATHEDRAL = 11                       # Cathedral
    UNIVERSITY = 12                      # University
    MASS_TRANSIT = 13                    # Mass Transit
    COLOSSEUM = 14                       # Colosseum
    FACTORY = 15                         # Factory
    MANUFACTURING_PLANT = 16             # Manufacturing Plant
    SDI_DEFENSE = 17                     # SDI Defense
    RECYCLING_CENTER = 18                # Recycling Center
    POWER_PLANT = 19                     # Power Plant
    HYDRO_PLANT = 20                     # Hydro Plant
    NUCLEAR_PLANT = 21                   # Nuclear Plant
    STOCK_EXCHANGE = 22                  # Stock Exchange
    SEWER_SYSTEM = 23                    # Sewer System
    SUPERMARKET = 24                     # Supermarket
    SUPERHIGHWAYS = 25                   # Superhighways
    RESEARCH_LAB = 26                    # Research Lab
    SAM_MISSILE_BATTERY = 27             # SAM Missile Battery
    COASTAL_FORTRESS = 28                # Coastal Fortress
    SOLAR_PLANT = 29                     # Solar Plant
    HARBOR = 30                          # Harbor
    OFFSHORE_PLATFORM = 31               # Offshore Platform
    AIRPORT = 32                         # Airport
    POLICE_STATION = 33                  # Police Station
    PORT_FACILITY = 34                   # Port Facility
    SS_STRUCTURAL = 35                   # SS Structural
    SS_COMPONENT = 36                    # SS Component
    SS_MODULE = 37                       # SS Module
    CAPITALIZATION = 38                  # (Capitalization)
    PYRAMIDS = 39                        # Pyramids
    HANGING_GARDENS = 40                 # Hanging Gardens
    COLOSSUS = 41                        # Colossus
    LIGHTHOUSE = 42                      # Lighthouse
    GREAT_LIBRARY = 43                   # Great Library
    ORACLE = 44                          # Oracle
    GREAT_WALL = 45                      # Great Wall
    SUN_TZUS_WAR_ACADEMY = 46            # Sun Tzu's War Academy
    KING_RICHARDS_CRUSADE = 47           # King Richard's Crusade
    MARCO_POLOS_EMBASSY = 48             # Marco Polo's Embassy
    MICHELANGELOS_CHAPEL = 49            # Michelangelo's Chapel
    COPERNICUS_OBSERVATORY = 50          # Copernicus' Observatory
    MAGELLANS_EXPEDITION = 51            # Magellan's Expedition
    SHAKESPEARES_THEATRE = 52            # Shakespeare's Theatre
    LEONARDOS_WORKSHOP = 53              # Leonardo's Workshop
    JS_BACHS_CATHEDRAL = 54              # J. S. Bach's Cathedral
    ISAAC_NEWTONS_COLLEGE = 55           # Isaac Newton's College
    ADAM_SMITHS_TRADING_CO = 56          # Adam Smith's Trading Co.
    DARWINS_VOYAGE = 57                  # Darwin's Voyage
    STATUE_OF_LIBERTY = 58               # Statue of Liberty
    EIFFEL_TOWER = 59                    # Eiffel Tower
    WOMENS_SUFFRAGE = 60                 # Women's Suffrage
    HOOVER_DAM = 61                      # Hoover Dam
    MANHATTAN_PROJECT = 62               # Manhattan Project
    UNITED_NATIONS = 63                  # United Nations
    APOLLO_PROGRAM = 64                  # Apollo Program
    SETI_PROGRAM = 65                    # SETI Program
    CURE_FOR_CANCER = 66                 # Cure for Cancer

    @property
    def standard_name(self) -> str:
        """The name the standard rules give it (a scenario may give another: the rulebook's object has it)."""
        return _STANDARD_IMPROVEMENT[self.value]


_STANDARD_IMPROVEMENT: dict[int, str] = {
    1: 'Palace',
    2: 'Barracks',
    3: 'Granary',
    4: 'Temple',
    5: 'MarketPlace',
    6: 'Library',
    7: 'Courthouse',
    8: 'City Walls',
    9: 'Aqueduct',
    10: 'Bank',
    11: 'Cathedral',
    12: 'University',
    13: 'Mass Transit',
    14: 'Colosseum',
    15: 'Factory',
    16: 'Manufacturing Plant',
    17: 'SDI Defense',
    18: 'Recycling Center',
    19: 'Power Plant',
    20: 'Hydro Plant',
    21: 'Nuclear Plant',
    22: 'Stock Exchange',
    23: 'Sewer System',
    24: 'Supermarket',
    25: 'Superhighways',
    26: 'Research Lab',
    27: 'SAM Missile Battery',
    28: 'Coastal Fortress',
    29: 'Solar Plant',
    30: 'Harbor',
    31: 'Offshore Platform',
    32: 'Airport',
    33: 'Police Station',
    34: 'Port Facility',
    35: 'SS Structural',
    36: 'SS Component',
    37: 'SS Module',
    38: '(Capitalization)',
    39: 'Pyramids',
    40: 'Hanging Gardens',
    41: 'Colossus',
    42: 'Lighthouse',
    43: 'Great Library',
    44: 'Oracle',
    45: 'Great Wall',
    46: "Sun Tzu's War Academy",
    47: "King Richard's Crusade",
    48: "Marco Polo's Embassy",
    49: "Michelangelo's Chapel",
    50: "Copernicus' Observatory",
    51: "Magellan's Expedition",
    52: "Shakespeare's Theatre",
    53: "Leonardo's Workshop",
    54: "J. S. Bach's Cathedral",
    55: "Isaac Newton's College",
    56: "Adam Smith's Trading Co.",
    57: "Darwin's Voyage",
    58: 'Statue of Liberty',
    59: 'Eiffel Tower',
    60: "Women's Suffrage",
    61: 'Hoover Dam',
    62: 'Manhattan Project',
    63: 'United Nations',
    64: 'Apollo Program',
    65: 'SETI Program',
    66: 'Cure for Cancer',
}


class UnitKey(Enum):
    """Which unit type of the game's table, by its place; the comment is the standard rules' name."""
    SETTLERS = 0                         # Settlers
    ENGINEERS = 1                        # Engineers
    WARRIORS = 2                         # Warriors
    PHALANX = 3                          # Phalanx
    ARCHERS = 4                          # Archers
    LEGION = 5                           # Legion
    PIKEMEN = 6                          # Pikemen
    MUSKETEERS = 7                       # Musketeers
    FANATICS = 8                         # Fanatics
    PARTISANS = 9                        # Partisans
    ALPINE_TROOPS = 10                   # Alpine Troops
    RIFLEMEN = 11                        # Riflemen
    MARINES = 12                         # Marines
    PARATROOPERS = 13                    # Paratroopers
    MECH_INF = 14                        # Mech. Inf.
    HORSEMEN = 15                        # Horsemen
    CHARIOT = 16                         # Chariot
    ELEPHANT = 17                        # Elephant
    CRUSADERS = 18                       # Crusaders
    KNIGHTS = 19                         # Knights
    DRAGOONS = 20                        # Dragoons
    CAVALRY = 21                         # Cavalry
    ARMOR = 22                           # Armor
    CATAPULT = 23                        # Catapult
    CANNON = 24                          # Cannon
    ARTILLERY = 25                       # Artillery
    HOWITZER = 26                        # Howitzer
    FIGHTER = 27                         # Fighter
    BOMBER = 28                          # Bomber
    HELICOPTER = 29                      # Helicopter
    STEALTH_FIGHTER = 30                 # Stlth Ftr.
    STEALTH_BOMBER = 31                  # Stlth Bmbr.
    TRIREME = 32                         # Trireme
    CARAVEL = 33                         # Caravel
    GALLEON = 34                         # Galleon
    FRIGATE = 35                         # Frigate
    IRONCLAD = 36                        # Ironclad
    DESTROYER = 37                       # Destroyer
    CRUISER = 38                         # Cruiser
    AEGIS_CRUISER = 39                   # AEGIS Cruiser
    BATTLESHIP = 40                      # Battleship
    SUBMARINE = 41                       # Submarine
    CARRIER = 42                         # Carrier
    TRANSPORT = 43                       # Transport
    CRUISE_MISSILE = 44                  # Cruise Msl.
    NUCLEAR_MISSILE = 45                 # Nuclear Msl.
    DIPLOMAT = 46                        # Diplomat
    SPY = 47                             # Spy
    CARAVAN = 48                         # Caravan
    FREIGHT = 49                         # Freight
    EXPLORER = 50                        # Explorer

    @property
    def standard_name(self) -> str:
        """The name the standard rules give it (a scenario may give another: the rulebook's object has it)."""
        return _STANDARD_UNIT[self.value]


_STANDARD_UNIT: dict[int, str] = {
    0: 'Settlers',
    1: 'Engineers',
    2: 'Warriors',
    3: 'Phalanx',
    4: 'Archers',
    5: 'Legion',
    6: 'Pikemen',
    7: 'Musketeers',
    8: 'Fanatics',
    9: 'Partisans',
    10: 'Alpine Troops',
    11: 'Riflemen',
    12: 'Marines',
    13: 'Paratroopers',
    14: 'Mech. Inf.',
    15: 'Horsemen',
    16: 'Chariot',
    17: 'Elephant',
    18: 'Crusaders',
    19: 'Knights',
    20: 'Dragoons',
    21: 'Cavalry',
    22: 'Armor',
    23: 'Catapult',
    24: 'Cannon',
    25: 'Artillery',
    26: 'Howitzer',
    27: 'Fighter',
    28: 'Bomber',
    29: 'Helicopter',
    30: 'Stlth Ftr.',
    31: 'Stlth Bmbr.',
    32: 'Trireme',
    33: 'Caravel',
    34: 'Galleon',
    35: 'Frigate',
    36: 'Ironclad',
    37: 'Destroyer',
    38: 'Cruiser',
    39: 'AEGIS Cruiser',
    40: 'Battleship',
    41: 'Submarine',
    42: 'Carrier',
    43: 'Transport',
    44: 'Cruise Msl.',
    45: 'Nuclear Msl.',
    46: 'Diplomat',
    47: 'Spy',
    48: 'Caravan',
    49: 'Freight',
    50: 'Explorer',
}


class UnitRole(Enum):
    """The rules' role of a unit type, in RULES.TXT's order (the Civilopedia's grouping of the units)."""
    ATTACK = "attack"
    DEFEND = "defend"
    SEA = "sea"
    AIR = "air"
    TRANSPORT = "transport"
    SETTLE = "settle"                             # founds cities, terraforms (Settlers, Engineers)
    DIPLOMACY = "diplomacy"                       # Diplomat, Spy, Explorer
    TRADE = "trade"                               # Caravan, Freight


class Ability(Enum):
    """A unit type's abilities: RULES.TXT's flag bits, in their order, as the Civilopedia words them."""
    SEES_TWO_SQUARES = "sees two squares"
    IGNORES_ZOC = "ignores zones of control"
    AMPHIBIOUS = "amphibious"
    SUBMARINE = "submarine"
    ATTACKS_AIR = "attacks air units"
    STAYS_NEAR_LAND = "must stay near land"
    IGNORES_WALLS = "ignores city walls"
    CARRIES_AIR = "carries air units"
    PARADROPS = "paradrops"
    ALPINE = "alpine"
    DOUBLE_DEFENSE_VS_HORSE = "double defense vs horse"
    FREE_UNDER_FUNDAMENTALISM = "free support under fundamentalism"
    DESTROYED_AFTER_ATTACK = "destroyed after attacking"
    DOUBLE_DEFENSE_VS_AIR = "double defense vs air"
    SPOTS_SUBMARINES = "spots submarines"


_ROLES = tuple(UnitRole)                          # RULES.TXT's role numbers
_ABILITIES = tuple(Ability)                       # ... and flag bits


class Domain(Enum):
    GROUND = "ground"
    AIR = "air"
    SEA = "sea"


_GAME_ACTIVE_CIVS = 0x655AE8 + 0x22               # the game header's bitmask of the civilizations in play
_CIVS, _CIV_SIZE, _CIV_LEADER = 0x64C6A0, 0x594, 0x06
#: each civilization's own names (8 × 0xF2: a word, then leader, tribe, adjective and seven titles of 24 characters):
#: what it was given in place of the rules' names, which the leader table marks with a negative string number
_CIV_NAMES, _CIV_NAMES_SIZE, _CIV_NAME_LEN = 0x64BCF8, 0xF2, 24
_MAX_CIVS = 8


def _civ_names(client: Civ2Client) -> tuple[frozenset[int], dict[int, tuple[str, str, str]]]:
    """The peoples in play (leader ids of civilizations 1-7 the game header marks active) and, for each, the names
    its civilization holds of its own: (leader, tribe, adjective). An older bot server that does not hand out the
    names gives none - the rules' names stand."""
    try:
        active = client.read(_GAME_ACTIVE_CIVS, 1)[0]
        civs = client.read(_CIVS, _CIV_SIZE * _MAX_CIVS)
    except Civ2Error:
        return frozenset(), {}
    leaders = {c: struct.unpack_from("<h", civs, c * _CIV_SIZE + _CIV_LEADER)[0]
               for c in range(1, _MAX_CIVS) if active >> c & 1}
    played = frozenset(k for k in leaders.values() if 0 <= k < _LEADER_COUNT)
    try:
        raw = client.read(_CIV_NAMES, _CIV_NAMES_SIZE * _MAX_CIVS)
    except Civ2Error:
        return played, {}

    def field(c: int, k: int) -> str:
        at = c * _CIV_NAMES_SIZE + 2 + k * _CIV_NAME_LEN
        return raw[at:at + _CIV_NAME_LEN].split(b"\0")[0].decode("cp1252", "replace").strip()
    return played, {k: (field(c, 0), field(c, 1), field(c, 2)) for c, k in leaders.items() if 0 <= k < _LEADER_COUNT}


def _read_up_to(client: Civ2Client, address: int, size: int, page: int = 0x1000) -> bytes:
    """Up to `size` bytes from `address`, page by page, stopping at memory that cannot be read: the string pool can
    lie near the end of what the game has mapped, and where it lies differs from one start of the game to the next."""
    try:
        return client.read(address, size)                         # one request, where it can be read whole
    except Civ2Error:
        pass
    out = b""
    while len(out) < size:
        try:
            out += client.read(address + len(out), min(page - (address + len(out)) % page, size - len(out)))
        except Civ2Error:
            if not out:
                raise
            break
    return out


@dataclass(frozen=True, repr=False, eq=False)
class Advance:
    """An advance as the Civilopedia describes it - one object per advance in a rulebook, so it can be compared and
    looked up by identity. `requires`: the advances it builds on (none, one or two). What it enables - unit types,
    improvements, wonders, a government - and what it ends, the rulebook answers (`Rulebook.enabled_by`)."""
    id: int
    name: str
    requires: tuple["Advance", ...]
    researchable: bool

    @property
    def key(self) -> "AdvanceKey | None":
        """Which advance of the game's table this is (see `AdvanceKey`); None past the standard ones."""
        return AdvanceKey(self.id) if 0 <= self.id < len(AdvanceKey) else None

    # an entity is one place in the game's tables: equal by kind, place and name - cheap to hash, and the same after a
    # bot's restart has read the rulebook anew (its memory holds the earlier objects)
    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and (self.id, self.name) == (other.id, other.name)

    def __hash__(self) -> int:
        return hash((type(self).__name__, self.id, self.name))

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name})"     # the name alone: an advance's requires reach far back


class UnitRules:
    """The rules a unit type's numbers and abilities carry, as the Civilopedia states them: shared by `UnitType` and
    any reduction of it a bot keeps with the same fields (domain, moves, range, abilities)."""
    domain: Domain
    moves: int
    range: int
    abilities: frozenset[Ability]

    @property
    def fuel(self) -> int | None:
        """An air unit's moves aloft before it must land in a city, on an airbase or a carrier (the status panel's
        "(24)" on a full tank: its moves times its range in turns); None for what never runs out."""
        return self.moves * self.range if self.domain is Domain.AIR and self.range > 0 else None

    @property
    def attacks_air(self) -> bool:
        """A fighter: the one kind that may attack an air unit in flight ("Only Fighters may attack enemy air units")."""
        return Ability.ATTACKS_AIR in self.abilities

    @property
    def is_missile(self) -> bool:
        """Spent by its own attack (a cruise or nuclear missile)."""
        return Ability.DESTROYED_AFTER_ATTACK in self.abilities


@dataclass(frozen=True, repr=False, eq=False)
class UnitType(UnitRules):
    """A unit type as the Civilopedia describes it. `requires` is the advance needed; None = no requirement."""
    id: int
    name: str
    domain: Domain
    moves: int                                    # whole moves per turn
    range: int                                    # air: turns in the air before fuel runs out (0 = unlimited)
    attack: int
    defense: int
    hit_points: int                               # as the Defense Minister writes it: 1, 2, 3 (times 10 in combat)
    firepower: int
    cost: int                                     # shields
    hold: int                                     # slots for units aboard
    requires: Advance | None
    obsolete_with: Advance | None                 # the advance that makes the type obsolete
    abilities: frozenset[Ability]
    buildable: bool                               # False = does not exist in this game's rules ("no")
    role: UnitRole | None = None                  # None: a role number the rules' table does not hold

    @property
    def key(self) -> "UnitKey | None":
        """Which unit type of the game's table this is (see `UnitKey`); None past the standard ones."""
        return UnitKey(self.id) if 0 <= self.id < len(UnitKey) else None

    # an entity is one place in the game's tables: equal by kind, place and name - cheap to hash, and the same after a
    # bot's restart has read the rulebook anew (its memory holds the earlier objects)
    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and (self.id, self.name) == (other.id, other.name)

    def __hash__(self) -> int:
        return hash((type(self).__name__, self.id, self.name))

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name})"     # the name alone: an advance's requires reach far back


@dataclass(frozen=True, repr=False, eq=False)
class ImprovementType:
    id: int
    name: str
    cost: int                                     # shields
    upkeep: int                                   # gold per turn
    requires: Advance | None
    is_wonder: bool
    buildable: bool
    expires_with: Advance | None = None           # the advance that ends a wonder's effect; None = it never does

    @property
    def key(self) -> "ImprovementKey | None":
        """Which improvementtype of the game's table this is (see `ImprovementKey`); None past the standard ones."""
        return ImprovementKey(self.id) if 1 <= self.id <= len(ImprovementKey) else None

    # an entity is one place in the game's tables: equal by kind, place and name - cheap to hash, and the same after a
    # bot's restart has read the rulebook anew (its memory holds the earlier objects)
    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and (self.id, self.name) == (other.id, other.name)

    def __hash__(self) -> int:
        return hash((type(self).__name__, self.id, self.name))

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.name})"     # the name alone: an advance's requires reach far back


Buildable = UnitType | ImprovementType           # what a city can build


@dataclass(frozen=True)
class Enables:
    """What an advance brings in the Civilopedia: the unit types and improvements (wonders among them) it allows,
    the government it allows, and the unit types it makes obsolete and the wonders whose effect it ends."""
    units: tuple[UnitType, ...]
    improvements: tuple[ImprovementType, ...]
    government: "Government | None"
    obsoletes: tuple[UnitType, ...]
    ends: tuple[ImprovementType, ...]


@dataclass(frozen=True)
class People:
    """A people: "Romans" (plural, as in the Foreign Minister's list) and "Roman" (the adjective, as in window titles).
    `id` is its number in the rules (the leader table), the one a power of the game (`ForeignPower.people`) is
    played as - so a people and the power that plays it are matched by the object, not by a name. The names are the
    ones the game writes for it: the rules' own, or those its civilization was given in their place - a tribe a player
    named at the start, which may be blank or another people's name. A name is therefore no key (`Rulebook.people_told`)."""
    id: int
    plural: str
    adjective: str
    leader: str = field(compare=False)                    # the rules' leader; a player may name another
    # the people's temperament, as the rules set it (RULES.TXT @LEADERS, the leader table's first three bytes): the
    # game's AI plays each people by it, and a player who knows the peoples knows what to expect of them
    aggressive: int = field(default=0, compare=False)     # 1 aggressive, 0, -1 rational
    expansionist: int = field(default=0, compare=False)   # 1 expansionist, 0, -1 perfectionist
    civilized: int = field(default=0, compare=False)      # 1 civilized, 0, -1 militaristic

    def __str__(self) -> str:
        return self.plural

    @staticmethod
    def named(word: str) -> "People":
        """A people known only by the word a list writes ("Vikings"): for choosing one before a game has its rules
        (`GameSetup`, `Lobby.rejoin`), where the game's lists are all there is. Not one of a rulebook's (id -1)."""
        return People(-1, word.strip(), word.strip(), "")


#: the barbarians, as the game's messages name them ("Barbarians capture Pompeii."): no people of the rules' table,
#: and no power to treat with
BARBARIANS = People(-2, "Barbarians", "Barbarian", "")


@dataclass(frozen=True)
class Rulebook:
    unit_types: tuple[UnitType, ...]
    improvement_types: tuple[ImprovementType, ...]            # index 0 is empty ("Nothing")
    advance_list: tuple[Advance, ...]
    peoples: tuple[People, ...]                   # index = leader number (TCiv.Leader, zero-based)
    shield_row: int                               # shields per row in the shield box: costs are whole rows
    aqueduct_size: int = 8                        # the size a city exceeds only with an Aqueduct (RULES.TXT @COSMIC)
    sewer_size: int = 12                          # ... and with a Sewer System
    #: "City size for first unhappiness at Chieftain level" (RULES.TXT @COSMIC): the citizens born content in a city
    #: at Chieftain before the empire's size counts; each level up makes one fewer content
    first_unhappy_size: int = 7
    #: "Riot factor based on # cities (higher factor lessens the effect)" (RULES.TXT @COSMIC; the Cheat menu's
    #: help: "the maximum number of cities you can control before the size of your empire starts to cause
    #: unhappiness"). The rules hold this one number; the game's own scaling of it by government and difficulty is
    #: in no file a player reads, and is left out here.
    riot_factor: int = 14
    #: the peoples (their ids) the game's civilizations play - every power in the game, met or not, as the leader
    #: table says who plays (`ForeignPower.people`). Where two peoples go by the same name (a tribe a player named
    #: after one of the rules'), the one in play is the one a list or a message means.
    in_play: frozenset[int] = frozenset()

    @classmethod
    def read(cls, client: Civ2Client) -> "Rulebook":
        (ptr,) = struct.unpack("<I", client.read(_STRING_POOL_PTR, 4))
        pool, strings, i = _read_up_to(client, ptr, 0x8000), [], 0
        while i < len(pool):
            j = pool.find(b"\0", i)
            j = len(pool) if j < 0 else j
            strings.append(pool[i:j].decode("cp1252", "replace"))
            i = j
            while i < len(pool) and pool[i] == 0:
                i += 1

        def text(index: int, fallback: str) -> str:
            return strings[index] if 0 <= index < len(strings) else fallback

        cosmic = client.read(_COSMIC, _COSMIC_SIZE)
        row = cosmic[4] or 10                                        # RowsInShieldBox
        raw = client.read(_ADVANCES, _ADVANCE_SIZE * _ADVANCE_COUNT)
        names = [text(struct.unpack_from("<i", raw, k * _ADVANCE_SIZE + 4)[0], f"advance#{k}") for k in range(_ADVANCE_COUNT)]

        links = [struct.unpack_from("<bb", raw, k * _ADVANCE_SIZE + 0x0E) for k in range(_ADVANCE_COUNT)]
        built: dict[int, Advance] = {}

        def make(k: int, path: frozenset[int] = frozenset()) -> Advance:
            # the advances in dependency order, each one object that the others refer to (a loop in a scenario's
            # rules is cut where it closes)
            if k in built:
                return built[k]
            first, second = links[k]
            needs = tuple(make(n, path | {k}) for n in (first, second)
                          if 0 <= n < _ADVANCE_COUNT and n not in path and n != k)
            built[k] = Advance(k, names[k], needs, _NEVER not in (first, second))
            return built[k]
        advances = [make(k) for k in range(_ADVANCE_COUNT)]

        def advance_of(index: int) -> Advance | None:
            return advances[index] if 0 <= index < len(advances) else None

        raw = client.read(_UNIT_TYPES, _UNIT_TYPE_SIZE * _UNIT_TYPE_COUNT)
        units = []
        for k in range(_UNIT_TYPE_COUNT):
            name_index, flags, until, domain, move, rng, att, dfn, hp, fp, cost, hold, role, preq = \
                struct.unpack_from("<IIbBBBBBBBBBBb", raw, k * _UNIT_TYPE_SIZE)
            units.append(UnitType(k, text(name_index, f"unit#{k}"), Domain(("ground", "air", "sea")[domain if domain < 3 else 0]),
                                  move // max(1, cosmic[0]) if move >= cosmic[0] > 0 and move % cosmic[0] == 0 else move,
                                  rng, att, dfn, hp // 10 if hp >= 10 else hp, fp, cost * row, hold, advance_of(preq),
                                  advance_of(until), frozenset(a for bit, a in enumerate(_ABILITIES) if flags >> bit & 1),
                                  preq != _NEVER, _ROLES[role] if 0 <= role < len(_ROLES) else None))

        raw = client.read(_IMPROVEMENTS, _IMPROVEMENT_SIZE * _IMPROVEMENT_COUNT)
        try:
            expiry = client.read(_WONDER_EXPIRY, _IMPROVEMENT_COUNT - _FIRST_WONDER)
        except Civ2Error:
            # An older bot server does not hand this area out. It is the one part of the rules that is an addition
            # rather than a foundation, so the rest of the rulebook is read all the same and the wonders simply
            # have no expiry: what is not known is left out, not guessed at.
            expiry = bytes([_EXPIRY_NEVER]) * (_IMPROVEMENT_COUNT - _FIRST_WONDER)
        improvements = []
        for k in range(_IMPROVEMENT_COUNT):
            name_index, cost, upkeep, preq = struct.unpack_from("<IBBb", raw, k * _IMPROVEMENT_SIZE)
            ends = expiry[k - _FIRST_WONDER] if k >= _FIRST_WONDER else _EXPIRY_NEVER
            improvements.append(ImprovementType(k, text(name_index, f"improvement#{k}"), cost * row, upkeep,
                                                advance_of(preq), k >= _FIRST_WONDER, preq != _NEVER and k > 0,
                                                advance_of(ends) if ends != _EXPIRY_NEVER else None))

        raw = client.read(_LEADERS, _LEADER_SIZE * _LEADER_COUNT)
        played, own = _civ_names(client)
        peoples = []
        for k in range(_LEADER_COUNT):
            attack, expand, civilize = struct.unpack_from("<bbb", raw, k * _LEADER_SIZE)
            # A string's number in the rules' pool; a negative number is the game's mark for a name the civilization
            # was given in place of the rules' - a tribe a player named at the start, a leader of their own - which
            # stands in the civilization's own names (blank where it was given blank, as the game then writes it).
            leader, plural, adjective = struct.unpack_from("<hhh", raw, k * _LEADER_SIZE + 0x0A)
            mine = own.get(k, ("", "", ""))

            def name(index: int, field: int) -> str:
                return mine[field] if index < 0 else text(index, "")
            peoples.append(People(k, name(plural, 1), name(adjective, 2), name(leader, 0), attack, expand, civilize))
        return cls(tuple(units), tuple(improvements), tuple(advances), tuple(peoples), row,
                   cosmic[_COSMIC_AQUEDUCT] or 8, cosmic[_COSMIC_SEWER] or 12,
                   cosmic[_COSMIC_FIRST_UNHAPPY] or 7, cosmic[_COSMIC_RIOT_FACTOR] or 14, played)

    # --- names -----------------------------------------------------------------------
    @property
    def unit_kinds(self) -> tuple[str, ...]:
        return tuple(u.name for u in self.unit_types)

    @property
    def improvements(self) -> tuple[str, ...]:
        return tuple(i.name for i in self.improvement_types)

    @property
    def advances(self) -> tuple[str, ...]:
        return tuple(a.name for a in self.advance_list)

    def unit_of(self, type_id: int) -> UnitType:
        """The unit type the game's number means; a number past the rules' table (a corrupt read) gives a placeholder
        that can do nothing, named "unit#N"."""
        if 0 <= type_id < len(self.unit_types):
            return self.unit_types[type_id]
        return UnitType(type_id, f"unit#{type_id}", Domain.GROUND, 0, 0, 0, 0, 0, 0, 0, 0, None, None, frozenset(), False)

    def build_of(self, code: int) -> "UnitType | ImprovementType":
        """What a city's build code means: >= 0 a unit type, < 0 an improvement or a wonder (a placeholder past the
        rules' table, as `unit_of`)."""
        if code >= 0:
            return self.unit_of(code)
        if -code < len(self.improvement_types):
            return self.improvement_types[-code]
        return ImprovementType(-code, f"improvement#{-code}", 0, 0, None, False, False)

    def unit_kind(self, type_id: int) -> str:
        return self.unit_types[type_id].name if 0 <= type_id < len(self.unit_types) else f"unit#{type_id}"

    def buildable(self, code: int) -> str:
        """The city's build code: >= 0 is a unit type, < 0 is an improvement/a wonder."""
        if code >= 0:
            return self.unit_kind(code)
        return self.improvement_types[-code].name if -code < len(self.improvement_types) else f"improvement#{-code}"

    def advance(self, advance_id: int) -> Advance | None:
        """The advance the game's number means; None for none (-1) or a number past the table."""
        return self.advance_list[advance_id] if 0 <= advance_id < len(self.advance_list) else None

    # --- look up --------------------------------------------------------------------
    def unit_type(self, name: str) -> UnitType | None:
        return next((u for u in self.unit_types if u.name == name), None)

    def improvement_type(self, name: str) -> ImprovementType | None:
        return next((i for i in self.improvement_types if i.name == name and i.id > 0), None)

    def buildable_named(self, name: str) -> "Buildable | None":
        """What a build list's row, a city's improvement list or a message names: an improvement or wonder, else a
        unit type."""
        return self.improvement_type(name.strip()) or self.unit_type(name.strip())

    def advance_of(self, key: AdvanceKey) -> Advance:
        """The advance at the key's place in the game's table, whatever this game calls it."""
        return self.advance_list[key.value]

    def improvement_of(self, key: ImprovementKey) -> ImprovementType:
        """The improvement or wonder at the key's place in the game's table."""
        return self.improvement_types[key.value]

    def unit_type_of(self, key: UnitKey) -> UnitType:
        """The unit type at the key's place in the game's table."""
        return self.unit_types[key.value]

    def advance_named(self, name: str) -> Advance | None:
        """The advance a text names; "Future Technology 3", as the lists count it, is Future Technology."""
        name = name.strip()
        found = next((a for a in self.advance_list if a.name == name), None)
        if found is None and (m := re.fullmatch(r"(.+?)\s+\d+", name)):
            found = next((a for a in self.advance_list if a.name == m[1]), None)
        return found

    # A people's names are the game's: the rules' own, or those its civilization was given in their place (a tribe a
    # player named at the start, which may be blank, or the name of another people). A name is therefore no key: a
    # word that names two peoples of the game, or a blank one, names none here - the caller tells them apart the way
    # a player does, by the leader the row or the title names, the tile a unit or a city stands on, the power it is.
    def _peoples(self) -> list[People]:
        """The peoples a name may mean: those in play, and the rules' others that have a name."""
        return [p for p in self.peoples if p.plural or p.id in self.in_play]

    def _alone(self, found: "list[People]") -> People | None:
        """The one people of `found` - the one in play where others of the same name are not."""
        if len(found) > 1:
            found = [p for p in found if p.id in self.in_play] or found
        return found[0] if len(found) == 1 else None

    def people_named(self, word: str) -> People | None:
        """The people a message names, by its plural ("Egyptians"), its adjective ("Egyptian") or else its leader.
        None for a blank word, and for a word that names more than one people in play (two tribes called alike)."""
        w = word.strip()
        if not w:
            return None
        if w in (BARBARIANS.plural, BARBARIANS.adjective) and not any(w in (p.plural, p.adjective) for p in self._peoples()):
            return BARBARIANS
        return self._alone([p for p in self._peoples() if w in (p.plural, p.adjective)]
                           or [p for p in self._peoples() if w == p.leader])

    def people_led_in(self, title: str) -> People | None:
        """The people whose leader a dialog's title names, after the leader's title ("Consul Mohandas Gandhi"): the
        name each people's leader has in this game. None where no leader's name ends the title, or the name is two
        peoples' leaders'."""
        t = title.strip()
        found = [p for p in self._peoples() if p.leader and (t == p.leader or t.endswith(" " + p.leader))]
        longest = max((len(p.leader) for p in found), default=0)    # "Genghis Khan" before a "Khan" of another
        return self._alone([p for p in found if len(p.leader) == longest])

    def people_told(self, word: str, leader: str = "", among: "Iterable[People] | None" = None) -> People | None:
        """The people a row or a title names by its tribe's word and its leader ("King Tokugawa of the Japanese"),
        told apart the way a player tells them: by the word where it names one people alone - a blank word names
        the people whose name is blank - else by the leader (`leader`: the title and name the row writes). `among`:
        the peoples the list can hold (the powers met), else every people in play. None where neither tells one
        people apart."""
        w, t = word.strip(), leader.strip()
        pool = list(among) if among is not None else self._peoples()
        found = [p for p in pool if w in (p.plural, p.adjective)] if w or among is not None \
            else [p for p in pool if p.id in self.in_play and "" in (p.plural, p.adjective)]
        if len(found) != 1 and t:
            led = [p for p in (found or pool) if p.leader and (t == p.leader or t.endswith(" " + p.leader))]
            if led:
                longest = max(len(p.leader) for p in led)
                found = [p for p in led if len(p.leader) == longest]
        if len(found) > 1 and among is None:
            found = [p for p in found if p.id in self.in_play] or found
        return found[0] if len(found) == 1 else None

    def people_shown(self, word: str) -> People:
        """The people a list on the screen shows by its name - or, where the name tells no people of the game apart
        (blank, or two peoples' - see `people_told`), an unknown people of that name with id -1, which is no power's
        and so never mistaken for one."""
        return self.people_named(word) or People.named(word)

    def enabled_by(self, advance: Advance) -> Enables:
        """What the advance brings, as the Civilopedia lists it."""
        from .world import Government
        governments = {"Monarchy": Government.MONARCHY, "The Republic": Government.REPUBLIC,
                       "Communism": Government.COMMUNISM, "Fundamentalism": Government.FUNDAMENTALISM,
                       "Democracy": Government.DEMOCRACY}
        return Enables(tuple(u for u in self.unit_types if u.requires == advance and u.buildable),
                       tuple(i for i in self.improvement_types if i.requires == advance and i.buildable),
                       governments.get(advance.name),
                       tuple(u for u in self.unit_types if u.obsolete_with == advance),
                       tuple(i for i in self.improvement_types if i.expires_with == advance))

    def people_in_slot(self, params: "Mapping[str, str | int]", slot: str) -> People | None:
        """The people a dialog's placeholder (`slot`, "STRING0") names: the one the game itself named there where the
        game handed the slot a people's own name (its "PEOPLE0", the leader id - a blank tribe's, or one named like
        another, is told apart so), else by the word (`people_named`)."""
        marked = params.get("PEOPLE" + slot.removeprefix("STRING"))
        if isinstance(marked, int):
            found = self.people(marked)
            if found is not None:
                return found
        word = params.get(slot)
        return self.people_named(word) if isinstance(word, str) else None

    def people(self, leader_id: int) -> People | None:
        """The people at its place in the leader table (`TCiv.Leader`): one in play whatever it is called (a blank
        name included), another where the rules name it."""
        if not 0 <= leader_id < len(self.peoples):
            return None
        p = self.peoples[leader_id]
        return p if p.plural or leader_id in self.in_play else None

    def path_to(self, goal: Advance, known: "frozenset[Advance] | set[Advance]") -> tuple[Advance, ...]:
        """The advances remaining to reach `goal`, in an order where the prerequisites come first."""
        order: list[Advance] = []

        def visit(advance: Advance) -> None:
            if advance in known or advance in order:
                return
            for needed in advance.requires:
                visit(needed)
            order.append(advance)

        visit(goal)
        return tuple(order)
