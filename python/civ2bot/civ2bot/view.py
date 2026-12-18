"""PlayerView – the bot API's information surface.

Principle: the API gives exactly the information the game's GUI shows a human
player in the same place – nothing from the game's internal state beyond that.

  Own units/cities/civilization      complete
  Foreign units                      only if the unit's visibility mask includes us
                                     (what the game itself uses to draw them);
                                     without home city, goto target and internal counters
  Foreign cities                     only if known to us; last SEEN size,
                                     not the current one; the walls and the era it is drawn in
                                     (both drawn live); nothing about production, storage etc.
  Map                                only explored tiles; improvements as in our
                                     last seen picture, not the tile's real state
  Foreign civilizations              only on contact: treaties and attitude (the Foreign
                                     Minister); government, gold, advances etc. only
                                     with an embassy (the intelligence report)
  Never                              random seed, AI-internal fields, unexplored map

What is not verified against the GUI is marked UNVERIFIED below; when in
doubt, information is left out rather than leaked.
"""
from __future__ import annotations

import functools
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Concatenate, ParamSpec, TypeVar

from . import layout as L
from .client import Civ2Client
from .raw import City, Civ, Game, MapInfo, RawState, Unit

if TYPE_CHECKING:
    from .world import Terrain

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _one_look(fn: "Callable[Concatenate[PlayerView, _P], _R]") -> "Callable[Concatenate[PlayerView, _P], _R]":
    """One look at the game for the whole question (RawState.snapshot): the game record, the units, the cities and
    the map read once each, not again for every part of the answer - "our civilization" alone read the game record
    once more in each of them, a third of a city window's reads."""
    def wrapped(self: "PlayerView", /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._raw.snapshot():
            return fn(self, *args, **kwargs)
    functools.update_wrapper(wrapped, fn)
    return wrapped


@dataclass
class GameInfo:
    turn: int
    year: int
    year_text: str
    difficulty: int
    barbarians: int
    my_civ: int
    map_area: int = 0    # the world's size in tiles, as chosen for the game: with the difficulty, how many turns it runs
    # the custom rules the game was started with ("Customize Rules")
    simplified_combat: bool = False
    bloodlust: bool = False          # no spaceships: the space race is closed
    no_restart: bool = False         # eliminated players are not restarted
    flat_world: bool = False


@dataclass
class ForeignUnit:
    x: int
    y: int
    type: int
    owner: int
    veteran: bool        # shown on the shield
    hp_lost: int         # shown as the health bar
    orders_name: str     # shown as a letter on the shield; F seen on foreign units, the rest are drawn by the same routine
    stacked: bool = False  # more units below it: the map draws the stack's shield doubled (a second one behind)


@dataclass
class KnownCity:
    x: int
    y: int
    name: str
    owner: int
    size: int            # last seen size
    walled: bool = False         # the walls the map draws: read live, also on a fogged tile
    occupied: bool = False       # the flag the map draws beside a city with units inside, as we last saw it
    drawn_era: str = "ancient"   # the style its owner's cities are drawn in: "ancient", "industrial", "modern"
    in_disorder: bool = False    # the raised fist the map draws in place of the size box: read live, also fogged


@dataclass
class ForeignCiv:
    index: int
    leader: int          # leader number → the people's name in the rulebook
    treaties: list[str]  # "contact", "peace", "war" ...
    embassy: bool
    # Only with an embassy (the intelligence report), otherwise None:
    government: str | None = None
    gold: int | None = None
    techs: int | None = None
    researching: int | None = None


@dataclass
class KnownTile:
    terrain: int
    terrain_name: str
    river: bool
    features: int        # last seen improvements (bitmask like TMapSquare.TerrainFeatures)
    special: int = 0     # the special resource the map draws: 0 none, 1 or 2 the terrain's first or second
    hut: bool = False    # the village the map draws, until someone sets foot there (civilopedia.hut)


def drawn_era(civ: Civ) -> str:
    """The era a people's cities are drawn in (civ2.exe 0x56D410-0x56D459): "modern" where it holds Automobile and
    Electronics, else "industrial" where it holds Industrialization, else "ancient" (its culture's style). The
    barbarians hold no advances. A foreign record holds just the bits that choose it (viewfilter.c)."""
    if civ.index == 0:
        return "ancient"
    if civ.holds(L.ADV_AUTOMOBILE) and civ.holds(L.ADV_ELECTRONICS):
        return "modern"
    return "industrial" if civ.holds(L.ADV_INDUSTRIALIZATION) else "ancient"


class PlayerView:
    def __init__(self, client: Civ2Client, civ: int | None = None):
        """civ=None → the human player in the connected game instance."""
        self._raw = RawState(client)
        self._civ = civ

    @property
    def my_civ(self) -> int:
        return self._raw.game().human_civ if self._civ is None else self._civ

    @_one_look
    def game(self) -> GameInfo:
        g: Game = self._raw.game()
        r = g.custom_rules
        return GameInfo(g.turn, g.year, g.year_text, g.difficulty, g.barbarians, self.my_civ,
                        int(self._raw.map_header()["area"]), not r & 0x10, bool(r & 0x80), bool(r & 0x100),
                        bool(r & 0x8000))

    @_one_look
    def me(self) -> Civ:
        me = self.my_civ
        return next(c for c in self._raw.civs() if c.index == me)

    @_one_look
    def my_units(self) -> list[Unit]:
        """Our units on the map. For a moment during a move a unit's record can stand off the map (seen at
        (-400, -400), as it was lost or taken away): the map draws no such unit, and it is not handed out."""
        return [u for u in self._raw.units(owner=self.my_civ) if u.x >= 0 and u.y >= 0]

    @_one_look
    def my_cities(self) -> list[City]:
        return self._raw.cities(owner=self.my_civ)

    @_one_look
    def visible_units(self) -> list[ForeignUnit]:
        """Foreign units as the map draws them: of a stack only the top unit is visible, and units
        inside a city are not visible at all (the city is drawn over them; only the flag shows that it is manned).
        That there are more under the top one is visible: the map draws a stack's shield doubled. The bot server
        hands out the next link of such a unit as -2 (viewfilter.c); a debug instance the real one."""
        me = self.my_civ
        city_tiles = {(c.x, c.y) for c in self._raw.cities()}
        return [ForeignUnit(u.x, u.y, u.type, u.owner, u.veteran, u.hp_lost, u.orders_name, u.next_in_stack != -1)
                for u in self._raw.units()
                if u.owner != me and u.visibility & (1 << me) and (u.x, u.y) not in city_tiles
                and u.prev_in_stack < 0]                 # the first in the chain is the one drawn, not the best defender

    @_one_look
    def known_cities(self) -> list[KnownCity]:
        me = self.my_civ
        m = self._raw.map()
        # The game may know of a city we have never seen on the map (mentioned in a report about a wonder): the "known"
        # bit is then set but the tile unexplored and the seen size 0. The map does not show it, so it is not given out with a position.
        # Walls, the era and civil disorder (the raised fist in place of the size box, 0x56D760) are drawn from the
        # city's state live on every redraw, also on a fogged tile (civ2.exe 0x56D289: only the size is the one we
        # last saw). The same rule as in viewfilter.c.
        eras = {c.index: drawn_era(c) for c in self._raw.civs()}
        # The flag beside a city that holds units: bit 0x01 ("a unit here") of the city's tile in our own layer of
        # what we last saw (MAP_CIV_DATA_PTRS) - the map draws it from there, under the fog as last seen. Its units
        # stay hidden, but their zone of control is felt by every step beside the city.
        row = m.width // 2
        known = self._raw.known_features(me, row * m.height)

        def occupied(x: int, y: int) -> bool:
            i = y * row + x // 2
            return bool(known[i] & 0x01) if 0 <= i < len(known) else False
        return [KnownCity(c.x, c.y, c.name, c.owner, c.revealed_size[me], bool(c.improvements[1] & 0x01),
                          occupied(c.x, c.y), eras.get(c.owner, "ancient"), bool(c.attributes & L.CITY_DISORDER))
                for c in self._raw.cities()
                if c.owner != me and c.known_to & (1 << me) and m.tile(c.x, c.y).visible_to(me)]

    @_one_look
    def named_cities(self) -> list[tuple[str, int, int, int]]:
        """(name, x, y, owner) of our cities and of the foreign ones `known_cities` gives out, ours first: the towns
        a text can name, without what the map shows of each (walls, a flag) - which takes every unit to work out."""
        me = self.my_civ
        m = self._raw.map()
        cities = self._raw.cities()
        return [(c.name, c.x, c.y, c.owner) for c in cities if c.owner == me] + \
               [(c.name, c.x, c.y, c.owner) for c in cities
                if c.owner != me and c.known_to & (1 << me) and m.tile(c.x, c.y).visible_to(me)]

    @_one_look
    def foreign_civs(self) -> list[ForeignCiv]:
        me = self.my_civ
        civs = self._raw.civs()
        mine = next((c for c in civs if c.index == me), None)
        if mine is None:
            # our civilization is destroyed: the game shows no relations any more (b343 seat 2 died on this survey
            # in the turns between its last city's fall and the end)
            return []
        out = []
        for c in civs:
            flags = mine.treaties[c.index]
            if c.index in (0, me) or not flags & L.TREATY_CONTACT:
                continue
            out.append(_foreign_civ(c, flags))
        return out

    def civ_in_audience(self, leader: int) -> ForeignCiv | None:
        """The civilization whose emissary speaks in the audience open now, by its leader (the people the title names):
        at first contact the game greets and asks before it sets the contact flag, so `foreign_civs` does not list it
        yet (b1113 h619a-d: the Carthaginians' demands at t245-261). Its treaties as the game holds them (none yet),
        the intelligence only with an embassy - what the screen shows of a people just met."""
        me = self.my_civ
        civs = self._raw.civs()
        mine = next((c for c in civs if c.index == me), None)
        if mine is None:
            return None
        c = next((c for c in civs if c.index not in (0, me) and c.leader == leader), None)
        return _foreign_civ(c, mine.treaties[c.index]) if c is not None else None

    def map_size(self) -> tuple[int, int]:
        hdr = self._raw.map_header()                 # the header alone: the tiles are not needed for the size
        return hdr["width"], hdr["height"]

    @_one_look
    def known_tile(self, x: int, y: int) -> KnownTile | None:
        """One tile as `known_map` gives it, without reading the whole map: None where it is not explored."""
        me = self.my_civ
        m = self._raw.map()
        t = m.tile(x, y)
        if not t.visible_to(me):
            return None
        row = m.width // 2
        i = y * row + x // 2
        known = self._raw.known_features(me, i + 1)
        feats = known[i] if i < len(known) else 0
        airbase = 0x02 if feats & 0x42 == 0x42 else 0
        return KnownTile(t.terrain, t.terrain_name, t.river, feats & 0xFC | airbase, 0)

    @_one_look
    def known_tiles(self, tiles: "Iterable[tuple[int, int]]") -> dict[tuple[int, int], KnownTile]:
        """`known_map` for the tiles asked (a city's radius) without making the rest of the world: the explored ones
        among them, as we last saw them."""
        me = self.my_civ
        m = self._raw.map()
        known = self._raw.known_features(me, (m.width // 2) * m.height)
        terrains = _terrains()
        out = {}
        for x, y in tiles:
            if not (0 <= x < m.width and 0 <= y < m.height) or (x + y) % 2:
                continue
            t = _known(m, known, terrains, me, x, y)
            if t is not None:
                out[(x, y)] = t
        return out

    @_one_look
    def known_map(self) -> dict[tuple[int, int], KnownTile]:
        """Explored tiles, as we last saw them."""
        me = self.my_civ
        m = self._raw.map()
        known = self._raw.known_features(me, (m.width // 2) * m.height)
        terrains = _terrains()
        out = {}
        for y in range(m.height):
            for x in range(y % 2, m.width, 2):
                t = _known(m, known, terrains, me, x, y)
                if t is not None:
                    out[(x, y)] = t
        return out


def _foreign_civ(c: Civ, flags: int) -> ForeignCiv:
    """A foreign civilization as the screen shows it: its treaties with us, and the intelligence only with an embassy.
    The attitude is not given out here: the screen's word is not a plain scaling of the memory value (raw 0 was shown as
    "Enthusiastic", 13 as "Cordial"). It is read from the Foreign Minister's dialog: Player.diplomacy.foreign_minister()."""
    names = [n for bit, n in ((L.TREATY_CONTACT, "contact"), (L.TREATY_CEASE_FIRE, "cease-fire"),
                              (L.TREATY_PEACE, "peace"), (L.TREATY_ALLIANCE, "alliance"),
                              (L.TREATY_VENDETTA, "vendetta"), (L.TREATY_WAR, "war")) if flags & bit]
    fc = ForeignCiv(c.index, c.leader, names, embassy=bool(flags & L.TREATY_EMBASSY))
    if fc.embassy:
        fc.government, fc.gold, fc.techs, fc.researching = c.government_name, c.gold, c.techs, c.researching
    return fc


def _terrains() -> "dict[str, Terrain]":
    from .world import Terrain                          # (world → view: imported here)
    return {t.value: t for t in Terrain}


def _known(m: MapInfo, known: bytes, terrains: "dict[str, Terrain]", me: int, x: int, y: int) -> KnownTile | None:
    """One tile of `known_map`: None where it is not explored."""
    from .civilopedia import hut, special_resource   # (civilopedia → world → view: imported here)
    t = m.tile(x, y)
    if not t.visible_to(me):
        return None
    i = y * (m.width // 2) + x // 2
    feats = known[i] if i < len(known) else 0
    special = special_resource(x, y, terrains[t.terrain_name], t.no_resource, m.seed) \
        if t.terrain_name in terrains else 0
    # bit 0-1 = unit/city: given via visible_units/known_cities - except that the city bit with the
    # fortress bit is an airbase, which the map draws
    airbase = 0x02 if feats & 0x42 == 0x42 else 0
    # The village: the tile's last visitor is not given out (viewfilter.c), only "nobody" where the map draws a
    # village as we last saw the tile - taken behind the fog it stays drawn until we look again, as the terrain does
    village = hut(x, y, terrains[t.terrain_name], t.owner != 15, m.seed) if t.terrain_name in terrains else False
    # The tile's city-radius field (TMapSquare) is not given out: it is the game's current state and would reveal
    # a new foreign city under fog; the map never shows it to a human.
    return KnownTile(t.terrain, t.terrain_name, t.river, feats & 0xFC | airbase, special, village)
