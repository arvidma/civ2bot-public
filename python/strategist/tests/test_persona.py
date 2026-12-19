"""The persona (strategist/persona.py): its encoding, its draw for a bulk match's seats, and each knob reaching the
constants it multiplies."""
from __future__ import annotations

import math
import unittest
from collections import Counter
from unittest import mock

from civ2bot.rulebook import People
from strategist import image, persona
from strategist.image import US, Deed, Ledger, Reputations
from strategist.persona import LEVELS, STANDARD, Knob, Persona
from strategist.strategy import WEIGHTS, GrandStrategy, Posture, Situation, reconsider, scores

ZULU = People(5, "Zulus", "Zulu", "")


class Encoding(unittest.TestCase):
    def test_round_trip(self) -> None:
        p = Persona(expansion=1.41, peace=0.5, memory=2.0)
        self.assertEqual(p.encode(), "expansion=1.41,peace=0.5,memory=2")
        self.assertEqual(persona.parse(p.encode()), p)
        self.assertEqual(STANDARD.encode(), "")
        self.assertEqual(persona.parse(""), STANDARD)
        self.assertTrue(STANDARD.standard)
        self.assertFalse(p.standard)
        self.assertEqual(p.describe(), "expansion x1.41 research x1 peace x0.5 anger x1 memory x2")
        self.assertEqual(STANDARD.describe(), "standard")

    def test_no_setting_is_the_standard(self) -> None:
        self.assertEqual(persona.from_env({}), STANDARD)
        self.assertEqual(persona.from_env({persona.PERSONA_ENV: "anger=2"}), Persona(anger=2.0))

    def test_what_does_not_parse_is_refused(self) -> None:
        for bad in ("greed=2", "peace", "peace=x", "peace=9", "peace=0", "peace=nan", "peace=1,peace=2"):
            with self.assertRaises(ValueError, msg=bad):
                persona.parse(bad)


class Draw(unittest.TestCase):
    def test_the_draw_is_fixed_by_match_and_seat(self) -> None:
        self.assertEqual(persona.draw("b500", 3), persona.draw("b500", 3))
        drawn = [persona.draw(f"b{n}", s) for n in range(200) for s in (3, 4)]
        self.assertGreater(len(set(drawn)), 150)                       # seats and matches differ
        for k in Knob:
            levels = Counter(p.of(k) for p in drawn)
            self.assertEqual(set(levels), set(LEVELS))                  # every level drawn ...
            self.assertGreater(min(levels.values()), len(drawn) / len(LEVELS) / 2)   # ... about evenly
        # the levels are even steps on the log scale, the standard in the middle
        steps = [math.log2(b / a) for a, b in zip(LEVELS, LEVELS[1:])]
        self.assertTrue(all(abs(st - 0.5) < 0.02 for st in steps))
        self.assertEqual(LEVELS[len(LEVELS) // 2], 1.0)

    def test_standard_seats(self) -> None:
        self.assertEqual([persona.standard_seats(n) for n in range(6)], [0, 1, 1, 2, 2, 2])


class KnobsReachTheirConstants(unittest.TestCase):
    def test_expansion_and_research_multiply_every_postures_weights(self) -> None:
        p = Persona(expansion=2.0, research=0.5)
        for posture in Posture:
            base = GrandStrategy(posture, 0).weights
            w = GrandStrategy(posture, 0, persona=p).weights
            self.assertAlmostEqual(w.expansion, WEIGHTS[posture].expansion * 2.0)
            self.assertAlmostEqual(w.science, WEIGHTS[posture].science * 0.5)
            self.assertEqual((w.food, w.shields, w.trade, w.security), (base.food, base.shields, base.trade, base.security))

    def test_expansion_multiplies_the_expand_score_and_the_strategy_carries_the_persona(self) -> None:
        s = Situation(turn=10, cities=3, good_sites=4, danger=0.0, max_cities=100)
        self.assertAlmostEqual(scores(s, Persona(expansion=0.5))[Posture.EXPAND], scores(s)[Posture.EXPAND] * 0.5)
        self.assertEqual(scores(s, Persona(expansion=0.5))[Posture.BUILD_UP], scores(s)[Posture.BUILD_UP])
        p = Persona(research=2.0)
        first = reconsider(None, s, persona=p)
        self.assertEqual(first.persona, p)
        self.assertEqual(reconsider(GrandStrategy(Posture.BUILD_UP, 9), s, persona=p).persona, p)

    def test_a_strategy_remembered_without_the_field_reads_the_standard(self) -> None:
        g = GrandStrategy(Posture.EXPAND, 0)
        object.__delattr__(g, "persona")                     # as unpickled from a memory before the field
        self.assertEqual(g.persona, STANDARD)
        self.assertEqual(g.weights, GrandStrategy(Posture.EXPAND, 0).weights)

    def test_anger_and_memory_reach_the_grievance(self) -> None:
        ledger = Ledger(ZULU)
        ledger.add(Deed.CITY_TAKEN, 10, US, "a city", severity=40.0)
        turns = image.grudge_turns(40.0)
        self.assertEqual(ledger.grievance(11), 40.0)
        self.assertEqual(ledger.grievance(11, Persona(anger=2.0)), 80.0)
        self.assertEqual(ledger.grievance(11, Persona(anger=4.0)), 100.0)            # within the scale
        self.assertEqual(ledger.grievance(10 + turns), 0.0)                          # forgiven ...
        self.assertEqual(ledger.grievance(10 + turns, Persona(memory=2.0)), 40.0)    # ... later by the long memory
        self.assertEqual(ledger.grievance(10 + turns // 2 + 1, Persona(memory=0.5)), 0.0)
        self.assertEqual(image.grudge_turns(40.0, 2.0), round(2 * (5 + 60 * 0.4 ** 1.5)))
        # retribution and the shut door follow the felt severity
        self.assertGreater(image.retribution(ledger.grievance(11, Persona(anger=2.0))), image.retribution(40.0))
        mild = Reputations({ZULU: Ledger(ZULU)})
        mild.of(ZULU).add(Deed.WAR_DECLARED, 10, US, severity=15.0)                 # below SHUNNED ...
        self.assertFalse(mild.shunned(ZULU, 11))
        self.assertTrue(mild.shunned(ZULU, 11, Persona(anger=2.0)))                 # ... not to an angry persona
        self.assertFalse(mild.trusted(ZULU, 11 + image.grudge_turns(15.0) + 1, Persona(memory=4.0)))

    def test_memory_reaches_the_betrayals_shut_out(self) -> None:
        r = Reputations()
        r.of(ZULU).add(Deed.CITY_BOUGHT, 100, US, severity=30.0)
        later = 100 + image.BREACH_HALF_LIFE
        self.assertFalse(r.shunned(ZULU, later))
        self.assertTrue(r.shunned(ZULU, later, Persona(memory=1.41)))
        self.assertFalse(r.shunned(ZULU, 100 + image.BREACH_HALF_LIFE // 2 + 1, Persona(memory=0.5)))

    def test_peace_reaches_the_wars_price_and_the_pauses_worth(self) -> None:
        from strategist.bot import StrategistBot
        prices = {}
        for peace in (1.0, 2.0):
            bot = StrategistBot(None)  # type: ignore[arg-type]
            bot.persona = Persona(peace=peace)
            bot.belief = mock.MagicMock()
            bot.belief.world.powers = []
            bot.belief.at_war_with.return_value = False
            with mock.patch.object(bot, "war_losses", return_value={3: 1.0}), \
                    mock.patch.object(bot, "provoked_cost", return_value=100.0), \
                    mock.patch.object(bot, "victory_weight", return_value=1.0), \
                    mock.patch.object(bot, "war_loss_cap", return_value=1e9), \
                    mock.patch.object(bot, "_pause_worth", return_value=40.0), \
                    mock.patch.object(bot, "truce_exposure", return_value=10.0), \
                    mock.patch.object(bot, "_losing", return_value=False), \
                    mock.patch.object(bot, "fight_on_gain", return_value=7.0):
                prices[peace] = (bot.war_costs()[3], bot._pause_terms(3))
        self.assertAlmostEqual(prices[2.0][0], 2 * prices[1.0][0])
        _, _, spared, exposure, gain = prices[1.0][1]
        _, _, spared2, exposure2, gain2 = prices[2.0][1]
        self.assertEqual((spared2, exposure2, gain2), (2 * spared, 2 * exposure, gain))   # fighting on is no peace's


class TheBotReadsItsPersona(unittest.TestCase):
    def test_from_the_settings_and_the_standard_where_it_does_not_parse(self) -> None:
        from strategist.bot import StrategistBot
        with mock.patch.dict("os.environ", {persona.PERSONA_ENV: "research=0.5"}):
            self.assertEqual(StrategistBot(None).persona, Persona(research=0.5))  # type: ignore[arg-type]
        with mock.patch.dict("os.environ", {persona.PERSONA_ENV: "greed=3"}):
            bot = StrategistBot(None)  # type: ignore[arg-type]
        self.assertEqual(bot.persona, STANDARD)
        self.assertIsNotNone(bot.persona_unread)
        self.assertIn("persona", StrategistBot.NOT_REMEMBERED)


if __name__ == "__main__":
    unittest.main()
