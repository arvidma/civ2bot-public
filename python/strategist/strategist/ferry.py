"""The ferry: the operation that carries settlers across the sea to a site on another island - or an agent to a city
to buy there (a beachhead, bot.conduct_ferry).

Three stages. GATHER: the ship waits on a pickup tile - ocean next to a port city - and the passengers walk to the
port and step aboard (a land unit boards by moving onto the ship's tile). SAIL: the ship goes to a drop-off tile next
to the other island and unloads. LAND: the passengers step ashore; from there their ordinary tasks (settle a site on
that island) take over.

Pure: `plan()` finds a ferry worth running, `advance()` moves it to the next stage or ends it, `tasks()` tells each
unit of the ferry what to do this turn.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import Enum
from typing import Mapping, Sequence

from civ2bot.rulebook import Ability, Domain
from civ2bot.world import Improvement, Position, Terrain, Unit, UnitOrders
from .belief import Belief
from .knowledge import Role
from .operations import UNARMED, WEARY_TURNS, Leg, Task, TaskKind, Voyage

WHY_NOT: dict[int, str] = {}         # ship → why plan_to's last call found no ferry for it (said for the war)
ESCORT_FROM = 3                      # places from which a war lift carries a defender with the engines
COAST_SEARCH = 20000                 # tiles a trireme's route search looks at: the whole coast of a world of ten thousand
from .value import Weights

MAX_TURNS = 30                       # the longest way a ferry is planned for (FERRY_SLACK of it) ...
FERRY_SLACK = 0.6
STALL_TURNS = 10                     # ... and turns without coming nearer before its way is taken to be shut: no clock
                                     # otherwise - a ferry is worth what it is worth each turn, and turned to a better
                                     # target where one is worth FERRY_MARGIN more (bot.conduct_ferry)
LAND_STALL_TURNS = 3                 # turns a ship stands at its drop-off with riders still aboard before the landing
                                     # is given up and the riders planned anew: a landing takes the turn the ship
                                     # arrives; b127 s1 ferry #24's Engineers asked for the same refused step ashore
                                     # every other turn for eleven turns (t378-388) until STALL_TURNS ended it
FERRY_MARGIN = 0.25
LANDING_RISK = 0.15                  # how much each point of attack able to reach the landing next turn takes off a
                                     # ferry's worth (as 1 / (1 + this x the threat))
SEA_RISK = 0.2                       # ... and each point of a hostile warship's attack seen near the crossing
SEA_RISK_REACH = 4                   # tiles from the crossing (its ends and its middle) a warship counts at
KILLER_REACH = 8                     # tiles from a lost ship's last place a hostile warship or aircraft seen is named
KILLER_TURNS = 3                     # ... within these turns before the loss (the sinking line: what a player saw there)
SEA_DISCOUNT = 0.9                   # per turn at sea, on top of the site's own value
EXPLORE = "explore"                  # the purpose of a lift for a unit that explores for good (H132)
HOME = "home"                        # the purpose of a ferry home (`home`) ...
HOME_WORTH = 1.0                     # ... and its worth: below any mission's, so any plan for the ship takes it over


class Stage(Enum):
    GATHER = "gather"
    SAIL = "sail"
    LAND = "land"


@dataclass(frozen=True)
class ColonyReckoning:
    """What a colony ferry's site was valued at (bot.colony_targets), for the line that weighs it against another
    mission for the same ship: the yield a turn of the sites its settlers found (`per_turn`, `sites` of them), the
    clock it is reckoned on (`discount`, `horizon`: the settle offer's site_clock), the young realm's `premium`, and
    the present `worth` that results - before the ferry's own walk, crossing and landing (plan_to). `others`: the
    sites beside it the yield counts, which the ferry going there claims with its own (Ferry.counted)."""
    per_turn: float
    sites: int
    discount: float
    horizon: float
    premium: float
    worth: float
    others: tuple[Position, ...] = ()


@dataclass(frozen=True)
class WarLift:
    """A war ship's part in its campaign (decision 18): what the campaign gains with this lift and not without it.
    The target's `worth` (bot.worth_of, its prizes in it) at the campaign's `odds`, times the share of the force the
    campaign wants (`wanted` attackers) that this lift of `lift` brings beyond what other ships carry or have landed
    already (`others`). Counted whole on each ship, N ships serving one campaign were each offered the whole target
    before its odds: h613c's colony ships went to war offers of 136-522 against colonies of 4-75."""
    worth: float
    odds: float
    wanted: int
    others: int
    lift: int

    @property
    def share(self) -> float:
        """The share of the campaign's force this lift brings that it still lacks: 0 where the others carry it all."""
        if self.lift <= 0:
            return 0.0
        if self.wanted <= 0:
            return 1.0                               # (no force reckoned: the lift is the force)
        return min(self.lift, max(0, self.wanted - self.others)) / self.wanted

    @property
    def gain(self) -> float:
        """The campaign's expected gain from this lift, before the voyage (plan_to prices the walk and the crossing)."""
        return self.worth * self.odds * self.share

    @property
    def factor(self) -> float:
        """What the lift's offer keeps of the target's whole worth: the odds times the share."""
        return self.odds * self.share


@dataclass(frozen=True)
class Ferry:
    ship: int
    passengers: frozenset[int]
    port: Position                   # our coastal city the passengers board from
    pickup: Position                 # ocean next to the port, where the ship waits
    dropoff: Position                # ocean next to the other island
    landing: Position                # the land tile next to the drop-off the passengers step onto
    site: Position                   # where the passengers are headed: a site, a city to buy, a city to besiege
    stage: Stage
    started_turn: int
    purpose: str = "colony"          # colony, beachhead, war: how the bot values it again each turn
    value: float = 0.0               # what it was worth as last valued
    closest: float = 1e9             # the nearest its way has come to the next stage (the stall guard) ...
    stalled: int = 0                 # ... and the turns since it came nearer
    planned_turn: int = -1           # the turn it was planned (started_turn is the stage's): S3's turns to the landing
    held: bool = False               # a war ferry gathering that holds in its port this turn for an escort due soon
                                     # (bot.conduct_convoys, convoy.wait_for): the ship waits in the city, not the pickup
    held_turns: int = 0              # ... and the turns it has held so far (convoy.HOLD_MAX)
    counted: frozenset[Position] = frozenset()   # a colony's other sites its worth counts (ColonyReckoning.others):
                                     # claimed with its site (bot.colony_targets) - another ferry taking one of them
                                     # halved its worth the next turn and turned it at sea (b121 s1 t162-t185)

    def ended(self, turn: int) -> str:
        """How a ferry that is over went, for its last line (S3's metric): landed, or given up at its stage."""
        how = "landed" if self.stage is Stage.LAND else f"given up at {self.stage.value}"
        age = f" after {turn - self.planned_turn} turns" if self.planned_turn >= 0 else ""
        return f"{self.purpose}, {how}{age}"

    def __str__(self) -> str:
        return f"ferry #{self.ship} {self.port} → {self.site} ({self.stage.value}, {len(self.passengers)} aboard/boarding)"


def risk(belief: Belief, start: Position, dropoff: Position, landing: Position) -> float:
    """What a crossing keeps of its worth for its dangers: the attack able to reach the landing tile next turn, and the
    hostile warships seen near the crossing - at its ends and its middle, faded with the turns since - each taking
    its share (LANDING_RISK, SEA_RISK). Valued again each turn, so a ship seen on the way, or troops on the shore,
    turn the ferry to another landing or another target. H101: and the ships of ours sunk near it lately
    (Belief.sunk_keep), which the warships seen miss - the one that sank them is seldom in sight."""
    ashore = belief.threat(landing, horizon=1)
    return 1.0 / (1.0 + LANDING_RISK * ashore) * sea_keep(belief, start, dropoff)


def sea_keep(belief: Belief, start: Position, end: Position) -> float:
    """What a voyage from `start` to `end` keeps of its worth for the hostile warships seen near it - at its ends and
    its middle, faded with the turns since (SEA_RISK) - and the ships of ours sunk near it lately (Belief.sunk_keep)."""
    mid = Position((start.x + end.x) // 2, (start.y + end.y) // 2)
    afloat = 0.0
    for s in belief.sightings:
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.role is not Role.SHIP or stats.attack <= 0 or belief.hostility(s.owner) <= 0:
            continue
        if min(belief.distance(s.position, p) for p in (start, mid, end)) <= SEA_RISK_REACH:
            afloat += stats.attack * belief.hostility(s.owner) * 0.9 ** (belief.turn - s.seen_turn)
    seen = 1.0 - (1.0 - 1.0 / (1.0 + SEA_RISK * afloat)) * belief.convoy_cut(start)   # (an escort under way: convoy.py)
    return float(seen * belief.sunk_keep(start, end))


def crossing_stake(belief: Belief, f: Ferry, ship: Unit, shields: float) -> tuple[float, float]:
    """The chance the voyage is lost at sea as `plan_to` reckons it - the ship's empty way to the pickup, the warships and
    the sinkings by the crossing, the nuclear strikes on it - and what goes down with it, in shield equivalents: the
    riders and the ship at what they cost to build, times that chance. The voyage's value counts the chance as a share of
    its gain alone; the log says this beside it."""
    from .convoy import crossing_strike
    stats = belief.stats(ship)
    if stats is None:
        return 0.0, 0.0
    sail = belief.distance(f.pickup, f.dropoff) / max(1, stats.moves)
    alone = sea_keep(belief, ship.position, f.pickup) if ship.position != f.pickup else 1.0
    lost = 1.0 - alone * sea_keep(belief, f.pickup, f.dropoff) * (1.0 - crossing_strike(belief, f.pickup, f.dropoff, sail))
    aboard = sum(st.cost for u in belief.world.units if u.id in f.passengers and (st := belief.stats(u)) is not None)
    return lost, lost * (aboard + stats.cost) * shields


def killers_near(belief: Belief, at: Position) -> "tuple[tuple[str, str, int, int], ...]":
    """The hostile armed ships and aircraft seen within KILLER_REACH tiles of where a ship of ours was lost, in the
    last KILLER_TURNS turns - (domain, kind, distance, turns since seen), nearest first: what the player saw near the
    loss. Empty where none was in sight (a submarine or an aircraft from out of sight; program F6, the escort question:
    which arm sinks the war ferries)."""
    found: list[tuple[str, str, int, int]] = []
    for s in belief.sightings:
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.attack <= 0 or stats.domain is Domain.GROUND or belief.hostility(s.owner) <= 0:
            continue
        d, age = belief.distance(s.position, at), belief.turn - s.seen_turn
        if d <= KILLER_REACH and age <= KILLER_TURNS:
            found.append((stats.domain.value, stats.name, d, age))
    return tuple(sorted(found, key=lambda k: (k[2], k[3], k[1])))


def sunk_detour(belief: Belief, start: Position, dropoff: Position) -> float:
    """H101: a drop-off's sinkings in the tiles of the way ashore they are worth - the value falls 0.85 a tile from the
    landing to the site (`plan_to`) and by `sunk_keep` for the crossing, so a landing whose crossing keeps half its
    worth is ~4 tiles' further walk; 0.0 where no ship of ours was sunk near it (the choice as before)."""
    keep = belief.sunk_keep(start, dropoff)
    return -math.log(keep) / -math.log(0.85) if keep < 1.0 else 0.0


def _way_from(belief: Belief, landing: Position, target: Position, passengers: "Sequence[Unit]", purpose: str) -> float:
    """The cost in turns of the way from `landing` to `target` for the strongest fighter among the passengers
    (tactics.way_cost), for a war; the straight distance otherwise, or where no way is found."""
    if purpose == "war":
        from . import tactics
        fighter = max((u for u in passengers if belief.role(u) is Role.ATTACKER),
                      key=lambda u: (st.attack_value if (st := belief.stats(u)) is not None else 0.0), default=None)
        if fighter is not None:
            # (kept for the turn: each landing is asked once for every ocean tile beside it, every sea and every
            # ferry re-planned - t195p001a t469-476 spent its turns' watchdog stalls in these searches)
            def walk() -> float:
                way = tactics.way_cost(replace(fighter, position=landing), target, belief)
                return way[1] if way is not None else float(belief.distance(landing, target))
            return belief.kept(("ferry way", (landing, target, fighter.id, fighter.kind, fighter.veteran, fighter.damage)), walk)
    return float(belief.distance(landing, target))


def _safe_to_land(belief: Belief, q: Position) -> bool:
    """A city of ours, or a fortress of ours, where a stack does not die with its defender."""
    if belief.my_city_at(q) is not None:
        return True
    t = belief.tile(q)
    return t is not None and Improvement.FORTRESS in t.improvements and q not in belief.foreign_occupied


def _land_near(belief: Belief, p: Position, continent: int, reach: int) -> list[Position]:
    """The land of `continent` within `reach` moves of `p`, read off the tiles around it - not the whole map's land
    searched for each target (a list of every site overseas cost a second a ship). A tile a foreign city or unit holds
    is no landing: the game refuses a step from a ship into a fight ("Ground units must be put ashore before they can
    engage in combat") - b581's four Settlers were set beside a barbarian city's tile ten turns running."""
    out = []
    width = belief.wrap
    held = belief.foreign_occupied
    for dy in range(-2 * reach - 1, 2 * reach + 2):
        for dx in range(-(2 * reach + 1 - abs(dy)), 2 * reach + 2 - abs(dy)):
            x = (p.x + dx) % width if width else p.x + dx
            q = Position(x, p.y + dy)
            if belief.continents.get(q) == continent and q != p and q not in held and belief.distance(q, p) <= reach:
                out.append(q)
    return out


def _ocean_next_to(belief: Belief, position: Position, sea: int) -> list[Position]:
    return [n for n in belief.world.map.adjacent(position)
            if (t := belief.tile(n)) is not None and t.terrain is Terrain.OCEAN and belief.seas.get(n) == sea]


def plan(belief: Belief, weights: Weights, ship: Unit, settlers: list[Unit], minimum: float) -> Ferry | None:
    """A ferry for `settlers` (units with no site on their own continent) on `ship`, to the best site overseas."""
    overseas = [c for c in set(belief.continents.values()) if c not in belief.my_continents]
    return plan_to(belief, weights, ship, settlers, belief.candidate_sites(weights, overseas, minimum)[:30])


RESTING = frozenset({UnitOrders.SLEEPING, UnitOrders.FORTIFIED, UnitOrders.FORTIFYING})


def boardable(belief: Belief, unit: Unit) -> bool:
    """Whether the game lets us send the unit to a ferry this turn: one resting below its tile's shown top cannot be
    picked (World.pickable); one awaiting orders is reached through the game's own turn of the units."""
    return unit.orders not in RESTING or belief.world.pickable(unit)


def plan_to(belief: Belief, weights: Weights, ship: Unit, passengers: list[Unit],
            targets: "Sequence[tuple[Position, float]]", purpose: str = "colony",
            port_at: Position | None = None, barred: "frozenset[tuple[int, Position]]" = frozenset(),
            seats: "Mapping[Position, int] | None" = None,
            leaves: "Mapping[int, float] | None" = None) -> Ferry | None:
    """A ferry for `passengers` on `ship` to the best of `targets` overseas (a tile and what reaching it is worth): a
    site for settlers, a city to buy for an agent. `port_at`: the one port the passengers wait in (a campaign's
    staging) - else the port nearest the drop-off is taken, which was twenty-two tiles from a force waiting at its
    staging port (replay2b237: a Transport refused for the walk). `barred`: (unit, tile) pairs the unit was refused a
    way to lately - a port among them is no port for that unit. `seats`: the riders each target takes at most (a
    colony's sites: bot.colony_targets counts one settler a site), those aboard already among them. `leaves` (H228):
    what each passenger's task is worth now. Those go who bring the most beyond it from where they stand, none that
    brings less; the ferry waits for them alone, not for the farthest of all who might go, its value is the seats they
    fill of the target's, and the targets are weighed with the tasks left taken off."""
    stats = belief.stats(ship)
    if stats is None or stats.hold <= 0 or not passengers:
        return None
    seas = belief.seas_at(ship.position)
    home = {belief.continent(s.position) for s in passengers}
    ports = [c for c in belief.world.cities if belief.continent(c.position) in home and belief.seas_at(c.position) & seas
             and (port_at is None or c.position == port_at)]
    WHY_NOT[ship.id] = f"no port of ours on its seas {sorted(seas)} and the passengers' continents"
    if not ports:
        return None
    best: tuple[float, Ferry] | None = None
    for p, v in targets:
        continent = belief.continent(p)
        if continent is None:
            continue
        for sea in seas:
            # the drop-off: ocean of this sea next to land of the target's island, as close to the target as possible
            coast = [(o, l) for l in _land_near(belief, p, continent, 6) for o in _ocean_next_to(belief, l, sea)]
            if not coast:
                WHY_NOT[ship.id] = f"no shore of sea {sea} by {p}"
                continue
            # a tile of ours to land on first - a city, a fortress: a lift of eight set down in the open beside two
            # cities of ours died in one enemy turn (replay2b237) - then the land from which the target is cheapest
            # to reach for the strongest fighter aboard (tactics.way_cost: terrain, roads, the zone of control, the
            # fights to clear - the straight distance put a force four tiles from Rome between two enemy cities)
            # ... H101: a landing whose crossing passes where ships of ours were sunk lately counts as a longer walk
            dropoff, landing = min(coast, key=lambda ol: (not _safe_to_land(belief, ol[1]),
                                                          _way_from(belief, ol[1], p, passengers, purpose)
                                                          + sunk_detour(belief, ship.position, ol[0]),
                                                          belief.distance(ol[0], ship.position), ol))
            port = min(ports, key=lambda c: (belief.distance(c.position, dropoff), c.position))
            pickups = _ocean_next_to(belief, port.position, sea)
            if not pickups:
                WHY_NOT[ship.id] = f"no pickup by {port.name} on sea {sea}"
                continue
            pickup = min(pickups, key=lambda o: (belief.distance(o, dropoff), o))
            sail = belief.distance(pickup, dropoff) / max(1, stats.moves)
            # ... and the ship's own way to the pickup, which it sails before anyone boards: a trireme exploring by
            # Philadelphia was sent forty tiles back along the coast for its passengers, and twice ran out of MAX_TURNS
            # before it had them aboard (b199)
            approach = belief.distance(ship.position, pickup) / max(1, stats.moves)
            if Ability.STAYS_NEAR_LAND in ship.kind.abilities:
                # the way a trireme can take: along the coast, crossing no strait wider than a turn's moves - to the
                # pickup first (a trireme twelve tiles from its port, no coast between, was given the embassy's
                # ferry and never came: replayb237), then to the drop-off
                way = belief.coastal_path(pickup, dropoff.__eq__, max(1, stats.moves), COAST_SEARCH)
                if way is None:
                    WHY_NOT[ship.id] = f"no coastal way {pickup} → {dropoff}"
                    continue
                sail = len(way) / max(1, stats.moves)
                if ship.position != pickup:
                    way_in = belief.coastal_path(ship.position, pickup.__eq__, max(1, stats.moves), COAST_SEARCH)
                    if way_in is None:
                        WHY_NOT[ship.id] = f"no coastal way to the pickup {pickup}"
                        continue
                    approach = len(way_in) / max(1, stats.moves)
            # the passengers walk to the port: only those on its island (engineers on another island were sent to
            # it turn after turn, and refused every time)
            # ... and of those, not one that cannot fight walled off from it by foreign units or cities, nor one refused
            # a way there lately (the zones of control): b733 s1's four Engineers in a pocket were sent to Nicopolis
            # each turn for 28 turns, each activation refused ("no way of our own"), ~8 s a turn
            # ... nor one resting below its tile's shown top: the game will not let us pick it to walk or board (b157
            # s1 t327-429: Artillery and Cannon at no. 25-72 of a port's 31-79 units chosen for its war ferries turn
            # after turn, 155 refusals) - it comes up as the units above it leave
            walkers = [s for s in passengers if belief.continent(s.position) == belief.continent(port.position)
                       and (s.id, port.position) not in barred
                       and not (belief.role(s) in UNARMED and belief.walled_off(s.position, port.position))
                       and boardable(belief, s)]
            # ... and those aboard this ship already: a ferry dropped and planned again (its way shut for a turn,
            # b237) chose eight walkers for a Transport that held eight, who could not board, left the ferry one by
            # one, and the eight aboard sat at the pickup turn after turn
            # (whoever is aboard, passenger or not: the units aboard are left out of the missions' lists)
            riding = riders(belief, ship)
            if not walkers and not riding:
                WHY_NOT[ship.id] = f"nobody to carry from {port.name} (the port nearest {dropoff} on sea {sea})"
                continue
            # ... and of the walkers, those who reach the port within the ferry's longest way: the farthest one walker
            # spread over the island refused the whole ferry (pass 651: b1197 s3's H118 lifts, 54-61 attackers
            # stranded across a landmass, "too long: walk 23" every turn, none lifted) - the far ones wait for a later lift
            far = max((belief.distance(s.position, port.position) for s in walkers), default=0)
            walkers = [s for s in walkers
                       if max(approach, belief.distance(s.position, port.position)) + sail <= MAX_TURNS * FERRY_SLACK]
            walk = max((belief.distance(s.position, port.position) for s in walkers), default=0)
            if (not walkers and not riding) or max(approach, walk) + sail > MAX_TURNS * FERRY_SLACK:
                WHY_NOT[ship.id] = f"too long: approach {approach:.0f}, walk {far}, sail {sail:.0f} turns"
                continue
            # ... and the ship's own way to the pickup, sailed empty before anyone boards (program F6: b1113 h585a's
            # war ferry #437 was sent from (31,97), ~5 turns from the pickup, and sunk on the way; its passengers
            # waited at the port): its exposure as the crossing's, where it does not start there
            alone = sea_keep(belief, ship.position, pickup) if ship.position != pickup else 1.0
            # ... and the nuclear strikes on the loaded stack over the crossing (convoy.crossing_strike): h602d's war
            # ferry #591 was gone at sea t440 with its escort, nothing hostile seen near, the turn a strike was heard of
            from .convoy import crossing_strike
            struck = crossing_strike(belief, pickup, dropoff, sail)
            keeps = SEA_DISCOUNT ** sail * 0.85 ** belief.distance(landing, p) * risk(belief, pickup, dropoff, landing) \
                * alone * (1.0 - struck)
            places = max(1, seats.get(p, stats.hold) if seats is not None else stats.hold)
            room = max(0, min(stats.hold, places) - len(riding))
            if leaves is None:
                value, left = v * weights.discount ** max(walk, approach) * keeps, 0.0
            else:
                each = v / places * keeps
                brings = {s.id: each * weights.discount ** max(belief.distance(s.position, port.position), approach)
                          - leaves.get(s.id, 0.0) for s in walkers}
                walkers = sorted((s for s in walkers if brings[s.id] > 0.0),
                                 key=lambda s: (not belief.world.pickable(s), -brings[s.id], s.id))[:room]
                if not walkers and not riding:
                    WHY_NOT[ship.id] = f"nobody by {port.name} whose task is worth less than {p}"
                    continue
                walk = max((belief.distance(s.position, port.position) for s in walkers), default=0)
                value = each * min(places, len(riding) + len(walkers)) * weights.discount ** max(walk, approach)
                left = sum(leaves.get(s.id, 0.0) for s in walkers)
            if best is None or value - left > best[0]:
                # the places by worth: an agent first (the embassy, a city to buy), then the strongest attackers, the
                # nearest among equals - the user (2026-10-16): the envoy and the best troops are not crowded out
                # ... and for a war, the strongest defender among them in the first place: eight Artillery set down
                # beside Rome with no defender died in the enemy's turn before they could storm (replay2b237) -
                # a stack in the open lives or dies with its best defender
                # ... those the game lets us pick first: in a port of thirty-four units the eight chosen stood below
                # the city window's eighteen icons and none could be activated to board (replay3b237)
                ordered = sorted(walkers, key=lambda s: (not belief.world.pickable(s), _place(belief, s, port.position)))
                if purpose == "war" and room >= ESCORT_FROM:
                    guard = max((s for s in walkers if belief.role(s) is Role.DEFENDER),
                                key=lambda s: (_defence(belief, s), -s.id), default=None)
                    if guard is not None and not any(belief.role(s) is Role.DEFENDER for s in ordered[:room]):
                        ordered = [guard] + [s for s in ordered if s.id != guard.id]
                chosen = frozenset(s.id for s in riding) | frozenset(s.id for s in ordered[:room])
                best = (value - left, Ferry(ship.id, chosen, port.position, pickup, dropoff, landing, p, Stage.GATHER, belief.turn,
                                     purpose, value, planned_turn=belief.turn))
    return best[1] if best else None


def redirect(belief: Belief, weights: Weights, f: Ferry, ship: Unit,
             targets: "Sequence[tuple[Position, float]]") -> Ferry | None:
    """The ferry at sea with its passengers aboard, turned to the best of `targets` from where the ship is: a drop-off
    in one of its seas beside the target's island, valued as plan_to values a ferry from the pickup."""
    stats = belief.stats(ship)
    if stats is None:
        return None
    best: tuple[float, Ferry] | None = None
    for p, v in targets:
        continent = belief.continent(p)
        if continent is None:
            continue
        for sea in belief.seas_at(ship.position):
            coast = [(o, l) for l in _land_near(belief, p, continent, 6) for o in _ocean_next_to(belief, l, sea)]
            if not coast:
                continue
            dropoff, landing = min(coast, key=lambda ol: (belief.distance(ol[1], p), belief.distance(ol[0], ship.position), ol))
            sail = belief.distance(ship.position, dropoff) / max(1, stats.moves)
            value = v * SEA_DISCOUNT ** sail * 0.85 ** belief.distance(landing, p) \
                * risk(belief, ship.position, dropoff, landing)
            if best is None or value > best[0]:
                best = (value, replace(f, dropoff=dropoff, landing=landing, site=p, stage=Stage.SAIL, value=value,
                                       closest=1e9, stalled=0))
    return best[1] if best else None


def redirect_terms(belief: Belief, f: Ferry, ship: Unit) -> dict[str, float]:
    """The terms `redirect` valued `f` on from where the ship is (for the line of a ferry turned at sea): the turns
    at sea to its drop-off, the tiles from its landing to its site, the attack able to reach the landing next turn
    and what the crossing keeps for the warships seen and the ships sunk near it. b118 s2's colony ferry #119 read
    each new target the turn after at 0.35 of its site's worth, chosen at 0.4-0.58, and the line could not say which
    term fell."""
    stats = belief.stats(ship)
    return {"sail": round(belief.distance(ship.position, f.dropoff) / max(1, stats.moves if stats else 1), 2),
            "walk": float(belief.distance(f.landing, f.site)),
            "threat": round(belief.threat(f.landing, horizon=1), 2),
            "sea": round(sea_keep(belief, ship.position, f.dropoff), 3)}


def riders(belief: Belief, ship: Unit) -> list[Unit]:
    """The land units aboard `ship`, whatever ferry they came on."""
    return [u for u in belief.world.units if u.id != ship.id and u.position == ship.position
            and aboard(belief, u) and (st := belief.stats(u)) is not None and st.hold == 0
            and belief.role(u) is not Role.SHIP]


def home(belief: Belief, weights: Weights, ship: Unit, carried: frozenset[int] = frozenset()) -> Ferry | None:
    """A ferry home for whoever is aboard a ship that has no ferry - its own given up at sea: to the nearest city of
    ours on the ship's seas, worth HOME_WORTH (any mission planned for the ship takes it over). The units aboard are
    in no mission's list, and nothing else brought them ashore: h290b's two Triremes, their reinforcements' ferries
    given up mid-voyage at t190, stood at sea with them 57 turns; b843 s1 #58 21 turns, b845 s1 #210 17. `carried`:
    the passengers of the ferries there are - aboard another ship of the tile, not this one's (b1221 s1 t433: #405,
    asleep after its own landing beside #418, took #418's six Artillery home and sailed off without them)."""
    aboard_now = [u for u in riders(belief, ship) if u.id not in carried]
    if not aboard_now:
        return None
    turn = belief.turn
    here = ship.position
    stub = Ferry(ship.id, frozenset(u.id for u in aboard_now), here, here, here, here, here, Stage.SAIL, turn, HOME,
                 planned_turn=turn)
    best = redirect(belief, weights, stub, ship, home_targets(belief))
    return replace(best, planned_turn=turn) if best is not None else None


def home_targets(belief: Belief) -> list[tuple[Position, float]]:
    """Where a ferry home may go: each city of ours, at HOME_WORTH (redirect takes the nearest on the ship's seas)."""
    return [(c.position, HOME_WORTH) for c in belief.world.cities]


def weary_cost(belief: Belief, ship: Unit, f: Ferry, weariness: "Mapping[Position, float]") -> float:
    """What the voyage costs the ship's home city under a republic or a democracy: a ship that can attack (a Trireme,
    a Caravel - not a Galleon or a Transport) makes citizens there unhappy every turn it is out of our cities, at
    `weariness` a turn (bot.weariness, the allocator's price of a unit in the field) for the voyage there and back,
    at most operations.WEARY_TURNS. b707 s2 t289: Hispalis rioted for its Caravel at sea, no calming work reached the
    units' unhappiness, and the democracy fell; with a Galleon or another city's ship free, that one sails instead."""
    home = ship.home_city
    stats = belief.stats(ship)
    if home is None or home not in weariness or ship.kind.attack <= 0 or stats is None:
        return 0.0
    moves = max(1, stats.moves)
    turns = (belief.distance(ship.position, f.pickup) + 2 * belief.distance(f.pickup, f.dropoff)) / moves
    return weariness[home] * min(float(WEARY_TURNS), turns)


def _defence(belief: Belief, unit: Unit) -> float:
    stats = belief.stats(unit)
    return stats.defense_value if stats is not None else 0.0


def _place(belief: Belief, unit: Unit, port: Position) -> tuple[int, float, int]:
    """A passenger's claim on a place aboard: agents before fighters, the strongest fighters first, the nearest among
    equals."""
    stats = belief.stats(unit)
    role = belief.role(unit)
    strength = max(stats.attack_value, stats.defense_value) if stats is not None else 0.0
    return (0 if role is Role.DIPLOMAT else 1, -strength, belief.distance(unit.position, port))


def aboard(belief: Belief, unit: Unit) -> bool:
    """A land unit on an ocean tile is aboard a ship."""
    t = belief.tile(unit.position)
    return t is not None and t.terrain is Terrain.OCEAN


def ship_of(f: Ferry, belief: Belief) -> Unit | None:
    """The ferry's ship, if it is still ours: the unit of its number that is a ship. The game gives a sunk ship's
    number to the next unit built, and a Mech. Inf. bought on the sunk Transport's number was handed the ship's sail
    leg turn after turn - its Go To across the sea refused - until the ferry stalled out (b1099 s1 t449-474, four
    such ships). A kind whose figures are not known is taken at its number."""
    ship = next((u for u in belief.world.units if u.id == f.ship), None)
    if ship is None or (belief.stats(ship) is not None and belief.role(ship) is not Role.SHIP):
        return None
    return ship


def advance(f: Ferry, belief: Belief) -> Ferry | None:
    units = {u.id: u for u in belief.world.units}
    ship = ship_of(f, belief)
    if ship is not None:
        # a passenger aboard another ship is carried by that ship's ferry, which takes it in (the `others` below) -
        # kept in both, it was told to ride here and to land there. Gathering: two ferries sharing a pickup, the game
        # puts a boarding unit on whichever ship of the tile it picks; the ship at its drop-off unloaded it awake while
        # it went back to sleep, six times a turn each (b1221 s1 t393-403: #451 Artillery, a rider of gathering #418,
        # aboard #355 at (191,75)). Sailing: a ship sailed off without riders that were aboard another ship of its
        # tile, and its ferry, kept alive by them aboard elsewhere, held them from their own ship's landing (b1221 s1
        # t433-440: home ferry #405 left (23,51) without #418's six Artillery, asleep aboard #418 beside Hamburg)
        elsewhere = frozenset(i for i in f.passengers if i in units and aboard(belief, units[i])
                              and units[i].position != ship.position)
        if elsewhere:
            f = replace(f, passengers=f.passengers - elsewhere)
        # Gathering: a rider ashore that rests below its tile's shown top cannot be picked to walk or board
        # (`boardable`, as plan_to and the war ferries' top-up choose them). It leaves the ferry, which sails with the
        # others; the top-up takes it again once the units above it have left (t215p001 t458-465: Artillery and a Spy
        # at no. 20-41 of a port's 29-54 units refused their BOARD leg every turn)
        buried = frozenset(i for i in f.passengers if f.stage is Stage.GATHER and i in units
                           and not aboard(belief, units[i]) and not boardable(belief, units[i]))
        if buried:
            f = replace(f, passengers=f.passengers - buried)
    riders = [units[i] for i in f.passengers if i in units]
    if ship is None or not riders:
        return None
    on_board = [r for r in riders if aboard(belief, r) and r.position == ship.position]
    # No clock: a ferry is valued again each turn (bot.conduct_ferry). It ends only where its way is shut - the ship
    # and the walkers come no nearer to the next stage for STALL_TURNS (a ferry given up on a clock in its thirty-
    # first turn left its agent aboard at sea, b197); a stalled gathering sails with whoever is aboard.
    if f.stage is Stage.GATHER:
        way = float(belief.distance(ship.position, f.pickup) + sum(belief.distance(r.position, f.port) for r in riders
                                                                   if not aboard(belief, r)))
    else:
        way = float(belief.distance(ship.position, f.dropoff))
    f = replace(f, closest=way, stalled=0) if way < f.closest else replace(f, stalled=f.stalled + 1)
    stuck = f.stalled > (LAND_STALL_TURNS if f.stage is Stage.LAND else STALL_TURNS)
    if f.stage is Stage.GATHER:
        if f.held and ship.position == f.port and not stuck:
            return f                         # loaded in its port, held for its escort (the hold is weighed again)
        if len(on_board) == len(riders) or (stuck and on_board):
            return replace(f, stage=Stage.SAIL, passengers=frozenset(r.id for r in on_board), started_turn=belief.turn,
                           closest=1e9, stalled=0)
        return None if stuck else f
    if stuck:
        return None
    # whoever else is aboard the ship goes ashore with the passengers: a unit left aboard by an earlier ferry has no
    # other way off, and was asked for orders until the turn was ended over it (b197)
    others = frozenset(u.id for u in belief.world.units if u.id != f.ship and u.position == ship.position
                       and aboard(belief, u) and (s := belief.stats(u)) is not None and s.hold == 0
                       and belief.role(u) is not Role.SHIP)
    if others - f.passengers:
        f = replace(f, passengers=f.passengers | others)
    if f.stage is Stage.SAIL:
        if ship.position == f.dropoff:
            return replace(f, stage=Stage.LAND)
        return f
    # LAND: done when everyone is ashore - the passengers merged above too: read over the first riders alone, h614d's
    # #225 ended "landed" at (36,70) t361 with 3 aboard, and the ship took them home, then to a war (t362)
    return None if not any(aboard(belief, units[i]) for i in f.passengers if i in units) else f


def boarded(f: Ferry, belief: Belief) -> Ferry | None:
    """Board and sail in one turn: a gathering ferry whose ship stands at its pickup with every passenger aboard now -
    read in the turn, once the riders have stepped on - turned to SAIL at once, as `advance` would turn it at the next
    turn's start; None where it is not so. Loaded overnight at the pickup, beside the port but outside it, the lift
    was sunk with its riders before it sailed: b1113 h596-h598, 10 of 63 war ferries over were "gone at sea at the
    pickup, loaded" (h597a #562 and #506, h597b #9, h597c #437 at (53,83) off Cyrene), against 14 landed."""
    if f.stage is not Stage.GATHER:
        return None
    ship = ship_of(f, belief)
    if ship is None or ship.position != f.pickup:
        return None
    units = {u.id: u for u in belief.world.units}
    riders = [units[i] for i in f.passengers if i in units]
    if not riders or not all(aboard(belief, r) and r.position == ship.position for r in riders):
        return None
    return replace(f, stage=Stage.SAIL, passengers=frozenset(r.id for r in riders), started_turn=belief.turn,
                   closest=1e9, stalled=0)


def boarding_now(f: Ferry, belief: Belief) -> bool:
    """Whether the gathering ferry's ship, at its pickup, waits this turn for the last of its passengers to step on:
    every passenger not yet aboard stands beside the ship (in the port), so it can board this turn and the ship sail
    after it (`boarded`). The ship is put to Wait - the game brings it up again once the others have moved."""
    if f.stage is not Stage.GATHER:
        return False
    ship = ship_of(f, belief)
    if ship is None or ship.position != f.pickup:
        return False
    units = {u.id: u for u in belief.world.units}
    ashore = [units[i] for i in f.passengers if i in units and not aboard(belief, units[i])]
    return bool(ashore) and all(belief.distance(r.position, ship.position) <= 1 for r in ashore)


def woken_to_board(belief: Belief, unit: Unit, voyage: Voyage | None) -> bool:
    """Whether `unit`, a rider resting away from its leg's tile, is only on the planned step of its BOARD leg: in the
    port beside the ship at the pickup (`tasks` gives BOARD only then), so the wake is the boarding itself, not a unit
    gone astray. b107 s1 t350-392: 50 "astray on its ferry leg board" warnings, each the riders of a ship that boarded
    and sailed that same turn, burying the real ferry faults among them."""
    return voyage is not None and voyage.leg is Leg.BOARD and voyage.ship != unit.id \
        and belief.distance(unit.position, voyage.to) <= 1


def as_ended(f: Ferry, belief: Belief) -> Ferry:
    """The ferry `advance` has ended, as its last line tells it: one still sailing whose ship stands at the drop-off
    has landed - its passengers step ashore the turn the ship arrives (`tasks`), before `advance` turns the stage to
    LAND the turn after, and a party lost ashore in between was told "given up at sail" (b913 t488: four landed beside
    Bengal t487 and destroyed in the Indian turn, the ship at its drop-off)."""
    ship = ship_of(f, belief)
    if f.stage is Stage.SAIL and ship is not None and ship.position == f.dropoff:
        return replace(f, stage=Stage.LAND)
    return f


def carried_for(f: Ferry, unit: Unit, belief: Belief) -> Task:
    """What a unit of the ferry is carried for - its task, which the ferry's legs serve: the ship carries; a war
    ferry's attackers attack its city (their rally the landing), its defenders escort them and its agent goes to meet
    the people; a colony's settlers found the site; a beachhead's agent buys the city; an envoy meets the people; a
    defender garrisons the city; a worker works the job's tile; an explorer explores from the frontier it is
    lifted to; a ferry home brings the unit home to hold."""
    if unit.id == f.ship:
        return Task(TaskKind.FERRY, f.site)
    role = belief.role(unit)
    if f.purpose == "war":
        if role is Role.ATTACKER:
            return Task(TaskKind.ATTACK, f.landing, f.site, aim=f.site)
        if role is Role.DIPLOMAT:
            return Task(TaskKind.CONTACT, f.landing, f.site)
        return Task(TaskKind.ESCORT, f.landing, f.site)
    if f.purpose == "colony":
        return Task(TaskKind.SETTLE, f.site)
    if f.purpose == "beachhead":
        return Task(TaskKind.SUBVERT, f.site, f.site)
    if f.purpose == "embassy":
        return Task(TaskKind.CONTACT, f.landing, f.site)
    if f.purpose == "reinforce":
        return Task(TaskKind.GARRISON, f.site, f.site)
    if f.purpose == "work":
        return Task(TaskKind.WORK, f.site)
    if f.purpose == EXPLORE:
        return Task(TaskKind.EXPLORE, f.site)
    return Task(TaskKind.HOLD)


def tasks(f: Ferry, belief: Belief) -> dict[int, Task]:
    """What each unit of the ferry is for (carried_for) and the leg it is on this turn (its `voyage`). The ship:
    WAIT at the pickup, SAIL to the drop-off, UNLOAD there. A passenger: WALK to the port, BOARD the ship, RIDE while
    it gathers, LAND on the landing tile as soon as it is next to it."""
    units = {u.id: u for u in belief.world.units}
    ship = ship_of(f, belief)
    legs: dict[int, tuple[Leg, Position]] = {}
    if ship is None:
        return {}
    if f.stage is Stage.GATHER:
        # held for an escort: the ship waits inside the port (a city spares the stack), riders aboard or ashore there
        legs[f.ship] = (Leg.WAIT, f.port if f.held else f.pickup)
        for i in f.passengers:
            r = units.get(i)
            if r is None:
                continue
            if aboard(belief, r):
                if r.position != ship.position:
                    continue                     # aboard another ship: its ferry gives the leg (`advance`)
                legs[i] = (Leg.RIDE, r.position)
            elif r.position == f.port and ship.position == f.pickup:
                legs[i] = (Leg.BOARD, f.pickup)
            else:
                legs[i] = (Leg.WALK, f.port)
    elif f.stage is Stage.SAIL:
        legs[f.ship] = (Leg.SAIL, f.dropoff)
        for i in f.passengers:
            if i in units:
                # LAND from the start: the step ashore is only taken once the landing is next to them, which is the
                # moment the ship reaches the drop-off and unloads - in the same turn, not the next
                legs[i] = (Leg.LAND, _landing_from(belief, ship, f))
    else:
        legs[f.ship] = (Leg.UNLOAD, f.dropoff)
        for i in f.passengers:
            r = units.get(i)
            if r is not None and aboard(belief, r):
                legs[i] = (Leg.LAND, _landing_from(belief, ship, f))
    return {i: replace(carried_for(f, units[i], belief),
                       voyage=Voyage(f.ship, leg, to, frozenset(f.passengers) if i == f.ship else frozenset()))
            for i, (leg, to) in legs.items()}


def _landing_from(belief: Belief, ship: Unit, f: Ferry) -> Position:
    """Where the riders step ashore: a city of ours beside the ship where there is one (a stack set down in the open
    beside two empty cities of ours died in one enemy turn, replay2b237), else the ferry's landing."""
    # (by the drop-off, not the ship's place: the legs are planned at the turn's start, before the ship arrives,
    # and eight Artillery were set down beside Antium all the same - replay2b237)
    # ... on the landing's land only: across a one-tile strait the drop-off lies beside the port too, and the riders
    # were set down in the port they boarded from - a war ferry "landed" there 16 times in 70 turns, its Cannon never
    # across (b1150 s1 Tarentum -> Newcastle, t263-337)
    shore = belief.continent(f.landing)
    city = next((n for n in belief.world.map.adjacent(f.dropoff) if belief.my_city_at(n) is not None
                 and n != f.port and (shore is None or belief.continent(n) == shore)), None)
    return city if city is not None else f.landing


def stranded_settlers(belief: Belief, reachable_sites: frozenset[int]) -> list[Unit]:
    """Settlers on a continent where no site is left (`reachable_sites` are the continents that still have one)."""
    return [u for u in belief.world.units if belief.role(u) is Role.SETTLER and not aboard(belief, u)
            and belief.continent(u.position) not in reachable_sites]
