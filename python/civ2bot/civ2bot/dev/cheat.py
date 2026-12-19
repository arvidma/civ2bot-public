"""The game's own Cheat menu, for building test fixtures in the dev instance (`tools/quick.py --debug`).

Fixture building only, never play: the bot server offers the Cheat menu in a debug instance alone. Every step is the
menu and its dialogs, as a player in cheat mode would use them; what a step made is read back through the player's
own view, so a step that did not take says so.

The recipes the game imposes (docs/reference/game-internals.md, "Fixtures with the Cheat menu"): Create Unit puts
the unit where the view-mode cursor stands, so the cursor is moved there first by a click in view mode; the Foreign
button creates the row marked in the list at once, for the people then chosen, and that people stays chosen - every
creation here names its people. A unit created onto another power's stack corrupts the game's stacks once one of
them leaves it, so a tile with a foreign unit on it is refused.
"""
from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..client import Civ2Error
from ..words import Line
from ..world import Government, Position, Unit

if TYPE_CHECKING:
    from pathlib import Path

    from ..client import MenuItem
    from ..player import Dialog, Player

STEP = 0.6                   # seconds a Cheat menu command takes to bring up its dialog
PICK_PLAYER = "PICKPLAYER"
TREATY_BOXES = ("Contact", "Cease Fire", "Peace", "Allied", "War")
OCEAN = 10                   # the terrain number of the ocean (a tile's low nibble)


def _sent_away(options: "Sequence[str]") -> str:
    """The EMISSARY question's "No. Send ... away." - not the last option, which where an embassy stands is "Check
    Intelligence" (the Foreign Minister's report then blocks the turn)."""
    return next(o for o in options if o.strip().strip('"').startswith(Line.NO))


class Cheat:
    def __init__(self, player: "Player"):
        self.p = player

    # --- the menu ----------------------------------------------------------------------------------------------------
    def _line(self, label: str) -> "MenuItem | None":
        return next((m for m in self.p.client.menu() if m["text"].replace("&", "").split("|")[0] == label), None)

    def _command(self, label: str) -> None:
        line = self._line(label)
        if line is None or not line["enabled"]:
            raise Civ2Error(f"the menu does not offer {label!r} (a debug instance, cheat mode on?)")
        self.p.client.command(line["id"])
        time.sleep(STEP)

    def _dialog(self, section: str, timeout: float = 5) -> "Dialog":
        end = time.time() + timeout
        while time.time() < end:
            d = self.p.dialog()
            if d is not None and d.section == section:
                return d
            time.sleep(0.1)
        raise Civ2Error(f"expected the dialog {section}, got {self.p.dialog()}")

    def _dialog_of(self, sections: tuple[str, ...], timeout: float = 5) -> "Dialog":
        end = time.time() + timeout
        while time.time() < end:
            d = self.p.dialog()
            if d is not None and d.section in sections:
                return d
            time.sleep(0.1)
        raise Civ2Error(f"expected one of the dialogs {sections}, got {self.p.dialog()}")

    def _pick_player(self, people: str, section: str = PICK_PLAYER) -> None:
        """The "Pick A Player" list, by the people's adjective ("Japanese") or anything its row starts with. Create
        Unit's Foreign button asks with a list of its own (no section; the plurals, the barbarians first)."""
        d = self._dialog(section)
        # the row that is the word first: a tribe named blank is the blank row (every row starts with "")
        row = next((o for o in d.options if o == people), None)
        if row is None:
            row = next((o for o in d.options if o and people and (people.startswith(o) or o.startswith(people))), None)
        if row is None:
            self.p.answer(button="Cancel")
            raise Civ2Error(f"no people {people!r} to pick: {d.options}")
        self.p.answer(option=row, button="OK")
        time.sleep(STEP)

    def clear(self) -> None:
        """Acknowledges the notices standing (a newspaper, a report, a city's news): dialogs with one button and nothing
        to choose but Continue."""
        for _ in range(10):
            d = self.p.dialog()
            if d is None:
                if self.p.situation() == "city":
                    self.p.turn.close_city()
                elif self.p.situation() == "window":
                    self.p.turn.close_window()
                else:
                    return
                continue
            if d.section == "EMISSARY":                  # a king asks for an audience: sent away
                self.p.answer(option=_sent_away(d.options), button=d.buttons[0])
                self.p.wait_dialog_gone()
                continue
            if "Continue" in d.options:                  # a city's news: "Zoom to City" / "Continue"
                self.p.answer(option="Continue", button=d.buttons[0])
                self.p.wait_dialog_gone()
                continue
            if d.options or len(d.buttons) != 1:
                raise Civ2Error(f"a question stands in the way: {d.section} {d.title!r} {d.options}")
            self.p.answer(button=d.buttons[0])
            self.p.wait_dialog_gone()

    @property
    def enabled(self) -> bool:
        line = self._line("Create Unit")
        return line is not None and bool(line["enabled"])

    def on(self) -> None:
        for _ in range(3):
            if self.enabled:
                return
            self._command("Toggle Cheat Mode")
            d = self.p.dialog()
            if d is not None and d.section == "REALLYCHEAT":
                self.p.answer(option="Yes", button="OK")
                time.sleep(STEP)
        if not self.enabled:
            raise Civ2Error("cheat mode did not come on")

    def off(self) -> None:
        for _ in range(3):
            if not self.enabled:
                return
            self._command("Toggle Cheat Mode")
            self.clear()
        if self.enabled:
            raise Civ2Error("cheat mode did not go off")

    # --- the map -----------------------------------------------------------------------------------------------------
    def cursor_to(self, at: Position) -> None:
        """The view-mode cursor onto a tile: View Pieces, then a click on it (a city's window that opens is closed)."""
        self.clear()
        line = self._line("View Pieces")
        if line is not None and line["enabled"]:          # greyed where no unit waits: the map is viewed already
            self._command("View Pieces")
        self.p.center_on(at.x, at.y)
        self.p.click_tile(at.x, at.y)
        time.sleep(STEP)
        d = self.p.dialog()
        if d is not None and d.title == Line.SELECT_UNIT_TO_ACTIVATE:     # a stack of our own: the cursor stays
            self.p.answer(button=Line.CANCEL)
            time.sleep(STEP)
        if self.p.situation() == "city":
            self.p.turn.close_city()
        self.clear()

    def create_unit(self, kind: str, at: Position, people: str, veteran: bool = False) -> None:
        """A unit of `kind` for `people` on the tile `at`: an empty tile, or one where only that people's units stand
        (read with the debug instance's raw reads - the tile may be out of the player's sight)."""
        civ = self._civ_of(people)
        others = {u.owner for u in self.p._raw.units() if (u.x, u.y) == (at.x, at.y)} - {civ}
        if others:
            raise Civ2Error(f"{at} holds units of civilization {sorted(others)}: a shared stack corrupts the game")
        self.cursor_to(at)
        self._command("Create Unit")
        d = self._dialog("CREATEUNIT")
        # the Veteran button is a mode that stays on across opens; while it is on every row reads "Veteran Phalanx"
        if bool(d.options) and d.options[0].startswith("Veteran ") != veteran:
            self.p.answer(button="Veteran")
            time.sleep(STEP)
            d = self._dialog("CREATEUNIT")
        row = f"Veteran {kind}" if veteran else kind
        if row not in d.options:
            for more in ("Obs.", "Adv."):                  # obsolete and not yet known kinds are behind these
                if row in d.options:
                    break
                self.p.answer(button=more)
                time.sleep(STEP)
                d = self._dialog("CREATEUNIT")
        if row not in d.options:
            self.p.answer(button="Cancel")
            raise Civ2Error(f"Create Unit does not offer {row!r}: {d.options}")
        self.p._select_in_listbox(d.options.index(row))
        time.sleep(0.2)
        self.p.answer(button="Foreign")                 # creates the marked row for the people picked next
        self._pick_player(people, section="?")
        self.clear()

    def destroy_units(self, at: Position) -> None:
        """Destroy All Units At Cursor: the tile emptied of every unit, whoever's (a city stays)."""
        self.cursor_to(at)
        self._command("Destroy All Units At Cursor")
        self.clear()
        left = [u for u in self.p._raw.units() if (u.x, u.y) == (at.x, at.y)]
        if left:
            raise Civ2Error(f"{len(left)} units still stand at {at}")

    def edit_unit(self, at: Position, line: str) -> None:
        """Edit Unit on the unit at the cursor: one line of its list (UNITEDIT: "Toggle Veteran Status",
        "Fortify/Unfortify", ...), then "No Changes"; the lines that ask more (hit points, home city) are not taken
        here."""
        self.cursor_to(at)
        self._command("Edit Unit")
        d = self._dialog("UNITEDIT")
        if line not in d.options:
            self.p.answer(button=Line.CANCEL)
            raise Civ2Error(f"Edit Unit does not offer {line!r}: {d.options}")
        self.p.answer(option=line, button="OK")
        time.sleep(STEP)
        self._dialog("UNITEDIT")                         # the list comes back after each line, until "No Changes"
        self.p.answer(option="No Changes", button="OK")
        time.sleep(STEP)
        self.clear()

    def terrain_features(self, at: Position, **boxes: bool) -> None:
        """Change Terrain At Cursor's boxes on a tile: irrigation, mining, road, railroad, fortress, airbase,
        pollution (by the box's first word, lower case)."""
        self.cursor_to(at)
        self._command("Change Terrain At Cursor")
        d = self._dialog_of(("TERRAIN", "TERRAIN1"))
        if d.section == "TERRAIN1":                      # the terrain type first, on some tiles: the one it has
            tile = self.p.world.survey().map.tiles.get(at)
            keep = next((o for o in d.options if tile is not None and o.lower() == tile.terrain.value), None)
            self.p.answer(option=keep if keep is not None else d.selected, button="OK")
            time.sleep(STEP)
            d = self._dialog("TERRAIN")
        change = {label: boxes[key] for label, now in d.checkboxes
                  if (key := label.split()[0].lower()) in boxes and boxes[key] != now}
        self.p.answer(checkboxes=change, button="OK")
        time.sleep(STEP)
        self.clear()

    def _civ_of(self, people: str) -> int:
        if people.startswith("Barbarian"):
            return 0
        me = self.p.view.me()
        own = self.p.rulebook.people(me.leader)
        if own is not None and people in (own.plural, own.adjective):
            return self.p.view.my_civ
        power = self.p.world.survey(with_map=False).power_named(people)
        if power is None:
            raise Civ2Error(f"no people {people!r} known to the player")
        return power.civ

    # --- the kings ---------------------------------------------------------------------------------------------------
    def force_government(self, people: str, government: Government) -> None:
        self.clear()
        self._command("Force Government")
        self._pick_player(people)
        self._dialog("PICKGOVT")
        self.p.answer(option=government.value.title(), button="OK")
        time.sleep(STEP)
        self.clear()

    def set_gold(self, people: str, gold: int) -> None:
        self.clear()
        self._command("Change Money")
        self._pick_player(people)
        self._dialog("MONEY")
        self.p.answer(text=str(gold), button="OK")
        time.sleep(STEP)

    def set_human(self, people: str) -> None:
        """Set Human Player: the player plays `people` from now on (its cities' windows, its builds), the others
        the computer's."""
        self.clear()
        self._command("Set Human Player")
        self._dialog("SETHUMAN")
        self.p.answer(option=people, button="OK")
        time.sleep(STEP)
        self.clear()

    def techs(self, people: str, give_all: bool = False, give: tuple[str, ...] = (), take: tuple[str, ...] = ()) -> None:
        """Edit Technologies for `people`: every advance given (Give/Take All on a people that lacks some), then each
        advance of `give` known and each of `take` unknown (a row is switched by OK; known rows end in "*"). The list
        (EDITTECH) comes back after each change until Cancel."""
        self.clear()
        self._command("Edit Technologies")
        self._pick_player(people)
        if give_all:
            self._dialog("EDITTECH")
            self.p.answer(button="Give/Take All")
            time.sleep(STEP)
            self._tech_list()
        for name, known in [(n, True) for n in give] + [(n, False) for n in take]:
            d = self._tech_list()
            row = next((o for o in d.options if o.rstrip(" *-") == name), None)
            if row is None:
                raise Civ2Error(f"no advance {name!r} in Edit Technologies")
            if row.endswith("*") == known:
                continue
            self.p.answer(option=row, button="OK")
            time.sleep(STEP)
            d2 = self.p.dialog()
            if d2 is not None and d2.section != "EDITTECH" and not d2.options:
                self.p.answer(button=d2.buttons[0])
                time.sleep(STEP)
        self._tech_list()
        self.p.answer(button="Cancel")
        time.sleep(STEP)
        self.clear()

    def _tech_list(self) -> "Dialog":
        """Edit Technologies' list, once the notices over it are answered: "All technologies given." (GAVETECH) and
        a king asking for an audience meanwhile (EMISSARY: sent away)."""
        for _ in range(10):
            d = self._dialog_of(("EDITTECH", "GAVETECH", "EMISSARY"))
            if d.section == "EDITTECH":
                return d
            self.p.answer(option=_sent_away(d.options) if d.section == "EMISSARY" else d.options[-1] if d.options
                          else None, button=d.buttons[0])
            time.sleep(STEP)
        raise Civ2Error("Edit Technologies' list did not come back")

    def kill(self, people: str) -> None:
        """Kill Civilization: the people is gone from the game."""
        self.clear()
        self._command("Kill Civilization")
        self._pick_player(people, section="KILLCIV")
        time.sleep(STEP)
        self.clear()

    def _king_line(self, line: str) -> None:
        """A line of the king's editing list (EDITKING), which comes back after each line until "No Changes"."""
        self._dialog("EDITKING")
        self.p.answer(option=line, button="OK")
        time.sleep(STEP)

    def treaty(self, a: str, b: str, **boxes: bool) -> None:
        """Sets the treaty boxes between two kings, both ways (Contact, Cease Fire, Peace, Allied, War; `cease_fire=`
        for "Cease Fire"), and clears both kings' patience so that they talk again."""
        want = {name: boxes[name.lower().replace(" ", "_")] for name in TREATY_BOXES
                if name.lower().replace(" ", "_") in boxes}
        for one, other in ((a, b), (b, a)):
            self.clear()
            self._command("Edit King")
            self._pick_player(one)
            self._king_line("Edit Treaties")
            self._pick_player(other)
            d = self._dialog("EDITTREATIES")
            now = dict(d.checkboxes)
            self.p.answer(checkboxes={k: v for k, v in want.items() if now.get(k) != v}, button="OK")
            time.sleep(STEP)
            self._king_line("Clear Patience")
            self._king_line("No Changes")
        self.clear()

    def edit_names(self, people: str, leader: str | None = None, tribe: str | None = None,
                   adjective: str | None = None) -> None:
        """Edit King → Edit Name (EDITKINGNAME): the leader's, the tribe's and the adjective's fields, each one given
        typed anew ("" leaves it blank, as the game allows), the others as they stand. The game writes the names
        given into the civilization's own (game-internals: "Rules and names"); the running game shows them, a saved
        game loaded again does not keep them for a people the computer plays."""
        self.clear()
        self._command("Edit King")
        self._pick_player(people)
        self._king_line("Edit Name")
        self._dialog("EDITKINGNAME")
        self.p.answer(fields=[leader, tribe, adjective], button="OK")
        time.sleep(STEP)
        self._king_line("No Changes")
        self.clear()

    def meet(self, civ: int) -> None:
        """Contact with civilization `civ`, as an explorer makes it: our Warriors created two tiles from one of its
        units, on land, and stepped beside it. What the contact brings (its emissary) is left standing."""
        from ..world import Direction
        me = self.p.view.my_civ
        mine = self.p.rulebook.people(self.p.view.me().leader)
        theirs = next(u for u in self.p._raw.units() if u.owner == civ)
        m = self.p._raw.map()
        taken = {(u.x, u.y) for u in self.p._raw.units()}

        def free_land(at: Position) -> bool:
            return 0 <= at.y < m.height and m.tile(at.x % m.width, at.y).terrain & 0x0F != OCEAN \
                and (at.x % m.width, at.y) not in taken

        start = Position(theirs.x, theirs.y)
        way = next((d for d in Direction if free_land(start.step(d, m.width))
                    and free_land(start.step(d, m.width).step(d, m.width))), None)
        if way is None or mine is None or me == civ:
            raise Civ2Error(f"no way to meet civilization {civ} from its unit at {start}")
        near = start.step(way, m.width)
        far = near.step(way, m.width)
        self.create_unit("Warriors", far, mine.adjective)
        warriors = next(u for u in self.p.world.survey(with_map=False).units if u.position == far)
        back = next(d for d in Direction if far.step(d, m.width) == near)
        self.p.units.commit(self.p.units.plan(self.p.units.activate(warriors)).move(back))

    def copy_improvements(self, city: Position, from_city: str) -> None:
        """Edit City → "Copy Another City's Improvements": the city at `city` gets `from_city`'s buildings."""
        self.cursor_to(city)
        self._command("Edit City")
        self._dialog("CITYEDIT")
        self.p.answer(option="Copy Another City's Improvements", button="OK")
        time.sleep(STEP)
        self._dialog("COPYCITY")
        self.p.answer(option=from_city, button="OK")
        time.sleep(STEP)
        self._dialog("CITYEDIT")                              # the editor always comes back for the next change
        self.p.answer(option="No Changes", button="OK")
        time.sleep(STEP)
        self.clear()

    def set_city_size(self, city: Position, size: int) -> None:
        """Edit City → "Change Size": the city at `city` gets `size` citizens (the game arranges them at its owner's
        next reckoning)."""
        self.cursor_to(city)
        self._command("Edit City")
        self._dialog("CITYEDIT")
        self.p.answer(option="Change Size", button="OK")
        time.sleep(STEP)
        self._dialog("SETCITYSIZE")
        self.p.answer(text=str(size), button="OK")
        time.sleep(STEP)
        d = self.p.dialog()
        if d is not None and d.section == "CITYEDIT":         # the editor comes back for the next change
            self.p.answer(option="No Changes", button="OK")
            time.sleep(STEP)
        self.clear()

    def units_at(self, at: Position) -> tuple[Unit, ...]:
        return self.p.world.survey(with_map=False).units_at(at)


def export(p: "Player", name: str, dest: "Path", container: str = "civ2-dev") -> None:
    """Saves the game as `name` in the game directory and copies the file out to `dest`."""
    import subprocess

    from .host import ENGINE
    p.save_game(name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.check_call([ENGINE, "cp", f"{container}:/home/civ/civ2/{name}", str(dest)])
