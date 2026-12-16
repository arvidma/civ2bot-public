"""A rulebook for tests: the standard rules' advances, improvements and unit types, each at its place in the game's
tables (so that its key is the one the game's would have), with the figures the tests rely on; and placeholders
("s0" ... "s9") past the standard ones for a full set of a dialog's parameters."""
from typing import Any

from civ2bot.rulebook import (Ability, Advance, AdvanceKey, Buildable, Domain, ImprovementKey, ImprovementType, People,
                              Rulebook, UnitKey, UnitRole, UnitType)

PLACEHOLDERS = tuple(f"s{i}" for i in range(10))
ADVANCE_NAMES = tuple(k.standard_name for k in AdvanceKey) + PLACEHOLDERS
#: the prerequisites the tests rely on, as the standard rules have them
REQUIRES = {"Code of Laws": ("Alphabet",), "Monarchy": ("Ceremonial Burial", "Code of Laws"),
            "Currency": ("Bronze Working",), "Writing": ("Alphabet",), "Literacy": ("Writing", "Code of Laws"),
            "The Republic": ("Code of Laws", "Literacy"), "Trade": ("Code of Laws", "Writing", ),
            "Philosophy": ("Mysticism", "Medicine"), "Mysticism": ("Ceremonial Burial", "Philosophy"),
            "Electricity": ("Metallurgy", "Magnetism"), "Railroad": ("Bridge Building",),
            # the way to the Howitzer, for the era its advances imply (garrison.implied_era)
            "Robotics": ("Mobile Warfare", "Computers"), "Mobile Warfare": ("Automobile", "Tactics"),
            "Computers": ("Mass Production", "Miniaturization"), "Miniaturization": ("Machine Tools", "Electronics"),
            "Automobile": ("Combustion", "Steel"), "Steel": ("Electricity", "Industrialization")}
PEOPLES = (("Romans", "Roman", "Caesar"), ("Egyptians", "Egyptian", "Ramesses"), ("Sioux", "Sioux", "Sitting Bull"),
           ("Chinese", "Chinese", "Mao Tse Tung"), ("Mongols", "Mongol", "Genghis Khan"), ("Japanese", "Japanese", "Tokugawa"),
           ("Greeks", "Greek", "Alexander"), ("Zulus", "Zulu", "Shaka"), ("Babylonians", "Babylonian", "Hammurabi"),
           ("Germans", "German", "Frederick"), ("Americans", "American", "Abe Lincoln"), ("Indians", "Indian", "Gandhi"),
           ("Russians", "Russian", "Stalin"), ("French", "French", "Napoleon"), ("Aztecs", "Aztec", "Montezuma"),
           ("English", "English", "Elizabeth"), ("Celts", "Celtic", "Brennus"), ("Vikings", "Viking", "Ragnar"),
           ("Spanish", "Spanish", "Isabella"), ("Persians", "Persian", "Xerxes"), ("Carthaginians", "Carthaginian", "Hannibal"),
           *((f"s{i}", f"s{i}", f"leader{i}") for i in range(10)))
IMPROVEMENT_NAMES = ("Nothing",) + tuple(k.standard_name for k in ImprovementKey) + PLACEHOLDERS
#: (cost, upkeep) where the tests rely on the standard figures; 40 shields and 1 gold otherwise
IMPROVEMENT_COST = {"Temple": (40, 1), "Library": (90, 1), "Granary": (60, 1), "City Walls": (60, 0),
                    "Barracks": (40, 1), "Palace": (100, 0), "Courthouse": (60, 1), "Colosseum": (70, 4),
                    "MarketPlace": (80, 1), "Harbor": (60, 1), "Aqueduct": (80, 2)}
WONDERS = frozenset(k.standard_name for k in ImprovementKey if k.value >= ImprovementKey.PYRAMIDS.value)
#: the advance each unit type needs, where the tests rely on it
UNIT_REQUIRES = {"Phalanx": "Bronze Working", "Legion": "Iron Working", "Horsemen": "Horseback Riding",
                 "Catapult": "Mathematics", "Explorer": "Seafaring", "Diplomat": "Writing", "Trireme": "Map Making",
                 "Caravel": "Navigation", "Howitzer": "Robotics"}


# --- unit types by name: the standard rules' figures --------------------------------------------------------------

_G, _S, _A = Domain.GROUND, Domain.SEA, Domain.AIR
#: name: (domain, attack, defense, moves, hit points, firepower, cost, hold, role, abilities) - the standard rules
UNIT_TABLE: dict[str, tuple[Any, ...]] = {
    "Settlers": (_G, 0, 1, 1, 2, 1, 30, 0, UnitRole.SETTLE, ()),
    "Engineers": (_G, 0, 2, 2, 2, 1, 40, 0, UnitRole.SETTLE, ()),
    "Warriors": (_G, 1, 1, 1, 1, 1, 10, 0, UnitRole.DEFEND, ()),
    "Phalanx": (_G, 1, 2, 1, 1, 1, 20, 0, UnitRole.DEFEND, ()),
    "Fanatics": (_G, 4, 4, 1, 2, 1, 20, 0, UnitRole.DEFEND, (Ability.FREE_UNDER_FUNDAMENTALISM,)),
    "Pikemen": (_G, 1, 2, 1, 1, 1, 20, 0, UnitRole.DEFEND, (Ability.DOUBLE_DEFENSE_VS_HORSE,)),
    "Musketeers": (_G, 3, 3, 1, 2, 1, 30, 0, UnitRole.DEFEND, ()),
    "Riflemen": (_G, 5, 4, 1, 2, 1, 40, 0, UnitRole.DEFEND, ()),
    "Alpine Troops": (_G, 5, 5, 1, 2, 1, 50, 0, UnitRole.DEFEND, (Ability.ALPINE,)),
    "Mech. Inf.": (_G, 6, 6, 3, 3, 1, 50, 0, UnitRole.DEFEND, ()),
    "Legion": (_G, 4, 2, 1, 1, 1, 40, 0, UnitRole.ATTACK, ()),
    "Horsemen": (_G, 2, 1, 2, 1, 1, 20, 0, UnitRole.ATTACK, ()),
    "Catapult": (_G, 6, 1, 1, 1, 1, 40, 0, UnitRole.ATTACK, ()),
    "Armor": (_G, 10, 5, 3, 3, 1, 80, 0, UnitRole.ATTACK, ()),
    "Howitzer": (_G, 12, 2, 2, 3, 2, 70, 0, UnitRole.ATTACK, (Ability.IGNORES_WALLS,)),
    "Explorer": (_G, 0, 1, 1, 1, 1, 30, 0, UnitRole.ATTACK, (Ability.IGNORES_ZOC,)),
    "Diplomat": (_G, 0, 1, 2, 1, 1, 30, 0, UnitRole.DIPLOMACY, (Ability.IGNORES_ZOC,)),
    "Caravan": (_G, 0, 1, 1, 1, 1, 50, 0, UnitRole.TRADE, (Ability.IGNORES_ZOC,)),
    "Freight": (_G, 0, 1, 2, 1, 1, 80, 0, UnitRole.TRADE, (Ability.IGNORES_ZOC,)),
    "Trireme": (_S, 1, 1, 3, 1, 1, 40, 2, UnitRole.TRANSPORT, (Ability.STAYS_NEAR_LAND,)),
    "Caravel": (_S, 2, 1, 3, 1, 1, 40, 3, UnitRole.TRANSPORT, ()),
    "Cruiser": (_S, 6, 6, 5, 3, 2, 80, 0, UnitRole.SEA, ()),
    "Destroyer": (_S, 4, 4, 8, 3, 1, 60, 0, UnitRole.SEA, ()),
    "AEGIS Cruiser": (_S, 8, 8, 5, 3, 2, 100, 0, UnitRole.SEA, (Ability.DOUBLE_DEFENSE_VS_AIR,)),
    "Battleship": (_S, 12, 12, 4, 4, 2, 160, 0, UnitRole.SEA, ()),
    "Transport": (_S, 0, 3, 5, 3, 1, 50, 8, UnitRole.TRANSPORT, ()),
    "Carrier": (_S, 1, 9, 5, 4, 2, 160, 8, UnitRole.SEA, (Ability.CARRIES_AIR,)),
    "Fighter": (_A, 4, 3, 10, 2, 2, 60, 0, UnitRole.AIR, (Ability.ATTACKS_AIR,)),
    "Bomber": (_A, 12, 1, 8, 2, 2, 120, 0, UnitRole.AIR, ()),
    "Cruise Msl.": (_A, 18, 0, 12, 1, 3, 60, 0, UnitRole.ATTACK, (Ability.DESTROYED_AFTER_ATTACK,)),
    "Nuclear Msl.": (_A, 99, 0, 16, 1, 1, 160, 0, UnitRole.ATTACK, (Ability.DESTROYED_AFTER_ATTACK,)),
    "Paratroopers": (_G, 6, 4, 1, 2, 1, 60, 0, UnitRole.DEFEND, (Ability.PARADROPS,)),
    "Spy": (_G, 0, 0, 3, 1, 1, 30, 0, UnitRole.DIPLOMACY, (Ability.IGNORES_ZOC,)),
}


UNIT_NAMES = tuple(k.standard_name for k in UnitKey) + PLACEHOLDERS
_DEFAULT_UNIT = (_G, 1, 1, 1, 1, 1, 10, 0, UnitRole.DEFEND, ())


def _advances() -> tuple[Advance, ...]:
    built: dict[str, Advance] = {}

    def make(name: str) -> Advance:
        if name not in built:
            needs = tuple(make(r) for r in REQUIRES.get(name, ()) if r != name and name not in REQUIRES.get(r, ()))
            built[name] = Advance(ADVANCE_NAMES.index(name), name, needs, True)
        return built[name]
    return tuple(make(n) for n in ADVANCE_NAMES)


def _unit(k: int, name: str, advances: dict[str, Advance]) -> UnitType:
    d, a, df, mv, hp, fp, cost, hold, role, ab = UNIT_TABLE.get(name, _DEFAULT_UNIT)
    needs = advances.get(UNIT_REQUIRES.get(name, ""))
    return UnitType(k, name, d, mv, 0, a, df, hp, fp, cost, hold, needs, None, frozenset(ab), True, role)


def rules() -> Rulebook:
    advances = _advances()
    by_name = {a.name: a for a in advances}
    improvements = tuple(ImprovementType(k, name, *IMPROVEMENT_COST.get(name, (40, 1)), None, name in WONDERS, k > 0)
                         for k, name in enumerate(IMPROVEMENT_NAMES))
    units = tuple(_unit(k, name, by_name) for k, name in enumerate(UNIT_NAMES))
    peoples = tuple(People(k, p, a, leader) for k, (p, a, leader) in enumerate(PEOPLES))
    return Rulebook(units, improvements, advances, peoples, 10)


RULES = rules()
A = {a.name: a for a in RULES.advance_list}
P = {p.plural: p for p in RULES.peoples}
I = {i.name: i for i in RULES.improvement_types}


def N(word: str) -> People:
    """The fixture's People for a plural, an adjective or a leader."""
    found = RULES.people_named(word)
    assert found is not None, word
    return found


_TYPES: dict[str, Buildable] = {}


def T(name: str) -> Buildable:
    """The unit type or improvement a test names: the test rulebook's own object, or one made for a name it lacks
    (one object per name)."""
    found = RULES.buildable_named(name) if name else None
    if found is not None:
        return found
    if name not in _TYPES:
        _TYPES[name] = ImprovementType(-1 - len(_TYPES), name, 40, 1, None, False, bool(name))
    return _TYPES[name]


def U(name: str) -> UnitType:
    """A unit type by name (one of the rules')."""
    t = RULES.unit_type(name)
    assert t is not None, name
    return t
