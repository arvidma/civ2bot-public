import unittest

from civ2bot.plans import Progress
from civ2bot.units import Move, NoPath, StepRefused
from civ2bot.world import Direction, Position


class ProgressEndingsTest(unittest.TestCase):
    """The three endings of an irreversible plan, kept apart (the situations-and-answers contract)."""

    def test_done_stopped_and_interrupted(self) -> None:
        north, east = Move(Direction.N), Move(Direction.E)
        done: Progress[object, Move] = Progress((north, east), None, None, None)
        self.assertEqual((done.done, done.stopped, done.interrupted, done.complete), (True, False, False, True))
        stopped: Progress[object, Move] = Progress((north,), east, str(StepRefused(Direction.E)), None,
                                                   why=StepRefused(Direction.E), remaining=(east,))
        self.assertEqual((stopped.done, stopped.stopped, stopped.interrupted), (False, True, False))
        self.assertIsInstance(stopped.why, StepRefused)
        self.assertEqual(stopped.remaining, (east,))
        self.assertIn("did not happen", stopped.reason or "")
        interrupted: Progress[object, Move] = Progress((), north, "the game is waiting for a decision", None,
                                                       by=object(), remaining=(north, east))
        self.assertEqual((interrupted.done, interrupted.stopped, interrupted.interrupted), (False, False, True))
        self.assertEqual(str(NoPath(Position(3, 5))), "the game found no path there (blocked by another power's unit or impassable land)")


class OutcomeEndingsTest(unittest.TestCase):
    def test_done_stopped_and_interrupted(self) -> None:
        from civ2bot.plans import Outcome
        from civ2bot.city import TileOffset, TileTaken
        done: Outcome[object] = Outcome("before", "after", committed=True)
        self.assertEqual((done.done, done.stopped, done.interrupted), (True, False, False))
        stopped: Outcome[object] = Outcome("before", "before", committed=False, why=TileTaken(TileOffset(1, 1)))
        self.assertEqual((stopped.done, stopped.stopped, stopped.interrupted), (False, True, False))
        self.assertIn("cannot be worked", str(stopped.why))
        interrupted: Outcome[object] = Outcome("before", "before", committed=False, by=object())
        self.assertEqual((interrupted.done, interrupted.stopped, interrupted.interrupted), (False, False, True))


class ParleyPressTest(unittest.TestCase):
    """The negotiation window mints its presses, bound to the reading of the window they came from."""

    def test_the_presses_the_window_offers(self) -> None:
        from civ2bot.diplomacy import Parley, ParleyButton, ParleyPress
        from civ2bot.questions import NotOffered
        talk = Parley("Germans", None, ("Offer received",), "We offer a cease fire.", (), None,
                      ("Accept Offer", "No Thanks", "End Negotiations"))
        self.assertEqual(talk.accept, ParleyPress(ParleyButton.ACCEPT, talk.actions))
        self.assertEqual(str(talk.decline), "No Thanks")
        self.assertIsNone(talk.counter)
        self.assertEqual(talk.end.button, ParleyButton.END)
        with self.assertRaises(NotOffered):
            talk.press(ParleyButton.COUNTER)
        self.assertEqual(talk.press(ParleyButton.ACCEPT), talk.accept)


class KeyLostTest(unittest.TestCase):
    """A move key the game never took is pressed again; one it took - or may still be taking - never (b367)."""

    def _commander(self, rests: bool, idle: int, changed: bool = False, asked: bool = False) -> "object":
        import time
        from types import SimpleNamespace
        from civ2bot.units import Commander
        client = SimpleNamespace(knows_when_it_rests=lambda: rests, idle_ms=lambda: idle)
        player = SimpleNamespace(client=client, dialog=lambda: object() if asked else None)
        c = Commander(player)  # type: ignore[arg-type]
        c._changed = lambda before: changed  # type: ignore[method-assign]
        self.pressed = time.time() - 2.0      # the key went in two seconds ago
        return c

    def test_lost_only_when_the_game_rested_all_along(self) -> None:
        self.assertTrue(self._commander(True, 2100)._key_lost(None, self.pressed))   # type: ignore[attr-defined]
        self.assertFalse(self._commander(True, 600)._key_lost(None, self.pressed))   # type: ignore[attr-defined]
        self.assertFalse(self._commander(True, 2100, changed=True)._key_lost(None, self.pressed))  # type: ignore[attr-defined]
        self.assertFalse(self._commander(True, 2100, asked=True)._key_lost(None, self.pressed))    # type: ignore[attr-defined]
        self.assertFalse(self._commander(False, 99999)._key_lost(None, self.pressed))  # type: ignore[attr-defined]


class MovedOnTest(unittest.TestCase):
    """A step is over when the map shows the unit on another tile - not while its record is off the map or still on
    the old tile with only its moves spent (b383: legal Trireme steps read as refused)."""

    def _moved_on(self, situation: str, raw: "object") -> bool:
        import contextlib
        from types import SimpleNamespace
        from civ2bot.units import Commander
        from civ2bot.world import Position
        player = SimpleNamespace(_raw=SimpleNamespace(snapshot=contextlib.nullcontext), situation=lambda: situation,
                                 active_unit=lambda: raw)
        before = SimpleNamespace(unit=SimpleNamespace(id=7, position=Position(10, 4)))
        return Commander(player)._moved_on(before)  # type: ignore[arg-type]

    def test_shown_only_on_another_tile(self) -> None:
        from types import SimpleNamespace
        self.assertFalse(self._moved_on("unit", SimpleNamespace(index=7, x=10, y=4)))
        self.assertFalse(self._moved_on("unit", SimpleNamespace(index=7, x=-400, y=-400)))
        self.assertTrue(self._moved_on("unit", SimpleNamespace(index=7, x=11, y=5)))
        self.assertTrue(self._moved_on("unit", SimpleNamespace(index=8, x=10, y=4)))
        self.assertTrue(self._moved_on("unit", None))
        self.assertTrue(self._moved_on("dialog", SimpleNamespace(index=7, x=10, y=4)))


class BattleReadTest(unittest.TestCase):
    """An attacker whose record stands off the map is in a battle still under way, not lost (l2d: a Cannon read as
    lost at odds 1.00 three turns running, the same unit attacking again each time)."""

    def _battle(self, records: list[object | None]) -> "object":
        from types import SimpleNamespace
        from civ2bot.units import Commander
        from civ2bot.world import Position
        reads = iter(records)
        current: list[object | None] = [next(reads)]

        def settled(**_: object) -> bool:
            current[0] = next(reads, current[0])
            return True

        def raw_units(owner: int | None = None) -> list[object]:
            return [current[0]] if current[0] is not None else []

        def my_units() -> list[object]:
            r = current[0]
            return [r] if r is not None and r.x >= 0 and r.y >= 0 else []   # type: ignore[attr-defined]
        player = SimpleNamespace(_raw=SimpleNamespace(units=raw_units), client=SimpleNamespace(settled=settled),
                                 view=SimpleNamespace(my_civ=4, my_units=my_units, visible_units=lambda: []))
        before = SimpleNamespace(unit=SimpleNamespace(id=7, position=Position(10, 4), kind=None, damage=0))
        return Commander(player)._battle(before, Position(11, 5), None)  # type: ignore[arg-type]

    def test_off_map_record_waited_for(self) -> None:
        from types import SimpleNamespace
        off = SimpleNamespace(index=7, x=-1000, y=-1000, hp_lost=0)
        back = SimpleNamespace(index=7, x=10, y=4, hp_lost=3)
        fight = self._battle([off, off, off, off, back])
        self.assertTrue(fight.attacker_survived)                     # type: ignore[attr-defined]
        self.assertEqual(fight.damage_taken, 3)                      # type: ignore[attr-defined]

    def test_freed_record_is_lost(self) -> None:
        fight = self._battle([None])
        self.assertFalse(fight.attacker_survived)                    # type: ignore[attr-defined]


class RestoreContextTest(unittest.TestCase):
    """A failed undo says what it stood on: the record's citizens against the size, the plan's stop, the city as the
    undo left it, and the units the map shows on a tile the game would not give back (b089's late restores)."""

    def test_context(self) -> None:
        from types import SimpleNamespace
        from civ2bot.city import Arrangement, CityGovernor, NoFreeCitizen, Specialist, TileOffset, TileTaken
        from civ2bot.view import ForeignUnit
        E = Specialist.ENTERTAINER
        governor = CityGovernor.__new__(CityGovernor)
        governor._p = SimpleNamespace(view=SimpleNamespace(                              # type: ignore[attr-defined]
            map_size=lambda: (120, 80),
            visible_units=lambda: [ForeignUnit(1, 43, 3, 2, False, 0, "", False),
                                   ForeignUnit(5, 5, 3, 2, False, 0, "", False)]))
        governor._arrangement = lambda index: (frozenset({TileOffset(-1, 1)}), (E,), b"")  # type: ignore[method-assign]
        before = SimpleNamespace(index=0, x=119, y=45, size=2,
                                 arrangement=Arrangement(frozenset({TileOffset(-1, 1), TileOffset(2, -2)}), ()))
        text = governor._restore_context(before, None, TileTaken(TileOffset(2, -2)))  # type: ignore[arg-type]
        self.assertEqual(text, "size 2, before 2 worked + 0 specialists, now 1 + 1, the plan done, "
                               "foreign units on it [(2, 3)]")
        text = governor._restore_context(before, TileTaken(TileOffset(2, 2)), NoFreeCitizen(TileOffset(2, -2)))  # type: ignore[arg-type]
        self.assertEqual(text, "size 2, before 2 worked + 0 specialists, now 1 + 1, "
                               "the plan (+2,+2) cannot be worked (occupied by another city or an enemy?)")


class SmallCityRestoreTest(unittest.TestCase):
    """A city under size 5 keeps the taxmen it had, but a click makes none (b071-auto-t325's Artaxata at size 4,
    pass 243's lab): the undo of a plan that took one onto the land stands with an entertainer in its place."""

    def _governor(self, size: int, roles: list[object]) -> object:
        from civ2bot.city import CityGovernor, Specialist, SPECIALIST_SIZE

        class Game(CityGovernor):
            def __init__(self) -> None:                                  # no player: the game's rule played here
                self.worked: set[object] = set()
                self.roles = roles

            def _window(self) -> None:                                   # type: ignore[override]
                return None

            def _resource_map(self) -> tuple[int, int, int, int]:
                return (0, 0, 0, 0)

            def _arrangement(self, index: int):                          # type: ignore[no-untyped-def]
                return frozenset(self.worked), tuple(self.roles), b""

            def _click_tile(self, window, o, wait=1.0, area=None):       # type: ignore[no-untyped-def]
                if o in self.worked:
                    self.worked.remove(o)
                    self.roles.append(Specialist.ENTERTAINER)            # released: an entertainer at the end
                elif self.roles:
                    self.roles.pop()                                     # the last specialist goes onto the land
                    self.worked.add(o)
                return True

            def _click_citizen(self, window, index, wait=1.0):           # type: ignore[no-untyped-def]
                i = index - (size - len(self.roles))
                r = self.roles[i]
                self.roles[i] = r.next if size >= SPECIALIST_SIZE else Specialist.ENTERTAINER
                return True
        return Game()

    def test_undo_under_five_and_at_six(self) -> None:
        from civ2bot.city import (Arrangement, SpecialistRefused, Specialist, TileOffset, role_holds, roles_hold,
                                  _arrangement_holds)
        T, E = Specialist.TAXMAN, Specialist.ENTERTAINER
        tiles = frozenset({TileOffset(0, -2), TileOffset(1, 1), TileOffset(2, 0)})
        before = Arrangement(frozenset(), (T, T, E, E))
        for size, after in ((4, (T, E, E, E)), (6, (T, T, E, E))):
            game = self._governor(size, [T, T, E, E])
            self.assertIsNone(game._arrange(0, size, Arrangement(tiles, (T,))))      # type: ignore[attr-defined]
            self.assertEqual(game.roles, [T])                                         # type: ignore[attr-defined]
            stop = game._arrange(0, size, before)                                     # type: ignore[attr-defined]
            self.assertIsNone(stop, f"size {size}: {stop}")
            self.assertEqual(tuple(game.roles), after)                                # type: ignore[attr-defined]
            self.assertEqual(_arrangement_holds(before, Arrangement(frozenset(), after), size), True)
        self.assertTrue(role_holds(T, E, 4) and not role_holds(T, E, 5) and not role_holds(E, T, 4))
        self.assertTrue(roles_hold((T, E), (E, E), 4) and not roles_hold((T, E), (E, E), 5))
        self.assertFalse(roles_hold((E, E), (T, E), 4) or roles_hold((T,), (E, E), 4))
        self.assertFalse(_arrangement_holds(before, Arrangement(frozenset(), (T, T, T, E)), 4))
        self.assertIsInstance(SpecialistRefused(1, T), SpecialistRefused)
