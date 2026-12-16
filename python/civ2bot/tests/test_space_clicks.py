"""The spaceship picture's clicks: an inspection never clicks where a Launch may stand (b827 s1 t442)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from civ2bot.client import Civ2Error
from civ2bot.space import BESIDE_LAUNCH, SPACESHIP_OK, SpaceRace, grounded, launch_face

RED, GREEN, BLACK = 0xB30000, 0x235737, 0x000000
TYPED = ["R.S.S. Caesar (Roman)", "Structural: 32", "Prob. of Success: 80%"]
#: h257a t445: our own ship with no modules - no Launch on its picture
NO_MODULES = ["R.S.S. Caesar (Roman)", "Structural: 20", "Propulsion: 4", "Fuel: 4", "Habitation: 0", "Life Support: 0",
              "Solar Panel: 0", "Population: 00,000", "Support: 0%", "Energy: 0%", "Mass: 5,200 tons", "Fuel: 100%",
              "Flight Time: 9.5 years", "Prob. of Success:  0%"]
FLIES = ["R.S.S. Caesar (Roman)", "Structural: 15", "Propulsion: 1", "Fuel: 1", "Habitation: 1", "Life Support: 1",
         "Solar Panel: 1", "Population: 10,000", "Support: 100%", "Energy: 100%", "Mass: 2,600 tons", "Fuel: 100%",
         "Flight Time: 15.9 years", "Prob. of Success: 79%"]


class Window:
    def __init__(self, lines: list[str], covered: bool = False):
        self.hwnd, self.rect, self.covered, self.kind, self._lines = 7, (320, 242, 640, 479), covered, "other", lines

    def lines(self) -> list[str]:
        return self._lines


class Game:
    """A picture that closes on the n-th click of an OK, and a pixel colour (or a failure) at the button's face."""

    def __init__(self, window: Window, colour: int | None, closes_on: int = 1, people: str = "Romans"):
        self.window, self.colour, self.closes_on = window, colour, closes_on
        self.clicks: list[tuple[int, int]] = []
        romans = SimpleNamespace(adjective="Roman", plural=people)
        self.rulebook = SimpleNamespace(people=lambda leader: romans)
        self.view = SimpleNamespace(me=lambda: SimpleNamespace(leader="Caesar"))
        self.client = SimpleNamespace(pixel=self.pixel)
        self.open = True

    def pixel(self, hwnd: int, x: int, y: int) -> int:
        if self.colour is None:
            raise Civ2Error("PIXEL unknown")
        return self.colour

    def windows(self) -> list[Window]:
        return [self.window] if self.open else []

    def click_in(self, window: Window, x: int, y: int) -> None:
        self.clicks.append((window.rect[2] - x, window.rect[3] - y))
        if len(self.clicks) >= self.closes_on:
            self.open = False

    def wait_gone(self, hwnd: int, timeout: float = 0.0) -> bool:
        return not self.open


def race(game: Game) -> SpaceRace:
    return SpaceRace(game)  # type: ignore[arg-type]


class Grounded(unittest.TestCase):
    def test_a_kind_at_zero_grounds_the_ship(self) -> None:
        self.assertTrue(grounded(NO_MODULES))
        self.assertFalse(grounded(FLIES))
        self.assertFalse(grounded(TYPED))                                   # what it lacks is not typed

    def test_only_lines_the_typing_has_moved_past(self) -> None:
        self.assertFalse(grounded(FLIES[:4] + ["Habitation: 0"]))           # the last line read may still grow
        self.assertTrue(grounded(FLIES[:4] + ["Habitation: 0", "Life"]))
        self.assertFalse(grounded(FLIES[:11] + ["Fuel: 0", "Flight"]))      # the supply line, not the components

    def test_narrow_letters_lost(self) -> None:
        self.assertTrue(grounded(FLIES[:4] + ["Habtaton: 0", "Lfe Support: 1"]))


class LaunchFace(unittest.TestCase):
    def test_colours(self) -> None:
        self.assertIs(launch_face(RED), True)
        self.assertIs(launch_face(GREEN), False)
        self.assertIs(launch_face(0x00EF43), False)              # the lone OK's bright green further in
        for nothing in (BLACK, 0x436B83, 0xFFFFFF, 0x808080):
            self.assertIsNone(launch_face(nothing), hex(nothing))


@mock.patch("civ2bot.space.time.sleep", lambda s: None)
class Dismiss(unittest.TestCase):
    def test_unread_face_on_our_ship_never_clicks_the_launch(self) -> None:
        """b827: the safe click seemed not to take (the game slow) - the next click must not go to the Launch."""
        for colour in (None, RED, BLACK):
            game = Game(Window(TYPED), colour, closes_on=3)
            race(game).dismiss(game.window)  # type: ignore[arg-type]
            self.assertEqual(game.clicks, [BESIDE_LAUNCH] * 3, hex(colour or 0))

    def test_never_closing_raises_without_a_launch_click(self) -> None:
        game = Game(Window(TYPED), None, closes_on=99)
        with self.assertRaises(Civ2Error):
            race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertNotIn(SPACESHIP_OK, game.clicks)

    def test_green_face_closes_with_the_lone_ok(self) -> None:
        game = Game(Window(TYPED), GREEN)
        race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertEqual(game.clicks, [SPACESHIP_OK])

    def test_covered_picture_is_never_clicked_at_the_launch(self) -> None:
        game = Game(Window(TYPED, covered=True), GREEN, closes_on=2)
        race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertEqual(game.clicks, [BESIDE_LAUNCH] * 2)

    def test_covered_grounded_ship_closes_with_the_lone_ok(self) -> None:
        """h257a t445: our ship with no modules under the map - its face unseen, the clicks beside its OK bare picture
        that never closed it; the report says it cannot fly, so the lone OK closes it."""
        game = Game(Window(NO_MODULES, covered=True), None, closes_on=1)
        game.click_in = lambda w, x, y: (game.clicks.append((w.rect[2] - x, w.rect[3] - y)),  # type: ignore[method-assign]
                                         setattr(game, "open", (w.rect[2] - x, w.rect[3] - y) != SPACESHIP_OK))
        race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertEqual(game.clicks, [SPACESHIP_OK])

    def test_covered_ship_that_flies_never_clicks_the_launch(self) -> None:
        game = Game(Window(FLIES, covered=True), None, closes_on=2)
        race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertEqual(game.clicks, [BESIDE_LAUNCH] * 2)

    def test_another_peoples_ship_closes_with_the_lone_ok(self) -> None:
        game = Game(Window(["Z.S.S. Shaka (Zulu)"] + TYPED[1:]), None)
        race(game).dismiss(game.window)  # type: ignore[arg-type]
        self.assertEqual(game.clicks, [SPACESHIP_OK])

    def test_typing_with_an_unread_face_clicks_beside(self) -> None:
        typing = Window(TYPED[:2])
        game = Game(typing, None, closes_on=99)
        seen: list[Any] = []

        def click_in(window: Window, x: int, y: int) -> None:
            seen.append((window.rect[2] - x, window.rect[3] - y))
            typing._lines = TYPED                            # the OK beside the Launch finished the typing
        game.click_in = click_in  # type: ignore[method-assign]
        r = race(game)
        with mock.patch.object(SpaceRace, "_still", lambda self, w, **k: w):
            r._typed_out(typing)  # type: ignore[arg-type]
        self.assertEqual(seen, [BESIDE_LAUNCH])


if __name__ == "__main__":
    unittest.main()
