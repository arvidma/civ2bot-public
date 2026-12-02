"""A watch-only RFB server for one picture (RFC 6143): the scoreboard as a VNC source for vncgrid, or any viewer.

Security type None, the Raw encoding, 32 bits a pixel in whatever true-colour layout the viewer asks for. After the
handshake the server sends one kind of message, FramebufferUpdate: the whole picture when the viewer asks for it
whole, and again each time the picture changes. What a viewer sends is read so the stream stays in step, and that is
all: a key, a pointer or a clipboard text (`INPUT`) is read and dropped, and the session has nothing it could hand
it to - it holds the picture's box (`FrameBox`), which it only reads, and the viewer's socket. The server opens no
connection of its own.
"""
from __future__ import annotations

import select
import socket
import struct
import threading
from dataclasses import dataclass
from enum import IntEnum

from ... import logs
from . import ScoreboardTopic

PROTOCOL = b"RFB 003.008\n"
SECURITY_NONE = 1
FRAMEBUFFER_UPDATE = 0               # the one message sent after the handshake
ENCODING_RAW = 0
MAX_VIEWERS = 8                      # connections at once; one more is closed at once
CUT_TEXT_LIMIT = 1 << 20             # bytes of a viewer's clipboard text read (and dropped) before it is turned away
HANDSHAKE_TIMEOUT = 10.0             # seconds a viewer has for the handshake, and for the rest of a message begun
CHANGE_POLL = 0.5                    # seconds between looks at the picture while a viewer waits for it to change
MAX_ENCODINGS = 64                   # encodings a viewer may list

_log = logs.Log(logs.Stream.SCOREBOARD, ScoreboardTopic)


class ClientMessage(IntEnum):
    """What a viewer may send (RFC 6143 §7.5)."""
    SET_PIXEL_FORMAT = 0
    SET_ENCODINGS = 2
    UPDATE_REQUEST = 3
    KEY = 4
    POINTER = 5
    CUT_TEXT = 6


INPUT = frozenset({ClientMessage.KEY, ClientMessage.POINTER, ClientMessage.CUT_TEXT})   # read and dropped
_FIXED = {ClientMessage.SET_PIXEL_FORMAT: 19, ClientMessage.UPDATE_REQUEST: 9, ClientMessage.KEY: 7,
          ClientMessage.POINTER: 5}      # the length of each fixed-size message after its type byte


@dataclass(frozen=True)
class Frame:
    """A picture: `rgb` three bytes a pixel, row by row; `generation` grows with each new picture."""
    width: int
    height: int
    rgb: bytes
    generation: int


class FrameBox:
    """The picture being served: the service puts a new one, every viewer's session reads the latest."""

    def __init__(self, width: int, height: int) -> None:
        self._lock = threading.Lock()
        self._frame = Frame(width, height, bytes(width * height * 3), 0)

    def put(self, rgb: bytes) -> None:
        with self._lock:
            f = self._frame
            if len(rgb) != f.width * f.height * 3:
                raise ValueError(f"a picture of {len(rgb)} bytes for {f.width}x{f.height}")
            self._frame = Frame(f.width, f.height, rgb, f.generation + 1)

    def latest(self) -> Frame:
        with self._lock:
            return self._frame


@dataclass(frozen=True)
class PixelFormat:
    """A pixel's layout on the wire (RFC 6143 §7.4). Supported: 32 bits, true colour, 8 bits a channel."""
    bits_per_pixel: int
    depth: int
    big_endian: bool
    true_colour: bool
    red_max: int
    green_max: int
    blue_max: int
    red_shift: int
    green_shift: int
    blue_shift: int

    _STRUCT = struct.Struct(">BB??HHHBBB3x")

    def pack(self) -> bytes:
        return self._STRUCT.pack(self.bits_per_pixel, self.depth, self.big_endian, self.true_colour, self.red_max,
                                 self.green_max, self.blue_max, self.red_shift, self.green_shift, self.blue_shift)

    @classmethod
    def unpack(cls, b: bytes) -> PixelFormat:
        bpp, depth, big, true, rm, gm, bm, rs, gs, bs = cls._STRUCT.unpack(b)
        return cls(bpp, depth, bool(big), bool(true), rm, gm, bm, rs, gs, bs)

    @property
    def supported(self) -> bool:
        shifts = (self.red_shift, self.green_shift, self.blue_shift)
        return (self.bits_per_pixel == 32 and self.true_colour
                and (self.red_max, self.green_max, self.blue_max) == (255, 255, 255)
                and all(s in (0, 8, 16, 24) for s in shifts) and len(set(shifts)) == 3)

    def encode(self, rgb: bytes) -> bytes:
        """Three bytes a pixel (R, G, B) as four in this layout."""
        out = bytearray(len(rgb) // 3 * 4)
        for channel, shift in enumerate((self.red_shift, self.green_shift, self.blue_shift)):
            at = 3 - shift // 8 if self.big_endian else shift // 8
            out[at::4] = rgb[channel::3]
        return bytes(out)


DEFAULT_FORMAT = PixelFormat(32, 24, False, True, 255, 255, 255, 16, 8, 0)


class ViewerGone(Exception):
    """The viewer left, or broke the protocol: the session ends."""


def _recv(conn: socket.socket, n: int) -> bytes:
    b = bytearray()
    while len(b) < n:
        try:
            chunk = conn.recv(min(n - len(b), 1 << 16))
        except OSError as e:
            raise ViewerGone(str(e)) from None
        if not chunk:
            raise ViewerGone("closed")
        b += chunk
    return bytes(b)


def _handshake(conn: socket.socket, box: FrameBox, name: str) -> None:
    """Version, security (None), and the server's initialisation (RFC 6143 §7.1-7.3)."""
    conn.sendall(PROTOCOL)
    version = _recv(conn, 12)
    if not (version.startswith(b"RFB 003.") and version.endswith(b"\n")):
        raise ViewerGone(f"not an RFB client: {version!r}")
    minor = int(version[8:11]) if version[8:11].isdigit() else 0
    if minor < 7:                                      # 3.3: the server names the security type
        conn.sendall(struct.pack(">I", SECURITY_NONE))
    else:
        conn.sendall(bytes([1, SECURITY_NONE]))
        if _recv(conn, 1)[0] != SECURITY_NONE:
            raise ViewerGone("asked for a security type not offered")
        if minor >= 8:
            conn.sendall(struct.pack(">I", 0))         # SecurityResult: OK
    _recv(conn, 1)                                     # ClientInit: shared or not, all the same here
    f = box.latest()
    label = name.encode("utf-8")
    conn.sendall(struct.pack(">HH", f.width, f.height) + DEFAULT_FORMAT.pack() + struct.pack(">I", len(label)) + label)


def session(conn: socket.socket, box: FrameBox, name: str) -> None:
    """One viewer, until it leaves or breaks the protocol: the picture as it asks for it, and nothing else."""
    conn.settimeout(HANDSHAKE_TIMEOUT)
    _handshake(conn, box, name)
    fmt = DEFAULT_FORMAT
    sent: int | None = None          # the generation the viewer has
    waiting = False                  # it asked for the next change
    while True:
        if waiting:
            frame = box.latest()
            if frame.generation != sent:
                head = struct.pack(">BxH", FRAMEBUFFER_UPDATE, 1)
                rect = struct.pack(">HHHHi", 0, 0, frame.width, frame.height, ENCODING_RAW)
                conn.sendall(head + rect + fmt.encode(frame.rgb))
                sent, waiting = frame.generation, False
        ready, _, _ = select.select([conn], [], [], CHANGE_POLL if waiting else None)
        if not ready:
            continue
        kind = _recv(conn, 1)[0]
        if kind == ClientMessage.SET_ENCODINGS:        # Raw is always there: whatever the list, Raw it is
            _recv(conn, 1)
            count = struct.unpack(">H", _recv(conn, 2))[0]
            if count > MAX_ENCODINGS:
                raise ViewerGone(f"{count} encodings")
            _recv(conn, 4 * count)
        elif kind == ClientMessage.CUT_TEXT:
            _recv(conn, 3)
            length = struct.unpack(">I", _recv(conn, 4))[0]
            if length > CUT_TEXT_LIMIT:
                raise ViewerGone(f"a clipboard text of {length} bytes")
            _recv(conn, length)
        elif kind in _FIXED:
            body = _recv(conn, _FIXED[ClientMessage(kind)])
            if kind == ClientMessage.SET_PIXEL_FORMAT:
                asked = PixelFormat.unpack(body[3:])
                if not asked.supported:
                    raise ViewerGone(f"a pixel format not served: {asked}")
                fmt, sent = asked, None
            elif kind == ClientMessage.UPDATE_REQUEST:
                if not body[0]:                        # not incremental: the whole picture, changed or not
                    sent = None
                waiting = True
            # a key or a pointer event: read, and dropped here
        else:
            raise ViewerGone(f"unknown message type {kind}")


class Server:
    """Listens for viewers and serves each one the box's picture in a thread of its own."""

    def __init__(self, box: FrameBox, name: str, port: int, host: str = "") -> None:
        self.box, self.name = box, name
        self._listener = socket.create_server((host, port))
        self._lock = threading.Lock()
        self._viewers = 0
        self.came = threading.Event()    # set when a viewer connects (the service draws at once)

    @property
    def port(self) -> int:
        return int(self._listener.getsockname()[1])

    @property
    def viewers(self) -> int:
        with self._lock:
            return self._viewers

    def serve_forever(self) -> None:
        while True:
            conn, peer = self._listener.accept()
            with self._lock:
                full = self._viewers >= MAX_VIEWERS
                if not full:
                    self._viewers += 1
            if full:
                _log.warning(ScoreboardTopic.VIEWERS, f"turned away {peer[0]}: {MAX_VIEWERS} viewers already",
                             viewers=MAX_VIEWERS)
                conn.close()
                continue
            self.came.set()
            threading.Thread(target=self._serve, args=(conn, str(peer[0])), daemon=True).start()

    def _serve(self, conn: socket.socket, peer: str) -> None:
        _log.info(ScoreboardTopic.VIEWERS, f"a viewer from {peer}", peer=peer, viewers=self.viewers)
        why = "left"
        try:
            session(conn, self.box, self.name)
        except ViewerGone as e:
            why = str(e)
        except OSError as e:
            why = str(e)
        finally:
            conn.close()
            with self._lock:
                self._viewers -= 1
        _log.info(ScoreboardTopic.VIEWERS, f"the viewer from {peer} is gone: {why}", peer=peer, why=why,
                  viewers=self.viewers)

    def close(self) -> None:
        self._listener.close()
