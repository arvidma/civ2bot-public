"""Unit tests for how Player reads the game's windows: the kinds it finds and how many requests that takes.

The fixtures are recorded from a running game (the window list, the dialog information and every window's screen
text): only the map, and an open city window.

    tools/unit.py
"""
from __future__ import annotations

import json
import unittest

from civ2bot.dev.rules_fixture import RULES, N
from collections import Counter
from pathlib import Path
from typing import Any

from civ2bot.player import Player

FIXTURES = Path(__file__).parent / "fixtures"


class RecordedClient:
    """Answers the window questions from a recording and counts them."""

    def __init__(self, name: str) -> None:
        data = json.loads((FIXTURES / f"windows_{name}.json").read_text())
        self._windows, self._dialog = data["windows"], data["dialog"]
        self._texts = {int(k): v for k, v in data["texts"].items()}
        self.calls: Counter[str] = Counter()

    def windows(self) -> list[dict[str, Any]]:
        self.calls["WINDOWS"] += 1
        return [dict(w) for w in self._windows]

    def dialog_info(self) -> dict[str, Any]:
        self.calls["DLGINFO"] += 1
        return json.loads(json.dumps(self._dialog))

    def dialog(self) -> tuple[int, int, str]:
        self.calls["DIALOG"] += 1
        return 1, 0, str(self._dialog.get("section", "-"))

    def screen_text(self, hwnd: int) -> list[dict[str, Any]]:
        self.calls["SCREENTEXT"] += 1
        return [dict(e) for e in self._texts.get(hwnd, [])]


def player(name: str) -> tuple[Player, RecordedClient]:
    client = RecordedClient(name)
    return Player(client), client       # type: ignore[arg-type]


class WindowKindsTest(unittest.TestCase):
    def test_the_map_state(self) -> None:
        p, _ = player("map")
        self.assertEqual([w.kind for w in p.windows()], ["map", "status", "world"])

    def test_the_status_panel_without_its_heading(self) -> None:
        # The panel's texts are what it has drawn lately: after a redraw of its lower part the heading can be missing.
        p, client = player("map")
        for texts in client._texts.values():
            if any(e["text"] == "Status" for e in texts):
                texts[:] = [e for e in texts if e["text"] != "Status"]
        self.assertEqual([w.kind for w in p.windows()], ["map", "status", "world"])

    def test_a_city_window_before_its_buttons_are_labelled_is_not_the_map(self) -> None:
        p, client = player("city")
        city = p.window("city")
        assert city is not None
        for k in city.controls:
            client._texts.pop(k.hwnd, None)
        kinds = [w.kind for w in Player(client).windows()]      # type: ignore[arg-type]
        self.assertEqual(kinds.count("map"), 1)
        self.assertNotIn("city", kinds)       # unrecognised for now: read again on the next look, not remembered

    def test_a_city_window_before_its_buttons_are_labelled_is_known_by_its_title(self) -> None:
        p, client = player("city")
        city = p.window("city")
        assert city is not None
        for k in city.controls:
            client._texts.pop(k.hwnd, None)
        for w in client._windows:
            if w["hwnd"] == city.hwnd:
                w["title"] = "City of Madrid, A.D. 220, Population 350,000 (Treasury: 427 Gold)"
        kinds = [w.kind for w in Player(client).windows()]      # type: ignore[arg-type]
        self.assertEqual((kinds.count("city"), kinds.count("map")), (1, 1))

    def test_a_file_dialog_left_standing_is_a_window_to_close(self) -> None:
        """The referee's save left "Select File Name For Saved Game" open; modal over everything, it was seen by nobody
        and a bot answered the notice behind it for minutes."""
        p, client = player("map")
        main = next(w for w in client._windows if not w["parent"])
        client._windows.insert(0, {"hwnd": 900, "class": "#32770", "title": "Select File Name For Saved Game",
                                   "rect": [0, 16, 426, 271], "parent": main["hwnd"]})
        self.assertEqual(p.situation(), "window")

    def test_the_city_window(self) -> None:
        p, _ = player("city")
        kinds = [w.kind for w in p.windows()]
        self.assertIn("city", kinds)
        city = p.window("city")
        assert city is not None
        self.assertTrue({"Buy", "Change", "Exit"} <= {c.label for c in city.controls})


class RequestBudgetTest(unittest.TestCase):
    """Once a window has been seen, knowing its kind again costs no screen text."""

    def test_a_second_look_at_the_map_reads_no_text(self) -> None:
        p, client = player("map")
        p.windows()
        client.calls.clear()
        self.assertEqual([w.kind for w in p.windows()], ["map", "status", "world"])
        self.assertEqual(client.calls, Counter({"WINDOWS": 1, "DLGINFO": 1}))

    def test_the_city_window_is_found_again_with_its_buttons_without_text(self) -> None:
        p, client = player("city")
        first = p.window("city")
        assert first is not None
        labels = {c.label for c in first.controls}
        client.calls.clear()
        again = p.window("city")
        assert again is not None
        self.assertEqual({c.label for c in again.controls}, labels)
        self.assertEqual(client.calls["SCREENTEXT"], 0)
        self.assertEqual(client.calls["WINDOWS"], 1)

    def test_text_is_still_read_fresh_when_asked_for(self) -> None:
        p, client = player("map")
        p.windows()
        client.calls.clear()
        status = next(w for w in p.windows() if w.kind == "status")
        self.assertTrue(status.texts)                 # the status panel's text shows the game's state: never remembered
        self.assertEqual(client.calls["SCREENTEXT"], 1)


class SpaceshipPictureTest(unittest.TestCase):
    def test_known_by_its_title_line(self) -> None:
        from civ2bot.turn import is_spaceship_picture
        seen = [{"x": 194, "y": 7, "w": 251, "h": 26, "colour": 65280, "text": "S.S.S. Philip II (Spanish)"},
                {"x": 10, "y": 107, "w": 9, "h": 17, "colour": 16711680, "text": "S"}]
        self.assertTrue(is_spaceship_picture(seen))
        self.assertFalse(is_spaceship_picture([{"text": "Click mouse to continue..."}]))
        self.assertFalse(is_spaceship_picture([]))
        self.assertTrue(is_spaceship_picture([{"text": "R.S.S. Caesar (Roman)"}]))   # the people's initial

    def test_the_report_as_a_spaceship(self) -> None:
        from civ2bot.space import parse_report
        ship = parse_report("R.S.S. Caesar (Roman)", [
            "Structural: 1*", "Propulsion: 1", "Fuel: 0", "Habitation: 0", "Life Support: 0", "Solar Panel: 0",
            "Population: 00,000", "Support: 0%", "Energy: 0%", "Mass: 0,500 tons", "Fuel: 0% (Fusion Powered!)",
            "Flight Time: 28.0 years", "Prob. of Success:  0%"], RULES)
        self.assertEqual((ship.people, ship.name), (N("Romans"), "Caesar"))
        self.assertEqual((ship.structurals, ship.propulsion, ship.fuel, ship.parts), (1, 1, 0, 2))
        self.assertTrue(ship.structure_incomplete)
        self.assertEqual((ship.mass, ship.fuel_supply, ship.flight_years, ship.success), (500, 0, 28.0, 0))
        self.assertTrue(ship.fusion_powered)

    def test_a_report_without_fusion_power(self) -> None:
        from civ2bot.space import parse_report
        ship = parse_report("R.S.S. Caesar (Roman)", [
            "Structural: 15", "Propulsion: 3", "Fuel: 3", "Habitation: 1", "Life Support: 1", "Solar Panel: 1",
            "Population: 10,000", "Support: 100%", "Energy: 100%", "Mass: 8,700 tons", "Fuel: 100%",
            "Flight Time: 21.0 years", "Prob. of Success:  94%"], RULES)
        self.assertFalse(ship.fusion_powered)
        self.assertEqual((ship.fuel_supply, ship.flight_years), (100, 21.0))
        narrow = parse_report("R.S.S. Caesar (Roman)", ["Fue  : 1", "Fue  : 0% (Fus  on Powered!)"], RULES)
        self.assertTrue(narrow.fusion_powered)                  # the narrow letters lost, as an older shim reads it

    def test_the_report_without_its_narrow_letters(self) -> None:
        from civ2bot.space import parse_report
        ship = parse_report("F.S.S. Louis XIV (French)", [
            "Structura  :  5", "Propu  sion: 1", "Fue  :  1", "Hab  tat  on:  1", "L  fe  Support:  1",
            "So  ar  Pane  :  1", "F  ight  T  me: 15.9 years", "Prob. of Success:  80%"], RULES)
        self.assertEqual((ship.structurals, ship.propulsion, ship.fuel, ship.habitation, ship.life_support,
                          ship.solar_panels, ship.flight_years, ship.success), (5, 1, 1, 1, 1, 1, 15.9, 80))

    def test_a_report_drawn_a_letter_at_a_time_reads_as_words(self) -> None:
        from civ2bot.player import GameWindow
        texts, x = [], 10
        for letter, width in zip("Fuel: 0", (8, 8, 7, 3, 4, 4, 8)):     # a narrow "l", a drawn space
            texts.append({"x": x, "y": 150, "w": width, "h": 17, "colour": 16711680, "text": letter})
            x += width
        texts.append({"x": 300, "y": 150, "w": 40, "h": 17, "colour": 0, "text": "tons"})
        window = GameWindow("other", "", (320, 242, 640, 479), texts=texts)  # type: ignore[arg-type]
        self.assertEqual(window.lines(), ["Fuel: 0  tons"])



class HostQuitWaitTest(unittest.TestCase):
    @staticmethod
    def box(*lines: str):
        from civ2bot.player import GameWindow
        texts = [{"x": 10, "y": 20 * i, "w": 200, "h": 16, "colour": 0, "text": t} for i, t in enumerate(lines)]
        return GameWindow("other", "", (261, 425, 765, 115), texts=texts)  # type: ignore[arg-type]

    def test_the_host_closing_the_game_and_a_client_told_to_wait(self) -> None:
        from civ2bot.turn import host_quit_wait
        self.assertEqual(host_quit_wait([self.box("Host Quit Sequence",
                                                  "Please wait until the current players finish their moves.")]), "host")
        self.assertEqual(host_quit_wait([self.box("Host Quit Sequence", "The Host is transferring to a new machine.",
                                                  "Please wait until the current players finish their moves.")]), "client")
        self.assertIsNone(host_quit_wait([self.box("Click mouse to continue...")]))

    def test_the_box_as_a_bot_server_naming_roles_reports_it(self) -> None:
        # a dialog's graphics object, no button: the role-naming bot server calls it a dialog (b001 t306)
        from civ2bot.player import GameWindow
        from civ2bot.turn import host_quit_wait
        lines = ("Host Quit Sequence", "The Host is transferring to a new machine.",
                 "Please wait until the current players finish their moves.")
        texts = [{"x": 10, "y": 20 * i, "w": 200, "h": 16, "colour": 0, "text": t} for i, t in enumerate(lines)]
        box = GameWindow("dialog", "Host Quit Sequence", (261, 425, 765, 115), texts=texts)  # type: ignore[arg-type]
        self.assertEqual(host_quit_wait([box]), "client")
        self.assertIsNone(host_quit_wait([GameWindow("map", "Host Quit Sequence", (0, 0, 1000, 800))]))

if __name__ == "__main__":
    unittest.main()


class RecordedScreenTest(unittest.TestCase):
    """The screen's state (screen.py) from recorded looks at the game."""

    def test_the_map_and_its_panels(self) -> None:
        from civ2bot.screen import LayerKind, State
        p, _ = player("map")
        s = p.screen(turn=False)
        self.assertEqual([layer.kind for layer in s.layers], [LayerKind.MAP, LayerKind.STATUS, LayerKind.WORLD])
        self.assertIs(s.state, State.WAITING)

    def test_the_city_window(self) -> None:
        from civ2bot.screen import Gesture, LayerKind, State
        p, _ = player("city")
        s = p.screen(turn=False)
        self.assertIs(s.top.kind if s.top else None, LayerKind.CITY)
        self.assertIs(s.state, State.CITY)
        self.assertTrue(s.allows(Gesture.MENU))

    def test_an_advisor_over_the_city_window(self) -> None:
        from civ2bot.screen import Gesture, LayerKind, State
        p, _ = player("report_over_city")
        s = p.screen(turn=False)
        self.assertEqual([layer.kind for layer in s.to_clear()], [LayerKind.REPORT, LayerKind.CITY])
        self.assertIs(s.state, State.CITY)                # the city window's business first; the report is closed on the way
        self.assertFalse(s.allows(Gesture.MAP_CLICK))

    def test_the_foreign_minister(self) -> None:
        from civ2bot.screen import Gesture, LayerKind, State
        p, _ = player("dialog_minister")
        s = p.screen(turn=False)
        self.assertIs(s.state, State.DIALOG)
        self.assertEqual(s.dialog, "REPORTFOREIGN")
        self.assertIs(s.top.kind if s.top else None, LayerKind.DIALOG)
        self.assertTrue(s.allows(Gesture.ANSWER) and not s.allows(Gesture.MAP_CLICK))

    def test_a_spaceship_report_the_game_opened(self) -> None:
        """After a part was chosen the game shows the ship's report over everything: the map may not be clicked
        while it stands (a click brings the map forward over it, and the game goes on waiting for its OK)."""
        from civ2bot.screen import Gesture, LayerKind, State
        p, _ = player("spaceship_report")
        s = p.screen(turn=False)
        self.assertIs(s.top.kind if s.top else None, LayerKind.PICTURE)
        self.assertIs(s.state, State.REPORT)
        self.assertFalse(s.allows(Gesture.MAP_CLICK) or s.allows(Gesture.MENU))


class TaxWindowTest(unittest.TestCase):
    """The tax window (Kingdom → Tax Rate), recorded from a running game: a report closed with OK, whatever the
    dialog read says about it."""
    OK = 65756                                       # the window's OK button in the recording

    def stale(self, client: RecordedClient) -> None:
        """The bot server's dialog read pointing into the tax window's memory: its OK among the "dialog's" buttons,
        the rest of the fields unreadable (b764 s1 t345)."""
        client._dialog = {"section": "?", "title": "\x01\x9c", "flags": 0, "selected": -1, "text": [], "items": [],
                          "checkboxes": [], "buttons": [{"index": 0, "id": 1, "hwnd": self.OK, "text": "OK"}],
                          "params": {}, "self": 1}

    def test_the_tax_window_is_a_report(self) -> None:
        from civ2bot.screen import LayerKind, State
        p, _ = player("tax")
        self.assertEqual(p.windows()[0].kind, "other")
        s = p.screen(turn=False)
        self.assertIs(s.top.kind if s.top else None, LayerKind.REPORT)
        self.assertIs(s.state, State.REPORT)
        self.assertEqual(p.rates(), {"Taxes": 30, "Science": 50, "Luxuries": 20, "max": 70})

    def test_the_tax_window_read_as_a_dialog_is_still_the_tax_window(self) -> None:
        from civ2bot.screen import LayerKind, State
        p, client = player("tax")
        self.stale(client)
        self.assertEqual(p.windows()[0].kind, "other")
        s = p.screen(turn=False)
        self.assertEqual([layer.kind for layer in s.to_clear()], [LayerKind.REPORT])     # no dialog to answer
        self.assertIs(s.state, State.REPORT)
        self.assertIsNone(s.dialog)
        self.assertIsNone(p.dialog())
        self.assertIsNotNone(p.tax_window())
        self.assertEqual(p.rates(), {"Taxes": 30, "Science": 50, "Luxuries": 20, "max": 70})

    def test_known_once_its_texts_are_read(self) -> None:
        p, client = player("tax")
        p.windows()
        texts = client.calls["SCREENTEXT"]
        p.windows()
        self.assertEqual(client.calls["SCREENTEXT"], texts)      # the tax window's kind is not read again

    def test_a_window_with_sliders_that_is_not_the_tax_window(self) -> None:
        p, client = player("tax")
        tax = p.windows()[0].hwnd
        client._texts[tax] = [{"x": 0, "y": 0, "w": 10, "h": 10, "text": "Something Else"}]
        self.stale(client)
        self.assertEqual(Player(client).windows()[0].kind, "dialog")      # type: ignore[arg-type]


class ZoomTest(unittest.TestCase):
    def test_a_zoom_waits_for_the_map_drawn_at_its_new_scale(self) -> None:
        """b381's second seat zoomed out four times in a second for a Go To drag and read the tiles 72 px wide each
        time - the game had not yet taken the menu's command - and the drag was refused 286 times."""
        from types import SimpleNamespace
        from civ2bot.words import Line
        reads: list[int] = []

        def map_xy(x: int, y: int) -> dict[str, Any]:
            reads.append(x)
            return {"hwnd": 1, "x": 512, "y": 466, "w": 72 if len(reads) < 4 else 64, "h": 36, "visible": True}
        p = Player(SimpleNamespace(map_xy=map_xy))      # type: ignore[arg-type]
        done: list[Line] = []
        p.do = lambda line, *a, **k: done.append(line)  # type: ignore[method-assign, assignment, misc]
        p._zoom(Line.ZOOM_OUT, 91, 65)
        self.assertEqual(done, [Line.ZOOM_OUT])
        self.assertGreaterEqual(len(reads), 5)          # read until the scale changed, then until it stood still

    def player_at(self, tile_w: int, map_w: int = 100, flat: bool = False) -> tuple[Player, list[int]]:
        """A view 996 px wide over a world `map_w` half tiles across, at tiles `tile_w` px wide, every tile in view;
        and the scales it is taken to."""
        from types import SimpleNamespace
        scale, taken = [tile_w], []

        def map_xy(x: int, y: int) -> dict[str, Any]:
            return {"hwnd": 1, "x": 400, "y": 400, "w": scale[0], "h": scale[0] // 2, "visible": True,
                    "view_w": 996, "view_h": 868}

        def zoom_to(w: int, x: int, y: int, timeout: float = 2.0) -> int:
            steps, scale[0] = (scale[0] - w) // 8, w
            taken.append(w)
            return steps
        p = Player(SimpleNamespace(map_xy=map_xy))      # type: ignore[arg-type]
        p.view = SimpleNamespace(map_size=lambda: (map_w, 80), game=lambda: SimpleNamespace(flat_world=flat))  # type: ignore[assignment]
        p.zoom_to = zoom_to                             # type: ignore[method-assign]
        return p, taken

    def test_a_view_the_game_keeps_centring_is_left(self) -> None:
        """t225p033a from t162: a round world of 1,200 px in a view of 996, every unit past the middle of it centred
        anew as it came up, 2.3 s a wake instead of 0.3."""
        for tile_w, map_w, flat, taken_to in ((24, 100, False, [16]), (16, 150, False, [8]),    # measured
                                              (40, 60, False, [32]),     # and modern.sav
                                              (24, 100, True, []),       # a flat world: the view is left alone
                                              (32, 100, False, []), (16, 100, False, []),       # much wider, all in view
                                              (24, 80, False, []), (32, 80, False, []), (24, 150, False, [])):
            with self.subTest(tile_w=tile_w, map_w=map_w, flat=flat):
                p, taken = self.player_at(tile_w, map_w, flat)
                p.center_on(50, 40)
                self.assertEqual(taken, taken_to)

    def test_a_calm_scale_is_chosen_for_a_far_go_to(self) -> None:
        p, _ = self.player_at(64)
        where = p.client.map_xy(50, 40)
        self.assertEqual([p.calm_tile_width(where, w) for w in (64, 32, 24, 16, 8)], [64, 32, 16, 16, 8])


class WalksOverTest(unittest.TestCase):
    """A click on the map right after a Go To is lost while the game walks its units (k014b's city windows that
    did not open): the click waits for a unit standing for orders, and then for the game to rest."""

    def player(self, actives: list[str | None]) -> tuple[Player, list[tuple[int, float]]]:
        from types import SimpleNamespace
        rests: list[tuple[int, float]] = []

        def settled(ms: int, timeout: float) -> bool:
            rests.append((ms, timeout))
            return True
        client = SimpleNamespace(settled=settled)
        p = Player(client)      # type: ignore[arg-type]
        p.view = SimpleNamespace(_raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=1)))  # type: ignore[assignment]
        seq = iter(actives)

        def active_unit() -> Any:
            orders = next(seq, None)
            return None if orders is None else SimpleNamespace(orders_name=orders)
        p.active_unit = active_unit     # type: ignore[method-assign]
        return p, rests

    def test_the_click_waits_while_units_walk_their_go_to(self) -> None:
        import civ2bot.player as player
        p, rests = self.player(["goto", "goto", "goto", "none"])
        poll, player.WALK_POLL = player.WALK_POLL, 0.0
        try:
            self.assertGreaterEqual(p._walks_over(), 0.0)
        finally:
            player.WALK_POLL = poll
        self.assertEqual(rests, [(player.WALK_REST_MS, player.WALK_REST_WAIT_NET)])   # a network game: the short rest

    def test_a_unit_standing_for_orders_is_not_waited_on(self) -> None:
        p, rests = self.player(["none"])
        self.assertEqual(p._walks_over(), 0.0)
        self.assertEqual(rests, [])

    def test_a_click_sent_again_waits_for_the_rest_with_no_unit_walking(self) -> None:
        import civ2bot.player as player
        p, rests = self.player(["none"])
        self.assertEqual(p._walks_over(rest=True), 0.0)
        self.assertEqual(rests, [(player.WALK_REST_MS, player.WALK_REST_WAIT_NET)])

    def test_no_unit_up_is_not_waited_on(self) -> None:
        p, rests = self.player([None])
        self.assertEqual(p._walks_over(), 0.0)
        self.assertEqual(rests, [])

    def test_a_walk_that_does_not_end_is_waited_on_no_longer_than_the_limit(self) -> None:
        p, rests = self.player(["goto"] * 1000)
        self.assertLess(p._walks_over(timeout=0.2), 1.0)
        self.assertEqual(len(rests), 1)
