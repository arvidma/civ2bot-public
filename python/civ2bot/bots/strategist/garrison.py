"""What we expect inside a foreign city: the garrison an assault meets (strike.py fights it out).

A player sees little of it. The map shows the unit on top of the city's stack - the game puts its best defender
there - and the walls, where something of ours is near enough to look. An agent sent inside brings back the list of
buildings: the coastal fortress, the SAM battery, the SDI, the barracks that make every defender a veteran. The
fighting tells the rest: a city that lost three defenders to our attacks one turn and still stood held at least four.

So the estimate rests on, in falling certainty:
- what the assaults have shown (`Fought`): the most defenders killed in a turn the city outlived, plus one;
- the unit seen on the city's tile (the top of its stack), or the owner's best defender seen anywhere lately
  (`Belief.arsenal`), or our own best defender - peoples stand near each other in the race of arms;
- the city's size and whether it is the capital (`PRIOR_*`): the AI garrisons by both;
- the buildings an agent saw, and the walls the map draws (intelligence.py).
A city is reinforced while we wait (`REINFORCE`): what is right this turn is short of the mark ten turns on.
Pure.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from ...rulebook import ImprovementKey as I
from ...world import KnownCity
from . import intelligence
from .belief import Belief
from .knowledge import Role, UnitStats
from .strike import Defender, Garrison

PRIOR_BASE = 1                       # defenders in any city ...
PRIOR_PER_SIZE = 1 / 4               # ... and one more for every so many citizens
PRIOR_CAPITAL = 1                    # ... and in the capital, more
PRIOR_DOUBT = 0.5                    # the chance of one more than the estimate, where nothing has been fought
FOUGHT_DOUBT = 0.25                  # ... and where the fighting has told us something
FOUGHT_MEMORY = 12                   # turns the fighting's lesson about a city's numbers holds
REINFORCE = 0.15                     # defenders a city under threat adds a turn (a defender every six or seven turns)
VETERAN_UNKNOWN = 0.3                # the chance a defender is a veteran where nobody has been inside
VETERAN_PROMOTED = 0.5               # ... and one that has beaten off an attack of ours: half are promoted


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


def best_defender(belief: Belief, city: KnownCity, ours: UnitStats | None) -> UnitStats | None:
    """The defender to expect: the one seen on the city's tile, else the owner's best seen (in sight now, or among the
    kinds seen in its hands the last ARSENAL_MEMORY turns: a people does not forget how to build Musketeers when the
    one we saw walks out of view), else our own best. Where the owner was seen fielding attackers only, the stronger
    of its best and our own: a people that builds Catapults guards its cities with something, and we have seen
    none of it (b1079 s1 t327-356 read "Catapult over nobody in sight")."""
    knowledge = belief.knowledge
    on_tile = [st for s in belief.sightings if s.position == city.position
               and (st := knowledge.unit(s.kind)) is not None and st.defense > 0]
    if on_tile:
        return max(on_tile, key=lambda st: st.defense_value)
    theirs = owners_best(belief, city.owner)
    if theirs is None:
        return ours
    if (ours is not None and ours.defense_value > theirs.defense_value
            and owners_best(belief, city.owner, roles=(Role.DEFENDER,)) is None):
        return ours
    return theirs


def covering(kind: UnitStats, beaten_off: bool = False) -> Defender:
    """The defender expected under the top unit of a foreign stack in the open (`tactics.covering_defender` names its
    kind): unseen like a city's, so a veteran as likely as one there - VETERAN_UNKNOWN, VETERAN_PROMOTED once the
    stack has beaten off an attack of ours this turn. Taken as never a veteran, b1221 s2 t412-431 threw Cannon at
    0.33 and Artillery at 0.88 into a stack of Mech. Inf. at (22,50): 0 won of 15 at summed odds ~4.5."""
    return Defender(kind, VETERAN_PROMOTED if beaten_off else VETERAN_UNKNOWN)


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
             fought: tuple[Fought, ...] = (), turns_ahead: int = 0) -> Garrison | None:
    """The garrison expected in `city`, `turns_ahead` turns from now. None where no defender can be named at all
    (nothing seen, and no defender of our own to measure by)."""
    kind = best_defender(belief, city, ours)
    if kind is None:
        return None
    prior = PRIOR_BASE + int(city.size_when_seen * PRIOR_PER_SIZE) + (PRIOR_CAPITAL if capital else 0)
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
    count = max(prior, shown + REINFORCE * since) - killed_now + REINFORCE * turns_ahead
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
        source="fought" if recent or shown > 0.0 else ("seen" if any(s.position == city.position for s in belief.sightings)
                                        else "prior"))


def grown(g: Garrison, turns: int) -> Garrison:
    """The garrison `turns` turns on: reinforced by REINFORCE a turn, of the kind it holds."""
    if turns <= 0 or not g.defenders:
        return g
    more = g.more + REINFORCE * turns
    whole = int(more)
    return replace(g, defenders=g.defenders + (g.defenders[-1],) * whole, more=more - whole)
