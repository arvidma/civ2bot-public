"""A seat's memory kept by the Strategist before its package left the library (civ2bot.bots.strategist) is recalled
under the package's name now (`StrategistBot.MEMORY_MOVED`); a class of its own package gone since is forgotten, not
the whole memory."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from civ2bot.botkit import BotMemory, Forgotten
from strategist import topics
from strategist.bot import StrategistBot
from strategist.topics import Topic

OLD = "civ2bot.bots.strategist.topics"


class MemoryMovedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "memory.pickle"

    def remember_as(self, module: str, cls: type, state: object) -> None:
        """`state` pickled with `cls` named under `module`, as a seat on the code of that time kept it."""
        was = cls.__module__
        cls.__module__ = module
        sys.modules[module] = topics
        try:
            BotMemory(self.path).remember(state)
        finally:
            cls.__module__ = was
            del sys.modules[module]

    def test_a_memory_kept_under_the_old_package_is_recalled_under_the_new(self) -> None:
        self.remember_as(OLD, Topic, {"last": Topic.METRICS, "turns": 3})
        self.assertNotIn(OLD, sys.modules)
        memory = BotMemory(self.path, StrategistBot.MEMORY_MOVED, StrategistBot.__module__.split(".")[0])
        self.assertEqual(memory.recall(), {"last": Topic.METRICS, "turns": 3})
        self.assertEqual((memory.failure, memory.forgotten), (None, ()))

    def test_without_the_map_every_class_of_the_old_package_is_forgotten(self) -> None:
        self.remember_as(OLD, Topic, {"last": Topic.METRICS})
        memory = BotMemory(self.path)
        state = memory.recall()
        assert isinstance(state, dict)
        self.assertIsInstance(state["last"], Forgotten)
        self.assertEqual(memory.forgotten, (f"{OLD}.Topic",))

    def test_a_class_of_the_bots_own_package_gone_since_is_forgotten_and_the_rest_kept(self) -> None:
        class Gone:
            pass
        Gone.__qualname__ = "Gone"
        setattr(topics, "Gone", Gone)
        try:
            self.remember_as(OLD, Gone, {"drawn": (Gone(),), "turns": 3})
        finally:
            delattr(topics, "Gone")
        memory = BotMemory(self.path, StrategistBot.MEMORY_MOVED, "strategist")
        state = memory.recall()
        assert isinstance(state, dict)
        self.assertIsInstance(state["drawn"][0], Forgotten)
        self.assertEqual((state["turns"], memory.forgotten), (3, ("strategist.topics.Gone",)))


if __name__ == "__main__":
    unittest.main()
