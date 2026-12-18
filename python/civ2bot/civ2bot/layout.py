"""Memory layout for civ2.exe MGE 5.4.0f (Patch 3).

Addresses and fields come from Civ2-UI-Additions (src/Civ2Types.pas,
src/Civ2Proc.pas). Only fields with a known meaning are included; offsets are
given explicitly so that unknown gaps need not be described.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Field:
    offset: int
    fmt: str                      # struct format without byte order, e.g. "h", "8b", "16s"

    def unpack(self, buf: bytes, base: int = 0) -> Any:   # int, bytes or list, depending on fmt
        vals = struct.unpack_from("<" + self.fmt, buf, base + self.offset)
        return vals[0] if len(vals) == 1 else list(vals)


GAME_ADDR, GAME_SIZE = 0x655AE8, 0x14A
GAME = {
    "custom_rules": Field(0x00, "H"),     # Customize Rules: 0x10 clear = Simplified Combat, 0x80 Bloodlust, 0x100 Don't Restart, 0x8000 Flat World
    "turn": Field(0x10, "h"),
    "year": Field(0x12, "h"),
    "active_unit": Field(0x16, "h"),
    "multi_type": Field(0x1A, "B"),
    "human_civ": Field(0x1B, "B"),
    "current_civ": Field(0x1D, "b"),       # the civilization whose turn it is; shown in the map window's title: "Roman Map (Babylonian Moves)"
    "difficulty": Field(0x20, "B"),
    "barbarians": Field(0x21, "B"),
    "active_civs": Field(0x22, "B"),      # bitmask
    "human_civs": Field(0x23, "B"),       # bitmask
    "total_units": Field(0x2E, "h"),
    "total_cities": Field(0x30, "H"),
}

UNITS_ADDR, UNIT_SIZE, MAX_UNITS = 0x6560F0, 0x20, 2048
UNIT = {
    "x": Field(0x00, "h"),
    "y": Field(0x02, "h"),
    "attributes": Field(0x04, "H"),
    "type": Field(0x06, "B"),
    "owner": Field(0x07, "b"),
    "moves_spent": Field(0x08, "b"),
    "visibility": Field(0x09, "B"),        # bitmask: civilizations that see the unit
    "hp_lost": Field(0x0A, "B"),
    "counter": Field(0x0D, "b"),
    "orders": Field(0x0F, "b"),
    "home_city": Field(0x10, "B"),
    "goto_x": Field(0x12, "h"),
    "goto_y": Field(0x14, "h"),
    "prev_in_stack": Field(0x16, "h"),
    "next_in_stack": Field(0x18, "h"),
    "id": Field(0x1A, "i"),
}
UNIT_VETERAN = 0x2000
CITY_DISORDER = 0x01                       # a city's attributes: civil disorder (the map draws a raised fist)
ORDERS = {
    -1: "none", 1: "fortify", 2: "fortified", 3: "sleep", 4: "fortress", 5: "road",
    6: "irrigate", 7: "mine", 8: "transform", 9: "clean", 10: "airbase", 11: "goto", 27: "goto",
}

CITIES_ADDR, CITY_SIZE, MAX_CITIES = 0x64F340, 0x58, 256
CITY = {
    "x": Field(0x00, "h"),
    "y": Field(0x02, "h"),
    "attributes": Field(0x04, "I"),
    "owner": Field(0x08, "B"),
    "size": Field(0x09, "b"),
    "founder": Field(0x0A, "B"),
    "known_to": Field(0x0C, "B"),          # bitmask: civilizations that know of the city
    "revealed_size": Field(0x0D, "8b"),    # last seen size per civilization
    "food_storage": Field(0x1A, "h"),
    "build_progress": Field(0x1C, "h"),
    "name": Field(0x20, "16s"),
    "workers": Field(0x30, "I"),
    "improvements": Field(0x34, "5B"),
    "building": Field(0x39, "b"),          # < 0: -improvement, >= 0: unit type
    "science": Field(0x4A, "h"),
    "tax": Field(0x4C, "h"),
    "trade": Field(0x4E, "h"),
    "total_food": Field(0x50, "B"),
    "total_shields": Field(0x51, "B"),
    "happy": Field(0x52, "B"),
    "unhappy": Field(0x53, "B"),
    "id": Field(0x54, "i"),
}

CIVS_ADDR, CIV_SIZE, MAX_CIVS = 0x64C6A0, 0x594, 8
CIV = {
    "flags": Field(0x00, "H"),
    "gold": Field(0x02, "i"),
    "leader": Field(0x06, "H"),
    "beakers": Field(0x08, "H"),
    "researching": Field(0x0A, "h"),
    "techs": Field(0x10, "B"),
    "science_rate": Field(0x13, "B"),
    "tax_rate": Field(0x14, "B"),
    "government": Field(0x15, "B"),
    "reputation": Field(0x1E, "B"),
    "treaties": Field(0x20, "8i"),
    "attitude": Field(0x40, "8B"),
    "advances": Field(0x58, "13s"),       # bit (a & 7) of byte (a >> 3): advance a held (civ2.exe 0x4BD9F0)
}
TREATY_CONTACT, TREATY_CEASE_FIRE, TREATY_PEACE, TREATY_ALLIANCE = 0x01, 0x02, 0x04, 0x08
TREATY_VENDETTA, TREATY_EMBASSY, TREATY_WAR = 0x10, 0x80, 0x2000
# The advances that choose the era a people's cities are drawn in (civ2.exe 0x56D410): modern with Automobile and
# Electronics, else industrial with Industrialization. A foreign record holds these bits and no others, and only
# where one of its cities is drawn for us (viewfilter.c).
ADV_AUTOMOBILE, ADV_ELECTRONICS, ADV_INDUSTRIALIZATION = 5, 24, 37
ATTITUDES = ["worshipful", "enthusiastic", "cordial", "receptive", "neutral",
             "uncooperative", "icy", "hostile", "enraged"]
GOVERNMENTS = ["anarchy", "despotism", "monarchy", "communism", "fundamentalism", "republic", "democracy"]

MAP_HEADER_ADDR, MAP_HEADER_SIZE = 0x6D1160, 14
MAP_HEADER = {
    "width": Field(0, "h"),                # in half tiles: valid (x, y) have x+y even
    "height": Field(2, "h"),
    "area": Field(4, "h"),
    "flat": Field(6, "h"),
    "seed": Field(8, "h"),
    "array_w": Field(10, "h"),
    "array_h": Field(12, "h"),
}
MAP_DATA_PTR = 0x636598                    # pointer to tiles, 6 bytes per tile
TILE_SIZE = 6
MAP_CIV_DATA_PTRS = 0x6365C0             # 8 pointers: per civ the last seen terrain improvements (1 byte/tile)
TERRAIN = ["desert", "plains", "grassland", "forest", "hills", "mountains",
           "tundra", "glacier", "swamp", "jungle", "ocean"]
