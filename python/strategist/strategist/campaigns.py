"""Campaigns: one record for every long plan of the realm, in one format so that each can be weighed against the others.

A campaign is a goal held over many turns - take a people's capital before its spaceship lands, take a city on a
continent, land a ship first - with what it has tagged to it (units, builds, transport legs), its current refinement
of the goal (the target), the phase it is in and, each turn, its reckoning: what it is worth, the odds of the one
estimate its strike is timed by, what completing it still costs and what dropping it now would lose. The design is
`notes/campaigns-design.md`; this module is its common format, pure and frozen.

The kinds differ in their doctrine (`DOCTRINES`): the thresholds and rules a kind begins and keeps by, whether a war
it begins is weighed, and where its bid for the realm's resources saturates. Doctrines never differ in facts: every
kind reckons with the same estimators (strike.simulate, operation.decide, Belief.travel, berserk.capital_of ...).

Changes of plan are events (`Event`), logged with the account they were made on - the reckoning before and the
target before and after - so that each can later be scored good or bad by what followed (a refined target struck
within its estimate counts good; change after change with no strike counts bad; design section 13).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum

from civ2bot.rulebook import Buildable, People
from civ2bot.world import Position
from .berserk import BEGIN_ODDS, CapitalBy
from .berserk import SATURATION_ODDS as BERSERK_SATURATION
from .campaign import Campaign as Operation
from .campaign import Stage
from .ferry import Ferry
from .knowledge import Role
from .operation import DISCOUNT


class Kind(Enum):
    """What a campaign is for."""
    CONQUEST = "conquest"            # a people's part of a continent, city by city
    COUNTER = "counter"              # a city of ours retaken, or the people that took it crippled
    SNEAK = "sneak"                  # a conquest against a treaty partner, its treaty's break timed
    BEACHHEAD = "beachhead"          # a base city on another continent, bought, incited or stormed
    BERSERK = "berserk"              # a rival's spaceship destroyed: its capital taken before the landing
    SPACE = "space"                  # our own ship landed first
    COLONY = "colony"                # free land on another continent settled
    EMBASSY = "embassy"              # an embassy with a people
    DEFENCE = "defence"              # a threat to our cities met and broken in the field, not waited for behind walls


class Phase(Enum):
    """Where a campaign stands. Phases move by the reckoning, not by shares of a force."""
    PREPARE = "prepare"              # nothing tagged yet: builds ordered
    GATHER = "gather"                # the force collects at its staging city or port
    TRANSIT = "transit"              # the force at sea, or on its way to the port it sails from
    STAND = "stand"                  # waiting on safe ground near a target that is only a guess
    CLOSE = "close"                  # closing in on a sure target
    STRIKE = "strike"                # the assault
    HOLD = "hold"                    # the target taken, held
    DONE = "done"                    # ended: completed or dropped


class Option(Enum):
    """What the force does on arrival: the best of these by expected value, each turn in CLOSE and STRIKE."""
    ASSAULT = "assault"
    INCITE = "incite"
    SABOTAGE_WALLS = "sabotage walls"
    ESTABLISH_EMBASSY = "establish embassy"
    STEAL = "steal"
    FOUND = "found"
    LAUNCH = "launch"


class Event(Enum):
    """A change in a campaign's life, logged with its account."""
    PROPOSED = "proposed"            # a candidate reckoned and not (yet) begun
    BEGUN = "begun"
    REFINED = "refined"              # the target replaced inside the same goal: the id, units and builds kept
    PHASE = "phase"
    DROPPED = "dropped"              # ended before its goal: the account says what continuing was worth against dropping
    DONE = "done"                    # its goal reached (or gone: the target destroyed)


class Ending(Enum):
    """How a campaign ended."""
    TAKEN = "taken"                  # the target is ours
    GONE = "gone"                    # the target is no more (destroyed, or out of sight)
    DROPPED = "dropped"              # given up: worth less than what else the force could do
    STOOD_DOWN = "stood down"        # its reason went away (the rival's ship is gone, ours lands first)
    NOT_THE_CAPITAL = "not the capital"   # BERSERK: the city taken, the ship still standing


@dataclass(frozen=True)
class Goal:
    """What a campaign is for, fuzzy and stable for its life: a people's part of a continent, a people's ship."""
    kind: Kind
    owner: int | None                # whose cities; None: free land
    continent: int | None = None     # the continent the goal lies on, where it names one
    people: People | None = None     # BERSERK: whose ship
    text: str = ""                   # the goal in words, for the log

    def __str__(self) -> str:
        return self.text or self.kind.value


@dataclass(frozen=True)
class Target:
    """The goal's current refinement, replaced as better word comes - never the goal itself."""
    position: Position
    name: str
    since: int                       # the turn it became the target
    basis: CapitalBy | None = None   # BERSERK: what the capital guess rests on; None: chosen by the campaign's plan
    via: tuple[Position, ...] = ()   # cities on the way, taken first

    @property
    def sure(self) -> bool:
        """Sure enough to march on, not only to wait near (a capital guessed by size alone is not)."""
        return self.basis is None or self.basis.sure

    def __str__(self) -> str:
        return f"{self.name} {self.position}" + (f" ({self.basis.value})" if self.basis is not None else "")


@dataclass(frozen=True)
class Tagged:
    """A unit tagged to a campaign, and the role it serves in it."""
    uid: int
    role: Role
    since: int = -1                  # the turn it was tagged to the campaign, -1: not known (the campaign's start)


@dataclass(frozen=True)
class Leg:
    """A step of a campaign's logistics: build, walk, load, sail, land - a ferry's machine as its executor."""
    kind: str
    site: Position
    ship: int | None
    units: frozenset[int]
    eta: int
    ferry: Ferry | None = None


@dataclass(frozen=True)
class Order:
    """A unit in production tagged to a campaign."""
    city: Position
    item: Buildable
    role: Role
    due: int


@dataclass(frozen=True)
class Reckoning:
    """A campaign's numbers this turn, in shields: what completing it is worth, the odds of the one estimate its
    strike is timed by, what completing still costs and what dropping now would lose beyond what is already spent."""
    worth: float                     # W: what the goal is worth now (BERSERK: the realm it saves)
    odds: float                      # P: the chance the best strike takes the target
    to_complete: float               # the fighting's losses, the force's upkeep for the turns to the strike, builds left
    to_drop: float                   # builds turned (the switch loss), walks wasted, a war begun that outlives it
    strike_in: int                   # turns to the best strike
    deadline: int | None = None      # turns left before the goal is lost (BERSERK: the rival's landing)
    option: Option = Option.ASSAULT  # the best action on arrival
    force: int = 0                   # attackers in the best strike
    wanted: int = 0                  # attackers its bid saturates at (BERSERK: the force for SATURATION_ODDS)
    fielded_odds: float | None = None  # a conquest's odds over the attackers assigned alone (timing_for), beside P

    @property
    def ev(self) -> float:
        """What continuing is worth: the goal at its odds, discounted to the strike, less what completing costs."""
        return self.worth * self.odds * DISCOUNT ** max(0, self.strike_in) - self.to_complete

    @property
    def stake(self) -> float:
        """What the strike is made for: the goal at its odds (BERSERK's go-ahead is at least this)."""
        return self.worth * self.odds


@dataclass(frozen=True)
class Campaign:
    """One long plan of the realm."""
    id: int
    goal: Goal
    target: Target | None
    phase: Phase
    phase_turn: int                  # the turn it entered its phase
    started: int
    units: tuple[Tagged, ...] = ()
    orders: tuple[Order, ...] = ()
    legs: tuple[Leg, ...] = ()
    reckoning: Reckoning | None = None
    treaty: str | None = None        # the treaty plan: why a break waits, or that it goes ahead
    fought_through: frozenset[int] = frozenset()   # powers whose units and zones in the way are fought at peace too
    resistance: float = 0.0          # what the fighting has taught beyond the target's size (campaign.learn)
    due_year: int | None = None      # BERSERK: the year the rival's ship is expected to land
    due_earliest: int | None = None  # BERSERK: the soonest year it could land, where only expected (Launch.earliest)
    operation: Operation | None = None   # the executor's shape of the plan (staging, siege, stage: campaign.py)
    promised: int | None = None      # H114: the turn its first reckoning with a force timed the strike by

    @property
    def kind(self) -> Kind:
        return self.goal.kind

    @property
    def unit_ids(self) -> frozenset[int]:
        return frozenset(t.uid for t in self.units)

    def tagged(self, role: Role) -> int:
        """How many of its units serve in `role`."""
        return sum(1 for t in self.units if t.role is role)

    @property
    def doctrine(self) -> "Doctrine":
        return DOCTRINES[self.goal.kind]

    def __str__(self) -> str:
        return f"#{self.id} {self.goal.kind.value} {self.target or self.goal}"


# --- doctrines --------------------------------------------------------------------------------------------------

BERSERK_BEGIN_ODDS = BEGIN_ODDS       # the chance of destroying the rival's ship a last resort begins at (the user,
                                     # 2026-10-26: about a third)
SATURATION_ODDS = BERSERK_SATURATION # BERSERK's bid for units, builds and gold stops growing at the force that gives
                                     # this chance: beyond it the realm's resources are free for other campaigns


def _ev_positive(r: Reckoning) -> bool:
    return r.ev > 0.0


def _worth_keeping(r: Reckoning) -> bool:
    # continuing against dropping, future terms only: what dropping loses beyond the sunk costs counts for continuing
    return r.ev + r.to_drop > 0.0


def _berserk_begins(r: Reckoning) -> bool:
    return r.odds >= BERSERK_BEGIN_ODDS


def _berserk_keeps(r: Reckoning) -> bool:
    return r.odds > 0.0              # it stops for nothing but the loss of every chance


@dataclass(frozen=True)
class Doctrine:
    """How a kind of campaign begins, keeps and bids - thresholds and rules, never facts of its own."""
    begins: Callable[[Reckoning], bool]
    keeps: Callable[[Reckoning], bool]
    war_weighed: bool = True         # whether the war its strike begins is a cost in its reckoning
    saturation: float | None = None  # the odds beyond which its bid for more force stops growing; None: by its EV


DOCTRINES: Mapping[Kind, Doctrine] = {
    **{k: Doctrine(_ev_positive, _worth_keeping) for k in Kind},
    # the last resort: begun on its odds of destroying the ship, under the gate a rival lands first (berserk.py);
    # kept while any chance is left; its war never weighed - a treaty with the target only times the strike
    Kind.BERSERK: Doctrine(_berserk_begins, _berserk_keeps, war_weighed=False, saturation=SATURATION_ODDS),
}


def senate_breaks(running: Iterable[Reckoning], turns: float) -> float:
    """H67 (e): what a senate costs a turn the campaigns already running - each one it forces to end loses what
    keeping it is worth over dropping it now (its EV and the drop's toll, as `_worth_keeping` reckons), on the scale
    its reckoning is made on (a rival city's victory share under bloodlust), never brought to the realm's: the
    captures are lost whatever the governments' scale. Over the `turns` a campaign is counted to take, as the
    polity's `war`. h253a (t399) revolted to a republic with its sneak on Wounded Knee three turns off the strike
    (W 10552 x P 0.84, to complete 4707, to drop 2521: ~296 a turn) for "war 19" - the share divided by the weight."""
    if turns <= 0:
        return 0.0
    return sum(max(0.0, r.ev + r.to_drop) for r in running) / turns


# --- the old shapes, read as campaigns (the adapter's pure part) ------------------------------------------------

def phase_of(op: Operation, tagged: int, sure: bool = True) -> Phase:
    """The phase of a plan still in the executor's shape (campaign.Stage): PREPARE before any unit is tagged, the
    march across the sea TRANSIT, a march on a guessed target STAND, the assault STRIKE."""
    if op.stage is Stage.GATHER:
        return Phase.GATHER if tagged else Phase.PREPARE
    if op.stage is Stage.ASSAULT:
        return Phase.STRIKE
    if not sure:
        return Phase.STAND
    return Phase.TRANSIT if op.overseas and op.rally_point() == op.staging else Phase.CLOSE


def kind_of(op: Operation, at_war: bool, under_treaty: bool, posture_conquer: bool) -> Kind:
    """The kind a campaign in the old slot is: a counter-offensive outside the posture of conquest, a sneak attack
    against a treaty partner, else a conquest."""
    if not posture_conquer and at_war:
        return Kind.COUNTER
    if under_treaty and not at_war:
        return Kind.SNEAK
    return Kind.CONQUEST


def next_id(campaigns: Mapping[int, Campaign], given: int) -> int:
    """The next free id: never one in use, never one given before."""
    return max([given, *[c + 1 for c in campaigns]])


@dataclass(frozen=True)
class Change:
    """An event in a campaign's life, with what it was decided on (the account)."""
    event: Event
    campaign: Campaign
    text: str
    account: Mapping[str, object] = field(default_factory=dict)


def changes(before: Campaign | None, after: Campaign, turn: int) -> list[Change]:
    """The events between two readings of one campaign: begun, refined (with the target before and the reckoning it
    was decided on, and the strike expected - what the later scoring compares against), a phase moved."""
    out: list[Change] = []
    if before is None:
        out.append(Change(Event.BEGUN, after, f"{after.goal} against {after.target}" if after.target else str(after.goal),
                          account=_account(after.reckoning, turn)))
        return out
    if before.target is not None and after.target is not None and before.target.position != after.target.position:
        account = {**_account(before.reckoning, turn), "from_target": before.target.position,
                   "from_name": before.target.name, "to_target": after.target.position, "to_name": after.target.name,
                   "basis": after.target.basis.value if after.target.basis else None,
                   "via": len(after.target.via)}
        if after.reckoning is not None:
            account["strike_in_after"] = after.reckoning.strike_in
            account["expect_strike_by"] = turn + after.reckoning.strike_in
        out.append(Change(Event.REFINED, after, f"from {before.target} to {after.target}", account=account))
    if before.phase is not after.phase:
        out.append(Change(Event.PHASE, after, f"{before.phase.value} → {after.phase.value}"))
    return out


def ended(c: Campaign, how: Ending, turn: int, why: str = "", others: float = 0.0) -> Change:
    """The event that ends a campaign: DONE where its goal was reached or is gone, DROPPED otherwise - with the
    account: what continuing was worth (ev), what dropping lost (to_drop), what the units had to do elsewhere
    (`others`), its age and the reason."""
    event = Event.DONE if how in (Ending.TAKEN, Ending.GONE) else Event.DROPPED
    account = {**_account(c.reckoning, turn), "ending": how.value, "age": turn - c.started,
               "others": round(others), "why": why}
    return Change(event, c, f"{how.value}" + (f": {why}" if why else ""), account=account)


def _account(r: Reckoning | None, turn: int) -> dict[str, object]:
    if r is None:
        return {"reckoned": False}
    return {"worth": round(r.worth), "odds": round(r.odds, 3), "ev": round(r.ev), "to_complete": round(r.to_complete),
            "to_drop": round(r.to_drop), "strike_in": r.strike_in, "deadline": r.deadline,
            "expect_strike_by": turn + r.strike_in, "force": r.force}


def line(c: Campaign, lost: int = 0) -> str:
    """The campaign's OPERATION line: its kind, target, phase and reckoning, its force and its treaty plan; `lost` the
    units tagged to it at its last line that are gone since (`lost_since`)."""
    r = c.reckoning
    head = f"CAMPAIGN #{c.id} {c.goal.kind.value} {c.target or c.goal} {c.phase.value}"
    if r is None:
        numbers = "not reckoned"
    else:
        due = f"/{r.deadline}" if r.deadline is not None else ""
        strike = f"strike in {r.strike_in}{due} with {r.force}" if r.force else f"no force on its way{due and ' (' + due[1:] + ' left)'}"
        numbers = (f"ev {r.ev:.0f} = W {r.worth:.0f} x P {r.odds:.2f} - C {r.to_complete:.0f}; drop {r.to_drop:.0f}; "
                   + strike + (f" (wanted {r.wanted})" if r.wanted else ""))
    force = f"{c.tagged(Role.ATTACKER)} attackers" + (f", {len(c.units) - c.tagged(Role.ATTACKER)} others"
                                                         if len(c.units) > c.tagged(Role.ATTACKER) else "")
    return f"{head}: {numbers}; tagged {force}" + (f" ({lost} lost since the last line)" if lost else "") \
        + (f"; treaty {c.treaty}" if c.treaty else "") \
        + (f"; fights through {len(c.fought_through)}" if c.fought_through else "")


def lost_since(before: frozenset[int], alive: frozenset[int]) -> int:
    """The units tagged to a campaign at its last line that are not among ours now: its force's own losses, read by
    unit id (LS: b1074 s1 Zimbabwe t241-254, a stalled campaign kept while its stacks were killed - the game's
    MULTIPLELOSE/CASUALTIES notices give counts only). A low reading where the game hands a dead unit's id to a unit
    built the same turn; a unit disbanded or upgraded away counts too."""
    return len(before - alive)


def fields_of(c: Campaign, lost: int = 0) -> dict[str, object]:
    """The OPERATION line's typed fields (`lost`: as for `line`)."""
    r = c.reckoning
    return {"campaign": c.id, "kind": c.goal.kind.value, "phase": c.phase.value,
            "target": c.target.position if c.target else None, "city": c.target.name if c.target else None,
            "worth": round(r.worth) if r else None, "odds": round(r.odds, 3) if r else None,
            "ev": round(r.ev) if r else None, "to_complete": round(r.to_complete) if r else None,
            "to_drop": round(r.to_drop) if r else None, "strike_in": r.strike_in if r else None,
            "deadline": r.deadline if r else None, "force": r.force if r else None,
            "wanted": r.wanted if r else None, "tagged": len(c.units), "tagged_lost": lost, "treaty": c.treaty,
            "fielded_odds": round(r.fielded_odds, 3) if r is not None and r.fielded_odds is not None else None}
