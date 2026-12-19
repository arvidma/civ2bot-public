"""What a war costs: the loss a war against a people is expected to bring, with the peoples it brings in.

A campaign against a people we are not at war with is a war of our own choosing, and the war is more than the city
it is fought for. Every city of ours within their reach stands at risk while it lasts, their allies come in with
them - the game's AI honours its alliances: the turn b268 broke its peace with the Vikings for Trondheim, "The
Americans activate their alliance with the Vikings", and three more peoples came into the war - and the others may
take their chance. What that costs is what the defence model says it does to the realm, for each people that may be
in the war:

    cost = sum over the peoples of  joins x loss x might x (1 - coming)

  `loss`   the realm's value at risk with the people at war with us, less what is at risk already (the defence
           model with its treaty struck through: its cities near ours, its units seen, the means it may have of
           coming unseen), and a share of the realm for what we cannot see of it (FOG_SHARE, bot.war_losses);
  `might`  how long and how hard the war is, from its strength against ours as a player sees it: its cities we know
           against ours, its advances against ours where an embassy shows them, our rank in Military Service - a war
           against an equal costs its loss once; against a people twice as strong, longer and harder;
  `joins`  the chance the people is in the war: the one we attack, its allies (ALLY_JOINS, and their allies after
           them, ALLY_JOINS again), every other people by its hostility towards us (JOIN_CHANCE);
  `coming` the chance its war comes whatever we do - its hostility towards us (Belief.hostility: a cease-fire near its
           end, a people that breaks every one): what we begin is only the rest of it - the Zulus broke the
           cease-fires the senate signed with them up to five times in one run of the bench's war-at-peace.

  `rounds` how long the war lasts once begun, in blows of its stake (`loss` is the risk of one): a war we provoke is
           not over with its first blow - the AI asks for a cease-fire only after it, longer the more hostile the
           people (its attitude, its temperament) and the more wars we have had with it - and a war with a people we
           have betrayed has no peace to end it (PEACENOBETRAY: "Do you take us for fools?"), only cease-fires it
           breaks: b359's Spanish war began with a cancel accepted at t265 and ran through 15 cease-fires, 10 broken,
           21 cities; wars begun with a broken cease-fire took 103 cities in 43 wars of 16 losing seats (rounds);
  `unseen` an alliance we cannot see (neither party's foreign relations shown by an embassy) is not none: b364 t330
           accepted the Greeks' cancel with "0 alliances known", and five peoples declared within four turns
           (UNSEEN_ALLY).

The same cost answers what a refusal risks (a tribute, an advance demanded: the one people and its allies) and what
turning a cease-fire into peace is worth (the war its expiry brings). Pure.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from . import defence

ALLY_JOINS = 0.9                     # the chance an ally of a people at war with us comes in (ACTIVATEALLY: the AI
                                     # honours its alliances - the Americans for the Vikings, b268 t236)
JOIN_CHANCE = 0.3                    # the chance another people joins a war of our choosing, at full hostility: our
                                     # word broken tells every people to fear us (b202: the Chinese and the Egyptians
                                     # declared war within six turns of our attack on the Zulus)
MIGHT_FLOOR = 0.3                    # a war against the weakest still costs this share of its loss ...
MIGHT_CAP = 4.0                      # ... and against the strongest at most this many times it
NUCLEAR_MIGHT = 2.0                  # H212: a power reported using nuclear weapons (the "... use nuclear weapons!" notice
                                     # on our screen: bot.nuclear_used) is a war this many times its might (nuclear_might):
                                     # b144 and d5l1 (b129's world, Prince) read the Carthaginians at 0.85-0.99 - their
                                     # cities and advances against ours - while their two wars with Future Technology and
                                     # nuclear strikes took 4-13 of our cities and lost none; L140 read the two breaks of
                                     # their fresh peace (b144, t212p003b) at 10.6 and 14.2 cities lost a 30 turns against
                                     # REFUSAL_CITIES_LOST's 5.8 for an equal - might 1.8-2.5, ~2.2 the median; the
                                     # rounded, cautious fit, the same for every kind of opponent
WAIVE_HOLD = 0.5                     # H212: the least share of the cities a war opens it must be expected to hold
                                     # (front_hold) for bloodlust to waive its entry (bot.entry_peoples): t212p001a's
                                     # war on the Carthaginians held 0.00 and was waived whole as the cheapest entry
CITY_WEIGHT = 0.5                    # how much their cities against ours count in their might (an exponent: the cities
                                     # we know of a people undercount it, the far ones unseen)
TECH_WEIGHT = 1.0                    # ... and their advances against ours, where an embassy shows them: a people ahead
                                     # in the race fields the better units (b271's Greeks, the runaway)
WAR_ROUNDS = 2.0                     # blows of its stake a war we provoke lasts against a people of no hostility ...
HOSTILE_ROUNDS = 1.0                 # ... times one more at full hostility (attitude, temperament: belief.hostility) ...
PAST_WAR_ROUNDS = 0.5                # ... and this many more for each war we have had with the people before ...
PAST_WARS_COUNTED = 6                # ... up to this many: b374's German war, begun at a refusal at t99, never ended
BETRAYED_ROUNDS = 3.0                # times as long where no peace can end it: a people we betrayed signs cease-fires
                                     # and breaks them (b359: 15 cease-fires, 10 broken, 21 cities lost)
MAX_ROUNDS = 15.0                    # no war is reckoned longer
WAR_COMES = 0.02                     # the chance a turn that a people at full hostility, not at war with us, begins a
                                     # war of its own (comes): its forces then fall on ours in the field
ALLY_FOLLOWS = 3 / 997               # the chance a turn that an ally at war with us leaves the war after its partner
                                     # signs a pause with us (decision 37, pass 637, re-measured pass 639: b1113
                                     # t300-400 and 34 reprises h621-h638, 44 signings with C allied to powers at war
                                     # with us, 72 allies exposed over 997 turns, 3 left within CEASE_FIRE_TURNS; the
                                     # leave rate without a signing is 0.004 - a partner's pause barely brings its
                                     # allies out)
JOIN_BESIDE = 58 / 3971              # the chance a turn that a power not at war with us declares while a partner of it
                                     # (a pact shown: the alliance notices, "alliance noted/resolved") is at war with us
JOIN_APART = 38 / 5765               # ... and while it has pacts but no partner at war with us (pass 638, re-measured
                                     # pass 639 from b1113 t300-400 and 34 reprises h621-h638, each counted to its last
                                     # turn: 58 declarations in 3971 power-turns with one partner or more at war - 35 /
                                     # 2052 with one, 23 / 1919 with two or more, within the noise - against 38 in 5765
                                     # with none). The one join rate of the model: `comes` (the field menace, decision
                                     # 32's allies_held_off) and decision 38's keep_outs read it; re-measured as the
                                     # runs grow
PAUSE_ROUNDS = 1.0                   # blows of a war being lost that a pause bought averts: a cease-fire, soon broken
TOLL_TURNS = 5                       # turns over which the cities a people took from us give the war's toll a turn
UNSEEN_ALLY = 0.3                    # the chance an alliance between the target and another people exists where neither's
                                     # foreign relations are shown to us (b364, b366: the alliances read after the cancel)
DEMAND_SHARE = 0.06                  # the least share of the realm's value a war a refused demand brings puts at stake:
                                     # its emissary reached us, and so can its army (b377 t79 reprised: Ravenna taken in
                                     # the turn 50 gold were refused)
REFUSAL_LOSS_SHARE = 0.15            # ... and in H35's arm the least a refused demand's war costs, after its might:
                                     # 18 refusal wars of King seats took 5.8 cities each within 30 turns (b563,
                                     # b578, b518, b524, b533), ~0.15 of the realm's value at stake
REFUSAL_CITIES_LOST = 5.8           # in H40's arm a refused demand's war takes this many cities against an equal
                                     # (the 18 refusal wars above, within REFUSAL_WAR_TURNS) - or REFUSAL_LOSS_SHARE of
                                     # a large realm - by the asker's might ...
REFUSAL_SHARE_CAP = 0.5              # ... at most this share of the realm (b599 s1: 5 cities of 6 lost from t47 to t99)
REFUSAL_MIGHT_FLOOR = 0.1            # ... and the least might it is weighed by: MIGHT_FLOOR's 0.3 of 5.8 cities is
                                     # 1.7 cities asked of a 60-city realm by a people of five
REFUSAL_WAR_TURNS = 30               # turns those cities fell over: a war under way, none taken yet, takes as many
PAUSE_TURNS = 8.0                    # turns of a war's toll a pause bought spares in H40's arm: half a cease-fire's 16,
                                     # it being often broken (h36a: a city a turn while advances were refused)
OVERSEAS_REACH = 0.5                 # in H40's arm the share of that war an asker brings with no city or unit seen on
                                     # our land: it comes by sea, a few units a landing ...
SEA_REACH_TILES = 12                 # ... and from further than this many tiles less, by the distance
FOG_SHARE = 0.02                    # the share of the realm's value a war puts at stake whatever we see of the people:
                                     # what lands from the sea, what comes from cities we have not found
FRONT_EVEN = 1.0                     # the might of every front of a war together (might: 1 an equal) up to which what
                                     # the war takes is held ...
FRONT_LOST = 2.0                     # ... and from which nothing it takes is held: the fronts together twice our might
                                     # (b999 s1, 9 cities, refused the Mongols' cease-fire for a prize of 13092 and lost
                                     # every city; b1001 refused the English, 3.4x our might, while at war with the
                                     # Vikings, and lost 40 cities in 21 turns)
FRONT_LIFT_FULL = 16.0               # the units a power across the sea can bring to our land - the places of its transports
                                     # and its warships seen lately, and its land units seen on our land - at which it is a
                                     # front of its whole might (front_reach; a doubted constant: two Transports' loads,
                                     # simple now, refit from the "front reach" lines)
FRONT_PAUSE_TURNS = 10               # turns a pause signed with a power keeps it a front: its record of breaking them
                                     # (b1001: the Viking peace of t477 broken the next turn)


UNSEEN_LEAD = 1.5                    # H108: a people's cities against ours where we rank last of the peoples met in
                                     # Population / Land Area (the rank prior) - a guess, fitted from the lines later ...
UNSEEN_TRAIL = 0.6                   # ... and where we rank first (b1130 t90: the Germans 0 cities seen against our 3,
                                     # might 0.58, while we ranked 3rd of 3 and they held 2 of the top 5 cities)


UNSEEN_CAP = 3.0                     # H108: an embassy figure's estimate at most this many times our cities (b1159 s1
                                     # t471: the Sioux' 17.25M against our 0.92M read 300 cities against our 16)


def footprint(size: int) -> float:
    """A city's share of the Demographics' Population figure: max(1, size x (size + 1) / 2) (game-internals,
    "Population") - it grows with the square of the size, so a people of few large cities shows many people."""
    return float(max(1, size * (size + 1) // 2))


def unseen_cities(seen: int, ours: int, rank: float | None, met: int, explored: float,
                  population: float | None = None, our_population: float | None = None,
                  top_city: bool = False, size_ratio: float = 1.0) -> tuple[float, str]:
    """H108: how many cities a people likely has, from what the World menu shows beside the cities of theirs seen
    (`seen`, never fewer): with an embassy figure - the people the Demographics name as the best other in Population
    (`population` against `our_population`) - ours in that proportion, times `size_ratio` (our cities' mean
    `footprint` over that of their cities seen: Population counts a city by the square of its size), at most
    UNSEEN_CAP times ours ("embassy"); else the rank prior ("rank"): our
    rank in Population / Land Area among the `met` peoples (p = (rank - 1) / met) puts a rival between UNSEEN_TRAIL
    (we rank first) and UNSEEN_LEAD (last) times ours, weighed against the cities seen by the share of the map
    `explored` (a map known whole shows every city); a people with a city in the top five holds at least ours
    where the map is unknown, weighed against the cities seen by the same share ("+top5"). With no ranks read
    ("seen"), the cities seen."""
    if population is not None and our_population is not None and our_population > 0:
        est = min(ours * population / our_population * max(0.0, size_ratio), UNSEEN_CAP * max(1, ours))
        source = "embassy"
    elif rank is not None and met > 0:
        p = max(0.0, min(1.0, (rank - 1.0) / met))
        prior = ours * (p * UNSEEN_LEAD + (1.0 - p) * UNSEEN_TRAIL)
        share = max(0.0, min(1.0, explored))
        est, source = prior * (1.0 - share) + seen * share, "rank"
        # ... the top-five floor weighed the same way: what the cities seen leave unknown (h577a/h578a, b1113 t419,
        # Apollo: "14 cities seen, ~68.0 estimated (rank+top5; ours 68, 100% of the map explored)" - three peoples
        # read at our size, the fronts summed past FRONT_LOST and every cease-fire, the target's too, was signed)
        floor = ours * (1.0 - share) + seen * share
        if top_city and est < floor:
            est, source = floor, "rank+top5"
    else:
        return float(seen), "seen"
    return max(float(seen), est), source


def might(their_cities: float, our_cities: int, their_advances: int | None, our_advances: int,
          weakness: float = 0.0, floor: float = MIGHT_FLOOR) -> float:
    """How long and how hard a war against a people is, 1 against an equal: its known cities against ours
    (CITY_WEIGHT), its advances against ours where we know them (TECH_WEIGHT), and our rank below the best in
    Military Service (defence.WEAK_PER_RANK a rank: the AI takes weakness for an invitation) - between MIGHT_FLOOR
    and MIGHT_CAP (`floor`: REFUSAL_MIGHT_FLOOR for a refused demand's war)."""
    size = (max(1, their_cities) / max(1, our_cities)) ** CITY_WEIGHT
    race = (max(1, their_advances) / max(1, our_advances)) ** TECH_WEIGHT \
        if their_advances is not None and our_advances > 0 else 1.0
    return float(min(MIGHT_CAP, max(floor, size * race * (1.0 + defence.WEAK_PER_RANK * weakness))))


def nuclear_might(might: float) -> float:
    """H212: the might of a war against a power heard using nuclear weapons - its own (`might`) NUCLEAR_MIGHT times,
    at most MIGHT_CAP: what its cities and advances against ours read leaves out the strikes no defender stops."""
    return float(min(MIGHT_CAP, might * NUCLEAR_MIGHT))


def refusal_share(our_cities: int, might: float) -> float:
    """The share of the realm a refused demand's war takes (H40): REFUSAL_CITIES_LOST of our cities - a small realm
    loses a larger share of itself - or REFUSAL_LOSS_SHARE of a large one, by the asker's might (war.might: its
    cities, its advances, our rank in Military Service), at most REFUSAL_SHARE_CAP."""
    return float(min(REFUSAL_SHARE_CAP, max(REFUSAL_LOSS_SHARE, REFUSAL_CITIES_LOST / max(1, our_cities)) * might))


def refusal_reach(shares_land: bool, distance: int | None) -> float:
    """How much of a refused demand's war (refusal_share) the asker can bring to us (H40): all of it with a city or a
    unit seen on land of ours, OVERSEAS_REACH from across the sea, less beyond SEA_REACH_TILES of its nearest city or
    unit seen to ours (`distance`; None: nothing of it seen - OVERSEAS_REACH). H35's 5.8 cities are not split by
    reach; weighed alike for every asker, every demand was paid (pass 88: 8 of 8 in H40's first 20 minutes)."""
    if shares_land:
        return 1.0
    if distance is None:
        return OVERSEAS_REACH
    return OVERSEAS_REACH * min(1.0, SEA_REACH_TILES / max(1, distance))


def rounds(hostility: float, past_wars: int, betrayed: bool) -> float:
    """How long a war we provoke lasts, in blows of its stake (see the module): WAR_ROUNDS, longer by the people's
    hostility (HOSTILE_ROUNDS) and our past wars with it (PAST_WAR_ROUNDS each), BETRAYED_ROUNDS times that where we
    have betrayed it (or the war is begun with a betrayal) and no peace can end it - at most MAX_ROUNDS."""
    base = WAR_ROUNDS * (1.0 + HOSTILE_ROUNDS * max(0.0, min(1.0, hostility))) \
        + PAST_WAR_ROUNDS * max(0, min(PAST_WARS_COUNTED, past_wars))
    return float(min(MAX_ROUNDS, base * (BETRAYED_ROUNDS if betrayed else 1.0)))


def joining(target: int, allies: "Iterable[tuple[int, int]]", hostility: Mapping[int, float],
            at_war: "frozenset[int] | set[int]", unseen: "Iterable[int]" = ()) -> dict[int, float]:
    """Each people's chance of being in a war we begin against `target`: the target certainly, its allies at
    ALLY_JOINS (their allies at ALLY_JOINS again, and so on - the game's alliances are activated one by one), every
    other people by its hostility (JOIN_CHANCE). The peoples already at war with us are left out: they cost nothing
    more. `allies`: the alliances between other peoples we know of, as pairs; `unseen`: the peoples whose alliance
    with the target we could not see (UNSEEN_ALLY of an ally's chance, where it is more than their hostility's)."""
    pairs: dict[int, set[int]] = {}
    for a, b in allies:
        pairs.setdefault(a, set()).add(b)
        pairs.setdefault(b, set()).add(a)
    out = {target: 1.0}
    frontier = [target]
    while frontier:
        later: list[int] = []
        for civ in frontier:
            for ally in sorted(pairs.get(civ, ())):
                p = out[civ] * ALLY_JOINS
                if ally not in at_war and p > out.get(ally, 0.0):
                    out[ally] = p
                    later.append(ally)
        frontier = later
    for civ, hostile in hostility.items():
        if civ not in out and civ not in at_war:
            out[civ] = max(0.0, min(1.0, JOIN_CHANCE * hostile))
    for civ in unseen:
        if civ != target and civ not in at_war:
            out[civ] = max(out.get(civ, 0.0), UNSEEN_ALLY * ALLY_JOINS)
    return out


def comes(allies: "Iterable[tuple[int, int]]", hostility: Mapping[int, float],
          at_war: "frozenset[int] | set[int]") -> dict[int, float]:
    """Each power's chance a turn that its war comes to us, whatever we do: 1 for those at war with us; a power with
    a pact shown beside a partner at war with us at JOIN_BESIDE (one partner or more: the same, measured), one with
    pacts but no partner at war at JOIN_APART; every other by its hostility (WAR_COMES at full hostility), and a
    hostile power with pacts by the larger of the two. What a force waiting in the field for its strike risks a turn
    (operation.menace) - the war that comes to it is not one we begin."""
    pairs: dict[int, set[int]] = {}
    for a, b in allies:
        pairs.setdefault(a, set()).add(b)
        pairs.setdefault(b, set()).add(a)
    out = {civ: 1.0 for civ in at_war}
    for civ in sorted(pairs):
        if civ not in at_war:
            out[civ] = JOIN_BESIDE if pairs[civ] & set(at_war) else JOIN_APART
    for civ, hostile in hostility.items():
        if civ not in at_war:
            out[civ] = max(out.get(civ, 0.0), WAR_COMES * max(0.0, min(1.0, hostile)))
    return out


def allies_held_off(allies: "Iterable[tuple[int, int]]", at_war: "frozenset[int] | set[int]", paused: int,
                    turns: int) -> dict[int, float]:
    """What a pause with `paused` (at war with us) does to its allies' wars: each power not at war with us whose chance
    of declaring within `turns` (comes: by the alliances, a turn at a time) falls once `paused` is out of the war - the
    chance with it at war less the chance without: JOIN_BESIDE to JOIN_APART for a power whose only partner at war is
    `paused`, nothing for one with another partner at war (decision 38's pause sets price those). The late wave of
    b1113 t300-400 (pass 630) was the allies of powers at war with us coming in."""
    with_it = comes(allies, {}, at_war)
    without = comes(allies, {}, set(at_war) - {paused})
    out: dict[int, float] = {}
    for civ, rate in with_it.items():
        if civ in at_war or civ == paused:
            continue
        before = 1.0 - (1.0 - min(1.0, rate)) ** turns
        after = 1.0 - (1.0 - min(1.0, without.get(civ, 0.0))) ** turns
        if before - after > 0.0:
            out[civ] = before - after
    return out


def follows(allies: "Iterable[tuple[int, int]]", at_war: "frozenset[int] | set[int]", paused: int,
            turns: int) -> dict[int, float]:
    """What a pause with `paused` (at war with us) does to its allies already at war with us: each one's chance of
    leaving the war within `turns` once its partner has signed, at ALLY_FOLLOWS a turn (measured: allies leave far
    more slowly than they come in - JOIN_BESIDE a turn - so a pause with the hub brings few of them out). Decision 32's allies_held_off left these out; h631b's whole-world war (t368-370) was a web of allies
    each at war beside two or more partners, so no pause kept one out."""
    pairs: dict[int, set[int]] = {}
    for a, b in allies:
        pairs.setdefault(a, set()).add(b)
        pairs.setdefault(b, set()).add(a)
    if paused not in at_war:
        return {}
    rate = min(1.0, ALLY_FOLLOWS)
    chance = 1.0 - (1.0 - rate) ** max(0, turns)
    return {ally: chance for ally in sorted(pairs.get(paused, ())) if ally in at_war and ally != paused}


def blocs(allies: "Iterable[tuple[int, int]]", civs: "Iterable[int]") -> list[frozenset[int]]:
    """The powers split by the pacts we know of (the alliance notices and intelligence reports a player has been
    shown): each bloc the powers joined by a chain of alliances, a power with none a bloc of its own; largest first."""
    members = set(civs)
    pairs: dict[int, set[int]] = {c: set() for c in members}
    for a, b in allies:
        if a in members and b in members:
            pairs[a].add(b)
            pairs[b].add(a)
    out: list[frozenset[int]] = []
    seen: set[int] = set()
    for start in sorted(members):
        if start in seen:
            continue
        bloc, todo = {start}, [start]
        while todo:
            for n in pairs[todo.pop()]:
                if n not in bloc:
                    bloc.add(n)
                    todo.append(n)
        seen |= bloc
        out.append(frozenset(bloc))
    return sorted(out, key=lambda s: (-len(s), min(s)))


@dataclass(frozen=True)
class KeepOut:
    """A power not yet at war with us whose partners at war with us are all in `partners` (decision 38): pauses with
    every one of them together take its join chance within the span from JOIN_BESIDE's to JOIN_APART's (`drop`).
    One partner at war joins as often as two or more (pass 638), so only the whole set keeps it out."""
    ally: int
    partners: frozenset[int]
    drop: float


def keep_outs(allies: "Iterable[tuple[int, int]]", at_war: "frozenset[int] | set[int]",
              turns: int) -> list[KeepOut]:
    """Each power with a pact shown, not at war with us, beside one partner or more at war with us: the set of
    pauses that leaves it no partner at war, and the drop in its chance of declaring within `turns` that the whole
    set buys (JOIN_BESIDE to JOIN_APART, measured). Ordered by power."""
    pairs: dict[int, set[int]] = {}
    for a, b in allies:
        pairs.setdefault(a, set()).add(b)
        pairs.setdefault(b, set()).add(a)
    span = max(0, turns)
    drop = (1.0 - (1.0 - JOIN_BESIDE) ** span) - (1.0 - (1.0 - JOIN_APART) ** span)
    out: list[KeepOut] = []
    for civ in sorted(pairs):
        if civ in at_war:
            continue
        partners = frozenset(pairs[civ] & set(at_war))
        if partners:
            out.append(KeepOut(civ, partners, max(0.0, drop)))
    return out


@dataclass(frozen=True)
class PauseSet:
    """Pauses sought together (decision 38): `civs` the powers paused, `kept` the powers they keep out together (each
    with its drop x its new-front charge), `worth` what the set takes off the coalition - its members' own ranked
    worths plus the powers kept out only together."""
    civs: frozenset[int]
    kept: Mapping[int, float]
    worth: float

    @property
    def per_pause(self) -> float:
        return self.worth / max(1, len(self.civs))


def rank_pause_sets(keeps: "Iterable[KeepOut]", charges: Mapping[int, float], worths: Mapping[int, float]
                    ) -> list[PauseSet]:
    """The sets of pauses that each empty some power's list of partners at war, two pauses or more (a single one is
    decision 32's allies_held_off), with no member outside `worths` (the powers we may pause: not the ones we are
    beating). A set keeps out every power whose partners it covers. Ranked by worth a pause sought (the cheapest set
    for what it keeps out first), then by fewer pauses, then by power."""
    keeps = list(keeps)
    sets = {k.partners for k in keeps if len(k.partners) > 1 and k.partners <= set(worths)}
    out: list[PauseSet] = []
    for civs in sets:
        kept = {k.ally: k.drop * charges.get(k.ally, 0.0) for k in keeps
                if len(k.partners) > 1 and k.partners <= civs}
        if sum(kept.values()) <= 0.0:
            continue
        out.append(PauseSet(civs, kept, sum(worths[c] for c in civs) + sum(kept.values())))
    return sorted(out, key=lambda s: (-s.per_pause, len(s.civs), sorted(s.civs)))


@dataclass(frozen=True)
class CoalitionPause:
    """What a pause with one power at war with us takes off the whole coalition (decision 37): `own` its own front
    (what the pause spares of its war, the toll it takes off the campaigns on the others, the charge of it joining as
    a new front), `kept_out` its allies not at war it keeps out (allies_held_off x each one's new-front charge) and
    `freed` its allies at war that follow it out (follows x what their going takes off the campaigns and spares the
    realm, less the campaigns on them it forfeits). `followers`: each following ally with its chance; `together` its
    even share of the powers only a set of pauses keeps out (rank_pause_sets)."""
    civ: int
    own: float
    kept_out: float
    freed: float
    followers: Mapping[int, float]
    together: float = 0.0           # its share of the powers kept out only with its partners' pauses (decision 38)

    @property
    def worth(self) -> float:
        return self.own + self.kept_out + self.freed + self.together


def rank_pauses(pauses: "Iterable[CoalitionPause]") -> list[CoalitionPause]:
    """The pauses in the order they are sought: the most taken off the whole coalition first (ties by power)."""
    return sorted(pauses, key=lambda p: (-p.worth, p.civ))


def cost(joins: Mapping[int, float], loss: Mapping[int, float], mights: Mapping[int, float],
         coming: "Mapping[int, float] | None" = None, lasting: "Mapping[int, float] | None" = None) -> float:
    """The war's expected cost: each people's chance of being in it, times what its war does to the realm, times
    its might and its length (`lasting`, rounds: 1 where not given) - for the share of its war that would not come
    anyway (`coming`)."""
    return sum(p * loss.get(civ, 0.0) * mights.get(civ, 1.0) * (lasting or {}).get(civ, 1.0)
               * (1.0 - min(1.0, (coming or {}).get(civ, 0.0)))
               for civ, p in joins.items())


#: the chance an agent's mission against a people not at war with us brings its war: the game confirms such a
#: mission as an incident (INCIDENT), and of the six incidents in the matches' logs five were followed by the
#: people's declaration (INCIDENTWAR) the same turn - b419, b439, b547, b571, h9q, for a Temple, a Barracks, a
#: MarketPlace, a Stock Exchange; only b508's stolen advance drew a condemnation alone
INCIDENT_WAR = 5 / 6


def mission_worth(worth: float, at_war: bool, provoked: float) -> float:
    """What an agent's hostile mission (sabotage, theft) is worth against a people: its own worth, less - where we
    are not at war with them - the war the incident brings (`provoked`, what that war costs: bot.provoked_cost) at
    INCIDENT_WAR. The sabotages at a rival's ship yards were worth a share of the game (bot.SABOTAGE_SHARE) and
    counted no war: b419's, b547's and h9q's agents went in at peace, a Barracks, a MarketPlace, a Temple destroyed,
    and the realms lost 9, 3 and 8 cities in the next fifteen turns."""
    return worth if at_war else worth - INCIDENT_WAR * max(0.0, provoked)


def front_reach(shares_land: bool, cities_known: bool, lift: float, landed: int, navy: int) -> float:
    """The share of a power's might (war.might) that is a front against us beside another war (the user, 2026-11-27:
    the might that can reach us): whole for a power on land of ours (a city of its on a continent we hold), or whose
    land we do not know (no city of its known - it may stand anywhere); for one across the sea, the units it can
    bring - the places of its transports (`lift`) and its warships (`navy`) seen lately, and its land units seen on
    our land (`landed`, fighting there) - against FRONT_LIFT_FULL, at most whole. Under bloodlust every AI is at war:
    h578a-d (b1113-t400) summed six peoples, four of them overseas, at their whole might (4.6-7.7 against FRONT_LOST
    2.0) and every cease-fire, the target's too, was signed at "fighting on wins 0"."""
    if shares_land or not cities_known:
        return 1.0
    return float(min(1.0, max(0.0, lift + landed + navy) / FRONT_LIFT_FULL))


def front_hold(front: float) -> float:
    """The chance what a war takes is held, by the might of every front it is fought on together (`front`: the
    target's might and that of every power at war with us or freshly paused, each war.might): whole up to FRONT_EVEN,
    nothing from FRONT_LOST, linear between - a realm that fights the stronger, or two at once, takes cities it cannot
    keep."""
    return float(max(0.0, min(1.0, (FRONT_LOST - front) / (FRONT_LOST - FRONT_EVEN))))
