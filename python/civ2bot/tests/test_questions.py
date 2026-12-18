"""Unit tests for the game's questions as typed objects (questions.py), from the dialogs' own options and values.

    tools/unit.py
"""
from __future__ import annotations

import unittest

from dataclasses import fields, replace
from typing import Any, Mapping

from civ2bot.dev.rules_fixture import A, N, RULES, T, U
from civ2bot.questions import (Answer, AudienceRequest, ChooseAdvanceTaken, ChooseGovernment, ChooseResearch,
                               CityNews, ConfirmAttack, ConfirmDisband, ContinueMoving, HighCouncil, NameCity,
                               OfferRevolution, Reply, ReplyToEmissary, UnknownQuestion)
from civ2bot.questions import parse_question as _parse_question
from civ2bot.world import Town, Government, Treaty


def plain(q: Any) -> Any:
    """The question with its Answers as the option indices they pick: the tests say which option answers how."""
    if q is None or isinstance(q, UnknownQuestion):
        return q
    changes = {}
    for f in fields(q):
        v = getattr(q, f.name)
        if isinstance(v, Answer):
            changes[f.name] = v.option
        elif isinstance(v, Mapping) and any(isinstance(x, Answer) for x in v.values()):
            changes[f.name] = {k: x.option if isinstance(x, Answer) else x for k, x in v.items()}
    return replace(q, **changes) if changes else q


def parse_question(*args: Any, **kwargs: Any) -> Any:
    kwargs.setdefault("rules", RULES)
    return plain(_parse_question(*args, **kwargs))


class QuestionTest(unittest.TestCase):
    def test_advances(self) -> None:
        self.assertEqual(parse_question("RESEARCH", ("Alphabet", "Pottery"), {}, None),
                         ChooseResearch("RESEARCH", (A["Alphabet"], A["Pottery"])))
        self.assertIsInstance(parse_question("RESEARCH", ("Alphabet", "Cold Fusion"), {}, None), UnknownQuestion)
        self.assertIsInstance(parse_question("TAKECIV", ("Pottery",), {}, None), ChooseAdvanceTaken)

    def test_government_by_its_word_and_a_renamed_one_left_out(self) -> None:
        q = parse_question("PICKGOVT", ("Despotism", "Monarchy", "Tribal Council"), {}, None)
        assert isinstance(q, ChooseGovernment)
        self.assertEqual(dict(q.options), {Government.DESPOTISM: "Despotism", Government.MONARCHY: "Monarchy"})

    def test_a_revolution_offered_with_the_government_learnt(self) -> None:
        q = parse_question("AUTOMONARCHY", ("Not just yet.", "Begin revolution."), {}, None)
        self.assertEqual(q, OfferRevolution("AUTOMONARCHY", Government.MONARCHY, 1, 0))
        q = parse_question("AUTOREV", ("No, Monarchy is working out fine.", "Begin revolution."),
                           {"STRING0": "Republic", "STRING1": "Monarchy"}, None)
        assert isinstance(q, OfferRevolution)
        self.assertEqual((q.government, q.begin, q.decline), (Government.REPUBLIC, 1, 0))
        q = parse_question("AUTOREV", ("No, Despotism is working out fine.", "Begin revolution."),
                           {"STRING0": "The Republic", "STRING1": "Despotism"}, None)
        assert isinstance(q, OfferRevolution)
        self.assertIs(q.government, Government.REPUBLIC)

    def test_confirmations(self) -> None:
        self.assertEqual(parse_question("DISBAND", ("No", "Yes"), {"STRING0": "Warriors"}, None),
                         ConfirmDisband("DISBAND", U("Warriors"), 1, 0))
        self.assertEqual(parse_question("LONGMOVE", ("Yes", "No"), {}, None), ContinueMoving("LONGMOVE", 0, 1))

    def test_a_caravan_built_is_asked_its_goods_and_the_choice_confirmed(self) -> None:
        from civ2bot.questions import ChooseTradeGoods, ConfirmTradeGoods, FundsLow
        q = parse_question("CARAVANBUILT", ("Silk", "Coal", "Copper", "Food Supplies"),
                           {"STRING0": "Konigsberg", "STRING1": "Caravan"}, None)
        from civ2bot.world import Good
        self.assertEqual(q, ChooseTradeGoods("CARAVANBUILT", Town("Konigsberg"), U("Caravan"),
                                             (Good.SILK, Good.COAL, Good.COPPER, Good.FOOD)))
        full = _parse_question("CARAVANBUILT", ("Silk", "Coal"), {"STRING0": "Konigsberg", "STRING1": "Caravan"}, None,
                               rules=RULES)
        assert isinstance(full, ChooseTradeGoods)
        self.assertEqual((int(full.choose(Good.COAL)), int(full.choose("silk"))), (1, 0))
        self.assertEqual(parse_question("CARACONFIRM", ("Confirmed.", "Reconsider."), {"STRING0": "Silk"}, None),
                         ConfirmTradeGoods("CARACONFIRM", Good.SILK, 0, 1))
        self.assertEqual(parse_question("TAXES", ("Continue", "Change Tax Rate"), {}, None), FundsLow("TAXES", 0, 1))
        self.assertIsInstance(parse_question("TAXES", ("Continue",), {}, None), UnknownQuestion)

    def test_a_caravan_arriving_is_asked_what_it_came_for(self) -> None:
        from civ2bot.questions import CaravanArrives, Delivery
        q = parse_question("CARAVANMENU", ("Keep moving.", "Establish trade route.", "Help build Colossus."), {}, None)
        self.assertEqual(q, CaravanArrives("CARAVANMENU", {Delivery.KEEP: 0, Delivery.TRADE: 1, Delivery.WONDER: 2}))
        # a city building no wonder offers none: the delivery is absent
        q = parse_question("CARAVANMENU", ("Keep moving.", "Establish trade route."), {}, None)
        self.assertEqual(q, CaravanArrives("CARAVANMENU", {Delivery.KEEP: 0, Delivery.TRADE: 1}))

    def test_an_attack_that_breaks_a_treaty(self) -> None:
        q = parse_question("ANNOYPEACE", ("Cancel action.", "Break treaty."), {"STRING1": "Egyptians"}, None)
        self.assertEqual(q, ConfirmAttack("ANNOYPEACE", N("Egyptians"), Treaty.PEACE, False, 1, 0))
        q = parse_question("ANNOY", ("Cancel action.", "Declare war."), {"STRING1": "Aztecs"}, None)
        assert isinstance(q, ConfirmAttack)
        self.assertIsNone(q.treaty)                                       # contact only: the same Treaty a Relation has
        q = parse_question("ANNOYVASSAL", ("Cancel action.", "Declare war."), {"STRING1": "Aztecs"}, None)
        self.assertEqual(q, ConfirmAttack("ANNOYVASSAL", N("Aztecs"), None, True, 1, 0))
        from civ2bot.questions import Pretext
        q = parse_question("PRETEXT", ("No thanks.", "Declare war on Greeks."), {"STRING0": "Greeks"}, None)
        self.assertEqual(q, Pretext("PRETEXT", N("Greeks"), None, 1, 0))
        q = parse_question("PRETEXTALLIED", ("No thanks.", "Cancel alliance."), {"STRING0": "Greeks"}, None)
        self.assertEqual(q, Pretext("PRETEXTALLIED", N("Greeks"), Treaty.ALLIANCE, 1, 0))

    def test_diplomacy(self) -> None:
        self.assertEqual(parse_question("PARLEYREQUEST", ('"Go away"', '"Granted"'), {}, "Germans"),
                         AudienceRequest("PARLEYREQUEST", N("Germans"), 1, 0))
        menu = ('"Consider this discussion complete."', '"Suggest a permanent strategic alliance."',
                '"Suggest a permanent peace treaty."', '"Have a proposal to make..."')
        q = parse_question("DIPLOMACY", menu, {}, "Chinese")
        assert isinstance(q, ReplyToEmissary)
        self.assertEqual(dict(q.replies), {Reply.END: 0, Reply.ALLIANCE: 1, Reply.PEACE: 2, Reply.PROPOSAL: 3})

    def test_the_turns_other_questions(self) -> None:
        self.assertEqual(parse_question("COUNCILTIME", ("Consult High Council.", "No thanks, too busy."), {}, None),
                         HighCouncil("COUNCILTIME", 0, 1))
        self.assertEqual(parse_question("CITYBUILT", ("Zoom to City", "Continue"), {}, None), CityNews("CITYBUILT", 1))
        self.assertEqual(parse_question("NAMECITY", (), {}, None, suggested=" Rome "), NameCity("NAMECITY", "Rome"))

    def test_what_is_not_named_is_the_unknown_question(self) -> None:
        q = parse_question("SOMETHINGELSE", ("OK",), {}, None, buttons=("OK", "Cancel"), title="Odd")
        self.assertEqual(q, UnknownQuestion("SOMETHINGELSE", "Odd", ("OK",), ("OK", "Cancel")))
        self.assertEqual((q.first.option, q.first.button, q.cancel and q.cancel.button), (0, "OK", "Cancel"))
        self.assertIsInstance(parse_question("DISBAND", ("Maybe",), {}, None), UnknownQuestion)   # not the options expected

    def test_the_scarcest_part_is_an_answer(self) -> None:
        """The raw question, answers and all (the helper above reckons in indices and hid this once: b037's fifth
        seat raised TypeError nine times in a row comparing two Answers)."""
        from civ2bot.questions import ChooseSpaceshipPart, SpaceshipPart
        q = _parse_question("COMPONENT", ["Propulsion (1 so far)", "Fuel       (0 so far)"], {}, None)
        assert isinstance(q, ChooseSpaceshipPart)
        self.assertEqual((int(q.scarcest), q.scarcest.label.split("(")[0].strip()), (1, "Fuel"))

    def test_an_answer_is_bound_to_its_question(self) -> None:
        q = _parse_question("DISBAND", ("No", "Yes"), {"STRING0": "Warriors"}, None, rules=RULES)
        assert isinstance(q, ConfirmDisband)
        self.assertEqual((q.yes.topic, int(q.yes), q.yes.label, str(q.no)), ("DISBAND", 1, "Yes", "No"))
        r = _parse_question("RESEARCH", ("Alphabet", "Masonry"), {}, None, rules=RULES)
        assert isinstance(r, ChooseResearch)
        self.assertEqual((int(r.choose(A["Masonry"])), r.choose(A["Masonry"]).label), (1, "Masonry"))
        from civ2bot.questions import NotOffered
        with self.assertRaises(NotOffered):
            r.choose(A["Pottery"])




class SpaceshipPartTest(unittest.TestCase):
    def test_the_kind_the_ship_has_fewest_of(self) -> None:
        from civ2bot.questions import ChooseSpaceshipPart, SpaceshipPart
        q = parse_question("COMPONENT", ["Propulsion (1 so far)", "Fuel       (0 so far)"], {}, None)
        assert isinstance(q, ChooseSpaceshipPart)
        self.assertTrue(q.component)
        self.assertEqual(dict(q.built), {SpaceshipPart.PROPULSION: 1, SpaceshipPart.FUEL: 0})
        self.assertEqual(int(q.scarcest), 1)
        m = parse_question("MODULE", ["Habitation   (1 so far)", "Life Support (1 so far)", "Solar Panel  (0 so far)"],
                           {}, None)
        assert isinstance(m, ChooseSpaceshipPart)
        self.assertFalse(m.component)
        self.assertEqual(m.scarcest, 2)
        even = parse_question("MODULE", ["Habitation   (0 so far)", "Life Support (0 so far)", "Solar Panel  (0 so far)"],
                              {}, None)
        assert isinstance(even, ChooseSpaceshipPart)
        self.assertEqual(even.scarcest, 0)
        self.assertEqual((m.best, even.best, q.best), (2, 0, 1))

    def test_a_module_beyond_a_whole_set_keeps_the_chance(self) -> None:
        """b113's Romans: two modules done in one turn on a ship of one set - the scarcest's tie made the second a
        habitation (2/1/1, 33 %), a solar panel keeps 100 %; then a life support, then the next set's habitation."""
        from civ2bot.questions import ChooseSpaceshipPart

        def module(h: int, s: int, p: int) -> ChooseSpaceshipPart:
            q = parse_question("MODULE", [f"Habitation   ({h} so far)", f"Life Support ({s} so far)",
                                          f"Solar Panel  ({p} so far)"], {}, None)
            assert isinstance(q, ChooseSpaceshipPart)
            return q
        self.assertEqual(module(1, 1, 1).scarcest, 0)
        self.assertEqual(module(1, 1, 1).best, 2)
        self.assertEqual(module(1, 1, 2).best, 1)
        self.assertEqual(module(1, 2, 2).best, 0)
        self.assertEqual((module(1, 0, 0).best, module(0, 0, 0).best), (1, 0))


if __name__ == "__main__":
    unittest.main()


class PillageTest(unittest.TestCase):
    def test_what_to_destroy(self) -> None:
        from civ2bot.questions import ChoosePillage
        from civ2bot.world import Improvement
        q = parse_question("PILLAGEWHAT", ["Irrigation", "Road"], {}, None)
        self.assertEqual(q, ChoosePillage("PILLAGEWHAT", {Improvement.IRRIGATION: 0, Improvement.ROAD: 1}))
        self.assertEqual(parse_question("PILLAGEWHAT", ["Airbase", "Road"], {}, None),
                         ChoosePillage("PILLAGEWHAT", {Improvement.AIRBASE: 0, Improvement.ROAD: 1}))


class NamedAdvisorQuestionsTest(unittest.TestCase):
    def test_an_emissary_and_a_settler_that_would_empty_its_city(self) -> None:
        from civ2bot.questions import SettlerDisbandsCity
        q = parse_question("EMISSARY", ['"Yes. I will grant an audience."', '"No. Send him away."'],
                           {"STRING3": "Mongols"}, "Mongol")
        self.assertEqual(q, AudienceRequest("EMISSARY", N("Mongols"), 0, 1))   # the AI's emissary: one question with a human's
        q = parse_question("EMISSARY", ['"Yes. I will grant an audience."', '"No. Send him away."', "Check Intelligence"],
                           {}, "Mongol")
        self.assertEqual(q, AudienceRequest("EMISSARY", N("Mongols"), 0, 1))   # no STRING3: the title's adjective
        q = parse_question("GHOSTTOWN", ["Delay Settler production.", "Build Settlers anyway (disbands city)."],
                           {"STRING0": "Pisae", "STRING1": "Settlers"}, None)
        self.assertEqual(q, SettlerDisbandsCity("GHOSTTOWN", Town("Pisae"), 0, 1))

    def test_a_bribe_met_on_the_way_a_tired_attack_and_a_landfall(self) -> None:
        """b379-b381 answered these blind (UnknownQuestion): 121 bribe offers in one match, the attacks and the steps
        ashore."""
        from civ2bot.questions import BribeOffer, Disembark, TiredAttack
        q = parse_question("DESERT2", ["Forget it.", "Pay 208 gold."],
                           {"STRING0": "Babylonian", "STRING1": "Phalanx", "NUMBER0": 208}, None, rules=RULES)
        self.assertIsInstance(q, BribeOffer)
        assert isinstance(q, BribeOffer)
        self.assertEqual((q.unit_kind, q.price, q.forget, q.pay), (U("Phalanx"), 208, 0, 1))
        q = parse_question("FATIGUE", ['"Charge!"', '"Then let them rest."'], {"NUMBER0": 1, "NUMBER1": 3}, None)
        self.assertEqual(q, TiredAttack("FATIGUE", 1, 3, 0, 1))
        q = parse_question("LANDFALL", ["Stay With Ships", "Make Landfall"], {}, None)
        self.assertEqual(q, Disembark("LANDFALL", 0, 1))



class FavourTest(unittest.TestCase):
    def test_a_proposal_to_make(self) -> None:
        from civ2bot.proposals import Request
        from civ2bot.questions import FavourToAsk
        q = parse_question("FAVORMENU", ["Never mind.", "Ask to exchange knowledge.",
                                         "Ask to declare war against an enemy.", "Ask to share world maps."], {}, None)
        self.assertEqual(q, FavourToAsk("FAVORMENU", {Request.EXCHANGE_KNOWLEDGE: 1, Request.DECLARE_WAR: 2,
                                                      Request.SHARE_MAPS: 3}, 0))


class KeepPlayingTest(unittest.TestCase):
    def test_after_the_game_s_end(self) -> None:
        from civ2bot.questions import KeepPlaying
        q = parse_question("KEEPPLAYING", ["No, I'm done.", "Yes, keep playing."], {}, None)
        self.assertEqual(q, KeepPlaying("KEEPPLAYING", 0, 1))


class GiftTest(unittest.TestCase):
    def test_what_an_audience_offers_and_asks(self) -> None:
        from civ2bot.proposals import Exchange
        from civ2bot.questions import EnemyToAttack, GiftFromCity, GiftToOffer, MoneyToOffer
        q = parse_question("GIFTMENU", ["Never mind.", "Offer knowledge.", "Offer money.", "Offer military unit."], {},
                           "Roman")
        self.assertEqual(q, GiftToOffer("GIFTMENU", {Exchange.KNOWLEDGE: 1, Exchange.MONEY: 2, Exchange.UNITS: 3}, 0))
        q = parse_question("MONEYGIFT", ['"Never mind."', "Offer 750 Gold", "Offer 1500 Gold"], {}, "Roman")
        self.assertEqual(q, MoneyToOffer("MONEYGIFT", {750: 1, 1500: 2}, 0))
        q = parse_question("MILITARYSOURCE", ["Madrid", "Cordoba"], {}, None)
        self.assertEqual(q, GiftFromCity("MILITARYSOURCE", {Town("Madrid"): 0, Town("Cordoba"): 1}))
        q = parse_question("MUSTATTACK", ["Never mind.", "Japanese", "Germans"], {}, "Roman")
        self.assertEqual(q, EnemyToAttack("MUSTATTACK", {N("Japanese"): 1, N("Germans"): 2}, 0))
        # without the rules to name the peoples by, the question is not guessed at
        self.assertEqual(type(parse_question("MUSTATTACK", ["Never mind.", "Japanese"], {}, "Roman", rules=None)).__name__,
                         "UnknownQuestion")


class AirliftTest(unittest.TestCase):
    def test_enemy_fighters_near(self) -> None:
        from civ2bot.questions import AirliftAtRisk
        self.assertEqual(parse_question("ENEMYFIGHTERS", ["Cancel airlift.", "Proceed."], {}, None),
                         AirliftAtRisk("ENEMYFIGHTERS", 1, 0))


class ExpelTest(unittest.TestCase):
    def test_a_captured_unit_is_expelled_attacked_or_left(self) -> None:
        from civ2bot.questions import ExpelUnit
        q = parse_question("EXPEL", ("Expel Diplomat.", "Attack Diplomat.", "Never mind."),
                           {"STRING0": "Babylonian", "STRING1": "Diplomat"}, None)
        self.assertEqual(q, ExpelUnit("EXPEL", N("Babylonians"), U("Diplomat"), 0, 1, 2))
