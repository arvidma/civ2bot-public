"""Idle fighters in the open (pass 661): b1206's ten veteran Cannon stood 66 turns fortified on the open tile (70,40)
beside Genoa, kept from being given up by Genoa's want of one guard - a want a Cannon (D1) cannot fill - and burying the
one Alpine Troops that could; b1197 s3's 16 before Palmyra stand on the Romans' land with no city of ours on it."""

from __future__ import annotations

import unittest
from dataclasses import replace

from strategist import defence
from strategist.operations import (SHELTER_HOLD, STRANDED_DISBAND, Task, TaskKind, allocate, arms_pick,
                                               fills, kept_for_option, stranded_pick, support_by_home, unit_keep)
from strategist.value import Weights
from strategist.strategy import GrandStrategy, Posture
from strategist.tactics import GoTo, Step, act
from civ2bot.units import UnitAction
from civ2bot.world import City, Government, Position, SightedUnit, UnitOrders
from strategist.belief import BARBARIANS
from civ2bot.dev.rules_fixture import T, U
from tests.test_strategist import belief, land, unit, world


class FillsTest(unittest.TestCase):
    def test_only_a_better_guard_fills_a_held_citys_want_and_anyone_an_empty_ones(self) -> None:
        b = belief(world(units=[unit(1, "Catapult", 1, 1), unit(2, "Phalanx", 1, 1)]))
        cannon, alpine = b.stats(b.world.units[0]), b.stats(b.world.units[1])
        assert cannon is not None and alpine is not None
        art = defence.strength_of(cannon, 1.0, False, True)              # an Artillery inside: D1 like the Cannon (a Catapult here)
        genoa = defence.Standing("Genoa", Position(69, 39), 6 * art, 0.0, 20.0, 10.0, 300.0, 1.0, False,
                                 guards=(art,) * 6)
        self.assertGreater(genoa.shortfall, 0.0)
        self.assertFalse(fills(genoa, cannon, True))                     # a seventh D1 does not hold Genoa
        self.assertTrue(fills(genoa, alpine, True))                      # the Alpine Troops would (a Phalanx here)
        empty = replace(genoa, strength=0.0, guards=())
        self.assertTrue(fills(empty, cannon, False))                     # an empty city takes anyone


class IdleInTheOpenTest(unittest.TestCase):
    rome = City("Rome", Position(20, 20), 3, T("Warriors"), 0, 0)
    full = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1)

    def test_an_idle_fighter_in_the_open_waits_in_the_nearest_city(self) -> None:
        """Where it is not given up (keep_arms: a rival's ship feared - no RETIRE for an attacker) it walks into the
        city instead of holding the open tile, and stays idle (a HOLD) for the campaigns to enlist."""
        cannon = replace(unit(2, "Catapult", 24, 20, UnitOrders.FORTIFIED), veteran=True)
        guard = unit(3, "Phalanx", 20, 20, UnitOrders.FORTIFIED)
        raider = SightedUnit(U("Legion"), Position(31, 21), BARBARIANS, False, 0)
        b = belief(world(units=[cannon, guard], cities=[self.rome], sighted=[raider]))
        a = allocate(b, self.full, {}, work=(), keep_arms=True).assignments
        self.assertEqual(a[2].task.kind, TaskKind.HOLD, a[2].task)
        self.assertEqual((a[2].task.target, a[2].task.leg), (self.rome.position, SHELTER_HOLD))
        # ... and inside, it holds where it stands
        inside = belief(world(units=[replace(cannon, position=self.rome.position), guard], cities=[self.rome],
                              sighted=[raider]))
        a = allocate(inside, self.full, {}, work=(), keep_arms=True).assignments
        self.assertIsNone(a[2].task.target, a[2].task)

    def test_one_on_a_land_with_no_city_of_ours_holds_where_it_stands(self) -> None:
        """b1197 s3: the force before Palmyra stands on the Romans' land - no city of ours to walk to."""
        wmap = land(water_x=[0, 1, 24, 25, 26])
        cannon = unit(2, "Catapult", 30, 20, UnitOrders.FORTIFIED)
        raider = SightedUnit(U("Legion"), Position(33, 21), BARBARIANS, False, 0)
        b = belief(world(units=[cannon], cities=[self.rome], sighted=[raider], wmap=wmap))
        a = allocate(b, self.full, {}, work=()).assignments
        # it stays where it stands: kept, or (an attacker no campaign there can use) given up there (pass 663)
        self.assertIn(a[2].task.target, (None, cannon.position))
        self.assertNotEqual(a[2].task.leg, SHELTER_HOLD)

    def test_the_shelter_hold_walks_and_then_rests(self) -> None:
        cannon = unit(2, "Catapult", 24, 20, UnitOrders.FORTIFIED)
        b = belief(world(units=[cannon], cities=[self.rome]))
        task = Task(TaskKind.HOLD, self.rome.position, self.rome.position, leg=SHELTER_HOLD)
        first = act(task, cannon, (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN), b)[0]
        self.assertIsInstance(first, (GoTo, Step))
        there = replace(cannon, position=self.rome.position)
        self.assertNotIsInstance(act(task, there, (UnitAction.FORTIFY,), b)[0], (GoTo, Step))

    def test_a_post_weighs_the_same_from_the_city_as_from_the_post(self) -> None:
        """b1197 s3 after 360c57bf: Cannon #614 walked picket (126,82) → Samarra → picket each turn - from the city the
        post was weighed without the shelter it gives up, at the post the shelter beat it. Now both ways alike."""
        from strategist.defence import Post
        for value, kind in ((16.0, TaskKind.HOLD), (200.0, TaskKind.PICKET)):
            picks = []
            for x in (20, 22):
                cannon = unit(2, "Catapult", x, 20, UnitOrders.FORTIFIED)
                guard = unit(3, "Phalanx", 20, 20, UnitOrders.FORTIFIED)
                b = belief(world(units=[cannon, guard], cities=[self.rome]))
                a = allocate(b, self.full, {}, work=(), keep_arms=True,
                             guard_posts=(Post(Position(22, 20), self.rome.position, value),)).assignments
                picks.append(a[2].task)
            self.assertEqual({t.kind for t in picks}, {kind}, picks)
            if kind is TaskKind.HOLD:
                self.assertEqual(picks[1].target, self.rome.position)        # from the post: into the city

    def test_a_place_in_another_city_weighs_the_same_from_a_city_as_from_the_open(self) -> None:
        """b1211 s2 t365: Cavalry #327 stepped out of Lagash for a place in Ebla at 1, and out in the open the shelter's
        46 sent it back - every turn. Walking out of a city of ours to a place in another, it gives up the shelter as
        to a post: the same task both ways - here a place not worth the shelter, so it waits in Rome."""
        antium = City("Antium", Position(30, 20), 3, T("Warriors"), 0, 0)
        two = GrandStrategy(Posture.BUILD_UP, 0, max_cities=2)
        picks = []
        for x in (20, 24):
            legion = replace(unit(2, "Legion", x, 20, UnitOrders.FORTIFIED), veteran=True)
            guards = [unit(3, "Phalanx", 20, 20, UnitOrders.FORTIFIED), unit(4, "Phalanx", 30, 20, UnitOrders.FORTIFIED)]
            raider = SightedUnit(U("Legion"), Position(31, 21), BARBARIANS, False, 0)
            b = belief(world(units=[legion, *guards], cities=[self.rome, antium], sighted=[raider]))
            picks.append(allocate(b, two, {}, work=(), keep_arms=True).assignments[2].task)
        self.assertNotEqual(picks[0].kind, TaskKind.GARRISON, picks)        # from Rome: not out to Antium
        self.assertEqual(picks[1].target, self.rome.position, picks)         # from the open: into Rome, not Antium


class UnitKeepTest(unittest.TestCase):
    """Pass 665: b1211 s2 broke up Fanatics under Fundamentalism at 13-15 for an upkeep they never cost - the retire
    priced every unit at the realm's average. What giving one up saves is what its home city pays for it, as the city
    window shows it (unit_keep)."""
    rome = City("Rome", Position(20, 20), 3, T("Warriors"), 0, 0)
    full = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1)

    def idle(self, kind: str, government: Government) -> "tuple[object, object]":
        guards = [replace(unit(i, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=self.rome.position)
                  for i in (3, 4, 5, 6)]
        spare = replace(unit(9, kind, 20, 20, UnitOrders.FORTIFIED), home_city=self.rome.position)
        b = replace(belief(world(units=[spare, *guards], cities=[self.rome])), government=government)
        return b, b.world.units[0]

    def test_what_a_unit_costs_its_city_is_what_giving_it_up_saves(self) -> None:
        b, fanatic = self.idle("Fanatics", Government.FUNDAMENTALISM)
        self.assertEqual(unit_keep(b, fanatic, 0.6, {self.rome.position: 3}), 0.0)    # free under Fundamentalism
        b, rifle = self.idle("Phalanx", Government.FUNDAMENTALISM)
        self.assertEqual(unit_keep(b, rifle, 0.6, {self.rome.position: 3}), 1.0)      # beyond the city's free ten
        self.assertEqual(unit_keep(b, rifle, 0.6, {self.rome.position: 0}), 0.0)      # within them
        self.assertEqual(unit_keep(b, rifle, 0.6, {}), 0.6)                           # a city not read: the average
        b, fanatic = self.idle("Fanatics", Government.MONARCHY)
        self.assertEqual(unit_keep(b, fanatic, 0.6, {self.rome.position: 3}), 1.0)    # the flag is Fundamentalism's

    def test_support_is_counted_by_the_units_homes_under_the_government_there_is(self) -> None:
        """What each city's window would show if it were opened now (H223): its units beyond its free ones - a Caravan
        takes none, a Fanatics none under Fundamentalism - and a revolution changes it the same turn."""
        rome, ostia = self.rome, City("Ostia", Position(30, 20), 2, T("Warriors"), 0, 0)
        units = [replace(unit(i, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=rome.position) for i in range(1, 6)]
        units += [replace(unit(8, "Caravan", 20, 20, UnitOrders.FORTIFIED), home_city=rome.position),
                  replace(unit(9, "Fanatics", 20, 20, UnitOrders.FORTIFIED), home_city=ostia.position),
                  replace(unit(10, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=None)]
        b = belief(world(units=units, cities=[rome, ostia]))

        def paid(g: Government) -> "list[int]":
            by = support_by_home(b.world.units, b.world.cities, g, b.role)
            return [by[rome.position], by[ostia.position]]
        self.assertEqual(paid(Government.DESPOTISM), [2, 0])           # as many free as the city has citizens
        self.assertEqual(paid(Government.MONARCHY), [2, 0])
        self.assertEqual(paid(Government.DEMOCRACY), [5, 1])
        self.assertEqual(paid(Government.FUNDAMENTALISM), [0, 0])
        self.assertEqual(support_by_home(b.world.units, b.world.cities, None, b.role), {})

    def test_the_count_is_off_unless_set(self) -> None:
        from strategist import experiments
        from strategist.bot import StrategistBot
        from strategist.experiments import SALT_ENV, Experiment
        self.assertFalse(any(experiments.arm_of(Experiment.H223, {SALT_ENV: str(m)}) for m in range(64)))
        self.assertTrue(experiments.arm_of(Experiment.H223, {Experiment.H223.value: "on"}))
        bot = StrategistBot(None)  # type: ignore[arg-type]
        self.assertEqual(bot.support_counted(), {})
        bot.belief, _ = self.idle("Phalanx", Government.DEMOCRACY)  # type: ignore[assignment]
        bot.government_now, bot.support = Government.DEMOCRACY, {self.rome.position: 0}
        self.assertEqual(bot.support_counted(), {self.rome.position: 5})
        self.assertEqual(bot.support, {self.rome.position: 0})         # counting it changes no decision by itself

    def test_a_bot_started_without_a_memory_counts_its_support_once(self) -> None:
        """t223p003b: 14 of 57 units broken up on the first turn from a save, priced at a guess, where every city kept its
        units for nothing. A revolution since is counted at the next turn's start on H223's arm; off it the figure stands
        until the city's window is opened."""
        from strategist.bot import StrategistBot
        from strategist.experiments import Arms, Experiment
        rome = self.rome.position
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.belief, spare = self.idle("Phalanx", Government.FUNDAMENTALISM)  # type: ignore[assignment]
        bot.government_now = Government.FUNDAMENTALISM
        self.assertGreater(unit_keep(bot.belief, spare, bot.unit_upkeep(), bot.support), 0.0)  # type: ignore[arg-type]
        bot.read_support()
        self.assertEqual(bot.support, {rome: 0})
        self.assertEqual(unit_keep(bot.belief, spare, bot.unit_upkeep(), bot.support), 0.0)  # type: ignore[arg-type]
        bot.government_now, bot.support = Government.DEMOCRACY, {rome: 2}
        bot.read_support()
        self.assertEqual(bot.support, {rome: 2})
        bot.experiments = Arms(frozenset({Experiment.H223}))
        bot.read_support()
        self.assertEqual(bot.support, {rome: 5})                       # not the 2 a window showed before

    def test_no_more_fighters_are_given_up_than_their_city_pays_for(self) -> None:
        rome = self.rome.position
        b, _ = self.idle("Phalanx", Government.FUNDAMENTALISM)

        def given(retire_paid: bool) -> int:
            out = allocate(b, self.full, {}, work=(), support={rome: 1}, retire_paid=retire_paid).assignments
            return sum(a.task.kind is TaskKind.RETIRE for a in out.values())
        self.assertGreater(given(False), 1)                            # every unit of the city read as costing a shield
        self.assertEqual(given(True), 1)

    def given_up(self, guards: int, stake: float, attacker: float) -> "tuple[int, int]":
        """How many of Rome's `guards` Phalanxes are broken up, and how many more the realm asks for there the same turn,
        where the city pays for them all and the duel says what a guard more is worth."""
        rome = self.rome.position
        inside = [replace(unit(i, "Phalanx", 20, 20, UnitOrders.FORTIFIED), home_city=rome) for i in range(1, guards + 1)]
        b = belief(world(units=inside, cities=[self.rome]))
        stats = b.stats(inside[0])
        assert stats is not None
        held = defence.strength_of(stats, 1.0, False, False)
        st = defence.Standing("Rome", rome, held * (1 + defence.SPARE * (guards - 1)), 0.0, 0.9, 0.9, stake, 1.0, False,
                              attacker=attacker, guards=(held,) * guards, duel_build=True)
        out = allocate(b, self.full, {}, work=(), support={rome: 9}, standings={rome: st})
        return sum(a.task.kind is TaskKind.RETIRE for a in out.assignments.values()), out.needs.defenders.get(rome, 0)

    def test_no_guard_is_broken_up_for_less_than_one_like_it_is_asked_for_at(self) -> None:
        """b183 s1 t200: Phalanxes and Warriors of threatened cities given up at 27-34, one like them worth 37-49 to the
        same city in the build list the same turn (the duel's life, which the garrison's place on the curve leaves out)."""
        self.assertEqual(self.given_up(2, 100.0, 2.0), (0, 0))         # brings 29, bought back at 27: its place at 23 is more
        self.assertEqual(self.given_up(2, 60.0, 2.0), (1, 0))          # bought back at 16: given up, and not asked for
        self.assertEqual(self.given_up(2, 100.0, 0.0), (1, 0))         # no attacker known: nothing holds it

    def test_guards_of_one_city_are_not_given_up_each_as_if_the_others_stayed(self) -> None:
        """The first two of four go, each worth little beside the rest; the third is the city's second guard by then."""
        self.assertEqual(self.given_up(3, 100.0, 2.0), (1, 0))
        self.assertEqual(self.given_up(4, 100.0, 2.0), (2, 0))

    def test_a_fighter_that_costs_nothing_is_not_broken_up(self) -> None:
        """The spare in Rome is given up where its city pays for it, kept where it costs nothing: a Fanatics under
        Fundamentalism, or any guard of a city within its free allowance."""
        b, _ = self.idle("Phalanx", Government.FUNDAMENTALISM)
        paid = allocate(b, self.full, {}, work=(), support={self.rome.position: 2}).assignments
        self.assertEqual(paid[9].task.kind, TaskKind.RETIRE, paid[9].task)
        free = allocate(b, self.full, {}, work=(), support={self.rome.position: 0}).assignments
        self.assertNotEqual(free[9].task.kind, TaskKind.RETIRE, free[9].task)
        b, _ = self.idle("Fanatics", Government.FUNDAMENTALISM)
        fan = allocate(b, self.full, {}, work=(), support={self.rome.position: 2}).assignments
        self.assertNotEqual(fan[9].task.kind, TaskKind.RETIRE, fan[9].task)


class StrandedTest(unittest.TestCase):
    """b1197 s3: 16 idle fighters fortified on (102,38), the Romans' land, at peace - no city of ours on it, so no refuge
    and no port of ours to be lifted from. Kept, each pays its upkeep to the end for what a campaign there would have
    of it at that campaign's odds; given up where it stands, the upkeep stops (pass 662)."""
    rome = City("Rome", Position(20, 20), 3, T("Warriors"), 0, 0)
    full = GrandStrategy(Posture.BUILD_UP, 0, max_cities=1)
    wmap = land(water_x=[0, 1, 24, 25, 26])

    def _task(self, odds: float, upkeep: float = 1.0, keep_arms: bool = False) -> Task:
        cannon = unit(2, "Catapult", 30, 20, UnitOrders.FORTIFIED)
        b = belief(world(units=[cannon], cities=[self.rome], wmap=self.wmap))
        land_ = b.continent(cannon.position)
        assert land_ is not None
        a = allocate(b, self.full, {}, work=(), upkeep=upkeep, keep_arms=keep_arms, land_odds={land_: odds})
        return a.assignments[2].task

    def test_no_campaign_on_that_land_gives_it_up_where_it_stands(self) -> None:
        task = self._task(0.0)
        self.assertEqual((task.kind, task.target, task.leg), (TaskKind.RETIRE, Position(30, 20), STRANDED_DISBAND))

    def test_a_likely_campaign_there_keeps_it(self) -> None:
        self.assertEqual(self._task(1.0).kind, TaskKind.HOLD)

    def test_free_upkeep_keeps_it_and_keep_arms_keeps_an_attacker(self) -> None:
        self.assertEqual(self._task(0.0, upkeep=0.0).kind, TaskKind.HOLD)
        self.assertEqual(self._task(0.0, keep_arms=True).kind, TaskKind.HOLD)

    def _prospect(self, at: Position, odds: float, lift_odds: float,
                  arms_for: "frozenset[int] | None" = None) -> Task:
        cannon = unit(2, "Catapult", at.x, at.y, UnitOrders.FORTIFIED)
        guards = [unit(10 + i, "Pikemen", 20, 20, UnitOrders.FORTIFIED) for i in range(3)]   # Rome wants no other
        b = belief(world(units=[cannon, *guards], cities=[self.rome], wmap=self.wmap))
        land_ = b.continent(cannon.position)
        assert land_ is not None
        a = allocate(b, self.full, {}, work=(), upkeep=1.0, arms_prospect=True, lift_odds=lift_odds,
                     land_odds={land_: odds}, arms_for=arms_for)
        return a.assignments[2].task

    def test_a_conquest_prospect_keeps_an_attacker_only_by_its_own_option(self) -> None:
        # b1197 s3 (pass 662): bloodlust's prospect kept 16 Cannon on the Romans' land at odds 0.00 - by the unit's own
        # option a stranded attacker no campaign there could use is given up, whatever the lift odds elsewhere
        task = self._prospect(Position(30, 20), 0.0, 1.0)
        self.assertEqual((task.kind, task.leg), (TaskKind.RETIRE, STRANDED_DISBAND))
        self.assertEqual(self._prospect(Position(30, 20), 1.0, 0.0).kind, TaskKind.HOLD)
        # on a land of ours a campaign anywhere a ferry reaches keeps it
        self.assertNotEqual(self._prospect(Position(22, 20), 0.0, 1.0).kind, TaskKind.RETIRE)

    def test_an_attacker_beyond_the_wars_want_is_surplus(self) -> None:
        # H153: kept by its option only where the wars under way and the next war want it (kept_for_wars)
        there = Position(30, 20)
        self.assertEqual(self._prospect(there, 1.0, 0.0, arms_for=frozenset({2})).kind, TaskKind.HOLD)
        task = self._prospect(there, 1.0, 0.0, arms_for=frozenset())
        self.assertEqual((task.kind, task.leg), (TaskKind.RETIRE, STRANDED_DISBAND))

    def test_a_threat_keeps_a_stranded_defender_not_an_attacker(self) -> None:
        # b1197 s3 t557: the 13 Cannon at (102,38) stood at threat 24.6 beside the Romans' Palmyra, option 0
        def task(kind: str) -> Task:
            fighter = unit(2, kind, 30, 20, UnitOrders.FORTIFIED)
            raider = SightedUnit(U("Legion"), Position(31, 21), BARBARIANS, False, 0)
            b = belief(world(units=[fighter], cities=[self.rome], sighted=[raider], wmap=self.wmap))
            land_ = b.continent(fighter.position)
            assert land_ is not None and b.threatened(fighter.position)
            return allocate(b, self.full, {}, work=(), upkeep=1.0, land_odds={land_: 0.0}).assignments[2].task
        self.assertEqual((task("Catapult").kind, task("Catapult").leg), (TaskKind.RETIRE, STRANDED_DISBAND))
        self.assertNotEqual(task("Pikemen").kind, TaskKind.RETIRE)

    def test_arms_pick_reads_the_land_where_stranded_and_the_lift_elsewhere(self) -> None:
        w = Weights()
        cannon = unit(2, "Catapult", 30, 20, UnitOrders.FORTIFIED)
        home = unit(3, "Catapult", 22, 20, UnitOrders.FORTIFIED)
        b = belief(world(units=[cannon, home], cities=[self.rome], wmap=self.wmap))
        far, near = b.continent(cannon.position), b.continent(home.position)
        assert far is not None and near is not None
        odds = {far: 0.1, near: 0.2}
        self.assertAlmostEqual(arms_pick(b, cannon, 40.0, 1.0, w, odds, 0.9).odds, 0.1)
        self.assertAlmostEqual(arms_pick(b, home, 40.0, 1.0, w, odds, 0.9).odds, 0.9)
        self.assertTrue(kept_for_option(arms_pick(b, home, 40.0, 0.0, w, {}, 0.0)))   # free upkeep: kept

    def test_the_pick_weighs_the_keep_against_the_option_and_the_lift(self) -> None:
        w = Weights()
        pick = stranded_pick(40.0, 1.0, w, 0.25)
        self.assertAlmostEqual(pick.option, 10.0)
        self.assertIsNone(pick.home)
        self.assertAlmostEqual(pick.disband, pick.keep - 10.0)
        lifted = stranded_pick(40.0, 1.0, w, 0.0, liftable=True)
        self.assertAlmostEqual(lifted.disband, lifted.keep - 20.0)   # half its cost back in a city of ours


if __name__ == "__main__":
    unittest.main()


class BribeShortTest(unittest.TestCase):
    """b1211 s2 t310-312: Diplomat #21 stepped into the same Viking Engineers 7 times a turn - "will desert for 864
    gold." with OK alone (DESERT) - until "asked 8 times", three turns running."""

    def test_the_agent_gives_its_way_up_until_the_treasury_holds_the_price(self) -> None:
        from types import SimpleNamespace
        from strategist.bot import StrategistBot
        from strategist.operations import Assignment
        from civ2bot.events import BribeUnaffordable
        from civ2bot.world import Clock
        from civ2bot.dev.rules_fixture import N
        agent = unit(21, "Diplomat", 22, 20)
        target = Position(30, 20)
        player = SimpleNamespace(units=SimpleNamespace(active=lambda: SimpleNamespace(unit=agent)),
                                 realm=SimpleNamespace(inspect=lambda: SimpleNamespace(gold=100)),
                                 world=SimpleNamespace(clock=lambda: Clock(40, -2200)),
                                 view=SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=False, difficulty=3,
                                                                                   map_area=4000)),
                                 decisions=SimpleNamespace(pending=lambda: None))
        bot = StrategistBot(player)  # type: ignore[arg-type]
        bot.belief = belief(world(units=[agent], cities=[IdleInTheOpenTest.rome], turn=40))
        bot.assignments[21] = Assignment(21, agent.kind, Task(TaskKind.SUBVERT, target, target), 5.0, 40,
                                         agent.position)
        bot.treasury = 100
        bot._note(SimpleNamespace(topic="DESERT", question=None,  # type: ignore[arg-type]
                                  event=BribeUnaffordable("DESERT", N("Vikings"), U("Engineers"), 864)))
        self.assertNotIn(21, bot.assignments)                            # its task given up
        self.assertTrue(bot.unreachable.recent((21, target), 40))
        for turn in (46, 47):                                            # past the refusal's own turns: still short
            bot.strike_bribes_short(turn)
            self.assertTrue(bot.unreachable.recent((21, target), turn))
        bot.treasury = 900                                               # the treasury holds the price: open again
        bot.strike_bribes_short(48)
        bot.unreachable.forget(52)
        self.assertFalse(bot.unreachable.recent((21, target), 52))
