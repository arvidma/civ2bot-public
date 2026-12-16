"""The assault on a city, fought out before it is fought.

A city falls when every unit in it is dead and one of ours walks in. Whether that happens this turn turns on the
order of the attacks as much as on their number: the game sends the city's best defender against each attacker, the
winner keeps the hit points it lost, and a defender worn down by an Artillery falls to a Musketeers that would have
died against it whole. Counting attackers against defenders - what `campaign.odds` once did - says nothing of this;
the force came in trickles and died in trickles (the b237 replays).

So the assault is simulated. A `Garrison` is what we expect inside: the defenders, each with its chance of being a
veteran, and the chance of the walls, the coastal fortress, the SAM battery and the SDI. Each `Attacker` meets the
defender the game would choose against it (`_defender_for`), fought round by round as the game fights
(`civilopedia.fight_out`: each round won with the model's round chance, the loser losing the winner's firepower).
The battle is the one rule's (`civilopedia.strengths`): aircraft ignore the walls but meet the SAM battery; ships
the coastal fortress, at a firepower of one on both sides; Pikemen hold against horse; a missile is spent either
way; a nuclear weapon kills every defender unless an SDI stands. The simulation is run many times on a fixed seed: the
same plan gets the same answer, turn after turn (noise in a value is a decision made at random).

`order` picks the sequence: the effect with the most value at the margin next - expected defenders killed and the
city's chance, against the expected loss - the softeners first because what they wear down stays worn, the strongest
next, and last whoever can walk in. Pure.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field, replace
from typing import Sequence

from civ2bot.civilopedia import Fighter, Side, attack_odds, fight_out, strengths
from civ2bot.rulebook import Ability, Domain
from civ2bot.world import Terrain
from .knowledge import UnitStats

RUNS = 300                           # simulated assaults per estimate
SEED = 2370                          # ... on a fixed seed: the same plan, the same answer
PROMOTED = 271 / 578                 # the chance a unit that wins a fight becomes a veteran (game-internals: 271 of 578
                                     # winning land units without Sun Tzu's War Academy) - a defender that beats an
                                     # attack off too, in the middle of the turn: the next attacker meets it x1.5
NUCLEAR_ATTACK = 99                  # the attack of a nuclear weapon in the rules (Nuclear Msl.)
LOSS_WORTH = 1.0                     # what a shield of ours lost in an assault is worth against a shield of theirs
TAKE_WORTH = 1.0                     # the city's share of its own worth in the marginal value of an attack


@dataclass(frozen=True)
class Defender:
    """A unit we expect in the city: its type, the chance it is a veteran, the damage it carries; `fortified` whether
    the map shows it dug in (a stack in the open, seen), None where nobody can tell (taken by its kind)."""
    stats: UnitStats
    veteran: float = 0.0
    damage: int = 0
    fortified: bool | None = None
    shown: float = 1.0               # its defence as a lost fight showed it, a multiple of the rules' (`shown_defence`)


@dataclass(frozen=True)
class Garrison:
    """What we expect inside a city. `defenders` the units, best first; `more`: the chance of one more of the last
    kind than listed (the estimate's doubt) - below 0, the chance the last listed is not there (a count that expects
    less than one left: `Count.left`); `walls`, `coastal`, `sam`, `sdi`: the chances of each defence."""
    defenders: tuple[Defender, ...]
    more: float = 0.0
    walls: float = 0.0
    coastal: float = 0.0
    sam: float = 0.0
    sdi: float = 0.0
    terrain: Terrain | None = None
    river: bool = False
    source: str = "prior"            # what the estimate rests on: prior, seen, investigated, fought
    stack: bool = False              # a stack in the open, not a city: all die with the defender that loses, and
                                     # nobody need walk in
    fortress: bool = False           # a stack on a fortress (`civilopedia.strengths`' `fortress`)
    barbarian: bool = False          # the defenders are the barbarians' (`civilopedia.strengths`' defender side)

    @property
    def expected(self) -> float:
        return len(self.defenders) + self.more

    def __str__(self) -> str:
        kinds = ", ".join(sorted({d.stats.name for d in self.defenders})) or "nobody"
        return f"{self.expected:.1f} defenders ({kinds}; walls {self.walls:.0%}, {self.source})"


@dataclass(frozen=True)
class Attacker:
    """One of ours that can strike the city this turn: `uid` 0 for one not yet there (a plan of what to build)."""
    uid: int
    stats: UnitStats
    veteran: bool = False
    damage: int = 0
    afloat: bool = False             # a Marines attacking from its ship: it cannot walk in from there
    moves: float = 1.0               # the moves it has left (1 or more: whole); a ground unit with less than a whole
                                     # move attacks tired, at that fraction of its attack (`tired`)

    @property
    def is_nuclear(self) -> bool:
        return self.stats.attack >= NUCLEAR_ATTACK

    @property
    def spent(self) -> bool:
        """Gone with its strike, won or lost: a missile."""
        return Ability.DESTROYED_AFTER_ATTACK in self.stats.abilities

    @property
    def can_take(self) -> bool:
        """Can walk into an empty city: a unit on the ground that fights (aircraft and ships cannot, nor a missile)."""
        return self.stats.domain is Domain.GROUND and self.stats.attack > 0 and not self.spent and not self.afloat


@dataclass(frozen=True)
class Outcome:
    """What a sequence of attacks is expected to bring: `taken` the chance the city stands empty after it, with a
    unit of ours left to walk in (a city of one razed as it is taken counts taken: it falls out of its owner's hands
    all the same); `killed` the defenders expected killed in its fights; `lost` the shields of ours expected lost;
    `left` the defenders expected still standing; `fought` and `won`, one each attacker in the sequence's order, the
    chance it strikes at all (defenders are still left when its turn comes) and the chance it strikes and wins."""
    taken: float
    killed: float
    lost: float
    left: float
    fought: tuple[float, ...] = field(default=(), compare=False)
    won: tuple[float, ...] = field(default=(), compare=False)

    def __str__(self) -> str:
        return f"taken {self.taken:.0%}, {self.killed:.1f} killed, {self.left:.1f} left, " \
               f"{self.lost:.0f} shields lost"


@dataclass
class _Unit:
    stats: UnitStats
    veteran: bool
    hp: int                          # remaining combat hit points (10 per Civilopedia hit point)
    fortified: bool | None = None
    shown: float = 1.0               # `Defender.shown`
    listed: int = 0                  # which of the garrison's defenders it is; the one more of the last kind: one past


def _dug_in(d: _Unit, g: Garrison) -> bool:
    """Whether the defender is taken to be dug in: in a city always (the units inside are not shown, and the
    computer digs its guards in - Madrid's veteran Phalanx was); in the open one the map shows dug in (Civ2 gives
    the bonus once the entrenchment shows), and where that is not known a defensive unit is taken to be, an attacking
    one not (counterstrikes in the open won 33 of 33 at odds 0.3-0.6 when every Mech. Inf. there was taken as dug
    in)."""
    return not g.stack or (d.fortified if d.fortified is not None else d.stats.attack <= d.stats.defense)


def _strengths(a: Attacker, d: _Unit, g: Garrison, walls: bool, coastal: bool, sam: bool,
               sdi: bool = False) -> tuple[Fighter, Fighter]:
    """The battle of `a` with `d` as the game weighs it (`civilopedia.strengths`: the city's defences against what
    they stop, the defender's abilities, a ship's firepower against the shore). A garrison of ours (`source`
    "ours") is struck by the enemy's attackers, any other by ours."""
    ours = g.source == "ours"
    att, dfd = strengths(a.stats, d.stats, g.terrain, river=g.river, fortified=_dug_in(d, g), walls=walls,
                         coastal=coastal, sam=sam, in_city=not g.stack and not g.fortress,
                         attacker_veteran=a.veteran, defender_veteran=d.veteran, attacker_damage=a.damage,
                         defender_damage=max(1, d.stats.hit_points) * 10 - max(1, d.hp), sdi=sdi,
                         fortress=g.fortress, attacker_side=None if ours else Side.OURS,
                         defender_side=Side.OURS if ours else Side.BARBARIAN if g.barbarian else Side.RIVAL)
    return replace(att, strength=att.strength * tired(a)), replace(dfd, strength=dfd.strength * d.shown)


def weaker(g: Garrison, a: Attacker) -> bool | None:
    """Whether `a` meets the defender the game sends against it (`_defender_for`, at the garrison's likeliest state:
    walls and the rest where their chance is half or more, a veteran likewise) at a strength below the defence - a
    round under even, where the manual's A / (A + D) overstates the attacker's chance and the measured model reads
    it lower (the calibration lines split by it). None: no defender listed, or a nuclear attack."""
    if not g.defenders or a.is_nuclear:
        return None
    walls, coastal, sam, sdi = g.walls >= 0.5, g.coastal >= 0.5, g.sam >= 0.5, g.sdi >= 0.5
    inside = [_Unit(d.stats, d.veteran >= 0.5, max(1, d.stats.hit_points * 10 - d.damage), d.fortified, d.shown, j)
              for j, d in enumerate(g.defenders)]
    att, dfd = _strengths(a, inside[_defender_for(a, inside, g, walls, coastal, sam, sdi)], g, walls, coastal, sam, sdi)
    return att.strength < dfd.strength


def tired(a: Attacker) -> float:
    """The share of its attack a unit strikes with: a ground unit with less than a whole move left attacks at that
    fraction (Civ2's tired attack - 2/3 of a move after a road's step, 2/3 of the attack); ships and aircraft never
    attack tired. The plan of a strike counts every attacker whole: one that walked up along a road the same turn
    met the defender at a third or two of its strength, read as a fresh one."""
    if a.stats.domain is not Domain.GROUND:
        return 1.0
    return max(0.0, min(1.0, a.moves))


def _defender_for(a: Attacker, inside: list[_Unit], g: Garrison, walls: bool, coastal: bool, sam: bool,
                  sdi: bool = False) -> int:
    """The game's choice: the defender of the greatest `sent_rank` against this attacker, the first of equals."""
    ranks = [sent_rank(_strengths(a, d, g, walls, coastal, sam, sdi)[1], d) for d in inside]
    return ranks.index(max(ranks)) if ranks else 0


def sent_rank(dfd: Fighter, d: _Unit) -> float:
    """How the game ranks a defender to send: its defence in the battle (`_strengths`: the terrain, a veteran's,
    the dug in's, the city's defences, the Pikemen's against horse) times its share of health left - not its hit
    points whole, nor its firepower, as the odds (`civilopedia.best_defender`) would weigh them. The second machine's
    L100 (104 fights against rebuilt AI stacks): the defenders the game sent matched the odds' choice in 100; the four
    others were equals on defence where the odds sent the one with more hit points - a Caravan went before Settlers,
    a veteran Legion dug in before Musketeers dug in (4.5 each). The share of health left: game-internals' "The
    defender sent"."""
    return dfd.strength * d.hp / (max(1, d.stats.hit_points) * 10)


def simulate(g: Garrison, attacks: Sequence[Attacker], runs: int = RUNS, seed: int = SEED) -> Outcome:
    """The sequence fought out `runs` times. Each attacker strikes once, in order, while defenders are left; the
    city is taken where none is left and a ground unit can walk in: one that has not struck yet, or one that won
    with a move to spare (an attack spends the move a one-move unit would walk in with)."""
    if not attacks:
        return Outcome(0.0, 0.0, 0.0, g.expected)
    rng = random.Random(seed)
    taken = killed = lost = left = 0.0
    fought = [0] * len(attacks)
    won_by = [0] * len(attacks)
    # A battle is weighed once: the same attacker meets the same defender in the same state run after run (a plan's
    # force is copies of one unit), and what the game weighs turns on nothing else. Keyed by the attacker (equal
    # ones share), which of the garrison's defenders it meets, whether that one is a veteran, its hit points left
    # and the city's defences in this run.
    alike: dict[Attacker, int] = {}
    kind = [alike.setdefault(a, len(alike)) for a in attacks]
    weighed: dict[tuple[int, int, bool, int, bool, bool, bool, bool], tuple[Fighter, Fighter, float]] = {}
    for _ in range(runs):
        walls = rng.random() < g.walls
        coastal = rng.random() < g.coastal
        sam = rng.random() < g.sam
        sdi = rng.random() < g.sdi
        inside = [_Unit(d.stats, rng.random() < d.veteran, max(1, d.stats.hit_points * 10 - d.damage), d.fortified,
                        d.shown, j) for j, d in enumerate(g.defenders)]
        if g.defenders and rng.random() < g.more:
            last = g.defenders[-1]
            inside.append(_Unit(last.stats, rng.random() < last.veteran, last.stats.hit_points * 10, shown=last.shown,
                                listed=len(g.defenders)))
        elif g.more < 0.0 and inside and rng.random() < -g.more:
            inside.pop()                                 # the last listed, the most worn, is not there
        dead_here = 0
        lost_here = 0.0
        empty_at: int | None = 0 if not inside else None
        survivors: set[int] = set()
        for i, a in enumerate(attacks):
            if not inside:
                break
            fought[i] += 1
            if a.is_nuclear:
                lost_here += a.stats.cost
                if not sdi:
                    dead_here += len(inside)
                    inside = []
            else:
                # the game's choice (`_defender_for`): the greatest `sent_rank` against this attacker, the first
                # of equals
                k, rank = 0, -1.0
                for j in range(len(inside)):
                    d = inside[j]
                    key = (kind[i], d.listed, d.veteran, d.hp, walls, coastal, sam, sdi)
                    battle = weighed.get(key)
                    if battle is None:
                        att, dfd = _strengths(a, d, g, walls, coastal, sam, sdi)
                        battle = weighed[key] = (att, dfd, attack_odds(att, dfd))
                    if (r := sent_rank(battle[1], d)) > rank:
                        k, rank, chosen = j, r, battle
                att, dfd, _ = chosen
                won, _, d_hp = fight_out(rng, att, dfd)
                if won:
                    won_by[i] += 1
                if won and g.stack:
                    dead_here += len(inside)       # in the open the whole stack dies with its defender
                    inside = []
                    if not a.spent:
                        survivors.add(i)
                elif won:
                    inside.pop(k)
                    dead_here += 1
                    if a.spent:
                        lost_here += a.stats.cost
                    else:
                        survivors.add(i)
                else:
                    inside[k].hp = d_hp
                    if not inside[k].veteran and rng.random() < PROMOTED:
                        # the second machine's L76: a line of Cannon against a Mech. Inf. dug in on hills lost 6.75
                        # a stack where the line read without promotions lost ~3.8 - each attack beaten off may
                        # leave a veteran for the next
                        inside[k].veteran = True
                    lost_here += a.stats.cost
            if not inside:
                empty_at = i + 1
        if empty_at is not None and g.stack:
            taken += 1
        elif empty_at is not None:
            # someone walks in: a ground unit that has not struck yet, or one that won with a move to spare
            if any(a.can_take for a in attacks[empty_at:]) \
                    or any(attacks[i].can_take and attacks[i].stats.moves > 1 for i in survivors):
                taken += 1
        killed += dead_here
        lost += lost_here
        left += len(inside)
    return Outcome(taken / runs, killed / runs, lost / runs, left / runs,
                   tuple(f / runs for f in fought), tuple(w / runs for w in won_by))


def worn(g: Garrison, wear: Sequence[float]) -> Garrison:
    """The garrison with the damage our attacks this turn have left on its defenders (`wear`, one a defender, as
    `wear_after` keeps it - to the nearest hit point): a defender that beat off an attack is not whole for the next."""
    if not wear or not g.defenders:
        return g
    hurt = tuple(replace(d, damage=max(d.damage, min(d.stats.hit_points * 10 - 1, round(wear[i]))))
                 if i < len(wear) else d for i, d in enumerate(g.defenders))
    return replace(g, defenders=hurt)


def wear_after(g: Garrison, a: Attacker, won: bool, runs: int = RUNS, seed: int = SEED) -> tuple[float, ...]:
    """The defenders' damage after `a`'s attack on `g` came out as seen: where it won, the defender the game chose
    for it is gone; where it lost, that defender carries the damage expected of a win over `a` (the mean over the
    simulated battles it won), to the nearest hit point. The game's choice is the defender most likely to win
    (`_defender_for`), on the likelier side of each defence's chance."""
    wear: list[float] = [d.damage for d in g.defenders]
    if not g.defenders or a.is_nuclear or g.stack:
        return tuple(wear)
    walls, coastal, sam, sdi = g.walls >= 0.5, g.coastal >= 0.5, g.sam >= 0.5, g.sdi >= 0.5
    inside = [_Unit(d.stats, d.veteran >= 0.5, max(1, d.stats.hit_points * 10 - d.damage), shown=d.shown)
              for d in g.defenders]
    k = _defender_for(a, inside, g, walls, coastal, sam, sdi)
    if won:
        wear.pop(k)
        return tuple(wear)
    att, dfd = _strengths(a, inside[k], g, walls, coastal, sam, sdi)
    rng = random.Random(seed)
    left = [d_hp for won_, _, d_hp in (fight_out(rng, att, dfd) for _ in range(runs)) if not won_]
    if left:
        wear[k] = inside[k].stats.hit_points * 10 - round(sum(left) / len(left))
    return tuple(wear)


@dataclass(frozen=True)
class Count:
    """What the turn's fights at a city tell of how many defenders it held at the first of them. A player sees only
    whether each attack won or lost (the defenders inside are not shown, nor their wounds): an attack lost where the
    estimate expected the defender to be worn down by those before it says the city sent a fresh one - it held more.
    For each count `n` it might have held (`start` + n defenders of its kind, whole), the fights are replayed as the
    estimate replays them (`wear_after`: a lost attack wears the defender the game chose, a won one kills it) with
    the likelihood of what was seen; the count is weighed by that likelihood against the spread of most doubt about
    the estimate's own expectation (`_prior`: the estimate is a mean, not a bound).

    b1224 s1 Cremona (t512-523): 2.4-2.6 Alpine Troops behind walls on hills estimated, 27 strikes lost and 0 won at
    summed odds 5.3 - within a turn the odds climbed 0.04 → 0.53 as the wear landed on the two defenders assumed,
    while every attack met a fresh one; the kills expected of the attacks beaten off (the sum of their odds) taught
    the count too little, since each was read against the worn few. Pure."""
    garrison: Garrison                            # the estimate the turn's first fight was planned on
    fights: tuple[tuple[Attacker, bool], ...] = ()   # each attack and whether it won, in order
    states: tuple[tuple[int, float, tuple[float, ...]], ...] = ()   # each count: (n, the likelihood of the fights
                                                                    # seen, the damage of the defenders it has left)
    runs: int = RUNS
    seed: int = SEED
    doubt: float = 0.0                            # the least chance of one defender more than one that `_prior` keeps
                                                  # (the caller's garrison.FOUGHT_DOUBT)

    @staticmethod
    def of(g: Garrison, runs: int = RUNS, seed: int = SEED, doubt: float = 0.0) -> "Count":
        """Before any fight: every count up to one past the estimate."""
        c = Count(g, runs=runs, seed=seed, doubt=doubt)
        return replace(c, states=tuple(c._replay(n) for n in range(c._top() + 1)))

    def _top(self) -> int:
        """The largest count weighed: one more than the estimate for every fight seen and one besides - a lost attack
        says at most one fresh defender more."""
        return math.ceil(self.garrison.expected) + len(self.fights) + 1

    def _prior(self, n: int) -> float:
        """P(count = n) with nothing known but the estimate's expectation `m` and that a city holds one at least: the
        spread of most doubt such a count has (one plus a geometric count, ratio (m - 1) / m); the largest count
        weighed stands for itself and every count above it. The mean is taken at `1 + doubt` at the least: an
        estimate of exactly one with no doubt on it spreads nothing above one, and no run of losses could then teach
        the count a second defender. k009a Kaupang t147-148 (size 3, one Phalanx estimated, a veteran Pikemen and a
        veteran Legion in the save): six Horsemen lost one after another while the odds climbed 0.37 → 0.96 on the
        wear assumed, the count held at 1.0 (absorbed 0.0). The reprise saves' cities of prior one hold two or more in
        9 % (258 of 2,789)."""
        if n < 1:
            return 0.0
        m = max(1.0 + self.doubt, self.garrison.expected)
        q = (m - 1.0) / m
        return q ** (n - 1) if n >= len(self.states) - 1 else (1.0 - q) * q ** (n - 1)

    def _fight(self, n: int, weight: float, wear: tuple[float, ...], a: Attacker,
               won: bool) -> tuple[int, float, tuple[float, ...]]:
        """One more fight on the count `n`, its defenders left worn by `wear`."""
        if weight <= 0.0 or not wear or a.is_nuclear or not self.garrison.defenders:
            return n, (0.0 if not wear else weight), wear
        kind = replace(self.garrison.defenders[0], damage=0)
        now = worn(replace(self.garrison, defenders=(kind,) * len(wear), more=0.0), wear)
        p = simulate(now, [a], self.runs, self.seed).killed
        weight *= p if won else 1.0 - p
        return n, weight, (wear_after(now, a, won, self.runs, self.seed) if weight > 0.0 else wear)

    def _replay(self, n: int) -> tuple[int, float, tuple[float, ...]]:
        state: tuple[int, float, tuple[float, ...]] = (n, 1.0, (0,) * n)
        for a, won in self.fights:
            state = self._fight(*state, a, won)
        return state

    def after(self, a: Attacker, won: bool) -> "Count":
        """The count with one more fight seen."""
        moved = tuple(self._fight(n, w, wear, a, won) for n, w, wear in self.states)
        c = replace(self, fights=self.fights + ((a, won),), states=moved)
        return replace(c, states=c.states + tuple(c._replay(n) for n in range(len(c.states), c._top() + 1)))

    @property
    def wins(self) -> int:
        return sum(1 for _, won in self.fights if won)

    def _posterior(self) -> list[tuple[int, float, tuple[float, ...], float]]:
        """Each count weighed by its prior and the fights' likelihood: (n, weight, the left defenders' damage, the
        whole defenders expected beyond n - for the top, which stands for every count above it, the estimate's mean
        less the one every city holds: a count spread as `_prior` has as many more expected past any point)."""
        top = len(self.states) - 1
        weighed = [(n, self._prior(n) * lik, wear) for n, lik, wear in self.states]
        total = sum(w for _, w, _ in weighed)
        if total <= 0.0 or not self.garrison.defenders:
            return []
        return [(n, w / total, wear, max(0.0, self.garrison.expected - 1.0) if n == top else 0.0)
                for n, w, wear in weighed if w > 0.0]

    @property
    def at_start(self) -> float:
        """The defenders the city is expected to have held at the turn's first fight, the fights seen."""
        post = self._posterior()
        return sum((n + extra) * w for n, w, _, extra in post) if post else self.garrison.expected

    def left(self) -> Garrison:
        """The garrison expected now: the defenders expected left, the freshest first, each carrying the damage
        its place holds on the counts' weight (the next attack meets the freshest: whole where the city held many,
        worn where it held few)."""
        g = self.garrison
        post = self._posterior()
        if not post:
            return g
        mean = sum((len(wear) + extra) * w for _, w, wear, extra in post)
        # less than one expected is one listed that may not be there: listing none would read an empty city - the
        # strike's odds 1.00 and its walk-in unit sent first against the one left (b1225 s1 Venice t496, b1219 s1
        # Izibia t335: lost at "odds 1.00", 0.5-0.9 expected)
        whole = max(0, int(mean)) if mean >= 1.0 or mean <= 0.0 else 1
        ranked = [(w, [0] * int(extra + 0.5) + sorted(wear)) for _, w, wear, extra in post]
        damage = []
        for i in range(whole):
            holding = [(w, wr[i]) for w, wr in ranked if len(wr) > i]
            weight = sum(w for w, _ in holding)
            damage.append(round(sum(w * d for w, d in holding) / weight) if weight > 0 else 0)
        kind = replace(g.defenders[0], damage=0)
        return worn(replace(g, defenders=(kind,) * whole, more=mean - whole), damage)


def win_wear(g: Garrison, a: Attacker, runs: int = RUNS, seed: int = SEED) -> float:
    """The share of `a`'s whole hit points it is expected to have lost where its attack on `g` wins (against the
    defender the game chooses, each defence on its likelier side): what a guard that struck out of its city and won
    brings back of itself. 0 where it never wins, or for a nuclear attack."""
    if not g.defenders or a.is_nuclear:
        return 0.0
    walls, coastal, sam, sdi = g.walls >= 0.5, g.coastal >= 0.5, g.sam >= 0.5, g.sdi >= 0.5
    inside = [_Unit(d.stats, d.veteran >= 0.5, max(1, d.stats.hit_points * 10 - d.damage), d.fortified, d.shown)
              for d in g.defenders]
    att, dfd = _strengths(a, inside[_defender_for(a, inside, g, walls, coastal, sam, sdi)], g, walls, coastal, sam,
                          sdi)
    rng = random.Random(seed)
    left = [a_hp for won, a_hp, _ in (fight_out(rng, att, dfd) for _ in range(runs)) if won]
    whole = max(1, a.stats.hit_points * 10)
    return (whole - sum(left) / len(left)) / whole if left else 0.0


def shown_defence(g: Garrison, a: Attacker, wear: int) -> float:
    """What a fight `a` lost to `g` showed of the defence, as a multiple of what the plan took (`Defender.shown`
    included): the defender the game sent (`_defender_for`, each defence on its likelier side) took `wear` hit points
    (its health bar before and after), so `a` landed that many blows over its firepower while losing every round its
    own hit points allowed. The rounds' chance seen - blows landed / rounds fought, the estimate a fight fought to
    the attacker's last hit point gives - against the plan's round chance (A / (A + D)): the defence that makes them
    agree, over the plan's. 1 where the fight showed no more than the plan (a loss at its own rate), inf where no
    blow landed.
    (b1221 t515-519: Artillery and Mech. Inf. planned at 0.72-0.99 landed 1-4 blows a fight against a seat of ours -
    a round's chance near 0.1 against the 0.35-0.55 planned - and five struck one after another on the same plan.)"""
    if not g.defenders or a.is_nuclear:
        return 1.0
    walls, coastal, sam, sdi = g.walls >= 0.5, g.coastal >= 0.5, g.sam >= 0.5, g.sdi >= 0.5
    inside = [_Unit(d.stats, d.veteran >= 0.5, max(1, d.stats.hit_points * 10 - d.damage), d.fortified, d.shown)
              for d in g.defenders]
    att, dfd = _strengths(a, inside[_defender_for(a, inside, g, walls, coastal, sam, sdi)], g, walls, coastal, sam,
                          sdi)
    if att.strength <= 0 or dfd.strength <= 0:
        return 1.0
    landed = -(-max(0, wear) // max(1, att.firepower))
    lost = -(-att.hit_points // max(1, dfd.firepower))
    if landed <= 0:
        return math.inf
    seen = landed / (landed + lost)
    planned = att.strength / (att.strength + dfd.strength)
    if seen >= planned:
        return 1.0
    return ((1.0 - seen) / seen) / ((1.0 - planned) / planned)


def chance(g: Garrison, attackers: Sequence[Attacker], runs: int = RUNS) -> float:
    """The chance that these attackers, in the best order `order` finds, take the city this turn."""
    return simulate(g, order(g, attackers), runs).taken


def order(g: Garrison, attackers: Sequence[Attacker], worth: float = 0.0) -> tuple[Attacker, ...]:
    """The sequence to strike in. Greedy on the margin, each step against the defender expected next: the attack
    that kills most per shield risked goes first - an aircraft or a missile before any ground unit, since what they
    wear down stays worn and they cannot walk in anyway; a ground unit that can walk in is kept for last. With
    `worth` (the city's) an attack whose expected loss outweighs what it adds is left out: the sequence stops where
    going on costs more than it brings."""
    if not attackers:
        return ()
    takers = sorted((a for a in attackers if a.can_take), key=lambda a: (a.stats.attack, -a.damage))
    keeper = takers[0] if takers else None
    # the keeper set aside once: one object listed k times (`[Attacker(0, st)] * k`, the k built of a kind) is k
    # attackers, not the keeper alone (dropped by identity, every copy went: the strike "with k more" was one more)
    rest = list(attackers)
    if keeper is not None:
        del rest[next(i for i, a in enumerate(rest) if a is keeper)]
    best_inside = g.defenders[0] if g.defenders else None

    def margin(a: Attacker) -> float:
        if best_inside is None:
            return 1.0
        if a.is_nuclear:
            return 0.0 if worth <= 0 else (1.0 - g.sdi) * g.expected * 1e3
        d = _Unit(best_inside.stats, best_inside.veteran >= 0.5, best_inside.stats.hit_points * 10, shown=best_inside.shown)
        att, dfd = _strengths(a, d, g, g.walls >= 0.5, g.coastal >= 0.5, g.sam >= 0.5)
        p = attack_odds(att, dfd)
        risk = (1.0 if a.spent else 1.0 - p) * a.stats.cost
        softener = a.stats.domain is not Domain.GROUND or a.spent
        return p / max(1.0, risk) + (1.0 if softener else 0.0)

    rest.sort(key=margin, reverse=True)
    seq = rest + ([keeper] if keeper is not None else [])
    if worth <= 0:
        return tuple(seq)
    # left out from the back of the line (before the one kept to walk in) what does not pay: an attack whose expected
    # loss is more than what it adds to the city's chance
    base = simulate(g, seq)
    while rest:
        trial = rest[:-1] + ([keeper] if keeper is not None else [])
        out = simulate(g, trial)
        if (base.taken - out.taken) * worth * TAKE_WORTH >= (base.lost - out.lost) * LOSS_WORTH:
            break
        rest, base = rest[:-1], out
    return tuple(rest) + ((keeper,) if keeper is not None else ())
