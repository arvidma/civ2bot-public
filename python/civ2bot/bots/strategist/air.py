"""The air arm: where aircraft may land, what they can reach and strike, and the airbases that carry them further.

An aircraft's fuel is a number of moves aloft (the status panel's "(24)"): a fighter's one turn of moves, a bomber's
two. Wherever it is when the fuel runs out, away from one of our cities, an airbase or a carrier, it is lost
("Your aircraft has run out of fuel"). Every plan here is therefore a round trip: out to a tile beside the target,
the strike itself, and back to a base, all within the fuel.

What is struck is what the map shows this turn: an enemy unit in the open, or the defender seen at the top of an
enemy city's stack. Only a fighter may attack an aircraft in flight; a bomber, like any other unit, is refused.
A missile is spent by its strike, so it needs no way home - but it is worth firing only where a strike pays for it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Mapping, Sequence

from ... import civilopedia
from ...civilopedia import fight
from ...rulebook import Ability, Domain, ImprovementKey
from ...world import Improvement, Position, Unit
from . import defence
from .belief import Belief
from .knowledge import Role, UnitStats

STRIKE_ODDS = 0.65                   # an aircraft strikes only where it wins at least this often
MISSILE_ODDS = 0.9                   # ... and a missile, which is spent either way, only where it nearly always does
STACK_BONUS = 0.8                    # of each further unit on the tile, what a win there is worth besides: outside a
                                     # city or fortress a defender that falls takes its whole stack with it
NUCLEAR_ATTACK = 99                  # the attack of a nuclear weapon in the rules (Nuclear Msl.)
INTERCEPT_REACH = 10                 # tiles within which an enemy fighter seen could meet one of our aircraft
NUCLEAR_MEMORY = 20                  # the fewest turns a power's reported uses of nuclear weapons are spread over (its
                                     # rate: the reports of the last NUCLEAR_MEMORY turns, or all since its first)
SDI_RADIUS = civilopedia.SDI_RADIUS  # tiles around an SDI Defense its shield covers (the Civilopedia: the city and
                                     # everything within three squares)
NUCLEAR_BOAST_RATE = 1 / 60          # first strikes a turn expected of a power that boasted nuclear weapons and has struck
                                     # none yet (b1000-b1091: 55 boasting powers, 25 struck after it, over 1,498
                                     # turns from the boast to the first strike or the game's end; war or not)
NUCLEAR_REPEAT_RATE = 0.2            # (F5) strikes a turn expected of a power heard using them twice or more, from the
                                     # second report while the last is within NUCLEAR_MEMORY: it goes on (b1113
                                     # t425-500: the Carthaginians 0.24-0.5 a turn from their second strike in h581b,
                                     # h583b, h585b) while the reports' own count is thin
NUCLEAR_ABLE_RATE = NUCLEAR_BOAST_RATE / 2   # (F5) first strikes a turn of a power at war that can strike and has not
                                     # boasted (Belief.nuclear_able)
SIGHTED_STRIKES = 0.5                # strikes a turn expected from an enemy nuclear weapon seen in reach of a city
INTERCEPT_EACH = 0.2                 # the chance that an enemy fighter nearby shoots down a bomber left aloft after its strike
MAX_INTERCEPT = 0.6                  # ... at most, however many there are
MENACE = 3                           # tiles from one of our cities within which an enemy is at our gates
MENACE_BONUS = 1.0                   # ... and its destruction is worth its price once more
FIRST_TURN_MARGIN = 1                # moves kept in hand on the way out, for a tile the route has to go round


def bases(belief: Belief) -> frozenset[Position]:
    """Where our aircraft land and refuel (civilopedia.air_bases): our cities, the airbases the map shows (save those
    an enemy stands on), and our carriers with room aboard - where they are now."""
    return civilopedia.air_bases(belief.world, belief.foreign_occupied)


def carriers(belief: Belief) -> frozenset[Position]:
    """The tiles of our carriers with room for another aircraft (civilopedia.carriers_with_room)."""
    return civilopedia.carriers_with_room(belief.world)


def is_nuclear(stats: UnitStats) -> bool:
    """A nuclear weapon: never flown by this arm. Its blast falls on friend and foe around the target, the world
    warms, every nation takes it as an outrage - and an SDI Defense stops it anyway."""
    return stats.is_missile and stats.attack >= NUCLEAR_ATTACK


def enemy_fighters_near(belief: Belief, where: Position, radius: int = INTERCEPT_REACH) -> int:
    """Enemy fighters seen lately within `radius` of `where`: what could meet an aircraft there."""
    return sum(1 for s in belief.sightings if belief.at_war_with(s.owner) and belief.distance(s.position, where) <= radius
               and (k := belief.knowledge.unit(s.kind)) is not None and k.attacks_air)


def nearest_base(belief: Belief, where: Position, among: frozenset[Position] | None = None) -> Position | None:
    found = among if among is not None else bases(belief)
    return min(found, key=lambda b: (belief.distance(where, b), b), default=None)


def home_distance(belief: Belief, where: Position) -> int | None:
    """Moves from `where` to the nearest base, or None when there is none."""
    b = nearest_base(belief, where)
    return belief.distance(where, b) if b is not None else None


def must_return(belief: Belief, where: Position, fuel_left: int | None) -> Position | None:
    """The base to fly to now, where the fuel left would not reach any base later: an aircraft out in the open with
    no more fuel than the flight home (and a move in hand) turns back. None when it may stay out."""
    if fuel_left is None or where in bases(belief):
        return None
    b = nearest_base(belief, where)
    if b is None:
        return None
    return b if fuel_left <= belief.distance(where, b) + 1 else None


@dataclass(frozen=True)
class Strike:
    """An air strike: from where the aircraft stands, onto `target`, then home to `base`."""
    target: Position
    base: Position
    odds: float
    worth: float                     # expected gain in shields: what a win destroys, less what a loss costs
    outbound: int                    # moves to the tile beside the target


def strike_odds(stats: UnitStats, veteran: bool, damage: int, theirs: UnitStats, belief: Belief, at: Position,
                their_veteran: bool, in_city: bool) -> float:
    """The aircraft's odds against the unit at `at` (`civilopedia.fight`: one with "double defense vs air", an AEGIS
    cruiser, stands twice as strong against what flies). An aircraft in flight has no ground to hide in; a defender
    on the ground has, and in a city where the agent inside saw a SAM Missile Battery it doubles the defence."""
    tile = belief.tile(at)
    aloft = theirs.domain is Domain.AIR
    fact = belief.facts.get(at) if in_city else None
    sam = fact is not None and fact.has(ImprovementKey.SAM_MISSILE_BATTERY) and fact.inside_confidence(belief.turn) > 0.5
    return fight(stats, theirs, None if aloft or tile is None else tile.terrain,
                 river=bool(tile and tile.river) and not aloft,
                 fortified=not aloft and (in_city or theirs.role is Role.DEFENDER), in_city=in_city, sam=sam,
                 attacker_veteran=veteran, defender_veteran=their_veteran, attacker_damage=damage)


def strikes(unit: Unit, stats: UnitStats, belief: Belief, fuel_left: int | None = None,
            stakes: "Mapping[Position, float] | None" = None) -> list[Strike]:
    """The strikes this aircraft could fly now, best first: every enemy it may attack within its fuel (the whole
    tank at a base; `fuel_left` in the air), with a base in reach afterwards. What a strike is worth is the enemy's
    cost times the odds, less our own cost times the odds against. `stakes` (H46, defence.stack_stakes): what a
    stack's death in the open takes off the risk of the city of ours it threatens, added to the gain."""
    if stats.domain is not Domain.AIR or stats.attack == 0 or is_nuclear(stats):
        return []
    fuel = fuel_left if fuel_left is not None else stats.fuel
    if fuel is None:
        return []
    homes = bases(belief)
    stacks: dict[Position, int] = {}
    for s in belief.sightings:
        if s.seen_turn == belief.turn:
            stacks[s.position] = stacks.get(s.position, 0) + 1
    out: list[Strike] = []
    seen: set[Position] = set()
    for s in belief.sightings:
        if s.seen_turn != belief.turn or not belief.at_war_with(s.owner) or s.position in seen:
            continue
        seen.add(s.position)
        theirs = belief.knowledge.unit(s.kind)
        if theirs is None:
            continue
        if theirs.domain is Domain.AIR and not stats.attacks_air:
            continue                                      # "Only Fighters may attack enemy air units."
        outbound = max(0, belief.distance(unit.position, s.position) - 1)
        home: Position | None = unit.position if stats.is_missile else \
            min(homes, key=lambda b: (belief.distance(s.position, b), b), default=None)
        if home is None or not round_trip(stats, fuel, outbound, belief.distance(s.position, home)):
            continue                                      # out of reach, or no way home afterwards
        in_city = belief.foreign_city_at(s.position) is not None
        odds = strike_odds(stats, unit.veteran, unit.damage, theirs, belief, s.position, s.veteran, in_city)
        if odds < (MISSILE_ODDS if stats.is_missile else STRIKE_ODDS):
            continue
        # outside a city (and a fortress) the whole stack goes down with its defender
        tile = belief.tile(s.position)
        sheltered = in_city or (tile is not None and Improvement.FORTRESS in tile.improvements)
        others = 0 if sheltered else stacks.get(s.position, 1) - 1
        gain = theirs.cost * (1 + STACK_BONUS * others)
        if any(belief.distance(s.position, c.position) <= MENACE for c in belief.world.cities):
            gain += theirs.cost * MENACE_BONUS            # an enemy at our gates is worth more than its price
        if not sheltered and stakes:
            gain += stakes.get(s.position, 0.0)           # ... and as much again as its death takes off the city's risk
        if stats.attacks_air and theirs.attacks_air:
            gain += sweep_bonus(belief, s.position)       # a sky cleared for our bombers
        loss = stats.cost if not stats.is_missile else 0
        worth = odds * gain - (1 - odds) * loss - (stats.cost if stats.is_missile else 0)
        if not stats.attacks_air and not stats.is_missile:
            # a bomber's strike ends its turn where it struck from, out in the air: an enemy fighter near there
            # may come for it in the enemy's turn
            worth -= interception_risk(belief, s.position) * stats.cost
        if worth > 0:
            out.append(Strike(s.position, home, odds, worth, outbound))
    out.sort(key=lambda k: (-k.worth, k.target))
    return out


def round_trip(stats: UnitStats, fuel: int, outbound: int, back: int) -> bool:
    """Whether the aircraft can fly out, strike and come back within its fuel (civilopedia.round_trip), a fighter
    with FIRST_TURN_MARGIN in hand."""
    return civilopedia.round_trip(stats, fuel, outbound, back, FIRST_TURN_MARGIN)


def interception_risk(belief: Belief, where: Position) -> float:
    """The chance that a bomber left in the air at `where` is shot down before its next turn: each enemy fighter
    seen lately within INTERCEPT_REACH adds INTERCEPT_EACH, up to MAX_INTERCEPT.

    There is no flying together: an aircraft whose move ends out in the air counts the turn against its fuel, so a
    fighter cannot stay beside a bomber through the enemy's turn. The escort is the sky cleared beforehand - our
    fighters strike the enemy's first (`sweep_bonus`), and the bombers' strikes are worth more once they have."""
    return min(MAX_INTERCEPT, INTERCEPT_EACH * enemy_fighters_near(belief, where))


def sweep_bonus(belief: Belief, where: Position) -> float:
    """What shooting down an enemy fighter at `where` is worth to our bombers beyond its price: the risk it takes
    off each bomber of ours within its reach (two at most), times the bomber's price."""
    bombers = sorted((st.cost for u in belief.world.units if (st := belief.stats(u)) is not None
                      and st.domain is Domain.AIR and not st.attacks_air and not st.is_missile
                      and belief.distance(u.position, where) <= 2 * INTERCEPT_REACH), reverse=True)[:2]
    return INTERCEPT_EACH * sum(bombers)


def reach(stats: UnitStats) -> int:
    """How far out from a base the aircraft strikes and still comes home (civilopedia.air_reach, FIRST_TURN_MARGIN in
    hand)."""
    return civilopedia.air_reach(stats, FIRST_TURN_MARGIN)


def airbase_site(belief: Belief, target: Position, striker: UnitStats) -> Position | None:
    """Where an airbase would bring `target` (an enemy city a campaign is against) within the striker's reach, when
    no base does now: a land tile of ours - on our side of the front, as near the target as the reach allows, and
    beside one of our cities' reach so that engineers can walk there. None when a base already reaches it."""
    r = reach(striker)
    if r == 0:
        return None
    homes = bases(belief)
    if any(belief.distance(b, target) <= r for b in homes):
        return None
    candidates = [p for p, t in belief.world.map.tiles.items()
                  if t.terrain.is_land and belief.distance(p, target) <= r - 1
                  and belief.distance(p, target) >= 3                  # out of the city's own reach
                  and p not in belief.foreign_occupied and belief.foreign_city_at(p) is None
                  and any(belief.continent(p) == belief.continent(c.position) for c in belief.world.cities)]
    if not candidates:
        return None
    return min(candidates, key=lambda p: (min(belief.distance(p, c.position) for c in belief.world.cities),
                                          belief.threat(p), p))


def air_menace(belief: Belief, where: Position) -> int:
    """Enemy aircraft seen lately within INTERCEPT_REACH of a city of ours."""
    return sum(1 for s in belief.sightings if belief.at_war_with(s.owner) and belief.distance(s.position, where)
               <= INTERCEPT_REACH and (k := belief.knowledge.unit(s.kind)) is not None and k.domain is Domain.AIR)


def nuclear_rate_of(belief: Belief, civ: int) -> float:
    """The nuclear strikes a turn to be expected of the power on our cities in its reach: its reports
    (Belief.nuclear_used) over the turns since its first, at least NUCLEAR_MEMORY - or over the last NUCLEAR_MEMORY
    turns where it strikes the faster now - by its hostility: in full at war, short of war by its treaty with us,
    which a power that has used them does not keep (Belief.NUCLEAR_HOSTILITY), none for an ally. A power that used
    them goes on using them until the game ends or it is gone: of 47 heard using them twice or more, 30 were still
    at it in the game's last 20 turns; one strike alone was seldom repeated (1 of 27), and its rate fades as the
    turns since it grow. A power that has struck none but whose emissary boasted of them (Belief.nuclear_armed) is
    expected to begin at NUCLEAR_BOAST_RATE: every power heard using them had boasted so first."""
    turns = belief.nuclear_used.get(civ, ())
    if not turns and civ not in belief.nuclear_armed and civ not in belief.nuclear_able:
        return 0.0
    hostile = 1.0 if belief.at_war_with(civ) else belief.hostility(civ)
    if hostile <= 0.0:
        return 0.0
    if not turns:
        return (NUCLEAR_BOAST_RATE if civ in belief.nuclear_armed else NUCLEAR_ABLE_RATE) * hostile
    recent = sum(1 for t in turns if 0 <= belief.turn - t <= NUCLEAR_MEMORY) / NUCLEAR_MEMORY
    lasting = len(turns) / max(NUCLEAR_MEMORY, belief.turn - min(turns) + 1)
    repeat = NUCLEAR_REPEAT_RATE if len(turns) >= 2 and belief.turn - max(turns) <= NUCLEAR_MEMORY else 0.0
    return max(recent, lasting, repeat) * hostile


def nuclear_rate(belief: Belief, where: Position) -> float:
    """The nuclear strikes a turn to be expected on our city at `where`: SIGHTED_STRIKES for each enemy nuclear
    weapon seen lately within twice INTERCEPT_REACH, and for each power that has used them or boasted of them
    (nuclear_rate_of) and stands within that reach - a city of theirs known or a unit of theirs seen lately - its
    rate shared among our cities it reaches by their size (_stake_share). The missile itself is seldom seen before it lands: b704 (Prince) lost 84 → 43 cities to 49
    strikes, none sighted, no SDI built."""
    sighted, powers = nuclear_rate_parts(belief, where)
    return sighted + powers


def nuclear_rate_parts(belief: Belief, where: Position) -> tuple[float, float]:
    """nuclear_rate in its two parts: the enemy nuclear weapons sighted near (SIGHTED_STRIKES each, gone with the
    sighting) and the powers' rates shared among the cities they reach."""
    reach = 2 * INTERCEPT_REACH
    seen = sum(1 for s in belief.sightings if belief.at_war_with(s.owner) and belief.distance(s.position, where)
               <= reach and (k := belief.knowledge.unit(s.kind)) is not None and is_nuclear(k))
    rate = 0.0
    for civ in sorted({*belief.nuclear_used, *belief.nuclear_armed, *belief.nuclear_able}):
        if (of := nuclear_rate_of(belief, civ)) <= 0.0:
            continue
        reached = _reached_by(belief, civ, reach)
        if where in reached:
            rate += of * _stake_share(belief, reached, where)
    return SIGHTED_STRIKES * seen, rate


def _stake_share(belief: Belief, reached: frozenset[Position], where: Position) -> float:
    """The share of a power's strikes on our cities in its reach that falls on `where`: by the city's size among
    theirs - a missile goes for what it takes most of, not for each city alike. Shared by head count, one power's
    0.2 strikes a turn came to 1/70 of it a city and an SDI Defense worth 11-42 against a Mech. Inf.'s 37, and b1113
    s1 had none standing before t452, 26 turns after the first strike (program F5)."""
    sizes = {c.position: max(1, c.size) for c in belief.world.cities if c.position in reached}
    total = sum(sizes.values())
    return sizes.get(where, 0) / total if total > 0 else 0.0


def stack_strike_rate(belief: Belief, at: Position) -> float:
    """The nuclear strikes a turn to be expected on a stack of our units gathered at `at` (a campaign's staging city,
    a loaded ship in port or at sea, a stack waiting in the field): each power that has used them or boasted of them
    (nuclear_rate_of) and reaches `at` - a city of its known or a unit of its seen lately within twice
    INTERCEPT_REACH - at its whole rate, not shared among our cities as nuclear_rate shares it: the strikes go for
    the stack. b1113 t400-500 (h577a-h579b): 17 of 18 losses of three or more of a campaign's tagged units in one
    turn came in a turn a nuclear use was heard of (that turn or the one before), with CASUALTY notices of 0-2
    (h579a t434: 142 → 129 units, 511 → 504 citizens, 'Clean Up Pollution' jobs 7 → 13 - the Izumo force of six
    Howitzers at the home port gone at once). Off our cities as on them: h602d's war ferry #591 and its AEGIS escort
    were gone at sea at (100,82) t440, nothing hostile seen near, the turn a nuclear use was heard of."""
    rate = 0.0
    reach = 2 * INTERCEPT_REACH
    for civ in sorted({*belief.nuclear_used, *belief.nuclear_armed}):
        if (of := nuclear_rate_of(belief, civ)) > 0.0 and _reaches(belief, civ, at, reach):
            rate += of
    return rate


_REACHES: list[tuple[Belief, dict[tuple[int, Position, int], bool]]] = []


def _reaches(belief: Belief, civ: int, at: Position, reach: int) -> bool:
    """Whether a base of the power's (_bases_of) lies within `reach` of `at` - kept for the one belief it was last
    counted on (the waiting units' shelters ask it of many tiles a turn)."""
    if not _REACHES or _REACHES[0][0] is not belief:
        _REACHES[:] = [(belief, {})]
    kept = _REACHES[0][1]
    key = (civ, at, reach)
    if key not in kept:
        kept[key] = any(belief.distance(b, at) <= reach for b in _bases_of(belief, civ))
    return kept[key]


def route_strike_rate(belief: Belief, way: Sequence[Position]) -> float:
    """The nuclear strikes a turn to be expected on a stack moving along `way` (the points of a crossing,
    convoy.route): stack_strike_rate's mean over its points - the turns of a crossing are spread along it."""
    return sum(stack_strike_rate(belief, p) for p in way) / len(way) if way else 0.0


def nuclear_toll(belief: Belief, civ: int, horizon: float) -> float:
    """What the power's nuclear strikes are expected to take of our cities over `horizon` turns (nuclear_rate_of,
    shared among the cities it reaches; defence.strike_loss at a security of one, the guards left out): what its
    removal spares - a city of its taken (campaign.target_value) takes its share of the weapons' bases away."""
    of = nuclear_rate_of(belief, civ)
    reached = _reached_by(belief, civ, 2 * INTERCEPT_REACH) if of > 0.0 else frozenset()
    if not reached:
        return 0.0
    sizes = {c.position: c.size for c in belief.world.cities}
    return of * horizon * sum(defence.strike_loss(sizes[p], 1.0, 0.0) for p in reached) / len(reached)


def realm_strike_loss(belief: Belief, security: float, shielded: frozenset[Position], horizon: float) -> float:
    """What the nuclear strikes to be expected take of the realm over `horizon` turns: each city's chance of one
    (nuclear_chance) times what it takes (defence.strike_loss: half its citizens at `security`, its guards), none
    under an SDI Defense's shield (`shielded`: our cities that hold one) - the term a war's price and a pause's
    worth carry beside the assaults' (bot._realm_loss): a pause with a power that has used them spares only what its
    word is worth (Belief.NUCLEAR_HOSTILITY)."""
    if not belief.nuclear_used and not belief.nuclear_armed and not belief.nuclear_able and not any((k := belief.knowledge.unit(s.kind)) is not None and is_nuclear(k)
                                           for s in belief.sightings):
        return 0.0
    out = 0.0
    for c in belief.world.cities:
        if sdi_covered(c.position, shielded, belief.distance):
            continue
        chance = nuclear_chance(belief, c.position, horizon)
        if chance > 0.0:
            guards = sum(float(g.cost) for u in belief.defenders_at(c.position) if (g := belief.stats(u)) is not None)
            out += chance * defence.strike_loss(c.size, security, guards)
    return out


def sdi_covered(at: Position, shields: Iterable[Position], distance: Callable[[Position, Position], int]) -> bool:
    """Whether an SDI Defense in one of the cities at `shields` covers the tile `at` (SDI_RADIUS)."""
    return any(distance(s, at) <= SDI_RADIUS for s in shields)


_REACHED: dict[tuple[int, int, int], tuple[Belief, frozenset[Position]]] = {}
_BASES: dict[tuple[int, int], tuple[Belief, tuple[Position, ...]]] = {}


def _bases_of(belief: Belief, civ: int) -> tuple[Position, ...]:
    """Where the power's strikes may come from: its cities known and its units seen lately - kept for the belief it
    was counted on."""
    key = (id(belief), civ)
    kept = _BASES.get(key)
    if kept is not None and kept[0] is belief:
        return kept[1]
    out = tuple(sorted({c.position for c in belief.world.known_cities if c.owner == civ}
                       | {s.position for s in belief.sightings if s.owner == civ}))
    if len(_BASES) > 16:
        _BASES.clear()
    _BASES[key] = (belief, out)
    return out


def _reached_by(belief: Belief, civ: int, reach: int) -> frozenset[Position]:
    """Our cities within `reach` of a city of the power's known or a unit of its seen lately - kept for the belief
    it was counted on (every city's build list asks)."""
    key = (id(belief), civ, reach)
    kept = _REACHED.get(key)
    if kept is not None and kept[0] is belief:
        return kept[1]
    bases = [c.position for c in belief.world.known_cities if c.owner == civ] \
        + [s.position for s in belief.sightings if s.owner == civ]
    out = frozenset(c.position for c in belief.world.cities
                    if any(belief.distance(b, c.position) <= reach for b in bases))
    if len(_REACHED) > 8:
        _REACHED.clear()
    _REACHED[key] = (belief, out)
    return out


def nuclear_chance(belief: Belief, where: Position, horizon: float) -> float:
    """The chance a nuclear weapon lands on our city at `where` within `horizon` turns (nuclear_rate, as a Poisson
    rate)."""
    return 1.0 - math.exp(-nuclear_rate(belief, where) * horizon)


def sdi_urgent(belief: Belief, where: Position, building: "ImprovementKey | None") -> bool:
    """Whether the city's SDI Defense under way is a purchase as urgent as a missing guard (program F5): a power has
    struck with nuclear weapons, and the city lies where strikes are expected (nuclear_rate). b1113 s1 lost cities to
    strikes from t424 and had no SDI standing before t452, its SDI orders bought at the ordinary hurdle."""
    return building is ImprovementKey.SDI_DEFENSE and bool(belief.nuclear_used) and nuclear_rate(belief, where) > 0.0
