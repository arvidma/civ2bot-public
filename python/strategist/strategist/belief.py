"""The bot's belief about the world: what it sees now, what it remembers, and what follows from it.

`update()` is a pure function of the previous belief and a new `World` snapshot. Foreign units are remembered after
they disappear into the fog: an old sighting keeps contributing to the threat map, weaker with age and spread over the
tiles the unit could have reached since.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property
from typing import TYPE_CHECKING, Callable, Iterable, Mapping

from civ2bot.rulebook import Ability, Domain, ImprovementKey, ImprovementType, UnitType
from civ2bot.world import Improvement

import heapq
import math
import time

from civ2bot import civilopedia
from civ2bot.civilopedia import MOVE_COST, TERRAIN_DEFENSE, govern, tile_yield
from civ2bot.kit import Sighting, TerrainModel, remember_sightings
from civ2bot.world import City, Government, KnownCity, MapTile, Position, Terrain, Treaty, Unit, World, WorldMap, distance
from .image import PAUSE_RECALL
from .knowledge import Knowledge, Role, UnitStats, developed_yield
from .opponents import Figures, Opponent, figures_for
from .value import Weights

if TYPE_CHECKING:
    from civ2bot.espionage import CityIntelligence
    from .strike import Garrison

BARBARIANS = 0                       # civ 0 is the barbarians
FOG_CLEAR = 2                        # H183 rev 9: a fogged tile an agent's way in crosses lies beyond this many tiles of
                                     # every foreign unit last seen and every foreign city known (L50)
JOIN_REACH = 6                       # H156: the most tiles from a frontier tile of ours to a foreign city "overseas" read as
                                     # maybe on our land across the unexplored tiles between (Belief.land_links)
#: the seconds zone_reachable took, the floods made for it and the questions asked, since the bot last read them (its
#: turn line)
ZONE_TIME: list[float] = [0.0, 0, 0]
#: the land's step table (Belief._land_steps) by the map's size, with the land it was made for
_LAND_STEPS: "dict[tuple[int, int, bool], tuple[frozenset[Position], dict[Position, tuple[Position, ...]]]]" = {}
ZOC_FIGHT = 3.0                      # moves a step through a zone of control or onto a unit costs where it is a fight with
                                     # a power we fight anyway (at war, or the one we march on): about a turn's attack
THIRD_PARTY_PASSAGE = 20.0           # ... and where it takes a war with a third party: a new front, every people reading
                                     # the deed - a way round is taken while it costs less (tactics.THIRD_PARTY_TURNS)
CLEAR_LOST_TURNS = 6.0               # what an attacker lost clearing the way costs, in turns of the campaign's time (about
                                     # its build time): the march's own weight (tactics.LOST_TURNS) - one estimate of a fight
CLEAR_FLOOR = 0.25                   # odds under which a fight on the way is no way (tactics.FIGHT_FLOOR)
FACT_DECAY = 0.99                    # how a fact about a city fades: what stood there is very likely there still
THREAT_HORIZON = 3                   # turns ahead the threat map looks
PARADROP_REACH = civilopedia.PARADROP_REACH   # tiles Paratroopers drop from a city or an airbase (the rules): a drop this turn,
                                     # the attack the next - as near as a unit a move away (reach_distance)
FORCE_FADE = 0.9                     # how a unit seen counts towards a power's standing army, per turn since
TEMPERAMENT = 0.5                    # how much an aggressive people's hostility short of war grows (a rational one's falls)
ATTITUDE_DOUBLING = 2                # steps of attitude colder than Neutral that double a power's hostility short of war
MASSED_REACH = 2                     # tiles from a city of ours within which another player's units count as massed ...
MASSED_UNITS = 3                     # ... this many of them ...
MASSED_HOSTILITY = 0.8               # ... and how much of a threat they are then, whatever the player's record
MIN_CITY_DISTANCE = 3                # moves between a new city and any other; closer cities share too many tiles
CITY_NEXT_TO_CITY = civilopedia.CITY_NEXT_TO_CITY   # ... but what the game allows: no city next to another. The settlement plan,
                                     # which weighs the tiles cities share, may go as close as this
DEFENCE_VALUE = 1.2                  # shield equivalents per point of terrain defence at the border
DEFENCE_AT_HOME = 0.3                # ... and this share of it deep inside our own land
SIGHT_UNIT = 1                       # the rules: a unit sees the tiles one move round it ... (Belief.enemy_sight)
SIGHT_CITY = 2                       # ... and a city two (H183 rev 5, the second machine's L41)
EXPOSURE_REACH = 10                  # moves to a foreign city: beyond this the place counts as our own land
EXPOSURE_THREAT = 4.0                # attack strength on its way that counts as full exposure
THREATENED = 1.0                     # threat that counts as danger: about one hostile warrior within reach
PEACE_HOSTILITY = 0.2                # a power's hostility short of war, by its treaty with us: at peace ...
CEASE_FIRE_HOSTILITY = 0.4           # ... in a cease-fire just signed ...
NO_TREATY_HOSTILITY = 0.6            # ... and with none
TRUCE_GRACE = 2                      # turns past CEASE_FIRE_TURNS a cease-fire still standing is read as one that does
                                     # not run out (Belief.truce_overdue): an AI's expires on its turn
EXPEL_NIGHT = 0.17                   # H132 rev 8: the chance a non-combat unit of ours is expelled in a night on a treaty
                                     # partner's land within a turn's reach of a unit of theirs, measured: 127 expulsions
                                     # (x002a, x001a, m004a/b) against ~610 agent-nights there that ended in none (the
                                     # saves' census of agents in their land, 29 of 30 within such reach) - 127 / 736
NUCLEAR_HOSTILITY = NO_TREATY_HOSTILITY   # ... and at least, whatever it signed, with a power that has used nuclear weapons
CEASE_FIRE_TURNS = civilopedia.CEASE_FIRE_TURNS   # turns a cease-fire runs before it expires - into war: the
                                     # game's AI attacks the turn it does (b274 t161, b268 t266 and t334)
RAID_FADE = 0.95                     # H36: how a power that took a city of ours still counts as at war, per turn since,
                                     # whatever it has signed since (half after ~14 turns: b592's Germans took three
                                     # cities, signed a cease-fire at t464 and broke it by arms at t468)
# H101 (queue item LR): a ship of ours sunk under way prices the crossings that pass where it went down. Over the war
# ferries sailed b0-b1073 (scratch lr/, R 3 tiles at both ends), one sailed on a route a ship of ours was sunk on in the
# 20 turns before went down 51 % of the time (20 of 39, 22 seats; 52 % without the heaviest), against 8.7 % (44 of 506)
# where none was: it keeps 0.49 / 0.91 ~ 0.54 of its worth, 1 / (1 + SUNK_RISK) - and still ~45 % 10-20 turns after
SUNK_RISK = 0.85
SUNK_FADE = 0.97                     # per turn since the sinking
SUNK_MEMORY = 40                     # turns a sinking is remembered (K 40: still 43 % against 8.5 %)
SUNK_REACH = 4                       # tiles from the crossing (its ends and its middle) a sinking counts at
ARSENAL_MEMORY = 30                  # turns a kind of unit seen in a people's hands is remembered as theirs (garrison.py:
                                     # a sighting is forgotten as soon as a unit of ours looks where it stood - b1079 s2
                                     # York read Catapult / Musketeers by turns as a Musketeers came in and out of view)


#: the cached answers of a belief that the ground and the cities alone decide, whatever the treaties (Belief.struck)
GROUND_CACHES = ("all_cities", "terrain_model", "worked_by_cities", "_my_cities_by_tile", "_foreign_cities_by_tile",
                 "_beside_land", "_city_tiles", "city_travel", "my_continents", "city_lands")


def keys_of(built: "tuple[ImprovementType, ...]") -> frozenset[ImprovementKey]:
    """A city's improvements by their keys (one past the standard tables has none, and is left out)."""
    return frozenset(k for b in built if (k := b.key) is not None)


@dataclass(frozen=True)
class Sinking:
    """A ship of ours gone under way on a ferry (bot.note_sinkings, H101): the turn it was found gone, where it was last
    seen, and the crossing it sailed (its pickup and drop-off) - what the player sees: his transport no longer there."""
    turn: int
    at: Position
    start: Position
    end: Position
    riders: int
    purpose: str


@dataclass(frozen=True)
class CityFact:
    """What a look at a foreign city showed, and when.

    Buildings do not walk away. A coastal defence seen twenty turns ago is a strong reason to expect one now -
    not a guarantee, which is what `confidence` is for. That is the opposite of a sighting of a unit, which is
    worth little after a few turns because the unit has moved; here what fades is the chance the city has changed,
    and it fades slowly.

    Two kinds of look fill this in. The map shows every known city's walls as they stand, and that is all it
    shows. An agent sent inside brings back the whole list of what the city has built -
    the coastal fortress the map never draws, the barracks nothing announces - and that is what `buildings` holds,
    with the turn it was taken on."""
    city: str
    seen_turn: int
    walled: bool
    buildings: frozenset[ImprovementKey] = frozenset()
    looked_turn: int | None = None                 # the turn an agent was inside, if one ever was

    def confidence(self, turn: int) -> float:
        return float(FACT_DECAY ** max(0, turn - self.seen_turn))

    def inside_confidence(self, turn: int) -> float:
        """How much the list of buildings is still worth believing; 0 where nobody has been inside."""
        if self.looked_turn is None:
            return 0.0
        return float(FACT_DECAY ** max(0, turn - self.looked_turn))

    def has(self, building: ImprovementKey) -> bool:
        return building in self.buildings


_OFFSETS: dict[int, tuple[tuple[int, int], ...]] = {}


def _offsets(reach: int) -> tuple[tuple[int, int], ...]:
    """The (dx, dy) of the tiles within `reach` moves: a move changes |dx| + |dy| by two, and the map's tiles keep
    the parity of x + y."""
    if reach not in _OFFSETS:
        _OFFSETS[reach] = tuple((dx, dy) for dy in range(-2 * reach, 2 * reach + 1)
                                for dx in range(-2 * reach, 2 * reach + 1)
                                if (dx + dy) % 2 == 0 and (abs(dx) + abs(dy)) // 2 <= reach)
    return _OFFSETS[reach]


@dataclass(frozen=True)
class Belief:
    turn: int
    my_civ: int
    world: World
    knowledge: Knowledge
    sightings: tuple[Sighting, ...]
    continents: Mapping[Position, int] = field(repr=False)
    seas: Mapping[Position, int] = field(repr=False, default_factory=dict)
    facts: "Mapping[Position, CityFact]" = field(repr=False, default_factory=dict)   # foreign city → what we last saw
    # H158: the walls of every known city read as the map draws them, live also on a fogged tile (on), or only those of
    # the cities a unit or city of ours stands near (off: `walls_seen`, the cities whose walls are read this turn)
    drawn_defence: bool = True
    walls_seen: frozenset[Position] = field(repr=False, default=frozenset())
    wariness: Mapping[int, float] = field(repr=False, default_factory=dict)   # player → hostility by its record
    attitudes: Mapping[int, int] = field(repr=False, default_factory=dict)    # power → its attitude's warmth, as last shown
    truces: Mapping[int, int] = field(repr=False, default_factory=dict)       # power → the turn its cease-fire with us
                                                                              # was first seen (`update`)
    government: Government | None = None           # the government the land is valued under (the one planned for)
    # powers whose attack our senate overruled under the government we have now, with no treaty to break (contact
    # alone): bound as a treaty partner is, for what a war of our choosing costs (`senate_holds`)
    senate_bound: frozenset[int] = frozenset()
    # H165: a city's worth to a conquest counts the citizens its assault costs it (campaign.size_at_fall) - each defender
    # a land unit beats in a city without City Walls takes one, and a city emptied of them falls as rubble
    assault_shrinks: bool = False
    # foreign city → the garrison expected there (garrison.estimate, as the bot's `garrisons` makes it once a turn and
    # after each fight): the one estimate the war, the last resort and a unit's tactics all read
    garrisons: "Mapping[Position, Garrison]" = field(repr=False, default_factory=dict)
    # powers whose units and zones in the way are fought at peace too: the last resort's target once its treaty is
    # to be broken (the campaigns' fought_through, bot.fought_through)
    fought_through: frozenset[int] = frozenset()
    # powers whose treaty the game named when an attack on them was asked (the Foreign Minister's "We have signed a
    # peace treaty with the Persians!") while their flags read war: at peace while those flags stand (bot.treaty_shown;
    # b1155 s2 t424-476 fought the Persians' and Mongols' units at peace, ~40 attacks cancelled a turn)
    treaty_shown: frozenset[int] = frozenset()
    # tiles a step refused this turn showed to lie in a zone of control though no unit we see casts one there: a unit
    # beyond our sight stands beside them (a Phalanx sees one tile round; the zone reaches one tile past that)
    felt_zones: frozenset[Position] = field(repr=False, default=frozenset())
    # the world has no room for another city, whatever the land: foundings of ours gave nothing (bot.no_room)
    no_room: bool = False
    # power → (the last turn it took a city of ours, that city's tile): the blow itself as evidence of where its army
    # is when none of its cities is in reach (defence.war_pressure; bot.blows, from the notices and the map, no arm)
    blows: Mapping[int, tuple[int, Position]] = field(repr=False, default_factory=dict)
    # power → every turn the Defense Minister reported it using nuclear weapons ("Sioux use nuclear weapons!", anywhere
    # in the world): the missile itself is seldom seen before it lands (air.nuclear_rate; bot.nuclear_used), and a
    # power that used them goes on using them (NUCLEAR_HOSTILITY)
    nuclear_used: Mapping[int, tuple[int, ...]] = field(repr=False, default_factory=dict)
    # power → the turn its emissary first said "Our words are backed with NUCLEAR WEAPONS!" (EmissaryGreeting.nuclear;
    # bot.nuclear_armed): it holds them before any strike is heard of (air.nuclear_rate_of, NUCLEAR_BOAST_RATE)
    nuclear_armed: Mapping[int, int] = field(repr=False, default_factory=dict)
    # the powers at war with us that can strike though none has been heard of (program F5; bot.nuclear_able): the
    # Manhattan Project stands and their advances (the embassy's count; unknown counts) are near enough ours for
    # Rocketry (air.nuclear_rate_of, NUCLEAR_ABLE_RATE)
    nuclear_able: frozenset[int] = field(repr=False, default=frozenset())
    # ships of ours sunk under way in the last SUNK_MEMORY turns (bot.sinkings)
    sunk: "tuple[Sinking, ...]" = field(repr=False, default=())
    # an escort under way with a war ferry (convoy.py): the crossing's start (the ferry's port and pickup) → the share
    # of a crossing's loss the escorted lift still suffers (convoy.escort_ratio; bot.conduct_convoys)
    convoyed: "Mapping[Position, float]" = field(repr=False, default_factory=dict)
    # power → kind of unit → the last turn one was seen in its hands, for ARSENAL_MEMORY turns (`update`): what a people
    # fields outlives the sighting of one unit (garrison.best_defender)
    arsenal: "Mapping[int, Mapping[UnitType, int]]" = field(repr=False, default_factory=dict)
    # ... and the last turn a veteran of the kind was seen in its hands (the unit's info shows it), for as long: a
    # people's raider is the strongest it showed, its veterancy kept with the kind (pool.shown_attack)
    veterans: "Mapping[int, Mapping[UnitType, int]]" = field(repr=False, default_factory=dict)
    # the powers a player rules - a person or a bot at the table, as the chat window lists them (bot.know_players); the
    # rest are the game's AI. What a tactic expects of a people is its ruler's kind's (opponents.FIGURES)
    players: frozenset[int] = frozenset()
    # the game's difficulty (the Game Profile's, an index of lobby.Difficulty; -1 unread): some figures of a kind move
    # with it (opponents.figures_for)
    level: int = -1
    # H183: power at war → its hunting rate, the share of our non-combat units near its cities it destroyed lately
    # with the prior (bot.hunting; operations.arrive_chance prices an agent's walk by it); None - the flat walk_lost
    hunting: "Mapping[int, float] | None" = field(repr=False, default=None)
    # H183 rev 4: the powers at war that killed a stack of our agents lately (bot.hunt_stack_killed): no agent walks
    # to their cities through a turn's end within reach of the hunters (operations.walk_kept; L25 / L40)
    stack_hunters: frozenset[int] = field(repr=False, default=frozenset())

    # --- the map ------------------------------------------------------------------------
    @property
    def width(self) -> int:
        return self.world.map.width

    @property
    def wrap(self) -> int:
        """The width to go round the world by: 0 on a flat world."""
        return self.world.map.wrap

    @property
    def height(self) -> int:
        return self.world.map.height

    def tile(self, position: Position) -> MapTile | None:
        return self.world.map.get(position)

    def distance(self, a: Position, b: Position) -> int:
        return distance(a, b, self.wrap)

    def continent(self, position: Position) -> int | None:
        return self.continents.get(position)

    def is_coastal(self, position: Position) -> bool:
        return self.world.map.is_coastal(position)

    @cached_property
    def all_cities(self) -> tuple[Position, ...]:
        return tuple(c.position for c in self.world.cities) + tuple(c.position for c in self.world.known_cities)

    @cached_property
    def terrain_model(self) -> TerrainModel:
        """What the unexplored tiles are likely to be (civ2bot.kit)."""
        return TerrainModel.learn(self.world.map)

    def tile_value(self, p: Position, weights: Weights) -> float:
        """What a tile is worth to a city once developed, under the weights - on average over what it may be where
        it is unexplored."""
        t = self.tile(p)
        if t is not None:                                 # as the map shows it, its special resource too
            # (irrigated, not mined: a site is chosen for the food and trade that grow a city - valued with its hills
            # mined, the bench realms settled among hills, stayed in despotism to turn 175 and had 18 advances at 207)
            return weights.tile(developed_yield(t.terrain, t.river, self.government, t.special))
        return self.terrain_model.expected(p, lambda terrain, river: weights.tile(developed_yield(terrain, river,
                                                                                                  self.government)))

    def centre_value(self, p: Position, weights: Weights) -> float:
        """What a tile is worth under a city: a city's own tile is irrigated, makes a road's trade and gives at least one
        shield (civilopedia.tile_yield) - as `tile_value` where it is unexplored."""
        t = self.tile(p)
        if t is None:
            return self.tile_value(p, weights)
        return weights.tile(govern(tile_yield(t.terrain, t.river, city_center=True, special=t.special), self.government))

    def tile_food(self, p: Position) -> float:
        """The food a tile gives once developed, under the government - on average where it is unexplored."""
        t = self.tile(p)
        if t is not None:
            return float(developed_yield(t.terrain, t.river, self.government, t.special).food)
        return self.terrain_model.expected(p, lambda terrain, river: float(developed_yield(terrain, river,
                                                                                           self.government).food))

    @cached_property
    def worked_by_cities(self) -> frozenset[Position]:
        """Tiles inside the radius of a known city (own or foreign)."""
        return frozenset(p for c in self.all_cities for p in self.world.map.city_radius(c))

    @cached_property
    def _coastal_searches(self) -> dict[tuple[Position, int, int],
                                        tuple[dict[tuple[Position, int], tuple[Position, int]], list[tuple[Position, int]]]]:
        return {}

    @cached_property
    def _my_cities_by_tile(self) -> dict[Position, City]:
        return {c.position: c for c in self.world.cities}

    @cached_property
    def _foreign_cities_by_tile(self) -> dict[Position, KnownCity]:
        known: dict[Position, KnownCity] = {}
        for c in self.world.known_cities:
            known.setdefault(c.position, c)
        return known

    def my_city_at(self, position: Position) -> City | None:
        # a lookup: route searches ask it of every tile they pass (b229's ferry plan, fifty cities, minutes a turn)
        return self._my_cities_by_tile.get(position)

    def foreign_city_at(self, position: Position) -> KnownCity | None:
        return self._foreign_cities_by_tile.get(position)

    # --- other powers --------------------------------------------------------------------
    def under_treaty(self, owner: int) -> bool:
        """Whether a cease-fire, peace or alliance binds us to the power: its cities cannot be attacked without
        breaking the treaty first."""
        power = next((p for p in self.world.powers if p.civ == owner), None)
        return power is not None and bool({Treaty.CEASE_FIRE, Treaty.PEACE, Treaty.ALLIANCE} & power.treaties) \
            and (not self.warring(power.treaties) or owner in self.treaty_shown)

    @cached_property
    def _expellers(self) -> tuple[Position, ...]:
        """The known cities of the peoples that may expel our non-combat units from their land: bound to us by a
        cease-fire or peace (`under_treaty`), not allied - those whose units are sent home under a treaty (UPMINE)."""
        allied = {p.civ for p in self.world.powers if Treaty.ALLIANCE in p.treaties}
        return tuple(c.position for c in self.world.known_cities
                     if c.owner != self.my_civ and c.owner not in allied and self.under_treaty(c.owner))

    def in_expellers_land(self, position: Position) -> bool:
        """Whether the tile is a treaty partner's territory, where a non-combat unit of ours (a Diplomat, a Spy, an
        Explorer) may be expelled: by the game's own measure (GAME.TXT @NOEXPEL: "nearer to one of your cities than
        to one of its own"), of the cities we know."""
        theirs = self._expellers
        if not theirs:
            return False
        nearest_theirs = min(self.distance(position, c) for c in theirs)
        nearest_ours = min((self.distance(position, c.position) for c in self.world.cities), default=None)
        return nearest_ours is None or nearest_theirs < nearest_ours

    @cached_property
    def _expelling_units(self) -> tuple[tuple[Position, int], ...]:
        """The treaty partners' units seen now that may walk onto a non-combat unit of ours in their turn, each with
        its moves (ground units with an attack, as `shelter.night_threats` counts a threat), and their known cities as
        a unit of one move each (the garrison inside, unseen)."""
        theirs = set(self._expellers)
        owners = {c.owner for c in self.world.known_cities if c.position in theirs}
        out = [(c, 1) for c in self._expellers]
        for s in self.world.sighted_units:
            st = self.knowledge.unit(s.kind)
            if s.owner in owners and st is not None and st.domain is Domain.GROUND and st.attack > 0:
                out.append((s.position, max(1, st.moves)))
        return tuple(out)

    def expulsion_risk(self, position: Position) -> float:
        """H132 rev 8: the chance a non-combat unit of ours spending the night on the tile is sent home to our capital
        (UPMINE): EXPEL_NIGHT on a treaty partner's land (`in_expellers_land`) within a turn's moves, over the
        roads (`travel`), of a unit of theirs seen now, or beside it or a city of theirs; nothing elsewhere - an expulsion is
        a unit of theirs walking onto ours in their turn (GAME.TXT @EXPEL), never on our step (160 of 160 came
        between our turns) and never outside their land."""
        if not self.in_expellers_land(position):
            return 0.0
        units = self._expelling_units
        if any(self.distance(position, p) <= 1 for p, _ in units):
            return EXPEL_NIGHT                       # a step is always allowed a unit with its whole moves
        reach = self.travel(position, float(max(m for _, m in units)))
        return EXPEL_NIGHT if any(reach.get(p, float("inf")) <= m for p, m in units) else 0.0

    def senate_holds(self, owner: int) -> bool:
        """Whether an attack on the power waits for a treaty broken or a senate overruled: under a treaty, or - not at
        war - one our senate has overruled an attack on under this government (`senate_bound`). b829 s1 (Democracy)
        went ahead against the Romans, in contact alone, 221 times in t455-570 and was overruled each time (the game
        holds contact as it holds a treaty); its Howitzers stood 115 turns while campaigns on them came and went."""
        return self.under_treaty(owner) or (owner in self.senate_bound and not self.at_war_with(owner))

    @cached_property
    def _memo(self) -> dict[tuple[str, object], float]:
        """Answers that hold for the whole of this belief (hostility by owner, exposure by tile): asked hundreds of
        thousands of times by the settlement plan alone (profiled: two thirds of its time)."""
        return {}

    def kept(self, key: tuple[str, object], make: Callable[[], float]) -> float:
        """An answer that holds for the whole of this belief, worked out once (`_memo`): `make` on the first ask."""
        if key not in self._memo:
            self._memo[key] = make()
        return self._memo[key]

    def hostility(self, owner: int) -> float:
        """How much a power's units count as a threat: 1 at war or barbarian, less under a treaty."""
        key = ("hostility", owner)
        if key not in self._memo:
            self._memo[key] = self._hostility(owner)
        return self._memo[key]

    def _hostility(self, owner: int) -> float:
        if owner == self.my_civ:
            return 0.0
        out = max(self._treaty_hostility(owner), 0.0)
        # a power that has used nuclear weapons, on anyone, is at war with the world for the rest of the game: its
        # treaty with us is worth no more than none (NUCLEAR_HOSTILITY) - short of an alliance. Across 93 powers
        # heard using them, 30 of 47 that used them twice or more were still using them in the game's last 20 turns
        # (median 4 turns between strikes); peace with one is not expected to hold
        if self.nuclear_used.get(owner) and out < NUCLEAR_HOSTILITY:
            power = next((p for p in self.world.powers if p.civ == owner), None)
            if power is None or Treaty.ALLIANCE not in power.treaties:
                out = NUCLEAR_HOSTILITY
        return out

    def _treaty_hostility(self, owner: int) -> float:
        if owner == self.my_civ:
            return 0.0
        if owner == BARBARIANS:
            return 1.0
        if owner in self.wariness:
            # another player, weighed by its record (image.py) - and by an army massed beside a city of ours, whatever
            # the record: replayb237's Romans watched seven Babylonian Artillery stand by their capital, the record
            # clean, and built an Offshore Platform
            return max(self.wariness[owner], self._massed_floor(owner))
        power = next((p for p in self.world.powers if p.civ == owner), None)
        if power is None:
            return 0.8                                    # no contact yet: unknown intentions
        t = power.treaties
        if self.warring(t):
            return 1.0
        if Treaty.ALLIANCE in t:
            return 0.0
        # short of war, by the treaty - and by the people's temperament as the rules set it: the game's AI plays an
        # aggressive people (the Mongols, the Vikings) as one, whatever it has signed
        base = PEACE_HOSTILITY if Treaty.PEACE in t else self.truce_hostility(owner) if Treaty.CEASE_FIRE in t \
            else NO_TREATY_HOSTILITY
        # ... and by its attitude towards us, as its emissaries and the Foreign Minister show it: the Greek emissaries
        # who ended a peace with "your vile provocations" were "Hostile" and "Uncooperative"
        warmth = self.attitudes.get(owner)
        mood = 1.0 if warmth is None else 2.0 ** (-warmth / ATTITUDE_DOUBLING)
        return min(1.0, base * (1.0 + TEMPERAMENT * power.people.aggressive) * mood)

    def _massed_floor(self, owner: int) -> float:
        """MASSED_HOSTILITY where MASSED_UNITS or more of the power's units were seen this turn or the last within
        MASSED_REACH of a city of ours; else 0."""
        massed = max((sum(1 for x in self.sightings if x.owner == owner and self.turn - x.seen_turn <= 1
                          and self.distance(x.position, c.position) <= MASSED_REACH)
                      for c in self.world.cities), default=0)
        return MASSED_HOSTILITY if massed >= MASSED_UNITS else 0.0

    def truce_left(self, owner: int) -> int:
        """The turns a cease-fire with the power has left before it expires into war (CEASE_FIRE_TURNS from the turn
        it was first seen, `truces`) - or, where it stands past its clock (`truce_overdue`), PAUSE_RECALL: a pause
        whose end nothing shows, as a peace's."""
        if self.truce_overdue(owner):
            return PAUSE_RECALL
        return civilopedia.truce_left(self.truces.get(owner, self.turn), self.turn)

    def truce_overdue(self, owner: int) -> bool:
        """A cease-fire still standing TRUCE_GRACE turns past CEASE_FIRE_TURNS: it does not run out by itself. Between
        two human players the game never expires one (no CEASEEXPIRE named a human seat in round 3's matches; b017 s4's
        with the Germans stood from t270 past t312) - it has the one ask the other for an audience every 16 turns
        instead - while an AI's expires on its turn and the Foreign Minister then shows the war. So a cease-fire the
        snapshot still shows past its clock has an end nobody knows: read as a peace's, not as war due now (b017 s4
        t296-312: "expected to hold 0 turn(s) ... its end weighs 1.00" held a sneak in assembly for 13 turns)."""
        signed = self.truces.get(owner)
        return signed is not None and self.turn - signed > civilopedia.CEASE_FIRE_TURNS + TRUCE_GRACE

    def truce_hostility(self, owner: int) -> float:
        """A cease-fire's hostility: a treaty with a known end, it protects only for the turns it has left of the
        PAUSE_RECALL turns ahead (image.py) - CEASE_FIRE_HOSTILITY over those, war's over the turns after its expiry,
        and the AI attacks the turn it does. A fixed 0.4 to the last turn left the garrisons sized for a truce the
        turn the Greeks came (b274 t161). The power's own chance of breaking it before is its record's
        (image.Reputations.threat_weight)."""
        covered = min(PAUSE_RECALL, self.truce_left(owner)) / PAUSE_RECALL
        return float(1.0 - (1.0 - CEASE_FIRE_HOSTILITY) * covered)

    def struck(self, owner: int, treaty: Treaty = Treaty.WAR) -> "Belief":
        """The same belief with the power at war with us: its treaty struck through and its record's wariness left
        out (what a war with it would put at stake, bot.war_losses) - or, with `treaty` CEASE_FIRE, the war with it
        paused by a cease-fire signed this turn (what a pause spares, bot._pause_worth). What the ground and the
        cities alone decide is carried over (GROUND_CACHES): a war changes none of it, and the roads between our
        cities, worked out anew for each power, took a second a turn.
        A people not met (the owner of a city we know, no contact) has no treaty to strike: its war is its hostility
        at war's, 1 (`wariness`), where unmet it reads "unknown intentions" (H157: the attack on an unmet people asks
        ANNOY, "Shall we declare war on the X?", and the war it brings is ours)."""
        wariness = {k: v for k, v in self.wariness.items() if k != owner}
        if treaty is Treaty.WAR and owner not in (self.my_civ, BARBARIANS) \
                and not any(p.civ == owner for p in self.world.powers):
            wariness[owner] = 1.0
        out = replace(self, wariness=wariness,
                      truces={**self.truces, owner: self.turn} if treaty is Treaty.CEASE_FIRE else self.truces,
                      world=replace(self.world, powers=tuple(replace(p, treaties=frozenset({treaty}))
                                                             if p.civ == owner else p for p in self.world.powers)))
        for name in GROUND_CACHES:
            if name in self.__dict__:
                out.__dict__[name] = self.__dict__[name]
        return out

    def with_treaties(self, changes: Mapping[int, Treaty]) -> "Belief":
        """The same belief with each power's treaty with us as the screen has just shown it, whatever the turn's
        snapshot read (bot.war_seen): WAR for a power seen taking a city of ours or striking from the sea - the game
        tells no war at once (b1113 h623d t334: Trapezus taken by the Carthaginians while their flags read peace, and
        their Tactics then given at the peace-time price) - or the treaty signed with it since. Its other flags
        (contact) are kept, its record's wariness too (a war is no hypothetical here), treaty_shown is dropped for it,
        and the ground caches are carried over as in `struck`."""
        if not changes:
            return self
        pacts = {Treaty.WAR, Treaty.VENDETTA, Treaty.CEASE_FIRE, Treaty.PEACE, Treaty.ALLIANCE}
        out = replace(self, treaty_shown=self.treaty_shown - frozenset(changes),
                      world=replace(self.world, powers=tuple(
                          replace(p, treaties=(p.treaties - pacts) | {changes[p.civ]}) if p.civ in changes else p
                          for p in self.world.powers)))
        for name in GROUND_CACHES:
            if name in self.__dict__:
                out.__dict__[name] = self.__dict__[name]
        return out

    def force_seen(self, owner: int) -> float:
        """The attack strength of a power's units we have seen about, faded with the turns: what it has under arms
        near us, whatever its treaty says. The AI knows every garrison of ours and takes weakness for an invitation
        (notes/strategy-guides.md: STUPID, ATT); what we know of its army is what we have seen of it."""
        out = 0.0
        for s in self.sightings:
            if s.owner != owner:
                continue
            stats = self.knowledge.unit(s.kind)
            if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT):
                continue
            out += self.attack_strength(stats, s.veteran) * FORCE_FADE ** (self.turn - s.seen_turn)
        return out

    def attack_strength(self, stats: UnitStats, veteran: bool) -> float:
        """What one foreign unit seen brings against a city, the one estimate the threat map and a power's force seen
        share: its bare attack, a veteran x1.5."""
        return float(stats.attack) * (1.5 if veteran else 1.0)

    def barbarian_activity(self) -> float:
        """How much the barbarians have been about of late: their units seen, faded with the turns. The level the
        game was set up with (villages only ... raging hordes) is not shown in play; what has been seen stands in
        for it."""
        return sum(FORCE_FADE ** (self.turn - s.seen_turn) for s in self.sightings if s.owner == BARBARIANS)

    def ruler(self, owner: int) -> Opponent:
        """Who rules the power: a player (a person or a bot, the chat's list) or the game's AI."""
        return Opponent.PLAYER if owner in self.players else Opponent.AI

    def figures(self, owner: int) -> Figures:
        """What a tactic expects of the power's ruler (opponents.FIGURES by `ruler`, at the game's level)."""
        return figures_for(self.ruler(owner), self.level)

    def figures_at(self, position: Position) -> Figures:
        """... of the ruler of the foreign city at `position` (the AI's where none is known there)."""
        city = self.foreign_city_at(position)
        return self.figures(city.owner) if city is not None else figures_for(Opponent.AI, self.level)

    def at_war_with(self, owner: int) -> bool:
        power = next((p for p in self.world.powers if p.civ == owner), None)
        return owner == BARBARIANS or (power is not None and self.warring(power.treaties)
                                       and owner not in self.treaty_shown)

    def warring(self, treaties: "frozenset[Treaty]") -> bool:
        """Whether a power's flags read war: the war flag, or a vendetta beside no treaty. A vendetta beside a treaty
        (peace, cease-fire, alliance) is a grievance, not war: the game sets it on the side of a people whose city was
        incited by the other and keeps the treaty (H140; b007's subverts) - what the player sees is the treaty."""
        if Treaty.WAR in treaties:
            return True
        return Treaty.VENDETTA in treaties and not {Treaty.CEASE_FIRE, Treaty.PEACE, Treaty.ALLIANCE} & treaties

    # --- the threat map --------------------------------------------------------------------
    @cached_property
    def _threat_sources(self) -> tuple[tuple[Sighting, UnitStats, float, bool], ...]:
        """The remembered foreign units that could attack, with their stats, their owner's hostility and whether a
        treaty binds the owner - sorted out once: the threat of every site was asked of every sighting, and with the
        whole map known (b229, the Apollo Program) the ferry plan's sites took minutes."""
        out = []
        for s in self.sightings:
            stats = self.knowledge.unit(s.kind)
            if stats is None or stats.attack == 0 or stats.role in (Role.SETTLER, Role.TRADER, Role.DIPLOMAT):
                continue
            hostile = self.hostility(s.owner)
            if hostile > 0.0:
                out.append((s, stats, hostile, self.under_treaty(s.owner)))
        return tuple(out)

    def threat_terms(self, position: Position, horizon: int = THREAT_HORIZON,
                     treaties: bool = True) -> tuple[tuple[Sighting, float], ...]:
        """What each remembered foreign unit could bring to bear on `position` within `horizon` turns: its attack
        strength weighted by hostility, by how soon it could get there and by how old the sighting is. `treaties`:
        whether the units of powers bound to us by a treaty count at all (a little, since a treaty can be broken)."""
        out: list[tuple[Sighting, float]] = []
        for s, stats, hostile, bound in self._threat_sources:
            if not treaties and bound:
                continue
            age = self.turn - s.seen_turn
            moves = max(1, stats.moves)
            gap = max(0, self.reach_distance(s, stats, position) - moves * age)
            turns = gap / moves
            if turns > horizon:
                continue
            nearness = 1.0 - turns / (horizon + 1)
            freshness = 0.8 ** age
            sea = 0.5 if stats.role is Role.SHIP else 1.0
            out.append((s, self.attack_strength(stats, s.veteran) * hostile * nearness * freshness * sea))
        return tuple(out)

    def reach_distance(self, s: Sighting, stats: UnitStats | None, position: Position) -> int:
        """The moves a unit seen counts as standing from `position`: the tiles between, except for Paratroopers in a
        city of their own or on an airbase - every tile within PARADROP_REACH is a drop away, the attack the turn
        after, as near as one move (b745: 33 of 55 cities fell within 3 turns of a drop seen at them, while the
        threat map walked the Paratroopers a tile a turn and saw nothing of those in their cities 4-10 tiles off)."""
        d = self.distance(s.position, position)
        if stats is None or Ability.PARADROPS not in stats.abilities or d <= 1 or d > PARADROP_REACH:
            return d
        city = self.world.known_city_at(s.position)
        tile = self.tile(s.position)
        if (city is not None and city.owner == s.owner) or (tile is not None and Improvement.AIRBASE in tile.improvements):
            return 1
        return d

    def sunk_near(self, start: Position, end: Position, among: "tuple[Sinking, ...] | None" = None) -> "list[Sinking]":
        """H101: the sinkings remembered (`sunk`, or `among`) whose place or drop-off lies within SUNK_REACH of the
        crossing from `start` to `end` - its ends or its middle (the pickup a sunk ship left from is no evidence about
        the sea)."""
        mid = Position((start.x + end.x) // 2, (start.y + end.y) // 2)
        return [s for s in (self.sunk if among is None else among) if self.turn - s.turn < SUNK_MEMORY
                and min(self.distance(p, q) for p in (start, mid, end) for q in (s.at, s.end)) <= SUNK_REACH]

    def sunk_keep(self, start: Position, end: Position, among: "tuple[Sinking, ...] | None" = None) -> float:
        """H101: what a crossing from `start` to `end` keeps of its worth for the ships of ours sunk near it lately:
        1 / (1 + SUNK_RISK x each one faded by SUNK_FADE a turn since) - 1.0 where none was (or off the arm, whose
        `sunk` is empty; `among` reads the sinkings whatever the arm, for the line both arms say)."""
        if not (self.sunk if among is None else among):
            return 1.0
        keep = 1.0 / (1.0 + SUNK_RISK * sum(SUNK_FADE ** (self.turn - s.turn)
                                            for s in self.sunk_near(start, end, among)))
        return keep if among is not None else 1.0 - (1.0 - keep) * self.convoy_cut(start)

    def convoy_cut(self, start: Position) -> float:
        """The share of a crossing's loss left where an escort is under way with a war ferry from near `start`
        (`convoyed`, within CUT_REACH tiles): the escorted lift's - 1.0 where none is."""
        from .convoy import CUT_REACH
        return min((c for p, c in getattr(self, "convoyed", {}).items() if self.distance(p, start) <= CUT_REACH),
                   default=1.0)

    def walkers_in_reach(self, site: Position, turns: int, fresh: int = 1,
                         moves: "Mapping[Sighting, int] | None" = None) -> tuple[tuple[Sighting, int, bool], ...]:
        """H192: the hostile ground attackers seen within `fresh` turns that can walk onto `site` within `turns` turns,
        each with the turns its walk takes and whether a treaty binds its owner (`_threat_sources`). The walk is the
        path cost over the land as we know it and its roads (`step_cost`, searched from the site outward in the
        walker's direction), a tile we never saw counted at one move (cautious: the fog holds no mountain we know of);
        turns = ceil(cost / moves), at least one, less the turns since the sighting. Our units' zones of control are
        not counted against the walker (cautious: the walk reads no slower than it can be). The second machine's L64:
        at war an empty new city was lost on the turn the nearest attacker's walk reached it, ~ceil(path cost /
        moves), slower over rough terrain. `moves` sets a walker's moves a turn below its own (H192 rev 7: a barbarian
        band walks in at its slowest attacker's pace)."""
        walkers = [(s, st, bound) for s, st, _, bound in self._threat_sources
                   if st.domain is Domain.GROUND and self.turn - s.seen_turn <= fresh]
        if not walkers:
            return ()
        limit = max(max(1, st.moves) for _, st, _ in walkers) * turns + 1e-6
        wanted = {s.position for s, _, _ in walkers}
        key = (site, limit, fresh)
        cost = self._walk_ins.get(key)
        if cost is None:
            m = self.world.map
            cost = {site: 0.0}
            heap = [(0.0, site)]
            left = set(wanted)
            while heap and left:
                c, p = heapq.heappop(heap)
                if c > cost.get(p, float("inf")):
                    continue
                left.discard(p)
                for n in m.adjacent(p):
                    tn, tp = m.get(n), m.get(p)
                    if (tn is not None and not tn.terrain.is_land) or (tp is not None and not tp.terrain.is_land):
                        continue
                    step = 1.0 if tn is None or tp is None else self.step_cost(n, p)    # the walker steps n -> p
                    nc = c + step
                    if nc <= limit and nc < cost.get(n, float("inf")):
                        cost[n] = nc
                        heapq.heappush(heap, (nc, n))
            self._walk_ins[key] = cost
        out = []
        for s, st, bound in walkers:
            walk = cost.get(s.position)
            if walk is None:
                continue
            pace = max(1, min(st.moves, moves.get(s, st.moves)) if moves is not None else st.moves)
            k = max(1, math.ceil(walk / pace - 1e-9) - (self.turn - s.seen_turn))
            if k <= turns:
                out.append((s, k, bound))
        return tuple(out)

    @cached_property
    def _walk_ins(self) -> dict[tuple[Position, float, int], dict[Position, float]]:
        return {}

    def threat(self, position: Position, horizon: int = THREAT_HORIZON) -> float:
        """Attack strength that could reach `position` within `horizon` turns (threat_terms, summed)."""
        return sum(v for _, v in self.threat_terms(position, horizon))

    def threatened(self, position: Position) -> bool:
        """Real danger near `position`, not a distant unit of a power at peace with us."""
        return self.threat(position) >= THREATENED

    def path_threat(self, a: Position, b: Position, samples: int = 4) -> float:
        """The highest threat at a few points on the straight line from a to b (a cheap stand-in for the real path)."""
        worst = 0.0
        for i in range(samples + 1):
            f = i / samples
            dx = b.x - a.x
            if self.wrap and abs(dx) > self.wrap // 2:
                dx -= self.wrap if dx > 0 else -self.wrap
            x, y = round(a.x + dx * f), round(a.y + (b.y - a.y) * f)
            if (x + y) % 2:
                x += 1
            worst = max(worst, self.threat(Position(x % self.wrap if self.wrap else x, y), horizon=1))
        return worst

    # --- city sites -------------------------------------------------------------------------
    def site_value(self, position: Position, weights: Weights) -> float:
        """What a city on `position` would yield per turn when grown: the centre plus its best tiles, in shield
        equivalents. Tiles already inside another city's radius count half; an unexplored tile counts with its expected
        value (`tile_value`)."""
        key = ("site", (position, weights))
        if key not in self._memo:
            self._memo[key] = self._site_value(position, weights)
        return self._memo[key]

    def _site_value(self, position: Position, weights: Weights) -> float:
        center = self.tile(position)
        if center is None or not center.terrain.is_land:
            return 0.0
        values: list[tuple[float, float]] = []
        for p in self.world.map.city_radius(position):
            if p == position:
                continue
            v = self.tile_value(p, weights)
            if p in self.worked_by_cities:
                v *= 0.5
            values.append((v, self.tile_food(p)))
        values.sort(reverse=True)
        # a city of size 8 works eight tiles - as many as its food feeds (each citizen eats two)
        food, core, worked = self.tile_food(position), 0.0, 0
        for v, f in values:
            if worked == 8:
                break
            if food + f >= 2 * (worked + 1):
                food, core, worked = food + f, core + v, worked + 1
        c = developed_yield(center.terrain, center.river, self.government, center.special)
        center_value = weights.tile(c) + weights.shields * (1 if c.shields == 0 else 0)   # the centre makes at least 1 shield
        bonus = 0.0
        if center.river:
            bonus += 0.5                                  # trade
        # ground that helps the defender counts for more the more exposed the place is (hills, river, forest)
        defence = TERRAIN_DEFENSE.get(center.terrain, 1.0) - 1.0 + (0.5 if center.river else 0.0)
        bonus += DEFENCE_VALUE * defence * (DEFENCE_AT_HOME + self.exposure(position))
        if self.is_coastal(position):
            bonus += 1.5                                  # harbour, ships, trade
        if center.terrain in (Terrain.GLACIER, Terrain.SWAMP, Terrain.JUNGLE, Terrain.MOUNTAINS, Terrain.TUNDRA):
            bonus -= 3.0
        return core + center_value + bonus

    @cached_property
    def hostile_cities(self) -> tuple[tuple[Position, float], ...]:
        """The foreign cities whose owners count as a threat, with how much."""
        return tuple((c.position, h) for c in self.world.known_cities if (h := self.hostility(c.owner)) > 0)

    def exposure(self, position: Position) -> float:
        """How exposed a place is, from 0 well inside our own land to 1 on the border of a power we have no treaty
        with - or where hostile units are already about. Defence is worth more where this is high."""
        key = ("exposure", position)
        if key not in self._memo:
            self._memo[key] = self._exposure(position)
        return self._memo[key]

    def _exposure(self, position: Position) -> float:
        out = 0.0
        for at, hostile in self.hostile_cities:
            if self.distance(position, at) < EXPOSURE_REACH:
                out = max(out, hostile * (1.0 - self.distance(position, at) / EXPOSURE_REACH))
        threat = self.threat(position)
        if threat > 0:
            out = max(out, min(1.0, threat / EXPOSURE_THREAT))
        return out

    @cached_property
    def _hostile_units_at(self) -> frozenset[Position]:
        return frozenset(s.position for s in self.sightings if self.hostility(s.owner) > 0)

    @cached_property
    def stages(self) -> dict[tuple[Position, int], tuple[Position, ...]]:
        """H183 rev 5: (a city, an agent's moves) -> the tiles it is staged on out of sight (operations.unseen_stage),
        found once a belief."""
        return {}

    @cached_property
    def enemy_sight(self) -> frozenset[Position]:
        """H183 rev 5: the tiles a power at war with us sees, as far as we can tell - by the rules a unit sees the
        tiles one move round it (SIGHT_UNIT) and a city two (SIGHT_CITY), so the tiles within that of every unit of
        theirs we see now and every city of theirs we know. Their units we do not see are not in it (a player sees
        no more): those remain a risk the price carries."""
        out: set[Position] = set()
        for s in self.world.sighted_units:
            if self.at_war_with(s.owner):
                out.update(self.within(s.position, SIGHT_UNIT))
        for k in self.world.known_cities:
            if k.owner != self.my_civ and self.at_war_with(k.owner):
                out.update(self.within(k.position, SIGHT_CITY))
        return frozenset(out)

    @cached_property
    def our_sight(self) -> frozenset[Position]:
        """H183 rev 7: the tiles we see now - within SIGHT_UNIT of every unit of ours and SIGHT_CITY of every city of
        ours, the rules' reach; a tile outside it may hold a unit of theirs we do not see (L42b: a stage beside a
        hunter in our fog)."""
        out: set[Position] = set()
        for u in self.world.units:
            out.update(self.within(u.position, SIGHT_UNIT))
        for c in self.world.cities:
            out.update(self.within(c.position, SIGHT_CITY))
        return frozenset(out)

    def within(self, position: Position, reach: int) -> list[Position]:
        """The tiles within `reach` moves of `position` (itself included), read off the tiles around it."""
        height, wrap = self.world.map.height, self.wrap
        return [Position((position.x + dx) % wrap if wrap else position.x + dx, position.y + dy)
                for dx, dy in _offsets(reach) if 0 <= position.y + dy < height]

    def can_found_city(self, position: Position, min_distance: int = MIN_CITY_DISTANCE) -> bool:
        if self.no_room:
            return False
        t = self.tile(position)
        # (the cities within reach looked up round the tile, not every city measured: profiled, a third of a second a
        # plan on a world of a hundred tiles a side)
        return (t is not None and t.terrain.is_land and t.terrain is not Terrain.GLACIER
                and not any(q in self._city_tiles for q in self.within(position, min_distance - 1))
                and position not in self._hostile_units_at)

    def candidate_sites(self, weights: Weights, continents: Iterable[int], minimum: float) -> tuple[tuple[Position, float], ...]:
        """Foundable sites on the given continents worth at least `minimum`, best first."""
        wanted = set(continents)
        out = [(p, v) for p, c in self.continents.items() if c in wanted and self.can_found_city(p)
               for v in (self.site_value(p, weights),) if v >= minimum]
        return tuple(sorted(out, key=lambda pv: (-pv[1], pv[0])))

    # --- zones of control ---------------------------------------------------------------------
    @cached_property
    def zone_owners(self) -> dict[Position, frozenset[int]]:
        """Each tile in a zone of control we see, with the powers whose units cast it: tiles next to a land unit, seen
        this turn, of a power we are not allied with - and next to a foreign city the map flags as manned
        (KnownCity.occupied): the units inside are not drawn, but they cast their zone as any. h9b t390 (civ2-dev):
        Riflemen at (44,18) beside Indian Eburacum (45,17), six units inside and at peace with us, were refused every
        step to another tile beside it - E, SE, N, NW - with no word, and a step away was taken; the last resort's
        walkers stood so beside Eburacum, Syracuse, Bangalore and Delhi for fifteen turns."""
        allied = {p.civ for p in self.world.powers if Treaty.ALLIANCE in p.treaties}
        return civilopedia.zone_owners(self.world.map, (s for s in self.sightings if s.seen_turn == self.turn),
                                       self.world.known_cities, lambda o: o != self.my_civ and o not in allied)

    @cached_property
    def zones_of_control(self) -> frozenset[Position]:
        """Tiles in a zone of control (zone_owners), and those a refused step showed us (felt_zones). Civ2 lets no land
        unit step from one such tile straight to another, unless into or out of a city or onto a tile a unit of ours
        holds (GAME.TXT, @ZOC) - the zone of any power not allied with us, at peace too; a unit casts one
        from land onto land alone, a plane as well; air and sea units heed none, and some land units ignore them (the
        Civilopedia's "ignores zones of control": the diplomat, the caravan, the explorer, partisans ...)."""
        return frozenset(self.zone_owners) | self.felt_zones

    def zone_felt(self, unit: Unit, step_from: Position, step_to: Position) -> Position | None:
        """The tile a refused step shows to lie in a zone of control, where our picture has none: a land unit that
        heeds the zones, from a tile in one, to a free tile outside every zone we see - the one rule the game applies
        to such a step without a word (GAME.TXT @ZOC). None where the refusal tells nothing of the zones."""
        allowed = self.zone_step(unit)
        if allowed is None or step_from not in self.zones_of_control or step_to in self.zones_of_control:
            return None
        t = self.tile(step_to)
        cities = set(self._city_tiles)                # a city, or a tile of ours, is entered whatever the zones
        if t is None or not t.terrain.is_land or step_to in self.foreign_occupied or step_from in cities \
                or step_to in cities or any(u.position == step_to for u in self.world.units):
            return None
        return step_to

    def zone_step(self, unit: Unit) -> "Callable[[Position, Position], bool] | None":
        """For `kit.route`: whether `unit` may step from one tile to the next by the zones of control - None for a unit
        they do not hold (see zones_of_control). b031's stack at (59,23) tried a forbidden step north every turn."""
        stats = self.stats(unit)
        if stats is None or not civilopedia.heeds_zones(stats):
            return None
        zones = self.zones_of_control
        cities = set(self._city_tiles)                # "any unit may freely enter or exit a city" (GAME.TXT @ZOC)
        held = {u.position for u in self.world.units}   # "... and freely enter a square occupied by a friendly unit"

        def allowed(a: Position, b: Position) -> bool:
            return civilopedia.zone_step_allowed(a, b, zones, cities, held)
        return allowed

    def _binding_zones(self, fights: bool) -> frozenset[Position]:
        """The zones of control a walker cannot open: every one for a unit that cannot attack; for one that can,
        all but those cast only by units (not a city) of peoples we are at war with or fight through at peace
        (fought_through: a treaty to be broken) - those it may attack away."""
        return self._zones_binding_fighters if fights else self.zones_of_control

    @cached_property
    def _zones_binding_fighters(self) -> frozenset[Position]:
        cleared = {q for q, owners in self.zone_owners.items()
                   if q not in self.city_zones
                   and all(self.at_war_with(o) or o in self.fought_through for o in owners)}
        return self.zones_of_control - cleared

    @cached_property
    def _reaches(self) -> tuple[dict[tuple[bool, Position], frozenset[Position]],
                                dict[bool, list[frozenset[Position]]]]:
        """zone_reach's memo for the turn: the reach by (fights, start), and the reaches followed from a tile in no
        zone, which any unit standing in one shares (the zones bind a step both ways alike) - but for a flood that
        stepped from a zone onto a tile of ours in a zone, the one step not taken back (_reach_from)."""
        return {}, {False: [], True: []}

    @cached_property
    def _land_steps(self) -> dict[Position, tuple[Position, ...]]:
        """Each known land tile with the known land tiles one step from it: the floods' table (zone_reach), kept
        from one belief to the next while the land known is the same."""
        m = self.world.map
        land = frozenset(q for q, t in m.tiles.items() if t.terrain.is_land)
        key = (m.width, m.height, m.wraps)
        kept = _LAND_STEPS.get(key)
        if kept is not None and kept[0] == land:
            return kept[1]
        table = {q: tuple(n for n in m.adjacent(q) if n in land) for q in land}
        _LAND_STEPS.clear()
        _LAND_STEPS[key] = (land, table)
        return table

    def zone_reach(self, unit: Unit) -> frozenset[Position] | None:
        """The tiles `unit` can walk to over the land as we know it while the zones of control stand as we see them
        (GAME.TXT @ZOC: no step from one tile in a zone to another, but into or out of a city or onto a tile a unit of
        ours holds), counted at every step of a way however long - foreign units and cities in the way are no tiles of
        it, but those of peoples we are at war with for a unit that can attack them. None for a unit the zones do not
        hold (zone_step) or one not on land. One flood over the land a region, shared by every unit standing in it:
        the allocator asks it of every task's target (operations.allocate), so the target the zones bar on what we
        know is never chosen; a zone we could not see may still stop the walk (Belief.felt_zones)."""
        began = time.perf_counter()
        try:
            return self._zone_reach(unit)
        finally:
            ZONE_TIME[0] += time.perf_counter() - began

    def _zone_reach(self, unit: Unit) -> frozenset[Position] | None:
        by_unit = self._unit_reaches
        key = (unit.id, unit.position)
        if key in by_unit:
            return by_unit[key]
        stats = self.stats(unit)
        if stats is None or not civilopedia.heeds_zones(stats) or self.continent(unit.position) is None:
            reach = None
        else:
            reach = self._reach_from(unit.position, stats.attack > 0 and self.role(unit) is not Role.SETTLER)
        by_unit[key] = reach
        return reach

    @cached_property
    def _unit_reaches(self) -> dict[tuple[int, Position], frozenset[Position] | None]:
        return {}

    def _reach_from(self, start: Position, fights: bool,
                    through: frozenset[Position] = frozenset()) -> frozenset[Position]:
        memo, shared = self._reaches
        key = (fights, start)
        if key in memo:
            return memo[key]
        zones = self._binding_zones(fights)
        cities = self._city_tiles
        held = self._held_tiles
        steps = self._land_steps
        blocked = self._blocked(fights)
        if start in zones and start not in cities:
            # a start in a zone steps only out of it, into a city or onto a tile of ours: its reach is theirs, and
            # with no flood of its own - most often the one region round it, which holds it already
            firsts = [n for n in steps.get(start, ()) if n not in blocked and n not in through
                      and (n not in zones or n in cities or n in held)]
            parts = {id(r): r for r in (self._reach_from(n, fights, through | {start}) for n in firsts)}
            if len(parts) == 1 and start in (only := next(iter(parts.values()))):
                reach = only
            else:
                reach = frozenset({start}).union(*parts.values())
            memo[key] = reach
            return reach
        for r in shared[fights]:
            if start in r:
                memo[key] = r
                return r
        seen = {start}
        stack = [start]
        one_way = False
        while stack:
            a = stack.pop()
            a_free = a not in zones or a in cities
            for b in steps.get(a, ()):
                if b in seen or b in blocked:
                    continue
                if not a_free and b in zones and b not in cities:
                    if b not in held:
                        continue
                    # a step from a zone onto a tile of ours in a zone: no step leads back unless the tile it came from
                    # is ours as well - the flood is no longer one region every tile of which reaches every other
                    one_way = one_way or a not in held
                seen.add(b)
                stack.append(b)
        reach = frozenset(seen)
        memo[key] = reach
        if not one_way:
            # shared only where every step goes both ways: b1099 s2 t492-566, Engineers in a pocket the zones barred
            # were read as reaching a whole land a flood from outside had entered over a chain of our own units' tiles,
            # and were sent out of it turn after turn ("no way of our own ... the zones of control bar it")
            shared[fights].append(reach)
        ZONE_TIME[1] += 1
        return reach

    def _blocked(self, fights: bool) -> frozenset[Position]:
        """The tiles no walk enters (zone_reach): foreign units and cities - but, for a unit that can attack, the
        units outside a city of peoples we are at war with, which it attacks out of the way."""
        return self._blocked_for_fighters if fights else self.foreign_occupied

    @cached_property
    def _blocked_for_fighters(self) -> frozenset[Position]:
        return self.foreign_occupied - frozenset(q for q, owners in self._bystanders.items()
                                                 if all(self.at_war_with(o) for o in owners))

    def zone_reachable(self, unit: Unit, target: Position) -> bool:
        """Whether `unit` can walk to `target` under the zones of control as we know them this turn (zone_reach): on
        its continent, the target is one of the tiles it reaches - or, where the target is no tile it walks onto (a
        foreign unit or city, a tile unknown), it reaches a tile beside it. A target across the water is a ferry's
        matter, and true here."""
        began = time.perf_counter()
        try:
            return self._zone_reachable(unit, target)
        finally:
            ZONE_TIME[0] += time.perf_counter() - began
            ZONE_TIME[2] += 1

    def _zone_reachable(self, unit: Unit, target: Position) -> bool:
        reach = self._zone_reach(unit)
        if reach is None or target in reach:
            return True
        if self.continent(target) != self.continent(unit.position):
            return True
        t = self.tile(target)
        if t is None or target in self.foreign_occupied:
            return any(n in reach for n in self.world.map.adjacent(target))
        return False

    def settler_way(self, start: Position, site: Position) -> bool:
        """Whether a settler built in the city at `start` could walk to `site` on its land as it lies this turn: no foreign
        units or cities across every way (walled_off), nor the zones of control (zone_reach) - as the allocator asks of
        a settler that stands."""
        began = time.perf_counter()
        try:
            return not self.walled_off(start, site) and site in self._reach_from(start, False)
        finally:
            ZONE_TIME[0] += time.perf_counter() - began

    def cut_off(self, site: Position) -> bool:
        """Whether cities of ours stand on the site's land and a settler built in none of them could walk to it (settler_way)."""
        towns = [c.position for c in self.world.cities if self.continent(c.position) == self.continent(site)]
        return bool(towns) and not any(self.settler_way(t, site) for t in towns)

    # --- exploration --------------------------------------------------------------------------
    @cached_property
    def foreign_occupied(self) -> frozenset[Position]:
        """Tiles with a foreign unit seen this turn or a foreign city: a move there is a fight or a treaty question."""
        return frozenset(s.position for s in self.sightings if s.seen_turn == self.turn) | \
            frozenset(c.position for c in self.world.known_cities)

    @cached_property
    def free_land(self) -> dict[Position, int]:
        """Each known land tile no foreign unit or city holds, with its piece of the land: the pieces a walker keeps to
        while the foreign tiles stand as they are seen this turn (a treaty or no weapon keeps it from walking onto one).
        One flood over the map, whatever the number of walkers asking."""
        tiles = self.world.map.tiles
        adjacent = self.world.map.adjacent
        occupied = self.foreign_occupied
        pieces: dict[Position, int] = {}
        piece = 0
        for start, tile in tiles.items():
            if start in pieces or start in occupied or not tile.terrain.is_land:
                continue
            piece += 1
            pieces[start] = piece
            stack = [start]
            while stack:
                for n in adjacent(stack.pop()):
                    t = tiles.get(n)
                    if n not in pieces and t is not None and t.terrain.is_land and n not in occupied:
                        pieces[n] = piece
                        stack.append(n)
        return pieces

    def walled_off(self, start: Position, target: Position) -> bool:
        """Whether foreign units or cities stand across every way over land from `start` to `target` on its continent,
        so that a unit that cannot fight has no way there while they stand. A foreign tile is reached from beside it.
        b545 t313-324: 29 Settlers, Caravans and Freight held tasks beyond such a bar, 107 given up in 12 turns."""
        here = self.free_land.get(start)
        if here is None or self.continent(target) != self.continent(start):
            return False                              # aboard a ship, or across the water: a matter for ferries
        pieces = self.free_land
        return pieces.get(target) != here and not any(pieces.get(n) == here for n in self.world.map.adjacent(target))

    def pocket_bars(self, start: Position) -> "tuple[frozenset[Position], tuple[Position, ...]] | None":
        """The piece of free land `start` lies on and the foreign tiles beside it, where another piece of the same
        continent is larger: a pocket cut off from the rest of its land. None where it is no pocket."""
        pieces = self.free_land
        here = pieces.get(start)
        continent = self.continent(start)
        if here is None or continent is None:
            return None
        sizes: dict[int, int] = {}
        for q, piece in pieces.items():
            if self.continent(q) == continent:
                sizes[piece] = sizes.get(piece, 0) + 1
        if sizes.get(here, 0) >= max(sizes.values()):
            return None
        pocket = frozenset(q for q, piece in pieces.items() if piece == here)
        bars = {n for q in pocket for n in self.world.map.adjacent(q) if n in self.foreign_occupied}
        return pocket, tuple(sorted(bars, key=lambda b: (b.x, b.y)))

    def frontier(self, continent: int | None) -> tuple[Position, ...]:
        """Known land tiles on the continent that border unexplored tiles (and hold no foreign unit or city)."""
        return tuple(sorted(p for p, c in self.continents.items() if c == continent and p not in self.foreign_occupied
                            and any(self.tile(n) is None for n in self.world.map.adjacent(p))))

    def land_links(self, reach: int = JOIN_REACH) -> dict[Position, tuple[KnownCity, float]]:
        """H156: the frontier tiles of our continents that face a known foreign city on a continent not ours across
        unexplored tiles only, within `reach` - the city maybe on our land, the gap between unseen (`continents`
        numbers only seen tiles: b014's Fukushima / Yokohama stood on the Romans' own continent and read overseas) -
        with the city and the chance of a land link: the land model's chance of each unexplored tile on the straight
        walk from the frontier tile to the city (terrain_model); 0 where a tile on it is known sea. Per frontier tile,
        the city with the best chance."""
        ours = self.my_continents
        out: dict[Position, tuple[KnownCity, float]] = {}
        far = [k for k in self.world.known_cities if k.owner != BARBARIANS
               and self.continent(k.position) not in ours]
        if not far or not ours:
            return out
        edge = [p for c in sorted(ours) for p in self.frontier(c)]
        for k in far:
            for f in edge:
                if self.distance(f, k.position) > reach:
                    continue
                chance = self._link_chance(f, k.position)
                if chance > 0.0 and chance > out.get(f, (k, 0.0))[1]:
                    out[f] = (k, chance)
        return out

    def _link_chance(self, start: Position, goal: Position) -> float:
        """The chance the straight walk from `start` to `goal` is land: each step to the adjacent tile nearest the
        goal; a known tile land or sea for sure, an unexplored one by the land model."""
        chance, at = 1.0, start
        for _ in range(2 * self.distance(start, goal) + 2):         # (each step nears the goal: a bound for safety)
            if at == goal:
                break
            at = min(self.world.map.adjacent(at), key=lambda q: (self.distance(q, goal), q.x, q.y))
            if at == goal:
                break
            tile = self.tile(at)
            if tile is None:
                chance *= self.terrain_model.p_land(at)
            elif not tile.terrain.is_land:
                return 0.0
        return chance

    def unknown_land_near(self, position: Position, radius: int = 2) -> float:
        """Expected number of land tiles among the unexplored tiles within `radius` moves (terrain_model.py)."""
        total = 0.0
        for dy in range(-2 * radius, 2 * radius + 1):
            y = position.y + dy
            if not 0 <= y < self.height:
                continue
            for dx in range(-2 * radius, 2 * radius + 1):
                if (dx + dy) % 2 or abs(dx) + abs(dy) > 2 * radius:
                    continue
                q = Position((position.x + dx) % self.wrap if self.wrap else position.x + dx, y)
                if self.tile(q) is None:
                    total += self.terrain_model.p_land(q)
        return total

    def unknown_within(self, position: Position, radius: int) -> int:
        """The unexplored tiles within `radius` moves of `position`: the unknown a unit standing there would be on
        the way to opening (campaign.search_target) - land or sea alike, as the map shows neither."""
        count = 0
        for dy in range(-2 * radius, 2 * radius + 1):
            y = position.y + dy
            if not 0 <= y < self.height:
                continue
            for dx in range(-2 * radius, 2 * radius + 1):
                if (dx + dy) % 2 or abs(dx) + abs(dy) > 2 * radius:
                    continue
                x = (position.x + dx) % self.wrap if self.wrap else position.x + dx
                if 0 <= x < self.width and self.tile(Position(x, y)) is None:
                    count += 1
        return count

    def hidden_land(self, continents: Iterable[int], towns: Iterable[Position] | None = None) -> float:
        """Expected land beyond the explored edge of the given continents (the unexplored tiles next to it); with `towns`,
        beyond the edges a settler built in one of them could walk to (settler_way). None where no city can be founded
        any more (no_room)."""
        if self.no_room:
            return 0.0
        seen: set[Position] = set()
        total = 0.0
        starts = None if towns is None else tuple(towns)
        for c in continents:
            near = None if starts is None else [t for t in starts if self.continent(t) == c]
            for edge in self.frontier(c):
                if near is not None and not any(self.settler_way(t, edge) for t in near):
                    continue
                for q in self.world.map.adjacent(edge):
                    if q not in seen and self.tile(q) is None:
                        seen.add(q)
                        total += self.terrain_model.p_land(q)
        return total

    # --- the sea -------------------------------------------------------------------------------
    def seas_at(self, position: Position) -> frozenset[int]:
        """The seas a ship on `position` can sail: its own, or those next to the port it lies in."""
        if position in self.seas:
            return frozenset({self.seas[position]})
        return frozenset(self.seas[n] for n in self.world.map.adjacent(position) if n in self.seas)

    @cached_property
    def _beside_land(self) -> frozenset[Position]:
        """Every tile next to known land, worked out once: a trireme's route search asked it of each tile it looked
        at, tile by tile, and with the whole map known (the Apollo Program) b229's turn start spent three minutes
        planning ferries - every turn, until the watchdog cut it short and the turn went unplanned."""
        return civilopedia.beside_land(self.world.map)

    def is_coast(self, position: Position) -> bool:
        """An ocean tile next to known land."""
        return position in self._beside_land

    # --- the road network ----------------------------------------------------------------------
    def step_cost(self, a: Position, b: Position) -> float:
        """Moves a land unit spends stepping from `a` to `b`: nothing along a railroad, a third along a road (both
        tiles must have it), else the terrain's cost."""
        # the cities' tiles once a belief: made anew per step it cost seconds a turn
        return civilopedia.step_cost(self.world.map, a, b, self._city_tiles)

    @cached_property
    def _city_tiles(self) -> frozenset[Position]:
        return frozenset(self.all_cities)

    def passage(self, a: Position, b: Position, free: frozenset[int],
                prices: "Mapping[int, float] | None" = None, detour: bool = False) -> float:
        """What a step between a and b costs beyond its moves for the zones of control and the foreign units in the way
        (the user, 2026-10-17 and 2026-10-25: sneak round or fight through, and a third party's way is avoided where
        that costs little - a war with it opens a new front - and fought through where avoiding costs more): 0 for a
        free step; where it takes a fight with a power in `free` (at war with us, or the one we march on) the price of
        clearing the units that bar it by the combat model (clearing_moves: their strength on their terrain against
        our best attacker, the attackers expected lost weighed in the campaign's turns) - the way round is taken where
        its extra moves cost less (the user, 2026-11-27: a priced choice, not a blanket permission); `detour`: no
        fight at all (the way round alone, for the line that sets the two against each other); THIRD_PARTY_PASSAGE
        where it takes a war with anyone else - or that power's price in `prices` (the last resort's: what its war
        takes off the odds of destroying the rival's ship, bot.passage_prices); a third party's zones are never opened
        by a fight here (its war is a decision of its own). Symmetric, so a search from the goal outward prices the
        walk in as the walk out."""
        def third(owners: frozenset[int]) -> float:
            if prices is None:
                return THIRD_PARTY_PASSAGE
            return max(ZOC_FIGHT, max(prices.get(o, THIRD_PARTY_PASSAGE) for o in owners - free))

        def zone_side(q: Position, owners: frozenset[int]) -> float:
            if not owners <= free:
                return third(owners)
            return float("inf") if detour or q in self.city_zones else self.zone_clearing_moves(q, free)

        zones = self.zone_owners
        held = self._held_tiles
        cities = self._city_tiles
        extra = 0.0
        za, zb = zones.get(a), zones.get(b)
        if a in self.city_zones and b in self.city_zones and a not in cities and b not in cities and a not in held:
            # from beside a manned city to beside a manned city: no fight clears a zone the city casts, short of
            # taking it, and the way the force is marched (tactics._way) has no such step. The search runs from the
            # target out, so `a` is the tile the walker enters: of ours, it may (GAME.TXT @ZOC)
            return float("inf")
        if za is not None and zb is not None and a not in cities and b not in cities and b not in held \
                and a not in held:
            # either side's casters cleared lets the step through: the cheaper side is fought
            extra += min(zone_side(a, za), zone_side(b, zb))
        for q in (a, b):
            owners = self._bystanders.get(q)
            if owners:
                extra += (float("inf") if detour else self.clearing_moves(q)) if owners <= free else third(owners)
        return extra

    @cached_property
    def way_fighter(self) -> "tuple[UnitStats, bool] | None":
        """Our best ground attacker by its attack (a veteran first): the one a fight on the way is priced for
        (clearing_moves); None with no attacker - the flat ZOC_FIGHT then."""
        best: tuple[int, bool, UnitStats] | None = None
        for u in self.world.units:
            st = self.stats(u)
            if st is None or st.attack <= 0 or st.domain is not Domain.GROUND or self.role(u) is not Role.ATTACKER:
                continue
            if best is None or (st.attack, u.veteran) > best[:2]:
                best = (st.attack, u.veteran, st)
        return (best[2], best[1]) if best is not None else None

    @cached_property
    def _clearing_memo(self) -> dict[Position, float]:
        return {}

    def clearing_moves(self, q: Position) -> float:
        """The price, in moves of our best attacker, of clearing the foreign land units seen this turn on `q` (not a
        city) by fighting them - the march's own reckoning (tactics._way's `clearing`): for each, one attack a turn at
        the odds the combat model gives on their terrain (fortified where a defender), its expected attempts (1/odds)
        and the attackers expected lost weighed at CLEAR_LOST_TURNS; infinite where a fight's odds are under
        CLEAR_FLOOR. ZOC_FIGHT where we have no attacker or do not know a unit's kind."""
        memo = self._clearing_memo
        if q in memo:
            return memo[q]
        fighter, t = self.way_fighter, self.tile(q)
        here = [s for s in self.sightings if s.seen_turn == self.turn and s.position == q and s.owner != self.my_civ]
        price = ZOC_FIGHT
        if fighter is not None and t is not None and here:
            mine, veteran = fighter
            turns = 0.0
            for s in here:
                theirs = self.knowledge.unit(s.kind)
                if theirs is None:
                    turns = -1.0
                    break
                odds = civilopedia.fight(mine, theirs, t.terrain, river=t.river, attacker_veteran=veteran,
                                         defender_veteran=s.veteran, defender_damage=s.damage,
                                         fortified=theirs.role is Role.DEFENDER,
                                         fortress=Improvement.FORTRESS in t.improvements,
                                         attacker_side=civilopedia.Side.OURS,
                                         defender_side=civilopedia.Side.BARBARIAN if s.owner == BARBARIANS
                                         else civilopedia.Side.RIVAL)
                if odds < CLEAR_FLOOR:
                    turns = float("inf")
                    break
                turns += 1.0 / odds + (1.0 - odds) * CLEAR_LOST_TURNS
            if turns >= 0.0:
                price = turns * max(1, mine.moves)
        memo[q] = price
        return price

    def zone_clearing_moves(self, q: Position, free: frozenset[int]) -> float:
        """The price of opening the zone of control on `q` by fighting its casters (powers in `free`): the units seen
        this turn beside it, each tile's clearing_moves - ZOC_FIGHT where none is seen (a zone felt, or cast by a unit
        out of sight)."""
        casters = [n for n in self.world.map.adjacent(q)
                   if (o := self._bystanders.get(n)) is not None and o <= free]
        if not casters:
            return ZOC_FIGHT
        return sum(self.clearing_moves(n) for n in casters)

    @cached_property
    def city_zones(self) -> frozenset[Position]:
        """The tiles beside a manned foreign city not allied to us (zone_owners): a zone no fight clears."""
        allied = {p.civ for p in self.world.powers if Treaty.ALLIANCE in p.treaties}
        return frozenset(q for c in self.world.known_cities
                         if c.occupied and c.owner != self.my_civ and c.owner not in allied
                         for q in self.world.map.adjacent(c.position))

    @cached_property
    def _foreign_city_tiles(self) -> frozenset[Position]:
        return frozenset(k.position for k in self.world.known_cities if k.owner != self.my_civ)

    @cached_property
    def _held_tiles(self) -> frozenset[Position]:
        return frozenset(u.position for u in self.world.units)

    @cached_property
    def _bystanders(self) -> dict[Position, frozenset[int]]:
        """Foreign land units seen this turn outside cities, by tile and owner: a step onto one is a fight."""
        out: dict[Position, set[int]] = {}
        for s in self.sightings:
            if s.seen_turn == self.turn and s.owner != self.my_civ and s.position not in self._city_tiles:
                out.setdefault(s.position, set()).add(s.owner)
        return {q: frozenset(o) for q, o in out.items()}

    def travel(self, start: Position, limit: float, free: frozenset[int] | None = None,
               prices: "Mapping[int, float] | None" = None, detour: bool = False) -> dict[Position, float]:
        """Moves from `start` to every land tile within `limit` moves, over the known land and its roads - and, given
        `free` (the powers whose units are fought where they stand in the way: at war with us, the target's owner),
        the zones of control and foreign units priced by `passage`, and no way through a foreign city but from
        `start`: a city in the way is taken first (tactics._way, consider_waypoint). h9p t411: "strike now with 15"
        for a stack whose way ran over Bangalore's railroad tile, free of moves and zones; it could not step, the
        peace was broken for it and it fought Bangalore instead."""
        foreign = self._foreign_city_tiles if free is not None else frozenset()
        if free is not None:
            free = free | {p.civ for p in self.world.powers if self.at_war_with(p.civ)} | {BARBARIANS}
        cost = {start: 0.0}
        heap = [(0.0, start)]
        while heap:
            c, p = heapq.heappop(heap)
            if c > cost.get(p, float("inf")) or c > limit:
                continue
            for n in self.world.map.adjacent(p):
                if n in foreign:
                    continue
                nc = c + self.step_cost(p, n)
                if free is not None and nc <= limit:
                    nc += self.passage(p, n, free, prices, detour)
                if nc <= limit and nc < cost.get(n, float("inf")):
                    cost[n] = nc
                    heapq.heappush(heap, (nc, n))
        return cost

    def agent_way(self, start: Position, target: Position, moves: int) -> float:
        """The moves a unit that heeds no zones of control (an agent) spends from `start` into `target` over the known
        land and its roads (`travel`, no units priced), infinite beyond `moves` - one search per start a belief."""
        key = (start, moves)
        ways = self._agent_ways.get(key)
        if ways is None:
            ways = self._agent_ways[key] = self.travel(start, moves + 1e-6)   # (six road steps sum past 2.0)
        return ways.get(target, float("inf"))

    @cached_property
    def _agent_ways(self) -> dict[tuple[Position, int], dict[Position, float]]:
        return {}

    def seen_way(self, start: Position, target: Position, moves: int) -> float:
        """H183 rev 8: `agent_way` over tiles we see now (`our_sight`) and no foreign unit or city seen on them -
        the target excepted; infinite where every way in runs through our fog. The second machine's L47: Ephesos's
        agents stopped 3 tiles out, two hidden Greek units on their road in our fog, and died as a stack. Rev 9
        (L50: rev 8 left one stage of six Greek cities, our own city, and dropped the clean Delphi stage for a fogged
        step): a tile in our fog is walked where it lies beyond FOG_CLEAR tiles of every foreign unit ever seen
        (where it was last seen) and every foreign city known (`fog_kept_clear`)."""
        key = (start, moves)
        ways = self._seen_ways.get(key)
        if ways is None:
            sight, occupied, limit = self.our_sight | self.fog_kept_clear, self.foreign_occupied, moves + 1e-6
            cost = {start: 0.0}
            heap = [(0.0, start)]
            while heap:
                c, p = heapq.heappop(heap)
                if c > cost.get(p, float("inf")) or p in occupied:
                    continue
                for n in self.world.map.adjacent(p):
                    if n not in sight and n != target:
                        continue
                    nc = c + self.step_cost(p, n)
                    if nc <= limit and nc < cost.get(n, float("inf")):
                        cost[n] = nc
                        heapq.heappush(heap, (nc, n))
            ways = self._seen_ways[key] = cost
        return ways.get(target, float("inf"))

    @cached_property
    def _seen_ways(self) -> dict[tuple[Position, int], dict[Position, float]]:
        return {}

    @cached_property
    def fog_kept_clear(self) -> frozenset[Position]:
        """H183 rev 9: the known tiles beyond FOG_CLEAR tiles of every foreign unit's last sighting and every foreign
        city known - fog an agent's way in may cross (seen_way)."""
        near = {q for p in {s.position for s in self.sightings} | {c.position for c in self.world.known_cities}
                for q in self.within(p, FOG_CLEAR)}
        return frozenset(p for p in self.world.map.tiles if p not in near)

    def walk_in(self, ways: dict[Position, float], at: Position) -> float:
        """Moves from `at` to beside the start of `ways` (Belief.travel from a city out): the ways count the tile each
        step enters, so the walk in begins with the neighbour cheapest from there - 0 beside it already; infinite
        beyond the reckoning. The one estimate of when a land unit gets to a city (campaign timing, last resort).
        The first step is under the zones too: none from beside a manned city to beside a manned city."""
        boxed = at in self.city_zones and at not in self._city_tiles
        return min((ways[q] for q in self.world.map.adjacent(at) if q in ways
                    and not (boxed and q in self.city_zones and q not in self._city_tiles
                             and q not in self._held_tiles)), default=float("inf"))

    @cached_property
    def city_travel(self) -> dict[Position, dict[Position, float]]:
        """For each of our cities, the moves to the others within reinforcing reach, over the roads."""
        own = {c.position for c in self.world.cities}
        out: dict[Position, dict[Position, float]] = {}
        for c in self.world.cities:
            reach = self.travel(c.position, 6.0)          # REINFORCE_REACH
            out[c.position] = {o: reach[o] for o in own if o != c.position and o in reach}
        return out

    @cached_property
    def foreign_network(self) -> frozenset[Position]:
        """Road tiles of the networks of powers we are not allied with: those about their cities (the map does not
        say whose a road is; one within three tiles of a foreign city is taken as theirs)."""
        foreign = [k.position for k in self.world.known_cities if k.owner != self.my_civ and self.hostility(k.owner) > 0]
        road = {Improvement.ROAD, Improvement.RAILROAD}
        return frozenset(p for p, t in self.world.map.tiles.items() if road & t.improvements
                         and any(self.distance(p, f) <= 3 for f in foreign))

    @cached_property
    def foreign_junctions(self) -> frozenset[Position]:
        """The tiles where a road would join our network to a foreign one with no city of ours beside it to hold the
        junction: an enemy on the roads reaches our cities at a third of the moves (at none by rail)."""
        near = {p for f in self.foreign_network for p in (f, *self.world.map.adjacent(f))}
        held = {p for c in self.world.cities for p in (c.position, *self.world.map.adjacent(c.position))}
        return frozenset(near - held)

    def joins_foreign(self, p: Position) -> bool:
        return p in self.foreign_junctions

    def coastal_water(self, p: Position) -> bool:
        """Where a trireme may end its turn: water beside known land, or a port of ours."""
        return civilopedia.near_land(p, self._beside_land, self._my_cities_by_tile)

    def coastal_path(self, start: Position, goal: "Callable[[Position], bool]", reach: int,
                     limit: int = 3000) -> list[Position] | None:
        """The shortest way for a ship the sea may swallow (a trireme) to the nearest coastal tile `goal` accepts:
        through known water, crossing open water no more than `reach - 1` tiles at a stretch - a strait it crosses in
        one turn and lands beside the coast again - and never ending on open water. The tiles after `start`, or None
        when no such tile is in reach."""
        def water(p: Position) -> bool:
            t = self.tile(p)
            if t is None or p in self.foreign_occupied and self.my_city_at(p) is None:
                return False
            return self.my_city_at(p) is not None or not t.terrain.is_land

        first = (start, 0)
        # the search from a start is made once a belief and read for every goal: a ferry plan asks it of thirty
        # targets, and each search of its own cost a second (b229, the whole map known)
        key = (start, reach, limit)
        cached = self._coastal_searches.get(key)
        if cached is None:
            came: dict[tuple[Position, int], tuple[Position, int]] = {first: first}
            order: list[tuple[Position, int]] = []
            queue = deque([first])
            while queue and len(came) < limit:
                here = queue.popleft()
                order.append(here)
                for n in self.world.map.adjacent(here[0]):
                    if not water(n):
                        continue
                    state = (n, 0) if self.coastal_water(n) else (n, here[1] + 1)
                    if state[1] > reach - 1 or state in came:
                        continue
                    came[state] = here
                    queue.append(state)
            order.extend(queue)                       # reached, not yet expanded: still in breadth-first order
            cached = self._coastal_searches[key] = (came, order)
        came, order = cached
        found = next((h for h in order if h[0] != start and goal(h[0]) and self.coastal_water(h[0])), None)
        if found is None:
            return None
        path = [found]
        while came[path[-1]] != first:
            path.append(came[path[-1]])
        return [p for p, _ in reversed(path)]

    @cached_property
    def _sea_searches(self) -> dict[frozenset[Position], dict[Position, int]]:
        return {}

    def sailable(self, position: Position) -> bool:
        """Whether a seagoing ship may sail onto the tile as far as we know: water, a port of ours, or a tile never
        seen - open water until it is (the ship takes a step and looks again). Every voyage reckoned and every ship's
        own way take this one view: with known water alone, b333's force for a capital across the uncharted ocean
        was "13 turns" off for forty turns while its Caravels found "no way" out of port."""
        return civilopedia.sailable(self.world.map, position, self._my_cities_by_tile, unknown_is_water=True)

    def sea_reach(self, starts: frozenset[Position], limit: int = 20000) -> Mapping[Position, int]:
        """The tiles a seagoing ship sails from the nearest of `starts` (ports of ours, or water) to every tile it
        can reach (sailable): the way round the land, which the straight distance is not. Made once a belief for
        each set of starts."""
        steps = self._sea_searches.get(starts)
        if steps is None:
            steps = dict.fromkeys(starts, 0)
            queue = deque(starts)
            while queue and len(steps) < limit:
                here = queue.popleft()
                for n in self.world.map.adjacent(here):
                    if n in steps:
                        continue
                    if not self.sailable(n):
                        continue
                    steps[n] = steps[here] + 1
                    queue.append(n)
            self._sea_searches[starts] = steps
        return steps

    def sea_steps(self, start: Position, goal: "Callable[[Position], bool]") -> int | None:
        """The tiles a seagoing ship sails from `start` to the nearest water `goal` accepts (sea_reach); None when no
        such tile is reached. The straight distance put a capital across the world sixteen turns away,
        the way round the continents thirty (replay3b237)."""
        return min((n for p, n in self.sea_reach(frozenset({start})).items() if goal(p)), default=None)

    def sea_frontier(self, sea: int) -> tuple[Position, ...]:
        """Known ocean tiles of the sea that border unexplored tiles - made once a sea for this belief (each trial
        allocation asks it for every ship and explorer)."""
        known = self._sea_frontiers.get(sea)
        if known is None:
            known = self._sea_frontiers[sea] = tuple(sorted(
                p for p, c in self.seas.items() if c == sea
                and any(self.tile(n) is None for n in self.world.map.adjacent(p))))
        return known

    @cached_property
    def _sea_frontiers(self) -> dict[int, tuple[Position, ...]]:
        """sea_frontier's answers by sea."""
        return {}

    @cached_property
    def isolated(self) -> bool:
        """We know no other power and no foreign city: the world beyond our shores is still to be found."""
        return not self.world.powers and not self.world.known_cities

    # --- own assets ---------------------------------------------------------------------------
    def stats(self, unit: Unit) -> UnitStats | None:
        return self.knowledge.unit(unit.kind)

    def role(self, unit: Unit) -> Role:
        return self.knowledge.role(unit.kind)

    def defenders_at(self, position: Position) -> tuple[Unit, ...]:
        return tuple(u for u in self.world.units_at(position) if self.role(u) in (Role.DEFENDER, Role.ATTACKER))

    def defense_at(self, position: Position) -> float:
        total = 0.0
        for u in self.defenders_at(position):
            s = self.stats(u)
            if s is not None:
                total += s.defense_value * (1.5 if u.veteran else 1.0)
        return total

    @cached_property
    def my_continents(self) -> frozenset[int]:
        return frozenset(c for city in self.world.cities if (c := self.continent(city.position)) is not None) | \
            frozenset(c for u in self.world.units if (c := self.continent(u.position)) is not None)

    @cached_property
    def city_lands(self) -> frozenset[int]:
        """The continents a city of ours stands on: where a campaign is staged overland. `my_continents` counts a land
        a unit of ours stands on too, so a force landed beside its target made that land "ours" with no city to stage
        from, and every city on it left campaign.candidates - b182 t450: twelve attackers ashore beside Uruk, the last
        rival city, and the conquest's entry read there (conquest_entry) was gone the turn they landed."""
        return frozenset(c for city in self.world.cities if (c := self.continent(city.position)) is not None)


# --- building the belief ------------------------------------------------------------------------
def same_land(old: WorldMap, new: WorldMap) -> bool:
    """Whether two pictures of the map have the same known tiles, each land or water alike - all that the continents
    and seas (WorldMap.regions) are numbered from. A refresh during the turn reads the map anew (a new WorldMap each
    time) and the flood fills ran again on every unit's move: 0.2 s a time on a known map of 17,000 tiles, on 0.5 of
    a core about a tenth of the turn's wall time (b577, h34g t401-404, py-spy); the comparison takes 4 ms."""
    if old is new:
        return True
    if (old.width, old.height, old.wraps) != (new.width, new.height, new.wraps) or len(old.tiles) != len(new.tiles):
        return False
    was = old.tiles
    return all((o := was.get(p)) is not None and o.terrain.is_land is t.terrain.is_land for p, t in new.tiles.items())


def in_sight(world: World) -> frozenset[Position]:
    """The foreign cities a unit of ours stands beside or a city of ours takes into its own area (H158's arm off: the
    walls read only there, as the bot server once handed them out)."""
    eyes = [(u.position, UNIT_SIGHT) for u in world.units] + [(c.position, CITY_SIGHT) for c in world.cities]
    return frozenset(k.position for k in world.known_cities
                     if any(abs(at.x - k.position.x) <= 2 * r and abs(at.y - k.position.y) <= 2 * r for at, r in eyes))


UNIT_SIGHT, CITY_SIGHT = 1, 2      # H158 off: how near a unit or a city of ours stands to a city whose walls it reads


def update(previous: Belief | None, world: World, knowledge: Knowledge,
           reports: "Mapping[Position, CityIntelligence] | None" = None, drawn_defence: bool = True,
           assault_shrinks: bool = False) -> Belief:
    """What we believe now, from what we believed and what we can see - and from what agents brought back.

    `reports` are the city screens agents have walked in and read. They are the only word on what a city holds
    beyond its walls, so they are folded in over what the map alone showed. `drawn_defence` is H158's arm,
    `assault_shrinks` H165's."""
    turn = world.clock.turn
    if previous is not None and same_land(previous.world.map, world.map):
        continents: Mapping[Position, int] = previous.continents
        seas: Mapping[Position, int] = previous.seas
    else:
        continents, seas = world.map.regions(), world.map.regions(land=False)
    sightings = remember_sightings(previous.sightings if previous else (), world,
                                   lambda kind: s.moves if (s := knowledge.unit(kind)) is not None else 1)
    # What we can see of a foreign city now replaces what we remember; what we cannot see, we go on remembering.
    facts = dict(previous.facts) if previous else {}
    seen = frozenset(k.position for k in world.known_cities) if drawn_defence else in_sight(world)
    for k in world.known_cities:
        if k.position not in seen:
            continue
        was = facts.get(k.position)
        # What an agent brought back from inside is kept: the map cannot show it, so a fresh look at the walls
        # is no reason to forget the coastal fortress somebody walked in and counted.
        facts[k.position] = CityFact(k.name, turn, k.walled,
                                     was.buildings if was else frozenset(), was.looked_turn if was else None)
    for where, report in (reports or {}).items():
        was = facts.get(where)
        if was is None or was.looked_turn is None or report.turn >= was.looked_turn:
            facts[where] = CityFact(report.city.name, max(report.turn, was.seen_turn if was else report.turn),
                                   ImprovementKey.CITY_WALLS in keys_of(report.buildings), keys_of(report.buildings),
                                   report.turn)
    # a cease-fire's age: from the turn it was first seen (the game keeps its mark beside a peace signed after it - the
    # peace settles it; a belief remembered from before the field has none)
    begun: Mapping[int, int] = getattr(previous, "truces", {}) if previous is not None else {}
    truces = {p.civ: begun.get(p.civ, turn) for p in world.powers
              if Treaty.CEASE_FIRE in p.treaties and not p.treaties & {Treaty.PEACE, Treaty.ALLIANCE, Treaty.WAR,
                                                                       Treaty.VENDETTA}}
    # the zones felt this turn hold while the turn's picture is read again (the unseen unit is still there)
    felt = previous.felt_zones if previous is not None and previous.turn == turn else frozenset()
    arsenal = remember_arsenal(getattr(previous, "arsenal", {}) if previous is not None else {}, sightings, turn)
    veterans = remember_arsenal(getattr(previous, "veterans", {}) if previous is not None else {},
                                (s for s in sightings if s.veteran), turn)
    return Belief(turn, world.my_civ, world, knowledge, sightings, continents, seas, facts, drawn_defence, seen,
                  truces=truces, felt_zones=felt,
                  no_room=getattr(previous, "no_room", False), arsenal=arsenal, veterans=veterans, assault_shrinks=assault_shrinks)


def remember_arsenal(previous: "Mapping[int, Mapping[UnitType, int]]", sightings: Iterable[Sighting],
                     turn: int) -> dict[int, dict[UnitType, int]]:
    """Each people's kinds of unit seen in its hands, with the last turn each was seen, for ARSENAL_MEMORY turns."""
    out: dict[int, dict[UnitType, int]] = {owner: {k: t for k, t in kinds.items() if turn - t <= ARSENAL_MEMORY}
                                           for owner, kinds in previous.items()}
    for s in sightings:
        kinds = out.setdefault(s.owner, {})
        if s.seen_turn > kinds.get(s.kind, -1):
            kinds[s.kind] = s.seen_turn
    return {owner: kinds for owner, kinds in out.items() if kinds}
