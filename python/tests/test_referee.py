"""The referee's decisions about a network game's seats, against stand-ins for the players."""
from __future__ import annotations

import unittest

from civ2bot.rulebook import People
from types import SimpleNamespace
from typing import Any
from unittest import mock

from civ2bot import referee


class _Seat:
    def __init__(self, at_menu: bool = False) -> None:
        self.at_menu = at_menu
        self.rejoined: list[tuple[str, str]] = []
        self.shown: object = None                              # a dialog up, as Player.dialog() gives it
        self.answered: list[object] = []
        self.in_menus = False
        self.lobby = SimpleNamespace(at_main_menu=lambda: self.at_menu, in_game=lambda: not self.at_menu,
                                     rejoin=self._rejoin,
                                     left_in_menus=lambda: self.in_menus, back_to_main_menu=self._back)

    def _rejoin(self, game: str, people: str, net_name: str) -> object:
        from civ2bot.lobby import Joined
        self.rejoined.append((game, people))
        return Joined(people)

    def _back(self) -> None:
        self.in_menus, self.at_menu = False, True

    def dialog(self) -> object:
        return self.shown

    def answer(self, **how: object) -> None:
        self.answered.append(how)
        self.shown = None
        self.at_menu = True                                    # the main menu follows the box


class RejoinerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.host, self.guest = _Seat(), _Seat()
        self.r = referee.Rejoiner([self.host, self.guest], "match")   # type: ignore[list-item]
        self.r.seats[1].people = (2, "Babylonians")
        self.clock = [1000.0]
        patcher = mock.patch.object(referee.time, "time", lambda: self.clock[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.in_place = {2: "Babylonians"}                     # civilization → the people that holds it on the host
        in_place = mock.patch.object(referee, "people_in_place", lambda host, civ: self.in_place.get(civ))
        in_place.start()
        self.addCleanup(in_place.stop)
        self.clients = 2                                       # the referee and the seat's bot
        clients = mock.patch.object(referee, "seat_clients", lambda p: self.clients)
        clients.start()
        self.addCleanup(clients.stop)

    def game(self, active: int = 0b111, human: int = 0b010) -> Any:
        return SimpleNamespace(active_civs=active, human_civs=human)

    def look(self, seconds: float, **game: int) -> None:
        self.clock[0] += seconds
        self.r._check_seat(1, self.guest, self.game(**game), self.host)   # type: ignore[arg-type]

    def test_a_lost_seat_is_joined_again_after_a_while(self) -> None:
        self.guest.at_menu = True
        self.look(0)
        self.look(10)
        self.assertEqual(self.guest.rejoined, [])
        self.look(15)
        self.assertEqual(self.guest.rejoined, [("match", People.named("Babylonians"))])
        self.assertIs(self.r.seats[1].state, referee.Rejoin.PLAYING)

    def test_a_game_that_finds_no_game_to_join_time_after_time_is_asked_anew(self) -> None:
        """b034's third seat: 67 refusals over two hours from a game that had stood in the main menu since the night,
        while the other seats joined. The referee says so after BLIND_JOINS, for the supervisor to start the game anew."""
        from civ2bot import logs
        from civ2bot.lobby import NotAdvertised, NotJoined

        def blind(game: str, people: str, net_name: str) -> object:
            return NotJoined(NotAdvertised(()))
        self.guest.lobby.rejoin = blind
        self.guest.at_menu = True
        with logs.captured() as got:
            self.look(0)
            for _ in range(referee.BLIND_JOINS):
                self.look(referee.REJOIN_AFTER + referee.REJOIN_PAUSE + 1)
        whys = [r.data.get("why") for r in got.records if r.about(referee.RefereeTopic.REJOIN)]
        self.assertEqual(whys.count(referee.Rejoin.REFUSED.name), referee.BLIND_JOINS)
        blind_said = [r.text for r in got.records if r.data.get("why") == referee.Rejoin.BLIND.name]
        self.assertEqual(blind_said, ["seat 2's game finds no game to join, 3 times running: its game should be "
                                      "started anew"])
        self.assertEqual((self.r.seats[1].blind_joins, self.r.seats[1].state), (0, referee.Rejoin.BLIND))
        self.assertEqual(referee.BOARD.rejoin[1], "blind")               # the supervisor's word

    def test_the_lost_connection_box_is_answered_for_the_main_menu_to_follow(self) -> None:
        """b046 seat 2: joined again, lost the host again, and its "Lost Connection" box stood with its bot away -
        not the main menu, so never joined again, and no rule saw it."""
        self.guest.shown = SimpleNamespace(section="LOSTSERVER", buttons=("OK",))
        self.look(0)
        self.assertEqual(self.guest.answered, [{"button": "OK"}])
        self.assertIs(self.r.seats[1].state, referee.Rejoin.LOST)
        self.look(referee.REJOIN_AFTER + 1)
        self.assertEqual(self.guest.rejoined, [("match", People.named("Babylonians"))])

    def test_a_seat_left_in_the_network_menus_is_brought_back_and_joined_again(self) -> None:
        """A referee made anew (deploy) in the middle of a join left b046's second seat in the LAN menu for good."""
        self.guest.at_menu = True
        self.look(0)                                           # lost
        self.guest.at_menu, self.guest.in_menus = False, True  # the old referee's join, cut short
        self.look(10)
        self.assertTrue(self.guest.at_menu)
        self.look(referee.REJOIN_AFTER + 1)
        self.assertEqual(self.guest.rejoined, [("match", People.named("Babylonians"))])

    def test_a_seat_whose_people_is_not_the_first_free_is_left(self) -> None:
        """The game hands a joining seat the first people no human holds: civ 1 is free here, and the seat's is 2."""
        self.guest.at_menu = True
        self.look(0, active=0b111, human=0b000)
        self.look(30, active=0b111, human=0b000)
        self.assertEqual(self.guest.rejoined, [])
        from civ2bot.referee import first_free
        self.assertEqual((first_free(0b1110, 0b0010), first_free(0b1110, 0b0110)), (2, 3))

    def test_a_seat_still_human_or_destroyed_is_left(self) -> None:
        self.guest.at_menu = True
        self.look(0, human=0b110)
        self.look(60, human=0b110)                               # the game has not let the seat go yet
        self.look(60, active=0b011)                              # its people destroyed
        self.assertEqual(self.guest.rejoined, [])

    def test_a_seat_whose_people_came_back_as_another_is_left(self) -> None:
        """The game fills a destroyed people's place anew: civilization 2 alive and under the AI, but the Japanese."""
        self.guest.at_menu = True
        self.in_place[2] = "Japanese"
        self.look(0)
        self.look(30)
        self.look(300)
        self.assertEqual(self.guest.rejoined, [])
        self.assertIs(self.r.seats[1].state, referee.Rejoin.GONE)

    def test_a_seat_without_its_bot_is_left(self) -> None:
        """A people destroyed can come back as the same people: the seat whose bot has left (its game over) is not
        joined again, whoever holds the place."""
        self.guest.at_menu = True
        self.clients = 1
        self.look(0)
        self.look(30)
        self.assertEqual(self.guest.rejoined, [])
        self.assertIs(self.r.seats[1].state, referee.Rejoin.NO_BOT)
        self.clients = 2                                       # its bot started again: joined at the next chance
        self.look(referee.REJOIN_PAUSE + 1)
        self.assertEqual(self.guest.rejoined, [("match", People.named("Babylonians"))])

    def test_a_seat_back_in_the_game_starts_the_count_again(self) -> None:
        self.guest.at_menu = True
        self.look(0)
        self.look(15)
        self.guest.at_menu = False
        self.look(1)
        self.guest.at_menu = True
        self.look(1)
        self.look(15)
        self.assertEqual(self.guest.rejoined, [])



class SeatPeoplesTest(unittest.TestCase):
    """What a load of the match's save hands each seat: the people kept for it, not the row of its number."""

    def setUp(self) -> None:
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(referee.os.environ, {"CIV2BOT_DATA": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_a_resume_takes_the_kept_peoples_whatever_the_rows(self) -> None:
        """b773: seats Romans, Germans, Babylonians; the list's rows go by civilization (Romans, Babylonians,
        Germans), and the rows of the seats' numbers swapped the second and third seats."""
        kept = {0: (1, "Romans"), 1: (5, "Germans"), 2: (3, "Babylonians")}
        takes = referee.seat_takes(3, kept, [])
        self.assertEqual([t.plural for t in takes if isinstance(t, People)], ["Romans", "Germans", "Babylonians"])
        self.assertEqual(referee.seat_takes(2, {}, []), [None, None])                 # a new match's first load
        self.assertEqual(referee.seat_takes(2, {}, ["@3", "Zulus"]), [3, People.named("Zulus")])
        self.assertEqual(referee.seat_takes(2, {1: (2, "Babylonians")}, ["@3", "@4"]),  # kept beats "@k": a people
                         [3, People.named("Babylonians")])                            # destroyed moves the count

    def test_the_host_s_people_survives_the_rejoiner_s_keeping(self) -> None:
        referee.remember_peoples({0: (1, "Romans")})
        r = referee.Rejoiner([_Seat(), _Seat()], "match")   # type: ignore[list-item]
        r.seats[1].people = (2, "Babylonians")
        r._remember()
        self.assertEqual(referee.recalled_peoples(), {0: (1, "Romans"), 1: (2, "Babylonians")})
        self.assertEqual(referee.Rejoiner([_Seat(), _Seat()], "match").seats[1].people,   # type: ignore[list-item]
                         (2, "Babylonians"))

    def test_a_people_once_kept_is_not_replaced(self) -> None:
        shown = {0: (1, "Romans"), 1: (3, "Babylonians")}
        with mock.patch.object(referee, "seat_people", lambda p: shown[p]):
            referee.record_peoples([0, 1])                      # type: ignore[list-item]
            shown[1] = (5, "Germans")                           # a load gone wrong
            referee.record_peoples([0, 1])                      # type: ignore[list-item]
        self.assertEqual(referee.recalled_peoples(), {0: (1, "Romans"), 1: (3, "Babylonians")})

    def test_a_seat_on_another_people_is_named(self) -> None:
        shown = {0: (1, "Romans"), 1: (3, "Babylonians")}
        with mock.patch.object(referee, "seat_people", lambda p: shown[p]):
            takes = [People.named("Romans"), People.named("Germans")]
            self.assertEqual(referee.wrong_peoples([0, 1], takes, timeout=0),     # type: ignore[list-item]
                             ["seat 2 plays the Babylonians, not the Germans"])
            self.assertEqual(referee.wrong_peoples([0, 1], [None, 2], timeout=0), [])   # type: ignore[list-item]


class StallLimitTest(unittest.TestCase):
    def test_the_quickest_match_gets_the_least_and_the_slowest_the_most(self):
        self.assertEqual(referee.stall_limit(1, 1000, 2), referee.STALL_MIN)        # one seat, small map, turn two
        self.assertEqual(referee.stall_limit(7, 9000, 450), referee.STALL_MAX)      # seven seats, large map, turn 450
        self.assertEqual(referee.stall_limit(9, 20000, 900), referee.STALL_MAX)     # never beyond the slowest

    def test_a_late_turn_of_a_two_seat_match_gets_minutes(self):
        self.assertGreater(referee.stall_limit(2, 2000, 250), 400)                  # b004's turns took up to 645 s
        self.assertGreater(referee.stall_limit(2, 1800, 96), 200)                   # b016's, at turn 96, over 120 s

    def test_more_seats_a_larger_map_and_a_later_turn_each_give_more_time(self):
        base = referee.stall_limit(3, 3000, 200)                                     # above the floor, below the ceiling
        for more in ((4, 3000, 200), (3, 8000, 200), (3, 3000, 250)):
            self.assertGreater(referee.stall_limit(*more), base)


class StallClockTest(unittest.TestCase):
    """Every deploy makes the referee anew: the turn's clock and its report are kept (b695 t250 stood 70 minutes under
    four deploys, its stall clock started with each referee)."""

    def test_a_referee_made_anew_times_the_same_turn_from_its_beginning(self) -> None:
        kept = referee.StallClock(250, 1000.0, 1900.0).to_json()
        self.assertEqual(referee.StallClock.resumed(kept, 250, 5000.0), referee.StallClock(250, 1000.0, 1900.0))
        unreported = referee.StallClock(250, 1000.0).to_json()
        self.assertEqual(referee.StallClock.resumed(unreported, 250, 5000.0), referee.StallClock(250, 1000.0))

    def test_another_turn_a_clock_from_the_future_or_nothing_readable_starts_anew(self) -> None:
        kept = referee.StallClock(250, 1000.0, 1900.0).to_json()
        for text, turn, now in ((kept, 251, 5000.0), (kept, 250, 900.0), ("not json", 250, 5000.0), (None, 250, 5000.0),
                                ('{"turn": 250}', 250, 5000.0)):
            self.assertEqual(referee.StallClock.resumed(text, turn, now), referee.StallClock(turn, now))

    def test_a_turn_loaded_again_after_its_stall_is_given_longer(self) -> None:
        """b769 t390: the AIs' moves outlasted twice the limit, and the same save was loaded every 30 minutes."""
        stalled = referee.StallClock(390, 1000.0, 1900.0).to_json()
        once = referee.StallClock.loaded(stalled, 390, 5000.0)
        self.assertEqual(once, referee.StallClock(390, 5000.0, None, 1))
        self.assertEqual(once.backoff, referee.STALL_BACKOFF)
        twice = referee.StallClock.loaded(referee.StallClock(390, 5000.0, 6000.0, 1).to_json(), 390, 9000.0)
        self.assertEqual(twice.resumes, 2)
        capped = referee.StallClock(390, 5000.0, 6000.0, referee.STALL_RESUMES_MAX).to_json()
        self.assertEqual(referee.StallClock.loaded(capped, 390, 9000.0).resumes, referee.STALL_RESUMES_MAX)

    def test_a_turn_loaded_without_a_stall_or_another_turn_starts_at_the_limit(self) -> None:
        for text, turn in ((referee.StallClock(390, 1000.0).to_json(), 390),          # never reported: a deploy's restart
                           (referee.StallClock(389, 1000.0, 1900.0).to_json(), 390),  # the stall was another turn's
                           (None, 390)):
            self.assertEqual(referee.StallClock.loaded(text, turn, 5000.0), referee.StallClock(turn, 5000.0))
        # a referee made anew (a deploy) keeps the count
        kept = referee.StallClock(390, 5000.0, None, 2).to_json()
        self.assertEqual(referee.StallClock.resumed(kept, 390, 6000.0).resumes, 2)

    def test_the_clock_is_kept_in_the_referees_data_directory(self) -> None:
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"CIV2BOT_DATA": folder}):
            referee._keep_stall_clock(referee.StallClock(77, 10.0, 20.0))
            self.assertEqual(referee._kept_stall_clock(77, 30.0), referee.StallClock(77, 10.0, 20.0))
            self.assertEqual(referee._kept_stall_clock(78, 30.0), referee.StallClock(78, 30.0))



class ScoreKeeperTest(unittest.TestCase):
    """The referee's record of every civilization's score: every SCORE_EVERY turns and once at the close."""

    def seat(self, *answers: object) -> Any:
        replies = list(answers)

        def score() -> object:
            a = replies.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        return SimpleNamespace(client=SimpleNamespace(score=score))

    def test_a_reading_is_due_every_ten_turns_and_once_at_the_close(self) -> None:
        from civ2bot.client import CivScore, ScoreBoard
        from civ2bot.logs import Memory, captured
        board = ScoreBoard(120, False, (CivScore(1, 50, 50, 0, 0, 0, 0, 0, 0, False),))
        p = self.seat(referee.Civ2Error("busy"), board, board, board)
        keeper = referee.ScoreKeeper([p])
        with mock.patch.object(referee, "seat_people", lambda q: (1, "Romans")), captured() as logs:
            keeper.turn(119)
            self.assertIsNone(keeper.due)
            keeper.turn(120)
            self.assertFalse(keeper.read(p))                   # the game busy: asked again
            self.assertTrue(keeper.read(p) and keeper.due is None)
            self.assertTrue(keeper.read(p, final=True) and keeper.read(p, final=True))   # the close: once
        read = [r for r in logs.records if r.about(referee.RefereeTopic.SCORE)]
        self.assertEqual([(r.data["final"], r.data["seats"]) for r in read if "final" in r.data],
                         [(False, [1]), (True, [1])])
        self.assertIsInstance(logs, Memory)

    def test_a_landed_ship_is_kept_for_the_games_end(self) -> None:
        """b001 t306: the Germans' ship landed and the boxes of the host's quit stood two hours - a landing read
        shortens the referee's wait on a hosting that will never move."""
        from civ2bot.client import CivScore, ScoreBoard
        flying = ScoreBoard(305, False, (CivScore(3, 716, 600, 0, 0, 0, 0, 0, 0, False),))
        landed = ScoreBoard(306, False, (CivScore(3, 717, 600, 0, 0, 0, 0, 0, 0, True),))
        p = self.seat(flying, landed)
        keeper = referee.ScoreKeeper([p])
        with mock.patch.object(referee, "seat_people", lambda q: (3, "Germans")):
            self.assertTrue(keeper.read(p) and not keeper.landed)
            self.assertTrue(keeper.read(p) and keeper.landed)

    def test_a_refusal_or_an_old_bot_server_ends_the_readings(self) -> None:
        from civ2bot.client import ScoreRefused
        for answer in (ScoreRefused("no"), None):
            p = self.seat(answer)
            keeper = referee.ScoreKeeper([p])
            self.assertTrue(keeper.read(p))
            self.assertTrue(keeper.off and keeper.read(p))     # not asked again (the stand-in has no more replies)


if __name__ == "__main__":
    unittest.main()


class RefereeLogTest(unittest.TestCase):
    """The referee writes its word as records (stream REFEREE), and the supervisor reads them from the log store."""

    def test_a_save_is_a_record_with_its_file_and_turn(self) -> None:
        from types import SimpleNamespace
        from civ2bot import logs
        host = SimpleNamespace(save_game=lambda filename: None)
        with logs.captured() as got:
            logs.set_turn(120)
            self.assertIsNone(referee._save(host, "auto-t120", multiplayer=True))  # type: ignore[arg-type]
        saves = [r for r in got.records if r.about(referee.RefereeTopic.SAVE)]
        self.assertEqual([(r.stream, r.data["filename"], r.data["turn"]) for r in saves],
                         [(logs.Stream.REFEREE, "auto-t120.net", 120)])

    def test_the_supervisor_reads_saves_stalls_and_rejoins_from_the_store(self) -> None:
        import importlib.util
        import tempfile
        import time
        from pathlib import Path
        from unittest import mock
        from civ2bot import logs
        from civ2bot.dev import logstore
        spec = importlib.util.spec_from_file_location("arena_tool", Path(__file__).parents[2] / "tools" / "arena.py")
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


class StartSaveTest(unittest.TestCase):
    """A new one-seat world's start: the game's first notice (INIT) answered by the referee and the start saved
    before the bot takes over (w005-w010 missed it with the notice left for the bot); any other dialog is the bot's."""

    def host(self, section: str | None) -> Any:
        """A host showing `section` until it is answered, then nothing."""
        dialog = SimpleNamespace(section=section, buttons=["OK"]) if section else None
        host = mock.Mock()
        host.dialog.side_effect = lambda: None if host.answer.called else dialog
        return host

    def test_the_first_notice_answered_then_saved(self) -> None:
        host = self.host(referee.Section.INIT)
        self.assertIsNone(referee._start_save(host, 0))
        host.answer.assert_called_once_with(button="OK")
        host.save_game.assert_called_once_with("auto-t000.sav")

    def test_another_dialog_is_left_alone(self) -> None:
        host = self.host("FOUNDED")
        host.save_game.side_effect = referee.Civ2Error("the game is waiting for a decision")
        self.assertIsNotNone(referee._start_save(host, 0))
        host.answer.assert_not_called()

    def test_the_bot_answering_first_is_no_save(self) -> None:
        host = self.host(referee.Section.INIT)
        host.answer.side_effect = referee.Civ2Error("no dialog to answer")
        self.assertIsNotNone(referee._start_save(host, 0))
        host.save_game.assert_not_called()

    def test_the_historians_first_report_answered_too(self) -> None:
        host = self.host(referee.Section.INIT)
        host.dialog.side_effect = [SimpleNamespace(section=s, buttons=["OK"]) if s else None
                                   for s in (referee.Section.INIT, referee.Section.INIT, referee.Section.HISTORY, None)]
        self.assertIsNone(referee._start_save(host, 0))
        self.assertEqual(host.answer.call_count, 2)
        host.save_game.assert_called_once_with("auto-t000.sav")

    def test_the_save_tried_again_while_the_first_turn_is_set_up(self) -> None:
        host = self.host(referee.Section.INIT)
        host.save_game.side_effect = [referee.Civ2Error("no such menu item"), None]
        with mock.patch.object(referee.time, "sleep"):
            self.assertIsNone(referee._start_save(host, 0))
        self.assertEqual(host.save_game.call_count, 2)


class HostWaitTest(unittest.TestCase):
    def test_seats_back_in_the_main_menu_do_not_hold_the_end(self) -> None:
        # b007 t571: three seats in the Host Quit Sequence box, two at the main menu after their closing screens
        seats = [(True, "host"), (False, None), (True, "client"), (False, None), (True, "client")]
        self.assertTrue(referee.all_wait_on_host(seats))

    def test_a_seat_in_the_game_and_not_in_the_box_holds_it(self) -> None:
        self.assertFalse(referee.all_wait_on_host([(True, "host"), (True, None), (False, None)]))

    def test_no_seat_in_the_game_is_no_wait(self) -> None:
        self.assertFalse(referee.all_wait_on_host([(False, None), (False, None)]))
        self.assertFalse(referee.all_wait_on_host([]))

    def test_with_no_bot_left_on_any_seat_nobody_takes_the_hosting(self) -> None:
        # b029 at A.D. 2020: every bot gone after the game's end, the referee's and the status server's connections left
        self.assertTrue(referee.no_bot_left([(2, True), (1, False), (2, True)]))
        self.assertFalse(referee.no_bot_left([(2, True), (3, True), (1, False)]))   # seat 2's bot still there
        self.assertFalse(referee.no_bot_left([(2, True), (None, False)]))           # a shim that does not say
        self.assertFalse(referee.no_bot_left([]))
