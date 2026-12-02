"""Things noted at a turn and forgotten a few turns later.

The Strategist keeps many short memories of the kind "the game refused this a moment ago, do not try it again for a
while": a target a unit could not reach, a tile a drag Go To was not taken to, a step the game did not take, a unit
that gave up a task this turn. Each is a key noted at a turn and held for so many turns; `Recent` is that, once."""
from __future__ import annotations

from typing import Hashable, Iterator, TypeVar

K = TypeVar("K", bound=Hashable)


class Recent(dict[K, int]):
    """Keys noted at a turn and held for `horizon` turns, the turn noted counting as the first: `recent(key, turn)`
    says whether a key still holds at `turn`, `note` drops what has lapsed as it goes. A dict underneath (key → the
    turn noted), so that it pickles with the bot's memory and reads as one; what was noted in a turn still to come
    (a match gone back to a save) has lapsed too."""

    def __init__(self, horizon: int) -> None:
        super().__init__()
        self.horizon = horizon

    def _holds(self, noted: int, turn: int) -> bool:
        return 0 <= turn - noted < self.horizon

    def note(self, key: K, turn: int) -> None:
        self.forget(turn)
        self[key] = turn

    def recent(self, key: K, turn: int) -> bool:
        noted = self.get(key)
        return noted is not None and self._holds(noted, turn)

    def forget(self, turn: int) -> None:
        """Drops every key that no longer holds at `turn`."""
        for key in [k for k, noted in self.items() if not self._holds(noted, turn)]:
            del self[key]

    def holding(self, turn: int) -> Iterator[K]:
        """The keys that still hold at `turn`."""
        return (k for k, noted in self.items() if self._holds(noted, turn))
