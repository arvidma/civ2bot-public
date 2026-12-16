"""The log server and its store: what is taken in from the outboxes, kept and let go, the rules and the evidence."""
from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from enum import Enum
from pathlib import Path
from unittest import mock

from civ2arena import logserver, logstore
from civ2bot import logs
from civ2bot.logs import Level, Record, Stream


class Topic(Enum):
    STRIKE = "strike"
    PLAN = "plan"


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


if __name__ == "__main__":
    unittest.main()
