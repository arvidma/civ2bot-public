"""The log: records, the library's own (commands, actions, a turn's summary), the outbox, the rules and the server."""
from __future__ import annotations

import gzip
import json
import re
import tempfile
import unittest
from enum import Enum
from pathlib import Path
from unittest import mock

from civ2bot import logs
from civ2bot.dev import logserver, logstore
from civ2bot.logs import ActionKind, ApiTopic, Ending, Level, Record, Stream
from civ2bot.plans import PlanRejected
from civ2bot.world import Position

ROOT = Path(__file__).resolve().parents[2]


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
        for path in [*(ROOT / "python/civ2bot").rglob("*.py"), *(ROOT / "bots").rglob("*.py")]:
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith("python/civ2bot/dev/") or rel.endswith("/__main__.py"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if re.search(r"(?<![\w.])print\(|import logging|getLogger\(|\bbot\.log\b", code):
                    found.append(f"{rel}:{n}: {line.strip()}")
        self.assertEqual(found, [])


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.arena, self.store = tmp / "arena", tmp / "arena" / "logs"
        self.arena.mkdir()
        patches = [mock.patch.object(logserver, "ARENA_DIR", self.arena)]
        for module in (logstore, logserver):
            for name, value in (("LOGS_DIR", self.store), ("RULES_FILE", self.store / "rules.toml"),
                                ("ARENA_DIR", self.arena), ("SAVES_DIR", self.arena.parent / "saves"),
                                ("COVERAGE_DIR", self.arena / "coverage"),
                                ("TOPICS_FILE", self.store / "topics.json"), ("STATE_FILE", self.store / "state.json")):
                if hasattr(module, name):
                    patches.append(mock.patch.object(module, name, value))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_turns(self, turns: range) -> None:
        box = logs.Outbox(self.arena / "m1-seat2" / logs.OUTBOX_DIR)
        with logs.captured():
            logs.configure(box)
            log = logs.Log(Stream.BOT, Topic, bot="tester")
            for t in turns:
                logs.set_turn(t)
                logs.command("READ 0 4", 0.001, 8)
                log.debug(Topic.STRIKE, f"weighed {t}")
                log.info(Topic.PLAN, f"plan {t}")
            logs.set_turn(turns.stop)
        box.close()

    def serve_once(self) -> logserver.LogServer:
        s = logserver.LogServer()
        s.load_rules()
        s.scan()
        s.take_in()
        s.write_state(force=True)
        self.addCleanup(s.close)
        return s

    def test_the_recorder_holds_the_last_turns_in_full_and_the_rules_keep_the_rest(self) -> None:
        self.write_turns(range(1, 10))
        self.serve_once()
        self.assertEqual(logstore.recent_turns("m1", "seat2"), list(range(10 - logstore.RECORDER_TURNS, 10)))
        old = logstore.read(logstore.Query("m1", "seat2", turns=(2, 2)))
        self.assertEqual({e.record.level for e in old}, {Level.INFO})            # the debug and the commands gone
        recent = logstore.read(logstore.Query("m1", "seat2", turns=(8, 8)))
        self.assertEqual({e.record.stream for e in recent}, {Stream.WIRE, Stream.BOT, Stream.API})
        self.assertIn("STRIKE", logstore.declared_topics()[Stream.BOT])

    def test_a_rule_keeps_more_and_the_most_specific_wins(self) -> None:
        self.write_turns(range(1, 2))      # the topics declared
        self.serve_once()
        logstore.write_rules([logstore.Rule(Level.DEBUG, stream=Stream.BOT),
                              logstore.Rule(Level.WARNING, stream=Stream.BOT, topic="STRIKE")])
        rules = logstore.read_rules()
        r = Record(0.0, Level.DEBUG, Stream.BOT, "PLAN", "x")
        self.assertEqual(logstore.level_for(rules, "m1", "seat2", r), Level.DEBUG)
        self.assertEqual(logstore.level_for(rules, "m1", "seat2", Record(0.0, Level.INFO, Stream.BOT, "STRIKE", "x")),
                         Level.WARNING)

    def test_a_name_that_is_not_known_is_refused_with_the_names_that_are(self) -> None:
        with self.assertRaises(logstore.RulesError) as e:
            logstore.parse_rules('[[rule]]\nstream = "BOT"\ntopic = "NOPE"\nlevel = "INFO"\n', {s: set() for s in Stream})
        self.assertIn("not declared", str(e.exception))
        with self.assertRaises(logstore.RulesError) as e:
            logstore.parse_rules('[[rule]]\nlevel = "LOUD"\n')
        self.assertIn("IMPORTANT", str(e.exception))

    def test_an_outbox_file_read_to_its_end_and_followed_by_another_is_removed(self) -> None:
        with mock.patch.object(logs, "OUTBOX_ROLL", 200):
            self.write_turns(range(1, 4))
        box = self.arena / "m1-seat2" / logs.OUTBOX_DIR
        self.assertGreater(len(list(box.glob("*.jsonl"))), 2)
        self.serve_once()
        self.assertEqual(len(list(box.glob("*.jsonl"))), 1)


    def test_turns_left_behind_are_compressed_and_still_read(self) -> None:
        self.write_turns(range(1, 6))
        self.serve_once()
        folder = self.store / "m1" / logstore.RECENT_DIR / "seat2"
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["1.jsonl.gz", "2.jsonl.gz", "3.jsonl.gz", "4.jsonl", "5.jsonl"])
        old = logstore.read(logstore.Query("m1", "seat2", turns=(2, 2)))
        self.assertIn(Stream.WIRE, {e.record.stream for e in old})          # the recorder's, in full

    def test_the_recorder_holds_no_more_than_its_bytes(self) -> None:
        with mock.patch.object(logserver, "RECORDER_BYTES", 1):
            self.write_turns(range(1, 6))
            self.serve_once()
        self.assertEqual(logstore.recent_turns("m1", "seat2"), [5])          # the newest is never let go

    def test_a_resumed_match_turning_back_keeps_the_turn_it_writes(self) -> None:
        with mock.patch.object(logserver, "RECORDER_BYTES", 1):
            self.write_turns(range(1, 8))
            self.serve_once()
            self.write_turns(range(3, 5))       # resumed from a save of turn 3: the recorder held 7 at its limit
            self.serve_once()
        self.assertIn(4, logstore.recent_turns("m1", "seat2"))

    def test_a_finished_match_leaves_its_compressed_log_and_some_saves(self) -> None:
        self.write_turns(range(1, 4))
        self.serve_once()
        saves = self.arena.parent / "saves"
        saves.mkdir()
        for t in range(5, 205, 5):
            (saves / f"m1-auto-t{t:03d}.net").write_bytes(b"x" * 100)
        for seat, fn in (("seat1", "a"), ("referee", "b")):
            (self.arena / "coverage" / f"m1-{seat}").mkdir(parents=True)
            (self.arena / "coverage" / f"m1-{seat}" / "1-1.json").write_text(json.dumps({"functions": [fn]}))
        (self.arena / "m1-seat2" / "bot.log").write_text("[strategist-1001 t5] plan: 2 cities\n")   # an old runner's
        left = logstore.finish("m1")
        self.assertFalse((self.arena / "m1-seat2").exists())
        self.assertEqual(sorted(p.name for p in (self.store / "m1").iterdir()), ["evidence", "seat2.jsonl.gz"])
        with gzip.open(self.store / "m1" / "evidence" / "m1-seat2" / "bot.log.gz", "rt") as f:
            self.assertIn("plan: 2 cities", f.read())
        kept = sorted(int(p.name[9:12]) for p in saves.iterdir())
        self.assertEqual(kept, [25, 50, 75, 100, 125, 150, 175, 190, 195, 200])
        self.assertEqual(left.saves, 1000)
        merged = json.loads((self.arena / "coverage" / "m1.json").read_text())
        self.assertEqual((merged["functions"], sorted(p.name for p in (self.arena / "coverage").iterdir())),
                         (["a", "b"], ["m1.json"]))
        self.assertTrue(logstore.read(logstore.Query("m1", "seat2", turns=(1, 1))))


    def test_two_finishes_at_once_leave_a_readable_log(self) -> None:
        """b549: the bulk service and a hand took the match down together, and seat1's log was unreadable."""
        import gzip
        import threading
        self.write_turns(range(1, 4))
        self.serve_once()
        (self.store / "m1" / "seat2.jsonl").write_text("".join(f'{{"n": {i}}}\n' for i in range(200000)))
        runs = [threading.Thread(target=logstore.finish, args=("m1",)) for _ in range(2)]
        for t in runs:
            t.start()
        for t in runs:
            t.join()
        with gzip.open(self.store / "m1" / "seat2.jsonl.gz", "rt") as f:
            self.assertEqual(sum(1 for _ in f), 200000)
        self.assertEqual(sorted(p.name for p in (self.store / "m1").iterdir()), ["seat2.jsonl.gz"])

    def test_a_corrupt_kept_log_gives_what_came_before_the_fault(self) -> None:
        """b549 seat1's interleaved blocks raised zlib.error through `bulk.py report` for every match."""
        import gzip
        (self.store / "m1").mkdir(parents=True)
        good = "".join(Record(float(i), Level.INFO, Stream.BOT, "METRICS", f"m {i}").to_json() + "\n"
                       for i in range(3000))
        whole = gzip.compress(good.encode(), compresslevel=0)
        (self.store / "m1" / "seat2.jsonl.gz").write_bytes(whole[:len(whole) // 2] + b"\x01" * 64 + whole[len(whole) // 2:])
        got = list(logstore.scan("m1", "seat2", ["METRICS"]))
        self.assertTrue(0 < len(got) < 3000)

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
