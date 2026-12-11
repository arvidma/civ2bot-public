"""The client against a stand-in bot server on a local socket: what it does when replies are late or never come."""
import socket
import threading
import time
import unittest

from civ2bot.logs import ApiTopic, Level, Memory, captured
from civ2bot.client import Civ2Client, Civ2Error, CivScore, ScoreBoard, ScoreRefused
from civ2bot.units import drag_how


class StandIn:
    """Accepts connections and answers each line with `answer(line, connection)`."""

    def __init__(self, answer):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.answer = answer
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._talk, args=(conn,), daemon=True).start()

    def _talk(self, conn):
        try:                                    # the client may reset the connection while a line is read
            with conn, conn.makefile("rb") as lines:
                for line in lines:
                    self.answer(line.decode().strip(), conn)
        except OSError:
            return

    def close(self):
        self.listener.close()


def warnings(logs: Memory) -> list[str]:
    """The texts of the connection's warnings captured."""
    return [r.text for r in logs.records if r.about(ApiTopic.CONNECTION) and r.level >= Level.WARNING]


class SlowRepliesTest(unittest.TestCase):
    def test_a_reply_that_never_comes_is_an_error_and_is_logged(self):
        server = StandIn(lambda line, conn: None)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=0.3, token="")
        self.addCleanup(client.close)
        with captured() as logs, self.assertRaises(Civ2Error):
            client.ping()
        self.assertIn("PING: no reply after", warnings(logs)[0])

    def test_a_reply_that_trickles_in_does_not_escape_the_timeout(self):
        """The socket's own timeout counts from the last byte; the client's counts from the start of the line."""
        def trickle(line, conn):
            for part in (b"OK civ2", b"bot 1.0", b" pid=1", b"\n"):
                time.sleep(0.15)
                conn.sendall(part)

        server = StandIn(trickle)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=0.3, token="")
        self.addCleanup(client.close)
        with captured() as logs, self.assertRaises(Civ2Error):
            client.ping()
        self.assertIn("PING: no reply after 0.3 s", warnings(logs)[0])

    def test_a_slow_reply_is_logged(self):
        def slow(line, conn):
            time.sleep(0.2)
            conn.sendall(b"OK civ2bot 1.0\n")

        server = StandIn(slow)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=0.3, token="")
        self.addCleanup(client.close)
        with captured() as logs:
            self.assertEqual(client.ping(), "civ2bot 1.0")
        self.assertIn("PING: the reply took", warnings(logs)[0])

    def test_replies_split_and_joined_arrive_line_by_line(self):
        def two_at_once(line, conn):
            if line == "PING":
                conn.sendall(b"OK first\nOK sec")
                time.sleep(0.05)
                conn.sendall(b"ond\n")

        server = StandIn(two_at_once)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=1.0, token="")
        self.addCleanup(client.close)
        self.assertEqual(client.ping(), "first")
        self.assertEqual(client._readline(), b"OK second\n")



class ScoreTest(unittest.TestCase):
    """SCORE, the referee's reading of every civilization's score (botserver.c)."""

    def serve(self, answer: str) -> Civ2Client:
        def reply(line, conn):
            conn.sendall((("OK civ2bot 1.4 pid=1" if line == "PING" else answer) + "\n").encode())
        server = StandIn(reply)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=1, token="")
        self.addCleanup(client.close)
        return client

    def test_the_reply_is_read_civilization_by_civilization(self):
        board = self.serve("OK 405 0 2 1,835,585,200,0,100,0,-50,0,0 3,242,200,40,5,100,-20,-50,0,1").score()
        self.assertEqual(board, ScoreBoard(405, False, (
            CivScore(1, 835, 585, 200, 0, 100, 0, -50, 0, False), CivScore(3, 242, 200, 40, 5, 100, -20, -50, 0, True))))

    def test_the_cities_each_civilization_holds_come_from_a_1_5_server(self):
        board = self.serve("OK 405 0 2 1,835,585,200,0,100,0,-50,0,0,31 3,242,200,40,5,100,-20,-50,0,1,9").score()
        self.assertEqual([s.cities for s in board.scores], [31, 9])
        self.assertEqual(board.scores[0], CivScore(1, 835, 585, 200, 0, 100, 0, -50, 0, False, 31))

    def test_a_bot_is_refused_with_a_type_of_its_own(self):
        with self.assertRaises(ScoreRefused):
            self.serve("ERR the score of other peoples is not shown to a player: the referee's only").score()


class MapWindowTest(unittest.TestCase):
    """MAPXY when the map window is missing for a moment (the bulk matches' "no map window")."""

    def serve(self, missing: int) -> Civ2Client:
        asked = []

        def reply(line, conn):
            if line == "PING":
                text = "OK civ2bot 1.4 pid=1"
            elif line.startswith("MAPXY"):
                asked.append(line)
                text = "ERR no map window" if len(asked) <= missing else "OK 1a2b 64 96 64 32 1 640 480"
            else:
                text = "OK 0"
            conn.sendall((text + "\n").encode())
        server = StandIn(reply)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=1, token="")
        self.addCleanup(client.close)
        return client

    def test_a_map_window_back_within_the_wait_is_read(self):
        where = self.serve(missing=3).map_xy(5, 7)
        self.assertEqual((where["hwnd"], where["x"], where["y"], where["visible"]), (0x1a2b, 64, 96, True))

    def test_a_map_window_that_stays_away_is_refused_with_a_type_of_its_own(self):
        from civ2bot import client as module
        client = self.serve(missing=10 ** 6)
        self.addCleanup(setattr, module, "MAP_WAIT", module.MAP_WAIT)
        module.MAP_WAIT = 0.3
        with self.assertRaises(module.NoMapWindow) as refused:
            client.map_xy(5, 7)
        self.assertIn("no map window after", str(refused.exception))


if __name__ == "__main__":
    unittest.main()


class ChangesTest(unittest.TestCase):
    """CHANGES and WAIT (1.1): the count of what a player would notice, and a wait for it to move."""

    def client(self, version: str, answers: dict[str, str]) -> Civ2Client:
        asked: list[str] = []

        def answer(line, conn):
            asked.append(line)
            word = line.split()[0]
            reply = f"OK civ2bot {version} pid=1 clients=2" if word == "PING" else answers.get(word, "ERR unknown")
            conn.sendall(reply.encode() + b"\n")

        server = StandIn(answer)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=3, token="")
        self.addCleanup(client.close)
        client.asked = asked  # type: ignore[attr-defined]
        return client

    def test_an_older_shim_is_not_asked(self):
        client = self.client("1.0", {"CHANGES": "OK 5"})
        self.assertIsNone(client.changes())
        self.assertNotIn("CHANGES", client.asked)  # type: ignore[attr-defined]

    def test_the_count_and_a_wait_kept_inside_the_timeout(self):
        client = self.client("1.1", {"CHANGES": "OK 7", "WAIT": "OK 8"})
        self.assertEqual((client.changes(), client.wait_for_change(7, 60)), (7, 8))
        self.assertIn("WAIT 7 1000", client.asked)  # type: ignore[attr-defined]   # a third of the 3 s timeout

    def test_a_game_that_does_not_count_says_none(self):
        client = self.client("1.1", {"CHANGES": "ERR changes are not counted", "WAIT": "ERR changes are not counted"})
        self.assertEqual((client.changes(), client.wait_for_change(0, 1)), (None, None))
        self.assertEqual(client.clients(), 2)


class ClickWaitTest(ChangesTest):
    """CLICK ... <wait ms> (1.3): the reply says whether the game has handled the click, so a city window's
    arrangement is read once instead of polled a second for a tile the game would not give."""

    def test_a_handled_click_says_so_and_asks_the_wait_in_ms(self):
        client = self.client("1.3", {"CLICK": "OK 1"})
        self.assertIs(client.click(0x1a2b, 10, 20, wait=1.0), True)
        self.assertIn("CLICK 1a2b 10 20 1000", client.asked)  # type: ignore[attr-defined]

    def test_a_click_not_handled_in_time_says_false(self):
        client = self.client("1.3", {"CLICK": "OK 0", "DBLCLICK": "OK 0"})
        self.assertIs(client.click(0x1a2b, 10, 20, wait=0.5), False)
        self.assertIs(client.click(0x1a2b, 10, 20, double=True, wait=0.5), False)
        self.assertIn("DBLCLICK 1a2b 10 20 500", client.asked)  # type: ignore[attr-defined]

    def test_without_a_point_or_a_wait_nothing_is_asked_and_an_older_shim_says_nothing(self):
        client = self.client("1.2", {"CLICK": "OK"})
        self.assertIsNone(client.click(0x1a2b, wait=1.0))              # the centre: no wait can be asked
        self.assertIsNone(client.click(0x1a2b, 10, 20))                # no wait asked
        self.assertIsNone(client.click(0x1a2b, 10, 20, wait=1.0))      # an older shim answers a bare OK
        self.assertEqual([a for a in client.asked if a.startswith("CLICK")],  # type: ignore[attr-defined]
                         ["CLICK 1a2b", "CLICK 1a2b 10 20", "CLICK 1a2b 10 20 1000"])


class DragTest(ChangesTest):
    """DRAG: whether the hold was taken, and how the press went (the map's gates, the wait for them, a second
    press) - an older shim says only the first."""

    def test_the_hold_and_the_press_account(self):
        client = self.client("1.4", {"DRAG": "OK 0 gate=2 waited=3000 unread=1 handled=1 again=0"})
        self.assertIs(client.drag(0x1a2b, 1, 2, 3, 4), False)
        self.assertEqual(client.last_drag_how, "gate=2 waited=3000 unread=1 handled=1 again=0")
        self.assertEqual(drag_how(client.last_drag_how),
                         {"gate": 2, "waited": 3000, "unread": 1, "handled": 1, "again": 0})
        self.assertEqual(drag_how("gate=c waited=x"), {"gate": 12})       # the gates in hex; nonsense skipped

    def test_an_older_shim_says_the_hold_only(self):
        client = self.client("1.3", {"DRAG": "OK 1"})
        self.assertIs(client.drag(0x1a2b, 1, 2, 3, 4), True)
        self.assertEqual((client.last_drag_how, drag_how(client.last_drag_how)), ("", {}))


class InputGateTest(ChangesTest):
    """INPUT's seventh field: the map's gates that drop a press or key now (ff: an exe the DLL does not know)."""

    def test_the_gate_is_read_and_an_older_server_says_none(self):
        for reply, gate in (("OK 10064 10064 300c2 0 0 0 2", 2), ("OK 10064 10064 300c2 0 0 0 ff", -1),
                            ("OK 10064 10064 300c2 0 0 0", -1)):
            client = self.client("1.4", {"INPUT": reply})
            state = client.input_state()
            self.assertEqual((state.focus, state.map_gate), (0x300c2, gate))


class GoneWindowTest(unittest.TestCase):
    def test_a_window_gone_since_the_look_is_a_stale_dialog(self):
        """ERR gone: the window left the screen between WINDOWS and the request - not the caller's mistake."""
        from civ2bot.client import StaleDialog
        server = StandIn(lambda line, conn: conn.sendall(
            b"ERR gone: the window is no longer on screen\n" if line.startswith("CLICK") else b"ERR usage: WINTEXT <hwnd hex>\n"))
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=3, token="")
        self.addCleanup(client.close)
        with self.assertRaises(StaleDialog):
            client._request("CLICK 1a2b")
        with self.assertRaises(Civ2Error) as e:
            client._request("WINTEXT zz")
        self.assertNotIsInstance(e.exception, StaleDialog)


class OutOfPhaseTest(unittest.TestCase):
    def test_a_late_reply_is_never_read_as_the_next_ones(self):
        """A game frozen for a while (a starved machine; podman pause): the first command gets no reply, the
        reconnection's AUTH is answered after its timeout - and the next command must not take that late "OK" for
        its own reply (int('') killed a referee, and a bot gave up after twenty errors in a row)."""
        seen = {"connections": 0}

        def answer(line, conn):
            if line.startswith("AUTH"):
                seen["connections"] += 1
                if seen["connections"] == 2:
                    time.sleep(0.5)              # past the client's timeout: the reply arrives late
                conn.sendall(b"OK\n")
            elif line == "PING" and seen["connections"] == 1:
                return                            # the first connection's game is frozen
            elif line == "PING":
                conn.sendall(b"OK civ2bot 1.1 pid=7 clients=1\n")

        server = StandIn(answer)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=0.3, token="secret")
        self.addCleanup(client.close)
        with captured(), self.assertRaises(Civ2Error):
            client.ping()                         # no reply, and the reconnection's AUTH is late
        time.sleep(0.4)                           # the late "OK" has arrived on that connection by now
        self.assertIn("pid=7", client.ping())

    def test_an_exchange_interrupted_by_the_watchdog_is_not_continued(self):
        """The watchdog raises BotStuck in the middle of a wait (heartbeat.py): the reply still comes, and on that
        connection it would answer the next command. b109's host bot, unstuck in a READ, read the game's memory as the
        reply to every command after it until it gave up."""
        from civ2bot.heartbeat import BotStuck

        def answer(line, conn):
            if line.startswith("AUTH"):
                conn.sendall(b"OK\n")
            elif line == "PING":
                time.sleep(0.2)                   # a slow reply, interrupted before it comes
                conn.sendall(b"OK 3f8000\n")
            elif line == "VERSION":
                conn.sendall(b"OK civ2bot 1.1\n")

        server = StandIn(answer)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=2.0, token="secret")
        self.addCleanup(client.close)
        real = client._readline

        def interrupted() -> bytes:
            client._readline = real               # the next one reads as usual
            raise BotStuck("our move has gone 180 s without the game changing")
        client._readline = interrupted            # type: ignore[method-assign]
        with self.assertRaises(BotStuck):
            client._request("PING")
        time.sleep(0.4)                           # the interrupted reply has arrived on the old connection by now
        self.assertEqual(client._request("VERSION"), "civ2bot 1.1")

    def test_rows_left_unread_by_an_interruption_are_never_read_as_the_next_reply(self):
        """The watchdog's BotStuck came after MENU's count was read but before its rows (b1189 / b1195 seat 2 at the
        thaw of a 36-hour pause): the rows stood on the line, and every command after it read the reply before its own
        (the unstick step read "0 1006c P &Game", then twenty errors in a row until the bot gave up)."""
        from civ2bot.heartbeat import BotStuck

        def answer(line, conn):
            if line == "MENU":
                conn.sendall(b"OK 2\n0 1006c P &Game\n1 35801 G Edit Unit\n")
            elif line == "PING":
                conn.sendall(b"OK civ2bot 1.1 pid=7\n")

        server = StandIn(answer)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=2.0)
        self.addCleanup(client.close)
        interrupted = {"done": False}

        def on_call(name):
            if name is None and not interrupted["done"]:
                interrupted["done"] = True        # the call's end is noted, the signal lands: the rows are still due
                raise BotStuck("the call MENU has not come back in 131395 s")
        client.on_call = on_call
        with self.assertRaises(BotStuck):
            client.menu()
        time.sleep(0.1)                           # the rows have arrived on that connection by now
        self.assertIn("pid=7", client.ping())
        self.assertEqual([m["text"] for m in client.menu()], ["&Game", "Edit Unit"])
        with captured():
            self.assertIn("pid=7", client.ping())  # a whole multi-line reply leaves nothing owed

    def test_a_field_is_typed_into_only_where_it_has_the_focus(self):
        """A chat line typed after its field lost the focus went to the map, a letter an order each (b143): typed
        into a field, the line goes there or nowhere; an older bot server, which cannot check, types no line meant
        for a non-modal field at all."""
        asked = []

        def answer(line, conn):
            asked.append(line)
            if line.startswith("AUTH"):
                conn.sendall(b"OK\n")
            elif line == "PING":
                conn.sendall(f"OK civ2bot {version[0]} pid=7 clients=1\n".encode())
            elif line.startswith("TEXTIN 2a"):
                conn.sendall(b"OK\n")
            elif line.startswith("TEXTIN"):
                conn.sendall(b"ERR the field does not have the focus\n")
            else:
                conn.sendall(b"OK\n")

        version = ["1.2"]
        server = StandIn(answer)
        self.addCleanup(server.close)
        client = Civ2Client("127.0.0.1", server.port, timeout=2.0, token="secret")
        self.addCleanup(client.close)
        client.text("Hi", into=0x2A, strict=True)
        self.assertTrue(client.has_focus(0x2A))
        self.assertFalse(client.has_focus(0x2B))
        with self.assertRaises(Civ2Error):
            client.text("Hi", into=0x2B, strict=True)
        self.assertIn("TEXTIN 2a Hi", asked)
        self.assertNotIn("TEXT Hi", asked)
        old = Civ2Client("127.0.0.1", server.port, timeout=2.0, token="secret")
        self.addCleanup(old.close)
        version[0] = "1.1"
        with self.assertRaises(Civ2Error):
            old.text("Hi", into=0x2A, strict=True)       # cannot check: not typed
        old.text("Rome", into=0x2A)                       # a modal dialog's field: typed as before
        self.assertIn("TEXT Rome", asked)
