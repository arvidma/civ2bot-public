"""Menu reads that meet the game's own words first: the tax window, the spaceships' list, the city window in the way."""
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from civ2bot.botkit import BotBase
from civ2bot.decisions import Chancellor, Decision, DecisionKind
from civ2bot.player import CITY_WINDOW_HOLD, CITY_WINDOW_HOLD_MAX, Player
from civ2bot.client import Civ2Error
from civ2bot.plans import DecisionPending, PlanRejected
from civ2bot.realm import Treasurer
from civ2bot.space import SpaceRace
from civ2bot.words import Line, Section


def dialog(section: str) -> SimpleNamespace:
    return SimpleNamespace(section=section, options=[])


class FakePlayer:
    """Answers the menus as the game did: the item is offered, and a dialog comes up instead of the window."""

    def __init__(self, shows: SimpleNamespace | None, bloodlust: bool = False) -> None:
        self.shows = shows
        self.done: list[str] = []
        self.cleared: list[str] = []
        self.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=bloodlust))

    def windows(self) -> list[Any]:
        return []

    def clear_for(self, what: str) -> None:
        self.cleared.append(what)

    def can(self, label: str) -> bool:
        return True

    def do(self, label: str) -> None:
        self.done.append(label)

    def dialog(self) -> SimpleNamespace | None:
        return self.shows if self.done else None


class TaxWindowTest(unittest.TestCase):
    def test_a_notice_up_instead_of_the_window_is_a_question_pending(self) -> None:
        # b685 s2 t337: WELOVEKING/DISORDER waited, the window never opened, and the review gave up
        p = FakePlayer(dialog("WELOVEKING"))
        with self.assertRaises(DecisionPending):
            Treasurer(p)._open()  # type: ignore[arg-type]
        self.assertEqual(p.cleared, ["the tax window"])
        self.assertEqual(p.done, [Line.TAX_RATE])


class RedrawnTaxWindow(FakePlayer):
    """The tax window standing, its "Taxes:" line missing from its texts for a few looks (redrawn after a drag)."""

    def __init__(self, blank_looks: int, gone: bool = False) -> None:
        super().__init__(None)
        self.blank_looks = blank_looks
        self.gone = gone
        self.looks = 0

    def windows(self) -> list[Any]:
        self.looks += 1
        if self.gone and self.looks > 1:
            return []
        texts = [] if 1 < self.looks <= 1 + self.blank_looks else [{"text": "Taxes: 30%"}]
        return [SimpleNamespace(kind="other", hwnd=0x1d0178, texts=texts)]


class TaxWindowRedrawTest(unittest.TestCase):
    def test_the_window_opened_and_being_redrawn_is_not_opened_again(self) -> None:
        # b728 t479: a second tax window opened over the first between two drags; the first never closed again
        p = RedrawnTaxWindow(blank_looks=3)
        t = Treasurer(p)  # type: ignore[arg-type]
        self.assertEqual(t._open().hwnd, 0x1d0178)
        self.assertEqual(t._open().hwnd, 0x1d0178)
        self.assertEqual(p.done, [])

    def test_a_window_still_unread_after_the_redraw_wait_is_not_opened_again(self) -> None:
        p = RedrawnTaxWindow(blank_looks=10**6)
        t = Treasurer(p)  # type: ignore[arg-type]
        t._open()
        with mock.patch("civ2bot.realm.TAX_WINDOW_REDRAW", 0.1), self.assertRaises(Civ2Error):
            t._open()
        self.assertEqual(p.done, [])

    def test_the_window_closed_elsewhere_is_opened_again_from_the_menu(self) -> None:
        p = RedrawnTaxWindow(blank_looks=0, gone=True)
        t = Treasurer(p)  # type: ignore[arg-type]
        t._open()
        with mock.patch("civ2bot.realm.TAX_WINDOW_REDRAW", 0.1), self.assertRaises(Civ2Error):
            with mock.patch("civ2bot.realm.time.time", side_effect=[0.0, 0.0, 1.0, 1.0] + [100.0] * 50):
                t._open()
        self.assertEqual(p.done, [Line.TAX_RATE])


class SpaceshipsListTest(unittest.TestCase):
    def test_the_city_window_in_the_way_is_a_question_pending(self) -> None:
        # b669 s3 t332: CITYMODAL1 came up instead of the list
        p = FakePlayer(dialog(Section.CITYMODAL1))
        with self.assertRaises(DecisionPending):
            SpaceRace(p)._open()  # type: ignore[arg-type]

    def test_no_list_asked_for_under_bloodlust(self) -> None:
        # b661: the World menu never offers Spaceships under Bloodlust
        p = FakePlayer(None, bloodlust=True)
        with self.assertRaises(PlanRejected) as caught:
            SpaceRace(p)._open()  # type: ignore[arg-type]
        self.assertNotIsInstance(caught.exception, DecisionPending)
        self.assertEqual(p.done, [])


class CityWindowInTheWayTest(unittest.TestCase):
    def decision(self, buttons: tuple[str, ...]) -> Decision:
        return Decision(DecisionKind.NOTICE, Section.CITYMODAL1, "City Window",
                        ("You must close the City Window before the game can proceed.",), (), None, buttons, {}, None, {})

    def test_answered_with_close_city_window(self) -> None:
        bot = mock.MagicMock()
        d = self.decision((Line.OK, Line.CLOSE_CITY_WINDOW))
        self.assertTrue(BotBase.answer_city_window_in_the_way(bot, d))
        bot.p.decisions.decide.assert_called_once_with(d, button=Line.CLOSE_CITY_WINDOW)

    def test_left_to_the_default_without_the_button(self) -> None:
        bot = mock.MagicMock()
        self.assertFalse(BotBase.answer_city_window_in_the_way(bot, self.decision((Line.OK,))))
        bot.p.decisions.decide.assert_not_called()

    def test_answering_it_holds_the_city_windows(self) -> None:
        # b685 s1 t365: eighteen in 13 s, each Close City Window followed by the next city's window
        d = self.decision((Line.OK, Line.CLOSE_CITY_WINDOW))
        p = mock.MagicMock()
        p.dialog.return_value = None
        chancellor = Chancellor(p)
        with mock.patch.object(Chancellor, "pending", return_value=d):
            chancellor.decide(d, button=Line.CLOSE_CITY_WINDOW)
        p.hold_city_windows.assert_called_once_with()

    def test_the_hold_doubles_in_a_turn_and_starts_again_the_next(self) -> None:
        p = mock.MagicMock()
        p._city_window_holds = {}
        p.view.game.return_value = SimpleNamespace(turn=365)
        holds = [Player.hold_city_windows(p) for _ in range(5)]
        self.assertEqual(holds, [CITY_WINDOW_HOLD, 2 * CITY_WINDOW_HOLD, 4 * CITY_WINDOW_HOLD, CITY_WINDOW_HOLD_MAX,
                                 CITY_WINDOW_HOLD_MAX])
        p.view.game.return_value = SimpleNamespace(turn=366)
        self.assertEqual(Player.hold_city_windows(p), CITY_WINDOW_HOLD)


if __name__ == "__main__":
    unittest.main()


class OneMenuTest(unittest.TestCase):
    """A look that asks the menu several things reads it once (`Player.one_menu`); outside, every question reads it."""

    def test_the_menu_is_read_once_inside_and_every_time_outside(self) -> None:
        p = Player.__new__(Player)
        bar = [{"depth": 0, "id": 1, "text": "&Orders", "enabled": True, "checked": False, "submenu": True,
                "separator": False},
               {"depth": 1, "id": 2, "text": "Fortify|F", "enabled": True, "checked": False, "submenu": False,
                "separator": False}]
        p.client = mock.Mock(menu=mock.Mock(return_value=bar))
        p._menu_held, p._menu_holding = None, False
        with p.one_menu():
            with p.one_menu():
                self.assertTrue(p.can("Fortify"))
            self.assertEqual([a.label for a in p.actions()], ["Fortify"])
        self.assertEqual(p.client.menu.call_count, 1)
        p.actions()
        p.actions()
        self.assertEqual(p.client.menu.call_count, 3)

    def test_a_command_inside_has_the_menu_read_again(self) -> None:
        p = Player.__new__(Player)
        bar = [{"depth": 0, "id": 1, "text": "&View", "enabled": True, "checked": False, "submenu": True,
                "separator": False},
               {"depth": 1, "id": 7, "text": "Move Pieces|v", "enabled": True, "checked": False, "submenu": False,
                "separator": False}]
        p.client = mock.Mock(menu=mock.Mock(return_value=bar))
        p._menu_held, p._menu_holding = None, False
        p.screen = mock.Mock(return_value=mock.Mock(allows=lambda gesture: True, holding=False))  # type: ignore[method-assign]
        with p.one_menu():
            self.assertTrue(p.can("Move Pieces"))
            p.do("Move Pieces")
            p.can("Move Pieces")
        p.client.command.assert_called_once_with(7)
        self.assertEqual(p.client.menu.call_count, 2)            # once before the command, once after
