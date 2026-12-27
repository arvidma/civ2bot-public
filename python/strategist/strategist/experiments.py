"""The Strategist's open experiments: changes played in some matches and not in others, so that their effect can be
read from the matches' logs.

An experiment is a line in `Experiment`: its name and the environment variable that sets its arm - "on", "off", or
"ab" (the default), which draws the arm from the match's salt (SALT_ENV, a value whoever starts the match gives every
seat of it): every seat of a match plays the same arm, matches split evenly, and each experiment splits them its own
way. Without a salt - a bot run by hand, a test - every experiment is on: the Strategist as it is written. An
experiment in UNDRAWN is not drawn: it plays its own default unless its variable says otherwise.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

SALT_ENV = "CIV2BOT_AB_SALT"     # the match's salt: the same in every seat of a match, another in the next match


class Experiment(Enum):
    """An open experiment → the environment variable that sets its arm."""
    H136 = "CIV2BOT_FIRST_OUT_FREE"      # a republic's first unit out of each city makes no one unhappy (weariness)
    H149 = "CIV2BOT_IDLE_NET"            # the attackers a campaign is short of asked of the yards only beyond those
                                         # standing idle on its staging land that its attack reaches (rev 2: not
                                         # withheld from it - operations.idle_netted, allocate's idle_net)
    H148 = "CIV2BOT_FORCE_BY_COST"       # spies in a campaign's force by the same reckoning as its attackers: built
                                         # where one adds more to the strike a shield (strike_gains), walking with
                                         # the force, counted in its odds and wanted force (Arms.bare), several in
                                         # for the walls on the day (sabotage_walls)
    H151 = "CIV2BOT_FORCE_KNEE"          # where not even FORCE_CAP more reach FORCE_ODDS, the force wanted is the force
                                         # in the field, not the whole pool (campaign.force_wanted)
    H152 = "CIV2BOT_HOLD_BY_PROSPECT"    # a treaty's hold reads the go-ahead over the force the campaign builds toward
                                         # (its keep's prospect) where the force at hand gives nothing
                                         # (bot.h152_go_ahead)
    H145 = "CIV2BOT_SCOUT_AHEAD"         # the map's unknown share prices the search (bot.finding), agents walk past the
                                         # foreign cities (bot.circuits), a Diplomat's look charged the Diplomat
                                         # (allocate's honest_looks) - adopted, a switch for its extra save pair
    H146 = "CIV2BOT_IDLE_TO_WORK"        # idle attackers put to work: a march whose treaty hold says break is offered
                                         # through the zones (bot.breaking_aims), side campaigns begun on the idle
                                         # attackers (bot.idle_spare) - adopted, a switch for its extra save pairs
    H153 = "CIV2BOT_KEEP_FOR_NEXT_WAR"   # the attackers kept between and beside the campaigns are those the wars under
                                         # way and the next war (campaign.next_war) want; the surplus beyond them
                                         # goes (operations.kept_for_wars)
    H154 = "CIV2BOT_LAND_SWEEP"          # under bloodlust with no war winnable, attackers explore our own lands' frontier
    #                                     (rev 2, H156: and the frontier facing a city "overseas" that may stand on our land)
                                         # at the sea search's price (bot.land_sweep, allocate's sweep)
    H155 = "CIV2BOT_LIFT_TRIPS"          # an overseas campaign sized and priced by what all our transports (and one to
                                         # build) carry over up to LIFT_TRIPS trips, not one hold (campaign.Lift)
    H158 = "CIV2BOT_DRAWN_DEFENCE"       # the defences the map draws for every known city read where they are drawn:
                                         # the walls of every known city (live, fog or not), a look's worth by what
                                         # only a look shows (intelligence.certainty) - off: walls read near ours only
    H163 = "CIV2BOT_TURN_BACK_COST"      # a force turned back onto a city it turned away from lately is charged the swing
                                         # that turn claimed, faded (campaign.reconsider's `turned_back`)
    H164 = "CIV2BOT_BUILD_TURN_BACK"     # a build turned back to the kind it was turned from lately is charged the
                                         # shields the first change lost, faded (broker.choose_build's `turned_from`)
    H165 = "CIV2BOT_ASSAULT_SHRINKS"     # a city's worth to a conquest counts the citizens its assault costs it: one a
                                         # defender beaten by land where it has no walls (campaign.size_at_fall)
    H166 = "CIV2BOT_INCITE_STAKE"        # an enemy agent near a city of ours whose revolt its people can pay is struck at
                                         # the city's stake, not its own shields (bot.incite_stake, the counterstrike)
    H167 = "CIV2BOT_SLOTS_BY_STRENGTH"   # a city's garrison slots filled by its guards' strength, not their count: the
                                         # slots weak guards leave short asked of the yards (operations.slot_shortfall)
    H168 = "CIV2BOT_HELD_STALLS"         # a strike held back by a peace: its force coming together is no progress, the
                                         # stall clock runs on (bot.held_from_striking)
    H169 = "CIV2BOT_VET_BY_PROSPECT"     # the begin vet's first reconsider reads the prospect over every attacker (the
                                         # trial's measure), so it turns only onto a city a strike reaches
    H170 = "CIV2BOT_RIOT_BEFORE_BUY"     # a city on the buy list: a Spy beside it wrecks its Courthouse (the price at
                                         # once a third lower) or a mood building (its riot halves the price the next
                                         # turn) where the saving outweighs the Spy; a rioting city guessed at half
                                         # (bot.riot_before_buy, operations.buyable_cities' `riot_halves`); rev 2:
                                         # a Spy sent to stand beside a city a buyer walks to (bot.riot_errands);
                                         # rev 3: a city named too dear kept on the list at its price, and a Spy
                                         # sent in at once where its riot would bring it within the budget
    H172 = "CIV2BOT_THREAT_REINFORCES"   # a city at war reinforces from the turn our attackers first stand within
                                         # reach of it, not only from the first fight (garrison.estimate's `threatened`)
    H171 = "CIV2BOT_VET_CYCLE"           # the begin vet's turn back onto a city it tried this turn (a cycle) tries the city
                                         # in hand for its force where its own measure keeps it above nothing
    H173 = "CIV2BOT_ZONES_COUNTED"       # the begin vet's trial and H149's net count only the attackers whose way to the
                                         # campaign's siege tile the zones of control leave open - the march's own test
                                         # (bot._trial_assigned, operations.allocate's `zones_counted`)
    H175 = "CIV2BOT_HOLD_GROUND"         # a waiting unit with slack is sent to no shelter farther from its city than
                                         # it stands (shelter.place's `hold_ground`): the force keeps the ground it made
    H174 = "CIV2BOT_UNITS_ALONE"         # a city in disorder for its units away alone is told by the unhappy its
                                         # improvements leave, not counting the entertainers a calm already made: the
                                         # units-away remedy (retire_for_calm) reaches the city its calm starves
    H177 = "CIV2BOT_DEFEND_FADES"        # DEFEND's hold in the band between DANGER_LEAVE and DANGER_ENTER fades by half
                                         # every DEFEND_FADE turns since the danger last reached DANGER_ENTER
    H179 = "CIV2BOT_SABOTAGE_SIEGE"      # a city found too dear to buy whose Courthouse lost (or its riot) would bring it
                                         # within the budget: Diplomats sabotage it at random, or Spies at the
                                         # lever, until it may (the user's idea; bot.sabotage_siege_gain, siege_errands);
                                         # rev 2: with nothing seen inside, a Diplomat's look first (siege_looks);
                                         # rev 9: the price asked from the tile beside it farthest from the owner's
                                         # capital (bot._approach)
    H182 = "CIV2BOT_SEARCH_HULLS"        # the sea search's ships counted by what the k-th one's share of the search
                                         # pays against its hull and keep, not a flat SEARCH_SHIP_WORTH
                                         # (campaign.search_ships' floor, bot.search_floor)
    H183 = "CIV2BOT_HUNT_ARRIVAL"        # an agent's walk to a city at war priced by its owner's hunting rate learned
                                         # from our losses near its cities - one rate an owner, whatever the city's
                                         # size (the second machine's L24, corrected; operations.arrive_chance,
                                         # bot.hunting), not the flat walk_lost
    H184 = "CIV2BOT_SETTLERS_FIRST"      # a lone capital of H184_SCOUT_SHIELDS shields a turn or fewer builds its first
                                         # Settlers before the opening's scout (bot._settlers_before_scout)
    H185 = "CIV2BOT_GATE_GROWTH"         # an Aqueduct in a city at its gate priced by the citizens it lets in - the food
                                         # surplus the gate wastes at what it would grow, and the next burst's citizens
                                         # past the gate - where more than the flat worth (broker.gate_aqueduct)
    H187 = "CIV2BOT_ENEMY_LANDING"       # a people's landing announced near a city of ours ("Japanese land near
                                         # Lugdunum!") alarms it and our cities within its reach (by kind) as a
                                         # barbarian landing does (bot.alarms) and counts in the threat's landings
    H190 = "CIV2BOT_FOUND_RATE_FIT"      # H111's founding risk at the rate refit to the foundings taken
                                         # (operations.FOUND_RATE_FIT, a fifth of FOUND_RATE): the settlers' offers
                                         # at a site under threat, an escort's worth, a settler waiting for its escort;
                                         # for the threat the game's AI brings only - a player's keeps FOUND_RATE
    H198 = "CIV2BOT_ACTIVE_DEFENCE"      # stage A of the active defence: the counterstrike weighs enemy stacks by their
                                         # turns to a city of ours (tactics.ARRIVAL_TURNS) and draws its line from
                                         # every ground unit that can walk beside the stack this turn with a whole
                                         # move left (tactics.counter_walk), its odds in the measured combat model,
                                         # the relief of the cities it threatens in the line's gain, a walker's turn
                                         # away priced on one turn's evidence (bot.counterstrike), and an AI stack's
                                         # hidden unit at its share (H200's garrison.cover_share)
    H202 = "CIV2BOT_ACTIVE_POOL"         # stage B of the active defence: each cluster of our cities keeps the mobile
                                         # attackers a cost function wants - its worth against the threat, seen and
                                         # expected (barbarians at peace too), each unit's relief against its shields
                                         # and upkeep - claimed at its hub and built where short (pool.py,
                                         # bot.read_pool); a place no stack seen backs claims only a unit no
                                         # campaign counts on (operations.allocate)
    H200 = "CIV2BOT_COVER_SHARE"         # the hidden unit under the top of an AI stack in the open (the map's doubled
                                         # shield) in the counterstrike's line at the chance it is the owner's best
                                         # defender (garrison.cover_share), not for certain; a player's as before
                                         # (bot._counterstrike)
    H195 = "CIV2BOT_FRONT_UNITS"         # where the strongest attacker shown is a power's at war with us, the cities'
                                         # fall (defence.Standing.fall) is fought in its own terms - each attacker
                                         # up to its moves' fights a turn at its hit points, firepower and
                                         # veterancy in combat hit points by the game's draw, wear carried,
                                         # the AI pressing on by its hit points lost against its moves left
                                         # (AI_PRESS_MARGIN, rev 5; L105, L113; exactly at the line AI_PRESS_TIE,
                                         # rev 6, L120) - and, against one City Walls do not stop (the Howitzer), the
                                         # guards without the walls (defence.standings front_units)
    H209 = "CIV2BOT_SENATE_DELIVERY"     # the senate's war price - the conquest's mandate (government.conquest_overruled),
                                         # H67's victory share foreclosed and the slot campaign's worth - at the share
                                         # the war has earned by the cities our campaigns took of late
                                         # (campaign.senate_delivery, bot.senate_delivery); off unless set on
    H210 = "CIV2BOT_FUND_LUXURY"         # under Fundamentalism, whose cities show no discontent to read, a Democracy's
                                         # luxury share is valued at the shortfall its switches from Fundamentalism ran
                                         # beyond the valuation (government.LUXURY_UNREAD, Polity.luxury_unread)
    H211 = "CIV2BOT_STARVING_OUT"        # under a democracy, a unit sent out of a city whose calm it would starve away
                                         # is charged the city (or the fall, the cheaper) over WEARY_TURNS (bot.weariness,
                                         # CityMood.out_starves)
    H213 = "CIV2BOT_WEARY_BY_PLAN"       # under a senate, a unit out in the field charged at least what its home city's
                                         # war weariness costs the realm by the peace plan's own reckoning
                                         # (mood.unit_out_cost, bot.weary_by_plan): a democracy carries a city left
                                         # short with the whole realm's luxury rate
    H214 = "CIV2BOT_GUARD_GOLD"          # the rates review counts the reserve and every guard in danger left unbought
                                         # (broker.danger_gold) as no idle gold, the net that makes it up undamped,
                                         # and keeps no margin for the rates in force while those guards lack gold
                                         # (bot.rates_score's `kept`, review_rates)
    H217 = "CIV2BOT_BOUND_PLACE_DUEL"    # a guard bought for a neighbour is offered its place there at what the purchase
                                         # was priced by (Standing.further_worth: the curve or the duel), not the curve
                                         # alone (operations.allocate's bound_by_duel)
    H219 = "CIV2BOT_RATES_AS_SHOWN"      # the rates review reads a young realm's beakers off the income the tax window
                                         # shows for each option (bot.beakers_shown), not off the present rate's
    H223 = "CIV2BOT_SUPPORT_COUNTED"     # what each city pays for its units is counted from their homes at the turn's
                                         # start (operations.support_by_home), not kept from the city's last window, and
                                         # no city gives up more fighters than it pays for (allocate's retire_paid)
    H232 = "CIV2BOT_BUY_BY_NET"          # the turns a purchase saves counted at the shields the city's units leave its
                                         # yard, not at all it makes (bot.yard_pace, SpareGold.box_a_turn)
    H238 = "CIV2BOT_ROUTES_AS_PAID"      # a caravan's trade cities ordered by what the game pays: the payment's beakers too,
                                         # our cities' trade as shown, whole arrows, the pace caravans keep (trade.as_paid)
    H236 = "CIV2BOT_EARLY_SENATE"        # a trial: the better senate known is taken as soon as no danger presses and no war of
                                         # ours is under way, whatever its valuation says, and held to turn 200
                                         # (government.senate_trial); a campaign its treaty's hold let go is then no war a
                                         # senate is charged for (bot.spared_a_senate)
    H215 = "CIV2BOT_FUTILE_GUARD"        # the front read in the attacker's own units (H195's, defence.standings
                                         # front_units) as the information, and a guard in danger that would not
                                         # change its city's fall on it (defence.Standing.futile) bought by its gain,
                                         # not in an emergency (bot.purchase_candidate); step 1b: each city's
                                         # front is the strongest attacker at war that bears on it
                                         # (defence.front_in_reach), a bomber one fight a turn
    H144 = "CIV2BOT_ATTACK_ALL"         # a scenario switch: every beatable city of a people at war with us a
                                         # campaign, several a turn, no pause signed; new wars priced (bot.attack_all)


# experiments whose arm is not drawn: what each plays where its variable says nothing ("on" / "off" set it). H136 is
# frozen: its seats left the republic for monarchy within 39-55 senate turns in three of four save pairs, so the arm
# could not be read; its switch stays for reprises until the government choice keeps a republic. H170 is frozen by
# the user (2026-12-10): past its bulk checkpoint it had acted 0 times - no seat met a player's Democracy at war with
# Spies and an embassy - so it is too hard to test for now; its switch stays for save pairs and labs
# H144 is a scenario switch (the all-out attack from a save), never drawn in bulk matches; H145 and H146 are adopted
# (on in every match) and switched off only by their save pairs; H148 is reverted (off unless set on: its two save
# pairs took fewer cities on the arm, 2 / 11 and 2 / 5, while its spies never went in); H153 is adopted (two save
# pairs: fewer idle attackers on the arm in both, cities taken within one save's spread); H155 is adopted (two save
# pairs: more cities taken on the arm in both, 3 / 0 and 3 / 2, none lost against one each). H149 rev 2 is adopted
# (three save pairs: more cities taken on the arm in each, 4 / 2, 7 / 3, 9 / 0; idle attackers within the save's
# spread). H159 (H155 rev 2) and H160 are reverted and removed (their save pairs took fewer cities on the arm); H161 is
# retired and removed (three save pairs: cities taken +5 / +1 / -4 on the arm, no effect within one save's spread);
# H162 is retired and removed (two save pairs: no effect). H163-H165 are read by their save pairs first: off unless set
# on. H166 was drawn (the agents it prices come too seldom for a save pair). H167-H175 are read by their save pairs first
# H164 is adopted (two save pairs: no reversal within 6 turns on the arm against 1 and 2 off, shields lost 128 / 157
# and 144 / 145, no city lost on the arm). H165 is retired off (two save pairs: cities taken 3 / 6 and 4 / 2 - no
# one sign). H151, H154 and H158 are folded in on (save pairs: no effect seen on outcomes, each did what it should where its
# precondition came - the knee, the sweep finding the next war, the walls the map draws - and no harm seen); H152 is
# retired off (inert in two sets of save pairs, and its event is too rare to be read). H167 is retired off (two save pairs: cities lost 1 / 1 and 0 / 0, no city saved; the arm founded fewer, 15 /
# 20 and 17 / 19 cities, its guards' shields taken from the settlers). H168 is retired off (two save pairs from inside
# b017 s3's stall, both inert: no strike was held behind a pause while its force came on). H171 is retired off (two
# save pairs from b017-auto-t280 / t285, both inert: the vet's turn-back cycle did not come again). H163 is retired off
# (two acting save pairs on b017-auto-t195: turns onto a city left within 10 turns 1 / 4 and 1 / 1 - no one sign;
# taken 0 / 0 in both). H172 is retired off (two save pairs on b019-auto-t225: attackers lost per defender killed 13 /
# 9.5 and 3.5 / 2.0, taken 0 / 1 and 1 / 1 - no gain on either). H173 is folded in on (two save pairs on
# b017-auto-t320: taken 0 / 1 and 2 / 1, idle 26.5 / 12.3 and 12.7 / 15.9 - no effect seen on outcomes; it did what it
# should - no campaign begun on a city none of its attackers could reach, where the off arm began Knossos so - the
# models no longer disagree, no harm seen). H169 is retired off (three save pairs on b017-auto-t225 / t320: "not
# fielded" turns 28 / 33, 12 / 40, 40 / 40, begun 1 / 1, 1 / 0, 0 / 0, taken 0 / 0 in all - the stall shorter in two,
# nothing taken; the city it turned onto was barred by the zones, H173's phantom force). H170 is drawn (rev 3; three
# save pairs inert - the city found too dear and opened by a riot comes too seldom for a save pair: b003's Nina was
# size 4, below RIOT_SIZE, and the treasury covered it two turns on). H174 is folded in on (three save pairs on
# b017-auto-t335 / t340 and b019-auto-t300: two without the riot it is for, the third with it - Issus read as rioting
# for its three Triremes alone on the arm, the remedy priced them and kept them, the same disorder on both arms; no
# effect seen, the entertainers of a calm no longer hide what the city riots for, no harm seen). H175 is folded in on (two acting save pairs on
# b017-auto-t120 / t125: taken 2 / 0 and 0 / 1 - no one sign; stacks killed in the open 2 / 6 and 0 / 1, idle attackers
# 3.2 / 8.4 and 8.8 / 9.6 - fewer on the arm in both; no stack held forward was lost). H177 is folded in on (two save
# pairs on b019-auto-t200 / t300: one inert, one acting with no effect, cities 16 / 17; drawn in bulk, three seats on
# against six off in no shared level cell - no effect seen, and no city lost within ten turns of leaving DEFEND on the
# arm; it ends the hold b019 s4 kept 325 turns in the band below DANGER_ENTER, no harm seen)
# H186 is retired off and removed (four save pairs, two here and two on the second machine: revolts bought 4 / 4 and
# 8 / 7, cities inside the noise; the dear flips it enables, at gold_worth 0.5-0.6, buy a city worth ~0.55 of its gold
# and close before an agent is built - no effect seen; a bribe stays at w.gold)
# H178 is retired off and removed (two save pairs inert on the arm; drawn in bulk, 20 seats on / 14 off past t300: the
# record of three failed campaigns on one people was rare and, where it held on the arm, the one audience traced was
# granted for another reason - no effect seen)
# H166 is retired off (its bulk checkpoint, 9 seats on / 12 off past t300: incites suffered 0 / 0 in the matched King
# and Prince cells - 29 of the 31 incites measured were our own seat buying from another in seat-vs-seat pairs - cities
# lost of no one sign, King 1.01 / 1.49, Prince 0.93 / 0.43 a hundred turns; no effect seen, 260 sorties after agents)
# H182 is retired off (two save pairs on b017-auto-t500: the arm searched with more ships and knew +0.015 / +0.026 of
# the map, inside the map's spread, taken 0 / 0; drawn in bulk, 4 seats on against 11 off past t300 in unlike worlds -
# the map known follows the map's size, no effect seen; its hulls cost shields with nothing measured for them)
# H179 is retired off (inert: no Diplomat was ever sent into a siege - eight save pairs, h179t1, and its bulk
# checkpoint, 4 seats on / 3 off past t320; b047 offered Roskilde's siege on 5 turns with 21-26 Diplomats at hand and
# sent none: the allocator prices an agent's walk at its ruler's walk_lost, so every Diplomat beyond one turn's walk bid
# below nothing, while the siege's own net counted only the loss beside the city); its switch stays for save pairs.
# The two now price the walk alike (operations.stream_kept); on that price Roskilde's siege nets below nothing too
# (our nearest city three tiles off, no Diplomat within a turn's walk), so the arm stays off
# H183 is retired off on its cost (four inert save pairs; its matched Prince cell, three seats on against one off,
# leaned no gain - fewer agent missions on the arm, 1.0 against 2.0 a hundred turns, none bought); its switch stays
# H184 is folded in on (its bulk checkpoint, 5 seats on / 2 off past t150: the poor capital's Settlers first acted on
# three on seats - cities at t100 14 / 13 / 9 - against one off seat's 16 in another world; the second machine's L45
# put a single run's sd at ~1.5 cities and ~18 pairs to see 2 cities - no effect seen; kept for its cost: one order)
# H185 is folded in on (rev 3; two save pairs on b037-auto-t240: citizens at t300 +46 and +93, cities above 8 +5 / +9,
# against the A/A pair's 0 citizens and 3 above 8 on the same save - one sign, beyond the A/A spread; the second pair's
# on arm stayed in Democracy where both A/A seats and its off arm left for Fundamentalism)
# H187 is folded in on (two save pairs at landings, h187s1 / h187s2: it acted, no city saved - cities lost t200-240
# 0 / 1, the one fallen the turn its landing was announced; its bulk checkpoint, 3 seats on / 5 off past t300: 11
# landings heard on, 7 off, no city of ours lost within 3 tiles and 6 turns of one on either arm - no effect seen;
# kept for its cost: a four-turn alarm on the cities within the landing people's reach, as a barbarian landing's)
# H190 is retired off pending a redesign (a debug lab, 144 unescorted foundings with one enemy AI unit beside the
# site, Warriors to Archers at King and Emperor: every city lost on the first enemy turn, a size-1 city taken empty -
# the hazard is a step by reach, certain when an attacker can reach the empty city this turn, not a rate per point
# of threat; the arm's lower rate priced that case further from the truth)
# Concluded (round 4, pass 192): H191 (the war treasury) retired - no fewer cities lost at war on its seats, at
# King or Prince; H192 (the founding hazard by reach) reverted - the off arm's empty front foundings were lost in 1 %
# where its base hazard priced a fifth and more, and its step never acted in bulk; H193 (a pause's victory counts
# nothing where fighting has shown nothing) folded in - no difference in cities lost, signed where a war is shown lost
# H198 (stage A of the active defence) retired off as a bulk arm: drawn by match since its labs (the second machine's
# L103: the tracked city lost 6 / 144 against v6's 20), at its bulk checkpoint the matched Prince cell, 5 seats on and
# 9 off, lost 2.8 / 1.6 cities a hundred war turns and took 0.4 / 2.6 - inside the A/A spread of 2.5, both leaning
# against it - and the King cell held two seats off: no effect seen, retired on its cost. The switch stays for labs
# (with H200's share; H202's pool, its stage B, is a lab switch on it)
# H202 (stage B, the pool) is a lab switch: off unless set on, never a bulk arm before its labs
# H200 (an AI stack's hidden unit at its share in the counterstrike) retired off as a bulk arm: two save pairs saw no
# effect on cities lost, its covered fights are a few a match (1 and 3 in 104 turns) - its share is H198's, on with it
# H204 (an exposed city leaves the realm's share of a scout to a safe yard) folded in: no effect seen at its bulk
# checkpoint (its event a few times a match), the peoples met no later, the scout's guard bought never - kept on its
# logic (broker.realm_share_elsewhere, bot.purchase_candidate)
# H212 (a war shared by the cities it can hold, a nuclear power's might) folded in: at its bulk checkpoint no level held
# bloodlust seats of both arms (on Prince / Warlord, off King) - no effect seen; its save series kept the nuclear
# power's fresh peace on both on seats (lost 0 / 0) where one off seat broke it and lost 9, and the runs past that
# peace lost 0 held against 9-14 a 30 turns broken - kept on its logic, NUCLEAR_MIGHT refit 1.5 -> 2.0 from those
# breaks (bot.war_held, bot.entry_peoples, war.nuclear_might)
# H208 (a cease-fire's cities press ours as a war foreseen) is retired off and removed: a quarter of cease-fires go to
# war within ten turns, but the losses are spread across the war, not bunched at its start; drawn in bulk, the arm's
# reach was at most 0.04 cities a hundred turns against a spread of 1.7, and its calibrated form sized about a twentieth
# of a guard in a lab - no effect seen
# H195 (the front's fall in the attacker's own units) retired off as a bulk arm: two save pairs lost 1.8 cities a hundred
# turns fewer after t400, inside the A/A spread of 2.5; at its bulk checkpoint the matched Prince cell, 5 seats a side
# past t450, lost 1.3 / 2.2 after t400 with the guards' gold 2358 / 1019 a hundred turns - no effect seen, the cost no
# lower; the King cell held one seat on. The switch stays for labs
# H205 (an AI's demand refused in a cease-fire priced by the reach of its attackers) is retired and removed: in a lab
# the refusals out of reach brought war at once 7 times in 8, so reach does not foretell the war's chance; over the
# campaign's logs it does not foretell its cost either - too few such wars to tell, and they cost us as many cities
# H209 (the senate's war price at the share the war has delivered) retired off as a bulk arm: two save pairs from a
# bloodlust Fundamentalism at t300 reached a senate on one run of the two and took fewer cities on both (0 / 2, 0 / 1);
# at its bulk checkpoint the matched King cell, 3 seats a side past t400, held no war on the off side for the share to
# act against, and over the six seats on the share moved one government choice, six turns before its match ended - no
# effect seen, retired on its cost. The switch stays for labs
# H211 (a democracy's unit out charged the city its calm would starve away) retired off by its log clause: b129 s2,
# the first on-arm democracy (24 turns), lost three cities to a unit's calm, and the charge kept none of them - one
# charged city (29 a turn) sent its unit out all the same, and two were read only after theirs had gone (`2 - margin`
# counted one entertainer where a size-2 city needed two: the unit's unhappiness falls on the worker left). The
# switch stays for labs
# H210 (a Democracy's unread luxury under Fundamentalism) retired off on its cost: at its bulk checkpoint (on 10 / off
# 8 seats past t400) no on-arm Fundamentalism seat went to a Democracy and no off-arm Democracy taken from it churned
# back; its save pair t210p001a/b (b043-auto-t325) left Fundamentalism on the same turn on both arms - the off arm for a
# Democracy, the on arm for Communism under a wider war, where the arm's ~130 moved the choice by less than the gap.
# The off arm's Democracy ran 30 % luxury for eight turns, 10 % after (forecast 0). No effect seen; the switch stays
# for labs
# H215 (the front read in the attacker's own units, each city's own front, and a guard that would not change the fall
# bought by its gain) is adopted: two save pairs on b073-auto-t450, to t510, lost 3 / 7 and 3 / 5 cities on / off
# and spent 3602 / 10070 and 6754 / 7499 gold on guards - one sign on both, the means a hundred turns (5.1 cities,
# 6113 gold) beyond the save's A/A spread (2.5 cities, 1549 gold); its two pairs on b158-auto-t375 spent less on
# guards in both. On in every match; its switch stays for save pairs and its later steps
# H214 (the guards' gold and the reserve no idle gold in the tax review) is adopted: its two save pairs on
# b158-auto-t375, to t420, lost 10 / 8 cities on against 18 / 12 off, one sign and beyond the A/A spread; at its bulk
# checkpoint (6 on / 15 off past t400) every level lost fewer on the arm (King 0.75 against 1.25, Prince 0 against
# 0.63, Warlord 0.25 against 0.31 a hundred turns), inside the spread, with no 60 % tax and techs at t400 the same
# over all (68 against 69). On in every match; its switch stays for save pairs
# H219 (a young realm's beakers read off the tax window) corrects a fault and is on in every match: where the cities
# make one to three trade each, the present rate's beakers read a science point at nothing and kept them so. The
# switch is for pairs from a start save, which read what the correction is worth
# H217 (a neighbour's guard offered its place at its purchase's price) is a correction, folded in on: one price for the
# buying and the keeping; on 31 such guards none was given up for less than it was bought for, and no city fell for it
# H223 (each city's support counted, not remembered) is a correction, on in every match: the remembered figure held
# neither a revolution nor the units built since (17 shields said, 79 paid). Fewer guards under a senate, where units cost
# shields, is what the truer figure is for; whether one was rightly given up is a question of its price that turn, not
# of whether its city fell later
# H213 (a senate's unit out charged its city's discontent by the peace plan) is retired off: at its bulk checkpoint
# (8 on / 7 off with 30+ senate turns) the senate's luxury ran lower on the arm at King (38 % against 49 %) and higher
# at Prince (40 % against 34 %), its disorders the same way; no effect seen, and it costs a quarter of a second a
# turn in a large realm. The switch stays for labs
# H232 (a purchase's turns by what the units' keep leaves the yard) is off: it moves a third of the gold a democracy
# spends in its yards. The switch is for pairs
# H238 (a caravan's trade cities ordered by what the game pays) is off: it moves where the goods of a tenth or more of a
# realm's shields go. What the yards build caravans for is priced as before. The switch is for pairs
# H236 (a senate taken early and held to turn 200) is off: it overrules the choice of a government. The switch is for
# pairs from saves at turn 100 at Prince
UNDRAWN: Mapping[Experiment, str] = {Experiment.H136: "off", Experiment.H170: "off", Experiment.H144: "off", Experiment.H145: "on",
                                     Experiment.H146: "on", Experiment.H148: "off",
                                     Experiment.H149: "on", Experiment.H151: "on",
                                     Experiment.H153: "on", Experiment.H154: "on", Experiment.H155: "on",
                                     Experiment.H158: "on",
                                     Experiment.H163: "off",
                                     Experiment.H164: "on", Experiment.H165: "off", Experiment.H167: "off",
                                     Experiment.H168: "off", Experiment.H169: "off", Experiment.H172: "off",
                                     Experiment.H171: "off", Experiment.H173: "on", Experiment.H174: "on", Experiment.H175: "on",
                                     Experiment.H177: "on", Experiment.H166: "off",
                                     Experiment.H182: "off", Experiment.H184: "on",
                                     Experiment.H185: "on", Experiment.H179: "off", Experiment.H183: "off",
                                     Experiment.H187: "on", Experiment.H190: "off", Experiment.H202: "off",
                                     Experiment.H200: "off", Experiment.H195: "off",
                                     Experiment.H198: "off", Experiment.H209: "off",
                                     Experiment.H210: "off", Experiment.H211: "off",
                                     Experiment.H215: "on", Experiment.H213: "off", Experiment.H214: "on",
                                     Experiment.H152: "off", Experiment.H219: "on",
                                     Experiment.H223: "on", Experiment.H232: "off",
                                     Experiment.H238: "off", Experiment.H236: "off",
                                     Experiment.H217: "on"}
WRITTEN = frozenset(e for e in Experiment if UNDRAWN.get(e, "on") == "on")   # what plays without a salt or a setting


def experiment_salt(name: str, salt: str) -> int:
    """The experiment's own draw from the match's salt: a number that is the same in every seat of the match and
    unrelated between experiments."""
    return int.from_bytes(hashlib.sha256(f"{name}:{salt}".encode()).digest()[:8], "big")


def arm_of(e: Experiment, environ: Mapping[str, str]) -> bool:
    """Whether the experiment is on with these settings: as its variable says, and by the match's salt where it
    says "ab" or nothing."""
    said = environ.get(e.value, UNDRAWN.get(e, "ab")).strip().lower()
    if said in ("on", "off"):
        return said == "on"
    salt = environ.get(SALT_ENV, "")
    if e in UNDRAWN:
        return UNDRAWN[e] == "on"
    return not salt or experiment_salt(e.name, salt) % 2 == 0


@dataclass(frozen=True)
class Arms:
    """The arm of every open experiment, as this seat plays them."""
    on: frozenset[Experiment] = WRITTEN

    def plays(self, e: Experiment) -> bool:
        return e in self.on

    def lines(self) -> tuple[tuple[Experiment, str], ...]:
        """Each experiment with its arm in words, for the log."""
        return tuple((e, "on" if e in self.on else "off") for e in Experiment)


def arms(environ: Mapping[str, str]) -> Arms:
    """The arms these settings give."""
    return Arms(frozenset(e for e in Experiment if arm_of(e, environ)))
