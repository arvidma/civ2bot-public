import json
import math
import unittest

from civ2bot.dev.combatlab import Fight, Side, Stats, shown_multiple, tally, wear_per_loss
from civ2bot.rulebook import Ability, Domain
from civ2bot.world import Terrain

HORSEMEN = Stats("Horsemen", Domain.GROUND, 2, 1, 1, 1, 2)
PHALANX = Stats("Phalanx", Domain.GROUND, 1, 2, 1, 1, 1)
PIKEMEN = Stats("Pikemen", Domain.GROUND, 1, 2, 1, 1, 1, frozenset({Ability.DOUBLE_DEFENSE_VS_HORSE}))


def madrid(d_before: int, d_after: int | None, won: bool = False, a_after: int | None = None,
           defender: Stats = PHALANX) -> Fight:
    return Fight("madrid", Side(HORSEMEN, False, 0, a_after), Side(defender, True, d_before, d_after), won,
                 Terrain.GRASSLAND, True, True, True, True, 2)


class CombatLabTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
