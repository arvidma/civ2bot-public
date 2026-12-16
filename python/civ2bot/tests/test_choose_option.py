"""Player._choose: a dialog's radio choice is pressed only once the game shows it selected."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from civ2bot.client import StaleDialog
from civ2bot.player import Player


class _Client:
    """Radio buttons whose clicks the game takes only from the `heard_from`th on; the default is row 0."""

    def __init__(self, heard_from: int) -> None:
        self.heard_from = heard_from
        self.clicks: list[int] = []
        self.chosen = 0

    def click(self, hwnd: int) -> None:
        self.clicks.append(hwnd)
        if len(self.clicks) >= self.heard_from:
            self.chosen = hwnd - 100

    def selected(self, hwnd: int) -> int:
        return self.chosen

    def dialog_info(self) -> dict[str, object]:
        # REALLYCHEAT's shape: rows 0, 1 in the record, whose `selected` stays 0 whatever is clicked
        return {"self": 1, "selected": 0, "items": [{"index": 0, "hwnd": 100}, {"index": 1, "hwnd": 101}]}


class _StackClient(_Client):
    """"Select Unit To Activate": the rows' records name their units (game indices), the dialog's record the one
    chosen (0 until a row is clicked), and every control's own state reads 1."""

    UNITS = [80, 72]

    def __init__(self, heard_from: int) -> None:
        super().__init__(heard_from)
        self.unit = 0

    def click(self, hwnd: int) -> None:
        super().click(hwnd)
        if len(self.clicks) >= self.heard_from:
            self.unit = self.UNITS[hwnd - 100]

    def selected(self, hwnd: int) -> int:
        return 1

    def dialog_info(self) -> dict[str, object]:
        return {"self": 1, "selected": self.unit,
                "items": [{"index": u, "hwnd": 100 + i, "text": ""} for i, u in enumerate(self.UNITS)]}


def _player(client: _Client) -> Player:
    p = Player.__new__(Player)
    p.client = client            # type: ignore[assignment]
    p._settle = lambda done, timeout=0.6: done()   # type: ignore[method-assign]   # one look: no waiting in tests
    return p


DIALOG = SimpleNamespace(section="-", title="Select Unit To Activate",
                         options=["Spanish Diplomat (NONE)", "Spanish Spy (NONE)"])
PLAIN = SimpleNamespace(section="REALLYCHEAT", title="", options=["No", "Yes"])


class OtherDialogs(unittest.TestCase):
    def test_one_click_as_before(self) -> None:
        c = _Client(heard_from=99)
        _player(c)._choose([100, 101], 1, PLAIN)           # type: ignore[arg-type]
        self.assertEqual(len(c.clicks), 1)


class StackDialog(unittest.TestCase):
    def test_the_second_row_is_not_taken_for_chosen_before_it_is(self) -> None:
        c = _StackClient(heard_from=2)
        _player(c)._choose([100, 101], 1, DIALOG)          # type: ignore[arg-type]
        self.assertEqual((c.unit, len(c.clicks)), (72, 2))

    def test_never_taken_is_refused(self) -> None:
        c = _StackClient(heard_from=99)
        with self.assertRaises(StaleDialog):
            _player(c)._choose([100, 101], 1, DIALOG)      # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
