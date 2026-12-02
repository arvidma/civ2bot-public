import pickle
import unittest

from civ2bot.bots.strategist.recent import Recent


class RecentTest(unittest.TestCase):
    def test_a_key_holds_for_the_horizon_and_lapses(self) -> None:
        r: Recent[str] = Recent(3)
        r.note("a", 10)
        self.assertTrue(all(r.recent("a", t) for t in (10, 11, 12)))
        self.assertFalse(r.recent("a", 13))
        self.assertFalse(r.recent("a", 9))                  # a match gone back to a save: not noted yet, there
        self.assertFalse(r.recent("b", 10))

    def test_what_lapsed_is_forgotten_as_notes_come(self) -> None:
        r: Recent[int] = Recent(1)
        r.note(1, 5)
        r.note(2, 5)
        self.assertEqual(sorted(r.holding(5)), [1, 2])
        r.note(3, 6)
        self.assertEqual(dict(r), {3: 6})
        r.forget(7)
        self.assertEqual(dict(r), {})

    def test_it_is_a_dict_underneath_and_pickles_with_its_horizon(self) -> None:
        r: Recent[int] = Recent(2)
        r.note(7, 1)
        self.assertEqual(r, {7: 1})
        self.assertIn(7, r)
        back = pickle.loads(pickle.dumps(r))
        self.assertEqual((type(back), back.horizon, dict(back)), (Recent, 2, {7: 1}))
        self.assertTrue(back.recent(7, 2))

    def test_a_memory_of_plain_dicts_fills_the_bot_s_recent_rather_than_replacing_it(self) -> None:
        """A bot restarted on a memory written before Recent: the attribute keeps its kind, takes the contents."""
        from types import SimpleNamespace
        from civ2bot import logs
        from civ2bot.botkit import BotBase, BotTopic, KitTopic, _VERSION_KEY

        class Bot(BotBase[BotTopic]):
            def __init__(self) -> None:
                self.p = SimpleNamespace()
                self.name = "t"
                self.log = logs.Log(logs.Stream.BOT, BotTopic, bot="t")
                self.kit = logs.Log(logs.Stream.BOT, KitTopic, bot="t")
                self.held: Recent[int] = Recent(1)
                self.plain = {"a": 1}
                self.memory = SimpleNamespace(recall=lambda: {_VERSION_KEY: BotBase.MEMORY_VERSION,
                                                              "held": {8: 50}, "plain": {"b": 2}, "fresh": 3})
        bot = Bot()
        bot.recall()
        self.assertEqual((type(bot.held), dict(bot.held), bot.held.horizon), (Recent, {8: 50}, 1))
        self.assertTrue(bot.held.recent(8, 50))
        self.assertEqual((bot.plain, bot.fresh), ({"b": 2}, 3))  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
