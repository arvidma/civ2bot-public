"""Events: the game's messages as typed objects instead of sentences.

"Cordoba builds Temple." is, in GAME.TXT, the template "%STRING0 %STRING3 %STRING1." – the game fills in the
placeholders and shows the dialog. The bot server hands out the filled-in values (Decision.params), and here they
become named fields: CityBuilt(city="Cordoba", item=ImprovementType(Temple)). Nothing new is revealed – the values are written verbatim
in the dialog's text – but the bot is spared parsing English sentences, and a scenario that rewrites the templates
still works.

An event exists only for sections where the placeholders' meaning is known; everything else remains an ordinary
Decision with text. The event does not replace the decision: the dialog must still be answered with Chancellor.decide().
"""
from __future__ import annotations

import re
from dataclasses import dataclass, fields, replace
from enum import Enum
from typing import Any, Mapping, Union

from .world import AnyGood, Government, Improvement, Town, TownLookup, Treaty, good_of
from .rulebook import Advance, Buildable, ImprovementType, People, Rulebook, UnitType
from .words import Fit, Phrase, Section, game_words


Year = int                                        # a year as the game counts it: negative before Christ
Count = int                                       # a number the game writes with thousands separators ("100,000")


def year_of(text: str) -> int | None:
    """ "4000 B.C." → -4000, "A.D. 180" → 180; None for any other text."""
    if m := re.fullmatch(r"\s*(\d+)\s*B\.C\.\s*", text):
        return -int(m[1])
    if m := re.fullmatch(r"\s*A\.D\.\s*(\d+)\s*", text):
        return int(m[1])
    return None


@game_words(Fit.LINE)
class Ranking(Enum):
    """What the historians rank the civilizations by (GAME.TXT's HISTORIES)."""
    WEALTHIEST = "WEALTHIEST"
    MOST_POWERFUL = "MOST POWERFUL"
    MOST_ADVANCED = "MOST ADVANCED"
    HAPPIEST = "HAPPIEST"
    LARGEST = "LARGEST"


@game_words(Fit.LINE)
class HistoryRank(Enum):
    """The historians' word for a civilization's place, best first (GAME.TXT's HISTORYRANK): "2.  The Great
    Civilization of the Romans"."""
    GLORIOUS = "Glorious"
    GREAT = "Great"
    FINE = "Fine"
    MEDIOCRE = "Mediocre"
    PUNY = "Puny"
    PATHETIC = "Pathetic"
    HOPELESS = "Hopeless"


@dataclass(frozen=True)
class HistoryPlace:
    """A line of the historian's list: the place (1 = first), the word for it and the people."""
    place: int
    rank: HistoryRank
    people: People


@game_words(Fit.LINE)
class Uprising(Enum):
    """The kinds of barbarian rising a traveller reports (LABELS.TXT, in the game's order)."""
    BARBARIAN_UPRISING = "Barbarian uprising"
    MAJOR_HORDE = "Major barbarian horde"
    NATIVE_UNREST = "Native unrest"
    PEASANT_REVOLT = "Peasant revolt"
    GUERRILLA_UPRISING = "Guerrilla uprising"
    RELIGIOUS_FANATICS = "Religious fanatics in arms"


class RuleSubject(Enum):
    """Which of the game's "Civ Rules" notes was shown, the first time the matter came up."""
    NON_COMBAT_UNITS = "non-combat units"         # NONCOMBAT
    FORTRESS_ORDER = "the fortress order"         # NEWFORTRESS
    ONE_AIRLIFT_A_TURN = "one airlift a city a turn"   # ALREADYAIRLIFT
    RAILROAD_ORDER = "the railroad order"         # NEWRAILROAD
    FIRST_MOVE = "the first task: a site for the capital"   # FIRSTMOVE
    NO_PURCHASE_IN_DISORDER = "no purchase in a city in disorder"   # COMPLETE2: "CIVIL DISORDER."
    ZONES_OF_CONTROL = "zones of control"            # ZOC
    AMPHIBIOUS_LANDINGS = "attacks from the sea: only marines" # AMPHIB
    AIRPOWER = "only fighters attack aircraft"       # FIGHTER
    TRIREME_LOST = "a trireme lost at sea away from land" # TRIREME
    SETTLERS_ONLY = "an order only settlers and engineers carry out" # ONLYSETTLERS
    ENGINEERS_ONLY = "an order only engineers carry out" # ENGINEERS
    NO_CITY_AT_SEA = "no city at sea"                # CITYATSEA
    JOIN_CITY_LIMIT = "settlers do not grow a city beyond `number`" # ONLY10
    CANNOT_IMPROVE_HERE = "that work cannot be done on this terrain" # CANTIMPROVE
    CANNOT_DO_HERE = "that order cannot be carried out here" # CANTDO
    BRIDGES_NEEDED = "no road on a river before Bridge Building" # BRIDGES
    RAILROAD_NEEDED = "no railroad before Railroad"  # RAILROADS
    ALREADY_ROAD = "the square has its road and railroad" # ALREADYROAD
    BRIDGE_BUILDING_NEEDED = "no road in a river square before Bridge Building" # BRIDGEBUILDING
    ALREADY_IRRIGATION = "the square is irrigated"   # ALREADYIRRIGATION
    ALREADY_FARMLAND = "the square has farmland"     # ALREADYFARMLAND
    ALREADY_MINE = "the square is mined"             # ALREADYMINING
    ALREADY_FORTRESS = "the square has a fortress"   # ALREADYFORT
    RADIO_NEEDED = "no airbase before Radio"         # RADIO
    ALREADY_AIRBASE = "the square has an airbase"    # ALREADYAIR
    CONSTRUCTION_NEEDED = "no fortress before Construction" # CONSTRUCTION
    NO_POLLUTION = "no pollution to clean here"      # NOPOLLUTION
    NO_ADJACENT_CITY = "no city next to another"     # ADJACENTCITY
    HOME_CITY_IN_CITY = "a unit is rehomed from inside the city" # SETHOMECITY
    SPECIALISTS_FROM_SIZE_FIVE = "no taxmen or scientists below size five" # ELVISERR
    NO_UNITS_TO_GIVE = "a unit given away must stand in one of our cities" # MILITARYNONE
    TRADE_UNIT_HOME = "a trade unit keeps its home city" # CARAVANHOME
    PARADROP_MOVED = "a paratrooper that has moved does not jump" # PARADROPRULES1
    PARADROP_FROM_BASE = "a paratrooper jumps from a city or an airbase" # PARADROPRULES2
    PARADROP_OUT_OF_RANGE = "the target is beyond the jump's `number` squares" # PARADROPTARGET1
    NO_WATER_ACCESS = "irrigation needs water beside the square"   # NOWATER
    REFRIGERATION_NEEDED = "farmland needs Refrigeration"          # FARMLAND
    ALLIED_UNITS = "allied units share no square and never fight"  # ANNOYALLIED
    DIPLOMATIC_IMMUNITY = "a foreign agent is expelled only from our territory"   # NOEXPEL
    PARADROP_TARGET = "a jump lands on empty or friendly land within `number` squares" # PARADROPTARGET2
    DEMOCRACY_UNBRIBABLE = "a democracy's units cannot be bribed" # INCORRUPTIBLE
    DEMOCRACY_NO_REVOLT = "a democracy's cities cannot be incited" # NOREVOLT
    AIRLIFT_NEEDS_AIRPORTS = "an airlift goes between cities with airports" # NOAIRPORT
    AIRLIFT_NO_OTHER_AIRPORT = "no other city of ours has an airport" # NOAIRPORT2
    AIRLIFT_NO_SHIPS = "ships are not airlifted"     # LIFTSHIP
    AIRLIFT_NO_AIRCRAFT = "aircraft are not airlifted" # LIFTPLANE
    TRANSFORM_ORDER = "engineers transform terrain and work twice as fast" # NEWXFORM
    PARADROP_ORDER = "paratroopers jump within `number` squares of a city they began the turn in" # NEWPARADROP


#: the settlers' skills the game's first words list ("knowledge of Irrigation, Mining, and Roads")
_SKILLS: dict[str, Improvement] = {Phrase.IRRIGATION: Improvement.IRRIGATION, Phrase.MINING: Improvement.MINING,
                                   Phrase.ROADS: Improvement.ROAD, Phrase.ROAD: Improvement.ROAD,
                                   Phrase.RAILROADS: Improvement.RAILROAD, Phrase.FORTRESSES: Improvement.FORTRESS,
                                   Phrase.FARMLAND: Improvement.FARMLAND, Phrase.AIRBASES: Improvement.AIRBASE}


@dataclass(frozen=True)
class Event:
    topic: str                                    # the dialog's section in GAME.TXT


@dataclass(frozen=True)
class UnknownEvent(Event):
    """A message the API does not name: the closed set's last member, with the dialog's own words. What
    `tools/harvest.py` lists as untyped is where these come from."""
    title: str
    message: str


# --- our own cities -----------------------------------------------------------------
@dataclass(frozen=True)
class CityBuilt(Event):
    """A city has finished building something. `people` is set when it is another people's wonder ("Osaka (Japanese)
    ..."); `auto` when the city is set to auto build (BUILT3). The Defense Minister's "Coastal Fortress in Rome
    doubles defense strength!" (BATTERY) is the same fact, a work of defence finished."""
    city: Town
    item: Buildable
    people: People | None = None
    auto: bool = False


@dataclass(frozen=True)
class CityFounded(Event):
    """"Rome Founded: 4000 B.C." - a settler of ours has founded a city; `year` as the game writes it."""
    city: Town
    year: Year                                    # negative before Christ


@dataclass(frozen=True)
class FoodShortage(Event):
    """The Domestic Advisor: "%city is running dangerously low on food, Sire!" - the city starves next turn unless
    its citizens are moved to food (CityGovernor)."""
    city: Town


@dataclass(frozen=True)
class GrowthNeeds(Event):
    """"Bremen requires Aqueduct for further growth." - the city has reached the size its improvements allow
    (`Rulebook.aqueduct_size`, `sewer_size`)."""
    city: Town
    improvement: ImprovementType


@dataclass(frozen=True)
class CityDemands(Event):
    """"Atlanta (American city): Demands Dye, Gems, and (Silk)." - the trade goods a city demands, shown as a
    caravan of ours looks at it; `available` says for each whether the demand still stands (the game writes a good
    in parentheses when it is met already). `people` is the city's owner as the game writes it ("American")."""
    city: Town
    people: People
    goods: tuple[AnyGood, AnyGood, AnyGood]
    available: tuple[bool, bool, bool]


@dataclass(frozen=True)
class PopulationMilestone(Event):
    """The Domestic Advisor: "The population of the fertile Roman empire now exceeds 100,000 citizens." `citizens`
    as the game writes it ("100,000")."""
    people: People
    citizens: Count


@dataclass(frozen=True)
class CityWindowInTheWay(Event):
    """"You must close the City Window before the game can proceed." - a city window of ours stands open where the
    game wants to go on (another player's move, the turn's end, the turn's notices): the dialog's own "Close City
    Window" button closes it (its OK leaves it open, and the game held behind it)."""


@dataclass(frozen=True)
class AlreadyBuilt(Event):
    """The city is building something that already exists (a wonder someone else got first, a building that was bought): choose anew."""
    city: Town
    item: Buildable


@dataclass(frozen=True)
class ProductionUpgraded(Event):
    """The build was swapped for its successor when the type became obsolete."""
    city: Town
    old_item: Buildable
    new_item: Buildable


@dataclass(frozen=True)
class CivilDisorder(Event):
    city: Town


@dataclass(frozen=True)
class OrderRestored(Event):
    city: Town


@dataclass(frozen=True)
class Celebration(Event):
    """ "We love the King day" """
    city: Town


@dataclass(frozen=True)
class CelebrationEnded(Event):
    """ "'We love the President' celebration cancelled in Kyoto." """
    city: Town


@dataclass(frozen=True)
class Famine(Event):
    """The food store ran out. `lost` is the unit that was disbanded (Settlers) or the trade route's city; None = only a warning."""
    city: Town
    unit_lost: UnitType | None = None             # FAMINE0: the unit disbanded for want of food
    route_to: Town | None = None                   # FAMINE2: the city the trade route that ended went to


@dataclass(frozen=True)
class PopulationDecrease(Event):
    city: Town


@dataclass(frozen=True)
class Pollution(Event):
    city: Town


# --- trade ----------------------------------------------------------------------------
@dataclass(frozen=True)
class GlobalWarming(Event):
    """The world's climate turns: "Scientists alarmed by rising temperatures" (`feared`: the warning, while there is
    still time to clean up the pollution), then "Global temperature rises! Icecaps melt." - coasts and land change."""
    feared: bool = False


@dataclass(frozen=True)
class NuclearMeltdown(Event):
    """A Nuclear Plant in a city in disorder melted down: "Nuclear Catastrophe in Kyoto! Contamination feared!" """
    city: Town


@dataclass(frozen=True)
class TradeRouteEstablished(Event):
    """A trade route made: by a caravan of ours ("... trade route established. Revenue: 32"), or by another people's
    caravan to a city of ours, whose trade grows by it too ("Greek Silk caravan from Athens arrives in Rome. Silk-Dye
    trade route established.": `people`, no revenue told)."""
    commodity: AnyGood
    origin: Town
    destination: Town
    revenue: int | None = None
    people: People | None = None


@dataclass(frozen=True)
class FoodCaravanArrived(Event):
    """"Food caravan from Thebes arrives in Memphis. Citizens plan feast in celebration.": a Food Supplies caravan
    unloaded in a city of ours, its food into the city's store."""
    origin: Town
    destination: Town


@dataclass(frozen=True)
class CaravanHelpedWonder(Event):
    """"Workers caravan arrives in Rome. 50 shields added to project (150 more shields required)." """
    city: Town
    shields_added: int
    shields_remaining: int


# --- the world ------------------------------------------------------------------------
class WonderStage(Enum):
    STARTED = "started"
    SWITCHED = "switched"
    ABANDONED = "abandoned"
    NEARLY_COMPLETE = "nearly complete"
    COMPLETED = "completed"                       # no section of its own: a wonder completed is a CityBuilt with `people`


@dataclass(frozen=True)
class WonderProgress(Event):
    """Another people's wonder build, from its start to the boast of its completion. At SWITCHED, `wonder` is the old
    project and `new_wonder` the new one. (A wonder completed is also a CityBuilt, with the city, where the game
    says so.)"""
    people: People
    wonder: ImprovementType
    stage: WonderStage
    new_wonder: ImprovementType | None = None


@dataclass(frozen=True)
class AdvanceDiscovered(Event):
    """Another people has an advance: "Japanese wise men discover the secret of Monarchy." (CIVADVANCE), or the
    game's own report, a notice it writes in code (topic "?"): "Egyptians develop Rocketry! (SAM Missile Battery,
    AEGIS Cruiser ...)", "Sioux acquire Mass Production from the Chinese! (Mass Transit)" - `source` the people it
    came from by trade, theft or conquest ("Romans acquire Horseback Riding!": from nobody named, `source` None;
    "Aztecs acquire Gunpowder from the Great Library!": `wonder` the one it came from); "Japanese take Space Flight!" (TOOKCIV), `theft` - an agent took it from a
    city, ours where we are told (`source` None). What the advance lets them build the advance itself knows
    (`Rulebook.enabled_by`)."""
    people: People
    advance: Advance
    source: People | None = None
    theft: bool = False
    wonder: ImprovementType | None = None   # the wonder it came from ("... from the Great Library!"), `source` None


# --- the turn ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class OurTurn(Event):
    """"It is our turn to move our units. Use this time wisely." - the game's word at the start of our move in a
    network game, titled with our ruler ("Emperor Abe Lincoln": `title`, `leader`); "... A casualty has been
    reported by the Defense Minister" when units of ours were lost since our last move (`units_lost`: one, or the
    number the game gives)."""
    title: str
    leader: str
    units_lost: int = 0


@dataclass(frozen=True)
class HutOutcome(Event):
    """What a unit of ours found in a village (a hut): one of the closed set below. The game writes the sentence
    itself (GAME.TXT holds only the box's width), so the kind is the whole message - what came of it arrives by
    its own notice (the gold as GoldFound, the advance as AdvanceDiscovered, the nomads as a unit, the tribe as a
    city, the barbarians as units beside ours)."""


@dataclass(frozen=True)
class MercenariesJoin(HutOutcome):
    """"You have discovered a friendly tribe of skilled mercenaries." - a military unit joins us."""


@dataclass(frozen=True)
class ScrollsOfWisdom(HutOutcome):
    """"You have discovered scrolls of ancient wisdom." - an advance, announced next."""


@dataclass(frozen=True)
class NomadsJoin(HutOutcome):
    """"You discover a band of wandering nomads. They agree to join your tribe." - settlers of ours."""


@dataclass(frozen=True)
class AdvancedTribe(HutOutcome):
    """"You have discovered an advanced tribe." - a city of ours where the village stood."""


@dataclass(frozen=True)
class BarbariansFromHut(HutOutcome):
    """"You have unleashed a horde of barbarians!" - barbarian units appear beside the unit."""


@dataclass(frozen=True)
class EmptyHut(HutOutcome):
    """"Weeds grow in empty ruins. This village has long been abandoned." - nothing."""


@dataclass(frozen=True)
class SpaceshipPartNotNeeded(Event):
    """"Crete is building SS Structural, but no more are required." - the Domestic Advisor on a city building a
    spaceship part the ship has enough of (BADSPACE)."""
    city: Town
    part: ImprovementType


@dataclass(frozen=True)
class NobodyConnected(Event):
    """"No players connected to this machine. Timeout." - a network game's seat finds nobody at the other end: the
    game ended for the others (the last turn played, the first seat's closing screens end it for all) or the host is
    gone. Titled "Local Area Network (TCP/IP)". The game drops to the main menu after it."""
    title: str


@dataclass(frozen=True)
class HistoryWritten(Event):
    """"Herodotus completes his epic history: 'The LARGEST Civilizations in the World'" - the game's historians
    rank the civilizations now and then; `ranking` is the measure ("LARGEST", "MOST POWERFUL" ...), `order` the list
    the notice goes on with ("1.  The Glorious Civilization of the Greeks", ...): every people it names, best first
    (empty without a rulebook)."""
    historian: str
    ranking: Ranking
    order: tuple[HistoryPlace, ...] = ()


@dataclass(frozen=True)
class CapitalMoved(Event):
    """The Defense Minister: "Zulu government escapes to Ulundi!" - a people's capital fell and its government
    moved to another city, ours at a cost where it is ours ("Evacuation cost: 120 gold", ESCAPE2)."""
    people: People
    city: Town
    cost: int | None = None


@dataclass(frozen=True)
class CityCaptured(Event):
    """A city has changed owner. `plundered` is the gold taken (only when we ourselves are involved)."""
    city: Town
    captor: People
    former_owner: People | None = None
    plundered: int | None = None


@dataclass(frozen=True)
class CivilizationDestroyed(Event):
    people: People
    destroyed_by: People


@dataclass(frozen=True)
class GovernmentChanged(Event):
    """A people's government is new: our own revolution over ("Isabella proclaimed Queen of new Spanish Monarchy!"),
    or the Foreign Advisor on another's ("Spies report: Greek government changed to Democracy. Alexander proclaimed
    President.")."""
    people: People
    government: Government
    leader: str
    title: str


@dataclass(frozen=True)
class GovernmentFell(Event):
    """A government fell into anarchy: ours (`people` None) - a democracy's city in revolt (`city`), or a scandal in
    the senate - or another's ("The Greek government has been overthrown!")."""
    people: People | None = None
    city: Town | None = None
    scandal: bool = False


@dataclass(frozen=True)
class CivilWar(Event):
    """ "Romans rebel! Civil War in Veii. Indian influence suspected." - a city of `people` rebels, the `instigator`
    named as behind it (b971 s1: shown with the city's capture by that people, CITYCAPTURE)."""
    people: People
    city: Town
    instigator: People


@dataclass(frozen=True)
class EmpireSplit(Event):
    """The Defense Minister: "The Roman empire is swept by Civil War triggered by the fall of their capital! ..." -
    `people`'s realm split into a loyal part and the `rebels`, a new people that takes part of its cities."""
    people: People
    rebels: People


class TreatyChange(Enum):
    WAR_DECLARED = "war declared"
    ALLIANCE_CANCELLED = "alliance cancelled"
    PEACE_CANCELLED = "peace cancelled"
    CEASE_FIRE_EXPIRED = "cease fire expired"
    ALLIANCE_SIGNED = "alliance signed"
    PEACE_SIGNED = "peace signed"
    CEASE_FIRE_SIGNED = "cease fire signed"


@dataclass(frozen=True)
class TreatyChanged(Event):
    """A treaty changed - between us and `people`, or between `people` and `other` - whichever way the game tells it:
    the emissary, the diplomats, the spies, the newspaper, an ally's report (`topic`). `other` is None when the
    other party is ourselves. A war begun with an attack and no declaration (`by_arms`: "Sneak attack by Zulu
    forces!", "The Zulus have broken the cease fire!") is a war declared, `broke` the treaty struck through where
    the text names it. `forced_by`: a treaty signed in our name - the senate's. `for_ally`: the ally whose alliance
    called `people` into the war ("The Greeks activate their alliance with the Romans. Romans declare war on
    Zulus!"); None where it is ourselves ("The Romans ... come to our aid by declaring war on the Zulus")."""
    change: TreatyChange
    people: People
    other: People | None = None
    by_arms: bool = False
    broke: Treaty | None = None
    forced_by: "Authority | None" = None
    for_ally: People | None = None
    against: People | None = None                 # a secret alliance's target: "sign a secret alliance against the Zulus"
    pact: str | None = None                       # the pact's name where the alliance has one: "Aegean Pact" (SIGNNATO)


class Authority(Enum):
    """Who forces a government's hand."""
    SENATE = "senate"                            # a republic's or a democracy's
    UNITED_NATIONS = "united nations"            # world opinion, the United Nations wonder's owner
    GREAT_WALL = "great wall"                    # an enemy's impenetrable Great Wall
    HAWKS = "hawks"                              # the senate's own war party


@dataclass(frozen=True)
class Overruled(Event):
    """Our hand forced: an attack on a treaty partner cancelled by the senate (`treaty` None: OVERRULE, the unit
    stays where it was), or a treaty signed in our name - the senate's, the United Nations', or because an
    offensive against a Great Wall cannot go on."""
    by: Authority
    treaty: Treaty | None = None


@dataclass(frozen=True)
class SenateConsented(Event):
    """The senate lets an action through that it would have stopped: the hawks derail it ("Action confirmed!"), or
    the United Nations call it peacekeeping; `people` is set when it backs continued action against them."""
    by: Authority
    people: People | None = None


@dataclass(frozen=True)
class GiftReceived(Event):
    """Another power gives us gold or an advance during an audience."""
    gold: int | None = None
    advance: Advance | None = None


@dataclass(frozen=True)
class ResearchBlocked(Event):
    """The Science Advisor: "No advances leading to Sanitation can be researched at this time." - nothing offered
    leads to the goal set."""
    goal: Advance


@dataclass(frozen=True)
class GameSaved(Event):
    """"Game saved!", with the leader's title, name and people and the date line of the save."""
    title: str
    leader: str
    people: People
    year: Year                                    # the save's date line, negative before Christ


@dataclass(frozen=True)
class WonderExpired(Event):
    """The Science Advisor: "Theory of Gravity cancels the effect of Great Library." - an advance, anyone's, ended
    a wonder's effect."""
    advance: Advance
    wonder: ImprovementType


@dataclass(frozen=True)
class UnitsLost(Event):
    """The Defense Minister: "3 units were lost." - several of ours in one fight (a stack in the open)."""
    count: int


@dataclass(frozen=True)
class UnitsDestroyed(Event):
    """The Defense Minister: "3 units destroyed." - several of theirs in one fight."""
    count: int


@dataclass(frozen=True)
class UnitsWithdrawn(Event):
    """The Foreign Minister: our offending units withdrawn to our nearest cities, after we gave in to a demand to
    withdraw (WithdrawalDemanded, answered as a proposal)."""
    count: int


@dataclass(frozen=True)
class ParadropSighted(Event):
    """"Japanese Paratroopers make paradrop near Teurnia!" """
    people: People
    unit: UnitType
    near: Town


@dataclass(frozen=True)
class AmphibiousAssault(Event):
    """The Defense Minister: "Viking Marines make amphibious assault!" - an attack on us from the sea."""
    people: People
    unit: UnitType


@dataclass(frozen=True)
class ShipsCaughtInPort(Event):
    """The Defense Minister: "Roman Artillery catches Viking ships in port!" (PEARLHARBOR) - an attack on a city that
    held ships, which fight at a disadvantage there. `people` is the attacker's (adjective as the game writes it),
    `unit` its type, `victims` whose ships were caught: ours, where another people attacked us."""
    people: People
    unit: UnitType
    victims: People


@dataclass(frozen=True)
class WonderCaptured(Event):
    """The Defense Minister: "Our troops have captured the Pyramids!" (CAPTUREWONDER) - a city taken with a wonder in
    it, the wonder ours now; `lost` for the other way: "We have lost control of the Colossus!" (LOSTWONDER)."""
    wonder: ImprovementType
    lost: bool = False


@dataclass(frozen=True)
class BarracksSold(Event):
    """The Defense Minister: "The development of Gunpowder has rendered all existing Barracks obsolete.  Antiquated
    Barracks sold for 40 gold." (BARRACKS) - our advance made the Barracks obsolete; the game sold every one of ours
    for `gold`."""
    advance: Advance
    gold: int


@dataclass(frozen=True)
class BribeUnaffordable(Event):
    """The Intelligence Advisor: "Viking Engineers will desert for 864 gold." with OK alone (DESERT) - our diplomat
    or spy stepped into a foreign unit whose price the treasury does not hold (with the gold, the question
    BribeOffer, DESERT2, asks instead). The step is not made."""
    people: People
    unit: UnitType
    price: int


@dataclass(frozen=True)
class UnitsUpgraded(Event):
    """The Domestic Advisor: "Leonardo's Workshop upgrades all Musketeers to Riflemen." (UPGRADE) - the wonder of
    ours made our units of the old kind (`old`) the new (`new`)."""
    wonder: ImprovementType
    old: UnitType
    new: UnitType


@dataclass(frozen=True)
class ReputationWarned(Event):
    """An emissary's word on our name: "Word of your ill-treatment of the Americans has preceeded you. Should you
    think to do the same to us, know that we shall resist bitterly!" (NOTORIOUSSMALL), "Your betrayal of the Americans
    is legendary." (NOTORIOUSBIG, `legendary`), "We chortle at your cruel betrayal of our hated enemies the Americans."
    (NOTORIOUSHATE, `hated`: the wronged were their enemies). `wronged`: the people we broke our word to."""
    people: People
    wronged: People
    legendary: bool = False
    hated: bool = False


@dataclass(frozen=True)
class GoldenAge(Event):
    """"The Golden Age of Philosophy begins in the Greek city of Athens!": the first people to Philosophy, with an
    advance free to them."""
    people: People
    city: Town


@dataclass(frozen=True)
class DiplomatExpelled(Event):
    """The Foreign Minister: "The Greeks have expelled our Diplomat. Our ambassador has issued the usual statement
    of protest. The Diplomat has been returned to Rome." """
    people: People
    unit: UnitType
    returned_to: Town


@dataclass(frozen=True)
class RuleExplained(Event):
    """One of the game's "Civ Rules" notes, shown the first time something comes up; `subject` names it ("non-combat
    units", "the fortress order")."""
    subject: RuleSubject
    number: int | None = None                     # the note's figure: a city's limit, a paradrop's range
    unit: UnitType | None = None                  # the unit the note is about: the diplomat that may not be expelled


@dataclass(frozen=True)
class WithdrawalDemanded(Event):
    """An emissary wants our troops away from a city of theirs: by the terms of our treaty ("withdraw immediately or
    face the consequences", INTRUDER), with a threat ("we shall send our mighty armies to drive you out", NEARCITY)
    or as a request ("a gesture of goodwill", PLEASECITIES). Where the game asks, the answer is a proposal
    (ProposalKind.WITHDRAW_TROOPS), and the Foreign Minister's UnitsWithdrawn follows a yes."""
    people: People
    city: Town
    threat: bool                 # the consequences or the armies promised; False for the request


@dataclass(frozen=True)
class EmissaryGreeting(Event):
    """An emissary's opening words, from "Greetings from the most exalted King: Alexander of the Greeks" to "O most
    untrustworthy leader of the infidels" (`hostile`); `leader` and `title` where the words name them. `nuclear`: the
    greeting ended "Our words are backed with NUCLEAR WEAPONS!" (NUCLEARWEAPONS) - their people hold nuclear weapons."""
    people: People
    hostile: bool = False
    leader: str | None = None
    title: str | None = None
    nuclear: bool = False


class Dismissal(Enum):
    BROKEN_OFF = "broken off"    # "The Egyptians have broken off negotiations!" - the window closed on us (PARLEYCANCEL)
    NO_TIME = "no time"          # "We have no more time to waste with you at present"
    SPARED = "spared"            # "In spite of your disrespectful attitude, we will spare you from the wrath of our armies"
    DISTRUST = "distrust"        # "Do you take us for fools? ... Now begone!"
    WAR_GOES_ON = "war goes on"  # "Then so be it! Our armies are mobilized for WAR!" - their offer refused (CONTINUEWAR)
    WARNED = "warned"            # "We grow weary of your insolence. Consider yourself warned." - a demand refused, no
                                 # war (ATTITUDE)


@dataclass(frozen=True)
class AudienceEnded(Event):
    """The emissary ends the audience, and says why (Dismissal) - or, with a human player, the other side closed the
    negotiation window on us (BROKEN_OFF)."""
    people: People
    why: Dismissal


class DeclineReason(Enum):
    """Why an emissary turns a proposal of ours down."""
    ALLIANCE_KEPT = "they keep the alliance"      # "we do not choose to cancel our alliance at this time" (ATTITUDEALLY)
    NO_NEED_OF_ALLIANCE = "no need of an alliance"   # "we have little need for an alliance" (ALLIANCENOTHANKS)
    ALREADY_AT_WAR = "already at war"             # "We are already at war with the worthless Zulus" (ATWAR)


@dataclass(frozen=True)
class ProposalDeclined(Event):
    """An emissary's no to a proposal of ours, and why; `other` the people it concerned where the words name them."""
    people: People
    reason: DeclineReason
    other: People | None = None


@dataclass(frozen=True)
class ParleyAnswered(Event):
    """The answer to our request for an audience: granted ("We always have time to speak to our good friends"), or
    refused - for idle chatter, or because their leader is busy with another people (`busy`)."""
    granted: bool
    busy: bool = False


@dataclass(frozen=True)
class ParleyPending(Event):
    """"Awaiting Opponent's Response... We request an audience with Frederick, great leader of the Germans."
    (PARLEYWAITING): our request for an audience with a human player's `people` waits for their answer. The game asks
    it by itself where a unit of ours steps next to a unit of theirs, and the step's Go To is called off. Its only
    button, Cancel, withdraws the request; Enter presses it too."""
    people: People


@dataclass(frozen=True)
class LeaderAppointed(Event):
    """"Caesar, you have risen to become leader of the Romans ... The Romans have knowledge of Irrigation, Mining,
    and Roads.": the game's first words to a seat; `knowledge` is the sentence's list of advances."""
    leader: str
    people: People
    knowledge: frozenset[Improvement | Advance]   # what the people knows: the settlers' works and any advances

    @property
    def skills(self) -> frozenset[Improvement]:
        """What the settlers know to build: irrigation, mines, roads."""
        return frozenset(k for k in self.knowledge if isinstance(k, Improvement))

    @property
    def advances(self) -> frozenset[Advance]:
        """The advances the people starts with (an accelerated start, a scenario)."""
        return frozenset(k for k in self.knowledge if isinstance(k, Advance))


@dataclass(frozen=True)
class OfferAccepted(Event):
    """A negotiation's offer accepted - theirs by us (`ours`), or ours by them: "All the affected goods are being
    processed!" """
    ours: bool


@dataclass(frozen=True)
class RetirementPlanned(Event):
    """"Millenial celebrations held! Consul Caesar plans retirement in 20 years!": the game ends in twenty years."""
    title: str
    leader: str


@dataclass(frozen=True)
class AirliftDone(Event):
    """The Defense Minister: "Airlift from Rome to Veii successful!" """
    origin: Town
    destination: Town


@dataclass(frozen=True)
class NuclearWeaponsUsed(Event):
    """The Defense Minister: "Zulus use nuclear weapons!" - anywhere in the world."""
    people: People


# --- units and finds --------------------------------------------------------------------
@dataclass(frozen=True)
class UnitPromoted(Event):
    kind: UnitType


@dataclass(frozen=True)
class GoldFound(Event):
    """Gold from a hut or ransom for a captured barbarian leader."""
    amount: int


@dataclass(frozen=True)
class WorldRevealed(Event):
    """"Astronauts bring back photos of Earth from space!" - the Apollo Program is built (by anyone), and every player
    sees the whole map from now on: its land, its seas and its cities. Units are still seen only where one's own are."""


@dataclass(frozen=True)
class SpaceshipLaunched(Event):
    """ "Spanish LAUNCH space ship! Estimate arrival in 975." - a people's spaceship is on its way to Alpha Centauri;
    `arrival` is the year the game estimates it lands, which ends the game in that people's favour. Taking its capital
    before then destroys the ship (`SpaceshipDestroyed`)."""
    people: People
    arrival: int


@dataclass(frozen=True)
class SpaceshipArrived(Event):
    """ "Spanish spaceship arrives on Alpha Centauri!" - the game is won by that people and ends: in a network game
    the host closes it, and every seat drops to the main menu without a closing score. The seat whose ship it is sees
    the voyage told instead (CENTAURI: "A spaceship populated by 10,000 Spanish colonists ...")."""
    people: People


@dataclass(frozen=True)
class FightersScrambled(Event):
    """ "Japanese Fighters scramble to protect Kyoto!" - fighters in a city rose to meet an air attack on it."""
    people: People
    kind: UnitType
    city: Town


@dataclass(frozen=True)
class AirliftIntercepted(Event):
    """An airlift met by fighters: ours shot down ("The Japanese have shot down our airlift!": `ours`, `by` named), or
    theirs shot down by our fighters ("... an attempted airlift into Toledo!": `city` named)."""
    ours: bool = True
    by: People | None = None
    city: Town | None = None


@dataclass(frozen=True)
class AirliftSighted(Event):
    """ "We have detected an enemy airlift into Toledo!" """
    city: Town


@dataclass(frozen=True)
class MissileAttack(Event):
    """ "Missile attack near Toledo!" - an enemy missile struck near one of our cities."""
    city: Town


@dataclass(frozen=True)
class NuclearAttackStopped(Event):
    """ "S.D.I. Defense in Kyoto thwarts nuclear attack!" - a nuclear strike met an SDI Defense and came to nothing."""
    city: Town


@dataclass(frozen=True)
class UnitBribed(Event):
    """ "Japanese Phalanx bribed by Spanish!" - a unit of `people` went over to `by`, told to the side that lost it."""
    people: People
    kind: UnitType
    by: People


@dataclass(frozen=True)
class CityInvestigated(Event):
    """ "The Spanish have investigated Kyoto." - another power's agent looked inside a city of ours."""
    by: People
    city: Town


@dataclass(frozen=True)
class AdvanceStolen(Event):
    """ "Spanish steal Trade." (the Intelligence Advisor) - an agent of `by` stole the advance: told to the people it
    was stolen from, and to the thief after its own mission (`by` is then our own people)."""
    by: People
    advance: Advance


@dataclass(frozen=True)
class ImprovementSabotaged(Event):
    """ "Temple destroyed!" (an Intelligence Report) - an agent's sabotage destroyed the improvement."""
    improvement: ImprovementType


@dataclass(frozen=True)
class ProductionSabotaged(Event):
    """ "Kyoto production sabotaged!" (an Intelligence Report) - an agent's sabotage emptied the city's box."""
    city: Town


@dataclass(frozen=True)
class OutOfFuel(Event):
    """ "Your aircraft has run out of fuel." - an air unit (a fighter, a missile, a bomber after its second turn)
    ended its flight away from a city, airbase or carrier and is lost."""


@dataclass(frozen=True)
class NuclearBlast(Event):
    """ "Mysterious Nuclear Blast in Kashgar!" - a device planted by a spy went off. When the agents were caught
    ("Nuclear Terrorism!") the `culprit` is named, and every nation declares war on them."""
    city: Town
    culprit: People | None = None


@dataclass(frozen=True)
class SpaceshipDestroyed(Event):
    """ "Spanish spaceship destroyed." """
    people: People


@dataclass(frozen=True)
class BarbariansSighted(Event):
    """ "Barbarian raiding party lands near Cordoba." `force` is what was seen ("Barbarian Legion"), if it was said."""
    city: Town
    force: Uprising | None = None


@dataclass(frozen=True)
class EnemyLanded(Event):
    """ "Japanese land near Lugdunum!" (Enemy Spotted!): a people's troops come ashore near a city - ours, as the
    game tells it to the city's owner. The force itself may be out of sight."""
    people: People
    city: Town


@dataclass(frozen=True)
class Partisans(Event):
    people: People
    city: Town


@dataclass(frozen=True)
class UnitDisbanded(Event):
    """ "Neapolis can't support Trireme. Unit disbanded." - a city whose shields no longer pay its units' upkeep
    loses one."""
    city: Town
    unit: UnitType


# --- the network game's seats ---------------------------------------------------------------
@dataclass(frozen=True)
class ConnectionLost(Event):
    """ "You have lost the connection to the player named client1." (`player` the net name) - that seat is gone, and
    the game hands its people to the AI at the turn's end. Or "... to the host computer." (`player` None) - or
    "Connection to the game's machine has failed. Timeout." in the game: this seat has lost the game, drops to the
    main menu, and can come back by joining it again (`Lobby.rejoin`)."""
    player: str | None = None


@dataclass(frozen=True)
class PlayerJoined(Event):
    """ "A new human player has joined this game. They have designated a net name of rejoiner." - a seat taken
    in a game in progress (a lost seat come back, or a new player)."""
    player: str


@dataclass(frozen=True)
class PlayerRetired(Event):
    """ "Emperor Caesar of the Romans has retired." - a human player has left the game on purpose; their people
    go on under the AI (`to_ai`) or are gone ("The Roman empire crumbles to dust")."""
    leader: str
    people: People
    to_ai: bool


AnyEvent = Union[CityBuilt, AlreadyBuilt, ProductionUpgraded, CivilDisorder, OrderRestored, Celebration, Famine,
                 PopulationDecrease, Pollution, TradeRouteEstablished, WonderProgress, AdvanceDiscovered,
                 CityCaptured, CapitalMoved, CivilizationDestroyed, GovernmentChanged, GovernmentFell, CivilWar,
                 EmpireSplit, TreatyChanged,
                 UnitPromoted, GoldFound, BarbariansSighted, EnemyLanded, Partisans, GiftReceived,
                 WorldRevealed, SpaceshipLaunched, SpaceshipArrived, SpaceshipDestroyed, ConnectionLost, PlayerJoined,
                 PlayerRetired, UnitDisbanded, NuclearBlast, OutOfFuel, FightersScrambled, AirliftIntercepted,
                 AirliftSighted, MissileAttack, NuclearAttackStopped, Overruled, SenateConsented,
                 CelebrationEnded, GlobalWarming, NuclearMeltdown,
                 UnitBribed, CityInvestigated, AdvanceStolen, ImprovementSabotaged, ProductionSabotaged, CityFounded, FoodShortage, GrowthNeeds, CityDemands,
                 PopulationMilestone, CityWindowInTheWay, OurTurn, NobodyConnected, ProposalDeclined,
                 MercenariesJoin, ScrollsOfWisdom, NomadsJoin, AdvancedTribe, BarbariansFromHut, EmptyHut,
                 FoodCaravanArrived, CaravanHelpedWonder, ResearchBlocked, GameSaved,
                 WonderExpired, UnitsLost, UnitsDestroyed, UnitsWithdrawn, ParadropSighted, AmphibiousAssault, GoldenAge,
                 ShipsCaughtInPort, WonderCaptured, BarracksSold, BribeUnaffordable, ReputationWarned, UnitsUpgraded,
                 DiplomatExpelled, RuleExplained,
                 WithdrawalDemanded, EmissaryGreeting, AudienceEnded, ParleyAnswered, ParleyPending,
                 LeaderAppointed, OfferAccepted, RetirementPlanned, AirliftDone, NuclearWeaponsUsed,
                 SpaceshipPartNotNeeded, HistoryWritten, UnknownEvent]

_S0, _S1, _S2, _S3, _S4, _N0 = "STRING0", "STRING1", "STRING2", "STRING3", "STRING4", "NUMBER0"
_SPEAKER = "SPEAKER"                              # the people an emissary's title names ("Enraged Japanese Emissary")

#: section → (event class, field → placeholder or fixed value). The placeholders' meaning is read from GAME.TXT's
#: templates; those marked "seen" have also been checked against the dialog's text in play.
_TOPICS: dict[str, tuple[type[Event], dict[str, object]]] = {
    Section.BUILT: (CityBuilt, {"city": _S0, "item": _S1}),                                     # seen
    Section.FOUNDED: (CityFounded, {"city": _S0, "year": _S1}),                                  # seen
    Section.FOODSHORTAGE: (FoodShortage, {"city": _S0}),                                          # seen
    Section.FURTHERGROWTH: (GrowthNeeds, {"city": _S0, "improvement": _S1}),                      # seen
    Section.CITYINFO: (CityDemands, {"city": _S0, "people": _S1, "goods": (_S2, _S3, _S4),
                               "available": (_S2, _S3, _S4)}),                               # seen
    Section.FERTILE: (PopulationMilestone, {"people": _S1, "citizens": _S2}),                     # seen
    Section.CITYMODAL1: (CityWindowInTheWay, {}),                                                  # seen
    Section.OURTURNTOMOVE: (OurTurn, {"title": _S0, "leader": _S1}),                               # seen
    Section.CASUALTY: (OurTurn, {"title": _S0, "leader": _S1, "units_lost": 1}),                   # seen
    Section.CASUALTIES: (OurTurn, {"title": _S0, "leader": _S1, "units_lost": _N0}),               # seen
    Section.NOONESHOWED: (NobodyConnected, {"title": _S0}),                                         # seen
    Section.PARLEYCANCEL: (AudienceEnded, {"people": _S0, "why": Dismissal.BROKEN_OFF}),           # seen; the people in the sentence
    Section.BADSPACE: (SpaceshipPartNotNeeded, {"city": _S0, "part": _S1}),                         # seen
    Section.SURPRISEMERCS: (MercenariesJoin, {}),                                                   # seen
    Section.SURPRISESCROLLS: (ScrollsOfWisdom, {}),                                                 # seen
    Section.SURPRISENOMADS: (NomadsJoin, {}),                                                       # seen
    Section.SURPRISETRIBE: (AdvancedTribe, {}),                                                     # seen
    Section.SURPRISEBARB: (BarbariansFromHut, {}),                                                  # seen
    Section.SURPRISENOTHING: (EmptyHut, {}),                                                        # seen
    Section.HISTORY: (HistoryWritten, {"historian": _S1, "ranking": _S2}),                        # seen
    Section.BUILT2: (CityBuilt, {"city": _S0, "item": _S1, "people": _S2}),                     # seen
    Section.BUILT3: (CityBuilt, {"city": _S0, "item": _S1, "auto": True}),
    Section.BADBUILD: (AlreadyBuilt, {"city": _S0, "item": _S1}),                               # seen
    Section.UPGRADED: (ProductionUpgraded, {"city": _S0, "old_item": _S1, "new_item": _S2}),
    Section.DISORDER: (CivilDisorder, {"city": _S0}),
    Section.RESTORED: (OrderRestored, {"city": _S0}),                                           # seen
    Section.WELOVEKING: (Celebration, {"city": _S0}),
    Section.FAMINE0: (Famine, {"city": _S0, "unit_lost": _S1}),
    Section.FAMINE1: (Famine, {"city": _S0}),
    Section.FAMINE2: (Famine, {"city": _S0, "route_to": _S1}),
    Section.DECREASE: (PopulationDecrease, {"city": _S0}),
    Section.POLLUTION: (Pollution, {"city": _S0}),                                             # seen
    Section.FEARWARMING: (GlobalWarming, {"feared": True}),                                     # seen
    Section.GLOBALWARMING: (GlobalWarming, {}),                                                 # seen
    Section.CHERNOBYL: (NuclearMeltdown, {"city": _S0}),
    Section.WEDONTLOVEKING: (CelebrationEnded, {"city": _S0}),                                  # seen
    Section.CARAVAN: (TradeRouteEstablished, {"commodity": _S0, "origin": _S1, "destination": _S2, "revenue": _N0}),   # seen
    Section.STARTWONDER: (WonderProgress, {"people": _S1, "wonder": _S2, "stage": WonderStage.STARTED}),
    Section.SWITCHWONDER: (WonderProgress, {"people": _S1, "wonder": _S2, "new_wonder": _S3, "stage": WonderStage.SWITCHED}),
    Section.ABANDONWONDER: (WonderProgress, {"people": _S1, "wonder": _S2, "stage": WonderStage.ABANDONED}),
    Section.ALMOSTWONDER: (WonderProgress, {"people": _S1, "wonder": _S2, "stage": WonderStage.NEARLY_COMPLETE}),      # seen
    Section.CIVADVANCE: (AdvanceDiscovered, {"people": _S0, "advance": _S2}),
    Section.CITYCAPTURE: (CityCaptured, {"city": _S0, "captor": _S1, "plundered": _N0}),
    Section.CITYCAPTURE2: (CityCaptured, {"city": _S0, "captor": _S1, "former_owner": _S2}),
    Section.DESTROYED: (CivilizationDestroyed, {"people": _S0, "destroyed_by": _S1}),
    Section.NEWGOVT: (GovernmentChanged, {"leader": _S0, "title": _S1, "people": _S2, "government": _S3}),
    Section.OVERTHROWN: (GovernmentFell, {"people": _S0}),
    Section.DECLAREWAR: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S0, "other": _S1}),
    Section.REJECT0: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),   # seen: a tribute refused
    Section.CANCELALLIED: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _S0, "other": _S1}),
    Section.CANCELALLIANCE0: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _S1}),     # seen
    Section.CANCELPEACE: (TreatyChanged, {"change": TreatyChange.PEACE_CANCELLED, "people": _S0, "other": _S1}),
    Section.CEASEEXPIRE: (TreatyChanged, {"change": TreatyChange.CEASE_FIRE_EXPIRED, "people": _S1}),
    Section.SENATEPEACE: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S1, "forced_by": Authority.SENATE}),
    Section.SENATECEASE: (TreatyChanged, {"change": TreatyChange.CEASE_FIRE_SIGNED, "people": _S1,
                                    "forced_by": Authority.SENATE}),
    # the same change told by the diplomats, the spies, the newspaper, the Foreign Minister or an emissary
    Section.SIGNPEACE: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S0, "other": _S1}),
    Section.SIGNALLIED: (TreatyChanged, {"change": TreatyChange.ALLIANCE_SIGNED, "people": _S0, "other": _S1,
                                   "against": _S2}),
    Section.CANCELALLIANCE1: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _S1, "other": _S3}),
    Section.MERCDECLARE: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S1, "other": _S2}),
    Section.INCIDENTWAR: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S1, "other": _S0}),   # one may be us
    Section.INCIDENTALLIED: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _S1, "other": _S0}),
    Section.MERCBETRAY: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S2}),     # our spies caught
    Section.MERCBETRAYALLY: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _S2}),
    Section.ALLYHELPS: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S2, "other": _S3}),   # for us
    Section.CANCELALLY: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _SPEAKER}),
    Section.TAUNTALLY: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _SPEAKER}),
    Section.BEGONE0: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _SPEAKER}),
    Section.BEGONE1: (TreatyChanged, {"change": TreatyChange.ALLIANCE_CANCELLED, "people": _SPEAKER}),
    Section.CANCELOURPEACE: (TreatyChanged, {"change": TreatyChange.PEACE_CANCELLED, "people": _SPEAKER}),
    Section.OVERRULE: (Overruled, {"by": Authority.SENATE}),                                      # seen
    Section.OVERRULECEASE: (Overruled, {"by": Authority.SENATE, "treaty": Treaty.CEASE_FIRE}),
    Section.OVERRULEPEACE: (Overruled, {"by": Authority.SENATE, "treaty": Treaty.PEACE}),
    Section.UNOVERCEASE: (Overruled, {"by": Authority.UNITED_NATIONS, "treaty": Treaty.CEASE_FIRE}),
    Section.UNOVERPEACE: (Overruled, {"by": Authority.UNITED_NATIONS, "treaty": Treaty.PEACE}),
    Section.WALLOVERCEASE: (Overruled, {"by": Authority.GREAT_WALL, "treaty": Treaty.CEASE_FIRE}),
    Section.WALLOVERPEACE: (Overruled, {"by": Authority.GREAT_WALL, "treaty": Treaty.PEACE}),
    Section.WALLFORCE: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S1, "other": _S2}),
    Section.UNFORCE: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S1, "other": _S2}),
    Section.ALLOWHAWKS: (SenateConsented, {"by": Authority.HAWKS}),
    Section.ALLOWUN: (SenateConsented, {"by": Authority.UNITED_NATIONS}),
    Section.CONTINUEHAWKS: (SenateConsented, {"by": Authority.HAWKS, "people": _S1}),
    Section.CONTINUEUN: (SenateConsented, {"by": Authority.UNITED_NATIONS, "people": _S1}),
    Section.REVOLT: (GovernmentFell, {"city": _S0}),
    Section.SENATESCANDAL: (GovernmentFell, {"scandal": True}),
    Section.ALLIANCE: (TreatyChanged, {"change": TreatyChange.ALLIANCE_SIGNED, "people": _S1, "other": _S2}),
    Section.TREATY: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S1, "other": _S2}),
    Section.CEASEFIRE: (TreatyChanged, {"change": TreatyChange.CEASE_FIRE_SIGNED, "people": _S1, "other": _S2}),
    Section.EXCHANGEGIFT: (GiftReceived, {"advance": _S1}),
    Section.EXCHANGEGIFT2: (GiftReceived, {"advance": _S1}),
    Section.GIVEMORECIV: (GiftReceived, {"advance": _S1}),
    Section.GIVEMORE: (GiftReceived, {"gold": _N0}),
    Section.GIVEMOREALLY: (GiftReceived, {"gold": _N0}),
    Section.PROMOTED: (UnitPromoted, {"kind": _S0}),
    Section.NOWATER: (RuleExplained, {"subject": RuleSubject.NO_WATER_ACCESS}),
    Section.ASTRONAUTS: (WorldRevealed, {}),
    Section.LAUNCHED: (SpaceshipLaunched, {"people": _S0, "arrival": _N0}),                     # seen
    Section.EAGLEHASLANDED: (SpaceshipArrived, {"people": _S0}),                                # seen
    Section.CENTAURI: (SpaceshipArrived, {"people": _S2}),
    Section.SPACEDESTROYED: (SpaceshipDestroyed, {"people": _S0}),
    Section.FUEL: (OutOfFuel, {}),
    Section.DESERTED: (UnitBribed, {"people": _S0, "kind": _S1, "by": _S2}),                  # seen
    Section.ENEMYINVESTIGATE: (CityInvestigated, {"by": _S0, "city": _S1}),                    # seen
    Section.STEAL: (AdvanceStolen, {"by": _S0, "advance": _S1}),                                # seen
    Section.SABOTAGEONE: (ImprovementSabotaged, {"improvement": _S0}),
    Section.SABOTAGETWO: (ProductionSabotaged, {"city": _S0}),
    Section.SCRAMBLE: (FightersScrambled, {"people": _S0, "kind": _S1, "city": _S2}),
    Section.SHOTDOWN: (AirliftIntercepted, {"by": _S0}),
    Section.WESHOT: (AirliftIntercepted, {"ours": False, "city": _S0}),
    Section.WESAW: (AirliftSighted, {"city": _S0}),
    Section.MISSILEATTACK: (MissileAttack, {"city": _S0}),                                     # seen
    Section.SDI: (NuclearAttackStopped, {"city": _S0}),
    Section.PLANTEDNUKE: (NuclearBlast, {"city": _S0}),                                         # seen
    Section.PLANTEDNUKE2: (NuclearBlast, {"city": _S0, "culprit": _S1}),
    Section.FARMLAND: (RuleExplained, {"subject": RuleSubject.REFRIGERATION_NEEDED}),
    Section.ANNOYALLIED: (RuleExplained, {"subject": RuleSubject.ALLIED_UNITS}),
    Section.SURPRISEMETALS: (GoldFound, {"amount": _N0}),
    Section.RANSOM: (GoldFound, {"amount": _N0}),
    Section.BARBARIANSLAND: (BarbariansSighted, {"city": _S0}),
    Section.BARBARIANS: (BarbariansSighted, {"force": _S0, "city": _S1}),
    Section.LANDING: (EnemyLanded, {"people": _S0, "city": _S1}),                               # seen (as text)
    Section.PARTISANS: (Partisans, {"people": _S0, "city": _S1}),
    Section.SUPPORT: (UnitDisbanded, {"city": _S0, "unit": _S1}),                                 # seen
    Section.LOSTCLIENT: (ConnectionLost, {"player": _S0}),                                     # seen
    Section.LOSTSERVER: (ConnectionLost, {}),                                                   # seen
    Section.SERVERCONNECTTIME: (ConnectionLost, {}),     # seen: "Connection to the game's machine has failed. Timeout."
    Section.NEWPLAYER: (PlayerJoined, {"player": _S0}),                                         # seen
    Section.RETIREAI: (PlayerRetired, {"leader": _S2, "people": _S3, "to_ai": True}),              # seen
    Section.RETIREDIE: (PlayerRetired, {"leader": _S2, "people": _S3, "to_ai": False}),
    # the campaign's commonest dialogs left untyped (tools/harvest.py, 2026-10): the advisors' reports ...
    Section.RESEARCHNONE: (ResearchBlocked, {"goal": _S0}),                                      # seen
    Section.SAVEOK: (GameSaved, {"title": _S0, "leader": _S1, "people": _S2, "year": _S3}),        # seen
    Section.FOODCARAVAN: (FoodCaravanArrived, {"origin": _S1, "destination": _S2}),                # seen
    Section.CARAVANOTHER: (TradeRouteEstablished, {"people": _S0, "commodity": _S1, "origin": _S2, "destination": _S3}),  # seen
    Section.ADDTOWONDER: (CaravanHelpedWonder, {"city": _S0, "shields_added": _N0, "shields_remaining": "NUMBER1"}),      # seen
    Section.ENDWONDER: (WonderExpired, {"advance": _S0, "wonder": _S1}),                           # seen
    Section.MULTIPLELOSE: (UnitsLost, {"count": _N0}),                                             # seen
    Section.MULTIPLEWIN: (UnitsDestroyed, {"count": _N0}),                                         # seen
    Section.WITHDRAWN1: (UnitsWithdrawn, {"count": 1}),                                            # seen
    Section.WITHDRAWN: (UnitsWithdrawn, {"count": _N0}),                                           # seen
    Section.TOOKCIV: (AdvanceDiscovered, {"people": _S0, "advance": _S1, "theft": True}),           # seen
    Section.PARADROP: (ParadropSighted, {"people": _S0, "unit": _S1, "near": _S2}),                # seen
    Section.AMPHIBMOTIZE: (AmphibiousAssault, {"people": _S1, "unit": _S2}),                       # seen
    Section.GOLDENAGE: (GoldenAge, {"people": _S0, "city": _S1}),                                  # seen
    Section.CIVILWAR: (CivilWar, {"people": _S0, "city": _S1, "instigator": _S2}),                 # seen
    Section.SCHISM: (EmpireSplit, {"people": _S0, "rebels": _S1}),
    Section.CHANGED: (GovernmentChanged, {"people": _S0, "government": _S1, "leader": _S2, "title": _S3}),  # seen
    Section.ESCAPE: (CapitalMoved, {"people": _S2, "city": _S1}),                                    # seen
    Section.ESCAPE2: (CapitalMoved, {"people": _S2, "city": _S1, "cost": _N0}),
    Section.UPMINE: (DiplomatExpelled, {"people": _S2, "unit": _S1, "returned_to": _S3}),          # seen
    Section.ACTIVATEALLY: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S2, "other": _S3,
                                     "for_ally": _S1}),                                     # seen
    Section.ALLYMAKESPEACE: (TreatyChanged, {"change": TreatyChange.PEACE_SIGNED, "people": _S0, "other": _S1}),  # seen
    Section.ALLYMAKESWAR: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S0, "other": _S1}),
    Section.SIGNNATO: (TreatyChanged, {"change": TreatyChange.ALLIANCE_SIGNED, "people": _S0, "other": _S1, "pact": _S2,
                                 "against": _S3}),                                           # seen
    Section.BREAKCEASE: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S0, "by_arms": True,
                                   "broke": Treaty.CEASE_FIRE}),                            # seen
    Section.NONCOMBAT: (RuleExplained, {"subject": RuleSubject.NON_COMBAT_UNITS}),
    Section.NOEXPEL: (RuleExplained, {"subject": RuleSubject.DIPLOMATIC_IMMUNITY, "unit": _S1}),    # seen
    Section.ZOC: (RuleExplained, {"subject": RuleSubject.ZONES_OF_CONTROL}),
    Section.AMPHIB: (RuleExplained, {"subject": RuleSubject.AMPHIBIOUS_LANDINGS}),
    Section.FIGHTER: (RuleExplained, {"subject": RuleSubject.AIRPOWER}),
    Section.TRIREME: (RuleExplained, {"subject": RuleSubject.TRIREME_LOST}),
    Section.ONLYSETTLERS: (RuleExplained, {"subject": RuleSubject.SETTLERS_ONLY}),
    Section.ENGINEERS: (RuleExplained, {"subject": RuleSubject.ENGINEERS_ONLY}),
    Section.CITYATSEA: (RuleExplained, {"subject": RuleSubject.NO_CITY_AT_SEA}),
    Section.ONLY10: (RuleExplained, {"subject": RuleSubject.JOIN_CITY_LIMIT, "number": _N0}),
    Section.CANTIMPROVE: (RuleExplained, {"subject": RuleSubject.CANNOT_IMPROVE_HERE}),
    Section.CANTDO: (RuleExplained, {"subject": RuleSubject.CANNOT_DO_HERE}),
    Section.BRIDGES: (RuleExplained, {"subject": RuleSubject.BRIDGES_NEEDED}),
    Section.RAILROADS: (RuleExplained, {"subject": RuleSubject.RAILROAD_NEEDED}),
    Section.ALREADYROAD: (RuleExplained, {"subject": RuleSubject.ALREADY_ROAD}),
    Section.BRIDGEBUILDING: (RuleExplained, {"subject": RuleSubject.BRIDGE_BUILDING_NEEDED}),
    Section.ALREADYIRRIGATION: (RuleExplained, {"subject": RuleSubject.ALREADY_IRRIGATION}),
    Section.ALREADYFARMLAND: (RuleExplained, {"subject": RuleSubject.ALREADY_FARMLAND}),
    Section.ALREADYMINING: (RuleExplained, {"subject": RuleSubject.ALREADY_MINE}),
    Section.ALREADYFORT: (RuleExplained, {"subject": RuleSubject.ALREADY_FORTRESS}),
    Section.RADIO: (RuleExplained, {"subject": RuleSubject.RADIO_NEEDED}),
    Section.ALREADYAIR: (RuleExplained, {"subject": RuleSubject.ALREADY_AIRBASE}),
    Section.CONSTRUCTION: (RuleExplained, {"subject": RuleSubject.CONSTRUCTION_NEEDED}),
    Section.NOPOLLUTION: (RuleExplained, {"subject": RuleSubject.NO_POLLUTION}),
    Section.ADJACENTCITY: (RuleExplained, {"subject": RuleSubject.NO_ADJACENT_CITY}),
    Section.SETHOMECITY: (RuleExplained, {"subject": RuleSubject.HOME_CITY_IN_CITY}),
    Section.ELVISERR: (RuleExplained, {"subject": RuleSubject.SPECIALISTS_FROM_SIZE_FIVE}),
    Section.MILITARYNONE: (RuleExplained, {"subject": RuleSubject.NO_UNITS_TO_GIVE}),
    Section.CARAVANHOME: (RuleExplained, {"subject": RuleSubject.TRADE_UNIT_HOME}),
    Section.PARADROPRULES1: (RuleExplained, {"subject": RuleSubject.PARADROP_MOVED}),
    Section.PARADROPRULES2: (RuleExplained, {"subject": RuleSubject.PARADROP_FROM_BASE}),
    Section.PARADROPTARGET1: (RuleExplained, {"subject": RuleSubject.PARADROP_OUT_OF_RANGE, "number": _N0}),
    Section.PARADROPTARGET2: (RuleExplained, {"subject": RuleSubject.PARADROP_TARGET, "number": _N0}),
    Section.INCORRUPTIBLE: (RuleExplained, {"subject": RuleSubject.DEMOCRACY_UNBRIBABLE}),
    Section.NOREVOLT: (RuleExplained, {"subject": RuleSubject.DEMOCRACY_NO_REVOLT}),
    Section.NOAIRPORT: (RuleExplained, {"subject": RuleSubject.AIRLIFT_NEEDS_AIRPORTS}),
    Section.NOAIRPORT2: (RuleExplained, {"subject": RuleSubject.AIRLIFT_NO_OTHER_AIRPORT}),
    Section.LIFTSHIP: (RuleExplained, {"subject": RuleSubject.AIRLIFT_NO_SHIPS}),
    Section.LIFTPLANE: (RuleExplained, {"subject": RuleSubject.AIRLIFT_NO_AIRCRAFT}),                           # seen
    Section.NEWFORTRESS: (RuleExplained, {"subject": RuleSubject.FORTRESS_ORDER}),                       # seen
    # ... and what emissaries say (their people from the title, "Hostile Japanese Emissary")
    Section.INTRUDER: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": True}),      # seen
    Section.INTRUDERS: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": True}),     # "... and other cities"
    Section.TERMS: (WithdrawalDemanded, {"people": _S2, "city": _S1, "threat": False}),   # our Foreign Minister: the new peace's terms
    Section.NEARCITY: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": True}),      # seen
    Section.PLEASECITIES: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": False}), # seen
    Section.PLEASECITY: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": False}),
    Section.ADMIRECITY: (WithdrawalDemanded, {"people": _SPEAKER, "city": _S1, "threat": True}),    # seen: "we demand"
    Section.GREETINGS00: (EmissaryGreeting, {"people": _SPEAKER, "title": _S1, "leader": _S2}),     # seen
    Section.WELCOMEALLY: (EmissaryGreeting, {"people": _SPEAKER, "title": _S3, "leader": _S4}),
    Section.GREETINGS01: (EmissaryGreeting, {"people": _SPEAKER, "leader": _S1, "title": _S2}),     # seen
    Section.GREETINGS02: (EmissaryGreeting, {"people": _SPEAKER, "leader": _S1, "title": _S2}),     # seen
    Section.GREETINGS03: (EmissaryGreeting, {"people": _SPEAKER, "leader": _S1, "title": _S2}),     # seen
    Section.GREETINGS10: (EmissaryGreeting, {"people": _SPEAKER, "hostile": True, "title": _S1, "leader": _S2}),  # seen
    Section.GREETINGS11: (EmissaryGreeting, {"people": _SPEAKER, "hostile": True, "leader": _S1, "title": _S2}),  # seen
    Section.GREETINGS12: (EmissaryGreeting, {"people": _SPEAKER, "hostile": True, "leader": _S1, "title": _S2}),  # seen
    Section.GREETINGS13: (EmissaryGreeting, {"people": _SPEAKER, "hostile": True, "leader": _S1, "title": _S2}),  # seen
    # the greeting's words joined with "Our words are backed with NUCLEAR WEAPONS!": the boast's section names it
    Section.NUCLEARWEAPONS: (EmissaryGreeting, {"people": _SPEAKER, "nuclear": True}),           # seen
    Section.WELCOMEPEACE: (EmissaryGreeting, {"people": _SPEAKER}),                                 # seen
    Section.HOWDYPEACE: (EmissaryGreeting, {"people": _SPEAKER}),                                   # seen
    Section.PATIENCE: (AudienceEnded, {"people": _SPEAKER, "why": Dismissal.NO_TIME}),              # seen
    Section.ATTITUDEPEACE: (AudienceEnded, {"people": _SPEAKER, "why": Dismissal.SPARED}),          # seen
    Section.ATTITUDE: (AudienceEnded, {"people": _SPEAKER, "why": Dismissal.WARNED}),               # seen (h622)
    Section.PEACENOBETRAY: (AudienceEnded, {"people": _SPEAKER, "why": Dismissal.DISTRUST}),        # seen
    Section.CONTINUEWAR: (AudienceEnded, {"people": _SPEAKER, "why": Dismissal.WAR_GOES_ON}),       # seen (h12a)
    Section.PARLEYOK: (ParleyAnswered, {"granted": True}),                                          # seen
    Section.PARLEYGOAWAY: (ParleyAnswered, {"granted": False}),                                     # seen
    Section.PARLEYBUSY: (ParleyAnswered, {"granted": False, "busy": True}),                         # seen
    Section.PARLEYWAITING: (ParleyPending, {"people": _S2}),                                        # seen; the people in the sentence
    # an emissary's boast of a new advance (not a wonder): "... as the Vikings demonstrate the wonders of Construction."
    Section.GAPE: (AdvanceDiscovered, {"people": _S1, "advance": _S2}),                                # seen
    Section.WARENDS: (TreatyChanged, {"change": TreatyChange.CEASE_FIRE_SIGNED, "people": _S0, "other": _S1}),  # seen
    Section.PEARLHARBOR: (ShipsCaughtInPort, {"people": _S0, "unit": _S1, "victims": _S2}),         # seen
    Section.CAPTUREWONDER: (WonderCaptured, {"wonder": _S1}),                                       # seen
    Section.LOSTWONDER: (WonderCaptured, {"wonder": _S1, "lost": True}),
    Section.NEWXFORM: (RuleExplained, {"subject": RuleSubject.TRANSFORM_ORDER}),                     # seen
    Section.NEWPARADROP: (RuleExplained, {"subject": RuleSubject.PARADROP_ORDER, "number": _N0}),     # seen
    Section.BARRACKS: (BarracksSold, {"advance": _S0, "gold": _N0}),                                # seen
    Section.DESERT: (BribeUnaffordable, {"people": _S0, "unit": _S1, "price": _N0}),                 # seen
    Section.UPGRADE: (UnitsUpgraded, {"wonder": _S2, "old": _S0, "new": _S1}),                     # seen
    Section.NOTORIOUSSMALL: (ReputationWarned, {"people": _SPEAKER, "wronged": _S1}),                # seen
    Section.NOTORIOUSBIG: (ReputationWarned, {"people": _SPEAKER, "wronged": _S1, "legendary": True}),
    Section.NOTORIOUSHATE: (ReputationWarned, {"people": _SPEAKER, "wronged": _S1, "hated": True}),
    # our refusal to withdraw from their land (VIOLATOR) answered with war: "So be it! Americans shall long remember
    # your treachery! Prepare yourself for WAR!"
    Section.VIOLATE: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),      # seen
    Section.RID0: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),         # seen: "Prepare for WAR!"
    Section.PROVOKE0: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),     # seen: "your vile provocations"
    Section.PROVOKE1: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),     # seen: "a lesson in manners"
    Section.PROVOKE2: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _SPEAKER}),     # seen: "insulted us for the last time"
    Section.SNEAK: (TreatyChanged, {"change": TreatyChange.WAR_DECLARED, "people": _S0, "by_arms": True}),   # seen
    Section.INIT: (LeaderAppointed, {"leader": _S0, "people": _S1, "knowledge": _S2}),               # seen
    Section.PARLEYACCEPT: (OfferAccepted, {"ours": False}),                                         # seen
    Section.PARLEYACCEPT2: (OfferAccepted, {"ours": True}),                                         # seen
    Section.PLANRETIRE: (RetirementPlanned, {"title": _S0, "leader": _S1}),                         # seen
    Section.BATTERY: (CityBuilt, {"item": _S1, "city": _S2}),                                       # seen
    Section.ATTITUDEALLY: (ProposalDeclined, {"people": _SPEAKER, "reason": DeclineReason.ALLIANCE_KEPT}),
    Section.ALLIANCENOTHANKS: (ProposalDeclined, {"people": _SPEAKER, "reason": DeclineReason.NO_NEED_OF_ALLIANCE}),
    Section.ATWAR: (ProposalDeclined, {"people": _SPEAKER, "reason": DeclineReason.ALREADY_AT_WAR, "other": _S1}),
    Section.AIRLIFT: (AirliftDone, {"origin": _S0, "destination": _S1}),                            # seen
    Section.USEWEAPONS: (NuclearWeaponsUsed, {"people": _S0}),                                       # seen
    Section.ALREADYAIRLIFT: (RuleExplained, {"subject": RuleSubject.ONE_AIRLIFT_A_TURN}),               # seen
    Section.NEWRAILROAD: (RuleExplained, {"subject": RuleSubject.RAILROAD_ORDER}),                         # seen
    Section.FIRSTMOVE: (RuleExplained, {"subject": RuleSubject.FIRST_MOVE}),       # seen
    Section.COMPLETE2: (RuleExplained, {"subject": RuleSubject.NO_PURCHASE_IN_DISORDER}),   # seen: Buy in a rioting city
}

#: the sections that become events
EVENT_TOPICS = frozenset(_TOPICS)


#: The same notices come without their template placeholders at times - the game has written the sentence itself
#: (3,847 FOODSHORTAGE and 430 DISORDER notices of the campaign came so, and the cities in disorder went uncalmed) -
#: and the field is then read from the sentence: a pattern per field, tried when the placeholder is missing.
_TEXT: Mapping[str, Mapping[str, "re.Pattern[str]"]] = {
    Section.DISORDER: {"city": re.compile(r"^Civil Disorder in (?P<v>.+?)\.")},
    Section.RESTORED: {"city": re.compile(r"^Order restored in (?P<v>.+?)\.")},
    Section.BUILT: {"city": re.compile(r"^(?P<v>.+?) builds "), "item": re.compile(r"^.+? builds (?P<v>.+?)\.?$")},
    Section.WEDONTLOVEKING: {"city": re.compile(r"celebration cancelled in (?P<v>.+?)\.")},
    Section.FOODSHORTAGE: {"city": re.compile(r"^(?P<v>.+?) is running dangerously low on food")},
    Section.FURTHERGROWTH: {"city": re.compile(r"^(?P<v>.+?) requires .+? for further growth"),
                      "improvement": re.compile(r"^.+? requires (?P<v>.+?) for further growth")},
    Section.POLLUTION: {"city": re.compile(r"^Pollution near (?P<v>.+?)\.")},
    Section.CIVADVANCE: {"people": re.compile(r"^(?P<v>.+?) (?:scientists|wise men) discover"),
                   "advance": re.compile(r"discover the secret of (?P<v>.+?)\.?$")},
    Section.FOUNDED: {"city": re.compile(r"^(?P<v>.+?) Founded: "), "year": re.compile(r" Founded: (?P<v>.+?)\.?$")},
    Section.INIT: {"leader": re.compile(r"^(?P<v>.+?), you have risen"), "people": re.compile(r"leader of the (?P<v>.+?)\."),
             "knowledge": re.compile(r"have knowledge of (?P<v>.+?)\.?\s*$")},
    Section.BADSPACE: {"city": re.compile(r"^(?P<v>.+?) is building SS "),
                 "part": re.compile(r"^.+? is building (?P<v>SS .+?), but no more are required")},
    Section.PARLEYCANCEL: {"people": re.compile(r"^The (?P<v>.+?) have broken off negotiations")},
    Section.PARLEYWAITING: {"people": re.compile(r"great leader of the (?P<v>.+?)\.\"?\s*$")},
    # an emissary's withdrawal demand shown under another window (b385 t501: PLEASECITIES under the audience's
    # portrait came without its placeholders and reached the bot untyped)
    Section.PLEASECITIES: {"city": re.compile(r"from the vicinity of\s+(?P<v>.+?)\s+and all other")},
    Section.NEARCITY: {"city": re.compile(r"leave the vicinity of\s+(?P<v>.+?)\s+immediately")},
    Section.ADMIRECITY: {"city": re.compile(r"our glorious city of\s+(?P<v>.+?)\.\s")},
    Section.PLEASECITY: {"city": re.compile(r"from the vicinity of\s+(?P<v>.+?)\.\s*\"?$")},
    Section.INTRUDERS: {"city": re.compile(r"violated the territory of\s+(?P<v>.+?)\s+and other cities")},
    Section.INTRUDER: {"city": re.compile(r"territory of our city\s+of\s+(?P<v>.+?)\.\s")},
}


_REPORTED = re.compile(r"^(?P<people>.+?) (?:develop (?P<advance>.+?)|acquire (?P<got>.+?)(?: from the (?P<source>.+?))?)!"
                       r"(?:\s*\((?P<unlocks>.*)\))?\s*$")


_UNRESOLVED = object()


def _entity(annotation: str, value: object, rules: Rulebook | None, towns: TownLookup | None = None) -> object:
    """A placeholder's value as the field's type wants it: an advance, a people, an improvement looked up in the
    rulebook by its name (the one object the rulebook holds for it); anything else as it stands. _UNRESOLVED where
    the field wants an entity and there is no rulebook, or it does not know the name."""
    if re.search(r"\bTown\b", annotation):
        return (towns or Town)(str(value).strip()) if isinstance(value, str) else _UNRESOLVED
    if isinstance(value, str):
        text = value.strip()
        converted: object = _UNRESOLVED
        if annotation.startswith("Year"):
            converted = year_of(text)
        elif annotation.startswith("Count"):
            converted = int(text.replace(",", "")) if text.replace(",", "").isdigit() else None
        elif annotation.startswith("Government"):
            converted = Government.from_label(text)
        elif annotation.startswith("AnyGood"):
            converted = good_of(text)
        elif annotation.startswith("Ranking"):
            converted = next((r for r in Ranking if r.value == text.upper()), None)
        elif annotation.startswith("Uprising"):
            converted = next((u for u in Uprising if u.value.lower() == text.lower()), None)
        elif annotation.startswith("frozenset[Improvement | Advance]"):
            words = [w.strip() for w in re.split(r",|\band\b", text) if w.strip()]
            known = [_SKILLS.get(w.lower()) or (rules.advance_named(w) if rules is not None else None) for w in words]
            converted = frozenset(k for k in known if k is not None) if words and all(known) else None
        if converted is not _UNRESOLVED:
            return converted if converted is not None else _UNRESOLVED
    for kind in ("Advance", "People", "ImprovementType", "UnitType", "Buildable"):
        if re.search(rf"\b{kind}\b", annotation):
            if rules is None or not isinstance(value, str):
                return _UNRESOLVED
            name = value.strip()
            found: object = rules.advance_named(name) if kind == "Advance" else \
                rules.people_named(name) if kind == "People" else \
                rules.improvement_type(name) if kind == "ImprovementType" else \
                rules.unit_type(name) if kind == "UnitType" else rules.buildable_named(name)
            if found is None and kind == "Advance":
                found = rules.advance_named(re.sub(r"\s+\d+$", "", name))   # "Future Technology 27": the advance, counted
            return found if found is not None else _UNRESOLVED
    return value


def _built_in(message: str, rules: Rulebook | None = None, towns: TownLookup | None = None) -> "AnyEvent | None":
    """A notice the game writes in code (topic "?"), read from its sentence: a report of another people's advance,
    or the sentence of a section the game showed without naming it ("Order restored in Issus.", "Cannae II builds
    Library."), tried against each section's sentence patterns (_TEXT)."""
    m = _REPORTED.match(message.strip())
    if m is None:
        for topic, patterns in _TEXT.items():
            if all(p.search(message) for p in patterns.values()):
                event = parse_event(topic, {}, message=message, rules=rules, towns=towns)
                if event is not None:
                    return replace(event, topic="?")
        return None
    if rules is None:
        return None
    people, advance = rules.people_named(m.group("people")), rules.advance_named(m.group("advance") or m.group("got"))
    source = rules.people_named(m.group("source")) if m.group("source") else None
    # ... or a wonder it came from ("Aztecs acquire Gunpowder from the Great Library!", b1213 s2 t166-205)
    wonder = rules.improvement_type(m.group("source")) if m.group("source") and source is None else None
    if people is None or advance is None or (m.group("source") and source is None and wonder is None):
        return None
    return AdvanceDiscovered("?", people, advance, source, wonder=wonder)


def sections_of(kind: type[Event]) -> frozenset[str]:
    """The sections of GAME.TXT whose notice is an event of `kind` (OurTurn: OURTURNTOMOVE, CASUALTY, CASUALTIES)."""
    return frozenset(section for section, (k, _) in _TOPICS.items() if k is kind)


#: the notices whose title is our ruler, "%STRING0 %STRING1" ("Comrade Hammurabi"): where the placeholders come
#: without their values, the dialog's title gives them (`_ruler_in`) - b769 s1 read "President Caesar" untyped 10 times
_RULER_TITLED = frozenset({Section.OURTURNTOMOVE, Section.CASUALTY, Section.CASUALTIES})


def _ruler_in(title: str, rules: Rulebook | None) -> tuple[str, str] | None:
    """Our ruler's title and name in a dialog's title ("Comrade Hammurabi" → "Comrade", "Hammurabi"): the name the
    rules' leader table gives a people (`Rulebook.people_led_in`), the ruler's title the words before it (a title
    may be two words: "High Priest"). None where no leader's name of the table ends the title."""
    t = title.strip()
    people = rules.people_led_in(t) if rules is not None else None
    if people is None or t == people.leader:
        return None
    return t[:-len(people.leader)].strip(), people.leader


def parse_event(topic: str, params: Mapping[str, str | int], speaker: "str | People | None" = None,
                message: str = "", rules: Rulebook | None = None, towns: TownLookup | None = None,
                title: str = "") -> AnyEvent | None:
    """The event behind a dialog, or None when the section is unknown or a value is missing (the dialog's text applies
    then). `speaker` is the people an emissary's title names (a People, or its word), for what an emissary says;
    `message` is the dialog's text, read for a field whose placeholder the game left out (_TEXT); `title` the
    dialog's title, read for our ruler where the notice's placeholders came empty (_RULER_TITLED)."""
    if topic == "?":
        return _built_in(message, rules, towns)
    if topic not in _TOPICS:
        return None
    if topic in _RULER_TITLED and not params.get(_S0) and not params.get(_S1) \
            and (ruler := _ruler_in(title, rules)) is not None:
        params = {**params, _S0: ruler[0], _S1: ruler[1]}
    cls, spec = _TOPICS[topic]
    wanted = {f.name: f.type for f in fields(cls)}
    values: dict[str, Any] = {"topic": topic}
    from_text = _TEXT.get(topic, {})
    for name, source in spec.items():
        if source == _SPEAKER:
            if not speaker:
                return None
            who = speaker if isinstance(speaker, People) else _entity(str(wanted[name]), speaker, rules)
            if who is _UNRESOLVED:
                return None
            values[name] = who
            continue
        if isinstance(source, tuple):                 # several placeholders in one field (a city's three demands)
            parts = tuple(str(params.get(s, "")) for s in source)
            if any(not p for p in parts):
                return None
            if "Good" in str(wanted[name]):
                values[name] = tuple(good_of(p) for p in parts)
            elif "bool" in str(wanted[name]):
                values[name] = tuple(not p.strip().startswith("(") for p in parts)
            else:
                values[name] = parts
            continue
        if not (isinstance(source, str) and source[:6] in ("STRING", "NUMBER")):
            values[name] = source
            continue
        value = params.get(source)
        number = "int" in str(wanted[name])
        marked = params.get("PEOPLE" + source[6:]) if source.startswith("STRING") else None
        if rules is not None and isinstance(marked, int) and re.search(r"\bPeople\b", str(wanted[name])) \
                and (who := rules.people_in_slot(params, source)) is not None:
            values[name] = who                         # the people the game named there (a blank tribe's too)
            continue
        if (value is None or value == "") and name in from_text and message:
            found = from_text[name].search(message)
            if found is not None:
                value = found.group("v").strip()
        if value is None or value == "" or number != isinstance(value, int):
            return None
        entity = _entity(str(wanted[name]), value, rules, towns)
        if entity is _UNRESOLVED:
            return None                                # a name the rulebook does not know: the dialog's text applies
        values[name] = entity
    event = cls(**values)
    if isinstance(event, HistoryWritten) and rules is not None:
        event = replace(event, order=history_order(message, rules))
    return event  # type: ignore[return-value]  # the class comes from _TOPICS and is part of AnyEvent


#: a line of the historian's list - "1.  The Glorious Civilization of the Greeks" - written by the game in code; the
#: notice's text comes joined into one line, so a place ends where the next begins
_HISTORY_PLACE = re.compile(r"(\d+)\.\s+The (" + "|".join(r.value for r in HistoryRank) + r") Civilization of the (.+?)"
                            r"(?=\s+\d+\.\s+The |\s*$)")


def history_order(message: str, rules: Rulebook) -> tuple[HistoryPlace, ...]:
    """The historian's list in the notice's text, best first."""
    return tuple(HistoryPlace(int(m[1]), HistoryRank(m[2]), rules.people_shown(m[3]))
                 for m in _HISTORY_PLACE.finditer(message))
