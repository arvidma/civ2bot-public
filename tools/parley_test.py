#!/usr/bin/env python3
"""Negotiation between two human players (~60 s). Requires a saved network game where two humans are in contact:
resources/civ2mpg/MULTIPLAYER.NET (Romans and Aztecs). If the file is missing the test is skipped.

  tools/parley_test.py [--keep] [--coverage]      --coverage: record what it exercised (tools/coverage.py)
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "python" / p) for p in ("civ2bot", "strategist")]   # the projects it imports
if "--coverage" in sys.argv:                     # before the library is imported: it starts recording as it loads
    os.environ["CIV2BOT_COVERAGE"] = str(ROOT / "arena/coverage/parley-test")

from civ2bot.diplomacy import Attitude               # noqa: E402
from civ2bot.match import Match                      # noqa: E402
from civ2bot.plans import PlanRejected               # noqa: E402
from civ2bot.proposals import OfferKind              # noqa: E402
from civ2bot.turn import Attention                   # noqa: E402
from strategist.negotiation import Move, marked, next_move   # noqa: E402
from civ2bot.diplomacy import ParleyAction, ParleyButton   # noqa: E402
from civ2bot.world import Treaty                     # noqa: E402

from civ2bot.dev.host import game_file   # noqa: E402  (the game's files come in any case)
SAVE = game_file(ROOT / "resources/civ2mpg", "MULTIPLAYER.NET")


def settle(p, quiet: float = 2.5, limit: float = 40):
    """Answers every message the game shows until the screen has been still for `quiet` seconds. The turn's opening
    messages arrive in their own time, and a gap between two of them is not the end of them."""
    end, calm = time.time() + limit, time.time() + quiet
    while time.time() < min(end, calm):
        d = p.dialog()
        if d is not None and not d.options:
            p.answer(button=d.buttons[0] if d.buttons else "OK")
            calm = time.time() + quiet
        time.sleep(0.2)


def until(probe, timeout: float = 20):
    end = time.time() + timeout
    while time.time() < end:
        found = probe()
        if found:
            return found
        time.sleep(0.1)
    raise TimeoutError("timed out waiting for the condition")


def main() -> int:
    if not SAVE.is_file():
        print(f"skipped: {SAVE.name} is missing")
        return 0
    t0 = time.time()
    m = Match(players=2, slot=3)
    m.start(save=SAVE.name, fresh=True)
    romans, aztecs = m.players()
    for p in (romans, aztecs):
        settle(p)                                        # acknowledge the turn-start messages, to the last one
    relation = romans.diplomacy.foreign_minister().relation(romans.rulebook.people_named("Aztecs"))
    assert relation is not None and relation.treaty is Treaty.ALLIANCE, relation
    time.sleep(0.5)

    # 1. The Aztecs say no
    import threading
    result: list = []
    asker = threading.Thread(target=lambda: result.append(romans_request(romans)))
    asker.start()
    ask = until(lambda: (d := aztecs.decisions.pending()) and d.topic == "PARLEYREQUEST" and d)
    assert "audience" in ask.message and ask.options == ('"Go away"', '"Granted"'), ask
    assert ask.speaker == aztecs.rulebook.people_named("Romans"), ask.title                # whom the Strategist would grant or refuse
    from civ2bot.questions import AudienceRequest
    q = ask.question
    assert isinstance(q, AudienceRequest) and q.people is aztecs.rulebook.people_named("Romans"), q
    aztecs.decisions.decide(ask, option=q.refuse)
    asker.join()
    assert result == [None], result

    # 2. The Aztecs grant it; the Romans build an offer, the Aztecs decline, the Romans end the talks
    result.clear()
    asker = threading.Thread(target=lambda: result.append(romans_request(romans)))
    asker.start()
    ask = until(lambda: (d := aztecs.decisions.pending()) and d.topic == "PARLEYREQUEST" and d)
    aztecs.decisions.decide(ask, option='"Granted"')
    asker.join()
    talk = result[0]
    assert talk is not None and talk.counterpart is romans.rulebook.people_named("Aztecs") and ParleyAction.OFFER_TREATY.value in talk.choices, talk
    assert until(lambda: aztecs.turn.attention() is Attention.PARLEY)
    theirs = aztecs.diplomacy.parley()
    assert theirs.counterpart is aztecs.rulebook.people_named("Romans") and any("Waiting" in s for s in theirs.status), theirs

    # The Strategist's negotiation (negotiation.py) reads the same windows: holding the floor it would mark Offer
    # Treaty (the game's own preselection), press Continue and transmit; the Aztecs, waiting, would do nothing
    first = Move("press", ParleyButton.CONTINUE) if talk.picked_action is ParleyAction.OFFER_TREATY \
        else Move("choose", ParleyAction.OFFER_TREATY)
    assert next_move(talk, hostile=False, done=False) == first, talk
    assert next_move(theirs, hostile=False, done=False) is None, theirs
    talk = romans.diplomacy.parley_choose(talk, ParleyAction.OFFER_GIFT)
    assert talk.selected == "Offer Gift", talk
    talk = romans.diplomacy.parley_choose(talk, ParleyAction.OFFER_TREATY)
    assert next_move(talk, hostile=False, done=False) == Move("press", ParleyButton.CONTINUE), talk
    talk = romans.diplomacy.parley_press(talk, ParleyButton.CONTINUE)
    assert "Transmit Offer" in talk.actions and "Peace Treaty" in talk.choices, talk
    # the highest treaty it would sign is marked, not the one the page marks first; a mark the page refuses leaves
    # the earlier one on, which a Transmit would send - read back after the mark (negotiation.marked)
    first_marked = talk.picked_treaty
    assert next_move(talk, hostile=False, done=False) == Move("choose", Treaty.PEACE), talk
    asked = romans.diplomacy.parley_choose(talk, Treaty.PEACE)
    if marked(asked, Treaty.PEACE):
        assert next_move(asked, hostile=False, done=False) == Move("press", ParleyButton.TRANSMIT), asked
    else:
        assert asked.picked_treaty is first_marked, (first_marked, asked)
    print(f"the treaty page: {first_marked} marked first, {asked.picked_treaty} stands after Peace Treaty is marked")
    talk = romans.diplomacy.parley_choose(asked, Treaty.CEASE_FIRE)
    assert marked(talk, Treaty.CEASE_FIRE), talk
    talk = romans.diplomacy.parley_press(talk, ParleyButton.TRANSMIT)
    # our offer sent, the page waits on their answer without naming them ("Our offer has been transmitted. We await
    # a reply."): the Strategist, its offer made this turn, waits - it does not end the negotiation
    print(f"after Transmit: status {talk.status!r}, message {talk.message!r}")
    assert talk.waiting and next_move(talk, hostile=False, done=True) is None, talk
    offer = until(lambda: (t := aztecs.diplomacy.parley()) and "Accept Offer" in t.actions and t)
    assert offer.message and offer.offer.kind is OfferKind.TREATY and offer.offer.treaty is Treaty.CEASE_FIRE, offer
    assert next_move(offer, hostile=False, done=False) == Move("press", ParleyButton.ACCEPT), offer
    assert next_move(offer, hostile=True, done=False) == Move("press", ParleyButton.DECLINE), offer
    aztecs.diplomacy.parley_press(offer, ParleyButton.DECLINE)
    rejected = until(lambda: (d := romans.decisions.pending()) and d.topic == "PARLEYNOTHANKS" and d)
    romans.decisions.decide(rejected)
    time.sleep(1)
    talk = romans.diplomacy.parley()
    assert talk is not None and "Offer Treaty" in talk.choices, talk          # back on the first page
    # A gift of money: the amount field
    talk = romans.diplomacy.parley_choose(talk, ParleyAction.OFFER_GIFT)
    talk = romans.diplomacy.parley_press(talk, ParleyButton.CONTINUE)
    talk = romans.diplomacy.parley_choose(talk, "Offer Money")
    assert talk.amount is not None, talk
    talk = romans.diplomacy.parley_amount(talk, 25)
    assert talk.amount == 25 and "Transmit Offer" in talk.actions, talk
    gold_before = aztecs.realm.inspect().gold
    talk = romans.diplomacy.parley_press(talk, ParleyButton.TRANSMIT)
    gift = until(lambda: (t := aztecs.diplomacy.parley()) and "Accept Offer" in t.actions and t)
    assert gift.offer.kind is OfferKind.GIFT and gift.offer.gives.gold == 25 and gift.offer.wants.is_empty, gift
    aztecs.diplomacy.parley_press(gift, ParleyButton.ACCEPT)
    accepted = until(lambda: (d := romans.decisions.pending()) and d)
    print(f"the gift: {gift.message!r} → {accepted.topic}: {accepted.message}")
    romans.decisions.decide(accepted)
    time.sleep(1)
    assert aztecs.realm.inspect().gold == gold_before + 25, (gold_before, aztecs.realm.inspect().gold)
    # 3. An accepted gift hands the floor over: it is now the Aztecs who build, and they offer knowledge
    theirs = until(lambda: (t := aztecs.diplomacy.parley()) and "Offer Gift" in t.choices and t)
    theirs = aztecs.diplomacy.parley_choose(theirs, ParleyAction.OFFER_GIFT)
    theirs = aztecs.diplomacy.parley_press(theirs, ParleyButton.CONTINUE)
    theirs = aztecs.diplomacy.parley_choose(theirs, "Offer Knowledge")
    assert [c.heading for c in theirs.columns] == ["Pick a gift to offer:"], theirs.columns
    assert theirs.lists and theirs.lists[0].heading == "Pick Advance(s)" and theirs.lists[0].rows, theirs.lists
    advance = theirs.lists[0].rows[0]
    theirs = aztecs.diplomacy.parley_say(theirs, "A gift for our friends.")   # a line first: sending clears the ticks
    assert theirs.log.endswith("A gift for our friends."), theirs.log
    theirs = aztecs.diplomacy.parley_pick(theirs, advance)
    aztecs.diplomacy.parley_press(theirs, ParleyButton.TRANSMIT)
    knowledge = until(lambda: (t := romans.diplomacy.parley()) and "Accept Offer" in t.actions and t)
    assert advance in knowledge.message and "A gift for our friends." in knowledge.log, knowledge

    # 4. The Romans answer by taking over the building themselves - on the page the offer was made on - and barter
    romans.diplomacy.parley_press(knowledge, ParleyButton.COUNTER)
    told = until(lambda: (d := aztecs.decisions.pending()) and d.topic == "PARLEYCOUNTEROFFER" and d)
    assert "counter proposal" in told.message, told
    aztecs.decisions.decide(told)
    talk = until(lambda: (t := romans.diplomacy.parley()) and "Offer Knowledge" in t.choices and t)
    assert until(lambda: (t := aztecs.diplomacy.parley()) and any("Waiting" in s for s in t.status))
    talk = romans.diplomacy.parley_press(talk, ParleyButton.NEVER_MIND)           # back to the list of actions
    talk = until(lambda: (t := romans.diplomacy.parley()) and "Barter" in t.choices and t)
    talk = romans.diplomacy.parley_choose(talk, ParleyAction.BARTER)
    talk = romans.diplomacy.parley_press(talk, ParleyButton.CONTINUE)
    assert [c.heading for c in talk.columns] == ["Offer:", "In Exchange For:"], talk.columns
    try:
        talk.column_of("Money")
        raise AssertionError("an ambiguous word was accepted without a column")
    except PlanRejected:
        pass
    talk = romans.diplomacy.parley_choose(talk, "Money", column=0)
    talk = romans.diplomacy.parley_choose(talk, "Knowledge", column=1)
    talk = romans.diplomacy.parley_press(talk, ParleyButton.CONTINUE)
    assert talk.amount == 0 and any(l.heading == "Pick Advance(s)" for l in talk.lists), talk
    talk = romans.diplomacy.parley_press(talk, ParleyButton.NEVER_MIND)
    time.sleep(1)

    talk = until(lambda: (t := romans.diplomacy.parley()) and "Continue" in t.actions and t)
    assert romans.diplomacy.parley_press(talk, ParleyButton.END) is None
    ended = until(lambda: (d := aztecs.decisions.pending()) and d.topic == "PARLEYCANCEL" and d)
    aztecs.decisions.decide(ended)
    time.sleep(1)
    assert aztecs.diplomacy.parley() is None and romans.diplomacy.parley() is None
    # 5. Our own attitude towards a power: the Foreign Minister's Set Attitude (network games only)
    was = romans.diplomacy.attitude_towards(romans.rulebook.people_named("Aztecs"))
    assert was is not None, "the attitude dialog showed nothing marked"
    assert romans.diplomacy.set_attitude(romans.rulebook.people_named("Aztecs"), Attitude.ICY) is Attitude.ICY
    assert romans.diplomacy.attitude_towards(romans.rulebook.people_named("Aztecs")) is Attitude.ICY
    romans.diplomacy.set_attitude(romans.rulebook.people_named("Aztecs"), was)
    # 6. Two requests crossing: the Aztecs ask first, and the Romans, asking the Aztecs themselves, grant theirs
    result.clear()
    asker = threading.Thread(target=lambda: result.append(aztecs.diplomacy.request_parley(aztecs.rulebook.people_named("Romans"))))
    asker.start()
    until(lambda: (d := romans.decisions.pending()) and d.topic == "PARLEYREQUEST" and d)
    crossed = romans.diplomacy.request_parley(romans.rulebook.people_named("Aztecs"))
    asker.join()
    assert crossed is not None and crossed.counterpart is romans.rulebook.people_named("Aztecs") and result and result[0] is not None, (crossed, result)
    time.sleep(1)
    for side in (aztecs, romans):                        # whoever holds the floor ends it; the other is told
        talk = side.diplomacy.parley()
        if talk is not None and ParleyButton.END.value in talk.actions:
            side.diplomacy.parley_press(talk, ParleyButton.END)
            break
    until(lambda: (d := (romans.decisions.pending() or aztecs.decisions.pending())) and d.topic == "PARLEYCANCEL" and d)
    for side in (romans, aztecs):
        d = side.decisions.pending()
        if d is not None and d.topic == "PARLEYCANCEL":
            side.decisions.decide(d)
    print(f"the offer the Aztecs saw: {offer.message!r}")
    print(f"our attitude towards the Aztecs: {was.value}")
    print(f"[{time.time() - t0:5.1f} s] negotiation test OK")
    if "--keep" not in sys.argv:
        m.stop()
    return 0


def romans_request(romans):
    return romans.diplomacy.request_parley(romans.rulebook.people_named("Aztecs"))


if __name__ == "__main__":
    sys.exit(main())
