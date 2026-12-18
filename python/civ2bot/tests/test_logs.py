"""The log: records, the library's own (commands, actions, a turn's summary), the outbox, the rules and the server."""
from __future__ import annotations

import re
import tempfile
import unittest
from enum import Enum
from pathlib import Path
from unittest import mock

from civ2bot import logs
from civ2bot.logs import ActionKind, ApiTopic, Ending, Level, Record, Stream
from civ2bot.plans import PlanRejected
from civ2bot.world import Position

ROOT = Path(__file__).resolve().parents[3]


class Topic(Enum):
    STRIKE = "strike"
    PLAN = "plan"


class Other(Enum):
    ELSEWHERE = "elsewhere"


class RecordTest(unittest.TestCase):
    def test_a_record_reads_back_as_it_was_written(self) -> None:
        with logs.captured() as got:
            log = logs.Log(Stream.BOT, Topic, bot="tester")
            log.important(Topic.STRIKE, "the city falls", at=Position(3, 4), odds=0.62, kinds=[Topic.PLAN])
        r = got.records[-1]
        again = Record.from_json(r.to_json())
        self.assertEqual(again, Record.from_json(again.to_json()))
        self.assertEqual((again.text, again.data, again.turn), (r.text, r.data, r.turn))
        self.assertEqual((r.level, r.stream, r.topic, r.bot), (Level.IMPORTANT, Stream.BOT, "STRIKE", "tester"))
        self.assertEqual(r.data, {"at": "(3,4)", "odds": 0.62, "kinds": ["PLAN"]})
        self.assertTrue(r.about(Topic.STRIKE))

    def test_a_topic_of_another_enum_is_refused(self) -> None:
        log = logs.Log(Stream.BOT, Topic)
        with logs.captured(), self.assertRaises(TypeError):
            log.info(Other.ELSEWHERE, "no")     # type: ignore[arg-type]

    def test_a_line_from_a_bots_outbox_is_checked_and_cannot_drive_the_terminal(self) -> None:
        """The outbox is written in the bot's sandbox: what is not a record is refused, and what is shown is inert."""
        good = Record(1.0, Level.INFO, Stream.BOT, "PLAN", "\x1b]0;owned\x07red").to_json()
        self.assertNotIn("\x1b", Record.from_json(good).as_text())
        for bad in ('[1]', '{"time": 1, "level": "LOUD", "stream": "BOT", "topic": "PLAN"}',
                    '{"time": 1, "level": "INFO", "stream": "BOT", "topic": "../x"}',
                    '{"time": 1, "level": "INFO", "stream": "BOT", "topic": "PLAN", "turn": -3}',
                    '{"time": 1, "level": "INFO", "stream": "BOT", "topic": "PLAN", "data": [1]}'):
            with self.assertRaises(ValueError):
                Record.from_json(bad)

    def test_values_are_cut_at_the_limits(self) -> None:
        long = logs.value(list(range(100)))
        assert isinstance(long, list)
        self.assertEqual(len(long), logs.ITEMS_LIMIT + 1)
        self.assertEqual(logs.value({Topic.PLAN: Position(1, 2)}), {"PLAN": "(1,2)"})


class ActionTest(unittest.TestCase):
    def test_actions_are_written_and_summed_up_for_the_turn(self) -> None:
        @logs.action(ActionKind.CLICK_TILE)
        def click(x: int) -> None:
            logs.command("CLICK 1 2", 0.01, 2)

        @logs.action(ActionKind.UNIT_ORDERS)
        def orders(n: int) -> None:
            click(n)
            if n < 0:
                raise PlanRejected("no")

        with logs.captured() as got:
            logs.set_turn(7)
            orders(1)
            with self.assertRaises(PlanRejected):
                orders(-1)
            logs.set_turn(8)
        acts = [r for r in got.records if r.data.get("action")]
        self.assertEqual([(r.data["action"], r.data["ending"], r.data.get("within")) for r in acts],
                         [("CLICK_TILE", "DONE", "UNIT_ORDERS"), ("UNIT_ORDERS", "DONE", None),
                          ("CLICK_TILE", "DONE", "UNIT_ORDERS"), ("UNIT_ORDERS", "REFUSED", None)])
        summary = next(r for r in got.records if r.about(ApiTopic.SUMMARY))
        self.assertEqual(summary.turn, 7)
        actions = summary.data["actions"]
        assert isinstance(actions, dict)
        self.assertEqual(set(actions), {"UNIT_ORDERS"})     # the clicks are the orders'
        self.assertEqual(actions["UNIT_ORDERS"]["endings"], {Ending.DONE.name: 1, Ending.REFUSED.name: 1})
        self.assertEqual(summary.data["commands"], {"CLICK": {"count": 2, "seconds": 0.02}})

    def test_the_token_is_never_written(self) -> None:
        with logs.captured() as got:
            logs.command("AUTH secret", 0.01, 2)
        self.assertEqual(got.records[-1].text, "AUTH")


class OneWayTest(unittest.TestCase):
    def test_the_library_and_the_bots_write_only_through_civ2bot_logs(self) -> None:
        """No print, no stdlib logging, no file of their own: the CLI (__main__) and the host's tools (dev/) talk to
        the developer's terminal, which is not the log."""
        found = []
        for path in [*(ROOT / "python/civ2bot/civ2bot").rglob("*.py"), *(ROOT / "python/strategist").rglob("*.py"),
                     *(ROOT / "bots").rglob("*.py")]:
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(("python/civ2bot/civ2bot/dev/", "python/strategist/tests/")) or rel.endswith("/__main__.py"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.search(r"(?<![\w.])print\(|import logging|getLogger\(|\bbot\.log\b", code):
                    found.append(f"{rel}:{n}: {line.strip()}")
        self.assertEqual(found, [])


class OutboxTest(unittest.TestCase):
    def test_an_outbox_nobody_takes_in_keeps_only_info_and_up(self) -> None:
        box = logs.Outbox(Path(tempfile.mkdtemp()))
        with mock.patch.object(logs, "OUTBOX_CAP", 2000), mock.patch.object(logs, "OUTBOX_ROLL", 500), \
                logs.captured():
            logs.configure(box)
            log = logs.Log(Stream.BOT, Topic)
            for i in range(200):
                log.debug(Topic.STRIKE, f"weighed {i}")
            log.info(Topic.PLAN, "still said")
        box.close()
        lines = [Record.from_json(x) for p in sorted(box.folder.glob("*.jsonl")) for x in p.read_text().splitlines()
                 if '"declare"' not in x]
        self.assertLess(sum(len(x.to_json()) for x in lines), 4000)
        self.assertEqual(lines[-1].text, "still said")
        self.assertTrue(any("outbox is full" in r.text for r in lines))


if __name__ == "__main__":
    unittest.main()
