# The shape of the bot API: snapshots, plans and an executor

How a bot reads and changes the game. How the game comes back to the bot - as typed situations with typed ways
forward, interruptions included - is the second principle: [Situations, answers and interruptions](explanation/situations.md).

## The shape

**Immutable snapshots, pure plans, and a single executor per domain.**

| Part | What it is | Example |
|---|---|---|
| **Snapshot** | `@dataclass(frozen=True)`, strictly typed, one game concept per class. Describes what the player can see. | `CityDetail`, `CityTile`, `Citizen`, `CityTotals` |
| **Plan** | Pure description of the desired changes, built against a snapshot. Does not touch the game. Computes the target state and points out errors in advance. | `CityPlan.move(a, b).assign(0, SCIENTIST)` → `.target`, `.problems` |
| **Executor** | The only one that touches the game. Reads, tries, carries out – always through the GUI's own paths. | `CityGovernor.inspect / evaluate / commit / survey` |

Why not mutable objects (`city.tiles[3].worked = True`):

- **The object cannot know whether the change went through.** The game is a remote, sluggish process that decides the rules.
  An assignment that can fail silently, or that blocks for half a second, is a dishonest interface.
- **The snapshot becomes inconsistent.** One click changes several things at once (worker → entertainer, the totals,
  the mood). A mutated object would be half old, half new.
- **Bots want to compare.** Immutable values can be stored, compared, hashed, sent between threads and
  put into a search without copying or locks.

## What "transaction" can mean here

The game is no database: there is no isolation and many actions cannot be undone (movement,
combat, purchases, diplomacy). The API therefore promises different things for different kinds of changes:

| | Reversible changes (the city's arrangement, the tax rates) | Irreversible (move, attack, buy, change the build, found a city, answer in diplomacy) |
|---|---|---|
| `plan.problems` – validation against the snapshot, without touching the game | yes | yes |
| `evaluate(plan)` – try, read off, put back | **yes** | no |
| `commit(plan)` atomically – all or nothing | **yes** (if one step fails the rest is rolled back) | no: the steps run in order, stop at the first error, and the result says how far it got |
| Optimistic locking – the plan is rejected if the snapshot it was built on is stale | yes | yes |

A change of build is irreversible because the game charges it: a switch between a unit and an improvement takes
stored shields, which is why `price()` and `sale_offer()` ask without doing.

`evaluate()` is the core of the answer to "must every bot build its own mechanism for valuing alternatives?".
A human values a rearrangement by making it and reading the totals – it costs nothing in the game.
The API does exactly that and puts it back. The bot gets **the game's own answer key** instead of its own rules engine
that must be kept in sync with the game's (corruption, government, wonders, rivers, special resources ...).

What is *not* offered is prediction without touching the game. The yield of a tile nobody is working
is never shown in the GUI; `survey()` finds it out the only way the game offers: letting a citizen try.

## The information principle in this model

- Own cities: worked tiles and the specialists' roles are read from the game's memory – that is exactly what
  the city screen draws. The totals are read from the window's text.
- Land: terrain and improvements come from the player's *known* map (`PlayerView.known_map()`), not the tile's
  real state. Unexplored land has `terrain=None`.
- That a free tile is occupied by a neighbouring city is not visible in the city screen. It is discovered on
  attempt (`TileTaken`), just as for a human. A foreign unit is drawn on the tile, so a tile it bars is known
  (`CityTile.barred`).
- Memory reading is allowed where it gives the same information as the GUI shows; every such read must be
  traceable to something the player sees.

## The game's words

The domains read what the game shows and answer it by the game's own words - a dialog's section, a button, a menu
item, a window's title, the beginning of an option. They never write those words themselves: `civ2bot.words`
names them (`Section`, a dialog's section in GAME.TXT; `Line`, a whole line of the game's files; `Phrase`, a part of
one), and an enum of a domain whose values are the game's words (`UnitAction`, `Mission`, `Reply` ...) is registered
there with `game_words`. `tools/api_test.py` (`t_game_words`) checks every one against the game's own text files: a
word the game never writes is never offered and never matched. What a domain hands out is typed - the game's words
stay inside the library: a bot learns what a line does (`PriceChoice.payment`, `Delivered.route`,
`Audience.sent_away`), never by reading the line.

Refusals are typed too, and caught by type, never by the words of a message: `DecisionPending`, `NotActivated`,
`NotPickable`, `NotBeside`, `StaleSnapshot` (all `PlanRejected`), `QuestionPending`, `DialogTimeout`, `ServerGone`,
`NotOnScreen` ([bot-api.md](bot-api.md#the-shape)).

## The domains

| Domain | Module | Entry | Reversible | Answer |
|---|---|---|---|---|
| The world | `world.py` | `p.world` (`Atlas`) | – (read only) | `World` |
| The turn | `turn.py` | `p.turn` (`TurnKeeper`) | no | `Attention`, `Situation` |
| Decisions | `decisions.py` | `p.decisions` (`Chancellor`) | no | – |
| Units | `units.py` | `p.units` (`Commander`) | no | `Progress[ActiveUnit, Step]` |
| Citizens and land | `city.py` | `p.cities` (`CityGovernor`) | **yes** | `Outcome[CityDetail]` with `.delta` |
| The build | `production.py` | `p.production` (`Foreman`) | no (but `price()` and `sale_offer()` ask without doing) | `Progress[Production, Step]` |
| The realm | `realm.py` | `p.realm` (`Treasurer`) | **yes** | `Outcome[Budget]` |
| Chat | `chat.py` | `p.chat` (`Herald`) | no | `ChatState` |
| The main menu | `lobby.py` | `p.lobby` (`Lobby`) | no | `WaitingRoom`, `FinalScore` |
| The advisors | `advisors.py` | `p.advisors` (`Council`) | – (read only) | `CityStatus`, `TradeReport` ... |
| Science | `science.py` | `p.science` (`Academy`) | no | `ScienceReport`, `GoalAdvice` |
| The space race | `space.py` | `p.space` (`SpaceRace`) | – (read only) | `Spaceship` |
| Diplomacy | `diplomacy.py` | `p.diplomacy` (`ForeignOffice`) | no | `ForeignAffairs`, `Audience`, `Parley` |
| Agents | `espionage.py` | `p.espionage` (`SecretService`) | no (but `price_of()` asks without paying) | `MissionResult`, `CityIntelligence` |

Common foundation in `plans.py`: `Outcome`, `Progress`, `PlanRejected`, `StaleSnapshot`, and the price stops the
build and the agents share. The game's rules - unit types, buildings, advances, peoples, as objects with their
keys - come from `rulebook.py`. `Player` is the generic layer beneath the domains (menus, dialogs, windows,
clicks): everything the domains do is expressed there, and what still lacks a domain class can be reached there.
