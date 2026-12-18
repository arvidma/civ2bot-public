"""A watch-only RFB server for one picture (RFC 6143): the scoreboard as a VNC source for vncgrid, or any viewer.

Security type None, the Raw encoding, 32 bits a pixel in whatever true-colour layout the viewer asks for. After the
handshake the server sends one kind of message, FramebufferUpdate: the whole picture when the viewer asks for it
whole, and again each time the picture changes. What a viewer sends is read so the stream stays in step, and that is
all: a key, a pointer or a clipboard text (`INPUT`) is read and dropped, and the session has nothing it could hand
it to - it holds the picture's box (`FrameBox`), which it only reads, and the viewer's socket. The server opens no
connection of its own.

One thing a viewer can ask for is the picture's size (the ExtendedDesktopSize extension: SetDesktopSize): a viewer
that composes the picture into a cell of its own, like vncgrid, gets it drawn at exactly that size instead of
scaling it. The size asked for is kept in the box (`FrameBox.wanted`); the service draws the next picture to it. The
size is the same for every viewer: the last one asked for.
"""
from __future__ import annotations

import select
import socket
import struct
import threading
from dataclasses import dataclass
from enum import IntEnum

from civ2bot import logs
from . import ScoreboardTopic

PROTOCOL = b"RFB 003.008\n"
SECURITY_NONE = 1
FRAMEBUFFER_UPDATE = 0               # the one message sent after the handshake
ENCODING_RAW = 0
ENCODING_DESKTOP_SIZE = -223         # pseudo-encoding: the picture has a new size
ENCODING_EXTENDED_DESKTOP_SIZE = -308    # ... the same, and the viewer may ask for a size (SetDesktopSize)
MIN_SIZE, MAX_SIZE = (200, 150), (4096, 4096)    # the sizes a picture can be drawn at
RESIZE_OTHER, RESIZE_ASKED = 0, 1    # an ExtendedDesktopSize's reason: not this viewer's doing; its own request
RESIZE_OK, RESIZE_INVALID = 0, 3     # ... and the status of a request: done; a size not served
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
    SET_DESKTOP_SIZE = 251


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
        self._wanted = (width, height)
        self.asked = threading.Event()   # set when a viewer asks for another size (the service draws at once)

    def put(self, rgb: bytes, size: tuple[int, int] | None = None) -> None:
        """The new picture, of the size it had before or of `size`."""
        with self._lock:
            f = self._frame
            width, height = size if size is not None else (f.width, f.height)
            if len(rgb) != width * height * 3:
                raise ValueError(f"a picture of {len(rgb)} bytes for {width}x{height}")
            self._frame = Frame(width, height, rgb, f.generation + 1)

    @property
    def wanted(self) -> tuple[int, int]:
        """The size the next picture is to be drawn at: the box's first, or the last a viewer asked for."""
        with self._lock:
            return self._wanted

    def want(self, width: int, height: int) -> bool:
        """A viewer asks for this size; False if no picture is drawn that small or that large."""
        if not (MIN_SIZE[0] <= width <= MAX_SIZE[0] and MIN_SIZE[1] <= height <= MAX_SIZE[1]):
            return False
        with self._lock:
            self._wanted = (width, height)
        self.asked.set()
        return True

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


def _desktop_size(width: int, height: int, reason: int, status: int) -> bytes:
    """An ExtendedDesktopSize rectangle: the picture's size as one screen, why it is sent and how a request went."""
    return (struct.pack(">HHHHi", reason, status, width, height, ENCODING_EXTENDED_DESKTOP_SIZE)
            + struct.pack(">B3x", 1) + struct.pack(">IHHHHI", 0, 0, 0, width, height, 0))


def session(conn: socket.socket, box: FrameBox, name: str) -> None:
    """One viewer, until it leaves or breaks the protocol: the picture as it asks for it - at the size it asks for,
    if it does - and nothing else."""
    conn.settimeout(HANDSHAKE_TIMEOUT)
    _handshake(conn, box, name)
    fmt = DEFAULT_FORMAT
    first = box.latest()
    size = (first.width, first.height)   # the size the viewer knows
    sent: int | None = None          # the generation the viewer has
    waiting = False                  # it asked for the next change
    encodings: frozenset[int] = frozenset()
    told = False                     # an ExtendedDesktopSize has said that a size may be asked for
    own = False                      # the size on its way is this viewer's own request
    refused = False                  # ... or was one not served, to be said so
    while True:
        rects = []
        if refused:                  # said at once, with the picture's size as it stays
            rects.append(_desktop_size(size[0], size[1], RESIZE_ASKED, RESIZE_INVALID))
            refused = False
        if waiting:
            frame = box.latest()
            if frame.generation != sent:
                resized = (frame.width, frame.height) != size
                if ENCODING_EXTENDED_DESKTOP_SIZE in encodings and (resized or not told):
                    rects.append(_desktop_size(frame.width, frame.height, RESIZE_ASKED if own and resized
                                               else RESIZE_OTHER, RESIZE_OK))
                    told = True
                elif resized and ENCODING_DESKTOP_SIZE in encodings:
                    rects.append(struct.pack(">HHHHi", 0, 0, frame.width, frame.height, ENCODING_DESKTOP_SIZE))
                elif resized:
                    raise ViewerGone("the picture has a new size, which this viewer cannot be told")
                if resized:
                    size, own = (frame.width, frame.height), False
                rects.append(struct.pack(">HHHHi", 0, 0, frame.width, frame.height, ENCODING_RAW) + fmt.encode(frame.rgb))
                sent, waiting = frame.generation, False
        if rects:
            conn.sendall(struct.pack(">BxH", FRAMEBUFFER_UPDATE, len(rects)) + b"".join(rects))
            continue                 # look again before waiting: a refusal sent leaves the picture still owed
        ready, _, _ = select.select([conn], [], [], CHANGE_POLL if waiting else None)
        if not ready:
            continue
        kind = _recv(conn, 1)[0]
        if kind == ClientMessage.SET_ENCODINGS:        # Raw is always there: whatever the list, Raw it is
            _recv(conn, 1)
            count = struct.unpack(">H", _recv(conn, 2))[0]
            if count > MAX_ENCODINGS:
                raise ViewerGone(f"{count} encodings")
            encodings = frozenset(struct.unpack(f">{count}i", _recv(conn, 4 * count)))
        elif kind == ClientMessage.SET_DESKTOP_SIZE:
            width, height, screens = struct.unpack(">xHHBx", _recv(conn, 7))
            _recv(conn, 16 * screens)                  # the screens' layout: the picture is one screen whatever it says
            if ENCODING_EXTENDED_DESKTOP_SIZE not in encodings:
                raise ViewerGone("asked for a size without saying it knows the extension")
            if box.want(width, height):
                own = (width, height) != size
            else:
                refused = True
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
        self.came = box.asked            # set when a viewer connects or asks for a size (the service draws at once)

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
