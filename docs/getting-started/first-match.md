# Your first match

You will set up the environment, start a match where a bot plays against the game's AI, and watch while it plays.
Allow half an hour the first time, most of which is waiting for the images to build.

## What you need

- **Your own copy of Civilization II: Multiplayer Gold Edition, version 5.4.0f (Patch 3).** The project contains none
  of the game's files and never distributes them.
- **Podman 5 with a compose provider** (`podman compose` hands over to `podman-compose` or `docker-compose`, so one
  of them must be installed), or **Docker** with the compose plugin. Rootless Podman works.
- **About 6 GB of free disk** for the images, and a few hundred MB of memory per seat while a match runs.
- **Python 3.11 or newer** on your computer, for the tools. No third-party packages.
- **Git.**

The game runs under Wine inside a Linux container, so nothing of Wine or the game is installed on your computer. On
macOS and Windows the containers run in Podman's or Docker's virtual machine; give it at least 4 GB of memory.

## 1. Get the code and add the game

```sh
git clone https://github.com/arvidma/civ2bot-public.git && cd civ2bot-public
```

Copy the directory of your installed game - the one with `civ2.exe` and the game's `.TXT`, `.GIF` and
`.DLL` files - to `resources/civ2mpg/`, so that `resources/civ2mpg/civ2.exe` exists:

```sh
cp -r /path/to/your/Civ2 resources/civ2mpg
```

The directory is ignored by git. The movies (`Video/`) are not needed: the container leaves them out.
Check the copy - the answer must say `supported=True`:

```sh
python3 -c "import sys; sys.path.insert(0, 'python'); from civ2bot.dev.host import inspect_game_exe as i; print(i('resources/civ2mpg/civ2.exe'))"
```

!!! warning "The right version"
    Every memory address in the project applies to `civ2.exe` 5.4.0f (Patch 3), 2,489,344 bytes. With any other
    version the tools refuse to start. A copy modified by the common static patches (such as
    `Civ2x64EditboxPatcher`) is fine: the DLL recognises them and leaves alone what they have already fixed.

!!! note "SELinux (Fedora, RHEL ...)"
    The containers may only read directories that are labelled for them. The tools add the mount option `z` when your
    computer enforces SELinux, which relabels `resources/civ2mpg/`, `native/out/` and the bot packages (and the whole
    repo when the DLL is built). If you run `podman compose` by hand, set `CIV2_MOUNT_OPTS=,z` yourself.

## 2. Start a match

```sh
tools/arena.py start bots/expansion
```

The first time, this takes several minutes: it builds the images (the game container `civ2-base`, 3.5-5 GB; the
DLL's compiler `civ2-build`; the bots' sandbox `civ2-botbox`; the spectator grid `civ2-vncgrid`), compiles the DLL
(`native/out/wsock32.dll`), creates random tokens in `docker/.env` and writes the match's compose file to
`arena/compose.json`. Then it starts four containers:

| Container | What it does |
|---|---|
| `civ2-game1` | the game itself, under Wine |
| `civ2-referee` | *the referee*: clicks its way through the game's menus to a new game, then follows it and logs each turn |
| `civ2-bot1` | the sandbox where the bot `expansion` runs; its memory and its log's outbox are in `arena/seat1/` |
| `civ2-vncgrid` | every seat in one picture: <http://localhost:6100/> |

You can build the images beforehand instead, e.g. `podman build -t civ2-base docker/civ2-base`
(see `docker/README.md`). With Docker, add `--engine docker` to every `tools/arena.py` command.

The terminal shows the containers' own output. The match's log - the referee's and the bot's - is read with
`tools/logs.py`; follow it in another terminal:

```sh
tools/logs.py follow --match '' --level INFO --brief
```

```
10:42:09 INFO      referee.setup t1 the match: 1 seat(s), a 50x80 map of 4000 tiles
10:42:11 INFO      referee.setup t1 the single-player game is running
10:42:15 INFO      bot.units expansion t1 Settlers #0 (48,22): Build New City
10:42:40 INFO      api.summary t1 turn 1: 12 actions (0 not done) in 2.1 s; 640 commands, 1.9 s waiting for replies
```

## 3. Watch the game

The match publishes its ports on your computer's `localhost` only:

| Address | What |
|---|---|
| <http://localhost:6100/> | spectator mode: every seat in one picture, watch-only ([Spectator mode](../spectator-mode.md)) |
| <http://localhost:6101/vnc.html> | seat 1's game in noVNC (seat N on port 6100+N); press **Connect** |

In noVNC you see the game's window exactly as the bot "sees" it: it clicks in menus, answers dialogs and moves
units. You can click too - the bot and you share the mouse, so keep your hands off unless you mean it.

If a port is taken, `start` says so; give the match others with `--port-base 6200`.

## 4. Shut down

Press ++ctrl+c++ in the terminal (or start with `-d` to run in the background): the script stops the match's
containers and says when they have stopped. Then remove them:

```sh
tools/arena.py down
```

The referee's saves are kept in `saves/` first.

## What actually happened?

The bot never ran on your computer. Its code was mounted read-only in a container without network access (except to its
own game instance), without privileges and with a read-only file system. Read [The security model](../explanation/security-model.md)
for the full reasoning.

**Next step:** [write your first bot](first-bot.md), or let two bots meet with `tools/arena.py start bots/expansion bots/simple`
([Running matches](../guides/running-matches.md)). To watch a bot that plays a whole game, start `bots/strategist`
(a match runs for hours; see [Known limitations](../known-limitations.md) for what to expect of it).
