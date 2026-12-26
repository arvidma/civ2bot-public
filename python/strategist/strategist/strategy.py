"""The strategic level: the posture, its weights and the research goals.

The posture is chosen from a few numbers about the situation. The current posture gets a bonus and a minimum
duration, so the bot carries a strategy through instead of flapping between two that score alike; an urgent danger
overrides that at once.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Mapping

from civ2bot.rulebook import Advance, AdvanceKey, Buildable, UnitType
from civ2bot.rulebook import AdvanceKey as A
from civ2bot.world import Government, Position
from . import campaign, defence
from .belief import Belief
from .knowledge import Role
from .persona import STANDARD, Persona
from .value import Weights


class Posture(Enum):
    EXPAND = "expand"            # found cities while good sites are free
    BUILD_UP = "build up"        # grow the cities, research, improve
    DEFEND = "defend"            # a threat against our cities comes first
    CONQUER = "conquer"          # take a neighbour's cities


WEIGHTS: Mapping[Posture, Weights] = {
    Posture.EXPAND: Weights(food=1.4, trade=0.6, science=0.9, security=0.8, expansion=1.3, discount=0.93),
    Posture.BUILD_UP: Weights(food=1.1, trade=0.9, science=1.2, security=1.0, expansion=0.7, discount=0.95),
    Posture.DEFEND: Weights(food=1.0, shields=1.3, trade=0.6, security=2.0, expansion=0.3, discount=0.9),
    Posture.CONQUER: Weights(food=1.0, shields=1.4, trade=0.6, science=0.8, security=1.1, expansion=0.6, discount=0.93),
}

#: the research goals in order, by the advances' places in the game's table; an advance already known is skipped by
#: itself (see choose_research), and one this game's rules lack too. The Republic first - its trade is what research and growth run on - by the
#: shortest way there (Alphabet, Code of Laws, Writing, Literacy); Monarchy, taken first before, came at turn 15-46
#: and kept the realm a monarchy for 90-130 turns, science capped and no trade bonus (the campaign's b008, b014:
#: the Republic at turn 105-165). Then Trade (caravans: wonders and routes) and Philosophy straight after it (an
#: advance free to the first), Monotheism (Michelangelo's) before the universities. The list runs to the end of the
#: tree: the space advances last, the military advances of each age on the way (the bot's air, sea and land arms
#: are code paths the campaign is there to exercise) - it ended at Theology before, and the game's own default
#: picked the rest (Space Flight at turn 424-492).
RESEARCH_PLAN: tuple[AdvanceKey, ...] = (
    A.BRONZE_WORKING, A.ALPHABET, A.CODE_OF_LAWS, A.WRITING, A.CEREMONIAL_BURIAL, A.LITERACY, A.REPUBLIC,
    A.CURRENCY, A.TRADE, A.PHILOSOPHY, A.MAP_MAKING, A.POTTERY, A.MONARCHY, A.MATHEMATICS, A.ASTRONOMY,
    A.MONOTHEISM, A.UNIVERSITY, A.FEUDALISM, A.BANKING, A.INVENTION, A.NAVIGATION, A.GUNPOWDER, A.PHYSICS,
    A.SANITATION, A.THEORY_OF_GRAVITY, A.ECONOMICS, A.RAILROAD, A.DEMOCRACY, A.INDUSTRIALIZATION, A.ELECTRICITY,
    A.CORPORATION, A.REFINING, A.ELECTRONICS, A.EXPLOSIVES, A.CONSCRIPTION, A.STEAM_ENGINE, A.MAGNETISM, A.THEOLOGY,
    A.REFRIGERATION, A.TACTICS, A.MACHINE_TOOLS, A.FLIGHT, A.AUTOMOBILE, A.MASS_PRODUCTION, A.MOBILE_WARFARE,
    A.ADVANCED_FLIGHT, A.COMBINED_ARMS, A.RECYCLING, A.COMPUTERS, A.SPACE_FLIGHT, A.PLASTICS, A.SUPERCONDUCTOR,
    A.FUSION_POWER, A.GENETIC_ENGINEERING, A.AMPHIBIOUS_WARFARE, A.LABOR_UNION, A.STEALTH,
)


def space_last(plan: tuple[AdvanceKey, ...]) -> tuple[AdvanceKey, ...]:
    """The research plan with the space advances (SPACE_ONLY) moved to its end, in their order: under bloodlust no
    ship is built, so they are the lowest goal of all (the user's direction) - still researched as a way to an advance
    after them (Fusion Power, Stealth), never for themselves ahead of one."""
    return tuple(k for k in plan if k not in SPACE_ONLY) + tuple(k for k in plan if k in SPACE_ONLY)


def anarchy_ends_next_turn(turn: int) -> bool:
    """Whether a revolution begun this turn ends at the next: the game lets a new government in only every fourth
    turn (the "Oedo years"), so a revolution begun on the turn before one costs a turn of anarchy, and one begun
    just after costs four. The campaign's logs: every government proclaimed on a turn divisible by four, the
    revolutions begun on turn 127, 147, 263 and 387 over in one turn, those begun on 44, 36 and 144 in four."""
    return turn % 4 == 3

#: what the bot leaves Despotism for as soon as it can: anything is better, and Monarchy comes first
FIRST_GOVERNMENT = Government.MONARCHY
#: gold a city in the treasury beyond which more gold is worth next to nothing: Fundamentalism's tithes are not wanted
GOLD_GLUT = 150
RIOT_WINDOW = 20                     # turns over which the riots of late count against a democracy (its fragility)


def planning_government(now: Government, wanted: Government) -> Government:
    """The government land is valued under: the one a revolution under way or about to be leads to (a field or a
    road yields most of what it yields after it), else the one there is."""
    if now is Government.ANARCHY or (wanted is not Government.DESPOTISM and wanted is not now):
        return wanted
    return now


MIN_DURATION = 8                  # turns a posture is kept unless something urgent happens
CURRENT_BONUS = 1.3
DANGER_ENTER = 0.12               # share of the realm's value at risk (defence.realm_risk) that calls out the realm
DANGER_LEAVE = 0.06               # ... and what it must fall below before the bot looks outward again
DEFEND_FADE = 20.0                # H177: turns over which DEFEND's score halves while the danger stays below DANGER_ENTER
DEFEND_SCORE = 4.0                # what DEFEND scores when the danger has just reached DANGER_ENTER (BUILD_UP: 2)


@dataclass(frozen=True)
class Situation:
    """The numbers the posture is chosen from."""
    turn: int
    cities: int
    good_sites: int               # free sites on our continents worth settling
    danger: float                 # share of the realm's value at risk (defence.realm_risk); one city's plight is
                                  # answered by the allocator, not by the whole realm changing course
    max_cities: int
    unexplored: bool = False      # our continents have land we have not seen: more sites may be there
    conquest: float = 0.0         # the value of the best foreign city within reach (campaign.candidates)
    can_attack: bool = False      # our cities can build a real attacker
    hidden_sites: int = 3         # the sites the land beyond the explored edge is expected to hold (with `unexplored`)
    readiness: float = 1.0        # how far the attackers we have cover the force that city wants, the cities short of a
                                  # guard counted first: a conquest begun with what the garrisons cannot spare lost the
                                  # realm behind it (b152, b154)
    overseas_sites: float = 0.0   # the sites overseas, each the fraction of a site at home a ferry leaves of it (H45,
                                  # theatre.overseas_sites)
    campaigning: bool = True      # a campaign of ours is under way, or ended within MIN_DURATION turns (assess)


MAX_CITIES = 100                     # a bound, not a goal: the game sets none, and the sites' worth decides long before
                                     # (a Large world at Chieftain filled thirty cities and had room for more)


@dataclass(frozen=True)
class GrandStrategy:
    posture: Posture
    since_turn: int
    max_cities: int = MAX_CITIES
    danger: float = 0.0              # the share of the realm's value at risk when the posture was last weighed
    turns_left: float = 1e9          # turns the game has left (the bot's calendar), carried into the weights
    persona: Persona = STANDARD      # the seat's priorities (persona.py): its expansion and research in the weights

    @property
    def weights(self) -> Weights:
        """The posture's weights, with security rising with the danger before the posture turns to DEFEND: a step
        from 1.0 to 2.0 at the threshold left the garrisons unpaid for until the cities were falling. The persona's
        expansion and research multiply the posture's."""
        w = WEIGHTS[self.posture]
        rising = w.security + (WEIGHTS[Posture.DEFEND].security - w.security) * min(1.0, self.danger / DANGER_ENTER)
        return replace(w, security=rising, turns_left=self.turns_left, expansion=w.expansion * self.persona.expansion,
                       science=w.science * self.persona.research)

    @property
    def research(self) -> tuple[AdvanceKey, ...]:
        # a realm that conquers wants Fundamentalism before anything (no unhappiness, Fanatics, tithes; the senate
        # of a republic or a democracy cancels its attacks)
        return (A.FUNDAMENTALISM,) + RESEARCH_PLAN if self.posture is Posture.CONQUER else RESEARCH_PLAN


GOOD_SITE = 16.0                   # a site worth at least this many shield equivalents per turn is worth a settler


MIN_ATTACK = 3                     # attack strength that makes a unit type worth a campaign (Legion, Catapult, Chariot ...)
CONQUER_FROM_CITIES = 5            # a realm smaller than this expands rather than conquers
RANK_DECAY = 0.5                   # a research goal's weight falls this much per place in the plan (choose_research)
SPACE_GOALS = (A.COMPUTERS, A.SPACE_FLIGHT, A.PLASTICS, A.SUPERCONDUCTOR)   # the advances the ship's parts want
SPACE_ONLY = (A.SPACE_FLIGHT, A.PLASTICS, A.SUPERCONDUCTOR)   # the space advances a game with no ship has no use for
SPACE_BOOST = 2.0                  # what a space goal weighs at full urgency: more than the plan's first goal
SPACE_CLOCK_LEFT = 270             # the turns left of the game from which the clock alone urges the space race ...
SPACE_CLOCK_TURNS = 150            # ... reaching half urgency this many turns later (the AI landed at turns 410-517 of
                                   # 571; a game of 420 turns - King on a small world, b172 - starts it at turn 150)
MILITARY_BOOST = 1.5               # what an advance that betters every garrison's defender weighs at full measure: the
                                   # defence it adds, as a share of what we can build, times how far the strongest
                                   # attacker seen about outmatches it (b163: Riflemen in 1950, thirty cities in eleven turns)
HIDDEN_LAND_PER_SITE = 8           # land tiles beyond the explored edge for each site they are expected to hold
READINESS_FLOOR = 0.25             # what a conquest scores with no attacker at hand: enough to start building them.
                                   # Half scored worse (bench bloodlust and hordes-king, four runs each): a campaign
                                   # begun without the force loses the cities behind it, as b152 and b154 did


def assess(belief: Belief, strategy: GrandStrategy | None, buildable: "frozenset[Buildable]" = frozenset(),
           planned_sites: int | None = None, standings: "Mapping[Position, defence.Standing] | None" = None,
           weakness: float = 0.0, breach: "Mapping[int, float] | None" = None,
           prizes: "Mapping[Position, float] | None" = None,
           favour: "Mapping[int, float] | None" = None, fleet: int = 0,
           means: "defence.Means | None" = None, arms: "campaign.Arms | None" = None,
           war: "Mapping[int, float] | None" = None, threat: float = 1.0, overseas_sites: float = 0.0,
           campaigning: bool = True) -> Situation:
    """`planned_sites`: the sites of the realm's settlement plan (settlement.py), which knows that cities share their
    tiles; without a plan, the sites that look good on their own. `war`: what beginning a war with each people costs
    (campaign.candidates). `threat`: the realm's threat (defence.threat_scale, H27), multiplying the evidence of the
    wars on us: the posture stood at "expand" while three peoples declared war and the units about rose from 32 to 53.
    `overseas_sites` (H45): the sites across the sea at what a ferry leaves of them (theatre.overseas_sites).
    `campaigning`: whether a campaign is under way or was lately (bot.campaigning): `conquest` prices the best city by the
    force it would want, the campaign's own beginning by the force that can come, which refuses most of them."""
    weights = (strategy or GrandStrategy(Posture.EXPAND, belief.turn)).weights
    good_sites = planned_sites if planned_sites is not None else \
        len(belief.candidate_sites(weights, belief.my_continents, GOOD_SITE))
    # the danger is the risk of losing a city, from the defence model the garrisons are sized by - but without the
    # powers bound to us by a treaty: an explorer of a people at peace with us is no reason to arm
    walls = frozenset(n for n, st in standings.items() if st.walls) if standings is not None else frozenset()
    danger = defence.realm_risk(defence.standings(belief, walls, weights, treaties=False, weakness=weakness, latent=False,
                                                  means=means, era_attack=arms.attack if arms is not None else 0.0,
                                                  threat=threat))
    max_cities = strategy.max_cities if strategy else GrandStrategy(Posture.EXPAND, 0).max_cities
    unexplored = any(belief.frontier(c) for c in belief.my_continents)
    targets = campaign.candidates(belief, favour=favour, breach=breach, prizes=prizes, fleet=fleet, arms=arms, war=war)
    conquest = targets[0][2] if targets else 0.0
    can_attack = any(isinstance(n, UnitType) and (u := belief.knowledge.unit(n)) is not None
                     and u.attack >= MIN_ATTACK and u.attack > u.defense for n in buildable)
    readiness = 1.0
    if targets:
        attackers = sum(1 for u in belief.world.units
                        if (st := belief.knowledge.unit(u.kind)) is not None and st.role is Role.ATTACKER)
        short = sum(1 for st in (standings or {}).values() if st.shortfall > 0)   # the cities short of a guard come first
        target = targets[0][0]
        wanted = campaign.force_wanted(belief, target, arms) + short
        readiness = min(1.0, attackers / max(1, wanted))
    hidden_sites = int(belief.hidden_land(belief.my_continents) / HIDDEN_LAND_PER_SITE) if unexplored else 0
    return Situation(belief.turn, len(belief.world.cities), good_sites, danger, max_cities, unexplored, conquest,
                     can_attack, hidden_sites, readiness, overseas_sites, campaigning)


def scores(s: Situation, persona: Persona = STANDARD) -> dict[Posture, float]:
    """Each posture's score; the persona's expansion multiplies EXPAND's."""
    room = s.cities < s.max_cities and (s.good_sites > 0 or s.unexplored or s.overseas_sites >= 1.0)
    # unexplored land counts as the sites it is expected to hold: counted as three whatever it was, it kept a realm of
    # five cities on a small crowded world expanding for 150 turns with one marginal site to go (b194)
    # ... and the land across the sea at what a ferry leaves of its sites (H45)
    sites = max(s.good_sites + s.overseas_sites, s.hidden_sites if s.unexplored else 0)
    return {
        Posture.DEFEND: DEFEND_SCORE * s.danger / DANGER_ENTER if s.danger >= DANGER_ENTER else 0.0,
        Posture.EXPAND: (min(sites, 6) * (1.0 if s.cities < 6 else 0.5)) * persona.expansion if room else 0.0,
        Posture.BUILD_UP: 2.0,
        # the prize, by how ready we are for it and by how safe the realm is to leave: a campaign is paid for with
        # the garrisons' units, so the score falls with the guards missing and with the danger at home - halved at
        # DANGER_ENTER, never to nothing: under bloodlust the danger never falls, and the realm that stayed on the
        # defensive bled while the one that took the neighbour's cities ended the threat (bench bloodlust). Only with a
        # campaign under way: a campaign begins under any posture, and until one does the prize is nobody's - b209 s2
        # stood at CONQUER for 65 turns for a city no campaign could be begun against
        Posture.CONQUER: min(6.0, s.conquest / 30.0) * (READINESS_FLOOR + (1.0 - READINESS_FLOOR) * s.readiness)
        / (1.0 + s.danger / DANGER_ENTER)
        if s.campaigning and s.can_attack and (s.cities >= CONQUER_FROM_CITIES or not room) else 0.0,
    }


def reconsider(current: GrandStrategy | None, s: Situation, triggered: bool = False,
               high_turn: int | None = None, persona: Persona = STANDARD) -> GrandStrategy:
    """Choose the posture for the coming turns. `triggered` = something happened that justifies a change at once.
    `high_turn` (H177): the last turn the danger stood at DANGER_ENTER or above - DEFEND's hold below it fades by
    half every DEFEND_FADE turns since (b019 s4 held DEFEND 325 turns at a danger of 0.08-0.16, its score in the band
    above BUILD_UP's for good: no settler for 250 turns with sites open, no workers, 5th of 5). `persona`: the seat's
    (persona.py), carried in the strategy."""
    score = scores(s, persona)
    if current is None:
        best = max(score, key=lambda p: score[p])
        return GrandStrategy(best, s.turn, danger=s.danger, persona=persona)
    current = replace(current, persona=persona)
    urgent = s.danger >= DANGER_ENTER and current.posture is not Posture.DEFEND
    settled = s.turn - current.since_turn >= (3 if current.posture is Posture.DEFEND else MIN_DURATION)
    # an event (a city taken or lost) may call the realm to its defence at once, but not out of it before its turns
    # are up: at war a city changes hands every turn, and b203 went defend, conquer, defend, expand in five turns
    if triggered and current.posture is Posture.DEFEND and not settled:
        triggered = False
    if not (urgent or triggered or settled):
        return replace(current, danger=s.danger)
    if current.posture is Posture.DEFEND:              # once defending, the posture holds until the danger is well down
        score[Posture.DEFEND] = DEFEND_SCORE * s.danger / DANGER_ENTER if s.danger >= DANGER_LEAVE else 0.0
        if high_turn is not None and s.danger < DANGER_ENTER:
            score[Posture.DEFEND] *= defend_fade(s.turn - high_turn)
    score[current.posture] *= CURRENT_BONUS
    best = max(score, key=lambda p: (score[p], p is current.posture))
    return replace(current, danger=s.danger) if best is current.posture \
        else replace(current, posture=best, since_turn=s.turn, danger=s.danger)


def defend_fade(turns: int) -> float:
    """H177: DEFEND's hold `turns` after the danger last stood at DANGER_ENTER."""
    return float(0.5 ** (max(0, turns) / DEFEND_FADE))


def choose_research(options: tuple[Advance, ...], goals: tuple[Advance, ...],
                    prerequisites: Mapping[Advance, tuple[Advance, ...]], known: frozenset[Advance],
                    boosts: Mapping[Advance, float] | None = None) -> Advance | None:
    """The offered option worth most towards the goals not yet known, or None when no offered option leads to one.

    Each goal weighs by its place in the plan (RANK_DECAY a step: the first goal's path first, the next ones a
    tie-break among the options that lead there too) plus what `boosts` adds for it - the space advances' weight
    rises with the race (research_boosts). An option on the way to several goals is worth their sum, so a shared
    prerequisite is taken before a lone one. The game offers only some of the advances that could be researched,
    so the goals further down count when nothing on the way to the first is on offer."""
    offered = set(options)
    scores: dict[Advance, float] = {}
    rank = 0
    for goal in goals:
        if goal in known or goal not in prerequisites:
            continue
        weight = RANK_DECAY ** rank + (boosts or {}).get(goal, 0.0)
        rank += 1
        for a in offered & (ancestors(goal, prerequisites) - known):
            scores[a] = scores.get(a, 0.0) + weight
    for goal, boost in (boosts or {}).items():       # a boosted goal the plan does not name counts by its boost alone
        if goal in known or goal in goals or goal not in prerequisites:
            continue
        for a in offered & (ancestors(goal, prerequisites) - known):
            scores[a] = scores.get(a, 0.0) + boost
    if not scores:
        return None
    wanted = set(goals) | set(boosts or {})
    return max(scores, key=lambda a: (round(scores[a], 9), a in wanted, -len(ancestors(a, prerequisites)), -a.id))


def goals_by_weight(goals: tuple[Advance, ...], prerequisites: Mapping[Advance, tuple[Advance, ...]],
                    known: frozenset[Advance], boosts: Mapping[Advance, float] | None = None) -> tuple[Advance, ...]:
    """The goals not yet known, and the boosted advances, heaviest first by choose_research's own weights (the plan's
    place at RANK_DECAY a step plus the boost; a boosted advance the plan does not name by its boost alone) - the
    science advisor's goal is the first. The goal steers what the game offers: set to the plan's first goal alone it
    held b701's race at Theology, Refrigeration and Recycling while the space advances weighed more (Superconductor
    t426, two modules short of a ship when the Carthaginians landed at t443)."""
    weights: dict[Advance, float] = {}
    rank = 0
    for goal in goals:
        if goal in known or goal not in prerequisites or goal in weights:
            continue
        weights[goal] = RANK_DECAY ** rank + (boosts or {}).get(goal, 0.0)
        rank += 1
    for goal, boost in (boosts or {}).items():
        if goal not in known and goal in prerequisites and goal not in weights and boost > 0.0:
            weights[goal] = boost
    order = {a: i for i, a in enumerate(weights)}
    return tuple(sorted(weights, key=lambda a: (-round(weights[a], 9), order[a])))


def ancestors(advance: Advance, prerequisites: Mapping[Advance, tuple[Advance, ...]]) -> frozenset[Advance]:
    """The advance and every one before it."""
    out: set[Advance] = set()
    stack = [advance]
    while stack:
        a = stack.pop()
        if a not in out:
            out.add(a)
            stack.extend(prerequisites.get(a, ()))
    return frozenset(out)
