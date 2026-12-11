"""Unit tests for a match's seat for a person: what the compose file opens for it and what it leaves shut, and the
referee's reckoning of who is awaited and whose move a turn waits on.

    python3 -m unittest discover -s python -t python
"""
from __future__ import annotations

import tempfile
import re
import unittest
from pathlib import Path
from typing import Any

from civ2bot import referee
from civ2bot.dev.arena import (GAME_PORT, Arena, ArenaError, Human, MatchSettings, compose_spec, seats,
                               seats_for_people)

MANIFEST = '[bot]\nname = "{name}"\nversion = "1.0"\nentry = "bot:Bot"\napi = "2"\n'


class HumanSeatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self.bot = self.dir / "alpha"
        self.bot.mkdir()
        (self.bot / "bot.toml").write_text(MANIFEST.format(name="alpha"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def spec(self, bots: int, settings: MatchSettings, arena: Arena | None = None) -> dict[str, Any]:
        return compose_spec(seats([self.bot] * bots, arena), settings, mount_opts=",z")

    def published(self, spec: dict[str, Any]) -> dict[str, list[str]]:
        return {name: s["ports"] for name, s in spec["services"].items() if s.get("ports")}

    def test_a_match_without_a_person_publishes_no_game_port(self) -> None:
        spec = self.spec(2, MatchSettings())
        self.assertFalse(any(str(GAME_PORT) in port for ports in self.published(spec).values() for port in ports))
        self.assertNotIn("--humans", spec["services"]["referee"]["command"])
        self.assertNotIn("human", spec["services"])

    def test_a_native_seat_publishes_the_hosts_game_port_on_localhost_alone(self) -> None:
        spec = self.spec(2, MatchSettings(human=Human.NATIVE))
        ports = self.published(spec)
        self.assertIn(f"127.0.0.1:{GAME_PORT}:{GAME_PORT}", ports["game1"])
        # the host's alone, and nothing of the match is published anywhere but on the machine's localhost
        self.assertEqual([name for name, p in ports.items() if any(str(GAME_PORT) in x for x in p)], ["game1"])
        self.assertTrue(all(port.startswith("127.0.0.1:") for p in ports.values() for port in p))
        self.assertNotIn("human", spec["services"])           # no game instance: the person brings their own
        command = spec["services"]["referee"]["command"]
        self.assertEqual(command[command.index("--humans") + 1], "1")
        self.assertEqual(command[command.index("--human-wait") + 1], "900")

    def test_the_bots_sandbox_is_the_same_with_a_person_in_the_match(self) -> None:
        plain = self.spec(3, MatchSettings())
        for how in Human:
            spec = self.spec(3, MatchSettings(human=how))
            for i in (1, 2, 3):
                self.assertEqual(spec["services"][f"bot{i}"], plain["services"][f"bot{i}"])
                self.assertEqual(spec["services"][f"bot{i}"]["networks"], [f"bot{i}"])
                self.assertEqual(spec["networks"][f"bot{i}"], {"internal": True})
                self.assertEqual(spec["services"][f"game{i}"]["networks"], ["lan", f"bot{i}", "view"])
            self.assertEqual(spec["networks"]["lan"], {"internal": True})
            # the referee reaches the bots' game instances as before, and nothing more
            self.assertEqual(spec["services"]["referee"]["networks"], plain["services"]["referee"]["networks"])
            self.assertEqual(set(spec["networks"]), set(plain["networks"]))

    def test_a_match_says_whether_a_person_plays_in_it(self) -> None:
        # what supervise reads before it would start a match again from a save: never one a person plays in
        self.assertEqual(seats_for_people(self.spec(2, MatchSettings())), 0)
        self.assertEqual(seats_for_people(self.spec(2, MatchSettings(human=Human.NATIVE))), 1)
        self.assertEqual(seats_for_people(self.spec(2, MatchSettings(human=Human.BROWSER))), 1)
        self.assertEqual(seats_for_people({}), 0)
        self.assertEqual(seats_for_people({"services": {"referee": {"command": ["--humans"]}}}), 0)

    def test_a_person_s_seat_is_no_seat_of_the_supervisor_s(self) -> None:
        # supervise's seats are the services game<N> with their bot<N>: the person's game is neither, in either way
        for how in (Human.NATIVE, Human.BROWSER):
            services = self.spec(2, MatchSettings(human=how))["services"]
            self.assertEqual(sorted(s for s in services if re.fullmatch(r"game\d", s)), ["game1", "game2"])
            self.assertEqual(sorted(s for s in services if re.fullmatch(r"bot\d", s)), ["bot1", "bot2"])

    def test_the_game_port_is_on_the_loopback_address_and_nothing_moves_it(self) -> None:
        ports = self.spec(2, MatchSettings(human=Human.NATIVE))["services"]["game1"]["ports"]
        self.assertEqual([p for p in ports if p.endswith(f":{GAME_PORT}")], [f"127.0.0.1:{GAME_PORT}:{GAME_PORT}"])
        self.assertFalse(hasattr(MatchSettings(), "human_bind"))

    def test_one_bot_and_a_person_are_a_network_game(self) -> None:
        native = self.spec(1, MatchSettings(human=Human.NATIVE))
        self.assertNotIn("lan", native["networks"])           # the person's game comes in through the published port
        self.assertEqual(native["services"]["game1"]["networks"], ["bot1", "view"])
        self.assertIn("--humans", native["services"]["referee"]["command"])
        browser = self.spec(1, MatchSettings(human=Human.BROWSER))
        self.assertEqual(browser["services"]["game1"]["networks"], ["lan", "bot1", "view"])

    def test_a_browser_seat_is_a_game_instance_no_bot_and_no_referee_reaches(self) -> None:
        arena = Arena("h", 6300)
        spec = self.spec(2, MatchSettings(human=Human.BROWSER), arena)
        human = spec["services"]["human"]
        self.assertEqual(human["container_name"], "civ2-h-human")
        self.assertEqual(human["networks"], ["lan", "view"])
        self.assertEqual(human["ports"], ["127.0.0.1:6303:6080"])
        self.assertTrue(human["environment"]["CIV2BOT_TOKEN"])     # its bot server is not left open
        self.assertNotIn("CIV2BOT_REFEREE", human["environment"])
        self.assertNotIn("human:4950", " ".join(spec["services"]["referee"]["command"]))
        self.assertFalse(any(str(GAME_PORT) in port for p in self.published(spec).values() for port in p))
        self.assertIn("human=human:5900", spec["services"]["vncgrid"]["command"])
        self.assertIn("human", spec["services"]["vncgrid"]["depends_on"])
        self.assertIn(6303, arena.ports(3))

    def test_the_person_gets_a_civilization_and_one_of_the_seven_seats(self) -> None:
        def competition(bots: int, settings: MatchSettings) -> str | None:
            command = self.spec(bots, settings)["services"]["referee"]["command"]
            return command[command.index("--competition") + 1] if "--competition" in command else None
        self.assertIsNone(competition(2, MatchSettings(human=Human.NATIVE)))        # three: the game's fewest
        self.assertEqual(competition(3, MatchSettings(human=Human.NATIVE)), "4")
        self.assertEqual(competition(6, MatchSettings(human=Human.BROWSER)), "7")
        with self.assertRaisesRegex(ArenaError, "8 seats"):
            self.spec(7, MatchSettings(human=Human.NATIVE))
        with self.assertRaisesRegex(ArenaError, "--civs must be 4-7"):
            self.spec(3, MatchSettings(human=Human.NATIVE, civs=3))
        with self.assertRaisesRegex(ArenaError, "--judged"):
            self.spec(1, MatchSettings(human=Human.NATIVE, judged=True))


class RefereeHumansTest(unittest.TestCase):
    def test_the_lobby_lacks_the_people_not_listed_beside_the_bots(self) -> None:
        self.assertEqual(referee.people_awaited(in_room=2, guests=2, humans=1), 1)
        self.assertEqual(referee.people_awaited(in_room=3, guests=2, humans=1), 0)
        self.assertEqual(referee.people_awaited(in_room=0, guests=0, humans=1), 1)     # one bot, the host, and a person
        self.assertEqual(referee.people_awaited(in_room=1, guests=0, humans=1), 0)
        self.assertEqual(referee.people_awaited(in_room=1, guests=2, humans=1), 1)     # a bot's seat gone from the room
        self.assertEqual(referee.people_awaited(in_room=4, guests=2, humans=1), 0)

    def test_the_civilizations_people_hold_are_the_humans_no_seat_plays(self) -> None:
        humans = 0b0001110                                    # civilizations 1, 2 and 3 are players'
        self.assertEqual(referee.humans_holding(humans, {1, 2}), (3,))
        self.assertEqual(referee.humans_holding(0b0000110, {1, 2}), ())            # the person gone: under the AI
        self.assertEqual(referee.humans_holding(humans, set()), (1, 2, 3))

    def test_a_turn_waits_on_a_human_only_in_that_humans_move(self) -> None:
        humans, bots = 0b0001110, {1, 2}
        self.assertTrue(referee.waits_on_a_human(3, humans, bots))
        self.assertFalse(referee.waits_on_a_human(1, humans, bots))               # a bot's move: its stall is a stall
        self.assertFalse(referee.waits_on_a_human(4, humans, bots))               # the AI's
        self.assertFalse(referee.waits_on_a_human(3, 0b0000110, bots))            # the person left: the AI moves it


if __name__ == "__main__":
    unittest.main()
