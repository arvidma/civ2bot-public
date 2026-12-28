"""Unit tests for the pure logic – plans, parsing of screen text, geometry. Requires no game.

    tools/unit.py
"""
from __future__ import annotations

import unittest

from civ2bot.world import Town

from civ2bot.dev.rules_fixture import T, U
from dataclasses import replace

from civ2bot.advisors import _rows
from civ2bot import civilopedia
from civ2bot.city import (Arrangement, CITY_GLOBALS_SIZE, Citizen, CityDetail, CityTile, CityTotals, Mood,
                          Specialist, Step, TileOffset, parse_happiness)
from civ2bot.diplomacy import _ROW, _TITLE, Attitude, Audience, ForeignOffice
from civ2bot.plans import PlanRejected
from civ2bot.realm import Budget, Rates, RatesPlan
from civ2bot.rulebook import Ability, People, Domain, UnitType
from civ2bot.units import ActiveUnit, Commander, Order, UnitAction, UnitPlan
from civ2bot.world import (Direction, Government, Improvement, MapTile, Position, Terrain, Treaty, Unit, UnitOrders,
                           WorldMap, decode_improvements)


def city(size: int = 3, worked=(TileOffset(1, 1), TileOffset(-1, -1)), specialists=(Specialist.ENTERTAINER,),
         unexplored=(TileOffset(2, 2),)) -> CityDetail:
    offsets = [TileOffset(dx, dy) for dx in range(-3, 4) for dy in range(-3, 4)
               if (dx + dy) % 2 == 0 and abs(dx) + abs(dy) <= 4 and (abs(dx), abs(dy)) != (3, 3)]
    tiles = tuple(CityTile(o, 10 + o.dx, 10 + o.dy, None if o in unexplored else Terrain.PLAINS, False, frozenset(),
                           o.is_center or o in worked) for o in offsets)
    citizens = tuple(Citizen(i, Mood.CONTENT, None) for i in range(len(worked))) + \
        tuple(Citizen(len(worked) + i, None, s) for i, s in enumerate(specialists))
    return CityDetail("Test", 0, 10, 10, size, tiles, citizens, CityTotals(), 1)


class CityPlanTest(unittest.TestCase):
    def test_move_keeps_specialists(self):
        plan = city().plan().move(TileOffset(1, 1), TileOffset(1, -1))
        self.assertEqual(plan.problems, ())
        self.assertEqual(plan.target, Arrangement(frozenset({TileOffset(-1, -1), TileOffset(1, -1)}),
                                                  (Specialist.ENTERTAINER,)))

    def test_work_needs_a_free_citizen(self):
        plan = city(specialists=()).plan().work(TileOffset(1, -1))
        self.assertIn("no free citizen", plan.problems[0])

    def test_rejects_center_unexplored_and_double_work(self):
        self.assertTrue(city().plan().release(TileOffset(0, 0)).problems)
        self.assertIn("unexplored", city().plan().work(TileOffset(2, 2)).problems[0])
        self.assertIn("already worked", city().plan().work(TileOffset(1, 1)).problems[0])
        self.assertIn("nobody works", city().plan().release(TileOffset(1, -1)).problems[0])

    def test_scientists_need_size_five(self):
        self.assertTrue(city(size=3).plan().assign(0, Specialist.SCIENTIST).problems)
        self.assertEqual(city(size=5).plan().assign(0, Specialist.SCIENTIST).problems, ())
        self.assertTrue(city(size=5).plan().assign(4, Specialist.SCIENTIST).problems)

    def test_release_then_assign_the_new_specialist(self):
        plan = city(size=6).plan().release(TileOffset(1, 1)).assign(1, Specialist.TAXMAN)
        self.assertEqual(plan.problems, ())
        self.assertEqual(plan.target.specialists, (Specialist.ENTERTAINER, Specialist.TAXMAN))


class RatesTest(unittest.TestCase):
    def test_problems(self):
        self.assertEqual(Rates(30, 50, 20).problems(70), ())
        self.assertTrue(Rates(30, 50, 30).problems())
        self.assertTrue(Rates(35, 45, 20).problems())
        self.assertTrue(Rates(80, 10, 10).problems(70))
        self.assertTrue(Rates(110, -10, 0).problems())

    def test_plan_uses_government_maximum(self):
        budget = Budget(Rates(30, 50, 20), 60, Government.DESPOTISM, 10, 5, 12)
        self.assertEqual(budget.net, 5)
        self.assertTrue(RatesPlan(budget).set(70, 30, 0).problems)
        self.assertEqual(RatesPlan(budget).set(60, 40, 0).problems, ())


class UnitPlanTest(unittest.TestCase):
    unit = Unit(7, U("Settlers"), Position(10, 10), False, 0, UnitOrders.NONE, Position(10, 10), "Rome")

    def test_first_order_is_checked_against_the_menu(self):
        active = ActiveUnit(self.unit, (Order("Fortify", "f"), Order("Go To", "g")), 1)
        self.assertEqual(UnitPlan(active).order("Fortify").problems, ())
        self.assertTrue(UnitPlan(active).order("Build New City").problems)
        self.assertEqual(UnitPlan(active).move(Direction.N).order("Build New City").problems, ())   # unknown until there

    def test_a_plan_is_made_for_the_unit_the_caller_was_handed(self):
        """The game can move on to the next unit while the bot is deciding. A plan made for whoever is active now
        would give the wrong unit the wrong order; made for the unit passed in, commit says the state has changed."""
        active = ActiveUnit(self.unit, (Order("Fortify", "f"),), 1)
        self.assertIs(Commander(None).plan(active).active, active)

    def test_a_go_to_to_the_units_own_tile_is_refused(self):
        active = ActiveUnit(self.unit, (Order("Go To", "g"),), 1)
        self.assertTrue(UnitPlan(active).go_to(Position(10, 10)).problems)
        self.assertEqual(UnitPlan(active).go_to(Position(12, 10)).problems, ())

    def test_arriving_while_the_order_is_on_its_way_is_not_an_error(self):
        """Two different things look alike. A Go To to where the unit stood when the plan was made is a plan that
        was wrong when it was made, and is refused. A unit that walks there while the order is being sent has
        simply arrived, and commit counts that step as done - which is what it is."""
        away = ActiveUnit(self.unit, (Order("Go To", "g"),), 1)
        self.assertTrue(UnitPlan(away).go_to(Position(10, 10)).problems)          # planned from where it stands
        arrived = replace(self.unit, position=Position(12, 10))
        plan = UnitPlan(ActiveUnit(self.unit, (Order("Go To", "g"),), 1)).go_to(Position(12, 10))
        self.assertEqual(plan.problems, ())                                       # the plan itself is sound
        self.assertEqual(arrived.position, plan.steps[0].destination)             # ... and the unit is now there

    def test_rows_in_the_games_lists(self):
        vet = Unit(3, U("Howitzer"), Position(1, 1), True, 0, UnitOrders.SLEEPING, Position(3, 3), "Sidon")
        self.assertTrue(Commander._row_matches("Persian Veteran Howitzer (Sidon)", vet))
        self.assertFalse(Commander._row_matches("Persian Veteran Howitzer (Tarsus)", vet))
        caravan = Unit(4, U("Caravan"), Position(1, 1), False, 0, UnitOrders.NONE, Position(5, 5), "Salamanca")
        self.assertTrue(Commander._row_matches("Spanish Caravan (Salamanca, Wine)", caravan))
        homeless = Unit(5, U("Cruiser"), Position(1, 1), False, 0, UnitOrders.NONE, None)
        self.assertTrue(Commander._row_matches("Spanish Cruiser (NONE)", homeless))
        self.assertFalse(Commander._row_matches("Spanish AEGIS Cruiser (NONE)", homeless))

    def test_the_row_picked_is_the_unit(self):
        """Its own row at its place; the one row that names it elsewhere; by its type where its home city reads
        otherwise (b379 #141); none where two rows of its type stand elsewhere."""
        rifle = Unit(141, U("Riflemen"), Position(1, 1), False, 0, UnitOrders.NONE, None)
        rows = ("Roman Riflemen (Seleucia)", "Roman Engineers (Caesarea)")
        self.assertEqual(Commander._pick_row(rows, 0, rifle), 0)
        self.assertEqual(Commander._pick_row(rows, 1, rifle), 0)
        homed = replace(rifle, home_city=Position(3, 3), home_city_name="Caesarea")
        self.assertEqual(Commander._pick_row(("Roman Riflemen (Rome)", "Roman Riflemen (Caesarea)"), 0, homed), 1)
        two = ("Roman Engineers (Rome)", "Roman Riflemen (Rome)", "Roman Riflemen (Antium)")
        self.assertIsNone(Commander._pick_row(two, 0, rifle))
        self.assertEqual(Commander._pick_row(two, 2, rifle), 2)


class GoToDragViewTest(unittest.TestCase):
    """A dragged Go To brings unit and target into the view together - and looks again once the map stands."""

    def test_halfway_goes_round_the_shorter_way_across_the_seam(self):
        from civ2bot.units import _midway
        self.assertEqual(_midway(Position(91, 57), Position(75, 57), 200, True), Position(83, 57))
        self.assertEqual(_midway(Position(2, 10), Position(196, 12), 200, True), Position(199, 11))
        self.assertEqual(_midway(Position(2, 10), Position(196, 12), 200, False), Position(99, 11))

    def test_a_view_the_game_moved_after_it_was_seen_is_made_again(self):
        """b381's second seat: both tiles seen, then the game centred the view on the unit it activated, and the
        drag went with the target eight tiles off the window's edge - refused, as 338 others."""
        from types import SimpleNamespace
        from fractions import Fraction
        from civ2bot.units import GoTo
        here, there = Position(91, 57), Position(75, 57)
        view = {"good": True, "stills": 0}
        centred: list[tuple[int, int]] = []
        dragged: list[tuple[int, int, int, int]] = []

        def map_xy(x, y):
            off = not view["good"] and (x, y) == (there.x, there.y)
            return {"hwnd": 1, "x": 7136 if off else 512, "y": 466, "w": 72, "h": 36, "visible": not off,
                    "view_w": 996, "view_h": 868}

        def map_still(x, y):
            view["stills"] += 1
            if view["stills"] == 1:
                view["good"] = False                       # the game's own centring on the unit, after the look

        def center_on(x, y, *a, **k):
            centred.append((x, y))
            view["good"] = True

        def drag_tile(*xy):
            dragged.append(xy)
            return True
        game = SimpleNamespace(flat_world=False)
        p = SimpleNamespace(client=SimpleNamespace(map_xy=map_xy, settled=lambda **k: True, idle_ms=lambda: 500, last_drag_how="", input_state=lambda: SimpleNamespace(map_gate=-1)),
                            _map_still=map_still, center_on=center_on, window=lambda name: None,
                            drag_tile=drag_tile, can=lambda line: False, zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w,
                            view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                 _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=0, active_unit=-1))))
        unit = replace(UnitPlanTest.unit, position=here)
        why = Commander(p)._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)), GoTo(there))
        self.assertIsNone(why)
        self.assertEqual(centred, [(83, 57)])
        self.assertEqual(dragged, [(91, 57, 75, 57)])


    def test_the_target_must_fit_round_the_unit_itself(self):
        """b381's second seat at t442: tiles 96 px wide, the target sixteen columns (eight tiles) off a view 996 px
        wide - shown halfway, gone once the game centred on the unit. 48 px wide it fits round the unit."""
        from civ2bot.units import _fits_round
        here, there = Position(76, 70), Position(60, 70)
        m = {"hwnd": 1, "x": 584, "y": 514, "w": 96, "h": 48, "visible": True, "view_w": 996, "view_h": 868}
        self.assertFalse(_fits_round(m, here, there, 200, True))   # type: ignore[arg-type]
        self.assertTrue(_fits_round(dict(m, w=48, h=24), here, there, 200, True))   # type: ignore[arg-type]
        self.assertTrue(_fits_round(dict(m, w=48, h=24), Position(2, 70), Position(186, 70), 200, True))  # round the seam
        self.assertTrue(_fits_round({"hwnd": 1, "x": 0, "y": 0, "w": 96, "h": 48, "visible": True}, here, there, 200, True))

    def test_the_view_zooms_out_in_one_go_and_stays_out(self):
        """Each step waited for and every one given back after the drag made a Go To 30 tiles long take 4 s (h34g's 94
        cities: a third of their time on the view). The view goes out to the widest tile at which the target fits
        round the unit, at once, and stays there; the next Go To as far needs no zoom."""
        from types import SimpleNamespace
        from fractions import Fraction
        from civ2bot.units import GoTo
        here, there = Position(76, 70), Position(60, 70)
        scale = {"w": 96}
        zooms: list[int] = []

        def map_xy(x, y):
            w = scale["w"]
            return {"hwnd": 1, "x": 498, "y": 434, "w": w, "h": w // 2, "visible": True, "view_w": 996, "view_h": 868}

        def zoom_to(w, x, y):
            zooms.append(w)
            steps, scale["w"] = (scale["w"] - w) // 8, w
            return steps
        game = SimpleNamespace(flat_world=False)
        p = SimpleNamespace(client=SimpleNamespace(map_xy=map_xy, settled=lambda **k: True, idle_ms=lambda: 500, last_drag_how="", input_state=lambda: SimpleNamespace(map_gate=-1)),
                            _map_still=lambda x, y: None, window=lambda name: None,
                            center_on=lambda *a, **k: None, drag_tile=lambda *xy: scale["w"] <= 48,
                            can=lambda line: True, _zoom=lambda *a: self.fail("a step at a time"), zoom_to=zoom_to, calm_tile_width=lambda seen, w: w,
                            view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                 _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=0, active_unit=-1))))
        unit = replace(UnitPlanTest.unit, position=here)
        commander = Commander(p)
        for _ in range(2):
            why = commander._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)), GoTo(there))
            self.assertIsNone(why)
            self.assertTrue(commander._drag_held)                 # dragged at 48 px, the target round the unit
        self.assertEqual(zooms, [48])                              # once, and not given back
        self.assertEqual(scale["w"], 48)

    def test_a_map_left_in_view_pieces_is_brought_back_to_move_pieces(self):
        """A simultaneous game's map can stand in View Pieces with our unit up (VM2's S9: "Go To refused: map in View
        Pieces"): View → Move Pieces, as a player does, and the drag then - but only for the same unit up."""
        from types import SimpleNamespace
        from fractions import Fraction
        from unittest import mock
        from civ2bot import units as units_module
        from civ2bot.units import GoTo
        here, there = Position(76, 70), Position(78, 70)
        unit = replace(UnitPlanTest.unit, position=here)
        for up_after, refused in ((unit.id, False), (unit.id + 1, True)):
            panel = {"viewing": True}
            raw = SimpleNamespace(multi_type=1, active_unit=unit.id)
            dragged: list[tuple[int, ...]] = []

            def resume() -> None:
                panel["viewing"], raw.active_unit = False, up_after
            m = {"hwnd": 1, "x": 498, "y": 434, "w": 64, "h": 32, "visible": True, "view_w": 996, "view_h": 868}
            client = SimpleNamespace(map_xy=lambda x, y: m, idle_ms=lambda: 120, last_drag_how="",
                                     input_state=lambda: SimpleNamespace(map_gate=-1), settled=lambda **k: True)
            game = SimpleNamespace(flat_world=False)
            p = SimpleNamespace(client=client, _map_still=lambda x, y: None, center_on=lambda *a, **k: None,
                                window=lambda name: SimpleNamespace(texts=[{"text": "Viewing Pieces"}])
                                if name == "status" and panel["viewing"] else None,
                                drag_tile=lambda *xy: dragged.append(xy) or True,
                                can=lambda line: line == units_module.Line.MOVE_PIECES and panel["viewing"],
                                zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w, turn=SimpleNamespace(resume_moving=resume),
                                view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                     _raw=SimpleNamespace(game=lambda: raw)))
            with mock.patch.object(units_module, "VIEWING_WAIT", 0.05):
                why = Commander(p)._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)),
                                          GoTo(there))
            self.assertFalse(panel["viewing"])
            self.assertEqual(why is not None, refused)
            self.assertEqual(dragged, [] if refused else [(76, 70, 78, 70)])

    def test_the_drag_waits_for_the_game_to_rest(self):
        """b596: a fifth of the drags missed their hold 0.34-0.45 s after a Go To was taken - the unit before still
        walking in the game's own time. The press waits for the game to rest (DRAG_REST_WAIT in a game of one seat,
        KEY_REST_WAIT in a network game, which never rests for long)."""
        from types import SimpleNamespace
        from fractions import Fraction
        from civ2bot.units import GoTo, DRAG_REST_WAIT, KEY_REST_WAIT, KEY_REST_MS
        here, there = Position(76, 70), Position(78, 70)
        for multi, wait in ((0, DRAG_REST_WAIT), (1, KEY_REST_WAIT)):
            calls: list[tuple[str, object]] = []
            m = {"hwnd": 1, "x": 498, "y": 434, "w": 64, "h": 32, "visible": True, "view_w": 996, "view_h": 868}
            client = SimpleNamespace(map_xy=lambda x, y: m, idle_ms=lambda: 120, last_drag_how="", input_state=lambda: SimpleNamespace(map_gate=-1),
                                     settled=lambda **k: calls.append(("settled", (k["still_ms"], k["timeout"]))) or True)
            game = SimpleNamespace(flat_world=False)
            p = SimpleNamespace(client=client, _map_still=lambda x, y: None, center_on=lambda *a, **k: None,
                                window=lambda name: None,
                                drag_tile=lambda *xy: calls.append(("drag", xy)) or True, can=lambda line: False,
                                zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w,
                                view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                     _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=multi, active_unit=-1))))
            commander = Commander(p)
            unit = replace(UnitPlanTest.unit, position=here)
            self.assertIsNone(commander._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)),
                                               GoTo(there)))
            self.assertEqual(calls, [("settled", (KEY_REST_MS, wait)), ("drag", (76, 70, 78, 70))])
            self.assertEqual(commander._drag_rest, 120)

    def test_the_drag_waits_for_the_map_to_take_presses(self):
        """h267a (a network seat): a press made while the map still handled the last Go To (its walk) was dropped -
        the DLL's account "gate=2 waited=3000 unread=1 handled=1". The hand waits for the gate to open before the
        press, up to MAP_GATE_WAIT; the View Pieces gate is the panel's business (above), and an older server's -1
        is no wait."""
        from types import SimpleNamespace
        from fractions import Fraction
        from unittest import mock
        from civ2bot import units
        from civ2bot.units import GoTo
        here, there = Position(76, 70), Position(78, 70)
        for gates, drags, asks in (([2, 2, 2, 0], 1, False), ([4], 1, False), ([-1], 1, False), ([2] * 1000, 1, False),
                                   ([2] * 1000, 1, True)):
            calls: list[str] = []
            seen = iter(gates)
            last = {"gate": gates[-1]}

            def input_state():
                calls.append("input")
                last["gate"] = next(seen, last["gate"])
                return SimpleNamespace(map_gate=last["gate"])
            m = {"hwnd": 1, "x": 498, "y": 434, "w": 64, "h": 32, "visible": True, "view_w": 996, "view_h": 868}
            client = SimpleNamespace(map_xy=lambda x, y: m, idle_ms=lambda: 120, last_drag_how="",
                                     input_state=input_state, settled=lambda **k: True)
            game = SimpleNamespace(flat_world=False)
            p = SimpleNamespace(client=client, _map_still=lambda x, y: None, center_on=lambda *a, **k: None,
                                window=lambda name: None, drag_tile=lambda *xy: calls.append("drag") or True,
                                can=lambda line: False, zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w,
                                dialog=lambda: object() if asks else None,
                                view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                     _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=1, active_unit=-1))))
            clock = {"t": 0.0}

            def sleep(s):
                clock["t"] += s
            with mock.patch.object(units.time, "sleep", sleep), mock.patch.object(units.time, "time", lambda: clock["t"]):
                commander = Commander(p)
                unit = replace(UnitPlanTest.unit, position=here)
                self.assertIsNone(commander._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)),
                                                   GoTo(there)))
            self.assertEqual(calls.count("drag"), drags)
            if gates == [2, 2, 2, 0]:
                self.assertEqual(calls[:5], ["input"] * 4 + ["drag"])        # held back until the gate opened
            elif len(gates) == 1:
                self.assertEqual(calls[:2], ["input", "drag"])               # View Pieces or an older server: at once
            elif asks:
                # b829 t448: a battle's report held the gate - the wait ends at the first look for a dialog, and the
                # gesture's own check hands the dialog to the caller
                self.assertLess(clock["t"], 2 * units.MAP_GATE_DIALOG_LOOK)
            else:
                self.assertGreaterEqual(clock["t"], units.MAP_GATE_WAIT)     # pressed anyway after the wait

    def test_the_drag_waits_for_move_pieces(self):
        """b825: 7 of 9 drags made right after a pick from "Select Unit To Activate" missed - the pick passes through
        View Pieces, where the map takes no press at all, and a loaded game handed the unit over before leaving it.
        The press waits until the status panel no longer says "Viewing Pieces"; a map that stays there refuses the
        Go To without a press."""
        from types import SimpleNamespace
        from fractions import Fraction
        from unittest import mock
        from civ2bot import units
        from civ2bot.units import GoTo
        from civ2bot.words import Line
        here, there = Position(76, 70), Position(78, 70)
        for shown, refused in ((2, False), (10 ** 6, True)):
            calls: list[str] = []
            left = {"n": shown}

            def window(name: str) -> object:
                calls.append(name)
                left["n"] -= 1
                text = Line.VIEWING_PIECES if left["n"] >= 0 else "Moves: 1"
                return SimpleNamespace(texts=[{"text": text}])
            m = {"hwnd": 1, "x": 498, "y": 434, "w": 64, "h": 32, "visible": True, "view_w": 996, "view_h": 868}
            client = SimpleNamespace(map_xy=lambda x, y: m, idle_ms=lambda: 120, settled=lambda **k: True,
                                     last_drag_how="", input_state=lambda: SimpleNamespace(map_gate=-1))
            game = SimpleNamespace(flat_world=False)
            p = SimpleNamespace(client=client, _map_still=lambda x, y: None, center_on=lambda *a, **k: None,
                                window=window, drag_tile=lambda *xy: calls.append("drag") or True,
                                can=lambda line: False, zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w,
                                view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game, my_units=lambda: [],
                                                     _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=1, active_unit=-1))))
            unit = replace(UnitPlanTest.unit, position=here)
            with mock.patch.object(units, "VIEWING_WAIT", 0.25), mock.patch.object(units.time, "sleep", lambda s: None):
                why = Commander(p)._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)),
                                          GoTo(there))
            if refused:
                self.assertIn("View Pieces", why or "")
                self.assertNotIn("drag", calls)
            else:
                self.assertIsNone(why)
                # three reads while it waits, one more for the mode the warning on a missed hold names
                self.assertEqual(calls, ["status"] * 4 + ["drag"])

    def test_a_go_to_the_unit_already_has_is_not_ordered_again(self):
        """b1130, b1131: a Settlers whose Go To had just been taken read as up again (the record names it until the
        game has walked it; the turn's last unit walked, the map stood in the End of Turn's View Pieces) - the same Go
        To ordered again was refused and the Strategist gave the target up. The order stands: no drag, no refusal; a
        Go To elsewhere is still dragged."""
        from types import SimpleNamespace
        from fractions import Fraction
        from unittest import mock
        from civ2bot import units
        from civ2bot.units import GoTo
        here, there = Position(30, 8), Position(37, 15)
        for target, dragged in (((37, 15), False), ((36, 15), True)):
            calls: list[str] = []
            record = SimpleNamespace(index=31, orders_name="goto", goto_x=target[0], goto_y=target[1], x=30, y=8)
            m = {"hwnd": 1, "x": 498, "y": 434, "w": 64, "h": 32, "visible": True, "view_w": 996, "view_h": 868}
            client = SimpleNamespace(map_xy=lambda x, y: m, idle_ms=lambda: 120, settled=lambda **k: True,
                                     last_drag_how="", input_state=lambda: SimpleNamespace(map_gate=-1))
            game = SimpleNamespace(flat_world=False)
            p = SimpleNamespace(client=client, _map_still=lambda x, y: None, center_on=lambda *a, **k: None,
                                window=lambda name: SimpleNamespace(texts=[{"text": "Moves: 1"}]),
                                drag_tile=lambda *xy: calls.append("drag") or True,
                                can=lambda line: False, zoom_to=lambda *a: 0, calm_tile_width=lambda seen, w: w,
                                view=SimpleNamespace(map_size=lambda: (200, 100), game=lambda: game,
                                                     my_units=lambda: [record],
                                                     _raw=SimpleNamespace(game=lambda: SimpleNamespace(multi_type=1, active_unit=31))))
            unit = replace(UnitPlanTest.unit, id=31, position=here)
            with mock.patch.object(units.time, "sleep", lambda s: None):
                why = Commander(p)._go_to(ActiveUnit(unit, (Order("Go To", "g"),), 1, moves_left=Fraction(1)),
                                          GoTo(there))
            self.assertIsNone(why)
            self.assertEqual("drag" in calls, dragged)

    def test_the_widest_tile_that_fits(self):
        from civ2bot.player import fitting_tile_width
        self.assertEqual(fitting_tile_width(996, 868, -16, 0), 48)          # b381's: 96 px too wide, 48 fits
        self.assertEqual(fitting_tile_width(996, 868, 0, 0), 128)           # beside it: as far in as the game goes
        self.assertEqual(fitting_tile_width(996, 868, 200, 0), 8)           # across the world: as far out
        self.assertEqual(fitting_tile_width(996, 868, 0, 40), 40)           # 20 rows down: 868 / 21 = 41


class StackPickTest(unittest.TestCase):
    """A unit picked from "Select Unit To Activate" in the field: the row chosen ends the viewing mode the click on the
    stack began - the unit comes up if it can, else the one that moved before stays (measured in senior.sav). The
    bulk waited 6 s on each spent unit so picked (b583, b592: 7-8 s a refusal)."""

    def _activate(self, comes_up: bool):
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot import units
        from civ2bot.plans import NoMovesLeft
        unit = replace(UnitPlanTest.unit, id=58)
        other = replace(UnitPlanTest.unit, id=32, position=Position(21, 19))
        state = {"dialog": False, "viewing": False, "up": other}
        stack = SimpleNamespace(title=units._SELECT_UNIT, options=["Roman Settlers (Rome)", "Roman Settlers (Rome)"])

        def pick_tile(x, y):
            state["dialog"], state["viewing"] = True, True

        def answer(option=None, button=None):
            state["dialog"], state["viewing"] = False, False
            if comes_up and option == 0:
                state["up"] = unit
        p = SimpleNamespace(
            world=SimpleNamespace(survey=lambda **k: SimpleNamespace(cities=[], units=[unit, other])),
            viewing_pieces=lambda: state["viewing"], can=lambda line: True, do=lambda line: None,
            center_on=lambda *a, **k: None, pick_tile=pick_tile, dialog=lambda: stack if state["dialog"] else None,
            answer=answer, wait_dialog_gone=lambda: None, city_screen=lambda: False,
            client=SimpleNamespace(input_state=lambda: SimpleNamespace(map_gate=-1)),
            turn=SimpleNamespace(resume_moving=lambda: None, close_city=lambda: None))
        commander = Commander(p)
        up = lambda: ActiveUnit(state["up"], (), 1)                     # noqa: E731
        with mock.patch.object(Commander, "_active", lambda self, resume: up()), \
                mock.patch.object(Commander, "_answered", lambda self: True), \
                mock.patch.object(Commander, "_stack_order", lambda self, pos: [58, 56]), \
                mock.patch.object(units, "_VIEWING_SETTLED", 0.05), mock.patch.object(units.time, "sleep"):
            start = __import__("time").monotonic()
            try:
                return commander.activate(unit).unit.id, start
            except NoMovesLeft as e:
                return e, start

    def test_a_spent_unit_picked_from_the_stack_is_refused_at_once(self):
        import time
        from civ2bot.plans import NoMovesLeft
        said, start = self._activate(comes_up=False)
        self.assertIsInstance(said, NoMovesLeft)
        self.assertIn("picked from the stack", str(said))
        self.assertLess(time.monotonic() - start, 1.0)               # not the 6 s timeout

    def test_a_unit_with_moves_picked_from_the_stack_comes_up(self):
        self.assertEqual(self._activate(comes_up=True)[0], 58)


class PickableTest(unittest.TestCase):
    def test_the_game_lets_us_pick_the_top_of_a_stack(self):
        from civ2bot.world import City, Clock, World
        rome = City("Rome", Position(20, 20), 8, U("Warriors"), 0, 0)
        w = World(Clock(1, 0), 1, WorldMap(40, 40, {}), (), (rome,), (), (), ())
        legion = Unit(1, U("Legion"), Position(20, 20), False, 0, UnitOrders.NONE, None)
        self.assertTrue(w.pickable(replace(legion, stack_place=17)))
        self.assertFalse(w.pickable(replace(legion, stack_place=18)))                              # the city's 18 icons
        self.assertFalse(w.pickable(replace(legion, position=Position(22, 20), stack_place=9)))   # the list's 9 rows
        self.assertEqual((w.stack_shown(rome.position), w.stack_shown(Position(22, 20))), (18, 9))


class UnitLoopTest(unittest.TestCase):
    """A unit the game keeps bringing up (botkit): the asks counted, the rest ordered, the held-up ladder."""

    def test_a_unit_still_held_up_gets_end_turn_twice_then_the_kits_steps(self) -> None:
        """b625 s1 t380: End Player Turn unheard with a Fanatics held up, 40 minutes round the loop. The response is
        bounded: nothing to the limit and STUCK_AFTER, End Player Turn for HELD_UP_END_TURNS rounds, then the kit's
        steps one a round, 0-based, the last of which leaves the process."""
        from civ2bot.botkit import HELD_UP_END_TURNS, STUCK_AFTER, held_up_step
        limit = 7
        self.assertIsNone(held_up_step(limit + STUCK_AFTER, limit))
        for k in range(1, HELD_UP_END_TURNS + 1):
            self.assertEqual(held_up_step(limit + STUCK_AFTER + k, limit), 0)
        self.assertEqual(held_up_step(limit + STUCK_AFTER + HELD_UP_END_TURNS + 1, limit), 1)
        self.assertEqual(held_up_step(limit + STUCK_AFTER + HELD_UP_END_TURNS + 5, limit), 5)

    def test_the_held_up_ladder_is_paced_by_time(self) -> None:
        """b669 s1/s3: about ten asks a second climbed End Player Turn to "leave" in 3-4 s, each a restart of 2-7
        minutes. A rung is climbed no sooner than HELD_UP_PACE seconds after the one before, however many asks."""
        from civ2bot.botkit import HELD_UP_PACE, STUCK_AFTER, held_up_step
        limit = 7
        many = limit + STUCK_AFTER + 40
        self.assertEqual(held_up_step(many, limit, 1.0), 0)                    # End Player Turn given its time
        self.assertEqual(held_up_step(many, limit, HELD_UP_PACE * 1.5), 1)
        self.assertEqual(held_up_step(many, limit, HELD_UP_PACE * 5), 5)
        self.assertIsNone(held_up_step(limit + STUCK_AFTER, limit, 100.0))   # never before the asks

    def test_a_spent_unit_up_in_a_network_game_never_climbs_above_end_player_turn(self) -> None:
        """b821 s2 t182: a spent Settlers up while the others played climbed to "end the turn"; given long enough the
        ladder would leave. In a network game a unit with no moves gets End Player Turn only; elsewhere, or with
        moves left, the ladder is as it was."""
        from fractions import Fraction
        from civ2bot.botkit import network_wait_rung
        self.assertEqual(network_wait_rung(4, Fraction(0), True), 0)
        self.assertEqual(network_wait_rung(0, Fraction(0), True), 0)
        self.assertIsNone(network_wait_rung(None, Fraction(0), True))
        self.assertEqual(network_wait_rung(4, Fraction(0), False), 4)        # single-player: End unheard, climbed
        self.assertEqual(network_wait_rung(4, Fraction(1, 3), True), 4)      # moves left: not a wait for the others

    def test_only_asks_on_a_tile_already_seen_count(self):
        """b541 t370: a Cannon put to sleep at the end of a railroad on its way to attack."""
        from civ2bot.botkit import asks_counted
        seen: set[Position] = set()
        n = 0
        for x in range(20):                                                  # along the rails: one ask charged
            n = asks_counted(n, seen, Position(x, 0))
        self.assertEqual(n, 1)
        for _ in range(3):                                                   # standing: every ask
            n = asks_counted(n, seen, Position(19, 0))
        self.assertEqual(n, 4)
        n = asks_counted(n, seen, Position(0, 0))                            # back again
        self.assertEqual(n, 5)

    def test_a_unit_with_no_moves_brought_up_again_ends_the_turn(self):
        """b669 s3, b661 s3: Settlers the game brought up with Moves: 0 were refused Go To twice, asked seven
        times, put to sleep and asked again before the turn was ended - no order of ours moves them."""
        from fractions import Fraction
        from civ2bot.botkit import SPENT_ASKS, spent_hold
        self.assertFalse(spent_hold(Fraction(0), SPENT_ASKS))                # the first asks: its orders are tried
        self.assertTrue(spent_hold(Fraction(0), SPENT_ASKS + 1))
        self.assertFalse(spent_hold(Fraction(1, 3), 20))                     # a third of a move is a move

    def test_a_land_unit_on_a_ships_deck_is_skipped_before_it_sleeps(self):
        """b651 s2: eight Engineers aboard a ferry "up again after its rest" every turn t422-433 - Sleep on a deck
        does not hold, as it does not for the ship (b111's Trireme). In a city, both sleep."""
        from civ2bot.botkit import rest_orders
        self.assertIs(rest_orders(False, True, False)[0], UnitAction.SKIP_TURN)
        self.assertIs(rest_orders(True, False, False)[0], UnitAction.SKIP_TURN)
        self.assertIs(rest_orders(False, True, True)[0], UnitAction.SLEEP)
        self.assertIs(rest_orders(False, False, False)[0], UnitAction.SLEEP)

    def test_a_rest_the_game_does_not_hold_is_not_ordered_again(self):
        """b979 s2 t200: #84 Settlers on a Trireme's deck put to Sleep at every ask, up again each time, the seat
        revived after ten minutes. The next rest offered is taken each time; the last kept once they run out."""
        from civ2bot.botkit import rest_choice, rest_orders
        rest = rest_orders(False, False, False)                      # Sleep, Fortify, Skip Turn
        settlers = frozenset({UnitAction.SLEEP, UnitAction.SKIP_TURN, UnitAction.GO_TO})
        self.assertIs(rest_choice(rest, settlers, 0), UnitAction.SLEEP)
        self.assertIs(rest_choice(rest, settlers, 1), UnitAction.SKIP_TURN)
        self.assertIs(rest_choice(rest, settlers, 5), UnitAction.SKIP_TURN)
        self.assertIsNone(rest_choice(rest, frozenset({UnitAction.GO_TO}), 0))


class MovementTest(unittest.TestCase):
    """One step as the rules count it (civilopedia): its cost, the zones of control, the sea, the coast."""

    @staticmethod
    def strip(improvements: dict[int, frozenset[Improvement]], water: frozenset[int] = frozenset(),
              terrain: Terrain = Terrain.GRASSLAND) -> WorldMap:
        tiles = {}
        for x in range(0, 20, 2):
            p = Position(x, 10)
            tiles[p] = MapTile(p, Terrain.OCEAN if x in water else terrain, False, improvements.get(x, frozenset()))
        return WorldMap(40, 30, tiles)

    def test_a_steps_cost(self):
        road, rail = frozenset({Improvement.ROAD}), frozenset({Improvement.ROAD, Improvement.RAILROAD})
        m = self.strip({2: road, 4: road, 6: rail, 8: rail, 10: road}, water=frozenset({14}), terrain=Terrain.HILLS)
        P = lambda x: Position(x, 10)  # noqa: E731
        cost = civilopedia.step_cost
        self.assertEqual(cost(m, P(0), P(2), ()), 2.0)                     # the hills' cost: no road at the start
        self.assertEqual(cost(m, P(2), P(4), ()), 1 / 3)                   # along the road
        self.assertEqual(cost(m, P(6), P(8), ()), 0.0)                     # along the railroad
        self.assertEqual(cost(m, P(8), P(10), ()), 1 / 3)                  # off the rails, on a road
        self.assertEqual(cost(m, P(10), P(12), {P(12)}), 1 / 3)            # a city's tile is a road ...
        self.assertEqual(cost(m, P(4), P(6), {P(4)}), 0.0)                 # ... and a station
        self.assertEqual(cost(m, P(0), P(2), (), alpine=True), 1 / 3)
        self.assertEqual(cost(m, P(12), P(14), ()), float("inf"))           # water
        self.assertEqual(cost(m, P(18), P(20), ()), float("inf"))           # unknown

    def test_the_zones_of_control(self):
        from civ2bot.world import KnownCity, SightedUnit
        m = self.strip({}, water=frozenset({4}))
        legion = SightedUnit(U("Legion"), Position(10, 10), 2, False, 0)
        trireme = SightedUnit(U("Trireme"), Position(4, 10), 2, False, 0)
        aboard = SightedUnit(U("Legion"), Position(4, 10), 2, False, 0)
        fighter = SightedUnit(U("Fighter"), Position(18, 10), 2, False, 0)
        friend = SightedUnit(U("Legion"), Position(16, 10), 3, False, 0)
        manned = KnownCity("Veii", Position(30, 10), 2, 4, occupied=True)
        zones = civilopedia.zone_owners(m, (legion, trireme, aboard, friend, fighter), (manned,), lambda o: o != 3)
        self.assertEqual(zones[Position(8, 10)], frozenset({2}))
        self.assertNotIn(Position(2, 10), zones)                            # a ship and its riders cast none
        self.assertIn(Position(17, 9), zones)                               # a plane over land does
        shore = civilopedia.zone_owners(m, (SightedUnit(U("Legion"), Position(6, 10), 2, False, 0),), (), lambda o: True)
        self.assertIn(Position(8, 10), shore)
        self.assertNotIn(Position(4, 10), shore)                            # no zone on water: a landing is not barred
        self.assertNotIn(Position(14, 10), zones)                           # an ally's
        self.assertIn(Position(28, 10), zones)                              # a manned city's
        z = set(zones)
        ok = civilopedia.zone_step_allowed
        self.assertFalse(ok(Position(9, 9), Position(9, 11), z, (), ()))    # zone to zone
        self.assertTrue(ok(Position(9, 9), Position(9, 11), z, {Position(9, 11)}, ()))   # into a city
        self.assertTrue(ok(Position(9, 9), Position(9, 11), z, (), {Position(9, 11)}))   # onto a unit of ours
        self.assertTrue(ok(Position(6, 10), Position(9, 9), z, (), ()))     # into a zone from outside
        self.assertTrue(civilopedia.heeds_zones(U("Legion")))
        self.assertFalse(civilopedia.heeds_zones(U("Trireme")))

    def test_the_sea_and_the_coast(self):
        m = self.strip({}, water=frozenset({4, 6, 8}))
        port = Position(2, 10)
        self.assertTrue(civilopedia.sailable(m, Position(6, 10), (), unknown_is_water=False))
        self.assertFalse(civilopedia.sailable(m, port, (), unknown_is_water=True))
        self.assertTrue(civilopedia.sailable(m, port, {port}, unknown_is_water=False))
        self.assertTrue(civilopedia.sailable(m, Position(30, 20), (), unknown_is_water=True))
        self.assertFalse(civilopedia.sailable(m, Position(30, 20), (), unknown_is_water=False))
        coast = civilopedia.beside_land(m)
        self.assertTrue(civilopedia.near_land(Position(4, 10), coast, ()))
        self.assertFalse(civilopedia.near_land(Position(30, 20), coast, ()))
        self.assertTrue(civilopedia.near_land(Position(30, 20), coast, {Position(30, 20)}))


class FieldClickTest(unittest.TestCase):
    """A unit clicked in the field, in view mode: the game's own end of view mode is its answer - the unit comes up,
    or the one that moved before when it has no moves left. Our Move Pieces, pressed by `active` 40-300 ms after each
    click, forged that answer: a click not yet heard read as "no moves left" (b592 #113, b591 #124: units the game
    brought up later in the same turn)."""

    def _activate(self, heard: bool, comes_up: bool, gates: tuple[int, ...] = (-1,)):
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot import units
        from civ2bot.plans import NotActivated
        unit = replace(UnitPlanTest.unit, id=58)
        other = replace(UnitPlanTest.unit, id=32, position=Position(21, 19))
        state = {"viewing": False, "up": other, "resumed_in_wait": 0, "waiting": False, "calls": []}
        seen = iter(gates)
        last = {"gate": gates[-1]}

        def input_state():
            state["calls"].append("input")
            last["gate"] = next(seen, last["gate"])
            return SimpleNamespace(map_gate=last["gate"])

        def pick_tile(x, y):
            state["calls"].append("click")
            state["waiting"] = True
            if heard:                                # the game ends view mode either way
                state["viewing"] = False
                if comes_up:
                    state["up"] = unit

        def resume_moving():
            state["viewing"] = False
            state["resumed_in_wait"] += state["waiting"]

        def do(line):
            if line is units.Line.VIEW_PIECES:
                state["viewing"] = True

        def look(self, resume):                      # the real one's view-mode step, the rest faked
            if resume and state["viewing"]:
                resume_moving()
            return None if state["viewing"] else ActiveUnit(state["up"], (), 1)
        p = SimpleNamespace(
            world=SimpleNamespace(survey=lambda **k: SimpleNamespace(cities=[], units=[unit, other])),
            viewing_pieces=lambda: state["viewing"], can=lambda line: True, do=do,
            center_on=lambda *a, **k: None, pick_tile=pick_tile, dialog=lambda: None,
            wait_dialog_gone=lambda: None, city_screen=lambda: False,
            client=SimpleNamespace(input_state=input_state),
            turn=SimpleNamespace(resume_moving=resume_moving, close_city=lambda: None))
        commander = Commander(p)
        with mock.patch.object(Commander, "_active", look), \
                mock.patch.object(Commander, "_answered", lambda self: True), \
                mock.patch.object(Commander, "_stack_order", lambda self, pos: [58]), \
                mock.patch.object(units, "_VIEWING_SETTLED", 0.05), mock.patch.object(units, "_FIRST_CLICK", 0.05), \
                mock.patch.object(units.time, "sleep"):
            try:
                return commander.activate(unit, timeout=0.3).unit.id, state
            except NotActivated as e:
                return e, state

    def test_an_unheard_click_is_not_read_as_no_moves_left(self):
        from civ2bot.plans import NoMovesLeft, NotActivated
        said, state = self._activate(heard=False, comes_up=False)
        self.assertIsInstance(said, NotActivated)
        self.assertNotIsInstance(said, NoMovesLeft)
        self.assertEqual(state["resumed_in_wait"], 1)        # only the one at the end, after the last attempt

    def test_a_spent_unit_clicked_in_view_mode_is_refused(self):
        from civ2bot.plans import NoMovesLeft
        said, _ = self._activate(heard=True, comes_up=False)
        self.assertIsInstance(said, NoMovesLeft)
        self.assertIn("clicked in View Pieces", str(said))

    def test_a_unit_with_moves_comes_up(self):
        self.assertEqual(self._activate(heard=True, comes_up=True)[0], 58)

    def test_the_click_waits_for_the_map_to_take_a_press(self):
        """The click goes to the map's press like a drag's: in a network game one made while the map still handles
        the last Go To is dropped (h267a's drags). The click waits for the handling gate; View Pieces takes it."""
        from civ2bot.client import MAP_GATE_HANDLING, MAP_GATE_VIEWING
        said, state = self._activate(heard=True, comes_up=True, gates=(MAP_GATE_HANDLING,) * 3 + (0,))
        self.assertEqual(said, 58)
        self.assertEqual(state["calls"][:5], ["input"] * 4 + ["click"])
        said, state = self._activate(heard=True, comes_up=True, gates=(MAP_GATE_VIEWING,))
        self.assertEqual(state["calls"][:2], ["input", "click"])


class WorldPanelTest(unittest.TestCase):
    """The World window: a click where it draws a tile centres the map window there (measured on 80x50, 60x70 and
    200x100 worlds: the panel's scale 4/2, 2/1 and 2/1 px a tile across/a row down)."""

    def test_geometry_read_from_the_panel(self):
        import struct
        from civ2bot.player import WorldPanel
        raw = struct.pack("<15i", 4, 2, 50, 40, 0, 56, 0x61D6DC, 256, 142, 256, -256, 8, 34, 248, 134)
        self.assertEqual(WorldPanel.parse(raw), WorldPanel(4, 2, 50, 40, 0, 56, 8, 34, 248, 134))

    def test_where_a_tile_is_drawn(self):
        from civ2bot.player import WorldPanel
        senior = WorldPanel(4, 2, 50, 40, 0, 56, 8, 34, 248, 134)       # 80x50, round: 160 px wide in 240
        # measured: from column 56 a click at x 60 centred the map on x 61-62; from column 20 one at 200 on x 15-16,
        # round the seam
        self.assertEqual(senior.point(62, 10, 80, True), (62, 34 + 20 + 1))
        self.assertEqual(replace(senior, first_x=20).point(16, 10, 80, True), (202, 55))
        flat = WorldPanel(2, 1, 100, 100, 0, 0, 8, 34, 248, 134)        # 200x100: 200 px wide in 240, from x 28;
        # measured: a click at x 100 centred the map on x 71-72
        self.assertEqual(flat.point(72, 25, 200, False), (101, 34 + 25))
        self.assertIsNone(flat.point(10, 100, 200, False))               # below the world
        self.assertIsNone(WorldPanel(2, 1, 100, 100, 0, 30, 8, 34, 248, 134).point(10, 5, 200, False))  # not drawn
        self.assertIsNone(WorldPanel(0, 0, 0, 0, 0, 0, 0, 0, 0, 0).point(1, 1, 80, True))   # nothing read


class DisbandTest(unittest.TestCase):
    def test_the_question_before_disband_is_answered_yes(self):
        """The game asks "Really disband?" with No preselected; the order means yes."""
        from types import SimpleNamespace
        answers: list[dict[str, object]] = []
        question = SimpleNamespace(section="DISBAND", options=("No", "Yes"), buttons=("OK",))
        player = SimpleNamespace(dialog=lambda: None if answers else question,
                                 answer=lambda **kw: answers.append(kw), wait_dialog_gone=lambda: True)
        self.assertIsNone(Commander(player)._confirm_disband(0.5))  # type: ignore[arg-type]
        self.assertEqual(answers, [{"option": "Yes", "button": "OK"}])

    def test_no_question_is_no_error(self):
        from types import SimpleNamespace
        player = SimpleNamespace(dialog=lambda: None)
        self.assertIsNone(Commander(player)._confirm_disband(0.1))  # type: ignore[arg-type]


class GeometryTest(unittest.TestCase):
    def test_distance_on_the_diamond_grid(self):
        self.assertEqual(Position(10, 10).distance_to(Position(10, 10)), 0)
        self.assertEqual(Position(10, 10).distance_to(Position(11, 11)), 1)
        self.assertEqual(Position(10, 10).distance_to(Position(12, 10)), 1)      # E is one move
        self.assertEqual(Position(10, 10).distance_to(Position(10, 14)), 2)
        self.assertEqual(Position(10, 10).distance_to(Position(16, 12)), 4)

    def test_every_direction_is_one_move_and_wraps(self):
        for d in Direction:
            self.assertEqual(Position(10, 10).distance_to(Position(10, 10).step(d)), 1, d)
        self.assertEqual(Position(39, 11).step(Direction.NE, map_width=40), Position(0, 10))

    def test_distances_on_the_map_go_the_short_way_around(self):
        m = WorldMap(40, 20, {})
        self.assertEqual(m.distance(Position(1, 1), Position(39, 1)), 1)
        self.assertEqual(Position(1, 1).distance_to(Position(39, 1)), 19)                 # without the map's width
        self.assertEqual(Position(1, 1).distance_to(Position(39, 1), map_width=40), 1)
        self.assertEqual(m.direction_towards(Position(1, 1), Position(39, 1)), Direction.W)
        self.assertEqual(sorted(m.adjacent(Position(1, 0))), [Position(0, 1), Position(1, 2), Position(2, 1),
                                                              Position(3, 0), Position(39, 0)])
        self.assertEqual(len(list(m.city_radius(Position(10, 10)))), 21)
        self.assertEqual(len(list(m.city_radius(Position(10, 0)))), 12)                   # the map ends at the pole

    def test_a_flat_world_has_sides(self):
        m = WorldMap(40, 20, {}, wraps=False)
        self.assertEqual(m.distance(Position(1, 1), Position(39, 1)), 19)                 # no short way round
        self.assertEqual(m.direction_towards(Position(1, 1), Position(39, 1)), Direction.E)
        self.assertEqual(sorted(m.adjacent(Position(1, 0))), [Position(0, 1), Position(1, 2), Position(2, 1),
                                                              Position(3, 0)])
        self.assertEqual(len(list(m.city_radius(Position(1, 11)))), 16)                  # the map ends at its side

    def test_regions_and_coast(self):
        tiles = {Position(x, y): MapTile(Position(x, y), Terrain.OCEAN if x in (10, 11, 12, 30, 31, 32) else Terrain.GRASSLAND,
                                         False, frozenset())
                 for y in range(0, 6) for x in range(40) if (x + y) % 2 == 0}
        m = WorldMap(40, 6, tiles)
        land, sea = m.regions(), m.regions(land=False)
        self.assertNotEqual(land[Position(8, 2)], land[Position(14, 2)])                # the straits split the land
        self.assertEqual(land[Position(0, 2)], land[Position(38, 2)])                    # ... and the world wraps
        self.assertNotIn(Position(10, 2), land)
        self.assertEqual(len(set(sea.values())), 2)
        self.assertTrue(m.is_coastal(Position(9, 1)))
        self.assertFalse(m.is_coastal(Position(4, 2)))

    def test_improvements(self):
        self.assertEqual(decode_improvements(0x0C | 0x30), {Improvement.FARMLAND, Improvement.RAILROAD})
        self.assertEqual(decode_improvements(0x04 | 0x10 | 0x40),
                         {Improvement.IRRIGATION, Improvement.ROAD, Improvement.FORTRESS})
        self.assertEqual(decode_improvements(0x08 | 0x80), {Improvement.MINING, Improvement.POLLUTION})


class KitTest(unittest.TestCase):
    def test_a_route_goes_round_what_it_may_not_cross(self):
        from civ2bot import kit
        m = WorldMap(40, 20, {})
        wall = {Position(10, y) for y in range(0, 16, 2)} | {Position(11, y) for y in range(1, 16, 2)}
        path = kit.route(m, Position(6, 6), lambda p: p == Position(14, 6), lambda p: p not in wall)
        self.assertIsNotNone(path)
        assert path is not None
        self.assertEqual(path[-1], Position(14, 6))
        self.assertTrue(all(p not in wall for p in path))
        self.assertGreater(len(path), m.distance(Position(6, 6), Position(14, 6)))
        self.assertIsNone(kit.route(m, Position(6, 6), lambda p: p == Position(14, 6), lambda p: p.x < 10))

    def test_a_route_takes_no_step_its_rule_forbids(self) -> None:
        """A zone of control forbids a step, not a tile: b031's stack at (59,23), beside a rival's Musketeers at
        (60,22), may not step north to (59,21) - both tiles next to the Musketeers - but may go round."""
        from civ2bot import kit
        m = WorldMap(120, 80, {})
        rival = Position(60, 22)
        zone = set(m.adjacent(rival))
        start, goal = Position(59, 23), Position(59, 19)

        def step_ok(a: Position, b: Position) -> bool:
            return a not in zone or b not in zone
        free = kit.route(m, start, lambda q: q == goal, lambda q: q != rival)
        held = kit.route(m, start, lambda q: q == goal, lambda q: q != rival, step_ok=step_ok)
        assert free is not None and held is not None
        self.assertEqual(free[0], Position(59, 21))                           # straight north, through the zone
        here = start
        for q in held:
            self.assertTrue(step_ok(here, q), (here, q))
            here = q
        self.assertEqual(held[-1], goal)

    @staticmethod
    def land(width: int = 40, height: int = 20, water=lambda p: False,
             improved: "dict[Position, frozenset[Improvement]] | None" = None) -> WorldMap:
        tiles = {}
        for y in range(height):
            for x in range(y % 2, width, 2):
                p = Position(x, y)
                tiles[p] = MapTile(p, Terrain.OCEAN if water(p) else Terrain.GRASSLAND, False,
                                   (improved or {}).get(p, frozenset()))
        return WorldMap(width, height, tiles)

    @staticmethod
    def world_of(m: WorldMap, units=(), sighted=(), cities=(), known=()) -> "World":
        from civ2bot.world import Clock, World
        return World(Clock(1, 0), 1, m, tuple(units), tuple(cities), tuple(sighted), tuple(known), ())

    def test_a_units_route_goes_round_a_zone_of_control(self) -> None:
        """The Go To's way for a Legion: b031's stack beside a rival's Musketeers may not step north from one tile
        next to them to another - it goes round; a Diplomat, which ignores the zones, walks straight through."""
        from civ2bot import kit
        from civ2bot.world import SightedUnit
        m = self.land(120, 30)
        start, goal = Position(59, 23), Position(59, 19)
        rival = SightedUnit(U("Musketeers"), Position(60, 22), 2, False, 0)
        legion = Unit(1, U("Legion"), start, False, 0, UnitOrders.NONE, None)
        w = self.world_of(m, units=[legion], sighted=[rival])
        way = kit.route(m, start, lambda q: q == goal, unit=legion, world=w)
        assert way is not None
        zone = set(m.adjacent(rival.position))
        here = start
        for q in way:
            self.assertFalse(here in zone and q in zone, (here, q))
            self.assertNotEqual(q, rival.position)
            here = q
        self.assertEqual(way[-1], goal)
        diplomat = replace(legion, kind=U("Diplomat"))
        straight = kit.route(m, start, lambda q: q == goal, unit=diplomat, world=self.world_of(m, [diplomat], [rival]))
        self.assertEqual(straight, (Position(59, 21), goal))

    def test_a_units_route_takes_the_road_and_the_rails(self) -> None:
        """Ten tiles of rail a little out of the way are cheaper than the straight walk over the grass."""
        from civ2bot import kit
        rail = frozenset({Improvement.ROAD, Improvement.RAILROAD})
        track = {Position(x, 12): rail for x in range(10, 32, 2)} | {Position(9, 11): rail, Position(31, 11): rail}
        m = self.land(60, 20, improved=track)
        start, goal = Position(8, 10), Position(32, 10)
        settlers = Unit(1, U("Settlers"), start, False, 0, UnitOrders.NONE, None)
        way = kit.route(m, start, lambda q: q == goal, unit=settlers, world=self.world_of(m, [settlers]))
        assert way is not None
        self.assertIn(Position(20, 12), way)                                  # along the rails
        self.assertEqual(way[-1], goal)
        bare = self.land(60, 20)
        walk = kit.route(bare, start, lambda q: q == goal, unit=settlers, world=self.world_of(bare, [settlers]))
        assert walk is not None
        self.assertEqual(len(walk), bare.distance(start, goal))              # straight over the grass

    def test_a_triremes_route_keeps_to_the_coast(self) -> None:
        """Land along the top and down both sides, a bay of open water between: a Trireme from the left coast to
        the right one goes round the bay by the coast, a Caravel straight across it. A tile out on the open sea is
        out of the Trireme's reach."""
        from civ2bot import kit
        m = self.land(60, 40, water=lambda p: p.y > 1 and 1 < p.x < 58)
        start, goal = Position(2, 30), Position(56, 30)
        trireme = Unit(1, U("Trireme"), start, False, 0, UnitOrders.NONE, None)
        way = kit.route(m, start, lambda q: q == goal, unit=trireme, world=self.world_of(m, [trireme]))
        assert way is not None
        coast = civilopedia.beside_land(m)
        self.assertTrue(all(q in coast for q in way))
        self.assertEqual(way[-1], goal)
        galleon = replace(trireme, kind=U("Caravel"))
        across = kit.route(m, start, lambda q: q == goal, unit=galleon, world=self.world_of(m, [galleon]))
        assert across is not None
        self.assertLess(len(across), len(way))
        self.assertFalse(all(q in coast for q in across))
        self.assertIsNone(kit.route(m, start, lambda q: q == Position(30, 30), unit=trireme,
                                    world=self.world_of(m, [trireme])))       # open sea: no way

    def test_a_unit_in_the_fog_is_remembered_until_we_look(self):
        from civ2bot import kit
        from civ2bot.world import Clock, SightedUnit, World

        def seen(turn: int, sighted: tuple[SightedUnit, ...], mine: tuple[Unit, ...] = ()) -> World:
            return World(Clock(turn, 0), 1, WorldMap(40, 20, {}), mine, (), sighted, (), ())
        legion = SightedUnit(U("Legion"), Position(20, 10), 2, False, 0)
        first = kit.remember_sightings((), seen(3, (legion,)), lambda kind: 1)
        self.assertEqual(len(first), 1)
        self.assertEqual(kit.remember_sightings(first, seen(4, ()), lambda kind: 1), first)          # in the fog
        scout = Unit(9, U("Warriors"), Position(21, 11), False, 0, UnitOrders.NONE, None)
        self.assertEqual(kit.remember_sightings(first, seen(4, (), (scout,)), lambda kind: 1), ())  # we look: gone
        self.assertEqual(kit.remember_sightings(first, seen(3 + kit.MEMORY_TURNS + 1, ()), lambda kind: 1), ())

    def test_a_lone_unit_on_a_remembered_tile_leaves_nothing_under_it(self):
        """L83 t115: the Mech. Inf. seen on top of a stack at (20,24) on t114 is not remembered under the Howitzer the
        map draws alone there on t115 (one shield); under a doubled shield it may still stand. The fresh sighting's
        stack flag is the map's now, never the earlier sighting's."""
        from civ2bot import kit
        from civ2bot.world import Clock, SightedUnit, World

        def seen(turn: int, sighted: tuple[SightedUnit, ...]) -> World:
            return World(Clock(turn, 0), 1, WorldMap(40, 20, {}), (), (), sighted, (), ())
        at = Position(20, 14)
        mech = SightedUnit(U("Mech. Inf."), at, 7, False, 0, stacked=True)
        first = kit.remember_sightings((), seen(114, (mech,)), lambda kind: 3)
        alone = SightedUnit(U("Howitzer"), at, 7, False, 9, stacked=False)
        now = kit.remember_sightings(first, seen(115, (alone,)), lambda kind: 3)
        self.assertEqual([(s.kind, s.stacked, s.seen_turn) for s in now], [(U("Howitzer"), False, 115)])
        still = kit.remember_sightings(first, seen(115, (replace(alone, stacked=True),)), lambda kind: 3)
        self.assertEqual({(s.kind, s.stacked) for s in still}, {(U("Howitzer"), True), (U("Mech. Inf."), True)})


class CivilopediaTest(unittest.TestCase):
    def test_tile_yields(self):
        y = civilopedia.tile_yield
        self.assertEqual(y(Terrain.GRASSLAND, False), civilopedia.Yield(2, 0, 0))
        self.assertEqual(y(Terrain.GRASSLAND, True, frozenset({Improvement.IRRIGATION, Improvement.ROAD})),
                         civilopedia.Yield(3, 0, 2))
        self.assertEqual(y(Terrain.HILLS, False, frozenset({Improvement.MINING})), civilopedia.Yield(1, 3, 0))
        # a city's own tile: irrigated, a shield at least, and a road's trade where a road gives any
        self.assertEqual(y(Terrain.GRASSLAND, False, city_center=True), civilopedia.Yield(3, 1, 1))
        self.assertEqual(y(Terrain.PLAINS, True, city_center=True), civilopedia.Yield(2, 1, 2))
        self.assertEqual(y(Terrain.PLAINS, True, frozenset({Improvement.ROAD}), city_center=True), civilopedia.Yield(2, 1, 2))
        self.assertEqual(y(Terrain.HILLS, False, city_center=True), civilopedia.Yield(2, 1, 0))
        self.assertEqual(civilopedia.despotism(civilopedia.Yield(3, 1, 4)), civilopedia.Yield(2, 1, 3))
        # whales and fish, as RULES.TXT has them
        self.assertEqual(y(Terrain.OCEAN, False, special=2), civilopedia.Yield(2, 2, 3))
        self.assertEqual(y(Terrain.OCEAN, False, special=1), civilopedia.Yield(3, 0, 2))

    def test_combat_odds_from_the_rulebooks_units(self):
        def kind(name: str, a: int, d: int, hp: int = 1) -> UnitType:
            return UnitType(0, name, Domain.GROUND, 1, 0, a, d, hp, 1, 10, 0, None, None, frozenset(), True)
        legion, phalanx = kind("Legion", 4, 2), kind("Phalanx", 1, 2)
        self.assertAlmostEqual(civilopedia.attack_odds(civilopedia.Fighter(1, 10, 1), civilopedia.Fighter(1, 10, 1)),
                               0.5, places=6)
        self.assertGreater(civilopedia.fight(legion, phalanx, Terrain.GRASSLAND), 0.5)
        self.assertLess(civilopedia.fight(legion, phalanx, Terrain.HILLS, fortified=True, walls=True), 0.2)
        self.assertEqual(civilopedia.defense_strength(phalanx, Terrain.HILLS, river=True), 6.0)

    @staticmethod
    def kind(name: str, a: int, d: int, hp: int = 1, fp: int = 1, moves: int = 1, domain: Domain = Domain.GROUND,
             abilities: frozenset[Ability] = frozenset(), range_: int = 0) -> UnitType:
        return UnitType(0, name, domain, moves, range_, a, d, hp, fp, 10, 0, None, None, abilities, True)

    def test_a_mounted_attacker_by_the_games_test(self):
        """Pikemen's "double defense vs horse" holds against a ground unit of one hit point moving two now - the moves
        cut by its damage (0x5B2A39, rounded up to a whole move): Knights hurt to 7 of 10 still move 2, to 6 move 1."""
        knights, catapult = self.kind("Knights", 4, 2, moves=2), self.kind("Catapult", 6, 1)
        armor = self.kind("Armor", 10, 5, hp=3, moves=3)
        self.assertTrue(civilopedia.is_mounted(knights))
        self.assertFalse(civilopedia.is_mounted(catapult) or civilopedia.is_mounted(armor))       # one move; three
        self.assertFalse(civilopedia.is_mounted(self.kind("Dragoons", 5, 1, hp=2, moves=2)))      # two hit points
        self.assertEqual((civilopedia.moves_now(knights, 3), civilopedia.moves_now(knights, 4)), (2, 1))
        self.assertTrue(civilopedia.is_mounted(knights, 3))
        self.assertFalse(civilopedia.is_mounted(knights, 4))
        self.assertEqual(civilopedia.moves_now(knights, 10), 1)                                    # at least one
        self.assertTrue(civilopedia.is_mounted(self.kind("Raider", 3, 1, moves=3), 4))
        self.assertEqual(civilopedia.moves_now(armor, 15), 2)            # 9 steps x 15/30 = 4.5 -> 4 -> 2 moves

    def test_each_defence_against_the_attackers_it_stops(self):
        from civ2bot.rulebook import Ability
        armor, bomber = self.kind("Armor", 10, 5, hp=3, moves=3), self.kind("Bomber", 12, 1, 2, 2, 8, Domain.AIR)
        howitzer = self.kind("Howitzer", 12, 2, 2, 2, 2, abilities=frozenset({Ability.IGNORES_WALLS}))
        ship = self.kind("Battleship", 12, 12, 4, 2, 4, Domain.SEA)
        units = (armor, bomber, howitzer, ship)
        self.assertEqual([civilopedia.walls_stop(u) for u in units], [True, False, False, False])
        self.assertEqual([civilopedia.sam_stops(u) for u in units], [False, True, False, False])
        self.assertEqual([civilopedia.coastal_stops(u) for u in units], [False, False, False, True])
        musketeers = self.kind("Musketeers", 3, 3, 2)
        d = civilopedia.defense_strength
        self.assertEqual(d(musketeers, None, walls=True, in_city=True), 9.0)                      # no attacker named
        self.assertEqual(d(musketeers, None, walls=True, in_city=True, attacker=armor), 9.0)
        self.assertEqual(d(musketeers, None, walls=True, in_city=True, attacker=howitzer), 4.5)  # ignores the walls
        self.assertEqual(d(musketeers, None, in_city=True, coastal=True, sam=True, attacker=ship), 9.0)
        self.assertEqual(d(musketeers, None, in_city=True, coastal=True, sam=True, attacker=bomber), 9.0)
        self.assertEqual(d(musketeers, None, in_city=True, coastal=True, sam=True, attacker=armor), 4.5)

    def test_a_defender_doubled_against_air_or_horse(self):
        from civ2bot.rulebook import Ability
        aegis = self.kind("AEGIS Cruiser", 8, 8, 3, 2, 5, Domain.SEA, frozenset({Ability.DOUBLE_DEFENSE_VS_AIR}))
        pikemen = self.kind("Pikemen", 1, 2, abilities=frozenset({Ability.DOUBLE_DEFENSE_VS_HORSE}))
        bomber, knights = self.kind("Bomber", 12, 1, 2, 2, 8, Domain.AIR), self.kind("Knights", 4, 2, moves=2)
        legion = self.kind("Legion", 4, 2)
        d = civilopedia.defense_strength
        self.assertEqual(d(aegis, None, attacker=bomber), 16.0)
        self.assertEqual(d(aegis, None, attacker=legion), 8.0)
        self.assertEqual(d(pikemen, None, attacker=knights), 3.0)                 # def += def/2, not x2
        self.assertEqual(d(pikemen, None, attacker=knights, attacker_damage=4), 2.0)   # a Knights moving one
        self.assertEqual(d(pikemen, None, attacker=legion), 2.0)

    def test_a_ship_bombards_the_shore_at_firepower_one(self):
        ship = self.kind("Battleship", 12, 12, 4, 2, 4, Domain.SEA)
        musketeers = self.kind("Musketeers", 3, 3, 2)
        a, d = civilopedia.strengths(ship, musketeers, Terrain.GRASSLAND)
        self.assertEqual((a.firepower, d.firepower), (1, 1))
        a, d = civilopedia.strengths(ship, ship, Terrain.OCEAN)
        self.assertEqual((a.firepower, d.firepower), (2, 2))
        self.assertEqual(civilopedia.fight(ship, musketeers, Terrain.GRASSLAND), civilopedia.attack_odds(
            civilopedia.Fighter(12, 40, 1), civilopedia.Fighter(3, 20, 1)))

    def test_the_best_defender_meets_the_attacker_and_a_battle_fought_out(self):
        import random
        legion = self.kind("Legion", 4, 2)
        warriors, phalanx = self.kind("Warriors", 1, 1), self.kind("Phalanx", 1, 2)
        battles = [civilopedia.strengths(legion, d, Terrain.GRASSLAND) for d in (warriors, phalanx, phalanx)]
        self.assertEqual(civilopedia.best_defender(battles), 1)                    # the first of equals
        self.assertEqual(civilopedia.best_defender([]), -1)
        rng = random.Random(1)
        runs = [civilopedia.fight_out(rng, *battles[1]) for _ in range(2000)]
        self.assertAlmostEqual(sum(won for won, _, _ in runs) / len(runs), civilopedia.attack_odds(*battles[1]),
                               delta=0.04)
        self.assertTrue(all((a_hp > 0) == won and (d_hp == 0) == won for won, a_hp, d_hp in runs))
        self.assertTrue(civilopedia.whole_stack_dies(False, False))
        self.assertFalse(civilopedia.whole_stack_dies(True, False) or civilopedia.whole_stack_dies(False, True))

    def test_a_wonder_that_has_ended_is_read_off_the_build_list_by_its_star(self) -> None:
        """The game writes "*King Richard's Crusade |(259 Turns)" once some people knows the advance that ends it: it can be
        built all the same. Read as a name nobody knows, the row was left out."""
        from civ2bot.dev.rules_fixture import RULES
        from civ2bot.production import _option
        ended, plain = _option("*Great Library |(259 Turns)", RULES), _option("Great Library|(30 Turns)", RULES)
        assert ended is not None and plain is not None
        self.assertEqual((ended.item, ended.turns, ended.ended), (RULES.improvement_type("Great Library"), 259, True))
        self.assertEqual((plain.item, plain.turns, plain.ended), (ended.item, 30, False))
        self.assertIsNone(_option("*Nothing of the kind|(3 Turns)", RULES))

    def test_the_rules_tables(self):
        from civ2bot.production import estimated_price, unit_price
        self.assertEqual(estimated_price(56, 24), 112)                         # a Library, as the game asked
        self.assertEqual(estimated_price(13, 587, wonder=True), 52)
        self.assertEqual(estimated_price(20, 10, unit=True), 2 * 20 + 20)
        self.assertEqual(estimated_price(20, 0, unit=True), 2 * (2 * 20 + 20))   # an empty box costs twice
        self.assertEqual(unit_price(40), 2 * 40 + 80)
        self.assertEqual((civilopedia.road_turns(Terrain.GRASSLAND), civilopedia.road_turns(Terrain.HILLS)), (2, 4))
        self.assertEqual(civilopedia.railroad_turns(Terrain.MOUNTAINS), 9)
        self.assertEqual(civilopedia.truce_left(40, 40), civilopedia.CEASE_FIRE_TURNS)
        self.assertEqual(civilopedia.truce_left(40, 40 + civilopedia.CEASE_FIRE_TURNS - 5), 5)
        self.assertEqual(civilopedia.truce_left(40, 80), 0)

    def test_the_governments_and_the_citizens_mood(self):
        from civ2bot.city import Moods
        from civ2bot.world import Government as G
        rules = civilopedia.GOVERNMENT_RULES
        self.assertEqual({g for g, r in rules.items() if r.senate}, {G.REPUBLIC, G.DEMOCRACY})
        self.assertEqual((rules[G.REPUBLIC].war_weariness, rules[G.DEMOCRACY].war_weariness), (1, 2))
        self.assertEqual((rules[G.MONARCHY].martial_law, rules[G.COMMUNISM].martial_law, rules[G.REPUBLIC].martial_law),
                         (1, 2, 0))
        self.assertEqual(rules[G.FUNDAMENTALISM].science_cap, 0.5)
        self.assertEqual(civilopedia.tithes(True, True, True), 9)
        self.assertEqual(civilopedia.tithes(True, True, False, oracle=True, electronics=True), 8)
        self.assertEqual(civilopedia.tithes(False, False, False, communism=True, michelangelo=True), 3)
        self.assertTrue(Moods(1, 0, 1, 1).in_disorder)                   # an angry citizen counts twice
        self.assertFalse(Moods(2, 3, 2, 0).in_disorder)
        self.assertTrue(civilopedia.celebrates(5, 3, 0, 0))
        self.assertFalse(civilopedia.celebrates(5, 2, 0, 0) or civilopedia.celebrates(5, 4, 1, 0))
        self.assertFalse(civilopedia.celebrates(2, 2, 0, 0))             # too small

    def test_a_spaceships_physics(self):
        from civ2bot import space
        self.assertEqual(space.ship_mass(5, 0, 0), 500)
        self.assertAlmostEqual(space.flight_years(500, 0), 28.0)         # as the game's report has it
        self.assertAlmostEqual(space.flight_years(space.ship_mass(15, 2, 3), 1), (1500 + 800 + 4800) * 5.6 / 1100)
        # without Fusion Power a third slower (d8l5: 15 structurals, 3+3 components, a module set - 21.0 years)
        self.assertAlmostEqual(space.flight_years(space.ship_mass(5, 0, 0), 0, fusion=False), 37.5)
        self.assertAlmostEqual(space.flight_years(space.ship_mass(15, 6, 3), 3, fusion=False), 21.0, delta=0.05)
        self.assertEqual(space.FRAME_STRUCTURALS[1][0], 15)
        self.assertEqual(space.success_chance(1, 1, 1), 1.0)
        self.assertEqual(space.success_chance(2, 1, 1), 0.5 * (2 / 3))
        self.assertEqual(space.success_chance(0, 0, 0), 0.0)

    def test_the_air_rules(self):
        from civ2bot.world import City, Clock, World
        fighter = self.kind("Fighter", 4, 3, 2, 2, 10, Domain.AIR, frozenset({Ability.ATTACKS_AIR}), range_=1)
        bomber = self.kind("Bomber", 12, 1, 2, 2, 8, Domain.AIR, range_=2)
        missile = self.kind("Cruise Msl.", 18, 0, 1, 3, 12, Domain.AIR, frozenset({Ability.DESTROYED_AFTER_ATTACK}), 1)
        self.assertTrue(civilopedia.round_trip(fighter, 10, 4, 5))               # out, strike, back: 10 moves
        self.assertFalse(civilopedia.round_trip(fighter, 10, 4, 5, margin=1))
        self.assertTrue(civilopedia.round_trip(bomber, 16, 7, 7))                 # the strike ends its first turn
        self.assertFalse(civilopedia.round_trip(bomber, 16, 8, 0))
        self.assertTrue(civilopedia.round_trip(missile, 12, 11, 99))              # spent: no way home
        self.assertEqual((civilopedia.air_reach(fighter), civilopedia.air_reach(bomber)), (5, 7))
        self.assertEqual(civilopedia.air_reach(self.kind("Legion", 4, 2)), 0)
        carrier = UnitType(5, "Carrier", Domain.SEA, 5, 0, 1, 9, 4, 2, 160, 2, None, None,
                           frozenset({Ability.CARRIES_AIR}), True)
        at_sea, rome = Position(34, 20), City("Rome", Position(20, 20), 3, carrier, 0, 0)
        field = MapTile(Position(26, 20), Terrain.PLAINS, False, frozenset({Improvement.AIRBASE}))
        mine = [Unit(1, carrier, at_sea, False, 0, UnitOrders.NONE, None),
                Unit(2, fighter, at_sea, False, 0, UnitOrders.NONE, None)]
        w = World(Clock(1, 0), 1, WorldMap(60, 40, {field.position: field}), tuple(mine), (rome,), (), (), ())
        self.assertEqual(civilopedia.air_bases(w), {rome.position, field.position, at_sea})
        self.assertEqual(civilopedia.air_bases(w, occupied={field.position}), {rome.position, at_sea})
        full = replace(w, units=w.units + (Unit(3, fighter, at_sea, False, 0, UnitOrders.NONE, None),))
        self.assertEqual(civilopedia.carriers_with_room(full), frozenset())

    def test_a_unit_types_rules(self):
        from civ2bot.rulebook import Ability
        fighter = self.kind("Fighter", 4, 3, 2, 2, 10, Domain.AIR, frozenset({Ability.ATTACKS_AIR}), range_=1)
        missile = self.kind("Cruise Msl.", 18, 0, 1, 3, 12, Domain.AIR, frozenset({Ability.DESTROYED_AFTER_ATTACK}), 1)
        bomber = self.kind("Bomber", 12, 1, 2, 2, 8, Domain.AIR, range_=2)
        self.assertEqual((fighter.fuel, bomber.fuel, self.kind("Legion", 4, 2).fuel), (10, 16, None))
        self.assertTrue(fighter.attacks_air and not bomber.attacks_air)
        self.assertTrue(missile.is_missile and not fighter.is_missile)


class DiplomacyTextTest(unittest.TestCase):
    def test_foreign_minister_rows(self):
        m = _ROW.match("Shogun Tokugawa of the Japanese (Enthusiastic, Peace, 264 Gold)")
        self.assertEqual((m["leader"], m["people"], m["attitude"], m["treaty"], m["rest"]),
                         ("Shogun Tokugawa", "Japanese", "Enthusiastic", "Peace", "264 Gold"))
        self.assertEqual(_ROW.match("King Genghis Khan of the Mongols (Cordial, Peace, No Embassy)")["rest"], "No Embassy")
        contact_only = _ROW.match("King Genghis Khan of the Mongols (Cordial, 405 Gold)")   # no treaty word
        self.assertEqual((contact_only["people"], contact_only["treaty"], contact_only["rest"]), ("Mongols", None, "405 Gold"))

    def test_emissary_titles(self):
        m = _TITLE.match("Enthusiastic Japanese Emissary")
        self.assertEqual((m["mood"], m["people"]), ("Enthusiastic", "Japanese"))
        self.assertIsNone(_TITLE.match("Foreign Minister"))

    def test_intelligence_report(self):
        from types import SimpleNamespace
        from civ2bot.dev.rules_fixture import RULES, A, N
        r = ForeignOffice(SimpleNamespace(rulebook=RULES, town_lookup=lambda: Town))._report([  # type: ignore[arg-type]
            "FOREIGN MINISTER - Intelligence Report", "Shogun Tokugawa of the Japanese (Enthusiastic, Peace)",
            "Rational Civilized Perfectionist ", "Government:   Monarchy  Capital:   Kyoto",
            "Treasury:   264 Gold  Researching:   Monotheism", "At WAR with Emperor Frederick of the Germans",
            "Alphabet  Literacy  Seafaring", "Bronze Working  Map Making"])
        self.assertEqual((r.leader, r.people, r.government, r.capital, r.gold, r.researching),
                         ("Shogun Tokugawa", N("Japanese"), Government.MONARCHY, Town("Kyoto"), 264, A["Monotheism"]))
        self.assertEqual((r.attitude, r.treaty), (Attitude.ENTHUSIASTIC, Treaty.PEACE))
        self.assertEqual([(f.treaty, f.leader, f.people) for f in r.foreign_relations],
                         [(Treaty.WAR, "Emperor Frederick", N("Germans"))])
        self.assertEqual(r.advances, tuple(A[n] for n in ("Alphabet", "Bronze Working", "Literacy", "Map Making", "Seafaring")))
        # no treaty at all: the head shows the attitude alone (the replay of b237's Romans, "(Neutral)")
        none = ForeignOffice(SimpleNamespace(rulebook=RULES, town_lookup=lambda: Town))._report([  # type: ignore[arg-type]
            "FOREIGN MINISTER - Intelligence Report", "Mr. Caesar of the Romans (Neutral)", "Civilized Expansionist ",
            "Government:   Anarchy  Capital:   Rome", "Treasury:   362 Gold  Researching:   Espionage"])
        self.assertEqual((none.attitude, none.treaty, none.capital, none.government),
                         (Attitude.NEUTRAL, None, Town("Rome"), Government.ANARCHY))

    def test_choosing_a_line_by_fragment(self):
        a = Audience("Japanese", Attitude.CORDIAL, (), "", ('"Have a proposal to make..."', '"Wish to offer you a gift..."'), "DIPLOMACY")
        self.assertEqual(a.choice("gift"), '"Wish to offer you a gift..."')
        with self.assertRaises(PlanRejected):
            a.choice("to")
        self.assertTrue(Audience("Japanese", None, (), "", (), "").is_over)


class FakeServer:
    """A pretend bot server: replies according to `script` (one list per connection of (expected command, reply | None = close))."""

    def __init__(self, script: "list[list[tuple[str, bytes | None]]]") -> None:
        import socket
        import threading
        self.seen: list[str] = []
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(4)
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._serve, args=(script,), daemon=True).start()

    def _serve(self, script: "list[list[tuple[str, bytes | None]]]") -> None:
        for connection in script:
            conn, _ = self._sock.accept()
            reader = conn.makefile("rb")
            for _expected, reply in connection:
                line = reader.readline().decode().strip()
                self.seen.append(line)
                if reply is None:
                    break
                conn.sendall(reply)
            conn.close()
        self._sock.close()


class ClientRecoveryTest(unittest.TestCase):
    def test_a_query_is_asked_again_after_reconnecting(self):
        from civ2bot import Civ2Client
        server = FakeServer([[("PING", b"OK civ2bot 1\n"), ("DIALOG", None)], [("DIALOG", b"OK 7 1 MAINMENU\n")]])
        client = Civ2Client(port=server.port, timeout=2)
        self.addCleanup(client.close)
        self.assertEqual(client.ping(), "civ2bot 1")
        self.assertEqual(client.dialog(), (7, 1, "MAINMENU"))           # the server closed; the client reconnected and asked again
        self.assertEqual(server.seen, ["PING", "DIALOG", "DIALOG"])

    def test_input_is_never_repeated(self):
        from civ2bot import Civ2Client, Civ2Error
        server = FakeServer([[("KEY d", None)], [("PING", b"OK civ2bot 1\n")]])
        client = Civ2Client(port=server.port, timeout=2)
        self.addCleanup(client.close)
        with self.assertRaises(Civ2Error):
            client.key(0x0D)                                             # another Enter could mean Cancel
        self.assertEqual(client.ping(), "civ2bot 1")                     # ... but the connection is usable again
        self.assertEqual(server.seen, ["KEY d", "PING"])

    def test_a_reply_cut_short_does_not_leave_the_protocol_out_of_step(self):
        from civ2bot import Civ2Client, Civ2Error
        server = FakeServer([[("MENU", b"OK 3\n0 1 - Game\n")], [("PING", b"OK civ2bot 1\n")]])
        client = Civ2Client(port=server.port, timeout=2)
        self.addCleanup(client.close)
        with self.assertRaises(Civ2Error):
            client.menu()                                                # three lines promised, one came
        self.assertEqual(client.ping(), "civ2bot 1")

    def test_a_vanished_server_is_a_civ2error(self):
        from civ2bot import Civ2Client, Civ2Error
        server = FakeServer([[("PING", b"OK civ2bot 1\n")]])
        client = Civ2Client(port=server.port, timeout=1)
        self.addCleanup(client.close)
        client.ping()
        for _ in range(2):
            with self.assertRaises(Civ2Error):
                client.ping()


class WaitingDialogTest(unittest.TestCase):
    def test_cancel_only_waits_are_not_decisions(self):
        from civ2bot.decisions import is_waiting_dialog
        self.assertTrue(is_waiting_dialog("WAITINGFORSERVER", ["Cancel"]))
        self.assertTrue(is_waiting_dialog("WAITINGONJOIN", ("Cancel",)))
        self.assertTrue(is_waiting_dialog("PARLEYWAITING", ["Cancel"]))
        self.assertFalse(is_waiting_dialog("OURTURNTOMOVE", ["OK"]))
        self.assertFalse(is_waiting_dialog("WAITSOMETHING", ["OK", "Cancel"]))


class BotBaseTest(unittest.TestCase):
    """BotBase's routing and safe answers, against a stand-in for the game."""

    def bot(self, turn: int = 5, cities: tuple[str, ...] = ()) -> "tuple[object, list[dict[str, object]]]":
        from types import SimpleNamespace
        from civ2bot.botkit import BotBase, BotTopic
        from civ2bot.world import Clock
        answers: list[dict[str, object]] = []
        calls: list[str] = []
        player = SimpleNamespace(
            decisions=SimpleNamespace(decide=lambda d, **kw: answers.append({"topic": d.topic, **kw}),
                                      pending=lambda: None),
            world=SimpleNamespace(clock=lambda: Clock(turn, -3000)),
            view=SimpleNamespace(my_cities=lambda: [SimpleNamespace(name=n, index=i, x=2 * i, y=0)
                                                    for i, n in enumerate(cities)]),
            active_unit=lambda: SimpleNamespace(id=7),
            units=SimpleNamespace(active=lambda: SimpleNamespace(unit=SimpleNamespace(id=7, kind="Settlers"))),
            dialog=lambda: None,
            options=lambda name: {"Tutorial help.": False, "Instant advice.": False},
            turn=SimpleNamespace(close_city=lambda: calls.append("close_city"), end_turn=lambda: calls.append("end_turn")))
        bot = BotBase(player, "t", BotTopic)  # type: ignore[arg-type]
        bot.calls = calls  # type: ignore[attr-defined]
        return bot, answers

    def test_a_unit_brought_up_again_and_again_ends_the_turn_then_climbs(self) -> None:
        """The default unit loop: a unit put to rest that the game keeps bringing up gets End Player Turn after its
        limit and STUCK_AFTER more asks, HELD_UP_END_TURNS rounds; then the unstick steps (paced by time)."""
        from types import SimpleNamespace
        from unittest import mock
        from fractions import Fraction
        from civ2bot import botkit
        bot, _ = self.bot()
        p = bot.p  # type: ignore[attr-defined]
        ended: list[str] = []
        p.end_turn = lambda: ended.append("end")
        p.units = SimpleNamespace(commit=lambda plan: ended.append("rest"), plan=lambda a: SimpleNamespace(
            order=lambda o: o))
        bot.network_game = False  # type: ignore[attr-defined]
        unit = Unit(7, U("Warriors"), Position(4, 4), False, 0, UnitOrders.FORTIFIED, None)
        active = ActiveUnit(unit, (Order("Fortify", "f"),), 5, moves_left=Fraction(1))
        limit = botkit.ask_limit(unit.kind)
        unstuck: list[int | None] = []
        with mock.patch.object(botkit.time, "sleep"), \
                mock.patch.object(botkit.BotBase, "unstick", lambda self, reason, step=None: unstuck.append(step)):
            for _ in range(limit + botkit.STUCK_AFTER):
                bot.on_unit(active)  # type: ignore[attr-defined]
            self.assertEqual(ended, ["rest"] * (limit + botkit.STUCK_AFTER))
            bot.on_unit(active)  # type: ignore[attr-defined]
            self.assertEqual(ended[-1], "end")
            bot.held_up[7] = (0.0, 0)  # type: ignore[attr-defined]       # the ladder begun long ago
            for _ in range(botkit.HELD_UP_END_TURNS + 1):
                bot.on_unit(active)  # type: ignore[attr-defined]
        self.assertTrue(unstuck)
        bot.forget_unit_asks()  # type: ignore[attr-defined]
        self.assertEqual((bot.actions, bot.held_up), ({}, {}))  # type: ignore[attr-defined]

    def test_a_go_to_comes_back_typed_and_the_drags_are_tallied(self) -> None:
        from types import SimpleNamespace
        from civ2bot import botkit
        from civ2bot.units import HoldMissed, NoPath, NotTaken
        bot, _ = self.bot()
        p = bot.p  # type: ignore[attr-defined]
        results: list[object] = []
        plan = SimpleNamespace(go_to=lambda t: "drag", go_to_city=lambda t: "list")
        p.units = SimpleNamespace(plan=lambda a: plan, commit=lambda what: results.pop(0))
        bot.answer_pending = lambda: results.append("answered")  # type: ignore[attr-defined]

        def went(*r: object, by_list: bool = False) -> "botkit.GoToOutcome":
            results[:0] = list(r)
            return bot.go_to_target(None, Position(3, 3), 100, by_list=by_list)  # type: ignore[attr-defined]
        done = SimpleNamespace(complete=True, why=None, by=None)
        self.assertIs(went(done).end, botkit.GoToEnd.TAKEN)
        listed = went(done, by_list=True)
        self.assertEqual((listed.end, listed.dragged), (botkit.GoToEnd.TAKEN, False))
        asked = went(SimpleNamespace(complete=False, why=None, by=object()))
        self.assertIs(asked.end, botkit.GoToEnd.INTERRUPTED)
        self.assertEqual(results, ["answered"])
        results.clear()
        self.assertIs(went(SimpleNamespace(complete=False, why=HoldMissed(Position(3, 3)), by=None)).end,
                      botkit.GoToEnd.MISSED)
        self.assertIs(went(SimpleNamespace(complete=False, why=NoPath(Position(3, 3)), by=None)).end,
                      botkit.GoToEnd.NO_PATH)
        self.assertFalse(bot.drag_failing(100))  # type: ignore[attr-defined]
        for _ in range(botkit.DRAG_STREAK):
            went(SimpleNamespace(complete=False, why=NotTaken(Position(3, 3)), by=None))
        self.assertTrue(bot.drag_failing(100))  # type: ignore[attr-defined]
        self.assertFalse(bot.drag_failing(101))  # type: ignore[attr-defined]   # one try a turn

    def test_a_stuck_bot_climbs_the_steps_and_leaves_at_the_top(self) -> None:
        """Each interruption while nothing moves does more; progress starts it from the bottom; the last step leaves."""
        from types import SimpleNamespace
        bot, _ = self.bot()
        done: list[str] = []
        p = bot.p  # type: ignore[attr-defined]
        p.turn.clear = lambda: done.append("clear")
        p.turn.resume_moving = lambda: done.append("resume")
        p.turn.close_city = lambda: done.append("close_city")
        p.units = SimpleNamespace(active=lambda: None)
        p.can = lambda what: True
        p.do = lambda what: done.append(what)
        bot.answer_pending = lambda: None  # type: ignore[attr-defined]
        bot.pick_a_unit = lambda: done.append("pick")  # type: ignore[attr-defined]
        for _ in range(4):
            bot.unstick("our move has gone nowhere")  # type: ignore[attr-defined]
        self.assertEqual(done, ["clear", "close_city", "resume", "pick", "End Player Turn"])
        with self.assertRaises(SystemExit):
            bot.unstick("still")  # type: ignore[attr-defined]
        bot.heartbeat.progressed += 1  # type: ignore[attr-defined]   # the game moved on: from the bottom again
        done.clear()
        bot.unstick("again")  # type: ignore[attr-defined]
        self.assertEqual(done, ["clear"])
        # a bot counting its own tries names the step, whatever the heartbeat's count says (a unit held up that End
        # Player Turn does not get past: every press is progress by that count)
        done.clear()
        bot.heartbeat.progressed += 1  # type: ignore[attr-defined]
        bot.unstick("held up", step=3)  # type: ignore[attr-defined]
        self.assertEqual(done, ["End Player Turn"])
        with self.assertRaises(SystemExit):
            bot.unstick("held up", step=9)  # type: ignore[attr-defined]

    def test_a_read_waits_for_a_question_that_came_up_meanwhile(self) -> None:
        """b389: OURTURNTOMOVE came up after the pending questions were answered and the Foreign Minister was refused;
        after_pending answers it and asks again, and raises the refusal only after its last try."""
        from civ2bot.plans import DecisionPending
        bot, _ = self.bot()
        answered: list[int] = []
        bot.answer_pending = lambda: answered.append(1)  # type: ignore[attr-defined]
        refusals = [DecisionPending("the game is waiting for OURTURNTOMOVE")]

        def read() -> str:
            if refusals:
                raise refusals.pop()
            return "relations"
        self.assertEqual(bot.after_pending(read), "relations")  # type: ignore[attr-defined]
        self.assertEqual(len(answered), 2)

        def never() -> str:
            raise DecisionPending("still waiting")
        with self.assertRaises(DecisionPending):
            bot.after_pending(never, tries=2)  # type: ignore[attr-defined]
        # b549 s3: the question met on the way (the city window's rename), not only before it
        from civ2bot.client import QuestionPending
        met = [QuestionPending("the game is waiting for a decision (OURTURNTOMOVE): a click on the map would bury it")]

        def rename() -> str:
            if met:
                raise met.pop()
            return "renamed"
        self.assertEqual(bot.after_pending(rename), "renamed")  # type: ignore[attr-defined]

    def test_the_questions_are_answered_until_none_is_left(self) -> None:
        """b381 t485: seven caravans done at the turn's start put up 14 questions, four answered a call, and the reads
        between were refused 700 times in the match. The queue is drained; a question that stays after its answer is
        left after PENDING_REPEATS."""
        from unittest import mock
        from civ2bot.decisions import Decision, DecisionKind
        bot, _ = self.bot()

        def ask(n: int) -> Decision:
            return Decision(DecisionKind.CHOICE, "CARACONFIRM", "", (f"city {n}",), ("Confirmed.",), 0, (), {}, None, {})
        queue = [ask(n) for n in range(14)]
        seen: list[str] = []
        bot.p.decisions.pending = lambda: queue[0] if queue else None  # type: ignore[attr-defined]
        bot.on_decision = lambda d: (seen.append(d.text[0]), queue.pop(0))  # type: ignore[attr-defined]
        with mock.patch("civ2bot.botkit.time.sleep"):
            bot.answer_pending()  # type: ignore[attr-defined]
            self.assertEqual(len(seen), 14)
            stuck = ask(99)
            bot.p.decisions.pending = lambda: stuck  # type: ignore[attr-defined]
            bot.on_decision = lambda d: seen.append("again")  # type: ignore[attr-defined]
            bot.answer_pending()  # type: ignore[attr-defined]
        self.assertEqual(seen.count("again"), bot.PENDING_REPEATS)  # type: ignore[attr-defined]

    def test_a_unit_is_picked_when_none_is_active_in_our_idle_turn(self) -> None:
        """After a Disband the game sometimes activates no other unit (b022): a minute at rest in our move, and the bot
        clicks a unit that awaits orders, skipping one that cannot be activated."""
        from types import SimpleNamespace
        from civ2bot import botkit
        from civ2bot.client import Civ2Error
        from civ2bot.world import UnitOrders
        bot, _ = self.bot()
        tried: list[int] = []

        def activate(u: object) -> None:
            tried.append(u.id)  # type: ignore[attr-defined]
            if u.id == 1:  # type: ignore[attr-defined]
                raise Civ2Error("no moves left")
        units = [SimpleNamespace(id=i, kind="Musketeers", orders=o)
                 for i, o in ((0, UnitOrders.FORTIFIED), (1, UnitOrders.NONE), (2, UnitOrders.NONE))]
        p = bot.p  # type: ignore[attr-defined]
        p._raw = SimpleNamespace(game=lambda: SimpleNamespace(current_civ=3, human_civ=3))
        p.client = SimpleNamespace(idle_ms=lambda: 9000, changes=lambda: 1)
        p.turn = SimpleNamespace(handed_over=lambda: False)               # our End not pressed yet
        p.units = SimpleNamespace(activate=activate)
        p.world.survey = lambda with_map=True: SimpleNamespace(units=units)
        bot._observe(50)  # type: ignore[attr-defined]              # the round's look: our move
        self.assertFalse(bot._idle_in_our_turn())  # type: ignore[attr-defined]   # the first look starts the clock
        bot.idle_in_our_turn_since -= botkit.OUR_TURN_IDLE  # type: ignore[attr-defined]
        self.assertTrue(bot._idle_in_our_turn())  # type: ignore[attr-defined]
        bot.pick_a_unit()  # type: ignore[attr-defined]
        self.assertEqual(tried, [1, 2])
        p._raw = SimpleNamespace(game=lambda: SimpleNamespace(current_civ=4, human_civ=3))   # another's move
        bot._observe(50)  # type: ignore[attr-defined]
        self.assertFalse(bot._idle_in_our_turn())  # type: ignore[attr-defined]

    def test_our_people_destroyed_is_known_without_a_game_to_read(self) -> None:
        """In the main menu the game has no civilizations to read: the people seen at the turn's start decides."""
        from civ2bot.events import CivilizationDestroyed
        bot, _ = self.bot()
        from civ2bot.dev.rules_fixture import N
        bot.our_people = N("Babylonian")  # type: ignore[attr-defined]
        bot.last_word = CivilizationDestroyed("DESTROYED", people=N("Babylonian"), destroyed_by=N("Sioux"))  # type: ignore[attr-defined]
        self.assertTrue(bot._ended_for_us())  # type: ignore[attr-defined]
        bot.last_word = CivilizationDestroyed("DESTROYED", people=N("Greek"), destroyed_by=N("Sioux"))  # type: ignore[attr-defined]
        self.assertFalse(bot._ended_for_us())  # type: ignore[attr-defined]

    def test_a_city_gone_since_the_last_turn_is_noticed_without_a_notice(self):
        """A city of one is razed when taken, and the game names it in no message: the list of cities tells."""
        from types import SimpleNamespace
        from civ2bot.world import Position
        bot, _ = self.bot(cities=("Berlin", "Leipzig", "Munich"))
        lost: list[tuple[Position, ...]] = []
        bot.on_cities_lost = lambda at: lost.append(at)  # type: ignore[attr-defined]
        bot.notice_lost_cities()  # type: ignore[attr-defined]
        self.assertEqual(lost, [])                      # the first look only learns what is held
        bot.p.view = SimpleNamespace(my_cities=lambda: [SimpleNamespace(name="Berlin", index=0, x=0, y=0)])  # type: ignore[attr-defined]
        bot.notice_lost_cities()  # type: ignore[attr-defined]
        self.assertEqual(lost, [(Position(2, 0), Position(4, 0))])

    def test_cities_of_a_later_turn_are_not_lost_when_the_game_goes_back(self):
        """b773 seat 1: resumed from the t425 save after playing t429, the city founded at t426 is not there - and
        not lost."""
        from types import SimpleNamespace
        from civ2bot.world import Position
        bot, _ = self.bot(cities=("Berlin", "Leipzig", "Munich"))
        lost: list[tuple[Position, ...]] = []
        bot.on_cities_lost = lambda at: lost.append(at)  # type: ignore[attr-defined]
        bot.turn_started = 429  # type: ignore[attr-defined]
        bot.notice_lost_cities()  # type: ignore[attr-defined]
        bot.p.view = SimpleNamespace(my_cities=lambda: [SimpleNamespace(name="Berlin", index=0, x=0, y=0)])  # type: ignore[attr-defined]
        bot.turn_started = 425  # type: ignore[attr-defined]
        bot.notice_lost_cities()  # type: ignore[attr-defined]
        self.assertEqual(lost, [])
        bot.p.view = SimpleNamespace(my_cities=lambda: [])  # type: ignore[attr-defined]
        bot.turn_started = 426  # type: ignore[attr-defined]
        bot.notice_lost_cities()  # type: ignore[attr-defined]
        self.assertEqual(lost, [(Position(0, 0),)])     # from there on, counted as ever

    @staticmethod
    def decision(topic: str, options: tuple[str, ...] = (), suggested: str | None = None) -> "object":
        from civ2bot.decisions import Decision, DecisionKind
        return Decision(DecisionKind.CHOICE, topic, "", (), options, 0, ("OK",), {}, suggested, {})

    def test_a_world_retired_before_the_first_turn_is_not_the_end(self):
        """The referee retires a start that placed too few peoples and makes another: the retirement's screens are
        the referee's, and the bot waits for the new world instead of stopping."""
        from types import SimpleNamespace
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        bot.p.windows = lambda: []  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(closing_score=lambda: self.fail("the referee's screens were answered"))  # type: ignore[attr-defined]
        bot.step(Attention.GAME_OVER)  # type: ignore[attr-defined]
        self.assertEqual((bot.set_up_anew, bot.game_over), (True, False))  # type: ignore[attr-defined]

    def test_a_game_loaded_at_its_end_is_over_at_our_first_turn(self):
        """A reprise from a save at or past the game's end (pass 112 (iv)): GAME_OVER before our first turn is the
        game's real end, not a world retired at its opening - the bot reads the closing screens and is done."""
        from types import SimpleNamespace
        from civ2bot.lobby import FinalScore
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        bot.first_turn_seen = 470  # type: ignore[attr-defined]
        bot.p.windows = lambda: []  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(closing_score=lambda: FinalScore(("Score 40",), 40, 2))  # type: ignore[attr-defined]
        bot.step(Attention.GAME_OVER)  # type: ignore[attr-defined]
        self.assertEqual((bot.set_up_anew, bot.game_over), (False, True))  # type: ignore[attr-defined]
        bot, _ = self.bot()                             # the same at a new world's opening: retired, not over
        bot.first_turn_seen = 1  # type: ignore[attr-defined]
        bot.p.windows = lambda: []  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(closing_score=lambda: self.fail("the referee's screens were answered"))  # type: ignore[attr-defined]
        bot.step(Attention.GAME_OVER)  # type: ignore[attr-defined]
        self.assertEqual((bot.set_up_anew, bot.game_over), (True, False))  # type: ignore[attr-defined]

    def test_a_game_started_again_is_not_the_end(self):
        """supervise revived the seat's game: a new process, its main menu - the bot waits to be joined again."""
        from types import SimpleNamespace
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        bot.turns_begun, bot.game_pid = 40, 100  # type: ignore[attr-defined]
        bot.p.client = SimpleNamespace(ping=lambda: "civ2bot 1.1 pid=207 editbox=exe cpufix=ours clients=2")  # type: ignore[attr-defined]
        bot.p.windows = lambda: []  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(closing_score=lambda: self.fail("taken for the game's end"))  # type: ignore[attr-defined]
        bot.step(Attention.GAME_OVER)  # type: ignore[attr-defined]
        self.assertEqual((bot.seat_lost, bot.game_over, bot.game_pid), (True, False, 207))  # type: ignore[attr-defined]

    def test_the_game_ending_after_a_turn_played_is_the_end(self):
        from types import SimpleNamespace
        from civ2bot.lobby import FinalScore
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        bot.turns_begun = 3  # type: ignore[attr-defined]
        bot.p.windows = lambda: []  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(closing_score=lambda: FinalScore(("Score 40",), 40, 2))  # type: ignore[attr-defined]
        bot.step(Attention.GAME_OVER)  # type: ignore[attr-defined]
        self.assertEqual((bot.set_up_anew, bot.game_over), (False, True))  # type: ignore[attr-defined]

    def test_a_journey_that_goes_nowhere_is_called_off(self):
        bot, answers = self.bot()
        ask = self.decision("LONGMOVE", ("Yes, continue", "No, cancel orders"))
        for _ in range(bot.LONG_MOVE_TRIES + 1):  # type: ignore[attr-defined]
            bot.on_decision(ask)  # type: ignore[attr-defined]
        self.assertEqual([int(a["option"]) for a in answers], [0, 0, 0, 1])

    def test_city_news_continues_and_the_council_is_declined(self):
        bot, answers = self.bot()
        news, council = ("Zoom to City", "Continue"), ("Consult High Council", "No thanks")
        bot.on_decision(self.decision("CITYBUILT", news))  # type: ignore[attr-defined]
        bot.on_decision(self.decision("COUNCILTIME", council))  # type: ignore[attr-defined]
        self.assertEqual([opts[a["option"]] for opts, a in zip((news, council), answers)], ["Continue", "No thanks"])

    def test_a_new_city_does_not_take_a_name_we_already_have(self):
        bot, answers = self.bot(cities=("Rome", "Veii", "Rome"))
        bot.on_decision(self.decision("NAMECITY", suggested="Rome"))  # type: ignore[attr-defined]
        bot.on_decision(self.decision("NAMECITY", suggested="Veii"))  # type: ignore[attr-defined]
        self.assertEqual(answers, [{"topic": "NAMECITY", "text": "New Rome"}, {"topic": "NAMECITY"}])

    def test_the_tutorial_and_instant_advice_are_turned_off_once(self):
        """A settler on a field to irrigate brought the tutorial's box back 120 times in one turn."""
        bot, _ = self.bot()
        set_to: list[dict[str, bool]] = []
        bot.p.options = lambda name: {"Tutorial help.": True, "Instant advice.": True, "Music": True}  # type: ignore[attr-defined]
        bot.p.set_options = lambda name, wanted: set_to.append(wanted)  # type: ignore[attr-defined]
        bot.quiet_the_game()  # type: ignore[attr-defined]
        bot.quiet_the_game()  # type: ignore[attr-defined]
        self.assertEqual(set_to, [{"Tutorial help.": False, "Instant advice.": False}])

    def test_the_turn_starts_once_and_is_ended_once(self):
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        started: list[int] = []
        bot.on_turn_start = lambda: started.append(1)  # type: ignore[attr-defined]
        bot.step(Attention.END_OF_TURN)  # type: ignore[attr-defined]
        self.assertEqual(started, [1])
        self.assertNotIn("end_turn", bot.calls)  # type: ignore[attr-defined]
        bot.step(Attention.END_OF_TURN)  # type: ignore[attr-defined]
        self.assertEqual(started, [1])
        self.assertEqual(bot.calls.count("end_turn"), 1)  # type: ignore[attr-defined]

    def test_a_turn_begun_while_the_loop_waited_is_the_logs_too(self):
        """The loop's round read turn 57 and waited; the game turned meanwhile, and all of turn 58's plan was logged as 57's."""
        from civ2bot import logs
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        now = bot.p.world.clock().turn  # type: ignore[attr-defined]
        said: list[int | None] = []
        bot.on_turn_start = lambda: said.append(logs.turn())  # type: ignore[attr-defined]
        with logs.captured():
            logs.set_turn(now - 1)
            bot.step(Attention.END_OF_TURN)  # type: ignore[attr-defined]
        self.assertEqual(said, [now])

    def test_the_end_of_turn_is_reckoned_once_while_the_others_play(self):
        """A network game's End of Turn prompt stands until every player has ended: pressed again, but the turn's end
        (on_end_of_turn, the memory written) once - unless something was done meanwhile."""
        from civ2bot.turn import Attention
        bot, _ = self.bot()
        ended: list[int] = []
        bot.on_end_of_turn = lambda: ended.append(1)  # type: ignore[attr-defined]
        for _ in range(3):
            bot.step(Attention.END_OF_TURN)  # type: ignore[attr-defined]
        self.assertEqual(len(ended), 1)
        self.assertEqual(bot.calls.count("end_turn"), 2)  # type: ignore[attr-defined]   # the first round starts the turn
        bot.ended_turn = -1  # type: ignore[attr-defined]                                   # as a decision answered does
        bot.step(Attention.END_OF_TURN)  # type: ignore[attr-defined]
        self.assertEqual(len(ended), 2)

    def test_ending_the_turn_closes_a_city_window_left_open(self):
        """The game will not go on past an open city window ("You must close the City Window before the game can
        proceed"): the turn domain closes it itself, for any caller."""
        from types import SimpleNamespace
        from civ2bot.turn import Attention, TurnKeeper
        keeper = TurnKeeper(None)  # type: ignore[arg-type]
        done: list[str] = []
        keeper.close_city = lambda: done.append("close_city")  # type: ignore[method-assign]
        keeper.attention = lambda: Attention.END_OF_TURN  # type: ignore[method-assign]
        keeper._p = SimpleNamespace(end_turn=lambda: done.append("end_turn"))  # type: ignore[assignment]
        keeper.end_turn()
        self.assertEqual(done, ["close_city", "end_turn"])

    def test_the_loop_matches_on_situations_with_their_payload(self) -> None:
        """One object per round, with what the bot needs: the unit up, the decision asked - and the hooks get them."""
        from types import SimpleNamespace
        from civ2bot.turn import Asked, Attention, EndOfTurn, Told, UnitUp, Waiting, situation_of
        bot, answers = self.bot()
        seen: list[str] = []
        bot.on_unit = lambda active: seen.append(f"unit {active.unit.id}")  # type: ignore[attr-defined]
        bot.on_decision = lambda d: seen.append(f"decision {d.topic}")  # type: ignore[attr-defined]
        bot.turn_started = 5  # type: ignore[attr-defined]                 # the turn is begun: no start_turn
        p = bot.p  # type: ignore[attr-defined]
        s = situation_of(p, Attention.UNIT)
        self.assertIsInstance(s, UnitUp)
        bot.act(s)  # type: ignore[attr-defined]
        p.decisions.pending = lambda: self.decision("CITYBUILT", ("Zoom to City", "Continue"))
        asked = situation_of(p, Attention.DECISION)
        self.assertIsInstance(asked, Asked)
        bot.act(asked)  # type: ignore[attr-defined]
        from dataclasses import replace
        from civ2bot.decisions import DecisionKind
        p.decisions.pending = lambda: replace(self.decision("FOUNDED", ()), kind=DecisionKind.NOTICE)
        told = situation_of(p, Attention.DECISION)
        self.assertIsInstance(told, Told)
        bot.act(told)  # type: ignore[attr-defined]
        p.decisions.pending = lambda: None
        self.assertIsInstance(situation_of(p, Attention.DECISION), Waiting)   # the question went: nothing to do
        self.assertIsInstance(situation_of(p, Attention.END_OF_TURN), EndOfTurn)
        self.assertEqual(seen, ["unit 7", "decision CITYBUILT", "decision FOUNDED"])

    def test_a_lost_seat_waits_without_recursing(self) -> None:
        """b046's seventh seat: act() handed itself SeatLost and SeatLost handed it back, a thousand levels deep."""
        from types import SimpleNamespace
        from unittest import mock
        from civ2bot.turn import Attention, SeatLost, Waiting
        bot, _ = self.bot()
        bot.seat_lost = True  # type: ignore[attr-defined]
        bot.p.lobby = SimpleNamespace(in_game=lambda: False)  # type: ignore[attr-defined]
        with mock.patch("civ2bot.botkit.time.sleep") as nap:
            bot.act(Waiting(Attention.WAITING))  # type: ignore[attr-defined]
            bot.act(SeatLost(Attention.WAITING))  # type: ignore[attr-defined]
        self.assertEqual(nap.call_count, 2)
        self.assertTrue(bot.seat_lost)  # type: ignore[attr-defined]

    def test_a_plan_the_game_interrupted_is_tried_again(self):
        from civ2bot import Civ2Error
        from civ2bot.turn import Attention
        bot, _ = self.bot()

        def interrupted() -> None:
            raise Civ2Error("a dialog came up")
        bot.on_turn_start = interrupted  # type: ignore[attr-defined]
        with self.assertRaises(Civ2Error):
            bot.step(Attention.UNIT)  # type: ignore[attr-defined]
        self.assertEqual(bot.turn_started, -1)  # type: ignore[attr-defined]


class CityButtonsTest(unittest.TestCase):
    def test_proceed_and_auto_off_stand_for_exit_and_change(self) -> None:
        """b632 s1 t466: the city window the game opened itself had Proceed where Exit stands, and the bot left four
        times running on a KeyError turned refusal; a city on automatic builds shows Auto Off for Change."""
        from civ2bot.player import AUTO_BUILD, city_button_hwnds
        from civ2bot.words import Line
        shown = {Line.BUY: 1, AUTO_BUILD: 2, Line.PROCEED: 3}
        out = city_button_hwnds(shown)
        self.assertEqual((out[Line.CHANGE], out[Line.EXIT]), (2, 3))
        plain = city_button_hwnds({Line.CHANGE: 5, Line.EXIT: 6})
        self.assertEqual((plain[Line.CHANGE], plain[Line.EXIT]), (5, 6))


class CityHandleTest(unittest.TestCase):
    """A city is named by its tile, a snapshot of it, or its name - and a name two cities share points at neither."""

    def player(self, *cities: "tuple[str, int, int]") -> "object":
        from types import SimpleNamespace
        from civ2bot.player import Player
        mine = [SimpleNamespace(name=n, index=i, x=x, y=y) for i, (n, x, y) in enumerate(cities)]
        fake = SimpleNamespace(view=SimpleNamespace(my_cities=lambda: mine))
        fake.own_city = lambda city, at=None: Player.own_city(fake, city, at)  # type: ignore[arg-type]
        return fake

    def test_by_tile_by_snapshot_and_by_name(self):
        from civ2bot import Civ2Error
        from civ2bot.player import Player
        from civ2bot.world import City
        p = self.player(("Rome", 20, 20), ("Veii", 24, 20), ("Rome", 30, 20))
        self.assertEqual(Player.own_city(p, Position(30, 20)).index, 2)  # type: ignore[arg-type]
        self.assertEqual(Player.own_city(p, City("Rome", Position(20, 20), 1, T(""), 0, 0)).index, 0)  # type: ignore[arg-type]
        self.assertEqual(Player.own_city(p, "Veii").index, 1)  # type: ignore[arg-type]
        self.assertEqual(Player.own_city(p, "Rome", at=Position(30, 20)).index, 2)  # type: ignore[arg-type]
        with self.assertRaisesRegex(Civ2Error, "by its tile"):
            Player.own_city(p, "Rome")  # type: ignore[arg-type]
        with self.assertRaisesRegex(Civ2Error, "no own city at"):
            Player.own_city(p, Position(2, 2))  # type: ignore[arg-type]

    def test_a_city_list_cannot_tell_two_of_one_name_apart(self):
        p = self.player(("Rome", 20, 20), ("Veii", 24, 20), ("Rome", 30, 20))
        commander = Commander(p)  # type: ignore[arg-type]
        self.assertEqual(commander._listed_name(Position(24, 20)), ("Veii", ""))
        name, why = commander._listed_name(Position(30, 20))
        self.assertIsNone(name)
        self.assertIn("rename one", why)
        self.assertEqual(commander._listed_name("Rome"), ("Rome", ""))     # a name is passed on as given


class SpeakerTest(unittest.TestCase):
    def test_who_speaks_and_which_power_that_is(self):
        from civ2bot.decisions import Decision, DecisionKind
        from civ2bot.world import Clock, ForeignPower, World

        from civ2bot.dev.rules_fixture import RULES, N

        def asked(title: str) -> Decision:
            return Decision(DecisionKind.CHOICE, "X", title, (), (), None, ("OK",), {}, None, {}, rules=RULES)
        self.assertEqual(asked("King Frederick of the Germans (Icy)").speaker, N("Germans"))
        self.assertEqual(asked("Uncooperative Egyptian Emissary").speaker, N("Egyptians"))
        self.assertIsNone(asked("Mysterious Emissary").speaker)
        self.assertIsNone(asked("Emissary").speaker)
        # b687 s2 t291: in an audience the AI asks under its leader's title and name, no people named
        self.assertEqual(asked("Consul Gandhi").speaker, N("Indians"))
        self.assertEqual(asked("Hammurabi").speaker, N("Babylonians"))
        self.assertIsNone(asked("Consul Gandhis").speaker)
        self.assertEqual(asked("Indian Emissary").speaker, N("Indians"))
        self.assertEqual(asked("Consul Gandhi Emissary").speaker, N("Indians"))
        germans = ForeignPower(4, People(4, "Germans", "German", ""), frozenset(), None)
        w = World(Clock(1, -4000), 1, WorldMap(40, 20, {}), (), (), (), (), (germans,))
        for name in ("Germans", "German", "the germans", " GERMAN "):
            self.assertIs(w.power_named(name), germans, name)
        self.assertIsNone(w.power_named("Egyptians"))
        self.assertIsNone(w.power_named(None))


class BotPackageTest(unittest.TestCase):
    def package(self, manifest: str) -> "Path":
        import tempfile
        from pathlib import Path
        root = Path(tempfile.mkdtemp())
        (root / "bot.toml").write_text(manifest, encoding="utf-8")
        return root

    def test_manifest_is_read_without_running_code(self):
        from civ2bot.botkit import read_manifest
        root = self.package('[bot]\nname = "my-bot"\nversion = "1.2"\nentry = "bot:MyBot"\napi = "2"\n')
        (root / "bot.py").write_text("raise SystemExit('the code must not be run by read_manifest')")
        m = read_manifest(root)
        self.assertEqual((m.name, m.version, m.entry), ("my-bot", "1.2", "bot:MyBot"))

    def test_bad_manifests_are_rejected(self):
        from civ2bot.botkit import BotError, read_manifest
        for manifest in ('[bot]\nname = "../x"\nversion="1"\nentry="bot:B"\napi="1"\n',          # name as a path
                         '[bot]\nname = "x"\nversion="1"\nentry="os.system"\napi="1"\n',          # no module:Class
                         '[bot]\nname = "x"\nversion="1"\nentry="bot:B"\napi="99"\n',             # wrong API version
                         '[bot]\nname = "x"\n', "not toml ="):
            with self.assertRaises(BotError):
                read_manifest(self.package(manifest))

    def test_bundled_packages_are_valid(self):
        from pathlib import Path
        from civ2bot.botkit import read_manifest
        bots = Path(__file__).resolve().parents[3] / "bots"
        self.assertEqual({read_manifest(p).name for p in bots.iterdir() if (p / "bot.toml").is_file()},
                         {"simple", "expansion", "strategist", "template"})


class ScrollStopsTest(unittest.TestCase):
    def test_a_page_at_a_time_within_the_range(self) -> None:
        from civ2bot.advisors import scroll_stops
        self.assertEqual(scroll_stops(0, 25, 10), (10, 20))
        self.assertEqual(scroll_stops(0, 5, 10), ())

    def test_a_range_the_scroll_command_refuses_is_not_scrolled(self) -> None:
        """The Wonders window's bar read a range outside 0..0xFFFF (24 seats since b249): the SCROLL came back
        "usage: SCROLL" and the read was lost - the window is read on its first page instead."""
        from civ2bot.advisors import SCROLL_TOP, scroll_stops
        self.assertEqual(scroll_stops(0, SCROLL_TOP + 1, 10), ())
        self.assertEqual(scroll_stops(-1, 20, 10), ())
        self.assertEqual(scroll_stops(20, 0, 10), ())
        self.assertEqual(scroll_stops(0, SCROLL_TOP, SCROLL_TOP), (SCROLL_TOP,))


class AdvisorRowsTest(unittest.TestCase):
    @staticmethod
    def text(x: int, y: int, text: str, h: int = 15) -> "dict[str, object]":
        return {"x": x, "y": y, "w": 10, "h": h, "text": text}

    def test_rows_with_city_size_on_the_icon(self):
        t = self.text
        texts = [t(235, 10, "CITY STATUS", 20), t(148, 84, "Nishapur"), t(253, 84, "56"), t(287, 84, "45"), t(321, 84, "65"),
                 t(373, 84, "(Capitalization) "), t(477, 84, "(45/600)"), t(100, 104, "26", 12),
                 t(148, 116, "Rome"), t(253, 116, "36"), t(287, 116, "62"), t(321, 116, "46"), t(15, 124, "18", 12)]
        rows = list(_rows(texts))                                        # type: ignore[arg-type]
        self.assertEqual(rows[0], ("Nishapur", 26, ["56", "45", "65", "(Capitalization)", "(45/600)"]))
        self.assertEqual(rows[1], ("Rome", 18, ["36", "62", "46"]))

    def test_headers_are_not_rows(self):
        texts = [self.text(148, 87, "City Trade", 20), self.text(148, 110, "Lunde"), self.text(253, 110, "75")]
        self.assertEqual([r[0] for r in _rows(texts)], ["Lunde"])        # type: ignore[arg-type]


class CivilizationScoreTest(unittest.TestCase):
    def test_the_parts_the_wonders_and_the_total(self) -> None:
        from civ2bot.advisors import ScoreItem, ScorePart, score_of
        from civ2bot.dev.rules_fixture import I, RULES
        # a closing score of the campaign (b259), the ruler's line first
        s = score_of(["President Canute of the Vikings, A.D. 2020", "Viking Citizens (938)", "Pyramids  Great Library  Mystery",
                      "Viking Achievements (340)",
                      "Pollution: (-50)    Peace: (+3)    Future Technology: (+70)     Barbarians: (-25)",
                      "Total Score: 1276"], RULES)
        self.assertEqual(s.total, 1276)
        self.assertEqual(s.parts, (ScorePart(ScoreItem.CITIZENS, 938), ScorePart(ScoreItem.ACHIEVEMENTS, 340),
                                   ScorePart(ScoreItem.POLLUTION, -50), ScorePart(ScoreItem.PEACE, 3),
                                   ScorePart(ScoreItem.FUTURE_TECHNOLOGY, 70), ScorePart(ScoreItem.BARBARIANS, -25)))
        self.assertEqual(s.wonders, (I["Pyramids"], I["Great Library"]))          # a name the rules lack: left out
        self.assertIsNone(s.spaceship_possible)

    def test_a_spaceship_in_flight_counts_what_it_may_bring(self) -> None:
        from civ2bot.advisors import ScoreItem, score_of
        from civ2bot.dev.rules_fixture import RULES
        s = score_of(["Comrade Hammurabi of the Babylonians, A.D. 1908", "Babylonian Citizens (672)",
                      "Babylonian Achievements (100)", "Spaceship: (100 possible)",
                      "Pollution: (-100)    Peace: (+3)    Barbarians: (+0)", "Total Score: 675"], RULES)
        self.assertEqual((s.spaceship_possible, s.points(ScoreItem.SPACESHIP), s.points(ScoreItem.CITIZENS)), (100, None, 672))


class DemographicsTest(unittest.TestCase):
    def test_a_row_with_the_best_other_people_is_kept(self) -> None:
        from civ2bot.advisors import Demographic, Measure, demographics_of
        from civ2bot.dev.rules_fixture import RULES
        # diplomacy.sav's page: an embassy with every power adds the best other people to some rows
        rows = demographics_of(["Approval Rating:  47%  1st", "Population:  1,190,000  1st",
                                "Literacy:  32%  2nd  (Romans: 40%)", "Pollution:  00 tons  1st  (Romans: 00 tons)",
                                "Life Expectancy:  39 years  2nd  (Mongols: 40yrs)"], RULES)
        romans, mongols = RULES.people_shown("Romans"), RULES.people_shown("Mongols")
        self.assertEqual(rows, (Demographic(Measure.APPROVAL_RATING, 47.0, 1),
                                Demographic(Measure.POPULATION, 1190000.0, 1),
                                Demographic(Measure.LITERACY, 32.0, 2, romans, 40.0),
                                Demographic(Measure.POLLUTION, 0.0, 1, romans, 0.0),
                                Demographic(Measure.LIFE_EXPECTANCY, 39.0, 2, mongols, 40.0)))


class HappinessTest(unittest.TestCase):
    """The Happy panel's rows as the game holds them: three arrays of five bytes, one entry per step."""

    @staticmethod
    def globals(happy: "list[int]", unhappy: "list[int]", angry: "list[int]" = [0] * 5) -> bytes:
        raw = bytearray(CITY_GLOBALS_SIZE)
        raw[0xF8:0xFD], raw[0xC8:0xCD], raw[0x100:0x105] = bytes(happy), bytes(unhappy), bytes(angry)
        return bytes(raw)

    def test_a_colosseum_settles_the_two_the_base_left_unhappy(self) -> None:
        h = parse_happiness(self.globals([0] * 5, [2, 2, 0, 0, 0]), working=6)
        assert h is not None
        self.assertEqual(h.settled(Step.IMPROVEMENTS), 2)
        self.assertEqual(h.settled(Step.MARTIAL_LAW), 0)
        self.assertEqual(h.final, h.after(Step.WONDERS))
        self.assertEqual((h.final.happy, h.final.content, h.final.unhappy), (0, 6, 0))

    def test_luxuries_cheer_and_the_garrison_settles(self) -> None:
        h = parse_happiness(self.globals([0, 1, 1, 1, 1], [2, 2, 2, 1, 1]), working=6)
        assert h is not None
        self.assertEqual(h.cheered(Step.LUXURIES), 1)
        self.assertEqual(h.settled(Step.MARTIAL_LAW), 1)
        self.assertEqual((h.final.happy, h.final.content, h.final.unhappy), (1, 4, 1))

    def test_the_first_step_starts_from_nothing(self) -> None:
        h = parse_happiness(self.globals([0] * 5, [1, 1, 1, 0, 0]), working=5)
        assert h is not None
        self.assertEqual(h.settled(Step.BASE), 0)             # there is no state before the base to compare with
        self.assertEqual(h.before(Step.LUXURIES), h.after(Step.BASE))

    def test_specialists_are_no_part_of_the_reckoning(self) -> None:
        h = parse_happiness(self.globals([0] * 5, [1] * 5), working=3)   # a city of five with two entertainers
        assert h is not None
        self.assertEqual(h.final.content, 2)

    def test_a_structure_the_game_did_not_hand_out(self) -> None:
        self.assertIsNone(parse_happiness(b"", working=4))


class VocabularyTest(unittest.TestCase):
    def test_moves_left_is_an_exact_number(self) -> None:
        from fractions import Fraction
        from civ2bot.units import parse_moves
        self.assertEqual([parse_moves(t) for t in ("1", "2/3", "1 1/3", "", "?")],
                         [(Fraction(1), None), (Fraction(2, 3), None), (Fraction(4, 3), None),
                          (Fraction(0), None), (Fraction(0), None)])

    def test_an_air_units_fuel_is_the_number_in_brackets(self) -> None:
        """The panel writes "Moves: 12 (24)" for a bomber: twelve this turn, twenty-four before it must land."""
        from fractions import Fraction
        from civ2bot.units import parse_moves
        self.assertEqual(parse_moves("12 (24)"), (Fraction(12), Fraction(24)))
        self.assertEqual(parse_moves("2/3 (1 1/3)"), (Fraction(2, 3), Fraction(4, 3)))

    def test_screen_words_become_enums(self) -> None:
        self.assertEqual([Treaty.from_label(t) for t in ("Allied", "Cease Fire", "WAR", "Truce")],
                         [Treaty.ALLIANCE, Treaty.CEASE_FIRE, Treaty.WAR, None])
        self.assertEqual((Government.from_label("Monarchy"), Government.from_label("Shogunate")), (Government.MONARCHY, None))
        self.assertEqual((Attitude.from_label("Icy"), Attitude.WORSHIPFUL.warmth, Attitude.ENRAGED.warmth),
                         (Attitude.ICY, 4, -4))
        self.assertEqual((UnitOrders.from_name("road"), UnitOrders.from_name("?14")), (UnitOrders.BUILDING_ROAD, UnitOrders.OTHER))
        self.assertTrue(UnitOrders.IRRIGATING.is_working and not UnitOrders.FORTIFIED.is_working)


class ShownTilesTest(unittest.TestCase):
    """Which map tiles the window shows, worked out from where one tile is drawn (measured in senior.sav)."""

    def test_the_view_is_a_linear_map_of_the_tiles(self):
        from civ2bot.player import _shown_tiles
        ref = {"hwnd": 1, "x": 488, "y": 394, "w": 80, "h": 40, "visible": True, "view_w": 1000, "view_h": 850}
        shown = _shown_tiles(ref, 18, 18, 80)          # (18,18) drawn at 488,394; 40 px a column, 20 px a row
        assert shown is not None
        self.assertTrue(shown(10, 10))                 # drawn at 168,234
        self.assertFalse(shown(31, 11))                # its centre at x 1048: past the edge, as the game said
        self.assertFalse(shown(18, 60))                # below the view
        self.assertTrue(shown(18 + 80, 18))            # the world wraps: the same column one world-width on

    def test_an_older_shim_gives_no_view_size(self):
        from civ2bot.player import _shown_tiles
        self.assertIsNone(_shown_tiles({"hwnd": 1, "x": 0, "y": 0, "w": 80, "h": 40, "visible": False}, 0, 0, 80))


class AnswerTest(unittest.TestCase):
    def test_an_index_for_a_dialog_that_has_changed_is_stale(self) -> None:
        """A question answered by index ("Continue", 1) while the game had already put up a notice with no options:
        an IndexError deep in the answer before, a StaleDialog - read again - now."""
        from types import SimpleNamespace
        from civ2bot.client import StaleDialog
        from civ2bot.player import Player
        p = Player(SimpleNamespace())  # type: ignore[arg-type]
        p.dialog = lambda: SimpleNamespace(options=(), section="CIVADVANCE", _info={"flags": 0}, _wins=[])  # type: ignore[method-assign,assignment,return-value]
        with self.assertRaises(StaleDialog):
            p.answer(option=1)

class ScienceReportTest(unittest.TestCase):
    """The Science Advisor's page, as its lines read."""

    def read(self, *lines: str) -> tuple[str | None, int | None, list[str]]:
        from types import SimpleNamespace
        from civ2bot.science import Academy
        return Academy._read(SimpleNamespace(lines=lambda: list(lines)))  # type: ignore[arg-type]

    def test_the_list_follows_the_research_lines(self) -> None:
        self.assertEqual(self.read("SCIENCE ADVISOR", "Empire of the Romans", "Dictator Caesar: 4000 B.C.",
                                   "Researching: Pottery", "Discoveries Every 17 Turns", "Alphabet  Masonry"),
                         ("Pottery", 17, ["Alphabet", "Masonry"]))

    def test_with_every_advance_known_the_list_follows_the_ruler(self) -> None:
        """No research line is left to begin the list after: the end-game start knows every advance."""
        self.assertEqual(self.read("SCIENCE ADVISOR", "Empire of the Romans", "Dictator Caesar: 4000 B.C.",
                                   "Advanced Flight  Code of Laws", "Alphabet"),
                         (None, None, ["Advanced Flight", "Code of Laws", "Alphabet"]))

class HutTest(unittest.TestCase):
    """The game's village rule, checked in a new game of seed 13671: five tiles the rule names gave a village dialog
    to a horseman riding in, four it denies gave none, and the tile ridden over lost its village."""

    def test_the_rule_against_the_game(self) -> None:
        from civ2bot.civilopedia import hut
        from civ2bot.world import Terrain
        seed = 13671
        for x, y in ((61, 49), (59, 55), (54, 64), (72, 68), (68, 34)):
            self.assertTrue(hut(x, y, Terrain.PLAINS, False, seed), (x, y))
        for x, y in ((54, 42), (70, 42), (58, 40), (70, 70)):
            self.assertFalse(hut(x, y, Terrain.PLAINS, False, seed), (x, y))
        self.assertFalse(hut(61, 49, Terrain.PLAINS, True, seed))          # someone has been there
        self.assertFalse(hut(61, 49, Terrain.OCEAN, False, seed))


if __name__ == "__main__":
    unittest.main()


class ClickableTileTest(unittest.TestCase):
    def test_a_tile_on_the_edge_is_brought_in_before_it_is_clicked(self) -> None:
        """Pompeii, drawn in the map window's corner under its title, did not open for three turns."""
        from civ2bot.player import _clickable
        tile = {"hwnd": 1, "w": 64, "h": 32, "visible": True, "view_w": 1000, "view_h": 800}
        self.assertTrue(_clickable({**tile, "x": 400, "y": 300}))              # type: ignore[typeddict-item]
        self.assertFalse(_clickable({**tile, "x": -20, "y": 0}))               # type: ignore[typeddict-item]
        self.assertFalse(_clickable({**tile, "x": 400, "y": 300, "visible": False}))  # type: ignore[typeddict-item]


class SpecialResourceTest(unittest.TestCase):
    def test_the_maps_pattern(self) -> None:
        """Specials a knight's move apart in bands, one tile in sixteen; none where the map says so; a grassland's
        shield on half the grassland."""
        from civ2bot.civilopedia import special_resource
        from civ2bot.world import Terrain
        tiles = [(x, y) for y in range(40) for x in range(y % 2, 80, 2)]
        plains = [special_resource(x, y, Terrain.PLAINS, False, 32298) for x, y in tiles]
        self.assertAlmostEqual(sum(1 for s in plains if s) / len(tiles), 1 / 16, delta=0.01)
        self.assertEqual({s for s in plains}, {0, 1, 2})
        self.assertFalse(any(special_resource(x, y, Terrain.PLAINS, True, 32298) for x, y in tiles))
        grass = [special_resource(x, y, Terrain.GRASSLAND, False, 32298) for x, y in tiles]
        self.assertAlmostEqual(sum(grass) / len(tiles), 0.5, delta=0.01)


class CalendarTest(unittest.TestCase):
    def test_the_game_ends_when_the_manual_says(self) -> None:
        from civ2bot.civilopedia import game_turns, turns_left
        self.assertEqual(game_turns(3, 2000), 420)                 # King, 80×50: ended on turn 421, A.D. 2020
        self.assertEqual(turns_left(421, 2020, 3, 2000), 0)
        self.assertEqual(game_turns(0, 9000), 570)                 # Chieftain, 150×120
        self.assertEqual(turns_left(500, 1939, 0, 9000), 71)
        self.assertEqual(turns_left(300, 2005, 3, 6000), 15)       # a spaceship launched: a year a turn from here
        self.assertEqual(game_turns(4, 5000), 420)


class CoverageNameTest(unittest.TestCase):
    """What counts as the API in a coverage record: public functions of civ2bot outside dev/ and bots/."""

    def test_names(self) -> None:
        from pathlib import Path
        from civ2bot import coverage
        pkg = Path(coverage.__file__).resolve().parent
        self.assertEqual(coverage.api_name(str(pkg / "player.py"), "Player.dialog"), "player:Player.dialog")
        self.assertEqual(coverage.api_name(str(pkg / "__init__.py"), "f"), "__init__:f")
        self.assertIsNone(coverage.api_name(str(pkg / "player.py"), "Player._prompt"))
        self.assertIsNone(coverage.api_name(str(pkg / "player.py"), "_chat_windows"))
        self.assertIsNone(coverage.api_name(str(pkg / "player.py"), "Player.dialog.<locals>.f"))
        self.assertIsNone(coverage.api_name(str(pkg / "dev/arena.py"), "compose_spec"))
        self.assertIsNone(coverage.api_name(str(pkg / "bots/strategist/bot.py"), "Strategist.play"))
        self.assertIsNone(coverage.api_name("/usr/lib/python3/json/__init__.py", "dumps"))


class TurnBoundaryTest(unittest.TestCase):
    """A unit waiting at the start of a turn is taken once the game rests - or after SETTLE_LIMIT, since a network game
    polls its peers all the time and never looks at rest (the bots of a network match stood still when the look
    waited for rest alone)."""

    def test_a_game_that_never_rests_still_has_its_unit_taken(self) -> None:
        from types import SimpleNamespace
        from civ2bot.turn import Attention, TurnKeeper
        waited: list[float] = []

        def settled(still_ms: int = 100, timeout: float = 5.0) -> bool:
            waited.append(timeout)
            return False                                     # never at rest

        game = SimpleNamespace(current_civ=1, human_civ=1, turn=12)
        client = SimpleNamespace(settled=settled, dialog=lambda: (0, 0, ""))
        from civ2bot.screen import Screen
        player = SimpleNamespace(client=client, _raw=SimpleNamespace(game=lambda: game),
                                 view=SimpleNamespace(game=lambda: game), situation=lambda: "unit",
                                 screen=lambda: Screen((), unit_waiting=True), active_unit=lambda: None)
        keeper = TurnKeeper(player)                          # type: ignore[arg-type]
        self.assertIs(keeper.attention(), Attention.UNIT)
        self.assertEqual(len(waited), 1)                     # confirmed once this turn ...
        self.assertIs(keeper.attention(), Attention.UNIT)
        self.assertEqual(len(waited), 1)                     # ... and not again

    def test_a_unit_carried_by_its_go_to_is_not_waiting(self) -> None:
        """Between the units it puts up the game moves our units under Go To, each shown as the unit up (api_test
        t_unit_plan's Caravan): such a unit counts as waiting only if it is still up where it stood once the game
        rests."""
        from types import SimpleNamespace
        from civ2bot.turn import Attention, TurnKeeper
        from civ2bot.screen import Screen
        waited: list[float] = []
        game = SimpleNamespace(current_civ=1, human_civ=1, turn=12)
        client = SimpleNamespace(settled=lambda still_ms=100, timeout=5.0: waited.append(timeout) or True,
                                 dialog=lambda: (0, 0, ""))
        caravan = SimpleNamespace(index=81, x=21, y=23, orders_name="goto")
        ups: list[SimpleNamespace | None] = []
        player = SimpleNamespace(client=client, _raw=SimpleNamespace(game=lambda: game),
                                 view=SimpleNamespace(game=lambda: game), situation=lambda: "unit",
                                 screen=lambda: Screen((), unit_waiting=True), active_unit=lambda: ups.pop(0))
        keeper = TurnKeeper(player)                          # type: ignore[arg-type]
        ups[:] = [caravan, SimpleNamespace(index=81, x=20, y=23, orders_name="goto")]
        self.assertIs(keeper.attention(), Attention.WAITING)              # moved on while the game worked
        ups[:] = [caravan, None]
        self.assertIs(keeper.attention(), Attention.WAITING)              # gone (into a city, its way's end)
        ups[:] = [caravan, caravan]
        self.assertIs(keeper.attention(), Attention.UNIT)                 # up and still: the player is asked
        self.assertEqual(len(waited), 3)
        ups[:] = [caravan]
        self.assertIs(keeper.attention(), Attention.UNIT)                 # ... and not waited for again
        self.assertEqual(len(waited), 3)
        settlers = SimpleNamespace(index=38, x=5, y=5, orders_name="none")
        ups[:] = [settlers]
        self.assertIs(keeper.attention(), Attention.UNIT)                 # a unit with no way: not waited for again
        self.assertEqual(len(waited), 3)


class WaitForChangesTest(unittest.TestCase):
    """TurnKeeper.wait during another power's turn: waited on where the game counts its changes, asked where not."""

    def keeper(self, counted: bool, counts: list[int]):
        from types import SimpleNamespace
        from civ2bot.turn import TurnKeeper
        calls: list[str] = []

        def changes():
            calls.append("changes")
            return (counts.pop(0) if len(counts) > 1 else counts[0]) if counted else None

        def wait_for_change(seen, seconds):
            calls.append(f"wait {seen}")
            return seen

        client = SimpleNamespace(changes=changes, wait_for_change=wait_for_change, dialog=lambda: (0, 0, "-"),
                                 windows=lambda: calls.append("windows") or [])
        player = SimpleNamespace(client=client, _raw=SimpleNamespace(game=lambda: SimpleNamespace(current_civ=2, human_civ=1)),
                                 situation=lambda: calls.append("full look") or "idle")
        return TurnKeeper(player), calls  # type: ignore[arg-type]

    def test_the_game_is_waited_on_and_looked_at_only_after_a_change(self):
        keeper, calls = self.keeper(True, [5, 5, 5, 6, 6])
        from civ2bot.turn import Attention
        self.assertIs(keeper.wait(timeout=0.3), Attention.WAITING)
        self.assertIn("wait 5", calls)
        self.assertEqual(calls.count("full look"), 2)         # the first look, and the one after the change to 6
        self.assertEqual(calls.count("windows"), 2)

    def test_a_game_that_does_not_count_is_asked_as_before(self):
        keeper, calls = self.keeper(False, [0])
        keeper.wait(timeout=0.5)
        self.assertFalse([c for c in calls if c.startswith("wait")])


class EndPressHeldTest(unittest.TestCase):
    """TurnKeeper.wait after our End press: in a network game the prompt (or the unit up) stands until every player
    has ended their turn - b821's seats pressed again every half-second, ~130 commands a second, while they waited."""

    def keeper(self, unit_up: int, shown):
        from types import SimpleNamespace
        from civ2bot.turn import TurnKeeper
        calls: list[str] = []
        game = SimpleNamespace(turn=7, active_unit=unit_up, current_civ=1, human_civ=1)
        client = SimpleNamespace(changes=lambda: 4, wait_for_change=lambda seen, seconds: calls.append("wait") or seen)
        keeper = TurnKeeper(SimpleNamespace(client=client, _raw=SimpleNamespace(game=lambda: game)))  # type: ignore[arg-type]
        keeper.attention = lambda: calls.append("look") or shown  # type: ignore[method-assign]
        return keeper, game, calls

    def test_the_prompt_after_our_press_is_waited_on_not_pressed_again(self) -> None:
        from civ2bot.turn import Attention
        keeper, _, calls = self.keeper(-1, Attention.END_OF_TURN)
        keeper.handing_over()
        self.assertIs(keeper.wait(timeout=0.2), Attention.END_OF_TURN)   # handed back only when the wait runs out
        self.assertIn("wait", calls)
        keeper._handed = (7, -1, 0.0)                                   # pressed long enough ago: pressed again
        calls.clear()
        self.assertIs(keeper.wait(timeout=0.2), Attention.END_OF_TURN)
        self.assertEqual(calls, ["look"])

    def test_the_prompt_after_end_player_turn_with_a_unit_up_is_answered_at_once(self) -> None:
        """Single-player: End Player Turn with a unit up leads to the End of Turn prompt, pressed straight away."""
        from civ2bot.turn import Attention
        keeper, game, calls = self.keeper(12, Attention.END_OF_TURN)
        keeper.handing_over()
        game.active_unit = -1
        self.assertIs(keeper.wait(timeout=1.0), Attention.END_OF_TURN)
        self.assertEqual(calls, ["look"])

    def test_our_end_taken_is_handed_over_until_the_recheck(self) -> None:
        """Our End taken, the game shows our move with no unit up and no End of Turn prompt while the other humans
        move (a turn-based client, a simultaneous seat): handed over - nothing to press - for ENDED_RECHECK seconds,
        and not where the prompt still shows, a unit is up, or a new turn has begun."""
        from civ2bot.turn import ENDED_RECHECK
        keeper, game, _ = self.keeper(-1, None)
        panel: list[str] = ["Viewing Pieces"]
        keeper._p.status_shows = lambda word: word in panel  # type: ignore[attr-defined]
        self.assertFalse(keeper.handed_over())                          # no press made this turn
        keeper.handing_over()
        self.assertTrue(keeper.handed_over())
        panel.append("End of Turn")
        self.assertFalse(keeper.handed_over())                          # the prompt still up: press again
        panel.pop()
        game.active_unit = 5
        self.assertFalse(keeper.handed_over())
        game.active_unit, game.turn = -1, 8
        self.assertFalse(keeper.handed_over())                          # the next turn
        game.turn = 7
        keeper._handed = (7, -1, keeper._handed[2] - ENDED_RECHECK - 1)  # type: ignore[index]
        self.assertFalse(keeper.handed_over())                          # long enough: ended again
        self.assertEqual([keeper.count_press() for _ in range(3)], [1, 2, 3])
        game.turn = 8
        self.assertEqual(keeper.count_press(), 1)

    def test_presses_after_waiting_on_humans_are_not_counted(self) -> None:
        """A simultaneous seat that ended first is told "Waiting on Humans to Move" (WAITHUMANMOVES) and stands in its
        move while the others play: its End presses then are no turn failing to move on, and are not counted toward
        the warning - until the next turn."""
        keeper, game, _ = self.keeper(-1, None)
        self.assertEqual([keeper.count_press() for _ in range(2)], [1, 2])
        keeper.waiting_on_humans()
        self.assertEqual([keeper.count_press() for _ in range(3)], [0, 0, 0])
        game.turn = 8
        self.assertEqual(keeper.count_press(), 1)

    def test_the_same_unit_up_is_held_another_is_not_and_a_new_turn_is_not(self) -> None:
        from civ2bot.turn import Attention
        keeper, game, calls = self.keeper(12, Attention.UNIT)
        keeper.handing_over()
        self.assertGreater(keeper._handed_hold(Attention.UNIT), 0)
        game.active_unit = 13
        self.assertEqual(keeper._handed_hold(Attention.UNIT), 0)
        game.active_unit, game.turn = 12, 8
        self.assertEqual(keeper._handed_hold(Attention.UNIT), 0)
        keeper.handing_over(made=False)
        game.turn = 8
        self.assertEqual(keeper._handed_hold(Attention.UNIT), 0)


class OffTheMapTest(unittest.TestCase):
    def test_a_unit_standing_off_the_map_is_not_ours_to_see(self):
        """Seen during a move in a bulk run: the active unit's record at (-400, -400) for a moment."""
        from types import SimpleNamespace
        from civ2bot.view import PlayerView
        units = [SimpleNamespace(x=10, y=12, owner=1), SimpleNamespace(x=-400, y=-400, owner=1)]
        view = PlayerView.__new__(PlayerView)
        from contextlib import nullcontext
        view._raw = SimpleNamespace(units=lambda owner=None: [u for u in units if owner is None or u.owner == owner],  # type: ignore[attr-defined]
                                    snapshot=nullcontext)
        from unittest import mock
        with mock.patch.object(PlayerView, "my_civ", 1):
            self.assertEqual([(u.x, u.y) for u in view.my_units()], [(10, 12)])


class TakeOverTest(unittest.TestCase):
    """Which row of a saved game's "Player N:" list a seat takes."""

    ROWS = ["Romans (Caesar) (12 Cities, 40 Units)", "Babylonians (Hammurabi) (0 Cities, 0 Units)",
            "Germans (Frederick) (3 Cities, 9 Units)", "Aztecs (Montezuma) (7 Cities, 20 Units)"]

    def test_by_name(self) -> None:
        from civ2bot.lobby import take_over_row
        self.assertEqual(take_over_row(self.ROWS, People.named("Germans")), 2)
        with self.assertRaises(PlanRejected):
            take_over_row(self.ROWS, People.named("Zulus"))

    def test_a_people_left_out_of_the_list_is_told_apart(self) -> None:
        """b797's t305 save lists no Germans (destroyed t285): the seat that played them is told so by type."""
        from civ2bot.lobby import NotInSavedGame, take_over_row
        with self.assertRaises(NotInSavedGame) as caught:
            take_over_row(self.ROWS, People.named("Zulus"))
        self.assertEqual(caught.exception.people.plural, "Zulus")
        with self.assertRaises(PlanRejected) as twice:
            take_over_row(self.ROWS + ["Germans (Otto) (1 Cities, 2 Units)"], People.named("Germans"))
        self.assertNotIsInstance(twice.exception, NotInSavedGame)

    def test_the_k_th_people_alive_counted_round(self) -> None:
        from civ2bot.lobby import take_over_row
        self.assertEqual([take_over_row(self.ROWS, k) for k in range(4)], [0, 2, 3, 0])   # the destroyed skipped


class QuietedTest(unittest.TestCase):
    def test_whether_the_game_was_quieted_is_looked_at_again_each_run(self) -> None:
        """A bot that quieted the game before an option was added to QUIET_OPTIONS remembered it had, and never set
        the new one (the Civilopedia on advances stayed on in every campaign seat)."""
        from civ2bot.botkit import BotBase, BotTopic
        self.assertIn("quieted", BotBase.NOT_REMEMBERED)
        self.assertIn("Civilopedia for Advances", BotBase.QUIET_OPTIONS["Graphic Options"])


class ProposalTermsTest(unittest.TestCase):
    def test_a_proposal_gives_and_wants_as_an_offers_terms(self) -> None:
        """One valuation serves the AI's proposals and a human's offers: a Proposal reads as Terms both ways."""
        from civ2bot.proposals import Proposal, ProposalKind, Terms
        from civ2bot.dev.rules_fixture import A, N
        sale = Proposal("SELLCIV", ProposalKind.ADVANCE_SALE, 1, 0, we_pay=200, they_teach=A["Monotheism"])
        self.assertEqual((sale.gives, sale.wants), (Terms(advances=(A["Monotheism"],)), Terms(gold=200)))
        war = Proposal("JOINWAR", ProposalKind.JOIN_WAR, 1, 0, they_pay=100, against=N("Zulus"))
        self.assertEqual((war.gives, war.wants), (Terms(gold=100), Terms(war_on=(N("Zulus"),))))
        self.assertTrue(Proposal("TRIBUTE0", ProposalKind.TRIBUTE_DEMAND, 1, 0, we_pay=50).gives.is_empty)


class OneLookTest(unittest.TestCase):
    """A question to the view reads each part of the game once (pass 236: the game record was read again for "our
    civilization" in every question, and the city window read all 256 city records to find the one it shows)."""

    def memory(self):
        import struct
        from civ2bot import layout as L
        mem = {L.GAME_ADDR: bytearray(L.GAME_SIZE), L.CITIES_ADDR: bytearray(3 * L.CITY_SIZE)}
        g = mem[L.GAME_ADDR]
        g[0x1B] = 2                                         # human_civ
        struct.pack_into("<H", g, 0x30, 3)                  # total_cities
        c = mem[L.CITIES_ADDR]
        for i, (owner, cid) in enumerate(((2, 7), (1, 8), (2, 0))):
            c[i * L.CITY_SIZE + 0x08] = owner
            struct.pack_into("<i", c, i * L.CITY_SIZE + 0x54, cid)
        reads = []

        class Client:
            def read(self, addr, length):
                reads.append((addr, length))
                for base, buf in mem.items():
                    if base <= addr and addr + length <= base + len(buf):
                        return bytes(buf[addr - base:addr - base + length])
                raise AssertionError(hex(addr))
        return Client(), reads

    def test_our_cities_read_the_game_record_once(self):
        from civ2bot import layout as L
        from civ2bot.view import PlayerView
        client, reads = self.memory()
        view = PlayerView(client)
        self.assertEqual([c.id for c in view.my_cities()], [7])
        self.assertEqual([a for a, _ in reads].count(L.GAME_ADDR), 1)

    def test_one_city_is_read_alone(self):
        from civ2bot import layout as L
        from civ2bot.raw import RawState
        client, reads = self.memory()
        raw = RawState(client)
        self.assertEqual(raw.city(1).id, 8)
        self.assertIn((L.CITIES_ADDR + L.CITY_SIZE, L.CITY_SIZE), reads)
        self.assertNotIn((L.CITIES_ADDR, 3 * L.CITY_SIZE), reads)
        self.assertIsNone(raw.city(2))                      # a free slot
        self.assertIsNone(raw.city(3))                      # beyond the game's count
        with raw.snapshot():
            raw.cities()
            del reads[:]
            self.assertEqual(raw.city(0).id, 7)             # held: no read
            self.assertEqual(reads, [])
