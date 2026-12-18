import unittest

from civ2bot.dev.rules_fixture import A, I, N, P, RULES, T, U

from civ2bot.events import (WithdrawalDemanded, RuleExplained, OurTurn, AirliftIntercepted, CityBuilt, EVENT_TOPICS, FightersScrambled, NuclearAttackStopped, NuclearBlast, OutOfFuel, TradeRouteEstablished, TreatyChange, TreatyChanged,
                            WonderProgress, WonderStage, parse_event, Ranking, RuleSubject)
from civ2bot.world import Good, Improvement, Town, Treaty


class ParseEventTest(unittest.TestCase):
    def test_the_commonest_notices_of_a_match(self) -> None:
        """The dialogs a bot answers most often (a week's campaign: 53,000 OURTURNTOMOVE ...), each typed."""
        from civ2bot.events import (CityDemands, CityFounded, CityWindowInTheWay, FoodShortage,
                                    GrowthNeeds, HistoryWritten, OurTurn, PopulationMilestone)
        self.assertEqual(parse_event("OURTURNTOMOVE", {"STRING0": "Emperor", "STRING1": "Abe Lincoln"}, rules=RULES),
                         OurTurn("OURTURNTOMOVE", "Emperor", "Abe Lincoln"))
        from civ2bot.events import NobodyConnected
        self.assertEqual(parse_event("NOONESHOWED", {"STRING0": "Local Area Network (TCP/IP)"}, rules=RULES),
                         NobodyConnected("NOONESHOWED", "Local Area Network (TCP/IP)"))
        from civ2bot.events import AudienceEnded, Dismissal
        self.assertEqual(parse_event("PARLEYCANCEL", {}, message="The Egyptians have broken off negotiations!", rules=RULES),
                         AudienceEnded("PARLEYCANCEL", N("Egyptians"), Dismissal.BROKEN_OFF))
        self.assertEqual(parse_event("CASUALTY", {"STRING0": "King", "STRING1": "Hammurabi"}, rules=RULES),
                         OurTurn("CASUALTY", "King", "Hammurabi", 1))
        self.assertEqual(parse_event("CASUALTIES", {"STRING0": "King", "STRING1": "Hammurabi", "NUMBER0": 3}, rules=RULES),
                         OurTurn("CASUALTIES", "King", "Hammurabi", 3))
        # b769 s1: the placeholders came empty, the dialog's title held our ruler
        self.assertEqual(parse_event("OURTURNTOMOVE", {}, message="It is our turn to move our units.", rules=RULES,
                                     title="Comrade Hammurabi"), OurTurn("OURTURNTOMOVE", "Comrade", "Hammurabi"))
        self.assertEqual(parse_event("CASUALTY", {}, rules=RULES, title="High Priest Hammurabi"),
                         OurTurn("CASUALTY", "High Priest", "Hammurabi", 1))
        self.assertIsNone(parse_event("OURTURNTOMOVE", {}, rules=RULES, title="Comrade Nobody Known"))
        self.assertEqual(parse_event("FOUNDED", {"STRING0": "Rome", "STRING1": "4000 B.C."}, rules=RULES),
                         CityFounded("FOUNDED", Town("Rome"), -4000))
        self.assertEqual(parse_event("FOODSHORTAGE", {"STRING0": "Babylon"}, rules=RULES), FoodShortage("FOODSHORTAGE", Town("Babylon")))
        self.assertEqual(parse_event("FURTHERGROWTH", {"STRING0": "Bremen", "STRING1": "Aqueduct"}, rules=RULES),
                         GrowthNeeds("FURTHERGROWTH", Town("Bremen"), T("Aqueduct")))
        from civ2bot.world import CustomGood, Good
        self.assertEqual(parse_event("CITYINFO", {"STRING0": "Atlanta", "STRING1": "American", "STRING2": "Dye",
                                                  "STRING3": "Gems", "STRING4": "(Silk)"}, rules=RULES),
                         CityDemands("CITYINFO", Town("Atlanta"), N("American"), (Good.DYE, Good.GEMS, Good.SILK),
                                     (True, True, False)))
        odd = parse_event("CITYINFO", {"STRING0": "Atlanta", "STRING1": "American", "STRING2": "Dye",
                                       "STRING3": "Spam", "STRING4": "Silk"}, rules=RULES)
        assert isinstance(odd, CityDemands)
        self.assertEqual(odd.goods[1], CustomGood("Spam"))                       # a scenario's own good
        self.assertIsNone(parse_event("CITYINFO", {"STRING0": "Atlanta", "STRING1": "American", "STRING2": "Dye"}, rules=RULES))
        self.assertEqual(parse_event("FERTILE", {"STRING0": "x", "STRING1": "Roman", "STRING2": "100,000"}, rules=RULES),
                         PopulationMilestone("FERTILE", N("Roman"), 100000))
        self.assertEqual(parse_event("HISTORY", {"STRING1": "Herodotus", "STRING2": "LARGEST"}, rules=RULES),
                         HistoryWritten("HISTORY", "Herodotus", Ranking.LARGEST))
        self.assertEqual(parse_event("CITYMODAL1", {}, rules=RULES), CityWindowInTheWay("CITYMODAL1"))

    def test_the_historian_lists_the_civilizations_best_first(self) -> None:
        from civ2bot.events import HistoryPlace, HistoryRank, HistoryWritten
        # the notice's text as the game showed it (b266 t360), joined as Decision.message joins it
        text = ("Livy completes his epic history: 'The WEALTHIEST Civilizations in the World'  "
                "1.  The Glorious Civilization of the Greeks 2.  The Great Civilization of the Romans")
        self.assertEqual(parse_event("HISTORY", {"STRING1": "Livy", "STRING2": "WEALTHIEST"}, message=text, rules=RULES),
                         HistoryWritten("HISTORY", "Livy", Ranking.WEALTHIEST,
                                        (HistoryPlace(1, HistoryRank.GLORIOUS, N("Greeks")),
                                         HistoryPlace(2, HistoryRank.GREAT, N("Romans")))))

    def test_the_apollo_program_reveals_the_world(self):
        from civ2bot.events import WorldRevealed
        self.assertEqual(parse_event("ASTRONAUTS", {}, rules=RULES), WorldRevealed("ASTRONAUTS"))
        self.assertEqual(parse_event("NOWATER", {}, rules=RULES), RuleExplained("NOWATER", RuleSubject.NO_WATER_ACCESS))

    def test_the_space_race(self) -> None:
        from civ2bot.events import SpaceshipArrived, SpaceshipDestroyed, SpaceshipLaunched
        self.assertEqual(parse_event("LAUNCHED", {"STRING0": "Spanish", "NUMBER0": 975}, rules=RULES),
                         SpaceshipLaunched("LAUNCHED", N("Spanish"), 975))
        self.assertEqual(parse_event("EAGLEHASLANDED", {"STRING0": "Spanish"}, rules=RULES),
                         SpaceshipArrived("EAGLEHASLANDED", N("Spanish")))
        self.assertEqual(parse_event("FUEL", {}, rules=RULES), OutOfFuel("FUEL"))
        self.assertEqual(parse_event("SCRAMBLE", {"STRING0": "Japanese", "STRING1": "Fighter", "STRING2": "Kyoto"}, rules=RULES),
                         FightersScrambled("SCRAMBLE", N("Japanese"), U("Fighter"), Town("Kyoto")))
        from civ2bot.events import EnemyLanded
        self.assertEqual(parse_event("LANDING", {"STRING0": "Japanese", "STRING1": "Lugdunum"}, rules=RULES),
                         EnemyLanded("LANDING", N("Japanese"), Town("Lugdunum")))
        self.assertEqual(parse_event("SHOTDOWN", {"STRING0": "Japanese"}, rules=RULES), AirliftIntercepted("SHOTDOWN", by=N("Japanese")))
        self.assertEqual(parse_event("SDI", {"STRING0": "Kyoto"}, rules=RULES), NuclearAttackStopped("SDI", Town("Kyoto")))
        self.assertEqual(parse_event("PLANTEDNUKE", {"STRING0": "Kashgar"}, rules=RULES), NuclearBlast("PLANTEDNUKE", Town("Kashgar")))
        self.assertEqual(parse_event("REJECT0", {"STRING0": "Enraged Japanese"}, "Japanese", rules=RULES),
                         TreatyChanged("REJECT0", TreatyChange.WAR_DECLARED, N("Japanese")))
        self.assertIsNone(parse_event("REJECT0", {"STRING0": "Enraged Japanese"}, rules=RULES))
        self.assertEqual(parse_event("CENTAURI", {"STRING0": "A.D. 223", "STRING1": "10,000", "STRING2": "French",
                                                  "STRING3": "A.D. 239"}, rules=RULES),
                         SpaceshipArrived("CENTAURI", N("French")))
        self.assertEqual(parse_event("SPACEDESTROYED", {"STRING0": "Spanish"}, rules=RULES),
                         SpaceshipDestroyed("SPACEDESTROYED", N("Spanish")))

    def test_what_the_other_side_is_told(self) -> None:
        from civ2bot.events import CityInvestigated, MissileAttack, UnitBribed
        self.assertEqual(parse_event("DESERTED", {"STRING0": "Japanese", "STRING1": "Phalanx", "STRING2": "Spanish"}, rules=RULES),
                         UnitBribed("DESERTED", N("Japanese"), U("Phalanx"), N("Spanish")))
        self.assertEqual(parse_event("ENEMYINVESTIGATE", {"STRING0": "Spanish", "STRING1": "Kyoto"}, rules=RULES),
                         CityInvestigated("ENEMYINVESTIGATE", N("Spanish"), Town("Kyoto")))
        self.assertEqual(parse_event("MISSILEATTACK", {"STRING0": "Kyoto"}, rules=RULES), MissileAttack("MISSILEATTACK", Town("Kyoto")))

    def test_what_an_agent_did_to_a_city(self) -> None:
        """b591 s2 t188: "Spanish steal Trade." came as an UnknownEvent - the theft, and the sabotage reports, typed."""
        from civ2bot.events import AdvanceStolen, ImprovementSabotaged, ProductionSabotaged
        self.assertEqual(parse_event("STEAL", {"STRING0": "Spanish", "STRING1": "Trade"}, rules=RULES),
                         AdvanceStolen("STEAL", N("Spanish"), A["Trade"]))
        self.assertEqual(parse_event("SABOTAGEONE", {"STRING0": "Temple"}, rules=RULES),
                         ImprovementSabotaged("SABOTAGEONE", T("Temple")))
        self.assertEqual(parse_event("SABOTAGETWO", {"STRING0": "Kyoto"}, rules=RULES),
                         ProductionSabotaged("SABOTAGETWO", Town("Kyoto")))
        self.assertIsNone(parse_event("STEAL", {"STRING0": "Spanish", "STRING1": "Nonsense"}, rules=RULES))

    def test_the_climate(self) -> None:
        from civ2bot.events import CelebrationEnded, GlobalWarming, NuclearMeltdown, Pollution
        self.assertEqual(parse_event("FEARWARMING", {}, rules=RULES), GlobalWarming("FEARWARMING", feared=True))
        self.assertEqual(parse_event("GLOBALWARMING", {}, rules=RULES), GlobalWarming("GLOBALWARMING"))
        self.assertEqual(parse_event("POLLUTION", {"STRING0": "Tabriz"}, rules=RULES), Pollution("POLLUTION", Town("Tabriz")))
        self.assertEqual(parse_event("CHERNOBYL", {"STRING0": "Kyoto"}, rules=RULES), NuclearMeltdown("CHERNOBYL", Town("Kyoto")))
        self.assertEqual(parse_event("WEDONTLOVEKING", {"STRING0": "Kyoto", "STRING1": "President"}, rules=RULES),
                         CelebrationEnded("WEDONTLOVEKING", Town("Kyoto")))

    def test_the_senate_and_the_forced_treaties(self) -> None:
        from civ2bot.events import Authority, GovernmentFell, Overruled, SenateConsented
        from civ2bot.world import Treaty
        self.assertEqual(parse_event("OVERRULE", {}, rules=RULES), Overruled("OVERRULE", Authority.SENATE))
        self.assertEqual(parse_event("UNOVERPEACE", {}, rules=RULES), Overruled("UNOVERPEACE", Authority.UNITED_NATIONS, Treaty.PEACE))
        self.assertEqual(parse_event("CONTINUEHAWKS", {"STRING1": "Japanese"}, rules=RULES),
                         SenateConsented("CONTINUEHAWKS", Authority.HAWKS, N("Japanese")))
        self.assertEqual(parse_event("REVOLT", {"STRING0": "Madrid"}, rules=RULES), GovernmentFell("REVOLT", city=Town("Madrid")))
        self.assertEqual(parse_event("SENATESCANDAL", {"STRING0": "Spanish"}, rules=RULES),
                         GovernmentFell("SENATESCANDAL", scandal=True))
        self.assertEqual(parse_event("WALLFORCE", {"STRING1": "Japanese", "STRING2": "Spanish"}, rules=RULES),
                         TreatyChanged("WALLFORCE", TreatyChange.PEACE_SIGNED, N("Japanese"), N("Spanish")))

    def test_the_network_game_s_seats(self) -> None:
        from civ2bot.events import ConnectionLost, PlayerJoined, PlayerRetired
        self.assertEqual(parse_event("LOSTCLIENT", {"STRING0": "client1"}, rules=RULES), ConnectionLost("LOSTCLIENT", "client1"))
        self.assertEqual(parse_event("LOSTSERVER", {}, rules=RULES), ConnectionLost("LOSTSERVER", None))
        self.assertEqual(parse_event("SERVERCONNECTTIME", {"STRING0": "Tundra"}, rules=RULES), ConnectionLost("SERVERCONNECTTIME", None))
        self.assertEqual(parse_event("NEWPLAYER", {"STRING0": "rejoiner"}, rules=RULES), PlayerJoined("NEWPLAYER", "rejoiner"))
        self.assertEqual(parse_event("RETIREAI", {"STRING0": "Roman", "STRING1": "Emperor", "STRING2": "Caesar",
                                                  "STRING3": "Romans"}, rules=RULES),
                         PlayerRetired("RETIREAI", "Caesar", N("Romans"), True))

    def test_a_unit_the_city_cannot_support(self) -> None:
        from civ2bot.events import UnitDisbanded
        self.assertEqual(parse_event("SUPPORT", {"STRING0": "Neapolis", "STRING1": "Trireme"}, rules=RULES),
                         UnitDisbanded("SUPPORT", Town("Neapolis"), U("Trireme")))

    def test_city_built(self) -> None:
        e = parse_event("BUILT", {"STRING0": "Cordoba", "STRING1": "Temple", "STRING3": "builds"}, rules=RULES)
        self.assertEqual(e, CityBuilt("BUILT", Town("Cordoba"), T("Temple")))

    def test_foreign_wonder_carries_the_people(self) -> None:
        e = parse_event("BUILT2", {"STRING0": "Osaka", "STRING1": "Hanging Gardens", "STRING2": "Japanese", "STRING3": "builds"}, rules=RULES)
        self.assertEqual(e, CityBuilt("BUILT2", Town("Osaka"), T("Hanging Gardens"), N("Japanese")))

    def test_numbers_stay_numbers(self) -> None:
        e = parse_event("CARAVAN", {"STRING0": "Cloth", "NUMBER0": 32, "STRING1": "Madrid", "STRING2": "Kyoto"}, rules=RULES)
        self.assertEqual(e, TradeRouteEstablished("CARAVAN", Good.CLOTH, Town("Madrid"), Town("Kyoto"), 32))

    def test_fixed_values(self) -> None:
        e = parse_event("ALMOSTWONDER", {"STRING1": "Japanese", "STRING2": "Hanging Gardens"}, rules=RULES)
        self.assertEqual(e, WonderProgress("ALMOSTWONDER", N("Japanese"), T("Hanging Gardens"), WonderStage.NEARLY_COMPLETE))
        e = parse_event("SENATEPEACE", {"STRING1": "Roman"}, rules=RULES)
        from civ2bot.events import Authority
        self.assertEqual(e, TreatyChanged("SENATEPEACE", TreatyChange.PEACE_SIGNED, N("Roman"), forced_by=Authority.SENATE))

    def test_the_advisors_reports_and_what_emissaries_say(self) -> None:
        """The campaign's commonest dialogs left untyped before (tools/harvest.py): typed."""
        from civ2bot.events import (AdvanceDiscovered, AudienceEnded, CaravanHelpedWonder, DeclineReason, Dismissal,
                                    EmissaryGreeting, FoodCaravanArrived, GameSaved, ProposalDeclined,
                                    ParadropSighted, AmphibiousAssault, ParleyAnswered, ResearchBlocked, RuleExplained, UnitsLost,
                                    UnitsWithdrawn, WithdrawalDemanded, WonderExpired)
        self.assertEqual(parse_event("RESEARCHNONE", {"STRING0": "Sanitation"}, rules=RULES), ResearchBlocked("RESEARCHNONE", A["Sanitation"]))
        self.assertEqual(parse_event("SAVEOK", {"STRING0": "King", "STRING1": "Caesar", "STRING2": "Romans", "STRING3": "A.D. 1875"}, rules=RULES),
                         GameSaved("SAVEOK", "King", "Caesar", N("Romans"), 1875))
        self.assertEqual(parse_event("FOODCARAVAN", {"STRING1": "Thebes", "STRING2": "Memphis"}, rules=RULES),
                         FoodCaravanArrived("FOODCARAVAN", Town("Thebes"), Town("Memphis")))
        self.assertEqual(parse_event("CARAVANOTHER", {"STRING0": "Greek", "STRING1": "Silk", "STRING2": "Athens", "STRING3": "Rome", "STRING4": "Dye"}, rules=RULES),
                         TradeRouteEstablished("CARAVANOTHER", Good.SILK, Town("Athens"), Town("Rome"), people=N("Greek")))
        self.assertEqual(parse_event("ADDTOWONDER", {"STRING0": "Rome", "NUMBER0": 50, "NUMBER1": 150}, rules=RULES),
                         CaravanHelpedWonder("ADDTOWONDER", Town("Rome"), 50, 150))
        self.assertEqual(parse_event("ENDWONDER", {"STRING0": "Theory of Gravity", "STRING1": "Great Library"}, rules=RULES),
                         WonderExpired("ENDWONDER", A["Theory of Gravity"], I["Great Library"]))
        self.assertIsNone(parse_event("ENDWONDER", {"STRING0": "Theory of Gravity", "STRING1": "Great Library"}))   # no rulebook
        self.assertIsNone(parse_event("RESEARCHNONE", {"STRING0": "Warp Drive"}, rules=RULES))    # a name it does not know
        self.assertEqual(parse_event("MULTIPLELOSE", {"NUMBER0": 3}, rules=RULES), UnitsLost("MULTIPLELOSE", 3))
        self.assertEqual(parse_event("WITHDRAWN1", {}, rules=RULES), UnitsWithdrawn("WITHDRAWN1", 1))
        self.assertEqual(parse_event("WITHDRAWN", {"NUMBER0": 4}, rules=RULES), UnitsWithdrawn("WITHDRAWN", 4))
        self.assertEqual(parse_event("TOOKCIV", {"STRING0": "Japanese", "STRING1": "Space Flight"}, rules=RULES),
                         AdvanceDiscovered("TOOKCIV", P["Japanese"], A["Space Flight"], theft=True))
        self.assertEqual(parse_event("SIGNNATO", {"STRING0": "Greeks", "STRING1": "Romans", "STRING2": "Aegean", "STRING3": "Zulu"}, rules=RULES),
                         TreatyChanged("SIGNNATO", TreatyChange.ALLIANCE_SIGNED, N("Greeks"), N("Romans"), against=N("Zulu"), pact="Aegean"))
        # GAPE boasts of an advance, not a wonder (b1206 t121: "... as the Vikings demonstrate the wonders of Construction.")
        self.assertEqual(parse_event("GAPE", {"STRING0": "Uncooperative Viking", "STRING1": "Vikings", "STRING2": "Construction"},
                                     rules=RULES),
                         AdvanceDiscovered("GAPE", P["Vikings"], A["Construction"]))
        self.assertEqual(parse_event("ATWAR", {"STRING1": "Zulus"}, speaker="Greek", rules=RULES),
                         ProposalDeclined("ATWAR", N("Greek"), DeclineReason.ALREADY_AT_WAR, N("Zulus")))
        self.assertEqual(parse_event("ATTITUDEALLY", {}, speaker="Greek", rules=RULES),
                         ProposalDeclined("ATTITUDEALLY", N("Greek"), DeclineReason.ALLIANCE_KEPT))
        self.assertEqual(parse_event("PARADROP", {"STRING0": "Japanese", "STRING1": "Paratroopers", "STRING2": "Teurnia"}, rules=RULES),
                         ParadropSighted("PARADROP", N("Japanese"), U("Paratroopers"), Town("Teurnia")))
        self.assertEqual(parse_event("AMPHIBMOTIZE", {"STRING1": "Viking", "STRING2": "Marines"}, rules=RULES),
                         AmphibiousAssault("AMPHIBMOTIZE", N("Viking"), U("Marines")))
        from civ2bot.events import CivilWar, EmpireSplit
        self.assertEqual(parse_event("CIVILWAR", {"STRING0": "Romans", "STRING1": "Veii", "STRING2": "Indian"}, rules=RULES),
                         CivilWar("CIVILWAR", N("Romans"), Town("Veii"), N("Indian")))     # b971 s1 t343, untyped before
        self.assertEqual(parse_event("SCHISM", {"STRING0": "Roman", "STRING1": "Greek"}, rules=RULES),
                         EmpireSplit("SCHISM", N("Roman"), N("Greek")))
        self.assertEqual(parse_event("ACTIVATEALLY", {"STRING1": "Greeks", "STRING2": "Romans", "STRING3": "Zulus"}, rules=RULES),
                         TreatyChanged("ACTIVATEALLY", TreatyChange.WAR_DECLARED, N("Romans"), N("Zulus"), for_ally=N("Greeks")))
        self.assertEqual(parse_event("BREAKCEASE", {"STRING0": "Zulus"}, rules=RULES),
                         TreatyChanged("BREAKCEASE", TreatyChange.WAR_DECLARED, N("Zulus"), by_arms=True, broke=Treaty.CEASE_FIRE))
        self.assertEqual(parse_event("NONCOMBAT", {}, rules=RULES), RuleExplained("NONCOMBAT", RuleSubject.NON_COMBAT_UNITS))
        # a treaty between others, whoever tells it, is one TreatyChanged: a bot tracking the world's wars has one arm
        self.assertEqual(parse_event("ALLYMAKESPEACE", {"STRING0": "Persians", "STRING1": "Japanese"}, rules=RULES),
                         TreatyChanged("ALLYMAKESPEACE", TreatyChange.PEACE_SIGNED, N("Persians"), N("Japanese")))
        self.assertEqual(parse_event("ALLYMAKESWAR", {"STRING0": "Persians", "STRING1": "Japanese"}, rules=RULES),
                         TreatyChanged("ALLYMAKESWAR", TreatyChange.WAR_DECLARED, N("Persians"), N("Japanese")))
        self.assertEqual(parse_event("SIGNALLIED", {"STRING0": "Greeks", "STRING1": "Romans", "STRING2": "Zulus"}, rules=RULES),
                         TreatyChanged("SIGNALLIED", TreatyChange.ALLIANCE_SIGNED, N("Greeks"), N("Romans"), against=N("Zulus")))
        self.assertEqual(parse_event("MERCBETRAY", {"STRING1": "Zulu", "STRING2": "Zulus"}, rules=RULES),
                         TreatyChanged("MERCBETRAY", TreatyChange.WAR_DECLARED, N("Zulus")))
        self.assertEqual(parse_event("CANCELALLY", {}, speaker="Greek", rules=RULES),
                         TreatyChanged("CANCELALLY", TreatyChange.ALLIANCE_CANCELLED, N("Greek")))
        self.assertEqual(parse_event("INTRUDERS", {"STRING1": "Sparta"}, speaker="Greek", rules=RULES),
                         WithdrawalDemanded("INTRUDERS", N("Greek"), Town("Sparta"), True))
        self.assertEqual(parse_event("ANNOYALLIED", {"STRING1": "Greeks"}, rules=RULES), RuleExplained("ANNOYALLIED", RuleSubject.ALLIED_UNITS))
        self.assertEqual(parse_event("COMPLETE2", {"STRING0": "Alpine Troops", "NUMBER0": 148, "NUMBER1": 150}, rules=RULES),
                         RuleExplained("COMPLETE2", RuleSubject.NO_PURCHASE_IN_DISORDER))
        from civ2bot.rulebook import BARBARIANS
        from civ2bot.events import CityCaptured
        self.assertEqual(parse_event("CITYCAPTURE", {"STRING0": "Pompeii", "STRING1": "Barbarians", "NUMBER0": 0}, rules=RULES),
                         CityCaptured("CITYCAPTURE", Town("Pompeii"), BARBARIANS, plundered=0))
        for topic in ("PROVOKE0", "PROVOKE1", "PROVOKE2"):
            self.assertEqual(parse_event(topic, {}, speaker="Greek", rules=RULES),
                             TreatyChanged(topic, TreatyChange.WAR_DECLARED, N("Greek")))
        from civ2bot.events import CapitalMoved
        self.assertEqual(parse_event("ESCAPE", {"STRING1": "Ulundi", "STRING2": "Zulu"}, rules=RULES),
                         CapitalMoved("ESCAPE", N("Zulu"), Town("Ulundi")))
        self.assertEqual(parse_event("ESCAPE2", {"STRING1": "Rome", "STRING2": "Roman", "NUMBER0": 120}, rules=RULES),
                         CapitalMoved("ESCAPE2", N("Roman"), Town("Rome"), 120))
        self.assertEqual(parse_event("NOEXPEL", {"STRING1": "Diplomat"}, rules=RULES),
                         RuleExplained("NOEXPEL", RuleSubject.DIPLOMATIC_IMMUNITY, unit=U("Diplomat")))
        # emissaries: their people from the dialog's title
        self.assertEqual(parse_event("INTRUDER", {"STRING0": "Hostile Japanese", "STRING1": "Edo"}, speaker="Japanese", rules=RULES),
                         WithdrawalDemanded("INTRUDER", N("Japanese"), Town("Edo"), True))
        self.assertEqual(parse_event("PLEASECITIES", {"STRING1": "Cumae", "STRING2": "Japanese"}, speaker="Japanese", rules=RULES),
                         WithdrawalDemanded("PLEASECITIES", N("Japanese"), Town("Cumae"), False))
        self.assertIsNone(parse_event("INTRUDER", {"STRING1": "Edo"}, rules=RULES))                       # no title, no people
        # ... and from the sentence when the dialog came without its placeholders (b385 t501, under a portrait)
        for topic, message, threat in (
                ("PLEASECITIES", '"As a gesture of goodwill between our peoples, we kindly ask that you withdraw your '
                                 'troops from the vicinity of Brundisium and all other Spanish cities."', False),
                ("NEARCITY", '"If you do not leave the vicinity of Brundisium immediately, we shall send our mighty '
                             'armies to drive you out."', True),
                ("INTRUDERS", '"Your troops have violated the territory of Brundisium and other cities.  By the terms '
                              'of our peace treaty, you must withdraw immediately or face the consequences!"', True),
                ("INTRUDER", '"Your troops have violated the territory of our city of Brundisium.  By the terms of '
                             'our peace treaty, you must withdraw immediately or face the consequences!"', True),
                ("ADMIRECITY", '"We see that your troops have turned their greedy eyes towards our glorious city of '
                               'Brundisium.  We demand that you withdraw them immediately!"', True),
                ("PLEASECITY", '"As a gesture of goodwill between our peoples, we kindly ask that you withdraw your '
                               'troops from the vicinity of Brundisium."', False)):
            self.assertEqual(parse_event(topic, {}, speaker="Spanish", message=message, rules=RULES),
                             WithdrawalDemanded(topic, N("Spanish"), Town("Brundisium"), threat), topic)
        self.assertEqual(parse_event("GREETINGS00", {"STRING1": "King", "STRING2": "Alexander", "STRING3": "Greeks"}, speaker="Greek", rules=RULES),
                         EmissaryGreeting("GREETINGS00", N("Greek"), False, "Alexander", "King"))
        self.assertEqual(parse_event("GREETINGS10", {"STRING1": "High Priest", "STRING2": "Tokugawa", "STRING3": "Japanese"}, speaker="Japanese", rules=RULES),
                         EmissaryGreeting("GREETINGS10", N("Japanese"), True, "Tokugawa", "High Priest"))
        self.assertEqual(parse_event("WELCOMEPEACE", {}, speaker="Greek", rules=RULES), EmissaryGreeting("WELCOMEPEACE", N("Greek")))
        self.assertEqual(parse_event("GREETINGS13", {"STRING1": "Tokugawa", "STRING2": "Shogun", "STRING3": "Japanese"}, speaker="Japanese", rules=RULES),
                         EmissaryGreeting("GREETINGS13", N("Japanese"), True, "Tokugawa", "Shogun"))
        # the boast joined to the greeting (b1040 t455: "... Elizabeth I of the English... Our words are backed with
        # NUCLEAR WEAPONS!") comes under the boast's section
        self.assertEqual(parse_event("NUCLEARWEAPONS", {}, speaker="English", rules=RULES),
                         EmissaryGreeting("NUCLEARWEAPONS", N("English"), nuclear=True))
        self.assertEqual(parse_event("ADMIRECITY", {"STRING0": "Receptive Egyptian", "STRING1": "Thebes"}, speaker="Egyptian", rules=RULES),
                         WithdrawalDemanded("ADMIRECITY", N("Egyptian"), Town("Thebes"), True))
        self.assertEqual(parse_event("PATIENCE", {}, speaker="Greek", rules=RULES), AudienceEnded("PATIENCE", N("Greek"), Dismissal.NO_TIME))
        # h622b t300: "Icy Carthaginian Emissary" - "We grow weary of your insolence. Consider yourself warned."
        self.assertEqual(parse_event("ATTITUDE", {}, speaker="Carthaginian", rules=RULES),
                         AudienceEnded("ATTITUDE", N("Carthaginian"), Dismissal.WARNED))
        self.assertEqual(parse_event("CONTINUEWAR", {"STRING0": "Enraged Spanish"}, speaker="Spanish", rules=RULES),
                         AudienceEnded("CONTINUEWAR", N("Spanish"), Dismissal.WAR_GOES_ON))
        self.assertEqual(parse_event("PARLEYBUSY", {}, rules=RULES), ParleyAnswered("PARLEYBUSY", False, True))
        self.assertEqual(parse_event("PARLEYOK", {"STRING0": "Romans"}, rules=RULES), ParleyAnswered("PARLEYOK", True))
        # b046 s2 t154: the game's own request as a unit of ours stepped next to a player's (message only, no params)
        from civ2bot.events import ParleyPending
        self.assertEqual(parse_event("PARLEYWAITING", {}, rules=RULES, message='Our Offer: "We request an audience with '
                                     'Frederick, great leader of the Germans."'), ParleyPending("PARLEYWAITING", N("Germans")))
        self.assertEqual(parse_event("PARLEYWAITING", {"STRING1": "Caesar", "STRING2": "Romans"}, rules=RULES),
                         ParleyPending("PARLEYWAITING", N("Romans")))
        from civ2bot.events import AdvanceDiscovered, AirliftDone, LeaderAppointed, OfferAccepted, RetirementPlanned
        self.assertEqual(parse_event("RID0", {}, speaker="Chinese", rules=RULES), TreatyChanged("RID0", TreatyChange.WAR_DECLARED, N("Chinese")))
        self.assertEqual(parse_event("SNEAK", {"STRING0": "Zulu"}, rules=RULES), TreatyChanged("SNEAK", TreatyChange.WAR_DECLARED, N("Zulu"), by_arms=True))
        self.assertEqual(parse_event("INIT", {}, message="Caesar, you have risen to become leader of the Romans.  May your reign be"
                                                         " long and prosperous.  The Romans have knowledge of Irrigation, Mining, and Roads.", rules=RULES),
                         LeaderAppointed("INIT", "Caesar", N("Romans"), frozenset({Improvement.IRRIGATION, Improvement.MINING, Improvement.ROAD})))
        start = parse_event("INIT", {"STRING0": "Caesar", "STRING1": "Romans", "STRING2": "Irrigation, Mining, Alphabet,  Bronze Working,  and Roads"},
                            rules=RULES)          # an accelerated start: the advances among the settlers' works
        assert isinstance(start, LeaderAppointed)
        self.assertEqual((start.skills, start.advances), (frozenset({Improvement.IRRIGATION, Improvement.MINING, Improvement.ROAD}),
                                                          frozenset({A["Alphabet"], A["Bronze Working"]})))
        self.assertEqual(parse_event("PARLEYACCEPT2", {}, rules=RULES), OfferAccepted("PARLEYACCEPT2", True))
        self.assertEqual(parse_event("PLANRETIRE", {"STRING0": "Consul", "STRING1": "Caesar"}, rules=RULES), RetirementPlanned("PLANRETIRE", "Consul", "Caesar"))
        self.assertEqual(parse_event("BATTERY", {"STRING1": "Coastal Fortress", "STRING2": "Rome"}, rules=RULES), CityBuilt("BATTERY", Town("Rome"), T("Coastal Fortress")))
        self.assertEqual(parse_event("BUILT3", {"STRING0": "Rome", "STRING1": "Temple", "STRING3": "builds"}, rules=RULES),
                         CityBuilt("BUILT3", Town("Rome"), T("Temple"), auto=True))
        self.assertEqual(parse_event("WESHOT", {"STRING0": "Toledo"}, rules=RULES), AirliftIntercepted("WESHOT", False, city=Town("Toledo")))
        self.assertEqual(parse_event("AIRLIFT", {"STRING0": "Rome", "STRING1": "Veii"}, rules=RULES), AirliftDone("AIRLIFT", Town("Rome"), Town("Veii")))
        self.assertEqual(parse_event("CIVADVANCE", {}, message="Roman wise men discover the secret of Mysticism.", rules=RULES),
                         AdvanceDiscovered("CIVADVANCE", P["Romans"], A["Mysticism"]))

    def test_the_games_own_reports_of_others_advances(self) -> None:
        """Notices the game writes in code (topic "?"): read from the sentence."""
        from civ2bot.events import AdvanceDiscovered
        self.assertEqual(parse_event("?", {}, message="Egyptians develop Rocketry! (SAM Missile Battery, AEGIS Cruiser, Cruise Msl., Nuclear Msl.)",
                                     rules=RULES),
                         AdvanceDiscovered("?", P["Egyptians"], A["Rocketry"]))
        r = parse_event("?", {}, message="Sioux acquire Mass Production from the Chinese! (Mass Transit)", rules=RULES)
        self.assertEqual(r, AdvanceDiscovered("?", P["Sioux"], A["Mass Production"], P["Chinese"]))
        assert isinstance(r, AdvanceDiscovered)
        self.assertIs(r.advance, A["Mass Production"])                    # the rulebook's one object, not a copy
        self.assertEqual(parse_event("?", {}, message="Mongols develop Monotheism!", rules=RULES),
                         AdvanceDiscovered("?", P["Mongols"], A["Monotheism"]))
        # ... and one acquired from nobody named (b1213 s1 t67, the first "?" OK dialog after 318296cc)
        self.assertEqual(parse_event("?", {}, message="Romans acquire Horseback Riding!", rules=RULES),
                         AdvanceDiscovered("?", P["Romans"], A["Horseback Riding"]))
        # ... from a wonder (b1213 s2), and with parentheses inside the list (b1211 s1 t293)
        r = parse_event("?", {}, message="Aztecs acquire Gunpowder from the Great Library! (Musketeers)", rules=RULES)
        assert isinstance(r, AdvanceDiscovered)
        self.assertEqual((r.people, r.advance, r.source), (P["Aztecs"], A["Gunpowder"], None))
        self.assertIsNotNone(r.wonder)
        assert r.wonder is not None
        self.assertEqual(r.wonder.name, "Great Library")
        self.assertEqual(parse_event("?", {}, message="Sioux develop The Corporation! ((Capitalization), Freight)",
                                     rules=RULES),
                         AdvanceDiscovered("?", P["Sioux"], A["The Corporation"]))
        self.assertIsNone(parse_event("?", {}, message="Mongols develop Monotheism!"))           # no rulebook: no guess
        self.assertIsNone(parse_event("?", {}, message="Atlanteans develop Monotheism!", rules=RULES))
        self.assertIsNone(parse_event("?", {}, message="Something else entirely.", rules=RULES))
        # sections the game showed without naming them: read by their sentences
        from civ2bot.events import CelebrationEnded, OrderRestored, SpaceshipPartNotNeeded
        self.assertEqual(parse_event("?", {}, message="Order restored in Issus.", rules=RULES), OrderRestored("?", Town("Issus")))
        self.assertEqual(parse_event("?", {}, message="Cannae II builds Library.", rules=RULES), CityBuilt("?", Town("Cannae II"), T("Library")))
        self.assertEqual(parse_event("?", {}, message="'We love the President' celebration cancelled in Zunguin.", rules=RULES),
                         CelebrationEnded("?", Town("Zunguin")))
        self.assertEqual(parse_event("?", {}, message="Naples is building SS Structural, but no more are required.", rules=RULES),
                         SpaceshipPartNotNeeded("?", Town("Naples"), T("SS Structural")))
        self.assertEqual(parse_event("RESTORED", {}, message="Order restored in Issus.", rules=RULES), OrderRestored("RESTORED", Town("Issus")))

    def test_unknown_topic_or_missing_value_gives_none(self) -> None:
        self.assertIsNone(parse_event("NAMECITY", {"STRING0": "x"}, rules=RULES))
        self.assertIsNone(parse_event("BUILT", {"STRING0": "Cordoba"}, rules=RULES))
        self.assertIsNone(parse_event("BUILT", {"STRING0": "", "STRING1": "Temple"}, rules=RULES))
        self.assertIsNone(parse_event("CARAVAN", {"STRING0": "Cloth", "NUMBER0": "32", "STRING1": "a", "STRING2": "b"}, rules=RULES))

    def test_every_topic_parses_with_full_params(self) -> None:
        from dataclasses import fields
        from civ2bot.events import _TOPICS
        # a placeholder's text as its field wants it: a year, a count, a government, a good ... and else a name ("s1")
        shaped = {"Year": "A.D. 1500", "Count": "1,000", "Government": "Monarchy", "AnyGood": "Cloth",
                  "Ranking": "LARGEST", "Uprising": "Peasant revolt", "frozenset[Improvement | Advance]": "Irrigation, Alphabet, and Roads"}
        for topic in EVENT_TOPICS:
            cls, spec = _TOPICS[topic]
            types = {f.name: str(f.type) for f in fields(cls)}
            full: dict[str, str | int] = {**{f"STRING{i}": f"s{i}" for i in range(10)}, **{f"NUMBER{i}": i for i in range(10)}}
            for name, source in spec.items():
                if isinstance(source, str) and source.startswith("STRING"):
                    full[source] = next((v for k, v in shaped.items() if types[name].startswith(k)), full[source])
            self.assertIsNotNone(parse_event(topic, full, "Japanese", rules=RULES), topic)   # an emissary names its people


    def test_a_notice_without_its_placeholders_is_read_from_its_sentence(self) -> None:
        """The game writes some notices itself, placeholders left out (3,847 FOODSHORTAGE, 430 DISORDER in the
        campaign): the fields come from the sentence then."""
        from civ2bot.events import CivilDisorder, FoodShortage, GrowthNeeds, SpaceshipPartNotNeeded
        self.assertEqual(parse_event("DISORDER", {}, message="Civil Disorder in Hispalis.  Mayor flees in panic!", rules=RULES),
                         CivilDisorder("DISORDER", Town("Hispalis")))
        self.assertEqual(parse_event("DISORDER", {}, message="Civil Disorder in Ur-Nammu.  Mayor flees in panic!", rules=RULES),
                         CivilDisorder("DISORDER", Town("Ur-Nammu")))
        self.assertEqual(parse_event("FOODSHORTAGE", {}, message="Thessalonica is running dangerously low on food, Sire!", rules=RULES),
                         FoodShortage("FOODSHORTAGE", Town("Thessalonica")))
        self.assertEqual(parse_event("FURTHERGROWTH", {}, message="Kahun requires Aqueduct for further growth.", rules=RULES),
                         GrowthNeeds("FURTHERGROWTH", Town("Kahun"), T("Aqueduct")))
        self.assertEqual(parse_event("BADSPACE", {}, message="Crete is building SS Structural, but no more are required.", rules=RULES),
                         SpaceshipPartNotNeeded("BADSPACE", Town("Crete"), T("SS Structural")))
        from civ2bot.events import Pollution
        self.assertEqual(parse_event("POLLUTION", {}, message="Pollution near Veii.", rules=RULES), Pollution("POLLUTION", Town("Veii")))
        from civ2bot.events import AdvanceDiscovered, CityFounded
        self.assertEqual(parse_event("CIVADVANCE", {}, message="Roman scientists discover the secret of Future Technology 27.",
                                     rules=RULES),
                         AdvanceDiscovered("CIVADVANCE", P["Romans"], A["Future Technology"]))
        self.assertEqual(parse_event("FOUNDED", {}, message="Naples Founded: A.D. 1875", rules=RULES), CityFounded("FOUNDED", Town("Naples"), 1875))
        self.assertEqual(parse_event("DISORDER", {"STRING0": "Rome"}, message="Civil Disorder in Hispalis.", rules=RULES),
                         CivilDisorder("DISORDER", Town("Rome")))                   # the placeholder wins where it is given
        self.assertIsNone(parse_event("DISORDER", {}, message="Something else entirely", rules=RULES))

    def test_what_a_village_holds_is_a_closed_set(self) -> None:
        """The hut outcomes the campaign saw (52 mercenaries, 17 scrolls, 6 nomads, 5 tribes, 4 hordes, 3 ruins)."""
        from civ2bot.events import (AdvancedTribe, BarbariansFromHut, EmptyHut, HutOutcome, MercenariesJoin, NomadsJoin,
                                    ScrollsOfWisdom)
        found = {topic: parse_event(topic, {}) for topic in ("SURPRISEMERCS", "SURPRISESCROLLS", "SURPRISENOMADS",
                                                              "SURPRISETRIBE", "SURPRISEBARB", "SURPRISENOTHING")}
        self.assertEqual([type(e) for e in found.values()],
                         [MercenariesJoin, ScrollsOfWisdom, NomadsJoin, AdvancedTribe, BarbariansFromHut, EmptyHut])
        self.assertTrue(all(isinstance(e, HutOutcome) for e in found.values()))


class ParseProposalTest(unittest.TestCase):
    def test_tribute_demand(self) -> None:
        from civ2bot.proposals import ProposalKind, parse_proposal
        p = parse_proposal("TRIBUTE2", {"STRING0": "Hostile Mongol", "NUMBER0": 150})
        assert p is not None
        self.assertEqual((p.kind, p.we_pay, p.accept, p.refuse), (ProposalKind.TRIBUTE_DEMAND, 150, 1, 0))

    def test_treaty_offers_accept_with_the_first_reply(self) -> None:
        from civ2bot.proposals import parse_proposal
        from civ2bot.world import Treaty
        p = parse_proposal("PROPOSECEASE", {"STRING0": "Icy Roman", "STRING1": "Roman"})
        assert p is not None
        self.assertEqual((p.treaty, p.accept, p.refuse), (Treaty.CEASE_FIRE, 0, 1))

    def test_help_with_gold_and_advance(self) -> None:
        from civ2bot.proposals import ProposalKind, parse_proposal
        params: dict[str, str | int] = {"STRING0": "x", "STRING1": "Germans", "NUMBER0": 200, "STRING2": "Writing"}
        p = parse_proposal("HELPME2", params, RULES)
        assert p is not None
        self.assertEqual((p.kind, p.against, p.they_pay, p.they_teach), (ProposalKind.JOIN_WAR, N("Germans"), 200, A["Writing"]))
        self.assertIsNone(parse_proposal("HELPME2", params))         # no rules to name the advance by

    def test_every_topic_parses_and_missing_values_give_none(self) -> None:
        from civ2bot.proposals import PROPOSAL_TOPICS, parse_proposal
        full: dict[str, str | int] = {**{f"STRING{i}": f"s{i}" for i in range(10)}, **{f"NUMBER{i}": i + 1 for i in range(10)}}
        for topic in PROPOSAL_TOPICS:
            self.assertIsNotNone(parse_proposal(topic, full, RULES), topic)
        self.assertIsNone(parse_proposal("TRIBUTE0", {}))
        self.assertIsNone(parse_proposal("DIPLOMACY", full))


class ParseOfferTest(unittest.TestCase):
    def test_treaty_offer_as_seen_in_game(self) -> None:
        from civ2bot.proposals import OfferKind, parse_offer
        from civ2bot.world import Treaty
        o = parse_offer("We offer a cease fire.")
        assert o is not None
        self.assertEqual((o.kind, o.treaty, o.gives.is_empty, o.wants.is_empty), (OfferKind.TREATY, Treaty.CEASE_FIRE, True, True))

    def test_money_gift_as_seen_in_game(self) -> None:
        from civ2bot.proposals import OfferKind, parse_offer
        o = parse_offer("We offer the following gifts:\n\nMoney:\n        25 Gold")
        assert o is not None
        self.assertEqual((o.kind, o.gives.gold, o.wants.is_empty), (OfferKind.GIFT, 25, True))

    def test_trade_has_two_sides(self) -> None:
        from civ2bot.proposals import OfferKind, parse_offer
        text = ("We offer a fair and reasonable trade.\n\nWe will give you the following knowledge:\n    Writing\n"
                "    Masonry\n\nBut only in exchange for the following funds:\n    150 Gold")
        o = parse_offer(text, RULES)
        assert o is not None
        self.assertEqual((o.kind, o.gives.advances, o.wants.gold), (OfferKind.TRADE, (A["Writing"], A["Masonry"]), 150))
        unnamed = parse_offer(text)                              # no rules to name the advances by: not guessed at
        assert unnamed is not None
        self.assertEqual((unnamed.kind, unnamed.gives.advances, unnamed.text), (OfferKind.OTHER, (), text))

    def test_barters_as_seen_between_two_human_seats(self) -> None:
        """tools/parley_test.py: the texts the receiving seat's box shows."""
        from civ2bot.proposals import MapScope, OfferKind, Terms, parse_offer
        knowledge = parse_offer("We offer a fair and reasonable trade.\n\nWe will give you the following knowledge:\n"
                                "Astronomy\n\nBut only if you give us the following knowledge:\nBronze Working", RULES)
        assert knowledge is not None
        self.assertEqual((knowledge.kind, knowledge.gives, knowledge.wants),
                         (OfferKind.TRADE, Terms(advances=(A["Astronomy"],)), Terms(advances=(A["Bronze Working"],))))
        funds = parse_offer("We offer a fair and reasonable trade.\n\nWe will give you the following knowledge:\n"
                            "Mysticism\n\nBut only in exchange for the following funds:\n        30 Gold", RULES)
        assert funds is not None
        self.assertEqual((funds.gives, funds.wants), (Terms(advances=(A["Mysticism"],)), Terms(gold=30)))
        maps = parse_offer("We offer a fair and reasonable trade.\n\nWe will provide the following information:\n"
                           "Maps of our terrain.\n\nBut only in exchange for the following information:\n"
                           "Maps of your entire territory.")
        assert maps is not None
        self.assertEqual((maps.kind, maps.gives.maps, maps.wants.maps),
                         (OfferKind.TRADE, (MapScope.TERRAIN,), (MapScope.ENTIRE,)))

    def test_a_map_exchange_proposed_is_the_same_map_each_way(self) -> None:
        from civ2bot.proposals import MapScope, OfferKind, parse_offer
        o = parse_offer("We offer the following proposal:\n\nLet us exchange terrain and city maps.")
        assert o is not None
        self.assertEqual((o.kind, o.gives.maps, o.wants.maps),
                         (OfferKind.MAPS, (MapScope.TERRAIN_AND_CITIES,), (MapScope.TERRAIN_AND_CITIES,)))

    def test_empty_and_unknown(self) -> None:
        from civ2bot.proposals import OfferKind, parse_offer
        self.assertIsNone(parse_offer("  \n"))
        o = parse_offer("Hello there")
        assert o is not None
        self.assertEqual(o.kind, OfferKind.OTHER)


class CommerceTest(unittest.TestCase):
    def test_lines_as_seen_in_the_city_window(self) -> None:
        from civ2bot.city import Commodity, TradeRoute, parse_commerce
        c = parse_commerce(["Colosseum", "Supplies: Coal, Salt, (Cloth)", "Demands: Copper, Silver, Gold", "Kyoto Cloth: +2",
                            "New York Food Supplies: +0", "Food: 13"])
        assert c is not None
        self.assertEqual(c.supplies, (Commodity(Good.COAL, True), Commodity(Good.SALT, True), Commodity(Good.CLOTH, False)))
        self.assertEqual(c.routes, (TradeRoute(Town("Kyoto"), Good.CLOTH, 2), TradeRoute(Town("New York"), Good.FOOD, 0)))
        self.assertTrue(c.wants("Gold") and not c.wants("Cloth"))

    def test_other_panel_gives_none(self) -> None:
        from civ2bot.city import parse_commerce
        self.assertIsNone(parse_commerce(["Food: 13", "Trade: 7"]))


class SupplyAndDemandTest(unittest.TestCase):
    def test_rows_as_seen_in_game(self) -> None:
        from civ2bot.advisors import CommodityTrader, parse_traders
        rows = ["Carthage(Carthaginian, 5) Demands Cloth", "Cordoba(6) Demands Cloth", "New York(12) Supplies Cloth", "junk"]
        self.assertEqual(parse_traders(rows, RULES), (CommodityTrader(Town("Carthage"), N("Carthaginians"), 5, False),
                                               CommodityTrader(Town("Cordoba"), None, 6, False),
                                               CommodityTrader(Town("New York"), None, 12, True)))


class UntypedDialogsTest(unittest.TestCase):
    """The dialogs pass 658 saw reach the bot as UnknownEvent, from the recorded notices (title, message) and the
    placeholders GAME.TXT's templates give them."""

    def test_a_cease_fire_between_others(self) -> None:
        # b1210 s1 t224, "Diplomats Report": "The war between the French and the Sioux has ended."
        self.assertEqual(parse_event("WARENDS", {"STRING0": "French", "STRING1": "Sioux"}, rules=RULES),
                         TreatyChanged("WARENDS", TreatyChange.CEASE_FIRE_SIGNED, N("French"), N("Sioux")))

    def test_ships_caught_in_port(self) -> None:
        from civ2bot.events import ShipsCaughtInPort
        # b1206 s1 t474, "Defense Minister": "Roman Artillery catches Viking ships in port!"
        self.assertEqual(parse_event("PEARLHARBOR", {"STRING0": "Roman", "STRING1": "Artillery", "STRING2": "Viking"},
                                     rules=RULES),
                         ShipsCaughtInPort("PEARLHARBOR", N("Roman"), U("Artillery"), N("Viking")))

    def test_a_wonder_captured_or_lost(self) -> None:
        from civ2bot.events import WonderCaptured
        # b1206 s1 t197: "Our troops have captured the Pyramids!" (%STRING2%STRING1: the article, then the wonder)
        self.assertEqual(parse_event("CAPTUREWONDER", {"STRING1": "Pyramids", "STRING2": "the "}, rules=RULES),
                         WonderCaptured("CAPTUREWONDER", T("Pyramids")))
        self.assertEqual(parse_event("CAPTUREWONDER", {"STRING1": "Marco Polo's Embassy", "STRING2": ""}, rules=RULES),
                         WonderCaptured("CAPTUREWONDER", T("Marco Polo's Embassy")))
        self.assertEqual(parse_event("LOSTWONDER", {"STRING1": "Colossus", "STRING2": "the "}, rules=RULES),
                         WonderCaptured("LOSTWONDER", T("Colossus"), lost=True))

    def test_the_transform_order_explained(self) -> None:
        # b1206 s1 t405, "New Order: Transform"
        self.assertEqual(parse_event("NEWXFORM", {}, rules=RULES),
                         RuleExplained("NEWXFORM", RuleSubject.TRANSFORM_ORDER))


class NoticesTypedTest(unittest.TestCase):
    """The notices pass 662 still saw reach the bot as UnknownEvent (pass 663), from the recorded notices."""

    def test_the_paradrop_order_explained(self) -> None:
        # b1212 s1 t351, "New Order: Paradrop": "... airdrop within 10 spaces of any friendly city ..."
        self.assertEqual(parse_event("NEWPARADROP", {"NUMBER0": 10}, rules=RULES),
                         RuleExplained("NEWPARADROP", RuleSubject.PARADROP_ORDER, number=10))

    def test_barracks_sold(self) -> None:
        from civ2bot.events import BarracksSold
        # b1213 s2 t166: "The development of Gunpowder has rendered all existing Barracks obsolete.  Antiquated
        # Barracks sold for 40 gold."
        self.assertEqual(parse_event("BARRACKS", {"STRING0": "Gunpowder", "NUMBER0": 40}, rules=RULES),
                         BarracksSold("BARRACKS", A["Gunpowder"], 40))

    def test_a_bribe_the_treasury_does_not_hold(self) -> None:
        from civ2bot.events import BribeUnaffordable
        # b1211 s2 t310, "Intelligence Advisor": "Viking Engineers will desert for 864 gold." (OK alone)
        self.assertEqual(parse_event("DESERT", {"STRING0": "Viking", "STRING1": "Engineers", "NUMBER0": 864},
                                     rules=RULES),
                         BribeUnaffordable("DESERT", N("Viking"), U("Engineers"), 864))

    def test_our_name_for_broken_word(self) -> None:
        from civ2bot.events import ReputationWarned
        # b1214 s1 t129, "Neutral Mongol Emissary": "Word of your ill-treatment of the Americans has preceeded you ..."
        self.assertEqual(parse_event("NOTORIOUSSMALL", {"STRING0": "Neutral Mongol", "STRING1": "Americans"},
                                     speaker="Mongol", rules=RULES),
                         ReputationWarned("NOTORIOUSSMALL", N("Mongols"), N("Americans")))
        self.assertEqual(parse_event("NOTORIOUSHATE", {"STRING1": "Americans"}, speaker="Mongol", rules=RULES),
                         ReputationWarned("NOTORIOUSHATE", N("Mongols"), N("Americans"), hated=True))

    def test_war_for_troops_kept_on_their_land(self) -> None:
        # b1214 s1 t87, "Enthusiastic American Emissary", after our refusal of their VIOLATOR demand: "So be it!
        # Americans shall long remember your treachery! Prepare yourself for WAR!"
        self.assertEqual(parse_event("VIOLATE", {"STRING1": "Americans"}, speaker="American", rules=RULES),
                         TreatyChanged("VIOLATE", TreatyChange.WAR_DECLARED, N("Americans")))

    def test_units_upgraded_by_a_wonder(self) -> None:
        from civ2bot.events import UnitsUpgraded
        # b1213 s3 t230, "Domestic Advisor": "Leonardo's Workshop upgrades all Musketeers to Riflemen."
        self.assertEqual(parse_event("UPGRADE", {"STRING0": "Musketeers", "STRING1": "Riflemen",
                                                 "STRING2": "Leonardo's Workshop"}, rules=RULES),
                         UnitsUpgraded("UPGRADE", T("Leonardo's Workshop"), U("Musketeers"), U("Riflemen")))
