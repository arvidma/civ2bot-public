"""Unit tests for civ2bot.dev.host: bind mounts under SELinux and the recognition of civ2.exe variants.

    python3 -m unittest discover -s python -t python
"""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from civ2bot.dev.host import (ATTITUDE_ADDR, CITY0_ADDRS, EDITBOX_ADDR, ROOT, VERSION, VERSION_ADDR, check_game_dir, compose_env,
                              inspect_game_exe, selinux_enforcing, volume)

BASE = 0x400000


def fake_exe(patches: dict[int, bytes]) -> bytes:
    """A minimal PE file with the same layout as civ2.exe's .text and .data where it matters: one section that
    covers both addresses, placed at a file offset different from its RVA (as in the real file)."""
    va, raw, size = 0x1000, 0x400, 0x240000
    pe = 0x80
    head = bytearray(raw)
    struct.pack_into("<I", head, 0x3C, pe)
    head[pe:pe + 4] = b"PE\0\0"
    struct.pack_into("<HH", head, pe + 4, 0x14C, 1)              # machine, number of sections
    struct.pack_into("<H", head, pe + 20, 0xE0)                  # size of the optional header
    struct.pack_into("<I", head, pe + 24 + 28, BASE)             # image base
    sec = pe + 24 + 0xE0
    head[sec:sec + 8] = b".text\0\0\0"
    struct.pack_into("<IIII", head, sec + 8, size, va, size, raw)
    body = bytearray(size)
    for addr, data in patches.items():
        off = addr - BASE - va
        body[off:off + len(data)] = data
    return bytes(head + body)


class ExeTest(unittest.TestCase):
    def inspect(self, patches: dict[int, bytes]):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "civ2.exe"
            path.write_bytes(fake_exe(patches))
            return inspect_game_exe(path)

    def test_original(self) -> None:
        exe = self.inspect({VERSION_ADDR: VERSION, EDITBOX_ADDR: bytes.fromhex("6a0a8b4508")})
        self.assertTrue(exe.supported)
        self.assertEqual(exe.editbox, "original")
        self.assertIsNone(exe.problem())

    def test_attitude_site(self) -> None:
        exe = self.inspect({VERSION_ADDR: VERSION, EDITBOX_ADDR: bytes.fromhex("6a0a8b4508"),
                            ATTITUDE_ADDR: bytes.fromhex("e82424eaff83c408")})
        self.assertEqual(exe.attitude, "original")
        exe = self.inspect({VERSION_ADDR: VERSION, EDITBOX_ADDR: bytes.fromhex("6a0a8b4508"), ATTITUDE_ADDR: b"\xe9" * 5})
        self.assertEqual(exe.attitude, "unknown")
        self.assertTrue(exe.supported)                       # left alone, the rest of the DLL works

    def test_city0_sites(self) -> None:
        base = {VERSION_ADDR: VERSION, EDITBOX_ADDR: bytes.fromhex("6a0a8b4508")}
        jle, jl = bytes.fromhex("833d08cb6a00000f8e94000000"), bytes.fromhex("833d08cb6a00000f8c94000000")
        self.assertEqual(self.inspect({**base, **{a: jle for a in CITY0_ADDRS}}).city0, "original")
        self.assertEqual(self.inspect({**base, **{a: jl for a in CITY0_ADDRS}}).city0, "fixed")
        mixed = self.inspect({**base, CITY0_ADDRS[0]: jl, CITY0_ADDRS[1]: jle})
        self.assertEqual((mixed.city0, mixed.supported), ("unknown", True))   # left alone, the rest of the DLL works

    def test_x64_editbox_patcher(self) -> None:
        exe = self.inspect({VERSION_ADDR: VERSION, EDITBOX_ADDR: bytes.fromhex("6aee8b450850ff159c7e6e00")})
        self.assertEqual((exe.supported, exe.editbox), (True, "x64-editbox-patcher"))

    def test_unknown_editbox_is_still_supported(self) -> None:
        exe = self.inspect({VERSION_ADDR: VERSION, EDITBOX_ADDR: b"\x90" * 5})
        self.assertEqual((exe.supported, exe.editbox), (True, "unknown"))

    def test_other_version(self) -> None:
        exe = self.inspect({VERSION_ADDR: VERSION.replace(b"Patch 3", b"Patch 2"), EDITBOX_ADDR: bytes.fromhex("6a0a8b4508")})
        self.assertFalse(exe.supported)
        self.assertIn("5.4.0f", exe.problem() or "")

    def test_not_a_pe_file(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "civ2.exe").write_bytes(b"MZ" + bytes(100))
            self.assertFalse(inspect_game_exe(Path(d) / "civ2.exe").supported)
            with self.assertRaises(SystemExit):
                check_game_dir(d)

    def test_missing_exe(self) -> None:
        with tempfile.TemporaryDirectory() as d, self.assertRaises(SystemExit):
            check_game_dir(d)

    @unittest.skipUnless((ROOT / "resources/civ2mpg/civ2.exe").exists(), "no civ2.exe in resources/civ2mpg")
    def test_own_copy(self) -> None:
        self.assertTrue(inspect_game_exe(ROOT / "resources/civ2mpg/civ2.exe").supported)


class MountTest(unittest.TestCase):
    def test_volume(self) -> None:
        self.assertEqual(volume("/a", "/b", read_only=True, relabel=False), ["-v", "/a:/b:ro"])
        self.assertEqual(volume("/a", "/b", read_only=True, relabel=True), ["-v", "/a:/b:ro,z"])
        self.assertEqual(volume("/a", "/b", relabel=False), ["-v", "/a:/b"])
        self.assertEqual(volume("/a", "/b", relabel=True), ["-v", "/a:/b:z"])

    def test_compose_env(self) -> None:
        self.assertEqual(compose_env(relabel=True)["CIV2_MOUNT_OPTS"], ",z")
        self.assertEqual(compose_env(relabel=False)["CIV2_MOUNT_OPTS"], "")
        self.assertEqual(compose_env(relabel=False)["PODMAN_COMPOSE_WARNING_LOGS"], "false")   # podman's notice, off

    def test_selinux_flag(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            flag = Path(d) / "enforce"
            self.assertFalse(selinux_enforcing(flag))            # no SELinux
            flag.write_text("0")
            self.assertFalse(selinux_enforcing(flag))            # permissive: nothing is blocked
            flag.write_text("1")
            self.assertTrue(selinux_enforcing(flag))


if __name__ == "__main__":
    unittest.main()


class GameFileTest(unittest.TestCase):
    def test_a_game_file_is_found_in_any_case(self):
        """Installations differ in case (GAME.TXT, Game.txt) and a Linux host tells them apart."""
        import tempfile
        from civ2bot.dev.host import game_file
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Game.txt").write_text("x")
            self.assertEqual(game_file(d, "GAME.TXT").name, "Game.txt")
            self.assertEqual(game_file(d, "RULES.TXT").name, "RULES.TXT")     # none there: the name as given


class SlotPortsTest(unittest.TestCase):
    """A slot's ports (`Match(slot=K)`, the test suites): a series of their own, clear of a match in progress."""

    def test_slot_0_is_the_match_itself(self) -> None:
        from civ2bot.match import BOT_PORT, Instance
        self.assertEqual((Instance(0).name, Instance(0).port, Instance(1).port), ("civ2-m0", BOT_PORT, BOT_PORT + 1))

    def test_a_slot_has_a_series_of_its_own(self) -> None:
        from civ2bot.match import BOT_PORT, NOVNC_PORT, VNC_PORT, Instance, slot_shift
        self.assertEqual((Instance(0, 1).name, Instance(0, 1).port), ("civ2-t1-0", 14980))
        self.assertEqual([base + slot_shift(3) for base in (BOT_PORT, NOVNC_PORT, VNC_PORT)], [15020, 16150, 15970])
        with self.assertRaises(ValueError):
            slot_shift(-1)

    def test_no_slot_takes_a_port_of_an_arena_match(self) -> None:
        from civ2bot.dev.arena import DEFAULT_PORT_BASE, GAME_PORT, MAX_SEATS, Arena
        from civ2bot.match import BOT_PORT, NOVNC_PORT, VNC_PORT, slot_shift
        taken = {GAME_PORT}
        for base in range(DEFAULT_PORT_BASE, 10000, 100):            # the arena's matches, bulk's and bench's
            taken |= set(Arena(None, base).ports(MAX_SEATS))
        for slot in range(1, 33):
            ours = {base + slot_shift(slot) + n for base in (BOT_PORT, NOVNC_PORT, VNC_PORT) for n in range(MAX_SEATS)}
            self.assertFalse(ours & taken, (slot, sorted(ours & taken)))
