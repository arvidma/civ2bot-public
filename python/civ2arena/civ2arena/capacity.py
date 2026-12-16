"""How much the machine gets done at each number of seats running: turns per hour across every match, from the
referees' TURN records. The measure of capacity on a machine whose games poll the network a thousand times a second,
which keeps the cores busy whatever they achieve: idle cores and load say little, finished turns say what counts."""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

HOUR_S = 3600.0
STAGE_TURNS = 100        # the turns of a match compared with each other: a turn's length grows with the game
MAX_GAP_S = HOUR_S       # a match silent for longer is not running (stopped, or the machine asleep)
MIN_TURN = 50            # the first turns are too short to say anything
SEATS_BIN = 2


@dataclass(frozen=True)
class TurnDone:
    """A game turn a match finished."""
    match: str
    seats: int
    time: float
    turn: int
    seconds: float


@dataclass(frozen=True)
class SeatsBand:
    """The hours spent with about so many seats running (`seats` up to `seats` + SEATS_BIN), and their mean output."""
    seats: int
    hours: int
    matches: float
    turns_per_hour: float
    seat_turns_per_hour: float


def seats_running(done: Iterable[TurnDone]) -> dict[int, float]:
    """Per hour (seconds since the epoch // HOUR_S), the seats running on average: each match's seats for the part of
    the hour between its turns."""
    by_match: dict[str, list[TurnDone]] = defaultdict(list)
    for t in done:
        by_match[t.match].append(t)
    running: dict[int, float] = defaultdict(float)
    for turns in by_match.values():
        turns.sort(key=lambda t: t.time)
        for a, b in zip(turns, turns[1:]):
            if b.time - a.time >= MAX_GAP_S:
                continue
            at = a.time
            while at < b.time:
                end = min(b.time, (at // HOUR_S + 1) * HOUR_S)
                running[int(at // HOUR_S)] += a.seats * (end - at) / HOUR_S
                at = end
    return dict(running)


def bands(done: Iterable[TurnDone]) -> list[SeatsBand]:
    """Output by seats running. Beware: the mix of early and late turns differs between bands; `elasticity` allows
    for it."""
    done = list(done)
    running = seats_running(done)
    turns: dict[int, int] = defaultdict(int)
    seat_turns: dict[int, int] = defaultdict(int)
    names: dict[int, set[str]] = defaultdict(set)
    for t in done:
        hour = int(t.time // HOUR_S)
        turns[hour] += 1
        seat_turns[hour] += t.seats
        names[hour].add(t.match)
    grouped: dict[int, list[int]] = defaultdict(list)
    for hour in turns:
        grouped[int(running.get(hour, 0.0) // SEATS_BIN) * SEATS_BIN].append(hour)
    return [SeatsBand(seats, len(hours), sum(len(names[h]) for h in hours) / len(hours),
                      sum(turns[h] for h in hours) / len(hours), sum(seat_turns[h] for h in hours) / len(hours))
            for seats, hours in sorted(grouped.items())]


def elasticity(done: Iterable[TurnDone]) -> float | None:
    """By how many per cent a turn lengthens per cent more seats running, within one match and stage of its game.
    Under 1, more seats finish more turns in all (throughput goes as seats ** (1 - elasticity)); over 1, fewer."""
    done = list(done)
    running = seats_running(done)
    groups: dict[tuple[str, int], list[tuple[float, float]]] = defaultdict(list)
    for t in done:
        seats = running.get(int(t.time // HOUR_S), 0.0)
        if seats > 0 and t.seconds >= 1 and t.turn >= MIN_TURN:
            groups[(t.match, t.turn // STAGE_TURNS)].append((math.log(seats), math.log(t.seconds)))
    across = together = 0.0
    for pairs in groups.values():
        mean_x = sum(x for x, _ in pairs) / len(pairs)
        mean_y = sum(y for _, y in pairs) / len(pairs)
        across += sum((x - mean_x) ** 2 for x, _ in pairs)
        together += sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    return together / across if across > 0 else None
