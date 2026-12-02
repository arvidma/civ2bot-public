import unittest

from civ2bot.dev.capacity import HOUR_S, TurnDone, bands, elasticity, seats_running


def steady(match: str, seats: int, start_hour: int, hours: int, seconds: float, turn: int = 200) -> list[TurnDone]:
    count = int(hours * HOUR_S / seconds)
    return [TurnDone(match, seats, start_hour * HOUR_S + i * seconds, turn + i // 10, seconds) for i in range(count)]


class CapacityTest(unittest.TestCase):
    def test_seats_running_counts_each_match_for_the_part_of_the_hour_it_ran(self) -> None:
        running = seats_running(steady("a", 3, 10, 1, 60) + steady("b", 2, 10, 1, 60))
        self.assertAlmostEqual(running[10], 5.0, delta=0.2)

    def test_a_long_silence_is_not_running(self) -> None:
        done = [TurnDone("a", 2, 0.0, 100, 10), TurnDone("a", 2, 3 * HOUR_S, 101, 10)]
        self.assertEqual(seats_running(done), {})

    def test_bands_give_the_output_by_seats_running(self) -> None:
        got = bands(steady("a", 4, 10, 1, 60) + steady("b", 8, 20, 1, 60) + steady("c", 8, 20, 1, 60))
        by_seats = {b.seats: b for b in got}      # each match's last minute of the hour has no next turn: just under 16
        self.assertEqual(by_seats[14].hours, 1)
        self.assertAlmostEqual(by_seats[14].turns_per_hour, 120.0)
        self.assertAlmostEqual(by_seats[14].seat_turns_per_hour, 960.0)
        self.assertEqual(by_seats[14].matches, 2.0)

    def test_elasticity_reads_turns_lengthening_with_seats_in_one_stage(self) -> None:
        # seat count doubles, a turn takes twice as long: no gain in throughput
        done = (steady("a", 2, 10, 1, 30, 200) + steady("a", 2, 13, 1, 60, 200)
                + steady("other", 2, 13, 1, 60, 200))
        got = elasticity(done)
        assert got is not None
        self.assertAlmostEqual(got, 1.0, delta=0.05)

    def test_no_change_in_seats_says_nothing(self) -> None:
        self.assertIsNone(elasticity(steady("a", 2, 10, 1, 60)))


if __name__ == "__main__":
    unittest.main()
