"""The scoreboard service: follows the match's kept log, draws the board while somebody watches, serves it over VNC.

    python -m civ2bot.dev.scoreboard --match NAME --seats N [--logs /logs] [--size 800x600] [--port 5900] [--every 5]

--size is the picture's size until a viewer asks for another (vncgrid asks for its cell's: `rfb.py`).
The match's log folder (`arena/logs/MATCH/`) is mounted read-only at --logs; nothing else is read, and nothing is
written but the service's own log (stream SCOREBOARD, to stderr). While no viewer is connected the log is not read.
"""
from __future__ import annotations

import argparse
import signal
import threading
from pathlib import Path
from types import FrameType

from ... import logs
from . import ScoreboardTopic
from .cards import MatchLog
from .picture import Fonts, draw
from .rfb import FrameBox, Server

_log = logs.Log(logs.Stream.SCOREBOARD, ScoreboardTopic)
MAX_SEATS = 7


def _size(text: str) -> tuple[int, int]:
    w, sep, h = text.partition("x")
    if not (sep and w.isdigit() and h.isdigit() and 200 <= int(w) <= 4096 and 150 <= int(h) <= 4096):
        raise argparse.ArgumentTypeError(f"a size is WxH (200x150 to 4096x4096), not {text!r}")
    return int(w), int(h)


def _seats(text: str) -> int:
    if not (text.isdigit() and 1 <= int(text) <= MAX_SEATS):
        raise argparse.ArgumentTypeError(f"seats are 1-{MAX_SEATS}, not {text!r}")
    return int(text)


def _stop(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)                # as PID 1 in its container, SIGTERM would otherwise be ignored; SIGINT, a traceback


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m civ2bot.dev.scoreboard", description=__doc__.split("\n\n")[0])
    ap.add_argument("--match", required=True, help="the match's name, shown in the heading")
    ap.add_argument("--seats", type=_seats, required=True, help=f"the seats (1-{MAX_SEATS})")
    ap.add_argument("--logs", type=Path, default=Path("/logs"), help="the match's log folder (arena/logs/MATCH/)")
    ap.add_argument("--size", type=_size, default=(800, 600), metavar="WxH", help="the picture (default 800x600)")
    ap.add_argument("--port", type=int, default=5900, help="the VNC port viewers connect to")
    ap.add_argument("--every", type=float, default=5.0, metavar="S",
                    help="seconds between reads of the log while somebody watches (default 5)")
    args = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    fonts = Fonts()
    match = MatchLog(args.logs, args.match, args.seats)
    box = FrameBox(*args.size)
    server = Server(box, f"{args.match} scoreboard", args.port)
    board = match.read()
    drawn = args.size
    box.put(draw(board, drawn, fonts))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _log.info(ScoreboardTopic.SERVICE, f"serving the scoreboard of {args.match} ({args.seats} seats) on port "
              f"{server.port}, read from {args.logs}", match=args.match, seats=args.seats, port=server.port,
              every=args.every)
    if not args.logs.is_dir():
        _log.warning(ScoreboardTopic.LOG, f"{args.logs} is not a folder: the board stays empty", folder=str(args.logs))
    try:
        while True:
            if server.viewers == 0:
                server.came.wait()             # nobody watches: nothing is read or drawn
            server.came.clear()
            new, size = match.read(), box.wanted       # the size a viewer asked for, if one did
            if new != board or size != drawn:
                board, drawn = new, size
                box.put(draw(board, drawn, fonts), drawn)
            server.came.wait(args.every)
    finally:
        _log.info(ScoreboardTopic.SERVICE, "stopped")


if __name__ == "__main__":
    raise SystemExit(main())
