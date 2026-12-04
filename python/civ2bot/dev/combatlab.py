"""The combat lab's reckoning: fights fought in the dev instance against what the rules' model expects of them.

A fight is recorded as the lab saw it (`tools/combat_lab.py`, a debug instance: the defenders' hit points are read
raw, which a player in a city does not see) and weighed here against `civilopedia`'s model of a round - won by the
attacker with A / (A + D), the loser losing the winner's firepower - which `strike.simulate` and every odds the
Strategist plans on rest on.

The model's one free number is a round's chance, and a fight shows it directly: the blows the attacker landed (the
defender's hit points lost over the attacker's firepower) and the rounds it lost (its own hit points lost over the
defender's firepower). Over many fights of one kind, the rounds' chance is landed / (landed + lost), whatever the
fights' ends. Pure: no game, no printing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

from ..civilopedia import strengths
from ..rulebook import Ability, Domain
from ..world import Terrain


@dataclass(frozen=True)
class Stats:
    """A unit type's figures as the rules give them (`civilopedia.Combatant`), kept with the record so that it is
    weighed without a game."""
    name: str
    domain: Domain
    attack: int
    defense: int
    hit_points: int
    firepower: int
    moves: int
    abilities: frozenset[Ability] = frozenset()

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "domain": self.domain.value, "attack": self.attack, "defense": self.defense,
                "hit_points": self.hit_points, "firepower": self.firepower, "moves": self.moves,
                "abilities": sorted(a.value for a in self.abilities)}

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Stats":
        return Stats(d["name"], Domain(d["domain"]), d["attack"], d["defense"], d["hit_points"], d["firepower"],
                     d["moves"], frozenset(Ability(a) for a in d["abilities"]))


@dataclass(frozen=True)
class Side:
    """One side of a fight as the lab read it: the unit's kind, whether a veteran, its hit points lost before and
    after (the game's combat hit points: 10 for each of the Civilopedia's), None after where it died."""
    stats: Stats
    veteran: bool
    hp_lost_before: int
    hp_lost_after: int | None

    @property
    def hp_whole(self) -> int:
        return max(1, self.stats.hit_points) * 10

    def to_json(self) -> dict[str, Any]:
        return {"stats": self.stats.to_json(), "veteran": self.veteran, "hp_lost_before": self.hp_lost_before,
                "hp_lost_after": self.hp_lost_after}

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Side":
        return Side(Stats.from_json(d["stats"]), d["veteran"], d["hp_lost_before"], d["hp_lost_after"])


@dataclass(frozen=True)
class Fight:
    """One attack on a defended tile and the setting it was fought in. `defender` is the unit the game sent (the one
    whose hit points moved or that died); `candidates` how many stood there; `difficulty` the game's level (0
    Chieftain .. 5 Deity); `defender_human` whether a player's seat owned the defender; `fortified` whether the
    defender was dug in (its orders), in a city or not - the model counts every unit in a city as fortified."""
    scenario: str
    attacker: Side
    defender: Side
    won: bool
    terrain: Terrain
    river: bool
    walls: bool
    in_city: bool
    fortified: bool
    difficulty: int
    candidates: int = 1
    chosen_seen: bool = True             # the defender sent was told by its hit points; False: several stood, no
                                         # blow landed, and the strongest by the rules is recorded
    defender_human: bool = False
    attacker_moves_spent: int = 0

    def to_json(self) -> dict[str, Any]:
        return {"scenario": self.scenario, "attacker": self.attacker.to_json(), "defender": self.defender.to_json(),
                "won": self.won, "terrain": self.terrain.value, "river": self.river, "walls": self.walls,
                "in_city": self.in_city, "fortified": self.fortified, "difficulty": self.difficulty,
                "candidates": self.candidates, "chosen_seen": self.chosen_seen,
                "defender_human": self.defender_human, "attacker_moves_spent": self.attacker_moves_spent}

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Fight":
        return Fight(d["scenario"], Side.from_json(d["attacker"]), Side.from_json(d["defender"]), d["won"],
                     Terrain(d["terrain"]), d["river"], d["walls"], d["in_city"], d["fortified"], d["difficulty"],
                     d.get("candidates", 1), d.get("chosen_seen", True), d.get("defender_human", False),
                     d.get("attacker_moves_spent", 0))

    @property
    def rounds(self) -> tuple[int, int]:
        """The rounds the fight showed: (landed by the attacker, lost by it). A side that died lost all it had."""
        a, d = self.attacker, self.defender
        a_taken = a.hp_whole - a.hp_lost_before if a.hp_lost_after is None else a.hp_lost_after - a.hp_lost_before
        d_taken = d.hp_whole - d.hp_lost_before if d.hp_lost_after is None else d.hp_lost_after - d.hp_lost_before
        return (-(-max(0, d_taken) // max(1, a.stats.firepower)), -(-max(0, a_taken) // max(1, d.stats.firepower)))

    @property
    def planned_chance(self) -> float:
        """A round's chance as the model weighs this fight (`civilopedia.strengths`, as `strike` calls it)."""
        att, dfd = strengths(self.attacker.stats, self.defender.stats, self.terrain, river=self.river,
                             fortified=self.fortified, walls=self.walls, in_city=self.in_city,
                             attacker_veteran=self.attacker.veteran, defender_veteran=self.defender.veteran,
                             attacker_damage=self.attacker.hp_lost_before,
                             defender_damage=self.defender.hp_lost_before)
        return att.strength / (att.strength + dfd.strength) if att.strength > 0 else 0.0

    @property
    def key(self) -> tuple[object, ...]:
        """What the fight's kind is: those alike in everything the model weighs and everything the lab compares."""
        return (self.scenario, self.attacker.stats.name, self.attacker.veteran, self.defender.stats.name, self.defender.veteran,
                self.terrain, self.river, self.walls, self.in_city, self.fortified, self.difficulty,
                self.defender_human)


@dataclass(frozen=True)
class Rounds:
    """The rounds a set of fights showed: `landed` the attacker's, `lost` the defender's, over `fights` fights;
    `landed_in_losses` the attacker's blows in the fights it lost (the wear a beaten-off attack leaves)."""
    fights: int
    won: int
    landed: int
    lost: int
    landed_in_losses: int = 0

    @property
    def chance(self) -> float:
        """The rounds' chance the fights show: landed / (landed + lost)."""
        n = self.landed + self.lost
        return self.landed / n if n else math.nan

    def interval(self, z: float = 1.96) -> tuple[float, float]:
        """Wilson's interval of the rounds' chance (95 % at z 1.96): each round is a draw of the same chance, however
        the fights end."""
        n = self.landed + self.lost
        if n == 0:
            return math.nan, math.nan
        p = self.landed / n
        centre = (p + z * z / (2 * n)) / (1 + z * z / n)
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        return max(0.0, centre - half), min(1.0, centre + half)

    @property
    def wear_per_loss(self) -> float:
        """The blows the attacker landed in a fight it lost, on the mean."""
        losses = self.fights - self.won
        return self.landed_in_losses / losses if losses else math.nan


def tally(fights: Iterable[Fight]) -> Rounds:
    n = won = landed = lost = in_losses = 0
    for f in fights:
        x, y = f.rounds
        n, won, landed, lost = n + 1, won + f.won, landed + x, lost + y
        in_losses += 0 if f.won else x
    return Rounds(n, won, landed, lost, in_losses)


def shown_multiple(seen: float, planned: float) -> float:
    """The defence, as a multiple of the model's, that would make a round's chance `planned` come out at `seen`:
    D' / D = (1 - seen) / seen x planned / (1 - planned). inf where no blow landed."""
    if seen <= 0.0:
        return math.inf
    if planned <= 0.0 or seen >= 1.0 or planned >= 1.0:
        return math.nan
    return ((1.0 - seen) / seen) / ((1.0 - planned) / planned)


def wear_per_loss(p: float, rounds_to_lose: int) -> float:
    """The blows an attacker landing each round with chance `p` is expected to land in a fight it loses after
    `rounds_to_lose` lost rounds: rounds_to_lose x p / (1 - p) - the negative binomial's mean, close to the mean given
    the loss where the attacker seldom wins (what `strike.wear_after` sets on a defender that beat an attack off)."""
    return rounds_to_lose * p / (1.0 - p) if p < 1.0 else math.inf
