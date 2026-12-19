"""Unit tests for the arena's host side (seats, the generated compose file) and a bot's memory across restarts.

    tools/unit.py
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from civ2bot import run
from civ2bot.botkit import DATA_ENV, BotMemory, Forgotten
from civ2bot.bots.simple import SimpleBot
from civ2arena import arena
from civ2arena.arena import ArenaError, MatchSettings, civilizations, compose_spec, seats
from civ2bot.world import Position

MANIFEST = '[bot]\nname = "{name}"\nversion = "1.0"\nentry = "bot:Bot"\napi = "2"\n'


class ArenaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # resolved, because the spec resolves its paths and macOS hands out /var/... for /private/var/...
        self.dir = Path(self.tmp.name).resolve()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def package(self, name: str) -> Path:
        path = self.dir / name
        path.mkdir()
        (path / "bot.toml").write_text(MANIFEST.format(name=name))
        return path

    def test_the_same_package_twice_takes_two_seats(self) -> None:
        a, b = self.package("alpha"), self.package("beta")
        match = seats([a, b, a])
        self.assertEqual([(s.index, s.manifest.name) for s in match], [(1, "alpha"), (2, "beta"), (3, "alpha")])
        self.assertEqual(match[0].bot, match[2].bot)
        self.assertNotEqual(match[0].data, match[2].data)

    def test_the_count_and_the_paths_are_checked(self) -> None:
        a = self.package("alpha")
        with self.assertRaisesRegex(ArenaError, "1-7"):
            seats([])
        with self.assertRaisesRegex(ArenaError, "1-7"):
            seats([a] * 8)
        with self.assertRaisesRegex(ArenaError, "seat 2: .* is not a directory"):
            seats([a, self.dir / "missing"])
        (self.dir / "empty").mkdir()
        with self.assertRaisesRegex(ArenaError, "seat 1: .*bot.toml is missing"):
            seats([self.dir / "empty"])

    def test_every_seat_gets_a_civilization(self) -> None:
        self.assertIsNone(civilizations(2, None))                  # the game's own choice suffices
        self.assertEqual(civilizations(5, None), 5)
        self.assertEqual(civilizations(2, 7), 7)
        for count, civs in ((5, 4), (1, 2), (2, 8)):
            with self.assertRaises(ArenaError):
                civilizations(count, civs)

    def test_each_bot_reaches_only_its_own_instance(self) -> None:
        a = self.package("alpha")
        match = seats([a, a, a])
        spec = compose_spec(match, MatchSettings(turns=40, civs=5, save_every=10), mount_opts=",z")
        services = spec["services"]
        self.assertEqual(sorted(services), ["bot1", "bot2", "bot3", "game1", "game2", "game3", "referee", "scoreboard",
                                            "vncgrid"])
        for i in (1, 2, 3):
            bot, game = services[f"bot{i}"], services[f"game{i}"]
            self.assertEqual(bot["networks"], [f"bot{i}"])
            self.assertIn(f"bot{i}", game["networks"])
            self.assertEqual(spec["networks"][f"bot{i}"], {"internal": True})
            self.assertEqual(bot["environment"]["CIV2BOT_TOKEN"], game["environment"]["CIV2BOT_TOKEN"])
            self.assertIn(f"CIV2_TOKEN_{i}", bot["environment"]["CIV2BOT_TOKEN"])
            self.assertIn(f"{a}:/bot:ro,z", bot["volumes"])
            self.assertIn(f"{match[i - 1].data}:/data:rw,z", bot["volumes"])
            self.assertTrue(bot["read_only"])
            self.assertEqual(bot["cap_drop"], ["ALL"])
            self.assertEqual(game["ports"], [f"127.0.0.1:{6100 + i}:6080"])
        # The starter's own CIV2BOT_* settings reach the bots (a trial's switch, a match's salt), never its tokens
        with mock.patch.dict(os.environ, {"CIV2BOT_AB_SALT": "7", "CIV2BOT_TOKEN": "mine", "CIV2BOT_LIBRARY": "/x"}):
            trial = compose_spec(match, MatchSettings(turns=40, civs=5, save_every=10), mount_opts=",z")["services"]
        for i in (1, 2, 3):
            self.assertEqual(trial[f"bot{i}"]["environment"]["CIV2BOT_AB_SALT"], "7")
            self.assertNotEqual(trial[f"bot{i}"]["environment"]["CIV2BOT_TOKEN"], "mine")
            self.assertNotIn("CIV2BOT_LIBRARY", trial[f"bot{i}"]["environment"])
            self.assertNotIn("CIV2BOT_AB_SALT", trial[f"game{i}"]["environment"])
        # A setting for one seat alone (a bulk match's persona) reaches that seat's bot and no other's
        with mock.patch.dict(os.environ, {"CIV2BOT_SEAT2_PERSONA": "peace=2", "CIV2BOT_SEAT3_TOKEN": "mine"}):
            alone = compose_spec(match, MatchSettings(turns=40, civs=5, save_every=10), mount_opts=",z")["services"]
        self.assertEqual(alone["bot2"]["environment"]["CIV2BOT_PERSONA"], "peace=2")
        for i in (1, 3):
            self.assertNotIn("CIV2BOT_PERSONA", alone[f"bot{i}"]["environment"])
        for i in (1, 2, 3):
            self.assertFalse(any(k.startswith("CIV2BOT_SEAT") for k in alone[f"bot{i}"]["environment"]))
        self.assertNotEqual(alone["bot3"]["environment"]["CIV2BOT_TOKEN"], "mine")   # never a token or a path
        referee = services["referee"]
        # The referee's own token reaches the games and the referee, and no bot: saving and loading are its business
        umpire = referee["environment"]["CIV2BOT_REFEREE"]
        self.assertIn("CIV2_REFEREE", umpire)
        for i in (1, 2, 3):
            self.assertEqual(services[f"game{i}"]["environment"]["CIV2BOT_REFEREE"], umpire)
            self.assertNotIn("CIV2BOT_REFEREE", services[f"bot{i}"]["environment"])
        self.assertEqual(referee["networks"], ["bot1", "bot2", "bot3", "status"])
        # The seats' state is published for the supervisor on the host's localhost, behind a token no bot has: a bot
        # shares a network with the referee, and must not learn from it what the others are doing
        self.assertEqual(referee["ports"], ["127.0.0.1:6150:8080"])
        self.assertIn("CIV2_STATUS", referee["environment"]["CIV2BOT_STATUS_TOKEN"])
        for name, service in services.items():
            if name != "referee":
                self.assertNotIn("status", service.get("networks", []))
                self.assertFalse(any("CIV2_STATUS" in str(v) for v in service.get("environment", {}).values()))
        self.assertEqual(referee["command"][:6], ["--game", "game1:4950", "--game", "game2:4950", "--game", "game3:4950"])
        self.assertIn("--watch", referee["command"])
        self.assertEqual(referee["command"][referee["command"].index("--competition") + 1], "5")
        self.assertEqual(referee["command"][referee["command"].index("--save-every") + 1], "10")
        self.assertEqual(services["vncgrid"]["command"].count("--source"), 4)       # three seats and the scoreboard
        self.assertEqual(spec["networks"]["lan"], {"internal": True})

    def test_the_scoreboard_reads_the_log_and_reaches_only_the_grid(self) -> None:
        """The scoreboard is the grid's last tile. It shares an internal network with vncgrid alone, so it reaches no
        game, bot or referee and has no way out; it reads the match's log folder read-only and holds no token."""
        a = self.package("alpha")
        named = arena.Arena("sb", 6300)
        spec = compose_spec(seats([a] * 5, named), MatchSettings(), mount_opts=",z")
        services = spec["services"]
        board, grid = services["scoreboard"], services["vncgrid"]
        self.assertEqual(spec["networks"]["scoreboard"], {"internal": True})
        self.assertEqual([n for n, s in services.items() if "scoreboard" in s.get("networks", [])],
                         ["scoreboard", "vncgrid"])
        self.assertEqual(board["networks"], ["scoreboard"])
        self.assertNotIn("ports", board)
        self.assertEqual(board["volumes"], [f"{named.log_dir}:/logs:ro,z"])
        self.assertEqual(named.log_dir, arena.LOGS_DIR / "sb")
        self.assertEqual(arena.Arena().log_dir, arena.LOGS_DIR / arena.DEFAULT_MATCH)
        self.assertFalse(any("TOKEN" in k or "CIV2_" in str(v) for k, v in board["environment"].items()))
        self.assertTrue(board["read_only"])
        self.assertEqual((board["cap_drop"], board["user"]), (["ALL"], "65534:65534"))
        self.assertEqual(board["command"], ["--match", "sb", "--seats", "5"])
        self.assertEqual(grid["command"][-2:], ["--source", "scoreboard=scoreboard:5900,fit"])    # the sixth tile: 3x2
        self.assertIn("scoreboard", grid["depends_on"])
        bare = compose_spec(seats([a] * 5, named), MatchSettings(), scoreboard=False)
        self.assertNotIn("scoreboard", bare["services"])
        self.assertNotIn("scoreboard", bare["networks"])
        self.assertEqual(bare["services"]["vncgrid"]["networks"], ["view"])
        self.assertEqual(bare["services"]["vncgrid"]["command"].count("--source"), 5)

    def test_a_seat_can_run_a_library_of_its_own(self) -> None:
        old, new = self.package("old"), self.package("new")
        (old / "bot.toml").write_text(MANIFEST.format(name="old").replace('api = "2"', 'api = "1"'))
        copy = self.dir / "copy" / "civ2bot"
        copy.mkdir(parents=True)
        (copy / "__init__.py").write_text("")
        (copy / "botkit.py").write_text('API_VERSION = "1"\n')
        with self.assertRaisesRegex(ArenaError, "seat 1: .*bot API '1'"):
            seats([old, new])                                  # the match's library has another API
        with self.assertRaisesRegex(ArenaError, "seat 2: .*bot API '2'"):
            seats([old, new], libraries={1: copy, 2: copy})
        with self.assertRaisesRegex(ArenaError, "not a copy of civ2bot"):
            seats([old, new], libraries={1: self.dir})
        match = seats([old, new], libraries={1: copy})
        spec = compose_spec(match, MatchSettings(), mount_opts=",z")
        library = f"{copy}:{arena.LIBRARY_IN_IMAGE}:ro,z"
        self.assertIn(library, spec["services"]["bot1"]["volumes"])
        for other in ("bot2", "referee"):
            self.assertNotIn(library, spec["services"][other]["volumes"])
            self.assertTrue(any(v.endswith(f":{arena.LIBRARY_IN_IMAGE}:ro,z") for v in spec["services"][other]["volumes"]))

    def test_a_match_can_start_from_a_save(self) -> None:
        alpha = self.package("alpha")
        spec = compose_spec(seats([alpha] * 2), MatchSettings(save="auto-t171.net"))
        command = spec["services"]["referee"]["command"]
        self.assertEqual(command[command.index("--save") + 1], "auto-t171.net")
        self.assertNotIn("--save", compose_spec(seats([alpha]), MatchSettings())["services"]["referee"]["command"])
        self.assertEqual(spec["services"]["vncgrid"]["ports"][1], "127.0.0.1:5909:5900")   # 5910+ are tools/match.py's

    def test_a_match_screen_reaches_every_game_and_only_them(self) -> None:
        alpha = self.package("alpha")
        default = compose_spec(seats([alpha] * 3), MatchSettings())
        self.assertFalse(any("SCREEN_GEOMETRY" in s.get("environment", {}) for s in default["services"].values()))
        # the image's own size asked for: the compose file is the default's, byte for byte
        self.assertEqual(json.dumps(compose_spec(seats([alpha] * 3), MatchSettings(screen="1280x960"))),
                         json.dumps(default))
        spec = compose_spec(seats([alpha] * 3), MatchSettings(screen="1600x1200", human=arena.Human.BROWSER))
        given = {name: s["environment"].get("SCREEN_GEOMETRY") for name, s in spec["services"].items()
                 if "environment" in s}
        self.assertEqual({given[g] for g in ("game1", "game2", "game3", "human")}, {"1600x1200x24"})
        self.assertFalse({name for name, value in given.items() if value} - {"game1", "game2", "game3", "human"})

    def test_a_match_screen_is_4_3_within_the_tested_range(self) -> None:
        for good in ("640x480", "1024x768", "1600x1200", "1920x1440"):
            self.assertEqual(MatchSettings(screen=good).screen, good)
        for bad in ("1920x1080", "956x1076", "512x384", "2048x1536", "1600 x 1200", "1600x1200x24", "big"):
            with self.assertRaises(ArenaError, msg=bad):
                MatchSettings(screen=bad)

    def test_one_seat_judged_is_a_network_game(self) -> None:
        alpha = self.package("alpha")
        judged = compose_spec(seats([alpha]), MatchSettings(judged=True))["services"]["referee"]["command"]
        self.assertIn("--judged", judged)
        self.assertNotIn("--judged", compose_spec(seats([alpha]), MatchSettings())["services"]["referee"]["command"])
        # several seats are a network game anyway
        self.assertNotIn("--judged", compose_spec(seats([alpha] * 2), MatchSettings(judged=True))["services"]["referee"]["command"])

    def test_one_seat_is_a_single_player_game(self) -> None:
        spec = compose_spec(seats([self.package("alpha")]), MatchSettings())
        self.assertNotIn("lan", spec["networks"])
        self.assertEqual(spec["services"]["game1"]["networks"], ["bot1", "view"])
        self.assertNotIn("--competition", spec["services"]["referee"]["command"])

    def test_a_new_match_starts_with_empty_data(self) -> None:
        a = self.package("alpha")
        with mock.patch.object(arena, "ARENA_DIR", self.dir / "arena"):
            match = seats([a, a])
            arena.prepare_data(match)
            (match[0].data / "memory.pickle").write_bytes(b"old")
            arena.prepare_data(match[:1])
            self.assertEqual(list(match[0].data.iterdir()), [])
            self.assertFalse(match[1].data.exists())
            self.assertEqual(match[0].data.stat().st_mode & 0o777, 0o777)


    def test_a_named_match_keeps_to_its_own_names_ports_and_data(self) -> None:
        """Two matches side by side: the name goes into the project, the containers and the data files, and the ports
        follow the port base. Without a name and base, everything is as it has always been."""
        a = self.package("alpha")
        old = compose_spec(seats([a, a]), MatchSettings())
        self.assertEqual((old["name"], old["services"]["game1"]["container_name"]), ("civ2-arena", "civ2-game1"))
        self.assertEqual(old["services"]["game2"]["ports"], ["127.0.0.1:6102:6080"])
        named = arena.Arena("e", 6200)
        spec = compose_spec(seats([a, a], named), MatchSettings())
        self.assertEqual(spec["name"], "civ2-arena-e")
        self.assertEqual({s["container_name"] for s in spec["services"].values()},
                         {"civ2-e-game1", "civ2-e-game2", "civ2-e-bot1", "civ2-e-bot2", "civ2-e-referee", "civ2-e-vncgrid",
                          "civ2-e-scoreboard"})
        self.assertEqual(spec["services"]["game2"]["ports"], ["127.0.0.1:6202:6080"])
        self.assertEqual(spec["services"]["vncgrid"]["ports"], ["127.0.0.1:6200:6080", "127.0.0.1:6009:5900"])
        self.assertTrue(spec["services"]["bot1"]["volumes"][1].split(":")[0].endswith("arena/e-seat1"))
        self.assertEqual(named.compose_file.name, "e-compose.json")
        self.assertEqual(sorted(named.ports(2)), [6009, 6200, 6201, 6202, 6250])

    def test_a_new_match_leaves_another_matchs_data_alone(self) -> None:
        a = self.package("alpha")
        with mock.patch.object(arena, "ARENA_DIR", self.dir / "arena"):
            first, second = seats([a]), seats([a], arena.Arena("e"))
            arena.prepare_data(first)
            (first[0].data / "memory.pickle").write_text("run D")
            arena.prepare_data(second)
            self.assertEqual((first[0].data / "memory.pickle").read_text(), "run D")
            self.assertTrue(second[0].data.name.startswith("e-seat"))

    def test_names_and_port_bases_are_checked(self) -> None:
        for bad in ("E", "1e", "e-1", "a" * 17):
            with self.assertRaises(ArenaError):
                arena.Arena(bad)
        with self.assertRaises(ArenaError):
            arena.Arena("e", 80)
        self.assertEqual(arena.Arena.of_project("civ2-arena-e"), arena.Arena("e"))
        self.assertEqual(arena.Arena.of_project("civ2-arena"), arena.Arena())
        self.assertIsNone(arena.Arena.of_project("civ2"))

    def test_with_several_matches_running_a_command_must_name_one(self) -> None:
        one, two = arena.Arena(), arena.Arena("e")
        self.assertEqual(arena.choose_arena([], None, False), one)
        self.assertEqual(arena.choose_arena([two], None, False), two)
        with self.assertRaises(ArenaError):
            arena.choose_arena([one, two], None, False)
        self.assertEqual(arena.choose_arena([one, two], "e", True), two)
        self.assertEqual(arena.choose_arena([one, two], None, True), one)       # --game-name '' names the old one

class BuildLockTest(unittest.TestCase):
    """Matches started side by side build their images one at a time (arena.build_lock)."""

    def test_a_second_start_waits_for_the_first(self) -> None:
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "build.lock"
            waited: list[bool] = []
            with arena.build_lock(path, waiting=lambda: waited.append(True)):
                self.assertEqual(waited, [])
                with path.open("a") as other:      # another start's open file: the lock is held
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with path.open("a") as other:          # released when the build is done
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(other, fcntl.LOCK_UN)

    def test_waiting_is_said_once_when_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "build.lock"
            waited: list[bool] = []
            with mock.patch.object(arena, "_try_lock", return_value=False):
                with arena.build_lock(path, waiting=lambda: waited.append(True)):
                    pass
            self.assertEqual(waited, [True])


class MemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_remember_and_recall(self) -> None:
        memory = BotMemory(self.dir / "memory.pickle")
        self.assertIsNone(memory.recall())
        memory.remember({"plan": ("settle", 3), "sites": frozenset({(1, 2)})})
        self.assertEqual(BotMemory(self.dir / "memory.pickle").recall(), {"plan": ("settle", 3), "sites": frozenset({(1, 2)})})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["memory.pickle"])
        memory.forget()
        self.assertIsNone(memory.recall())

    def test_a_memory_that_no_longer_fits_is_forgotten(self) -> None:
        (self.dir / "memory.pickle").write_bytes(b"not a pickle")
        memory = BotMemory(self.dir / "memory.pickle")
        self.assertIsNone(memory.recall())
        self.assertIsNotNone(memory.failure)                          # said, not silent (b1022 t246)

    def test_a_class_removed_since_is_read_as_forgotten_and_the_rest_kept(self) -> None:
        """b1022: H94's DrawnGuard removed while the match ran lost the seat's whole memory (a breaker's record)."""
        from civ2bot import botkit

        @dataclass(frozen=True)
        class Gone:
            unit: int
        Gone.__module__, Gone.__qualname__ = "civ2bot.botkit", "Gone"
        setattr(botkit, "Gone", Gone)
        try:
            BotMemory(self.dir / "memory.pickle").remember({"breaches": {"Zulus": 1}, "drawn": (Gone(3),)})
        finally:
            delattr(botkit, "Gone")
        memory = BotMemory(self.dir / "memory.pickle")
        state = memory.recall()
        assert isinstance(state, dict)
        self.assertEqual(state["breaches"], {"Zulus": 1})
        self.assertIsInstance(state["drawn"][0], Forgotten)
        self.assertEqual(memory.forgotten, ("civ2bot.botkit.Gone",))
        self.assertIsNone(memory.failure)

    def test_without_a_data_directory_nothing_is_kept(self) -> None:
        with mock.patch.dict(os.environ, {DATA_ENV: ""}):
            memory = BotMemory.for_seat()
            memory.remember({"a": 1})
            self.assertIsNone(memory.recall())

    def test_a_restarted_bot_takes_up_its_state(self) -> None:
        with mock.patch.dict(os.environ, {DATA_ENV: str(self.dir)}):
            first = SimpleBot(mock.Mock(), "p1", seed=1)
            first._arranged.add(Position(8, 12))
            first._attempts[7] = 2
            first.remember()
            again = SimpleBot(mock.Mock(), "p1", seed=1)
            again.recall()
        self.assertEqual(again._arranged, {Position(8, 12)})
        self.assertEqual(again._attempts, {7: 2})
        self.assertIsNot(again.p, first.p)                        # the connection is the new container's own


    def test_a_memory_of_another_shape_is_forgotten(self) -> None:
        with mock.patch.dict(os.environ, {DATA_ENV: str(self.dir)}):
            BotMemory.for_seat().remember({"_arranged": {"Madrid"}})          # written before the memory had versions
            again = SimpleBot(mock.Mock(), "p1", seed=1)
            again.recall()
        self.assertEqual(again._arranged, set())


class UntilTurnTest(unittest.TestCase):
    def test_a_restart_keeps_the_first_start_s_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(run.until_turn(folder, 120), 120)
            self.assertEqual(run.until_turn(folder, 180), 120)
        self.assertEqual(run.until_turn(None, 180), 180)

    def test_the_first_people_played_is_the_seat_s_own(self) -> None:
        """b773 seat 2: resumed from its save on the Babylonians' one city where it had played the Germans' 32."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(run.until_turn(folder, 500), 500)
            self.assertIsNone(run.not_our_people(folder, "Germans"))          # kept: the seat's own
            self.assertIsNone(run.not_our_people(folder, "Germans"))
            self.assertEqual(run.not_our_people(folder, "Babylonians"), "Germans")
            self.assertIsNone(run.not_our_people(folder, None))               # not named: no word either way
            self.assertEqual(run.until_turn(folder, 900), 500)                # the target kept beside it
            run._keep_run_record(folder, people=None)                        # a world retired before the first turn
            self.assertIsNone(run.not_our_people(folder, "Babylonians"))
            self.assertEqual(run.not_our_people(folder, "Germans"), "Babylonians")
        self.assertIsNone(run.not_our_people(None, "Germans"))


class SteadyPeopleTest(unittest.TestCase):
    def test_the_first_people_is_the_one_the_game_keeps_naming(self) -> None:
        """b960 seat 2, from a one-seat save: the first reading named the host's Romans, kept as the seat's own while
        it played the Germans - refused after its first restart."""
        now = [0.0]

        def sleep(s: float) -> None:
            now[0] += s

        readings = iter(["Germans"] * 100)
        self.assertEqual(run.steady_people(lambda: next(readings), "Romans", clock=lambda: now[0], sleep=sleep),
                         "Germans")
        self.assertGreaterEqual(now[0], run.PEOPLE_STEADY)
        now[0] = 0.0
        self.assertEqual(run.steady_people(lambda: "Germans", "Germans", clock=lambda: now[0], sleep=sleep), "Germans")
        flip = iter(["Romans", "Germans"] * 100)                             # never steady: the last after `within`
        now[0] = 0.0
        self.assertIn(run.steady_people(lambda: next(flip), "Germans", clock=lambda: now[0], sleep=sleep),
                      ("Romans", "Germans"))
        self.assertLessEqual(now[0], run.WRONG_PEOPLE_GRACE + run.PEOPLE_LOOK)


class FinishedTurnTest(unittest.TestCase):
    def test_a_game_ended_past_the_first_turn_is_remembered(self) -> None:
        """b797 seat 3: its people destroyed at t285, the bot's heartbeat "done" there; a resume starts it again."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertIsNone(run.finished_turn(folder))                       # no heartbeat
            beat = folder / "heartbeat.json"
            beat.write_text(json.dumps({"doing": "done", "turn": 285}))
            self.assertEqual(run.finished_turn(folder), 285)
            beat.write_text(json.dumps({"doing": "done", "turn": 1}))           # a world retired for another
            self.assertIsNone(run.finished_turn(folder))
            beat.write_text(json.dumps({"doing": "gave up", "turn": 285}))
            self.assertIsNone(run.finished_turn(folder))
            beat.write_text("[")
            self.assertIsNone(run.finished_turn(folder))
        self.assertIsNone(run.finished_turn(None))


class SaveDueTest(unittest.TestCase):
    def test_saves_land_on_multiples_whatever_the_start(self):
        from civ2bot.referee import save_due
        self.assertEqual([t for t in range(1, 32) if save_due(t, 1, 10)], [10, 20, 30])
        self.assertEqual([t for t in range(171, 192) if save_due(t, 171, 10)], [180, 190])
        self.assertFalse(save_due(20, 20, 10))      # already saved on this turn
        self.assertFalse(save_due(20, 1, 0))        # no saves asked for

    def test_a_fresh_world_saves_its_start_position(self):
        from civ2bot.referee import start_save
        self.assertEqual(start_save(0, 5, fresh=True), 0)          # auto-t000: what a same-world pair plays from
        self.assertIsNone(start_save(1, 0, fresh=True))            # no saves asked for
        self.assertIsNone(start_save(171, 5, fresh=False))         # a loaded or followed match has its save

    def test_the_referee_follows_a_seat_still_playing(self):
        """A destroyed player's instance goes back to the main menu: the turn stood at 65 there, and no save was made
        while the others played on to turn 100."""
        from types import SimpleNamespace
        from civ2bot.referee import following
        from civ2bot.turn import Attention

        def seat(a: Attention):
            return SimpleNamespace(turn=SimpleNamespace(attention=lambda: a))
        over, playing = seat(Attention.GAME_OVER), seat(Attention.WAITING)
        self.assertEqual(following([playing, playing], 0), 0)
        self.assertEqual(following([over, playing, playing], 0), 1)
        self.assertEqual(following([over, playing, playing], 2), 2)    # stays with the one it follows
        self.assertIsNone(following([over, over], 0))


class StackCyclesTest(unittest.TestCase):
    """The units' stack chains as the game walks them: a cycle of two or more is what holds a game forever."""

    @staticmethod
    def table(*units: tuple[int, int]) -> bytes:
        """A units table of in-use units given as (prev_in_stack, next_in_stack); ids 1, 2, ..."""
        from civ2arena.arena import UNIT_SIZE, PREV_IN_STACK, NEXT_IN_STACK, UNIT_ID
        buf = bytearray()
        for n, (prev, nxt) in enumerate(units, 1):
            u = bytearray(UNIT_SIZE)
            u[PREV_IN_STACK:PREV_IN_STACK + 2] = prev.to_bytes(2, "little", signed=True)
            u[NEXT_IN_STACK:NEXT_IN_STACK + 2] = nxt.to_bytes(2, "little", signed=True)
            u[UNIT_ID:UNIT_ID + 4] = n.to_bytes(4, "little")
            buf += u
        return bytes(buf)

    def test_sound_chains_end_in_minus_one_or_themselves(self) -> None:
        from civ2arena.arena import stack_cycles
        self.assertEqual(stack_cycles(self.table((-1, 1), (0, -1), (2, 2))), ())
        self.assertEqual(stack_cycles(b""), ())

    def test_a_cycle_is_reported_once_by_its_members(self) -> None:
        from civ2arena.arena import ChainCycle, stack_cycles
        # prev: 0 → 1 → 2 → 1 (a cycle of 1 and 2, entered from 0); next sound
        found = stack_cycles(self.table((1, -1), (2, -1), (1, -1)))
        self.assertEqual(found, (ChainCycle("prev_in_stack", (1, 2)),))

    def test_a_cycle_among_free_slots_is_found_only_when_asked(self) -> None:
        from civ2arena.arena import UNIT_ID, ChainCycle, stack_cycles
        buf = bytearray(self.table((-1, -1), (2, -1), (1, -1)))   # 1 ↔ 2 in prev, both freed below
        for i in (1, 2):
            buf[i * 0x20 + UNIT_ID:i * 0x20 + UNIT_ID + 4] = b"\0\0\0\0"
        self.assertEqual(stack_cycles(bytes(buf)), ())
        self.assertEqual(stack_cycles(bytes(buf), free_slots=True), (ChainCycle("prev_in_stack", (1, 2)),))

    def test_a_chain_field_pointing_out_of_the_table_is_reported(self) -> None:
        from civ2arena.arena import ChainExit, stack_exits
        self.assertEqual(stack_exits(self.table((-1, 1), (0, -1))), ())
        self.assertEqual(stack_exits(self.table((-1, 7000), (0, -1))), (ChainExit("next_in_stack", 0, 7000),))

    def test_a_free_slot_s_chain_is_not_walked(self) -> None:
        from civ2arena.arena import UNIT_ID, stack_cycles
        buf = bytearray(self.table((1, -1), (0, -1)))      # 0 ↔ 1 in prev
        buf[UNIT_ID:UNIT_ID + 4] = b"\0\0\0\0"             # unit 0 freed: the cycle is still reachable from 1
        self.assertEqual(len(stack_cycles(bytes(buf))), 1)
        buf[0x20 + UNIT_ID:0x20 + UNIT_ID + 4] = b"\0\0\0\0"   # unit 1 freed too: nothing to walk
        self.assertEqual(stack_cycles(bytes(buf)), ())


if __name__ == "__main__":
    unittest.main()


class OutOfStepTest(unittest.TestCase):
    def test_a_client_out_of_step_with_the_host(self) -> None:
        from civ2arena.arena import out_of_step
        host = (72, 7, 1)                                   # turn 72, civ 7 (the AI) moving, the host plays civ 1
        self.assertTrue(out_of_step((72, 3, 3), host))      # the French client still shows its own move
        self.assertTrue(out_of_step((71, 3, 3), host))      # a turn behind
        self.assertFalse(out_of_step((72, 7, 2), host))     # the Zulus see the AI move, as the host does
        self.assertFalse(out_of_step((72, 3, 3), (72, 3, 1)))   # the French move, as the host says
        self.assertFalse(out_of_step(None, host))           # a seat in the main menu is the referee's

    def test_a_simultaneous_game_compares_only_the_turn(self) -> None:
        """Simultaneous moves: every game shows its own seat's move while the humans move - the client (t, 2, 2)
        beside the host (t, 1, 1) is in step there (the second machine's simon0/simon1: revived every few minutes)."""
        from civ2arena.arena import out_of_step
        self.assertTrue(out_of_step((41, 2, 2), (41, 1, 1)))                     # turn-based: the host went on
        self.assertFalse(out_of_step((41, 2, 2), (41, 1, 1), simultaneous=True))
        self.assertTrue(out_of_step((40, 2, 2), (41, 1, 1), simultaneous=True))  # a turn behind still is


class JudgeTest(unittest.TestCase):
    """What supervise does about what it sees (`Watch.judge`): the rules as data, each with its patience."""

    def setUp(self) -> None:
        from civ2arena.arena import SeatView, Watch
        self.watch = Watch()
        self.host = SeatView(1, "", (72, 3, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (72, 3, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0)

    def look(self, now: float, *views: object, **more: object) -> list[object]:
        from civ2arena.arena import Look
        all_views = {v.seat: v for v in (self.host, self.fine, *views)}  # type: ignore[attr-defined]
        return list(self.watch.judge(Look(all_views, now, hung_ms=1_800_000, **more)))  # type: ignore[arg-type]

    def test_the_own_move_clock_survives_the_supervisors_restart(self) -> None:
        """b695 s1 t250: every deploy started the supervisor again and its clock with it, so a host whose End Player
        Turn went unheard for 70 minutes was never resumed. The clock kept (own_moves_json) times the same turn's move
        from its beginning; a move of a later turn starts it anew."""
        from civ2arena.arena import OWN_MOVE_MAX, Cure, SeatView, Watch
        self.assertEqual(self.look(1000.0), [])
        kept = self.watch.own_moves_json()
        self.watch = Watch().with_own_moves(kept)                              # the supervisor started again
        [v] = self.look(1000.0 + OWN_MOVE_MAX + 1)
        self.assertEqual((v.seat, v.rule, v.cure), (3, "own move too long", Cure.REVIVE))
        self.watch = Watch().with_own_moves(kept)
        self.fine = SeatView(3, "", (73, 3, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(1000.0 + OWN_MOVE_MAX + 1), [])              # the next turn: timed anew
        self.assertEqual(Watch().with_own_moves("not json").own_move_since, {})

    def test_a_client_out_of_step_is_revived_after_its_patience(self) -> None:
        from civ2arena.arena import OUT_OF_STEP, Cure, SeatView
        behind = SeatView(2, "", (71, 2, 2), idle_ms=0, quiet_ms=400_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(1000, behind), [])
        self.assertEqual(self.look(1000 + OUT_OF_STEP - 1, behind), [])
        [v] = self.look(1000 + OUT_OF_STEP + 1, behind)
        self.assertEqual((v.seat, v.rule, v.cure), (2, "out of step", Cure.REVIVE))
        self.assertIn("out of step - shows (71, 2, 2), host (72, 3, 1)", v.detail)
        caught_up = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=1000, bot_running=True)
        self.assertEqual(self.look(1000 + OUT_OF_STEP + 2, caught_up), [])             # caught up: forgotten

    def test_a_simultaneous_game_keeps_its_clients(self) -> None:
        """A seat's bot says the humans move at once (its heartbeat): a client showing its own move beside the host's
        own, and hearing nothing for a while, is neither out of step nor deaf behind - and the word is kept for the
        looks after it, when a bot started again has not read the game's profile yet."""
        from civ2arena.arena import OUT_OF_STEP, SeatView
        self.host = SeatView(1, "", (41, 1, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0,
                             simultaneous=True)
        self.fine = SeatView(3, "", (41, 3, 3), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        own = SeatView(2, "", (41, 2, 2), idle_ms=0, quiet_ms=200_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (41, 3, 3), idle_ms=0, quiet_ms=200_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(1000, own), [])
        self.assertEqual(self.look(1000 + OUT_OF_STEP + 1, own), [])
        self.host = SeatView(1, "", (41, 1, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(1000 + 2 * OUT_OF_STEP + 2, own), [])        # the word kept
        from civ2arena.arena import Watch
        self.watch = Watch()                                                     # turn-based, as ever
        self.look(5000, own)
        verdicts = self.look(5000 + OUT_OF_STEP + 1, own)
        self.assertEqual({(v.seat, v.rule) for v in verdicts}, {(2, "out of step"), (3, "out of step")})  # type: ignore[attr-defined]

    def test_a_client_turns_behind_is_revived_at_once(self) -> None:
        from civ2arena.arena import Cure, SeatView
        far = SeatView(2, "", (70, 2, 2), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        [v] = self.look(1000, far)
        self.assertEqual((v.seat, v.rule, v.cure), (2, "far behind", Cure.REVIVE))
        self.assertIn("2 turns behind", v.detail)

    def test_a_client_deaf_while_the_others_hear_is_cut_off(self) -> None:
        from civ2arena.arena import OUT_OF_STEP, SeatView
        deaf = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=460_000, bot_running=True, heartbeat_age=1.0)
        self.look(0, deaf)
        [v] = self.look(OUT_OF_STEP + 1, deaf)
        self.assertTrue(v.detail.startswith("deaf alone"), v.detail)
        alone = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=460_000, bot_running=True)   # no other client to compare
        self.watch.suspect_since.clear()
        views = {1: self.host, 2: alone}
        from civ2arena.arena import Look
        self.assertEqual(self.watch.judge(Look(views, 0, 1_800_000)), [])

    def test_a_game_that_leaves_its_network_unread_is_deaf_whatever_it_shows(self) -> None:
        """b046 seat 2: 91 kB from the host unread for three minutes while the game looked busy and in step."""
        from civ2arena.arena import DEAF_UNREAD, Cure, SeatView
        deaf = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=20_000, unread=90_926, bot_running=True)
        self.assertEqual(self.look(0, deaf), [])
        [v] = self.look(DEAF_UNREAD + 1, deaf)
        self.assertEqual((v.seat, v.rule, v.cure), (2, "deaf", Cure.REVIVE))
        self.assertIn("90926 bytes from the network unread", v.detail)
        reading = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=20_000, unread=0, bot_running=True)
        self.assertEqual(self.look(DEAF_UNREAD + 2, reading), [])
        old_dll = SeatView(2, "", (72, 3, 2), idle_ms=0, quiet_ms=20_000, unread=-1, bot_running=True)
        self.assertEqual(self.look(DEAF_UNREAD + 3, old_dll), [])                   # a bot server that does not say

    def test_a_seat_stuck_in_its_own_move_goes_again(self) -> None:
        from civ2arena.arena import OWN_MOVE_MAX, Cure, SeatView
        self.host = SeatView(1, "", (150, 1, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (150, 1, 3), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(0.0), [])
        self.assertEqual(self.look(OWN_MOVE_MAX - 1), [])                        # a long move is no fault
        [v] = self.look(OWN_MOVE_MAX + 1)
        self.assertEqual((v.seat, v.rule, v.cure), (1, "own move too long", Cure.RESUME))
        self.host = SeatView(1, "", (151, 1, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (151, 1, 3), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(OWN_MOVE_MAX + 2), [])                        # a new turn starts the clock again
        guest = SeatView(2, "", (151, 2, 2), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.host = SeatView(1, "", (151, 2, 1), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (151, 2, 3), idle_ms=0, quiet_ms=5_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(10_000.0, guest), [])
        [v] = self.look(10_000.0 + OWN_MOVE_MAX + 1, guest)
        self.assertEqual((v.seat, v.cure), (2, Cure.REVIVE))

    def test_a_bot_that_keeps_leaving_in_one_own_move_has_its_game_go_again(self) -> None:
        """b711 s1 t380: the host's game held a Mech. Inf. that took no order, the bot's STUCK ladder ended in "leave"
        and the bot was started 17 times in 33 minutes before the stall rule resumed the match. At the
        BOT_LEFT_TIMES-th leave in one turn's own move the host goes again from its save (a guest is revived); a new
        turn counts anew, and a leave outside the own move is only started again."""
        from civ2arena.arena import BOT_LEFT_TIMES, Cure, Look, SeatView
        def look(now: float, host: SeatView) -> list[object]:
            verdicts = self.watch.judge(Look({1: host, 3: self.fine}, now, hung_ms=1_800_000))
            for v in verdicts:
                self.watch.acted(v, Look({1: host, 3: self.fine}, now, hung_ms=1_800_000))
            return [(v.seat, v.rule, v.cure) for v in verdicts]
        left = SeatView(1, "", (380, 1, 1), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000)
        back = SeatView(1, "", (380, 1, 1), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (380, 1, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        for k in range(BOT_LEFT_TIMES - 1):
            self.assertEqual(look(100.0 * k, left), [(1, "bot left", Cure.START_BOT)])
            self.assertEqual(look(100.0 * k + 50, back), [])
        self.assertEqual(look(1000.0, left), [(1, "bot leaves", Cure.RESUME)])
        self.assertEqual(look(1100.0, left), [(1, "bot left", Cure.START_BOT)])      # counted anew after the resume
        later = SeatView(1, "", (381, 1, 1), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000)
        self.fine = SeatView(3, "", (381, 1, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(look(1200.0, later), [(1, "bot left", Cure.START_BOT)])     # the next turn: 1, not 2
        self.assertEqual(self.watch.bot_left_in, {1: (381, 1)})
        others = SeatView(1, "", (381, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000)
        for k in range(BOT_LEFT_TIMES + 1):                                         # another's move: not its own
            self.assertEqual(look(1300.0 + k, others), [(1, "bot left", Cure.START_BOT)])

    def test_a_crashed_game_and_a_hung_one_are_revived_at_once(self) -> None:
        from civ2arena.arena import Cure, SeatView
        [a, b] = self.look(0, SeatView(2, "crashed", None), SeatView(4, "", (72, 3, 4), idle_ms=0, quiet_ms=2_000_000))
        self.assertEqual([(a.seat, a.rule, a.cure), (b.seat, b.rule, b.cure)],
                         [(2, "gone", Cure.REVIVE), (4, "hung", Cure.REVIVE)])
        self.assertEqual(self.look(0, SeatView(2, "starting", None)), [])              # being started: not crashed
        # a host that hears nothing because its only guest's people are gone, its bot alive and the turn advancing
        # (no stall reported), is not hung (b064); with the turn standing by the referee's word, it is
        playing = SeatView(1, "", (416, 1, 1), idle_ms=0, quiet_ms=5_121_000, bot_running=True, heartbeat_age=1.0)
        self.fine = SeatView(3, "", (416, 1, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0)
        self.assertEqual(self.look(1, playing), [])
        [c] = self.look(2, playing, stall=(416, 0.0, 600.0))
        self.assertEqual((c.seat, c.rule), (1, "hung"))

    def test_the_host_waited_on_a_seat_then_the_match_goes_again_from_the_save(self) -> None:
        from civ2arena.arena import STILL_WAITED_ON, WAITED_ON, WAITED_ON_SHOWN, Cure, SeatView
        host = SeatView(1, "", (72, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=True)   # the host shows seat 2's move
        self.host = host
        self.fine = SeatView(3, "", (72, 2, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0)
        resting = SeatView(2, "", (72, 2, 2), idle_ms=int(WAITED_ON * 1000) + 1, quiet_ms=1000, bot_running=True)
        self.assertEqual(self.look(100 - WAITED_ON_SHOWN - 1, resting), [])        # shown only just: not yet
        [v] = self.look(100, resting)
        self.assertEqual((v.rule, v.cure), ("waited on", Cure.REVIVE))
        from civ2arena.arena import Look
        self.watch.acted(v, Look({1: host, 2: resting}, 100, 1_800_000))
        self.assertEqual(self.look(200, resting), [])                                 # revived: given its time
        [again] = self.look(100 + STILL_WAITED_ON + 1, resting)
        self.assertEqual((again.seat, again.rule, again.cure), (1, "still waited on", Cure.RESUME))
        self.watch.acted(again, Look({1: host, 2: resting}, 100 + STILL_WAITED_ON + 1, 1_800_000))
        self.assertEqual(self.watch.revived_waited_on, {})

    def test_a_cityless_seat_resting_between_its_quick_moves_is_not_revived(self) -> None:
        """b010 s5 (no city, one Settlers asleep): its game did no work for twenty minutes at a time while its bot
        ended each move within seconds, and the first look that found the host on its move revived it (t160, t295,
        t357). A move shown at one look and gone at the next is no wait."""
        from civ2arena.arena import WAITED_ON, WAITED_ON_SHOWN, SeatView
        rest = int(WAITED_ON * 1000) + 1
        for k in range(3):
            now = 1000.0 * k
            self.host = SeatView(1, "", (357 + k, 5, 1), idle_ms=0, quiet_ms=1000, bot_running=True)    # on seat 5
            self.fine = SeatView(3, "", (357 + k, 5, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
            on_it = SeatView(5, "", (357 + k, 5, 5), idle_ms=rest, quiet_ms=1000, bot_running=True)
            self.assertEqual(self.look(now, on_it), [])
            self.host = SeatView(1, "", (357 + k, 6, 1), idle_ms=0, quiet_ms=1000, bot_running=True)    # moved on
            self.fine = SeatView(3, "", (357 + k, 6, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
            gone_on = SeatView(5, "", (357 + k, 6, 5), idle_ms=rest, quiet_ms=1000, bot_running=True)
            self.assertEqual(self.look(now + WAITED_ON_SHOWN / 2, gone_on), [])

    def test_a_turn_standing_twice_the_limit_goes_again_unless_a_bot_plays(self) -> None:
        from civ2arena.arena import Cure
        self.assertEqual(self.look(1000, stall=(72, 800, 300.0)), [])                  # reported 200 s ago: not twice yet
        self.assertEqual(self.look(1000, stall=(72, 600, 300.0), a_bot_playing=True), [])
        [v] = self.look(1000, stall=(72, 600, 300.0))
        self.assertEqual((v.seat, v.rule, v.cure), (1, "stall", Cure.RESUME))

    def test_the_bots_are_started_again_on_the_signs(self) -> None:
        from civ2arena.arena import ACT_AGAIN, HEARTBEAT_QUIET, Cure, SeatView
        self.host = SeatView(1, "", (72, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=True)   # seat 2's move
        self.fine = SeatView(3, "", (72, 2, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0)
        still = SeatView(2, "", (72, 2, 2), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=HEARTBEAT_QUIET + 1)
        left = SeatView(4, "", (72, 2, 4), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000)
        done = SeatView(5, "", (72, 2, 5), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=72)
        lost = SeatView(6, "", None, bot_running=False, rejoin="no bot")
        blind = SeatView(7, "", None, bot_running=True, rejoin="blind")
        got = self.look(0, still, left, done, lost, blind)
        self.assertEqual([(v.seat, v.rule, v.cure) for v in got],
                         [(2, "heartbeat still", Cure.RESTART_BOT), (4, "bot left", Cure.START_BOT),
                          (6, "no bot", Cure.START_BOT), (7, "blind", Cure.REVIVE)])
        from civ2arena.arena import Look
        self.watch.acted(got[-1], Look({}, 0, 0))
        self.assertEqual([v.seat for v in self.look(ACT_AGAIN - 1, blind)], [])        # the word lingers: once
        self.assertEqual([v.seat for v in self.look(ACT_AGAIN + 1, blind)], [7])

    def test_a_census_that_cannot_name_a_window_asks_for_the_last_resort(self) -> None:
        """The stall guard's census found a window it could not name, read it twice, had its picture taken, and the
        screen stood so for its LAST_RESORT_SECONDS: the seat is revived then, not forty minutes later at the own-move
        limit (b1204 s1 t378). A picture's ask alone cures nothing, nor an ask gone stale."""
        from civ2arena.arena import CENSUS_ASK_FRESH, Cure, SeatView
        asking = SeatView(3, "", (72, 3, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0,
                          census_ask=(990.0, "screenshot", "unknown: unknown 'Strange'"))
        self.assertEqual(self.look(1000.0, asking), [])
        asking = SeatView(3, "", (72, 3, 3), idle_ms=0, quiet_ms=8_000, bot_running=True, heartbeat_age=1.0,
                          census_ask=(990.0, "last resort", "unknown: unknown 'Strange'"))
        [v] = self.look(1000.0, asking)
        self.assertEqual((v.seat, v.rule, v.cure), (3, "census unknown", Cure.REVIVE))
        self.assertEqual(self.look(990.0 + CENSUS_ASK_FRESH + 1, asking), [])

    def test_a_game_over_for_every_bot_is_not_a_stall(self) -> None:
        """b041: the game's end taken for a standing turn, and played again from its save."""
        from civ2arena.arena import Cure, SeatView
        stall = (408, 0.0, 180.0)
        self.host = SeatView(1, "", (408, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=False, bot_done_at=408)
        self.fine = SeatView(3, "", None, bot_running=False, bot_done_at=408)
        self.assertEqual(self.look(1000, stall=stall), [])
        playing = SeatView(2, "", (408, 2, 2), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        [v] = self.look(1000, playing, stall=stall)
        self.assertEqual((v.seat, v.rule, v.cure), (1, "stall", Cure.RESUME))

    def test_a_bot_that_finished_its_game_is_left_alone_until_the_game_goes_on(self) -> None:
        """b041: the game over (a spaceship's arrival), every bot done - not started again into nothing; b047: a people
        destroyed, the game going on without it (the host's turn past the bot's last) - started again, to be reborn."""
        from civ2arena.arena import Cure, SeatView
        over = SeatView(4, "", (72, 2, 4), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000, bot_done_at=72)
        gone = SeatView(6, "", None, bot_running=False, rejoin="no bot", bot_done_at=72)
        self.assertEqual(self.look(0, over, gone), [])
        self.host = SeatView(1, "", (75, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=True)   # the game went on
        self.fine = SeatView(3, "", (75, 2, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        got = self.look(1, over, gone)
        self.assertEqual([(v.seat, v.rule, v.cure) for v in got], [(6, "no bot", Cure.START_BOT)])
        self.host = SeatView(1, "", None, bot_running=False, bot_done_at=72)                  # the host's over too
        self.assertEqual(self.look(2, over, gone), [])
        # a bot "done" at its first turn took a world the referee retired for another for the game's end (b074)
        self.host = SeatView(1, "", (0, 1, 1), idle_ms=0, quiet_ms=1000, bot_running=True)
        early = SeatView(4, "", (0, 1, 4), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000, bot_done_at=1)
        self.assertEqual([(v.seat, v.rule) for v in self.look(3, early)], [(4, "bot left")])

    def test_a_game_ended_at_its_last_turn_shows_the_clock_one_past_the_bots(self) -> None:
        """b007: every bot "done" at t570, the last year; the last turn's end moved every seat's clock to 571 before
        the game ended, and the supervisor started all five bots again into a game over. Two turns past the bot's
        last is the game going on without it (b047)."""
        from civ2arena.arena import Cure, SeatView
        self.host = SeatView(1, "", (571, 0, 1), idle_ms=0, quiet_ms=1000, bot_running=False, bot_done_at=570)
        self.fine = SeatView(3, "", (571, 0, 3), idle_ms=0, quiet_ms=1000, bot_running=False, bot_done_at=570)
        over = SeatView(4, "", (571, 0, 4), idle_ms=0, quiet_ms=1000, bot_running=False, plays_until=1000,
                        bot_done_at=570)
        menu = SeatView(2, "", None, bot_running=False, bot_done_at=570)
        self.assertEqual(self.look(0, over, menu), [])
        self.host = SeatView(1, "", (572, 2, 1), idle_ms=0, quiet_ms=1000, bot_running=True)    # the game went on
        self.fine = SeatView(3, "", (572, 2, 3), idle_ms=0, quiet_ms=1000, bot_running=True, heartbeat_age=1.0)
        gone = SeatView(6, "", None, bot_running=False, rejoin="no bot", bot_done_at=570)
        self.assertEqual([(v.seat, v.rule, v.cure) for v in self.look(1, gone)], [(6, "no bot", Cure.START_BOT)])


class TerminalLineTest(unittest.TestCase):
    """What `arena.py start` writes in the terminal: every line with its time, level and source."""
    NOW = 1767357451.0

    def said(self, raw: str) -> str | None:
        line = arena.compose_line(raw, self.NOW)
        return None if line is None else line.split("] ", 1)[1]       # without the stamp (the test's time zone)

    def test_the_stamp_is_the_date_and_the_time(self) -> None:
        self.assertRegex(arena.terminal_line("INFO", "arena.py", "watch", self.NOW),
                         r"^\[2026-01-0\d \d\d:\d\d:31\] INFO \[arena\.py\] watch$")

    def test_a_log_record_keeps_its_level(self) -> None:
        raw = '\x1b[1;34m[referee]    |\x1b[0m 14:49:19 WARNING   referee.setup t3 another world  attempt=2\n'
        self.assertEqual(self.said(raw), "WARNING [referee] referee.setup t3 another world  attempt=2")

    def test_the_entrypoint_and_the_grid_inform(self) -> None:
        self.assertEqual(self.said("[game1]      | [entrypoint] Starting civ2.exe (wine-11.16)\n"),
                         "INFO [game1] Starting civ2.exe (wine-11.16)")
        self.assertEqual(self.said("[vncgrid]    | 14:49:19 noVNC on :6080\n"), "INFO [vncgrid] noVNC on :6080")

    def test_docker_composes_prefix(self) -> None:
        self.assertEqual(self.said("civ2-game1  | [entrypoint] Starting civ2.exe\n"), "INFO [civ2-game1] Starting civ2.exe")

    def test_anything_else_from_a_container_is_a_warning(self) -> None:
        self.assertEqual(self.said("[bot2]       | Traceback (most recent call last):\n"),
                         "WARNING [bot2] Traceback (most recent call last):")
        self.assertEqual(self.said('[bot2]       |   File "<frozen runpy>", line 203\n'),
                         'WARNING [bot2]   File "<frozen runpy>", line 203')

    def test_lines_that_say_nothing_are_left_out(self) -> None:
        self.assertIsNone(self.said("\n"))
        self.assertIsNone(self.said("2a2fcc067483d5e48cdf53e2a665140c6fd59c878e6777d41b454116f21e2253\n"))
        self.assertIsNone(self.said("[game1]      | \n"))

    def test_a_line_of_composes_own(self) -> None:
        self.assertEqual(self.said("Error: no such container\n"), "INFO [compose] Error: no such container")

    def test_a_bots_output_does_not_drive_the_terminal(self) -> None:
        self.assertEqual(self.said("[bot1] | \x1b]0;title\x07 hello\x1b[2J\n"),
                         "WARNING [bot1] \\x1b]0;title\\x07 hello\\x1b[2J")


class SlotPortsTest(unittest.TestCase):
    """The test suites' slots (`civ2bot.match.Instance(slot=K)`) beside the arena's matches."""

    def test_no_slot_takes_a_port_of_an_arena_match(self) -> None:
        from civ2arena.arena import DEFAULT_PORT_BASE, GAME_PORT, MAX_SEATS, Arena
        from civ2bot.match import BOT_PORT, NOVNC_PORT, VNC_PORT, slot_shift
        taken = {GAME_PORT}
        for base in range(DEFAULT_PORT_BASE, 10000, 100):            # the arena's matches, bulk's and bench's
            taken |= set(Arena(None, base).ports(MAX_SEATS))
        for slot in range(1, 33):
            ours = {base + slot_shift(slot) + n for base in (BOT_PORT, NOVNC_PORT, VNC_PORT) for n in range(MAX_SEATS)}
            self.assertFalse(ours & taken, (slot, sorted(ours & taken)))
