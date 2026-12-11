import unittest
from typing import TYPE_CHECKING
from unittest import mock

from civ2bot.screen import Gesture, Layer, LayerKind, Screen, State

if TYPE_CHECKING:
    from civ2bot.player import Player

MAP = Layer(LayerKind.MAP, 1, "", (0, 45, 1018, 915))
STATUS = Layer(LayerKind.STATUS, 2, "", (1018, 193, 262, 771))
WORLD = Layer(LayerKind.WORLD, 3, "", (1018, 45, 262, 147))
PANELS = (MAP, STATUS, WORLD)


def layer(kind: LayerKind, covered: bool = False, title: str = "") -> Layer:
    return Layer(kind, 100 + len(title), title, (320, 242, 640, 479), covered)


class ScreenTest(unittest.TestCase):
    def test_only_the_map_the_turn_decides(self) -> None:
        self.assertIs(Screen(PANELS, unit_waiting=True).state, State.UNIT)
        self.assertIs(Screen(PANELS, end_of_turn=True).state, State.END_OF_TURN)
        self.assertIs(Screen(PANELS, viewing=True).state, State.VIEWING)
        self.assertIs(Screen(PANELS).state, State.WAITING)
        self.assertTrue(Screen(PANELS).allows(Gesture.MAP_CLICK) and Screen(PANELS).allows(Gesture.MENU))

    def test_a_notice_the_game_takes_down_itself_holds_everything(self) -> None:
        # "New Player Receiving Game State" on a host: no button, gone after 20 seconds without input - whatever the
        # turn shows under it (a unit up, the End of Turn prompt) is not acted on, and no gesture is let through
        for under in (Screen(PANELS, unit_waiting=True, holding=True), Screen(PANELS, end_of_turn=True, holding=True),
                      Screen((layer(LayerKind.DIALOG), *PANELS), "WAITONGAMEXMIT", holding=True)):
            self.assertIs(under.state, State.WAITING)
            self.assertFalse(any(under.allows(g) for g in Gesture))

    def test_a_windows_file_box_comes_first(self) -> None:
        s = Screen((layer(LayerKind.FILE_DIALOG), layer(LayerKind.DIALOG), *PANELS), "SAVEOK")
        self.assertIs(s.state, State.FILE_DIALOG)

    def test_a_report_over_a_dialog_is_closed_before_the_dialog_is_answered(self) -> None:
        # the score over a tutorial box
        s = Screen((layer(LayerKind.REPORT, title="CIVILIZATION SCORE"), layer(LayerKind.DIALOG), *PANELS), "HELP")
        self.assertIs(s.state, State.REPORT)
        self.assertFalse(s.allows(Gesture.ANSWER))
        s = Screen((layer(LayerKind.DIALOG), *PANELS), "PROMOTED")
        self.assertIs(s.state, State.DIALOG)
        self.assertTrue(s.allows(Gesture.ANSWER))

    def test_a_dialog_under_a_window_that_takes_no_input_is_answered(self) -> None:
        # b385: an emissary's request stood under the audience's portrait, which refused every click as disabled
        portrait = Layer(LayerKind.REPORT, 7, "FUSION", (213, 160, 640, 479), disabled=True)
        s = Screen((portrait, layer(LayerKind.DIALOG), *PANELS), "PLEASECITIES")
        self.assertIs(s.state, State.DIALOG)
        self.assertTrue(s.allows(Gesture.ANSWER))

    def test_a_dialog_under_the_map_still_holds_the_game(self) -> None:
        # PROMOTED came a moment after a battle; a click on the map brought the map forward over it
        s = Screen((*PANELS[:1], layer(LayerKind.DIALOG, covered=True), *PANELS[1:]), "PROMOTED")
        self.assertIs(s.state, State.DIALOG)
        self.assertFalse(s.allows(Gesture.MAP_CLICK))

    def test_a_spaceship_report_buried_under_the_map(self) -> None:
        # ge2 t105: the game waited half an hour on a report the map had been clicked over
        report = layer(LayerKind.PICTURE, covered=True, title="R.S.S. Caesar (Roman)")
        s = Screen((MAP, STATUS, WORLD, report), unit_waiting=True)
        self.assertIs(s.state, State.REPORT)
        self.assertEqual(s.buried, (report,))
        self.assertFalse(s.allows(Gesture.MAP_CLICK) or s.allows(Gesture.MENU))
        self.assertEqual(s.to_clear(), (report,))

    def test_the_city_window_and_the_talks_hold_nobody(self) -> None:
        s = Screen((layer(LayerKind.CITY), *PANELS))
        self.assertIs(s.state, State.CITY)
        self.assertTrue(s.allows(Gesture.MAP_CLICK))    # the caller closes it when it needs the map
        self.assertIs(Screen((layer(LayerKind.CHAT), *PANELS)).state, State.CHAT)
        self.assertIs(Screen((layer(LayerKind.PARLEY), *PANELS)).state, State.PARLEY)
        # the city window over a dialog: the dialog is answered first
        self.assertIs(Screen((layer(LayerKind.CITY), layer(LayerKind.DIALOG), *PANELS), "CITYMODAL1").state,
                      State.DIALOG)


class OverDialogTest(unittest.TestCase):
    def test_a_report_over_the_question_goes_before_the_answer(self) -> None:
        # b777 s1 t361: the Wonders of the World opened over a caravan's question, answered every 10 s for 20 minutes
        wonders, chat = layer(LayerKind.REPORT, title="WONDERS OF THE ANCIENT WORLD"), layer(LayerKind.CHAT, title="c")
        s = Screen((chat, wonders, layer(LayerKind.DIALOG), *PANELS), "CARAVANMENU")
        self.assertEqual(s.over_dialog(), (chat, wonders))           # the topmost first

    def test_nothing_over_a_dialog_on_top(self) -> None:
        # the production list's advisors' boxes, and the city window, lie under it
        s = Screen((layer(LayerKind.DIALOG), layer(LayerKind.REPORT, title="Domestic Advisor"),
                    layer(LayerKind.CITY), *PANELS), "PRODUCTION")
        self.assertEqual(s.over_dialog(), ())
        self.assertEqual(Screen((layer(LayerKind.REPORT), *PANELS)).over_dialog(), ())    # no dialog: nothing

    def test_the_city_window_stays_for_the_question_about_it(self) -> None:
        city = layer(LayerKind.CITY)
        s = Screen((city, layer(LayerKind.DIALOG), *PANELS), "CITYMODAL1")
        self.assertEqual(s.over_dialog(keep_city=True), ())
        self.assertEqual(s.over_dialog(), (city,))

    def test_a_window_that_takes_no_input_stays(self) -> None:
        # b385: the audience's portrait under an emissary's request it owns
        portrait = Layer(LayerKind.REPORT, 7, "FUSION", (213, 160, 640, 479), disabled=True)
        self.assertEqual(Screen((portrait, layer(LayerKind.DIALOG), *PANELS), "PLEASECITIES").over_dialog(), ())

    def test_a_file_box_goes_first(self) -> None:
        box = layer(LayerKind.FILE_DIALOG, title="Save Game As")
        self.assertEqual(Screen((box, layer(LayerKind.DIALOG), *PANELS), "SAVEOK").over_dialog(), (box,))


def _win(hwnd: int, parent: int, cls: str = "MSWindowClass", title: str = "") -> dict[str, object]:
    return {"hwnd": hwnd, "parent": parent, "class": cls, "rect": (0, 0, 10, 10), "title": title}


MAIN = 0x5300b6
#: the window list's order as the game gives it (senior.sav): its popups (dialogs, reports) first, the topmost
#: first, then the main window, then the main window's own (city window, map, panels)
_BELOW = [_win(MAIN, 0), _win(0x9400d2, MAIN), _win(0x9000c8, MAIN), _win(0x1150084, MAIN), _win(0x180008a, MAIN)]


class LiesOverTest(unittest.TestCase):
    def test_a_dialog_on_top_needs_no_second_look(self) -> None:
        from civ2bot.player import _lies_over
        dialog, button = _win(0x2c00f2, MAIN, title="What shall we build in Cordoba"), _win(0x2c0100, 0x2c00f2, "MSControlClass")
        advisors = [_win(0x220104, MAIN, title="Domestic Advisor"), _win(0x290052, MAIN, title="Military Advisor")]
        self.assertFalse(_lies_over([dialog, button, *advisors, *_BELOW], [0x2c0100]))  # type: ignore[list-item]

    def test_a_report_listed_before_the_dialog_lies_over_it(self) -> None:
        from civ2bot.player import _lies_over
        report, dialog = _win(0x330010, MAIN), _win(0x2c00f2, MAIN, title="Foreign Minister")
        button = _win(0x2c0100, 0x2c00f2, "MSControlClass")
        self.assertTrue(_lies_over([report, dialog, button, *_BELOW], [0x2c0100]))  # type: ignore[list-item]

    def test_a_dialog_its_window_owns_is_not_under_it(self) -> None:
        from civ2bot.player import _lies_over
        portrait = _win(0x330010, MAIN)
        dialog, button = _win(0x2c00f2, 0x330010), _win(0x2c0100, 0x2c00f2, "MSControlClass")
        self.assertFalse(_lies_over([portrait, dialog, button, *_BELOW], [0x2c0100]))  # type: ignore[list-item]

    def test_a_windows_file_box_anywhere(self) -> None:
        from civ2bot.player import _lies_over
        dialog, button = _win(0x2c00f2, MAIN), _win(0x2c0100, 0x2c00f2, "MSControlClass")
        box = _win(0x770001, 0, "#32770", "Save Game As")
        self.assertTrue(_lies_over([dialog, button, *_BELOW, box], [0x2c0100]))  # type: ignore[list-item]


class _Client:
    def __init__(self) -> None:
        self.commands: list[int] = []

    def command(self, ident: int) -> None:
        self.commands.append(ident)


class _MenuPlayer:
    """Just what `Player.do` reads: the screen in one look, the menu's items, and the client it sends through."""
    def __init__(self, screen: Screen) -> None:
        self._screen, self.client = screen, _Client()

    def screen(self, turn: bool = True) -> Screen:
        return self._screen

    def actions(self) -> list[object]:
        from civ2bot.player import Action
        return [Action("Kingdom", "Tax Rate", "Shift+T", 41, False)]


class MenuGuardTest(unittest.TestCase):
    def test_no_menu_command_while_a_window_the_game_waits_on_stands(self) -> None:
        # b728: the tax window (a report) open and taken for closed; Tax Rate from the menu opened a second over it
        from civ2bot.player import Player
        from civ2bot.plans import DecisionPending, ModalWindowOpen
        tax = layer(LayerKind.REPORT, title="Tax Rate")
        p = _MenuPlayer(Screen((tax, *PANELS)))
        with self.assertRaises(ModalWindowOpen) as refused:
            Player.do(p, "Tax Rate")  # type: ignore[arg-type]
        self.assertIs(refused.exception.window, tax)
        self.assertIsInstance(refused.exception, DecisionPending)    # the callers' answer-and-retry handles it
        self.assertEqual(p.client.commands, [])
        p = _MenuPlayer(Screen((layer(LayerKind.DIALOG), *PANELS), "PROMOTED"))
        with self.assertRaises(ModalWindowOpen):
            Player.do(p, "Tax Rate")  # type: ignore[arg-type]
        self.assertEqual(p.client.commands, [])

    def test_no_menu_command_under_a_notice_that_goes_by_itself(self) -> None:
        # b051 s1 t302: "New Player Receiving Game State" while seat 2 was revived - no modal window in the look, and
        # the guard read the first of none (IndexError); it is a question pending, retried, and nothing is picked
        from civ2bot.player import Player
        from civ2bot.plans import DecisionPending, ModalWindowOpen
        for screen in (Screen(PANELS, holding=True), Screen((layer(LayerKind.DIALOG), *PANELS), "WAITONGAMEXMIT",
                                                            holding=True)):
            p = _MenuPlayer(screen)
            with self.assertRaises(DecisionPending) as refused:
                Player.do(p, "Tax Rate")  # type: ignore[arg-type]
            self.assertNotIsInstance(refused.exception, ModalWindowOpen)
            self.assertEqual(p.client.commands, [])

    def test_a_menu_command_waits_once_for_the_referees_save(self) -> None:
        # b1217 s1: a one-seat game's referee saves on the player's turn; an order under its file dialog was refused
        from civ2bot.player import Player
        from civ2bot.plans import ModalWindowOpen
        save = layer(LayerKind.FILE_DIALOG, title="Select File Name For Saved Game")

        class _Saving(_MenuPlayer):
            _wait_file_dialog = Player._wait_file_dialog

            def __init__(self, looks_left: int) -> None:
                super().__init__(Screen((save, *PANELS)))
                self.looks_left = looks_left
                self._file_dialogs_waited: set[int] = set()

            def _file_dialog_hwnd(self) -> int | None:
                self.looks_left -= 1
                if self.looks_left > 0:
                    return save.hwnd
                self._screen = Screen(PANELS)
                return None

        p = _Saving(looks_left=2)
        with mock.patch("civ2bot.player.time.sleep"):
            Player.do(p, "Tax Rate")  # type: ignore[arg-type]
        self.assertEqual(p.client.commands, [41])                    # the save done, the order goes
        stays = _Saving(looks_left=10 ** 9)
        with mock.patch("civ2bot.player.SAVE_DIALOG_WAIT", 0.0), self.assertRaises(ModalWindowOpen):
            Player.do(stays, "Tax Rate")  # type: ignore[arg-type]
        stays.looks_left = -1                                        # waited on once: refused at once the next time
        with self.assertRaises(ModalWindowOpen):
            Player.do(stays, "Tax Rate")  # type: ignore[arg-type]
        self.assertEqual(stays.client.commands, [])

    def test_the_city_window_does_not_hold_the_menu(self) -> None:
        from civ2bot.player import Player
        p = _MenuPlayer(Screen((layer(LayerKind.CITY), *PANELS)))
        Player.do(p, "Tax Rate")  # type: ignore[arg-type]
        self.assertEqual(p.client.commands, [41])


class CityButtonTest(unittest.TestCase):
    """A city window's button that opens a dialog is not pressed while a notice of the game's is up: the press would
    be taken inside the notice's loop (the production list over WELOVEKING, pass 213)."""

    def _player(self, section: str) -> "tuple[Player, mock.Mock]":
        from civ2bot.player import Control, Dialog, GameWindow, Player
        p = Player.__new__(Player)
        client = mock.Mock()
        client.dialog_info.return_value = {"section": section, "self": 1 if section != "-" else 0}
        p.client = client
        window = GameWindow("city", "", (0, 0, 640, 480), [], [Control("Change", (0, 0, 9, 9), hwnd=11),
                                                               Control("Exit", (0, 9, 9, 9), hwnd=12)])
        notice = Dialog(section, "", [], [], -1, [], ["OK"]) if section != "-" else None
        mock.patch.object(p, "window", lambda kind: window if kind == "city" else None).start()
        mock.patch.object(p, "dialog", lambda: notice).start()
        self.addCleanup(mock.patch.stopall)
        return p, client

    def test_change_under_a_notice_is_refused(self) -> None:
        from civ2bot.client import QuestionPending
        p, client = self._player("WELOVEKING")
        with self.assertRaises(QuestionPending):
            p.city_button("Change")
        client.click.assert_not_called()

    def test_change_with_nothing_up_is_pressed(self) -> None:
        p, client = self._player("-")
        p.city_button("Change")
        client.click.assert_called_once_with(11)

    def test_exit_is_pressed_whatever_stands(self) -> None:
        p, client = self._player("WELOVEKING")                        # a Close waits in the queue: benign
        p.city_button("Exit")
        client.click.assert_called_once_with(12)

    def test_a_window_in_hand_is_not_looked_for_again(self) -> None:
        from civ2bot.player import CityScreen
        p, client = self._player("-")
        looked = mock.patch.object(p, "window", side_effect=AssertionError("looked up again")).start()
        p.city_button("Exit", CityScreen(None, _hwnds={"Exit": 21}))
        client.click.assert_called_once_with(21)
        looked.assert_not_called()


class CityShownTest(unittest.TestCase):
    """A visit names its city by the tile the open window shows: that window's record, not all our cities read again."""

    def _player(self) -> "tuple[Player, object]":
        from civ2bot.player import CityScreen, Player
        from civ2bot.raw import City
        p = Player.__new__(Player)
        shown = City(3, 10, 20, 0, 1, 5, 1, 2, [0] * 8, 0, 0, "Roma", 0, [0, 0, 0, 0, 0], 0, 0, 0, 0, 0, 0, 0, 0, 7)
        mock.patch.object(p, "city_screen", lambda: CityScreen(shown)).start()
        self.addCleanup(mock.patch.stopall)
        return p, shown

    def test_the_tile_shown_is_not_looked_up(self) -> None:
        from civ2bot.world import Position
        p, shown = self._player()
        own = mock.patch.object(p, "own_city", side_effect=AssertionError("all cities read")).start()
        city, screen = p.city_shown(Position(10, 20))
        self.assertIs(city, shown)
        self.assertIsNotNone(screen)
        own.assert_not_called()

    def test_another_tile_or_a_name_is_looked_up(self) -> None:
        from civ2bot.world import Position
        p, shown = self._player()
        other = object()
        own = mock.patch.object(p, "own_city", return_value=other).start()
        self.assertIs(p.city_shown(Position(11, 21))[0], other)
        self.assertIs(p.city_shown("Roma")[0], other)            # a name: refused by own_city if two share it
        self.assertEqual(own.call_count, 2)


class TownLookupTest(unittest.TestCase):
    """The towns a text names: ours first, then the foreign cities we know, else the name alone - from the cities,
    read once at the first name asked."""

    def test_ours_before_a_foreign_one_of_the_same_name(self) -> None:
        from types import SimpleNamespace
        from civ2bot.player import Player
        from civ2bot.world import Position, Town
        p = Player.__new__(Player)
        p._raw = mock.MagicMock()
        named = [("Roma", 1, 1, 1), ("Roma", 9, 9, 1), ("Roma", 2, 2, 3), ("Thebes", 4, 4, 5)]
        reads = mock.Mock(side_effect=lambda: named)
        p.view = SimpleNamespace(named_cities=reads)  # type: ignore[assignment]
        look = p.town_lookup()
        reads.assert_not_called()                              # nothing read before a name is asked
        self.assertEqual(look("Thebes"), Town("Thebes", Position(4, 4), 5))   # the first name asked: the read
        self.assertEqual(look(" Roma "), Town("Roma", Position(1, 1), 1))
        self.assertEqual(look("Thebes"), Town("Thebes", Position(4, 4), 5))
        self.assertEqual(look("Atlantis"), Town("Atlantis"))
        self.assertEqual(reads.call_count, 1)


class SaveInProgressTest(unittest.TestCase):
    """An action waits out the referee's save (the file box, "Game saved!") before it is refused (pass 291: the
    standing's reports read under SAVEOK were lost a turn at a time); a question of the game's is refused at once."""

    def _player(self, states: "list[State]", section: str) -> "Player":
        from types import SimpleNamespace
        from civ2bot.player import Dialog, Player
        p = Player.__new__(Player)
        p.turn = SimpleNamespace(clear=mock.Mock(side_effect=states))  # type: ignore[assignment]
        notice = Dialog(section, "", [], [], -1, [], ["OK"])
        mock.patch.object(p, "dialog", lambda: notice).start()
        mock.patch("civ2bot.player.time.sleep").start()
        self.addCleanup(mock.patch.stopall)
        return p

    def test_a_save_passing_lets_the_action_go_on(self) -> None:
        p = self._player([State.FILE_DIALOG, State.DIALOG, State.UNIT], "SAVEOK")
        p.clear_for("the score")                     # no refusal: the box, then "Game saved!", then gone

    def test_a_question_is_refused_at_once(self) -> None:
        from civ2bot.plans import DecisionPending
        p = self._player([State.DIALOG], "CARAVANMENU")
        with self.assertRaises(DecisionPending):
            p.clear_for("the score")
        self.assertEqual(p.turn.clear.call_count, 1)  # type: ignore[attr-defined]
