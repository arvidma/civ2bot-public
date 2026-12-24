"""The space program: which ship to build, which city builds which part, and when the ship is ready to go.

A spaceship that reaches Alpha Centauri wins the game, so once the race is open to us - the Apollo Program built by
anyone, the A.D. years - the ship comes before everything but the survival of a city or of
the realm.

**The ship.** How fast a ship flies follows from its mass and its complete component pairs (Civ2's rules, as the
game's own reports confirm: 500 tons and no pair fly 28.0 years):

    mass   = 100 · structurals + 400 · components + 1600 · modules          (tons)
    flight = mass · 5.6 / F(pairs)                                          (years; 7.5 for 5.6 without Fusion Power)
    F      = 100, 1100, 2100, 3100, 4100, 6100, 8100, 11100, 14100          (0 to 8 pairs)

- a people that knows Fusion Power flies a third faster than one that does not (its report's fuel line says
"Fusion Powered!"), so each design is flown as its builder's advances fly it (`Design.fusion`) - and the frame must
hold what is built: `STRUCTURALS[sets][pairs]` structurals join `sets` module sets (a habitation,
a life support and a solar panel each) and `pairs` component pairs (a propulsion and a fuel component each), from
15 for the smallest ship to 39. A structural more than that, or a habitation module without its life support and
solar panel, only adds mass. The chance of success is min(1, S/H) · min(1, 2P/(S+H)) with H habitation, S life
support and P solar panel modules - whole sets keep it at 100 %. (The rules are the library's: `civ2bot.space`'s
`ship_mass`, `flight_years`, `success_chance`, `FRAME_STRUCTURALS`.)

**Which ship.** The design that arrives soonest: the turns to build it - its shields against what our cities make (every city builds parts once the race is open,
a Factory or none: a Factory adds its quarter), less what the treasury can buy, and no faster than a part per city a turn (for the race's read of our
landing, no faster either than the yards build each part whole, one city to a part: `schedule_turns`) - and the
turns it flies,
one a year: once a ship is launched the calendar goes a year a turn. The design is chosen once and held - a plan
changed every turn builds nothing whole - unless it can no longer land before the game ends (`Deadline`: its last
turn, or A.D. 2020): then the design from the ship as it stands that still can, and when none can, the program
stands down and its cities go back to the realm's other work.

**Which city.** Every part still missing is given to a city that can build it: the dearest parts to the cities that
make the most shields, a city already at work on a missing part keeps it (its shields stay in it), and no part is
built twice. The game chooses the kind of each module and component as it is finished.

**What a turn of the race is worth** (`Race`, H43). In an open race - a rival's ship seen on the Spaceships screen,
launched or expected from its parts - a turn our landing moves ahead is worth the chance of landing first it buys
(`first_chance`, a turn earlier against a turn later) times what landing first is worth: the whole ship at
PART_VALUE. That turn is bought by whatever binds the landing: while the parts still wait for their advances, the
realm's beakers (a share more of them a turn moves the advances that share nearer: a beaker is worth the turn over
the beakers made a turn); once every part can be built, the yards' shields and the gold that buys parts. The rates,
the peace plan's luxury, the yards' industry and the purchases follow from that one price. With no rival's ship seen
and no embassy's count of a rival's advances, the rival is the one the AI is measured to be (`unseen_landing`: it
launches 7-22 turns after the race opens and flies ~14 years); and a turn sooner is never worth less than
WIN_TURN_SHARE of the landing - the earlier win is worth having in itself. That price also keeps each part in the
yard that finishes it soonest (`by_finish`) and joins spare yards to the parts done last (`spread`).
"""
from __future__ import annotations

import math

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Callable, Mapping, Sequence

from civ2bot.civilopedia import LAST_YEAR, calendar_rate, years_after
from civ2bot.rulebook import Buildable, ImprovementKey, ImprovementType
from civ2bot.space import FRAME_STRUCTURALS, PART_COST, PART_MASS, THRUST, Spaceship
from civ2bot.space import flight_years as years_flown
from civ2bot.world import Position
from .prices import PART_GOLD_PER_SHIELD
from .opponents import FIGURES, Figures, Opponent

STRUCTURAL, COMPONENT, MODULE = ImprovementKey.SS_STRUCTURAL, ImprovementKey.SS_COMPONENT, ImprovementKey.SS_MODULE
PARTS = (STRUCTURAL, COMPONENT, MODULE)
COST = PART_COST                     # shields (the library's ship physics: civ2bot.space)
MASS = PART_MASS                     # tons
SPEED = THRUST                       # F(pairs)
#: structurals the frame needs for 1-4 module sets (rows) and 1-8 component pairs (columns)
STRUCTURALS = FRAME_STRUCTURALS
LAUNCH_NOW_SUCCESS = 75             # % success a ship must promise to be sent early, to land before a rival's
PART_VALUE = 30.0                    # shield equivalents per shield of a part of the ship that wins the game


@dataclass(frozen=True)
class Design:
    """A ship: its module sets, its component pairs and the structurals that join them - and whether its builder
    knows Fusion Power, which sets how fast it flies but not what it is (two designs of the same parts are equal)."""
    sets: int
    pairs: int
    fusion: bool = field(default=True, compare=False)

    @property
    def structurals(self) -> int:
        return STRUCTURALS[self.sets][self.pairs - 1]

    @property
    def parts(self) -> Counter[ImprovementKey]:
        return Counter({STRUCTURAL: self.structurals, COMPONENT: 2 * self.pairs, MODULE: 3 * self.sets})

    @property
    def shields(self) -> int:
        return sum(COST[p] * n for p, n in self.parts.items())

    @property
    def mass(self) -> int:
        return sum(MASS[p] * n for p, n in self.parts.items())

    @property
    def flight_years(self) -> float:
        return years_flown(self.mass, self.pairs, self.fusion)

    def __str__(self) -> str:
        return f"{self.sets} module set(s), {self.pairs} component pair(s), {self.structurals} structurals " \
               f"({self.shields} shields, {self.flight_years:.1f} years)"


DESIGNS = tuple(Design(s, p) for s in STRUCTURALS for p in range(1, 9))


def designs(fusion: bool) -> tuple[Design, ...]:
    """Every design, flown with Fusion Power or without (d8l5 s1, without it: the design read 15.7 years of flight
    and its report 21.0, "ours could land in 1987" and it landed in 1996 - after the Babylonians)."""
    return DESIGNS if fusion else tuple(replace(d, fusion=False) for d in DESIGNS)


@dataclass(frozen=True)
class Deadline:
    """What the game has left: turns to its last turn, and years to A.D. 2020 (civilopedia.turns_left)."""
    turns: int
    years: int

    def allows(self, build_turns: float, flight_years: float, years_per_turn: float) -> bool:
        """Whether a ship built in `build_turns` by the calendar (`years_per_turn` the rate now), then flown a year a
        turn, lands in time."""
        year = LAST_YEAR - self.years
        return build_turns + flight_years <= self.turns \
            and years_after(year, build_turns, years_per_turn) - year + flight_years <= self.years


def build_turns(design: Design, shields_per_turn: float, gold: int, cities: int) -> float:
    """Turns to build the whole ship: its shields, less what the treasury buys, at what our yards make - and no
    faster than one part per city a turn."""
    bought = gold / PART_GOLD_PER_SHIELD
    by_shields = max(0.0, design.shields - bought) / max(1.0, shields_per_turn)
    by_cities = sum(design.parts.values()) / max(1, cities)
    return max(by_shields, by_cities, 1.0)


def remaining_turns(design: Design, ship: Spaceship | None, shields_per_turn: float, gold: int, cities: int,
                    boxes: "Mapping[ImprovementKey, Sequence[int]] | None" = None,
                    yards: "Sequence[Yard] | None" = None,
                    waits: "Mapping[ImprovementKey, float] | None" = None) -> float:
    """Turns to build what the design still misses (0 when the ship is complete), less the shields already in the
    yards' boxes for the kinds it misses (`boxed`: the fullest box of a kind for each part of it missing) - and,
    where the `yards` are given, no sooner than they can build the parts one whole part to a city
    (`schedule_turns`, the parts' advances `waits` away)."""
    left = missing(design, ship)
    if not left:
        return 0.0
    shields = sum(COST[p] * n - sum(min(COST[p], b) for b in sorted((boxes or {}).get(p, ()), reverse=True)[:n])
                  for p, n in left.items())
    pooled = max(max(0.0, shields - gold / PART_GOLD_PER_SHIELD) / max(1.0, shields_per_turn),
                 sum(left.values()) / max(1, cities), 1.0)
    return pooled if yards is None else max(pooled, schedule_turns(left, yards, gold, waits))


def schedule_turns(left: "Mapping[ImprovementKey, int]", yards: "Sequence[Yard]", gold: int,
                   waits: "Mapping[ImprovementKey, float] | None" = None) -> float:
    """Turns until the `left` parts are built where each is built whole in one yard - the realm's shields are no
    pool: a module of 320 shields in a city of 14 a turn is 23 turns whatever the other yards make. The treasury
    buys the dearest parts it covers (PART_GOLD_PER_SHIELD, as remaining_turns), each a turn once its advance is
    known; the rest go, the dearest first, each to the yard that would finish it soonest - after the parts it
    already has, and no sooner than its advance (`waits`, turns) - a yard's first part counting its box
    (`part_turns`). The pooled count read b775 s2's (Prince, won) twenty structurals, eight components and three
    modules at t365 as 16 turns from thirty yards of 238 shields; its best yards made 13-17 a turn and it launched
    at t399. inf where parts are left and no yard."""
    waits = waits or {}
    parts = sorted((p for p, n in left.items() for _ in range(max(0, n))), key=lambda p: (-COST[p], p))
    if not parts:
        return 0.0
    budget, done, rest = gold / PART_GOLD_PER_SHIELD, 1.0, []
    for p in parts:
        if COST[p] <= budget:
            budget -= COST[p]
            done = max(done, waits.get(p, 0.0) + 1.0)
        else:
            rest.append(p)
    if rest and not yards:
        return math.inf
    free = {y.city: 0.0 for y in yards}
    begun: set[Position] = set()
    for p in rest:
        best: tuple[float, Position] | None = None
        for y in yards:
            turns = part_turns(y, p) if y.city not in begun else max(1, -(-COST[p] // max(1, y.shields_per_turn)))
            end = max(free[y.city], waits.get(p, 0.0)) + turns
            if best is None or (end, y.city) < best:
                best = (end, y.city)
        assert best is not None
        free[best[1]] = best[0]
        begun.add(best[1])
        done = max(done, best[0])
    return done


SWITCH_MARGIN_YEARS = 5              # a last resort begun gives way to our own ship only when it lands this much sooner
LOST_BY_YEARS = 10.0                 # a rival's ship expected this much before ours: the race is lost, the program waits
SIGMA_MEASURED = 3.0                 # years either way the landings are known to, ours at the measured pace ...
SIGMA_NOMINAL = 6.0                  # ... and at the yards' nominal one
CHOICE_MARGIN = 0.1                  # how much likelier a last resort must be than our ship to begin, and our ship than
                                     # the last resort to end it: the band the noise moves in
RACE_FAVOURITE = 0.5                 # our ship's chance of landing first at which the race is ours to run, no last resort
PACE_WINDOW = 10                     # turns the ship's own build pace is measured over
PACE_MIN = 5                         # ... at least this many before the measure counts


def shields_built(ship: Spaceship | None) -> int:
    """The shields in the ship's parts as its report counts them."""
    return sum(COST[p] * n for p, n in built(ship).items()) if ship is not None else 0


def measured_pace(history: "Sequence[tuple[int, int]]", turn: int) -> float | None:
    """Shields a turn the ship has actually grown by while the program ran (`history`: (turn, shields built) per
    turn it ran, up to `turn`): the mean of the last PACE_WINDOW - 1 turn-to-turn steps - None with fewer than
    PACE_MIN - 1 of them. The yards' nominal shields overstate the pace: a part takes a city's whole box, and the
    cities build other things too (the replay of b237's third seat: "ours could land in 1870" from twelve yards,
    nineteen structurals in twenty turns, a 29-year flight).

    Turns the program did not run (it waited on a faster rival, or a last resort stood) are no steps: the measure is
    what the program does when it runs, and it holds through them. Measured over the turns of a window instead, it
    lapsed a few turns into a last resort and the nominal pace took over - b684 s1 read "ours could land in 1978
    (nominal)" against 2000 measured the turn before, stood its last resort down, and began it again: four times
    in t436-455."""
    ran = [(t, s) for t, s in history if t <= turn]
    steps = [s1 - s0 for (t0, s0), (t1, s1) in zip(ran, ran[1:]) if t1 - t0 == 1][-(PACE_WINDOW - 1):]
    if len(steps) < PACE_MIN - 1:
        return None
    return max(0.0, sum(steps) / len(steps))


def flight_years(design: Design, ship: Spaceship | None) -> float:
    """How long the ship flies once the design is built: parts built beyond the design are mass all the same."""
    have = built(ship)
    mass = sum(MASS[p] * max(n, have[p]) for p, n in design.parts.items())
    return years_flown(mass, design.pairs, design.fusion)


def fusion_years(design: Design, ship: Spaceship | None) -> float:
    """The years Fusion Power takes off the design's flight: flown without it less flown with it (D11)."""
    return max(0.0, flight_years(replace(design, fusion=False), ship) - flight_years(replace(design, fusion=True), ship))


DESIGN_HOLD_TURNS = 1.0              # a design held gives way only to one landing this many turns sooner: the plan
                                     # turns its yards with the design, and each part dropped loses half its box


def fastest(ship: Spaceship | None, shields_per_turn: float, gold: int, cities: int,
            boxes: "Mapping[ImprovementKey, Sequence[int]] | None" = None,
            held: Design | None = None, yards: "Sequence[Yard] | None" = None,
            waits: "Mapping[ImprovementKey, float] | None" = None, fusion: bool = True) -> tuple[Design, float]:
    """The design that lands soonest from the ship as it stands and the parts in the yards' boxes, and the turns until
    it lands (a year a turn in flight) - the design `held` while none lands DESIGN_HOLD_TURNS sooner. b716 t334: a
    ship short of two components and two modules turned from three component pairs to two as its measured pace fell
    (the two components' 320 shields against 5.4 years' flight), its boxes not counted - Viroconium (129 shields in a
    component), Lugdunum (59) and Antium (44) dropped their parts and lost 105 shields. With the `yards` (and the
    parts' `waits`) the build is no sooner than their one-part-a-city schedule (remaining_turns)."""
    def turns(d: Design) -> float:
        return remaining_turns(d, ship, shields_per_turn, gold, cities, boxes, yards, waits) + flight_years(d, ship)
    best = min(((d, turns(d)) for d in designs(fusion)), key=lambda t: (t[1], t[0].shields))
    held = None if held is None else replace(held, fusion=fusion)
    if held is not None and held in DESIGNS and turns(held) - best[1] < DESIGN_HOLD_TURNS:
        return held, turns(held)
    return best


def boxed(yards: "Sequence[Yard]") -> dict[ImprovementKey, list[int]]:
    """The shields in the yards' boxes for each kind of part they are at work on."""
    out: dict[ImprovementKey, list[int]] = {}
    for y in yards:
        if (part := on_part(y)) is not None:
            out.setdefault(part, []).append(y.stored)
    return out


def in_time(design: Design, ship: Spaceship | None, shields_per_turn: float, gold: int, cities: int,
            years_per_turn: float, deadline: Deadline,
            boxes: "Mapping[ImprovementKey, Sequence[int]] | None" = None) -> bool:
    """Whether the design, from the ship as it stands, lands before the game ends."""
    return deadline.allows(remaining_turns(design, ship, shields_per_turn, gold, cities, boxes),
                           flight_years(design, ship), years_per_turn)


def paid_turns(left: "Mapping[ImprovementKey, int]", plan: "Mapping[Position, ImprovementKey]", yards: "Sequence[Yard]",
               gold: float, income: float) -> tuple[int, float]:
    """Turns until the parts `left` stand with each in the yard the `plan` gives it and the treasury buying what the
    yards are short of - `gold` now and `income` a turn, at PART_GOLD_PER_SHIELD - and the gold spent on them (H231). A
    part is as late as its own yard and the last part is the ship: a module 97 shields short in a yard of eleven a turn
    is nine turns however many yards stand free, and two with 80 gold a turn more. A part with no yard of its own is
    begun by the yard free soonest. PAID_LOOK turns at the most."""
    at = {y.city: y for y in yards}
    work: list[tuple[float, float, int]] = []            # (shields short, a turn, the turn it is begun) of each part
    free: list[tuple[int, int]] = []                    # (the turn a yard of the plan is done, its shields a turn)
    for part, n in left.items():
        mine = sorted((part_turns(at[c], part), -at[c].shields_per_turn, c) for c, p in plan.items() if p is part and c in at)
        for turns, _, c in mine[:max(0, n)]:
            whole = on_part(at[c]) is not None or on_wonder(at[c])
            box = at[c].stored if whole else int(at[c].stored * (1.0 - SWITCH_LOSS))
            work.append((float(max(0, COST[part] - box)), float(at[c].shields_per_turn), 0))
            free.append((turns, at[c].shields_per_turn))
    for part, n in left.items():
        for _ in range(max(0, n - sum(1 for c, p in plan.items() if p is part and c in at))):
            begun, rate = min(free, key=lambda f: (f[0], -f[1]), default=(PAID_LOOK, 0))
            if free:
                free.remove((begun, rate))
                free.append((begun + max(1, -(-COST[part] // max(1, rate))), rate))
            work.append((float(COST[part]), float(rate), begun))
    if not work:
        return 0, 0.0
    price = 0.0
    for turn in range(1, PAID_LOOK + 1):
        price = PART_GOLD_PER_SHIELD * sum(max(0.0, short - rate * max(0, turn - begun)) for short, rate, begun in work)
        if price <= gold + max(0.0, income) * turn:
            return turn, price
    return PAID_LOOK, price


PAID_LOOK = 60                       # turns ahead the ship's parts are reckoned as the treasury buys them (paid_turns)


def choose_design(shields_per_turn: float, gold: int, cities: int, fusion: bool = True) -> Design:
    """The design that arrives soonest, counted in turns: built, then flown a year a turn (`fusion`: with Fusion
    Power known). Of two that arrive together, the one with fewer shields."""
    return min(designs(fusion), key=lambda d: (build_turns(d, shields_per_turn, gold, cities) + d.flight_years, d.shields))


def built(ship: Spaceship | None) -> Counter[ImprovementKey]:
    if ship is None:
        return Counter()
    return Counter({STRUCTURAL: ship.structurals, COMPONENT: ship.propulsion + ship.fuel,
                    MODULE: ship.habitation + ship.life_support + ship.solar_panels})


def missing(design: Design, ship: Spaceship | None) -> Counter[ImprovementKey]:
    """The parts the design still needs beyond what the ship has, kind by kind: three propulsion components and no
    fuel are no pair, and still want two fuel components for a design of two pairs. (Each part finished is made the
    kind the ship has fewest of - the safe answer to the game's question.)"""
    s = ship
    components = (s.propulsion, s.fuel) if s else (0, 0)
    modules = (s.habitation, s.life_support, s.solar_panels) if s else (0, 0, 0)
    return +Counter({STRUCTURAL: design.structurals - (s.structurals if s else 0),
                     COMPONENT: sum(max(0, design.pairs - n) for n in components),
                     MODULE: sum(max(0, design.sets - n) for n in modules)})


def has_work(design: Design | None, ship: Spaceship | None, buildable: frozenset[ImprovementKey]) -> bool:
    """Whether a part the ship still needs can be built now (`buildable`: the part kinds a build list offers) - the
    turns the ship's pace is measured over (`measured_pace`). With the parts left all waiting on an advance the yards
    build nothing for the ship, and a turn so measured reads them at nothing: b718 s1 had all but the modules by
    t375, Superconductor 24 turns off, read "ours could land in 2167", waited on a rival - and with the plan empty
    the measure never came back. With no design yet, any part needs building."""
    needed = set(missing(design, ship)) if design is not None else set(PARTS)
    return bool(needed & buildable)


@dataclass(frozen=True)
class Yard:
    """A city that can build spaceship parts, as the allocation sees it."""
    city: Position
    shields_per_turn: int
    building: Buildable
    stored: int


def on_part(yard: Yard) -> ImprovementKey | None:
    """The kind of part the yard is at work on, if any."""
    key = yard.building.key if isinstance(yard.building, ImprovementType) else None
    return key if key in PARTS else None


def on_wonder(yard: Yard) -> bool:
    """Whether the yard is at work on a wonder: its box goes whole into a part, as a part's does (the game counts the
    parts with the wonders: production.build_category)."""
    return isinstance(yard.building, ImprovementType) and yard.building.is_wonder and on_part(yard) is None


def allocate(design: Design, ship: Spaceship | None, yards: Sequence[Yard],
             turn_worth: float = 0.0) -> dict[Position, ImprovementKey]:
    """Which city builds which missing part. A city at work on a missing part keeps it; the parts left over go, the
    dearest first, to the cities that make the most shields. Cities left without a part are not in the result.

    Where a turn of the race is worth something (`turn_worth`, Race.turn_worth) a part's yard is then kept by when it
    would finish, not by its box alone (`by_finish`): the part done last goes to a free city that finishes it
    REASSIGN_MARGIN turns sooner or more, where those turns outweigh the boxes the change loses."""
    left = missing(design, ship)
    out: dict[Position, ImprovementKey] = {}
    for y in sorted(yards, key=lambda y: (-y.stored, y.city)):
        part = y.building.key if isinstance(y.building, ImprovementType) else None
        if part is not None and part in PARTS and left[part] > 0:
            out[y.city] = part
            left[part] -= 1
    free = sorted((y for y in yards if y.city not in out), key=lambda y: (-y.shields_per_turn, y.city))
    order = [part for part in (MODULE, COMPONENT, STRUCTURAL) for _ in range(max(0, left[part]))]
    for y, part in zip(free, order):
        out[y.city] = part
    return by_finish(design, ship, yards, out, turn_worth) if turn_worth > 0.0 else out


SPARE_YARD_COST = 0.1                # shield equivalents a shield a turn of a spare yard costs: its own builds wait
                                     # while it works on a part
SWITCH_LOSS = 0.5                    # the share of a box lost when a city's build turns between a part and a unit or
                                     # an improvement: the game counts the parts with the wonders
                                     # (production.build_category; part to part or to a wonder loses nothing)


def part_turns(yard: Yard, part: ImprovementKey) -> int:
    """Turns the yard takes to finish the part: a part's or a wonder's box carried over whole, any other build's at
    half."""
    whole = on_part(yard) is not None or on_wonder(yard)
    stored = yard.stored if whole else int(yard.stored * (1.0 - SWITCH_LOSS))
    return max(1, -(-(COST[part] - stored) // max(1, yard.shields_per_turn)))


def switch_cost(yard: Yard) -> float:
    """What joining the yard to a part costs against leaving it as it is, in shields: a box of another kind loses
    SWITCH_LOSS on the turn; a yard already at work on a part loses as much when it is dropped - so a negative cost,
    the plan's hold on the yards it set going. b716 t318-322: Lugdunum turned to a module, then to Artillery, three
    times in five turns (40 shields lost), as the kind that bound the ship moved between the yards a war unsettled.
    A wonder's box goes to the part whole: the game loses nothing, and the wonder waits for those shields as the
    yard's own builds wait for the part's (SPARE_YARD_COST)."""
    if on_part(yard) is not None:
        return -SWITCH_LOSS * yard.stored
    return SPARE_YARD_COST * yard.stored if on_wonder(yard) else SWITCH_LOSS * yard.stored


def left_shields(design: Design, ship: Spaceship | None, boxed_elsewhere: int) -> int:
    """The shields the ship still wants: the design's missing parts at their cost, less what other yards have in
    boxes on parts already (each box counted up to its part's cost by the caller)."""
    return max(0, sum(COST[k] * n for k, n in missing(design, ship).items()) - boxed_elsewhere)


def turns_for(shields: float, shields_per_turn: int) -> int:
    """Turns a box `shields` short takes at `shields_per_turn` (at least one: a box completes at a turn's end)."""
    return max(1, math.ceil(max(0.0, shields) / max(1, shields_per_turn)))


@dataclass(frozen=True)
class PartOrGuard:
    """A yard in danger with its part in the box: what dropping the part for a defender costs the ship, against what
    the defender takes off the chance of losing the city - the city's own stake and its worth as the part's yard."""
    claim: float          # the part's share of the landing's worth: its cost over the shields the ship still wants
    part_worth: float     # what turning to the defender first costs: the box's shields lost and the part's delay
    guard_worth: float    # what the defender had now is worth: the chance of the fall it takes off, at the stake
    turns_here: int       # turns the part takes in this yard, kept
    elsewhere: float      # turns the soonest other yard would take to finish it (inf: no other yard can)
    rest: float = 0.0     # turns the rest of the ship takes without this part (inf: it cannot be done as planned)

    @property
    def keep(self) -> bool:
        return self.part_worth >= self.guard_worth


def part_or_guard(cost: int, stored: int, shields_per_turn: int, left: int, others: "Sequence[float]",
                  landing: float, turn_worth: float, guard_cost: int, drop: "Callable[[float], float]",
                  at_stake: float, rest: float = 0.0) -> PartOrGuard:
    """L1 (b935 s1 t385: Cremona's SS Module, 319 of 320 shields, the ship's last part, turned to a Mech. Inf. as the
    city came under attack - 159 shields lost, the ship a module short for 38 turns): a part in a yard in danger is
    priced against the defender the city would build instead, in the race's own terms.

    The part's claim is its share of the landing's worth (`landing`: Race.landing_worth), its cost over the shields
    the ship still wants (`left`, this part's whole cost included) - the last part claims the whole landing, so the
    nearer the ship is to complete the more each part is worth. Turned to a defender first, the yard loses
    SWITCH_LOSS of its box (that share of the claim) and the part comes later - the defender's turns, then the part
    again from what the switch left - unless another yard finishes it sooner (`others`: the turns each other yard
    able to build it would take, its own part first): each turn later at `turn_worth`, counted only past `rest`, the
    turns the rest of the ship takes without this part (its other yards, the advances its parts wait for): a part done
    before the ship's last moves no landing. The whole is at most the claim. b939 s1 t393: Arretium's SS Structural,
    55 of 80, one of 19 parts missing with the modules waiting on an advance ("a part shield 0.00"), kept at its whole
    claim for 12 turns' delay at the race's 344 a turn against a Mech. Inf. in an empty city at risk 98 % - taken the
    next turn.

    The defender is worth the chance of losing the city it takes off (`drop`, given the turns it would come later
    were the part kept: the part's turns and then its own) times what the fall costs: the city's `at_stake` and its
    worth as the yard - the box lost (its share of the claim) and the part rebuilt where the others can, each turn
    later at `turn_worth`, the whole claim where no other yard can build it. So the defender wins where the city
    would really fall without it, not where one is merely wanted: a near-full box of the ship's last part claims
    nearly the landing, and its yard is the only one that finishes it soon."""
    turns_here = turns_for(cost - stored, shields_per_turn)
    elsewhere = min(others, default=math.inf)
    claim = landing * cost / max(cost, left)
    half = int(stored * (1.0 - SWITCH_LOSS))
    guard_turns = turns_for(guard_cost - half, shields_per_turn)
    carried = max(0, half - guard_cost) * (1.0 - SWITCH_LOSS)        # what is left of the box, back to the part
    again = guard_turns + turns_for(cost - carried, shields_per_turn)
    bound = max(float(turns_here), rest)               # the landing waits for this part only past the rest of the ship
    delay = max(0.0, min(float(again), elsewhere) - bound)
    part_worth = min(claim, claim * (stored - half) / cost + turn_worth * delay)
    rebuilt = claim if math.isinf(elsewhere) else \
        min(claim, claim * stored / cost + turn_worth * max(0.0, elsewhere - bound))
    wait = turns_here + turns_for(guard_cost, shields_per_turn) - guard_turns
    guard_worth = drop(float(wait)) * (at_stake + rebuilt)
    return PartOrGuard(claim, part_worth, guard_worth, turns_here, elsewhere, rest)


def rest_turns(left: Counter[ImprovementKey], part: ImprovementKey, plan: Mapping[Position, ImprovementKey],
               yards: Sequence[Yard], waits: Mapping[ImprovementKey, float]) -> float:
    """The turns the rest of the ship takes without one `part` (part_or_guard's `rest`): the parts still missing
    but that one, each kind by the yards the plan gives it (`ship_done`), none sooner than the advance it waits for
    (`waits`, part_waits). Where the plan leaves a kind without enough yards the advances' wait alone - the least the
    rest can take, so the part's delay is never read as freer than it is."""
    rest = +Counter({k: n - (1 if k == part else 0) for k, n in left.items()})
    if not rest:
        return 0.0
    finish = {k: [max(t, math.ceil(waits.get(k, 0.0))) for t in ts]
              for k, ts in finishes(plan, {y.city: y for y in yards}).items()}
    done = ship_done(rest, finish)
    return done if not math.isinf(done) else max((waits.get(k, 0.0) for k in rest), default=0.0)


def ship_done(left: Counter[ImprovementKey], finish: dict[ImprovementKey, list[int]]) -> float:
    """The turn the last missing part is done: each kind by the yards at work on it, the n-th soonest for n missing."""
    done = 0.0
    for part, n in left.items():
        if n <= 0:
            continue
        times = sorted(finish.get(part, []))
        done = max(done, float(times[n - 1]) if len(times) >= n else math.inf)
    return done


REASSIGN_MARGIN = 2                  # turns sooner the whole ship must be done for a part's yard to give way to another:
                                     # the yards' paces move from turn to turn, and a part given away twice loses twice


def finishes(plan: Mapping[Position, ImprovementKey], by_city: Mapping[Position, Yard]) -> dict[ImprovementKey, list[int]]:
    """The turns each yard of the plan takes to finish its part, kind by kind (part_turns)."""
    out: dict[ImprovementKey, list[int]] = {}
    for at, part in plan.items():
        if at in by_city and part in PARTS:
            out.setdefault(part, []).append(part_turns(by_city[at], part))
    return out


def by_finish(design: Design, ship: Spaceship | None, yards: Sequence[Yard], plan: dict[Position, ImprovementKey],
              turn_worth: float) -> dict[Position, ImprovementKey]:
    """The plan with each part that binds the ship's completion in the free city that finishes it soonest, where the
    turns it brings the whole ship forward (REASSIGN_MARGIN at least) at `turn_worth` outweigh what the change costs:
    the box the new yard turns from (`switch_cost`), the half box the old one loses where it was at work on the part,
    and the yards' own builds delayed (SPARE_YARD_COST on the shields each spends on it). b751 (Prince, won t457):
    the last module stood 26 turns in Agrippina at ~11 shields a turn, kept for its box, while Rome and Cumae, which
    had just finished two modules in four turns from their wonders' boxes, went back to wonders."""
    left = missing(design, ship)
    by_city = {y.city: y for y in yards}
    out = dict(plan)
    for _ in range(len(yards)):
        now = ship_done(left, finishes(out, by_city))
        if math.isinf(now):
            break
        best: tuple[float, Position, Yard] | None = None
        for at, part in out.items():
            y = by_city.get(at)
            if y is None or part_turns(y, part) < now:
                continue                                 # done before the ship's last part: moves nothing
            dropped = SWITCH_LOSS * y.stored if on_part(y) is not None else 0.0
            for f in (f for f in yards if f.city not in out):
                trial = {**{k: v for k, v in out.items() if k != at}, f.city: part}
                then = ship_done(left, finishes(trial, by_city))
                if now - then < REASSIGN_MARGIN:
                    continue
                delay = SPARE_YARD_COST * (f.shields_per_turn * part_turns(f, part)
                                           - y.shields_per_turn * part_turns(y, part))
                gain = (now - then) * turn_worth - delay - switch_cost(f) - dropped
                if gain > 0.0 and (best is None or gain > best[0]):
                    best = (gain, at, f)
        if best is None:
            break
        _, at, f = best
        out[f.city] = out.pop(at)
    return out


def spread(design: Design, ship: Spaceship | None, yards: Sequence[Yard], plan: dict[Position, ImprovementKey],
           turn_worth: float) -> dict[Position, ImprovementKey]:
    """Spare yards on the parts that bind the ship's completion (beside `allocate`'s one yard a part): a yard the plan
    left free joins the kind of part done last where it would finish one sooner, for the turns it brings the ship
    forward at `turn_worth` against the delay to its own builds (SPARE_YARD_COST) and the box the change loses
    (`switch_cost`: a yard already at work on a part is held by the half its box would lose dropped) - the first done
    is the part, the others turn to their own builds. b687 s2 took ten turns for its last two structurals on one or
    two yards of 56 cities (a turn sooner worth ~5500), dropping Telloh, Nina and Salzburg with structurals begun."""
    left = missing(design, ship)
    if turn_worth <= 0.0 or not +left:
        return {}
    by_city = {y.city: y for y in yards}
    finish = finishes(plan, by_city)
    out: dict[Position, ImprovementKey] = {}
    free = [y for y in yards if y.city not in plan]
    while free:
        now = ship_done(left, finish)
        if math.isinf(now):
            break
        best: tuple[float, Yard, ImprovementKey, int] | None = None
        for y in free:
            for part in (p for p in PARTS if left[p] > 0):
                turns = part_turns(y, part)
                then = ship_done(left, {**finish, part: finish.get(part, []) + [turns]})
                gain = (now - then) * turn_worth - SPARE_YARD_COST * y.shields_per_turn * turns - switch_cost(y)
                if gain > 0.0 and (best is None or gain > best[0]):
                    best = (gain, y, part, turns)
        if best is None:
            break
        _, y, part, turns = best
        out[y.city] = part
        finish.setdefault(part, []).append(turns)
        free.remove(y)
    return out


def lands_first(ship: Spaceship | None, year: int, rival_arrival: int) -> bool:
    """Whether the ship as it stands, launched this year, lands before a rival's (the voyage goes a year a turn, and
    the report's flight time is rounded up to the year it ends in), with success enough to stake the game on."""
    if ship is None or not joined(ship) or ship.success < LAUNCH_NOW_SUCCESS or ship.flight_years <= 0:
        return False
    return year + math.ceil(ship.flight_years) < rival_arrival


def joined(ship: Spaceship) -> bool:
    """Whether the ship's frame holds together as far as the launch needs: the report marks its structurals with a
    star while one lies loose, but a structural built beyond the design lies loose for good, and the report's own
    hundred per cent says the ship flies (b237's Romans sat four turns on a finished ship marked "30*")."""
    return not ship.structure_incomplete or ship.success >= 100


def complete(design: Design | None, ship: Spaceship | None) -> bool:
    """Whether the ship has every part of the design, and its frame holds together (`joined`)."""
    return design is not None and ship is not None and not missing(design, ship) and joined(ship)


def value(part: ImprovementKey) -> float:
    """What a part is worth in shield equivalents: the same per shield for every part."""
    return PART_VALUE * COST[part]


def race_regained(p_ship: float, resort: float) -> bool:
    """Whether a last resort under way gives way to our own ship: the mirror of what begins one - a last resort is
    begun only while our ship is not the favourite (RACE_FAVOURITE) and the last resort's odds (`resort`) beat our
    ship's chance of landing first (`p_ship`) by CHOICE_MARGIN; it ends when either no longer holds by the same
    margin. Ended on the odds alone, a last resort of near-certain odds held against a ship nearly as certain to land
    first, which a fresh look would never have begun - and our ship stood still meanwhile (replay7b237's seat 1:
    ours 1891 against the Germans' 1909, a 98 % chance, berserk held turn after turn while ours slipped a year a
    turn)."""
    return p_ship >= RACE_FAVOURITE + CHOICE_MARGIN or p_ship > resort + CHOICE_MARGIN


LOST_CHANCE = 0.05                   # our ship's chance of landing before a launched rival's below which the race is lost


def race_lost(behind_years: float, lost_by: float, launched: bool, measured: bool) -> bool:
    """Whether the program waits on a rival's ship that lands `behind_years` before any of ours could: by the margin
    `lost_by` (the estimates noisy both ways) - or, its ship launched, its landing the game's own year, where only
    ours is in doubt and its chance of coming first is under LOST_CHANCE. b835 s1 t377-381: the French launched for
    1890, ours 1902-1907 (a chance of 2 % at the nominal pace, none at the measured one), and 25-29 yards held to
    their parts at a part's whole worth while the French took 13 cities - 12 years were short of the doubled margin."""
    if behind_years >= lost_by:
        return True
    return launched and first_chance(behind_years, 0.0, measured, 0.0) < LOST_CHANCE


def first_chance(ours: float, theirs: float, measured: bool, theirs_sigma: float | None = None,
                 ours_sigma: float | None = None) -> float:
    """The chance our ship lands before theirs, the two landings known to within SIGMA_* years each: the normal
    curve's share of the gap. Six years behind on nominal paces is a chance in four, not none - and a last resort
    of no better odds is no better choice. `theirs_sigma` (H47): the years either way theirs is known to, where it
    is read as a band (berserk.rival_band; 0 for a launched ship or the clock) - None: as well as ours.
    `ours_sigma`: the years either way ours is known to where it is no yards' estimate (a landing to come, before any
    city can build a part: Race.ours_sigma) - None: SIGMA_MEASURED or SIGMA_NOMINAL by `measured`."""
    if ours_sigma is None:
        ours_sigma = SIGMA_MEASURED if measured else SIGMA_NOMINAL
    sigma = math.sqrt(ours_sigma ** 2 + (ours_sigma if theirs_sigma is None else theirs_sigma) ** 2)
    return 0.5 * (1.0 + math.erf((theirs - ours) / (sigma * math.sqrt(2.0))))


PRIOR_BUILD_SIGMA = 15.0             # years either way a rival's landing is known to before its ship is seen: its build
                                     # and flight unseen (pass 110: 7 seats outraced, 5 by 8-35 years, by ships seen late)
FAR_SPREAD = 0.25                    # the share of the turns to our landing it is known to before the race opens (to_come_sigma:
                                     # the race's read and a gift's price): the parts' advances and the yards far ahead -
                                     # b845 s3 t348 read 1917 at the nominal 6 years and read 1898 once the race opened t356
PRIOR_PACE_SPREAD = 0.5              # ... and the share its research pace may differ from ours by, on the advances apart


def prior_landing(ours: float, ahead_by: int, research_turns: float, years_per_turn: float) -> tuple[float, float]:
    """A rival's landing before its ship is seen, and the years either way it is known to: the advances it stands
    ahead of us by (`ahead_by`: the Foreign Minister's count of its advances less ours; behind, negative) at our own
    pace (`research_turns` an advance: the only pace known), from our landing (`ours`: the parts' advances, the
    Program, the yards' build and the flight) - its build and flight taken as ours, within PRIOR_BUILD_SIGMA, and its
    pace within PRIOR_PACE_SPREAD on the advances apart. b652, b643 s1, b659 s1 read the race against the clock at
    "a turn sooner worth 0" until a rival's ship was seen, and were outraced."""
    apart = ahead_by * research_turns * calendar_rate(ours, years_per_turn)
    sigma = math.sqrt(PRIOR_BUILD_SIGMA ** 2 + (PRIOR_PACE_SPREAD * apart) ** 2)
    return ours - apart, sigma


REACH_PACE = 3.0                     # the pace, in the realm's own, at which the ship's advances must still come before the
                                     # game ends for the race to weigh on the science (`out_of_reach`)


def out_of_reach(missing: int, turns_per_advance: float, turns_left: int) -> bool:
    """Whether the advances a ship's parts still want (`missing`) cannot be had in the turns the game has left even at
    REACH_PACE times the pace they come at. The clock presses the race harder the nearer the end (bot.space_urgency), and
    a realm of 46 advances with 29 turns left (b194 s1 t391) priced a beaker half as high again for a ship it could never
    build. Over the bulk's seats with no more than 100 turns left a quarter stood so, and three of 93 had the advances
    in the end; further off the pace has time to turn, which is what the margin is for."""
    return missing * turns_per_advance > REACH_PACE * max(0, turns_left)


def first_of(arrival: float, sigma: float, before: "Sequence[tuple[float, float]]") -> float:
    """The chance a ship landing in `arrival` (known to `sigma` years either way) lands before every one of `before`
    (each a year and the years either way it is known to: ours, the game's end at 0, the other rivals'), taken as
    independent."""
    def ahead(year: float, spread: float) -> float:
        s = math.sqrt(sigma ** 2 + spread ** 2)
        if s <= 0.0:
            return 1.0 if arrival < year else 0.0
        return 0.5 * (1.0 + math.erf((year - arrival) / (s * math.sqrt(2.0))))
    return math.prod(ahead(year, spread) for year, spread in before)


def gift_race_worth(arrival: float, sigma: float, sooner_years: float, before: "Sequence[tuple[float, float]]",
                    stake: float) -> float:
    """What an advance on the way to a ship's part given (or traded) to a rival costs us in the space race: the chance
    it lands first - before ours, before the game's end and before the other rivals (`before`, first_of) - that its
    landing (`arrival`: the ship seen, or its prior from its advances, prior_landing) moved `sooner_years` earlier by
    the research saved adds, at the `stake` (a race lost is the game). Little where it stays behind ours, the clock or
    another rival, or lands first either way. b669 s3 gave the Chinese Space Flight at 192 at t309: the default priced
    the race by its urgency alone."""
    return stake * max(0.0, first_of(arrival - sooner_years, sigma, before) - first_of(arrival, sigma, before))


def clear_of(arrival: float, sooner: "Sequence[tuple[float, float | None]]") -> float:
    """The chance a rival's ship landing in `arrival` is the first to land of it and the sooner rivals' that no last
    resort of ours can stop (`sooner`: each one's year and the years either way it is known to): what a last resort
    against this rival is worth of its odds - stopping it wins nothing where another lands before it."""
    return math.prod(first_chance(arrival, year, False, sigma) for year, sigma in sooner)


def switch_pays(current_odds: float, current: tuple[float, float | None], new_odds: float,
                new: tuple[float, float | None]) -> tuple[bool, float, float]:
    """Whether a last resort under way turns to another rival's ship estimated to land sooner, priced as a begin is:
    each resort is worth its odds times the chance its ship is the first of the two to land (`clear_of`: the
    estimates are bands, (year, years either way)), and the new one must beat the current by CHOICE_MARGIN. Taking
    any new resort that would go, b659 s2 turned from the Greeks (1973) to the Romans (1978) and back on medians five
    years apart, a force of 24 at Beijing's 48 % dropped for one at 0 % two turns later. Returns (turn, the current's
    worth, the new one's)."""
    held = current_odds * clear_of(current[0], [new])
    turned = new_odds * clear_of(new[0], [current])
    return turned > held + CHOICE_MARGIN, held, turned


# the turns after the race opens (the Apollo Program) a rival's ship is launched, and the least from now while none has
# begun one (the Spaceships screen lists every people's once begun), are its ruler's kind's (opponents.FIGURES
# launch_turns, build_turns: the AI's 14.5 and 7, pass 193 - 7-22 turns after our first part, b629-b743) ...
UNSEEN_LAUNCH_SPREAD = 7.5           # ... the launch known to this many turns either way
UNSEEN_FLIGHT_YEARS = 14.0           # ... and its flight, ~14 years (a year a turn once a ship is launched)


def unseen_landing(opened: int, turn: int, year: int, years_per_turn: float,
                   ruler: Figures = FIGURES[Opponent.AI]) -> tuple[float, float]:
    """The landing of a rival not yet seen racing, and the years either way it is known to, where no rival's ship is
    on the Spaceships screen and no embassy shows a rival's advances (prior_landing): what the AI is measured to do
    once the race opens (`opened`, the turn the Apollo Program stood; this turn where it does not yet) - launch
    the ruler's launch_turns later, never sooner than its build_turns from now while none has begun, and fly
    UNSEEN_FLIGHT_YEARS. b751 (Prince, won t457) read "ours 1948 against 2020 (the clock), a turn sooner worth 0":
    no spare yard joined its last module and none was bought, 26 turns on one yard - and the AI's ships in b629-b743
    landed 21-36 turns after ours began."""
    # the AI's clock measured mostly where it builds at the rules' cost (Prince, King); at the high levels it builds
    # below it (opponents.AI_BUILD_SHARE, `build_share`), its parts the sooner
    launch = max(opened + ruler.launch_turns * ruler.build_share, turn + ruler.build_turns * ruler.build_share)
    at = years_after(year, launch - turn, years_per_turn)
    return at + UNSEEN_FLIGHT_YEARS, UNSEEN_LAUNCH_SPREAD * calendar_rate(at, years_per_turn)


RACE_LEAD = 6                        # advances before Space Flight (itself included) from which the race is read
RACE_LEAD_LINE = 10                  # ... turns between its lines ("race lead")
YARDS_TO_COME = 8                    # the realm's best producers without a Factory, where one adds most to the yards to come
FACTORY_GAIN = 1.25                  # ... the shields a Factory makes of one (a city builds parts with none: b845 s3 built
                                     # them in 33 cities, none with a Factory)


def clock_landing(year: int, deadline: Deadline, years_per_turn: float) -> float:
    """The landing the game's end sets, as a rival's year: a ship landing after the last turn or after A.D. 2020
    wins nothing. Late in the game, where every race is run, the calendar goes a year a turn and both limits are
    the same year; before, the turns' bound is loose (a flight goes a year a turn whatever the calendar did)."""
    return year + min(float(deadline.years), years_after(year, deadline.turns, years_per_turn) - year)


WIN_TURN_SHARE = 0.005              # the share of the landing's worth a turn sooner is worth at least (Race.turn_worth)


@dataclass(frozen=True)
class Race:
    """An open space race as the Spaceships screen shows it (H43): the year our ship would land and the year the
    first rival's would, how well they are known, and what binds ours - the advances its parts still wait for, or
    the shields (and gold) that build them. With no rival's ship seen, the clock is the rival (`clock_landing`): the
    race is open to us from the Apollo Program and the chance at stake is of landing before the game ends (b619:
    78 cities, every advance, the Apollo Program at t455 and no Factory anywhere by the turn limit at t520 - no part
    was ever buildable, and no race was read because no rival's ship was)."""
    ours: float                   # the year our ship would land (bot.our_arrival)
    theirs: float                 # the year the first rival's would (launched, or expected from its parts), or the clock's
    measured: bool                # our pace measured (SIGMA_MEASURED), else nominal
    years_per_turn: float
    stake: float                  # what landing first is worth: the whole ship at PART_VALUE, shield equivalents
    research_bound: bool          # the parts still missing wait for advances: beakers move the landing
    turns_left: float             # turns to our landing, over which a work's race worth counts
    counted_shields: float = 0.0  # the shields a turn `ours` counts on where no city can build a part yet: the
                                  # every city's (arrival_to_come); 0 with yards
    theirs_sigma: float | None = None   # H47: years either way theirs is known to (first_chance); None: as ours
    program_wait: float = 0.0     # turns the Apollo Program's own build adds to our landing beyond the advances' wait
                                  # (bot.observe_race): what buying it brings forward, at most
    clock: float | None = None    # where `theirs` is a rival's prior (no ship seen, prior_landing): the game's end, which
                                  # alone decides whether the Program opens a race (gate_opens) - a guess closes nothing
    ours_sigma: float | None = None     # years either way `ours` is known to where no yards' estimate (a landing to
                                        # come: to_come_sigma); None: SIGMA_MEASURED or SIGMA_NOMINAL by `measured`
    fusion_years: float = 0.0     # the years Fusion Power would take off our ship's flight while we lack it (0 once known)
    to_launch: float = 0.0        # turns to our launch: an advance learned later flies nothing of ours

    def ours_spread(self) -> float:
        """The years either way our landing is known to."""
        if self.ours_sigma is not None:
            return self.ours_sigma
        return SIGMA_MEASURED if self.measured else SIGMA_NOMINAL

    def turn_worth(self) -> float:
        """What moving our landing a turn earlier is worth: the chance of landing first it adds, at the stake - and
        never less than WIN_TURN_SHARE of the landing's worth: a win a turn sooner is worth having in itself (the
        user: "the finest thing in Civilization is to win on as low a turn as possible"), whether a rival is seen or
        the race reads as settled."""
        sooner = first_chance(self.ours - self.years_per_turn, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma)
        chance = self.stake * max(0.0, sooner - first_chance(self.ours, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma))
        return max(chance, WIN_TURN_SHARE * self.landing_worth())

    def landing_worth(self) -> float:
        """What the landing as estimated is worth: the chance of landing first (or before the game ends), at the
        stake."""
        return self.stake * first_chance(self.ours, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma)

    def program_worth(self, turns: float) -> float:
        """What the Apollo Program standing `turns` turns sooner (bought) is worth: the landing it brings forward by
        that much of the Program's own wait (program_wait: nothing while the advances bind), at the stake - a purchase
        valued like a part's, by the landing (b640 s2: Ashur at 15 shields a turn, 62 turns left, the Program 7 turns
        with the caravans' help)."""
        sooner = min(max(0.0, turns), self.program_wait)
        if sooner <= 0.0:
            return 0.0
        return self.stake * max(0.0, first_chance(self.ours - sooner * self.years_per_turn, self.theirs, self.measured,
                                                  self.theirs_sigma, self.ours_sigma)
                                - first_chance(self.ours, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma))

    def yard_worth(self, shields: float) -> float:
        """What a Factory in a city of `shields` a turn is worth to the yards to come where no city can build a part
        yet (counted_shields): the share of the shields the landing counts on that it adds (a quarter of the city's:
        every city builds parts once the race is open, a Factory or none), of the landing's worth - the yards' whole
        worth spread over their shields, not the turn each one moves the landing (nothing while the landing is well
        before the clock). 0 where yards exist (a Factory more is then a part shield more a turn: shield_worth)."""
        if self.counted_shields <= 0.0:
            return 0.0
        return self.landing_worth() * min(1.0, (FACTORY_GAIN - 1.0) * shields / self.counted_shields)

    def rival_gain_worth(self, arrival: float, turns: float) -> float:
        """What a rival's landing (`arrival`, its year) moved `turns` earlier costs us: the chance of landing first it
        takes from us, at the stake - nothing while the rival stays behind the first rival's landing, little for one
        far behind or far ahead of ours (first_chance's tails). H43's former price of an advance given a rival in the
        race (now space.gift_race_worth, b614: 8 advances to the Spanish in a cease-fire, who then landed first)."""
        sooner = min(self.theirs, arrival - turns * self.years_per_turn)
        return self.stake * max(0.0, first_chance(self.ours, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma)
                                - first_chance(self.ours, sooner, self.measured, self.theirs_sigma, self.ours_sigma))

    def sooner_worth(self, years: float) -> float:
        """What landing `years` sooner is worth: the chance of landing first it adds, at the stake - and never less
        than a turn sooner's floor for each turn of it (turn_worth)."""
        if years <= 0.0:
            return 0.0
        sooner = first_chance(self.ours - years, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma)
        chance = self.stake * max(0.0, sooner - first_chance(self.ours, self.theirs, self.measured, self.theirs_sigma, self.ours_sigma))
        return max(chance, WIN_TURN_SHARE * self.landing_worth() * years / max(1.0, self.years_per_turn))

    def moved_worth(self, years: float) -> float:
        """What our landing moved `years` sooner is worth (`sooner_worth`), and moved later (negative), what it costs: the
        same years won back from there."""
        return self.sooner_worth(years) if years >= 0.0 else -replace(self, ours=self.ours - years).sooner_worth(-years)

    def fusion_worth(self, learn_turns: float) -> float:
        """What Fusion Power learned in `learn_turns` is worth to the race: the years it takes off our flight
        (`fusion_years`, the flight's quarter) at the landing they move - where it is learned before our launch, nothing
        after (D11: d8l6 s1 had it on offer from t405, took Guerrilla Warfare, Recycling, Labor Union and Combined Arms,
        launched t425 without it for 1995 - its 21.0 years 15.7 with it - and the Babylonians landed in 1994)."""
        if self.fusion_years <= 0.0 or learn_turns > self.to_launch:
            return 0.0
        return self.sooner_worth(self.fusion_years)

    def beaker_worth(self, beakers_per_turn: float) -> float:
        """What a beaker a turn more is worth while the advances bind: the advances are a share nearer by the share
        the beakers grow by, so a beaker moves the landing 1/beakers of a turn each turn (0 once the parts are
        known)."""
        return self.turn_worth() / max(1.0, beakers_per_turn) if self.research_bound else 0.0

    def shield_worth(self, yard_shields: float, net_gold: float) -> float:
        """What a shield a turn more in the yards is worth while building binds: the parts' shields come from the
        yards (or the yards counted on, where none can build a part yet) and the gold the treasury takes in
        (PART_GOLD_PER_SHIELD), and a shield more moves the landing by its share of them (0 while the advances
        bind)."""
        capacity = max(1.0, max(yard_shields, self.counted_shields) + max(0.0, net_gold) / PART_GOLD_PER_SHIELD)
        return 0.0 if self.research_bound else self.turn_worth() / capacity

    def gold_worth(self, yard_shields: float, net_gold: float) -> float:
        """A gold a turn more, as the part shields it buys (shield_worth)."""
        return self.shield_worth(yard_shields, net_gold) / PART_GOLD_PER_SHIELD


def whole_parts_turns(design: Design, shields: "Sequence[float]", gold: int,
                      waits: "Mapping[ImprovementKey, float] | None" = None) -> float:
    """Turns to build the design from nothing, each part whole in one city (`shields`: each city's a turn) - the
    treasury buying the dearest parts it covers, a turn each once its wait is over, the rest the dearest first to
    the city that would finish it soonest, none begun before its wait (`waits`, turns: its advances and the
    Program) - schedule_turns' rule with empty boxes. inf with parts left and no city."""
    waits = waits or {}
    budget, done, rest = gold / PART_GOLD_PER_SHIELD, 1.0, []
    for p in sorted((p for p, n in design.parts.items() for _ in range(n)), key=lambda p: (-COST[p], p)):
        if COST[p] <= budget:
            budget -= COST[p]
            done = max(done, waits.get(p, 0.0) + 1.0)
        else:
            rest.append(p)
    if rest and not shields:
        return math.inf
    free = [0.0] * len(shields)
    for p in rest:
        end, at = min((max(free[i], waits.get(p, 0.0)) + max(1, math.ceil(COST[p] / max(1.0, s))), i)
                      for i, s in enumerate(shields))
        free[at] = end
        done = max(done, end)
    return done


def arrival_to_come(wait_turns: float, shields: "Sequence[float]", gold: int, year: int,
                    years_per_turn: float, yards: "Sequence[float]" = (),
                    waits: "Mapping[ImprovementKey, float] | None" = None,
                    fusion: bool = True) -> tuple[Design, int, float]:
    """Where no city can build a part yet: the design, the year it would land and the shields a turn counted on -
    each part begun once its advances are known (`waits`, turns; none given: every part at `wait_turns`) and the
    Apollo Program stands (`wait_turns`), built by every city (`yards`, those with a Factory, and the rest,
    `shields`: once the race opens every city builds parts, a Factory or none), each part whole in one city
    (whole_parts_turns), less what the treasury buys, then flown - the structurals begun while the modules' advances
    are still researched.
    b845 s3 (King, 33 cities without a Factory) counted the 8 best with a Factory to come (~80 shields a turn) and
    read 1917 at t348, "8 yards to come, each worth 0" against an unseen rival's 1876; once the race opened t356 its
    33 cities read 1898. b841 (Prince, 75 cities) read its landing 50 turns late the same way."""
    every = list(yards) + list(shields)
    per_turn = sum(every)
    design = choose_design(per_turn, gold, len(every), fusion)
    start = {p: max(wait_turns, (waits or {}).get(p, 0.0)) for p in PARTS}
    pooled = min(start.values()) + build_turns(design, per_turn, gold, len(every))
    turns = max(pooled, whole_parts_turns(design, every, gold, start) if every else 0.0)
    return design, round(years_after(year, turns, years_per_turn) + design.flight_years), per_turn


def to_come_sigma(turns: float) -> float:
    """The years either way a landing to come (arrival_to_come) is known to, `turns` (in years) from now: the nominal
    pace's, and FAR_SPREAD of the way - the advances, the Program and the yards far ahead. The same band a gift's
    price reads it with (bot._gift_race_frame)."""
    return math.hypot(SIGMA_NOMINAL, FAR_SPREAD * max(0.0, turns))


def gate_opens(race: "Race | None", program_cost: float) -> bool:
    """Whether the Apollo Program is worth taking the best producer for, as the first part of the ship at
    PART_VALUE a shield: the landing it opens (the race read against the clock or the first rival, with the
    Program's own build in `arrival_to_come`) must be worth the Program's shields at that price. b634 gave it to
    Palmyra (9 shields a turn, 62 turns left) and b646 to Nicomedia (6, 117 left): 66-100 turns for the Program
    alone, a ship after it landing after the game's end, and the city's every shield to the end on a race already
    lost. True where no race is read (before the clock counts, the game's view unread); with yards (counted
    shields 0) the Program already stands and the gate is past."""
    if race is None or race.counted_shields <= 0.0:
        return True
    if race.clock is not None:
        return race.stake * first_chance(race.ours, race.clock, race.measured, 0.0, race.ours_sigma) >= PART_VALUE * program_cost
    return race.landing_worth() >= PART_VALUE * program_cost


def race_stake(design: Design) -> float:
    """What landing first is worth: the whole ship at PART_VALUE (the same worth a part is built for)."""
    return PART_VALUE * design.shields
