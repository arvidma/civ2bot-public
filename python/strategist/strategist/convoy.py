"""The convoy: a warship that sails stacked with a war ferry's ship and defends the stack (bot.conduct_convoys).

On the sea a stack defends with the unit the attacker is least likely to beat, and where it loses every unit on the
tile dies with it (civilopedia.best_defender, whole_stack_dies: only a city or a fortress spares the rest). A Transport
(defence 3) alone meets a Destroyer (attack 4) or an AEGIS Cruiser (attack 8) at even odds or worse; the same ship
stacked with a warship of defence 8-12 is met by that warship instead. The escort is priced in the same terms as the
crossing's loss (ferry.sea_keep): what the lift keeps alone, the share of that loss the escort leaves - the game's
combat odds of the hostile ships and aircraft seen near the crossing against the stack's best defender, the escort
lost with the stack where it loses - and the escort's own cost and keep.

Pure: `raiders` reads who threatens a crossing, `sunk_chance` and `escort_ratio` the odds, `offer` what an escort of
one kind is worth there, `best_offer` which kind a city should build (the reckoning chooses: an AEGIS Cruiser against
aircraft and missiles, a Battleship or a Destroyer where they net more).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

from civ2bot.civilopedia import fight
from civ2bot.rulebook import Ability, Domain
from civ2bot.world import Position, Terrain, UnitOrders
from . import air
from .belief import Belief
from .knowledge import Role, UnitStats

RAIDER_REACH = 6                     # tiles from a crossing (its ends and its middle) a hostile ship or aircraft counts at
RAIDER_TURNS = 10                    # ... seen within these turns, faded RAIDER_FADE a turn
RAIDER_FADE = 0.9
ESCORT_SERVICE = 15                  # turns an escort's keep is charged for (a shield a turn): the lifts of a campaign
JOIN_TURNS = 3                       # a warship further than this many turns from a war ferry's ship is not its escort
CUT_REACH = 4                        # tiles from a crossing's start an escort under way counts for (Belief.convoyed)
ESCORT_DUE = 4                       # a war ferry holds in its port only for an escort due within these turns ...
HOLD_MAX = 6                         # ... and for at most these turns in all (then it sails with what it has)
KIND_MARGIN = 0.25                   # a crossing's escort kind changes only for one netting this share more (the yards
                                     # on the old kind keep their purpose and box: h600a's Rusucurru want went Battleship,
                                     # AEGIS, Battleship t410-412 and the yards turned to Howitzers and Engineers)


@dataclass(frozen=True)
class Raider:
    """A hostile armed ship or aircraft that threatens a crossing: its kind and how much it counts (hostility, the
    turns since it was seen)."""
    stats: UnitStats
    weight: float


@dataclass(frozen=True)
class EscortOffer:
    """What one escort of `kind` is worth for a crossing: the cargo and ship saved over the lifts, less the escort lost
    with the stack where it loses, less its keep - in shield equivalents."""
    kind: UnitStats
    worth: float                     # the net: saved - lost - keep
    saved: float                     # (cargo + ship) x the loss alone x (1 - the share left) x lifts
    lost: float                      # the escort's own cost x the loss with it x lifts
    keep: float                      # ESCORT_SERVICE turns of a shield's upkeep
    loss: float                      # the crossing's loss alone (1 - ferry.sea_keep)
    ratio: float                     # the share of that loss an escorted lift still suffers (slower escorts sail longer)
    struck: float = 0.0              # the chance of a nuclear strike on the stack over the crossing (crossing_strike)

    def __str__(self) -> str:
        return (f"{self.kind.name}: worth {self.worth:.0f} (saves {self.saved:.0f}, lost with the stack {self.lost:.0f}, "
                f"keep {self.keep:.0f}; loss alone {self.loss:.2f}, escorted x{self.ratio:.2f}"
                + (f", nuclear {self.struck:.2f}" if self.struck > 0.0 else "") + ")")


def is_warship(stats: UnitStats) -> bool:
    """A ship that fights and carries nobody: an escort can be one (not a Transport, not a trireme bound to the coast)."""
    return stats.role is Role.SHIP and stats.domain is Domain.SEA and stats.attack > 0 and stats.defense > 0 \
        and stats.hold == 0 and Ability.STAYS_NEAR_LAND not in stats.abilities


def raiders(belief: Belief, start: Position, end: Position) -> tuple[Raider, ...]:
    """The hostile armed ships and aircraft seen within RAIDER_REACH tiles of the crossing from `start` to `end` (the
    points of its straight line, `route`) in the last RAIDER_TURNS turns, each weighted by its owner's hostility, faded RAIDER_FADE a
    turn. Where none was seen there but ships of ours were sunk near it (a submarine, an aircraft from out of sight),
    the hostile ships and aircraft seen anywhere in those turns stand for what the enemy sails."""
    way = route(belief, start, end)
    near: list[Raider] = []
    anywhere: list[Raider] = []
    for s in belief.sightings:
        stats = belief.knowledge.unit(s.kind)
        age = belief.turn - s.seen_turn
        if stats is None or stats.attack <= 0 or stats.domain is Domain.GROUND or age > RAIDER_TURNS:
            continue
        hostile = belief.hostility(s.owner)
        if hostile <= 0:
            continue
        r = Raider(stats, hostile * RAIDER_FADE ** age)
        anywhere.append(r)
        if min(belief.distance(s.position, p) for p in way) <= RAIDER_REACH:
            near.append(r)
    if near:
        return tuple(near)
    return tuple(anywhere) if belief.sunk_near(start, end) else ()


def route(belief: Belief, start: Position, end: Position) -> tuple[Position, ...]:
    """Points of the straight line from `start` to `end`, RAIDER_REACH tiles apart, both ends included: a crossing of
    forty tiles is watched along its length, not at its ends and middle only."""
    d = belief.distance(start, end)
    steps = max(1, -(-d // RAIDER_REACH))
    dx = end.x - start.x
    if belief.wrap and abs(dx) > belief.wrap // 2:
        dx -= belief.wrap if dx > 0 else -belief.wrap
    out = []
    for i in range(steps + 1):
        x, y = round(start.x + dx * i / steps), round(start.y + (end.y - start.y) * i / steps)
        if (x + y) % 2:
            x += 1
        out.append(Position(x % belief.wrap if belief.wrap else x, y))
    return tuple(out)


def route_loss(belief: Belief, start: Position, end: Position, raiders_: Sequence[Raider]) -> float:
    """What a lone lift loses on the crossing: the raiders seen along it (`raiders`, each its attack x weight, at
    ferry.SEA_RISK a point, as ferry.sea_keep weighs the warships near a crossing's ends and middle) and the ships of
    ours sunk near it lately (Belief.sunk_keep) - the larger of that and 1 - ferry.sea_keep."""
    from .ferry import SEA_RISK, sea_keep
    afloat = sum(r.stats.attack * r.weight for r in raiders_)
    seen = 1.0 / (1.0 + SEA_RISK * afloat)
    return max(1.0 - seen * belief.sunk_keep(start, end), 1.0 - sea_keep(belief, start, end))


def crossing_strike(belief: Belief, start: Position, end: Position, turns: float) -> float:
    """The chance a nuclear strike lands on a stack crossing from `start` to `end` over `turns` at sea: 1 - e^-(rate x
    turns), the rate air.route_strike_rate along the crossing's points (`route`) - the strikes go for a stack at sea
    as for one in port (h602d #591 and its AEGIS escort, gone at (100,82) t440 with nothing hostile seen near). An
    escort does not shield the stack from it and dies with it."""
    if not belief.nuclear_used and not belief.nuclear_armed:
        return 0.0
    return 1.0 - math.exp(-air.route_strike_rate(belief, route(belief, start, end)) * max(0.0, turns))


def sunk_chance(defenders: Sequence[UnitStats], raiders_: Iterable[Raider]) -> float:
    """The chance an attack by one of `raiders_` (weighted) sinks a stack of `defenders` at sea: the game sends the
    defender the attacker is least likely to beat, and where it loses the whole stack dies. 0.0 where nobody attacks."""
    total = weight = 0.0
    for r in raiders_:
        odds = min((fight(r.stats.kind, d.kind, Terrain.OCEAN) for d in defenders), default=1.0)
        total += r.weight * odds
        weight += r.weight
    return total / weight if weight > 0 else 0.0


def escort_ratio(ship: UnitStats, escort: UnitStats, raiders_: Sequence[Raider]) -> float:
    """The share of a lone ship's loss the ship stacked with `escort` still suffers: the stack's odds against the
    raiders over the ship's alone, times the longer crossing where the escort is slower (the stack sails at its pace:
    the turns at sea are the exposure). 1.0 where nothing is known to attack."""
    alone = sunk_chance([ship], raiders_)
    if alone <= 0.0:
        return 1.0
    slower = max(1.0, ship.moves / max(1, escort.moves))
    return min(1.0, sunk_chance([ship, escort], raiders_) / alone * slower)


def offer(kind: UnitStats, ship: UnitStats, cargo: float, loss: float, raiders_: Sequence[Raider], lifts: int,
          shields: float, struck: float = 0.0) -> EscortOffer:
    """What one escort of `kind` is worth for a crossing whose lifts lose `loss` each alone (1 - ferry.sea_keep):
    (cargo + the ship) x loss x (1 - ratio) saved a lift, the escort's own cost x loss x ratio lost with the stack a
    lift, over `lifts`, less ESCORT_SERVICE turns of a shield's keep; `shields` the worth of a shield. `struck`, the
    chance of a nuclear strike on the stack over a crossing (crossing_strike): what it takes the escort cannot save,
    and the escort is lost with the stack in it."""
    struck = max(0.0, min(1.0, struck))
    ratio = escort_ratio(ship, kind, raiders_)
    saved = (cargo + ship.cost) * (1.0 - struck) * loss * (1.0 - ratio) * lifts * shields
    lost = kind.cost * ((1.0 - struck) * loss * ratio + struck) * lifts * shields
    keep = ESCORT_SERVICE * shields
    return EscortOffer(kind, saved - lost - keep, saved, lost, keep, loss, ratio, struck)


def best_offer(kinds: Iterable[UnitStats], ship: UnitStats, cargo: float, loss: float, raiders_: Sequence[Raider],
               lifts: int, shields: float, struck: float = 0.0) -> EscortOffer | None:
    """The warship whose escort nets most over its own price (worth - cost x shields) among `kinds`, if one nets
    anything: None where no raider is known, the loss is nil, or no escort pays for itself."""
    if loss <= 0.0 or not raiders_:
        return None
    best: tuple[float, EscortOffer] | None = None
    for k in kinds:
        if not is_warship(k):
            continue
        o = offer(k, ship, cargo, loss, raiders_, lifts, shields, struck)
        net = o.worth - k.cost * shields
        if net > 0.0 and (best is None or net > best[0] or (net == best[0] and k.cost < best[1].kind.cost)):
            best = (net, o)
    return best[1] if best is not None else None


@dataclass(frozen=True)
class EscortWait:
    """Whether a loaded or loading war ferry holds in its port for an escort due in `due` turns: the cargo and ship
    saved by sailing escorted against the campaign's delay over the wait - in the worth's units."""
    due: int                         # turns until the escort stands with the ship (its build left and its sail)
    saved: float                     # (cargo + ship) x the crossing's loss x (1 - the escorted share)
    delay: float                     # (a turn's delay of the campaign (operation.delay_cost_of) + strike) x due
    struck: float = 0.0              # the part of `delay` that is the loaded stack's nuclear strikes in port (hold_strike)

    @property
    def holds(self) -> bool:
        return 0 < self.due <= ESCORT_DUE and self.saved > self.delay

    @property
    def net(self) -> float:
        """What the best of holding and sailing alone is worth over sailing alone: saved - delay where it holds."""
        if self.due <= 0:
            return self.saved
        return max(0.0, self.saved - self.delay) if self.due <= ESCORT_DUE else 0.0


def escort_saved(ship: UnitStats, cargo: float, loss: float, ratio: float, shields: float) -> float:
    """What one lift keeps by sailing escorted: (cargo + the ship) in shields x `shields` x the loss alone x the share
    the escort takes off it (1 - ratio)."""
    return (cargo + ship.cost) * shields * max(0.0, loss) * max(0.0, 1.0 - ratio)


def hold_strike(stack: float, rate: float) -> float:
    """What a turn held in port costs the loaded ship in nuclear strikes: `stack` (the ship and its riders, in the
    worth's units) x the chance of a strike on it within the turn at `rate` (air.stack_strike_rate at the port, 0
    under an SDI Defense). h603b #591 (t423-425), h603c #487 (t426-428) and h602d #591 held or sailed loaded beside
    their AEGIS escort and were gone with it the turn a nuclear use was heard of, nothing hostile seen near - units
    171 → 155, 152 → 142 (the ship, its 8 riders and the escort), 134 → 121: a stack waiting in port is what the
    strikes go for (air.stack_strike_rate), and the hold priced only the campaign's delay."""
    return max(0.0, stack) * (1.0 - math.exp(-max(0.0, rate)))


def wait_for(due: int, saved: float, delay_turn: float, strike_turn: float = 0.0) -> EscortWait:
    """The hold for an escort `due` turns off, against `delay_turn` a turn of the campaign's delay and `strike_turn`
    a turn of the loaded stack's nuclear strikes in port (hold_strike)."""
    turns = max(0, due)
    return EscortWait(due, saved, (delay_turn + max(0.0, strike_turn)) * turns, max(0.0, strike_turn) * turns)


def buy_gain(saved: float, delay_turn: float, due_built: int, due_bought: int, strike_turn: float = 0.0) -> float:
    """What buying the escort brings: the ferry's best of holding or sailing alone with it due in `due_bought` turns,
    over the same with it due in `due_built` (the yard's own pace) - one reckoning with the hold's."""
    return max(0.0, wait_for(due_bought, saved, delay_turn, strike_turn).net
               - wait_for(due_built, saved, delay_turn, strike_turn).net)


def steady_kind(previous: EscortOffer | None, best: EscortOffer) -> EscortOffer:
    """The crossing's escort kind with hysteresis: the kind wanted last stays while it still nets anything, unless the
    new best nets KIND_MARGIN more over its price (worth - cost x shields, both read at the same shield worth)."""
    if previous is None or previous.kind.kind == best.kind.kind:
        return best
    shields = best.keep / ESCORT_SERVICE if ESCORT_SERVICE else 1.0
    old = previous.worth - previous.kind.cost * shields
    new = best.worth - best.kind.cost * shields
    return previous if old > 0.0 and new <= old * (1.0 + KIND_MARGIN) else best


def convoyed_keep(keep: float, cut: float) -> float:
    """What a crossing keeps of its worth with an escort under way that leaves `cut` of its loss: 1 - (1 - keep) x cut."""
    return 1.0 - (1.0 - keep) * max(0.0, min(1.0, cut))


def lags(escort_at: Position, ship_at: Position | None, orders: UnitOrders) -> bool:
    """An escort to be woken for its ship (bot's unit loop): it stands away from where its ship is now and holds
    orders the game carries on by itself - a Go To set for the ship's tile of an earlier turn, Sleep or Fortify -
    so it would not ask, and the ship sails off without it (h601a Battleship #557, joined t427, 4 turns from ferry #535
    t428-432 while its Go To and rest ran). One without orders asks by itself; one on the ship's tile has its stack."""
    return ship_at is not None and escort_at != ship_at and orders is not UnitOrders.NONE
