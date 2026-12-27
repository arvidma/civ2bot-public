"""The campaigns' common format (campaigns.py) and the last resort as a campaign (bot: BERSERK records)."""
from __future__ import annotations

import math
import os
import unittest
from collections import Counter
from dataclasses import replace
from unittest import mock

from strategist import air, berserk, campaign, campaigns, ledger, operation, operations
from strategist import bot as bot_module
from strategist.campaigns import Event, Kind, Phase, Reckoning
from strategist.knowledge import Role
from strategist.operations import Assignment, Task, TaskKind
from civ2bot.rulebook import People
from civ2bot.world import Direction, ForeignPower, KnownCity, Position, Treaty
from civ2bot.dev.rules_fixture import U
from tests import test_strategist as fixtures
from tests.test_strategist import KNOWLEDGE, VIKINGS, belief, last_resort, unit, world

TRONDHEIM = Position(26, 20)


def op(target: Position = TRONDHEIM, city: str = "Trondheim", stage: campaign.Stage = campaign.Stage.MARCH,
       started: int = 90) -> campaign.Campaign:
    return campaign.Campaign(city, target, 3, Position(20, 20), Position(target.x - 1, target.y), 4, stage, started,
                             95, value=1000.0)


def record(cid: int = 1, target: Position = TRONDHEIM, name: str = "Trondheim", phase: Phase = Phase.CLOSE,
           r: Reckoning | None = None) -> campaigns.Campaign:
    return campaigns.Campaign(cid, campaigns.Goal(Kind.CONQUEST, 3), campaigns.Target(target, name, 90), phase, 90, 90,
                              reckoning=r)


class FormatTest(unittest.TestCase):
    def test_the_reckoning_values_continuing_by_the_future_terms(self) -> None:
        r = Reckoning(worth=1000.0, odds=0.5, to_complete=100.0, to_drop=40.0, strike_in=0)
        self.assertAlmostEqual(r.ev, 400.0)
        self.assertAlmostEqual(r.stake, 500.0)
        later = replace(r, strike_in=10)
        self.assertLess(later.ev, r.ev)                                    # time is money

    def test_the_doctrines_differ_in_thresholds_not_in_facts(self) -> None:
        berserk_d, conquest = campaigns.DOCTRINES[Kind.BERSERK], campaigns.DOCTRINES[Kind.CONQUEST]
        thin = Reckoning(worth=100000.0, odds=0.34, to_complete=1e9, to_drop=0.0, strike_in=5)
        self.assertTrue(berserk_d.begins(thin))                           # a third of a chance: begun, whatever it costs
        self.assertFalse(conquest.begins(thin))                           # a conquest weighs what it costs
        self.assertFalse(berserk_d.begins(replace(thin, odds=0.02)))
        self.assertTrue(berserk_d.keeps(replace(thin, odds=0.01)))        # stops for nothing but the loss of every chance
        self.assertFalse(berserk_d.keeps(replace(thin, odds=0.0)))
        self.assertFalse(berserk_d.war_weighed)
        self.assertEqual(berserk_d.saturation, berserk.SATURATION_ODDS)
        # kept while continuing is worth more than dropping loses: a sunk walk is no reason, what dropping wastes is
        dear = Reckoning(worth=100.0, odds=0.5, to_complete=80.0, to_drop=50.0, strike_in=0)
        self.assertLess(dear.ev, 0.0)
        self.assertTrue(conquest.keeps(dear))
        self.assertFalse(conquest.keeps(replace(dear, to_drop=0.0)))
        self.assertEqual(set(campaigns.DOCTRINES), set(Kind))
        self.assertIn(Kind.DEFENCE, campaigns.DOCTRINES)

    def test_a_refinement_keeps_the_id_and_carries_its_account(self) -> None:
        before = record(r=Reckoning(1000.0, 0.6, 50.0, 20.0, 8))
        after = replace(before, target=campaigns.Target(Position(22, 22), "Bergen", 100),
                        reckoning=Reckoning(900.0, 0.8, 40.0, 20.0, 3))
        out = campaigns.changes(before, after, 100)
        self.assertEqual([c.event for c in out], [Event.REFINED])
        account = out[0].account
        self.assertEqual(account["from_target"], TRONDHEIM)
        self.assertEqual(account["to_name"], "Bergen")
        self.assertEqual(account["strike_in"], 8)                          # the reckoning it was decided on
        self.assertEqual(account["expect_strike_by"], 103)                 # ... and the strike it expects: scored later
        self.assertEqual(account["force"], 0)                              # none in its strike: odds 0 says nothing (pass 372)
        self.assertEqual(out[0].campaign.id, before.id)

    def test_events_begun_phase_and_endings(self) -> None:
        first = record(phase=Phase.GATHER)
        self.assertEqual([c.event for c in campaigns.changes(None, first, 90)], [Event.BEGUN])
        moved = replace(first, phase=Phase.CLOSE)
        self.assertEqual([c.event for c in campaigns.changes(first, moved, 91)], [Event.PHASE])
        self.assertEqual(campaigns.changes(moved, moved, 92), [])
        self.assertIs(campaigns.ended(moved, campaigns.Ending.TAKEN, 99).event, Event.DONE)
        dropped = campaigns.ended(moved, campaigns.Ending.DROPPED, 99, "worth less than its war")
        self.assertIs(dropped.event, Event.DROPPED)
        self.assertEqual(dropped.account["age"], 9)
        self.assertEqual(dropped.account["why"], "worth less than its war")

    def test_the_old_stages_read_as_phases(self) -> None:
        self.assertIs(campaigns.phase_of(op(stage=campaign.Stage.GATHER), 0), Phase.PREPARE)
        self.assertIs(campaigns.phase_of(op(stage=campaign.Stage.GATHER), 3), Phase.GATHER)
        self.assertIs(campaigns.phase_of(op(), 3), Phase.CLOSE)
        self.assertIs(campaigns.phase_of(op(), 3, sure=False), Phase.STAND)
        self.assertIs(campaigns.phase_of(replace(op(), overseas=True), 3), Phase.TRANSIT)
        self.assertIs(campaigns.phase_of(op(stage=campaign.Stage.ASSAULT), 3), Phase.STRIKE)

    def test_the_line_says_the_reckoning_force_and_treaty(self) -> None:
        c = replace(record(r=Reckoning(100000.0, 0.41, 1200.0, 900.0, 6, deadline=31, force=24, wanted=29)),
                    goal=campaigns.Goal(Kind.BERSERK, 3, people=VIKINGS),
                    units=(campaigns.Tagged(1, Role.ATTACKER), campaigns.Tagged(2, Role.DEFENDER)),
                    treaty="held: the strike in 6")
        text = campaigns.line(c)
        for part in ("CAMPAIGN #1 berserk Trondheim", "P 0.41", "strike in 6/31 with 24 (wanted 29)",
                     "1 attackers, 1 others", "treaty held"):
            self.assertIn(part, text)
        self.assertEqual(campaigns.fields_of(c)["odds"], 0.41)
        self.assertEqual(campaigns.next_id({4: c}, 2), 5)
        self.assertEqual(campaigns.next_id({}, 7), 7)

    def test_the_line_says_the_tagged_force_lost_since_by_unit_id(self) -> None:
        # LS: b1074 s1 Zimbabwe - a stalled campaign's stacks killed turn after turn; the losses read by unit id
        c = replace(record(r=Reckoning(10000.0, 0.0, -140.0, 2129.0, 0, force=7, wanted=24)),
                    units=(campaigns.Tagged(1, Role.ATTACKER), campaigns.Tagged(2, Role.ATTACKER)))
        lost = campaigns.lost_since(frozenset({1, 2, 3, 4}), frozenset({1, 2, 9}))
        self.assertEqual(lost, 2)
        self.assertIn("(2 lost since the last line)", campaigns.line(c, lost))
        self.assertNotIn("lost since", campaigns.line(c))
        self.assertEqual(campaigns.fields_of(c, lost)["tagged_lost"], 2)
        self.assertEqual(campaigns.fields_of(c)["tagged_lost"], 0)


class AdapterTest(unittest.TestCase):
    """S0: the old slot's campaign read into a record each turn, no behaviour of its own."""

    def bot(self):  # type: ignore[no-untyped-def]
        return fixtures.WarCostTest().bot(set())

    def test_the_slot_is_read_into_one_record_refined_and_ended(self) -> None:
        bot = self.bot()
        bot.campaign = op()
        bot.assignments = {1: Assignment(1, U("Legion"), Task(TaskKind.ATTACK, Position(25, 20), TRONDHEIM, 0, TRONDHEIM),
                                         1.0, 95, Position(20, 20))}
        with mock.patch.object(bot.log, "important") as important, mock.patch.object(bot.log, "info") as info:
            bot.review_campaigns()
            (rec,) = bot.campaigns.values()
            self.assertIs(rec.goal.kind, Kind.SNEAK)                       # at peace with the Vikings
            self.assertEqual(rec.unit_ids, frozenset({1}))
            self.assertIn("BEGUN", important.call_args.args[1])
            self.assertTrue(any("CAMPAIGN #" in c.args[1] for c in info.call_args_list))
            # turned onto another city of the same plan: a refinement, the id kept
            bot.campaign = replace(op(Position(20, 26), "Boston"))
            bot.review_campaigns()
            (again,) = bot.campaigns.values()
            self.assertEqual(again.id, rec.id)
            self.assertTrue(any("REFINED" in c.args[1] for c in important.call_args_list))
            # the slot emptied: the record ends - dropped, the target still theirs
            boston = Position(20, 26)
            bot.assignments = {1: Assignment(1, U("Legion"), Task(TaskKind.ATTACK, Position(25, 20), boston, 0, boston),
                                             1.0, 95, Position(20, 20))}
            bot.review_campaigns()
            bot.campaign = None
            bot.review_campaigns()
            self.assertEqual(bot.campaigns, {})
            self.assertIn("DROPPED", important.call_args.args[1])
            # the ledger's measures on the ending (ledger.py), and its attackers followed
            fields = important.call_args.kwargs
            self.assertEqual(fields["a_outcome"], "nothing")
            self.assertEqual(fields["a_first_name"], "Trondheim")
            self.assertEqual(fields["a_attackers"], 1)
            (w,) = bot.drop_watches
            self.assertEqual(w.units, (1,))
            bot.watch_drops()                                              # the drop's own turn: not read yet
            self.assertEqual(len(bot.drop_watches), 1)
            bot.belief = replace(bot.belief, turn=bot.belief.turn + ledger.WATCH_TURNS)
            bot.watch_drops()                       # still sent on the city no campaign holds now: "other"
            self.assertEqual(bot.drop_watches, [])
            self.assertEqual(important.call_args.kwargs["fate_other"], 1)

    def test_an_old_memory_of_the_last_resort_is_read_into_a_record(self) -> None:
        bot = self.bot()
        bot.campaign = op()
        bot.__dict__.update(berserk_people=VIKINGS, berserk_basis=berserk.CapitalBy.EMBASSY, berserk_worth=4000.0,
                            berserk_arrival=1990, berserk_reading=None)
        bot._migrate_campaigns()
        b = bot.last_resort
        assert b is not None and b.target is not None
        self.assertIs(b.goal.kind, Kind.BERSERK)
        self.assertEqual(bot.berserk_people, VIKINGS)
        self.assertEqual(bot.berserk_arrival, 1990)
        self.assertEqual(bot.berserk_worth, 4000.0)
        self.assertIs(b.target.basis, berserk.CapitalBy.EMBASSY)
        self.assertNotIn("berserk_people", bot.__dict__)


class LastResortTest(unittest.TestCase):
    """S1: the last resort lives in the campaigns, with one estimate of its force and timing."""

    def test_a_war_is_shared_and_paid_by_the_chance_the_treaty_holds(self) -> None:
        """H25, b541 t357: five campaigns on the Mongols paid 2908 each against a word of 0.56."""
        self.assertAlmostEqual(campaign.war_share(2908.0, 1.0, 0), 2908.0)
        self.assertAlmostEqual(campaign.war_share(2908.0, 0.56, 4), 2908.0 * 0.56 / 5)
        self.assertEqual(campaign.war_share(2908.0, 0.0, 0), 0.0)

    def test_under_bloodlusts_clock_a_war_is_paid_by_every_city_it_is_for(self) -> None:
        """H34, b576 t512: New Dublin worth 686 against a war of 15969 paid by that one city; the victory needs all
        the people's cities, so by the clock they share the war - none of it without the clock."""
        self.assertEqual(campaign.victory_sharers(0.0, 80), 0.0)
        self.assertEqual(campaign.victory_sharers(1.0, 1), 0.0)
        self.assertAlmostEqual(campaign.victory_sharers(0.5, 81), 40.0)
        self.assertAlmostEqual(campaign.war_share(15969.0, 1.0, campaign.victory_sharers(1.0, 80)), 15969.0 / 80)

    def test_a_drop_costs_a_begin_again_until_something_changes(self) -> None:
        """H25: a cost that adds up with the drops and fades, gone when more attackers stand or the treaty changes."""
        one = campaign.drop_noted(None, 100, 200.0, 8, False)
        two = campaign.drop_noted(one, 103, 200.0, 8, False)
        self.assertEqual(two.times, 2)
        self.assertAlmostEqual(campaign.begin_again_toll(one, 100, 8, False), 100.0)
        self.assertAlmostEqual(campaign.begin_again_toll(two, 103, 8, False), 200.0)
        self.assertLess(campaign.begin_again_toll(one, 110, 8, False), 50.0)
        self.assertEqual(campaign.begin_again_toll(one, 101, 10, False), 0.0)    # the force has grown
        self.assertGreater(campaign.begin_again_toll(one, 101, 9, False), 0.0)   # ... by one: not yet
        self.assertEqual(campaign.begin_again_toll(one, 101, 8, True), 0.0)      # the treaty has changed

    def test_the_toll_for_a_drop_weighs_on_a_begin_after_every_cap(self) -> None:
        """A begin that its worth still carries goes ahead; one the toll outweighs does not - under the prospect's cap
        too - and a cost it stays: the same city begun where no toll is asked."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        babylon = KnownCity("Babylon", Position(32, 20), 2, 4)
        at_war = fixtures.ForeignPower(2, People(2, "Babylonians", "Babylonian", ""), frozenset({Treaty.WAR}), None)
        b = belief(world(cities=[rome], powers=[at_war], turn=50, known=[babylon]))
        arms = campaign.Arms(4.0, {2: 1.0})
        c = campaign.plan(b, arms=arms)
        assert c is not None
        small = operation.Timing(1, 44.0, 0.0, 0, 17)
        given = lambda _: small  # noqa: E731
        kept = campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given)
        assert kept is not None
        self.assertAlmostEqual(kept.value, 44.0)
        tolled = campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given,
                                     again={c.target: 10.0})
        assert tolled is not None
        self.assertAlmostEqual(tolled.value, 34.0)
        self.assertIsNone(campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given,
                                              again={c.target: 100.0}))
        # a night out held enough is charged as the toll is - kept where its worth still carries it
        nightly = campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given, night=10.0)
        assert nightly is not None
        self.assertAlmostEqual(nightly.value, 34.0)
        self.assertIsNone(campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given, night=100.0))

    def test_a_city_that_changed_hands_is_a_campaign_on_its_new_owner(self) -> None:
        """b130 s1 #6 on Bokhara kept the Mongols as its owner after the Spanish took the city: every strike was
        cancelled at the Spanish treaty for a campaign on nobody. Reconsidered, it is the new owner's, begun anew."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        babylon = KnownCity("Babylon", Position(32, 20), 2, 4)
        at_war = fixtures.ForeignPower(2, People(2, "Babylonians", "Babylonian", ""), frozenset({Treaty.WAR}), None)
        b = belief(world(cities=[rome], powers=[at_war], turn=50, known=[babylon]))
        arms = campaign.Arms(4.0, {2: 1.0})
        c = campaign.plan(b, arms=arms)
        assert c is not None
        given = lambda _: operation.Timing(1, 44.0, 0.0, 0, 17)  # noqa: E731
        kept = campaign.reconsider(c, b, frozenset(), arms=arms, margin=0.0, prospect=given)
        assert kept is not None
        self.assertEqual((kept.owner, kept.started_turn), (2, c.started_turn))
        taken = KnownCity("Babylon", Position(32, 20), 3, 4)
        persians = fixtures.ForeignPower(3, People(3, "Persians", "Persian", ""), frozenset({Treaty.WAR}), None)
        later = belief(world(cities=[rome], powers=[at_war, persians], turn=60, known=[taken]))
        turned = campaign.reconsider(c, later, frozenset(), arms=arms, margin=0.0, prospect=given)
        assert turned is not None
        self.assertEqual((turned.owner, turned.started_turn), (3, 60))

    def test_war_bills_share_the_war_by_their_word(self) -> None:
        bot = self.bot()
        bot.campaign = None
        civ = next(iter(bot.war_costs()))
        whole = bot.war_costs()[civ]
        self.assertGreater(whole, 0.0)
        people = next(p.people for p in bot.belief.world.powers if p.civ == civ)
        word = bot.reputations.of(people).reliability(bot.belief.turn)
        held = word if bot.belief.under_treaty(civ) else 1.0
        self.assertAlmostEqual(bot.war_bills()[civ], whole * held)
        bot.campaign = replace(op(), owner=civ)
        self.assertAlmostEqual(bot.war_bills()[civ], whole * held / 2)
        self.assertAlmostEqual(bot.war_bills(leaving=bot.campaign.target)[civ], whole * held)
        self.assertAlmostEqual(bot.war_bills(bot.campaign.target)[civ], whole * held)

    def test_h67_under_bloodlust_the_senate_and_the_pauses_are_priced_by_the_conquest(self) -> None:
        """H67: under bloodlust the conquest is the only win - each rival city carries its victory share from the start
        (CONQUEST_FLOOR under the clock), a senate's government costs the conquest it forecloses at war or at peace,
        and a pause costs the victory it puts off; a game without bloodlust is untouched."""
        self.assertEqual(campaign.conquest_urgency(campaign.VICTORY_CLOCK_LEFT + 100), campaign.CONQUEST_FLOOR)
        self.assertEqual(campaign.conquest_urgency(campaign.VICTORY_CLOCK_LEFT - campaign.VICTORY_CLOCK_TURNS), 1.0)
        a, b2 = Position(10, 10), Position(12, 10)
        shares = {a: 400.0, b2: 400.0}
        self.assertAlmostEqual(campaign.senate_forgoes(shares, [], 20), 20.0)            # one city's, at peace
        self.assertAlmostEqual(campaign.senate_forgoes(shares, [a, b2], 20), 40.0)       # the running campaigns'
        self.assertEqual(campaign.senate_forgoes({}, [a], 20), 0.0)
        self.assertAlmostEqual(campaign.pause_postpones(shares, [a, b2]), 800.0 * campaign.PAUSE_POSTPONES)
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}                                                           # none running
        with mock.patch.object(bot, "_bloodlust", return_value=False):
            bot.victory_read = (-1, 0.0)
            self.assertEqual(bot.senate_war(0.0, False), (0.0, False))
        with mock.patch.object(bot, "_bloodlust", return_value=True):
            bot.victory_read = (-1, 0.0)
            self.assertGreaterEqual(bot.victory_urgency(), campaign.CONQUEST_FLOOR)
            found = bot.victory_shares()
            self.assertTrue(found)
            war, breaking = bot.senate_war(0.0, False)
            weight = bot.victory_weight()                                              # (e): on the realm's scale
            self.assertAlmostEqual(war, max(found.values()) / 20 / weight)             # at peace: one city's share
            self.assertTrue(any(bot.belief.under_treaty(p.civ) for p in bot.belief.world.powers))
            self.assertFalse(breaking)                                                 # H141: no campaign on them
            self.assertEqual(bot.senate_war(1e9, True), (1e9 / weight, True))           # a larger war stands
        bot.victory_read = (-1, 0.0)

    def test_h75_the_conquest_share_by_the_difficulty_our_strength_and_the_race(self) -> None:
        """H75: outside bloodlust a conquest victory is a share of the game's worth at Chieftain and Warlord, at Prince
        only for a realm well ahead of the largest rival known, never above; none for a realm still founding its base,
        and less the chance our ship lands first (the race ends the game before the last city falls)."""
        base = campaign.CONQUEST_BASE
        self.assertEqual(campaign.conquest_share(campaign.WARLORD_LEVEL, base, 20, 0.0), campaign.CONQUEST_SHARE_WARLORD)
        self.assertEqual(campaign.conquest_share(0, base, 20, 0.0), campaign.CONQUEST_SHARE_WARLORD)     # Chieftain
        self.assertEqual(campaign.conquest_share(campaign.WARLORD_LEVEL, base - 1, 1, 0.0), 0.0)         # no gamble
        self.assertAlmostEqual(campaign.conquest_share(campaign.WARLORD_LEVEL, base, 1, 0.75),
                               campaign.CONQUEST_SHARE_WARLORD * 0.25)                                   # the race's
        self.assertEqual(campaign.conquest_share(campaign.WARLORD_LEVEL, base, 1, 1.0), 0.0)
        prince = campaign.PRINCE_LEVEL
        self.assertEqual(campaign.conquest_share(prince, 15, 10, 0.0), 0.0)                    # 1.5x: not yet
        self.assertAlmostEqual(campaign.conquest_share(prince, 45, 20, 0.0), campaign.CONQUEST_SHARE_PRINCE * 0.5)
        self.assertEqual(campaign.conquest_share(prince, 30, 10, 0.0), campaign.CONQUEST_SHARE_PRINCE)  # 3x: in full
        self.assertEqual(campaign.conquest_share(prince, 90, 1, 0.0), campaign.CONQUEST_SHARE_PRINCE)
        self.assertEqual(campaign.conquest_share(prince + 1, 90, 1, 0.0), 0.0)                 # King: the race alone

    def test_h93_victory_paths_by_chance_and_turns_with_no_level(self) -> None:
        """H93 (LJ, the user: space or conquest is an open question at every level): a realm well ahead of the largest
        rival with few cities left to take leans to conquest, an even one to the race; a race nearly won leaves the
        conquest little; no early gamble; a path past the game's end has its chance cut."""
        base = campaign.CONQUEST_BASE
        self.assertEqual(campaign.victory_paths(base - 1, 1, 3, 150, 370, None, None).conquest_share, 0.0)  # no gamble
        strong = campaign.victory_paths(30, 10, 20, 150, 370, None, None)
        self.assertEqual(strong.conquest_chance, 1.0)
        self.assertAlmostEqual(strong.conquest_turns, 20 * campaign.PATHS_TURNS_A_CITY * base / 30)
        self.assertEqual(strong.space_chance, campaign.SPACE_PRIOR_CHANCE)
        self.assertGreater(strong.conquest_share, 0.8 * campaign.PATHS_SHARE)
        self.assertEqual(campaign.victory_paths(12, 12, 40, 150, 370, None, None).conquest_share, 0.0)  # even: none
        ahead = campaign.victory_paths(15, 12, 40, 150, 370, None, None)
        self.assertLess(ahead.conquest_share, 0.6 * strong.conquest_share)
        self.assertGreater(ahead.conquest_share, 0.0)
        race = campaign.victory_paths(30, 10, 20, 350, 170, 0.95, 15.0)
        self.assertLess(race.conquest_share, strong.conquest_share)
        late = campaign.victory_paths(30, 10, 60, 480, 40, None, None)   # 36 turns' conquest, 40 left: it fits
        self.assertEqual(late.conquest_chance, 1.0)
        self.assertEqual(late.space_turns, 0.0)
        cut = campaign.victory_paths(12, 6, 60, 480, 40, None, None)     # 90 turns' conquest, 40 left
        self.assertLess(cut.conquest_chance, 0.5)
        self.assertEqual(campaign.victory_paths(base, 1, 0, 150, 370, None, None).conquest_chance, 0.0)  # none left

    def test_h95_the_refine_lands_the_prior_after_a_race_and_floors_the_paths_worth(self) -> None:
        """H95 (H93 refined): past t400 with no race read the space prior is no longer due now (b1005 s2 "space 0.50
        in 0"), and a hopeless conquest beside a lost race gets no full share (b1005 s2 t451 → 0.300)."""
        base = campaign.CONQUEST_BASE
        late, refined = (campaign.victory_paths(40, 25, 60, 420, 80, None, None, refined=f) for f in (False, True))
        self.assertEqual(late.space_turns, 0.0)
        self.assertEqual(refined.space_turns, float(campaign.SPACE_PRIOR_LATE))
        self.assertGreater(refined.conquest_share, late.conquest_share)
        early = campaign.victory_paths(40, 25, 60, 150, 370, None, None, refined=True)
        self.assertEqual(early.space_turns, 250.0)                                    # before t400 as before
        hopeless = [campaign.victory_paths(40, 39, 80, 451, 69, 0.0, 193.0, refined=f) for f in (False, True)]
        self.assertAlmostEqual(hopeless[0].conquest_share, campaign.PATHS_SHARE)       # H93: the full share
        self.assertLess(hopeless[1].conquest_share, 0.2 * campaign.PATHS_SHARE)
        strong = [campaign.victory_paths(30, 10, 20, 150, 370, None, None, refined=f) for f in (False, True)]
        self.assertAlmostEqual(strong[0].conquest_share, strong[1].conquest_share)     # both paths stand: unchanged
        self.assertEqual(campaign.victory_paths(base - 1, 1, 3, 150, 370, None, None, refined=True).conquest_share,
                         0.0)

    def test_h75_at_warlord_the_conquest_is_priced_outside_bloodlust(self) -> None:
        """H75 (b846/b852/b858: every people signed into peace at first contact, 0 rival cities taken at Warlord): at
        a conquest share a rival city carries its victory share, the senate the conquest it forecloses, a pause the
        victory it puts off - H67's terms; the share is the two paths' estimate (H93); under bloodlust H67's own
        terms; another player's seat stays out of the war outside bloodlust."""
        from types import SimpleNamespace
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}
        rome = bot.belief.world.cities[0]
        ours = [rome] + [City(f"C{i}", Position(14 + 2 * i, 14), 4, T("Legion"), 0, 0)
                         for i in range(campaign.CONQUEST_BASE - 1)]
        bot.belief = belief(world(cities=ours, units=list(bot.belief.world.units), powers=list(bot.belief.world.powers),
                                  known=list(bot.belief.world.known_cities), turn=100))

        def game(level: int, bloodlust: bool = False):  # type: ignore[no-untyped-def]
            bot.p.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=bloodlust, difficulty=level,
                                                                      map_area=4000))
            bot.victory_read = (-1, 0.0)
            bot.conquest_share_read = (-1, 0.0)

        game(3)                                                                      # H93: King, by both paths
        theirs = Counter(k.owner for k in bot.belief.world.known_cities if k.owner != bot.belief.my_civ)
        paths = campaign.victory_paths(len(ours), max(theirs.values(), default=0), sum(theirs.values()), 100,
                                       bot.turns_left(), None, None)
        self.assertAlmostEqual(bot.conquest_share(), paths.conquest_share)
        with mock.patch.object(bot, "conquest_share", return_value=campaign.CONQUEST_SHARE_WARLORD):
            game(campaign.WARLORD_LEVEL)
            self.assertTrue(bot.conquest_priced())
            self.assertFalse(bot.bloodlust_priced())
            self.assertEqual(bot.victory_urgency(), campaign.CONQUEST_SHARE_WARLORD)
            found = bot.victory_shares()
            rivals = [k.position for k in bot.belief.world.known_cities]
            self.assertEqual(set(found), set(rivals))
            self.assertAlmostEqual(found[rivals[0]], berserk.VALUE * campaign.CONQUEST_SHARE_WARLORD / len(rivals))
            self.assertAlmostEqual(bot.prizes()[rivals[0]], found[rivals[0]])        # a rival city's worth besides itself
            war, _ = bot.senate_war(0.0, False)
            self.assertGreater(war, 0.0)                                            # a senate forecloses the conquest
        # under bloodlust H75 gives way to H67
        game(campaign.WARLORD_LEVEL, bloodlust=True)
        self.assertEqual(bot.conquest_share(), 0.0)
        self.assertTrue(bot.bloodlust_priced())
        game(3)

    def test_h75b_a_war_of_ours_costs_at_most_what_such_wars_were_measured_to_cost_at_the_difficulty(self) -> None:
        """H75 (b), h304a: the war model has no term for the difficulty - at Warlord it charged ~2.7 of our 21 cities
        for each city the war opened, on the victory's scale 13564 against Canton's 5933, where the wars we began at
        Chieftain/Warlord lost 0.026 of the realm. On H75's arm the war's realm-scale cost is capped at the measured
        share (WAR_LOSS_LOW / WAR_LOSS_PRINCE) of the realm at stake; above Prince and under bloodlust nothing
        changes."""
        from types import SimpleNamespace
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        self.assertEqual(campaign.war_loss_cap(0), campaign.WAR_LOSS_LOW)
        self.assertEqual(campaign.war_loss_cap(campaign.WARLORD_LEVEL), campaign.WAR_LOSS_LOW)
        self.assertEqual(campaign.war_loss_cap(campaign.PRINCE_LEVEL), campaign.WAR_LOSS_PRINCE)
        self.assertIsNone(campaign.war_loss_cap(campaign.PRINCE_LEVEL + 1))                 # King: no cap
        self.assertIsNone(campaign.war_loss_cap(-1))
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}
        rome = bot.belief.world.cities[0]
        ours = [rome] + [City(f"C{i}", Position(14 + 2 * i, 14), 4, T("Legion"), 0, 0)
                         for i in range(campaign.CONQUEST_BASE - 1)]
        bot.belief = belief(world(cities=ours, units=list(bot.belief.world.units), powers=list(bot.belief.world.powers),
                                  known=list(bot.belief.world.known_cities), turn=100))

        def game(level: int, bloodlust: bool = False):  # type: ignore[no-untyped-def]
            bot.p.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=bloodlust, difficulty=level,
                                                                      map_area=4000))
            bot.victory_read = (-1, 0.0)
            bot.conquest_share_read = (-1, 0.0)
            bot.war_cache = None

        huge = 1e6
        with mock.patch.object(bot, "provoked_cost", return_value=huge):
            with mock.patch.object(bot, "conquest_share", return_value=campaign.CONQUEST_SHARE_WARLORD):
                game(campaign.WARLORD_LEVEL)
                bot.conquest_level = campaign.WARLORD_LEVEL                         # as conquest_share reads it
                costs = bot.war_costs()
                self.assertTrue(costs)
                weight = bot.victory_weight()
                for cost in costs.values():
                    self.assertAlmostEqual(cost, campaign.WAR_LOSS_LOW * bot.realm_at_stake * weight)
            game(campaign.PRINCE_LEVEL)
            self.assertEqual(bot.war_loss_cap(), campaign.WAR_LOSS_PRINCE * bot.realm_at_stake
                             if bot.conquest_share() > 0.0 else math.inf)
            game(3)                                                                         # King: no cap
            weight = bot.victory_weight()
            for cost in bot.war_costs().values():
                self.assertAlmostEqual(cost / (huge * weight), 1.0)
            game(campaign.WARLORD_LEVEL, bloodlust=True)                                    # H67's, not H75's
            self.assertEqual(bot.war_loss_cap(), math.inf)
        game(3)

    def test_h75c_the_attackers_are_kept_between_campaigns_while_a_next_target_reads_positive(self) -> None:
        """H75 (c), h305a: the Chinese destroyed at t147, 16 of 17 attackers broken up by t153 while Leipzig read
        worth 1603-4788; the next war began at t197 on a force built anew. On H75's arm the best target's worth
        (campaign.candidates' accounts) is read once a turn and, above 0, keeps the arms; with no conquest share it
        reads 0 and nothing is computed; under bloodlust it is read at any level."""
        from types import SimpleNamespace
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}
        rome = bot.belief.world.cities[0]
        ours = [rome] + [City(f"C{i}", Position(14 + 2 * i, 14), 4, T("Legion"), 0, 0)
                         for i in range(campaign.CONQUEST_BASE - 1)]
        bot.belief = belief(world(cities=ours, units=list(bot.belief.world.units), powers=list(bot.belief.world.powers),
                                  known=list(bot.belief.world.known_cities), turn=100))

        def game(level: int, bloodlust: bool = False):  # type: ignore[no-untyped-def]
            bot.p.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=bloodlust, difficulty=level,
                                                                      map_area=4000))
            bot.victory_read = (-1, 0.0)
            bot.conquest_share_read = (-1, 0.0)
            bot.conquest_prospect_read = (-1, 0.0)
            bot.target_accounts_read = (-1, [])
            bot.war_cache = None

        def worth(value: float):  # type: ignore[no-untyped-def]
            def terms(w: float) -> dict[str, float]:
                return {"worth": w, "gain": w, "cost": 0.0, "toll": 0.0, "treaty": 0.0, "war": 0.0, "waived": 0.0,
                        "odds": 1.0}

            def fake(*args, accounts=None, **kwargs):  # type: ignore[no-untyped-def]
                if accounts is not None:
                    accounts.append((KnownCity("A", Position(30, 30), 3, 4), terms(value)))
                    accounts.append((KnownCity("B", Position(31, 30), 3, 4), terms(value - 500.0)))
                return []
            return fake

        for name in ("begin_again_tolls", "favour", "breach", "prizes", "war_bills"):
            setattr(bot, name, lambda *a, **k: {})
        bot.fleet = lambda: 0
        bot.arms = lambda: None
        with mock.patch.object(bot, "conquest_share", return_value=campaign.CONQUEST_SHARE_WARLORD) as share:
            with mock.patch.object(campaign, "candidates", side_effect=worth(1603.0)) as seen:
                game(campaign.WARLORD_LEVEL)
                self.assertEqual(bot.conquest_prospect(), 1603.0)
                self.assertEqual(bot.conquest_prospect(), 1603.0)
                self.assertEqual(seen.call_count, 1)                                   # once a turn
            with mock.patch.object(campaign, "candidates", side_effect=worth(-744.0)):
                game(campaign.WARLORD_LEVEL)
                self.assertEqual(bot.conquest_prospect(), -744.0)                      # nothing worth keeping them for
            with mock.patch.object(campaign, "candidates", side_effect=worth(1603.0)) as seen:
                share.return_value = 0.0
                game(3)                                                                # no share, no reading
                self.assertEqual(bot.conquest_prospect(), 0.0)
                self.assertEqual(seen.call_count, 0)
                # under bloodlust conquest is the only win: the attackers are kept between its campaigns too, at any
                # level (pass 572: it read 0 there and the attackers were broken up between wars)
                for level in (campaign.WARLORD_LEVEL, 3):
                    game(level, bloodlust=True)
                    self.assertEqual(bot.conquest_prospect(), 1603.0)
        game(3)

    def test_the_next_targets_charge_a_war_as_the_go_ahead_on_them_does(self) -> None:
        """b1213 s3 t331: the go-ahead on Ormuz charged its share of the Mongol war (war_bills of its own target, 204 of
        2591) the turn the prospect read -2647. One model: each candidate is charged its war as the go-ahead on it
        would be (war_bill_at) - the campaign's own target shares nothing with itself, another city of the same
        people shares with it."""
        bot = self.bot()
        for name in ("begin_again_tolls", "favour", "breach", "prizes"):
            setattr(bot, name, lambda *a, **k: {})
        bot.fleet = lambda: 0
        bot.arms = lambda: None
        civ = next(iter(bot.war_costs()))
        bot.campaign = replace(op(), owner=civ)
        target = bot.campaign.target
        other = Position(target.x + 3, target.y)
        bill = bot.war_bill_at()
        self.assertAlmostEqual(bill(target, civ), bot.war_bills(target)[civ])     # the go-ahead's charge
        self.assertAlmostEqual(bill(other, civ), bot.war_bills()[civ])            # shared with the campaign
        self.assertLess(bill(other, civ), bill(target, civ))
        seen: dict[Position, float] = {}

        def fake(*args, war_at=None, **kwargs):  # type: ignore[no-untyped-def]
            for at in (target, other):
                seen[at] = war_at(KnownCity("X", at, civ, 4))
            return []
        bot.target_accounts_read = (-1, [])
        with mock.patch.object(campaign, "candidates", side_effect=fake):
            bot.target_accounts()
        self.assertAlmostEqual(seen[target], bot.war_bills(target)[civ])
        self.assertAlmostEqual(seen[other], bot.war_bills()[civ])

    def test_a_one_turn_negative_prospect_does_not_break_up_a_running_campaigns_attackers(self) -> None:
        """b1213 s3 t331: the prospect read -2647 for one turn (1286 the next) while Ormuz's campaign stood at ev 751,
        P 1.00 - arms_prospect went False and ~30 attackers were broken up, irreversibly. The campaigns' own odds keep
        them (campaign_odds: a campaign under way its reckoning keeps); the PROSPECT line names the terms."""
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}
        for name in ("begin_again_tolls", "favour", "breach", "prizes"):
            setattr(bot, name, lambda *a, **k: {})
        bot.fleet = lambda: 0
        bot.arms = lambda: None

        def accounts(*args, accounts=None, **kwargs):  # type: ignore[no-untyped-def]
            if accounts is not None:
                accounts.append((KnownCity("Ormuz", Position(30, 30), 3, 4),
                                 {"worth": -2647.0, "gain": 500.0, "cost": 56.0, "toll": 0.0, "treaty": 0.0,
                                  "war": 3091.0, "waived": 0.0, "odds": 1.0}))
            return []

        def turn() -> None:
            bot.conquest_prospect_read = (-1, 0.0)
            bot.target_accounts_read = (-1, [])
            bot.lift_odds_read = (-1, 0.0)

        with mock.patch.object(bot, "_bloodlust", return_value=True), \
                mock.patch.object(campaign, "candidates", side_effect=accounts), \
                mock.patch.object(bot.log, "info") as info:
            turn()
            self.assertEqual(bot.conquest_prospect(), -2647.0)
            self.assertFalse(bot.arms_prospect())                     # nothing under way: the attackers may go
            self.assertEqual(bot.lift_odds(), 0.0)
            said = [c for c in info.call_args_list if "PROSPECT none worth beginning" in c.args[1]]
            self.assertTrue(said)
            self.assertEqual(said[-1].kwargs["war"], 3091.0)
            bot.campaigns = {1: record(r=Reckoning(worth=907.0, odds=1.0, to_complete=155.0, to_drop=718.0,
                                                   strike_in=0))}
            turn()
            self.assertEqual(bot.conquest_prospect(), -2647.0)
            self.assertEqual(bot.campaign_odds(), 1.0)
            self.assertTrue(bot.arms_prospect())                      # the campaign under way keeps them
            self.assertEqual(bot.lift_odds(), 1.0)
            # a campaign its own reckoning gives up keeps nothing
            bot.campaigns = {1: record(r=Reckoning(worth=100.0, odds=0.1, to_complete=500.0, to_drop=0.0,
                                                   strike_in=0))}
            self.assertFalse(bot.arms_prospect())
        with mock.patch.object(bot, "_bloodlust", return_value=False), \
                mock.patch.object(bot, "conquest_share", return_value=0.0):
            bot.campaigns = {1: record(r=Reckoning(worth=907.0, odds=1.0, to_complete=155.0, to_drop=718.0,
                                                   strike_in=0))}
            self.assertEqual(bot.campaign_odds(), 0.0)                # where no prospect is read, as before

    def test_the_lift_odds_read_the_crossing_as_the_campaigns_do(self) -> None:
        """b1216 s2 t540-570: ARMS BY OPTION kept 135-157 attackers "for the conquest prospect ... lift odds 1.00"
        while the PROSPECT crossing lines for the same overseas targets read "a lift keeps 0.55 of its riders". A
        target across the sea counts at its odds times the crossing's keep (bot.crossing: berserk.crossing_keep); one
        on a land of ours at its odds; a campaign under way at its own reckoning's odds (its lifts already landed by
        that keep)."""
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {}
        b = bot.belief
        home, abroad = KnownCity("Verona", Position(10, 10), 3, 4), KnownCity("Ormuz", Position(60, 30), 3, 4)
        terms = {"worth": 900.0, "odds": 1.0}
        lands = {home.position: 1, abroad.position: 2}
        with mock.patch.object(bot, "arms_prospect", return_value=True), \
                mock.patch.object(bot, "campaign_odds", return_value=0.0), \
                mock.patch.object(type(b), "city_lands", new_callable=mock.PropertyMock, return_value={1}), \
                mock.patch.object(type(b), "continent", side_effect=lambda p: lands.get(p)), \
                mock.patch.object(bot, "crossing", return_value=operations.Crossing(0.45, 6.0)) as crossing:
            bot.target_accounts_read = (b.turn, [(abroad, dict(terms))])
            bot.lift_odds_read = (-1, 0.0)
            self.assertAlmostEqual(bot.lift_odds(), 0.55)            # one crossing: the lift keeps 0.55 of them
            crossing.assert_called_once_with(abroad.position)
            self.assertAlmostEqual(bot.lift_odds(), 0.55)            # once a turn
            self.assertEqual(crossing.call_count, 1)
            bot.target_accounts_read = (b.turn, [(abroad, dict(terms)), (home, {"worth": 300.0, "odds": 0.8})])
            bot.lift_odds_read = (-1, 0.0)
            self.assertAlmostEqual(bot.lift_odds(), 0.8)             # a target at home needs no crossing
            with mock.patch.object(bot, "campaign_odds", return_value=0.9):
                self.assertAlmostEqual(bot.lift_odds(), 0.9)         # a campaign under way: its own reckoning

    def test_h67e_a_war_begun_a_senate_and_a_dropped_begin_are_priced_on_the_victorys_scale(self) -> None:
        """H67 (e), h247a: the sneaks priced a rival city at its victory share (4661-6287) against wars of 600-680 on
        the realm's scale; the Persians' alliance took six cities, the senate term cost the Republic. On the arm the
        realm's value weighs 1 + a rival city's share over each city of ours' part of the realm at stake - the war
        times it, a senate's war over it (not the senate's revolution nor a dropped begin: no city lost)."""
        self.assertAlmostEqual(campaign.victory_weight(1800.0, 3000.0, 10), 1.0 + 1800.0 / 300.0)
        self.assertEqual(campaign.victory_weight(0.0, 3000.0, 10), 1.0)
        self.assertEqual(campaign.victory_weight(1800.0, 0.0, 10), 1.0)
        self.assertEqual(campaign.victory_weight(1800.0, 3000.0, 0), 1.0)
        bot = self.bot()
        bot.campaign = None
        with mock.patch.object(bot, "_bloodlust", return_value=True), \
                mock.patch.object(bot, "victory_weight", return_value=1.0):
            plain = bot.war_costs()                                                # the realm's own scale
            waste = bot.begin_waste(op())
        self.assertTrue(plain)
        with mock.patch.object(bot, "_bloodlust", return_value=True):
            bot.victory_read = (-1, 0.0)
            weight = bot.victory_weight()
            self.assertGreater(weight, 1.0)
            each = max(bot.victory_shares().values())
            self.assertAlmostEqual(weight, 1.0 + each * len(bot.belief.world.cities) / bot.realm_at_stake)
            for civ, cost in bot.war_costs().items():
                self.assertAlmostEqual(cost, plain[civ] * weight)
            # a begin dropped loses shields, no city of ours: on the realm's scale (h253a t384-386, Wounded Knee
            # vetted at 132-864 with the yards' force, held against 186 x 26.5)
            self.assertAlmostEqual(bot.begin_waste(op()), waste)
        bot.victory_read = (-1, 0.0)

    def test_h67e_a_senate_costs_a_running_campaign_its_captures_undivided(self) -> None:
        """H67 (e), h253a t399: the sneak on Wounded Knee three turns off its strike (W 10552 x P 0.84, to complete
        4707, to drop 2521) and the senate priced at "war 19" (the share over the weight 26.4) - a republic at 649 a
        turn against fundamentalism's 422 won, and the revolution came. A campaign already running loses what keeping
        it is worth over dropping it (~296 a turn), whatever the governments' scale: fundamentalism holds."""
        r = Reckoning(worth=10552.0, odds=0.842, to_complete=4707.0, to_drop=2521.0, strike_in=3)
        broken = campaigns.senate_breaks([r], 20)
        self.assertAlmostEqual(broken, (r.ev + r.to_drop) / 20)
        self.assertGreater(broken, 649.0 - 422.0)                                  # the republic's margin
        hopeless = replace(r, odds=0.0)                                            # t397: no force on its way
        self.assertEqual(campaigns.senate_breaks([hopeless], 20), 0.0)
        self.assertEqual(campaigns.senate_breaks([r], 0), 0.0)
        bot = self.bot()
        bot.campaign = None
        bot.campaigns = {1: campaigns.Campaign(1, campaigns.Goal(Kind.SNEAK, 3), campaigns.Target(TRONDHEIM, "W", 90),
                                               Phase.GATHER, 90, 90, reckoning=r, operation=op()),
                         2: campaigns.Campaign(2, campaigns.Goal(Kind.CONQUEST, 3), campaigns.Target(TRONDHEIM, "D", 90),
                                               Phase.DONE, 90, 90, reckoning=r, operation=op())}
        with mock.patch.object(bot, "_bloodlust", return_value=True):
            bot.victory_read = (-1, 0.0)
            weight = bot.victory_weight()
            war, _ = bot.senate_war(0.0, False)
            self.assertAlmostEqual(war, max(broken, max(bot.victory_shares().values()) / 20 / weight))
            self.assertGreaterEqual(war, broken)                                   # the DONE record counts nothing
            self.assertEqual(bot.senate_war(1e9, True)[0], 1e9 / weight)          # a larger war still stands
        bot.victory_read = (-1, 0.0)

    def h141_bot(self, war: float, target: int = 3):  # type: ignore[no-untyped-def]
        """The shape of pass 64's four senate exits: a campaign running on a people at war with us (a sneak attack
        on us before it), a treaty with a third power, the running campaign's captures `war` a turn
        (campaigns.senate_breaks: W x P over CAMPAIGN_TURNS)."""
        bot = self.bot()
        w = bot.belief.world
        powers = [replace(p, treaties=frozenset({Treaty.WAR})) if p.civ == 3 else p for p in w.powers]
        bot.belief = fixtures.belief(replace(w, powers=tuple(powers)))
        assert bot.belief.at_war_with(3) and bot.belief.under_treaty(4)
        r = Reckoning(worth=war * bot_module.CAMPAIGN_TURNS, odds=1.0, to_complete=0.0, to_drop=0.0, strike_in=0)
        bot.campaign = None
        bot.campaigns = {1: campaigns.Campaign(1, campaigns.Goal(Kind.CONQUEST, target),
                                               campaigns.Target(TRONDHEIM, "T", 90), Phase.STRIKE, 90, 90,
                                               reckoning=r, operation=replace(op(), owner=target))}
        return bot

    def test_h141_a_senate_overrules_only_a_war_on_a_treaty_partner(self) -> None:
        """H141 (pass 64, adopted pass 80): under conquest pricing `senate_war` set `breaking` by a treaty with any
        power, so a senate was charged a war on a people that had sneak-attacked us in full instead of its
        cease-fires' share - h139s2b t231 (war 436-508, the Greeks), h139s3b t263 (252, Izumo), h139s4b t243 (118-180,
        already at the cease-fire share: Fundamentalism near), h139s4a t251 (663-875 for Delhi, the Indians; a
        democracy 370 -> -424). The running campaigns' owners decide, as `polity` asks of the slot's campaign
        elsewhere: the senate is charged the cease-fires' share of the war."""
        from strategist import government
        from strategist.government import Government
        for case, war in (("h139s2b t231", 508.0), ("h139s3b t263", 252.0), ("h139s4b t243", 180.0),
                          ("h139s4a t251", 875.0)):
            with self.subTest(case):
                bot = self.h141_bot(war)
                with mock.patch.object(bot, "_bloodlust", return_value=True):
                    bot.victory_read = (-1, 0.0)
                    charged, breaking = bot.senate_war(0.0, False)
                self.assertGreaterEqual(charged, war)                       # the captures, undivided (H67 (e))
                self.assertFalse(breaking)                                  # the Americans' peace is no war of ours
                p = government.Polity(Government.DEMOCRACY, 20, 400.0, 150.0, 30, war=charged, breaking=breaking)
                overruled = replace(p, breaking=True)
                self.assertAlmostEqual(government.terms(Government.DEMOCRACY, p, government.Weights()).senate,
                                       government.terms(Government.DEMOCRACY, overruled, government.Weights()).senate
                                       * government.SENATE_CEASEFIRE)
                waiting = replace(p, waiting=True)                          # Fundamentalism near: 0.3 as well
                self.assertAlmostEqual(government.terms(Government.DEMOCRACY, waiting, government.Weights()).senate,
                                       charged * government.SENATE_CEASEFIRE)
                bot.victory_read = (-1, 0.0)

    def test_h141_a_campaign_on_a_treaty_partner_is_overruled(self) -> None:
        """A running campaign on the Americans, at peace with us: the senate overrules it; with no campaign running,
        a senate at peace is charged the cease-fires' share."""
        bot = self.h141_bot(300.0, target=4)
        with mock.patch.object(bot, "_bloodlust", return_value=True):
            bot.victory_read = (-1, 0.0)
            self.assertTrue(bot.senate_war(0.0, False)[1])
            bot.campaigns = {}
            self.assertFalse(bot.senate_war(0.0, False)[1])
            self.assertTrue(bot.senate_war(0.0, True)[1])                    # the slot's own word stands
        bot.victory_read = (-1, 0.0)

    def test_h67e_the_war_on_the_victorys_scale_is_shared_by_every_city_it_opens(self) -> None:
        """H67 (e), h252a's first weight 18.66 (each 2000 = 100000 x 0.2 / 10 rival cities, 21 cities of ours, the realm
        at stake ~2378): h247a's sneak on Wounded Knee (the Sioux, ~4 cities, the Persians' ally with ~5) paid a war of
        624 shared at the clock's floor (1 + 0.2 x 3) - ~998 whole, ~18600 on the victory's scale, against a worth of
        4661: no war could be begun. Shared by the cities the war opens (the Sioux' 4, the Persians' 5 at ALLY_JOINS,
        the Spaniards' 1 by hostility), a campaign begins where its odds over them beat the cities it costs."""
        from strategist import war
        each, realm, ours = 2000.0, 2378.0, 21
        weight = campaign.victory_weight(each, realm, ours)
        self.assertAlmostEqual(weight, 18.66, places=2)
        joins = {7: 1.0, 5: war.ALLY_JOINS, 4: war.JOIN_CHANCE * 0.5}
        cities = {7: 4, 5: 5, 4: 1}
        sharers = campaign.conquest_sharers(joins, cities)
        self.assertAlmostEqual(sharers, 4 + 5 * war.ALLY_JOINS + war.JOIN_CHANCE * 0.5 - 1)
        whole = 624.0 * (1 + campaign.victory_sharers(0.2, 4))                    # ~998, as war_costs had it
        paid = whole * weight / (1 + sharers)
        lost = whole / (realm / ours)                                              # the cities of ours it costs, ~8.8
        opened = 1 + sharers                                                       # the cities it opens, ~8.6
        # begun where the odds x the cities opened (the captures) beat the cities lost, both on the victory's scale:
        # worth x odds > paid  <=>  odds x opened x worth > lost x (realm's city + each) (the weight's own reckoning)
        odds = paid / 4661.0
        self.assertLess(odds, 0.6)                                                 # a war that can be begun
        self.assertAlmostEqual(odds * opened * 4661.0, lost * (realm / ours + each), delta=1.0)
        self.assertGreater(whole * weight / (1 + campaign.victory_sharers(0.2, 4)), 4661.0 * 2)  # (e) as first built
        # a people alone, nobody else coming in: its own cities share it; nothing to share, nothing below 0
        self.assertAlmostEqual(campaign.conquest_sharers({4: 1.0}, {4: 1}), 0.0)
        self.assertEqual(campaign.conquest_sharers({}, {}), 0.0)
        # the bot: under bloodlust every city the war opens, where the war holds what it takes (H212's hold whole)
        bot = self.bot()
        bot.campaign = None
        with mock.patch.object(bot, "_bloodlust", return_value=True), \
                mock.patch.object(bot, "war_held", return_value=1.0):
            bot.victory_read = (-1, 0.0)
            on = bot.victory_sharers()
            known: dict[int, int] = {}
            for k in bot.belief.world.known_cities:
                known[k.owner] = known.get(k.owner, 0) + 1
            at_war = {p.civ for p in bot.belief.world.powers if bot.belief.at_war_with(p.civ)}
            hostility = {c: bot.belief.hostility(c) for c in bot.war_losses()}
            for civ in on:
                self.assertAlmostEqual(on[civ], campaign.conquest_sharers(
                    war.joining(civ, bot.alliances, hostility, at_war, bot.unseen_allies(civ)), known))
            self.assertTrue(on)
        bot.victory_read = (-1, 0.0)

    def test_h212_a_fresh_peace_with_a_nuclear_power_is_not_broken_for_free(self) -> None:
        """H212, d5l1 t555 (b144's save, Prince bloodlust): the break of the Carthaginians' fresh peace (Future
        Technology, nuclear strikes, Neapolis taken; 24 cities, might 0.99) went ahead at "worth 193 ... charged 0 of
        the war's 11387": the war x their nuclear-capped word (0.4) shared by ~55 cities of four peoples at odds ~1
        (bill ~82), under the entry waived (162) - and 4 cities of ours fell in two turns, none of theirs. Shared only by
        the cities the war is expected to take (the hold against every power in it) and the nuclear power at
        NUCLEAR_MIGHT, the go-ahead is below nothing; (b) alone leaves it above."""
        from strategist import war
        from strategist.belief import NUCLEAR_HOSTILITY
        whole, word, entry, worth = 11387.0, 1.0 - NUCLEAR_HOSTILITY, 162.0, 193.0
        joins = {6: 1.0, 7: war.ALLY_JOINS, 3: 0.15, 2: 0.25}      # the Carthaginians, their ally, two by hostility
        cities = {6: 24, 7: 20, 3: 10, 2: 47}
        mights = {6: 0.99, 7: 0.54, 3: 0.4, 2: 0.96}

        def go_ahead(might: float, hold: float) -> float:
            charged = max(0.0, campaign.war_share(whole, word, campaign.conquest_sharers(joins, cities, hold)) - entry)
            held = worth * war.front_hold(might) if might > war.FRONT_EVEN else worth   # contested: no front beside
            return held - charged

        def hold(m: dict[int, float]) -> float:
            return war.front_hold(sum(p * m[c] for c, p in joins.items()))
        self.assertAlmostEqual(go_ahead(0.99, 1.0), worth)                        # without H212: d5l1's reading
        self.assertLess(campaign.war_share(whole, word, campaign.conquest_sharers(joins, cities)), entry)
        nuclear = {**mights, 6: war.nuclear_might(0.99)}
        self.assertGreater(nuclear[6], war.FRONT_EVEN)                           # contested now
        self.assertEqual(hold(nuclear), 0.0)                                      # nothing it takes is held
        self.assertLess(go_ahead(nuclear[6], hold(nuclear)), -1000.0)            # (a) + (b): no free break
        self.assertGreater(go_ahead(nuclear[6], 1.0), 0.0)                       # (b) alone: still goes ahead
        self.assertLess(hold(mights), 0.5)                                       # (a) alone halves it at the least
        self.assertEqual(war.nuclear_might(3.0), war.MIGHT_CAP)

    def test_h212_a_bloodlust_war_on_a_weak_power_still_goes_ahead(self) -> None:
        """H212 leaves a war it can hold alone: a weak target (6 cities, might at the floor), its ally (4) and one
        hostile power - the might in it under FRONT_EVEN, every city it opens shares the war as before, and the
        go-ahead is the same above nothing."""
        from strategist import war
        joins = {4: 1.0, 5: war.ALLY_JOINS, 3: 0.1}
        cities = {4: 6, 5: 4, 3: 30}
        mights = {4: war.MIGHT_FLOOR, 5: war.MIGHT_FLOOR, 3: 0.8}
        hold = war.front_hold(sum(p * mights[c] for c, p in joins.items()))
        self.assertEqual(hold, 1.0)
        on, off = campaign.conquest_sharers(joins, cities, hold), campaign.conquest_sharers(joins, cities)
        self.assertEqual(on, off)
        self.assertGreater(400.0 - max(0.0, campaign.war_share(3000.0, 1.0, on) - 100.0), 0.0)
        # a war it cannot hold opens nothing beyond its first city
        self.assertEqual(campaign.conquest_sharers(joins, cities, 0.0), 0.0)
        self.assertAlmostEqual(campaign.conquest_sharers(joins, cities, 0.5), 0.5 * (off + 1.0) - 1.0)

    def test_h212_the_bot_reads_nuclear_use_and_the_war_held(self) -> None:
        """H212 on the bot: a power heard using nuclear weapons reads NUCLEAR_MIGHT times its might, and under H67 (e)
        the sharers of a war whose powers outweigh us are fewer than where every city it opens were held, said once a
        turn."""
        from strategist import war
        bot = self.bot()
        bot.campaign = None
        civ = next(p.civ for p in bot.belief.world.powers if p.civ != bot.belief.my_civ)
        plain = bot.war_might(civ)
        bot.nuclear_used = {civ: (bot.belief.turn,)}
        self.assertAlmostEqual(bot.war_might(civ), war.nuclear_might(plain))
        bot.nuclear_used = {}
        with mock.patch.object(bot, "_bloodlust", return_value=True), \
                mock.patch.object(bot, "war_might", return_value=1.8), \
                mock.patch.object(bot.log, "info") as info:
            with mock.patch.object(bot, "war_held", return_value=1.0):
                bot.victory_read = (-1, 0.0)
                whole = bot.victory_sharers()
            bot.victory_read = (-1, 0.0)
            on = bot.victory_sharers()
            self.assertTrue(whole)
            self.assertTrue(all(on[c] <= whole[c] for c in whole))
            self.assertTrue(any(on[c] < whole[c] for c in whole if whole[c] > 0.0))
            said = [c.args[1] for c in info.call_args_list if c.args[1].startswith("war held")]
            self.assertTrue(said)
            bot.victory_sharers()
            self.assertEqual(len([c for c in info.call_args_list if c.args[1].startswith("war held")]),
                             len(said))                                           # once a turn per power
        bot.victory_read = (-1, 0.0)

    def test_h212_the_entry_is_not_waived_for_a_war_that_holds_nothing(self) -> None:
        """H212, t212p001a t540-547: the war on the Carthaginians held 0.00 (four powers, might 3.2) and its bill rose
        to ~11000 - but as the cheapest entry the conquest waived it whole, so the fresh peace's break read "war 0" as
        before H212. Now only a people whose war holds WAIVE_HOLD of what it opens is waived for; outside the
        conquest's pricing every winnable one."""
        from strategist import war
        bot = self.bot()
        civs = [p.civ for p in bot.belief.world.powers if p.civ != bot.belief.my_civ][:2]
        self.assertEqual(len(civs), 2)
        held = {civs[0]: 0.0, civs[1]: war.WAIVE_HOLD}
        with mock.patch.object(bot, "war_winnable_peoples", return_value=frozenset(civs)), \
                mock.patch.object(bot, "conquest_priced", return_value=True), \
                mock.patch.object(bot, "war_losses", return_value={}), \
                mock.patch.object(bot, "war_held", side_effect=lambda civ, joins: held[civ]):
            self.assertEqual(bot.entry_peoples(), frozenset({civs[1]}))
            with mock.patch.object(bot, "conquest_priced", return_value=False):
                self.assertEqual(bot.entry_peoples(), frozenset(civs))
            with mock.patch.object(bot, "conquest_entry", return_value=campaign.Entry(
                    next(iter(bot.belief.world.known_cities)), 11000.0, 0.94, 1540.0)), \
                    mock.patch.object(bot, "conquest_mandate", return_value=True):
                self.assertEqual(bot.entry_waived(), {civs[1]: 11000.0})

    def test_h67d_under_bloodlust_the_search_for_unseen_peoples_cities_is_priced(self) -> None:
        """H67 (d): b801's Romans knew none of six peoples' cities to t300 (5-7 % of the map explored), so every H67 term
        priced nothing. The search is worth FIND_SHARE of the unseen peoples' victory: two ships sail for it, each
        offered it, and a port builds one for it; nothing once every people's cities are seen."""
        from civ2bot.world import City
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        from civ2bot.dev.rules_fixture import T
        powers = [fixtures.ForeignPower(c, People(c, f"P{c}", f"P{c}", ""), frozenset({Treaty.PEACE}), None)
                  for c in (2, 3, 4)]
        port = City("Rome", Position(26, 20), 3, T("Warriors"), 0, 0)
        unseen = belief(world(cities=[port], powers=powers))
        self.assertAlmostEqual(campaign.finding_worth(unseen, 100000.0, 0.2), 100000.0 * 0.2 * campaign.FIND_SHARE)
        one = belief(world(cities=[port], powers=powers, known=[KnownCity("Babylon", Position(40, 20), 2, 4)]))
        self.assertAlmostEqual(campaign.finding_worth(one, 100000.0, 0.2), 100000.0 * 0.2 * campaign.FIND_SHARE * 2 / 3)
        seen = belief(world(cities=[port], powers=powers, known=[KnownCity(f"C{c}", Position(40, 2 * c), c, 4)
                                                                 for c in (2, 3, 4)]))
        self.assertEqual(campaign.finding_worth(seen, 100000.0, 0.2), 0.0)
        self.assertEqual(campaign.finding_worth(unseen, 100000.0, 0.0), 0.0)
        # the allocator: an explored island with sea beyond x=40 - two ships wanted, the worth carried to the port
        known = fixtures.land(water_x=[*range(28, 40), 0, 1, 2, 3])
        wmap = replace(known, tiles={p: t for p, t in known.tiles.items() if p.x < 40})
        b = belief(world(cities=[port], powers=powers, wmap=wmap))
        plain = allocate(b, GrandStrategy(Posture.BUILD_UP, 0), {})
        self.assertEqual((plain.needs.ships, plain.needs.finding), (1, 0.0))
        found = allocate(b, GrandStrategy(Posture.BUILD_UP, 0), {}, finding=200.0)
        self.assertEqual((found.needs.ships, found.needs.finding), (campaign.FIND_SHIPS, 200.0))
        sailing = belief(world(units=[unit(1, "Caravel", 26, 20)], cities=[port], powers=powers, wmap=wmap))
        a = allocate(sailing, GrandStrategy(Posture.BUILD_UP, 0), {}, finding=200.0)
        self.assertIs(a.assignments[1].task.kind, TaskKind.EXPLORE)
        self.assertEqual(a.needs.ships, campaign.FIND_SHIPS - 1)
        # the bot: nothing without bloodlust
        bot = self.bot()
        with mock.patch.object(bot, "_bloodlust", return_value=False):
            bot.victory_read = (-1, 0.0)
            self.assertEqual(bot.finding(), 0.0)
        bot.victory_read = (-1, 0.0)

    def test_the_sea_search_is_priced_by_the_peoples_unseen(self) -> None:
        """Pass 245: 18 of 56 seats knew at most one rival city at t250. The search is worth SEARCH_PEOPLE_WORTH for
        each people met whose cities are unseen, and for the game's least rivals not yet found; nothing once they are
        all seen. Outside bloodlust an unboxed realm prices none of it (a boxed one: isolated_search)."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        port = City("Rome", Position(26, 20), 3, T("Warriors"), 0, 0)
        powers = [fixtures.ForeignPower(c, People(c, f"P{c}", f"P{c}", ""), frozenset({Treaty.PEACE}), None)
                  for c in (2, 3, 4)]
        alone = belief(world(cities=[port]))
        self.assertAlmostEqual(campaign.search_worth(alone), campaign.SEARCH_RIVALS * campaign.SEARCH_PEOPLE_WORTH)
        met = belief(world(cities=[port], powers=powers))
        self.assertAlmostEqual(campaign.search_worth(met), 3 * campaign.SEARCH_PEOPLE_WORTH)
        one = belief(world(cities=[port], powers=powers, known=[KnownCity("Babylon", Position(40, 20), 2, 4)]))
        self.assertAlmostEqual(campaign.search_worth(one), 2 * campaign.SEARCH_PEOPLE_WORTH)
        seen = belief(world(cities=[port], powers=powers, known=[KnownCity(f"C{c}", Position(40, 2 * c), c, 4)
                                                                 for c in (2, 3, 4)]))
        self.assertEqual(campaign.search_worth(seen), 0.0)
        lone = belief(world(cities=[port], powers=powers[:1], known=[KnownCity("C2", Position(40, 4), 2, 4)]))
        self.assertAlmostEqual(campaign.search_worth(lone), campaign.SEARCH_PEOPLE_WORTH)   # another must be out there
        bot = self.bot()
        bot.belief = met
        with mock.patch.object(bot, "_bloodlust", return_value=False), \
                mock.patch.object(bot, "realm_boxed", return_value=False):
            self.assertEqual(bot.finding(), 0.0)

    def bot(self):  # type: ignore[no-untyped-def]
        bot = fixtures.WarCostTest().bot(set())
        bot.campaign = op()
        last_resort(bot, 5000.0)
        return bot

    def estimate(self, bot, eta_far: int = 6) -> berserk.Estimate:  # type: ignore[no-untyped-def]
        legion = KNOWLEDGE.unit(U("Legion"))
        assert legion is not None
        arrivals = (operation.Arrival(1, legion, 0), operation.Arrival(7, legion, 2), operation.Arrival(0, legion, 3),
                    operation.Arrival(9, legion, eta_far))
        t = operation.Timing(3, 9000.0, 100.0, 1, 3, taken=0.8)
        f = berserk.Force(arrivals, Position(20, 20), False, 0, 0, {}, 30.0)
        return berserk.Estimate(bot.belief.turn, TRONDHEIM, 40, berserk.Means(), f, t)

    def test_h9f_h9j_the_timing_the_shares_and_the_force_are_one_estimate(self) -> None:
        """h9f t395: the allocator held the force at 1 ("strike now -48 with 1") while BERSERK? counted 43; h9j:
        the operation's "strike in 33-46" over the assigned against BERSERK?'s "in 4". The operation's timing, the
        allocator's shares (assigned or not) and the strike's force are one estimate."""
        bot = self.bot()
        e = self.estimate(bot)
        bot.assignments = {}                                               # nobody assigned yet
        with mock.patch.object(bot, "berserk_estimate", return_value=e):
            assigned = bot._reckon(bot.campaign, everyone=False)
            everyone = bot._reckon(bot.campaign, everyone=True)
            assert assigned is not None and everyone is not None
            self.assertIs(assigned[1], e.timing)
            self.assertIs(everyone[1], e.timing)
            shares = bot.attack_shares(bot.campaign)
        assert shares is not None
        self.assertEqual(set(shares), {1, 7})                              # in the strike in 3; #9 comes later

    def test_h9h_the_estimate_is_read_once_a_turn(self) -> None:
        """h9h t404: the timing read after the force had stepped said "strike now", the peace was broken with its
        moves spent and 24 of the force died in the open. The estimate is the turn's start's, whoever asks later."""
        bot = self.bot()
        e = self.estimate(bot)
        city = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        with mock.patch.object(berserk, "estimate", return_value=e) as made, \
                mock.patch.object(bot, "berserk_means", return_value=berserk.Means()), \
                mock.patch.object(type(bot.belief), "foreign_city_at", return_value=city):
            self.assertIs(bot.berserk_estimate(), e)
            bot.belief = replace(bot.belief, world=replace(bot.belief.world, units=(unit(1, "Legion", 25, 20),)))
            self.assertIs(bot.berserk_estimate(), e)                       # mid-turn, the force stepped: the same
            self.assertEqual(made.call_count, 1)

    def test_h9i_the_target_is_not_struck_one_by_one_when_fought_through(self) -> None:
        """h9i t400-401: attackers boxed in beside Delhi attacked it one by one as "Delhi in the way" (7 lost). With
        the treaty to be broken (fought_through) the target still waits for the gathered strike."""
        from strategist import tactics
        from civ2bot.units import UnitAction
        powers = [ForeignPower(2, People(2, "Indians", "Indian", ""), frozenset({Treaty.PEACE}), None)]
        delhi = Position(24, 20)
        cannon = unit(1, "Catapult", 22, 20)
        task = Task(TaskKind.ATTACK, Position(26, 20), delhi, 0, delhi)
        with mock.patch.object(tactics, "_in_zoc", return_value=True), \
                mock.patch.object(tactics, "zoc_step", return_value=None), \
                mock.patch.object(tactics, "_attack", return_value=None):
            b = replace(belief(world(units=[cannon], powers=powers, known=[KnownCity("Delhi", delhi, 2, 8)])),
                        fought_through=frozenset({2}))
            out = tactics.act(task, cannon, {UnitAction.FORTIFY}, b)
            self.assertFalse(isinstance(out[0], tactics.Step) and out[0].direction is Direction.E)

    def test_the_break_on_the_strike_turn_weighs_no_war(self) -> None:
        """Begun, the last resort stops for nothing: on the strike's turn its treaty is broken whether the war costs
        nothing or 1e9 (h9j t396/t399 cancelled it as a worth against its war)."""
        bot = self.bot()
        bot.break_exposure = lambda c, t: 0.0                              # type: ignore[method-assign]
        bot.timing_for = lambda c: operation.Timing(0, 4000.0, 4000.0, 20, 20)  # type: ignore[method-assign]
        for war in (0.0, 1e9):
            bot.war_costs = lambda war=war: {3: war}                       # type: ignore[method-assign]
            self.assertEqual(bot.attack_worth(VIKINGS), 5000.0)

    def test_the_bid_saturates_at_the_force_for_saturation_odds(self) -> None:
        """The user (2026-10-26): resourced up to 99 % odds, beyond that free for others."""
        bot = self.bot()
        b = bot.last_resort
        assert b is not None and b.reckoning is not None
        bot.campaigns[b.id] = b = replace(b, reckoning=replace(b.reckoning, odds=0.6))
        assert b.reckoning is not None
        self.assertFalse(bot.berserk_saturated())
        bot.campaigns[b.id] = replace(b, reckoning=replace(b.reckoning, odds=0.995))
        self.assertTrue(bot.berserk_saturated())

    def test_a_force_sized_for_more_odds_is_larger(self) -> None:
        from strategist import strike
        legion = KNOWLEDGE.unit(U("Legion"))
        phalanx = KNOWLEDGE.unit(U("Phalanx"))
        assert legion is not None and phalanx is not None
        g = strike.Garrison(tuple(strike.Defender(phalanx, 0.0) for _ in range(3)))
        arrivals = (operation.Arrival(1, legion, 0),)
        t = operation.Timing(0, 10.0, 10.0, 1, 1, taken=0.1)
        self.assertLessEqual(berserk.wanted(g, arrivals, t, legion, campaign.FORCE_ODDS),
                             berserk.wanted(g, arrivals, t, legion, berserk.SATURATION_ODDS))

    def test_the_record_ends_with_its_account(self) -> None:
        bot = self.bot()
        with mock.patch.object(bot.log, "important") as important:
            bot.end_berserk(campaigns.Ending.STOOD_DOWN, "our ship lands first at 70%")
        self.assertIsNone(bot.last_resort)
        self.assertIsNone(bot.campaign)
        self.assertIsNone(bot.berserk_people)
        self.assertIn("DROPPED", important.call_args.args[1])
        self.assertEqual(important.call_args.kwargs["a_ending"], "stood down")


if __name__ == "__main__":
    unittest.main()


class WaitMenaceTest(unittest.TestCase):
    """S2: each turn waited charges the war others may bring to the force in the field (h9e-h9n)."""

    def test_the_war_comes_from_the_enemy_its_allies_and_the_hostile(self) -> None:
        from strategist import war
        rates = war.comes({(2, 5)}, {2: 0.3, 7: 0.5}, {5})
        self.assertEqual(rates[5], 1.0)                                    # at war: its attackers strike any turn
        self.assertAlmostEqual(rates[2], war.JOIN_BESIDE)                  # an ally of our enemy comes in (measured)
        self.assertGreater(rates[2], war.WAR_COMES * 0.3)
        apart = war.comes({(2, 5), (2, 3)}, {}, set())                     # pacts, no partner at war
        self.assertAlmostEqual(apart[2], war.JOIN_APART)
        self.assertAlmostEqual(apart[3], war.JOIN_APART)
        beside = war.comes({(2, 5), (2, 4)}, {}, {5, 4})                   # two partners at war: the same as one
        self.assertAlmostEqual(beside[2], war.JOIN_BESIDE)
        self.assertAlmostEqual(rates[7], war.WAR_COMES * 0.5)

    def test_the_menace_is_the_field_loss_at_each_powers_chance(self) -> None:
        from strategist import strike
        from civ2bot.world import Terrain
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        rifle = _stats("Riflemen", 5, 4, hp=2, cost=40, moves=1)
        armor = _stats("Armor", 10, 5, hp=3, cost=80, moves=3)
        stack = strike.Garrison((strike.Defender(rifle),) + (strike.Defender(cannon),) * 9, terrain=Terrain.GRASSLAND,
                                stack=True)
        tiles = [(stack, 400.0, {5: [strike.Attacker(0, armor)] * 2})]
        full = operation.field_loss(stack, [strike.Attacker(0, armor)] * 2, 400.0)
        self.assertAlmostEqual(operation.menace(tiles, {5: 1.0}), full)
        self.assertAlmostEqual(operation.menace(tiles, {5: 0.1}), 0.1 * full)
        self.assertEqual(operation.menace(tiles, {}), 0.0)

    def test_a_turn_waited_costs_the_menace_and_a_great_one_strikes_now(self) -> None:
        from strategist import strike
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        g = strike.Garrison((strike.Defender(_stats("Musketeers", 3, 3, cost=30)),) * 3)
        force = (operation.Arrival(1, cannon, 0),) + tuple(operation.Arrival(i, cannon, 3) for i in (2, 3, 4, 5))
        calm = operation.decide(g, force, 1000.0, horizon=15)
        menaced = operation.decide(g, force, 1000.0, horizon=15, menace=50.0)
        self.assertEqual(calm.when, 3)
        self.assertAlmostEqual(menaced.best, calm.best - 3 * 50.0, delta=1e-6)
        self.assertAlmostEqual(menaced.waiting, calm.waiting + 50.0)
        self.assertGreater(operation.delay_cost(menaced), operation.delay_cost(calm))   # a treaty held costs it too
        self.assertEqual(operation.decide(g, force, 1000.0, horizon=15, menace=1000.0).when, 0)


class BuildsUnderWayTest(unittest.TestCase):
    """One estimate of an attacker's arrival for the timing and the broker (h34c: New Bergen and New Dublin, b577's
    Sippar - attackers built for a campaign, given no share and broken up as they were built)."""

    def test_the_way_to_the_port_is_the_costed_one(self) -> None:
        self.assertEqual(operation.arrival_eta(0.0, 1, 3), 3)        # by railroad to the port, then the voyage
        self.assertEqual(operation.arrival_eta(5.0, 2), 3)
        self.assertEqual(operation.arrival_eta(float("inf"), 2, 3), operation.HORIZON + 1)

    def test_the_builds_under_way_are_arrivals_within_the_horizon_and_the_room(self) -> None:
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        builds = [(cannon, 20, 10, 0.0, None), (cannon, 40, 10, 3.0, None), (cannon, 40, 0, 0.0, None),
                  (cannon, 40, 10, 0.0, 14), (cannon, 0, 10, 1.0, 2)]
        out = operation.under_way(builds, room=5)
        self.assertEqual([a.eta for a in out], [2, 3, 7])           # no shields a turn, or past the horizon: none
        self.assertTrue(all(a.uid == 0 and a.source is operation.Source.BUILT for a in out))
        self.assertEqual(len(operation.under_way(builds, room=2)), 2)
        self.assertEqual(operation.under_way(builds, room=-1), ())

    def test_the_first_attacker_of_a_force_under_way_is_offered_a_share(self) -> None:
        """Alone against the garrison the first attacker's strike is worth nothing and it was offered nothing; with
        the force its cities are building it is worth holding for the strike."""
        from strategist import strike
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        g = strike.Garrison((strike.Defender(_stats("Musketeers", 3, 3, cost=30)),) * 3)
        standing = (operation.Arrival(1, cannon, 0),)
        alone = operation.decide(g, standing, 1000.0)
        self.assertEqual(operation.shares(alone, standing), {})
        force = standing + operation.under_way([(cannon, 20, 10, 0.0, None)] * 5, room=5)
        t = operation.decide(g, force, 1000.0)
        self.assertGreater(t.best, 0.0)
        self.assertEqual(set(operation.shares(t, force)), {1})

    def test_a_timing_tells_the_best_assault_with_an_attacker_in_it(self) -> None:
        """b220 s1 Persepolis: "strike 0 (no force on its way ...)" with 42 reckoned - a strike now with nobody is worth 0,
        the best where every later one is worth less, and hid by how much. Nothing the timing decides by changes."""
        from strategist import strike
        from tests.test_strategist import _stats
        warriors = _stats("Warriors", 1, 1, cost=10, moves=1)
        g = strike.Garrison((strike.Defender(_stats("Musketeers", 3, 3, hp=2, cost=30)),) * 3)
        t = operation.decide(g, [operation.Arrival(i, warriors, 3) for i in range(3)], 1000.0)
        self.assertEqual((t.when, t.best, t.now, t.ready_best, t.taken), (0, 0.0, 0.0, 0, 0.0))
        assert t.manned is not None
        self.assertEqual((t.manned.when, t.manned.ready), (3, 3))
        self.assertLess(t.manned.worth, 0.0)
        self.assertLess(t.manned.taken, 0.5)
        self.assertEqual(str(operation.Assault(3, -45.4, 3, 0.04)), "-45 with 3 in 3, taken 4%")
        self.assertIsNone(operation.decide(g, (), 1000.0).manned)
        # where the best assault has attackers in it, it is the one told; and what is told takes no part in a comparison
        cannon = _stats("Howitzer", 12, 2, hp=3, cost=70, moves=2)
        won = operation.decide(g, [operation.Arrival(i, cannon, 1) for i in range(6)], 5000.0)
        assert won.manned is not None
        self.assertEqual((won.manned.when, won.manned.worth, won.manned.ready, won.manned.taken),
                         (won.when, won.best, won.ready_best, won.taken))
        self.assertEqual(replace(won, manned=None), won)
        self.assertEqual(operation.better(None, won.manned), won.manned)
        self.assertEqual(operation.better(t.manned, won.manned), won.manned)
        self.assertEqual(operation.better(t.manned, None), t.manned)

    def test_the_broker_builds_no_attacker_the_timing_would_not_count(self) -> None:
        from strategist import broker
        p, q = Position(20, 20), Position(30, 20)
        self.assertEqual(broker.arrival(None, p, 10, 2), broker.delivery(10, 2))
        way = {p: (0.0, 3), q: (40.0, None)}
        self.assertEqual(broker.arrival(way, p, 26, 1), 3.0)          # Veii: 26 tiles away, by railroad and ship
        self.assertIsNone(broker.arrival(way, q, 20, 1))              # 40 turns' walk: past the horizon
        self.assertIsNone(broker.arrival(way, Position(5, 5), 3, 1))  # no way in at all


class TaggedCountTest(unittest.TestCase):
    """S2: the strike's odds and timing count the force tagged; the offers are made over every attacker."""

    def bot(self):  # type: ignore[no-untyped-def]
        bot = fixtures.WarCostTest().bot(set())
        bot.campaign = op()
        last_resort(bot, 5000.0)
        b = bot.last_resort
        assert b is not None
        bot.campaigns[b.id] = replace(b, due_year=bot.belief.world.clock.year + 400)
        return bot

    def test_b525_a_treaty_that_cancelled_an_attack_ends_the_strike_for_the_turn(self) -> None:
        """b525 s2: 30 attackers beside a city under a cease-fire, the strike planned four times a turn and each
        attacker activated to have its attack cancelled - 606 s of a 1151 s turn."""
        bot = self.bot()
        assert bot.belief is not None
        city = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        c = mock.Mock(stage=campaign.Stage.ASSAULT, target=TRONDHEIM, city="Trondheim")
        bot.attack_refused[3] = bot.belief.turn
        with mock.patch.object(type(bot.belief), "foreign_city_at", return_value=city), \
                mock.patch.object(bot, "_refresh") as refreshed:
            bot.execute_strike_now(c)
        self.assertEqual(refreshed.call_count, 0)
        unit = mock.Mock(id=7, damage=0)
        bot.assignments[7] = mock.Mock()
        bot.strike_unpicked[7] = bot.belief.turn
        stats = mock.Mock(attack=3, hit_points=1, domain=None)
        with mock.patch.object(type(bot.belief), "stats", return_value=stats), \
                mock.patch.object(air, "bases", return_value=()):
            read = replace(bot.belief, world=mock.Mock(units=[unit]))
            self.assertEqual(bot.strikers(read, TRONDHEIM, set()), [])

    def test_b126_a_resting_attacker_below_the_stacks_shown_top_is_no_striker(self) -> None:
        """b126 s2 t430-448: three Artillery of a stack of 14 were planned into the line every turn and refused (the
        game shows only the top 9). One resting below the shown top is left out; one awaiting orders is reached
        through the game's queue, and one among the shown is picked."""
        from civ2bot.world import UnitOrders
        bot = self.bot()
        assert bot.belief is not None
        below = mock.Mock(pickable=mock.Mock(return_value=False))
        shown = mock.Mock(pickable=mock.Mock(return_value=True))
        fortified = mock.Mock(orders=UnitOrders.FORTIFIED)
        self.assertFalse(bot.strike_pickable(replace(bot.belief, world=below), fortified))
        self.assertTrue(bot.strike_pickable(replace(bot.belief, world=shown), fortified))
        self.assertTrue(bot.strike_pickable(replace(bot.belief, world=below), mock.Mock(orders=UnitOrders.NONE)))

    def test_b1092_the_attackers_at_a_city_just_taken_hold_for_the_turn(self) -> None:
        """b1092 s1 t395-421: the Howitzers of a strike that took the city walked in and out of it until each was put
        to sleep at its eighth ask - their task aimed at it until the next turn's plan. Those in or beside it now hold
        at once; one on its way, a ship and another task are left alone."""
        bot = self.bot()
        assert bot.belief is not None
        task = Task(TaskKind.ATTACK, Position(25, 20), TRONDHEIM, 0, TRONDHEIM)
        units = [unit(1, "Catapult", 25, 20), unit(2, "Catapult", 26, 20), unit(3, "Catapult", 22, 20),
                 unit(4, "Legion", 27, 20), unit(5, "Trireme", 27, 21)]
        bot.assignments = {i: Assignment(i, u.kind, task, 1.0, 95, Position(20, 20)) for i, u in enumerate(units, 1)}
        bot.assignments[4] = Assignment(4, U("Legion"), Task(TaskKind.GARRISON, Position(27, 20), Position(27, 20)),
                                        1.0, 95, Position(27, 20))
        read = replace(bot.belief, world=world(units=units, turn=bot.belief.turn))
        self.assertEqual(bot.hold_after_take(read, TRONDHEIM), 2)
        self.assertEqual({i for i, t in bot.strike_held.items() if t == read.turn}, {1, 2})

    def test_h9n_the_strike_counts_the_tagged_not_the_garrisons(self) -> None:
        """h9n t403-411: 18-22 standing attackers in the strike while 11 were tagged - the untagged garrisons
        never left. Under S2 the estimate the odds and the timing read is of the tagged; the offers' of all."""
        bot = self.bot()
        bot.assignments = {i: Assignment(i, U("Legion"), Task(TaskKind.ATTACK, Position(25, 20), TRONDHEIM, 0, TRONDHEIM),
                                         1.0, 95, Position(20, 20)) for i in (1, 2)}
        bot.assignments[3] = Assignment(3, U("Legion"), Task(TaskKind.GARRISON, Position(20, 20), Position(20, 20)),
                                        1.0, 95, Position(20, 20))
        city = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        e = berserk.Estimate(bot.belief.turn, TRONDHEIM, 40, berserk.Means(),
                             berserk.Force((), None, False, None, 0, {}, 0.0), None)
        with mock.patch.object(berserk, "estimate", return_value=e) as made, \
                mock.patch.object(bot, "berserk_means", return_value=berserk.Means()), \
                mock.patch.object(type(bot.belief), "foreign_city_at", return_value=city):
            bot.berserk_estimate()
            self.assertEqual(made.call_args.kwargs["force_ids"], frozenset({1, 2}))
            bot.berserk_estimate(everyone=True)
            self.assertNotIn("force_ids", made.call_args.kwargs)            # the offers: every attacker
            self.assertIs(bot.offer_read, e)
            made.reset_mock()
            bot.berserk_estimate()
            bot.berserk_estimate(everyone=True)
            self.assertEqual(made.call_count, 0)                           # each read once a turn

    def test_the_second_pass_offers_by_the_force_assigned(self) -> None:
        """The allocator offers over every attacker, then the timing is read over those it assigned and offered
        again: the shares the strike and the walks wasted read are the second's."""
        bot = fixtures.WarCostTest().bot(set())
        bot.campaign = op()
        from strategist.operations import Allocation, Needs
        first = Allocation({1: Assignment(1, U("Legion"), Task(TaskKind.ATTACK, Position(25, 20), TRONDHEIM, 0, TRONDHEIM),
                                          1.0, 95, Position(20, 20))}, Needs({}, 0, 0, 0))
        calls: list[object] = []

        def allocate(previous, barred, legs, shares, others=(), withheld_before=None):  # type: ignore[no-untyped-def]
            calls.append(shares)
            return first
        with mock.patch.object(bot, "attack_shares", return_value={1: 10.0, 2: 10.0, 3: 10.0}), \
                mock.patch.object(bot, "tagged_shares", return_value={1: 25.0}) as tagged, \
                mock.patch.object(bot, "_allocate", side_effect=allocate), \
                mock.patch.object(bot, "_after_allocation"):
            bot._reallocate(passes=2)
            self.assertEqual(calls, [{1: 10.0, 2: 10.0, 3: 10.0}, {1: 25.0}])
            self.assertEqual(bot.shares_cache, ((bot.belief.turn, TRONDHEIM), {1: 25.0}))
            self.assertEqual(set(bot.assignments), {1})                    # the second pass read the first's tags
            calls.clear()
            bot._reallocate()                                              # within the turn: one pass
            self.assertEqual(len(calls), 1)
            tagged.assert_called_once()

    def test_a_force_that_strikes_for_nothing_is_held_under_an_empty_floor(self) -> None:
        """Pass 678: b1223 s1 Tours #8 - the strike its 14 wanted made against 5.8 defenders fought behind walls was
        worth nothing, so H58's floor had no offers, and the floor's branch returned the empty second pass before
        H19's hold: 50 attackers took the first pass's offer and 0 stood tagged, the force 15 / 14 / 0 / 54 / 0 turn
        about. Those the first pass tagged keep its offer; the floor still lifts the shares it offers."""
        from strategist import operation
        bot = fixtures.WarCostTest().bot(set())
        bot.campaign = op()
        tagged = Assignment(1, U("Legion"), Task(TaskKind.ATTACK, Position(25, 20), TRONDHEIM, 0, TRONDHEIM),
                            1.0, 95, Position(20, 20))
        bot.assignments = {1: tagged}
        first = {1: 40.0, 2: 40.0}
        turn = bot.belief.turn
        bot.floors[TRONDHEIM] = (turn, operation.Floor({}, 0.0, 0, 0), 0.0)
        with mock.patch.object(bot, "tagged_shares", return_value={}):
            self.assertEqual(bot.second_shares(bot.campaign, first), {1: 40.0})
            bot.floors[TRONDHEIM] = (turn, operation.Floor({2: 30.0}, 30.0, 0, 0), 0.0)
            self.assertEqual(bot.second_shares(bot.campaign, first), {1: 40.0, 2: 30.0})
        with mock.patch.object(bot, "tagged_shares", return_value=None):
            self.assertIsNone(bot.second_shares(bot.campaign, first))


class SeveralCampaignsTest(unittest.TestCase):
    """S2: several conquests at once, their records driving the allocation."""

    def test_two_campaigns_sharing_attackers_split_by_their_shares(self) -> None:
        """Each unit goes where its share of a strike is worth most; one walked for a campaign is held by the walk
        it would throw away, not by a margin."""
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        from civ2bot.world import City, UnitOrders
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 3, T(""), 0, 0)
        units = [unit(5, "Legion", 22, 20), unit(6, "Legion", 24, 20), unit(7, "Legion", 22, 22),
                 unit(8, "Legion", 23, 21), unit(10, "Phalanx", 20, 20, UnitOrders.FORTIFIED)]
        a_city, b_city = KnownCity("Nineveh", Position(26, 20), 2, 6), KnownCity("Ur", Position(20, 26), 2, 6)
        b = belief(world(units=units, cities=[rome], known=[a_city, b_city]))
        first = campaign.Campaign("Nineveh", a_city.position, 2, rome.position, Position(25, 20), 2,
                                  campaign.Stage.GATHER, 1, 1, 400.0)
        second = campaign.Campaign("Ur", b_city.position, 2, rome.position, Position(20, 25), 2,
                                   campaign.Stage.GATHER, 1, 1, 400.0)
        strategy = GrandStrategy(Posture.CONQUER, 0)
        out = allocate(b, strategy, {}, campaign=first, attack_shares={5: 300.0, 6: 300.0, 7: 20.0, 8: 20.0},
                       others=[(second, {5: 30.0, 6: 30.0, 7: 250.0, 8: 250.0})])
        a = out.assignments
        self.assertEqual({u for u in (5, 6, 7, 8) if a[u].task.aim == a_city.position}, {5, 6})
        self.assertEqual({u for u in (5, 6, 7, 8) if a[u].task.aim == b_city.position}, {7, 8})
        self.assertEqual(out.needs.attackers, 0)
        self.assertEqual([(cn.target, cn.attackers) for cn in out.needs.campaigns], [(b_city.position, 0)])
        # #7 walked two turns for Ur: a slightly better share at Nineveh does not take it off - the walk costs more
        walked = {7: replace(a[7], origin=Position(22, 24))}
        again = allocate(b, strategy, walked, campaign=first, attack_shares={5: 300.0, 6: 300.0, 7: 255.0, 8: 20.0},
                         others=[(second, {5: 30.0, 6: 30.0, 7: 250.0, 8: 250.0})])
        self.assertEqual(again.assignments[7].task.aim, b_city.position)

    def test_a_drop_weighs_what_dropping_loses_never_what_is_spent(self) -> None:
        """Continue against drop, future terms only: a force in the field worth less than the war it begins is
        given up - unless dropping it loses more (builds turned, walks to make again: `hold`)."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        babylon = KnownCity("Babylon", Position(32, 20), 2, 4)
        peace = fixtures.ForeignPower(2, People(2, "Babylonians", "Babylonian", ""), frozenset({Treaty.CONTACT}), None)
        b = belief(world(cities=[rome], powers=[peace], turn=50, known=[babylon]))
        arms = campaign.Arms(4.0, {2: 1.0})
        c = campaign.plan(b, arms=arms)
        assert c is not None
        marching = replace(c, stage=campaign.Stage.MARCH)
        poor = operation.Timing(1, 44.0, 0.0, 0, 17)
        self.assertIsNone(campaign.reconsider(marching, b, frozenset(), arms=arms, timing=poor, war={2: 141.0},
                                              margin=0.0))
        kept = campaign.reconsider(marching, b, frozenset(), arms=arms, timing=poor, war={2: 141.0}, margin=0.0,
                                   hold=200.0)
        self.assertIsNotNone(kept)

    def test_the_begin_vet_reads_a_break_as_its_go_ahead_does(self) -> None:
        """One reckoning of a break at the begin and the go-ahead (BreakTerms, pass 669): b1215 s2 began Malaga at
        "kept at 1310 - war 1290" while its go-ahead held the campaign by the war's fronts (0.51: held 890 of 1750) and
        read below nothing every turn - begun, released, dropped, begun again. With the go-ahead's own terms the vet
        refuses it; a people we are at war with is not read so (no treaty to break)."""
        from strategist.belief import Belief
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        malaga = KnownCity("Malaga", Position(32, 20), 2, 8)
        spanish = People(2, "Spanish", "Spanish", "")
        arms = campaign.Arms(4.0, {2: 1.0})

        def world_with(treaty: Treaty) -> Belief:
            power = fixtures.ForeignPower(2, spanish, frozenset({Treaty.CONTACT, treaty}), None)
            return belief(world(cities=[rome], powers=[power], turn=411, known=[malaga]))

        b = world_with(Treaty.PEACE)
        c = campaign.plan(b, breach={2: 1.0}, arms=arms)
        assert c is not None
        # the begin's own measure (the fixture's city worth 389 before its war, a war of 250 - Malaga's shape, kept
        # at 1310 against a war of 1290): kept above nothing
        first: list[str] = []
        kept = campaign.reconsider(c, b, frozenset(), arms=arms, war={2: 250.0}, margin=0.0, account=first)
        assert kept is not None, first
        self.assertTrue(first[0].startswith("kept at 138 "), first)

        def malaga_go_ahead(owner: int, worth: float, bill: float) -> campaign.BreakTerms:
            # the go-ahead's terms at t411: the war contested, held by front_hold 0.51 (890 of 1750)
            return campaign.BreakTerms(worth, worth * 890.0 / 1750.0, bill, 0.0, 0.0, 0.0)

        self.assertAlmostEqual(campaign.BreakTerms(1750.0, 890.0, 967.0, 0.0, 0.0, 0.0).net, -77.0)   # "not allowed (-77)"
        vet: list[str] = []
        refused = campaign.reconsider(c, b, frozenset(), arms=arms, war={2: 250.0}, margin=0.0, account=vet,
                                      go_ahead=malaga_go_ahead)
        self.assertIsNone(refused, vet)                    # 389 x 0.51 = 198 held, against its war of 250
        self.assertTrue(vet[0].startswith("kept at -53 "), vet)
        self.assertIn("as its go-ahead reads it: the campaign", vet[0])
        self.assertIn("senate 0", vet[0])
        # ... at war, nothing to break: the go-ahead's terms are not asked
        at_war = world_with(Treaty.WAR)
        asked: list[int] = []

        def never(owner: int, worth: float, charged: float) -> campaign.BreakTerms:
            asked.append(owner)
            return campaign.BreakTerms(worth, 0.0, 1e9, 0.0, 0.0, 0.0)

        war_plan = campaign.plan(at_war, arms=arms)
        assert war_plan is not None
        self.assertIsNotNone(campaign.reconsider(war_plan, at_war, frozenset(), arms=arms, margin=0.0, go_ahead=never))
        self.assertEqual(asked, [])

    def test_the_begin_vet_charges_a_break_to_the_city_it_could_turn_on_too(self) -> None:
        """b105 s2 t436-568: under a cease-fire our word (540-945) was charged to the city in hand and not to the
        others of the same people, so Londinium turned on Nicomedia, Nicomedia on Augustadorum, and no campaign was tried
        for its force. The same break weighs on every city it opens: the better of two is kept, the worse turned on it,
        whichever the vet has in hand."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        near = KnownCity("Malaga", Position(32, 20), 2, 8)
        far = KnownCity("Toledo", Position(34, 20), 2, 8)
        power = fixtures.ForeignPower(2, People(2, "Spanish", "Spanish", ""),
                                      frozenset({Treaty.CONTACT, Treaty.CEASE_FIRE}), None)
        b = belief(world(cities=[rome], powers=[power], turn=411, known=[near, far]))
        arms = campaign.Arms(4.0, {2: 1.0})

        def our_word(owner: int, worth: float, bill: float) -> campaign.BreakTerms:
            return campaign.BreakTerms(worth, worth, bill, 0.0, 150.0, 0.0)

        kept: dict[str, float] = {}
        for city in (near, far):
            c = campaign.plan(b, breach={2: 1.0}, arms=arms,
                              exclude=frozenset({near.position, far.position} - {city.position}))
            assert c is not None
            self.assertEqual(c.target, city.position)
            said: list[str] = []
            nxt = campaign.reconsider(c, b, frozenset(), breach={2: 1.0}, arms=arms, margin=0.0, account=said,
                                      go_ahead=our_word)
            assert nxt is not None, said
            self.assertEqual(nxt.target, near.position, said)      # the better one kept, or turned on
            kept[city.name] = float(said[0].split()[2])
        self.assertGreater(kept["Malaga"], kept["Toledo"])
        self.assertGreater(kept["Toledo"], 0.0)                    # (each worth a war by itself)

    def bot(self):  # type: ignore[no-untyped-def]
        bot = fixtures.WarCostTest().bot(set())
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.WAR})) for p in bot.belief.world.powers)))
        bot.prizes = dict                                                  # type: ignore[method-assign]
        bot.favour = dict                                                  # type: ignore[method-assign]
        bot.arms = lambda: campaign.Arms(4.0, {3: 1.0, 4: 1.0})           # type: ignore[method-assign]
        # (a campaign is kept on what the allocator would give it in every stage: no trial in these stubs)
        bot._would_be_given = lambda op, slot: None                         # type: ignore[method-assign]
        return bot

    def side(self, bot, target: Position = TRONDHEIM, name: str = "Trondheim"):  # type: ignore[no-untyped-def]
        o = op(target, name)
        bot.campaigns[7] = campaigns.Campaign(7, campaigns.Goal(Kind.CONQUEST, 3), campaigns.Target(target, name, 90),
                                              Phase.CLOSE, 90, 90, operation=o)
        bot.next_campaign_id = 8
        return o

    def test_a_drop_is_proof_against_fighting_on_only_when_it_failed(self) -> None:
        """Conquest tempo (pass 572), point 2: a drop zeroes what fighting on shows (fight_on_shown) only when it is a
        real failure - an assault beaten back, a force that took the field, or a stall with the force at hand. A
        turn onto another city, a drop a pause forced and a campaign that never had its force are not; a failure
        still remembered stays one when a later drop of the same city is not."""
        gathering = op(stage=campaign.Stage.GATHER)
        self.assertFalse(campaign.failed_drop(gathering, 0))                    # never had its force
        self.assertTrue(campaign.failed_drop(gathering, gathering.force))       # stalled with it at hand
        self.assertTrue(campaign.failed_drop(replace(gathering, resistance=0.5), 0))   # beaten back
        self.assertTrue(campaign.failed_drop(op(stage=campaign.Stage.MARCH), 1))       # in the field
        turned = campaign.drop_noted(None, 95, 300.0, 8, False, failed=False)
        self.assertFalse(turned.failed)
        self.assertTrue(campaign.drop_noted(campaign.drop_noted(None, 90, 300.0, 8, False), 95, 300.0, 8, False,
                                            failed=False).failed)
        bot = self.bot()
        bot.drops = {TRONDHEIM: turned}
        self.assertIsNone(bot.fight_on_shown(3))                                # nothing tried: no proof
        bot.drops = {TRONDHEIM: campaign.drop_noted(None, 95, 300.0, 8, False)}
        self.assertEqual(bot.fight_on_shown(3), 0.0)
        # the turn and the pause note theirs as not failed
        o = self.side(bot)
        boston = replace(o, city="Boston", target=Position(20, 26))
        bot.drops = {}
        with mock.patch.object(campaign, "reconsider", return_value=boston), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot.log, "important"):
            bot.conduct_sides()
        self.assertFalse(bot.drops[TRONDHEIM].failed)
        bot.drops = {}
        self.side(bot)
        with mock.patch.object(campaign, "reconsider", return_value=None), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot.log, "important"):
            bot.conduct_sides()                                                 # a march given up: a failure
        self.assertTrue(bot.drops[TRONDHEIM].failed)

    def test_the_peace_side_reads_the_estimate_the_campaign_is_kept_on(self) -> None:
        """Conquest tempo (pass 572), point 1: a record's reckoning (what fight_on_shown, fight_on_gain's proof and
        _march_hopeless read) is the prospect the campaign was kept on this turn - tagged, given and built - not the
        timing over the attackers assigned alone, which is kept beside it as `fielded_odds`."""
        bot = self.bot()
        o = self.side(bot)
        fielded = operation.Timing(0, 0.0, 0.0, 0, 0, taken=0.0)
        kept = operation.Timing(9, 900.0, 0.0, 0, 6, taken=0.8, lost=60.0)
        bot.timings_read[o.target] = (100, fielded)
        r = bot._slot_reckoning(o, ())
        assert r is not None
        self.assertEqual((r.odds, r.fielded_odds), (0.0, 0.0))                  # no prospect read: the timing
        bot.kept_prospects[o.target] = (99, kept)
        r = bot._slot_reckoning(o, ())
        assert r is not None
        self.assertEqual(r.odds, 0.0)                                           # last turn's prospect: not this one
        bot.kept_prospects[o.target] = (100, kept)
        r = bot._slot_reckoning(o, ())
        assert r is not None
        self.assertEqual((r.odds, r.strike_in, r.force, r.fielded_odds), (0.8, 9, 6, 0.0))
        self.assertEqual(campaigns.fields_of(replace(bot.campaigns[7], reckoning=r))["fielded_odds"], 0.0)
        # ... and the prospect the keep reads at its own target is the one kept
        read = bot._prospect_of(frozenset({5}), o.target)
        with mock.patch.object(bot, "prospect", return_value=kept):
            assert bot.belief is not None
            trondheim = bot.belief.foreign_city_at(o.target)
            boston = bot.belief.foreign_city_at(Position(20, 26))
            assert trondheim is not None and boston is not None
            bot.kept_prospects.clear()
            read(boston)
            self.assertEqual(bot.kept_prospects, {})
            read(trondheim)
            self.assertEqual(bot.kept_prospects, {o.target: (100, kept)})

    def test_every_campaign_on_a_people_makes_it_hostile(self) -> None:
        """Conquest tempo (pass 572), point 4: the peace rule (_hostile, _not_talking, sue_for_peace) considers every
        campaign on the people, not the slot's alone."""
        bot = self.bot()
        self.assertFalse(bot._hostile(VIKINGS))
        self.side(bot)
        self.assertTrue(bot._hostile(VIKINGS))
        self.assertFalse(bot._hostile(fixtures.AMERICANS))
        with mock.patch.object(bot, "_losing", return_value=False), \
                mock.patch.object(bot, "_march_hopeless", return_value=False):
            self.assertTrue(bot._not_talking(VIKINGS))
        with mock.patch.object(bot, "_losing", return_value=True), \
                mock.patch.object(bot, "_march_hopeless", return_value=False):
            self.assertFalse(bot._not_talking(VIKINGS))                         # a war being lost is talked out of

    def test_a_war_ferry_carries_toward_the_targets_worth_not_the_net_value(self) -> None:
        """Conquest tempo (pass 572), point 5: a war ferry is worth the target's worth (worth_of), not the campaign's
        net value, so a ferry whose campaign is kept at a value <= 0 is not ended "worth nothing now"."""
        bot = self.bot()
        kept_at_nothing = replace(op(), value=-40.0, overseas=True)
        bot.campaign = kept_at_nothing
        with mock.patch.object(bot, "worth_of", return_value=1500.0):
            self.assertEqual(bot.war_ferry_worth(kept_at_nothing), 1500.0)
            self.assertEqual(bot.ferry_targets("war", [], 0), [(TRONDHEIM, 1500.0)])
        gone = replace(kept_at_nothing, target=Position(40, 40))
        self.assertEqual(bot.war_ferry_worth(gone), -40.0)                      # out of sight: the net value

    def test_the_campaigns_worth_more_are_read_by_their_citys_worth(self) -> None:
        """Conquest tempo (pass 572), point 3: the prospect leaves the yards to campaigns worth more than its city;
        "worth more" read gross against gross (worth_of), not the other campaign's net value against a gross worth."""
        bot = self.bot()
        self.side(bot, Position(20, 26), "Boston")
        bot.campaigns[7] = replace(bot.campaigns[7], operation=replace(bot.campaigns[7].operation, value=10.0, force=8))
        assert bot.belief is not None
        rome = replace(bot.belief.world.cities[0], shields_per_turn=20)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        trondheim = bot.belief.foreign_city_at(TRONDHEIM)
        assert trondheim is not None
        means = berserk.Means(cheapest=(30, 1), builds=1.0)
        seen: list[float] = []

        def force(_b, _city, _h, m, _f, beyond=False, sails_after=False):  # type: ignore[no-untyped-def]
            seen.append(m.builds)
            return berserk.Force((), None, False, None, 0, {}, 0.0)
        with mock.patch.object(bot, "berserk_means", return_value=means), \
                mock.patch.object(bot, "worth_of", side_effect=lambda k: 900.0 if k.name == "Boston" else 500.0), \
                mock.patch.object(berserk, "force", side_effect=force), \
                mock.patch.object(berserk, "force_account", return_value=""):
            bot._prospect_force(trondheim, None)
        self.assertLess(seen[0], 0.25)            # Boston (900 gross, 10 net) is worth more: its 8 short come first

    def test_a_campaigns_capacity_follows_its_stakes(self) -> None:
        """A campaign's prospect is built with the share of the cities' shields its target's worth pays for (between
        PROSPECT_BUILD_SHARE and berserk.BUILD_SHARE) over the turns its planned force takes to be built and walk there
        (HORIZON to STAKE_HORIZON). No gate by difficulty or lead."""
        from strategist import bot as botmod
        bot = self.bot()
        assert bot.belief is not None
        rome = replace(bot.belief.world.cities[0], shields_per_turn=20)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        trondheim = bot.belief.foreign_city_at(TRONDHEIM)
        assert trondheim is not None
        fixed = (botmod.PROSPECT_BUILD_SHARE, operation.HORIZON)
        with mock.patch.object(campaign, "force_wanted", return_value=4):
            small = bot.stake_capacity(trondheim, 10.0, frozenset({1, 2, 3, 4}))
            self.assertEqual(small, fixed)                        # little at stake, the force at hand: as before
            rich = bot.stake_capacity(trondheim, 5000.0, frozenset({1, 2, 3, 4}))
            self.assertEqual(rich, (berserk.BUILD_SHARE, operation.HORIZON))   # the stake pays for the last resort's
            mid = bot.stake_capacity(trondheim, 0.3 * 20 * operation.HORIZON, frozenset({1, 2, 3, 4}))
            self.assertAlmostEqual(mid[0], 0.3)
            far = bot.stake_capacity(trondheim, 10.0, frozenset())
            # four attackers to build at a quarter of 20 shields a turn: their own build and walk, past HORIZON
            self.assertGreater(far[1], operation.HORIZON)
            self.assertLessEqual(far[1], botmod.STAKE_HORIZON)

    def test_the_prospect_times_the_force_in_being_as_its_operation_does(self) -> None:
        """h578b (b1113-t400) t434: Kagoshima's war ferry stood in the home port with 7 aboard; the operation timed
        "strike in 9 with 5" while the prospect the campaign is kept on - reckoned from the port it picks itself - read
        "no force on its way", P 0.00. The prospect takes each attacker of its force the operation times this turn at
        the operation's arrival (timing_for → fielded_read); the made ones and the rest as it reckons them. An attacker
        not of the force is not taken, an old reading is not, and an old-shape bot (no `fielded_read`) reads the
        prospect alone."""
        from strategist import strike
        bot = self.bot()
        assert bot.belief is not None
        turn = bot.belief.turn
        legion = KNOWLEDGE.unit(U("Legion"))
        assert legion is not None
        g = strike.Garrison((strike.Defender(legion),))
        late = (operation.Arrival(5, legion, 9), operation.Arrival(6, legion, 9),
                operation.Arrival(0, legion, 16, source=operation.Source.BUILT))
        f = berserk.Force(late, Position(20, 20), True, 10, 8, {}, 0.0, voyage=8)
        city = bot.belief.foreign_city_at(TRONDHEIM)
        assert city is not None
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(bot, "garrisons", return_value={TRONDHEIM: g}).start()
        mock.patch.object(bot, "_prospect_force", return_value=(f, berserk.Means(), 5000.0)).start()
        mock.patch.object(bot, "stake_capacity", return_value=(0.25, operation.HORIZON)).start()
        mock.patch.object(bot, "war_menace", return_value=0.0).start()
        mock.patch.object(campaign, "force_wanted", return_value=2).start()
        force = frozenset({5, 6})
        alone = bot.prospect(city, force)
        assert alone is not None
        self.assertEqual((alone.ready_best, alone.taken), (0, 0.0))     # "no force on its way", P 0.00
        bot.fielded_read = {TRONDHEIM: (turn, (operation.Arrival(5, legion, 4), operation.Arrival(6, legion, 4),
                                               operation.Arrival(9, legion, 1)))}
        timed = bot.prospect(city, force)
        assert timed is not None
        self.assertEqual((timed.when, timed.ready_best), (4, 2))         # the operation's arrivals, not #9
        self.assertGreater(timed.best, alone.best)
        self.assertEqual(bot.prospect(city, None), alone)                 # the vet's every-attacker trial: as reckoned
        bot.fielded_read = {TRONDHEIM: (turn - 1, (operation.Arrival(5, legion, 4),))}
        self.assertEqual(bot.prospect(city, force), alone)                # last turn's reading: not this turn's
        del bot.fielded_read                                              # an old pickle's bot
        self.assertEqual(bot.prospect(city, force), alone)
        # one estimate: an attacker the prospect missed (another port) comes in at the operation's arrival
        got = operation.fielded_into(late[2:], (operation.Arrival(5, legion, 4),))
        self.assertEqual([(a.uid, a.eta) for a in got], [(5, 4), (0, 16)])  # (made ones kept)
        self.assertEqual(operation.fielded_into(late, ()), late)

    def test_a_campaign_whose_treaty_hold_breaks_fights_through_its_owner(self) -> None:
        """Pass 574 (h573a/b, b1186-t350): the sneak on Little Bighorn had its attack withheld from every attacker
        for the zones of the Sioux at peace on the turns its treaty hold said "break". A campaign at peace whose hold
        chose to break this turn or the last fights its owner's units and zones through, as the last resort's do."""
        bot = self.bot()
        assert bot.belief is not None
        at_war = bot.belief
        bot.belief = replace(at_war, world=replace(at_war.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.PEACE})) for p in at_war.world.powers)))
        c = op()
        bot.campaign = c
        turn = bot.belief.turn
        for choice, when, want in (("hold", turn, frozenset()), ("break", turn, frozenset({3})),
                                   ("break", turn - 1, frozenset({3})), ("break", turn - 2, frozenset()),
                                   ("assembly", turn, frozenset())):
            bot.h99_hold_choice = {c.target: (when, choice)}
            self.assertEqual(bot.breaking_through(), want, (choice, when))
            self.assertEqual(bot.fought_through(), want)
        bot.h99_hold_choice = {Position(1, 1): (turn, "break")}      # another target's choice: not this campaign's
        self.assertEqual(bot.breaking_through(), frozenset())
        bot.belief = at_war
        bot.h99_hold_choice = {c.target: (turn, "break")}
        self.assertEqual(bot.breaking_through(), frozenset())          # at war already: the zones are open anyway

    def test_a_refine_keeps_the_id_units_and_age(self) -> None:
        bot = self.bot()
        o = self.side(bot)
        boston = replace(o, city="Boston", target=Position(20, 26))
        with mock.patch.object(campaign, "reconsider", return_value=boston), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot.log, "important") as important:
            self.assertEqual(bot.side_operations(), [o])
            bot.conduct_sides()
            rec = bot.campaigns[7]
            assert rec.target is not None
            self.assertEqual((rec.id, rec.started, rec.target.position), (7, 90, Position(20, 26)))
            self.assertEqual(rec.goal.kind, Kind.CONQUEST)
            changes = campaigns.changes(record(7), rec, 100)
            self.assertEqual([ch.event for ch in changes][:1], [Event.REFINED])
            important.assert_not_called()

    def test_a_turned_side_is_kept_at_its_new_city_over_its_force(self) -> None:
        """b1219 s1 t150-172: a side turned onto another city left its prospect and force kept under the city it left,
        so a begin beside it there took its attackers with nothing charged (side_displacement read the turned one at
        a stale 0) and the turned campaign was dropped at "0 with 0" the next turn. The turn reads its prospect at the
        new city over the force it was kept by."""
        bot = self.bot()
        o = self.side(bot)
        assert bot.belief is not None
        boston = replace(o, city="Boston", target=Position(20, 26))
        seen: list[Position] = []

        def prospect(city: object, force: object, beyond: bool = False, **_: object) -> None:
            seen.append(getattr(city, "position"))
        with mock.patch.object(campaign, "reconsider", return_value=boston), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "prospect", side_effect=prospect), \
                mock.patch.object(type(bot.belief), "foreign_city_at", side_effect=lambda p: mock.Mock(position=p)):
            bot.conduct_sides()
        self.assertIn(Position(20, 26), seen)
        self.assertEqual(bot.kept_prospects[Position(20, 26)], (bot.belief.turn, None))
        self.assertEqual(bot.kept_forces[Position(20, 26)][0], bot.belief.turn)

    def test_a_side_ends_with_its_account_when_its_worth_is_gone(self) -> None:
        bot = self.bot()
        self.side(bot)
        with mock.patch.object(campaign, "reconsider", return_value=None), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot.log, "important") as important:
            bot.conduct_sides()
        self.assertNotIn(7, bot.campaigns)
        self.assertIn("DROPPED", important.call_args.args[1])

    def test_a_people_our_senate_overruled_an_attack_on_is_bound_as_a_treaty_partner(self) -> None:
        """b829 s1 (Democracy): an attack on the Romans, in contact alone, went ahead and was overruled 221 times in
        t455-570. Once overruled under this government, a people in contact is bound as a treaty partner is: no
        candidate where breaking it does not pay (breach); at war it is not."""
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 6, T("Legion"), 0, 0)
        babylon = KnownCity("Babylon", Position(26, 20), 2, 4)
        contact = fixtures.ForeignPower(2, People(2, "Babylonians", "Babylonian", ""), frozenset({Treaty.CONTACT}), None)
        b = belief(world(cities=[rome], powers=[contact], turn=50, known=[babylon]))
        arms = campaign.Arms(4.0, {2: 1.0})
        self.assertFalse(b.senate_holds(2))
        self.assertTrue(campaign.candidates(b, arms=arms))
        bound = replace(b, senate_bound=frozenset({2}))
        self.assertTrue(bound.senate_holds(2))
        self.assertFalse(bound.under_treaty(2))                            # the threat map still reads them unbound
        self.assertEqual(campaign.candidates(bound, arms=arms, breach={}), [])
        at_war = replace(bound, world=replace(bound.world, powers=(replace(contact, treaties=frozenset({Treaty.WAR})),)))
        self.assertFalse(at_war.senate_holds(2))

    def test_an_overrule_binds_the_people_while_the_government_stands(self) -> None:
        from types import SimpleNamespace
        from civ2bot.events import Authority, Overruled
        from civ2bot.world import Government
        bot = self.bot()
        turn = bot.belief.turn
        bot.government_now = Government.DEMOCRACY
        bot.we_broke = {3: turn}
        bot._note(SimpleNamespace(topic="OVERRULE", event=Overruled("OVERRULE", Authority.SENATE), question=None,
                                  speaker=None))  # type: ignore[arg-type]
        self.assertEqual(bot.senate_overruled, {3: Government.DEMOCRACY})
        self.assertEqual(bot.attack_refused, {3: turn})

    def test_a_pause_signed_this_turn_drops_the_campaigns_on_its_people_at_once(self) -> None:
        """b852 t338: a counter on Boston begun, the Americans' cease-fire signed a second later, 11 yards turned to
        Artillery for it, dropped the turn after. A pause signed ends the campaigns on that people before the turn's
        allocation; those on another people, and pauses signed on an earlier turn, are left alone."""
        bot = self.bot()
        self.side(bot)                                                     # #7 on the people 3
        turn = bot.belief.turn
        with mock.patch.object(bot.log, "important") as important:
            bot.pauses_signed = {3: (turn - 1, 10.0)}
            bot.drop_paused_campaigns()
            self.assertIn(7, bot.campaigns)
            bot.pauses_signed = {4: (turn, 10.0)}
            bot.drop_paused_campaigns()
            self.assertIn(7, bot.campaigns)
            bot.pauses_signed = {3: (turn, 10.0)}
            bot.drop_paused_campaigns()
        self.assertNotIn(7, bot.campaigns)
        self.assertIn("DROPPED", important.call_args.args[1])
        self.assertTrue(bot.triggered)
        bot.campaign = op(TRONDHEIM, "Trondheim")                          # the slot's, on the same people
        bot.drop_paused_campaigns()
        self.assertIsNone(bot.campaign)
        self.assertEqual(bot.slot_why, "a pause signed with its owner this turn")
        bot._adapt_slot(turn)                                              # no record to end: the account goes
        self.assertEqual(bot.slot_why, "")

    def paused(self, bot, breached: bool):  # type: ignore[no-untyped-def]
        """The Vikings (3) under a cease-fire with us; `breached`: they broke a treaty with us two turns ago."""
        from strategist import image
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.CEASE_FIRE})) if p.civ == 3 else p
            for p in bot.belief.world.powers)))
        if breached:
            bot.reputations.of(VIKINGS).add(image.Deed.TREATY_BROKEN, bot.belief.turn - 2, image.US)

    def test_lm_a_short_pause_keeps_our_campaigns_on_the_breaker_gathering(self) -> None:
        """LM (b1020 t398): the Egyptians' cease-fire ended CAMPAIGN #37 on Pi-Ramesses; they broke it six turns
        later and took Treveri. A pause with a people whose word reads short (a break within PAUSE_RECALL turns more
        likely than not) keeps the campaigns on it - held at their gathering, never striking while the treaty holds -
        and they resume when the war is back."""
        from strategist import image
        bot = self.bot()
        self.side(bot)
        self.paused(bot, breached=True)
        turn = bot.belief.turn
        self.assertTrue(bot.reputations.of(VIKINGS).short_pause(turn))
        self.assertTrue(bot.short_pause(3))
        with mock.patch.object(bot.log, "important") as important:
            bot.pauses_signed = {3: (turn, 10.0)}
            bot.drop_paused_campaigns()
        self.assertIn(7, bot.campaigns)
        self.assertEqual(bot.kept_pauses, {3: turn})
        self.assertIn("kept through a short pause", important.call_args.args[1])
        self.assertEqual(important.call_args.kwargs["campaign"], 7)
        assault = replace(op(), stage=campaign.Stage.ASSAULT)
        with mock.patch.object(campaign, "reconsider", return_value=assault), \
                mock.patch.object(bot, "timing_for", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot.log, "important"):
            bot.conduct_sides()
        rec = bot.campaigns[7]
        assert rec.operation is not None
        self.assertIs(rec.operation.stage, campaign.Stage.GATHER)          # no march on, no assault
        self.assertIsNone(bot.attack_worth(VIKINGS))                       # never our breach: the attack cancelled
        # the war back - their breach: the campaign resumes, its line says so
        bot.reputations.of(VIKINGS).add(image.Deed.TREATY_BROKEN, turn + 3, image.US)
        bot.belief = replace(bot.belief, turn=turn + 3, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.WAR})) for p in bot.belief.world.powers)))
        with mock.patch.object(bot.log, "important") as important:
            bot.review_kept_pauses()
        self.assertEqual(bot.kept_pauses, {})
        self.assertIn("broken by them", important.call_args.args[1])
        self.assertTrue(important.call_args.kwargs["broken"])
        self.assertEqual(important.call_args.kwargs["campaigns"], 1)

    def test_a_pause_that_outlasts_the_keep_releases_the_campaigns(self) -> None:
        """Pass 554 (b1155 s2 five campaigns held 21-37 turns, b1163 s1 Megara 35 turns with 9-13 attackers, the
        record reading "expected 0-1 turns" throughout): a kept pause that holds longer than pause_keep_bound is kept
        no more - its campaigns go by their worth (a side campaign ends) and it is not kept again while that pause
        lasts; a cease-fire is waited out to its own end, and a war back clears the mark."""
        from strategist import image
        bot = self.bot()
        self.side(bot)
        self.paused(bot, breached=True)
        turn = bot.belief.turn
        with mock.patch.object(bot.log, "important"):
            bot.pauses_signed = {3: (turn, 10.0)}
            bot.drop_paused_campaigns()
        self.assertEqual(bot.kept_pauses, {3: turn})
        bound = bot.pause_keep_bound(3, turn)
        self.assertGreaterEqual(bound, image.PAUSE_RECALL)
        late = turn + bound + 1
        # still a cease-fire: waited out to its own end
        bot.belief = replace(bot.belief, turn=late)
        bot.review_kept_pauses()
        self.assertEqual(bot.kept_pauses, {3: turn})
        # a peace after it, past the bound: kept no more
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.PEACE})) if p.civ == 3 else p for p in bot.belief.world.powers)))
        self.assertTrue(bot.short_pause(3))
        with mock.patch.object(bot.log, "important") as important:
            bot.review_kept_pauses()
        self.assertEqual(bot.kept_pauses, {})
        self.assertEqual(bot.pauses_outlasted, {3: turn})
        self.assertIn("outlasted the keep", important.call_args.args[1])
        self.assertEqual(important.call_args.kwargs["campaigns"], 1)
        rec = bot.campaigns[7]
        assert rec.operation is not None
        self.assertFalse(bot.keep_through_pause(rec.operation, rec.goal.kind, 7))
        self.assertEqual(bot.kept_pauses, {})
        # the war back: the mark goes, a later pause may be kept again
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.WAR})) if p.civ == 3 else p for p in bot.belief.world.powers)))
        bot.review_kept_pauses()
        self.assertEqual(bot.pauses_outlasted, {})

    def test_lm_a_pause_with_a_people_that_broke_none_drops_the_campaigns_as_before(self) -> None:
        """A first treaty is read as one that holds (PRIOR_TRUST): the pause ends the campaigns on that people."""
        bot = self.bot()
        self.side(bot)
        self.paused(bot, breached=False)
        bot.reputations.of(VIKINGS)
        self.assertFalse(bot.short_pause(3))
        with mock.patch.object(bot.log, "important"):
            bot.pauses_signed = {3: (bot.belief.turn, 10.0)}
            bot.drop_paused_campaigns()
        self.assertNotIn(7, bot.campaigns)
        self.assertEqual(bot.kept_pauses, {})

    def test_a_campaign_held_through_a_pause_at_no_progress_keeps_its_clock_and_drops(self) -> None:
        """Pass 540 (b1149 s2's counters, 95 of 111 lines at P 0): under a kept pause the timing stepped the gathering
        force to its march (campaign.advance) and the hold stepped it back each turn, both restarting the stall clock
        - the campaign was never faded nor dropped. The step there and back keeps the gathering's clock and mark; a
        force that comes nearer than the mark, or that H99's prototype saw come together, still comes on."""
        bot = self.bot()
        self.side(bot)
        self.paused(bot, breached=True)
        turn = bot.belief.turn
        timing = operation.Timing(when=3, best=100.0, now=0.0, ready_now=0, ready_best=2)
        gathering = replace(op(stage=campaign.Stage.GATHER, started=turn - 12), progress=-50.0,
                            progress_turn=turn - 12)
        city = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        with mock.patch.object(type(bot.belief), "foreign_city_at", return_value=city), \
                mock.patch.object(type(bot.belief), "my_city_at", return_value=None):
            marching = campaign.advance(gathering, bot.belief, frozenset(), timing=timing)
            assert marching is not None
            self.assertIs(marching.stage, campaign.Stage.MARCH)            # the timing's step ...
            held = bot.held_from_striking(marching, gathering, frozenset(), 7)
            self.assertIs(held.stage, campaign.Stage.GATHER)               # ... undone by the hold
            self.assertEqual((held.progress_turn, held.progress), (turn - 12, -50.0))   # the clock runs on
            self.assertLess(operation.stall_fade(turn - campaign.stall_since(held)), 1.0)
            # ... to the end of the stall: the campaign is dropped where its force never came
            later = replace(bot.belief, turn=turn - 12 + campaign.CAMPAIGN_STALL + 1)
            self.assertIsNone(campaign.advance(held, later, frozenset(), timing=timing))
            # the prototype's coming together this turn counts
            bot.h99_came = {TRONDHEIM: turn}
            self.assertEqual(bot.held_from_striking(marching, gathering, frozenset(), 7).progress_turn, turn)
            # a march held back that was not this turn's step keeps its clock too, its line says so
            bot.h99_came = {}
            fielded = replace(op(started=turn - 30), progress_turn=turn - 9, progress=150.0)
            with mock.patch.object(bot.log, "info") as info:
                back = bot.held_from_striking(fielded, fielded, frozenset(), 7)
            self.assertEqual((back.stage, back.progress_turn), (campaign.Stage.GATHER, turn - 9))
            self.assertEqual(back.progress, -99.0)                         # the mark: where the force stands now
            self.assertIs(info.call_args.kwargs["why"], campaign.ClockCarried.HELD)
            self.assertEqual(info.call_args.kwargs["stalled"], 9)

    def test_h168_a_force_coming_together_behind_a_peace_is_no_progress(self) -> None:
        """H168 (b017 s3 Aurelianorum t200-230): a strike held 30 turns behind a peace, the stall clock restarted by
        each arrival at the gathering. On the arm, under a peace the force coming together leaves the clock running;
        under a cease-fire (it runs out into war) and off the arm it comes on as before."""
        from strategist import experiments
        bot = self.bot()
        self.side(bot)
        self.paused(bot, breached=True)
        turn = bot.belief.turn
        timing = operation.Timing(when=3, best=100.0, now=0.0, ready_now=0, ready_best=2)
        gathering = replace(op(stage=campaign.Stage.GATHER, started=turn - 12), progress=-50.0,
                            progress_turn=turn - 12)
        city = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        with mock.patch.object(type(bot.belief), "foreign_city_at", return_value=city), \
                mock.patch.object(type(bot.belief), "my_city_at", return_value=None):
            marching = campaign.advance(gathering, bot.belief, frozenset(), timing=timing)
            assert marching is not None
            bot.h99_came = {TRONDHEIM: turn}
            bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H168}))
            # a cease-fire: the coming together counts, on the arm too
            self.assertEqual(bot.held_from_striking(marching, gathering, frozenset(), 7).progress_turn, turn)
            bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
                replace(p, treaties=frozenset({Treaty.PEACE})) if p.civ == 3 else p
                for p in bot.belief.world.powers)))
            with mock.patch.object(bot.log, "info") as info:
                held = bot.held_from_striking(marching, gathering, frozenset(), 7)
            self.assertEqual(held.progress_turn, turn - 12)                # under a peace the clock runs on
            self.assertEqual(info.call_args.kwargs["arm"], "on")
            bot.experiments = experiments.Arms(frozenset())
            self.assertEqual(bot.held_from_striking(marching, gathering, frozenset(), 7).progress_turn, turn)

    def test_walks_wasted_count_from_the_turn_each_attacker_was_tagged(self) -> None:
        """Pass 540: the walks a drop wastes were counted from the campaign's start for every attacker tagged that
        turn - a pool thrashing between five campaigns held a P-0 campaign by 300-2554. Each counts from its own
        tagging (Tagged.since), kept while it stays tagged; one not known (an older memory) from the start."""
        from strategist.bot import walked_turns
        self.assertEqual(walked_turns(100, 60, 98), 2)
        self.assertEqual(walked_turns(100, 90, -1), 10)                    # not known: from the campaign's start
        self.assertEqual(walked_turns(100, 20, -1), operation.HORIZON)
        bot = self.bot()
        self.side(bot)
        turn = bot.belief.turn
        rec = replace(bot.campaigns[7], units=(campaigns.Tagged(5, Role.ATTACKER, turn - 4),
                                               campaigns.Tagged(6, Role.ATTACKER)))
        tagged = {t.uid: t.since for t in bot._tagged(frozenset({5, 6, 8}), rec)}
        self.assertEqual(tagged, {5: turn - 4, 6: -1, 8: turn})            # 8: tagged this turn
        self.assertEqual({t.since for t in bot._tagged(frozenset({5}))}, {-1})
        bot.shares_cache = ((turn, TRONDHEIM), {5: 300.0, 6: 300.0, 8: 300.0})
        one = operation.turn_cost(300.0)
        wasted = bot._walks_wasted(rec, bot._tagged(frozenset({5, 6, 8}), rec))
        self.assertAlmostEqual(wasted, one * (4 + min(operation.HORIZON, turn - 90) + 0))
        old = bot._walks_wasted(rec, bot._tagged(frozenset({5, 6, 8}), rec), from_start=True)
        self.assertAlmostEqual(old, one * 3 * min(operation.HORIZON, turn - 90))

    def test_a_tag_remembered_before_its_turn_was_kept_reads_as_not_known(self) -> None:
        """BotMemory reads the old shape: a Tagged pickled without `since` comes back with it not known."""
        import pickle
        t = campaigns.Tagged(5, Role.ATTACKER, 40)
        del t.__dict__["since"]                                            # the shape before the field
        back = pickle.loads(pickle.dumps(t))
        self.assertEqual((back.uid, back.role, back.since), (5, Role.ATTACKER, -1))

    def test_lm_a_sneak_is_not_kept_through_a_pause(self) -> None:
        """A sneak goes by its own doctrine: only campaigns begun at war are kept."""
        bot = self.bot()
        self.side(bot)
        bot.campaigns[7] = replace(bot.campaigns[7], goal=campaigns.Goal(Kind.SNEAK, 3))
        self.paused(bot, breached=True)
        with mock.patch.object(bot.log, "important"):
            bot.pauses_signed = {3: (bot.belief.turn, 10.0)}
            bot.drop_paused_campaigns()
        self.assertNotIn(7, bot.campaigns)

    def test_a_further_campaign_begins_only_within_the_realms_means(self) -> None:
        """A second front against a people at war with us, where the cities can build what every running
        campaign still wants within the horizon; none where they cannot."""
        bot = self.bot()
        boston = KnownCity("Boston", Position(20, 26), 4, 6)
        cand = [(boston, Position(20, 20), 300.0)]
        with mock.patch.object(campaign, "candidates", return_value=cand), \
                mock.patch.object(campaign, "force_wanted", return_value=2), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                mock.patch.object(bot.log, "important"):
            bot.admit_side()
            self.assertEqual(bot.campaigns, {})                            # Rome makes no shields: no means
            rome = replace(bot.belief.world.cities[0], shields_per_turn=40)
            bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
            bot.admit_side()
            (rec,) = bot.campaigns.values()
            assert rec.operation is not None
            self.assertEqual(rec.operation.target, boston.position)
            self.assertEqual(bot.side_operations(), [rec.operation])
            bot.admit_side()                                               # no second against the same city
            self.assertEqual(len(bot.campaigns), 1)

    def test_a_further_campaign_is_not_begun_where_it_would_be_given_nothing(self) -> None:
        """Worth nothing with what the allocator gives and the yards build: not begun (design section 2)."""
        bot = self.bot()
        boston = KnownCity("Boston", Position(20, 26), 4, 6)
        rome = replace(bot.belief.world.cities[0], shields_per_turn=20)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        nothing = operation.Timing(0, 0.0, 0.0, 0, 0)
        with mock.patch.object(campaign, "candidates", return_value=[(boston, Position(20, 20), 300.0)]), \
                mock.patch.object(campaign, "force_wanted", return_value=2), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                mock.patch.object(bot, "prospect", return_value=nothing), \
                mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                mock.patch.object(bot.log, "important"):
            bot.admit_side()
        self.assertEqual(bot.campaigns, {})

    def test_noise_in_the_shares_does_not_thrash_a_walking_force(self) -> None:
        """Twenty turns of shares noisy by 5 % (about the standard error of a chance simulated PLAN_RUNS 120 times),
        two campaigns near even: a force that has walked for its campaign stays with it - the walk it would throw
        away is worth more than the noise (design section 13). (At 15 % it switched 7 times in 20 turns: noise that
        large wants the smoothing of the design's section 2, operation.smoothed: the next test).)"""
        import random
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        from civ2bot.world import City, UnitOrders
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 3, T(""), 0, 0)
        units = [unit(5, "Legion", 22, 20), unit(6, "Legion", 24, 20), unit(7, "Legion", 22, 22),
                 unit(8, "Legion", 23, 21), unit(10, "Phalanx", 20, 20, UnitOrders.FORTIFIED)]
        a_city, b_city = KnownCity("Nineveh", Position(26, 20), 2, 6), KnownCity("Ur", Position(20, 26), 2, 6)
        b = belief(world(units=units, cities=[rome], known=[a_city, b_city]))
        first = campaign.Campaign("Nineveh", a_city.position, 2, rome.position, Position(25, 20), 2,
                                  campaign.Stage.GATHER, 1, 1, 400.0)
        second = campaign.Campaign("Ur", b_city.position, 2, rome.position, Position(20, 25), 2,
                                   campaign.Stage.GATHER, 1, 1, 400.0)
        rng = random.Random(7)
        previous: dict[int, Assignment] = {}
        aims: list[dict[int, Position | None]] = []
        for _ in range(20):
            noise = {u: rng.uniform(0.95, 1.05) for u in (5, 6, 7, 8)}
            out = allocate(b, GrandStrategy(Posture.CONQUER, 0), previous, campaign=first,
                           attack_shares={u: 200.0 * noise[u] for u in (5, 6, 7, 8)},
                           others=[(second, {u: 200.0 / noise[u] for u in (5, 6, 7, 8)})])
            aims.append({u: out.assignments[u].task.aim for u in (5, 6, 7, 8)})
            # each has walked three turns for the campaign it is on
            previous = {u: replace(a, origin=Position(a.origin.x - 3, a.origin.y)) if u in (5, 6, 7, 8) else a
                        for u, a in out.assignments.items()}
        switches = sum(1 for t in range(1, 20) for u in (5, 6, 7, 8) if aims[t][u] != aims[t - 1][u])
        self.assertLessEqual(switches, 2)

    def test_a_force_short_of_its_strike_holds_the_first_offer(self) -> None:
        """Those tagged keep the first pass's share; an attacker not tagged or offered nothing gets no place."""
        self.assertEqual(operation.held({1: 40.0, 2: 40.0, 3: 40.0, 4: 0.0}, [1, 2, 4, 5]), {1: 40.0, 2: 40.0})
        self.assertEqual(operation.held({1: 40.0}, []), {})

    def test_attackers_are_built_only_toward_a_strike_worth_its_war(self) -> None:
        """b591 s2 Bilbao, under treaty: the broker valued four more Artillery by the chance they add times the city's
        worth (1000), with no regard to the war (C 250-450): built, offered nothing, broken up. The gain is net of
        the war, and nothing where the whole force's strike does not pay for it."""
        self.assertAlmostEqual(operation.built_gain(0.0, 0.3, 1000.0, 0.0, 4), 75.0)
        self.assertEqual(operation.built_gain(0.0, 0.3, 1000.0, 400.0, 4), 0.0)
        self.assertAlmostEqual(operation.built_gain(0.0, 0.6, 1000.0, 400.0, 4), 50.0)
        self.assertAlmostEqual(operation.built_gain(0.5, 0.8, 1000.0, 400.0, 2), 150.0)

    def test_the_force_being_built_is_held_while_it_gathers(self) -> None:
        """The attackers there, too few to strike, hold their share of the force wanted's strike when it pays for its
        war - the nearest `wanted` within the horizon; nothing where it does not, nothing for a build (uid 0)."""
        A = operation.Arrival
        st = KNOWLEDGE.unit(U("Legion"))
        assert st is not None
        force = [A(1, st, 2), A(2, st, 0), A(3, st, operation.HORIZON + 1), A(0, st, 1), A(4, st, 5)]
        # the force of 2 is there in 1 turn (the build at eta 1), of 4 in 5
        D, UP = operation.DISCOUNT, operation.UPKEEP
        self.assertEqual(operation.gathering(force, 300.0, 2), {2: 150.0 * D - UP, 1: 150.0 * D - UP})
        self.assertEqual(operation.gathering(force, 0.0, 2), {})
        four = 75.0 * D ** 5 - 5 * UP
        self.assertEqual(operation.gathering(force, 300.0, 4), {2: four, 1: four, 4: four})

    def test_a_side_strike_now_outbids_a_main_force_far_from_gathered(self) -> None:
        """b677 s1 t282: side Pisae "strike now 248 with 3, odds 0.51" against main Antium gathering a force of 8
        with 3 standing and none built: the gathering share is its strike when the force is there (past the
        horizon), discounted and less the upkeep of the wait, so the side's 83 an attacker now outbids it."""
        A = operation.Arrival
        st = KNOWLEDGE.unit(U("Legion"))
        assert st is not None
        force = [A(1, st, 1), A(2, st, 2), A(3, st, 2)]
        self.assertEqual(operation.gathered_by(force, 8), operation.HORIZON + 1)
        self.assertEqual(operation.gathered_by(force, 2), 2)
        main = operation.gathering(force, 1200.0, 8)
        self.assertLess(max(main.values()), 248.0 / 3)
        self.assertEqual(operation.gathering(force, 100.0, 8), {})     # its wait costs more than the share is worth

    def test_noise_of_15_percent_smoothed_does_not_thrash_a_walking_force(self) -> None:
        """The thrash test at 15 %: 7 switches in 20 turns unsmoothed; the shares smoothed (operation.smoothed) hold
        the force where it walks - and a real change (a share halved) is taken at once."""
        import random
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        from civ2bot.world import City, UnitOrders
        from civ2bot.dev.rules_fixture import T
        self.assertEqual(operation.smoothed({5: 200.0}, {5: 100.0}), {5: 100.0})       # a real change: at once
        self.assertAlmostEqual(operation.smoothed({5: 200.0}, {5: 220.0})[5], 205.0)  # noise: a quarter of it
        self.assertEqual(operation.smoothed({5: 200.0}, {}), {})                         # out of the strike
        rome = City("Rome", Position(20, 20), 3, T(""), 0, 0)
        units = [unit(5, "Legion", 22, 20), unit(6, "Legion", 24, 20), unit(7, "Legion", 22, 22),
                 unit(8, "Legion", 23, 21), unit(10, "Phalanx", 20, 20, UnitOrders.FORTIFIED)]
        a_city, b_city = KnownCity("Nineveh", Position(26, 20), 2, 6), KnownCity("Ur", Position(20, 26), 2, 6)
        b = belief(world(units=units, cities=[rome], known=[a_city, b_city]))
        first = campaign.Campaign("Nineveh", a_city.position, 2, rome.position, Position(25, 20), 2,
                                  campaign.Stage.GATHER, 1, 1, 400.0)
        second = campaign.Campaign("Ur", b_city.position, 2, rome.position, Position(20, 25), 2,
                                   campaign.Stage.GATHER, 1, 1, 400.0)
        rng = random.Random(7)
        previous: dict[int, Assignment] = {}
        aims: list[dict[int, Position | None]] = []
        one: dict[int, float] = {}
        two: dict[int, float] = {}
        for _ in range(20):
            noise = {u: rng.uniform(0.85, 1.15) for u in (5, 6, 7, 8)}
            one = operation.smoothed(one, {u: 200.0 * noise[u] for u in (5, 6, 7, 8)})
            two = operation.smoothed(two, {u: 200.0 / noise[u] for u in (5, 6, 7, 8)})
            out = allocate(b, GrandStrategy(Posture.CONQUER, 0), previous, campaign=first, attack_shares=one,
                           others=[(second, two)])
            aims.append({u: out.assignments[u].task.aim for u in (5, 6, 7, 8)})
            previous = {u: replace(a, origin=Position(a.origin.x - 3, a.origin.y)) if u in (5, 6, 7, 8) else a
                        for u, a in out.assignments.items()}
        switches = sum(1 for t in range(1, 20) for u in (5, 6, 7, 8) if aims[t][u] != aims[t - 1][u])
        self.assertLessEqual(switches, 2)

    def test_a_whole_further_campaign_keeps_its_floor_the_turn_after(self) -> None:
        """The pool thrash's period two (loop pass 529; b1140 s1 Wood Lake "offered over 12, 0, 12, 0" t375-378): the
        floor reads the strike the force wanted makes built (`full_strikes`) from this turn or the last, and the build
        side read it only for a campaign still short. A campaign that stood whole lost its floor the turn after, its
        force left, and the floor came back with the shortfall. Each further campaign's reading is now taken every turn
        (refresh_full_strikes), so the floor stands while the force does."""
        from strategist import strike
        from civ2bot.world import Terrain
        bot = fixtures.WarCostTest().bot(set())
        assert bot.belief is not None
        bot.buildable = {fixtures.T("Legion")}
        here, target = Position(20, 20), Position(26, 20)
        legions = tuple(unit(i, "Legion", 24, 20) for i in range(2, 6))
        bot.belief = belief(replace(bot.belief.world, map=fixtures.land(Terrain.GRASSLAND),
                                    units=bot.belief.world.units + legions,
                                    powers=[ForeignPower(3, VIKINGS, frozenset({Treaty.WAR}), None)]))
        g = strike.Garrison((strike.Defender(fixtures._stats("Warriors", 1, 1, hp=1, cost=10)),) * 2)
        bot.garrisons = lambda: {target: g}                                # type: ignore[method-assign]
        c = campaign.Campaign("Trondheim", target, 3, here, Position(25, 20), 4, campaign.Stage.MARCH, 90, 95,
                              value=500.0)
        bot.campaigns = {7: campaigns.Campaign(7, campaigns.Goal(Kind.CONQUEST, 3),
                                               campaigns.Target(target, "Trondheim", 90), Phase.CLOSE, 90, 90,
                                               operation=c)}
        bot.campaign, bot.slot_campaign = None, None
        # the four stand whole on the campaign: the yards are asked for none, so the build side reads no strike
        bot.assignments = {i: Assignment(i, U("Legion"), Task(TaskKind.ATTACK, c.staging, target, i, target), 300.0,
                                         90, Position(22, 20)) for i in range(2, 6)}
        turn = bot.belief.turn
        bot.strike_gains(c, 4)                                             # read while it was short
        self.assertEqual(bot.full_strikes[target][0], turn)

        def at(t: int) -> None:
            bot.belief = replace(bot.belief, turn=t)
        at(turn + 1)
        bot.refresh_full_strikes()                                         # whole: read all the same
        self.assertEqual(bot.full_strikes[target][0], turn + 1)
        at(turn + 2)
        offers = bot.attack_shares(c)
        self.assertEqual(bot.floors[target][0], turn + 2)                  # the floor stands under the offers
        self.assertTrue(offers)
        # without the reading the turn the campaign stood whole, the floor is gone two turns on
        bot.full_strikes[target] = (turn, bot.full_strikes[target][1])
        bot.side_shares.clear()
        bot.floors.clear()
        at(turn + 3)
        bot.attack_shares(c)
        self.assertNotIn(target, bot.floors)

    def switch_world(self):  # type: ignore[no-untyped-def]
        from civ2bot.world import City, UnitOrders
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(20, 20), 3, T(""), 0, 0)
        units = [unit(5, "Legion", 22, 20), unit(6, "Legion", 24, 20), unit(7, "Legion", 22, 22),
                 unit(8, "Legion", 23, 21), unit(10, "Phalanx", 20, 20, UnitOrders.FORTIFIED)]
        a_city, b_city = KnownCity("Nineveh", Position(26, 20), 2, 6), KnownCity("Ur", Position(20, 26), 2, 6)
        b = belief(world(units=units, cities=[rome], known=[a_city, b_city]))
        first = campaign.Campaign("Nineveh", a_city.position, 2, rome.position, Position(25, 20), 2,
                                  campaign.Stage.GATHER, 1, 1, 400.0)
        second = campaign.Campaign("Ur", b_city.position, 2, rome.position, Position(20, 25), 2,
                                   campaign.Stage.GATHER, 1, 1, 400.0)
        return b, first, second

    def test_offers_swinging_a_few_percent_each_turn_no_longer_move_a_force_standing_still(self) -> None:
        """Two campaigns whose offers to the same four attackers swing 1.5 % either way every turn (3 % apart), a force waiting where
        it stands (no walk to hold it): each turn all four switched (the period-two swing); the switch charge
        (SWITCH_TURNS of the former strike's turn cost) keeps them, and says which it kept (switches_held)."""
        from strategist import operations as ops
        from strategist.strategy import GrandStrategy, Posture
        b, first, second = self.switch_world()
        ids = (5, 6, 7, 8)

        def run(turns_charged: float) -> tuple[int, int]:
            previous: dict[int, Assignment] = {}
            aims: list[dict[int, Position | None]] = []
            held = 0
            with mock.patch.object(ops, "SWITCH_TURNS", turns_charged):
                for turn in range(12):
                    up = 1.015 if turn % 2 else 0.985
                    out = ops.allocate(b, GrandStrategy(Posture.CONQUER, 0), previous, campaign=first,
                                       attack_shares={u: 200.0 * up for u in ids},
                                       others=[(second, {u: 200.0 / up for u in ids})])
                    aims.append({u: out.assignments[u].task.aim for u in ids})
                    held += len(out.switches_held)
                    previous = dict(out.assignments)                    # standing still: no walk made
            return sum(1 for t in range(1, 12) for u in ids if aims[t][u] != aims[t - 1][u]), held
        swung, none_held = run(0.0)
        self.assertGreaterEqual(swung, 4 * 10)                          # every unit, (nearly) every turn
        self.assertEqual(none_held, 0)
        settled, held = run(ops.SWITCH_TURNS)
        self.assertEqual(settled, 0)
        self.assertGreater(held, 0)

    def test_a_unit_kept_by_something_else_than_the_charge_is_not_counted_held(self) -> None:
        """b1155 s2 t397: 9 attackers logged held at "offered 979, charged 30, kept 741" - the charged offer still beat
        what they kept, so the charge did not keep them. Only a unit the charge decided is counted."""
        from strategist import operations as ops
        here, there, at = Position(30, 20), Position(40, 20), Position(20, 20)

        def kept(value: float) -> Assignment:
            return Assignment(5, U("Catapult"), Task(TaskKind.ATTACK, at, aim=here), value, 3, at)
        previous = {5: kept(700.0)}
        self.assertEqual(len(ops.switches_held(previous, {5: kept(960.0)}, {5: (979.0, 30.0, there)})), 1)
        self.assertEqual(ops.switches_held(previous, {5: kept(741.0)}, {5: (979.0, 30.0, there)}), ())
        self.assertEqual(ops.switches_held(previous, {5: kept(990.0)}, {5: (979.0, 30.0, there)}), ())

    def test_a_real_change_still_moves_an_attacker_at_once(self) -> None:
        """The switch charge is small: a much better strike elsewhere (a fifth more), the former strike leaving the unit
        out (its share nothing: the target fell, or the campaign was dropped) move it the same turn."""
        from strategist import operations as ops
        from strategist.strategy import GrandStrategy, Posture
        b, first, second = self.switch_world()
        ids = (5, 6, 7, 8)
        strategy = GrandStrategy(Posture.CONQUER, 0)
        start = ops.allocate(b, strategy, {}, campaign=first, attack_shares={u: 200.0 for u in ids},
                             others=[(second, {u: 150.0 for u in ids})])
        on_first = {u: a for u, a in start.assignments.items()}
        self.assertTrue(all(on_first[u].task.aim == first.target for u in ids))
        better = ops.allocate(b, strategy, on_first, campaign=first, attack_shares={u: 200.0 for u in ids},
                              others=[(second, {u: 240.0 for u in ids})])
        self.assertTrue(all(better.assignments[u].task.aim == second.target for u in ids))
        self.assertEqual(better.switches_held, ())
        gone = ops.allocate(b, strategy, on_first, campaign=None, attack_shares=None,
                            others=[(second, {u: 150.0 for u in ids})])
        self.assertTrue(all(gone.assignments[u].task.aim == second.target for u in ids))
        out_of_it = ops.allocate(b, strategy, on_first, campaign=first, attack_shares={u: 0.0 for u in ids},
                                 others=[(second, {u: 150.0 for u in ids})])
        self.assertTrue(all(out_of_it.assignments[u].task.aim == second.target for u in ids))

    def test_a_further_campaign_is_begun_only_where_its_keeping_measure_keeps_it(self) -> None:
        """l2h t400: Genoa begun at 13 by the candidates' measure and dropped the turn after at -26 by the measure
        it is kept by: the start is vetted by that measure (reconsider)."""
        bot = self.bot()
        rome = replace(bot.belief.world.cities[0], shields_per_turn=20)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        cand = [(KnownCity("Boston", Position(20, 26), 4, 6), Position(20, 20), 13.0)]
        with mock.patch.object(campaign, "candidates", return_value=cand), \
                mock.patch.object(campaign, "force_wanted", return_value=2), \
                mock.patch.object(campaign, "reconsider", return_value=None), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot.log, "important"):
            bot.admit_side()
        self.assertEqual(bot.campaigns, {})

    def test_a_further_campaign_is_begun_only_above_what_a_drop_throws_away(self) -> None:
        """b827 s2 began New York beside the others at worth 17 and dropped it the turn after "0 with 0": a begin must
        be worth more than DROP_TOLL of its force's shields (campaign.drop_waste), which a drop throws away."""
        self.assertAlmostEqual(campaign.drop_waste(4, 30.0), campaign.DROP_TOLL * 120.0)
        self.assertEqual(campaign.drop_waste(-1, 30.0), 0.0)
        bot = self.bot()
        rome = replace(bot.belief.world.cities[0], shields_per_turn=40)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        boston = KnownCity("Boston", Position(20, 26), 4, 6)
        cand = [(boston, Position(20, 20), 300.0)]
        for value, begun in ((17.0, False), (1000.0, True)):
            vetted = replace(op(boston.position, "Boston", campaign.Stage.GATHER), force=2, value=value)
            with mock.patch.object(campaign, "candidates", return_value=cand), \
                    mock.patch.object(campaign, "force_wanted", return_value=2), \
                    mock.patch.object(campaign, "reconsider", return_value=vetted), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "side_holds", return_value=None), \
                    mock.patch.object(bot.log, "important"):
                self.assertLess(17.0, bot.begin_waste(vetted))
                bot.admit_side()
            self.assertEqual(bool(bot.campaigns), begun)


class BloodlustWarTest(unittest.TestCase):
    """The user (2026-11-16): under bloodlust the conquest is the only win - a war that can be won is begun, one that
    cannot is not, and a war under way may keep a second waiting; total peace is not kept while a target can be
    taken. b885, b903 and b904 priced a war's whole entry (the treaty, the senate's revolution and government, the war
    on the victory's scale) against one rival city's share and kept the peace for hundreds of turns."""

    def bot(self, defence: "dict[int, float] | None" = None):  # type: ignore[no-untyped-def]
        from types import SimpleNamespace
        bot = fixtures.WarCostTest().bot(set())
        bot.p.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=True, difficulty=3, map_area=4000))
        bot.campaign = None
        bot.campaigns = {}
        bot.timing_for = lambda c: None                                    # type: ignore[method-assign]
        # b904 t550: a strong realm (every advance; our attack outclasses them) in Democracy, bound by peace to two
        # neighbours: a rival city's victory share 581, the senate's price 59633 (revolution + 20 turns of
        # Democracy's margin over Communism); b903: the war on the victory's scale 218000-262000
        bot.breach = lambda: {3: 1.0, 4: 1.0}                              # type: ignore[method-assign]
        bot.prizes = lambda: {k.position: 581.0 for k in bot.belief.world.known_cities}   # type: ignore[method-assign]
        bot.favour = dict                                                  # type: ignore[method-assign]
        bot.senate_price = lambda: 59633.0                                 # type: ignore[method-assign]
        bot.war_bills = lambda target=None, leaving=None, alone=False: {3: 218000.0, 4: 262000.0}  # type: ignore[method-assign]
        if defence is not None:
            bot.defence_seen = lambda: defence                             # type: ignore[method-assign]
        return bot

    def plan(self, bot, exclude: frozenset[Position] = frozenset()):  # type: ignore[no-untyped-def]
        bot.entry_read = (-1, None)
        return campaign.plan(bot.belief, {}, {}, bot.favour(), bot.breach(), bot.prizes(), 0, bot.arms(),
                             bot.war_bills(), exclude=exclude)

    def test_b904_a_strong_democracy_begins_the_war_it_can_win(self) -> None:
        bot = self.bot()
        self.assertTrue(bot.conquest_mandate())
        strategy, bot.strategy = bot.strategy, None
        self.assertIsNone(bot.conquest_entry())                             # a bot just started: read again, not kept
        bot.strategy = strategy
        entry = bot.conquest_entry()
        assert entry is not None
        self.assertEqual(entry.target.name, "Trondheim")                    # the cheaper war of the two
        self.assertAlmostEqual(entry.cost, campaign.TREATY_BREAK + 59633.0 + 218000.0)
        self.assertGreaterEqual(entry.odds, campaign.WINNABLE_ODDS)
        planned = self.plan(bot)
        assert planned is not None
        self.assertEqual(planned.city, "Trondheim")
        self.assertAlmostEqual(planned.value, entry.worth)                  # its entry the conquest's, not the city's
        self.assertEqual(planned.war, 0.0)
        # the dearer war still pays what it costs beyond the cheapest: the costs order which war comes first
        accounts: list = []
        campaign.candidates(bot.belief, {}, {}, {}, bot.breach(), bot.prizes(), 0, bot.arms(), bot.war_bills(),
                            accounts=accounts)
        boston = next(t for k, t in accounts if k.name == "Boston")
        self.assertAlmostEqual(boston["waived"], entry.cost)
        self.assertLess(boston["worth"], -40000.0)
        # kept on the measure it was begun by, and the go-ahead to break the peace given
        kept = campaign.reconsider(planned, bot.belief, frozenset(), {}, {}, {}, bot.breach(), bot.prizes(), 0,
                                   arms=bot.arms(), war=bot.war_bills(), margin=0.0)
        assert kept is not None
        self.assertEqual(kept.target, planned.target)
        self.assertGreater(kept.value, 0.0)
        bot.campaign = planned
        self.assertGreater(bot.attack_worth(fixtures.VIKINGS), 0.0)
        with mock.patch.object(bot.log, "info") as info:
            bot.say_conquest_war(planned)
            self.assertEqual(info.call_args.kwargs["decision"], campaign.ConquestWar.BEGUN.value)
            self.assertEqual(info.call_args.kwargs["city"], "Trondheim")
            bot.say_conquest_war(None)
            self.assertEqual(info.call_args.kwargs["decision"], campaign.ConquestWar.KEPT.value)
            self.assertIsNone(info.call_args.kwargs["refused"])
            # L4: no campaign kept and a winnable entry - where the vet stopped each one it tried is said with it
            bot.campaign = None
            refused = (campaign.Refused("Trondheim", campaign.Refusal.PROSPECT, "0 attackers would go to it"),
                       campaign.Refused("", campaign.Refusal.NO_PLAN))
            bot.say_conquest_war(None, refused)
            self.assertEqual(info.call_args.kwargs["decision"], campaign.ConquestWar.NOT_FIELDED.value)
            self.assertEqual(info.call_args.kwargs["refused"], [{"city": "Trondheim", "refusal": "prospect",
                                                                 "why": "0 attackers would go to it"},
                                                                {"city": "", "refusal": "no plan", "why": ""}])
            self.assertIn("Trondheim: prospect (0 attackers would go to it) | no plan", info.call_args.args[1])

    def test_b924_the_vet_charges_the_war_the_campaign_pays(self) -> None:
        """b924 s1 t42-214: Little Bighorn winnable (odds 0.77-0.95), its strike worth ~11000 with the yards' force,
        but the vet's trial held it to the whole war (~22000) its entry waives - no trial, 170 turns "not fielded"."""
        bot = self.bot()
        planned = self.plan(bot)
        assert planned is not None
        strike = operation.Timing(5, 5000.0, 0.0, 0, 4)              # far below the 218000 war the entry waives
        with mock.patch.object(bot, "prospect", return_value=strike), \
                mock.patch.object(bot, "_reckon", return_value=None), \
                mock.patch.object(bot, "_trial_force", return_value=frozenset({7})):
            bot.entry_read = (-1, None)
            self.assertEqual(bot._given(planned, True), frozenset({7}))

    def test_a_refusal_by_the_trial_is_told_with_the_best_assault_that_has_attackers(self) -> None:
        bot = self.bot()
        planned = self.plan(bot)
        assert planned is not None
        nobody = operation.Timing(0, 0.0, 0.0, 0, 0)
        for near, told in ((None, "strike 0 (no force on its way) - war 0"),
                           (operation.Assault(6, -45.0, 3, 0.04), "strike 0 (no force on its way; the best assault with any "
                                                                  "in it -45 with 3 in 6, taken 4%) - war 0")):
            with mock.patch.object(bot, "prospect", return_value=replace(nobody, manned=near)), \
                    mock.patch.object(campaign, "war_charged", return_value=0.0), \
                    mock.patch.object(bot, "_trial_force", return_value=frozenset({7})) as trial:
                self.assertIsNone(bot._given(planned, True))
            trial.assert_not_called()
            self.assertEqual(bot.not_given_why, told)

    def test_b1158_no_campaign_where_no_attacker_would_go_and_none_can_be_built(self) -> None:
        """b1158 s1 t22/t45: sneaks on Madrid begun on "0 attackers would go to it" with no attacker buildable - the
        prospect unreckoned, the worth kept whole - and dropped for stalling 17-21 turns later."""
        bot = self.bot()
        planned = self.plan(bot)
        assert planned is not None
        with mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot, "_reckon", return_value=None), \
                mock.patch.object(bot, "_trial_force", return_value=frozenset()):
            with mock.patch.object(bot, "our_attack", return_value=0.0):
                self.assertIsNone(bot._given(planned, True))
                self.assertEqual(bot.not_given_why, "no attacker would go to it and none can be built")
            with mock.patch.object(bot, "our_attack", return_value=3.0):
                self.assertEqual(bot._given(planned, True), frozenset())   # the yards may still build the force
        with mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot, "_reckon", return_value=None), \
                mock.patch.object(bot, "_trial_force", return_value=frozenset({7})), \
                mock.patch.object(bot, "our_attack", return_value=0.0):
            self.assertEqual(bot._given(planned, True), frozenset({7}))    # an attacker of ours goes all the same

    def test_l4a_the_vet_account_names_the_force_reckoned(self) -> None:
        """l4a t166-176: every vet read "strike 0 (no force on its way)" - the account says whether no attacker was
        reckoned at all (too far, short of shields) or those reckoned were only too weak."""
        legion = KNOWLEDGE.unit(U("Legion"))
        assert legion is not None
        f = berserk.Force((operation.Arrival(0, legion, 4, source=operation.Source.BUILT),
                           operation.Arrival(0, legion, 9, source=operation.Source.BOUGHT)),
                          Position(20, 20), False, 3, 0, {}, 15.0)
        self.assertEqual(berserk.force_account(f, berserk.Means(gold=40, cheapest=(20, 1), income=7), 0.5),
                         "force 2 by t4-9 (standing 0, bought 1, built 1), reach 3, overland; "
                         "cheapest 20 shields, gold 40, income 7, left 0.50")
        none = berserk.Force((), None, False, None, 0, {}, 0.0)
        self.assertEqual(berserk.force_account(none, berserk.Means()),
                         "force 0 (standing 0, bought 0, built 0), reach None, no staging; "
                         "cheapest none buildable, gold 0, income 0, left 1.00")

    def test_b917_the_entry_is_not_halved_by_the_campaign_it_begins(self) -> None:
        """b917 s3 t343-344 (and b924 s1 t38-39): San Francisco begun at an entry of 74271, the entry read 38517 the
        turn after - its war shared with the campaign just begun - while that campaign's keep charged its war whole
        (war_bills of its own target): dropped at age 1 at "war 38397". The entry is the war as the first campaign on
        the people begins it."""
        from strategist.bot import StrategistBot
        bot = self.bot()
        bot.war_bills = StrategistBot.war_bills.__get__(bot)                  # type: ignore[method-assign]
        bot.war_costs = lambda: {3: 218000.0, 4: 262000.0}                 # type: ignore[method-assign]
        bot.victory_sharers = dict                                         # type: ignore[method-assign]
        bot.side_operations = list                                         # type: ignore[method-assign]
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset()) for p in bot.belief.world.powers)))   # (the word: 1, no treaty)
        bot.breach = dict                                                  # type: ignore[method-assign]
        planned = self.plan(bot)
        assert planned is not None
        before = bot.conquest_entry()
        assert before is not None
        bot.campaign = planned                                             # begun, its war not yet on
        bot.entry_read = (-1, None)
        after = bot.conquest_entry()
        assert after is not None
        self.assertAlmostEqual(after.cost, before.cost)
        kept = campaign.reconsider(planned, bot.belief, frozenset(), {}, {}, {}, bot.breach(), bot.prizes(), 0,
                                   arms=bot.arms(), war=bot.war_bills(planned.target), margin=0.0)
        assert kept is not None
        self.assertEqual(kept.target, planned.target)
        self.assertGreater(kept.value, 0.0)

    def test_the_senate_that_forbids_the_conquest_is_left(self) -> None:
        """b904: Democracy 2622 a turn over Communism, charged "war 17" for the conquest - the senate was never left.
        Its war overruled, the senate costs what the realm makes a turn: the realm leaves it for Communism."""
        from strategist import government
        from strategist.value import Weights
        from civ2bot.world import Government
        known = {Government.MONARCHY, Government.COMMUNISM, Government.DEMOCRACY}
        p = government.Polity(Government.DEMOCRACY, 77, 2400.0, 900.0, 60, war=17.0, breaking=True,
                              since_revolution=200)
        w = Weights()
        self.assertIs(government.choose(known, p, w)[0], Government.DEMOCRACY)
        overruled = government.conquest_overruled(p, w)
        self.assertTrue(overruled.breaking)
        self.assertAlmostEqual(overruled.war, government.value(Government.DEMOCRACY, replace(p, war=0.0), w))
        self.assertIsNot(government.choose(known, overruled, w)[0], Government.DEMOCRACY)

    def test_h209_is_off_unless_set(self) -> None:
        """H209 retired off as a bulk arm: no salt draws it, its variable still sets it on for a lab."""
        from strategist.experiments import Experiment, arm_of
        self.assertFalse(arm_of(Experiment.H209, {}))
        self.assertEqual({arm_of(Experiment.H209, {"CIV2BOT_AB_SALT": str(n)}) for n in range(20)}, {False})
        self.assertTrue(arm_of(Experiment.H209, {"CIV2BOT_SENATE_DELIVERY": "on"}))

    def test_h209_the_senates_war_price_is_what_the_war_delivers(self) -> None:
        """H209: 41 seats kept a government without a senate at t300 for a war term of a median 401 a turn (on 28 the
        conquest's mandate, all the realm makes) and took 0.22 cities each in fifty turns. The price is the share the
        war has earned: our captures over our last campaign turns against a city each CAMPAIGN_TURNS."""
        from strategist import experiments, government
        from strategist.value import Weights
        from civ2bot.world import Government
        d = campaign.senate_delivery
        prior = campaign.DELIVERY_PRIOR
        self.assertEqual(d([], [], 300, 20), 1.0)                          # no campaign of late: nothing read
        self.assertEqual(d(range(250, 300), [], 300, 0), 1.0)
        fifty = range(250, 300)
        self.assertAlmostEqual(d(fifty, [], 300, 20), prior / (2.5 + prior))      # fifty turns, none taken
        self.assertAlmostEqual(d(fifty, [260, 280], 300, 20), (2 + prior) / (2.5 + prior))
        self.assertEqual(d(fifty, [255, 260, 270, 290], 300, 20), 1.0)    # at most the whole price
        # the last DELIVERY_TURNS campaign turns, however spread: a capture before them is not theirs ...
        spread = list(range(160, 190)) + list(range(240, 270))              # sixty turns: the last fifty from t170
        self.assertAlmostEqual(d(spread, [165], 300, 20), (0 + prior) / (campaign.DELIVERY_TURNS / 20 + prior))
        self.assertAlmostEqual(d(spread, [175], 300, 20), (1 + prior) / (campaign.DELIVERY_TURNS / 20 + prior))
        # ... and none beyond DELIVERY_REACH: a senate kept long after a war that took nothing pays it whole again
        self.assertEqual(d(range(100, 150), [], 100 + campaign.DELIVERY_REACH + 50, 20), 1.0)
        # the conquest's mandate at that share: b904's Democracy, its war having taken nothing, is kept
        known = {Government.MONARCHY, Government.COMMUNISM, Government.DEMOCRACY}
        p = government.Polity(Government.DEMOCRACY, 77, 2400.0, 900.0, 60, war=17.0, breaking=True,
                              since_revolution=200)
        w = Weights()
        share = prior / (2.5 + prior)
        overruled = government.conquest_overruled(p, w, share)
        self.assertAlmostEqual(overruled.war, government.value(Government.DEMOCRACY, replace(p, war=0.0), w) * share)
        self.assertIs(government.choose(known, overruled, w)[0], Government.DEMOCRACY)
        # the bot: the arm reads its own records; off it, the whole price
        bot = self.bot()
        bot.war_delivery = campaign.WarDelivery(tuple(range(bot.belief.turn - 50, bot.belief.turn)))
        bot.experiments = experiments.Arms(frozenset())
        self.assertEqual(bot.senate_delivery(), 1.0)
        bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H209}))
        self.assertAlmostEqual(bot.senate_delivery(), share)

    def test_h209_rev2_a_city_taken_adds_to_the_share_and_the_record_outlives_a_restart(self) -> None:
        """L137 (rev 1): the record lived in the process alone (a bot started on a save, or restarted, read the share
        from 1 again), and a short window was read against itself - one small city taken nine campaign turns into a
        war (Umfolozi, bought) made the share 1 for the rest of the window. Rev 2 always reads the whole window, the
        campaign turns not yet read in it counted delivered, and keeps the record in the bot's memory."""
        import tempfile
        from pathlib import Path
        from civ2bot.botkit import BotMemory
        from strategist import experiments
        d = campaign.senate_delivery
        prior = campaign.DELIVERY_PRIOR
        whole = campaign.DELIVERY_TURNS / 20 + prior                        # the window's expectation, with the prior
        # a war just begun: the share falls from 1 as campaign turns pass with nothing taken ...
        shares = [d(range(300 - n, 300), [], 300, 20) for n in (1, 10, 25, 50)]
        self.assertEqual(shares, sorted(shares, reverse=True))
        self.assertAlmostEqual(d(range(291, 300), [], 300, 20), (0 + 41 / 20 + prior) / whole)
        # ... and a city taken adds one over the whole window's expectation - not the share made whole
        nine = d(range(291, 300), [], 300, 20)
        fifty = d(range(250, 300), [], 300, 20)
        self.assertAlmostEqual(d(range(250, 300), [299], 300, 20) - fifty, 1 / whole)
        self.assertLess(d(range(250, 300), [299], 300, 20), 1.0)
        self.assertAlmostEqual(min(1.0, nine + 1 / whole), d(range(291, 300), [299], 300, 20))
        self.assertLess(d(range(270, 300), [299], 300, 20), 1.0)           # one city in thirty turns: a share
        # the typed record: a campaign turn once a turn, kept DELIVERY_REACH turns
        r = campaign.WarDelivery().under_way(100).under_way(100).took(100).under_way(101)
        self.assertEqual(r, campaign.WarDelivery((100, 101), (100,)))
        self.assertEqual(r.under_way(100 + campaign.DELIVERY_REACH).campaign_turns, (101, 100 + campaign.DELIVERY_REACH))
        self.assertAlmostEqual(r.share(101, 20), d((100, 101), (100,), 101, 20))
        # the record survives a restart: remembered with the bot, recalled by a new one (the plain fixture: this
        # class's bot holds lambdas, which a memory cannot keep)
        bot = fixtures.WarCostTest().bot(set())
        turn = bot.belief.turn
        bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H209}))
        bot.war_delivery = campaign.WarDelivery(tuple(range(turn - 50, turn)), (turn - 3,))
        share = bot.senate_delivery()
        self.assertAlmostEqual(share, (1 + prior) / whole)
        with tempfile.TemporaryDirectory() as folder:
            bot.memory = BotMemory(Path(folder) / "memory.pickle")
            bot.remember()
            self.assertTrue((Path(folder) / "memory.pickle").is_file())
            again = fixtures.WarCostTest().bot(set())
            again.experiments = bot.experiments
            again.memory = BotMemory(Path(folder) / "memory.pickle")
            self.assertAlmostEqual(again.senate_delivery(), 1.0)          # nothing read yet
            again.recall()
            self.assertEqual(again.war_delivery, bot.war_delivery)
            self.assertAlmostEqual(again.senate_delivery(), share)
            # a memory rev 1 wrote: its two lists read into the record
            state = BotMemory(Path(folder) / "memory.pickle").recall()
            assert isinstance(state, dict)
            del state["war_delivery"]
            state["campaign_turns"], state["taken_turns"] = list(range(turn - 50, turn)), [turn - 3]
            BotMemory(Path(folder) / "memory.pickle").remember(state)
            old = fixtures.WarCostTest().bot(set())
            old.experiments = bot.experiments
            old.memory = BotMemory(Path(folder) / "memory.pickle")
            old.recall()
            self.assertEqual(old.war_delivery, bot.war_delivery)
            self.assertFalse(hasattr(old, "taken_turns"))

    def test_h209_every_city_we_take_counts_toward_the_delivery(self) -> None:
        """H209: a capture of ours (CITYCAPTURE naming no power we know as the captor) and a revolt our agent bought -
        whose CITYCAPTURE ("Babylonians liberate Telloh.", b099 s2 t282) is one of the agent's reports, never a notice
        of the turn - both raise the share the senate's war price is charged at."""
        from types import SimpleNamespace
        from strategist import experiments
        from civ2bot.espionage import Mission, MissionResult, Payment, Price, PriceChoice
        from civ2bot.events import CityCaptured
        from civ2bot.world import Town
        from civ2bot.words import Section
        prior = campaign.DELIVERY_PRIOR
        bot = self.bot()
        bot.log = mock.MagicMock()
        turn = bot.belief.turn
        bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H209}))
        bot.war_delivery = campaign.WarDelivery(tuple(range(turn - 50, turn)))
        self.assertAlmostEqual(bot.senate_delivery(), prior / (2.5 + prior))
        us = People(21, "Babylonians", "Babylonian", "Hammurabi", 0, 0, 0)
        self.assertIsNone(bot.belief.world.power_of(us))
        bot._note(SimpleNamespace(topic="CITYCAPTURE",                    # type: ignore[arg-type]
                                  event=CityCaptured("CITYCAPTURE", Town("Larsa", Position(40, 40)), us, None, 177)))
        self.assertEqual(bot.war_delivery.taken_turns, (turn,))
        self.assertIn(Position(40, 40), bot.taken_by_us)
        self.assertAlmostEqual(bot.senate_delivery(), (1 + prior) / (2.5 + prior))
        # the revolt bought: the city's capture comes among the agent's reports
        city = bot.belief.world.known_cities[0]
        agent = unit(7, "Diplomat", city.position.x - 1, city.position.y)
        bot.treasury = 5000
        bot.answer_pending = lambda: None                                  # type: ignore[method-assign]
        bot.betrayal_partner = lambda civ: None                            # type: ignore[method-assign]
        bot.riot_before_buy = lambda a, t, cost: False                     # type: ignore[method-assign]
        price = Price(Town(city.name, city.position), None, None, 68, (PriceChoice(Payment.INCITE, "Incite revolt"),))
        liberated = MissionResult(Mission.INCITE, "Babylonians liberate Telloh.  19 gold pieces plundered.", False, False,
                                  reports=(Section.CITYCAPTURE,))
        failed = replace(liberated, outcome="", reports=())
        task = Task(TaskKind.SUBVERT, city.position)
        with mock.patch.object(type(bot.belief), "at_war_with", return_value=True):
            for result in (failed, liberated):
                bot.p.espionage = mock.MagicMock(price_of=mock.MagicMock(return_value=price),
                                                 accept=mock.MagicMock(return_value=result))
                bot._subvert(agent, task)
        self.assertEqual(bot.war_delivery.taken_turns, (turn, turn))       # the failed revolt took nothing
        self.assertIn(city.position, bot.taken_by_us)
        self.assertAlmostEqual(bot.senate_delivery(), (2 + prior) / (2.5 + prior))

    def test_b910_a_senate_forecloses_the_conquest_at_war_and_between_wars(self) -> None:
        """b910: Democracy taken mid-war at "war 24" and again between campaigns at "war 25" - four anarchies in 80
        turns. Under bloodlust a senate is charged the conquest whenever the realm has a war to fight."""
        bot = self.bot()
        self.assertTrue(bot.war_winnable_peoples())
        self.assertTrue(bot.senate_forecloses())                           # between wars, one winnable
        americans_at_war = tuple(replace(p, treaties=frozenset({Treaty.WAR})) if p.civ == 4 else p
                                 for p in bot.belief.world.powers)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=americans_at_war))
        bot.campaign = replace(op(Position(20, 26), "Boston"), owner=4)
        self.assertIsNotNone(bot.war_under_way())
        self.assertFalse(bot.conquest_mandate())
        self.assertTrue(bot.senate_forecloses())                           # mid-war
        # no war to fight - none winnable, no campaign: a senate is the realm's to choose
        quiet = self.bot(defence={3: 9.0, 4: 9.0})
        quiet.belief = belief(world(cities=list(quiet.belief.world.cities), units=list(quiet.belief.world.units),
                                    powers=list(quiet.belief.world.powers),
                                    known=list(quiet.belief.world.known_cities)
                                    + [KnownCity("Bergen", Position(30, 24), 3, 6),
                                       KnownCity("York", Position(16, 30), 4, 6)], turn=100))
        self.assertFalse(quiet.senate_forecloses())

    def test_a_war_that_cannot_be_won_is_not_begun(self) -> None:
        # a people that outnumbers and outguns us: no war of the conquest's entry, whatever its cities' odds
        self.assertFalse(campaign.war_winnable(1, 2, 1.0, 4.0, 9.0))
        self.assertTrue(campaign.war_winnable(1, 2, 1.0, 4.0, 3.0))       # outgunned by us
        self.assertTrue(campaign.war_winnable(77, 29, 1.0, 4.0, 9.0))     # outnumbered by us
        self.assertFalse(campaign.war_winnable(77, 40, 2.0, 4.0, 9.0))    # ... but far ahead of us in advances
        self.assertFalse(campaign.war_winnable(77, 0, 1.0, 4.0, 1.0))     # no city of theirs known
        # the test that held, said on the BLOODLUST WAR line (b1022 t395: the 3.6x-stronger Zulus by arms alone)
        self.assertIs(campaign.winnable_by(77, 29, 1.0, 4.0, 1.0), campaign.WinnableBy.CITIES)
        self.assertIs(campaign.winnable_by(5, 18, 1.0, 4.0, 3.0), campaign.WinnableBy.ARMS)
        self.assertIsNone(campaign.winnable_by(1, 2, 1.0, 4.0, 9.0))
        said = self.bot()
        with mock.patch.object(said.log, "info") as info:
            said.say_conquest_war(None)
            winnable = info.call_args.kwargs["winnable"]
        self.assertEqual({w["owner"] for w in winnable}, set(said.war_winnable_peoples()))
        self.assertTrue(all(w["by"] in {b.value for b in campaign.WinnableBy} for w in winnable))
        self.assertEqual(info.call_args.kwargs["ours"], len(said.belief.world.cities))
        bot = self.bot(defence={3: 9.0, 4: 9.0})
        bot.belief = belief(world(cities=list(bot.belief.world.cities), units=list(bot.belief.world.units),
                                  powers=list(bot.belief.world.powers),
                                  known=list(bot.belief.world.known_cities)
                                  + [KnownCity("Bergen", Position(30, 24), 3, 6), KnownCity("York", Position(16, 30), 4, 6)],
                                  turn=100))
        self.assertEqual(bot.war_winnable_peoples(), frozenset())
        self.assertIsNone(bot.conquest_entry())
        self.assertEqual(bot.arms().entry, {})
        self.assertIsNone(self.plan(bot))
        with mock.patch.object(bot.log, "info") as info:
            bot.say_conquest_war(None)
            self.assertEqual(info.call_args_list[0].kwargs["decision"], campaign.ConquestWar.NONE_WINNABLE.value)
            # (H154: none winnable says the sweep of our lands on both arms)
            self.assertTrue(info.call_args_list[-1].args[1].startswith("H154 sweep"))
        # a target the force cannot take opens no war, however cheap its entry
        terms = {"gain": 700.0, "cost": 70.0, "toll": 0.0, "treaty": 60.0, "war": 100.0}
        k = KnownCity("Trondheim", TRONDHEIM, 3, 6)
        self.assertIsNone(campaign.conquest_entry([(k, {**terms, "odds": campaign.WINNABLE_ODDS - 0.01})], {3}))
        self.assertIsNone(campaign.conquest_entry([(k, {**terms, "odds": 0.9, "cost": 800.0})], {3}))  # worth nothing
        self.assertIsNone(campaign.conquest_entry([(k, {**terms, "odds": 0.9})], {4}))                 # not winnable
        found = campaign.conquest_entry([(k, {**terms, "odds": 0.9})], {3})
        assert found is not None
        self.assertAlmostEqual(found.cost, 160.0)

    def test_the_next_war_the_attackers_are_kept_for(self) -> None:
        # H153: the wars we are in first, then the cheapest new war the war step would enter; none where neither
        terms = {"gain": 700.0, "cost": 70.0, "toll": 0.0, "odds": 0.9, "worth": 300.0, "wanted": 6.0}
        bergen = KnownCity("Bergen", Position(30, 24), 3, 6)
        york = KnownCity("York", Position(16, 30), 4, 6)
        oslo = KnownCity("Oslo", Position(32, 20), 3, 4)
        accounts = [(bergen, {**terms, "treaty": 60.0, "war": 100.0, "wanted": 7.0}),
                    (york, {**terms, "treaty": 0.0, "war": 0.0, "worth": 200.0, "wanted": 5.0})]
        at_war = campaign.next_war(accounts, {4}, frozenset(), {3, 4}, busy=True)
        assert at_war is not None
        self.assertEqual((at_war.target, at_war.wanted, at_war.at_war), (york, 5, True))
        # a target a campaign already goes for is not the next war: busy with it, no new one is kept for
        self.assertIsNone(campaign.next_war(accounts, {4}, frozenset({york.position}), {3, 4}, busy=True))
        # at total peace the cheapest entry (conquest_entry) - only of a winnable people, only one worth beginning
        new = campaign.next_war(accounts + [(oslo, {**terms, "treaty": 60.0, "war": 500.0})], set(), frozenset(),
                                {3}, busy=False)
        assert new is not None
        self.assertEqual((new.target, new.wanted, new.at_war), (bergen, 7, False))
        self.assertIsNone(campaign.next_war([(bergen, {**terms, "treaty": 60.0, "war": 100.0, "worth": -5.0})],
                                            set(), frozenset(), {3}, busy=False))
        self.assertIsNone(campaign.next_war(accounts[:1], set(), frozenset(), {4}, busy=False))

    def test_the_attackers_kept_for_the_wars_are_the_tagged_the_free_and_the_nearest(self) -> None:
        # H153: (id, tagged, free to keep, distance): the tagged first, then those that cost nothing, then the nearest
        fighters = [(1, False, False, 9.0), (2, True, False, 30.0), (3, False, True, 20.0), (4, False, False, 2.0),
                    (5, False, False, 2.0)]
        self.assertEqual(operations.kept_for_wars(fighters, 3), frozenset({2, 3, 4}))
        self.assertEqual(operations.kept_for_wars(fighters, 0), frozenset())
        self.assertEqual(operations.kept_for_wars(fighters, 9), frozenset({1, 2, 3, 4, 5}))

    def test_a_war_under_way_keeps_a_second_one_waiting(self) -> None:
        bot = self.bot()
        americans_at_war = tuple(replace(p, treaties=frozenset({Treaty.WAR})) if p.civ == 4 else p
                                 for p in bot.belief.world.powers)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=americans_at_war))
        boston = Position(20, 26)
        bot.campaign = replace(op(boston, "Boston"), owner=4)
        self.assertIs(bot.war_under_way(), bot.campaign)
        self.assertFalse(bot.conquest_mandate())
        self.assertEqual(bot.arms().entry, {})
        self.assertIsNone(self.plan(bot, exclude=frozenset({boston})))    # the Vikings' war waits
        with mock.patch.object(bot.log, "info") as info:
            bot.say_conquest_war(None)
            self.assertEqual(info.call_args.kwargs["decision"], campaign.ConquestWar.BUSY.value)
        # no campaign running while the war goes on: the war on already is the cheapest entry, nothing waived
        bot.campaign = None
        self.assertTrue(bot.conquest_mandate())
        entry = bot.conquest_entry()
        assert entry is not None
        self.assertEqual((entry.target.name, entry.cost), ("Boston", 0.0))
        again = self.plan(bot)
        assert again is not None
        self.assertEqual(again.city, "Boston")
        # the war paused: the next is the conquest's to begin, the cheaper of the two
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, powers=tuple(
            replace(p, treaties=frozenset({Treaty.PEACE})) for p in bot.belief.world.powers)))
        nxt = self.plan(bot)
        assert nxt is not None
        self.assertEqual(nxt.city, "Trondheim")


class AllyAttritionTest(unittest.TestCase):
    """The target's allies attack the force: in the odds of the strike, not a war cost (the user, 2026-10-26; h9o
    t411-413: the Spanish came in by their alliance after the break and killed 15 of the force beside Delhi)."""

    def test_the_force_is_thinned_by_the_turns_it_stands_out(self) -> None:
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        standing = tuple(operation.Arrival(i, cannon, 0) for i in range(1, 11))
        self.assertEqual(operation.thinned(standing, 0, 0.5), standing)               # the strike now: all go in
        self.assertEqual(len(operation.thinned(standing, 1, 0.2)), 8)
        self.assertEqual(len(operation.thinned(standing, 3, 0.2)), 5)                 # 10 x 0.8^3
        built = (operation.Arrival(0, cannon, 3, source=operation.Source.BUILT),)
        kept = operation.thinned(standing[:1] + built, 3, 0.5)
        self.assertEqual(kept, built)                                                 # the one out longest is lost first

    def test_a_war_that_thins_the_force_strikes_sooner_with_lower_odds(self) -> None:
        from strategist import strike
        from tests.test_strategist import _stats
        cannon = _stats("Cannon", 8, 1, hp=2, cost=40, moves=1)
        g = strike.Garrison((strike.Defender(_stats("Musketeers", 3, 3, cost=30)),) * 4)
        force = tuple(operation.Arrival(i, cannon, 0) for i in range(1, 5)) \
            + tuple(operation.Arrival(i, cannon, 3) for i in range(5, 13))
        calm = operation.decide(g, force, 100000.0, horizon=15)
        harried = operation.decide(g, force, 100000.0, horizon=15, attrition=0.5)
        self.assertEqual(calm.when, 3)
        self.assertLess(harried.ready_best, calm.ready_best)
        self.assertLessEqual(harried.taken, calm.taken)
        self.assertIn("lost a turn", str(harried))

    def test_the_targets_ally_is_in_the_war_side_at_its_chance_known_or_unseen(self) -> None:
        from strategist import war
        known = fixtures.WarCostTest().bot({(3, 4)})
        self.assertEqual(known.war_side(3)[3], 1.0)
        self.assertAlmostEqual(known.war_side(3)[4], war.ALLY_JOINS)
        unseen = fixtures.WarCostTest().bot(set())                       # no report read: any alliance may be
        self.assertAlmostEqual(unseen.war_side(3)[4], war.UNSEEN_ALLY * war.ALLY_JOINS)

    def test_the_allys_attackers_beside_the_force_add_to_its_loss(self) -> None:
        from civ2bot.world import SightedUnit
        from strategist.operations import Assignment, Task, TaskKind
        bot = fixtures.WarCostTest().bot({(3, 4)})
        target = TRONDHEIM
        ours = [unit(10 + i, "Catapult", 24, 20) for i in range(4)]
        armor = [SightedUnit(U("Legion"), Position(23, 21), 4, False, 0) for _ in range(3)]
        b = bot.belief
        bot.belief = fixtures.belief(world(cities=b.world.cities, units=list(b.world.units) + ours,
                                           powers=b.world.powers, known=b.world.known_cities, sighted=armor,
                                           turn=100))
        for u in ours:
            bot.assignments[u.id] = Assignment(u.id, u.kind, Task(TaskKind.ATTACK, target, target, aim=target), 1.0, 100,
                                               u.position)
        bot.garrisons = lambda: {}                                       # type: ignore[method-assign]
        alone, worth = bot.side_loss(target, 3, {3: 1.0}, 2, 2)
        allied, _ = bot.side_loss(target, 3, {3: 1.0, 4: 0.9}, 2, 2)
        self.assertEqual(alone, 0.0)                                     # the Vikings have nobody near
        self.assertGreater(allied, 0.0)                                  # the Americans' Legions strike for them
        self.assertLessEqual(allied, worth)
        self.assertGreater(bot.side_attrition(target, 3), 0.0)
        self.assertGreater(bot.passage_prices(target, 3, 3, operation.DRIFT)[4], 0.0)


class WayLineTest(unittest.TestCase):
    def test_the_way_line_sets_the_fight_against_the_way_round(self) -> None:
        """The user (2026-11-27): the choice between fighting through and going round, with both costs, on a typed
        line once a turn and target - Catapults against a line of Viking Phalanxes across the land fight through."""
        from civ2bot.world import SightedUnit
        bot = fixtures.WarCostTest().bot(set())
        b = bot.belief
        assert b is not None
        line = [SightedUnit(U("Phalanx"), Position(23, y), 3, False, 0) for y in range(1, fixtures.HEIGHT, 2)]
        bot.belief = fixtures.belief(world(cities=b.world.cities, units=[unit(50, "Catapult", 16, 20)],
                                           powers=b.world.powers, known=b.world.known_cities, sighted=line, turn=100))
        c = op()
        ways = bot.belief.travel(c.target, 60.0, free=frozenset({c.owner}))
        with mock.patch.object(bot.log, "info") as info:
            bot._say_way(c, ways, 60.0)
            bot._say_way(c, ways, 60.0)                                  # once a turn
        self.assertEqual(info.call_count, 1)
        kw = info.call_args.kwargs
        self.assertEqual(kw["choice"], "fight through")
        self.assertLess(kw["costed"], kw["around"])
        self.assertEqual(kw["fighter"], "Catapult")


    def test_a_bot_restored_from_an_old_memory_reads_the_way_and_the_war_charged(self) -> None:
        """Old-pickle safety (pass 573's lesson): a bot restored from a memory written before `way_said` and
        `charged_said` (attributes, not in its __init__) logs the way and the parts of the go-ahead; and a belief
        pickled before the priced passage prices it once restored."""
        import pickle
        bot = fixtures.WarCostTest().bot(set())
        for name in ("way_said", "charged_said"):
            bot.__dict__.pop(name, None)
        bot.campaign = op()
        self.assertIn("charged", bot._worth_parts(3))
        assert bot.belief is not None
        restored = pickle.loads(pickle.dumps(bot.belief))
        self.assertEqual(restored.travel(TRONDHEIM, 30.0, free=frozenset({3})),
                         bot.belief.travel(TRONDHEIM, 30.0, free=frozenset({3})))
        with mock.patch.object(bot.log, "info"):
            bot._say_way(op(), bot.belief.travel(TRONDHEIM, 30.0, free=frozenset({3})), 30.0)


class PassagePriceTest(unittest.TestCase):
    def test_a_third_party_that_thins_the_force_little_is_fought_through_cheaply(self) -> None:
        from civ2bot.world import SightedUnit, ForeignPower, Treaty
        from strategist import belief as belief_mod
        powers = [ForeignPower(2, People(2, "Indians", "Indian", ""), frozenset({Treaty.PEACE}), None),
                  ForeignPower(3, People(3, "English", "English", ""), frozenset({Treaty.PEACE}), None)]
        b = fixtures.belief(world(sighted=[SightedUnit(U("Phalanx"), Position(16, 10), 3, False, 0)], powers=powers))
        target = Position(20, 10)
        plain = b.travel(target, 30.0)
        cheap = b.travel(target, 30.0, free=frozenset({2}), prices={3: 0.0})
        dear = b.travel(target, 90.0, free=frozenset({2}), prices={3: 50.0})
        self.assertEqual(cheap[Position(16, 10)], plain[Position(16, 10)] + belief_mod.ZOC_FIGHT)   # a fight at least
        self.assertEqual(dear[Position(16, 10)], plain[Position(16, 10)] + 50.0)


class RivalSearchTest(unittest.TestCase):
    """The user (2026-11-16, "Fixa upptäckarna"): under bloodlust the realm goes looking for a rival whose cities it has
    never seen. b913 (Prince, Large archipelago) destroyed the English at t315; the Indians, the last rival, had no city
    known, so every turn read "BLOODLUST WAR none winnable" while two Transports crept along the nearest edge of the
    known map (20 % of it known 65 turns on) and a ferry took one of them for a colony leg; and once no rival city at
    all is known, a turn's wait costs the victory (the user: the score, the rival's defence, the calendar)."""

    def shape(self, known: tuple[KnownCity, ...] = (), units: bool = True):  # type: ignore[no-untyped-def]
        """b913 in small: our island (x 22-30) with a port, the sea round it known from x 10 to x 40 but for a pocket
        of two tiles beside our own coast, the rest of the world unknown; the Indians (7) met, an Indian Destroyer seen
        at (38, 10) - the north-east edge; a Caravel of ours off it."""
        from civ2bot.world import City, SightedUnit
        from civ2bot.dev.rules_fixture import T
        full = fixtures.land(water_x=[x for x in range(fixtures.WIDTH) if not 22 <= x <= 30])
        pocket = {Position(33, 21), Position(34, 20)}
        wmap = replace(full, tiles={p: t for p, t in full.tiles.items() if 10 <= p.x <= 40 and p not in pocket})
        port = City("Rome", Position(30, 20), 8, T("Warriors"), 0, 0)
        indians = fixtures.ForeignPower(7, People(7, "Indians", "Indian", ""), frozenset({Treaty.CEASE_FIRE}), None)
        destroyer = SightedUnit(U("Destroyer"), Position(38, 10), 7, False, 0)
        ships = [unit(1, "Caravel", 31, 21)] if units else []
        return belief(world(units=ships, cities=[port], powers=[indians], sighted=[destroyer], wmap=wmap,
                            known=list(known), turn=330))

    def test_the_search_knows_the_unseen_people_and_where_its_units_were(self) -> None:
        b = self.shape()
        search = campaign.rival_search(b)
        self.assertEqual(search, campaign.RivalSearch(frozenset({7}), (Position(38, 10),)))
        # a city of theirs known: the conquest has a target, the search is over (BLOODLUST WAR takes over)
        self.assertIsNone(campaign.rival_search(self.shape((KnownCity("Bombay", Position(50, 10), 7, 6),))))
        # nobody met and no foreign city seen: the rivals not yet found are searched for
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        alone = belief(world(cities=[City("Rome", Position(30, 20), 8, T("Warriors"), 0, 0)]))
        self.assertEqual(campaign.rival_search(alone), campaign.RivalSearch(frozenset(), ()))

    def test_a_searching_ship_sails_for_the_great_unknown_near_the_sighting_not_the_nearest_edge(self) -> None:
        b = self.shape()
        search = campaign.rival_search(b)
        assert search is not None
        start = Position(31, 21)
        frontier = b.sea_frontier(next(iter(b.seas_at(start))))
        nearest = min(frontier, key=lambda p: (b.distance(start, p), p))
        pocket = {Position(33, 21), Position(34, 20)}
        self.assertTrue(pocket & set(b.world.map.adjacent(nearest)))             # nearest-first: the pocket
        goal = campaign.search_target(b, start, frontier, 3, search)
        assert goal is not None
        self.assertNotIn(goal, [p for p in frontier if set(b.world.map.adjacent(p)) & pocket])
        self.assertLessEqual(b.distance(goal, Position(38, 10)), campaign.HINT_REACH)
        self.assertGreater(b.unknown_within(goal, campaign.SEARCH_SIGHT), b.unknown_within(nearest, campaign.SEARCH_SIGHT))
        # a second ship keeps away from the first's goal while frontier is left beyond it
        other = campaign.search_target(b, start, frontier, 3, search, taken=(goal,))
        assert other is not None
        self.assertGreater(b.distance(other, goal), campaign.SEARCH_SPREAD)

    def test_a_seas_frontier_is_made_once_a_belief_and_reads_as_the_map_does(self) -> None:
        b = self.shape()
        sea = next(iter(b.seas_at(Position(31, 21))))
        frontier = b.sea_frontier(sea)
        fresh = tuple(sorted(p for p, c in b.seas.items() if c == sea
                             and any(b.tile(n) is None for n in b.world.map.adjacent(p))))
        self.assertEqual(frontier, fresh)
        self.assertTrue(frontier)
        self.assertIs(b.sea_frontier(sea), frontier)                             # the second ask: the same answer

    def test_a_stalled_conquest_prices_the_search_by_a_turns_wait_and_more_as_the_calendar_runs_out(self) -> None:
        b913 = campaign.stalled_finding(100000.0, 240.0)
        self.assertAlmostEqual(b913, 100000.0 * (1 + campaign.DELAY_DEFENCE) / 240.0 * campaign.SEARCH_TURNS_SAVED)
        self.assertGreater(b913, 8 * 295.0)                                      # b913's share-of-victory search: 295
        late = campaign.stalled_finding(100000.0, 60.0)
        self.assertGreater(late, 3 * b913)
        self.assertEqual(campaign.stalled_finding(100000.0, 5.0), campaign.stalled_finding(100000.0, 20.0))
        # several hulls, not one token scout - and the share-of-victory search keeps its two
        self.assertEqual(campaign.search_ships(295.0), campaign.FIND_SHIPS)
        self.assertGreater(campaign.search_ships(b913), campaign.FIND_SHIPS)
        self.assertEqual(campaign.search_ships(late), campaign.FIND_SHIPS_MAX)
        self.assertLessEqual(campaign.search_ships(b913), campaign.search_ships(late))

    def test_b913_the_plan_sends_its_ship_to_search_and_wants_more(self) -> None:
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        b = self.shape()
        search = campaign.rival_search(b)
        # as b913 planned it (H67 (d)'s share of the victory, 295): the ship sent to the nearest edge, FIND_SHIPS in
        # all, no land explorer (the island is known)
        before = allocate(b, GrandStrategy(Posture.DEFEND, 0), {}, finding=295.0)
        self.assertIs(before.assignments[1].task.kind, TaskKind.EXPLORE)
        self.assertTrue({Position(33, 21), Position(34, 20)} & set(b.world.map.adjacent(before.assignments[1].task.target)))
        self.assertEqual((before.needs.ships, before.needs.explorers), (campaign.FIND_SHIPS - 1, 0))
        worth = campaign.stalled_finding(100000.0, 240.0)
        after = allocate(b, GrandStrategy(Posture.DEFEND, 0), {}, finding=worth, search=search)
        task = after.assignments[1].task
        self.assertEqual((task.kind, task.leg), (TaskKind.EXPLORE, campaign.SEARCH_LEG))
        assert search is not None
        self.assertEqual(task.target, campaign.search_target(b, Position(31, 21), b.sea_frontier(
            next(iter(b.seas_at(Position(31, 21))))), 3, search))
        self.assertEqual(after.needs.ships, campaign.search_ships(worth) - 1)
        self.assertGreater(after.needs.ships, before.needs.ships)
        self.assertAlmostEqual(after.needs.finding, worth)
        # no ship at all: every one wanted is built, at the search's worth
        bare = allocate(self.shape(units=False), GrandStrategy(Posture.DEFEND, 0), {}, finding=worth, search=search)
        self.assertEqual(bare.needs.ships, campaign.search_ships(worth))

    def test_every_ship_in_a_port_gets_a_goal_of_its_own_and_the_idle_are_not_bought_again(self) -> None:
        """h347a (b913 t330-370): ~16 Transports, 3-8 of them searching, and "more wanted" bought 13 more (2089 gold).
        Each ship was offered one goal - the best for where it stands, the same for the ships of one port - and the
        allocator gives no explorer a goal within 4 tiles of another's: the rest held, uncounted, and were bought
        again. Each ship is offered goals spread apart, and a hull offered the search but left holding counts."""
        from strategist.belief import Belief
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        b0 = self.shape()
        w = b0.world

        def port(n: int) -> Belief:
            return belief(world(units=[unit(i, "Caravel", 31, 21) for i in range(1, n + 1)], cities=list(w.cities),
                                powers=list(w.powers), sighted=list(w.sighted_units), wmap=w.map, turn=330))
        search = campaign.rival_search(b0)
        worth = campaign.stalled_finding(100000.0, 240.0)
        wanted = campaign.search_ships(worth)
        three = allocate(port(3), GrandStrategy(Posture.DEFEND, 0), {}, finding=worth, search=search)
        goals = [a.task.target for a in three.assignments.values()
                 if a.task.kind is TaskKind.EXPLORE and a.task.leg == campaign.SEARCH_LEG]
        self.assertEqual(len(goals), 3)                                  # before: 1 searching, 2 holding
        self.assertTrue(all(b0.distance(p, q) > campaign.SEARCH_SPREAD for p in goals for q in goals if p != q))
        self.assertEqual(three.needs.ships, wanted - 3)
        # this small sea has room for three goals apart: the ships beyond them hold, and none is bought for them
        many = allocate(port(wanted + 1), GrandStrategy(Posture.DEFEND, 0), {}, finding=worth, search=search)
        self.assertEqual(sum(1 for a in many.assignments.values() if a.task.kind is TaskKind.EXPLORE), 3)
        self.assertEqual(many.needs.ships, 0)                            # before: wanted - 1
        # the first goal is search_target's
        assert search is not None
        start = Position(31, 21)
        frontier = b0.sea_frontier(next(iter(b0.seas_at(start))))
        self.assertEqual(campaign.search_targets(b0, start, frontier, 3, search, n=3)[0],
                         campaign.search_target(b0, start, frontier, 3, search))

    def test_the_search_count_passes_over_a_settler_kept_at_its_work(self) -> None:
        """b917 t34 (70c2f8c): the hulls at sea were counted over every assignment, the settlers kept at their work
        among them - those are not among the units offered, and the lookup raised KeyError every turn."""
        from strategist.operations import allocate
        from strategist.strategy import GrandStrategy, Posture
        from civ2bot.world import UnitOrders
        b0 = self.shape()
        w = b0.world
        site = next(c.position for c in w.cities)
        b = belief(world(units=[unit(1, "Caravel", 31, 21), unit(2, "Settlers", site.x, site.y, UnitOrders.BUILDING_ROAD)],
                         cities=list(w.cities), powers=list(w.powers), sighted=list(w.sighted_units), wmap=w.map, turn=330))
        working = {2: Assignment(2, U("Settlers"), Task(TaskKind.WORK, site), 5.0, 320, site)}
        worth = campaign.stalled_finding(100000.0, 240.0)
        out = allocate(b, GrandStrategy(Posture.DEFEND, 0), working, finding=worth, search=campaign.rival_search(b0))
        self.assertIs(out.assignments[2].task.kind, TaskKind.WORK)
        self.assertEqual(out.needs.ships, campaign.search_ships(worth) - 1)

    def test_the_bot_prices_the_stalled_search_under_bloodlust_only(self) -> None:
        from types import SimpleNamespace
        from strategist import bot as bot_mod
        bot = BloodlustWarTest().bot()
        bot.belief = self.shape()
        # (H145's floor by the map unknown aside: this is the bloodlust search's own price)
        with mock.patch.object(bot, "turns_left", return_value=240.0), \
                mock.patch.object(bot, "unknown_share", return_value=0.0):
            bot.victory_read = (-1, 0.0)
            self.assertTrue(bot.conquest_stalled())
            self.assertAlmostEqual(bot.finding(), campaign.stalled_finding(berserk.VALUE, 240.0))
            self.assertEqual(bot.rival_search(), campaign.rival_search(bot.belief))
            # a city of theirs found: the share-of-victory search as before, the war's entry is conquest_entry's
            bot.belief = self.shape((KnownCity("Bombay", Position(50, 10), 7, 6),))
            bot.victory_read = (-1, 0.0)
            self.assertFalse(bot.conquest_stalled())
            self.assertIsNone(bot.rival_search())
            self.assertEqual(bot.finding(), 0.0)
        # not a bloodlust game: nothing changes
        bot.p.view = SimpleNamespace(game=lambda: SimpleNamespace(bloodlust=False, difficulty=2, map_area=4000))
        bot.belief = self.shape()
        bot.victory_read = (-1, 0.0)
        self.assertIsNone(bot.rival_search())
        self.assertFalse(bot.conquest_stalled())
        self.assertEqual(bot.finding(), max(bot.sea_search(), bot_mod.SCOUT_SEA_WORTH * bot.unknown_share()))
        bot.victory_read = (-1, 0.0)


class ProgramB1113Pass588Test(unittest.TestCase):
    """Program b1113 (pass 588): a campaign begun beside the running ones is priced by what it takes from them - the
    attackers its trial draws from them and the yards it claims ahead of them (bot.side_displacement). h590c t405-409
    began Paris, then Lyons beside it on Paris's two attackers, dropped Paris at "0 with 0" and began it again."""

    BOSTON = Position(20, 26)

    def bot(self):  # type: ignore[no-untyped-def]
        bot = fixtures.WarCostTest().bot(set())
        rome = replace(bot.belief.world.cities[0], shields_per_turn=40)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,), powers=tuple(
            replace(p, treaties=frozenset({Treaty.WAR})) for p in bot.belief.world.powers)))
        bot.prizes = dict                                                  # type: ignore[method-assign]
        bot.favour = dict                                                  # type: ignore[method-assign]
        return bot

    def cities(self):  # type: ignore[no-untyped-def]
        known = {TRONDHEIM: KnownCity("Trondheim", TRONDHEIM, 3, 6), self.BOSTON: KnownCity("Boston", self.BOSTON, 3, 6)}
        return mock.patch.object(type(fixtures.WarCostTest().bot(set()).belief), "foreign_city_at",
                                 lambda _self, p: known.get(p))

    def test_what_a_begin_takes_from_a_running_campaign(self) -> None:
        bot = self.bot()
        turn = bot.belief.turn
        running = [op(TRONDHEIM, "Trondheim", campaign.Stage.GATHER)]
        bot.kept_prospects[TRONDHEIM] = (turn, operation.Timing(5, 2000.0, 0.0, 0, 4))
        bot.kept_forces[TRONDHEIM] = (turn, frozenset({5, 6}))
        new = replace(op(self.BOSTON, "Boston", campaign.Stage.GATHER), force=4)

        def prospect(city, force, beyond=False, short_beside=0, slack=0):  # type: ignore[no-untyped-def]
            return operation.Timing(5, 2000.0 if force == {5, 6} and not short_beside else 300.0, 0.0, 0, 2)

        with self.cities(), mock.patch.object(bot, "prospect", side_effect=prospect) as read, \
                mock.patch.object(bot, "worth_of", return_value=100.0):
            # its two attackers drawn away: kept at 2000, 300 left
            self.assertEqual(bot.side_displacement(new, frozenset({5, 6}), running), {"Trondheim": 1700.0})
            # none drawn, but the newcomer worth as much is short of 4 and claims the yards first
            self.assertEqual(bot.side_displacement(new, frozenset(), running), {"Trondheim": 1700.0})
            self.assertEqual(read.call_args.kwargs["short_beside"], 4)
        with self.cities(), mock.patch.object(bot, "prospect", side_effect=prospect) as read, \
                mock.patch.object(bot, "worth_of", side_effect=lambda k: 50.0 if k.name == "Boston" else 100.0):
            # worth less and drawing none: takes nothing, nothing read
            self.assertEqual(bot.side_displacement(new, frozenset(), running), {})
            read.assert_not_called()
            # a prospect kept another turn is not this turn's measure
            bot.kept_prospects[TRONDHEIM] = (turn - 1, operation.Timing(5, 2000.0, 0.0, 0, 4))
            self.assertEqual(bot.side_displacement(new, frozenset({5, 6}), running), {})

    def test_a_bot_recalled_without_the_kept_forces_reads_the_tagged(self) -> None:
        """BotMemory reads the old shape: a bot remembered before `kept_forces` reads each campaign's tagged force."""
        bot = self.bot()
        del bot.kept_forces
        turn = bot.belief.turn
        bot.kept_prospects[TRONDHEIM] = (turn, operation.Timing(5, 2000.0, 0.0, 0, 4))
        running = [op(TRONDHEIM, "Trondheim", campaign.Stage.GATHER)]
        new = replace(op(self.BOSTON, "Boston", campaign.Stage.GATHER), force=2)
        with self.cities(), mock.patch.object(bot, "force_of", return_value=frozenset({5})), \
                mock.patch.object(bot, "prospect", return_value=operation.Timing(5, 500.0, 0.0, 0, 1)) as read, \
                mock.patch.object(bot, "worth_of", side_effect=lambda k: 50.0 if k.name == "Boston" else 100.0):
            self.assertEqual(bot.side_displacement(new, frozenset({5}), running), {"Trondheim": 1500.0})
            self.assertEqual(read.call_args.args[1], frozenset())

    def test_a_begin_worth_less_than_it_takes_is_not_made(self) -> None:
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        cand = [(boston, Position(20, 20), 3000.0)]
        for taken, begun in (({}, True), ({"Trondheim": 2900.0}, False), ({"Trondheim": 100.0}, True)):
            bot.campaigns = {}
            vetted = replace(op(boston.position, "Boston", campaign.Stage.GATHER), force=2, value=1000.0)
            with mock.patch.object(campaign, "candidates", return_value=cand), \
                    mock.patch.object(campaign, "force_wanted", return_value=2), \
                    mock.patch.object(campaign, "reconsider", return_value=vetted), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "side_displacement", return_value=taken), \
                    mock.patch.object(bot, "side_holds", return_value=None), \
                    mock.patch.object(bot.log, "important"), mock.patch.object(bot.log, "info") as info:
                bot.admit_side()
            self.assertEqual(bool(bot.campaigns), begun, taken)
            if not begun:
                self.assertTrue(any("what it takes from the campaigns running" in str(c)
                                    for c in info.call_args_list))


class ProgramB1113Pass589Test(unittest.TestCase):
    """Program b1113 (pass 589): a campaign begun beside the others must be worth its begin with one attacker fewer to
    come (bot.side_holds) - 72 of 84 begun on "0 attackers would go to it" in h586-h591 were dropped at "0 with 0"."""

    BOSTON = ProgramB1113Pass588Test.BOSTON
    bot = ProgramB1113Pass588Test.bot

    def test_the_strike_with_one_attacker_fewer(self) -> None:
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        with mock.patch.object(bot, "prospect", return_value=operation.Timing(5, 900.0, 0.0, 0, 3)) as read, \
                mock.patch.object(campaign, "war_charged", return_value=100.0):
            self.assertEqual(bot.side_holds(boston, frozenset({7})), 800.0)
            self.assertEqual(read.call_args.kwargs["short_beside"], bot_module.SIDE_HOLD_SHORT)
            self.assertEqual(read.call_args.args[1], frozenset({7}))
        with mock.patch.object(bot, "prospect", return_value=None):
            self.assertIsNone(bot.side_holds(boston, frozenset()))

    def test_a_begin_that_does_not_hold_is_not_made(self) -> None:
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        cand = [(boston, Position(20, 20), 3000.0)]
        for held, begun in ((None, True), (0.0, False), (5000.0, True)):
            bot.campaigns = {}
            vetted = replace(op(boston.position, "Boston", campaign.Stage.GATHER), force=2, value=1000.0)
            with mock.patch.object(campaign, "candidates", return_value=cand), \
                    mock.patch.object(campaign, "force_wanted", return_value=2), \
                    mock.patch.object(campaign, "reconsider", return_value=vetted), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "side_displacement", return_value={}), \
                    mock.patch.object(bot, "side_holds", return_value=held), \
                    mock.patch.object(bot.log, "important"), mock.patch.object(bot.log, "info") as info:
                bot.admit_side()
            self.assertEqual(bool(bot.campaigns), begun, held)
            if not begun:
                self.assertTrue(any("one attacker fewer to come" in str(c) for c in info.call_args_list))


    def test_the_slot_vets_the_city_its_measure_turned_to(self) -> None:
        """h590b-d t440-483 read "not fielded" 29-42 turns a run: each city campaign.plan offered was turned by its own
        measure (reconsider) on a city plan ranked lower, refused as "valued" and never tried. The vet tries that city
        next and begins it."""
        bot = self.bot()
        bot.buildable = [mock.Mock()]
        bot.strategy = mock.Mock()
        avignon = op(TRONDHEIM, "Trondheim", campaign.Stage.GATHER)
        boston = replace(op(self.BOSTON, "Boston", campaign.Stage.GATHER), value=900.0)
        planned: list[str] = []

        def plan(*_a, exclude=frozenset(), **_k):  # type: ignore[no-untyped-def]
            return avignon if avignon.target not in exclude else None

        def reconsider(c, *_a, **_k):  # type: ignore[no-untyped-def]
            planned.append(c.city)
            return boston                            # Trondheim's measure turns on Boston; Boston's keeps Boston

        with mock.patch.object(campaign, "plan", side_effect=plan), \
                mock.patch.object(campaign, "reconsider", side_effect=reconsider), \
                mock.patch.object(bot, "staged_as_reckoned", side_effect=lambda c, _f: c), \
                mock.patch.object(bot, "_would_be_given", return_value=frozenset({7})), \
                mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                mock.patch.object(bot, "conquest_priced", return_value=False), \
                mock.patch.object(bot, "breach", return_value={}), mock.patch.object(bot, "fleet", return_value=0), \
                mock.patch.object(bot, "arms", return_value=None), mock.patch.object(bot, "_seed_full"), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "say_conquest_war") as said, \
                mock.patch.object(bot, "conduct_sides"), mock.patch.object(bot, "admit_side"), \
                mock.patch.object(bot.log, "important"):
            bot.conduct_s2(None)
        self.assertEqual(bot.campaign, boston)
        self.assertEqual(planned, ["Trondheim", "Boston", "Boston"])
        refused = said.call_args.args[1]
        self.assertEqual([r.refusal for r in refused], [campaign.Refusal.VALUED])
        self.assertTrue(refused[0].why.startswith("turned on Boston"))

    def test_h169_the_vet_turns_by_the_prospect_over_every_attacker(self) -> None:
        """H169 (b017 s4 t230-237): the vet's measure turned Crete onto Milan by the odds model ("whole" 0.78), and
        the trial's prospect then refused Milan ("strike 0, no force on its way") every turn. On the arm the vet's
        first reconsider reads the prospect over every attacker, as the trial does; off it reads none."""
        from strategist import experiments
        for on in (True, False):
            bot = self.bot()
            bot.buildable = [mock.Mock()]
            bot.strategy = mock.Mock()
            bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H169}) if on else frozenset())
            avignon = op(TRONDHEIM, "Trondheim", campaign.Stage.GATHER)
            seen: list[object] = []

            def reconsider(c, *_a, prospect=None, **_k):  # type: ignore[no-untyped-def]
                seen.append(prospect)
                return None

            with mock.patch.object(campaign, "plan", side_effect=lambda *_a, exclude=frozenset(), **_k:
                                   avignon if avignon.target not in exclude else None), \
                    mock.patch.object(campaign, "reconsider", side_effect=reconsider), \
                    mock.patch.object(bot, "staged_as_reckoned", side_effect=lambda c, _f: c), \
                    mock.patch.object(bot, "prospect", return_value=None) as prospect, \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "conquest_priced", return_value=False), \
                    mock.patch.object(bot, "breach", return_value={}), mock.patch.object(bot, "fleet", return_value=0), \
                    mock.patch.object(bot, "arms", return_value=None), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "say_conquest_war"), \
                    mock.patch.object(bot, "conduct_sides"), mock.patch.object(bot, "admit_side"), \
                    mock.patch.object(bot.log, "important"):
                bot.conduct_s2(None)
                self.assertTrue(seen)
                if on:
                    assert callable(seen[0])
                    seen[0](mock.sentinel.city)
                    prospect.assert_called_with(mock.sentinel.city, None, beyond=True)
                else:
                    self.assertIsNone(seen[0])


    def test_h171_a_turn_back_onto_a_city_tried_closes_the_vet_s_cycle(self) -> None:
        """H171 (b017 s3 t281-290): Aurelianorum turned on Syracuse, Syracuse back on Aurelianorum, each kept above
        nothing, the tries spent and nothing fielded. On the arm the turn back onto a city tried already tries the
        city in hand for its force; off it is refused as before. A city whose own measure keeps it below nothing is
        refused either way."""
        from strategist import experiments
        from strategist.bot import vet_kept
        self.assertEqual(vet_kept(["kept at 435 (gather): worth 712"]), 435.0)
        self.assertEqual(vet_kept(["kept at -480 (march)"]), -480.0)
        self.assertEqual(vet_kept([]), -math.inf)
        for on in (True, False):
            bot = self.bot()
            bot.buildable = [mock.Mock()]
            bot.strategy = mock.Mock()
            bot.experiments = experiments.Arms(frozenset({experiments.Experiment.H171}) if on else frozenset())
            avignon = op(TRONDHEIM, "Trondheim", campaign.Stage.GATHER)
            boston = replace(op(self.BOSTON, "Boston", campaign.Stage.GATHER), value=900.0)

            def plan(*_a, exclude=frozenset(), **_k):  # type: ignore[no-untyped-def]
                return avignon if avignon.target not in exclude else None

            def reconsider(c, *_a, account=None, **_k):  # type: ignore[no-untyped-def]
                if account is not None:
                    account.append("kept at 300 (gather): worth 500")
                return boston if c.target == avignon.target else avignon     # each turns on the other

            with mock.patch.object(campaign, "plan", side_effect=plan), \
                    mock.patch.object(campaign, "reconsider", side_effect=reconsider), \
                    mock.patch.object(bot, "staged_as_reckoned", side_effect=lambda c, _f: c), \
                    mock.patch.object(bot, "_would_be_given", return_value=frozenset({7})) as given, \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "conquest_priced", return_value=False), \
                    mock.patch.object(bot, "breach", return_value={}), mock.patch.object(bot, "fleet", return_value=0), \
                    mock.patch.object(bot, "arms", return_value=None), mock.patch.object(bot, "_seed_full"), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "say_conquest_war"), \
                    mock.patch.object(bot, "conduct_sides"), mock.patch.object(bot, "admit_side"), \
                    mock.patch.object(bot.log, "important"), mock.patch.object(bot.log, "info") as info:
                bot.conduct_s2(None)
            self.assertTrue(any("H171 cycle" in str(c) for c in info.call_args_list))
            self.assertEqual(given.called, on)                 # Boston tried for its force only on the arm


class ProgramB1113Pass590Test(unittest.TestCase):
    """Program b1113 (pass 590): a running campaign's keep reckons its strike KEEP_SLACK turns past the horizon its
    begin was vetted at (_prospect_of) - of 70 gather drops at "0 with 0" in h588-h593, 33 had last read "strike in
    13-15" (the horizon 15); and a drop's line carries the account of the prospect it was kept by (kept_read)."""

    BOSTON = ProgramB1113Pass588Test.BOSTON
    bot = ProgramB1113Pass588Test.bot

    def test_the_kept_city_is_reckoned_with_the_slack(self) -> None:
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        trondheim = KnownCity("Trondheim", TRONDHEIM, 4, 6)

        def prospect(city, force, beyond=False, short_beside=0, slack=0):  # type: ignore[no-untyped-def]
            bot.prospect_read = (city.position, f"force of {city.name}")
            return operation.Timing(5, 100.0 + slack, 0.0, 0, 2)

        read = bot._prospect_of(frozenset({7}), kept_for=self.BOSTON)
        with mock.patch.object(bot, "prospect", side_effect=prospect) as asked:
            self.assertEqual(read(boston).best, 100.0 + bot_module.KEEP_SLACK)
            self.assertEqual(asked.call_args.kwargs["slack"], bot_module.KEEP_SLACK)
            self.assertEqual(read(trondheim).best, 100.0)     # a city it could turn on: at the horizon
            self.assertEqual(asked.call_args.kwargs["slack"], 0)
        # the kept city's account survives the reads after it
        self.assertEqual(bot.kept_read(self.BOSTON), "force of Boston")
        self.assertIsNone(bot.kept_read(TRONDHEIM))
        self.assertEqual(bot.kept_prospects[self.BOSTON][1].best, 100.0 + bot_module.KEEP_SLACK)

    def test_a_bot_recalled_without_kept_reads(self) -> None:
        bot = self.bot()
        del bot.kept_reads                                   # an old-shape bot (pickled before pass 590)
        self.assertIsNone(bot.kept_read(self.BOSTON))

    def test_the_slack_lengthens_the_builds_horizon(self) -> None:
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        means = mock.Mock(cheapest=(40, 1), builds=0.25, gold=0, income=0)
        horizons: list[int] = []

        def force(_b, _c, turns, *_a, **_k):  # type: ignore[no-untyped-def]
            horizons.append(turns)
            return mock.Mock()

        with mock.patch.object(bot, "berserk_means", return_value=means), \
                mock.patch.object(bot, "worth_of", return_value=1000.0), \
                mock.patch.object(bot, "stake_capacity", return_value=(0.25, 15)), \
                mock.patch.object(bot_module, "replace", side_effect=lambda m, **_k: m), \
                mock.patch.object(berserk, "force", side_effect=force), \
                mock.patch.object(berserk, "force_account", return_value=""):
            bot.prospect_means = None
            bot._prospect_force(boston, frozenset(), slack=0)
            bot._prospect_force(boston, frozenset(), slack=bot_module.KEEP_SLACK)
        self.assertEqual(horizons, [15, 15 + bot_module.KEEP_SLACK])

    def test_the_whole_force_where_the_capped_one_strikes_for_nothing(self) -> None:
        """h590b t462 Bagacum: "strike -231 ... with 4" of 23 reckoned - four weak standing attackers filled the force
        wanted (copies of our best) and the bought and built ones were left out. The whole force reckoned is weighed
        where the capped one is worth nothing, and taken where it is worth more."""
        bot = self.bot()
        boston = KnownCity("Boston", self.BOSTON, 4, 6)
        arrivals = tuple(mock.Mock(name=f"a{i}") for i in range(6))
        f = mock.Mock(arrivals=arrivals, reach=0, overseas=False, at_sea=())
        for capped, whole, best in ((-50.0, 300.0, 300.0), (-50.0, -80.0, -50.0), (40.0, 300.0, 40.0)):
            def decide(_g, force, *_a, **_k):  # type: ignore[no-untyped-def]
                v = whole if len(force) == 6 else capped
                return operation.Timing(3, v, v, 0, len(force))
            with mock.patch.object(bot, "garrisons", return_value={self.BOSTON: mock.Mock()}), \
                    mock.patch.object(bot, "_prospect_force", return_value=(f, mock.Mock(drift=0.0), 1000.0)), \
                    mock.patch.object(bot, "stake_capacity", return_value=(0.25, 15)), \
                    mock.patch.object(bot, "war_menace", return_value=0.0), \
                    mock.patch.object(operation, "wanted_at_arrival", return_value=4), \
                    mock.patch.object(operation, "toward", side_effect=lambda a, w: tuple(a[:w])), \
                    mock.patch.object(operation, "decide", side_effect=decide):
                got = bot._prospect(boston, frozenset())
            self.assertIsNotNone(got)
            assert got is not None
            self.assertEqual(got.best, best)
        # nobody goes with either: the timing stays the capped force's, told with the nearer assault of the two
        def none_go(_g, force, *_a, **_k):  # type: ignore[no-untyped-def]
            return operation.Timing(0, 0.0, 0.0, 0, 0, waiting=float(len(force)),
                                    manned=operation.Assault(3, -80.0 if len(force) == 4 else -30.0, len(force), 0.1))
        with mock.patch.object(bot, "garrisons", return_value={self.BOSTON: mock.Mock()}), \
                mock.patch.object(bot, "_prospect_force", return_value=(f, mock.Mock(drift=0.0), 1000.0)), \
                mock.patch.object(bot, "stake_capacity", return_value=(0.25, 15)), \
                mock.patch.object(bot, "war_menace", return_value=0.0), \
                mock.patch.object(operation, "wanted_at_arrival", return_value=4), \
                mock.patch.object(operation, "toward", side_effect=lambda a, w: tuple(a[:w])), \
                mock.patch.object(operation, "decide", side_effect=none_go):
            got = bot._prospect(boston, frozenset())
        assert got is not None and got.manned is not None
        self.assertEqual((got.best, got.waiting, got.manned.ready, got.manned.worth), (0.0, 4.0, 6, -30.0))


class ProgramB1113Pass593Test(unittest.TestCase):
    """Program F15 (pass 593): campaigns beside the slot's go across the sea too - each with its own war mission and
    ferries, the transports they want counted against the running campaigns' (h594b stood with 49 attackers at t499,
    h595e with 33, the slot alone overseas and the side gate reading "no city ... on our land")."""

    def bot(self):  # type: ignore[no-untyped-def]
        return SeveralCampaignsTest.bot(self)  # type: ignore[arg-type]

    def overseas(self, target: Position, port: Position, stage: campaign.Stage = campaign.Stage.MARCH) \
            -> campaign.Campaign:
        return campaign.Campaign("Izumo", target, 3, port, Position(target.x - 1, target.y), 4, stage, 90, 95,
                                 value=1000.0, overseas=True)

    def test_each_campaign_across_the_sea_has_its_own_ferries(self) -> None:
        from strategist.ferry import Ferry, Stage as FStage
        bot = self.bot()
        port_a, port_b = Position(20, 20), Position(22, 20)
        slot = self.overseas(Position(40, 20), port_a)
        side = replace(self.overseas(Position(40, 30), port_b), city="Nagoya")
        bot.campaign = slot
        bot.campaigns = {7: replace(record(7, side.target, "Nagoya"), operation=side)}
        self.assertEqual(bot.war_operations(), [slot, side])
        self.assertEqual([t for t, _ in bot.ferry_targets("war")], [slot.target, side.target])
        f = Ferry(5, frozenset(), port_b, Position(22, 21), Position(39, 30), Position(39, 30), side.target,
                  FStage.GATHER, 1, purpose="war")
        self.assertTrue(bot.war_ferry_committed(f))                    # the side's ship is its own
        self.assertFalse(bot.war_ferry_committed(replace(f, port=port_a)))
        bot.set_siege(side, Position(41, 30))
        self.assertEqual(bot.side_operations()[0].siege, Position(41, 30))
        self.assertEqual(bot.campaign.siege, slot.siege)
        # each force at its own port goes to its own mission; the slot's takes those no side aims at
        a, b2 = unit(1, "Legion", 20, 20), unit(2, "Legion", 22, 20)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, units=(a, b2)))
        bot.assignments = {1: Assignment(1, U("Legion"), Task(TaskKind.ATTACK, port_a, slot.target, 0, slot.target),
                                         1.0, 95, port_a),
                           2: Assignment(2, U("Legion"), Task(TaskKind.ATTACK, port_b, side.target, 0, side.target),
                                         1.0, 95, port_b)}
        with mock.patch.object(bot, "embassies_wanted", return_value={}):
            wars = [(m[1], m[2][0][0]) for m in bot.transport_missions(set()) if m[0] == "war"]
        self.assertIn(([a], slot.target), wars)
        self.assertIn(([b2], side.target), wars)

    def test_the_transports_a_side_wants_count_against_the_running_campaigns(self) -> None:
        bot = self.bot()
        transport = KNOWLEDGE.unit(U("Caravel"))
        assert transport is not None
        slot = replace(self.overseas(Position(40, 20), Position(20, 20)), force=8)
        new = replace(self.overseas(Position(40, 30), Position(22, 20)), force=6)
        ship = unit(9, "Caravel", 21, 21)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, units=(ship,)))
        with mock.patch.object(bot, "best_transport", return_value=transport):
            # one Transport of 8 places, all owed to the slot's force still to cross: the side wants its own
            self.assertEqual(bot.lift_short(new, [slot]), -(-6 // transport.hold))
            # with no campaign across the sea running, the ship carries it
            self.assertEqual(bot.lift_short(new, []), max(0, -(-(6 - transport.hold) // transport.hold)))
            self.assertEqual(bot.lift_short(replace(new, overseas=False), [slot]), 0)

    def test_a_side_campaign_is_begun_across_the_sea(self) -> None:
        bot = self.bot()
        transport = KNOWLEDGE.unit(U("Caravel"))
        assert transport is not None
        izumo = KnownCity("Boston", Position(20, 26), 4, 6)
        rome = replace(bot.belief.world.cities[0], shields_per_turn=60)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
        bot.belief.__dict__["city_lands"] = frozenset()                # Boston's land read as across the sea
        with mock.patch.object(campaign, "candidates", return_value=[(izumo, Position(20, 20), 300.0)]) as cands, \
                mock.patch.object(campaign, "force_wanted", return_value=2), \
                mock.patch.object(bot, "fleet", return_value=8), \
                mock.patch.object(bot, "best_transport", return_value=transport), \
                mock.patch.object(bot, "war_costs", return_value={}), \
                mock.patch.object(bot, "_would_be_given", return_value=frozenset()), \
                mock.patch.object(bot, "prospect", return_value=None), \
                mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                mock.patch.object(bot.log, "important"):
            bot.admit_side()
        self.assertEqual(cands.call_args_list[0].args[6], 8)               # the fleet: targets across the sea
        (rec,) = bot.campaigns.values()
        assert rec.operation is not None
        self.assertTrue(rec.operation.overseas)
        self.assertEqual(rec.operation.target, izumo.position)

    def test_a_side_whose_trial_finds_nothing_is_told_with_its_account(self) -> None:
        """b215 s1 t197-232: "Caesarea: its trial not reckoned" for 35 turns, a barbarians' city for two attackers, and
        no word of what the trial read. An account left by another city's trial is not told for this one."""
        for account in ("strike 0 (none on the way) - war 0", ""):
            bot = self.bot()
            transport = KNOWLEDGE.unit(U("Caravel"))
            assert transport is not None
            izumo = KnownCity("Boston", Position(20, 26), 4, 6)
            rome = replace(bot.belief.world.cities[0], shields_per_turn=60)
            bot.belief = replace(bot.belief, world=replace(bot.belief.world, cities=(rome,)))
            bot.belief.__dict__["city_lands"] = frozenset()
            bot.not_given_why = "of another city's trial"

            def tried(op: Campaign, slot: bool) -> None:
                if account:
                    bot.not_given_why = account

            with mock.patch.object(campaign, "candidates", return_value=[(izumo, Position(20, 20), 300.0)]), \
                    mock.patch.object(campaign, "force_wanted", return_value=2), \
                    mock.patch.object(bot, "fleet", return_value=8), \
                    mock.patch.object(bot, "best_transport", return_value=transport), \
                    mock.patch.object(bot, "war_costs", return_value={}), \
                    mock.patch.object(bot, "_would_be_given", side_effect=tried), \
                    mock.patch.object(bot, "prospect", return_value=None), \
                    mock.patch.object(bot, "sized_at_arrival", return_value=None), \
                    mock.patch.object(bot, "say_side_quiet") as said:
                self.assertFalse(bot.admit_side())
            self.assertEqual(said.call_args.args[0], "Boston: its trial not reckoned" + (f" - {account}" if account else ""))

    def test_a_side_across_the_sea_is_tried_across_it(self) -> None:
        """Pass 594: h597c read "Hakodate: its trial not reckoned" three times - the trial (`_given`) reckoned a side's
        prospect over land (`beyond` only for the slot) while its vets and keep reckon it across the sea."""
        bot = self.bot()
        izumo = KnownCity("Boston", Position(20, 26), 4, 6)
        bot.belief = replace(bot.belief, world=replace(bot.belief.world, known_cities=(izumo,)))
        side = replace(self.overseas(izumo.position, Position(20, 20)), city="Boston")
        for op, slot, want in ((side, False, True), (replace(side, overseas=False), False, False),
                               (replace(side, overseas=False), True, True)):
            with mock.patch.object(bot, "prospect", return_value=None) as pr, \
                    mock.patch.object(bot, "_reckon", return_value=None), \
                    mock.patch.object(bot, "_trial_force", return_value=frozenset({1})):
                bot._given(op, slot)
            self.assertEqual(pr.call_args.kwargs["beyond"], want)

class ProgramB1113Pass593SdiTest(unittest.TestCase):
    """Pass 593: an SDI Defense under way where nuclear strikes are expected is the city's defence - a guard or a
    campaign's unit takes its yard only where the change pays for the box (h594c: Rome's SDI at 27 of 55 turned to a
    Mech. Inf. at t463, the city taken by a nuclear strike and a paradrop at t477)."""

    def test_an_sdi_under_way_is_known_as_such(self) -> None:
        from strategist.broker import BuildChoice, Purpose, sdi_under_way
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        rome = City("Rome", Position(10, 10), 12, T("SDI Defense"), 27, 0, shields_per_turn=5)
        sdi = BuildChoice(T("SDI Defense"), 300.0, 200, Purpose.IMPROVEMENT)
        self.assertTrue(sdi_under_way(sdi, rome))
        self.assertFalse(sdi_under_way(replace(sdi, value=0.0), rome))           # no strike expected: as any work
        self.assertFalse(sdi_under_way(sdi, replace(rome, building=T("Bank"))))  # not the build under way
        self.assertFalse(sdi_under_way(BuildChoice(T("Bank"), 300.0, 120, Purpose.IMPROVEMENT),
                                       replace(rome, building=T("Bank"))))

    def test_a_change_to_an_sdi_pays_for_the_order_too(self) -> None:
        """Pass 685: b1232 s1's Ravenna turned a Mech. Inf. under way to an SDI and back, and at t530 one 45 of 50
        done: the change to an SDI is weighed by the order of builds (switch_gain), as the change away from one."""
        from strategist.broker import BuildChoice, Purpose, sdi_worth_having, switch_gain
        from civ2bot.world import City
        from civ2bot.dev.rules_fixture import T
        sdi = BuildChoice(T("SDI Defense"), 314.0, 200, Purpose.DEFEND)
        guard = BuildChoice(T("Mech. Inf."), 60.0, 50, Purpose.DEFEND)
        self.assertTrue(sdi_worth_having(sdi))
        self.assertFalse(sdi_worth_having(replace(sdi, value=0.0)))
        self.assertFalse(sdi_worth_having(guard))
        ravenna = City("Ravenna", Position(42, 92), 11, T("Mech. Inf."), 45, 0, shields_per_turn=6)
        self.assertLess(switch_gain(guard, sdi, ravenna, 0.95), 0.0)                     # one turn from done
        self.assertLess(switch_gain(guard, sdi, replace(ravenna, shields_stored=6), 0.95), 0.0)


class TurnedOntoTest(unittest.TestCase):
    """Pass 666: b1214 s1's #8, begun t268 on the Mongols' Tabriz from the Boston slot of t75, ended "after 194 turns"
    the turn after - a turn onto another people's city begins a campaign; one onto the same people's goes on."""

    def test_another_peoples_city_begins_now_and_keeps_the_stall_clock(self) -> None:
        boston = replace(op(Position(10, 10), "Boston", started=75), owner=2)
        tabriz = replace(op(Position(18, 32), "Tabriz", started=75), owner=7, progress_turn=248)
        turned = campaign.turned_onto(boston, tabriz, 268)
        self.assertEqual(turned.started_turn, 268)
        self.assertEqual(campaign.stall_since(turned), 248)       # the clock carried, not restarted
        fresh = campaign.turned_onto(boston, replace(tabriz, progress_turn=-1), 268)
        self.assertEqual(campaign.stall_since(fresh), 75)         # never came on: the old start's clock still runs
        same = replace(tabriz, owner=2)
        self.assertEqual(campaign.turned_onto(boston, same, 268), same)
