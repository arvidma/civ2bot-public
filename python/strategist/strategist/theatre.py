"""Theatres: what a continent - or one people's part of it - is worth to us, how likely we are to get it, and by which
means. The same reckoning for a settler, an agent and an army.

Step one, what we want (`want`): the free land on the continent, in the sites a settlement plan would take there, and
each people's cities on it, each at what taking it is worth (campaign.target_value, its wonders' prizes). Step two,
whether it is plausible (`odds`): for the free land, how many peoples race us for it; for a people's cities, how far
we outclass it - our best attacker against its best defender seen, our cities against its own - and the sea between,
and what of it the treasury could buy. Step three, the means (`Method`): settle the land, buy the cities, conquer them;
each method's expected worth is what is wanted, times its odds, less what it costs. The best theatre and its method
are the realm's ambition abroad - and where no war looks feasible, the smaller targets and the spaceship are worth more.

Pure: `theatres()` from the belief and a few numbers the bot measures.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Sequence

from civ2bot.rulebook import Ability
from civ2bot.world import Position, Treaty
from . import berserk, campaign, ferry, operation
from .belief import Belief
from .knowledge import UnitStats
from .operations import CITY_HORIZON, CITY_RAMP, REVOLT_PER_SIZE, TILES_PER_SITE, buy_worth, city_value, expansion_premium
from .strategy import GOOD_SITE
from .value import Weights, annuity

SITE_SPACING = 3                     # tiles between the sites counted on a continent's free land
SITES_COUNTED = 12                   # sites counted at most on one continent
SEA_ODDS = 0.6                       # what the sea between does to the odds of a war on another continent
LAND_RACE = 1.0                      # how much each rival people on a continent takes from our share of its land
WAR_COST_PER_CITY = 60.0             # what a war costs us besides, for each city of theirs it is fought against
SETTLE_COST = 40.0                   # a settler's shields and the citizen it takes, each site
ODDS_STEEPNESS = 2.0                 # how sharply the odds of a war rise with how far we outclass them
# H45, overseas sites in the posture (overseas_sites): b598 built up at 5-15 cities from t63 to t207 with overseas
# land known, the posture counting the sites of its own continents only; 60 of 434 strategist seats (b245-b603) stood
# in BUILD_UP with under six sites at home and land known overseas
COLONY_LANDS = 0.45                  # the share of colony ferries that land: 39 landed against 53 given up before t200
                                     # in the bulk logs (b245-b603; one given up may be planned again and land)
HOME_WALK = 4                        # turns a settler walks to a site at home: what a voyage is counted beyond
OVERSEAS_COUNTED = 12                # overseas sites counted at most, the best first


class Method(Enum):
    SETTLE = "settle"
    BUY = "buy"
    CONQUER = "conquer"


@dataclass(frozen=True)
class Theatre:
    """A continent's free land (`owner` None), or one people's cities on a continent."""
    continent: int
    owner: int | None
    want: float                      # step one: what it is worth to us
    odds: Mapping[Method, float]     # step two: how likely each method is to get it
    worth: Mapping[Method, float]    # step three: what each method is expected to bring, its cost deducted
    home: bool                       # a continent we have a city on

    @property
    def best(self) -> tuple[Method, float] | None:
        if not self.worth:
            return None
        m = max(self.worth, key=lambda k: (self.worth[k], k.value))
        return m, self.worth[m]

    def __str__(self) -> str:
        who = "free land" if self.owner is None else f"civ {self.owner}"
        best = self.best
        how = f"{best[0].value} {best[1]:.0f}" if best else "-"
        return f"{who} on continent {self.continent}{' (home)' if self.home else ''}: want {self.want:.0f}, {how}"


def war_odds(our_attack: float, our_cities: int, their_defence: float, their_cities: int, overseas: bool) -> float:
    """How likely a war against a people's cities is to take them: from how far we outclass them, our best attacker
    against their best defender seen (theirs taken as ours where none was seen) and our cities against theirs, each
    counted half, steepened (ODDS_STEEPNESS) - even odds where we are equal - and the sea between (SEA_ODDS)."""
    if our_attack <= 0 or our_cities <= 0:
        return 0.0
    quality = our_attack / (their_defence if their_defence > 0 else our_attack)
    size = our_cities / max(1, their_cities)
    r = (quality * size) ** 0.5
    odds = float(r ** ODDS_STEEPNESS) / (1.0 + float(r ** ODDS_STEEPNESS))
    return odds * (SEA_ODDS if overseas else 1.0)


def theatres(belief: Belief, w: Weights, our_attack: float, defence_seen: Mapping[int, float], treasury: int,
             prizes: "Mapping[Position, float] | None" = None, revolt_per_size: float = REVOLT_PER_SIZE,
             holds: "Mapping[int, float] | None" = None) -> list[Theatre]:
    """Every theatre known, best expected worth first. `holds`: each people's chance a city bought from it is held
    (bot.hold_chance; 1 where none is given) - a purchase is its worth held, less its bribe at the gold weight."""
    home = belief.my_continents
    ours = len(belief.world.cities)
    out: list[Theatre] = []
    continents = {c for c in belief.continents.values()}
    # every continent's sites in one look over the map, not one look a continent (profiled: 1.7 s on a world of a
    # hundred tiles a side)
    by_continent: dict[int, list[tuple[Position, float]]] = {}
    for p, v in belief.candidate_sites(w, continents, 0.0):
        if (n := belief.continent(p)) is not None:
            by_continent.setdefault(n, []).append((p, v))
    for continent in sorted(continents):
        on_it = [k for k in belief.world.known_cities if belief.continent(k.position) == continent
                 and k.owner != belief.my_civ]
        owners = sorted({k.owner for k in on_it})
        # the free land: the sites a plan would take, spaced, the best first - shared with every people on it
        sites: list[tuple[Position, float]] = []
        for p, v in by_continent.get(continent, []):
            if len(sites) >= SITES_COUNTED:
                break
            if all(belief.distance(p, q) >= SITE_SPACING for q, _ in sites):
                sites.append((p, v))
        if sites:
            per_city = annuity(1.0, w.discount, start_in=1, horizon=CITY_HORIZON, left=w.turns_left) * CITY_RAMP * w.expansion
            want = sum(v for _, v in sites) * per_city
            share = 1.0 / (1.0 + LAND_RACE * len(owners))
            out.append(Theatre(continent, None, want, {Method.SETTLE: share},
                               {Method.SETTLE: want * share - SETTLE_COST * len(sites)}, continent in home))
        for owner in owners:
            cities = [k for k in on_it if k.owner == owner]
            want = sum(campaign.target_value(belief, k) + (prizes or {}).get(k.position, 0.0) for k in cities)
            overseas = continent not in home
            odds_war = war_odds(our_attack, ours, defence_seen.get(owner, 0.0), len(cities), overseas)
            cost = WAR_COST_PER_CITY * len(cities) + (campaign.TREATY_BREAK if belief.under_treaty(owner) else 0.0)
            prices = sum(revolt_per_size * max(1, k.size_when_seen) * (1 if belief.at_war_with(owner) else 2)
                         for k in cities)
            power = next((p for p in belief.world.powers if p.civ == owner), None)
            allied = power is not None and Treaty.ALLIANCE in power.treaties
            odds_buy = 0.0 if allied or prices <= 0 else min(1.0, treasury / prices)
            held = (holds or {}).get(owner, 1.0)
            bought = sum(buy_worth(belief, k, held) - revolt_per_size * max(1, k.size_when_seen)
                         * (1 if belief.at_war_with(owner) else 2) * w.gold for k in cities)
            worth = {Method.CONQUER: want * odds_war - cost, Method.BUY: bought * odds_buy}
            out.append(Theatre(continent, owner, want, {Method.CONQUER: odds_war, Method.BUY: odds_buy}, worth,
                               continent in home))
    return sorted(out, key=lambda t: (-(t.best[1] if t.best else 0.0), t.continent, t.owner or -1))


def overseas_sites(belief: Belief, w: Weights, ship: UnitStats | None, gold: int, places: int = 4,
                   shipyard: tuple[int, int] | None = None) -> float:
    """The sites overseas as the posture counts sites at home (H45): each a fraction of one, what founding there keeps
    of a site at home - the turns to the landing beyond a walk at home (HOME_WALK) discounted, by the one estimate of
    an arrival a campaign's attackers have (berserk.ship_ready: a ship of ours on the port's seas sails there, or a
    port builds or buys one; the sailing by the way round the land, belief.sea_reach; operation.arrival_eta), the sea's
    own toll (ferry.SEA_DISCOUNT a turn), the share of ferries that land (COLONY_LANDS), the rivals on the continent
    (LAND_RACE, as `theatres`), and the ship's shields shared by the `places` it carries where none of ours sails
    there. `ship`: the transport we have or can build; none, and no site overseas counts (no impossible options). A
    trireme counts a continent only where the coast takes it there (belief.coastal_path)."""
    if ship is None or ship.hold <= 0 or not belief.world.cities:
        return 0.0
    home = belief.my_continents
    overseas = {c for c in belief.continents.values() if c not in home}
    if not overseas:
        return 0.0
    ports = [c.position for c in belief.world.cities if belief.is_coastal(c.position)]
    if not ports:
        return 0.0
    per_city = annuity(1.0, w.discount, start_in=1, horizon=CITY_HORIZON, left=w.turns_left) * CITY_RAMP * w.expansion
    owners: dict[int, set[int]] = {}
    for k in belief.world.known_cities:
        if k.owner != belief.my_civ and (n := belief.continent(k.position)) is not None:
            owners.setdefault(n, set()).add(k.owner)
    coastal = Ability.STAYS_NEAR_LAND in ship.abilities
    moves = max(1, ship.moves)
    reach = {p: belief.sea_reach(frozenset({p})) for p in ports}
    wait = {p: berserk.ship_ready(belief, p, gold, shipyard, hold=1) for p in ports}
    sails_there = {p: any((st := belief.stats(u)) is not None and st.hold > 0 and belief.seas_at(u.position)
                          & belief.seas_at(p) for u in belief.world.units) for p in ports}
    trireme_ok: dict[int, bool] = {}
    taken: list[Position] = []
    total = 0.0
    for p, v in belief.candidate_sites(w, overseas, 16.0):
        if len(taken) >= OVERSEAS_COUNTED:
            break
        if any(belief.distance(p, q) < SITE_SPACING for q in taken):
            continue
        continent = belief.continent(p)
        if continent is None:
            continue
        shore = [n for n in belief.world.map.adjacent(p) if (t := belief.tile(n)) is not None and not t.terrain.is_land]
        best: tuple[int, Position, Position] | None = None
        for port in ports:
            steps = min((reach[port][o] for o in shore if o in reach[port]), default=None)
            if steps is None or wait[port] >= berserk.SHIP_UNREADY:
                continue
            eta = operation.arrival_eta(0.0, 1, wait[port] + -(-steps // moves) + 1)
            if best is None or eta < best[0]:
                best = (eta, port, min((o for o in shore if o in reach[port]), key=lambda o: (reach[port][o], o)))
        if best is None:
            continue
        eta, port, dropoff = best
        if coastal:
            if continent not in trireme_ok:
                trireme_ok[continent] = belief.coastal_path(port, dropoff.__eq__, moves, ferry.COAST_SEARCH) is not None
            if not trireme_ok[continent]:
                continue
        taken.append(p)
        gross = v * per_city
        if gross <= 0:
            continue
        sail = eta - wait[port] - 1
        kept = w.discount ** max(0, eta - HOME_WALK) * ferry.SEA_DISCOUNT ** sail * COLONY_LANDS \
            / (1.0 + LAND_RACE * len(owners.get(continent, ())))
        ship_share = 0.0 if sails_there[port] else ship.cost * w.shields / max(1, min(places, ship.hold))
        total += max(0.0, min(1.0, kept - ship_share / gross))
    return total


# H82, an island-boxed realm reaches overseas (boxed, coast_search): b869 s1 (King, last of 6) had 15 cities by t100
# and not one more in 295 turns - good sites 19 at t1, 3 at t44, then none; Needs settlers 0 from t100, no ferry, ships
# only "to explore the sea", never a Caravel - H45's overseas sites read 0 with no land across the sea seen
BOXED_TURNS = 10                     # turns with no good site left at home before the realm counts as boxed
BOXED_CITIES = 16                    # ... while it has fewer cities than this (or than the largest rival's known):
                                     # b869 s1 stood at 15; a realm of more is not short of land for its rank
SEA_SEARCH = 8                       # the tiles off our coastal cities whose unknown a boxed realm's ships search
SEARCH_SITES = 4                     # the sites the coast's search counts at most (a colony's settlers, bot.COLONISTS)


def boxed(cities: int, home_sites: int, rival_cities: int, since: int | None, turn: int) -> bool:
    """H82: whether the realm is boxed in on its land - no good site left on any continent it holds (`home_sites` 0)
    since turn `since` for BOXED_TURNS, while its `cities` are fewer than the largest rival's known (`rival_cities`)
    or BOXED_CITIES, whichever is more (the rivals' cities are what the map shows: an undercount)."""
    return home_sites == 0 and since is not None and turn - since >= BOXED_TURNS \
        and cities < max(rival_cities, BOXED_CITIES)


def coast_search(belief: Belief, w: Weights, moves: int = 3) -> tuple[float, float]:
    """H82 (a): what searching the sea off our coast is worth to a boxed realm - the unexplored tiles within SEA_SEARCH
    of our coastal cities, each the land the terrain model expects there (the map's land share, pulled by the explored
    tiles about), as sites (operations.TILES_PER_SITE land tiles a city), SEARCH_SITES at most; each site worth a city
    founded at home (`overseas_sites`' per_city at GOOD_SITE) kept as far as the sail out and the ferry's landing
    (COLONY_LANDS) keep it. Returns (the sites expected, the worth): the price the ships' search is offered and built
    for (bot.finding) and the hull's research weighs."""
    ports = [c.position for c in belief.world.cities if belief.is_coastal(c.position)]
    if not ports:
        return 0.0, 0.0
    seen: set[Position] = set()
    land = 0.0
    for port in ports:
        for q in belief.within(port, SEA_SEARCH):
            if q in seen or belief.tile(q) is not None or not 0 <= q.x < belief.width:
                continue
            seen.add(q)
            land += belief.terrain_model.p_land(q)
    sites = min(float(SEARCH_SITES), land / TILES_PER_SITE)
    if sites <= 0.0:
        return 0.0, 0.0
    per_city = annuity(1.0, w.discount, start_in=1, horizon=CITY_HORIZON, left=w.turns_left) * CITY_RAMP * w.expansion
    sail = -(-SEA_SEARCH // max(1, moves))
    return sites, sites * GOOD_SITE * per_city * w.discount ** (sail + HOME_WALK) * COLONY_LANDS


# H235, the sea asked for in time: 15 of 99 seats began on a small island, had it full at t63 in the middle seat and founded
# over the sea 52 turns later (pass 403), Map Making asked for once under SEA_SITES sites were left and no land hidden
REALM_DOUBLES = 22                   # turns a realm with land left takes to double its cities: 20 to 25 in the middle of 160 seats,
                                     # t25 to t75
SEA_LEAD = 24                        # turns from Map Making to a city over the sea: the ship, land seen, the ferry - 16 to 24 in
                                     # the middle of 26 seats


@dataclass(frozen=True)
class SeaAhead:
    """When the home land is full, when a city could stand over the sea, and what one advance more before Map Making
    costs (H235)."""
    full: float                          # turns until no site is left at home
    lead: float                          # turns from now to the first city over the sea, Map Making researched next
    sites: float                         # sites the sea may hold
    worth: float                         # shields lost by taking another advance first: nothing while `full` is beyond it


def sea_ahead(belief: Belief, w: Weights, home_sites: int, abroad: Sequence[Position], steps: int, advance_turns: float,
              site: float, clock: "tuple[float, float] | None") -> SeaAhead:
    """H235: whether the sea is wanted now for the turn the land is full. `home_sites`: the sites open at home, to
    which the dark beyond our land adds its own (Belief.dark_land, TILES_PER_SITE); a realm that doubles its cities in
    REALM_DOUBLES turns has them founded in `full`. The sea holds the sites known there (`abroad`, the best first) or, if
    more, those the dark beyond the coast may hold - the fewer, the more of the dark is our own land's: there the coast
    turns, and the sea ends in it again. `steps`: the advances to Map Making, `advance_turns` each. Every site over the sea is worth what one of
    `site` a turn is at home (`clock`, the premium of the realm grown to the land's end), at the share of colonies that
    land, from the turn it can be founded - and no sooner than the land is full: a site at home is as good."""
    ours, over = belief.dark_land
    cities = max(1, len(belief.world.cities))
    left = home_sites + ours / TILES_PER_SITE
    full = REALM_DOUBLES * math.log2(1.0 + left / cities)
    lead = steps * advance_turns + SEA_LEAD
    dark = over / TILES_PER_SITE * (over / (over + ours) if over > 0.0 else 0.0)
    known: list[Position] = []
    for p in abroad:
        if len(known) < OVERSEAS_COUNTED and all(belief.distance(p, q) >= SITE_SPACING for q in known):
            known.append(p)
    sites = min(float(OVERSEAS_COUNTED), max(float(len(known)), dark))
    each = city_value(site, w, clock) * expansion_premium(round(cities + left)) * COLONY_LANDS
    discount = clock[0] if clock is not None else w.discount
    return SeaAhead(full, lead, sites,
                    sites * each * (discount ** max(full, lead) - discount ** max(full, lead + advance_turns)))
