# Container environment

To **run matches with bots in a sandbox** (`tools/arena.py`, the image `civ2-botbox`): see
`docs/guides/running-matches.md` and `docs/reference/compose.md`. The rest of this file describes the game container and
the development environment.

## civ2-base

Civ2 MGE under Wine in a Linux container. On macOS and Windows the container runs in the engine's VM, so the image
varies with the CPU architecture, not with the host's operating system. The Dockerfile has one stage per
architecture and `podman build` picks the one for the host (`TARGETARCH`):

| Stage | Hosts | Wine |
|---|---|---|
| `wine-amd64` | Linux, Windows (WSL2/Docker Desktop, Podman machine), Intel Macs | WineHQ's packages (`winehq-stable`, pinned) |
| `wine-arm64` | Apple Silicon, Linux on arm64 | [Hangover](https://github.com/AndreRH/hangover) |

On arm64 ordinary x86 Wine cannot be run sensibly: an amd64/i386 container would be emulated in its entirety by QEMU
(and Rosetta for Linux does not support 32-bit code). Hangover is Wine built for arm64, where only the Windows program's
x86 code is emulated by FEX (default) or Box64. Choose the emulator with `HODLL=libwow64fex.dll` or
`HODLL=wowbox64.dll`. Both variants use the same Wine generation (11).

Tested: Apple Silicon (Podman 5 with a libkrun VM) and Fedora x86_64 (rootless Podman 5, SELinux enforcing).

The game files are not built into the image but mounted read-only at `/opt/civ2-src`
and copied at start to a private working directory (`/home/civ/civ2`).

### Building and running

```sh
podman build -t civ2-base docker/civ2-base

podman run --rm --name civ2 \
    -p 127.0.0.1:6080:6080 -p 127.0.0.1:5900:5900 -p 127.0.0.1:4950:4950 \
    -v "$PWD/resources/civ2mpg:/opt/civ2-src:ro" \
    -v "$PWD/native/out:/opt/civ2-overlay:ro" \
    -v "$PWD/config:/opt/civ2-config:ro" \
    civ2-base
```

The second volume overlays `native/out/wsock32.dll` (build it first, see below); the third holds `civ2bot.cfg`,
the instance's settings (the DLL's patches a player may want otherwise, every key with its default), copied next to
`civ2.exe` at every start; port 4950 is the bot server.
On a host that enforces SELinux add `,z` to both volumes' options (`:ro,z`), see [SELinux](#selinux).

Then open <http://localhost:6080/vnc.html> (noVNC) or connect a VNC client
to `localhost:5900` (macOS: `open vnc://localhost:5900`). No password;
the ports are bound to localhost.

Commands to the entrypoint: `civ2` (default), `shell` (only the desktop),
or any command, e.g. `wine notepad`.

With compose (requires `podman-compose` or `docker-compose`):

```sh
podman compose -f docker/compose.yaml --profile single up --build
podman compose -f docker/compose.yaml --profile two-player up      # host :6080, client :6081
```

### Fast test cycles

```sh
podman build -t civ2-build docker/build          # once
tools/quick.py                # build DLL → restart the game → load senior.sav → summary            (~5 s)
tools/quick.py --menu         # stay in the main menu; noVNC at http://localhost:6070/vnc.html
tools/lan_test.py             # host + client into the same LAN game, verified via the bot API     (~22 s)
tools/lan_test.py --new-game  # same, but a new game with world building instead of a saved network game (~+10 s)
tools/lan_test.py --fresh --build
tools/api_test.py             # 24 checks of the bot API against senior.sav and the fixtures       (~5 min)
tools/match.py start|status|bots|sync|save|screenshot|stop     # the match suite, see docs/tools.md
```

How the cycles are kept short:

- **The Wine prefix is baked into the image** (fonts, `CIV.INI` with the herald warning acknowledged), so a cold
  container start goes straight to the main menu.
- **The containers are reused.** `civ2ctl restart` (in the container) only restarts the game process and
  applies the overlay, i.e. a freshly built DLL: ~2 s. `civ2ctl` also restores `CIV2.DAT`, where
  the game keeps its options and the latest menu choices, from the project's preferences (`civ2dat` in the image
  writes the file from a table of the options) – whatever the player's own installation had.
- **No fixed pauses.** `python/civ2bot/civ2bot/dev/ui.py` asks the bot server which dialog is shown
  (`DIALOG` = section name in GAME.TXT, `WINDOWS` = window titles) and waits for exactly that one before anything
  is pressed. All input goes through the bot server (`KEY`, `TEXT`, `CLICK`) – the same channel the bots use.
- **The LAN test starts from a saved network game** (`tools/fixtures/lanfix.net`, turn 1, two human
  seats): skips seven setup dialogs and "Building World".
- Every dialog change costs ~0.5 s in the game itself (the button animation), so the number of dialogs is what can
  be influenced.
- Run long test series under `caffeinate -i -s`: if the computer falls asleep the Podman VM is paused, its clock
  falls behind and tests appear to hang. Fix the clock with
  `podman machine ssh "sudo date -s @$(date +%s)"`.
- The movies (`VIDEO/` and `*.AVI`, 270 MB) are not copied into the working directory (`CIV2_COPY_EXCLUDE`, matched
  case-insensitively). They must stay out: the container cannot play them, and the game then waits forever in front of
  a black video window – at start (the intro) and during play (wonders, the council).
- **The viewer stack is optional.** `CIV2_VIEW=0` starts the container without VNC/noVNC (~35 MB less per instance);
  `civ2ctl view on|off` turns it on and off in a running container.

The LAN test uses the compose profile `two-player`: host (`10.22.0.10`) and client (`10.22.0.11`);
the client finds the game via XDaemon's UDP broadcast (port 4994) and the game then runs over TCP 4993.

**The `wsock32.dll` shim is necessary.** XDaemon assumes socket buffers of
0x2000 bytes; with larger values the TCP connection comes up but the handshake
gets stuck at "waiting for the game machine to connect". Wine forces the
buffer up to at least 64 KB, so sysctl (`tcp_rmem`) does not help. The shim
(`native/wsock32-shim`) is mounted via `/opt/civ2-overlay`, copied to
the game directory and loaded through `WINEDLLOVERRIDES=wsock32=n,b`.

The same DLL also patches `civ2.exe` in memory at start (`civ2patch.c`): a
CPU fix (blocking wait instead of the game's busy loop), UIA's
editbox fix, which makes Enter work as OK in text fields, a stop for the game's endless stack walks, and the fix
for MGE's attitude bug (`config/civ2bot.cfg` switches the last three). The DLL also tracks
which dialog is shown (`dialogs.c`), captures the text drawn in the windows
(`screentext.c`) and runs the bot server (`botserver.c`), which all input goes through.
Addresses and measurements are in `docs/reference/game-internals.md`.

### SELinux

On a host that enforces SELinux (Fedora, RHEL ...) a container may only read directories labelled `container_file_t`;
otherwise the game's entrypoint cannot find `civ2.exe` and `make` in the build container fails with *Permission denied*.
The tools handle it: `civ2bot.dev.host.volume()` adds the mount option `z` when `/sys/fs/selinux/enforce` is `1`, and
`tools/arena.py` and `tools/lan_test.py` set `CIV2_MOUNT_OPTS=,z` for `docker/compose.yaml`. The engine then relabels
the mounted directories (shared between containers): `resources/civ2mpg/`, `native/out/`, the bot packages, and the
whole repo for the DLL build. By hand:

```sh
podman run ... -v "$PWD/resources/civ2mpg:/opt/civ2-src:ro,z" -v "$PWD/native/out:/opt/civ2-overlay:ro,z" -v "$PWD/config:/opt/civ2-config:ro,z" civ2-base
CIV2_MOUNT_OPTS=,z podman compose -f docker/compose.yaml --profile single up
```

`restorecon -RF .` restores the home directory's labels (without `-F` it skips `container_file_t`).

### Controlling the game process and taking screenshots

```sh
podman exec civ2 civ2ctl restart          # restart the game (applies a new DLL); also start | stop | status | view on|off
podman exec civ2 civ2ctl status           # exit 0: the game runs; 3: the container is starting it; 1: it is not running
podman exec -u civ civ2 import -display :0 -window root /tmp/s.png && podman cp civ2:/tmp/s.png .
```

### Known quirks

- The image is about 3.5 GB on arm64 (the Hangover package) and 4.3 GB on amd64 (Wine for both amd64 and i386,
  with only the recommended libraries the game uses: no OpenGL/Vulkan). The Podman VM needs a few GB free when building; clean up with
  `podman image prune` on "no space left on device".
- **A Wine virtual desktop** the size of the screen is set in the prefix: Wine places and maximises the game's windows
  itself instead of asking the window manager (openbox), which does not always comply in time. The bot API recognises
  the map and status windows by their size and position in the maximised main window.
- Without the `wsock32.dll` overlay Civ2 busy-loops and uses ~100% of a core
  per instance. With the CPU fix in `civ2patch.c` an instance at rest uses ~7% of a core and ~150 MB.
  The game polls the network in the same loop, so the fix sleeps at most 1 ms at a time and only when the loop
  has spun empty for 20 ms; it sleeps up to 10 ms only when the network is quiet and the game is waiting for the player
  (`idle_max_ms` in `config/civ2bot.cfg`). `cpufix = off` there turns the fix off.
- No sound (no sound device in the container) – the game only logs an error about CD audio.
- The host directory has permissions `700`; therefore the container starts as root,
  copies the files and then switches to the user `civ` (uid 1000).
