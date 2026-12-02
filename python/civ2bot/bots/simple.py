"""SimpleBot – the smallest bot that plays complete turns: an example of `BotBase` and of the domain API.

The purpose is to show and test the API, not to play well:
  * settlers found a city if the spot is free, otherwise they wander a bit over land
  * other units fortify (or skip the turn)
  * new cities get to work the land that yields the most food+shields+trade (measured with cities.survey)
  * questions get BotBase's safe answers, and otherwise the default option and the first button

Everything else - the loop, the memory, the questions every bot meets - is BotBase's (botkit.py).
"""
from __future__ import annotations

import random

from ..botkit import BotBase, BotTopic
from ..player import Player
from ..rulebook import UnitRole
from ..units import ActiveUnit, UnitAction
from ..world import Direction, Position, World



class SimpleBot(BotBase[BotTopic]):
    def __init__(self, player: Player, name: str = "bot", seed: int | None = None):
        super().__init__(player, name, BotTopic)
        self.rng = random.Random(seed)
        self._attempts: dict[int, int] = {}
        self._arranged: set[Position] = set()

    def on_unit(self, active: ActiveUnit) -> None:
        self.command(active, self.p.world.survey())

    def command(self, active: ActiveUnit, world: World) -> None:
        u = active.unit
        attempts = self._attempts.get(u.id, 0)
        if u.kind.role is UnitRole.SETTLE and active.can(UnitAction.FOUND_CITY) and attempts < 3:
            self._attempts[u.id] = attempts + 1
            if all(world.map.distance(u.position, c.position) > 3 for c in world.cities):
                self.log.info(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: Build New City", unit=u.id)
                self.p.units.commit(self.p.units.plan().order(UnitAction.FOUND_CITY))
                return
            land = [d for d, t in world.map.neighbours(u.position).items() if t.terrain.is_land]
            step = self.rng.choice(land or list(Direction))
            self.log.debug(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: moves {step.name}", unit=u.id)
            self.p.units.commit(self.p.units.plan().move(step))
            return
        self._attempts.pop(u.id, None)
        order = next((o for o in (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN) if active.can(o)), None)
        if order is None:                                  # the menu changed meanwhile: the main loop reads the state again
            return
        self.log.debug(BotTopic.UNITS, f"{u.kind} #{u.id} {u.position}: {order}", unit=u.id)
        self.p.units.commit(self.p.units.plan().order(order))

    def on_city_screen(self) -> None:
        screen = self.p.city_screen()
        name = screen.city.name if screen and screen.city else None
        at = Position(screen.city.x, screen.city.y) if screen and screen.city else None
        if at is not None and at not in self._arranged:
            self._arranged.add(at)                         # a city is known by its tile (world.CityRef)
            city = self.p.cities.inspect(at)
            yields = self.p.cities.survey(at)
            if yields and city.worked_tiles:
                best = max(yields, key=lambda o: (yields[o].food + yields[o].shields + yields[o].trade, yields[o].food))
                current = city.worked_tiles[0].offset
                if best != current and best not in city.arrangement.worked:
                    out = self.p.cities.commit(city.plan().move(current, best))
                    self.log.info(BotTopic.CITIES, f"{name}: worker {current} → {best} {out.delta}")
        self.log.debug(BotTopic.CITIES, f"city window {name} → close")
        self.p.turn.close_city()

    def on_end_of_turn(self) -> None:
        self._attempts.clear()
        self.log.info(BotTopic.TURN, "end of turn")
