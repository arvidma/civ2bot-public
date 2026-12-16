# Third-party notices

civ2bot itself is under the MIT licence in [LICENSE](LICENSE). This file lists the work of others that the repository
contains, is derived from, or pulls in when you build or run it.

## Code in this repository derived from others

### Civ2-UI-Additions (FoxAhead, MIT)

<https://github.com/FoxAhead/Civ2-UI-Additions>

- **Ported code:** the editbox fix in `native/wsock32-shim/civ2patch.c` is a port of `PatchEditBox64Bit`
  (`src/Patches/UiaPatch64Bit.pas`).
- **Reference:** structure layouts, field offsets and function addresses in `civ2.exe` follow UIA's symbol map
  (`src/Civ2Types.pas`, `src/Civ2Proc.pas`, `src/Civ2ProcImplF.inc`). The files that use them say so:
  `native/wsock32-shim/botserver.c`, `dialogs.c`, `cityglobals.c`, `wsock32.c`, `python/civ2bot/civ2bot/layout.py` and
  `docs/reference/game-internals.md`.
- **Written independently, same fix:** the AI attitude fix in `civ2patch.c` (UIA's no. 44, `UiaPatchAI.pas`).
- The submodule `resources/Civ2-UI-Additions` is an optional reference checkout. It is not built or shipped.

UIA's licence, which applies to the ported parts:

```text
MIT License

Copyright (c) 2022 FoxAhead

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### IDA-Projects (FoxAhead, no licence)

<https://github.com/FoxAhead/IDA-Projects>. Function names of the form `Q_Name_sub_XXXXXX` in
`docs/reference/game-internals.md` come from its decompilation of `civ2.exe`. It has no licence, so it is used only
as a cross-check. No code is copied from it.

### civ2patch (vinceho, GPL)

<https://github.com/vinceho/civ2patch>. No code is taken from civ2patch or from UIA's port of it
(`UiaPatchCPUUsage.pas`). The CPU fix in `civ2patch.c` patches the same four `PeekMessageA` call sites in `civ2.exe`
and watches the same message filter (957). Those are facts about the game's executable. The wait logic is the
project's own.

## Built on your computer, not shipped

The repository ships no binaries or container images. `tools/arena.py` and `tools/quick.py` build the images locally
from public packages:

| Image | Contents (licence) |
|---|---|
| `civ2-base` (`docker/civ2-base`) | Debian trixie; Wine from WineHQ (LGPL-2.1) on amd64, or Hangover (Wine with FEX) on arm64; Xvfb (MIT/X11), x11vnc (GPL-2.0), noVNC (MPL-2.0), websockify (LGPL-3.0), Openbox (GPL-2.0+), Liberation fonts (SIL OFL 1.1), xdotool (BSD-3-Clause), ImageMagick (ImageMagick licence), tini (MIT). Each package's terms are in `/usr/share/doc/<package>/copyright` in the image. |
| `civ2-build` (`docker/build`) | Debian trixie; mingw-w64 GCC, used to build `wsock32.dll` (GCC runtime library exception; mingw-w64 runtime licences in the image) |
| `civ2-botbox` (`docker/botbox`) | the official `python:3.13-slim` image (Python Software Foundation licence) |
| `civ2-scoreboard` (`docker/scoreboard`) | the official `python:3.13-slim` image (Python Software Foundation licence); Pillow 12.0.0 from PyPI (MIT-CMU licence, the "HPND" licence of the Python Imaging Library); the DejaVu fonts from Debian's `fonts-dejavu-core` (Bitstream Vera Fonts licence, with the DejaVu changes in the public domain), whose copyright file is at `/licenses/fonts-dejavu-core` in the image |
| `civ2-vncgrid` (`vncgrid/`) | the `vncgrid` binary, built with Go 1.24 (the Go standard library, BSD-3-Clause, is linked in), and noVNC (MPL-2.0), copied unmodified from Debian's `novnc` package. Its copyright file is at `/licenses/novnc` in the image. |

## Dependencies

- **Python library (`civ2bot`):** no runtime dependencies (`python/civ2bot/pyproject.toml` `dependencies = []`); the
  Strategist (`python/strategist`) depends on civ2bot alone.
- **The scoreboard** (`civ2arena.scoreboard`, run only in its image): Pillow (MIT-CMU) to draw, the DejaVu fonts
  (Bitstream Vera licence and public domain) to write with.
- **Go (`vncgrid`):** the standard library only (BSD-3-Clause, the Go Authors).
- **Documentation site** (`docs/requirements.txt`, not part of the library): MkDocs (BSD-2-Clause), Material for
  MkDocs (MIT), mkdocstrings (ISC).
- **Development:** mypy (MIT) for type checking.

## Civilization II

Civilization II is a trademark belonging to its respective owners. This project is not affiliated with or endorsed
by them. The repository contains no files from the game: you need your own copy of *Civilization II: Multiplayer
Gold Edition* (5.4.0f, Patch 3), placed in `resources/civ2mpg/`, which git ignores. The project contains facts about
the game: addresses in its executable, its rules' figures, and the names of the sections and lines in its text files.
The test saves in `tools/fixtures/` were made with the game by this project, and they contain no files from the game.
