import unittest
from types import SimpleNamespace

from civ2bot.client import DialogTimeout, StaleDialog
from civ2bot.lobby import GameSetup, Lobby
from civ2bot.words import Section


class _Game:
    """Retire is offered; its question is slow the first time (the wait for REALLYRETIRE times out), and stands at
    the next look."""
    def __init__(self) -> None:
        self.waits = 0
        self.asked = False
        self.answered: list[object] = []

    def dialog(self) -> object:
        return SimpleNamespace(section="REALLYRETIRE", buttons=(), options=("No", "Yes")) if self.asked else None

    def can(self, label: str) -> bool:
        return label == "Retire"

    def do(self, label: str) -> None:
        pass

    def _wait_dialog(self, section: str, timeout: float = 5.0) -> object:
        self.waits += 1
        self.asked = True                           # it comes after all - too late for the wait
        raise DialogTimeout(f"timed out waiting for dialog {section!r}")

    def answer(self, **kw: object) -> None:
        self.answered.append(kw)
        self.asked = False


class StartOverTest(unittest.TestCase):
    def test_a_slow_retire_question_is_answered_at_the_next_look(self):
        """b258's referee died on "timed out waiting for dialog 'REALLYRETIRE'" at its second world: the bounded loop
        goes round and answers the question it then finds."""
        game = _Game()
        lobby = Lobby(game)  # type: ignore[arg-type]
        lobby._score_screens = lambda timeout: None  # type: ignore[method-assign,assignment,return-value]
        made: list[object] = []
        lobby.new_game = lambda setup, timeout: made.append(setup)  # type: ignore[method-assign,assignment,return-value,func-returns-value]
        lobby.start_over()
        self.assertEqual(game.waits, 1)
        self.assertEqual(game.answered, [{"option": "Yes"}])
        self.assertEqual(len(made), 1)

    def test_a_question_closed_under_the_click_is_answered_at_the_next_look(self):
        """b306's referee died on "the window is no longer on screen" retiring its third world."""
        lobby = Lobby(_Game())  # type: ignore[arg-type]
        tries: list[int] = []

        def retire() -> None:
            tries.append(1)
            if len(tries) == 1:
                raise StaleDialog("the window is no longer on screen")
        lobby.retire = retire  # type: ignore[method-assign]
        made: list[object] = []
        lobby.new_game = lambda setup, timeout: made.append(setup)  # type: ignore[method-assign,assignment,return-value,func-returns-value]
        lobby.start_over()
        self.assertEqual(len(tries), 2)
        self.assertEqual(len(made), 1)


class _Setup:
    """One setup question that closes between the look and the first answer; the second look finds it again, and
    after its answer the map is shown."""
    def __init__(self) -> None:
        self.tries = 0
        self.done = False

    def dialog(self) -> object:
        return None if self.done else SimpleNamespace(section=Section.DIFFICULTY, title="", buttons=("OK",),
                                                      options=("Chieftain", "Prince"))

    def window(self, name: str) -> object:
        return object() if self.done else None

    def answer(self, **kw: object) -> None:
        self.tries += 1
        if self.tries == 1:
            raise StaleDialog("no dialog to answer")
        self.done = True

    def wait_dialog_gone(self, section: str | None = None) -> None:
        pass


class RunSetupTest(unittest.TestCase):
    def test_a_question_gone_before_its_answer_is_looked_at_again(self):
        """b282's referee died on "no dialog to answer" in the setup of its second world: the loop looks again."""
        game = _Setup()
        Lobby(game)._run_setup(GameSetup(), timeout=5)  # type: ignore[arg-type]
        self.assertEqual(game.tries, 2)
        self.assertTrue(game.done)


if __name__ == "__main__":
    unittest.main()


class _Starting:
    """A world that runs from the first look, its first notice standing for the first `init_looks` looks."""
    def __init__(self, init_looks: int, turn: int = 1) -> None:
        self.looks, self.init_looks = 0, init_looks
        self.lobby = SimpleNamespace(in_game=lambda: True)
        self.world = SimpleNamespace(clock=lambda: SimpleNamespace(turn=turn))

    def dialog(self) -> object:
        self.looks += 1
        return SimpleNamespace(section=Section.INIT) if self.looks <= self.init_looks else None


class WaitForGameTest(unittest.TestCase):
    """b354, b378: the bot took over a world the referee was retiring (too few civilizations), played its first turn
    into the Retire, and the match ended at turn 1. A new world is taken over only while its first notice stands."""

    def setUp(self) -> None:
        from civ2bot import run
        self.run = run
        self.saved = run.INIT_CALM, run.START_CALM, run.time.sleep
        run.INIT_CALM, run.START_CALM = 0.0, 0.3
        run.time.sleep = lambda s: None  # type: ignore[assignment]

    def tearDown(self) -> None:
        self.run.INIT_CALM, self.run.START_CALM, self.run.time.sleep = self.saved

    def test_taken_over_while_the_first_notice_stands(self) -> None:
        import time
        t0 = time.time()
        self.run.wait_for_game(_Starting(init_looks=1000), timeout=5)  # type: ignore[arg-type]
        self.assertLess(time.time() - t0, 0.25)

    def test_a_first_turn_without_it_waits_longer(self) -> None:
        import time
        t0 = time.time()
        self.run.wait_for_game(_Starting(init_looks=0), timeout=5)  # type: ignore[arg-type]
        self.assertGreaterEqual(time.time() - t0, 0.3)

    def test_a_later_turn_is_taken_at_once(self) -> None:
        import time
        t0 = time.time()
        self.run.wait_for_game(_Starting(init_looks=0, turn=40), timeout=5)  # type: ignore[arg-type]
        self.assertLess(time.time() - t0, 0.25)


class InGameUnnamedTest(unittest.TestCase):
    def test_another_peoples_advance_reported_is_a_running_game(self):
        # b844 t323: a bot started again with "Vikings acquire Feudalism from the Romans!" up took it for a game start
        from civ2bot.lobby import _in_game_unnamed
        from civ2bot.player import Dialog
        from civ2bot.dev.rules_fixture import RULES
        player = SimpleNamespace(rulebook=RULES)
        report = Dialog("?", "", ["Sioux acquire Mass Production from the Chinese! (Mass Transit)"], [], 0, [], ["OK"])
        start = Dialog("?", "", ["Select your tribe"], [], 0, [], ["OK"])
        self.assertTrue(_in_game_unnamed(report, player))   # type: ignore[arg-type]
        self.assertFalse(_in_game_unnamed(start, player))   # type: ignore[arg-type]


class MoveOrderTest(unittest.TestCase):
    PROFILE = ("Game: simtest (Closed Game)", "Host: hostbot", "Basic Game (3980 B.C.)", "Chieftan (Simultaneous)",
               "Map Size: 40 x 50", "Normal Production / Normal Moves", "Barbarians: Restless Tribes",
               "Timer: Unlimited", "Civilizations: 3 (Humans: 2)")      # Game Profile in a simultaneous game

    def test_the_profile_names_the_move_order_beside_the_difficulty(self) -> None:
        from civ2bot.lobby import GameListing, MoveOrder, move_order_in
        self.assertIs(move_order_in(self.PROFILE), MoveOrder.SIMULTANEOUS)
        self.assertIs(move_order_in(("Game: x (Closed Game)", "King (Turn Based)")), MoveOrder.TURN_BASED)
        self.assertIsNone(move_order_in(("Game: x (Closed Game)", "Civilizations: 3 (Humans: 2)")))
        self.assertIs(GameListing("simtest", self.PROFILE).move_order, MoveOrder.SIMULTANEOUS)

    def test_game_profile_is_read_from_the_menu_and_closed(self) -> None:
        from civ2bot.lobby import MoveOrder
        from civ2bot.plans import PlanRejected
        done: list[object] = []
        game = SimpleNamespace(
            can=lambda label: label == "Game Profile", do=done.append,
            _wait_dialog=lambda section, timeout=5.0: SimpleNamespace(section=section, text=list(self.PROFILE),
                                                                      buttons=["OK"]),
            answer=lambda **kw: done.append(kw), wait_dialog_gone=lambda section=None, timeout=0.5: True)
        profile = Lobby(game).game_profile()  # type: ignore[arg-type]
        self.assertIs(profile.move_order, MoveOrder.SIMULTANEOUS)
        self.assertEqual(profile.lines, self.PROFILE)
        self.assertEqual(done, ["Game Profile", {"button": "OK"}])
        game.can = lambda label: False
        with self.assertRaises(PlanRejected):
            Lobby(game).game_profile()  # type: ignore[arg-type]
