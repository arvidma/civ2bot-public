"""The referee: sets up a match on one or more game instances through the game's own menus, and then finishes.

    python -m civ2bot.referee --game game1:4950 --game game2:4950 [--save game.net] [--world-size Small] ...

With one instance a new single-player game is started (or --save is loaded) - or, with --judged, a network game of that
one seat, where saving and loading are the referee's alone. With several, the first hosts a network game and the
others join. The bot server's token per instance is read from CIV2BOT_TOKENS (comma-separated, same order as
--game). The referee is trusted code (our own) and the only one reaching all instances; the bots are started once it is done.

With --watch the referee stays once the game runs: it logs each new turn, saves the game every --save-every turns
(`auto-tNNN` in the game directory of the instance followed) and reports every seat's state when the turn has stood still for
longer than a turn of this match may be expected to take (`stall_limit`, fitted to measured turns: a minute and a half
for one seat early on, up to twenty-five for seven seats late in the game; --stall fixes it). A seat of a network game that has lost the host - its game back at the main menu while the match goes
on, its people under the AI - is joined to the game again (`Lobby.rejoin`), as a player would.

With --humans N the match has seats the referee does not reach: people, who join the host's game from games of
their own. The referee waits for them in the lobby (--human-wait), then starts the game - without them when they
have not come: the game is open, and a person who joins it later takes over a civilization of the AI's. It answers
none of their questions; and a turn waiting on a person's move is not a turn standing.

Asked to save at once (POST /save on its status server, `serve_status`: tools/arena.py suspend), it saves the turn
standing (`auto-tNNN`) at the first moment it would make a turn's save, and says so on GET /match.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import threading
from pathlib import Path
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import Callable, Sequence, TypeVar

from . import logs
from .client import Civ2Client, Civ2Error, ScoreRefused
from .rulebook import People
from .lobby import (OPEN_GAME, Age, Barbarians, Climate, Difficulty, GameSetup, JoinFailed, Joined, LandForm, LandMass,
                    NotAdvertised, NotInSavedGame, NotJoined, Rule, Temperature,
                    TooFewCivilizations, WorldSize, TurnTimer)
from .plans import PlanRejected
from .raw import Game
from .player import Player
from .run import Stopped, connect, stop_on_signals
from .heartbeat import thawed
from .turn import Attention, host_quit_wait
from .words import Line, Section


_E = TypeVar("_E", bound=Enum)


class RefereeTopic(Enum):
    """What the referee's records are about (stream REFEREE)."""
    SETUP = "setup"              # connecting to the seats, starting or loading the game, the world's room
    SEATS = "seats"              # a seat's state: unreachable, lost the host, its closing score, the seat followed
    REJOIN = "rejoin"            # a seat joined to the game again, or why not (field `why`, a Rejoin)
    TURN = "turn"                # a new turn (fields turn, seconds)
    STALL = "stall"              # the turn has stood too long (fields turn, seconds, seats)
    SAVE = "save"                # the referee's saves (fields filename, turn)
    GAME_OVER = "game over"      # the match is over and the referee leaves
    SCORE = "score"              # every civilization's score as the game reckons it (fields turn, scores, seats, final)
    HUMANS = "humans"            # the people in the match: waited for in the lobby, the civilizations they hold


_log = logs.Log(logs.Stream.REFEREE, RefereeTopic)
REJOIN_AFTER = 20.0          # seconds a seat stands in the main menu, its people under the AI, before it is joined again
PEOPLES_FILE = "peoples.json"   # the seats' peoples, in the referee's data directory (Rejoiner)
STALL_FILE = "stall_clock.json"  # the turn's clock and its stall report, in the referee's data directory (StallClock)
#: times running a seat's game may find no game to join before the referee asks for it to be started anew
BLIND_JOINS = 3
REJOIN_PAUSE = 60.0          # seconds before a refused rejoin is tried again (a revived seat's bot is up within one)
#: the game's word that this seat has lost the host - a box that stands until somebody presses OK, and the main menu
#: follows; a seat whose bot is away (restarting, gone) would stand in it for ever (b046's second seat)
LOST_HOST_DIALOGS = ("LOSTSERVER", "SERVERCONNECTTIME")


def _choice(enum: type[_E]) -> Callable[[str], _E]:
    """argparse type: "raging-hordes", "Raging Hordes" and "RAGING_HORDES" all give Barbarians.RAGING_HORDES."""
    def parse(text: str) -> _E:
        key = text.strip().lower().replace("-", " ").replace("_", " ")
        for member in enum:
            if key in (member.name.lower().replace("_", " "), str(member.value).lower()):
                return member
        raise argparse.ArgumentTypeError(f"{text!r}: choose among {[m.name.lower().replace('_', '-') for m in enum]}")
    return parse


def _map_size(text: str) -> tuple[int, int]:
    """'32x32' → (32, 32), refused where the game would refuse it."""
    try:
        x, y = (int(n) for n in text.lower().replace("×", "x").split("x"))
        GameSetup(map_size=(x, y))
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"{text!r}: {e}") from None
    return x, y


def _rules(text: str) -> dict[Rule, bool]:
    """'bloodlust,flat-world' → those rules on (the rest off)."""
    pick = _choice(Rule)
    names = {"no-restart": Rule.NO_RESTART, "select-opponents": Rule.SELECT_OPPONENTS, "bloodlust": Rule.BLOODLUST}
    return {names.get(n.strip().lower()) or pick(n): True for n in text.split(",") if n.strip()}


START_TRIES = 10                     # new worlds tried for one with room for every civilization asked for


def start_single(p: Player, setup: GameSetup) -> None:
    """A new single-player game with all the civilizations asked for: a world without room for them all is left
    for another (TooFewCivilizations), up to START_TRIES times; after that the last one is played."""
    try:
        p.lobby.new_game(setup)
    except TooFewCivilizations as e:
        for attempt in range(2, START_TRIES + 1):
            _log.warning(RefereeTopic.SETUP, f"{e.placed} of {e.asked} civilizations placed: another world (try {attempt})",
                         placed=e.placed, asked=e.asked, attempt=attempt)
            try:
                p.lobby.start_over(setup)
                return
            except TooFewCivilizations as again:
                e = again
        _log.warning(RefereeTopic.SETUP, f"{e.placed} of {e.asked} civilizations placed after {START_TRIES} worlds: "
                     "playing this one", placed=e.placed, asked=e.asked)


HUMAN_WORD_EVERY = 60.0              # seconds between the referee's words on a person it is waiting for in the lobby


def people_awaited(in_room: int, guests: int, humans: int) -> int:
    """How many people the lobby still lacks: the waiting room lists every player but the host, the bots' guests
    among them."""
    return max(0, humans - max(0, in_room - guests))


def wait_for_humans(host: Player, guests: int, humans: int, wait: float) -> int:
    """Waits in the host's waiting room until `humans` players beside the `guests` (the bots' seats, joined already)
    are listed, for at most `wait` seconds; how many came. The referee says that it waits, and for how long more."""
    end, said = time.time() + wait, -math.inf
    while True:
        room = host.lobby.waiting_room().players
        lacking = people_awaited(len(room), guests, humans)
        if lacking == 0 or time.time() >= end:
            return humans - lacking
        if time.time() - said >= HUMAN_WORD_EVERY:
            said = time.time()
            _log.important(RefereeTopic.HUMANS, f"waiting for {lacking} human player(s) to join the game "
                           f"({max(0.0, end - said):.0f} s more; in the waiting room: {list(room)})",
                           lacking=lacking, seconds=round(max(0.0, end - said)), room=list(room))
        time.sleep(0.5)


def humans_holding(human_civs: int, bot_civs: "set[int] | frozenset[int]") -> tuple[int, ...]:
    """The civilizations (1-7) held by people: every one the game counts as a human player's that no seat of the
    referee's plays. `human_civs` is the game's bit mask, which every player's game holds."""
    return tuple(c for c in range(1, 8) if human_civs >> c & 1 and c not in bot_civs)


def waits_on_a_human(moving: int, human_civs: int, bot_civs: "set[int] | frozenset[int]") -> bool:
    """Whether the move the host shows is a person's: a player's of the game's that no seat of the referee's plays.
    A person thinks for as long as they like; such a turn is not standing."""
    return moving in humans_holding(human_civs, bot_civs)


STATUS_PORT = 8080                   # inside the referee's container; the match publishes it on the host's localhost


def seat_status(p: Player) -> dict[str, int]:
    """What a supervisor asks about a seat every few minutes: how long its game has rested (0: working), whether anyone
    is connected and how long since anything arrived from the network, and where it stands - the turn (-1: no game),
    whose move it shows and its own people."""
    g = p._raw.game()
    peers, quiet, unread = p.client.net_state()
    return {"idle_ms": p.client.idle_ms(), "peers": peers, "quiet_ms": quiet, "unread": unread,
            "turn": p.view.game().turn if p.lobby.in_game() else -1, "moving": g.current_civ, "own": g.human_civ}


class Board:
    """What the referee's threads share: the status server's connections to the seats' games (its own, not bots -
    the Rejoiner counts them out), the lock they are used under, and the referee's word on each seat (`Rejoin`) and
    on the match (a turn reported standing, the turn last saved) - served to the supervisor with the seats' state
    (GET /seats, GET /match) so that it need not read the referee's log for them."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clients: dict[int, Civ2Client] = {}        # seat index → the status server's connection
        self.rejoin: dict[int, str] = {}                # seat index → Rejoin.value
        self.stall: tuple[int, float, float] | None = None   # (turn, when reported, its limit) while the turn stands
        self.saved = -1                                 # the turn last saved
        self.saved_file = ""                            # ... and the file it went to
        self.asked = 0                                  # the saves asked for at once (POST /save), counted
        self.answered = 0                               # the count of them a save made since has answered

    def ask_save(self) -> int:
        """A save of the turn standing asked for (POST /save): the number that GET /match's `answered` reaches
        once it is made."""
        with self.lock:
            self.asked += 1
            return self.asked

    def connected(self, i: int) -> bool:
        """Whether the status server holds a connection to seat `i`'s game now - asked of the game itself: a
        connection to a game since started again looks whole until it is used, and counted out a bot that was there
        (b034: a revived seat waited two minutes more to be joined again)."""
        c = self.clients.get(i)
        if c is None or not c.connected:
            return False
        with self.lock:
            try:
                c.ping()
            except (Civ2Error, OSError):
                self.clients.pop(i, None)
                return False
        return c.connected

    def match(self) -> dict[str, object]:
        stall = self.stall
        return {"stall": {"turn": stall[0], "since": stall[1], "limit": stall[2]} if stall else None,
                "saved": self.saved, "saved_file": self.saved_file, "asked": self.asked, "answered": self.answered}


BOARD = Board()


def serve_status(games: list[tuple[str, int]], tokens: list[str]) -> None:
    """The seats' state over HTTP (GET /seats, JSON), for the supervisor's frequent looks - instead of a command run in
    every seat's containers each time - and a save asked for at once (POST /save, answered on GET /match: `watch`). Only with CIV2BOT_STATUS_TOKEN set, and only to a request that carries it
    (Authorization: Bearer ...): the referee shares a network with every seat's bot, and a bot must not learn from
    here what the others are doing. The token is in the referee's environment and the host's, never in a bot's. The
    connections are the server's own, apart from the referee's."""
    secret = os.environ.get("CIV2BOT_STATUS_TOKEN", "")
    if not secret:
        return
    import hmac
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    lock = BOARD.lock
    seats: dict[int, Player] = {}

    def look(i: int) -> dict[str, object]:
        word = {"rejoin": BOARD.rejoin.get(i, "")}
        try:
            if i not in seats:
                host, port = games[i]
                seats[i] = Player(Civ2Client(host, port, token=tokens[i] if i < len(tokens) else None, timeout=10))
                seats[i].turn.guard_stalls = False      # an observer: the seat's bot thinking is no stall
                BOARD.clients[i] = seats[i].client
            return {"seat": i + 1, **seat_status(seats[i]), **word}
        except (Civ2Error, OSError, ValueError) as e:
            seats.pop(i, None)
            BOARD.clients.pop(i, None)
            return {"seat": i + 1, "error": str(e), **word}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given, secret):
                self.send_error(403)
                return
            if self.path == "/seats":
                with lock:
                    body = json.dumps([look(i) for i in range(len(games))]).encode()
            elif self.path == "/match":
                body = json.dumps(BOARD.match()).encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given, secret):
                self.send_error(403)
                return
            if self.path != "/save":
                self.send_error(404)
                return
            body = json.dumps({"ask": BOARD.ask_save()}).encode()
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:   # the referee's log is for the match
            pass

    server = ThreadingHTTPServer(("0.0.0.0", STATUS_PORT), Handler)
    threading.Thread(target=server.serve_forever, name="status", daemon=True).start()



def _year(text: str) -> int:
    """'3200 B.C.' or a year as a number (negative before Christ)."""
    word = text.strip()
    if word.upper().endswith("B.C."):
        return -int(word.split()[0])
    return int(word)

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m civ2bot.referee", description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", action="append", required=True, metavar="HOST:PORT", help="one per player, the host first")
    ap.add_argument("--save", help="save file in the game directory (.sav for one player, .net for several)")
    ap.add_argument("--game-name", default="civ2arena")
    ap.add_argument("--world-size", "--size", dest="world_size", type=_choice(WorldSize), help="small, normal, large")
    ap.add_argument("--difficulty", type=_choice(Difficulty), help="chieftain ... deity")
    ap.add_argument("--competition", type=int, choices=range(3, 8), help="number of civilizations")
    ap.add_argument("--barbarians", type=_choice(Barbarians), help="villages-only, roving-bands, restless-tribes, raging-hordes")
    ap.add_argument("--map-size", type=_map_size, metavar="XxY", help="a custom world: 32x32 ... (each side 20-250, x·y 1000-10000)")
    ap.add_argument("--land-mass", type=_choice(LandMass), help="small, normal, large")
    ap.add_argument("--land-form", type=_choice(LandForm), help="archipelago, varied, continents")
    ap.add_argument("--climate", type=_choice(Climate), help="arid, normal, wet")
    ap.add_argument("--temperature", type=_choice(Temperature), help="cool, temperate, warm")
    ap.add_argument("--age", type=_choice(Age), help="young (3 billion years), middle, old")
    ap.add_argument("--rules", type=_rules, metavar="RULE,...",
                    help="custom rules: bloodlust (no spaceships), flat-world, simplified-combat, no-restart, "
                         "accelerated-startup, select-opponents")
    ap.add_argument("--starting-year", metavar="YEAR", type=_year,
                    help="with an accelerated start: '3600 B.C.' or '3200 B.C.' (or -3200)")
    ap.add_argument("--opponents", type=lambda t: tuple(People.named(p) for p in t.split(",") if p.strip()), metavar="PEOPLE,...",
                    help="the computer opponents wanted (Zulus,Vikings; each slot offers three peoples, the rest are "
                         "the game's random choice)")
    ap.add_argument("--turn-timer", type=TurnTimer, choices=list(TurnTimer), metavar="TIMER",
                    help=", ".join(t.value for t in TurnTimer))
    ap.add_argument("--people", type=lambda t: [x.strip() for x in t.split(",")], default=[], metavar="PEOPLE,...",
                    help="a saved game: the people each seat takes over, in seat order")
    ap.add_argument("--judged", action="store_true",
                    help="one seat played as a network game: saving and loading are the referee's alone")
    ap.add_argument("--humans", type=int, default=0, metavar="N",
                    help="seats for people, who join the host's game from games of their own: waited for in the lobby")
    ap.add_argument("--human-wait", type=float, default=900, metavar="S",
                    help="seconds to wait for them in the lobby before the game starts without them (default 900)")
    ap.add_argument("--wait", type=float, default=600)
    ap.add_argument("--watch", action="store_true", help="stay and follow the match once it runs")
    ap.add_argument("--attach", action="store_true", help="follow a match that is already running (with --watch)")
    ap.add_argument("--save-every", type=int, default=0, metavar="N", help="with --watch: save every N turns")
    ap.add_argument("--stall", type=float, default=None,
                    help="with --watch: report when the turn stands still this long (default: by the match, stall_limit)")
    args = ap.parse_args(argv)
    folder = os.environ.get("CIV2BOT_DATA")
    if folder:                                           # in a match: the records go to the outbox (the log server's)
        os.umask(0)                                      # ... and from INFO up to the match's terminal as well, where
        # whoever started the match reads what the referee is doing (tools/arena.py start, a person's "waiting for")
        logs.configure(logs.Outbox(Path(folder) / logs.OUTBOX_DIR), logs.TextSink(sys.stderr, logs.Level.INFO, brief=True))
    setup = GameSetup(world_size=args.world_size, map_size=args.map_size, difficulty=args.difficulty,
                      competition=args.competition, barbarians=args.barbarians, land_mass=args.land_mass,
                      land_form=args.land_form, climate=args.climate, temperature=args.temperature, age=args.age,
                      rules=args.rules, starting_year=args.starting_year, opponents=args.opponents,
                      turn_timer=args.turn_timer)
    # The referee's own token where there is one: it is what lets the referee save and load in a network game.
    umpire = os.environ.get("CIV2BOT_REFEREE", "")
    tokens = [umpire or t for t in os.environ.get("CIV2BOT_TOKENS", "").split(",")]
    serve_status([(t.partition(":")[0], int(t.partition(":")[2] or 4950)) for t in args.game], tokens)
    players: list[Player] = []
    for i, target in enumerate(args.game):
        host, _, port = target.partition(":")
        os.environ["CIV2BOT_TOKEN"] = tokens[i] if i < len(tokens) else ""
        players.append(Player(connect(host, int(port or 4950), args.wait)))
        players[-1].turn.guard_stalls = False       # an observer: the seat's bot thinking is no stall (census.py)
        _log.info(RefereeTopic.SETUP, f"connected to {target}", seat=i + 1)
    # a network save is hosted even for one seat: loaded as a single-player game, it asks for the player's people
    # (and gender, name) where load_game waits for LOADOK
    network = len(players) > 1 or args.judged or args.humans > 0 \
        or bool(args.save and args.save.lower().endswith(".net"))
    if args.attach:
        _log.info(RefereeTopic.SETUP, "following the running match")
        return watch(players, args.save_every, args.stall, args.game_name, network, attached=True, humans=args.humans)
    for p in players:                                    # the game starts in the main menu; wait for it
        end = time.time() + args.wait
        while not p.lobby.at_main_menu():
            if time.time() > end:
                raise TimeoutError("an instance never reached the main menu")
            time.sleep(0.5)

    if not network:
        if args.save:
            players[0].load_game(args.save)
        else:
            start_single(players[0], setup)
        _log.info(RefereeTopic.SETUP, "the single-player game is running")
        return watch(players, args.save_every, args.stall, args.game_name, network, fresh=not args.save) \
            if args.watch else 0

    host_player, guests = players[0], players[1:]
    # open to players joining during the game: a seat whose game dies comes back that way (Rejoiner)
    setup = replace(setup, multiplayer_features={OPEN_GAME: True, **(setup.multiplayer_features or {})})
    if args.save:
        host_player.lobby.host_saved_game(args.save, "host", args.game_name)
    else:
        host_player.lobby.host_new_game(setup, "host", args.game_name)
    for i, guest in enumerate(guests, 1):
        end = time.time() + 60
        while not any(g.name == args.game_name for g in guest.lobby.find_games(f"player{i}", wait=10)):
            if time.time() > end:
                raise TimeoutError(f"player {i} did not find the game {args.game_name!r}")
        guest.lobby.join(args.game_name)
    end = time.time() + 60
    while guests and len(host_player.lobby.waiting_room().players) < len(guests):
        if time.time() > end:
            raise TimeoutError("not all players entered the waiting room")
        time.sleep(0.3)
    came = 0
    if args.humans:
        came = wait_for_humans(host_player, len(guests), args.humans, args.human_wait)
        if came < args.humans:
            _log.important(RefereeTopic.HUMANS, f"{args.humans - came} human player(s) did not join in "
                           f"{args.human_wait:.0f} s: the game starts without; it is open, and a player who joins it "
                           "later takes over a civilization of the AI's", came=came, humans=args.humans)
        else:
            _log.important(RefereeTopic.HUMANS, "every human player is in the waiting room: the game starts",
                           came=came, humans=args.humans)
    _log.info(RefereeTopic.SETUP, f"in the waiting room: {host_player.lobby.waiting_room().players}")
    host_player.lobby.start_game()
    takes = seat_takes(len(players), recalled_peoples() if args.save else {}, args.people)
    if args.save:
        _log.info(RefereeTopic.SETUP, "the seats take " + ", ".join(
            f"seat {i + 1}: {'row ' + str(i) if t is None else '@' + str(t) if isinstance(t, int) else 'the ' + t.plural}"
            for i, t in enumerate(takes)), takes=[t if t is None or isinstance(t, int) else t.plural for t in takes])
    pending = dict(enumerate(players))
    # a person answers the game's questions of them (gender, tribe, name, city style) in their own time, and the
    # game begins for everyone when the last player has
    end = time.time() + args.wait + (args.human_wait if came else 0)
    while pending:
        if time.time() > end:
            raise TimeoutError(f"the game start did not finish for players {sorted(pending)}")
        for i, p in list(pending.items()):
            try:
                if p.lobby.setup_step(GameSetup(take_over=takes[i]), civ_row=i):
                    del pending[i]
            except NotInSavedGame as gone:
                # b797's third seat: its Germans destroyed at t285, the t305 save's list leaves them out. The seat
                # stays out; the host's game goes on with the others, and the Rejoiner joins the seat again only if
                # its people comes back. The host's own people gone is the match's end: nothing to host it.
                if i == 0:
                    _log.error(RefereeTopic.SETUP, f"the host's people, the {gone.people.plural}, is not in the saved "
                               "game: the match is not played on", people=gone.people.plural)
                    return 3
                _log.important(RefereeTopic.SETUP, f"seat {i + 1}'s people, the {gone.people.plural}, is not in the "
                               "saved game (destroyed before it): the seat stays out", seat=i + 1,
                               people=gone.people.plural)
                p.lobby.stay_out()
                takes[i] = None
                del pending[i]
            except Civ2Error as e:                       # the state changed between reading and answering
                _log.debug(RefereeTopic.SETUP, f"player {i}: {e}", seat=i + 1)
        time.sleep(0.05)
    wrong = wrong_peoples(players, takes)
    if wrong:
        # b773 and b791 after the 04:00 reboot: loaded by rows, two seats each played the other's people - and one
        # of them a one-city civilization of the AI's - for the rest of the match. A match that cannot be loaded with
        # its seats on their own peoples is not played on: the supervisor sees the referee gone.
        _log.error(RefereeTopic.SETUP, "the saved game was loaded with seats on peoples not their own: "
                   + "; ".join(wrong) + " - the match is not played on", wrong=wrong)
        return 3
    _log.info(RefereeTopic.SETUP, "the network game is running")
    placed = host_player.lobby.civilizations()
    if not args.save and setup.competition is not None and placed < setup.competition:
        # (a saved game has lived: a people destroyed since is not a world without room)
        # a network game is not started over: every instance would have to leave it together
        _log.warning(RefereeTopic.SETUP, f"the world has room for {placed} of the {setup.competition} civilizations asked "
                     f"for (the game places each on land of its own): restart the match for another world, or a larger "
                     "one", placed=placed, asked=setup.competition)
    return watch(players, args.save_every, args.stall, args.game_name, network, humans=args.humans,
                 fresh=not args.save) if args.watch else 0


def save_due(turn: int, saved: int, save_every: int) -> bool:
    """Whether the referee saves on this turn: every turn divisible by `save_every` (10, 20, ... whatever turn the
    match started on), once."""
    return save_every > 0 and turn % save_every == 0 and turn != saved


START_TURNS = 3               # the turns after the start in which its save may still be made: a one-seat game's
                              # screen is seldom free at the start (w002, w003 at t1; w004 t3, w005 t4, w006-w008 not
                              # by t1); the first research is chosen at t2 (Alphabet, the root of Writing and Monarchy
                              # both) and the first advance comes after t5


START_NOTICES = (Section.INIT, Section.HISTORY)   # the notices of a new game's start the referee answers before
                                                  # its start save: In the Beginning, the historian's first report
START_SAVE_WAIT = 10.0        # seconds the start save is tried again after the referee answered the first notice: the
                              # bot takes the world over START_CALM (30 s) after the notice has gone


def watch_pause(save_every: int, network: bool, last_turn: float, barred: bool) -> float:
    """Seconds to the referee's next look. A game of one seat plays its first turns in two or three seconds: at WATCH_EVERY
    four in ten of the saves due to t60 were never made (32 games). `last_turn`: the seconds the turn before took; `barred`: the save
    due was tried and the screen was the bot's - it is not asked for more often than before."""
    return QUICK_WATCH if save_every > 0 and not network and last_turn < QUICK_TURN and not barred else WATCH_EVERY


def start_save(turn: int, save_every: int, fresh: bool) -> int | None:
    """The turn whose save is due as the referee begins to follow the match: a fresh world's first, with saves on
    (the start position a same-world pair is played from: the user's Writing-or-Monarchy test, 2026-12-03); else
    none until the turn moves (a loaded or followed match has its save)."""
    return turn if fresh and save_every > 0 else None


WATCH_EVERY = 5.0             # seconds between the referee's looks at the match
QUICK_WATCH = 1.0             # ... while a match of one seat with saves passes its turns so fast that a look at WATCH_EVERY
QUICK_TURN = 4 * WATCH_EVERY  #     misses the one to save, or finds it only between the bot's steps (turns of 2-3 s)
HOST_TRANSFER_WAIT = 1200.0   # seconds every seat still in the game may wait on the host's move before the match is over
HOST_GONE_WAIT = 120.0        # ... when the host's own game is over: nobody is left to move the hosting (b041)


def following(players: list[Player], current: int) -> int | None:
    """The seat to follow the match through: the current one while its game goes on, else the first whose game still
    does (a destroyed player's instance goes back to the main menu, and its turn stands still for ever); None when
    every seat's game is over."""
    order = [current] + [i for i in range(len(players)) if i != current]
    return next((i for i in order if players[i].turn.attention() is not Attention.GAME_OVER), None)


def all_wait_on_host(seats: Sequence[tuple[bool, str | None]]) -> bool:
    """Whether every seat still in the game stands in the Host Quit Sequence box (`host_quit_wait`), given for each
    seat whose game is not over whether it is in a game and the box it shows. A seat back in the main menu is out of
    the game, not one waiting on the host: the host's box waits on those too, with nothing left to press (b007 at its
    last turn, t571: three seats in the box, two at the main menu after their closing screens - the referee waited
    on the two for good). False when no seat is in the game."""
    waiting = [box for in_game, box in seats if in_game]
    return bool(waiting) and all(box is not None for box in waiting)


def no_bot_left(seats: Sequence[tuple[int | None, bool]]) -> bool:
    """Whether no seat has a bot left to move the hosting to, given for each seat its game's connections
    (`seat_clients`, None unknown) and whether the status server holds one of them: a seat counts as botless with
    fewer than the referee's, the status server's and a bot's (b029 at the calendar's end, A.D. 2020: every bot gone
    after the closing screens, the referee waited HOST_TRANSFER_WAIT on a move nobody could make). False when a
    count is unknown, or no seat is given."""
    return bool(seats) and all(n is not None and n < 2 + status for n, status in seats)


def _in_game(p: Player) -> bool:
    """Whether the seat's game is in a game (not back in the main menu); in a game when it cannot say."""
    try:
        return p.lobby.in_game()
    except Civ2Error:
        return True


def seat_people(p: Player) -> tuple[int, str] | None:
    """The civilization a seat plays (number, plural name as the game's lists show it), None when it plays none."""
    try:
        if not p.lobby.in_game():
            return None
        people = p.rulebook.people(p.view.me().leader)
        return (p.view.game().my_civ, people.plural) if people is not None else None
    except (Civ2Error, StopIteration):
        return None


def seat_clients(p: Player) -> int | None:
    """Connections to the seat's game, the referee's own included; None from a shim that does not say."""
    try:
        return p.client.clients()
    except Civ2Error:
        return None


def people_in_place(host: Player, civ: int) -> str | None:
    """The people (plural name) that holds civilization `civ` now, by its leader - which every player sees."""
    try:
        leader = next((c.leader for c in host.view._raw.civs() if c.index == civ), None)
        people = host.rulebook.people(leader) if leader is not None else None
        return people.plural if people is not None else None
    except Civ2Error:
        return None


def first_free(active: int, human: int) -> int | None:
    """The first civilization (1-7) in play that no human holds: the one the game hands a player joining a game in
    progress, whatever row of its list is chosen."""
    return next((c for c in range(1, 8) if active >> c & 1 and not human >> c & 1), None)


class Rejoin(Enum):
    """The referee's word on a seat of a network game, for the supervisor (the status server's `rejoin`)."""
    PLAYING = "playing"            # its game goes on (or it has not been seen in one yet)
    LOST = "lost"                  # in the main menu: waiting for the game to hand its people to the AI, then joined
    NO_BOT = "no bot"              # ... but nobody but the referee is connected to its game: a bot is wanted first
    WRONG_ORDER = "wrong order"    # ... but the game would hand it another people: another seat must be back first
    REFUSED = "refused"            # a join failed; tried again after REJOIN_PAUSE
    BLIND = "blind"                # its game finds no game to join, time after time: its game should be started anew
    GONE = "gone"                  # its people destroyed and the place taken: never joined again
    UNREACHABLE = "unreachable"    # its instance does not answer (its game being started again)


@dataclass
class SeatRejoin:
    """One seat as the Rejoiner sees it: its people (learned while it plays, kept across the referee's remake), the
    state it is in and since when, when a join was last refused (REJOIN_PAUSE), and how many joins running found
    no game to join (BLIND_JOINS)."""
    people: tuple[int, str] | None = None
    state: Rejoin = Rejoin.PLAYING
    since: float = 0.0
    refused_at: float = -math.inf
    blind_joins: int = 0


def _peoples_store() -> Path | None:
    folder = os.environ.get("CIV2BOT_DATA")
    return Path(folder) / PEOPLES_FILE if folder else None


def recalled_peoples() -> dict[int, tuple[int, str]]:
    """The peoples the seats play, as the referee has kept them (PEOPLES_FILE): seat index (0 the host) → (the
    civilization's number, the people's plural). Empty outside a match, or when nothing is kept yet."""
    store = _peoples_store()
    try:
        kept = json.loads(store.read_text()) if store is not None else {}
        return {int(i): (int(civ), str(people)) for i, (civ, people) in kept.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def remember_peoples(peoples: dict[int, tuple[int, str]]) -> None:
    """Keeps these seats' peoples with those kept before (a seat's entry, once kept, is the seat's own: the Rejoiner
    keeps the guests', `record_peoples` the host's too)."""
    store = _peoples_store()
    if store is None:
        return
    merged = {**recalled_peoples(), **peoples}
    try:
        tmp = store.with_suffix(".tmp")
        tmp.write_text(json.dumps({str(i): list(p) for i, p in sorted(merged.items())}))
        os.replace(tmp, store)
    except OSError:
        pass


def record_peoples(players: list[Player]) -> None:
    """Keeps the people of every seat that has none kept yet - the host's as well as the guests': what a load of the
    match's save hands each seat again (`seat_takes`). A people once kept stays: a seat put on another (a load gone
    wrong) does not make the wrong one its own."""
    kept = recalled_peoples()
    new = {i: people for i, p in enumerate(players) if i not in kept and (people := seat_people(p)) is not None}
    if new:
        remember_peoples(new)


def seat_takes(seats: int, recalled: dict[int, tuple[int, str]], words: list[str]) -> list[People | int | None]:
    """Which civilization each seat takes in a saved game's "Player N:" list: the people the referee has kept for the
    seat (the match resumed from its own save), else --people's word ("Spanish", or "@k": the k-th people still
    alive - counted anew at each load, so a people destroyed since moves every later seat), else None: the row of the
    seat's number. The list lists the humans' peoples in the order of their civilizations, not of the seats: b773's
    second and third seats (Germans, Babylonians) were loaded by rows as the Babylonians and the Germans."""
    takes: list[People | int | None] = []
    for i in range(seats):
        word = words[i] if i < len(words) and words[i] else None
        if i in recalled:
            takes.append(People.named(recalled[i][1]))
        elif word is None:
            takes.append(None)
        else:
            takes.append(int(word[1:]) if word.startswith("@") else People.named(word))
    return takes


def wrong_peoples(players: list[Player], takes: list[People | int | None], timeout: float = 30) -> list[str]:
    """The seats of a loaded game that do not play the people they were to take (`seat_takes`), in words; [] when
    every seat named a people plays it. Read until the game state has arrived (`timeout`)."""
    end = time.time() + timeout
    while True:
        wrong = []
        for i, (p, want) in enumerate(zip(players, takes)):
            if not isinstance(want, People):
                continue
            got = seat_people(p)
            if got is None or got[1] != want.plural:
                wrong.append(f"seat {i + 1} plays {'nothing yet' if got is None else 'the ' + got[1]}, not the "
                             f"{want.plural}")
        if not wrong or time.time() >= end:
            return wrong
        time.sleep(1.0)


class Rejoiner:
    """Joins the seats of a network game that have lost the host to it again: a seat whose game has stood in the main
    menu for REJOIN_AFTER seconds while the host's game goes on with the seat's people alive and no longer human
    (the game hands a lost seat's people to the AI). A people destroyed, or a seat that left by retiring, is not
    rejoined: its people is gone, or its bot is done. A destroyed people's civilization can come back (the game fills
    the place anew, with another people or the same one), so a seat is joined again only while its bot is still
    there to play it - connected to the seat's game besides the referee - and the place holds the seat's people.
    Each seat is in one `Rejoin` state, told to the supervisor through the board."""

    def __init__(self, players: list[Player], game_name: str):
        self.players = players
        self.game_name = game_name
        self.seats: dict[int, SeatRejoin] = {i: SeatRejoin() for i in range(1, len(players))}
        for i, people in self._recalled().items():
            if i in self.seats:
                self.seats[i].people = people

    # The peoples are kept in the referee's data directory (CIV2BOT_DATA): a referee made anew - a deploy, a restart -
    # learns a seat's people only while the seat plays, and one standing in the main menu then (revived a moment
    # before) was never joined again: b034's third and fifth seats, their peoples under the AI.
    def _recalled(self) -> dict[int, tuple[int, str]]:
        return recalled_peoples()

    def _remember(self) -> None:
        remember_peoples({i: s.people for i, s in self.seats.items() if s.people})

    def _enter(self, i: int, state: Rejoin, refused: bool = False) -> None:
        """Seat `i` enters `state` (its clock starts anew on a change); `refused`: a join was declined or failed now."""
        seat = self.seats[i]
        if seat.state is not state:
            seat.state, seat.since = state, time.time()
        if refused:
            seat.refused_at = time.time()
        BOARD.rejoin[i] = state.value

    def check(self, host: Player) -> None:
        if len(self.players) < 2:
            return
        try:
            game = host.view._raw.game()
        except Civ2Error:
            return
        for i, p in enumerate(self.players[1:], 1):
            try:
                self._check_seat(i, p, game, host)
            except (Civ2Error, OSError) as e:        # a seat whose instance is gone for now (its game restarted ...)
                if self.seats[i].state is not Rejoin.UNREACHABLE:
                    _log.warning(RefereeTopic.SEATS, f"seat {i + 1} does not answer: {e}", seat=i + 1)
                self._enter(i, Rejoin.UNREACHABLE)

    def _check_seat(self, i: int, p: Player, game: Game, host: Player) -> None:
        seat = self.seats[i]
        if seat.people is None:
            seat.people = seat_people(p)
            if seat.people is not None:
                self._remember()
            return
        if not p.lobby.at_main_menu():
            d = p.dialog()
            if d is not None and d.section in LOST_HOST_DIALOGS and d.buttons:
                # the game's "You have lost the connection to the host computer": answered here when nobody else
                # does (the seat's bot away), since the main menu - and the rejoin - come only after it
                _log.warning(RefereeTopic.SEATS, f"seat {i + 1} shows {d.section}: answered, for the main menu to follow",
                             seat=i + 1, section=d.section)
                p.answer(button=d.buttons[0])
                self._enter(i, Rejoin.LOST)
                return
            if seat.state is not Rejoin.PLAYING and p.lobby.left_in_menus():
                # a join cut short (a referee made anew in the middle of one) leaves the game in the network menus:
                # back to the main menu, and the join is made again
                _log.warning(RefereeTopic.SEATS, f"seat {i + 1} stands in the network game's menus: back to the main menu",
                             seat=i + 1)
                p.lobby.back_to_main_menu()
                self._enter(i, Rejoin.LOST)
                return
            self._enter(i, Rejoin.PLAYING)
            return
        if seat.state in (Rejoin.PLAYING, Rejoin.UNREACHABLE):
            self._enter(i, Rejoin.LOST)
        civ, people = seat.people
        alive, human = bool(game.active_civs >> civ & 1), bool(game.human_civs >> civ & 1)
        if time.time() - seat.since < REJOIN_AFTER or not alive or human \
                or time.time() - seat.refused_at < REJOIN_PAUSE or seat.state is Rejoin.GONE:
            return
        # the referee's connection, and the status server's (its own, in this process) - neither is a bot: counting
        # the latter rejoined b015's fourth seat with no bot to play it
        if (bots := seat_clients(p)) is not None and bots < 2 + BOARD.connected(i):
            _log.warning(RefereeTopic.REJOIN, f"seat {i + 1} has no bot to play the {people} (its game over, or it left): "
                         "not joined again", seat=i + 1, people=people, why=Rejoin.NO_BOT)
            self._enter(i, Rejoin.NO_BOT, refused=True)
            return
        now = people_in_place(host, civ)
        if now is not None and now != people:
            _log.important(RefereeTopic.REJOIN, f"seat {i + 1}'s people, the {people}, is destroyed: civilization {civ} "
                           f"is the {now} now; not joined again", seat=i + 1, people=people, why=Rejoin.GONE)
            self._enter(i, Rejoin.GONE)
            return
        first = first_free(game.active_civs, game.human_civs)
        if first != civ:
            # the game's list hands a joining seat the first people no human holds, whatever row is chosen: a seat
            # whose people comes later would come in as another, and the host would wait on moves it never makes
            _log.warning(RefereeTopic.REJOIN, f"seat {i + 1} cannot join again as the {people}: the game would hand it "
                         f"civilization {first}, the first no human holds", seat=i + 1, people=people,
                         why=Rejoin.WRONG_ORDER)
            self._enter(i, Rejoin.WRONG_ORDER, refused=True)
            return
        _log.warning(RefereeTopic.REJOIN, f"seat {i + 1} has lost the game ({people} under the AI): joining it again",
                     seat=i + 1, people=people, why=Rejoin.LOST)
        try:
            result = p.lobby.rejoin(self.game_name, People.named(people), net_name=f"player{i}")
        except Civ2Error as e:                           # the game stopped answering in the middle
            result = NotJoined(JoinFailed(str(e)))
        if isinstance(result, Joined):
            _log.info(RefereeTopic.REJOIN, f"seat {i + 1} is back in the game as the {people}", seat=i + 1, people=people,
                      why=Rejoin.PLAYING)
            seat.blind_joins = 0
            self._enter(i, Rejoin.PLAYING)
            return
        _log.warning(RefereeTopic.REJOIN, f"seat {i + 1} could not join again: {result}", seat=i + 1,
                     why=Rejoin.REFUSED)
        # A game that finds no game to join, time after time, while the host advertises one (the other seats
        # join): its own network side has gone bad - b034's third seat looked 67 times over two hours from a
        # game that had stood in the main menu since the night. Only a new game process helps: the supervisor
        # is told (BLIND), and the count starts over.
        seat.blind_joins = seat.blind_joins + 1 if isinstance(result.why, NotAdvertised) else 0
        if seat.blind_joins >= BLIND_JOINS:
            _log.warning(RefereeTopic.REJOIN, f"seat {i + 1}'s game finds no game to join, {seat.blind_joins} times "
                         "running: its game should be started anew", seat=i + 1, why=Rejoin.BLIND)
            seat.blind_joins = 0
            self._enter(i, Rejoin.BLIND, refused=True)
        else:
            self._enter(i, Rejoin.REFUSED, refused=True)


STALL_MIN, STALL_MAX = 90.0, 1800.0     # seconds a turn may stand before it is reported: the quickest match, the slowest
STALL_MARGIN = 3.5                       # ... times the turn a match of its kind takes
STALL_BACKOFF = 2.0                      # the limit's factor for each resume from a save that did not get the turn past it
STALL_RESUMES_MAX = 3                    # ... counted up to this many (eight times the limit)
#: a turn's length, fitted to the bulk campaign's referees (2,009 turns of 16 matches, a 6-core x86_64 guest under full
#: load, 2026-09-29): seconds ~ exp(base) * seats**a * (tiles/1000)**b * (1 + turn)**c - each seat plays its turn in
#: turn, and a later game has more to govern; the map counts for little
TURN_FIT = (0.26, 0.78, 0.17, 0.81)


def stall_limit(seats: int, tiles: int, turn: int) -> float:
    """How long a turn of this match may stand before it is worth a report: STALL_MARGIN times what a turn with this
    many seats, tiles and turns behind it has taken, within STALL_MIN and STALL_MAX. Fitted on one machine: CPUs
    differ, hence the margin. On the fitted turns, 8 of 2,009 came above it - three of them a seat hung, and a
    match's hours without its host - and a seat held up for five hours was reported after a minute and a half. (A first, linear fit left the middle of the game short: two seats at turn 96
    were reported every turn.)"""
    base, per_seat, per_tiles, per_turn = TURN_FIT
    expected: float = math.exp(base) * float(max(1, seats)) ** per_seat * max(0.1, tiles / 1000) ** per_tiles \
        * (1 + max(0, turn)) ** per_turn
    return max(STALL_MIN, min(STALL_MAX, STALL_MARGIN * expected))


@dataclass(frozen=True)
class StallClock:
    """When the turn followed began (`moved`) and when it was reported standing (`reported`, None: not yet) - kept in
    the referee's data directory, so that a referee made anew (every deploy makes one) times a turn still standing from
    its beginning: a clock started with each referee never reached the stall limit while deploys came every 10-20
    minutes, and the supervisor's last resort (twice the limit after the report) never came."""
    turn: int
    moved: float
    reported: float | None = None
    resumes: int = 0                 # times the match went again from a save of this turn after it was reported

    def to_json(self) -> str:
        return json.dumps({"turn": self.turn, "moved": self.moved, "reported": self.reported, "resumes": self.resumes})

    @property
    def backoff(self) -> float:
        """What the turn's stall limit is multiplied by: STALL_BACKOFF for each resume of it that did not get past it."""
        return float(STALL_BACKOFF ** self.resumes)

    @staticmethod
    def resumed(text: str | None, turn: int, now: float) -> "StallClock":
        """The clock a referee before this one kept (`to_json`) when it timed the same turn, else one started now.
        A clock from the future (another machine's time) or unreadable text starts anew."""
        try:
            kept = json.loads(text) if text else None
            if kept is not None and int(kept["turn"]) == turn and float(kept["moved"]) <= now:
                rep = kept.get("reported")
                return StallClock(turn, float(kept["moved"]), float(rep) if rep is not None else None,
                                  int(kept.get("resumes", 0)))
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        return StallClock(turn, now)

    @staticmethod
    def loaded(text: str | None, turn: int, now: float) -> "StallClock":
        """The clock of a match loaded from a save: started now, and one resume more than the kept clock's where that
        clock timed the same turn and had reported it standing - the match went again from a save of a turn that had
        not passed, and the next stall of it is given STALL_BACKOFF times as long. b769 t390 (Prince, a large
        archipelago): its AIs' moves took 20-30 minutes after ours, longer than twice the 830 s limit, and the
        supervisor played the turn again from the same save every 30 minutes for five hours."""
        kept = StallClock.resumed(text, turn, now)
        again = kept.moved < now and kept.reported is not None
        return StallClock(turn, now, None, min(STALL_RESUMES_MAX, kept.resumes + 1) if again else 0)


def _stall_store() -> Path | None:
    folder = os.environ.get("CIV2BOT_DATA")
    return Path(folder) / STALL_FILE if folder else None


def _keep_stall_clock(clock: StallClock) -> None:
    store = _stall_store()
    if store is None:
        return
    try:
        tmp = store.with_suffix(".tmp")
        tmp.write_text(clock.to_json())
        os.replace(tmp, store)
    except OSError:
        pass


def _kept_stall_clock(turn: int, now: float, loaded: bool = False) -> StallClock:
    """The turn's clock as a referee before this one kept it (`StallClock.resumed`), or for a match just loaded from a
    save (`StallClock.loaded`)."""
    store = _stall_store()
    try:
        text = store.read_text() if store is not None else None
    except OSError:
        text = None
    return StallClock.loaded(text, turn, now) if loaded else StallClock.resumed(text, turn, now)


SCORE_EVERY = 10             # turns between the referee's readings of every civilization's score


@dataclass
class ScoreKeeper:
    """The match's record of every civilization's score (SCORE, the bot server's for the referee alone - no player
    sees another people's score): read every SCORE_EVERY turns and once at the game's end, while the seat's game
    still holds the world, and logged with the civilization each seat plays, for the match's placement
    (civ2arena.results). A bot server too old to reckon it, or one that refuses this referee, is asked no more."""
    players: list[Player]
    civs: dict[int, int] = field(default_factory=dict)       # seat number → the civilization it plays, as last seen
    due: int | None = None
    final_read: bool = False
    off: bool = False
    landed: bool = False                                     # a spaceship has landed, as last read: the game is over

    def turn(self, turn: int) -> None:
        if turn % SCORE_EVERY == 0:
            self.due = turn

    def _seats(self) -> list[int | None]:
        for i, p in enumerate(self.players, 1):
            people = seat_people(p)
            if people is not None:
                self.civs[i] = people[0]
        return [self.civs.get(i) for i in range(1, len(self.players) + 1)]

    def read(self, p: Player, final: bool = False) -> bool:
        """Reads and logs the scores through seat `p`'s game; False when it could not now (asked again later)."""
        if self.off or (final and self.final_read):
            return True
        try:
            board = p.client.score()
        except ScoreRefused as e:
            _log.warning(RefereeTopic.SCORE, f"the bot server refuses this referee the score ({e}); no readings",
                         error=e)
            self.off = True
            return True
        except Civ2Error as e:
            _log.debug(RefereeTopic.SCORE, f"no score now: {e}", error=e)
            return False
        if board is None:
            _log.info(RefereeTopic.SCORE, "the bot server is too old to reckon the score (before 1.4); no readings")
            self.off = True
            return True
        seats = self._seats()
        _log.info(RefereeTopic.SCORE, f"{'the closing ' if final else ''}scores at turn {board.turn}: "
                  + ", ".join(f"civ {s.civ} {s.total}{' (landed)' if s.landed else ''}" for s in board.scores)
                  + f"; seats' civilizations {seats}" + (" (a scenario: scored by its objectives)" if board.scenario else ""),
                  turn=board.turn, scores=[asdict(s) for s in board.scores], seats=seats, final=final,
                  scenario=board.scenario)
        self.landed = any(s.landed for s in board.scores)
        if final:
            self.final_read = True
        else:
            self.due = None
        return True


def watch(players: list[Player], save_every: int, stall: float | None, game_name: str = "civ2bot",
          network: bool | None = None, attached: bool = False, humans: int = 0, fresh: bool = False) -> int:
    """Follows the running match through one instance - the first, until its player's game is over, then the next
    still playing: the turn number, the saves, and a report of every seat when the turn stands still; seats that lost
    the host are joined again (Rejoiner). Ends when every seat's game is over, or the instance followed no longer
    answers. `attached` (a referee made anew for a running match): the turn's clock a referee before it kept
    (StallClock) goes on; a match started or loaded starts it anew - a resume from a save of the same turn would
    otherwise be reported standing, and resumed again, at once. `humans`: the match has seats for people - the
    civilizations they hold are told as they change (a person gone, their people under the AI; a person back), and
    the turn's clock starts anew for as long as the host shows a person's move. `fresh` (a world made for this
    match): with saves on, its start is saved at once (auto-t000: a new game begins at turn 0) - the start position
    another match can be played from (same-world pairs)."""
    seat = 0
    host = players[seat]
    rejoiner = Rejoiner(players, game_name)
    network = len(players) > 1 if network is None else network
    if network:
        record_peoples(players)                     # what a resume from the match's save hands each seat again
    try:
        turn = saved = host.world.clock().turn
        width, height = host.view.map_size()
    except (Civ2Error, OSError) as e:
        _log.error(RefereeTopic.SETUP, f"cannot follow the match: {e}", error=e)
        return 1
    clock = _kept_stall_clock(turn, time.time(), loaded=not attached)
    moved, reported, resumes = clock.moved, clock.reported is not None, clock.resumes
    tiles = width * height // 2                      # a row holds width/2 tiles

    def limit_now() -> float:
        """The turn's stall limit: the match's (or --stall's), longer for each resume that did not get past it."""
        base = stall if stall is not None else stall_limit(len(players), tiles, turn)
        return base * StallClock(turn, moved, None, resumes).backoff

    if clock.reported is not None:
        BOARD.stall = (turn, clock.reported, limit_now())
    if resumes:
        _log.info(RefereeTopic.STALL, f"turn {turn} goes again from a save after {resumes} resume(s) that did not get "
                  f"past it: its stall limit is {limit_now():.0f} s", turn=turn, resumes=resumes, limit=round(limit_now()))
    _keep_stall_clock(clock)
    logs.set_turn(turn)
    _log.info(RefereeTopic.SETUP, f"the match: {len(players)} seat(s), a {width}x{height} map of {tiles} tiles",
              seats=len(players), width=width, height=height, tiles=tiles)   # for stall_limit's fit
    due: int | None = start_save(turn, save_every, fresh)   # the turn whose save is still to be made
    start_turn = due
    warned = False
    transfer_since: float | None = None              # since when every seat still in the game waits on a new host
    scored: set[int] = set()                         # seats whose closing score has been read
    keeper = ScoreKeeper(players)
    keeper.due = turn                                # a reading at once: a referee made anew starts the record again
    bot_civs = {civ for civ, _ in recalled_peoples().values()}   # the civilizations the referee's seats play
    held: tuple[int, ...] | None = None              # the civilizations people hold, as last told
    # one seat: the start saved before its bot's first moves keep the screen busy (w004 of the same-world pairs: not
    # once free in four turns); a network game's host shows the notices of the start first - it waits as any save
    if due is not None and not network:
        if (problem := _start_save(host, due)) is None:
            saved, due = due, None
        else:
            _log.info(RefereeTopic.SAVE, f"auto-t{due:03d} not saved at the start ({problem}); trying again", turn=due)
        BOARD.saved = saved
    looked = time.monotonic()
    last_turn = 0.0                                  # the seconds the turn before took
    while True:
        # (a turn that stands is looked at in the slow step too: its own seconds count as soon as they are the more)
        time.sleep(pause := watch_pause(save_every, network, max(last_turn, time.time() - moved), warned))
        at = time.monotonic()
        slept, looked = at - looked, at
        if thawed(slept, WATCH_EVERY):
            # the containers stood paused (tools/bulk.py pause): the frozen time is no turn standing
            moved += slept - pause
            transfer_since = transfer_since and transfer_since + slept - pause
            _keep_stall_clock(StallClock(turn, moved, BOARD.stall[1] if BOARD.stall else None, resumes))
        try:
            nxt = following(players, seat)
            if nxt is None:
                _log.important(RefereeTopic.GAME_OVER, "every seat's game is over; the referee leaves")
                return 0
            # A spaceship's arrival ends the game; seats that took it for the host leaving wait for its hosting to move
            # to them, and nobody is left to hand it over (b001: two seats in that box for good, the rest gone)
            # every seat's closing score, read as its screens stand (the bot leaves the score up SCORE_LOOK seconds):
            # the match's result in the referee's log, whichever seats' screens the game's end then cut short
            for i, p in enumerate(players):
                if i in scored:
                    continue
                try:
                    board = next((w for w in p.windows() if w.kind == "dialog" and w.title == Line.CIVILIZATION_SCORE_CAPS), None)
                    if board is not None:
                        scored.add(i)
                        keeper.read(p, final=True)           # the world is still in the game behind the page
                        _log.important(RefereeTopic.SEATS, f"seat {i + 1}'s closing score: {' | '.join(board.lines()[1:])}",
                                       seat=i + 1, score=board.lines()[1:])
                except Civ2Error:
                    pass
            # (the host itself may stand in its own box, "host", while it waits on a seat's move that never comes:
            # b001 t306, the clients in theirs and the host on the Indians' move, two hours)
            seats_on = [(_in_game(p), host_quit_wait(p.windows())) for p in players
                        if p.turn.attention() is not Attention.GAME_OVER]
            if all_wait_on_host(seats_on):
                if transfer_since is None:
                    transfer_since = time.time()
                    keeper.due = keeper.due if keeper.due is not None else turn   # a landing shows in the score
                host_gone = players[0].turn.attention() is Attention.GAME_OVER
                botless = no_bot_left([(seat_clients(p), BOARD.connected(i)) for i, p in enumerate(players)])
                # no hosting is to move after a spaceship's arrival, nor with the host's own game over, nor to a
                # seat with no bot left to play it
                wait = HOST_GONE_WAIT if host_gone or keeper.landed or botless else HOST_TRANSFER_WAIT
                if time.time() - transfer_since > wait:
                    _log.important(RefereeTopic.GAME_OVER, f"every seat still in the game has waited {wait / 60:.0f} "
                                   f"minutes for the host to move to another machine"
                                   f"{', and the host is out of the game' if host_gone else ''}"
                                   f"{', and a spaceship has landed' if keeper.landed else ''}"
                                   f"{', and no seat has a bot left' if botless else ''}; the match is over and "
                                   "the referee leaves", waited=wait, host_gone=host_gone, landed=keeper.landed,
                                   botless=botless)
                    return 0
            else:
                transfer_since = None
            if nxt != seat:
                _log.info(RefereeTopic.SEATS, f"seat {seat + 1}'s game is over: following the match through seat {nxt + 1}",
                          seat=seat + 1, following=nxt + 1)
                seat, host = nxt, players[nxt]
                moved, reported, BOARD.stall = time.time(), False, None
                _keep_stall_clock(StallClock(turn, moved, None, resumes))
            rejoiner.check(host)
            if humans:
                bot_civs |= {people[0] for p in players if (people := seat_people(p)) is not None}
                state = host.view._raw.game()
                now_held = humans_holding(state.human_civs, bot_civs)
                if now_held != held:
                    gone = sorted(set(held or ()) - set(now_held))
                    _log.important(RefereeTopic.HUMANS, f"human players hold civilization(s) {list(now_held)}"
                                   + (f"; {gone} no longer (under the AI: a player who joins the game takes the "
                                      "first civilization no player holds)" if gone else ""),
                                   held=list(now_held), gone=gone)
                    held = now_held
                if waits_on_a_human(state.current_civ, state.human_civs, bot_civs) and not reported:
                    moved = time.time()              # a person's move: the turn is not standing, however long it takes
            now = host.world.clock().turn
            if now != turn:
                logs.set_turn(now)
                _log.info(RefereeTopic.TURN, f"turn {now} ({time.time() - moved:.0f} s for the last one)", turn=now,
                          seconds=round(time.time() - moved, 1))
                last_turn = time.time() - moved
                turn, moved, reported, resumes, BOARD.stall = now, time.time(), False, 0, None
                _keep_stall_clock(StallClock(turn, moved))
                keeper.turn(now)
                if due is not None and start_turn is not None and due == start_turn and now > start_turn + START_TURNS:
                    # a start save not made in time is given up: a later state is no start position
                    _log.info(RefereeTopic.SAVE, f"auto-t{due:03d} given up: not made by t{start_turn + START_TURNS}", turn=due)
                    due = None
                if save_due(now, saved, save_every):
                    due, warned = now, False
            asked = BOARD.asked
            if asked > BOARD.answered and due != turn:
                # a save asked for at once (tools/arena.py suspend): the turn standing, made as a turn's save is
                _log.info(RefereeTopic.SAVE, f"a save of turn {turn} asked for", turn=turn)
                due = turn
            # The save goes through the host's menus, so it waits until the host's bot is idle: another seat's
            # turn, with nothing asked on the screen. Tried at once, it runs into the notices of the new turn and the
            # bot's first steps. A game of one seat drops the menu commands while the AI works through a long turn
            # of its own (every press, in a late game of 75 cities), so there the player's own turn serves too, when
            # nothing is asked: the bot leaves a file dialog alone for FILE_DIALOG_GRACE.
            ready = (Attention.WAITING,) if len(players) > 1 else \
                (Attention.WAITING, Attention.UNIT, Attention.END_OF_TURN)   # one seat: the AI's turn, or its own
            if keeper.due is not None and host.turn.attention() in ready:
                keeper.read(host)
            if due is not None and host.turn.attention() in ready and host.dialog() is None:
                problem = _save(host, f"auto-t{due:03d}", multiplayer=network)
                if problem is None:
                    saved, due, warned = due, None, False
                    BOARD.saved, BOARD.answered = saved, asked
                elif not warned:
                    _log.warning(RefereeTopic.SAVE, f"auto-t{due:03d} not saved yet ({problem}); trying again", turn=due,
                                 problem=problem)
                    warned = True
            elif not reported and time.time() - moved > (limit := limit_now()):
                reported, BOARD.stall = True, (turn, time.time(), limit)
                _keep_stall_clock(StallClock(turn, moved, BOARD.stall[1], resumes))
                seats: list[dict[str, object]] = []
                lines = []
                for i, p in enumerate(players, 1):
                    d, attention = p.dialog(), p.turn.attention()
                    windows = [(w.kind, w.title) for w in p.windows()]
                    seats.append({"seat": i, "attention": attention, "dialog": d.section if d else None,
                                  "windows": windows})
                    lines.append(f"seat {i}: attention={attention.name} dialog={d.section if d else None} "
                                 f"windows={windows}")
                _log.warning(RefereeTopic.STALL, f"the turn has stood at {turn} for {limit:.0f} s: " + "; ".join(lines),
                             turn=turn, seconds=round(limit), seats=seats)
        except (Civ2Error, OSError) as e:
            if isinstance(e, OSError):
                _log.important(RefereeTopic.GAME_OVER, f"seat {seat + 1}'s instance no longer answers ({e}); the referee "
                               "leaves", seat=seat + 1, error=e)
                return 0
            _log.debug(RefereeTopic.SEATS, f"watching: {e}", error=e)
            # a host too busy to answer is a turn standing too: reported all the same (b032: half an hour in an AI's
            # move, every read failing, and no report for supervise to act on)
            limit = limit_now()
            if not reported and time.time() - moved > limit:
                reported, BOARD.stall = True, (turn, time.time(), limit)
                _keep_stall_clock(StallClock(turn, moved, BOARD.stall[1], resumes))
                _log.warning(RefereeTopic.STALL, f"the turn has stood at {turn} for {limit:.0f} s: (the host does not "
                             "answer)", turn=turn, seconds=round(limit), seats=[])


def _start_save(host: Player, turn: int) -> str | None:
    """A new one-seat world's start saved before its bot takes it over; None when it was, else why not. The game's
    first notice ("In the Beginning", INIT) bars the menu, and its bot answers it only after INIT_CALM and then
    keeps the screen busy into t4 (w005-w010: the start missed in six of ten worlds), so the referee answers the
    start's notices here (START_NOTICES, each its one button) - as it does in a world it retires
    (`Lobby.start_over`) - and saves; the bot takes the world over START_CALM after the first notice has gone
    (`run.wait_for_game`), and the save is tried meanwhile for START_SAVE_WAIT: the game sets its first turn up
    behind the notice (ss05: "no such menu item" at once, saved 6 s later) and may show the historian's report
    (ss06). Any other dialog is left for the bot."""
    d = host.dialog()
    if d is None or d.section != Section.INIT:
        return _save(host, f"auto-t{turn:03d}", multiplayer=False)
    end = time.time() + START_SAVE_WAIT
    problem: str | None = None
    while time.time() < end:
        d = host.dialog()
        if d is not None and d.section in START_NOTICES:
            try:
                host.answer(button=d.buttons[0] if d.buttons else "OK")
                host.wait_dialog_gone(d.section)
            except Civ2Error as e:                       # the bot answered it first: the screen is its own again
                return str(e)
            continue
        if (problem := _save(host, f"auto-t{turn:03d}", multiplayer=False)) is None:
            return None
        time.sleep(0.5)
    return problem


def _save(host: Player, name: str, multiplayer: bool) -> str | None:
    """The host saves; None when it did, else why not (a later try may succeed)."""
    filename = name + (".net" if multiplayer else ".sav")
    try:
        host.save_game(filename)
    except Civ2Error as e:
        return str(e)
    _log.info(RefereeTopic.SAVE, f"saved {filename}", filename=filename, turn=logs.turn())
    BOARD.saved_file = filename
    return None


if __name__ == "__main__":
    stop_on_signals()
    try:
        sys.exit(main())
    except Stopped as e:
        _log.info(RefereeTopic.SETUP, f"stopped ({e.signal.name})", signal=e.signal.name)
        raise
    except Exception:
        _log.exception(RefereeTopic.SETUP, "the process ends on an error")     # the log's word, not only the container's
        raise
