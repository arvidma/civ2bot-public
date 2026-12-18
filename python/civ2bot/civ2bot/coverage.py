"""What of the API and of the game a run has exercised: which public functions of civ2bot were called, and which of
the game's dialogs (GAME.TXT sections) were shown.

Switched on by `CIV2BOT_COVERAGE=<directory>` in the environment: each process then writes `<directory>/<start>-<pid>.json`,
`{"functions": [...], "dialogs": [...], "windows": [...]}`, and `tools/coverage.py` puts the files of any number of runs together
against everything there is. The arena turns it on for every bot and the referee; `tools/api_test.py --coverage`
for the API test.

A function is recorded the first time it runs and then no longer looked at (`sys.monitoring` disables the event for
that code), so a run pays for the recording once per function, not once per call.
"""
from __future__ import annotations

import atexit
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import CodeType
from typing import Any

#: the parts of the package that are not the API: development tools and the reference bots
_NOT_API = ("dev", "bots")
_WRITE_EVERY = 5.0                               # seconds between writes while new things turn up

_package = Path(__file__).resolve().parent
_functions: set[str] = set()
_dialogs: set[str] = set()
_windows: set[str] = set()
_lock = threading.Lock()
_target: Path | None = None
_dirty = False
_tool: int | None = None


def api_name(filename: str, qualname: str) -> str | None:
    """`module:qualname` for a public function of the API defined in `filename`, None for anything else."""
    try:
        rel = Path(filename).resolve().relative_to(_package)
    except ValueError:
        return None
    if rel.parts[0] in _NOT_API or rel.suffix != ".py":
        return None
    if any(part.startswith("_") and part != "__init__" for part in qualname.split(".")) or "<" in qualname:
        return None
    module = ".".join(rel.with_suffix("").parts)
    return f"{module}:{qualname}"


def saw_dialog(section: str) -> None:
    """A dialog of the game's was shown to the player (`Dialog.section`)."""
    if _target is None or section in ("?", "-"):
        return
    with _lock:
        if section in _dialogs:
            return
        _dialogs.add(section)
    _changed()


def saw_window(title: str) -> None:
    """A window of the game's was shown (its title: an advisor, a report, the tax window)."""
    if _target is None or not title:
        return
    with _lock:
        if title in _windows:
            return
        _windows.add(title)
    _changed()


def _on_start(code: CodeType, offset: int) -> Any:
    name = api_name(code.co_filename, code.co_qualname)
    if name is not None:
        with _lock:
            _functions.add(name)
        _changed()
    return sys.monitoring.DISABLE


def _changed() -> None:
    global _dirty
    _dirty = True


def _writer() -> None:
    while True:
        time.sleep(_WRITE_EVERY)
        write()


def write() -> None:
    """Writes what has been recorded so far (every few seconds while something new turns up, and at exit)."""
    global _dirty
    if _target is None or not _dirty:
        return
    with _lock:
        data = {"functions": sorted(_functions), "dialogs": sorted(_dialogs), "windows": sorted(_windows)}
        _dirty = False
    tmp = _target.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=0))
        tmp.replace(_target)
    except OSError:
        pass                                     # a record that cannot be written must not stop the game


def _stop() -> None:
    """At exit: no more recording (the interpreter is taking the modules apart), and what there is, written."""
    if _tool is not None:
        sys.monitoring.set_events(_tool, 0)
        sys.monitoring.register_callback(_tool, sys.monitoring.events.PY_START, None)
        sys.monitoring.free_tool_id(_tool)
    write()


def start(directory: str) -> None:
    """Starts recording into `directory` (created if need be). Called once, from the package's import."""
    global _target
    if _target is not None:
        return
    mon = sys.monitoring
    tool = next((t for t in range(6) if mon.get_tool(t) is None), None)
    if tool is None:
        return                                   # every tool slot taken (a debugger, coverage.py ...): record nothing
    try:
        Path(directory).mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    _target = Path(directory) / f"{int(time.time())}-{os.getpid()}.json"   # a restarted container reuses its pids
    mon.use_tool_id(tool, "civ2bot.coverage")
    mon.register_callback(tool, mon.events.PY_START, _on_start)
    mon.set_events(tool, mon.events.PY_START)
    global _tool
    _tool = tool
    atexit.register(_stop)
    threading.Thread(target=_writer, name="coverage", daemon=True).start()
