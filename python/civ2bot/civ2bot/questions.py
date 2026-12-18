"""The game's questions as typed objects: what is asked, and which option means what.

A question is a dialog that wants a choice from the player - which advance to research, whether to disband the unit
after all, whether to break a treaty with the attack just ordered. The dialog names it by its section in GAME.TXT and
writes its options in English; here it becomes a `Question` that says what it is about and which option index answers
it how, so that a bot needs neither the section's name nor the words. Everything comes from what the dialog shows:
its options, its title and the values in its text (`Decision.params`). Nothing new is revealed.

Every way to answer is an `Answer` the question minted - `p.answer(q.yes)` - which knows the question it belongs
to: it cannot be pressed on another dialog, and a stale one is refused (StaleSnapshot). A question the API does not
name is an `UnknownQuestion`, the closed set's last member: the dialog's own options and buttons, with the generic
answers `first` and `cancel`. (The index behind an answer is still there - `int(answer)` - for whoever wants it.)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Sequence

from .rulebook import Advance, People, Rulebook, UnitType
from .proposals import Exchange, Request
from .world import AnyGood, Government, Improvement, Town, TownLookup, Treaty, good_of
from .words import Fit, Line, Phrase, Section, game_words


class NotOffered(ValueError):
    """A choice the question does not offer: refused before the game is touched."""


@dataclass(frozen=True)
class Answer:
    """One way to answer a question, minted by the question itself (`q.yes`, `q.choose(advance)`): the option it
    picks and the button it presses, bound to the question's section so that it answers that dialog and no other.
    `int(answer)` is the option's index, for the older way (`decide(d, option=...)`)."""
    topic: str
    option: int | None = None                    # the option picked (None: the button alone)
    button: str | None = None                    # the button pressed (None: the dialog's first)
    label: str = ""                              # the option's words, for the log

    def __index__(self) -> int:
        if self.option is None:
            raise TypeError(f"the answer {self.label or self.button!r} picks no option")
        return self.option

    def __str__(self) -> str:
        return self.label or self.button or f"option {self.option}"


@dataclass(frozen=True)
class Question:
    topic: str                                   # the dialog's section in GAME.TXT, for the log

    def _answer(self, option: int | None, button: str | None = None, label: str = "") -> Answer:
        return Answer(self.topic, option, button, label)


@dataclass(frozen=True)
class UnknownQuestion(Question):
    """A dialog with a choice that the API does not name: the closed set's last member. The dialog's own words -
    `title`, `options`, `buttons` - and the generic ways on: `first` (the default option and the first button),
    `cancel` where the dialog has a Cancel, or `option(i)` for a choice by its place."""
    title: str
    options: tuple[str, ...]
    buttons: tuple[str, ...]

    @property
    def first(self) -> Answer:
        return self._answer(0 if self.options else None, self.buttons[0] if self.buttons else None,
                            self.options[0] if self.options else "")

    @property
    def cancel(self) -> Answer | None:
        return self._answer(None, Line.CANCEL) if Line.CANCEL in self.buttons else None

    def option(self, index: int) -> Answer:
        if not 0 <= index < len(self.options):
            raise IndexError(f"{self.topic} has {len(self.options)} options, not {index}")
        return self._answer(index, None, self.options[index])


# --- advances and government ---------------------------------------------------------------
@dataclass(frozen=True)
class ChooseResearch(Question):
    """"What discovery shall our scientists pursue?" - the advances on offer; `choose(advance)` answers with one."""
    advances: tuple[Advance, ...]

    def choose(self, advance: Advance) -> Answer:
        if advance not in self.advances:
            raise NotOffered(f"{advance} is not on offer: {list(self.advances)}")
        return self._answer(self.advances.index(advance), None, advance.name)


@dataclass(frozen=True)
class ChooseAdvanceTaken(Question):
    """"Select Civilization Advance" - which of theirs to take, after an exchange of advances or a city conquered;
    `choose(advance)` answers with one."""
    advances: tuple[Advance, ...]

    def choose(self, advance: Advance) -> Answer:
        if advance not in self.advances:
            raise NotOffered(f"{advance} is not on offer: {list(self.advances)}")
        return self._answer(self.advances.index(advance), None, advance.name)


@dataclass(frozen=True)
class ChooseGovernment(Question):
    """"Select Type of Government" when the anarchy ends. `options` maps each government on offer to its label (a
    scenario may rename them: a label the rulebook does not know is left out); `choose(government)` answers with one."""
    options: Mapping[Government, str]

    def choose(self, government: Government) -> Answer:
        label = self.options.get(government)
        if label is None:
            raise NotOffered(f"{government.value} is not on offer: {[g.value for g in self.options]}")
        return self._answer(None, None, label)


@dataclass(frozen=True)
class OfferRevolution(Question):
    """"You have just acquired knowledge of MONARCHY ... Would you like to hold a revolution now?" `government` is
    the one just learnt."""
    government: Government | None
    begin: Answer
    decline: Answer


# --- units ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class ConfirmDisband(Question):
    """"Really disband Warriors?" - the game's own confirmation, with No preselected."""
    unit_kind: UnitType
    yes: Answer
    no: Answer


@dataclass(frozen=True)
class ChooseTradeGoods(Question):
    """"Konigsberg builds Caravan. What trade goods shall it carry?" - the goods on offer as the city finishes a
    caravan or freight (`world.Good`, or a `CustomGood`); `choose(good)` answers with one (the Supply and Demand
    button shows what the cities demand)."""
    city: Town
    unit_kind: UnitType
    goods: tuple[AnyGood, ...]

    def choose(self, good: "AnyGood | str") -> Answer:
        wanted = good_of(good) if isinstance(good, str) else good
        if wanted not in self.goods:
            raise NotOffered(f"{wanted} is not on offer: {[str(g) for g in self.goods]}")
        return self._answer(self.goods.index(wanted), None, str(wanted))


@dataclass(frozen=True)
class ConfirmTradeGoods(Question):
    """"Confirm Silk caravan?" - the game's own confirmation of the goods chosen: `confirm`, or `reconsider` for
    the choice again."""
    goods: AnyGood
    confirm: Answer
    reconsider: Answer


@dataclass(frozen=True)
class FundsLow(Question):
    """The Domestic Advisor: "Warning: Funds are running low. Perhaps we should raise our tax rate or hire some tax
    collectors." - `go_on` leaves it, `change_rate` opens the tax rates (as `Treasury.set_rates` would)."""
    go_on: Answer
    change_rate: Answer


@game_words(Fit.PHRASE)
class Delivery(Enum):
    """What a caravan came to a city for. The option's own text names the wonder, so it is matched by its start."""
    WONDER = "Help build"                         # "Help build WONDER." - only where a wonder is being built
    TRADE = "Establish trade route"                # only where the route would pay
    KEEP = "Keep moving"


@dataclass(frozen=True)
class CaravanArrives(Question):
    """A caravan walking into a city is asked what it came for ("Silk Caravan Options"): help build the wonder the
    city is building, set up a trade route, or keep moving - `options` the answer by `Delivery`, absent where the
    city offers no such thing (a wonder only where one is being built, a route only where it pays)."""
    options: Mapping[Delivery, Answer]


@dataclass(frozen=True)
class ContinueMoving(Question):
    """"Continue moving unit?" - asked before a Go To journey that runs past this turn."""
    yes: Answer
    no: Answer


@dataclass(frozen=True)
class SettlerDisbandsCity(Question):
    """"Pisae is about to build Settlers, but it is only a size 1 city. Continue anyway?" - finishing the settler
    would empty the city, and it would be gone."""
    city: Town
    delay: Answer
    build: Answer


@dataclass(frozen=True)
class KeepPlaying(Question):
    """"Game Over! Your final score has been computed. Do you want to keep playing?" - after the game's end (a
    spaceship landed, the last year): stop there, or play on without a score."""
    stop: Answer
    keep: Answer


@dataclass(frozen=True)
class ChoosePillage(Question):
    """"What should we destroy?" - a unit pillaging a tile with more than one improvement on it (PILLAGEMENU's
    Farmland, Irrigation, Mining, Airbase, Fortress, Railroad, Road); `options` the index to answer with, by
    improvement."""
    options: Mapping[Improvement, Answer]


_PILLAGED: dict[str, Improvement] = {Phrase.IRRIGATION: Improvement.IRRIGATION, Phrase.MINE: Improvement.MINING,
                                     Phrase.MINING: Improvement.MINING, Phrase.FARMLAND: Improvement.FARMLAND,
                                     Phrase.ROAD: Improvement.ROAD, Phrase.RAILROAD: Improvement.RAILROAD,
                                     Phrase.FORTRESS: Improvement.FORTRESS, Phrase.AIRBASE: Improvement.AIRBASE}


@dataclass(frozen=True)
class ConfirmAttack(Question):
    """The Foreign Minister's warning before a move that attacks a people we have a treaty or contact with: `treaty`
    the one the attack breaks (PEACE, CEASE_FIRE; None where there is only contact - "Shall we declare war on the
    ...?"), `tribute` where we have accepted their tribute. `proceed` breaks it (and declares war); `cancel` backs out
    - which still costs the unit its move."""
    people: People
    treaty: Treaty | None
    tribute: bool
    proceed: Answer
    cancel: Answer


@dataclass(frozen=True)
class Pretext(Question):
    """"This act of espionage by the Greeks gives us a valid pretext to declare war!" (PRETEXT) - or to cancel our
    alliance with them (PRETEXTALLIED, `treaty` ALLIANCE; None: a war to declare). `use` it, or `decline`."""
    people: People
    treaty: Treaty | None
    use: Answer
    decline: Answer


# --- diplomacy -----------------------------------------------------------------------------
@dataclass(frozen=True)
class AudienceRequest(Question):
    """Another leader asks for an audience - the AI's emissary ("An emissary from Emperor Genghis Khan of the Mongols
    wishes to speak with you. Will you receive him?") or a human player (PARLEYREQUEST): `grant` receives them (an
    Audience follows, or with a human the negotiation window), `refuse` sends them away."""
    people: People | None
    grant: Answer
    refuse: Answer


@game_words(Fit.PHRASE)
class Reply(Enum):
    """The lines of our reply to an emissary ('You respond: "We..."')."""
    END = "discussion complete"
    ALLIANCE = "strategic alliance"
    PEACE = "permanent peace treaty"
    ASK_GIFT = "Request a gift"
    DEMAND_TRIBUTE = "Demand tribute"
    DEMAND_WITHDRAWAL = "withdraw your troops"
    CANCEL_ALLIANCE = "Cancel this worthless alliance"
    PROPOSAL = "proposal to make"
    OFFER_GIFT = "offer you a gift"


@dataclass(frozen=True)
class FavourToAsk(Question):
    """"Pick a proposal to make:" - `options` the answer by what it asks (`Request`: exchange knowledge, declare war,
    share maps), `never_mind` to ask nothing."""
    options: Mapping[Request, Answer]
    never_mind: Answer


@dataclass(frozen=True)
class ExpelUnit(Question):
    """"Captured Babylonian Diplomat" - a foreign unit in our territory our unit moves onto: send it home (`expel`),
    `attack` it, or let it be (`never_mind`)."""
    people: People
    unit: UnitType
    expel: Answer
    attack: Answer
    never_mind: Answer


@dataclass(frozen=True)
class BribeOffer(Question):
    """"Babylonian Phalanx will desert for 208 gold. Forget it. / Pay 208 gold." (DESERT2) - our diplomat or spy
    stepped into a foreign unit: buy it, or leave it be. The espionage API answers the offers it asks for; one met
    on the way comes to the bot."""
    owner: People | None
    unit_kind: UnitType | None
    price: int
    forget: Answer
    pay: Answer


@dataclass(frozen=True)
class TiredAttack(Question):
    """"These men are tired, Sire. If we force them to attack this turn, they will fight at 1/3 strength." (FATIGUE) -
    an attack with less than a whole move left: `strength` of `full` thirds."""
    strength: int
    full: int
    charge: Answer
    rest: Answer


@dataclass(frozen=True)
class Disembark(Question):
    """"Shall we disembark, Sire, and leave the ships behind?" (LANDFALL) - a unit aboard stepping onto land."""
    stay: Answer
    land: Answer


@dataclass(frozen=True)
class AirliftAtRisk(Question):
    """"Enemy fighters are based near our cities. They could intercept our air transport mission!" - asked before an
    airlift: go on, or cancel it."""
    proceed: Answer
    cancel: Answer


@dataclass(frozen=True)
class GiftToOffer(Question):
    """"Pick a gift to offer:" - `options` the answer by what the gift is made of (`Exchange`: knowledge, money, a
    unit), `never_mind` to offer nothing."""
    options: Mapping[Exchange, Answer]
    never_mind: Answer


@dataclass(frozen=True)
class MoneyToOffer(Question):
    """"What sort of gift did you have in mind?" - the sums on offer ("Offer 750 Gold"), by amount."""
    amounts: Mapping[int, Answer]
    never_mind: Answer


@dataclass(frozen=True)
class GiftFromCity(Question):
    """"Select Source City For Gift" - the city a unit given away comes from; the game then lists its units."""
    cities: Mapping[Town, Answer]


@dataclass(frozen=True)
class EnemyToAttack(Question):
    """"You must attack the evil . . ." - whom we ask the counterpart to make war on, by people ("Germans"). The
    answer is theirs: a price (a `Proposal` of kind MERCENARY) or a refusal."""
    peoples: Mapping[People, Answer]
    never_mind: Answer


@dataclass(frozen=True)
class ReplyToEmissary(Question):
    """Our turn to speak in an audience with the game's AI. `replies` holds the lines on offer, by what they say."""
    people: People | None
    replies: Mapping[Reply, Answer]


# --- the turn's other questions --------------------------------------------------------------
@dataclass(frozen=True)
class HighCouncil(Question):
    """"The High Council is meeting ..." - consult it, or not."""
    consult: Answer
    decline: Answer


@dataclass(frozen=True)
class CityNews(Question):
    """A city's news with the choice to go and look ("Zoom to City") or carry on (`carry_on`)."""
    carry_on: Answer


@dataclass(frozen=True)
class NameCity(Question):
    """A new city's name, with the game's suggestion."""
    suggested: str


@dataclass(frozen=True)
class ChooseSpaceshipPart(Question):
    """"Select Spaceship Component" (Propulsion, Fuel) or "Select Spaceship Module" (Habitation, Life Support, Solar
    Panel): a part just finished, and which kind it becomes. `built` is how many of each kind the ship has so far, as
    the options say ("Fuel (0 so far)"); `options` the index to answer with, by kind. A ship flies on pairs of a
    propulsion and a fuel component and carries whole sets of the three modules: a part beyond them is only mass."""
    component: bool                              # a component (else a module)
    built: Mapping[SpaceshipPart, int]
    options: Mapping[SpaceshipPart, Answer]

    @property
    def scarcest(self) -> Answer:
        """The option for the kind the ship has fewest of - the one that completes a pair or a set; of equals, the
        first listed."""
        kind = min(self.options, key=lambda k: (self.built.get(k, 0), int(self.options[k])))
        return self.options[kind]

    @property
    def best(self) -> Answer:
        """The option that leaves the ship the highest chance of success (`space.success_chance`), of equals the
        scarcest kind. A component, or a module towards a whole set, is the scarcest; a module beyond whole sets is
        the one that keeps the chance: b113's Romans finished two modules in one turn on a ship of one set, the second
        became a habitation (1/1/1 the scarcest's tie, the first listed), and a ship of 2/1/1 at 33 % flew and was
        lost, where a solar panel kept 100 %."""
        if self.component:
            return self.scarcest
        from .space import success_chance

        def chance(k: SpaceshipPart) -> float:
            n = {p: self.built.get(p, 0) + (p is k) for p in SpaceshipPart}
            return success_chance(n[SpaceshipPart.HABITATION], n[SpaceshipPart.LIFE_SUPPORT],
                                  n[SpaceshipPart.SOLAR_PANEL])
        kind = min(self.options, key=lambda k: (-chance(k), self.built.get(k, 0), int(self.options[k])))
        return self.options[kind]


_SPACESHIP_PART = re.compile(r"^\s*(.+?)\s*\((\d+) so far\)\s*$")


@game_words(Fit.LINE)
class SpaceshipPart(Enum):
    """The kinds a finished spaceship component or module becomes, as the game's list words them."""
    PROPULSION = "Propulsion"
    FUEL = "Fuel"
    HABITATION = "Habitation"
    LIFE_SUPPORT = "Life Support"
    SOLAR_PANEL = "Solar Panel"

AnyQuestion = (ChooseResearch | ChooseAdvanceTaken | ChooseGovernment | OfferRevolution | ConfirmDisband | CaravanArrives
               | ContinueMoving | ConfirmAttack | Pretext | ExpelUnit | AudienceRequest | ReplyToEmissary | HighCouncil | CityNews | NameCity
               | ChooseSpaceshipPart | ChoosePillage | SettlerDisbandsCity | FavourToAsk | KeepPlaying
               | GiftToOffer | MoneyToOffer | GiftFromCity | EnemyToAttack | AirliftAtRisk | ChooseTradeGoods
               | ConfirmTradeGoods | FundsLow | BribeOffer | TiredAttack | Disembark | UnknownQuestion)

_BREACHES: Mapping[str, tuple[Treaty | None, bool]] = {
    Section.ANNOY: (None, False), Section.ANNOYPEACE: (Treaty.PEACE, False), Section.ANNOYCEASE: (Treaty.CEASE_FIRE, False),
    Section.ANNOYVASSAL: (None, True)}
_REQUESTS = {Request.EXCHANGE_KNOWLEDGE: Phrase.EXCHANGE_KNOWLEDGE, Request.DECLARE_WAR: Phrase.DECLARE_WAR,
             Request.SHARE_MAPS: Phrase.SHARE_WORLD_MAPS}                   # FAVORMENU's lines, by what they ask
_GIFTS = {Exchange.KNOWLEDGE: Phrase.OFFER_KNOWLEDGE, Exchange.MONEY: Phrase.OFFER_MONEY,
          Exchange.UNITS: Phrase.OFFER_MILITARY_UNIT}


def _index(options: Sequence[str], *starts: str) -> int | None:
    """The first option that begins with one of `starts` (quotes and case aside)."""
    for i, o in enumerate(options):
        text = o.strip().strip('"').lower()
        if any(text.startswith(s.lower()) for s in starts):
            return i
    return None


def parse_question(topic: str, options: Sequence[str], params: Mapping[str, str | int], speaker: "str | People | None",
                   suggested: str | None = None, buttons: Sequence[str] = (), title: str = "",
                   rules: Rulebook | None = None, towns: TownLookup | None = None) -> AnyQuestion:
    """The question behind a dialog, its answers minted - or an UnknownQuestion when the API does not name it (or
    the options are not as expected): the dialog's own words, with the generic answers."""
    opts = tuple(options)
    raw = _parse(topic, opts, params, speaker, suggested, rules, towns)
    return raw if raw is not None else UnknownQuestion(topic, title, opts, tuple(buttons))


def _parse(topic: str, opts: tuple[str, ...], params: Mapping[str, str | int], speaker: "str | People | None",
           suggested: str | None = None, rules: Rulebook | None = None,
           towns: TownLookup | None = None) -> AnyQuestion | None:
    """The question with its answers minted, or None where the API does not name the dialog - or names a people
    there is no rulebook to look up."""
    def people(name: "str | People | None") -> People | None:
        # the people a text names (the speaker: told apart by the title already) - an unknown one (id -1) where the
        # name tells no people of the game apart, never another people
        if isinstance(name, People):
            return name
        return rules.people_shown(name) if rules is not None and name and name.strip() else None

    def slot_people(n: int) -> People | None:   # the people placeholder STRINGn names: the game's own mark first
        marked = rules.people_in_slot(params, f"STRING{n}") \
            if rules is not None and isinstance(params.get(f"PEOPLE{n}"), int) else None
        return marked or people(str(params.get(f"STRING{n}", "")))

    def unit(name: str) -> UnitType | None:      # the unit type a text names
        return rules.unit_type(name.strip()) if rules is not None else None

    town = towns or Town                         # the city a text names: with its tile where the world knows it
    def pick(i: int) -> Answer:                   # the answer that picks option i
        return Answer(topic, i, None, opts[i] if 0 <= i < len(opts) else "")

    if topic in (Section.RESEARCH, Section.TAKECIV) and opts and rules is not None:
        offered = tuple(a for o in opts if (a := rules.advance_named(o)) is not None)
        if len(offered) != len(opts):
            return None                           # a name the rules do not hold: left to UnknownQuestion
        return ChooseResearch(topic, offered) if topic == Section.RESEARCH else ChooseAdvanceTaken(topic, offered)
    if topic == Section.PICKGOVT and opts:
        return ChooseGovernment(topic, {g: o for o in opts if (g := Government.from_label(o)) is not None})
    if topic in (Section.AUTOMONARCHY, Section.AUTOREV):
        begin = _index(opts, Phrase.BEGIN_REVOLUTION)
        decline = next((i for i in range(len(opts)) if i != begin), None)
        if begin is None or decline is None:
            return None
        # the advance's name, which is the government's with an article: "The Republic"
        name = re.sub(r"(?i)^the\s+", "", str(params.get("STRING0", "")).strip())
        learnt = Government.MONARCHY if topic == Section.AUTOMONARCHY else Government.from_label(name)
        return OfferRevolution(topic, learnt, pick(begin), pick(decline))
    if topic == Section.DISBAND:
        yes, no = _index(opts, Phrase.YES), _index(opts, Phrase.NO)
        kind = unit(str(params.get("STRING0", "")))
        return ConfirmDisband(topic, kind, pick(yes), pick(no)) if yes is not None and no is not None and kind else None
    if topic == Section.CARAVANBUILT and opts:
        carrier = unit(str(params.get("STRING1", "")))
        return ChooseTradeGoods(topic, town(str(params.get("STRING0", ""))), carrier, tuple(good_of(o) for o in opts)) \
            if carrier is not None else None
    if topic == Section.CARACONFIRM:
        confirm, reconsider = _index(opts, Phrase.CONFIRMED), _index(opts, Phrase.RECONSIDER)
        return ConfirmTradeGoods(topic, good_of(str(params.get("STRING0", ""))), pick(confirm), pick(reconsider)) \
            if confirm is not None and reconsider is not None else None
    if topic == Section.TAXES:
        go_on, change = _index(opts, Line.CONTINUE), _index(opts, Line.CHANGE_TAX_RATE)
        return FundsLow(topic, pick(go_on), pick(change)) if go_on is not None and change is not None else None
    if topic == Section.CARAVANMENU and opts:
        return CaravanArrives(topic, {d: pick(i) for d in Delivery
                                      for i, o in enumerate(opts) if o.strip().lower().startswith(d.value.lower())})
    if topic == Section.LONGMOVE:
        yes, no = _index(opts, Phrase.YES), _index(opts, Phrase.NO)
        return ContinueMoving(topic, pick(yes), pick(no)) if yes is not None and no is not None else None
    if topic in _BREACHES:
        cancel = _index(opts, Phrase.CANCEL_ACTION)
        proceed = next((i for i in range(len(opts)) if i != cancel), None)
        if cancel is None or proceed is None:
            return None
        target = slot_people(1)
        treaty, tribute = _BREACHES[topic]
        return ConfirmAttack(topic, target, treaty, tribute, pick(proceed), pick(cancel)) if target else None
    if topic in (Section.PRETEXT, Section.PRETEXTALLIED):
        decline = _index(opts, Phrase.NO_THANKS)
        use = next((i for i in range(len(opts)) if i != decline), None)
        culprit = slot_people(0)
        if decline is None or use is None or culprit is None:
            return None
        return Pretext(topic, culprit, Treaty.ALLIANCE if topic == Section.PRETEXTALLIED else None, pick(use), pick(decline))
    if topic == Section.PARLEYREQUEST:
        grant, refuse = _index(opts, Phrase.GRANTED), _index(opts, Phrase.GO_AWAY)
        return AudienceRequest(topic, people(speaker), pick(grant), pick(refuse)) \
            if grant is not None and refuse is not None else None
    if topic == Section.DIPLOMACY and opts:
        replies = {r: pick(i) for r in Reply for i, o in enumerate(opts) if r.value.lower() in o.lower()}
        return ReplyToEmissary(topic, people(speaker), replies)
    if topic == Section.COUNCILTIME:
        consult, decline = _index(opts, Phrase.CONSULT), _index(opts, Phrase.NO_THANKS)
        return HighCouncil(topic, pick(consult), pick(decline)) if consult is not None and decline is not None else None
    if topic in (Section.COMPONENT, Section.MODULE) and opts:
        kinds = {part: (i, int(m[2])) for i, o in enumerate(opts)
                 if (m := _SPACESHIP_PART.match(o)) and (part := next((k for k in SpaceshipPart if k.value == m[1]), None))}
        if len(kinds) != len(opts):
            return None
        return ChooseSpaceshipPart(topic, topic == Section.COMPONENT, {k: n for k, (_, n) in kinds.items()},
                                   {k: pick(i) for k, (i, _) in kinds.items()})
    if topic == Section.KEEPPLAYING:
        stop, keep = _index(opts, Line.NO), _index(opts, Line.YES)
        return KeepPlaying(topic, pick(stop), pick(keep)) if stop is not None and keep is not None else None
    if topic == Section.FAVORMENU and opts:
        never = _index(opts, Phrase.NEVER_MIND)
        asks = {r: pick(i) for r, words in _REQUESTS.items() for i, o in enumerate(opts) if words in o.lower()}
        return FavourToAsk(topic, asks, pick(never)) if never is not None else None
    if topic == Section.EXPEL:
        expel, attack, never = _index(opts, Phrase.EXPEL), _index(opts, Line.ATTACK), _index(opts, Phrase.NEVER_MIND)
        owner, kind = slot_people(0), unit(str(params.get("STRING1", "")))
        if None in (expel, attack, never) or owner is None or kind is None:
            return None
        return ExpelUnit(topic, owner, kind, pick(expel), pick(attack), pick(never))  # type: ignore[arg-type]
    if topic == Section.ENEMYFIGHTERS:
        go, stop = _index(opts, Line.PROCEED), _index(opts, Line.CANCEL)
        return AirliftAtRisk(topic, pick(go), pick(stop)) if go is not None and stop is not None else None
    if topic == Section.GIFTMENU and opts:
        never = _index(opts, Phrase.NEVER_MIND)
        gifts = {g: pick(i) for g, words in _GIFTS.items() for i, o in enumerate(opts) if o.strip().lower().startswith(words)}
        return GiftToOffer(topic, gifts, pick(never)) if never is not None else None
    if topic == Section.MONEYGIFT and opts:
        never = _index(opts, Phrase.NEVER_MIND)
        sums = {int(gold[1]): pick(i) for i, o in enumerate(opts) if (gold := re.match(r"Offer (\d+) Gold", o.strip()))}
        return MoneyToOffer(topic, sums, pick(never)) if never is not None and sums else None
    if topic == Section.MILITARYSOURCE and opts:
        return GiftFromCity(topic, {town(o): pick(i) for i, o in enumerate(opts)})
    if topic == Section.MUSTATTACK and opts:
        never = _index(opts, Phrase.NEVER_MIND)
        if never is None:
            return None
        targets = {who: pick(i) for i, o in enumerate(opts) if i != never and (who := people(o)) is not None}
        return EnemyToAttack(topic, targets, pick(never)) if len(targets) == len(opts) - 1 else None
    if topic == Section.EMISSARY:                        # the AI's emissary: the same question as a human's PARLEYREQUEST
        receive, away = _index(opts, Line.YES), _index(opts, Line.NO)
        if receive is None or away is None:
            return None
        # STRING3 names the people; b373 t452 came without it (an embassy's "Check Intelligence" beside): the title's
        # adjective ("Receptive Egyptian Emissary") then
        # (the text names the leader too - "An emissary from Dictator Botulf of the Moomins": where the people's word
        # tells no people apart, a tribe named blank or two alike, the leader does)
        word, leader = str(params.get("STRING3", "")), f'{params.get("STRING1", "")} {params.get("STRING2", "")}'
        told = rules.people_told(word, leader) if rules is not None and (word.strip() or leader.strip()) else None
        caller = told or people(word) or (people(speaker) if speaker else None)
        return AudienceRequest(topic, caller, pick(receive), pick(away)) if caller else None
    if topic == Section.DESERT2:
        forget, pay = _index(opts, Phrase.FORGET_IT), _index(opts, Phrase.PAY)
        price = params.get("NUMBER0")
        if forget is None or pay is None or not isinstance(price, int):
            return None
        return BribeOffer(topic, slot_people(0), unit(str(params.get("STRING1", ""))), price,
                          pick(forget), pick(pay))
    if topic == Section.FATIGUE:
        charge, rest = _index(opts, Phrase.CHARGE), _index(opts, Phrase.LET_THEM_REST)
        strength, full = params.get("NUMBER0"), params.get("NUMBER1")
        if charge is None or rest is None:
            return None
        return TiredAttack(topic, strength if isinstance(strength, int) else 0, full if isinstance(full, int) else 0,
                           pick(charge), pick(rest))
    if topic == Section.LANDFALL:
        stay, land = _index(opts, Phrase.STAY_WITH_SHIPS), _index(opts, Phrase.MAKE_LANDFALL)
        return Disembark(topic, pick(stay), pick(land)) if stay is not None and land is not None else None
    if topic == Section.GHOSTTOWN:
        delay, build = _index(opts, Phrase.DELAY), _index(opts, Phrase.BUILD)
        if delay is None or build is None:
            return None
        return SettlerDisbandsCity(topic, town(str(params.get("STRING0", ""))), pick(delay), pick(build))
    if topic == Section.PILLAGEWHAT and opts:
        wrecks = {_PILLAGED[o.strip().lower()]: pick(i) for i, o in enumerate(opts) if o.strip().lower() in _PILLAGED}
        return ChoosePillage(topic, wrecks) if len(wrecks) == len(opts) else None
    if topic == Section.NAMECITY and suggested is not None:
        return NameCity(topic, suggested.strip())
    carry_on = _index(opts, Line.CONTINUE)
    if carry_on is not None and _index(opts, Phrase.ZOOM_TO) is not None:
        return CityNews(topic, pick(carry_on))
    return None
