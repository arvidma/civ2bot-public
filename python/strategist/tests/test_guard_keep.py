"""One price for a guard (passes 360 / 361): what its keep comes to is charged to the one a yard builds as it is saved by
the one broken up. More than a quarter of the guards a republic's and a democracy's yards were set to (b150-b186) were worth
less than breaking them up gives as they come out, and a threatened city's extra guard went for less than another like it
was asked for."""

from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from strategist import broker, defence
from strategist.bot import StrategistBot
from strategist.broker import guard_keep, guard_offers, guard_refused
from strategist.operations import (GuardInside, Needs, Task, TaskKind, allocate, break_up, break_ups, full_homes,
                                   keep_worth)
from strategist.strategy import GrandStrategy, Posture
from strategist.value import Weights, annuity
from civ2bot.dev.rules_fixture import T
from civ2bot.rulebook import Ability
from civ2bot.world import City, Government, Position, UnitOrders
from tests.test_strategist import KNOWLEDGE, belief, unit, world

ROME = City("Rome", Position(20, 20), 3, T("Warriors"), 0, 3)
W = Weights()


def standing(stake: float, guards: "tuple[float, ...]" = (2.0,), at: Position = ROME.position) -> defence.Standing:
    return defence.Standing("Rome", at, guards[0] if guards else 0.0, 0.0, 1.0, 0.2, stake, 1.0, False, guards=guards)


class KeepWorthTest(unittest.TestCase):
    def test_the_keep_is_not_counted_past_the_games_end(self) -> None:
        self.assertAlmostEqual(keep_worth(1.0, W), annuity(1.0, W.discount))
        self.assertAlmostEqual(keep_worth(1.0, replace(W, turns_left=5.0)), annuity(1.0, W.discount, horizon=5))

    def test_a_city_pays_for_one_more_unit_once_its_free_support_is_taken_up(self) -> None:
        units = [replace(unit(i, "Phalanx", 20, 20), home_city=ROME.position) for i in (1, 2, 3)]
        b = belief(world(units=units, cities=[ROME]))

        def pays(n: int, government: "Government | None") -> bool:
            return ROME.position in full_homes(b.world.units[:n], b.world.cities, government, b.role)
        self.assertTrue(pays(3, Government.MONARCHY))            # three free: the fourth costs a shield
        self.assertFalse(pays(2, Government.MONARCHY))
        self.assertTrue(pays(0, Government.DEMOCRACY))           # none free
        self.assertFalse(pays(3, Government.FUNDAMENTALISM))     # ten free
        self.assertFalse(pays(3, None))


class GuardOffersTest(unittest.TestCase):
    phalanx = next(s for k, s in KNOWLEDGE.units.items() if k.name == "Phalanx")
    needs = Needs({ROME.position: 1}, 0, 0, 0, full_homes=frozenset({ROME.position}))
    guard = replace(unit(1, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=ROME.position)

    def offer(self, stake: float, needs: "Needs | None" = None, guards: "tuple[float, ...]" = (2.0,),
              city: City = ROME, government: Government = Government.REPUBLIC) -> broker.GuardOffer:
        b = replace(belief(world(units=[self.guard], cities=[city])), government=government)
        out = guard_offers(city, b, W, needs or self.needs, {self.phalanx.kind: self.phalanx},
                           {ROME.position: standing(stake, guards)})
        self.assertEqual(len(out), 1)
        return out[0]

    def stake_for(self, worth: float) -> float:
        """The stake at which one more Phalanx in Rome is worth `worth`."""
        return worth / self.offer(1.0).worth

    def test_a_guard_is_built_at_its_worth_less_its_keep(self) -> None:
        dear = self.offer(self.stake_for(100.0))
        self.assertAlmostEqual(dear.worth, 100.0, places=3)
        self.assertAlmostEqual(dear.value, 100.0 - keep_worth(1.0, W), places=3)
        self.assertFalse(dear.refused)
        free = self.offer(self.stake_for(100.0), replace(self.needs, full_homes=frozenset()))
        self.assertAlmostEqual(free.value, 100.0, places=3)      # a home with free support left pays nothing

    def test_one_worth_less_than_its_break_up_is_not_built(self) -> None:
        """Worth 25 with 19 of keep: broken up as it came out for its keep and half its shields, 29."""
        stake = self.stake_for(25.0)
        self.assertTrue(self.offer(stake).refused)
        self.assertFalse(self.offer(stake, replace(self.needs, full_homes=frozenset())).refused)
        said = guard_refused([self.offer(stake)])
        assert said is not None
        self.assertAlmostEqual(said.worth, 25.0, places=3)
        self.assertIsNone(guard_refused([self.offer(self.stake_for(100.0))]))
        self.assertIsNone(guard_refused([self.offer(self.stake_for(0.5))]))      # never worth building, keep or none
        # ... the one under way, with shields in its box, is weighed on at what it is worth
        self.assertFalse(self.offer(stake, city=replace(ROME, building=self.phalanx.kind, shields_stored=15)).refused)

    def test_no_keep_is_charged_where_the_units_stay_as_many_or_the_city_is_in_danger(self) -> None:
        b = replace(belief(world(units=[self.guard], cities=[ROME])), government=Government.REPUBLIC)
        st = standing(100.0)

        def keep(st: defence.Standing, needs: Needs = self.needs, b: "object" = b) -> float:
            return guard_keep(ROME.position, st, self.phalanx, b, needs, W)      # type: ignore[arg-type]
        self.assertGreater(keep(st), 0.0)
        self.assertEqual(keep(st, replace(self.needs, replacing=frozenset({ROME.position}))), 0.0)
        self.assertEqual(keep(standing(100.0, ())), 0.0)                         # the first guard
        self.assertEqual(keep(replace(st, pressure=60.0, evidence=60.0)), 0.0)   # about to fall
        with mock.patch.object(type(b), "threatened", return_value=True):
            self.assertEqual(keep(st), 0.0)                                      # no guard is given up there either
        # a unit that holds a citizen content by martial law pays that of its keep
        held = replace(self.needs, contents={ROME.position: 5.0})
        self.assertAlmostEqual(keep(st, held), keep(st) - 5.0)
        self.assertEqual(keep(st, replace(self.needs, contents={ROME.position: 50.0})), 0.0)
        # Fanatics cost nothing under Fundamentalism
        fanatics = replace(self.phalanx, abilities=frozenset({Ability.FREE_UNDER_FUNDAMENTALISM}))
        for government, free in ((Government.FUNDAMENTALISM, True), (Government.MONARCHY, False)):
            self.assertEqual(guard_keep(ROME.position, st, fanatics, replace(b, government=government), self.needs, W)
                             == 0.0, free)

    def test_the_choice_of_a_government_counts_the_guards_weighed_against_their_keep(self) -> None:
        """What each guard a city lacks would be worth a turn - a city's first guard and one that replaces another are not
        weighed (Polity.wanted_worth)."""
        bot = StrategistBot.__new__(StrategistBot)
        bot.belief = replace(belief(world(units=[self.guard], cities=[ROME])), government=Government.REPUBLIC)
        bot.strategy, bot.buildable = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1), (self.phalanx.kind,)    # type: ignore[assignment]

        def further(st: defence.Standing, needs: Needs) -> "tuple[float, ...]":
            bot.allocation, bot.standings = mock.Mock(needs=needs), {ROME.position: st}
            return bot.further_guards()
        weights = bot.strategy.weights
        two = further(standing(100.0), replace(self.needs, defenders={ROME.position: 2}))
        self.assertEqual(len(two), 2)
        self.assertAlmostEqual(two[0], self.offer(100.0).worth * (1.0 - weights.discount))
        self.assertLess(two[1], two[0])                                          # the second adds less
        self.assertEqual(further(standing(100.0, ()), self.needs), ())           # the first guard
        self.assertEqual(further(standing(100.0), replace(self.needs, replacing=frozenset({ROME.position}))), ())

    def test_the_first_guard_of_an_empty_city_is_worth_what_it_was(self) -> None:
        self.assertGreaterEqual(self.offer(1.0, guards=()).value, broker.EMPTY_CITY_GUARD)


class BreakUpTest(unittest.TestCase):
    def test_each_is_priced_with_those_before_it_gone(self) -> None:
        st = standing(400.0, (2.0, 2.0, 2.0))
        guards = [GuardInside(i, 2.0, 19.0, 10.0) for i in (1, 2, 3)]
        out = break_ups(st, guards)
        self.assertEqual({b.unit for b in out}, {1, 2, 3})
        self.assertEqual(out[0].worth, break_up(st, guards[0]).worth)
        self.assertGreater(out[2].worth, out[0].worth)           # the last one out leaves the city bare
        self.assertEqual(out[0].brings, 29.0)

    def test_no_guard_goes_for_less_than_its_city_loses(self) -> None:
        """The place behind the first guard is offered on the risk curve; where the duel makes one more guard worth more
        than the break-up brings, it stays."""
        full = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1)
        units = [replace(unit(i, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=ROME.position) for i in (3, 4, 5, 6)]
        b = replace(belief(world(units=units, cities=[ROME])), government=Government.DEMOCRACY)
        st = defence.standings(b, frozenset(), full.weights)

        def given(worth: float) -> int:
            with mock.patch.object(defence.Standing, "further_worth", return_value=worth):
                out = allocate(b, full, {}, work=(), standings=st, support={ROME.position: 4}, retire_paid=True).assignments
            return sum(a.task.kind is TaskKind.RETIRE for a in out.values())
        self.assertGreater(given(1.0), 0)
        self.assertEqual(given(1000.0), 0)


class SaidTest(unittest.TestCase):
    """The turn's break-ups and the guards not built, each in one line by their price."""

    def bot(self) -> StrategistBot:
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.log = mock.MagicMock()
        units = [replace(unit(i, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=ROME.position) for i in (3, 4, 5)]
        bot.belief = replace(belief(world(units=units, cities=[ROME])), government=Government.REPUBLIC)
        bot.strategy = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1)
        bot.support = {ROME.position: 3}
        bot.standings = {ROME.position: standing(200.0, (2.0, 2.0, 2.0))}
        return bot

    def test_the_guards_given_up_are_said_once_a_turn(self) -> None:
        bot = self.bot()
        assert bot.belief is not None
        bot.say_break_ups()
        bot.log.info.assert_not_called()                         # type: ignore[attr-defined]
        bot.break_ups_said = -1
        bot.assignments = {u.id: mock.Mock(task=Task(TaskKind.RETIRE, ROME.position)) for u in bot.belief.world.units[:2]}
        bot.say_break_ups()
        bot.say_break_ups()
        (line,) = bot.log.info.call_args_list                    # type: ignore[attr-defined]
        self.assertIn("guards given up: 2", line.args[1])
        self.assertEqual((line.kwargs["given"], line.kwargs["dearest_at"]), (2, ROME.position))
        self.assertGreater(line.kwargs["brings"], line.kwargs["keep"])

    def test_the_guards_not_built_are_said_and_forgotten(self) -> None:
        bot = self.bot()
        phalanx = GuardOffersTest.phalanx
        bot.guards_refused = {ROME.position: broker.GuardOffer(phalanx, ROME.position, "Rome", 12.0, 19.0, -7.0, True)}
        bot.say_guards_refused()
        bot.say_guards_refused()
        (line,) = bot.log.info.call_args_list                    # type: ignore[attr-defined]
        self.assertEqual((line.kwargs["refused"], line.kwargs["dearest_worth"], line.kwargs["dearest_keep"]), (1, 12.0, 19.0))
        self.assertEqual(line.kwargs["dearest_kind"], phalanx.kind)


if __name__ == "__main__":
    unittest.main()
