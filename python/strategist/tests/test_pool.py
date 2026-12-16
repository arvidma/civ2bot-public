"""H198 stage B: the active-defence pool's cost function, its clusters by reach and its fill offer (pool.py)."""
from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from civ2bot.bots.strategist import broker, defence, pool
from civ2bot.bots.strategist.broker import Purpose
from civ2bot.bots.strategist.operations import Needs
from civ2bot.bots.strategist.strategy import GrandStrategy, Posture
from civ2bot.rulebook import ImprovementKey, UnitKey
from civ2bot.world import City, CityEra, Position
from tests.rules_fixture import T, U
from civ2bot.bots.strategist.opponents import Opponent
from tests.test_strategist import KNOWLEDGE, belief, guard_kind, unit, world

DISCOUNT = 0.95


def city(x: int, worth: float, works: float, hazard: float = 0.013, raid_fall: float = 0.1,
         fall_seen: float = 0.0) -> pool.PoolCity:
    return pool.PoolCity(Position(x, 20), worth, works, hazard, raid_fall, fall_seen)


class CostFunctionTest(unittest.TestCase):
    """The k-th pool unit is wanted while its relief exceeds its shields and upkeep."""

    def test_a_poor_safe_cluster_wants_none(self) -> None:
        poor = pool.Cluster(Position(20, 20), (city(20, 400, 60), city(24, 350, 40)))
        self.assertEqual(pool.wanted(poor, 30, 1.0, DISCOUNT), 0)             # not even a cheap one
        self.assertLess(pool.relief(poor, 1, DISCOUNT), pool.unit_price(30, 1.0, DISCOUNT))

    def test_a_rich_cluster_at_peace_keeps_one_against_the_barbarians(self) -> None:
        # four grown cities with costly works, nothing seen, the barbarians' base rate alone
        rich = pool.Cluster(Position(20, 20), tuple(city(20 + 4 * i, 1500, 700, raid_fall=0.15) for i in range(4)))
        self.assertEqual(rich.seen_loss, 0.0)
        self.assertEqual(pool.wanted(rich, 80, 1.0, DISCOUNT), 1)

    def test_a_rich_threatened_cluster_wants_more_than_one(self) -> None:
        rich = pool.Cluster(Position(20, 20), tuple(city(20 + 4 * i, 1500, 700, 0.03, 0.3, 0.1) for i in range(4)),
                            stacks=2)
        self.assertGreaterEqual(pool.wanted(rich, 80, 1.0, DISCOUNT), 2)
        self.assertLessEqual(pool.wanted(rich, 1, 0.0, DISCOUNT), pool.MAX_POOL)

    def test_only_a_stack_seen_backs_the_places(self) -> None:
        # the owner's option (b): the quiet threat alone (here a rich cluster at peace) yields to the campaigns
        rich = pool.Cluster(Position(20, 20), tuple(city(20 + 4 * i, 1500, 700, raid_fall=0.15) for i in range(4)))
        quiet = pool.read(rich, (), 80, 1.0, DISCOUNT, {})
        seen = pool.read(replace(rich, stacks=1), (), 80, 1.0, DISCOUNT, {})
        self.assertTrue(quiet.places and not quiet.backed)
        self.assertTrue(seen.backed)

    def test_the_relief_falls_with_each_unit_and_is_shared_over_the_stacks(self) -> None:
        c = pool.Cluster(Position(20, 20), (city(20, 1000, 300, fall_seen=0.1),), stacks=2)
        r = [pool.relief(c, k, DISCOUNT) for k in range(1, 5)]
        self.assertEqual(r, sorted(r, reverse=True))
        one = pool.Cluster(c.hub, c.cities, stacks=1)
        # two stacks: the second unit meets the second stack (a first striker's share), not what the first missed
        self.assertGreater(pool.relief(c, 2, DISCOUNT), pool.relief(one, 2, DISCOUNT))

    def test_a_raid_takes_the_city_at_the_guards_duel(self) -> None:
        bare = defence.Standing("Rome", Position(20, 20), 0.0, 0.0, 1.0, 0.0, 300.0, 1.0, False)
        self.assertEqual(pool.raid_fall(bare), pool.RAID_FALL_UNKNOWN)          # no attacker known
        weak = defence.Standing("Rome", Position(20, 20), 1.0, 0.0, 1.0, 0.0, 300.0, 1.0, False, attacker=4.0,
                                guards=(1.0,))
        strong = defence.Standing("Rome", Position(20, 20), 12.0, 0.0, 1.0, 0.0, 300.0, 1.0, False, attacker=4.0,
                                  guards=(6.0, 6.0))
        self.assertGreater(pool.raid_fall(weak), pool.raid_fall(strong))

    def test_a_raid_is_fought_by_the_raiders_own_attackers(self) -> None:
        """Pass 204, L109: two fortified Mech. Inf. read 0.69-0.997 to fall to a raid, fought as the strongest attacker
        any power showed (a peace partner's Howitzers). The barbarians' raid is fought as the strongest kind of theirs
        shown, scaled by the level; the unbound neighbours' as theirs, at least the era's share of our own best."""
        mech = defence.Standing("Madrid", Position(20, 20), 54.0, 0.0, 1.0, 0.0, 2000.0, 1.0, False, attacker=72.0,
                                guards=(27.0, 27.0))
        self.assertGreater(pool.raid_fall(mech), 0.5)                         # the old reading: Howitzers
        self.assertLess(pool.raid_fall(mech, 4.0), 0.05)                      # a Legion's raid
        self.assertEqual(pool.raid_fall(mech, 0.0), pool.RAID_FALL_UNKNOWN)
        # mixed by the raids' shares: all barbarian, all neighbour, half each
        pair = (4.0, 72.0)
        self.assertAlmostEqual(pool.raid_mix(mech, 0.013, 0.0, pair), pool.raid_fall(mech, 4.0))
        self.assertAlmostEqual(pool.raid_mix(mech, 0.0, 0.04, pair), pool.raid_fall(mech, 72.0))
        self.assertAlmostEqual(pool.raid_mix(mech, 0.02, 0.02, pair),
                               (pool.raid_fall(mech, 4.0) + pool.raid_fall(mech, 72.0)) / 2)
        # the raiders: a barbarian Legion and a peace partner's Howitzer seen - the partner's is no raider's
        legion = guard_kind("Legion", 4, 2, 1, 40)
        howitzer = replace(guard_kind("Howitzer", 12, 2, 3, 70), firepower=2)
        kinds = {legion.kind: legion, howitzer.kind: howitzer}
        seen = [mock.Mock(seen_turn=10, owner=0, kind=legion.kind, veteran=False),
                mock.Mock(seen_turn=10, owner=3, kind=howitzer.kind, veteran=False)]

        def b(bound: bool, ruler: Opponent = Opponent.AI, met: tuple[int, ...] = (3,),
              arsenal: dict[int, dict[object, int]] | None = None, turn: int = 12,
              sightings: list[mock.Mock] | None = None,
              veterans: dict[int, dict[object, int]] | None = None,
              known: tuple[mock.Mock, ...] = ()) -> mock.Mock:
            return mock.Mock(turn=turn, sightings=seen if sightings is None else sightings,
                             arsenal=arsenal or {}, veterans=veterans or {}, hostility=lambda o: 1.0 if o == 0 or not bound else 0.2,
                             under_treaty=lambda o: o != 0 and bound, ruler=lambda o: ruler,
                             knowledge=mock.Mock(unit=lambda k: kinds[k]),
                             world=mock.Mock(my_civ=1, powers=[mock.Mock(civ=c) for c in (0, 1) + met],
                                             known_cities=list(known)))
        self.assertEqual(pool.raid_attackers(b(True), 0.0), (legion.attack_value, 0.0))
        self.assertEqual(pool.raid_attackers(b(True), 40.0), (legion.attack_value, 0.0))      # bound: no raider
        self.assertEqual(pool.raid_attackers(b(False), 0.0), (legion.attack_value, howitzer.attack_value))
        self.assertEqual(pool.raid_attackers(b(True, Opponent.PLAYER), 0.0)[1], howitzer.attack_value)
        # an unbound neighbour is fought as what it showed, not our own era's share (L111 (a): Japan's Legions
        # against our Howitzers); one that showed nothing at that share
        self.assertEqual(pool.raid_attackers(b(False), 200.0)[1], howitzer.attack_value)
        self.assertEqual(pool.raid_attackers(b(False, met=(3, 4)), 200.0)[1], defence.ERA_ATTACK_SHARE * 200.0)
        # pass 206, L114: a kind shown and gone from the map (killed, or out of sight) is still what its people
        # field, for ATTACKER_MEMORY turns of the arsenal - not the era's floor, nor the weaker kind in view now
        legion_only = [seen[0], mock.Mock(seen_turn=12, owner=3, kind=legion.kind, veteran=False)]
        gone = {3: {howitzer.kind: 10, legion.kind: 12}}
        self.assertEqual(pool.raid_attackers(b(False, arsenal=gone, sightings=legion_only), 200.0)[1],
                         howitzer.attack_value)
        self.assertEqual(pool.raid_attackers(b(False, arsenal=gone, sightings=[]), 200.0)[1], howitzer.attack_value)
        # L116 ar3 t134: a veteran of the kind seen within the memory keeps the kind's veterancy when a green one of
        # it is all in view - the highest seen, not the latest sighting
        green = [mock.Mock(seen_turn=12, owner=3, kind=howitzer.kind, veteran=False)]
        vet = howitzer.attack_value * defence.VETERAN
        self.assertEqual(pool.raid_attackers(b(False, arsenal={3: {howitzer.kind: 12}}, sightings=green,
                                               veterans={3: {howitzer.kind: 10}}), 200.0)[1], vet)
        self.assertEqual(pool.raid_attackers(b(False, arsenal={3: {howitzer.kind: 12}}, sightings=green), 200.0)[1],
                         howitzer.attack_value)
        late = 10 + defence.ATTACKER_MEMORY + 1
        self.assertEqual(pool.raid_attackers(b(False, arsenal={3: {howitzer.kind: late}}, sightings=[], turn=late,
                                               veterans={3: {howitzer.kind: 10}}), 200.0)[1], howitzer.attack_value)
        self.assertEqual(pool.raid_attackers(b(False, arsenal={3: {howitzer.kind: 10}}, sightings=[], turn=late),
                                             200.0)[1], defence.ERA_ATTACK_SHARE * 200.0)
        # pass 207 (H202): one that has shown nothing is read by the era its cities are drawn in, at the most - the
        # visible era style, not ours: drawn ancient, a Cannon; modern, our own era's share; no city known, the share
        cannon = guard_kind("Cannon", 8, 1, 2, 40)
        artillery = replace(guard_kind("Artillery", 10, 1, 2, 50), firepower=2)
        kinds.update({UnitKey.CANNON: cannon, UnitKey.ARTILLERY: artillery, UnitKey.HOWITZER: howitzer})
        drawn = {e: mock.Mock(owner=4, drawn_era=e) for e in CityEra}
        self.assertEqual(pool.raid_attackers(b(False, met=(4,), known=(drawn[CityEra.ANCIENT],)), 200.0)[1],
                         cannon.attack_value)
        self.assertEqual(pool.raid_attackers(b(False, met=(4,), known=(drawn[CityEra.ANCIENT],
                                                                          drawn[CityEra.INDUSTRIAL])), 200.0)[1],
                         artillery.attack_value)
        self.assertEqual(pool.raid_attackers(b(False, met=(4,), known=(drawn[CityEra.MODERN],)), 200.0)[1],
                         min(defence.ERA_ATTACK_SHARE * 200.0, howitzer.attack_value))
        self.assertEqual(pool.raid_attackers(b(False, met=(4,), known=(drawn[CityEra.ANCIENT],)), 8.0)[1],
                         defence.ERA_ATTACK_SHARE * 8.0)           # never above our own era's share
        # pass 216: without the floor (the bulk's read-only line) the share alone, whatever era the map draws
        self.assertEqual(pool.raid_attackers(b(False, met=(4,), known=(drawn[CityEra.ANCIENT],)), 200.0,
                                             floor=False)[1], defence.ERA_ATTACK_SHARE * 200.0)


class ClustersTest(unittest.TestCase):
    """Our cities grouped by reach: every city of a cluster within reach of its hub."""

    def test_a_hub_is_the_city_that_reaches_the_most_worth(self) -> None:
        a, b, c, d = (city(x, w, 0.0) for x, w in ((20, 100), (24, 500), (28, 100), (60, 600)))
        reaches = {a.position: frozenset({a.position, b.position}),
                   b.position: frozenset({a.position, b.position, c.position}),
                   c.position: frozenset({b.position, c.position}),
                   d.position: frozenset({d.position})}
        out = pool.clusters((a, b, c, d), reaches)
        self.assertEqual([(g.hub, g.positions) for g in out],
                         [(b.position, (a.position, b.position, c.position)), (d.position, (d.position,))])

    def test_no_chain_beyond_the_hubs_reach(self) -> None:
        # a - b - c in a line, each reaching only its neighbours: single linkage would make one cluster of three
        a, b, c = city(20, 100, 0.0), city(24, 100, 0.0), city(28, 300, 0.0)
        reaches = {a.position: frozenset({a.position, b.position}),
                   b.position: frozenset({a.position, b.position, c.position}) - {c.position},
                   c.position: frozenset({b.position, c.position})}
        out = pool.clusters((a, b, c), reaches)
        self.assertEqual([g.positions for g in out], [(b.position, c.position), (a.position,)])

    def test_the_bot_groups_by_turns_to_arrival_and_counts_any_attacker_in_reach(self) -> None:
        from civ2bot.bots.strategist.bot import StrategistBot
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.knowledge = KNOWLEDGE
        bot.strategy = GrandStrategy(Posture.DEFEND, 0)
        bot.log = mock.MagicMock()
        rome, veii, antium = Position(20, 20), Position(28, 20), Position(60, 20)
        cities = [City("Rome", rome, 8, T("Warriors"), 0, 0, 10), City("Veii", veii, 4, T("Warriors"), 0, 0, 3),
                  City("Antium", antium, 4, T("Warriors"), 0, 0, 3)]
        near, far = unit(1, "Horsemen", 24, 20), unit(2, "Horsemen", 80, 20)
        bot.belief = belief(world(units=[near, far], cities=cities))
        bot.buildable = {T("Horsemen"), T("Warriors")}
        bot.standings = {c.position: defence.Standing(c.name, c.position, 1.0, 0.0, 1.0, 0.0, 300.0, 1.0, False)
                         for c in cities}
        readings = bot.read_pool()
        groups = {r.cluster.hub: r for r in readings}
        # Horsemen (2 moves) reach 4 grassland tiles in 2 turns: Rome and Veii (4 tiles) one cluster, Antium alone
        self.assertEqual(sorted(r.cluster.positions for r in readings), [(rome, veii), (antium,)])
        self.assertEqual(groups[rome].have, (1,))                              # the Horsemen 2 tiles from Rome
        self.assertEqual(groups[antium].have, ())                              # the far one reaches nothing
        self.assertEqual(len(bot.log.info.call_args_list), 2)                  # one POOL line a cluster
        # each city's terms are logged too, so a lab can refit the hazard and the raid's duel city by city
        kw = next(c.kwargs for c in bot.log.info.call_args_list if c.kwargs["hub"] == rome)
        self.assertEqual(len(kw["hazards"]), 2)
        self.assertEqual(kw["city_worths"], [round(c.worth) for c in groups[rome].cluster.cities])
        self.assertTrue(all(0.0 <= f <= 1.0 for f in kw["raid_falls"]))
        # pass 216: the arm off, the bulk's read-only raid-floor line on the same belief - one line, nothing decided
        bot.log.info.reset_mock()
        bot.say_raid_floor()
        self.assertEqual(len(bot.log.info.call_args_list), 1)
        kw = bot.log.info.call_args.kwargs
        self.assertEqual(kw["cities"], 3)
        self.assertLessEqual(kw["floored"], kw["bare"])

    def test_a_citys_works_are_the_buildings_its_window_lists(self) -> None:
        from types import SimpleNamespace
        from civ2bot.bots.strategist.bot import StrategistBot
        bot = StrategistBot(None)  # type: ignore[arg-type]
        bot.knowledge = KNOWLEDGE
        costs = {i.name: (i, c) for i, c in KNOWLEDGE.improvement_cost.items()}
        temple, library = costs["Temple"][0], costs["Library"][0]
        bits = bytearray(8)
        for i in (temple, library):
            bits[i.id // 8] |= 1 << (i.id % 8)
        bot.p = SimpleNamespace(view=SimpleNamespace(  # type: ignore[assignment]
            my_cities=lambda: [SimpleNamespace(x=20, y=20, improvements=bytes(bits))]))
        self.assertEqual(bot.works_shields(), {Position(20, 20): float(costs["Temple"][1] + costs["Library"][1])})


class FillOfferTest(unittest.TestCase):
    """A short pool is a build offer in its cluster's city with the most production, priced like any build."""

    def test_a_short_pool_offers_a_build_in_its_best_placed_city(self) -> None:
        rich = pool.Cluster(Position(20, 20), tuple(city(20 + 4 * i, 1500, 700, raid_fall=0.15) for i in range(4)))
        production = {Position(20, 20): 5, Position(24, 20): 12, Position(28, 20): 7}
        r = pool.read(rich, (), 80, 1.0, DISCOUNT, production)
        self.assertEqual((r.wanted, r.short, r.offer), (1, 1, Position(24, 20)))
        self.assertAlmostEqual(r.offer_worth, pool.relief(rich, 1, DISCOUNT) - pool.keep(1.0, DISCOUNT))
        self.assertGreater(r.offer_worth, 80)                                  # worth more than its shields
        full = pool.read(rich, (7,), 80, 1.0, DISCOUNT, production)
        self.assertIsNone(full.offer)                                          # one in reach, whatever its task
        self.assertEqual(len(full.places), 1)

    def test_the_offer_passes_over_a_city_whose_build_is_held(self) -> None:
        # L106: the best producer took the Apollo Program by the space plan, decided before the broker weighs any
        # offer - the pool's build goes to the next producer of the cluster, where it is weighed like any build
        rich = pool.Cluster(Position(20, 20), tuple(city(20 + 4 * i, 1500, 700, raid_fall=0.15) for i in range(4)))
        production = {Position(20, 20): 5, Position(24, 20): 12, Position(28, 20): 7}
        r = pool.read(rich, (), 80, 1.0, DISCOUNT, production, held=frozenset({Position(24, 20)}))
        self.assertEqual(r.offer, Position(28, 20))
        self.assertAlmostEqual(r.offer_worth, pool.read(rich, (), 80, 1.0, DISCOUNT, production).offer_worth)
        every = frozenset(rich.positions)
        self.assertEqual(pool.fill_city(rich, production, every), Position(24, 20))   # all held: the best still

    def test_the_bot_holds_the_space_yards_and_the_wonders_with_a_box(self) -> None:
        from civ2bot.bots.strategist.bot import StrategistBot
        wonder = T("Great Library")
        rome = City("Rome", Position(20, 20), 8, wonder, 40, 0, 10)
        veii = City("Veii", Position(24, 20), 6, wonder, 0, 0, 6)       # a wonder just begun: nothing in it to keep
        cumae = City("Cumae", Position(28, 20), 6, T("Warriors"), 30, 0, 6)
        capua = City("Capua", Position(32, 20), 6, T("Warriors"), 30, 0, 6)
        bot = StrategistBot.__new__(StrategistBot)
        bot.belief = belief(world(cities=[rome, veii, cumae, capua]))
        bot.knowledge = replace(KNOWLEDGE, wonders=frozenset({wonder}))  # type: ignore[arg-type]
        bot.changed_builds = {}
        bot.space_plan = {capua.position: ImprovementKey.APOLLO_PROGRAM}
        self.assertEqual(bot.builds_held(), frozenset({rome.position, capua.position}))

    def test_an_offer_in_a_city_the_space_program_takes_this_turn_moves_on(self) -> None:
        # L127 fx-P1 t121: the pool is read before the space program, which took Barcelona (the cluster's best
        # producer) for the Apollo Program the same turn - the offer moves to the next producer and is reviewed there
        from civ2bot.bots.strategist.bot import StrategistBot
        from civ2bot.bots.strategist.operations import Allocation
        rome = City("Rome", Position(20, 20), 8, T("Warriors"), 0, 0, 5)
        veii = City("Veii", Position(24, 20), 8, T("Warriors"), 10, 0, 12)
        cumae = City("Cumae", Position(28, 20), 8, T("Warriors"), 10, 0, 7)
        rich = pool.Cluster(rome.position, tuple(city(20 + 4 * i, 1500, 700, raid_fall=0.15) for i in range(3)))
        production = {c.position: c.shields_per_turn for c in (rome, veii, cumae)}
        bot = StrategistBot.__new__(StrategistBot)
        bot.log = mock.MagicMock()
        bot.belief = belief(world(cities=[rome, veii, cumae]))
        bot.knowledge = KNOWLEDGE
        bot.changed_builds = {}
        bot.space_plan = {}
        bot.review_now = set()
        bot.pool_offered = frozenset()
        bot.pool_kind = U("Horsemen")
        bot.pool_readings = (pool.read(rich, (), 80, 1.0, DISCOUNT, production, held=bot.builds_held()),)
        self.assertEqual(bot.pool_readings[0].offer, veii.position)
        bot.allocation = Allocation({}, Needs({}, 0, 0, 0, pool=bot.pool_offers()))
        bot.space_plan = {veii.position: ImprovementKey.APOLLO_PROGRAM}      # the program runs after the reading
        bot.place_pool_offers()
        self.assertEqual(bot.pool_readings[0].offer, cumae.position)
        self.assertEqual(set(bot.allocation.needs.pool), {cumae.position})
        self.assertEqual(bot.review_now, {cumae.position})                   # a new offer: weighed this turn
        bot.review_now.clear()
        bot.place_pool_offers()                                              # the same offer the turn after
        self.assertEqual(bot.review_now, set())

    def test_the_broker_prices_the_offer_as_a_build(self) -> None:
        from civ2bot.bots.strategist.broker import _unit_candidates
        rome = City("Rome", Position(20, 20), 8, T("Warriors"), 0, 0, 10)
        b = belief(world(cities=[rome]))
        armor = KNOWLEDGE.unit(U("Horsemen"))
        assert armor is not None
        units = {armor.kind: armor}
        needs = Needs({}, 0, 0, 0, pool={rome.position: pool.PoolOffer(Position(24, 20), armor.kind, 150.0)})
        out = [c for c in _unit_candidates(rome, b, GrandStrategy(Posture.DEFEND, 0), needs, units)
               if c.purpose is Purpose.POOL]
        self.assertEqual([(c.item, c.value, c.cost, c.city) for c in out],
                         [(armor.kind, 150.0, armor.cost, Position(24, 20))])
        self.assertTrue(broker.purpose_holds(Purpose.POOL, needs, rome.position))
        self.assertFalse(broker.purpose_holds(Purpose.POOL, Needs({}, 0, 0, 0), rome.position))
        self.assertTrue(broker.still_needed(armor.kind, KNOWLEDGE, needs, rome.position))


if __name__ == "__main__":
    unittest.main()
