"""tools/bulk.py report: how each seat of a campaign match ended (civ2arena.results)."""
import time
import dataclasses
import unittest
from unittest import mock

from civ2arena import results
from civ2arena.results import End
from civ2bot.logs import Level, Record, Stream


def rec(at: int, topic: str, level: Level = Level.INFO, **data: object) -> Record:
    return Record(float(at), level, Stream.BOT, topic, topic.lower(), at, "strategist", data)


def metrics(turn: int, cities: int, techs: int, government: str, lost: int = 0) -> Record:
    return rec(turn, "METRICS", turn=turn, cities=cities, citizens=cities * 3, techs=techs, lost=lost,
               government=government)


def event(turn: int, text: str, **data: object) -> Record:
    return Record(float(turn), Level.IMPORTANT, Stream.BOT, "OPERATION", text, turn, "strategist", data)


class CampaignTallyTest(unittest.TestCase):
    def test_changes_are_called_good_or_bad_by_what_followed(self) -> None:
        t = results.campaign_tally([
            rec(10, "METRICS"), rec(11, "METRICS"),
            event(10, "CAMPAIGN #1 conquest BEGUN: conquest against Veii", a_reckoned=False),
            event(11, "CAMPAIGN #2 conquest BEGUN: conquest against Rome", a_odds=0.0, a_force=3),
            event(11, "CAMPAIGN #5 counter BEGUN: counter against Ostia", a_odds=0.0, a_force=0),
            event(11, "CAMPAIGN #6 counter BEGUN: counter against Antium", a_odds=0.0, a_to_complete=0, a_strike_in=0),
            event(12, "CAMPAIGN #1 conquest REFINED: to Cumae"),
            event(13, "CAMPAIGN #2 conquest REFINED: to Pisae"),
            event(14, "CAMPAIGN #2 conquest DROPPED: dropped: its stage over", a_age=2),
            event(20, "CAMPAIGN #1 conquest DONE: Cumae taken"),
            event(50, "CAMPAIGN #3 conquest DROPPED: dropped: kept at -3", a_age=9),
            event(51, "CAMPAIGN #4 berserk DROPPED: no odds left", a_age=1)])
        self.assertEqual((t.seat_turns, t.begun, t.begun_unreckoned, t.begun_no_odds, t.taken), (2, 4, 1, 1, 1))
        self.assertEqual(t.begun_no_force, 2)        # pass 372: the tagged force's reckoning, none tagged yet
        self.assertEqual((t.dropped, t.dropped_young, t.stage_over), (2, 1, 1))
        self.assertEqual((t.refined_good, t.refined_bad, t.dropped_good, t.dropped_bad), (1, 1, 1, 1))


class RebegunTest(unittest.TestCase):
    def test_a_campaign_begun_on_a_city_just_given_up_is_counted(self) -> None:
        """b541 t371-372: Lagash dropped and begun again each turn."""
        t = results.campaign_tally([
            event(10, "CAMPAIGN #1 counter BEGUN: counter against Lagash (127,27) (worth 1)"),
            event(11, "CAMPAIGN #1 counter DROPPED: dropped: kept at 0", a_age=1),
            event(11, "CAMPAIGN #2 counter BEGUN: counter against Lagash (127,27) (worth 1)"),
            event(11, "CAMPAIGN #3 counter BEGUN: counter against Ghent (130,62) (worth 1)"),
            event(30, "CAMPAIGN #2 counter REFINED: from Lagash (127,27) to Ur (1,1)"),
            event(31, "CAMPAIGN #2 counter DROPPED: dropped: kept at 0", a_age=20),
            event(90, "CAMPAIGN #4 counter BEGUN: counter against Ur (1,1) (worth 1)")])
        self.assertEqual(t.rebegun, 1)


class SeatResultTest(unittest.TestCase):
    def test_a_seat_that_survived_reads_as_its_figures_at_the_end(self) -> None:
        records = [metrics(1, 1, 0, "despotism"), metrics(100, 8, 12, "monarchy"), metrics(175, 12, 20, "monarchy"),
                   metrics(250, 14, 30, "republic"), metrics(310, 13, 41, "republic", lost=2),
                   rec(300, "STANDING", score=120, ranks={"POPULATION": 2, "MFG_GOODS": 1, "GNP": 4}),
                   rec(305, "LOOP", Level.ERROR), rec(306, "LOOP", Level.WARNING),
                   rec(310, "GAME_OVER", score=150, rating=12, score_parts={"CITIZENS": 40})]
        r = results.from_records("b1", "seat1", records, "Prince", ["20261022-084230-e028c8f"], finished=True)
        self.assertEqual((r.end, r.turn, r.score, r.rating), (End.SURVIVED, 310, 150, 12))
        self.assertEqual(r.ranks, {"pop": 2, "mfg": 1})                       # only the measures that compare
        self.assertEqual((r.cities, r.cities_max, r.lost, r.citizens), (13, 14, 2, 39))
        self.assertEqual(r.techs_at, {175: 20, 300: 30})                      # the last figures at or before the turn
        self.assertEqual(r.governments, [(1, "despotism"), (100, "monarchy"), (250, "republic")])
        self.assertEqual(r.errors, 1)
        self.assertIn("e028c8f", results.row(r))

    def test_a_people_with_no_citizens_at_the_close_was_destroyed(self) -> None:
        """The last metrics record comes before the last city falls: b299's showed a city."""
        records = [metrics(400, 1, 40, "monarchy", lost=22),
                   rec(419, "GAME_OVER", score=0, rating=0, score_parts={"CITIZENS": 0, "BARBARIANS": -25})]
        self.assertEqual(results.from_records("b299", "seat1", records, finished=True).end, End.DESTROYED)

    def test_a_game_without_a_close_is_cut_off_once_its_match_is_over(self) -> None:
        records = [metrics(99, 2, 5, "despotism")]
        self.assertEqual(results.from_records("b282", "seat1", records, finished=True).end, End.CUT_OFF)
        self.assertEqual(results.from_records("b282", "seat1", records, finished=False).end, End.RUNNING)
        unscored = records + [rec(520, "GAME_OVER", destroyed=False)]
        self.assertEqual(results.from_records("b296", "seat1", unscored, finished=True).end, End.UNSCORED)

    def test_a_spaceship_landed_is_a_win_for_its_people_and_a_loss_for_the_others(self) -> None:
        """b375: the Romans' ship landed in A.D. 1551 and both seats read "survived"."""
        records = [metrics(315, 20, 80, "democracy")]
        won = records + [rec(316, "GAME_OVER", score=1024, rating=40, score_parts={"CITIZENS": 609, "SPACESHIP": 100},
                             spaceship_landed="Romans", space_won=True)]
        lost = records + [rec(317, "GAME_OVER", score=360, rating=14, score_parts={"CITIZENS": 165},
                              spaceship_landed="Romans", space_won=False)]
        self.assertEqual(results.from_records("b375", "seat1", won, finished=True).end, End.WON)
        self.assertEqual(results.from_records("b375", "seat2", lost, finished=True).end, End.OUTRACED)
        self.assertIn("1 won, 0 conquered, 1 outraced", results.summary([results.from_records("b375", "seat1", won, "Chieftain"),
                                                             results.from_records("b375", "seat2", lost, "Chieftain")])[0])

    def test_the_last_rival_destroyed_is_a_conquest(self) -> None:
        """b882: the Egyptians' last city taken ended the game with the closing lines and no total, logged as
        "destroyed" (the rival's); a people of ours destroyed is shown no lines (b269)."""
        records = [metrics(362, 63, 66, "communism")]
        lines = ["Comrade Caesar of the Romans, A.D. 1862", "Roman Citizens (285)", "Bonus Score: 811"]
        old = rec(363, "GAME_OVER", destroyed=True, lines=lines)
        self.assertEqual(results.from_records("b882", "seat1", records + [old], finished=True).end, End.CONQUERED)
        new = rec(363, "GAME_OVER", destroyed=False, conquered=True, lines=lines)
        self.assertEqual(results.from_records("b882", "seat1", records + [new], finished=True).end, End.CONQUERED)
        ours = rec(300, "GAME_OVER", destroyed=True, lines=[])
        self.assertEqual(results.from_records("b269", "seat2", records + [ours], finished=True).end, End.UNSCORED)
        r = results.from_records("b882", "seat1", records + [new], "Warlord")
        self.assertIn("0 won, 1 conquered", results.summary([r])[0])

    def test_a_scored_close_before_the_calendars_end_is_a_conquest(self) -> None:
        """b1088 (A.D. 2006) and b1092 (A.D. 1992): the last rival destroyed, the plain total larger than the
        conquest bonus - shown with a score and read "survived". At A.D. 2020 the close is the calendar's."""
        records = [metrics(506, 93, 100, "communism")]
        def close(year: str) -> list[Record]:
            return records + [rec(507, "GAME_OVER", score=1333, rating=66, score_parts={"CITIZENS": 733},
                                  lines=[f"Comrade Caesar of the Romans, {year}", "Roman Citizens (733)"])]
        rules = {"rules": "bloodlust"}
        self.assertEqual(results.from_records("b1088", "seat1", close("A.D. 2006"), settings=rules, finished=True).end,
                         End.CONQUERED)
        self.assertEqual(results.from_records("b1", "seat1", close("A.D. 2020"), settings=rules, finished=True).end,
                         End.SURVIVED)
        # without bloodlust an early close may be a rival's landing logged before it was named (b376)
        self.assertEqual(results.from_records("b1", "seat1", close("A.D. 2006"), finished=True).end, End.SURVIVED)

    def test_a_rivals_landing_with_no_score_shown_is_outraced(self) -> None:
        """b701: a network game's arrival ends every seat's game without a score - not "unscored"."""
        records = [metrics(443, 34, 55, "democracy")]
        over = [rec(444, "GAME_OVER", destroyed=False, lines=[], spaceship_landed="Carthaginians", space_won=False)]
        self.assertEqual(results.from_records("b701", "seat1", records + over, finished=True).end, End.OUTRACED)
        ours = [rec(444, "GAME_OVER", destroyed=False, lines=[], spaceship_landed="Romans", space_won=True)]
        self.assertEqual(results.from_records("b701", "seat2", records + ours, finished=True).end, End.WON)

    def test_a_seat_cut_off_whose_own_ship_the_others_saw_land_won(self) -> None:
        """b853: the Germans' (seat 3's) ship landed at t361; seats 1 and 2 were told and dropped out, the host left,
        and seat 3, never told, read "cut off"."""
        cut = results.from_records("b853", "seat3", [metrics(361, 68, 69, "democracy")], finished=True)
        self.assertEqual(cut.end, End.CUT_OFF)
        self.assertEqual(results.won_by_landing(cut, "Germans", {"Germans"}).end, End.WON)
        self.assertEqual(results.won_by_landing(cut, "Germans", set()).end, End.CUT_OFF)
        self.assertEqual(results.won_by_landing(cut, None, {"Germans"}).end, End.CUT_OFF)   # a log without the field
        lost = results.from_records("b853", "seat1", [metrics(361, 37, 69, "democracy"),
                                                      rec(362, "GAME_OVER", destroyed=False, lines=[],
                                                          spaceship_landed="Germans", space_won=False)], finished=True)
        self.assertEqual(results.won_by_landing(lost, "Romans", {"Germans"}).end, End.OUTRACED)

    def test_a_seat_cut_off_where_another_peoples_ship_landed_was_outraced(self) -> None:
        """b174 s1, the host: told of the Americans' arrival, then "Host Quit Sequence" and no close of its own."""
        cut = results.from_records("b174", "seat1", [metrics(435, 23, 60, "democracy")], finished=True)
        self.assertEqual(results.won_by_landing(cut, "Greeks", {"Americans"}).end, End.OUTRACED)
        self.assertEqual(results.won_by_landing(cut, None, {"Americans"}).end, End.CUT_OFF)

    def test_a_close_logged_before_it_named_the_landing_reads_the_spaceship_line(self) -> None:
        """b376's winner was shown "Spaceship: (100 possible)", b375's "Spaceship: (100)"; the others no line."""
        records = [metrics(564, 30, 90, "democracy")]
        for line in ("Spaceship: (100 possible)", "Spaceship: (100)"):
            over = rec(565, "GAME_OVER", score=1419, rating=85, score_parts={"CITIZENS": 989},
                       lines=["President Hammurabi of the Babylonians, A.D. 2014", "Babylonian Citizens (989)", line,
                              "Total Score: 1419"])
            self.assertEqual(results.from_records("b376", "seat2", records + [over], finished=True).end, End.WON)
        other = rec(565, "GAME_OVER", score=500, rating=30, score_parts={"CITIZENS": 300},
                    lines=["Imperator Caesar of the Romans, A.D. 2014", "Roman Citizens (300)", "Total Score: 500"])
        self.assertEqual(results.from_records("b376", "seat1", records + [other], finished=True).end, End.SURVIVED)

    def test_a_ship_in_flight_when_the_calendar_ends_the_game_is_no_win(self) -> None:
        """b1044 s1: launched t465 for A.D. 2025, the game over in A.D. 2020 with "Spaceship: (100 possible)"."""
        records = [metrics(469, 40, 90, "democracy"), rec(465, "SPACE", Level.IMPORTANT, arrival=2025)]
        over = rec(470, "GAME_OVER", score=651, rating=39, score_parts={"CITIZENS": 463},
                   lines=["President Caesar of the Romans, A.D. 2020", "Roman Citizens (463)",
                          "Spaceship: (100 possible)", "Total Score: 651"])
        self.assertEqual(results.from_records("b1044", "seat1", records + [over], finished=True).end, End.SURVIVED)
        landing = [metrics(469, 40, 90, "democracy"), rec(460, "SPACE", Level.IMPORTANT, arrival=2014)]
        early = rec(470, "GAME_OVER", score=1419, rating=85, score_parts={"CITIZENS": 989},
                    lines=["President Caesar of the Romans, A.D. 2014", "Roman Citizens (989)",
                           "Spaceship: (100 possible)", "Total Score: 1419"])
        self.assertEqual(results.from_records("b376", "seat1", landing + [early], finished=True).end, End.WON)

    def test_a_seat_that_played_to_the_turn_it_was_started_for_is_stopped(self) -> None:
        """c001a: a targeted match's seats stop at their --turns with no close - nothing was cut off."""
        row = results.from_records("c001a", "seat1", [metrics(304, 37, 60, "democracy")], "Prince", finished=True,
                                   settings={"targeted": {"spec": "caravan", "hypothesis": "H128", "arm": "on"}})
        self.assertEqual(row.end, results.End.CUT_OFF)
        self.assertEqual(results.stopped_as_asked(row, 305).end, results.End.STOPPED)
        self.assertEqual(results.stopped_as_asked(row, None).end, results.End.CUT_OFF)
        early = results.from_records("c001a", "seat1", [metrics(120, 9, 20, "monarchy")], "Prince", finished=True)
        self.assertEqual(results.stopped_as_asked(early, 305).end, results.End.CUT_OFF)
        self.assertIn("targeted caravan H128 on", results.row(row))
        self.assertNotIn("targeted", results.row(early))

    def test_a_turn_not_reached_has_no_advances_counted(self) -> None:
        r = results.from_records("b1", "seat1", [metrics(170, 4, 18, "monarchy"), metrics(200, 5, 22, "monarchy")])
        self.assertEqual(r.techs_at, {175: 18})

    def test_a_match_ran_the_copy_before_its_start_and_every_one_deployed_after(self) -> None:
        def at(stamp: str) -> float:
            return time.mktime(time.strptime(stamp, results.COPY_TIME))
        deployed = ["20261020-153029-7a694d3", "20261021-164345-64dfa98", "20261022-084230-e028c8f", "not-a-copy"]
        self.assertEqual(results.copies_during(deployed, at("20261021-200000"), at("20261022-100000")),
                         ["20261021-164345-64dfa98", "20261022-084230-e028c8f"])
        self.assertEqual(results.copies_during(deployed, at("20261021-200000"), at("20261022-000000")),
                         ["20261021-164345-64dfa98"])

    def test_a_seat_ran_the_copies_its_runner_named(self) -> None:
        """b202: three copies deployed while it played, two of them for new matches only, and it ran the first."""
        def began(at: int, copy: str | None) -> Record:
            return Record(float(at), Level.INFO, Stream.API, "RUNNER", "bot strategist", None, "strategist",
                          {} if copy is None else {"library": copy})
        first, second = "20261226-024724-16e96dd", "20261226-053847-7ca8aa5"
        self.assertEqual(results.copies_run([began(9, second), began(1, first), began(2, None), began(5, first)]), [first, second])
        self.assertEqual(results.copies_run([metrics(1, 1, 0, "despotism")]), [])
        books = {"started": time.mktime(time.strptime("20261226-030000", results.COPY_TIME)), "finished": time.time()}
        for said, ran in ((first, [first]), (None, [first, second])):
            with mock.patch.object(results.logstore, "sources", return_value=["seat1"]), \
                    mock.patch.object(results.logstore, "scan", return_value=[began(1, said), metrics(2, 1, 0, "despotism")]), \
                    mock.patch.object(results, "score_readings", return_value=[]):
                row, = results.seat_results("b202", books, [first, second])
            self.assertEqual(row.versions, ran)

    def test_the_summary_counts_each_level_apart(self) -> None:
        def ended(level: str, score: int, cities: int) -> results.SeatResult:
            return results.from_records("b1", "seat1", [metrics(300, cities, 30, "monarchy"),
                                                        rec(300, "GAME_OVER", score=score,
                                                            score_parts={"CITIZENS": cities})], level, finished=True)
        lines = results.summary([ended("Prince", 100, 10), ended("Prince", 0, 0), ended("King", 50, 5)])
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("Prince") and "1 destroyed, 1 survived" in lines[0])

    def test_the_per_match_rates_go_by_our_best_seat(self) -> None:
        """A win by any seat wins the match; otherwise the best-placed seat counts (destroyed only when it was)."""
        def seat(match: str, end: str, place: int, rules: str = "") -> results.SeatResult:
            return results.SeatResult(match, "seat1", "Prince", end, 400, None, None, civs=5, placement=place,
                                      settings={"rules": rules} if rules else {})
        rows = [seat("b1", End.WON, 1), seat("b1", End.OUTRACED, 3),
                seat("b2", End.DESTROYED, 5), seat("b2", End.SURVIVED, 2),
                seat("b3", End.DESTROYED, 5),
                seat("b4", End.SURVIVED, 5), seat("b5", End.WON, 1, "simplified-combat"),
                seat("b6", End.CONQUERED, 1, "flat-world,bloodlust")]
        lines = results.match_summary(rows)
        self.assertEqual(len(lines), 3, lines)
        self.assertIn("4 match(es): won 1 (25 %); not won 3: best seat destroyed 1, last 2, median best place 5",
                      lines[0])
        self.assertTrue("bloodlust" in lines[1] and "won 1 (100 %)" in lines[1], lines)
        self.assertIn("simplified-combat", lines[2])


class PlacementTest(unittest.TestCase):
    """The tertiary goal's measure: our place among the match's civilizations at the end, by Population's rank."""

    def test_the_last_population_rank_places_a_seat_and_the_leaders_figure_its_share(self) -> None:
        records = [metrics(400, 20, 60, "democracy"),
                   rec(380, "STANDING", ranks={"POPULATION": 2}, values={"POPULATION": 3_000_000}),
                   rec(390, "STANDING", ranks={"POPULATION": 3, "LITERACY": 1}, values={"POPULATION": 2_000_000},
                       best_other={"POPULATION": ["Romans", 4_000_000]}),
                   rec(400, "STANDING", ranks={"LITERACY": 1}),
                   rec(401, "GAME_OVER", score=300, rating=20, score_parts={"CITIZENS": 200})]
        r = results.from_records("b1", "seat1", records, "Prince", settings={"civs": 7}, finished=True)
        self.assertEqual((r.end, r.civs, r.placement, r.placement_turn, r.population_share),
                         (End.SURVIVED, 7, 3, 390, 0.5))
        self.assertTrue(results.placed_fresh(r))
        self.assertIn("place 3/7", results.row(r))

    def test_a_destroyed_people_is_last(self) -> None:
        records = [metrics(400, 1, 40, "monarchy", lost=22), rec(390, "STANDING", ranks={"POPULATION": 2}),
                   rec(419, "GAME_OVER", score=0, rating=0, score_parts={"CITIZENS": 0})]
        r = results.from_records("b299", "seat1", records, "King", settings={"civs": 5}, finished=True)
        self.assertEqual((r.end, r.placement, r.placement_turn), (End.DESTROYED, 5, None))
        lines = results.placement_summary([r])
        self.assertTrue(lines[0].startswith("King") and "last 1 (100 %)" in lines[0], lines)

    def test_a_seat_the_framework_spoiled_is_left_out(self) -> None:
        """b773 seat 2: resumed on another people's one city and destroyed there - not its play."""
        records = [metrics(400, 1, 40, "monarchy", lost=39), rec(446, "GAME_OVER", score=0, rating=0,
                                                                 score_parts={"CITIZENS": 0})]
        r = results.from_records("b773", "seat2", records, "King", settings={"civs": 6}, finished=True)
        spoiled = dataclasses.replace(r, spoiled="resumed on another people")
        self.assertEqual(len(results.placement_summary([r])), 1)
        self.assertEqual((results.placement_summary([spoiled]), results.summary([spoiled])), ([], []))

    def test_a_reading_long_before_the_end_is_stale(self) -> None:
        records = [metrics(400, 20, 60, "democracy"), rec(200, "STANDING", ranks={"POPULATION": 1}),
                   rec(401, "GAME_OVER", score=300, rating=20, score_parts={"CITIZENS": 200})]
        r = results.from_records("b1", "seat1", records, "Prince", settings={"civs": 7}, finished=True)
        self.assertEqual((r.placement, r.population_share), (1, 1.0))
        self.assertFalse(results.placed_fresh(r))
        self.assertEqual(results.placement_summary([r], fresh_only=True), [])

    def test_the_referees_score_reading_places_a_seat_ahead_of_population(self) -> None:
        records = [metrics(400, 20, 60, "democracy"),
                   rec(395, "STANDING", ranks={"POPULATION": 1}, values={"POPULATION": 3_000_000}),
                   rec(401, "GAME_OVER", score=300, rating=20, score_parts={"CITIZENS": 200})]
        scores = [{"turn": 390, "seats": [3, 5], "final": False,
                   "scores": [{"civ": 1, "total": 900}, {"civ": 3, "total": 300}, {"civ": 5, "total": 300}]},
                  {"turn": 400, "seats": [3, 5], "final": True,
                   "scores": [{"civ": 1, "total": 600}, {"civ": 3, "total": 300}, {"civ": 5, "total": 310},
                              {"civ": 6, "total": 300}]}]
        r = results.from_records("b1", "seat1", records, "King", settings={"civs": 6}, finished=True, scores=scores)
        self.assertEqual((r.placement, r.placement_turn, r.placed_by, r.score_share, r.population_share),
                         (3, 400, results.PLACED_BY_SCORE, 0.5, 1.0))     # a tie with civ 6 shares the place
        self.assertIn("place 3/6s", results.row(r))
        self.assertIn("1 by the score", results.placement_summary([r])[0])

    def test_a_world_so_polluted_that_all_close_on_nothing_is_placed_by_the_parts(self) -> None:
        """b206: 45 squares of pollution are charged all four alike; every total read 0 and the third was filed first."""
        def civ(number: int, citizens: int, wonders: int) -> dict[str, object]:
            points = citizens + wonders + 3 - 450
            return {"civ": number, "total": max(0, points), "citizens": citizens, "wonders": wonders,
                    "future_advances": 0, "peace": 3, "pollution": -450, "barbarians": 0, "conquest": 0}
        records = [metrics(420, 29, 156, "fundamentalism"),
                   rec(421, "GAME_OVER", score=0, rating=0, score_parts={"CITIZENS": 156, "POLLUTION": -450})]
        poor = [civ(1, 156, 40), civ(2, 63, 80), civ(4, 72, 160), civ(7, 129, 220)]

        def filed(scores: list[dict[str, object]], over: bool = True) -> results.SeatResult:
            return results.from_records("b206", "seat1", records if over else records[:1], "King",
                                        settings={"civs": 4}, finished=True,
                                        scores=[{"turn": 420, "seats": [1], "scores": scores}])
        r = filed(poor)
        self.assertEqual((r.end, r.score, r.placement, r.score_share), (End.SURVIVED, 0, 3, None))
        r = filed([*poor[:3], civ(7, 400, 220)])                         # one above the floor, ours still at it
        self.assertEqual((r.placement, r.score_share), (3, 0.0))
        self.assertEqual(filed(poor, over=False).score, 0)               # the referee's points, never under the game's 0

    def test_a_stale_or_missing_score_reading_leaves_the_population_place(self) -> None:
        records = [metrics(400, 20, 60, "democracy"), rec(398, "STANDING", ranks={"POPULATION": 2}),
                   rec(401, "GAME_OVER", score=300, rating=20, score_parts={"CITIZENS": 200})]
        stale = [{"turn": 300, "seats": [3], "scores": [{"civ": 1, "total": 9}, {"civ": 3, "total": 300}]}]
        gone = [{"turn": 400, "seats": [3], "scores": [{"civ": 1, "total": 9}]}]
        for scores in (stale, gone, []):
            r = results.from_records("b1", "seat1", records, "King", settings={"civs": 4}, finished=True,
                                     scores=scores)
            self.assertEqual((r.placement, r.placed_by), (2, "POPULATION"), scores)

    def test_a_seat_over_without_closing_screens_takes_the_referees_points(self) -> None:
        """b017 s1 / s4 / s5: "THE GAME IS OVER without a score (no closing screens)" ten seconds before the other
        seats were shown theirs - the referee's reading at t570 has their totals."""
        records = [metrics(570, 20, 80, "democracy"), rec(571, "GAME_OVER", lines=[])]
        scores = [{"turn": 570, "seats": [3], "scores": [{"civ": 1, "total": 900}, {"civ": 3, "total": 450}]}]
        r = results.from_records("b1", "seat1", records, "King", settings={"civs": 2}, finished=True, scores=scores)
        self.assertEqual((r.end, r.score, r.rating, r.placement), (End.UNSCORED, 450, None, 2))
        landed = [metrics(570, 20, 80, "democracy"),
                  rec(571, "GAME_OVER", lines=[], spaceship_landed="Americans", space_won=False)]
        r = results.from_records("b174", "seat1", landed, "King", settings={"civs": 2}, finished=True, scores=scores)
        self.assertEqual((r.end, r.score), (End.OUTRACED, 450))      # b174 s2: a rival's landing shows no score
        stale = [{**scores[0], "turn": 500}]
        r = results.from_records("b1", "seat1", records, "King", settings={"civs": 2}, finished=True, scores=stale)
        self.assertEqual((r.end, r.score), (End.UNSCORED, None))


if __name__ == "__main__":
    unittest.main()
