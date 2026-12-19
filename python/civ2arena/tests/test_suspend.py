"""A match suspended and resumed (tools/arena.py suspend, resume): the save it goes on from, the record that it is
suspended, and what the person in it is told again.

    tools/unit.py
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from civ2arena.arena import (HUMAN_WAIT, Arena, Human, MatchSettings, Suspension, compose_spec, human_seat, joining,
                               newest_save, save_turn, seats)

MANIFEST = '[bot]\nname = "{name}"\nversion = "1.0"\nentry = "bot:Bot"\napi = "2"\n'


class NewestSaveTest(unittest.TestCase):
    def test_the_latest_turn_is_taken(self) -> None:
        self.assertEqual(newest_save([("m-auto-t010.net", 5.0), ("m-auto-t020.net", 1.0), ("m-auto-t015.net", 9.0)]),
                         "m-auto-t020.net")

    def test_of_one_turn_the_file_kept_last(self) -> None:
        # a save asked for at once in a turn already saved is kept under the next free name, later
        self.assertEqual(newest_save([("m-auto-t020.net", 1.0), ("m-auto-t020-2.net", 2.0)]), "m-auto-t020-2.net")
        self.assertEqual(newest_save([("m-auto-t020-2.net", 1.0), ("m-auto-t020.net", 2.0)]), "m-auto-t020.net")

    def test_other_files_and_none(self) -> None:
        self.assertIsNone(newest_save([("notes.txt", 1.0)]))
        self.assertIsNone(newest_save([]))
        self.assertEqual((save_turn("b1-auto-t007-3.net"), save_turn("x.net")), (7, None))


class SuspensionTest(unittest.TestCase):
    def test_kept_and_read_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m-suspended.json"
            self.assertIsNone(Suspension.read(path))
            path.write_text(Suspension("m-auto-t023.net", 23, 1.5).to_json())
            self.assertEqual(Suspension.read(path), Suspension("m-auto-t023.net", 23, 1.5))
            path.write_text("{")
            self.assertIsNone(Suspension.read(path))

    def test_each_match_has_its_own(self) -> None:
        self.assertNotEqual(Arena("a").suspended_file, Arena("b").suspended_file)
        self.assertNotEqual(Arena().suspended_file, Arena("a").suspended_file)
        self.assertEqual(Arena("a").suspended_file.name, "a-suspended.json")


class HumanSeatOnResumeTest(unittest.TestCase):
    """What the person is told when a suspended match is resumed is read from its compose file."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.bot = Path(self.tmp.name).resolve() / "alpha"
        self.bot.mkdir()
        (self.bot / "bot.toml").write_text(MANIFEST.format(name="alpha"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def spec(self, bots: int, settings: MatchSettings, arena: Arena | None = None) -> dict[str, Any]:
        return compose_spec(seats([self.bot] * bots, arena), settings)

    def test_no_person_no_seat(self) -> None:
        self.assertIsNone(human_seat(self.spec(2, MatchSettings())))

    def test_a_native_seat_and_its_wait(self) -> None:
        self.assertEqual(human_seat(self.spec(2, MatchSettings(human=Human.NATIVE, human_wait=300))),
                         (Human.NATIVE, 300.0, None))

    def test_a_browser_seat_and_its_port(self) -> None:
        arena = Arena("hb", 9200)
        got = human_seat(self.spec(2, MatchSettings(human=Human.BROWSER), arena))
        self.assertEqual(got, (Human.BROWSER, HUMAN_WAIT, arena.novnc_port(3)))
        assert got is not None
        self.assertIn(f"http://localhost:{arena.novnc_port(3)}/vnc.html", joining(*got))

    def test_the_native_instructions_name_the_address(self) -> None:
        self.assertIn("127.0.0.1", joining(Human.NATIVE, 900, None))


if __name__ == "__main__":
    unittest.main()
