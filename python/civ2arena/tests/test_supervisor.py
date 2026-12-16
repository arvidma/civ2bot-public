"""The supervisor (tools/arena.py supervise) reads the referee's records from the log store."""
from __future__ import annotations

import unittest


class SupervisorTest(unittest.TestCase):
    def test_the_supervisor_reads_saves_stalls_and_rejoins_from_the_store(self) -> None:
        import importlib.util
        import tempfile
        import time
        from pathlib import Path
        from unittest import mock
        from civ2bot import logs
        from civ2arena import logstore
        spec = importlib.util.spec_from_file_location("arena_tool", Path(__file__).parents[3] / "tools" / "arena.py")
        assert spec is not None and spec.loader is not None
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(logstore, "LOGS_DIR", Path(tmp)):
            log = tool.RefereeLog("m1")
            now = time.time() + 1
            folder = Path(tmp) / "m1"
            folder.mkdir()
            records = [
                logs.Record(now, logs.Level.INFO, logs.Stream.REFEREE, "SAVE", "saved auto-t010.net", 10, None,
                            {"filename": "auto-t010.net", "turn": 10}),
                logs.Record(now + 1, logs.Level.WARNING, logs.Stream.REFEREE, "STALL", "the turn has stood", 11, None,
                            {"turn": 11, "seconds": 90, "seats": []}),
                logs.Record(now + 2, logs.Level.WARNING, logs.Stream.REFEREE, "REJOIN", "seat 3 has no bot", 11, None,
                            {"seat": 3, "why": "NO_BOT"}),
                logs.Record(now + 3, logs.Level.WARNING, logs.Stream.REFEREE, "REJOIN", "seat 2 joining again", 11, None,
                            {"seat": 2, "why": "LOST"}),
            ]
            (folder / "referee.jsonl").write_text("".join(r.to_json() + "\n" for r in records))
            log.read(host_turn=11)
            self.assertEqual((log.saved, log.stall and log.stall[0], log.rejoin), (1, 11, {3: "no bot"}))
            log.read(host_turn=12)                 # nothing new: the save is not counted twice; the turn moved on
            self.assertEqual((log.saved, log.stall), (1, None))


if __name__ == "__main__":
    unittest.main()
