"""The operational level for units: tasks, assignments and the allocator that reconsiders them every turn.

Every unit gets one task. Each turn the allocator values every task a unit could take from where the unit stands
now - including the one it has - and hands the tasks out greedily by value. The current task gets inertia: its value
is raised by a margin plus the value of the travel already made, so another task wins only if it is clearly better.
A settler keeps walking to its site as long as nothing clearly better turns up, but turns towards a closer or safer
site when the one it walks to becomes dangerous or is taken.
"""
from __future__ import annotations

import heapq
import itertools
import math
from collections import Counter

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Callable, Collection, Iterable, Iterator, Mapping, Sequence

from civ2bot.rulebook import Ability, Domain, ImprovementKey, UnitKey, UnitType
from civ2bot.civilopedia import GOVERNMENT_RULES, fight, free_support
from civ2bot.units import UnitAction
from civ2bot.world import City, Government, Improvement, KnownCity, Position, Terrain, Treaty, Unit
from . import intelligence
from .belief import BARBARIANS, CITY_NEXT_TO_CITY, FORCE_FADE, THREATENED, Belief, MIN_CITY_DISTANCE
from .knowledge import Knowledge, Role, UnitStats
from .opponents import Opponent
from .campaign import Campaign, Stage
from . import campaign as campaign_mod
from . import defence
from .defence import Post, Standing
from .settlement import SettlementPlan
from .value import Weights, annuity, citizen_worth, regrow_worth
from .pool import Places, PoolOffer
from . import trade
from .trade import TradeOutlook, Route, demand_chance, estimated_trade

from .improvements import MAX_CREW
from . import ferry
from . import improvements
from . import air
from . import operation

if TYPE_CHECKING:
    from .improvements import Job
    from civ2bot.kit import Sighting
from .strategy import GOOD_SITE, WEIGHTS, GrandStrategy, Posture

MARGIN = 0.25                         # a new task must be this much better than the current one
CAMPAIGN_MARGIN = 1.0                 # ... and twice as good to take a unit off a campaign it is marching to
SWITCH_TURNS = 1.0                    # an attacker taken from one campaign's attack to another's is charged at least this
                                      # many turns of its former strike (operation.turn_cost), less the walk it made for it
CONTEMPORARY_SHARE = 0.55             # a city's best guard below this share of the best we can build leaves it without a
                                     # guard of its day (H26). By defence x hit points: Warriors to Phalanx 0.5 and Phalanx to
                                     # Musketeers 0.33 are not of it; Musketeers to Riflemen 0.6 and Riflemen to Mech. Inf.
                                     # 0.56 are (at 0.6 b543's 100 cities all asked for Mech. Inf. the turn it came)
OBSOLETE_SHARE = 0.5                  # a guard defending at less than this share of our best defender, no better than we can
                                      # build, is of another age
WALL_SPY_SHARE = 0.15                 # the share of a campaign's worth a spy with the force is, where walls stand
TYPICAL_DEFENCE = 3.0                # defence points a guard of the day is worth, before ground and walls
GARRISON_FLOOR = 20.0                # present value a further guard must bring before it is asked for
FIRST_GUARD_WORTH = 60.0             # the least the first guard of a city is worth: an empty city invites any raider,
                                     # and its only guard does not leave it even to explore in the opening
AGE_FLOOR_SHARE = 0.35               # H38: a guard below this share of the best we can build is of another age whatever its
                                     # city's threat (Phalanx beside Musketeers 0.33); above it the remedies decide
TOP_SHARE = 0.9                      # H38: a guard at this share of the best is of its day for the allocator's first place
AGE_GUARD_WORTH = 100.0              # the least a guard of its day is worth to a city whose guard is of another age
                                     # (H26): before improvements and most attackers, as the rule wants, not before a
                                     # city in disorder's calming work or the space race
IN_PLACE_BONUS = 20.0                # a guard standing in the city is certain; one on its way is a promise
GUARD_EN_ROUTE = 2                   # tiles from the city within which a guard on its way counts as there
GUARD_AT_GATE = 1                    # H188: ... for a city at risk on the evidence (bot.guard_reach): one step, a guard
                                     # that can be inside this turn - bk1211w1 Eburacum t270-274, its Riflemen "bound"
                                     # two tiles off for four turns while the Germans stood beside it, fell empty
GUARD_AT_GATE_RISK = 0.25            # H188: the danger on the evidence (Standing.danger_seen) from which it holds
SITES_CONSIDERED = 20                 # the sites the allocator values per settler (the best from where it stands)
EXPLORE_WORTH = 12.0
CIRCUIT_LEG = "circuit"               # H145: an agent's walk past a foreign city not watched lately (`circuits`)
EXPLORER_APART = 4                    # tiles between the goals of two units exploring
SCOUT_SPOTS = 3                       # frontier tiles offered to a unit that explores for good, and twice as many of
                                      # a land named to the cities that would build one (the best by what they open;
                                      # the rest are reckoned no further)
HUT_WORTH = 40.0                      # a village in reach: gold, an advance, a unit or a tribe (a settler's worth,
                                      # near enough), tripled in the first turns as exploring is
HUT_REACH = 10                        # tiles a unit goes out of its way for a village
STRIKES_CONSIDERED = 6                # the best strikes offered to each aircraft
STATION_PER_ENEMY = 6.0               # a base's worth to an aircraft, per enemy unit seen within its reach
AIR_THREAT_WEIGHT = 3                 # an enemy aircraft counts this many times an enemy for a fighter's station
STATION_CAMPAIGN = 40.0               # ... and for a bomber, a base within reach of the city a campaign is against
BOMBERS_PER_WAR = 2                   # bombers a realm at war with a campaign under way keeps
ENEMY_AIR_REACH = 8                   # tiles from a city within which an enemy aircraft seen menaces it
FIGHTERS_PER_THREAT = 1               # fighters for each city with enemy aircraft seen within their reach
RIOT_LEG = "riot"                     # H170 rev 2: a Spy's errand to stand beside a city being bought (bot.riot_errands)
RIOT_NOW_LEG = "riot now"             # H170 rev 3: ... and to wreck a too-dear city's order at once (bot.riot_errands)
SIEGE_LEG = "siege"                   # H179: a Diplomat's random sabotage of a city found too dear (bot.siege_errands)
SIEGE_SPY_LEG = "siege spy"           # ... and a Spy's at the building the siege wants next
STEAL_LEG = "steal"                   # H180: a Diplomat's theft at war (bot.war_steal_targets)
AGENT_MOVES = 2                       # a Diplomat's moves (the game's rules), for an agent not yet built
STEAL_BUILDS = 2                      # ... agents built for thefts no agent is on, at most this many at a time
STEAL_SPY_LEG = "steal spy"           # H180 rev 2: a Spy's theft from a city robbed once, offered no Diplomat
WALK_DANGER = 6                       # the tiles of a city at war within which an agent walking to it is lost at its
                                      # ruler's walk_lost each of the owner's turns (opponents.FIGURES; the AI's 0.8 -
                                      # the second machine's L10b: Diplomats
                                      # sent from 4-6 tiles at King and Deity arrived 16 of 384, 0-17 % a city, by the
                                      # AI's units around it rather than the distance; L8b: one standing two tiles off
                                      # lost ~0.5 a turn) - an agent goes in on arrival, from a turn's walk or less
# H183 - an agent's arrival by what its target's owner does to our agents (the second machine's L24, L19, L20; for
# both kinds of ruler, learned from our own losses rather than set by kind):
HUNT_RADIUS = 3                       # our non-combat units standing within this many tiles of a city at war ...
HUNT_TURNS = 20                       # ... over this many turns, the share its owner destroyed: its hunting rate
HUNT_PRIOR = 0.4                      # ... before any is seen: an owner at war that has taken our cities or units (L24:
                                      # the Egyptians lost us ~0.4-0.5 of the agents staged a turn), or a player at war
                                      # (cautious: a person hunts the agents it sees); 0 otherwise (the Greeks: none)
HUNT_PRIOR_WEIGHT = 3.0               # ... the prior counts as this many unit-turns seen
HUNT_PASSIVE = 0.1                    # below it the owner is passive (hunt_activity 0) ...
HUNT_ACTIVE = 0.4                     # ... from it active (1)
HUNT_STACK_FLOOR = 0.48               # the least rate of a power that killed a stack of ours lately (bot.hunting): the
                                      # rate is a per-turn hazard (gone by our next turn of those watched at our turn's
                                      # end), and L25's hunter took 0.48 of those still out on its second turn (L40);
                                      # at or above HUNT_ACTIVE, so the price is the active owner's in full either way
SIGHT_STAGED_KEPT = 0.35              # H183 rev 5: a walk to a player's stack killer's city kept where a staging tile out of
                                      # the sight of all of theirs we see reaches it (L41: 4 of 4 arrived, one tile; n
                                      # tiny). Rev 6 (L42): their units in the fog stood 1-2 tiles from such stages and
                                      # saw 2 staged agents on the hunter's first turn - a cautious, generic figure
STAGE_MARGIN = 1                      # H183 rev 6 (L42): a stage lies this many tiles beyond the sight of all of theirs we
                                      # see, for the units in the fog round it
STAGE_SLACK = 1.0 / 3                 # H183 rev 7 (L42b): a stage's way into the city leaves a road step of the agent's
                                      # moves spare - Ephesos's agents, staged at 5/6 of their moves by agent_way, stopped
                                      # in the open 3 tiles out and died as a stack
PASSIVE_ARRIVE = 0.99                 # a passive owner's city reached (L24 corrected, the Greeks: 167 of 168, every size)
ACTIVE_ARRIVE = 0.19                  # an active owner's, one rate whatever the size (L24 corrected, the Egyptians:
                                      # 24 of 128 - 24 / 32 at its one size-2 city, 0 / 96 at sizes 5 and 12; a size
                                      # scale read earlier came from the lab's distance helper, not the game)
APPROACH_KEPT = 0.7                   # ... and each turn ended farther out (L19: hidden 0.2 a turn lost, seen 0.4)
SUBVERT_GOLD = 300                  # the least gold at hand before an agent goes to buy an enemy city's revolt
SUBVERT_SHARE = 0.6                   # of the gold above the reserve, what a city's revolt may cost (bribe_budget)
GOLD_RESERVE = 20                     # below this the treasury counts as short (as does a negative net income)
REVOLT_PER_SIZE = 60.0                # gold a citizen, what a city's revolt is guessed to cost before an agent is in it
                                     # (the prices named in the campaign: 18 to 1500, most 100-400 for cities of 2-6)
PEACE_BUY_GOLD = 2000                 # the treasury from which cities of a people at peace with us are bought too - at
                                     # twice the price, "Subvert city (Goldx2, no incident)"
WATCH_STAKE = 1.5                     # shields a turn a city stands to lose a citizen of its size to foreign agents at
                                     # full threat (an advance stolen, a building sabotaged, a revolt bought)
WATCH_REACH = 8                       # tiles from our city within which a foreign agent seen counts against it
WATCH_NEIGHBOUR = 0.15                # ... and the threat a hostile people's city within that reach adds unseen
WATCH_OPTION = 3.0                    # shields a turn an agent at hand is worth for what it may do - pass a zone of
                                     # control, look into a city, buy one: "we need a spy now" - to the realm's first
OPTION_PER_CITIES = 6                 # ... one agent for every this many cities (`agents_wanted`): an established
ESTABLISHED = 8                       # cities from which a realm counts as established (one is built to stand by)
AGENT_MAP_TILES = 1000                # the brake on agents (H132, `agents_wanted`): the map tiles for which a realm has
                                     # use for one more Diplomat or Spy, beside one for every OPTION_PER_CITIES cities
                                     # - a larger world has more rivals in it, more land to open and more frontiers
SPIED_CITY = 0.5                      # the threat an act of espionage against the city itself adds (an investigation, its
                                     # production sabotaged), fading by FORCE_FADE a turn ...
SPIED_REALM = 0.1                     # ... and one against the realm at large (an advance stolen, a unit bribed) to each city
WATCH_HORIZON = 20                    # turns a watch is valued over: the threat is read again each turn
FOIL_DIPLOMAT = 0.2                   # the chance a Diplomat standing in our city foils a foreign agent's theft of an
FOIL_SPY = 0.4                        # advance there, and a Spy's: the game's rule (Game.txt @FOILEDAGAIN "Our %STRING1
                                     # has foiled a %STRING2 espionage attempt!"; the manual's figures, a veteran Spy's
                                     # 0.6 not counted), measured on the game (game-internals, "Counter-espionage"): a
                                     # Diplomat inside foiled 15 of 90 thefts, a Spy 36 of 95, whichever kind the thief;
                                     # with either inside 0 of 60 sabotages and bought revolts, with none 0 of 36
                                     # missions. The thief foiled is not lost: it stands where it was with its move
                                     # spent and may try again the next turn - the share is of attempts.
WATCH_THEFT = 1 / 3                   # the theft's part of what a city stands to lose to foreign agents (WATCH_STAKE's
                                     # three acts, taken alike): the only part an agent inside stops
AGENT_KEPT = 30.0                     # what an agent is worth broken up or kept idle: a city to buy must be worth more
BRIBE_SHARE = 0.2                     # the chance a turn a hostile agent at hand bribes a lone unit of ours, at full threat
BRIBE_LOSS = 2.0                      # what a bribed unit costs, in its shields: lost, and turned against us
COVER_HORIZON = 5                     # turns a cover is valued over: the lone unit moves on, and the threat is read anew
FOOTHOLD_REACH = 10                   # tiles from a beachhead within which a foreign city on its continent is reached
                                     # from it over land, not across the sea (Foothold)
RIVAL_LOSS = 1.0                      # what a city taken from another is worth besides, for its owner's loss of it
BUYERS = 2                            # agents built at most to buy cities at a time
EMBASSY_WORTH = 300.0                 # an agent's errand to a city of a people building a spaceship, for the embassy
                                      # that names their capital (berserk.py): well above a look's worth
EMBASSY_ANY_WORTH = 100.0             # ... to any people's city we have no embassy with: their advances, treasury,
                                      # government and capital for as long as the game lasts (the user, 2026-10-23:
                                      # embassies are a fairly high priority at every stage of the game)
EMBASSY_BERSERK_WORTH = 5000.0        # ... and with the people the last resort is against: the embassy's word on the
                                      # capital is the one sure answer, and a guess's march is a march lost
TRADE = "trade"                       # a DELIVER task's leg: set up a trade route rather than help a wonder
TRADE_DISTANCE = 10                   # tiles: a route to a nearer city pays too little to walk for
ROUTES_PER_CITY = 3                   # the game's most trade routes a city keeps
ROUTE_CHOICES = 4                     # the trade cities offered a caravan: the best by worth (trade.py), and its own
CARAVAN_MARGIN = 1.0                  # a caravan turns from the city it walks to only for one worth twice as much
SETTLE_MARGIN = 0.5                   # ... and a settler on its way to a site: a walk turned to another site is a walk lost -
                                     # a bench realm founded twelve cities from fifty-one settle orders
FOREIGN_WALK = 1.5                    # a walk to a foreign city is in legs whose Go To is often refused (b003): slower
CARAVAN_SHIELDS = 50                  # a caravan's shields, where the rules are not at hand
HELP_SHARE = 0.9                      # of a wonder's shield, what one carried there by caravan is worth
CONTACT_WORTH = 40.0                  # meeting a people: treaties, trade, embassies - and every other player is one
HOLD_WORTH = 0.5
SAFE_STAND_REACH = 3                 # tiles from the siege within which a city of ours is the landed force's stand
HOME_SLOT = 1000                     # garrison places beyond a city's guards for units called home (one each)
BOUND_SLOT = 2000                    # a city's place for the guard bought for it in a neighbour (one each)
WALL_DIPLOMAT_SLOT = 3000            # H179 rev 4: a campaign's escort places for Diplomats going in for its walls
POOL_SLOT = 900                      # H198 stage B: a cluster's pool places at its hub (pool.Reading.places), POOL_SLOT + k
RESERVE_SLOT = HOME_SLOT - 1         # H27: a threatened city's place for an attacker drawn home (reserve_places), one a city
RESERVE_RISK = 0.15                  # the risk on the evidence (Standing.risk_seen) from which a city under threat calls one
RESERVE_SHARE = 1.0                  # ... worth its counter-attack (Standing.counter_worth) times the threat, no more: the
                                     # counter-attack is already reckoned as a share of the stake at risk, and the threat
                                     # stands for the evidence we lack, so a weight beyond it would count the danger twice
WEARY_TURNS = 8                      # turns a unit sent into the field is counted to stay there (allocate's weariness)
UPKEEP = 0.6                          # shields a unit costs to keep when the game has not been asked (see `upkeep`)
GROWS_UNTIL = 8                       # a city of this size or more needs works before it can grow again
DISBAND_SHARE = 0.5                   # of a unit's cost, given back to the build of the city it is broken up in
UNARMED = frozenset({Role.SETTLER, Role.TRADER, Role.DIPLOMAT, Role.EXPLORER})   # those that cannot fight a way open
RETIRE_CITIES = 4                     # the nearest cities a unit with nothing to do is offered as a place to end
RETIRE_RISK = 0.3                     # a fighting unit is not given up within reach of a city short of defence at this risk
JOBS_CONSIDERED = 12                  # the improvement jobs a settler is offered (the best per turn of work and walk)
JOB_WEIGHT = 1.5                      # a planned job beats the game's automation of the same worth
CITY_RAMP = 0.35                      # share of a grown city's yield a new city gives over the first decades
CITY_HORIZON = 60
TRAVEL_DISCOUNT = 0.85                # per turn a settler walks: a city founded sooner starts yielding sooner, and the
                                     # settler is free sooner for the next - at 0.92, with the young realm's premium on
                                     # founding, settlers walked to the far sites and from one to another, and a bench
                                     # realm founded nine cities in 200 turns from thirty-nine settle orders
OPENING_CITIES = 8                    # the opening: until the realm has this many cities, cities come first (the
                                      # guides' floor is eight to fifteen; at five the realm levelled off at eight)
SCOUT_TURNS = 15                      # ... and in its first turns, while no foreign unit has been seen, the first
SWEEP_EXPLORERS = 4                   # H154: attackers sent exploring our own lands while no war is winnable ...
SWEEP_LAND = 6.0                      # ... each to the frontier tile with the most land unknown around it, at its
                                      # worth in full from this many land tiles expected there
SCOUT_WORTH = 300.0                   # guard scouts for the sites of the next cities rather than stand in the capital
COASTAL_GUARD_TURN = 100              # from then on a coastal city keeps a second guard against landings
TILES_PER_SITE = 8                    # land tiles a new city takes, for guessing the sites hidden in the unknown
EARLY_TURNS = 50                      # the opening: exploring pays more
EXPANSION_PREMIUM = 2.0              # what a new city is worth besides its site's yield, as a share of it, in a realm of none
SETTLER_WAIT = 40.0                  # what a settler kept for a site yet to come is worth, times the premium beyond one
EXPANSION_HORIZON = 25                # ... falling evenly to nothing at this many cities (expansion_premium): a small realm
                                     # needs cities whatever the site, a large one founds where the site itself is worth it


SHELTER_HOLD = "shelter"              # the HOLD task's leg of an idle fighter sent from the open to a city of ours
PORT_HOLD = "port"                    # ... and of a ship called into a port of ours from the sea, where it makes its
                                      # home city unhappy (`weary`)


def fills(st: Standing, stats: UnitStats | None, veteran: bool) -> bool:
    """Whether a unit of `stats` could fill the city's want of defence: a city nobody holds takes anyone (the first
    guard takes it out of the class that invites an attack - Standing._risk), a held one only a better guard than
    the strongest standing there - one no better adds what another of the same adds, and a city short with six
    Artillery inside is not held by a seventh."""
    own = defence.strength_of(stats, st.ground, st.walls, veteran, st.horse)
    if own <= 0.0:
        return False
    return st.strength <= 0.0 or own > (st.guards[0] if st.guards else 0.0)


def shelter_city(belief: Belief, u: Unit, reachable: Callable[[Belief, Unit, Position], bool],
                 boxed_out: Callable[[Unit, Position], bool]) -> Position | None:
    """The nearest city of ours an idle fighter standing in the open can walk to, or None: where it stands is a city
    of ours or a fortress already (shelter.sheltered), it is aboard (no land under it), or no city is in its reach -
    a force left on another people's land (b1197 s3's 16 before Palmyra) waits for a ferry or its next campaign."""
    if belief.continent(u.position) is None or belief.my_city_at(u.position) is not None:
        return None
    t = belief.tile(u.position)
    if t is not None and Improvement.FORTRESS in t.improvements:
        return None
    near = [c.position for c in belief.world.cities if reachable(belief, u, c.position) and not boxed_out(u, c.position)]
    return min(near, key=lambda p: (belief.distance(u.position, p), p)) if near else None


STRANDED_DISBAND = "stranded"         # the RETIRE task's leg of a fighter given up where it stands, on a land with no
                                      # city of ours (stranded_pick)


def stranded(belief: Belief, u: Unit) -> bool:
    """Whether a unit stands on land with no city of ours on it: no refuge to walk to, no port of ours to be lifted
    from (the ferry plan's passengers walk to a port of ours: ferry.plan_to) - b1197 s3's 16 before Palmyra on the
    Romans' land, at peace with them."""
    land = belief.continent(u.position)
    return land is not None and not any(belief.continent(c.position) == land for c in belief.world.cities)


@dataclass(frozen=True)
class StrandedPick:
    """What an idle fighter stranded on another people's land is worth kept, given up where it stands, or lifted home,
    in shields now: `keep` its upkeep over the game's horizon; `option` what a campaign on that land would have of it
    there - its cost, at the best odds `campaign.candidates` reckons for a target on that land worth beginning (none:
    0); `home` the ferry home's worth (broken up in a city of ours, DISBAND_SHARE of its cost) or None where no lift
    can be planned (no port of ours on that land)."""
    keep: float
    option: float
    odds: float
    home: float | None

    @property
    def disband(self) -> float:
        """Giving it up here: the keep saved, less the option and the lift it gives up."""
        return self.keep - max(self.option, self.home or 0.0)


def stranded_pick(cost: float, upkeep: float, w: Weights, odds: float, liftable: bool = False) -> StrandedPick:
    """The one reckoning for a stranded fighter (StrandedPick): no new constant - the realm's upkeep a unit
    (bot.unit_upkeep), the campaign's own odds, the break-up's share."""
    keep = annuity(upkeep * w.shields, w.discount, left=w.turns_left)
    home = DISBAND_SHARE * cost * w.shields if liftable else None
    return StrandedPick(keep, odds * cost * w.shields, odds, home)


def arms_pick(belief: Belief, u: Unit, cost: float, upkeep: float, w: Weights,
              land_odds: "Mapping[int, float] | None", lift_odds: float) -> StrandedPick:
    """An attacker's own option against its keep (stranded_pick, the one reckoning): the best odds of a campaign target
    it could serve - on a land with no city of ours only a target on that land (no lift is plannable from another
    people's shore: ferry.plan_to's passengers walk to a port of ours), elsewhere any target worth beginning (a ferry
    lifts it from a port of ours: `lift_odds`)."""
    land = belief.continent(u.position)
    there = (land_odds or {}).get(land if land is not None else -1, 0.0)
    return stranded_pick(cost, upkeep, w, there if stranded(belief, u) else max(there, lift_odds))


def unit_keep(belief: Belief, u: Unit, upkeep: float, support: "Mapping[Position, int] | None" = None) -> float:
    """Shields a turn this unit costs its home city - what giving it up saves - as the city window's Units Supported
    shows it: nothing for an agent or a caravan (AGENT_UPKEEP), a type free of support under the
    government the realm has (RULES.TXT's flag: Fanatics under Fundamentalism), nor for any unit of a city whose
    Support is 0 (all within the government's free allowance: one fewer saves nothing); a shield where its city pays
    one for each unit beyond its free ones. A home not read yet: the realm's average (`upkeep`, bot.unit_upkeep); so
    too a unit with no home (the game's NONE, which costs nothing - rare, and left to the average for now).
    b1211 s2 broke up Fanatics under Fundamentalism for an upkeep they never cost (pass 664)."""
    if belief.role(u) in FREE_ROLES:
        return float(AGENT_UPKEEP)
    if belief.government is Government.FUNDAMENTALISM and Ability.FREE_UNDER_FUNDAMENTALISM in u.kind.abilities:
        return 0.0
    if u.home_city is None:
        return upkeep
    paid = (support or {}).get(u.home_city)
    if paid is None:
        return upkeep
    return 1.0 if paid > 0 else 0.0


def support_by_home(units: Iterable[Unit], cities: Iterable[City], government: Government | None,
                    role: Callable[[Unit], Role]) -> dict[Position, int]:
    """The shields each city of ours spends on the units it keeps, counted from the units' homes: one for each beyond the
    city's free support under the government (civilopedia.free_support) - what every city's window would show if it were
    opened now. Agents and caravans take none (FREE_ROLES), nor a type free under Fundamentalism. 252 of 262 windows read
    the same turn say the same (the rest: a unit gone or come since), while the figures kept from each city's last
    window hold none of a revolution's or of the units built since: a democracy eight turns old paid 171 shields a turn
    where its cities had last shown 49."""
    if government is None:
        return {}
    kept = _kept_by_home(units, government, role)
    return {c.position: max(0, kept[c.position] - free_support(government, c.size)) for c in cities}


def _kept_by_home(units: Iterable[Unit], government: Government, role: Callable[[Unit], Role]) -> "Counter[Position]":
    """The units each city keeps that count against its free support, by their homes."""
    free = government is Government.FUNDAMENTALISM
    return Counter(u.home_city for u in units if u.home_city is not None and role(u) not in FREE_ROLES
                   and not (free and Ability.FREE_UNDER_FUNDAMENTALISM in u.kind.abilities))


def full_homes(units: Iterable[Unit], cities: Iterable[City], government: Government | None,
               role: Callable[[Unit], Role]) -> frozenset[Position]:
    """The cities of ours that would pay a shield a turn for one more unit: their free support under the government is
    taken up (`support_by_home` says what they pay for those they have)."""
    return frozenset(at for at, left in support_left(units, cities, government, role).items() if left <= 0)


def support_left(units: Iterable[Unit], cities: Iterable[City], government: Government | None,
                 role: Callable[[Unit], Role]) -> dict[Position, int]:
    """How many units more each city of ours keeps for nothing under the government: under nought where it pays for some."""
    if government is None:
        return {}
    kept = _kept_by_home(units, government, role)
    return {c.position: free_support(government, c.size) - kept[c.position] for c in cities}


def keep_worth(per_turn: float, w: Weights, start_in: float = 0.0) -> float:
    """What a unit's keep of `per_turn` shields comes to, now: the one price of it, saved by a break-up (allocate) and
    paid by a guard to be built (broker) - no turn after the game's end counted."""
    return annuity(per_turn * w.shields, w.discount, start_in=start_in, left=w.turns_left)


@dataclass(frozen=True)
class GuardInside:
    """A defender standing in a city of ours, as its break-up is weighed: its strength there, what its keep comes to
    (keep_worth) and the shields it gives back (DISBAND_SHARE)."""
    unit: int
    strength: float
    keep: float
    back: float


@dataclass(frozen=True)
class BreakUp:
    """A guard broken up out of a city of ours, by its price as it goes: its keep saved and the shields it gives back
    (DISBAND_SHARE) against what the city loses by it - what one more guard like it is worth there once it is gone
    (Standing.further_worth), those that go before it counted gone."""
    unit: int
    at: Position
    keep: float
    back: float
    worth: float

    @property
    def brings(self) -> float:
        return self.keep + self.back


def break_up(standing: Standing, guard: GuardInside) -> BreakUp:
    """The break-up of `guard` out of the city as it stands, priced."""
    return BreakUp(guard.unit, standing.position, guard.keep, guard.back,
                   standing.without(guard.strength).further_worth(guard.strength))


def break_ups(standing: Standing, guards: "Iterable[GuardInside]") -> tuple[BreakUp, ...]:
    """The guards broken up out of one city, each priced as it goes: the one that nets most first, the next against
    those left in."""
    left, out, st = sorted(guards, key=lambda g: g.unit), [], standing
    while left:
        priced = [(break_up(st, g), g) for g in left]
        best, guard = max(priced, key=lambda b: b[0].brings - b[0].worth)
        out.append(best)
        left.remove(guard)
        st = st.without(guard.strength)
    return tuple(out)


def kept_for_option(pick: StrandedPick) -> bool:
    """Whether a conquest prospect keeps an attacker (keep_arms by the unit's own option): its option at the campaign's
    odds pays its keep to the game's end. b1197 s3's 16 Cannon on the Romans' land, odds 0.00, were kept for a
    prospect of 468 that none of them could serve (pass 662)."""
    return pick.option >= pick.keep


def kept_for_wars(fighters: "Iterable[tuple[int, bool, bool, float]]", wanted: int) -> frozenset[int]:
    """H153: the attackers kept for the wars under way and the next war (campaign.next_war): the `wanted` first of
    `fighters` (unit id, tagged to a campaign, costs its city nothing to keep, distance to the nearest of those wars'
    targets) - those tagged first, then those that cost nothing, then the nearest. The rest are surplus: their
    option (kept_for_option) no longer keeps them."""
    order = sorted(fighters, key=lambda f: (not f[1], not f[2], f[3], f[0]))
    return frozenset(f[0] for f in order[:max(0, wanted)])


class TaskKind(Enum):
    SETTLE = "settle"                 # walk to `target` and found a city
    GARRISON = "garrison"             # walk to the city and fortify there
    EXPLORE = "explore"               # walk to `target` at the edge of the known world
    IMPROVE = "improve"               # (no longer given: it was the game's Automate Settler, which goes astray)
    WORK = "work"                     # a job of the improvement plan: `leg` is the order, `target` the tile
    HOLD = "hold"                     # stay (fortify or sleep where the unit stands)
    PICKET = "picket"                 # stand fortified on a guard post outside the cities (defence.py)
    ATTACK = "attack"                 # a campaign's attacker: walk to the rally point; in the assault, attack `aim`
    ESCORT = "escort"                 # a campaign's defender: stand with the force on the siege tile
    FERRY = "ferry"                   # a ferry's ship carrying its passengers to `target` (ferry.py; its legs: `voyage`)
    RETIRE = "retire"                 # walk to a city and be done with: join its people, or be broken up for shields
    LOOK = "look"                     # an agent walks into a foreign city and comes back with what it holds
    CONTACT = "contact"               # go next to a city of a people we have not met: standing beside it meets them
    DELIVER = "deliver"               # a caravan walks into our city that builds a wonder and adds its shields to it
    SUBVERT = "subvert"               # an agent walks into an enemy city and buys its revolt, where the price is in reach
    SORTIE = "sortie"                 # an aircraft strikes the enemy at `target` and flies home to `city` (air.py)
    WATCH = "watch"                   # an agent stands in our city `target`: foreign agents meet it before they act there
    COVER = "cover"                   # an agent stands on the tile `target` of a lone unit of ours: a stack is not bribed
    STATION = "station"               # an aircraft stands at the base `target`, ready for the strikes in its reach
    ESPIONAGE = "espionage"           # an agent walks into a rival's city for the mission `leg` (sabotage, steal)
    INTERCEPT = "intercept"           # an attacker stands at `target` beside the enemy stack at `aim` near our `city`
                                      # and strikes it from there (H28)
    CONVOY = "convoy"                 # a warship sails stacked with the war ferry's ship `ship` and defends the stack;
                                      # `target` its tile as the turn began (convoy.py, bot.conduct_convoys)


class Leg(Enum):
    """A step of a ferry (ferry.tasks): the ship waits at the pickup, sails to the drop-off and unloads there; a
    passenger walks to the port, boards the ship, rides while it gathers and lands on the far shore."""
    WAIT = "wait"
    SAIL = "sail"
    UNLOAD = "unload"
    WALK = "walk"
    BOARD = "board"
    RIDE = "ride"
    LAND = "land"


class Phase(Enum):
    """Where a unit is in its task (Task.phase). The task says what the unit is for; the phase says what it is doing
    for it now - on its own way, or on the legs of the ferry that carries it there."""
    OWN_WAY = "own way"               # by its own moves: walking to the task, standing or working at it
    EMBARK = "embark"                 # walking to a ferry's port and boarding its ship (legs walk, board)
    ABOARD = "aboard"                 # carried: riding while the ship gathers, sailing, stepping ashore (ride, land)
    CARRY = "carry"                   # a ferry's ship on its legs (wait, sail, unload)
    STRIKE = "strike"                 # an attacker in its campaign's assault


EMBARK_LEGS = frozenset({Leg.WALK, Leg.BOARD})
ABOARD_LEGS = frozenset({Leg.RIDE, Leg.LAND})


@dataclass(frozen=True)
class Voyage:
    """The ferry leg a unit is on for its task: the ship that carries it (for the ship, itself), the leg, and the
    tile the leg goes to (ferry.tasks). For the ship, `cargo`: its ferry's passengers - whom its Unload is for (other
    ferries' riders and ships asleep on the same tile are not); no part of the leg itself."""
    ship: int
    leg: Leg
    to: Position
    cargo: frozenset[int] = field(default=frozenset(), compare=False)

    def __str__(self) -> str:
        return f"{self.leg.value} {self.to}"


@dataclass(frozen=True)
class Task:
    """What a unit is for (`kind` and its fields: the site to settle, the campaign's city to attack, the city to
    garrison ...) and, while a ferry carries it there, the leg it is on (`voyage`). Who belongs to what reads the
    task; what the unit does this turn reads `doing`, `where` and `phase`: an attacker aboard its campaign's war ferry
    is the campaign's attacker on its ABOARD phase, not a unit with nothing to do with the campaign."""
    kind: TaskKind
    target: Position | None = None
    city: Position | None = None      # the city the task is about (its tile): garrisoned, fronted, attacked, looked at
    slot: int = 0                     # garrison: the unit's place in the city's need (0 = the first defender)
    aim: Position | None = None       # attack: the city the campaign is against
    assault: bool = False             # attack: the campaign is in its assault stage
    leg: str = ""                     # work: the job's order; explore: the search; espionage: the mission
    voyage: Voyage | None = None      # the ferry leg the unit is on for the task, while one carries it
    ship: int = 0                     # convoy: the war ferry's ship the warship sails with

    @property
    def doing(self) -> TaskKind:
        """What the unit does this turn: its ferry's leg (FERRY) while one carries it, else the task itself."""
        return TaskKind.FERRY if self.voyage is not None else self.kind

    @property
    def where(self) -> Position | None:
        """Where the unit goes this turn: its ferry leg's tile while one carries it, else the task's target."""
        return self.voyage.to if self.voyage is not None else self.target

    @property
    def phase(self) -> Phase:
        if self.voyage is not None:
            return Phase.EMBARK if self.voyage.leg in EMBARK_LEGS else Phase.ABOARD if self.voyage.leg in ABOARD_LEGS \
                else Phase.CARRY
        return Phase.STRIKE if self.kind is TaskKind.ATTACK and self.assault else Phase.OWN_WAY

    def same_goal(self, other: "Task") -> bool:
        if self.voyage is not None or other.voyage is not None:
            return self.voyage == other.voyage        # a leg of a ferry is a goal of its own: begun, it is new
        if self.kind is TaskKind.EXPLORE and other.kind is TaskKind.EXPLORE:
            return True                               # the edge of the known world moves as the unit walks
        if self.kind is TaskKind.WORK and other.kind is TaskKind.WORK:
            # the same tile is the same goal whichever job: two jobs of near value on one tile (Clean Up Pollution,
            # Build Fortress) swapped an engineer's task 93 times each way in a week, and neither got done
            return self.target == other.target
        if self.kind is TaskKind.CONVOY and other.kind is TaskKind.CONVOY:
            return self.ship == other.ship            # the ship it sails with, wherever it stands
        return self.kind == other.kind and self.target == other.target and self.city == other.city \
            and self.assault == other.assault and self.leg == other.leg

    def __str__(self) -> str:
        if self.kind is TaskKind.SORTIE:
            return f"sortie {self.target} from {self.city}"
        if self.kind is TaskKind.FERRY and self.voyage is not None:
            return f"ferry {self.voyage}"
        where = str(self.city or self.target or "")
        job = f" ({self.leg})" if self.kind is TaskKind.WORK and self.leg else ""   # two jobs on one tile differ by it
        ferried = f", ferried: {self.voyage}" if self.voyage is not None else ""
        return f"{self.kind.value} {where}{job}".strip() + ferried


@dataclass(frozen=True)
class Assignment:
    unit_id: int
    unit_kind: UnitType               # the game reuses the number of a dead unit: a new kind means a new unit
    task: Task
    value: float
    since_turn: int
    origin: Position                  # where the unit stood when it got the task


@dataclass(frozen=True)
class RouteNeed:
    """A city of ours with room for more trade routes: how many, and the best route it could set up (trade.py)."""
    room: int
    worth: float                      # in shield equivalents now, the walk counted
    partner: Position


@dataclass(frozen=True)
class StrikeDue:
    """The strike a campaign's force is timed to make (operation.Timing as read this turn): in how many turns it goes
    (`turns`, 0 this turn) and its chance of taking the city (`taken`). An attacker that cannot stand beside the city
    by then joins only the strike after it - there is one only where this one fails (broker.missed_strike).
    `believed`: how far the timing is believed - a strike promised and not made turn after turn
    (operation.promise_fade) is not one a build waits behind."""
    turns: int
    taken: float
    believed: float = 1.0


@dataclass(frozen=True)
class CampaignNeed:
    """S2: what a further campaign beside the first wants built (operations.allocate's `others`): attackers its force
    is short of, the city it gathers at, its worth, and what one more of each kind adds to its assault."""
    target: Position
    attackers: int
    staging: Position
    value: float
    strike_gain: Mapping[UnitType, float] = field(default_factory=dict)
    way: "Mapping[Position, tuple[float, int | None]] | None" = None   # its way in from each city (Needs.attack_way)
    force: int = 0                    # the force it wants whole: its worth is shared over all of it (broker)
    ready_in: int | None = None       # H58: the turn its force wanted stands beside the city (Needs.ready_in)
    strike_due: StrikeDue | None = None   # the strike its force is timed to make (Needs.strike_due)


@dataclass(frozen=True)
class WorkerForecast:
    """How the next worker was weighed (`improvements.worker_gains`), for the land-work line: what the first further
    worker gets done over the forecast beyond the workers there are (`gross`), against what keeping it costs - its
    upkeep and food (`keep`) and the citizen it takes (`citizen`) - with the workforce and the jobs it was reckoned on
    and their value with one worker each (`jobs_value`). Pass 289: the realms stood at ~0.3 workers a city with five
    jobs a worker open, and the plan wanted none."""
    gross: float
    keep: float
    citizen: float
    workforce: int
    jobs: int
    jobs_value: float
    horizon: int
    discount: float


@dataclass(frozen=True)
class OpenSite:
    """A site of the plan no settler walks to, worth a settler over the land's work: where it is, and what its city is
    worth the turn it is founded - the site's gain as the settlement plan reckons it, on the clock of the land beside
    it, times the young realm's premium (`city_value`, `expansion_premium`): the allocator's own offer to a settler
    standing on it."""
    position: Position
    worth: float


@dataclass(frozen=True)
class SiteCount:
    """Where the settlement plan's sites went in one allocation, each counted once: what keeps a site from the yards."""
    listed: int                       # the plan's sites, and those a settler walks to besides
    barred: int                       # no city may be founded there now, or a founding there failed
    away: int                         # on a continent with no city of ours
    outbid: int                       # worth less than a land job or the automation, the walk counted
    claimed: int                      # a settler's own, or too near one's or a better site
    open: int                         # left for a settler to be built (Needs.open_sites)
    cut_off: int = 0                  # with no way from any city of ours: foreign units or their zones of control across them all
    refused: int = 0                  # a unit of ours was refused the way there a moment ago: closed to every settler that walks


@dataclass(frozen=True)
class Needs:
    """What the units could not cover and the cities should build."""
    defenders: Mapping[Position, int] # city → defenders missing
    settlers: int                     # good sites without a settler
    explorers: int
    workers: int
    ships: int = 0                    # a ship: to explore the sea when the land is explored, or to ferry settlers
    open_seas: frozenset[int] = frozenset()   # seas next to our cities that still have unexplored edges
    coastal_edges: bool = False       # ... some of them next to land, where a trireme can go
    attackers: int = 0                # a campaign's force is short of this many
    staging: Position | None = None   # ... and gathers here
    campaign_value: float = 0.0
    agents: int = 0                   # cities worth looking inside that no agent is walking to
    wonders: Mapping[Position, "WonderHelp"] = field(default_factory=dict)   # wonders under way caravans could help
    bombers: int = 0                  # aircraft that strike the enemy, wanted for a war and not yet had
    fighters: int = 0                 # ... and fighters, against the enemy aircraft seen near our cities
    worker_gains: tuple[float, ...] = ()   # what each further worker would add, the next one first (`workers` of them)
    trade_routes: Mapping[Position, RouteNeed] = field(default_factory=dict)   # our cities with room for a route
    buyers: int = 0                   # agents to buy cities with the gold at hand (buyable_cities) none is walking to
    watch: Mapping[Position, float] = field(default_factory=dict)   # city of ours → what an agent built there
                                      # would be kept for (agent_watches: the best watch or cover nobody stands
                                      # within its walk, above AGENT_KEPT) - the allocator's own offer to the one built
    buy: Mapping[Position, float] = field(default_factory=dict)   # city of ours → what an agent built there to buy
                                      # the best city it can walk to is worth (agent_buys: the city net of its bribe
                                      # and the walk, above AGENT_KEPT) - the allocator's own offer to the one built
    carriers: int = 0                 # transports a campaign's force across the sea still wants (bot.berserk_ships)
    carrier_seas: frozenset[int] = frozenset()   # ... on the staging port's seas
    strike_gain: Mapping[UnitType, float] = field(default_factory=dict)   # what one more of each kind adds to the
                                      # campaign's assault, its chance times the city's worth (bot.strike_gains)
    best_guard: float = 0.0           # H26: the defence value of the best guard we can build (0: none known)
    of_another_age: frozenset[Position] = frozenset()   # H26: the cities whose best guard is below its share of that
    replacing: frozenset[Position] = frozenset()   # the cities whose one guard missing replaces a guard there (obsolete,
                                      # of another age, to modernise): the old one is given up, so the realm's units
                                      # stay as many - no upkeep to come (bot.polity)
    modernise: Mapping[Position, tuple[UnitType, float]] = field(default_factory=dict)   # H38: the cities whose
                                      # cheapest remedy is a guard of its day (added or for their weakest), each with
                                      # the kind that nets most and its worth (defence.remedies: the risk it takes
                                      # off, the shields given back, the keep saved)
    fortify: Mapping[Position, tuple[ImprovementKey, float]] = field(default_factory=dict)   # H38: ... a work, each
                                      # with the work and what it takes off the chance of losing the city
    campaigns: tuple[CampaignNeed, ...] = ()   # S2: the further campaigns' wants, each built for where it gathers
    attack_way: "Mapping[Position, tuple[float, int | None]] | None" = None   # the campaign's way in from each city
                                      # of ours that has one: the moves (to the city, or to the staging port) and the
                                      # voyage after them (bot.attack_ways) - the timing's; None: not reckoned
    finding: float = 0.0              # H67 (d): what a ship built to search for the rivals' cities is worth (with `ships`)
    campaign_force: int = 0           # the first campaign's force wanted whole, over which its worth is shared (broker)
    worker_forecast: WorkerForecast | None = None   # how the next worker was weighed (the land-work line)
    ready_in: int | None = None       # H58: the turn the first campaign's force wanted stands beside the city
                                      # (operation.Floor.ready_in): an attacker built to stand there sooner waits,
                                      # its upkeep charged (broker, operation.waiting_cost); None: off the arm
    strike_due: StrikeDue | None = None   # the strike the first campaign's force is timed to make, this turn's
                                      # timing (bot); None: no force on its way, or not timed (broker.missed_strike)
    idle_share: float = 0.0           # H99 proto (rev 3): an attacker built to stand beside a campaign's city before its
                                      # force is there is charged this share of its shields a turn it would wait,
                                      # beside its upkeep (broker.timely, shelter.IDLE_COST); 0: upkeep alone
    escorts: int = 0                  # warships the war ferries' crossings still want as escorts (bot.escort_needs)
    escort_seas: frozenset[int] = frozenset()    # ... built in a port on these seas (the crossings' ports')
    escort_kind: UnitType | None = None          # ... of this kind (convoy.best_offer: the reckoning's choice)
    escort_worth: float = 0.0         # ... each worth this, in shield equivalents (convoy.EscortOffer.worth)
    escort_ports: frozenset[Position] = frozenset()   # ... the crossings' ports, which the escort sails to (a
                                      # yard's turns to deliver one: its build left and that sail, broker.escort_turns)
    coastal_seas: frozenset[int] = frozenset()   # the open seas whose unexplored edge a trireme reaches along the
                                      # coast from a port of ours (`coastal_edges`: any of them) - the ports a ship
                                      # bound to the coast is built in to explore
    open_sites: tuple[OpenSite, ...] = ()   # the good sites without a settler that are known, each at its worth (a
                                      # plain default: a remembered Needs reads it too); none: the flat price
    site_count: SiteCount | None = None   # what became of the plan's sites, for the log
    hidden: Hidden | None = None      # what the land not yet seen is taken to hold (None: a Needs not reckoned by
                                      # allocate, which prices the scouts flat) ...
    scouts: Mapping[Position, tuple[Scout, ...]] = field(default_factory=dict)   # ... and, by city of ours, the
                                      # open frontiers on its land no explorer is at, the best first (`explore_worth`:
                                      # the allocator's offer to the one built; one order for all its cities), each
                                      # apart from the others by an explorer's own window - the next one built takes
                                      # the next
    agents_have: int = 0              # H132, the brake (`agent_brake`): the agents and Explorers in service - with those
    agents_wanted: float = 0.0        # the other cities build - against what the realm has use for (`agents_wanted`)
    agent_at_hand: Mapping[Position, float] = field(default_factory=dict)   # city of ours → what the next agent
                                      # out of it is kept for with no errand named: the option as the allocator
                                      # would hold it for one more on that continent (`agent_share`) - the worth of one under way in a city whose
                                      # errand went to another (broker.agent_under_way)
    settler_kept: float = 0.0         # what the allocator holds a settler at with no site or job in its reach, for the
                                      # site to come (SETTLER_WAIT by the premium beyond one; 0: no room for a city) -
                                      # the worth of one under way whose site went to another (broker)
    weary_away: Mapping[Position, float] = field(default_factory=dict)   # city of ours → what a unit of it that
                                      # makes it unhappy out of our cities is charged for a task there (`weary`:
                                      # the weariness a turn over WEARY_TURNS, `offer`'s own charge) - a ship that
                                      # can attack built to explore is worth that much less (broker)
    errands: Mapping[Position, float] = field(default_factory=dict)   # H132: city of ours → what an agent built
                                      # there is worth for the best look or embassy nobody walks to within its walk
                                      # (above AGENT_KEPT) - the allocator's offer to the one built
    overseas_scouting: tuple[tuple[Position, float], ...] = ()   # H132: the ferry lift's targets - the best
                                      # frontier of each land no unit of ours that explores for good stands on, at
                                      # its offer there (`overseas_frontiers`) ...
    stranded_scouts: frozenset[int] = frozenset()   # ... and the units standing by on a land with no frontier left
                                      # that a lift there would serve better (bot.transport_missions: "explore")
    pool: "Mapping[Position, PoolOffer]" = field(default_factory=dict)   # H198 stage B: city of ours → the pool
                                      # unit it builds for its cluster's short pool (pool.read), at its worth
    full_homes: frozenset[Position] = frozenset()   # the cities that would pay a shield a turn for one more unit
                                      # (`full_homes`): a guard built there is charged its keep (broker.guard_offers)
    contents: Mapping[Position, float] = field(default_factory=dict)   # city of ours → what one more unit standing
                                      # there is worth for its martial law (bot.martial_law): it pays that of its keep


@dataclass(frozen=True)
class WonderHelp:
    """A wonder under way in one of our cities, as the caravans see it: what a shield of it is worth, and how many
    shields it still wants beyond those the caravans already walking to it carry."""
    per_shield: float
    shields: int


@dataclass(frozen=True)
class SwitchHeld:
    """An attacker the switch charge (SWITCH_TURNS) kept on its campaign's attack: the other campaign's offer beat
    the task it kept before the charge, not after."""
    unit: int
    former: Position                  # the campaign it stays with (the task's aim)
    other: Position                   # the campaign whose offer it did not take
    offered: float                    # the other campaign's offer, before the charge
    charge: float                     # what the switch was charged
    kept: float                       # what the task it kept is worth (its walk hold included)


@dataclass(frozen=True)
class Allocation:
    assignments: Mapping[int, Assignment]
    needs: Needs
    sites: tuple[tuple[Position, float], ...] = field(default=())      # the sites considered, best first
    switches_held: tuple[SwitchHeld, ...] = field(default=())         # attack-to-attack switches the charge held back
    founding: tuple[FoundingRisk, ...] = field(default=())            # H111: the settlers' sites read for their first turns
    # a campaign's target -> its attack offers the allocator withheld from attackers, by why ("refused": the game
    # refused the way there lately; "zones": the zones of control bar it; "walled"; "staging": its rally out of reach)
    # (target, why, attackers): a plain default, so an allocation remembered from before the field reads it too
    withheld: tuple[tuple[Position, str, int], ...] = field(default=())
    # H149: (target, attackers short, attackers asked of the yards after the idle on its staging land) for each
    # campaign whose ask the idle lower - read on both arms, applied where `idle_net` (allocate)
    netted: tuple[tuple[Position, int, int], ...] = field(default=())
    # H149 rev 2: (target, the attackers withheld its attack) - what a second pass of the turn's allocation bars from
    # the idle net (allocate's `withheld_before`): its shares offer nothing where nobody is tagged, so it withholds none
    withheld_ids: tuple[tuple[Position, frozenset[int]], ...] = field(default=())
    # H167: (city, the slots its guards fill by strength, its slots, the guards asked by that count) for each city
    # whose guards fill fewer slots by strength than by head - read on both arms, asked where `slots_by_strength`
    weak_slots: tuple[tuple[Position, float, int, int], ...] = field(default=())
    # the bound guards (bot.bound_guards) standing away from the city they are bound to: (unit, the city, the walk there
    # in turns - None where no place there is offered: no walk there, or the city not read - the place's price as
    # offered (the curve's `worth_of`) and the duel's (`further_worth`), each discounted by the walk) - logged only
    bound_places: tuple[tuple[int, Position, float | None, float, float], ...] = field(default=())


def switches_held(previous: Mapping[int, Assignment], out: Mapping[int, Assignment],
                  offers: "Mapping[int, tuple[float, float, Position]]") -> tuple[SwitchHeld, ...]:
    """The attackers the switch charge kept on their campaign's attack (allocate): the unit stays on the aim it had,
    and the other campaign's best offer to it beat what the kept task is worth before the charge, not after it. The
    count shows whether the charge holds back switches a real change called for. A unit whose charged offer still
    beat what it kept was kept by something else (the other campaign's places taken in the greedy pass) and is not
    counted: b1155 s2 t397 logged 9 held at "offered 979, charged 30, kept 741"."""
    held: list[SwitchHeld] = []
    for uid, (offered, charge, other) in sorted(offers.items()):
        a, prev = out.get(uid), previous.get(uid)
        if a is None or prev is None or a.task.kind is not TaskKind.ATTACK or a.task.aim != prev.task.aim \
                or a.task.aim is None or offered <= a.value or offered - charge > a.value:
            continue
        held.append(SwitchHeld(uid, a.task.aim, other, offered, charge, a.value))
    return tuple(held)


def guard_inside(belief: Belief, u: Unit, st: Standing, upkeep: float, support: "Mapping[Position, int] | None",
                 w: Weights) -> GuardInside | None:
    """The defender `u` as `break_up` weighs it out of the city `st` it stands in; None for any other unit."""
    stats = belief.stats(u)
    if stats is None or belief.role(u) is not Role.DEFENDER or u.position != st.position or not st.guards:
        return None
    return GuardInside(u.id, defence.unit_strength(u, stats, st.ground, st.walls, st.horse),
                       keep_worth(unit_keep(belief, u, upkeep, support), w), DISBAND_SHARE * stats.cost * w.shields)


def garrison_slots(standing: Standing) -> int:
    """How many defenders a city should hold: as many as pay for themselves against the risk of losing it
    (defence.py), and never none. A typical defender of the time stands in for the one that would be built.

    The risk counts the neighbours' garrisons as support, and a quiet corner of the realm can come out wanting
    nobody at all - but a raider that finds a city empty takes it without a fight, whatever stands next door.

    And against a force seen before the city, one guard per blow it can deal: an attack on a city kills one defender
    at most, so four attackers need four defenders whatever the strongest of them is worth on its own (the model's
    SPARE share for a second guard left a threatened city with one, and it fell)."""
    each = TYPICAL_DEFENCE * standing.ground * (defence.WALLS if standing.walls else 1.0)
    facing = math.ceil(defence.COVER * standing.evidence / each) if standing.evidence >= THREATENED else 0
    return max(1, standing.wanted(each, GARRISON_FLOOR), min(defence.MAX_GARRISON, facing))


def slot_shortfall(standing: Standing, slots: int) -> tuple[float, int]:
    """H167: how much of the city's `slots` (garrison_slots) its guards fill by strength - each min(1, its strength
    / a typical guard's on this ground and behind these walls) - and how many guards it is short of on that count,
    where one more typical guard is still worth GARRISON_FLOOR against what stands (0 where it is not). Counted by
    head, three Warriors fill three slots sized for guards of 4.5 points."""
    each = TYPICAL_DEFENCE * standing.ground * (defence.WALLS if standing.walls else 1.0)
    filled = sum(min(1.0, g / each) for g in standing.guards)
    short = slots - math.floor(filled + 1e-9)
    if short <= 0 or standing.further_worth(each) < GARRISON_FLOOR:
        return filled, 0
    return filled, short


def reserve_places(standings: "Mapping[Position, Standing]", threat: float) -> dict[Position, float]:
    """H27: the cities that call an attacker home under a threat (threat above 1) - those at RESERVE_RISK on the
    evidence - each with what its counter-attack is worth times (the threat times RESERVE_SHARE). No city in a quiet realm."""
    if threat <= 1.0:
        return {}
    return {p: threat * RESERVE_SHARE for p, st in standings.items() if st.risk_seen() >= RESERVE_RISK}


def city_remedies(belief: Belief, st: Standing, modern: "defence.Modern") -> "defence.Remedies | None":
    """H38: the remedies of the city `st` (defence.remedies) - its guards inside on their ground and behind their
    walls, every guard we can build there, and the works it does not hold yet (a Coastal Fortress on the coast, an
    SDI Defense by the nuclear weapons seen about). None where nobody stands inside (the first guard's own need)."""
    inside = sorted(((defence.strength_of(g, st.ground, st.walls, horse=st.horse),
                      float(g.cost)) for u in belief.defenders_at(st.position) if (g := belief.stats(u)) is not None), reverse=True)
    if not inside:
        return None
    kinds = [(g, defence.strength_of(g, st.ground, st.walls, horse=st.horse))
             for g in modern.guards]
    held = modern.held.get(st.position, frozenset())
    strengths = [s for s, _ in inside]
    coastal = belief.is_coastal(st.position)
    nuclear = air.nuclear_chance(belief, st.position, defence.REMEDY_HORIZON)
    struck = 0.0
    if nuclear > 0.0 and (city := next((c for c in belief.world.cities if c.position == st.position), None)) is not None:
        # the stake's weight (security, a last city's) read back from the stake itself (a nuclear strike leaves the
        # city standing, and the ship with it)
        weight = (st.at_stake - st.ship) / (defence.STAKE_BASE + defence.STAKE_PER_SIZE * city.size)
        struck = defence.strike_loss(city.size, weight, sum(c for _, c in inside))
    works = [(wk.key, defence.work_worth(st, wk, coastal, nuclear, strengths, struck), wk.price) for wk in modern.works
             if wk.key not in held and not (wk.key is ImprovementKey.CITY_WALLS and st.walls)]
    return defence.remedies(st, inside, kinds, modern.keep, works)


def best_guard_value(units: "Mapping[UnitType, UnitStats]") -> float:
    """The defence value of the best guard among these unit types: ground defenders, no siege engine."""
    return max((s.defense_value for s in units.values()
                if s.role is Role.DEFENDER and s.domain is Domain.GROUND and not s.is_siege), default=0.0)


def first_place_floor(defense_value: float, best_guard: float, adequate: bool) -> float:
    """The least a city's first place is worth to a guard that holds it, by its age: FIRST_GUARD_WORTH below the share
    of the best we can build that leaves a city of another age (AGE_FLOOR_SHARE under H38, CONTEMPORARY_SHARE off it),
    AGE_GUARD_WORTH from TOP_SHARE (off H38: from CONTEMPORARY_SHARE), rising with the defence in between - so the
    stronger of two guards holds the place, whatever its role. The build side buys a guard of its day by its defence
    among every ground kind that defends (broker._of_its_day: Riflemen too, which attack harder than they defend);
    with the floor for defenders at TOP_SHARE only, the Riflemen bought for a city of another age tied its old guard
    at FIRST_GUARD_WORTH, the lower unit id kept the place, the new guard was retired and its city bought another
    every four turns (b727 s1 Caesarea t255-280, b717's cities; 14e927a carried the retirements out)."""
    if best_guard <= 0.0:
        return FIRST_GUARD_WORTH
    low, top = (AGE_FLOOR_SHARE, TOP_SHARE) if adequate else (CONTEMPORARY_SHARE, CONTEMPORARY_SHARE)
    share = defense_value / best_guard
    if share < low:
        return FIRST_GUARD_WORTH
    if share >= top:
        return AGE_GUARD_WORTH
    return FIRST_GUARD_WORTH + (AGE_GUARD_WORTH - FIRST_GUARD_WORTH) * (share - low) / (top - low)


def holds_city(belief: Belief, unit: Unit) -> bool:
    """Whether a unit inside a city is its guard: a defender, or an attacker that defends at least half as well as it
    attacks (a Legion, Knights, Armor). An Artillery (10/1), a Cannon or a Catapult in a city counts its point of
    defence in the city's strength, but is nobody's guard: b716 s1 lost 9 of 18 cities held by Artillery alone (one
    of them sent there as the reserve), each read as guarded - no emergency guard bought, no guard built first."""
    stats = belief.stats(unit)
    if stats is None or belief.role(unit) is Role.DEFENDER:
        return True
    return 2 * stats.defense >= stats.attack


def guarded(belief: Belief, assignments: Mapping[int, Assignment], position: Position,
            reach: int = GUARD_EN_ROUTE) -> bool:
    """Whether a city has its guard: one inside, or one given its garrison and no more than `reach` tiles off
    (GUARD_EN_ROUTE; H188: GUARD_AT_GATE for a city at risk, bot.guard_reach). The one measure for the builds, the
    purchases and the allocator, which otherwise disagree about a guard on its way - and a city then builds or buys a
    guard the allocator has no place for."""
    if any(holds_city(belief, u) for u in belief.defenders_at(position)):
        return True
    # ... and one on its way only where it would hold the city once there: an Artillery given the city's reserve
    # place (H27) or its first place for want of anyone else is no guard (b716 s1)
    where = {u.id: u for u in belief.world.units}
    return any(a.task.kind is TaskKind.GARRISON and a.task.city == position and (x := where.get(a.unit_id)) is not None
               and belief.distance(x.position, position) <= reach and holds_city(belief, x)
               and gets_in(belief, x, position)
               for a in assignments.values())


def gets_in(belief: Belief, unit: Unit, city: Position) -> bool:
    """Whether `unit`, at most two steps from our `city`, has a way in that the zones of control allow as we see them
    (GAME.TXT @ZOC: no step from a tile next to a rival's unit straight to another such tile, but into a city or onto
    a tile a unit of ours holds). One step off: always - a city is entered whatever the zones. Two off: a free land
    tile between from which the city is a step, reached by an allowed step. The second machine's L67 (a Pikemen two
    tiles off beside two Legions next to the city, 8 sites): held out at half the sites for as long as the stack
    stood and a turn late at most others; two off and not beside the stack, in on time at 7 of 7."""
    d = belief.distance(unit.position, city)
    if d <= 1:
        return True
    allowed = belief.zone_step(unit)
    if allowed is None or d > 2:
        return True
    adjacent = belief.world.map.adjacent
    near_city = set(adjacent(city))
    occupied = belief.foreign_occupied
    for m in adjacent(unit.position):
        t = belief.tile(m)
        if m in near_city and t is not None and t.terrain.is_land and m not in occupied and allowed(unit.position, m):
            return True
    return False


def worker_clock(jobs: "Sequence[improvements.Job]", posture: float) -> float:
    """The discount a further worker's cost is reckoned at (program F1, pass 587): the one its jobs' worth is on - the
    jobs' discounts weighed by their value (improvements.city_land_discount: a safe city's 0.985), never steeper
    than the posture's. Revenue and cost on one clock."""
    weight = sum(max(0.0, j.value) for j in jobs)
    if weight <= 0:
        return posture
    return max(posture, sum(max(0.0, j.value) * j.discount for j in jobs) / weight)


def worker_citizen(size: int, discount: float, left: float = 1e9) -> float:
    """What the citizen a worker takes from a city of the realm's size costs, before the shields' weight: its yield
    until the city stands where it would have (citizen_worth: to its gate), and at least until it has grown the
    citizen back (regrow_worth) - a city at its gate grows a lost citizen back too, and was priced at nothing."""
    return max(citizen_worth(size, GROWS_UNTIL, discount, left=left), regrow_worth(size, discount, left=left))


def worker_build(belief: Belief, new: "improvements.Worker | None") -> float:
    """The shields the further worker's build takes (program F1, pass 587): an engineer where the forecast weighs one
    (it works twice as fast), else a settler; 0 where neither is known."""
    st = belief.knowledge.unit(UnitKey.ENGINEERS if new is not None and new.rate > 1 else UnitKey.SETTLERS)
    return float(st.cost) if st is not None else 0.0


def settler_food(government: Government | None) -> int:
    """What a settler eats from its home city each turn under the government (Civilopedia → Governments)."""
    rules = GOVERNMENT_RULES.get(government) if government is not None else None
    return rules.settler_food if rules is not None else 1


def opening(belief: Belief, cities: int = OPENING_CITIES) -> bool:
    """The opening: fewer than OPENING_CITIES cities. Every settler founds a city while a site is in reach, and
    the cities grow before they build (bot.arrange)."""
    return len(belief.world.cities) < cities


def quiet_start(belief: Belief) -> bool:
    """The first turns of the game with no foreign unit seen and nobody met yet: nobody to guard the capital against.
    A people met by its emissaries is somebody (b602: the Mongols' demand at t12 while Rome's guard scouted)."""
    return belief.turn < SCOUT_TURNS and not belief.sightings and not belief.world.powers and opening(belief)


BARE_RISK_TURNS = 20                  # turns the risk curve's chance of losing a city is read over (bare_exposure)
QUIET_MENACE = 0.3                    # the menace of nobody met: the unknown alone - barbarians from the huts our scout
                                      # opens and early raiders (b607: Rome and Babylon empty t2-18 at 0.2; seats empty
                                      # 15+ turns lost a city by t60 in 5.2 % against 1.3 %)


def bare_exposure(belief: Belief, stand: "defence.Standing", guard: float, turns: float) -> float:
    """What a city standing empty for `turns` more turns is expected to lose: what its first guard (`guard` points)
    takes off the risk curve, times its stake (the last cities' weight in it), over the share of BARE_RISK_TURNS it
    stands so - times the menace about: the most hostile power met (an aggressive neighbour's near war's), or the
    unknown's QUIET_MENACE where nobody is. An empty capital beside the Mongols risks the whole game (b602)."""
    if turns <= 0:
        return 0.0
    bare = stand.bare()
    cut = max(0.0, bare.risk() - bare.risk(guard))
    menace = max([QUIET_MENACE, *(belief.hostility(p.civ) for p in belief.world.powers)])
    if any(s.seen_turn >= belief.turn - 1 for s in belief.sightings):
        menace = max(menace, max(belief.hostility(s.owner) for s in belief.sightings if s.seen_turn >= belief.turn - 1))
    return cut * stand.at_stake * min(1.0, turns / BARE_RISK_TURNS) * menace


def short_exposure(stand: "defence.Standing", guard: float, turns: float) -> float:
    """What a city held, but short of what the evidence asks (stand.shortfall), is expected to lose in `turns` more
    turns of it: what one more guard (`guard` points) takes off the risk the evidence stands for (risk_seen: units
    seen, powers at war in reach, the blow they struck), times its stake, over the share of BARE_RISK_TURNS. 0 for a
    city with no evidence of danger: the fog's own pressure is no reason to put a settler off, or every guarded city
    would. b599 s1's Cumae, the last city, at 57 % risk with Greek Warriors a few tiles off, built and bought Settlers."""
    if turns <= 0 or stand.shortfall <= 0.0:
        return 0.0
    cut = max(0.0, stand.risk_seen() - stand.risk_seen(guard))
    return cut * stand.at_stake * min(1.0, turns / BARE_RISK_TURNS)


def expansion_premium(cities: int) -> float:
    """What founding a city is worth besides its site's own yield, as a factor on it: 1 + EXPANSION_PREMIUM in a realm of
    no city, falling evenly to 1 at EXPANSION_HORIZON cities. One gradient in place of the opening's thresholds: below
    five cities a settler might do nothing but found, from five a third of them was held back for work whatever the
    sites were worth - and a bench realm stood at five cities for eighty turns, its settlers building roads. A site
    good enough is founded on at thirty cities too: there the premium is gone and its own yield decides."""
    return 1.0 + EXPANSION_PREMIUM * max(0.0, 1.0 - cities / EXPANSION_HORIZON)


def city_value(per_turn: float, w: Weights, clock: "tuple[float, float] | None" = None) -> float:
    """A new city's present value from what its site adds per turn when grown: a young city yields a share of that
    (CITY_RAMP), from the turn it is founded on - the same scale (present value) as an improvement job's. `clock`:
    the discount and horizon it is reckoned on (site_clock: the land's around the site); None: the posture's
    discount over CITY_HORIZON."""
    discount, horizon = clock if clock is not None else (w.discount, float(CITY_HORIZON))
    return per_turn * w.expansion * CITY_RAMP * annuity(1.0, discount, start_in=1, horizon=horizon, left=w.turns_left)


def crowding_worth(per_turn: float, w: Weights, clock: "tuple[float, float] | None" = None) -> float:
    """What one more city costs the realm's contentment, now: `per_turn` (bot.crowding) from the turn it is founded, on the
    city's own clock (city_value) - in full from the first turn, for the count of cities is what makes it."""
    discount, horizon = clock if clock is not None else (w.discount, float(CITY_HORIZON))
    return annuity(per_turn, discount, start_in=1, horizon=horizon, left=w.turns_left)


def site_clock(belief: Belief, site: Position, land: "Mapping[Position, tuple[float, float]]") -> \
        "tuple[float, float] | None":
    """The clock a city founded at `site` is valued on: that of the land jobs of our nearest city on the site's
    continent that has any (`land`: a city → its jobs' discount and horizon, improvements.city_land_discount) - the
    same discount and horizon the job a settler would take instead is reckoned on. With the jobs at their city's
    LAND_SAFE 0.985 and the city at the posture's 0.93 a site of +22 a turn lost to a Change to Forest of 2 and the
    sites' settlers were never built (h613a s1 t360-401: 1 city founded against the original's 8). None: no such city
    (the posture's clock, city_value)."""
    here = belief.continent(site)
    near = [(belief.distance(p, site), p) for p in land if belief.continent(p) == here]
    if here is None or not near:
        return None
    return land[min(near)[1]]


def land_clocks(work: "Sequence[improvements.Job]") -> "dict[Position, tuple[float, float]]":
    """Each city's land clock for site_clock: the longest discount, and its horizon, of the jobs on its tiles."""
    out: dict[Position, tuple[float, float]] = {}
    for j in work:
        if j.city is not None and (j.city not in out or (j.discount, j.horizon) > out[j.city]):
            out[j.city] = (j.discount, j.horizon)
    return out


# H111 (a city founded at war priced for its first turns): a new city stands empty until its first guard comes, and a
# raider that finds it empty takes it without a fight (pass 563: 24 of 125 cities "fell, held by nobody" were founded
# 2-8 turns before and never guarded - b1158 s1 Londinium t236 -> t238 at "risk 88 %"). Simple constants (the user's
# "simple fix, then gather data"), refit from the "H111 founding risk" lines against the foundings taken.
FOUND_DANGER = 0.5                    # threat at a site (Belief.threat: hostile attackers seen in reach) below which
                                      # the first turns are not priced: half a warrior's worth is the fog's noise
FOUND_RATE = 0.05                     # the chance a turn, per point of threat, that an empty new city is taken
FOUND_OWN_GUARD = 10                  # turns a new city takes to build its own first guard (Warriors, 10 shields at 1)
FOUND_RATE_FIT = 0.01                 # H190: FOUND_RATE refit to the foundings taken - 231 sites founded within 5 turns
                                      # of a "founding risk" line at 10 % lost or more (b020-b057, the bench's runs):
                                      # forecast 0.28 on the mean, 8 lost within 10 turns (0.035; none of the 37 read at
                                      # 40 % or more). A fifth of the rate: the forecast then about twice the measured
                                      # loss, cautious within its spread of 8 events. Fitted beside AI peoples, so
                                      # for the AI's threat only: a player's keeps FOUND_RATE (`founding_rate`)
ESCORT_REACH = 6                      # moves from a site within which a guard of ours is an escort at hand
ESCORT_LATE = 1                       # turns an escort not yet sent counts as later than its walk (its first turn's
                                      # assignment)


@dataclass(frozen=True)
class FoundingRisk:
    """H111: a settler's site read for the new city's first turns - the hostile threat in reach of it, the turns it
    would stand empty before its first guard (an escort's walk beyond the settler's, else its own build), and the
    chance of losing it in them. `escort`: the guard walking to the site (0: none); `waits`: the settler holds a turn
    short of the site for it."""
    unit: int
    site: Position
    danger: float
    unguarded: float
    loss: float
    escort: int = 0
    waits: bool = False
    alone: float = 0.0                # the chance of losing it with no escort (its own build's FOUND_OWN_GUARD turns)
    # what the allocation made of an escort for it (H111; read why no guard walks): the settler's claim on the
    # site, the best PICKET offered for the site and the guard it was offered to, and what that guard took instead
    claim: float = 0.0
    offer: float | None = None        # None: no guard was offered the site
    offered: int = 0
    took: TaskKind | None = None
    took_value: float = 0.0
    reach: float | None = None        # H192: the fewest turns a walker at war needs to the site (inf: none within
                                      # REACH_MEASURED; read on both arms, decides only on the arm)
    front: float | None = None        # H192 rev 2: the turns empty before the front's base hazard runs (inf: no
                                      # city of a people bound by no treaty within EMPTY_WAR_NEAR; read on both arms)
    front_rate: float = 0.0           # H192 rev 3: the front's base hazard a turn there (empty_war_rate; both arms)
    barbarians: float = 0.0           # H192 rev 4: ... of which the barbarians' (barbarian_rate; both arms)
    seen: float = 0.0                 # H192 rev 5: the barbarian bands seen near (barbarians_seen, 0-1; both arms)


def founding_loss(danger: float, unguarded: float, rate: float = FOUND_RATE) -> float:
    """H111: the chance a city founded where `danger` bears is lost in the `unguarded` turns before its first guard
    stands in it - each turn a raider in reach takes it at `rate` (FOUND_RATE; H190's arm FOUND_RATE_FIT) per point of
    threat. Nothing below FOUND_DANGER."""
    if danger < FOUND_DANGER or unguarded <= 0:
        return 0.0
    return 1.0 - math.exp(-rate * danger * unguarded)


def founding_rate(terms: Iterable[tuple[Opponent, float]], rate: float = FOUND_RATE) -> float:
    """H190: the founding risk's rate a turn per point of threat at a site whose threat is `terms` (each source's ruler
    and its share of the threat): `rate` (FOUND_RATE_FIT on the arm) for the threat the game's AI brings - fitted on
    foundings taken almost all beside AI peoples - but FOUND_RATE, the generic cautious one, for a player's (a person
    or a bot; the user's ruling: the AI is the special case). The mean of the two weighted by threat; `rate` where
    there is none."""
    total = player = 0.0
    for ruler, value in terms:
        total += value
        if ruler is Opponent.PLAYER:
            player += value
    if total <= 0.0 or rate == FOUND_RATE:
        return rate
    return (rate * (total - player) + FOUND_RATE * player) / total


def site_found_rate(belief: Belief, site: Position, rate: float = FOUND_RATE) -> float:
    """H190: the founding risk's rate at `site` by who brings its threat (`founding_rate` over Belief.threat_terms,
    each sighting's owner read by Belief.ruler)."""
    if rate == FOUND_RATE:
        return rate
    return founding_rate(((belief.ruler(s.owner), v) for s, v in belief.threat_terms(site)), rate)


def escort_waits(danger: float, gap: float, discount: float, rate: float = FOUND_RATE) -> bool:
    """H111: whether a settler `gap` turns ahead of its escort does better holding for it than founding at once -
    the city founded later (discount ** gap) against the chance of losing it empty in the gap."""
    return gap > 0 and discount ** gap > 1.0 - founding_loss(danger, gap, rate)


# H192 (the founding hazard by reach; the second machine's L64, 360 unescorted foundings at King and Emperor): at war,
# every empty new city with an attacker within 4 tiles was lost - 216 of 216 - on the turn the nearest attacker's walk
# reached it (~ceil(path cost / moves); 3-6 turns for 1-move units at 3-4 tiles over rough terrain); under peace or a
# cease-fire none was taken in turns 1-5 (the aggressive Japanese took some from turn 6, the Mongols none)
REACH_MEASURED = 6                    # turns of walk within which the step holds: the lab's slowest loss came at t6;
                                      # beyond it the unit is priced as today (its threat term), not as certain
TREATY_GRACE = 5                      # turns after founding in which an AI bound by a treaty took no empty city
# H192 rev 2 (the second machine's L64 add-on, 90 empty cities at war 3 tiles from an enemy city, the near walkers
# cleared): 56 of 90 fell within 12 turns even with no enemy within 5 tiles, on turns 3-12 (mostly 4-7) - half of them
# to units never seen near the city (a Catapult from beyond 9 tiles, a garrison's sortie) rather than the walker placed.
# The walk's step covers the attackers seen; beside it an empty city near a people at war bears a base hazard
EMPTY_WAR_NEAR = 12                   # tiles from a known city of a people bound by no treaty within which a site is
                                      # at the front (the hazard by distance, EMPTY_WAR_BY_DISTANCE, to its end)
EMPTY_WAR_SAFE = 2                    # turns empty after founding before the base hazard runs (the lab's first loss: t3)
EMPTY_WAR_RATE = 0.040                # the AI's base hazard a turn empty beyond EMPTY_WAR_SAFE at the front's nearest
                                      # (L70 corrected: 0.040 at 3 tiles, the barbarians apart); the walkers seen are the step
# H192 rev 4 (the second machine's L70 corrected, empty cities at war, 8 reps x 12 turns a site, the near units
# cleared; its follow-up at 10-12 tiles): many takers were barbarians. The AI civilizations' own hazard a turn empty
# over turns 3-12, barbarian captures left out, by the tiles to the nearest enemy city - ~0.040 at 3, ~0.028 at 6-7,
# ~0.007 at 8, ~0.010 at 10-12 (few events). Read between the points: the fall from 7 to 8 drawn over two tiles (the
# cautious side of the 8-tile reading), flat out to EMPTY_WAR_NEAR, none beyond for the AI
EMPTY_WAR_BY_DISTANCE = ((3, 0.040), (7, 0.028), (9, 0.009), (EMPTY_WAR_NEAR, 0.009))
# A player's city (a person or a bot - the generic cautious reading; the lab measured the AI) keeps rev 3's reading,
# the barbarians' captures counted in: ~0.075 at 3, ~0.056 at 6, ~0.032 at 8, 0.016 at 10, EMPTY_WAR_FLOOR out to
# EMPTY_WAR_NEAR_PLAYER
EMPTY_WAR_PLAYER_BY_DISTANCE = ((3, 0.075), (6, 0.056), (8, 0.032), (10, 0.016))
EMPTY_WAR_FLOOR = 0.016               # a player's city: the least hazard a turn within EMPTY_WAR_NEAR_PLAYER
EMPTY_WAR_NEAR_PLAYER = 12            # tiles within which a player's city bears the floor (beyond the lab's reach)
# The barbarians' own part (H192 rev 5; the second machine's L74, empty cities at war 8-12 tiles from the nearest
# enemy city, 32 reps a level over 12 turns, the save's barbarian bands kept or removed at load). With none on the map
# the hazard a turn empty is about flat over the game's barbarian activity: none under Villages Only, ~0.012 / 0.016 /
# 0.011 under Roving Bands / Restless Tribes / Raging Hordes - more bands spawn at the higher levels, but they take no
# more of the empty cities 8-12 tiles off. So a flat base wherever the level lets bands rise (the level as World ->
# Civilization Score shows it, "Barbarians: (25 x level - 50)"; before the page is read, the base - cautious).
# Rev 6 (L82, the independent-reps redo of L74 / L81, 320 reps): the flat base stands (bands removed: L0 0, L1-L3
# 0.012-0.019); a band seen is all-or-nothing and close in - one beside an empty city takes it on its first move
# every time, at 2-4 tiles about 1 in 30 over 12 turns, at 7-12 tiles nothing beyond the base (rev 5's 0.016 a turn
# for a band seen within 12 tiles is dropped). Under Villages Only the base is 0.012 where bands exist on the map (far
# from any band seen: those unseen) and 0 only in a world without bands - which a player knows only by having seen
# barbarians or not (the level setting does not say: huts release bands under Villages Only too)
BARBARIAN_BASE = 0.013                # a turn empty where the level lets bands rise (L74, L82: L1-L3)
BARBARIAN_VILLAGES = 0.012            # ... under Villages Only once the player has met barbarians (L82: 0.012)
# Rev 7 (L88 b, 80 reps of a band at exactly d tiles from an empty city, and L82's natural bands re-read by the
# nearest band): a band takes the empty city on the turn it arrives - at 1 tile the next turn (64/64), at 2 tiles with
# 1-move units 4 % the next turn and 90 % by the second, with 2-move units (Knights / Crusaders and a Leader) 69/88 the
# next, at 3 tiles with 1-move units 80 % by the third. Barbarian ships never took one. A lone unit seen 2 tiles off
# (a Knights or a Legion with no Leader) was a straggler, not the band heading in - L82's seen-only 2-tile bin read
# 1/31. So a band within BAND_NEAR is the walk's step at its own pace (its slowest land attacker's moves, the Leader
# apart), a lone attacker only beside the site, a ship never
BARBARIAN_NEAR = 1                    # tiles within which a lone barbarian attacker (a straggler) is the walk's step
BAND_NEAR = 3                         # tiles within which a barbarian band seen is the walk's step (L88 b: d = 1-3)
BARBARIAN_SEEN_NEAR = 12              # tiles within which the bands seen are logged (rev 5's reading, now diagnostic)


def _by_distance(points: tuple[tuple[int, float], ...], tiles: int) -> float:
    """`points` (tiles, rate) read linearly between them, flat inside the first; 0 beyond the last."""
    (d0, r0) = points[0]
    if tiles <= d0:
        return r0
    for (d1, r1) in points[1:]:
        if tiles <= d1:
            return r0 + (r1 - r0) * (tiles - d0) / (d1 - d0)
        d0, r0 = d1, r1
    return 0.0


def empty_war_rate(tiles: int, player: bool = False) -> float:
    """H192 rev 4: the base hazard a turn an empty city bears at `tiles` from the nearest known city of a people bound
    by no treaty, the barbarians' part apart (`barbarian_rate`): the AI's by L70 corrected (EMPTY_WAR_BY_DISTANCE, 0
    beyond EMPTY_WAR_NEAR); a `player`'s by the cautious EMPTY_WAR_PLAYER_BY_DISTANCE, EMPTY_WAR_FLOOR at least out
    to EMPTY_WAR_NEAR_PLAYER."""
    if not player:
        return _by_distance(EMPTY_WAR_BY_DISTANCE, tiles) if tiles <= EMPTY_WAR_NEAR else 0.0
    floor = EMPTY_WAR_FLOOR if tiles <= EMPTY_WAR_NEAR_PLAYER else 0.0
    return max(floor, _by_distance(EMPTY_WAR_PLAYER_BY_DISTANCE, tiles))


def barbarian_rate(level: int | None, met: bool = True) -> float:
    """H192 rev 6: the barbarians' base hazard a turn an empty new city bears anywhere, by the game's barbarian
    activity (0 Villages Only .. 3 Raging Hordes, as World -> Civilization Score shows it; None: not read yet) - flat
    wherever bands can rise (L74, L82); under Villages Only BARBARIAN_VILLAGES once the player has `met` barbarians
    (seen a unit of theirs: bands exist on the map), none before. A band seen near is the walk's step (site_reach,
    barbarian_bands)."""
    if level is not None and level <= 0:
        return BARBARIAN_VILLAGES if met else 0.0
    return BARBARIAN_BASE


def barbarians_seen(belief: Belief, site: Position) -> float:
    """H192 rev 5 (diagnostic since rev 6: logged, priced at nothing): how much of a barbarian band the player has
    seen lately near `site` - the barbarian attackers
    remembered within BARBARIAN_SEEN_NEAR tiles (ground units on the site's land or land not yet joined to it; ships
    anywhere in reach: a landing), each faded FORCE_FADE a turn since it was seen, at most 1 (a band seen counts once:
    L74 read its bands' presence, not their number). Parity: only the units the player saw."""
    land = belief.continent(site)
    seen = 0.0
    for s in belief.sightings:
        if s.owner != BARBARIANS or belief.distance(s.position, site) > BARBARIAN_SEEN_NEAR:
            continue
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT):
            continue
        if stats.domain is Domain.GROUND:
            there = belief.continent(s.position)
            if land is not None and there is not None and there != land:
                continue
        seen += FORCE_FADE ** max(0, belief.turn - s.seen_turn)
    return min(1.0, seen)


def barbarian_bands(belief: Belief, site: Position, fresh: int = 1) -> dict[Sighting, int]:
    """H192 rev 7: the barbarian land attackers seen within `fresh` turns and BAND_NEAR tiles of `site` that are a
    band's, each with the band's pace - its slowest land attacker's moves (L88 b: a band takes an empty city on the
    turn it arrives). Attackers seen within a tile of each other are one group; a group is a band where the map showed
    a Barbarian Leader with it (a barbarian land unit of no attack, within a tile of it: the barbarians build no
    settlers, caravans or explorers), two or more attackers, or the doubled shield of a stack on one of them - all of it drawn on the map. A lone attacker with
    none of these is a straggler (L88 b: the lone Knights or Legion 2 tiles off was not the band heading in)."""
    attackers: list[tuple[Sighting, int]] = []
    leaders: list[Position] = []
    for s in belief.sightings:
        if (s.owner != BARBARIANS or belief.turn - s.seen_turn > fresh
                or belief.distance(s.position, site) > BAND_NEAR + 1):
            continue
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.domain is not Domain.GROUND:
            continue
        if stats.attack == 0:
            leaders.append(s.position)
            continue
        attackers.append((s, max(1, stats.moves)))
    groups: list[list[tuple[Sighting, int]]] = []
    for a in attackers:
        joined = [g for g in groups if any(belief.distance(a[0].position, b[0].position) <= 1 for b in g)]
        merged = [a] + [m for g in joined for m in g]
        groups = [g for g in groups if g not in joined] + [merged]
    out: dict[Sighting, int] = {}
    for g in groups:
        band = (len(g) >= 2 or any(s.stacked for s, _ in g)
                or any(belief.distance(s.position, p) <= 1 for s, _ in g for p in leaders))
        if not band:
            continue
        pace = min(m for _, m in g)
        out.update({s: pace for s, _ in g if belief.distance(s.position, site) <= BAND_NEAR})
    return out


@dataclass(frozen=True)
class SiteReach:
    """H192: a site read for the founding hazard by reach - `war`: the fewest turns until a hostile attacker seen
    lately and bound by no treaty can walk onto it (inf: none within REACH_MEASURED); `free`: the threat priced as
    today over every empty turn (aged or fogged sightings, ships, units beyond the measured walk, a player's units
    under a treaty, and the walkers themselves when the guard comes first); `bound`: the threat of the game's AI's
    units under a treaty, priced as today only past TREATY_GRACE turns empty (its hostility already weighs the
    treaty's chance of breaking: Belief._treaty_hostility); `front` (rev 2): the turns empty after which the base
    hazard of a site near a known city of a people bound by no treaty runs (EMPTY_WAR_SAFE; a player's under a treaty
    after TREATY_GRACE, the generic cautious reading; inf: no such city within EMPTY_WAR_NEAR); `front_rate` (rev 3):
    that hazard a turn by the tiles to the nearest such city (empty_war_rate) - with rev 4 the barbarians' part
    (`barbarians`) added, which runs from EMPTY_WAR_SAFE anywhere: the base by the level (barbarian_rate); `seen`
    (0-1) the bands seen within BARBARIAN_SEEN_NEAR, logged only (rev 6)."""
    war: float = float("inf")
    free: float = 0.0
    bound: float = 0.0
    front: float = float("inf")
    front_rate: float = 0.0
    barbarians: float = 0.0
    seen: float = 0.0

    @property
    def danger(self) -> float:
        return self.free + self.bound


def site_reach(belief: Belief, site: Position, turns: int = REACH_MEASURED, barbarians: float = 0.0) -> SiteReach:
    """H192: SiteReach for `site` from what the bot has seen (Belief.walkers_in_reach, Belief.threat_terms). The step
    is the same for a player's units at war as for the AI's (the cautious default); only the AI's treaty grace is
    the AI's own rule (L64). `barbarians` (rev 4): the barbarians' base hazard a turn (barbarian_rate), on every site.
    Rev 6 (L82): a barbarian attacker farther off than it is a walker at war adds nothing beyond the base, neither the
    step nor today's threat term. Rev 7 (L88 b): a band (barbarian_bands) is a walker within BAND_NEAR tiles at its
    slowest attacker's pace, a lone attacker only within BARBARIAN_NEAR, a barbarian ship never."""
    bands = barbarian_bands(belief, site)

    def far_band(s: Sighting) -> bool:
        if s.owner != BARBARIANS:
            return False
        stats = belief.knowledge.unit(s.kind)
        if stats is None or stats.domain is not Domain.GROUND:
            return True
        return belief.distance(s.position, site) > (BAND_NEAR if s in bands else BARBARIAN_NEAR)
    walks = belief.walkers_in_reach(site, turns, moves=bands)
    war = min((float(k) for s, k, bound in walks if not bound and not far_band(s)), default=float("inf"))
    free = bound_ai = 0.0
    for s, v in belief.threat_terms(site):
        if far_band(s):
            continue
        if belief.under_treaty(s.owner) and belief.ruler(s.owner) is Opponent.AI:
            bound_ai += v
        else:
            free += v
    front, front_rate = front_hazard(belief, site)
    seen = barbarians_seen(belief, site)
    if barbarians > 0.0:
        # the barbarians' part runs from EMPTY_WAR_SAFE wherever the site lies; a player's grace (TREATY_GRACE) keeps
        # its own start only where the barbarians bear nothing
        front, front_rate = min(front, float(EMPTY_WAR_SAFE)), front_rate + barbarians
    return SiteReach(war, free, bound_ai, front, front_rate, barbarians, seen)


def front_hazard(belief: Belief, site: Position) -> tuple[float, float]:
    """H192 rev 2 / 3: the turns an empty city on `site` stands before the base hazard of the front runs, and that
    hazard a turn - EMPTY_WAR_SAFE where a known city of a people hostile to us and bound by no treaty (at war, or no
    treaty at all; the barbarians) lies within reach on the site's land (or land not yet joined to it in what we have
    seen), at empty_war_rate of the nearest such city's tiles (rev 3, L70); a player's under a treaty from
    TREATY_GRACE (the AI under a treaty took none in the lab: its threat is the treaty's term); (inf, 0) where none.
    Where both kinds stand near, the early start with the higher of the two rates (cautious). Every input is a city
    on the map and the treaties the Foreign Minister shows."""
    land = belief.continent(site)
    war_rate = grace_rate = 0.0
    for c in belief.world.known_cities:
        tiles = belief.distance(c.position, site)
        if tiles > EMPTY_WAR_NEAR_PLAYER or belief.hostility(c.owner) <= 0.0:
            continue
        there = belief.continent(c.position)
        if land is not None and there is not None and there != land:
            continue
        player = belief.ruler(c.owner) is Opponent.PLAYER
        rate = empty_war_rate(tiles, player)
        if rate <= 0.0:
            continue
        if not belief.under_treaty(c.owner):
            war_rate = max(war_rate, rate)
        elif player:
            grace_rate = max(grace_rate, rate)
    if war_rate > 0.0:
        return float(EMPTY_WAR_SAFE), max(war_rate, grace_rate)
    if grace_rate > 0.0:
        return float(TREATY_GRACE), grace_rate
    return float("inf"), 0.0


def city_worth(size: int) -> float:
    return 20.0 + 8.0 * size


def land_explore_worth(belief: Belief, w: Weights, target: Position, dedicated: bool) -> float:
    """What walking to the land frontier at `target` is worth before the walk: EXPLORE_WORTH by the land expected to be
    revealed there (Belief.unknown_land_near), tripled in the opening, doubled for a unit that explores for good
    (`dedicated`: an Explorer, an agent sent out) over a guard that will be wanted back."""
    early = 3.0 if belief.turn < EARLY_TURNS else 1.0
    promise = min(2.0, 0.25 + belief.unknown_land_near(target) / 6)   # land expected to be revealed
    return EXPLORE_WORTH * w.expansion * early * promise * (2.0 if dedicated else 1.0)


@dataclass(frozen=True)
class Hidden:
    """What the land not yet seen is taken to hold, by what the realm already prices (allocate, H132): the city sites
    its settlers are short of, each at a site yet to come (SETTLER_WAIT by the premium beyond one, the settler's own
    wait); the peoples not met, each at a meeting (CONTACT_WORTH) and, to an agent, the embassy it can then walk in
    for (EMBASSY_ANY_WORTH); the search for the rivals' cities (`finding`, the ships' own). `land`: the land expected
    among the map's unexplored tiles (the terrain model's share), over which the peoples are as likely anywhere."""
    site: float
    sites: float
    peoples: float
    embassies: float
    land: float


@dataclass(frozen=True)
class Scout:
    """An open frontier no explorer is at, for a unit built to explore for good: where, the land expected within
    campaign.SEARCH_SIGHT of it, the tiles from the city that would build for it, and what the walk there is worth
    for the map alone (`land_explore_worth`, an Explorer's)."""
    spot: Position
    opened: float
    tiles: int
    plain: float


def explore_worth(opened: float, hidden: Hidden, w: Weights, moves: int, agent: bool, brake: float = 0.0) -> float:
    """What a unit that explores for good (an Explorer, an agent) is worth sent to a frontier with `opened` land
    expected within campaign.SEARCH_SIGHT of it, before the walk and beside the map's own worth
    (`land_explore_worth`), by what the hidden land holds (`Hidden`). The sites the settlers are short of: those in
    the land it opens there and as it walks on - each tile forward a new row of that window, `moves` a turn over
    WATCH_HORIZON, the turns an agent's standing is valued over. The peoples not met, with their embassies for an
    agent, and the rivals' search: the whole of them by `brake` (`agent_brake`: 1 for the realm's first scout, less
    for each one it has already, nothing from the number it has use for) where the frontier has a city's land behind it (TILES_PER_SITE, less in
    proportion) - not knowing who is out there is the realm's state, not one window's, and the first units sent out
    are the ones that end it (the user, 2026-12-02) - and never less than the share of all the hidden land the unit
    opens itself. Nothing where the map is known; no bonus beside."""
    if hidden.land <= 0.0 or opened <= 0.0:
        return 0.0
    row = opened * moves / (2 * campaign_mod.SEARCH_SIGHT + 1)
    land = min(hidden.land, opened + annuity(row, w.discount, 0.0, WATCH_HORIZON))
    found = hidden.peoples + (hidden.embassies if agent else 0.0)
    share = max(land / hidden.land, brake * min(1.0, opened / TILES_PER_SITE))
    return min(land / TILES_PER_SITE, hidden.sites) * hidden.site + share * found


def overseas_frontiers(frontiers: "Mapping[int, Sequence[Position]]", worth: "Callable[[Position], float]",
                       flees: "Callable[[Position], bool]",
                       bound: "Collection[Position]" = ()) -> tuple[tuple[Position, float], ...]:
    """The ferry lift's targets for a unit that explores for good (H132): on each land of `frontiers` (its open
    frontier tiles), the tile worth most to it (`worth`, the allocator's offer there before the walk) that it would
    not flee from, where worth anything; one a land - the lift sets it down there and the land's own frontiers are
    offered to it from then on. The most worth first. And the tiles a scout is on its way to by ship (`bound`), each at
    its own worth while it is open: read by the land's best tile alone, a ferry's target was worth nothing the turn
    another tile of that land came to be worth a little more, a hundred tiles off or not (b197 s1 t108: (151,1) for
    (50,0), and the ferry ended)."""
    out: list[tuple[Position, float]] = []
    for land in sorted(frontiers):
        for p in sorted(frontiers[land], key=lambda q: (-worth(q), q)):
            v = worth(p)
            if v <= 0.0:
                break
            if not flees(p):
                out.append((p, v))
                break
    best = {p for p, _ in out}
    out += [(p, v) for tiles in frontiers.values() for p in tiles if p in bound and p not in best
            if (v := worth(p)) > 0.0 and not flees(p)]
    return tuple(sorted(out, key=lambda pv: (-pv[1], pv[0])))


def _on(by_continent: Mapping[int, float], belief: Belief, at: Position) -> float:
    """The value `by_continent` holds for the continent `at` lies on (0 at sea or where it holds none)."""
    land = belief.continent(at)
    return by_continent.get(land, 0.0) if land is not None else 0.0


def agents_wanted(cities: int, map_tiles: int) -> float:
    """The scale of the brake on agents (H132): the Diplomats and Spies a realm has use for - one for every
    OPTION_PER_CITIES cities of ours and one for every AGENT_MAP_TILES tiles of the map. Not a cap on what is
    kept: what one more is worth falls against it (`agent_brake`), and those there are share it (`agent_share`)."""
    return cities / OPTION_PER_CITIES + map_tiles / AGENT_MAP_TILES


def agent_brake(have: int, wanted: float) -> float:
    """What one more agent adds of the worth that is the realm's and not an errand's own - what it may do later, what
    the unknown holds for the one sent to open it - when the realm has `have` already, in service and in production
    (H132, the user 2026-12-02: "reduced in proportion to the number of Diplomats/Spies we already have, scaled by
    the size of the map and the number of cities in the realm"): whole for the first, less in proportion for each
    one there is, nothing from the number the realm has use for (`agents_wanted`) - so the first scouts carry the
    whole of what is hidden and nobody builds agents without end."""
    if wanted <= 0.0:
        return 0.0
    return max(0.0, 1.0 - max(0, have) / wanted)


def agent_share(rank: int, wanted: float) -> float:
    """The share of the option an agent in service holds (H132), the `rank`-th by age from 0: whole while they are no
    more than the realm has use for (`agents_wanted`); beyond that the uses there are go round the agents there are,
    each one's share falling as their number grows. An agent costs nothing to keep, so one is broken up only where
    that share is worth less than its shields - well beyond the scale, the youngest first - and never for a count
    that crossed a line: b600's Spies were all retired above the realm's number and all kept again below it."""
    if wanted <= 0.0:
        return 0.0
    return min(1.0, wanted / (rank + 1))


def opportunity(belief: Belief, city: City) -> float:
    """How much more an agent at hand is worth standing in this city of ours than anywhere (H132): the hostility of
    the foreign cities it could walk to within WATCH_REACH - a people at war counts whole, one under a treaty by what
    the treaty leaves (Belief.hostility) - 1 at most. The option itself (`agent_option`) every agent carries wherever
    it stands while another people is in the game; beside a rival it is worth that much again."""
    here = belief.continent(city.position)
    near = sum(belief.hostility(k.owner) for k in belief.world.known_cities
               if k.owner != belief.my_civ and belief.continent(k.position) == here
               and belief.distance(k.position, city.position) <= WATCH_REACH)
    return min(1.0, near)


def foil_share(kind: UnitType) -> float:
    """The share of the thefts in its city an agent of ours foils (FOIL_SPY, FOIL_DIPLOMAT)."""
    return FOIL_SPY if kind.key is UnitKey.SPY else FOIL_DIPLOMAT


def watch_share(kind: UnitType) -> float:
    """The share of what its city stands to lose to foreign agents (watch_worth's stake) that an agent of ours
    inside stops: the thefts it foils (`foil_share`) of the theft's part of the stake (WATCH_THEFT) - sabotage and a
    revolt bought go through whoever stands inside (measured: game-internals, "Counter-espionage")."""
    return foil_share(kind) * WATCH_THEFT


STANDING_BY = frozenset({TaskKind.WATCH, TaskKind.COVER, TaskKind.HOLD, TaskKind.RETIRE})   # the tasks of an agent at
                                     # hand: free for a frontier or an errand the turn one is in its reach


AGENT_UPKEEP = 0                       # shields a Diplomat, a Spy or a Caravan costs its home city a turn: none - the city
                                     # window's Units Supported shows no shield under it, under a democracy too (game-internals)
FREE_ROLES = frozenset({Role.DIPLOMAT, Role.TRADER})


def free_unit(knowledge: Knowledge | None, item: object) -> bool:
    """Whether a build is a unit that costs its city no upkeep (FREE_ROLES)."""
    return knowledge is not None and isinstance(item, UnitType) and item in knowledge.units \
        and knowledge.role(item) in FREE_ROLES


def agent_option(w: Weights) -> float:
    """What an agent at hand is worth for what it may do later (WATCH_OPTION a turn over WATCH_HORIZON)."""
    return annuity(WATCH_OPTION * w.security, w.discount, 0.0, WATCH_HORIZON)


def watch_worth(belief: Belief, city: City, w: Weights, option: bool, spied: float = 0.0) -> float:
    """What an agent standing in our city is worth a turn: the espionage it stops there - the foreign agents seen
    about (faded, by their people's hostility, nearer counting more) and the hostile cities in reach, times what the
    city stands to lose (WATCH_STAKE a citizen) - and, where `option` (the realm keeps no more than option_agents),
    what one at hand may do later (WATCH_OPTION). The user's account (2026-10-12): an agent's worth is every turn, not only on
    the turn it acts. `spied`: the threat the espionage against us adds (bot.spied: the notices of it, SPIED_CITY and
    SPIED_REALM an act, faded) - the cities agents have been at are watched the more."""
    threat = spied
    for s in belief.sightings:
        if belief.knowledge.role(s.kind) is not Role.DIPLOMAT:
            continue
        d = belief.distance(s.position, city.position)
        if d <= WATCH_REACH:
            threat += belief.hostility(s.owner) * FORCE_FADE ** (belief.turn - s.seen_turn) / (1.0 + d / 4.0)
    threat += sum(WATCH_NEIGHBOUR * belief.hostility(k.owner) for k in belief.world.known_cities
                  if belief.distance(k.position, city.position) <= WATCH_REACH)
    per_turn = min(1.0, threat) * WATCH_STAKE * city.size * w.security
    if option:
        per_turn += WATCH_OPTION * w.security
    return annuity(per_turn, w.discount, 0.0, WATCH_HORIZON)


def agent_watches(belief: Belief, w: Weights, wanted: Mapping[Position, float]) -> dict[Position, float]:
    """What an agent built in each city of ours would be kept for (the build's `Needs.watch`): the best of the
    watches and covers nobody stands (`wanted`, by tile, with the option where the realm is short of its number)
    that it can walk to - on the city's own landmass, discounted by the walk at the slowest agent's moves - exactly
    the allocator's offer to the one that comes out; a city where that is no more than an agent kept (AGENT_KEPT)
    builds none. b648 s1 built a Spy a turn in Gordion for the realm's best watch, worth 76 somewhere it could not
    reach, and retired each as it came out (value 20): the need was the realm's, the offers the agent's own."""
    moves = min((s.moves for s in belief.knowledge.units.values() if s.role is Role.DIPLOMAT), default=1)
    out: dict[Position, float] = {}
    for c in belief.world.cities:
        here = belief.continent(c.position)
        best = max((v * w.discount ** (belief.distance(c.position, p) / max(1, moves)) for p, v in wanted.items()
                    if here is not None and belief.continent(p) == here), default=0.0)
        if best > AGENT_KEPT:
            out[c.position] = best
    return out


def cover_worths(belief: Belief, w: Weights, spied_realm: float = 0.0) -> dict[Position, float]:
    """What an agent standing with each lone unit of ours in the open is worth (TaskKind.COVER): a foreign Diplomat or
    Spy can bribe a unit that stands alone outside a city, but not one in a stack - so an agent on the tile (one
    that costs no upkeep, and passes the zones of control on its way) takes the bribe off the table - none is on it
    under a democracy, whose units are immune (the Civilopedia's Democracy). The threat is the
    hostile agents seen about (faded, by their people's hostility, nearer counting more, as watch_worth's) plus the
    bribes and thefts against the realm of late (`spied_realm`), times BRIBE_SHARE a turn, times what the unit is
    worth bribed (BRIBE_LOSS its shields), over COVER_HORIZON. One reckoning for the allocator's offers and the
    build's `Needs.watch`. A tile counts as lone with one unit of ours on it besides agents, so a covered unit stays
    worth its cover."""
    out: dict[Position, float] = {}
    if belief.government is Government.DEMOCRACY:
        return out                                     # (the game's rule: a democracy's units are not bribed)
    agents = [s for s in belief.sightings if belief.knowledge.role(s.kind) is Role.DIPLOMAT
              and s.owner != belief.my_civ and belief.hostility(s.owner) > 0.0]
    if not agents and spied_realm <= 0.0:
        return out
    tiles: dict[Position, list[Unit]] = {}
    for u in belief.world.units:
        if belief.role(u) is not Role.DIPLOMAT:
            tiles.setdefault(u.position, []).append(u)
    for at, units in tiles.items():
        if len(units) != 1 or belief.my_city_at(at) is not None or belief.continent(at) is None:
            continue                                   # stacks, cities and the sea: nothing to bribe there
        kind = units[0].kind
        if kind.domain is not Domain.GROUND:
            continue
        threat = spied_realm
        for a in agents:
            d = belief.distance(a.position, at)
            if d <= WATCH_REACH:
                threat += belief.hostility(a.owner) * FORCE_FADE ** (belief.turn - a.seen_turn) / (1.0 + d / 4.0)
        if threat <= 0.0:
            continue
        per_turn = min(1.0, threat) * BRIBE_SHARE * BRIBE_LOSS * kind.cost * w.shields
        out[at] = annuity(per_turn, w.discount, 0.0, COVER_HORIZON)
    return out


def bribe_budget(treasury: int) -> float:
    """The gold a city's revolt may cost: SUBVERT_SHARE of the treasury above GOLD_RESERVE - the one bound for the
    cities counted buyable (buyable_cities) and for the price the game names when the agent is in (bot._subvert), so
    no agent is sent to a city it will decline."""
    return max(0.0, (treasury - GOLD_RESERVE) * SUBVERT_SHARE)


def agent_buys(belief: Belief, w: Weights, buyable: "Sequence[tuple[KnownCity, float]]", treasury: int,
               targeted: "Collection[Position]", holds: "Mapping[int, float] | None" = None,
               betrayal: "Mapping[int, float] | None" = None) -> dict[Position, float]:
    """What an agent built in each city of ours to buy a foreign city would be kept for (the build's `Needs.buy`):
    the best of the cities buyable (buyable_cities) that no agent is walking to (`targeted`, the SUBVERT tasks out)
    and that it can walk to - on the city's own landmass, discounted by the walk at the slowest agent's moves - net
    of the bribe's gold at the weights' price of gold: the allocator's offer to the one that comes out, less what the
    purchase costs. A city where that is no more than an agent kept (AGENT_KEPT) builds none. b649 s1 bought 48
    Diplomats in 40 turns "to buy a foreign city" in three cities on its home continent for eight Viking cities on
    another, where it held one city: none was ever offered the city (its landmass was not theirs), and the need, the
    realm's, never fell. `betrayal` (H140): a treaty partner's expected reaction, charged against a purchase from it."""
    moves = min((s.moves for s in belief.knowledge.units.values() if s.role is Role.DIPLOMAT), default=1)
    wanted = [(k, price) for k, price in buyable if k.position not in targeted]
    out: dict[Position, float] = {}
    for c in belief.world.cities:
        here = belief.continent(c.position)
        best = max((buy_worth(belief, k, (holds or {}).get(k.owner, 1.0)) * w.expansion
                    * w.discount ** (belief.distance(c.position, k.position) / max(1, moves))
                    - price * w.gold
                    - (betrayal or {}).get(k.owner, 0.0)
                    for k, price in wanted if here is not None and belief.continent(k.position) == here), default=0.0)
        if best > AGENT_KEPT:
            out[c.position] = best
    return out


def buy_worth(belief: Belief, city: KnownCity, hold: float) -> float:
    """What buying the city is worth, before the walk and its gold (decision 19): what taking it is worth - the
    campaigns' own worth of a city taken (campaign.target_value: its yield and its owner's loss, the sack, the relief,
    its keeping under the pressure it will sit under) - at the chance it is held (`hold`, bot.hold_chance: the
    owner's whole might and the other fronts', war.front_hold). The callers charge the bribe at the gold weight. It
    replaces SUBVERT_WORTH 3 x (1 + RIVAL_LOSS) x a cheapness factor up to 3 x city_worth: 6-18 times a city's worth
    with no derivation (e765a8c6)."""
    return campaign_mod.target_value(belief, city) * max(0.0, min(1.0, hold))


@dataclass(frozen=True)
class Crossing:
    """What a campaign's crossing from home to a city costs its force: the share of its riders lost at sea (`lost`:
    1 - berserk.crossing_keep) and its turns at sea (`turns`)."""
    lost: float
    turns: float


@dataclass(frozen=True)
class Foothold:
    """What a city bought across the sea is worth as a beachhead (decisions 18 and 19): the city itself (`own`: what
    taking it is worth, bot.worth_of - the same worth a war ferry's target counts) and the crossings it spares the
    campaigns we would run from it (`saved`, beachhead_worth), both at its chance to hold (`hold`); less the bribe at
    the gold weight (`gold`) and the guards it needs (`guards`: their shields and upkeep over CITY_HORIZON). `near`:
    the foreign cities within FOOTHOLD_REACH on its continent; `counted`: those within our campaign capacity."""
    own: float
    saved: float
    near: int
    hold: float = 1.0
    gold: float = 0.0
    guards: float = 0.0
    counted: int = 0

    @property
    def worth(self) -> float:
        return self.hold * (self.own + self.saved) - self.gold - self.guards


def foothold_guards(belief: Belief, at: Position) -> int:
    """The guards a city bought at `at` needs: one per blow the pressure on it can deal (garrison_slots' `facing`:
    defence.COVER a point of pressure, defence.war_pressure without the city itself, against a typical guard on its
    ground), at least one, at most defence.MAX_GARRISON."""
    each = TYPICAL_DEFENCE * defence.ground(belief, at)
    pressure = defence.war_pressure(belief, at, ignore=at)
    return max(1, min(defence.MAX_GARRISON, math.ceil(defence.COVER * pressure / max(1e-9, each))))


def beachhead_worth(belief: Belief, w: Weights, city: KnownCity, price: float,
                    worth_of: "Callable[[KnownCity], float]", odds_of: "Callable[[int], float]",
                    crossing_of: "Callable[[Position], Crossing]", force_of: "Callable[[KnownCity], int]",
                    attacker_shields: float, hold: float, guard_shields: float, slots: int, tempo: float,
                    upkeep: float = UPKEEP) -> Foothold:
    """What buying `city` across the sea is worth as a beachhead (Foothold, decision 19). Spared: for each foreign
    city within FOOTHOLD_REACH on its continent, nearest first, what the crossing from home would cost the force a
    campaign on it needs (`force_of`) - its riders lost (`attacker_shields` each, x the crossing's `lost`) and their
    keep over its turns at sea (operation.UPKEEP a unit a turn) - at its people's campaign odds (`odds_of`), counted
    only for the campaigns we would run: `slots` at a time (the campaigns running), each `tempo` turns (bot.
    CAMPAIGN_TURNS), within CITY_HORIZON - the k-th begun (k // slots) x tempo turns on, at the posture's discount.
    The whole at its chance to hold (`hold`), less the bribe (`price` x w.gold) and the guards (foothold_guards:
    `guard_shields` each and their `upkeep` over CITY_HORIZON)."""
    continent = belief.continent(city.position)
    near = sorted((k for k in belief.world.known_cities if k.position != city.position and k.owner != belief.my_civ
                   and belief.continent(k.position) == continent
                   and belief.distance(k.position, city.position) <= FOOTHOLD_REACH),
                  key=lambda k: (belief.distance(k.position, city.position), k.position))
    slots = max(1, slots)
    capacity = int(slots * CITY_HORIZON // max(1.0, tempo))
    saved = 0.0
    for i, k in enumerate(near[:capacity]):
        crossing = crossing_of(k.position)
        force = force_of(k)
        lost = force * attacker_shields * max(0.0, min(1.0, crossing.lost)) \
            + force * operation.UPKEEP * max(0.0, crossing.turns)
        saved += lost * w.shields * odds_of(k.owner) * w.discount ** ((i // slots) * tempo)
    guards = foothold_guards(belief, city.position) * (guard_shields + annuity(upkeep, w.discount, 0.0, CITY_HORIZON)) \
        * w.shields
    return Foothold(worth_of(city), saved, len(near), max(0.0, min(1.0, hold)), price * w.gold, guards,
                    min(len(near), capacity))


def sells_no_revolt(belief: Belief, owner: int) -> bool:
    """Whether a people's cities cannot be incited at all: its government is a Democracy as an embassy shows it (the
    game's NOREVOLT - b027 t322-336: a Diplomat walked 14 turns to ask Izibia's price, a Democracy's city)."""
    power = next((p for p in belief.world.powers if p.civ == owner), None)
    return power is not None and power.intelligence is not None \
        and power.intelligence.government is Government.DEMOCRACY


def buyable_cities(belief: Belief, treasury: int, no_revolt: frozenset[Position],
                   revolt_per_size: float = REVOLT_PER_SIZE,
                   continents: "frozenset[int] | None" = None,
                   riot_halves: bool = False,
                   named: "Mapping[Position, float] | None" = None) -> list[tuple[KnownCity, float]]:
    """The foreign cities on our continents whose revolt the treasury could pay for, with the price guessed
    (`revolt_per_size` a citizen, learnt from the prices named): a people's at war with us, and - from PEACE_BUY_GOLD
    on - one's at peace or in a cease-fire at twice the price ("Subvert city", no incident). Never an ally's.
    `continents`: where to look - by default our cities' and those our agents stand on (one put ashore overseas).
    `riot_halves` (H170): a city the map draws in civil disorder (`KnownCity.in_disorder`, the raised fist) is
    guessed at half, as the game asks of a rioting city. `named` (H170 rev 3): the calm price the game named for a city
    found too dear - it stands in for the guess, and the city comes back on the list once the treasury or its riot
    brings it within the budget."""
    if treasury < SUBVERT_GOLD:
        return []
    ours = continents if continents is not None else belief.my_continents | frozenset(
        n for u in belief.world.units if belief.role(u) is Role.DIPLOMAT
        and (n := belief.continent(u.position)) is not None)
    out = []
    for k in belief.world.known_cities:
        if k.owner == belief.my_civ or k.position in no_revolt or belief.continent(k.position) not in ours \
                or sells_no_revolt(belief, k.owner):
            continue
        calm = (named or {}).get(k.position, revolt_per_size * max(1, k.size_when_seen))
        price = calm * (0.5 if riot_halves and k.in_disorder else 1.0)
        if not belief.at_war_with(k.owner):
            power = next((p for p in belief.world.powers if p.civ == k.owner), None)
            if power is None or Treaty.ALLIANCE in power.treaties or treasury < PEACE_BUY_GOLD:
                continue
            price *= 2
        if price <= bribe_budget(treasury):
            out.append((k, price))
    return out


def route(belief: Belief, home: Position, partner: Position, size: int, foreign: bool, outlook: TradeOutlook,
          freight: bool) -> Route:
    """The route a caravan from `home` would set up with `partner` (trade.py), from what the map and the cities'
    Info panels show."""
    own = belief.my_city_at(home)
    demands = outlook.demands.get(partner)        # a foreign city's too, where a caravan of ours has read the notice
    return Route(belief.distance(home, partner), estimated_trade(own.size if own else 5, belief.is_coastal(home)),
                 size, foreign, demand_chance(outlook.supplies.get(home), demands),
                 belief.continent(home) != belief.continent(partner), freight, outlook.ages)


def hunting_rate(exposed: int, lost: int, prior: float) -> float:
    """H183 (the second machine's L24): an owner's hunting rate - the share of our non-combat units standing within
    HUNT_RADIUS tiles of its cities at our turn's end that were gone at our next turn's start, over HUNT_TURNS turns,
    with the prior counted as HUNT_PRIOR_WEIGHT unit-turns seen."""
    return (prior * HUNT_PRIOR_WEIGHT + lost) / (HUNT_PRIOR_WEIGHT + exposed)


def hunt_activity(hunting: float) -> float:
    """How far an owner counts as hunting (0 passive .. 1 active): L24's passive owner below HUNT_PASSIVE, its
    active one (the Egyptians, ~0.4-0.5 of the agents staged lost a turn) from HUNT_ACTIVE, linear between - a
    learned rate that moves by a kill does not flip the price."""
    return max(0.0, min(1.0, (hunting - HUNT_PASSIVE) / (HUNT_ACTIVE - HUNT_PASSIVE)))


@dataclass(frozen=True)
class HuntWatched:
    """H183: a unit of ours watched at our turn's end near a city of a people at war with us (bot.watch_hunting) - its
    owner-to-be-blamed, its kind and its tile. The game's unit number alone does not name a unit: a dead unit's number
    goes to the next unit built (as for Assignment.unit_kind), and a game loaded from a save numbers its units anew
    (the save compacts the unit table; the second machine's L55: 20 watched ids pointed at other units after a load) -
    b046 s3 read "8 gone of 7 watched"."""
    owner: int                        # the owner of the nearest city at war
    kind: UnitType
    at: Position


def hunt_gone(watch: Mapping[int, HuntWatched], units: Iterable[Unit]) -> frozenset[int]:
    """H183: the watched units gone by now - neither their number held by a unit of their kind, nor a unit of their
    kind on their tile that no other watched unit has claimed (a number given anew by a load the bot did not see: the
    unit is still there, under another number). A unit of another kind under the number is a new one: the watched one
    is gone."""
    ours = list(units)
    by_id = {u.id: u for u in ours}
    claimed = {uid for uid, w in watch.items() if (u := by_id.get(uid)) is not None and u.kind == w.kind}
    gone: set[int] = set()
    for uid, w in watch.items():
        if uid in claimed:
            continue
        twin = next((u for u in ours if u.id not in claimed and u.kind == w.kind and u.position == w.at), None)
        if twin is None:
            gone.add(uid)
        else:
            claimed.add(twin.id)
    return frozenset(gone)


def arrive_chance(hunting: float, exposed: int) -> float:
    """H183: the chance an agent ending `exposed` of its turns within WALK_DANGER tiles of a city at war gets in
    (L24, a stack staged two tiles off; L19, the turns farther out): from a passive owner PASSIVE_ARRIVE, from an
    active one ACTIVE_ARRIVE and APPROACH_KEPT for each turn farther out; between them by hunt_activity - the owner
    decides, not the city's size (L24 corrected). 1.0 for an agent that acts on arrival."""
    if exposed <= 0:
        return 1.0
    a = hunt_activity(hunting)
    return (1.0 - a) * PASSIVE_ARRIVE + a * ACTIVE_ARRIVE * APPROACH_KEPT ** (exposed - 1)


def agent_in_reach(belief: Belief, start: Position, target: Position, moves: int) -> bool:
    """H183 rev 2: whether an agent at `start` gets into `target` with `moves` - by the moves its way costs
    (Belief.agent_way: a railroad's none, a road's a third, else the terrain's; an agent heeds no zones of control),
    not the tiles: a Diplomat's 2 moves take it 6 tiles by road, any distance by rail."""
    return moves > 0 and belief.agent_way(start, target, moves) <= moves + 1e-6


STAGE_REACH = WALK_DANGER            # H183 rev 5: the tiles round a city a stage for it is looked for in (a road's thirds
                                      # take a Diplomat six tiles)


def unseen_stage(belief: Belief, target: Position, moves: int, near: Position | None = None) -> Position | None:
    """H183 rev 5 (L41): where an agent with `moves` waits out a turn before it goes into the city at `target` - a land
    tile from which its moves reach the city (agent_in_reach) and that lies STAGE_MARGIN beyond what any unit or city
    we see of a power at war with us sees (Belief.enemy_sight; rev 6, for their units in the fog), or a city of ours; the one nearest `near` (the agent), else the nearest the city.
    Rev 7 (the second machine's L42b: 9 of 17 agents died in two whole stacks): every tile within STAGE_MARGIN of
    the stage is one we see now (Belief.our_sight) - Athens's stage lay beside a hunter in our fog - and the way in
    leaves STAGE_SLACK of the moves spare (agent_way ran short of the game's cost at Ephesos). Rev 8 (L47: two
    hidden Greek units stood on Ephesos's road in our fog): the way in runs over tiles we see now, none with a foreign
    unit seen on it (Belief.seen_way). None where there is none: rev 4's rule then stands."""
    key = (target, moves)
    stages = belief.stages.get(key)
    if stages is None:
        found: list[Position] = []
        for p in belief.within(target, STAGE_REACH):
            t = belief.tile(p)
            if p == target or t is None or not t.terrain.is_land:
                continue
            ours = belief.my_city_at(p) is not None
            round_it = belief.within(p, STAGE_MARGIN)
            if not ours and (p in belief.foreign_occupied
                             or any(q in belief.enemy_sight for q in round_it)
                             or any(q not in belief.our_sight for q in round_it)):
                continue
            if moves > STAGE_SLACK and belief.seen_way(p, target, moves) <= moves - STAGE_SLACK + 1e-6:
                found.append(p)
        stages = belief.stages[key] = tuple(found)
    if not stages:
        return None
    anchor = near if near is not None else target
    return min(stages, key=lambda p: (belief.distance(anchor, p), p.y, p.x))


def walk_kept(belief: Belief, target: Position, distance: int, moves: int, start: Position | None = None) -> float:
    """The chance an agent sent from `distance` tiles reaches a foreign city to act in it: where its people is at war
    with us, each of its owner's turns the walk ends within WALK_DANGER tiles of the city costs its ruler's walk_lost
    (L10b: a stream sent from 4-6 tiles died on the way); one that arrives with a move left acts at once. 1.0 at
    peace. H183 (`belief.hunting` set): by the owner's hunting learned (arrive_chance); rev 4: nought for a walk that
    ends a turn short of a city whose owner killed a stack of ours lately (`belief.stack_hunters`); rev 5: a player's
    at SIGHT_STAGED_KEPT where a stage out of its sight reaches the city and the walk does not start in its sight
    (`start`, where known)."""
    city = belief.foreign_city_at(target)
    if city is None or not belief.at_war_with(city.owner):
        return 1.0
    exposed = max(0, math.ceil((min(distance, WALK_DANGER) - max(1, moves)) / max(1, moves)))
    if belief.hunting is not None and exposed > 0 and city.owner in belief.stack_hunters:
        # H183 rev 4 (L40): after a stack kill, every agent that ended a turn within 2 tiles of a hunter died, stacked
        # or one a tile - only one that acts on arrival is sent. Rev 5 (L41): what kept the agents that got in was
        # being out of the hunter's sight, not the distance - a player's city is reached from a stage out of the sight
        # of all of theirs we see (`unseen_stage`; the walk itself waits there). Not the AI's: its hunters found the
        # agents on such tiles all the same (the Greeks killed 10 of 12)
        sheltered = start is None or start not in belief.enemy_sight or belief.my_city_at(start) is not None
        if belief.ruler(city.owner) is Opponent.PLAYER and sheltered \
                and unseen_stage(belief, target, moves, start) is not None:
            return SIGHT_STAGED_KEPT
        return 0.0
    if belief.hunting is not None:
        return arrive_chance(belief.hunting.get(city.owner, HUNT_PRIOR), exposed)
    return (1.0 - belief.figures(city.owner).walk_lost) ** exposed


def stream_kept(belief: Belief, target: Position, starts: "Sequence[Position]", n: int,
                moves: int = AGENT_MOVES) -> float:
    """The share of a stream of `n` agents that reaches `target`: each priced as the allocator prices an agent's walk
    to its errand (`walk_kept` from where it stands), the `n` best placed of the agents at `starts`, any more built in
    our city nearest the target. The one price of an agent's walk, for a plan that counts its agents (bot.siege_kept_at)
    and for the allocator that sends them: a siege whose net counted only the loss beside the city was offered with
    every Diplomat at hand more than a turn's walk off (b047 s1 Roskilde t337-363: 21-26 at hand, none sent)."""
    if n <= 0:
        return 1.0
    home = min((belief.distance(c.position, target) for c in belief.world.cities), default=WALK_DANGER)
    each = sorted((walk_kept(belief, target, belief.distance(p, target), moves, p) for p in starts), reverse=True)[:n]
    each += [walk_kept(belief, target, home, moves)] * (n - len(each))
    return sum(each) / n


def _eta(belief: Belief, unit: Unit, target: Position) -> float:
    stats = belief.stats(unit)
    return belief.distance(unit.position, target) / max(1, stats.moves if stats else 1)


def settlers_still_wanted(wanted: int, idle: int) -> int:
    """The settlers worth building for the sites free, with those standing idle counted as at hand."""
    return max(0, wanted - idle)


def settler_site(belief: Belief, city: Position, sites: Sequence[OpenSite], moves: int = 1) -> \
        "tuple[OpenSite, float, float] | None":
    """The open site a settler built in `city` would be sent to, what it is worth from there and the turns of the walk:
    the site on the city's continent worth most after the walk, each turn of it at TRAVEL_DISCOUNT - the order and the
    measure the allocator offers a settler its sites by. None: no open site on the city's land."""
    here = belief.continent(city)
    best: tuple[float, Position, OpenSite, float] | None = None
    for s in sites:
        if here is None or belief.continent(s.position) != here:
            continue
        eta = belief.distance(city, s.position) / max(1, moves)
        worth = s.worth * TRAVEL_DISCOUNT ** eta
        if best is None or (-worth, s.position) < (-best[0], best[1]):
            best = (worth, s.position, s, eta)
    return (best[2], best[0], best[3]) if best is not None else None


def _reachable(belief: Belief, unit: Unit, target: Position) -> bool:
    here = belief.continent(unit.position)
    if here is None:                                  # at sea (aboard a ship) or in an unknown spot: only the tile itself
        return unit.position == target
    return belief.continent(target) == here


def weary(belief: Belief, unit: Unit) -> bool:
    """Whether the unit out of our cities makes its home city unhappy under a republic or a democracy: a fighter on
    land, and a ship that can attack - a Trireme, a Caravel, a warship (b707 s2 t289: Hispalis rioted for its Caravel
    at sea and brought the democracy down). A Galleon, a Transport, a settler, a caravan or an agent attacks nothing
    and costs no citizen's mood (its `attack` is 0)."""
    role = belief.role(unit)
    return role in (Role.ATTACKER, Role.DEFENDER) or (role is Role.SHIP and unit.kind.attack > 0)


def home_port(belief: Belief, ship: Unit) -> Position | None:
    """The nearest city of ours on the sea `ship` sails - for a ship bound to the coast, the nearest it reaches along
    it. None: no port of ours on its waters."""
    waters = belief.seas_at(ship.position)
    ports = sorted((c.position for c in belief.world.cities if belief.seas_at(c.position) & waters),
                   key=lambda p: (belief.distance(ship.position, p), p))
    if not ports or Ability.STAYS_NEAR_LAND not in ship.kind.abilities:
        return ports[0] if ports else None
    stats = belief.stats(ship)
    reach = max(1, stats.moves if stats is not None else 1)
    harbours = frozenset(ports)
    way = belief.coastal_path(ship.position, harbours.__contains__, reach, ferry.COAST_SEARCH)
    return way[-1] if way else None


def as_worker(belief: Belief, unit: Unit) -> "improvements.Worker":
    stats = belief.stats(unit)
    return improvements.Worker(2.0 if unit.kind.key is UnitKey.ENGINEERS else 1.0, stats.moves if stats else 1)



def idle_netted(short: int, land: int | None, idle: "Mapping[int, int | None]",
                barred: "frozenset[int] | set[int]" = frozenset()) -> "tuple[int, dict[int, int | None]]":
    """H149: a campaign's shortfall less the idle attackers (`idle`: unit -> its land) on its staging city's land
    (`land`) that its attack reaches - not `barred`, the attackers its offer was withheld from (the zones bar their
    way, a way refused: rev 2, pass 88 - h155s2a t348-362, Kagoshima: 28 netted, 14 of them withheld for the zones,
    and the force stood at 0 for 14 turns) - and what is left of them for the next campaign."""
    if land is None or short <= 0:
        return max(0, short), dict(idle)
    took = sorted(uid for uid, at in idle.items() if at == land and uid not in barred)[:short]
    return short - len(took), {uid: at for uid, at in idle.items() if uid not in took}


def allocate(belief: Belief, strategy: GrandStrategy, previous: Mapping[int, Assignment],
             unreachable: frozenset[tuple[int, Position]] = frozenset(),
             bad_sites: frozenset[Position] = frozenset(), campaign: Campaign | None = None,
             reserved: frozenset[int] = frozenset(), settlement: SettlementPlan | None = None,
             work: "tuple[Job, ...]" = (), guard_posts: "tuple[Post, ...]" = (),
             standings: "Mapping[Position, Standing] | None" = None, upkeep: float = UPKEEP,
             explore: bool = True, wonder_help: "Mapping[Position, WonderHelp] | None" = None,
             treasury: int = 0, no_revolt: frozenset[Position] = frozenset(),
             revolt_per_size: float = REVOLT_PER_SIZE, prizes: "Mapping[Position, float] | None" = None,
             new_worker: "improvements.Worker | None" = None,
             routes: "Mapping[Position, int] | None" = None,
             trade_outlook: TradeOutlook | None = None,
             martial: "Mapping[Position, Sequence[float]] | None" = None,
             weariness: "Mapping[Position, float] | None" = None,
             weariness_out: "Mapping[Position, float] | None" = None,
             embassies: "Mapping[int, float] | None" = None, keep_arms: bool = False,
             espionage: "Mapping[Position, tuple[str, float]] | None" = None,
             attack_shares: "Mapping[int, float] | None" = None, last_resort: bool = False,
             breaking: frozenset[Position] = frozenset(), idle_net: bool = False, wall_agents: bool = False,
             slots_by_strength: bool = False, riot_halves: bool = False, zones_counted: bool = False,
             named_prices: "Mapping[Position, float] | None" = None,
             circuits: "Mapping[Position, tuple[Position, float]] | None" = None, honest_looks: bool = True,
             dear_looks: "Mapping[Position, float] | None" = None,
             siege_looks: "Mapping[Position, float] | None" = None,
             wall_diplomats: "Mapping[Position, Sequence[float]] | None" = None,
             withheld_before: "Mapping[Position, frozenset[int]] | None" = None,
             others: "Sequence[tuple[Campaign, Mapping[int, float] | None]]" = (),
             best_guard: float = 0.0, reserve: "Mapping[Position, float] | None" = None,
             pool: "Mapping[Position, Places] | None" = None,
             modern: "defence.Modern | None" = None,
             spied: "Mapping[Position, float] | None" = None,
             guard_room: "Mapping[Position, float] | None" = None,
             bound: "Mapping[int, Position] | None" = None, finding: float = 0.0,
             search_floor: float = campaign_mod.SEARCH_SHIP_WORTH,
             search: "campaign_mod.RivalSearch | None" = None,
             ferried: "Mapping[int, Task] | None" = None,
             peoples_unmet: int = 0,
             nuclear_waits: "Mapping[Position, Mapping[int, Position]] | None" = None,
             holds: "Mapping[int, float] | None" = None,
             land_odds: "Mapping[int, float] | None" = None, arms_prospect: bool = False,
             lift_odds: float = 0.0, support: "Mapping[Position, int] | None" = None, retire_paid: bool = False,
             betrayal: "Mapping[int, float] | None" = None,
             arms_for: "frozenset[int] | None" = None, sweep: float = 0.0,
             links: "Mapping[Position, float] | None" = None, found_rate: float = FOUND_RATE,
             barbarians: float = 0.0, ferry_sites: Collection[Position] = (),
             ferry_spacing: int = 0, bound_by_duel: bool = False, crowding: float = 0.0) -> Allocation:
    """Tasks for every unit except the `reserved` ones (a ferry's), and the needs nobody covers.

    `ferry_sites`: the sites a colony ferry of ours sails for and those its worth counts beside them (bot
    colony_targets' claims); no settler on land takes a site nearer than `ferry_spacing` to one. The ferry yields to
    a settler's target on its land and the settler took the ferry's: b127 s1 colony ferry #24 turned at sea four times
    in t368-374 as settler #10's site moved to the ferry's (40,20), then to its new (23,29).

    A site is weighed against the job the settler there would else take (H225), by one price for a settler that stands and
    one to be built: the city as it is offered (after the walk, at the site's safety, less `crowding`, what one more city
    costs the realm's contentment a turn - bot.crowding) with the settler's keep, which ends as it founds, against the best
    job nobody has taken, at that job's own worth. No posture takes a cut of the city's worth (a war's danger is in the
    site's safety, its founding loss and its clock, and no job takes the cut). Weighed against the best single job of the
    whole continent, whoever did it, with the posture's cut taken, a realm that conquers, defends or builds up founded a
    quarter as many cities a turn as one that expands: 64 pairs at Prince from t100 to t200 read 17 % more citizens (12 to 22) on
    this price.

    `found_rate` (H190, FOUND_RATE_FIT on the arm): the chance a turn, per point of threat, that a new city standing
    empty is taken (H111's founding risk: the settlers' offers, an escort's worth, a settler waiting for its escort).
    `barbarians`: the barbarians' hazard a turn on every site (barbarian_rate of the game's barbarian activity),
    read into the site's reach (`site_reach`) and said on the founding-risk line only (H192, the hazard by reach,
    was reverted: the off arm's empty front foundings were lost in 1 % where it priced a fifth and more).

    `arms_prospect` (H75 (c): a next campaign's target is worth beginning, bot.conquest_prospect): an attacker is kept
    between the campaigns where its own option pays its keep (arms_pick, kept_for_option: the odds on its land where
    it stands stranded, else `lift_odds`, the best odds of any target worth beginning); an aircraft is kept whatever.
    `sweep` (H154, bot.land_sweep): under bloodlust with no war winnable, what an attacker's walk to the land frontier
    of its own continent is worth - the sea search's price (`finding`'s), by the land it opens: up to SWEEP_EXPLORERS
    attackers more than the one go, each to the frontier tile with the most land unknown about it, before the surplus is retired.
    `links` (H156, H154 rev 2, bot.land_link_worths): the frontier tiles facing a foreign city that may stand on our
    land across unexplored tiles, and what the look is worth - offered to the sweepers beside the land's.
    `keep_arms` and `last_resort` keep every attacker as before. `arms_for` (H153, kept_for_wars), where given: only
    the attackers in it are kept so - the rest are surplus to the wars under way and the next war.

    `land_odds`: by continent with no city of ours, the best odds of a campaign target there worth beginning
    (bot.stranded_odds) - what a fighter stranded there is kept for (stranded_pick); 0 where none is given.

    `holds`: each people's chance a city taken or bought from it is held (bot.hold_chance) - a purchase's worth
    (buy_worth) is held by it; 1 where none is given.

    `betrayal` (H140): for each treaty partner, what its reaction to a city of its bought is expected to cost
    (bot.betrayal_prices) - charged against every purchase from it; none where none is given.

    The units that explore for good - an Explorer, a Diplomat or a Spy - and the builds of
    them are worth what the land not yet seen is taken to hold (`Hidden`, `explore_worth`): beside the map's own
    worth (`land_explore_worth`, an Explorer's), the city sites the settlers are short of and the unit's share of
    the peoples not met (`peoples_unmet`: a meeting each, and to an agent the embassy; the rivals' search,
    `finding`) by the land it opens of all that is hidden. An agent is offered the best few such frontiers after its
    walk - never a tile the tactics would have it flee from - against its looks and embassies by their worths. The
    needs name, for each city of ours, the open frontiers no such unit is at (`Needs.scouts`, apart by an
    explorer's window, each worth more than the scout broken up): the broker builds for the best and each further
    one for the next, none where the map is known. The agent's other builds follow the same offers: the look or
    embassy after the walk (`Needs.errands`), the watch at the share of the stake an agent inside stops (`watch_share`: the thefts it foils),
    and the worth of one at hand by the hostile cities in reach of the city it stands in (`opportunity`), one agent a
    city, in place of an option held by the realm's first agents. The explorer need (`Needs.explorers`, the guard's)
    is met only by a unit that explores for good - an Explorer, or one that has kept the task since an earlier
    turn, not a guard given it this turn nor a ship at sea; an agent out exploring is not the agent at hand for an
    embassy wanted.

    H111: a settler's site is worth what it keeps after the chance the new city is lost empty in its first turns
    (`founding_loss`: the hostile threat in reach of the site, the turns before its first guard), a guard at hand is
    offered the walk there with the settler (a PICKET on the site, worth the loss it takes off), and a settler ahead
    of its escort holds a turn short of the site where waiting pays (`escort_waits`).

    `nuclear_waits`: for each gathering campaign (by its city) whose force waits in its cities under nuclear strikes
    at the staging (shelter.nuclear_hold, bot.nuclear_holds), the city each of its attackers waits in - its rally
    point while the campaign gathers.

    `ferried`: the tasks of the units a ferry carries (ferry.tasks - reserved here, their tasks kept by what they are
    carried for): the attackers aboard a campaign's war ferry are of its force, and are not asked of the yards again.

    `bound`: the guards bought for a city's defence (bot.bound_guards), each with the city it was bought for - the one
    that paid, or the neighbour it was built for (offered a place there of its own on the way). Standing
    in it, one leaves it - for a post, a campaign or another city's garrison - only for more than the
    city loses without it (Standing.loss_without): the gold bought the city's risk down, not a unit for the realm's
    pool (b716 s1: 12 Mech. Inf. bought in 7 cities that fell all the same).

    `guard_room`: the cities standing empty at risk with no shield to spare for a guard's upkeep, each with what the guard
    it would then keep is worth there (the risk it takes off, times the stake) - one more term of a supported unit's
    release (its upkeep given back), so a Settlers or a worker of the city is given up where the guard it makes room
    for is worth more than its work (b698: Antium empty t104-133 at 53-63 % risk, its guard unbought thirty times on
    "no shield to spare", fell to Warriors).

    `reserve` (H27, reserve_places): the threatened cities that offer an attacker a place at home, each with what its
    counter-attack (Standing.counter_worth) is multiplied by - a cost term against the campaigns' offers as they
    stand, so an offensive loses only the attackers whose worth at home beats their share of its strike. The Prince
    seats' attackers were away in conquests (22, 13 tagged) while rolling fronts took the cities behind them.

    `pool` (H198 stage B, pool.read): each cluster's hub with its pool places, the k-th worth the k-th unit's relief
    - offered to our ground attackers as places at the hub (POOL_SLOT + k). Backed by a stack seen in reach, a place
    is a claim a campaign must outbid; valued by the quiet threat alone it is offered only to a unit no campaign counts
    on (neither enlisted nor given a share of a strike) - the owner's option (b): it yields to the campaigns, and the
    stack seen re-claims the unit when it comes.

    `search` (under bloodlust, campaign.rival_search): the peoples to be conquered whose cities are unseen - a ship
    offered the search (`finding`) sails for the frontier campaign.search_target picks (the most unknown within a few
    turns, near where their units were seen, away from the other searchers' goals), not the nearest edge.

    `explore` False: the whole map is known (the Apollo Program has shown it to every player), so no unit goes looking
    and nothing is built to - what is left to find out lies inside the cities, which is the agents' errand.

    `idle_net` (H149): the attackers a campaign is short of are asked of the yards only beyond the attackers standing
    idle (holding, no task of their own) on its staging city's continent - the slot's first, then the side
    campaigns' in turn, each idle attacker counted once (`idle_netted`).

    `wall_agents` (H148): a Spy walks with the campaign's force to its siege while it gathers too, as the strike's
    agent for the walls - the broker builds one where it adds more to the strike a shield than an attacker
    (Purpose.SABOTEUR), and the force's odds count it (campaign.Arms.bare).

    `breaking` (H146): the campaigns' cities whose treaty hold chose to break - their attacks and escorts are offered
    through the zones of control as the last resort's are - the march breaks the treaty and fights its way
    (bot._step_towards).

    `circuits` (H145): for each foreign city not watched lately, the tile beside it an agent walks to and what the
    walk is worth (bot.circuits) - one agent a city. `honest_looks` (H145): a Diplomat's look is charged the Diplomat
    (Investigate City spends it; a Spy's is free - game-internals, "A spy's menu").

    `last_resort`: the campaign is the last resort's (campaigns.Kind.BERSERK): a base on its continent is worth a
    place in the force, and where no timing gives the attackers' shares every attacker is offered a place.
    `keep_arms`: a rival's ship is on its way or expected - no attacker or aircraft is given up, whatever it has to
    do today: the last resort may want it within turns (b237 broke up five Artillery the turn its war ended).

    `upkeep` is what keeping one unit costs in shields per turn. It is a measurement rather than a rule: the cities
    report what they actually spend on support, which is what a government's free allowance, Communism and the rest
    come to in the end. UPKEEP is only the guess to start from, before any city has been read. `support`: each city's
    Support as its window last showed it (bot.support) - what giving up one of its units saves (unit_keep).
    `retire_paid` (H223, where `support` is counted at the turn's start): no city's fighters are given up beyond the
    units it pays for: one that pays a shield for its four units saves one by giving up one, nothing by the rest.

    `treasury`: the gold at hand - an agent is sent to buy an enemy city's revolt only while it holds SUBVERT_GOLD;
    `no_revolt`: the enemy cities whose revolt the game does not sell (a capital) or we could not pay for.

    `routes`: the trade routes our cities have, as their Info panels last showed (a city not read counts none). A
    city with room for another and a city to trade with far enough away is asked for a caravan (`Needs.trade_routes`)
    - a route pays when it is set up and adds trade for good, whether or not the other city wants the goods.

    `trade_outlook`: what a route's worth depends on beyond the map (trade.py).

    `weariness`: what a unit of each city costs a turn away from our cities under a republic or a democracy (the
    citizens it makes unhappy at home, bot.weariness): an attacker's or a defender's task out there is worth that
    much less over WEARY_TURNS - against a garrison, which costs nothing. `weariness_out`: the same for a unit out
    of our cities now (H136: a republic's city whose one unit is out pays nothing for it, though one more would pay);
    None: `weariness`.

    `martial`: what each unit standing in a city is worth for its martial law, the units inside first (bot.martial_law:
    the citizens they hold content, the entertainers a further one frees, or the riot it ends), one value a place -
    added to the guard's place of the same rank, and beyond the city's guards offered on its own, to defenders and
    attackers alike; never a reason to build one.

    `embassies`: the powers an embassy with is wanted, each with what it is worth (bot.embassies_wanted): an agent's
    look at a city of theirs is worth at least that, and one is built for it where none can go - or, for the
    people the last resort is against, where no agent is on its way to them.

    `new_worker`: the worker a city would build (an engineer works twice as fast as a settler), for weighing
    another one against the work in hand.

    `attack_shares`: what each attacker is worth on the campaign's attack - its share of the best strike's worth by
    the timing over every attacker that could join (bot.attack_shares, operation.shares), the estimate the strike is
    timed with; one left out of that strike is offered nothing for it. None (no timing: the garrison not estimated):
    the campaign's worth over its force, by the place in the line.

    `others`: S2's further campaigns beside `campaign` (land conquests, notes/campaigns-design.md), each with its
    attackers' shares of its best strike: each offers its attack and escort places like the first, a unit goes
    where its offer is worth most, and one taken off a march loses the walk it made (the hold below). `margins`
    False (S2): no campaign's force is held by a margin - an escort, like an attacker, by the walk it made.

    `wonder_help`: the wonders under way in our cities; a caravan helps one on its continent with its own shields,
    worth what a shield of the wonder is worth (HELP_SHARE of it: the walk and the caravan's upkeep on the way)."""
    w = strategy.weights
    out_charge = weariness_out if weariness_out is not None else weariness   # (H136: the charge on a unit out now)
    outlook = trade_outlook or TradeOutlook()
    # the cities a caravan could set up a route with: ours, and those of the peoples we are not at war with
    partners = [(c.position, c.size, False) for c in belief.world.cities] + \
        [(k.position, k.size_when_seen, True) for k in belief.world.known_cities
         if k.owner != belief.my_civ and not belief.at_war_with(k.owner)]
    wonders: Mapping[Position, WonderHelp] = wonder_help or {}
    embassies = embassies or {}
    # a settler at work on its job keeps it until the job is done: work stopped half-way is lost
    at_work = {u.id: previous[u.id] for u in belief.world.units
               if u.id in previous and previous[u.id].unit_kind == u.kind and previous[u.id].task.kind is TaskKind.WORK
               and u.orders.is_working and u.position == previous[u.id].task.target}
    units = tuple(u for u in belief.world.units if u.id not in reserved and u.id not in at_work)
    candidates: list[tuple[float, int, Task]] = []
    leave_charged: dict[int, float] = {}        # what each unit's offers were charged for the city it leaves
    bound_places: list[tuple[int, Position, float | None, float, float]] = []   # Allocation.bound_places
    withheld: dict[Position, dict[str, set[int]]] = {}   # a campaign's target -> attackers withheld its attack, by why

    # A site one settler was refused next to is blocked for any (a foreign unit on it or beside it): two settlers
    # handed it back and forth, each finding it out of reach in turn. The yards count no such site either while the
    # refusal is remembered; a settler aboard a ferry is not asked, its landing is the ferry's.
    blocked = frozenset(p for _, p in unreachable)

    buyable = buyable_cities(belief, treasury, no_revolt, revolt_per_size, riot_halves=riot_halves, named=named_prices)
    option_of: dict[int, float] = {}             # agent → the option it holds at hand (`agent_share`)
    watch = {c.position: watch_worth(belief, c, w, False, (spied or {}).get(c.position, 0.0))
             for c in belief.world.cities}
    at_hand: dict[Position, float] = {}
    wanted_agents = 0.0                          # the brake's scale (`agents_wanted`), and each unit's share by it:
    brake_of: dict[int, float] = {}              # a unit that explores for good → what the unknown holds for it
    scouts_kept = 0
    at_hand_new: dict[int, float] = {}           # continent → what the next agent built there is worth at hand
    kept_new: dict[Position, float] = {}         # city of ours → what the next agent out of it is kept for at hand
    # H132: the watch at the share of the city's stake an agent inside stops (`watch_share`: the thefts it
    # foils, the game's rule as measured - a Diplomat's for the one to be built). The option - what one at hand may do later - every agent carries
    # wherever it stands while another people is in the game, worth as much again in a city with rivals in its
    # reach (`opportunity`, one agent a city, so the next stands at the next-best place), and less for each
    # agent beyond those the realm has use for (`agent_share`, by age: the oldest hold the whole of it, so nothing
    # flips as the count changes). The agents standing by on the option were all broken up the
    # turn it was made nothing where no hostile city was in reach (c001a s1 six, c001b s2 four).
    rivals_left = peoples_unmet > 0 or any(p.civ not in (belief.my_civ, BARBARIANS) for p in belief.world.powers)
    wanted_agents = agents_wanted(len(belief.world.cities), belief.width * belief.height // 2)
    # At hand with no errand named is a worth only on a continent with few or no agents of ours (the user,
    # 2026-12-02): each continent's agents share the option against that continent's part of the scale - our
    # cities on it and its land (`agents_wanted` of the two) - by age among those standing on it, and the next
    # one built there is worth what one more adds to them (`agent_brake`). An agent overseas takes nothing off
    # the worth at home; a continent of ours with none has the whole of it though the realm is beyond its
    # number. (One at sea is between two: the realm's own count.)
    land_of = Counter(belief.continents.values())
    cities_on = Counter(belief.continent(c.position) for c in belief.world.cities)
    # (a continent with a city of ours has use for one at least: its first agent holds the whole option)
    scale_of = {cont: max(1.0 if cities_on[cont] else 0.0, agents_wanted(cities_on[cont], land_of[cont]))
                for cont in set(land_of) | set(cities_on) if cont is not None}
    agents_on: dict[int, list[int]] = {}
    for agent_rank, agent_unit in enumerate(sorted((u for u in belief.world.units if belief.role(u) is Role.DIPLOMAT),
                                                   key=lambda u: u.id)):
        agent_cont = belief.continent(agent_unit.position)
        if agent_cont is None:
            held_share = agent_share(agent_rank, wanted_agents)
        else:
            agents_on.setdefault(agent_cont, []).append(agent_unit.id)
            held_share = agent_share(len(agents_on[agent_cont]) - 1, scale_of.get(agent_cont, 0.0))
        option_of[agent_unit.id] = agent_option(w) * held_share if rivals_left else 0.0
    scout_ids = sorted(u.id for u in belief.world.units if belief.role(u) in (Role.DIPLOMAT, Role.EXPLORER))
    scouts_kept = len(scout_ids)
    brake_of = {uid: agent_brake(rank, wanted_agents) for rank, uid in enumerate(scout_ids)}
    at_hand = {c.position: opportunity(belief, c) for c in belief.world.cities}
    # (one built to stand by only in an established realm: b218's four cities of one and two built two)
    if rivals_left and len(belief.world.cities) >= ESTABLISHED:
        at_hand_new = {cont: agent_option(w) * agent_brake(len(agents_on.get(cont, ())), cont_scale)
                       for cont, cont_scale in scale_of.items()}
    watch_new = {p: v * FOIL_DIPLOMAT * WATCH_THEFT + _on(at_hand_new, belief, p) * (1.0 + at_hand[p]) for p, v in watch.items()}
    # ... and what the next agent out holds of the option as one in service on its city's continent (by age it
    # is the youngest there): a build under way is one of those there are, whatever became of its errand
    if rivals_left:
        kept_new = {c.position: agent_option(w) * agent_share(len(agents_on.get(city_cont, ())),
                                                              scale_of.get(city_cont, 0.0))
                    for c in belief.world.cities if (city_cont := belief.continent(c.position)) is not None}
    covers = cover_worths(belief, w, min((spied or {}).values(), default=0.0))
    switch_offers: dict[int, tuple[float, float, Position]] = {}   # unit → its best charged switch: offer, charge, aim
    explore_offer: dict[int, float] = {}         # unit → its best offer to explore, and to retire: whether exploring
    retire_offer: dict[int, float] = {}          # pays at all (the explorer need)

    # each campaign's attackers' shares, by its target (the task's aim)
    shares_of: dict[Position, Mapping[int, float]] = {c.target: sh for c, sh in others if sh is not None}
    if campaign is not None and attack_shares is not None:
        shares_of[campaign.target] = attack_shares

    def boxed_out(unit: Unit, target: Position) -> bool:
        # a target on the unit's own continent that the zones of control bar it from as we know them this turn: no
        # way of ours or the game's leads there while they stand (Belief.zone_reach - one flood a region, every step
        # of the way counted) - not an option this turn, and the next candidate is taken. A unit that can attack
        # opens the zones cast only by units of a people we are at war with; those of a people at peace hold it as
        # any settler (b661 s2: Warriors #8 in Roman land, offered the same three refuges 20 tiles off and refused its
        # way there every turn t182-399). b918 s1 t299-329: Settlers and Engineers sent
        # to (61,45) 35 times, each walk barred by the zones.
        return not belief.zone_reachable(unit, target)

    def withhold(unit: Unit, task: Task, value: float, why: str) -> None:
        # a campaign's attack not offered to an attacker, and why (Allocation.withheld): pass 573, h572a/b - the force on
        # Little Bighorn under a treaty took HOLD at 0.5 over attack shares of 4000-6000 on alternate turns from its
        # gather -> close phase on (the rally moved to the siege), 40 turns of strikes "in 8" that never came
        if task.kind is TaskKind.ATTACK and value > 0 and task.aim is not None:
            withheld.setdefault(task.aim, {}).setdefault(why, set()).add(unit.id)

    def walled(unit: Unit, target: Position) -> bool:
        # foreign tiles stand across its every way there: a unit that cannot fight has no way while they stand
        return belief.role(unit) in UNARMED and belief.walled_off(unit.position, target)

    def offer(unit: Unit, task: Task, value: float) -> None:
        if task.target is not None and (unit.id, task.target) in unreachable:
            withhold(unit, task, value, "refused")
            return
        if task.target is not None and walled(unit, task.target):
            withhold(unit, task, value, "walled")
            return
        # (the last resort's march is kept boxed: its force breaks the treaty and fights through - bot._step_towards)
        if task.target is not None and not ((last_resort or (task.aim is not None and task.aim in breaking))
                                            and task.kind in (TaskKind.ATTACK, TaskKind.ESCORT)) \
                and boxed_out(unit, task.target):
            # (a march whose siege tile the zones bar is withheld, though the city itself may be in reach: offered
            # where a tile beside the city was in reach - H161, three save pairs from b014-auto-t275 - it took
            # +5 / +1 / -4 cities on the arm, no effect within one save's spread, and was retired)
            withhold(unit, task, value, "zones")
            return
        home = unit.home_city
        # (out there: a task's target, or where the unit stands for one without - a HOLD inside a city of ours costs
        # no mood; b715 t381: a Mech. Inf. bought for Artaxata held there at -44, so a post at -38 took it out)
        weary_charge = weariness if belief.my_city_at(unit.position) is not None else out_charge
        if weary_charge and home is not None and home in weary_charge and weary(belief, unit) \
                and belief.my_city_at(task.target if task.target is not None else unit.position) is None:
            value -= weary_charge[home] * WEARY_TURNS
        if task.kind is TaskKind.SETTLE and task.target in blocked:
            return
        prev = previous.get(unit.id)
        if prev is not None and prev.unit_kind == unit.kind and prev.task.same_goal(task):
            travelled = belief.distance(prev.origin, unit.position)
            # A war is a commitment of many turns, and a force that is picked apart every time a city looks thin
            # never assembles: measured, seven units pulled off a march to garrison and back again the next turn,
            # and a hundred turns of gathering that ended eleven tiles from the target. Leaving a campaign must
            # therefore be worth much more than staying in it, not merely a little more.
            if task.kind is TaskKind.ATTACK:
                # on the march, by the timing's share: leaving it wastes the walk made - walked again when the unit
                # comes back, each turn of it the strike a turn later and a turn's upkeep (operation.turn_cost). A
                # cost, not a margin: the doubling below held l2f's Riflemen on Verona one turn and garrisons the next
                stats_u = belief.stats(unit)
                walked = travelled / max(1, stats_u.moves if stats_u else 1)
                sh = shares_of.get(task.aim, attack_shares) if task.aim is not None else attack_shares
                held = value + walked * operation.turn_cost(sh.get(unit.id, 0.0) * w.shields if sh is not None else value)
            elif task.kind is TaskKind.ESCORT:
                stats_u = belief.stats(unit)
                held = value + travelled / max(1, stats_u.moves if stats_u else 1) * operation.turn_cost(value)
            else:
                margin = CAMPAIGN_MARGIN if prev.task.kind in (TaskKind.ATTACK, TaskKind.ESCORT) \
                    else CARAVAN_MARGIN if prev.task.kind is TaskKind.DELIVER \
                    else SETTLE_MARGIN if prev.task.kind is TaskKind.SETTLE else MARGIN
                # (the margin by the worth's size: of a task worth less than nothing - a weary ship's, every offer
                # out there charged its city's unhappiness - a factor made the task kept the worse one, and the unit
                # changed it every turn: c001a s1's Triremes between contact and explore at -107 to -162)
                held = value + abs(value) * margin + travelled * 0.5
        elif task.kind is TaskKind.ATTACK and prev is not None and prev.unit_kind == unit.kind \
                and prev.task.kind is TaskKind.ATTACK and prev.task.aim is not None and task.aim != prev.task.aim:
            # From one campaign's attack to another's: the switch puts the former strike off by the turn it takes to
            # turn back, so it is charged at least SWITCH_TURNS of the former strike's turn cost, less the walk the
            # unit made for it (already held by that walk: no double count). Without it a unit that had just switched
            # had walked nothing. The swings of the concurrent campaigns' offers then moved it back and forth, each
            # turn's step thrown away (loop pass 529, the user 2026-11-25: a small measure of inertia against harmful
            # swings, small enough that a real change still moves it). Nothing where the former campaign offers it
            # nothing now: its target fell, or it was dropped, or the unit is out of its strike.
            former = shares_of.get(prev.task.aim)
            share = former.get(unit.id, 0.0) if former is not None else 0.0
            held = value
            if share > 0.0:
                stats_u = belief.stats(unit)
                walked = belief.distance(prev.origin, unit.position) / max(1, stats_u.moves if stats_u else 1)
                charge = max(0.0, SWITCH_TURNS - walked) * operation.turn_cost(share * w.shields)
                if charge > 0.0:
                    held = value - charge
                    best = switch_offers.get(unit.id)
                    if best is None or held > best[0] - best[1]:
                        switch_offers[unit.id] = (value, charge, task.aim if task.aim is not None else prev.task.aim)
        else:
            held = value
        # The unit already in the city takes its garrison: it holds it now, while another on its way only would, and
        # handing the place to the walker left the one inside with nothing to do but be broken up.
        if task.kind is TaskKind.GARRISON and unit.position == task.target:
            held = max(held, value * (1 + MARGIN) + IN_PLACE_BONUS)
        if task.kind is TaskKind.EXPLORE:
            explore_offer[unit.id] = max(explore_offer.get(unit.id, 0.0), held)
        elif task.kind is TaskKind.RETIRE:
            retire_offer[unit.id] = max(retire_offer.get(unit.id, 0.0), held)
        candidates.append((held, unit.id, task))

    # --- city sites ----------------------------------------------------------------------------
    if settlement is not None:                 # the realm's plan (settlement.py): sites valued by what they add
        # the plan is made once a turn; a site settled since (or crowded by a city founded since) is no longer one
        # the plan's own measure of room: it weighs the tiles cities share, and packs closer than a site found
        # without it may go (as the continent fills, every site left was a close one, and all were refused here)
        sites = tuple((s.position, s.gain) for s in settlement.sites
                      if s.position not in bad_sites and belief.can_found_city(s.position, CITY_NEXT_TO_CITY))
    else:
        sites = tuple((p, v) for p, v in belief.candidate_sites(w, belief.my_continents, GOOD_SITE)
                      if p not in bad_sites)
    if ferry_sites:
        sites = tuple((p, v) for p, v in sites if all(belief.distance(p, q) >= ferry_spacing for q in ferry_sites))
    # sites a settler already walks to stay candidates even if they rank lower now
    walking = {a.task.target for a in previous.values() if a.task.kind is TaskKind.SETTLE and a.task.target is not None}
    extra = tuple((p, belief.site_value(p, w)) for p in walking
                  if p not in {s for s, _ in sites} and p not in bad_sites and belief.can_found_city(p)
                  and all(belief.distance(p, q) >= ferry_spacing for q in ferry_sites))
    sites = sites + extra
    room = len(belief.world.cities) < strategy.max_cities
    # each site's city on the clock of the land jobs beside it - those a settler would take instead (site_clock)
    clocks = land_clocks(work)
    site_clocks = {p: site_clock(belief, p, clocks) for p, _ in sites}

    def _city_worth(p: Position, v: float) -> float:
        """The city founded at `p` for a gain of `v` a turn, the turn it is founded."""
        worth = city_value(v, w, site_clocks.get(p)) * premium
        # (the posture's cut is not taken: what war and danger do to a city is in the site's safety, its founding loss and
        # its clock already, and the jobs beside it take no such cut)
        return worth / min(1.0, WEIGHTS[strategy.posture].expansion) - crowding_worth(crowding, w, site_clocks.get(p))

    def _ended_keep(keep: float, eta: float) -> float:
        """What a settler's keep of `keep` shields and its food come to from the turn it founds: they end with it - the
        price a break-up is credited (RETIRE)."""
        return keep_worth(keep, w, eta) + annuity(settler_food(belief.government) * w.food, w.discount, start_in=eta,
                                                  left=w.turns_left)

    # --- garrisons ------------------------------------------------------------------------------
    stands = dict(standings) if standings is not None else defence.standings(belief, frozenset(), w)
    needs: dict[Position, int] = {c.position: garrison_slots(stands[c.position]) for c in belief.world.cities
                                  if c.position in stands}
    # each city counted as though it stood empty (Standing.bare), made once: the garrison offers ask it for every unit
    # and city (profiled, a late turn's trial allocations: ~12 % of their time in the copies)
    empties: dict[Position, Standing] = {p: st.bare() for p, st in stands.items()}

    frontier_by_continent: dict[int | None, tuple[Position, ...]] = {}
    open_frontier: dict[tuple[int | None, int], tuple[Position, ...]] = {}
    # the guards exploring already: the quiet start's one scout (SCOUT_WORTH)
    scouting = {u.id for u in belief.world.units if u.id in previous and previous[u.id].unit_kind == u.kind
                and previous[u.id].task.kind is TaskKind.EXPLORE and belief.role(u) in (Role.DEFENDER, Role.ATTACKER)}

    def _frontier(u: Unit) -> list[Position]:
        if not explore:
            return []
        continent = belief.continent(u.position)
        if continent not in frontier_by_continent:
            frontier_by_continent[continent] = belief.frontier(continent) if continent is not None else ()
        # (the frontier the zones leave open, once a region: its tiles are free land of the unit's continent, so
        # open where the region's reach holds them - b924's every explorer and guard asked each frontier tile)
        reach = belief.zone_reach(u)
        if reach is None:
            tiles = frontier_by_continent[continent]
        else:
            key = (continent, id(reach))
            if key not in open_frontier:
                open_frontier[key] = tuple(p for p in frontier_by_continent[continent] if p in reach)
            tiles = open_frontier[key]
        return [p for p in tiles if (u.id, p) not in unreachable]

    # H132: the frontier a unit that explores for good was sent to stays its own until it is reached, barred to it
    # or left for a task worth more - no other unit is given a goal within its room meanwhile. c001a s2's agents
    # took (22,14) from each other within a turn's allocations (#276 at 50, #52 at 42 and broken up in between).
    frontier_owner: dict[Position, int] = {}
    for scout in belief.world.units:
        was = previous.get(scout.id)
        if was is not None and was.unit_kind == scout.kind and was.task.kind is TaskKind.EXPLORE \
                and was.task.target is not None and (scout.id, was.task.target) not in unreachable \
                and belief.role(scout) in (Role.EXPLORER, Role.DIPLOMAT):
            frontier_owner[was.task.target] = scout.id

    scout_plain: dict[Position, float] = {}      # frontier tile → the walk's worth for the map alone
    land_near: dict[Position, float] = {}        # H154: frontier tile → the land expected unknown about it
    link_worth: Mapping[Position, float] = links or {}   # H156: frontier tile → a land link's look (bot.land_link_worths)

    def _sweep_goals(u: Unit, frontier: Sequence[Position], moves: int) -> list[tuple[Position, float]]:
        """H154: the frontier tiles an attacker sweeping our lands may walk to - the most land unknown about each
        (Belief.unknown_land_near) a turn of the way, EXPLORER_APART from each other so that several sweepers standing
        together part - and each walk's worth at `sweep`."""
        for q in frontier:
            if q not in land_near:
                land_near[q] = belief.unknown_land_near(q)

        def found(q: Position) -> float:
            # the land it opens at the sweep's price - or (H156, H154 rev 2) a foreign city "overseas" that may stand
            # on our land beyond it, at its worth by the chance of the link (bot.land_link_worths)
            return max(sweep * min(1.0, land_near[q] / SWEEP_LAND), link_worth.get(q, 0.0))
        ranked = sorted(frontier, key=lambda q: (-found(q) * w.discount ** (belief.distance(u.position, q)
                                                                            / max(1, moves)), q.x, q.y))
        goals: list[Position] = []
        for q in ranked:
            if found(q) <= 0.0 or len(goals) > SWEEP_EXPLORERS:
                break
            if all(belief.distance(q, g) >= EXPLORER_APART for g in goals):
                goals.append(q)
        return [(q, found(q) * min(2, max(1, moves)) / 2) for q in goals]

    def _scout_worth(p: Position, veiled: Hidden, moves: int, agent: bool, brake: float) -> float:
        if p not in scout_plain:
            scout_plain[p] = land_explore_worth(belief, w, p, True)
        return scout_plain[p] + explore_worth(_opened(p), veiled, w, moves, agent, brake)

    flight: dict[Position, bool] = {}

    def _flees(p: Position) -> bool:
        """Whether an agent would flee from the tile (tactics.FLEE_THREAT: it cannot defend itself) - asked of the
        few tiles chosen, not of a whole frontier."""
        if p not in flight:
            from .tactics import FLEE_THREAT
            flight[p] = belief.threat(p, horizon=1) >= FLEE_THREAT
        return flight[p]

    def _scout_spots(u: Unit, frontier: Sequence[Position], moves: int, agent: bool) -> list[Position]:
        """The frontier tiles a unit that explores for good is offered: the best few by what they open after the
        walk, apart (EXPLORER_APART, the allocator's own room between two explorers) and outside the room of a
        frontier another such unit holds (`frontier_owner`), so the one at hand is named the frontiers nobody is at;
        an agent none it would flee from."""
        if (veiled := hidden) is None:
            return []
        spots: list[Position] = []
        brake = brake_of.get(u.id, 0.0)
        for p in sorted(frontier, key=lambda p: (-_scout_worth(p, veiled, moves, agent, brake)
                                                 * w.discount ** _eta(belief, u, p), p)):
            if any(owner != u.id and belief.distance(p, t) < EXPLORER_APART for t, owner in frontier_owner.items()):
                continue
            if all(belief.distance(p, q) >= EXPLORER_APART for q in spots) and not (agent and _flees(p)):
                spots.append(p)
                if len(spots) == SCOUT_SPOTS:
                    break
        return spots

    sea_frontier: dict[int, tuple[Position, ...]] = {}
    # the goals the ships searching for an unseen people sailed for last turn: each other ship's, to keep away from
    search_goals = {uid: a.task.target for uid, a in previous.items() if a.task.kind is TaskKind.EXPLORE
                    and a.task.leg == campaign_mod.SEARCH_LEG and a.task.target is not None}
    searched = {u.id: tuple(g for uid, g in search_goals.items() if uid != u.id) for u in belief.world.units}
    search_offered: set[int] = set()     # the ships offered the search this turn: hulls at hand for it (needs.ships)

    def _sea_frontier(u: Unit) -> list[Position]:
        out: list[Position] = []
        if not explore:
            return out
        for sea in belief.seas_at(u.position):
            if sea not in sea_frontier:
                sea_frontier[sea] = belief.sea_frontier(sea)
            out += [p for p in sea_frontier[sea] if (u.id, p) not in unreachable and p not in belief.foreign_occupied]
        if Ability.STAYS_NEAR_LAND in u.kind.abilities:                        # lost at sea unless it ends its turn next to land
            out = [p for p in out if belief.is_coast(p)]
            # ... and only while some of it is reached along the coast, the way its exploring walk goes
            # (tactics._explore_the_coast): b1165 s1's Trireme #49 was offered the sea's far frontier across open
            # water six turns running, "explore ... failed: nothing in reach along the coast" each time
            if out:
                st = belief.stats(u)
                if belief.coastal_path(u.position, frozenset(out).__contains__, max(1, st.moves if st else 1),
                                       ferry.COAST_SEARCH) is None:
                    return []
        return out

    # How many workers the land can keep busy, and how many we have. One measure serves both ends: below it the
    # realm asks for more, above it the surplus is given up. Two measures would contradict each other - and did:
    # a worker sent to a city to be given up stopped counting as a worker, so the realm asked for another.
    hands = sum(1 for u in units if belief.role(u) is Role.SETTLER)
    towns = len(belief.world.cities)
    premium = expansion_premium(towns)
    hidden: Hidden | None = None
    scout_land: dict[Position, float] = {}       # frontier tile → the land expected within SEARCH_SIGHT of it
    # what the land not yet seen holds, for the units that explore for good and the builds of them (`Hidden`):
    # sites while the settlers the realm turns out have fewer known than they could take, the peoples not met
    turned_out = max(2, towns * 2 // 3) if strategy.posture is Posture.EXPAND else max(1, towns // 2)
    unseen_tiles = max(0, belief.width * belief.height // 2 - len(belief.world.map.tiles))
    # ... and the peoples met whose cities we have never seen: the embassy wanted with each has no city to walk to
    seen_of = {k.owner for k in belief.world.known_cities}
    cityless = sum(1 for civ in embassies if civ not in seen_of)
    hidden = Hidden(SETTLER_WAIT * (premium - 1.0), float(max(0, turned_out - len(sites))) if room else 0.0,
                    max(0, peoples_unmet) * CONTACT_WORTH + finding,
                    (max(0, peoples_unmet) + cityless) * EMBASSY_ANY_WORTH * w.security,
                    unseen_tiles * belief.terrain_model.land_share)

    def _opened(p: Position) -> float:
        if p not in scout_land:
            scout_land[p] = belief.unknown_land_near(p, campaign_mod.SEARCH_SIGHT)
        return scout_land[p]

    wanted_hands = max((towns + 1) // 2 if towns >= 3 else 0, len(work))
    spare = max(0.0, (hands - wanted_hands) / hands) if hands else 0.0
    # ... and the same measure on each landmass: a worker walks to no job across the sea, so the realm's jobs kept
    # those on a land with none from being given up (b839 s1 t360-381: 41-45 of 49-53 Settlers on hold "no job on
    # its land" against 55 jobs elsewhere, the realm's measure 55 wanted - none spare - each eating a shield and a
    # food a turn)
    land_hands = Counter(belief.continent(u.position) for u in units if belief.role(u) is Role.SETTLER)
    land_towns = Counter(belief.continent(c.position) for c in belief.world.cities)
    land_jobs = Counter(belief.continent(j.position) for j in work)

    def spare_of(u: Unit) -> float:
        land = belief.continent(u.position)
        if land is None:                        # aboard: the realm's measure
            return spare
        on_land = land_hands[land]
        wanted_here = max((land_towns[land] + 1) // 2 if towns >= 3 else 0, land_jobs[land])
        return max(spare, (on_land - wanted_here) / on_land if on_land else 0.0)

    # who stands in each of our cities: a city's last guard stays when a campaign calls
    city_tiles = frozenset(c.position for c in belief.world.cities)
    defenders_in = Counter(u.position for u in units if u.position in city_tiles and belief.role(u) is Role.DEFENDER)
    fighters_in = Counter(u.position for u in units
                          if u.position in city_tiles and belief.role(u) in (Role.DEFENDER, Role.ATTACKER))
    # ... and the cities somebody holds (holds_city): the others stand at their gate's loss (`gate_loss`)
    holders_in = Counter(u.position for u in belief.world.units if u.position in city_tiles and holds_city(belief, u))
    held_gates = frozenset(holders_in)

    # The peoples whose cities we have seen but never met. Contact comes of standing next to their city or units,
    # nothing less: a trireme that sailed past four peoples' cities left the Egyptians knowing nobody but the one
    # neighbour they were at war with, 170 turns in.
    met = {p.civ for p in belief.world.powers} | {belief.my_civ, BARBARIANS}
    unmet = [k for k in belief.world.known_cities if k.owner not in met]

    def _contact(u: Unit) -> None:
        by_owner: dict[int, tuple[Position, Position, float]] = {}    # owner → (city, tile beside it, eta)
        ship = belief.role(u) is Role.SHIP
        mine = belief.seas_at(u.position) if ship else frozenset()
        here = belief.continent(u.position)
        coast_bound = Ability.STAYS_NEAR_LAND in u.kind.abilities
        shores: dict[int, dict[Position, Position]] = {}             # a trireme's: owner → tile beside → city
        for k in unmet:
            beside = [n for n in belief.world.map.adjacent(k.position)
                      if n not in belief.foreign_occupied and (u.id, n) not in unreachable
                      # (a ship's tile is water of its own sea: seas_at of a land tile is the seas beside it, and a
                      # Transport sent to the shore beside a city found "no way over the sea" 60 times - b393)
                      and ((ship and n in belief.seas and belief.seas[n] in mine)
                           or (not ship and here is not None and belief.continent(n) == here))]
            if not beside:
                continue
            if coast_bound:
                for n in beside:
                    shores.setdefault(k.owner, {}).setdefault(n, k.position)
                continue
            tile = min(beside, key=lambda n: (belief.distance(u.position, n), n))
            eta = _eta(belief, u, tile)
            if k.owner not in by_owner or eta < by_owner[k.owner][2]:
                by_owner[k.owner] = (k.position, tile, eta)
        # a trireme goes along the coast only: a tile beside the city across open water it cannot cross is no goal
        # (b1161 s1: Triremes #79 and #69 sent to an unmet people's coast over the open sea, "nothing in reach along
        # the coast", and the goal offered again each time UNREACHABLE_TURNS ran out) - the nearest along the coast
        stats = belief.stats(u)
        reach = max(1, stats.moves if stats is not None else 1)
        for owner, tiles in shores.items():
            if u.position in tiles:
                tile = u.position
            else:
                way = belief.coastal_path(u.position, tiles.__contains__, reach, ferry.COAST_SEARCH)
                if way is None:
                    continue
                tile = way[-1]
            by_owner[owner] = (tiles[tile], tile, _eta(belief, u, tile))
        for city, tile, eta in by_owner.values():
            offer(u, Task(TaskKind.CONTACT, tile, city), CONTACT_WORTH * w.discount ** eta)

    air_bases = air.bases(belief)
    fresh_enemies = [x.position for x in belief.sightings if belief.at_war_with(x.owner)]
    enemy_aircraft = [x.position for x in belief.sightings if belief.at_war_with(x.owner)
                      and belief.knowledge.role(x.kind) is Role.AIR]

    def _carrier(u: Unit) -> None:
        """A carrier sails to the sea tile nearest the city a campaign is against: its aircraft strike from there."""
        if campaign is None:
            return
        waters = belief.seas_at(u.position)
        spots = [p for p, sea in belief.seas.items() if sea in waters and p not in belief.foreign_occupied]
        if not spots:
            return
        spot = min(spots, key=lambda p: (belief.distance(p, campaign.target), belief.distance(u.position, p), p))
        eta = belief.distance(u.position, spot) / max(1, stats_of(u))
        offer(u, Task(TaskKind.STATION, spot), STATION_CAMPAIGN * w.security * w.discount ** eta)

    def stats_of(u: Unit) -> int:
        st = belief.stats(u)
        return st.moves if st else 1

    def _air(u: Unit, stats: "UnitStats") -> None:
        """An aircraft's offers: the strikes in its fuel (air.strikes), and the bases it could stand at - worth the
        enemies seen within its reach of them, and for a bomber the city a campaign is against."""
        for k in air.strikes(u, stats, belief)[:STRIKES_CONSIDERED]:
            offer(u, Task(TaskKind.SORTIE, k.target, k.base), k.worth * w.shields)
        fuel = stats.fuel or stats.moves
        r = air.reach(stats) if stats.fuel is not None else stats.moves
        for b in air_bases:
            if belief.distance(u.position, b) > fuel:
                continue                                    # not in one flight
            near = sum(1 for e in fresh_enemies if belief.distance(b, e) <= r)
            if stats.attacks_air:                           # a fighter stands where the enemy's aircraft come
                near += AIR_THREAT_WEIGHT * sum(1 for e in enemy_aircraft if belief.distance(b, e) <= r)
            worth = STATION_PER_ENEMY * near
            if campaign is not None and not stats.attacks_air and belief.distance(b, campaign.target) <= r:
                worth += STATION_CAMPAIGN
            if worth > 0:
                eta = belief.distance(u.position, b) / max(1, stats.moves)
                offer(u, Task(TaskKind.STATION, b, b), worth * w.security * w.discount ** eta)

    def _campaign(u: Unit, role: Role | None, stats: "UnitStats | None", leave_cost: float, campaign: Campaign,
                  attack_shares: "Mapping[int, float] | None", last_resort: bool) -> None:
        """A campaign's offers to the unit: its attack (by the attacker's share of the best strike, `attack_shares`;
        by the campaign's worth over its force where no timing gives them), its escort."""
        # a campaign across the sea: the force gathers at the port on its own continent, and once landed on the
        # target's it rallies at the siege (b237: eight Artillery put ashore by Neapolis were offered nothing - the
        # port was on another continent - and held at the water's edge while the city built an Offshore Platform)
        landed = campaign.overseas and _reachable(belief, u, campaign.target)
        if not landed and role is Role.ATTACKER and not _reachable(belief, u, campaign.staging) \
                and (attack_shares is None or attack_shares.get(u.id, 0.0) > 0):
            withheld.setdefault(campaign.target, {}).setdefault("staging", set()).add(u.id)
        if landed or _reachable(belief, u, campaign.staging):
            rally = campaign.siege if landed else campaign.rally_point()
            held_at = (nuclear_waits or {}).get(campaign.target, {}).get(u.id)
            if held_at is not None and not landed and campaign.stage is Stage.GATHER:
                # a gathering force under nuclear strikes at its staging waits in its cities, not stacked there
                # (shelter.nuclear_hold): the gathering's end brings it in
                rally = held_at
            if landed:
                # a city of ours near the siege is the safe stand: a lift of eight landed in the open between two
                # cities of ours, both empty, died in one enemy turn - a stack in the open dies with its defender
                # (replay2b237); from the city the assault is a step away
                haven = min((c.position for c in belief.world.cities
                             if belief.distance(c.position, campaign.siege) <= SAFE_STAND_REACH
                             and belief.continent(c.position) == belief.continent(campaign.target)),
                            key=lambda q: (belief.distance(q, campaign.siege), q), default=None)
                if haven is not None and campaign.stage is not Stage.ASSAULT:
                    rally = haven
            eta = _eta(belief, u, rally)
            if role is Role.ATTACKER and attack_shares is not None:
                # its share of the strike the timing finds best, as the timing reckons it (the costed way in, the
                # waiting, the deadline): no discount here for the walk - the timing has it
                share = attack_shares.get(u.id, 0.0)
                worth = share * w.shields - leave_cost
                if worth > 0:
                    offer(u, Task(TaskKind.ATTACK, rally, campaign.target, u.id, campaign.target,
                                  campaign.stage is Stage.ASSAULT), worth)
            elif role is Role.ATTACKER:
                per_unit = campaign.value / max(1, campaign.force) * 1.5 * w.shields
                # (the force the campaign is valued with, no more:
                # l2h t400-401 enlisted 5 for a side wanting 3, and their cost dropped it the turn after)
                places = campaign.force
                if last_resort:                            # every attacker there is joins the last resort
                    places = max(places, sum(1 for x in belief.world.units if belief.role(x) is Role.ATTACKER))
                for k in range(places):
                    worth = per_unit / (1.0 + 0.2 * k) * w.discount ** eta - leave_cost
                    if worth > 0:
                        offer(u, Task(TaskKind.ATTACK, rally, campaign.target, k, campaign.target,
                                      campaign.stage is Stage.ASSAULT), worth)
            elif role is Role.DEFENDER:
                # from the start: a siege train caught in the open without a defender dies as one stack, so the
                # escort is worth at least an attacker's share of what the campaign is worth
                strength = (stats.defense_value if stats else 1.0) ** 0.5
                share = max(30.0, campaign.value / max(1, campaign.force))
                # ... and never more than the whole campaign it guards: the strength (defence x hit points x
                # firepower) and the security weight together reach eight times a share (a Mech. Inf. at DEFEND), and
                # a small force's one escort was offered more than its campaign was worth - b063 s1 t561, 19284 for
                # an escort of the campaign on Pithom worth 15468, force 3; every lone holder's gate gave way to it
                worth = min(share * strength * w.security, max(30.0, campaign.value)) * w.discount ** eta - leave_cost
                if worth > 0:
                    offer(u, Task(TaskKind.ESCORT, rally, campaign.target), worth)

    to_jobs = improvements.job_walks(belief, work)
    # ... and the citizen it takes: a citizen of a city of the realm's size, which stands one short until it has grown
    # to its gate (value.citizen_worth) - b165's second seat built 115 Engineers in twenty turns for the railroads
    # and lost thirty citizens of 224 to them, and the campaign's realms some 360 workers a seat
    size = round(sum(c.size for c in belief.world.cities) / max(1, len(belief.world.cities)))
    reckoned = tuple(work)
    # program F1 (pass 587): the worker's cost on the clock its jobs' worth is reckoned on (worker_clock) - with
    # the jobs at the cities' own discount (LAND_SAFE 0.985) and the worker's keep and citizen at the posture's
    # 0.93, the next worker read 94-401 against 60 at 43-48 workers (h588a/b t425-430), and the realms built
    # 45-55 workers and gave 30-40 shields a turn up for them
    life = improvements.FORECAST_TURNS
    clock = worker_clock(reckoned, w.discount)
    citizen_kept = worker_citizen(size, clock, w.turns_left) * w.shields
    keeping = annuity(upkeep * w.shields + settler_food(belief.government) * w.food, clock, 0.0,
                      improvements.FORECAST_TURNS) + citizen_kept \
        + (worker_build(belief, new_worker) * w.shields if clock > w.discount else 0.0)

    # H111: the guards at hand for a new city - defenders on our continents, not a city's last guard nor a
    # campaign's, so an escort is one guard and never a force kept from its work - and the sites settlers walked to
    # last turn where hostile attackers are in reach (the escort's offers)
    escorts = [u for u in units if belief.role(u) is Role.DEFENDER and (st_e := belief.stats(u)) is not None
               and st_e.domain is Domain.GROUND and not st_e.is_siege
               and not ((p_e := previous.get(u.id)) is not None and p_e.task.kind in (TaskKind.ATTACK, TaskKind.ESCORT))
               and not (u.position in city_tiles and defenders_in[u.position] <= 1)]
    escort_of: dict[Position, Unit] = {}               # the escort sent to each site last turn
    for uid, a in previous.items():
        if a.task.kind is TaskKind.PICKET and a.task.city is None and a.task.target is not None:
            e_unit = next((e for e in escorts if e.id == uid), None)
            if e_unit is not None:
                escort_of[a.task.target] = e_unit
    by_unit = {u.id: u for u in units}
    risky_sites: dict[Position, tuple[float, float, float, float]] = {}   # site -> (danger, settler eta, stake, rate)
    reaches: dict[Position, SiteReach] = {}            # H192: each site's reading by reach, once an allocation

    def _reach(site: Position) -> SiteReach:
        r = reaches.get(site)
        if r is None:
            r = reaches[site] = site_reach(belief, site, barbarians=barbarians)
        return r
    founding_read: dict[tuple[int, Position], FoundingRisk] = {}

    def _escort_eta(site: Position) -> tuple[float, int]:
        """The turns until a guard stands on `site`, and the guard (0: none at hand - the city's own build)."""
        sent = escort_of.get(site)
        if sent is not None:
            return _eta(belief, sent, site), sent.id
        near_e = [(_eta(belief, e, site), e.id) for e in escorts
                  if belief.distance(e.position, site) <= ESCORT_REACH and _reachable(belief, e, site)]
        if not near_e:
            return float(FOUND_OWN_GUARD), 0
        eta_e, uid_e = min(near_e)
        return eta_e + ESCORT_LATE, uid_e

    def _site_rate(site: Position) -> float:
        return site_found_rate(belief, site, found_rate)

    def _founding(settler: Unit, site: Position, eta_s: float) -> FoundingRisk:
        danger = belief.threat(site)
        # the walk is read and said (the founding-risk line's reach, front and barbarians), decided only by the
        # threat's term
        war_reach, front, front_rate = _reach(site).war, _reach(site).front, _reach(site).front_rate
        barb, seen = _reach(site).barbarians, _reach(site).seen
        walked = war_reach <= eta_s + FOUND_OWN_GUARD
        if danger < FOUND_DANGER and not walked:
            return FoundingRisk(settler.id, site, danger, 0.0, 0.0, front=front, front_rate=front_rate,
                                barbarians=barb, seen=seen)
        rate = _site_rate(site)
        eta_e, escort = _escort_eta(site)
        gap = max(0.0, eta_e - eta_s) if escort else float(FOUND_OWN_GUARD)
        sent = escort_of.get(site)
        waits = sent is not None and escort_waits(danger, gap, w.discount, rate)
        return FoundingRisk(settler.id, site, danger, 0.0 if waits else gap,
                            founding_loss(danger, 0.0 if waits else gap, rate), escort, waits,
                            founding_loss(danger, FOUND_OWN_GUARD, rate), reach=war_reach, front=front,
                            front_rate=front_rate, barbarians=barb, seen=seen)

    for uid, a in previous.items():
        if a.task.kind is TaskKind.SETTLE and a.task.target is not None and uid in by_unit:
            danger = belief.threat(a.task.target)
            eta_t = _eta(belief, by_unit[uid], a.task.target)
            if danger >= FOUND_DANGER:
                gain = next((v for p, v in sites if p == a.task.target), None)
                if gain is not None:
                    risky_sites[a.task.target] = (danger, eta_t,
                                                  city_value(gain, w, site_clocks.get(a.task.target)) * premium,
                                                  _site_rate(a.task.target))
    for u in units:
        role = belief.role(u)
        stats = belief.stats(u)
        if unmet and role in (Role.SHIP, Role.EXPLORER, Role.DIPLOMAT):
            _contact(u)
        if role is Role.SHIP:
            waters = _sea_frontier(u)
            if waters:
                goals = [min(waters, key=lambda p: (belief.distance(u.position, p), p))]
                leg = ""
                if search is not None and finding > 0.0:
                    # under bloodlust the unseen people is searched for where it may be, not at the nearest edge -
                    # with goals enough for every ship searching: one goal a ship left the ships of a port beside the
                    # first holding (two explorers never take goals together, below), and more were bought for them
                    found = campaign_mod.search_targets(belief, u.position, waters, stats.moves if stats else 1, search,
                                                        searched.get(u.id, ()), n=campaign_mod.FIND_SHIPS_MAX)
                    if found:
                        goals, leg = found, campaign_mod.SEARCH_LEG
                        search_offered.add(u.id)
                # (H67 (d): under bloodlust, the search for the peoples whose cities we have not seen - `finding`)
                worth = max(EXPLORE_WORTH * (3.0 if belief.isolated else 1.0), finding)
                for target in goals:
                    offer(u, Task(TaskKind.EXPLORE, target, leg=leg), worth * w.discount ** _eta(belief, u, target))
            if out_charge and u.home_city in out_charge and weary(belief, u) and u.position not in city_tiles:
                # ... and into port from the sea, where it makes its city unhappy: every task out there is charged
                # that (`offer`), the stay at sea too, so a ship with no port offered took the least bad of them at
                # worth below nothing. In a port of ours it costs no mood and waits as any idle ship does.
                port = home_port(belief, u)
                if port is not None:
                    offer(u, Task(TaskKind.HOLD, port, port, leg=PORT_HOLD), HOLD_WORTH * w.discount ** _eta(belief, u, port))
        prev = previous.get(u.id)
        enlisted = prev is not None and prev.task.kind in (TaskKind.ATTACK, TaskKind.ESCORT)
        # ... or counted on by a campaign this turn (its share of a strike): a pool place on the quiet threat alone
        # yields to it (H198 stage B)
        campaigned = enlisted or any(sh.get(u.id, 0.0) > 0.0 for sh in shares_of.values())
        # A city's last guard leaves it for a campaign only where the campaign is worth more than the danger it leaves
        # behind: the risk of losing the city empty against the risk with it there, times what the city is worth
        # (Lagash's Pikemen left it to escort a campaign, and the city fell to the first raiders - but a defender
        # beside an enemy city left empty by the assaults, with no other threat known, takes it for little risk).
        last_guard = u.position in city_tiles and not enlisted and \
            defenders_in[u.position] - (1 if role is Role.DEFENDER else 0) == 0 and \
            (role is Role.DEFENDER or fighters_in[u.position] == 1)
        # ... and the guard already out on its city's post is that city's last guard still while nobody holds it:
        # the loss it pays for staying out is the same (b614: 11 of 27 falls held by nobody with the guard on a post)
        guarding = u.position if last_guard else None
        if guarding is None and prev is not None and prev.task.kind is TaskKind.PICKET and prev.task.city is not None \
                and role in (Role.DEFENDER, Role.ATTACKER) and fighters_in[prev.task.city] == 0:
            guarding = prev.task.city
        leave_cost = 0.0
        guarding_st: Standing | None = None               # the guarded city as it stands with this guard inside it
        if guarding is not None and (here_st := stands.get(guarding)) is not None:
            held = defence.strength_of(stats, here_st.ground, here_st.walls, u.veteran, here_st.horse)
            guarding_st = here_st if guarding == u.position else replace(here_st, strength=held, guards=(held,))
            leave_cost = guarding_st.leave_loss(held)
        bound_cost = 0.0                                  # a guard bought for the city it stands in: what it leaves
        if bound and bound.get(u.id) == u.position and stats is not None \
                and (own_st := stands.get(u.position)) is not None:
            bound_cost = own_st.loss_without(defence.strength_of(stats, own_st.ground, own_st.walls, u.veteran,
                                                                 own_st.horse))
            leave_cost = max(leave_cost, bound_cost)
        leave_charged[u.id] = leave_cost
        # ... and one bought for a neighbour, on its way there: a place in that city of its own, worth what it takes
        # off the city's risk - what the purchase was priced at (broker: "defender for X"). Bound to the city that
        # paid, it stood there unwanted and was broken up the turn it came out (b803 s1 t384-386: Cunaxa bought
        # Fanatics "for Issus" three times, each retired at 5-7 while Issus still asked for a guard).
        # Its break-up is charged that worth, as a guard bought for the city it stands in is charged what the city
        # loses: unbound to it, the break-up's shields and keep outbid the place - b811 s2 #216 Riflemen built at
        # Shuruppak for (56,42) retired at 35 the turn it came out, b813 s3 #211 at 38, b815 s1 two Musketeers of
        # Pompeii for Neapolis at 15 (4 of the first 12 built for a neighbour after 71112f5).
        bound_at = bound.get(u.id) if bound else None
        away_cost = 0.0
        if bound_at is not None and bound_at != u.position and stats is not None \
                and (far_st := stands.get(bound_at)) is not None:
            if _reachable(belief, u, bound_at):
                held = defence.strength_of(stats, far_st.ground, far_st.walls, u.veteran, far_st.horse)
                walk = _eta(belief, u, bound_at)
                duel = far_st.further_worth(held) * w.discount ** walk
                # H217 (`bound_by_duel`): at what the purchase was priced by (the curve or the duel) - on the curve
                # alone a guard bought at the duel's price for a city holding one was offered a second guard's
                # share there, and broken up the turn it came out 3x as often as one bought for its own city
                away_cost = duel if bound_by_duel else far_st.worth_of(held) * w.discount ** walk
                offer(u, Task(TaskKind.GARRISON, bound_at, bound_at, BOUND_SLOT + u.id), away_cost)
                bound_places.append((u.id, bound_at, walk, away_cost, duel))
            else:
                bound_places.append((u.id, bound_at, None, 0.0, 0.0))
        elif bound_at is not None and bound_at != u.position:
            bound_places.append((u.id, bound_at, None, 0.0, 0.0))
        wait = 0.0
        if role is Role.SETTLER:
            site_offered = False
            if room:
                # the sites worth most from where this settler stands (value discounted by the walk), then their risk
                # the capital is founded at once unless a far better site is right next to the settler
                travel = TRAVEL_DISCOUNT if belief.world.cities else 0.5
                near = sorted(((p, v, _eta(belief, u, p)) for p, v in sites
                               if _reachable(belief, u, p) and not walled(u, p) and not boxed_out(u, p)),
                              key=lambda t: (-t[1] * travel ** t[2], t[0]))[:SITES_CONSIDERED]
                for p, v, eta in near:
                    safety = 1.0 / (1.0 + belief.path_threat(u.position, p) / 2 + belief.threat(p) / 2)
                    reading = founding_read[(u.id, p)] = _founding(u, p, eta)
                    kept = 1.0 - reading.loss
                    if reading.waits:
                        kept = w.discount ** max(0.0, _escort_eta(p)[0] - eta)
                    offer(u, Task(TaskKind.SETTLE, p), _city_worth(p, v) * travel ** eta * safety * kept
                          + _ended_keep(unit_keep(belief, u, upkeep, support), eta))
                    site_offered = True
                # ... and a settler kept for the city it may yet found: the premium of a young realm on waiting for the
                # next site, against giving the settler up (the start's second settler joined the capital the turn
                # its one site was taken) - nothing at EXPANSION_HORIZON cities, and nothing with no city at all: no
                # site is to come that the capital would not bring sooner (b010 s5 held its one settler 160 turns at
                # 80 against a tundra capital's 6.2 a turn)
                wait = SETTLER_WAIT * (premium - 1.0) if belief.world.cities else 0.0
            # In the opening a settler founds cities and does nothing else while a site is in reach: the free second
            # settler of the start built a road on turn 2 while a site waited three moves away. (From WORK_FROM_CITIES
            # on, some settlers improve the land - WORK_SHARE.)
            cities = len(belief.world.cities)
            # (no Task IMPROVE: the game's automation is never used - its engineers went astray and could not be
            # stopped; a settler works the planned jobs below, or gives itself to a city)
            here = belief.continent(u.position)
            # (the jobs it cannot take left out before the best are counted: every one of the best barred by a zone of
            # control or a refused Go To, or a remaking of the terrain for a Settlers, left it on hold beside open jobs:
            # b547 t395 30 of 31 on hold with 60 jobs)
            nearby_jobs = sorted(((j, _eta(belief, u, j.position)) for j in work
                                  if belief.continent(j.position) == here and not walled(u, j.position)
                                  and (u.id, j.position) not in unreachable and not boxed_out(u, j.position)
                                  and (j.order != UnitAction.TRANSFORM.value or u.kind.key is UnitKey.ENGINEERS)),
                                 key=lambda je: (-je[0].value / (je[0].turns + je[1]), je[0].position))[:JOBS_CONSIDERED]
            for j, eta in nearby_jobs:                    # one offer per place in the crew
                for k in range(MAX_CREW):
                    offer(u, Task(TaskKind.WORK, j.position, slot=k, leg=j.order),
                          (1.0 if site_offered else JOB_WEIGHT) * j.marginal(k + 1) * w.discount ** eta)
            # A settler at work is kept for that site as well: waiting idle beats no job (b550 t225: 19 of 24 workers on
            # hold at 13 with 25 jobs open, some taken off roads under way; b547 13 of 15 at 64 with 32 jobs)
            if not nearby_jobs:
                offer(u, Task(TaskKind.HOLD), wait)
            if room and not any(_reachable(belief, u, p) for p, _ in sites):
                # no known site within reach: walk towards the unknown, where the sites will be
                frontier = _frontier(u)
                if frontier:
                    target = min(frontier, key=lambda p: (belief.distance(u.position, p), p))
                    offer(u, Task(TaskKind.EXPLORE, target), EXPLORE_WORTH * w.expansion * w.discount ** _eta(belief, u, target))
        elif role in (Role.DEFENDER, Role.ATTACKER):
            quality = (stats.defense_value if stats else 1.0) ** 0.5
            # An idle fighter sheltered in a city of ours gives up, walking out to a post, the exposure the shelter
            # offer saves one in the open (the same reckoning both ways): b1197 s3's Cannon #614 walked picket (126,82)
            # → Samarra → picket each turn after 360c57bf, 54 such switches in a few turns, RETASK at its 30 s bound.
            # ... and so does one walking out to a place in another city of ours, against the shelter's offer from out
            # there: b1211 s2 t365 Cavalry #327 stepped out of Lagash for a place in Ebla at 1 and, in the open, the
            # shelter's 46 sent it back - every turn (#307 / #327 Nineveh ↔ Cannae t335-337, #510 Ur ↔ Umma). (A place
            # in its own city gives nothing up.)
            sheltered_exposure = annuity(stats.cost * operation.WAIT_RISK * w.shields, w.discount, left=w.turns_left) \
                if stats is not None and stats.domain is Domain.GROUND and not enlisted \
                and not any(sh.get(u.id, 0.0) > 0.0 for sh in shares_of.values()) \
                and belief.my_city_at(u.position) is not None else 0.0
            holder = holds_city(belief, u)
            # the first place's floor by the guard's age: a guard of its day above an old one, whatever its role
            age_floor = first_place_floor(stats.defense_value, best_guard, modern is not None) \
                if stats is not None and not stats.is_siege and holder else FIRST_GUARD_WORTH
            for c in belief.world.cities:
                st = stands.get(c.position)
                if st is None or not _reachable(belief, u, c.position):
                    continue
                eta = _eta(belief, u, c.position)
                moving = bound_cost if c.position != u.position else 0.0
                # what this very unit would add there, and what that is worth on top of the guards ahead of it in
                # the queue: moving a unit is an investment like any other, valued by the risk it takes away
                added = defence.strength_of(stats, st.ground, st.walls, u.veteran, st.horse) * (0.5 if role is Role.ATTACKER else 1.0)
                empty, beyond = empties[c.position], 0.0  # each place counted from an empty city, like the need itself
                law = tuple((martial or {}).get(c.position, ()))
                # A siege engine holds a city only for want of anyone else: Catapults (D1) kept the garrisons of two
                # cities while the realm went to war. It is offered the first place, for what it adds.
                siege = stats is not None and stats.is_siege
                places = min(1, needs[c.position]) if siege else needs[c.position]
                # H38: the places beyond the first are counted behind the strongest guard standing there, not behind
                # one of this unit's own kind: an old guard behind a guard of its day adds what it adds there, and is
                # broken up where its keep and its shields given back are worth more (the consolidation)
                strongest = st.guards[0] if modern is not None and st.guards else 0.0
                for k in range(places):
                    if k >= 1 and strongest > beyond:
                        beyond = strongest
                    worth = empty.worth_of(added, beyond)
                    # the first place is the one that keeps the city from standing empty - by one who holds it
                    # (holds_city: a Cavalry or Crusaders inside is offered what it adds, no more)
                    if k == 0 and not siege and holder:
                        worth = max(worth, FIRST_GUARD_WORTH)
                        # ... and in a city nobody holds, what it stands to lose empty against this guard inside
                        # (`gate_loss`: the neighbours' support counts nothing for a city taken by the first to come)
                        if c.position not in held_gates:
                            worth = max(worth, st.gate_loss(added))
                        # ... and, under H26, the one a guard of its day holds: at the floor alone the old guard and
                        # the new one built to replace it tied, the lower unit id kept the place, and the new one was
                        # broken up while its city built another (h34c t418-422: ~30 Mech. Inf. a turn, 94 cities);
                        # graded by the defence, so the stronger holds it whatever its role (first_place_floor)
                        worth = max(worth, age_floor)
                        # a base taken on the last resort's continent is worth a place in the force: Antium and
                        # Lugdunum, emptied for the march on Rome, were retaken behind it (replay2b237)
                        if campaign is not None and last_resort \
                                and belief.continent(c.position) == belief.continent(campaign.target):
                            worth = max(worth, campaign.value / max(1, campaign.force))
                    # a guard inside keeps citizens content besides (martial law): the k-th unit standing there
                    # holds what the k-th martial place is worth - a city of one in disorder under a monarchy is
                    # cured by its guard staying in, not by one more beside it (b737 Salzburg)
                    if k < len(law):
                        worth += law[k]
                    offer(u, Task(TaskKind.GARRISON, c.position, c.position, k),
                          worth * w.discount ** eta - moving - (sheltered_exposure if c.position != u.position else 0.0))
                    beyond += empty.adding(added, beyond)
                for n_more, worth in enumerate(law[places:]):
                    if worth > 0.0:
                        offer(u, Task(TaskKind.GARRISON, c.position, c.position, places + n_more),
                              worth * w.discount ** eta - moving - (sheltered_exposure if c.position != u.position else 0.0))
                if role is Role.ATTACKER and stats is not None and stats.domain is Domain.GROUND and pool \
                        and c.position in pool and (pool[c.position].backed or not campaigned):
                    # H198 stage B: the cluster's pool places at its hub, the k-th worth what the k-th unit takes
                    # off the cluster's losses (pool.relief) - backed by a stack seen, a claim of its own a campaign
                    # must outbid; on the quiet threat alone, only for a unit no campaign counts on
                    for k, worth in enumerate(pool[c.position].worths):
                        offer(u, Task(TaskKind.GARRISON, c.position, c.position, POOL_SLOT + k),
                              worth * w.discount ** eta - moving - (sheltered_exposure if c.position != u.position else 0.0))
                if role is Role.ATTACKER and stats is not None and reserve and c.position in reserve:
                    attack = stats.attack_value * (defence.VETERAN if u.veteran else 1.0)
                    worth = st.counter_worth(attack) * reserve[c.position]
                    if worth > 0:
                        offer(u, Task(TaskKind.GARRISON, c.position, c.position, RESERVE_SLOT),
                              worth * w.discount ** eta - moving - (sheltered_exposure if c.position != u.position else 0.0))
            if out_charge and u.home_city in out_charge and u.position not in city_tiles:
                # ... and home from the field, where it makes its city unhappy: a place in the nearest city of ours,
                # worth the unhappiness it spares (WEARY_TURNS; the cost a task out there pays, in `offer`)
                homes = [k.position for k in belief.world.cities if _reachable(belief, u, k.position)]
                if homes and u.home_city is not None:
                    there = min(homes, key=lambda q: (belief.distance(u.position, q), q))
                    offer(u, Task(TaskKind.GARRISON, there, there, HOME_SLOT + u.id),
                          out_charge[u.home_city] * WEARY_TURNS * w.discount ** _eta(belief, u, there))
            for post in guard_posts:                  # ground worth holding in front of a threatened city
                if _reachable(belief, u, post.position):
                    # A post is worth at most what the city behind it stands to lose (its value runs with the threat
                    # in front, 500-1000 at a late war's front against a city of a few hundred), and a city's last
                    # guard goes out to one only for more than the danger it leaves behind - out there it can be
                    # bribed, and the city stands bare (b592 t468: Riflemen bribed away the turn Ravenna fell empty;
                    # b614: 11 of 27 falls held by nobody, the guards on posts worth more than their cities)
                    worth = post.value * quality
                    post_st = guarding_st if post.city == guarding else stands.get(post.city)
                    if post_st is not None:
                        worth = min(worth, post_st.exposure())
                    # ... and the city's own last guard holds it from inside: its post is worth no more than the guard
                    # inside takes off, the gate's rule below for a guard of another city (h577b/h578a/h578d b1113:
                    # Nagasaki's last Mech. Inf. went out to "picket for (98,82)" at risk 0.7-0.98 and the city fell
                    # held by nobody; 19 of 36 falls in h577a-h578d held by nobody)
                    if post.city == guarding:
                        worth = min(worth, leave_cost)
                    # A city nobody holds is held from its gate first: the post before it is worth no more to a
                    # guard that could hold it than the guard inside would take off, and pays the gate's loss as its
                    # last guard does (`gate_loss`; the city's own last guard pays it as `leave_cost` already) -
                    # 73 of 150 cities lost empty after t350 had a post in front of them listed the turn before
                    gate = 0.0
                    if post.city not in held_gates and holder and stats is not None \
                            and (gate_st := stands.get(post.city)) is not None:
                        gate = gate_st.gate_loss(defence.strength_of(stats, gate_st.ground, gate_st.walls, u.veteran,
                                                                     gate_st.horse))
                        worth = min(worth, gate)
                    offer(u, Task(TaskKind.PICKET, post.position, post.city),
                          worth * w.discount ** _eta(belief, u, post.position)
                          - leave_cost - (gate if post.city != guarding else 0.0) - sheltered_exposure)
        if risky_sites and role is Role.DEFENDER and any(e.id == u.id for e in escorts):
            for site, (danger, eta_s, stake, site_rate) in risky_sites.items():
                if belief.distance(u.position, site) > ESCORT_REACH or not _reachable(belief, u, site):
                    continue
                eta_g = _eta(belief, u, site)
                # what this guard walking to the site takes off the chance of losing the new city empty: its own
                # build's turns against the guard's walk beyond the settler's
                spared = founding_loss(danger, FOUND_OWN_GUARD, site_rate) \
                    - founding_loss(danger, max(0.0, eta_g - eta_s), site_rate)
                if spared > 0.0:
                    offer(u, Task(TaskKind.PICKET, site), stake * spared * w.discount ** eta_g - leave_cost)
        if campaign is not None:
            _campaign(u, role, stats, leave_cost, campaign, attack_shares, last_resort)
        for side, side_shares in others:
            _campaign(u, role, stats, leave_cost, side, side_shares, False)
        if role is Role.AIR and stats is not None:
            _air(u, stats)
        if role is Role.SHIP and stats is not None and Ability.CARRIES_AIR in stats.abilities:
            _carrier(u)
        if role is Role.DIPLOMAT and campaign is not None and stats is not None and stats.key is UnitKey.SPY \
                and (wall_agents or campaign.stage is not Stage.GATHER) and not campaign.overseas:
            # a spy with the force: on the day of the strike it goes in for the walls (bot.sabotage_walls), which
            # treble every defender against our ground units
            aimed_at = belief.foreign_city_at(campaign.target)
            walls = campaign_mod.walls_expected(belief, aimed_at) if aimed_at is not None else 0.0
            worth = WALL_SPY_SHARE * campaign.value * walls * w.discount ** _eta(belief, u, campaign.siege)
            if worth > 0:
                offer(u, Task(TaskKind.ESCORT, campaign.siege, campaign.target), worth)
        if role is Role.DIPLOMAT and campaign is not None and stats is not None and stats.key is not UnitKey.SPY \
                and wall_diplomats and campaign.target in wall_diplomats and not campaign.overseas:
            # H179 rev 4: Diplomats walk with the force for the walls - at the rally while it gathers, at the siege
            # once it marches - each place worth what one more takes off the walls for the strike, net of the
            # Diplomat (bot.wall_diplomat_gain); on the day they go in at random (bot.diplomats_at_walls)
            spot = campaign.rally_point() if campaign.stage is Stage.GATHER else campaign.siege
            for k, net in enumerate(wall_diplomats[campaign.target]):
                if net > 0:
                    offer(u, Task(TaskKind.ESCORT, spot, campaign.target, WALL_DIPLOMAT_SLOT + k),
                          net * w.discount ** _eta(belief, u, spot))
        if role is Role.DIPLOMAT:
            # An agent's errand is to go inside and count what the map cannot show. It is worth most where a
            # campaign is about to pick its force, and a little anywhere, because what is learnt keeps.
            for foreign in belief.world.known_cities:
                if foreign.owner == belief.my_civ or not _reachable(belief, u, foreign.position):
                    continue
                marching = campaign is not None and campaign.target == foreign.position
                worth = intelligence.worth_of_looking(belief, foreign, w, marching)
                if honest_looks and stats is not None and stats.key is not UnitKey.SPY:
                    worth -= stats.cost / max(1e-9, w.security)   # H145: the Diplomat the look spends
                worth = max(worth, embassies.get(foreign.owner, 0.0))
                if dear_looks and stats is not None and stats.key is UnitKey.SPY and foreign.position in dear_looks:
                    # H170 rev 4: a city found too dear with nothing seen inside - a Spy (not spent by a look) goes
                    # in to see whether a riot would open it (bot.riot_errands)
                    worth = max(worth, dear_looks[foreign.position] / max(1e-9, w.security))
                if siege_looks and stats is not None and foreign.position in siege_looks:
                    # H179 rev 2: a city found too dear with nothing seen inside - an agent's look is worth the siege
                    # it may find (bot.siege_errands), less the Diplomat it spends (a Spy comes back)
                    spent = 0.0 if stats.key is UnitKey.SPY else stats.cost * w.shields
                    worth = max(worth, (siege_looks[foreign.position] - spent) / max(1e-9, w.security))
                if worth > 0.0:
                    look = worth * w.security * w.discount ** _eta(belief, u, foreign.position)
                    offer(u, Task(TaskKind.LOOK, foreign.position, foreign.position), look)
            # ... and the unknown land of its continent: it walks two tiles a turn past every zone of control, where
            # a guard sent out is wanted back in its city the turn after - worth what the land it opens is taken to
            # hold (`explore_worth`), so an errand worth more comes first and one worth less waits for the walk.
            # Never to a tile it would flee from (tactics.FLEE_THREAT: it cannot defend itself).
            if hidden is not None and stats is not None:
                for target in _scout_spots(u, _frontier(u), stats.moves, True):
                    offer(u, Task(TaskKind.EXPLORE, target),
                          _scout_worth(target, hidden, stats.moves, True, brake_of.get(u.id, 0.0))
                          * w.discount ** _eta(belief, u, target))
        if role is Role.DIPLOMAT and circuits:
            # H145: the agents walk past the foreign cities not watched lately - new cities and massing armies are
            # seen only where a unit of ours looks
            for city_at, (spot, worth) in circuits.items():
                if _reachable(belief, u, spot):
                    offer(u, Task(TaskKind.EXPLORE, spot, city_at, leg=CIRCUIT_LEG),
                          worth * w.discount ** _eta(belief, u, spot))
        if role is Role.DIPLOMAT and espionage:
            # a mission against a rival in the space race (bot.espionage_targets): its ship's yards sabotaged, its
            # advances stolen for the weapons the last resort wants
            for at, (mission, worth) in espionage.items():
                if mission in (RIOT_LEG, RIOT_NOW_LEG, SIEGE_SPY_LEG) and u.kind.key is not UnitKey.SPY:
                    continue                              # H170 rev 2: only a Spy wrecks a building of its choice
                if mission == SIEGE_LEG and u.kind.key is UnitKey.SPY:
                    continue                              # H179: a Spy picks its building (H170), the siege's odds a Diplomat's
                if mission == STEAL_SPY_LEG and u.kind.key is not UnitKey.SPY:
                    continue                              # H180 rev 2: a city robbed once offers a Diplomat no theft
                if _reachable(belief, u, at):
                    # what it nets on arrival, where it arrives; the agent lost on the way where it does not
                    kept = walk_kept(belief, at, belief.distance(u.position, at), stats.moves if stats else 1,
                                     u.position)
                    lost = (1.0 - kept) * (stats.cost if stats else intelligence.AGENT_COST) * w.shields
                    offer(u, Task(TaskKind.ESPIONAGE, at, at, leg=mission),
                          (worth * kept - lost) * w.discount ** _eta(belief, u, at))
        if role is Role.DIPLOMAT:
            # ... or stands in one of ours: what it stops there, and what it may do later (watch_worth)
            for c in belief.world.cities:
                kept_for = watch[c.position] * watch_share(u.kind) \
                    + option_of.get(u.id, 0.0) * (1.0 + at_hand[c.position])
                if kept_for > 0.0 and _reachable(belief, u, c.position):
                    offer(u, Task(TaskKind.WATCH, c.position, c.position),
                          kept_for * w.discount ** _eta(belief, u, c.position))
            # ... or with a lone unit of ours in the open that a hostile agent could bribe (cover_worths)
            for at, worth in covers.items():
                if _reachable(belief, u, at):
                    offer(u, Task(TaskKind.COVER, at), (worth + option_of.get(u.id, 0.0))
                          * w.discount ** _eta(belief, u, at))
        if role is Role.DIPLOMAT and treasury >= SUBVERT_GOLD:
            # A city may be bought rather than besieged: the agent walks in and the game names the price - at war, or
            # with gold to spare from a people at peace too (twice the price, no incident). The cheaper the city the
            # more it is worth a gold: many small cities rather than the dearest one in reach.
            for foreign, price in buyable:
                if not _reachable(belief, u, foreign.position):
                    continue
                aimed = campaign is not None and campaign.target == foreign.position
                held = (holds or {}).get(foreign.owner, 1.0)
                worth = buy_worth(belief, foreign, held) + (prizes or {}).get(foreign.position, 0.0) * held
                worth = max(campaign.value * w.expansion if aimed and campaign else 0.0,
                            worth * w.expansion - price * w.gold
                            - (betrayal or {}).get(foreign.owner, 0.0))
                offer(u, Task(TaskKind.SUBVERT, foreign.position, foreign.position),
                      worth * w.discount ** _eta(belief, u, foreign.position))
        delivers = False                                  # a caravan with goods to take somewhere (below)
        if role is Role.TRADER:
            # A caravan carries its shields to a wonder under way in another of our cities: the realm builds a wonder
            # with the industry of several cities at once, and the city that could have built it alone waits less.
            carried = stats.cost if stats else CARAVAN_SHIELDS
            for city, help in wonders.items():
                if _reachable(belief, u, city):
                    delivers = True                   # (a bar across the way passes: no reason to break it up)
                    offer(u, Task(TaskKind.DELIVER, city, city),
                          carried * help.per_shield * HELP_SHARE * w.discount ** _eta(belief, u, city))
            # A trade route, with the cities it could be set up with worth the most (trade.py: the payment on arrival
            # and the route's trade for years, less the walk). Measured from its home city, where the route starts:
            # measured from where the caravan stood, the farthest city changed as it walked (b009). The city it walks
            # to already is offered too, so that it keeps it unless another is worth far more (CARAVAN_MARGIN).
            valued: list[tuple[float, Position]] = []
            by_pay: dict[Position, float] = {}              # H238: ... and by what the game pays
            for spot, spot_size, abroad in partners:
                if belief.distance(u.home_city or u.position, spot) >= TRADE_DISTANCE and _reachable(belief, u, spot):
                    delivers = True
                    if walled(u, spot):
                        continue
                    walk = _eta(belief, u, spot) * (FOREIGN_WALK if abroad else 1.0)
                    r = route(belief, u.home_city or u.position, spot, spot_size, abroad, outlook, u.kind.key is UnitKey.FREIGHT)
                    valued.append((trade.worth(r, w, walk), spot))
                    if outlook.as_paid:
                        by_pay[spot] = trade.as_paid(trade.as_shown(r, outlook.trades.get(u.home_city or u.position), outlook.trades.get(spot)),
                                                     w, _eta(belief, u, spot))
            if outlook.as_paid:
                valued = trade.reordered(valued, by_pay)
            prev = previous.get(u.id)
            going = prev.task.target if prev is not None and prev.task.kind is TaskKind.DELIVER \
                and prev.task.leg == TRADE else None
            valued.sort(key=lambda vk: (-vk[0], vk[1]))
            for value, spot in valued[:ROUTE_CHOICES] + [vk for vk in valued[ROUTE_CHOICES:] if vk[1] == going]:
                delivers = True
                offer(u, Task(TaskKind.DELIVER, spot, spot, leg=TRADE), value)
        if role in (Role.EXPLORER, Role.DEFENDER, Role.ATTACKER):
            # A village within reach is worth a detour: gold, an advance, a unit or a tribe, before another people
            # takes it (the guides: pop every hut you can early, keeping a move to deal with what comes out)
            huts = [t.position for t in belief.world.map.tiles.values() if t.hut
                    and belief.distance(u.position, t.position) <= HUT_REACH and _reachable(belief, u, t.position)
                    and not boxed_out(u, t.position)]
            if huts:
                village = min(huts, key=lambda p: (belief.distance(u.position, p), p))
                early = 3.0 if belief.turn < EARLY_TURNS else 1.0
                offer(u, Task(TaskKind.EXPLORE, village, leg="village"),
                      HUT_WORTH * early * w.discount ** _eta(belief, u, village) - bound_cost)
            frontier = _frontier(u)
            if frontier:
                target = min(frontier, key=lambda p: (belief.distance(u.position, p), p))
                worth = land_explore_worth(belief, w, target, role is Role.EXPLORER)
                if hidden is not None and role is Role.EXPLORER and stats is not None:
                    # (H132: one that explores for good, by what the land it opens holds - the agent's reckoning)
                    target = next(iter(_scout_spots(u, frontier, stats.moves, False)), target)
                    worth = _scout_worth(target, hidden, stats.moves, False, brake_of.get(u.id, 0.0))
                if sweep > 0.0 and role is Role.ATTACKER and stats is not None:
                    # (H154: no war winnable - the next targets lie in the land not yet seen)
                    for goal, swept in _sweep_goals(u, frontier, stats.moves):
                        if swept > worth and goal != target:
                            offer(u, Task(TaskKind.EXPLORE, goal), swept * w.discount ** _eta(belief, u, goal) - bound_cost)
                        elif swept > worth:
                            worth = swept
                if quiet_start(belief) and (not scouting or u.id in scouting):
                    # nobody about yet: the sites of the next cities are what is worth finding, and a guard standing
                    # in the capital against no one finds none (the first Warriors kept Rome while its settler waited)
                    # - one scout: a second guard is the city's (b607: the guard built after the scout walked out too)
                    worth = max(worth, SCOUT_WORTH)
                # (a guard bought for the city it stands in pays what the city loses without it, as on a post: b715
                # t386 a Mech. Inf. bought for (54,24) the turn before was sent exploring)
                offer(u, Task(TaskKind.EXPLORE, target), worth * w.discount ** _eta(belief, u, target) - bound_cost)
        # a caravan with somewhere to take its goods is not broken up: its whole cost goes into a wonder, or a route
        # pays for good, where breaking it up gives a city half (the campaign's caravans were built for a wonder and
        # broken up as they came out, 674 of them: the wonder's worth a shield and the break-up's shields do not
        # compare, so the one does not stand against the other)
        # what keeping this unit costs its home city a turn, as the city window shows it (unit_keep): what giving it
        # up saves, and the room it gives back
        keep = unit_keep(belief, u, upkeep, support)
        freed = (guard_room or {}).get(u.home_city, 0.0) if u.home_city is not None and keep > 0.0 else 0.0
        # the attackers kept between the campaigns: all of them under the last resort or keep_arms (a rival's ship, the
        # berserk people), under a conquest prospect only those whose own option pays their keep (one reckoning with
        # the stranded pick below)
        arms_kept = last_resort or keep_arms or (arms_prospect and role in (Role.ATTACKER, Role.AIR) and (
            role is Role.AIR or stats is None
            or (kept_for_option(arms_pick(belief, u, stats.cost, keep, w, land_odds, lift_odds))
                and (arms_for is None or u.id in arms_for))))
        if role is not Role.SHIP and (role is not Role.SETTLER or spare_of(u) > 0.0 or freed > 0.0) \
                and not (role is Role.TRADER and delivers):
            # Keeping a unit costs shields every turn, so standing idle is not free - it is the one offer that is
            # worth less than nothing. A unit with no work worth doing is better given to a city: a settler joins
            # its people, anyone else is broken up for half its shields, and either way the upkeep stops.
            cost = stats.cost if stats else 20.0
            refuges = sorted((r for r in belief.world.cities if _reachable(belief, u, r.position)
                              and not boxed_out(u, r.position)),
                             key=lambda r: (belief.distance(u.position, r.position), r.position))[:RETIRE_CITIES]
            # A fighting unit is not given up while enemies are about: a spare guard today is tomorrow's garrison
            # (three of four guards of the Germans' last city were broken up, at war). Nor is a settler while the
            # realm is young: the second settler of the start joined the capital because the turn's one site was
            # just taken, and the next turn's plan would have had others.
            military = role in (Role.DEFENDER, Role.ATTACKER, Role.AIR)
            at_war = any(Treaty.WAR in p.treaties or Treaty.VENDETTA in p.treaties for p in belief.world.powers)
            # ... nor while a city within reach is short of defence: b176's Viroconium, at 52 % against raging hordes,
            # sent its Warriors off to be broken up in Veii and fell two turns later with nobody inside
            # - counted only where this unit could fill the shortfall (`fills`) or a campaign in reach wants it (its
            # share of a strike: the option kept for it): ten veteran Cannon (D1) with no campaign kept 66 turns on an
            # open tile beside Genoa for its want of one guard (b1206 t454-520), a want only a defender meets
            campaign_wants = any(sh.get(u.id, 0.0) > 0.0 for sh in shares_of.values())
            short = military and any(st.shortfall > 0 and st.risk() >= RETIRE_RISK
                                     and belief.distance(st.position, u.position) <= defence.REINFORCE_REACH
                                     and (campaign_wants or fills(st, stats, u.veteran))
                                     for st in stands.values())
            # ... nor any attacker while the last resort is on or a rival's ship is feared (keep_arms): the force sails
            # in trips of the fleet, and the attackers left ashore for the next trip were broken up in the meantime
            # (b237: three Artillery)
            # ... but under H38 an old guard behind a guard of its day, in a city that stays held without it, is broken
            # up there whatever is about: the guard of its day was bought for the break-up (`modern_gain` counts the
            # keep saved), and with the veto none ever was - units a city 2.69 on the arm against 1.86 off
            # - and only where the city pays for it (unit_keep): a guard that costs nothing saves no keep, and the
            # break-up gave up b1211 s2's Fanatics under Fundamentalism behind a guard of their day all the same
            # (21 in ~50 min after e593e7a1, #630 the turn it came out; pass 666)
            behind = False
            # (Marines attack harder than they defend and count as attackers: guards all the same)
            if modern is not None and role in (Role.DEFENDER, Role.ATTACKER) and stats is not None and keep > 0.0 \
                    and not (arms_kept and role is Role.ATTACKER) \
                    and (standing := stands.get(u.position)) is not None and len(standing.guards) > 1:
                own = defence.strength_of(stats, standing.ground, standing.walls, u.veteran, standing.horse)
                behind = own < standing.guards[0] and standing.need <= standing.strength - own + standing.support
            if behind:
                refuges = [r for r in refuges if r.position == u.position]
            elif (military and (short or belief.threatened(u.position) or any(belief.threatened(r.position) for r in refuges))) \
                    or (role is Role.AIR and at_war) or (arms_kept and role in (Role.ATTACKER, Role.AIR)):
                refuges = []
            elif military and keep <= 0.0:
                # ... nor a fighter that costs nothing to keep (unit_keep: a type free under the government, a home
                # within its free allowance): idle it is not worth less than nothing, and the break-up's half of its
                # shields gives up the whole unit for no upkeep saved (b1211 s2 broke up Fanatics under
                # Fundamentalism at 13-15, pass 664)
                refuges = []
            for refuge in refuges:
                leave = _eta(belief, u, refuge.position)
                can_join = role is Role.SETTLER and refuge.size < GROWS_UNTIL
                # a settler joining gives the city a citizen (value.citizen_worth): worth far more than its shields
                # broken up in a young city - the realms broke up hundreds of workers and joined a handful
                yields = citizen_worth(refuge.size, GROWS_UNTIL, w.discount, left=w.turns_left) * w.shields \
                    if can_join else DISBAND_SHARE * cost * w.shields
                # a settler eats from its city besides (one food a turn, two under a republic - the government's rule)
                eats = settler_food(belief.government) * w.food if role is Role.SETTLER else 0.0
                # what its home city pays for it (unit_keep) - the price a guard to be built is charged too
                saved = keep_worth(keep, w, leave) + annuity(eats, w.discount, start_in=leave, left=w.turns_left)
                worth = yields * w.discount ** leave + saved
                # (a settler given up in a young realm gives up the city it may yet found: the premium on founding
                # weighs against it - the start's second settler joined the capital the turn its one site was taken)
                # (never for less than keeping it for the site yet to come, work or no work)
                # ... and the room its upkeep gives back to a home city standing empty at risk: its guard is kept
                own = worth * (spare_of(u) if role is Role.SETTLER else 1.0) + freed * w.discount ** leave
                if not (role is Role.SETTLER and own <= wait):
                    # (and a guard bought for its city is not broken up for less than the city loses: b715 s2 t379
                    # three Riflemen bought the turn before offered to be broken up at 32-40)
                    offer(u, Task(TaskKind.RETIRE, refuge.position, refuge.position),
                          own - max(bound_cost, away_cost))
        if role in (Role.DEFENDER, Role.ATTACKER) and stats is not None and stats.domain is Domain.GROUND \
                and not enlisted and not any(sh.get(u.id, 0.0) > 0.0 for sh in shares_of.values()) \
                and (inn := shelter_city(belief, u, _reachable, boxed_out)) is not None:
            # An idle fighter in the open waits in the nearest city of ours, not out there: in the open the whole
            # stack dies with the one defender that loses (the game's rule), in a city each unit stands for itself -
            # the waiting force's exposure (operation.WAIT_RISK of its shields a turn) saved for as long as it waits.
            # It stays as idle (a HOLD) for the campaigns to enlist; one a campaign in reach wants (its share of a
            # strike) or has enlisted waits where the campaign's plan puts it. b1206: ten Cannon on (70,40), 66 turns.
            eta = _eta(belief, u, inn)
            offer(u, Task(TaskKind.HOLD, inn, inn, leg=SHELTER_HOLD),
                  annuity(stats.cost * operation.WAIT_RISK * w.shields, w.discount, start_in=eta, left=w.turns_left)
                  - max(bound_cost, away_cost))
        if role in (Role.DEFENDER, Role.ATTACKER) and stats is not None and stats.domain is Domain.GROUND \
                and not enlisted and not any(sh.get(u.id, 0.0) > 0.0 for sh in shares_of.values()) \
                and not (arms_kept and role is Role.ATTACKER) \
                and stranded(belief, u) and (role is Role.ATTACKER or not belief.threatened(u.position)):
            # A fighter idle on a land with no city of ours has no refuge to walk to and no port of ours to be lifted
            # from: kept, it costs its upkeep to the game's end for what a campaign on that land would have of it
            # there (its cost at that campaign's odds); given up where it stands, nothing comes back and the upkeep
            # stops (stranded_pick). b1197 s3: 16 fortified on (102,38) on the Romans' land, at peace, t530 on.
            # A threat there keeps a defender (its stack may yet hold the tile), not an attacker: it guards nothing,
            # and the exposure is one more cost of keeping it (b1197 s3's 13 Cannon at threat 24.6 beside Palmyra,
            # option 0, held by the threat alone, pass 663).
            pick = arms_pick(belief, u, stats.cost, keep, w, land_odds, lift_odds) \
                if arms_for is None or u.id in arms_for or role is not Role.ATTACKER \
                else stranded_pick(stats.cost, keep, w, 0.0)      # (H153: surplus to the wars - no option)
            offer(u, Task(TaskKind.RETIRE, u.position, u.position, leg=STRANDED_DISBAND),
                  pick.disband - max(bound_cost, away_cost))
        # H132: an agent in a city of ours with no watch left to stand is at hand there all the same - the option is
        # its own wherever it stands (a city has one watch, taken first where it is free; outside a city it walks
        # to one's)
        at_hand_here = option_of.get(u.id, 0.0) if u.position in city_tiles else 0.0
        offer(u, Task(TaskKind.HOLD), max(HOLD_WORTH, at_hand_here - HOLD_WORTH))

    # --- greedy assignment ------------------------------------------------------------------------
    candidates.sort(key=lambda c: (-c[0], c[1], str(c[2])))
    wanted_explorers = 1 + (SWEEP_EXPLORERS if sweep > 0.0 else 0)   # military units that explore (dedicated
                                                                      # explorers are not counted)
    taken_units: set[int] = set()
    given_up: Counter[Position] = Counter()        # H223: our cities' fighters given up for their keep, by home
    taken_slots: set[tuple[str, int]] = set()      # (kind:city, slot)
    claimed_sites: list[Position] = []
    explore_targets: list[Position] = []
    carried_to: dict[Position, int] = {}           # wonder city → shields the caravans given it carry
    military_explorers = 0
    out: dict[int, Assignment] = dict(at_work)
    for a in at_work.values():                  # their places in the crews are taken
        assert a.task.target is not None
        taken_slots.add((f"work:{a.task.target.x},{a.task.target.y}:{a.task.leg}", a.task.slot))
    # one remaking of the land a tile (improvements.RESHAPING): the one under way - a crew's, or one the map shows
    # by a unit this plan does not move - or else the first taken below
    planned = {u.id for u in units}
    reshaping = improvements.reshaping_under_way(
        ((a.task.target, a.task.leg) for a in at_work.values() if a.task.target is not None and a.task.leg),
        (u for u in belief.world.units if u.id not in at_work and u.id not in planned))
    by_id = {u.id: u for u in units}
    # A city's last guard leaves it only for more than the city loses standing bare (`leave_cost`, above) - but each
    # guard's offers were priced with the others inside, and two guards of one city went out together, each charged
    # what the city loses without it while the other stayed (h578a t437-438: Cherbourg's #375 Mech. Inf. away and
    # #623, bought for it, out on its post - the city empty at risk 0.65 and the Persians' the next turn). The guard
    # that turns out the last to go has its offer charged what the city loses bare against it alone inside
    # (`gate_loss`, less what the offer paid already) and comes back at that value in its place in the order (in
    # its city's own post's case at no more than nothing, the rule for the last guard above).
    staying = Counter(defenders_in)                # the guards of each city not sent out of it yet
    repriced: list[tuple[float, int, str, int, Task]] = []
    seq = itertools.count()

    left_in: dict[Position, Standing] = {}         # our cities less the guards given up out of them so far

    def _worth_breaking_up(u: Unit) -> bool:
        """Whether breaking up this guard brings what the city it stands in loses by it, those given up before it gone -
        its keep, its shields given back and the room it makes at home (`guard_room`); any other unit: yes. Its place in
        the city is offered on the risk curve alone, while one more like it is asked of the yards by the guards' duel
        where that is more: a threatened city's extra guard went for less than another was built for."""
        st = left_in.get(u.position, stands.get(u.position))
        guard = guard_inside(belief, u, st, upkeep, support, w) if st is not None else None
        if st is None or guard is None:
            return True
        made = (guard_room or {}).get(u.home_city, 0.0) if u.home_city is not None and guard.keep > 0.0 else 0.0
        gone = break_up(st, guard)
        if gone.brings + made < gone.worth:
            return False
        left_in[u.position] = st.without(guard.strength)
        return True

    def _leaves(u: Unit, task: Task) -> bool:
        return u.position in city_tiles and belief.role(u) is Role.DEFENDER and task.kind is not TaskKind.HOLD \
            and not (task.kind is TaskKind.GARRISON and task.city == u.position)

    def _in_order() -> Iterator[tuple[float, int, Task, bool]]:
        i = 0
        while i < len(candidates) or repriced:
            if repriced and (i >= len(candidates)
                             or repriced[0][:3] < (-candidates[i][0], candidates[i][1], str(candidates[i][2]))):
                neg, r_uid, _, _, r_task = heapq.heappop(repriced)
                yield -neg, r_uid, r_task, True
            else:
                value, c_uid, c_task = candidates[i]
                i += 1
                yield value, c_uid, c_task, False

    def _take(uid: int, u: Unit, task: Task, value: float) -> None:
        prev = previous.get(uid)
        keep = prev is not None and prev.unit_kind == u.kind and prev.task.same_goal(task)
        out[uid] = Assignment(uid, u.kind, task, value, prev.since_turn if keep and prev else belief.turn,
                              prev.origin if keep and prev else u.position)
        taken_units.add(uid)
        if _leaves(u, task):
            staying[u.position] -= 1

    # H111 rev 2: an escort's offer for a site no settler has claimed yet, held until a settler claims it (an offer
    # worth more than the settler's claim comes first in the order and was skipped for good: b1181 s2 t358-364 offered
    # 12.9 against claims of 1.3-5.8)
    held_escorts: dict[Position, list[tuple[float, int, Task]]] = {}
    # settlers held back from founding for work: those whose best site is worth least come last in the order below
    crew = hands + len(at_work)
    may_settle = hands                          # (no share held back for work: the settle and work offers decide)
    for value, uid, task, again in _in_order():
        if uid in taken_units:
            continue
        u = by_id[uid]
        if not again and defenders_in[u.position] > 1 and staying[u.position] == 1 and _leaves(u, task) \
                and (bare_st := stands.get(u.position)) is not None and (u_stats := belief.stats(u)) is not None:
            alone = defence.strength_of(u_stats, bare_st.ground, bare_st.walls, u.veteran, bare_st.horse)
            unpaid = bare_st.gate_loss(alone) - leave_charged.get(uid, 0.0)
            if unpaid > 0.0:
                # (its own city's post is worth no more than it takes off inside, as for the last guard above)
                again_worth = value - unpaid if not (task.kind is TaskKind.PICKET and task.city == u.position) \
                    else min(0.0, value - unpaid)
                heapq.heappush(repriced, (-again_worth, uid, str(task), next(seq), task))
                continue
        if task.kind is TaskKind.SETTLE:
            assert task.target is not None
            if any(belief.distance(task.target, s) < MIN_CITY_DISTANCE for s in claimed_sites) \
                    or len(claimed_sites) >= may_settle:
                continue
            claimed_sites.append(task.target)
            _take(uid, u, task, value)
            # the escort held for the site walks now, the best of them whose guard has not been given another task
            for e_value, e_uid, e_task in held_escorts.pop(task.target, []):
                e_key = (f"picket:{task.target.x},{task.target.y}", 0)
                if e_uid in taken_units or e_key in taken_slots:
                    continue
                taken_slots.add(e_key)
                _take(e_uid, by_id[e_uid], e_task, e_value)
                break
            continue
        elif task.kind is TaskKind.RETIRE and retire_paid and support is not None and u.home_city is not None \
                and u.home_city in support and belief.role(u) in (Role.DEFENDER, Role.ATTACKER, Role.AIR):
            # (a settler joins its city for the citizen, not for its keep)
            if given_up[u.home_city] >= support[u.home_city] or not _worth_breaking_up(u):
                continue
            given_up[u.home_city] += 1
        elif task.kind is TaskKind.RETIRE and not _worth_breaking_up(u):
            continue
        elif task.kind is TaskKind.WORK:
            assert task.target is not None
            key = (f"work:{task.target.x},{task.target.y}:{task.leg}", task.slot)
            if key in taken_slots or not reshaping.admits(task.target, task.leg):
                continue
            taken_slots.add(key)
            reshaping.take(task.target, task.leg)
        elif task.kind is TaskKind.INTERCEPT:
            assert task.aim is not None
            key = (f"intercept:{task.aim.x},{task.aim.y}", task.slot)
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.PICKET:
            assert task.target is not None
            # H111: an escort walks to a site only where a settler goes this turn - held until the claim comes
            if task.city is None and task.target in risky_sites and task.target not in claimed_sites:
                held_escorts.setdefault(task.target, []).append((value, uid, task))
                continue
            key = (f"picket:{task.target.x},{task.target.y}", 0)
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind in (TaskKind.GARRISON, TaskKind.ATTACK, TaskKind.ESCORT):
            assert task.city is not None
            key = (f"{task.kind.value}:{task.city}", task.slot)
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.CONTACT:
            assert task.city is not None
            seen = belief.foreign_city_at(task.city)
            key = (f"contact:{seen.owner if seen is not None else task.city}", 0)   # one unit per people to be met
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.ESPIONAGE:
            assert task.city is not None
            key = (f"espionage:{task.city}", 0)          # one agent a city at a time
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.EXPLORE and task.leg == CIRCUIT_LEG:
            key = (f"circuit:{task.city}", 0)            # H145: one agent past a city at a time
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.LOOK:
            assert task.city is not None
            key = (f"look:{task.city}", 0)               # one agent per city: two tell us nothing the first did not
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.SORTIE:
            assert task.target is not None
            # into a city the strikes go on while defenders are left; in the open the first win takes the stack
            limit = min(3, sum(1 for x in belief.sightings if x.position == task.target and x.seen_turn == belief.turn)) \
                if belief.foreign_city_at(task.target) is not None else 1
            key = (f"sortie:{task.target}", 0)
            flown = sum(1 for k in taken_slots if k[0] == key[0])
            if flown >= limit:
                continue
            taken_slots.add((key[0], flown))
        elif task.kind is TaskKind.WATCH:
            key = (f"watch:{task.city}", 0)              # one agent stands watch in a city
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.COVER:
            key = (f"cover:{task.target}", 0)            # one agent makes a stack of a lone unit
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.SUBVERT:
            assert task.city is not None
            key = (f"subvert:{task.city}", 0)            # one agent per city: the first buys it or finds it not for sale
            if key in taken_slots:
                continue
            taken_slots.add(key)
        elif task.kind is TaskKind.DELIVER and task.leg == TRADE:
            pass                                         # routes to one city are as many as caravans reach it
        elif task.kind is TaskKind.DELIVER:
            assert task.city is not None
            stats = belief.stats(u)
            if carried_to.get(task.city, 0) >= wonders[task.city].shields:
                continue                                 # enough on its way: the rest would only wait in the city
            carried_to[task.city] = carried_to.get(task.city, 0) + (stats.cost if stats else CARAVAN_SHIELDS)
        elif task.kind is TaskKind.EXPLORE:
            assert task.target is not None
            if any(belief.distance(task.target, t) < EXPLORER_APART for t in explore_targets):
                continue
            if any(owner != uid and owner not in taken_units and belief.distance(task.target, t) < EXPLORER_APART
                   for t, owner in frontier_owner.items()):
                continue
            if belief.role(u) in (Role.DEFENDER, Role.ATTACKER):
                if military_explorers >= wanted_explorers:
                    continue
                military_explorers += 1
            explore_targets.append(task.target)
        _take(uid, u, task, value)

    # ... less the guards bought for the city in a neighbour and on their way to it (their own place, BOUND_SLOT):
    # counted only once inside, the city went on asking while they walked - b803 s2 (99,51) asked for 2 with #546
    # on its way, bought one itself and Caesarea a second for 450 gold, and the two over its need were broken up the
    # turn all three stood inside
    on_way = Counter(key for key, k in taken_slots if k >= BOUND_SLOT and key.startswith("garrison:"))
    missing = {c: max(0, sum(1 for k in range(n) if (f"garrison:{c}", k) not in taken_slots) - on_way[f"garrison:{c}"])
               for c, n in needs.items()}
    # a slot is taken by its assignee wherever it stands, but a city is guarded only by one inside or within
    # GUARD_EN_ROUTE (`guarded`, the builds' and the purchases' measure): an empty city at risk with its guard far
    # off asks for one all the same (b686 Pisae t93: no defender, risk 81 %, Needs.defenders empty, building Settlers
    # with 49 gold; taken by barbarians the next turn)
    for at in needs:
        if missing.get(at, 0) == 0 and (st := stands.get(at)) is not None and st.risk_seen() > 0.0 \
                and not guarded(belief, out, at):
            missing[at] = 1
    # H167: the slots filled by strength - each guard inside fills min(1, its strength / a typical guard's) of a
    # slot, and what is left short is asked where one more typical guard is still worth GARRISON_FLOOR against what
    # stands (`slot_shortfall`). Read on both arms (Allocation.weak_slots), asked on the arm (`slots_by_strength`).
    # b019 s4 Heidelburg t114: three Warriors filled the three slots of a city that "needs 15, has 7" at 55 % risk;
    # no guard was asked, its build never reviewed, and it fell to the barbarians at t116.
    weak_slots: list[tuple[Position, float, int, int]] = []
    for at, slots_n in needs.items():
        if (st := stands.get(at)) is None or not st.guards:
            continue
        by_strength, shortfall = slot_shortfall(st, slots_n)
        asked = max(0, shortfall - on_way[f"garrison:{at}"])
        if asked > missing.get(at, 0):
            weak_slots.append((at, by_strength, slots_n, asked))
            if slots_by_strength:
                missing[at] = asked
    replacing: set[Position] = set()    # the cities asking for a guard only to replace one they hold
    # a garrison of another age is replaced: where its weakest guard defends at less than OBSOLETE_SHARE of the best
    # defender we field, the city asks for one more - the broker builds it only where what it adds is worth its
    # price - and the old guard, its place taken by the stronger, is given up (RETIRE) like any unit without a place
    # (33 Phalanx and 10 Warriors kept cities of 1856 in the b237 replay). No stronger than the best we can build: with
    # one Musketeers come by some other way, 45 of b185 s1's 50 cities asked turn after turn for a better guard than
    # their Phalanx, their yards built another Phalanx, which mended nothing, and 83 units were 187 in 23 turns
    fielded = max((g.defense_value for x in units if belief.role(x) is Role.DEFENDER
                   and (g := belief.stats(x)) is not None), default=0.0)
    if best_guard > 0.0:
        fielded = min(fielded, best_guard)
    for at in needs:
        guards = [g.defense_value for uid, a in out.items() if a.task.kind is TaskKind.GARRISON and a.task.city == at
                  and (x := by_id.get(uid)) is not None and (g := belief.stats(x)) is not None]
        if guards and missing.get(at, 0) == 0 and min(guards) < OBSOLETE_SHARE * fielded:
            missing[at] = 1
            replacing.add(at)
    # H26: every city holds at least one guard of its day (the user's rule, campaigns-design section 11). Asked of the
    # best we can build, not of what we field: a realm that never built its first Riflemen asked nothing of anyone.
    of_another_age: set[Position] = set()
    modernise: dict[Position, tuple[UnitType, float]] = {}
    fortify: dict[Position, tuple[ImprovementKey, float]] = {}
    if best_guard > 0.0:
        for at in needs:
            guards = [g.defense_value for uid, a in out.items() if a.task.kind is TaskKind.GARRISON and a.task.city == at
                      and (x := by_id.get(uid)) is not None and (g := belief.stats(x)) is not None]
            if not guards:
                continue
            if modern is None:
                aged = max(guards) < CONTEMPORARY_SHARE * best_guard
            else:
                # H38: the cheapest remedy against the city's threat; two ages behind, replaced whatever (H26's rule)
                aged = max(guards) < AGE_FLOOR_SHARE * best_guard
                st = stands.get(at)
                cure = city_remedies(belief, st, modern) if st is not None else None
                if cure is not None and cure.modernise and cure.modern_kind is not None:
                    modernise[at] = (cure.modern_kind.kind, cure.modern_gain)
                    if missing.get(at, 0) == 0:
                        replacing.add(at)
                    missing[at] = max(1, missing.get(at, 0))
                    # a guard the threat pays for is of another age; one that saves upkeep
                    # only is built in its turn, as any build
                    aged = aged or cure.threatened
                elif cure is not None and cure.fortify and cure.work is not None:
                    fortify[at] = (cure.work, cure.work_gain)
            if aged:
                of_another_age.add(at)
                if missing.get(at, 0) == 0:
                    replacing.add(at)
                missing[at] = max(1, missing.get(at, 0))
    # good sites nobody walks to, that do not crowd each other, and that a settler from the nearest own city on the same
    # continent would take over improving land - valued the way the settlers themselves value them above
    # ... the alternative being the best job nobody has taken there (_job_left): a settler built for a site it would then
    # leave for a job costs a citizen for nothing
    engineer = new_worker is not None and new_worker.rate > 1.0
    left_from: dict[Position, float] = {}

    def _job_left(home: Position) -> float:
        """The best job nobody has taken, to a settler built in `home`: what it would do there instead of founding."""
        if home not in left_from:
            best = 0.0
            for j in work:
                if belief.continent(j.position) != belief.continent(home) or not reshaping.admits(j.position, j.order) \
                        or (j.order == UnitAction.TRANSFORM.value and not engineer):
                    continue
                place = next((k for k in range(MAX_CREW)
                              if (f"work:{j.position.x},{j.position.y}:{j.order}", k) not in taken_slots), None)
                if place is not None:
                    best = max(best, j.marginal(place + 1) * w.discount ** belief.distance(home, j.position))
            left_from[home] = best
        return left_from[home]

    free_sites = landless = outbid = cut_off = refused = 0
    open_sites: list[OpenSite] = []
    for p, v in sites:
        home = [c.position for c in belief.world.cities if belief.continent(c.position) == belief.continent(p)]
        if not home:
            landless += 1
            continue
        # ... nor a site a walker was refused a moment ago, which no settler that stands is offered either (`blocked`): b220 s1
        # (Prince) was refused the way to (9,11) at t105 and set two yards to Settlers for it at t106 and t108
        if p in blocked:
            refused += 1
            continue
        # ... nor a site no city of ours has a way to: the settler built for it would be refused it as those that stand are
        # (`walled`, `boxed_out`). b198 s1 (Prince) planned (69,13) first from turn 100 to 200 and never founded it: at t200 a
        # neighbour's zones of control barred its fifteen settlers from all eleven sites, and seven yards of 18 would
        # have built Settlers for them. Of the sites so barred three in four are barred ten turns on
        home = [c for c in home if belief.settler_way(c, p)]
        if not home:
            cut_off += 1
            continue
        nearest = min(home, key=lambda c: (belief.distance(c, p), c))
        walk = belief.distance(nearest, p)                    # settlers move one tile a turn
        founded = _city_worth(p, v)
        founded *= 1.0 / (1.0 + belief.path_threat(nearest, p) / 2 + belief.threat(p) / 2)
        paid = upkeep if support is None or nearest not in support else float(support[nearest] > 0)   # (unit_keep's)
        if founded <= 0.0 or founded * TRAVEL_DISCOUNT ** walk + _ended_keep(paid, walk) <= _job_left(nearest):
            outbid += 1
            continue
        if all(belief.distance(p, q) >= MIN_CITY_DISTANCE for q in claimed_sites):
            claimed_sites.append(p)
            free_sites += 1
            open_sites.append(OpenSite(p, founded))
    listed = (len(settlement.sites) + len(extra)) if settlement is not None else len(sites)
    site_count = SiteCount(listed, listed - len(sites), landless, outbid,
                           len(sites) - landless - outbid - cut_off - refused - free_sites, free_sites, cut_off, refused)
    cities = len(belief.world.cities)
    # the explorer need is met by a unit that explores for good: an Explorer, or one that has kept the task since an earlier turn. A
    # guard given the frontier for a turn and called back the next met the need for as long as two took turns
    # at it (within a turn too: the plan allocates twice), and a ship exploring the sea met it for the land.
    def explores(a: Assignment) -> bool:
        role = belief.role(by_id[a.unit_id]) if a.unit_id in by_id else None
        return a.task.kind is TaskKind.EXPLORE and role is not Role.SHIP and (
            role is Role.EXPLORER or a.since_turn < belief.turn)
    exploring = any(explores(a) for a in out.values())
    # the frontier a new explorer could reach: Nineveh built Warriors to explore, over and over, for a frontier every
    # unit sent to it had been refused - each was broken up at once and the need never went away
    frontier_left = explore and (any(p not in blocked for ps in frontier_by_continent.values() for p in ps)
                                 or any(p not in blocked for c in belief.my_continents for p in belief.frontier(c)))
    # ... and one worth more than the unit is worth broken up: Veii, early-b's great city, built Warriors to explore
    # every other turn for twenty turns, each broken up as it came out (retire 15, the frontier's worth less)
    explore_pays = not explore_offer or any(v > retire_offer.get(u, float("-inf")) for u, v in explore_offer.items())
    if frontier_left and explore_pays and not exploring:
        # ... and more than the unit built for it: an Explorer or an agent that came out to a frontier worth less
        # than its shields would be broken up like Veii's Warriors, at three times their cost
        scouts = [st.cost for st in belief.knowledge.units.values() if st.role in (Role.EXPLORER, Role.DIPLOMAT)]
        open_edge = {p for ps in frontier_by_continent.values() for p in ps if p not in blocked} \
            | {p for c in belief.my_continents for p in belief.frontier(c) if p not in blocked}
        explore_pays = not scouts or any(land_explore_worth(belief, w, p, True) > DISBAND_SHARE * min(scouts) * w.shields
                                         for p in sorted(open_edge))
    # while expanding, two thirds of the cities turn out settlers; the rest grow and build
    pump = max(2, cities * 2 // 3) if strategy.posture is Posture.EXPAND else max(1, cities // 2)
    settlers = min(free_sites, pump) if room else 0
    # sites still hidden in the unexplored land next to our cities' continents (the terrain model's expectation: the
    # unknown beyond a coast is mostly sea and hides none) - as the named sites, only where some city of ours has a way
    # to the edge: b199 s1 (Prince), its best sites behind a neighbour's zones of control, went on ordering
    # settlers for the unknown behind them, twelve sites' worth of land of which it could walk to two
    if room and cities > 0:
        home_continents = frozenset(n for town in belief.world.cities if (n := belief.continent(town.position)) is not None)
        hidden_sites = int(belief.hidden_land(home_continents, [c.position for c in belief.world.cities]) / TILES_PER_SITE)
        settlers = max(settlers, min(hidden_sites, pump if strategy.posture is Posture.EXPAND else 1))
    # (a settler standing idle is one at hand: what its site wants is the way there, not another settler. b547 t430: 30
    # Settlers on hold with no job or site in reach, Ur and Uruk still building and buying them)
    settlers = settlers_still_wanted(settlers, sum(1 for a in out.values() if a.task.kind is TaskKind.HOLD
                                                   and belief.role(by_id[a.unit_id]) is Role.SETTLER))
    sailing = any(a.task.kind is TaskKind.EXPLORE and belief.role(by_id[a.unit_id]) is Role.SHIP for a in out.values())
    my_seas = frozenset(sea for c in belief.world.cities for sea in belief.seas_at(c.position))
    open_seas = frozenset(sea for sea in my_seas if explore and belief.sea_frontier(sea))
    open_sea = bool(open_seas)
    # ... those whose unexplored edge a ship bound to the coast reaches along it from a port of ours on the sea - the
    # allocator's own test of a trireme's exploring walk (_sea_frontier). A coastal edge alone was not it: b1183 s2
    # bought Triremes "to explore the sea" t94-210 and kept 19 idle at t220-250, none offered a reachable edge, none
    # counted as a hull at hand, so the need stood
    coaster_moves = max((s.moves for s in belief.knowledge.units.values() if s.role is Role.SHIP
                         and Ability.STAYS_NEAR_LAND in s.abilities), default=1)
    coastal_seas: set[int] = set()
    for sea in open_seas:
        edge = frozenset(p for p in belief.sea_frontier(sea) if belief.is_coast(p)
                         and p not in belief.foreign_occupied)
        port = min((c.position for c in belief.world.cities if sea in belief.seas_at(c.position)), default=None)
        if edge and port is not None \
                and belief.coastal_path(port, edge.__contains__, max(1, coaster_moves), ferry.COAST_SEARCH) is not None:
            coastal_seas.add(sea)
    coastal_edges = bool(coastal_seas)
    # one ship explores the sea once the opening is over (coastal land borders unexplored sea, so the land frontier
    # alone never says the island is done)
    ships = 1 if open_sea and not sailing and (not frontier_left or belief.turn >= EARLY_TURNS) else 0
    # ... and under H67 (d) search_ships of them (more the more the search is worth) while the peoples' cities stay unseen (b801: 5-7 % of the map to t300)
    if finding > 0.0 and open_sea:
        # (a ship offered the search and left holding is a hull at hand all the same: another bought does not search)
        # (the kind first: `out` holds the settlers kept at their work, which are not in by_id - b917 t34 KeyError)
        at_sea = sum(1 for a in out.values()
                     if (a.task.kind is TaskKind.EXPLORE or a.task.kind is TaskKind.HOLD and a.unit_id in search_offered)
                     and belief.role(by_id[a.unit_id]) is Role.SHIP)
        ships = max(ships, campaign_mod.search_ships(finding, search_floor) - at_sea)
    # Another worker is worth what it adds to the work the plan has for the next turns, beyond what the workers there
    # are will do anyway (improvements.worker_gains): the jobs it gets done sooner, and those nobody would get to -
    # less what it costs to keep over that time and the citizen it takes. One gain per further worker, falling; the
    # cities weigh each against everything else they could build.
    # (the settlers on their way to found a city are no workforce: they do no job, and their citizen is a new city's,
    # not one out on the land - counted, the expansion's five or six settlers priced every worker out from the
    # early cases' turn 80 on, and the land of fourteen cities had four fields irrigated and no mine at turn 125)
    workforce = tuple(as_worker(belief, u) for u in belief.world.units if belief.role(u) is Role.SETTLER
                      and not (u.id in out and out[u.id].task.kind is TaskKind.SETTLE))
    gains = improvements.worker_gains(reckoned, workforce, new_worker or improvements.Worker(), to_jobs, keeping,
                                      horizon=life) if work else ()
    forecast = None
    if work:
        with_one = workforce + (new_worker or improvements.Worker(),)
        gross = improvements.forecast_value(reckoned, with_one, to_jobs, life) \
            - improvements.forecast_value(reckoned, workforce, to_jobs, life)
        forecast = WorkerForecast(gross, keeping - citizen_kept, citizen_kept, len(workforce), len(reckoned),
                                  sum(j.value for j in reckoned), life, reckoned[0].discount if reckoned else w.discount)
    attackers = 0
    tasks_now = [a.task for a in out.values()] + list((ferried or {}).values())    # (the force aboard is the force)
    if campaign is not None:
        # (the last resort's force is sized for berserk.SATURATION_ODDS by its one estimate - standing, bought and
        # built - and bids for no more: beyond it the realm's resources are free for other campaigns, the user
        # 2026-10-26; before, it wanted every attacker the treasury bought, turn after turn)
        attackers = max(0, campaign.force - sum(1 for t in tasks_now if t.kind is TaskKind.ATTACK
                                                and (not others or t.aim == campaign.target)))
    side_needs = tuple(CampaignNeed(side.target, max(0, side.force - sum(
        1 for t in tasks_now if t.kind is TaskKind.ATTACK and t.aim == side.target)), side.staging,
        side.value, force=side.force) for side, _ in others)
    # H149: an attacker standing idle is one the yards need not build (b014: in 167 of the 278 turns with 20 or
    # more attackers idle the cities were still asked for attackers - 160 stood by at t325, 10,000 gold bought);
    # read on both arms (`nets`, said by the bot), the asks lowered only where `idle_net`
    idle_by_land = {u.id: belief.continent(u.position) for u in belief.world.units
                    if belief.role(u) is Role.ATTACKER and u.id not in reserved
                    and (u.id not in out or out[u.id].task.doing is TaskKind.HOLD)}

    def barred(target: Position) -> set[int]:
        # (and those the turn's first pass withheld: h149s4a t292-306 "offered over 27, 0 took it, withheld {}" - the
        # second pass offered nothing and the zones' idle were netted as cover, pass 89)
        return set().union(*withheld.get(target, {}).values(), (withheld_before or {}).get(target, frozenset()))
    nets: list[tuple[Position, int, int]] = []
    if campaign is not None:
        bar = barred(campaign.target)
        land = belief.continent(campaign.staging)
        if zones_counted and not campaign.overseas and attackers > 0:
            # H173: an idle attacker whose way to the siege the zones bar is no cover - its march would be withheld
            # as "zones" (b017 s1 Marathon t341-349: "cover 4 - asked of the yards 0", then "0 took it, withheld 3
            # zones"); only those on the staging land are tried, one zone flood a region
            on_land = [u for u in belief.world.units if idle_by_land.get(u.id) == land]
            bar |= {u.id for u in on_land if not belief.zone_reachable(u, campaign.siege)}
        left, idle_by_land = idle_netted(attackers, land, idle_by_land, bar)
        if left < attackers:
            nets.append((campaign.target, attackers, left))
        if idle_net:
            attackers = left
    netted: list[CampaignNeed] = []
    for need in side_needs:
        left, idle_by_land = idle_netted(need.attackers, belief.continent(need.staging), idle_by_land,
                                         barred(need.target))
        if left < need.attackers:
            nets.append((need.target, need.attackers, left))
        netted.append(replace(need, attackers=left))
    if idle_net:
        side_needs = tuple(netted)
    # An agent is worth building where a look would be worth more than the agent costs and nobody is on the way - and
    # where one can walk: an agent is given only cities on its own landmass (_reachable), so one built for a city
    # across the sea found no errand and was disbanded as it came out (bulk runs: Diplomats built and retired at once).
    looking = {a.task.city for a in out.values() if a.task.kind is TaskKind.LOOK}
    ours = {belief.continent(c.position) for c in belief.world.cities} - {None}
    agents = sum(1 for k in belief.world.known_cities
                 if k.owner != belief.my_civ and k.position not in looking and belief.continent(k.position) in ours
                 and intelligence.worth_of_looking(belief, k, w, campaign is not None and campaign.target == k.position)
                 > intelligence.AGENT_COST)
    # H180 rev 2: a theft at war no agent is on (bot.war_steal_targets, on its arm only) on a landmass of ours - an
    # agent is built for it, a few at a time (b017-t520's pair: one theft in 15 turns with 35 cities offered and the
    # realm's agents all on other errands)
    serving = {a.task.target for a in out.values() if a.task.kind is TaskKind.ESPIONAGE}
    # ... priced at what reaches the city from our nearest city (walk_kept: a far one's agents die on the way)
    thefts: dict[Position, float] = {}
    for at, (mission, worth) in (espionage or {}).items():
        if mission != STEAL_LEG or at in serving or belief.continent(at) not in ours:
            continue
        kept = walk_kept(belief, at, min((belief.distance(c.position, at) for c in belief.world.cities),
                                         default=WALK_DANGER), AGENT_MOVES)
        if (net := worth * kept - (1.0 - kept) * intelligence.AGENT_COST * w.shields) > 0.0:
            thefts[at] = net
    agents += min(STEAL_BUILDS, len(thefts))
    # ... and one for an embassy wanted, where no agent stands free at home to be shipped or walked to it
    # (one out exploring is not at hand)
    # ... nor one on an errand of its own or held by an operation: only an agent standing by serves it, and how
    # many agents the realm has does not answer an embassy wanted (the brake is on exploring alone)
    away = {u.id for u in belief.world.units
            if (u.id in reserved or (u.id in out and out[u.id].task.kind not in STANDING_BY))}
    if embassies and not looking and not any(belief.role(u) is Role.DIPLOMAT and u.id not in away
                                             for u in belief.world.units):
        agents += 1
    elif any(worth >= EMBASSY_BERSERK_WORTH for worth in embassies.values()) and not any(
            a.task.kind is TaskKind.LOOK and (looked := belief.world.known_city_at(a.task.target)) is not None
            and embassies.get(looked.owner, 0.0) >= EMBASSY_BERSERK_WORTH for a in out.values() if a.task.target is not None):
        agents += 1
    errands: dict[Position, float] = {}
    scout_needs: dict[Position, tuple[Scout, ...]] = {}
    overseas: tuple[tuple[Position, float], ...] = ()
    stranded_scouts: frozenset[int] = frozenset()
    if (veiled := hidden) is not None:
        # H132: the agent's build at the allocator's own offer - the looks and the embassies nobody walks to (one
        # agent a people for its embassy), from each city of ours after the walk
        sought = {k.owner for k in belief.world.known_cities if k.position in looking}
        sights = {
            k.position: max(intelligence.worth_of_looking(belief, k, w, campaign is not None and campaign.target == k.position),
                            embassies.get(k.owner, 0.0) if k.owner not in sought else 0.0) * w.security
            for k in belief.world.known_cities if k.owner != belief.my_civ and k.position not in looking}
        for at, worth in sorted(thefts.items(), key=lambda t: (-t[1], t[0]))[:STEAL_BUILDS]:
            sights[at] = max(sights.get(at, 0.0), worth)      # H180 rev 2: the theft, where it is worth more
        errands = agent_watches(belief, w, sights)
        # ... and the explorer's: the open frontiers no unit exploring for good is at, each apart from the others
        # by an explorer's window, that are worth more than the scout broken up as it comes out
        kinds = [st for st in belief.knowledge.units.values() if st.role in (Role.EXPLORER, Role.DIPLOMAT)]
        explored_at = [a.task.target for a in out.values()
                       if a.task.kind is TaskKind.EXPLORE and a.task.target is not None
                       and a.unit_id in by_id and belief.role(by_id[a.unit_id]) in (Role.EXPLORER, Role.DIPLOMAT)]
        apart = 2 * campaign_mod.SEARCH_SIGHT + 1
        if kinds and explore:
            moves = max(st.moves for st in kinds)
            least = DISBAND_SHARE * min(st.cost for st in kinds) * w.shields
            next_brake = agent_brake(scouts_kept, wanted_agents)      # (the one built next: the broker's own)
            for mainland in sorted(belief.my_continents):
                rim = [p for p in belief.frontier(mainland) if p not in blocked
                       and all(belief.distance(p, q) >= apart for q in explored_at)]
                open_spots: list[Position] = []
                for p in sorted(rim, key=lambda p: (-_scout_worth(p, veiled, moves, True, next_brake), p)):
                    if _scout_worth(p, veiled, moves, True, next_brake) <= least or len(open_spots) == SCOUT_SPOTS * 2:
                        break
                    if all(belief.distance(p, q) >= apart for q in open_spots) and not _flees(p):
                        open_spots.append(p)
                # ... less one for each such unit at hand on the land - standing watch or by, about to be broken up:
                # it is offered the frontier before one is built for it (a unit is named SCOUT_SPOTS of them a turn)
                idle_here = sum(1 for x in units if belief.role(x) in (Role.EXPLORER, Role.DIPLOMAT)
                                   and belief.continent(x.position) == mainland
                                   and (x.id not in out or out[x.id].task.kind in STANDING_BY))
                open_spots = open_spots[idle_here:]
                for c in belief.world.cities:
                    if belief.continent(c.position) != mainland or not open_spots:
                        continue
                    # (in one order for every city, the best first: the city that builds next is offered the next)
                    scout_needs[c.position] = tuple(Scout(p, _opened(p), belief.distance(c.position, p),
                                                          land_explore_worth(belief, w, p, True)) for p in open_spots)
        # ... and the land beyond the sea, for the ferry lift (bot: the "explore" mission): a unit that explores for
        # good standing by on a land whose frontier is gone - x002a's agents had nothing left at home from t190 with
        # 59 % of the map and four peoples unknown - is offered, for a ship to carry it, the best frontier of each
        # land no such unit of ours stands on, at the offer it would have there (`_scout_worth`, before the
        # crossing: the ferry's plan discounts the walk and the sea), above what it stands by for now. Reckoned
        # while one is lifted too (its ferry valued again each turn, `ferried`'s EXPLORE), so the lift is not ended
        # half way for a target gone from the list.
        if explore and kinds:
            idle = [x for x in units if belief.role(x) in (Role.EXPLORER, Role.DIPLOMAT) and x.id in out
                    and out[x.id].task.kind in STANDING_BY and belief.continent(x.position) is not None
                    and not _frontier(x)]
            lifted = {i: t.target for i, t in (ferried or {}).items() if t.kind is TaskKind.EXPLORE}
            if idle or lifted:
                kept_by = {belief.continent(x.position) for x in belief.world.units
                           if belief.role(x) in (Role.EXPLORER, Role.DIPLOMAT)
                           and not (x.id in (ferried or {}) and (ferried or {})[x.id].kind is TaskKind.EXPLORE)}
                # (the one lifted counts as it did when it stood idle: at the moves of the best scout there is, an
                # unbuilt Spy's, its goal was another tile the turn after)
                lifting = {x.id for x in idle} | set(lifted)
                lift_moves = max((lst.moves for x in belief.world.units if x.id in lifting
                                  and (lst := belief.stats(x)) is not None), default=moves)
                lift_brake = max((brake_of.get(i, 0.0) for i in lifting), default=0.0)
                overseas = overseas_frontiers(
                    {land: [p for p in belief.frontier(land) if p not in blocked]
                     for land in sorted(set(belief.continents.values()) - kept_by)},
                    lambda p: _scout_worth(p, veiled, lift_moves, True, lift_brake), _flees,
                    {at for at in lifted.values() if at is not None})
                best_there = max((v for _, v in overseas), default=0.0)
                stranded_scouts = frozenset(x.id for x in idle if out[x.id].value < best_there)
    # the air arm: bombers for a war that has a campaign, fighters where enemy aircraft have been seen near our cities
    aircraft = [flier for u in belief.world.units if (flier := belief.stats(u)) is not None
                and flier.role is Role.AIR and not flier.is_missile]
    have_fighters = sum(1 for flier in aircraft if flier.attacks_air)
    have_bombers = len(aircraft) - have_fighters
    bombers = max(0, BOMBERS_PER_WAR - have_bombers) if campaign is not None else 0
    enemy_air = [x.position for x in belief.sightings if belief.at_war_with(x.owner)
                 and belief.knowledge.role(x.kind) is Role.AIR]
    menaced = sum(1 for c in belief.world.cities if any(belief.distance(c.position, e) <= ENEMY_AIR_REACH for e in enemy_air))
    fighters = max(0, FIGHTERS_PER_THREAT * min(2, menaced) - have_fighters)
    # the wonders still short of shields once the caravans on their way are counted: the cities build caravans for them
    wanted = {c: WonderHelp(h.per_shield, h.shields - carried_to.get(c, 0)) for c, h in wonders.items()
              if h.shields - carried_to.get(c, 0) >= CARAVAN_SHIELDS}
    # the routes our cities have room for, less the caravans of theirs already about - each with the best it could
    # set up, for the city to weigh a caravan against its other builds (broker)
    have = routes or {}
    about = Counter(u.home_city for u in belief.world.units if belief.knowledge.role(u.kind) is Role.TRADER)
    trader = belief.knowledge.unit(UnitKey.FREIGHT if outlook.freight else UnitKey.CARAVAN)
    moves = max(1, trader.moves if trader else 1)
    route_room: dict[Position, RouteNeed] = {}
    for c in belief.world.cities:
        space = ROUTES_PER_CITY - have.get(c.position, 0) - about[c.position]
        if space <= 0 or outlook.supplies.get(c.position) == frozenset():
            continue                           # nothing to load: a caravan built here could carry only food
        best = max(((trade.worth(route(belief, c.position, spot, spot_size, abroad, outlook, outlook.freight), w,
                                 belief.distance(c.position, spot) / moves * (FOREIGN_WALK if abroad else 1.0)), spot)
                    for spot, spot_size, abroad in partners
                    if belief.distance(c.position, spot) >= TRADE_DISTANCE
                    and belief.continent(spot) == belief.continent(c.position)), default=None)
        if best is not None:
            route_room[c.position] = RouteNeed(space, best[0], best[1])
    # agents to buy cities with: BUYERS at most at a time, the ones walking to a city counted, built only in a city
    # from which the one built can walk to a city worth buying net of its bribe (agent_buys: the allocator's own offer)
    targeted = {a.task.target for a in out.values() if a.task.kind is TaskKind.SUBVERT and a.task.target is not None}
    buy = agent_buys(belief, w, buyable, treasury, targeted, holds, betrayal)
    buyers = max(0, BUYERS - len(targeted)) if buy else 0
    # a watch worth more than an agent kept, in a city nobody stands watch in: the best of them asks for an agent
    watched = {a.task.city for a in out.values() if a.task.kind is TaskKind.WATCH}
    # ... and the best cover nobody stands, by the same reckoning (cover_worths)
    covered = {a.task.target for a in out.values() if a.task.kind is TaskKind.COVER}
    wanted_watches = {p: v for p, v in watch_new.items() if p not in watched and v > AGENT_KEPT}
    wanted_watches.update({p: v + _on(at_hand_new, belief, p) for p, v in covers.items()
                           if p not in covered and v + _on(at_hand_new, belief, p) > AGENT_KEPT})
    watch_wanted = agent_watches(belief, w, wanted_watches)
    # (the escort named is the one walking there, where one was assigned: else the guard at hand the reading assumed)
    walking_escort = {a.task.target: uid for uid, a in out.items() if a.task.kind is TaskKind.PICKET
                      and a.task.city is None and a.task.target in risky_sites}
    # ... and the best escort offered for each site (its value as held in the greedy pass) with what its guard took
    best_picket: dict[Position, tuple[float, int]] = {}
    for held_v, uid_c, task_c in candidates:
        if task_c.kind is TaskKind.PICKET and task_c.city is None and task_c.target in risky_sites \
                and held_v > best_picket.get(task_c.target, (-math.inf, 0))[0]:
            best_picket[task_c.target] = (held_v, uid_c)

    def _escort_read(fr: FoundingRisk, claim: float) -> FoundingRisk:
        fr = replace(fr, escort=walking_escort.get(fr.site, fr.escort), claim=claim)
        if (walker := walking_escort.get(fr.site)) is not None:
            return replace(fr, offer=out[walker].value, offered=walker, took=TaskKind.PICKET,
                           took_value=out[walker].value)
        if (bp := best_picket.get(fr.site)) is None:
            return fr
        got = out.get(bp[1])
        return replace(fr, offer=bp[0], offered=bp[1], took=got.task.kind if got is not None else None,
                       took_value=got.value if got is not None else 0.0)

    founding = tuple(_escort_read(fr, a.value)
                     for uid, a in sorted(out.items()) if a.task.kind is TaskKind.SETTLE
                     and (fr := founding_read.get((uid, a.task.target or a.origin))) is not None
                     and (fr.danger >= FOUND_DANGER or fr.alone > 0.0
                          or (fr.reach is not None and fr.reach < float("inf"))
                          or (fr.front is not None and fr.front < float("inf"))))
    return Allocation(out, Needs({c: n for c, n in missing.items() if n > 0}, settlers,
                                 1 if frontier_left and explore_pays and not exploring else 0, len(gains), ships, open_seas, coastal_edges,
                                 attackers, campaign.staging if campaign else None,
                                 campaign.value if campaign else 0.0, min(2, agents), wanted, bombers, fighters, gains,
                                 route_room, buyers, watch_wanted, buy=buy, best_guard=best_guard,
                                 of_another_age=frozenset(of_another_age), modernise=modernise, fortify=fortify,
                                 replacing=frozenset(c for c in replacing if missing.get(c, 0) > 0),
                                 campaigns=side_needs, campaign_force=campaign.force if campaign else 0,
                                 finding=finding if ships else 0.0, worker_forecast=forecast,
                                 coastal_seas=frozenset(coastal_seas),
                                 open_sites=tuple(open_sites), site_count=site_count,
                                 hidden=hidden, scouts=scout_needs, errands=errands,
                                 agents_have=scouts_kept, agents_wanted=wanted_agents, agent_at_hand=kept_new,
                                 overseas_scouting=overseas, stranded_scouts=stranded_scouts,
                                 settler_kept=SETTLER_WAIT * (premium - 1.0) if room else 0.0,
                                 weary_away={c: v * WEARY_TURNS for c, v in (weariness or {}).items()},
                                 full_homes=full_homes(belief.world.units, belief.world.cities, belief.government,
                                                       belief.role),
                                 contents={c: law[n] for c, law in (martial or {}).items()
                                           if len(law) > (n := fighters_in[c]) and law[n] > 0.0}),
                      sites, switches_held(previous, out, switch_offers), founding,
                      tuple((p, why, len(ids)) for p, c in sorted(withheld.items()) for why, ids in sorted(c.items())),
                      tuple(nets),
                      tuple((p, frozenset().union(*c.values())) for p, c in sorted(withheld.items())),
                      tuple(weak_slots), tuple(bound_places))
