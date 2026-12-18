"""Diplomacy: the Foreign Minister's overview, the intelligence report and audiences with other rulers.

An audience is a conversation in several steps. The counterpart answers differently depending on mood and
situation, so the conversation cannot be planned in advance or undone: every `say()` is an irrevocable step and
the reply is a new snapshot (`Audience`) with what the counterpart said and the lines the game now offers –
verbatim as in the dialogs.

Everything here is read from what the game shows: attitude, treaty and treasury are in the Foreign Minister's
list, the rest in the intelligence report (requires an embassy).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Callable, Mapping, TypeVar, Union

from .logs import ActionKind, action
from .client import Civ2Error, ScreenText
from .events import AnyEvent, parse_event
from .plans import DecisionPending, PlanRejected, StaleSnapshot
from .questions import Answer, AnyQuestion, NotOffered, Reply, ReplyToEmissary, parse_question
from .proposals import (Exchange as Exchange, MapScope, Offer, Proposal, Request as Request, Terms, parse_offer,
                        parse_proposal)
from .world import Government, Town, TownLookup, Treaty
from .rulebook import Advance, People, Rulebook, UnitType
from .screen import ControlKind
from .words import Fit, Line, Phrase, Section, game_words

if TYPE_CHECKING:
    from .player import Control, Dialog, GameWindow, Player

_T = TypeVar("_T")


class NoContacts(PlanRejected):
    """The Foreign Minister has nobody to report on: we have not met any other civilization."""


@game_words(Fit.LINE)
class Attitude(Enum):
    """A power's attitude towards us, in the game's words (RULES.TXT @ATTITUDES), from warmest to coldest."""
    WORSHIPFUL = "Worshipful"
    ENTHUSIASTIC = "Enthusiastic"
    CORDIAL = "Cordial"
    RECEPTIVE = "Receptive"
    NEUTRAL = "Neutral"
    UNCOOPERATIVE = "Uncooperative"
    ICY = "Icy"
    HOSTILE = "Hostile"
    ENRAGED = "Enraged"

    @classmethod
    def from_label(cls, text: str) -> "Attitude | None":
        return next((a for a in cls if a.value.lower() == text.strip().lower()), None)

    @property
    def warmth(self) -> int:
        """+4 (Worshipful) ... 0 (Neutral) ... -4 (Enraged) – for comparisons."""
        return 4 - list(Attitude).index(self)


@dataclass(frozen=True)
class Relation:
    """A row in the Foreign Minister's list: "Shogun Tokugawa of the Japanese (Enthusiastic, Peace, 264 Gold)"."""
    leader: str                                   # "Shogun Tokugawa"
    people: People
    attitude: Attitude | None                     # their attitude towards us; None = a word we do not know (scenario)
    treaty: Treaty | None                         # the list's "Allied", "Peace", "Cease Fire", "War"
    embassy: bool
    gold: int | None                              # only with an embassy
    civ: int | None                               # the same number as ForeignPower.civ and SightedUnit.owner


@game_words(Fit.LINE)
class PowerRank(Enum):
    """How mighty the Foreign Minister calls our realm (LABELS.TXT), weakest first."""
    PATHETIC = "Pathetic"
    WEAK = "Weak"
    INADEQUATE = "Inadequate"
    MODERATE = "Moderate"
    STRONG = "Strong"
    MIGHTY = "Mighty"
    SUPREME = "Supreme"


@game_words(Fit.LINE)
class Reputation(Enum):
    """How the world sees our word, as the Foreign Minister says it (LABELS.TXT), best first."""
    SPOTLESS = "Spotless"
    EXCELLENT = "Excellent"
    HONORABLE = "Honorable"
    QUESTIONABLE = "Questionable"
    DISHONORABLE = "Dishonorable"
    POOR = "Poor"
    DESPICABLE = "Despicable"
    ATROCIOUS = "Atrocious"


@game_words(Fit.LINE)
class Temper(Enum):
    """A leader's leaning towards war (the rules' attack trait)."""
    AGGRESSIVE = "Aggressive"
    NEUTRAL = "Neutral"
    RATIONAL = "Rational"


@game_words(Fit.LINE)
class Expansion(Enum):
    """A leader's leaning towards many cities or a few good ones (the expand trait)."""
    EXPANSIONIST = "Expansionist"
    NORMAL = "Normal"
    PERFECTIONIST = "Perfectionist"


@game_words(Fit.LINE)
class Culture(Enum):
    """A leader's leaning towards building or arming (the civilize trait)."""
    CIVILIZED = "Civilized"
    NORMAL = "Normal"
    MILITARISTIC = "Militaristic"


@dataclass(frozen=True)
class Character:
    """A leader's character, as the intelligence report words it ("Rational Civilized Perfectionist"): a trait
    left unsaid is the middle one."""
    temper: Temper
    expansion: Expansion
    culture: Culture

    @staticmethod
    def from_text(text: str) -> "Character | None":
        """The character a report's line words; None for a word of a scenario's own (not guessed at)."""
        words = text.split()
        tempers = [t for t in Temper if t.value in words]
        expansions = [e for e in Expansion if e.value in words]
        cultures = [c for c in Culture if c.value in words]
        if len(tempers) + len(expansions) + len(cultures) != len(words) or max(len(tempers), len(expansions), len(cultures)) > 1:
            return None
        return Character(tempers[0] if tempers else Temper.NEUTRAL, expansions[0] if expansions else Expansion.NORMAL,
                         cultures[0] if cultures else Culture.NORMAL)


_STANDING = re.compile(r"our power is (?P<power>\w+) and our reputation is (?P<reputation>\w+)")


@dataclass(frozen=True)
class ForeignAffairs:
    """The Foreign Minister's page: how mighty and how trusted we are ("Sire, our power is Supreme and our
    reputation is Spotless."; None before any contact, or for a word of a scenario's own), and the relations."""
    power: PowerRank | None
    reputation: Reputation | None
    relations: tuple[Relation, ...]

    def relation(self, people: People) -> Relation | None:
        return next((r for r in self.relations if r.people == people), None)


@dataclass(frozen=True)
class ThirdPartyRelation:
    """A row in the intelligence report: "At WAR with Emperor Frederick of the Germans"."""
    treaty: Treaty | None                         # None = a word we do not know; `text` applies
    leader: str
    people: People
    text: str


@dataclass(frozen=True)
class IntelligenceReport:
    """The intelligence report on a power where we have an embassy."""
    leader: str
    people: People
    attitude: Attitude | None
    treaty: Treaty | None
    character: Character | None                   # None: a word of a scenario's own
    government: Government | None                 # None = a scenario has renamed the government
    capital: Town
    gold: int
    researching: Advance | None                   # None = nothing, or a name the rules do not hold
    foreign_relations: tuple[ThirdPartyRelation, ...]
    advances: tuple[Advance, ...]


OUT_OF_PATIENCE = Section.OUTAHERE                         # GAME.TXT: "You have wasted enough of our valuable time ..."

@dataclass(frozen=True)
class Audience:
    """The state of a conversation. `heard` is what has been said since the last line; `choices` is what we can reply.
    When `is_over` is true the counterpart (or we) has ended it and no dialogs remain."""
    people: People | None                         # None: no emissary's title named one
    mood: Attitude | None                         # from the dialog's title ("Enthusiastic Japanese Emissary")
    heard: tuple[str, ...]
    prompt: str                                   # the text above the choices: 'You respond: "We..."'
    choices: tuple[str, ...]
    topic: str                                    # the dialog's section in GAME.TXT: "DIPLOMACY", "FAVORMENU" ...
    proposal: Proposal | None = None              # the counterpart's proposal, when the line is one: amount, advance, yes/no index
    events: tuple[AnyEvent, ...] = ()             # what in `heard` has a typed form: TreatyChanged, GiftReceived ...
    rules: "Rulebook | None" = field(default=None, repr=False, compare=False)   # to name the advances in a question
    towns: "TownLookup | None" = field(default=None, repr=False, compare=False)  # ... and the cities
    sent_away: bool = False                       # among `heard`, the AI's "You have wasted enough of our valuable
                                                  # time" (GAME.TXT OUTAHERE): its patience is spent

    @property
    def is_over(self) -> bool:
        return not self.choices

    @property
    def question(self) -> "AnyQuestion | None":
        """Our turn to speak as a typed question (`ReplyToEmissary`: the reply lines by what they say), or None."""
        q = parse_question(self.topic, self.choices, {}, None, rules=self.rules, towns=self.towns)
        return replace(q, people=self.people) if isinstance(q, ReplyToEmissary) else q

    def choice(self, fragment: str) -> str:
        """The line that contains `fragment` – the lines are long and quoted."""
        hits = [c for c in self.choices if fragment.lower() in c.lower()]
        if len(hits) != 1:
            raise PlanRejected(f"{fragment!r} does not single out a line: {list(self.choices)}")
        return hits[0]


@game_words(Fit.LINE)
class ColumnRole(Enum):
    """What a group of round buttons in the negotiation window is for, by the line the window writes above it."""
    ACTION = "Pick an Action:"
    TREATY = "Offer Treaty:"
    GIFT = "Pick a gift to offer:"
    OFFER = "Offer:"                              # Barter: what we give ...
    IN_EXCHANGE = "In Exchange For:"              # ... and what we ask for
    PROPOSAL = "Make proposal:"
    MAPS_TO_SHARE = "Pick maps to share:"
    MAPS_DESIRED = "Pick desired maps:"
    DEMAND = "only if you give us:"               # Make Threat: what we demand


@game_words(Fit.LINE)
class PickKind(Enum):
    """What a list in the negotiation window holds, by its heading."""
    ADVANCES = "Pick Advance(s)"
    UNITS = "Pick Unit(s)"
    CITIES_TO_CEDE = "Pick City(s) to Cede"
    CITIES_DESIRED = "Pick City(s) Desired"
    ENEMIES = "Pick Enemy(s)"


#: a round button's choice, typed: the first page's action, a treaty, what an exchange is made of, a map, a request
ParleyChoice = Union["ParleyAction", Treaty, Exchange, MapScope, Request]


def parley_choice(word: str) -> "ParleyChoice | None":
    """The choice a round button's word means; None for a word of a scenario's own."""
    w = word.strip()
    for kind in (ParleyAction, MapScope, Request):
        found = next((k for k in kind if k.value == w), None)
        if found is not None:
            return found
    if w in _PAGE_TREATIES:
        return _PAGE_TREATIES[w]
    bare = w.removeprefix("Offer ").removeprefix("Cede ").removesuffix("(s)")
    return next((e for e in Exchange if e.value == bare), None)


@dataclass(frozen=True)
class Column:
    """One group of round buttons on the page: the player marks one of them.

    Most pages have a single group, `Barter` two - what we offer to the left, what we ask for to the right - and the
    same words stand in both, so a choice is named by its column as well as by its label."""
    heading: str                                  # the line above the group, as the window writes it
    options: tuple[str, ...]                      # the round buttons' words, as the window writes them
    selected: str | None

    @property
    def role(self) -> ColumnRole | None:
        """What the group is for; None for a heading of a scenario's own."""
        return next((r for r in ColumnRole if self.heading.strip().endswith(r.value)), None)

    @property
    def choices(self) -> "tuple[ParleyChoice | None, ...]":
        """The round buttons as typed choices, in their order (None for a word not known)."""
        return tuple(parley_choice(o) for o in self.options)

    @property
    def picked(self) -> "ParleyChoice | None":
        """The marked round button, typed."""
        return parley_choice(self.selected) if self.selected else None


@dataclass(frozen=True)
class PickList:
    """A list on the page where the player ticks rows: advances, units, cities, the third parties of a proposal.

    A row is ticked and unticked by clicking it. The game says which rows are ticked the way it says it to the
    player: a ticked row is written against its highlight, in white where the others are black."""
    heading: str                                  # as the window writes it: "Pick Advance(s)", "Pick City(s) to Cede"
    rows: tuple[str, ...]                         # as the window writes them
    picked: tuple[str, ...] = ()                  # the rows standing highlighted
    rules: "Rulebook | None" = field(default=None, repr=False, compare=False)

    @property
    def kind(self) -> PickKind | None:
        """What the list holds; None for a heading of a scenario's own."""
        return next((k for k in PickKind if self.heading.strip() == k.value), None)

    def item(self, row: str) -> "Advance | People | UnitType | str | None":
        """What a row names: an Advance, a People (an enemy), a unit type, a city's name - None where the rules do
        not name it."""
        if self.rules is None:
            return None
        text = row.split("  ")[0].strip()
        if self.kind is PickKind.ADVANCES:
            return self.rules.advance_named(text)
        if self.kind is PickKind.ENEMIES:
            return self.rules.people_named(text.removeprefix("the ").strip())
        if self.kind is PickKind.UNITS:
            return self.rules.unit_type(text.split(" (")[0].strip())
        if self.kind in (PickKind.CITIES_TO_CEDE, PickKind.CITIES_DESIRED):
            return text                           # a city: its own name
        return None

    @property
    def items(self) -> "tuple[Advance | People | UnitType | str | None, ...]":
        return tuple(self.item(r) for r in self.rows)

    @property
    def picked_items(self) -> "tuple[Advance | People | UnitType | str | None, ...]":
        return tuple(self.item(r) for r in self.picked)

    def row_of(self, item: "Advance | People | UnitType | str") -> str:
        """The row that names the item (the first, for a unit type standing in several rows)."""
        found = next((r for r in self.rows if self.item(r) == item), None)
        if found is None:
            raise PlanRejected(f"{item} is not in the list: {list(self.rows)}")
        return found


@game_words(Fit.LINE)
class ParleyButton(Enum):
    """The negotiation window's buttons, by what they do; the value is the button's word."""
    CONTINUE = "Continue"
    TRANSMIT = "Transmit Offer"
    ACCEPT = "Accept Offer"
    DECLINE = "No Thanks"
    COUNTER = "Make Counter Offer"
    NEVER_MIND = "Never Mind"
    INTELLIGENCE = "Check Intelligence"
    REVEAL = "Reveal Unit/City Information"
    END = "End Negotiations"


@game_words(Fit.LINE)
class ParleyAction(Enum):
    """The first page's choices ("Pick an Action:"); the value is the round button's word."""
    OFFER_TREATY = "Offer Treaty"
    OFFER_PROPOSAL = "Offer Proposal"
    OFFER_GIFT = "Offer Gift"
    BARTER = "Barter"
    MAKE_THREAT = "Make Threat"


@dataclass(frozen=True)
class ParleyPress:
    """One way on from a negotiation window as read: a button it shows, minted by the `Parley` (`talk.accept`,
    `talk.press(ParleyButton.CONTINUE)`), bound to that reading of the window - pressed on another, it is refused."""
    button: ParleyButton
    actions: tuple[str, ...]                      # the window's buttons when it was minted: the reading it belongs to

    def __str__(self) -> str:
        return self.button.value


@dataclass(frozen=True)
class Parley:
    """The negotiation window between two human players ("Negotiating with the Aztecs (Neutral)").

    The one who asked for the audience builds an offer step by step: mark a choice (`columns`), tick what belongs to
    it (`lists`), press Continue, and at the end Transmit Offer. The counterpart sees the offer in `message` and
    presses Accept Offer, No Thanks or Make Counter Offer - the last hands the building over to them, on the same
    pages. Which buttons exist right now is in `actions`; End Negotiations is always there. Beside the bidding runs
    a written conversation: `log` is what has been said, and `say()` adds to it."""
    counterpart: People | None                    # None: the window's title named no one we could read
    mood: Attitude | None                         # from the window's title ("... (Neutral)")
    status: tuple[str, ...]                       # the text in the window: "Pick an Action:", "Waiting for Roman offer..."
    message: str                                  # the box at the top: the offer we received, or the echo of our own
    choices: tuple[str, ...]                      # every round button on the page, the columns one after another
    selected: str | None                          # what is marked in the first column
    actions: tuple[str, ...]                      # "Continue", "Transmit Offer", "Accept Offer", "No Thanks" ...
    amount: int | None = None                     # the amount field ("Amount to Offer:") when the page has one, else None
    columns: tuple[Column, ...] = ()              # the round buttons grouped as they stand on the screen
    lists: tuple[PickList, ...] = ()              # the lists to tick rows in
    log: str = ""                                 # the written conversation, both sides' lines
    rules: "Rulebook | None" = field(default=None, repr=False, compare=False)   # to name the offer's advances and peoples
    towns: "TownLookup | None" = field(default=None, repr=False, compare=False)  # ... and its cities
    greyed: tuple[str, ...] = ()                  # the buttons among `actions` drawn greyed out: they take no click.
                                                  # Accept Offer is greyed where we cannot hand over what the offer
                                                  # asks (an advance we do not know); only it and Transmit are read

    @property
    def offer(self) -> Offer | None:
        """The offer in `message` as a typed object: kind, treaty, what is given and what is asked. None = no offer in the box."""
        return parse_offer(self.message, self.rules, self.towns)

    @property
    def buttons(self) -> frozenset[ParleyButton]:
        """The buttons that take a click right now, by what they do (a greyed one is left out)."""
        return frozenset(b for b in ParleyButton if b.value in self.actions and b.value not in self.greyed)

    def press(self, button: ParleyButton) -> ParleyPress:
        """The press of `button`, where the window shows it and does not grey it out: `NotOffered` otherwise."""
        if button not in self.buttons:
            raise NotOffered(f"{button.value!r} is not offered by the window right now: {list(self.actions)}"
                             + (f" (greyed: {list(self.greyed)})" if self.greyed else ""))
        return ParleyPress(button, self.actions)

    def _maybe(self, button: ParleyButton) -> ParleyPress | None:
        return ParleyPress(button, self.actions) if button in self.buttons else None

    @property
    def accept(self) -> ParleyPress | None:
        """Accept Offer, where an offer stands."""
        return self._maybe(ParleyButton.ACCEPT)

    @property
    def decline(self) -> ParleyPress | None:
        """No Thanks, where an offer stands."""
        return self._maybe(ParleyButton.DECLINE)

    @property
    def counter(self) -> ParleyPress | None:
        """Make Counter Offer: the building of the offer passes to us."""
        return self._maybe(ParleyButton.COUNTER)

    @property
    def go_on(self) -> ParleyPress | None:
        """Continue, to the next page of the offer being built."""
        return self._maybe(ParleyButton.CONTINUE)

    @property
    def transmit(self) -> ParleyPress | None:
        """Transmit Offer: the offer built goes to the counterpart."""
        return self._maybe(ParleyButton.TRANSMIT)

    @property
    def end(self) -> ParleyPress:
        """End Negotiations: always there."""
        return ParleyPress(ParleyButton.END, self.actions)

    @property
    def waiting(self) -> bool:
        """The other side is building an offer ("Waiting for Roman offer..."), or answering ours ("Our offer has been
        transmitted. We await a reply.", where the page names no one)."""
        return any(s.strip().startswith((Phrase.WAITING_FOR, Phrase.OUR_OFFER_TRANSMITTED)) for s in self.status) \
            or self.message.startswith(Phrase.OUR_OFFER_TRANSMITTED)

    def offers(self, choice: "ParleyChoice") -> bool:
        """Whether a round button on the page means the choice."""
        return any(parley_choice(o) == choice for o in self.choices)

    @property
    def picked_action(self) -> ParleyAction | None:
        """The first page's choice that is marked, when it is one."""
        return next((a for a in ParleyAction if a.value == self.selected), None)

    @property
    def treaties(self) -> Mapping[Treaty, str]:
        """The treaties the page offers ("Cease Fire", "Peace Treaty", "Alliance"), each with its round button's word."""
        return {t: c for c in self.choices if (t := _PAGE_TREATIES.get(c)) is not None}

    @property
    def picked_treaty(self) -> Treaty | None:
        return _PAGE_TREATIES.get(self.selected or "")

    def column_of(self, choice: str) -> int:
        """Which column a choice stands in. Raises when the word stands in more than one (Barter)."""
        hits = [i for i, c in enumerate(self.columns) if choice in c.options]
        if len(hits) != 1:
            raise PlanRejected(f"{choice!r} does not single out a column: "
                               f"{[(i, c.heading) for i, c in enumerate(self.columns) if choice in c.options]}")
        return hits[0]


def _barter_kind(terms: Terms) -> Exchange:
    """What one side of a barter is made of - Barter's columns take one kind each: advances, gold or a map."""
    kinds = [kind for kind, has in ((Exchange.KNOWLEDGE, terms.advances), (Exchange.MONEY, terms.gold),
                                    (Exchange.MAPS, terms.maps)) if has]
    if len(kinds) != 1 or terms.units or terms.cities or terms.war_on or len(terms.maps) > 1:
        raise PlanRejected(f"a side of a barter is advances, gold or one map: {terms}")
    return kinds[0]


def _heading(window: "GameWindow", rect: tuple[int, int, int, int]) -> str:
    """The line the window writes above a group or a list - "Pick a gift to offer:", "Pick Advance(s)"."""
    x, y, w, _ = rect
    above = [e for e in window.texts
             if e["y"] + e["h"] <= y + _ROW_TOLERANCE and e["x"] < x + w and e["x"] + e["w"] > x]
    return max(above, key=lambda e: e["y"])["text"].strip() if above else ""


def _number(text: str) -> int:
    """The amount field's contents as a number; an empty field is 0."""
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else 0


_THIRD_PARTY = re.compile(r"^(?:At )?(?P<treaty>[A-Za-z][A-Za-z -]*?) with (?P<leader>.+) of the (?P<people>.*)$")
_PARLEY_TITLE = re.compile(r"^Negotiating with the (?P<people>.*) \((?P<mood>[^)]+)\)$")
_PARLEY_ACTIONS = tuple(b.value for b in ParleyButton)
#: the buttons read for being greyed out (Accept Offer on an offer we cannot meet); a greyed one is a scan of its
#: word's pixels, so the buttons a caller never presses blind (Continue, greyed while we wait) are not read
_GREYABLE = (ParleyButton.ACCEPT.value, ParleyButton.TRANSMIT.value)
_INK = 0x40                                       # a button's word is written in black; greyed, in 0x808080 on white
_PAGE_TREATIES: dict[str, Treaty] = {Line.CEASE_FIRE: Treaty.CEASE_FIRE, Line.PEACE_TREATY: Treaty.PEACE,
                                     Line.ALLIANCE: Treaty.ALLIANCE, Line.STRATEGIC_ALLIANCE: Treaty.ALLIANCE}
_AMOUNT_FIELD_MAX_WIDTH = 150
_LIST_MIN_HEIGHT = 60                             # a list box is taller than a row of round buttons
_ROW_TOLERANCE = 6                                # two drawings this close in y stand on the same row
_SCROLL_WAIT = 0.08                               # a list's scrollbar dragged: the move reaches the game in its own time
_PICKED = 0xFFFFFF                                # a ticked row is written in white against its highlight
LISTEN_LINES = 30                                 # the counterpart's lines acknowledged in a row before giving up
#: after a click the window is redrawn; the game says when it has finished (IDLE), which beats guessing a pause
_SETTLE_MS, _SETTLE_WAIT, _SETTLE_MIN = 100, 3.0, 0.1


def _after_clicking(p: "Player") -> None:
    """Waits for the negotiation window to have been redrawn: a moment for the click to arrive, then until the game
    has stopped working on it."""
    time.sleep(_SETTLE_MIN)
    p.client.settled(_SETTLE_MS, _SETTLE_WAIT)
_PARLEY_CHAT = (Line.SEND, Line.CLEAR)                  # free text beside the bidding (like Chat with Kings)
#: the replies to a request for an audience with a human player
#: the counterpart's answer to a request for negotiation: granted, sent away, cancelled, or busy with another

_PARLEY_REPLIES: dict[str, bool] = {Section.PARLEYOK: True, Section.PARLEYGOAWAY: False, Section.PARLEYCANCEL: False,
                                    Section.PARLEYBUSY: False}

#: a row of the Foreign Minister's list; a power we only have contact with has no treaty word ("(Cordial, 405 Gold)").
#: A tribe named blank leaves its row "King Tokugawa of the  (Enthusiastic, Peace, No Embassy)": the people's word may
#: be empty, and the row's leader is what tells it apart (`Rulebook.people_told`).
_ROW = re.compile(r"^(?P<leader>.+) of the (?P<people>.*) \((?P<attitude>[^,]+), (?:(?P<treaty>[^,]+), )?(?P<rest>[^)]+)\)$")
# "(Enthusiastic, Peace)" - and "(Neutral)" alone where no treaty stands (contact without one: replayb237's Romans)
_HEAD = re.compile(r"^(?P<leader>.+) of the (?P<people>.*) \((?P<attitude>[^,)]+)(?:, (?P<treaty>[^)]+))?\)$")
_TITLE = re.compile(r"^(?P<mood>\S+) (?P<people>.*) Emissary$")
#: a unit given in an audience: the city it comes from ("Select Source City For Gift"), then the unit
_GIFT_PICKERS, _UNIT_PICKER = ("MILITARYSOURCE",), "Select unit to offer "
_MINISTER, _REPORT_TITLE = ("REPORTFOREIGN", "REPORTFOREIGNMULTI"), "FOREIGN MINISTER - Intelligence Report"   # MULTI = network game
_SET_ATTITUDE, _ATTITUDE = "Set Attitude", "ATTITUDEMULTI"   # our own attitude towards a power; network games only


class ForeignOffice:
    def __init__(self, player: "Player"):
        self._p = player

    # --- read ------------------------------------------------------------------
    @action(ActionKind.FOREIGN_MINISTER)
    def foreign_minister(self) -> ForeignAffairs:
        """Opens Advisors → Foreign Minister, reads the list and closes it again. Without contacts: an empty list."""
        try:
            d = self._open_minister()
        except NoContacts as e:
            return ForeignAffairs(None, None, ())
        affairs = self._affairs(d)
        self._p.answer(button=Line.CANCEL)
        return affairs

    @action(ActionKind.INTELLIGENCE)
    def intelligence(self, people: People) -> IntelligenceReport:
        """Foreign Minister → Check Intelligence. Requires an embassy with `people`."""
        d = self._open_minister()
        row = self._row(d, people)
        # by the people, not the row: a row without a treaty word ("... of the Zulus (Uncooperative, No Embassy)",
        # a player never met in a network game) is no relation, and the rows after it would be one off
        relation = next((r for r in self._affairs(d).relations if r.people == people), None)
        if relation is None or not relation.embassy:
            self._p.answer(button=Line.CANCEL)
            raise PlanRejected(f"no embassy with {people}: the game shows no intelligence report")
        self._p.answer(option=row, button=Line.CHECK_INTELLIGENCE)
        window = self._wait(lambda: next((w for w in self._p.windows() if w.title == _REPORT_TITLE), None))
        if window is None:
            raise Civ2Error("timed out waiting for the intelligence report")
        report = self._report(window.lines(), people)
        self._p.click_control(window, Line.CLOSE)
        self._p.wait_gone(window.hwnd)
        # the report closed, the game puts the minister's list up again: closed too, as a player would (left standing,
        # the bot's next look took it for a question of the game's - 15 to 37 a match answered blind)
        back = self._wait(lambda: q if (q := self._p.dialog()) is not None and q.section in _MINISTER else None, 1.5)
        if back is not None:
            self._p.answer(button=Line.CANCEL)
            self._p.wait_dialog_gone(back.section)
        return report

    def attitude_towards(self, people: People) -> Attitude | None:
        """Our own attitude towards a power, as the Foreign Minister's *Set Attitude* shows it.

        The button stands in network games only: it is where a player says how their realm is to behave towards a
        counterpart. Reading it leaves it as it stands."""
        d = self._attitude_dialog(people)
        marked = Attitude.from_label(d.options[d.selected]) if 0 <= d.selected < len(d.options) else None
        self._p.answer(button=Line.CANCEL)
        self._p.wait_dialog_gone()
        return marked

    @action(ActionKind.ATTITUDE)
    def set_attitude(self, people: People, attitude: Attitude) -> Attitude:
        """Sets our attitude towards a power to one of the nine the dialog offers, and reads it back."""
        d = self._attitude_dialog(people)
        if attitude.value not in d.options:
            self._p.answer(button=Line.CANCEL)
            raise PlanRejected(f"{attitude.value!r} is not offered: {d.options}")
        self._p.answer(option=attitude.value, button=Line.OK)
        self._p.wait_dialog_gone()
        self._p.client.settled(_SETTLE_MS, _SETTLE_WAIT)
        now = self.attitude_towards(people)
        if now is not attitude:
            raise Civ2Error(f"the attitude became {now!r}, not {attitude!r}")
        return attitude

    def _attitude_dialog(self, people: People) -> "Dialog":
        d = self._open_minister()
        if _SET_ATTITUDE not in d.buttons:
            self._p.answer(button=Line.CANCEL)
            raise PlanRejected("the Foreign Minister offers no Set Attitude: that button stands in network games only")
        self._p.answer(option=self._row(d, people), button=_SET_ATTITUDE)
        end = time.time() + 5
        while time.time() < end:
            nxt = self._p.dialog()
            if nxt is not None and nxt.section == _ATTITUDE:
                return nxt
            time.sleep(0.05)
        raise Civ2Error("timed out waiting for the attitude dialog")

    # --- converse ----------------------------------------------------------------
    def current(self) -> Audience | None:
        """The conversation in progress – also when the counterpart took the initiative. None if no emissary is waiting."""
        d = self._p.dialog()
        if d is None or not _TITLE.match(d.title):
            return None
        return self._listen(d, ())

    @action(ActionKind.AUDIENCE_REQUEST)
    def request_audience(self, people: People) -> Audience:
        """Foreign Minister → Send Emissary. The counterpart may refuse to receive us; then the conversation is over at once."""
        d = self._open_minister()
        self._p.answer(option=self._row(d, people), button=Line.SEND_EMISSARY)
        first = self._wait(lambda: self._emissary_dialog())
        if first is None:
            return Audience(people, None, (), "", (), "")
        return self._listen(first, (), people)

    @action(ActionKind.AUDIENCE_SAY)
    def say(self, audience: Audience, choice: "Reply | Answer | str") -> Audience:
        """Picks a line - a `Reply` of our turn to speak, an `Answer` of the audience's question (`ChooseAdvanceTaken`,
        `EnemyToAttack` ...), or a line by its text (or an unambiguous fragment) - and listens until the counterpart
        awaits the next reply or the conversation is over."""
        d = self._p.dialog()
        if d is None or d.section != audience.topic or tuple(d.options) != audience.choices:
            raise StaleSnapshot("the conversation is no longer where the snapshot was taken: the state changed between reading and acting; read again")
        if isinstance(choice, Reply):
            menu = audience.question
            if not isinstance(menu, ReplyToEmissary) or choice not in menu.replies:
                raise PlanRejected(f"{choice} is not a line here: {list(audience.choices)}")
            choice = audience.choices[menu.replies[choice]]
        elif isinstance(choice, Answer):
            if choice.topic != audience.topic or choice.option is None or not 0 <= choice.option < len(audience.choices):
                raise PlanRejected(f"{choice!r} does not answer this line of the audience: {list(audience.choices)}")
            choice = audience.choices[choice.option]
        if choice not in audience.choices:
            choice = audience.choice(choice)
        self._p.answer(option=audience.choices.index(choice))
        answered = (d.section, d.title, tuple(d.options))

        def following() -> "Dialog | None":             # not the dialog just answered, while it is on its way out
            nxt = self._emissary_dialog()
            return nxt if nxt is not None and (nxt.section, nxt.title, tuple(nxt.options)) != answered else None
        nxt = self._wait(following, timeout=4.0) or self._emissary_dialog()   # ... or the same one, back again
        if nxt is None:
            return Audience(audience.people, audience.mood, (), "", (), "")
        return self._listen(nxt, (), audience.people, audience.mood)

    @action(ActionKind.AUDIENCE_END)
    def end(self, audience: Audience) -> Audience:
        """Ends politely if the game offers it ("Consider this discussion complete." / "Never mind.")."""
        while not audience.is_over:
            out = next((c for c in audience.choices if "discussion complete" in c or c == "Never mind."), None)
            if out is None:
                raise PlanRejected(f"the conversation cannot be ended from here: {list(audience.choices)}")
            audience = self.say(audience, out)
        return audience

    # --- negotiation with a human player -----------------------------------------------
    @action(ActionKind.PARLEY_REQUEST)
    def request_parley(self, people: People, timeout: float = 60) -> Parley | None:
        """Foreign Minister → Send Emissary to a human player. The counterpart gets the question as a `Decision` with the
        topic PARLEYREQUEST ("Go away" / "Granted"). Returns the negotiation window, or None if we were turned away
        (sent away, or busy negotiating with another: PARLEYBUSY). Where the counterpart's own request for the same
        talk is already here - two requests crossing - it is granted instead: the talk both sides want.

        A second parley between the same two seats in one turn never opens (measured between two human seats): asked
        by the same side again, the counterpart grants it, PARLEYCANCEL follows at once and None comes back - and the
        side that granted is left in a window waiting for an offer that never comes, which it must end itself; asked
        by the other side, the request is turned away (PARLEYGOAWAY) some 15 s later. The talk opens normally the
        next turn: a caller asks again in a later turn, and ends at once a window waiting on a people it has already
        talked with this turn."""
        crossing, talk = self._grant_crossing(people, timeout)
        if crossing:
            return talk
        try:
            d = self._open_minister()
        except (Civ2Error, PlanRejected):
            crossing, talk = self._grant_crossing(people, timeout)   # theirs arrived while the minister was asked for
            if crossing:
                return talk
            raise
        self._p.answer(option=self._row(d, people), button=Line.SEND_EMISSARY)
        end = time.time() + timeout
        minister_gone = False
        while time.time() < end:
            d2 = self._p.dialog()
            if d2 is None or d2.section not in _MINISTER:
                minister_gone = True
            elif minister_gone:
                # the Foreign Minister back without an answer: the request never went out (the counterpart's own
                # request crossing ours) - as good as turned away
                self._p.answer(button=Line.CANCEL)
                return None
            if d2 is not None and d2.section in _PARLEY_REPLIES:
                granted = _PARLEY_REPLIES[d2.section]
                self._p.answer(button=Line.OK)
                if not granted:
                    self._leave_minister()
                    return None
            elif d2 is not None and d2.section != Section.PARLEYWAITING and _TITLE.match(d2.title):
                raise PlanRejected(f"{people} is controlled by the game, not by a human; use request_audience()")
            elif self._parley_window() is not None:
                return self.parley()
            time.sleep(0.1)
        waiting = self._p.dialog()
        if waiting is not None and waiting.section == Section.PARLEYWAITING:
            self._p.answer(button=Line.CANCEL)
        return None

    def parley(self) -> Parley | None:
        """The negotiation in progress (Attention.PARLEY), or None."""
        window = self._parley_window()
        if window is None:
            return None
        m = _PARLEY_TITLE.match(window.title)
        labels = [c for c in window.controls if c.label]
        picked = [c for c in labels if c.label not in _PARLEY_ACTIONS + _PARLEY_CHAT]
        boxes = [c for c in picked if c.rect[3] >= _LIST_MIN_HEIGHT]   # a list stands taller than a row of buttons
        buttons = [c for c in picked if c not in boxes]
        fields = sorted((w for w in self._p.client.windows() if w["class"] == "MSEditBoxClass" and w["parent"] == window.hwnd),
                        key=lambda w: w["rect"][1])
        small = [w for w in fields if w["rect"][2] < _AMOUNT_FIELD_MAX_WIDTH]      # the amount field is small; the others are text boxes
        wide = [w for w in fields if w not in small]
        message = self._p.client.window_text(wide[0]["hwnd"]).strip() if len(wide) > 2 else ""
        amount = _number(self._p.client.window_text(small[0]["hwnd"])) if small else None
        log = self._p.client.window_text(wide[-1]["hwnd"]).replace("\x1e", "\n").strip() if wide else ""
        columns = self._columns(window, buttons)
        lists = tuple(self._list(window, c) for c in sorted(boxes, key=lambda c: c.rect[0]))
        rules = self._p.rulebook
        greyed = tuple(c.label for c in labels if c.label in _GREYABLE and self._greyed(c))
        return Parley((self._people_told(m["people"]) or People.named(m["people"])) if m else None,
                      Attitude.from_label(m["mood"]) if m else None,
                      tuple(window.lines()[1:]), message,
                      tuple(o for c in columns for o in c.options), columns[0].selected if columns else None,
                      tuple(c.label for c in labels if c.label in _PARLEY_ACTIONS), amount, columns, lists, log, rules,
                      self._p.town_lookup(), greyed)

    def _greyed(self, button: "Control") -> bool:
        """Whether a button's word is drawn greyed out, as the player sees a button that takes no click: no stroke of
        it in black. The word's middle rows are scanned and the first dark point settles it."""
        drawn = self._p.client.screen_text(button.hwnd)
        if not drawn:
            return False
        e = drawn[0]
        for y in (e["y"] + e["h"] // 2, e["y"] + e["h"] // 2 - 3):
            for x in range(e["x"], e["x"] + e["w"]):
                colour = self._p.client.pixel(button.hwnd, x, y)
                if max(colour >> 16, (colour >> 8) & 0xFF, colour & 0xFF) < _INK:
                    return False
        return True

    def _columns(self, window: "GameWindow", buttons: "list[Control]") -> tuple[Column, ...]:
        """The round buttons as they stand on the screen: one column per group, left to right, each read top down."""
        groups: "dict[int, list[Control]]" = {}
        for c in buttons:
            groups.setdefault(c.rect[0], []).append(c)
        columns = []
        for x in sorted(groups):
            rows = sorted(groups[x], key=lambda c: c.rect[1])
            marked = self._p.client.selected(rows[0].hwnd)
            rect = (x, rows[0].rect[1], rows[0].rect[2], rows[-1].rect[1] + rows[-1].rect[3] - rows[0].rect[1])
            columns.append(Column(_heading(window, rect), tuple(c.label for c in rows),
                                  rows[marked].label if 0 <= marked < len(rows) else None))
        return tuple(columns)

    def _list(self, window: "GameWindow", box: "Control") -> PickList:
        """One list as it stands: what it offers, and what is ticked in it - every row, where the list is longer than
        its box: the scrollbar beside it is dragged a page at a time, as a player scrolls to read it, and put back."""
        bar = self._bar_beside(window, box)
        if bar is None:
            rows = self._row_positions(box.hwnd)
            return PickList(_heading(window, box.rect), tuple(text for _, text, _ in rows),
                            tuple(text for _, text, picked in rows if picked), self._p.rulebook)
        start, low, high = self._p.client.scrollbar(bar.hwnd)
        found: dict[int, tuple[str, bool]] = {}
        position = low
        while True:
            self._scroll_list(bar, position)
            seen = self._row_positions(box.hwnd)
            found.update({position + i: (text, picked) for i, (_, text, picked) in enumerate(seen)})
            if position >= high or not seen:
                break
            position = min(high, position + len(seen))
        self._scroll_list(bar, start)
        every = [found[i] for i in sorted(found)]
        return PickList(_heading(window, box.rect), tuple(text for text, _ in every),
                        tuple(text for text, picked in every if picked), self._p.rulebook)

    def _bar_beside(self, window: "GameWindow", box: "Control") -> "Control | None":
        """The scrollbar standing against a list's right edge, where the list is longer than its box."""
        x, y, w, _ = box.rect
        return next((c for c in window.controls if c.kind is ControlKind.SCROLLBAR
                     and abs(c.rect[0] - (x + w)) <= 2 and abs(c.rect[1] - y) <= 2), None)

    def _scroll_list(self, bar: "Control", position: int) -> None:
        """Drags a list's scrollbar to `position` and waits for the rows to be drawn again."""
        if self._p.client.scrollbar(bar.hwnd)[0] == position:
            return
        self._p.client.scroll(bar.hwnd, position)
        time.sleep(_SCROLL_WAIT)                         # the drag arrives in the game's own time; then the redraw
        self._p.client.settled(_SETTLE_MS, _SETTLE_WAIT)

    def _row_positions(self, hwnd: int) -> "list[tuple[tuple[int, int], str, bool]]":
        """Each row as ((x, y) to click, the whole line's text, whether it stands highlighted). A row written over
        (the list scrolled: a shorter word drawn where a longer one stood) is the last word drawn there - the screen's
        record keeps the earlier one where the new one does not cover it."""
        drawn: "list[ScreenText]" = []
        for e in self._p.client.screen_text(hwnd, sort=False):          # in the order drawn
            drawn = [d for d in drawn if abs(d["y"] - e["y"]) > _ROW_TOLERANCE
                     or d["x"] + d["w"] <= e["x"] or e["x"] + e["w"] <= d["x"]]
            drawn.append(e)
        rows: "list[list[ScreenText]]" = []
        for e in sorted(drawn, key=lambda e: (e["y"], e["x"])):
            if rows and abs(rows[-1][0]["y"] - e["y"]) <= _ROW_TOLERANCE:
                rows[-1].append(e)
            else:
                rows.append([e])
        return [((r[0]["x"] + 4, r[0]["y"] + r[0]["h"] // 2), "  ".join(e["text"] for e in r),
                 all(e["colour"] == _PICKED for e in r)) for r in rows]

    @action(ActionKind.PARLEY_AMOUNT)
    def parley_amount(self, parley: Parley, amount: int) -> Parley:
        """Types an amount into the page's amount field (e.g. after Offer Gift → Offer Money)."""
        window = self._parley_window()
        if window is None or parley.amount is None:
            raise PlanRejected("this page has no amount field")
        if amount < 0:
            raise PlanRejected("the amount cannot be negative")
        field = next(w for w in self._p.client.windows() if w["class"] == "MSEditBoxClass" and w["parent"] == window.hwnd
                     and w["rect"][2] < _AMOUNT_FIELD_MAX_WIDTH)
        self._p.client.click(field["hwnd"])
        time.sleep(0.15)
        if not self._p.client.has_focus(field["hwnd"]):  # End and the digits must never reach the map as orders
            raise Civ2Error("the amount field does not have the focus")
        self._p.client.key(0x23)                         # End
        self._p.client.text("\b" * (len(str(parley.amount)) + 2) + str(amount), into=field["hwnd"], strict=True)
        self._p.client.settled(_SETTLE_MS, _SETTLE_WAIT)          # the field is redrawn as it is typed in
        now = self.parley()
        if now is None or now.amount != amount:
            raise Civ2Error(f"the amount became {now.amount if now else None!r}, not {amount}")
        return now

    @action(ActionKind.PARLEY_CHOOSE)
    def parley_choose(self, parley: Parley, choice: "ParleyChoice | str", column: int | None = None) -> Parley:
        """Marks a choice on the current page (then press Continue or Transmit Offer with `parley_press`).

        `Barter` writes the same words in both its columns - what we offer and what we ask for - so a choice there
        is named by its column as well (`Parley.column_of` where the word stands in only one)."""
        if isinstance(choice, ParleyAction):
            word = choice.value
        elif isinstance(choice, Treaty):
            found = parley.treaties.get(choice)
            if found is None:
                raise PlanRejected(f"the page offers no {choice.value}: {list(parley.choices)}")
            word = found
        elif isinstance(choice, (Exchange, MapScope, Request)):
            words = [o for o in parley.choices if parley_choice(o) == choice]
            if not words:
                raise PlanRejected(f"the page offers no {choice.value}: {list(parley.choices)}")
            word = words[0]
        else:
            word = choice
        if column is None and parley.columns:
            column = parley.column_of(word)
        allowed = parley.columns[column].options if column is not None and column < len(parley.columns) else parley.choices
        return self._parley_click(parley, word, allowed, column=column)

    @action(ActionKind.PARLEY_PICK)
    def parley_pick(self, parley: Parley, row: "str | Advance | People | UnitType", which: int = 0, picked: bool = True) -> Parley:
        """Ticks a row in one of the page's lists, or unticks it with `picked=False`.

        The click is a toggle, so the row is clicked until it stands as asked and the result is read back from the
        highlight - saying "tick this" twice leaves it ticked, as it should."""
        if not isinstance(row, str) or (which < len(parley.lists) and row not in parley.lists[which].rows
                                        and parley.lists[which].kind in (PickKind.CITIES_TO_CEDE, PickKind.CITIES_DESIRED)):
            row = parley.lists[which].row_of(row) if which < len(parley.lists) else str(row)
        window = self._parley_window()
        now = self.parley()
        if window is None or now is None or [l.rows for l in now.lists] != [l.rows for l in parley.lists]:
            raise StaleSnapshot("the negotiation is no longer where the snapshot was taken: the state changed between reading and acting; read again")
        if which >= len(now.lists) or row not in now.lists[which].rows:
            raise PlanRejected(f"{row!r} is not a row in the list right now: "
                               f"{list(now.lists[which].rows) if which < len(now.lists) else []}")
        box = sorted((c for c in window.controls if c.label and c.rect[3] >= _LIST_MIN_HEIGHT),
                     key=lambda c: c.rect[0])[which]
        bar = self._bar_beside(window, box)
        if bar is not None:                              # scrolled until the row stands in the box
            _, low, high = self._p.client.scrollbar(bar.hwnd)
            self._scroll_list(bar, max(low, min(high, now.lists[which].rows.index(row))))
        for _ in range(3):
            seen = {text: (pos, ticked) for pos, text, ticked in self._row_positions(box.hwnd)}
            if row not in seen:
                raise Civ2Error(f"{row!r} would not scroll into view")
            if seen[row][1] == picked:
                # read back from the row itself: the rest of the window stands as `now` read it (a long list
                # read again is a scroll through every page of it)
                was = now.lists[which]
                ticked = tuple(r for r in was.rows if r == row and picked or r != row and r in was.picked)
                lists = now.lists[:which] + (replace(was, picked=ticked),) + now.lists[which + 1:]
                return replace(now, lists=lists, greyed=tuple(c.label for c in window.controls
                                                              if c.label in _GREYABLE and self._greyed(c)))
            self._p.client.click(box.hwnd, *seen[row][0])
            _after_clicking(self._p)
        raise Civ2Error(f"{row!r} would not stay {'ticked' if picked else 'unticked'}")

    @action(ActionKind.PARLEY_SAY)
    def parley_say(self, parley: Parley, text: str) -> Parley:
        """Writes a line in the negotiation's own conversation and sends it. It reaches the counterpart's `log`."""
        window = self._parley_window()
        now = self.parley()
        if window is None or now is None:
            raise StaleSnapshot("the negotiation is over: the state changed between reading and acting; read again")
        if Line.SEND not in [c.label for c in window.controls]:
            raise PlanRejected("this negotiation offers no written conversation")
        fields = sorted((w for w in self._p.client.windows() if w["class"] == "MSEditBoxClass" and w["parent"] == window.hwnd
                         and w["rect"][2] >= _AMOUNT_FIELD_MAX_WIDTH), key=lambda w: w["rect"][1])
        self._p.client.click(fields[-2]["hwnd"])                   # the line above the log is the one written in
        time.sleep(0.15)
        self._p.client.text(text, into=fields[-2]["hwnd"], strict=True)
        self._p.client.settled(_SETTLE_MS, _SETTLE_WAIT)
        self._p.client.click(window.control(Line.SEND).hwnd)
        _after_clicking(self._p)
        return self.parley() or now

    @action(ActionKind.PARLEY_PRESS)
    def parley_press(self, parley: Parley, action: "ParleyPress | ParleyButton | str") -> Parley | None:
        """Presses one of the window's buttons - a press the parley minted (`talk.accept`), a button by what it does,
        or its word. None when the negotiation is thereby over."""
        if isinstance(action, ParleyPress):
            if action.actions != parley.actions:
                raise StaleSnapshot("the press belongs to another reading of the negotiation window")
            action = action.button
        self._parley_click(parley, action.value if isinstance(action, ParleyButton) else action,
                           tuple(a for a in parley.actions if a not in parley.greyed))
        return self.parley()

    @action(ActionKind.PARLEY_BARTER)
    def parley_barter(self, parley: Parley, gives: Terms, wants: Terms) -> Parley:
        """Builds a barter, from the first page ("Pick an Action:", gone back to with Never Mind from the page the floor
        came on) to the page Transmit Offer sends - pressed by the caller (`parley_press(..., ParleyButton.TRANSMIT)`), who can read what the page holds first. Each side is one
        kind of thing, as Barter's two columns are one choice each: advances (Knowledge: one list of ours to offer,
        one of theirs to ask for), gold (Money: the amount field) or a map (Maps: the map's round button).

        The lists are the game's: what we offer from the advances we know; what we ask for from those we lack - with
        no embassy the game lists every one, and the counterpart's Accept Offer stays greyed where they lack what is
        asked (`Parley.greyed`)."""
        kinds = (_barter_kind(gives), _barter_kind(wants))
        if Exchange.MONEY == kinds[0] == kinds[1]:
            raise PlanRejected("gold for gold is no barter")
        talk = self.parley_choose(self._first_page(parley), ParleyAction.BARTER)
        talk = self.parley_press(talk, ParleyButton.CONTINUE) or talk
        roles = [c.role for c in talk.columns]
        if ColumnRole.OFFER not in roles or ColumnRole.IN_EXCHANGE not in roles:
            raise Civ2Error(f"Barter's columns are not on the page: {[c.heading for c in talk.columns]}")
        for role, kind in zip((ColumnRole.OFFER, ColumnRole.IN_EXCHANGE), kinds):
            talk = self.parley_choose(talk, kind, column=roles.index(role))
        talk = self.parley_press(talk, ParleyButton.CONTINUE) or talk
        lists = iter(range(len(talk.lists)))             # the lists left to right: ours before theirs
        for terms, kind, role in ((gives, kinds[0], ColumnRole.MAPS_TO_SHARE), (wants, kinds[1], ColumnRole.MAPS_DESIRED)):
            if kind is Exchange.KNOWLEDGE:
                which = next(lists, None)
                if which is None:
                    raise Civ2Error(f"no list of advances on the page: {talk.status}")
                for advance in terms.advances:
                    talk = self.parley_pick(talk, advance, which)
            elif kind is Exchange.MONEY:
                talk = self.parley_amount(talk, terms.gold)
            else:
                column = next((i for i, c in enumerate(talk.columns) if c.role is role), None)
                if column is None:
                    raise Civ2Error(f"no {role.value!r} on the page: {[c.heading for c in talk.columns]}")
                talk = self.parley_choose(talk, terms.maps[0], column=column)
        return talk

    @action(ActionKind.PARLEY_MAPS)
    def parley_map_exchange(self, parley: Parley, scope: MapScope) -> Parley:
        """Builds the proposal of a map exchange, the same map each way ("Let us exchange terrain maps."): Offer
        Proposal → Ask to Share Maps → the map, from the first page to the page Transmit Offer sends (pressed by the
        caller). An exchange of different maps, or of a map for something else, is a barter (`parley_barter`)."""
        talk = self.parley_choose(self._first_page(parley), ParleyAction.OFFER_PROPOSAL)
        talk = self.parley_press(talk, ParleyButton.CONTINUE) or talk
        talk = self.parley_choose(talk, Request.SHARE_MAPS)
        column = next((i for i, c in enumerate(talk.columns) if c.role is ColumnRole.MAPS_TO_SHARE), None)
        if column is None:
            raise Civ2Error(f"no maps to pick on the page: {[c.heading for c in talk.columns]}")
        return self.parley_choose(talk, scope, column=column)

    def _first_page(self, parley: Parley) -> Parley:
        """The page an offer is built from ("Pick an Action:"): where the floor came to us on another page (the one
        the last offer was made on, after an accept or a counter), Never Mind goes back to it."""
        if parley.columns and parley.columns[0].role is ColumnRole.ACTION:
            return parley
        if parley.waiting or ParleyButton.NEVER_MIND not in parley.buttons:
            raise PlanRejected(f"no offer can be built here: {parley.status}")
        self.parley_press(parley, ParleyButton.NEVER_MIND)
        page = self._wait(lambda: t if (t := self.parley()) is not None and t.columns
                          and t.columns[0].role is ColumnRole.ACTION else None)
        if page is None:
            raise Civ2Error("Never Mind did not lead back to the first page")
        return page

    def _parley_click(self, parley: Parley, label: str, allowed: tuple[str, ...],
                      column: int | None = None) -> Parley:
        window = self._parley_window()
        now = self.parley()
        if window is None or now is None or (now.choices, now.actions) != (parley.choices, parley.actions):
            raise StaleSnapshot("the negotiation is no longer where the snapshot was taken: the state changed between reading and acting; read again")
        if label not in allowed:
            raise PlanRejected(f"{label!r} is not offered by the GUI right now: {list(allowed)}")
        if column is not None and column < len(now.columns):         # the same word stands in both of Barter's columns
            xs = sorted({c.rect[0] for c in window.controls if c.label and c.rect[3] < _LIST_MIN_HEIGHT
                         and c.label not in _PARLEY_ACTIONS + _PARLEY_CHAT})
            found = next((c for c in window.controls if c.label == label and column < len(xs)
                          and c.rect[0] == xs[column]), None)
            if found is None:                            # the window changed under us (the other side broke off)
                raise StaleSnapshot(f"{label!r} no longer stands in column {column} of the negotiation window: read again")
            control = found
        else:
            control = window.control(label)
        if label in parley.choices:                      # a radio button only takes clicks on the ring itself, not on the text
            self._p.client.click(control.hwnd, 8, control.rect[3] // 2)
        else:
            self._p.client.click(control.hwnd)
        _after_clicking(self._p)
        return self.parley() or now

    def _parley_window(self) -> "GameWindow | None":
        return next((w for w in self._p.windows() if w.kind == "parley"), None)

    # --- internal ------------------------------------------------------------------
    def _listen(self, d: "Dialog", heard: tuple[str, ...], people: People | None = None, mood: "Attitude | None" = None) -> Audience:
        """Acknowledges the counterpart's lines (dialogs without choices) until we get the word or the conversation ends."""
        events: tuple[AnyEvent, ...] = ()
        towns = self._p.town_lookup()
        away = False
        for _ in range(LISTEN_LINES):                # a line whose acknowledgement is not taken stands for ever otherwise
            if m := _TITLE.match(d.title):
                # the title's adjective; where it tells no people apart (blank, two peoples'), the people the
                # audience was asked of
                if people is None or m["people"].strip() not in (people.plural, people.adjective):
                    people = self._people_told(m["people"]) or people or People.named(m["people"])
                mood = Attitude.from_label(m["mood"])
            if d.options:
                return Audience(people, mood, heard, " ".join(d.text), tuple(d.options), d.section,
                                parse_proposal(d.section, d.params, self._p.rulebook, towns), events, self._p.rulebook,
                                towns, sent_away=away)
            heard += (" ".join(d.text).replace("_", " "),)       # "_" is a hard space in GAME.TXT
            away = away or d.section == OUT_OF_PATIENCE
            event = parse_event(d.section, d.params, message=" ".join(d.text), rules=self._p.rulebook, towns=towns)
            events += (event,) if event is not None else ()
            self._p.answer(button=d.buttons[0])
            nxt = self._wait(lambda: self._emissary_dialog(), timeout=2.5)
            if nxt is None:
                return Audience(people, mood, heard, "", (), "", None, events, sent_away=away)
            d = nxt
        raise Civ2Error(f"the counterpart's lines did not end after {LISTEN_LINES}: {heard[-1:]}")

    def _emissary_dialog(self) -> "Dialog | None":
        """The conversation's dialog: the emissary's, or one of a gift's own pickers (the city a unit is given from,
        then the unit)."""
        d = self._p.dialog()
        return d if d is not None and (_TITLE.match(d.title) or d.section in _GIFT_PICKERS
                                       or d.title.startswith(_UNIT_PICKER)) else None

    def _grant_crossing(self, people: People, timeout: float) -> "tuple[bool, Parley | None]":
        """Where `people`'s own request for a negotiation is waiting for our answer, it is granted: (True, the talk).
        (False, None) where there is none."""
        theirs = self._p.decisions.pending()
        if theirs is None or theirs.topic != Section.PARLEYREQUEST or theirs.speaker != people:
            return False, None
        q = theirs.question
        self._p.decisions.decide(theirs, option=getattr(q, "grant", '"Granted"'))
        end = time.time() + timeout
        while time.time() < end:
            if self._parley_window() is not None:
                return True, self.parley()
            time.sleep(0.1)
        return True, None

    def _leave_minister(self, wait: float = 2.0) -> None:
        """Closes the Foreign Minister where the game shows it again after a request was turned away."""
        end = time.time() + wait
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section in _MINISTER:
                self._p.answer(button=Line.CANCEL)
                return
            time.sleep(0.1)

    def _open_minister(self) -> "Dialog":
        d = self._p.dialog()
        if d is not None and d.section not in _MINISTER:
            raise DecisionPending(f"the game is waiting for another decision ({d.section})")
        if d is None:
            try:
                self._p.clear_for("the Foreign Minister")
            except PlanRejected:
                d = self._p.dialog()                     # the minister itself, come up meanwhile, is what is wanted
                if d is None or d.section not in _MINISTER:
                    raise
        if d is None:
            if not self._p.can(Line.FOREIGN_MINISTER):
                raise PlanRejected("the Foreign Minister is not offered by the GUI right now")
            self._p.do(Line.FOREIGN_MINISTER)
            end = time.time() + 5
            d = self._p.dialog()
            while (d is None or d.section not in _MINISTER) and time.time() < end:
                if d is not None and d.section == Section.NOFOREIGN:   # "We have not yet made contact with other civilizations."
                    self._p.answer()
                    raise NoContacts(" ".join(d.text))
                if d is not None and d.section == Section.PARLEYREQUEST:   # another player's request came first
                    raise DecisionPending(f"the game is waiting for another decision ({d.section})")
                time.sleep(0.05)
                d = self._p.dialog()
            if d is None or d.section not in _MINISTER:
                raise Civ2Error("timed out waiting for the Foreign Minister")
        return d

    def _affairs(self, d: "Dialog") -> ForeignAffairs:
        powers = self._p.world.survey(with_map=False).powers
        rows = [m for m in map(_ROW.match, d.options) if m]
        relations = []
        met = [pw.people for pw in powers]
        for i, m in enumerate(rows):
            gold = re.match(r"(\d+) Gold", m["rest"])
            people = self._people_told(m["people"], m["leader"], met) or People.named(m["people"])
            civ = next((pw.civ for pw in powers if pw.people == people), None)
            relations.append(Relation(m["leader"], people, Attitude.from_label(m["attitude"]), Treaty.from_label(m["treaty"]) if m["treaty"] else Treaty.CONTACT,
                                      m["rest"] != "No Embassy", int(gold[1]) if gold else None, civ))
        standing = _STANDING.search(" ".join(d.text))
        power = next((p for p in PowerRank if standing and p.value == standing["power"]), None)
        reputation = next((r for r in Reputation if standing and r.value == standing["reputation"]), None)
        return ForeignAffairs(power, reputation, tuple(relations))

    def _people_told(self, word: str, leader: str = "", among: "list[People] | None" = None) -> People | None:
        """The people a row or a title names (`Rulebook.people_told`): among the powers met where they tell it, else
        among every people in play (an emissary at first contact comes before the contact is made)."""
        rules = self._p.rulebook
        if among is None:
            among = [pw.people for pw in self._p.world.survey(with_map=False).powers]
        return rules.people_told(word, leader, among) or rules.people_told(word, leader)

    def _row(self, d: "Dialog", people: People) -> int:
        met = [pw.people for pw in self._p.world.survey(with_map=False).powers]
        hits = [i for i, o in enumerate(d.options)
                if (m := _ROW.match(o)) and self._people_told(m["people"], m["leader"], met) == people]
        if len(hits) != 1:
            raise PlanRejected(f"the Foreign Minister does not know {people!r}: {d.options}")
        return hits[0]

    def _report(self, lines: list[str], people: People | None = None) -> IntelligenceReport:
        """The intelligence report's lines; `people` the one asked about (the report's head names it again, by a word
        that may tell no people apart: a tribe named blank, two named alike)."""
        head = next((m for m in map(_HEAD.match, lines) if m), None)
        if head is None:
            raise Civ2Error(f"cannot parse the intelligence report: {lines[:3]}")
        at = lines.index(head.string)
        rules = self._p.rulebook
        government = capital = researching = ""
        gold, advances = 0, []
        relations: list[ThirdPartyRelation] = []
        for line in lines[at + 2:]:
            if m := re.match(r"Government:\s+(.*?)\s+Capital:\s+(.*)", line):
                government, capital = m[1], m[2].strip()
            elif m := re.match(r"Treasury:\s+(\d+) Gold\s+Researching:\s+(.*)", line):
                gold, researching = int(m[1]), m[2].strip()
            elif m := _THIRD_PARTY.match(line):
                relations.append(ThirdPartyRelation(Treaty.from_label(m["treaty"]), m["leader"],
                                                    rules.people_told(m["people"], m["leader"]) or People.named(m["people"]), line))
            else:
                advances += [a.strip() for a in line.split("  ") if a.strip()]
        known = tuple(sorted((a for name in advances if (a := rules.advance_named(name)) is not None), key=lambda a: a.name))
        if people is None:
            people = rules.people_told(head["people"], head["leader"]) or People.named(head["people"])
        return IntelligenceReport(head["leader"], people, Attitude.from_label(head["attitude"]),
                                  Treaty.from_label(head["treaty"] or ""), Character.from_text(lines[at + 1].strip()),
                                  Government.from_label(government), self._p.town_lookup()(capital), gold,
                                  rules.advance_named(researching),
                                  tuple(relations), known)

    @staticmethod
    def _wait(probe: Callable[[], _T | None], timeout: float = 4.0) -> _T | None:
        end = time.time() + timeout
        while time.time() < end:
            found = probe()
            if found is not None:
                return found
            time.sleep(0.05)
        return None
