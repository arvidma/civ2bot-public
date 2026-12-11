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

import dataclasses
import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from ..civilopedia import shore_bombardment, strengths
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
    fortress: bool = False               # a fortress on the defender's tile (the model knows none: read as dug in)
    ended: bool = True                   # one side was gone when read; False: both stood after BATTLE_WAIT (left out)
    defences: tuple[str, ...] = ()       # the city's COASTAL_FORTRESS, SAM_MISSILE_BATTERY, SDI_DEFENSE
                                         # (without the DLL's city0fix none of them acts in the city in record 0 -
                                         # senior.sav's Kyoto -, so such fights tell nothing of them;
                                         # game-internals "Combat, measured")
    firepower: tuple[int, int] | None = None     # (attacker's, defender's) as seen, where the rules' do not hold
    killed: int | None = None            # units gone from the defended tile with the fight (a stack dies whole)
    attacker_vet_after: bool | None = None       # the attacker a veteran after the fight (None: it died)
    defender_vet_after: bool | None = None       # the defender sent a veteran after (None: it died)
    defender_owner: int | None = None    # the defender's people (0: the barbarians)
    pool: tuple[tuple[str, bool, int, bool], ...] = ()   # every unit on the tile before: kind, veteran, hit points
                                                         # lost, dug in - the choice the game made among them

    def to_json(self) -> dict[str, Any]:
        return {"scenario": self.scenario, "attacker": self.attacker.to_json(), "defender": self.defender.to_json(),
                "won": self.won, "terrain": self.terrain.value, "river": self.river, "walls": self.walls,
                "in_city": self.in_city, "fortified": self.fortified, "difficulty": self.difficulty,
                "candidates": self.candidates, "chosen_seen": self.chosen_seen,
                "defender_human": self.defender_human, "attacker_moves_spent": self.attacker_moves_spent,
                "fortress": self.fortress, "ended": self.ended, "defences": list(self.defences),
                "killed": self.killed, "attacker_vet_after": self.attacker_vet_after,
                "defender_vet_after": self.defender_vet_after, "defender_owner": self.defender_owner,
                "pool": [list(x) for x in self.pool]}

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Fight":
        return Fight(d["scenario"], Side.from_json(d["attacker"]), Side.from_json(d["defender"]), d["won"],
                     Terrain(d["terrain"]), d["river"], d["walls"], d["in_city"], d["fortified"], d["difficulty"],
                     d.get("candidates", 1), d.get("chosen_seen", True), d.get("defender_human", False),
                     d.get("attacker_moves_spent", 0), d.get("fortress", False), d.get("ended", True),
                     tuple(d.get("defences", ())), None, d.get("killed"), d.get("attacker_vet_after"),
                     d.get("defender_vet_after"), d.get("defender_owner"),
                     tuple((str(x[0]), bool(x[1]), int(x[2]), bool(x[3])) for x in d.get("pool", ())))

    @property
    def spent(self) -> bool:
        """The attacker is gone with its attack, won or lost (a missile)."""
        return Ability.DESTROYED_AFTER_ATTACK in self.attacker.stats.abilities

    @property
    def rounds(self) -> tuple[int, int]:
        """The rounds the fight showed: (landed by the attacker, lost by it). A side that died lost all it had."""
        a, d = self.attacker, self.defender
        a_taken = a.hp_whole - a.hp_lost_before if a.hp_lost_after is None else a.hp_lost_after - a.hp_lost_before
        d_taken = d.hp_whole - d.hp_lost_before if d.hp_lost_after is None else d.hp_lost_after - d.hp_lost_before
        afp, dfp = self.firepowers
        return (-(-max(0, d_taken) // afp), -(-max(0, a_taken) // dfp))

    @property
    def firepowers(self) -> tuple[int, int]:
        """The firepowers the blows were struck with: the rules' unless `seen_firepower` read others."""
        if self.firepower is not None:
            return self.firepower
        if shore_bombardment(self.attacker.stats, self.defender.stats):
            return 1, 1                      # a ship against a unit ashore (MISC.TXT; ship3's damages show it)
        return max(1, self.attacker.stats.firepower), max(1, self.defender.stats.firepower)

    def _strengths(self, *, city_fortifies: bool) -> tuple[float, float]:
        """The attack and the defence by the rules' multipliers; `city_fortifies`: a unit in a city counts as dug in
        whether it is or not (the model's reading)."""
        att, dfd = strengths(self.attacker.stats, self.defender.stats, self.terrain, river=self.river,
                             fortified=self.fortified or self.fortress, walls=self.walls,
                             coastal="COASTAL_FORTRESS" in self.defences, sam="SAM_MISSILE_BATTERY" in self.defences,
                             in_city=self.in_city and city_fortifies, attacker_veteran=self.attacker.veteran,
                             defender_veteran=self.defender.veteran, attacker_damage=self.attacker.hp_lost_before,
                             defender_damage=self.defender.hp_lost_before)
        return att.strength, dfd.strength

    @property
    def planned_chance(self) -> float:
        """A round's chance as the model weighs this fight (`civilopedia.strengths`, as `strike` calls it): A / (A + D),
        every unit in a city dug in."""
        a, d = self._strengths(city_fortifies=True)
        return a / (a + d) if a > 0 else 0.0

    @property
    def candidate_chance(self) -> float:
        """A round's chance by the candidate rule (`draw_chance`): each side draws below eight times its strength,
        the attacker's higher draw wins; a unit in a city dug in only where it is."""
        a, d = self._strengths(city_fortifies=False)
        return draw_chance(a, d)

    @property
    def key(self) -> tuple[object, ...]:
        """What the fight's kind is: those alike in everything the model weighs and everything the lab compares."""
        return (self.scenario, self.attacker.stats.name, self.attacker.veteran, self.defender.stats.name, self.defender.veteran,
                self.terrain, self.river, self.walls, self.in_city, self.fortified, self.fortress, self.difficulty,
                self.defender_human, self.attacker.hp_lost_before > 0, self.defences)


@dataclass(frozen=True)
class Rounds:
    """The rounds a set of fights showed: `landed` the attacker's, `lost` the defender's, over `fights` fights;
    `landed_in_losses` the attacker's blows in the fights it lost (the wear a beaten-off attack leaves)."""
    fights: int
    won: int
    landed: int
    lost: int
    landed_in_losses: int = 0
    landed_sq_in_losses: int = 0         # the sum of squares of the blows per lost fight (for the interval)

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

    def wear_interval(self, z: float = 1.96) -> tuple[float, float]:
        """The mean's normal interval (95 % at z 1.96) over the lost fights."""
        n = self.fights - self.won
        if n < 2:
            return math.nan, math.nan
        mean = self.landed_in_losses / n
        var = max(0.0, (self.landed_sq_in_losses - n * mean * mean) / (n - 1))
        half = z * math.sqrt(var / n)
        return max(0.0, mean - half), mean + half


def tally(fights: Iterable[Fight]) -> Rounds:
    n = won = landed = lost = in_losses = sq = 0
    for f in fights:
        if not f.ended:
            continue
        if f.won and f.spent:                # a missile's win: the rounds it lost are not seen (it is gone)
            n, won = n + 1, won + 1
            continue
        x, y = f.rounds
        n, won, landed, lost = n + 1, won + f.won, landed + x, lost + y
        in_losses += 0 if f.won else x
        sq += 0 if f.won else x * x
    return Rounds(n, won, landed, lost, in_losses, sq)


def seen_firepower(fights: Sequence[Fight]) -> list[Fight]:
    """`fights` (of one kind) with the firepowers their damage shows: a side's firepower is the greatest common divisor
    of the damage it dealt to a unit that lived, where that is below the rules' (a fight with special rules - a ship
    attacked by a helicopter's fighter, a submarine - strikes with firepower 1), or twice the rules' against a ship in
    port where three damages or more are all multiples of it. Kept as the rules' without such damage."""
    in_port = bool(fights) and all(f.defender.stats.domain is Domain.SEA and f.in_city for f in fights)

    def seen(dealt: Iterable[int], rules: int) -> int:
        g = n = 0
        for x in dealt:
            g, n = math.gcd(g, x), n + 1
        if in_port and n >= 3 and g % (2 * rules) == 0:     # doubled: MISC.TXT's "Pearl Harbor" (a ship in port
            return 2 * rules                               # attacked), read where three damages or more show it
        return min(rules, g) if g else rules
    a_rules = max(1, fights[0].attacker.stats.firepower) if fights else 1
    d_rules = max(1, fights[0].defender.stats.firepower) if fights else 1
    afp = seen((f.defender.hp_lost_after - f.defender.hp_lost_before for f in fights
                if f.defender.hp_lost_after is not None and f.defender.hp_lost_after > f.defender.hp_lost_before), a_rules)
    dfp = seen((f.attacker.hp_lost_after - f.attacker.hp_lost_before for f in fights
                if f.attacker.hp_lost_after is not None and f.attacker.hp_lost_after > f.attacker.hp_lost_before), d_rules)
    if (afp, dfp) == (a_rules, d_rules):
        return list(fights)
    return [dataclasses.replace(f, firepower=(afp, dfp)) for f in fights]


def shown_multiple(seen: float, planned: float) -> float:
    """The defence, as a multiple of the model's, that would make a round's chance `planned` come out at `seen`:
    D' / D = (1 - seen) / seen x planned / (1 - planned). inf where no blow landed."""
    if seen <= 0.0:
        return math.inf
    if planned <= 0.0 or seen >= 1.0 or planned >= 1.0:
        return math.nan
    return ((1.0 - seen) / seen) / ((1.0 - planned) / planned)


def loss_wear(p: float, rounds_to_lose: int, rounds_to_win: int) -> float:
    """The blows an attacker landing each round with chance `p` lands on the mean in a fight it loses: it loses its
    `rounds_to_lose`-th round before landing `rounds_to_win` blows - k blows first with chance
    C(rounds_to_lose - 1 + k, k) p^k (1 - p)^rounds_to_lose, k below rounds_to_win."""
    q = 1.0 - p
    weight = total = 0.0
    term = q ** rounds_to_lose
    for k in range(max(0, rounds_to_win)):
        weight += term
        total += k * term
        term *= p * (rounds_to_lose + k) / (k + 1)
    return total / weight if weight > 0 else math.nan


def expected_loss_wear(fights: Iterable[Fight], chance: Callable[[Fight], float]) -> float:
    """The blows the lost ones among `fights` are expected to have landed, each from its own start, by a rule's round
    `chance`: what their measured wear is compared with."""
    lost = [f for f in fights if not f.won]
    if not lost:
        return math.nan
    total = 0.0
    for f in lost:
        a, d = f.attacker, f.defender
        afp, dfp = f.firepowers
        to_lose = -(-(a.hp_whole - a.hp_lost_before) // dfp)
        to_win = -(-(d.hp_whole - d.hp_lost_before) // afp)
        total += loss_wear(chance(f), to_lose, to_win)
    return total / len(lost)


def wear_per_loss(p: float, rounds_to_lose: int) -> float:
    """The blows an attacker landing each round with chance `p` is expected to land in a fight it loses after
    `rounds_to_lose` lost rounds: rounds_to_lose x p / (1 - p) - the negative binomial's mean, close to the mean given
    the loss where the attacker seldom wins (what `strike.wear_after` sets on a defender that beat an attack off)."""
    return rounds_to_lose * p / (1.0 - p) if p < 1.0 else math.inf


SCALE = 8                                # the strengths drawn are eight times the rules' figures (the candidate rule)


def draw_chance(attack: float, defence: float, scale: int = SCALE, ties_to_attacker: bool = False) -> float:
    """The candidate rule's round: the attacker draws x below a = scale x attack, the defender y below
    d = scale x defence, both uniform whole numbers; the attacker wins the round where x > y (x >= y with
    `ties_to_attacker`). About attack / (2 defence) where the attack is the weaker, 1 - defence / (2 attack) where
    it is the stronger - against A / (A + D), the same at even odds and apart at long ones."""
    a, d = max(0, round(attack * scale)), max(0, round(defence * scale))
    if a == 0:
        return 0.0
    if d == 0:
        return 1.0
    shift = 1 if ties_to_attacker else 0
    return sum(min(x + shift, d) for x in range(a)) / (a * d)


# --- the lab's saves: the game's state edited in the file (test setup, never play) ---------------------------------
DIFFICULTY_AT = 0x2C                     # TGame +0x20; the save holds TGame from 0x0C (its turn, +0x10, at 0x1C)
TILE_SIZE = 6
UNIT_SIZE = 0x20
CITY_SIZE = 0x58
RIVER = 0x80
TERRAIN_BITS = 0x0F
VETERAN = 0x2000
CITY_IMPROVEMENTS = 0x34
CITY_SIZE_AT = 0x09


@dataclass(frozen=True)
class SaveLayout:
    """Where the save holds the game's arrays (found by matching them against the game's memory): the map's tiles,
    the units' records, the cities'; `map_width` the map's width in the game's coordinates."""
    map_at: int
    map_width: int
    units_at: int
    units: int
    cities_at: int


def tile_offset(layout: SaveLayout, x: int, y: int) -> int:
    return layout.map_at + (y * (layout.map_width // 2) + x // 2) * TILE_SIZE


def set_terrain(save: bytearray, layout: SaveLayout, x: int, y: int, terrain: int | None = None,
                river: bool | None = None) -> None:
    at = tile_offset(layout, x, y)
    b = save[at]
    if terrain is not None:
        b = (b & ~TERRAIN_BITS & 0xFF) | terrain
    if river is not None:
        b = (b | RIVER) if river else (b & ~RIVER & 0xFF)
    save[at] = b


def unit_offset(save: bytes | bytearray, layout: SaveLayout, unit_id: int) -> int:
    for i in range(layout.units):
        at = layout.units_at + i * UNIT_SIZE
        if int.from_bytes(save[at + 0x1A:at + 0x1E], "little", signed=True) == unit_id:
            return at
    raise KeyError(f"no unit #{unit_id} in the save")


def set_unit(save: bytearray, layout: SaveLayout, unit_id: int, veteran: bool | None = None,
             hp_lost: int | None = None, orders: int | None = None) -> None:
    at = unit_offset(save, layout, unit_id)
    if veteran is not None:
        attrs = int.from_bytes(save[at + 4:at + 6], "little")
        attrs = (attrs | VETERAN) if veteran else (attrs & ~VETERAN & 0xFFFF)
        save[at + 4:at + 6] = attrs.to_bytes(2, "little")
    if hp_lost is not None:
        save[at + 0x0A] = hp_lost
    if orders is not None:
        save[at + 0x0F] = orders & 0xFF


def set_improvement(save: bytearray, layout: SaveLayout, city_index: int, improvement: int, built: bool) -> None:
    at = layout.cities_at + city_index * CITY_SIZE + CITY_IMPROVEMENTS + improvement // 8
    bit = 1 << (improvement % 8)
    save[at] = (save[at] | bit) if built else (save[at] & ~bit & 0xFF)


def set_city_size(save: bytearray, layout: SaveLayout, city_index: int, size: int) -> None:
    save[layout.cities_at + city_index * CITY_SIZE + CITY_SIZE_AT] = size


def set_difficulty(save: bytearray, level: int) -> None:
    save[DIFFICULTY_AT] = level
