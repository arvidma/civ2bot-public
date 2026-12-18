#!/usr/bin/env python3
"""A person's seat in a match with bots, tested without a person: `tools/arena.py start --human`, and a game of our own
that joins it from outside the match as a person's own Civilization II would.

  tools/human_test.py            one bot and a seat for a person; the stand-in joins, plays, thinks, leaves, comes back
  tools/human_test.py --keep     leave the match and the stand-in up afterwards (take them down with --down)
  tools/human_test.py --down     only take down what an earlier run left
  tools/human_test.py --think S  how long the stand-in sits on its move without touching the game (default 150)
  tools/human_test.py --bot DIR  a bot package of the match; given again for each further bot, up to six (default one
                                 bots/simple) - `--bot bots/strategist` six times is a full table
  tools/human_test.py --no-return   without the last part, the stand-in leaving and joining the game in progress

The stand-in is a game container of the same image started OUTSIDE the match's compose project and on none of its
networks: in a network namespace of its own (pasta) whose only way to the match is the host machine's
127.0.0.1:4993 - the game port `--human` publishes. It walks the game's own menus (Multiplayer Game → Internet Game
→ Join a Multiplayer Game → a net name → the address 127.0.0.1) and is driven through its bot server, which is
published on this machine's localhost for the test alone. It runs the same DLL as the match's instances: under Wine
the game's network code needs the DLL's socket buffer fix to get through the handshake at all (game-internals,
"Network games"), so a game without the DLL - a person's on Windows - is what this test cannot stand in for.

What it checks: the game port is published on 127.0.0.1 and nowhere else, and the bot is on its own network alone;
the referee waits for the person in the lobby and starts the game when they are in; the stand-in gets a people of
its own and the turns go on with the bot playing; a move the stand-in thinks about for minutes is not reported as a
stall and the bot stays; under `tools/arena.py supervise` the bot, its container killed, is started again while the person's seat is
left as it was and the match is not resumed from a save; a stand-in whose game dies is told of by the referee (its
people under the AI), and joining again by the same address hands it its people back.

Podman only (the stand-in's network is pasta's). Its match is named `humantest`, on ports 9300-9360 and 9109.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "civ2arena")]   # the projects it imports

from civ2bot import Civ2Error, Player, logs                # noqa: E402
from civ2arena import logstore                           # noqa: E402
from civ2arena.arena import GAME_PORT, Arena, SupervisorTopic, free_port  # noqa: E402
from civ2bot.dev.host import check_game_dir, volume        # noqa: E402
from civ2bot.dev.ui import GameUI                          # noqa: E402
from civ2bot.lobby import GameSetup                        # noqa: E402
from civ2bot.referee import RefereeTopic                   # noqa: E402
from civ2bot.rulebook import People                        # noqa: E402
from civ2bot.turn import Attention                         # noqa: E402
from civ2bot.words import WAIT_SECTIONS, Line, Section     # noqa: E402

ENGINE = "podman"
NAME, PORT_BASE = "humantest", 9300
ARENA = Arena(NAME, PORT_BASE)
STANDIN, STANDIN_PORT = "civ2-humantest-standin", PORT_BASE + 60
ADDRESS = "127.0.0.1"
LOST_WAIT = 300.0                 # seconds the host is given to notice the stand-in gone (about two minutes in its own move)


def sh(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def down() -> None:
    subprocess.run([ENGINE, "rm", "-f", STANDIN], capture_output=True)
    subprocess.run([sys.executable, str(ROOT / "tools/arena.py"), "down", "--game-name", NAME], capture_output=True)


def referee_said(topic: RefereeTopic, since: float) -> list[logs.Record]:
    """The referee's records about `topic` since `since`, from the match's log (the log server takes them in)."""
    said = logstore.read(logstore.Query(logstore.match_name(NAME), "referee", logs.Level.INFO, logs.Stream.REFEREE,
                                        since=since))
    return [e.record for e in said if e.record.about(topic)]


def wait_for(what: str, test, timeout: float, every: float = 1.0):
    end = time.time() + timeout
    while True:
        got = test()
        if got:
            return got
        if time.time() > end:
            raise TimeoutError(f"{what}: not within {timeout:.0f} s")
        time.sleep(every)


def wait_dialog(p: Player, section: str, timeout: float = 30) -> None:
    wait_for(f"the dialog {section}", lambda: (d := p.dialog()) is not None and d.section == section, timeout, 0.2)


def join_by_address(p: Player, net_name: str) -> None:
    """What a person does in their own game: the main menu → Multiplayer Game → Internet Game → Join a Multiplayer
    Game → a net name → the address of the machine the match runs on. The game then waits for the host."""
    wait_for("the main menu", p.lobby.at_main_menu, 90, 0.5)
    p.answer(option=Line.MULTIPLAYER_GAME)
    wait_dialog(p, Section.MULTITYPE2)
    p.answer(option=Line.INTERNET_GAME)
    wait_dialog(p, Section.LAN1)
    p.answer(option=Line.JOIN_A_MULTIPLAYER_GAME)
    wait_dialog(p, Section.NETNAME)
    p.answer(text=net_name)
    wait_dialog(p, Section.IPOFGAME)
    p.answer(text=ADDRESS)


def into_the_game(p: Player, setup: GameSetup, row: int, timeout: float) -> None:
    """The game's questions of a joining player, answered until the game runs here."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if p.lobby.setup_step(setup, civ_row=row):
                return
        except Civ2Error:
            pass
        time.sleep(0.1)
    d = p.dialog()
    raise TimeoutError(f"the stand-in is not in the game after {timeout:.0f} s: it shows "
                       f"{(d.section, d.title) if d else None}")


def clear_notices(p: Player) -> None:
    """The game's notices answered (never a WAIT dialog: Enter there is Cancel)."""
    for _ in range(20):
        d = p.dialog()
        if d is None or d.section in WAIT_SECTIONS or d.section.startswith("WAIT") or not d.buttons:
            return
        try:
            p.answer(option=0, button=d.buttons[0]) if d.options else p.answer(button=d.buttons[0])
        except Civ2Error:
            pass
        time.sleep(0.6)


def own_move(p: Player) -> bool:
    return p.view._raw.game().current_civ == p.view.game().my_civ


def play_a_turn(p: Player, timeout: float = 300) -> None:
    """The stand-in's move, as little of one as there is: its notices answered, its units put to sleep, its turn
    ended. Waits for the move first - a network game hands the moves round one player at a time - and, the turn
    ended, for the game to take it (the move passing on)."""
    end = time.time() + timeout
    while time.time() < end:
        clear_notices(p)
        try:
            if not own_move(p):
                time.sleep(0.5)
                continue
            a = p.turn.attention()
            if a is Attention.UNIT:
                p.units.commit(p.units.plan(p.units.active()).order("Sleep"))
            elif a is Attention.END_OF_TURN:
                turn = p.view.game().turn
                p.turn.end_turn()
                wait_for("the game to take the end of the move",
                         lambda: not own_move(p) or p.view.game().turn != turn, 60, 0.3)
                return
            elif a is Attention.WINDOW:
                p.turn.close_window()
            else:
                time.sleep(0.5)
        except (Civ2Error, TimeoutError, LookupError, ValueError):   # the state moved on; look again
            time.sleep(0.3)
    raise TimeoutError(f"the stand-in's move did not come to its end in {timeout:.0f} s (attention {p.turn.attention()})")


def supervisor_said(since: float) -> list[logs.Record]:
    """The supervisor's records since `since`, from the match's log."""
    said = logstore.read(logstore.Query(logstore.match_name(NAME), "supervisor", logs.Level.INFO,
                                        logs.Stream.SUPERVISOR, since=since))
    return [e.record for e in said]


def supervised_check(me: Player, civ: int, lap) -> list[str]:
    """The match under `tools/arena.py supervise --resume` with the person in it: the bot's container is killed, the
    supervisor starts the bot again, and the person's seat is as it was - the same game process in the game, the
    same civilization, never reported gone - and the match is not started again from a save."""
    problems: list[str] = []
    bot = ARENA.container("bot1")
    started_at = lambda: sh(ENGINE, "inspect", bot, "--format", "{{.State.StartedAt}}").strip()   # noqa: E731
    running = lambda: subprocess.run([ENGINE, "inspect", bot, "--format", "{{.State.Running}}"],   # noqa: E731
                                     capture_output=True, text=True).stdout.strip() == "true"
    since, first_start = time.time(), started_at()
    idle_before = me.view.game().turn
    supervisor = subprocess.Popen([sys.executable, str(ROOT / "tools/arena.py"), "supervise", "--game-name", NAME,
                                   "--resume", "--every", "10"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for("the supervisor's word that a person plays in the match",
                 lambda: [r for r in supervisor_said(since) if r.about(SupervisorTopic.MATCH) and "people" in r.data],
                 120, 2.0)
        sh(ENGINE, "kill", bot)
        wait_for("the supervisor to start the killed bot again",
                 lambda: running() and started_at() != first_start, 300, 2.0)
        said = supervisor_said(since)
        if not [r for r in said if r.about(SupervisorTopic.BOT) and r.data.get("seat") == 1]:
            problems.append(f"the supervisor did not say it started the bot again: {[r.text for r in said]}")
        acted_otherwise = [r.text for r in said if r.about(SupervisorTopic.RESUME) or r.about(SupervisorTopic.REVIVE)]
        if acted_otherwise:
            problems.append(f"the supervisor did more than start the bot again: {acted_otherwise}")
        # the person's seat: the same game, still in the match as the same civilization, never told of as gone
        if not me.lobby.in_game() or me.view.game().my_civ != civ:
            problems.append(f"the person's seat changed under the supervisor: in the game {me.lobby.in_game()}, "
                            f"civilization {me.view.game().my_civ}, not {civ}")
        gone = [r.text for r in referee_said(RefereeTopic.HUMANS, since) if civ in r.data.get("gone", [])]
        if gone:
            problems.append(f"the referee told of the person as gone while the bot was started again: {gone}")
        turn = me.view.game().turn
        play_a_turn(me)
        wait_for("the turn to move on with the bot started again", lambda: me.view.game().turn > turn, 600)
        lap(f"under supervise: the bot killed and started again, the person's seat untouched (turn {idle_before} → "
            f"{me.view.game().turn}), no resume")
    finally:
        supervisor.terminate()
        try:
            supervisor.wait(timeout=20)
        except subprocess.TimeoutExpired:
            supervisor.kill()
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true", help="leave the match and the stand-in up afterwards")
    ap.add_argument("--down", action="store_true", help="only take down what an earlier run left")
    ap.add_argument("--think", type=float, default=150, metavar="S",
                    help="seconds the stand-in sits on its own move without touching the game (default 150)")
    ap.add_argument("--no-return", action="store_true",
                    help="leave out the last part: the stand-in's game dying and joining the game in progress again")
    ap.add_argument("--bot", type=Path, action="append", metavar="DIR",
                    help="a bot package of the match, once for each bot, up to six (default: one bots/simple)")
    args = ap.parse_args()
    bots: list[Path] = args.bot or [ROOT / "bots/simple"]
    if len(bots) > 6:
        ap.error("at most six bots beside the person's seat")
    if args.down:
        down()
        return 0
    t0 = time.time()
    lap = lambda what: print(f"[{time.time() - t0:6.1f} s] {what}", flush=True)   # noqa: E731
    check_game_dir(ROOT / "resources/civ2mpg")
    if not (ROOT / "native/out/wsock32.dll").exists():
        sys.exit("build the DLL first: tools/lan_test.py --build")
    down()
    if not free_port(GAME_PORT):
        sys.exit(f"127.0.0.1:{GAME_PORT} is in use (another match with --human, or a game hosting on this machine)")
    errors: list[str] = []
    try:
        started = time.time()
        code = subprocess.call([sys.executable, str(ROOT / "tools/arena.py"), "start", "--game-name", NAME,
                                "--port-base", str(PORT_BASE), "--human", "--human-wait", "900", "--turns", "60",
                                "--no-scoreboard", "--allow-changed", "-d", *map(str, bots)])
        if code:
            sys.exit(f"tools/arena.py start failed ({code})")
        lap(f"the match is up: {len(bots)} bot(s), and a seat for a person")

        # what is open, and to whom
        published = sh(ENGINE, "port", ARENA.container("game1")).split()
        game_port = [line for line in sh(ENGINE, "port", ARENA.container("game1")).splitlines()
                     if line.startswith(f"{GAME_PORT}/")]
        if game_port != [f"{GAME_PORT}/tcp -> 127.0.0.1:{GAME_PORT}"]:
            errors.append(f"the game port is not published on 127.0.0.1 alone: {game_port} ({published})")
        for n in range(1, len(bots) + 1):
            networks = json.loads(sh(ENGINE, "inspect", ARENA.container(f"bot{n}"), "--format",
                                     "{{json .NetworkSettings.Networks}}"))
            if list(networks) != [f"{ARENA.project}_bot{n}"]:
                errors.append(f"bot {n} is on networks {list(networks)}, not its own alone")
            internal = sh(ENGINE, "network", "inspect", f"{ARENA.project}_bot{n}", "--format", "{{.Internal}}").strip()
            if internal != "true":
                errors.append(f"bot {n}'s network is not internal ({internal})")
        lap(f"the game port is on 127.0.0.1:{GAME_PORT} alone; each bot is on its own internal network alone")

        # the stand-in: outside the match's project and networks; only 127.0.0.1:4993 of the host machine leads in
        sh(ENGINE, "run", "-d", "--name", STANDIN, "--network", f"pasta:-T,{GAME_PORT}", "--cpus", "1.5",
           "--memory", "2g", "-e", "CIV2_VIEW=0", "-p", f"127.0.0.1:{STANDIN_PORT}:4950",
           *volume(ROOT / "resources/civ2mpg", "/opt/civ2-src", read_only=True),
           *volume(ROOT / "native/out", "/opt/civ2-overlay", read_only=True),
           *volume(ROOT / "config", "/opt/civ2-config", read_only=True), "civ2-base")
        ui = GameUI(STANDIN, STANDIN_PORT).connect(timeout=180)
        assert ui.client is not None
        me = Player(ui.client)
        me.turn.guard_stalls = False
        wait_for("the referee's word that it waits for the person",
                 lambda: referee_said(RefereeTopic.HUMANS, started), 600, 2.0)
        lap("the referee waits for the person in the lobby")
        join_by_address(me, "standin")
        into_the_game(me, GameSetup(), row=len(bots), timeout=600)   # the row after the bots': the first not taken
        people = me.rulebook.people(me.view.me().leader)
        civ = me.view.game().my_civ
        if people is None:
            raise RuntimeError("the stand-in's people could not be named")
        lap(f"the stand-in is in the game as the {people.plural}, civilization {civ}")
        held = wait_for("the referee's word on the civilization the person holds",
                        lambda: [r for r in referee_said(RefereeTopic.HUMANS, started) if "held" in r.data], 120, 2.0)
        if list(held[-1].data["held"]) != [civ]:
            errors.append(f"the referee says people hold {held[-1].data['held']}, the stand-in plays {civ}")

        # the turns go on, the bot playing its own
        first = me.view.game().turn
        for _ in range(3):
            play_a_turn(me)
        wait_for("the turn to move on", lambda: me.view.game().turn >= first + 2, 300)
        lap(f"three moves played beside the bot: turn {first} → {me.view.game().turn}")

        # a person thinks: minutes on one move, the game untouched
        wait_for("the stand-in's move", lambda: (clear_notices(me), own_move(me))[1], 300)
        thinking_since, turn = time.time(), me.view.game().turn
        time.sleep(args.think)
        if me.view.game().turn != turn or not own_move(me):
            errors.append(f"the stand-in's move of turn {turn} was not waited for: turn {me.view.game().turn}, "
                          f"attention {me.turn.attention()}")
        stalls = referee_said(RefereeTopic.STALL, thinking_since)
        if stalls:
            errors.append(f"the referee took the person's thinking for a stall: {[r.text for r in stalls]}")
        for n in range(1, len(bots) + 1):
            if sh(ENGINE, "inspect", ARENA.container(f"bot{n}"), "--format", "{{.State.Running}}").strip() != "true":
                errors.append(f"bot {n} left while the person thought")
        play_a_turn(me)
        wait_for("the turn to move on after the thinking", lambda: me.view.game().turn > turn, 300)
        lap(f"{args.think:.0f} s of thinking on one move: waited for, no stall reported, the bot still there")

        errors += supervised_check(me, civ, lap)

        if not args.no_return:
            # the person's game dies; the referee says so; joining again by the same address hands the people back
            gone_at = time.time()
            sh(ENGINE, "exec", STANDIN, "civ2ctl", "stop")
            wait_for("the referee's word that the person is gone",
                     lambda: [r for r in referee_said(RefereeTopic.HUMANS, gone_at) if civ in r.data.get("gone", [])],
                     LOST_WAIT, 2.0)
            lap(f"the stand-in's game stopped: the referee told of it {time.time() - gone_at:.0f} s later (the "
                f"{people.plural} under the AI)")
            back_at = time.time()
            ui.restart()
            assert ui.client is not None
            me = Player(ui.client)
            me.turn.guard_stalls = False
            join_by_address(me, "standin")
            try:
                into_the_game(me, GameSetup(take_over=People.named(people.plural)), row=0, timeout=300)
            except TimeoutError as e:
                # the game's own join into a game in progress stands still at times on a loaded machine, the host in
                # "New Player Receiving Game State" and the joining game in "Waiting for others to join the game" with
                # nothing on the network (lan_test's rejoin meets the same): the match does not go on from there
                d = me.dialog()
                if d is not None and d.section == Section.WAITINGONJOIN:
                    raise SystemExit("human test FAILED at the return: the game's join into a game in progress stood "
                                     "still (the known flake of the hot join, docs/known-limitations.md); everything "
                                     "before it passed - run it again, or --no-return") from None
                raise e
            again = me.rulebook.people(me.view.me().leader)
            if me.view.game().my_civ != civ or again is None or again.plural != people.plural:
                errors.append(f"the stand-in came back as {again.plural if again else None} (civilization "
                              f"{me.view.game().my_civ}), not the {people.plural} ({civ})")
            wait_for("the referee's word that the person is back",
                     lambda: [r for r in referee_said(RefereeTopic.HUMANS, back_at) if civ in r.data.get("held", [])], 120, 2.0)
            turn = me.view.game().turn
            play_a_turn(me)
            wait_for("the turn to move on after the return", lambda: me.view.game().turn > turn, 300)
            lap(f"joined again by the same address: the {people.plural} back, and the turns go on")
        ui.close()
    finally:
        if not args.keep:
            down()
    if errors:
        print("human test FAILED:\n  " + "\n  ".join(errors))
        return 1
    lap("human test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
