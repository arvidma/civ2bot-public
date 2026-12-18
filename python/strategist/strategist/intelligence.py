"""What is worth knowing about a foreign city, and what a look inside one is worth.

Three things stand between a campaign and the truth. The map draws a city's walls (live, on every known city), and
nothing else of what it holds. An attack dialog announces walls, coastal defence and air defence at the moment of the
attack - too late to choose a force by. An agent walked inside brings back the whole list, and it is the only way
to learn of a barracks at all.

Knowing is worth what not knowing costs. A campaign picks its force from what it expects to meet; expecting walls
where there are none builds three attackers too many, and expecting none where they stand sends a force that breaks
on them. The worth of a look is therefore the cost of that mistake, weighed by how likely we are to be making it -
which is highest when we are least sure, and nothing at all when we are certain either way. A city nobody is
marching on is worth looking at too, but only a little: what is learnt keeps until it is needed, and fades.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from civ2bot.rulebook import ImprovementKey
from civ2bot.rulebook import ImprovementKey as I
from .belief import Belief, CityFact, keys_of
from .value import Weights, annuity

if TYPE_CHECKING:
    from civ2bot.espionage import CityIntelligence
    from civ2bot.world import KnownCity

#: what a city can hold that changes how it must be taken, and what an agent inside would see
DEFENCES = (I.CITY_WALLS, I.COASTAL_FORTRESS, I.SAM_MISSILE_BATTERY, I.SDI_DEFENSE, I.GREAT_WALL)
BARRACKS = (I.BARRACKS,)                           # veterans: nothing on the map or in a dialog says they are there
ATTACKER_COST = 30.0                               # shields an attacker of the middle game costs to build
AGENT_COST = 30.0                                  # ... and a diplomat, which is what a look has to be worth
LOOK_HORIZON = 30                                  # turns a look keeps being useful for a campaign not yet begun
IDLE_WORTH = 0.15                                  # share of the full worth for a city no campaign is aimed at


def certainty(belief: Belief, city: "KnownCity") -> float:
    """How sure we are of what stands in that city's way, from 0 (never looked) to 1 (looking now).

    An agent's report counts for the whole of it, fading as the turns pass. The map draws a city's walls and nothing
    else: with H158 on it draws them for every known city, so the doubt left is what only a look inside shows (the
    garrison, its veterans, the coastal and air defences) and the map counts for none of it; off, a city in sight
    tells its walls and counts for part of the answer, remembered and fading away from it."""
    fact = belief.facts.get(city.position)
    inside = fact.inside_confidence(belief.turn) if fact is not None else 0.0
    if belief.drawn_defence:
        return inside
    if city.position in belief.walls_seen:
        seen = 1.0
    elif fact is not None:
        seen = fact.confidence(belief.turn)
    else:
        seen = 0.0
    return max(inside, 0.6 * seen)


def worth_of_looking(belief: Belief, city: "KnownCity", w: Weights, marching: bool) -> float:
    """What an agent's look at that city is worth, in the same shields as everything else the bot weighs.

    The mistake a campaign can make is three attackers, up or down. How likely it is to be making one follows from
    how sure we are: certain, nothing is gained by looking; knowing nothing, the chance is even. A city no campaign
    is aimed at is worth a fraction of that - what is learnt now will be there when the campaign comes, provided it
    comes soon enough to remember."""
    doubt = 1.0 - certainty(belief, city)
    mistake = 3.0 * ATTACKER_COST                    # the walls' worth in attackers, built or lost for nothing
    worth = doubt * mistake
    if marching:
        return worth
    return worth * IDLE_WORTH * annuity(1.0, w.discount, start_in=0, horizon=LOOK_HORIZON) / LOOK_HORIZON


def learn_from(fact: CityFact | None, report: "CityIntelligence") -> CityFact:
    """What an agent brought back, as the fact to keep. The report is true of its own turn and ages from there."""
    built = keys_of(report.buildings)
    return CityFact(report.city.name, report.turn, I.CITY_WALLS in built, built, report.turn)


def defences_expected(belief: Belief, city: "KnownCity", building: ImprovementKey) -> float:
    """How much to expect a given defence there, from 0 to 1.

    An agent's list is the only word on anything but walls, so a city nobody has been inside is taken at 0 - not
    because it has none, but because nothing we have seen says it has. Walls are the exception: the map draws them.
    """
    fact = belief.facts.get(city.position)
    if building is I.CITY_WALLS and (belief.drawn_defence or city.position in belief.walls_seen):
        return 1.0 if city.walled else 0.0
    if fact is None:
        return 0.0
    if fact.looked_turn is not None:
        return fact.inside_confidence(belief.turn) if fact.has(building) else 0.0
    if building is I.CITY_WALLS and fact.walled:
        return fact.confidence(belief.turn)
    return 0.0


def city_defences(belief: Belief, city: "KnownCity") -> tuple[bool, bool, bool]:
    """City Walls, a Coastal Fortress and a SAM Missile Battery, each where it is more likely there than not
    (`defences_expected`): the defences a single battle against the city is weighed with (`civilopedia.fight`)."""
    return (defences_expected(belief, city, I.CITY_WALLS) >= 0.5,
            defences_expected(belief, city, I.COASTAL_FORTRESS) >= 0.5,
            defences_expected(belief, city, I.SAM_MISSILE_BATTERY) >= 0.5)


def veterans_expected(belief: Belief, city: "KnownCity") -> float:
    """Whether the city's defenders are likely to be veterans - which nothing but an agent's look can tell."""
    return max(defences_expected(belief, city, b) for b in BARRACKS)
