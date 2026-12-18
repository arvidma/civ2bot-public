"""Diplomatic proposals as typed objects: what the other party demands, what it offers, and which answer says yes.

The envoy's lines are templates in GAME.TXT ("... in exchange for %NUMBER0 gold in tribute."). The bot server hands out
the filled-in values (Decision.params), and here they become a Proposal: kind, amount, advance, which people it
concerns – and the index of the answer that accepts and the one that refuses the proposal, so that the bot need not
recognise English lines. Everything is written verbatim in the dialog's text; nothing new is revealed.

The same proposal can arrive two ways: during an audience we requested ourselves (Audience.proposal) and on the other
party's initiative during their turn (Decision.proposal). Answer with `p.diplomacy.say(audience, audience.choices[proposal.accept])`
and `p.decisions.decide(decision, option=proposal.accept)` respectively.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from .rulebook import Advance, People, Rulebook, UnitType
from .world import Town, TownLookup, Treaty
from .words import Fit, Phrase, Section, game_words


@game_words(Fit.LINE)
class Exchange(Enum):
    """What a gift, a barter or a threat is made of (the gift page's "Offer Knowledge", Barter's "Knowledge"), and
    what an audience's gift may be (GiftToOffer)."""
    KNOWLEDGE = "Knowledge"
    MONEY = "Money"
    UNITS = "Military Unit"
    TERRITORY = "Territory"
    MAPS = "Maps"


@game_words(Fit.PHRASE)
class Request(Enum):
    """What we ask of a counterpart: the negotiation window's proposal page and its treaty page's cancelling (the
    words are the window's), and an audience's "Pick a proposal to make:" (FavourToAsk)."""
    DECLARE_WAR = "Ask to Declare War"
    SHARE_MAPS = "Ask to Share Maps"
    CANCEL_TREATY = "Cancel Current Treaty"
    EXCHANGE_KNOWLEDGE = "Ask to Exchange Knowledge"   # an audience's offer; the window barters knowledge instead


class ProposalKind(Enum):
    TRIBUTE_DEMAND = "tribute demand"             # pay or take the consequences
    ADVANCE_DEMAND = "advance demand"             # hand over an advance or take the consequences
    ADVANCE_REQUEST = "advance request"           # a friendly request for an advance
    ADVANCE_EXCHANGE = "advance exchange"         # advance for advance
    ADVANCE_SALE = "advance sale"                 # they sell an advance
    TREATY = "treaty"                             # cease-fire, peace or alliance – see `treaty`
    JOIN_WAR = "join war"                         # declare war on `against` (often for payment)
    CANCEL_TREATY = "cancel treaty"               # break with `against`
    SWEETENER = "sweetener"                       # "throw in a little and we have a deal"
    MERCENARY = "mercenary"                       # their price for attacking `against` on our behalf
    WITHDRAW_TROOPS = "withdraw troops"           # withdraw the troops from `city`
    RANSOM = "ransom"                             # the barbarians demand ransom for `city`


@dataclass(frozen=True)
class Proposal:
    topic: str                                    # the dialog's section in GAME.TXT
    kind: ProposalKind
    accept: int                                   # index among the answer options that accepts the proposal
    refuse: int                                   # ... and the one that refuses it
    we_pay: int | None = None                     # gold
    we_teach: Advance | None = None
    they_pay: int | None = None
    they_teach: Advance | None = None
    treaty: Treaty | None = None                  # the treaty that follows from a yes
    against: People | None = None                 # the people it is aimed at
    city: Town | None = None                      # the city it is about (a ransom, troops to withdraw)

    @property
    def gives(self) -> "Terms":
        """What the proposer hands over, as an Offer's `Terms` - so that one valuation serves the AI's proposals and a
        human's offers: their gold, their advance, their arms against `against` (MERCENARY)."""
        return Terms(gold=self.they_pay or 0, advances=(self.they_teach,) if self.they_teach is not None else (),
                     war_on=(self.against,) if self.against is not None and self.kind is ProposalKind.MERCENARY else ())

    @property
    def wants(self) -> "Terms":
        """What the proposer asks of us, as `Terms`: our gold, our advance, our war on `against` (JOIN_WAR)."""
        return Terms(gold=self.we_pay or 0, advances=(self.we_teach,) if self.we_teach is not None else (),
                     war_on=(self.against,) if self.against is not None and self.kind is ProposalKind.JOIN_WAR else ())


_K = ProposalKind
_NO_YES, _YES_NO = (1, 0), (0, 1)                 # (accept, refuse)

#: section → (kind, (accept, refuse), field → placeholder or fixed value)
_TOPICS: dict[str, tuple[ProposalKind, tuple[int, int], dict[str, object]]] = {
    **{f"TRIBUTE{n}": (_K.TRIBUTE_DEMAND, _NO_YES, {"we_pay": "NUMBER0"}) for n in (0, 1, 2, 3, 8, 9)},
    **{f"TAKECIV{n}": (_K.ADVANCE_DEMAND, _NO_YES, {"we_teach": "STRING1"}) for n in (0, 1, 2, 8, 9)},
    Section.OVERABARREL: (_K.ADVANCE_DEMAND, _NO_YES, {"we_teach": "STRING1"}),
    Section.TECHGIFT: (_K.ADVANCE_REQUEST, _NO_YES, {"we_teach": "STRING1"}),
    Section.TECHGIFT2: (_K.ADVANCE_REQUEST, _NO_YES, {"we_teach": "STRING1"}),
    Section.EXCHANGE0: (_K.ADVANCE_EXCHANGE, _NO_YES, {"they_teach": "STRING1", "we_teach": "STRING3"}),
    Section.EXCHANGE1: (_K.ADVANCE_EXCHANGE, _NO_YES, {"they_teach": "STRING1", "we_teach": "STRING3"}),
    Section.SELLTECH: (_K.ADVANCE_SALE, _NO_YES, {"they_teach": "STRING1", "we_pay": "NUMBER0"}),
    Section.SELLTECH2: (_K.ADVANCE_SALE, _NO_YES, {"they_teach": "STRING1", "we_pay": "NUMBER0"}),
    Section.PROPOSEALLIANCE: (_K.TREATY, _YES_NO, {"treaty": Treaty.ALLIANCE}),
    Section.PROPOSEPEACE: (_K.TREATY, _YES_NO, {"treaty": Treaty.PEACE}),
    Section.PROPOSECEASE: (_K.TREATY, _YES_NO, {"treaty": Treaty.CEASE_FIRE}),
    Section.GRANTCEASE: (_K.TREATY, _YES_NO, {"treaty": Treaty.CEASE_FIRE}),
    Section.WALLCEASE: (_K.TREATY, _YES_NO, {"treaty": Treaty.CEASE_FIRE}),
    Section.GIVECIV: (_K.TREATY, _NO_YES, {"treaty": Treaty.CEASE_FIRE, "they_teach": "STRING1"}),
    Section.GIVECASH: (_K.TREATY, _NO_YES, {"treaty": Treaty.CEASE_FIRE, "they_pay": "NUMBER0"}),
    Section.GROVEL: (_K.TREATY, _NO_YES, {"treaty": Treaty.CEASE_FIRE, "they_pay": "NUMBER0"}),
    Section.CASHFORPEACE: (_K.TREATY, _NO_YES, {"treaty": Treaty.PEACE, "they_pay": "NUMBER0"}),
    Section.DEMANDHELP: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1"}),
    Section.HELPBONUS: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "they_pay": "NUMBER0"}),
    Section.CANCELTREATY2: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1"}),
    Section.CRUSADE: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "treaty": Treaty.ALLIANCE}),
    Section.JIHAD: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "treaty": Treaty.ALLIANCE}),
    Section.HELPME: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "they_pay": "NUMBER0", "treaty": Treaty.ALLIANCE}),
    Section.HELPMEINSTEAD: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "they_pay": "NUMBER0", "treaty": Treaty.ALLIANCE}),
    Section.HELPME2: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "they_pay": "NUMBER0", "they_teach": "STRING2",
                                       "treaty": Treaty.ALLIANCE}),
    Section.HELPMEINSTEAD2: (_K.JOIN_WAR, _NO_YES, {"against": "STRING1", "they_pay": "NUMBER0", "they_teach": "STRING2",
                                              "treaty": Treaty.ALLIANCE}),
    Section.CANCELTREATY0: (_K.CANCEL_TREATY, _NO_YES, {"against": "STRING1"}),
    Section.CANCELTREATY1: (_K.CANCEL_TREATY, _NO_YES, {"against": "STRING1"}),
    Section.PERHAPSTHROWIN0: (_K.SWEETENER, _NO_YES, {"we_pay": "NUMBER0"}),
    Section.PERHAPSTHROWIN1: (_K.SWEETENER, _NO_YES, {"we_pay": "NUMBER0"}),
    Section.PERHAPSSECRET0: (_K.SWEETENER, _NO_YES, {"we_teach": "STRING3"}),
    Section.PERHAPSSECRET1: (_K.SWEETENER, _NO_YES, {"we_teach": "STRING3"}),
    # the price of the treaty we proposed: "prove your worthiness by declaring war on our hated enemies the ..."
    Section.PERHAPSSOLIDARITY: (_K.JOIN_WAR, _NO_YES, {"against": "STRING4"}),
    Section.PERHAPSPROVEIT: (_K.JOIN_WAR, _NO_YES, {"against": "STRING4"}),
    Section.MERCENARY: (_K.MERCENARY, _NO_YES, {"against": "STRING1", "we_pay": "NUMBER0"}),
    Section.ETERNALALLIES: (_K.MERCENARY, _NO_YES, {"against": "STRING1", "we_pay": "NUMBER0"}),
    Section.VIOLATOR: (_K.WITHDRAW_TROOPS, _YES_NO, {"city": "STRING1"}),
    Section.VIOLATORS: (_K.WITHDRAW_TROOPS, _YES_NO, {"city": "STRING1"}),
    Section.RANSOMCITY: (_K.RANSOM, _NO_YES, {"city": "STRING1", "we_pay": "NUMBER0"}),
}

#: the sections that become proposals
PROPOSAL_TOPICS = frozenset(_TOPICS)


def parse_proposal(topic: str, params: Mapping[str, str | int], rules: Rulebook | None = None,
                   towns: TownLookup | None = None) -> Proposal | None:
    """The proposal behind a dialog, or None when the section is not a proposal, a value is missing, or an advance
    or a people is named that there are no rules (or no entry in them) for."""
    if topic not in _TOPICS:
        return None
    kind, (accept, refuse), spec = _TOPICS[topic]
    values: dict[str, Any] = {}
    for name, source in spec.items():
        if not isinstance(source, str):
            values[name] = source
            continue
        value = params.get(source)
        if value is None or value == "" or source.startswith("NUMBER") != isinstance(value, int):
            return None
        if name == "city":
            values[name] = (towns or Town)(str(value))
            continue
        if name in ("we_teach", "they_teach", "against"):
            if rules is None:
                return None
            entity = rules.advance_named(str(value)) if name != "against" else \
                (rules.people_in_slot(params, source) or rules.people_shown(str(value)))
            if entity is None:
                return None
            values[name] = entity
            continue
        values[name] = value
    return Proposal(topic, kind, accept, refuse, **values)


# --- offers between human players (the negotiation window) ---------------------------------
class OfferKind(Enum):
    TREATY = "treaty"                             # "We offer a cease fire." – see `treaty`
    CANCEL_TREATY = "cancel treaty"
    GIFT = "gift"                                 # only `gives`
    TRADE = "trade"                               # `gives` for `wants`
    DEMAND = "demand"                             # only `wants` ("We will agree not to crush you if ...")
    MAPS = "maps"                                 # mutual map exchange: the same MapScope in `gives` and `wants`
    JOINT_WAR = "joint war"                       # "Let us declare mutual war on ..." – see `gives.war_on`
    OTHER = "other"                               # a form we do not recognise; `text` applies


@game_words(Fit.LINE)
class MapScope(Enum):
    """How much of a map is shared, as the negotiation window's buttons word it."""
    ENTIRE = "Entire Map (Cities, Units)"
    TERRAIN_AND_CITIES = "Terrain and Cities Map"
    TERRAIN = "Terrain Map Only"


def map_scope(text: str) -> MapScope | None:
    """The map an offer's sentence or item names ("Let us exchange terrain and city maps.", "Maps of our entire
    territory."), or a button's word."""
    low = text.lower()
    if "entire" in low:
        return MapScope.ENTIRE
    if "terrain and cit" in low:
        return MapScope.TERRAIN_AND_CITIES
    if "terrain" in low:
        return MapScope.TERRAIN
    return None


@dataclass(frozen=True)
class Terms:
    """One side of an offer."""
    gold: int = 0
    advances: tuple[Advance, ...] = ()
    units: tuple[UnitType, ...] = ()              # the units handed over, by type
    cities: tuple[Town, ...] = ()                 # the cities ceded
    maps: tuple[MapScope, ...] = ()
    war_on: tuple[People, ...] = ()               # peoples to declare war on

    @property
    def is_empty(self) -> bool:
        return self == Terms()


@dataclass(frozen=True)
class Offer:
    """An offer as the other party sees it in the negotiation window's box, broken down. `text` is the box's wording."""
    kind: OfferKind
    treaty: Treaty | None
    gives: Terms                                  # what the offerer hands over
    wants: Terms                                  # what the offerer wants
    text: str


_TREATY_SENTENCES = {"we offer a cease fire.": Treaty.CEASE_FIRE, "we offer a peace treaty.": Treaty.PEACE,
                     "we offer a strategic alliance.": Treaty.ALLIANCE}
_CATEGORIES = (("declare war", "war_on"), ("knowledge", "advances"), ("advances", "advances"), ("funds", "gold"),
               ("money", "gold"), ("cities", "cities"), ("units", "units"), ("information", "maps"))


def parse_offer(text: str, rules: Rulebook | None = None, towns: TownLookup | None = None) -> Offer | None:
    """Parses the offer's text (the game's fixed phrases from LABELS.TXT: one heading per kind, the items indented under it).
    Forms read in play between two human seats (tools/parley_test.py): the treaty offers, a gift of money or knowledge,
    a barter of knowledge for knowledge, of knowledge for money ("        50 Gold" under "... the following funds:"),
    of maps for maps ("Maps of our terrain." under "... the following information:"), and the map exchange
    proposed ("Let us exchange terrain maps.": MAPS, the same map in `gives` and `wants`). None = empty box.
    An advance or a people the rules do not name (or no rules) makes the offer OTHER: only `text` applies."""
    lines = [line.rstrip() for line in text.replace("\r", "").split("\n") if line.strip()]
    if not lines:
        return None
    kind, treaty = OfferKind.OTHER, None
    sides: dict[str, dict[str, list[str]]] = {"gives": {}, "wants": {}}
    side, category = "gives", None
    for line in lines:
        low = line.strip().lower()
        if low in _TREATY_SENTENCES:
            kind, treaty = OfferKind.TREATY, _TREATY_SENTENCES[low]
        elif low.startswith(Phrase.WE_OFFER_TO_CANCEL):
            kind = OfferKind.CANCEL_TREATY
        elif low.startswith(Phrase.LET_US_EXCHANGE):
            # "Let us exchange terrain maps." (Offer Proposal → Ask to Share Maps): the same map each way
            kind = OfferKind.MAPS
            sides["gives"].setdefault("maps", []).append(line.strip())
            sides["wants"].setdefault("maps", []).append(line.strip())
        elif low.startswith(Phrase.LET_US_DECLARE_MUTUAL_WAR):
            kind, side, category = OfferKind.JOINT_WAR, "gives", "war_on"
        elif low.startswith(Phrase.WE_OFFER_THE_FOLLOWING_GIFTS):
            kind, side = OfferKind.GIFT, "gives"
        elif low.startswith(Phrase.WE_OFFER_A_FAIR):
            kind = OfferKind.TRADE
        elif low.startswith((Phrase.WE_WILL_AGREE_NOT_TO, Phrase.WE_AGREE_NOT_TO, Phrase.ONLY_IF_YOU_GIVE_US)):
            kind, side = OfferKind.DEMAND, "wants"
        elif low.endswith(":"):                                  # a heading: which side and which kind
            if low.startswith(Phrase.BUT_ONLY):
                side = "wants"
            elif low.startswith(Phrase.WE_WILL):
                side = "gives"
            category = next((field for word, field in _CATEGORIES if word in low), None)
        elif category is not None and low != "and":
            sides[side].setdefault(category, []).append(line.strip())
    if kind is OfferKind.OTHER and (sides["gives"] or sides["wants"]):
        kind = OfferKind.TRADE if sides["gives"] and sides["wants"] else OfferKind.GIFT if sides["gives"] else OfferKind.DEMAND

    def terms(found: dict[str, list[str]]) -> Terms | None:
        gold = sum(int("".join(ch for ch in item if ch.isdigit()) or 0) for item in found.get("gold", []))
        named = found.get("advances", []) + found.get("war_on", []) + found.get("units", [])
        if named and rules is None:
            return None
        advances = tuple(a for n in found.get("advances", []) if rules and (a := rules.advance_named(n)) is not None)
        war_on = tuple(rules.people_shown(n) for n in found.get("war_on", [])) if rules else ()
        units = tuple(u for n in found.get("units", []) if rules and (u := rules.unit_type(n.split(" (")[0].strip())))
        maps = tuple(m for n in found.get("maps", []) if (m := map_scope(n)) is not None)
        if len(advances) != len(found.get("advances", [])) or len(units) != len(found.get("units", [])) \
                or len(maps) != len(found.get("maps", [])):
            return None
        return Terms(gold, advances, units, tuple((towns or Town)(c) for c in found.get("cities", [])), maps, war_on)

    gives, wants = terms(sides["gives"]), terms(sides["wants"])
    if gives is None or wants is None:
        return Offer(OfferKind.OTHER, treaty, Terms(), Terms(), text)
    return Offer(kind, treaty, gives, wants, text)
