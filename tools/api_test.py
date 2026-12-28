#!/usr/bin/env python3
"""Regression test of the bot API against a single-player instance (senior.sav: the Spanish, turn 112) and the fixtures.

  tools/api_test.py [--build] [--keep] [-k TEXT] [-j N] [--coverage] [--screen WxH]
                                  ~6 min; --keep leaves the instances running (noVNC :16110)

-j N runs the checks in N game instances side by side (slots 1..N, noVNC :16110, :16130, ...): the checks that build
on each other in the first, the ones with their own fixture shared among all of them, longest first. Each instance
is a whole game under Wine - mind the Podman machine's CPUs and memory.

Every check goes through the Player API, i.e. the same path a bot uses. --coverage records what the run exercised
in arena/coverage/api-test/ (tools/coverage.py). --screen 1024x768 runs the games at another screen size than the
image's (1280x960); an instance left running with another size is started anew.
"""
from __future__ import annotations

import argparse
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python/civ2bot"))
if "--coverage" in sys.argv:                     # before the library is imported: it starts recording as it loads
    os.environ["CIV2BOT_COVERAGE"] = str(ROOT / "arena/coverage/api-test")

from civ2bot import Civ2Error, Player          # noqa: E402
from civ2bot.plans import NotActivated, NotBeside, PlanRejected          # noqa: E402
from civ2bot.dev.host import ENGINE, build_dll_command, screen_size   # noqa: E402
from civ2bot.match import Match          # noqa: E402
from civ2bot.diplomacy import Attitude          # noqa: E402
from civ2bot.world import Good, Government, Position, Terrain, Treaty, UnitOrders          # noqa: E402
from civ2bot.rulebook import Ability, People          # noqa: E402

RESULTS: list[tuple[int, str, bool, str]] = []    # (the check's place in the listing, name, ok, detail)
EVENTS: list = []                                  # (event, the dialog's text) for everything settle() acknowledged
RUNNING = threading.local()                        # .place: the place of the check this thread runs


def check(name):
    def deco(fn):
        def run(p):
            t0 = time.time()
            place = getattr(RUNNING, "place", 0)
            try:
                detail = fn(p) or ""
                RESULTS.append((place, name, True, f"{detail} ({time.time() - t0:.1f} s)"))
            except (Exception, SystemExit) as e:    # noqa: BLE001 – the test should carry on (a sys.exit deep in a
                # helper - a game directory missing - ended the thread without a word, and the run said 0/0 OK)
                RESULTS.append((place, name, False, f"{type(e).__name__}: {e}"))
                traceback.print_exc()
        run.__name__ = fn.__name__
        return run
    return deco


FIXTURE_REST_MS = 500                    # the game at rest this long after a load before a check acts


def fixture(m, save: str):
    """Loads a fixture into a freshly started game process.

    The checks share one instance, and a game carries more state than a save file restores - a conversation half
    begun, a window left open, an advisor's report still to come. Restarting the process costs a few seconds and
    makes each check answer for itself: a failure no longer takes the ones after it with it."""
    if not m.host.running() or m.host.ui is None:
        m.start(save=save)
    else:
        main_menu(m)
        m.load(save)
    p = m.players()[0]
    # the game goes on bringing its first unit up for a moment after the load (the unit up, then none, then up
    # again): a check that acts at once found its unit gone (StaleSnapshot) or its key taken for nothing ("offered
    # nothing", t_incite 2 in 5 at a load of 20) - a player waits for the screen to come to rest
    p.client.settled(still_ms=FIXTURE_REST_MS, timeout=10)
    return p


def main_menu(m):
    """A freshly started game process at its main menu."""
    if not m.host.running() or m.host.ui is None:
        m.start(save="senior.sav")                                       # sets up the UI handle
    m.host.ui.restart()
    end = time.time() + 60
    while time.time() < end:
        try:
            p = m.players()[0]
            if p.lobby.at_main_menu():
                return p
        except Civ2Error:
            pass
        time.sleep(0.5)
    raise AssertionError("the restarted game never reached the main menu")


def settle(p: Player, timeout: float = 60) -> str:
    """Acknowledge event dialogs/city windows until the game waits for us (a unit or the end of the turn)."""
    end = time.time() + timeout
    while time.time() < end:
        s = p.wait(timeout=0.5, poll=0.05)
        if s == "dialog":
            d = p.decisions.pending()
            if d is not None and d.event is not None:
                EVENTS.append((d.event, f"{d.title} {d.message}"))   # an emissary's people comes from the title
            p.answer(button=p.dialog().buttons[0])
        elif s == "city":
            p.city_button("Exit")
            time.sleep(0.3)
        elif s == "unit":
            time.sleep(0.6)                         # the reports at the start of the turn come in batches
            if p.situation() == "unit":
                return s
        elif p.viewing_pieces():
            p.turn.resume_moving()
        elif p.end_of_turn_prompt():
            time.sleep(0.5)
            if p.end_of_turn_prompt():
                return "end_of_turn"
    raise TimeoutError("the game never came to rest")


def next_turn(p: Player) -> None:
    """Ends the turn and waits for the next one. "End Player Turn" with units left gives the End of Turn prompt first,
    and the first key after a load can be lost – repeat until the turn number changes."""
    turn = p.world.clock().turn
    while p.world.clock().turn == turn:
        settle(p)
        p.end_turn()
        time.sleep(1)
        settle(p, timeout=120)


@check("view: the player's information")
def t_view(p):
    ping = p.client.ping()                                               # the DLL's patches and the instance's settings
    end = time.time() + 15
    while "timerfix=loading" in ping and time.time() < end:              # timerdll comes a moment into the game
        time.sleep(0.5)
        ping = p.client.ping()
    assert "cpufix=ours" in ping and "attitudefix=ours" in ping and "city0fix=ours" in ping and "timerfix=ours" in ping \
        and "shiftdrag=ours" in ping and "config=file" in ping, ping
    g, me = p.view.game(), p.view.me()
    assert (g.turn, g.year, g.my_civ) == (112, 220, 4), g
    assert me.gold == 427 and me.government_name == "monarchy", me
    cities = {c.name for c in p.view.my_cities()}
    assert {"Madrid", "Seville", "Cordoba"} <= cities and len(cities) == 8, cities
    assert len(p.view.my_units()) == 18
    foreign = p.view.visible_units()
    assert 0 < len(foreign) < 20 and all(u.owner != 4 for u in foreign)
    known = {c.name: c.size for c in p.view.known_cities()}
    assert known.get("Kyoto") == 3 and "Madrid" not in known, known
    assert "Carthage" not in known                                   # "known" to the game but on an unexplored tile
    return f"{len(foreign)} visible foreign units, {len(known)} known cities"


@check("view: does not leak hidden state")
def t_no_leak(p):
    """The boundary is kept by the bot server (viewfilter.c): even someone reading 'raw' sees only the player's world."""
    raw_units = p.view._raw.units()
    foreign = [u for u in raw_units if u.owner != 4]
    shown = p.view.visible_units()
    assert foreign and len(foreign) == len(shown), (len(foreign), len(shown))
    assert all(u.visibility == 1 << 4 and u.home_city == 0xFF and u.goto_x == -1 and u.id == 1 for u in foreign), foreign[:2]
    cities = p.view._raw.cities()
    assert {c.name for c in cities if c.owner != 4} == {"Kyoto", "Karakorum", "Bokhara"}
    assert all(c.size == 0 and c.build_progress == 0 and c.improvements == [0] * 5 for c in cities if c.owner != 4)
    assert all(c.gold == 0 and c.techs == 0 for c in p.view._raw.civs() if c.index not in (0, 4))
    m = p.view._raw.map()
    total = (m.width // 2) * m.height
    explored = sum(1 for y in range(m.height) for x in range(y % 2, m.width, 2) if m.tile(x, y).visibility)
    assert 0 < len(p.view.known_map()) == explored < total
    assert all(fc.gold is None for fc in p.view.foreign_civs() if not fc.embassy)
    # the civ an emissary's leader plays, read in an audience before the game sets the contact flag (first contact)
    assert all((m := p.view.civ_in_audience(fc.leader)) is not None and m.index == fc.index for fc in p.view.foreign_civs())
    for refused in ("READ 655b28 8",                                     # the game header outside the shown fields: zeroed
                    ):
        assert set(p.client._request(refused)) <= set("0"), refused
    # The debug commands, in every spelling that reaches the same thing: the gate reads the argument, not the line.
    for command in ("READ 400000 16", "READ 64d000 64000", "POST 0 0 0 0", "SEND 0 0 0 0",
                    "SCREENTEXT 0", "SCREENTEXT 00", "SCREENTEXT 0x0", "SCREENTEXT 0 ", "SCREENTEXT  0"):
        try:
            p.client._request(command)
            raise AssertionError(f"{command!r} should be refused without CIV2BOT_DEBUG")
        except Civ2Error:
            pass
    cheat = next(i["id"] for i in p.client.menu() if i["text"].startswith("Toggle Cheat Mode"))
    try:
        p.client.command(cheat)
        raise AssertionError("the Cheat menu was reachable")
    except Civ2Error:
        pass
    return f"{len(foreign)} foreign units handed out (= those drawn), {explored}/{total} tiles, raw memory and Cheat refused"


@check("menu: actions and greyed-out choices")
def t_menu(p):
    labels = {a.label for a in p.actions()}
    assert {"Tax Rate", "Save Game", "City Status", "Foreign Minister"} <= labels, labels
    assert not any(a.menu in ("Cheat", "Editor") for a in p.actions())
    assert not p.can("Build New City")             # no active unit at the end of the turn
    try:
        p.do("Build New City")
        raise AssertionError("a greyed-out choice could be performed")
    except Civ2Error:
        pass
    return f"{len(labels)} available actions"


@check("dialog: read and answer (the foreign minister)")
def t_dialog(p):
    p.do("Foreign Minister")
    d = p._wait_dialog("REPORTFOREIGN")
    assert d.title == "Foreign Minister" and d.buttons, d
    assert "Cancel" in d.buttons and "Send Emissary" in d.buttons, d.buttons
    hwnd = d._info["buttons"][0]["hwnd"]
    p.answer(button="Cancel")
    time.sleep(0.5)
    end = time.time() + 5
    while p.dialog() and time.time() < end:        # possible follow-up dialog
        p.answer(button=p.dialog().buttons[0])
    assert p.dialog() is None
    # The dialog's own windows live on after it closes, holding their text and answering a click. Nothing of
    # that is on the screen any more, so the API must not read it or press it either.
    for command in (f"SCREENTEXT {hwnd:x}", f"WINTEXT {hwnd:x}", f"CHECKED {hwnd:x}", f"CLICK {hwnd:x}"):
        try:
            p.client._request(command)
            raise AssertionError(f"{command.split()[0]} answered for a closed dialog's button")
        except Civ2Error:
            pass
    return f"buttons {d.buttons}"


@check("dialog: answered with a report the game opened over it (closed first), and an advisor's page meeting a question")
def t_dialog_under_report(p):
    from civ2bot.client import QuestionPending
    from civ2bot.screen import LayerKind, State
    wonders = next(a.id for a in p.actions() if a.label == "Wonders of the World")     # the World menu's, not the Civilopedia's

    def report_over_question():
        # a menu command given as a question came up is taken inside the question's loop: the report opens over it
        # (b777's Wonders of the World over a caravan's question, answered every 10 s for 20 minutes)
        p.do("Foreign Minister")
        p._wait_dialog("REPORTFOREIGN")
        p.client.command(wonders)
        end = time.time() + 5
        while time.time() < end and p.screen(turn=False).state is not State.REPORT:
            time.sleep(0.05)
        over = p.screen(turn=False).over_dialog()
        assert [l.kind for l in over] == [LayerKind.REPORT], p.screen(turn=False).layers
    report_over_question()
    began = time.time()
    p.answer(button="Cancel")
    took = time.time() - began
    screen = p.screen(turn=False)
    assert p.dialog() is None and not screen.windows and took < 3, ([l.kind for l in screen.layers], f"{took:.1f} s")
    # the advisor's page that meets the question instead of its report does not answer it: it gives it back
    # (the screen looked at before the question came up, the command landing in it: the look and the guard are
    # stepped over here to make the race)
    page, ids = p.advisors.page, {}
    for a in p.actions():
        ids.setdefault(a.label, a.id)
    p.do("Foreign Minister")
    p._wait_dialog("REPORTFOREIGN")
    p.clear_for, p.can, p.do = (lambda what: None), (lambda label: True), (lambda label: p.client.command(ids[label]))
    gave_back = False
    try:
        page("Wonders of the World")
    except QuestionPending:
        gave_back = True
    finally:
        del p.clear_for, p.can, p.do
    p.answer(button="Cancel")                      # a report that opened after the page gave up is closed first
    time.sleep(0.3)
    left = p.screen(turn=False)
    # (answered before the verdict: a question left standing took the checks after it down with it - a race made on
    # purpose, which on a loaded machine the report can win: the page then read it)
    assert gave_back, "the page answered the question in its way"
    assert p.dialog() is None and not left.windows, [l.kind for l in left.layers]
    return f"answered in {took:.1f} s with the report closed first"


@check("city: open via map click, change production (list), close")
def t_production(p):
    building = lambda: next(c for c in p.view.my_cities() if c.name == "Cordoba").building
    before = building()
    cs = p.open_city("Cordoba")
    assert cs.city.name == "Cordoba" and p.situation() == "city"
    p.city_button("Change")
    d = p._wait_dialog("PRODUCTION")
    assert d.buttons == ["OK", "Auto", "Help"] and d.selected >= 0, d.buttons
    p.answer(option="Library")
    time.sleep(0.4)
    p.city_button("Exit")
    time.sleep(0.5)
    assert building() != before and p.city_screen() is None, (before, building())
    changed = building()
    p.set_production("Cordoba", "Temple")                               # the same in one call: open, Change, pick
    time.sleep(0.5)
    assert building() != changed and p.city_screen() is None, (changed, building())
    return f"build code {before} → {changed} → {building()}"


@check("windows: read the status panel, city window and advisors; close")
def t_windows(p):
    kinds = [w.kind for w in p.windows()]
    assert sorted(kinds) == ["map", "status", "world"], kinds
    status = p.window("status").lines()
    assert "A.D. 220" in status and any(l.startswith("427 Gold") for l in status), status
    cs = p.open_city("Madrid")
    lines = cs.window.lines()
    assert any(l.startswith("City of Madrid") for l in lines) and any("Granary" in l for l in lines), lines[:5]
    assert set(cs.buttons) == {"Buy", "Change", "Info", "Map", "Rename", "Happy", "View", "Exit"}, cs.buttons
    p.city_button("Exit")
    time.sleep(0.5)
    p.do("City Status")
    time.sleep(1.2)
    assert p.situation() == "window"
    adv = p.window("other")
    assert adv.title == "CITY STATUS" and any("Seville" in l and "Great Library" in l for l in adv.lines()), adv.lines()[:6]
    p.click_control(adv, "Close")
    time.sleep(0.6)
    assert p.situation() == "idle"
    # the screen as a state: the city window with an advisor over it, cleared back to the map in one call
    from civ2bot.screen import Gesture, LayerKind, State
    p.open_city("Madrid")
    p.do("City Status")
    time.sleep(1.2)
    screen = p.screen()
    assert [l.kind for l in screen.to_clear()] == [LayerKind.REPORT, LayerKind.CITY], screen.layers
    assert screen.state is State.CITY and not screen.allows(Gesture.MAP_CLICK), screen.state
    began = time.time()
    left = p.turn.clear()
    after = p.screen()
    assert left not in (State.CITY, State.REPORT) and after.allows(Gesture.MAP_CLICK), \
        (left, [l.kind for l in after.layers], f"{time.time() - began:.1f} s")
    return f"city window {len(lines)} lines, advisor {len(adv.lines())} lines; cleared to {left.value}"


@check("census: every window known by what it is (map, panels, city, an advisor over it, a dialog with its advisors' notes) and the one awaiting input")
def t_census(p):
    from civ2bot.census import Awaiting, Evidence, WindowRole
    from civ2bot.client import ROLES_VERSION

    def taken(want, wait=3.0):
        end = time.time() + wait
        while True:
            c = p.census()
            if c.awaiting is want or time.time() > end:
                break
            time.sleep(0.2)
        assert c.awaiting is want and not c.unknown and not c.phantom_dialog, (want, c.describe(), c.unknown)
        roles = [w.role for w in c.windows if w.role not in (WindowRole.CONTROL, WindowRole.MAIN)]
        return c, roles

    assert p.client.version() >= ROLES_VERSION, p.client.version()
    c, roles = taken(Awaiting.END_OF_TURN)
    # the list is in z-order, and a click on the World window brings it forward (center_on uses it where the map
    # shows too little, as on a smaller screen): the same three windows, whatever their order
    assert sorted(roles, key=lambda r: r.value) == [WindowRole.MAP, WindowRole.STATUS, WindowRole.WORLD], roles
    assert all(w.evidence is Evidence.GRAPHICS for w in c.windows if w.role in (WindowRole.MAP, WindowRole.STATUS,
                                                                              WindowRole.WORLD)), c.windows
    seen = [c.describe()]
    p.open_city("Madrid")
    c, roles = taken(Awaiting.CITY)
    assert roles[0] is WindowRole.CITY and next(w for w in c.windows if w.awaits_input).role is WindowRole.CITY, roles
    seen.append(c.describe())
    p.do("City Status")                              # an advisor over the city window
    c, roles = taken(Awaiting.CITY, wait=0)
    end = time.time() + 3
    while WindowRole.REPORT not in roles and time.time() < end:
        time.sleep(0.2)
        c, roles = taken(Awaiting.CITY, wait=0)
    assert roles[:2] == [WindowRole.REPORT, WindowRole.CITY], roles
    seen.append(c.describe())
    p.turn.clear()
    p.open_city("Madrid")
    p.city_button("Change")                          # a dialog over the city window, its advisors' notes beside it
    p._wait_dialog("PRODUCTION")
    c, roles = taken(Awaiting.DIALOG)
    up = next(w for w in c.windows if w.awaits_input)
    assert up.role is WindowRole.DIALOG and up.section == "PRODUCTION" and up.evidence is Evidence.GRAPHICS, up
    assert roles[0] is WindowRole.DIALOG and WindowRole.CITY in roles and WindowRole.MAP in roles, roles
    assert set(roles) <= {WindowRole.DIALOG, WindowRole.ADVICE, WindowRole.CITY, WindowRole.MAP, WindowRole.STATUS,
                          WindowRole.WORLD}, roles
    seen.append(c.describe())
    p.answer(button="OK")                            # the build preselected: the one the city has
    time.sleep(0.4)
    p.turn.clear()
    p.do("Foreign Minister")                         # a dialog over the map alone
    p._wait_dialog("REPORTFOREIGN")
    c, roles = taken(Awaiting.DIALOG)
    assert roles[0] is WindowRole.DIALOG and c.dialog_section == "REPORTFOREIGN", roles
    p.answer(button="Cancel")
    time.sleep(0.5)
    c, roles = taken(Awaiting.END_OF_TURN)
    assert sorted(roles, key=lambda r: r.value) == [WindowRole.MAP, WindowRole.STATUS, WindowRole.WORLD], roles
    return " | ".join(seen)


@check("reference: the rulebook's lists, the map's geometry, a route, a city's commerce and tiles, the trade goods")
def t_reference(p):
    """The read-only helpers a bot leans on, each asked once against senior.sav."""
    from civ2bot import kit
    from civ2bot.rules import improvement_names, unit_names
    from civ2bot.world import Direction, city_radius
    rb = p.rulebook
    assert "Settlers" in rb.unit_kinds and "Temple" in rb.improvements and "Alphabet" in rb.advances, rb.advances[:3]
    # the keys are the game's own places in its tables: every standard name where its key points, and back
    from civ2bot.rulebook import AdvanceKey, ImprovementKey, UnitKey
    import re as _re
    norm = lambda n: _re.sub(r"[^A-Z0-9]", "", n.upper())
    for key in AdvanceKey:
        assert rb.advance_of(key).key is key and norm(rb.advance_of(key).name).endswith(norm(key.name).removeprefix("THE")), key
    assert all(rb.improvement_of(k).key is k for k in ImprovementKey) and all(rb.unit_type_of(k).key is k for k in UnitKey)
    assert (rb.improvement_of(ImprovementKey.TEMPLE).name, rb.unit_type_of(UnitKey.ENGINEERS).name,
            rb.advance_of(AdvanceKey.MONARCHY).name) == ("Temple", "Engineers", "Monarchy")
    from civ2bot.dev.host import game_file
    rules = game_file(ROOT / "resources/civ2mpg", "RULES.TXT")
    assert "Settlers" in unit_names(rules)[0] and any("Palace" in n for n in improvement_names(rules))
    # @COSMIC as the file says it: the sizes an aqueduct and a sewer gate, the first unhappiness, the riot factor
    from civ2bot.rules import cosmic
    numbers = cosmic(rules)
    assert (rb.first_unhappy_size, rb.riot_factor, rb.aqueduct_size, rb.sewer_size) == tuple(numbers[7:11]), (rb, numbers[7:11])
    w = p.world.survey()
    m = w.map
    madrid = w.city("Madrid")
    kyoto = next(k for k in w.known_cities if k.name == "Kyoto")
    assert madrid is not None and w.known_city_at(kyoto.position) == kyoto
    assert kyoto.occupied, kyoto          # the flag the map draws beside a manned city: its zone of control is felt
    assert m.distance(madrid.position, kyoto.position) == madrid.position.distance_to(kyoto.position, m.width) > 0
    step = m.direction_towards(madrid.position, kyoto.position)
    assert step is not None and m.distance(madrid.position.step(step, m.width), kyoto.position) < \
        m.distance(madrid.position, kyoto.position)
    ring = list(m.city_radius(madrid.position))
    assert len(ring) == 21 and ring == list(city_radius(madrid.position, m.width, m.height)), len(ring)
    assert Direction.N.key == 0x68                                        # VK_NUMPAD8: the key the game moves N by
    land = {q for q, t in m.tiles.items() if t.terrain.is_land}
    way = kit.route(m, madrid.position, lambda q: q == kyoto.position, lambda q: q in land)
    assert way is not None and way[-1] == kyoto.position, way
    # a unit's route by the rules of one step (the Go To's way): to the tile beside Kyoto, on land, never zone to zone
    from civ2bot import civilopedia
    walker = next(u for u in w.units if civilopedia.heeds_zones(u.kind) and u.position in land)
    beside = set(m.adjacent(kyoto.position))
    walk = kit.route(m, walker.position, lambda q: q in beside, unit=walker, world=w)
    if walk is not None:
        allied = {q.civ for q in w.powers if Treaty.ALLIANCE in q.treaties}
        zones = set(civilopedia.zone_owners(m, w.sighted_units, w.known_cities,
                                            lambda o: o != w.my_civ and o not in allied))
        cities = {c.position for c in w.cities} | {k.position for k in w.known_cities}
        held, here = {u.position for u in w.units}, walker.position
        for q in walk:
            assert q in land and civilopedia.zone_step_allowed(here, q, zones, cities, held), (here, q)
            here = q
    from civ2bot.civilopedia import Yield, despotism
    assert despotism(Yield(3, 1, 2)) == Yield(2, 1, 2), despotism(Yield(3, 1, 2))   # one off what is above two
    commerce = p.cities.commerce("Madrid")
    p.turn.close_city()
    tiles = p.cities.survey("Madrid")                                     # a citizen tries each tile; left untouched
    p.turn.close_city()
    goods = p.advisors.trade_goods()
    from civ2bot.world import Good
    assert commerce is not None and tiles and Good.CLOTH in goods, (commerce, len(tiles), goods[:3])
    return (f"{len(rb.unit_kinds)} unit kinds, {len(rb.improvements)} improvements, {len(rb.advances)} advances; "
            f"Madrid → Kyoto {len(way)} moves; {walker.kind} to Kyoto's side "
            f"{'no way' if walk is None else f'{len(walk)} steps'}; {len(tiles)} tiles measured; {len(goods)} trade goods")


@check("the tax window: read and drag the sliders")
def t_rates(p):
    shown = p.set_rates(40, 40, 20)
    time.sleep(0.4)
    me = p.view.me()
    assert (shown["Taxes"], shown["Science"], shown["Luxuries"]) == (40, 40, 20), shown
    assert (me.tax_rate, me.science_rate) == (4, 4), me
    assert any("4.2.4" in l for l in p.window("status").lines())
    p.set_rates(30, 50, 20)
    time.sleep(0.4)
    assert (p.view.me().tax_rate, p.view.me().science_rate) == (3, 5)
    return "30/50/20 → 40/40/20 → back"


@check("the tax window: a report closed with OK, never a question")
def t_tax_window(p):
    from civ2bot.screen import LayerKind, State
    from civ2bot.turn import Attention
    from civ2bot.words import Line
    p.do(Line.TAX_RATE)                              # Kingdom → Tax Rate, as a player opens it
    end = time.time() + 5
    while p.tax_window() is None and time.time() < end:
        time.sleep(0.05)
    w = p.tax_window()
    assert w is not None and w.kind == "other" and w.title == Line.DISTRIBUTE_THE_WEALTH, w
    s = p.screen(turn=False)
    assert s.state is State.REPORT and s.top is not None and s.top.kind is LayerKind.REPORT and s.dialog is None, s
    assert p.dialog() is None and p.turn.attention() is Attention.WINDOW
    shown = p.rates()
    assert shown is not None and shown["Taxes"] + shown["Science"] + shown["Luxuries"] == 100, shown
    state = p.turn.clear()                           # the stuck closer's and clear_for's way: its OK
    assert p.tax_window() is None and state is not State.REPORT, (state, p.windows())
    return f"listed as {w.kind!r}, {s.state.value}, closed with OK ({state.value})"


@check("science: report, goal list, research goal with advice, a goal none leads to, rejection")
def t_science(p):
    from civ2bot import PlanRejected
    from civ2bot.rulebook import AdvanceKey
    named = p.rulebook.advance_of
    report = p.science.report()
    assert report.researching is named(AdvanceKey.MONOTHEISM) and report.turns_per_discovery == 17, report
    assert {named(AdvanceKey.ALPHABET), named(AdvanceKey.MONARCHY)} <= set(report.advances) and len(report.advances) >= 20, report
    goals = p.science.goals()
    assert named(AdvanceKey.REPUBLIC) in goals and named(AdvanceKey.ALPHABET) not in goals and len(goals) > 50, goals[:5]
    advice = p.science.set_goal(named(AdvanceKey.SANITATION))
    assert advice.research_next and all(a in goals for a in advice.research_next), advice
    # senior.sav: the advisor finds no advance on offer that leads to Mathematics (and to all that needs it)
    near = named(AdvanceKey.MATHEMATICS)
    direct = p.science.set_goal(near)
    assert not direct.research_next and direct.message, direct               # RESEARCHNONE, answered
    assert p.turn.attention().name == "END_OF_TURN"                      # the advisor closed behind the reply
    try:
        p.science.set_goal(named(AdvanceKey.ALPHABET))
        raise AssertionError("a known advance must not be settable as a goal")
    except PlanRejected:
        pass
    assert p.turn.attention().name == "END_OF_TURN"                      # everything closed again
    return (f"{len(report.advances)} advances, {len(goals)} possible goals; towards Sanitation: "
            f"{', '.join(map(str, advice.research_next))}; {near}: {direct.message!r}")


@check("city: citizens and land – snapshot, plan, evaluate, commit, rejection")
def t_city_plan(p):
    from civ2bot.city import PlanRejected, Specialist, Step, TileOffset
    city = p.cities.auto_arrange("Madrid").after
    assert city.size == 6 and len(city.citizens) == 6 and len(city.tiles) == 21 and not city.specialists
    assert city.arrangement.citizens == 6 and all(c.works_land for c in city.citizens)
    happy = city.happiness                                                      # the Happy panel: Madrid's Colosseum
    assert happy and happy.settled(Step.IMPROVEMENTS) == 2, happy               # settles the two the base left unhappy
    assert happy.cheered(Step.IMPROVEMENTS) == 0, happy                         # ... and makes nobody happy
    assert (happy.final.happy, happy.final.content, happy.final.unhappy) == (0, 6, 0), happy.final
    assert city.tile(TileOffset(0, 0)).worked and city.totals.food_surplus == 3, city.totals
    src = sorted(t.offset for t in city.worked_tiles)[0]
    dst = next(t.offset for t in city.free_tiles if t.terrain is Terrain.OCEAN)
    plan = city.plan().move(src, dst)
    assert not plan.problems and dst in plan.target.worked and src not in plan.target.worked
    out = p.cities.evaluate(plan)
    assert not out.committed and out.delta, out.delta
    assert p.cities.inspect("Madrid").arrangement == city.arrangement          # untouched after evaluate
    tried = p.cities.attempt(plan, lambda o: False)                             # carried out, judged, put back
    assert not tried.committed and tried.delta == out.delta, tried.delta
    assert p.cities.inspect("Madrid").arrangement == city.arrangement
    kept = p.cities.attempt(plan, lambda o: o.after.totals.trade is not None)   # carried out and kept
    assert kept.committed and p.cities.inspect("Madrid").arrangement == plan.target
    p.cities.commit(p.cities.inspect("Madrid").plan().move(dst, src))          # back as it was
    assert Specialist.ENTERTAINER.next is Specialist.TAXMAN                     # the order a click cycles them in
    out = p.cities.commit(city.plan().release(src).assign(0, Specialist.SCIENTIST))
    assert out.committed and [c.specialist for c in out.after.specialists] == [Specialist.SCIENTIST]
    assert out.delta.get("science", 0) > 0, out.delta
    assert city.plan().work(dst).problems                                       # no free citizen
    try:
        p.cities.commit(city.plan().release(src))                               # the plan is based on an old snapshot
        raise AssertionError("a stale plan was accepted")
    except PlanRejected:
        pass
    now = p.cities.inspect("Madrid")
    p.cities.commit(now.plan().work(src))
    assert p.cities.inspect("Madrid").arrangement == city.arrangement
    p.city_button("Exit")
    time.sleep(0.4)
    return f"evaluate gave {len(out.delta)} changed totals; atomic commit and rejection OK"


@check("the world: typed snapshot")
def t_world(p):
    from civ2bot.world import Position, Terrain
    w = p.world.survey()
    assert str(w.clock) == "A.D. 220" and w.my_civ == 4 and len(w.units) == 18 and len(w.cities) == 8
    madrid = w.city("Madrid")
    assert madrid.position == Position(17, 3) and madrid.size == 6 and madrid.building.name in ("Aqueduct", "Library")
    assert {u.kind.name for u in w.units} >= {"Settlers", "Phalanx", "Caravan"}, {u.kind for u in w.units}
    assert all(s.owner != 4 for s in w.sighted_units) and {k.name for k in w.known_cities} >= {"Kyoto"}
    assert w.map.get(madrid.position).terrain in Terrain and w.map.get(Position(60, 40)) is None
    assert all(pw.intelligence is None for pw in w.powers)            # no embassies in this save file
    villages = [t for t in w.map.tiles.values() if t.hut]
    assert all(t.terrain is not Terrain.OCEAN for t in villages), villages   # the game's rule: on land nobody visited
    from civ2bot.civilopedia import turns_left
    g = p.view.game()
    assert g.map_area > 0 and 0 < turns_left(g.turn, g.year, g.difficulty, g.map_area) < 600, g
    return (f"{len(w.map.tiles)} known tiles ({len(villages)} with a village), {len(w.powers)} known powers, "
            f"{turns_left(g.turn, g.year, g.difficulty, g.map_area)} turns left")


@check("special resources: where the map draws them, and what the city window counts")
def t_specials(p):
    """The special of a tile (civilopedia.special_resource) is the game's own: the shields of every city's worked
    tiles, counted with the specials, are the city window's to within a shield or two for all of them together -
    without the specials the model misses a fifth of them (senior.sav: 2 against 20). Their food is the window's
    exactly: what the city eats ("Food: 13") and what is left over ("Surplus: 3"). Their trade is the window's trade and
    corruption together in the cities without trade routes."""
    from civ2bot import civilopedia as C
    gov = p.realm.inspect().government
    counted = missed = shown = 0
    specials = 0
    trades = []                                          # a city without routes: what its tiles trade, and the window's
    for city in p.world.survey(with_map=False).cities:
        d = p.cities.inspect(city.position)
        worked = [t for t in d.tiles if t.worked and t.terrain is not None]
        specials += sum(1 for t in worked if t.special)
        shields = [C.govern(C.tile_yield(t.terrain, t.river, t.improvements, city_center=t.is_center,
                                         special=sp), gov).shields for t in worked for sp in (t.special,)]
        plain = [C.govern(C.tile_yield(t.terrain, t.river, t.improvements, city_center=t.is_center), gov).shields
                 for t in worked]
        food = sum(C.govern(C.tile_yield(t.terrain, t.river, t.improvements, city_center=t.is_center,
                                         special=t.special), gov).food for t in worked)
        assert food == d.totals.food_produced, (city.name, food, d.totals)   # "Food: 13 Surplus: 3" - 16 in all
        if not p.cities.commerce(city.position).routes:
            trade = sum(C.govern(C.tile_yield(t.terrain, t.river, t.improvements, city_center=t.is_center,
                                              special=t.special), gov).trade for t in worked)
            trades.append((city.name, trade, (d.totals.trade or 0) + (d.totals.corruption or 0)))
        shown += d.totals.shields or 0
        counted += abs(sum(shields) - (d.totals.shields or 0))
        missed += abs(sum(plain) - (d.totals.shields or 0))
        p.turn.close_city()
    # (an arrow of Toledo's comes from no tile we can tell; a wrong special would put every city working one out)
    assert len(trades) >= 4 and sum(abs(made - said) for _, made, said in trades) <= 1, trades
    assert specials > 0 and counted <= 3 and missed > 3 * counted, (specials, counted, missed)
    return f"{specials} specials worked; shields off by {counted} of {shown} with them, {missed} without; the trade of {len(trades)} cities"


@check("the realm: budget, evaluate (reversible), rejection")
def t_realm(p):
    from civ2bot import PlanRejected
    realm = p.realm.inspect()
    assert (realm.gold, realm.government, realm.researching) == (427, Government.MONARCHY, p.rulebook.advance_named("Monotheism")), realm
    plan = p.realm.plan()
    assert plan.budget.maximum_rate == 70 and plan.budget.government is Government.MONARCHY and plan.budget.cost == 13, plan.budget
    assert plan.set(80, 10, 10).problems and plan.set(50, 50, 10).problems
    out = p.realm.evaluate(plan.set(60, 20, 20))
    assert not out.committed and out.after.net > out.before.net and out.after.discovery_turns > out.before.discovery_turns
    assert p.realm.inspect().rates == realm.rates                      # untouched after evaluate
    from civ2bot.realm import Rates
    each = p.realm.evaluate_each(plan, (Rates(60, 20, 20), Rates(80, 10, 10), Rates(50, 30, 20)))
    assert each[1] is None and each[0] is not None and each[2] is not None, each
    assert each[0].after == out.after and each[2].after.net < each[0].after.net, (each, out)   # the same figures, in one window
    assert p.realm.inspect().rates == realm.rates                      # untouched after evaluate_each
    try:
        p.realm.commit(plan.set(80, 10, 10))
        raise AssertionError("disallowed rates were accepted")
    except PlanRejected:
        pass
    return f"60/20/20 would give net {out.after.net} (now {out.before.net}), a discovery every {out.after.discovery_turns} turns"


@check("the log: an action on the game, its commands and the turn's summary written by the library")
def t_log(p):
    from civ2bot import logs
    with logs.captured() as got:
        turn = p.world.clock().turn
        logs.set_turn(turn)
        p.realm.evaluate(p.realm.plan().set(60, 20, 20))
        logs.set_turn(turn + 1)                          # the turn's summary is written as the turn changes
    acts = [r for r in got.records if r.data.get("action") == logs.ActionKind.RATES_EVALUATE.name]
    wire = [r for r in got.records if r.stream is logs.Stream.WIRE]
    # with -j the other checks' threads write into the same process's log meanwhile: their records may be here too
    summary = next(r for r in got.records if r.about(logs.ApiTopic.SUMMARY)
                   and logs.ActionKind.RATES_EVALUATE.name in r.data.get("actions", {}))
    assert len(acts) == 1 and acts[0].data["ending"] == logs.Ending.DONE.name and acts[0].data["calls"] > 0, acts
    assert wire and all(r.level is logs.Level.TRACE for r in wire), wire[:3]
    tally = summary.data["actions"][logs.ActionKind.RATES_EVALUATE.name]
    assert summary.turn == turn and tally["count"] >= 1 and tally["calls"] >= acts[0].data["calls"], summary
    return (f"rates tried in {acts[0].data['seconds']} s with {acts[0].data['calls']} commands "
            f"({len({r.text.split()[0] for r in wire})} kinds); the summary: {summary.text}")


@check("trade: the city's supply/demand and Supply and Demand as typed objects")
def t_trade(p):
    from civ2bot import PlanRejected
    commerce = p.cities.inspect("Madrid").commerce
    p.turn.close_city()
    time.sleep(0.5)
    assert commerce is not None and [c.good for c in commerce.supplies] == [Good.COAL, Good.SALT, Good.CLOTH], commerce
    assert [c.available for c in commerce.supplies] == [True, True, False] and commerce.wants("Gold"), commerce    # "(Cloth)"
    traders = p.advisors.supply_and_demand("Cloth")
    carthage = next(t for t in traders if t.city.name == "Carthage")
    assert (carthage.people, carthage.supplies) == (p.rulebook.people_named("Carthaginians"), False) and any(t.people is None for t in traders), traders
    assert p.dialog() is None and not any(w.title.startswith("TRADE") for w in p.windows())
    try:
        p.advisors.supply_and_demand("Spam")
        raise AssertionError("an unknown commodity was accepted")
    except PlanRejected:
        pass
    time.sleep(0.5)
    assert p.dialog() is None and not any(w.title.startswith("TRADE") for w in p.windows())
    return f"Madrid supplies {[str(c.good) for c in commerce.supplies]}; {len(traders)} cities trade in Cloth"


@check("trade: a commodity trader of a tribe named blank is read with its people")
def t_trade_blank_tribe(m):
    """Supply and Demand writes a foreign city's tribe before its size ("Carthage(Carthaginian, 8) Demands ...");
    with the Carthaginians' names made blank (Edit Name) the row reads "Carthage(, 8) ...", and the row's people is
    the one people in play named blank - the Carthaginians by their id, never one of ours or an unknown."""
    from civ2bot.dev.cheat import Cheat
    if not m.host.running():
        m.start(save="senior.sav")
    m.host.ui.restart({"CIV2BOT_DEBUG": "1"})
    try:
        m.host.ui.load_save("senior.sav")
        p = m.players()[0]
        p.client.settled(still_ms=FIXTURE_REST_MS, timeout=10)
        carthaginians = p.rulebook.people_named("Carthaginians")
        assert carthaginians is not None, p.rulebook.in_play
        cheat = Cheat(p)
        cheat.clear()
        cheat.on()
        cheat.edit_names(carthaginians.adjective, tribe="", adjective="")
        cheat.off()
        p = m.players()[0]                                                 # the rules read anew: the tribe blank
        blank = p.rulebook.people_told("")
        assert blank is not None and blank.id == carthaginians.id and blank.plural == "", blank
        traders = p.advisors.supply_and_demand("Cloth")
        carthage = next((t for t in traders if t.city.name == "Carthage"), None)
        assert carthage is not None and carthage.people == blank and not carthage.supplies, traders
        return f"Carthage's row read with the blank people (id {blank.id}); {len(traders)} cities trade in Cloth"
    finally:
        m.host.ui.restart()


@check("diplomacy: the counterpart's proposal as a typed object (price, target, yes/no index)")
def t_proposal(p):
    from civ2bot.proposals import ProposalKind
    talk = p.diplomacy.request_audience(p.rulebook.people_named("Japanese"))
    talk = p.diplomacy.say(talk, "proposal")
    talk = p.diplomacy.say(talk, "declare war")
    talk = p.diplomacy.say(talk, "Carthaginians")
    offer = talk.proposal
    assert offer and offer.kind is ProposalKind.MERCENARY and offer.against is p.rulebook.people_named("Carthaginians"), talk
    assert offer.we_pay and str(offer.we_pay) in " ".join(talk.heard + (talk.prompt,)), talk     # the amount is in the line
    assert "pay" in talk.choices[offer.accept] and "Never mind" in talk.choices[offer.refuse], talk
    talk = p.diplomacy.say(talk, talk.choices[offer.refuse])
    assert talk.topic == "DIPLOMACY" and talk.proposal is None, talk
    talk = p.diplomacy.end(talk)
    assert talk.is_over and p.diplomacy.current() is None and p.realm.inspect().gold == 427
    return f"{offer.kind.value}: {offer.we_pay} gold against the {offer.against.plural}"


@check("the build: build list, price without buying, change, buy with a price limit")
def t_build(p):
    named = p.rulebook.buildable_named
    prod = p.production.inspect("Madrid")
    library, battleship = named("Library"), named("Battleship")
    assert prod.option(library) and prod.option(library).turns and not prod.option(battleship)
    offer = p.production.price("Madrid")
    assert offer and offer.item == prod.building and offer.treasury == 427 and offer.cost > 0, offer
    assert p.production.plan("Madrid").change(battleship).problems
    other = library if prod.building != library else named("Courthouse")
    r = p.production.commit(p.production.plan("Madrid").change(other))
    assert r.complete and r.after.building == other, r
    r = p.production.commit(p.production.plan("Madrid").change(prod.building).buy(at_most=1))
    assert not r.complete and len(r.applied) == 1 and "limit" in r.reason and r.after.building == prod.building, r
    assert p.view.me().gold == 427                                     # nothing was bought
    p.turn.close_city()
    return f"{len(prod.options)} choices; {offer.item} costs {offer.cost} gold"


@check("turn: end the turn, event dialogs, new turn")
def t_end_turn(p):
    assert settle(p) == "end_of_turn"
    p.end_turn()
    time.sleep(1)
    state = settle(p, timeout=120)
    assert p.view.game().turn == 113 and state == "unit", (p.view.game().turn, state)
    from civ2bot.events import CityBuilt
    assert any(isinstance(e, CityBuilt) for e, _ in EVENTS), EVENTS          # the turn's reports as typed events
    from civ2bot.events import UnknownEvent
    for event, message in EVENTS:                                            # the fields are exactly what the text says
        if isinstance(event, UnknownEvent):                                  # the dialog's own words: title and message
            assert message.endswith(event.message), (event, message)
            continue
        for value in vars(event).values():
            assert not isinstance(value, (str, int)) or isinstance(value, bool) or value == event.topic \
                or str(value) in message, (event, message)
    return f"turn 113; {len(EVENTS)} events, e.g. {EVENTS[0][0]}"


@check("units and decisions: the domain API (plan with move + order, Progress), orders as typed actions")
def t_unit_plan(p):
    from civ2bot.turn import Attention
    from civ2bot.units import UnitAction
    unnamed: set[str] = set()
    for _ in range(40):
        a = p.turn.wait(timeout=20)
        if a is Attention.DECISION:
            d = p.decisions.pending()
            assert d.buttons and d.topic
            p.decisions.decide(d)
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.WINDOW:
            p.turn.close_window()
        else:
            break
    p.production.inspect(p.world.survey(with_map=False).cities[0].position)     # leaves the city window open ...
    assert p.situation() == "city"
    active = p.units.active()                                                    # ... which the units domain closes
    assert active and UnitAction.SKIP_TURN in active.actions and active.can(UnitAction.SKIP_TURN), active
    from civ2bot.census import Awaiting
    census = p.census()                                     # the census finds the same unit up for orders
    assert census.awaiting is Awaiting.UNIT and census.unit == active.unit.id and census.skip_turn_offered, \
        (census.describe(), active.unit.id)
    assert active.can("Skip Turn") and not active.can("End Player Turn"), active     # a line by its label still works
    assert all(o.action is not None or o.label == "End Player Turn" or o.label.startswith("Change to")
               for o in active.orders), [o.label for o in active.orders]            # every other line has a name
    assert p.units.plan().order("Pillage Everything").problems
    try:
        p.units.plan().order(UnitAction.GO_TO)
        raise AssertionError("Go To without a target was planned")
    except PlanRejected:
        pass
    w = p.world.survey()
    land = [d for d, t in w.map.neighbours(active.unit.position).items() if t.terrain.is_land
            and not any(c.position == t.position for c in w.known_cities)
            and not any(s.position == t.position for s in w.sighted_units)]
    r = p.units.commit(p.units.plan().move(land[0]).order(UnitAction.SLEEP))
    moved = p.world.survey(with_map=False).unit(active.unit.id)
    assert r.applied and moved.position != active.unit.position, r
    assert r.complete or r.reason, r                                   # a stopped plan says why
    ordered = None
    for _ in range(30):                                                # the next unit that can take an order: verify it
        a = p.turn.wait(timeout=10)
        if a is Attention.DECISION:
            p.decisions.decide(p.decisions.pending())
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.UNIT:
            nxt = p.units.active()
            unnamed |= {o.label for o in nxt.orders if o.action is None}
            order = next((o for o in (UnitAction.FORTIFY, UnitAction.SLEEP) if nxt.can(o)), None)
            if order is None:
                p.units.commit(p.units.plan().order(UnitAction.SKIP_TURN))
                continue
            assert p.units.commit(p.units.plan().order(order)).complete
            time.sleep(0.4)
            ordered = p.world.survey(with_map=False).unit(nxt.unit.id)
            assert ordered.orders in (UnitOrders.FORTIFYING, UnitOrders.FORTIFIED, UnitOrders.SLEEPING), ordered
            break
        else:
            break
    assert ordered is not None, "no unit could be given an order"
    return (f"{active.unit.kind} #{active.unit.id}: {len(r.applied)}/2 steps" + ("" if r.complete else f" (stopped: {r.reason})")
            + f"; {ordered.kind} #{ordered.id} → {ordered.orders.value}"
            + f"; actions {sorted(a.name for a in active.actions)}; lines without a name {sorted(unnamed)}")


@check("units: pick a unit in a city and from a stack, Go To (drag to a tile, city list)")
def t_goto_and_stacks(p):
    from civ2bot.world import Direction, Position

    settle(p)
    w = p.world.survey(with_map=False)
    cordoba = w.city("Cordoba").position
    field = cordoba.step(Direction.N)
    phalanx, settlers = w.unit(32), w.unit(55)
    assert phalanx.position == cordoba and settlers.position == field, (phalanx, settlers)
    # City: a map click opens the city window, the icon gives "Unit Information" → "Activate Unit and Close City Screen."
    assert p.units.activate(phalanx).unit.id == 32
    assert p.units.commit(p.units.plan().move(Direction.N)).applied
    assert len(p.world.survey(with_map=False).units_at(field)) == 2
    next_turn(p)
    # Stack outside a city: a click gives "Select Unit To Activate"
    picked = p.units.activate(settlers)
    assert picked.unit.id == 55
    # in View Pieces (a stack pick passes through it) the map takes no press: the drag waits for the status panel's
    # "Viewing Pieces" to go, and where it stays picks View -> Move Pieces, as a player does - the drag only for the
    # same unit come back up
    from civ2bot.client import MAP_GATE_VIEWING
    from civ2bot.units import GoTo, drag_how
    from civ2bot.words import Line
    p.do(Line.VIEW_PIECES)
    shown = time.time() + 3                                              # the status panel says so a moment later
    while not p.viewing_pieces() and time.time() < shown:
        time.sleep(0.1)
    assert p.viewing_pieces()
    why = p.units._go_to(picked, GoTo(cordoba))                          # hold on the unit, drag to the target tile
    assert why is None and not p.viewing_pieces(), why
    walked = time.time() + 5                                             # _go_to presses; the walk shows after
    while (moved := p.world.survey(with_map=False).unit(55)) is None or moved.position != cordoba:
        if time.time() > walked:
            break
        time.sleep(0.2)
    assert moved is not None and moved.position == cordoba, (moved, p.units.active(), p.client.last_drag_how)
    assert p.units._drag_held is True, "the DRAG did not see the Go To cursor"   # the hold taken, as the player sees
    how = drag_how(p.client.last_drag_how)                                # the press: no gate shut, read at once
    assert how.get("gate") == 0 and how.get("unread") == 0 and how.get("again") == 0, how
    tally = p.units.drag_tally()                                           # the gesture's record (T2's miss rate)
    assert tally.drags >= 1 and tally.holds_missed < tally.drags, tally
    p.units.activate(p.world.survey(with_map=False).unit(32))
    r = p.units.commit(p.units.plan().go_to_city("Cordoba"))             # Orders → Go To → the city list
    assert r.complete, r
    time.sleep(1)
    assert p.world.survey(with_map=False).unit(32).position == cordoba
    next_turn(p)
    for uid in (55, 32):                                                 # two icons in the city window
        assert p.units.activate(p.world.survey(with_map=False).unit(uid)).unit.id == uid
    assert p.units.commit(p.units.plan().order("Fortify")).complete
    # the game thread's input state (INPUT), the diagnostic of a process that stops taking drags: a window active
    state = p.client.input_state()
    assert state.active and not state.left_button_down and not state.capture, state
    assert state.map_gate & ~MAP_GATE_VIEWING == 0, state                # a game of one seat: the map takes presses
    return "Phalanx from a city, Settlers from a stack; dragged to Cordoba; the city list; input state read"


@check("units: the Orders menu read once the game has rebuilt it for the unit put up (Commander.rebuilt)")
def t_menu_rebuilt(p):
    from civ2bot.units import UnitAction
    settle(p)
    stale = seen = passed = 0
    for _ in range(12):
        a = p.units.active()
        if a is None:
            break
        r = p.units.rebuilt(a)                 # the game puts the next unit up ~0.1 s before it rebuilds the menu
        assert r.unit.id == a.unit.id, (a.unit, r.unit)
        time.sleep(0.4)
        later = p.units.active()
        assert later is not None, f"{a.unit.kind} #{a.unit.id}: no unit up 0.4 s after"
        if later.unit.id != r.unit.id:         # put up and passed over by the game itself: another unit's menu now
            passed += 1
        else:
            assert later.actions == r.actions, f"{a.unit.kind} #{a.unit.id}: {r.orders} → {later.orders}"
            seen, stale = seen + 1, stale + (a.actions != r.actions)
        rest = UnitAction.WAIT if UnitAction.WAIT in later.actions else UnitAction.SKIP_TURN
        p.units.commit(p.units.plan(later).order(rest))
    assert seen, "no unit awaiting orders"
    return f"{seen} units put up with Wait, {stale} read before the menu was rebuilt, {passed} passed over by the game"


@check("units: a step pressed the moment the game puts the unit up is taken (the rest first, a lost key again)")
def t_step_when_up(p):
    from civ2bot.plans import StaleSnapshot
    from civ2bot.units import UnitAction
    settle(p)
    stepped = held = 0
    for _ in range(8):
        a = p.units.active()                   # put up by the game a moment ago: the key goes in at once
        if a is None:
            break
        w = p.world.survey()
        near = [s.position for s in w.sighted_units] + [c.position for c in w.known_cities if c.owner != w.my_civ]
        free = [d for d, t in w.map.neighbours(a.unit.position).items() if t.terrain.is_land
                and all(w.map.distance(t.position, x) > 1 for x in near)
                and all(w.map.distance(a.unit.position, x) > 1 for x in near)
                and not any(c.position == t.position for c in w.known_cities)]
        if not free:
            try:
                p.units.commit(p.units.plan(a).order(UnitAction.SKIP_TURN))
            except PlanRejected:
                pass
            held += 1
            continue
        up = p.units.active()                  # the survey took a moment: the unit as it is up now, the key at once
        if up is None or up.unit.id != a.unit.id or up.unit.position != a.unit.position:
            continue
        a = up
        try:
            r = p.units.commit(p.units.plan(a).move(free[0]))
        except StaleSnapshot:                  # the game passed over it meanwhile
            continue
        assert r.applied, f"{a.unit.kind} #{a.unit.id} {a.unit.position} {free[0].name}: {r.reason}"
        stepped += 1
        after = p.units.active()
        if after is not None and after.unit.id == a.unit.id:
            try:
                p.units.commit(p.units.plan(after).order(UnitAction.SKIP_TURN))
            except PlanRejected:               # passed over, or its menu not yet rebuilt: it comes up again
                pass
    assert stepped, "no unit with a free tile beside it came up"
    return f"{stepped} units stepped as they came up, {held} passed over"


@check("a unit beside the active one picked without moving the active one onto it (View Pieces first)")
def t_pick_beside(m):
    from civ2bot.rulebook import UnitKey
    from civ2bot.units import UnitAction

    p = fixture(m, "senior.sav")
    settle(p)
    w = p.world.survey(with_map=False)
    pairs = [(a, b) for a in w.units for b in w.units if a.id != b.id and a.position != b.position
             and w.map.distance(a.position, b.position) == 1]
    assert pairs, "no two of our units side by side"
    a, b = next(((a, b) for a, b in pairs if (a.id, b.id) == (58, 56)), pairs[0])
    first = p.units.activate(a)
    assert first.unit.id == a.id
    try:
        second = p.units.activate(b)
    except NotActivated:                       # its moves spent: picked or not, the first must stay where it is
        second = None
    after = p.world.survey(with_map=False).unit(a.id)
    assert after is not None and after.position == a.position, f"{a.kind} #{a.id} moved {a.position} → {after}"
    if second is not None:
        assert second.unit.id == b.id
        worker = b.kind.key in (UnitKey.SETTLERS, UnitKey.ENGINEERS)
        assert worker == second.can(UnitAction.AUTOMATE), f"{b.kind}'s menu is another's: {second.orders}"
    return f"{a.kind} #{a.id} stayed at {a.position}; {b.kind} #{b.id} {'active' if second else 'not active (no moves)'}"


@check("a unit with its moves spent refused at once as NoMovesLeft: in a city (Unit Information), in the field, "
        "picked from a stack in the field")
def t_no_moves_left(m):
    from civ2bot.plans import NoMovesLeft
    from civ2bot.rulebook import Domain

    p = fixture(m, "senior.sav")
    settle(p)
    next_turn(p)
    settle(p)
    w = p.world.survey()
    cities = {c.position for c in w.cities}
    said = []
    for where in ("in a city", "in the field", "in a stack"):
        into_city, onto_ours = where == "in a city", where == "in a stack"
        walked = None
        for u in w.units:
            if (u.position in cities and not onto_ours) or u.kind.domain is not Domain.GROUND:
                continue
            settle(p)
            for d, tile in w.map.neighbours(u.position).items():
                to = tile.position
                if tile.terrain is Terrain.OCEAN or (to in cities) is not into_city \
                        or (to not in cities and any(v.position == to for v in w.units) is not onto_ours) \
                        or any(v.position == to for v in w.sighted_units):
                    continue
                try:
                    a = p.units.activate(u)
                except NotActivated:
                    break
                r = p.units.commit(p.units.plan(a).move(d))
                settle(p)                                # a caravan's arrival on its Go To, as the turn goes on
                back = next((k for k, t2 in w.map.neighbours(to).items() if t2.position == u.position), None)
                for _ in range(3 if onto_ours and r.applied and back is not None else 0):
                    # a road leaves moves: off the stack and onto it again until they are spent there
                    up = p.units.active()
                    if up is None or up.unit.id != u.id:
                        break
                    p.units.commit(p.units.plan(up).move(back))
                    settle(p)
                    if (up := p.units.active()) is None or up.unit.id != u.id:
                        break                            # spent off the stack: not the one wanted
                    p.units.commit(p.units.plan(up).move(d))
                    settle(p)
                now = p.world.survey(with_map=False).unit(u.id)
                up = p.units.active()
                if r.applied and now is not None and now.position == to:
                    if up is None or up.unit.id != u.id:     # its moves spent (a road leaves some): the one wanted
                        walked = now
                    break
            if walked is not None:
                break
        assert walked is not None, f"no unit walked {where}"
        t = time.time()
        try:
            p.units.activate(walked)
            raise AssertionError(f"{walked.kind} #{walked.id} activated with its moves spent")
        except NoMovesLeft:
            pass
        took = time.time() - t
        assert took < (3 if into_city else 5 if onto_ours else 8), f"{walked.kind} #{walked.id} refused after {took:.1f} s"
        said.append(f"{walked.kind} #{walked.id} {where} {took:.1f} s")
        w = p.world.survey()
    return "; ".join(said)


@check("units: a stack's row chosen only once the game shows it chosen - an unheard click never answers with the top unit")
def t_stack_row_taken(m):
    """"Select Unit To Activate" answered with OK while the row clicked was not yet the dialog's choice gave the
    default row - the stack's top unit - and activate took the unit asked for as having no moves left ("Diplomat
    came up instead"). The first click on the row is dropped here (as under load): the row is clicked again and the
    unit asked for comes up; every click dropped, the answer is refused and the top unit does not come up."""
    from civ2bot.client import StaleDialog
    from civ2bot.world import Direction
    from civ2bot.words import Line
    p = fixture(m, "senior.sav")
    settle(p)
    w = p.world.survey(with_map=False)
    cordoba = w.city("Cordoba").position
    field = cordoba.step(Direction.N)
    phalanx = w.unit(32)
    p.units.activate(phalanx)
    assert p.units.commit(p.units.plan().move(Direction.N)).applied
    next_turn(p)
    stack = sorted(p.world.survey(with_map=False).units_at(field), key=lambda u: u.stack_place)
    assert len(stack) == 2, stack
    top, below = stack
    real, dropped = p.client.click, []
    budget = [1]

    def click(hwnd, *a, **k):
        d = p.client.dialog_info()
        if d.get("title") == Line.SELECT_UNIT_TO_ACTIVATE and all(b["hwnd"] != hwnd for b in d["buttons"]) \
                and len(dropped) < budget[0]:
            dropped.append(hwnd)
            return None
        return real(hwnd, *a, **k)
    p.client.click = click
    try:
        assert p.units.activate(below).unit.id == below.id      # the first click on the row unheard: clicked again
        assert len(dropped) == 1, dropped
        p.units.activate(p.world.survey(with_map=False).unit(top.id))   # the top one up, the other below again
        dropped.clear()
        budget[0] = 99                                   # never heard: refused, the top unit not answered with
        try:
            p.units.activate(p.world.survey(with_map=False).unit(below.id))
            raise AssertionError("activate answered the stack dialog with a row it never saw chosen")
        except StaleDialog:
            pass
        d = p.dialog()
        if d is not None and d.title == Line.SELECT_UNIT_TO_ACTIVATE:
            p.answer(button=Line.CANCEL)
        if p.viewing_pieces():
            p.turn.resume_moving()
    finally:
        p.client.click = real
    return f"{below.kind} #{below.id} below {top.kind} #{top.id}: one dropped click clicked again; all dropped refused"


@check("the map view: any tile brought into view (the World window, clicks towards it), the world's edges too; zoom")
def t_center_on(p):
    from civ2bot.player import _click_point
    settle(p)
    w, h = p.view.map_size()
    took = []
    for x, y in ((1, 1), (w - 1, h // 2 + (h // 2 + w - 1) % 2), (w // 2, h - 2), (0, h // 2 - h // 2 % 2)):
        start = time.time()
        p.center_on(x, y)
        took.append(time.time() - start)
        # an edge row comes in only as far as the map scrolls, and how much of a bottom row that shows depends on the
        # view's height (800x600: row h-2 at 64 px stays half below the window): a click lands on what is shown of it
        assert _click_point(p.client.map_xy(x, y)) is not None, (x, y, p.client.map_xy(x, y))
    # far away in one click on the World window, none on the map (h34g: 94 cities, a third of the time on the view)
    panel = p.world_panel()
    assert panel.tile_px > 0 and panel.point(w // 2, h // 2, w, not p.view.game().flat_world), panel
    far = (w // 2 + (h // 2) % 2, h // 2)
    clicked: list[tuple[int, int]] = []
    on_map = p.click_tile
    p.click_tile = lambda x, y, double=False: (clicked.append((x, y)), on_map(x, y, double))[1]
    try:
        p.center_on(*far)
    finally:
        del p.click_tile
    assert p.client.map_xy(*far)["visible"] and not clicked, (far, clicked)
    # several zoom steps pressed at once
    start = p.client.map_xy(*far)["w"]
    assert p.zoom_to(start - 24, *far) == 3 and p.client.map_xy(*far)["w"] == start - 24
    assert p.zoom_to(start, *far) == -3
    # zoomed out the view scrolls less far towards the edges (b013: the bottom rows out of reach): center_on zooms in
    normal, zooms = p.client.map_xy(w // 2, h - 2)["w"], 0
    while zooms < 4 and p.can("Zoom Out"):
        p.do("Zoom Out")
        zooms += 1
    p.center_on(w // 2, h - 1 - (w // 2 + h - 1) % 2)
    assert _click_point(p.client.map_xy(w // 2, h - 1 - (w // 2 + h - 1) % 2)) is not None
    while p.client.map_xy(w // 2, h - 2)["w"] < normal and p.can("Zoom In"):
        p.do("Zoom In")
    # the map's very last row, one zoom step out, is drawn below the window whatever the scroll (senior.sav): centred
    # it zooms in; a Go To drag's halfway centring there, which may not zoom in, gives way to its next zoom step
    # instead of refusing the Go To (b829: 39 refused along row 99)
    from civ2bot.world import Position
    last = (w // 2 + (w // 2 + h - 1) % 2, h - 1)
    p.do("Zoom Out")
    p.units._centre_halfway(Position(*last), zoom_in=0)
    p.center_on(*last)
    assert _click_point(p.client.map_xy(*last)) is not None, (last, p.client.map_xy(*last))
    while p.client.map_xy(*last)["w"] < normal and p.can("Zoom In"):
        p.do("Zoom In")
    return (f"four corners of a {w}×{h} world, slowest {max(took):.1f} s; the middle by the World window; three zoom "
            f"steps at once; the bottom row zoomed out {zooms} times; the last row {last} one step out")


@check("units: a change of terrain by the Mine or Irrigate key, ordered by its whole label (Change to Forest), "
       "and the tile changed (senior.sav)")
def t_terrain_change(m):
    from civ2bot.civilopedia import SETTLER_KINDS, terrain_changes
    from civ2bot.units import UnitAction, changed_to, terrain_change
    p = fixture(m, "senior.sav")
    settle(p)
    w = p.world.survey()
    cities = {c.position for c in w.cities}
    workers = [u for u in w.units if u.kind.name in SETTLER_KINDS and u.position not in cities
               and (t := w.map.get(u.position)) is not None and terrain_changes(t.terrain)]
    assert workers, "no worker of ours stands on a terrain the Mine or Irrigate key changes"
    from civ2bot.plans import NotActivated
    next_turn(p)                                                       # a new turn: the workers' moves are back
    tried: list[object] = []
    active = None
    for worker in sorted(workers, key=lambda u: u.orders is not UnitOrders.NONE):
        try:
            up = p.units.activate(p.world.survey(with_map=False).unit(worker.id))
        except NotActivated as e:                                      # at work: it cannot be picked
            tried.append((worker.id, worker.orders.value, type(e).__name__))
            continue
        tried.append((worker.id, sorted(t.value for t in up.terrain_changes)))
        if up.terrain_changes:
            active = up
            break
    assert active is not None, f"no Change to line for {[(u.id, w.map.get(u.position).terrain) for u in workers]}: {tried}"
    worker = active.unit
    w = p.world.survey()
    was = w.map.get(worker.position).terrain
    lines = [o.label for o in active.orders if o.action is UnitAction.CHANGE_TERRAIN]
    assert all(changed_to(x) is not None for x in lines), lines
    assert {into for into, _ in terrain_changes(was)} >= active.terrain_changes, (was, lines)   # the Civilopedia's table
    into, turns = next(c for c in sorted(terrain_changes(was), key=lambda c: c[0] is not Terrain.FOREST)
                       if c[0] in active.terrain_changes)
    assert p.units.plan(active).order(terrain_change(Terrain.OCEAN)).problems          # a line not offered: refused
    r = p.units.commit(p.units.plan(active).order(terrain_change(into)))
    assert r.complete, r
    time.sleep(0.5)
    at_work = p.world.survey(with_map=False).unit(worker.id)
    assert at_work.orders is not UnitOrders.NONE, at_work
    from civ2bot.turn import Attention
    from civ2bot.plans import StaleSnapshot
    last = p.world.clock().turn + turns + 2
    while p.world.clock().turn <= last and p.world.survey().map.get(worker.position).terrain is not into:
        a = p.turn.wait(timeout=30)                                    # the turns go by as a player lets them
        if a is Attention.DECISION:
            p.decisions.decide(p.decisions.pending())
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.WINDOW:
            p.turn.close_window()
        elif a is Attention.UNIT:
            try:
                p.units.commit(p.units.plan().order(UnitAction.SKIP_TURN))
            except StaleSnapshot:                                      # the unit's turn went on meanwhile: look again
                pass                                                   # (1600x1200: 3 runs in 6)
        elif a is Attention.END_OF_TURN:
            try:
                p.turn.end_turn()
            except PlanRejected:                                       # a dialog came up meanwhile: answered next
                pass
    now = p.world.survey().map.get(worker.position).terrain
    assert now is into, (was, into, now)
    return f"{worker.kind} #{worker.id} on {was.value}: {lines} → {terrain_change(into)} ({at_work.orders.value}); the tile is {now.value}"


@check("units: Disband is confirmed by the units domain (the game asks first, with No preselected)")
def t_disband(p):
    from civ2bot.turn import Attention
    for _ in range(40):
        a = p.turn.wait(timeout=20)
        if a is Attention.UNIT:
            break
        if a is Attention.DECISION:
            p.decisions.decide(p.decisions.pending())
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.WINDOW:
            p.turn.close_window()
        elif a is Attention.END_OF_TURN:
            p.turn.end_turn()
    active = p.units.active()
    assert active is not None and active.can("Disband"), active
    r = p.units.commit(p.units.plan(active).order("Disband"))
    assert r.complete, r
    time.sleep(0.5)
    assert p.world.survey(with_map=False).unit(active.unit.id) is None, "the unit is still there"
    assert p.decisions.pending() is None or p.decisions.pending().topic != "DISBAND"
    return f"{active.unit.kind} #{active.unit.id} disbanded"


@check("the city window: sell a building (offer, price limit, one per turn), rename, cities by their tile, recall a supported unit")
def t_city_window_rest(p):
    from civ2bot import PlanRejected
    settle(p)
    palace, colosseum, granary = (p.rulebook.improvement_type(n) for n in ("Palace", "Colosseum", "Granary"))
    assert p.production.sale_offer("Madrid", palace) is None           # the game explains why (CANTHOCKTHIS)
    offer = p.production.sale_offer("Madrid", colosseum)
    assert offer and offer.price > 0 and offer.item is colosseum, offer
    gold = p.realm.inspect().gold
    try:
        p.production.sell("Madrid", colosseum, at_least=offer.price + 1)
        raise AssertionError("sold below the price limit")
    except PlanRejected:
        pass
    assert p.realm.inspect().gold == gold and colosseum in p.cities.improvements("Madrid")
    p.production.sell("Madrid", colosseum, at_least=offer.price)
    assert p.realm.inspect().gold == gold + offer.price and colosseum not in p.cities.improvements("Madrid")
    assert p.production.sale_offer("Madrid", granary) is None          # only one sale per city and turn
    p.cities.rename("Madrid", "New Madrid")
    assert p.world.survey(with_map=False).city("New Madrid") and p.city_screen().city.name == "New Madrid"
    p.cities.rename("New Madrid", "Madrid")
    # Two of our cities with one name (the game's list runs out on a long game): the API will not guess which is
    # meant by the name, and the city's tile - its handle - says it
    w = p.world.survey(with_map=False)
    madrid = w.city("Madrid")
    other = next(c for c in w.cities if c.name != "Madrid")
    p.cities.rename(other, "Madrid")                                     # a snapshot of the city is a handle
    try:
        p.cities.inspect("Madrid")
        raise AssertionError("two cities named Madrid, and the API picked one")
    except Civ2Error as e:
        assert "by its tile" in str(e), e
    twin = p.cities.inspect(other.position)
    assert twin.position == other.position and twin.name == "Madrid", (twin, other)
    assert p.cities.inspect("Madrid", at=other.position).position == other.position
    assert p.production.inspect(madrid, with_options=False).position == madrid.position
    home = p.production.inspect(twin, with_options=False)
    assert home.position == other.position and home.city.name == "Madrid" and home.city.position == other.position, home
    p.cities.rename(other.position, other.name)
    assert p.world.survey(with_map=False).city_at(other.position).name == other.name
    w = p.world.survey(with_map=False)
    away = next(u for u in w.units if u.home_city == w.city("Madrid").position and u.position != w.city("Madrid").position)
    p.cities.recall(away)
    assert p.world.survey(with_map=False).unit(away.id).orders is UnitOrders.GOING_TO
    # The arrows browse between the cities; a unit present gets its orders via the icon (UNITOPTIONS)
    first = p.city_screen().city.name
    second = p.cities.browse()
    assert second != first and p.cities.browse(forward=False) == first, (first, second)
    w = p.world.survey(with_map=False)
    guard = next(u for u in w.units_at(w.city("Seville").position))
    options = p.cities.present_unit_options(guard)
    assert "Disband" in options and "No changes." in options, options
    p.cities.order_present_unit(guard, "Sleep / Board next ship.")
    assert p.world.survey(with_map=False).unit(guard.id).orders is UnitOrders.SLEEPING
    try:
        p.cities.order_present_unit(guard, "Fly away")
        raise AssertionError("an unknown choice was accepted")
    except PlanRejected:
        pass
    p.turn.close_city()
    # The other reports: typed where the lines have a shape, otherwise as text
    demo = {d.measure: d for d in p.advisors.demographics()}
    from civ2bot.advisors import Measure
    assert demo[Measure.POPULATION].value and demo[Measure.LITERACY].rank and len(demo) == len(Measure), demo
    top = p.advisors.top_cities()
    assert [t.rank for t in top] == [1, 2, 3, 4, 5] and any(t.people is p.rulebook.people_named("Spanish") for t in top), top
    assert any(wd.wonder is p.rulebook.improvement_type("Pyramids") for wd in p.advisors.wonders()), p.advisors.wonders()
    from civ2bot.advisors import ScoreItem
    score = p.advisors.civilization_score()
    assert score.total is not None and score.points(ScoreItem.CITIZENS) is not None, score
    assert score.total == sum(part.points for part in score.parts), score
    assert p.turn.attention().name in ("UNIT", "END_OF_TURN")
    return (f"Colosseum sold for {offer.price} gold; Madrid ↔ New Madrid; two Madrids told apart by their tiles; "
            f"{away.kind} #{away.id} recalled; "
            f"browsed {first} → {second}; {len(demo)} demographics rows, {len(top)} top cities")


@check("historian: the notice's list of the civilizations, best first, typed (history.sav)")
def t_historian(m):
    """history.sav is b266's game at turn 360 (the Romans, two peoples left); the historians report at the next turn's
    start - who writes and by what measure is the game's chance, that they do is not."""
    from civ2bot.events import HistoryRank, HistoryWritten
    from civ2bot.turn import Attention
    fixture(m, "history.sav")
    p = m.players()[0]
    settle(p)
    turn = p.view.game().turn
    end, event = time.time() + 120, None
    while time.time() < end and event is None:
        a = p.turn.attention()
        if a is Attention.DECISION:
            d = p.decisions.pending()
            if d is None:
                continue
            if isinstance(d.event, HistoryWritten):
                event = d.event
            if d.question is None:
                p.decisions.decide(d)                     # a notice: OK
            elif "Continue" in d.options:
                p.decisions.decide(d, option="Continue")  # a city's report at the turn's start
            else:
                raise AssertionError(f"a question before the historian: {d}")
        elif a is Attention.WINDOW:
            p.turn.close_window()
        elif a in (Attention.UNIT, Attention.END_OF_TURN):
            if p.view.game().turn > turn:
                break                                      # the next turn begun without a report
            p.turn.end_turn()                              # units with moves left, then the End of Turn prompt
        time.sleep(0.2)
    assert event is not None, "no historian's report within a turn"
    order = event.order
    assert [h.place for h in order] == list(range(1, len(order) + 1)) and len(order) >= 2, order
    assert [h.rank for h in order] == list(HistoryRank)[:len(order)], order
    assert p.rulebook.people_named("Romans") in [h.people for h in order], order
    return f"{event.historian}: the {event.ranking.value} - " + ", ".join(f"{h.place}. {h.people.plural}" for h in order)


@check("demographics with embassies: every row, the best other people and its figure (diplomacy.sav)")
def t_demographics_best_other(m):
    """diplomacy.sav has an embassy with every power: a row then ends in the best other people's figure ("Literacy:
    32%  2nd  (Romans: 40%)") - the rows the page draws so must not be lost."""
    from civ2bot.advisors import Measure
    p = fixture(m, "diplomacy.sav")
    settle(p)
    demo = {d.measure: d for d in p.advisors.demographics()}
    assert len(demo) == len(Measure) and all(d.rank for d in demo.values()), demo
    shown = [d for d in demo.values() if d.best_other is not None]
    assert shown and all(d.best_other_value is not None and d.best_other.plural for d in shown), shown
    behind = [d for d in shown if d.rank and d.rank > 1]
    p.turn.close_window()
    return f"{len(demo)} rows, {len(shown)} with the best other shown, " + ", ".join(
        f"{d.measure.value} {d.rank} ({d.best_other.plural}: {d.best_other_value})" for d in behind[:3] if d.best_other)


@check("crowding: 19 in a stack, 23 in a city – the GUI's limits (9/18), the game's Wait below them, viewing mode, scrolled lists, advisors")
def t_overflow(m):
    """The fixture crowded.sav is senior.sav + units created with the game's Cheat menu (only to build the situation)."""
    from civ2bot.plans import NotPickable
    from civ2bot.turn import Attention
    from civ2bot.units import UnitAction
    from civ2bot.world import Position
    fixture(m, "crowded.sav")
    p = m.players()[0]
    settle(p)
    field, cordoba = Position(21, 19), Position(21, 21)
    w = p.world.survey(with_map=False)
    stack, garrison = p.units._stack_order(field), p.units._stack_order(cordoba)
    assert (len(stack), len(garrison)) == (19, 23), (len(stack), len(garrison))
    # Stack: the dialog lists only the top nine
    p.center_on(field.x, field.y)
    p.click_tile(field.x, field.y)
    d = p._wait_dialog("?")
    assert d.title == "Select Unit To Activate" and len(d.options) == 9, d
    p.answer(button="Cancel")
    time.sleep(0.6)
    assert p.viewing_pieces()                                            # click + Cancel leaves viewing mode ...
    assert p.turn.attention() is Attention.UNIT and not p.viewing_pieces()   # ... which attention() ends by itself
    assert p.units.activate(w.unit(stack[8])).unit.id == stack[8]        # the ninth row
    # below the shown rows: one awaiting orders is reached through the game's own turn (Wait), one at rest is not
    deep = p.units.activate(w.unit(stack[12]))
    assert deep.unit.id == stack[12], deep
    rest = next(o for o in (UnitAction.SLEEP, UnitAction.FORTIFY) if deep.can(o))
    assert p.units.commit(p.units.plan(deep).order(rest)).complete
    try:
        p.units.activate(p.world.survey(with_map=False).unit(stack[12]))
        raise AssertionError("unit no. 13 in the stack, at rest, must not be selectable")
    except NotPickable as e:
        assert "top 9" in str(e), e
    assert p.turn.attention() is Attention.UNIT
    # City: 18 icons in two overlapping layers
    assert p.units.activate(w.unit(garrison[17])).unit.id == garrison[17]
    assert p.units.activate(w.unit(garrison[0])).unit.id == garrison[0]
    deep = p.units.activate(w.unit(garrison[22]))
    assert deep.unit.id == garrison[22], deep
    rest = next(o for o in (UnitAction.SLEEP, UnitAction.FORTIFY) if deep.can(o))
    assert p.units.commit(p.units.plan(deep).order(rest)).complete
    try:
        p.units.activate(p.world.survey(with_map=False).unit(garrison[22]))
        raise AssertionError("unit no. 23 in the city, at rest, must not be selectable")
    except NotPickable as e:
        assert "top 18" in str(e), e
    # The improvement list holds nine rows; the rest is read by scrolling
    m.load("modern.sav")
    p = m.players()[0]
    built = p.cities.improvements("Ormuz")
    assert len(built) == 24 and built[0].name == "Barracks" and built[-1].name == "Port Facility", built
    p.turn.close_city()
    # The advisors' lists are longer than the window (60 cities): the reports page through all of them
    status = p.advisors.city_status()
    names = {c.name for c in p.world.survey(with_map=False).cities}
    assert {r.city.name for r in status} == names and all(r.city.known for r in status) and len(status) == 60, len(status)
    assert all(r.size and r.food > 0 and r.building for r in status), status[:2]
    trade = p.advisors.trade()
    assert {c.city.name for c in trade.cities} == names
    assert sum(c.taxes for c in trade.cities) == trade.total_income                 # the game's own totals as the answer key
    assert sum(m.cost for m in trade.maintenance) == trade.total_cost and trade.discovery_turns
    forces = {u.kind.name: u for u in p.advisors.defense()}
    assert forces["Mech. Inf."].active == 57 and forces["Mech. Inf."].defense == 6 and Ability.IGNORES_ZOC in forces["Spy"].kind.abilities
    # The rulebook (what the Civilopedia shows) – with the defense minister's figures as the answer key
    rules = p.rulebook
    for row in forces.values():
        kind = rules.unit_type(row.kind.name)
        assert kind and (kind.attack, kind.defense, kind.moves, kind.hit_points, kind.firepower) == \
            (row.attack, row.defense, row.moves, row.hit_points, row.firepower), (row, kind)
    temple, pyramids = rules.improvement_type("Temple"), rules.improvement_type("Pyramids")
    burial, laws, alphabet, monarchy = (rules.advance_named(n) for n in ("Ceremonial Burial", "Code of Laws", "Alphabet",
                                                                          "Monarchy"))
    assert (temple.cost, temple.upkeep, temple.requires, temple.is_wonder) == (40, 1, burial, False), temple
    assert pyramids.is_wonder and pyramids.cost == 200
    assert monarchy.requires == (burial, laws) and monarchy.requires[1].requires == (alphabet,), monarchy
    assert rules.path_to(monarchy, {alphabet})[-1] is monarchy and alphabet not in rules.path_to(monarchy, {alphabet})
    assert temple in rules.enabled_by(burial).improvements and rules.enabled_by(monarchy).government.value == "monarchy"
    assert rules.unit_type("Battleship").domain.value == "sea" and Ability.PARADROPS in rules.unit_type("Paratroopers").abilities
    active = p.units.active()
    assert active is None or active.moves_left > 0, active                   # the status panel's "Moves:"
    assert p.diplomacy.foreign_minister().relations == ()                # everyone else is defeated: NOFOREIGN
    assert p.turn.attention().name in ("UNIT", "END_OF_TURN")
    return (f"stack 9/19, city 18/23, {len(built)} improvements in Ormuz; advisors: {len(status)} cities, "
            f"income {trade.total_income}, upkeep {trade.total_cost}, {len(forces)} unit types")


@check("a round world a little wider than the view: its zoom, where the game keeps centring the view, is left (modern.sav)")
def t_calm_zoom(m):
    from civ2bot.player import recentres
    p = fixture(m, "modern.sav")
    settle(p)
    across, wraps = p.view.map_size()[0], not p.view.game().flat_world
    at = next(u.position for u in p.world.survey(with_map=False).units)
    view = p.client.map_xy(at.x, at.y)["view_w"]
    worst = next((w for w in range(8, 128, 8) if recentres(w, view, across, wraps)), None)
    if worst is None:
        return f"no such zoom at a view {view} px wide"
    end = time.time() + 10
    while p.client.map_xy(at.x, at.y)["w"] != worst and time.time() < end:      # just loaded, the game may take no zoom yet
        p.zoom_to(worst, at.x, at.y)
    assert p.client.map_xy(at.x, at.y)["w"] == worst, (worst, p.client.map_xy(at.x, at.y))
    p.center_on(at.x, at.y)
    now = p.client.map_xy(at.x, at.y)
    assert now["w"] == worst - 8 and now["visible"], (worst, now)
    return f"{worst} px left for {now['w']}"


@check("the modern age: an air unit's fuel, and a nuclear attack (nuclear.sav)")
def t_nuclear(m):
    """The fixture nuclear.sav is senior.sav + every advance (Cheat: Edit Technologies) and modern units beside a
    Japanese one we are at war with."""
    from civ2bot.plans import StaleSnapshot
    from civ2bot.world import Direction
    fixture(m, "nuclear.sav")
    p = m.players()[0]
    w = p.world.survey(with_map=False)
    bomber = next(u for u in w.units if u.kind.name == "Stlth Bmbr.")
    fuel = p.units.activate(bomber).fuel_left
    assert fuel is not None and fuel > 0, fuel                   # "Moves: 12 (24)": what it has before it must land
    towns = {c.position for c in w.cities}                       # a unit inside a city is picked from its screen
    ground = next(u for u in w.units if u.kind.name == "Spy" and u.position not in towns)
    assert p.units.activate(ground).fuel_left is None            # ... and what never runs out of fuel says nothing
    target = next(u for u in w.sighted_units if u.owner == 2)    # the Japanese, whom we are at war with
    missiles = [u for u in w.units if u.kind.name == "Nuclear Msl."]
    missile = missiles[0]
    for _ in range(8):                                           # fly it into range; a missile has moves to spare
        here = p.world.survey(with_map=False).unit(missile.id)
        if here is None or here.position.distance_to(target.position) <= 1:
            break
        step = min(Direction, key=lambda d: here.position.step(d, 40).distance_to(target.position))
        p.units.commit(p.units.plan(p.units.activate(here)).move(step))
    here = p.world.survey(with_map=False).unit(missile.id)
    assert here is not None and here.position.distance_to(target.position) == 1, here
    hit = min(Direction, key=lambda d: here.position.step(d, 40).distance_to(target.position))
    out = p.units.commit(p.units.plan(p.units.activate(here)).move(hit))
    asked = p.dialog()
    if asked is not None:                                        # the game asks before it lets us break a treaty
        assert not out.events, out.events                        # ... and nothing has happened yet
        assert out.reason == "the game is waiting for a decision", out.reason
        p.answer(option="Break treaty.")                         # answering it carries the attack out at once
        end = time.time() + 15
        while time.time() < end:                                 # ... and the strike takes a moment to play out
            time.sleep(0.5)
            if len([u for u in p.world.survey(with_map=False).units if u.kind.name == "Nuclear Msl."]) < len(missiles):
                break
            d = p.dialog()
            if d is not None:
                p.answer(button=d.buttons[0])
    else:
        assert out.events and out.events[0].defender == target.kind, out.events
    after = p.world.survey(with_map=False)
    left = [u for u in after.units if u.kind.name == "Nuclear Msl."]
    assert len(left) < len(missiles), "the missile was not spent"   # a nuclear strike consumes the missile
    assert not [u for u in after.sighted_units if u.position == target.position], "the target survived"
    # a missile whose moves run out away from a city is lost: the last one flown out over land and back until they do
    from civ2bot.events import OutOfFuel
    settle(p)
    spare = left[0]
    land = next(d for d in Direction if (t := p.world.survey().map.tiles.get(spare.position.step(d, 40))) is not None
                and t.terrain.is_land and not p.world.survey(with_map=False).units_at(t.position))
    back = min(Direction, key=lambda d: (d.value[0] + land.value[0]) ** 2 + (d.value[1] + land.value[1]) ** 2)
    before = len(EVENTS)
    for n in range(40):
        here = p.world.survey(with_map=False).unit(spare.id)
        if here is None or p.dialog() is not None:
            break
        try:
            p.units.commit(p.units.plan(p.units.activate(here)).move(land if n % 2 == 0 else back))
        except StaleSnapshot:
            # its last step spent: on a loaded machine the game takes the missile out of the air a moment after the
            # step is shown, between this reading and the next activation - looked at again
            continue
    settle(p)
    lost = p.world.survey(with_map=False).unit(spare.id) is None
    assert lost and any(isinstance(e, OutOfFuel) for e, _ in EVENTS[before:]), (lost, EVENTS[before:])
    return (f"the bomber has {fuel} of fuel; the missile struck the {target.kind} at {target.position}, "
            f"{len(missiles)} → {len(left)} missiles left; the last one ran out of fuel away from the city")


@check("air combat: a bombing, a bomber refused an aircraft, a fighter shooting one down, a landing on an airbase (air.sav)")
def t_air(m):
    """The fixture air.sav is nuclear.sav with the Cheat menu: a Fighter and a Bomber in Toledo, an airbase built by
    engineers on the hills at (34,18), a Japanese Bomber in the open two tiles east of Toledo, and war with Japan
    (Edit King). Every unit is created where the cursor stands in view mode (Create Unit → Foreign, the people named
    each time): created onto another power's unit, it shares the stack, and the unit that leaves it corrupts the
    game's stacks (its production window crashed after). A Japanese Phalanx stands south-east of Toledo."""
    from civ2bot.world import Direction, Improvement, Position
    fixture(m, "air.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey()
    field, toledo = Position(34, 18), w.city("Toledo").position
    assert Improvement.AIRBASE in w.map.get(field).improvements, w.map.get(field)
    fighter = next(u for u in w.units_at(toledo) if u.kind.name == "Fighter")
    bomber = next(u for u in w.units_at(toledo) if u.kind.name == "Bomber")
    stealth = next(u for u in w.units if u.kind.name == "Stlth Bmbr.")
    enemy = next(s for s in w.sighted_units if s.kind.name == "Bomber")
    ground = min((s for s in w.sighted_units if s.kind.name == "Phalanx"), key=lambda s: s.position.distance_to(toledo))
    a = p.units.activate(bomber)
    assert (a.moves_left, a.fuel_left) == (8, 16), a                     # two turns aloft
    # the bomber is refused the enemy aircraft: only fighters attack an aircraft in flight
    r = p.units.commit(p.units.plan(a).move(Direction.E, Direction.E))
    assert not r.complete and "Only Fighters" in (r.reason or ""), r
    settle(p)
    # the fighter shoots it down, and flies on: its strike does not end its turn
    a = p.units.activate(fighter)
    assert a.fuel_left == a.moves_left == 10, a                          # one turn aloft
    shots = 0
    while True:                                   # a combat draw: a bomber left damaged is shot at again
        steps = (Direction.E, Direction.E) if shots == 0 else (Direction.E,)   # then from the tile beside it
        r = p.units.commit(p.units.plan(a).move(*steps))
        shots += 1
        assert r.events and r.events[0].target == enemy.position and r.events[0].attacker_survived, r
        settle(p)
        left = [s for s in p.world.survey(with_map=False).sighted_units if s.position == enemy.position]
        a = p.units.activate(p.world.survey(with_map=False).unit(fighter.id))
        if not left or shots == 3:
            break
    assert not left, (r.events, left)
    assert a.moves_left == 9 - shots, a                                 # a step, then a move a shot
    r = p.units.commit(p.units.plan(a).go_to(toledo))                    # home: landing ends its move there
    assert r.complete, r
    settle(p)
    # the bomber strikes the Phalanx near the city; its strike ends its turn, out there in the air
    a = p.units.activate(p.world.survey(with_map=False).unit(bomber.id))
    while a.unit.position.distance_to(ground.position) > 1:
        here = a.unit.position
        step = min(Direction, key=lambda d: (here.step(d).distance_to(ground.position), d.name))
        p.units.commit(p.units.plan(a).move(step))
        a = p.units.active()
        assert a is not None and a.unit.id == bomber.id, a
    here = a.unit.position
    d = min(Direction, key=lambda d: here.step(d).distance_to(ground.position))
    r = p.units.commit(p.units.plan(a).move(d))
    assert r.events and r.events[0].defender.name == "Phalanx", r
    settle(p)
    try:
        p.units.activate(p.world.survey(with_map=False).unit(bomber.id))
        raise AssertionError("the bomber had moves left after its strike")
    except PlanRejected:
        pass
    # the stealth bomber flies out to the airbase and lands there, a step at a time round the enemy
    a = p.units.activate(stealth)
    enemies = {s.position for s in p.world.survey(with_map=False).sighted_units}
    while a is not None and a.unit.id == stealth.id and a.unit.position != field:
        here = a.unit.position
        step = min((d for d in Direction if here.step(d) not in enemies),
                   key=lambda d: (here.step(d).distance_to(field), d.name))
        p.units.commit(p.units.plan(a).move(step))
        a = p.units.active()
    settle(p)
    landed = p.world.survey(with_map=False).unit(stealth.id)
    assert landed is not None and landed.position == field, landed
    return (f"bombed the {ground.kind} at {ground.position}; the bomber refused the enemy {enemy.kind}; the fighter shot "
            f"it down; the {stealth.kind} landed on the airbase at {field}")


def fly(p, plane, target, beside: bool = True, avoid=frozenset()):
    """Flies an aircraft a step at a time towards `target` (to the tile beside it with `beside`), round the tiles in
    `avoid` - a city or an enemy on the way would end its move or be attacked. Returns the aircraft as it stands."""
    from civ2bot.world import Direction
    a = p.units.activate(p.world.survey(with_map=False).unit(plane.id))
    goal = 1 if beside else 0
    while a is not None and a.unit.id == plane.id and a.unit.position.distance_to(target) > goal:
        here = a.unit.position
        step = min((d for d in Direction if here.step(d) not in avoid or here.step(d) == target and not beside),
                   key=lambda d: (here.step(d).distance_to(target), d.name))
        r = p.units.commit(p.units.plan(a).move(step))
        assert r.applied, r
        a = p.units.active()
    return a


@check("air defence: a fighter lands on a carrier and sails with it, a bomber strikes a city, SDI stops a nuclear missile (airdefence.sav)")
def t_air_defence(m):
    """The fixture airdefence.sav is air.sav a turn on: SAM Missile Battery bought in Toledo and SDI Defense in
    Cordoba, copied to Osaka and Kyoto with the Cheat menu's Edit City; a Japanese Fighter in Kyoto and a Spanish
    Carrier on the sea north-west of Toledo (created where the cursor stood)."""
    from civ2bot.events import NuclearAttackStopped
    from civ2bot.world import Direction
    fixture(m, "airdefence.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey(with_map=False)
    toledo = w.city("Toledo").position
    kyoto = next(k.position for k in w.known_cities if k.name == "Kyoto")
    carrier = next(u for u in w.units if u.kind.name == "Carrier")
    fighter = next(u for u in w.units_at(toledo) if u.kind.name == "Fighter")
    bomber = next(u for u in w.units_at(toledo) if u.kind.name == "Bomber")
    missile = next(u for u in w.units if u.kind.name == "Nuclear Msl." and u.position != toledo)
    towns = {c.position for c in w.cities} | {k.position for k in w.known_cities}
    # the fighter lands on the carrier, and goes where the carrier goes
    fly(p, fighter, carrier.position, beside=False)
    settle(p)
    assert p.world.survey(with_map=False).unit(fighter.id).position == carrier.position
    sea = p.world.survey()
    step = next(d for d in Direction if (t := sea.map.get(carrier.position.step(d))) is not None
                and not t.terrain.is_land and not sea.units_at(t.position))
    r = p.units.commit(p.units.plan(p.units.activate(carrier)).move(step))
    assert r.complete, r
    settle(p)
    after = p.world.survey(with_map=False)
    assert after.unit(fighter.id).position == after.unit(carrier.id).position == carrier.position.step(step), \
        (after.unit(fighter.id), after.unit(carrier.id))
    # a nuclear missile at Kyoto: the city's SDI Defense stops it (first: Kyoto, of size one, may be gone after the
    # bomber's strike - a bombed city loses a citizen)
    before = len(EVENTS)
    a = fly(p, missile, kyoto, avoid=towns)
    d = min(Direction, key=lambda d: a.unit.position.step(d).distance_to(kyoto))
    p.units.commit(p.units.plan(a).move(d))
    settle(p)
    stopped = [e for e, _ in EVENTS[before:] if isinstance(e, NuclearAttackStopped)]
    assert stopped and stopped[0].city.name == "Kyoto", EVENTS[before:]
    # the bomber strikes Kyoto, where a fighter stands
    a = fly(p, bomber, kyoto, avoid=towns)
    # aloft, Sleep and Fortify are in the game's menu and refused when given: the units domain leaves them out
    from civ2bot.units import UnitAction
    assert not a.can(UnitAction.SLEEP) and not a.can(UnitAction.FORTIFY), [o.label for o in a.orders]
    d = min(Direction, key=lambda d: a.unit.position.step(d).distance_to(kyoto))
    r = p.units.commit(p.units.plan(a).move(d))
    assert r.events, r
    settle(p)
    return (f"the fighter landed on the carrier and sailed {step.name} with it; the bomber struck Kyoto "
            f"({r.events[0] if r.events else '-'}); SDI in Kyoto stopped the missile")


@check("caravans: a wonder helped along, and the game's own account of it (caravan.sav)")
def t_caravan(m):
    """The fixture caravan.sav is senior.sav + Madrid building the Great Library and caravans beside it (Cheat menu)."""
    from civ2bot.units import Delivery
    from civ2bot.world import Position
    fixture(m, "caravan.sav")
    p = m.players()[0]
    madrid = next(c for c in p.world.survey(with_map=False).cities if c.name == "Madrid")
    before = p.production.plan("Madrid").production
    assert before.building.name == "Great Library", before.building
    p.turn.close_city()
    caravans = [u for u in p.world.survey(with_map=False).units
                if u.kind.name == "Caravan" and u.position.distance_to(madrid.position) == 1]
    assert len(caravans) >= 2, [u.position for u in caravans]
    said = p.units.deliver(caravans[0], madrid.position, Delivery.WONDER)
    after = p.production.plan("Madrid").production
    assert after.shields_stored > before.shields_stored, (before.shields_stored, after.shields_stored)
    assert "shields added" in said.said and not said.route, said   # the game's own report of what the caravan brought
    p.turn.close_city()
    # ... and what the city does not offer is refused rather than guessed at
    try:
        p.units.deliver(caravans[1], madrid.position, Delivery.TRADE)
        raise AssertionError("a trade route was accepted in our own city")
    except PlanRejected:
        pass
    return f"{said}; Madrid {before.shields_stored} → {after.shields_stored} shields"


@check("agents: what a diplomat is offered at a foreign city, and what an investigation brings back (agents.sav)")
def t_agents(m):
    """The fixture agents.sav is senior.sav + diplomats next to Kyoto, created with the game's Cheat menu."""
    from civ2bot.espionage import Mission
    from civ2bot.world import Position
    fixture(m, "agents.sav")
    p = m.players()[0]
    kyoto = next(k for k in p.world.survey(with_map=False).known_cities if k.name == "Kyoto")
    agents = [u for u in p.world.survey(with_map=False).units if u.kind.name == "Diplomat"]
    assert agents, "the fixture has no diplomat"
    offered = p.espionage.offered(agents[0], kyoto.position)
    assert Mission.INVESTIGATE in offered, offered          # the game offers what applies here and now
    assert Mission.INCITE not in offered, offered           # ... and Kyoto is a capital: it cannot be incited
    report = None
    for agent in agents[1:]:                                # the first has spent its move getting the menu up
        try:
            report = p.espionage.investigate(agent, kyoto.position)
            break
        except PlanRejected:
            continue                                        # that one has already spent its move
    assert report is not None and report.city.name == "Kyoto" and report.city.position == report.position, report
    assert p.rulebook.improvement_type("Palace") in report.buildings, report.buildings    # a capital's own, seen from inside
    assert report.totals.trade is not None and report.commerce is not None, report
    # the citizens row on the investigated city's screen - and withheld again once the window is shut
    assert report.happy is not None and report.unhappy is not None and report.margin is not None, report
    assert report.happy + report.unhappy <= kyoto.size_when_seen + 2, (report.happy, report.unhappy, kyoto)
    assert p.cities.citizens_shown() is None, "a foreign city's citizens handed out with its window shut"
    return (f"a diplomat is offered {[o.name for o in offered]}; Kyoto holds {list(report.buildings)}, "
            f"trade {report.totals.trade}, supplies {[str(c.good) for c in report.commerce.supplies]}, "
            f"happy {report.happy} / unhappy {report.unhappy}")


@check("bribery: a lone unit's price, refused above a limit, then paid - and the unit is ours (missions.sav)")
def t_missions(m):
    """The fixture missions.sav is nuclear.sav played on, without the Cheat menu: spies bought and walked out, a
    spy beside a lone Mongol Settlers in the open, buildings sold for the gold. A spy has three moves: one each for
    the menu, the refusal and the payment."""
    from civ2bot.espionage import UnitMission
    from civ2bot.world import Position
    fixture(m, "missions.sav")
    p = m.players()[0]
    target = Position(27, 29)
    spy = p.world.survey(with_map=False).unit(86)
    assert spy is not None and spy.kind.name == "Spy", spy
    offered = p.espionage.offered(spy, target)
    assert set(offered) == {UnitMission.BRIBE, UnitMission.SABOTAGE}, offered   # a unit's menu, not a city's
    from civ2bot.espionage import PriceAboveLimit
    declined = p.espionage.send(p.world.survey(with_map=False).unit(86), target, UnitMission.BRIBE, at_most=100)
    assert not declined.done and isinstance(declined.why, PriceAboveLimit) and declined.why.at_most == 100, declined
    gold = p.realm.inspect().gold
    price = p.espionage.price_of(p.world.survey(with_map=False).unit(86), target, UnitMission.BRIBE)
    assert price is not None and price.affordable and (price.owner, price.unit) == (p.rulebook.people_named("Mongols"), p.rulebook.unit_type("Settlers")) and price.agent == 86, price
    result = p.espionage.accept(price)
    w = p.world.survey(with_map=False)
    bought = [u for u in w.units if u.position == target and u.kind.name == "Settlers"]
    assert bought and p.realm.inspect().gold == gold - price.gold, (bought, p.realm.inspect().gold)
    assert result.mission is UnitMission.BRIBE and result.agent_survived, result      # the spy walks onto the tile
    return f"the Mongol Settlers deserted for {price.gold} gold ({gold} → {gold - price.gold}); the spy survived"


@check("a diplomat's bribe: no menu at a lone unit, the price at once - refused, above a limit, then paid (bribe.sav)")
def t_diplomat_bribe(m):
    """The fixture bribe.sav is stacked.sav with two Spanish Diplomats at (18,24) beside the lone Japanese Phalanx
    at (19,25), and 1000 gold. A diplomat walking into a lone unit gets no Spy Options menu: the game names the
    price at once (DESERT2), so bribery is all that is offered, and a refusal answers the price."""
    from civ2bot.espionage import PriceAboveLimit, UnitMission
    from civ2bot.world import Position
    fixture(m, "bribe.sav")
    p = m.players()[0]
    target = Position(19, 25)
    first, second = sorted(u.id for u in p.world.survey(with_map=False).units if u.kind.name == "Diplomat")[:2]
    offered = p.espionage.offered(p.world.survey(with_map=False).unit(first), target)
    assert offered == (UnitMission.BRIBE,) and p.dialog() is None, (offered, p.dialog())
    declined = p.espionage.send(p.world.survey(with_map=False).unit(first), target, UnitMission.BRIBE, at_most=10)
    assert not declined.done and isinstance(declined.why, PriceAboveLimit), declined
    gold = p.realm.inspect().gold
    price = p.espionage.price_of(p.world.survey(with_map=False).unit(second), target, UnitMission.BRIBE)
    assert price is not None and price.affordable and price.unit == p.rulebook.unit_type("Phalanx") \
        and price.owner == p.rulebook.people_named("Japanese") and price.agent == second, price
    result = p.espionage.accept(price)
    w = p.world.survey(with_map=False)
    ours = [u for u in w.units if u.position == target and u.kind.name == "Phalanx"]
    assert result.mission is UnitMission.BRIBE and ours and p.realm.inspect().gold == gold - price.gold, \
        (result, ours, p.realm.inspect().gold)
    return f"a diplomat is offered {[o.name for o in offered]}; the Japanese Phalanx deserted for {price.gold} gold"


@check("inciting a revolt: refused above a limit, then paid - the city is ours, and its people demand tribute (incite.sav)")
def t_incite(m):
    """The fixture incite.sav is agents.sav played on: a diplomat walked beside Osaka (Japanese, not their capital),
    and the treasury set to 5000 with the Cheat menu. A diplomat has two moves: one for the refusal, one for the
    payment. The Japanese answer with an emissary: received, their demand for tribute refused, and war - or, where
    the AI holds its hand, the audience's typed end (AudienceEnded: WARNED "Consider yourself warned", ATTITUDE)."""
    from civ2bot.espionage import Mission
    from civ2bot.events import AudienceEnded, Dismissal, TreatyChange, TreatyChanged
    from civ2bot.proposals import ProposalKind
    from civ2bot.questions import AudienceRequest
    from civ2bot.world import Position
    fixture(m, "incite.sav")
    p = m.players()[0]
    osaka = Position(4, 20)
    diplomat = p.world.survey(with_map=False).unit(80)
    assert diplomat is not None and diplomat.kind.name == "Diplomat", diplomat
    from civ2bot.espionage import PriceAboveLimit
    declined = p.espionage.send(diplomat, osaka, Mission.INCITE, at_most=100)
    assert not declined.done and isinstance(declined.why, PriceAboveLimit), declined
    gold = p.realm.inspect().gold
    price = p.espionage.price_of(p.world.survey(with_map=False).unit(80), osaka, Mission.INCITE)
    assert price is not None and price.affordable and price.city is not None and price.city.name == "Osaka" and price.city.known, price
    result = p.espionage.accept(price)
    assert result.mission is Mission.INCITE and "Osaka" in result.outcome, result
    assert any(c.name == "Osaka" for c in p.view.my_cities()), p.view.my_cities()
    assert p.realm.inspect().gold <= gold - price.gold + 200, (gold, price, p.realm.inspect().gold)   # plunder aside
    said: list[str] = []
    japanese = p.rulebook.people_named("Japanese")
    titles: dict[str, str] = {}                                          # every title of the audience → who speaks
    end = time.time() + 30
    while time.time() < end and "war" not in said and not any(w.startswith("ended") for w in said):
        d = p.decisions.pending()
        if d is None:
            time.sleep(0.3)
            continue
        # whoever the title names - an emissary's mood and people, or a leader's title and name - is the Japanese
        assert d.speaker in (None, japanese), (d.topic, d.title, d.speaker)
        titles[d.title] = str(d.speaker)
        q, e, offer = d.question, d.event, d.proposal
        if isinstance(q, AudienceRequest):
            p.answer(option=q.grant)
            said.append("received")
        elif offer is not None and offer.kind is ProposalKind.TRIBUTE_DEMAND:
            assert d.speaker == p.rulebook.people_named("Japanese") and offer.we_pay, (d.speaker, offer)
            p.answer(option=offer.refuse)
            said.append(f"{offer.we_pay} gold refused")
        elif isinstance(e, TreatyChanged) and e.change is TreatyChange.WAR_DECLARED and e.people.plural == "Japanese":
            p.answer(button=d.buttons[0])
            said.append("war")
        elif isinstance(e, AudienceEnded) and e.people.plural == "Japanese":
            assert e.why in (Dismissal.WARNED, Dismissal.SPARED), e        # a refusal answered without war
            p.answer(button=d.buttons[0])
            said.append(f"ended: {e.why.value}")
        elif not d.options:
            p.answer(button=d.buttons[0])                                # the emissary's greeting
        else:
            raise AssertionError(f"an unexpected question: {d.topic} {d.message!r} {d.options}")
    assert "war" in said or any(w.startswith("ended") for w in said), said
    return f"Osaka incited for {price.gold} gold ({result.outcome}); the Japanese: {', '.join(said)}; titles {titles}"


@check("a planted nuclear device: the spy's errand, the blast and the news (manhattan.sav)")
def t_planted_nuke(m):
    """The fixture manhattan.sav is missions.sav played on: the Manhattan Project bought in Madrid (the treasury set
    with the Cheat menu), a spy walked beside Kashgar (Mongol) and three veteran spies created beside it. Each
    attempt may end with the spy caught; the next spy tries again."""
    from civ2bot.espionage import Mission
    from civ2bot.world import Position
    fixture(m, "manhattan.sav")
    p = m.players()[0]
    settle(p)
    kashgar = Position(30, 28)
    offered = p.espionage.offered(p.world.survey(with_map=False).unit(86), kashgar)
    assert Mission.NUKE in offered, offered
    tries = []
    for spy in (92, 93, 94):
        result = p.espionage.send(p.world.survey(with_map=False).unit(spy), kashgar, Mission.NUKE)
        tries.append(result.outcome or "?")
        if "Nuclear" in result.outcome:
            break
    else:
        return f"every spy was caught: {tries}"                         # the game's dice; the errand itself held
    assert "Kashgar" in result.outcome and result.caused_war == ("declare war" in result.outcome), result
    return f"{' / '.join(tries)} (caught: {len(tries) - 1})"


@check("audiences: every line and proposal with the AI in each state of treaty (diplomacy.sav)")
def t_diplomacy(m):
    """The fixture diplomacy.sav is senior.sav with the Cheat menu's Edit King: an embassy with every power, the
    Romans allied, the Japanese at peace, the Germans at war, the Carthaginians in a cease-fire, the Mongols met
    only, every power's patience cleared, and 3000 gold. Each audience is walked line by line through the typed
    questions; the AI's answers are its own, so what is checked is that each step is what the game offers."""
    from civ2bot.events import GiftReceived, TreatyChanged
    from civ2bot.proposals import Exchange, Request
    from civ2bot.questions import (EnemyToAttack, FavourToAsk, GiftFromCity, GiftToOffer, MoneyToOffer,
                                   Reply, ReplyToEmissary)

    def talk(p, people, *steps):
        """An audience walked through `steps`: a Reply, a Request, an Exchange (a gift), a sum of gold, "accept"/"refuse" for the
        counterpart's proposal ("refuse?" where it may make none), "first" for a list's first line, or a line's own words (a city, a people). What was
        heard comes back."""
        a = p.diplomacy.request_audience(p.rulebook.people_named(people) if isinstance(people, str) else people)
        heard, events = list(a.heard), list(a.events)
        for step in steps:
            assert not a.is_over, (people, step, heard)
            if step == "refuse?":                                        # the counterpart's proposal, if it makes one
                if a.proposal is None:
                    continue
                step = "refuse"
            q = a.question
            if isinstance(step, Reply):
                assert isinstance(q, ReplyToEmissary) and step in q.replies, (people, step, a.choices)
                line = step
            elif isinstance(step, Request):
                assert isinstance(q, FavourToAsk), (people, step, a.topic)
                line = a.choices[q.options[step]]
            elif isinstance(step, Exchange):
                assert isinstance(q, GiftToOffer), (people, step, a.topic)
                line = a.choices[q.options[step]]
            elif isinstance(step, int):
                assert isinstance(q, MoneyToOffer) and step in q.amounts, (people, step, a.choices)
                line = a.choices[q.amounts[step]]
            elif step == "first":
                line = a.choices[0]
            elif step in ("accept", "refuse"):
                assert a.proposal is not None, (people, step, a.topic, a.choices)
                line = a.choices[a.proposal.accept if step == "accept" else a.proposal.refuse]
            elif isinstance(q, EnemyToAttack):
                line = a.choices[int(q.peoples[p.rulebook.people_named(step)])]
            elif isinstance(q, GiftFromCity):
                line = a.choices[next(a_ for t, a_ in q.cities.items() if t.name == step)]
            else:
                line = step
            a = p.diplomacy.say(a, line)
            heard += a.heard
            events += a.events
        if not a.is_over:
            a = p.diplomacy.end(a)
        before = len(EVENTS)
        settle(p)                                                        # what follows the audience (a treaty's news)
        events += [e for e, _ in EVENTS[before:]]
        return heard, events

    p = fixture(m, "diplomacy.sav")
    settle(p)
    said = {}
    heard, events = talk(p, "Romans", Reply.OFFER_GIFT, Exchange.KNOWLEDGE, "refuse", Reply.ASK_GIFT)
    assert any(isinstance(e, GiftReceived) for e in events) or heard, heard
    said["Romans"] = "knowledge offered, gift asked"
    heard, events = talk(p, "Mongols", "accept", Reply.OFFER_GIFT, Exchange.MONEY, 750)
    assert any(isinstance(e, TreatyChanged) for e in events), (heard, events)
    said["Mongols"] = "peace signed, 750 gold given"
    talk(p, "Carthaginians", "refuse", Reply.PROPOSAL, Request.SHARE_MAPS)
    said["Carthaginians"] = "peace refused, maps asked"
    talk(p, "Japanese", Reply.DEMAND_WITHDRAWAL, Reply.PROPOSAL, Request.EXCHANGE_KNOWLEDGE)
    said["Japanese"] = "withdrawal demanded, an exchange asked"
    heard, _ = talk(p, "Germans")
    said["Germans"] = f"at war: {heard[-1][:40] if heard else 'nothing'}"

    p = fixture(m, "diplomacy.sav")
    settle(p)
    madrid = p.view.my_cities()[0].name
    heard, events = talk(p, "Romans", Reply.PROPOSAL, Request.DECLARE_WAR, "Germans", "refuse", Reply.OFFER_GIFT,
                         Exchange.UNITS, madrid, "first", Reply.CANCEL_ALLIANCE)
    assert any("accepts your gift" in line for line in heard), heard
    assert any(isinstance(e, TreatyChanged) and e.people.plural == "Romans" for e in events), events
    said["Romans"] += ", war on the Germans asked, a unit given, the alliance cancelled"
    talk(p, "Japanese", Reply.ALLIANCE, "refuse?", Reply.DEMAND_TRIBUTE)
    said["Japanese"] += ", alliance and tribute asked"
    return "; ".join(f"{k}: {v}" for k, v in said.items())


@check("spies: what a spy is offered, stealing a named advance, sabotage and poison (spies.sav)")
def t_spies(m):
    """The fixture spies.sav is agents.sav + spies, gold and four advances given to Japan, with the Cheat menu."""
    from civ2bot.espionage import Mission
    fixture(m, "spies.sav")
    p = m.players()[0]
    settle(p)
    kyoto = next(k for k in p.world.survey(with_map=False).known_cities if k.name == "Kyoto")

    def try_each(what):
        """The next spy that can do the errand: one that has a move left and stands next to the city. A spy that
        escapes a mission is carried home to the nearest city of ours, well away from Kyoto."""
        for spy in (u for u in p.world.survey(with_map=False).units if u.kind.name == "Spy"):
            try:
                return what(spy)
            except (NotActivated, NotBeside):
                pass
        raise AssertionError("the fixture has no spy left that can act")

    def send(mission, **kw):
        """A mission spends the agent that carries it, whether it comes home or not."""
        return try_each(lambda spy: p.espionage.send(spy, kyoto.position, mission, **kw))

    offered = try_each(lambda spy: p.espionage.offered(spy, kyoto.position))
    # A spy's menu says "Investigate City (Free)" where a diplomat's says "Investigate City"; both are the mission.
    assert Mission.INVESTIGATE in offered and Mission.POISON in offered, offered
    assert Mission.INCITE not in offered, offered            # Kyoto is a capital: it cannot be bought
    # An advance the city cannot give is refused where the game asks what to take. It asks on the first theft from a
    # city; a later one is the harder errand and goes for whatever it finds, so both answers are honest.
    try:
        send(Mission.STEAL, want=p.rulebook.advance_named("Space Flight"))
        refusal = "the game did not ask what to take"
    except PlanRejected as e:
        assert "Space Flight" in str(e), e
        refusal = "refused"
        fixture(m, "spies.sav")                              # the errand is over either way: start again, fresh agents
        settle(p)
    # ... and the one that does go: a city already gone through offers no choice, so what comes home is whatever
    # the agent found - the four advances Japan was given ahead of us.
    stolen = send(Mission.STEAL, want=p.rulebook.advance_named("Banking"))
    # A theft that goes well is sometimes reported in the science advisor rather than in a dialog of its own, so
    # what came home is the test, and the words are what there is to show.
    japans = {"Astronomy", "Banking", "Chemistry", "Chivalry"}
    assert japans & set(p.science.report().advances) or not stolen.agent_survived or stolen.outcome, stolen
    wrecked = send(Mission.SABOTAGE)
    # the reports' sections come back in the order shown: what the words said, without matching them
    from civ2bot.espionage import REPORTS, WAR
    from civ2bot.words import Section
    assert wrecked.reports and all(r in REPORTS or r in WAR for r in wrecked.reports), wrecked
    assert wrecked.destroyed == (Section.SABOTAGEONE in wrecked.reports), wrecked
    # a theft foiled by an agent inside is told (CURSES) - the thief kept, nothing taken; one that went is not foiled
    assert stolen.foiled == (Section.CURSES in stolen.reports) and not wrecked.foiled, (stolen, wrecked)
    assert not (stolen.foiled and Section.STEAL in stolen.reports), stolen

    fixture(m, "spies.sav")
    settle(p)
    poisoned = send(Mission.POISON)
    assert "poison" in poisoned.outcome.lower() or "caught" in poisoned.outcome.lower(), poisoned
    return (f"a spy is offered {[o.name for o in offered]}; steal: {stolen.outcome!r} ({refusal}); "
            f"sabotage: {wrecked.outcome!r} {[str(r) for r in wrecked.reports]}; poison: {poisoned.outcome!r}")


@check("the frontier: embassy, intelligence, audience, breaking the peace, attack, pillage, transport, revolution (frontier.sav)")
def t_frontier(m):
    """The fixture frontier.sav is senior.sav + units next to Kyoto, created with the game's Cheat menu."""
    from civ2bot import PlanRejected
    from civ2bot.questions import ChoosePillage
    from civ2bot.world import Direction, Improvement, Position
    fixture(m, "frontier.sav")
    p = m.players()[0]
    next_turn(p)
    camp, kyoto = Position(13, 23), Position(11, 23)
    unit = lambda uid: p.world.survey(with_map=False).unit(uid)
    # The foreign minister: the attitude in the game's own words (not a scaling of a memory value)
    affairs = p.diplomacy.foreign_minister()
    japan = affairs.relation(p.rulebook.people_named("Japanese"))
    assert japan and japan.treaty is Treaty.PEACE and not japan.embassy and japan.civ == 2, affairs
    powers = p.world.survey(with_map=False).powers
    assert [(pw.civ, pw.people.plural, pw.people.adjective) for pw in powers] == \
        [(2, "Japanese", "Japanese"), (7, "Mongols", "Mongol")]
    assert powers[0].people is p.rulebook.people_named("Japanese") and p.world.survey(with_map=False).power_of(japan.people) == powers[0]
    assert isinstance(japan.attitude, Attitude) and -4 <= japan.attitude.warmth <= 4, japan
    try:
        p.diplomacy.intelligence(p.rulebook.people_named("Japanese"))
        raise AssertionError("intelligence report without an embassy")
    except PlanRejected:
        pass
    time.sleep(0.5)
    # Diplomat into the city → SPYMENU → embassy → the intelligence report opens
    p.units.activate(unit(85))
    r = p.units.commit(p.units.plan().move(Direction.W))
    d = p.decisions.pending()
    assert d and d.topic == "SPYMENU" and "Establish Embassy" in d.options, (r, d)
    p.decisions.decide(d, option="Establish Embassy")
    time.sleep(1.5)
    assert p.turn.attention().name == "WINDOW"
    p.turn.close_window()
    report = p.diplomacy.intelligence(p.rulebook.people_named("Japanese"))
    assert report.capital.name == "Kyoto" and report.capital.known and report.government and p.rulebook.advance_named("Alphabet") in report.advances, report
    assert p.world.survey(with_map=False).powers[0].intelligence is not None
    time.sleep(0.5)
    # Audience: listen, propose something, end
    talk = p.diplomacy.request_audience(p.rulebook.people_named("Japanese"))
    heard = list(talk.heard)
    if not talk.is_over:
        from civ2bot.proposals import Request
        from civ2bot.questions import ChooseAdvanceTaken, FavourToAsk, Reply, ReplyToEmissary
        menu = talk.question
        assert isinstance(menu, ReplyToEmissary) and {Reply.END, Reply.PROPOSAL} <= set(menu.replies), (talk, menu)
        talk = p.diplomacy.say(talk, talk.choices[menu.replies[Reply.PROPOSAL]])
        favours = talk.question                                         # "Pick a proposal to make:", typed
        assert isinstance(favours, FavourToAsk) and Request.EXCHANGE_KNOWLEDGE in favours.options, (talk, favours)
        talk = p.diplomacy.say(talk, talk.choices[favours.options[Request.EXCHANGE_KNOWLEDGE]])
        heard += talk.heard                                             # refused, or an advance to pick
        if isinstance(talk.question, ChooseAdvanceTaken):
            talk = p.diplomacy.say(talk, talk.question.choose(talk.question.advances[0]))
            heard += talk.heard
        if not talk.is_over:
            talk = p.diplomacy.end(talk)
    assert talk.is_over and heard and p.diplomacy.current() is None, talk
    time.sleep(0.5)
    # Attack during peace: the game warns; back out first, then break the treaty
    p.units.activate(unit(88))
    p.units.commit(p.units.plan().move(Direction.W))
    d = p.decisions.pending()
    from civ2bot.questions import ConfirmAttack
    q = d.question if d else None
    assert isinstance(q, ConfirmAttack) and q.treaty is Treaty.PEACE and q.people is p.rulebook.people_named("Japanese"), (d, q)
    p.decisions.decide(d, option=q.cancel)
    time.sleep(0.6)
    assert unit(88).position == camp and p.diplomacy.foreign_minister().relation(p.rulebook.people_named("Japanese")).treaty is Treaty.PEACE
    time.sleep(0.5)
    assert_rejected = False
    try:
        p.units.activate(unit(88))                                       # backing out still cost the unit its move
    except PlanRejected:
        assert_rejected = True
    assert assert_rejected
    up = p.units.activate(unit(72))
    before = unit(72)
    p.units.commit(p.units.plan().move(Direction.W))
    again = p.decisions.pending()
    assert again is not None and isinstance(again.question, ConfirmAttack), again
    # the battle the answer lets happen, read with the attack (Units.attack_answered)
    from civ2bot.units import Battle
    broke = p.units.attack_answered(up, Direction.W, lambda: (p.decisions.decide(again, option=again.question.proceed), True)[1])
    assert isinstance(broke, Battle), broke
    seen, since, topics = None, time.time(), []                          # the battle plays out round by round;
    while time.time() - since < 1.5 or ("CANCELPEACE" not in topics and time.time() - since < 10):
        d = p.decisions.pending()                                        # wait until the state has stood still a while
        if d:
            topics.append(d.topic)
            p.decisions.decide(d)                                        # promotion, "cancel peace treaty" ...
        now = (unit(72), bool(d))
        if now != seen:
            seen, since = now, time.time()
        time.sleep(0.1)
    after = unit(72)
    assert after is None or after.damage != before.damage or after.position != before.position, (before, after)
    assert p.diplomacy.foreign_minister().relation(p.rulebook.people_named("Japanese")).treaty is Treaty.WAR
    time.sleep(0.5)
    # At war a move into the city is an attack straight away; the plan reports the battle as an event
    # The declaration of war brings reports of its own, and a move made while one is arriving is refused. The game
    # says when it has finished with them (IDLE), which is when the attack is worth making.
    assert p.client.settled(still_ms=200, timeout=10), "the game never finished with the war's reports"
    for _ in range(3):                                                   # a report can still come after the rest:
        while (d := p.decisions.pending()) is not None:                 # answered, and the move made again
            topics.append(d.topic)
            p.decisions.decide(d)
            p.client.settled(still_ms=200, timeout=5)
        p.units.activate(unit(89))
        r = p.units.commit(p.units.plan().move(Direction.SW))
        if r.applied or r.reason != "the game is waiting for a decision":
            break
    assert r.applied and len(r.events) == 1 and isinstance(r.events[0], Battle), (r, topics)
    fight = r.events[0]
    assert fight.target == kyoto and fight.defender is None and fight.defender_destroyed is None, fight
    assert fight.attacker_survived == (unit(89) is not None), fight
    # An undefended city falls to the first attack, and the game says so; the report is left for the caller to read.
    taken = p.dialog()
    if taken is not None and taken.section == "CITYCAPTURE":
        assert "Kyoto" in " ".join(taken.text), taken
        p.answer(button="OK")
    settle(p)
    time.sleep(0.5)
    # Pillage: the game asks what to destroy
    p.units.activate(unit(80))
    r = p.units.commit(p.units.plan().order("Pillage"))
    d = p.decisions.pending()
    assert d and d.topic == "PILLAGEWHAT" and set(d.options) == {"Irrigation", "Road"}, (r, d)
    q = d.question                                                  # the typed question: what to destroy, by name
    assert isinstance(q, ChoosePillage) and set(q.options) == {Improvement.IRRIGATION, Improvement.ROAD}, q
    p.decisions.decide(d, option=q.options[Improvement.IRRIGATION])
    time.sleep(1)
    assert p.world.survey().map.get(camp).improvements == frozenset({Improvement.ROAD})
    # Transport: board (the unit goes to sleep on the ship), the ship's order Unload wakes the passengers
    sea = Position(12, 24)
    p.units.activate(unit(90))
    r = p.units.commit(p.units.plan().move(Direction.S))
    assert r.applied and unit(90).position == sea and unit(90).orders is UnitOrders.SLEEPING, (r, unit(90))
    ship = p.units.activate(unit(92))
    assert ship.can("Unload"), ship
    assert p.units.commit(p.units.plan().order("Unload")).complete
    time.sleep(0.5)
    assert unit(90).orders is UnitOrders.NONE, unit(90)
    # Revolution: irreversible; the realm goes into anarchy and the game asks for a government later (PICKGOVT)
    assert p.realm.inspect().government is Government.MONARCHY
    p.realm.start_revolution()
    end = time.time() + 5
    while p.realm.inspect().government is not Government.ANARCHY and time.time() < end:
        time.sleep(0.2)
    assert p.realm.inspect().government is Government.ANARCHY
    try:
        p.realm.start_revolution()
        raise AssertionError("revolution during anarchy")
    except PlanRejected:
        pass
    return (f"Japan {japan.attitude.value}; embassy → {len(report.advances)} advances; audience {len(heard)} lines; "
            f"attack: {'killed' if after is None else f'damage {after.damage}'}; pillaged the irrigation; elephant boarded and woken; "
            f"the horsemen's attack: {'survived' if fight.attacker_survived else 'killed'}")


@check("the space race: whose ships, our ship's report read and closed (spaceship.sav)")
def t_space(m):
    """The fixture spaceship.sav is long run "endgame2"'s t100 save, played on in the dev instance as the Romans: two
    Factories bought, and at A.D. 20 an SS Structural and an SS Component - the ship's report shows a propulsion
    component the frame does not yet join ("Structural: 1*")."""
    fixture(m, "spaceship.sav")
    p = m.players()[0]
    settle(p)
    listed = p.space.ships()
    romans = p.rulebook.people_named("Romans")
    assert listed == (romans,), listed
    ship = p.space.own()
    assert ship is not None and (ship.people, ship.structurals, ship.propulsion, ship.fuel) == (romans, 1, 1, 0), ship
    assert ship.parts == 2, ship.parts                                   # every part, whatever its kind
    assert ship.structure_incomplete and ship.habitation == ship.life_support == ship.solar_panels == 0, ship
    assert ship.mass > 0 and ship.flight_years > 0 and ship.success == 0, ship
    assert p.window("other") is None, "the report stays open"
    # the report as the game shows it after a part is built, left for the turn's housekeeping to close: two clicks,
    # the first finishes the typing
    p.do("Spaceships")
    end = time.time() + 5
    while time.time() < end and not ((d := p.dialog()) is not None and d.section == "SPACESHIPS"):
        time.sleep(0.1)
    p.answer(option="Romans", button="OK")
    while time.time() < end and p.window("other") is None:
        time.sleep(0.1)
    assert p.situation() == "window", p.situation()
    picture = p.window("other")
    assert picture is not None and p.space.launch_offered(picture) is False, "a Launch on an incomplete ship"
    p.turn.close_window()
    assert p.window("other") is None, [w.lines() for w in p.windows() if w.kind == "other"]
    # the ship lacks modules and fuel: the report has no Launch, and asking for one only closes it
    try:
        p.space.launch()
        raise AssertionError("an incomplete ship was launched")
    except PlanRejected:
        pass
    assert p.window("other") is None and p.space.own() == ship, "the report changed or stayed open"
    return f"{listed}: {ship.structurals}* structurals, {ship.propulsion} propulsion, {ship.mass} tons, " \
           f"{ship.flight_years} years, {ship.success}%"


@check("modern: airlift (city list), paradrop (order + click), the air rules' refusals (modern.sav)")
def t_modern(m):
    """The fixture modern.sav is Gl_Auto.SAV + a paratrooper (Cheat menu) that started the turn in Ormuz, and a
    barbarian Fighter two tiles from Kyoto (created where the cursor stood)."""
    from civ2bot.world import Position
    fixture(m, "modern.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey()
    # the villages the map draws on explored land (senior.sav's explored land holds none): through the trust boundary
    # as through the raw map - the filtered READ hands out "nobody has stood here" where the map draws one
    villages = {t.position for t in w.map.tiles.values() if t.hut}
    assert villages == {Position(9, 69), Position(41, 69), Position(48, 0)}, villages
    ormuz = w.city("Ormuz").position
    para = next(u for u in w.units_at(ormuz) if u.kind.name == "Paratroopers")
    gun = next(u for u in w.units_at(ormuz) if u.kind.name == "Howitzer")
    free = lambda t: (t.terrain.is_land and not w.units_at(t.position) and t.position != ormuz
                      and not any(s.position == t.position for s in w.sighted_units)
                      and not any(c.position == t.position for c in (*w.cities, *w.known_cities)))
    target = min((t.position for t in w.map.tiles.values() if free(t) and 2 <= ormuz.distance_to(t.position) <= 5),
                 key=lambda q: (ormuz.distance_to(q), q))
    active = p.units.activate(para)
    assert active.can("Paradrop") and active.can("Airlift"), active
    # the game's own refusals first: an ocean square, and land out of range - the jump is not spent on them
    sea = min((t.position for t in w.map.tiles.values() if not t.terrain.is_land and 2 <= ormuz.distance_to(t.position) <= 5),
              key=lambda q: (ormuz.distance_to(q), q))
    far = min((t.position for t in w.map.tiles.values() if free(t) and 12 <= ormuz.distance_to(t.position) <= 16),
              key=lambda q: (ormuz.distance_to(q), q))
    refused = []
    for there in (sea, far):
        r = p.units.commit(p.units.plan(p.units.activate(para)).paradrop(there))
        assert not r.complete and r.reason and p.world.survey(with_map=False).unit(para.id).position == ormuz, r
        refused.append(r.reason.split(":", 1)[-1].split(".")[0].strip())
        settle(p)
    active = p.units.activate(para)
    r = p.units.commit(p.units.plan().paradrop(target))
    assert r.complete and p.world.survey(with_map=False).unit(para.id).position == target, r
    # A second jump in the same turn: the game explains the rule and the plan reports it
    again = p.units.active()
    if again and again.unit.id == para.id and again.can("Paradrop"):
        r2 = p.units.commit(p.units.plan().paradrop(ormuz.step(__import__("civ2bot").world.Direction.N)))
        assert not r2.complete and r2.reason, r2
        settle(p)
    p.units.activate(gun)
    r = p.units.commit(p.units.plan().airlift("Atlantis"))
    assert not r.complete and "Atlantis" in (r.reason or ""), r
    # Two cities named Rome, both with an airport: the name alone is refused; by tile the airlift list's order (the
    # game's own order of cities) tells the rows apart - the second Rome, founded later, comes second
    rome, kyoto = w.city("Rome").position, w.city("Kyoto").position
    p.cities.rename(kyoto, "Rome")
    p.turn.close_city()
    p.units.activate(gun)
    r = p.units.commit(p.units.plan().airlift("Rome"))
    assert not r.complete and "Rome" in (r.reason or ""), r
    # a barbarian Fighter is based near Kyoto (Cheat menu): the game warns once the city is chosen, and the plan
    # cancels there unless told to go on despite the fighters
    p.units.activate(gun)
    r = p.units.commit(p.units.plan().airlift(kyoto))
    assert not r.complete and "Enemy fighters" in (r.reason or ""), r
    settle(p)
    from civ2bot.events import AirliftIntercepted
    before = len(EVENTS)
    p.units.activate(gun)
    r = p.units.commit(p.units.plan().airlift(kyoto, despite_fighters=True))
    settle(p)
    flown = p.world.survey(with_map=False).unit(gun.id)
    shot = [e for e, _ in EVENTS[before:] if isinstance(e, AirliftIntercepted)]
    assert (r.complete and flown is not None and flown.position == kyoto) or (flown is None and shot), (r, flown, shot)
    walker = next(u for u in p.world.survey(with_map=False).units_at(kyoto) if u.kind.name == "Mech. Inf.")
    if not shot:
        # one airlift into or out of a city a turn: Kyoto has had its own
        p.units.activate(walker)
        r = p.units.commit(p.units.plan().airlift("Persepolis"))
        assert not r.complete and "already conducted an airlift" in (r.reason or ""), r
        settle(p)
    # the Go To list writes a city with an airport as "Persepolis (Airport)"
    p.units.activate(walker)
    persepolis = w.city("Persepolis").position
    r = p.units.commit(p.units.plan().go_to_city("Persepolis"))
    raw = next(u for u in p.view.my_units() if u.index == walker.id)
    assert r.complete and Position(raw.goto_x, raw.goto_y) in (persepolis, Position(raw.x, raw.y)), (r, raw)
    p.cities.rename(kyoto, "Kyoto")
    p.turn.close_city()
    settle(p)
    return (f"Paratroopers refused ({'; '.join(refused)}), then jumped {ormuz} → {target}; Howitzer "
            f"{'shot down on its airlift' if shot else 'flown Ormuz → Rome despite the fighters'}")


@check("wonders: the Wonders of the World read past its first page, typed (modern.sav)")
def t_wonders_pages(m):
    """The report's window is titled by its top row, which the scroll moves: every row past the first page (the
    Renaissance on) is read, each wonder once, with its city and people."""
    fixture(m, "modern.sav")
    p = m.players()[0]
    settle(p)
    ws = p.advisors.wonders()
    names = [w.wonder.name for w in ws]
    assert len(names) == len(set(names)) >= 20, names
    for late in ("Michelangelo's Chapel", "J. S. Bach's Cathedral", "United Nations"):
        assert late in names, (late, names)
    assert all(w.people is not None for w in ws), ws
    return f"{len(ws)} wonders, the last {names[-1]}"


@check("build: a wonder whose effect has ended stands on the list with a star, and can be ordered (missions.sav)")
def t_ended_wonder(m):
    """The game writes "*Oracle |(9 Turns)" once some people knows the advance that ends a wonder nobody has built. The
    row is read as the wonder it is, marked, and a change between it and another wonder keeps the box whole."""
    fixture(m, "missions.sav")
    p = m.players()[0]
    settle(p)
    city = max(p.view.my_cities(), key=lambda c: c.build_progress).name
    prod = p.production.inspect(city)
    wonders = [o for o in prod.options if getattr(o.item, "is_wonder", False)]
    ended = [o.item for o in wonders if o.ended]
    assert ended and all(w.expires_with is not None for w in ended), wonders
    assert not any(o.ended for o in prod.options if o not in wonders), prod.options
    working = next(o.item for o in wonders if not o.ended)
    first = p.production.commit(p.production.plan(city).change(working))
    box = first.after.shields_stored
    assert box > 0, first
    r = p.production.commit(p.production.plan(city).change(ended[0]))
    assert r.complete and r.after.building == ended[0] and r.after.shields_stored == box, (first, r)
    back = p.production.commit(p.production.plan(city).change(working))
    assert back.complete and back.after.building == working and back.after.shields_stored == box, back
    p.turn.close_city()
    return f"{city}: {len(ended)} ended of {len(wonders)} wonders on the list; {box} shields kept from {working} to {ended[0]} and back"


@check("refusals: why the game greys an order, in its own words, for every unit that comes up (modern.sav)")
def t_refusals(m):
    """The menu only greys an order; its key brings up the rule that forbids it, which the units domain reads and
    closes (`Commander.why_not`), and a plan with that order is rejected with the rule's words."""
    from civ2bot.turn import Attention
    from civ2bot.units import UnitAction
    fixture(m, "modern.sav")
    p = m.players()[0]
    settle(p)
    said: dict[str, str] = {}                         # the rule's words → the unit kind and order it was asked for
    rejected = None
    for _ in range(40):
        a = p.turn.wait(timeout=20)
        if a is Attention.DECISION:
            p.decisions.decide(p.decisions.pending())
            continue
        if a is Attention.CITY_SCREEN:
            p.turn.close_city()
            continue
        if a is Attention.WINDOW:
            p.turn.close_window()
            continue
        if a is not Attention.UNIT:
            break
        unit = p.units.active()
        if unit is None:
            continue
        for line in unit.greyed:
            why = p.units.why_not(unit, line.label)
            assert p.dialog() is None, p.dialog()       # the rule is closed again
            if why:
                said.setdefault(why, f"{unit.unit.kind}: {line.label}")
                if rejected is None and line.action is not None:
                    try:
                        p.units.commit(p.units.plan().order(line.action))
                        raise AssertionError(f"{line.label} was taken although greyed")
                    except PlanRejected as e:
                        assert f"the game says: {why}" in str(e), e
                        rejected = line.label
        unit = p.units.active()
        if unit is None:                                # the game passed over the unit meanwhile
            continue
        order = UnitAction.SLEEP if unit.can(UnitAction.SLEEP) else UnitAction.SKIP_TURN
        p.units.commit(p.units.plan(unit).order(order))
    if len(said) < 3:
        # which units the game brings up before its end of turn varies (under load only the Paratroopers came up,
        # passes 228 and 661; an Engineers put up and passed over at once): units are activated by a click,
        # as a player would - the settlers first, whose greyed orders and rules change from tile to tile (one
        # Engineers in modern.sav stands where nothing is greyed, another where Build New City is), then the kinds
        # that have not yet given a rule
        from civ2bot.rulebook import UnitRole
        told = {v.split(":")[0] for v in said.values()}
        w = p.world.survey(with_map=False, foreign=False)
        for u in sorted(w.units, key=lambda u: (u.kind is None or u.kind.role is not UnitRole.SETTLE,
                                                str(u.kind) in told)):
            if len(said) >= 3:
                break
            try:
                unit = p.units.activate(u)
            except Civ2Error:
                continue
            for line in unit.greyed:
                why = p.units.why_not(unit, line.label)
                assert p.dialog() is None, p.dialog()
                if why:
                    said.setdefault(why, f"{unit.unit.kind}: {line.label}")
    assert len(said) >= 3 and rejected, (said, a)
    return f"{len(said)} rules: " + "; ".join(f"{k} ({v})" for k, v in said.items())


@check("a foreign stack shows as such: the top unit's doubled shield (stacked.sav)")
def t_stacked(m):
    """stacked.sav (tools/fixture.py stacked): a Japanese Phalanx created onto the Japanese Settlers at (20,24), and
    another alone at (19,25). The map draws the stack's shield doubled and the lone one's single (game-internals);
    the bot server hands out the top unit with that, and nothing of the Settlers under it."""
    fixture(m, "stacked.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey(with_map=False)
    here = {s.position: s for s in w.sighted_units if s.owner == 2}
    top, lone = here.get(Position(20, 24)), here.get(Position(19, 25))
    assert top is not None and top.kind.name == "Phalanx" and top.stacked, top
    assert lone is not None and lone.kind.name == "Phalanx" and not lone.stacked, lone
    assert all(s.kind.name != "Settlers" for s in w.sighted_units if s.position == top.position), w.sighted_units
    raw = [u for u in p.view._raw.units() if (u.x, u.y) == (20, 24)]
    assert len(raw) == 1 and raw[0].next_in_stack == -2 and raw[0].prev_in_stack == -1, raw
    return f"{top.kind.name} at {top.position} stacked, {lone.kind.name} at {lone.position} alone"


@check("the era and the walls the map draws on every known city, fogged or not (eras.sav)")
def t_eras(m):
    """eras.sav (tools/fixture.py eras): the Mongols hold Industrialization and Automobile, the Japanese those and
    Electronics, and Karakorum - fogged, nothing of ours near - has City Walls. The map draws a people's cities in
    the era its advances choose and the walls of each, read live on every redraw (civ2.exe 0x56D289; game-internals
    "What a city's defence shows of itself"); the bot server hands out the era as the advance bits that choose it and
    no others (viewfilter.c drawn_era) - Automobile alone shows nothing, Industrialization under a modern style is
    not told."""
    from civ2bot.world import CityEra
    fixture(m, "eras.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey(with_map=False)
    known = {k.name: k for k in w.known_cities}
    assert known["Karakorum"].drawn_era is CityEra.INDUSTRIAL and known["Bokhara"].drawn_era is CityEra.INDUSTRIAL, known
    assert known["Kyoto"].drawn_era is CityEra.MODERN, known
    assert known["Karakorum"].walled and not known["Bokhara"].walled, known
    near = [u.position for u in w.units if w.map.distance(u.position, known["Karakorum"].position) <= 2]
    assert not near, near                                 # fogged: the walls are not read from a unit beside it
    civs = {c.index: c for c in p.view._raw.civs()}
    mongols, japanese = civs[known["Karakorum"].owner], civs[known["Kyoto"].owner]
    assert mongols.holds(37) and not mongols.holds(5), mongols.advances.hex()       # Automobile alone: not drawn
    assert japanese.holds(5) and japanese.holds(24) and not japanese.holds(37), japanese.advances.hex()
    assert sum(bin(b).count("1") for b in mongols.advances) == 1, mongols.advances.hex()
    return (f"Karakorum {known['Karakorum'].drawn_era.value} walled, Bokhara {known['Bokhara'].drawn_era.value}, "
            f"Kyoto {known['Kyoto'].drawn_era.value}")


@check("civil disorder the map draws on a foreign city, fogged or not (disorder.sav)")
def t_disorder_drawn(m):
    """disorder.sav (tools/fixture.py disorder): Karakorum - fogged, nothing of ours near - made size 12, its people
    rioting since the Mongols' reckoning. The map draws a raised fist in place of a rioting city's size box, read
    live from the city on every redraw (civ2.exe 0x56D760; game-internals "What a city's defence shows of itself");
    the bot server hands out that bit of the city's attributes and no other (viewfilter.c clean_city)."""
    fixture(m, "disorder.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey(with_map=False)
    known = {k.name: k for k in w.known_cities}
    assert known["Karakorum"].in_disorder and not known["Bokhara"].in_disorder, known
    near = [u.position for u in w.units if w.map.distance(u.position, known["Karakorum"].position) <= 2]
    assert not near, near                                 # fogged: the fist is not read from a unit beside it
    raw = next(c for c in p.view._raw.cities() if c.name == "Karakorum")
    assert raw.attributes == 0x01 and raw.size == 0, (hex(raw.attributes), raw.size)   # that bit alone, no live size
    return f"Karakorum in disorder (size seen {known['Karakorum'].size_when_seen}), Bokhara calm"


@check("the senate: an attack on a treaty partner overruled, the unit where it was, the peace kept (senate.sav)")
def t_senate(m):
    """The fixture senate.sav is airdefence.sav with the Spanish forced into Democracy and at peace with the Japanese
    (tools/fixture.py senate). Toledo's fighter attacks the Japanese Phalanx two tiles away: the Foreign Minister
    warns, the treaty is broken - and the senate cancels the attack."""
    from civ2bot.events import Authority, Overruled
    from civ2bot.questions import ConfirmAttack
    from civ2bot.world import Direction
    fixture(m, "senate.sav")
    p = m.players()[0]
    settle(p)
    w = p.world.survey(with_map=False)
    toledo = w.city("Toledo").position
    fighter = next(u for u in w.units_at(toledo) if u.kind.name == "Fighter")
    p.units.commit(p.units.plan(p.units.activate(fighter)).move(Direction.SE))
    r = p.units.commit(p.units.plan().move(Direction.SE))
    assert r.reason == "the game is waiting for a decision", r
    d = p.decisions.pending()
    q = d.question
    assert isinstance(q, ConfirmAttack) and q.people is p.rulebook.people_named("Japanese"), q
    p.decisions.decide(d, option=q.proceed)
    end, told = time.time() + 5, None
    while told is None and time.time() < end:
        d = p.decisions.pending()
        if d is not None and d.event is not None:
            told = d.event
            p.decisions.decide(d)
        time.sleep(0.1)
    assert isinstance(told, Overruled) and told.by is Authority.SENATE and told.treaty is None, told
    settle(p)
    w = p.world.survey(with_map=False)
    japan = w.power_named("Japanese")
    assert w.unit(fighter.id).position == toledo.step(Direction.SE, w.map.width), w.unit(fighter.id)
    assert Treaty.PEACE in japan.treaties and Treaty.WAR not in japan.treaties, japan.treaties
    return f"{q.treaty.value if q.treaty else 'contact'} with the {q.people.plural} to break: {told.topic}, the fighter held at {w.unit(fighter.id).position}"


@check("the Happy panel's unit row under a republic: the second unit in the field makes a citizen unhappy (afield.sav)")
def t_units_afield(m):
    """afield.sav (the Spanish a Republic): Toledo (size 4) supports a Phalanx at home and two Legions in the field.
    The unit row makes one content citizen unhappy - a republic's first unit out makes no one unhappy (PEDIA.TXT:
    "each military unit after the first") - and the Support box pays a shield for each of the three."""
    from civ2bot.city import Step
    fixture(m, "afield.sav")
    p = m.players()[0]
    settle(p)
    toledo = p.cities.inspect("Toledo")
    happy = toledo.happiness
    assert happy is not None and happy.settled(Step.MARTIAL_LAW) == -1, happy
    assert toledo.totals.support == 3, toledo.totals
    return f"unit row {happy.before(Step.MARTIAL_LAW)} -> {happy.after(Step.MARTIAL_LAW)}, support {toledo.totals.support}"


@check("a calming work bought in a city in disorder stands at the turn's change before the mood is reckoned (senate.sav)")
def t_disorder_bought(m):
    """senate.sav (the Spanish a Democracy) at 0 % luxuries: Valencia (size 5, one unhappy, no Temple) riots at the
    turn's change; the others are calmed with entertainers first, Toledo's craft abroad disbanded (their unhappiness
    under a democracy is more than entertainers settle). On the turn of the riot - the city's disorder flag set - the
    Temple is bought (the game takes the purchase), and at the next change the game builds it, then restores order:
    no second turn of disorder, the democracy stands."""
    from civ2bot.events import CityBuilt, CivilDisorder, OrderRestored
    from civ2bot.units import UnitAction
    fixture(m, "senate.sav")
    p = m.players()[0]
    settle(p)

    def calm_all(but: str = "") -> None:
        for c in p.view.my_cities():
            if c.name == but:
                continue
            d = p.cities.inspect(c.name)
            for k in range(d.size):
                f = d.happiness.steps[-1] if k == 0 else o.after.happiness.steps[-1]
                if f.happy >= f.unhappy + 2 * f.angry:
                    break
                plan = d.plan()
                for t in list(d.worked_tiles)[:k + 1]:
                    plan = plan.release(t.offset)
                o = p.cities.attempt(plan, lambda o: o.after.happiness.steps[-1].happy
                                     >= o.after.happiness.steps[-1].unhappy + 2 * o.after.happiness.steps[-1].angry)
                if o.committed:
                    break
        p.turn.close_city()

    p.set_rates(60, 40, 0)
    w = p.world.survey(with_map=False)
    toledo = w.city("Toledo").position
    for u in [u for u in w.units if u.home_city == toledo and u.position != toledo and u.kind.name != "Spy"]:
        p.units.commit(p.units.plan(p.units.activate(u)).order(UnitAction.DISBAND))
    settle(p)
    calm_all(but="Valencia")
    EVENTS.clear()
    next_turn(p)
    settle(p)
    rioting = {e.city.name for e, _ in EVENTS if isinstance(e, CivilDisorder)}
    assert "Valencia" in rioting, EVENTS
    calm_all(but="Valencia")
    temple = p.rulebook.buildable_named("Temple")
    r = p.production.commit(p.production.plan("Valencia").change(temple).buy())
    assert r.complete and r.after.building == temple and r.after.shields_stored >= temple.cost, r
    p.turn.close_city()
    EVENTS.clear()
    next_turn(p)
    settle(p)
    built = [e for e, _ in EVENTS if isinstance(e, CityBuilt) and e.city.name == "Valencia"]
    assert built and built[0].item == temple, EVENTS
    assert not any(isinstance(e, CivilDisorder) and e.city.name == "Valencia" for e, _ in EVENTS), EVENTS
    assert any(isinstance(e, OrderRestored) and e.city.name == "Valencia" for e, _ in EVENTS), EVENTS
    assert p.view.me().government_name == "democracy", p.view.me().government_name
    return f"rioted: {', '.join(sorted(rioting))}; Valencia's Temple bought, built, order restored"


@check("the climate: global warming feared or striking, told as a typed event (warming.sav)")
def t_climate(m):
    """The fixture warming.sav is modern.sav with sixty tiles polluted (Change Terrain At Cursor → Pollution, the
    Cheat menu) and played on without it to turn 688: the warning came at 667 and 684, the icecaps melted at 672 and
    689. The game draws its lots each turn, so the check plays up to CLIMATE_TURNS turns for either."""
    from civ2bot.events import GlobalWarming
    from civ2bot.turn import Attention
    from civ2bot.units import UnitAction
    fixture(m, "warming.sav")
    p = m.players()[0]
    start, heard = p.world.clock().turn, []
    end = time.time() + 600
    while time.time() < end and not any(isinstance(e, GlobalWarming) for e in heard):
        a = p.turn.wait(timeout=60)
        if a is Attention.DECISION:
            d = p.decisions.pending()
            if d is not None:
                heard.append(d.event)
                p.decisions.decide(d)
        elif a is Attention.UNIT:
            unit = p.units.active()
            if unit is not None:
                p.units.commit(p.units.plan(unit).order(UnitAction.SLEEP if unit.can(UnitAction.SLEEP)
                                                        else UnitAction.SKIP_TURN))
        elif a is Attention.END_OF_TURN:
            if p.world.clock().turn >= start + CLIMATE_TURNS:
                break
            p.end_turn()
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.WINDOW:
            p.turn.close_window()
    warming = next((e for e in heard if isinstance(e, GlobalWarming)), None)
    assert warming is not None, [e for e in heard if e is not None][:12]
    return f"turn {p.world.clock().turn}: {warming}; {len([e for e in heard if e is not None])} typed notices"


CLIMATE_TURNS = 4


@check("game words: every word the library matches against the game is in the game's own text files")
def t_game_words(m):
    """The library names the game's words in civ2bot.words (Section, Line, Phrase) and in the enums registered there
    (units.UnitAction, questions.Reply ...); each must be in the game's text files as its fit says. A word the game
    never writes is never offered and never matched: "Build Farmland" for "Improve Farmland", and every farmland job
    was refused as not offered; "SABOTAGELIST" for SABOTAGE, and a spy's primary target was never picked."""
    import importlib
    import pkgutil
    import civ2bot
    from civ2bot.words import GAME_WORDS, unknown_words
    for module in pkgutil.walk_packages(civ2bot.__path__, "civ2bot."):
        if ".dev" not in module.name and ".bots" not in module.name and not module.name.endswith("__main__"):
            importlib.import_module(module.name)
    fixture(m, "frontier.sav")                       # the instance up
    game = "/home/civ/civ2"
    names = subprocess.run([ENGINE, "exec", m.host.name, "ls", game], check=True, capture_output=True,
                           text=True).stdout.split()
    texts = [subprocess.run([ENGINE, "exec", m.host.name, "cat", f"{game}/{n}"], check=True,
                            capture_output=True).stdout.decode("latin-1") for n in names if n.lower().endswith(".txt")]
    assert len(texts) > 10, names
    missing = unknown_words(texts)
    assert not missing, missing
    return f"{sum(len(e) for e, _ in GAME_WORDS)} words of {len(GAME_WORDS)} enums, each in the game's {len(texts)} text files"


@check("preferences: the options dialogs show what civ2dat wrote to CIV2.DAT (frontier.sav)")
def t_preferences(m):
    """Every start gets the project's CIV2.DAT (docker/civ2-base/civ2dat); the bit positions there are mapped by hand."""
    fixture(m, "frontier.sav")
    p = m.players()[0]
    settle(p)
    listed = subprocess.run([ENGINE, "exec", m.host.name, "civ2dat", "--list"], check=True, capture_output=True, text=True).stdout
    want: dict[str, dict[str, bool]] = {}
    for line in listed.splitlines():
        dialog, option, ticked = line.split("|")
        want.setdefault(dialog, {})[option] = ticked == "1"
    for dialog, options in want.items():
        item = next(i for i in p.client.menu() if i["text"].replace("&", "").startswith(dialog))
        p.client.command(item["id"])
        d = p._wait_dialog({"Game Options": "GAMEOPTIONS", "Graphic Options": "GRAPHICOPTIONS",
                            "City Report Options": "MESSAGEOPTIONS"}[dialog], 10)
        shown = dict(d.checkboxes)
        p.answer(button="Cancel")
        assert shown == options, (dialog, {k: (shown.get(k), v) for k, v in options.items() if shown.get(k) != v})
    return ", ".join(f"{d}: {len(o)} options" for d, o in want.items())


@check("settings and passwords: the options dialogs as typed settings, and the word a seat is held by")
def t_settings(m):
    fixture(m, "senior.sav")
    p = m.players()[0]
    settle(p)
    before = p.options("Game Options")
    assert before and all(isinstance(v, bool) for v in before.values()), before
    label = next(iter(before))
    after = p.set_options("Game Options", {label: not before[label]})
    assert after[label] is not before[label], (label, before[label], after[label])
    p.set_options("Game Options", {label: before[label]})
    assert p.options("Game Options") == before
    try:
        p.set_options("Game Options", {"Trebuchets Allowed": True})
        raise AssertionError("a setting the dialog does not carry was accepted")
    except Civ2Error:
        pass
    # A password holds the seat; the game shows what is typed, so nothing is hidden that the screen does not hide.
    p.set_password("hemlis")
    assert p.dialog() is None, p.dialog()
    p.save_game("pwtest.sav")
    p.load_game("pwtest.sav")
    return f"Game Options: {len(before)} settings, {label!r} toggled and restored; password set and the save reloaded"


@check("scenarios: the briefing, the powers it offers, and playing one of them (ROME.SCN)")
def t_scenario(m):
    from civ2bot.lobby import Difficulty, GameSetup, Gender
    from civ2bot.words import Line
    from civ2bot.plans import PlanRejected
    m.start(save="senior.sav")                                           # reuses a running instance; sets up the UI handle
    m.host.ui.restart()                                                  # a fresh game process stands at the main menu
    end = time.time() + 60
    while time.time() < end:                                             # the connection is the new process's own
        try:
            p = m.players()[0]
            if (d := p.dialog()) is not None and d.section == "MAINMENU":
                break
        except Civ2Error:
            pass
        time.sleep(1)
    else:
        raise AssertionError("the restarted game never reached the main menu")
    # ROME.SCN lies in the game's own directory in every copy; the scenario collections' folders do not
    try:
        p.lobby.begin_scenario("ROME.SCN", power=People.named("Hittites"))
        raise AssertionError("a power the scenario does not offer was accepted")
    except PlanRejected:
        pass
    p._wait_dialog("MAINMENU", 30)
    scenario = p.lobby.begin_scenario("ROME.SCN",
                                      GameSetup(difficulty=Difficulty.KING, gender=Gender.FEMALE, leader_name="Botilda"),
                                      power=People.named("Carthaginians"))
    assert scenario.title == "The Rise Of Rome", scenario.title
    assert any(line.startswith("Length:") for line in scenario.briefing), scenario.briefing
    assert [p_.plural for p_ in scenario.powers[:2]] == ["Romans", "Carthaginians"], scenario.powers
    seen: list[str] = []
    end = time.time() + 30
    while time.time() < end:                 # the powers before ours move first, and the title names what the map
        shown = p.window("map")              # shows of them (a city of theirs); ours once our turn is up. The title
        # is drawn text, and a city's label can stand above it (1024x768: Syracuse at the view's top edge)
        playing = next((t["text"] for t in shown.texts if t["text"].endswith(" " + Line.MAP)), shown.title)
        if playing not in seen:
            seen.append(playing)
        if "Carthaginian" in playing:
            break
        time.sleep(0.2)
    assert "Carthaginian" in playing, seen
    # The scenario keeps its own calendar: the status panel writes the scenario's date, not the rulebook's year.
    assert any("278 B.C." in line for line in p.window("status").lines()), p.window("status").lines()
    return f"{scenario.title}: {len(scenario.powers)} powers, playing {playing}"


@check("lifecycle: Retire with final score → main menu → rejected setup → new game with choices")
def t_lifecycle(m):
    from civ2bot import PlanRejected
    from civ2bot.lobby import Age, Barbarians, Climate, Difficulty, GameSetup, Gender, LandForm, Rule, TooFewCivilizations
    fixture(m, "senior.sav")
    p = m.players()[0]                                                   # (a game in cheat mode or after the year 2020
    settle(p)                                                            # gets no score ranking at Retire)
    while (d := p.dialog()) is not None:                                 # a turn's reports arrive in their own time
        p.answer(button=d.buttons[0] if d.buttons else "OK")
        time.sleep(0.4)
    assert p.lobby.quit(confirm=False) is False and p.dialog() is None     # "Do you really want to quit?" - No
    score = p.lobby.retire()
    assert score.total is not None and score.rating_percent is not None and p.lobby.at_main_menu(), score
    try:
        p.lobby.new_game(GameSetup(tribe=People.named("Atlantis")))
        raise AssertionError("an unknown tribe was accepted")
    except PlanRejected:
        pass
    assert p.lobby.at_main_menu()                                        # backed all the way out of the setup
    # a world of our own measure and rules: 40x30 squares, young, wet, continents, no spaceships
    setup = GameSetup(map_size=(40, 30), difficulty=Difficulty.KING, competition=3,
                      barbarians=Barbarians.VILLAGES_ONLY, land_form=LandForm.CONTINENTS, climate=Climate.WET,
                      age=Age.YOUNG, rules={Rule.BLOODLUST: True, Rule.NO_RESTART: True},
                      gender=Gender.FEMALE, tribe=People.named("Vikings"), leader_name="Botilda")
    for attempt in range(10):                     # a world without room for all three is started over
        try:
            p.lobby.new_game(setup) if attempt == 0 else p.lobby.start_over(setup)
            break
        except TooFewCivilizations:
            continue
    d = p.decisions.pending()
    assert d and d.topic == "INIT" and "Botilda" in d.message and "Vikings" in d.message, d
    p.decisions.decide(d)
    assert settle(p) == "unit" and p.units.active().unit.kind.name == "Settlers"
    g = p.view.game()                                                    # the first turn has begun: turn 1, 4000 B.C.
    assert (g.turn, g.year, g.difficulty, g.barbarians) == (1, -4000, 3, 0) and p.view.map_size() == (80, 30), (g, p.view.map_size())
    assert (g.map_area, g.bloodlust, g.no_restart, g.flat_world, g.simplified_combat) == (1200, True, True, False, False), g
    return (f"final score {score.total} ({score.rating_percent} %); new game: Botilda of the Vikings, King, "
            f"40x30 squares, no spaceships")


@check("game start: a tribe of our own with its titles, an accelerated start, computer opponents chosen, a premade world, a flat one")
def t_game_start(m):
    from civ2bot.lobby import CustomTribe, Difficulty, GameSetup, Rule, TooFewCivilizations
    p = main_menu(m)
    tribe = CustomTribe("Botulf", "Moomins", "Moomin", titles={Government.ANARCHY: "Hooligan", Government.DEMOCRACY: "Kingpin"})
    setup = GameSetup(difficulty=Difficulty.CHIEFTAIN, competition=5, starting_year=-3200,
                      opponents=tuple(People.named(n) for n in ("Zulus", "Vikings", "Aztecs", "Greeks", "Mongols", "Persians")),
                      custom_tribe=tribe)
    try:
        p.lobby.new_game(setup)
    except TooFewCivilizations:
        pass                                                             # the game runs: what matters here is the start
    d = p.decisions.pending()
    assert d and d.topic == "INIT" and "Botulf" in d.message and "Moomins" in d.message, d
    known = d.message.count(",") + 1                                     # an accelerated start knows more than the usual
    p.decisions.decide(d)
    settle(p)                                                            # the calendar is set as the first turn begins
    clock = p.world.clock()
    assert -3200 <= clock.year < -3000, clock                            # 3200 B.C. and on, not 4000 B.C.
    # ... and a premade world, its resources as the map has them and the starting places anew; then a flat one
    def retire():
        settle(p)
        while (d := p.dialog()) is not None:                             # a turn's reports arrive in their own time
            p.answer(button=d.buttons[0] if d.buttons else "OK")
            time.sleep(0.4)
        p.lobby.retire()
    retire()
    p.lobby.new_game(GameSetup(premade_world="WORLD_S.MP", random_resources=False, random_starts=True,
                               difficulty=Difficulty.CHIEFTAIN))
    assert p.view.map_size() == (80, 50) and p.world.survey().map.wraps, p.view.map_size()   # the small Earth
    retire()
    p.lobby.new_game(GameSetup(difficulty=Difficulty.CHIEFTAIN, competition=3, rules={Rule.FLAT_WORLD: True}))
    settle(p)
    assert p.view.game().flat_world and not p.world.survey().map.wraps, p.view.game()
    return f"Botulf of the Moomins, {clock}, {known} advances known; the small Earth premade; a flat world"


@check("resting and working: the game says which it is doing (IDLE)")
def t_idle(m):
    from civ2bot.turn import Attention
    fixture(m, "senior.sav")
    p = m.players()[0]
    settle(p)
    assert p.client.settled(still_ms=100), f"the game never came to rest (idle {p.client.idle_ms()} ms)"
    resting = p.client.idle_ms()
    assert resting >= 100, resting
    # ... and while the other players move, it says it is working
    turn = p.view.game().turn
    while p.turn.attention() is Attention.UNIT:
        try:
            p.units.commit(p.units.plan(p.units.active()).order("Sleep"))
        except Civ2Error:
            break
    p.turn.end_turn()
    working = []
    end = time.time() + 30
    while time.time() < end and p.view.game().turn == turn:
        working.append(p.client.idle_ms())
        time.sleep(0.05)
    assert working, "the turn changed before anything could be measured"
    assert min(working) < resting, (resting, min(working), max(working))
    return f"resting {resting} ms; while the others moved, down to {min(working)} ms"


@check("changes: the game counts what a player would notice, and a wait for one is answered as it comes (WAIT)")
def t_changes(m):
    import threading
    from civ2bot.client import Civ2Client
    fixture(m, "senior.sav")
    p = m.players()[0]
    settle(p)
    seen = p.client.changes()
    assert seen is not None, "the game does not count its changes (is the CPU fix installed?)"
    time.sleep(3)
    at_rest = p.client.changes() - seen                                   # our own turn, a unit blinking
    # a second connection waits while this one opens a dialog: it is answered when the dialog comes
    other = Civ2Client(*p.client._address, token=p.client._token, timeout=10)
    seen, waited = p.client.changes(), {}

    def wait() -> None:
        t0 = time.time()
        waited["count"], waited["after"] = other.wait_for_change(seen, 3.0), time.time() - t0

    waiter = threading.Thread(target=wait)
    waiter.start()
    time.sleep(0.5)
    p.do("Foreign Minister")
    p._wait_dialog("REPORTFOREIGN")
    waiter.join(5)
    assert waited.get("count") not in (None, seen) and waited["after"] < 2.5, waited
    p.answer(button="Cancel")
    end = time.time() + 5
    while p.dialog() and time.time() < end:                              # a follow-up dialog
        p.answer(button=p.dialog().buttons[0])
    # with the count current and nothing done, the wait lasts its time
    now = p.client.changes()
    t0 = time.time()
    same = other.wait_for_change(now, 1.0)
    other.close()
    return (f"{at_rest} changes in 3 s at rest; a dialog answered a wait after {waited['after']:.2f} s; "
            f"a wait with nothing done: {time.time() - t0:.2f} s ({'no change' if same == now else 'a change'})")


@check("peoples named blank and alike: the Foreign Minister's rows, an emissary's request and an audience give the "
       "right People (a new game in a debug instance); the names a civilization was given handed out (senior.sav)")
def t_blank_tribe(m):
    """A tribe a player names at the start may be blank, and Edit Name gives a running game the same (a saved game
    loaded again keeps such names for the human's people alone: the computer's go back to the rules'). A new game:
    the player's tribe named blank (leader Botulf), handed to the computer, the player the next people; met by our
    Warriors stepping beside them - their emissary asks by the leader - then the third people named blank too and
    met. Every row and title names both by an empty word: the leader tells them apart, and never as the other."""
    from civ2bot.dev.cheat import Cheat
    from civ2bot.lobby import CustomTribe, Difficulty, GameSetup, WorldSize
    from civ2bot.questions import AudienceRequest
    p = fixture(m, "senior.sav")             # the trust boundary hands out the names a civilization was given
    me = p.rulebook.people(p.view.me().leader)
    assert me is not None and (me.plural, me.leader) == ("Spanish", "Senior Player"), me
    m.host.ui.restart({"CIV2BOT_DEBUG": "1"})
    try:
        end = time.time() + 60
        while not m.players()[0].lobby.at_main_menu() and time.time() < end:
            time.sleep(0.5)
        p = m.players()[0]
        p.lobby.new_game(GameSetup(world_size=WorldSize.SMALL, competition=3, difficulty=Difficulty.KING,   # no tutorial
                                   custom_tribe=CustomTribe("Botulf", "", "")))
        cheat = Cheat(p)
        cheat.clear()
        cheat.on()
        cheat._command("Set Human Player")                              # the blank tribe's own row stands greyed
        p.answer(option=next(o for o in cheat._dialog("SETHUMAN").options if o.strip()), button="OK")
        cheat.clear()

        def met(civ: int, leader: str):
            """Meets civilization `civ`: its request for an audience is to name the people that plays it."""
            cheat.meet(civ)
            q = m.players()[0]
            end = time.time() + 15
            while (d := q.decisions.pending()) is None and time.time() < end:
                time.sleep(0.2)
            want = q.rulebook.people(next(c.leader for c in q._raw.civs() if c.index == civ))
            assert want is not None and want.plural == "" and want.leader == leader, want
            if d is not None and d.topic == "EMISSARY":
                asks = d.question
                assert isinstance(asks, AudienceRequest) and asks.people == want and d.speaker == want, (d, asks, want)
                q.decisions.decide(d, asks.refuse)
            q.client.settled(still_ms=FIXTURE_REST_MS, timeout=10)       # the contact's work done before the next step
            cheat.clear()
            return want, d is not None and d.topic == "EMISSARY"

        others = [c for c in p._raw.civs() if c.index not in (0, p.view.my_civ)]
        botulf_civ = next(c.index for c in others if p.rulebook.people(c.leader).leader == "Botulf")
        third = next(c for c in others if c.index != botulf_civ)
        botulf, asked_first = met(botulf_civ, "Botulf")
        third_leader = p.rulebook.people(third.leader).leader
        cheat.edit_names(p.rulebook.people(third.leader).adjective, tribe="", adjective="")
        twin, asked_second = met(third.index, third_leader)
        p = m.players()[0]                                                 # the rules read anew: both blank
        cheat.off()
        rows = {r.civ: r for r in p.diplomacy.foreign_minister().relations}
        assert set(rows) == {botulf_civ, third.index}, rows
        assert rows[botulf_civ].people == botulf and rows[third.index].people == twin and botulf != twin, rows
        powers = {pw.civ: pw.people for pw in p.world.survey(with_map=False).powers}
        assert powers == {botulf_civ: botulf, third.index: twin}, powers
        talk = p.diplomacy.request_audience(botulf)
        assert talk.people == botulf, talk
        # (the talk is left standing, the game is started anew: an emissary who opens with a demand cannot be left politely)
        return (f"two peoples named blank, led by Botulf (civ {botulf_civ}) and {third_leader} (civ {third.index}): the "
                f"minister's rows, the powers and an audience told them apart; emissaries asked: "
                f"{int(asked_first) + int(asked_second)}")
    finally:
        m.host.ui.restart()


@check("the trust boundary: the same reads with and without CIV2BOT_DEBUG")
def t_trust_boundary(m):
    if not m.host.running():
        m.start(save="senior.sav")
    counts, terrains = {}, {}
    for mode, env in (("debug", {"CIV2BOT_DEBUG": "1"}), ("bot", None)):
        m.host.ui.restart(env)
        m.host.ui.load_save("senior.sav")
        p = m.players()[0]
        raw = p.view._raw
        foreign = [u for u in raw.units() if u.owner != 4]
        counts[mode] = (len(foreign), sum(1 for c in raw.cities() if c.owner != 4),
                        sum(c.gold for c in raw.civs() if c.index not in (0, 4)), len(p.view.visible_units()))
        world = raw.map()                                                # the explored tiles' terrain: a desert (0)
        terrains[mode] = {(x, y): (t.terrain, t.river) for y in range(world.height)   # is handed out as a desert
                          for x in range(y % 2, world.width, 2) if (t := world.tile(x, y)).visible_to(4)}
        from civ2bot.city import CITY_GLOBALS, CITY_GLOBALS_SIZE
        if mode == "debug":
            assert len(p.client.read(0x400000, 16)) == 16                # raw memory can be read
            assert any(not u.visibility & 16 for u in foreign)           # ... and contains what is hidden
            assert len(p.client.read(CITY_GLOBALS, CITY_GLOBALS_SIZE)) == CITY_GLOBALS_SIZE
        else:
            assert all(u.visibility == 16 for u in foreign)
            try:                                                         # the Happy panel: only with a city of ours on screen
                p.client.read(CITY_GLOBALS, CITY_GLOBALS_SIZE)
                raise AssertionError("the city reckoning was handed out with no city window")
            except Civ2Error:
                pass
            assert p.cities.inspect("Madrid").happiness is not None
    (all_units, all_cities, their_gold, seen_debug), (units, cities, gold, seen) = counts["debug"], counts["bot"]
    assert all_units > units == seen == seen_debug, counts               # the view is the same; only the raw data differs
    assert all_cities > cities == 3 and their_gold > gold == 0, counts
    wrong = {xy: (t, terrains["bot"].get(xy)) for xy, t in terrains["debug"].items() if terrains["bot"].get(xy) != t}
    deserts = sum(1 for t, _ in terrains["debug"].values() if t == 0)
    assert terrains["debug"] and not wrong, f"{len(wrong)} explored tiles handed out as another terrain: {list(wrong.items())[:5]}"
    return (f"debug: {all_units} foreign units, {all_cities} cities, {their_gold} gold → bot: {units}, {cities}, {gold};"
            f" {len(terrains['bot'])} explored tiles' terrain the same ({deserts} desert)")


@check("the referee's SCORE: every civilization's score as the game reckons it, refused to a bot")
def t_referee_score(m):
    """The score of other peoples is no player's to see: SCORE answers only CIV2BOT_REFEREE's token (the arena's
    referee) - not a bot's token, nor a connection to a game with no token at all. Ours equals World → Civilization
    Score, part by part, and our cities the cities we hold."""
    from civ2bot.advisors import ScoreItem
    from civ2bot.client import Civ2Client, ScoreRefused
    from civ2bot.dev.ui import GameUI
    if not m.host.running():
        m.start(save="senior.sav")
    m.host.ui.restart()
    m.host.ui.load_save("senior.sav")
    try:                                                         # no token: the bot that runs its own game, no umpire
        m.players()[0].client.score()
        raise AssertionError("SCORE answered a connection with no token")
    except ScoreRefused:
        pass
    bot, umpire = "api-test-bot", "api-test-referee"
    ui = GameUI(m.host.name, m.host.port, token=umpire)
    ui.restart({"CIV2BOT_TOKEN": bot, "CIV2BOT_REFEREE": umpire})
    try:
        ui.load_save("senior.sav")
        try:
            Civ2Client("127.0.0.1", m.host.port, token=bot).score()
            raise AssertionError("SCORE answered a bot's token")
        except ScoreRefused:
            pass
        p = Player(Civ2Client("127.0.0.1", m.host.port, token=umpire))
        settle(p)
        board = p.client.score()
        assert board is not None and not board.scenario and board.turn == p.world.clock().turn, board
        me = p.view.game().my_civ
        mine = next(s for s in board.scores if s.civ == me)
        page = p.advisors.civilization_score()
        named = {ScoreItem.CITIZENS: mine.citizens, ScoreItem.ACHIEVEMENTS: mine.wonders,
                 ScoreItem.FUTURE_TECHNOLOGY: mine.future_advances, ScoreItem.PEACE: mine.peace,
                 ScoreItem.POLLUTION: mine.pollution, ScoreItem.BARBARIANS: mine.barbarians}
        assert page.total == mine.total, (page, mine)
        assert all(named[part.item] == part.points for part in page.parts if part.item in named), (page, mine)
        assert len(board.scores) > 1 and all(s.total == max(0, s.citizens + s.wonders + s.future_advances + s.peace
                                                             + s.pollution + s.barbarians) for s in board.scores), board
        held = len(p.view.my_cities())
        assert mine.cities == held and all(s.cities is not None and s.cities >= 0 for s in board.scores), (mine, held)
        p.client.close()
    finally:
        ui.restart()                                             # the next check finds a game without tokens
        ui.close()
    return (f"turn {board.turn}: ours {mine.total} = the page's, {mine.cities} cities = ours; {len(board.scores)} "
            f"civilizations ({', '.join(f'{s.civ}: {s.total} ({s.cities} cities)' for s in board.scores)}); refused "
            f"with no token and to a bot's")


BASIC = (t_view, t_no_leak, t_world, t_specials, t_menu, t_dialog, t_dialog_under_report, t_trade, t_reference, t_proposal, t_windows, t_census, t_rates, t_tax_window, t_realm, t_log, t_science,
         t_city_plan, t_production, t_build, t_end_turn, t_unit_plan, t_goto_and_stacks, t_city_window_rest,
         t_center_on, t_disband, t_menu_rebuilt, t_step_when_up)   # build on each other, in one game from senior.sav
OWN_FIXTURE = (t_terrain_change, t_overflow, t_nuclear, t_calm_zoom, t_caravan, t_agents, t_missions, t_diplomat_bribe, t_incite, t_planted_nuke, t_diplomacy, t_air, t_air_defence, t_spies, t_frontier, t_modern, t_wonders_pages, t_ended_wonder, t_refusals, t_senate, t_stacked, t_eras, t_disorder_drawn, t_units_afield, t_disorder_bought, t_climate, t_space, t_preferences, t_game_words, t_pick_beside, t_no_moves_left, t_stack_row_taken, t_historian,
               t_demographics_best_other, t_settings, t_scenario, t_lifecycle, t_game_start, t_idle, t_changes, t_trust_boundary, t_blank_tribe, t_trade_blank_tribe, t_referee_score)   # restart the game themselves
LONGEST_FIRST = (t_frontier, t_terrain_change, t_spies, t_modern, t_refusals, t_idle, t_lifecycle, t_nuclear, t_overflow, t_settings, t_caravan,
                 t_scenario, t_game_start, t_agents, t_missions, t_diplomat_bribe, t_incite, t_planted_nuke, t_diplomacy, t_air, t_air_defence, t_senate, t_stacked, t_eras, t_disorder_drawn, t_units_afield, t_disorder_bought, t_climate, t_space, t_trust_boundary, t_changes, t_preferences, t_game_words, t_pick_beside, t_no_moves_left, t_stack_row_taken, t_historian, t_demographics_best_other, t_blank_tribe, t_referee_score)   # by the time each takes, for -j


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("-k", metavar="TEXT", default="", help="run only the checks whose function name contains TEXT")
    ap.add_argument("-j", metavar="N", type=int, default=1, help="game instances side by side (default 1)")
    ap.add_argument("--coverage", action="store_true", help="record what the run exercised (tools/coverage.py)")
    ap.add_argument("--screen", type=screen_size, metavar="WxH",
                    help="the game's screen size, e.g. 1024x768 (default: the image's, 1280x960)")
    args = ap.parse_args()
    if not 1 <= args.j <= 6:
        ap.error("-j must be 1-6")
    if args.build:
        subprocess.run(build_dll_command(),
                       check=True, capture_output=True)
    t0 = time.time()
    place = {t: i for i, t in enumerate(BASIC + OWN_FIXTURE)}
    basic = [t for t in BASIC if args.k in t.__name__]
    if basic:                                        # the checks build on each other: all of them up to the last selected
        basic = list(BASIC[:BASIC.index(basic[-1]) + 1])
    own = queue.SimpleQueue()
    selected = list(basic)
    for t in (LONGEST_FIRST if args.j > 1 else OWN_FIXTURE):
        if args.k in t.__name__:
            own.put(t)
            selected.append(t)
    matches = [Match(players=1, slot=1 + n, screen=args.screen)   # own names/ports: no clash with a match in progress
               for n in range(args.j)]

    def work(m: Match, chain: list) -> None:
        if chain:
            try:
                m.start(save="senior.sav")
            except (Exception, SystemExit) as e:     # noqa: BLE001 – counted as a failure; the other instances go on
                RESULTS.append((place[chain[0]], f"slot {m.slot}: senior.sav", False, f"{type(e).__name__}: {e}"))
                traceback.print_exc()
                chain = []
            p = m.players()[0] if chain else None
            for test in chain:
                RUNNING.place = place[test]
                test(p)
        while True:
            try:
                test = own.get_nowait()
            except queue.Empty:
                return
            RUNNING.place = place[test]
            test(m)

    workers = [threading.Thread(target=work, args=(m, basic if n == 0 else []), name=f"slot{m.slot}")
               for n, m in enumerate(matches)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    if not args.keep:
        for m in matches:
            m.stop()
    reported = {r[0] for r in RESULTS}
    for t in selected:                               # a check that said nothing - its thread ended, or never ran it
        if place[t] not in reported:
            RESULTS.append((place[t], t.__name__, False, "no result: the check did not run to an end"))
    if not selected:
        print(f"no check's name contains {args.k!r}")
        return 1
    for _, name, ok, detail in sorted(RESULTS, key=lambda r: r[0]):
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    failed = sum(not ok for _, _, ok, _ in RESULTS)
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} OK in {time.time() - t0:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
