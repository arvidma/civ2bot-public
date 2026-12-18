"""What we expect inside a foreign city: the garrison an assault meets (strike.py fights it out).

A player sees little of it. The map shows the unit on top of the city's stack - the game puts its best defender
there - and the walls, where something of ours is near enough to look. An agent sent inside brings back the list of
buildings: the coastal fortress, the SAM battery, the SDI, the barracks that make every defender a veteran. The
fighting tells the rest: a city that lost three defenders to our attacks one turn and still stood held at least four.

So the estimate rests on, in falling certainty:
- what the assaults have shown (`Fought`): the most defenders killed in a turn the city outlived, plus one;
- the unit seen on the city's tile (the top of its stack), or the owner's best defender seen anywhere lately
  (`Belief.arsenal`), or our own best defender - peoples stand near each other in the race of arms - unless the era
  its cities are drawn in says the owner is far behind ours (H158, `era_presumed`);
- the city's size and whether it is the capital (its ruler's garrison_* figures, opponents.FIGURES): the AI garrisons
  by both;
- the buildings an agent saw, and the walls the map draws (intelligence.py).
A city is reinforced while we wait (`REINFORCE`): what is right this turn is short of the mark ten turns on.
Pure.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache

from civ2bot.rulebook import Advance, AdvanceKey
from civ2bot.rulebook import ImprovementKey as I
from civ2bot.rulebook import UnitKey
from civ2bot.world import CityEra, KnownCity
from . import intelligence
from .belief import BARBARIANS, Belief
from .knowledge import Role, UnitStats
from .opponents import Opponent
from .strike import Defender, Garrison

# (the prior by size and capital is the ruler's kind's: opponents.FIGURES garrison_base, _per_size, _capital)
PRIOR_DOUBT = 0.5                    # the chance of one more than the estimate, where nothing has been fought
FOUGHT_DOUBT = 0.25                  # ... and where the fighting has told us something
FOUGHT_MEMORY = 12                   # turns the fighting's lesson about a city's numbers holds
REINFORCE = 0.15                     # defenders a city under threat adds a turn (a defender every six or seven turns)
THREAT_REACH = 2                     # H172: tiles from a city within which an attacker of ours is a threat its owner sees
VETERAN_UNKNOWN = 0.3                # the chance a defender is a veteran where nobody has been inside
VETERAN_PROMOTED = 0.5               # ... and one that has beaten off an attack of ours: half are promoted
# H158: the era a people's cities are drawn in (KnownCity.drawn_era) and the defender to presume of it where it is far
# behind ours - the best its era's advances commonly field: the race of arms has not reached it
ERA_RANK = {CityEra.ANCIENT: 0, CityEra.INDUSTRIAL: 1, CityEra.MODERN: 2}
ERA_DEFENDER = {CityEra.ANCIENT: UnitKey.PIKEMEN, CityEra.INDUSTRIAL: UnitKey.RIFLEMEN, CityEra.MODERN: UnitKey.MECH_INF}
# the strongest attacker an era's advances field (the cautious reading of an unseen raider, pool.raid_attackers):
# the Cannon before Industrialization, Artillery before Automobile and Electronics both, then the Howitzer
ERA_ATTACKER = {CityEra.ANCIENT: UnitKey.CANNON, CityEra.INDUSTRIAL: UnitKey.ARTILLERY,
                CityEra.MODERN: UnitKey.HOWITZER}
ERA_LONG = 40                        # turns after our own era moved on that one era behind counts as far behind


def implied_era(kind: UnitStats) -> CityEra:
    """The era the cities of a people fielding this kind are drawn in at the least (civ2.exe 0x56D410: modern with
    Automobile and Electronics, industrial with Industrialization): its advance and every one under it, as the
    Civilopedia's tree shows any player. A people seen with Howitzers holds Robotics, so Automobile and Electronics
    as well - its cover is a Mech. Inf.'s era whatever the map drew its cities in when last seen. The second
    machine's L91 fixtures (nuclear.sav with units set in by the Cheat menu): Mongols drawn ancient fielding
    Howitzers, the hidden Mech. Inf. read as Pikemen and the stack as "2.0 defenders (Howitzer)"."""
    return _advance_era(kind.requires) if kind.requires is not None else CityEra.ANCIENT


@lru_cache(maxsize=None)
def _advance_era(advance: Advance) -> CityEra:
    held: set[AdvanceKey] = set()
    todo, seen = [advance], {id(advance)}
    while todo:
        a = todo.pop()
        if a.key is not None:
            held.add(a.key)
        for r in a.requires:
            if id(r) not in seen:
                seen.add(id(r))
                todo.append(r)
    if {AdvanceKey.AUTOMOBILE, AdvanceKey.ELECTRONICS} <= held:
        return CityEra.MODERN
    return CityEra.INDUSTRIAL if AdvanceKey.INDUSTRIALIZATION in held else CityEra.ANCIENT


@dataclass(frozen=True)
class Fought:
    """What one turn's assaults on a city showed: defenders killed, attacks beaten off, and whether it stood.
    `absorbed`: the defenders the strike's fights showed beyond those killed and the one still standing
    (`strike.Count`: each count weighed by how likely it made the attacks won and lost) - attacks beaten off where a
    worn defender was expected are fresh defenders the estimate did not hold (b1214 s1 t286: eleven Horsemen beaten
    off at Tabriz, 0 killed, and the estimate stayed at 1.5 Musketeers for 130 turns of campaigns, pass 666; b1224 s1
    Cremona t512-523: 27 lost, 0 won at summed odds 5.3 while the sum of those odds raised it only to ~4)."""
    turn: int
    killed: int
    beaten_off: int
    stood: bool
    absorbed: float = 0.0


def era_presumed(belief: Belief, city: KnownCity, ours: UnitStats | None, own_era: CityEra, own_since: int,
                 ) -> UnitStats | None:
    """H158: the defender to presume in a city whose owner's era is far behind ours - two eras, or one era ERA_LONG
    turns after ours moved on - where it is weaker than our own best (ERA_DEFENDER); None where the era says nothing
    the race of arms does not. The map draws the era of every known city (civ2.exe 0x56D410), so this is what a player
    sees: Pikemen behind the ancient walls of a people still without Industrialization when we field Alpine Troops."""
    gap = ERA_RANK[own_era] - ERA_RANK[city.drawn_era]
    if gap < 1 or (gap == 1 and belief.turn - own_since < ERA_LONG) or ours is None:
        return None
    kind = belief.knowledge.unit(ERA_DEFENDER[city.drawn_era])
    return kind if kind is not None and kind.defense_value < ours.defense_value else None


def best_defender(belief: Belief, city: KnownCity, ours: UnitStats | None,
                  presumed: UnitStats | None = None) -> UnitStats | None:
    """The defender to expect: the one seen on the city's tile, else the owner's best seen (in sight now, or among the
    kinds seen in its hands the last ARSENAL_MEMORY turns: a people does not forget how to build Musketeers when the
    one we saw walks out of view), else our own best - or, where the era its cities are drawn in is far behind ours,
    `presumed` (H158, `era_presumed`). Where the owner was seen fielding attackers only, the stronger of its best and
    that: a people that builds Catapults guards its cities with something, and we have seen none of it (b1079 s1
    t327-356 read "Catapult over nobody in sight")."""
    knowledge = belief.knowledge
    on_tile = [st for s in belief.sightings if s.position == city.position
               and (st := knowledge.unit(s.kind)) is not None and st.defense > 0]
    if on_tile:
        return max(on_tile, key=lambda st: st.defense_value)
    fallback = presumed or ours
    theirs = owners_best(belief, city.owner)
    if theirs is None:
        return fallback
    if (fallback is not None and fallback.defense_value > theirs.defense_value
            and owners_best(belief, city.owner, roles=(Role.DEFENDER,)) is None):
        return fallback
    return theirs


def covering(kind: UnitStats, beaten_off: bool = False) -> Defender:
    """The defender expected under the top unit of a foreign stack in the open (`tactics.covering_defender` names its
    kind): unseen like a city's, so a veteran as likely as one there - VETERAN_UNKNOWN, VETERAN_PROMOTED once the
    stack has beaten off an attack of ours this turn. Taken as never a veteran, b1221 s2 t412-431 threw Cannon at
    0.33 and Artillery at 0.88 into a stack of Mech. Inf. at (22,50): 0 won of 15 at summed odds ~4.5."""
    return Defender(kind, VETERAN_PROMOTED if beaten_off else VETERAN_UNKNOWN)


# H200: the chance the hidden unit under the top of an AI stack in the open is the defender `covering` names (the
# owner's best seen, or its era's) rather than one no stronger than the top. The counterstrikes of b060-b074 and
# t199p001-p002 against a stack with such a cover assumed won 212 of 273 fights at odds summing to 145.5 (below 0.5:
# 93 of 137 at 34.0), where those with no hidden unit stronger than the top were near the mark (2048 fights, 1777 won
# at 1831.6); a share by the cover's era - the modern stacks (a Mech. Inf. under a Howitzer, the second machine's L87)
# the nearest to it: 23 won of 40 at 14.5. Rev 2, from the second machine's L100 (389 real AI stacks in the open
# near another people's cities, King and Deity, and 104 fights of 56 of them rebuilt in a lab): where the top was not
# the owner's best ground defender, the game's defender was a kind stronger than the top in 0.21 of the industrial
# stacks and 0.29 of the modern ones - mostly one step up (Alpine Troops over Riflemen), seldom the owner's best - and
# the mean strength it added was 0.16 (industrial) and 0.31 (modern) of the step from the top to the owner's best, the
# share at which `covering`'s cover prices that mean
COVER_SHARE_AI = 0.15
COVER_SHARE_AI_MODERN = 0.3


def cover_share(belief: Belief, owner: int, kind: UnitStats) -> float:
    """H200: the chance the hidden defender `kind` (`covering`) stands under the top of `owner`'s stack: the game's AI
    by its measured stacks (COVER_SHARE_AI, COVER_SHARE_AI_MODERN where `kind` defends as well as the modern era's
    defender, ERA_DEFENDER); a player - a person or a bot - is taken to cover every stack with its best (the user's
    ruling: the AI is the special case)."""
    if belief.ruler(owner) is Opponent.PLAYER:
        return 1.0
    modern = belief.knowledge.unit(ERA_DEFENDER[CityEra.MODERN])
    return COVER_SHARE_AI_MODERN if modern is not None and kind.defense_value >= modern.defense_value \
        else COVER_SHARE_AI


def owners_best(belief: Belief, owner: int, remembered: bool = True,
                roles: tuple[Role, ...] = (Role.DEFENDER, Role.ATTACKER)) -> UnitStats | None:
    """The best defender among the kinds `owner` was seen fielding: those in sight now, and with `remembered` those
    in its arsenal (Belief.arsenal) too; of `roles` - defenders and attackers alike by default (an attacker stands in
    a city as well)."""
    knowledge = belief.knowledge
    kinds = {s.kind for s in belief.sightings if s.owner == owner}
    if remembered:
        kinds |= set(belief.arsenal.get(owner, {}))
    theirs = [st for k in kinds if (st := knowledge.unit(k)) is not None and st.defense > 0
              and st.role in roles]
    return max(theirs, key=lambda st: (st.defense_value, st.name)) if theirs else None


def estimate(belief: Belief, city: KnownCity, ours: UnitStats | None, capital: bool = False,
             fought: tuple[Fought, ...] = (), turns_ahead: int = 0,
             presumed: UnitStats | None = None, threatened: int = 0) -> Garrison | None:
    """The garrison expected in `city`, `turns_ahead` turns from now. None where no defender can be named at all
    (nothing seen, and no defender of our own to measure by). `presumed`: H158's defender of a people far behind.
    `threatened` (H172): the turns our attackers have stood within THREAT_REACH of the city at war - its owner
    reinforces from then (REINFORCE a turn), not only from the first fight: b019 s5 t232 Brandenburg read the
    peacetime prior 1.5 after a siege of many turns, held 4, and 13 attackers were lost for no defender."""
    kind = best_defender(belief, city, ours, presumed)
    if kind is None:
        return None
    ruler = belief.figures(city.owner)
    prior = ruler.garrison_base + int(city.size_when_seen * ruler.garrison_per_size) \
        + (ruler.garrison_capital if capital else 0)
    recent = [f for f in fought if belief.turn - f.turn <= FOUGHT_MEMORY]
    if any(f.beaten_off for f in recent) and ours is not None and ours.defense_value > kind.defense_value:
        # a lost fight never makes the defender weaker: where attacks were beaten off lately, the race of arms' kind
        # (our own best) stays the floor - b1221 s1 Hamburg (77,59) t478: Mech. Inf. assumed, a Howitzer beaten off
        # at 0.98, then the Riflemen seen there read as the garrison (pass 688)
        kind = ours
    shown = max((f.killed + 1 + f.absorbed for f in recent if f.stood), default=0.0)
    # defenders killed since the last turn it stood: what we killed this turn is gone
    killed_now = sum(f.killed for f in recent if f.turn == belief.turn)
    since = min((belief.turn - f.turn for f in recent), default=0)
    if not recent and fought and fought[-1].stood:
        # an older lesson, the city standing since: a garrison the fighting showed does not melt away when the memory
        # runs out - it is kept where FOUGHT_MEMORY left it (the reinforcements counted to that turn, no further).
        # b1223 s1 Tours: ~6 Musketeers shown behind walls at t235 (six Horsemen lost at odds 0.00-0.02), back to the
        # prior 2.5 at t269, and 37 Horsemen planned on "taken 92 %" lost one after another at odds 0.00
        shown = max(f.killed + 1 + f.absorbed for f in fought if f.stood)
        since = FOUGHT_MEMORY
    # the ruler adds its defenders the faster the cheaper it builds them (opponents.AI_BUILD_SHARE: the AI at Emperor
    # and Deity, the second machine's L14 / L21; REINFORCE was read at the rules' cost)
    reinforce = REINFORCE / max(0.1, ruler.build_share)
    count = max(prior + reinforce * max(0, threatened), shown + reinforce * since) - killed_now \
        + reinforce * turns_ahead
    whole = max(0, int(count))
    more = count - whole
    doubt = FOUGHT_DOUBT if recent else PRIOR_DOUBT
    more = min(1.0, more + doubt * (1.0 - more))
    if not recent and whole == 0:
        whole, more = 1, 0.0
    veteran = max(intelligence.veterans_expected(belief, city),
                  VETERAN_PROMOTED if any(f.beaten_off for f in recent) else VETERAN_UNKNOWN)
    tile = belief.tile(city.position)
    return Garrison(
        defenders=tuple(Defender(kind, veteran) for _ in range(whole)),
        more=more,
        walls=intelligence.defences_expected(belief, city, I.CITY_WALLS),
        coastal=intelligence.defences_expected(belief, city, I.COASTAL_FORTRESS),
        sam=intelligence.defences_expected(belief, city, I.SAM_MISSILE_BATTERY),
        sdi=intelligence.defences_expected(belief, city, I.SDI_DEFENSE),
        terrain=tile.terrain if tile is not None else None,
        river=tile.river if tile is not None else False,
        barbarian=city.owner == BARBARIANS,
        source="fought" if recent or shown > 0.0 else ("seen" if any(s.position == city.position for s in belief.sightings)
                                        else "prior"))


def grown(g: Garrison, turns: int) -> Garrison:
    """The garrison `turns` turns on: reinforced by REINFORCE a turn, of the kind it holds."""
    if turns <= 0 or not g.defenders:
        return g
    more = g.more + REINFORCE * turns
    whole = int(more)
    return replace(g, defenders=g.defenders + (g.defenders[-1],) * whole, more=more - whole)
