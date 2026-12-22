"""How much defence a city needs, what it has, and what more is worth - plus the guard posts outside the cities.

Defence is bought in the same currency as everything else: shield equivalents of present value. Three numbers per
city say what to do.

  **Pressure** - what could come. Every remembered foreign unit contributes what it could bring to bear
  (`belief.threat_terms`), but a raider can only sack one city, so its strength is *shared* between the cities
  within its reach, nearest first. A city with neighbours around it therefore carries a smaller share than one
  standing alone: the neighbours are both flypaper and, when they lie in the way, a barrier.

  **Strength** - what stands there. Each defender counts its defence value, multiplied by the ground (hills, a
  river), by city walls, and by being fortified or veteran. The strongest defends the city, so it counts fully and
  the rest count for a share of theirs (SPARE): they matter for the second attack, not the first. Neighbouring
  cities add their own strength, discounted by the distance the reinforcement would have to walk.

  **At stake** - what is lost if the city falls: a value that grows with its size.

From these comes the risk of losing the city, `risk = need / (need + strength)`, and the worth of more defence:
the risk it takes away, times what is at stake. That number is comparable with a settler's or a library's, so the
broker and the allocator can weigh a guard against a granary - and a musketeer against two warriors, since the
comparison is per point of defence, not per unit. Which guard to buy in an emergency is weighed by the duel besides
(`duel_worth`): each defender a life against the assaults of the strongest attacker the city may meet.

Guard posts: ground outside the cities worth holding with a fortified defender.

A city's own garrison answers an attack that has already arrived. Some ground answers it earlier: a pass between
mountains, an isthmus, the one forest a raider must cross to reach the irrigated land. A unit that stands there
fortified both fights with the terrain on its side and, through the zone of control, keeps an enemy from walking
past it into the fields.

Posts are expensive - a defender on a post is a defender not in a city - so the plan puts one only where

    a threat is on its way (belief.threat at the tile), the ground favours the defender (TERRAIN_DEFENSE),
    it is narrow (few land neighbours: what passes here has nowhere else to go), and
    what lies behind it is worth keeping (tiles our cities work),

and only as many posts as `limit` allows. Pure: `posts()` takes the belief and gives the places.
"""
from __future__ import annotations

import functools
import math
from dataclasses import dataclass, field, replace
from typing import Callable, Iterable, Mapping, Sequence

from civ2bot.civilopedia import (CITY_WALLS, COASTAL_FORTRESS, HORSE_MOVES, SAM_BATTERY, VS_HORSE, Fighter,
                            attack_odds, is_mounted)
from civ2bot import civilopedia
from civ2bot.rulebook import Ability, Domain, ImprovementKey
from civ2bot.kit import Sighting
from civ2bot.world import City, Position, Unit, UnitOrders
from .belief import PARADROP_REACH, THREAT_HORIZON, Belief, RAID_FADE
from .opponents import Opponent
from . import strike
from .knowledge import Role, UnitStats
from .value import Weights

WALLS = CITY_WALLS                   # City Walls treble a defender's strength against ground attacks (the rules')
SAM = SAM_BATTERY                    # a SAM Missile Battery doubles it against aircraft and missiles ...
COASTAL = COASTAL_FORTRESS           # ... and a Coastal Fortress against ships
QUIET_WORKS_SHARE = 0.25             # the share of a work's duel worth counted in a realm at war with nobody and under
                                     # no threat (H29): a work takes a few turns or some gold, and the signs of a war
                                     # (threat_scale) come before it - what is left is the chance an attack comes first;
                                     # counted in full the quiet realms began works at 9x the risk curve's rate (b549 s3:
                                     # City Walls for 4 over Capitalization)
FORTIFIED = civilopedia.FORTIFIED      # a unit that has dug in (the rules')
VETERAN = civilopedia.VETERAN
SPARE = 0.4                          # a defender beyond the strongest counts this much: the first one takes the blow
COVER = 1.6                          # defence points wanted per point of pressure
REINFORCE = 0.7                      # a neighbouring city's strength counts this much per move away (over the
                                     # roads; a railroad counted a move: its guards still have to come), shared among
                                     # the cities that count on it
REINFORCE_REACH = 6                  # ... and not at all beyond this
SHARE_DECAY = 0.6                    # how a raider's strength is shared out: this much less per move to the city
SOFT = 1.0                           # keeps the risk finite when nothing stands in the city
PRESENCE = 2.5                       # what holding a city at all is worth beyond the strength of whoever holds it
UNSEEN = 0.8                         # pressure every city carries for what we have not seen (a rising from the fog)
UNSEEN_COAST = 0.6                   # ... and more where a landing can come out of the sea
RAIL_EXPOSURE = 0.5                  # pressure a city carries, unseen, by the means our enemies may have of reaching it:
RAIL_REACH = 20                      #   on a railroad, from a hostile city on the same continent this near;
PARA_EXPOSURE = 0.4                  #   by parachute (Paratroopers), from one this near, over the sea too;
PARA_REACH = PARADROP_REACH
AIR_EXPOSURE = 0.4                   #   from the air (bombers), from one this near;
AIR_REACH = 12
LANDING_EXPOSURE = 0.4               #   from the sea (Marines and transports), on the coast, from one this near
LANDING_REACH = 16
COAST_FROM = 60                      # turns before raiders come by sea
NEIGHBOUR_REACH = 8                  # moves from a hostile power's city to ours within which its war counts here
NEIGHBOUR_DECAY = 0.75               # ... falling this much per move, so a border city carries most of it
LANDING = 6.0                        # pressure a barbarian landing announced near a city puts on it ...
LANDING_TURNS = 4                    # ... for this many turns: the party is ashore and marching, out of our sight
RAID_MEMORY = 50                     # turns over which the landings announced near our cities give the coast's raid rate
RAID_HORIZON = 10                    # ... and the turns a coastal city's guard must stand for: the alarm comes 1-2 turns
                                     # before the fall, and a guard sent or bought then comes too late (sea_raid)
AT_WAR = 6.0                         # pressure a power at war with us puts on the city nearest to it
LATENT = 2.0                         # ... and a power not at war, at full hostility: a neighbour's city is a standing
                                     # threat whatever its treaty, the garrisons are sized for the day it is broken
                                     # (b146: 38 cities garrisoned for a long peace, 14 lost in the war that ended it)
LATENT_CAP = 1.5                     # ... and at most this much: a second guard's worth, never a war's
FORCE_SCALE = 6.0                    # attack strength of theirs seen about that doubles the latent pressure
CITY_SIZE_SCALE = 10.0               # a neighbour's city's size that doubles it: production is armies
HORDES_SCALE = 0.5                   # the coast's unseen pressure, per barbarian unit seen about of late
WEAK_PER_RANK = 0.15                 # latent pressure grows this much per rank we stand below the best in Military
                                     # Service: the AI takes weakness for an invitation (strategy-guides: ATT, STUPID)
STAKE_BASE = 120.0                   # present value lost with a city, plus ...
STAKE_PER_SIZE = 50.0                # ... this much per citizen: a city is worth far more than founding one
LAST_CITIES_STAKE = 3.0              # ... times this for a realm down to its last one or two
MAX_GARRISON = 4                     # defenders the plan will ask for in one city
POST_REACH = 2                       # moves from the city: a post stands in front of it, not away in the wild
MIN_VALUE = 6.0                      # a post worth less than this is not worth a defender
SIDES = 8                            # neighbours of a tile
DUEL_HIT_POINTS = 10                 # the hit points both sides of the duel are counted with (fall): a unit of the
                                     # early ages' one Civilopedia hit point, firepower one
ERA_ATTACK_SHARE = 0.75              # what the attacker a city expects is, where none was seen, of our own best: the
                                     # peoples stand near each other in the race (as the means of coming unseen do)
ATTACKER_MEMORY = 30                 # turns a hostile attacker seen stands for what its people may send
ASSAULTS_PER_ATTACKER = 3.0          # assaults each attacker's worth of evidence stands for in the duel (fall): the
                                     # threat looks THREAT_HORIZON turns ahead, and a stack strikes every turn of it
FRONT_FIGHTS = 3                     # H195 rev 2: the most fights one attacker of the front makes on a city in a turn
                                     # (its moves; a Howitzer 2)
AI_PRESS_MARGIN = 4.0                # H195 rev 5: the game's AI makes a further fight with an attacker that has won
                                     # one only while the combat hit points it has lost are at most 10 for each move
                                     # it has left, less this for one of firepower one (0 for firepower two, the
                                     # Howitzer) - the second machine's L113: Armor (3 moves) pressed with 11-16 lost
                                     # at two moves left (34/34) and never with 7-10 at one (0/25), Dragoons and
                                     # Cavalry to 5-6 at one, Howitzers to 9-10 at one (L105: 20 of 30 left, 13/13;
                                     # 19 or less 0/53). Rev 3's two thirds of its hit points left read the Armor's
                                     # 59 decisions in 89 right at two moves left and 64 in 89 at one; this rule 365
                                     # of the 369 won fights in L105, L112 and L113. A player's attacker is taken to
                                     # press on always (cautious; `Front.press` None)
AI_PRESS_TIE = 0.5                   # H195 rev 6: the chance a firepower-one attacker of the game's AI presses on with
                                     # its hit points lost exactly at AI_PRESS_MARGIN's line - the second machine's
                                     # L120 (out of rev 5's data): 68 of 71 won fights read right, the 3 misses all at
                                     # the line, where Armor and Cavalry pressed 3 of 6; a Howitzer (firepower two) at
                                     # its line pressed 13 of 13 (L105) and keeps pressing there
AI_ONE_MOVE_SHARE = 0.6              # H195 rev 4: the share of the game's AI's one-move attackers beside a city that
                                     # fight it in a turn - L107: Artillery beside walled Valladolid fought 0.5 a unit
                                     # at two adjacent, 0.7 at three, and the phase emptied none of the 0/96 walled
                                     # reps with H <= 2 or N >= 2 rev 3 read up to 0.92 (captures came within three
                                     # phases); two-move attackers fought every one (L104, L105). The fall the front
                                     # reads is the next phase's: every consumer (sortie, counterstrike, guards
                                     # wanted) acts again before the phase after it
FRONT_ROUNDS = 10                    # H195 rev 3: the rounds a Civilopedia hit point lasts in the front's duel (the
                                     # game's combat hit points; `_front_fall_whole`)
FRONT_PRUNE = 1e-6                   # H195 rev 3: a turn's states of the front's duel less likely than this are dropped
FRONT_STANDING = 1e-4                # ... and once the city stands in no more than this share, the rest are not fought
FRONT_STATES = 300                   # ... and where a city stands in more states than this after an attacker, its
FRONT_WEAR_LEVELS = 6                # worn guards' rounds left are read to this many levels (then, still too many, the
                                     # likeliest states alone, given the rest's share): a city of guards that mostly
                                     # win wears each a little differently, and the states grew past a million (four
                                     # guards against twelve weak attackers 48 s, more a watchdog's 360 s in one turn:
                                     # b178 s2 t361). The levels read it truer than the pruning did (0.97 against
                                     # 0.91; 0.96 pruned at 1e-8)
MAX_FRONT_ATTACKERS = 12             # H195 rev 2: the attackers of the front counted in one turn's duel (`_front_fall`)
FUTILE_LOOK = 3                      # H215: the guards more a city in danger on the front is weighed with - one guard of
                                     # several that together could hold it is no futile one (`Standing.futile`)
FUTILE_FALL = 0.5                    # H215: a city held that falls at least this likely in the front's next phase ...
FUTILE_DROP = 0.1                    # ... and loses less than this off its fall with FUTILE_LOOK such guards more is not
                                     # held by a guard bought in an emergency: the guard does not change the fall
FUTILE_SAY = 0.3                     # H215: an emergency guard's front fall at least this is said though not futile
CITY_HEAL = 1.0 / 3.0                # the share of its hit points a unit regains a turn in a city without a Barracks (Civ2
                                     # rules: a third in a city, all of it with the Barracks of its kind)
COUNTER_SHARE = 0.25                 # the share of the stake at risk a guard's attack may win back (counter_worth)
INCITE_BASE = 1000                   # the gold the game adds to the owner's treasury in a revolt's price (incite_price)
INCITE_UNKNOWN = 0.5                 # H166: the chance a people whose treasury no embassy shows can pay a revolt's price
# H39, a counter-attack valued in the duel (h36a/h36b, b577's Romans t455-475: 43 cities fell to stacks of veteran
# Howitzers at 108, which walls do not stop and which beat Riflemen (8) and Mech. Inf. (18) alike - while 93 Riflemen
# were bought as guards, every one a life the Howitzer takes. In the open the Howitzer defends at 12 (18 veteran) and
# its whole stack dies with it; an Armor beside the city wins that fight nearly always. The old counter worth weighed
# our attack against their attack (A / (A + 108)), so an Armor counted a fifth of the stake's share and Riflemen half
# of that. On the arm a guard's attack is worth its odds against the strongest attacker's defence in the open, times
# what one attacker's worth of assaults fewer takes off the city's chance of falling (`fall`), times the stake.
# H27, a threat met before it lands (threat_level): the Prince seats fell after t350 to two or three peoples declaring
# war within six turns, their fronts taking neighbouring cities one to six a turn, and in 75% of the falls no enemy
# stack had been seen within three tiles in the twenty turns before (Paratroopers, rail, Marines). What a player sees
# coming is the declarations, the foreign units about growing in number, a drop or a landing, a city lost:
THREAT_WINDOW = 10                   # turns over which the wars declared, the drops and landings and the cities lost count
THREAT_WAR = 0.5                     # the level each war declared on us within the window adds ...
THREAT_RISE = 1.0                    # ... the rise of the hostile units seen about, as a share over THREAT_RISE_TURNS ...
THREAT_RISE_TURNS = 15
THREAT_RISE_BASE = 8                 # ... counted from at least this many (a handful seen about is no trend)
THREAT_DROP = 0.3                    # ... each Paratroopers or Marines seen within PARA_REACH of our cities, each landing
THREAT_LOST = 0.0                    # ... each city of ours lost: nothing (H37) - read in the destroyed seats of H27's
                                     # arm, the losses were 41-62 % of the level while it stood above the floor, so the
                                     # scale rose at or after the first fall and held at its cap through the collapse;
THREAT_MENACE = 0.25                 # ... and each menace an emissary or the game voices: a tribute or an advance
                                     # demanded of us, our troops wanted out of their land - the pretexts a war follows
                                     # (b562 s1: the Spanish demanded three advances t440-448, refused, and declared;
                                     # 25 of 28 cities held by guards of an earlier age, 10 of 16 fell empty)
THREAT_FLOOR = 0.5                   # the level below which the realm is at its ordinary watch (scale 1) ...
THREAT_CAP = 2.0                     # ... and the most the scale multiplies the evidence by (3 under H27: every city
                                     # within NEIGHBOUR_REACH of a war asked for two guards or more, 42 % against 19 %)
THREAT_FRONT_REACH = 3               # H37: the moves from a city at war within which the threat multiplies its war
                                     # pressure - the front; farther in, the cities are sized as in a quiet realm
ONE_TURN_REACH = 3                   # H198 v8: the moves from a city at war within which its units are at ours the
                                     # turn after (a modern ground unit's moves; `one_turn_evidence`)


@dataclass(frozen=True)
class Post:
    position: Position
    city: Position                   # the city the post stands in front of
    value: float                     # shield equivalents per turn, the same scale as a garrison's worth


def _narrowness(belief: Belief, position: Position) -> float:
    """1 on open ground, up to 2 where the land is a single step wide."""
    land = sum(1 for n in belief.world.map.adjacent(position)
               if (t := belief.tile(n)) is not None and t.terrain.is_land)
    return 1.0 + (SIDES - land) / SIDES


def posts(belief: Belief, weights: Weights, limit: int) -> tuple[Post, ...]:
    """The places worth a fortified guard, best first, at most `limit` of them."""
    if limit <= 0:
        return ()
    worked = belief.worked_by_cities
    out: list[Post] = []
    for city in belief.world.cities:
        if belief.threat(city.position) <= 0:
            continue                                       # a quiet city needs no guard in front of it
        best: Post | None = None
        for p in belief.world.map.city_radius(city.position):
            d = belief.distance(p, city.position)
            t = belief.tile(p)
            if not 1 <= d <= POST_REACH or t is None or not t.terrain.is_land or p in belief.foreign_occupied:
                continue
            if belief.my_city_at(p) is not None or belief.foreign_city_at(p) is not None:
                continue
            here = belief.threat(p)
            if here <= 0:
                continue                                   # nothing comes this way
            defence = civilopedia.terrain_defense(t.terrain, t.river)
            behind = sum(1 for n in belief.world.map.adjacent(p) if n in worked) / SIDES
            value = here * defence * _narrowness(belief, p) * (1.0 + behind) * weights.security
            if value >= MIN_VALUE and (best is None or value > best.value):
                best = Post(p, city.position, value)
        if best is not None:
            out.append(best)
    out.sort(key=lambda post: (-post.value, post.position))
    taken: set[Position] = set()                           # two cities may want the same ground: one guard is enough
    chosen: list[Post] = []
    for post in out:
        if post.position not in taken:
            taken.add(post.position)
            chosen.append(post)
    return tuple(chosen[:limit])


def strength_of(stats: UnitStats | None, ground: float, walls: bool, veteran: bool = False, horse: float = 0.0) -> float:
    """What a defender of this kind would be worth in the city once it has dug in. `horse`: the share of the attack
    seen that is mounted (Standing.horse), which a defender doubled against horse holds twice against."""
    if stats is None:
        return 0.0
    return stats.defense_value * ground * (WALLS if walls else 1.0) * FORTIFIED * (VETERAN if veteran else 1.0) \
        * horse_factor(stats, horse)


HORSE_BONUS = VS_HORSE             # a defender doubled "vs horse" gains half its defence against a mounted attacker
                                   # (civilopedia.is_mounted: the game's own test)


def horse_share(attackers: "Iterable[tuple[UnitStats, int]]") -> float:
    """The share of the attack seen that comes on horseback, 0..1: the mounted attackers' attack values over all the
    ground attackers' (the hostile units seen, each with its damage). What a defender doubled against them is worth
    in the expected duel."""
    total = mounted = 0.0
    for s, damage in attackers:
        if s.domain is not Domain.GROUND or s.attack <= 0:
            continue
        total += s.attack_value
        mounted += s.attack_value if is_mounted(s, damage) else 0.0
    return mounted / total if total > 0.0 else 0.0


def horse_factor(stats: UnitStats, horse: float) -> float:
    """What a defender's value is multiplied by against the attack seen: 1 + HORSE_BONUS x the mounted share for one
    doubled against horse (Pikemen), else 1. b698 (King) never researched Feudalism against Knights: its Pikemen read as the
    Phalanx it had (both defence 2), the research term and the guards' choice blind to the doubling."""
    return 1.0 + HORSE_BONUS * horse if Ability.DOUBLE_DEFENSE_VS_HORSE in stats.abilities else 1.0


def unit_strength(unit: Unit, stats: UnitStats | None, ground: float, walls: bool, horse: float = 0.0) -> float:
    """One defender's strength in the city: its defence value, the ground it stands on, its walls and its state -
    and, for one doubled against horse (Pikemen), the mounted share `horse` of the attack seen (horse_factor)."""
    if stats is None:
        return 0.0
    hurt = 1.0 - min(0.9, unit.damage / max(1, stats.hit_points * 10))
    state = VETERAN if unit.veteran else 1.0
    if unit.orders in (UnitOrders.FORTIFIED, UnitOrders.FORTIFYING):
        state *= FORTIFIED
    return stats.defense_value * ground * (WALLS if walls else 1.0) * state * hurt * horse_factor(stats, horse)


def horse_seen(belief: Belief) -> float:
    """The share of the hostile attack seen that is mounted: horse_share over the units seen of every people with
    any hostility towards us. One reading for the cities' standings, the research and the guards' choice."""
    knowledge = belief.knowledge
    return horse_share((s, u.damage) for u in belief.sightings if belief.hostility(u.owner) > 0.0
                       and (s := knowledge.unit(u.kind)) is not None)


HORSE_NEAR = HORSE_MOVES * THREAT_HORIZON  # tiles: the hostile attackers seen this near a city are the attack it faces


def horse_near(belief: Belief, position: Position, realm: float) -> float:
    """The share of the attack facing this city that is mounted: horse_share over the hostile ground attackers seen
    within HORSE_NEAR tiles of it, each weighted SHARE_DECAY a tile as the threat is shared out - a city facing only
    foot has none, though Knights stand at the realm's other end. With no attacker seen that near, the realm's share
    `realm` (horse_seen): what may come is the mix seen elsewhere."""
    knowledge = belief.knowledge
    total = mounted = 0.0
    for u in belief.sightings:
        if belief.hostility(u.owner) <= 0.0 or (d := belief.distance(u.position, position)) > HORSE_NEAR:
            continue
        s = knowledge.unit(u.kind)
        if s is None or s.domain is not Domain.GROUND or s.attack <= 0:
            continue
        weight = SHARE_DECAY ** d * s.attack_value
        total += weight
        mounted += weight if is_mounted(s, u.damage) else 0.0
    return mounted / total if total > 0.0 else realm


@dataclass(frozen=True)
class Means:
    """How our enemies may reach a city beyond what we see of them, each 0..1: the era's means - the advances that
    bring them, judged by our own (the peoples stand near each other in the race), or their units seen."""
    rail: float = 0.0
    para: float = 0.0
    air: float = 0.0
    landing: float = 0.0


def exposure(belief: Belief, position: Position, means: Means, at_war_only: bool = False) -> float:
    """The pressure a city carries for what it may meet without our seeing it coming: a railroad brings an army from
    a hostile city on the continent in a turn, diplomats walk through the zones of control, paratroopers drop from a
    city within reach, bombers fly from one, marines land on the coast. Each by the hostility of the nearest people
    able to - never nothing where an enemy is near, if seldom much. `at_war_only`: the peoples at war with us alone
    (the posture's evidence: a war with a people that has railroads is never quiet for not seeing it)."""
    here = belief.continent(position)
    coastal = belief.is_coastal(position)
    out = 0.0
    for means_of, weight, reach, same_land, coast_only in (
            (means.rail, RAIL_EXPOSURE, RAIL_REACH, True, False), (means.para, PARA_EXPOSURE, PARA_REACH, False, False),
            (means.air, AIR_EXPOSURE, AIR_REACH, False, False), (means.landing, LANDING_EXPOSURE, LANDING_REACH, False, True)):
        if means_of <= 0 or (coast_only and not coastal):
            continue
        hostile = max((belief.hostility(k.owner) for k in belief.world.known_cities
                       if (not at_war_only or belief.at_war_with(k.owner))
                       and belief.distance(k.position, position) <= reach
                       and (not same_land or belief.continent(k.position) == here)), default=0.0)
        out += weight * means_of * hostile
    return out


def heal_turns(wear: float, barracks: bool) -> int:
    """The turns a unit worn by `wear` (a share of its hit points) takes to heal in one of our cities: a Barracks
    restores it in one turn, otherwise the city gives back CITY_HEAL of its hit points a turn; 0 unhurt."""
    if wear <= 0:
        return 0
    return 1 if barracks else math.ceil(min(1.0, wear) / CITY_HEAL - 1e-9)


@dataclass(frozen=True)
class Front:
    """H195: how the strongest attacker shown, of a power at war with us, fights a city (`front_attacker`) - the
    duel (`Standing.fall`) counted in its own terms rather than in attack values."""
    hit_points: int                  # Civilopedia hit points (10 combat hit points each)
    firepower: int
    fights: int                      # the most fights one makes on the city in a turn (its moves, FRONT_FIGHTS)
    walls_ignored: bool              # City Walls do not stop it (the Howitzer): the guards are counted without them
    press: float | None              # rev 5: a further fight after a won one only while its combat hit points lost
                                     # are at most 10 a move it has left less this (the game's AI: AI_PRESS_MARGIN at
                                     # firepower one, 0 above); None, every fight it can make (a player)
    share: float = 1.0               # H195 rev 4: the chance each attacker fights at all in the turn (AI_ONE_MOVE_SHARE
                                     # for the game's AI's one-move attackers; 1 for the rest and for a player)

    def said(self) -> str:
        """The front in the log's words: hit points, firepower, fights a turn and whether City Walls stop it (one
        fight with the walls not counted is a bomber's front, `_front_of`)."""
        return (f"{self.hit_points} hp, firepower {self.firepower}, {self.fights} fight(s)"
                f"{', walls not counted' if self.walls_ignored else ''}")


@dataclass(frozen=True)
class Standing:
    """A city's defence: what bears on it, what stands there, and what is lost if it falls."""
    city: str                        # the city's name, for the log
    position: Position               # ... and its tile, which the standings are keyed by
    strength: float                  # what stands in the city itself
    support: float                   # what neighbouring cities could send, discounted by the walk
    pressure: float                  # the city's share of what could come, the unseen included
    evidence: float                  # ... of it, what there is evidence for: units seen, and powers at war nearby
    at_stake: float                  # present value lost with the city
    ground: float                    # what the city's own tile multiplies a defender by
    walls: bool
    attacker: float = 0.0            # the attack of the strongest attacker the city may meet (veterans counted), 0
                                     # where none is known: the duel (`duel_worth`) is then left out
    guards: tuple[float, ...] = ()   # each defender's strength in the city, the strongest first
    # H29, the defensive works valued in the duel: the strongest attacker shown that each work stops (City Walls:
    # ground units that do not ignore them; a SAM battery: aircraft and missiles; a Coastal Fortress: ships), 0 where
    # none is known or the duel is off for the works
    walled_attacker: float = 0.0
    air_attacker: float = 0.0
    sea_attacker: float = 0.0
    works_share: float = 1.0         # the share of the works' duel worth counted (QUIET_WORKS_SHARE in a quiet realm)
    attacker_open: float = 0.0       # H39: the strongest attacker's defence in the open (veterans counted), 0 unknown
    counter_duel: bool = False       # H39's arm: a guard's attack valued in the duel (counter_worth)
    horse: float = 0.0               # the share of the attack facing it that is mounted (horse_near): what a defender
                                     # doubled against horse is weighed by here (strength_of, unit_strength)
    ship: float = 0.0                # of `at_stake`, our spaceship's: the capital's fall destroys it (`standings`' ship)
    attacker_scale: float = 1.0      # H85: the strongest attacker's hit points x firepower - the evidence is counted in
                                     # bare attack (Belief.attack_strength), the attacker in attack_value; 1 off the arm
    duel_build: bool = False         # H107's arm: a further guard asked for and built at the better of the curve's
                                     # worth and the duel's (`further_worth`)
    danger: float | None = None      # of `evidence`, what is evidence of a threat: the attackers on the threat map,
                                     # the powers at war (and those that took a city of ours of late), the alarms -
                                     # not the neighbours' latent pressure short of war; None: all of it (`threat`)
    duel_danger: bool = False        # H120's arm: a city's danger on the evidence is the greater of the risk curve's
                                     # and the duel's fall on the threat (`danger_seen`, `under_attack`)
    front: Front | None = None       # H195's arm: the strongest attacker the city may meet is one shown by a power at
                                     # war with us - the duel against it is fought in its own terms (`fall`)

    @property
    def walls_ignored(self) -> bool:
        """H195: the strongest attacker the city may meet is of the front and City Walls do not stop it."""
        return self.front is not None and self.front.walls_ignored

    @property
    def threat(self) -> float:
        """The evidence of a real threat to the city (`danger`; the whole evidence where it is not told apart)."""
        return self.evidence if self.danger is None else self.danger

    @property
    def need(self) -> float:
        return COVER * self.pressure

    @property
    def shortfall(self) -> float:
        return max(0.0, self.need - self.strength - self.support)

    def risk(self, extra: float = 0.0) -> float:
        """The chance of losing the city, with `extra` defence points added."""
        return self._risk(self.need, extra)

    def risk_seen(self, extra: float = 0.0) -> float:
        """The same, counting only what there is evidence for: units we have laid eyes on, and the neighbours at war
        with us. Every city carries some pressure for the merely unknown, and a new one would else always look lost -
        but a power that has declared war on us and has cities eight moves away is not a guess. `extra`: defence
        points added (what one more guard would take off it)."""
        return self._risk(COVER * self.evidence, extra)

    def duel_seen(self) -> float:
        """The chance the city falls on the duel (`fall`) to the assaults its threat alone stands for (`danger`, as
        H107's further guard counts them), held by the guards there now: 0 where no attacker is known or no threat."""
        return self.fall(self.guards, evidence=self.threat) if self.threat > 0.0 else 0.0

    def danger_seen(self) -> float:
        """The city's danger on the evidence: the risk curve's (`risk_seen`), and on H120's arm (`duel_danger`) the
        duel's where it is more (`duel_seen`) - one model with the guard's worth, which since H107 is the duel's. The
        curve alone read Lugdunum (b1214 s1) at 0.35 even empty while the duel asked 3 guards, and the city turned its
        Temple to a Cannon for a campaign 15 tiles off and fell two turns later."""
        curve = self.risk_seen()
        return max(curve, self.duel_seen()) if self.duel_danger else curve

    def under_attack(self, bar: float) -> bool:
        """Whether the city stands at real risk on the evidence, short of what it needs (`bar`: broker.UNDER_ATTACK):
        the curve's risk at the bar with a shortfall on the curve, or on H120's arm the duel's fall at the bar - the
        duel's own shortfall (a further guard takes a life's share off it, `further_worth`)."""
        if self.risk_seen() >= bar and self.shortfall > 0:
            return True
        return self.duel_danger and self.duel_seen() >= bar

    def _risk(self, need: float, extra: float) -> float:
        """An empty city is a different thing from a weakly held one.

        A passing enemy sees whether a city is defended; it does not see by what. So the first unit through the gate
        buys more than its own defence value - it takes the city out of the class that invites an attack at all -
        and a cannon, a poor defender by any measure, is worth incomparably more there than nothing. The second unit
        buys only what it brings (SPARE), which is why a garrison of one is the usual answer."""
        if need <= 0:
            return 0.0
        held = self.strength + extra
        presence = PRESENCE if held > 0 else 0.0
        return need / (need + held + presence + self.support + SOFT)

    def fall(self, strengths: "Sequence[float]", attacker: float | None = None,
             evidence: float | None = None) -> float:
        """The chance the city falls to the assaults the evidence stands for, defended by `strengths` (one a defender,
        in defence points). Each defender is a life: an assault is the strongest attacker the city may meet against
        the best defender left - the game sends it - fought as the game fights (each round won with A/(A+D)), and
        the city falls once every defender has lost a fight. A strong defender outlasts several assaults, a weak one
        none. The assaults - ASSAULTS_PER_ATTACKER for each attacker's worth of evidence (COVER x evidence over the
        attacker's strength) - come as a Poisson number. 0 where no attacker is known or nothing comes. `attacker`:
        another attacker than the strongest (a work's duel, `works_worth`; on H85's arm counted at the strongest's
        `attacker_scale`). H85: the evidence is bare attack and the attacker its attack_value (x hit points x
        firepower), so off the arm a Howitzer seen stood for a sixth of an assault and the stronger the attacker
        shown, the less likely the fall; on the arm the assaults are counted in the attacker's own units.
        `evidence`: another evidence than the city's (H107: the threat alone, `danger`). The same question is asked
        many times a turn (the broker prices every guard candidate for every city): `_fall` keeps the answers.
        H195 (`front`): against the strongest attacker, where it is of a power at war with us, the duel is fought
        in its own terms (`_front_fall`): the attackers the evidence stands for, each making up to its fights of the
        turn at its own hit points, firepower and veterancy, a won fight's wear carried into the next and a lost
        one's into the defender, and the game's AI pressing on only while little hurt (`Front.press`); where City Walls
        do not stop it, the guards (each counted with the walls) without them. L104: assaults counted as hit points
        x firepower over the horizon read a green Howitzer like a veteran and over-read every city it was
        outnumbered at (0.78 read, 0.22 measured)."""
        a = self.attacker if attacker is None else attacker
        e = self.evidence if evidence is None else evidence
        if attacker is None and self.front is not None and a > 0:
            front = self.front
            if self.walls and front.walls_ignored:
                strengths = tuple(g / WALLS for g in strengths)
            attackers = COVER * e * self.attacker_scale / a
            if attackers <= 0:
                return 0.0
            return _front_fall(a / max(1, front.hit_points * front.firepower), front.hit_points, front.firepower,
                               front.fights, front.press, min(float(MAX_FRONT_ATTACKERS), attackers),
                               tuple(sorted(strengths, reverse=True)), front.share)
        assaults = ASSAULTS_PER_ATTACKER * COVER * e * self.attacker_scale / a if a > 0 else 0.0
        if assaults <= 0:
            return 0.0
        return _fall(a, assaults, tuple(sorted(strengths, reverse=True)))

    def duel_worth(self, strength: float) -> float:
        """What one more defender of this strength is worth in the duel (`fall`): the chance of losing the city it
        takes away - a life more against the assaults, at the defender's own odds - times what is at stake. It is
        what tells one guard from another: by the curve an Alpine Troops took little more off a border city's risk
        than a Warriors, and the emergency guard went from Riflemen or Alpine Troops to Warriors more than 500 times
        (b268, b271). Against attackers that outclass every guard a guard is still a life: a city of three Riflemen
        outlives two assaults of Armor that one Riflemen does not."""
        return max(0.0, self.fall(self.guards) - self.fall((*self.guards, strength))) * self.at_stake

    def futile(self, strength: float) -> "tuple[float, float] | None":
        """H215: whether one more guard of `strength` would not change the city's fall against the front (`front`, the
        attacker's own units - H195's reading): the city held by guards of its own, its fall in the next phase on the
        threat at least FUTILE_FALL, and FUTILE_LOOK such guards more taking less than FUTILE_DROP off it. The fall
        now and with the guards more where so; None where the guard counts (no front, no threat, the city empty - its
        first guard is no question of odds: anything walks into an empty city). H195's bulk arm read the front truer
        and bought more guards for the same losses (2358 against 1019 gold a hundred turns): an emergency guard was
        bought whatever its gain, and against veteran Howitzers in number a guard more is a guard more lost."""
        if self.front is None or not self.guards or self.threat <= 0.0 or strength <= 0.0:
            return None
        now = self.fall(self.guards, evidence=self.threat)
        if now < FUTILE_FALL:
            return None
        more = self.fall((*self.guards, *(strength,) * FUTILE_LOOK), evidence=self.threat)
        return (now, more) if now - more < FUTILE_DROP else None

    def front_attackers(self) -> float:
        """H215's reading: the front's attackers the threat alone stands for in the duel (`fall` on the front, capped at
        MAX_FRONT_ATTACKERS); 0 off the front."""
        if self.front is None or self.attacker <= 0.0:
            return 0.0
        return min(float(MAX_FRONT_ATTACKERS), COVER * self.threat * self.attacker_scale / self.attacker)

    def counter_worth(self, attack: float) -> float:
        """What a guard's attack is worth besides its defence: it strikes the stacks that gather before the city and
        retakes what falls, by its attack against the strongest attacker the city may meet (COUNTER_SHARE of the
        stake at risk on the evidence). An Armor bought as a guard is a counter-attack as well, and the emergency
        guard went from Armor to Riflemen 57 times in one run of the bench's war-at-peace, the realm left without
        the units that win a war back. H39 (`counter_duel`, where the attacker's defence in the open is known): its
        odds against that defence, times what one attacker's worth of assaults fewer takes off the fall, times the
        stake."""
        if self.attacker <= 0 or attack <= 0:
            return 0.0
        if self.counter_duel and self.attacker_open > 0:
            # H39: the stack struck in the open dies with its defender - one attacker's worth of assaults fewer
            odds = attack_odds(Fighter(attack, DUEL_HIT_POINTS, 1), Fighter(self.attacker_open, DUEL_HIT_POINTS, 1))
            fewer = replace(self, evidence=max(0.0, self.evidence - self.attacker / (COVER * self.attacker_scale)))
            return odds * max(0.0, self.fall(self.guards) - fewer.fall(self.guards)) * self.at_stake
        return COUNTER_SHARE * self.risk_seen() * self.at_stake * attack / (attack + self.attacker)

    def worth(self, extra: float, beyond: float = 0.0) -> float:
        """What `extra` defence points are worth here, on top of `beyond` points already planned: the risk they take
        away, times what is at stake. The same number for a musketeer and for two warriors of the same strength."""
        return (self.risk(beyond) - self.risk(beyond + extra)) * self.at_stake

    def wait_loss(self, turns: int, extra: float) -> float:
        """What waiting `turns` turns for a guard of `extra` points costs a city standing empty or short: the chance it
        falls in those turns as it is against with the guard in it - the evidence's risk spread evenly over THREAT_HORIZON
        turns, the wait counted no further than that horizon - times what is at stake. An empty city's emergency guard
        is worth this bought now, not its value had a few turns sooner: the city is lost at once, not by degrees."""
        if turns <= 0 or self.at_stake <= 0.0:
            return 0.0
        share = min(turns, THREAT_HORIZON) / THREAT_HORIZON

        def falls(risk: float) -> float:
            return 1.0 - float((1.0 - min(1.0, risk)) ** share)
        return max(0.0, falls(self.risk_seen()) - falls(self.risk_seen(extra))) * self.at_stake

    def wait_drop(self, turns: float, strength: float) -> float:
        """The chance of losing the city a guard of `strength` takes off while it comes `turns` turns later than it
        could (as `wait_loss`, the evidence's risk spread over THREAT_HORIZON turns): the larger of the risk curve's
        and the duel's (`fall`, where an attacker is known) - what the guard would really change, not the stake. A
        yard's part priced against its defender (space.part_or_guard) takes it."""
        if turns <= 0 or strength <= 0:
            return 0.0
        share = min(turns, THREAT_HORIZON) / THREAT_HORIZON

        def falls(risk: float) -> float:
            return 1.0 - float((1.0 - min(1.0, risk)) ** share)
        curve = falls(self.risk_seen()) - falls(self.risk_seen(strength))
        duel = falls(self.fall(self.guards)) - falls(self.fall((*self.guards, strength)))
        return max(0.0, curve, duel)

    def relay_worth(self, extra: float, arrive: float) -> float:
        """What a guard of `extra` points bought in a neighbour and walked in is worth to this city standing empty with
        no shield to spare for one of its own: the risk it takes off (the wait over the whole horizon) less the risk
        lost while it walks (`arrive` turns, the purchase's own turn counted as none, as for a guard bought at home).
        A walk as long as the horizon brings nothing the evidence speaks for."""
        return max(0.0, self.wait_loss(THREAT_HORIZON, extra) - self.wait_loss(math.ceil(arrive), extra))

    def leave_loss(self, held: float) -> float:
        """What the city loses if its last guard, worth `held` points inside it, walks out: the risk of the city
        standing empty against the risk with it there, times what is at stake.

        An empty city counts no support: the neighbours' guards arrive over turns, while an empty city is taken by
        the first enemy to stand next to it - b614 lost 11 of 27 cities held by nobody with their guards out on
        posts, each read at "has 0 (+35 near), risk 59 %" the turn before."""
        if held <= 0:
            return 0.0
        bare = replace(self, strength=0.0, support=0.0, guards=()).risk()
        return max(0.0, bare - self.risk()) * self.at_stake

    def gate_loss(self, held: float) -> float:
        """What the city loses standing empty against one guard of `held` points walked in: `leave_loss` with that
        guard as its garrison, whatever stands there now. What the first guard into a city nobody holds is worth, and
        what a post in front of it pays - a bought guard appears only after the other peoples have moved, the guard
        out on the post is no garrison, and the risk curve counted from the empty city with its neighbours' support
        priced that first guard at a few points of risk (b643 s2 New Ashur "needs 58, has 0 (+29 near), risk 66 %"
        two turns with the post in front of it worth 548-734, fell held by nobody; of the 150 cities lost empty after
        t350 at Prince/King, 73 had a post in front of them listed the turn or two before)."""
        if held <= 0:
            return 0.0
        return replace(self, strength=held, guards=(held,)).leave_loss(held)

    def loss_without(self, held: float) -> float:
        """What the city loses if one of its guards, worth `held` points inside it, walks out while others stay: the
        risk with the rest (`_guards_as`) against the risk as it stands, times what is at stake - `leave_loss` where it
        is the last - and, where it says more, the duel's: the life it is against the assaults (`fall`), the measure the
        emergency purchase priced it by (`cheapest_adequate`'s `duel_worth`). On the curve a second guard adds only its
        SPARE share, so the guard bought by the duel was broken up as it came out and bought again: b129 s1 Memphis t505
        bought Riflemen for 131 gold beside its Mech. Inf. (gain 20), broke it up t506 ("retire, worth 36 net of the
        city's loss") and bought another t507; 58 such retirements in b129, 14 of b134's 20."""
        if held <= 0 or not self.guards:
            return 0.0
        rest = list(self.guards)
        rest.pop(min(range(len(rest)), key=lambda i: abs(rest[i] - held)))
        if not rest:
            return self.leave_loss(held)
        curve = self._guards_as(rest).risk() - self.risk()
        duel = self.fall(rest) - self.fall(self.guards)
        return max(0.0, curve, duel) * self.at_stake

    def buy_back(self, held: float) -> float:
        """What a guard like this one, worth `held` points inside the city, would be worth to it bought anew once this one
        is gone: the build list's own price (`further_worth`) of the place it leaves. 0 for one not counted here."""
        return self.without(held).further_worth(held) if self.counts(held) else 0.0

    def counts(self, held: float) -> bool:
        """Whether a guard worth `held` points is among those the standing holds: one just come in is not, yet."""
        return held > 0 and any(abs(g - held) < 1e-6 for g in self.guards)

    def exposure(self) -> float:
        """What the city stands to lose as it is: its risk times what is at stake."""
        return self.risk() * self.at_stake

    def _guards_as(self, guards: "Sequence[float]") -> "Standing":
        """The city with these defenders in it (the strongest in full, the rest for a share, as `city_strength`);
        one left empty counts no support (`leave_loss`)."""
        values = sorted((g for g in guards if g > 0), reverse=True)
        if not values:
            return replace(self, strength=0.0, support=0.0, guards=())
        return replace(self, strength=values[0] + SPARE * sum(values[1:]), guards=tuple(values))

    def sortie_cost(self, strength: float, p_win: float, wear: float, barracks: bool = False,
                    walks_in: bool = False) -> float:
        """What a defender of this strength standing in the city risks of it by striking out of it: lost (1 -
        `p_win`), the city stands without it; won, it stands there worn by `wear` (the share of its hit points the
        win is expected to cost) until it heals - for `heal_turns` of the THREAT_HORIZON the risk looks over, not
        all of it (b661 s1: a Mech. Inf. at odds 0.99 against Partisans priced 44 for its wear). Each the risk it
        adds times what is at stake - the term the counterstrike's gain is net of, in place of a rule that kept a
        city's last guard in whatever the odds (b694 s1 t340: Artaxata's Riflemen struck at odds 0.63 from a city
        already short, and the city fell).

        H143 (`walks_in`, the stack struck can reach the city within its moves and holds a unit that takes cities):
        the city's last guard lost leaves it empty before a stack that has just won beside it - not the risk curve's
        empty city but one that falls as the enemy moves. u001a t38: Rome's last Phalanx struck a Chariot at 0.85
        ("sortie 38" against a gain of 46), lost, and the capital fell held by nobody; k010b t87: Rome's Warriors and
        then its last Phalanx struck barbarian Horsemen (0.53, 0.77), both lost, and the capital fell the same turn -
        both seats' research stood still for 170-220 turns after."""
        if strength <= 0 or self.at_stake <= 0:
            return 0.0
        guards = list(self.guards) or [strength]
        k = min(range(len(guards)), key=lambda i: abs(guards[i] - strength))
        now = self.risk()
        rest = guards[:k] + guards[k + 1:]
        gone = 1.0 if walks_in and not rest else self._guards_as(rest).risk()
        hurt = guards[k] * (1.0 - min(0.9, max(0.0, wear)))
        worn_ = self._guards_as(guards[:k] + [hurt] + guards[k + 1:]).risk()
        healing = min(1.0, heal_turns(wear, barracks) / THREAT_HORIZON)
        return ((1.0 - p_win) * max(0.0, gone - now) + p_win * healing * max(0.0, worn_ - now)) * self.at_stake

    def away_cost(self, strength: float, turns: int) -> float:
        """What the city risks while a defender of this strength stands out of it for `turns` turns and then comes
        back (H198: a walker that won its counterstrike, `line_sortie_cost`): the chance it falls in those turns
        without it against the chance with it - the evidence's risk spread over THREAT_HORIZON turns, as
        `wait_loss` - times what is at stake. A quiet city's last guard out for a turn costs it little; one under
        threat a great deal. The second machine's L91: barred as their cities' last guards, Valencia's and
        Barcelona's lone Mech. Inf. - the walkers that had killed the Howitzer stack before Cordoba in L87 - stayed
        home, and Cordoba fell. On the evidence, not the fog's pressure as well (L94): the curve reads any empty city
        at a quarter's fall a turn for the unseen alone, and a walker at odds 0.99 whose kill left nothing seen near
        its city was priced at more than the stack it would kill."""
        if strength <= 0 or self.at_stake <= 0 or turns <= 0:
            return 0.0
        share = min(turns, THREAT_HORIZON) / THREAT_HORIZON

        def falls(risk: float) -> float:
            return 1.0 - float((1.0 - min(1.0, risk)) ** share)
        return max(0.0, falls(self.without(strength).risk_seen()) - falls(self.risk_seen())) * self.at_stake

    def lost_cost(self, strength: float, walks_in: bool = False) -> float:
        """What the city risks by a defender of this strength that walked out to strike and lost (H198 v7, a walker's
        lost branch, `line_sortie_cost`): on the evidence's one-turn scale its relief and its won branch are priced
        on (`risk_seen`, `away_cost`), not the whole risk curve's `gone - now` (`sortie_cost`) - beside a Howitzer
        stack the curve reads the city near lost already, and losing its last guard cost almost nothing. Its last
        guard, and the stack can walk in (H143): the city falls but for the chance it fell this turn anyway; else the
        chance it falls without it against the chance with it, for good (THREAT_HORIZON turns). The second machine's
        L98, l98hg2r3 t116: "(17,25) Howitzer; Mech. Inf. - taken 31% ... gain 40 (relieves 156)" - the Mech. Inf.
        walked out of (17,23), its city's last guard, and the city fell the turn after."""
        if strength <= 0 or self.at_stake <= 0:
            return 0.0
        if walks_in and not self.without(strength).guards:
            share = 1.0 / THREAT_HORIZON
            return float((1.0 - min(1.0, self.risk_seen())) ** share) * self.at_stake
        return self.away_cost(strength, THREAT_HORIZON)

    def relieved(self, threat: float) -> "Standing":
        """The city with `threat` of its seen pressure gone (`seen_threat`'s share of a stack killed): its pressure,
        evidence and danger less that much, none below 0."""
        if threat <= 0.0:
            return self
        return replace(self, pressure=max(0.0, self.pressure - threat), evidence=max(0.0, self.evidence - threat),
                       danger=None if self.danger is None else max(0.0, self.danger - threat))

    def relief_worth(self, threat: float, turns: int = 1) -> float:
        """What taking `threat` of the city's seen pressure away (`relieved`) is worth over `turns` turns: the chance
        it falls in those turns as it stands against with that much gone (the risk spread over THREAT_HORIZON turns,
        as `away_cost`), times what is at stake. Logged beside a counterstrike's worth (H198, the second machine's
        L94 (b): a Howitzer beside Cordoba was worth its 140 shields, the city it threatened none of it)."""
        if threat <= 0.0 or self.at_stake <= 0 or turns <= 0:
            return 0.0
        share = min(turns, THREAT_HORIZON) / THREAT_HORIZON

        def falls(risk: float) -> float:
            return 1.0 - float((1.0 - min(1.0, risk)) ** share)
        return max(0.0, falls(self.risk_seen()) - falls(self.relieved(threat).risk_seen())) * self.at_stake

    def without(self, strength: float) -> "Standing":
        """The city with the defender nearest this strength gone out of it (`sortie_cost`'s pick)."""
        guards = list(self.guards) or [strength]
        k = min(range(len(guards)), key=lambda i: abs(guards[i] - strength))
        return self._guards_as(guards[:k] + guards[k + 1:])

    def worth_of_walls(self) -> float:
        """What City Walls would be worth: they multiply what already stands there - on the risk curve, and in the
        duel against the strongest attacker they stop (`works_worth`)."""
        if self.walls:
            return 0.0
        return max(self.worth(self.strength * (WALLS - 1.0)), self.works_worth(WALLS, self.walled_attacker))

    def works_worth(self, factor: float, attacker: float) -> float:
        """What a work multiplying every guard's strength by `factor` against `attacker` is worth in the duel
        (`fall`): the chance of losing the city it takes away, times what is at stake. A work is what makes a stack
        not die to one attacker: b553 s1 lost 28 cities in 30 turns, 22 of them held by one guard or none, with the
        plan asking for three in most and one City Walls begun (and changed for Engineers) - on the risk curve walls
        were worth what they add to the one guard standing, nothing against the duel's lives. 0 where the city
        stands empty (the guard comes first) or no attacker the work stops is known; `works_share` of it in a quiet
        realm."""
        if attacker <= 0 or not self.guards or factor <= 1.0:
            return 0.0
        return max(0.0, self.fall(self.guards, attacker)
                   - self.fall(tuple(g * factor for g in self.guards), attacker)) * self.at_stake * self.works_share

    def adding(self, strength: float, beyond: float = 0.0) -> float:
        """What a defender of this strength effectively adds: the city is defended by its strongest unit, so a guard
        weaker than the one already there counts only for a share (SPARE) - one musketeer beats two warriors."""
        best = max(self.strength, beyond)
        return strength if strength > best else strength * SPARE

    def worth_of(self, strength: float, beyond: float = 0.0) -> float:
        """What a defender of this strength is worth here, with `beyond` already planned ahead of it."""
        return self.worth(self.adding(strength, beyond), beyond)

    def further_worth(self, strength: float, beyond: float = 0.0, planned: "Sequence[float]" = ()) -> float:
        """What one more defender of this strength is worth here with `beyond` points (the curve) and the guards
        `planned` (the duel) already counted ahead of it: the curve's worth (`worth_of`), and on H107's arm
        (`duel_build`) the duel's where it is more - one more life against the assaults the evidence stands for.
        On the curve a second guard adds only its SPARE share: against Howitzers at 108 a second Alpine Troops was
        worth 8-11 in the build lists of b1138 s1 (Engineers 94, a Police Station 159), and 15 cities held by one
        guard or none fell in 18 turns; the duel prices it at 100-150 there."""
        curve = self.worth_of(strength, beyond)
        if not self.duel_build or self.threat <= 0.0:
            return curve
        # the duel's assaults counted on the threat alone: a neighbour's latent pressure short of war asks no life
        # more (b1149 s1 t119: 9 of 16 cities building a second Phalanx at evidence 1.4-1.7, the latent cap's 1.5)
        guards = tuple(sorted((*self.guards, *planned), reverse=True))
        return max(curve, max(0.0, self.fall(guards, evidence=self.threat)
                              - self.fall((*guards, strength), evidence=self.threat)) * self.at_stake)

    def slots(self, each: float, floor: float) -> int:
        """How many more defenders are worth building here, each adding `each` points, while one is worth `floor`
        (`further_worth`: the curve's, and on H107's arm the duel's where it is more)."""
        n, beyond = 0, 0.0
        planned: tuple[float, ...] = ()
        while n < MAX_GARRISON and self.further_worth(each, beyond, planned) >= floor:
            n += 1
            beyond += self.adding(each, beyond)
            planned = (*planned, each)
        return n

    def bare(self) -> "Standing":
        """The same city counted as though it stood empty.

        Both the number of defenders a city wants and what each of them is worth are counted from here. Counted
        from what already stands inside, a unit measures its own contribution against a city that is already
        counting it, finds it adds almost nothing, and leaves for something that looks better - which is how a
        garrison walks out of the city it is garrisoning."""
        return replace(self, strength=0.0, guards=())

    def wanted(self, each: float, floor: float) -> int:
        """How many defenders the city wants in all, counted as though it stood empty.

        The question a garrison need answers is "how many should be here", not "how many more". Counted from what
        already stands there, a city with one guard concludes it wants nobody - and the guard, having no place to
        claim, walks off to something else. Counted from empty, the guards already inside take the first places,
        being the nearest by far, and only what is left over draws anyone in from outside."""
        return self.bare().slots(each, floor)


@functools.lru_cache(maxsize=8192)
def _fall(a: float, assaults: float, strengths: tuple[float, ...]) -> float:
    """`Standing.fall` once the assaults are counted: an attacker of `a` against the defenders `strengths` (the
    strongest first), a Poisson number of `assaults` coming."""
    lost = [attack_odds(Fighter(a, DUEL_HIT_POINTS, 1), Fighter(d, DUEL_HIT_POINTS, 1))
            for d in strengths]
    if not lost:
        return 1.0 - math.exp(-assaults)              # an empty city falls to the first that comes
    # alive[j]: the chance j defenders have fallen so far (len(lost): the city has)
    alive = [1.0] + [0.0] * len(lost)
    poisson = math.exp(-assaults)
    out = poisson * alive[-1]
    for k in range(1, int(assaults + 6.0 * math.sqrt(assaults) + 10.0)):
        nxt = alive[:]
        for j, q in enumerate(lost):
            moved = alive[j] * q
            nxt[j] -= moved
            nxt[j + 1] += moved
        alive = nxt
        poisson *= assaults / k
        out += poisson * alive[-1]
    return min(1.0, out)


def _front_fall(attack: float, hit_points: int, firepower: int, fights: int, press: float | None, attackers: float,
                strengths: tuple[float, ...], share: float = 1.0) -> float:
    """H195 (`Standing.fall` against the front): the chance the city falls in a turn to `attackers` of the front (the
    whole ones, the fraction a chance of one more), each of `attack` a round (veterancy counted), `hit_points` and
    `firepower`, against the defenders `strengths` (defence values, the strongest first). The guards' kinds are not
    in the standing: each is counted with the attacker's hit points and firepower one - a Mech. Inf. against a
    Howitzer exactly. Rev 4: each attacker fights in the turn with the chance `share` (Front.share), so of n come
    the binomial number."""
    whole = int(attackers)
    more = attackers - whole

    series = _front_fall_series(attack, hit_points, firepower, fights, press, whole + (more > 1e-9), strengths)

    def fights_of(n: int) -> float:
        if n <= 0:
            return 0.0
        if share >= 1.0:
            return series[n - 1]
        return sum(math.comb(n, k) * share ** k * (1.0 - share) ** (n - k) * series[k - 1] for k in range(1, n + 1))
    out = fights_of(whole)
    if more > 1e-9:
        out += more * (fights_of(whole + 1) - out)
    return min(1.0, max(0.0, out))


def _front_fall_whole(attack: float, hit_points: int, firepower: int, fights: int, press: float | None, attackers: int,
                      strengths: tuple[float, ...]) -> float:
    """`_front_fall` for a whole number of attackers (`_front_fall_series`' last)."""
    if attackers <= 0:
        return 0.0
    return _front_fall_series(attack, hit_points, firepower, fights, press, attackers, strengths)[-1]


@functools.lru_cache(maxsize=4096)
def _front_fall_series(attack: float, hit_points: int, firepower: int, fights: int, press: float | None,
                       attackers: int, strengths: tuple[float, ...]) -> tuple[float, ...]:
    """The chance the city has fallen after each of 1 to `attackers` attackers (one pass: the binomial share of
    `_front_fall` asks every number of them, and fighting each number from the start again cost the square). One
    attacker after another; each fights the defender the game sends (the strongest left, as worn), and after a win
    makes a further fight (up to `fights`, its moves) while the combat hit points it has lost are at most
    FRONT_ROUNDS for each move left less `press` (rev 5; None: always); a defender that wins keeps its wear (rev 6:
    a firepower-one attacker exactly at that line goes on with AI_PRESS_TIE). The city falls once no defender is
    left.

    H195 rev 3: the fight as the game fights it - in combat hit points (FRONT_ROUNDS a Civilopedia one), each round
    by the game's draw (`civilopedia.draw_chance`, the measured model's) whatever model the rest of the turn weighs
    in. Rev 2's round a Civilopedia hit point with A / (A + D) read a fresh green Howitzer against a fortified Mech.
    Inf. at 0.64 on a river (L105 measured 0.92, L69 0.96) and a veteran on hills at 0.69 (35/35); over L104's and
    L105's 50 cells the Brier score went from 0.099 (rev 2's rounds, this press rule) to 0.053
    (notes: h195_l104_fit)."""
    if attackers <= 0:
        return ()
    if not strengths:
        return (1.0,) * attackers                      # an empty city falls to the first that comes
    a_rounds = FRONT_ROUNDS * hit_points               # the rounds the attacker can lose (each defender firepower 1)
    d_rounds = -(-a_rounds // max(1, firepower))       # the rounds a fresh defender can lose
    # a state: the defenders left, each (strength, rounds it can still lose), the strongest by worn worth first
    start = tuple(sorted(((g / max(1, hit_points), d_rounds) for g in strengths), key=lambda d: d[0] * d[1],
                         reverse=True))
    dist: dict[tuple[tuple[float, int], ...], float] = {start: 1.0}
    fallen = 0.0                                       # the chance the city has fallen to the attackers so far
    out: list[float] = []
    for _ in range(attackers):
        after: dict[tuple[tuple[float, int], ...], float] = {}
        for state, weight in dist.items():
            chain: dict[tuple[tuple[tuple[float, int], ...], int], float] = {(state, a_rounds): weight}
            for fight in range(fights):
                nxt: dict[tuple[tuple[tuple[float, int], ...], int], float] = {}
                for (left, hp), w in chain.items():
                    over = a_rounds - hp - (FRONT_ROUNDS * (fights - fight) - press) \
                        if fight > 0 and press is not None else -1.0
                    if not left or hp <= 0 or over > 1e-9:
                        nxt[(left, 0)] = nxt.get((left, 0), 0.0) + w
                        continue
                    if over > -1e-9 and firepower == 1:
                        # (exactly at the line a firepower-one attacker presses on with AI_PRESS_TIE: L120)
                        nxt[(left, 0)] = nxt.get((left, 0), 0.0) + w * (1.0 - AI_PRESS_TIE)
                        w *= AI_PRESS_TIE
                    strength, rounds = left[0]
                    won, lost = _bout(round(civilopedia.draw_chance(attack, strength), 6), hp, rounds)
                    rest = left[1:]
                    for after_hp, x in won:
                        nxt[(rest, after_hp)] = nxt.get((rest, after_hp), 0.0) + w * x
                    for after_rounds, x in lost:
                        worn = tuple(sorted(((strength, after_rounds), *rest), key=lambda d: d[0] * d[1],
                                            reverse=True))
                        nxt[(worn, 0)] = nxt.get((worn, 0), 0.0) + w * x
                chain = nxt
            for (left, _hp), w in chain.items():
                if not left:
                    fallen += w
                elif w > FRONT_PRUNE:
                    after[left] = after.get(left, 0.0) + w
        if len(after) > FRONT_STATES:
            after = _worn_to_levels(after, d_rounds)
        if len(after) > FRONT_STATES:                  # still too many: the likeliest, given the rest's share
            kept = sorted(after.items(), key=lambda kv: kv[1], reverse=True)[:FRONT_STATES]
            scale = sum(after.values()) / sum(w for _, w in kept)
            after = {state: w * scale for state, w in kept}
        dist = after
        out.append(fallen)
        if sum(dist.values()) < FRONT_STANDING:
            break                                      # the rest come to a city all but fallen
    return tuple(out) + (fallen,) * (attackers - len(out))


def _worn_to_levels(states: dict[tuple[tuple[float, int], ...], float],
                    d_rounds: int) -> dict[tuple[tuple[float, int], ...], float]:
    """The front's duel's states (`_front_fall_series`) with each worn guard's rounds left read to the levels
    FRONT_WEAR_LEVELS apart from the fresh one down, its chance shared between the two levels around it so that the
    wear it stands for is kept on the mean (rounded to the nearest, a guard worn a round or two at a time was read
    fresh again and again: eight guards' fall 0.04 against 0.10). Below the lowest level a guard keeps its rounds. The
    levels are fixed, so a guard already on one is not split again: only those the last attacker wore are."""
    step = max(1, -(-d_rounds // FRONT_WEAR_LEVELS))
    out: dict[tuple[tuple[float, int], ...], float] = {}
    for left, w in states.items():
        parts: list[tuple[tuple[tuple[float, int], ...], float]] = [((), w)]
        for g, r in left:
            below = d_rounds - step * (-(-(d_rounds - r) // step))       # the level at or below r
            if below < 1 or below == r:
                parts = [((*p, (g, r)), x) for p, x in parts]
                continue
            up = (r - below) / step
            parts = [q for p, x in parts for q in (((*p, (g, below + step)), x * up), ((*p, (g, below)), x * (1 - up)))]
        for p, x in parts:
            key = tuple(sorted(p, key=lambda d: d[0] * d[1], reverse=True))
            out[key] = out.get(key, 0.0) + x
    return out


@functools.lru_cache(maxsize=4096)
def _bout(p: float, hp: int, rounds: int) -> tuple[tuple[tuple[int, float], ...], tuple[tuple[int, float], ...]]:
    """One fight of the front's duel (`_front_fall_whole`), the attacker winning a round with `p`, able to lose `hp`
    rounds, the defender `rounds`: (the attacker's rounds left after a win, its chance) and (the defender's rounds
    left after a loss, its chance) - the negative binomial, outcomes below FRONT_PRUNE left out."""
    q = 1.0 - p
    won = tuple((hp - k, x) for k in range(hp)
                if (x := math.comb(rounds - 1 + k, k) * p ** rounds * q ** k) > FRONT_PRUNE)
    lost = tuple((rounds - k, x) for k in range(rounds)
                 if (x := math.comb(hp - 1 + k, k) * q ** hp * p ** k) > FRONT_PRUNE)
    return won, lost


def forget_duels() -> None:
    """Empties the duel's cache (`_fall`): its odds are the combat model's in use, and the key does not name the
    model - H198's counterstrike weighs in the measured model while the rest of the turn weighs in the manual's."""
    _fall.cache_clear()
    _front_fall_series.cache_clear()


@dataclass(frozen=True)
class Sortie:
    """One attacker of a line struck at a stack in the open, as the city it stands in sees it (`line_sortie_cost`)."""
    home: Standing | None               # the city it strikes out of; None, it stands in the field
    strength: float = 0.0               # its strength as a defender of that city
    wear: float = 0.0                   # the share of its hit points a win is expected to cost
    barracks: bool = False
    walks_in: bool = False              # H143: the stack can walk into its city should it lose
    leaves: bool = False                # H198: it walks out of the city to strike, so the city stands without it
                                        # won or lost (a unit beside the stack strikes from inside and stays) -
    away: int = 1                       # ... won, for this many turns until it is back (`Standing.away_cost`)
    relief: float = 0.0                 # the struck stack's own share of the city's pressure (`seen_threat`): won,
                                        # the stack is dead, and the turns away are priced on the city without it
    stays: float | None = None          # H198 v8: won, the evidence left on the city for its turn without it
                                        # (`one_turn_evidence`); None, the city's evidence less `relief`


def line_sortie_cost(sorties: "Sequence[Sortie]", fought: "Sequence[float]", won: "Sequence[float]") -> float:
    """What the cities a line of attackers strikes out of risk by it, the line priced whole (`strike.Outcome`'s
    `fought` / `won`, one each attacker in order): each unit's `Standing.sortie_cost` at its odds should it strike,
    times the chance it strikes at all. Against a stack in the open the line goes on only past attacks that lost, so
    a city's second unit in the line strikes out of a city the first has already left for good - priced on the city
    without it. Judged one at a time, each of several units of a city beside a siege stack was kept home by its own
    poor odds, and the line of all of them, which could kill the stack, was never tried (b045 s1 t457-459: a lone
    Howitzer beside Aurelianorum, 4-12 Cannons each kept at odds 0.15)."""
    total = 0.0
    left: dict[Position, Standing] = {}
    for s, f, w in zip(sorties, fought, won):
        if s.home is None:
            continue
        st = left.get(s.home.position, s.home)
        if f > 0:
            p_win = min(1.0, w / f)
            if s.leaves:
                # won, the city stands without it until it is back (the stack it killed no longer walks in); lost,
                # for good
                # (the second machine's L94, l94hc2r3 t116: two Mech. Inf. at odds 0.99 against a lone Howitzer
                # were kept home, "Valencia risks 340", "Cordoba risks 451", by the risk of their cities standing
                # empty beside the very Howitzer they would kill, against a worth of 140 - and Cordoba fell)
                # (v7, L98 hg2r3 t116: the lost branch on the one-turn evidence the won branch and the relief are
                # priced on - `Standing.lost_cost` - not the whole curve's, which read a city beside a Howitzer stack
                # near lost already and its last guard's loss near free)
                # (v8, L101: the won branch's turn away on the evidence of that turn - `Sortie.stays` - never less
                # relieved than by the stack's own share)
                eased = s.relief if s.stays is None else max(s.relief, st.evidence - s.stays)
                total += f * ((1.0 - p_win) * st.lost_cost(s.strength, s.walks_in)
                              + p_win * st.relieved(eased).away_cost(s.strength, s.away))
            else:
                total += f * st.sortie_cost(s.strength, p_win, s.wear, s.barracks, s.walks_in)
        left[s.home.position] = st.without(s.strength)
    return total


def sortie_line(g: strike.Garrison, attackers: "Sequence[strike.Attacker]", homed: "Mapping[int, Sortie]",
                worth: float, loss_worth: float,
                relief: float = 0.0) -> tuple[tuple[strike.Attacker, ...], strike.Outcome, float, tuple[int, ...]]:
    """The line to strike a stack in the open with, priced whole: the attackers in `strike.order`, what killing the
    stack brings (`worth`, and `relief` - what its death takes off our cities' risk, `Standing.relief_worth` summed -
    times the chance) less what is expected lost (`loss_worth` a shield) and what their cities risk by it
    (`line_sortie_cost`; `homed`, by uid, the attackers standing in a city of ours). A unit of a city is left home
    where the line does better without it, the worst first, until leaving out any other does no better. Returns the
    line, its outcome, its gain, and the uids of the units left home.

    `relief` counts a walker's own city as well: `line_sortie_cost` prices its turn away on that city relieved
    (what the absence adds to a risk already lessened), never the lessening itself, so nothing is counted twice -
    keeping the walker home leaves its city as it stands, beside the stack. The second machine's L96 (H198 v5): the
    relief was only logged, and of 16 lines not made with a walker at odds 0.8 or more, 7 would have gone with it -
    hx2r3 t116, "worth 140 (relieves 165); kept in #7 Mech. Inf. (odds 1.00, Valencia risks 246, its last guard)",
    and Cordoba fell two turns later."""
    def price(pool: "Sequence[strike.Attacker]") -> tuple[tuple[strike.Attacker, ...], strike.Outcome, float]:
        if not pool:
            return (), strike.Outcome(0.0, 0.0, 0.0, g.expected), 0.0
        line = strike.order(g, pool)
        out = strike.simulate(g, line)
        cost = line_sortie_cost([homed.get(a.uid, Sortie(None)) for a in line], out.fought, out.won)
        return line, out, out.taken * (worth + relief) - out.lost * loss_worth - cost

    pool = list(attackers)
    best = price(pool)
    while True:
        trials = [(price([b for b in pool if b is not a]), a) for a in pool if a.uid in homed]
        if not trials:
            break
        trial, out_of = max(trials, key=lambda t: t[0][2])
        if trial[2] <= best[2]:
            break
        best = trial
        pool = [b for b in pool if b is not out_of]
    on = {a.uid for a in pool}
    return best[0], best[1], best[2], tuple(uid for uid in homed if uid not in on)


def expected_loss(standings: "Mapping[Position, Standing]") -> float:
    """What the realm stands to lose, on the evidence: every city's risk times what it is worth."""
    return sum(s.risk_seen() * s.at_stake for s in standings.values())


def realm_risk(standings: "Mapping[Position, Standing]") -> float:
    """The share of the realm's value that stands to be lost: every city's risk weighted by what it is worth.

    This is what a change of posture answers to. One young city on the border may be in real danger, and the
    allocator will march a guard over from its neighbour for it - a local matter, settled with local means. The
    realm turns to its defence when the sum is heavy: many cities under pressure at once, or neighbours gathering
    a force that no single garrison answers.
    """
    value = sum(s.at_stake for s in standings.values())
    if value <= 0:
        return 0.0
    return expected_loss(standings) / value


# H38, a city's defence held to its threat at the least cost: a city short against what may come there (the duel of
# `Standing.fall`: the strongest attacker it may meet, at the enemies' age where none was seen, against its guards on
# their ground, behind their walls - each guard a life, as each assault kills one defender at most) is answered by the
# cheapest of three remedies: one more guard of the kind it holds, a defensive work against the kind of attacker it
# faces (City Walls against the ground, a Coastal Fortress against ships, a SAM Missile Battery against aircraft, an
# SDI Defense against the nuclear weapons seen about), or a guard of its day - added, or in place of some of the
# weakest guards there. Each is priced at its shields and its keep over REMEDY_HORIZON turns at what the cities spend
# on support under our government. A guard broken up in its city gives back REFUND_SHARE of its shields (the game's
# rule: half its cost goes into the city's build, Civilopedia "Disband") and its keep stops, so N old guards for one
# of their day are valued by the keep of the N - 1 saved and their shields given back, against the new guard's cost
# and the lives the duel loses with them: the upkeep-driven consolidation. The guards are not broken up here - once the
# guard of its day stands in the city, the allocator offers the old ones their places behind it (`allocate`, H38's
# arm) against breaking them up, and they go where the place is worth less. The guard of its day is chosen among
# every kind that defends on the ground (Mech. Inf., Alpine Troops, Marines, Armor) by what it nets: its defence in
# the duel against its shields and keep, never its attack. The fixed share of the best guard
# (operations.CONTEMPORARY_SHARE 0.55) counted Alpine Troops beside Mech. Inf. (0.56) as of their day, and the realm
# never modernised; a guard two ages behind (operations.AGE_FLOOR_SHARE) is replaced whatever (the guard-age rule, H26).
REMEDY_HORIZON = 40                  # turns a remedy's keep is counted over
REFUND_SHARE = 0.5                   # of an old guard's shields, given back when it is disbanded inside the city
SDI = math.inf                       # an SDI Defense stops a nuclear attack outright (in place of a factor)


@dataclass(frozen=True)
class Work:
    """H38: a defensive work as a remedy - what it multiplies every guard by (SDI: stops the attack outright), the
    strongest attacker shown that it stops (0: none), and its price (shields and its gold of keep over the horizon,
    inf where it cannot be built)."""
    key: ImprovementKey
    factor: float
    attacker: float
    price: float


@dataclass(frozen=True)
class Modern:
    """H38: the prices of the remedies - the guards we can build (every kind that defends on the ground), what one
    unit's keep comes to over the horizon (present value, shields), the works we can build, and the works each city
    holds (cities not listed: none known)."""
    guards: tuple[UnitStats, ...]
    keep: float
    works: tuple[Work, ...] = ()
    held: Mapping[Position, frozenset[ImprovementKey]] = field(default_factory=dict)
    horse: float = 0.0               # the share of the attack seen that is mounted (horse_share)

    @property
    def guard(self) -> UnitStats:
        """The strongest guard we can build."""
        return max(self.guards, key=lambda g: (g.defense_value * horse_factor(g, self.horse), -g.cost))


@dataclass(frozen=True)
class Remedies:
    """H38: what each remedy nets in a city - what it takes off the chance of losing the city times the stake, less
    its price. `modern_gain`: what the better way to a guard of its day (added, or for the `retired` weakest) is worth
    before its price - the risk it takes off plus the shields given back and the keep saved - the worth a build of one
    (`modern_kind`) is offered at; `modern_risk`: its risk part alone (negative where the lives lost weigh more), what
    the threat asks of it. `work`, `work_gain`: the work that nets most and its worth before its price."""
    more: float                      # one more guard of the kind the city holds
    works: float                     # the best work against what the city faces
    modern: float                    # a guard of its day, added or for the weakest
    modern_gain: float
    modern_kind: "UnitStats | None" = None
    retired: int = 0                 # the weakest guards the guard of its day stands in for
    modern_risk: float = 0.0
    given_back: float = 0.0          # REFUND_SHARE of the retired guards' shields
    work: "ImprovementKey | None" = None
    work_gain: float = 0.0

    @property
    def modernise(self) -> bool:
        """Whether a guard of its day is the remedy to take: worth its price, and no other nets more."""
        return self.modern > 0.0 and self.modern >= max(self.more, self.works)

    @property
    def fortify(self) -> bool:
        """Whether a work is the remedy to take: worth its price, and no other nets more."""
        return self.work is not None and self.works > 0.0 and self.works > max(self.more, self.modern)

    @property
    def threatened(self) -> bool:
        """Whether the threat alone pays for the guard of its day: the risk it takes off covers its shields less
        what the old guards give back, the keep left out - a city that asks only to save upkeep is not urgent."""
        return self.modern_kind is not None and self.modern_risk > 0.0 \
            and self.modern_risk - self.modern_kind.cost + self.given_back > 0.0


def strike_loss(size: int, security: float, shields: float) -> float:
    """What a nuclear strike on a city takes besides its fall: half its citizens (the game halves its size), at
    their share of the stake (STAKE_PER_SIZE x security), and `shields`, the guards inside (every unit there dies)."""
    return STAKE_PER_SIZE * (size // 2) * security + shields


def work_worth(st: Standing, work: Work, coastal: bool, nuclear: float, inside: "Sequence[float]",
               struck: float = 0.0) -> float:
    """H38: what a work is worth in the city `st` against the attacker it stops: City Walls also on the risk curve
    (`worth_of_walls`); a Coastal Fortress only on the coast; an SDI Defense by the chance a nuclear weapon lands
    on the city over the remedies' horizon (`nuclear`, 0-1; air.nuclear_chance) times what the strike takes: the
    city's guards before the assaults (`fall` of an empty city) and `struck` (strike_loss)."""
    if work.factor == SDI:
        fall = max(0.0, st.fall(()) - st.fall(inside)) * st.at_stake if inside else 0.0
        return (fall + struck) * min(1.0, nuclear)
    if work.key is ImprovementKey.COASTAL_FORTRESS and not coastal:
        return 0.0
    duel = max(0.0, st.fall(inside, work.attacker) - st.fall(tuple(g * work.factor for g in inside), work.attacker)) \
        * st.at_stake * st.works_share if work.attacker > 0 and inside else 0.0
    if work.key is ImprovementKey.CITY_WALLS:
        return 0.0 if st.walls else max(duel, st.worth(st.strength * (WALLS - 1.0)))
    return duel


def remedies(st: Standing, inside: "Sequence[tuple[float, float]]", kinds: "Sequence[tuple[UnitStats, float]]",
             keep: float, works: "Sequence[tuple[ImprovementKey, float, float]]" = ()) -> Remedies:
    """H38: the remedies' nets in the city `st`. `inside`: each guard there as (its strength, its shields), the
    strongest first; `kinds`: each guard we can build with its strength there; `keep`: one unit's keep over the
    horizon; `works`: each work the city could build as (the work, its worth there, its price)."""
    strengths = tuple(s for s, _ in inside)
    base = st.fall(strengths)

    def gain(guards: "Sequence[float]") -> float:
        return (base - st.fall(guards)) * st.at_stake
    # one more of the best kind held, at its shields and its keep
    more = gain((*strengths, strengths[0])) - inside[0][1] - keep if inside else -math.inf
    best_work, works_net, work_gain = None, -math.inf, 0.0
    for key, worth, price in works:
        if math.isfinite(price) and worth - price > works_net:
            best_work, works_net, work_gain = key, worth - price, worth
    best, best_gain, best_risk, best_back, best_kind, retired = -math.inf, 0.0, 0.0, 0.0, None, 0
    if inside:
        for kind, strength in kinds:
            if strength <= strengths[0]:
                continue                             # the city holds a guard as good already
            for k in range(len(inside) + 1):         # the k weakest broken up for it
                kept = strengths[:len(inside) - k]
                risk = gain((*kept, strength))
                back = REFUND_SHARE * sum(c for _, c in inside[len(inside) - k:])
                saved = (k - 1) * keep               # k = 0: one more unit to keep
                net = risk - kind.cost + back + saved
                if net > best:
                    best, best_gain, best_risk, best_back, best_kind, retired = net, risk + back + saved, risk, back, kind, k
    return Remedies(more, works_net, best, best_gain, best_kind, retired, best_risk, best_back, best_work, work_gain)


@dataclass(frozen=True)
class Threat:
    """What a player sees of a threat gathering before it lands (H27), counted over THREAT_WINDOW turns."""
    wars_new: int = 0                # wars declared on us (a treaty cancelled, a cease-fire run out) within the window
    hostile_now: int = 0             # hostile units remembered now (the "foreign units remembered" figure, hostile ones)
    hostile_before: int = 0          # ... and THREAT_RISE_TURNS turns ago
    drops: int = 0                   # Paratroopers or Marines of a hostile people seen within PARA_REACH of our cities
    landings: int = 0                # landings announced near our cities ("Barbarian raiding party lands near ...")
    lost: int = 0                    # cities of ours lost
    menaces: int = 0                 # demands made of us (tribute, an advance, our troops out of their land)


def sea_raid(landings: int, coastal: int, landing: float = LANDING) -> float:
    """The evidence of a barbarian landing every coastal city carries, from the landings announced near our cities over
    RAID_MEMORY turns: LANDING times the chance one comes near this city within RAID_HORIZON turns (the realm's
    rate shared among its coastal cities). The alarm alone (LANDING for LANDING_TURNS) came 1-2 turns before the fall
    in 14 of 19 cases - too late for a guard sent or bought then: 31 cities of 33 ended Prince/King seats fell to
    barbarians after t200, 12 held by nobody (b686 Tarentum t412: Alpine Troops bought the turn of the alarm). 0
    where no landing has been announced. `landing`: a landing's pressure (LANDING)."""
    if landings <= 0 or coastal <= 0:
        return 0.0
    return landing * min(1.0, landings / coastal / RAID_MEMORY * RAID_HORIZON)


def threat_level(t: Threat) -> float:
    """How far the signs of a threat stand above the ordinary: 0 for a quiet realm. Three peoples declaring war and the
    hostile units about rising from 32 to 53 (the Prince seats' t350) come to 2.2."""
    rise = max(0.0, t.hostile_now / max(t.hostile_before, THREAT_RISE_BASE) - 1.0)
    return THREAT_WAR * t.wars_new + THREAT_RISE * rise + THREAT_DROP * (t.drops + t.landings) + THREAT_LOST * t.lost \
        + THREAT_MENACE * t.menaces


def better_guard_worth(standings: "Iterable[Standing]", ratio: float, seen: bool = False) -> float:
    """What guards `ratio` times as strong as the best we can build take off the cities' expected loss: each city's
    guards made that much stronger, its stake by the risk it takes off (`risk`, the pressure's) or the duel's fall
    (`fall`, the strongest attacker the evidence brings) - whichever it is judged by. An empty city gains nothing: its
    first guard, of whatever kind, is the answer there. A research term (bot.research_boosts): b602 never researched
    Bronze Working beside the aggressive Mongols, the advance weighed only by attackers it had laid eyes on. `seen`:
    the risk by the evidence alone (`risk_seen`) - H65's gap to the attackers seen."""
    if ratio <= 1.0:
        return 0.0
    total = 0.0
    for s in standings:
        if not s.guards or s.at_stake <= 0.0:
            continue
        upgraded = tuple(g * ratio for g in s.guards)
        by_risk = s.risk_seen() - s.risk_seen((ratio - 1.0) * s.strength) if seen \
            else s.risk() - s.risk((ratio - 1.0) * s.strength)
        by_duel = s.fall(s.guards) - s.fall(upgraded)
        total += s.at_stake * max(0.0, by_risk, by_duel)
    return total


def threat_scale(level: float) -> float:
    """What the evidence of the cities' danger is multiplied by under a threat (standings' `threat`): 1 up to
    THREAT_FLOOR, rising with the level beyond it, THREAT_CAP at most."""
    return min(THREAT_CAP, 1.0 + max(0.0, level - THREAT_FLOOR))


def ground(belief: Belief, position: Position) -> float:
    """A defender's ground at `position`: its terrain's defence and its river's, as the combat model in use reads
    them (`civilopedia.terrain_defense`: a river x1.5 by the manual, +0.5 on the terrain's factor as measured)."""
    return _ground(belief, position)


def _ground(belief: Belief, position: Position) -> float:
    t = belief.tile(position)
    if t is None:
        return 1.0
    return civilopedia.terrain_defense(t.terrain, t.river)


def defender_strengths(belief: Belief, city: City, walls: bool, horse: float = 0.0) -> list[float]:
    """Each defender's strength in the city, the strongest first (`horse`: the mounted share of the attack seen)."""
    ground = _ground(belief, city.position)
    return sorted((unit_strength(u, belief.stats(u), ground, walls, horse) for u in belief.defenders_at(city.position)),
                  reverse=True)


def city_strength(belief: Belief, city: City, walls: bool, horse: float = 0.0) -> float:
    """What stands in the city: the strongest defender in full, the rest for a share."""
    values = defender_strengths(belief, city, walls, horse)
    return values[0] + SPARE * sum(values[1:]) if values else 0.0


def war_pressure(belief: Belief, position: Position, ignore: "Position | None" = None, weakness: float = 0.0,
                 latent: bool = True, threat: float = 1.0) -> float:
    """What the powers at war with us put on this city, judged from where their cities are.

    A bot sees a foreign unit only while the game draws it, and for half of a long game it sees none at all - an
    army big enough to take five cities can register as one remembered unit the turn before it strikes. Where their
    cities are is another matter: it is on the map, it does not fade, and a power at war whose cities lie a few
    moves from ours is a danger whether or not anything of its is in sight. This is what keeps the realm from
    standing in CONQUER while it is being overrun.

    A power not at war with us counts too, for less (LATENT, by its hostility - a treaty partner's record included -
    by the army of its we have seen, and by the size of the city): the war that ends a long peace comes from the
    cities that stood there all along, and a garrison sized for the peace alone is the weakness the AI's armies
    answer to. `weakness`: how far below the best we rank in Military Service (0 at the top).

    `latent` False counts the powers at war alone: the garrisons are sized with the latent pressure, but the realm's
    posture is chosen from evidence (strategy.assess) - counted in, the latent pressure kept a realm under bloodlust
    on the defensive while the one that marched took the neighbour's cities (bench bloodlust, round three).

    `ignore` leaves one city out - a city we are about to take stops being theirs when we take it, so it should not
    count against the keeping of itself.

    `threat`: what a power at war puts on the city within THREAT_FRONT_REACH of its city is multiplied by the realm's
    threat (threat_scale, H27/H37); scaled to NEIGHBOUR_REACH, every city of a realm at war asked for two guards or
    more, the interior as much as the front, and the cities about to fall no more than the rest.

    A power at war whose cities are all out of reach - its homeland never found, the cities it took from us destroyed -
    weighs from the tile where it last took a city of ours instead (Belief.blows), fading RAID_FADE a turn: its army was there, and it did not go home. Without it b599 s1 saw no pressure through 28 turns
    of a war that took five cities one by one, each a few tiles from the last, and sat in EXPAND to its end."""
    hard, latent_part = war_pressure_parts(belief, position, ignore, weakness, latent, threat)
    return hard + latent_part


def war_pressure_parts(belief: Belief, position: Position, ignore: "Position | None" = None, weakness: float = 0.0,
                       latent: bool = True, threat: float = 1.0, reach: int = NEIGHBOUR_REACH) -> tuple[float, float]:
    """`war_pressure` in its two parts: what the powers at war with us (and those that took a city of ours of late)
    put on the city, and the latent pressure of the neighbours short of war (0 with `latent` False). The first is
    evidence of a threat; the second a standing guess - H107's duel counts the first alone (`Standing.danger`).
    `reach`: the moves within which a city (or a blow) counts."""
    out, heaviest = 0.0, 0.0
    at_war: dict[int, float] = {}                       # what each power at war puts here from its cities
    for k in belief.world.known_cities:
        if k.owner == belief.my_civ or k.position == ignore:
            continue
        d = belief.distance(k.position, position)
        if d > reach:
            continue
        front = threat if d <= THREAT_FRONT_REACH else 1.0     # H37: the threat weighs on the front alone
        if belief.at_war_with(k.owner):
            at_war[k.owner] = at_war.get(k.owner, 0.0) + AT_WAR * front * NEIGHBOUR_DECAY ** d
            continue
        if not latent:
            continue
        hostile = belief.hostility(k.owner)
        if hostile <= 0.0:
            continue
        army = 1.0 + belief.force_seen(k.owner) / FORCE_SCALE
        size = 1.0 + k.size_when_seen / CITY_SIZE_SCALE
        # the nearest and heaviest of the neighbours' cities sets the latent pressure, not their sum: a war comes
        # from one of them at a time, and summed over a crowded border every interior city wanted three guards and
        # the treasury went into them (the benchmark's war-at-peace: 26 gold left of 282, more cities lost)
        heaviest = max(heaviest, LATENT * hostile * army * size * (1.0 + WEAK_PER_RANK * weakness) * NEIGHBOUR_DECAY ** d)
    for owner, (turn, tile) in belief.blows.items():
        if owner == belief.my_civ or not belief.at_war_with(owner):
            continue
        d = belief.distance(tile, position)
        if d > reach:
            continue
        front = threat if d <= THREAT_FRONT_REACH else 1.0
        struck = AT_WAR * front * NEIGHBOUR_DECAY ** d * RAID_FADE ** max(0, belief.turn - turn)
        # the blow stands for the city of theirs we cannot see: the more of the two, never both
        at_war[owner] = max(at_war.get(owner, 0.0), struck)
    return out + sum(at_war.values()), min(heaviest, LATENT_CAP)


def standings(belief: Belief, walls: frozenset[Position], weights: Weights,
              treaties: bool = True, alarms: "Mapping[Position, float] | None" = None,
              weakness: float = 0.0, latent: bool = True, means: Means | None = None,
              era_attack: float = 0.0, threat: float = 1.0, works_duel: bool = False,
              counter_duel: bool = False,
              ship: "tuple[Position, float] | None" = None, era_scale: float = 0.0,
              duel_build: bool = False, duel_danger: bool = False,
              front_units: bool = False, front_per_city: bool = False) -> dict[Position, Standing]:
    """The defence picture for every city of ours, by the city's tile. `walls`: the cities with City Walls.
    `treaties`: whether units of powers under a treaty with us count (a little: the garrisons are sized with them,
    since a treaty can be broken). `alarms`: pressure the game has warned of without our seeing it - "Barbarian
    raiding party lands near Leipzig" - counted as evidence. `weakness`: our rank below the best in Military
    Service, which makes every neighbour's city weigh more (war_pressure). `latent` False leaves the neighbours'
    pressure short of war out, and the barbarians seen about: evidence alone, for the posture. `means`: how enemies
    may come unseen (exposure), on top of the fog's own UNSEEN. `era_attack`: our own best attacker's attack, which
    stands for what an enemy may send where none of its attackers has been seen (ERA_ATTACK_SHARE of it). `threat`: the
    realm's threat (threat_scale, H27) - above 1 the means of the peoples at war with us to come unseen count as
    evidence for the garrisons too, times the threat, and so does their cities' war pressure: 21 threatened cities
    stood with no guard while their fall came by parachute, rail and landing, no stack in sight to answer.
    `works_duel` (H29): the strongest attackers shown that City Walls, a SAM battery and a Coastal Fortress stop are
    counted, so the works are valued in the duel too - in a quiet realm a share of it (QUIET_WORKS_SHARE).
    `counter_duel` (H39): a guard's attack valued in the duel against the strongest attacker's defence in the open.
    `ship`: our capital's tile and what our spaceship is worth (bot.ship_at_stake) - the game destroys the ship with
    the capital, launched or not, so the Palace city's stake carries it: b769 (Prince) led the race 1848-1870 against
    1906-1940 when Rome, "needs 49-83, has 0-12, risk 50-66 %" for seven turns at a city's stake (a Mech. Inf. at 125
    gold "gain 147" not bought), fell at t399 with the ship; b748, b800, b809 lost theirs the same way.
    `era_scale` (H85's arm, 0 off it): the hit points x firepower of our own best attacker - the duel's assaults are
    counted in the strongest attacker's units (`Standing.attacker_scale`: the one seen's, else this).
    `duel_build` (H107's arm): a further guard asked for and built at the better of the curve's and the duel's worth
    (`Standing.further_worth`). `duel_danger` (H120's arm): a city's danger is the greater of the curve's and the
    duel's (`Standing.danger_seen`, `Standing.under_attack`). `front_units` (H195's arm): where the strongest
    attacker shown is a power's at war with us (`front_attacker`), the duel is fought in its own terms
    (`Standing.front`, `_front_fall`) and, if City Walls do not stop it, the guards without the walls - b061 read Rome "risk 6-7 %" against veteran Howitzers the turns before it fell.
    `front_per_city` (H215 step 1b, with `front_units`): each city's front is the strongest attacker at war that bears
    on it (`front_in_reach`) - also where the realm's strongest shown is of a power at peace - the realm's where none
    does."""
    cities = belief.world.cities
    seen_attack, seen_open, seen_scale = strongest_attacker_of(belief, treaties)
    attacker = max(ERA_ATTACK_SHARE * era_attack, seen_attack)
    scale = 1.0 if era_scale <= 0.0 else seen_scale if seen_attack >= attacker > 0 else era_scale
    front: Front | None = None
    if front_units and seen_attack >= attacker > 0 and (front := front_attacker(belief, treaties)) is not None:
        scale = max(scale, float(max(1, front.hit_points * front.firepower)))
    # the attacker's defence in the open is known where the strongest attacker the cities meet is one seen
    attacker_open = seen_open if seen_attack >= attacker > 0 else 0.0
    walled, aloft, at_sea = (tuple(strongest_attacker(belief, treaties, stops)
                                   for stops in (civilopedia.walls_stop, civilopedia.sam_stops,
                                                 civilopedia.coastal_stops)) if works_duel else (0.0, 0.0, 0.0))
    # a realm at war with nobody and under no threat counts a share of the works' duel (QUIET_WORKS_SHARE)
    quiet = threat <= 1.0 and not any(belief.at_war_with(k.owner) for k in belief.world.known_cities
                                      if k.owner != belief.my_civ)
    works_share = QUIET_WORKS_SHARE if quiet else 1.0
    # a defender doubled against horse (Pikemen) counts by the mounted share of the attack it faces, in the strength,
    # the guards' duel and every guard weighed for the city (Standing.horse)
    # ... the attack facing each city where its attackers are seen near it, else the realm's
    realm_horse = horse_seen(belief)
    horse = {c.position: horse_near(belief, c.position, realm_horse) for c in cities}
    strength = {c.position: city_strength(belief, c, c.position in walls, horse[c.position]) for c in cities}
    guards = {c.position: defender_strengths(belief, c, c.position in walls, horse[c.position]) for c in cities}
    # a realm of one or two cities loses much of itself with one: its last city is all it has
    last = LAST_CITIES_STAKE if len(cities) <= 2 else 1.0
    counted_by = {o.position: max(1, sum(1 for c in cities if c.position != o.position and belief.city_travel.get(
        c.position, {}).get(o.position, float("inf")) <= REINFORCE_REACH)) for o in cities}
    out: dict[Position, Standing] = {}
    for c in cities:
        # what could come here, with each raider's strength shared between the cities it could reach
        # every city carries some pressure for what we have not seen; the coast carries more once raiders take to sea
        seen = seen_threat(belief, c.position, treaties)
        # what the neighbours could send: a guard is in one place - its strength shared among the cities that count
        # on it, and even by rail a move away (b596: a railroaded core counted every neighbour's whole garrison at
        # full strength, each city's shortfall was 0, and 14 cities fell held by nobody, never on the defence list)
        support = 0.0
        for o in cities:
            d = belief.city_travel.get(c.position, {}).get(o.position, float("inf"))
            if o.position != c.position and d <= REINFORCE_REACH:
                support += strength[o.position] / counted_by[o.position] * REINFORCE ** max(1.0, d)
        # ... and what the neighbours' cities mean: the powers at war (evidence) and those short of war (a guess)
        at_war_pressure, latent_pressure = war_pressure_parts(belief, c.position, weakness=weakness, latent=latent,
                                                              threat=threat)
        seen += at_war_pressure + latent_pressure
        seen += (alarms or {}).get(c.position, 0.0)
        # the coast carries more once raiders take to sea, and the more the barbarians have been about of late:
        # pirates land within six squares of a city (strategy-guides: BARB), and the hordes grow with the turns
        coast = UNSEEN_COAST * (1.0 + (HORDES_SCALE * belief.barbarian_activity() if latent else 0.0)) \
            if belief.is_coastal(c.position) and belief.turn >= COAST_FROM else 0.0
        # the means enemies have of coming unseen: the fog's pressure for the garrisons; for the posture (latent
        # False), the means of those at war with us count as evidence
        exposed = exposure(belief, c.position, means, at_war_only=not latent) if means is not None else 0.0
        unseen = UNSEEN + coast + (exposed if latent else 0.0)
        seen += 0.0 if latent else exposed * threat
        if latent and threat > 1.0 and means is not None:
            seen += exposure(belief, c.position, means, at_war_only=True) * threat
        carried = ship[1] if ship is not None and ship[0] == c.position else 0.0
        # H215 step 1b: the city's own front, where an attacker at war bears on it and outdoes the era's guess
        c_front, c_attacker, c_open, c_scale = front, attacker, attacker_open, scale
        if front_units and front_per_city and (near := front_in_reach(belief, c.position, treaties)) is not None \
                and near[1] >= ERA_ATTACK_SHARE * era_attack:
            c_front, c_attacker, c_open = near
            c_scale = float(max(1, c_front.hit_points * c_front.firepower))
        out[c.position] = Standing(c.name, c.position, strength[c.position], support, seen + unseen, seen,
                                   (STAKE_BASE + STAKE_PER_SIZE * c.size) * weights.security * last + carried,
                                   _ground(belief, c.position), c.position in walls, c_attacker,
                                   tuple(guards[c.position]), walled, aloft,
                                   at_sea if belief.is_coastal(c.position) else 0.0, works_share,
                                   c_open, counter_duel, horse[c.position], carried, c_scale, duel_build,
                                   max(0.0, seen - latent_pressure), duel_danger, c_front)
    return out


def seen_threat(belief: Belief, position: Position, treaties: bool = True, at: Position | None = None,
                within: int | None = None) -> float:
    """What the foreign units remembered bring to bear on our city at `position` (`standings`' seen pressure), each
    raider's strength shared between the cities it could reach by the moves to each (a drop within its reach is one:
    Belief.reach_distance). `at`: only the units seen on that tile - a stack's own share of the city's pressure, what
    killing it takes off (`Standing.relieved`). `within`: only the units that reach the city within that many turns
    (weighed as on the whole horizon) - what bears on a city left for a turn (`one_turn_evidence`)."""
    cities = belief.world.cities
    seen = 0.0
    for sighting, force in belief.threat_terms(position, treaties=treaties):
        if at is not None and sighting.position != at:
            continue
        stats = belief.knowledge.unit(sighting.kind)
        if within is not None:
            moves = max(1, stats.moves if stats is not None else 1)
            gap = max(0, belief.reach_distance(sighting, stats, position) - moves * (belief.turn - sighting.seen_turn))
            if gap > moves * within:
                continue
        weights_by_city = {o.position: SHARE_DECAY ** belief.reach_distance(sighting, stats, o.position)
                           for o in cities}
        total = sum(weights_by_city.values())
        seen += force * (weights_by_city[position] / total if total > 0 and position in weights_by_city else 1.0)
    return seen


def one_turn_evidence(belief: Belief, position: Position, at: Position, threat: float = 1.0,
                      alarm: float = 0.0) -> float:
    """H198 v8: the evidence that bears on our city at `position` for the one turn a walker that killed the stack at
    `at` stands out of it (`Sortie.stays`): the units seen that reach it within a turn, the stack's own left out
    (`seen_threat` within 1), the powers at war by their cities and blows within ONE_TURN_REACH (`war_pressure_parts`),
    and the city's `alarm`. Not the whole horizon's: a city left empty for one enemy move falls only to what can be at
    its gate in that move, as a player sees it - the second machine's L101: last guards at odds 0.86-1.00 against a
    lone Howitzer beside us were kept home, "Valencia risks 240, its last guard", by the three turns' evidence of a
    city empty for one, and the stack took another city."""
    near = seen_threat(belief, position, within=1) - seen_threat(belief, position, at=at, within=1)
    return max(0.0, near) + war_pressure_parts(belief, position, latent=False, threat=threat,
                                               reach=ONE_TURN_REACH)[0] + alarm


def strongest_attacker(belief: Belief, treaties: bool = True,
                       kind: "Callable[[UnitStats], bool] | None" = None) -> float:
    """The attack of the strongest attacker a hostile power has shown us within ATTACKER_MEMORY turns, veterans at
    theirs: what it may send against any city of ours. `treaties` False leaves out the powers bound to us by a
    treaty (the posture's evidence). `kind`: only the attackers it accepts, ships included (a work's duel)."""
    return strongest_attacker_of(belief, treaties, kind)[0]


def strongest_attacker_of(belief: Belief, treaties: bool = True,
                          kind: "Callable[[UnitStats], bool] | None" = None) -> tuple[float, float, float]:
    """The same (`strongest_attacker`), with that attacker's defence in the open (veterans counted, no ground or
    fortification): what a counter-attack of ours meets where its stack stands (H39) - and its hit points x
    firepower, what its attack value is over its bare attack (H85; 1 where none is seen)."""
    best = _strongest_shown(belief, treaties, kind)
    if best is None:
        return 0.0, 0.0, 1.0
    _, stats, value = best
    vet = value / stats.attack_value
    return value, stats.defense_value * vet, float(max(1, stats.hit_points * stats.firepower))


def front_attacker(belief: Belief, treaties: bool = True) -> "Front | None":
    """H195: where the strongest attacker shown (`strongest_attacker_of`) is of a power at war with us, how it fights
    a city (`Front`): its hit points, firepower and moves, whether it walks through City Walls (not
    `civilopedia.walls_stop`: the Howitzer), and how far it presses on after a won fight - the game's AI only at
    AI_PRESS_MARGIN (rev 5: by its hit points lost against its moves left), a player always (the cautious prior),
    and, rev 4, how many of the game's AI's one-move attackers
    fight in the turn (AI_ONE_MOVE_SHARE; a player's all); None where none is shown or its owner is not at war with
    us - the arm acts at war only (H85, which scaled every attacker, bought guards at peace and was reverted)."""
    best = _strongest_shown(belief, treaties)
    if best is None or not belief.at_war_with(best[0].owner):
        return None
    return _front_of(belief, best[0], best[1])


def front_in_reach(belief: Belief, position: Position,
                   treaties: bool = True) -> "tuple[Front, float, float] | None":
    """H215 step 1b (`standings`' `front_per_city`): the front of the city at `position` alone - the strongest
    attacker (`_strongest_shown`'s order) of a power at war with us among the units seen that bear on the city
    (`Belief.threat_terms`, the threat horizon's reach) - with its attack value and defence in the open (veterans
    counted); None where none does (the city's threat is the war's pressure: the realm's front stands for it). The
    realm's strongest applied to every city read each in the duel of whatever was strongest anywhere: t215p003a's
    Verona read 0.97-1.00 for a veteran Bomber and 0.80 at t410 for a Howitzer that stood by other cities (L142)."""
    best: "tuple[Sighting, UnitStats, float] | None" = None
    for s, _ in belief.threat_terms(position, treaties=treaties):
        if belief.turn - s.seen_turn > ATTACKER_MEMORY or not belief.at_war_with(s.owner):
            continue
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT, Role.SHIP):
            continue
        value = stats.attack_value * (VETERAN if s.veteran else 1.0)
        if value > (best[2] if best is not None else 0.0):
            best = (s, stats, value)
    if best is None:
        return None
    s, stats, value = best
    return _front_of(belief, s, stats), value, stats.defense_value * value / stats.attack_value


def _front_of(belief: Belief, s: Sighting, stats: UnitStats) -> Front:
    """How the attacker seen (`s`, of kind `stats`) fights a city of ours (`Front`, `front_attacker`). A bomber's
    attack ends its turn (game-internals, the air rules seen in play): an aircraft that does not attack aircraft
    and has a range of turns aloft (Bomber, Stealth Bomber) makes one fight, whatever its moves (L142: a veteran
    Bomber read at three fights put Verona's fall at 0.97, at one 0.46)."""
    ai = belief.ruler(s.owner) is Opponent.AI
    bomber = stats.domain is Domain.AIR and not stats.attacks_air and stats.range > 1
    return Front(stats.hit_points, stats.firepower, 1 if bomber else min(FRONT_FIGHTS, max(1, stats.moves)),
                 not civilopedia.walls_stop(stats), (AI_PRESS_MARGIN if stats.firepower <= 1 else 0.0) if ai else None,
                 AI_ONE_MOVE_SHARE if ai and stats.moves <= 1 else 1.0)


def _strongest_shown(belief: Belief, treaties: bool = True, kind: "Callable[[UnitStats], bool] | None" = None,
                     owner: "Callable[[int], bool] | None" = None) -> "tuple[Sighting, UnitStats, float] | None":
    """The sighting of the strongest attacker shown (`strongest_attacker_of`), its kind and its attack value with
    its veterancy; None where none is. `owner`: only the powers it accepts (by civ)."""
    best: "tuple[Sighting, UnitStats, float] | None" = None
    for s in belief.sightings:
        if belief.turn - s.seen_turn > ATTACKER_MEMORY or belief.hostility(s.owner) <= 0.0 \
                or (not treaties and belief.under_treaty(s.owner)) or (owner is not None and not owner(s.owner)):
            continue
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT) \
                or (kind is None and stats.role is Role.SHIP) or (kind is not None and not kind(stats)):
            continue
        value = stats.attack_value * (VETERAN if s.veteran else 1.0)
        if value > (best[2] if best is not None else 0.0):
            best = (s, stats, value)
    return best


def starved_away(size: int, stored: int, surplus: int | None, hungry: bool) -> bool:
    """Whether a city of ours that is gone starved away rather than fell: seen hungry, of size one when last seen,
    and its last food surplus more than its food box held - the famine empties a city of one (b686: Neapolis,
    Hispalis, Byzantium, all counted as fallen to an enemy). A size-1 city an enemy takes is destroyed too, so the
    food read decides."""
    return hungry and size <= 1 and surplus is not None and surplus < 0 and stored + surplus < 0


def incite_distance(capital: Position, at: Position, width: int) -> int:
    """The distance a revolt's price is reckoned by (game-internals, "The price of a revolt"): from the owner's capital
    to the tile the inciting agent stands on, a diagonal step one and a half - in the game's doubled coordinates
    u = (dx + dy) / 2 and v = |dx - dy| / 2 (dx the short way round where the world wraps), the longer plus half the
    shorter, rounded down."""
    dx = abs(capital.x - at.x)
    if width:
        dx = min(dx, width - dx)
    dy = abs(capital.y - at.y)
    u, v = (dx + dy) // 2, abs(dx - dy) // 2
    return max(u, v) + min(u, v) // 2


def incite_price(treasury: int, distance: int, size: int, courthouse: bool = False, disorder: bool = False,
                 spy: bool = False) -> int:
    """What the game asks to incite a revolt in a city (DISSIDENTS' %NUMBER0, measured to the gold in the dev game):
    its owner's treasury + INCITE_BASE over the distance + 3 (`incite_distance`, halved by a Courthouse), times its
    size; halved in civil disorder; a Spy is asked a sixth less than a Diplomat."""
    d = distance // 2 if courthouse else distance
    price = (max(0, treasury) + INCITE_BASE) // (d + 3) * size
    if disorder:
        price //= 2
    if spy:
        price -= price // 6
    return price
