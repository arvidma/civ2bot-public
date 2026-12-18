"""Diplomats and spies: what they can do when they reach a foreign city or unit.

An agent acts by walking into its target. The game then offers what applies *here and now* - a diplomat gets four
of the seven city missions, a spy all of them, and a capital cannot be incited at any price - so the offered list is
the only honest account of what is possible, and the bot picks from it exactly as a player does.

  `offered()`      walk in and read the menu, then back out: what this agent could do to this target
  `send()`         walk in and carry a mission through, answering what the game asks along the way
  `investigate()`  the one mission that brings something back: the city's own screen, read as a report

What comes back is the game's own report (`MissionResult.outcome`), because that is what a player has to go on: an
agent that is caught says so, a stolen advance is named, a sabotaged building is named. Whether the agent survives
is read from whether it is still on the map afterwards.

Some of this is dear and some of it starts wars. `Mission.INCITE` buys a city outright where the treasury allows
and the owner is not a democracy - a city bought is a city not besieged - and the price is shown before the money
is spent, so a caller can refuse it (`at_most`).
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Sequence

from .logs import ActionKind, action
from .rulebook import Advance, ImprovementType, People, UnitType
from .city import Commerce, CityTotals, parse_commerce
from .client import Civ2Error
from .decisions import _EMISSARY
from .plans import DecisionPending, NotAffordable, NotBeside, PlanRejected, PriceAboveLimit
from .world import Direction, Position, Town, Unit
from .words import Fit, Line, Phrase, Section, game_words

if TYPE_CHECKING:
    from .player import Dialog, Player

MENU = Section.SPYMENU                     # the menu an agent gets on entering a city
UNIT_MENU = Section.SABOTAGEOPTIONS        # ... and a spy on meeting a lone unit
#: a diplomat meeting a lone unit is offered no menu: the game names the unit's price at once (DESERT2, or DESERT
#: where the treasury cannot pay it) - bribery is all a diplomat can do to a unit
UNIT_PRICE = (Section.DESERT, Section.DESERT2)
CONFIRM = (Section.INCIDENT, Section.MAJORINCIDENT, Section.STEALHARD, Section.SABOTAGEHARD)
#: "... a specific advance?" - and then a list to pick from
SPECIFIC = (Section.STEALSPECIFIC, Section.SABOTAGESPECIFIC)
PICK_LIST = (Section.TAKECIV, Section.SABOTAGE)   # the list the answer "Yes." opens (SABOTAGE: "Select Primary Target")
#: the game names its price before the money is spent: with the choice to pay where the treasury holds it
#: (DESERT2's "Forget it." / "Pay 428 gold."), with OK alone where it does not (DESERT)
PRICE = (Section.DISSIDENTS, Section.DESERT, Section.DESERT2)
#: what the game says after a mission (CITYCAPTURE: a city incited, "Spanish Diplomat incites Osaka. 101 gold pieces
#: plundered.")
REPORTS = (Section.STEAL, Section.NOSTEAL, Section.SABOTAGEONE, Section.SABOTAGETWO, Section.SABOTAGENO,
           Section.BLEWITUP, Section.BOND, Section.BOND007, Section.BONDGLORY, Section.NAILED, Section.WATERSUPPLY,
           Section.PLANTEDNUKE, Section.PLANTEDNUKE2, Section.CITYCAPTURE, Section.CURSES)
#: what tells of a war a mission began (PLANTEDNUKE2: every nation's)
WAR = (Section.INCIDENTWAR, Section.PRETEXT, Section.PRETEXTALLIED, Section.INCIDENTTERROR, Section.PLANTEDNUKE2)
SETTLE_MS = 120                      # the game has stopped working for this long: what follows an answer is up
SETTLE_WAIT = 3.0                    # ... and this is how long that is worth waiting for
NUKE_STILL = 10.0                    # seconds of quiet before a planted device's errand is over (the blast is drawn)


def _offered_as(line: str) -> "Mission | UnitMission | None":
    """Which mission a line on the menu is. The words differ a little between a spy and a diplomat."""
    return next((k for k in (*Mission, *UnitMission) if line.startswith(k.value.rstrip("."))), None)


class Payment(Enum):
    """What a line of a price's question does (GAME.TXT DISSIDENTOPTIONS and DESERT2)."""
    DECLINE = "decline"                          # "Never mind.", "Forget it."
    INCITE = "incite"                            # "Incite revolt.": the revolt, no incident
    INCITE_WITH_INCIDENT = "incite with incident"   # "Incite revolt (causes incident).": at peace, an incident with it
    SUBVERT = "subvert"                          # "Subvert city (Goldx2, no incident).": twice the price, no incident
    PAY = "pay"                                  # "Pay 428 gold.": a unit's desertion


#: the lines by their beginnings, the longest first (GAME.TXT DISSIDENTOPTIONS, DESERT2)
_PAYMENT_LINES: tuple[tuple[str, Payment], ...] = (
    (Phrase.INCITE_REVOLT_CAUSES_INCIDENT, Payment.INCITE_WITH_INCIDENT), (Phrase.INCITE_REVOLT, Payment.INCITE),
    (Phrase.SUBVERT_CITY, Payment.SUBVERT), (Phrase.NEVER_MIND, Payment.DECLINE), (Phrase.FORGET_IT, Payment.DECLINE),
    (Phrase.PAY, Payment.PAY))


@dataclass(frozen=True)
class PriceChoice:
    """A line of a price's question: what it does, and the game's own words for it."""
    payment: Payment
    line: str


def _payment(line: str) -> Payment | None:
    return next((p for start, p in _PAYMENT_LINES if line.startswith(start)), None)


def _choices(options: "Sequence[str]") -> tuple[PriceChoice, ...]:
    return tuple(PriceChoice(p, o) for o in options if (p := _payment(o)) is not None)


def _declines(option: str) -> bool:
    """The answer that leaves a price unpaid ("Never mind.", "Forget it.")."""
    return _payment(option) is Payment.DECLINE


def _line_for(options: "list[str]", mission: "Mission | UnitMission") -> str | None:
    return next((o for o in options if _offered_as(o) is mission), None)


@game_words(Fit.LINE)
class Mission(Enum):
    """What an agent can do to a city. The game offers the ones that apply; the rest are not on the menu.

    A spy and a diplomat are offered the same things in slightly different words - a spy investigates for free and
    the menu says so - so a mission is recognised by what its line begins with."""
    EMBASSY = "Establish Embassy"
    INVESTIGATE = "Investigate City"                # a spy's line reads "Investigate City (Free)"
    STEAL = "Steal Technology"
    SABOTAGE = "Industrial Sabotage"
    POISON = "Poison Water Supply"          # spy only
    NUKE = "Plant Nuclear Device"           # spy only
    INCITE = "Incite a Revolt"              # not against a capital, nor against a democracy


@game_words(Fit.LINE)
class UnitMission(Enum):
    """... and to a lone unit standing in the open."""
    BRIBE = "Bribe Unit."
    SABOTAGE = "Sabotage Unit."


@dataclass(frozen=True)
class Price:
    """What the game says a city's dissidents, or a unit, will take. Shown before anything is spent."""
    city: Town | None                # the city whose dissidents would revolt ...
    unit: UnitType | None            # ... or the unit that would desert
    owner: People | None             # whose unit it is
    gold: int
    choices: tuple[PriceChoice, ...]   # the dialog's lines, by what each does ("Incite revolt.", "Pay 428 gold.") -
                                     # none where the treasury cannot pay it: the game then shows the price with OK
                                     # alone
    agent: int = -1                  # the agent that asked (its id)

    @property
    def affordable(self) -> bool:
        return bool(self.choices)

    def offers(self, payment: Payment) -> bool:
        return any(c.payment is payment for c in self.choices)

    @property
    def mission(self) -> "Mission | UnitMission":
        """What the price buys: a city's revolt, or a unit's desertion."""
        return Mission.INCITE if self.city is not None else UnitMission.BRIBE


@dataclass(frozen=True)
class CityIntelligence:
    """What an investigation brought back: the foreign city's own screen, as the agent saw it.

    This is a *report*, not a snapshot - it is true of the turn it was taken and goes out of date from then on.
    Buildings do not walk away, so it stays a strong indication for a long time; the garrison does not."""
    city: Town                       # the city, its tile and owner
    position: Position               # the city's tile (world.CityRef): where the agent walked in
    turn: int
    buildings: tuple[ImprovementType, ...]   # the City Improvements list
    totals: CityTotals               # food, trade, the rates, production
    commerce: Commerce | None        # what it supplies and demands
    lines: tuple[str, ...]           # everything the window showed, for what the fields do not cover
    happy: int | None = None         # the citizens row's happy faces (None: not read)
    unhappy: int | None = None       # ... and its unhappy ones (angry counted among them)

    @property
    def margin(self) -> int | None:
        """Happy less unhappy citizens as the row showed them: a city riots when it goes below nought (None: unread)."""
        return None if self.happy is None or self.unhappy is None else self.happy - self.unhappy


# --- why an errand ended before the mission (MissionResult.why): the agent went in, and no more --------------------
@dataclass(frozen=True)
class NotOfferedHere:
    """The mission is not among what the game offers the agent at the target: `offered` is what is (`options` the
    menu's own lines)."""
    mission: "Mission | UnitMission"
    options: tuple[str, ...]
    offered: "tuple[Mission | UnitMission, ...]" = ()

    def __str__(self) -> str:
        return f"{self.mission.value!r} is not offered here: {list(self.options)}"


@dataclass(frozen=True)
class WantNotHere:
    """What was wanted is not among what can be taken or wrecked here: `offered` is what can (`options` the list's
    own lines)."""
    want: "Advance | ImprovementType"
    options: tuple[str, ...]                      # the game's list, as it writes it
    offered: "tuple[Advance | ImprovementType, ...]" = ()

    def __str__(self) -> str:
        return f"{self.want} is not among what can be taken here: {list(self.options)}"


MissionStop = NotOfferedHere | NotAffordable | PriceAboveLimit | WantNotHere


class _Abandoned(Exception):
    def __init__(self, why: MissionStop) -> None:
        super().__init__(str(why))
        self.why = why


@dataclass(frozen=True)
class MissionResult:
    """How it went, in the game's own words - or, with `why`, how the errand ended before the mission: the agent
    went in (the walk is spent either way), and the game offered no such mission, asked too much, or had not what
    was wanted. `done` tells the two apart."""
    mission: Mission | UnitMission
    outcome: str                     # what the reports said, in the game's words ("Temple destroyed!" ...)
    agent_survived: bool             # a spy often escapes; a diplomat is spent
    caused_war: bool
    intelligence: CityIntelligence | None = None
    why: MissionStop | None = None
    reports: tuple[Section, ...] = ()   # the reports' sections in the order shown (REPORTS, WAR): what the words say
                                        # without matching them - SABOTAGEONE a building destroyed, NAILED the agent
                                        # captured before completing the mission

    @property
    def destroyed(self) -> bool:
        """Whether the sabotage destroyed a building (the report `SABOTAGEONE`; a Spy's targeted sabotage destroys
        the building it was sent for or nothing)."""
        return Section.SABOTAGEONE in self.reports

    @property
    def foiled(self) -> bool:
        """Whether an agent of the city's owner standing inside foiled the theft (the report `CURSES`, "Espionage
        attempt foiled by enemy ...!"): the advance is not taken, and the thief stays beside the city with its move
        spent, free to try again the next turn."""
        return Section.CURSES in self.reports

    @property
    def done(self) -> bool:
        return self.why is None


class SecretService:
    """The agents' executor: `p.espionage`."""

    def __init__(self, player: "Player"):
        self._p = player

    # --- reaching the target ------------------------------------------------------------------
    def _enter(self, agent: Unit, target: Position) -> "list[str]":
        """Walks the agent into the target and returns what the game offers there. A diplomat meeting a lone unit is
        shown the unit's price at once, with no menu: that is the bribe's line alone, the price left standing."""
        if self._p.dialog() is not None:
            raise DecisionPending("the game is waiting for a decision; answer it first")
        active = self._p.units.activate(agent)
        width, _ = self._p.view.map_size()
        towards = next((d for d in Direction if active.unit.position.step(d, width) == target), None)
        if towards is None:
            raise NotBeside(f"{agent.kind} #{agent.id} at {active.unit.position} is not next to {target}",
                            active.unit.position)
        self._p.units.commit(self._p.units.plan(active).move(towards))
        end = time.time() + 10.0                    # under load the menu is slow to come (duel_test at a load of 30)
        while time.time() < end:
            d = self._p.dialog()
            if d is not None and d.section in (MENU, UNIT_MENU):
                return list(d.options)
            if d is not None and d.section in UNIT_PRICE:
                return [UnitMission.BRIBE.value]
            time.sleep(0.05)
        raise PlanRejected(f"{agent.kind} #{agent.id} was offered nothing at {target}")

    @action(ActionKind.MISSION_OFFERED)
    def offered(self, agent: Unit, target: Position) -> "tuple[Mission | UnitMission, ...]":
        """What this agent could do to this target, as the game offers it - then backs out again.

        The move is spent either way: a player who walks a diplomat up to a city and thinks better of it has still
        walked it there."""
        options = self._enter(agent, target)
        kinds: "list[Mission | UnitMission]" = []
        for o in options:
            kind = _offered_as(o)
            if kind is not None:
                kinds.append(kind)
        self._back_out()
        return tuple(kinds)

    # --- carrying a mission through -----------------------------------------------------------
    @action(ActionKind.MISSION_PRICE)
    def price_of(self, agent: Unit, target: Position, mission: "Mission | UnitMission") -> Price | None:
        """What the game asks for a city's dissidents or a unit's loyalty, without paying it.

        The menu is left open on the price, so the caller can go on with `accept()` or back out."""
        # whose unit stands there, by the colour it is drawn in: the price's text names the owner by its adjective,
        # which a tribe named blank or after another people does not tell apart
        drawn = next((u.owner for u in self._p.view.visible_units() if (u.x, u.y) == (target.x, target.y)), None)
        options = self._enter(agent, target)
        line = _line_for(options, mission)
        if line is None:
            self._back_out()
            raise PlanRejected(f"{mission.value!r} is not offered here: {options}")
        d = self._choose(line)
        while d is not None and d.section in CONFIRM:
            self._p.answer(option=len(d.options) - 1 if d.options else 0)   # the last choice is the one that goes on
            d = self._settle()
        if d is None or d.section not in PRICE:
            return None
        gold = next((int(v) for k, v in d.params.items() if k.startswith("NUMBER") and str(v).isdigit()), 0)
        rules = self._p.rulebook
        if d.section == Section.DISSIDENTS:
            named = str(d.params.get("STRING0", "")).strip()
            return Price(self._p.town_lookup()(named) if named else None, None, None, gold, _choices(d.options), agent.id)
        by_name = rules.people_named(str(d.params.get("STRING0", "")))
        owner = self._p.people_of_civ(drawn)
        return Price(None, rules.unit_type(str(d.params.get("STRING1", "")).strip()),
                     owner if owner is not None else by_name, gold, _choices(d.options), agent.id)

    @action(ActionKind.MISSION_ACCEPT)
    def accept(self, price: Price, choice: Payment | None = None) -> MissionResult:
        """Pays what `price_of` showed, the way `choice` says (one its `choices` offer); the first that acts is the
        default.
        A price the treasury cannot pay is refused, and the price shown is closed."""
        d = self._p.dialog()
        if d is None or d.section not in PRICE:
            raise PlanRejected("the game is no longer asking for a price")
        if not price.affordable:
            self.decline()
            raise PlanRejected(f"the price is {price.gold} gold, more than the treasury holds")
        acting = [c for c in price.choices if c.payment is not Payment.DECLINE]
        wanted = next((c for c in acting if c.payment is choice), None) if choice is not None else \
            next(iter(acting), price.choices[0])
        if wanted is None:
            raise PlanRejected(f"the price offers no {choice}: {[c.line for c in price.choices]}")
        self._p.answer(option=wanted.line)
        return self._finish(UnitMission.BRIBE if wanted.payment is Payment.PAY else Mission.INCITE, agent=price.agent)

    @action(ActionKind.MISSION_DECLINE)
    def decline(self) -> None:
        """Leaves a price `price_of` showed unpaid ("Never mind.", "Forget it.", or the OK of a price out of reach)."""
        d = self._p.dialog()
        if d is None or d.section not in PRICE:
            raise PlanRejected("the game is not asking for a price")
        no = next((o for o in d.options if _declines(o)), None)
        if no is not None:
            self._p.answer(option=no)
        else:
            self._p.answer(button=d.buttons[0])
        self._p.wait_dialog_gone()

    @action(ActionKind.MISSION)
    def send(self, agent: Unit, target: Position, mission: "Mission | UnitMission",   # noqa: C901
             at_most: int | None = None, want: "Advance | ImprovementType | None" = None) -> MissionResult:
        """Walks the agent in and carries the mission through, answering what the game asks along the way.

        `at_most` bounds what may be spent where the game asks for money; the mission is abandoned above it, and
        nothing is paid. `want` names what to take or wreck where the game offers the choice ("a specific civilization
        advance?"): without it the agent takes whatever it finds, which is the easier errand. A name the list does
        not carry is refused, and the agent is left having gone in - the walk is spent either way."""
        options = self._enter(agent, target)
        try:
            line = _line_for(options, mission)
            if line is None:
                self._back_out()
                raise _Abandoned(NotOfferedHere(mission, tuple(options),
                                                tuple(m for m in map(_offered_as, options) if m is not None)))
            d = self._choose(line)
            while d is not None and (d.section in CONFIRM or d.section in SPECIFIC):
                if d.section in SPECIFIC:
                    d = self._choose_target(d, want, mission)
                else:
                    self._p.answer(option=len(d.options) - 1 if d.options else 0)
                    d = self._settle()
            if d is not None and d.section in PRICE:
                gold = next((int(v) for k, v in d.params.items() if k.startswith("NUMBER") and str(v).isdigit()), 0)
                if not d.options:
                    self.decline()
                    raise _Abandoned(NotAffordable(gold))
                if at_most is not None and gold > at_most:
                    self.decline()
                    raise _Abandoned(PriceAboveLimit(gold, at_most))
                self._p.answer(option=next(o for o in d.options if not _declines(o)))
                d = self._settle()
        except _Abandoned as ended:
            # the agent went in and no more: a value, since the walk is spent (the contract: after the game is touched)
            return MissionResult(mission, str(ended.why), self._alive(agent.id), False, why=ended.why)
        if mission is Mission.INVESTIGATE:
            return self._investigated(target)
        return self._finish(mission, agent.id, seen=d)

    def _choose_target(self, d: "Dialog", want: "Advance | ImprovementType | None",
                       mission: "Mission | UnitMission") -> "Dialog | None":
        """Answers "shall our agent go for something in particular?" and, where it says yes, picks it from the list."""
        if want is None:
            self._p.answer(option=0)                    # "No, any will do." - the easier errand
            return self._settle()
        self._p.answer(option=len(d.options) - 1)       # "Yes."
        nxt = self._settle()
        if nxt is None or nxt.section not in PICK_LIST:
            return nxt                                  # the game did not offer the list after all; the errand goes on
        if want.name not in nxt.options:
            # The agent has gone in and the errand is over. Backing out leaves the game with its own word on what
            # became of the agent, and the advisor's window standing; both are cleared, because nothing else can be
            # picked while they are up.
            self._p.answer(button="Cancel" if Line.CANCEL in nxt.buttons else nxt.buttons[0])
            self._quiet()
            rules = self._p.rulebook
            raise _Abandoned(WantNotHere(want, tuple(nxt.options), tuple(
                x for x in (rules.advance_named(o) or rules.improvement_type(o.strip()) for o in nxt.options) if x is not None)))
        self._p.answer(option=want.name, button=Line.OK)
        return self._settle()

    @action(ActionKind.INVESTIGATE)
    def investigate(self, agent: Unit, target: Position) -> CityIntelligence:
        """The one mission that brings something back: the city's own screen, buildings and all."""
        out = self.send(agent, target, Mission.INVESTIGATE)
        if out.intelligence is None:
            raise Civ2Error(f"the investigation showed nothing: {out.outcome}")
        return out.intelligence

    # --- reading what happened ----------------------------------------------------------------
    def _settle(self) -> "Dialog | None":
        """What the game brings up after an answer, once it has stopped working on it.

        The game says when it is resting (`IDLE`), so this waits for that rather than for a guessed number of
        seconds: quicker when the game is quick, and patient when it is not."""
        self._p.client.settled(SETTLE_MS, SETTLE_WAIT)
        self._p.client.windows()                            # a synchronisation point with the game's thread
        return self._p.dialog()

    def _quiet(self, still: float = 1.5, limit: float = 10.0) -> "tuple[list[str], bool, list[Section]]":
        """Answers what the game says and closes what it opens until it has been still for a while, and brings back
        what was said.

        An errand ends in its own time: the word on what became of the agent comes a moment after the deed, a
        stolen advance opens its page in the Civilopedia, and a broken-off errand ends the same way. Nothing else
        can be picked while any of it stands, so the agent's work is not done until the screen is quiet again."""
        said: list[str] = []
        sections: list[Section] = []
        war = False
        end = time.time() + limit
        calm = time.time() + still
        while time.time() < min(end, calm):
            d = self._p.dialog()
            if d is not None and (d.section == Section.EMISSARY or _EMISSARY.match(d.title)):
                break                                    # the wronged people come to talk (a city incited): the
            if d is not None:                            # caller's to answer, not the errand's
                if d.section in REPORTS or d.section in WAR:
                    said += [t.strip() for t in d.text if t.strip()]
                    sections.append(Section(d.section))
                    war = war or d.section in WAR
                self._p.answer(button=d.buttons[0] if d.buttons else "OK")
                calm = time.time() + still
            elif self._p.window("city") is not None:     # a city incited opens its window, as a city taken does
                self._p.turn.close_city()
                calm = time.time() + still
            else:
                try:
                    closed = self._p.turn.close_window()
                except Civ2Error:                        # a dialog came up in front of it meanwhile
                    closed = True
                if closed:
                    calm = time.time() + still
                else:
                    time.sleep(0.1)
        return said, war, sections

    def _choose(self, line: str) -> "Dialog | None":
        """Picks the mission's line from the menu - unless the game named a unit's price at once (a diplomat at a
        lone unit), which is the bribe's question already."""
        d = self._p.dialog()
        if d is not None and d.section in UNIT_PRICE:
            return d
        self._p.answer(option=line)
        return self._settle()

    def _back_out(self) -> None:
        d = self._p.dialog()
        if d is not None and d.section in UNIT_PRICE:
            self.decline()
        elif d is not None and Line.CANCEL in d.buttons:
            self._p.answer(button=Line.CANCEL)
            self._p.wait_dialog_gone()

    def _finish(self, mission: "Mission | UnitMission", agent: int,
                seen: "Dialog | None" = None) -> MissionResult:
        """Answers the game's reports, keeps what they said, and leaves the screen as it found it."""
        said: list[str] = []
        sections: list[Section] = []
        war = False
        if seen is not None:
            if seen.section in REPORTS or seen.section in WAR:
                said += [t.strip() for t in seen.text if t.strip()]
                sections.append(Section(seen.section))
                war = seen.section in WAR
            self._p.answer(button=seen.buttons[0] if seen.buttons else "OK")
        # a planted device goes off only after the spy's report, and the blast is drawn before the news comes
        more, also_war, also = self._quiet(NUKE_STILL, 3 * NUKE_STILL) if mission is Mission.NUKE else self._quiet()
        return MissionResult(mission, " ".join(said + more), self._alive(agent), war or also_war,
                             reports=tuple(sections + also))

    def _alive(self, agent: int) -> bool:
        """Whether the agent is still on the map. A spy often escapes; a diplomat is spent by what it does."""
        return any(u.id == agent for u in self._p.world.survey(with_map=False).units)

    def _investigated(self, target: Position) -> MissionResult:
        """The investigation opens the foreign city's own window. Everything in it is drawn on the screen. The window
        can come up a moment after the game has gone quiet, so it is looked for a little while."""
        window = self._p.window("city")
        end = time.time() + SETTLE_WAIT
        while window is None and time.time() < end:
            time.sleep(0.1)
            window = self._p.window("city")
        if window is None:
            return MissionResult(Mission.INVESTIGATE, "the city window did not open", False, False)
        lines = window.lines()
        name = re.sub(r"^City of ", "", lines[0].split(",")[0]) if lines else ""
        totals = self._p.cities._totals(window)
        commerce = parse_commerce([e["text"] for e in sorted(window.texts, key=lambda e: e["y"])], self._p.town_lookup())
        buildings = self._p.cities.improvements_shown()
        faces = self._p.cities.citizens_shown()
        self._p.turn.close_city()
        owner = next((k.owner for k in self._p.view.known_cities() if (k.x, k.y) == (target.x, target.y)), None)
        report = CityIntelligence(Town(name, target, owner), target, self._p.view.game().turn, buildings, totals, commerce,
                                  tuple(lines), *(faces if faces is not None else (None, None)))
        return MissionResult(Mission.INVESTIGATE, f"investigated {name}", False, False, report)
