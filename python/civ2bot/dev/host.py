"""The host side of the game containers: the container engine, bind mounts and a check of the game directory.

SELinux (Fedora, RHEL ...): a container may only read host files labelled `container_file_t`. When the host enforces
SELinux the bind mounts therefore get the option `z`, and the engine relabels the directory (shared between
containers). Elsewhere the option is left out: it is not needed there, and a Podman machine's shared directories
(macOS) cannot be relabelled.
"""
from __future__ import annotations

import os
import re
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ENGINE = os.environ.get("ENGINE", "podman")
ROOT = Path(__file__).resolve().parents[3]
SELINUX_ENFORCE = Path("/sys/fs/selinux/enforce")


def selinux_enforcing(flag: Path = SELINUX_ENFORCE) -> bool:
    try:
        return flag.read_text().strip() == "1"
    except OSError:                                  # no SELinux (macOS, Debian/Ubuntu ...)
        return False


def volume(src: str | os.PathLike[str], dst: str, read_only: bool = False, relabel: bool | None = None) -> list[str]:
    """`-v` arguments for a bind mount; relabels for SELinux when the host enforces it (relabel=None)."""
    opts = (["ro"] if read_only else []) + (["z"] if (selinux_enforcing() if relabel is None else relabel) else [])
    return ["-v", f"{src}:{dst}" + (":" + ",".join(opts) if opts else "")]


def compose_env(relabel: bool | None = None) -> dict[str, str]:
    """Environment for docker/compose.yaml: CIV2_MOUNT_OPTS is appended to every bind mount's options.
    PODMAN_COMPOSE_WARNING_LOGS: `podman compose` without its notice, on every call, that it hands over to a provider."""
    return {"CIV2_MOUNT_OPTS": ",z" if (selinux_enforcing() if relabel is None else relabel) else "",
            "PODMAN_COMPOSE_WARNING_LOGS": "false"}


#: the game's screen in the image (SCREEN_GEOMETRY in docker/civ2-base/Dockerfile): what a container gets unless asked
SCREEN = "1280x960"
_SCREEN_SHAPE = re.compile(r"^([1-9]\d{2,3})x([1-9]\d{2,3})$")


def screen_size(text: str) -> str:
    """A screen size given as WIDTHxHEIGHT ("1024x768"), checked; for argparse's `type`."""
    if not _SCREEN_SHAPE.match(text):
        raise ValueError(f"not a screen size WIDTHxHEIGHT: {text!r}")
    return text


def screen_env(screen: str | None) -> list[str]:
    """`-e` arguments that give a game container its screen: the Xvfb screen and the Wine desktop (the entrypoint
    sets both from SCREEN_GEOMETRY). None: the image's own, no argument."""
    return [] if screen is None else ["-e", f"SCREEN_GEOMETRY={screen_size(screen)}x24"]


def container_screen(name: str) -> str | None:
    """The screen a game container was started with (WIDTHxHEIGHT), None when it is not there."""
    r = subprocess.run([ENGINE, "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", name],
                       capture_output=True, text=True)
    if r.returncode:
        return None
    found = [line.split("=", 1)[1] for line in r.stdout.splitlines() if line.startswith("SCREEN_GEOMETRY=")]
    return found[-1].rsplit("x", 1)[0] if found else SCREEN


def build_dll_command() -> list[str]:
    """Builds native/out/wsock32.dll in the civ2-build container."""
    return [ENGINE, "run", "--rm", *volume(ROOT, "/src"), "civ2-build", "make", "-C", "native"]


# --- civ2.exe ------------------------------------------------------------------------------------------------------
# Every address in the project applies to MGE 5.4.0f Patch 3. Players' copies are often modified by static patchers;
# the DLL (civ2patch.c) handles the known variants per patch site. This is the same check, made before a container is
# started so that an unusable file gives an error message instead of a bot server that never answers.

VERSION_ADDR, VERSION = 0x0062806C, b"5.4.0f Multiplayer 26-March-99\0\0Patch 3\0"
EDITBOX_ADDR = 0x005D2A0A
EDITBOX_VARIANTS = {                                 # the bytes at the site → the variant (see civ2patch.c)
    bytes.fromhex("6a0a8b4508"): "original",
    bytes.fromhex("6aee8b450850ff159c7e6e00"): "x64-editbox-patcher",
}
ATTITUDE_ADDR = 0x00560DA6                           # the AI's change of attitude: MGE's attitude bug (civ2bot.cfg attitudefix)
ATTITUDE_VARIANTS = {
    bytes.fromhex("e82424eaff"): "original",         # call CalcViolation: the DLL zeroes the uninitialised change first
}
CITY0_ADDRS = (0x0058074F, 0x005807F0)               # the defence's Coastal Fortress and SAM/SDI tests of the city index
CITY0_VARIANTS = {                                   # (civ2bot.cfg city0fix: record 0's missing defences)
    bytes.fromhex("833d08cb6a00000f8e"): "original",  # cmp [0x6ACB08],0 / jle: the DLL makes it jl
    bytes.fromhex("833d08cb6a00000f8c"): "fixed",     # already jl
}


@dataclass(frozen=True)
class GameExe:
    """What is known about a civ2.exe."""
    path: Path
    supported: bool           # 5.4.0f Patch 3: the DLL and all addresses apply
    editbox: str              # "original" (the DLL installs its fix), "x64-editbox-patcher" (already fixed), "unknown"
    attitude: str             # "original" (the DLL can fix MGE's attitude bug), "unknown" (left alone)
    city0: str = "unknown"    # "original" (the DLL fixes record 0's defences), "fixed" (already), "unknown" (left alone)

    def problem(self) -> str | None:
        """Why the file cannot be used, or None."""
        if self.supported:
            return None
        return (f"{self.path} is not Civilization II Multiplayer Gold 5.4.0f (Patch 3); "
                "the bot server only works with that version")


def _file_offset(exe: bytes, addr: int) -> int | None:
    """The file offset of a virtual address in a PE file."""
    try:
        pe = struct.unpack_from("<I", exe, 0x3C)[0]
        if exe[pe:pe + 4] != b"PE\0\0":
            return None
        count, opt_size = struct.unpack_from("<H", exe, pe + 6)[0], struct.unpack_from("<H", exe, pe + 20)[0]
        base = struct.unpack_from("<I", exe, pe + 24 + 28)[0]
        for i in range(count):
            vsize, va, rsize, raw = struct.unpack_from("<IIII", exe, pe + 24 + opt_size + 40 * i + 8)
            if va <= addr - base < va + min(vsize or rsize, rsize):
                return int(raw + addr - base - va)
    except struct.error:
        pass
    return None


def inspect_game_exe(path: str | os.PathLike[str]) -> GameExe:
    path = Path(path)
    exe = path.read_bytes()

    def at(addr: int, length: int) -> bytes:
        off = _file_offset(exe, addr)
        return exe[off:off + length] if off is not None else b""

    editbox = next((name for sig, name in EDITBOX_VARIANTS.items() if at(EDITBOX_ADDR, len(sig)) == sig), "unknown")
    attitude = next((name for sig, name in ATTITUDE_VARIANTS.items() if at(ATTITUDE_ADDR, len(sig)) == sig), "unknown")
    found = {next((name for sig, name in CITY0_VARIANTS.items() if at(addr, len(sig)) == sig), "unknown")
             for addr in CITY0_ADDRS}
    city0 = found.pop() if len(found) == 1 else "unknown"
    return GameExe(path, at(VERSION_ADDR, len(VERSION)) == VERSION, editbox, attitude, city0)


def game_file(game_dir: str | os.PathLike[str], name: str) -> Path:
    """A file of the game's directory by its name in any case: installations differ (GAME.TXT here, Game.txt there),
    and the host's file system may tell them apart where Windows and Wine do not. The name as given when none is
    there."""
    path = Path(game_dir) / name
    if path.exists() or not path.parent.is_dir():
        return path
    return next((f for f in path.parent.iterdir() if f.name.lower() == name.lower()), path)


def check_game_dir(game_dir: str | os.PathLike[str]) -> GameExe:
    """Raises SystemExit with an explanation when the game directory cannot be used."""
    exe = game_file(game_dir, "civ2.exe")
    if not exe.exists():
        raise SystemExit(f"{exe} is missing – put your copy of Civ2 MGE in {Path(game_dir)} (see README.md)")
    found = inspect_game_exe(exe)
    if (problem := found.problem()):
        raise SystemExit(problem)
    if found.editbox == "unknown":
        print(f"warning: {exe} has an unknown modification at the text fields' window procedure; "
              "Enter may not work as OK in text input", file=sys.stderr)
    if found.attitude == "unknown":
        print(f"warning: {exe} has an unknown modification at the AI's change of attitude; "
              "the attitude fix (config/civ2bot.cfg) cannot be installed", file=sys.stderr)
    if found.city0 == "unknown":
        print(f"warning: {exe} has an unknown modification at the defence's city tests; "
              "the fix for the first city's Coastal Fortress, SAM and SDI (config/civ2bot.cfg city0fix) cannot be "
              "installed", file=sys.stderr)
    return found
