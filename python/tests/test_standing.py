"""tools/logs.py standing: the Strategist's standing records read back and summed up (civ2bot.dev.standing)."""
import json
import tempfile
import unittest
from pathlib import Path

from civ2bot.advisors import Measure
from civ2bot.dev import standing
from civ2bot.lobby import Difficulty
from civ2bot.logs import Level, Record, Stream


def rec(turn: int, text: str, topic: str = "STANDING", **data: object) -> Record:
    return Record(float(turn), Level.INFO, Stream.BOT, topic, text, turn, "strategist", data)


class StandingTest(unittest.TestCase):
    def test_old_and_new_records_merge_into_one_standing_a_turn(self) -> None:
        records = [
            # the older make: the score in the text, the ranks in a record of their own, every 25 turns
            rec(25, "Civilization Score: Consul Caesar of the Romans | Roman Citizens (12) | Total Score: 17"),
            rec(25, "ranks: GNP 2, Literacy 1", ranks={"GNP": 2, "LITERACY": 1}),
            # the new: one record with typed fields; a historian's list; the closing score
            rec(30, "standing: score 21", difficulty="KING", civs=4, score=21, top_cities_ours=2,
                ranks={"GNP": 3, "LITERACY": 1, "NOT_A_MEASURE": 9}),
            rec(31, "historian Livy: ...", historian="Livy", ranking="WEALTHIEST", order=["Greeks", "Romans"], place=2, of=2),
            rec(40, "THE GAME IS OVER: 30 points", topic="GAME_OVER", score=30),
        ]
        s = standing.merge("b1", "seat1", records, Difficulty.PRINCE)
        self.assertEqual([x.turn for x in s], [25, 30, 31, 40])
        self.assertEqual((s[0].score, s[0].ranks, s[0].difficulty), (17, {Measure.GNP: 2, Measure.LITERACY: 1}, Difficulty.PRINCE))
        self.assertEqual((s[1].score, s[1].civs, s[1].top_cities_ours, s[1].difficulty), (21, 4, 2, Difficulty.KING))
        self.assertEqual(s[1].ranks, {Measure.GNP: 3, Measure.LITERACY: 1})            # an unknown name left out
        self.assertEqual(s[2].history, [("WEALTHIEST", 2, 2)])
        self.assertTrue(s[3].final and s[3].score == 30)

    def test_another_bots_records_are_not_the_strategists(self) -> None:
        other = Record(1.0, Level.INFO, Stream.BOT, "STANDING", "standing", 10, "simple", {"score": 5})
        self.assertEqual(standing.merge("b1", "seat2", [other]), [])

    def test_a_stage_counts_each_seat_once_by_its_own_median(self) -> None:
        def at(seat: str, turn: int, gnp: int) -> standing.Standing:
            return standing.Standing("b1", seat, turn, Difficulty.KING, score=turn, ranks={Measure.GNP: gnp})
        # seat1 logged every ten turns (GNP 1, 1, 1, 1, 5), seat2 once (GNP 4): medians 1 and 4, their median 2.5
        rows = [at("seat1", t, 5 if t == 40 else 1) for t in (0, 10, 20, 30, 40)] + [at("seat2", 25, 4)]
        stages = standing.by_stage(rows, (Measure.GNP,))
        self.assertEqual(len(stages), 1)
        self.assertEqual((stages[0].seats, stages[0].ranks[Measure.GNP], stages[0].difficulty), (2, 2.5, Difficulty.KING))
        lines = standing.stage_table(stages, (Measure.GNP,))
        self.assertIn("King", lines)
        self.assertTrue(any(line.strip().startswith("0-49") and "2.5" in line for line in lines), lines)

    def test_gathered_from_the_store_a_seat_without_records_left_out(self) -> None:
        from unittest import mock
        from civ2bot.dev import logstore
        store = Path(tempfile.mkdtemp())
        (store / "b1").mkdir()
        (store / "b1" / "seat1.jsonl").write_text(
            "\n".join(r.to_json() for r in (rec(10, "standing", score=3, ranks={"GNP": 2}),
                                             rec(11, "plan: expand", topic="PLAN"))) + "\n")
        (store / "b1" / "seat2.jsonl").write_text(rec(10, "plan", topic="PLAN").to_json() + "\n")
        with mock.patch.object(logstore, "LOGS_DIR", store), \
                mock.patch.object(standing, "CAMPAIGN_FILE", store / "none.json"):
            found = standing.gather()
        self.assertEqual([(s.match, s.seat, s.turn, s.score) for s in found], [("b1", "seat1", 10, 3)])

    def test_the_level_from_the_campaigns_books(self) -> None:
        books = Path(tempfile.mkdtemp()) / "campaign.json"
        books.write_text(json.dumps({"matches": {"b1": {"settings": {"difficulty": "King"}},
                                                 "b2": {"settings": {"save": "b1-auto-t100.net"}}}}))
        self.assertEqual(standing.campaign_levels(books), {"b1": Difficulty.KING})


if __name__ == "__main__":
    unittest.main()
