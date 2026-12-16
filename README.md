# civ2bot – bot API for Civilization II Multiplayer Gold Edition

[![Five Civilization II game screens from one network game in a three-by-two grid, with the scoreboard as the sixth tile](docs/assets/vncgrid-match.webp)](https://arvidma.github.io/civ2bot-public/)

*One network game, five bots: each seat is a Strategist bot playing against the other four, shown at once in the
[spectator grid](docs/spectator-mode.md) with the scoreboard as its sixth tile.*

**Documentation: <https://arvidma.github.io/civ2bot-public/>**

A programmatic API that lets a bot take a human player's seat in Civ2 MGE – in single-player mode or
in a network game with other bots and humans – with **exactly the information and the possible actions
that the game's GUI gives a human**.

How it works: a real game instance runs under Wine in a container. A small DLL (`wsock32.dll`) that the game
loads by itself patches a few bugs in the game, captures what is drawn on the screen and runs a small server inside
the game process. The Python library `civ2bot` talks to that server and gives a bot typed snapshots of the
game and plans for changing it. All input goes the same way as a human's (menu choices, keys, clicks),
so the game itself handles rules, simulation and network sync.

**The documentation** is a site, published at <https://arvidma.github.io/civ2bot-public/> (mkdocs-material, organised
according to Diátaxis), from `docs/`; to read it locally:

```sh
python3 -m venv .venv && .venv/bin/pip install -r docs/requirements.txt
.venv/bin/mkdocs serve          # http://localhost:8000
```

| Do you want to … | Read |
|---|---|
| watch a match (half an hour the first time) | [Your first match](docs/getting-started/first-match.md) |
| write a bot | [Your first bot](docs/getting-started/first-bot.md), [Bot API overview](docs/bot-api.md), [A planning bot, the Strategist](docs/explanation/strategist.md) |
| play against the bots yourself, from your own copy of the game | [Play against the bots yourself](docs/guides/play-against-the-bots.md) |
| run someone else's bot without trusting it | [Using other bots](docs/guides/using-other-bots.md), [The security model](docs/explanation/security-model.md) |
| understand how it fits together | [The architecture](docs/explanation/architecture.md), [Parity](docs/explanation/parity.md), [The shape of the API](docs/api-design.md) |
| know what does not work yet | [Known limitations](docs/known-limitations.md), [Roadmap](docs/ROADMAP.md) |
| develop the project | [Tools](docs/tools.md), [Roadmap](docs/ROADMAP.md), [Game internals](docs/reference/game-internals.md), [CLAUDE.md](CLAUDE.md), [docker/README.md](docker/README.md) |

## Prerequisites

- **Your own copy of Civilization II: Multiplayer Gold Edition, version 5.4.0f (Patch 3)**, copied to
  `resources/civ2mpg/` (the directory that holds `civ2.exe`). The game is not part of this repository and is never
  distributed with it; the tools check the file before they start a container
  ([Your first match](docs/getting-started/first-match.md)).
- **Podman 5** with a compose provider (`podman compose` calls `podman-compose` or `docker-compose`), or **Docker**
  with the compose plugin. The game container is Linux on every host and is built for the host's CPU (`linux/amd64`
  with WineHQ's Wine, `linux/arm64` with Wine via Hangover). Tested with rootless Podman on Fedora x86_64 (SELinux
  enforcing) and on macOS with Apple Silicon; Windows hosts and Docker on Linux are untested.
- **About 6 GB of free disk** for the images (the game image is 3.5-5 GB, depending on the CPU).
- **Python 3.11+** on the host, for the tools. No third-party packages (except for building the documentation).
- Optional: the submodule `resources/Civ2-UI-Additions` (`git submodule update --init`), a reference for the game's
  symbols and addresses. Nothing is built from it.

## Getting started

```sh
git clone https://github.com/arvidma/civ2bot-public.git && cd civ2bot-public
cp -r /path/to/your/Civ2 resources/civ2mpg       # your own copy of the game
tools/arena.py start bots/expansion               # one bot in a sandbox against the game's AI; the first start builds
                                                  # the images and the DLL (several minutes)
# watch every seat at http://localhost:6100/, or seat 1 at http://localhost:6101/vnc.html
tools/logs.py follow --match '' --level INFO      # the match's log, in another terminal
tools/arena.py start bots/expansion bots/simple   # one seat per bot (1-7): a network game; a path twice = two seats
tools/arena.py down
```

Bot code never runs on the host: `tools/bots.py add` fetches a package as data and locks its contents, and
`tools/arena.py` runs each bot in a container without network (except its own game instance), without privileges and with a
read-only filesystem - your own bots too. Developing a bot means editing it on the host and restarting its container
(`tools/arena.py restart SEAT`); it keeps its memory in its seat's data directory - see
[Develop and debug](docs/guides/develop-and-debug.md).

## How strong is the included bot?

`bots/strategist` plays whole games. Alone against the game's AI it wins most standard games on Chieftain and
Warlord (nearly always by the space race), about two in five on Prince, and rarely above that; it is weakest at war. The figures and the known weaknesses are in
[Known limitations](docs/known-limitations.md).

## Directory structure

```
docs/          the documentation site (see the table above); mkdocs.yml
docker/        the images: the game container, the DLL's build container, the bots' sandbox; compose.yaml
native/        the DLL loaded into the game (wsock32-shim/); out/ is its build output, mounted into the container
config/        civ2bot.cfg: the game instance's settings (the DLL's patches a player may want otherwise), every key with its default
python/        three Python projects, each with its tests: civ2bot (the library: each module's docstring says what it
               is for), civ2arena (running matches of bots: the arena, its log store, results, the scoreboard) and
               strategist (the reference bot, also the bot package bots/strategist links to)
bots/          bot packages: simple, expansion, strategist (a link), template (skeleton) - and the ones you install
tools/         the development tools and the matches' tools (docs/tools.md); fixtures/ the saves the tests load
requirements-dev.txt  the three projects as editable installs and mypy, for type checks and an IDE
vncgrid/       spectator mode: several VNC servers as one tiled picture (Go)
resources/     the game (civ2mpg/, ignored by git) and the Civ2-UI-Additions submodule (reference)
saves/         saved matches (ignored by git); arena/ a match's data directories and logs (ignored by git)
notes/         your own private repository of notes and tools, if you keep one (ignored by git; docs/guides/develop-and-debug.md)
```

The principles the project keeps - parity with a human player, input like a human, immutable snapshots and pure
plans - are in [CLAUDE.md](CLAUDE.md); the game's code is reverse-engineered for interoperability (EU directive
2009/24/EC art. 6) and not distributed.

## License

MIT – see [LICENSE](LICENSE). The editbox fix in `native/wsock32-shim/civ2patch.c` is ported from
[Civ2-UI-Additions](https://github.com/FoxAhead/Civ2-UI-Additions) (FoxAhead, MIT);
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists it and the rest of the third-party work. Civilization II is a
trademark belonging to its respective owners; the project contains none of the game's program or data files
(`tools/fixtures/` are saved game states that the tests load).
