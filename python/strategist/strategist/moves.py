"""Whether the game's Go To will take a unit where it is going, or the unit should walk our own way - read from the
map as it stands this turn, as a player does before giving the order.

The game's Go To is one order for the whole way, carried on by the game turn after turn: the cheapest move there is.
It is refused where the game's path search finds no way, and in a war that is mostly the zones of control - a land
unit may not step from one tile next to an enemy to another, except into a city or onto a tile a unit of ours holds.
A refused Go To costs a round trip for nothing (b102: about twenty refusals in a seat's move, three seconds each), so
it is not asked for where our own reading of the map says it will not be taken: then the unit walks our own way,
a few steps in one order, round the zones; and once it is past them, the Go To is asked for again. The picture is
the turn's own - nothing is kept beyond it but the refusals the game has given this turn, which hold for every unit
going the same way.
"""
from __future__ import annotations

from typing import Callable

from civ2bot import kit
from civ2bot.world import Position, WorldMap

Passable = Callable[[Position], bool]
StepOk = Callable[[Position, Position], bool]


def own_way_reason(world_map: WorldMap, start: Position, target: Position, passable: Passable,
                   step_ok: StepOk | None, zones: frozenset[Position],
                   refused_now: frozenset[Position] = frozenset()) -> str | None:
    """Why the unit should walk our own way to `target` rather than ask for the game's Go To, or None where the Go To
    should be taken: the target refused to another unit this turn (or a tile next to it), or the zones of control
    closing the way or making it longer than it would be without them. A unit the zones do not hold (`step_ok`
    None) and a target no way of ours reaches at all are left to the game's Go To."""
    if target in refused_now or any(n in refused_now for n in world_map.adjacent(target)):
        return "refused this turn to another unit going there"
    if step_ok is None or not zones:
        return None
    free = kit.route(world_map, start, lambda q: q == target, passable)
    if free is None:
        return None                                    # no way of ours at all: the game's search may know better
    held = kit.route(world_map, start, lambda q: q == target, passable, step_ok=step_ok)
    if held is None:
        return "the zones of control close the way"
    if len(held) > len(free):
        return "the zones of control lengthen the way"
    return None
