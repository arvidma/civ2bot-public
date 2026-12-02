import unittest

from civ2bot.espionage import Payment, _choices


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


if __name__ == "__main__":
    unittest.main()
