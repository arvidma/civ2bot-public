"""The spectators' scoreboard: what each seat's bot is telling us, and its headline figures, as a picture served over
VNC - the last tile of the arena's spectator grid (docs/spectator-mode.md).

    cards     the model: a seat's records (its kept log) folded into a card - figures, plan, research, statements
    rfb       a watch-only RFB server for one picture: it reads what a viewer sends and acts on none of it
    picture   the card drawn (Pillow: only the scoreboard's image has it, so it is imported by __main__ alone)
    __main__  the service: follows the match's log, draws the board while somebody watches, serves it

The library itself has no dependencies: nothing here imports `picture` but `__main__`.
"""
from __future__ import annotations

from enum import Enum


class ScoreboardTopic(Enum):
    """What the scoreboard's own records are about (stream SCOREBOARD; written to its container's stderr)."""
    SERVICE = "service"          # started, its settings, stopped
    VIEWERS = "viewers"          # a viewer connected, left, or was turned away
    LOG = "log"                  # the match's log: a file found, begun again, or unreadable
