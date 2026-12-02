"""The spectators' scoreboard: a seat's records folded into its card, the log followed as it grows, and the RFB
server that serves the picture and acts on nothing a viewer sends."""
from __future__ import annotations

import ast
import os
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from civ2bot.dev.scoreboard import cards, rfb
from civ2bot.dev.scoreboard.cards import Figures, MatchLog, SeatCard, SeatLog, Statement, fold
from civ2bot.logs import Level, Record, Stream


def rec(topic: str, text: str = "", level: Level = Level.INFO, turn: int | None = 10, stream: Stream = Stream.BOT,
        **data: object) -> Record:
    return Record(1.0, level, stream, topic, text, turn, "strategist", data)


METRICS = rec("METRICS", "metrics: ...", people="Romans", government="monarchy", cities=12, citizens=40, units=30,
              gold=55, threat=1.2)


class CardTest(unittest.TestCase):
    def test_figures_plan_research_and_posture_are_the_latest(self) -> None:
        card = fold(SeatCard(2), [
            METRICS,
            rec("PLAN", "plan: build up; 4 builds", posture="build up"),
            rec("RESEARCH", "research goal: Monarchy"),
            rec("PLAN", "plan: conquer; campaign Ur (gather)", turn=11, posture="conquer"),
            rec("RESEARCH", "research goal: Feudalism", turn=11),
            rec("METRICS", gold=70, cities=13, turn=11),
        ])
        self.assertEqual(card.figures, Figures("Romans", "monarchy", 13, 40, 30, 70))   # a field missing keeps its value
        self.assertEqual((card.plan, card.posture, card.research),
                         ("plan: conquer; campaign Ur (gather)", "conquer", "research goal: Feudalism"))
        self.assertEqual((card.seat, card.bot, card.turn), (2, "strategist", 11))
        self.assertEqual(card.statements, ())                   # INFO is not a statement

    def test_statements_are_the_latest_important_records_of_the_bot(self) -> None:
        said = [rec("OPERATION", f"campaign {i} begun", Level.IMPORTANT, turn=i) for i in range(cards.STATEMENTS + 2)]
        card = fold(SeatCard(1), [
            *said,
            rec("SUMMARY", "the library's own", Level.IMPORTANT, stream=Stream.API),   # not the bot's
            rec("LOOP", "a turn failed", Level.ERROR, turn=1),                         # a failure is no statement
            rec("STRIKE", "a strike planned", Level.INFO, turn=1),
            rec("STRIKE", "marked, but not true", Level.INFO, turn=1, spectators="yes"),
        ])
        self.assertEqual(card.statements, tuple(Statement(i, "OPERATION", f"campaign {i} begun")
                                                for i in range(2, cards.STATEMENTS + 2)))
        self.assertEqual(card.turn, cards.STATEMENTS + 1)
        marked = card.heard(rec("BUILD", "Ur: bought Temple for 40 gold", turn=20, spectators=True))
        self.assertEqual(marked.statements[-1], Statement(20, "BUILD", "Ur: bought Temple for 40 gold"))

    def test_records_of_other_streams_change_nothing(self) -> None:
        for stream in (Stream.API, Stream.REFEREE, Stream.WIRE):
            self.assertEqual(SeatCard(1).heard(rec("METRICS", stream=stream, cities=5)), SeatCard(1))

    def test_an_untrusted_record_is_shown_only_as_text_of_its_kind(self) -> None:
        card = fold(SeatCard(1), [METRICS, rec("METRICS", cities="many", citizens=True, units=-3, gold=10 ** 12,
                                               people=["x"], government="\x1b]0;owned\x07 despot\nism")])
        self.assertEqual(card.figures, Figures("Romans", "]0;owned despot ism", 12, 40, 30, 55))
        long = fold(SeatCard(1), [rec("WONDERS", "w" * 1000, Level.IMPORTANT), rec("PLAN", "\t\r\n ")])
        self.assertEqual(len(long.statements[0].text), cards.TEXT_LIMIT)
        self.assertTrue(long.statements[0].text.endswith("…"))
        self.assertIsNone(long.plan)

    def test_the_board_knows_its_latest_turn_and_bots(self) -> None:
        board = cards.Scoreboard("m", (fold(SeatCard(1), [METRICS]), SeatCard(2),
                                       SeatCard(3, bot="simple", turn=14)))
        self.assertEqual((board.turn, board.bots), (14, ("strategist", "simple")))
        self.assertIsNone(cards.Scoreboard("m", (SeatCard(1),)).turn)


class LogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "seat1.jsonl"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, *lines: str, mode: str = "a") -> None:
        with self.path.open(mode, encoding="utf-8") as f:
            f.write("".join(lines))

    def test_the_log_is_followed_as_it_grows(self) -> None:
        log = SeatLog(self.dir, 1)
        self.assertEqual(log.read(), SeatCard(1))               # no file yet
        self.write(METRICS.to_json() + "\n", "not a record\n", '{"level":"IMPORTANT","stream":"BOT"}\n',
                   rec("UNITS", "a unit moved").to_json() + "\n")
        self.assertEqual(log.read().figures.cities, 12)
        self.write(rec("FERRY", "FERRY planned", turn=11, spectators=True).to_json() + "\n")
        self.assertEqual(log.read().statements, (Statement(11, "FERRY", "FERRY planned"),))
        line = rec("OPERATION", "campaign begun", Level.IMPORTANT, turn=12).to_json() + "\n"
        self.write(line[:20])                                    # a line half written is left for the next read
        self.assertEqual(len(log.read().statements), 1)
        self.write(line[20:])
        card = log.read()
        self.assertEqual((card.statements[-1], card.turn), (Statement(12, "OPERATION", "campaign begun"), 12))
        self.assertEqual(card.figures.cities, 12)

    def test_a_log_begun_again_is_read_from_its_start(self) -> None:
        log = SeatLog(self.dir, 1)
        self.write(METRICS.to_json() + "\n", rec("PLAN", "plan: defend").to_json() + "\n")
        self.assertEqual(log.read().plan, "plan: defend")
        self.path.unlink()
        self.write(rec("PLAN", "plan: expand").to_json() + "\n")
        card = log.read()
        self.assertEqual((card.plan, card.figures), ("plan: expand", Figures()))

    def test_the_match_has_a_card_for_every_seat(self) -> None:
        self.write(METRICS.to_json() + "\n")
        board = MatchLog(self.dir, "sbtest", 3).read()
        self.assertEqual([c.seat for c in board.cards], [1, 2, 3])
        self.assertEqual(board.cards[0].figures.people, "Romans")
        self.assertEqual(board.cards[2], SeatCard(3))
        self.assertEqual(MatchLog(self.dir / "missing", "x", 1).read().cards, (SeatCard(1),))


# --- the RFB server -------------------------------------------------------------------------------------------------

RGBX = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)   # what vncgrid asks every source for


def recv(s: socket.socket, n: int) -> bytes:
    b = bytearray()
    while len(b) < n:
        chunk = s.recv(n - len(b))
        if not chunk:
            raise EOFError
        b += chunk
    return bytes(b)


class Viewer:
    """A viewer at the far end of a socket pair, the session in a thread; every message the server sends after the
    handshake is read through `message`."""

    def __init__(self, box: rfb.FrameBox, version: bytes = b"RFB 003.008\n") -> None:
        self.sock, server = socket.socketpair()
        self.sock.settimeout(5)
        self.ended: list[BaseException | None] = []
        self.thread = threading.Thread(target=self._run, args=(server, box), daemon=True)
        self.thread.start()
        assert recv(self.sock, 12) == rfb.PROTOCOL
        self.sock.sendall(version)
        if version == b"RFB 003.003\n":
            assert struct.unpack(">I", recv(self.sock, 4))[0] == rfb.SECURITY_NONE
        else:
            assert recv(self.sock, 2) == bytes([1, rfb.SECURITY_NONE])
            self.sock.sendall(bytes([rfb.SECURITY_NONE]))
            assert struct.unpack(">I", recv(self.sock, 4))[0] == 0
        self.sock.sendall(b"\x01")
        self.width, self.height = struct.unpack(">HH", recv(self.sock, 4))
        recv(self.sock, 16)
        recv(self.sock, struct.unpack(">I", recv(self.sock, 4))[0])

    def _run(self, conn: socket.socket, box: rfb.FrameBox) -> None:
        try:
            rfb.session(conn, box, "test")
            self.ended.append(None)
        except rfb.ViewerGone as e:
            self.ended.append(e)
        finally:
            conn.close()

    def message(self) -> tuple[int, bytes]:
        """The server's next message: its type and, for a FramebufferUpdate, the pixels of its one rectangle."""
        kind = recv(self.sock, 1)[0]
        if kind != rfb.FRAMEBUFFER_UPDATE:
            return kind, b""
        recv(self.sock, 1)
        assert struct.unpack(">H", recv(self.sock, 2))[0] == 1
        x, y, w, h, enc = struct.unpack(">HHHHi", recv(self.sock, 12))
        assert (x, y, w, h, enc) == (0, 0, self.width, self.height, rfb.ENCODING_RAW)
        return kind, recv(self.sock, w * h * 4)

    def rects(self) -> list[tuple[int, int, int, int, int, bytes]]:
        """The server's next FramebufferUpdate, every rectangle: x, y, width, height, encoding and what follows it
        (the pixels; an ExtendedDesktopSize's screens)."""
        assert recv(self.sock, 1)[0] == rfb.FRAMEBUFFER_UPDATE
        recv(self.sock, 1)
        out = []
        for _ in range(struct.unpack(">H", recv(self.sock, 2))[0]):
            x, y, w, h, enc = struct.unpack(">HHHHi", recv(self.sock, 12))
            if enc == rfb.ENCODING_RAW:
                body = recv(self.sock, w * h * 4)
                self.width, self.height = w, h
            elif enc == rfb.ENCODING_EXTENDED_DESKTOP_SIZE:
                body = self._screens()
            else:
                body = b""
            out.append((x, y, w, h, enc, body))
        return out

    def _screens(self) -> bytes:
        count = recv(self.sock, 4)[0]
        return recv(self.sock, 16 * count)

    def encodings(self, *encodings: int) -> None:
        self.sock.sendall(struct.pack(f">BxH{len(encodings)}i", 2, len(encodings), *encodings))

    def size(self, width: int, height: int) -> None:
        """SetDesktopSize: one screen of that size."""
        self.sock.sendall(struct.pack(">BxHHBx", 251, width, height, 1) + struct.pack(">IHHHHI", 0, 0, 0, width, height, 0))

    def ask(self, incremental: bool) -> None:
        self.sock.sendall(struct.pack(">BBHHHH", 3, int(incremental), 0, 0, self.width, self.height))

    def silent(self, seconds: float) -> bool:
        """Whether the server sends nothing for this long."""
        self.sock.settimeout(seconds)
        try:
            self.sock.recv(1, socket.MSG_PEEK)
            return False
        except TimeoutError:
            return True
        finally:
            self.sock.settimeout(5)

    def input(self) -> None:
        """A key, a click and a clipboard text: everything a viewer could try to steer with."""
        self.sock.sendall(struct.pack(">BBxxI", 4, 1, 0xff0d))                    # Return pressed
        self.sock.sendall(struct.pack(">BBHH", 5, 1, 10, 10))                     # a click
        text = b"tools/arena.py down"
        self.sock.sendall(struct.pack(">BxxxI", 6, len(text)) + text)


class ServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.box = rfb.FrameBox(4, 2)
        self.box.put(bytes(range(24)))
        self.viewers: list[Viewer] = []

    def tearDown(self) -> None:
        for v in self.viewers:
            v.sock.close()

    def viewer(self, version: bytes = b"RFB 003.008\n") -> Viewer:
        self.viewers.append(Viewer(self.box, version))
        return self.viewers[-1]

    def test_the_picture_is_served_in_the_layout_asked_for(self) -> None:
        v = self.viewer()
        self.assertEqual((v.width, v.height), (4, 2))
        v.sock.sendall(b"\x00\x00\x00\x00" + RGBX)
        v.sock.sendall(struct.pack(">BxHi", 2, 1, rfb.ENCODING_RAW))
        v.ask(False)
        kind, pixels = v.message()
        self.assertEqual(kind, rfb.FRAMEBUFFER_UPDATE)
        self.assertEqual(pixels[:8], bytes([0, 1, 2, 0, 3, 4, 5, 0]))            # R, G, B, unused
        big = rfb.PixelFormat(32, 24, True, True, 255, 255, 255, 16, 8, 0)
        self.assertEqual(big.encode(bytes([1, 2, 3])), bytes([0, 1, 2, 3]))

    def test_a_viewer_input_is_read_and_acted_on_nowhere(self) -> None:
        """Keys, clicks and clipboard text are read so the stream stays in step, and change nothing: the picture is
        the same, and the only messages that come back are the picture asked for."""
        v = self.viewer()
        v.ask(False)
        _, first = v.message()
        before = self.box.latest()
        for _ in range(3):
            v.input()
        v.ask(True)
        self.assertTrue(v.silent(1.5))                           # nothing changed, so nothing is sent
        self.assertEqual(self.box.latest(), before)
        self.box.put(bytes(24))
        kind, pixels = v.message()                               # the change, once asked for
        self.assertEqual((kind, pixels), (rfb.FRAMEBUFFER_UPDATE, bytes(32)))
        v.input()
        v.ask(False)
        self.assertEqual(v.message(), (rfb.FRAMEBUFFER_UPDATE, bytes(32)))
        self.assertNotEqual(first, pixels)
        v.sock.close()
        v.thread.join(5)
        self.assertEqual(len(v.ended), 1)

    def test_an_old_viewer_and_a_wrong_one(self) -> None:
        v = self.viewer(b"RFB 003.003\n")
        v.ask(False)
        self.assertEqual(v.message()[0], rfb.FRAMEBUFFER_UPDATE)
        for bad in (struct.pack(">BxxxBBBBHHHBBB3x", 0, 8, 8, 0, 0, 7, 7, 3, 0, 3, 6),   # a colour map
                    b"\x07", struct.pack(">BxxxI", 6, rfb.CUT_TEXT_LIMIT + 1)):
            v = self.viewer()
            v.sock.sendall(bad)
            v.thread.join(5)
            self.assertIsInstance(v.ended[0], rfb.ViewerGone)

    def test_the_server_has_no_way_to_anything_but_its_viewer(self) -> None:
        """Nothing in the server connects anywhere or draws the picture: it listens, reads its viewers, reads the
        box and notes there the size a viewer asks for. The scoreboard's network holds vncgrid alone (test_arena), so this is the whole of its reach."""
        tree = ast.parse(Path(rfb.__file__).read_text(encoding="utf-8"))
        called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        self.assertFalse(called & {"connect", "connect_ex", "create_connection", "put", "urlopen", "system", "Popen",
                                   "run", "open", "write", "unlink"}, called)
        session = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "session")
        sends = [n for n in ast.walk(session) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr in ("send", "sendall")]
        self.assertEqual(len(sends), 1)                          # the picture and its size, and only that

    def test_too_many_viewers_are_turned_away(self) -> None:
        server = rfb.Server(self.box, "test", 0, "127.0.0.1")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            held = []
            for _ in range(rfb.MAX_VIEWERS):
                s = socket.create_connection(("127.0.0.1", server.port), timeout=5)
                self.assertEqual(recv(s, 12), rfb.PROTOCOL)
                held.append(s)
            extra = socket.create_connection(("127.0.0.1", server.port), timeout=5)
            self.assertEqual(extra.recv(12), b"")
            extra.close()
            self.assertTrue(server.came.is_set())
            for s in held:
                s.close()
        finally:
            server.close()

    def test_a_viewer_gets_the_picture_at_the_size_it_asks_for(self) -> None:
        v = self.viewer()
        v.encodings(rfb.ENCODING_RAW, rfb.ENCODING_EXTENDED_DESKTOP_SIZE)
        v.ask(False)
        said, picture = v.rects()                      # the extension announced, then the picture as it is
        self.assertEqual(said[:5], (rfb.RESIZE_OTHER, rfb.RESIZE_OK, 4, 2, rfb.ENCODING_EXTENDED_DESKTOP_SIZE))
        self.assertEqual(picture[2:5], (4, 2, rfb.ENCODING_RAW))
        v.size(300, 200)
        v.ask(True)
        self.assertTrue(self.box.asked.wait(5))        # the service is woken to draw
        self.assertEqual(self.box.wanted, (300, 200))
        self.assertTrue(v.silent(0.3))                 # nothing until the picture of that size is there
        self.box.put(bytes(300 * 200 * 3), (300, 200))
        said, picture = v.rects()
        self.assertEqual(said[:5], (rfb.RESIZE_ASKED, rfb.RESIZE_OK, 300, 200, rfb.ENCODING_EXTENDED_DESKTOP_SIZE))
        self.assertEqual(struct.unpack(">IHHHHI", said[5]), (0, 0, 0, 300, 200, 0))
        self.assertEqual((picture[2:5], len(picture[5])), ((300, 200, rfb.ENCODING_RAW), 300 * 200 * 4))

    def test_a_size_not_served_is_refused_and_the_picture_stays(self) -> None:
        v = self.viewer()
        v.encodings(rfb.ENCODING_EXTENDED_DESKTOP_SIZE)
        v.size(20, 10)
        (said,) = v.rects()
        self.assertEqual(said[:5], (rfb.RESIZE_ASKED, rfb.RESIZE_INVALID, 4, 2, rfb.ENCODING_EXTENDED_DESKTOP_SIZE))
        self.assertEqual(self.box.wanted, (4, 2))
        v.size(9000, 9000)
        self.assertEqual(v.rects()[0][1], rfb.RESIZE_INVALID)

    def test_another_viewer_is_told_the_new_size_or_let_go(self) -> None:
        knows, plain = self.viewer(), self.viewer()
        knows.encodings(rfb.ENCODING_RAW, rfb.ENCODING_DESKTOP_SIZE)
        for v in (knows, plain):
            v.ask(False)
            v.rects()
            v.ask(True)
        self.box.put(bytes(300 * 200 * 3), (300, 200))
        said, picture = knows.rects()
        self.assertEqual(said[:5], (0, 0, 300, 200, rfb.ENCODING_DESKTOP_SIZE))
        self.assertEqual(picture[2:4], (300, 200))
        plain.thread.join(5)                           # it listed no way to be told: its session ends
        self.assertIsInstance(plain.ended[0], rfb.ViewerGone)

    def test_a_size_asked_for_without_the_extension_ends_the_session(self) -> None:
        v = self.viewer()
        v.size(300, 200)
        v.thread.join(5)
        self.assertIsInstance(v.ended[0], rfb.ViewerGone)
        self.assertEqual(self.box.wanted, (4, 2))


@unittest.skipUnless(os.path.exists("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), "the scoreboard's fonts")
class PictureTest(unittest.TestCase):
    def test_a_board_is_drawn_to_its_size(self) -> None:
        try:
            from civ2bot.dev.scoreboard.picture import draw
        except ImportError:
            self.skipTest("Pillow: only the scoreboard's image has it")
        board = cards.Scoreboard("m", tuple(fold(SeatCard(i), [METRICS, rec("X", "said", Level.IMPORTANT)])
                                            for i in range(1, 8)))
        self.assertEqual(len(draw(board, (800, 600))), 800 * 600 * 3)
        self.assertEqual(len(draw(board, (958, 1080))), 958 * 1080 * 3)        # a cell of vncgrid's, taller than wide
        self.assertEqual(len(draw(board, (200, 150))), 200 * 150 * 3)


if __name__ == "__main__":
    unittest.main()
