#!/usr/bin/env python3
"""A ship of our own to Alpha Centauri in a single-player game, and what the game shows when it lands (~6 min).

  tools/space_test.py [--keep] [--coverage] [--slot N] [--screen WxH]   --coverage: record what it exercised
                                  (tools/coverage.py); --screen: another screen size than the image's 1280x960

From tools/fixtures/landing.sav (tools/fixture.py landing: a late game's Romans with factories and a ship begun,
30000 gold, no rival ship on its way) in an instance of its own: each turn the parts of the fastest design the treasury affords are bought in the cities that offer
them (the Strategist's space.py plans the design and hands the parts out), the ship is launched once complete, and
the turns are played on - the units left as they stand - until it lands. What the game says from the launch to the
end is logged: the launch, the voyage, the landing, the score.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "strategist")]   # the projects it imports
if "--coverage" in sys.argv:                     # before the library is imported: it starts recording as it loads
    os.environ["CIV2BOT_COVERAGE"] = str(ROOT / "arena/coverage/space-test")

from civ2bot import Civ2Error, Player                # noqa: E402
from strategist import space as plan    # noqa: E402
from civ2bot.dev.host import screen_size          # noqa: E402
from civ2bot.match import Match                      # noqa: E402
from civ2bot.plans import ModalWindowOpen, PlanRejected   # noqa: E402
from civ2bot.questions import ChooseSpaceshipPart, KeepPlaying   # noqa: E402
from civ2bot.rulebook import ImprovementType    # noqa: E402
from civ2bot.turn import Attention                   # noqa: E402

MAX_TURNS = 80


def log(what: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {what}", flush=True)


def answer(p: Player, seen: list[str]) -> bool:
    """The game's questions with their safe answers; False when the game is over."""
    d = p.decisions.pending()
    if d is None:
        return True
    seen.append(d.topic)
    q = d.question
    log(f"  {d.topic}: {d.event or d.message[:100]!r}" + (f" [{d.title!r} {list(d.options)} {list(d.buttons)}]"
                                                           if d.topic == "?" else ""))
    if isinstance(q, ChooseSpaceshipPart):
        p.decisions.decide(d, option=q.scarcest)
    elif isinstance(q, KeepPlaying):
        p.decisions.decide(d, option=q.stop)
        return False
    else:
        p.decisions.decide(d)
    return True


def settle(p: Player, seen: list[str]) -> bool:
    """The game's questions answered and its windows closed (the parts' notices come mid-turn); False when the game
    is over."""
    for _ in range(50):
        a = p.turn.attention()
        if a is Attention.DECISION:
            if not answer(p, seen):
                return False
        elif a is Attention.WINDOW:
            p.turn.close_window()
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        else:
            return True
    return True


def next_turn(p: Player, seen: list[str]) -> bool:
    """Ends the turn and plays on to our next one; False when the game is over."""
    if not settle(p, seen):
        return False
    turn = p.world.clock().turn
    end_turn(p)
    end = time.time() + 600
    while time.time() < end:
        a = p.turn.wait(timeout=60)
        if a is Attention.GAME_OVER:
            return False
        if a is Attention.DECISION:
            if not answer(p, seen):
                return False
        elif a is Attention.CITY_SCREEN:
            p.turn.close_city()
        elif a is Attention.WINDOW:
            p.turn.close_window()
        elif a is Attention.VIEWING:
            p.turn.resume_moving()
        elif a in (Attention.UNIT, Attention.END_OF_TURN):
            if p.world.clock().turn > turn:
                return True
            end_turn(p)
    raise TimeoutError("the next turn did not come")


def end_turn(p: Player) -> None:
    """End Player Turn, unless a notice came up after the look that settled the turn (BADSPACE for every city still
    on SS Structural after the launch): then the wait above answers it, and the turn is ended again. The same when
    the game moved on between the look and the choice (End Player Turn offered, then gone: a notice of the turn's end
    came up in between)."""
    try:
        p.end_turn()
    except ModalWindowOpen:
        pass
    except Civ2Error as e:
        log(f"  the turn not ended yet: {e}")


def buy(p: Player, city: str, item: str) -> bool:
    try:
        wanted = p.rulebook.buildable_named(item)
        assert wanted is not None, item
        r = p.production.commit(p.production.plan(city).change(wanted).buy())
    except (Civ2Error, PlanRejected) as e:
        log(f"  {city}: {item} not bought ({e})")
        return False
    finally:
        if p.situation() == "city":
            p.turn.close_city()
    return r.complete


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--coverage", action="store_true")
    ap.add_argument("--slot", type=int, default=5)
    ap.add_argument("--screen", type=screen_size, metavar="WxH",
                    help="the game's screen size, e.g. 1024x768 (default: the image's, 1280x960)")
    args = ap.parse_args()
    m = Match(players=1, slot=args.slot, screen=args.screen)
    m.start(save="landing.sav", fresh=True)
    p = m.players()[0]
    seen: list[str] = []
    end = time.time() + 60
    while time.time() < end and not p.world.survey(with_map=False).cities:
        if p.turn.wait(timeout=5) is Attention.DECISION:
            answer(p, seen)
    while p.turn.attention() is Attention.DECISION:
        answer(p, seen)
    launched = False
    for _ in range(MAX_TURNS):
        if not next_turn(p, seen):
            break
        w = p.world.survey(with_map=False)
        log(f"turn {w.clock.turn}, {w.clock.year}: gold {p.realm.inspect().gold}")
        if launched:
            continue
        if not settle(p, seen):
            break
        try:
            ship = p.space.own()
        except (Civ2Error, PlanRejected) as e:
            log(f"  the report: {e}")
            continue
        yards = []
        for c in w.cities:
            try:
                options = {o.item.key for o in p.production.inspect(c.position).options
                           if isinstance(o.item, ImprovementType)}
            except (Civ2Error, PlanRejected):
                continue
            finally:
                if p.situation() == "city":
                    p.turn.close_city()
            if options & set(plan.PARTS):
                yards.append(plan.Yard(c.position, c.shields_per_turn, c.building, c.shields_stored))
        if not yards:
            log("  no city builds spaceship parts yet")
            continue
        gold = p.realm.inspect().gold
        design = plan.choose_design(sum(y.shields_per_turn for y in yards), gold, len(yards))
        if plan.complete(design, ship) or (ship is not None and not plan.missing(design, ship) and ship.success > 0):
            # the report looked at again, as the Strategist does on the turn the ship is complete: an inspection
            # never presses the Launch (b827 s1 t442) - a ship launched by it would refuse the launch below
            for _ in range(2):
                settle(p, seen)
                again = p.space.own()
                assert ship is not None and again is not None and again.parts == ship.parts, again
            arrival = p.space.launch()
            launched = True
            log(f"  LAUNCHED: {ship} - arrival {arrival}")
            continue
        for at, part in plan.allocate(design, ship, yards).items():
            city = w.city_at(at)
            if city is not None:
                buy(p, city.name, p.rulebook.improvement_of(part).name)
        log(f"  ship {ship}; design {design}")
    over = "EAGLEHASLANDED" in seen or "CENTAURI" in seen or "KEEPPLAYING" in seen
    if over:
        try:
            score = p.lobby.closing_score(timeout=60)
            log(f"the closing score: {score.total}, rating {score.rating_percent}%, {len(score.lines)} lines")
        except (Civ2Error, PlanRejected) as e:
            log(f"the closing screens: {e}")
    log(f"the notices from the launch on: {seen[-30:]}")
    log(f"space test {'OK' if launched and over else 'FAILED'}")
    if not args.keep:
        m.stop()
    return 0 if launched and over else 1


if __name__ == "__main__":
    sys.exit(main())
