"""What the other players have shown themselves to be, and what we show ourselves to be.

The game's AI is answered by rule (bot.py: the answers to its emissaries), but its deeds are kept like anyone's:
how far its word holds is what a cease-fire it offers is worth, and how much its units count as a threat. The other
*players* matter beyond that - people and bots of any make - because each of them watches what the others do and acts
on it: only they are spoken to, and only their wrongs are answered with a grudge. A player that keeps its treaties is offered more of them; one that breaks them is shut out; one that answers
a betrayal every time is betrayed less. So an image is worth building, and worth reading in others.

**Only what is seen.** Nothing here assumes how another player thinks: a bot across the table may be written by
anyone, and one's own code says nothing about theirs. Everything comes from what the game shows a player - treaties
signed and broken (the Science and Foreign Ministers' notices name who did it, to us and to others), cities taken,
gifts, demands, offers accepted or turned down, their units at our cities in peace. What they *write* (the chat, the
negotiation window) is cheap talk: it is kept, and weighs only as far as their deeds bear it out.

**The ledger.** Deeds are kept per player with the turn they happened on, and the traits are worked out from them
when asked, so that an old deed fades rather than being forgotten at a cut-off:

  - *reliability* - one hazard a turn that the player breaks a treaty with us, its breaches over its *trust*
    (`Ledger.hazard`). Trust is the treaty turns it has kept with us, one a turn; a breach of its own will wipes it -
    the turns before were what the breach refuted - and one its ally's call forced (`FORCED_BREACH_SEVERITY`) a
    quarter. Breaches weigh by their impact - with us whole, with others (where a notice names who broke) half
    (`OTHERS_BREACH`) - and fade over `BREACH_HALF_LIFE`: a treaty breaker is not trusted for many dozens of turns,
    up to hundreds. Before anything is seen the best is assumed (`PRIOR_TRUST` turns against `PRIOR_BREACHES`): a
    first treaty is read as one that holds, and a breach wipes that prior with the rest. Everything is read from the
    one hazard over the turns it is bought for: the chance a treaty breaks before a guard sent away could stand again
    (`PAUSE_RECALL`, the threat its units carry), holds through the blow a pause averts (`SIGN_TURNS`, its *word*;
    of a pause offered at `PAUSE_KEEPS` turns more, `pause_word`: whether to sign), holds for an alliance's length (`RELIABLE_TURNS`, the *reliability*: alliances and what else
    is bought on it for longer), and how long it is expected to hold (`expected_length`, how long our own word on a
    pause is owed). A cease-fire is a treaty with a known end: it protects only for the turns it has left;
  - *aggression* - wars declared and cities taken, against anyone, fading with the turns;
  - *goodwill towards us* - gifts and accepted offers against demands and attacks on us.

**How much it hurt.** Not every wrong is the same wrong, and the answer must show it plainly. Each deed against us
carries a severity from 0 to 100. A city lost is felt by what it meant to us (`city_severity`): the capital is 100;
any other city up to 70 by how long we have held it over the game - the full 70 after `HELD_FULL` turns, less for
a city we took than for one we founded - and up to 30 more by its nearness to the capital and its share of our
production. A city taken in a war and lost three turns later is a slight, soon forgiven; the city our people have
lived in for a hundred turns is not. A treaty broken with us is `BREACH_SEVERITY`, a war declared on us without one
`WAR_SEVERITY`. The answer grows steeply with the severity - the weight in the record, how long the grudge lasts,
how much more the offender's cities are worth taking, and what is said about it - so that a small wrong and a great
one are met in plainly different ways.

**Our own image** is the same ledger kept about ourselves, which is what the others can see of us: every treaty we
break costs what it would cost them in our eyes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

from civ2bot.rulebook import People

from .persona import STANDARD, Persona

FADE = 0.97                          # a deed's weight per turn since it happened: half in some 23 turns
BREACH_HALF_LIFE = 120              # turns in which a breach's weight in the hazard halves: "not trusted for many
                                     # dozens of turns, perhaps hundreds" (the user, LE) - between the two, on a log scale
BREACH_FADE = 0.5 ** (1.0 / BREACH_HALF_LIFE)   # ... a turn: 0.9942
FORCED_BREACH_SEVERITY = 25.0        # a breach its ally's call forced (ACTIVATEALLY): met as a war declared on us
                                     # (WAR_SEVERITY), weighing a quarter of a breach of its own will (impact 0.25) and
                                     # wiping a quarter of its trust
OTHERS_BREACH = 0.5                  # a breach of a treaty with another, where a notice names who broke: half of one with us
PRIOR_TRUST = 200.0                  # the best assumed at a first treaty (the user, 2026-11-20): as if it had kept one this
PRIOR_BREACHES = 0.5                 # ... many turns and broken half a treaty in them - a 2.5 % chance of a break within
                                     # PAUSE_RECALL turns; a breach of its own will wipes it with the rest of its trust
MIN_TRUST = 1.0                      # trust is read as at least a turn: just after a breach the hazard is its breaches
PAUSE_KEEPS = 27.0                   # ... but for the word of a pause offered (pause_word), read as this many turns more:
                                     # of 1687 pauses signed a breaker's held 10 turns in 68 % right after a whole breach
                                     # and 85 % after half a one, or a turn or two on, where MIN_TRUST reads 6 and 22 % - the guards and the
                                     # short pause keep the harsher reading, for what a breaker's blow costs
PAUSE_RECALL = 10                    # turns a guard released or a unit sent away takes to stand again (a defender's
                                     # build, the walk back; defence.THREAT_WINDOW): the threat a treaty takes off is
                                     # the chance it holds that long
SHORT_PAUSE = 0.5                    # LM: the chance of a break within PAUSE_RECALL turns from which a treaty with the
                                     # player is a short pause - more likely than not to break before a unit sent away
                                     # could stand again (an expected hold under 10 / ln 2, some 14 turns): nothing is
                                     # bought on it - our campaigns against it are kept, held from striking
SIGN_TURNS = 1                       # turns a pause offered must hold to pay in the short run: the blow it averts (the
                                     # pause's reckoning counts one round, war.PAUSE_ROUNDS) - its word
RELIABLE_TURNS = 50                  # turns a treaty must hold to be worth more than a pause: an alliance, the war a
                                     # campaign would begin against one that breaks anyway (its reliability)
KEPT_HORIZON = 150                   # turns after which a quiet treaty turn is dropped: trust counts the last 150
TRUSTED = 0.85                       # the chance of holding RELIABLE_TURNS at which a player is trusted with an alliance:
                                     # one that broke none 0.88 from its first treaty; one breach of its own will some
                                     # 125 quiet treaty turns on
AGGRESSIVE = 2.0                     # faded wars and captures at which a player counts as aggressive
HELD_FULL = 100                      # turns of holding a city at which its years weigh fully
AGE_SEVERITY, PLACE_SEVERITY = 70.0, 30.0   # what a city's years, and its place and production, can make it worth
CONQUERED_AGE = 0.6                  # how much a taken city's years count, against a founded one's
BREACH_SEVERITY = 50.0               # a treaty with us broken
WAR_SEVERITY = 25.0                  # a war declared on us where no treaty stood
SPEAK_OUT = 40.0                     # a wrong at least this severe is told to every player ...
OUTRAGE = 80.0                       # ... and one this severe denounced
SHUNNED = 20.0                       # a wrong at least this severe closes the door to treaties while its grudge lasts


class Deed(Enum):
    TREATY_KEPT = "kept a treaty a turn"       # counted per turn a treaty with anyone stood
    TREATY_BROKEN = "broke a treaty"           # declared war on, or cancelled a treaty with, someone at peace with it
    WAR_DECLARED = "declared war"              # on someone it had no treaty with
    CITY_TAKEN = "took a city"
    CITY_BOUGHT = "bought a city under a treaty"   # H140: a city of ours incited to revolt by a treaty partner, as the
                                                   # notice names it - a breach of the treaty, not war; in our own
                                                   # ledger, a city we bought from a treaty partner of ours, or an
                                                   # agent's mission in its city that brought no war (a betrayal)
    GIFT = "gave us a gift"
    DEMAND = "made a demand of us"
    OFFER_ACCEPTED = "accepted our offer"
    OFFER_DECLINED = "declined our offer"
    INTRUSION = "stood at our city in peace"
    SAID = "said"                              # cheap talk: kept, weighs nothing by itself


class BreakerMoment(Enum):
    """When a power's trust record is read and logged (bot._log_breaker_record)."""
    BREACH = "a breach"
    PAUSE_OFFERED = "a pause offered"
    PEACE_SUGGESTED = "a peace suggested"
    ALLIANCE_OFFERED = "an alliance answered"


@dataclass(frozen=True)
class Entry:
    deed: Deed
    turn: int
    victim: People | None = None               # whom it was done to, where it was done to someone (US = ourselves)
    note: str = ""
    severity: float = 50.0                     # how much it hurt, 0-100 (a deed against us; see city_severity)
    ally: People | None = None                 # a breach of a treaty with us: the ally whose call forced it

    @property
    def impact(self) -> float:
        return impact(self.severity)


def impact(severity: float) -> float:
    """A deed's weight in the record by its severity: steeply, so that the capital (4) is a world from a slight (0)."""
    return float((max(0.0, severity) / 50.0) ** 2)


def grudge_turns(severity: float, memory: float = 1.0) -> int:
    """How long a wrong against us is answered before it may be forgiven: some five turns for a slight, 65 for the
    capital - times the persona's `memory` (persona.py)."""
    return int(round((5 + 60 * (max(0.0, severity) / 100.0) ** 1.5) * memory))


def felt(severity: float, anger: float = 1.0) -> float:
    """A wrong's severity as the persona feels it (persona.py's `anger`), within 0-100."""
    return min(100.0, max(0.0, severity) * anger)


def retribution(severity: float) -> float:
    """How much more the offender's cities are worth taking while the grudge lasts: nothing for a slight, four times
    for the capital."""
    return float(1.0 + 3.0 * (max(0.0, severity) / 100.0) ** 1.5)


def city_severity(capital: bool, founded: bool, held_turns: int, distance_to_capital: int, spread: int,
                  shields: int, most_shields: int) -> float:
    """What losing one of our cities means to us, 0-100 (see the module's docstring). `spread`: the distance from the
    capital to our farthest city, against which nearness is measured."""
    if capital:
        return 100.0
    years = AGE_SEVERITY * min(1.0, held_turns / HELD_FULL) * (1.0 if founded else CONQUERED_AGE)
    near = 1.0 - min(1.0, distance_to_capital / max(1, spread))
    output = min(1.0, shields / max(1, most_shields))
    return years + PLACE_SEVERITY * (0.5 * near + 0.5 * output)


@dataclass
class Ledger:
    """What one player has done, as we saw it."""
    player: People
    entries: list[Entry] = field(default_factory=list)

    def add(self, deed: Deed, turn: int, victim: People | None = None, note: str = "", severity: float = 50.0,
            ally: People | None = None) -> None:
        if deed is Deed.TREATY_KEPT:                 # the quiet turns faded to nothing go: one a turn per power
            self.entries = [e for e in self.entries if e.deed is not Deed.TREATY_KEPT or turn - e.turn < KEPT_HORIZON]
        self.entries.append(Entry(deed, turn, victim, note, severity, ally))

    def on_record(self) -> bool:
        """Whether it has done anything beyond keeping its treaties and talking: a breach, a war, a city taken."""
        return any(e.deed not in (Deed.TREATY_KEPT, Deed.SAID) for e in self.entries)

    def _weight(self, deed: Deed, now: int, against_us: bool | None = None, fade: float = FADE) -> float:
        """The deed's faded weight; a deed against us by how much it hurt."""
        return sum(fade ** max(0, now - e.turn) * (e.impact if e.victim == US else 1.0) for e in self.entries
                   if e.deed is deed and (against_us is None or (e.victim == US) == against_us))

    def record(self, now: int) -> tuple[float, float]:
        """Its trust and its breaches as of `now` (the module's docstring): the treaty turns it kept with us since its
        last breach of its own will (an ally-forced one wipes a quarter, its impact), the prior while no breach has
        wiped it; the breaches by impact - with us whole, with others OTHERS_BREACH - faded at BREACH_FADE, with the
        prior's share of PRIOR_BREACHES."""
        prior, kept, broken = 1.0, 0.0, 0.0
        for e in sorted((e for e in self.entries if e.turn <= now), key=lambda e: e.turn):
            if e.deed is Deed.TREATY_KEPT:
                kept += 1.0
            elif e.deed in (Deed.TREATY_BROKEN, Deed.CITY_BOUGHT):
                faded = BREACH_FADE ** max(0, now - e.turn)
                if e.victim == US:
                    left = 1.0 - min(1.0, e.impact)
                    prior, kept = prior * left, kept * left
                    broken += e.impact * faded
                else:
                    broken += OTHERS_BREACH * faded
        return PRIOR_TRUST * prior + kept, PRIOR_BREACHES * prior + broken

    def hazard(self, now: int) -> float:
        """The chance a turn that it breaks a treaty with us: its breaches over its trust (at least MIN_TRUST)."""
        trust, broken = self.record(now)
        return broken / max(MIN_TRUST, trust)

    def holds(self, turns: float, now: int) -> float:
        """The chance a treaty with it holds `turns` turns, by its hazard."""
        return math.exp(-self.hazard(now) * max(0.0, turns))

    def breaks_within(self, turns: float, now: int) -> float:
        """The chance a treaty with it breaks within `turns`: what a treaty with it leaves of the threat over them."""
        return 1.0 - self.holds(turns, now)

    def expected_length(self, now: int) -> float:
        """How many turns a treaty with it is expected to hold: the mean of the hazard's wait (one that broke none
        with us: some 400)."""
        return 1.0 / max(1e-9, self.hazard(now))

    def short_pause(self, now: int) -> bool:
        """LM: whether a treaty with it is a short pause - a break within PAUSE_RECALL turns at least SHORT_PAUSE
        likely: signed when it pays in the short run, nothing bought on it that assumes it holds (the user,
        2026-11-19). One that broke none with us reads 2.5 % from its first treaty."""
        return self.breaks_within(PAUSE_RECALL, now) >= SHORT_PAUSE

    def reliability(self, now: int) -> float:
        """The chance a treaty with it holds RELIABLE_TURNS: what is bought on a treaty with it for longer than a pause
        (alliances, the war a campaign begins against it)."""
        return self.holds(RELIABLE_TURNS, now)

    def word(self, now: int) -> float:
        """The chance a pause with it holds SIGN_TURNS: through the blow it averts - a pause is signed when it pays in
        the short run (LE), whatever is believed of it for longer."""
        return self.holds(SIGN_TURNS, now)

    def pause_word(self, now: int) -> float:
        """The word of a pause offered, or suggested by us: the chance it holds SIGN_TURNS, at what a breaker's pauses
        were seen to hold (PAUSE_KEEPS)."""
        trust, broken = self.record(now)
        return math.exp(-SIGN_TURNS * broken / (PAUSE_KEEPS + trust))

    def breaches(self) -> list[Entry]:
        """Its breaches of a treaty with us, oldest first."""
        return [e for e in self.entries if e.deed is Deed.TREATY_BROKEN and e.victim == US]

    def aggression(self, now: int) -> float:
        """Wars begun and cities taken, against anyone, faded with the turns (a treaty broken is a war begun too)."""
        return (self._weight(Deed.WAR_DECLARED, now) + self._weight(Deed.TREATY_BROKEN, now)
                + 0.5 * (self._weight(Deed.CITY_TAKEN, now) + self._weight(Deed.CITY_BOUGHT, now)))

    def goodwill(self, now: int) -> float:
        """What it has done to us: gifts and accepted offers against demands, intrusions and attacks."""
        return (self._weight(Deed.GIFT, now) + 0.5 * self._weight(Deed.OFFER_ACCEPTED, now)
                - self._weight(Deed.DEMAND, now) - 0.5 * self._weight(Deed.INTRUSION, now)
                - 0.25 * self._weight(Deed.OFFER_DECLINED, now)
                - 3 * (self._weight(Deed.TREATY_BROKEN, now, against_us=True)
                       + self._weight(Deed.WAR_DECLARED, now, against_us=True)
                       + self._weight(Deed.CITY_TAKEN, now, against_us=True)
                       + self._weight(Deed.CITY_BOUGHT, now, against_us=True)))

    def grievance(self, now: int, persona: Persona = STANDARD) -> float:
        """The worst wrong against us still unanswered by time: its severity while its grudge lasts, else 0 - as the
        persona feels it (`felt`, its anger) and for as long as it holds it (`grudge_turns`, its memory)."""
        return max((felt(e.severity, persona.anger) for e in self.entries
                    if e.deed in (Deed.TREATY_BROKEN, Deed.CITY_TAKEN, Deed.WAR_DECLARED) and e.victim == US
                    and now - e.turn < grudge_turns(e.severity, persona.memory)), default=0.0)

    def betrayal(self, now: int, persona: Persona = STANDARD) -> float:
        """H140: the worst city of ours it bought under a treaty, by severity, for BREACH_HALF_LIFE turns: a betrayal
        that shuts it out of treaties, alliances and exchanges that long - and, unlike a grievance, is answered by no
        war (no retribution: its cities are worth no more for it). The persona's anger and memory as in `grievance`."""
        return max((felt(e.severity, persona.anger) for e in self.entries
                    if e.deed is Deed.CITY_BOUGHT and e.victim == US
                    and now - e.turn < BREACH_HALF_LIFE * persona.memory), default=0.0)

    def betrayed_us(self, now: int, at_least: float = 1.0, persona: Persona = STANDARD) -> bool:
        """A wrong against us of at least that severity whose grudge still lasts."""
        return self.grievance(now, persona) >= at_least

    def summary(self, now: int) -> str:
        return (f"{self.player}: reliability {self.reliability(now):.0%} (breaks within {PAUSE_RECALL} turns "
                f"{self.breaks_within(PAUSE_RECALL, now):.0%}), aggression {self.aggression(now):.1f}, "
                f"goodwill {self.goodwill(now):+.1f} ({len(self.entries)} deeds)")


US = People(-3, "us", "our", "")            # the victim when the deed was done to us (no people of the game's)


@dataclass
class Reputations:
    """Every player's ledger, ours among them (`ME`)."""
    ledgers: dict[People, Ledger] = field(default_factory=dict)
    greeted: set[People] = field(default_factory=set)    # players we have told how we deal

    def of(self, player: People) -> Ledger:
        return self.ledgers.setdefault(player, Ledger(player))

    def trusted(self, player: People, now: int, persona: Persona = STANDARD) -> bool:
        """Whether its word is good enough for an alliance: its treaty holds an alliance's length (TRUSTED), it is not
        aggressive, and no betrayal of us (as long as the persona holds one)."""
        ledger = self.of(player)
        return ledger.reliability(now) >= TRUSTED and ledger.aggression(now) < AGGRESSIVE \
            and ledger.grievance(now, persona) == 0 and ledger.betrayal(now, persona) == 0 and ledger.goodwill(now) >= 0

    def shunned(self, player: People, now: int, persona: Persona = STANDARD) -> bool:
        """Whether no treaty with it is signed now: a betrayal of us whose grudge lasts (SHUNNED), or a city of ours
        it bought under a treaty (H140, `betrayal`)."""
        ledger = self.of(player)
        return ledger.betrayed_us(now, SHUNNED, persona) or ledger.betrayal(now, persona) > 0

    def threat_weight(self, player: People, now: int, base: float, covered: float = PAUSE_RECALL,
                      reprisal: float = 0.0) -> float:
        """How much its units count as a threat, from the treaty's base weight (Belief's hostility by the treaty, a
        cease-fire's expiry in it): the treaty takes off the threat only by the chance it holds the `covered` turns
        - PAUSE_RECALL, or what is left of a cease-fire within them (after its expiry the base is war's) - and an
        aggressive player's units count for more. `reprisal` (H140): the least chance its treaty breaks, where we
        bought a city of its under one (`reprisal`) - its hostility expected, not its war."""
        ledger = self.of(player)
        breaks = max(ledger.breaks_within(min(PAUSE_RECALL, covered), now), reprisal)
        return min(1.0, base + (1.0 - base) * breaks + 0.1 * min(3.0, ledger.aggression(now)))


ME = People(-2, "(ourselves)", "our", "")   # our own ledger's key (no people of the game's)


def reprisal(bought: int | None, now: int) -> float:
    """H140: the least chance a treaty partner we bought a city from (on turn `bought`) breaks its treaty with us
    within PAUSE_RECALL turns - its hostility expected, not its war: a short pause at first (SHORT_PAUSE, as likely to
    break as not), fading as a breach does (BREACH_FADE). None: we bought none."""
    if bought is None:
        return 0.0
    return float(SHORT_PAUSE * BREACH_FADE ** max(0, now - bought))


def treaty_breach(change_is_war_or_cancel: bool, had_treaty: bool) -> Deed | None:
    """What a war declared or a treaty cancelled makes of the one who did it: a breach where a treaty stood."""
    if not change_is_war_or_cancel:
        return None
    return Deed.TREATY_BROKEN if had_treaty else Deed.WAR_DECLARED
