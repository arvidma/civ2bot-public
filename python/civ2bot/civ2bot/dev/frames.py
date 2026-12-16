"""Looks at the screen kept for the tests: the window list, the dialog and every window's text, as one JSON file.

    python3 -m civ2bot.dev.frames NAME [--port 4940]     → python/civ2bot/tests/fixtures/windows_NAME.json

What the screen's state (screen.py) is decided from is recorded as the game served it, so that the decision can be
tested without the game (tests/test_windows.py reads the files back through a client that answers from them). A
state met in a match - a report under the map, a dialog behind the city window - is kept this way while it stands.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..client import Civ2Client

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


def record(client: Civ2Client) -> dict[str, object]:
    windows = client.windows()
    texts = {}
    for w in windows:
        try:
            texts[str(w["hwnd"])] = client.screen_text(w["hwnd"])
        except Exception:                                  # noqa: BLE001 - a window closed since the listing
            continue
    return {"windows": windows, "dialog": client.dialog_info(), "texts": texts}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4940)
    ap.add_argument("--token", default=None)
    args = ap.parse_args(argv)
    frame = record(Civ2Client(args.host, args.port, token=args.token))
    out = FIXTURES / f"windows_{args.name}.json"
    out.write_text(json.dumps(frame, indent=1))
    print(f"{out}: {len(frame['windows'])} windows")       # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    sys.exit(main())
