import io
import json
import socket
import tempfile
import time
import unittest
from pathlib import Path

from civ2bot import heartbeat
from civ2bot.heartbeat import BotStuck, Heartbeat, Watchdog


class HeartbeatTest(unittest.TestCase):
    def test_a_call_that_does_not_come_back_is_stuck(self) -> None:
        hb = Heartbeat()
        hb.on_call("WAIT")
        now = time.time()
        self.assertIsNone(hb.stuck(now + 5))
        self.assertIn("WAIT", hb.stuck(now + heartbeat.CALL_STUCK + 1) or "")
        hb.on_call(None)
        self.assertIsNone(hb.stuck(now + heartbeat.CALL_STUCK + 1))

    def test_our_move_going_nowhere_is_stuck_and_waiting_on_others_is_not(self) -> None:
        hb = Heartbeat()
        hb.observe(turn=40, ours=True, changes=7)
        late = time.time() + heartbeat.PROGRESS_STUCK + 1
        self.assertIn("our move", hb.stuck(late) or "")
        hb.observe(turn=40, ours=True, changes=8)          # the game changed: progress
        self.assertIsNone(hb.stuck(time.time() + 5))
        hb.observe(turn=40, ours=False, changes=8)         # another's move: waiting is no fault
        self.assertIsNone(hb.stuck(late + heartbeat.PROGRESS_STUCK))

    def test_the_heartbeat_is_written_for_the_runner(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "heartbeat.json"
            hb = Heartbeat(path)
            hb.note("governing Babylon")
            hb.observe(turn=12, ours=True, changes=3)
            state = json.loads(path.read_text())
            self.assertEqual((state["turn"], state["ours"], state["doing"]), (12, True, "governing Babylon"))


class WatchdogTest(unittest.TestCase):
    def test_a_stuck_bot_is_interrupted_even_in_a_blocked_call(self) -> None:
        saved = heartbeat.CALL_STUCK, heartbeat.LOOK_EVERY
        heartbeat.CALL_STUCK, heartbeat.LOOK_EVERY = 0.3, 0.1
        hb = Heartbeat()
        dog = Watchdog(hb)
        dog.start()
        a, b = socket.socketpair()
        try:
            hb.on_call("READ")
            with self.assertRaises(BotStuck) as caught:
                a.recv(1)                                   # blocks: nothing is ever sent
            self.assertIn("READ", caught.exception.reason)
        finally:
            dog.stop()
            a.close()
            b.close()
            heartbeat.CALL_STUCK, heartbeat.LOOK_EVERY = saved

    def test_a_stall_is_told_once_before_its_interruptions(self) -> None:
        """ON_STUCK hears the stall first (the runner writes the stacks there: b853 s2 t346-348 left none), once
        until the bot is well again, however many interruptions it takes."""
        saved = heartbeat.PROGRESS_STUCK, heartbeat.LOOK_EVERY, heartbeat.NEXT_STEP, heartbeat.ON_STUCK
        told: list[str] = []
        heartbeat.PROGRESS_STUCK, heartbeat.LOOK_EVERY, heartbeat.NEXT_STEP = 0.3, 0.05, 0.2
        heartbeat.ON_STUCK = told.append
        hb = Heartbeat()
        dog = Watchdog(hb)
        dog.start()
        try:
            hb.observe(turn=40, ours=True, changes=7)
            stuck = 0
            deadline = time.time() + 5
            while stuck < 2 and time.time() < deadline:
                try:
                    time.sleep(0.05)
                except BotStuck:
                    stuck += 1
            self.assertEqual(stuck, 2)
            self.assertEqual(len(told), 1)
            self.assertIn("our move", told[0])
        finally:
            dog.stop()
            (heartbeat.PROGRESS_STUCK, heartbeat.LOOK_EVERY, heartbeat.NEXT_STEP, heartbeat.ON_STUCK) = saved


if __name__ == "__main__":
    unittest.main()


class LastWordTest(unittest.TestCase):
    """The heartbeat's last word tells a bot that played its game out ("done") from one that gave up ("gave up"): the
    supervisor starts the second again. b109's host bot gave up on a memory of an older shape and, its heartbeat
    saying "done", was taken for one that had played to the end - the match stood an hour."""

    def bot(self, folder: str, clock_turns: list[int]):
        import os
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot.botkit import BotBase, BotTopic
        from civ2bot.client import Civ2Error
        turns = iter(clock_turns)
        client = SimpleNamespace(ping=lambda: (_ for _ in ()).throw(Civ2Error("no game")), on_call=None,
                                 changes=lambda: 0)
        player = SimpleNamespace(client=client, world=SimpleNamespace(clock=lambda: SimpleNamespace(turn=next(turns))),
                                 turn=SimpleNamespace(wait=lambda timeout: None))
        with mock.patch.dict(os.environ, {"CIV2BOT_DATA": folder}):
            bot = BotBase(player, "t", BotTopic)  # type: ignore[arg-type]
        return bot

    def test_a_bot_that_gives_up_says_so(self) -> None:
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, [5] * 100)
            bot.act = mock.Mock(side_effect=RuntimeError("a bug that does not go away"))  # type: ignore[method-assign]
            with mock.patch("civ2bot.botkit.time.sleep"), mock.patch("civ2bot.botkit.situation_of"), \
                    self.assertRaises(RuntimeError):
                bot.play(until_turn=10)
            self.assertEqual(json.loads((Path(folder) / "heartbeat.json").read_text())["doing"], "gave up")

    def test_a_bot_that_plays_its_game_out_is_done(self) -> None:
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, [10] * 5)
            with mock.patch("civ2bot.botkit.situation_of"):
                bot.play(until_turn=10)
            self.assertEqual(json.loads((Path(folder) / "heartbeat.json").read_text())["doing"], "done")


class AwaitOurMoveTest(unittest.TestCase):
    """A network seat's turn start waits for the game to give it its move before ordering units (b821 s2): no unit up
    and no End of Turn prompt on the status panel."""

    def bot(self, folder: str, looks: list[str], prompt: list[bool] | None = None):
        import os
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot.botkit import BotBase, BotTopic
        from civ2bot.turn import Attention
        from civ2bot.words import Line
        seen = iter(Attention(a) for a in looks)
        shown = iter(prompt or [])

        def window(kind: str) -> object:
            texts = ["Viewing Pieces"] + ([Line.END_OF_TURN, " (Press ENTER)"] if next(shown, True) else [])
            return SimpleNamespace(texts=[{"text": t} for t in texts])
        client = SimpleNamespace(on_call=None, changes=lambda: 0)
        player = SimpleNamespace(client=client, turn=SimpleNamespace(attention=lambda: next(seen)), window=window)
        with mock.patch.dict(os.environ, {"CIV2BOT_DATA": folder}):
            bot = BotBase(player, "t", BotTopic)  # type: ignore[arg-type]
        bot.network_game = True
        bot.answer_pending = mock.Mock()  # type: ignore[method-assign]
        return bot

    def test_no_unit_up_and_no_prompt_is_waited_out(self) -> None:
        """b821 s2 t310: the others' move (no unit, "Viewing Pieces" alone), then the turn ours before the notice."""
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, ["waiting", "end of turn", "decision", "unit"], [False, False])
            with mock.patch("civ2bot.botkit.time.sleep"):
                self.assertEqual(bot.await_our_move(), "given")
            bot.answer_pending.assert_called_once()  # type: ignore[attr-defined]
            bot = self.bot(folder, ["waiting", "end of turn"], [False, True])
            with mock.patch("civ2bot.botkit.time.sleep"):
                self.assertEqual(bot.await_our_move(), "given")      # the prompt shown: our move, none to move

    def test_the_prompt_or_a_unit_up_waits_for_nothing(self) -> None:
        """b827: the prompt in our move with a unit spent and its orders none was waited on for 45 s, eight times."""
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.bot(folder, ["end of turn"], [True]).await_our_move(), "moving")
            self.assertEqual(self.bot(folder, ["unit"]).await_our_move(), "moving")
            single = self.bot(folder, [])
            single.network_game = False
            self.assertEqual(single.await_our_move(), "single")

    def test_the_turn_notice_up_is_still_before_our_move(self) -> None:
        """b839 t170: Ur's world read under the standing OURTURNTOMOVE notice - its cities not yet gone through."""
        from types import SimpleNamespace
        from civ2bot.words import Section
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, ["decision", "decision", "unit"])
            bot.p.dialog = lambda: SimpleNamespace(section=Section.OURTURNTOMOVE)  # type: ignore[attr-defined]
            self.assertTrue(bot.waiting_for_move())
            bot.p.dialog = lambda: SimpleNamespace(section=Section.CARACONFIRM)  # type: ignore[attr-defined]
            self.assertFalse(bot.waiting_for_move())
            self.assertFalse(bot.waiting_for_move())                  # a unit up: our move

    def _word(self, bot, section: str = "OURTURNTOMOVE") -> None:
        from types import SimpleNamespace
        from civ2bot.events import OurTurn
        bot._note_last_word(SimpleNamespace(event=OurTurn(section, "Emperor Caesar", "Caesar")))

    def test_the_turn_starts_once_a_unit_stays_up_past_the_city_pass(self) -> None:
        """Pass 686 (duel.sav hosted): after the word the game goes through our cities, a unit seen up between two
        reports. The turn starts when a unit stays up CITY_PASS_QUIET with no new report; the reports are answered."""
        import itertools
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            clock = itertools.count(0.0, 0.5)
            with mock.patch("civ2bot.botkit.time.monotonic", side_effect=lambda: next(clock)), \
                    mock.patch("civ2bot.botkit.time.sleep"):
                bot = self.bot(folder, ["unit", "decision", "waiting", "unit", "decision"] + ["unit"] * 12)
                self.assertEqual(bot.await_city_pass(), "none")          # no word answered: nothing to wait for
                self._word(bot)
                self.assertTrue(bot.waiting_for_move())                  # word answered, pass not seen through
                self.assertEqual(bot.await_city_pass(), "through")
                self.assertEqual(bot.answer_pending.call_count, 2)       # type: ignore[attr-defined]
                self.assertFalse(bot.waiting_for_move())                 # a unit up after the pass: our move
                self.assertEqual(bot.await_city_pass(), "none")          # once per word

    def test_city_plans_wait_for_the_move_and_the_city_pass(self) -> None:
        """L132 (b081 s2): the cities were governed before the word, and the game's pass through them rearranged a
        city under a plan half done. The turn's city plans wait for the move and for the pass after it."""
        import itertools
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            clock = itertools.count(0.0, 0.5)
            with mock.patch("civ2bot.botkit.time.monotonic", side_effect=lambda: next(clock)), \
                    mock.patch("civ2bot.botkit.time.sleep"):
                # before the move: End of Turn with no prompt, then the word, a unit up, a report, a unit staying up
                bot = self.bot(folder, ["end of turn", "waiting", "decision", "unit", "decision"] + ["unit"] * 12,
                               [False, False])
                bot.answer_pending.side_effect = lambda: self._word(bot)  # type: ignore[attr-defined]
                self.assertTrue(bot.await_turn_begun())
                self.assertTrue(bot.city_pass_through)
                self.assertFalse(bot.await_turn_begun())                # our move: nothing to wait for
                single = self.bot(folder, [])
                single.network_game = False
                self.assertFalse(single.await_turn_begun())

    def test_a_city_pass_never_seen_through_ends_in_time_read_as_before_the_move(self) -> None:
        import itertools
        from unittest import mock
        from civ2bot import botkit
        with tempfile.TemporaryDirectory() as folder:
            clock = itertools.count(0.0, 1.0)
            with mock.patch("civ2bot.botkit.time.monotonic", side_effect=lambda: next(clock)), \
                    mock.patch("civ2bot.botkit.time.sleep"):
                bot = self.bot(folder, ["waiting", "unit"] * int(botkit.CITY_PASS_WAIT))
                self._word(bot)
                self.assertEqual(bot.await_city_pass(), "timeout")
                bot.move_word_at = next(clock)                          # still within OUR_MOVE_WAIT of the word
                self.assertTrue(bot.waiting_for_move())                 # the safe side: a box kept a turn longer
                window = self.bot(folder, ["window"])
                self._word(window)
                self.assertEqual(window.await_city_pass(), "interrupted")   # the loop's to handle, asked again later
                self.assertFalse(window.city_pass_through)

    def test_a_hosted_game_with_one_human_and_the_casualty_word(self) -> None:
        """b1232: one human seat, hosted - `network_game` False, the word shown all the same (CASUALTY with units
        lost). The word by its event: CASUALTY / CASUALTIES up are before our move as OURTURNTOMOVE is."""
        from types import SimpleNamespace
        from civ2bot.words import Section
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, ["decision", "decision"])
            bot.network_game = False
            self.assertEqual(bot.await_our_move(), "single")
            self._word(bot, "CASUALTY")
            self.assertTrue(bot.move_word_seen)
            bot.move_word_at = None                                      # the next move, its word up again
            for section in (Section.CASUALTY, Section.CASUALTIES):
                bot.p.dialog = lambda section=section: SimpleNamespace(section=section)  # type: ignore[attr-defined]
                self.assertTrue(bot.waiting_for_move())

    def test_menu_reads_wait_for_the_move_only_after_its_word(self) -> None:
        """b839 s1 t168: the Foreign Minister read 0.2-6 s after OURTURNTOMOVE was answered timed out - the game going
        through our cities. After the word a menu read waits for the move; before it (the others moving) it does not,
        nor once the turn is ended."""
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot.events import OurTurn
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, ["waiting", "waiting", "unit"], [False, False])
            bot.await_our_move = mock.Mock(return_value="given")  # type: ignore[method-assign]
            bot.settle_for_menus()                                 # no word yet: the others' move, read at once
            bot.await_our_move.assert_not_called()
            bot._note_last_word(SimpleNamespace(event=OurTurn("OURTURNTOMOVE", "Emperor Caesar", "Caesar")))  # type: ignore[arg-type]
            self.assertIsNotNone(bot.move_word_at)
            bot.await_city_pass = mock.Mock(return_value="through")  # type: ignore[method-assign]
            bot.settle_for_menus()                                 # the word answered: the city pass waited for
            bot.await_city_pass.assert_called_once()
            bot.await_our_move.assert_not_called()
            bot.city_pass_through = True
            bot.settle_for_menus()                                 # ... then no unit, no prompt: wait for the move
            bot.await_our_move.assert_called_once()
            self.assertIn("move_word_at", bot.NOT_REMEMBERED)      # a monotonic time means nothing after a restart
            with mock.patch("civ2bot.botkit.time.monotonic", return_value=bot.move_word_at + 1000.0):
                bot.settle_for_menus()                             # a word long past: no wait
            bot.await_our_move.assert_called_once()
            single = self.bot(folder, [])
            single.network_game = False
            single.move_word_at = 0.0
            single.await_our_move = mock.Mock()  # type: ignore[method-assign]
            single.settle_for_menus()
            single.await_our_move.assert_not_called()

    def test_the_wait_is_bounded(self) -> None:
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder:
            bot = self.bot(folder, ["waiting"] * 5, [False] * 5)
            clock = iter([0.0, 1.0, 200.0])
            with mock.patch("civ2bot.botkit.time.sleep"), \
                    mock.patch("civ2bot.botkit.time.monotonic", side_effect=lambda: next(clock)):
                self.assertEqual(bot.await_our_move(), "timeout")


class FreezeTest(unittest.TestCase):
    """A paused container (tools/bulk.py pause) is no stall and no silence: at the thaw of pass 18 every seat dumped
    its stacks and one bot died in the dump (b001-bot2, 139)."""

    def test_a_look_a_minute_late_is_a_freeze(self) -> None:
        self.assertFalse(heartbeat.thawed(2.0 + 30.0, 2.0))          # a loaded machine: late by seconds
        self.assertTrue(heartbeat.thawed(14 * 3600.0, 2.0))

    def test_the_thaw_restarts_the_stall_clocks(self) -> None:
        hb = Heartbeat()
        hb.observe(turn=40, ours=True, changes=7)
        hb.on_call("READ")
        hb.progress_at = hb.call_since = time.time() - 3600
        self.assertIsNotNone(hb.stuck())
        hb.thaw()
        self.assertIsNone(hb.stuck())

    def test_the_silence_watch_dumps_after_silence_but_not_after_a_freeze(self) -> None:
        from civ2bot import run
        now = [0.0]
        pulse = run.Pulse(io.StringIO(), clock=lambda: now[0])
        pulse.watching = True

        def look_after(seconds: float) -> bool:
            now[0] += seconds
            return pulse.look()

        looks = int(run.SILENT_DUMP // run.SILENT_LOOK)
        self.assertEqual([look_after(run.SILENT_LOOK) for _ in range(looks)], [False] * (looks - 1) + [True])
        self.assertFalse(look_after(run.SILENT_DUMP + 3600))             # frozen past the limit: the silence anew
        self.assertFalse(look_after(run.SILENT_LOOK))
        pulse.alive()
        self.assertFalse(any(look_after(run.SILENT_LOOK) for _ in range(looks - 1)))
        pulse.watching = False
        self.assertFalse(look_after(run.SILENT_DUMP))                    # not watching: no silence counted
