# civ2-base: Civ2 MGE under Wine. The container is always Linux – on macOS and Windows it runs in the engine's VM – so
# the variants follow the CPU architecture, not the host's operating system. The build picks the stage for the target
# architecture (TARGETARCH, set by podman/docker build); the rest of the image is shared.
#
#   wine-amd64  Intel/AMD: Linux, Windows (WSL2/Docker Desktop, Podman machine), Intel Macs. WineHQ's packages, pinned to
#               the same Wine generation as Hangover below.
#   wine-arm64  Apple Silicon (and Linux on arm64): Hangover = Wine built for arm64 where only the Windows program's x86
#               code is emulated (FEX or Box64), so no QEMU/Rosetta emulation of the whole userland is needed.
#               Requires 4K pages in the VM kernel (true for podman machine / Docker Desktop).
ARG HANGOVER_VERSION=11.16
ARG HANGOVER_SHA256=b5493f5903ab3c05f78bf4c03b06ac0005eb26f732437748c1592fefa45e861a
ARG WINEHQ_VERSION=11.0.0.0~trixie-1

FROM debian:trixie-slim AS debian
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

FROM debian AS wine-amd64
ARG WINEHQ_VERSION
# Civ2 is 32-bit x86: Wine needs the i386 architecture next to amd64.
# Wine's hard dependencies come along; of its recommended libraries only those the game uses are installed, for both
# architectures (the game is i386, explorer.exe and the services amd64):
#   libfreetype6, libfontconfig1  the TrueType fonts (Wine draws all text with FreeType; the Liberation replacements
#                                 below are found through fontconfig)
#   libxrender1 ... libxxf86vm1   the X11 extensions winex11 loads (XRender text and blits, XRandR/Xinerama for the
#                                 virtual desktop's display, XInput/XFixes/Xcursor for the mouse)
# Left out (~0.5 GB): OpenGL and Vulkan (libglu1-mesa pulls the i386 Mesa with LLVM and both architectures' Vulkan
# and VA-API drivers) - the game draws with GDI and DirectDraw, which Wine's wined3d then runs on its no3d renderer;
# printing (libcups2), Kerberos, TLS (libgnutls30), ODBC, SDL2 joysticks, cameras (libv4l-0), image codecs
# (jpeg/tiff), libgsm1, ISDN and XSLT. The game's sounds go nowhere in any case: the container has no sound device.
RUN set -eux; \
    dpkg --add-architecture i386; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    curl -fsSL -o /etc/apt/keyrings/winehq.asc https://dl.winehq.org/wine-builds/winehq.key; \
    printf 'Types: deb\nURIs: https://dl.winehq.org/wine-builds/debian\nSuites: trixie\nComponents: main\nArchitectures: amd64 i386\nSigned-By: /etc/apt/keyrings/winehq.asc\n' \
        > /etc/apt/sources.list.d/winehq.sources; \
    apt-get update; \
    apt-get install -y --no-install-recommends winehq-stable=${WINEHQ_VERSION} $(for arch in amd64 i386; do \
        printf '%s ' libfreetype6:$arch libfontconfig1:$arch \
            libxrender1:$arch libxrandr2:$arch libxinerama1:$arch libxi6:$arch libxfixes3:$arch libxcursor1:$arch \
            libxcomposite1:$arch libxxf86vm1:$arch; \
    done); \
    rm -rf /tmp/* /var/lib/apt/lists/*

FROM debian AS wine-arm64
ARG HANGOVER_VERSION
ARG HANGOVER_SHA256
# Civ2 uses the wow64 emulators (FEX/Box64); libarm64ecfex (x86_64) is a hard dependency of hangover-wine and comes along.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    cd /tmp; \
    curl -fsSL -o hangover.tar \
        "https://github.com/AndreRH/hangover/releases/download/hangover-${HANGOVER_VERSION}/hangover_${HANGOVER_VERSION}_debian13_trixie_arm64.tar"; \
    echo "${HANGOVER_SHA256}  hangover.tar" | sha256sum -c -; \
    tar xf hangover.tar; \
    apt-get install -y --no-install-recommends ./hangover-*.deb; \
    rm -rf /tmp/* /var/lib/apt/lists/*
# HODLL selects the x86 emulator: libwow64fex.dll (FEX) or wowbox64.dll (Box64).
ENV HODLL=libwow64fex.dll

# --- shared from here on -------------------------------------------------------------------------------------------
FROM wine-${TARGETARCH}

RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc novnc websockify openbox \
        fonts-liberation \
        xdotool x11-utils x11-xserver-utils imagemagick \
        procps iproute2 tini \
    && rm -rf /var/lib/apt/lists/*

ENV WINEPREFIX=/home/civ/.wine \
    WINEDEBUG=-all \
    WINEDLLOVERRIDES="mscoree,mshtml=;wsock32=n,b" \
    DISPLAY=:0 \
    SCREEN_GEOMETRY=1280x960x24 \
    CIV2_SRC=/opt/civ2-src \
    CIV2_OVERLAY=/opt/civ2-overlay \
    CIV2_CONFIG=/opt/civ2-config \
    CIV2_DIR=/home/civ/civ2 \
    CIV2_EXE=civ2.exe \
    CIV2_COPY_EXCLUDE="VIDEO *.AVI"

# The Wine prefix is baked into the image (saves ~18 s per container start):
#  - The Liberation fonts replace Times New Roman/Arial/Courier New (same metrics),
#    otherwise the dialog texts get clipped.
#  - CIV.INI: the herald warning already shown, so the game goes straight to the main menu.
#  - A virtual desktop (see below).
RUN useradd -m -u 1000 civ
USER civ
RUN set -eux; \
    DISPLAY= wineboot --init; \
    for pair in "Times New Roman=Liberation Serif" "Arial=Liberation Sans" "Courier New=Liberation Mono"; do \
        DISPLAY= wine reg add 'HKCU\Software\Wine\Fonts\Replacements' /v "${pair%%=*}" /d "${pair#*=}" /f; \
    done; \
    # Wine services the game does not need (USB/HID/Bluetooth buses, PlugPlay, event log, smart cards): ~15 MB per instance.
    # The network (nsiproxy, Tcpip, Winsock) and MountMgr are left untouched.
    for svc in PlugPlay winebus winehid wineusb winebth Eventlog scardsvr; do \
        DISPLAY= wine reg add "HKLM\\System\\CurrentControlSet\\Services\\$svc" /v Start /t REG_DWORD /d 4 /f; \
    done; \
    # A Wine virtual desktop the size of the screen: Wine places and maximises the game's windows itself instead of
    # asking the window manager, which does not always comply in time (the main window then stays small, and the
    # window layout the bot API recognises the map and status windows by does not arise). The entrypoint sets it anew
    # for a container started with another SCREEN_GEOMETRY.
    DISPLAY= wine reg add 'HKCU\Software\Wine\Explorer' /v Desktop /d Default /f; \
    DISPLAY= wine reg add 'HKCU\Software\Wine\Explorer\Desktops' /v Default /d "${SCREEN_GEOMETRY%x*}" /f; \
    wineserver -w; \
    printf '[Civilization Gold]\r\nHerald Warning Shown=1\r\nWindow Name=Civilization II Multiplayer Gold\r\n' \
        > "$WINEPREFIX/drive_c/windows/CIV.INI"
USER root

COPY --chmod=755 entrypoint.sh civ2ctl civ2dat /usr/local/bin/
# A container is starting its game from the first moment, before the entrypoint has run (civ2ctl status)
RUN echo starting > /tmp/civ2.state
# Xlib keeps its resource database only when there is something in it: with none, every XGetDefault (Wine asks some
# 2,000 times a second while the game moves pieces) reads ~/.Xdefaults and ~/.Xdefaults-<host> anew. One resource.
RUN printf '! a resource, so that Xlib keeps its database\nciv2bot.cached: 1\n' > /home/civ/.Xdefaults \
    && chown civ:civ /home/civ/.Xdefaults
# openbox's rc.xml on Debian names a menu file that only the package `menu` writes: an empty one, so that openbox
# starts without a message about it.
RUN printf '<?xml version="1.0" encoding="UTF-8"?>\n<openbox_menu xmlns="http://openbox.org/3.4/menu"/>\n' \
        > /var/lib/openbox/debian-menu.xml

# No USER line: the entrypoint copies the game files as root and runs everything else as civ.
WORKDIR /home/civ

# 5900 = VNC, 6080 = noVNC (browser), 4950 = bot server (the wsock32.dll overlay)
EXPOSE 5900 6080 4950

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["civ2"]
