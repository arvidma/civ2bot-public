# The API for writing a bot

The library is called `civ2bot` and lives in `python/civ2bot/`. It requires Python 3.11+ and no third-party packages.
A bot connects to the bot server in a running game instance (start one with `tools/match.py` or
`tools/quick.py`, see [tools.md](tools.md)).

```python
import sys; sys.path.insert(0, "python")
from civ2bot import Civ2Client, Player

p = Player(Civ2Client("127.0.0.1", 4960))      # port: 4960+N for the match's instances, 4940 for quick.py
```

## The basic principle

The API gives **exactly the information and the possible actions that the game's GUI gives a human player**.
Foreign units are visible only if the game draws them, foreign cities have the size they had when they were last
seen, the map shows the last seen improvements, and information about other powers requires contact (and an embassy
for more). All input goes the same way as a human's, so the game itself decides what is allowed.

## The shape

Every game concept is a strictly typed, immutable class (**snapshot**). Changes are described in a pure
**plan** that does not touch the game – it has `.problems` that points out errors in advance. One **executor** per
domain is the only one that touches the game; a reversible domain answers with an `Outcome`, an irreversible one with
a `Progress` that says how far it got. The whole of it: [api-design.md](api-design.md).

All plans are rejected with `StaleSnapshot` if the snapshot they were built on no longer holds, and with `PlanRejected`
if they are invalid or could not be carried out. The kinds of `PlanRejected` say why, and are caught by their types,
never by the words of their messages:

| Exception | Why |
|---|---|
| `NotActivated` | the unit could not be made the one awaiting orders, as a rule for want of moves |
| `NoMovesLeft` (a `NotActivated`) | the game said the unit has no moves left this turn: the city screen offers it no "Activate Unit", or a click in View Pieces (or its row in the stack dialog) brought another unit up |
| `NotPickable` (a `NotActivated`) | the unit rests below the units the game shows of its tile (9 in the stack dialog, 18 in the city window) |
| `NotBeside` | the unit does not stand next to the tile it was to step onto; `at` says where it does stand - on that tile itself, sometimes |
| `DecisionPending` (also a `QuestionPending`) | a question of the game's stands: answer it (`p.decisions`) and try again |
| `ModalWindowOpen` (a `DecisionPending`) | `p.do` gave no menu command: a window the game waits on stands (its dialog, a report, a picture, Windows' file box) and would take the command inside its own loop; `window` is the topmost such: answer or close it (`p.turn.clear()`) and try again |
| `CityGone` (a `StaleSnapshot`) | no city of ours stands where the snapshot had one (taken, starved away, disbanded): read again |

Of the other `Civ2Error`s: `QuestionPending` (an operation met the game's own question on its way: answer it and try
again), `DialogTimeout` (the dialog an operation opened did not come in time: look at what stands and try again),
`ServerGone` (the bot server does not answer, a reconnection included: the game is gone or being started again) and
`NotOnScreen` (a tile to click is not in the map window: centre it and try again).

## The main loop

A bot inherits the loop from `civ2bot.botkit.BotBase` (see [Writing a bot](#writing-a-bot-botbase) below); this is
what it does underneath:

```python
from typing import assert_never
from civ2bot.questions import UnknownQuestion
from civ2bot.turn import (Asked, ChatOpen, EndOfTurn, GameOver, InCity, Negotiating, SeatLost, Stuck, Told, UnitUp,
                          Viewing, Waiting, WindowUp)

while True:
    match p.turn.situation(p.turn.wait()):     # wait() blocks until something needs attention; the situation carries it
        case Asked(decision=d):                 # the game asks: d.question is typed, with its answers
            p.answer(d.question.first) if isinstance(d.question, UnknownQuestion) else ...
        case Told(decision=d):                  # the game tells: d.event is typed
            p.decisions.decide(d)               # acknowledged: the first button
        case UnitUp(unit=active):               # a unit awaits orders: p.units.plan(active) ... p.units.commit(plan)
            ...
        case InCity():                          # the city window is open (new city, "Zoom to City" ...)
            p.turn.close_city()
        case Negotiating(talk=talk):            # a human player's audience (talk None for a moment while it opens)
            if talk is not None:
                p.diplomacy.parley_press(talk, talk.end)   # a press the window minted
        case WindowUp():                        # an advisor or the like
            p.turn.close_window()
        case Viewing():                         # view mode that attention() could not end by itself (rare)
            p.turn.resume_moving()
        case EndOfTurn():                       # all units have moved
            p.turn.end_turn()                   # closes a city window left open first
        case GameOver():                        # the game has run its course
            break
        case Waiting() | ChatOpen():
            pass
        case SeatLost() | Stuck():              # BotBase's own (a seat without its host, its watchdog): not from situation()
            pass
        case _ as never:
            assert_never(never)                 # mypy: every situation of the closed set is handled
```

`Attention` is the tag behind each situation (`situation.attention`), for a loop that switches on it as the one
underneath did; `BotBase.act` is the `match` above with the bot's hooks in the arms.

The domains repair the GUI states that only get in the way: `units.active()` closes a city window left open by a
change of build or a purchase and ends a view mode left on by a click, and `turn.end_turn()` closes the city window
the game would not go on past. What the game itself puts up - a city window after "Zoom to City", an advisor's report
- is still for the loop to see and close.

`Attention.GAME_OVER` says the game has run its course - the last year is announced with a retirement and the game
drops to the main menu with everything unloaded. `p.lobby.closing_score()` reads the closing screens; answering on
past them starts setting up somebody else's next game.

`Attention` is listed in the order things must be handled: an open decision blocks everything else.
In a network game `WAITING` is the normal state while other players move – but not the only one: the game can open a
window for us in the middle of another power's turn (an intelligence report after an exchange of embassies) and waits
until it is closed, so `WINDOW` must be handled there too. The loop above does.

## The domains

### `p.world` – the world (`world.py`)

```python
w = p.world.survey()                        # World; survey(with_map=False) skips the map (faster), foreign=False
                                            # also the foreign units, cities and powers; each part read once
w.clock                                     # Clock(turn, year); str() → "A.D. 220"
w.units, w.cities                           # own: Unit (kind: UnitType; home_city is the supporting city's tile; stack_place its place in the tile's stack, top first), City
w.sighted_units, w.known_cities             # foreign: SightedUnit (the top of its stack; stacked: more stand
                                            #   under it - the map's doubled shield); KnownCity (size_when_seen; walled: the walls
                                            #   the map draws, live also on a fogged tile; occupied: the flag the
                                            #   map draws beside a city with units inside, as last seen;
                                            #   drawn_era: CityEra ANCIENT / INDUSTRIAL / MODERN, its owner's;
                                            #   in_disorder: the raised fist drawn for a rioting city, live)
w.powers                                    # ForeignPower(civ, treaties, intelligence | None); attitude: p.diplomacy
w.map.get(Position(17, 3))                  # MapTile(position, terrain, river, improvements, special) or None = unexplored
w.map.neighbours(pos)                       # {Direction: MapTile} - the explored tiles next to pos
w.map.distance(a, b)                        # moves between two tiles, the short way around the world
w.map.adjacent(pos), w.map.city_radius(pos) # positions one move away / in a city's radius (21), on the map
w.map.direction_towards(a, b)               # the single step from a that comes closest to b
w.map.is_coastal(pos), w.map.regions()      # known ocean next to it; continents (regions(land=False): seas)
w.power_of(event.people)                    # the ForeignPower that plays a People (an event's, a relation's), or None
w.power_named("the Germans")                # ... and by a name, for a text the API has not typed
w.city_at(pos), w.known_city_at(pos), w.town_named("Rome")   # a city by its tile; a Town (below) by a text's name
w.pickable(unit), w.stack_shown(pos)       # whether the game lets us pick the unit from its tile: the top 18 in a
                                            #   city of ours (its window's icons), the top 9 elsewhere ("Select Unit
                                            #   To Activate"); one below rests out of reach (world.stack_shown(in_city))
pos.step(Direction.NE, w.map.width)
```

Map coordinates: `x + y` is always even; `WorldMap.width` is counted in half tiles. The map wraps around in x: measure
with `w.map.distance()` (or `pos.distance_to(other, map_width)`) - `pos.distance_to(other)` without the width does not
go the short way around. The same functions exist without a map for a caller that has only the width
(`world.distance`, `adjacent`, `city_radius`, `direction_towards`, `CITY_RADIUS`).

**A city is known by its tile.** A city never moves and no two cities share a tile, so every call that takes a city
takes a `CityRef`: a `Position`, any snapshot of the city (`City`, `KnownCity`, `CityDetail`, `Production`, a `Town`,
all with `.position`) or a name. Keep cities in a bot's own tables by their tile, too. A name is accepted, and refused
when two of our cities share it - on a long game the game runs out of names and starts its list again (`Civ2Error`
naming the tiles; `at=Position(x, y)` says which one a name means); `BotBase` renames a city that shares a name at
the start of each turn, as a player would.

The game's texts name a city by its name only. The API hands a city named in a text out as a `Town`: the name, and -
where the world knows the city, ours or a foreign one we have seen - its tile and its owner, looked up when the
`Decision` (an `Audience`, a `Parley`, a report) is made. A city the game names that nobody of ours has seen has its
name alone (`town.known` is False) - that is all a player has too.

### `p.turn` – the turn (`turn.py`)

`attention()`, `wait(timeout)`, `end_turn()`, `close_city()`, `close_window()`. A file dialog standing (the game's
own save, the referee's) is left alone for `FILE_DIALOG_GRACE` seconds before a bot acts on it. `close_window()` tells
whether the window is gone: a Close pressed as a dialog of the game's comes up over the window waits behind it.
`end_turn()` presses Enter only at the status panel's End of Turn prompt (on a bare map Enter opens the city under the
cursor); with "Viewing Pieces" and no prompt it presses Move Pieces first. Once our End has taken and the game waits
on the other humans - a network game shows our move until they have ended, a simultaneous one always - `attention()`
says `WAITING` (`handed_over()`).

### `p.screen()` – the screen as a state (`screen.py`)

`Attention` is built on one look at the screen: every window of the game in its z-order as a typed layer, and the one
state the whole of it is in. A window wholly under another is still there (`covered`): a click on the map brings the
map forward over a report the game is waiting on, and the game goes on waiting.

```python
s = p.screen()
s.layers                                    # topmost first: Layer(kind=LayerKind.DIALOG|PICTURE|REPORT|CITY|MAP ..., covered)
s.state                                     # State.DIALOG, REPORT, CITY, PARLEY, CHAT, UNIT, END_OF_TURN, VIEWING, WAITING
s.modal, s.buried                           # what the game waits on; the part of it under the map
s.allows(Gesture.MAP_CLICK)                 # nothing modal anywhere (the units domain refuses map clicks otherwise)
s.to_clear()                                # what stands between the player and the map, topmost first
s.over_dialog()                             # what lies over the game's dialog and goes before it is answered
p.turn.clear()                              # closes those that need no decision (reports, pictures, the city window,
                                            # the chat); stops at the game's dialog or the negotiation; returns the state
```

Every window is known by what it is, never by being none of the others. The bot server names the map, the two panels,
the city window and the game's dialogs by the game's object each one draws through (`WINDOWS ROLES`); the chat, the
negotiation, the tax window and a prompt are known by their structure; the rest by their text and controls. A window
is a dialog by being the bot server's dialog window - a dialog record whose buttons sit in the map, a panel or the city
window is no dialog standing, whatever the record says (a `WARNING`, topic `CENSUS`).

### `p.census()` – every window, and what awaits input (`census.py`)

The slower, full look behind `screen()`: every window of the process - the main window, its children and their
controls, Windows' own file box and menus - in z-order, each with its role, the evidence it is known by, and the one
that awaits input. A window it cannot name is `WindowRole.UNKNOWN`, with what it shows and its controls, and a screen
holding one awaits `Awaiting.UNKNOWN`: nothing on it is pressed.

```python
c = p.census()
c.awaiting                                  # Awaiting.DIALOG, REPORT, CITY, UNIT, END_OF_TURN, VIEWING, IDLE, OTHERS, UNKNOWN ...
c.windows                                   # SeenWindow(depth, hwnd, role=WindowRole.DIALOG, evidence=Evidence.GRAPHICS,
                                            #            section='PRODUCTION', awaits_input=True, lines, controls ...)
c.unit                                      # our unit up for orders, where awaiting is UNIT
c.phantom_dialog                            # a dialog record whose buttons sit in no dialog: no question stands
c.describe()                                # "dialog: dialog PRODUCTION 'What shall we build in Madrid?', advice ..."
```

**The stall guard.** `p.turn.attention()` watches its own readings in our move. When nothing has moved for
`STALL_SECONDS` (10 s) of readings - the game's count of changes, the dialogs' count, the turn, whose move, the unit
up and its steps, the reading itself - it takes the census and logs it (`INFO`, topic `CENSUS`, every window with its
role and evidence). Where the census names what awaits input and the quick reading said otherwise, its word is taken
once in the stall (`WARNING`, "the census overrules the reading"). A window the census cannot name is read again once
the game rests; still unknown, everything about it is logged and a picture of the screen is asked for
(`census.ON_UNKNOWN`: the runner writes the ask into `heartbeat.json`, and the supervisor takes the picture,
`census-<time>.png` in the seat's data directory); a screen unknown for `LAST_RESORT_SECONDS` asks for the supervisor's
last resort (the rule "census unknown": the match again from its save for the host, a revive for a guest). The guard
never presses anything on a window it has not named. An observer turns it off (`p.turn.guard_stalls = False`): the
referee follows every seat through a `Player` of its own, and a seat's bot planning for ten seconds between two moves
is the game standing still there without being stuck.

### `p.decisions` – decisions (`decisions.py`)

```python
d = p.decisions.pending()                   # Decision | None
d.kind                                      # NOTICE, CHOICE, RESEARCH, PRODUCTION, TEXT, SETTINGS
d.topic, d.title, d.message                 # "RESEARCH", "What discovery shall our wise men pursue?", ...
d.options, d.default_option, d.buttons, d.settings, d.suggested_text
d.speaker                                   # the People whose emissary or leader asks ("Uncooperative Egyptian Emissary",
                                            # a human's request) - None if nobody's; w.power_of(d.speaker) is its power
d.from_emissary                             # the game's AI speaks (an emissary's title), not a human player
d.question, d.event, d.proposal             # the dialog typed (below); d.typed is the question or the event, never None
p.decisions.decide(d, option=q.choose(advance))         # option: a typed question's Answer - or text, prefix or index
p.decisions.decide(d, text="Nueva Madrid")              # text field (city name)
p.decisions.decide(d, settings={"Double Movement Rate of Ground Units": True}, button="OK")
```

**What lies over the dialog is closed before the answer.** A menu command given just as a question comes up is
taken inside the question's own loop, and its report opens over the question; clicks and keys meant for the question
then wait in the game's queue until the report goes. Every answer (`decide`, `p.answer`) therefore looks at the
window list the dialog was read from: when one of the game's windows is listed above the dialog, or a Windows file
box stands, the screen is read in full and `Screen.over_dialog()` - reports, pictures, the file box, the chat, and the
city window unless the question is about it (`CITYMODAL1`) - is closed the topmost first, the way a player closes
them, before the dialog is read again and answered. A dialog on top costs no request more. A window that opens over
the dialog after it was read (a command already in the question's loop) is looked for once the dialog has stood
0.5 s after its button was pressed, and closed, so that the click waiting behind it lands. Each window so closed is
a `WARNING` on the API stream, topic `OVER_DIALOG` (its kind, its heading, the dialog's section); a dialog still
standing 10 s after its button was pressed is a `WARNING` on topic `GUI`.

**Closed vocabularies are enums**, not text: `Unit.orders` (`UnitOrders.FORTIFIED`, `.is_working`), `government`
(`Government.MONARCHY`) in `Realm`, `Budget`, `Intelligence` and the intelligence report, `Attitude`, `Treaty`,
`CityTile.terrain` (`Terrain`), and the `GameSetup` choices (`WorldSize`, `Difficulty`, `Barbarians`, `Gender`,
`LandMass`, `LandForm`, `Climate`, `Temperature`, `Age`). Where the value is read from screen text and a scenario
may have renamed the word, the field is `... | None` instead of a guess. **Open vocabularies are the rulebook's
objects**: a unit type a `UnitType`, a building or wonder an `ImprovementType`, an advance an `Advance`, a people a
`People` (`p.rulebook`, below), a city a `Town`. A name the rulebook does not know leaves the dialog untyped (an
`UnknownEvent`, an `UnknownQuestion`): nothing is guessed. Only proper names stay text - a leader's, a player's net
name, a pact's - and the dialog's own words beside the typed reading, for what the API does not name.

`topic` is the dialog's section in the game's `GAME.TXT`. A bot rarely needs it: what the game tells is `d.event`,
what it asks is `d.question`, what an emissary demands or offers is `d.proposal` - the topic and the raw options
stay for what the API does not yet name. **A fact is one type whoever tells it**: a treaty changed is a
`TreatyChanged` whether the emissary, the diplomats, the spies, the newspaper or an ally said so, and the AI's
emissary asking for an audience is the same `AudienceRequest` as a human player's; `topic` keeps the dialog.

**Questions (`questions.py`).** What the game asks, typed, with the option that answers it each way (an `Answer` the
question minted: `q.confirm`, `q.choose(advance)`, `q.options[Delivery.TRADE]`), so that a bot needs neither the
section's name nor the English words; `UnknownQuestion` is the closed set's last member, with `first` and `cancel`.

```python
match d.question:
    case ChooseResearch(advances=offered) as q:    p.decisions.decide(d, option=q.choose(pick(offered)))
    case ConfirmAttack(people=p_, treaty=Treaty.PEACE, proceed=yes, cancel=no): ...  # an attack would break a peace
    case AudienceRequest(people=who, grant=g, refuse=r): ...      # an emissary (the AI's, or a human player) asks
    case ReplyToEmissary(replies=lines):           p.answer(lines[Reply.PEACE])
    case UnknownQuestion() as q:                   p.answer(q.first)             # the closed set's last member
```

- *Research and government:* `ChooseResearch` and `ChooseAdvanceTaken` (`advances`, `choose(advance)`; `NotOffered`
  for one not on offer), `OfferRevolution` (`government`, `begin`/`decline`), `ChooseGovernment` (`options` by
  `Government`).
- *A unit's move:* `ConfirmAttack` (`treaty` the one the attack breaks, None for contact only; `tribute` where we
  took theirs; `cancel` still costs the unit its move; `p.units.attack_answered(before, direction, answer)` gives the
  answer and reads the battle it lets happen, as `commit` reads one), `ContinueMoving`, `ExpelUnit` (a foreign unit our unit moves
  onto: `expel`, `attack`, `never_mind`), `TiredAttack` (less than a whole move left: `charge`/`rest`),
  `Disembark` (`stay`/`land`), `BribeOffer` (a foreign unit our agent met on the way: `forget`/`pay`),
  `AirliftAtRisk` (enemy fighters about), `ConfirmDisband`,
  `SettlerDisbandsCity` (a settler would empty its city of one: `delay`/`build`), `ChoosePillage` (`options` by
  `Improvement`).
- *A city:* `NameCity`, `CityNews`, `ChooseTradeGoods` (a caravan finished: `goods` on offer) and
  `ConfirmTradeGoods`, `CaravanArrives` (a caravan walked into a city: `options` by `Delivery`, absent where the city
  offers no such thing), `ChooseSpaceshipPart` (which kind a finished part becomes; `built` how many of each the ship
  has, `scarcest` completes a pair or a set, `best` of a module beyond whole sets keeps the chance of success), `FundsLow` (`go_on`, or `change_rate`).
- *An audience:* `AudienceRequest` (`grant`/`refuse`), `ReplyToEmissary` (our lines, by `Reply`), `FavourToAsk`
  (`options` by `Request`: exchange knowledge, share maps, declare war - the negotiation window's enum too),
  `EnemyToAttack` (`peoples`), `GiftToOffer` (`options` by `Exchange`: knowledge, money, units), `MoneyToOffer`
  (`amounts`), `GiftFromCity` (`cities` by `Town`), `Pretext` (another people's espionage caught: a war to declare,
  or an alliance to cancel).
- *The game:* `HighCouncil`, `KeepPlaying` (after the game's end: `stop`, or `keep` on without a score).

`BotBase` answers `ContinueMoving`, `HighCouncil`, `CityNews`, `NameCity`, `ChooseSpaceshipPart`, `BribeOffer`
(forget it), `TiredAttack` (charge) and `Disembark` (land) safely by itself.

**Proposals (`proposals.py`).** An emissary's demands and offers are typed as a `Proposal`, with the answer that says
yes and the one that says no: `Decision.proposal` when the counterpart approaches us, `Audience.proposal` during an
audience of ours.

```python
offer = talk.proposal                       # Proposal(kind=MERCENARY, we_pay=50, against=People(Carthaginians), accept=1, refuse=0)
offer.kind                                  # TRIBUTE_DEMAND, ADVANCE_DEMAND, ADVANCE_EXCHANGE, ADVANCE_SALE, TREATY, JOIN_WAR ...
offer.gives, offer.wants                    # the same as Terms: gold, advances, war_on - one valuation for the AI's
                                            #   proposals and a human's offers (Parley.offer, below)
talk = p.diplomacy.say(talk, talk.choices[offer.accept if worth_it else offer.refuse])
p.decisions.decide(d, option=d.proposal.refuse)         # the same when the proposal came as a question
talk.events                                 # what the counterpart said that has a typed form: TreatyChanged(ALLIANCE_SIGNED ...), GiftReceived
```

**Events (`events.py`).** Messages are templates in `GAME.TXT` – "Cordoba builds Temple." is
`%STRING0 %STRING3 %STRING1.` – and the bot gets the filled-in values typed instead of parsing the sentence. Events
exist for some two hundred and fifty sections (`events.EVENT_TOPICS`); a notice the API does not name is an `UnknownEvent`
with the dialog's words. The values are exactly what is in the dialog's text – nothing new is handed out – and the
dialog must still be answered with `decide()`.

```python
d.event                                     # CityBuilt(topic="BUILT", city=Town(Cordoba), item=ImprovementType(Temple))
match d.event:
    # cities
    case CityBuilt(city=c, item=i, people=None): ...   # ours (people set: another's wonder); auto=True: set to auto build
    case CityFounded(city=c) | FoodShortage(city=c) | GrowthNeeds(city=c) | CivilDisorder(city=c): ...
    case CityCaptured(city=c, captor=who, former_owner=f): ...   # f None: it was ours
    case GovernmentFell(people=None, city=c, scandal=s): ...     # ours: a democracy's city in revolt, or a scandal
    # treaties and war: one TreatyChanged whoever tells it
    case TreatyChanged(change=TreatyChange.WAR_DECLARED, people=a, other=None, by_arms=arms): ...   # on us; arms: a
                                                  #   sneak attack or a cease-fire broken (`broke`)
    case TreatyChanged(change=TreatyChange.PEACE_SIGNED, people=a, other=b, forced_by=who): ...   # b set: between
                                                  #   others; who: the senate's treaty in our name; `for_ally`,
                                                  #   `against`, `pact`: an ally called in, an alliance's target and name
    case Overruled(by=Authority.SENATE, treaty=None): ...   # our attack cancelled by the senate; treaty set: signed in our name
    # other peoples
    case AdvanceDiscovered(people=them, advance=a, source=s, theft=t): ...   # discovered, acquired from s, or stolen (from us: s None)
    case WonderProgress(people=them, wonder=w, stage=stage): ...   # STARTED ... NEARLY_COMPLETE, COMPLETED
    case GovernmentChanged(people=them, government=g): ...
    case CivilizationDestroyed(people=them) | SpaceshipArrived(people=them): ...
    case SpaceshipLaunched(people=them, arrival=year): ...
    # audiences
    case EmissaryGreeting(people=them, hostile=h): ...
    case AudienceEnded(people=them, why=Dismissal.BROKEN_OFF): ...
    case WithdrawalDemanded(people=them, city=c, threat=t): ...
    case ProposalDeclined(people=them, reason=r): ...
    # our units
    case UnitsLost(count=n): ...
    case UnitDisbanded(city=c, unit=k): ...
    case OutOfFuel(): ...
    case AirliftIntercepted(ours=True, by=who): ...
    case AirliftIntercepted(ours=False, city=c): ...
    # trade
    case TradeRouteEstablished(origin=a, destination=b, revenue=gold, people=None): ...   # people set: their caravan's route to us
    case CityDemands(city=c, goods=three): ...
    case CaravanHelpedWonder(shields_added=n): ...
    # the turn and the seat
    case OurTurn(units_lost=n): ...
    case ConnectionLost(player=who): ...
    case PlayerRetired(people=them, to_ai=ai): ...
    case GameSaved(): ...
    # the rules
    case RuleExplained(subject=RuleSubject.ZONES_OF_CONTROL): ...   # a "Civ Rules" note; `number`, `unit` where it has one
    case UnknownEvent(message=text): ...
```

The rest are named by their fact in `events.py`: `Celebration`/`CelebrationEnded`, `Famine`, `Pollution`,
`GlobalWarming`, `NuclearMeltdown`, `FoodCaravanArrived`, `HistoryWritten` (the historian's measure and the
list that follows in the notice, best first: `order`, `HistoryPlace(place, HistoryRank.GLORIOUS, people)`),
`GiftReceived`, `ResearchBlocked`,
`WonderExpired`, `GoldenAge`, `CivilWar`, `EmpireSplit`, `DiplomatExpelled`, `ParleyAnswered`, `ParleyPending`, `LeaderAppointed`, `OfferAccepted`,
`RetirementPlanned`, `AirliftDone`, `NuclearWeaponsUsed`, `UnitPromoted`, `GoldFound`, the village finds
(`MercenariesJoin` and the other `HutOutcome`s), `FightersScrambled`, `MissileAttack`, `NuclearAttackStopped`,
`NuclearBlast`, `UnitBribed`, `CityInvestigated`, `AdvanceStolen`, `ImprovementSabotaged`, `ProductionSabotaged`, `BarbariansSighted`, `EnemyLanded`, `Partisans`, `SenateConsented`,
`NobodyConnected`, `PlayerJoined`.

### `p.units` – units (`units.py`)

```python
active = p.units.active()                   # ActiveUnit(unit, orders, turn) | None; .moves_left as a Fraction, .fuel_left aloft
active.actions                              # what the Orders menu offers now: frozenset of UnitAction
active.can(UnitAction.FOUND_CITY)           # ... "Join City" where the unit stands in a city is JOIN_CITY
active.label_of(UnitAction.TRANSFORM)       # the menu's own words: "Transform to Hills"
active.terrain_changes                      # the terrains the Irrigate/Mine key's "Change to ..." lines make: frozenset of Terrain
p.units.plan(active).order(terrain_change(Terrain.FOREST))   # "Change to Forest", ordered by its whole label
plan = p.units.plan().move(Direction.N, Direction.NE).order(UnitAction.FORTIFY)
progress = p.units.commit(plan)             # Progress: .done / .stopped / .interrupted, .applied, .remaining
progress.why                                # stopped: a typed reason - StepRefused, NotTaken, HoldMissed, NoPath, NotOffered, Refused,
                                            #   NoAttack, NotActive, Cancelled
progress.by                                 # interrupted: the situation that came up (Asked/Told, its .decision); answer it,
                                            #   look again, plan from .remaining
progress.events                             # e.g. Battle(target, defender, attacker_survived, ...)
p.units.activate(w.units[3])                # pick another unit; PlanRejected with the reason where it cannot be reached
p.units.commit(p.units.plan().go_to(Position(18, 20)))     # Go To to a tile; go_to_city(cordoba) from the city list
p.units.drag_tally()                        # DragTally(drags, holds_missed, held_seconds): the drag gesture's record
p.units.commit(p.units.plan().airlift(rome.position, despite_fighters=True))   # between cities with an airport;
                                            #   the game's warning of enemy fighters is AirliftAtRisk
p.units.commit(p.units.plan().paradrop(Position(5, 59)))
p.units.commit(p.units.plan(active).order(UnitAction.DISBAND))   # "Really disband?" is answered yes: the order is the player's
```

`UnitAction` names the Orders menu's lines by what they do; the game rewrites some for the unit and its tile, and
each rewrite is an action of its own (`FOUND_CITY`/`JOIN_CITY`, `BUILD_ROAD`/`BUILD_RAILROAD`, `IRRIGATE`/
`BUILD_FARMLAND`). Where the Irrigate or Mine key changes the terrain rather than improves it, the line is
`CHANGE_TERRAIN` ("Change to Forest" on grassland and plains, "Change to Plains" on forest, LABELS.TXT's "Change to
%STRING0"); a swamp or jungle shows two of them, one per key, so such a line is ordered by its whole label,
`units.terrain_change(terrain)`, and `units.changed_to(label)` reads the terrain back. A line without a name - a
scenario's own orders - is still in `active.orders`, and `can()` and `order()` take its label. `GO_TO`, `PARADROP` and `AIRLIFT` need a target and have
plan steps of their own (`order()` refuses them). Orders the menu offers and the game refuses are left out of
`actions`, and a plan with a greyed order is rejected with the rule's words (`p.units.why_not(active, action)` asks
the rule without a plan). The game puts the next unit up a moment before it rebuilds the Orders menu, so `actions`
read at once can still be the last unit's: `p.units.rebuilt(active)` waits (up to 0.3 s) for the rebuilt menu and
reads the unit again - for an order the plan expected and the menu did not offer; `commit()` does so itself before it
reports `NotOffered`. Aircraft: `fuel_left` is the moves aloft; a strike's and a landing's rules are the game's,
and the plan says which refused it (`units.py`).

`p.units.plan()` without a unit raises `StaleSnapshot` when no unit awaits orders, as `commit()` does when another unit
has come up meanwhile: the game has moved on, read again. Pass the unit you were handed (`plan(active)`) to be sure the
plan is for it. A plan stops when something else needs attention – e.g. when a move triggers a question. Of two
cities with one name, `go_to_city` refuses the name (Go To's list is alphabetical and tells nothing) and `airlift`
picks the right row by the city's tile.

### `p.lobby` – before and after the game (`lobby.py`)

```python
from civ2bot.lobby import GameSetup
p.lobby.new_game(GameSetup(world_size=WorldSize.SMALL, difficulty=Difficulty.KING, competition=5,
                           tribe=People.named("Vikings"), leader_name="Botilda"))
# the world: any of these starts the game through "Customize World"
GameSetup(land_mass=LandMass.LARGE, land_form=LandForm.CONTINENTS, climate=Climate.WET,
          temperature=Temperature.TEMPERATE, age=Age.MIDDLE)
GameSetup(map_size=(40, 30))                # a custom world, x by y squares: each 20-250, x·y 1000-10000 (else ValueError)
GameSetup(premade_world="WORLD_S.MP", random_resources=False, random_starts=True)   # "Start on Premade World"
# the rules ("Customize Rules"): the features not named are set off, whatever the last game had
GameSetup(rules={Rule.BLOODLUST: True, Rule.FLAT_WORLD: True},   # no spaceships; SIMPLIFIED_COMBAT, NO_RESTART ...
          starting_year=-3200,              # an accelerated start, 3200 B.C.
          opponents=(zulus, vikings))       # the computer opponents wanted, People (each slot offers three peoples
                                            # of one colour; a slot offering none of them gets the game's choice)
GameSetup(custom_tribe=CustomTribe("Botulf", "Moomins", "Moomin",   # a tribe of our own: leader, name, adjective,
                                   titles={Government.DEMOCRACY: "Kingpin"}))  # the leader's titles (TITLE_GOVERNMENTS)
GameSetup(tribe=People.named("Vikings"), city_style=CityStyle.MEDIEVAL)   # a people by the word the list writes: before
                                            # a game the rules are not read yet, and the game's lists are all there is
p.view.game()                               # GameInfo: map_area, bloodlust, flat_world, simplified_combat, no_restart
p.world.survey().map.wraps                  # False on a flat world: distances, neighbours and routes stop at its sides
p.lobby.civilizations()                     # how many civilizations the game has (barbarians not counted)
score = p.lobby.retire()                    # FinalScore(lines, total, rating_percent); back in the main menu

# The game gives every civilization a start on land of its own, and a small or watery world may not have room for
# them all. new_game() then raises TooFewCivilizations(placed, asked) with the game running at its first notice:
# play it as it is, or start over for another world (tools/arena.py tries up to ten worlds):
try:
    p.lobby.new_game(GameSetup(map_size=(32, 32), competition=7))
except TooFewCivilizations as e:
    p.lobby.start_over(GameSetup(map_size=(32, 32), competition=7))    # may raise it again

# a scenario: its own rules, map, calendar and powers
scenario = p.lobby.begin_scenario(r"SCENARIO\ALEXANDR\Alexandr.scn", GameSetup(difficulty=Difficulty.KING),
                                  power=People.named("Persians"))
scenario.title, scenario.briefing, scenario.powers   # "Alexander the Great", what it says of itself, People (name and leader)

# network game (TCP/IP in the same network)
room = host.lobby.host_new_game(GameSetup(turn_timer=TurnTimer.MINUTE_1), net_name="host", game_name="botgame")
room = host.lobby.host_new_game(GameSetup(premade_world="WORLD_S.MP"))   # LAN's "Start on Premade World"
room = host.lobby.host_new_game(GameSetup(multiplayer_features={SIMULTANEOUS_MOVES: True}))   # the humans move at
                                            #   once - offered only where CIV.INI says Simultaneous=1 at the start
games = guest.lobby.find_games(net_name="guest")     # GameListing(name, details); .move_order as its details say
guest.lobby.join("botgame")
host.lobby.waiting_room().players ; host.lobby.start_game()
while not all(p.lobby.setup_step(GameSetup(tribe=t)) for p, t in ...): ...   # all players, until True

# a seat that has lost the game (its own game died and was started again, or the host's connection was lost) takes
# its people back in the game in progress - the AI has ruled it meanwhile, and the host plays on:
guest.lobby.rejoin("botgame", People.named("Babylonians"), net_name="guest")   # Joined(people) | NotJoined(why)
guest.lobby.in_game()                       # a game runs here (the map loaded, no game start question up)
guest.lobby.game_profile()                  # Game → Game Profile: GameProfile(lines, move_order) - MoveOrder.TURN_BASED,
                                            #   or SIMULTANEOUS: every seat's game then shows its own move at once
```

In a network game the seats come and go as events: `ConnectionLost(player="client1")` when another seat is lost
(its people goes to the AI at the turn's end), `ConnectionLost(player=None)` when this seat has lost the host (the
game drops to the main menu: `BotBase` then waits, without touching the menus, until it is joined to the game
again), `PlayerJoined(player)` when a seat comes back, `PlayerRetired(leader, people, to_ai)` when a human leaves on
purpose. The referee joins a lost seat to the match again by itself ([running matches](guides/running-matches.md)).

### `p.chat` – Chat with Kings (`chat.py`, network game)

```python
p.chat.send("Peace?")                       # to everyone; to=[romans] (People) directs the message
state = p.chat.read()                       # ChatState(sending_to, muted: by People, broadcast, anonymous, log); .received
p.chat.close()                              # End Chat – the bot loop sees Attention.CHAT when someone has written
p.chat.players()                            # (People, ...): the other players at the table - people or bots, not AI -
                                            #   the human peoples met; () before any is met and in single player.
                                            #   A seat retiring comes as the event PlayerRetired (RETIREAI / RETIREDIE)
```

### `p.rulebook` – the game rules (what the Civilopedia shows)

```python
rules = p.rulebook
rules.unit_type("Catapult")                 # UnitType | None: the figures, `requires`, `abilities`, `role`
settler.role is UnitRole.SETTLE             # the rules' role: ATTACK, DEFEND, SEA, AIR, TRANSPORT, SETTLE, DIPLOMACY, TRADE
Ability.PARADROPS in paratroopers.abilities # the rules' abilities as an enum: IGNORES_ZOC, CARRIES_AIR, ATTACKS_AIR ...
aircraft.fuel, fighter.attacks_air, missile.is_missile   # the rules a type's figures carry (UnitRules): moves aloft
                                            #   (moves x range; None on the ground), only fighters attack aircraft
                                            #   in flight, a missile is spent by its strike
rules.improvement_type("Temple")            # ImprovementType: cost, upkeep, requires, is_wonder, expires_with
monarchy = rules.advance_named("Monarchy")  # Advance | None: one object per advance, compared by identity
monarchy.requires                           # (Advance(Ceremonial Burial), Advance(Code of Laws)) - objects, not names
rules.enabled_by(monarchy)                  # Enables(units, improvements, government=Government.MONARCHY, obsoletes, ends)
rules.path_to(sanitation, known)            # the Advances remaining, the prerequisites first
rules.people_named("Egyptians")             # People(id, plural, adjective, leader, aggressive, expansionist, civilized: the
                                            #   rules' temperament, 1/0/-1), by any of the three words; `id` is
                                            #   its number in the leader table, which the powers are matched on;
                                            #   "Barbarians" is rulebook.BARBARIANS (id -2, no power), so a
                                            #   message naming them ("Barbarians capture Pompeii.") is typed too;
                                            #   None for a blank word or one two peoples in play bear (below)
rules.people_told("", "King Botulf")        # the people a row names by its word and its leader, told apart by
                                            #   the leader where the word does not tell (blank, two alike)
rules.aqueduct_size, rules.sewer_size       # RULES.TXT @COSMIC: the sizes a city exceeds only with an Aqueduct / a Sewer
rules.first_unhappy_size, rules.riot_factor # @COSMIC: the citizens born content at Chieftain, and the riot factor
                                            #   ("the maximum number of cities you can control before the size of
                                            #   your empire starts to cause unhappiness", the Cheat menu's help);
                                            #   the game's scaling of it by government and level is in no file a
                                            #   player reads and is not handed out
```

The rulebook's entities - `Advance`, `UnitType`, `ImprovementType`, `People` - refer to each other as objects:
a unit type's `requires` and `obsolete_with`, a wonder's `expires_with`, an advance's `requires` are `Advance`s.
Their `str()` is their name, for logs. Each carries its `key` - its place in the game's tables, which is what the
game ties its effects to, whatever a scenario calls it: `AdvanceKey`, `ImprovementKey`, `UnitKey`, each member with
the standard rules' name (`standard_name`). A bot that wants a particular thing names it by key, not by text:

```python
rules.unit_type_of(UnitKey.ENGINEERS)       # the UnitType at that place (what this game calls it)
rules.improvement_of(ImprovementKey.TEMPLE); rules.advance_of(AdvanceKey.MONARCHY)
u.kind.key is UnitKey.ENGINEERS             # which unit type a unit is; a city's build: city.building.key
```

The rest of the API hands out the same objects: a unit's `kind` and a sighted unit's are `UnitType`s, a city's
`building` and a build option's `item` are a `Buildable` (a `UnitType` or an `ImprovementType`), and the events and
questions that name a unit type, a building or a wonder carry the object. A bot picks a settler by its role, a
defender by its figures, a building by its cost - no name needed. Where a text is all there is (a dialog the API does
not type), `rules.buildable_named`, `unit_type`, `improvement_type`, `advance_named` and `people_named` look it up;
`People.named(word)` stands for a people before a game's rules are read.

**A people's name is no key.** A `People`'s names are the ones the game writes for it: the rules' own, or the
names its civilization was given in their place - a tribe a player named at the start, or a leader of their own.
Such a name may be blank (the game allows it: "King Botulf of the  (Icy, Peace)") or another people's. The API
therefore never identifies a people by its word where the game gives more: a power's `people` comes from the leader
table by the civilization's number, a Foreign Minister's row and an emissary's request are told apart by the leader
they name, a bribe's owner by the colour of the unit on its tile, a report's city by its owner. Where only the word is
there, `rules.people_named` gives the people in play that bears it, and None for a blank word or one two peoples in
play bear; `rules.people_told(word, leader)` tells them apart by the leader where the word does not (a blank word
means the people whose name is blank), and `rules.people_shown` gives an unknown `People` (id -1, no power's) where
nothing tells - never another people. `rules.in_play` holds the ids of the peoples the game's civilizations play.
A list of peoples shows a blank-named one as a row with a greyed round button and no word: the dialog's `options`
hold it as `""`, and the game does not let it be picked. A single-player game loaded from a save names the
computer's peoples by the rules again (a tribe named blank and handed to the computer is the rules' people after
the load); the API reads whatever the game holds at the moment.

**What the Civilopedia and the manual say (`civilopedia.py`).** The rulebook is read from the game; the terrain table
and the rules of combat are the standard rules' as the Civilopedia (Terrain) and the manual give them - the knowledge a
human brings to the game. The game never shows the odds of a battle, so a bot estimates them from the same numbers:

```python
from civ2bot import civilopedia
civilopedia.tile_yield(Terrain.GRASSLAND, river=True, improvements=tile.improvements)   # Yield(food, shields, trade)
civilopedia.despotism(y)                    # despotism's -1 on any yield above two
civilopedia.fight(rules.unit_type_of(UnitKey.LEGION), rules.unit_type_of(UnitKey.PHALANX), Terrain.HILLS, fortified=True)   # 0.0-1.0
civilopedia.fight(bomber, musketeers, terrain, in_city=True, walls=True, coastal=False, sam=True,
                  attacker_veteran=u.veteran, attacker_damage=u.damage, defender_damage=s.damage)
                                            # the city's defences count against what they stop (walls_stop,
                                            #   sam_stops, coastal_stops; a Howitzer ignores the walls), the
                                            #   defender's abilities against what they name ("double defense vs
                                            #   air", Pikemen's +50 % vs a mounted attacker: is_mounted, moves_now),
                                            #   and a ship against the shore fights at firepower 1 on both sides
a, d = civilopedia.strengths(attacker, defender, terrain, ...)   # the two Fighters fight() weighs
civilopedia.best_defender(civilopedia.strengths(attacker, d, terrain, ...) for d in tile)   # the one the game sends
civilopedia.fight_out(rng, a, d)            # one battle round by round: (won, attacker's hp, defender's hp)
civilopedia.whole_stack_dies(in_city, fortress)   # in the open a stack dies with its defender
civilopedia.use_combat_model(civilopedia.CombatModel(measured=True, level=2))   # the model every function above
                                            #   weighs by, for the process: the manual's (the default) or the combat
                                            #   lab's measured rules (the draw x8, walls/fortress in place of dug in,
                                            #   a river +0.5, SDI/AEGIS/scramble, the level's barbarians ...);
                                            #   combat_model_used(m) for a block; fight(..., sdi=, fortress=,
                                            #   great_wall=, attacker_side=, defender_side=) weigh there only
civilopedia.draw_chance(a, d), defender_rank(...), heal_share(domain, in_city, works)   # the measured rules
civilopedia.BASE_YIELD, IRRIGATION_BONUS, MINE_BONUS, MOVE_COST, TERRAIN_DEFENSE ...
civilopedia.IRRIGATION_TURNS, MINE_TURNS, road_turns(t), railroad_turns(t)   # settler-turns of each work
civilopedia.GOVERNMENT_RULES[g]            # GovernmentRules: tile penalty/bonus, settler food, free units, science
                                            #   share and cap, martial_law, war_weariness, senate, rapture_growth, tithes
civilopedia.tithes(temple, colosseum, cathedral, ...)   # Fundamentalism's gold for a city's calming works
civilopedia.in_disorder(happy, unhappy, angry), celebrates(size, ...)   # also Moods.in_disorder; LUXURIES_PER_STEP
# one step as the rules count it (kit.route uses them; a bot's own route search builds on them too):
civilopedia.step_cost(w.map, a, b, cities, alpine=False)   # moves: 0 on rails, 1/3 on roads (a city is both), else terrain
civilopedia.heeds_zones(kind), zone_owners(w.map, units, known_cities, binds=lambda owner: ...)   # tile → casting powers
civilopedia.zone_step_allowed(a, b, zones, cities, held)   # no step zone to zone, but into/out of a city, onto our unit
civilopedia.sailable(w.map, p, own_cities, unknown_is_water=)   # water or a port of ours
civilopedia.near_land(p, beside_land(w.map), own_cities)   # where a Trireme may end its turn
civilopedia.round_trip(aircraft, fuel, outbound, back), air_reach(aircraft)   # a strike and the way home within the fuel
civilopedia.air_bases(world, occupied), carriers_with_room(world)   # where our aircraft land: cities, airbases, carriers
civilopedia.SDI_RADIUS, PARADROP_REACH, CITY_NEXT_TO_CITY   # an SDI's cover, a drop's reach, the spacing of cities
civilopedia.truce_left(signed_turn, turn)  # a cease-fire's turns left before it expires into war (CEASE_FIRE_TURNS)
production.estimated_price(remaining, stored, wonder=, unit=)   # what Buy will ask, for planning (price() reads it)
```

A scenario with other terrain rules makes these values less accurate, not wrong in kind.

### Bot packages and running

A bot to be shared is packaged as a directory with `bot.toml` and run in a sandbox with `tools/arena.py` – see
[The bot package format](reference/bot-package.md) and [Your first bot](getting-started/first-bot.md). The class is created as
`Class(player, name)` and run with `play(until_turn)`.

### Save and load

`p.save_game("name.sav")` and `p.load_game("name.sav")` go through the game's own menus and the Windows file dialog;
the files live in the game directory in the container (`Match.save()` fetches them out, `Match.load()` puts a fixture
there and loads it). A seat can be held by a password: `p.set_password("word")` sets it and
`p.load_game("name.sav", password="word")` answers the question where the game asks it. The game shows what is typed
- its own field masks nothing.

### The game's own settings

```python
p.options("Game Options")                   # {"Sound Effects": True, "Instant Advice": False, ...} as the dialog stands
p.set_options("Graphic Options", {"Animated Heralds": False})     # ticks, presses OK and reads back
```

The same works for *City Report Options* and, in a network game, *Multiplayer Options* - where the rule changes live
(double production of each terrain type, double movement rate of ground units). A label the dialog does not carry is
refused rather than quietly ignored.

### `p.advisors` – the advisors' lists (`advisors.py`)

```python
p.advisors.city_status()                    # CityStatus (city: Town; the city's figures and build)
p.advisors.defense()                        # UnitTypeStatus (kind: UnitType; active, in_production)
p.advisors.trade()                          # TradeReport (cities, maintenance, totals)
p.advisors.supply_and_demand(Good.CLOTH)    # CommodityTrader(city: Town, people, size, supplies) – known cities that trade in the good
p.advisors.trade_goods()                    # (Good.HIDES, Good.WOOL, Good.BEADS, ...) – a scenario's own as CustomGood(name)
p.advisors.demographics()                   # Demographic(Measure.LITERACY, 32.0, 2, Romans, 40.0) – "Literacy:  32%  2nd  (Romans: 40%)";
                                            # the best other people only with an embassy (else None)
p.advisors.top_cities()                     # TopCity(rank, city: Town, people, size)
p.advisors.wonders()                        # Wonder(wonder: ImprovementType, city: Town, people)
p.advisors.civilization_score()             # CivilizationScore(parts: ScorePart(ScoreItem.CITIZENS, 181) ..., wonders, total)
p.advisors.page("Top 5 Cities")             # AdvisorPage(title, lines): any report in REPORTS, as it stands on the screen
```

Every call opens the advisor, pages through the whole list and closes (a good second per page). A question of the
game's that comes up instead of the report is not the report's to answer: whatever opened over it is closed and
`QuestionPending` raised (answer it and read again, `BotBase.after_pending`); only a plain notice ("The space race
has not yet begun!") is acknowledged and returned as the page.

Some units act by **arriving** rather than by an order, and the game then raises a menu of what applies there and
then. `p.units.enter(unit, tile)` walks one step and hands back that menu; `p.units.deliver(caravan, city, ...)` is
the caravan's use of it:

```python
from civ2bot.questions import Delivery
p.units.deliver(caravan, city.position, Delivery.WONDER)   # Delivered(route=False, said="50 shields added to project ...")
p.units.deliver(caravan, city.position, Delivery.TRADE)    # PlanRejected where the city does not offer it
```

### `p.espionage` – diplomats and spies (`espionage.py`)

```python
from civ2bot.espionage import Mission, UnitMission

p.espionage.offered(agent, city.position)   # what the game offers this agent here: Mission/UnitMission, and no more
p.espionage.investigate(agent, position)    # CityIntelligence(city: Town, turn, buildings, totals, commerce, lines,
                                            #                  happy, unhappy) - .margin: happy less unhappy
p.espionage.send(agent, position, Mission.SABOTAGE)          # MissionResult(outcome, agent_survived, caused_war)
p.espionage.send(spy, position, Mission.STEAL, want=rules.advance_of(AdvanceKey.BANKING))   # what to take, by object
price = p.espionage.price_of(agent, position, Mission.INCITE)   # Price (city | unit and owner, gold, agent) – nothing spent
price.mission, price.affordable             # INCITE or BRIBE; False: a price the treasury cannot pay (OK alone)
price.choices, price.offers(Payment.SUBVERT)   # PriceChoice(payment, line): DECLINE, INCITE, INCITE_WITH_INCIDENT, SUBVERT, PAY
p.espionage.accept(price, Payment.SUBVERT)  # pays that way (default: the first that acts); or p.espionage.decline()
p.espionage.send(agent, unit.position, UnitMission.BRIBE)   # a lone unit in the open: bought, it is ours (a diplomat is
                                                            # shown the price with no menu: offered() is BRIBE alone)
p.espionage.send(agent, position, Mission.INCITE, at_most=800)   # refused above the limit, and nothing is paid
p.espionage.send(spy, position, Mission.NUKE)               # "Plant Nuclear Device" (the Manhattan Project built):
                                            # the outcome is the news, NuclearBlast; caught, every nation declares war
```

An agent acts by walking into its target, and the game then offers what applies *here and now*: a diplomat gets four
of the seven city missions, a spy all of them, and a capital cannot be incited at any price. `offered()` is
therefore the only honest account of what is possible - and it costs the agent's move, exactly as walking up to the
city and thinking better of it does for a player. A mission that ended before it was carried out says why in
`MissionResult.why`: `NotOfferedHere` and `WantNotHere` carry what was offered instead (`offered`), `NotAffordable`
and `PriceAboveLimit` the price.

`investigate()` is the one mission that brings something back: the foreign city's own screen, its buildings among
them, which is the only way to see what a city holds beyond the walls the map draws, and its citizens row: `happy`
and `unhappy` count the faces drawn (`margin`, happy less unhappy, says how near disorder the city stood - it riots
below nought). It is a **report**, true of the
turn it was taken - buildings do not walk away, so it stays a strong indication for a long time; the garrison does
not. `MissionResult.outcome` is the game's own report, because that is what a player has to go on;
`MissionResult.reports` names the reports shown (`Section.SABOTAGEONE`, `Section.NAILED` ...), in order, so a bot
tells them apart without matching their words (`destroyed`: the sabotage destroyed a building; `foiled`: an agent
inside foiled the theft - `Section.CURSES` - and the thief, kept beside the city with its move spent, may try again
the next turn).

### `p.science` – the science advisor (`science.py`)

```python
p.science.report()                          # ScienceReport(researching: Advance, turns_per_discovery, advances, turn)
p.science.goals()                           # the Advances that can be set as a goal
p.science.set_goal(rules.advance_of(AdvanceKey.SANITATION))   # GoalAdvice(goal, research_next=(Medicine, The Wheel), message)
p.realm.start_revolution()                  # irreversible; the game later asks ChooseGovernment
```

The choice of the next advance is a question from the game (`ChooseResearch`); the advice from `set_goal()` says what
is worth choosing there.

### `p.space` – the space race (`space.py`)

```python
p.space.ships()                             # (People, ...): whose spaceships are begun; () before the race
p.space.own()                               # Spaceship | None: our own ship's report
p.space.launch()                            # 276 (a Year): our ship sent, and its estimated arrival; rejected where the
                                            #   report offers no Launch (the ship cannot fly yet)
p.space.inspect(spanish)                    # Spaceship: the report's figures; parts_by_kind by SpaceshipPart, flight_years, success
# the physics behind the report, for planning a ship before it is built:
space.ship_mass(structurals, components, modules); space.flight_years(mass, pairs); space.success_chance(h, s, p)
space.PART_COST, PART_MASS, THRUST, FRAME_STRUCTURALS[sets][pairs - 1]   # the structurals a frame needs
```

Each call opens the report (World → Spaceships) and closes it again. Spaceship parts are built like any other build
(`SS Structural`, `SS Component`, `SS Module`); the game offers them once anyone has the Apollo Program, from the A.D.
years on, in every city (a Factory is not needed). The game shows our report by itself at the start of a turn after
a part is finished; `p.turn.close_window()` closes it, and never launches.

### `p.diplomacy` – foreign affairs (`diplomacy.py`)

```python
affairs = p.diplomacy.foreign_minister()    # ForeignAffairs(power: PowerRank, reputation: Reputation, relations)
japanese = power.people                     # a People: from the world's powers, an event, a relation
japan = affairs.relation(japanese)          # Relation: attitude, treaty (None for a scenario's own word), embassy, gold, civ
report = p.diplomacy.intelligence(japanese)  # IntelligenceReport – needs an embassy: government, capital: Town,
                                            #   researching, advances, foreign_relations
talk = p.diplomacy.request_audience(japanese)  # Audience(people, mood, heard, prompt, choices, topic)
talk = p.diplomacy.say(talk, Reply.PROPOSAL)  # our turn to speak: a Reply (talk.question), or a line's text
talk = p.diplomacy.end(talk)                # "Consider this discussion complete."
p.diplomacy.current()                       # ongoing conversation, also when the counterpart approached us
# every step of a conversation is a typed question (talk.question) or the counterpart's proposal (talk.proposal):
#   ReplyToEmissary (our lines, by Reply) → FavourToAsk (Request: exchange knowledge, declare war, share maps)
#     → EnemyToAttack (whom, by people; the answer is a MERCENARY proposal or a refusal)
#   → GiftToOffer (Exchange: knowledge, money, units) → MoneyToOffer (the sums) | an ADVANCE_REQUEST proposal
#     | GiftFromCity (the city a unit comes from) → the city's units ("Spanish Phalanx (Madrid)")
q = talk.question
talk = p.diplomacy.say(talk, talk.choices[q.options[Exchange.UNITS]])
```

A conversation cannot be undone or planned in advance: the counterpart can tire at any time (`talk.is_over`).

Against a **human** player (network game) the negotiation is its own window:

```python
talk = p.diplomacy.request_parley(aztecs)               # a People; None if the counterpart answers "Go away"
talk = p.diplomacy.parley_choose(talk, ParleyAction.OFFER_TREATY)  # mark a choice: ParleyAction, Treaty, Exchange,
                                                        # MapScope, Request (or the window's own word)
talk = p.diplomacy.parley_press(talk, ParleyButton.CONTINUE)   # TRANSMIT, ACCEPT, DECLINE, COUNTER, END ...
talk.buttons, talk.picked_action, talk.treaties         # the buttons that take a click; ParleyAction marked; Treaty → its word
talk.greyed                                             # buttons drawn greyed out: Accept Offer on an offer asking what we lack
talk.offer                                              # the offer in the box, typed: Offer(kind, treaty, gives, wants, text)
talk = p.diplomacy.parley_amount(talk, 25)              # the amount field, e.g. after Offer Gift → Offer Money
talk.columns                                            # the round buttons as they stand: Column(heading, options, selected)
talk.columns[0].role, .choices, .picked                 # typed: ColumnRole.GIFT, (Exchange.KNOWLEDGE, ...), the marked one
talk.lists                                              # PickList(heading, rows, picked): advances, units, cities, enemies
talk.lists[0].kind, .items, .picked_items               # typed: PickKind.ADVANCES, (Advance, ...) - every row, a long list
                                                        # scrolled through a page at a time as a player reads it
talk = p.diplomacy.parley_pick(talk, republic)          # tick a row by what it names (picked=False unticks); read back
talk = p.diplomacy.parley_barter(talk, Terms(advances=(astronomy,)), Terms(gold=50))   # a barter built to Transmit:
                                                        # each side advances, gold or one MapScope
talk = p.diplomacy.parley_map_exchange(talk, MapScope.TERRAIN)  # "Let us exchange terrain maps.", built to Transmit
p.diplomacy.parley_press(talk, ParleyButton.TRANSMIT)   # ... sent
talk.waiting, talk.offers(Exchange.MONEY)               # the other side's move; a choice on the page
talk = p.diplomacy.parley_say(talk, "A gift for you.")  # the written conversation beside the bidding; talk.log is both sides'
p.diplomacy.parley()                                    # ongoing negotiation (Attention.PARLEY), with the offer in .message
```

The one who is approached first gets an `AudienceRequest`. `Barter` writes the same words in both its columns, so a
choice there is named by its column as well: `parley_choose(talk, "Money", column=0)` offers money, `column=1` asks
for it. `parley_barter` and `parley_map_exchange` build a whole offer from the first page ("Pick an Action:"; from the
page the floor came back on, Never Mind leads there first) and leave it for the caller to read and transmit. Barter's
lists are the game's: what we offer is every advance we know; what we ask for, with no embassy, every advance we lack
- the counterpart's Accept Offer stays greyed where they lack what is asked. An accepted offer passes the floor to the
side that accepted it. The offer texts, as `talk.offer` reads them: "We will give you the following knowledge:" /
"But only if you give us the following knowledge:" (`TRADE`, advances each way), "... in exchange for the following
funds: 30 Gold" (gold), "... the following information: Maps of our terrain." (maps, `MapScope`), and the proposal
"Let us exchange terrain and city maps." (`MAPS`: the same map in `gives` and `wants`). In a network game the Foreign Minister also carries our own attitude towards a power:

```python
p.diplomacy.attitude_towards(aztecs)                    # Attitude.NEUTRAL – what Set Attitude shows
p.diplomacy.set_attitude(aztecs, Attitude.ICY)          # ... and sets it, read back
```

### `p.cities` – citizens and land (`city.py`)

`p.cities.rename(city, new_name)` and `p.cities.recall(unit)` (call home a supported unit) go through the city screen's
button and icon respectively. `p.cities.improvements(city)` gives the whole City Improvements list as
`ImprovementType`s. In general: dialog lists always come complete, but text in windows (city screen, advisors) is
only what is scrolled into view – use `scroll()` and read again.

```python
from civ2bot.city import Specialist, TileOffset

city = p.cities.inspect(madrid)             # CityDetail (madrid: a CityRef)
                                            # size, tiles (21 of them), citizens, totals, commerce, happiness
city.commerce                               # Commerce(supplies, demands, routes) – None unless the Info panel is up
city.commerce.demands[0].good               # Good.GOLD (world.Good; a scenario's own good is a CustomGood) – `.name` is the game's word
p.cities.commerce("Madrid")                 # ... the same, asking for that panel rather than hoping for it
city.commerce.wants(Good.GOLD)              # does the city demand the good right now? (goods in parentheses do not count)
city.happiness.final                        # Moods(happy, content, unhappy, angry) – what the Citizens row shows
city.happiness.after(Step.IMPROVEMENTS)     # ... and after each step of the reckoning (the Happy panel's rows)
city.happiness.settled(Step.MARTIAL_LAW)    # unhappy citizens that step turns content; cheered(): content turned happy
city.worked_tiles, city.free_tiles, city.specialists, city.arrangement
city.stale_tiles                            # worked tiles a foreign unit stands on (network games; see below)
plan = city.plan().move(TileOffset(1, 1), TileOffset(2, 2)).assign(0, Specialist.SCIENTIST)
plan.problems                               # () or e.g. "no idle citizen ..."
p.cities.evaluate(plan).delta               # {'food_surplus': -1, 'trade': +1, ...} – the city is put back
p.cities.commit(plan)                       # atomic
p.cities.attempt(plan, keep_if)             # carried out, judged by keep_if(outcome), kept or put back
p.cities.survey("Madrid")                   # {TileOffset: TileYield(food, shields, trade)} – measured by trying
p.cities.auto_arrange("Madrid")             # the game's own arrangement
```

The yield of a tile nobody is working is never shown in the GUI; `survey()` finds it out the only way
the game offers. That a free tile is occupied by a neighbouring city or an enemy is only discovered on attempt
(`Outcome.why`: `TileTaken` and the other `CityStop`s), unless the map draws on it a unit that bars it
(`CityTile.barred`: on land, a unit that can attack, of a people we are not allied with).
In a network game a city may keep a worker on a tile another player's unit has stepped onto (`city.stale_tiles`):
released, the game will not let the citizen back, so `evaluate` and `attempt` do not release it (`why`
`StaleWorker`, nothing clicked) and `commit` releases it for good. A tile a foreign unit steps onto while a plan
is tried is left to an entertainer by the undo (`Outcome.evicted`). The game's own pass through our cities at
the start of our move rearranges a city as it sees fit; an undo that meets such an arrangement stops with `why`
`ChangedByGame` (where the undo stopped, and the plan's own stop) and the city stands as the game left it, to be
read again. City plans are best made once the game has given us our move and gone through our cities
(`BotBase.await_turn_begun`).
Use `totals.food_surplus`, not `totals.food` (the game does not redraw that line in an open window).

`happiness` is the Happy panel in numbers: the citizens' moods after the base contentment, the luxuries, the city's
improvements, the martial law and the wonders (`Step`). It says not only how a city stands but why, and therefore what
would change it - whether a temple is wanted or a step of luxury, and what the city loses when its garrison marches
out. It is `None` where the game holds no reckoning for the city, which is anywhere but the open city window of one of
our own cities.

### `p.production` – the build (`production.py`)

```python
prod = p.production.inspect("Madrid")       # Production(city: Town, position, building: Buildable, shields_stored, options)
library = rules.improvement_of(ImprovementKey.LIBRARY)
prod.option(library).turns                  # BuildOption(item, turns, detail, ended): the game's estimate; `ended`:
                                            #   a wonder the list marks with a star, its effect ended by somebody's advance
p.production.price("Madrid")                # PurchaseOffer(item, cost, treasury) – asks without buying
p.production.commit(p.production.plan("Madrid").change(library).buy(at_most=150))   # → Progress; why: PriceAboveLimit ...
p.production.sale_offer(city, building)     # what a building yields, without selling; sell(city, building, at_least=...)
```

The city window's Change, Buy and Rename are not pressed while a notice of the game's stands: the press would be
taken inside the notice's own loop, its dialog opening over the notice. `QuestionPending` is raised instead - answer
the notice and try again. A notice that comes up just as the press is made still lets the list open over it; the
answer to the notice closes the list (OK, the build kept) before it presses its button.

### `p.realm` – the realm (`realm.py`)

```python
p.realm.inspect()                           # Realm(gold, government, rates, advances, researching: Advance | None)
plan = p.realm.plan()                       # reads the tax window: plan.budget = Budget (the rates, income, cost, net)
out = p.realm.evaluate(plan.set(60, 20, 20))   # Outcome[Budget]; the rates are put back
p.realm.evaluate_each(plan, (Rates(60, 20, 20), Rates(50, 30, 20)))   # several options in one open window, None where refused
p.realm.commit(plan.set(40, 40, 20))
```

## The generic layer: `Player`

The domains are built on this layer. Use it for things that still lack a domain class.

| | |
|---|---|
| `windows()` / `window(kind)` | all game windows as `GameWindow` (`map`, `status`, `world`, `city`, `chat`, `parley`, `dialog`, `other`). The listing itself is cheap – a window's kind is recognised by its shape, without reading a letter. `title`, `texts` (all text with position), `lines()` (line by line) and `controls` (buttons with label, sliders) are read from the game the first time they are touched: that is the expensive step |
| `tax_window()`, `rates()`, `set_rates(taxes, science, luxuries)` | the tax window if it is open (always kind `other`, a report closed with OK - never a question, whatever the dialog read says); its rates read; the sliders dragged and OK pressed (`p.realm` is the domain for this) |
| `click_control(w, label)`, `click_in(w, x, y)`, `scrollbar(c)`, `scroll(c, position)` | control any window; the coordinates are the same as in `texts` |
| `actions()`, `can(label)`, `do(label)` | the menu bar as it looks right now (non-greyed choices). The Cheat and Editor menus are not exposed |
| `dialog()`, `answer(option=, button=, text=, checkboxes=)` | dialogs in raw form (what `Decision` is built on). A dialog read while the game sets it up or tears it down - buttons that are no windows, text that is no text - is not returned |
| `move(dir)`, `click_tile(x, y)`, `center_on(x, y)` | numpad move; click on a map tile; bring a tile into view (a click on the World window, then on the map where that leaves it short) |
| `zoom_to(tile_w, x, y)`, `calm_tile_width(where, tile_w)`, `world_panel()` | Zoom In/Out pressed as often as take the map to tiles `tile_w` px wide (8-128, 8 a step); that scale, or the next one out at which the game does not keep centring the view; what the World window draws and where (`WorldPanel.point(x, y, ...)`) |
| `view` | `PlayerView`: the player's filtered view of the game's state |

A window with no domain of its own is read as text – the same way `p.advisors` reads the reports it has no shape for:

```python
p.do("Trade Advisor")
w = p.window("other")
w.lines()            # ['TRADE ADVISOR', 'Kingdom of the Spanish', ..., 'Madrid  4  3  7 Granary (Cost: 7 )', ...]
p.click_control(w, "Close")
```

## Helpers: `civ2bot.kit`

What a bot needs beyond what the player sees *now*, the same whatever it plays for, kept apart from the API because each
holds a modelling choice a bot may want to make differently. Pure, and working only on what the player has seen:

```python
from civ2bot import kit
memory = kit.remember_sightings(memory, w, moves=lambda kind: kind.moves)
                                            # foreign units remembered after the fog hides them (Sighting, seen_turn)
model = kit.TerrainModel.learn(w.map)       # the unexplored: model.p_land(pos), model.terrain_given_land(y),
model.expected(pos, value)                  #   value(terrain, river) averaged over what the tile may be
kit.route(w.map, start, goal, passable)     # the shortest way over tiles `passable` allows, to a tile `goal` accepts
kit.route(w.map, u.position, lambda q: q == target, unit=u, world=w)
                                            # a unit's way as the game's Go To takes it, by the rules of one step
```

`kit.route` with a `unit` is the basic way to get units moving: the fewest moves by `civilopedia.step_cost`
(railroads, roads, the terrain), no step from one zone of control to another (`zone_owners` of every power not
allied, `zone_step_allowed`), a ship on known water or into a port of ours and a Trireme from coast to coast
(`near_land`), never onto a tile a foreign unit or city holds unless it is the goal. It knows no risk and no
preference. Where it differs from the game's Go To: an unknown tile is never on the way, a Trireme keeps beside land
at every step (the game lets it cross open water within a turn and risks it only where its turn ends), and an
aircraft's way is a straight count of moves with its fuel left to the caller.

## Writing a bot: `BotBase`

`civ2bot.botkit.BotBase` is the frame of a bot. It runs the loop above, reads again when the game changed under the
bot's feet (`Civ2Error`), logs other errors and goes on (twenty in a row end the bot), keeps the bot's attributes in the
seat's memory at the start and end of every turn and recalls them when `play()` starts, and stops when the game is over.
A bot fills in what it wants to decide:

| Method | Called when | Default |
|---|---|---|
| `on_turn_start()` | the game first waits for us in a new turn | nothing |
| `on_unit(active)` | a unit waits for orders | Fortify, Sleep or Skip Turn; a unit held up past its rest climbs the ladder (`unit_held_up`) |
| `on_city_screen()` | the city window is open | close it |
| `on_decision(d)` | the game asks something | the safe answers, then the game's default |
| `on_parley(talk)` | a human player's negotiation window is open | End Negotiations |
| `on_chat()` | the chat window is open | log the last line, close it |
| `on_end_of_turn()` | every unit has moved (the turn is ended after it) | nothing |
| `on_cities_lost(at)` | cities of ours held at our last turn are gone (taken, or razed: a city of one is destroyed when taken, and no notice names it) | log them |
| `on_game_over(score)` | the game has run its course | log the score |

The safe answers are what every bot needs to know about the game's questions, each a method of its own that a bot can
override: `answer_long_move` ("Continue moving unit?" - yes a few times, then the journey is called off: a unit already
where it was sent asks again for ever), `answer_city_news` (Continue, not Zoom to City: the city window would hold the
turn up), `answer_council` (No thanks: the High Council's screen covers the map), `answer_spaceship_part` (the
scarcest kind; a module beyond whole sets keeps the chance of success), `answer_city_name` (a new name when another city of ours has the suggested one),
`answer_unasked_bribe`, `answer_tired_attack`, `answer_landfall`, and `answer_city_window_in_the_way` (Close City
Window, where the game will not go on with the city window open). At the start of
each turn a city window left open is closed, pending questions are answered (`answer_pending()`) and cities that share
a name are renamed; before the turn is ended a city window left open is closed. In a network game the turn begins
before the game gives us our move ("It is our turn to move"): `await_our_move()`, called before the turn's first order
to a unit, waits while no unit of ours is up and the status panel shows no "End of Turn (Press ENTER)" - what the
player sees before the move is given (at most `OUR_MOVE_WAIT`). After the word (OURTURNTOMOVE, or CASUALTY / CASUALTIES
with a casualty report - the `OurTurn` event; a hosted game with one human seat shows it too) the game goes through our
cities, a report at a time, and a unit can read as up between two reports: the turn's start (`await_city_pass()`)
waits until a unit stays up, or the End of Turn prompt shows, for `CITY_PASS_QUIET` with no new report, the reports
answered as they come (at most `CITY_PASS_WAIT`). Where that wait ran out, `waiting_for_move()` reads the turn as
before the move. `await_turn_begun()` waits for both before a turn's first city plan: the game's pass rearranges a
city under a plan half done, and a city window open while the word is due holds the game's start of the turn back.

**The unit loop.** The game brings a unit up again and again where an order does not hold (Sleep on a ship's deck, a
unit with no moves left, End Player Turn unheard). `BotBase` keeps that bounded, in pieces a bot's own `on_unit` can
use: `count_ask(unit)` counts the asks this turn (`asks_counted`: only on a tile it was asked on already - a unit on
the rails is getting on), `ask_limit(kind)` is how many before it is put to rest (more on land, a step a road move,
and aloft), `rest_orders(sea, aboard, in_city)` and `rest_choice(rest, offered, again)` the rest to order (Skip Turn
first at sea and on a deck, the next one each time it does not hold), and `held_up_rung(active, asks, limit)` /
`climb_held_up(active, held)` the ladder for a unit still up STUCK_AFTER asks after its rest: End Player Turn for
HELD_UP_END_TURNS rounds, then the unstick steps, each rung given HELD_UP_PACE seconds - at once End Player Turn for a
unit with no moves left asked again (`spent_hold`), and never more in a network game, where such a unit waits for the
other players (`network_wait_rung`). `held_up_rung` only reads, so a bot can say why before `climb_held_up` acts; the
asks are forgotten at each turn's start (`forget_unit_asks`). `unit_held_up(active)` does all of it in one call.

`activate_answering(unit, turn)` activates a unit with a question the game raised meanwhile answered first, and a
parley's notices (PARLEYBUSY one after another) waited out (`wait_out_parley`: up to PARLEY_STORM_WAIT seconds a turn;
`parley_waited_out(ParleyWait)` hears what was met). Where a unit of ours steps next to a human player's
unit, the game asks that player for an audience by itself and calls the unit's Go To off: `ParleyPending(people)`
("Awaiting Opponent's Response...", PARLEYWAITING) stands until they answer. `answer_parley_pending` withdraws it at
once (its Cancel named) where `withdraw_audience(people)` says so - the kit's default lets it stand, the Strategist
withdraws it from a people it would not talk with. `go_to_target(active, target, turn, by_list=)` asks the game's Go
To - by the Go To list first for a city of ours - and says what became of it (`GoToOutcome`: `GoToEnd.TAKEN`,
`INTERRUPTED` - a question answered on the way, the unit comes up again -, `MISSED` - the drag's gesture failed, not
the target -, `NO_PATH`, `REFUSED`); every drag goes into the seat's tally, and `drag_failing(turn)` says when nearly
all have been refused lately (one a turn then tells whether they take again).

The example bots are built on it:

- `bots/template` - the skeleton to copy ([Your first bot](getting-started/first-bot.md)).
- `civ2bot/bots/simple.py` (`SimpleBot`) - the smallest bot that plays complete turns: founds cities, fortifies
  units, measures a new city's land and moves a worker. It is an example, not a base: inherit from `BotBase`.
- `civ2bot/bots/expansion.py` (`ExpansionBot`) - SimpleBot grown: city sites by Go To, builds, exploration.
- `python/strategist/` (`StrategistBot`, the package `strategist`) - [plans a whole game](explanation/strategist.md).

## Limitations

See [ROADMAP.md](ROADMAP.md) for the whole picture. The two a bot author must know:

- Memory reads are made without sync against the game's thread: a snapshot taken in the middle of an AI turn can be
  inconsistent. Read when `Attention` says the game is waiting for you. The window listing is the exception – it
  returns once the game's thread has handled the clicks and keys sent before it, so `windows()` is also the way to
  wait for what an answer sets in motion.
- The bot server hands out only what the player may see (sanitised copies; `CIV2BOT_DEBUG=1` in the game's environment
  turns off the boundary for development). `civ2bot.raw` is thus "raw" only in debug mode.
