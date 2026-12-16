"""Unit tests for the census of the screen (census.py) and the window kinds it rests on, from recorded window lists.

b1204 s1 t378: the bot server read a dialog "?" for 40 minutes whose two buttons were the map window's zoom buttons
(a gone dialog's memory). The map was taken for a dialog, the game for waiting on a decision, and nothing moved while a
Trireme waited for orders. `windows_b1204_phantom.json` is that window list and that dialog record.

    python3 -m unittest discover -s python -t python
"""
from __future__ import annotations

import time
import unittest
from typing import Any
from unittest import mock

from civ2bot import census as census_module
from civ2bot.census import Awaiting, Census, Evidence, SeenWindow, StallGuard, WindowRole, verdict
from civ2bot.player import Action, Player
from civ2bot.raw import Game, Unit
from civ2bot.screen import LayerKind, State
from civ2bot.turn import Attention
from civ2bot.words import Line

from tests.test_windows import RecordedClient

MAP, ZOOM_IN, ZOOM_OUT, STATUS, WORLD = 262286, 196780, 196782, 196744, 262278
ROLES = {131168: "-", MAP: "map", ZOOM_IN: "-", ZOOM_OUT: "-", STATUS: "status", WORLD: "world"}


class RolesClient(RecordedClient):
    """The same recording from a bot server that names the windows' roles (WINDOWS ROLES)."""

    def windows(self) -> list[dict[str, Any]]:
        return [dict(w, role=ROLES.get(w["hwnd"], "-")) for w in super().windows()]


def recorded(name: str, roles: bool = False, unit: bool = True) -> tuple[Player, RecordedClient]:
    """A Player on the recording, its turn questions answered as the b1204 screenshot showed: our move, a Trireme up
    with its moves (the status panel's "Moving Units"), Skip Turn in the Orders menu."""
    client: RecordedClient = RolesClient(name) if roles else RecordedClient(name)
    p = Player(client)                                  # type: ignore[arg-type]
    game = Game(custom_rules=0, turn=378, year=1977, active_unit=12 if unit else -1, multi_type=0, human_civ=3,
                current_civ=3, difficulty=4, barbarians=0, active_civs=0, human_civs=8, total_units=271,
                total_cities=26)
    trireme = Unit(index=12, x=10, y=30, attributes=0, type=32, owner=3, moves_spent=0, visibility=0, hp_lost=0,
                   counter=0, orders=-1, home_city=0, goto_x=-1, goto_y=-1, prev_in_stack=-1, next_in_stack=-1, id=612)
    p._raw.game = lambda: game                          # type: ignore[method-assign]
    p.active_unit = lambda: trireme if unit else None   # type: ignore[method-assign]
    p.actions = lambda: [Action("Orders", Line.SKIP_TURN, "space", 1)] if unit else []   # type: ignore[method-assign]
    texts = client._texts.get(STATUS, [])
    texts.append({"x": 80, "y": 110, "w": 90, "h": 16, "text": Line.MOVING_UNITS if unit else Line.END_OF_TURN})
    return p, client


class PhantomDialogTest(unittest.TestCase):
    """The b1204 case: no dialog stands, whatever the record says."""

    def check(self, roles: bool) -> None:
        p, _ = recorded("b1204_phantom", roles=roles)
        self.assertEqual([w.kind for w in p.windows()], ["map", "status", "world"])
        self.assertIsNone(p.dialog())
        s = p.screen()
        self.assertNotIn(LayerKind.DIALOG, [layer.kind for layer in s.layers])
        self.assertIs(s.state, State.UNIT)
        c = p.census()
        self.assertTrue(c.phantom_dialog)
        self.assertIsNone(c.dialog_section)
        self.assertIs(c.awaiting, Awaiting.UNIT)
        self.assertEqual(c.unit, 12)       # the unit's number, as world.Unit.id
        roles_seen = {w.hwnd: w.role for w in c.windows}
        self.assertEqual(roles_seen[MAP], WindowRole.MAP)
        self.assertEqual(roles_seen[ZOOM_IN], WindowRole.CONTROL)
        self.assertEqual(roles_seen[131168], WindowRole.MAIN)
        self.assertFalse(c.unknown)

    def test_an_older_bot_server_knows_the_map_by_its_shape(self) -> None:
        self.check(roles=False)

    def test_the_bot_server_names_the_map(self) -> None:
        self.check(roles=True)
        p, _ = recorded("b1204_phantom", roles=True)
        self.assertIs(next(w for w in p.windows() if w.kind == "map").evidence, Evidence.GRAPHICS)

    def test_the_map_known_before_stays_the_map(self) -> None:
        # the map seen before the record went stale is remembered by its fingerprint: no new reading needed
        p, client = recorded("map")
        self.assertEqual(p.windows()[0].kind, "map")
        phantom = RecordedClient("b1204_phantom")
        client._dialog = phantom._dialog
        self.assertEqual([w.kind for w in p.windows()], ["map", "status", "world"])
        self.assertIsNone(p.dialog())

    def test_the_end_of_turn_prompt(self) -> None:
        p, _ = recorded("b1204_phantom", roles=True, unit=False)
        c = p.census()
        self.assertIs(c.awaiting, Awaiting.END_OF_TURN)
        self.assertIsNone(c.unit)


class RealDialogTest(unittest.TestCase):
    def test_the_foreign_minister_is_a_dialog_awaiting_input(self) -> None:
        p, _ = recorded("dialog_minister")
        c = p.census()
        self.assertIs(c.awaiting, Awaiting.DIALOG)
        self.assertEqual(c.dialog_section, "REPORTFOREIGN")
        dialog = next(w for w in c.windows if w.awaits_input)
        self.assertIs(dialog.role, WindowRole.DIALOG)
        self.assertEqual(dialog.section, "REPORTFOREIGN")
        self.assertFalse(c.phantom_dialog)

    def test_the_city_window(self) -> None:
        p, _ = recorded("city")
        c = p.census()
        self.assertIs(c.awaiting, Awaiting.CITY)
        self.assertIn(WindowRole.CITY, [w.role for w in c.windows])


def seen(role: WindowRole, hwnd: int, disabled: bool = False) -> SeenWindow:
    return SeenWindow(0, hwnd, 1, "MSWindowClass", "", (0, 0, 10, 10), role, Evidence.NONE, disabled=disabled)


class VerdictTest(unittest.TestCase):
    def test_an_unknown_window_is_never_decided_over(self) -> None:
        ws = (seen(WindowRole.UNKNOWN, 5), seen(WindowRole.MAP, 2))
        self.assertEqual(verdict(ws, True, 7, True, True, False, False), (Awaiting.UNKNOWN, 5))

    def test_a_report_over_a_dialog_is_closed_first(self) -> None:
        ws = (seen(WindowRole.REPORT, 4), seen(WindowRole.DIALOG, 3), seen(WindowRole.MAP, 2))
        self.assertEqual(verdict(ws, True, None, False, False, False, False), (Awaiting.REPORT, 4))

    def test_a_dialog_over_a_window_that_takes_no_input(self) -> None:
        ws = (seen(WindowRole.REPORT, 4, disabled=True), seen(WindowRole.DIALOG, 3))
        self.assertEqual(verdict(ws, True, None, False, False, False, False), (Awaiting.DIALOG, 3))

    def test_the_turn_with_only_the_map(self) -> None:
        ws = (seen(WindowRole.MAP, 2), seen(WindowRole.STATUS, 3))
        self.assertEqual(verdict(ws, True, 9, False, True, False, False)[0], Awaiting.UNIT)
        self.assertEqual(verdict(ws, True, None, False, False, True, False)[0], Awaiting.END_OF_TURN)
        self.assertEqual(verdict(ws, True, None, False, False, False, True)[0], Awaiting.VIEWING)
        self.assertEqual(verdict(ws, True, None, False, False, False, False)[0], Awaiting.IDLE)
        self.assertEqual(verdict(ws, False, None, False, False, False, False)[0], Awaiting.OTHERS)


class FakeClient:
    def __init__(self) -> None:
        self.count = 5

    def changes(self) -> int:
        return self.count

    def dialog(self) -> tuple[int, int, str]:
        return 1, 0, "?"

    def settled(self, still_ms: int = 100, timeout: float = 5.0) -> bool:
        return True


class FakePlayer:
    def __init__(self, awaiting: Awaiting) -> None:
        self.client = FakeClient()
        self._raw = mock.Mock()
        self._raw.game.return_value = mock.Mock(turn=378, current_civ=3, active_unit=12)
        self.awaiting = awaiting
        self.censuses = 0

    def active_unit(self) -> None:
        return None

    section: str | None = None

    def census(self) -> Census:
        self.censuses += 1
        return Census((seen(WindowRole.MAP, 2),), self.awaiting, dialog_section=self.section,
                      unit=612 if self.awaiting is Awaiting.UNIT else None)


class StallGuardTest(unittest.TestCase):
    def run_for(self, p: FakePlayer, seconds: float, a: Attention = Attention.DECISION) -> Attention:
        guard = StallGuard(p)                            # type: ignore[arg-type]
        clock = [1000.0]
        out = a
        with mock.patch.object(time, "monotonic", lambda: clock[0]):
            while clock[0] < 1000.0 + seconds:
                out = guard.observe(a)
                clock[0] += 1.0
        return out

    def test_no_census_before_ten_seconds(self) -> None:
        p = FakePlayer(Awaiting.UNIT)
        self.assertIs(self.run_for(p, 9), Attention.DECISION)
        self.assertEqual(p.censuses, 0)

    def test_a_unit_waiting_overrules_a_decision_with_no_dialog(self) -> None:
        p = FakePlayer(Awaiting.UNIT)
        self.assertIs(self.run_for(p, 12), Attention.UNIT)
        self.assertEqual(p.censuses, 1)

    def test_a_dialog_waiting_on_another_player_is_no_decision(self) -> None:
        """b019 s1 t254: "Awaiting Opponent's Response..." (PARLEYWAITING) up for minutes while another seat's audience
        was refused again and again - its only button aborts, so the reading "waiting" stands; another dialog is
        still taken as the decision it is."""
        p = FakePlayer(Awaiting.DIALOG)
        p.section = "PARLEYWAITING"
        self.assertIs(self.run_for(p, 12, Attention.WAITING), Attention.WAITING)
        p = FakePlayer(Awaiting.DIALOG)
        p.section = "BADBUILD"
        self.assertIs(self.run_for(p, 12, Attention.WAITING), Attention.DECISION)

    def test_the_game_moving_is_no_stall(self) -> None:
        p = FakePlayer(Awaiting.UNIT)
        guard = StallGuard(p)                            # type: ignore[arg-type]
        clock = [1000.0]
        with mock.patch.object(time, "monotonic", lambda: clock[0]):
            for _ in range(30):
                p.client.count += 1                      # a change every second
                guard.observe(Attention.DECISION)
                clock[0] += 1.0
        self.assertEqual(p.censuses, 0)

    def test_an_unknown_window_escalates_and_presses_nothing(self) -> None:
        p = FakePlayer(Awaiting.UNKNOWN)
        asked: list[str] = []
        with mock.patch.object(census_module, "ON_UNKNOWN", lambda c, stage: asked.append(stage)):
            self.assertIs(self.run_for(p, 12), Attention.DECISION)      # the reading left as it was
            self.assertEqual(asked, ["screenshot"])
            self.assertEqual(p.censuses, 2)                              # read again before asking
            asked.clear()
            self.run_for(p, census_module.LAST_RESORT_SECONDS + 30)
            self.assertEqual(asked, ["screenshot", "last resort"])

    def test_an_observer_takes_no_census(self) -> None:
        # pass 653: the referee follows each seat through a TurnKeeper of its own; the seat's bot planning 10 s
        # between moves read as a stall there (six censuses in b1197 / b1203 / b1206 / b1207 within four minutes)
        from civ2bot.turn import TurnKeeper
        p = FakePlayer(Awaiting.UNIT)
        keeper = TurnKeeper(p)                           # type: ignore[arg-type]
        keeper.guard_stalls = False
        keeper._guard = StallGuard(p)                    # type: ignore[arg-type]
        clock = [1000.0]
        with mock.patch.object(time, "monotonic", lambda: clock[0]), \
                mock.patch.object(TurnKeeper, "_attention", lambda self: Attention.DECISION):
            for _ in range(30):
                self.assertIs(keeper.attention(), Attention.DECISION)
                clock[0] += 1.0
        self.assertEqual(p.censuses, 0)
        keeper.guard_stalls = True                       # a player who plays: the same stand still is a stall
        with mock.patch.object(time, "monotonic", lambda: clock[0]), \
                mock.patch.object(TurnKeeper, "_attention", lambda self: Attention.DECISION):
            for _ in range(15):
                keeper.attention()
                clock[0] += 1.0
        self.assertEqual(p.censuses, 1)


if __name__ == "__main__":
    unittest.main()
