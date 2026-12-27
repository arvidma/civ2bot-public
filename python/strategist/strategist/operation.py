"""When the force strikes: the turn whose assault is worth most, waiting costed.

A campaign once moved from gathering to marching to storming when shares of its force stood in place
(`MARCH_SHARE`, `ASSAULT_SHARE`) and after a dozen turns whatever stood: a rule, not a reckoning. The force went in
when the rule said so, a few at a time as lifts landed, and died a few at a time (the b237 replays).

Here each turn t from now to the horizon is valued as an assault: the attackers that can stand beside the city by
then (`Arrival.eta`), fought out against the garrison grown by then (strike.py, `garrison.REINFORCE`), the city's
worth discounted to then, less what the fighting is expected to cost and what waiting costs - every unit already in
place standing exposed for the turns it waits (`WAIT_RISK` of its shields a turn) - and nothing at all beyond the
deadline (a rival's ship landing). The force strikes now when no later turn is worth more by `WAIT_MARGIN`: a
better assault later must be clearly better before the force waits for it (the estimates are noisy, and a turn
waited is a turn the city builds). Pure.

Time is money. A turn waited costs every unit of the force its upkeep (`UPKEEP`, whether it stands there yet or
not), and the city's defence does not stand still: it is reinforced (`garrison.REINFORCE`) and its defenders and
walls get better with the owner's advances while attackers already built stay what they are (`DRIFT`, the share of
the assault's chance a turn takes) - unless our Leonardo's Workshop upgrades them too (drift 0). b367 seat 2 kept
its force by Turin for 30 turns (t359-389, "strike in 2" turn after turn) and 17-31 attackers by Herakleia for 13,
waiting priced at the city's discount alone; the best assault is now the one worth most with those costs, and it is
what the campaign is worth in the field (campaign.reconsider).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import Callable, Iterable, Mapping, Sequence

from . import strike
from .garrison import REINFORCE, grown
from .knowledge import UnitStats
from .strike import Garrison

DISCOUNT = 0.97                      # what a turn's delay takes off the city's worth
WAIT_RISK = 0.04                     # the share of its shields a unit standing near the city loses a turn, waiting
WAIT_MARGIN = 0.1                    # how much better a later assault must be, as a share, before the force waits
UPKEEP = 1.0                         # shields a turn each unit of the force costs in the field: its upkeep and what else
                                     # it could be doing (campaign.FORCE_TURN)
DRIFT = 0.01                         # the share of an assault's chance a turn of waiting takes: the city's defenders and
                                     # walls improve with its owner's advances, attackers already built do not
SORTIE_KEPT = 2                      # defenders the target keeps home when its garrison sallies against a force beside it
EXPOSURE_MEMORY = 2                  # turns a hostile unit seen counts as one that can reach the force in the field
HORIZON = 15                         # turns ahead an assault is weighed at most
PLAN_RUNS = 120                      # simulated assaults per turn weighed
MENACE_MEMORY = 5                    # turns a foreign unit seen counts in the menace to a force waiting in the field
MENACE_TURNS = 2                     # turns of its moves within which a unit seen can come at the force
SMOOTH_WEIGHT = 0.25                 # the weight a turn's reading of an attacker's share takes against the smoothed one
SMOOTH_JUMP = 0.4                    # a change beyond this share of the smoothed value is taken at once: a real change
STALL_GRACE = 5                      # turns an operation stands without coming on (past the strike it promised, or the
                                     # progress it made) before its estimate fades ...
STALL_HALF_LIFE = 4.0                # ... after which it halves every this many turns: a strike "in 9" for 25 turns is
                                     # an estimate proved wrong (b587 s1, t401-427, while 32 cities fell)
PROMISE_GRACE = 1                    # turns a timed strike may stand no nearer (an arrival's estimate a turn out) ...
PROMISE_HALF_LIFE = 2.0              # ... before it is believed half as much every this many turns more (promise_fade)


def stall_fade(stalled: int) -> float:
    """How far an operation's estimate is still believed after `stalled` turns without coming on: whole for
    STALL_GRACE turns, then halved every STALL_HALF_LIFE turns - the last resort's (berserk.Assessment.fade) and a
    campaign's (campaign.reconsider) alike, so a plan that does not move is dropped or refined, never kept forever."""
    return float(0.5 ** (max(0, stalled - STALL_GRACE) / STALL_HALF_LIFE))


REFILL_SHARE = 0.4                   # attackers a campaign on its way to strike asks the yards for beyond its force
                                     # wanted, as this share of it (one at least): the losses of the strike and of the
                                     # war around it replaced while it goes on (refill). Program F3: b1113 h583b's
                                     # demand was each campaign's strike minimum, so the yards built no attacker
                                     # t435-449 and the realm's attackers fell 18 → 1 by t470 as strikes spent them


def refill(force: int, away: int, stalled: int, striking: bool) -> tuple[int, int]:
    """What a campaign asks the yards for beyond its shortfall: (stranded, spare). `stranded`: its tagged attackers
    not beside the city (`away`) once it has stood STALL_GRACE turns without coming on - they hold its slots but
    are not coming, so the yards are asked for them again (h583b Grenoble: "present 0, coming 5" for 20 turns, no
    attacker built). `spare`: REFILL_SHARE of its force (one at least) while it marches or assaults (`striking`)."""
    stranded = away if stalled > STALL_GRACE else 0
    spare = max(1, math.ceil(REFILL_SHARE * force)) if striking and force > 0 else 0
    return stranded, spare


def missed(before: "tuple[int, int, int] | None", turn: int, when: int) -> tuple[int, int, int]:
    """The strike's promise kept as (turn, when, missed): `missed` the turns running the strike timed at `turn` has
    come no nearer than it was the turn before (when >= the last turn's `when`, which was at least 1). A strike "in 1"
    that is still "in 1" the next turn was promised and not made: b766 s1 Lyons stood "strike in 1 with 3 (wanted 3)"
    t455-470 while the third attacker, reckoned a turn away, never came. Read once a turn (a second reading the same
    turn keeps the first)."""
    if before is not None and before[0] == turn:
        return before
    if before is not None and before[0] == turn - 1 and before[1] >= 1 and when >= before[1]:
        return (turn, when, before[2] + 1)
    return (turn, when, 0)


def promise_fade(missed_turns: int) -> float:
    """How far a strike timed is believed after its promise was missed `missed_turns` turns running: whole for
    PROMISE_GRACE (an arrival's estimate is a turn out now and then: its moves spent, a unit in the way), then halved
    every PROMISE_HALF_LIFE turns - quicker than stall_fade, since a strike due within a turn or two that does not go
    is the estimate proved wrong directly."""
    return float(0.5 ** (max(0, missed_turns - PROMISE_GRACE) / PROMISE_HALF_LIFE))


class Source(Enum):
    """Where one of the force comes from: a unit of ours, or one the treasury buys or a city builds."""
    STANDING = "standing"
    BOUGHT = "bought"
    BUILT = "built"


@dataclass(frozen=True)
class Arrival:
    """One of the force: when it can stand beside the city (`eta`, turns; 0 there now), and how it fights."""
    uid: int
    stats: UnitStats
    eta: int
    veteran: bool = False
    damage: int = 0
    source: Source = Source.STANDING


@dataclass(frozen=True)
class Assault:
    """One assault a timing weighed: its turn, what it is worth, the attackers in it and the chance it takes the city."""
    when: int
    worth: float
    ready: int
    taken: float

    def __str__(self) -> str:
        return f"{self.worth:.0f} with {self.ready} in {self.when}, taken {self.taken:.0%}"


def better(a: Assault | None, b: Assault | None) -> Assault | None:
    """The assault of the two worth more, `a` where they are alike."""
    return a if b is None or (a is not None and a.worth >= b.worth) else b


@dataclass(frozen=True)
class Timing:
    """The verdict: `when` the best assault is (0 now), its value `best`, the value of striking `now`, and the
    attackers in each (`ready_now`, `ready_best`)."""
    when: int
    best: float
    now: float
    ready_now: int
    ready_best: int
    waiting: float = 0.0             # what a turn waited costs the whole force (UPKEEP, the menace), besides the city's growth
    taken: float = 0.0               # the chance the best assault takes the city
    lost: float = 0.0                # the shields of ours the best assault is expected to lose
    survival: float = 1.0            # the chance the deadline has not come by the best assault (survival)
    attrition: float = 0.0           # the share of the force in the field the enemy's side kills a turn before the strike
    margin: float = WAIT_MARGIN      # how much better the later assault must be before the force waits (H99 proto:
                                     # wider - a strike with enough on hand goes, shelter.enough_margin)
    manned: Assault | None = field(default=None, compare=False)      # the best assault with an attacker in it: `best` is a strike
                                     # with nobody, worth 0, where every such one is worth less (for the log alone)

    @property
    def strike_now(self) -> bool:
        """Whether the force goes in this turn: someone stands beside the city, and no later turn is clearly worth
        more (by `margin`). A force of nobody never strikes now, whatever the values say (all nought); nor does one
        whose strike now is worth nothing."""
        return self.ready_now > 0 and (self.when == 0 or self.now >= self.best - self.margin * abs(self.best)
                                       and (self.margin <= WAIT_MARGIN or self.now > 0))

    def __str__(self) -> str:
        if self.ready_best == 0:
            return "no force on its way"
        return (f"strike {'now' if self.strike_now else f'in {self.when}'}: now {self.now:.0f} with {self.ready_now}, "
                f"best {self.best:.0f} in {self.when} with {self.ready_best}, a turn waited {self.waiting:.0f}"
                + (f", {self.attrition:.0%} of the field lost a turn" if self.attrition > 0 else ""))


def turn_worth(t: Timing) -> float:
    """What a turn's delay of the timing's best assault costs: the city's worth by the chance (`best`) discounted a
    turn more (DISCOUNT), and the force's turn of waiting (`waiting`) - nothing where the best assault is worth
    nothing."""
    return max(0.0, t.best) * (1.0 - DISCOUNT) + max(0.0, t.waiting)


def value_at(g: Garrison, ready: Sequence[Arrival], worth: float, t: int, fielded: int = 0,
             drift: float = DRIFT, menace: float = 0.0) -> float:
    """What an assault at turn t is worth with the attackers ready by then: the city's worth by the chance of taking
    it - discounted, and worn by `drift` a turn - less the losses, the exposure of those waiting beside the city, the
    upkeep of the whole force in the field (`fielded` units) and the `menace` (wars others begin or bring to the
    force, a turn: `menace`) for the turns waited."""
    return _assault(g, ready, worth, t, fielded, drift, menace=menace)[0]


def _assault(g: Garrison, ready: Sequence[Arrival], worth: float, t: int, fielded: int,
             drift: float, alive: float = 1.0, menace: float = 0.0) -> tuple[float, strike.Outcome | None]:
    """value_at, and the simulated assault it rests on (None: nobody ready) - the same assault weighed again in a
    turn (timing_for is asked several times) is not simulated again. `alive`: the chance the city is still worth
    taking at turn t (survival: a rival's ship not yet landed)."""
    v, out = _assault_cached(g, tuple(ready), worth, t, fielded, drift, alive)
    return v - menace * t, out


def survival(t: int, deadline: int | None, early: int | None) -> float:
    """The chance a deadline known only within a span has not come by turn t: sure up to `early` (the soonest it
    can come), then falling evenly to nothing at `deadline` (the expected). A deadline known for sure (`early` None
    or at the deadline) holds to its turn. b382's reprise h9m: the Indians' ship, one structural on its report at
    t393, was expected in 2004 (62 turns) and the strike timed 31 turns off; they built a ship of two pairs in ten
    turns and landed in 1974, at t425 - the strike, timed as if the landing were sure, came after it."""
    if deadline is None or early is None or early >= deadline or t <= early:
        return 1.0 if deadline is None or t <= deadline else 0.0
    return max(0.0, (deadline - t) / (deadline - early))


@lru_cache(maxsize=512)
def _assault_cached(g: Garrison, ready: tuple[Arrival, ...], worth: float, t: int, fielded: int,
                    drift: float, alive: float = 1.0) -> tuple[float, strike.Outcome | None]:
    attackers = [strike.Attacker(a.uid, a.stats, a.veteran, a.damage) for a in ready]
    if not attackers:
        return 0.0, None
    gt = grown(g, t)
    out = strike.simulate(gt, strike.order(gt, attackers), runs=PLAN_RUNS)
    exposed = sum(a.stats.cost * WAIT_RISK * max(0, t - a.eta) for a in ready)
    upkeep = UPKEEP * max(fielded, len(ready)) * t
    return (DISCOUNT * (1.0 - drift)) ** t * alive * out.taken * worth - out.lost * strike.LOSS_WORTH - exposed \
        - upkeep, out


def thinned(ready: Sequence[Arrival], t: int, attrition: float, lead: int | None = None) -> tuple[Arrival, ...]:
    """The attackers of `ready` expected still standing at turn t where the enemy's side kills `attrition` of the
    force in the field a turn: each unit of ours survives (1 - attrition) a turn it stands out - one standing now
    every turn to t, one bought or built from the turn it sets out (a turn before it arrives) - and the strike goes
    in with as many as are expected to survive (rounded), those exposed least kept, in their order otherwise. The
    target's allies attack the force, they do not only cost a war (the user, 2026-10-26): h9o t411-413, the Spanish
    came in by their alliance after the break and killed 15 of the force beside Delhi before it struck. `lead`: under
    a treaty, the war comes with its break, at most the walk in of the attackers on hand plus `lead` turns before the
    strike (the last resort's hold, BREAK_LEAD) - no unit is exposed longer than that; None: the war is on, each
    exposed from now (D10: d8l4 t410-421 began at peace at 100 %, and the stand at the border read 88 % of the field
    lost a turn)."""
    if attrition <= 0.0 or t <= 0 or not ready:
        return tuple(ready)
    keep = max(0.0, 1.0 - min(1.0, attrition))
    war = t if lead is None else min(t, lead + max((a.eta for a in ready if a.source is Source.STANDING), default=0))
    exposed = [min(war, t if a.source is Source.STANDING else min(t, max(0, t - a.eta) + 1)) for a in ready]
    left = round(sum(keep ** e for e in exposed))
    order = sorted(range(len(ready)), key=lambda i: (exposed[i], i))[:left]
    return tuple(ready[i] for i in sorted(order))


def decide(g: Garrison, force: Sequence[Arrival], worth: float, deadline: int | None = None,
           drift: float = DRIFT, horizon: int = HORIZON, early: int | None = None, menace: float = 0.0,
           attrition: float = 0.0, sea: "Sequence[tuple[int, float]]" = (), lead: int | None = None) -> Timing:
    """The best turn to strike, weighed at every turn the force grows (an arrival) from now to the horizon (and no
    later than the deadline), each turn waited costed (`value_at`). `drift` 0: our Leonardo's Workshop keeps the
    force up to date as it waits. The last resort weighs to its deadline (berserk.timing): its force is the one its
    odds are reckoned with. `early`: the soonest the deadline can come where it is only expected (survival): each
    assault's gain is weighed by the chance the deadline has not come by its turn. `menace`: what a turn waited is
    expected to cost the force in the field to wars others begin or bring to it (menace): every reprise of the last
    resort from h9e to h9n lost its force, waiting at peace for its strike, to a war begun by a third party or an
    ally of one - the Indians came in by their alliance at t411 with the strike five turns off (h9n). `attrition`:
    the share of the force in the field the enemy's side (the target and its allies, at war or brought in by a break
    now) kills a turn before the strike - in the odds, not as a cost: each later assault goes in with the attackers
    expected to survive to it (thinned). `sea`: (turn, shields) a force across the sea is expected to lose on the
    crossing for the attackers landing by that turn (berserk.Force.at_sea) - each assault charged the losses of the
    lifts it waits for. `lead`: under a treaty, the attrition from the break only (thinned)."""
    horizon = min(horizon, deadline if deadline is not None else horizon)
    turns = sorted({0} | {a.eta for a in force if 0 <= a.eta <= horizon})
    values: list[tuple[float, int, int, strike.Outcome | None]] = []
    for t in turns:
        # no later assault can be worth more than the city's worth discounted to it: past that, nothing to weigh
        if values and t > 0 and (DISCOUNT * (1.0 - drift)) ** t * worth <= max(v[0] for v in values):
            break
        ready = list(thinned([a for a in force if a.eta <= t], t, attrition, lead))
        v, out = _assault(g, ready, worth, t, len(force), drift, survival(t, deadline, early), menace)
        v -= sum(lost for eta, lost in sea if eta <= t) * strike.LOSS_WORTH
        values.append((v, t, len(ready), out))
    now = values[0]
    best = max(values, key=lambda v: (v[0], -v[1]))
    out = best[3]
    return Timing(best[1], best[0], now[0], now[2], best[2], waiting=UPKEEP * len(force) + menace,
                  taken=out.taken if out is not None else 0.0, lost=out.lost if out is not None else 0.0,
                  survival=survival(best[1], deadline, early), attrition=attrition,
                  manned=max((Assault(at, v, ready, o.taken) for v, at, ready, o in values if o is not None),
                             key=lambda a: (a.worth, -a.when), default=None))


MIX_MARGIN = 0.1                     # H99 rev 5 (a reading): the share of the best strike's worth a cheaper mix may give
                                     # up and still be viable (WAIT_MARGIN's scale: the estimates' noise)


def minimal_mix(g: Garrison, ready: Sequence[Arrival], worth: float, t: int, drift: float = DRIFT,
                margin: float = MIX_MARGIN, fielded: int = 0) -> tuple[Arrival, ...]:
    """H99 rev 5 (the user, 2026-11-22: the minimal viable force, by unit type): the cheapest mix of the attackers
    `ready` at turn `t` whose assault (value_at: the garrison grown by then, fought by strike.simulate - attack against
    defence, terrain, walls, veterans - its losses, exposure and upkeep for the units it takes) is worth no less than
    the whole's by `margin`: the dearest left out first, one at a time, wherever the rest still hold the worth.
    `fielded` (H99 rev 8): the units whose upkeep is paid whatever the mix - those standing exist either way, so a
    smaller mix saves no upkeep of theirs (with 0 the mix shrank to 1 on a far strike, its upkeep a turn x t the
    whole gain)."""
    if not ready:
        return ()
    full = value_at(g, ready, worth, t, fielded, drift)
    floor = full - margin * abs(full)
    keep = list(ready)
    for a in sorted(ready, key=lambda x: (-x.stats.cost, -x.eta, x.uid)):
        trial = [x for x in keep if x is not a]
        if trial and value_at(g, trial, worth, t, fielded, drift) >= floor:
            keep = trial
    return tuple(keep)


def mix_extras(g: Garrison, ready: Sequence[Arrival], worth: float, t: int, drift: float = DRIFT,
               margin: float = MIX_MARGIN, fielded: int = 0) -> tuple[tuple[Arrival, ...], tuple[Arrival, ...], float]:
    """H99 rev 7 (acting on the minimal mix): the minimal mix of `ready` (minimal_mix), the attackers beyond it, and
    what each of those adds to the strike - the whole's worth over the mix's, spread evenly over them (never below
    nothing). The even share of the strike (shares) offers an attacker the strike does not need as much as one it
    does; this is its worth on the strike at the margin."""
    mix = minimal_mix(g, ready, worth, t, drift, margin, fielded)
    extras = tuple(a for a in ready if not any(a is m for m in mix))
    if not extras:
        return mix, (), 0.0
    gap = value_at(g, ready, worth, t, fielded, drift) - value_at(g, mix, worth, t, fielded, drift)
    return mix, extras, max(0.0, gap) / len(extras)


def shares(t: Timing, force: Sequence[Arrival]) -> dict[int, float]:
    """Each attacker's share of the best strike's worth (`t`, decided over `force`): the strike's value spread evenly
    over those in it (an arrival by its turn), nothing for those who would come later or a strike worth nothing. One
    estimate for the allocator's offer and the strike's timing: the units the timing counts are worth assigning by
    the same measure (operations.allocate), and a unit it leaves out is offered nothing for the attack. Bought and
    built arrivals (uid 0) take their share but are no unit to assign."""
    if t.ready_best <= 0 or t.best <= 0:
        return {}
    each = t.best / t.ready_best
    return {a.uid: each for a in force if a.uid and a.eta <= t.when}


def arrival_eta(way: float, moves: int, voyage: int | None = None) -> int:
    """Turns before a land unit stands beside the city: its costed way in moves (Belief.walk_in: roads, railroads,
    terrain) at its `moves` - to the staging port where the city lies across the sea, then the `voyage` (the
    sailing, boarding and landing). An infinite way (beyond the reckoning): past the horizon. One estimate of an
    attacker's arrival for the timing's standing attackers, those our cities build for the campaign (under_way) and
    the broker's value of building one: h34c counted the walk to the port by the straight distance (Veii 26 tiles,
    13 turns for a Howitzer) where the railroad took it there in none, and every attacker built for New Dublin
    was past the horizon, given no share and broken up while the broker kept building them."""
    if way == float("inf"):
        return HORIZON + 1
    return int(-(-way // max(1, moves))) + (voyage or 0)


def under_way(builds: Iterable[tuple[UnitStats, int, int, float, int | None]], room: int,
              horizon: int = HORIZON) -> tuple[Arrival, ...]:
    """The attackers our cities are building for the campaign as arrivals (Source.BUILT, no unit yet): each build
    (its stats, the shields it still wants, the city's shields a turn, the city's costed way in moves and the voyage
    after it, None by land) done in the turns its shields take, then walked - and carried - to beside the city; those within the horizon,
    the soonest `room` of them (the force wanted less those standing). The timing over the standing attackers alone
    valued the first of a force of five at nothing - one Howitzer against 4.5 Mech. Inf. - so no attacker was
    offered a share, each was broken up the turn it was built and the next city built another (h34c t405-432: New
    Bergen and New Dublin, 0 tagged in thirty turns of attacker builds; b577's Sippar). The force the builds make
    is the one the strike waits for."""
    out = []
    for stats, left, rate, way, voyage in builds:
        if rate <= 0:
            continue
        eta = -(-max(0, left) // rate) + arrival_eta(way, stats.moves, voyage)
        if eta <= horizon:
            out.append(Arrival(0, stats, eta, source=Source.BUILT))
    out.sort(key=lambda a: (a.eta, -a.stats.attack))
    return tuple(out[:max(0, room)])


def toward(force: Sequence[Arrival], wanted: int) -> tuple[Arrival, ...]:
    """The force a gathering campaign builds toward: every attacker standing in it, and of those the treasury buys
    and the yards build the soonest up to the force wanted - as the timing over every attacker counts those under way
    (under_way's `room`). The yards' whole output over the horizon, each one's upkeep charged to the strike, valued a
    strike worth taking at nothing (b581's Ravenna: "capped at what it would be given: 0 with 0"). Only the standing
    within the horizon take a made one's place - the room the operation's own timing builds toward (bot._reckon):
    h247a's Karakorum t391-396 was begun on ten bought and built Cavalry, and kept on five tagged ones walking from
    past the horizon that crowded out every made one - "no force on its way", dropped at "0 with 0"."""
    standing = [a for a in force if a.source is Source.STANDING]
    near = sum(1 for a in standing if a.eta <= HORIZON)
    made = sorted((a for a in force if a.source is not Source.STANDING),
                  key=lambda a: (a.eta, -a.stats.attack))[:max(0, wanted - near)]
    return tuple(sorted(standing + made, key=lambda a: (a.eta, -a.stats.attack, a.damage, a.uid)))


def fielded_into(force: Sequence[Arrival], fielded: Sequence[Arrival]) -> tuple[Arrival, ...]:
    """A campaign's prospect (`force`: berserk.force's arrivals - the attackers tagged or given, bought and built)
    with each attacker its operation times (`fielded`: bot._reckon over the attackers assigned to it, from where each
    stands - aboard, at the campaign's own port, on the way) at the operation's arrival: one estimate of the force in
    being, the made ones and those the operation does not reach left as the prospect reckons them. h578b (b1113-t400)
    t434: Kagoshima's war ferry stood in the home port with 7 aboard, the operation timed "strike in 9 with 5", and the
    prospect - reckoned from the port it would pick itself - read "no force on its way", P 0.00; the cease-fire was
    granted on "every campaign on them at no odds" and the campaign dropped the turn after at "0 with 0"."""
    timed = {a.uid: a for a in fielded if a.uid}
    if not timed:
        return tuple(force)
    kept = [a for a in force if not (a.source is Source.STANDING and a.uid in timed)]
    return tuple(sorted([*kept, *timed.values()], key=lambda a: (a.eta, -a.stats.attack, a.damage, a.uid)))


def wanted_at_arrival(force: Sequence[Arrival], wanted_at: Callable[[int], int], ahead: int) -> int:
    """The force wanted (`wanted_at`: the attackers that take the city as its garrison stands that many turns on)
    against the garrison the strike meets - the turn the last of those wanted arrives - not as it stands when the
    first could be there (`ahead`). Sized at the first walk, the yards' attackers came later against a garrison grown
    meanwhile, `toward` kept no more than that many, and the strike they made took nothing: h244a t250-255 began
    Pharsalos and Ulundi on a vet given a standing attacker and dropped them the turn after at "0 with 0" - four
    attackers built by t11 against two Archers grown to three, the fourth with no move to walk in."""
    wanted = wanted_at(ahead)
    etas = sorted(a.eta for a in force)
    for _ in range(len(etas) + 1):
        if wanted <= 0 or wanted > len(etas):
            return wanted
        need = wanted_at(etas[wanted - 1])
        if need <= wanted:
            return wanted
        wanted = need
    return wanted


def built_gain(base: float, more: float, worth: float, war: float, k: int) -> float:
    """What each of `k` more attackers adds to a campaign's assault (bot.strike_gains): the strike with them less the
    strike without, each net of the war it begins and worth nothing below it, over the k - a force whose whole strike
    does not pay for its war gains nothing from being built."""
    return max(0.0, max(0.0, more * worth - war) - max(0.0, base * worth - war)) / max(1, k)


def gathering(force: Sequence[Arrival], full: float, wanted: int) -> dict[int, float]:
    """The offers while the force is being built: where the attackers there are strike for nothing yet but the force
    wanted, built, strikes for more than its war costs (`full`, net: bot.strike_gains), each of the `wanted` nearest
    within the horizon holds its share of that strike - the build side's reckoning (strike_gains counts the whole
    shortfall built) and the allocator's are one. b591 s2 Bilbao t353-382: the broker built Artillery toward a force
    of 4 while every one built was offered nothing ("offered over 2, 0 took it"), waited unassigned and was broken
    up. Bought and built arrivals (uid 0) are no unit to assign."""
    if full <= 0.0 or wanted <= 0:
        return {}
    near = sorted((a for a in force if a.uid and a.eta <= HORIZON), key=lambda a: (a.eta, a.uid))[:wanted]
    # the strike is the force's when its last is there (built ones counted, the rest past the horizon): a share of
    # it now is worth it that many turns on, less each turn's upkeep - b677 s1 t282: main Antium gathering at odds 0
    # held its share of the whole strike undiscounted and took the 3 attackers of side Pisae at "strike now, odds
    # 0.51" (dropped the turn after); against a strike now (`shares`) the claims compare at what they are worth now
    each = full / wanted * DISCOUNT ** (when := gathered_by(force, wanted)) - UPKEEP * when
    if each <= 0.0:
        return {}
    return {a.uid: each for a in near}


@dataclass(frozen=True)
class Floor:
    """The offers a campaign's force holds while the strike over the attackers offered is below its share of the force
    wanted, built (`floor`): `offers` to the units of ours among the `wanted` nearest that are free to go (no place
    worth more than the share), `each` that share now, `slots` the places among the wanted no unit of ours fills - an
    attacker built for one is offered `each` - and `ready_in` the turn the force wanted is expected beside the city (an
    attacker there sooner waits)."""
    offers: Mapping[int, float]
    each: float
    slots: int
    ready_in: int


def floor(force: Sequence[Arrival], full: float, wanted: int, places: Mapping[int, float],
          strike_when: int | None = None) -> Floor:
    """`gathering` as a floor, not a fallback (H58 item 5): each of the `wanted` nearest within the horizon - built
    arrivals (uid 0) and our units whose place elsewhere (`places`: uid → what its task now is worth; absent, free)
    is worth less than its share of the strike the force wanted makes (`full` / `wanted`, net of its war) - holds that
    share, discounted to the turn the force stands there and less each turn's upkeep. The build side values an
    attacker by the same share (bot.strike_gains: `build_offer`), so a unit built for the campaign is offered what it
    was built for. b757 s2 t363-367 (Izibia): Cannons ordered at 178-244, offered 34-78 by the strike's shares over
    every attacker that could arrive, given a guard's place (98-157) or retired (21-29) the turn they came out.
    `strike_when`: the turn the best strike over every attacker comes (Timing.when) where one is worth taking - the
    force strikes then, and those sooner wait for it."""
    if full <= 0.0 or wanted <= 0:
        return Floor({}, 0.0, 0, strike_when or 0)
    share = full / wanted
    near = sorted((a for a in force if a.eta <= HORIZON and (a.uid == 0 or places.get(a.uid, 0.0) < share)),
                  key=lambda a: (a.eta, a.uid))[:wanted]
    when = max((a.eta for a in near), default=0)
    ready_in = max(when, strike_when or 0)
    each = share * DISCOUNT ** when - UPKEEP * when
    if each <= 0.0:
        return Floor({}, 0.0, 0, ready_in)
    return Floor({a.uid: each for a in near if a.uid}, each, wanted - len(near), ready_in)


def with_floor(shares: Mapping[int, float], fl: Floor) -> dict[int, float]:
    """The allocator's offers with the floor under them: each unit the higher of its share of the best strike and
    the floor's."""
    out = dict(shares)
    for uid, v in fl.offers.items():
        out[uid] = max(out.get(uid, 0.0), v)
    return out


def build_offer(gain: float, share_each: float, fl: "Floor | None", full_each: float) -> float:
    """What one more attacker built for a campaign is worth to the build side (H58 item 5): what it adds to the
    strike (`gain`, built_gain over the shortfall) at no more than the allocator would offer it once built - the
    best strike's share (`share_each`) or, where a place among the force wanted stands open for it (`fl.slots`), the
    floor's share of the force built (`full_each`, before the discount to its arrival the broker counts). An
    attacker the allocator would offer a fraction of what it was built for is not worth building."""
    floor_each = full_each if fl is None or fl.slots > 0 else 0.0
    return max(0.0, min(gain, max(share_each, floor_each)))


def released(fl: Floor, assigned: Mapping[int, float], tagged: "frozenset[int]") -> int:
    """The attackers the floor offers that stand outside the campaign's force with their place now worth less than
    the floor's share (`assigned`: uid → what its task is worth): the allocator would give them to it - the force's
    shortfall the yards are asked for is net of them (H58 item 5)."""
    return sum(1 for uid in fl.offers if uid not in tagged and assigned.get(uid, 0.0) < fl.each)


def waiting_cost(turns: float, box: float, ready_in: int) -> float:
    """What an attacker built now for a campaign pays standing beside the city before the strike (H58 item 4): its
    upkeep (UPKEEP) for each turn between the turn it would stand there (`box`, the turns its shields take, and
    `turns`, its way in) and the turn the force wanted is there (`ready_in`). Just in time costs nothing."""
    return UPKEEP * max(0.0, ready_in - turns - box)


def gathered_by(force: Sequence[Arrival], wanted: int) -> int:
    """The turn the force `wanted` stands beside the city: the `wanted`-th arrival (standing and built alike) within
    the horizon, or past it where fewer come."""
    etas = sorted(a.eta for a in force if a.eta <= HORIZON)
    return etas[wanted - 1] if len(etas) >= wanted else HORIZON + 1


def held(first: Mapping[int, float], tagged: Iterable[int]) -> dict[int, float]:
    """The second pass's offers where the force the first pass tagged cannot yet strike by itself: those tagged keep
    the share of the strike they were offered (`first`, over every attacker), and the campaign goes on gathering. Read
    over the first pass's few, a strike worth nothing offered nothing, so the attackers were released in the same turn
    and the force started from none in the next: b525, b541, c1a and h15f, 132 of 327 ALLOCATION lines with an offer
    ended at 0 tagged, and a force short of its strike by the first pass's reckoning could never grow."""
    return {uid: first[uid] for uid in tagged if first.get(uid, 0.0) > 0.0}


def turn_cost(share: float, drift: float = DRIFT) -> float:
    """What a turn of an attacker's walk to the strike is worth: the strike a turn later (its share discounted a turn,
    DISCOUNT and `drift`) and the turn's upkeep (UPKEEP) - the cost of a walk wasted, where a unit pulled off the
    march walks the same way again (operations.allocate's hold on a march)."""
    return share * (1.0 - DISCOUNT * (1.0 - drift)) + UPKEEP


def delay_cost(t: Timing, drift: float = DRIFT) -> float:
    """What a turn's delay of the best strike costs: its worth a turn later (DISCOUNT and `drift`) and the force's
    upkeep for the turn (`Timing.waiting`) - what a force that holds back a treaty's break for a turn pays."""
    return delay_cost_of(t.best, t.waiting, drift)


def delay_cost_of(worth: float, waiting: float, drift: float = DRIFT) -> float:
    """What a turn's delay of a strike worth `worth` costs: that worth a turn later (DISCOUNT and `drift`) and the
    force's cost of a turn waited (`waiting`). H99 rev 10 prices a treaty's hold on the city's worth here, not on the
    turn's best strike (delay_cost), which re-sizes with each attacker joining or leaving."""
    return max(0.0, worth) * (1.0 - DISCOUNT * (1.0 - drift)) + waiting


def lost_over(loss: float, worth: float, turns: int) -> float:
    """What a force worth `worth` loses over `turns` of the enemy's turns, `loss` of it expected in the first: the same
    share of what is left each turn, never more than the force. As `turns` x `loss` the same units died many times over
    (b189 s1 t264: two units in the open and a strike in nine turns read a campaign worth 43 at -1661)."""
    if worth <= 0.0:
        return 0.0
    return float(worth * (1.0 - (1.0 - min(1.0, max(0.0, loss) / worth)) ** turns))


def field_loss(stack: Garrison, threats: Sequence[strike.Attacker], value: float) -> float:
    """What one tile of the force in the field is expected to lose in a turn of the enemy's at war: the enemy's
    attackers in reach (`threats`) go at our units there (`stack`, a Garrison of ours on its terrain) - in the open
    all die with the defender that loses (`Garrison.stack`, the game's rule), so the chance of that is the chance of
    losing all of `value`; in a fortress they die one at a time (the share expected killed). h9h t404: the last
    resort broke the peace with Delhi while 20 Cannon and Riflemen stood on one tile two steps from it, moves spent,
    and the Indian and Spanish counter-strokes killed 24 of the force before it struck. One estimate with the
    strike's: the same simulation of fights (strike.simulate) with our stack as the defenders."""
    if not threats or not stack.defenders or value <= 0.0:
        return 0.0
    out = _stack_outcome(stack, strike.order(stack, threats))
    if stack.stack:
        return out.taken * value
    return min(1.0, out.killed / len(stack.defenders)) * value


@lru_cache(maxsize=256)
def _stack_outcome(stack: Garrison, line: tuple[strike.Attacker, ...]) -> strike.Outcome:
    return strike.simulate(stack, line, runs=PLAN_RUNS)


def menace(tiles: "Sequence[tuple[Garrison, float, Mapping[int, Sequence[strike.Attacker]]]]",
           rates: Mapping[int, float]) -> float:
    """What a turn the force waits in the field is expected to cost it to wars begun or brought by others: for each
    tile of the force (its stack, what the units there are worth, and each power's attackers that can come at it),
    each power's chance a turn that its war reaches the force (`rates`, war.comes: 1 for a power at war with us,
    an ally of one by its alliance, any other by its hostility) times the loss expected where its attackers strike
    (field_loss). The time cost of waiting the timing charges a turn (decide): h9m lost 16 of the force to the
    Japanese, at peace with the Indians it waited for; h9n's force lost 27 in three turns when the Indians' alliance
    brought them in with the strike five turns off."""
    return sum(min(1.0, max(0.0, rates.get(civ, 0.0))) * field_loss(stack, threats, value)
               for stack, value, by in tiles for civ, threats in by.items() if threats)


def smoothed(before: Mapping[int, float], now: Mapping[int, float]) -> dict[int, float]:
    """Each attacker's share (shares) read this turn, smoothed against the turns before (`before`, as smoothed then):
    a change within SMOOTH_JUMP of it moves it by SMOOTH_WEIGHT - the noise of the simulated assaults (PLAN_RUNS
    runs: about 5 % in a chance, more in a share) - and a larger change is taken at once (the user, 2026-10-15:
    act fast on real change, first make the values noise-free). One that reads nothing now has nothing: out of the
    strike is a real change. The thrash test: shares noisy by 15 % moved four attackers 7 times in 20 turns
    between two campaigns near even."""
    out: dict[int, float] = {}
    for uid, v in now.items():
        p = before.get(uid)
        if p is None or p <= 0.0 or v <= 0.0 or abs(v - p) > SMOOTH_JUMP * p:
            out[uid] = v
        else:
            out[uid] = p + SMOOTH_WEIGHT * (v - p)
    return out
