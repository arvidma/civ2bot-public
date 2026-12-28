"""ExpansionBot – a more active rule bot: founds several cities, steers the builds, explores with Go To.

Still not a strong player; the purpose is to stress the API in long runs (many cities and units, Go To over
several turns, build lists, more kinds of events) and to show how the domains are used together:

  * settlers look for a spot at least three moves from the nearest city (Go To there, then Build New City);
    when the realm is large enough they are automated (Automate Settler)
  * a city without a defender builds a defender, otherwise settlers until the realm is large enough
  * the first military unit in a city fortifies, the rest explore towards the nearest unknown land
"""
from __future__ import annotations

from typing import Callable

from ..botkit import BotTopic
from ..client import Civ2Error
from ..plans import PlanRejected
from ..player import Player
from ..production import BuildOption
from ..rulebook import Buildable, Domain, ImprovementType, UnitRole, UnitType
from ..units import ActiveUnit, UnitAction
from ..world import City, Direction, Position, Terrain, Unit, World
from .simple import SimpleBot

CIVILIAN_ROLES = frozenset({UnitRole.SETTLE, UnitRole.TRADE, UnitRole.DIPLOMACY})
GOOD_GROUND = (Terrain.GRASSLAND, Terrain.PLAINS, Terrain.HILLS)


def is_civilian(kind: UnitType) -> bool:
    return kind.role in CIVILIAN_ROLES


def best_defender(options: tuple[BuildOption, ...]) -> Buildable | None:
    """The ground unit of the build list that defends best (the rules' defenders first)."""
    ground = [o.item for o in options if isinstance(o.item, UnitType) and o.item.domain is Domain.GROUND
              and not is_civilian(o.item) and o.item.defense > 0]
    return max(ground, key=lambda u: (u.role is UnitRole.DEFEND, u.defense, -u.cost), default=None)


def cheapest_settler(options: tuple[BuildOption, ...]) -> Buildable | None:
    return min((o.item for o in options if isinstance(o.item, UnitType) and o.item.role is UnitRole.SETTLE),
               key=lambda u: u.cost, default=None)


Chooser = Callable[[tuple[BuildOption, ...]], "Buildable | None"]


def cheapest_building(options: tuple[BuildOption, ...]) -> Buildable | None:
    """An improvement that stays in the city: the cheapest on the list, wonders aside."""
    return min((o.item for o in options if isinstance(o.item, ImprovementType) and not o.item.is_wonder
                and o.item.cost > 0), key=lambda i: i.cost, default=None)


class ExpansionBot(SimpleBot):
    def __init__(self, player: Player, name: str = "bot", seed: int | None = None, max_cities: int = 8):
        super().__init__(player, name, seed)
        self.max_cities = max_cities
        self._unreachable: set[Position] = set()
        self._failures: dict[int, int] = {}
        self._founding: dict[int, Position] = {}               # where each settler was last ordered to found a city

    # --- cities ------------------------------------------------------------------
    def govern(self, world: World) -> None:
        """At the start of each turn: make sure every city builds something sensible."""
        for city in world.cities:
            wanted = self._wanted(city, world)
            if wanted is None or wanted[0](city.building):
                continue
            choose = wanted[1]

            def change(city: City = city, choose: Chooser = choose) -> "Buildable | None":
                plan = self.p.production.plan(city)
                item = choose(plan.production.options)
                if item is not None:
                    self.p.production.commit(plan.change(item))
                return item
            try:
                # the turn's notices (OURTURNTOMOVE) come up while the cities are governed: answered, then asked
                # again (b701 s3 left its builds unchanged 56 times in 190 turns so)
                item = self.after_pending(change)
                if item is not None:
                    self.log.info(BotTopic.CITIES, f"{city.name}: builds {item} instead of {city.building}")
            except Civ2Error as e:
                self.log.warning(BotTopic.CITIES, f"{city.name}: could not change the build ({e})", error=e)

    def _wanted(self, city: City, world: World) -> "tuple[Callable[[Buildable], bool], Chooser] | None":
        """What the city should build: (whether its build already is such a thing, how to pick one from the list),
        or None to leave it be."""
        def defends(b: Buildable) -> bool:
            return isinstance(b, UnitType) and b.domain is Domain.GROUND and not is_civilian(b) and b.defense > 0

        def settles(b: Buildable) -> bool:
            return isinstance(b, UnitType) and b.role is UnitRole.SETTLE

        guarded = any(not is_civilian(u.kind) for u in world.units_at(city.position))
        if not guarded:
            return defends, best_defender
        if len(world.cities) < self.max_cities and city.size >= 2:
            return settles, cheapest_settler
        if settles(city.building):                    # the realm is large enough: build something that stays in the city
            return (lambda b: isinstance(b, ImprovementType) or defends(b)), \
                (lambda options: cheapest_building(options) or best_defender(options))
        return None

    # --- units ---------------------------------------------------------------------
    def on_turn_start(self) -> None:
        self.govern(self.p.world.survey())

    def command(self, active: ActiveUnit, world: World) -> None:
        u = active.unit
        tile = world.map.get(u.position)
        if tile is not None and not tile.terrain.is_land:
            # ships and passengers: nothing for them yet
            self._order(active, UnitAction.SLEEP, UnitAction.FORTIFY, UnitAction.SKIP_TURN)
        elif u.kind.role is UnitRole.SETTLE:
            self._settle(active, world)
        elif is_civilian(u.kind):
            self._order(active, UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN)
        elif self._should_guard(u, world):
            self._order(active, UnitAction.FORTIFY, UnitAction.SKIP_TURN)
        else:
            self._explore(active, world)

    def _order(self, active: ActiveUnit, *orders: UnitAction) -> None:
        order = next((o for o in orders + (UnitAction.SKIP_TURN,) if active.can(o)), None)
        if order is None:                                  # the menu changed meanwhile (a question appeared, the turn ended): read again
            return
        self.log.debug(BotTopic.UNITS, f"{active.unit.kind} #{active.unit.id} {active.unit.position}: {active.label_of(order)}")
        self.p.units.commit(self.p.units.plan().order(order))

    def _go(self, active: ActiveUnit, world: World, target: Position | None, why: str) -> None:
        """Go To towards the target; a target the game refuses (another continent, blocked) is not tried again."""
        u = active.unit
        if target is not None:
            try:
                r = self.p.units.commit(self.p.units.plan().go_to(target))
            except PlanRejected as e:
                r, reason = None, str(e)
            if r is not None and r.complete:
                self.log.info(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: Go To {target} ({why})")
                self._failures.pop(u.id, None)
                return
            self._unreachable.add(target)
            self.log.warning(BotTopic.UNITS, f"{u.kind} #{u.id}: Go To {target} failed ({r.reason if r is not None else reason})")
        self._failures[u.id] = self._failures.get(u.id, 0) + 1
        now = self.p.units.active()
        if now is None or now.unit.id != u.id:
            return
        if self._failures[u.id] > 3:                       # no way to where we wanted: be useful on the spot instead
            self._order(now, UnitAction.AUTOMATE, UnitAction.FORTIFY, UnitAction.SLEEP)
            return
        land = [d for d, t in world.map.neighbours(u.position).items() if t.terrain.is_land]
        step = self.rng.choice(land or list(Direction))
        self.log.debug(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: moves {step.name}")
        self.p.units.commit(self.p.units.plan().move(step))

    def _settle(self, active: ActiveUnit, world: World) -> None:
        u = active.unit
        if len(world.cities) >= self.max_cities:
            self._order(active, UnitAction.AUTOMATE, UnitAction.FORTIFY)
            return
        if self._founding.get(u.id) == u.position:             # ordered here before and still standing: the order gave nothing,
            self._order(active, UnitAction.AUTOMATE, UnitAction.FORTIFY)     # as when the world holds the game's 255 cities
            return
        if active.can(UnitAction.FOUND_CITY) and self._is_site(u.position, world):
            self._founding[u.id] = u.position
            self.log.info(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: Build New City")
            self.p.units.commit(self.p.units.plan().order(UnitAction.FOUND_CITY))
            return
        sites = [t.position for t in world.map.tiles.values()
                 if t.terrain in GOOD_GROUND and t.position not in self._unreachable and t.position != u.position
                 and world.map.distance(u.position, t.position) <= 10 and self._is_site(t.position, world)]
        self._go(active, world, min(sites, key=lambda s: (world.map.distance(u.position, s), s), default=None), "new city")

    @staticmethod
    def _is_site(position: Position, world: World) -> bool:
        taken = [c.position for c in world.cities] + [c.position for c in world.known_cities]
        return all(world.map.distance(position, c) >= 3 for c in taken)

    @staticmethod
    def _should_guard(u: Unit, world: World) -> bool:
        """True for the first military unit in a city (lowest number): it stays and fortifies."""
        if not any(c.position == u.position for c in world.cities):
            return False
        soldiers = [o for o in world.units_at(u.position) if not is_civilian(o.kind)]
        return u.id == min(o.id for o in soldiers)

    def _explore(self, active: ActiveUnit, world: World) -> None:
        u = active.unit
        frontier = [t.position for t in world.map.tiles.values()
                    if t.terrain.is_land and t.position not in self._unreachable and t.position != u.position
                    and world.map.distance(u.position, t.position) <= 12
                    and any(world.map.get(n) is None for n in world.map.adjacent(t.position))]
        self._go(active, world, min(frontier, key=lambda s: (world.map.distance(u.position, s), s), default=None),
                 "exploring")
