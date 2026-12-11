import dataclasses
import json
import math
import unittest

from civ2bot.dev.combatlab import (Fight, SaveLayout, Side, Stats, draw_chance, loss_wear, set_difficulty,
                                  seen_firepower, set_improvement, set_terrain, set_unit, shown_multiple, tally,
                                  wear_per_loss)
from civ2bot.rulebook import Ability, Domain
from civ2bot.world import Terrain

HORSEMEN = Stats("Horsemen", Domain.GROUND, 2, 1, 1, 1, 2)
PHALANX = Stats("Phalanx", Domain.GROUND, 1, 2, 1, 1, 1)
PIKEMEN = Stats("Pikemen", Domain.GROUND, 1, 2, 1, 1, 1, frozenset({Ability.DOUBLE_DEFENSE_VS_HORSE}))


def madrid(d_before: int, d_after: int | None, won: bool = False, a_after: int | None = None,
           defender: Stats = PHALANX) -> Fight:
    return Fight("madrid", Side(HORSEMEN, False, 0, a_after), Side(defender, True, d_before, d_after), won,
                 Terrain.GRASSLAND, True, True, True, True, 2)


FIGHTER = Stats("Fighter", Domain.AIR, 4, 3, 2, 2, 10)
HELICOPTER = Stats("Helicopter", Domain.AIR, 10, 3, 2, 2, 6)
BOMBER = Stats("Bomber", Domain.AIR, 12, 1, 2, 2, 8)
BATTLESHIP = Stats("Battleship", Domain.SEA, 12, 12, 4, 2, 4)


class CombatLabTest(unittest.TestCase):
    def test_seen_firepower(self) -> None:
        # the Fighter lived 3 and 5 down against a Helicopter of firepower 2: the Helicopter struck with 1
        def f(a_after: int, d_after: int | None) -> Fight:
            return Fight("air", Side(FIGHTER, False, 0, a_after), Side(HELICOPTER, False, 0, d_after), d_after is None,
                         Terrain.GRASSLAND, False, False, False, False, 2)
        seen = seen_firepower([f(3, None), f(5, None), f(4, None)])
        self.assertEqual(seen[0].firepowers, (2, 1))
        self.assertEqual(seen[0].rounds, (10, 3))
        self.assertEqual(seen_firepower([f(4, None), f(2, None)])[0].firepowers, (2, 2))

    def test_rounds_of_a_lost_fight(self) -> None:
        # the Horsemen died (10 rounds lost at the Phalanx's firepower 1) after two blows
        self.assertEqual(madrid(4, 6).rounds, (2, 10))

    def test_rounds_of_a_won_fight(self) -> None:
        # the Phalanx at 8 lost died: 2 blows; the Horsemen came out 3 down
        self.assertEqual(madrid(8, None, won=True, a_after=3).rounds, (2, 3))

    def test_planned_chance_walled_veteran_on_a_river(self) -> None:
        # 2 x 1.5 veteran x 1.5 river x 3 walls = 13.5 against 2
        self.assertAlmostEqual(madrid(0, 0).planned_chance, 2 / 15.5)

    def test_pikemen_against_horse(self) -> None:
        self.assertAlmostEqual(madrid(0, 0, defender=PIKEMEN).planned_chance, 2 / (2 + 13.5 * 1.5))

    def test_tally_and_interval(self) -> None:
        r = tally([madrid(0, 1), madrid(1, 1), madrid(1, 3, won=False)])
        self.assertEqual((r.fights, r.won, r.landed, r.lost, r.landed_in_losses), (3, 0, 3, 30, 3))
        self.assertAlmostEqual(r.chance, 3 / 33)
        lo, hi = r.interval()
        self.assertLess(lo, r.chance)
        self.assertGreater(hi, r.chance)
        self.assertAlmostEqual(r.wear_per_loss, 1.0)

    def test_shown_multiple(self) -> None:
        self.assertAlmostEqual(shown_multiple(0.2, 0.2), 1.0)
        self.assertAlmostEqual(shown_multiple(1 / 3, 0.5), 2.0)
        self.assertEqual(shown_multiple(0.0, 0.5), math.inf)

    def test_wear_per_loss(self) -> None:
        self.assertAlmostEqual(wear_per_loss(2 / 15.5, 10), 10 * 2 / 13.5)

    def test_json_round_trip(self) -> None:
        f = madrid(2, None, won=True, a_after=5, defender=PIKEMEN)
        self.assertEqual(Fight.from_json(json.loads(json.dumps(f.to_json()))), f)
        g = dataclasses.replace(f, killed=3, attacker_vet_after=True, defender_vet_after=None, defender_owner=2,
                                pool=(("Phalanx", True, 4, True), ("Pikemen", False, 0, False)))
        self.assertEqual(Fight.from_json(json.loads(json.dumps(g.to_json()))), g)

    def test_shore_bombardment_strikes_with_one(self) -> None:
        f = Fight("shore", Side(BATTLESHIP, False, 0, 5), Side(HORSEMEN, False, 0, None), True,
                  Terrain.HILLS, False, False, False, False, 2)
        self.assertEqual(f.firepowers, (1, 1))

    def test_ship_in_port_seen_doubled(self) -> None:
        # a Bomber (firepower 2) against a Battleship in port: damages of 4, 8, 12 show firepower 4 ("Pearl Harbor")
        def f(d_after: int) -> Fight:
            return Fight("port", Side(BOMBER, False, 0, None), Side(BATTLESHIP, False, 0, d_after), False,
                         Terrain.PLAINS, False, False, True, False, 2)
        self.assertEqual(seen_firepower([f(4), f(8), f(12)])[0].firepowers[0], 4)
        self.assertEqual(seen_firepower([f(4), f(8)])[0].firepowers[0], 2)      # two damages: kept as the rules'


    def test_draw_chance(self) -> None:
        self.assertAlmostEqual(draw_chance(2, 13.5), 120 / 1728)         # Madrid: 16 against 108
        self.assertAlmostEqual(draw_chance(2, 1), 92 / 128)              # 16 against 8
        self.assertAlmostEqual(draw_chance(1, 1, ties_to_attacker=True), 36 / 64)
        self.assertEqual(draw_chance(0, 3), 0.0)

    def test_candidate_chance_city_not_dug_in(self) -> None:
        undug = Fight("c", Side(HORSEMEN, False, 0, None), Side(PHALANX, True, 0, 0), False, Terrain.PLAINS, False,
                      False, True, False, 2)
        self.assertAlmostEqual(undug.candidate_chance, draw_chance(2, 3))   # vet only: no city bonus undug
        self.assertAlmostEqual(undug.planned_chance, 2 / 6.5)              # the model: in a city, fortified

    def test_loss_wear(self) -> None:
        # a sure loss lands nothing; with one blow needed to win, a loss lands none
        self.assertEqual(loss_wear(0.0, 10, 10), 0.0)
        self.assertEqual(loss_wear(0.5, 10, 1), 0.0)
        self.assertLess(loss_wear(0.3, 10, 10), 10 * 0.3 / 0.7)           # below the unconditional mean

    def test_save_patching(self) -> None:
        layout = SaveLayout(map_at=100, map_width=8, units_at=400, units=2, cities_at=500)
        save = bytearray(700)
        set_difficulty(save, 5)
        self.assertEqual(save[0x2C], 5)
        set_terrain(save, layout, 3, 1, terrain=4, river=True)             # (1 * 4 + 1) * 6 past the map
        self.assertEqual(save[100 + 30], 0x84)
        save[400 + 32 + 0x1A:400 + 32 + 0x1E] = (77).to_bytes(4, "little")
        set_unit(save, layout, 77, veteran=True, hp_lost=5, orders=2)
        self.assertEqual((save[432 + 5], save[432 + 0x0A], save[432 + 0x0F]), (0x20, 5, 2))
        set_improvement(save, layout, 1, 8, True)                          # City Walls of the second city
        self.assertEqual(save[500 + 0x58 + 0x34 + 1], 1)


if __name__ == "__main__":
    unittest.main()
