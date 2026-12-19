# Compose profiles and environment variables

The development profiles are in `docker/compose.yaml`; the arena's compose file is generated per match. Run from the
repository root, with `podman compose` or `docker compose`.

## Profiles

| Profile | Services | Use |
|---|---|---|
| `build` | `build` | builds `native/out/wsock32.dll`: `… --profile build run --rm build` |
| `single` | `civ2` | a single game instance for manual experiments (no hardening, no token) |
| `two-player` | `host`, `client1` | the development network-game pair (`tools/lan_test.py`) |

## The arena's generated compose file

`tools/arena.py start` writes the match's compose file to `arena/compose.json` (`arena/NAME-compose.json` for a match
given `--game-name NAME`, whose containers and project carry the name too) (JSON, which compose reads as YAML),
from `civ2arena.arena.compose_spec`; the project is named `civ2-arena`. For N seats (1-7) it holds:

| Service | Container | What |
|---|---|---|
| `game1` … `gameN` | `civ2-game1` … | the game instances; seat 1 hosts the network game |
| `bot1` … `botN` | `civ2-bot1` … | the sandboxed bots, one per seat |
| `referee` | `civ2-referee` | sets up the match through the game's menus, then follows it (`--watch`) |
| `vncgrid` | `civ2-vncgrid` | every seat in one picture ([spectator mode](../spectator-mode.md)) |
| `scoreboard` | `civ2-scoreboard` | what each seat's bot is telling us, the grid's last tile ([the scoreboard](../spectator-mode.md#the-scoreboard)); left out with `--no-scoreboard` |
| `human` | `civ2-human` | only with `--human-browser`: a game instance with no bot, for a person to play in the browser ([Play against the bots yourself](../guides/play-against-the-bots.md)) |

A match started with `--human` or `--human-browser` has a seat more than it has bots: the referee is told to wait
for a person in the game's lobby (`--humans 1 --human-wait SECONDS` in its command). With `--human` no service is
added: `game1` publishes the game's own port, for the person's own copy of the game to join through.

The bot's volumes: the package at `/bot` (read-only), the seat's data directory `arena/seatN/` at `/data` (writable;
`CIV2BOT_DATA=/data`) and the library over the image's copy (read-only): the repository's `python/civ2bot/civ2bot`, or the
copy `CIV2BOT_LIBRARY` names (`tools/bulk.py deploy`), so a restarted bot runs the library as it stands there. The
Strategist's code comes in its bot package at `/bot` (`python/strategist`, or the copy a deploy made beside the
library's). The referee
gets the library the same way. Both have a
writable `/coverage` too (`arena/coverage/<match>-seatN/`, `.../<match>-referee/`, `CIV2BOT_COVERAGE=/coverage`): the
record of what they exercised, kept from match to match for `tools/coverage.py`.

## Environment variables

Read from `docker/.env` (created by `tools/arena.py`; the file is excluded from git) or from the environment.

| Variable | Meaning |
|---|---|
| `CIV2_TOKEN_1` … `CIV2_TOKEN_7` | the token for each seat's bot server; `tools/arena.py` creates all seven once. Required by the arena's compose file |
| `CIV2_REFEREE` | the referee's own token: it may save and load where a bot may not (the checkpoints are the referee's) |
| `CIV2_STATUS` | the token `tools/arena.py supervise` shows the referee for the seats' state; never given to a bot |
| `CIV2_MOUNT_OPTS` | appended to every bind mount's options in `docker/compose.yaml`: `,z` relabels for SELinux. `tools/arena.py` writes the same options straight into the arena's file |
| `CIV2BOT_LIBRARY` | a copy of `python/civ2bot/civ2bot` to mount instead of the working tree (`tools/bulk.py deploy`), so that a long campaign runs the code deployed, not the code half-edited |

Compose passes the tokens on: the game instance gets its own as `CIV2BOT_TOKEN` and the referee's as
`CIV2BOT_REFEREE`, the bot the seat's as `CIV2BOT_TOKEN` (`Civ2Client` reads it), and the referee all of them as
`CIV2BOT_TOKENS` (comma-separated, host first) with the status token as `CIV2BOT_STATUS_TOKEN`. The match's settings (`--turns`, `--world-size` …) are written into the services' commands.

Every bot also gets the `CIV2BOT_*` settings of whoever starts the match (a match's salt, an experiment's switch),
never a token or a path. A setting for one seat alone is given as `CIV2BOT_SEAT<i>_<NAME>`: seat *i*'s bot gets it
as `CIV2BOT_<NAME>`, and no other bot sees it (`tools/bulk.py` gives a seat its persona so, as
`CIV2BOT_SEAT3_PERSONA`).

## Ports on the host (only `127.0.0.1`)

| Port | What |
|---|---|
| 6100 | [spectator mode](../spectator-mode.md): every seat in one picture (`vncgrid`, noVNC) - <http://localhost:6100/>; another match's from its `--port-base` |
| 5909 | the same over VNC (5910 and up are `tools/match.py`'s instances) |
| 6101 … 6107 | noVNC for `game1` … `game7` - <http://localhost:6101/vnc.html> |
| 6150 | the referee's status of the seats (`GET /seats`, `GET /match`, with the `CIV2_STATUS` token): what `tools/arena.py supervise` reads; and a save of the turn standing asked for (`POST /save`: `tools/arena.py suspend`); `--port-base` + 50 |
| 4993 | only with `--human`: the game's own network port of `game1`, the host of the network game, for a person's own copy of the game to join through. It is published on `127.0.0.1` and on no other address. The game dials this port and no other, so it is not moved by `--port-base`, and one such match runs at a time on a machine |
| 6100 + bots + 1 | only with `--human-browser`: noVNC for `human`, the person's game instance |
| 6080/5900/4950 (+1 for the client) | the `single` and `two-player` profiles: noVNC, VNC, bot server |

The bot server's port is **not** published in the arena: only the referee and the bot's own instance reach it, over
internal networks. `human`, the person's instance of `--human-browser`, is on no bot's network: neither a bot nor the
referee reaches its bot server, and it is started with a token no bot holds.

## Networks

| Network | Members | Property |
|---|---|---|
| `lan` | `game1` … `gameN` (two seats or more), `human` | internal; the game's own network play |
| `bot1` … `botN` | `gameN`, `botN`, the referee | internal; no way out |
| `view` | the game instances, `vncgrid` | ordinary bridge network, to publish the noVNC ports - and `game1`'s game port with `--human`; `vncgrid` reaches the instances' VNC servers over it |
| `scoreboard` | `scoreboard`, `vncgrid` | internal; `vncgrid` reaches the scoreboard's VNC server, and the scoreboard reaches nothing else |
| `status` | the referee | ordinary bridge network, only to publish the status port on the host's localhost |
| `civnet` | `host` (10.22.0.10), `client1` (10.22.0.11) | the `two-player` profile: fixed addresses in 10.22.0.0/24 |

## The game instance's environment

| Variable | Meaning |
|---|---|
| `CIV2BOT_TOKEN` | set: every connection to the bot server must begin with `AUTH <token>` |
| `CIV2BOT_REFEREE` | the referee's token: once the game has a network peer, only a connection that gave this token may save or load ([the trust boundary](game-internals.md#the-trust-boundary)) |
| `CIV2BOT_PORT` | the bot server's port (4950) |
| `CIV2BOT_DEBUG=1` | switches off the [trust boundary](../explanation/parity.md): raw memory, `POST`/`SEND`/`WINLONG`, `SCREENTEXT 0`, the Cheat and Editor menus. Never in a match |
| `HODLL` | arm64 only: x86 emulator under Hangover, `libwow64fex.dll` (default) or `wowbox64.dll` (twice as fast in the UI, +47 MB) |
| `CIV2_VIEW=0` | start without VNC/noVNC (~35 MB less); `civ2ctl view on` in the container starts it later |
| `CIV2BOT_CFG_<KEY>` | overrides a key of [the configuration file](#the-game-instances-configuration-file) for this instance, e.g. `CIV2BOT_CFG_CPUFIX=off` |
| `CIV2_KEEP_DAT=1` | `civ2ctl` keeps the game directory's `CIV2.DAT` (the game's options and latest menu choices) at start instead of writing the project's preferences (`civ2dat`) |
| `CIV2_COPY_EXCLUDE` | patterns not copied to the working directory, case-insensitive (`VIDEO *.AVI`: the container cannot play the movies, and the game hangs in front of them); an empty string copies everything |
| `SCREEN_GEOMETRY` | the virtual screen's size and colour depth (`1280x960x24`, the image's). The entrypoint gives Xvfb's screen and the Wine desktop (`HKCU\Software\Wine\Explorer\Desktops`) that size as the container starts, so another size needs no rebuild (`tools/arena.py start --screen` for every game of a match, `tools/quick.py --screen`, `tools/api_test.py --screen`, `Match(screen=...)`) |

## The game instance's configuration file

`config/civ2bot.cfg` holds the settings of the game instance a player may want otherwise: the patches the DLL makes
to `civ2.exe` (`cpufix`, `stackwalkfix`, `attitudefix` - MGE's attitude bug, `city0fix` - the first city record's missing Coastal Fortress, SAM and SDI, `timerfix` - a race in its timers, `shiftdrag` - Shift held for a dragged Go To, see
[game-internals](game-internals.md#the-exe-file)) and the wait loop's tunables (`idle_max_ms`, `rest_grace_us`).
Every key is in the file with its default and a comment. The directory is mounted read-only at `/opt/civ2-config`
in every game container (`docker/compose.yaml`, the arena's generated file, `tools/quick.py`, `tools/match.py`), and
`civ2ctl` copies the file next to `civ2.exe` at every start of the game, where the DLL reads it as it is loaded: a
change takes effect at the next restart, no rebuild. `key = value` lines, `#` comments, switches take on/off. An
environment variable `CIV2BOT_CFG_<KEY>` overrides one key for one instance. `PING` reports what took effect
(`cpufix=ours|off`, `attitudefix=ours|off|none`, `city0fix=ours|exe|off|none`, `timerfix=ours|loading|off|none|absent`, `shiftdrag=ours|off|none`, `config=file|none`); `tools/api_test.py` checks it.

## Hardening

| | Bot container (`botN`, the referee) | Game container (`gameN`) |
|---|---|---|
| Root file system | read-only, `/tmp` as tmpfs (16 MB, `noexec`) | writable (the game saves in its directory) |
| Capabilities | none | only those the entrypoint needs: `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETUID`, `SETGID`, `KILL` |
| `no-new-privileges` | yes | yes |
| User | 10001 | the entrypoint switches to `civ` before the game starts |
| Caps | 256 MB, 0.5 CPU, 64 pids | 2 GB, 1.5 CPU, 512 pids |
| Restart | never (`restart: "no"`) | - |
| Volumes | the bot package and the library, read-only; the seat's data directory and `/coverage`, writable | the game files, the DLL and the configuration, read-only |

`vncgrid` is our code, not a bot's, hardened the same way and on `view` and `scoreboard` only: [Spectator mode](../spectator-mode.md).
The scoreboard too: read-only root, no capabilities, `no-new-privileges`, uid 65534, 128 MB, 0.25 CPU, 32 pids, one
volume - the match's log folder `arena/logs/MATCH/` at `/logs`, read-only - and the network `scoreboard` alone.
