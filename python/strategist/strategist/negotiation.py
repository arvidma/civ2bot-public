"""Negotiation with another human player (the game's parley window): what to press next.

The game opens the window when two human players meet and one of them asks for an audience. Whoever holds the
floor builds an offer; the other accepts it, declines it or counters. The Strategist keeps it short:

  - an offer of a cease-fire or a peace treaty is accepted, unless we are marching on that people's city;
  - a gift is accepted; a trade of knowledge (an advance for an advance, or for gold either way) or of maps is
    accepted where the bot's pricing finds it worth it (`deal`: bot.parley_deal, with `trade_holds` and
    `map_shown` here); anything else (a demand, a joint war, units or cities) is declined - and so is an offer whose
    Accept Offer the window greys out (it asks for what we do not have);
  - holding the floor, it offers the highest treaty above the one standing that it would accept itself (peace at
    war or in a cease-fire, an alliance only to a player whose record earns it) - once per counterpart and turn, so
    that two bots do not hand offers back and forth for ever;
  - a mark the page refuses leaves the earlier mark on, and Transmit would send that one (at peace an alliance,
    under an alliance a Cancel): a choice that does not stand marked ends the window (`marked`);
  - otherwise it ends the negotiation, and so it does when the other side keeps it waiting too long (a request the
    game turned down on their side leaves our window waiting for an offer that never comes).

`next_move()` is pure: it takes the window as read and says which choice to mark or which button to press.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum

from civ2bot import civilopedia
from civ2bot.diplomacy import Parley, ParleyAction, ParleyButton
from civ2bot.proposals import MapScope, OfferKind
from civ2bot.rulebook import Advance
from civ2bot.world import Treaty
from .belief import THREATENED

TREATIES = (Treaty.CEASE_FIRE, Treaty.PEACE)
_TREATY_RANK = {Treaty.CEASE_FIRE: 1, Treaty.PEACE: 2, Treaty.ALLIANCE: 3}   # a treaty offered stands above these


@dataclass(frozen=True)
class Move:
    kind: str                        # "choose" (a round button) or "press" (a button)
    what: "ParleyButton | ParleyAction | Treaty"


def next_move(talk: Parley, hostile: bool, done: bool, patient: bool = True, again: bool = False,
              trusted: bool = False, shunned: bool = False, standing: frozenset[Treaty] = frozenset(),
              deal: bool = False) -> Move | None:
    """What to do in the window now. `hostile`: we are at war with them by choice (a campaign against their city).
    `done`: we have already made or taken an offer from them this turn. `patient`: we have not yet waited too long
    for their move. `again`: a second window with them this turn, ended at once. `trusted`: their record makes an
    alliance worth having (image.py); `shunned`: they betrayed us lately, and no treaty with them is signed until
    the betrayal is answered or has faded. `standing`: the treaties in force with them - only one above them is
    offered (the page lists Peace Treaty with a peace or an alliance standing and will not keep it marked: b030,
    8 windows ended so). `deal`: the bot's priced verdict on a trade or a map exchange standing in the box
    (bot.parley_deal). None = wait (their move)."""
    buttons = talk.buttons
    treaties = TREATIES + ((Treaty.ALLIANCE,) if trusted else ())
    held = max((_TREATY_RANK.get(t, 0) for t in standing), default=0)
    offered = tuple(t for t in treaties if _TREATY_RANK[t] > held)
    end = Move("press", ParleyButton.END) if ParleyButton.END in buttons else None
    if again:
        return end
    if ParleyButton.DECLINE in buttons:              # an offer stands: Accept Offer greyed is no yes
        o = talk.offer
        good = ParleyButton.ACCEPT in buttons and o is not None and not hostile \
            and (o.kind is OfferKind.GIFT
                 or (o.kind is OfferKind.TREATY and o.treaty in treaties and not shunned)
                 or (o.kind in (OfferKind.TRADE, OfferKind.MAPS) and deal and not shunned))
        return Move("press", ParleyButton.ACCEPT if good else ParleyButton.DECLINE)
    if talk.waiting:
        return None if patient else end
    if not hostile and not done and not shunned:
        if ParleyButton.TRANSMIT in buttons:
            # only what we would accept ourselves: after peace the game proposes an alliance, which only a player
            # whose record earns it is offered. The highest of those the page lists, not the one it marks first: at
            # war it marks Cease Fire, yet keeps Peace Treaty marked and a human seat may take it at once (a debug
            # lab between two human seats: war to peace in one accept) - a cease-fire first only put the peace off
            # by a turn and a second window
            wanted = next((t for t in reversed(offered) if t in talk.treaties), None)
            if wanted is None:
                return end
            return Move("press", ParleyButton.TRANSMIT) if talk.picked_treaty is wanted else Move("choose", wanted)
        if not offered:
            return end
        if talk.picked_action is ParleyAction.OFFER_TREATY and ParleyButton.CONTINUE in buttons:
            return Move("press", ParleyButton.CONTINUE)
        if talk.offers(ParleyAction.OFFER_TREATY):
            return Move("choose", ParleyAction.OFFER_TREATY)
    return end


def marked(talk: Parley, what: "ParleyButton | ParleyAction | Treaty") -> bool:
    """Whether the page stands marked on the choice asked for. The treaty page refuses some marks (Peace Treaty with
    a peace or an alliance standing, Cancel at war) and keeps the earlier mark on: a single Transmit then sends what
    stayed - at peace "We offer a strategic alliance.", under an alliance a Cancel (a debug lab between two human
    seats). Read after each mark; never Transmit on a mark that did not take."""
    if isinstance(what, Treaty):
        return talk.picked_treaty is what
    if isinstance(what, ParleyAction):
        return talk.picked_action is what
    return False


WAR_GOES_ON = 0.5                    # the chance the war strikes us, as a treaty offered at war is weighed: unsigned, and
                                     # as much where they break the pause and it is back
TRUCE_ENDS_IN_WAR = 1.0              # ... and a peace offered in a cease-fire: the cease-fire expires into war
WAR_GOES_ON_LOSING = 1.0             # ... and at war with a people taking our cities: it goes on while it wins
FIGHT_ON_PROOF = 8                   # turns a campaign has had to field its force before its own odds stand for
                                     # what fighting on wins at its city (bot.fight_on_gain)
FIGHT_ON_TARGETS = 2                 # their cities a war fought on counts on taking: the lost one back, and one more
SPARE_SHIELD_WORTH = 0.5             # what a shield the war's builds take is worth elsewhere: they come from the
                                     # cities that are not the best yards (the ship's parts stay where they are, H11)
BUILD_DELAY = 0.93                   # a gain put off a turn while the attackers it needs are built (campaign: 0.93 a
                                     # tile of the way)
TRUCE_REACH = 3                      # turns of their moves a unit of theirs counts as standing within reach of a city


def worth_signing(reliability: float, war_unsigned: float = WAR_GOES_ON, spared: float = 0.0,
                  exposure: float = 0.0, fight_on: float = 0.0, offered: float = 0.0) -> bool:
    """Whether a cease-fire or peace offered is worth signing, by expected loss: unsigned, the war goes on with
    `war_unsigned` (WAR_GOES_ON at war, WAR_GOES_ON_LOSING while they take our cities, TRUCE_ENDS_IN_WAR in a
    cease-fire, whose expiry is war: the Greeks came the turn theirs ran out, b274 t161) and costs what the pause
    would spare (`spared`, bot._pause_worth); signed, their word breaks with 1 - reliability (image.Ledger.reliability:
    a people that broke a treaty with us breaks the next too, strategy-guides: FAQ, FIRE) and then the war there was is
    back, at the chance it had unsigned: it costs that and what their forces left free to stand beside our cities strike
    from there (`exposure`, bot.truce_exposure). A breach was once charged as a war sure to strike against a war unsigned
    at half the chance: whatever was at stake, a people whose word stood below a half was refused, though nothing was to
    be won by fighting on (t219p014a t52-61: three cease-fires of the Mongols refused at "fighting on wins 0", and a
    city lost at t62). No guard is given up on such a pause (image.Ledger.short_pause).
    Losing a war once signed any pause: b385's Spanish broke six cease-fires in thirty turns, each time taking a
    city and offering the next, and 8 cities were lost. Fighting on is no mere loss: it wins what our force can take
    from them (`fight_on`, bot.fight_on_gain: their cities by our odds, less the attempt and the production it takes
    from its next best use) - a pause signed gives that up. With nothing reckoned either way, the odds alone.

    Their forces beside our cities strike whether the pause is refused or broken: the exposure is on both sides.
    Counted on the signed side alone it refused every pause - h12a 0 of 54 Spanish cease-fires signed, 58 cities lost
    t547-569; h12b (the exposure shared out, the AI's word from its deeds: 0.34-0.42) 0 signed, 77 lost t541-569 -
    against b385's 8 lost with six signed. While losing (`war_unsigned` 1) a pause is signed where what it spares at
    their word outweighs what fighting on wins.

    `offered`: what they give with the pause, in shields (`terms_worth`: a GROVEL's gold and advances) - b602 refused
    the Mongols' cease-fire with 479 gold at "fighting on wins 191", the gold counted nowhere.

    With nothing reckoned either way their word is held to the war's going on unsigned."""
    if spared + exposure <= 0.0 and fight_on <= 0.0:
        return offered > 0.0 or 1.0 - reliability <= war_unsigned
    return pause_gain(reliability, war_unsigned, spared, exposure, fight_on) + offered >= 0.0


def terms_worth(gold: int | None, advance: bool) -> float:
    """What they hand over with a treaty, in shields: their gold as the broker buys (GOLD_PER_SHIELD), an advance at
    ADVANCE_WORTH."""
    return (gold or 0) / GOLD_PER_SHIELD + (ADVANCE_WORTH if advance else 0.0)


def pause_gain(reliability: float, war_unsigned: float, spared: float, exposure: float, fight_on: float) -> float:
    """What signing a pause is worth over refusing it, in shields (worth_signing's reckoning): unsigned the war goes
    on with `war_unsigned` at the stake, signed their word breaks with 1 - reliability and the same war is back, and
    fighting on wins `fight_on`: the war's share of the stake as far as their word holds, less what it would win. At war
    an emissary's demand is the price of that pause (H40: given, the next words are "we grant you a cease-fire"; b598
    gave the Indians three advances at t274-282 priced at a war of 321-472 and refused each
    cease-fire that followed at "spares 101-157, fighting on wins 248-298") - worth paying only up to this."""
    return war_unsigned * reliability * (spared + exposure) - max(0.0, fight_on)


CEASE_FIRE_TURNS = civilopedia.CEASE_FIRE_TURNS   # turns a cease-fire runs before it expires into war: what a pause kept spares


P_WAR_IF_REFUSED = 0.7               # how likely a demand refused is answered with war ("Your insolence must be
                                     # punished"; the guides: a refusal brings war or a cancelled alliance as a rule)
P_WAR_IF_CANCELLED = 1.0             # how likely the people whose treaty we cancel at another's demand goes to war with
                                     # us: priced as a war declared on them, for a cancel is weighed only while we lose a
                                     # war - when a betrayed third has most reason to strike. 0.5 (4 of 13 accepts at war
                                     # within three turns, b329/b335/b346/b347) let b961 t539 pay the Aztecs' cancel; the
                                     # Carthaginians declared the next turn, 23 cities to 7 by t560, destroyed t568. The
                                     # "cancel paid" and "cancel answered" lines gather the record for a chance by the
                                     # third's attitude and might
GOLD_PER_SHIELD = 2.0                # gold a shield of the realm's value is worth, as the broker buys (broker.py)
ADVANCE_WORTH = 120.0                # shields a research goal handed over costs us: about an advance's research


def pay_tribute(amount: int | None, gold: int, war_cost: float, war_chance: float = P_WAR_IF_REFUSED,
                hostility: float = 0.0, deferred: float = 0.0) -> bool:
    """Whether to pay the tribute an emissary demands: when the gold is worth less (`gold_worth`) than what the war a
    refusal risks would put at stake (`war_cost`, shields: the realm's value at risk with their treaties struck
    through, by their might, bot._war_cost), times the chance of that war (`war_chance`: in a cease-fire, the nearer
    its end the likelier - the price of turning it into peace is the war its expiry brings). A people whose cities and
    armies cannot reach ours costs nothing to refuse; one at our gates is paid what the treasury holds (the Germans
    lost their capital to the people whose 50 gold they had refused). The guides: an early tribute is cheaper paid than
    fought (strategy-guides: HOWPLAY). `deferred`: as give_in's."""
    if amount is None or amount > gold:
        return False
    return gold_worth(amount, gold, hostility) <= war_chance * war_cost + max(0.0, deferred)


def gold_worth(amount: int, gold: int, hostility: float = 0.0) -> float:
    """What gold handed over costs us, in shields: its use to us now - what it buys (GOLD_PER_SHIELD), the dearer the
    larger the share of the treasury it takes (what is left is what buys a defender in an emergency) - and its use to
    them by their `hostility` (gold buys their army; b389 t246 paid the Carthaginians 450 at a war of 1283 by the
    gold's face value alone)."""
    shields = amount / GOLD_PER_SHIELD
    return shields * (1.0 + amount / max(1, gold) + hostility)


LEAD_ERA = 10                        # advances known at which one handed over costs ADVANCE_WORTH: the research of one
                                     # grows with the number known (Civ2's cost per advance), and so does a lead's worth
RACE_SPREAD = 40.0                   # turns over which a space race's outcome is uncertain: research turns saved to a
                                     # rival shift the chance it lands first by their share of it
SPACE_OPENS = 0.5                    # the least urgency of the race an advance a ship's part wants opens to the rival
                                     # itself (a demand for Space Flight says they are coming)
ATTACK_GAIN_CAP = 1.0                # the most an advance raises a people's threat by: its attack doubled


def advance_worth(lead_advances: int, space_depth: int | None, space_urgency: float, research_turns: float,
                  realm: float, attack_gain: float, threat: float, race_term: float | None = None) -> float:
    """What an advance handed over costs us, in shields - what it gives them (H8; b387 t340 gave Space Flight to the
    Germans, b381/b385/b387 every advance demanded, 0 of 88 refused): our lead lost and their research saved
    (ADVANCE_WORTH, growing with the `lead_advances` known: LEAD_ERA); in the space race, the turns of research it
    saves them (`research_turns`) as their share of RACE_SPREAD of the realm's whole value (`realm`: a race lost is
    the game), for an advance a ship's part wants (`space_depth` 0) or one on the way to it (deeper, the less) - by the
    race's urgency (at least SPACE_OPENS for a part's own advance); and, where it opens a unit that attacks harder
    than theirs (`attack_gain`: the share it adds, at most ATTACK_GAIN_CAP), that share of the war they bring anyway
    (`threat`: their hostility × the war's cost). Where the open race is read (`race_term`: space.gift_race_worth,
    the chance of their landing first the research saved adds, at the realm's stake) that is the race's term."""
    lead = ADVANCE_WORTH * max(1.0, lead_advances / LEAD_ERA)
    space = 0.0
    if race_term is not None:
        space = race_term
    elif space_depth is not None:
        urgency = max(space_urgency, SPACE_OPENS) if space_depth == 0 else space_urgency
        space = realm * urgency * min(1.0, research_turns / RACE_SPREAD) / (1 + space_depth)
    return lead + space + min(ATTACK_GAIN_CAP, max(0.0, attack_gain)) * threat


GIFT_ERA_FLOOR = 0.2                 # the least share of ADVANCE_WORTH an advance's research is worth to the asker,
                                     # however few it knows (Civ2's cost per advance grows with the advances known)


def menace_share(asker: float, menaces: Iterable[float], rivals: int) -> float:
    """The share of the research an advance saves the asker that counts against us (design (iii), the b1113 program):
    the asker's menace among the menaces of every power known (`menaces`, the asker's among them; each its hostility
    by the share of its might that can reach us as a front) - a gift to the one power likely to fight us costs the
    whole research, one to a remote friend of everyone next to nothing. Equal menaces give 1 / `rivals` (the head
    count H40 shared it by); with no menace read at all, that head count."""
    total = sum(max(0.0, m) for m in menaces)
    if total <= 0.0:
        return 1.0 / max(1, rivals)
    return min(1.0, max(0.0, asker) / total)


def advance_gift_worth(our_advances: int, their_advances: int | None, rivals: int, space_depth: int | None,
                       space_urgency: float, research_turns: float, realm: float, attack_gain: float,
                       threat: float, race_term: float | None = None, lead_share: float | None = None) -> float:
    """What an advance handed over costs us, priced from the asker's side (H40): an advance given is not taken from
    us - what we lose is what it gives them against us. Their research saved, at the advances they know (the
    embassy's count, ours where we have none: LEAD_ERA, at least GIFT_ERA_FLOOR of ADVANCE_WORTH) - a rival grown
    against every other people, so its share against us is one of the `rivals`; in the space race, the turns it
    saves them as advance_worth reckons, by how near the race is (`their_advances` against ours: a people
    RACE_SPREAD turns of research ahead or behind is not moved by one advance); and the attack it opens, as in
    advance_worth. b599 s1 refused Map Making at t17 at 120 (a mid-game advance's research) and was destroyed; b596
    and h36a refused advances priced 1056-5938 by the space race to tech leaders and lost a city a turn. Where the
    open race is read (`race_term`, as advance_worth) that is the race's term: b614 gave the Spanish eight advances on
    the way to the parts at 889 each against a war of 9453, and they landed first. Where the asker's share of the
    powers' menace is read (`lead_share`: menace_share, design (iii)) the research counts by it, not by the head count:
    b1113 h622d gave the Indians, a power able to reach us, Mobile Warfare at peace at 1631."""
    known = their_advances if their_advances is not None else our_advances
    research = ADVANCE_WORTH * max(GIFT_ERA_FLOOR, known / LEAD_ERA)
    lead = research * lead_share if lead_share is not None else research / max(1, rivals)
    space = 0.0
    if race_term is not None:
        space = race_term
    elif space_depth is not None:
        urgency = max(space_urgency, SPACE_OPENS) if space_depth == 0 else space_urgency
        near = 1.0 if their_advances is None \
            else max(0.0, 1.0 - abs(their_advances - our_advances) * research_turns / RACE_SPREAD)
        space = realm * urgency * min(1.0, research_turns / RACE_SPREAD) / (1 + space_depth) * near
    return lead + space + min(ATTACK_GAIN_CAP, max(0.0, attack_gain)) * threat


ARMS_DEPTH = 2                       # (H48) prerequisites this far before a better attacker's advance count as arming
                                     # the asker (Bronze Working before the Legion, Feudalism before the Knights) ...
DEFENCE_ARMS_SHARE = 0.5             # ... and the share of a better defender's gain that does (Pikemen, Musketeers,
                                     # Riflemen: their cities held against our answer, their attackers freed to march)


def arms_gain(attack_gains: Iterable[tuple[float, int]], defence_gain: float) -> float:
    """The share an advance adds to the asker's army (H48): the best of the attackers it opens or leads to
    (`attack_gains`: each attacker's gain over theirs and the prerequisites between the advance and that attacker's
    own, discounted by 1 / (1 + depth)) and DEFENCE_ARMS_SHARE of the defender it opens (`defence_gain`), at most
    ATTACK_GAIN_CAP."""
    best = max((g / (1 + d) for g, d in attack_gains), default=0.0)
    return min(ATTACK_GAIN_CAP, max(0.0, best, DEFENCE_ARMS_SHARE * defence_gain))


def gift_averts(refused: float, given: float) -> float:
    """What giving in buys: the asker's war chance after a refusal less its chance after a gift (never below 0). A
    people that comes either way (the same rate given or refused) is bought off by nothing, and the gift is pure loss
    (the user on decision 26: "it will be war anyway")."""
    return max(0.0, refused - given)


class RefusalClass(Enum):
    """The class a refused demand's asker falls in, by what the player has seen of it (H49: the Foreign Minister's
    attitude; the emissary's warning; its war in answer to a refusal of ours; a city of ours it took lately)."""
    WARM = "warm"                    # warmth +1 and above (Receptive .. Worshipful)
    NEUTRAL = "neutral"              # warmth 0
    COOL = "cool"                    # warmth -1, -2 (Uncooperative, Icy)
    HOSTILE = "hostile"              # warmth -3, -4 (Hostile, Enraged); also a people with a grudge (a city taken
                                     # lately: 0.52 refused vs 0.53 given in H49 - no jump read, selection suspected)
    UNSEEN = "unseen"                # no attitude seen yet: mostly first contact, the most refused into war
    WARNED = "warned"                # its emissary warned us at an earlier refusal (decision 27)
    ANSWERED = "answered"            # it declared war within a turn of an earlier refusal of ours (pass 135)


class HostileAct(Enum):
    """An act of war the screen shows a power doing to us, notice or none (bot.war_seen): at war from that moment in
    the diplomacy reckoning, whatever the turn's snapshot read."""
    CITY_TAKEN = "city taken"        # "The Carthaginians capture Trapezus" (CITYCAPTURE) - a city of ours
    ASSAULT = "assault"              # the Defense Minister: "Viking Marines make amphibious assault!"
    SHIPS_CAUGHT = "ships caught in port"   # the Defense Minister: "Viking Artillery catches Roman ships in port!"


# (decision 28, pass 626) What a gift buys is the asker's war chance refused less given (gift_averts), per class -
# the user: "a gift or tribute buys only P(war | refuse) - P(war | give)". Measured over every seat's log (pass 625's
# pool of 30396 demands, `scratchpad/prog/p626/classes.py`): demands at peace or with no treaty (what this prices;
# a cease-fire keeps refusal_adds), war from the asker within 30 turns, wars / demands with 30 turns after, given and
# refused. Pooled over every match (bloodlust alone reads the same order: hostile 0.27 / 0.36, unseen 0.25 / 0.57,
# warm 0.14 / 0.07). Caveat: the bot gave where war looked dear - the given rates are those of the more dangerous
# askers, so the differences are if anything understated; neutral rests on ~110 demands a side.
REFUSAL_JUMP_WARM = gift_averts(113 / 1802, 54 / 575)          # 0.06 refused vs 0.09 given: nothing bought
REFUSAL_JUMP_NEUTRAL = gift_averts(36 / 113, 21 / 102)         # 0.32 vs 0.21
REFUSAL_JUMP_COOL = gift_averts(425 / 2211, 320 / 1702)        # 0.19 vs 0.19
REFUSAL_JUMP_HOSTILE = gift_averts(354 / 929, 429 / 1354)      # 0.38 vs 0.32
REFUSAL_JUMP_UNSEEN = gift_averts(467 / 993, 455 / 2410)       # 0.47 vs 0.19 (first contact: 0.67 vs 0.21)
REFUSAL_JUMP_ANSWERED = gift_averts(52 / 159, 76 / 284)        # 0.33 vs 0.27
# ... and the war a gift defers rather than averts: in the refusal's own turn (the audience's "Your insolence must be
# punished", their attackers beside our cities striking at once) a refusal brings war far more often than a gift,
# while over 30 turns the two come level - the gift buys time, not peace. Same pool, war in the demand's own turn:
REFUSAL_NOW_WARM = gift_averts(29 / 1978, 1 / 651)             # 0.015 vs 0.002
REFUSAL_NOW_NEUTRAL = gift_averts(26 / 115, 0 / 110)           # 0.23 vs 0
REFUSAL_NOW_COOL = gift_averts(123 / 2345, 2 / 1812)           # 0.05 vs 0.001
REFUSAL_NOW_HOSTILE = gift_averts(160 / 976, 5 / 1473)         # 0.16 vs 0.003
REFUSAL_NOW_UNSEEN = gift_averts(389 / 1065, 19 / 2552)        # 0.37 vs 0.007
REFUSAL_NOW_ANSWERED = gift_averts(38 / 161, 1 / 310)          # 0.24 vs 0.003
REFUSAL_MIGHT_CUT = 23.9             # the war's price per city of ours below which the asker is weak ...
REFUSAL_MIGHT_WEAK = 0.4             # ... and the jump scaled by this; above it ...
REFUSAL_MIGHT_STRONG = 1.5           # ... by this (mid and high tertiles alike; H49, pass 112)
# (pass 135) A people that has answered a refusal of ours with war: b698's Greeks declared war on a refused Astronomy
# at t182, and at t229 their Literacy was refused at "0.06 x a war of 535" - 11 cities fell. Its record fades by half
# every REFUSAL_RECORD_HALF_LIFE turns rather than ending at once.
REFUSAL_RECORD_HALF_LIFE = 40.0


# (decision 27, pass 625) A people whose emissary warned us at an earlier refusal ("We grow weary of your insolence.
# Consider yourself warned." - the ATTITUDE line the player is shown). Measured over every seat's log (pass 625, demands
# at peace, war from the asker within 30 turns): after a warning, refused 24 / 66 (0.36) against given 11 / 51 (0.22);
# bloodlust warned 3 / 9 against 3 / 11. The warning fades on the record's clock (median 28 turns from it to the next
# refusal). In the audience: 5 / 79 against 1 / 68.
REFUSAL_JUMP_WARNED = gift_averts(24 / 66, 11 / 51)
REFUSAL_NOW_WARNED = gift_averts(5 / 79, 1 / 68)

_REFUSAL_JUMPS = {RefusalClass.WARM: (REFUSAL_JUMP_WARM, REFUSAL_NOW_WARM),
                  RefusalClass.NEUTRAL: (REFUSAL_JUMP_NEUTRAL, REFUSAL_NOW_NEUTRAL),
                  RefusalClass.COOL: (REFUSAL_JUMP_COOL, REFUSAL_NOW_COOL),
                  RefusalClass.HOSTILE: (REFUSAL_JUMP_HOSTILE, REFUSAL_NOW_HOSTILE),
                  RefusalClass.UNSEEN: (REFUSAL_JUMP_UNSEEN, REFUSAL_NOW_UNSEEN),
                  RefusalClass.WARNED: (REFUSAL_JUMP_WARNED, REFUSAL_NOW_WARNED),
                  RefusalClass.ANSWERED: (REFUSAL_JUMP_ANSWERED, REFUSAL_NOW_ANSWERED)}


def refusal_record(turns_since: int | None) -> float:
    """What a people's war in answer to a refusal of ours still counts, `turns_since` it was refused (None: never):
    1 at once, half after REFUSAL_RECORD_HALF_LIFE turns, a quarter after twice that."""
    if turns_since is None:
        return 0.0
    return float(0.5 ** (max(0, turns_since) / REFUSAL_RECORD_HALF_LIFE))


@dataclass(frozen=True)
class RefusalJump:
    """What a refused demand adds over giving in (decision 28): `averts`, the asker's war within 30 turns, and `now`,
    its war in the refusal's own turn - each refused less given, by the asker's might - and the class that set them."""
    refusal_class: RefusalClass
    averts: float
    now: float
    floored: bool = False            # the ruler's measured floor (refusal_jumps' `floor`) set a figure above the class

    @property
    def deferred(self) -> float:
        """The chance of a war a gift only defers: brought at once by a refusal, as likely later after a gift."""
        return max(0.0, self.now - self.averts)


def refusal_class(warmth: int | None, grudge: bool = False, record: float = 0.0, warned: float = 0.0) -> RefusalClass:
    """The asker's class by what we have seen (RefusalClass): the attitude last seen (`warmth`, Attitude.warmth; None
    not yet seen), a grudge (hostile), and its record of answering a refusal with war (`record`) or of warning us
    (`warned`) where that, faded on its clock (refusal_record), weighs more than the attitude's class."""
    if grudge:
        base = RefusalClass.HOSTILE
    elif warmth is None:
        base = RefusalClass.UNSEEN
    elif warmth >= 1:
        base = RefusalClass.WARM
    elif warmth == 0:
        base = RefusalClass.NEUTRAL
    elif warmth >= -2:
        base = RefusalClass.COOL
    else:
        base = RefusalClass.HOSTILE
    best, weight = base, _REFUSAL_JUMPS[base][0]
    for cls, faded in ((RefusalClass.ANSWERED, record), (RefusalClass.WARNED, warned)):
        if max(0.0, min(1.0, faded)) * _REFUSAL_JUMPS[cls][0] > weight:
            best, weight = cls, max(0.0, min(1.0, faded)) * _REFUSAL_JUMPS[cls][0]
    return best


def refusal_jumps(warmth: int | None, war_per_city: float, grudge: bool = False, record: float = 0.0,
                  warned: float = 0.0, floor: tuple[float, float] = (0.0, 0.0)) -> RefusalJump:
    """How much likelier a refused demand makes the asker's war than giving in (H49, decision 28), within 30 turns and
    in the refusal's own turn: the class's measured difference (gift_averts), never below what the asker's record of
    answering a refusal with war (`record`: refusal_record) or of warning us (`warned`) still counts of those classes,
    scaled by its might (the war's price per city of ours, `war_per_city`). An asker that comes either way buys
    nothing with a gift (averts 0); one whose war a gift only defers is priced at the blow a refusal brings at once
    (`RefusalJump.deferred`, bot: their attackers beside our cities, truce_exposure). `floor` (averts, at once): the
    least the asker's ruler is measured to answer a refusal with by its kind and temperament (opponents.refusal_floor:
    the game's AI declares war at once after most peacetime refusals whatever its attitude reads), past the class's."""
    cls = refusal_class(warmth, grudge, record, warned)
    base = refusal_class(warmth, grudge)
    averts, now = _REFUSAL_JUMPS[base]
    for c, faded in ((RefusalClass.ANSWERED, record), (RefusalClass.WARNED, warned)):
        f = max(0.0, min(1.0, faded))
        averts, now = max(averts, f * _REFUSAL_JUMPS[c][0]), max(now, f * _REFUSAL_JUMPS[c][1])
    scale = REFUSAL_MIGHT_WEAK if war_per_city < REFUSAL_MIGHT_CUT else REFUSAL_MIGHT_STRONG
    return RefusalJump(cls, min(1.0, max(averts * scale, floor[0])), min(1.0, max(now * scale, floor[1])),
                       floor[0] > averts * scale or floor[1] > now * scale)


def refusal_jump(warmth: int | None, war_per_city: float, grudge: bool = False, record: float = 0.0,
                 warned: float = 0.0) -> float:
    """The war within 30 turns a refused demand adds over giving in (refusal_jumps' `averts`) - give_in weighs it
    against the advance's worth, never the war that
    follows either way (gift_averts)."""
    return refusal_jumps(warmth, war_per_city, grudge, record, warned).averts


def exchange(we_teach: Advance | None, they_teach: Advance | None, goals: Iterable[Advance],
             prerequisites: Mapping[Advance, Iterable[Advance]], race_cost: float = 0.0,
             gained: float = 0.0) -> bool:
    """Whether to trade an advance for one of theirs. An advance the research plan names as a goal is worth keeping
    from others unless what comes back is on the way to a goal itself: Monarchy went for Pottery, which the plan
    never asked for. Anything else is traded - an advance for an advance is research saved - unless what ours speeds
    of their space race (`race_cost`: space.gift_race_worth, 0 off the parts' way) outweighs what theirs gives us
    (`gained`: its research, and the landing of ours it brings forward)."""
    if race_cost > gained:
        return False
    goals = tuple(goals)
    if we_teach is None or we_teach not in goals:
        return True
    wanted: set[Advance] = set()
    todo = list(goals)
    while todo:
        a = todo.pop()
        if a not in wanted:
            wanted.add(a)
            todo.extend(prerequisites.get(a, ()))
    return they_teach in wanted


def refusal_adds(refused: float, word: float) -> float:
    """The war a refused demand adds over giving in, in a cease-fire: given, the pause holds only as far as the
    asker's word does (`word`, 0..1) - the chance it breaks it anyway is not bought off; refused, `refused`."""
    return max(0.0, refused - (1.0 - min(1.0, max(0.0, word))))


def give_in(worth: float | None, war_cost: float, war_chance: float = P_WAR_IF_REFUSED, deferred: float = 0.0) -> bool:
    """Whether to hand over an advance an emissary demands ("... or face the consequences!"): when the war a refusal
    risks (`war_cost` times its chance) is dearer than what the advance gives them (`worth`: advance_worth; None, no
    advance named: nothing to lose). Trade, Philosophy or Monarchy for nothing to a people who could not hurt us is a
    gift; Space Flight to a rival in the race is the race. `deferred`: the price of the war a gift defers rather
    than averts (decision 28: RefusalJump.deferred x the blow struck at once)."""
    return worth is None or war_chance * war_cost + max(0.0, deferred) >= worth


def trade_wars(war_chance: float, risked: float, averted: float) -> bool:
    """Whether to pay for a pause in a war being lost with a war on a third people - a treaty with them cancelled
    (`war_chance` P_WAR_IF_CANCELLED) or a war declared on them (1.0) at the speaker's demand: when the war it risks
    is the lesser. `risked`: that war's expected cost over its length with its allies, seen and unseen, and with no
    peace to end it - a cancel is a betrayal (bot._provoked_cost); `averted`: what the pause spares of the war being
    lost (bot._pause_worth). Every such price was paid before: b329 traded the Sioux war for the Germans' - nine
    cities more lost to them; b364 t330 accepted the Greeks' cancel knowing no alliance, and five peoples declared
    within four turns - 1 city lost in the 50 turns before, 17 after."""
    return war_chance * risked < averted


# --- a human player's trade in the negotiation window ---------------------------------------------
MAP_REVEAL = {MapScope.TERRAIN: 0, MapScope.TERRAIN_AND_CITIES: 1, MapScope.ENTIRE: 2}   # what a map of ours shows:
                                     # the land; and where our cities stand; and our units too
MAP_HOSTILITY_CAP = 0.5              # a people this hostile (Belief.hostility: a record of broken words, an army massed
                                     # beside a city of ours) is shown no map of ours


def map_shown(scope: MapScope, standing: frozenset[Treaty], trusted: bool, hostility: float) -> bool:
    """Whether a map of ours of `scope` may go to a player who asks for it in a trade. Another player's plans are
    not read - a campaign of theirs on our cities is planned out of sight - so a player gets cautious, generic terms
    (no tuning to any one ruler's ways): the land at peace; where our cities stand only at peace with a player whose
    record earns trust, or in an alliance; our units' places only to a trusted ally. Nothing in a cease-fire, at war
    or with no treaty, and nothing to a people as hostile as MAP_HOSTILITY_CAP."""
    if hostility >= MAP_HOSTILITY_CAP:
        return False
    if Treaty.ALLIANCE in standing:
        limit = 2 if trusted else 1
    elif Treaty.PEACE in standing:
        limit = 1 if trusted else 0
    else:
        return False
    return MAP_REVEAL[scope] <= limit


SALE_SHARE = 0.3                     # the most of the treasury an advance is bought for (as an AI's sale is answered)


def trade_holds(gained: float, cost: float, gold_paid: int, treasury: int) -> bool:
    """Whether a trade of knowledge or gold priced in shields is worth taking: what it gives us (`gained`: the
    advances' research to us, their gold at GOLD_PER_SHIELD) at least what it takes (`cost`: our advances priced as a
    gift to them is, their race and arms; our gold by gold_worth) - and no more than SALE_SHARE of the treasury paid
    out at once."""
    if gold_paid > treasury or gold_paid > SALE_SHARE * treasury:
        return False
    return gained >= cost
