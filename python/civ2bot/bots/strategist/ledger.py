"""What a campaign came to: the three measures of its outcome, and what became of a dropped campaign's force.

A campaign is judged three ways (the user, 2026-11-09): its **original target** reached (the city it was begun on is
ours), a **meaningful outcome** short of that (a city of its owner taken, a force of its owner destroyed, the war with
its owner ended by a treaty), or **nothing**. Retargeting inside a campaign is no failure - the force kept and re-aimed
is the point - so the measures follow the campaign's life, not its current target.

A dropped campaign's attackers are followed for WATCH_TURNS: re-tagged to another campaign, turned to guard duty,
retired, lost, or left idle - what the drop actually cost beyond the builds turned and the walks wasted.

Pure and frozen: the bot feeds it each turn's facts (cities taken, battles won, the treaty state, the assignments).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum

from ...world import Position

MEANINGFUL_KILLS = 2      # units of the owner destroyed in our attacks during the campaign: a force broken, not a skirmish
WATCH_TURNS = 10          # how long a dropped campaign's attackers are followed
HISTORY = 12              # H194: the campaigns of a kind ended last whose record prices a begin (the ledger's window)
HISTORY_LEAST = 3         # H194: ... the fewest ended that are read as the seat's own record; below it the guess stands


class Outcome(Enum):
    """What a campaign came to, best first."""
    TARGET = "target"            # the city it was begun on is ours
    MEANINGFUL = "meaningful"    # a city of its owner taken, a force of theirs destroyed, or the war ended by treaty
    NOTHING = "nothing"


@dataclass(frozen=True)
class Entry:
    """One campaign's record of what it achieved over its life, retargets included."""
    campaign: int
    owner: int | None
    first_target: Position | None
    first_name: str
    started: int
    target: Position | None = None       # the current target, to count the retargets
    retargets: int = 0
    cities_taken: int = 0                # cities of the owner we took while it lived
    kills: int = 0                       # units of the owner destroyed in our attacks while it lived
    first_taken: bool = False            # the original target ours at some point
    war_seen: bool = False               # at war with the owner at some turn of its life
    war_over: bool = False               # ... and then a treaty (cease-fire, peace, alliance) with them
    orders: int = 0                      # attackers/transports ordered in our yards for it
    bought: int = 0                      # ... and of them bought, for `gold`
    gold: int = 0
    units: frozenset[int] = frozenset()  # every unit ever tagged to it (an attacker or escort sent its way)
    tagged_turns: int = 0                # turns with a unit tagged to it
    struck: bool = False                 # H194: it reached its strike (the assault phase) at some turn of its life

    def consumed(self) -> bool:
        """Whether it ever took anything: a build or purchase made for it, or a unit sent its way. A campaign that took
        nothing was a proposal ranked below what the yards and units went to (the user, 2026-11-10): not counted as
        begun when its outcome is judged."""
        return self.orders > 0 or self.bought > 0 or bool(self.units)

    def outcome(self) -> Outcome:
        if self.first_taken:
            return Outcome.TARGET
        if self.cities_taken > 0 or self.kills >= MEANINGFUL_KILLS or self.war_over:
            return Outcome.MEANINGFUL
        return Outcome.NOTHING

    def fields(self) -> dict[str, object]:
        """The typed fields its ending is logged with."""
        return {"outcome": self.outcome().value, "owner": self.owner, "first_target": self.first_target,
                "first_name": self.first_name, "retargets": self.retargets, "cities_taken": self.cities_taken,
                "kills": self.kills, "war_over": self.war_over, "orders": self.orders, "bought": self.bought,
                "gold": self.gold, "units": len(self.units), "tagged_turns": self.tagged_turns,
                "consumed": self.consumed(), "struck": self.struck}


def begin(campaign: int, owner: int | None, target: Position | None, name: str, turn: int) -> Entry:
    return Entry(campaign, owner, target, name, turn, target=target)


def spent(e: Entry, ordered: int = 0, bought: int = 0, gold: int = 0) -> Entry:
    """The entry with a build ordered or bought for it."""
    return replace(e, orders=e.orders + ordered, bought=e.bought + bought, gold=e.gold + gold)


def update(e: Entry, target: Position | None, taken: Mapping[int, int], kills: Mapping[int, int], at_war: bool,
           under_treaty: bool, mine: frozenset[Position], tagged: frozenset[int] = frozenset(),
           striking: bool = False) -> Entry:
    """The entry after a turn: `taken` and `kills` are counted by the owner they were taken from; `mine` our cities;
    `tagged` the units sent its way this turn; `striking` whether it stands in its strike this turn."""
    retargets = e.retargets + (target is not None and e.target is not None and target != e.target)
    owner = e.owner
    return replace(e, target=target if target is not None else e.target, retargets=retargets,
                   cities_taken=e.cities_taken + (taken.get(owner, 0) if owner is not None else 0),
                   kills=e.kills + (kills.get(owner, 0) if owner is not None else 0),
                   first_taken=e.first_taken or (e.first_target is not None and e.first_target in mine),
                   war_seen=e.war_seen or at_war,
                   war_over=e.war_over or ((e.war_seen or at_war) and not at_war and under_treaty),
                   units=e.units | tagged, tagged_turns=e.tagged_turns + bool(tagged), struck=e.struck or striking)


@dataclass(frozen=True)
class Closed:
    """H194: one ended campaign as a later begin reads it - its kind, whether it ever struck, and what it consumed in
    shields (the yards' builds ordered for it, the gold of those bought at its shield worth)."""
    kind: str
    struck: bool
    spend: float


def spend_of(e: Entry, price: float, gold_per_shield: float) -> float:
    """What a campaign consumed, in shields: its attackers ordered at `price` each, the bought ones at their gold
    instead (`gold_per_shield`: what the broker reckons a shield of a build is worth in gold)."""
    built = max(0, e.orders - e.bought)
    return built * max(0.0, price) + max(0, e.gold) / max(1e-9, gold_per_shield)


def closed(history: "tuple[Closed, ...]", c: Closed) -> "tuple[Closed, ...]":
    """The record with `c` added: the last HISTORY of each kind kept."""
    out = (*history, c)
    same = [i for i, x in enumerate(out) if x.kind == c.kind]
    drop = set(same[:-HISTORY]) if len(same) > HISTORY else set()
    return tuple(x for i, x in enumerate(out) if i not in drop)


@dataclass(frozen=True)
class BeginCost:
    """H194: what a begin of a kind is expected to throw away, by the seat's own record: the share of the campaigns
    of the kind that ended without striking, times the median a non-striker consumed."""
    ended: int                           # the campaigns of the kind in the record
    unstruck_share: float
    median_spend: float                  # over the non-strikers (0 where every one struck)
    unstruck: int = 0                    # the non-strikers the median is read over

    @property
    def expected(self) -> float:
        return self.unstruck_share * self.median_spend

    def expected_or(self, guess: float) -> float:
        """`expected`, the median spend standing only once HISTORY_LEAST non-strikers have ended - before that the
        unstruck share times `guess`, what the begin's own force would cost: pass 200, t200p002b's record of one
        unstruck conquest that had spent nothing let every begin through at a hurdle of 0."""
        return self.unstruck_share * (self.median_spend if self.unstruck >= HISTORY_LEAST else guess)


def begin_cost(history: "tuple[Closed, ...]", kind: str) -> BeginCost | None:
    """The seat's record for a begin of `kind`, None while fewer than HISTORY_LEAST of the kind have ended."""
    same = [x for x in history if x.kind == kind][-HISTORY:]
    if len(same) < HISTORY_LEAST:
        return None
    unstruck = sorted(x.spend for x in same if not x.struck)
    median = 0.0
    if unstruck:
        n = len(unstruck)
        median = unstruck[n // 2] if n % 2 else (unstruck[n // 2 - 1] + unstruck[n // 2]) / 2
    return BeginCost(len(same), len(unstruck) / len(same), median, len(unstruck))


class Fate(Enum):
    """What became of an attacker of a dropped campaign."""
    RETAGGED = "retagged"        # an attacker or escort of another campaign
    GUARD = "guard"              # a garrison, picket, station or intercept
    RETIRED = "retired"          # sent to be disbanded or joined to a city (or gone while on its way)
    LOST = "lost"                # gone otherwise: killed, or disbanded by the game
    IDLE = "idle"                # no task, or holding where it stands
    OTHER = "other"              # any other task (ferry, explore ...)


DECISIVE = (Fate.RETAGGED, Fate.RETIRED, Fate.LOST)   # a unit's fate is settled at the first of these


@dataclass(frozen=True)
class Watch:
    """A dropped campaign's attackers, followed for WATCH_TURNS."""
    campaign: int
    turn: int
    units: tuple[int, ...]
    builds_turned: float
    walks: float
    fates: Mapping[int, Fate] = field(default_factory=dict)
    retagged_to: Mapping[int, int] = field(default_factory=dict)   # unit → the campaign it went to

    def due(self, turn: int) -> bool:
        return turn - self.turn >= WATCH_TURNS or all(self.fates.get(u) in DECISIVE for u in self.units)

    def counts(self) -> dict[str, int]:
        out = {f.value: 0 for f in Fate}
        for u in self.units:
            out[self.fates.get(u, Fate.IDLE).value] += 1
        return out


def fate_of(alive: bool, task: str | None, retiring: bool) -> Fate:
    """One unit's state this turn: `task` its assignment's kind (operations.TaskKind's value), `retiring` whether its
    last task was RETIRE."""
    if not alive:
        return Fate.RETIRED if retiring else Fate.LOST
    if task in ("attack", "escort"):
        return Fate.RETAGGED
    if task in ("garrison", "picket", "station", "intercept", "sortie"):
        return Fate.GUARD
    if task == "retire":
        return Fate.RETIRED
    if task is None or task == "hold":
        return Fate.IDLE
    return Fate.OTHER


def watch_turn(w: Watch, states: Mapping[int, Fate], to: Mapping[int, int]) -> Watch:
    """The watch after a turn: a settled fate kept, the others replaced by this turn's state."""
    fates = dict(w.fates)
    retagged = dict(w.retagged_to)
    for u in w.units:
        if fates.get(u) in DECISIVE:
            continue
        if u in states:
            fates[u] = states[u]
            if states[u] is Fate.RETAGGED and u in to:
                retagged[u] = to[u]
    return replace(w, fates=fates, retagged_to=retagged)
