"""The campaign ledger: the three outcome measures and a dropped force's fate (strategist/ledger.py)."""
import unittest

from civ2bot.bots.strategist import ledger
from civ2bot.bots.strategist.ledger import Fate, Outcome
from civ2bot.world import Position

A, B = Position(3, 5), Position(7, 9)


class LedgerTest(unittest.TestCase):
    def test_nothing_until_something_happens(self) -> None:
        e = ledger.begin(1, 2, A, "Rome", 100)
        e = ledger.update(e, A, {}, {}, True, False, frozenset())
        self.assertIs(e.outcome(), Outcome.NOTHING)

    def test_a_retarget_counted_and_the_first_target_still_scores(self) -> None:
        e = ledger.begin(1, 2, A, "Rome", 100)
        e = ledger.update(e, B, {}, {}, True, False, frozenset())
        self.assertEqual(e.retargets, 1)
        e = ledger.update(e, B, {}, {}, True, False, frozenset({A}))
        self.assertIs(e.outcome(), Outcome.TARGET)

    def test_meaningful_by_a_city_of_the_owner_kills_or_a_treaty(self) -> None:
        e = ledger.begin(1, 2, A, "Rome", 100)
        self.assertIs(ledger.update(e, A, {2: 1}, {}, True, False, frozenset()).outcome(), Outcome.MEANINGFUL)
        self.assertIs(ledger.update(e, A, {3: 1}, {}, True, False, frozenset()).outcome(), Outcome.NOTHING)
        self.assertIs(ledger.update(e, A, {}, {2: 1}, True, False, frozenset()).outcome(), Outcome.NOTHING)
        self.assertIs(ledger.update(e, A, {}, {2: ledger.MEANINGFUL_KILLS}, True, False, frozenset()).outcome(),
                      Outcome.MEANINGFUL)
        war = ledger.update(e, A, {}, {}, True, False, frozenset())
        self.assertIs(ledger.update(war, A, {}, {}, False, True, frozenset()).outcome(), Outcome.MEANINGFUL)
        # a treaty that was never a war (a sneak attack not yet begun) is no outcome
        self.assertIs(ledger.update(e, A, {}, {}, False, True, frozenset()).outcome(), Outcome.NOTHING)

    def test_what_it_consumed(self) -> None:
        e = ledger.begin(1, 2, A, "Rome", 100)
        e = ledger.update(e, A, {}, {}, True, False, frozenset())
        self.assertFalse(e.consumed())                          # a proposal that took nothing
        self.assertTrue(ledger.spent(e, ordered=1).consumed())
        e = ledger.update(e, A, {}, {}, True, False, frozenset(), frozenset({10, 11}))
        e = ledger.update(e, A, {}, {}, True, False, frozenset(), frozenset({11}))
        e = ledger.spent(e, bought=1, gold=90)
        f = e.fields()
        self.assertEqual((f["units"], f["tagged_turns"], f["bought"], f["gold"], f["consumed"]), (2, 2, 1, 90, True))

    def test_a_dropped_force_followed(self) -> None:
        w = ledger.Watch(4, 200, (10, 11, 12), 30.0, 12.0)
        w = ledger.watch_turn(w, {10: Fate.RETAGGED, 11: Fate.IDLE, 12: Fate.GUARD}, {10: 6})
        w = ledger.watch_turn(w, {10: Fate.IDLE, 11: ledger.fate_of(False, None, False), 12: Fate.GUARD}, {})
        self.assertEqual(w.fates[10], Fate.RETAGGED)          # settled at its first re-tag
        self.assertEqual(w.retagged_to, {10: 6})
        self.assertEqual(w.counts()["lost"], 1)
        self.assertFalse(w.due(205))
        self.assertTrue(w.due(200 + ledger.WATCH_TURNS))

    def test_fates(self) -> None:
        self.assertIs(ledger.fate_of(False, None, True), Fate.RETIRED)
        self.assertIs(ledger.fate_of(True, "garrison", False), Fate.GUARD)
        self.assertIs(ledger.fate_of(True, "hold", False), Fate.IDLE)
        self.assertIs(ledger.fate_of(True, "ferry", False), Fate.OTHER)


class BeginRecordTest(unittest.TestCase):
    """H194: a begin priced at the seat's own record of what its campaigns of the kind came to."""

    def test_struck_once_stays_struck(self) -> None:
        e = ledger.begin(1, 2, A, "Rome", 100)
        e = ledger.update(e, A, {}, {}, True, False, frozenset(), striking=True)
        e = ledger.update(e, A, {}, {}, True, False, frozenset())
        self.assertTrue(e.struck)
        self.assertTrue(e.fields()["struck"])

    def test_spend_counts_builds_at_the_price_and_purchases_at_their_gold(self) -> None:
        e = ledger.spent(ledger.begin(1, 2, A, "Rome", 100), ordered=5, bought=2, gold=180)
        self.assertAlmostEqual(ledger.spend_of(e, 40.0, 2.0), 3 * 40.0 + 90.0)

    def test_short_record_reads_nothing(self) -> None:
        h: tuple[ledger.Closed, ...] = ()
        for _ in range(ledger.HISTORY_LEAST - 1):
            h = ledger.closed(h, ledger.Closed("conquest", False, 100.0))
        self.assertIsNone(ledger.begin_cost(h, "conquest"))

    def test_unstruck_share_times_their_median(self) -> None:
        h: tuple[ledger.Closed, ...] = ()
        for struck, spend in ((True, 900.0), (False, 100.0), (False, 300.0), (False, 200.0)):
            h = ledger.closed(h, ledger.Closed("conquest", struck, spend))
        h = ledger.closed(h, ledger.Closed("counter", False, 5000.0))    # another kind is not read
        r = ledger.begin_cost(h, "conquest")
        assert r is not None
        self.assertEqual(r.ended, 4)
        self.assertAlmostEqual(r.unstruck_share, 0.75)
        self.assertAlmostEqual(r.median_spend, 200.0)
        self.assertAlmostEqual(r.expected, 150.0)

    def test_a_median_of_few_unstruck_is_not_read(self) -> None:
        """Pass 200 (t200p002b): one unstruck conquest of three, at a spend of 0, read the hurdle 0 - the median
        stands only over HISTORY_LEAST non-strikers; before that the share times the begin's own guess."""
        h = (ledger.Closed("conquest", True, 500.0), ledger.Closed("conquest", True, 400.0),
             ledger.Closed("conquest", False, 0.0))
        r = ledger.begin_cost(h, "conquest")
        assert r is not None
        self.assertEqual(r.unstruck, 1)
        self.assertAlmostEqual(r.expected_or(300.0), 100.0)
        h = tuple(ledger.Closed("conquest", False, s) for s in (0.0, 0.0, 60.0))
        r = ledger.begin_cost(h, "conquest")
        assert r is not None
        self.assertAlmostEqual(r.expected_or(300.0), 0.0)               # three that spent nothing: the record holds

    def test_every_one_struck_costs_nothing(self) -> None:
        h = tuple(ledger.Closed("conquest", True, 500.0) for _ in range(4))
        r = ledger.begin_cost(h, "conquest")
        assert r is not None
        self.assertEqual(r.expected, 0.0)

    def test_window_keeps_the_last_of_each_kind(self) -> None:
        h: tuple[ledger.Closed, ...] = (ledger.Closed("counter", False, 1.0),)
        for i in range(ledger.HISTORY + 3):
            h = ledger.closed(h, ledger.Closed("conquest", i < 3, float(i)))
        self.assertEqual(sum(1 for x in h if x.kind == "conquest"), ledger.HISTORY)
        self.assertEqual(sum(1 for x in h if x.kind == "counter"), 1)
        r = ledger.begin_cost(h, "conquest")
        assert r is not None
        self.assertEqual(r.unstruck_share, 1.0)                     # the three struck ones fell out of the window


if __name__ == "__main__":
    unittest.main()
