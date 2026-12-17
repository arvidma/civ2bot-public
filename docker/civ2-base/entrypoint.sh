#!/bin/bash
# Starts X (Xvfb), the window manager, VNC/noVNC and then the game.
# The container lives on even if the game exits, so that the game can be restarted
# with `podman exec <c> civ2ctl restart` without restarting X/Wine.
#   civ2 [savefile]  start the game (default)
#   shell            just the desktop
#   <command>        run an arbitrary command in the environment, e.g. "wine notepad"
set -euo pipefail

log() { echo "[entrypoint] $*" >&2; }
echo starting > /tmp/civ2.state   # civ2ctl status: the game is on its way, not gone (the copy below takes a while)
as_civ() { setpriv --reuid=civ --regid=civ --init-groups env HOME=/home/civ "$@"; }

# The game writes in its own directory (save files, logs, CIV2.DAT), so the
# read-only source volume is copied to a private working directory per instance.
# Runs as root to be able to read the source volume regardless of the host's file permissions.
# A Windows game's files come in any case in players' copies (civ2.exe, CIV2.EXE, Civ2.exe): looked for so.
found() { [ -d "$1" ] && [ -n "$(find "$1" -maxdepth 1 -iname "$2" -print -quit)" ]; }
if ! found "$CIV2_DIR" "$CIV2_EXE"; then
    if ! found "$CIV2_SRC" "$CIV2_EXE"; then
        log "Cannot find $CIV2_SRC/$CIV2_EXE – mount the game directory at $CIV2_SRC"
        exit 1
    fi
    mkdir -p "$CIV2_DIR"
    # The movies (VIDEO/, *.AVI, ~270 MB) must stay out: the container cannot play them, and the game then waits
    # forever in front of a black video window (the intro at start, wonders and the council during play).
    # Case-insensitive, since installations differ (VIDEO, Video). CIV2_COPY_EXCLUDE="" copies everything.
    read -ra pats <<< "$CIV2_COPY_EXCLUDE"          # read, not word splitting: *.AVI must not be globbed here
    excl=(--ignore-case); for d in "${pats[@]}"; do excl+=(--exclude="./$d"); done
    tar -C "$CIV2_SRC" "${excl[@]}" -cf - . | tar -C "$CIV2_DIR" -xf -
    chmod -R u+rwX "$CIV2_DIR"
    chown -R civ:civ "$CIV2_DIR"
fi

# The Wine virtual desktop is the screen's size (the Dockerfile). The image is built with SCREEN_GEOMETRY's default; a
# container started with another size gets the desktop's registry value set to it here, before Wine reads it.
size="${SCREEN_GEOMETRY%x*}"
desktops='/^\[Software\\\\Wine\\\\Explorer\\\\Desktops\]/,/^$/'
if [[ ! "$size" =~ ^[0-9]+x[0-9]+$ ]]; then
    log "SCREEN_GEOMETRY=$SCREEN_GEOMETRY is not WIDTHxHEIGHTxDEPTH"
    exit 1
fi
if [ "$(sed -n "${desktops}s/^\"Default\"=\"\\(.*\\)\"\$/\\1/p" "$WINEPREFIX/user.reg")" != "$size" ]; then
    as_civ sed -i "${desktops}s/^\"Default\"=\".*\"\$/\"Default\"=\"$size\"/" "$WINEPREFIX/user.reg"
    log "Wine desktop: $size"
fi

rm -f /tmp/.X0-lock
install -d -m 1777 /tmp/.X11-unix   # the X server's socket directory: only root may make it, and Xvfb runs as civ
as_civ Xvfb "$DISPLAY" -screen 0 "$SCREEN_GEOMETRY" -nolisten tcp &
for _ in $(seq 50); do as_civ xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
as_civ openbox &
# The viewer stack (VNC + noVNC) costs ~33 MB per instance and is only needed when someone is watching:
# CIV2_VIEW=0 skips it; `civ2ctl view on` starts it afterwards in a running container.
[ "${CIV2_VIEW:-1}" = "0" ] || civ2ctl view on
as_civ wineserver -p          # keep wineserver alive between restarts of the game

case "${1:-civ2}" in
    civ2)
        shift || true
        log "Starting $CIV2_EXE ($(wine --version)${HODLL:+, emulator: $HODLL})"
        civ2ctl start "$@"
        exec sleep infinity
        ;;
    shell)
        exec sleep infinity
        ;;
    *)
        cd "$CIV2_DIR"
        exec setpriv --reuid=civ --regid=civ --init-groups env HOME=/home/civ "$@"
        ;;
esac
