"""Common ground for all domains: plans, outcomes and rejections.

  snapshot         frozen dataclass – what the player can see, at a given moment
  plan             pure description of wanted changes against a snapshot; `.problems` without touching the game
  executor         the only one that touches the game

Reversible domains (the city's arrangement, the realm's rates) offer `evaluate()` and an atomic `commit()` and
reply with an Outcome. Irreversible ones (units, purchases, decisions) run the steps in order, stop at the first
obstacle and reply with a Progress saying how far it got.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

from .client import Civ2Error, QuestionPending
from .screen import Layer

S = TypeVar("S")      # snapshot
C = TypeVar("C")      # change/step


class PlanRejected(Civ2Error):
    """The plan was not carried out; the game is untouched (or restored)."""


class NotBeside(PlanRejected):
    """The unit is not next to the tile it was to step onto; `at` is where it stands (it may be on the tile itself)."""
    def __init__(self, message: str, at: object) -> None:
        super().__init__(message)
        self.at = at


class NotActivated(PlanRejected):
    """The unit could not be made the one awaiting orders (no moves left this turn, as a rule)."""


class NotPickable(NotActivated):
    """The unit stands below the units the game shows of its tile ("Select Unit To Activate" lists the top
    `world.STACK_DIALOG_ROWS`, the city window `world.CITY_PRESENT_ICONS`) and rests, so the game's own turn of the
    units awaiting orders does not reach it either: it can be activated once others have moved away."""


class NoMovesLeft(NotActivated):
    """The game said, as it says it to a player, that the unit has no moves left this turn: the city screen's Unit
    Information on it offers no "Activate Unit and Close City Screen.". Nothing activates it before the next turn."""


class DecisionPending(PlanRejected, QuestionPending):
    """A question of the game's stands (a dialog, the negotiation, a report): the action was not begun, and the
    caller answers the question (`Player.decisions`) and tries again. Both a refusal of the plan and the
    `QuestionPending` of an operation that met the question on its way."""


class ModalWindowOpen(DecisionPending):
    """A window the game waits on stands - its dialog, a report, a picture, Windows' file box - so a command from the
    menu bar was not given: the game takes the command inside that window's own loop and opens its window a second
    time over the first, whose OK then closes nothing (b728's tax window, a match stood for an hour). `window` is the
    topmost such window; the caller answers it (`Player.decisions`) or closes it (`Turn.clear`) and tries again."""
    def __init__(self, message: str, window: Layer) -> None:
        super().__init__(message)
        self.window = window


class StaleSnapshot(PlanRejected):
    """The snapshot the plan was built on no longer holds – read again and plan anew."""


class CityGone(StaleSnapshot):
    """No city of ours stands where the snapshot had one: it was taken, starved away or disbanded since. Read the
    world again - the city is not to be planned for."""



@dataclass(frozen=True)
class PriceAboveLimit:
    """The price asked (a build bought, an agent's mission) is above what the plan allowed (`at_most`): declined,
    nothing paid."""
    price: int
    at_most: int

    def __str__(self) -> str:
        return f"the price is {self.price} gold, above the limit {self.at_most}"


@dataclass(frozen=True)
class NotAffordable:
    """The price asked is more than the treasury holds (`treasury`, where the game said how much): declined."""
    price: int
    treasury: int | None = None

    def __str__(self) -> str:
        return f"the price is {self.price} gold, more than the treasury holds" + \
            (f" ({self.treasury})" if self.treasury is not None else "")

@dataclass(frozen=True)
class Outcome(Generic[S]):
    """Result of a reversible plan. `committed` = the change remains in the game (otherwise only tried). Three
    endings, as for Progress: `done` - the plan was carried out and judged (kept or put back as the caller asked);
    `stopped` - a step of it the game would not take, with `why` typed (city.TileTaken ...) and the city put back;
    `interrupted` - a question came up in the middle, `by` the situation that wants an answer (the city as the game
    left it, since nothing can be clicked under a dialog)."""
    before: S
    after: S
    committed: bool
    why: object | None = None                     # the plan's own end, typed (None when done or interrupted)
    by: object | None = None                      # the interruption: the Situation that came up (None otherwise)

    @property
    def done(self) -> bool:
        return self.why is None and self.by is None

    @property
    def stopped(self) -> bool:
        return self.why is not None

    @property
    def interrupted(self) -> bool:
        return self.by is not None


@dataclass(frozen=True)
class Progress(Generic[S, C]):
    """Result of an irreversible plan: which steps were carried out, and if so what ended the rest. Three endings,
    kept apart (the situations-and-answers contract): `done` - every step went through; `stopped` - the plan's own
    end, with `why` a typed reason of the domain's (units.StepRefused, units.NoPath ...); `interrupted` - the world
    broke in, with `by` the situation that wants an answer now (`turn.Asked` or `turn.Told`, the decision in it:
    one round of the bot's loop handles it). `remaining`
    holds the steps not carried out, from the one that ended it: data to plan from again after a fresh look, not a
    continuation. `reason` says the same in words, for the log."""
    applied: tuple[C, ...]
    stopped_at: C | None
    reason: str | None
    after: S | None
    events: tuple[object, ...] = ()               # what happened along the way and could be seen, e.g. units.Battle
    why: object | None = None                     # the plan's own end, typed (None when done or interrupted)
    by: object | None = None                      # the interruption: the Situation that came up (turn.Asked, Told; None otherwise)
    remaining: tuple[C, ...] = ()                 # the steps not carried out, the one that ended the plan first

    @property
    def complete(self) -> bool:
        return self.stopped_at is None

    @property
    def done(self) -> bool:
        return self.stopped_at is None

    @property
    def stopped(self) -> bool:
        return self.stopped_at is not None and self.by is None

    @property
    def interrupted(self) -> bool:
        return self.by is not None
