"""The scoreboard drawn: a dark panel, "What the bots are telling us", one card a seat.

A card: the seat's number and people, its government and posture, its figures on the right; then its plan and
research, and its latest statements, newest first, each cut to the card's width. The cards share the height; a
card shows as many lines as fit (fewer with more seats).

Needs Pillow, which only the scoreboard's image has (docker/scoreboard/Dockerfile): imported by `__main__` alone.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .cards import Scoreboard, SeatCard

TITLE = "What the bots are telling us"
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")     # Debian's fonts-dejavu-core
REGULAR, BOLD = "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"
BASE_WIDTH, BASE_HEIGHT = 800, 600   # the sizes below are for a picture of this size; others scale them by the
                                     # side with the least room, so a narrow picture's heading still fits

BACKGROUND = (22, 27, 34)
CARD = (33, 40, 50)
TEXT = (230, 234, 240)
DIM = (150, 160, 175)
QUOTE = (200, 210, 222)
#: each seat's mark down its card's left edge (seat 1 first)
SEAT_COLOURS = ((235, 235, 235), (60, 190, 80), (80, 130, 240), (235, 210, 60), (60, 210, 220), (240, 150, 50),
                (170, 110, 230))

Colour = tuple[int, int, int]


@dataclass(frozen=True)
class Fonts:
    """Where the two faces are: the regular and the bold."""
    regular: Path = FONT_DIR / REGULAR
    bold: Path = FONT_DIR / BOLD


class _Pen:
    """The fonts at the picture's scale, and the drawing calls the board uses."""

    def __init__(self, img: Image.Image, fonts: Fonts, scale: float) -> None:
        self.d = ImageDraw.Draw(img)
        self.scale = scale
        self.heading = ImageFont.truetype(str(fonts.bold), round(18 * scale))
        self.name = ImageFont.truetype(str(fonts.bold), round(14 * scale))
        self.small = ImageFont.truetype(str(fonts.regular), round(12 * scale))

    def px(self, v: float) -> int:
        return round(v * self.scale)

    def width(self, text: str, font: ImageFont.FreeTypeFont) -> float:
        return float(self.d.textlength(text, font=font))

    def fit(self, text: str, font: ImageFont.FreeTypeFont, room: float) -> str:
        """The text, cut with an ellipsis where it would run past `room` pixels."""
        if self.width(text, font) <= room:
            return text
        lo, hi = 0, len(text)
        while lo < hi:                         # the longest prefix that fits with the ellipsis
            mid = (lo + hi + 1) // 2
            if self.width(text[:mid] + "…", font) <= room:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo].rstrip(" ,;:") + "…"

    def text(self, xy: tuple[float, float], text: str, font: ImageFont.FreeTypeFont, fill: Colour,
             anchor: str = "la") -> None:
        self.d.text(xy, text, font=font, fill=fill, anchor=anchor)


def _figures(card: SeatCard) -> str:
    f = card.figures
    parts = [(f.cities, "cities"), (f.citizens, "citizens"), (f.units, "units"), (f.gold, "gold")]
    return " · ".join(f"{n} {what}" for n, what in parts if n is not None)


def _lines(card: SeatCard) -> list[tuple[str, Colour]]:
    """The card's lines below its heading, most telling first: the plan and research, the statements newest first."""
    out: list[tuple[str, Colour]] = []
    plan = "  ·  ".join(t for t in (card.plan, card.research) if t)
    if plan:
        out.append((plan, TEXT))
    out += [(f"“{s.text}”", QUOTE) for s in reversed(card.statements)]
    if not out:
        out.append(("nothing said yet", DIM))
    return out


def draw(board: Scoreboard, size: tuple[int, int], fonts: Fonts = Fonts()) -> bytes:
    """The board as a picture of `size`: three bytes a pixel (R, G, B), row by row."""
    w, h = size
    img = Image.new("RGB", size, BACKGROUND)
    pen = _Pen(img, fonts, min(w / BASE_WIDTH, h / BASE_HEIGHT))
    margin, gap, top = pen.px(8), pen.px(6), pen.px(40)
    pen.text((pen.px(14), pen.px(9)), TITLE, pen.heading, TEXT)
    turn = f"turn {board.turn}" if board.turn is not None else "waiting for the first turn"
    seats = f"{len(board.cards)} seats" + (f" of {board.bots[0]}" if len(board.bots) == 1 else "")
    pen.text((w - pen.px(14), pen.px(12)), f"{board.match} · {seats} · {turn}", pen.small, DIM, "ra")
    n = max(len(board.cards), 1)
    card_h = (h - top - margin - gap * (n - 1)) // n
    line_h = pen.px(17)
    for i, card in enumerate(board.cards):
        y = top + i * (card_h + gap)
        pen.d.rounded_rectangle((margin, y, w - margin, y + card_h), radius=pen.px(6), fill=CARD)
        pen.d.rectangle((margin, y, margin + pen.px(5), y + card_h), fill=SEAT_COLOURS[i % len(SEAT_COLOURS)])
        left, right = margin + pen.px(14), w - margin - pen.px(10)
        title = f"{card.seat}  {card.figures.people or f'seat {card.seat}'}"
        pen.text((left, y + pen.px(6)), title, pen.name, TEXT)
        figures = _figures(card)
        if figures:
            pen.text((right, y + pen.px(8)), figures, pen.small, DIM, "ra")
        after = left + pen.width(title, pen.name) + pen.px(10)
        about = [t for t in ((card.bot if len(board.bots) > 1 else None), card.figures.government, card.posture) if t]
        room = right - after - (pen.width(figures, pen.small) + pen.px(16) if figures else 0)
        if about and room > 0:
            pen.text((after, y + pen.px(8)), pen.fit(" · ".join(about), pen.small, room), pen.small, DIM)
        fits = max((card_h - pen.px(30)) // line_h, 0)
        for k, (line, colour) in enumerate(_lines(card)[:fits]):
            pen.text((left, y + pen.px(28) + k * line_h), pen.fit(line, pen.small, right - left), pen.small, colour)
    rgb: bytes = img.tobytes()
    return rgb
