#!/usr/bin/env python3
"""Network test: host + client set up a LAN game and enter it; chat, saving, and a seat lost and joined again.

  tools/lan_test.py            start the containers if needed, otherwise reuse them
  tools/lan_test.py --fresh    tear down and restart the containers first
  tools/lan_test.py --build    rebuild wsock32.dll first (native/)
  tools/lan_test.py --new-game new game with world generation instead of tools/fixtures/lanfix.net (~+10 s)
  tools/lan_test.py --coverage record what it exercised in arena/coverage/lan-test/ (tools/coverage.py)

Reused containers only restart the game process (civ2ctl restart), which
also loads a freshly built DLL.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))
if "--coverage" in sys.argv:                     # before the library is imported: it starts recording as it loads
    os.environ["CIV2BOT_COVERAGE"] = str(ROOT / "arena/coverage/lan-test")

from civ2bot import PlayerView                      # noqa: E402
from civ2bot.dev.host import build_dll_command, check_game_dir, compose_env   # noqa: E402
from civ2bot.dev.ui import ENGINE, GameUI           # noqa: E402

HOST, CLIENT = ("civ2_host_1", 4950), ("civ2_client1_1", 4951)
#: the two tokens the game is started with: one for the players, one for the referee. Fixed here because the test
#: is its own closed world; a real match draws them fresh (tools/arena.py).
BOT_TOKEN, REFEREE_TOKEN = "lantest-bot", "lantest-referee"
COMPOSE = ["podman-compose", "-f", str(ROOT / "docker/compose.yaml"), "--profile", "two-player"]


def sh(*cmd: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def running(name: str) -> bool:
    r = subprocess.run([ENGINE, "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True)
    return r.stdout.strip() == "true"


def smeds_log(name: str) -> str:
    return subprocess.run([ENGINE, "exec", name, "cat", "/home/civ/civ2/smeds.log"],
                          capture_output=True, text=True, errors="replace").stdout


def wait_log(name: str, text: str, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if text in smeds_log(name):
            return
        time.sleep(0.2)
    raise TimeoutError(f"{name}: '{text}' never appeared in smeds.log")


def slow_network_check(hp, cp, delay_ms: int, client_only: bool = False) -> list:
    """Plays a few turns with the network held back, and checks that the two sides end up with the same world.
    `client_only`: the client alone is slow to read and send, the host untouched - a client that drains its 8 kB
    receive buffer (the shim's size, XDaemon's need) slower than the host's words come lets the host's send fail;
    whether the game then loses a message is the question behind the campaign's clients that lose step.

    A snapshot taken while a game is working is not a state anyone is in - the sides then disagree about units
    neither player owns, because one has moved them and the other has not - so both are waited for first."""
    from civ2bot.raw import RawState
    from civ2bot.turn import Attention

    def picture(p):
        raw = RawState(p.client)
        return (sorted((u.owner, u.type, u.x, u.y) for u in raw.units()),
                sorted((c.owner, c.name, c.x, c.y, c.size) for c in raw.cities()))

    def play_a_turn(p) -> None:
        end = time.time() + 120
        while time.time() < end:
            d = p.dialog()
            if d is not None and not d.section.startswith("WAIT"):
                try:
                    p.answer(option=0, button=d.buttons[0]) if d.options else p.answer(button=d.buttons[0])
                except Exception:
                    pass
                continue
            if p.turn.attention() is Attention.UNIT:
                try:
                    p.units.commit(p.units.plan(p.units.active()).order("Sleep"))
                    continue
                except Exception:
                    pass
            try:
                p.turn.end_turn()
            except Exception:
                pass
            return

    problems: list = []
    for c in ((cp.client,) if client_only else (hp.client, cp.client)):
        try:
            c.net_delay(delay_ms)
        except Exception as e:
            return [f"the delay could not be set ({e}); --slow needs --env CIV2BOT_DEBUG=1 on reused containers"]
    try:
        for _ in range(3):
            for p in (hp, cp):
                play_a_turn(p)
            for p in (hp, cp):
                if not p.client.settled(still_ms=200, timeout=60):
                    problems.append("a side never came to rest after the turn")
            (hu, hc), (cu, cc) = picture(hp), picture(cp)
            if hu != cu:
                problems.append(f"the sides disagree about units: host only {[u for u in hu if u not in cu][:3]}, "
                                f"client only {[u for u in cu if u not in hu][:3]}")
            if hc != cc:
                problems.append(f"the sides disagree about cities: host {len(hc)}, client {len(cc)}")
            ht, ct = hp.view.game().turn, cp.view.game().turn
            hm, cm = hp.view._raw.game().current_civ, cp.view._raw.game().current_civ
            if (ht, hm) != (ct, cm):
                problems.append(f"the sides stand apart: host turn {ht} move {hm}, client turn {ct} move {cm} "
                                f"(client quiet {cp.client.net_state()[1]} ms)")
    finally:
        for c in (hp.client, cp.client):
            c.net_delay(0)
        # the slowed side catches up, and a word of the game's that arrived late is answered: the checks after this
        # one need both sides at rest with nothing on the screen (the host waits on the slow client's turn meanwhile)
        end = time.time() + 60
        clear = 0
        while time.time() < end:
            up = [(p, d) for p in (hp, cp) if (d := p.dialog()) is not None]
            if not up:
                clear += 1
                if clear >= 4:                   # nothing up for two seconds running: the late words have come
                    break
                time.sleep(0.5)
                continue
            clear = 0
            for p, d in up:
                if not d.section.startswith("WAIT"):
                    try:
                        p.answer(option=0, button=d.buttons[0]) if d.options else p.answer(button=d.buttons[0])
                    except Exception:
                        pass
            time.sleep(0.5)
        else:
            problems.append(f"after the slow turns a dialog still stands: {[('host' if p is hp else 'client', d.section) for p, d in up]}")
    return problems


LOST_WAIT = float(os.environ.get("LAN_TEST_LOST_WAIT", "180"))   # seconds the host is given to notice a client lost: it
                                                                   # takes about two minutes when the client dies in its own move


def lost_seat_check(hp, client: GameUI) -> list:
    """A seat whose game dies, and comes back: the host is told the connection is lost (ConnectionLost) and goes on
    with the seat's people under the AI; the seat's game is started again and joins the game in progress
    (Lobby.rejoin), taking its own people back; the host is told (PlayerJoined). The host plays on meanwhile, as it
    would in a match: it answers the notices, sleeps its units and ends its turns."""
    from civ2bot import Player
    from civ2bot.client import Civ2Client
    from civ2bot.events import ConnectionLost, PlayerJoined
    from civ2bot.raw import RawState
    from civ2bot.turn import Attention
    from civ2bot.words import HOLDING_SECTIONS

    cp = Player(client.client)
    people = cp.rulebook.people(cp.view.me().leader)
    civ = cp.view.game().my_civ
    if people is None:
        return ["the client's people could not be named"]
    events: list = []
    stop = threading.Event()
    host_state = RawState(Civ2Client("127.0.0.1", HOST[1]))   # a connection of its own: hp is the host thread's

    def host_plays() -> None:
        while not stop.is_set():
            try:
                noticed = hp.client.dialog()[2] in HOLDING_SECTIONS
                a = hp.turn.attention()
                if noticed and a is not Attention.WAITING and hp.client.dialog()[2] in HOLDING_SECTIONS:
                    # "New Player Receiving Game State" goes only when the host's game has had no input for 20 s:
                    # a host that acts under it keeps the joining seat out for good
                    acted_under_notice.append(a)
                if a is Attention.DECISION:
                    d = hp.decisions.pending()
                    if d is not None and not d.topic.startswith("WAIT") and d.buttons:
                        if d.event is not None:
                            events.append(d.event)
                        hp.decisions.decide(d)
                elif a is Attention.UNIT:
                    hp.units.commit(hp.units.plan(hp.units.active()).order("Sleep"))
                elif a is Attention.END_OF_TURN:
                    hp.turn.end_turn()
                elif a is Attention.WINDOW:
                    hp.turn.close_window()
            except Exception:                    # noqa: BLE001 - the state moved on; look again
                pass
            time.sleep(0.3)

    player = threading.Thread(target=host_plays, daemon=True)
    acted_under_notice: list = []
    player.start()
    problems: list = []
    try:
        g = host_state.game()                    # hp is the host thread's: only host_state is read from here
        print(f"  the client's game is stopped while the host shows civilization {g.current_civ}'s move "
              f"(the host's own {g.human_civ}, the client's {civ})", flush=True)
        sh(ENGINE, "exec", CLIENT[0], "civ2ctl", "stop")
        stopped = time.time()
        end = time.time() + LOST_WAIT
        while not any(isinstance(e, ConnectionLost) for e in events) and time.time() < end:
            time.sleep(0.5)
        lost = [e for e in events if isinstance(e, ConnectionLost)]
        if lost != [ConnectionLost("LOSTCLIENT", "client1")]:
            g = host_state.game()
            return [f"the host was not told the client is lost in {LOST_WAIT:.0f} s: {events}; it shows civilization "
                    f"{g.current_civ}'s move"]
        print(f"  the host was told {time.time() - stopped:.0f} s after the client's game stopped", flush=True)
        humans = host_state.game().human_civs
        if humans >> civ & 1:
            problems.append(f"the lost seat's people is still human ({humans:#b})")
        client.restart()
        cp = Player(client.client)
        end = time.time() + 30
        while not cp.lobby.at_main_menu() and time.time() < end:
            time.sleep(0.5)
        joined = cp.lobby.rejoin("lantest", people, net_name="client1")
        from civ2bot.lobby import Joined
        if not isinstance(joined, Joined):
            problems.append(f"the seat did not join again: {joined}")
        end = time.time() + 30
        while not any(isinstance(e, PlayerJoined) for e in events) and time.time() < end:
            time.sleep(0.5)
        if PlayerJoined("NEWPLAYER", "client1") not in events:
            problems.append(f"the host was not told the seat is back: {events}")
        if cp.view.game().my_civ != civ or not host_state.game().human_civs >> civ & 1:
            problems.append(f"the seat did not get its people back: civ {cp.view.game().my_civ}, not {civ}")
        if acted_under_notice:
            problems.append(f"the host was read as wanting input under the joining seat's notice: {acted_under_notice[:5]}")
    finally:
        stop.set()
        player.join(timeout=5)
    return problems


def retire_check(hp, client: GameUI) -> list:
    """A seat retires on purpose (Game → Retire): its game goes back to the main menu, and the host is told who
    retired and what becomes of the people (PlayerRetired: under the AI, or gone, as the game was hosted)."""
    from civ2bot import Player
    from civ2bot.events import PlayerRetired
    from civ2bot.turn import Attention

    cp = Player(client.client)
    events: list = []
    stop = threading.Event()

    def host_answers() -> None:
        while not stop.is_set():
            try:
                if hp.turn.attention() is Attention.DECISION:
                    d = hp.decisions.pending()
                    if d is not None and not d.topic.startswith("WAIT") and d.buttons:
                        if d.event is not None:
                            events.append(d.event)
                        hp.decisions.decide(d)
            except Exception:                    # noqa: BLE001 - the state moved on; look again
                pass
            time.sleep(0.3)

    listener = threading.Thread(target=host_answers, daemon=True)
    listener.start()
    try:
        end = time.time() + 60
        while cp.dialog() is not None and time.time() < end:     # the seat's own notices first
            d = cp.decisions.pending()
            if d is not None and not d.topic.startswith("WAIT"):
                cp.decisions.decide(d)
            time.sleep(0.3)
        cp.lobby.retire()
        end = time.time() + 60
        while not any(isinstance(e, PlayerRetired) for e in events) and time.time() < end:
            time.sleep(0.5)
        retired = [e for e in events if isinstance(e, PlayerRetired)]
        if not retired:
            return [f"the host was not told the seat retired: {events}"]
        print(f"  the host was told: {retired[0]}")
        return []
    except Exception as e:                       # noqa: BLE001
        return [f"the seat could not retire: {type(e).__name__}: {e}"]
    finally:
        stop.set()
        listener.join(timeout=5)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--new-game", action="store_true")
    ap.add_argument("--coverage", action="store_true", help="record what the test exercised (tools/coverage.py)")
    ap.add_argument("--slow-client", type=int, default=0, metavar="MS",
                    help="the client alone held back this long per send and receive (the host untouched); the lost-step "
                         "question (needs --env CIV2BOT_DEBUG=1 on reused containers)")
    ap.add_argument("--slow", type=int, default=0, metavar="MS",
                    help="hold every send and receive back this long and check that the two sides still agree "
                         "(needs --env CIV2BOT_DEBUG=1 on reused containers)")
    ap.add_argument("--env", action="append", default=[], metavar="K=V", help="environment variable for the game process (requires reused containers)")
    args = ap.parse_args()
    t0 = time.time()
    lap = lambda what: print(f"[{time.time() - t0:5.1f} s] {what}")

    if args.build:
        sh(*build_dll_command())
        lap("DLL built")
    if not (ROOT / "native/out/wsock32.dll").exists():
        sys.exit("build first: tools/lan_test.py --build")
    check_game_dir(ROOT / "resources/civ2mpg")

    os.environ["CIV2BOT_TOKEN"] = BOT_TOKEN       # every connection of ours is an ordinary player's unless it says otherwise
    reuse = not args.fresh and running(HOST[0]) and running(CLIENT[0])
    if not reuse:
        subprocess.run(COMPOSE + ["down"], capture_output=True)
        sh(*COMPOSE, "up", "-d", env=dict(os.environ, **compose_env(),
                                          CIV2BOT_TOKEN=BOT_TOKEN, CIV2BOT_REFEREE=REFEREE_TOKEN))
        lap("containers started")
    host, client = GameUI(*HOST), GameUI(*CLIENT)
    with ThreadPoolExecutor(2) as pool:
        env = dict(e.split("=", 1) for e in args.env)
        list(pool.map(lambda ui: ui.restart(env) if reuse else ui.connect(), (host, client)))
    lap("both at the main menu")

    with ThreadPoolExecutor(2) as pool:          # the client goes to the LAN menu while the host sets up the game
        nav = pool.submit(client.goto_lan_menu)
        if args.new_game:
            host.host_new_game("hostbot", "lantest")
        else:
            host.put_file(ROOT / "tools/fixtures/lanfix.net")
            host.host_saved_game("lanfix.net", "hostbot", "lantest")
        nav.result()
    lap("host waiting for players")
    client.join_first_game("client1", at_lan_menu=True)
    wait_log(HOST[0], "New client connection")
    lap("client connected")

    host.start_game()
    pending, deadline = {host, client}, time.time() + 120
    while pending:
        if time.time() > deadline:
            raise TimeoutError("the game start never completed: " + ", ".join(f"{u.container}={u.screen()}" for u in pending))
        for ui in list(pending):
            if ui.setup_step(pick=0 if ui is host else 1):
                pending.discard(ui)
        time.sleep(0.05)
    lap("both in the game")

    hv, cv = PlayerView(host.client), PlayerView(client.client)
    end = time.time() + 10                      # the client first gets the host's state, then its own civ
    def settled() -> bool:                       # the two sides are read at different moments during the turn start
        a, b = hv.game(), cv.game()
        return a.my_civ != b.my_civ and (a.turn, a.year) == (b.turn, b.year)
    while not settled() and time.time() < end:
        time.sleep(0.1)
    hg, cg = hv.game(), cv.game()
    print(f"  host:   civ {hg.my_civ}, {hg.year_text}, {len(hv.my_units())} units")
    print(f"  client: civ {cg.my_civ}, {cg.year_text}, {len(cv.my_units())} units")
    errors = []
    if hg.my_civ == cg.my_civ:
        errors.append("host and client have the same civilization")
    if (hg.turn, hg.year) != (cg.turn, cg.year):
        errors.append("turn/year differ between host and client")
    if not hv.my_units() or not cv.my_units():
        errors.append("one side has no units")
    for name in (HOST[0], CLIENT[0]):
        bad = [l for l in smeds_log(name).splitlines() if any(k in l for k in ("FAILED", "timed out", "has shutdown"))]
        errors += [f"{name}: {l.strip()}" for l in bad]
    # Chat between the players: the client writes, the host gets Attention.CHAT, reads and replies to one recipient
    from civ2bot import Player
    from civ2bot.turn import Attention
    hp, cp = Player(host.client), Player(client.client)
    for p in (hp, cp):                          # the turn start's messages (new game: INIT, OURTURNTOMOVE ...)
        while (d := p.dialog()) is not None and not d.options and not d.section.startswith("WAIT"):
            p.answer()
            time.sleep(0.6)
    sent = cp.chat.send("Greetings from the client – éüñ")     # non-ASCII probes the game's cp1252 round trip
    end = time.time() + 8
    while hp.turn.attention() is not Attention.CHAT and time.time() < end:
        time.sleep(0.1)
    got = hp.chat.read().received if hp.chat.is_open() else ()
    if not sent.broadcast or not any("éüñ" in line for line in got):
        errors.append(f"the chat did not arrive: sent {sent.log}, received {got}")
    else:
        them = next(iter(hp.chat.read().sending_to))
        hp.chat.send("Reply to one", to=[them])
        time.sleep(1.0)
        if not any("Reply to one" in line for line in cp.chat.read().received):
            errors.append("the directed reply did not arrive")
    hp.chat.close(); cp.chat.close()
    # each side's list of the other players: the one other ruler, and the window left closed as it was
    listed = (hp.chat.players(), cp.chat.players())
    if len(listed[0]) != 1 or len(listed[1]) != 1 or listed[0] == listed[1] or hp.chat.is_open() or cp.chat.is_open():
        errors.append(f"the players as the chat lists them: host {listed[0]}, client {listed[1]}")
    lap("chat in both directions, and who the other players are")
    # the game's profile, as a player looks it up in the Game menu: a saved turn-based game says so on both sides
    from civ2bot.lobby import MoveOrder
    profiles = (hp.lobby.game_profile(), cp.lobby.game_profile())
    if any(pr.move_order is not MoveOrder.TURN_BASED for pr in profiles) or hp.dialog() or cp.dialog():
        errors.append(f"the game profile: {[pr.lines for pr in profiles]}")
    lap(f"the game profile on both sides: {profiles[0].move_order}")
    # THREADS reaches below the wait loop: the host's game thread shows the frames that called it (the turn loop's,
    # 0x48A000-0x48AFFF, while the host waits on its own move) - what tells a stalled host's nested wait (findings: a
    # host that would not end its turn)
    # (a few samples: the game's own delay - an animation's pause - sleeps outside the wait loop, delay_pump)
    game_thread = ""
    for _ in range(10):
        game_thread = next((r for r in host.client.threads() if "civ2.exe+1bbb9" in r), "")
        if game_thread:
            break
        time.sleep(0.2)
    callers = [f for f in game_thread.split(";", 1)[-1].split() if f.startswith("civ2.exe+")
               and not 0x1bb000 <= int(f.split("+")[1], 16) < 0x1bd000]
    if len(callers) < 3:
        errors.append(f"THREADS does not reach the game thread's callers below the wait loop: {game_thread!r}")
    lap(f"the host's game thread to {len(callers)} callers of the wait loop")

    if args.slow:
        errors += slow_network_check(hp, cp, args.slow)
        lap(f"the two sides agree with {args.slow} ms of network delay")
    if args.slow_client:
        errors += slow_network_check(hp, cp, args.slow_client, client_only=True)
        lap(f"the two sides agree with the client alone {args.slow_client} ms slow")

    # Saving and loading in a network game are the referee's. A player's connection is refused them; the referee's
    # is not. The game itself greys out Load Game in a network game, so Save Game is what there is to try.
    from civ2bot import Civ2Error
    from civ2bot.client import Civ2Client
    try:
        hp.save_game("lanlock.sav")
        errors.append("a player's connection was allowed to save in a network game")
    except Civ2Error as e:
        if "referee" not in str(e):
            errors.append(f"saving was refused for the wrong reason: {e}")
    umpire = Player(Civ2Client("127.0.0.1", HOST[1], token=REFEREE_TOKEN))
    umpire.save_game("lanlock.sav")
    lap("saving is the referee's alone")
    errors += lost_seat_check(hp, client)
    lap("a seat lost and joined to the game again")
    errors += retire_check(hp, client)
    lap("a seat retired")
    host.close(); client.close()
    if errors:
        print("LAN test FAILED:\n  " + "\n  ".join(errors))
        return 1
    lap("LAN test OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
