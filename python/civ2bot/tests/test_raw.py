import unittest

from civ2bot.client import Civ2Error
from civ2bot.raw import MapInfo


class MapInfoTest(unittest.TestCase):
    def test_a_map_the_game_has_left_is_a_civ2_error(self) -> None:
        gone = MapInfo(width=4, height=4, area=8, flat=0, seed=0, array_w=0, array_h=0, raw=b"")   # pointer 0
        with self.assertRaises(Civ2Error):
            gone.tile(0, 0)
        with self.assertRaises(ValueError):
            gone.tile(1, 0)                                 # x+y odd is no tile, map or not


if __name__ == "__main__":
    unittest.main()
