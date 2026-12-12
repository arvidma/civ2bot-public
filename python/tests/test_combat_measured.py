"""The measured model of combat (`civilopedia.CombatModel.measured`, the combat lab's; the bot plays on the manual's):
each rule the combat lab read from the game, and the manual's model unchanged where it is not in use - and the
Strategist's strike (`strike.py`) on the manual's model where the two differ.

    python3 -m unittest discover -s python -t python
"""
from __future__ import annotations

import random
import unittest
from dataclasses import replace
from fractions import Fraction

from civ2bot import civilopedia as c
from civ2bot.bots.strategist import defence, strike
from civ2bot.bots.strategist.knowledge import Knowledge, UnitStats
from civ2bot.rulebook import Ability, Domain, UnitKey, UnitType
from civ2bot.world import Terrain
from tests.rules_fixture import RULES

MEASURED = c.CombatModel(measured=True, level=2)
MANUAL = c.CombatModel()


def kind(key: UnitKey | None, a: int, d: int, hp: int = 1, fp: int = 1, moves: int = 1,
         domain: Domain = Domain.GROUND, abilities: tuple[Ability, ...] = (), range_: int = 0) -> UnitType:
    """A unit type at the game table's place of `key` (so that its key is the game's), with these figures."""
    return UnitType(key.value if key is not None else 60, key.standard_name if key is not None else "x", domain, moves,
                    range_, a, d, hp, fp, 10, 0, None, None, frozenset(abilities), True)


WARRIORS = kind(UnitKey.WARRIORS, 1, 1)
PHALANX = kind(UnitKey.PHALANX, 1, 2)
ARCHERS = kind(UnitKey.ARCHERS, 3, 2)
LEGION = kind(UnitKey.LEGION, 4, 2)
PIKEMEN = kind(UnitKey.PIKEMEN, 1, 2, abilities=(Ability.DOUBLE_DEFENSE_VS_HORSE,))
MUSKETEERS = kind(UnitKey.MUSKETEERS, 3, 3, 2)
PARTISANS = kind(UnitKey.PARTISANS, 4, 4, 2, moves=1, abilities=(Ability.IGNORES_ZOC,))
MARINES = kind(UnitKey.MARINES, 8, 5, 2)
MECH_INF = kind(UnitKey.MECH_INF, 6, 6, 3, moves=3)
HORSEMEN = kind(UnitKey.HORSEMEN, 2, 1, moves=2)
KNIGHTS = kind(UnitKey.KNIGHTS, 4, 2, moves=2)
DRAGOONS = kind(UnitKey.DRAGOONS, 5, 1, 2, moves=2)
SETTLERS = kind(UnitKey.SETTLERS, 0, 1, 2)
DIPLOMAT = kind(UnitKey.DIPLOMAT, 0, 1, moves=2)
FIGHTER = kind(UnitKey.FIGHTER, 4, 3, 2, 2, 10, Domain.AIR, (Ability.ATTACKS_AIR,), 1)
BOMBER = kind(UnitKey.BOMBER, 12, 1, 2, 2, 8, Domain.AIR, (), 2)
HELICOPTER = kind(UnitKey.HELICOPTER, 10, 3, 2, 2, 6, Domain.AIR, (), 0)
CRUISE = kind(UnitKey.CRUISE_MISSILE, 18, 0, 1, 3, 12, Domain.AIR, (Ability.DESTROYED_AFTER_ATTACK,), 1)
FRIGATE = kind(UnitKey.FRIGATE, 4, 2, 2, 1, 4, Domain.SEA)
DESTROYER = kind(UnitKey.DESTROYER, 4, 4, 3, 1, 8, Domain.SEA)
BATTLESHIP = kind(UnitKey.BATTLESHIP, 12, 12, 4, 2, 4, Domain.SEA)
SUBMARINE = kind(UnitKey.SUBMARINE, 12, 2, 3, 2, 3, Domain.SEA, (Ability.SUBMARINE,))
AEGIS = kind(UnitKey.AEGIS_CRUISER, 8, 8, 3, 2, 5, Domain.SEA, (Ability.DOUBLE_DEFENSE_VS_AIR,))


def stats(t: UnitType) -> UnitStats:
    """The Strategist's reduction of a unit type."""
    return UnitStats(t, t.domain, t.attack, t.defense, t.moves, t.hit_points, t.firepower, t.cost,
                     range=t.range, abilities=t.abilities)


class MeasuredTest(unittest.TestCase):
    def setUp(self) -> None:
        self.was = c.use_combat_model(MEASURED)

    def tearDown(self) -> None:
        c.use_combat_model(self.was)

    def d(self, unit: UnitType, terrain: Terrain | None = Terrain.GRASSLAND, **kw: object) -> float:
        return c.defense_strength(unit, terrain, **kw)  # type: ignore[arg-type]


class TheRound(MeasuredTest):
    def test_a_draw_of_two_numbers_the_attackers_strictly_greater(self) -> None:
        """Rule 1: each side draws below 8 x its strength, counted exactly (Madrid: Horsemen 2 against a veteran
        Phalanx dug in behind walls on grassland with a river, 2 x 1.5 x 1.5 x 3 = 13.5: 120 of 16 x 108 pairs)."""
        self.assertEqual(c.draws(13.5), 108)
        self.assertEqual(c.draw_chance(2, 13.5), float(Fraction(120, 16 * 108)))
        self.assertAlmostEqual(c.draw_chance(2, 9), 0.104, places=3)            # the walled lab city, 0.102 measured
        self.assertAlmostEqual(c.draw_chance(4, 1), 0.859, places=3)            # Legion vs Warriors, 0.877
        self.assertAlmostEqual(c.draw_chance(1, 1), 0.4375, places=4)           # even strengths: ties to the defender
        self.assertEqual(c.draw_chance(1, 0), 7 / 8)                            # defence 0 still draws (0.871)
        self.assertEqual(c.draw_chance(0, 1), 0.0)
        for a, d in ((1.0, 3.0), (2.0, 2.0), (6.0, 1.5), (13.5, 2.0)):
            pairs = sum(1 for x in range(c.draws(a)) for y in range(c.draws(d)) if x > y)
            self.assertAlmostEqual(c.draw_chance(a, d), pairs / (c.draws(a) * c.draws(d)), places=12)

    def test_odds_and_a_fight_fought_out_rest_on_the_draw(self) -> None:
        a, d = c.Fighter(2.0, 10, 1), c.Fighter(2.0, 10, 1)
        p = c.draw_chance(2.0, 2.0)
        self.assertAlmostEqual(c.attack_odds(a, d), c._win(round(p, 6), 10, 10), places=12)
        self.assertLess(c.attack_odds(a, d), 0.5)
        self.assertLess(c.attack_odds(c.Fighter(1.0, 10, 1), c.Fighter(0.0, 10, 1)), 1.0)   # defence 0 draws
        rng = random.Random(3)
        runs = [c.fight_out(rng, c.Fighter(3.0, 10, 1), c.Fighter(2.0, 10, 1)) for _ in range(3000)]
        self.assertAlmostEqual(sum(w for w, _, _ in runs) / len(runs),
                               c.attack_odds(c.Fighter(3.0, 10, 1), c.Fighter(2.0, 10, 1)), delta=0.03)

    def test_the_manuals_round_where_the_arm_is_off(self) -> None:
        with c.combat_model_used(MANUAL):
            self.assertEqual(c.round_chance(2, 13.5), 2 / 15.5)
            self.assertEqual(c.attack_odds(c.Fighter(1, 10, 1), c.Fighter(0, 10, 1)), 1.0)
            self.assertAlmostEqual(c.attack_odds(c.Fighter(1, 10, 1), c.Fighter(1, 10, 1)), 0.5, places=6)
            self.assertEqual(c.defense_strength(PHALANX, Terrain.HILLS, river=True), 6.0)
            self.assertEqual(c.defense_strength(PHALANX, None, in_city=True), 3.0)          # in a city: x1.5
            self.assertEqual(c.defense_strength(PHALANX, None, fortified=True, fortress=True, great_wall=True,
                                                barbarian=True), 3.0)     # the measured facts weigh nothing
            a, _ = c.strengths(PARTISANS, SETTLERS, None, attacker_side=c.Side.OURS, defender_side=c.Side.RIVAL)
            self.assertEqual(a.strength, 4.0)
            self.assertEqual(defence.heal_turns(0.8, False), 3)


class TheDefence(MeasuredTest):
    def test_a_unit_in_a_city_is_fortified_only_when_dug_in(self) -> None:
        """Rule 2: three undug Phalanx 0.282, one dug in 0.212."""
        self.assertEqual(self.d(PHALANX, in_city=True), 2.0)
        self.assertEqual(self.d(PHALANX, in_city=True, fortified=True), 3.0)

    def test_walls_replace_dug_in_and_the_great_wall_is_walls(self) -> None:
        """Rule 3: walls x3 in place of x1.5; the owner's Great Wall the same, not against ships."""
        self.assertEqual(self.d(PHALANX, in_city=True, fortified=True, walls=True, attacker=HORSEMEN), 6.0)
        self.assertEqual(self.d(PHALANX, in_city=True, fortified=True, great_wall=True, attacker=HORSEMEN), 6.0)
        self.assertEqual(self.d(PHALANX, in_city=True, fortified=True, great_wall=True, attacker=FRIGATE), 3.0)
        self.assertEqual(self.d(PHALANX, in_city=True, walls=True), 6.0)           # dug in or not

    def test_a_fortress_doubles_but_not_against_air(self) -> None:
        """Rule 4: Legion vs Phalanx on a fortress 0.483 (x2 0.500); Bomber vs dug-in Musketeers on one 0.796."""
        self.assertEqual(self.d(PHALANX, fortress=True, fortified=True, attacker=LEGION), 4.0)
        self.assertEqual(self.d(MUSKETEERS, fortress=True, fortified=True, attacker=BOMBER), 4.5)
        self.assertEqual(self.d(MUSKETEERS, fortress=True, attacker=BOMBER), 3.0)

    def test_a_river_adds_half_and_jungle_is_half_again(self) -> None:
        """Rule 5: hills + river x2.5 (Catapult 0.440; x2.5 0.400, x3 0.333)."""
        self.assertEqual(self.d(PHALANX, Terrain.HILLS, river=True), 5.0)
        self.assertEqual(self.d(PHALANX, Terrain.MOUNTAINS, river=True), 7.0)
        self.assertEqual(self.d(PHALANX, Terrain.JUNGLE), 3.0)
        self.assertEqual(c.terrain_defense(Terrain.HILLS, True), 2.5)
        with c.combat_model_used(MANUAL):
            self.assertEqual(c.terrain_defense(Terrain.HILLS, True), 3.0)

    def test_the_city_works(self) -> None:
        """Rule 6: Coastal Fortress x2 against ships on top of dug in, never against Marines; SAM x2 against air
        and missiles; SDI x2 against missiles only; both x4; AEGIS x3 against air, x5 against missiles."""
        city = dict(in_city=True, fortified=True)
        self.assertEqual(self.d(MUSKETEERS, coastal=True, attacker=FRIGATE, **city), 9.0)
        self.assertEqual(self.d(MUSKETEERS, coastal=True, attacker=MARINES, **city), 4.5)
        self.assertEqual(self.d(MECH_INF, sam=True, attacker=BOMBER, **city), 18.0)
        self.assertEqual(self.d(MECH_INF, sam=True, attacker=CRUISE, **city), 18.0)
        self.assertEqual(self.d(MECH_INF, sdi=True, attacker=CRUISE, **city), 18.0)
        self.assertEqual(self.d(MECH_INF, sdi=True, attacker=BOMBER, **city), 9.0)
        self.assertEqual(self.d(MECH_INF, sam=True, sdi=True, attacker=CRUISE, **city), 36.0)
        self.assertEqual(self.d(AEGIS, Terrain.OCEAN, attacker=BOMBER), 24.0)
        self.assertEqual(self.d(AEGIS, Terrain.OCEAN, attacker=CRUISE), 40.0)

    def test_air_and_sea_special_cases(self) -> None:
        """Rule 7: a Fighter in a city x4 against bombers, x2 against a fighter; a Helicopter attacked by a fighter
        at half and firepower 1; shore bombardment 1 against 1; a ship in port strikes with 1 and its land or air
        attacker with twice its own; a Submarine attacked by a ship strikes with 1."""
        self.assertEqual(self.d(FIGHTER, in_city=True, attacker=BOMBER), 12.0)
        self.assertEqual(self.d(FIGHTER, in_city=True, attacker=FIGHTER), 6.0)
        self.assertEqual(self.d(FIGHTER, in_city=True, attacker=LEGION), 3.0)
        self.assertEqual(self.d(FIGHTER, attacker=BOMBER), 3.0)                    # out of a city: none
        a, d = c.strengths(FIGHTER, HELICOPTER, Terrain.GRASSLAND)
        self.assertEqual((d.strength, a.firepower, d.firepower), (1.5, 2, 1))
        a, d = c.strengths(BATTLESHIP, MECH_INF, Terrain.HILLS, fortified=True)
        self.assertEqual((a.firepower, d.firepower), (1, 1))
        self.assertAlmostEqual(c.round_chance(a.strength, d.strength), 0.330, places=3)    # measured 0.328
        a, d = c.strengths(BOMBER, BATTLESHIP, Terrain.PLAINS, in_city=True)
        self.assertEqual((a.firepower, d.firepower, d.strength), (4, 1, 12.0))     # no ground, no digging in
        a, d = c.strengths(LEGION, DESTROYER, Terrain.PLAINS, river=True, in_city=True)
        self.assertEqual((a.firepower, d.firepower, d.strength), (2, 1, 4.0))     # Osaka: D 4 (0.470)
        a, d = c.strengths(DESTROYER, BATTLESHIP, Terrain.PLAINS, in_city=True)
        self.assertEqual((a.firepower, d.firepower), (1, 2))                       # a ship against one in port
        _, d = c.strengths(DESTROYER, SUBMARINE, Terrain.OCEAN)
        self.assertEqual(d.firepower, 1)

    def test_partisans_and_pikemen(self) -> None:
        """Rule 7: Partisans x8 against a unit of attack 0; Pikemen x1.5 only against mounted units of 1 hit
        point (Knights yes, Dragoons no)."""
        a, _ = c.strengths(PARTISANS, SETTLERS, Terrain.GRASSLAND)
        self.assertEqual(a.strength, 32.0)
        a, _ = c.strengths(PARTISANS, MUSKETEERS, Terrain.GRASSLAND)
        self.assertEqual(a.strength, 4.0)
        self.assertEqual(self.d(PIKEMEN, attacker=KNIGHTS), 3.0)
        self.assertEqual(self.d(PIKEMEN, attacker=DRAGOONS), 2.0)
        self.assertEqual(self.d(PIKEMEN, attacker=LEGION), 2.0)


class TheSidesAndTheLevel(MeasuredTest):
    def test_the_barbarians_attack_by_level_and_their_archers_defend_at_one(self) -> None:
        """Rule 8: x0.25 .. x1.5 from Chieftain to Deity; their Archers D1, ours D2."""
        for level, x in enumerate((0.25, 0.5, 0.75, 1.0, 1.25, 1.5)):
            with c.combat_model_used(c.CombatModel(measured=True, level=level)):
                a, _ = c.strengths(LEGION, MUSKETEERS, Terrain.GRASSLAND, attacker_side=c.Side.BARBARIAN,
                                   defender_side=c.Side.OURS)
                self.assertEqual(a.strength, 4.0 * x)
        _, d = c.strengths(HORSEMEN, ARCHERS, Terrain.GRASSLAND, attacker_side=c.Side.OURS,
                           defender_side=c.Side.BARBARIAN)
        self.assertEqual(d.strength, 1.0)
        _, d = c.strengths(HORSEMEN, ARCHERS, Terrain.GRASSLAND, attacker_side=c.Side.OURS,
                           defender_side=c.Side.RIVAL)
        self.assertEqual(d.strength, 2.0)

    def test_chieftain_doubles_our_attack_on_the_computers_units(self) -> None:
        with c.combat_model_used(c.CombatModel(measured=True, level=c.CHIEFTAIN)):
            a, _ = c.strengths(LEGION, PHALANX, None, attacker_side=c.Side.OURS, defender_side=c.Side.RIVAL)
            self.assertEqual(a.strength, 8.0)
            a, _ = c.strengths(LEGION, PHALANX, None, attacker_side=c.Side.RIVAL, defender_side=c.Side.OURS)
            self.assertEqual(a.strength, 4.0)
        with c.combat_model_used(c.CombatModel(measured=True, level=None)):
            a, _ = c.strengths(LEGION, PHALANX, None, attacker_side=c.Side.OURS, defender_side=c.Side.RIVAL)
            self.assertEqual(a.strength, 4.0)                                   # the level unread: x1

    def test_our_great_wall_doubles_our_attack_on_barbarians(self) -> None:
        with c.combat_model_used(c.CombatModel(measured=True, level=2, great_wall=True)):
            a, _ = c.strengths(HORSEMEN, PHALANX, None, attacker_side=c.Side.OURS, defender_side=c.Side.BARBARIAN)
            self.assertEqual(a.strength, 4.0)
            a, _ = c.strengths(HORSEMEN, PHALANX, None, attacker_side=c.Side.OURS, defender_side=c.Side.RIVAL)
            self.assertEqual(a.strength, 2.0)


class TheDefenderSent(unittest.TestCase):
    def test_the_integer_rank(self) -> None:
        """Rule 9: defence x8, half again veteran, half again dug in, x hp left // whole; the first of equals."""
        self.assertEqual(c.defender_rank(2, False, False, 10, 10), 16)
        self.assertEqual(c.defender_rank(2, True, True, 10, 10), 36)
        self.assertEqual(c.defender_rank(3, True, True, 9, 20), 54 * 9 // 20)
        # a fresh Phalanx dug in before a veteran Musketeers dug in at 40 % health
        self.assertGreater(c.defender_rank(2, False, True, 10, 10), c.defender_rank(3, True, True, 8, 20))

    def test_the_strike_sends_the_defender_least_likely_to_lose(self) -> None:
        """The strike plans on the manual's model: the defender sent is the one the attacker is least likely to beat,
        the Pikemen's bonus against horse counted."""
        pike, phal, horse = stats(PIKEMEN), stats(PHALANX), stats(HORSEMEN)
        g = strike.Garrison((strike.Defender(phal, 1.0), strike.Defender(pike, 0.0)), terrain=Terrain.GRASSLAND)
        inside = [strike._Unit(d.stats, d.veteran >= 0.5, d.stats.hit_points * 10) for d in g.defenders]
        a = strike.Attacker(1, horse)
        # the veteran Phalanx (3 x 1.5 = 4.5 dug in) against the Pikemen (2 x 1.5 x 1.5 = 4.5): equal, the first
        self.assertEqual(strike._defender_for(a, inside, g, False, False, False), 0)
        g2 = strike.Garrison((strike.Defender(phal, 0.0), strike.Defender(pike, 0.0)), terrain=Terrain.GRASSLAND)
        inside2 = [strike._Unit(d.stats, False, d.stats.hit_points * 10) for d in g2.defenders]
        self.assertEqual(strike._defender_for(a, inside2, g2, False, False, False), 1)  # the Pikemen vs horse


class TheHealing(unittest.TestCase):
    def test_healing_by_the_measured_table(self) -> None:
        """Rule 11: 40 % a turn in a city for land units, a Barracks whole; ships and aircraft 20 %, whole with a
        Port Facility or Airport."""
        self.assertEqual(c.heal_share(Domain.GROUND, True), 0.4)
        self.assertEqual(c.heal_share(Domain.GROUND, True, works=True), 1.0)
        self.assertEqual(c.heal_share(Domain.SEA, True), 0.2)
        self.assertEqual(c.heal_share(Domain.AIR, True, works=True), 1.0)
        self.assertEqual(c.heal_share(Domain.GROUND, False, beside_city=True), 0.2)
        self.assertEqual(c.heal_share(Domain.GROUND, False, beside_city=True, works=True), 0.3)
        self.assertEqual(c.heal_share(Domain.GROUND, False, fortress=True), 0.2)
        self.assertEqual(c.heal_share(Domain.SEA, False), 0.1)


class TheCount(unittest.TestCase):
    def test_an_estimate_of_one_can_still_learn_a_second_defender(self) -> None:
        """k009a Kaupang t147-148 (a size-3 city's prior one Phalanx, no doubt): six Horsemen lost one after another,
        the odds climbing 0.37 → 0.96 on the wear assumed while the count stayed at 1.0 - the prior's mean of exactly
        one spread nothing above it. With the fought doubt the losses read a second defender."""
        k = Knowledge.from_rulebook(RULES)
        phalanx, horse = k.unit(UnitKey.PHALANX), k.unit(UnitKey.HORSEMEN)
        assert phalanx is not None and horse is not None
        attacker = strike.Attacker(1, horse)
        g = strike.Garrison((strike.Defender(phalanx, 0.3),), terrain=Terrain.GRASSLAND)
        self.assertEqual(g.expected, 1.0)
        stuck, taught = strike.Count.of(g), strike.Count.of(g, doubt=0.25)
        for _ in range(6):
            stuck, taught = stuck.after(attacker, False), taught.after(attacker, False)
        self.assertAlmostEqual(stuck.at_start, 1.0)                     # the degenerate prior
        self.assertGreater(taught.at_start, 2.0)
        self.assertGreater(strike.simulate(stuck.left(), [attacker]).killed, 0.9)
        self.assertLess(strike.simulate(taught.left(), [attacker]).killed, 0.6)


class TheBars(unittest.TestCase):
    """A bar on a fight's odds set on the manual's model is read through the reference duel by the measured one
    (`civilopedia.odds_as_set`); the manual's reads it as it stands."""

    def test_the_manuals_model_reads_a_bar_as_it_stands(self) -> None:
        with c.combat_model_used(MANUAL):
            for bar in (0.25, 0.3, 0.6, 0.65, 0.7, 0.9):
                self.assertEqual(c.odds_as_set(bar), bar)

    def test_the_measured_model_reads_the_same_fights_through_the_reference_duel(self) -> None:
        expected = {0.25: 0.065, 0.3: 0.094, 0.6: 0.567, 0.65: 0.682, 0.7: 0.771, 0.9: 0.974}
        with c.combat_model_used(MEASURED):
            for bar, read in expected.items():
                self.assertAlmostEqual(c.odds_as_set(bar), read, delta=0.001)
                # the same fight passes: the ratio where the manual reads the bar, weighed by each model
                ratio = next(r / 1000 for r in range(100, 5000) if c._win(round(r / 1000 / (1 + r / 1000), 6), 10, 10)
                             >= bar)
                measured = c._win(round(c.draw_chance(ratio * c.REFERENCE_DEFENCE, c.REFERENCE_DEFENCE), 6), 10, 10)
                self.assertAlmostEqual(measured, read, delta=0.02)
            self.assertEqual(c.odds_as_set(0.0), 0.0)
            self.assertEqual(c.odds_as_set(1.0), 1.0)


class TheArm(unittest.TestCase):
    """H199 (CIV2BOT_MEASURED_COMBAT): the measured model in every attack decision for the seat's whole run."""

    def test_h199_is_drawn_by_the_match(self) -> None:
        from civ2bot.bots.strategist.experiments import UNDRAWN, Experiment, arm_of
        e = Experiment.H199
        self.assertEqual(e.value, "CIV2BOT_MEASURED_COMBAT")
        self.assertNotIn(e, UNDRAWN)
        self.assertFalse(arm_of(e, {e.value: "off"}))
        self.assertTrue(arm_of(e, {e.value: "on"}))
        salts = {arm_of(e, {"CIV2BOT_AB_SALT": f"s{i}"}) for i in range(16)}
        self.assertEqual(salts, {True, False})

    def _bot(self, on: bool) -> "object":
        from unittest import mock
        from civ2bot.bots.strategist.bot import StrategistBot
        from civ2bot.bots.strategist.experiments import Experiment
        bot = StrategistBot.__new__(StrategistBot)
        bot.experiments = mock.MagicMock()
        bot.experiments.plays = lambda e: on and e is Experiment.H199
        bot.level_read = 4
        bot.log = mock.MagicMock()
        return bot

    def test_the_run_weighs_by_the_arms_model_and_puts_the_one_before_back(self) -> None:
        from unittest import mock
        from civ2bot.botkit import BotBase
        for on in (True, False):
            seen: list[c.CombatModel] = []
            bot = self._bot(on)
            with mock.patch.object(BotBase, "play", lambda self, until, timeout=None: seen.append(c.combat_model())):
                bot.play(10)  # type: ignore[attr-defined]
            self.assertEqual(seen, [c.CombatModel(measured=on)])
            self.assertEqual(c.combat_model(), MANUAL)

    def test_the_level_is_set_once_a_turn_and_the_duels_forgotten_where_it_changes(self) -> None:
        from unittest import mock
        bot = self._bot(True)
        with c.combat_model_used(c.CombatModel(measured=True)):
            with mock.patch.object(defence, "forget_duels") as forget:
                bot.tune_combat_model()  # type: ignore[attr-defined]
                self.assertEqual(c.combat_model(), c.CombatModel(measured=True, level=4))
                self.assertEqual(forget.call_count, 1)
                bot.tune_combat_model()  # type: ignore[attr-defined]
                self.assertEqual(forget.call_count, 1)          # unchanged: the cache stands
        # the manual's model is left alone (the off arm)
        bot = self._bot(False)
        bot.tune_combat_model()  # type: ignore[attr-defined]
        self.assertEqual(c.combat_model(), MANUAL)

    def test_the_calibration_line_tells_a_weaker_attacker_from_a_stronger(self) -> None:
        """`strike.weaker`: Archers (A3) against a dug-in Phalanx in a city (D2 x1.5 = 3) is no round under even;
        Horsemen (A2) are; a Legion (A4) against Warriors in the open is stronger. No defender: None."""
        city = strike.Garrison((strike.Defender(stats(PHALANX)),), terrain=Terrain.GRASSLAND)
        self.assertFalse(strike.weaker(city, strike.Attacker(1, stats(ARCHERS))))
        self.assertTrue(strike.weaker(city, strike.Attacker(1, stats(HORSEMEN))))
        walled = replace(city, walls=1.0)
        self.assertTrue(strike.weaker(walled, strike.Attacker(1, stats(LEGION))))
        field = strike.Garrison((strike.Defender(stats(WARRIORS), fortified=False),), terrain=Terrain.GRASSLAND,
                                stack=True)
        self.assertFalse(strike.weaker(field, strike.Attacker(1, stats(LEGION))))
        self.assertIsNone(strike.weaker(strike.Garrison(()), strike.Attacker(1, stats(LEGION))))


class TheDefault(unittest.TestCase):
    def test_the_manuals_model_is_the_default(self) -> None:
        self.assertEqual(c.combat_model(), MANUAL)
        self.assertFalse(c.CombatModel().measured)


if __name__ == "__main__":
    unittest.main()
