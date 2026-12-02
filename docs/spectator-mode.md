# Spectator mode

Spectator mode is one picture of a whole match: every player's game view as a tile in a grid, and as the last tile
the scoreboard - what each seat's bot is telling us. The grid is `vncgrid`, a small, general-purpose component in
the repository's `vncgrid/` directory; the scoreboard is a picture of its own that `vncgrid` shows as one more
source ([below](#the-scoreboard)).

## Watching a match

`tools/arena.py start` starts `vncgrid` with the game instances, one source per seat. Open <http://localhost:6100/> (noVNC in the
browser), or point a VNC viewer at `localhost:5909`.

| Viewer input | Effect |
|---|---|
| click a player's tile, or press `1`-`9` | focus that player; the focused player again: back to the grid |
| `Tab` | switch between grid and focus |
| `0`, `Escape` | grid |
| `+`, `-` | change the focused tile's share of the picture by 0.05 (0.2-0.9); the value is written to the log |

The number in each tile's corner is its key; tile *n* is player *n*, and the scoreboard's is the number after the last
player's (6 with five players). The layout is shared by everyone watching. The input goes to `vncgrid`'s layout and
nowhere else (see below). `tools/arena.py start --no-scoreboard` leaves the scoreboard out.

## Constraints from the project's principles

- **Input like a human**, inverted: a spectator is not a player and gets no seat, so there is *no* path from a
  spectator to a game instance - not a filtered one. This holds by construction: the component that talks to the
  games has no code that could send them input (below).
- **Parity.** The grid shows nothing a player at that seat couldn't already see: it is the same framebuffer as their
  own noVNC view. The scoreboard shows what the bots write to their logs - their own words and the figures they
  read off their screens - and never reads a game.
- **Security model.** Only the referee reaches every game instance's bot-server network (`bot1`, `bot2`, ...);
  everything else is confined to its own player's segment ([Compose profiles](reference/compose.md)). A component
  that reads game state from *all* instances is, by that model, as trusted as the referee.

## The video grid: vncgrid

```mermaid
flowchart LR
  subgraph game1["game1 (Wine)"]
    vnc1["x11vnc :5900"]
  end
  subgraph gameN["gameN (Wine)"]
    vncN["x11vnc :5900"]
  end
  subgraph vncgrid["vncgrid (FROM scratch)"]
    sources["watch-only RFB clients"]
    compositor["compositor<br/>(layout)"]
    server["RFB server<br/>+ WebSocket for noVNC"]
  end
  viewer["VNC viewer / noVNC"]

  vnc1 --> sources
  vncN --> sources
  sources --> compositor --> server --> viewer
  viewer -. "keys and clicks: layout only" .-> compositor
```

`vncgrid` knows nothing about Civilization II: it takes a list of VNC servers and serves one picture. It is written
in Go with only the standard library, builds to one static binary and runs in an image `FROM scratch` (the binary and
noVNC's files). Its own README (`vncgrid/README.md`) documents all flags.

- **Frame source.** Every game container already runs `x11vnc` on its own display (`docker/civ2-base/entrypoint.sh`,
  `civ2ctl view on`); `vncgrid` connects to it as an ordinary, shared VNC client. Nothing new runs in the game
  container.
- **Watch-only by construction.** The client side of `vncgrid` can put exactly three messages on the wire:
  SetPixelFormat, SetEncodings and FramebufferUpdateRequest. There is no function that could send KeyEvent,
  PointerEvent or ClientCutText, and the unit tests check every message the client sends against that list.
  One source is told a fourth thing, the size of its tile: the scoreboard (below), which draws a picture of its own
  and is marked `,fit`. A game instance's source is not, and does not tell its server that it knows how to ask.
- **The output is VNC, and viewer input stops at the layout.** Viewers connect to `vncgrid`'s own RFB server, so any
  VNC viewer or noVNC works, and they can steer the layout. Their keys and clicks go to the layout code and end
  there: nothing connects the viewer side to the client side except the finished picture.
- **On demand.** `vncgrid` connects to the game instances only while somebody is watching, and disconnects 10 s after
  the last viewer leaves: an unwatched match costs the games nothing.
- **Scaling.** Each picture is scaled to its tile with its shape kept, by averaging when it shrinks so the game's text
  stays as legible as the size allows.

### Layout

In the **grid** layout all tiles are the same size, and the grid is the one (columns x rows) that gives the pictures
the most room; on a tie the squarer grid wins. In the **focus** layout the focused tile takes half the width
(`--focus-ratio`, default 0.5) and the others share the other half in a grid of their own. With the default 1920x1080
canvas and 4:3 game screens:

| Players | Grid | Focus: the others' grid |
|---|---|---|
| 2 | 2x1 | 1x1 |
| 3 | 2x2 | 1x2 (one above the other) |
| 4-5 | 2x2 / 3x2 | 2x2 |
| 6-7 | 3x2 / 3x3 | 2x3 |

The scoreboard counts as a tile: five players and the scoreboard make the 3x2 grid.

*Pins* are sources shown at their own size along an edge, outside the tiles.

### Placement and hardening

The service `vncgrid` in the arena's generated compose file runs on the `view` network, which the game
instances are already on to publish their noVNC ports, and on `scoreboard`, the internal network it shares with the
scoreboard alone. Read-only root, no capabilities, `no-new-privileges`, uid 65534,
256 MB, one CPU. Ports 6100 (noVNC) and 5909 (VNC) are published on `127.0.0.1` only; noVNC's WebSocket accepts only
pages `vncgrid` served itself, so other web sites open in the same browser cannot connect to it.

`vncgrid` is on no `bot*` network and has no tokens. On `view` it can reach every port the game instances listen on,
including the bot server's (4950), which answers only to a token, and their own noVNC (6080). That is acceptable
because `vncgrid` is our code, not a bot's; the separation that matters - bots confined to their own instance - is
unchanged.

## The scoreboard

```mermaid
flowchart LR
  bots["bot1 ... botN"] -- "their log records" --> logserver["log server (host)"]
  logserver --> store["arena/logs/MATCH/seatN.jsonl"]
  store -- "read-only mount" --> scoreboard["scoreboard<br/>(network: scoreboard)"]
  scoreboard -- "watch-only RFB" --> vncgrid
```

The service `scoreboard` (`python -m civ2bot.dev.scoreboard`, image `civ2-scoreboard` from
`docker/scoreboard/Dockerfile`: Python, Pillow and the DejaVu fonts) draws a dark panel, "What the bots are telling
us", with one card per seat:

| On the card | From the seat's log (stream `BOT`) |
|---|---|
| seat number and people; government | the latest `METRICS` record's fields `people`, `government` |
| posture | the latest `PLAN` record's field `posture` |
| cities, citizens, units, gold | the latest `METRICS` record's fields `cities`, `citizens`, `units`, `gold` |
| the plan line | the text of the latest `PLAN` record, then of the latest `RESEARCH` record |
| statements, newest first | the bot's records at level `IMPORTANT` ("what changes the course of the match") and those it marks with the field `spectators=True`, the latest six; as many as fit |

The topics are read by name, so any bot that logs them gets the whole card; a bot that logs none of them still shows
its statements. The Strategist logs all of them, and marks its purchases, the ferries it plans and the outcome of each
strike. What a bot writes at `IMPORTANT` or marks is therefore shown to spectators: it is the bot's public voice. The library's own records (stream `API`) and the referee's are never shown.

- **Source.** The match's kept log, `arena/logs/MATCH/seatN.jsonl` ([The log](guides/logging.md)), mounted read-only
  at `/logs`. `tools/arena.py start` makes the folder before the match comes up. The scoreboard follows each file
  from where it last read (a file begun again is read from its start), and looks at a raw line before it parses it:
  most of a kept log is not shown. It sees what the log server keeps: the default rules keep the bots' `INFO` and
  above.
- **Refresh.** Every 5 s (`--every`) while somebody watches, and drawn again only when a card changed. While nobody
  watches it reads nothing, like `vncgrid`, which connects to it only while it has viewers.
- **Untrusted input.** A seat's records are written in the bot's sandbox: every field is checked for its kind, a
  text has its control characters blanked and is cut, a figure that is not a plausible count is dropped.
- **Drawn at its tile's size.** `vncgrid` asks it for a picture of exactly the tile it is given, and again when
  the layout changes the tile; the scoreboard draws the board anew at that size (200x150 to 4096x4096; the text
  scales with the side that has the least room). Nothing is scaled between the two, so the text is as sharp as
  it was drawn. What a browser does to the whole canvas after that is the viewer's.
- **Watch-only.** It serves one picture over RFB (security type None, Raw encoding). After the handshake it sends
  only FramebufferUpdate; the one thing a viewer can ask for is the picture's size. A viewer's keys, clicks and
  clipboard text are read so the stream stays in step and are then dropped. It opens no connection of its own, and the unit tests (`tests/test_scoreboard.py`) hold it to both.
- **Placement.** It is on one network, `scoreboard`, which is internal and holds `vncgrid` alone: it reaches no
  game, bot or referee and has no way out, publishes no port and holds no token. Read-only root, no capabilities,
  `no-new-privileges`, uid 65534, 128 MB, a quarter of a CPU, 32 processes.
