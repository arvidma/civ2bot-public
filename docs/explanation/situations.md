# Situations, answers and interruptions: the contract

The API's second shaping principle, beside [snapshots, plans and executors](../api-design.md). The first says how
a bot *reads* and *changes* the game; this one says how the game *comes back* to the bot: as typed situations, each
with its typed ways forward, and with every interruption delivered as a value of the same kind.

## The principle

**Every situation a bot can be in is one object out of a closed set. Every situation offers a closed set of typed
ways forward. A way forward that the game can cut short comes back with the interruption as part of its result,
and the interruption is itself a situation.**

Typed event loops inside typed event loops; state machines inside state machines - with one rule that keeps the
nesting honest: no inner loop owns the truth about the game. Every loop reads the game again each round, so an
interruption a bot ignores is not lost; it is the next situation.

## Vocabulary

| Word | What it is | Example |
|---|---|---|
| **Situation** | Where the bot stands, as the screen shows it: one object of the union `Situation` (`turn.py`), carrying what the bot needs to act | `UnitUp(unit=...)`, `Asked(decision=...)`, `GameOver(score=...)` |
| **Event** | A message the game shows and the bot acknowledges; it changes nothing by being answered | `CityFounded(city=Town("Rome"), year=Year(-4000))` |
| **Question** | A dialog that wants a choice; it carries the choices as values | `ChooseTradeGoods(city=Town("Konigsberg"), goods=(Good.SILK, Good.COAL))` |
| **Answer** | One way to answer a question, minted by the question itself | `q.confirm`, `q.choose(Good.SILK)`, `q.first` |
| **Action** | What a bot does from a situation: a plan committed, an order given, a button pressed | `p.units.commit(plan)`, `p.answer(q.confirm)` |
| **Result** | How an action ended: done, stopped or interrupted (`Progress`, `Outcome`) | `progress.interrupted`, `progress.by` an `AudienceRequest` |
| **Rejection** | A plan refused before the game was touched: an exception | `StaleSnapshot`, `PlanRejected`, `NotBeside` |
| **Unknown** | The last member of every closed set: what the API does not name, with the raw dialog and generic ways forward | `UnknownQuestion(topic="...", title="...", options=(), buttons=("OK",))` |

## The rules

**R1 - A situation is an object with its payload.** The bot is handed `UnitUp(unit)` with the unit, not a tag
`UNIT` and the job of fetching the unit. What the situation offers is on the object or its domain:
`unit.plan()`, `p.answer(...)`, `p.turn.close_city()`.

**R2 - Ways forward are minted by the situation.** An `Answer` is not an index and not a label; it is an object
the question made, which knows the question it belongs to. `p.answer(q.confirm)` cannot press a button of another
dialog, and a stale answer is refused at the API's edge (`StaleSnapshot`), not misapplied. A negotiation window's
presses are minted the same way (`talk.accept`, `talk.end`: a `ParleyPress` bound to the reading it came from).

**R3 - Every union is closed, and its last member is Unknown.** The game has more dialogs than the API names, and a
scenario rewrites them. A closed union that leaves them out lies; one that ends in `UnknownQuestion(topic, title,
options, buttons)` with generic answers (`first`, `cancel`, `option(i)`) tells the truth and still lets `mypy` check
that every member is handled (`match` with `assert_never`). What `tools/harvest.py` lists as "untyped" is the share
of play that lands in the Unknown members.

**R4 - Before the game is touched: an exception. After: always a value.** A plan built on a stale snapshot, a unit
that cannot be made active, a move from a tile the unit does not stand on: nothing has happened, the caller has a
precondition to repair, and `StaleSnapshot`, `PlanRejected`, `NotActivated`, `NotBeside` are right as exceptions.
From the first click on, the truth must come back as a value, because a value carries `applied` - what did happen -
and an exception loses it on the way up.

**R5 - Three endings, kept apart.** An action ends done (all of it went through), stopped (its own end: the
step was not taken, the moves ran out, the unit is gone, no path - a typed reason in `why`, without a cause the game
does not show: the screen says the unit stands where it stood, not why), or interrupted (the world broke in: an
emissary, a battle's promotion, the host gone - the situation in `by`). Stopped is about the plan; interrupted is
about something else that now wants an answer.

**R6 - `by` is a situation.** Handling an interruption is a round of the main loop, with the same handlers. A bot
never needs two sets. What was not done comes along as `remaining`: data to plan from again after a fresh look,
never a `resume()` that goes on blind - the world has changed, which is the point of `StaleSnapshot`.

**R7 - No inner loop owns the truth.** A negotiation, a city window, a walk of several steps: each is a loop, and
each reads the game again every round. An outer situation (`SeatLost`, `GameOver`, `Stuck`, a dialog that is not
the loop's) is valid in every inner state and ends it. That is how the nesting stays safe without an interruption
edge drawn from every inner state to every outer event.

**R8 - Parity decides what a situation is.** The union has the situations the screen distinguishes, no more. A
settler on its way to a site is the bot's state, not the game's; it belongs in the bot's own machine, above the
API's (the Strategist's tasks, postures and tactical orders are such machines).

**R9 - Exhaustiveness is checked and measured.** `mypy --strict` on a `match` with `assert_never` checks a bot
handles every member; `tools/harvest.py` measures how often the Unknown branches are taken in play, and
`tools/coverage.py` which situations the matches have shown at all.

## The shapes, domain by domain

The main loop's `match` over the `Situation` union is in [the API's reference](../bot-api.md#the-main-loop); the
members are `Waiting`, `UnitUp`, `EndOfTurn`, `Asked`, `Told`, `InCity`, `Negotiating`, `WindowUp`, `Viewing`,
`ChatOpen`, `SeatLost`, `Stuck`, `GameOver`, and `Attention` is the tag behind each for a loop that switches on a
tag.

**Decisions.** `Decision.typed` is the question or the event, never None. A question's answers are its `Answer`
fields and methods (`q.confirm`, `q.choose(advance)`, `q.options[Government.MONARCHY]`); `p.answer(answer)` is the
typed way, `p.decisions.decide(d, option=...)` the floor it stands on. One question whose choices are a *subset* -
the goods the city can carry now, the advances on offer, the governments known - is typed at two levels: the type
system guarantees the **kind** (`choose()` takes an `AnyGood`, an `Advance`), and the question guarantees
**membership** at the API's edge (`choose(x)` mints an `Answer` for one on offer and raises `NotOffered`, a
`PlanRejected`, for one that is not - before the game is touched, as R4 asks). Python's type system cannot say "an
argument that is one of *this instance's* `goods`"; this is where that dependent type is settled.

**Units.** `p.units.commit(plan)` is a `Progress`: `done`, `stopped` (`why`: `StepRefused`, `NotTaken`, `HoldMissed`, `NoPath`,
`NotOffered`, `Refused`, `NoAttack`, `NotActive`, `Cancelled`) or `interrupted` (`by` the Decision that came up,
`remaining` the steps left), with `applied` and `events` (the battles) either way. `enter(unit, target)` - a
caravan, a diplomat, a settler walking into a city - is an action whose normal end *is* a question: it returns the
Decision the arrival raised, its question typed (`CaravanArrives` ...); a step not taken is refused at once
(`NotBeside`).

**Cities.** A city plan is reversible, so its `Outcome` keeps `before`, `after` and `committed` - and has the three
endings too: `why` a reason of the city's (`TileTaken` and the other `CityStop`s) with the city put back, `by` the
situation that interrupted. The city window is an inner loop: `InCity` with its panels and plans, ended by any outer
situation (R7: a `Told` or `Asked` from the game closes the window as part of being delivered, since the game cannot
go on with it open - `CityWindowInTheWay` is the game saying so, and the bot frame answers it with the dialog's own
"Close City Window", not its OK, which leaves the window open and the game held).

**The realm, science, production.** Setting the rates, starting a revolution, choosing research, changing a build:
each is an action with a done and the rare interruption (the Senate overrules: `Told(event=Overruled(...))`), and
a rejection before the game is touched where the plan is invalid.

**Diplomacy.** `Parley` is the contract applied to a window: every step is a typed question (`talk.question`) or the
counterpart's offer (`talk.offer`), the presses are minted by the parley, and the loop ends on any outer situation
or the counterpart's walkout (`AudienceEnded(why=Dismissal.BROKEN_OFF)`).

**Espionage and the air.** An agent's errand (`send`, `investigate`) is a `MissionResult`: the game's own report
where the mission was carried through, or `why` (`NotOfferedHere`, `NotAffordable`, `PriceAboveLimit`,
`WantNotHere`) where it ended before the mission with the agent gone in; `done` tells them apart. An airlift or
paradrop ends its plan done, or stopped with `NotOffered`, `Refused` (the game's rule) or `Cancelled` (called off at
the warning, as the plan asked).

**The lobby and the game's end.** Joining a game again ends as a value (`Joined`, `NotJoined(why)` with
`NotAdvertised`, `ClosedGame`, `WrongPeople`, `JoinFailed`), and the referee's rejoin states are the same values
seen from outside. The closing screens are one situation, `GameOver(score)`, whichever way the game ended.

## Ergonomics

A bot that does not care about an interruption writes `if result.done:` and goes on; the interruption is the next
situation (R7). `BotBase` keeps its safe defaults for every member, so a small bot overrides what it wants and
matches on nothing. The exhaustive `match` is for the bot that wants the guarantee, and `mypy` gives it.
