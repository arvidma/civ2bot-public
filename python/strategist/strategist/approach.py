"""Micro-tactics of an assault: where each attacker of a campaign ends its turn as it closes on the city.

The force does not gather on one tile. Each attacker near the city (`REACH`) picks the tile to end its turn on - a
tile next to the city, from where it attacks, or a fortress on the way - by what standing there is worth:

- the attack it can make this turn (`ATTACK_NOW`): next to the city with a whole move left to attack with;
- the turns it takes to get there (`TURN_COST` a turn, by the moves the way costs - a railroad's none, a road's a
  third - at the unit's moves): the nearest side of the city first;
- the ground it stands on when the enemy's turn comes (`GROUND`, by the terrain's defence, a river's, and a
  fortress's, where no stack dies with its defender): a turn ended in a fortress may be worth an attack lost;
- the others of ours already there (`SPREAD` each): every unit on a tile in the open dies with its defender, so a
  counter-attack that wins takes as few as it can;
- the enemy next to the tile (`EXPOSED` each unit seen there): the defenders of the city strike back too.

Pure: `stand()` from the belief and the unit.
"""
from __future__ import annotations

import heapq
from collections import Counter

from civ2bot.civilopedia import terrain_defense
from civ2bot.world import Improvement, Position, Unit
from .belief import Belief
from .knowledge import Role

REACH = 4                            # moves from the city within which an attacker picks its own tile next to it
ATTACK_NOW = 3.0                     # what an attack this turn is worth, in the score's moves
TURN_COST = 2.0                      # what a turn more on the way costs
GROUND = 1.5                         # what a step of defence on the tile (a third of the terrain's, a river's, a fort's) is worth
FORTRESS = 2.0                       # a fortress doubles the defence, and the stack in it does not die with its defender
SPREAD = 3.0                         # what another of ours on the tile costs: more than a turn - the stack dies whole
EXPOSED = 1.0                        # what an enemy unit seen next to the tile costs


def ground(belief: Belief, p: Position) -> float:
    """The defence a unit standing on the tile has from the ground: the terrain's with a river's
    (`civilopedia.terrain_defense`), and a fortress's double."""
    t = belief.tile(p)
    if t is None:
        return 1.0
    g = terrain_defense(t.terrain, t.river)
    return g * (FORTRESS if Improvement.FORTRESS in t.improvements else 1.0)


def costs(belief: Belief, start: Position, aim: Position, reach: int) -> dict[Position, float]:
    """The moves a land unit spends from `start` to each tile within `reach` tiles of `aim` (Belief.step_cost: a
    railroad's none, a road's a third, else the terrain's): the way it closes on the city, as the timing reckons its
    walk in (operation.arrival_eta). Bounded to the tiles about the city, so a railroad network costs nothing."""
    cost = {start: 0.0}
    heap = [(0.0, start)]
    while heap:
        c, p = heapq.heappop(heap)
        if c > cost.get(p, float("inf")):
            continue
        for n in belief.world.map.adjacent(p):
            if belief.distance(n, aim) > reach or n == aim:
                continue
            nc = c + belief.step_cost(p, n)
            if nc < cost.get(n, float("inf")):
                cost[n] = nc
                heapq.heappush(heap, (nc, n))
    return cost


def stand(unit: Unit, aim: Position, belief: Belief, moves: int | None = None) -> Position | None:
    """The tile the attacker ends its turn on as it closes on the city at `aim`: a free tile next to the city, or a
    fortress nearer to it than the unit stands (on the way in, never a resting place off the city's side) - the best by the module's terms. `moves`: the unit's moves
    this turn (its type's where not known). None where no tile will do (all held by the enemy)."""
    stats = belief.stats(unit)
    pace = max(1, moves if moves is not None else stats.moves if stats is not None else 1)
    here = belief.distance(unit.position, aim)
    ours = Counter(u.position for u in belief.world.units if u.id != unit.id and belief.role(u) is Role.ATTACKER)
    enemy = Counter(s.position for s in belief.sightings if s.seen_turn == belief.turn and belief.at_war_with(s.owner))

    def free(p: Position) -> bool:
        t = belief.tile(p)
        return t is not None and t.terrain.is_land and p not in belief.foreign_occupied

    options = {n for n in belief.world.map.adjacent(aim) if free(n)}
    # a fortress off the city's side only on the way in - nearer the city than the unit stands: one at the same
    # distance is a resting place it never leaves, the attack it is there for never made (h205 t461-466: Artillery
    # and Paratroopers, one move each, sat in a fortress two tiles from Lyons while the timing said "strike now with 4"
    # and the strike found one in line)
    options |= {p for p in belief.within(unit.position, pace)
                if free(p) and belief.distance(p, aim) < here
                and (t := belief.tile(p)) is not None and Improvement.FORTRESS in t.improvements}
    # a step the zones of control forbid is no option: a unit beside a manned city stays, or joins a tile of ours
    # (every tile beside it is in its zone - h9o t411-413: attackers beside Delhi sent round it by SPREAD, refused
    # step after step, given up and put to sleep while the strike waited for them)
    allowed = belief.zone_step(unit)
    if allowed is not None:
        options = {p for p in options if p == unit.position or belief.distance(unit.position, p) > 1
                   or allowed(unit.position, p)}
    if not options:
        return None

    # the moves the way costs, not the tiles: a one-move unit two tiles off by railroad stands beside the city with
    # its move left and attacks this turn - as the timing counted it, ready now (h205 t461-466: the timing said
    # "strike now with 4" for Artillery and Paratroopers a railroad away while the step beside Lyons was priced a
    # turn and no attack)
    way = costs(belief, unit.position, aim, max(here, 1) + 1)

    def score(p: Position) -> tuple[float, Position]:
        steps = way.get(p, float(belief.distance(unit.position, p)))
        turns = -(-steps // pace)
        now = belief.distance(p, aim) == 1 and steps + 1 <= pace       # a whole move left to attack with
        threat = sum(enemy[n] for n in belief.world.map.adjacent(p) if n != aim)
        worth = (ATTACK_NOW if now else 0.0) - TURN_COST * turns + GROUND * ground(belief, p) \
            - SPREAD * ours[p] - EXPOSED * threat
        return (-worth, p)
    return min(options, key=score)
