"""LM2: where an attacker waiting for its campaign's strike ends its turn (shelter.py)."""
from __future__ import annotations

import os
import unittest
from dataclasses import replace

from strategist import operation, shelter
from strategist.operations import Task, TaskKind
from strategist.shelter import Choice, Reason, Waiter
from strategist.tactics import GoTo, Step, act
from civ2bot.units import UnitAction
from civ2bot.world import CITY_PRESENT_ICONS, STACK_DIALOG_ROWS
from civ2bot.rulebook import People
from civ2bot.world import City, ForeignPower, Improvement, KnownCity, Position, Treaty
from civ2bot.dev.rules_fixture import T, U
from tests.test_strategist import belief, land, unit, world

SPARTA = KnownCity("Sparta", Position(26, 20), 2, 8)
ROME = City("Rome", Position(20, 20), 4, T("Warriors"), 0, 0)      # three tiles from Sparta
SIEGE = Position(24, 20)                                            # beside Sparta
AT_WAR = [ForeignPower(2, People(2, "Spartans", "Spartan", ""), frozenset({Treaty.WAR}), None)]


class ShelterTest(unittest.TestCase):
    def test_a_unit_sent_to_a_fortress_shelter_walks_there_not_round_the_city(self) -> None:
        fort = Position(22, 20)
        wmap = land()
        wmap = replace(wmap, tiles={**wmap.tiles, fort: replace(wmap.tiles[fort],
                                                                improvements=frozenset({Improvement.FORTRESS}))})
        cannon = unit(1, "Catapult", 24, 20)
        b = belief(world(units=[cannon], known=[SPARTA], wmap=wmap))
        task = Task(TaskKind.ATTACK, fort, aim=SPARTA.position, leg=shelter.SHELTER_LEG)
        actions = act(task, cannon, frozenset({UnitAction.FORTIFY, UnitAction.SKIP_TURN}), b, 1)
        self.assertIsInstance(actions[0], (GoTo, Step))


class WaitingStandsTest(unittest.TestCase):
    """The force the waiting tests share."""

    @staticmethod
    def force(treaty: Treaty, assault: bool = False, truce_age: int = 0):
        """The Vikings' Trondheim, three tiles from Rome, with two Catapults of ours stacked beside it on its stand."""
        from strategist import campaign
        from strategist.operations import Assignment
        from tests import test_strategist as fixtures
        from civ2bot.dev.rules_fixture import U
        bot = fixtures.WarCostTest().bot(set())
        trondheim = Position(26, 20)                                # three tiles from Rome (20, 20)
        siege = Position(24, 20)
        cannons = [unit(5, "Catapult", 24, 20), unit(6, "Catapult", 24, 20)]
        w = bot.belief.world
        powers = tuple(replace(p, treaties=frozenset({treaty})) if p.civ == 3 else p for p in w.powers)
        bot.belief = replace(bot.belief, world=replace(w, units=w.units + tuple(cannons), powers=powers),
                             truces={3: bot.belief.turn - truce_age} if treaty is Treaty.CEASE_FIRE else {})
        stage = campaign.Stage.ASSAULT if assault else campaign.Stage.MARCH
        bot.campaign = campaign.Campaign("Trondheim", trondheim, 3, Position(20, 20), siege, 4, stage, 90, 95,
                                         value=1000.0)
        task = Task(TaskKind.ATTACK, siege, trondheim, 0, trondheim, assault=assault)
        bot.assignments = {u.id: Assignment(u.id, U("Catapult"), task, 10.0, 95, u.position) for u in cannons}
        return bot, cannons, trondheim, siege

class ProtoTest(unittest.TestCase):
    """H99 proto: the waiting reckoned by the timing's costed way (shelter.place)."""

    @staticmethod
    def ways(b, aim: Position) -> dict:
        return {aim: b.travel(aim, 40.0, free=frozenset({2}))}

    def test_the_attacker_the_strike_waits_for_closes_from_its_shelter(self) -> None:
        """b1038 Madras, b1039 Zariqum, b1042 Byzantium, b1044 Viborg: a force sheltered where its own walk was the
        strike's turn stood "strike in 2" for 10-23 turns - the shelter waited for the strike, the strike for it."""
        cannon = unit(1, "Catapult", 20, 20)                         # in Rome, two moves from beside Sparta
        b = belief(world(units=[cannon], cities=[ROME], known=[SPARTA]))
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 2)], self.ways(b, SPARTA.position))[1]
        # rev 13: it closes, its night out on a tile of its way that keeps its arrival (a move on, one more beside)
        self.assertEqual((w.choice, w.reason), (Choice.SPREAD, Reason.NIGHT))
        self.assertEqual(b.distance(w.tile, SPARTA.position), 2)
        self.assertTrue(w.moves)
        # with a turn to spare it waits in Rome: a turn there, then the two moves in, by the strike's third turn
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 3)], self.ways(b, SPARTA.position))[1]
        self.assertEqual((w.choice, w.tile, w.allowed), (Choice.SHELTER, ROME.position, 1))

    def test_a_unit_beside_the_city_with_slack_withdraws_to_the_shelter_in_reach(self) -> None:
        cannon = unit(1, "Catapult", 24, 20)
        b = belief(world(units=[cannon, unit(2, "Catapult", 24, 20)], cities=[ROME], known=[SPARTA]))
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 4)], self.ways(b, SPARTA.position))[1]
        # two moves back to Rome are two turns, two out again: four, within four
        self.assertEqual((w.choice, w.tile, w.extra), (Choice.SHELTER, ROME.position, 4))
        # at three it would hold the strike up: it spreads instead (a tile of its own, off the stack)
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 3)], self.ways(b, SPARTA.position))[1]
        self.assertIs(w.choice, Choice.SPREAD)
        self.assertNotEqual(w.tile, SIEGE)

    def test_h175_a_unit_with_slack_keeps_the_ground_it_made(self) -> None:
        """b019 s5 Konigsberg t281-330: the slack walked back to the staging point behind it, the strike's bound rose
        with each jolt and the force gave its ground back - "strike in 2-4" for 18 turns, nobody ever within a turn of
        the city. On the arm no shelter farther from the city than the unit stands: it spreads where it is."""
        cannon = unit(1, "Catapult", 24, 20)
        b = belief(world(units=[cannon, unit(2, "Catapult", 24, 20)], cities=[ROME], known=[SPARTA]))
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 4)], self.ways(b, SPARTA.position),
                          hold_ground=True)[1]
        self.assertIs(w.choice, Choice.SPREAD)
        self.assertLessEqual(b.distance(w.tile, SPARTA.position), 2)
        # ... and a shelter on its way in is taken as before: from beyond Rome, Rome (nearer the city)
        back = unit(3, "Catapult", 18, 20)
        b = belief(world(units=[back], cities=[ROME], known=[SPARTA]))
        w = shelter.place(b, [Waiter(back, SIEGE, SPARTA.position, 1, 8)], self.ways(b, SPARTA.position),
                          hold_ground=True)[3]
        self.assertEqual((w.choice, w.tile), (Choice.SHELTER, ROME.position))

    def test_a_stack_with_no_shelter_spreads_off_the_walls(self) -> None:
        stack = [unit(i, "Catapult", 24, 20) for i in (1, 2, 3)]
        b = belief(world(units=stack, known=[SPARTA]))
        got = shelter.place(b, [Waiter(u, SIEGE, SPARTA.position, 1, 4) for u in stack], self.ways(b, SPARTA.position))
        tiles = [w.tile for w in got.values()]
        self.assertEqual(len(set(tiles)), 3)                         # each on a tile of its own
        self.assertTrue(all(b.distance(t, SPARTA.position) >= 1 for t in tiles))
        self.assertTrue(all(b.distance(t, SPARTA.position) >= 2 for t in tiles if t != SIEGE))
        # the strike next turn: each stays beside the city, spread round it where it must stand to strike
        got = shelter.place(b, [Waiter(u, SIEGE, SPARTA.position, 1, 1) for u in stack], self.ways(b, SPARTA.position))
        self.assertTrue(all(b.distance(w.tile, SPARTA.position) == 1 for w in got.values()))
        self.assertEqual(len({w.tile for w in got.values()}), 3)

    def test_a_unit_far_off_with_slack_musters_on(self) -> None:
        far = unit(1, "Catapult", 4, 20)                            # beyond SHELTER_REACH of Sparta
        b = belief(world(units=[far], known=[SPARTA]))
        w = shelter.place(b, [Waiter(far, SIEGE, SPARTA.position, 1, 30)], self.ways(b, SPARTA.position))[1]
        self.assertEqual((w.choice, w.reason), (Choice.STAY, Reason.MUSTER))
        self.assertFalse(w.moves)

    def test_the_staging_point_is_the_shelter_nearest_the_city(self) -> None:
        near = City("Antium", Position(22, 20), 4, T("Warriors"), 0, 0)
        b = belief(world(cities=[ROME, near], known=[SPARTA]))
        self.assertEqual(shelter.staging_point(b, SPARTA.position, self.ways(b, SPARTA.position)[SPARTA.position]),
                         (near.position, "city"))
        bare = belief(world(known=[SPARTA]))
        p, kind = shelter.staging_point(bare, SPARTA.position, None)
        self.assertEqual(kind, "ground")
        self.assertTrue(p is not None and 2 <= bare.distance(p, SPARTA.position) <= 3)


class CellBotTest(unittest.TestCase):
    """The waiting in the bot: the force placed (shelter.place), its phase and force said."""

    def run_cell(self, hold_ground: bool = False):
        from unittest import mock
        from strategist import operation
        from strategist.experiments import arms
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        # H175 (folded in on) keeps the ground made: the walk back to Rome below is its off arm's
        bot.experiments = arms({"CIV2BOT_HOLD_GROUND": "on" if hold_ground else "off"})
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(5, 1000.0, 0.0, 0, 2))}
        with mock.patch.object(bot.log, "info") as info:
            bot.choose_waiting_stands()
        lines = {c.args[1].split(":")[0]: c for c in info.call_args_list}
        return bot, cannons, siege, lines, bot.waiting_task(cannons[0], bot.assignments[5])

    def test_proto_sends_the_force_to_the_staging_point_and_says_its_phase(self) -> None:
        bot, cannons, siege, lines, a = self.run_cell()
        line = lines["LM2 waiting for Trondheim"]
        self.assertEqual(line.kwargs["sheltered"], 2)
        # Rome is two moves off: the turn ends on the way, the two still together (counted where they end)
        self.assertEqual(line.kwargs["exposed_end"], 2)
        self.assertEqual((a.task.target, a.task.leg), (Position(20, 20), shelter.SHELTER_LEG))
        force = lines["H99 force Trondheim"]
        self.assertEqual((force.kwargs["staging_kind"], force.kwargs["present"], force.kwargs["wanted"]), ("city", 2, 4))
        self.assertIn("H99 phase Trondheim", lines)
        self.assertEqual(bot.h99_seen[Position(26, 20)][2], 2)
        self.assertEqual(force.kwargs["planned"], 4)
        # rev 3: the waiting's price counted over the campaign's turns (idle_turns), the two idle in Rome's walk
        # out (the turn ends on the way: mustering, not idle)
        self.assertEqual(force.kwargs["idle_turns"], bot.h99_idle[Position(26, 20)][1])
        # H175: on the default the two keep the ground beside the city - none sent back to Rome
        line = self.run_cell(hold_ground=True)[3]["LM2 waiting for Trondheim"]
        self.assertEqual(line.kwargs["sheltered"], 0)

    def test_proto_withdraws_a_marching_force_with_no_strike_in_sight(self) -> None:
        """Rev 12, b1093 s1 Cremona t429-431: "close: ev 0 = W 667 x P 0.00; no force on its way" with 10 Cannon
        tagged beside the walls, 9 lost there in t430 - no timing, so no waiting line and no shelter. In proto the
        force waits for its viable force at the staging point (the turns allowed the timing's horizon) and its stall
        clock is not stopped (no h99_seen)."""
        from unittest import mock
        from strategist import operation
        from strategist.experiments import arms
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        bot.experiments = arms({"CIV2BOT_HOLD_GROUND": "off"})      # H175's off arm: the walk back to Rome
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(0, 0.0, 0.0, 0, 0))}
        with mock.patch.object(bot.log, "info") as info:
            bot.choose_waiting_stands()
        lines = {c.args[1].split(":")[0]: c for c in info.call_args_list}
        a = bot.waiting_task(cannons[0], bot.assignments[5])
        line = lines["LM2 waiting for Trondheim"]
        self.assertIn("no strike in sight", line.args[1])
        self.assertEqual((line.kwargs["unstruck"], line.kwargs["bound"], line.kwargs["sheltered"]),
                         (True, operation.HORIZON, 2))
        self.assertEqual((a.task.target, a.task.leg, a.task.assault), (Position(20, 20), shelter.SHELTER_LEG, False))
        self.assertNotIn(trondheim, getattr(bot, "h99_seen", {}))
        # a gathering campaign with no timing yet is left to walk in (its rally point is its progress)
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        from strategist import campaign
        bot.campaign = replace(bot.campaign, stage=campaign.Stage.GATHER)
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(0, 0.0, 0.0, 0, 0))}
        with mock.patch.object(bot.log, "info") as info:
            bot.choose_waiting_stands()
        self.assertIs(bot.waiting_task(cannons[0], bot.assignments[5]), bot.assignments[5])

    def test_the_mix_closes_on_its_own_turn_when_the_strike_waits_for_one_beyond_it(self) -> None:
        """t225p022b t159-181 Paris: the strike "in 2" timed by the one attacker the minimal mix leaves out, that one
        given the second wave's turn more: nobody closed for 22 turns, 18 attackers a turn from the walls."""
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        st = bot.belief.stats(cannons[0])
        ways = bot._ways_in(bot.campaign, 40.0)[0]
        etas = {u.id: operation.arrival_eta(bot.belief.walk_in(ways, u.position), st.moves) for u in cannons}
        when = max(1, *etas.values()) + 1
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(when, 1000.0, 0.0, 0, 3))}
        first = operation.Arrival(cannons[0].id, st, etas[cannons[0].id])
        for mix, own in (((first, operation.Arrival(cannons[1].id, st, when)), when),      # the mix waits for its own last
                         ((first,), max(1, first.eta))):                                   # ... not for one beyond it
            bot.strike_mix = mock.MagicMock(return_value=mix)
            with mock.patch.object(shelter, "place", wraps=shelter.place) as place:
                bot.waiting_said = {}
                bot.choose_waiting_stands()
            turns = {w.unit.id: w.when for w in place.call_args.args[1]}
            self.assertEqual(turns[cannons[0].id], own)
            self.assertEqual(turns[cannons[1].id], own + (len(mix) == 1))
        self.assertEqual([shelter.own_turn(e, 4) for e in ((0, 2), (0, 0), (6,), ())], [2, 1, 4, 4])

    def test_a_mix_that_counts_on_others_attackers_leaves_none_of_the_force_a_turn_behind(self) -> None:
        """t225p028b t145-148 Trondheim: "strike in 1 with 15" four turns running, two of the fifteen closing: the strike over
        every attacker offered had its mix in Horsemen with other work, and the force's own were told they were not in it."""
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        bot.timing_for(bot.campaign)
        turn, (st, etas) = bot.belief.turn, (bot.belief.stats(cannons[0]), (1, 2))
        own = tuple(operation.Arrival(c.id, st, e) for c, e in zip(cannons, etas))
        elsewhere = tuple(operation.Arrival(900 + n, st, 1) for n in range(3))
        bot.timings_read = {trondheim: (turn, operation.Timing(2, 1000.0, 0.0, 0, 2))}
        bot.fielded_read = {trondheim: (turn, own)}
        for mix, turns in ((elsewhere, [2, 2]),              # others with other work: the force's own mix, both of them
                           ((own[0],), [1, 2])):             # its own attackers alone: one beyond it has a turn more
            bot.strike_mix, bot.waiting_said = mock.MagicMock(return_value=mix), {}
            with mock.patch.object(shelter, "place", wraps=shelter.place) as place, \
                    mock.patch.object(operation, "minimal_mix", side_effect=lambda g, ready, *_, **__: tuple(ready)) as fewest:
                bot.choose_waiting_stands()
            when = {w.unit.id: w.when for w in place.call_args.args[1]}
            self.assertEqual([when[c.id] for c in cannons[:2]], turns)
            self.assertEqual(fewest.call_count, int(mix is elsewhere))       # read once, and only where it has to be
        bot.strike_mix, bot.fielded_read = mock.MagicMock(return_value=elsewhere), {}
        self.assertIs(bot.force_mix(bot.campaign), elsewhere)                # no reading of the force this turn: as offered

    def test_the_idle_units_are_counted(self) -> None:
        _, _, _, lines, _ = self.run_cell()
        self.assertEqual(lines["LM2 waiting for Trondheim"].kwargs["idle"], 2)   # beside it, strike in 5

    def test_the_force_wanted_is_never_below_the_attackers_tagged(self) -> None:
        """b1047 s2 Madrid t276: "wanted 4" the turn it began with 10 tagged, "wanted 10" the turn after (reconsider
        keeps the force at the attackers in it): the line says the force as the campaign will want it."""
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        bot.campaign = replace(bot.campaign, force=1)
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(5, 1000.0, 0.0, 0, 2))}
        with mock.patch.object(bot.log, "info") as info:
            bot.choose_waiting_stands()
        force = next(c for c in info.call_args_list if c.args[1].startswith("H99 force"))
        self.assertEqual((force.kwargs["wanted"], force.kwargs["planned"]), (2, 1))

    def test_the_builds_are_charged_the_idle_price(self) -> None:
        from unittest import mock
        from strategist.operations import Allocation, Needs
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        bot.allocation = Allocation(dict(bot.assignments), Needs({}, 0, 0, 0, attackers=2, ready_in=6))
        with mock.patch.object(bot.log, "info") as info:
            bot.h99_build_timing()
        self.assertEqual(bot.allocation.needs.idle_share, shelter.IDLE_COST)
        said = [c for c in info.call_args_list if c.args[1].startswith("H99 build timing")]
        self.assertEqual(len(said), 1)
        self.assertEqual((said[0].kwargs["ready_in"], said[0].kwargs["short"]), (6, 2))


class EnoughOnHandTest(unittest.TestCase):
    """H99 rev 2, principle (e): a strike that can go now goes with enough on hand - b1039 Zariqum stood "now
    2,300-3,200 with 3, best 3,000-4,850 in 2 with 5" for 20 turns; b1050 s1 Osaka "now 3,958 with 3, best 4,487 in
    3 with 6" five turns, waiting for a unit boxed in."""

    def test_the_margin_widens_with_the_turns_the_promise_stood(self) -> None:
        self.assertAlmostEqual(shelter.enough_margin(0), shelter.ENOUGH_MARGIN)
        self.assertAlmostEqual(shelter.enough_margin(1), shelter.ENOUGH_MARGIN + shelter.ENOUGH_STUCK)
        self.assertAlmostEqual(shelter.enough_margin(40), shelter.ENOUGH_MAX)

    def test_a_timing_with_a_wider_margin_strikes_now(self) -> None:
        from strategist import operation
        t = operation.Timing(3, 4487.0, 3958.0, 3, 6)
        self.assertFalse(t.strike_now)                                # 3,958 short of 4,487 by more than a tenth
        self.assertTrue(replace(t, margin=0.25).strike_now)
        self.assertFalse(replace(t, now=0.0, best=10.0, margin=0.5).strike_now)   # nothing in hand never goes now
        self.assertFalse(replace(t, ready_now=0, margin=0.5).strike_now)

    def run_enough(self, promise: "tuple[int, int, int] | None"):
        """`promise`: (turns from now, when, missed) - the strike's promise as strikes_due last kept it."""
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        if promise is not None:
            bot.strike_promises = {trondheim: (bot.belief.turn + promise[0], promise[1], promise[2])}
        t = operation.Timing(2, 3000.0, 2000.0, 1, 2)            # a third short: waits at the usual margin
        with mock.patch.object(bot.log, "info") as info:
            got = bot.h99_enough(bot.campaign, t)
        return bot, got, info

    def test_proto_strikes_once_the_promise_stood_and_says_so(self) -> None:
        bot, got, info = self.run_enough((-1, 2, 1))       # "in 2" the turn before too: stood a second turn
        self.assertTrue(got.strike_now)
        self.assertAlmostEqual(got.margin, shelter.enough_margin(2))
        self.assertEqual(info.call_args.kwargs["stuck"], 2)
        self.assertIn("H99 enough on hand: Trondheim", info.call_args.args[1])

    def test_proto_waits_while_the_promise_comes_nearer(self) -> None:
        bot, got, info = self.run_enough((-1, 3, 0))       # "in 3" the turn before: coming on
        self.assertFalse(got.strike_now)
        info.assert_not_called()

class Rev3Test(unittest.TestCase):
    """H99 rev 3 (the user, 2026-11-22: "troops shall be at work - standing and waiting is sometimes necessary, but it
    is not productive"): loans between campaigns, the idle price in the choices and the builds, a staging point about
    five tiles out."""

    def test_the_idle_price_is_upkeep_and_the_work_lost(self) -> None:
        from strategist import operation
        self.assertAlmostEqual(shelter.idle_price(40), operation.UPKEEP + shelter.IDLE_COST * 40)
        self.assertAlmostEqual(shelter.idle_price(-5), operation.UPKEEP)

    def test_a_lent_unit_is_back_the_turn_after_the_borrowers_strike_and_its_walk(self) -> None:
        self.assertEqual(shelter.loan_back(2, 3.0, 1), 2 + 1 + 3)
        self.assertEqual(shelter.loan_back(2, 0.0, 1), 3)
        self.assertGreater(shelter.loan_back(1, float("inf"), 1), 15)

    @staticmethod
    def loan(gain: float, loss: float, idle: float = 0.0, before: int = 5, after: int = 2, eta: int = 2,
             best: float = 1000.0) -> shelter.Loan:
        return shelter.Loan(1, Position(1, 1), Position(2, 2), gain, loss, idle, best, before, after, eta)

    def test_a_loan_goes_where_the_borrower_strikes_sooner_and_gains_beyond_the_margin(self) -> None:
        self.assertTrue(self.loan(300.0, 0.0).pays)                 # the lender early in a long build-up: no loss
        self.assertTrue(self.loan(300.0, 200.0).pays)               # 300 > 1.15 x 200
        self.assertFalse(self.loan(220.0, 200.0).pays)              # within the margin: a small campaign does not
                                                                    # strip a larger one for nothing
        self.assertTrue(self.loan(220.0, 200.0, idle=20.0).pays)    # ... unless the idle turns saved tip it
        self.assertFalse(self.loan(300.0, 0.0, after=5).pays)       # no sooner: no loan
        self.assertFalse(self.loan(300.0, 0.0, eta=3).pays)         # the unit not there by the sooner strike
        self.assertFalse(self.loan(30.0, 0.0).pays)                 # the estimates' noise (below 5 % of 1,000)
        self.assertFalse(self.loan(0.0, -50.0, idle=10.0).pays)     # nothing gained by the borrower

    def test_the_staging_point_lies_clear_of_the_city_where_the_advance_allows(self) -> None:
        near = City("Antium", Position(24, 20), 4, T("Warriors"), 0, 0)   # beside Sparta (26, 20)
        far = City("Veii", Position(20, 24), 4, T("Warriors"), 0, 0)
        b = belief(world(cities=[near, far], known=[SPARTA], powers=AT_WAR))
        way = ProtoTest.ways(b, SPARTA.position)[SPARTA.position]
        self.assertEqual(b.distance(near.position, SPARTA.position), 1)
        p, kind = shelter.staging_point(b, SPARTA.position, way, 3)
        # a city one tile off is no staging point (two at least); a fast force stages clear of the walls
        self.assertNotEqual(p, near.position)
        self.assertGreaterEqual(b.distance(p, SPARTA.position), 3)
        # an enemy seen beside the staging point moves it
        from civ2bot.kit import Sighting
        assert p is not None
        seen = replace(b, sightings=(*b.sightings, Sighting(U("Legion"), 2, p, False, b.turn)))
        self.assertNotEqual(shelter.staging_point(seen, SPARTA.position, way, 3)[0], p)

    def test_a_slow_force_stages_nearer_than_five_tiles_rather_than_walk_four_turns_in(self) -> None:
        bare = belief(world(known=[SPARTA]))
        way = ProtoTest.ways(bare, SPARTA.position)[SPARTA.position]
        p, kind = shelter.staging_point(bare, SPARTA.position, way, 1)
        self.assertEqual(kind, "ground")
        assert p is not None
        self.assertTrue(2 <= bare.distance(p, SPARTA.position) < shelter.STAGE_TILES)

    def test_the_force_waits_at_the_staging_point_before_a_shelter_nearer_the_city(self) -> None:
        antium = City("Antium", Position(24, 22), 4, T("Warriors"), 0, 0)    # two tiles from Sparta
        cannon = unit(1, "Catapult", 20, 20)                                  # in Rome
        b = belief(world(units=[cannon], cities=[ROME, antium], known=[SPARTA]))
        ways = ProtoTest.ways(b, SPARTA.position)
        stage = shelter.staging_point(b, SPARTA.position, ways[SPARTA.position], 1)[0]
        w = shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 9)], ways)[1]
        self.assertEqual((w.choice, w.tile), (Choice.SHELTER, stage))

    def test_a_unit_with_no_shelter_spreads_to_a_tile_it_pillages(self) -> None:
        """Land Sparta works, improved: the waiting unit's turn is a turn of work (tactics._pillage on arrival)."""
        farm = Position(23, 21)
        wmap = land()
        wmap = replace(wmap, tiles={**wmap.tiles, farm: replace(wmap.tiles[farm],
                                                                improvements=frozenset({Improvement.IRRIGATION}))})
        stack = [unit(i, "Catapult", 24, 20) for i in (1, 2)]
        b = belief(world(units=stack, known=[SPARTA], wmap=wmap, powers=AT_WAR))
        self.assertTrue(shelter.pillageable(b, farm))
        self.assertFalse(shelter.pillageable(belief(world(units=stack, known=[SPARTA], wmap=wmap)), farm))   # at peace
        self.assertFalse(shelter.pillageable(b, Position(23, 19)))
        got = shelter.place(b, [Waiter(u, SIEGE, SPARTA.position, 1, 4) for u in stack], ProtoTest.ways(b, SPARTA.position))
        spoil = [w for w in got.values() if w.reason is Reason.PILLAGE]
        self.assertEqual([(w.choice, w.tile) for w in spoil], [(Choice.SPREAD, farm)])   # one a tile

    def test_land_a_treaty_partners_city_may_work_is_not_pillaged(self) -> None:
        """Rev 4: a tile within two of a war enemy's city and of a city of a people at peace with us is left alone -
        by the waiting spread (pillageable) and by tactics._pillage alike (the first city found decided it)."""
        from strategist.tactics import pillage_owner
        farm = Position(24, 20)                                   # two from Sparta (26, 20) and from Thebes (22, 20)
        wmap = land()
        wmap = replace(wmap, tiles={**wmap.tiles, farm: replace(wmap.tiles[farm],
                                                                improvements=frozenset({Improvement.IRRIGATION}))})
        thebes = KnownCity("Thebes", Position(22, 20), 3, 5)
        peace = [*AT_WAR, ForeignPower(3, People(3, "Thebans", "Theban", ""), frozenset({Treaty.PEACE}), None)]
        war = [*AT_WAR, ForeignPower(3, People(3, "Thebans", "Theban", ""), frozenset({Treaty.WAR}), None)]
        for known in ([thebes, SPARTA], [SPARTA, thebes]):        # whichever the game lists first
            b = belief(world(known=known, wmap=wmap, powers=peace))
            self.assertIsNone(pillage_owner(b, farm))
            self.assertFalse(shelter.pillageable(b, farm))
        both = belief(world(known=[thebes, SPARTA], wmap=wmap, powers=war))
        self.assertTrue(shelter.pillageable(both, farm))
        self.assertIn(pillage_owner(both, farm), (2, 3))
        alone = belief(world(known=[SPARTA], wmap=wmap, powers=AT_WAR))
        self.assertEqual(pillage_owner(alone, farm), 2)

    def test_the_staging_point_of_the_turn_before_is_kept_against_a_near_equal_one(self) -> None:
        """Rev 4 (b1050 Madrid t401-t417): the waiters do not walk to and fro between points priced about alike."""
        bare = belief(world(known=[SPARTA]))
        way = ProtoTest.ways(bare, SPARTA.position)[SPARTA.position]
        p, _ = shelter.staging_point(bare, SPARTA.position, way, 1)
        assert p is not None
        others = [q for q in bare.within(SPARTA.position, shelter.SHELTER_REACH)
                  if q != p and 2 <= bare.distance(q, SPARTA.position)
                  and bare.distance(q, SPARTA.position) == bare.distance(p, SPARTA.position)]
        assert others
        q = others[0]
        self.assertEqual(shelter.staging_point(bare, SPARTA.position, way, 1, keep=q)[0], q)
        self.assertEqual(shelter.staging_point(bare, SPARTA.position, way, 1, keep=None)[0], p)

    def test_a_build_that_would_idle_is_charged_the_idle_price_too(self) -> None:
        from strategist import broker, operation
        from strategist.strategy import Weights
        w = Weights()
        early = broker.timely(10.0, w, 2.0, 2.0, 10, 0.0)
        idle = broker.timely(10.0, w, 2.0, 2.0, 10, 1.6)
        self.assertAlmostEqual(early - idle, 1.6 * 6 * w.shields)                # six turns it would stand idle
        self.assertEqual(broker.timely(10.0, w, 2.0, 2.0, 4, 1.6), broker.timely(10.0, w, 2.0, 2.0, 4, 0.0))
        self.assertEqual(broker.timely(10.0, w, 2.0, 2.0, None, 1.6), broker.timely(10.0, w, 2.0, 2.0, None))
        self.assertAlmostEqual(operation.waiting_cost(2.0, 2.0, 10), operation.UPKEEP * 6)


class LendTest(unittest.TestCase):
    """H99 rev 3 in the bot: a waiting attacker of the Trondheim campaign, early in its build-up, lent to the side
    campaign on Bergen that strikes sooner with it (bot.h99_lend)."""
    BERGEN = Position(26, 26)

    def setup(self, b_after: tuple[int, float] = (3, 1500.0),
              a_after: tuple[int, float] = (9, 990.0)):
        from unittest import mock
        from strategist import campaign, campaigns, operation
        from strategist.campaigns import Kind, Phase
        from civ2bot.world import KnownCity
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        w = bot.belief.world
        bot.belief = replace(bot.belief, world=replace(w, known_cities=w.known_cities + (KnownCity("Bergen", self.BERGEN, 3, 3),)))
        side = campaign.Campaign("Bergen", self.BERGEN, 3, Position(20, 20), Position(25, 25), 2, campaign.Stage.MARCH,
                                 95, 99, value=800.0)
        bot.campaigns = {7: campaigns.Campaign(7, campaigns.Goal(Kind.CONQUEST, 3), campaigns.Target(self.BERGEN, "Bergen", 95),
                                               Phase.CLOSE, 95, 95, operation=side)}
        b = bot.belief
        st = b.stats(cannons[0])
        assert st is not None
        a_force = [operation.Arrival(5, st, 0), operation.Arrival(6, st, 0)]
        b_force = [operation.Arrival(8, st, 4)]
        a_t = operation.Timing(8, 1000.0, 0.0, 0, 4)          # Trondheim: a long build-up, its strike 8 turns off
        b_t = operation.Timing(5, 1000.0, 0.0, 0, 1)          # Bergen: one more man and it strikes far sooner
        ways = {trondheim: b.travel(trondheim, 40.0, free=frozenset({3})),
                self.BERGEN: b.travel(self.BERGEN, 40.0, free=frozenset({3}))}

        def reckon(c, everyone):
            if c.target == trondheim:
                return (None, a_t, [], ways[trondheim], 40.0, b.continent(trondheim), a_force)
            return (None, b_t, [], ways[self.BERGEN], 40.0, b.continent(self.BERGEN), b_force)

        def decide(c, g, force):
            if c.target == self.BERGEN:
                return operation.Timing(b_after[0], b_after[1], 0.0, 0, len(force))
            return operation.Timing(a_after[0], a_after[1], 0.0, 0, len(force))
        patches = [mock.patch.object(bot, "_reckon", side_effect=reckon),
                   mock.patch.object(bot, "_decide_on", side_effect=decide)]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        return bot, cannons, trondheim

    def test_a_waiting_unit_is_lent_to_the_campaign_one_man_short(self) -> None:
        from unittest import mock
        bot, cannons, trondheim = self.setup()
        with mock.patch.object(bot.log, "info") as info:
            bot.h99_lend()
        lines = [c for c in info.call_args_list if c.args[1].startswith("H99 loan:")]
        self.assertEqual(len(lines), 1)                       # one is enough: Bergen strikes in 3 with it
        k = lines[0].kwargs
        self.assertEqual((k["borrower"], k["lender"], k["when_before"], k["when_after"]), (self.BERGEN, trondheim, 5, 3))
        self.assertAlmostEqual(k["gain"], 500.0)
        self.assertAlmostEqual(k["loss"], 10.0)
        self.assertEqual(k["margin"], shelter.LOAN_MARGIN)
        lent = k["unit"]
        self.assertEqual(bot.assignments[lent].task.aim, self.BERGEN)
        self.assertEqual(bot.h99_loans[lent], (trondheim, self.BERGEN, bot.belief.turn))
        self.assertEqual(bot.timings_read[self.BERGEN][1].when, 3)
        # the turn after, Bergen's campaign over: the loan ends and says where the unit went
        bot.campaigns = {}
        bot.belief = replace(bot.belief, turn=bot.belief.turn + 1)
        with mock.patch.object(bot.log, "info") as info:
            bot.h99_lend()
        ended = [c for c in info.call_args_list if c.args[1].startswith("H99 loan ended")]
        self.assertEqual(ended[0].kwargs["why"], "its campaign ended")
        self.assertEqual(bot.h99_loans, {})

    def test_no_loan_where_the_lender_loses_more(self) -> None:
        from unittest import mock
        bot, cannons, trondheim = self.setup(b_after=(3, 1100.0), a_after=(9, 900.0))
        with mock.patch.object(bot.log, "info") as info:
            bot.h99_lend()
        self.assertFalse([c for c in info.call_args_list if c.args[1].startswith("H99 loan")])
        self.assertTrue(all(a.task.aim == trondheim for a in bot.assignments.values()))

class Rev5Test(unittest.TestCase):
    """H99 rev 5 (the user, 2026-11-22: "troops shall be at work"): a treaty's hold priced (hold / release / a break
    timed to the force), short raids and guard posts while waiting, the minimal mix by type."""

    def test_a_reliable_partners_peace_releases_the_force_and_a_short_pause_holds_it(self) -> None:
        """b1050 Madrid: a sneak under the Spaniards' peace (hazard 0.0014) stood with all its force at the staging
        city for dozens of turns, 103 idle unit-turns."""
        reliable = shelter.end_weight(0.0014, shelter.TREATY_HORIZON)
        short = shelter.end_weight(0.07, shelter.TREATY_HORIZON)
        self.assertAlmostEqual(reliable, 0.04, delta=0.01)
        self.assertAlmostEqual(short, 0.69, delta=0.02)
        kw = dict(expected=shelter.TREATY_HORIZON, when=5, idle=17.0, watch=3.4, delay=3000.0, go_ahead=-100.0)
        held = shelter.TreatyHold(ends=reliable, **kw)              # type: ignore[arg-type]
        self.assertEqual(held.beyond, 95)
        self.assertIsNone(held.break_value)
        self.assertIs(held.choice, shelter.HoldChoice.RELEASE)
        self.assertGreater(held.release_value, held.hold_value)
        self.assertIs(shelter.TreatyHold(ends=short, **kw).choice, shelter.HoldChoice.HOLD)  # type: ignore[arg-type]

    def test_a_cease_fire_near_its_end_is_held_and_the_force_s_assembly_is_no_choice(self) -> None:
        ends = shelter.end_weight(0.0, shelter.TREATY_HORIZON, truce_left=11)
        self.assertAlmostEqual(ends, 0.97 ** 11)
        th = shelter.TreatyHold(11, 5, ends, 17.0, 3.4, 3000.0, None)
        self.assertIs(th.choice, shelter.HoldChoice.HOLD)
        self.assertIs(replace(th, when=12).choice, shelter.HoldChoice.ASSEMBLY)

    def test_the_break_the_go_ahead_allows_is_chosen_and_timed_to_the_force(self) -> None:
        th = shelter.TreatyHold(100, 5, 0.04, 17.0, 3.4, 3000.0, 50.0)
        self.assertEqual((th.choice, th.break_value), (shelter.HoldChoice.BREAK, 50.0))
        self.assertFalse(shelter.break_timed(3, False, 4))           # b1044 Viborg: "strike in 3-9" under the treaty
        self.assertTrue(shelter.break_timed(1, False, 4))            # beside the city by the next turn
        self.assertTrue(shelter.break_timed(0, True, 2))
        self.assertFalse(shelter.break_timed(0, False, 0))           # no force: nothing to break for

    def test_the_expected_hold(self) -> None:
        self.assertEqual(shelter.expected_hold(7, 700.0), 7)
        self.assertEqual(shelter.expected_hold(None, 700.0), shelter.TREATY_HORIZON)
        self.assertEqual(shelter.expected_hold(None, 12.5), 12)
        self.assertEqual(shelter.expected_hold(None, None), shelter.TREATY_HORIZON)

    def bot(self):
        from unittest import mock
        return WaitingStandsTest.force(Treaty.PEACE)

    def test_the_bot_releases_a_force_held_by_a_reliable_peace_keeping_a_watch(self) -> None:
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, _ = self.bot()
        t = operation.Timing(5, 1000.0, 0.0, 0, 2)
        shares = {5: 500.0, 6: 500.0}
        with mock.patch.object(bot, "attack_worth", return_value=-50.0), mock.patch.object(bot.log, "info") as info:
            got = bot.h99_treaty_hold(bot.campaign, t, None, [], dict(shares))
        line = info.call_args
        self.assertTrue(line.args[1].startswith("H99 treaty hold Trondheim: release"))
        self.assertEqual((line.kwargs["choice"], line.kwargs["go_ahead"], line.kwargs["force"]), ("release", -50.0, 2))
        self.assertEqual(got, {5: 500.0})                           # the watch kept, the other released
        self.assertTrue(bot.h99_released_now(trondheim))
        # the go-ahead's terms named on the line (b1215 s2 Malaga: begun at "war 1290", its go-ahead -395 every turn)
        bot.h99_treaty_said = {}

        def worth(people: object, said: bool = True) -> float:
            bot.go_ahead_terms = {"operation": 900.0, "held": 900.0, "war": 600.0, "new_front": 350.0, "word": 0.0,
                                 "senate": 0.0}
            return -50.0
        with mock.patch.object(bot, "attack_worth", side_effect=worth), mock.patch.object(bot.log, "info") as info:
            bot.h99_treaty_hold(bot.campaign, t, None, [], dict(shares))
        self.assertIn("not allowed (-50 = the campaign 900, held 900 - war 600 - new front 350 - word 0 - senate 0)",
                      info.call_args.args[1])
        self.assertEqual(info.call_args.kwargs["go_ahead_terms"]["new_front"], 350.0)
        # the go-ahead allows the break: the force stays whole, the break timed to it
        bot.h99_treaty_said = {}
        with mock.patch.object(bot, "attack_worth", return_value=50.0), mock.patch.object(bot.log, "info") as info:
            got = bot.h99_treaty_hold(bot.campaign, t, None, [], dict(shares))
        self.assertEqual(info.call_args.kwargs["choice"], "break")
        self.assertEqual(got, shares)
        self.assertFalse(bot.h99_released_now(trondheim))

    def test_the_break_waits_until_the_force_stands_beside_the_city_next_turn(self) -> None:
        from strategist import operation
        bot, cannons, trondheim, _ = self.bot()
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(4, 1000.0, 0.0, 0, 2))}
        self.assertIn("in 4", bot.h99_break_gate(3, 5) or "")
        self.assertIsNone(bot.h99_break_gate(3, 99))                 # not one of the campaign's: as before
        bot.timings_read = {trondheim: (bot.belief.turn, operation.Timing(1, 1000.0, 0.0, 0, 2))}
        self.assertIsNone(bot.h99_break_gate(3, 5))

    def test_a_waiting_unit_raids_a_weak_enemy_in_the_open_and_is_back_in_time(self) -> None:
        from civ2bot.world import SightedUnit
        armor = unit(1, "Horsemen", 16, 20)
        foe = SightedUnit(U("Warriors"), Position(20, 20), 2, False, 0)     # two tiles off, Spartans at war
        b = belief(world(units=[armor], known=[SPARTA], sighted=[foe], powers=AT_WAR))
        ways = ProtoTest.ways(b, SPARTA.position)
        w = shelter.place(b, [Waiter(armor, SIEGE, SPARTA.position, 2, 6)], ways)[1]
        self.assertEqual((w.choice, w.reason, w.foe), (Choice.SPREAD, Reason.RAID, foe.position))
        self.assertEqual(b.distance(w.tile, foe.position), 1)
        self.assertGreaterEqual(w.odds, shelter.RAID_ODDS)
        self.assertTrue(w.moves)
        # the strike too near to be back in time: no raid
        w = shelter.place(b, [Waiter(armor, SIEGE, SPARTA.position, 2, 3)], ways)[1]
        self.assertIsNot(w.reason, Reason.RAID)
        # a people at peace: no raid
        peace = [ForeignPower(2, People(2, "Spartans", "Spartan", ""), frozenset({Treaty.PEACE}), None)]
        bp = belief(world(units=[armor], known=[SPARTA], sighted=[foe], powers=peace))
        w = shelter.place(bp, [Waiter(armor, SIEGE, SPARTA.position, 2, 6)], ProtoTest.ways(bp, SPARTA.position))[1]
        self.assertIsNot(w.reason, Reason.RAID)

    def test_a_raider_beside_its_enemy_attacks_it_on_the_shelter_leg(self) -> None:
        """The raid's leg is the shelter's (waiting_task): tactics' own attack takes the fight once beside it."""
        from civ2bot.world import SightedUnit
        horse = unit(1, "Horsemen", 18, 20)
        foe = SightedUnit(U("Warriors"), Position(20, 20), 2, False, 0)
        b = belief(world(units=[horse], known=[SPARTA], sighted=[foe], powers=AT_WAR))
        task = Task(TaskKind.ATTACK, horse.position, SPARTA.position, 0, SPARTA.position, leg=shelter.SHELTER_LEG)
        got = act(task, horse, {UnitAction.FORTIFY, UnitAction.SKIP_TURN}, b)
        self.assertIsInstance(got[0], Step)
        self.assertIn("attack at odds", got[0].why)

    def test_a_raid_is_not_made_at_poor_odds(self) -> None:
        from civ2bot.world import SightedUnit
        horse = unit(1, "Horsemen", 19, 21)
        foe = SightedUnit(U("Phalanx"), Position(20, 20), 2, False, 0)       # beside it, fortified: 2 against 3
        b = belief(world(units=[horse], known=[SPARTA], sighted=[foe], powers=AT_WAR))
        w = shelter.place(b, [Waiter(horse, SIEGE, SPARTA.position, 2, 9)], ProtoTest.ways(b, SPARTA.position))[1]
        self.assertIsNot(w.reason, Reason.RAID)

    def test_a_waiting_unit_fortifies_a_guard_post_on_the_hill_before_the_staging_city(self) -> None:
        hill = Position(19, 21)
        wmap = land()
        from civ2bot.world import Terrain
        wmap = replace(wmap, tiles={**wmap.tiles, hill: replace(wmap.tiles[hill], terrain=Terrain.HILLS)})
        armor = unit(1, "Legion", 20, 20)                             # in Rome, the staging city
        cannon = unit(2, "Catapult", 20, 20)                          # defence 1: stays inside
        b = belief(world(units=[armor, cannon], cities=[ROME], known=[SPARTA], wmap=wmap))
        ways = ProtoTest.ways(b, SPARTA.position)
        self.assertEqual(shelter.staging_point(b, SPARTA.position, ways[SPARTA.position], 1)[0], ROME.position)
        got = shelter.place(b, [Waiter(armor, SIEGE, SPARTA.position, 1, 6),
                                Waiter(cannon, SIEGE, SPARTA.position, 1, 6)], ways, posts=[hill])
        self.assertEqual((got[1].choice, got[1].reason, got[1].tile), (Choice.SPREAD, Reason.FORTIFY, hill))
        self.assertIsNot(got[2].reason, Reason.FORTIFY)
        # open ground is no post worth standing alone on
        flat = belief(world(units=[armor], cities=[ROME], known=[SPARTA]))
        w = shelter.place(flat, [Waiter(armor, SIEGE, SPARTA.position, 1, 6)], ProtoTest.ways(flat, SPARTA.position),
                          posts=[hill])[1]
        self.assertIsNot(w.reason, Reason.FORTIFY)

    def test_the_minimal_mix_leaves_out_the_dear_attackers_the_strike_does_not_need(self) -> None:
        from strategist import operation, strike
        from tests.test_strategist import _stats
        warriors = _stats("Warriors", 1, 1, hp=1, cost=10)
        g = strike.Garrison((strike.Defender(warriors),))
        armor = _stats("Armor", 10, 5, hp=3, cost=80)
        legion = _stats("Legion", 4, 2, hp=1, cost=40)
        ready = [operation.Arrival(1, armor, 0), operation.Arrival(2, armor, 0), operation.Arrival(3, legion, 0)]
        mix = operation.minimal_mix(g, ready, 1000.0, 0)
        self.assertLess(len(mix), len(ready))
        self.assertLess(sum(a.stats.cost for a in mix), 200)
        whole = operation.value_at(g, ready, 1000.0, 0)
        self.assertGreaterEqual(operation.value_at(g, list(mix), 1000.0, 0),
                                whole - operation.MIX_MARGIN * abs(whole))


if __name__ == "__main__":
    unittest.main()


class RestandTest(unittest.TestCase):
    """H99 rev 6: another stand beside the city for an attacker whose own the zones of control bar (b1050 Madrid)."""

    @staticmethod
    def passable(b):
        return lambda q: (t := b.tile(q)) is not None and t.terrain.is_land and q not in b.foreign_occupied

    def test_another_tile_beside_the_city_that_the_unit_reaches(self) -> None:
        cannon = unit(1, "Catapult", 20, 20)
        b = belief(world(units=[cannon], known=[SPARTA], powers=AT_WAR))
        got = shelter.restand(b, cannon, SPARTA.position, SIEGE, self.passable(b))
        assert got is not None
        q, way = got
        self.assertEqual(b.distance(q, SPARTA.position), 1)
        self.assertNotEqual(q, SIEGE)
        self.assertEqual(way[-1], q)
        self.assertEqual(b.distance(way[0], cannon.position), 1)
        # standing beside the city already: it stays
        here = unit(1, "Catapult", 25, 19)
        b2 = belief(world(units=[here], known=[SPARTA], powers=AT_WAR))
        self.assertEqual(shelter.restand(b2, here, SPARTA.position, SIEGE, self.passable(b2)), (here.position, ()))

    def test_none_where_the_zones_hold_the_unit_where_it_stands(self) -> None:
        from civ2bot.world import SightedUnit
        cannon = unit(1, "Catapult", 20, 20)
        foes = [SightedUnit(U("Warriors"), Position(x, y), 2, False, 0)
                for x, y in ((18, 20), (22, 20), (20, 18), (20, 22))]
        b = belief(world(units=[cannon], known=[SPARTA], sighted=foes, powers=AT_WAR))
        self.assertIsNone(shelter.restand(b, cannon, SPARTA.position, SIEGE, self.passable(b)))

    def bot(self):
        from unittest import mock
        return WaitingStandsTest.force(Treaty.WAR)

    def test_the_bot_restands_the_barred_attacker_and_keeps_its_task(self) -> None:
        from types import SimpleNamespace
        from unittest import mock
        bot, cannons, trondheim, siege = self.bot()
        moved = replace(cannons[0], position=Position(25, 19))
        a = bot.assignments[5]
        with mock.patch.object(shelter, "restand", return_value=(moved.position, ())), \
                mock.patch.object(bot.log, "info") as info:
            self.assertTrue(bot._h99_restand(SimpleNamespace(unit=moved), siege, a, lambda q: True))
        self.assertTrue(info.call_args.args[1].startswith("H99 restand: #5"))
        self.assertEqual(bot.assignments[5].task.target, moved.position)
        self.assertEqual(bot.assignments[5].task.city, trondheim)
        self.assertTrue(bot.held.recent(5, bot.belief.turn))

    def test_no_stand_reached_holds_the_task_counted_no_arrival(self) -> None:
        from types import SimpleNamespace
        from unittest import mock
        bot, cannons, trondheim, siege = self.bot()
        far = replace(cannons[0], position=Position(20, 20))
        a = bot.assignments[5]
        with mock.patch.object(shelter, "restand", return_value=None), mock.patch.object(bot.log, "info") as info:
            self.assertTrue(bot._h99_restand(SimpleNamespace(unit=far), siege, a, lambda q: True))
        self.assertTrue(info.call_args.kwargs["holds"])
        self.assertIs(bot.assignments[5], a)                         # the task kept
        self.assertIn(5, {u for u, _ in bot.march_boxed.holding(bot.belief.turn)})
        self.assertTrue(bot.held.recent(5, bot.belief.turn))

class Rev7Test(unittest.TestCase):
    """H99 rev 7: the attackers beyond the strike's minimal mix offered what they add at the margin (b1045 s2 Trapezus
    t507-t508: "minimal mix 4 of 20 (200 of 1120 shields)")."""

    @staticmethod
    def strike():
        from strategist import operation, strike
        from tests.test_strategist import _stats
        warriors = _stats("Warriors", 1, 1, hp=1, cost=10)
        g = strike.Garrison((strike.Defender(warriors),))
        armor = _stats("Armor", 10, 5, hp=3, cost=80)
        legion = _stats("Legion", 4, 2, hp=1, cost=40)
        ready = [operation.Arrival(5, armor, 0), operation.Arrival(6, armor, 0), operation.Arrival(7, legion, 0)]
        return g, ready

    def test_the_extras_are_worth_what_they_add(self) -> None:
        from strategist import operation
        g, ready = self.strike()
        mix, extras, each = operation.mix_extras(g, ready, 1000.0, 0)
        self.assertTrue(extras)
        self.assertEqual({a.uid for a in mix} | {a.uid for a in extras}, {5, 6, 7})
        whole = operation.value_at(g, ready, 1000.0, 0)
        gap = whole - operation.value_at(g, list(mix), 1000.0, 0)
        self.assertAlmostEqual(each, max(0.0, gap) / len(extras))
        self.assertLess(each, whole / len(ready))                 # less than the even share of the strike
        # nothing beyond the mix: nothing to cut
        self.assertEqual(operation.mix_extras(g, list(mix), 1000.0, 0)[1:], ((), 0.0))

    def bot(self):
        from unittest import mock
        return WaitingStandsTest.force(Treaty.WAR)

    def test_the_bot_cuts_the_extras_share_once_the_gap_has_stood(self) -> None:
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, _ = self.bot()
        g, ready = self.strike()
        t = operation.Timing(0, 900.0, 900.0, 3, 3, taken=0.9)
        shares = {5: 300.0, 6: 300.0, 7: 300.0}
        with mock.patch.object(bot.log, "info") as info:
            first = bot.h99_mix_release(bot.campaign, g, t, list(ready), dict(shares))
        self.assertEqual(first, shares)                           # one turn's reading: nothing acted on
        self.assertFalse([c for c in info.call_args_list if c.args[1].startswith("H99 mix release")])
        self.assertEqual(bot.h99_beyond_mix(trondheim), frozenset())
        bot.belief = replace(bot.belief, turn=bot.belief.turn + 1)
        with mock.patch.object(bot.log, "info") as info:
            second = bot.h99_mix_release(bot.campaign, g, t, list(ready), dict(shares))
        lines = [c for c in info.call_args_list if c.args[1].startswith("H99 mix release")]
        self.assertEqual(len(lines), 1)
        k = lines[0].kwargs
        self.assertEqual(k["held"], shelter.MIX_STABLE)
        cut = set(k["cut"])
        self.assertTrue(cut)
        self.assertEqual(bot.h99_beyond_mix(trondheim), frozenset(cut))
        for uid in cut:
            self.assertAlmostEqual(second[uid], k["each"], delta=0.1)
            self.assertLess(second[uid], shares[uid])
        for uid in set(shares) - cut:
            self.assertEqual(second[uid], shares[uid])            # the mix keeps its share
        # a turn missed: the count begins again
        bot.belief = replace(bot.belief, turn=bot.belief.turn + 2)
        self.assertEqual(bot.h99_mix_release(bot.campaign, g, t, list(ready), dict(shares)), shares)

    def test_an_overseas_strike_is_left_as_it_is(self) -> None:
        from strategist import operation
        bot, cannons, trondheim, _ = self.bot()
        bot.campaign = replace(bot.campaign, overseas=True)
        g, ready = self.strike()
        t = operation.Timing(0, 900.0, 900.0, 3, 3)
        shares = {5: 300.0, 6: 300.0, 7: 300.0}
        for _ in range(3):
            self.assertEqual(bot.h99_mix_release(bot.campaign, g, t, list(ready), dict(shares)), shares)
            bot.belief = replace(bot.belief, turn=bot.belief.turn + 1)

class Rev8Test(unittest.TestCase):
    """H99 rev 8: the minimal mix cut only from a strike in hand, its upkeep the force's whatever the mix (b1069 s1
    Lutetia "2 of 3 beyond the mix of 1, offered 0, the strike in 13"), and no shelter stacked beyond what the game
    lets us pick (b1061 s1 Frankfurt's fortress stack of 11-12)."""

    def test_a_strike_not_in_hand_has_nothing_cut(self) -> None:
        from strategist import operation
        from unittest import mock
        bot, cannons, trondheim, _ = WaitingStandsTest.force(Treaty.WAR)
        g, ready = Rev7Test.strike()
        shares = {5: 300.0, 6: 300.0, 7: 300.0}
        for t in (operation.Timing(shelter.MIX_WHEN + 1, 900.0, 0.0, 0, 3, taken=0.9),    # too far off
                  operation.Timing(0, 900.0, 900.0, 3, 3, taken=shelter.MIX_TAKEN / 2)):  # too unlikely
            for _ in range(shelter.MIX_STABLE + 1):
                self.assertEqual(bot.h99_mix_release(bot.campaign, g, t, list(ready), dict(shares)), shares)
                bot.belief = replace(bot.belief, turn=bot.belief.turn + 1)
            self.assertEqual(bot.h99_beyond_mix(trondheim), frozenset())

    def test_the_upkeep_of_a_standing_force_does_not_shrink_its_mix(self) -> None:
        from strategist import operation
        g, ready = Rev7Test.strike()
        for t in (0, 5, 12):
            lean = operation.minimal_mix(g, ready, 1000.0, t)
            whole = operation.minimal_mix(g, ready, 1000.0, t, fielded=len(ready))
            self.assertGreaterEqual(len(whole), len(lean))

    def test_a_full_staging_point_is_passed_over(self) -> None:
        antium = City("Antium", Position(24, 22), 4, T("Warriors"), 0, 0)
        cannon = unit(1, "Catapult", 20, 20)
        b = belief(world(units=[cannon], cities=[ROME, antium], known=[SPARTA]))
        ways = ProtoTest.ways(b, SPARTA.position)
        stage = shelter.staging_point(b, SPARTA.position, ways[SPARTA.position], 1)[0]
        self.assertEqual(b.world.stack_shown(ROME.position), CITY_PRESENT_ICONS)
        self.assertEqual(b.world.stack_shown(Position(30, 30)), STACK_DIALOG_ROWS)
        mover = unit(1, "Catapult", 21, 20) if stage == ROME.position else cannon
        full = [unit(100 + i, "Warriors", stage.x, stage.y) for i in range(b.world.stack_shown(stage))]
        b = belief(world(units=[mover, *full], cities=[ROME, antium], known=[SPARTA]))
        w = shelter.place(b, [Waiter(mover, SIEGE, SPARTA.position, 1, 9)], ProtoTest.ways(b, SPARTA.position))[1]
        self.assertNotEqual(w.tile, stage)


class Rev9Test(unittest.TestCase):
    """H99 rev 9: a treaty's hold keeps the campaign's minimal mix (and builds up to it) instead of releasing the
    whole force (b1057 s1 Edo, rev 7: "release, strike in 15, force 2" ten turns - no builds, no strike, no go-ahead;
    6-11 turns from the break to the strike after a full release)."""

    def test_keeping_the_mix_beats_a_full_release_on_a_pause_likely_to_end(self) -> None:
        th = shelter.TreatyHold(30, 5, 0.5, 17.0, 3.4, 50.0, -10.0, mix_idle=6.8)
        self.assertIs(th.choice, shelter.HoldChoice.KEEP_MIX)
        assert th.keep_mix_value is not None
        self.assertGreater(th.keep_mix_value, th.release_value)
        self.assertIs(replace(th, mix_idle=None).choice, shelter.HoldChoice.RELEASE)   # rev 5-8's choice

    def test_a_reliable_peace_still_releases_the_whole_force(self) -> None:
        th = shelter.TreatyHold(shelter.TREATY_HORIZON, 5, 0.0, 17.0, 3.4, 3000.0, -50.0, mix_idle=6.8)
        self.assertIs(th.choice, shelter.HoldChoice.RELEASE)

    def test_a_mix_as_large_as_the_force_is_never_kept_over_holding(self) -> None:
        th = shelter.TreatyHold(30, 5, 0.5, 17.0, 3.4, 50.0, -10.0, mix_idle=17.0)
        assert th.keep_mix_value is not None
        self.assertLess(th.keep_mix_value, th.hold_value)
        self.assertIsNot(th.choice, shelter.HoldChoice.KEEP_MIX)

    def test_the_bot_keeps_the_nearest_of_the_force_wanted_and_builds_none_beyond_it(self) -> None:
        from unittest import mock
        from strategist import operation
        bot, cannons, trondheim, _ = WaitingStandsTest.force(Treaty.PEACE)
        bot.campaign = replace(bot.campaign, force=1)
        t = operation.Timing(5, 1000.0, 0.0, 0, 2)
        shares = {5: 500.0, 6: 500.0}
        keep = property(lambda self: shelter.HoldChoice.KEEP_MIX)
        with mock.patch.object(shelter.TreatyHold, "choice", keep), \
                mock.patch.object(bot, "attack_worth", return_value=-50.0), mock.patch.object(bot.log, "info") as info:
            got = bot.h99_treaty_hold(bot.campaign, t, None, [], dict(shares))
        line = info.call_args
        self.assertEqual((line.kwargs["choice"], line.kwargs["mix_kept"], line.kwargs["mix_want"]), ("keep_mix", 1, 1))
        self.assertEqual(len(got), 1)
        self.assertTrue(bot.h99_released_now(trondheim))
        self.assertEqual(bot.h99_kept_mix_cap(trondheim), 0)
        # a hold read the next turn ends the kept mix
        bot.h99_treaty_said = {}
        with mock.patch.object(bot, "attack_worth", return_value=50.0), mock.patch.object(bot.log, "info"):
            self.assertEqual(bot.h99_treaty_hold(bot.campaign, t, None, [], dict(shares)), shares)
        self.assertIsNone(bot.h99_kept_mix_cap(trondheim))

class Rev10Test(unittest.TestCase):
    """H99 rev 10 (candidate (f)): a treaty's hold prices its mix and a turn's delay on the campaign's own force and
    the city's worth, not on the turn's best strike (b1076 s1 Paris t221-239, b1071 s2 New Larsa t420-447: the mix
    1 against 6-13 and the delay 42-484 against 2-4 as a strike was reckoned or not, and the choice flipped)."""

    def hold(self, t: "operation.Timing") -> dict[str, object]:
        from unittest import mock
        bot, _, _, _ = WaitingStandsTest.force(Treaty.PEACE)
        bot.campaign = replace(bot.campaign, force=3)
        with mock.patch.object(bot, "attack_worth", return_value=-50.0), \
                mock.patch.object(bot, "worth_of", return_value=2000.0), mock.patch.object(bot.log, "info") as info:
            bot.h99_treaty_hold(bot.campaign, t, None, [], {5: 500.0, 6: 500.0})
        return dict(info.call_args.kwargs)

    def test_the_mix_and_the_delay_stay_whether_a_strike_is_reckoned_or_not(self) -> None:
        struck = self.hold(operation.Timing(5, 9000.0, 0.0, 0, 1, waiting=2.0))
        none = self.hold(operation.Timing(operation.HORIZON, 0.0, 0.0, 0, 0, waiting=2.0))
        for line in (struck, none):
            self.assertEqual((line["mix_want"], line["mix_kept"], line["worth"]), (3, 2, 2000.0))
        self.assertEqual(struck["delay"], none["delay"])
        self.assertEqual(struck["delay"], round(operation.delay_cost_of(2000.0, 2.0), 1))

    def test_the_delay_is_the_worth_a_turn_later_and_the_turn_waited(self) -> None:
        t = operation.Timing(3, 700.0, 0.0, 0, 2, waiting=5.0)
        self.assertEqual(operation.delay_cost(t), operation.delay_cost_of(700.0, 5.0))
        self.assertEqual(operation.delay_cost_of(-100.0, 5.0), 5.0)
        self.assertGreater(operation.delay_cost_of(2000.0, 0.0), operation.delay_cost_of(1000.0, 0.0))


class Rev11Test(unittest.TestCase):
    """H99 rev 11 (pass 472): a treaty's hold is priced over the force that would stay - b1067 s2 Genoa t514 (#469 to a
    garrison paying 377 over its share 243), b1075 s2 t369-372 (four holds on the Sioux each over the same 9-20
    attackers, "0 took it" where they took a sibling's attack)."""

    def hold(self, tasks: "dict[int, tuple[TaskKind, float]]", timing: object = None) -> "tuple[dict[int, float], dict[str, object], object]":
        from unittest import mock
        from strategist.operations import Assignment
        bot, cannons, _, _ = WaitingStandsTest.force(Treaty.PEACE)
        bot.campaign = replace(bot.campaign, force=2)
        turn = bot.belief.turn
        for uid, (kind, value) in tasks.items():
            here = Position(20, 20)
            bot.assignments[uid] = Assignment(uid, U("Catapult"), Task(kind, here, here), value, turn, cannons[0].position)
        t = operation.Timing(2, 900.0, 0.0, 0, 2, waiting=2.0)
        over = mock.patch.object(bot, "_h99_timing_over", return_value=t)
        with mock.patch.object(bot, "attack_worth", return_value=-50.0), \
                mock.patch.object(bot, "worth_of", return_value=2000.0), mock.patch.object(bot.log, "info") as info, \
                over as timed:
            got = bot.h99_treaty_hold(bot.campaign, t, timing, [], {5: 500.0, 6: 500.0})  # type: ignore[arg-type]
        return got, dict(info.call_args.kwargs), timed

    def test_an_attacker_paid_more_elsewhere_is_not_priced_in_the_hold(self) -> None:
        _, line, _ = self.hold({6: (TaskKind.GARRISON, 600.0)})
        self.assertEqual((line["force"], line["offered"], line["left"]), (1, 2, [[6, "garrison", 600.0]]))
        _, both, _ = self.hold({})
        self.assertEqual((both["force"], both["left"]), (2, []))
        self.assertAlmostEqual(both["idle"], 2 * line["idle"], places=1)

    def test_one_paid_no_more_than_its_share_stays(self) -> None:
        _, line, _ = self.hold({6: (TaskKind.GARRISON, 400.0)})
        self.assertEqual((line["force"], line["left"]), (2, []))

    def test_none_staying_releases_the_force_but_the_watch(self) -> None:
        got, line, _ = self.hold({5: (TaskKind.GARRISON, 900.0), 6: (TaskKind.PICKET, 700.0)})
        self.assertEqual(line["choice"], "release")
        self.assertEqual(line["force"], 0)
        self.assertEqual(list(got), [line["watch"]])

    def test_the_timing_is_reckoned_again_over_those_that_stay(self) -> None:
        _, _, timed = self.hold({6: (TaskKind.GARRISON, 600.0)}, timing=object())
        self.assertEqual(timed.call_args.args[4], frozenset({5}))
        _, _, none_left = self.hold({}, timing=object())
        self.assertFalse(none_left.called)

    def test_the_attackers_the_reckoning_left_out_are_named(self) -> None:
        from unittest import mock
        bot, cannons, _, _ = WaitingStandsTest.force(Treaty.PEACE)
        force = [operation.Arrival(5, None, 2)]  # type: ignore[arg-type]
        attackers = [(cannons[0], None), (cannons[1], None), (unit(7, "Catapult", 2, 2), None)]
        with mock.patch.object(bot, "boxed_in", return_value=(frozenset({6}), frozenset())):
            self.assertEqual(bot._h99_dropped(attackers, force), [[6, "boxed"], [7, "away"]])  # type: ignore[arg-type]


class HoldAllocationReadTest(unittest.TestCase):
    """H99 proto (pass 471, a reading for rev 11's (e')/(c)): where a treaty's hold keeps the force (break, hold,
    assembly) and the allocation left an offered attacker on another task, one typed line names its share and the
    task it took instead (b1067 s2 Salzburg t479-495: BREAK, "offered over 2-3, 0 took it")."""

    def said(self, choice: str, offers: dict[int, float]) -> "list[dict[str, object]]":
        from unittest import mock
        from strategist.operations import Assignment
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.PEACE)
        turn = bot.belief.turn
        # #6 took a garrison at Rome instead of the attack
        bot.assignments[6] = Assignment(6, U("Catapult"), Task(TaskKind.GARRISON, Position(20, 20), Position(20, 20)),
                                        42.0, turn, cannons[1].position)
        bot.h99_hold_choice = {trondheim: (turn, choice)}
        with mock.patch.object(bot.log, "info") as info:
            bot.say_h99_hold_allocation([(bot.campaign, offers), (None, None)])
            bot.say_h99_hold_allocation([(bot.campaign, offers)])     # once a turn
        return [dict(c.kwargs) for c in info.call_args_list]

    def test_an_offered_attacker_on_another_task_is_named_with_its_share_and_task(self) -> None:
        lines = self.said("break", {5: 300.0, 6: 250.0, 7: 0.0})
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual((line["choice"], line["offered"], line["took"]), ("break", 2, 1))
        self.assertEqual(line["others"], [{"unit": 6, "kind": "Catapult", "share": 250.0, "at": str(Position(24, 20)),
                                           "away": 1, "task": "garrison", "where": str(Position(20, 20)),
                                           "value": 42.0}])

    def test_nothing_said_where_the_hold_releases_the_force_or_all_took_it(self) -> None:
        self.assertEqual(self.said("release", {5: 300.0, 6: 250.0}), [])
        self.assertEqual(self.said("hold", {5: 300.0}), [])


class Rev13Test(unittest.TestCase):
    """H99 proto rev 13: the advance's night out - a force the strike waits for no longer ends a turn as one stack in
    the open on its way in (b1127 s2 t177 Canterbury: 8 of 10 in one night; b1125 s1 t264 Cordoba: 9)."""
    ANTIUM = City("Antium", Position(18, 20), 4, T("Warriors"), 0, 0)      # four tiles from Sparta: the staging city

    def placed(self, sighted=()):
        horse = [unit(i, "Horsemen", 18, 20) for i in (1, 2, 3, 4)]
        b = belief(world(units=horse, cities=[self.ANTIUM], known=[SPARTA], sighted=sighted, powers=AT_WAR))
        # two moves a turn, three to beside Sparta: two turns - the strike in two waits for every one of them
        return b, shelter.place(b, [Waiter(u, SIEGE, SPARTA.position, 2, 2) for u in horse],
                                ProtoTest.ways(b, SPARTA.position))

    def test_a_binding_force_spreads_its_night_out_over_the_tiles_of_its_way(self) -> None:
        b, got = self.placed()
        self.assertTrue(all(w.reason is Reason.NIGHT and w.moves for w in got.values()))
        self.assertEqual(len({w.tile for w in got.values()}), 4)               # a tile each, none stacked
        for w in got.values():
            # each keeps its arrival: a turn there, then at most a turn's two moves to beside the city
            self.assertLessEqual(b.distance(w.tile, SPARTA.position), 3)
            self.assertEqual((w.extra, w.risk), (0, 0.0))

    def test_a_tile_in_the_enemys_reach_is_shunned_and_its_risk_read(self) -> None:
        from civ2bot.world import SightedUnit
        legion = SightedUnit(U("Legion"), Position(23, 21), 2, False, 0)      # beside (22,20), one move a turn
        b, got = self.placed([legion])
        reached = [w for w in got.values() if b.distance(w.tile, legion.position) <= 1]
        self.assertLessEqual(len(reached), 1)              # rather two out of its reach than two within it
        for w in reached:
            self.assertGreater(w.risk, 0.5)                # the Legion (4) beats a Horseman (1) in the open
        self.assertTrue(all(w.risk == 0.0 for w in got.values() if w not in reached))

    def test_the_risk_of_a_stack_in_the_open_and_in_a_city(self) -> None:
        from civ2bot.world import SightedUnit
        horse = [unit(1, "Horsemen", 22, 20), unit(2, "Horsemen", 22, 20)]
        legion = SightedUnit(U("Legion"), Position(23, 21), 2, False, 0)
        b = belief(world(units=horse, known=[SPARTA], sighted=[legion], powers=AT_WAR))
        open_ = shelter.night_risk(b, {Position(22, 20): horse})[Position(22, 20)]
        self.assertGreater(open_, 0.9)                     # the stack dies with its defender
        self.assertEqual(shelter.night_risk(b, {Position(16, 20): horse})[Position(16, 20)], 0.0)   # out of reach
        peace = [ForeignPower(2, People(2, "Spartans", "Spartan", ""), frozenset({Treaty.PEACE}), None)]
        bp = belief(world(units=horse, known=[SPARTA], sighted=[legion], powers=peace))
        self.assertEqual(shelter.night_risk(bp, {Position(22, 20): horse})[Position(22, 20)], 0.0)

    def test_an_older_sighting_counts_faded_and_a_little_further(self) -> None:
        """Rev 15: b1135 s1 t200 Hladir - 7 on one tile at risk 0 (only the last turn's sightings counted), 5 lost."""
        from civ2bot.kit import Sighting
        from civ2bot.world import SightedUnit
        horse = [unit(1, "Horsemen", 22, 20), unit(2, "Horsemen", 22, 20)]
        legion = SightedUnit(U("Legion"), Position(23, 21), 2, False, 0)
        b = belief(world(units=horse, known=[SPARTA], sighted=[legion], powers=AT_WAR))
        fresh = shelter.night_risk(b, {Position(22, 20): horse})[Position(22, 20)]
        aged = replace(b, sightings=tuple(replace(s, seen_turn=b.turn - 4) for s in b.sightings))
        old = shelter.night_risk(aged, {Position(22, 20): horse})[Position(22, 20)]
        self.assertGreater(old, 0.0)                       # remembered, not forgotten
        self.assertLess(old, fresh)                        # faded: where it went since is unknown
        far = replace(b, sightings=(Sighting(U("Legion"), 2, Position(26, 20), False, b.turn - 4),))
        self.assertGreater(shelter.night_risk(far, {Position(22, 20): horse})[Position(22, 20)], 0.0)  # two tiles off
        fresh_far = replace(b, sightings=(Sighting(U("Legion"), 2, Position(26, 20), False, b.turn),))
        self.assertEqual(shelter.night_risk(fresh_far, {Position(22, 20): horse})[Position(22, 20)], 0.0)

    def test_an_occupied_enemy_city_counts_as_a_sortie(self) -> None:
        """Rev 16: b1135 s1 t257-288 - 48 of 49 nights read 0.0 beside Atlanta, Philadelphia and San Francisco, 19
        lost: the attackers came out of the cities, whose units the map hides (only their flag shows)."""
        from civ2bot.world import SightedUnit
        horse = [unit(1, "Horsemen", 25, 21), unit(2, "Horsemen", 25, 21)]       # beside Sparta
        legion = SightedUnit(U("Legion"), Position(40, 20), 2, False, 0)        # far off: its kind is known
        occupied = replace(SPARTA, occupied=True)
        b = belief(world(units=horse, known=[occupied], sighted=[legion], powers=AT_WAR))
        here = Position(25, 21)
        risk = shelter.night_risk(b, {here: horse})[here]
        self.assertGreater(risk, 0.0)
        self.assertEqual(shelter.night_sorties(b, [here]), 1)
        self.assertEqual(shelter.night_risk(b, {Position(20, 20): horse})[Position(20, 20)], 0.0)   # out of reach
        empty = belief(world(units=horse, known=[SPARTA], sighted=[legion], powers=AT_WAR))
        self.assertEqual(shelter.night_risk(empty, {here: horse})[here], 0.0)    # no flag: nobody inside
        unknown = belief(world(units=horse, known=[occupied], powers=AT_WAR))
        self.assertEqual(shelter.night_risk(unknown, {here: horse})[here], 0.0)  # no attacker of theirs ever seen
        peace = [ForeignPower(2, People(2, "Spartans", "Spartan", ""), frozenset({Treaty.PEACE}), None)]
        bp = belief(world(units=horse, known=[occupied], sighted=[legion], powers=peace))
        self.assertEqual(shelter.night_risk(bp, {here: horse})[here], 0.0)
        fresh = SightedUnit(U("Legion"), Position(26, 21), 2, False, 0)          # one seen beside: whole
        seen = belief(world(units=horse, known=[occupied], sighted=[fresh], powers=AT_WAR))
        self.assertGreater(shelter.night_risk(seen, {here: horse})[here], risk)
        # what is there the next night as well: the city's sortie, not the one seen in the open
        self.assertAlmostEqual(shelter.night_risk(b, {here: horse}, lasting=True)[here], risk)
        self.assertLess(shelter.night_risk(seen, {here: horse}, lasting=True)[here],
                        shelter.night_risk(seen, {here: horse})[here])

    def night(self, risk: float, at: Position = Position(20, 20), held: "tuple[int, int, int] | None" = None,
              way: bool = False):
        """The bot's weighing (h99_night): two Catapults the strike waits for, in Rome or out, sent for the night
        (rev 17: `way` - with their waiters and the campaign's way in, so a night a turn back can be weighed)."""
        from unittest import mock
        bot, cannons, trondheim, siege = WaitingStandsTest.force(Treaty.WAR)
        moved = [replace(u, position=at) for u in cannons]
        w = bot.belief.world
        bot.belief = replace(bot.belief, world=replace(w, units=tuple(x for x in w.units if x.id not in (5, 6))
                                                       + tuple(moved)))
        if held is not None:
            bot.h99_night_holds = {trondheim: held}
        got = {u.id: shelter.Waiting(u.id, trondheim, Choice.SPREAD, Reason.NIGHT, Position(22, 20), 0, 0, risk=risk)
               for u in moved}
        tm = operation.Timing(2, 4000.0, 0.0, 0, 2)
        waiters = [Waiter(u, siege, trondheim, 1, 2) for u in moved] if way else []
        ways = ProtoTest.ways(bot.belief, trondheim) if way else None
        with mock.patch.object(bot.log, "info") as info:
            out = bot.h99_night(got, {trondheim: bot.campaign}, {trondheim: tm}, waiters, ways)
        return bot, out, [dict(c.kwargs) for c in info.call_args_list if "night_risk" in c.kwargs]

    def test_a_risky_night_out_from_a_shelter_holds_there_a_turn(self) -> None:
        bot, out, lines = self.night(0.9)
        self.assertTrue(all((w.choice, w.reason, w.tile) == (Choice.SHELTER, Reason.NIGHT_HOLD, Position(20, 20))
                            for w in out.values()))
        self.assertTrue(all(w.moves for w in out.values()))          # waiting_task holds it in the city
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual((line["reason"], line["held"], line["departing"], line["rev"]), ("hold", 1, True, shelter.H99_REV))
        self.assertGreater(line["night_risk"], line["delay"])

    def test_a_night_the_citys_own_sortie_threatens_is_not_waited_out(self) -> None:
        """t225p072a t126-149 Uppsala: 10-14 attackers a turn from the walls for 24 turns, held or sent back for the sortie
        the city may make - which threatens the next night just the same. Only what a turn waited saves holds the force."""
        from unittest import mock
        there = Position(22, 20)
        for at, way, held in ((Position(20, 20), False, "hold"), (Position(21, 19), True, "back")):
            for lasting, word in ((0.9, "go"), (0.0, held)):
                real = shelter.night_risk
                with mock.patch.object(shelter, "night_risk", side_effect=lambda b, tiles, lasting=False, share=lasting: (
                        {p: share for p in tiles} if lasting else real(b, tiles))):
                    _, out, lines = self.night(0.9, at=at, way=way)
                self.assertEqual(lines[0]["reason"], word)
                self.assertEqual(all(w.reason is Reason.NIGHT and w.tile == there for w in out.values()), word == "go")
                self.assertGreater(lines[0]["night_risk"], lines[0]["delay"])          # risky by itself, both times

    def test_a_safe_night_goes(self) -> None:
        _, out, lines = self.night(0.0)
        self.assertTrue(all(w.reason is Reason.NIGHT for w in out.values()))
        self.assertEqual(lines[0]["reason"], "go")

    def test_a_force_out_already_goes_on(self) -> None:
        _, out, lines = self.night(0.9, at=Position(21, 19))
        self.assertTrue(all(w.reason is Reason.NIGHT for w in out.values()))
        self.assertFalse(lines[0]["departing"])

    def test_a_risky_night_in_the_open_is_spent_a_turn_back(self) -> None:
        """Rev 17: b1143 s1 t202 Carthage - 13 out in the open, a night at risk 5120 against a turn's delay 593 went
        on (rev 13 held only a force departing from a shelter): 10 lost that night."""
        bot, out, lines = self.night(0.9, at=Position(21, 19), way=True)
        self.assertTrue(all((w.reason, w.extra) == (Reason.NIGHT_BACK, 1) and w.moves for w in out.values()))
        self.assertTrue(all(w.risk == 0.0 for w in out.values()))          # nothing of theirs seen near Rome's side
        line = lines[0]
        self.assertEqual((line["reason"], line["held"], line["departing"]), ("back", 1, False))
        self.assertLess(line["back_risk"] + line["delay"], line["night_risk"])
        self.assertEqual(bot.h99_night_holds[Position(26, 20)][2], 1)      # counted with the holds

    def test_a_night_back_that_costs_more_than_it_saves_goes_on(self) -> None:
        from unittest import mock
        dear = {i: shelter.Waiting(i, Position(26, 20), Choice.SPREAD, Reason.NIGHT_BACK, Position(20, 20), 1, 0,
                                   risk=0.9) for i in (5, 6)}
        with mock.patch.object(shelter, "night_back", return_value=dear):
            _, out, lines = self.night(0.9, at=Position(21, 19), way=True)
        self.assertTrue(all(w.reason is Reason.NIGHT for w in out.values()))
        self.assertEqual((lines[0]["reason"], lines[0]["capped"]), ("go", False))
        self.assertGreater(lines[0]["back_risk"], 0.0)

    def test_the_night_back_is_not_kept_up_for_ever(self) -> None:
        from tests import test_strategist as fixtures
        turn = fixtures.WarCostTest().bot(set()).belief.turn
        _, out, lines = self.night(0.9, at=Position(21, 19), held=(turn - 1, 1, shelter.NIGHT_HOLD_MAX), way=True)
        self.assertTrue(all(w.reason is Reason.NIGHT for w in out.values()))
        self.assertEqual((lines[0]["reason"], lines[0]["capped"]), ("go", True))

    def test_night_back_places_a_force_in_the_open_out_of_the_enemys_reach(self) -> None:
        """Rev 17: the tiles that keep the arrival all lie in the reach of the Legions seen; a turn's delay allowed,
        the force goes back to Antium."""
        from civ2bot.world import SightedUnit
        legions = [SightedUnit(U("Legion"), Position(23, y), 2, False, 0) for y in (17, 19, 21, 23)]
        horse = [unit(i, "Horsemen", 20, 20) for i in (1, 2, 3, 4)]
        b = belief(world(units=horse, cities=[Rev13Test.ANTIUM], known=[SPARTA], sighted=legions, powers=AT_WAR))
        waiters = [Waiter(u, SIEGE, SPARTA.position, 2, 3) for u in horse]
        # the way through the Legions' line at a fight's flat price (the costed way prices Horsemen against Legions
        # at 10 moves a blocker, a zone at its casters' sum, and goes round the line: Belief.clearing_moves) - the
        # night's placement is the matter here
        from unittest import mock
        from strategist import belief as belief_mod
        with mock.patch.object(type(b), "clearing_moves", lambda self, q: belief_mod.ZOC_FIGHT), \
                mock.patch.object(type(b), "zone_clearing_moves", lambda self, q, free: belief_mod.ZOC_FIGHT):
            ways = ProtoTest.ways(b, SPARTA.position)
            got = shelter.place(b, waiters, ways)
            back = shelter.night_back(b, waiters, ways[SPARTA.position], got)
        self.assertTrue(all(w.reason is Reason.NIGHT and w.risk > 0.5 for w in got.values()))
        self.assertEqual(set(back), {1, 2, 3, 4})
        for w in back.values():
            self.assertEqual((w.reason, w.tile, w.extra, w.risk), (Reason.NIGHT_BACK, Rev13Test.ANTIUM.position, 1, 0.0))

    def test_a_night_held_enough_is_charged_to_the_keep(self) -> None:
        """b1214 s1 t306: "16 of 16 on 1 tile, 16.0 expected lost, risk 2466 against a turn's delay 524 -> go
        (held enough)": past the holds the force holds one turn more and the night's cost is charged to the next keep
        (campaign.reconsider's `night`); the turn after that keep it goes."""
        from unittest import mock
        from tests import test_strategist as fixtures
        turn = fixtures.WarCostTest().bot(set()).belief.turn
        trondheim = Position(26, 20)
        bot, out, lines = self.night(0.9, held=(turn - 1, 1, shelter.NIGHT_HOLD_MAX))
        self.assertTrue(all((w.choice, w.reason) == (Choice.SHELTER, Reason.NIGHT_HOLD) for w in out.values()))
        self.assertEqual(lines[0]["reason"], "hold")
        charged = bot.h121_night_charge[trondheim]
        self.assertEqual(charged[0], turn)
        self.assertAlmostEqual(charged[1], lines[0]["night_risk"], delta=0.1)
        # the next turn's keep carries it ...
        bot.belief = replace(bot.belief, turn=turn + 1)
        self.assertAlmostEqual(bot.night_charged(trondheim), charged[1])
        # ... and a night held enough the turn after the charge goes
        bot.belief = replace(bot.belief, turn=turn)
        bot.h121_night_charge = {trondheim: (turn - 1, charged[1])}
        with mock.patch.object(bot.log, "info") as info:
            got = {w.unit: replace(w, choice=Choice.SPREAD, reason=Reason.NIGHT, tile=Position(22, 20))
                   for w in out.values()}
            bot.h99_night_holds = {trondheim: (turn - 1, 1, shelter.NIGHT_HOLD_MAX)}
            again = bot.h99_night(got, {trondheim: bot.campaign},
                                  {trondheim: operation.Timing(2, 4000.0, 0.0, 0, 2)}, [], None)
        self.assertTrue(all(w.reason is Reason.NIGHT for w in again.values()))


    def test_the_night_risk_is_weighed_at_its_calibrated_scale(self) -> None:
        """Rev 18: the risk model read 169 lost on the nights of revs 16-17 where 45 were lost (pass 532) - the
        night's cost is weighed against the delay at NIGHT_SCALE of the model's reading, the raw expected kept."""
        from unittest import mock
        _, _, lines = self.night(0.9)
        with mock.patch.object(shelter, "NIGHT_SCALE", 1.0):
            _, _, raw = self.night(0.9)
        self.assertAlmostEqual(lines[0]["night_risk"], raw[0]["night_risk"] * shelter.NIGHT_SCALE, delta=0.2)
        self.assertEqual(lines[0]["lost"], raw[0]["lost"])                 # the units' expected loss: raw
        self.assertEqual(lines[0]["scale"], shelter.NIGHT_SCALE)

    def test_the_morning_after_a_night_counts_the_units_gone(self) -> None:
        """Rev 18: "H99 night after" - of the units a night sent out, those gone the next turn against the expected."""
        from unittest import mock
        bot, _, lines = self.night(0.9, at=Position(21, 19))
        self.assertEqual(lines[0]["reason"], "go")
        b = bot.belief
        left = {u.id: u for u in b.world.units if u.id != 5}               # one Catapult died in the night
        bot.belief = replace(b, turn=b.turn + 1)
        with mock.patch.object(bot.log, "info") as info:
            bot.h99_night_after(left)
            bot.h99_night_after(left)                                      # said once
        after = [dict(c.kwargs) for c in info.call_args_list if "gone" in c.kwargs]
        self.assertEqual(len(after), 1)
        self.assertEqual((after[0]["gone"], after[0]["units"], after[0]["reason"], after[0]["night_turn"]),
                         (1, 2, "go", b.turn))
        self.assertAlmostEqual(after[0]["expected"], lines[0]["lost"], places=2)
        bot.belief = replace(b, turn=b.turn + 2)
        bot.h99_night_after(left)
        self.assertEqual(bot.h99_nights_out, {})                           # forgotten after its morning

class Rev14Test(unittest.TestCase):
    """H99 proto rev 14: the walk to the muster and the staging point - b1123 s1 t456-465 New Ellipi (Howitzers ending
    alone in the open on their way to a staging city on the target's far side, 11 lost) and b1107 s1 t363-381
    Barcelona (~30 lost walking past the city to a staging point beyond it)."""

    def test_the_staging_point_lies_on_the_forces_side_of_the_city(self) -> None:
        corinth = City("Corinth", Position(30, 20), 4, T("Warriors"), 0, 0)     # ours, two beyond Sparta
        b = belief(world(cities=[ROME, corinth], known=[SPARTA], powers=AT_WAR))
        way = ProtoTest.ways(b, SPARTA.position)[SPARTA.position]
        self.assertEqual(shelter.staging_point(b, SPARTA.position, way, 1)[0], corinth.position)
        # a force coming from the west would walk past Sparta to Corinth: it stages in Rome
        west = [Position(14, 20), Position(14, 22)]
        self.assertEqual(shelter.staging_point(b, SPARTA.position, way, 1, None, west), (ROME.position, "city"))
        # a unit beside the city going back to Rome does not pass it: no reason to prefer the open beside it
        self.assertEqual(shelter.staging_point(b, SPARTA.position, way, 1, None, [SIEGE])[0], ROME.position)

    def placed(self, sighted=()):
        cannon = unit(1, "Catapult", 8, 20)                                    # nine tiles out: mustering
        b = belief(world(units=[cannon], known=[SPARTA], sighted=sighted, powers=AT_WAR))
        return b, shelter.place(b, [Waiter(cannon, SIEGE, SPARTA.position, 1, 20)],
                                ProtoTest.ways(b, SPARTA.position))[1]

    def test_a_walker_to_the_muster_keeps_out_of_the_enemys_reach_for_the_night(self) -> None:
        from civ2bot.world import SightedUnit
        _, w = self.placed()
        self.assertEqual((w.choice, w.reason), (Choice.STAY, Reason.MUSTER))   # nothing about: it walks on
        legion = SightedUnit(U("Legion"), Position(11, 21), 2, False, 0)      # beside its walk's next tile
        b, w = self.placed([legion])
        self.assertEqual((w.choice, w.reason), (Choice.SPREAD, Reason.WALK_NIGHT))
        self.assertGreater(b.distance(w.tile, legion.position), 1)            # out of the Legion's one move
        self.assertGreater(w.avoided, shelter.WALK_NIGHT_RISK)
        self.assertLess(w.risk, w.avoided)
        self.assertLessEqual(w.extra, w.allowed)                               # the strike is not held up


class NuclearHoldTest(unittest.TestCase):
    """b1113 h579a t434 / h579b t431: the Izumo force of six Howitzers waiting at the home port was gone in the turn of
    the Carthaginians' first nuclear use heard of - 17 of 18 losses of three or more tagged units on b1113 t400-500
    came with a nuclear use."""

    STAGING = City("Rome", Position(20, 20), 8, T("Warriors"), 0, 0)
    VEII = City("Veii", Position(26, 20), 4, T("Warriors"), 0, 0)          # three tiles from the staging (x doubled)
    ANTIUM = City("Antium", Position(36, 20), 4, T("Warriors"), 0, 0)      # a yard eight tiles off
    THEIRS = KnownCity("Carthage", Position(50, 20), 2, 8)

    def _belief(self, units: list, used: dict | None = None):  # type: ignore[type-arg]
        b = belief(world(units=units, cities=[self.STAGING, self.VEII, self.ANTIUM], known=[self.THEIRS],
                         powers=AT_WAR, turn=100))
        return replace(b, nuclear_used=used or {})

    def test_the_stack_draws_a_power_s_whole_rate_not_its_share_among_our_cities(self) -> None:
        from strategist import air
        b = self._belief([], {2: (95,)})
        whole = air.nuclear_rate_of(b, 2)
        self.assertAlmostEqual(air.stack_strike_rate(b, self.STAGING.position), whole)
        sizes = {c.position: c.size for c in b.world.cities}                     # three cities reached, by size
        self.assertAlmostEqual(air.nuclear_rate(b, self.STAGING.position),
                               whole * sizes[self.STAGING.position] / sum(sizes.values()))
        self.assertEqual(air.stack_strike_rate(self._belief([]), self.STAGING.position), 0.0)   # no use heard

    def test_a_stack_off_our_cities_draws_the_strikes_of_a_power_that_reaches_it(self) -> None:
        # h602d t440: the war ferry and its escort gone at sea at (100,82), nothing seen near: not a city of ours
        from strategist import air
        b = self._belief([], {2: (95,)})
        whole = air.nuclear_rate_of(b, 2)
        self.assertAlmostEqual(air.stack_strike_rate(b, Position(44, 24)), whole)     # at sea near Carthage
        far = max((Position(x, y) for x in range(0, 60, 2) for y in range(0, 40, 2)),
                  key=lambda p: b.distance(p, self.THEIRS.position))
        self.assertGreater(b.distance(far, self.THEIRS.position), 2 * air.INTERCEPT_REACH)
        self.assertEqual(air.stack_strike_rate(b, far), 0.0)                          # beyond its reach
        self.assertAlmostEqual(air.route_strike_rate(b, (Position(44, 24), far)), whole / 2)

    def test_a_force_under_strikes_waits_in_its_cities_and_leaves_the_staging(self) -> None:
        units = [unit(1, "Catapult", 20, 20), unit(2, "Catapult", 20, 20), unit(3, "Catapult", 20, 20),
                 unit(4, "Catapult", 36, 20), unit(5, "Catapult", 30, 24)]
        b = self._belief(units, {2: (95,)})
        hold = shelter.nuclear_hold(b, self.STAGING.position, units, 0.25, 10, 280.0, 1000.0)
        self.assertTrue(hold.held)                                  # 257 of 280 against 59 for two turns' delay
        self.assertGreater(hold.loss, hold.delay)
        # two out of the staging to Veii (NUCLEAR_PER_CITY), the third has no other city near; the yard's stays; the
        # one in the open walks on to the staging as before
        self.assertEqual(hold.waits, {1: self.VEII.position, 2: self.VEII.position, 4: self.ANTIUM.position})

    def test_a_force_gathers_at_the_staging_where_the_strikes_are_rare_or_none(self) -> None:
        units = [unit(1, "Catapult", 20, 20), unit(4, "Catapult", 36, 20)]
        b = self._belief(units)
        boast = shelter.nuclear_hold(b, self.STAGING.position, units, 1 / 60, 10, 280.0, 1000.0)
        self.assertFalse(boast.held)                                # 43 against 59: gather
        self.assertEqual(boast.waits, {})
        self.assertFalse(shelter.nuclear_hold(b, self.STAGING.position, units, 0.0, 10, 280.0, 1000.0).held)

    def test_the_allocator_gives_a_held_attacker_its_city_as_its_rally_point(self) -> None:
        from strategist.campaign import Campaign, Stage, came_on
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        cat = unit(4, "Catapult", 36, 20)
        b = self._belief([cat], {2: (95,)})
        c = Campaign("Carthage", self.THEIRS.position, 2, self.STAGING.position, Position(48, 20), 4, Stage.GATHER,
                     90, 90, 5000.0)
        strategy = GrandStrategy(Posture.CONQUER, 0)
        plain = allocate(b, strategy, {}, campaign=c).assignments[4].task
        self.assertEqual((plain.kind, plain.target), (TaskKind.ATTACK, self.STAGING.position))
        held = allocate(b, strategy, {}, campaign=c,
                        nuclear_waits={self.THEIRS.position: {4: self.ANTIUM.position}}).assignments[4].task
        self.assertEqual((held.kind, held.target), (TaskKind.ATTACK, self.ANTIUM.position))
        marching = allocate(b, strategy, {}, campaign=replace(c, stage=Stage.MARCH),
                            nuclear_waits={self.THEIRS.position: {4: self.ANTIUM.position}}).assignments[4].task
        self.assertNotEqual(marching.target, self.ANTIUM.position)   # out of the gathering: the hold is over
        # the gathering's progress counts the unit held in its city as come (no stall on the clock while held)
        self.assertGreater(came_on(c, b, frozenset({4})), came_on(c, self._belief([cat]), frozenset({4})))

    def test_an_old_shape_bot_holds_its_gathering_force_under_strikes(self) -> None:
        """The LESSON: a bot restored from a memory written before the change has no nuclear_waits nor
        nuclear_hold_said; nuclear_holds reads both with getattr and gives the held force its cities."""
        from unittest import mock
        from strategist.bot import StrategistBot
        from strategist.campaign import Campaign, Stage
        from strategist.operations import Assignment
        from tests.test_strategist import KNOWLEDGE
        units = [unit(1, "Catapult", 20, 20), unit(2, "Catapult", 36, 20)]
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.log = mock.MagicMock()
        bot.knowledge = KNOWLEDGE
        bot.belief = self._belief(units, {2: (95, 98, 99)})
        for gone in ("nuclear_waits", "nuclear_hold_said"):
            if hasattr(bot, gone):
                delattr(bot, gone)
        bot.campaign = Campaign("Carthage", self.THEIRS.position, 2, self.STAGING.position, Position(48, 20), 7,
                                Stage.GATHER, 90, 90, 5000.0)
        bot.assignments = {u.id: Assignment(u.id, u.kind, Task(TaskKind.ATTACK, self.STAGING.position,
                                                                self.THEIRS.position, u.id, self.THEIRS.position),
                                            1.0, 99, u.position) for u in units}
        got = bot.nuclear_holds()
        self.assertEqual(got, {self.THEIRS.position: {1: self.VEII.position, 2: self.ANTIUM.position}})
        line = bot.log.info.call_args
        self.assertIn("NUCLEAR HOLD Carthage", line.args[1])
        self.assertTrue(line.kwargs["held"])
        # the march share tagged: released, they come in
        bot.campaign = replace(bot.campaign, force=2)
        self.assertEqual(bot.nuclear_holds(), {})


class ProgramB1113Pass587Test(unittest.TestCase):
    """The b1113 program's pass-587 fix: a waiting force does not stand stacked where the nuclear strikes go for it
    (h586a t426: the foothold (28,38) struck, 11 units; h586b t429-430 18; h586d t433 13)."""

    @staticmethod
    def ways(b, aim: Position) -> dict:
        return {aim: b.travel(aim, 40.0, free=frozenset({2}))}

    def test_a_stack_is_spread_where_its_wait_risks_a_strike(self) -> None:
        self.assertFalse(shelter.nuclear_stack(0.0, 10))
        self.assertFalse(shelter.nuclear_stack(0.004, 10))          # 4 % over ten turns: below NUCLEAR_SPREAD_LOSS
        self.assertTrue(shelter.nuclear_stack(0.01, 10))
        self.assertTrue(shelter.nuclear_stack(0.2, 0))              # one turn at least

    def test_a_struck_shelter_takes_no_more_than_its_share_and_the_rest_wait_clear_of_its_blast(self) -> None:
        stack = [unit(i, "Catapult", 24, 20) for i in (1, 2, 3, 4)]
        b = belief(world(units=stack, cities=[ROME], known=[SPARTA]))
        waiters = [Waiter(u, SIEGE, SPARTA.position, 1, 6) for u in stack]
        calm = shelter.place(b, waiters, self.ways(b, SPARTA.position))
        self.assertTrue(all(w.tile == ROME.position for w in calm.values()))     # no strikes: all in Rome
        got = shelter.place(b, waiters, self.ways(b, SPARTA.position),
                            nuclear=lambda p: 0.2 if p == ROME.position else 0.0)
        inside = [w for w in got.values() if w.tile == ROME.position]
        self.assertEqual(len(inside), shelter.NUCLEAR_PER_CITY)
        self.assertTrue(all(w.reason is Reason.TAKEN for w in inside))
        out = [w for w in got.values() if w.tile != ROME.position]
        self.assertEqual(len(out), len(stack) - shelter.NUCLEAR_PER_CITY)
        self.assertTrue(all(w.reason is Reason.NUCLEAR and w.moves for w in out))
        self.assertTrue(all(b.distance(w.tile, ROME.position) >= 2 for w in out))     # not in the blast
        # a rate too low for the wait leaves the shelter whole
        low = shelter.place(b, waiters, self.ways(b, SPARTA.position), nuclear=lambda p: 0.001)
        self.assertTrue(all(w.tile == ROME.position for w in low.values()))

    def test_attackers_standing_in_the_shelter_count_first(self) -> None:
        """Attackers in the struck city that are not waiting fill its share first: a waiter there goes out of the
        blast where its moves reach a place in time, else stays (Reason.NUCLEAR_KEPT) - a tile beside the city dies
        with it, and the slack bounds the spread as it bounds every move."""
        nuked = (lambda p: 0.3 if p == ROME.position else 0.0)
        fast = [unit(1, "Catapult", 20, 20), unit(2, "Catapult", 20, 20), unit(3, "Horsemen", 20, 20)]
        b = belief(world(units=fast, cities=[ROME], known=[SPARTA]))
        got = shelter.place(b, [Waiter(fast[2], ROME.position, SPARTA.position, 2, 4)], self.ways(b, SPARTA.position),
                            nuclear=nuked)
        self.assertEqual((got[3].choice, got[3].reason), (Choice.SPREAD, Reason.NUCLEAR))
        self.assertGreaterEqual(b.distance(got[3].tile, ROME.position), 2)
        slow = [unit(i, "Catapult", 20, 20) for i in (1, 2, 3)]
        b = belief(world(units=slow, cities=[ROME], known=[SPARTA]))
        got = shelter.place(b, [Waiter(slow[2], ROME.position, SPARTA.position, 1, 4)], self.ways(b, SPARTA.position),
                            nuclear=nuked)
        self.assertEqual((got[3].tile, got[3].reason), (ROME.position, Reason.NUCLEAR_KEPT))

    def test_the_bot_says_the_spread_with_its_fields(self) -> None:
        from unittest import mock
        from strategist.bot import StrategistBot
        from strategist.campaign import Campaign, Stage
        from tests.test_strategist import KNOWLEDGE
        units = [unit(1, "Catapult", 20, 20), unit(2, "Catapult", 20, 20)]
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.log = mock.MagicMock()
        bot.knowledge = KNOWLEDGE
        bot.belief = belief(world(units=units, cities=[ROME], known=[SPARTA]))
        op = Campaign("Sparta", SPARTA.position, 2, ROME.position, SIEGE, 4, Stage.MARCH, 90, 90, 500.0)
        mine = [shelter.Waiting(1, SPARTA.position, Choice.SPREAD, Reason.NUCLEAR, Position(18, 22), 1, 3),
                shelter.Waiting(2, SPARTA.position, Choice.STAY, Reason.NUCLEAR_KEPT, ROME.position, 0, 3)]
        bot.say_nuclear_spread(op, mine, {u.id: u for u in units}, 3)
        line = bot.log.info.call_args
        self.assertIn("NUCLEAR SPREAD Sparta", line.args[1])
        self.assertEqual((line.kwargs["sent"], line.kwargs["kept"], line.kwargs["stack"]), (1, 1, ROME.position))
        bot.log.reset_mock()
        bot.say_nuclear_spread(op, [replace(mine[0], reason=Reason.TAKEN)], {u.id: u for u in units}, 3)
        self.assertFalse(bot.log.info.called)
