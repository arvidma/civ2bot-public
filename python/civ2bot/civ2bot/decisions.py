"""Decisions: everything the game asks the player about – messages to acknowledge, choice of research, city names,
diplomatic proposals, "Zoom to City" questions ... Each question is a Decision with exactly what the dialog
says. Decisions cannot be undone, so there is only `decide()` here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Mapping

from .rulebook import People
from .world import TownLookup
from .events import AnyEvent, UnknownEvent, parse_event
from .plans import PlanRejected, StaleSnapshot
from .proposals import Proposal, parse_proposal
from .questions import Answer, AnyQuestion, UnknownQuestion, parse_question
from .words import WAIT_SECTIONS, Phrase, Section

if TYPE_CHECKING:
    from .diplomacy import Attitude
    from .player import Player
    from .rulebook import Rulebook


class DecisionKind(Enum):
    NOTICE = "notice"              # only to acknowledge (one button, no choices)
    CHOICE = "choice"              # choose an option
    RESEARCH = "research"          # choose the next advance
    PRODUCTION = "production"      # choose what the city should build
    TEXT = "text"                  # enter text (city name ...)
    SETTINGS = "settings"          # checkboxes


_KINDS: dict[str, DecisionKind] = {Section.RESEARCH: DecisionKind.RESEARCH, Section.PRODUCTION: DecisionKind.PRODUCTION}
#: who speaks, from the title: "Uncooperative Egyptian Emissary" (the game's AI), "King Frederick of the Germans (Icy)"
#: (a human player asking for an audience)
EMISSARY_TITLE = Phrase.EMISSARY                   # GAME.TXT: "@title=%STRING0 Emissary"
_EMISSARY = re.compile(rf"^\S+ (?P<people>.*){EMISSARY_TITLE}$")     # the adjective blank: "Icy  Emissary"
_LEADER = re.compile(r"\bof the (?P<people>[A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)*)")
#: a human player's title, its leader before the people ("King Tokugawa of the  (Icy)": a tribe named blank)
_LED = re.compile(r"^(?P<leader>.+?) of the (?P<people>.*?)(?: \([^)]*\))?$")


def is_waiting_dialog(section: str, buttons: tuple[str, ...] | list[str]) -> bool:
    """The game is waiting for the network or for another player ("Waiting for ...", "Awaiting Opponent's Response..."):
    the dialog's only button is Cancel, and Cancel ABORTS – the connection, the game start or the negotiation. A bot that
    answers everything with the default would sabotage the network game, so such dialogs do not count as decisions."""
    return list(buttons) == ["Cancel"] and (section in WAIT_SECTIONS or section == Section.PARLEYWAITING)


@dataclass(frozen=True)
class Decision:
    kind: DecisionKind
    topic: str                     # the dialog's section in GAME.TXT: "RESEARCH", "BADBUILD", "NAMECITY" ...
    title: str
    text: tuple[str, ...]
    options: tuple[str, ...]
    default_option: int | None
    buttons: tuple[str, ...]
    settings: Mapping[str, bool]   # checkboxes
    suggested_text: str | None     # the text field's suggestion
    params: Mapping[str, str | int]    # the values the game put into the text's template: {"STRING0": "Cordoba", "NUMBER0": 32}
    rules: "Rulebook | None" = field(default=None, repr=False, compare=False)   # names in the text → the rulebook's objects
    towns: "TownLookup | None" = field(default=None, repr=False, compare=False)  # ... and the cities named → Town

    @property
    def message(self) -> str:
        return " ".join(self.text)

    @property
    def speaker(self) -> People | None:
        """The people whose emissary or leader asks, as the title names it ("Egyptian Emissary", "King Frederick of
        the Germans", "Consul Mohandas Gandhi" in an audience); None when the title names nobody ("Mysterious Emissary", a question that is not a people's).
        `World.power_of` finds the power."""
        return self._speaker

    @property
    def from_emissary(self) -> bool:
        """The title is an emissary's (GAME.TXT "@title=%STRING0 Emissary"): the game's AI speaks - a human player's
        asks are titled by its leader."""
        return self.title.endswith(EMISSARY_TITLE)

    @property
    def mood(self) -> "Attitude | None":
        """An emissary's mood, the first word of its title ("Hostile Greek Emissary"); None for another title."""
        if not self.from_emissary:
            return None
        from .diplomacy import Attitude
        return Attitude.from_label(self.title.split()[0])

    @property
    def _speaker(self) -> People | None:
        """The people the title names, told apart as a player tells it (`Rulebook.people_told`): by the adjective or
        the people's name, else by the leader the title names. A word that names no people of the game alone
        (blank, two tribes called alike) and no leader that tells it gives None - never another people."""
        rules = self.rules
        if rules is None:
            return None
        if m := _EMISSARY.match(self.title):
            # the request for an audience names the leader as well ("An emissary from Dictator Botulf of the ..."):
            # where the title's word tells no people apart, the leader may
            leader = f'{self.params.get("STRING1", "")} {self.params.get("STRING2", "")}' \
                if self.topic == Section.EMISSARY else ""
            if (found := rules.people_told(m["people"], leader)) is not None:
                return found
        if (m := _LED.match(self.title)) and (found := rules.people_told(m["people"], m["leader"])) is not None:
            return found
        if m := _LEADER.search(self.title):
            return rules.people_named(m["people"])
        # ... an emissary's title with no mood before the people ("Indian Emissary"), or in an audience the leader's
        # title and name ("Consul Mohandas Gandhi", as the greeting before it names them): the people whose leader
        # that is, by the name its leader has in this game (b687 s2 t291: a demand with no people named)
        bare = self.title[:-len(EMISSARY_TITLE)] if self.title.endswith(EMISSARY_TITLE) else self.title
        found = rules.people_named(bare) if bare.strip() else None
        return found or rules.people_led_in(bare)

    @property
    def event(self) -> AnyEvent | None:
        """The message as a typed event (events.py) – CityBuilt, TradeRouteEstablished ... – an UnknownEvent for a
        notice the API does not name, and None for a dialog that is a question (see `question`)."""
        typed = parse_event(self.topic, self.params, self._speaker, self.message, self.rules, self.towns,
                            self.title)
        if typed is not None:
            return typed
        return UnknownEvent(self.topic, self.title, self.message) if self.kind is DecisionKind.NOTICE else None

    @property
    def question(self) -> AnyQuestion | None:
        """The question as a typed object (questions.py) - research, a disband to confirm, a treaty an attack would
        break, our reply to an emissary ... - with an Answer for each way to answer it; an UnknownQuestion for a
        choice the API does not name (its options and buttons, with the generic answers), and None for a dialog that
        is a notice (see `event`)."""
        q = parse_question(self.topic, self.options, self.params, self._speaker, self.suggested_text,
                           self.buttons, self.title, self.rules, self.towns)
        if isinstance(q, UnknownQuestion) and self.kind is DecisionKind.NOTICE:
            return None
        return q

    @property
    def typed(self) -> AnyQuestion | AnyEvent:
        """What the dialog is, as one typed object: the question it asks, or the message it brings - never None
        (UnknownQuestion, UnknownEvent for what the API does not name)."""
        q = self.question
        if q is not None:
            return q
        e = self.event
        return e if e is not None else UnknownEvent(self.topic, self.title, self.message)

    @property
    def proposal(self) -> Proposal | None:
        """A diplomatic proposal (proposals.py) as a typed object – amount, advance, treaty, and which option
        accepts it – or None when the question is not a proposal."""
        return parse_proposal(self.topic, self.params, self.rules, self.towns)


class Chancellor:
    """Receives the game's questions and delivers the player's answers."""

    def __init__(self, player: "Player"):
        self._p = player

    def pending(self) -> Decision | None:
        d = self._p.dialog()
        if d is None:
            return None
        if d.edit is not None:
            kind = DecisionKind.TEXT
        elif d.checkboxes:
            kind = DecisionKind.SETTINGS
        elif d.section in _KINDS:
            kind = _KINDS[d.section]
        elif d.options:
            kind = DecisionKind.CHOICE
        else:
            kind = DecisionKind.NOTICE
        return Decision(kind, d.section, d.title, tuple(d.text), tuple(d.options),
                        d.selected if d.selected >= 0 else None, tuple(d.buttons),
                        dict(d.checkboxes), d.edit, dict(d.params), self._p.rulebook, self._p.town_lookup())

    def answer(self, answer: Answer, text: str | None = None) -> None:
        """Answers the question shown with one of the answers it minted (`q.confirm`, `q.choose(advance)`):
        StaleSnapshot when the dialog shown is another's."""
        now = self.pending()
        if now is None or now.topic != answer.topic:
            raise StaleSnapshot(f"the answer is to {answer.topic}, and the question shown is "
                                f"{now.topic if now else 'none'}")
        self.decide(now, option=answer, text=text)

    def decide(self, decision: Decision, option: "str | int | Answer | None" = None, button: str | None = None,
               text: str | None = None, settings: Mapping[str, bool] | None = None) -> None:
        """Answers `decision`. Without arguments: the default option and the first button (OK). With an `Answer`
        the question minted: its option and button, and it must be this question's.
        Rejected if the game has meanwhile moved on to another question."""
        if isinstance(option, Answer):
            if option.topic != decision.topic:
                raise PlanRejected(f"the answer belongs to {option.topic}, not to {decision.topic}")
            button = button or option.button
            option = option.option
        now = self.pending()
        if now is None or (now.topic, now.title, now.options) != (decision.topic, decision.title, decision.options):
            raise StaleSnapshot("the question is no longer the one shown")
        if isinstance(option, str) and option not in decision.options and \
                sum(o.startswith(option) for o in decision.options) != 1:
            raise PlanRejected(f"{option!r} is not an (unambiguous) option: {list(decision.options)}")
        if button is not None and button not in decision.buttons:
            raise PlanRejected(f"the button {button!r} does not exist: {list(decision.buttons)}")
        if button is None and is_waiting_dialog(decision.topic, decision.buttons):
            raise PlanRejected(f"{decision.topic}: the game is waiting for others; Cancel would abort – pass button=\"Cancel\" "
                               "if that really is the intent")
        self._p.answer(option=option, button=button or decision.buttons[0], text=text,
                       checkboxes=dict(settings) if settings else None)
        if decision.topic == Section.CITYMODAL1:
            # the game is working through something a city window stops: none is opened again for a while
            self._p.hold_city_windows()
