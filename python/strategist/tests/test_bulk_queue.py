"""tools/bulk.py's reprise queue: reprises ahead of new campaign matches, an on/off pair started together."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import ModuleType


def bulk_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bulk_tool", Path(__file__).parents[3] / "tools" / "bulk.py")
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def entry(name: str, save: str, seats: int = 1) -> dict:
    return {"name": name, "seats": seats, "env": {},
            "args": ["--port-base", "8600", "--save", save, "--judged", "bots/strategist", "--turns", "150"]}


class ReprisesFirst(unittest.TestCase):
    def setUp(self) -> None:
        self.bulk = bulk_tool()

    def test_a_new_campaign_match_leaves_the_reserved_seats_to_the_queue(self) -> None:
        """h253a, h252c, h252d waited hours at 14 of 14 games: 13 campaign seats and one reprise."""
        room = self.bulk.campaign_room
        self.assertTrue(room(8, 0, 3, 14, 3))      # 11 of the 11 the campaign may take
        self.assertFalse(room(9, 0, 3, 14, 3))     # 12: into the reprises' share
        self.assertTrue(room(9, 0, 3, 14, 0))      # without a reserve, the whole cap as before

    def test_reprises_count_against_the_campaign_only_beyond_the_reserve(self) -> None:
        """Pass 294: 9 campaign seats and a 2-game reprise pair left no room for a 2-seat match - the pair was counted
        against the campaign's 11 instead of the 3 kept for it."""
        room = self.bulk.campaign_room
        self.assertTrue(room(9, 2, 2, 14, 3))      # the pair within the reserve: the campaign's 11 are its own
        self.assertTrue(room(8, 3, 3, 14, 3))      # the reserve full
        self.assertFalse(room(10, 4, 1, 14, 3))    # 4 reprise games: the one beyond the reserve takes a campaign seat
        self.assertTrue(room(9, 4, 1, 14, 3))      # ... so 10 campaign seats are the most beside them
        self.assertFalse(room(10, 0, 3, 14, 3))    # no reprise running: still only 11 for the campaign

    def test_a_resumed_match_keeps_its_seats_while_its_games_are_down(self) -> None:
        """b001's resume showed 4 campaign games of 11 for a minute; b004 started into its seats, and the H134 pair
        then waited behind a full cap."""
        games = self.bulk.campaign_games
        running = {"b001": {"settings": {"bots": ["s"] * 7}}, "b003": {"settings": {"bots": ["s"] * 4}}}
        self.assertEqual(games(4, running, []), 11)              # b001's games down in its resume
        self.assertFalse(self.bulk.campaign_room(games(4, running, []), 0, 2, 14, 3))
        self.assertEqual(games(11, running, ["b001"]), 11)       # b001 paused: its frozen games are not seen
        self.assertEqual(games(4, running, ["b001"]), 4)
        self.assertEqual(games(12, running, []), 12)             # more seen than booked: what is seen

    def test_the_queue_counts_a_resuming_matchs_seats(self) -> None:
        """The queue's head - a reprise, or the reference series' run that goes ahead of everything - is counted
        against the campaign's booked seats: started into a resuming match's games, it would take the machine past
        the cap once they came back."""
        one = [entry("bk1", "w1-t000.net")]
        self.assertEqual(self.bulk.queue_games((4, 2), 11), 13)     # b001's 7 games down in its resume
        self.assertFalse(self.bulk.group_fits(self.bulk.queue_games((4, 3), 11), one, 14, 16.0, 2.0))
        self.assertTrue(self.bulk.group_fits(self.bulk.queue_games((4, 2), 11), one, 14, 16.0, 2.0))
        self.assertEqual(self.bulk.queue_games((12, 1), 11), 13)    # more seen than booked: what is seen
        self.assertIsNone(self.bulk.queue_games(None, 11))

    def test_a_match_too_large_for_the_room_trades_seats_with_the_next(self) -> None:
        """Match 21 wanted 7 seats beside b017's 6 and the reserve: the campaign stood at one match for a day."""
        swap = self.bulk.swap_seats
        cycle = [7, 1, 4, 2]
        room = 5
        def fits(k: int) -> bool:
            return k <= room
        self.assertEqual(swap(0, cycle, None, fits, 100.0), (1, {"n": 1, "seats": 7, "since": 100.0}))
        owed = {"n": 1, "seats": 7, "since": 100.0}
        self.assertEqual(swap(1, cycle, owed, fits, 200.0), (4, {"n": 2, "seats": 7, "since": 100.0}))   # on again
        self.assertIsNone(swap(1, cycle, owed, fits, 100.0 + self.bulk.SWAP_WAIT_S + 1))    # waited long: its room
        room = 7
        self.assertEqual(swap(1, cycle, owed, fits, 200.0), (7, None))              # the count passed on, taken
        self.assertEqual(swap(2, cycle, None, fits, 200.0), (4, None))              # the cycle as it was
        room = 0
        self.assertIsNone(swap(0, cycle, None, fits, 100.0))                         # nothing fits: wait
        room = 1
        self.assertIsNone(swap(3, cycle, None, fits, 100.0))                         # the next is larger: no trade

    def test_an_on_off_pair_on_one_save_starts_together(self) -> None:
        queue = [entry("h252c", "b812-auto-t250.net"), entry("h253a", "b826-auto-t250.net"),
                 entry("h252d", "b812-auto-t250.net")]
        self.assertEqual([e["name"] for e in self.bulk.next_group(queue)], ["h252c", "h252d"])
        self.assertEqual([e["name"] for e in self.bulk.next_group(queue[1:])], ["h253a"])
        # two comparisons from one save: each its own group
        two = [entry("h151s1a", "b014-auto-t275.net"), entry("h151s1b", "b014-auto-t275.net"),
               entry("h149s2a", "b014-auto-t275.net"), entry("h149s2b", "b014-auto-t275.net")]
        self.assertEqual([e["name"] for e in self.bulk.next_group(two)], ["h151s1a", "h151s1b"])
        self.assertEqual([e["name"] for e in self.bulk.next_group(two[2:])], ["h149s2a", "h149s2b"])
        self.assertEqual(self.bulk.next_group([]), [])
        unsaved = {"name": "h1", "seats": 1, "env": {}, "args": ["bots/strategist"]}
        self.assertEqual(self.bulk.next_group([unsaved, dict(unsaved, name="h2")]), [unsaved])   # no save: alone

    def test_a_targeted_pair_without_a_save_starts_together(self) -> None:
        """i002a started alone at 04:25 and i002b two hours later: a targeted pair is a new world, no save to match."""
        def arm(name: str, pair: str) -> dict[str, object]:
            return {"name": name, "seats": 3, "env": {}, "pair": pair, "args": ["--turns", "305", "bots/strategist"]}
        queue = [arm("i002a", "i002"), arm("i003a", "i003"), arm("i002b", "i002"), arm("i003b", "i003")]
        self.assertEqual([e["name"] for e in self.bulk.next_group(queue)], ["i002a", "i002b"])
        self.assertEqual([e["name"] for e in self.bulk.next_group([queue[1], queue[3]])], ["i003a", "i003b"])
        pair = self.bulk.next_group(queue)
        self.assertFalse(self.bulk.group_fits(9, pair, 14, 16.0, 2.0))    # room for one arm only: neither starts
        self.assertTrue(self.bulk.group_fits(8, pair, 14, 16.0, 2.0))     # both arms' 6 seats free

    def test_a_pair_waits_until_both_arms_fit(self) -> None:
        pair = [entry("h252c", "b812-auto-t250.net"), entry("h252d", "b812-auto-t250.net")]
        fits = self.bulk.group_fits
        self.assertFalse(fits(13, pair, 14, 8.0, 2.0))     # room for one arm only: neither starts
        self.assertTrue(fits(12, pair, 14, 8.0, 2.0))      # the reserved share is the queue's: up to the whole cap
        self.assertFalse(fits(12, pair, 14, 3.5, 2.0))     # 1.8 GB for the two leaves less than the reserve
        self.assertFalse(fits(None, pair, 14, 8.0, 2.0))   # the engine does not answer

    def test_the_save_is_read_in_either_spelling(self) -> None:
        self.assertEqual(self.bulk.save_of({"args": ["--save=b1-auto-t9.net", "x"]}), "b1-auto-t9.net")
        self.assertEqual(self.bulk.save_of(entry("h", "b2-auto-t250.net")), "b2-auto-t250.net")
        self.assertIsNone(self.bulk.save_of({"args": ["bots/strategist"]}))


class RepriseStock(unittest.TestCase):
    """Pass 555: the save pattern took only b plus three digits, so no reprise went on from b1000 or later."""

    def setUp(self) -> None:
        self.bulk = bulk_tool()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.bulk.ROOT = Path(self.dir.name)
        (self.bulk.ROOT / "saves").mkdir()
        for name in ["b998-auto-t250.net", "b998-auto-t320.net", "b1150-auto-t300.net", "b1150-auto-t370.net",
                     "b1153-auto-t340.net", "b1153-auto-t400.net"]:
            (self.bulk.ROOT / "saves" / name).write_bytes(b"")
        plain = {"difficulty": "Prince", "rules": None}
        self.state: dict = {"matches": {"b998": {"settings": plain}, "b1150": {"settings": plain},
                                        "b1153": {"settings": dict(plain, rules="simplified-combat")}}}

    def test_a_save_of_b1000_or_later_is_taken(self) -> None:
        import random
        s = self.bulk.reprise(self.state, random.Random(1))
        self.assertEqual((s["source"], s["save"]), ("b1150", "b1150-auto-t300.net"))
        self.assertEqual(s["difficulty"], "Prince")            # the save's level, as before

    def test_a_simplified_combat_match_is_still_left_out(self) -> None:
        import random
        self.state["reprises"] = {"b1150": 1}
        s = self.bulk.reprise(self.state, random.Random(1))
        self.assertEqual(s["source"], "b998")


class StartCutShort(unittest.TestCase):
    """Pass 260: the service stopped mid-start left h257a playing unmarked and both arms still queued."""

    def setUp(self) -> None:
        self.bulk = bulk_tool()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.bulk.BULK = Path(self.dir.name)
        self.bulk.QUEUE = self.bulk.BULK / "queue.json"
        self.downs: list[str] = []
        self.bulk.subprocess.call = lambda cmd, **kw: self.downs.append(cmd[cmd.index("--game-name") + 1]) or 0

    def starting(self, e: dict) -> None:
        (self.bulk.BULK / e["name"]).mkdir()
        (self.bulk.BULK / e["name"] / self.bulk.REPRISE_MARK).write_text(json.dumps({"starting": 5.0, "entry": e}))

    def mark(self, name: str) -> dict:
        return dict(json.loads((self.bulk.BULK / name / self.bulk.REPRISE_MARK).read_text()))

    def test_a_start_that_went_through_is_adopted_and_one_cut_short_queued_again_first(self) -> None:
        a, b, c = entry("h257a", "b1-auto-t380.net"), entry("h257b", "b1-auto-t380.net"), entry("h260a", "b2-auto-t250.net")
        self.bulk.write_queue([c])
        self.starting(a)
        self.starting(b)
        states = {"civ2-h257a-referee": "running", "civ2-h257a-game1": "running", "civ2-h257a-bot1": "exited",
                  "civ2-h257b-referee": "running", "civ2-h257b-game1": "created"}      # h257b: no bot yet
        done = self.bulk.reconcile_reprises(states)
        self.assertEqual(done, [("h257a", "adopted"), ("h257b", "queued again")])
        self.assertEqual(self.mark("h257a")["started"], 5.0)
        self.assertEqual(self.mark("h257a")["entry"]["name"], "h257a")    # kept: its result is filed from it
        self.assertFalse((self.bulk.BULK / "h257b" / self.bulk.REPRISE_MARK).exists())
        self.assertEqual([e["name"] for e in self.bulk.queued()], ["h257b", "h260a"])
        self.assertEqual(self.downs, ["h257b"])                  # its half-made containers taken down first
        self.assertEqual(self.bulk.reconcile_reprises(states), [])   # settled: nothing the second time

    def test_a_started_mark_and_a_queued_name_are_left_alone(self) -> None:
        a = entry("h1", "b1-auto-t9.net")
        (self.bulk.BULK / "h0").mkdir()
        (self.bulk.BULK / "h0" / self.bulk.REPRISE_MARK).write_text(json.dumps({"started": 1.0}))   # the old shape
        self.bulk.write_queue([a])
        self.starting(a)
        self.assertEqual(self.bulk.reconcile_reprises({}), [("h1", "queued again")])
        self.assertEqual([e["name"] for e in self.bulk.queued()], ["h1"])      # not twice
        self.assertEqual(self.downs, [])                                       # nothing of it to take down
        self.assertEqual(self.mark("h0"), {"started": 1.0})

    def test_the_whole_group_leaves_the_queue_before_any_start(self) -> None:
        pair = [entry("h2a", "b3-auto-t9.net"), entry("h2b", "b3-auto-t9.net")]
        self.bulk.write_queue(pair + [entry("h3", "b4-auto-t9.net")])
        seen: list[tuple[list[str], dict]] = []

        def start(cmd: list[str], **kw: object) -> int:
            name = cmd[cmd.index("--game-name") + 1]
            seen.append(([e["name"] for e in self.bulk.queued()], self.mark(name)))
            return 0 if name == "h2a" else 1
        self.bulk.subprocess.call = start
        self.bulk.games_running = lambda: 0
        self.bulk.games_split = lambda: (0, 0)                  # not the machine's own games (a full cap failed it)
        self.bulk.mem_available_gb = lambda: 64.0
        self.bulk.library = lambda: Path("/nowhere")
        self.bulk.log = lambda msg: None
        self.assertTrue(self.bulk.start_queued(14, 2.0))         # h3 still waits
        self.assertEqual(seen[0][0], ["h3"])                     # both arms out before the first start
        self.assertIn("starting", seen[1][1])                    # h2b marked while h2a started
        self.assertEqual(set(self.mark("h2a")), {"started", "entry"})
        self.assertFalse((self.bulk.BULK / "h2b" / self.bulk.REPRISE_MARK).exists())   # failed: as before, dropped

    def test_a_start_under_way_holds_its_ports(self) -> None:
        """t219p016b was given the ports of t219p015b, out of the queue and not yet up."""
        e = entry("p15b", "/s/x-t100.sav")
        (self.bulk.BULK / "p15b").mkdir(parents=True, exist_ok=True)
        mark = self.bulk.BULK / "p15b" / self.bulk.REPRISE_MARK
        mark.write_text(json.dumps({"starting": 5.0, "entry": e}))
        self.assertEqual(self.bulk.starts_under_way(), [e])
        self.assertIsNotNone(self.bulk.ports_clash(entry("p16b", "/s/y-t100.sav"), self.bulk.starts_under_way()))
        mark.write_text(json.dumps({"started": 6.0, "entry": e}))      # up: its ports are seen in use
        self.assertEqual(self.bulk.starts_under_way(), [])


class DeployReach(unittest.TestCase):
    def test_a_deploy_reaches_the_queued_reprises_beside_the_campaign(self) -> None:
        """c001a / c001b (a targeted pair) stayed on the copy they began on across two deploys."""
        bulk = bulk_tool()
        with tempfile.TemporaryDirectory() as tmp:
            bulk.BULK = Path(tmp)
            for name, mark in (("c001a", bulk.REPRISE_MARK), ("c001b", bulk.REPRISE_MARK),
                               ("h001a", bulk.REPRISE_MARK + ".done"), ("b001", None)):
                (Path(tmp) / name).mkdir()
                if mark:
                    (Path(tmp) / name / mark).write_text(json.dumps({"started": 1.0}))
            self.assertEqual(bulk.reprises_started(), ["c001a", "c001b"])     # one done and taken down is not
        matches = {"b001": {"settings": {}}, "b002": {"settings": {}, "finished": 5.0}, "b003": {"settings": {}}}
        self.assertEqual(bulk.deploy_names(matches, ["c001a", "c001b"]), ["b001", "b003", "c001a", "c001b"])
        self.assertEqual(bulk.deploy_names(matches, []), ["b001", "b003"])

    def test_a_deploy_leaves_a_seats_own_library_alone(self) -> None:
        """A seat started with --seat-library (an older bot on its era's copy) keeps it; the rest move to the new."""
        bulk = bulk_tool()
        lib = bulk.LIBRARY_IN_IMAGE
        old_copy = f"{bulk.CODE}/20261201-000000-abc1234/civ2bot"
        own = "/somewhere/versions/1001/civ2bot"
        spec = {"services": {"referee": {"volumes": [f"{old_copy}:{lib}:ro"]},
                             "bot1": {"volumes": ["/bot:/bot:ro", f"{own}:{lib}:ro,z"]},
                             "bot2": {"volumes": [f"{old_copy}:{lib}:ro"]}}}
        with tempfile.TemporaryDirectory() as tmp:
            compose = Path(tmp) / "m-compose.json"
            compose.write_text(json.dumps(spec))
            new = Path(f"{bulk.CODE}/20261206-000000-def5678/civ2bot")
            got = bulk.point_at(compose, new)
        self.assertEqual(got["services"]["referee"]["volumes"], [f"{new}:{lib}:ro"])
        self.assertEqual(got["services"]["bot1"]["volumes"], ["/bot:/bot:ro", f"{own}:{lib}:ro,z"])
        self.assertEqual(got["services"]["bot2"]["volumes"], [f"{new}:{lib}:ro"])
        self.assertTrue(bulk.own_library(got["services"]["bot1"]))
        self.assertFalse(bulk.own_library(got["services"]["bot2"]))


    def test_a_deploy_confirms_the_seats_it_restarted(self) -> None:
        """The seats made anew were listed for confirmation only where some seat of the match was stopped: a deploy
        with every bot running never said "N of M seats confirmed"."""
        from types import SimpleNamespace
        from unittest import mock
        bulk = bulk_tool()
        lib = bulk.LIBRARY_IN_IMAGE
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arena").mkdir()
            dest = root / "code" / "20261216-000000-abc1234" / "civ2bot"
            dest.mkdir(parents=True)
            old = root / "code" / "20261215-000000-def5678" / "civ2bot"
            (root / "arena" / "b001-compose.json").write_text(json.dumps(
                {"services": {"bot1": {"volumes": [f"{old}:{lib}:ro"]}, "bot2": {"volumes": [f"{old}:{lib}:ro"]}}}))
            confirmed: list[list[tuple[str, int]]] = []
            logged: list[str] = []
            fake = SimpleNamespace(call=lambda *a, **k: 0, DEVNULL=None,
                                   run=lambda *a, **k: SimpleNamespace(stdout=""))
            with mock.patch.multiple(bulk, ROOT=root, CODE=root / "code", subprocess=fake,
                                     copy_library=lambda: dest, load_state=lambda: {"matches": {"b001": {"settings": {}}}},
                                     reprises_started=lambda: [], container_running=lambda c: True,
                                     mounted=lambda c: str(dest), stale_dll=lambda n: "",
                                     confirm_build=lambda seats, build, since: confirmed.append(list(seats)) or [],
                                     log=logged.append), mock.patch("builtins.print"):
                self.assertEqual(bulk.deploy(SimpleNamespace(only_new=False)), 0)
        self.assertEqual(confirmed, [[("b001", 1), ("b001", 2)]])
        self.assertIn("2 of 2 seats confirmed it", logged[-1])


class RepriseDone(unittest.TestCase):
    def test_a_reprise_is_done_only_while_its_referee_still_runs(self) -> None:
        """Pass 315: a reboot exits every bot with 0 and the referee with them - h314a was taken down at t216 of t240."""
        bulk = bulk_tool()
        lines = ["civ2-h1-bot1 exited 0", "civ2-h1-referee running 0", "civ2-h1-game1 running 0",
                 "civ2-h2-bot1 exited 0", "civ2-h2-referee exited 0", "civ2-h2-game1 exited 143",
                 "civ2-h3-bot1 exited 137", "civ2-h3-referee running 0",
                 "civ2-b9-bot1 exited 0", "civ2-b9-referee running 0",
                 "civ2-h4-bot1 exited 0", "civ2-h4-referee exited 0", "civ2-h4-game1 running 0"]
        self.assertEqual(bulk.done_of(lines, {"h1", "h2", "h3", "h4"}), ["h1", "h4"])   # h4: a game over (pass 318)
        # a reprise loaded past its game's end: the referee gone, the bots exited 1 - done; a bot exited 1 while the
        # referee runs is a seat the supervisor starts again - not done
        lines = ["civ2-h5-bot1 exited 1", "civ2-h5-referee exited 0", "civ2-h5-game1 running 0",
                 "civ2-h6-bot1 exited 1", "civ2-h6-referee running 0", "civ2-h6-game1 running 0",
                 "civ2-h7-bot1 running 0", "civ2-h7-bot2 exited 1", "civ2-h7-referee exited 0", "civ2-h7-game1 running 0"]
        self.assertEqual(bulk.done_of(lines, {"h5", "h6", "h7"}), ["h5"])


class RepriseStopped(unittest.TestCase):
    """The nightly power-off: the service resumed the campaign's matches, while bk1211w3 and h188s1a/b stood dead."""

    def setUp(self) -> None:
        self.bulk = bulk_tool()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.bulk.BULK = Path(self.dir.name) / "bulk"
        self.bulk.ROOT = Path(self.dir.name)
        self.bulk.BULK.mkdir()
        (self.bulk.ROOT / "saves").mkdir()
        self.calls: list[tuple[str, str]] = []

    def started(self, name: str, **more: object) -> None:
        (self.bulk.BULK / name).mkdir()
        (self.bulk.BULK / name / self.bulk.REPRISE_MARK).write_text(
            json.dumps({"started": 5.0, "entry": entry(name, "b1-auto-t250.sav")} | more))

    def test_only_a_started_reprise_with_nothing_running_is_stopped(self) -> None:
        marks = {"h1": {"started": 1.0}, "h2": {"started": 1.0}, "h3": {"starting": 1.0}, "h4": {"started": 1.0},
                 "h5": {"started": 1.0, "finished": 2.0}}
        states = {"civ2-h1-game1": "exited", "civ2-h1-referee": "exited", "civ2-h1-bot1": "exited",
                  "civ2-h2-game1": "running", "civ2-h2-referee": "exited",     # a game over: its own take-down's
                  "civ2-h3-game1": "exited",                                   # a start cut short: reconcile's
                  "civ2-h5-game1": "exited",
                  "civ2-h11-game1": "running"}                                 # another match's name begins alike
        self.assertEqual(self.bulk.stopped_reprises(marks, states), ["h1"])   # h4: taken down already

    def test_own_saves_are_the_matchs_not_its_starting_save(self) -> None:
        files = ["h1-auto-t255.sav", "h1-auto-t260-2.sav", "h11-auto-t300.sav", "b1-auto-t250.sav", "h1-auto-t5.txt"]
        self.assertEqual(self.bulk.own_saves("h1", files), ["h1-auto-t255.sav", "h1-auto-t260-2.sav"])
        self.assertEqual(self.bulk.own_saves("h2", files), [])

    def test_resumed_with_a_save_of_its_own_and_filed_without_one(self) -> None:
        """bk1211w3 (saves to t220) resumed on its pinned library; h188s1a (killed at t251 of a t250 start) filed."""
        self.started("bk1")
        self.started("h1")
        (self.bulk.ROOT / "saves" / "bk1-auto-t220.sav").write_text("")

        def call(cmd: list[str], **kw: object) -> int:
            name = cmd[cmd.index("--game-name") + 1]
            self.calls.append((cmd[2], name))
            return 0 if cmd[2] == "down" or name == "bk1" else 1      # arena.py resume: 1 with no save of its own
        self.bulk.subprocess.call = call
        states = {f"civ2-{n}-{c}": "exited" for n in ("bk1", "h1") for c in ("game1", "referee", "bot1")}
        done = self.bulk.revive_reprises(states)
        self.assertEqual(done, [("bk1", "resumed"), ("h1", "stopped before a save of its own")])
        self.assertEqual(self.calls, [("resume", "bk1"), ("resume", "h1"), ("down", "h1")])
        mark = json.loads((self.bulk.BULK / "bk1" / self.bulk.REPRISE_MARK).read_text())
        self.assertEqual((mark["started"], mark["resumed"], mark["entry"]["name"]), (5.0, 1, "bk1"))
        self.assertFalse((self.bulk.BULK / "h1" / self.bulk.REPRISE_MARK).exists())
        filed = json.loads((self.bulk.BULK / "h1" / self.bulk.REPRISE_DONE).read_text())
        self.assertEqual(filed["stopped"], "stopped before a save of its own")
        self.assertIn("finished", filed)
        # the next start finds the resumed one running and the filed one gone: nothing more
        states = {"civ2-bk1-game1": "running", "civ2-bk1-referee": "running"}
        self.assertEqual(self.bulk.revive_reprises(states), [])


if __name__ == "__main__":
    unittest.main()


class QueuedResults(unittest.TestCase):
    """A queued match files its result like a campaign match: c001a / c001b ended with no row, and their places were
    read from the referee's score by hand."""
    def setUp(self) -> None:
        self.bulk = bulk_tool()

    def test_the_start_arguments_read_as_a_matchs_settings(self) -> None:
        s = self.bulk.start_settings(["--turns", "305", "--save-every", "5", "--difficulty", "Prince", "--civs", "7",
                                      "--world-size=Normal", "--port-base", "8600", "--judged", "bots/strategist",
                                      "bots/strategist"])
        self.assertEqual((s["difficulty"], s["civs"], s["world_size"], s["turns"], s["judged"]),
                         ("Prince", 7, "Normal", 305, True))
        self.assertEqual(s["bots"], ["bots/strategist"] * 2)
        self.assertNotIn("save", s)

    def test_a_targeted_match_is_booked_with_its_series_and_arm(self) -> None:
        start = ["--turns", "305", "--difficulty", "King", "--civs", "7"]
        entry = {"name": "f002a", "seats": 1, "pair": "f002", "args": [*start, "bots/strategist"],
                 "env": {"CIV2BOT_FIRST_OUT_FREE": "on", "CIV2BOT_AB_SALT": "f002"}}
        filed = {"spec": "republic", "hypothesis": "H136", "arm": "on", "difficulty": "King", "settings": start}
        books = self.bulk.books_of({"started": 100.0, "entry": entry, "finished": 900.0}, filed, None)
        s = books["settings"]
        self.assertEqual(s["targeted"], {"spec": "republic", "hypothesis": "H136", "arm": "on"})
        self.assertEqual((s["difficulty"], s["civs"], s["stopped_at"], len(s["bots"])), ("King", 7, 305, 1))
        self.assertEqual((books["started"], books["finished"], books["queued"]), (100.0, 900.0, True))
        # a mark written before the entry was kept in it: the series' row says the settings, the seats are the series'
        old = self.bulk.books_of({"started": 100.0}, filed, 950.0)
        self.assertEqual((old["settings"]["difficulty"], len(old["settings"]["bots"]), old["finished"]),
                         ("King", 1, 950.0))
        self.assertEqual(old["settings"]["targeted"]["arm"], "on")
        self.assertNotIn("finished", self.bulk.books_of({"started": 100.0, "entry": entry}, filed, None))

    def test_a_reprise_from_a_save_is_no_new_world(self) -> None:
        books = self.bulk.books_of({"started": 5.0, "entry": entry("h1", "b812-auto-t250.net")}, None, 9.0)
        self.assertEqual(books["settings"]["save"], "b812-auto-t250.net")
        self.assertEqual(books["settings"]["stopped_at"], 400)  # --turns counts from the save's turn
        unnamed = self.bulk.books_of({"started": 5.0, "entry": entry("h2", "lab-city.sav")}, None, 9.0)
        self.assertNotIn("stopped_at", unnamed["settings"])      # a save whose name says no turn: not known
        self.assertNotIn("targeted", books["settings"])
        self.assertIsNone(self.bulk.books_of({"started": 5.0}, None, 9.0))   # nothing says how it was started

    def test_an_arm_series_takes_its_switch_from_the_registry(self) -> None:
        spec = self.bulk.arm_series("h200")
        self.assertEqual((spec["hypothesis"], spec["switch"], spec["prefix"], spec["seats"], spec["turns"]),
                         ("H200", "CIV2BOT_COVER_SHARE", "t200p", 1, 305))
        self.assertEqual(spec["world"], self.bulk._TARGET_WORLD)
        raging = self.bulk.arm_series("H195", barbarians="raging-hordes")["world"]
        self.assertEqual(raging[raging.index("--barbarians") + 1], "raging-hordes")
        with self.assertRaises(ValueError):
            self.bulk.arm_series("H999")

    def test_a_series_start_from_a_save_counts_its_turns_from_the_saves(self) -> None:
        spec = self.bulk.arm_series("H195")
        fresh = self.bulk.target_start(spec, "King", None, None)
        self.assertEqual(self.bulk.start_settings(fresh)["difficulty"], "King")
        self.assertEqual(fresh[:2], ["--turns", "305"])
        start = self.bulk.target_start(spec, "King", Path("/s/bk1211w2-auto-t200.sav"), 305)
        self.assertEqual(start, ["--save", "/s/bk1211w2-auto-t200.sav", "--turns", "105", "--save-every", "5"])
        self.assertEqual(self.bulk.target_start(spec, "King", Path("/s/w1-t000.sav"), None)[2:4], ["--turns", "305"])
        with self.assertRaises(ValueError):                                    # a stop before the save's turn
            self.bulk.target_start(spec, "King", Path("/s/bk1211w2-auto-t200.sav"), 150)

    def test_a_saves_level_and_rules_are_its_matchs(self) -> None:
        books = {"b063": {"settings": {"difficulty": "Prince", "rules": "bloodlust"}}}
        self.assertEqual(self.bulk.save_level(Path("/s/b063-auto-t200.sav"), books), ("Prince", "bloodlust"))
        self.assertEqual(self.bulk.save_level(Path("/s/w1-t000.sav"), books), (None, ""))
        self.assertEqual(self.bulk.save_level(Path("/s/bk1211w2-auto-t200.sav"), books), (None, ""))

    def test_an_arm_series_from_a_save_is_filed_and_booked_with_its_stop(self) -> None:
        spec = self.bulk.arm_series("H200")
        start = self.bulk.target_start(spec, "King", Path("/s/w2-t000.sav"), 305)
        row = self.bulk.target_row("H200", spec, "off", "King", start, "")
        self.assertEqual((row["spec"], row["hypothesis"], row["arm"], row["difficulty"], row["seats"]),
                         ("H200", "H200", "off", "King", 1))
        self.assertNotIn("rules", row)
        books = self.bulk.books_of({"started": 100.0}, row, 900.0)       # a mark without its entry: the row says all
        s = books["settings"]
        self.assertEqual((s["stopped_at"], len(s["bots"]), s["difficulty"]), (305, 1, "King"))
        self.assertEqual(s["targeted"], {"spec": "H200", "hypothesis": "H200", "arm": "off"})
        late = self.bulk.target_start(spec, "King", Path("/s/bk1209w4-auto-t200.sav"), 305)
        self.assertEqual(self.bulk.books_of({"started": 1.0}, self.bulk.target_row("H195", spec, "on", "King", late,
                                                                                   "bloodlust"), None)
                         ["settings"]["stopped_at"], 305)

    def test_target_queues_pairs_on_one_start_and_files_both_halves(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            bulk, root = self.bulk, Path(d)
            save = root / "w3-t000.sav"
            save.write_bytes(b"x")
            bulk.BULK, bulk.STATE, bulk.QUEUE = root, root / "campaign.json", root / "queue.json"
            bulk.TARGETED_FILE = root / "targeted.json"
            bulk.STATE.write_text(json.dumps({"matches": {}}))
            bulk.free_port = lambda port: True
            bulk.print = lambda *a, **k: None
            args = bulk.argparse.Namespace(spec=None, arm="H200", save=str(save), turns=305, level=None,
                                           barbarians=None, pairs=1)
            self.assertEqual(bulk.target(args), 2)                    # a save of no match known: its level is wanted
            args.level = ["King"]
            self.assertEqual(bulk.target(args), 0)
            self.assertEqual(bulk.target(args), 0)                    # a second pair numbered on, on other ports
            q = bulk.queued()
            self.assertEqual([e["name"] for e in q], ["t200p001a", "t200p001b", "t200p002a", "t200p002b"])
            self.assertEqual([e["env"]["CIV2BOT_COVER_SHARE"] for e in q], ["on", "off", "on", "off"])
            self.assertEqual({e["env"]["CIV2BOT_AB_SALT"] for e in q[:2]}, {"t200p001"})
            self.assertEqual(bulk.next_group(q), q[:2])               # a pair starts together
            self.assertEqual(len({bulk.save_of(e) for e in q}), 1)
            self.assertFalse(bulk.reprise_ports(q[0]) & bulk.reprise_ports(q[2]))
            filed = bulk.targeted()
            self.assertEqual((filed["t200p001b"]["arm"], filed["t200p001b"]["difficulty"]), ("off", "King"))
            self.assertIn("--save", filed["t200p002a"]["settings"])
            args.spec = "republic"                                    # a SPEC or --arm, not both
            self.assertEqual(bulk.target(args), 2)

    def test_target_queues_the_pairs_that_fit_the_ports_and_skips_the_rest(self) -> None:
        """Pass 231: `--pairs 2` with one pair's ports free queued nothing - the second pair's "no free ports" came
        before anything was written."""
        with tempfile.TemporaryDirectory() as d:
            bulk, root = self.bulk, Path(d)
            save = root / "w3-t000.sav"
            save.write_bytes(b"x")
            bulk.BULK, bulk.STATE, bulk.QUEUE = root, root / "campaign.json", root / "queue.json"
            bulk.TARGETED_FILE = root / "targeted.json"
            bulk.STATE.write_text(json.dumps({"matches": {}}))
            busy = {p for base in bulk.TARGET_PORTS[:-2] for p in bulk.Arena("aa", base).ports(1)}   # two bases left
            bulk.free_port = lambda port: port not in busy
            bulk.print = lambda *a, **k: None
            args = bulk.argparse.Namespace(spec=None, arm="H200", save=str(save), turns=305, level=["King"],
                                           barbarians=None, pairs=2)
            self.assertEqual(bulk.target(args), 0)
            self.assertEqual([e["name"] for e in bulk.queued()], ["t200p001a", "t200p001b"])
            self.assertEqual(sorted(bulk.targeted()), ["t200p001a", "t200p001b"])
            args.pairs = 1                                            # no port left: nothing queued, nothing filed
            self.assertEqual(bulk.target(args), 2)
            self.assertEqual(len(bulk.queued()), 2)
            self.assertEqual(sorted(bulk.targeted()), ["t200p001a", "t200p001b"])

    def test_a_standing_reprise_without_a_supervisor_is_given_one(self) -> None:
        marks = {"k003a": {"started": 1.0}, "p005a": {"started": 2.0}, "p005b": {"starting": 2.0},
                 "h1": {"started": 3.0}}
        # p005b still starting, h1's game not running, p005a supervised already
        self.assertEqual(self.bulk.unsupervised(marks, {"k003a", "p005a", "p005b"}, {"p005a"}), ["k003a"])

    def test_a_queued_match_taken_down_files_its_rows_once(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            bulk, root = self.bulk, Path(d)
            bulk.BULK, bulk.RESULTS, bulk.STATE = root, root / "results.jsonl", root / "campaign.json"
            bulk.TARGETED_FILE = root / "targeted.json"
            bulk.TARGETED_FILE.write_text(json.dumps({"c001a": {"spec": "caravan", "hypothesis": "H128", "arm": "on",
                                                                "difficulty": "Prince", "settings": ["--turns", "305"]}}))
            (root / "c001a").mkdir()
            (root / "c001a" / bulk.REPRISE_DONE).write_text(json.dumps({"started": 1.0}))
            (root / "c001b").mkdir()
            (root / "c001b" / bulk.REPRISE_MARK).write_text(json.dumps({"started": 1.0}))
            filed: list[tuple[str, dict]] = []
            bulk.file_results = lambda name, m: filed.append((name, m))
            self.assertEqual(sorted(bulk.all_books()), ["c001a"])       # c001b: no series row, no entry in its mark
            self.assertEqual(bulk.file_queued(bulk.argparse.Namespace(matches=[])), 0)
            bulk.print = lambda *a, **k: None
            self.assertEqual([n for n, _ in filed], ["c001a"])
            self.assertEqual(filed[0][1]["settings"]["targeted"]["hypothesis"], "H128")
            bulk.RESULTS.write_text(json.dumps({"match": "c001a", "seat": "seat1"}) + "\n")
            bulk.file_queued(bulk.argparse.Namespace(matches=[]))
            self.assertEqual(len(filed), 1)                             # filed already



class Personas(unittest.TestCase):
    """A fresh bulk match's Strategist seats: the first standard, the second too from three, the rest a persona."""
    def setUp(self) -> None:
        self.bulk = bulk_tool()

    def test_which_seats_play_a_persona(self) -> None:
        from strategist import persona
        s = lambda *bots: {"bots": list(bots)}                         # noqa: E731
        st, other = "bots/strategist", "bots/explorer"
        self.assertEqual(self.bulk.seat_personas("b500", s(st)), {})
        self.assertEqual(set(self.bulk.seat_personas("b500", s(st, st))) - {"2"}, set())
        drawn = self.bulk.seat_personas("b501", s(st, st, st, st, other))
        self.assertTrue(set(drawn) <= {"3", "4"})                      # seats 1 and 2 standard, the other bot none
        for seat, code in drawn.items():
            self.assertEqual(persona.parse(code), persona.draw("b501", int(seat)))
        self.assertEqual(self.bulk.seat_personas("b501", dict(s(st, st, st), save="b001-auto-t200.net")), {})
        env = self.bulk.persona_environment({"personas": {"3": "peace=2"}})
        self.assertEqual(env, {"CIV2BOT_SEAT3_PERSONA": "peace=2"})
        self.assertEqual(self.bulk.persona_environment({}), {})
        # over many matches a seat past the standard ones nearly always draws one (all five knobs standard: 1 in 625)
        self.assertGreater(sum(1 for n in range(100) if "3" in self.bulk.seat_personas(f"b{n}", s(st, st, st))), 95)
