"""A people's names are the game's, not a key: a tribe a player named blank, or after another people, is still told
apart - by the game's own numbers where the reading has them, by the leader or the colour where a row or a title
names it, and never mistaken for another people where nothing tells it."""
from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace

from civ2bot.client import Civ2Error
from civ2bot.decisions import Decision, DecisionKind
from civ2bot.diplomacy import _ROW, _TITLE, ForeignOffice
from civ2bot.rulebook import People, Rulebook
from civ2bot.world import Town

_POOL = 0x1000000
_STRINGS = ("<nil>", "Romans", "Roman", "Caesar", "Vikings", "Viking", "Ragnar", "Egyptians", "Egyptian", "Cleopatra")


class _Memory:
    """The game's memory as the bot server hands it out: the areas a test sets, zeros elsewhere; `refused` areas
    are refused as an older bot server refuses what it does not know."""

    def __init__(self, refused: tuple[int, ...] = ()):
        self.bytes: dict[int, int] = {}
        self.refused = refused

    def put(self, addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self.bytes[addr + i] = b

    def read(self, addr: int, length: int) -> bytes:
        if addr in self.refused:
            raise Civ2Error("READ refused")
        return bytes(self.bytes.get(addr + i, 0) for i in range(length))


def _game(names: bool = True) -> _Memory:
    """Four peoples of the rules' table - Romans 0, Vikings 1, Egyptians 2, a fourth (3) - and three civilizations:
    civ 1 the Egyptians, their tribe named blank; civ 2 people 3, named "Vikings" after the rules' Vikings (not in
    play) with a leader of its own; civ 3 the Romans by the rules' names."""
    m = _Memory(refused=() if names else (0x64BCF8,))
    m.put(0x63E4C8, struct.pack("<I", _POOL))
    m.put(_POOL, b"\0".join(s.encode() for s in _STRINGS) + b"\0")
    entries = {0: (3, 1, 2), 1: (6, 4, 5), 2: (-1285, -1287, -1288), 3: (-1270, -1272, -1273)}
    for k, (leader, plural, adjective) in entries.items():
        m.put(0x6554F8 + k * 0x30 + 0x0A, struct.pack("<hhh", leader, plural, adjective))
    m.put(0x655AE8 + 0x22, bytes([0b1111]))                     # civilizations 0-3 in play
    for civ, leader in ((1, 2), (2, 3), (3, 0)):
        m.put(0x64C6A0 + civ * 0x594 + 6, struct.pack("<h", leader))
    for civ, (leader, tribe, adjective) in ((1, ("Cleopatra", "", "")), (2, ("Ragnar II", "Vikings", "Viking"))):
        base = 0x64BCF8 + civ * 0xF2 + 2
        for k, text in enumerate((leader, tribe, adjective)):
            m.put(base + k * 24, text.encode().ljust(24, b"\0"))
    return m


class RulebookNamesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = Rulebook.read(_game())  # type: ignore[arg-type]
        self.romans, self.vikings, self.egyptians, self.others = self.rules.peoples[:4]

    def test_the_names_a_civilization_was_given_are_read(self) -> None:
        self.assertEqual(self.rules.in_play, frozenset({0, 2, 3}))
        self.assertEqual((self.egyptians.plural, self.egyptians.adjective, self.egyptians.leader), ("", "", "Cleopatra"))
        self.assertEqual((self.others.plural, self.others.adjective, self.others.leader), ("Vikings", "Viking", "Ragnar II"))
        self.assertEqual((self.vikings.plural, self.vikings.leader), ("Vikings", "Ragnar"))
        self.assertIs(self.rules.people(2), self.egyptians)       # in play, blank or not
        self.assertIsNone(self.rules.people(30))

    def test_an_older_bot_server_leaves_the_rules_names(self) -> None:
        rules = Rulebook.read(_game(names=False))  # type: ignore[arg-type]
        self.assertEqual(rules.peoples[3].plural, "")
        self.assertEqual(rules.in_play, frozenset({0, 2, 3}))

    def test_a_blank_word_names_no_people(self) -> None:
        self.assertIsNone(self.rules.people_named(""))
        self.assertIsNone(self.rules.people_named("  "))
        self.assertEqual(self.rules.people_shown("").id, -1)    # unknown: no power's people

    def test_a_name_two_peoples_bear_means_the_one_in_play(self) -> None:
        self.assertIs(self.rules.people_named("Vikings"), self.others)
        self.assertIs(self.rules.people_named("Viking"), self.others)
        self.assertIs(self.rules.people_named("Ragnar"), self.vikings)            # the rules' leader, not in play
        self.assertIs(self.rules.people_led_in("Chieftain Ragnar II"), self.others)
        self.assertIs(self.rules.people_named("Romans"), self.romans)

    def test_told_apart_by_the_leader(self) -> None:
        self.assertIs(self.rules.people_told("", "Queen Cleopatra"), self.egyptians)
        self.assertIs(self.rules.people_told(""), self.egyptians)                 # the one people named blank
        self.assertIs(self.rules.people_told("Vikings", "King Ragnar"), self.vikings)
        self.assertIs(self.rules.people_told("Vikings", "King Ragnar II"), self.others)
        self.assertIs(self.rules.people_told("Vikings", "", among=[self.others, self.romans]), self.others)

    def test_two_in_play_alike_name_none(self) -> None:
        twins = Rulebook((), (), (), (People(0, "Vikings", "Viking", "Ragnar"), People(1, "Vikings", "Viking", "Olaf"),
                                      People(2, "", "", "Ramesses"), People(3, "", "", "Cleopatra")),
                         10, in_play=frozenset({0, 1, 2, 3}))
        self.assertIsNone(twins.people_named("Vikings"))
        self.assertIsNone(twins.people_told("Vikings"))
        self.assertIsNone(twins.people_told(""))
        self.assertEqual(twins.people_told("Vikings", "King Olaf").id, 1)
        self.assertEqual(twins.people_told("", "Queen Cleopatra").id, 3)
        self.assertEqual(twins.people_shown("Vikings").id, -1)
        from civ2bot.advisors import parse_traders
        rows = ["Thebes(, 5) Demands Cloth", "Pi-Ramesses(, 3) Supplies Cloth", "Rome(Roman, 6) Demands Cloth"]
        self.assertEqual([t.people.id if t.people else None for t in parse_traders(rows, twins)], [-1, -1, -1])

    def test_a_commodity_trader_of_a_blank_tribe(self) -> None:
        from civ2bot.advisors import parse_traders
        rows = ["Thebes(, 5) Demands Cloth", "Hafrsfjord(Viking, 3) Supplies Cloth", "Antium(4) Supplies Cloth"]
        traders = parse_traders(rows, self.rules)
        self.assertEqual([t.city.name for t in traders], ["Thebes", "Hafrsfjord", "Antium"])
        self.assertIs(traders[0].people, self.egyptians)          # the one people in play named blank
        self.assertIs(traders[1].people, self.others)             # the Vikings in play, not the rules'
        self.assertIsNone(traders[2].people)                      # ours

    def test_the_chat_s_send_box_of_a_blank_tribe_is_its_people(self) -> None:
        """The chat window's rows as the game lays them out (lan_test: the Mute box (38, 108, 35, 26) unlabelled, the
        Send box (73, 108, 340, 26) with the adjective): a tribe named blank leaves both boxes unlabelled, and its row
        is still the one people in play so named - never dropped, never an unknown."""
        from civ2bot.chat import Herald
        from civ2bot.player import Control
        controls = [Control("", (11, 10, 27, 27)), Control("Remain Anonymous", (15, 48, 265, 26)),
                    Control("Broadcast to All", (545, 48, 265, 26)),
                    Control("", (38, 108, 35, 26)), Control("", (73, 108, 340, 26)),
                    Control("", (38, 134, 35, 26)), Control("Viking", (73, 134, 340, 26)),
                    Control("Send", (732, 192, 79, 39)), Control("End Chat", (9, 522, 807, 31))]
        player = SimpleNamespace(rulebook=self.rules, view=SimpleNamespace(me=lambda: SimpleNamespace(leader=0)))
        mute, send = Herald(player)._people(SimpleNamespace(controls=controls))  # type: ignore[arg-type]
        self.assertEqual(list(send), [self.egyptians, self.others])
        self.assertEqual(send[self.egyptians].rect, (73, 108, 340, 26))
        self.assertEqual(mute[self.egyptians].rect, (38, 108, 35, 26))
        self.assertEqual(mute[self.others].rect, (38, 134, 35, 26))

    def test_a_civilization_new_to_the_game_has_the_rulebook_read_anew(self) -> None:
        """A people that comes into play after the rulebook was read (a civil war's civilization) is read with the
        names the game gives it - once for each new set of peoples, not on every survey."""
        from civ2bot.player import Player
        memory = _game()
        p = Player.__new__(Player)
        p.client, p._rulebook, p._played_reread = memory, None, frozenset()  # type: ignore[assignment]
        first = p.rulebook
        self.assertIs(p.rulebook_with([2, 3, 0]), first)                     # nothing new: the same reading
        self.assertEqual(first.peoples[1].plural, "Vikings")
        memory.put(0x655AE8 + 0x22, bytes([0b11111]))                         # civilization 4 the rules' Vikings,
        memory.put(0x64C6A0 + 4 * 0x594 + 6, struct.pack("<h", 1))            # their tribe named "Danes"
        memory.put(0x6554F8 + 1 * 0x30 + 0x0A, struct.pack("<hhh", -1300, -1301, -1302))
        for k, text in enumerate(("Harald", "Danes", "Danish")):
            memory.put(0x64BCF8 + 4 * 0xF2 + 2 + k * 24, text.encode().ljust(24, b"\0"))
        again = p.rulebook_with([2, 3, 0, 1])
        self.assertIsNot(again, first)
        self.assertEqual(again.in_play, frozenset({0, 1, 2, 3}))
        self.assertIs(again.people_named("Danes"), again.peoples[1])
        self.assertIs(p.rulebook_with([2, 3, 0, 1]), again)                  # read once for the set


class ScreenTextTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = Rulebook.read(_game())  # type: ignore[arg-type]
        self.romans, self.vikings, self.egyptians, self.others = self.rules.peoples[:4]

    def test_the_foreign_ministers_row_of_a_blank_tribe(self) -> None:
        m = _ROW.match("King Cleopatra of the  (Enthusiastic, Peace, No Embassy)")
        assert m is not None
        self.assertEqual((m["leader"], m["people"], m["attitude"], m["treaty"]), ("King Cleopatra", "", "Enthusiastic", "Peace"))
        title = _TITLE.match("Icy  Emissary")
        assert title is not None
        self.assertEqual((title["mood"], title["people"]), ("Icy", ""))

    def _office(self) -> ForeignOffice:
        powers = (SimpleNamespace(civ=1, people=self.egyptians), SimpleNamespace(civ=2, people=self.others),
                  SimpleNamespace(civ=3, people=self.romans))
        world = SimpleNamespace(survey=lambda with_map=False: SimpleNamespace(powers=powers))
        return ForeignOffice(SimpleNamespace(rulebook=self.rules, world=world, town_lookup=lambda: Town))  # type: ignore[arg-type]

    def test_the_foreign_minister_tells_the_rows_apart(self) -> None:
        d = SimpleNamespace(options=["King Cleopatra of the  (Enthusiastic, Peace, No Embassy)",
                                     "Chieftain Ragnar II of the Vikings (Icy, War, 20 Gold)",
                                     "Consul Caesar of the Romans (Cordial, Peace, No Embassy)"], text=[])
        office = self._office()
        affairs = office._affairs(d)  # type: ignore[arg-type]
        self.assertEqual([(r.people, r.civ) for r in affairs.relations],
                         [(self.egyptians, 1), (self.others, 2), (self.romans, 3)])
        self.assertEqual(office._row(d, self.egyptians), 0)  # type: ignore[arg-type]
        self.assertEqual(office._row(d, self.others), 1)  # type: ignore[arg-type]

    def test_the_intelligence_report_is_of_the_people_asked(self) -> None:
        r = self._office()._report(["FOREIGN MINISTER - Intelligence Report", "Queen Cleopatra of the  (Enthusiastic, Peace)",
                                    "Rational Civilized Perfectionist ", "At WAR with Chieftain Ragnar II of the Vikings"],
                                   self.egyptians)
        self.assertIs(r.people, self.egyptians)
        self.assertEqual([t.people for t in r.foreign_relations], [self.others])

    def test_a_placeholder_the_game_marked_with_its_people(self) -> None:
        """The bot server marks a %STRING slot the game filled with a people's own name (dlgparams.c: "PEOPLE0", the
        leader id): a blank tribe and a tribe named like another are told apart by it; unmarked, the word."""
        from civ2bot.events import CityInvestigated, parse_event
        from civ2bot.proposals import parse_proposal
        looked = parse_event("ENEMYINVESTIGATE", {"STRING0": "", "PEOPLE0": 2, "STRING1": "Thebes"}, rules=self.rules)
        assert isinstance(looked, CityInvestigated), looked
        self.assertIs(looked.by, self.egyptians)
        self.assertIsNone(parse_event("ENEMYINVESTIGATE", {"STRING0": "", "STRING1": "Thebes"},
                                      rules=self.rules))                  # a blank word alone names no people
        named = parse_event("ENEMYINVESTIGATE", {"STRING0": "Vikings", "PEOPLE0": 1, "STRING1": "Thebes"}, rules=self.rules)
        assert isinstance(named, CityInvestigated), named
        self.assertIs(named.by, self.vikings)                             # the rules' Vikings, not the civ named so
        self.assertIs(self.rules.people_in_slot({"STRING0": "Vikings", "PEOPLE0": 1}, "STRING0"), self.vikings)
        self.assertIs(self.rules.people_in_slot({"STRING0": "Vikings"}, "STRING0"), self.others)   # the one in play
        self.assertIsNone(self.rules.people_in_slot({"STRING0": ""}, "STRING0"))
        # a network notice whose packet carries no people: marked unknown, read from an unambiguous word alone
        self.assertIs(self.rules.people_in_slot({"STRING0": self.romans.plural, "PEOPLE0": "?"}, "STRING0"), self.romans)
        self.assertIsNone(self.rules.people_in_slot({"STRING0": "", "PEOPLE0": "?"}, "STRING0"))
        self.assertIsNotNone(parse_proposal)

    def test_a_speaker_named_blank(self) -> None:
        def asked(title: str) -> Decision:
            return Decision(DecisionKind.CHOICE, "X", title, (), (), None, ("OK",), {}, None, {}, rules=self.rules)
        self.assertIs(asked("Icy  Emissary").speaker, self.egyptians)
        self.assertIs(asked("Queen Cleopatra of the  (Icy)").speaker, self.egyptians)
        self.assertIs(asked("Chieftain Ragnar II of the Vikings (Icy)").speaker, self.others)
        self.assertIs(asked("Icy Viking Emissary").speaker, self.others)        # the one in play


if __name__ == "__main__":
    unittest.main()
