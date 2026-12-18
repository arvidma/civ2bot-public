"""Before the game: the main menu and the setup of a new game.

`GameSetup` describes the choices in the dialogs the game goes through (world size, difficulty, number of
civilizations, barbarians, gender, tribe, name, city style). Each field is the text – or the start of the text – of
the option to pick; None = the game's default. Everything goes through the same dialog answers as the rest of the API.

Loading a saved single-player game is `Player.load_game()`.

Network game (TCP/IP on the same network): the host runs `host_new_game()` or `host_saved_game()` and ends up in the
waiting room ("Available Players"); others run `find_games()` and `join()`; the host sees them in `waiting_room()` and
presses `start_game()`. After that EVERYONE goes through their own setup (profile, civilization, gender, tribe, name,
city style) – the players wait for each other, so drive `setup_step()` for all of them until it returns True.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Mapping, Sequence

from .logs import ActionKind, action
from .client import Civ2Error, DialogTimeout, QuestionPending, StaleDialog
from .plans import DecisionPending, PlanRejected
from .rulebook import People
from .turn import host_quit_wait
from .world import Government
from .words import WAIT_SECTIONS, Fit, Line, Phrase, Section, game_words

if TYPE_CHECKING:
    from .player import Dialog, Player


@game_words(Fit.LINE)
class WorldSize(Enum):                            # the values are the dialog's words, as the options begin
    SMALL = "Small"
    NORMAL = "Normal"
    LARGE = "Large"


@game_words(Fit.LINE)
class Difficulty(Enum):
    CHIEFTAIN = "Chieftain"
    WARLORD = "Warlord"
    PRINCE = "Prince"
    KING = "King"
    EMPEROR = "Emperor"
    DEITY = "Deity"


@game_words(Fit.LINE)
class Barbarians(Enum):
    VILLAGES_ONLY = "Villages Only"
    ROVING_BANDS = "Roving Bands"
    RESTLESS_TRIBES = "Restless Tribes"
    RAGING_HORDES = "Raging Hordes"


@game_words(Fit.LINE)
class LandMass(Enum):
    SMALL = "Small"
    NORMAL = "Normal"
    LARGE = "Large"


@game_words(Fit.LINE)
class LandForm(Enum):
    ARCHIPELAGO = "Archipelago"
    VARIED = "Varied"
    CONTINENTS = "Continents"


@game_words(Fit.LINE)
class Climate(Enum):
    ARID = "Arid"
    NORMAL = "Normal"
    WET = "Wet"


@game_words(Fit.LINE)
class Temperature(Enum):
    COOL = "Cool"
    TEMPERATE = "Temperate"
    WARM = "Warm"


@game_words(Fit.LINE)
class Age(Enum):
    YOUNG = "3 billion years"
    MIDDLE = "4 billion years"
    OLD = "5 billion years"


@game_words(Fit.LINE)
class Rule(Enum):
    """The custom features of "Customize Rules" (the checkboxes, by their labels)."""
    SIMPLIFIED_COMBAT = "Simplified Combat"
    FLAT_WORLD = "Flat World"
    SELECT_OPPONENTS = "Select Computer Opponents"
    ACCELERATED_STARTUP = "Accelerated Startup"
    BLOODLUST = "Bloodlust (No spaceships allowed)"
    NO_RESTART = "Don't Restart Eliminated Players"


#: the multiplayer feature that lets a player join a game in progress - and a lost seat come back (Lobby.rejoin)
OPEN_GAME = Line.OPEN_GAME_PLAYERS_CAN_JOIN_DURING_A_GAME
#: the multiplayer feature "simultaneous moves": every human moves at once, the AIs after them. Offered only when CIV.INI
#: says `Simultaneous=1` at the game's start (game-internals, "Simultaneous moves")
SIMULTANEOUS_MOVES = Line.HUMANS_MOVE_UNITS_AT_THE_SAME_TIME


@game_words(Fit.LINE)
class Gender(Enum):
    MALE = "Male"
    FEMALE = "Female"


#: the governments in the order "Set Your Official Titles" lists them
#: the governments of the Titles page, in its order
TITLE_GOVERNMENTS = (Government.ANARCHY, Government.DESPOTISM, Government.MONARCHY, Government.COMMUNISM,
                     Government.FUNDAMENTALISM, Government.REPUBLIC, Government.DEMOCRACY)


@game_words(Fit.LINE)
class CityStyle(Enum):
    """The look of a new tribe's cities ("Select Your City Style")."""
    BRONZE_AGE = "Bronze Age Monolith"
    CLASSICAL = "Classical Forum"
    FAR_EAST = "Far East Pavilion"
    MEDIEVAL = "Medieval Castle"


@game_words(Fit.LINE)
class TurnTimer(Enum):
    """A network game's longest turn ("Maximum Time Per Player Turn")."""
    UNLIMITED = "Unlimited"
    SECONDS_30 = "30 Seconds"
    MINUTE_1 = "1 Minute"
    MINUTES_2 = "2 Minutes"
    MINUTES_3 = "3 Minutes"
    MINUTES_5 = "5 Minutes"


@dataclass(frozen=True)
class CustomTribe:
    """A tribe of our own ("Select Your Tribe" → Custom): its leader, its name and adjective, and the leader's title
    under each government ("Titles"; the governments of TITLE_GOVERNMENTS - those left out keep the game's)."""
    leader: str                                   # "Botulf"
    name: str                                     # "Moomins"
    adjective: str                                # "Moomin"
    titles: Mapping[Government, str] = field(default_factory=dict)   # {Government.DEMOCRACY: "Kingpin"}

    def __post_init__(self) -> None:
        unknown = set(self.titles) - set(TITLE_GOVERNMENTS)
        if unknown:
            raise ValueError(f"the Titles page has no {', '.join(sorted(g.value for g in unknown))}")


@dataclass(frozen=True)
class GameSetup:
    """The choices for a new game. None = the game's default."""
    world_size: WorldSize | None = None
    map_size: tuple[int, int] | None = None       # a custom world, (x, y) squares: each 20-250, x·y 1000-10000
    difficulty: Difficulty | None = None
    competition: int | None = None                # number of civilizations, 3–7 ("5 Civilizations")
    barbarians: Barbarians | None = None
    gender: Gender | None = None
    tribe: People | None = None                   # the tribe, by the People the list names (People.named before a game)
    custom_tribe: CustomTribe | None = None      # a tribe of our own instead
    leader_name: str | None = None                # None = the tribe's historical leader
    city_style: CityStyle | None = None
    # the world ("Customize World" in the menu; set any of these and the game is started that way):
    land_mass: LandMass | None = None
    land_form: LandForm | None = None
    climate: Climate | None = None
    temperature: Temperature | None = None
    age: Age | None = None
    # a premade world ("Start on Premade World"): the map file as the game's directory sees it ("WORLD_S.MP"), and
    # whether its resources and villages and the players' starting places are placed anew (None = the game's default)
    premade_world: str | None = None
    random_resources: bool | None = None
    random_starts: bool | None = None
    # the rules ("Customize Rules"; set any of these and the game is started that way):
    rules: Mapping[Rule, bool] | None = None      # the custom features: Bloodlust (no spaceships), Flat World ...
    starting_year: int | None = None              # with Accelerated Startup: -3600, -3200 (before Christ)
    opponents: tuple[People, ...] | None = None   # with Select Computer Opponents: the peoples wanted;
                                                  # each "Select Opponent #N" takes the one of them it offers, and
                                                  # where it offers none the game's random choice
    # network game only:
    take_over: People | int | None = None         # which civilization we take in the "Player N:" list: a people, or k:
                                                  # the k-th still alive; see setup_step
    turn_timer: TurnTimer | None = None
    multiplayer_features: Mapping[str, bool] | None = None   # the checkboxes in "Select Multiplayer Features", by label


    def __post_init__(self) -> None:
        if self.premade_world is not None and (_customized(self) or self.map_size is not None or self.world_size is not None):
            raise ValueError("a premade world brings its own size and land")
        if self.tribe is not None and self.custom_tribe is not None:
            raise ValueError("a tribe of the game's or one of our own, not both")
        if self.map_size is not None:
            x, y = self.map_size
            if not (20 <= x <= 250 and 20 <= y <= 250 and 1000 <= x * y <= 10000):
                raise ValueError(f"a world of {x}x{y} squares: the game wants each side 20-250 and x·y 1000-10000")

    def custom_rules(self) -> dict[Rule, bool] | None:
        """The features to set in "Customize Rules", None for the standard rules: those asked for, and the ones a
        starting year or chosen opponents need."""
        wanted = dict(self.rules or {})
        if self.starting_year is not None:
            wanted.setdefault(Rule.ACCELERATED_STARTUP, True)
        if self.opponents is not None:
            wanted.setdefault(Rule.SELECT_OPPONENTS, True)
        return wanted or None


@dataclass(frozen=True)
class Scenario:
    """What the game says about a scenario before it is played: its own title, its briefing and the powers offered.

    A scenario brings its own rules, map and starting position, and its powers are named by the game rather than
    by the rulebook - "Persians (Darius)" - so each is a People of that name and leader, not one of a rulebook's
    (`People.named`: id -1)."""
    title: str                                    # "Alexander the Great"
    briefing: tuple[str, ...]                     # what the scenario says about itself: length, object, special rules
    powers: tuple[People, ...]


@game_words(Fit.LINE)
class MoveOrder(Enum):
    """How the humans of a network game move: one after another, or all at once ("simultaneous moves", the AIs
    still after them). The host chooses it in Select Multiplayer Features (`SIMULTANEOUS_MOVES`); a player reads it
    in the game's profile - Game → Game Profile, and the game list's description - beside the difficulty:
    "Chieftan (Simultaneous)", "King (Turn Based)" (LABELS.TXT)."""
    TURN_BASED = "Turn Based"
    SIMULTANEOUS = "Simultaneous"


_IN_BRACKETS = re.compile(r".*\((.+)\)\s*")


def move_order_in(lines: Sequence[str]) -> MoveOrder | None:
    """The move order a game's description names (`GameProfile.lines`, `GameListing.details`): the line whose
    bracketed word is one - "Chieftan (Simultaneous)"; None where no line names one."""
    words = {m.value: m for m in MoveOrder}
    for line in lines:
        m = _IN_BRACKETS.fullmatch(line)
        if m is not None and m[1].strip() in words:
            return words[m[1].strip()]
    return None


@dataclass(frozen=True)
class GameProfile:
    """A network game's profile as Game → Game Profile shows it in the game: its name, host, rules, difficulty and
    move order, map size, production and moves, barbarians, timer and civilizations, one line each."""
    lines: tuple[str, ...]
    move_order: MoveOrder | None                  # None: a description that names none (not seen in the game)


@dataclass(frozen=True)
class GameListing:
    """A game in the "Multiplayer Games" list with the game's own description (host, difficulty, map, timer ...)."""
    name: str
    details: tuple[str, ...]

    @property
    def move_order(self) -> MoveOrder | None:
        """Whether the game's humans move one after another or at once, as its description says."""
        return move_order_in(self.details)


@dataclass(frozen=True)
class WaitingRoom:
    """The host's waiting room "Available Players": those who have joined so far."""
    players: tuple[str, ...]


@dataclass(frozen=True)
class FinalScore:
    """What the game shows when a game ends: the score line by line and the rating in percent."""
    lines: tuple[str, ...]                        # "Viking Citizens (0)", "Barbarians: (-50)", "Total Score: 0" ...
    total: int | None
    rating_percent: int | None                    # "CIVILIZATION RATING: 0%"


#: the dialog's section in GAME.TXT → the field in GameSetup that governs the choice
SCORE_LOOK = 6.0                                  # seconds the closing score stands before it is answered (_score_screens)
_WAITING_ROOM, _GAME_LIST = "Available Players", "Multiplayer Games"
_NET_NAME_TITLE, _GAME_NAME_TITLE = "Please Enter Your Net Name", "Please Enter Your Game Name"   # NETNAME, GAMENAME
#: the dialogs of the main menu and of a game start, up to the game's first event
GAME_START = (Section.MAINMENU, Section.MULTITYPE2, Section.NETWORKTYPE, Section.LAN1, Section.NETNAME,
              Section.GAMENAME, Section.SIZEOFMAP, Section.DIFFICULTY, Section.ENEMIES, Section.ENEMIES2,
              Section.BARBARITY, Section.RULES, Section.ADVANCEDMP, Section.GAMETIMER, Section.GAMEPROFILE,
              Section.GENDER, Section.TRIBE, Section.NAME, Section.CUSTOMCITY, Section.ADVANCED, Section.ACCELERATED,
              Section.OPPONENT, Section.CUSTOMTRIBE, Section.CUSTOMTRIBE2, "?")
# Dialogs the game builds in code (section "?", as some of a game start's are) that come up only in a game running:
# a bot started again with one of them up (a stack's unit to activate, b008) took the game for one being started
IN_GAME_UNNAMED = frozenset({Line.SELECT_UNIT_TO_ACTIVATE})


def _in_game_unnamed(d: "Dialog", player: "Player") -> bool:
    """A dialog built in code (section "?") that comes up only in a game running: one of IN_GAME_UNNAMED, or a notice
    the events read from its sentence (another people's advance reported: "Vikings acquire Feudalism from the
    Romans!" - b844 t323, a bot restarted by a deploy with it up waited for a game start for 15 minutes, and the
    match was revived from its last save). Asked only once the map holds something of ours (`Lobby.in_game`)."""
    if d.title in IN_GAME_UNNAMED:
        return True
    if d.section != "?":
        return False
    from .events import parse_event
    try:
        return parse_event("?", {}, message=" ".join(d.text), rules=player.rulebook) is not None
    except Civ2Error:
        return False


LIFELESS = re.compile(r"\(0 Cities, 0 Units\)")   # a people destroyed, still in a saved game's "Player N:" list
_CHOICES: dict[str, str] = {Section.GAMETIMER: "turn_timer", Section.SIZEOFMAP: "world_size",
                            Section.DIFFICULTY: "difficulty", Section.ENEMIES: "competition",
                            Section.ENEMIES2: "competition", Section.BARBARITY: "barbarians",
                            Section.GENDER: "gender", Section.TRIBE: "tribe", Section.CUSTOMCITY: "city_style",
                            Section.CUSTOMLAND: "land_mass", Section.CUSTOMFORM: "land_form",
                            Section.CUSTOMCLIMATE: "climate", Section.CUSTOMTEMP: "temperature",
                            Section.CUSTOMAGE: "age", Section.ACCELERATED: "starting_year"}


def _customized(setup: GameSetup) -> bool:
    """Whether the world is customized: the game is then started with "Customize World" instead of "Start a New ..."."""
    return any(v is not None for v in (setup.land_mass, setup.land_form, setup.climate, setup.temperature, setup.age))
#: dialogs in the setup that are always answered with the default
_DEFAULTS = (Section.GAMEPROFILE,)


class TooFewCivilizations(PlanRejected):
    """The game placed fewer civilizations than asked for: it gives each a start on land of its own, and a small or
    watery world may not have room for them all - a different world each time (32x32 squares, seven asked for: 5,
    4, 6 and 2 placed). The game is running, at its first notice: play it as it is, or `Lobby.start_over` for
    another world."""

    def __init__(self, placed: int, asked: int):
        super().__init__(f"the world has room for {placed} of the {asked} civilizations asked for: the game is "
                         f"running; play it, or start over for another world")
        self.placed, self.asked = placed, asked


BACK_OUT = 15.0                      # seconds to back out of the setup dialogs after a choice we cannot make


# --- how a join of a game in progress ends (Lobby.rejoin): a value, once the menus were walked ------------------------
@dataclass(frozen=True)
class Joined:
    """The seat is back in the game as its people."""
    people: People


@dataclass(frozen=True)
class NotAdvertised:
    """The game is not in the LAN menu's list: `listed` is what is."""
    listed: tuple[str, ...]

    def __str__(self) -> str:
        return f"the game is not advertised: {list(self.listed)}"


@dataclass(frozen=True)
class ClosedGame:
    """The game is closed to players joining during it (hosted without OPEN_GAME)."""

    def __str__(self) -> str:
        return f"the game is closed to players joining during it (hosted without {OPEN_GAME!r})"


@dataclass(frozen=True)
class WrongPeople:
    """The seat joined, but as another people than it asked for (the game's list hands over the first no human
    holds): it is in the game, and has to leave it and join again."""
    wanted: People
    got: People | None

    def __str__(self) -> str:
        return f"joined as the {self.got or 'unknown'}, not the {self.wanted}: the game handed the seat another row"


@dataclass(frozen=True)
class JoinFailed:
    """The join did not go through, in the game's or the API's words (a dialog that did not come, a timeout)."""
    says: str

    def __str__(self) -> str:
        return self.says


JoinStop = NotAdvertised | ClosedGame | WrongPeople | JoinFailed


@dataclass(frozen=True)
class NotJoined:
    """The seat is not back as its people: `why` says what ended the join; `in_game` when it is in the game all the
    same (WrongPeople), else back at the main menu."""
    why: JoinStop
    in_game: bool = False

    def __str__(self) -> str:
        return str(self.why)


JoinResult = Joined | NotJoined


class JoinedAsAnother(Civ2Error):
    """A seat that joined a game in progress plays another people than it asked for (`Lobby.rejoin`): the host
    counts it as the one asked for and waits on moves that never come. The seat's game has to go and join again."""

    def __init__(self, wanted: People, got: People | None):
        super().__init__(f"joined as the {got or 'unknown'}, not the {wanted}: the game handed the seat another row")
        self.wanted, self.got = wanted, got


def _scenario_power(row: str) -> People:
    """A scenario's power as its list writes it - "Persians (Darius)" - as a People of that name and leader."""
    m = re.match(r"\s*(.+?)\s*(?:\((.+)\))?\s*$", row)
    name, leader = (m[1], m[2] or "") if m else (row.strip(), "")
    return People(-1, name, name, leader)


class NotInSavedGame(PlanRejected):
    """The people to take over is not in the saved game's "Player N:" list: it was destroyed before the save (the
    list leaves a destroyed people out - b797's Germans, destroyed at t285, in its t305 save). `people` names it."""
    def __init__(self, message: str, people: People) -> None:
        super().__init__(message)
        self.people = people


def take_over_row(options: Sequence[str], take_over: "People | int") -> int:
    """The row of a saved game's "Player N:" list to take: the one that begins with the people's name ("Vikings (Canute)
    (3 Cities, 12 Units)"), or with "@k" the k-th people still alive, counted round - a campaign that starts several
    matches from one save rotates its seats through the peoples this way."""
    if isinstance(take_over, int):
        living = [i for i, o in enumerate(options) if not LIFELESS.search(o)]
        if not living:
            raise PlanRejected(f"no people alive to take over: {list(options)}")
        return living[take_over % len(living)]
    rows = [i for i, o in enumerate(options) if o.startswith(take_over.plural + " (")]
    if not rows:
        raise NotInSavedGame(f"the {take_over.plural} are not in the list (destroyed): {list(options)}", take_over)
    if len(rows) != 1:
        raise PlanRejected(f"{take_over!r} is not (unambiguously) available to take over: {list(options)}")
    return rows[0]


class Lobby:
    def __init__(self, player: "Player"):
        self._p = player
        self._setup_begun = False
        self._tribe_taken = 0
        self._titles_given = False
        self._idle_since: float | None = None

    def at_main_menu(self) -> bool:
        d = self._p.dialog()
        return d is not None and d.section == Section.MAINMENU

    @action(ActionKind.NEW_GAME)
    def new_game(self, setup: GameSetup = GameSetup(), timeout: float = 180) -> None:
        """The main menu → Start a New Game → the setup dialogs → the world is built → the game is running.
        The game's first event ("In the Beginning ...") is left unanswered for whoever is going to play."""
        if not self.at_main_menu():
            raise PlanRejected("the game is not at the main menu")
        if setup.premade_world is not None:
            self._p.answer(option=Line.START_ON_PREMADE_WORLD)
            self._p._fill_file_dialog(setup.premade_world)
        else:
            self._p.answer(option="Customize World" if _customized(setup) else "Start a New Game")
        self._run_setup(setup, timeout)
        placed = self.civilizations()
        if setup.competition is not None and placed < setup.competition:
            raise TooFewCivilizations(placed, setup.competition)

    def civilizations(self) -> int:
        """How many civilizations the game has (the barbarians not counted): once a game is started, the ones it
        found room for."""
        return bin(self._p.view._raw.game().active_civs & 0xFE).count("1")

    @action(ActionKind.START_OVER)
    def start_over(self, setup: GameSetup = GameSetup(), timeout: float = 180) -> None:
        """A new game in place of the one just started (after TooFewCivilizations): the start's notices answered,
        the game retired without looking back, and a new one set up - another world. May raise TooFewCivilizations
        again."""
        end = time.time() + 60
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section == Section.REALLYRETIRE:   # the Retire of a try before, asked behind a notice
                self._p.answer(option=Line.YES)
                self._score_screens(timeout)
                break
            if d is not None:                                  # the start's notices: In the Beginning, the first move ...
                self._p.answer(button=d.buttons[0] if d.buttons else "OK")
                self._p.wait_dialog_gone(d.section)
                continue
            if not self._p.can(Line.RETIRE):
                time.sleep(0.2)
                continue
            try:
                self.retire()
                break
            except (QuestionPending, PlanRejected, DialogTimeout, StaleDialog):
                # a notice came between the menu and its question, REALLYRETIRE was slow to come, or the question
                # closed under the click: the next lap answers what stands (b258's referee died on the timeout at its
                # second world, b306's on the stale question at its third)
                continue
        else:
            raise Civ2Error("could not retire the game to start over")
        self.new_game(setup, timeout)

    @action(ActionKind.BEGIN_SCENARIO)
    def begin_scenario(self, path: str, setup: GameSetup = GameSetup(), power: "People | int | None" = None,
                       timeout: float = 180) -> Scenario:
        """The main menu → Begin Scenario → the scenario file → its briefing → a power → the rest of the setup.

        `path` is the file as the game's own directory sees it (``scenario\\ALEXANDR\\Alexandr.scn``). The powers
        are the scenario's own, not the rulebook's tribes, so `power` is one of `Scenario.powers` - by name, a
        `People.named("Persians")` matches - or its row; None takes the first, which is the one the scenario puts at
        the top."""
        if not self.at_main_menu():
            raise PlanRejected("the game is not at the main menu")
        self._p.answer(option=Line.BEGIN_SCENARIO)
        self._p._fill_file_dialog(path)
        briefing = self._p._wait_dialog(Section.SCENARIO, 30)
        title, lines = briefing.title, tuple(t for t in briefing.text if t.strip())
        self._p.answer(button=Line.OK)
        self._p.wait_dialog_gone(Section.SCENARIO)
        powers = self._p._wait_dialog("?", 30)                  # the game builds this list in code: no section of its own
        if not powers.options:
            raise Civ2Error(f"the scenario offered no powers to play: {powers.title!r}")
        scenario = Scenario(title, lines, tuple(_scenario_power(o) for o in powers.options))
        row: int | None = None
        if isinstance(power, People):
            row = next((i for i, p in enumerate(scenario.powers) if p.plural == power.plural), None)
            if row is None:
                self._p.answer(button=Line.CANCEL)           # ... which brings the file dialog back: back out of that too
                self._p._cancel_file_dialog()
                raise PlanRejected(f"{power} is not one of the scenario's powers: {[str(p) for p in scenario.powers]}")
        elif power is not None:
            row = power
        self._p.answer(option=row if row is not None else 0, button=Line.OK)
        self._p.wait_dialog_gone()
        self._run_setup(setup, timeout)
        return scenario

    def _run_setup(self, setup: GameSetup, timeout: float) -> None:
        """The game's own sequence of setup dialogs, each answered from `setup` or with the default."""
        end = time.time() + timeout
        chosen: set[str] = set()
        while time.time() < end:
            d = self._p.dialog()
            if d is None:
                if chosen and self._p.window("map") is not None:
                    return                               # the map is shown without a dialog: the game is running
                time.sleep(0.1)
                continue
            try:
                if self._answer_setup(d, setup):
                    pass
                elif d.section in _CHOICES:
                    self._choose(d, getattr(setup, _CHOICES[d.section]))
                elif d.section == Section.NAME or Phrase.ENTER_YOUR_NAME in d.title:
                    self._p.answer(text=setup.leader_name) if setup.leader_name else self._p.answer(button=Line.OK)
                elif d.section in _DEFAULTS:
                    self._p.answer(button=Line.OK)
                elif d.section == Section.MAINMENU:
                    raise Civ2Error("the setup was cancelled: back at the main menu")
                elif chosen:
                    return                               # a game event (INIT ...): the game is running
                else:
                    raise Civ2Error(f"unexpected dialog in the setup: {d.section} {d.title!r}")
            except StaleDialog:
                continue                                 # gone between the look and the answer (b282's second world,
                                                         # after a retire): look again at what stands now
            chosen.add(d.section)
            self._p.wait_dialog_gone(d.section)       # the game's own sequence: on to the next one
        raise Civ2Error("timed out waiting for the new game to start")

    # --- network game -------------------------------------------------------------
    def open_lan_menu(self) -> None:
        """The main menu → Multiplayer Game → Network Game → TCP/IP. Ends in the "Local Area Network" menu."""
        if not self.at_main_menu():
            raise PlanRejected("the game is not at the main menu")
        self._p.answer(option=Line.MULTIPLAYER_GAME)
        self._p._wait_dialog(Section.MULTITYPE2, 15)
        self._p.answer(option=Line.NETWORK_GAME)
        self._p._wait_dialog(Section.NETWORKTYPE, 15)
        self._p.answer(option=Line.TCP_IP)
        self._p._wait_dialog(Section.LAN1, 15)

    def _at_lan_menu(self) -> None:
        d = self._p.dialog()
        if d is None or d.section != Section.LAN1:
            self.open_lan_menu()

    @action(ActionKind.HOST_GAME)
    def host_new_game(self, setup: GameSetup = GameSetup(), net_name: str = "host", game_name: str = "civ2bot",
                      timeout: float = 60) -> WaitingRoom:
        """Host a new network game: the LAN menu's "Start on Premade World" with `setup.premade_world` (its file
        picked in the file box), "Customize World" for a world customised, else "Start a New Multiplayer Game"; the
        setup dialogs answered from `setup` up to the waiting room."""
        self._at_lan_menu()
        if setup.premade_world is not None:
            self._p.answer(option=Line.START_ON_PREMADE_WORLD)
            self._p._fill_file_dialog(setup.premade_world)
        else:
            self._p.answer(option="Customize World" if _customized(setup) else "Start a New Multiplayer Game")
        return self._until_waiting_room(setup, net_name, game_name, timeout)

    @action(ActionKind.HOST_GAME)
    def host_saved_game(self, filename: str, net_name: str = "host", game_name: str = "civ2bot",
                        timeout: float = 60) -> WaitingRoom:
        """Host a saved network game (.net in the game directory): no setup, no world building."""
        self._at_lan_menu()
        self._p.answer(option=Line.LOAD_A_SAVED_MULTIPLAYER_GAME)
        self._p._fill_file_dialog(filename)
        return self._until_waiting_room(GameSetup(), net_name, game_name, timeout)

    def _until_waiting_room(self, setup: GameSetup, net_name: str, game_name: str, timeout: float) -> WaitingRoom:
        end = time.time() + timeout
        while time.time() < end:
            d = self._p.dialog()
            if d is None:
                time.sleep(0.1)
                continue
            section = d.section                       # what to wait for the game to move on from
            if d.title == _WAITING_ROOM:
                return self.waiting_room()
            elif self._answer_setup(d, setup):
                pass
            elif d.section in _CHOICES:
                self._choose(d, getattr(setup, _CHOICES[d.section]))
            elif d.section == Section.ADVANCEDMP:
                unknown = set(setup.multiplayer_features or {}) - {label for label, _ in d.checkboxes}
                if unknown:
                    raise PlanRejected(f"unknown multiplayer features {sorted(unknown)}: {[label for label, _ in d.checkboxes]}")
                self._p.answer(checkboxes=dict(setup.multiplayer_features or {}))
            elif d.section == Section.NETNAME or (d.section == "-" and d.title == _NET_NAME_TITLE):
                self._p.answer(text=net_name)             # the prompt read before its section was: known by its title
            elif d.section == Section.GAMENAME or (d.section == "-" and d.title == _GAME_NAME_TITLE):
                self._p.answer(text=game_name)
            elif d.section in _DEFAULTS:
                self._p.answer(button=Line.OK)
            else:
                raise Civ2Error(f"unexpected dialog while the game was being set up: {d.section} {d.title!r}")
            self._p.wait_dialog_gone(section)
        raise Civ2Error("timed out waiting for the waiting room")

    def waiting_room(self) -> WaitingRoom:
        d = self._p.dialog()
        if d is None or d.title != _WAITING_ROOM:
            raise PlanRejected("the waiting room is not shown (only the host has one)")
        return WaitingRoom(tuple(o for o in d.options if not o.startswith("<")))

    @action(ActionKind.START_GAME)
    def start_game(self) -> None:
        """The host presses Start Game. All players then go through `setup_step()`."""
        self.waiting_room()
        self._p.answer(button=Line.START_GAME)

    @action(ActionKind.GAME_PROFILE)
    def game_profile(self, timeout: float = 10) -> GameProfile:
        """In a network game: Game → Game Profile, its lines read and the box closed with OK - how a player looks up
        the game's setup, among it whether the humans move at once (`GameProfile.move_order`). PlanRejected where
        the menu does not offer it (no network game, or a window the game waits on stands: ModalWindowOpen)."""
        if not self._p.can(Line.GAME_PROFILE):
            raise PlanRejected("the menu offers no Game Profile now (not in a network game)")
        self._p.do(Line.GAME_PROFILE)
        d = self._p._wait_dialog(Section.GAMEPROFILE, timeout)
        lines = tuple(d.text)
        self._p.answer(button=Line.OK)
        self._p.wait_dialog_gone(Section.GAMEPROFILE)
        return GameProfile(lines, move_order_in(lines))

    def find_games(self, net_name: str = "player", wait: float = 10) -> tuple[GameListing, ...]:
        """The LAN menu → Join a Multiplayer Game → the list of games advertised on the network (searched for `wait` seconds)."""
        d = self._p.dialog()
        if d is None or d.title != _GAME_LIST:
            self._at_lan_menu()
            self._p.answer(option=Line.JOIN_A_MULTIPLAYER_GAME)
            self._p._wait_dialog(Section.NETNAME, 15)
            self._p.answer(text=net_name)
        end = time.time() + wait
        games: list[GameListing] = []
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.title == _GAME_LIST and any(not o.startswith("<") for o in d.options):
                for row, name in enumerate(d.options):               # "< Waiting for Games>" is a placeholder
                    if name.startswith("<"):
                        continue
                    if d.selected != row:                # the description applies to the selected row
                        self._p._select_in_listbox(row)
                        d = self._p.dialog() or d
                    games.append(GameListing(name, tuple(d.text)))
                return tuple(games)
            time.sleep(0.2)
        return ()

    @action(ActionKind.JOIN)
    def join(self, game: str | None = None, timeout: float = 30) -> None:
        """Joins a game from the list (None = the first). The game then waits for the host to start.

        A host that is still opening its game is not in the list yet, and the list fills in as the hosts announce
        themselves, so a named game is waited for rather than missed - the same looking again a player does when
        somebody says they are hosting."""
        end = time.time() + timeout
        while True:
            d = self._p.dialog()
            if d is None or d.title != _GAME_LIST:
                raise PlanRejected("the game list is not shown; call find_games() first")
            real = [o for o in d.options if not o.startswith("<")]
            if real and (game is None or game in real):
                self._p.answer(option=d.options.index(game if game is not None else real[0]))
                return
            if time.time() >= end:
                raise PlanRejected(f"game {game!r} is not in the list: {d.options}")
            time.sleep(0.5)

    @action(ActionKind.REJOIN)
    def rejoin(self, game: str, people: People, net_name: str = "player", timeout: float = 180) -> JoinResult:
        """Takes a seat again in a network game in progress ("Hot Join"), from the main menu: the LAN menu → Join a
        Multiplayer Game → `game` → the "Player N:" list → `people`, the civilization the seat played - the AI has
        ruled it since the connection was lost (`ConnectionLost`). The host goes on meanwhile and is told when the
        seat is back (`PlayerJoined`). `Joined` when the game runs here, its first events left to the player.

        The join ends as a value once the menus are walked: `NotJoined` with `NotAdvertised` (the game is not in the
        list), `ClosedGame` (hosted without the multiplayer feature OPEN_GAME), `JoinFailed` (the join did not go
        through, in words) - the game back at the main menu - or `WrongPeople`: the game's list does not always hand
        over the row chosen, and a seat that ends up with another people is in the game (`in_game`), and has to
        leave it and join again. Take only the seat's own people: the list also offers the civilizations other
        humans play, and taking one of those crashed the host's game."""
        games = self.find_games(net_name, wait=30)
        listing = next((g for g in games if g.name == game), None)
        if listing is None or any("(Closed Game)" in line for line in listing.details):
            self._back_to_main_menu()
            return NotJoined(NotAdvertised(tuple(g.name for g in games)) if listing is None else ClosedGame())
        try:
            self.join(game)
            self._setup_begun, self._tribe_taken, self._idle_since = False, 0, None
            setup = GameSetup(take_over=people)
            end = time.time() + timeout
            while time.time() < end:
                if self.setup_step(setup):
                    self._check_people(people)
                    return Joined(people)
                time.sleep(0.2)
            raise Civ2Error(f"joining {game!r} again did not finish in {timeout:.0f} s")
        except JoinedAsAnother as e:
            return NotJoined(WrongPeople(e.wanted, e.got), in_game=True)   # no menu to go back to
        except (PlanRejected, Civ2Error) as e:
            self._back_to_main_menu()
            return NotJoined(JoinFailed(str(e)))

    def _check_people(self, people: People, timeout: float = 20) -> None:
        """The seat plays the people it asked for. The game's list does not always hand over the row chosen - the
        default one was taken instead, and the host then waits for moves the seat never makes - so it is read once the
        game state has arrived, and a wrong one is said (JoinedAsAnother)."""
        end = time.time() + timeout
        got: People | None = None
        wanted = {w.lower().rstrip("s") for w in (people.plural, people.adjective) if w}
        while time.time() < end:
            try:
                got = self._p.rulebook.people(self._p.view.me().leader)
            except (Civ2Error, StopIteration):
                got = None
            if got is not None and got.plural.lower().rstrip("s") in wanted:
                return
            time.sleep(0.5)
        raise JoinedAsAnother(people, got)

    def left_in_menus(self) -> bool:
        """Whether the game stands in the network game's menus - the LAN menu, a name asked, the game list, the
        waiting room - rather than in a game or at the main menu: where a join cut short leaves it (a referee made
        anew in the middle of one, b046's second seat)."""
        d = self._p.dialog()
        return d is not None and (d.section in GAME_START[1:] or d.title in (_GAME_LIST, _WAITING_ROOM, _NET_NAME_TITLE,
                                                                             _GAME_NAME_TITLE))

    @action(ActionKind.BACK_TO_MENU)
    @action(ActionKind.JOIN)
    def stay_out(self, timeout: float = 30) -> None:
        """Leaves a saved game's start at its "Player N:" list (Cancel) for the main menu: the seat's people is not in
        the saved game (`NotInSavedGame`). The host's game goes on with the seats that took theirs (h221: b797's t305
        save, its third seat's Germans destroyed at t285)."""
        d = self._p.dialog()
        if d is not None and d.title.startswith(Phrase.PLAYER) and Line.CANCEL in d.buttons:
            self._p.answer(button=Line.CANCEL)
        self._back_to_main_menu(timeout)

    def back_to_main_menu(self, timeout: float = 30) -> None:
        """Cancels through the network game's menus until the main menu is shown (`left_in_menus`)."""
        self._back_to_main_menu(timeout)

    def _back_to_main_menu(self, timeout: float = 30) -> None:
        """Cancel through the network game's dialogs until the main menu is shown."""
        end = time.time() + timeout
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section == Section.MAINMENU:
                return
            if d is not None and Line.CANCEL in d.buttons:
                try:
                    self._p.answer(button=Line.CANCEL)
                except StaleDialog:
                    pass
            time.sleep(0.5)
        raise Civ2Error("the network game's dialogs did not lead back to the main menu")

    def in_game(self) -> bool:
        """Whether a game runs here: the map is loaded with something of ours on it, and no question of the main menu
        or a game start is up. One look: the gaps between a game start's dialogs look the same, so a caller waits for
        it to hold a moment (as `civ2bot.run` does)."""
        try:
            loaded = self._p.view.map_size()[0] > 0 and bool(self._p.view.my_units() or self._p.view.my_cities())
            d = self._p.dialog()
        except Civ2Error:
            return False
        return loaded and not (d is not None and (d.section in GAME_START and not _in_game_unnamed(d, self._p)
                                                  or d.section in WAIT_SECTIONS or Phrase.SELECT_YOUR in d.title))

    def setup_step(self, setup: GameSetup = GameSetup(), civ_row: int = 0) -> bool:
        """One step of the game start after the host pressed Start Game; True when the game is running. `civ_row` is the
        row in the "Player N:" list (in a saved game: which civilization we take over). Dialogs where the game waits
        for others (WAIT...) are left alone – Enter there means Cancel.

        The caller looks again and again while the game works through its own sequence of dialogs, and a dialog change
        takes about half a second: the same dialog can be read twice, the second time while it is already closing. That
        is not an error here – the step simply reports that the game is not running yet."""
        try:
            return self._setup_step(setup, civ_row)
        except StaleDialog:
            return False

    def _setup_step(self, setup: GameSetup, civ_row: int) -> bool:
        d = self._p.dialog()
        if d is None:
            if self._setup_begun and self._p.window("map") is not None:
                self._idle_since = self._idle_since or time.time()
                return time.time() - self._idle_since > 1.0      # short gaps between the dialogs do not count
            return False
        self._idle_since = None
        if d.section in WAIT_SECTIONS:
            return False
        if d.section == "?" and d.title.startswith(Phrase.PLAYER) and d.title.endswith(":"):
            # The rows look like "Vikings (Canute) (0 Cities, 0 Units)". WARNING: the list in a running game also
            # contains civilizations other humans are already playing – taking one of those made the host's game crash.
            if setup.take_over is not None:
                self._p.answer(option=take_over_row(d.options, setup.take_over))
            else:
                self._p.answer(option=min(civ_row, len(d.options) - 1))
            self._setup_begun = True
        elif Line.SELECT_YOUR_TRIBE in d.title and setup.custom_tribe is None:   # in a network game: "Player 1: Select
            if setup.tribe is not None or not self._tribe_taken:                # Your Tribe" (section "?")
                self._choose(d, setup.tribe)
            else:                                        # the default was taken: pick another tribe
                start = d.selected if d.selected >= 0 else 0
                self._p.answer(option=(start + self._tribe_taken) % len(d.options))
        elif d.section == Section.ALREADYCHOSEN:               # someone got there first; the game asks again
            self._tribe_taken += 1
            self._p.answer(button=Line.OK)
        elif self._answer_setup(d, setup):
            pass
        elif d.section in _CHOICES:
            self._choose(d, getattr(setup, _CHOICES[d.section]))
            self._setup_begun = self._setup_begun or d.section == Section.CUSTOMCITY
        elif d.section == Section.NAME or Phrase.ENTER_YOUR_NAME in d.title:
            self._p.answer(text=setup.leader_name) if setup.leader_name else self._p.answer(button=Line.OK)
        elif d.section in _DEFAULTS:
            self._p.answer(button=Line.OK)
        elif d.section == "?" or d.title in (_WAITING_ROOM, _GAME_LIST):
            return False                                 # transitions
        elif self._setup_begun:
            return True                                  # the first game event (INIT, OURTURNTOMOVE ...)
        else:
            raise Civ2Error(f"unexpected dialog during the game start: {d.section} {d.title!r}")
        return False

    def closing_score(self, timeout: float = 30) -> FinalScore:
        """The screens the game shows when it runs out of years, read and answered on.

        The game ends of its own accord at the last year: a retirement is announced, the score and the hall of fame
        follow as screens it builds in code, and it drops to the main menu. This reads them the same way `retire()`
        reads its own - the difference is only who decided the game was over."""
        return self._score_screens(timeout)

    @action(ActionKind.RETIRE)
    def retire(self, timeout: float = 60) -> FinalScore:
        """Game → Retire → Yes. The game shows the power graph, the score, the rating and the Hall of Fame and then
        returns to the main menu; the score is read along the way. Irrevocable (save first if the game is to be kept)."""
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        if not self._p.can(Line.RETIRE):
            raise PlanRejected("Retire is not offered by the GUI right now")
        self._p.do(Line.RETIRE)
        self._p._wait_dialog(Section.REALLYRETIRE)
        self._p.answer(option=Line.YES)
        return self._score_screens(timeout)

    @action(ActionKind.QUIT)
    def quit(self, confirm: bool = True) -> bool:
        """Game → Quit: "Do you really want to quit?" (REALLYQUIT). With `confirm` the answer is Yes and the game's
        process ends - nothing is saved, and in a network game the seat is gone; otherwise No, and the game goes
        on. Returns whether the game is quitting."""
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        if not self._p.can(Line.QUIT):
            raise PlanRejected("Quit is not offered by the GUI right now")
        self._p.do(Line.QUIT)
        self._p._wait_dialog(Section.REALLYQUIT)
        self._p.answer(option="Yes" if confirm else "No")
        if not confirm:
            self._p.wait_dialog_gone(Section.REALLYQUIT)
        return confirm

    def _score_screens(self, timeout: float) -> FinalScore:
        """Reads the closing screens - the power graph, the score, the rating, the Hall of Fame - answering each on
        until the game is back at the main menu. The same screens whether the player retired or the years ran out.
        The score itself stands SCORE_LOOK seconds before it is answered, as a player would look at it: in a network
        game the first seat to close its screens ends the game for the rest, whose screens may not be up yet (64 of
        116 seat-ends in the campaign saw none), and the referee reads every seat's score meanwhile.
        CIV2BOT_HOLD_END (seconds) leaves every screen standing that long: for looking at them in a test match."""
        lines: tuple[str, ...] = ()
        rating: int | None = None
        hold = float(os.environ.get("CIV2BOT_HOLD_END", "0") or 0)
        end = time.time() + timeout + max(hold, SCORE_LOOK) * 6
        while time.time() < end:
            if self.at_main_menu() or host_quit_wait(self._p.windows()) is not None:   # a network game's end: no score
                total = next((int(m[1]) for line in lines if (m := re.match(r"Total Score: (-?\d+)", line))), None)
                return FinalScore(lines, total, rating)
            top = next((w for w in self._p.windows() if w.kind in ("dialog", "other")), None)
            if top is None:
                time.sleep(0.2)
                continue
            if top.title == Line.CIVILIZATION_SCORE_CAPS:
                lines = tuple(top.lines()[1:])
                time.sleep(max(0.0, SCORE_LOOK - hold))
            elif m := re.match(r"CIVILIZATION RATING: (\d+)%", top.title):
                rating = int(m[1])
            if hold:
                time.sleep(hold)
            if top.kind == "other":
                self._p.turn.close_window()
            else:
                d = self._p.dialog()
                if d is not None and d.section != Section.MAINMENU:
                    self._p.answer(button=d.buttons[0])  # the power graph, possibly a lingering tutorial box
            time.sleep(0.5)
        raise Civ2Error("timed out waiting for the main menu after Retire")

    def _answer_setup(self, d: "Dialog", setup: GameSetup) -> bool:
        """The setup dialogs that are more than a choice among options: a custom world size, the custom rules, the
        computer opponents, a tribe of our own. True when `d` was one of them (and is answered)."""
        if d.section == Section.SIZEOFMAP and setup.map_size is not None:
            self._p.answer(button=Line.CUSTOM)
        elif d.section == Section.CUSTOMSIZE:
            x, y = setup.map_size or (50, 80)
            self._p.answer(fields=[str(x), str(y)])
        elif d.section == Section.RULES:
            self._p.answer(option="Customize Rules" if setup.custom_rules() else "Use Standard Rules")
        elif d.section == Section.ADVANCED:
            # every box set, the ones not asked for off: the game remembers the last game's choices
            wanted = setup.custom_rules() or {}
            self._p.answer(checkboxes={rule.value: wanted.get(rule, False) for rule in Rule})
        elif Line.SELECT_YOUR_TRIBE in d.title and setup.custom_tribe is not None:
            self._titles_given = False
            self._p.answer(button=Line.CUSTOM)
        elif d.section in (Section.USESEED, Section.USESTARTLOC):   # a premade world: place its resources, its starts anew?
            anew = setup.random_resources if d.section == Section.USESEED else setup.random_starts
            self._p.answer(option=None if anew is None else "Yes" if anew else "No")
        elif d.section == Section.CUSTOMTRIBE and setup.custom_tribe is not None:
            tribe = setup.custom_tribe
            if tribe.titles and not self._titles_given:
                self._p.answer(button=Line.TITLES)          # the titles first; the game comes back here after them
            else:
                self._p.answer(fields=[tribe.leader, tribe.name, tribe.adjective])
        elif d.section == Section.CUSTOMTRIBE2 and setup.custom_tribe is not None:
            self._p.answer(fields=[setup.custom_tribe.titles.get(g) for g in TITLE_GOVERNMENTS])
            self._titles_given = True
        elif d.section == Section.OPPONENT:
            # each slot offers three peoples of one colour, and which three it is differs from game to game
            asked = {p.plural for p in setup.opponents or ()}
            offered = [o for o in d.options if o.split(" (")[0] in asked]
            self._choose(d, offered[0] if offered else "Random")
        else:
            return False
        return True

    def _choose(self, d: "Dialog", choice: "str | int | Enum | People | None") -> None:
        if choice is None:
            self._p.answer(button=Line.OK)
            return
        wanted = f"{-choice} B.C." if isinstance(choice, int) and d.section == Section.ACCELERATED else \
            f"{choice} Civilizations" if isinstance(choice, int) else str(choice.value) if isinstance(choice, Enum) else \
            choice.plural if isinstance(choice, People) else choice
        hits = [o for o in d.options if o == wanted or o.startswith(wanted)]
        if len(hits) != 1:
            end = time.time() + BACK_OUT               # Cancel backs up one step at a time: go all the way to the
            while time.time() < end:                   # main menu (no dialog at all means one is on its way out)
                now = self._p.dialog()
                if now is None:
                    time.sleep(0.1)
                    continue
                if now.section == Section.MAINMENU or Line.CANCEL not in now.buttons:
                    break
                self._p.answer(button=Line.CANCEL)
                self._p.wait_dialog_gone(now.section)
            raise PlanRejected(f"{wanted!r} is not an (unambiguous) option in {d.title!r}: {d.options}")
        self._p.answer(option=hits[0])
