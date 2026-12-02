"""The window sizes measured at 1280x960, on other screens (`_Frame.scaled`, `_picture_sized`): the same numbers at
1280x960, in proportion elsewhere."""
from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from typing import Any

from civ2bot.client import DialogInfo, WindowInfo
from civ2bot.player import FULL_SCREEN, MAP_AREA, STATUS_X, _Frame, _picture_sized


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
        self.assertEqual(f.scaled(MAP_AREA), MAP_AREA)
        self.assertEqual(f.scaled(FULL_SCREEN), FULL_SCREEN)
        self.assertEqual(f.scaled(STATUS_X, area=False), STATUS_X)

    def test_no_main_window_keeps_the_measure(self) -> None:
        empty = _Frame([], {"items": [], "buttons": []}, set(), set(), {})
        self.assertEqual(empty.scaled(MAP_AREA), MAP_AREA)

    def test_the_layout_measured_at_other_sizes_falls_on_the_right_side(self) -> None:
        # (screen, the map's size, the status panel's x) as the game laid them out (tools/api_test.py --screen)
        for (w, h), (map_w, map_h), status_x in (((640, 480), (458, 435), 458), ((800, 600), (618, 555), 618),
                                                ((1024, 768), (762, 723), 762), ((1280, 960), (1018, 915), 1018)):
            f = frame(w, h)
            self.assertGreater(map_w * map_h, f.scaled(MAP_AREA), (w, h))
            self.assertGreater(status_x, f.scaled(STATUS_X, area=False), (w, h))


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


if __name__ == "__main__":
    unittest.main()
