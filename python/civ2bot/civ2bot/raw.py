"""RAW access to the game's memory – ONLY for development and verification.

Everything is visible here: other civilizations' units, gold and builds, the unexplored map
and so on. The bot API is to give exactly the information a human player sees in the game's
GUI, so bots must use civ2bot.view.PlayerView, never this module.
"""
from __future__ import annotations

import struct
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, TypeVar

from . import layout as L
from .client import Civ2Client, Civ2Error

T = TypeVar("T")


def _unpack(fields: dict[str, L.Field], buf: bytes, base: int = 0) -> dict[str, Any]:
    return {name: f.unpack(buf, base) for name, f in fields.items()}


def _cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("cp1252", "replace")


@dataclass
class Game:
    custom_rules: int
    turn: int
    year: int
    active_unit: int
    multi_type: int
    human_civ: int
    current_civ: int
    difficulty: int
    barbarians: int
    active_civs: int
    human_civs: int
    total_units: int
    total_cities: int

    @property
    def year_text(self) -> str:
        return f"{-self.year} B.C." if self.year < 0 else f"A.D. {self.year}"


@dataclass
class Unit:
    index: int
    x: int
    y: int
    attributes: int
    type: int
    owner: int
    moves_spent: int
    visibility: int
    hp_lost: int
    counter: int
    orders: int
    home_city: int
    goto_x: int
    goto_y: int
    prev_in_stack: int
    next_in_stack: int
    id: int

    @property
    def veteran(self) -> bool:
        return bool(self.attributes & L.UNIT_VETERAN)

    @property
    def orders_name(self) -> str:
        return L.ORDERS.get(self.orders, f"?{self.orders}")


@dataclass
class City:
    index: int
    x: int
    y: int
    attributes: int
    owner: int
    size: int
    founder: int
    known_to: int
    revealed_size: list[int]
    food_storage: int
    build_progress: int
    name: str
    workers: int
    improvements: list[int]
    building: int
    science: int
    tax: int
    trade: int
    total_food: int
    total_shields: int
    happy: int
    unhappy: int
    id: int


@dataclass
class Civ:
    index: int
    flags: int
    gold: int
    leader: int
    beakers: int
    researching: int
    techs: int
    science_rate: int
    tax_rate: int
    government: int
    reputation: int
    treaties: list[int]
    attitude: list[int]
    advances: bytes = bytes(13)

    def holds(self, advance: int) -> bool:
        """Whether the record says the civilization holds the advance (a foreign record: only what its cities'
        drawn era shows)."""
        return 0 <= advance < 8 * len(self.advances) and bool(self.advances[advance >> 3] >> (advance & 7) & 1)

    @property
    def government_name(self) -> str:
        return L.GOVERNMENTS[self.government] if self.government < len(L.GOVERNMENTS) else f"?{self.government}"


@dataclass
class Tile:
    terrain: int
    river: bool
    features: int
    city_radii: int
    mass: int
    visibility: int
    owner: int
    fertility: int
    no_resource: bool = False        # the map marks the tile as having no special resource

    @property
    def terrain_name(self) -> str:
        return L.TERRAIN[self.terrain] if self.terrain < len(L.TERRAIN) else f"?{self.terrain}"

    def visible_to(self, civ: int) -> bool:
        return bool(self.visibility & (1 << civ))


@dataclass
class MapInfo:
    width: int
    height: int
    area: int
    flat: int
    seed: int
    array_w: int
    array_h: int
    raw: bytes

    def tile(self, x: int, y: int) -> Tile:
        """x, y in the game's coordinates (x+y even)."""
        if not (0 <= x < self.width and 0 <= y < self.height) or (x + y) % 2:
            raise ValueError(f"invalid map coordinate ({x}, {y})")
        b = self.raw[(y * (self.width // 2) + x // 2) * L.TILE_SIZE:][:L.TILE_SIZE]
        if len(b) < L.TILE_SIZE:      # the game left its map (a network seat dropped to the main menu, b021)
            raise Civ2Error("the map is not in memory: the game has left it")
        return Tile(terrain=b[0] & 0x0F, river=bool(b[0] & 0x80), features=b[1], city_radii=b[2],
                    mass=b[3], visibility=b[4], owner=b[5] >> 4, fertility=b[5] & 0x0F, no_resource=bool(b[0] & 0x40))


class RawState:
    """Unfiltered reading of the game's state (debug). See PlayerView for the bot API."""

    def __init__(self, client: Civ2Client):
        self.client = client
        self._held: dict[str, object] | None = None

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Within it each part of the state is read once and shared: one look at the game, its units, its cities, its
        map. A snapshot assembled from several parts once read the game record seven times, the units three and the
        whole map twice - and from moments apart, which the game, working meanwhile, could tell apart. Nested, the
        outermost holds."""
        outer = self._held is None
        if outer:
            self._held = {}
        try:
            yield
        finally:
            if outer:
                self._held = None

    def _once(self, key: str, read: Callable[[], T]) -> T:
        held = self._held
        if held is None:
            return read()
        if key not in held:
            held[key] = read()
        return held[key]  # type: ignore[return-value]

    def game(self) -> Game:
        return self._once("game", lambda: Game(**_unpack(L.GAME, self.client.read(L.GAME_ADDR, L.GAME_SIZE))))

    def units(self, owner: int | None = None) -> list[Unit]:
        return [u for u in self._once("units", self._units) if owner is None or u.owner == owner]

    def _units(self) -> list[Unit]:
        count = max(0, min(self.game().total_units, L.MAX_UNITS))
        buf = self.client.read(L.UNITS_ADDR, count * L.UNIT_SIZE) if count else b""
        out = []
        for i in range(count):
            u = Unit(index=i, **_unpack(L.UNIT, buf, i * L.UNIT_SIZE))
            if u.id > 0:                                           # id 0 = free slot
                out.append(u)
        return out

    def cities(self, owner: int | None = None) -> list[City]:
        return [c for c in self._once("cities", self._cities) if owner is None or c.owner == owner]

    def _cities(self) -> list[City]:
        count = max(0, min(self.game().total_cities, L.MAX_CITIES))
        buf = self.client.read(L.CITIES_ADDR, count * L.CITY_SIZE) if count else b""
        out = []
        for i in range(count):
            d = _unpack(L.CITY, buf, i * L.CITY_SIZE)
            d["name"] = _cstr(d["name"])
            c = City(index=i, **d)
            if c.id > 0:
                out.append(c)
        return out

    def city(self, index: int) -> City | None:
        """The city in slot `index`, None for a free slot or one beyond the game's count: its record alone, not all
        of them (the city window asks for the one it shows, several times a city) - the held ones in a snapshot."""
        held = self._held
        if held is not None and "cities" in held:
            return next((c for c in self.cities() if c.index == index), None)
        if not 0 <= index < min(self.game().total_cities, L.MAX_CITIES):
            return None
        d = _unpack(L.CITY, self.client.read(L.CITIES_ADDR + index * L.CITY_SIZE, L.CITY_SIZE))
        d["name"] = _cstr(d["name"])
        c = City(index=index, **d)
        return c if c.id > 0 else None

    def civs(self) -> list[Civ]:
        return list(self._once("civs", self._civs))

    def _civs(self) -> list[Civ]:
        active = self.game().active_civs
        buf = self.client.read(L.CIVS_ADDR, L.MAX_CIVS * L.CIV_SIZE)
        return [Civ(index=i, **_unpack(L.CIV, buf, i * L.CIV_SIZE))
                for i in range(L.MAX_CIVS) if i == 0 or active & (1 << i)]

    def known_features(self, civ: int, tiles: int) -> bytes:
        """The civilization's last seen terrain improvements, one byte per tile."""
        def read() -> bytes:
            ptrs = struct.unpack("<8I", self.client.read(L.MAP_CIV_DATA_PTRS, 32))
            return self.client.read(ptrs[civ], tiles) if ptrs[civ] and tiles > 0 else b""
        return self._once(f"known_features {civ} {tiles}", read)

    def map_header(self) -> dict[str, int]:
        """The map's size, area and resource seed, without its tiles."""
        return dict(self._once("map_header", lambda: _unpack(L.MAP_HEADER,
                                                             self.client.read(L.MAP_HEADER_ADDR, L.MAP_HEADER_SIZE))))

    def map(self) -> MapInfo:
        return self._once("map", self._map)

    def _map(self) -> MapInfo:
        hdr = self.map_header()
        (ptr,) = struct.unpack("<I", self.client.read(L.MAP_DATA_PTR, 4))
        size = (hdr["width"] // 2) * hdr["height"] * L.TILE_SIZE   # one row = width/2 tiles
        raw = self.client.read(ptr, size) if ptr and size > 0 else b""
        return MapInfo(raw=raw, **hdr)
