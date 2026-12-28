"""A persona: the Strategist's priorities turned up or down, so that a match of several Strategists holds players of
more than one style.

A persona is five multipliers on the base constants of the strategic cost functions - each 1.0 in the standard
Strategist. It changes what the seat wants, never what it knows or what it may do: the beliefs (a treaty's hazard, the
chance a war holds what it takes, the combat odds) are the same in every persona, and so are the rules a seat keeps
(a treaty is broken only where the war's price says so, at the same price of the breach in its image).

  - `expansion` - what a new city is worth, founded or taken (`Weights.expansion` in every posture: a site's worth,
    the settlers' and explorers' offers, a city bought or conquered), and the EXPAND posture's score;
  - `research` - what a beaker is worth (`Weights.science`: the science buildings, the science wonders, the rates and
    the government's science, the research still to do);
  - `peace` - what a war costs and what a pause spares: the price of beginning a war (`war_costs`, `war_cost_whole`),
    and what a cease-fire or peace offered spares against fighting on (`_pause_terms`, `_pause_reckoning`);
  - `anger` - how much a wrong against us weighs: a grievance's severity as felt (`image.Ledger.grievance`), which
    sets how much more the offender's cities are worth taking (`image.retribution`) and whether a wrong shuts it
    out of treaties (`image.SHUNNED`);
  - `memory` - how long a wrong is held: the grudge's turns (`image.grudge_turns`) and the betrayal's shut-out
    (`image.Ledger.betrayal`).

The persona reaches the seat in CIV2BOT_PERSONA (`encode`: "expansion=1.41,peace=0.71"; knobs left out are 1.0),
read each time the bot starts. Without it the seat is the standard Strategist. `draw` gives the persona of a seat
of a bulk match: every knob on its own, by sha256 of the match and the seat, from five levels a factor of the square
root of two apart (LEVELS: 0.5 to 2.0, the standard among them).
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, fields
from enum import Enum
from typing import Mapping

PERSONA_ENV = "CIV2BOT_PERSONA"

#: the levels a knob is drawn from: 2 ** (k / 2) for k in -2..2 - even steps on the log scale, so that a reader can
#: regress a seat's result on log2 of the knob; one in five draws leaves a knob standard
LEVELS: tuple[float, ...] = (0.5, 0.71, 1.0, 1.41, 2.0)
LOW, HIGH = 0.25, 4.0                     # the bounds a knob given by hand is held to


class Knob(Enum):
    """A persona's knob → its name in the encoding (and the Persona field)."""
    EXPANSION = "expansion"
    RESEARCH = "research"
    PEACE = "peace"
    ANGER = "anger"
    MEMORY = "memory"


@dataclass(frozen=True)
class Persona:
    """The multipliers of one seat's priorities (the module's docstring); 1.0 each in the standard Strategist."""
    expansion: float = 1.0
    research: float = 1.0
    peace: float = 1.0
    anger: float = 1.0
    memory: float = 1.0

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not (isinstance(value, (int, float)) and math.isfinite(value) and LOW <= value <= HIGH):
                raise ValueError(f"persona knob {f.name}={value!r} outside {LOW}-{HIGH}")

    def of(self, knob: Knob) -> float:
        return float(getattr(self, knob.value))

    @property
    def standard(self) -> bool:
        return all(self.of(k) == 1.0 for k in Knob)

    def encode(self) -> str:
        """The compact form CIV2BOT_PERSONA carries: the knobs off the standard, "name=value" by commas ("" standard)."""
        return ",".join(f"{k.value}={self.of(k):g}" for k in Knob if self.of(k) != 1.0)

    def describe(self) -> str:
        """For the log: every knob, or "standard"."""
        return "standard" if self.standard else " ".join(f"{k.value} x{self.of(k):g}" for k in Knob)


STANDARD = Persona()
FOUNDS_MORE_EXPANSION = 1.41         # the `expansion` of a standard seat that founds more (H239, bot.priorities): one level up


def parse(text: str) -> Persona:
    """The persona `encode` wrote. ValueError for an unknown knob, a value that is no number or out of bounds."""
    values: dict[str, float] = {}
    for part in (p.strip() for p in text.split(",")):
        if not part:
            continue
        name, sep, value = part.partition("=")
        name = name.strip().lower()
        if not sep or name not in {k.value for k in Knob}:
            raise ValueError(f"persona: unknown knob in {part!r}")
        if name in values:
            raise ValueError(f"persona: {name} given twice")
        values[name] = float(value)
    return Persona(**values)


def from_env(environ: Mapping[str, str]) -> Persona:
    """The seat's persona from its settings (PERSONA_ENV); the standard where none is given. A persona that does not
    parse raises: a seat that played the standard while its match was filed under a persona would mislead its
    reader."""
    return parse(environ.get(PERSONA_ENV, ""))


def draw(match: str, seat: int) -> Persona:
    """The persona of seat `seat` in match `match` (a bulk match's name or number): each knob its own draw from
    LEVELS by sha256 of the match, the seat and the knob - the same on every machine and at every restart."""
    def level(knob: Knob) -> float:
        digest = hashlib.sha256(f"persona:{match}:{seat}:{knob.value}".encode()).digest()
        return LEVELS[int.from_bytes(digest[:8], "big") % len(LEVELS)]
    return Persona(**{k.value: level(k) for k in Knob})


def standard_seats(strategists: int) -> int:
    """How many of a match's Strategist seats play the standard: the first always, the second too where a match has
    three or more - so that every persona has a standard seat of its own match to be read against."""
    return 0 if strategists <= 0 else 1 if strategists < 3 else 2
