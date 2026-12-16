#!/usr/bin/env python3
"""Both sides of a fight: two seats of our own in one network game, one attacking, one told (~1 min).

  tools/duel_test.py [--keep] [--coverage]      --coverage: record what it exercised (tools/coverage.py)

The fixture tools/fixtures/duel.sav (tools/fixture.py duel) is hosted as a network game: the Spanish in the first
seat, the Japanese in the second, at war. The Spanish act, and each step is checked in what the Japanese are told -
the notices a single-player game shows the computer, never the player: a unit bribed away, a city investigated, a
missile attack, fighters scrambling to a city's defence. First, the host's turn start: the Spanish buy a unit, both
end the turn, and the bot kit starts the host's next turn only once the game has gone through its cities - the bought
box read delivered, not full (pass 686: the host's city pass follows its word as a client's does). Last, a Go To the
game cuts short beside an enemy unit: the unit is left with orders NONE, comes up again at once and walks on the same
turn.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "strategist")]   # the projects it imports
if "--coverage" in sys.argv:                     # before the library is imported: it starts recording as it loads
    os.environ["CIV2BOT_COVERAGE"] = str(ROOT / "arena/coverage/duel-test")

from civ2bot import Player                           # noqa: E402
from civ2bot.botkit import BotBase, BotTopic, GoToEnd  # noqa: E402
from civ2bot.rulebook import UnitType                # noqa: E402
from civ2bot.turn import Attention                   # noqa: E402
from civ2bot.espionage import Mission, UnitMission   # noqa: E402
from civ2bot.events import (CityInvestigated, FightersScrambled, ImprovementSabotaged,   # noqa: E402
                            MissileAttack, UnitBribed)
from civ2bot.match import Match                      # noqa: E402
from civ2bot.world import Direction, Position, UnitOrders  # noqa: E402

SAVE = "duel.sav"
SPANISH_ROW, JAPANESE_ROW = 3, 1                     # the rows of the "Player N:" list the two seats take
KYOTO, OSAKA = Position(11, 23), Position(4, 20)
PAST_THE_BOMBER = Position(25, 23)                   # east of Toledo, past the Japanese Bomber standing at (21,23)
PHALANX_BESIDE_TOLEDO, PHALANX_BY_KYOTO = Position(19, 25), Position(10, 24)


def settle(p: Player, quiet: float = 2.5, limit: float = 40) -> None:
    """Answers the notices standing until the screen has been still for `quiet` seconds."""
    end, calm = time.time() + limit, time.time() + quiet
    while time.time() < min(end, calm):
        d = p.decisions.pending()
        if d is not None and not d.options:
            p.decisions.decide(d)
            calm = time.time() + quiet
        time.sleep(0.2)


told_params: dict[type, dict] = {}                   # the placeholders of the last notice of each kind told


def told(p: Player, kind: type, timeout: float = 15) -> object:
    """The next notice of the typed kind the seat is shown, acknowledged; the others met on the way too."""
    end = time.time() + timeout
    seen = []
    while time.time() < end:
        d = p.decisions.pending()
        if d is None:
            time.sleep(0.2)
            continue
        seen.append(d.topic)
        event = d.event
        p.decisions.decide(d)
        if isinstance(event, kind):
            told_params[kind] = dict(d.params)
            return event
    raise AssertionError(f"no {kind.__name__} was shown; the notices were {seen}")


def fly(p: Player, unit_id: int, target: Position, avoid: set[Position]) -> None:
    """An aircraft a step at a time to the tile beside `target`, round the tiles in `avoid`."""
    a = p.units.activate(p.world.survey(with_map=False).unit(unit_id))
    while a is not None and a.unit.id == unit_id and a.unit.position.distance_to(target) > 1:
        here = a.unit.position
        step = min((d for d in Direction if here.step(d) not in avoid),
                   key=lambda d: (here.step(d).distance_to(target), d.name))
        r = p.units.commit(p.units.plan(a).move(step))
        assert r.applied, r
        a = p.units.active()


class TurnStartWatch(BotBase[BotTopic]):
    """The bot kit's loop with nothing of its own but a look at one city's box as the turn starts."""
    city = ""
    seen: tuple[int, str] | None = None

    def on_turn_start(self) -> None:
        c = self.p.world.survey(with_map=False, foreign=False).city(self.city)
        assert c is not None
        self.seen = (c.shields_stored, str(c.building))


def host_turn_start(spanish: Player, japanese: Player) -> str:
    """The Spanish (the host) buy a unit; both end the turn; the host's next turn, played by the bot kit's loop, starts
    with the bought box delivered (pass 686: under the word the box stood full, and a turn started on a unit seen up
    between the reports read it so)."""
    w = spanish.world.survey(with_map=False, foreign=False)
    for city in (c for c in w.cities if isinstance(c.building, UnitType)):
        try:
            spanish.production.commit(spanish.production.plan(city.position).buy())
            break
        except Exception:                               # noqa: BLE001 - not this one (bought already, short of gold)
            continue
    else:
        raise AssertionError("no unit could be bought in a Spanish city")
    settle(spanish)
    full = spanish.world.survey(with_map=False, foreign=False).city(city.name)
    assert full is not None
    bot = TurnStartWatch(spanish, "host", BotTopic)
    bot.city, turn0 = city.name, w.clock.turn
    bot.turn_started = turn0                             # this turn is played: the watch is on the next
    spanish.turn.end_turn()
    # the Japanese (the first row) move first in the next turn, before the host: their seat is ended whenever it is up
    # until the host's turn starts - never taken for done on a WAITING read once the clock has moved, which comes
    # between the turn's change and their move coming up
    end = time.time() + 180
    while bot.turn_started == turn0:
        assert time.time() < end, "the host's next turn did not start"
        a = japanese.turn.attention()
        if a in (Attention.UNIT, Attention.END_OF_TURN):
            japanese.turn.end_turn()
            time.sleep(0.5)
        elif a is Attention.DECISION:
            d = japanese.decisions.pending()
            if d is not None and not d.options:
                japanese.decisions.decide(d)
        bot.step(spanish.turn.attention())
        time.sleep(0.05)
    assert bot.seen is not None
    stored, building = bot.seen
    assert stored < full.shields_stored or building != str(full.building), (full.shields_stored, bot.seen)
    return f"host turn start: {city.name} box {full.shields_stored} bought, {stored} ({building}) at the start"


def until(probe, timeout: float = 20):
    end = time.time() + timeout
    while time.time() < end:
        got = probe()
        if got:
            return got
        time.sleep(0.2)
    raise AssertionError("timed out")


def peace_at_war(spanish: Player, japanese: Player) -> str:
    """The Spanish ask the Japanese for a parley at war and offer peace at once - no cease-fire first."""
    import threading
    from strategist.negotiation import Move, marked, next_move
    from civ2bot.diplomacy import ParleyAction, ParleyButton
    from civ2bot.proposals import OfferKind
    from civ2bot.questions import AudienceRequest
    from civ2bot.world import Treaty
    result: list = []
    asker = threading.Thread(target=lambda: result.append(
        spanish.diplomacy.request_parley(spanish.rulebook.people_named("Japanese"))))
    asker.start()
    ask = until(lambda: (d := japanese.decisions.pending()) and d.topic == "PARLEYREQUEST" and d)
    q = ask.question
    assert isinstance(q, AudienceRequest), q
    japanese.decisions.decide(ask, option=q.grant)
    asker.join()
    talk = result[0]
    assert talk is not None, "the parley was not opened"
    war = frozenset({Treaty.CONTACT, Treaty.WAR})
    if talk.picked_action is not ParleyAction.OFFER_TREATY:
        talk = spanish.diplomacy.parley_choose(talk, ParleyAction.OFFER_TREATY)
    assert marked(talk, ParleyAction.OFFER_TREATY), talk
    talk = spanish.diplomacy.parley_press(talk, ParleyButton.CONTINUE)
    first = talk.picked_treaty
    move = next_move(talk, hostile=False, done=False, standing=war)
    assert move == Move("choose", Treaty.PEACE), (move, talk)
    talk = spanish.diplomacy.parley_choose(talk, Treaty.PEACE)
    assert marked(talk, Treaty.PEACE), talk
    assert next_move(talk, hostile=False, done=False, standing=war) == Move("press", ParleyButton.TRANSMIT), talk
    spanish.diplomacy.parley_press(talk, ParleyButton.TRANSMIT)
    offer = until(lambda: (t := japanese.diplomacy.parley()) and ParleyButton.ACCEPT.value in t.actions and t)
    assert offer.offer is not None and offer.offer.kind is OfferKind.TREATY and offer.offer.treaty is Treaty.PEACE, offer
    japanese.diplomacy.parley_press(offer, ParleyButton.DECLINE)         # the war stands for any test after this
    rejected = until(lambda: (d := spanish.decisions.pending()) and d.topic == "PARLEYNOTHANKS" and d)
    spanish.decisions.decide(rejected)
    time.sleep(1)
    for side in (spanish, japanese):                     # whoever holds the floor ends it; the other is told
        t = side.diplomacy.parley()
        if t is not None and ParleyButton.END.value in t.actions:
            side.diplomacy.parley_press(t, ParleyButton.END)
            break
    for side in (spanish, japanese):
        settle(side)
    return f"peace at war: the page marked {first.value if first else None} first; {offer.message!r} sent"


def cut_walk(spanish: Player) -> str:
    """A fighter's Go To from Toledo past the Japanese Bomber: the game stops it on the first tile beside the enemy
    with orders NONE, short of its target; the unit comes up again at once, and a Go To given again (as a bot's
    `on_unit` does from the unit's kept task) walks it on the same turn."""
    bot = BotBase(spanish, "host", BotTopic)
    w = spanish.world.survey(with_map=False, foreign=False)
    toledo = w.city("Toledo")
    assert toledo is not None
    fighter = next(u for u in w.units_at(toledo.position) if u.kind.name == "Fighter")
    turn = w.clock.turn
    first = bot.go_to_target(spanish.units.activate(fighter), PAST_THE_BOMBER, turn)
    assert first.end in (GoToEnd.TAKEN, GoToEnd.INTERRUPTED), first
    cut = spanish.world.survey(with_map=False, foreign=False).unit(fighter.id)
    assert cut is not None and cut.orders is UnitOrders.NONE, cut
    assert cut.position not in (fighter.position, PAST_THE_BOMBER), cut
    again = spanish.units.active()
    assert again is not None and again.unit.id == fighter.id, (again, cut)    # up again at once, not left behind
    second = bot.go_to_target(again, PAST_THE_BOMBER, turn)
    assert second.end in (GoToEnd.TAKEN, GoToEnd.INTERRUPTED), second
    on = spanish.world.survey(with_map=False, foreign=False)
    walked = on.unit(fighter.id)
    assert on.clock.turn == turn and walked is not None and walked.position != cut.position, (cut, walked)
    return f"cut walk: {fighter.kind} stopped at {cut.position} ({cut.orders.value}), on to {walked.position} the same turn"


def main() -> int:
    t0 = time.time()
    m = Match(players=2, slot=4)
    m.start(save=SAVE, fresh=True, civs=[SPANISH_ROW, JAPANESE_ROW])
    spanish, japanese = m.players()
    for p in (spanish, japanese):
        settle(p)
    assert spanish.rulebook.people(spanish.view.me().leader).plural == "Spanish"
    assert japanese.rulebook.people(japanese.view.me().leader).plural == "Japanese"
    results = []

    # 0. the host's next turn starts after the game has gone through its cities: the bought box delivered (first,
    # on the fixture as saved: after the strikes below the Japanese have questions of the war standing)
    results.append(host_turn_start(spanish, japanese))
    for p in (spanish, japanese):
        settle(p)

    w = spanish.world.survey(with_map=False)
    toledo = w.city("Toledo").position
    spy = next(u for u in w.units if u.kind.name == "Spy")
    diplomat = next(u for u in w.units if u.kind.name == "Diplomat")
    saboteur = next(u for u in w.units if u.kind.name == "Spy" and u.position == diplomat.position)
    missile = next(u for u in w.units_at(toledo) if u.kind.name == "Cruise Msl.")
    bomber = next(u for u in w.units_at(toledo) if u.kind.name == "Bomber")

    # 1. the spy buys the lone Phalanx beside Toledo: the Japanese hear it went over
    spanish.espionage.send(spy, PHALANX_BESIDE_TOLEDO, UnitMission.BRIBE, at_most=5000)
    settle(spanish)
    bribed = told(japanese, UnitBribed)
    assert bribed.kind.name == "Phalanx" and bribed.by.plural == "Spanish", bribed
    results.append(f"bribed: {bribed}")

    # 2. the diplomat looks inside Kyoto: the Japanese are told who looked
    report = spanish.espionage.investigate(diplomat, KYOTO)
    settle(spanish)
    looked = told(japanese, CityInvestigated)
    assert looked.by.plural == "Spanish" and looked.city.name == "Kyoto" == report.city.name, (looked, report.city)
    # the packet of another seat's investigation carries no people: the slot naming the actor is marked unknown
    # (dlgparams.c), and the people is read from the word alone - never a guess beyond it
    marks = {k: v for k, v in told_params[CityInvestigated].items() if k.startswith("PEOPLE")}
    assert marks.get("PEOPLE0") == "?", told_params[CityInvestigated]
    results.append(f"marked: {marks}")
    results.append(f"investigated: {looked}")

    # 2b. the spy beside Kyoto wrecks a building the investigation saw: the Japanese are told what was destroyed. The
    # packet names the actor (SABOTAGEONE's a6), the text does not: no slot shows a people, so none is marked
    target = next(b for b in report.buildings if b.name not in ("Palace", "City Walls"))
    wrecked = spanish.espionage.send(saboteur, KYOTO, Mission.SABOTAGE, want=target)
    settle(spanish)
    if not wrecked.destroyed and not wrecked.agent_survived:
        results.append(f"sabotage: the spy was caught (the game's draw) - 2b not checked this run: {wrecked}")
    else:
        assert wrecked.destroyed, wrecked
        lost = told(japanese, ImprovementSabotaged)
        assert lost.improvement == target, (lost, target)
        marks = {k: v for k, v in told_params[ImprovementSabotaged].items() if k.startswith("PEOPLE")}
        assert not marks, told_params[ImprovementSabotaged]
        results.append(f"sabotaged: {lost} {told_params[ImprovementSabotaged]}")

    # 3. the cruise missile strikes the Phalanx by Kyoto: both sides hear of a missile attack near Kyoto
    towns = {c.position for c in w.cities} | {k.position for k in w.known_cities}
    fly(spanish, missile.id, PHALANX_BY_KYOTO, avoid=towns)
    a = spanish.units.active()
    step = next(d for d in Direction if a.unit.position.step(d) == PHALANX_BY_KYOTO)
    r = spanish.units.commit(spanish.units.plan(a).move(step))
    assert r.events and not r.events[0].attacker_survived, r            # a missile is spent by its strike
    ours = told(spanish, MissileAttack)
    theirs = told(japanese, MissileAttack)
    assert ours.city.name == theirs.city.name == "Kyoto", (ours, theirs)
    results.append(f"missile: {theirs}")

    # 4. the bomber strikes Osaka, where a Japanese fighter stands: the Japanese are told it scrambled
    fly(spanish, bomber.id, OSAKA, avoid=towns)
    a = spanish.units.active()
    step = min(Direction, key=lambda d: a.unit.position.step(d).distance_to(OSAKA))
    r = spanish.units.commit(spanish.units.plan(a).move(step))
    assert r.events, r
    scrambled = told(japanese, FightersScrambled)
    assert scrambled.city.name == "Osaka", scrambled
    settle(spanish)
    results.append(f"scrambled: {scrambled}")

    # 5. at war, the Spanish offer the Japanese peace directly: the treaty page marks Cease Fire first, the Strategist
    # marks Peace Treaty, reads that it stands (a mark refused would leave Cease Fire on, and a Transmit send that),
    # and the Japanese are offered a peace treaty
    results.append(peace_at_war(spanish, japanese))

    # 6. a Go To cut short beside an enemy unit: the unit comes up again with orders NONE and walks on the same turn
    results.append(cut_walk(spanish))

    for line in results:
        print(line)
    print(f"[{time.time() - t0:5.1f} s] duel test OK")
    if "--keep" not in sys.argv:
        m.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
