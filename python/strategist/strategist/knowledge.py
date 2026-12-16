"""The rulebook reduced to what the Strategist plans with: unit roles, costs, prerequisites, and the yield it expects
of a developed tile.

None of this is read from the game's hidden state. The unit values come from `Player.rulebook` (the Civilopedia's
unit pages); terrain yields and combat odds are the API's (`civ2bot.civilopedia`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

from civ2bot.civilopedia import MINE_BONUS, Yield, govern, tile_yield
from civ2bot.rulebook import (Ability, Advance, AdvanceKey, Buildable, Domain, ImprovementKey, ImprovementType, Rulebook, UnitKey,
                         UnitRole, UnitRules, UnitType)
from civ2bot.world import Government, Improvement, Terrain
from .value import Weights


def developed_yield(terrain: Terrain, river: bool, government: Government | None = None, special: int = 0,
                    mined: bool = False) -> Yield:
    """The yield a tile reaches with the improvements settlers make (irrigation where it pays, or a mine where
    `mined`, a road where it gives trade) - under the government, where one is given (despotism takes back what
    irrigation adds to grassland; a republic adds trade)."""
    work = Improvement.MINING if mined and terrain in MINE_BONUS else Improvement.IRRIGATION
    return govern(tile_yield(terrain, river, frozenset({work, Improvement.ROAD}), special=special), government)


def best_developed(terrain: Terrain, river: bool, weights: "Weights", government: Government | None = None,
                   special: int = 0) -> Yield:
    """The development worth more under the weights: irrigated, or mined where the terrain takes a mine (hills: a
    food irrigated, three shields mined). Hills were counted irrigated, so no city ever claimed one to work, no
    mine was ever a job, and a realm of 46 cities made 62 shields a turn (b233, turn 437)."""
    irrigated = developed_yield(terrain, river, government, special)
    if terrain not in MINE_BONUS:
        return irrigated
    mined = developed_yield(terrain, river, government, special, mined=True)
    return mined if weights.tile(mined) > weights.tile(irrigated) else irrigated


class Role(Enum):
    SETTLER = "settler"            # founds cities and improves land
    DEFENDER = "defender"          # defence at least as good as attack
    ATTACKER = "attacker"
    EXPLORER = "explorer"
    TRADER = "trader"              # caravan, freight
    DIPLOMAT = "diplomat"
    SHIP = "ship"
    AIR = "air"


_ROLE_OF = {UnitRole.SETTLE: Role.SETTLER, UnitRole.TRADE: Role.TRADER, UnitRole.DIPLOMACY: Role.DIPLOMAT}
DEFENDING_SHARE = 0.75       # a rules' defender with a defence of this share of its attack or more guards (Riflemen)


@dataclass(frozen=True)
class UnitStats(UnitRules):
    """A unit type as the Civilopedia describes it, reduced to what the bot plans with. The rules its numbers carry
    (fuel, attacks_air, is_missile) are the rulebook's (`UnitRules`)."""
    kind: UnitType
    domain: Domain
    attack: int
    defense: int
    moves: int
    hit_points: int          # 1, 2, 3 ... (times 10 in combat)
    firepower: int
    cost: int                # shields
    requires: Advance | None = None
    hold: int = 0            # units a ship carries
    range: int = 0           # air: turns aloft before the fuel runs out (0 = unlimited)
    abilities: frozenset[Ability] = frozenset()

    @property
    def name(self) -> str:
        return self.kind.name

    @property
    def key(self) -> UnitKey | None:
        return self.kind.key

    @property
    def role(self) -> Role:
        if self.kind.role in _ROLE_OF:                 # the rules' own: settlers, caravans, diplomats
            return _ROLE_OF[self.kind.role]
        if self.domain is Domain.SEA:
            return Role.SHIP
        if self.domain is Domain.AIR:
            return Role.AIR
        if self.attack == 0 and self.defense <= 1:
            return Role.EXPLORER
        # A unit the rules call a defender, its defence near its attack, is a guard: Riflemen (A5 D4) are what the
        # build side buys to hold a city, and as "attackers" they stood in the realm's garrisons counted at half a
        # guard and as a whole attack arm waiting outside any campaign (b747 s1 t342-370: all 70 "attackers" were
        # the cities' Riflemen). Archers, Legion and Paratroopers (D/A <= 2/3) stay attackers.
        if self.defense >= self.attack or (self.kind.role is UnitRole.DEFEND
                                           and DEFENDING_SHARE * self.attack <= self.defense):
            return Role.DEFENDER
        return Role.ATTACKER

    @property
    def is_siege(self) -> bool:
        """A siege engine (Catapult, Cannon, Artillery): an attack three times its defence or more. It holds a city
        only for want of anyone else - unlike Archers or a Legion, which stand in a garrison well enough."""
        return self.role is Role.ATTACKER and self.attack >= 3 * self.defense

    @property
    def is_military(self) -> bool:
        return self.role in (Role.DEFENDER, Role.ATTACKER, Role.SHIP, Role.AIR)

    @property
    def defense_value(self) -> float:
        """Defensive worth per unit: defence scaled by staying power."""
        return self.defense * self.hit_points * self.firepower

    @property
    def attack_value(self) -> float:
        return self.attack * self.hit_points * self.firepower


@dataclass(frozen=True)
class Knowledge:
    """The rulebook reduced to the bot's needs; built once per game. Keyed by the rulebook's objects; the bot's own
    tables name a thing by its key (`UnitKey`, `ImprovementKey`, `AdvanceKey`), which `of` turns into the object."""
    units: Mapping[UnitType, UnitStats]
    improvement_cost: Mapping[ImprovementType, int]
    improvement_upkeep: Mapping[ImprovementType, int]
    wonders: frozenset[ImprovementType]
    prerequisites: Mapping[Advance, tuple[Advance, ...]]   # advance → the advances it requires
    expires_with: Mapping[ImprovementType, Advance] = field(default_factory=dict)   # wonder → what ends its effect
    rules: Rulebook | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_rulebook(cls, rules: Rulebook) -> "Knowledge":
        units = {u: UnitStats(u, u.domain, u.attack, u.defense, u.moves, max(1, u.hit_points), max(1, u.firepower),
                              u.cost, u.requires, u.hold, u.range, u.abilities)
                 for u in rules.unit_types if u.buildable and u.name}
        improvements = [i for i in rules.improvement_types if i.name and i.buildable]
        return cls(units, {i: i.cost for i in improvements}, {i: i.upkeep for i in improvements},
                   frozenset(i for i in improvements if i.is_wonder),
                   {a: a.requires for a in rules.advance_list if a.name},
                   {i: i.expires_with for i in improvements if i.is_wonder and i.expires_with}, rules)

    def unit(self, kind: "UnitType | UnitKey | None") -> UnitStats | None:
        if isinstance(kind, UnitKey):
            return next((s for u, s in self.units.items() if u.key is kind), None)
        return self.units.get(kind) if kind is not None else None

    def role(self, kind: UnitType) -> Role:
        stats = self.units.get(kind)
        if stats is not None:
            return stats.role
        return _ROLE_OF.get(kind.role, Role.DEFENDER) if kind.role is not None else Role.DEFENDER

    def stats_of(self, item: "Buildable") -> UnitStats | None:
        """A build's unit figures; None for an improvement or a wonder."""
        return self.units.get(item) if isinstance(item, UnitType) else None

    def cost_of(self, item: "Buildable", default: int = 0) -> int:
        """What a build costs in shields."""
        if isinstance(item, UnitType):
            stats = self.units.get(item)
            return stats.cost if stats is not None else item.cost
        return self.improvement_cost.get(item, default)

    def improvement(self, key: ImprovementKey) -> ImprovementType | None:
        """The improvement or wonder at the key's place, as this game's rules have it (None if it cannot be built)."""
        return next((i for i in self.improvement_cost if i.key is key), None)

    def advance(self, key: AdvanceKey) -> Advance | None:
        """The advance at the key's place."""
        return next((a for a in self.prerequisites if a.key is key), None)
