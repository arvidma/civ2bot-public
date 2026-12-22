"""The campaign: the operation that takes a foreign city.

A campaign goes through three stages. GATHER: attackers walk to a staging city (our city nearest the target) until
the force is complete. MARCH: the force walks to a siege tile next to the target - defensible ground if there is
any - with a defender as escort. ASSAULT: units next to the city attack while their health holds; a unit that walks
into the city once its defenders are gone takes it.

Everything here is pure. The campaign is reconsidered every turn: it ends when the city is ours or gone, and is
abandoned when it drags on or the force has been beaten.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from functools import lru_cache
from enum import Enum
from typing import TYPE_CHECKING, Callable, Container, Iterable, Mapping, Sequence

from civ2bot.rulebook import ImprovementKey
from civ2bot.civilopedia import terrain_defense
from civ2bot.units import Battle
from civ2bot.world import KnownCity, Position, Terrain
from . import air
from . import defence
from . import intelligence
from . import strike
from .belief import BARBARIANS, Belief
from .knowledge import Role, UnitStats
from .strike import Garrison
from .garrison import grown
from .operation import UPKEEP, stall_fade

if TYPE_CHECKING:
    from civ2bot.world import Unit
    from .operation import Timing

MAX_DISTANCE = 14                    # moves from our nearest city to a target worth a campaign
CAMPAIGN_STALL = 20                  # turns without progress - more of the force at its rally point, nearer the target,
                                     # a defender killed - after which a campaign is abandoned; otherwise it is valued
                                     # again each turn (reconsider) and runs as long as it is worth running
HAVEN_REACH = 3                      # tiles from the siege within which a city of ours holds the force as if at the siege
MARCH_SHARE = 0.75                   # the share of the force that must be at the staging city before it marches
ASSAULT_SHARE = 0.6                  # ... and at the siege tile before it attacks
MIN_LANDING = 3                      # units a transport must carry for a war across the sea: two attackers and a defender
OVERSEAS_DISTANCE = 30               # moves from our nearest port to a target across the sea worth a campaign
LIFT_TRIPS = 3                       # H155: the most trips of our transports a war across the sea plans its force over
                                     # (each further trip a round trip later: lift_turns)
SEA_WORTH = 0.6                      # what a target across the sea is worth against one at home: the crossing, and the
                                     # force that can be landed at once
RIVAL_LOSS = 0.5                     # what a city taken is worth besides, as a share of what it yields us: its owner's loss
TREATY_BREAK = 60.0                  # what breaking a treaty to march costs besides: the reputation every people reads;
                                     # the war with all of the people, and with no peace to end it (a betrayal), is in
                                     # `war` (bot.war_costs: war.rounds, BETRAYED_ROUNDS)
BARRED_TURNS = 20                    # turns an abandoned target is not planned against at all
SACK_BASE = 70.0                     # gold, and often an advance, taken with any city that survives the fall ...
SACK_PER_SIZE = 12.0                 # ... and more of it from a larger one
RAZED_SIZE = 1                       # a city this small is destroyed as it falls: no sack, and no city either
RAZED_WORTH = 25.0                   # what razing one is worth all the same: one fewer place for them to build from
NUCLEAR_RELIEF_TURNS = 40           # turns of a nuclear power's strikes on us a city of its taken spares its share of
RELIEF_WORTH = 10.0                  # shields a point of war pressure taken off our cities is worth (target_value)
KEEPING = 0.06                       # how much the pressure a taken city will sit under discounts what it is worth
VICTORY_CLOCK_LEFT = 300             # under bloodlust, the turns left of the game from which the clock urges the conquest
VICTORY_CLOCK_TURNS = 200            # ... in full this many turns later (H34: 89 bloodlust matches, no win)
WINNABLE_ODDS = 0.5                  # under bloodlust, the odds a target is taken at from which its war is the
                                     # conquest's to begin (conquest_entry): a city the campaign cannot take opens no war
CONQUEST_FLOOR = 0.2                 # H67: under bloodlust the conquest's urgency from the start, the clock above it
PAUSE_POSTPONES = 0.4                # H67: the share of a people's victory shares a pause with it gives away: the
                                     # conquest put off a cease-fire's 16 turns at ~0.97 a turn (1 - 0.97**16)
CONQUEST_SHARE_WARLORD = 0.3        # H75: the share of the game's worth a conquest victory stands for outside bloodlust
                                     # at Chieftain and Warlord (goal 2: conquest always there) - beside the space race,
                                     # so above bloodlust's floor (CONQUEST_FLOOR, the only win there) only by the AIs'
                                     # weakness, and less what our landing first already holds (conquest_share)
CONQUEST_SHARE_PRINCE = 0.15         # H75: ... at Prince, in full only for a realm well ahead (CONQUEST_STRONG_FULL)
CONQUEST_STRONG_FROM = 1.5           # H75: at Prince, our cities over the largest rival's known from which it counts
CONQUEST_STRONG_FULL = 3.0           # ... and in full from this many times
CONQUEST_BASE = 6                    # H75: the cities a realm founds before a war of choice is priced as the victory:
                                     # no early gamble (strategy.CONQUER_FROM_CITIES lets a realm of five conquer)
WAR_LOSS_LOW = 0.04                  # H75 (b): the share of the realm a war of our choosing at Chieftain or Warlord is
                                     # expected to cost at most - pass 305, b700-b862: 9 wars we began there lost 10
                                     # cities (0.026 of the realm a war, the worst 0.15), 120 the AIs began 0.014;
                                     # provoked_cost read ~0.13 a city the war opens (h304a t130: 2.7 of 21 cities)
WAR_LOSS_PRINCE = 0.07               # ... at Prince: 9 wars we began lost 23 cities (0.064 a war), the AIs' 300 0.037
WARLORD_LEVEL = 1                    # the game's difficulty as its index (lobby.Difficulty): Chieftain 0, Warlord 1
PRINCE_LEVEL = 2                     # ... Prince 2
FIND_SHARE = 0.01                    # H67 (d): the share of the unseen peoples' victory a ship's search for their
                                     # cities is worth - the conquest's first step (b801: 6 peoples, 100000 x 0.2 -> 200)
FIND_SHIPS = 2                       # H67 (d): the ships that search the sea at once while a people's cities are unseen
SEARCH_PEOPLE_WORTH = 50.0           # H69: what a sea search is worth for each people whose cities are unseen outside
                                     # bloodlust - contact's exchanges (~5 by t300 with contact, pass 178) and the race's
                                     # watch: blind seats were outraced by an AI 6 of 18, sighted 4 of 38 (pass 245)
SEARCH_RIVALS = 2                    # H69: the rivals every game has (the game is set up with three peoples at least)
SEARCH_SIGHT = 3                     # under bloodlust, the moves round a sea frontier tile whose unknown a ship sent
                                     # there to search for an unseen people is on its way to opening (search_target)
SEARCH_DISCOUNT = 0.85               # ... what that unknown is worth a turn's sail further off: b913's two Transports
                                     # took the nearest edge of the known map, W, E, W along their own island's rim,
                                     # 20 % of the map known 65 turns after the last rival's cities were all unseen
RIVAL_HINT = 3.0                     # ... how much more an unknown weighs near where the unseen people's units were seen
HINT_REACH = 12                      # ... the tiles from such a sighting within which the unknown counts as near it
SEARCH_SPREAD = 8                    # ... the tiles round another searching ship's goal whose unknown is that ship's
SEARCH_LEG = "search"                # the EXPLORE task's leg of a ship searching for an unseen people
SEARCH_TURNS_SAVED = 5.0             # under bloodlust with no rival city known, the turns a ship searching brings the
                                     # find forward by (stalled_finding): the conquest waits on it
DELAY_DEFENCE = 0.25                 # ... the rival's defence grown in a turn's wait, as a share of that turn's victory
DELAY_FLOOR_TURNS = 20               # ... the fewest turns left a turn's wait is reckoned against (the last are all
                                     # of the conquest there is)
SEARCH_SHIP_WORTH = 500.0            # the search's worth a ship must carry to be sent and built for it (search_ships)
FIND_SHIPS_MAX = 6                   # the most ships searching at once
SEARCH_KEEP_TURNS = 20               # H182: the turns a hull built for the search is kept at it, its upkeep counted
MARGIN = 0.3                         # how much better another city must look before the force turns on it instead
DELIVERY_TURNS = 50                  # H209: the last turns of ours with a campaign under way the senate's war price
                                     # reads the war's delivery over (senate_delivery) ...
DELIVERY_REACH = 150                 # ... looking back no further than these turns
DELIVERY_PRIOR = 0.5                 # ... and the cities counted taken, and expected, besides those read
DROP_TOLL = 0.5                      # the share of a dropped force's shields a begin that goes nowhere loses (H25)
DROP_FADE = 0.93                     # ... a turn: half gone in ten
TURN_BACK_FADE = 0.9                 # H163: the swing a turn away claimed, charged to a turn back - a turn: half gone in
                                     # seven (reconsider's `turned_back`)
TRAVEL = 0.93                        # how a target's worth falls per move the force must still walk to reach it
RESISTANCE_STEP = 1.0                # attackers the force wants more of, per assault that got nowhere
RESISTANCE_DECAY = 0.93              # ... fading with the turns: walls come down and defenders die
WALLED = 3                           # attackers a walled city wants beyond its size: the map shows the walls
ODDS_STEEPNESS = 2.0                 # how sharply an assault's odds rise with how far our attacker outclasses their defender
ATTACKER_PRICE = 40.0                # shields an attacker that falls in a failed assault costs us
FORCE_TURN = UPKEEP                  # what a turn in the field costs, each unit of the force (operation.UPKEEP)
FORCE_ODDS = 0.75                    # the chance of taking the city the force is sized for (force_wanted) ...
FORCE_CAP = 24                       # ... with at most this many attackers: a city that wants more is not taken by size
CROSSING_SPARE = 0.2                 # program F6: an overseas force is asked this share above the strike's fewest
                                     # (at least one): b1113's war ferries were sunk at the pickup or on the way, and a
                                     # force sized at the minimum stalled at the staging port for the one lost
PLAN_RUNS = 120                      # simulated assaults per estimate while planning (strike.RUNS for the assault itself)


class Stage(Enum):
    GATHER = "gather"
    MARCH = "march"
    ASSAULT = "assault"


class ClockCarried(Enum):
    """Where a campaign keeps its stall clock through a change (clock_carried), for its typed line."""
    TURN = "turn"                    # its force turned on another city (reconsider)
    WAYPOINT = "waypoint"            # a city on the way taken first (the bot's consider_waypoint)
    HELD = "held"                    # a strike held back while a pause holds (the bot's held_from_striking)


@dataclass(frozen=True)
class Campaign:
    city: str                        # the target's name, for the log
    target: Position                 # ... and its tile, which the campaign is known by
    owner: int
    staging: Position                # our city nearest the target
    siege: Position                  # the tile next to the target the force gathers on
    force: int                       # attackers wanted
    stage: Stage
    started_turn: int
    stage_turn: int
    value: float
    resistance: float = 0.0          # what the assaults have taught us: attackers wanted beyond the city's size
    overseas: bool = False           # the target is across the sea: the force gathers at a port and the ferry lands it
    progress_turn: int = -1          # the last turn the campaign came on (advance), -1: its start
    progress: float = -1e9           # ... and how far it had come then
    war: float = 0.0                 # the cost of the war it begins (war.py), deducted from `value`: none where the war is on

    def rally_point(self) -> Position:
        # across the sea the force waits at the port while it marches: the ferry carries it to the siege
        if self.stage is Stage.GATHER or (self.overseas and self.stage is Stage.MARCH):
            return self.staging
        return self.siege

    def __str__(self) -> str:
        return f"campaign against {self.city} {self.target} ({self.stage.value}, force {self.force}, worth {self.value:.0f})"


def size_at_fall(belief: Belief, city: KnownCity) -> int:
    """H165: the size `city` is expected to have when its last defender is beaten - each defender a land unit beats in
    a city without City Walls costs it a citizen (the game's rule, docs/reference/game-internals.md), a walled city
    keeps its size. The defenders expected: the garrison prior by its size (its ruler's garrison_base, garrison_per_size), or
    the foreign units seen standing in it where more. Off the arm (`belief.assault_shrinks`), the size seen."""
    size = city.size_when_seen
    if not belief.assault_shrinks or intelligence.defences_expected(belief, city, ImprovementKey.CITY_WALLS) >= 0.5:
        return size
    seen = sum(1 for s in belief.sightings if s.position == city.position and s.owner == city.owner)
    ruler = belief.figures(city.owner)
    beaten = max(int(ruler.garrison_base + int(size * ruler.garrison_per_size)), seen)
    return max(0, size - beaten)


def target_value(belief: Belief, city: KnownCity) -> float:
    """What taking the city is worth, before its cost.

    Two things come with a city. What it yields from then on - about what a city of that size yields, the same scale
    as a settler's new one - and what is taken in the sack: gold from their treasury, and often an advance. The sack
    does not depend on how good the ground is, which founding a city does, so a small city in a poor place is still
    well worth taking. A city of one is the exception: it is destroyed as it falls, so there is neither sack nor
    city, only one fewer place for them to build from.

    Against that stands the keeping of it. A city among the enemy's own is sacked back as easily as it was taken, so
    what it is worth is discounted by the pressure it will sit under once it is ours - counted without itself, since
    it stops being theirs the moment it falls."""
    at_war = belief.at_war_with(city.owner)
    # (H165: at the size the assault leaves it - an unwalled city whose defenders outnumber its citizens falls as
    # rubble: b017 s1 Athens t170, b018 s1 four of seat 3's cities t319-373, every city assaulted destroyed)
    size = size_at_fall(belief, city)
    if size <= RAZED_SIZE:
        return RAZED_WORTH * (1.5 if at_war else 1.0)
    # what the city yields, ours from now on - and what its owner loses with it (RIVAL_LOSS): a city that was theirs
    # and is ours is conquest and expansion in one move
    worth = (40.0 + 35.0 * size) * (1.0 + RIVAL_LOSS) + SACK_BASE + SACK_PER_SIZE * size
    if at_war:
        worth *= 1.5
    # ... and the relief: the pressure a hostile city puts on ours (defence.war_pressure) ends when it is taken - the
    # best defence of a border is the city across it, at war in full and short of war by its people's hostility (a
    # city placed where it threatens ours is worth taking for that alone)
    worth += RELIEF_WORTH * belief.hostility(city.owner) * sum(
        defence.AT_WAR * defence.NEIGHBOUR_DECAY ** d for c in belief.world.cities
        if (d := belief.distance(city.position, c.position)) <= defence.NEIGHBOUR_REACH)
    # ... and a power that has used nuclear weapons goes on striking until it is gone: each city of its taken takes
    # its share of the weapons' bases with it - its toll on us over NUCLEAR_RELIEF_TURNS (air.nuclear_toll), shared
    # among its cities known (one that boasted of them and has struck none yet at NUCLEAR_BOAST_RATE)
    if city.owner in belief.nuclear_used or city.owner in belief.nuclear_armed:
        theirs = sum(1 for k in belief.world.known_cities if k.owner == city.owner)
        worth += air.nuclear_toll(belief, city.owner, NUCLEAR_RELIEF_TURNS) / max(1, theirs)
    return worth / (1.0 + KEEPING * defence.war_pressure(belief, city.position, ignore=city.position))


def victory_urgency(turns_left: float) -> float:
    """How pressing the conquest is under bloodlust, 0..1, by the clock: from VICTORY_CLOCK_LEFT turns before the
    game ends, in full VICTORY_CLOCK_TURNS later. Under bloodlust no ship is built, so the only victory is the last
    rival's last city: a realm at peace when the calendar runs out has won nothing - b525's Romans expanded for 570
    turns at peace with both rivals, and none of 89 bloodlust matches was won (the space race has its own clock,
    bot.space_urgency)."""
    return min(1.0, max(0.0, (VICTORY_CLOCK_LEFT - turns_left) / VICTORY_CLOCK_TURNS))


def victory_shares(belief: Belief, game_worth: float, urgency: float) -> dict[Position, float]:
    """What each rival city known is worth besides itself under bloodlust: its share of the victory - the game's
    worth at the clock's urgency, shared by the rival cities that stand between us and it (the barbarians' do not
    count: the game is won with every other civilization destroyed). The fewer are left, the more each is worth: the
    last cities of the last rival are the game."""
    rivals = [k.position for k in belief.world.known_cities if k.owner not in (BARBARIANS, belief.world.my_civ)]
    if not rivals or urgency <= 0.0:
        return {}
    each = game_worth * min(1.0, urgency) / len(rivals)
    return {at: each for at in rivals}


def conquest_share(level: int, ours: int, biggest: int, landing_first: float) -> float:
    """H75: what a conquest victory stands for outside bloodlust, as a share of the game's worth (the urgency
    `victory_shares` spreads over the rival cities known): CONQUEST_SHARE_WARLORD at Chieftain and Warlord; at Prince
    CONQUEST_SHARE_PRINCE by how far our cities outnumber the largest rival's known (from CONQUEST_STRONG_FROM, in full
    at CONQUEST_STRONG_FULL); nothing above Prince, nor for a realm of fewer than CONQUEST_BASE cities. Weighed
    against the space race by expected value: less the chance our ship lands first (`landing_first`, the race's
    reading), which ends the game before the last rival city falls. b846/b852/b858 (Warlord, won by space): every
    people signed into peace at first contact at "fighting on wins 0", no attacker before t213, 0 rival cities taken -
    outside bloodlust a rival city was worth its own yield alone, and a war of choice paid its whole cost for it."""
    if ours < CONQUEST_BASE:
        return 0.0
    if level <= WARLORD_LEVEL:
        share = CONQUEST_SHARE_WARLORD
    elif level == PRINCE_LEVEL:
        strength = ours / max(1, biggest)
        share = CONQUEST_SHARE_PRINCE * max(0.0, min(1.0, (strength - CONQUEST_STRONG_FROM)
                                                     / (CONQUEST_STRONG_FULL - CONQUEST_STRONG_FROM)))
    else:
        return 0.0
    return share * max(0.0, 1.0 - max(0.0, min(1.0, landing_first)))


PATHS_SHARE = 0.3                    # H93 (queue item LJ): the share of the game's worth a conquest victory stands for at
                                     # most outside bloodlust, the conquest path's part of it by the two paths' worth
                                     # (victory_paths) - CONQUEST_SHARE_WARLORD's size, with no level to gate it
PATHS_STRENGTH_FROM = 1.0            # H93: our cities over the largest rival's known from which a conquest has a chance
PATHS_STRENGTH_FULL = 2.5            # ... and is taken as sure (doubted: the "H93 victory paths" line is for fitting it)
PATHS_TURNS_A_CITY = 3.0             # H93: turns a rival city known takes to fall for a realm of CONQUEST_BASE cities
                                     # (a larger realm the faster, by its cities over that)
PATHS_DISCOUNT = 0.995               # H93: what a win a turn later is worth against one now (earlier counts higher)
SPACE_PRIOR_CHANCE = 0.5             # H93: our ship's chance of landing first before any race is read (a balanced start)
SPACE_PRIOR_TURN = 400               # ... and the turn it lands then (Prince space wins land ~t390-t400)
SPACE_PRIOR_LATE = 40                # H95 (H93 refined): with no race read, the prior lands no sooner than the turns a
                                     # race begun now would take - not "due now" past SPACE_PRIOR_TURN (b1005 s2 t400-t439 "space 0.50 in 0" held the
                                     # conquest share at 0.14 while no ship was built); doubted, read from the lines
PATHS_FLOOR = 0.5                    # H95: the two paths' worth taken as at least a coin toss's in the conquest's part -
                                     # a hopeless conquest beside a lost race is no full share (b1005 s2 t451 "conquest
                                     # 0.02 in 33, space 0.00 in 193" → 0.300); the rest stands for ranking high


@dataclass(frozen=True)
class VictoryPaths:
    """H93 (queue item LJ, the user 2026-11-19: space or conquest is an open question at every level): both victory
    paths' estimated chance and expected turns from now, each worth its chance discounted to now, and the conquest's
    share of the game's worth by how its worth stands against the space path's."""
    conquest_chance: float
    conquest_turns: float
    space_chance: float
    space_turns: float
    floor: float = 0.0               # H95: the least the paths' worth counts for in the conquest's part (0 = H93's)

    @property
    def conquest_worth(self) -> float:
        return self.conquest_chance * math.pow(PATHS_DISCOUNT, self.conquest_turns)

    @property
    def space_worth(self) -> float:
        return self.space_chance * math.pow(PATHS_DISCOUNT, self.space_turns)

    @property
    def conquest_part(self) -> float:
        """The conquest path's part of the two paths' worth (0 where neither has any), that worth taken as at least
        `floor` (H95: the part of a game where neither path stands left to ranking high)."""
        total = max(self.conquest_worth + self.space_worth, self.floor)
        return self.conquest_worth / total if total > 0.0 else 0.0

    @property
    def conquest_share(self) -> float:
        """The share of the game's worth a conquest victory stands for (the urgency `victory_shares` spreads)."""
        return PATHS_SHARE * self.conquest_part


def victory_paths(ours: int, biggest: int, rivals: int, turn: int, turns_left: float,
                  landing_first: float | None, landing_turns: float | None, refined: bool = False) -> VictoryPaths:
    """H93 (queue item LJ): each victory path valued by its chance at its expected turn - no difficulty gate, no
    switch. The conquest's chance by our cities over the largest rival's known (0 from PATHS_STRENGTH_FROM, sure at
    PATHS_STRENGTH_FULL), its turns PATHS_TURNS_A_CITY for each rival city known, the faster the larger our realm over
    CONQUEST_BASE; nothing for a realm of fewer than CONQUEST_BASE cities (no early gamble). Space by the race's
    reading where there is one (`landing_first`, `landing_turns`: our landing's chance and turns), else
    SPACE_PRIOR_CHANCE at SPACE_PRIOR_TURN. A path that would end after the game's last turn has its chance cut to the
    part of it that fits. `refined` (H95): with no race read the prior lands no sooner than SPACE_PRIOR_LATE turns
    from now, and the conquest's part counts the paths' worth as at least PATHS_FLOOR."""
    def fitted(chance: float, turns: float) -> float:
        return chance * (min(1.0, turns_left / turns) if turns > 0.0 else 1.0)

    conquest_chance, conquest_turns = 0.0, 0.0
    if ours >= CONQUEST_BASE and rivals > 0:
        strength = ours / max(1, biggest)
        conquest_chance = max(0.0, min(1.0, (strength - PATHS_STRENGTH_FROM)
                                       / (PATHS_STRENGTH_FULL - PATHS_STRENGTH_FROM)))
        conquest_turns = rivals * PATHS_TURNS_A_CITY * CONQUEST_BASE / ours
    if landing_first is not None and landing_turns is not None:
        space_chance, space_turns = max(0.0, min(1.0, landing_first)), max(0.0, landing_turns)
    else:
        space_chance, space_turns = SPACE_PRIOR_CHANCE, float(max(0, SPACE_PRIOR_TURN - turn))
        if refined:
            space_turns = max(space_turns, float(SPACE_PRIOR_LATE))
    return VictoryPaths(fitted(conquest_chance, conquest_turns), conquest_turns,
                        fitted(space_chance, space_turns), space_turns, PATHS_FLOOR if refined else 0.0)


def war_loss_cap(level: int) -> float | None:
    """H75 (b): the most a war of our choosing is expected to cost outside bloodlust, as a share of the realm's value
    at stake - what such wars were measured to cost at the difficulty (WAR_LOSS_LOW at Chieftain and Warlord,
    WAR_LOSS_PRINCE at Prince); None above Prince or unread (no cap: H75 prices no conquest there). The war model
    (war.cost) has no term for the difficulty: its fog, its unseen allies at their chance and a betrayal's thrice
    longer war charged h304a's Romans ~2.7 cities of 21 for each city the war opened, on the victory's scale
    (victory_weight 28.6) 13564 against Canton's 5933 - while wars at Warlord took 0.5-1.1 cities each."""
    if level < 0:
        return None
    if level <= WARLORD_LEVEL:
        return WAR_LOSS_LOW
    if level == PRINCE_LEVEL:
        return WAR_LOSS_PRINCE
    return None


def conquest_urgency(turns_left: float, floor: float = CONQUEST_FLOOR) -> float:
    """H67: how pressing the conquest is under bloodlust - the clock's urgency (victory_urgency), never under `floor`:
    the conquest is the only win there, and a clock that starts 300 turns before the end left b801's Democracy
    (t216-570) and its peace with six rivals unpriced until t270; 0 of the recent bloodlust seats took more than 2
    cities (b815, b822, b824, b826)."""
    return max(max(0.0, min(1.0, floor)), victory_urgency(turns_left))


def finding_worth(belief: Belief, game_worth: float, urgency: float) -> float:
    """H67 (d): what the search for the rivals' cities is worth under bloodlust - FIND_SHARE of the victory the
    peoples whose cities we have not seen stand for (the game's worth at the conquest's urgency, shared by the peoples
    alive; a people met counts, and with none met one unknown). Each term of H67 prices known cities only: b801's
    Romans knew none of six peoples' cities to t300 (5-7 % of the map explored), b815 none to t300 - their victory
    shares, the senate's charge and the pauses' were 0 all the while."""
    if urgency <= 0.0:
        return 0.0
    met = {p.civ for p in belief.world.powers} - {BARBARIANS, belief.world.my_civ}
    seen = {k.owner for k in belief.world.known_cities} - {BARBARIANS, belief.world.my_civ}
    alive = met | seen
    unseen = len(alive - seen) if alive else 1
    return game_worth * min(1.0, urgency) * FIND_SHARE * unseen / max(1, len(alive))


def stalled_finding(game_worth: float, turns_left: float) -> float:
    """What a ship's search is worth under bloodlust when no city of any rival is known - the conquest stalled, with
    nothing to march on until one is found (the user, 2026-11-16: every turn that passes lowers the final score, lets
    the enemy raise its defence and makes the conquest likelier to miss the calendar). A turn's wait costs the victory
    one of the turns left for it (`game_worth` over them, never fewer than DELAY_FLOOR_TURNS), and the rival's
    defence grown in it besides (DELAY_DEFENCE); a ship brings the find SEARCH_TURNS_SAVED turns forward. b913 (t330,
    ~240 turns left): ~2600 a ship, against the 295 of a share of the victory (`finding_worth`), and climbing as the
    calendar runs out."""
    return game_worth * (1.0 + DELAY_DEFENCE) / max(DELAY_FLOOR_TURNS, turns_left) * SEARCH_TURNS_SAVED


def search_ships(finding: float, floor: float = SEARCH_SHIP_WORTH) -> int:
    """The ships to search for the unseen peoples' cities at once: FIND_SHIPS, and more while the search's worth
    shared among them leaves each `floor` (the stalled conquest's: several fast hulls, not one token scout; off H182
    the flat SEARCH_SHIP_WORTH, on it the price of a hull and its keep, `search_hull_price`), FIND_SHIPS_MAX at most."""
    return max(FIND_SHIPS, min(FIND_SHIPS_MAX, int(finding // max(1.0, floor))))


def search_hull_price(shields: float, upkeep: float, w_shields: float) -> float:
    """H182: what a ship built for the sea search costs - its hull's shields and its upkeep over SEARCH_KEEP_TURNS, at
    the weights' shields. b017 s2 knew 32-34 % of the map at t530 with "worth 1364 a ship" and 2-3 ships searching:
    the flat SEARCH_SHIP_WORTH (500) let the 1364 carry two, where a 40-shield hull is a tenth of the share."""
    return (shields + upkeep * SEARCH_KEEP_TURNS) * w_shields


def search_worth(belief: Belief, rivals: int = SEARCH_RIVALS) -> float:
    """H69: what a ship's search of the sea is worth outside bloodlust - SEARCH_PEOPLE_WORTH for each people whose
    cities we have not seen: those met with no city seen, and the `rivals` not yet found at all (the game's least,
    SEARCH_RIVALS, or H110's count of the peoples in the game besides ours). One price for the explorer on both sides - the task the allocator offers a ship and the ship a port builds
    (as H67 (d)'s `finding`): b785's broker priced it at 25-60 x expansion while the allocator offered EXPLORE_WORTH 12,
    and the explorer went to every ferry leg (pass 245: 18 of 56 seats knew at most one rival city at t250)."""
    met = {p.civ for p in belief.world.powers} - {BARBARIANS, belief.world.my_civ}
    seen = {k.owner for k in belief.world.known_cities} - {BARBARIANS, belief.world.my_civ}
    unseen = max(len(met - seen), rivals - len(met | seen))
    return SEARCH_PEOPLE_WORTH * max(0, unseen)


@dataclass(frozen=True)
class RivalSearch:
    """Under bloodlust, the peoples still to be conquered whose cities we have never seen, and where we last saw units
    of theirs - what a ship searching for them goes by (search_target). Read off the map and the reports as the
    player has them: the peoples met (contact, the Foreign Minister), the cities known, the units in sight."""
    unseen: frozenset[int]               # the peoples met with no city of theirs known (none met yet: empty)
    hints: tuple[Position, ...]          # where units of theirs were seen (Belief.sightings)


def rival_search(belief: Belief) -> RivalSearch | None:
    """The search for the peoples whose cities are unseen, as `finding_worth` counts them: those met with no city known,
    or - with nobody met and no foreign city seen - the rivals not yet found. None while every people met has a city
    known: the conquest has its targets, and the search is over."""
    met = {p.civ for p in belief.world.powers} - {BARBARIANS, belief.world.my_civ}
    seen = {k.owner for k in belief.world.known_cities} - {BARBARIANS, belief.world.my_civ}
    unseen = frozenset(met - seen)
    if not unseen and (met or seen):
        return None
    hints = tuple(sorted({s.position for s in belief.sightings
                          if s.owner in unseen or (not unseen and s.owner not in (BARBARIANS, belief.world.my_civ))},
                         key=lambda p: (p.x, p.y)))
    return RivalSearch(unseen, hints)


def search_score(belief: Belief, start: Position, at: Position, speed: int, search: RivalSearch) -> float:
    """What sailing to the sea frontier tile `at` is worth to the search, against the other frontier tiles: the
    unknown within SEARCH_SIGHT of it (a rival's cities lie in the unexplored, not in a pocket of two tiles beside our
    own coast), RIVAL_HINT times more near where the unseen people's units were seen, SEARCH_DISCOUNT a turn of the
    way there at the ship's `speed`."""
    opened = belief.unknown_within(at, SEARCH_SIGHT)
    hinted = any(belief.distance(at, h) <= HINT_REACH for h in search.hints)
    turns = belief.distance(start, at) / max(1, speed)
    return opened * (1.0 + RIVAL_HINT if hinted else 1.0) * math.pow(SEARCH_DISCOUNT, turns)


def search_target(belief: Belief, start: Position, frontier: Sequence[Position], speed: int, search: RivalSearch,
                  taken: Iterable[Position] = ()) -> Position | None:
    """The sea frontier tile a ship at `start` searching for an unseen people sails for: the best `search_score`,
    away from the goals other searching ships have (`taken`, SEARCH_SPREAD) while any frontier is left beyond them.
    Not the nearest edge of the known map: b913's Transports took it, step by step along their own island's rim, and
    the last rival's cities stayed unseen for 65 turns (20 % of the map known)."""
    if not frontier:
        return None
    goals = tuple(taken)
    free = [p for p in frontier if all(belief.distance(p, g) > SEARCH_SPREAD for g in goals)] or list(frontier)
    return max(free, key=lambda p: (search_score(belief, start, p, speed, search), -belief.distance(start, p),
                                    -p.x, -p.y))


def search_targets(belief: Belief, start: Position, frontier: Sequence[Position], speed: int, search: RivalSearch,
                   taken: Iterable[Position] = (), n: int = 1) -> list[Position]:
    """Up to `n` goals for a ship searching for an unseen people, the best first: `search_target`'s, then each next
    best SEARCH_SPREAD away from the goals before it and from the other ships' (`taken`). The allocator gives one
    explorer a goal near another's (operations.allocate), so one goal a ship left every ship in a port but the first
    holding: h347a (b913 t330-370) had ~16 Transports and 3-8 of them searching, and "more wanted" bought 13 more."""
    if not frontier:
        return []
    ranked = sorted(frontier, key=lambda p: (-search_score(belief, start, p, speed, search), belief.distance(start, p),
                                             p.x, p.y))
    goals = list(taken)
    out: list[Position] = []
    for p in ranked:
        if len(out) >= n:
            break
        if all(belief.distance(p, g) > SEARCH_SPREAD for g in goals):
            out.append(p)
            goals.append(p)
    return out or ranked[:1]          # (every tile within another's spread: the best all the same, as search_target)


def senate_forgoes(shares: Mapping[Position, float], running: Sequence[Position], turns: float) -> float:
    """H67: what a senate's government forecloses a turn under bloodlust - the victory shares of the cities the
    running campaigns go for (`running`), at least one rival city's (the campaign a senate forbids beginning), over
    the `turns` a campaign is counted to take; at war or at peace. b798's Democracy (6 campaigns, "war 47" a turn)
    took 0 cities after t456 where 14 of 15 fell under its communism; b801 kept its democracy 354 turns, 3 captures."""
    if not shares or turns <= 0:
        return 0.0
    aimed = sum(shares.get(at, 0.0) for at in running)
    return max(aimed, max(shares.values())) / turns


@dataclass(frozen=True)
class WarDelivery:
    """H209: the record the senate's war price is read against - the turns a campaign of ours was under way and the
    turns we took a city (a capture, or a revolt our agent bought), each kept DELIVERY_REACH turns. Part of the bot's
    memory, so a bot restarted mid-match reads the share where it left it; a run begun on a save has no memory and
    begins the record empty (L137's replays read the share from 1 at their first turn)."""
    campaign_turns: tuple[int, ...] = ()
    taken_turns: tuple[int, ...] = ()

    def under_way(self, turn: int) -> "WarDelivery":
        """The record with `turn` counted as a turn a campaign of ours was under way (once a turn)."""
        if turn in self.campaign_turns:
            return self
        return replace(self, campaign_turns=tuple(t for t in self.campaign_turns if turn - t < DELIVERY_REACH)
                       + (turn,))

    def took(self, turn: int) -> "WarDelivery":
        """The record with a city taken on `turn` (each city once: two in a turn count two)."""
        return replace(self, taken_turns=tuple(t for t in self.taken_turns if turn - t < DELIVERY_REACH) + (turn,))

    def share(self, turn: int, turns: float) -> float:
        """The share of the price earned on `turn` (senate_delivery)."""
        return senate_delivery(self.campaign_turns, self.taken_turns, turn, turns)


def senate_delivery(campaign_turns: Sequence[int], taken_turns: Sequence[int], turn: int, turns: float) -> float:
    """H209: the share of the senate's war price the war has earned by what it delivers - the cities we took over our
    last DELIVERY_TURNS turns with a campaign under way (within DELIVERY_REACH turns of `turn`) against the one city
    each `turns` a campaign is counted to take (CAMPAIGN_TURNS), both with DELIVERY_PRIOR added. The window is always
    the whole DELIVERY_TURNS: the campaign turns not yet read in it (a war just begun) count as delivered, so the
    share falls from 1 as campaign turns pass without a capture, and each city taken in the window adds one over the
    window's expectation (1 / (DELIVERY_TURNS / turns + DELIVERY_PRIOR)) - a share, never a reset to the whole (rev 1
    read a short window against itself: one small city after nine campaign turns made it 1, L137). At most 1 (the
    whole price, as off the arm); 1 where no campaign has been under way of late (nothing read). Only what the player
    sees: our captures and our own campaigns. The pass-252 reading: 41 seats kept a government without a senate at
    t300 for a war term of a median 401 a turn - on 28 the conquest's mandate charging all the realm makes - and took
    0.22 cities each in the next fifty turns; their campaigns struck within thirty turns 3 times in 27."""
    if turns <= 0:
        return 1.0
    recent = sorted(t for t in set(campaign_turns) if 0 <= turn - t < DELIVERY_REACH)[-DELIVERY_TURNS:]
    if not recent:
        return 1.0
    taken = sum(1 for t in taken_turns if recent[0] <= t <= turn)
    window = DELIVERY_TURNS / turns
    unread = (DELIVERY_TURNS - len(recent)) / turns
    return min(1.0, (taken + unread + DELIVERY_PRIOR) / (window + DELIVERY_PRIOR))


def victory_weight(each: float, realm_at_stake: float, cities: int) -> float:
    """H67 (e): what a unit of the realm's value is worth on the victory's scale under bloodlust - 1, and each of our
    cities besides carrying a rival city's victory share (`each`) over its part of the realm's value at stake (a city
    lost is a city the victory must take back). (a) priced a rival city at its share - ~10x its worth - while what a
    war, a senate given up or a begin wasted costs the realm stayed on the realm's scale: h247a's sneaks at worth
    4661-6287 cleared wars of 600-680 by thousands, its march drew the Persians' alliance and six cities fell
    (t307-319), and leaving the Republic for the senate term cost 16 advances against its off arm."""
    if each <= 0.0 or realm_at_stake <= 0.0 or cities <= 0:
        return 1.0
    return 1.0 + each * cities / realm_at_stake


def drop_waste(force: int, price: float) -> float:
    """What a campaign begun and dropped before it fights throws away: DROP_TOLL of its force's shields - the builds
    it turns, the walks made in vain (begin_again_toll's charge for one drop). A begin is worth making only above it:
    b827 s2 began New York beside the others at worth 17 and dropped it the turn after with 0 attackers."""
    return DROP_TOLL * max(0, force) * max(0.0, price)


def pause_postpones(shares: Mapping[Position, float], theirs: Iterable[Position]) -> float:
    """H67: what a pause with a people costs under bloodlust - the victory its cities stand for (`theirs`' shares),
    put off by the pause (PAUSE_POSTPONES); a cost of signing beside what fighting on wins (negotiation.worth_signing's
    `fight_on`), so peace is no longer signed on the tie of nothing reckoned (b801: six peoples signed at "fighting on
    wins 0")."""
    return sum(shares.get(at, 0.0) for at in theirs) * PAUSE_POSTPONES


@dataclass(frozen=True)
class Arms:
    """What a campaign's odds and cost are reckoned from: the attack of our best attacker, and each people's best
    defender seen (their defence taken as our attack where none was seen - even odds); and `senate`, what a war
    against a treaty partner costs the realm's government besides - under a senate, the revolution it needs and
    the turns under a government worth less (bot.senate_price)."""
    attack: float
    defence: Mapping[int, float]
    senate: float = 0.0
    attacker: UnitStats | None = None              # our best attacker, fought out against ...
    garrisons: Mapping[Position, Garrison] = field(default_factory=dict)   # ... what we expect in their cities
    fielded: Mapping[Position, tuple[strike.Attacker, ...]] = field(default_factory=dict)
                                                   # each campaign's attackers as they are, by its target: what a
                                                   # force in the field is reckoned by (reconsider), not copies of our
                                                   # best - nor another campaign's force (b644 t250: Boston's "fielded"
                                                   # odds counted the attackers sent to Agrippina)
    entry: Mapping[int, float] = field(default_factory=dict)
                                                   # under bloodlust at total peace, the conquest's entry waived for
                                                   # each people a war on can be won (conquest_entry): what no
                                                   # target of theirs pays of its treaty and war
    knee: bool = False                             # H151: where not even FORCE_CAP more reach FORCE_ODDS,
                                                   # force_wanted is the force in the field, not the whole pool
    bare: Mapping[Position, float] = field(default_factory=dict)
                                                   # H148: by a campaign's target, the chance its walls are gone when
                                                   # the force strikes - the spies walking with the force, each going
                                                   # in for them on the day (bot.wall_agents): the force's odds and
                                                   # the attackers it wants read with them
    lift: "Lift | None" = None                     # H155: what our transports carry over a crossing (bot.lift); None:
                                                   # an overseas force is one transport's hold, a defender with it


@dataclass(frozen=True)
class Lift:
    """H155: what our transports can carry across the sea for a campaign - every transport of ours, and one more a
    port can build, each its hold less a defender, a trip; and over up to LIFT_TRIPS trips, each a round trip of the
    slowest of them later (lift_turns). The gaps' known world (pass 85): with one Caravel's hold (2 attackers) every
    overseas city of size 4 up read odds 0.00 while 2-4 Caravels stood on the sea search."""
    per_trip: int                                  # attackers the transports carry in one trip, a defender each
    ship_moves: int                                # the moves a turn of the slowest of them
    transports: int = 0                            # transports of ours counted (the one to build not among them)
    to_build: int = 0                              # ... and the one more a port builds (0 or 1)
    trips: int = LIFT_TRIPS                        # the most trips planned


def lift_cap(fleet: int, arms: "Arms | None") -> int:
    """The most attackers a force across the sea is planned with: one transport's hold less its defender (`fleet`, the
    largest hold we have or can build), or under H155 what the transports bring over their trips (Arms.lift)."""
    one = fleet - 1
    lift = arms.lift if arms is not None else None
    if lift is None or lift.per_trip <= one:
        return one
    return lift.per_trip * max(1, lift.trips)


def lift_turns(arms: "Arms | None", fleet: int, carried: int, distance: int) -> int:
    """H155: the turns the trips beyond the first add before `carried` attackers stand across a crossing of `distance`
    tiles - a round trip of the transports' moves each (0 for one trip, or without Arms.lift)."""
    lift = arms.lift if arms is not None else None
    if lift is None or lift.per_trip <= fleet - 1:
        return 0
    trips = -(-carried // max(1, lift.per_trip))
    return max(0, trips - 1) * 2 * -(-distance // max(1, lift.ship_moves))


def odds(arms: "Arms | None", city: KnownCity, carried: int, wanted: int, ahead: int = 0,
         of: Position | None = None) -> float:
    """How likely a campaign is to take the city: the chance that the attackers it can bring (an overseas force is
    what the transports carry) win at least as many assaults as the city has defenders. An assault's odds come from how
    far our best attacker outclasses their best defender seen (steepened, ODDS_STEEPNESS - even where they are equal);
    the defenders are half the force the city wants (force_for sizes it for even odds). London (b203) was planned with
    three attackers - one Caravel's load - against a city that wanted ten, and the force waited forty turns for nothing.
    `ahead`: turns before the force is there - the garrison it meets has grown meanwhile (garrison.grown). `of`: the
    campaign whose force it is (its target) - the attackers carried are counted as force_wanted counts them
    (force_pool: its own in the field first, copies of our best for the rest)."""
    if arms is None or arms.attack <= 0:
        return 1.0
    g = arms.garrisons.get(city.position)
    if g is not None and arms.attacker is not None:
        # the assault fought out (strike.py): the city's defenders one by one, the damage carried from fight to fight
        pool = force_pool(arms, of)
        bare = arms.bare.get(city.position, 0.0)
        if pool:
            return _with_agents(grown(g, ahead), pool[:carried], bare) if carried > 0 else 0.0
        if bare <= 0.0 or carried <= 0:
            return _simulated(grown(g, ahead), arms.attacker, carried)
        return _with_agents(grown(g, ahead), (strike.Attacker(0, arms.attacker),) * carried, bare)
    seen = arms.defence.get(city.owner, 0.0)
    r = (arms.attack / (seen if seen > 0 else arms.attack)) ** ODDS_STEEPNESS
    p = float(r / (1.0 + r))
    defenders = max(1, (wanted + 1) // 2)
    return sum(math.comb(carried, k) * p ** k * (1.0 - p) ** (carried - k) for k in range(defenders, carried + 1))


@lru_cache(maxsize=4096)
def _simulated(g: Garrison, attacker: UnitStats, carried: int) -> float:
    if carried <= 0:
        return 0.0
    return strike.simulate(g, [strike.Attacker(0, attacker)] * carried, runs=PLAN_RUNS).taken


def force_pool(arms: "Arms | None", of: Position | None) -> tuple[strike.Attacker, ...]:
    """The attackers a campaign's force is counted in (`of`: its target): its own in the field as they are (Arms.fielded),
    the strongest first, then FORCE_CAP copies of our best for those still to come - empty where it has none in the
    field (then copies of our best alone). Counted in our best alone, the force wanted was heads of a kind it did not
    have: b1223 s1 Tours #8 wanted 14-21 (Cannon, our best) while its force was 57 Horsemen and 2 Cannon against 5.8
    Musketeers fought behind walls - the timing's minimal mix 58-59 of 62 - so the force tagged stood at its want,
    the refill asked nothing and H58's floor read the strike the want makes worth nothing (pass 679)."""
    own = arms.fielded.get(of, ()) if arms is not None and of is not None else ()
    if not own or arms is None or arms.attacker is None:
        return ()
    best = strike.Attacker(0, arms.attacker)
    return tuple(sorted(own, key=lambda a: (-a.stats.attack, not a.veteran, a.damage, a.uid))) + (best,) * FORCE_CAP


def force_wanted(belief: Belief, city: KnownCity, arms: "Arms | None" = None, resistance: float = 0.0,
                 ahead: int = 0, of: Position | None = None) -> int:
    """Attackers wanted against `city`: the fewest of our best that take it at FORCE_ODDS, where the garrison is
    estimated (garrison.py) as it will stand `ahead` turns on - else by its size and walls (`force_for`), and what
    the fighting taught (`resistance`). `of`: the campaign whose force it is (its target) - counted over its own
    attackers in the field first, as they are, and our best for the rest (force_pool), the one model of the force
    its timing and odds read."""
    g = arms.garrisons.get(city.position) if arms is not None else None
    if arms is None or g is None or arms.attacker is None:
        return force_for(city, resistance, walls_expected(belief, city))
    g = grown(g, ahead)
    pool = force_pool(arms, of)
    bare = arms.bare.get(city.position, 0.0)
    if pool:
        # the fewest of the pool, by halves: the odds rise with every attacker added (a weaker one adds a try)
        lo, hi = 1, len(pool)
        if _with_agents(g, pool, bare) < FORCE_ODDS:
            # H151: not even FORCE_CAP more reach the odds - a city that wants more is not taken by size, and the
            # whole pool as the want rose by one with each attacker that came (b014's Philadelphia 70, Washington 71,
            # Boston 75: the yards built on for targets no count took); on the arm the want is what stands in the
            # field, so nothing more is asked for it and its odds say what that force makes
            return max(1, len(pool) - FORCE_CAP) if arms.knee else hi
        while lo < hi:
            mid = (lo + hi) // 2
            if _with_agents(g, pool[:mid], bare) >= FORCE_ODDS:
                hi = mid
            else:
                lo = mid + 1
        return lo
    for n in range(1, FORCE_CAP + 1):
        if (_simulated(g, arms.attacker, n) if bare <= 0.0
                else _with_agents(g, (strike.Attacker(0, arms.attacker),) * n, bare)) >= FORCE_ODDS:
            return n
    return FORCE_CAP


def past_knee(city: KnownCity, arms: "Arms | None", of: Position | None) -> int | None:
    """H151's case for a campaign's force (`of`: its target): where not even FORCE_CAP more of our best than its own in
    the field reach FORCE_ODDS against `city`, the attackers it has in the field - what the knee holds the want at
    (force_wanted with Arms.knee); None where the pool reaches the odds or nothing is reckoned. Read on both arms, so
    the log shows where the knee binds and where it would."""
    g = arms.garrisons.get(city.position) if arms is not None else None
    if arms is None or g is None or arms.attacker is None:
        return None
    pool = force_pool(arms, of)
    if not pool or _with_agents(g, pool, arms.bare.get(city.position, 0.0)) >= FORCE_ODDS:
        return None
    return len(pool) - FORCE_CAP


def with_crossing_spare(force: int) -> int:
    """The attackers an overseas campaign asks for: the strike's fewest (force_wanted) and CROSSING_SPARE of them more,
    at least one - what a sinking or a unit lost on the way takes, so the strike still has its fewest."""
    return force + max(1, math.ceil(force * CROSSING_SPARE))


def stranded_for_lift(units: "Iterable[tuple[int, int | None, bool]]", staging_continent: int | None,
                      target_continent: int | None, home: "frozenset[int]") -> list[int]:
    """H118 (finishing): the attackers of ours an overseas campaign's war ferry can lift from their own port - each
    (unit id, its continent, free: no task, holding or retiring) on a continent of ours that is neither the staging
    port's (those walk there and board with the force, `bot.transport_missions`) nor the target's (those are landed).
    The allocator offers such a unit nothing for the campaign ("staging" withheld: it cannot walk to the port), so no
    ferry ever carried it - b1072 t509-520 broke up the Howitzers built for Washington, the Americans' last-but-one
    city worth 50323, the turn each came out; pass 650: 94 such withholdings in b1197's allocations."""
    return [uid for uid, continent, free in units
            if free and continent is not None and continent in home
            and continent != staging_continent and continent != target_continent]


def lift_port(staging: Position, staging_continent: int | None,
              passenger_continents: "Iterable[int | None]") -> Position | None:
    """The port a war ferry's passengers wait in: the campaign's staging port where they stand on its continent; else
    none fixed - `ferry.plan_to` takes the port of theirs nearest the drop-off (H118's lift from their own port)."""
    return staging if staging_continent is not None and staging_continent in set(passenger_continents) else None


def turns_to(arms: "Arms | None", distance: int) -> int:
    """Turns our best attacker takes to cover `distance` tiles: how far ahead the garrison it meets is reckoned."""
    moves = arms.attacker.moves if arms is not None and arms.attacker is not None else 1
    return -(-distance // max(1, moves))


def cost(arms: "Arms | None", carried: int, moves: int, chance: float) -> float:
    """What a campaign costs besides the city's worth: the attackers expected to fall (the assaults that fail), and
    the turns the force spends getting there instead of guarding or building (FORCE_TURN)."""
    if arms is None or arms.attack <= 0:
        return 0.0
    return carried * (ATTACKER_PRICE * (1.0 - chance) + FORCE_TURN * moves)


def fielded_odds(arms: "Arms | None", city: KnownCity, ahead: int = 0, of: Position | None = None) -> float | None:
    """The chance the force in the field takes `city` as it stands - its own attackers, not copies of our best -
    against the garrison expected `ahead` turns on; `of`: the campaign whose force it is (its target; `city` by
    default - another city it could turn on is reckoned with the same force). None where either is unknown (then
    `odds` reckons it)."""
    force = arms.fielded.get(of if of is not None else city.position, ()) if arms is not None else ()
    if arms is None or not force:
        return None
    g = arms.garrisons.get(city.position)
    if g is None:
        return None
    return _with_agents(grown(g, ahead), force, arms.bare.get(city.position, 0.0))


@lru_cache(maxsize=1024)
def _fielded(g: Garrison, force: tuple[strike.Attacker, ...]) -> float:
    return strike.simulate(g, strike.order(g, list(force)), runs=PLAN_RUNS).taken


def _with_agents(g: Garrison, force: tuple[strike.Attacker, ...], bare: float) -> float:
    """`_fielded` where the city's walls are gone with chance `bare` before the assault (H148: the spies with the
    force, Arms.bare) - the walls expected (g.walls) count only in the rest."""
    p = _fielded(g, force)
    if bare <= 0.0 or g.walls <= 0.0:
        return p
    return (1.0 - bare) * p + bare * _fielded(replace(g, walls=0.0), force)


def sabotage_chance(chances: "Iterable[float]") -> float:
    """H148: the chance the walls are gone after spies go in one after another for them, each with its own chance
    of getting them (bot.SABOTAGE_SUCCESS, by veterancy; one caught leaves the next to try): 1 - the product of the
    misses."""
    miss = 1.0
    for q in chances:
        miss *= 1.0 - q
    return 1.0 - miss


@lru_cache(maxsize=1024)
def fielded_force(g: Garrison, force: tuple[strike.Attacker, ...]) -> strike.Outcome:
    """What a force of these attackers, struck in the best order, brings against a city of garrison `g` - the chance
    it is taken, and the shields of ours lost trying (the last resort's force as it would stand: berserk.assess)."""
    if not force:
        return strike.Outcome(0.0, 0.0, 0.0, g.expected)
    return strike.simulate(g, strike.order(g, list(force)), runs=PLAN_RUNS)


def candidates(belief: Belief, toll: "Mapping[Position, float] | None" = None,
               barred: "Mapping[Position, int] | None" = None,
               favour: "Mapping[int, float] | None" = None,
               breach: "Mapping[int, float] | None" = None,
               prizes: "Mapping[Position, float] | None" = None,
               fleet: int = 0, arms: "Arms | None" = None,
               war: "Mapping[int, float] | None" = None,
               accounts: "list[tuple[KnownCity, dict[str, float]]] | None" = None,
               war_at: "Callable[[KnownCity], float] | None" = None) -> list[tuple[KnownCity, Position, float]]:
    """Foreign cities on our continents (those a city of ours stands on: Belief.city_lands) within reach, with the
    staging city and a value discounted by distance.

    `toll` is what earlier campaigns against each city have already cost us and is subtracted from what taking it is
    worth. A city that has just eaten fifty turns is not forbidden - it is expensive, and something nearer or weaker
    wins instead. A toll that fades brings a target that beat us once back into view when we are
    stronger or have nothing better to do.

    `barred` holds the turn until which a city is not a target at all: a campaign abandoned after fifteen turns was
    planned again against the same city in the same turn - at war its worth outweighs any toll - and giving up
    taught nothing.

    `favour` multiplies what a people's cities are worth: a player that betrayed us is the one to answer (image.py) -
    a betrayal answered every time is a betrayal seldom tried.

    `breach` is the share of a city's worth that is left where a treaty stands in the way (a people at peace or in a
    cease-fire with us): a war of our own choosing, less TREATY_BREAK - none for a people missing from it. Without
    it, the Strategist went to war only when war came to it, and sat on 20000 gold at peace (b185).

    `prizes` is what a city holds besides itself: its wonders (bot.prizes). `fleet` is how many units our transports
    carry at once (or could, where one can be built): with one, the cities across the sea are targets too, staged at
    our port nearest them and worth SEA_WORTH of one at home - a war on another continent.

    `arms` makes the worth an expected one: times the odds of taking the city with the force the campaign can bring
    (`odds`), less what the attempt costs (`cost`). However much a city is worth, a campaign that will not take it
    is worth nothing.

    `war` is what beginning a war with each people we are not at war with costs (war.py: the realm's value its war
    puts at risk, with its allies and whoever else may join, by its might): a campaign against a people at peace is
    a war against all of it and its friends, not one city - b268 broke its peace with the Vikings for Trondheim,
    worth 279, and the Americans and three more peoples came into the war.

    `war_at`, where given, is each target's own charge of its war in place of `war`'s by its people: the share the
    go-ahead on it would charge (bot.war_bill_at) - one model of a war's cost for the campaign under way and the next.

    `accounts` (a diagnostic) gets each city's terms, those worth nothing too: what holds a realm back from every
    campaign (H67 (e): h253a began none in 90 turns of bloodlust)."""
    out = []
    for k in belief.world.known_cities:
        if (barred or {}).get(k.position, -1) >= belief.turn:
            continue
        continent = belief.continent(k.position)
        if continent is None or belief.hostility(k.owner) == 0.0:
            continue
        overseas = continent not in belief.city_lands      # (a landed force is no staging: Belief.city_lands)
        if overseas and fleet < MIN_LANDING:
            continue                       # a trireme lands one attacker and its escort: no war across the sea
        bound = belief.senate_holds(k.owner)
        share = (breach or {}).get(k.owner, 0.0) if bound else 1.0
        if share <= 0.0:
            continue                       # a treaty stands in the way, and breaking it does not pay
        own = [c.position for c in belief.world.cities
               if (belief.is_coastal(c.position) if overseas else belief.continent(c.position) == continent)]
        if not own:
            continue
        staging = min(own, key=lambda p: (belief.distance(p, k.position), p))
        d = belief.distance(staging, k.position)
        if d > (OVERSEAS_DISTANCE if overseas else MAX_DISTANCE):
            continue
        ahead = turns_to(arms, d)
        wanted = force_wanted(belief, k, arms, ahead=ahead)
        carried = max(1, min(wanted, lift_cap(fleet, arms))) if overseas else wanted
        later = lift_turns(arms, fleet, carried, d) if overseas else 0      # H155: the trips beyond the first
        chance = odds(arms, k, carried, wanted, ahead + later)
        value, prize = target_value(belief, k), (prizes or {}).get(k.position, 0.0)
        # (H101: across the sea, less what the ships of ours sunk near the crossing lately say it keeps)
        gain = (value + prize) * share * (favour or {}).get(k.owner, 1.0) \
            * (SEA_WORTH * 0.97 ** (d + later) * belief.sunk_keep(staging, k.position) if overseas else 0.93 ** d) \
            * chance
        paid = cost(arms, carried, d + later, chance)
        tolled = (toll or {}).get(k.position, 0.0)
        treaty = TREATY_BREAK + (arms.senate if arms is not None else 0.0) if bound else 0.0
        warred = war_cost(belief, k.owner, war) if war_at is None or belief.at_war_with(k.owner) else war_at(k)
        # (under bloodlust at total peace the conquest's entry is waived for a city that can be taken: conquest_entry)
        waived = min(entry_waived(arms, k.owner), treaty + warred) if chance >= WINNABLE_ODDS else 0.0
        worth = gain - paid - tolled - treaty - warred + waived
        if accounts is not None:
            accounts.append((k, {"worth": worth, "value": value, "prize": prize, "odds": chance, "wanted": float(wanted),
                                 "distance": float(d), "gain": gain, "cost": paid, "toll": tolled, "treaty": treaty,
                                 "war": warred, "waived": waived}))
        if worth > 0:
            out.append((k, staging, worth))
    return sorted(out, key=lambda t: (-t[2], t[0].position))


def war_cost(belief: Belief, owner: int, war: "Mapping[int, float] | None") -> float:
    """What taking a city of `owner`'s begins: nothing where the war is on, else its war's cost (`candidates`)."""
    return 0.0 if belief.at_war_with(owner) else (war or {}).get(owner, 0.0)


def entry_waived(arms: "Arms | None", owner: int) -> float:
    """What of the war on `owner` the conquest pays, not the target (Arms.entry, conquest_entry); 0 elsewhere."""
    return arms.entry.get(owner, 0.0) if arms is not None else 0.0


def war_charged(belief: Belief, owner: int, war: "Mapping[int, float] | None", arms: "Arms | None") -> float:
    """The war a campaign on `owner` is charged (war_cost), less what of it the conquest pays (entry_waived)."""
    return max(0.0, war_cost(belief, owner, war) - entry_waived(arms, owner))


@dataclass(frozen=True)
class BreakTerms:
    """One reckoning of a war begun by breaking a treaty (bot.break_terms): what the go-ahead to break it weighs
    (bot.attack_worth), and what the begin vet holds a campaign on a people we are not at war with to (reconsider's
    `go_ahead`), so that no campaign is begun whose go-ahead could never pass - b1215 s2 began Malaga at "kept at 1310
    - war 1290" while its go-ahead read -77 to -616 every turn (held 890 of 1750: the front hold the begin left out)."""
    worth: float                     # the campaign's worth before its war
    held: float                      # ... as the might of all the war's fronts holds it (front_hold, a contested war)
    war: float                       # the war charged: at least the whole war by every front's might where contested
    new_front: float                 # what the power joining as a new front costs the campaigns on the others
    word: float                      # our word on a pause signed with the power (word_given)
    senate: float                    # the revolution a senate needs before a war on a treaty partner (Arms.senate)

    @property
    def charged(self) -> float:
        """Everything the break is charged beside the campaign's held worth."""
        return self.war + self.new_front + self.word + self.senate

    @property
    def net(self) -> float:
        """The go-ahead's reading: the held worth less every charge - the break goes only above nothing."""
        return self.held - self.charged

    def __str__(self) -> str:
        return (f"the campaign {self.worth:.0f}, held {self.held:.0f} - war {self.war:.0f} - new front "
                f"{self.new_front:.0f} - word {self.word:.0f} - senate {self.senate:.0f}")


class ConquestWar(Enum):
    """The bloodlust realm's decision on its next war (bot.conquest_war_said): the conquest is the only win."""
    BEGUN = "begun"                  # a campaign begun at total peace on the target whose war is the cheapest to enter
    KEPT = "kept"                    # ... kept, its war not yet on (a revolution, the force gathering)
    BUSY = "busy"                    # a war under way: a second one waits for it to end or pause
    NONE_WINNABLE = "none winnable"  # at total peace, and no rival city within reach can be taken
    NOT_FIELDED = "not fielded"      # a winnable target, but no campaign on it passes the vet: the force the realm
                                     # would really give it, what a drop throws away


class Refusal(Enum):
    """Where the begin vet (bot.conduct_s2) stopped a campaign planned at the slot - read with NOT_FIELDED (L4: b938
    304 of 523 bloodlust turns, b941 s2 314 of 471 and b955 s1 176 "not fielded", the step that refused unlogged)."""
    NO_BUILD_LIST = "no build list"  # the yards' offers not read yet: nothing is vetted
    NO_PLAN = "no plan"              # campaign.plan found no city worth a campaign (or every one was tried)
    VALUED = "valued"                # its own measure (reconsider) gave it up or turned it on another city
    NOT_GIVEN = "not given"          # worth nothing with every attacker of ours, its war charged (bot._given)
    PROSPECT = "prospect"            # given up on the force the allocator, the treasury and the yards would give it
    BEGIN_WASTE = "begin waste"      # H67 (e): a sneak worth no more than a drop throws away


@dataclass(frozen=True)
class Refused:
    """One campaign the begin vet stopped this turn, and why."""
    city: str
    refusal: Refusal
    why: str = ""                    # the vet's account, where it gave one

    def __str__(self) -> str:
        return (f"{self.city}: " if self.city else "") + self.refusal.value + (f" ({self.why})" if self.why else "")


@dataclass(frozen=True)
class Entry:
    """The conquest's way into its next war under bloodlust (conquest_entry): the winnable target whose war - its
    treaty broken, the senate's revolution, the peoples it brings in - is the cheapest to begin."""
    target: KnownCity
    cost: float                      # its treaty and war, as `candidates` charges them
    odds: float
    worth: float                     # what the target is worth before its entry (gain less the attempt and the toll)


def conquest_entry(accounts: "Iterable[tuple[KnownCity, Mapping[str, float]]]",
                   winnable: "Iterable[int]") -> Entry | None:
    """Under bloodlust the conquest is the only win: every rival must be fought, so a war's beginning - the treaty
    broken, a senate's revolution, the war the realm's value is risked in - is owed by the victory whichever target is
    first, not by the one city it opens. Against the alternative a target is set by (peace), b885, b903 and b904 priced
    that whole entry against one city's victory share and sat at total peace for hundreds of turns with every advance
    known. The entry: of the targets `candidates` reckons (`accounts`) that the force the campaign can bring takes
    (WINNABLE_ODDS) and that are worth something before their war (gain less the attempt and the toll), of a people
    a war on can be won (`winnable`), the one whose treaty and war cost least - ties to the more worth. None where no
    target is winnable. What it costs is waived for every winnable target (Arms.entry): the targets still pay what
    their war costs beyond the cheapest, which orders which war comes first."""
    peoples = set(winnable)
    best: Entry | None = None
    for k, t in accounts:
        before = t["gain"] - t["cost"] - t["toll"]
        if k.owner not in peoples or t["odds"] < WINNABLE_ODDS or before <= 0.0:
            continue
        e = Entry(k, t["treaty"] + t["war"], t["odds"], before)
        if best is None or (e.cost, -e.worth, k.position) < (best.cost, -best.worth, best.target.position):
            best = e
    return best


@dataclass(frozen=True)
class NextWar:
    """The war the attackers kept between the campaigns are kept for (next_war, H153)."""
    target: KnownCity
    wanted: int                      # attackers its campaign would want (candidates' "wanted")
    at_war: bool                     # a people we are at war with already; else the cheapest new war (conquest_entry)


def next_war(accounts: "Iterable[tuple[KnownCity, Mapping[str, float]]]", at_war: "Container[int]",
             running: "Container[Position]", winnable: "Iterable[int]", busy: bool) -> NextWar | None:
    """H153: the next war the realm's attackers are kept for, by the war step's own order (the user, 2026-12-06: the
    wars we are in first, then the cheapest and least risky new war; no free treaty break): of the targets
    `candidates` reckons worth beginning (`accounts`, worth above nothing) that no campaign of ours goes for
    (`running`), the best of a people we are at war with; where there is none and no war of ours is under way
    (`busy`), the new war conquest_entry would enter (a winnable people, the force takes the city, the cheapest
    treaty and war). None where neither: no war could reasonably be begun, and the attackers beyond the wars under
    way are surplus."""
    open_ = [(k, t) for k, t in accounts if t["worth"] > 0.0 and k.position not in running]
    ours = [(k, t) for k, t in open_ if k.owner in at_war]
    if ours:
        k, t = max(ours, key=lambda a: (a[1]["worth"], a[0].position))
        return NextWar(k, int(t["wanted"]), True)
    if busy:
        return None
    entry = conquest_entry(open_, winnable)
    if entry is None:
        return None
    wanted = next(t["wanted"] for k, t in open_ if k is entry.target)
    return NextWar(entry.target, int(wanted), False)


class WinnableBy(Enum):
    """Which of war_winnable's two tests found a war winnable - said on the BLOODLUST WAR line (bot.say_conquest_war)
    so the arms test's reach can be read: b1022 t395 counted the 3.6x-stronger Zulus winnable by it alone."""
    CITIES = "cities"  # our cities at least theirs, times their lead in advances
    ARMS = "arms"      # outnumbered, but our best attacker at least their best defender seen


def winnable_by(ours: int, theirs: int, race: float, attack: float, defence: float) -> WinnableBy | None:
    """Whether a war of ours on a people can be won (conquest_entry), and by which test: our cities at least theirs,
    times how far they are ahead of us in advances (`race`, 1 where no embassy shows it) - or our best attacker at
    least their best defender seen. A people that outnumbers and outguns us is not a war the conquest begins with."""
    if theirs <= 0:
        return None
    if ours >= theirs * max(1.0, race):
        return WinnableBy.CITIES
    if defence > 0.0 and attack >= defence:
        return WinnableBy.ARMS
    return None


def war_winnable(ours: int, theirs: int, race: float, attack: float, defence: float) -> bool:
    """Whether a war of ours on a people can be won (winnable_by finds a test that holds)."""
    return winnable_by(ours, theirs, race, attack, defence) is not None


def war_share(whole: float, word: float, others: float) -> float:
    """What one campaign pays of a war it would begin (H25): one war however many campaigns go against the people, so
    each its share (`others`: the other campaigns on that people), and only the chance that the treaty would have held
    (`word`): a war the other side breaks into anyway is not ours to begin. b541 t357: five campaigns on the Mongols
    paid 2908 each against a word of 0.56, all were dropped, and the Mongols broke the cease-fire seven turns later."""
    return whole * max(0.0, min(1.0, word)) / (1 + max(0, others))



def victory_sharers(urgency: float, cities: int) -> float:
    """How many campaigns besides one share a war's cost under bloodlust's clock (H34, `war_share`'s `others`): the
    victory needs every city of every rival, so the war begun for one of a people's cities is the war for all of
    them - paid once, by the clock's urgency. b576's Romans (H34 on, A.D. 1990s, 93 cities) dropped New Dublin at
    -15312: worth 686 a city against a war of 15969 paid by that city alone, and kept their peace to the end."""
    return max(0.0, min(1.0, urgency)) * max(0, cities - 1)


def conquest_sharers(joins: Mapping[int, float], cities: Mapping[int, int], hold: float = 1.0) -> float:
    """H67 (e): how many campaigns besides one share a war's cost under bloodlust on H67's arm - the known cities of
    every people the war brings in (`joins`: war.joining, the target certainly, its allies and the hostile at their
    chance), each one the victory needs and the war opens. With the war's losses on the victory's scale (victory_weight)
    a campaign then begins where its odds over those cities - the captures the war is expected to bring - beat the
    cities of ours it is expected to cost: h252a's first weight (18.66) made a war of ~620 cost ~11600 against one
    city's 4661-6287, paid by that city alone at the clock's floor (CONQUEST_FLOOR) - no war could be begun.
    H212: only the cities the war is expected to take share it - those cities by `hold`, the chance what the war takes
    is held against the might of every power in it (war.front_hold): d5l1 t555 shared the break of the
    Carthaginians' fresh peace (Future Technology, nuclear strikes, our Neapolis taken) over ~55 cities of four peoples
    at odds ~1, charged it 0 after the entry waived, and lost 4 cities in two turns while taking none."""
    opened = sum(max(0.0, min(1.0, p)) * max(0, cities.get(civ, 0)) for civ, p in joins.items())
    return max(0.0, max(0.0, min(1.0, hold)) * opened - 1.0)

@dataclass(frozen=True)
class Drop:
    """A campaign given up, remembered against beginning it again (H25): S2 kept nothing, and b541 began Salzburg nine
    times, 30 of 53 drops at age 2 or under."""
    turn: int
    times: int                         # drops of this city still in memory, this one counted
    stake: float                       # what the force it wanted costs, in shields: what a begin puts in motion
    attackers: int                     # our attackers at the drop
    bound: bool                        # whether a treaty bound us to its owner at the drop
    tagged: int = 0                    # the attackers of its force at the drop
    force: int = 0                     # the force it wanted
    failed: bool = True                # a remembered drop of it was a real failure (failed_drop), not a turn or a pause
    stalled_since: int = -1            # the stall clock the drop ended (stall_since of the campaign dropped), -1 unknown
                                       # (read by nothing since H162's removal; kept for the memories that hold it)


def drop_noted(old: "Drop | None", turn: int, stake: float, attackers: int, bound: bool, tagged: int = 0,
               force: int = 0, failed: bool = True, stalled_since: int = -1) -> Drop:
    """The memory of a campaign dropped now, over what was still remembered of the city: `failed` stays while any
    drop of it still remembered was a real failure (failed_drop); the stall clock is the oldest remembered (H162)."""
    clocks = [t for t in (stalled_since, old.stalled_since if old is not None else -1) if t >= 0]
    return Drop(turn, (old.times if old is not None else 0) + 1, stake, attackers, bound, tagged, force,
                failed or (old is not None and old.failed), min(clocks, default=-1))


def failed_drop(c: Campaign, tagged: int) -> bool:
    """Whether a campaign given up by its own reckoning is proof that fighting on for its city wins nothing: an
    assault beaten back (the fighting taught us resistance), a force that took the field (past GATHER), or a stall
    with the force it wanted at hand (`tagged`, its attackers then). A campaign that never had its force - dropped at
    odds 0 with nothing fielded - proves only that the force was not there, and a turn onto another city or a drop a
    pause forced proves nothing of the city (the caller notes those as not failed): before, any drop remembered read
    "fighting on wins 0" for its people for ~70 turns (bot.fight_on_shown) and the next pause was signed at any word."""
    return c.resistance > 0.0 or c.stage is not Stage.GATHER or tagged >= max(1, c.force)


def begin_again_toll(drop: Drop, turn: int, attackers: int, bound: bool) -> float:
    """What beginning a city again costs while nothing has changed since it was dropped: the share of its force's
    shields a begin that goes nowhere turns or walks in vain, for each drop remembered, fading with the turns.
    Nothing once the realm has more attackers to send (the drop's reason may be gone) or the treaty has changed. A
    cost, never a bar: a city worth enough is begun again, and one begun and taken is judged by that. H58 item 1:
    a campaign dropped with none of its force there is begun again toll-free only once the realm has gained
    the whole force it wanted - two attackers more said nothing new about it (b749 s1 New Issus, begun and dropped
    at age 1 four times t296-358 "with the force on hand and to come: 0 with 0")."""
    more = max(2, drop.attackers // 4)
    if drop.tagged == 0:
        more = max(more, drop.force)
    if bound != drop.bound or attackers >= drop.attackers + more:
        return 0.0
    return DROP_TOLL * drop.stake * drop.times * DROP_FADE ** max(0, turn - drop.turn)


def turn_back_costs(claims: "Mapping[Position, tuple[int, float]]", turn: int) -> dict[Position, float]:
    """H163: what a turn back onto each city a force turned away from is charged now - the swing that turn claimed
    (`claims`: the city turned from -> the turn and the swing), faded by TURN_BACK_FADE a turn; under 1 forgotten."""
    out: dict[Position, float] = {}
    for at, (when, swing) in claims.items():
        left = max(0.0, swing) * TURN_BACK_FADE ** max(0, turn - when)
        if left >= 1.0:
            out[at] = left
    return out


def alternative_carried(worth: float, fade: float, have: int) -> float:
    """What a city the force could turn on is worth on the kept campaign's terms (H58 item 2): the same stall fade -
    the turned force keeps its turns - and a turn of the force's upkeep where it stalls. Without them a kept campaign
    faded to about nothing lost to any city at a hair above it every turn, and turned back the turn after (b756,
    Warlord bloodlust: 88 target changes, 27 back to the city before, 25 of them at odds 0)."""
    if fade >= 1.0:
        return worth
    return (worth * fade if worth > 0.0 else worth) - UPKEEP * max(1, have)


RALLY_FORCE = 3                      # L92: a rally moved for a force of this many on hand or more ...
RALLY_MARGIN = 2                     # ... to a place this many more of it reach than the one it has


def _siege_options(belief: Belief, target: Position) -> list[Position]:
    """The land tiles next to the target a siege may stand on: none a foreign city or unit holds."""
    return [n for n in belief.world.map.adjacent(target)
            if (t := belief.tile(n)) is not None and t.terrain.is_land and belief.foreign_city_at(n) is None
            and n not in belief.foreign_occupied]


def _siege_score(belief: Belief, p: Position, staging: Position) -> tuple[float, int]:
    t = belief.tile(p)
    defence = terrain_defense(t.terrain, t.river) if t is not None else 1.0
    if t is not None and t.terrain is Terrain.MOUNTAINS:
        defence *= 0.8                              # slow to reach and to leave
    return (-defence, belief.distance(p, staging))


def siege_tile(belief: Belief, target: Position, staging: Position) -> Position:
    """A land tile next to the target, preferring defensible ground and then the side facing our staging city - and
    none a foreign unit stands on: b208's force was sent to a tile the enemy's Armor held, its Go To refused there
    for twenty-four turns while the assault waited for it."""
    options = _siege_options(belief, target)
    if not options:
        return target
    return min(options, key=lambda p: (_siege_score(belief, p, staging), p))


def _most_reach(belief: Belief, force: "Sequence[Unit]", now: Position,
                options: "Iterable[Position]") -> tuple[Position, int, int]:
    """Of `options` (best first), the one the most of `force` reach under the zones of control as we know them
    (Belief.zone_reachable, the allocator's `boxed_out`) - `now` kept where half of the force or more reaches it, the
    force is under RALLY_FORCE units, or no place is reached by RALLY_MARGIN more and by half of the force at least;
    with how many reach the tile returned and how many reached `now`. The margins keep a rally from flapping: the
    second machine's L92 moved one back on a force of one ("1 of 1 reach it") and swung a siege between two tiles
    six times on forces of 1-9, each move bringing units onto the way of the other."""
    def reach(p: Position) -> int:
        return sum(1 for u in force if belief.zone_reachable(u, p))
    if len(force) < RALLY_FORCE:
        return now, 0, 0
    was = reach(now)
    if 2 * was >= len(force):
        return now, was, was
    best, most = now, was
    for p in options:
        if p != now and (n := reach(p)) > most:
            best, most = p, n
    if most < was + RALLY_MARGIN or 2 * most < len(force):
        return now, was, was
    return best, most, was


def siege_in_reach(belief: Belief, target: Position, siege: Position, staging: Position,
                   force: "Sequence[Unit]") -> tuple[Position, int, int]:
    """The siege tile moved to the side the force can come to: where fewer than half of `force` (the attackers the
    campaign holds or wants, on the target's land) can reach `siege` under the zones of control, the tile beside
    the target that most of them reach (defensible ground and the staging side breaking ties, as siege_tile), when
    more reach it; with how many reach the tile returned and how many reached the old one. The second machine's L90
    (l85c1 Pompeii t201-239): the siege and the staging lay west of the city, 5-7 of the force east of it, the
    city's own garrison's zone between - the gathering was withheld "zones" from all but one for 38 turns while
    every attacker could reach the city itself."""
    options = sorted(_siege_options(belief, target), key=lambda q: (_siege_score(belief, q, staging), q))
    return _most_reach(belief, force, siege, options)


def staging_in_reach(belief: Belief, target: Position, staging: Position,
                     force: "Sequence[Unit]") -> tuple[Position, int, int]:
    """The staging city moved to the side the force can come to (L90, as siege_in_reach): where fewer than half of
    `force` can reach `staging` under the zones of control, the city of ours on the target's land within
    MAX_DISTANCE of it that most of them reach, the nearest to the target first, when more reach it."""
    land = belief.continent(target)
    options = sorted((c.position for c in belief.world.cities if belief.continent(c.position) == land
                      and belief.distance(c.position, target) <= MAX_DISTANCE),
                     key=lambda q: (belief.distance(q, target), q))
    return _most_reach(belief, force, staging, options)


def walls_expected(belief: Belief, city: KnownCity) -> float:
    """How much to expect walls there, from 0 to 1: the game draws every known city's walls as they stand now, also
    on a fogged tile (intelligence.defences_expected; H158 off: read only near ours, remembered and fading away)."""
    return intelligence.defences_expected(belief, city, ImprovementKey.CITY_WALLS)


def force_for(city: KnownCity, resistance: float = 0.0, walls: float = 0.0) -> int:
    """Attackers wanted: by the size of the city, by its walls, and by what the fighting has taught us since.

    Walls are the one part of a city's defence a player can see without asking. They treble what a defender is
    worth, so a walled city wants a markedly bigger force - and a city that gets its walls while a campaign is
    gathering is a campaign worth reconsidering, which is what `reconsider` does with it."""
    return 3 + city.size_when_seen // 3 + round(WALLED * max(0.0, min(1.0, walls))) + round(max(0.0, resistance))


def learn(c: Campaign, battles: "Iterable[Battle]", turn: int | None = None) -> Campaign:
    """What the fighting taught us about the target.

    A city's walls and its defenders are not drawn for us to count, so the bot cannot work out beforehand that the
    place has grown harder. What it can see is what happens when it attacks: an attacker that dies, or comes back
    hurt with nothing to show, says the city is holding more than its size suggested. That raises the force the
    campaign asks for, which lowers what the campaign is worth - and the next reconsideration may well turn the
    same force on a city that can actually be taken."""
    gained = 0.0
    for b in battles:
        if b.target != c.target:
            continue
        if b.defender_destroyed and turn is not None:
            c = replace(c, progress_turn=turn)     # a defender killed is the campaign coming on
        if not b.attacker_survived or b.defender_destroyed is False:
            gained += RESISTANCE_STEP
        elif b.defender_destroyed is None and (b.damage_taken or 0) > 0:
            gained += RESISTANCE_STEP / 2        # a city hides its defenders: all we know is what it cost us
    return replace(c, resistance=c.resistance + gained) if gained else c


def _force_centre(belief: Belief, force_ids: frozenset[int]) -> Position | None:
    """Where the force stands, as one place: the unit of it that is nearest to all the others."""
    here = [u.position for u in belief.world.units if u.id in force_ids]
    if not here:
        return None
    return min(here, key=lambda p: (sum(belief.distance(p, q) for q in here), p))


def value_from(belief: Belief, city: KnownCity, toll: "Mapping[Position, float] | None", origin: Position,
               favour: "Mapping[int, float] | None" = None, prizes: "Mapping[Position, float] | None" = None,
               overseas: bool = False) -> float:
    """What taking the city is worth judged from where the force actually stands, its price deducted - discounted
    by the way there as `candidates` discounts it (across the sea SEA_WORTH and a gentler fall a move, and H101's
    sinkings near the crossing): a campaign
    across the sea planned by the one and judged by the other was given up two turns after it was planned (b205,
    Tientsin)."""
    worth = (target_value(belief, city) + (prizes or {}).get(city.position, 0.0)) * (favour or {}).get(city.owner, 1.0) \
        - (toll or {}).get(city.position, 0.0)
    d = belief.distance(origin, city.position)
    # (the sinkings only while the force has the sea still to cross: one landed has its crossing behind it)
    afloat = belief.continent(origin) != belief.continent(city.position)
    return max(0.0, worth) * (SEA_WORTH * 0.97 ** d * (belief.sunk_keep(origin, city.position) if afloat else 1.0)
                              if overseas else TRAVEL ** d)


def plan(belief: Belief, toll: "Mapping[Position, float] | None" = None,
         barred: "Mapping[Position, int] | None" = None,
         favour: "Mapping[int, float] | None" = None,
         breach: "Mapping[int, float] | None" = None,
         prizes: "Mapping[Position, float] | None" = None, fleet: int = 0,
         arms: "Arms | None" = None, war: "Mapping[int, float] | None" = None,
         exclude: frozenset[Position] = frozenset()) -> Campaign | None:
    """The best campaign to begin (candidates), against no city in `exclude` (others of ours go for it)."""
    best = next((t for t in candidates(belief, toll, barred, favour, breach, prizes, fleet, arms, war)
                 if t[0].position not in exclude), None)
    if best is None:
        return None
    k, staging, value = best
    overseas = belief.continent(k.position) not in belief.city_lands
    force = force_wanted(belief, k, arms, ahead=turns_to(arms, belief.distance(staging, k.position)))
    if overseas:
        force = max(1, min(with_crossing_spare(force), lift_cap(fleet, arms)))   # what the transports carry, a
        #                                                                          defender with them (H155: trips)
    return Campaign(k.name, k.position, k.owner, staging, siege_tile(belief, k.position, staging),
                    force, Stage.GATHER, belief.turn, belief.turn, value, overseas=overseas,
                    war=war_charged(belief, k.owner, war, arms))


def staged(c: Campaign, belief: Belief, staging: Position, overseas: bool, fleet: int,
           arms: "Arms | None" = None) -> Campaign:
    """A gathering campaign gathered at `staging` instead: across the sea from a port (`overseas`, its force what
    the transports carry, a defender with them, as `plan` sizes one), or overland from a city on the target's land -
    the way its prospect reckons the force that can be had (bot.staged_as_reckoned, berserk.reckonings)."""
    force = max(1, min(c.force if c.overseas else with_crossing_spare(c.force), lift_cap(fleet, arms))) \
        if overseas else c.force
    return replace(c, staging=staging, siege=siege_tile(belief, c.target, staging), overseas=overseas, force=force)


def came_on(c: Campaign, belief: Belief, force_ids: frozenset[int]) -> float:
    """How far the campaign's force has come (advance's measure of progress): a hundred for each attacker at the
    rally point (beside the target, once out of the gathering), less the nearest one's distance to the target."""
    units = [u for u in belief.world.units if u.id in force_ids and belief.role(u) is Role.ATTACKER]
    # (under nuclear strikes at the staging, the force waits in its cities - shelter.nuclear_hold: one in a city of
    # ours on the staging's land counts as come, or the gathering stalls on the clock while it is built)
    held = c.stage is Stage.GATHER and any(belief.distance(u.position, c.staging) > 1 for u in units) \
        and air.stack_strike_rate(belief, c.staging) > 0.0
    # (across the sea, out of the gathering, the force comes on only by the crossing - aboard, or landed on the
    # target's land: one more attacker walking to the port it waits in, or one built nearer the target at home, is no
    # nearer the strike. Program b1113 F15: h594b's Rouen stood in transit t415-465 with every attacker "in 99" and no
    # war ferry come, its stall clock set back each time a refill reached the port, while 49 attackers idled)
    if c.overseas and c.stage is not Stage.GATHER:
        there = belief.continent(c.target)
        crossed = [u for u in units if (t := belief.tile(u.position)) is not None
                   and (t.terrain is Terrain.OCEAN or belief.continent(u.position) == there)]
        return 100.0 * sum(1 for u in crossed if belief.continent(u.position) == there) \
            - min((belief.distance(u.position, c.target) for u in crossed), default=99)
    return 100.0 * sum(1 for u in units if belief.distance(u.position, c.rally_point()) <= 1
                       or c.stage is not Stage.GATHER and belief.distance(u.position, c.target) <= 1
                       or held and belief.my_city_at(u.position) is not None
                       and belief.continent(u.position) == belief.continent(c.staging)) \
        - min((belief.distance(u.position, c.target) for u in units), default=99)


def stall_since(c: Campaign) -> int:
    """The turn the campaign last came on - its start where it never has: the stall clock runs from it."""
    return c.progress_turn if c.progress_turn >= 0 else c.started_turn


def clock_carried(c: Campaign, belief: Belief, force_ids: frozenset[int], since: Campaign) -> Campaign:
    """`c` - the force turned on another city (reconsider), a city on the way taken first (the bot's waypoint), a
    stage stepped back (an assault beaten off, a strike held back) - keeps `since`'s stall clock: only the force coming
    on from where it stands now (its mark, came_on of `c`) restarts it. Before, each of them restarted it, and a force
    that never came was kept by a fresh STALL_GRACE every turn it turned (pass 540). (A turn onto a city dropped and
    still remembered keeping the older clock its drop ended - H162 - read no effect on two save pairs and was
    removed; `Drop.stalled_since` still records it.)"""
    return replace(c, progress=came_on(c, belief, force_ids), progress_turn=stall_since(since))


def turned_onto(c: Campaign, nxt: Campaign, turn: int) -> Campaign:
    """`nxt`, the slot's campaign turned from `c` onto another city: on another people's city it is another campaign
    (the slot opens a new record from `started_turn`) and begins now - b1214 s1's #8, begun t268 on the Mongols'
    Tabriz, ended "after 194 turns" the turn after, its age the Boston slot's of t75, and was read old by
    campaign_young (pass 666). The stall clock is the one carried (`clock_carried`'s progress_turn), not this."""
    if nxt.owner == c.owner:
        return nxt
    return replace(nxt, started_turn=turn,
                   progress_turn=nxt.progress_turn if nxt.progress_turn >= 0 else stall_since(c))


def advance(c: Campaign, belief: Belief, force_ids: frozenset[int], patient: bool = False,
            timing: "Timing | None" = None) -> Campaign | None:
    """The campaign for this turn: the next stage when the force is in place, None when it is over (taken, gone,
    abandoned). `force_ids` are the units assigned to it. `timing` (operation.decide), where the garrison can be
    fought out: the force sets out when an assault is worth making with what can reach the city, storms when no
    later turn is worth more, and draws back to wait where one is - the shares and the clock below are what is left
    where nothing can be fought out."""
    if belief.my_city_at(c.target) is not None:
        return None                                     # taken
    if belief.foreign_city_at(c.target) is None:
        return None                                     # destroyed, or no longer known
    units = [u for u in belief.world.units if u.id in force_ids and belief.role(u) is Role.ATTACKER]
    # No clock: the campaign is worth what reconsider makes it each turn; it ends where it comes on no more - the force
    # neither gathering at its rally point nor closing on the target for CAMPAIGN_STALL turns (Shanghai was given
    # up after fifty turns by the clock, b201)
    came = came_on(c, belief, force_ids)
    if came > c.progress:
        c = replace(c, progress=came, progress_turn=belief.turn)
    # (`patient`: the last resort, which never gives up - and whose stages must still turn: stalled on the clock
    # while its force sailed with the ferry's tasks, not the campaign's, b237's third seat kept 'march' for forty
    # turns and never assaulted the city its Artillery stood beside)
    if not patient and belief.turn - stall_since(c) > CAMPAIGN_STALL:
        return None
    # what the fighting says is needed, not what was planned before any of it happened
    needed = c.force + round(max(0.0, c.resistance))

    def at(p: Position) -> int:
        return sum(1 for u in units if belief.distance(u.position, p) <= 1)

    # (across the sea, the force landed on the target's continent is past the staging: it counts as gathered -
    # seven Cannon by Rome were sent back to GATHER at Salzburg when the siege tile moved, replay2b237)
    landed = sum(1 for u in units if c.overseas and belief.continent(u.position) == belief.continent(c.target))
    if timing is not None:
        if c.stage is Stage.GATHER and timing.best > 0:
            return replace(c, stage=Stage.MARCH, stage_turn=belief.turn, siege=siege_tile(belief, c.target, c.staging),
                           progress=-1e9, progress_turn=belief.turn)
        if c.stage is Stage.MARCH and timing.strike_now and timing.now > 0:
            return replace(c, stage=Stage.ASSAULT, stage_turn=belief.turn, progress=-1e9, progress_turn=belief.turn)
        if c.stage is Stage.ASSAULT and not (timing.strike_now and timing.now > 0):
            return clock_carried(replace(c, stage=Stage.MARCH, stage_turn=belief.turn), belief, force_ids, c)
        return c
    if c.stage is Stage.GATHER:
        if at(c.staging) + landed >= max(1, round(needed * MARCH_SHARE)):
            siege = siege_tile(belief, c.target, c.staging)
            return replace(c, stage=Stage.MARCH, stage_turn=belief.turn, siege=siege, progress=-1e9,
                           progress_turn=belief.turn)
        return c
    if c.stage is Stage.MARCH:
        # the force round the city, on any side of it (tactics' ring), at the siege tile - or in a city of ours
        # beside the siege, its safe stand (eight Cannon waited in Lugdunum for an assault that waited for them
        # at the siege tile, replay2b237)
        close = sum(1 for u in units if belief.distance(u.position, c.target) <= 1
                    or belief.distance(u.position, c.siege) <= 1
                    or (belief.my_city_at(u.position) is not None and belief.distance(u.position, c.siege) <= HAVEN_REACH))
        # (the last resort waits for its lifts - `patient`: one Cannon in Lugdunum was sent to storm Rome after
        # twelve turns of the march while seven sailed to join it, replay3b237 - but storms with half the share)
        late = belief.turn - c.stage_turn > 12 and (close > 0 if not patient else close >= max(1, round(needed * ASSAULT_SHARE / 2)))
        if close >= max(1, round(needed * ASSAULT_SHARE)) or late:
            return replace(c, stage=Stage.ASSAULT, stage_turn=belief.turn, progress=-1e9, progress_turn=belief.turn)
        if not units and belief.turn - c.stage_turn > 3:
            return None
        return c
    # ASSAULT: the force has been beaten when nobody is left near the city, or the siege tile, for a while
    if not any(belief.distance(u.position, c.target) <= 2 or belief.distance(u.position, c.siege) <= 2 for u in units):
        if belief.turn - c.stage_turn > 3:
            return clock_carried(replace(c, stage=Stage.GATHER, stage_turn=belief.turn), belief, force_ids, c)
    return c




def reconsider(c: Campaign, belief: Belief, force_ids: frozenset[int],
               toll: "Mapping[Position, float] | None" = None,
               barred: "Mapping[Position, int] | None" = None,
               favour: "Mapping[int, float] | None" = None,
               breach: "Mapping[int, float] | None" = None,
               prizes: "Mapping[Position, float] | None" = None, fleet: int = 0,
               arms: "Arms | None" = None, timing: "Timing | None" = None,
               war: "Mapping[int, float] | None" = None, account: "list[str] | None" = None,
               margin: float = MARGIN, switch: float = 0.0, hold: float = 0.0,
               taken: frozenset[Position] = frozenset(),
               prospect: "Callable[[KnownCity], Timing | None] | None" = None,
               again: "Mapping[Position, float] | None" = None,
               sized: "Callable[[KnownCity, float, int], int] | None" = None,
               surplus: frozenset[int] = frozenset(),
               go_ahead: "Callable[[int, float, float], BreakTerms] | None" = None,
               night: float = 0.0,
               turned_back: "Mapping[Position, float] | None" = None,
               claim: "list[float] | None" = None) -> Campaign | None:
    """The campaign to run this turn: the same one, the same force turned on a better city, or none at all.
    `night`: the cost of a risky night the force held enough for (bot.night_charged), charged to what is
    kept: the campaign goes on through it only where it is still worth it.
    `go_ahead`: the begin vet's - where the target's people is not at war with us, what is kept is reckoned as the
    go-ahead to break the treaty would reckon it (bot.break_terms: the owner, the worth before the war, the war
    bill before the conquest's entry is waived): held by the war's fronts and charged its whole war, new front, word
    and senate.
    `surplus`: the attackers of the force beyond its strike's own (the minimal mix, bot.strike_surplus) - not counted
    in the floor of the force it asks for, so a force grown past its strike does not ask its own size again.
    `turned_back` (H163, bot.turn_back_costs): for each city this force turned away from lately, the swing that turn
    claimed (what the city turned onto was reckoned worth above the one kept), faded with the turns - charged to a turn
    back onto it: a force that turned on the strength of one reading goes back only where the next reading moves by
    more than the first one did (h152s2a / h162s1a: Tlatelolco and Boston turned on each other every three turns,
    the force re-gathered each time and struck neither). `claim`, where given, gets the swing a turn made now claims
    (the city turned onto over the kept, the kept at no less than nothing).

    A campaign is a plan like any other, and a plan is worth what it is worth *now*, from where the force actually
    stands. When the target turns out to be harder than it looked - the assaults get nowhere, the resistance rises,
    the force it would take grows - what has already been committed need not be thrown away, nor parked, nor fed
    into an attack that will not succeed. The nearest city worth taking is often within reach of the same army, and
    turning on it keeps everything that has been spent getting the army into the field.

    A margin keeps that from becoming a dither: another city must be better by MARGIN before the force turns. There
    is no clock: a campaign runs while it is worth running and comes on (advance's CAMPAIGN_STALL).

    Every city is valued less the war it begins (`war`, as `candidates` values it): a campaign planned against a
    people at peace is given up when the war has come to cost more - an alliance signed, a people grown stronger.

    `account`, where given, gets one line of what the kept campaign was reckoned at - its worth, the odds, the cost,
    the war - for the log of one given up (b385, l2g: campaigns planned at 283-916 and given up the turn after with
    nothing to tell which term had fallen).

    S2 (notes/campaigns-design.md, section 2): `margin` 0 and `switch` - what turning the force throws away (the
    walks made, at what a turn of each attacker's walk is worth) - in its place: another city must be worth more
    than the kept one by what the turn costs, not by a share of it; `hold` - what dropping it loses beyond what is
    spent (builds turned, walks wasted) - counts for keeping it: given up only where its worth and that are nothing
    (continue against drop, future terms only). `taken`: cities other campaigns of ours go for - not turned on.
    `prospect`: while a force gathers, what a city is worth with the resources it would really get (bot.prospect):
    the attackers tagged or the allocator would give, what the treasury and the yards deliver - never more than
    that (design section 2: admission on what the allocator gives, not on copies of our best). `again`: what beginning
    each city would cost for having been dropped (begin_again_toll), like the war after every cap: the caller leaves
    out the city a running campaign already goes for. `sized`: while the force gathers, the force wanted against the
    garrison it meets when the last of it has come (bot.sized_at_arrival: city, resistance, turns to the first walk) -
    the force the operation's timing builds toward; without it, the garrison at the first walk from the staging.

    H58 items 2-3: the city it would turn on carries what the kept carries - the
    stall's fade and a turn's upkeep of the force (the force's turns are kept on a turn) - and none whose prospect has
    no strike (a known-impossible option); a force in the field whose campaign is worth nothing is turned on the best
    city within its reach worth more than nothing before it is dropped (re-aim before drop: the drop throws the walks
    away too)."""
    again = again or {}
    nxt = advance(c, belief, force_ids, timing=timing)
    if nxt is None:
        if account is not None:
            account.append(f"its stage over ({c.stage.value}: no progress, or the city taken or gone)")
        return None
    nxt = replace(nxt, resistance=nxt.resistance * RESISTANCE_DECAY)
    held_by = belief.foreign_city_at(nxt.target)
    if held_by is not None and held_by.owner != nxt.owner:
        # the city has changed hands: the campaign is on its new owner's city, valued with that people's war and
        # treaty from now on (turned_onto: another people's city is another campaign). b130 s1's #6 on Bokhara kept
        # the Mongols as its owner after the Spanish took the city (t176-182): every strike asked to break the
        # Spanish peace was cancelled for a campaign on nobody (attack_worth), 96 times over t183-228, with 13-31
        # attackers held beside the city until the stall dropped it at t253
        nxt = turned_onto(c, replace(nxt, owner=held_by.owner, war=war_charged(belief, held_by.owner, war, arms)),
                          belief.turn)
    if nxt.siege in belief.foreign_occupied:                # the enemy stands on the siege tile: another side of the city
        nxt = replace(nxt, siege=siege_tile(belief, nxt.target, nxt.staging))
    # a force still gathering sets out from its staging city, as planned; one in the field from where it stands
    origin = nxt.staging if nxt.stage is Stage.GATHER else _force_centre(belief, force_ids) or nxt.staging
    here = belief.foreign_city_at(nxt.target)
    if here is not None:                               # walls may have gone up since the campaign was declared,
        ahead = turns_to(arms, belief.distance(origin, here.position))
        force = force_wanted(belief, here, arms, nxt.resistance, ahead=ahead, of=nxt.target)   # and the fighting taught us (learn, garrison)
        if sized is not None and nxt.stage is Stage.GATHER:
            # ... against the garrison grown by the time the force it builds has come: sized at the first walk, the
            # timing counted the yards' attackers short of it ("no force on its way" with 8 Cannon building)
            force = max(force, sized(here, nxt.resistance, ahead))
        # ... never below the attackers already in it: a smaller force asked for lets the rest go (the allocator
        # offers force + 2 places), and b212 turned from Tenochtitlan to Seleucia, which wanted three, lost its
        # army to other errands, turned back the turn after and gave Tenochtitlan up with nobody to take it
        # ... but not past the strike's own force: the attackers beyond it (`surplus`) were counted in as enlisted,
        # and the force asked its own size again every turn - b1206 s1 Trondheim t437-455, 231-235 tagged against 3.5-4.5
        # defenders (a minimal mix of 15-16), "94 spare asked of the yards beyond the force 233" (pass 658)
        enlisted = sum(1 for u in belief.world.units if u.id in force_ids and u.id not in surplus
                       and belief.role(u) is Role.ATTACKER)
        force = max(force, enlisted)
        # (an overseas force still to cross asks its spare; one landed has the crossing behind it)
        crossing = belief.continent(origin) != belief.continent(nxt.target)
        asked = max(with_crossing_spare(force) if crossing else force, enlisted)
        nxt = replace(nxt, force=max(1, min(asked, lift_cap(fleet, arms))) if nxt.overseas else force)
    target = belief.foreign_city_at(nxt.target)
    # what is kept and what the force could turn on are both what they are expected to bring: worth times the odds
    # of taking it with the attackers in the field
    have = sum(1 for u in belief.world.units if u.id in force_ids and belief.role(u) is Role.ATTACKER)
    keep = value_from(belief, target, toll, origin, favour, prizes, nxt.overseas) if target is not None else 0.0
    if arms is None or nxt.target not in arms.garrisons:
        keep /= 1.0 + 0.15 * max(0.0, nxt.resistance)  # a city that has beaten us off is worth less to try again
                                                         # (the garrison's estimate counts the fighting itself)
    parts = f"worth {keep:.0f}" + (f" (size {target.size_when_seen})" if target is not None else "")
    # One reckoning for every stage (b644: twelve campaigns sized by the force they asked for and dropped in the
    # field by the attackers tagged that turn - the allocator had sent them to a sibling campaign, or they were
    # still being bought - at odds 0.00, eight forces marched and none struck): what the campaign is worth with the
    # force on hand and the force to come by its arrival - the attackers tagged and those the allocator would give,
    # what the treasury buys and the yards build (bot.prospect, the strike timed over them: its losses, upkeep and
    # waiting counted) - at no more than the city is worth from where the force stands. The odds of the attackers
    # tagged this turn, and the timing over them alone, are what is left where it cannot be reckoned.
    given = prospect(target) if prospect is not None and target is not None else None
    if given is not None:
        keep = min(keep, max(given.now, given.best))
        parts += f", with the force on hand and to come: {max(given.now, given.best):.0f} with {given.ready_best}"
    elif target is not None and arms is not None and arms.attack > 0:
        # a force still gathering is reckoned whole; one in the field by the attackers it has - and a campaign whose
        # expected outcome, its going on costed, is no gain is given up: b204 besieged Karakorum for 110 turns,
        # under Fundamentalism's halved science, the assaults beaten off and the force gathered again three times
        ahead = turns_to(arms, belief.distance(origin, target.position))
        wanted = force_wanted(belief, target, arms, nxt.resistance, ahead=ahead, of=nxt.target)
        # (no force assigned at all is a bot just started, its assignments not yet made: Nottingham and Tientsin, worth
        # 191 and 440, were given up on the first turn after a restart - the force is reckoned whole then)
        carried = max(1, nxt.force if nxt.stage is Stage.GATHER or not force_ids else have)
        field = fielded_odds(arms, target, ahead) if nxt.stage is not Stage.GATHER else None
        chance = field if field is not None else odds(arms, target, carried, wanted, ahead, of=nxt.target)
        spent = cost(arms, carried, belief.distance(origin, target.position), chance)
        parts += f" x odds {chance:.2f} ({carried} of {wanted} wanted, {'fielded' if field is not None else 'whole'}) - cost {spent:.0f}"
        keep = keep * chance - spent
    if given is None and timing is not None and nxt.stage is not Stage.GATHER and timing.ready_best > 0:
        # one estimate of what the force in the field can do: the assault worth most, now or at the turn worth waiting
        # for, every turn waited costed (operation.decide) - the measure the go-ahead to break a treaty is held to
        # (bot.attack_worth). b367 seat 2 kept Herakleia at 820 while its timing said 44 with 17 attackers beside
        # Alpine Troops behind walls: the go-ahead was refused twelve times, and the force stood until the Greeks
        # declared the war themselves. Nothing here drops a campaign by rule: it is kept while what it is worth beats
        # the force turned on another city, and given up when it is worth nothing - its units then go where the
        # allocator values them most (a garrison by the walk there, retiring, another errand).
        keep = min(keep, max(timing.now, timing.best))
        parts += f", capped at the timing's {max(timing.now, timing.best):.0f}"
    # ... believed the less the longer it stands without coming on (operation.stall_fade, as the last resort's): a
    # force that never arrives is not kept on the force to come forever
    stalled = belief.turn - stall_since(nxt)
    fade = stall_fade(stalled)
    if fade < 1.0:
        # ... and so is what dropping it loses (`hold`: walks made, builds turned - worth nothing for a force that
        # never arrives), less a turn of the force's upkeep standing: faded to nothing, the campaign is dropped
        # (b675 s1 Delphi and s2 Treveri: 22-26 turns between prepare and gather with 0-4 of 6 tagged, odds 0, kept
        # by `hold` while the fade took `keep` to nothing)
        if keep > 0.0:
            keep *= fade
        hold *= fade
        keep -= UPKEEP * max(1, have)
        parts += f", stalled {stalled} turns (x {fade:.2f}, upkeep {UPKEEP * max(1, have):.0f})"
    begins = war_charged(belief, nxt.owner, war, arms)
    if go_ahead is not None and not belief.at_war_with(nxt.owner):
        # one reckoning of the break at the begin and at the go-ahead (BreakTerms)
        terms = go_ahead(nxt.owner, keep, war_cost(belief, nxt.owner, war))
        if terms.held != terms.worth or terms.charged != begins:
            parts += f", as its go-ahead reads it: {terms}"
        keep, begins = terms.held, terms.charged
    keep -= begins + again.get(nxt.target, 0.0)
    if night > 0.0:
        keep -= night
        parts += f", a night out held enough {night:.0f}"
    if nxt.target in again:
        parts += f" - dropped before {again[nxt.target]:.0f}"
    if account is not None:
        account.append(f"kept at {keep:.0f} ({nxt.stage.value}): {parts} - war {begins:.0f}")
    back = turned_back or {}

    def less_its_war(k: KnownCity, worth: float) -> float:
        """`worth` less what taking the city begins, as the city kept is charged: by the go-ahead's reckoning where the
        begin vet asks for it. Charged to the city in hand alone, our word on a cease-fire made every other city of
        that people look better by as much: b105 s2 (Prince, bloodlust) turned Londinium on Nicomedia on Augustadorum for
        149 turns, each kept above nothing less a word of 540-945, until the vet's tries ran out - 1400-2000 shields a
        turn, no attacker built."""
        begun = war_charged(belief, k.owner, war, arms)
        if go_ahead is not None and not belief.at_war_with(k.owner):
            terms = go_ahead(k.owner, worth, war_cost(belief, k.owner, war))
            worth, begun = terms.held, terms.charged
        return worth - begun - again.get(k.position, 0.0) - back.get(k.position, 0.0)

    best: tuple[KnownCity, Position, float] | None = None
    for k, staging, _ in candidates(belief, toll, barred, favour, breach, prizes, fleet, arms, war):
        # the force turns on a city it can reach as it is: on the same continent as its target
        if k.position == nxt.target or belief.continent(k.position) != belief.continent(nxt.target) \
                or k.position in taken:
            continue
        worth = value_from(belief, k, toll, origin, favour, prizes, nxt.overseas)
        # ... by the odds the force in the field has there: b203 turned from Pisae, three attackers in the assault, to
        # York, which wanted eight, and gave York up four turns later with nobody marching on it
        ahead = turns_to(arms, belief.distance(origin, k.position))
        wanted = force_wanted(belief, k, arms, ahead=ahead)
        if arms is not None and arms.attack > 0:
            # ... less what the attempt costs, as the campaign kept is reckoned: b209 turned from Exeter to
            # Caesaraugusta at turn 438 and gave it up two turns later, its cost counted only once it was the target
            carried = max(1, have if force_ids else nxt.force)
            field = fielded_odds(arms, k, ahead, of=nxt.target) if nxt.stage is not Stage.GATHER else None
            chance = field if field is not None else odds(arms, k, carried, wanted, ahead)
            worth = worth * chance - cost(arms, carried, belief.distance(origin, k.position), chance)
        else:
            worth *= min(1.0, have / max(1, wanted))
        if best is not None and worth - again.get(k.position, 0.0) - back.get(k.position, 0.0) <= best[2]:
            continue                                       # (its war only lowers it: no need to reckon one)
        worth = less_its_war(k, worth)
        if best is None or worth > best[2]:
            best = (k, staging, worth)
    if best is not None and prospect is not None:
        # ... the city it would turn on by the same measure as the one it keeps, in every stage
        other = prospect(best[0])
        if other is not None:
            best = (best[0], best[1], min(best[2], less_its_war(best[0], max(other.now, other.best))))
            if other.ready_best == 0:
                best = None                           # no strike there with anything we have or build: not an option
    if best is not None:
        best = (best[0], best[1], alternative_carried(best[2], fade, have))
    if timing is not None and timing.strike_now and timing.now > 0.0 and nxt.stage is not Stage.GATHER:
        # the force goes in this turn (operation.decide: someone beside the city, no later turn clearly better): a
        # strike in hand is not traded for another city's promise, nor dropped, on the turn it is made - the second
        # machine's L92b t219 read "strike now: now 446 with 4" for Pompeii and turned the campaign on Malaca the
        # same turn; Pompeii was never struck
        if account is not None and best is not None and best[2] > max(0.0, keep) + switch:
            account.append(f"kept for its strike now ({timing.now:.0f}) over {best[0].name} at {best[2]:.0f}")
        return replace(nxt, value=keep, war=begins)
    # (a drop throws the walks away as surely as a turn does: against a drop, any city worth more than nothing is
    # the better use of the force in the field - before, a turn had to beat the walks too, and the force went home)
    reaim = best is not None and have > 0 and keep + hold <= 0.0 and best[2] > 0.0
    if best is None or (best[2] <= max(0.0, keep) * (1.0 + margin) + switch and not reaim):
        if keep + hold <= 0.0 and ((arms is not None and arms.attack > 0) or begins > 0.0):
            return None
        return replace(nxt, value=keep, war=begins)
    if reaim and account is not None:
        account.append(f"re-aimed with {have} in the field: {best[0].name} at {best[2]:.0f} against the walks {switch:.0f}")
    if account is not None and best[0].position in back:
        account.append(f"turned back onto {best[0].name} past the swing its turn away claimed ({back[best[0].position]:.0f})")
    if claim is not None:
        claim.append(best[2] - max(0.0, keep))
    k, staging, worth = best
    stage = Stage.GATHER if nxt.stage is Stage.GATHER else Stage.MARCH   # the army is in the field: it marches on
    force = max(force_wanted(belief, k, arms, ahead=turns_to(arms, belief.distance(origin, k.position))), have)   # the army turns whole
    if nxt.overseas:
        force = max(1, min(force, lift_cap(fleet, arms)))
        staging = nxt.staging                           # the port the force sailed from
    turned = Campaign(k.name, k.position, k.owner, staging, siege_tile(belief, k.position, staging),
                      force, stage, nxt.started_turn, belief.turn, worth, overseas=nxt.overseas,
                      war=war_charged(belief, k.owner, war, arms))
    # ... keeping the stall clock: a turn is no coming on (b1149 s2's counters and b1155's Uruk ping-pong were turned
    # between cities at odds 0 for 76-89 turns, each turn a fresh STALL_GRACE)
    return clock_carried(turned, belief, force_ids, nxt)
