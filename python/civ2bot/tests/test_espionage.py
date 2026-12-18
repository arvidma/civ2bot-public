import unittest
from types import SimpleNamespace
from typing import Any

from civ2bot.espionage import Payment, SecretService, UnitMission, _choices
from civ2bot.words import Section


class PaymentTest(unittest.TestCase):
    def test_a_price_s_lines_by_what_they_do(self):
        """GAME.TXT DISSIDENTOPTIONS and DESERT2, as the dialog shows them."""
        dissidents = _choices(["Never mind.", "Incite revolt.", "Incite revolt (causes incident).",
                               "Subvert city (Goldx2, no incident)."])
        self.assertEqual([c.payment for c in dissidents],
                         [Payment.DECLINE, Payment.INCITE, Payment.INCITE_WITH_INCIDENT, Payment.SUBVERT])
        self.assertEqual(dissidents[3].line, "Subvert city (Goldx2, no incident).")
        desert = _choices(["Forget it.", "Pay 428 gold."])
        self.assertEqual([c.payment for c in desert], [Payment.DECLINE, Payment.PAY])


class _Game:
    """The game showing a diplomat a lone unit's price (DESERT2), keeping what it was answered."""

    def __init__(self) -> None:
        self.shown: Any = SimpleNamespace(section=Section.DESERT2, options=["Forget it.", "Pay 126 gold."],
                                          buttons=["OK"])
        self.answered: list[Any] = []

    def dialog(self) -> Any:
        return self.shown

    def answer(self, option: Any = None, button: Any = None) -> None:
        self.answered.append(option if option is not None else button)
        self.shown = None

    def wait_dialog_gone(self) -> bool:
        return True


class DiplomatAtALoneUnitTest(unittest.TestCase):
    """A diplomat walking into a lone unit is named its price at once, with no menu (bribe.sav)."""

    def test_the_bribe_is_the_price_already_shown(self):
        game = _Game()
        shown = game.shown
        self.assertIs(SecretService(game)._choose(UnitMission.BRIBE.value), shown)   # type: ignore[arg-type]
        self.assertEqual(game.answered, [])

    def test_backing_out_declines_the_price(self):
        game = _Game()
        SecretService(game)._back_out()                                                # type: ignore[arg-type]
        self.assertEqual(game.answered, ["Forget it."])


if __name__ == "__main__":
    unittest.main()
