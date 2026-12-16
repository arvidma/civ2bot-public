"""The window sizes measured at 1280x960, on other screens (`_Frame.scaled`, `_picture_sized`): the same numbers at
1280x960, in proportion elsewhere; and a tile by the world's edge, which no screen size brings further in."""
from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from typing import Any

from civ2bot.client import DialogInfo, MapXY, WindowInfo
from civ2bot.player import FULL_SCREEN, STATUS_X, _Frame, _picture_sized, _shown_at_edge


def frame(width: int, height: int) -> _Frame:
    """The window list of a screen width x height: the main window, its frame 4 px beyond every edge."""
    main: WindowInfo = {"hwnd": 1, "parent": 0, "class": "MSWindowClass", "rect": (-4, -4, width + 8, height + 8),
                        "title": "Civilization II Multiplayer Gold"}
    dlg: DialogInfo = {"items": [], "buttons": []}
    return _Frame([main], dlg, set(), set(), {})


@dataclass
class Shown:
    """What `_picture_sized` reads of a window."""
    rect: tuple[int, int, int, int]
    texts: list[Any] = field(default_factory=list)
    controls: list[Any] = field(default_factory=list)


class ScaledTest(unittest.TestCase):
    def test_the_measures_are_the_same_at_1280x960(self) -> None:
        f = frame(1280, 960)
        self.assertEqual(f.scaled(FULL_SCREEN), FULL_SCREEN)
        self.assertEqual(f.scaled(STATUS_X, area=False), STATUS_X)

    def test_no_main_window_keeps_the_measure(self) -> None:
        empty = _Frame([], {"items": [], "buttons": []}, set(), set(), {})
        self.assertEqual(empty.scaled(FULL_SCREEN), FULL_SCREEN)

    def test_the_layout_measured_at_other_sizes_falls_on_the_right_side(self) -> None:
        # (screen, the status panel's x) as the game laid them out (tools/api_test.py --screen)
        for (w, h), status_x in (((640, 480), 458), ((800, 600), 618), ((1024, 768), 762), ((1280, 960), 1018)):
            self.assertGreater(status_x, frame(w, h).scaled(STATUS_X, area=False), (w, h))


class PictureTest(unittest.TestCase):
    def test_the_black_backdrop_is_a_picture_on_any_screen(self) -> None:
        for w, h in ((640, 480), (1024, 768), (1280, 960), (1920, 1440)):
            backdrop = Shown((0, 45, w, h - 45))
            self.assertTrue(_picture_sized(frame(w, h), backdrop), (w, h))   # type: ignore[arg-type]

    def test_a_report_with_text_is_no_picture_on_a_small_screen(self) -> None:
        report = Shown((0, 0, 640, 440), texts=[{"text": "DOMESTIC ADVISOR"}], controls=["close"])
        self.assertFalse(_picture_sized(frame(640, 480), report))             # type: ignore[arg-type]
        self.assertFalse(_picture_sized(frame(1280, 960), report))            # type: ignore[arg-type]

    def test_at_1280x960_only_the_size_decides(self) -> None:
        f = frame(1280, 960)
        self.assertTrue(_picture_sized(f, Shown((0, 0, 1000, 801), texts=["a"])))       # type: ignore[arg-type]
        self.assertFalse(_picture_sized(f, Shown((0, 0, 1000, 800))))                   # type: ignore[arg-type]


def at(y: int, visible: bool) -> MapXY:
    """Senior.sav's row h-2 at 800x600 (64 px tiles, a view 517 px high): its top at `y`."""
    return {"hwnd": 1, "x": 200, "y": y, "w": 64, "h": 32, "visible": visible, "view_w": 596, "view_h": 517}


class EdgeTileTest(unittest.TestCase):
    """After a click on the World window, a tile by the world's edge is taken as far in as it comes once the map can
    move no further: the click moved nothing, or the next one would land on the same point of the panel."""

    def test_the_same_point_again_takes_a_half_shown_edge_row(self) -> None:
        half = at(505, visible=False)                    # its centre 521 below the view's 517: half shown
        self.assertTrue(_shown_at_edge(half, moved=True, same_point=True))
        self.assertTrue(_shown_at_edge(half, moved=False, same_point=False))

    def test_a_view_that_moved_is_given_another_click(self) -> None:
        self.assertFalse(_shown_at_edge(at(505, visible=False), moved=True, same_point=False))

    def test_a_tile_too_little_shown_is_never_taken(self) -> None:
        below = at(530, visible=False)                   # all but a sliver below the window
        self.assertFalse(_shown_at_edge(below, moved=True, same_point=True))
        self.assertFalse(_shown_at_edge(below, moved=False, same_point=False))


if __name__ == "__main__":
    unittest.main()
