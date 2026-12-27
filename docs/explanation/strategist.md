# The Strategist: architecture of a planning bot

`strategist` (`StrategistBot`; the project `python/strategist`, which is also the bot package `bots/strategist`) is
the example bot that tries to play a whole game well enough to beat the game's own AI at the lower difficulty
levels. It plans on three levels - strategic, operational and tactical - for expansion, economy, research, defence
and attack, pursues its plans over many turns and reconsiders them every turn.

The bot is also a worked example of how the API's shape ([snapshots, plans, executors](../api-design.md)) carries
over into a bot: almost all of its reasoning is pure functions over frozen dataclasses, and a thin layer (`bot.py`)
is the only thing that touches the game. This page names the terms and the modules that hold them; the values the
terms take are tunables with comments in the modules.

How strong the bot is today is described under
[Known limitations](../known-limitations.md#how-strong-the-strategist-is).

## Constraints from the API

1. **The game chooses the turn order.** Units come one at a time (`UnitUp`); city screens and questions appear when
   the game wants. The bot plans the whole turn up front and *dispatches* orders as each unit gets focus; a unit
   whose situation has changed since the plan was made is re-planned locally.
2. **Looking costs time.** A dialog change, an advisor page, a `cities.survey()` each take their time, so the bot has
   an information budget: it caches what it has read and reads again on events or on a schedule.
3. **Parity means uncertain knowledge** ([parity](parity.md)). Foreign units are visible only while the game draws
   them, so the bot keeps a *belief* about the world instead of treating each `World` snapshot as the truth.
4. **No rules engine where the game can answer** ([evaluate](../api-design.md)). Arrangements and rates are valued
   with `evaluate()`; combat odds and terrain yields, which the GUI never shows, come from `civ2bot.civilopedia`.
5. **Pure reasoning, thin execution.** Belief, strategy, operations and the broker are pure and unit-tested without a
   game.

## Overview

```mermaid
flowchart TB
  snap["Snapshots + events"] --> belief
  belief["<b>Belief</b> (every turn)<br/>own assets · memory of foreign units · threat map<br/>continents · city site values"]
  belief --> strategic
  strategic["<b>Strategic</b> (every turn, with inertia)<br/>GrandStrategy: posture → weights · research goals<br/>campaigns: several at once, valued every turn, no posture gate"]
  strategic -- "weights and goals" --> operational
  operational["<b>Operational</b> (every turn)<br/>allocator: one task per unit, reconsidered · needs<br/>broker: one build per city"]
  operational -- "one task per unit, one build per city" --> tactical
  tactical["<b>Tactical</b> (when a unit gets focus)<br/>Task → UnitPlan: Go To with a risk check, attack if the odds hold, fortify"]
  tactical --> exec["<b>Execution</b> (bot.py, the only part that touches Player)"]
```

Higher levels set goals and weights, not concrete actions. Lower levels report failure upwards.

## Belief (`belief.py`)

`Belief` is rebuilt every turn by a pure function, `update(previous, world, knowledge, reports) -> Belief`:

- **Own assets**: the `World` snapshot's units and cities.
- **Memory of foreign units**: `Sighting(kind, owner, position, seen_turn)` (`civ2bot.kit.remember_sightings`). A
  unit that disappears into the fog is remembered with growing age; its possible position spreads by its moves per
  turn. Old sightings are dropped.
- **Threat map** (`threat_terms`): every remembered foreign military unit that is not at peace with us contributes
  its attack strength to the tiles it can reach within a few turns, weighted down by the turns it needs, by the age
  of the sighting and by its owner's hostility. `threat(position)` is used by every level. A unit's strength
  (`attack_strength`, shared with a power's force seen) is its bare attack (x1.5 veteran).
- **What foreign cities hold** (`CityFact`): the map draws every known city's walls as they stand, also on a fogged
  tile, and nothing else of what it holds; an agent walked inside brings back the whole list (`intelligence.py`),
  kept with the turn it was taken on and fading slowly (`FACT_DECAY`): buildings do not walk away. `intelligence.py`
  turns this into what a campaign needs - how much to expect walls, veterans - and what a fresh look is worth: the
  cost of choosing the wrong force, weighed by how unsure we are. (Experiment H158, `Belief.drawn_defence`: on, the
  walls of every known city are read and a look is worth what only a look shows; off, the walls are read only where
  a unit or city of ours stands near, remembered and fading away from it, and that look counts for part of the
  answer.)
- **Continents and seas**: flood fill over known land and over known ocean (`WorldMap.regions`). Land units only
  consider targets on their own continent, ships on their own sea; the *sea frontier* is where a ship explores.
  A ship's exploring target that has left the frontier (every neighbour known, seen on the way) counts as reached:
  the ship takes its next goal from where it stands (`tactics.act`), not the plan's target behind it.
- **The unexplored** (`civ2bot.kit.TerrainModel`): an unexplored tile is land with a probability taken from the
  explored tiles around it, pulled towards the explored map's land share; given land, its terrain follows the mix
  seen at the same latitude. The expected value of an unexplored tile, the land beyond a continent's explored edge
  and the land around an explorer's target come from this model.
- **City site values**: every known land tile gets a score from the yields of the tiles in its radius (terrain
  values from the Civilopedia; river and coast count; unexplored tiles by their expected value).

## A common currency: discounted value (`value.py`)

All proposals must be comparable in one broker, so every manager states its value in **shield equivalents now**:

```
value = Σ_t benefit(t) · γ^t          γ per turn (the strategy may change it), t up to the game's end
net   = value · P(success) − cost − risk to the asset
```

The sum runs no further than the turns the game has left (`annuity`'s `left`, `Weights.turns_left` from the calendar):
a city, a building or a road ten turns from the end is worth ten turns of what it brings.

A settler is worth the future yield of the site it would be sent to: the best open site on its city's land that no
other city builds a settler for (`Needs.open_sites`, each at the allocator's own offer to a settler standing there; none that foreign units or their zones of control cut off from every city of ours, `Belief.settler_way`, and none a unit of ours was refused the way to in the last five turns; the land still hidden counts by the same rule, only beyond the edges some city has a way to),
after the walk from that city (`operations.settler_site`) and the growth the city waits for - the build's reason
names the site; where no site is known on the city's land (the land still hidden, or across the sea), a young
city's flat yield after `SETTLER_WAIT` and `SETTLER_TRIP` -, less the citizen its city gives for it
(`CITIZEN_YIELD` a turn until the city has grown it back at its food surplus, `REGROW_MAX` turns at most) - and a
settler or a worker only the
share of it its home city can feed (`broker.fed_share`): it eats from the city's surplus, and where the surplus
falls short the food box runs down and the game disbands it, a settler judged over its trip (`SETTLER_TRIP`), a
worker over the whole horizon. A site is left open to
the yards only where its city, after the walk, is worth more than the job the settler would else take, by one price for a settler
standing and one to be built: the best job nobody has taken, at that job's own worth, the settler's keep counted, which
ends as it founds (as a break-up is credited it); no posture takes a cut of the city's worth, which carries the danger already in its
safety, its founding loss and its clock; and each city more is charged what it costs the realm's contentment
(`bot.crowding`: the rules' riot factor, in the cities with no margin to spare). A library is worth a share of **the
city's own science** (its window's totals, kept from the last look at it) times the weight of science, minus upkeep
(a gold of it at what a gold buys - `gold_worth`, the price the rates review sets the taxes by - and up to
`broker.UPKEEP_PRESS` more while the treasury runs short at the rates there are: `deficit`, the tax window's net below
nothing, `DEFICIT_PER_CITY` a city counting as all the way; the works' years at the posture's discount, the clock
every other build of the city is weighed on)
- a city of one arrow gets nothing from it whatever its size; the marketplace, bank, stock exchange, courthouse and
factory the same way on their own line of the totals, up to more when research is slow
(`broker.SLOW_RESEARCH_TURNS`). These are valued for the city the work will serve: its trade and science grow with
the size it reaches half the horizon on at its food surplus, no further than its gate (`AQUEDUCT_SIZE`,
`SEWER_SIZE`); a Harbor's food - one on each ocean tile worked at the size ahead (`broker.ocean_worked`) - is worth the growth it buys (`citizens.growth_worth`), and an Aqueduct is wanted from
two citizens below its gate. The plants, a Recycling Center and a Mass Transit are valued by the pollution they
spare (`broker.pollution`). The strategy never changes the formulas, only the **weights** per kind of benefit
(food, shields, trade, science, gold, security) and the discount (`Weights`).

## Strategic level (`strategy.py`)

```python
@dataclass(frozen=True)
class GrandStrategy:
    posture: Posture                  # EXPAND, BUILD_UP, DEFEND, CONQUER
    since_turn: int
    max_cities: int                   # a bound, not a goal: the sites' worth decides long before
    weights: Weights                  # (property) per posture
    research: tuple[AdvanceKey, ...]  # (property) the order of research goals; the bot resolves them to Advances
```

The posture is chosen from a `Situation` - a few numbers taken from the belief - by a score per posture
(`scores`): free sites or unexplored land (EXPAND), the share of the realm's value that stands to be lost (DEFEND,
from the defence model, counting only the enemies we have seen), a campaign under way - or ended less than `MIN_DURATION`
turns ago, one whose force a treaty's hold has let go not counted (`bot.campaigning`) - with a valuable foreign city within reach when the realm can build a real attacker and has `CONQUER_FROM_CITIES` cities or
no room left to expand, scaled by how far the attackers at hand cover the force that city wants (`readiness`, never
below `READINESS_FLOOR`) (CONQUER), otherwise BUILD_UP. The posture weighs the allocator's offers and the builds; it
does not gate a campaign's start (below). The current posture keeps its place for a minimum
number of turns and then gets a bonus (`MIN_DURATION`, `CURRENT_BONUS`), so the bot **carries a strategy through**
instead of flapping; urgent danger switches to DEFEND at once, and triggering events (war declared, a city captured,
a campaign ending) allow a change before the minimum has passed.

The research goals are a list of keys (`RESEARCH_PLAN`; under bloodlust, where no ship is built, the space advances `SPACE_ONLY` moved to its end - `space_last`), weighed by their place (`RANK_DECAY`) and by what the space
race adds and what the land asks (`research_boosts`: Map Making - the Trireme - weighs up to `SEA_BOOST` as the sites left at home fall below `SEA_SITES` in a young realm, by the premium on founding; Construction and Sanitation weigh up to `GATE_BOOST` by the share of our cities within `GATE_NEAR` citizens of the size the Aqueduct or the Sewer gates; where no city of ours has a Palace (its window lists none: `palace_missing`), the advance that opens it - Masonry - weighs `PALACE_BOOST` times the share of the realm's trade corruption takes (`palace_research`, `corruption_share`); under bloodlust, while the rival search wants ships and no hull it can sail can be built (only the coast-bound Trireme, the sea's unexplored edges away from land), the advance that opens the nearest one - Navigation's Caravel - weighs the ships wanted at the search's worth a ship in advances' research, falling by `BOOST_NEAR` an advance beyond the next, `SEARCH_HULL_BOOST` at most (`search_hull_research`) - and nothing while `LAND_SEARCH_LEFT` tiles of land or more are expected beyond our continents' explored edge: the nearest search, by land, comes first, and one by sea is then not forced; the space advances weigh more as the race nears - a rival's launch, the Apollo
Program, the clock counted from the end of the game, `SPACE_CLOCK_LEFT`, and nothing once the advances its parts want cannot be had in the turns left at `REACH_PACE` times the realm's pace (`science_urgency`, `space.out_of_reach`: neither the research, the rates nor the choice of government then weighs a beaker by the race) - or, while the open race waits for the parts' advances, each part advance still missing by the landing turns its research brings (`race_research_turn`: a turn sooner's worth, `space.Race.turn_worth`, times the turns an advance takes, in `ADVANCE_WORTH`, `BOOST_NEAR` an advance on the way), with the defence term below uncapped beside it in the same currency - and an advance whose defender betters every garrison's weighs by what it adds, by how far
the strongest attacker seen outmatches ours, `MILITARY_BOOST`, and by how near it is, `BOOST_NEAR` an advance on the
way - or, where it is more, by what guards that much stronger take off the cities' expected loss under the threat they
stand in (`defence.better_guard_worth`: each held city's stake by the risk or the duel's fall it takes off, in
advances' research, `ADVANCE_WORTH`, up to `THREAT_RESEARCH_CAP`; or, where it is more, the loss by the attackers seen alone - `risk_seen` and the duel, times the share `gap_seen_share` that grows from nothing where no hostile attacker seen outmatches our best guard to all of it at `GAP_SEEN_FULL` times its strength - uncapped and over the advances of the way instead of `BOOST_NEAR` (`gap_worths`), and that loss per advance of the way, `military_gap` up to `GAP_RATE_CAP`, added to a beaker's worth in the rates review and to the trade the peace plan's luxury takes); only defenders a garrison can have count; and an advance that opens a government weighs by what that government would add a turn over the best the realm can have now, as the government's own cost function reckons it on the realm as it stands - `government.gains`, up to `GOVERNMENT_BOOST` where it adds `GOVERNMENT_GAIN_FULL` - so a realm still founding cities, which a republic charges a shield a unit, researches its Monarchy first; the
advance that opens the scout Diplomat - Writing - weighs the first scout's own worth while none
can be built (`scout_research`), but only once a government better than despotism is held (`scout_waits`): the
government comes strictly first). The bot answers `ChooseResearch` with an offered advance on
the path to the first goal it does not know yet (`choose_research`); when nothing on that path is on offer it looks
further down the list. The Science Advisor's goal, which steers what the game offers, is the heaviest of them by the
same weights, boosts included (`goals_by_weight`), not the plan's first. What it knows comes from the Science Advisor,
read again after each discovery or exchange. The research under way (the advisor's "Researching:") is read each turn
and logged once where it is not the one chosen in the dialog (`watch_research`); a dialog that offers nothing on the
way to a goal is left to the game's first row, and leaves no choice to compare against.
The list goes for The Republic first (its trade is what research and growth run on), Trade and Philosophy next,
Monotheism before the universities, and runs to the end of the tree with each age's military advances on the way.

The government is a cost function (`government.py`): what each government the realm knows would bring it a turn
as the realm stands (`Polity`: its trade and shields, its units, the peace plan's luxuries, its science rate, its
units in the field - every military unit outside our cities and their fortresses - its war, its fragility, its treasury), in shield equivalents. A republic's and a democracy's
tiles make more trade (the realm's own figure: its cities' worked tiles, as their windows last showed them, under a republic over under a monarchy - a trade more on each that makes any - drawn towards `TRADE_BONUS` by `TILE_PRIOR` trade, `tile_trade_bonus`), and the peace plan's luxury guessed for a senate from another government is raised by what such guesses measured low at the switch (`SENATE_LUXURY_UNDER`); corruption takes a share by government growing with the realm where it grows
with the distance to the palace (`CORRUPTION`, `CORRUPTION_PER_CITY`), Fundamentalism halves the science and caps
its rate (`FUNDAMENTALISM_SCIENCE_RATE`) and brings tithes (`TITHES`, apart from the buildings' tax multiplier, which
is the rules' `TAX_MULTIPLIER_MAX` at most), a gold is worth less the more the treasury holds unspent (`gold_damping`:
half at `IDLE_GOLD` purchase reserves, as the rates review damps an option's gold) and `GLUT_GOLD` to a treasury that
overflows (`GOLD_GLUT` a city, half that to keep Communism); near the game's end a beaker counts for the part of its worth the next advance has time to
yield (`Polity.science_lasts`, as in the rates review), the race's part apart; the units are reckoned one by one after the realm has rebalanced them (`_unit_costs`): each costs its share of the
shields beyond the cities' free support and, a settler, its food (one, or two under a senate) - or, where that is more
than its task is worth a turn, the worth given up, for it is retired then. The free support is each city's own, as the game
pays it (under despotism as many units as the city's size, `civilopedia.free_support`): a unit costs the share of its home city's units beyond that city's free ones (`Polity.homes`/`homed`), and a
unit the cities ask for the share of our cities whose free support is full (`wanted_paid`); a unit-support log
line gives, under each government that keeps units free, the support pooled and city by city beside what the city
windows read; the
peace's luxuries - the citizens it keeps content, two luxuries each, as many under any government and so a smaller share of a larger trade (`_luxuries`) - are spared by Fundamentalism and partly by martial law (`MARTIAL_SAVE`); a government the realm has had is taken at the luxury share measured under it, but only for a realm of the size it was measured on - the rest of the weight, by the square of the smaller citizenry over the larger, goes to what the luxuries needed now say of it, bounded by the measure on the side the realm moved (a realm grown since needs no smaller share than was measured, a shrunk one no larger) (`luxury_seen_now`); under Fundamentalism, whose cities show no discontent to read, the experiment `CIV2BOT_FUND_LUXURY` (H210, off unless set on) adds to a Democracy's share the shortfall the switches from Fundamentalism ran beyond the valuation (`LUXURY_UNREAD`); a republic's attackers in
the field make a citizen unhappy each after a city's first (the experiment H136, `Polity.out_by_city`; the game's rule,
`weariness_free`), a democracy's two each (`WEARINESS`, an `ENTERTAINER` each) -
those whose home city's mood the luxury guess reads are priced (`units_out_cost`) by that guess's
peace plan alone, its rate and the entertainers it adds for them, not an entertainer each besides. The guess for a senate brings home the units out whose task is worth
less a turn than the discontent they make (an `ENTERTAINER` for each citizen, as the allocator weighs them under a
senate: `bot.weariness`; under a democracy, where the city's calm for one more unit out would starve it away, the
experiment `CIV2BOT_STARVING_OUT` - H211, off unless set on - charges the cheaper of the city's stake and the
democracy's fall over the turns a unit is counted out, `CityMood.out_starves`) and charges their tasks' worth instead (`units_kept_out`, `Polity.home_cost`); a log line on
the units brought home gives the guessed rate both ways. A senate costs a war
of our choosing against a treaty partner its whole worth and a war under way `SENATE_CEASEFIRE` of it (the war's
worth a turn: the campaign's expected outcome over `CAMPAIGN_TURNS`); a democracy pays its fragility - the share of
cities the peace plan cannot keep calm and the turns with a riot of late (`RIOT_WINDOW`) - times the anarchy of its
fall. The realm keeps its government unless another is worth more a turn and more by enough over
`HORIZON` turns to pay for the revolution - each of those turns counted for the share of the realm still ours by then at the rate cities are being taken from us (`government.counted_turns`, `loss_rate` over `LOSS_RATE_TURNS`), so a realm falling city by city takes no anarchy for a gain it will not live to see - a government taken within `SETTLE_TURNS` is kept while no danger presses (`SETTLE_DANGER`), its measures settling - (`revolution_cost`: `ANARCHY_TURNS` at `ANARCHY_KEPT` of what it makes, and in danger `ANARCHY_DANGER` of
the realm's worth at risk besides; nothing with our Statue of Liberty); a government the realm had before is weighed by what it adds as read now and as read under it then of the government there is now, the two shares averaged, the old reading fading over `VIEW_MEMORY` turns (`government.gain`, `bot.read_views`) - each side's guess of the other favoured the other, and realms went back and forth; a despotism is not chosen while another government but the one held is worth more than it as read now, however the old reading draws that one down (`government.offered`); the trade shares are the measured ones (`CORRUPTION`: a democracy's corruption a fifth, a Fundamentalism's small and flat, despotism's trade whole), the revolution's patience shrinks as the gain pays for it (`government.patience`), no margin is asked beyond the revolution's cost but the readings' noise - a change must gain `SWITCH_MARGIN` of the larger worth a turn, unless the government held is failing (`government.failing`: danger pressing, cities being taken, a senate overruling our war, a democracy near its fall), and the change wanted on the turns before stays the aim while another is not above it by that margin - a democracy falls at the measured rate (`MEASURED_FALL_RATE`), the science and the taxes count what the realm's buildings make of them as the windows read it (`made_by_buildings`), and while the space race is still to be run a government that halves the science owes a second revolution, the way back (`way_back`); the upkeep counts the guards the cities ask for as well as the units there are
(`wanted_units`) - with one for each city to come within `HORIZON` turns, the settlement plan's sites but no more than the
realm has gained over as many turns past (`cities_to_come`) - less those that only replace a guard the city holds (obsolete, of another age, to modernise:
`Needs.replacing`, `Polity.replacing`), and a further guard at no more than it would be worth, for the yards build none worth less than its keep
(`further_guards`, `Polity.wanted_worth`) - and leaves out the Diplomats, Spies, Caravans and Freight, which cost no upkeep
(`upkept_units`); the choice and every
government's worth are logged (`GOVERNMENT … wanted`), each taken apart in its fields - `terms` (`government.Terms`: what it makes, the units' upkeep, the senate's discontent and war, a democracy's fall, the way back) and `kept`, the units its upkeep reckoning keeps of `units` (`government.kept_units`). Fundamentalism is researched first where a war waits for it a
few advances off (`FUNDAMENTALISM_NEAR`; the war's senate cost is not counted meanwhile, `Polity.waiting`). The riots
of an anarchy, or of the turn a new government came in, are not counted in the fragility. A revolution is started
only when
a change has been wanted for a while (`REVOLUTION_PATIENCE`, counted from the first turn any other government was
wanted, through swings between the candidates and brief wants of the one held - only `WANT_LAPSE` turns on end
wanting the government held begin the count anew; not when leaving despotism, which nothing swings back to), the last revolution is well past, and the turn is the one before an "Oedo year"
(`anarchy_ends_next_turn`): the game lets a new government in every fourth turn only, so a revolution begun then
costs one turn of anarchy where one begun just after costs four - and brings the new government no sooner. The
patience is counted to the nearer of those turns (`patience_met`: at most `OEDO_PERIOD` / 2 short of it), not to the
first one past it. (A trial for save pairs, `CIV2BOT_EARLY_SENATE`, H236, off unless set on, overrules the
choice: `government.senate_trial` takes the better senate known as soon as no war of ours is under way, no campaign of ours goes
against a treaty and no danger presses, and holds it to turn `TRIAL_UNTIL`; two cities taken from us within `LOSS_RATE_TURNS`,
danger from the enemies in reach (`danger_by_threat`: the danger a single lost city stands for is left out), a disorder the peace plan cannot calm or a deficit the treasury does not cover ends it early, and the choice is the
valuation's again. It is begun while `SETTLE_TURNS` of its turns are left, once a game, at every level alike; under bloodlust it
does not open while a war can be won, for a senate forecloses the conquest. A campaign its treaty's own hold has let go
is then charged to no senate, outside bloodlust: `bot.spared_a_senate`.) While the last resort marches or storms, a revolution goes through only where its gain over
`HORIZON`, less its cost, outweighs what the anarchy costs the campaign (`government.last_resort_delay`: the stake
times the share of the slack before the rival's landing that `ANARCHY_TURNS` take; the whole stake under an
assault). The
game's own offer as a government's advance comes in (`OfferRevolution`) is taken on that turn only. Polluted tiles are cleaned for what they
cost the realm and the score (`improvements.POLLUTION_WORTH`).

## Operational level: operations carry the long plans

Every unit has one **task** (`operations.py`); a task names a target and is valued from where the unit stands:

| Task | What the unit does | Given up when |
|---|---|---|
| Settle a site | walk there → Build New City | the site is taken, the path or site becomes dangerous, a better site turns up, the game refuses to found there |
| Garrison a city | walk there → fortify; the city's need grows with threat, size and (after the opening) coast | a more valuable garrison slot or a campaign wants the unit |
| Explore | walk (or sail) to the nearest edge of the known world; the units that explore for good - an Explorer, a Diplomat, a Spy - are worth what the land not yet seen is taken to hold (`operations.explore_worth`: the sites the settlers are short of in the land the unit opens, and the peoples not met - a meeting each, to an agent the embassy too, with the embassies wanted of peoples met whose cities are unseen, and the rivals' search - whole for the realm's first scout and less in proportion for each agent or Explorer it has already, in service and in production, down to the unit's own share of the hidden land from the number the realm has use for: `agent_brake` against `agents_wanted`, one for every `OPTION_PER_CITIES` cities and one for every `AGENT_MAP_TILES` map tiles), an agent never sent to a tile it would flee from; one near a treaty partner's city or units ends its turn out of their reach where that is worth the detour against the chance of being sent home (`tactics.night_stop`), but at the start of a turn only nearer its goal than it stands: a goal at risk every night is gone to; a frontier is its scout's own until it is reached, barred or left for a task worth more (no other unit is given a goal within its room); each city is named the open frontiers no such unit is at and no agent at hand on the land is free for (`Needs.scouts`) and builds for the best after its walk, each further scout for the next, none where the map is known; a city exposed - its own guard still asked at a risk of loss of `UNDER_ATTACK` or more - is offered only what its own frontier opens while a safe city with a frontier of its own can take the realm's share (`broker.realm_share_elsewhere`), and a scout under way in a threatened city nobody holds gives way to its guard bought - and where the city would otherwise build a settler for a site, or a guard for itself standing empty or at risk, that comes first; the guard's explorer need is met only by a unit that explores for good (an Explorer, or one that has kept the task since an earlier turn - not a guard given it this turn, nor a ship) | nothing is left to explore (the Apollo Program shows every player the whole map) or the unit is needed elsewhere |
| Improve land | walk to the tile and irrigate, mine or build a road (the improvement plan) | a site or another job is worth more |
| Retire | walk to a city and join its people, or be broken up there for half the shields | – |
| Hold | stay where it stands; an idle fighter in the open walks to the nearest city of ours first | any task worth more |
| Attack (campaign) | walk to the rally point; in the assault, attack the city while healthy | the campaign ends |
| Escort (campaign) | stand with the force at the rally point: the staging city while it gathers, then the siege tile | the campaign ends |
| Ferry | the ship waits at the pickup, sails, unloads | the ferry ends |
| Meet a people | a ship, explorer or agent goes to a tile beside a city of a people we have seen but never met (a trireme only where its way along the coast reaches); one unit per people | the people is met |
| Look inside a city | an agent walks into a foreign city and reads what it holds (`intelligence.py`) | the errand spends the agent, whatever comes of it |
| Watch | an agent stands in one of our cities: foreign agents meet it before they act there (`watch_worth`), at the share of the city's stake an agent inside stops (`watch_share`: the game's rule as measured - a Diplomat foils one theft in five, a Spy two in five, the thief free to try again; sabotage and a bought revolt are not foiled, so only the theft's third of the stake, `WATCH_THEFT`, counts) plus the option every agent carries wherever it stands while another people is in the game (`agent_option`: what one at hand may do later), worth as much again in a city with hostile cities in its reach (`opportunity`), one watch a city - an agent in a city of ours with no watch left to stand holds there at its option; the option is counted by continent - whole for the agents a continent has use for (`agents_wanted` of our cities on it and its land, one at least where a city of ours stands), the oldest standing there first, and shared out beyond that number (`agent_share`), so only agents well beyond it are worth less than their break-up, an agent overseas takes nothing off the worth at home, and the next one built to stand by is worth what one more adds on its city's continent (`agent_brake`); the watch against a threat seen, an embassy and a look are worth what they are however many agents the realm has - each is served once, by an agent standing by before one is built; an agent under way in a city whose errand went to another stays in the running at the option it will hold as it comes out (`broker.agent_under_way`), so its box is given up only for a build worth more; an agent done exploring stands where that is worth most | a better errand, or the agent is worth more broken up |

A task says what the unit is **for**; its **phase** (`Task.phase`) says where it is in it. A unit a ferry carries
keeps the task it is carried for (`ferry.carried_for`: a war ferry's attackers attack its city, its defenders escort
them; a colony's settlers settle the site; a defender shipped to a city garrisons it; an agent buys or meets) and gets
the ferry's leg beside it (`Task.voyage`: walk to the port, board, ride, land - phases EMBARK and ABOARD; the ship's
wait, sail, unload are its CARRY phase); an attacker in the assault is in its STRIKE phase, every other unit on its
OWN_WAY. Whoever asks who belongs to what - a campaign's timing and force (`timing_for`, `force_of`,
`tagged_attackers`, `fielded`), the force the allocator still asks of the yards (`allocate(ferried=...)`), the
campaign records' tagged units, the dropped units' fates - reads the task, so the force aboard its war ferry is the
campaign's. What a unit does this turn - the moves (`tactics.act`), its waking (`retask`), a refusal given up
(`_give_up`) - reads `Task.doing` (FERRY while a ferry carries it) and `Task.where` (the leg's tile).

Long plans live in three places: the tasks themselves (a settler's site, a garrison's city), the campaign
(`campaign.py`), which carries a war over many turns, and the ferry (`ferry.py`), which carries settlers to another
island.

Standing idle is not free: keeping a unit costs shields every turn, so a unit with nothing worth doing is worth
less than nothing. What it costs is **measured, not assumed**: the cities report the shields that leave their
production for the units they keep, and the trade advisor gives a line per kind of building, so what one costs is
what the realm pays divided by how many it has (Adam Smith's shows up in the bill without the bot knowing the
wonder's rule). A city's figure is counted anew each turn from the units' homes (`operations.support_by_home`), and no more
of a city's fighters are given up than it pays for. The keep has one price (`operations.keep_worth`: a shield a turn
over the horizon, none past the game's end), saved by a unit broken up and paid by a guard to be built. A guard is broken up
out of a city only where that brings - its keep, half its shields - at least what the city loses by it, those given up
before it counted gone (`break_up`: `Standing.further_worth` of one like it in the city it leaves); the turn's "guards given
up" line says both. In the yards (`broker.guard_offers`) a guard is worth what it takes off the city's risk less its keep,
where the yard's free support is taken up (`Needs.full_homes`), and one that is then worth less than its break-up is not
built (the "guards not built for their keep" line). Nothing is charged for the first guard of a city, one that replaces a
guard that goes, or one for a city where no guard is given up either: danger near it, or short of defence at
`RETIRE_RISK`; and a unit pays as much of its keep as its martial law is worth. So a republic or a democracy, where nearly
every unit is paid for, keeps and builds fewer. **Retire** is the answer - a settler joins a city's people, anyone else is broken up for half its
shields; a fighting unit is not retired while enemies are seen about or a city within `REINFORCE_REACH` is short of
defence at `RETIRE_RISK` or more - a shortfall it could fill (`fills`: any unit for a city nobody holds, else only a
better guard than the strongest inside) or one near a unit a campaign in reach wants. An idle fighter (a hold) in the
open with no campaign wanting it is offered the nearest city of ours to wait in (`SHELTER_HOLD`), worth the exposure
saved (`operation.WAIT_RISK` of its shields a turn): in the open the whole stack dies with the defender that loses.
One with no city of ours on its land - no refuge to walk to, no port of ours to be lifted from - is priced in one reckoning (`stranded_pick`): kept, it pays its upkeep to the game's end for what a campaign on that land would have of it there (its cost at the best odds `campaign.candidates` reckons for a target on that land worth beginning, `bot.stranded_odds`); given up where it stands (`RETIRE` with the leg `stranded`), nothing comes back and the upkeep stops. It is given up where the keep outweighs the option, never an attacker under `keep_arms` or the last resort, nor a defender while threatened (an attacker there guards nothing: the threat is one more cost of keeping it). Between the campaigns a conquest prospect (a next target worth beginning, `conquest_prospect`) keeps an attacker by its own option in the same reckoning (`arms_pick`, `kept_for_option`): its cost at the odds of a target it could serve - on such a land only a target on that land, elsewhere any target a ferry reaches (`bot.lift_odds`) - against its keep; a rival's ship, the berserk people and the last resort keep every attacker. The turn's `IDLE IN THE OPEN` line counts the idle in the open, `STRANDED` those on such a land (given up, kept, the largest stack's reckoning), `ARMS BY OPTION` the attackers the prospect keeps and those whose option is below their keep. A ship is not retired. A garrison of another age is replaced the same way: a city whose weakest guard
defends at less than `OBSOLETE_SHARE` of our best defender, counted no stronger than the best we can build, asks for one more, built where it is worth its price, and
the old guard, its place taken, has nothing left to do. A guard is of its
day by what its city faces rather than by a fixed share of the best (`CONTEMPORARY_SHARE`): `defence.remedies` prices
the ways of closing the city's gap in the duel against the strongest attacker it may meet - one more guard of the kind
it holds; a work against the kind of attacker it faces (City Walls against the ground, a Coastal Fortress against
ships on the coast, a SAM Missile Battery against aircraft, an SDI Defense by the chance of a nuclear strike over
the horizon - from the nuclear weapons seen about and the Defense Minister's reports that a power in reach used them,
its reports over the turns since its first (or the last `NUCLEAR_MEMORY`, where it strikes faster now) by its
hostility, shared among our cities it reaches by their size (`air.nuclear_rate`) - times what a strike
takes: the guards before the assaults, half the citizens and the guards' shields (`defence.strike_loss`)); or a
guard of its day, of the kind that nets most for its defence (never its attack), added or in place of some of the
weakest guards there - each at its shields and its keep over `REMEDY_HORIZON` turns at what the cities spend on
support. A guard broken up in its city gives half its shields to the build (`REFUND_SHARE`, the game's rule) and its
keep stops, so three Riflemen of a democracy may be worth one Mech. Inf. for the keep saved alone. The city asks for
the remedy that nets most, at its worth; a guard of its day the threat pays for is of another age,
one that only saves upkeep is built at the city's next review like any build. Once it stands there, the old guards'
places are counted behind it, and they are broken up where that is worth more than the place. A guard below
`AGE_FLOOR_SHARE` of the best is replaced whatever (the guard-age rule). The first place in a city is worth at least
`FIRST_GUARD_WORTH` to any guard that holds it, rising with its defence from `AGE_FLOOR_SHARE` of the best to
`AGE_GUARD_WORTH` at `TOP_SHARE` (`first_place_floor`), whatever its role: the stronger of the old guard and the one
bought to replace it keeps the place, and the old one is the one given up - Riflemen, which attack harder than they
defend, are bought as guards of their day too. A worker is worth the stream of jobs it can do, so the offer is scaled by what is left over when the work is
shared out: the bot gives up exactly its surplus. No fighting unit is given up while an enemy threatens it or the
cities it would go to; a settler kept for a site yet to come is worth `SETTLER_WAIT` times the realm's premium on
founding beyond one, against giving it up.

A settler founds a city or improves the land by what each is worth from where it stands: a site's yield as a city
(`city_value`) times the realm's **premium on founding** (`expansion_premium`: 1 + `EXPANSION_PREMIUM` in a realm of no
city, falling evenly to 1 at `EXPANSION_HORIZON` cities), discounted by the walk (`TRAVEL_DISCOUNT` a turn) and the
danger on the way; a job by what it adds. Both are reckoned on one clock: a site's city on the discount and horizon of
the land jobs of our nearest city on its continent (`site_clock`: that city's own risk, `city_land_discount`), on the
posture's where no such city has jobs. No share of the settlers is held back for work, nor kept from it in the
opening: a small realm founds because its cities are worth more there, a large one founds where a site is worth it
on its own - a fine free site at thirty cities as well. The settlers the realm asks for, and the worth of building
one, carry the same premium.

### Reconsidering assignments every turn

The **AssetAllocator** reconsiders every unit's assignment each turn, with the same rule for every kind of operation:

```
keep     = value of the unit's current task, from where the unit stands now
best_alt = the best other task for the same unit
switch if  best_alt > keep · (1 + margin) + switching_cost
```

`margin` and `switching_cost` (the value of the travel already made) give inertia. An attacker's place in a
campaign has no margin: it is held by the walk it made, each turn of it the strike's turn cost (`operation.turn_cost`),
and a switch from one campaign's attack to another's is charged at least `SWITCH_TURNS` of the former strike's turn
cost less that walk - a few hundredths of its share, so offers that swing a little from turn to turn do not move a
force back and forth, while a strike worth more by more than that, or a former strike that no longer counts the
unit, moves it at once. The switches the charge held back are said each turn (`SWITCH held`,
`Allocation.switches_held`: only units whose other offer beat what they kept before the charge and not after it). Value includes the risk along
the path and at the target, so a caravan on its way to a city whose surroundings have become dangerous loses value
along the way and is sent to a better target - or back to the nearest own city to wait. A unit whose assignment
changes while it is on a Go To is activated explicitly (`units.activate`) and given its new order in the same turn, as long as
the time set aside for waking units (`RETASK_SECONDS`) lasts; one it did not last for is activated the turn after. A unit that
rests below the units the game shows of its stack cannot be activated; one of its kind on the tile that the game
shows, whose task keeps it there, takes the task over (`stand_in`: to retire, to garrison, to stand guard). A unit is
not woken where its order would be to rest again: one already on the post its task keeps it at (a garrison, a guard
post, an agent on watch, a ferry's passenger in its port), and a civilian asleep in its shelter while danger stands between it and its task
(`tactics.stays_resting`, the same rule that holds it when it comes up), and a worker resting where the zones of
control box it in from its job (`tactics.boxed_in`): its boxed turns are counted without waking it, and after
`BOXED_TURNS` it gets another job, the one it gave up not offered to it again for `UNREACHABLE_TURNS`.

### The opening

The first turns decide the pace of the game: every turn a city is founded earlier yields for the rest of it. Until
the realm has `OPENING_CITIES` cities - and while the settlement plan has land left to found them on (`in_opening`: on
a small island the opening ends with the land; once the realm has had them it is over for good, however many cities
a war leaves) - two rules hold beside everything else: the builds go cheapest guard first -
it goes scouting - then settlers, city after city (`opening_build`), settlers bought first as urgent; a young city
grows before it builds (`OPENING_GROWTH`) unless it is under attack or building its settler with shields. In the
first `SCOUT_TURNS` turns, while no foreign unit has been seen and no people met, the first military unit explores -
one scout: a second guard stays in its city. When it has been called home to guard a new city and the realm asks for its
land to be explored with nobody out, a guarded city builds the next one before its settler (`_scout_again`), where the scout
is worth more than its turns put the settler off - a yard of three shields or more. An empty city's settler, under way or about to begin, comes before its
guard only while what the city is expected to lose standing empty until the settler is out
(`operations.bare_exposure`: the first guard's cut of the risk curve x the stake x the share of `BARE_RISK_TURNS` x
the menace of the powers met and seen, the unknown's `QUIET_MENACE` where nobody is - barbarians from the huts the
scout opens among it) is less than what putting the guard after the settler saves: the guard's turns put off the next
settler instead of this one, that many turns later (`SETTLER_DELAY_WORTH` at the posture's discount). A settler
nearly done is finished; one just begun waits for the guard. A city held but short of what the evidence asks weighs
its settler the same way (`operations.short_exposure`: one more guard's cut of the risk the evidence stands for - a
war in reach, the blow it struck - x the stake x the share of `BARE_RISK_TURNS`; nothing where there is no evidence),
and a settler bought in the opening is urgent only in a city with no evidence of danger, its worth net of the city's
expected loss on the evidence: a last city at 57 % risk does not buy Settlers. A guard walking out, or the first people met, asks the
build again.

### Governments

What a tile yields depends on the government as well as on the ground (`civilopedia.GOVERNMENT_RULES`): despotism
and anarchy take one from any yield above two, a republic and a democracy add trade, a settler eats more under some.
Every valuation of land counts it - the worth of a site, of a tile in the settlement plan, of an improvement job,
the ranking of the tiles the citizens work, and what a settler saves its city when it retires. Land is valued under
the government the realm is headed for (`planning_government`) - its improvements under a republic where one is
known and the realm is headed for a government without the trade bonus (`land_government`: a road outlasts a
government, and the trade it would bring is what makes the republic pay); the citizens are arranged under the one there is.

### The settlement plan (`settlement.py`)

Where new cities go is decided for the realm as a whole, not settler by settler. The plan hands the tiles of all
radii - own, foreign and planned cities - out best first, each to a city with room for it, and values a set of sites
by what the realm then works, less corruption by distance to the capital. Sites are added by the gain they bring
("lazy greedy") until a new city would add less than a modest city is worth; the spacing of cities follows from the
land, and where the land is ample (`SPACIOUS` sites per contender) no site is planned nearer than `PLAN_SPACING`
moves to any city; where the land race is on, the game's own rule (two) is the limit, every site taken one a rival
does not take. The previous turn's sites are tried
first, so the plan does not wander. The number of settlers wanted is the number of planned sites a settler from the
nearest own city would take, plus the sites the terrain model expects in the unexplored land next to our continents.

A site's gain is its marginal yield: what the realm works with the city against what it works without it. It is
reckoned among the cities whose radius overlaps the site's (within `OVERLAP`), with the tiles every city beyond them
works in the realm's allocation held as they are - a neighbour that gives tiles up to the new city falls back only on
tiles no one works, so a tile shared with a neighbour counts once, for the city that works it. The plan line and each
founding ("FOUNDING at") give the site's marginal yield and its radius tiles of its own against those shared with
other cities (fields `marginal`, `unique`, `shared`).

The floor a site must clear is `MIN_GAIN`; with no city at all it is `FIRST_CITY_GAIN`, and the settler is not kept
waiting for a better site: a capital on tundra beats none.

The game holds 255 cities. In a world of as many "Build New City" stays on the menu, does nothing and says nothing, so the
bot learns it from its own orders: `NO_ROOM_AFTER` foundings that gave no city, with none between them that did, and no
site is planned for `NO_ROOM_TURNS` turns (`bot.note_founding`, `Belief.no_room`). The settlers take up the land's work.
Then one more is tried, for a city razed makes room.

A city works no more tiles than its food feeds, so a site among forests and ocean is worth the few tiles it can feed,
not eight tiles of shields. Before the first city a site counts `CAPITAL_NEAR` less per move from the settler, so
the capital is founded where it stands unless a clearly better place is a move or two off.

**A city founded where raiders are about.** A settler's offer for a site is cut by the threat on its way and at
the site (`safety`). The site is also priced for the
new city's first turns: an empty city is taken by the first raider to come, so the site keeps what is left after
the chance of losing it before its first guard stands in it (`founding_loss`: `FOUND_RATE` per point of the hostile
threat in reach of the site, `Belief.threat`, for each turn it would stand empty - a guard at hand within
`ESCORT_REACH` walking there, else the city's own build, `FOUND_OWN_GUARD` turns; nothing below `FOUND_DANGER`). A
settler then takes another site where this one reads too risky; where it goes on, one spare guard (a defender that is
neither a city's last guard nor a campaign's) is offered the walk to the site (a picket on it, worth the loss it
takes off, against what it leaves) - only where a settler goes this turn: an offer that ranks above the settler's
claim is held until the claim is in, then walks if its guard has not been given another task - and a settler a tile short of the site
holds for its escort where the city founded later is worth more than the chance of losing it empty in the meantime
(`escort_waits`). Nothing is bought for it. A founding-risk log line names each settler's site under threat
(the threat, the turns empty, the chance with and without the escort, the escort, whether the settler holds; and
what the allocation made of it: the settler's claim, the best escort offered and its guard, and what that guard took).

**SuperCities.** Packing cities tightly pays in shields and trade, but a realm of cities that share every tile has
none that can build a wonder, or later a spaceship's module, in a few turns. So the plan asks, of each city and of
each site, what room to grow into is worth there (`super_gain`): its best tiles past the first twelve that no other
city's radius takes, each tier counted for the share of the game left once a city may grow into it (an Aqueduct's
tier after Construction, a Sewer System's after Sanitation; the turns the game has left from the manual's calendar,
`civilopedia.turns_left`). Where that is worth `SUPER_GAIN` a turn the place is a SuperCity: the plan gives it its
whole radius and plans no city inside it. The question is asked anew every turn. A wonder is offered only to the
`WONDER_CITIES` cities best placed for it (`wonders.suited`).

**The great city, and the race for land.** Expansion comes first in the early game, but where the land allows it
one city is kept to grow great from the start: the capital, or one of ours whose land is worth `GREAT_BETTER` times
the capital's (`great_city`). It is a SuperCity in the plan - the first pick of its tiles, so a site that would share
them is worth that much less, and no city inside its radius - and once the realm has `GREAT_FROM_CITIES` cities, or all its land holds, it
builds no opening settlers, a settler or worker from it is worth `GREAT_SETTLER` of one from elsewhere, and its
citizens weigh food `GREAT_FOOD` times (and shields `GREAT_SHIELDS`). Whether the land allows it is the race for it
(`land_room`): the free land on our continents - known tiles outside every city's radius, and the land expected
beyond the explored edge - in sites, shared between us and every people whose cities we have seen there. From
`GREAT_ROOM` sites a contender there is a great city; below it, on a small crowded world, every settler goes to the
land before the others take it.

### The improvement plan (`improvements.py`)

Land improvements are planned for the tiles our cities will work: each city is given its size plus a little growth
of the tiles in its radius, ranked by what they yield once improved (`knowledge.best_developed`: irrigated, or
mined where that is worth more under the weights - hills three shields; a city *site* is valued irrigated, for the
food and trade that grow a city), each tile to one city. Every improvement on
those tiles - irrigation where there is water next to it, a mine, a road where it gives trade - is valued by what it
adds per turn under the weights, after the government's rule, over the turns the tile is worked, discounted from
when the work is done. Settlers take the job with the best value per turn of work and walk; the game's own
automation is never used. A road on a river waits for
Bridge Building; with Refrigeration irrigated land becomes farmland - a job only on the tiles of a city whose build
list shows a Supermarket built (`bot.supermarket_cities`), the one place it gives its half again, and a Supermarket
is valued by the city's farmland and, at `FARMLAND_TO_COME`, its irrigated tiles; with Explosives
engineers transform terrain (`TRANSFORMS`, Grassland to Hills among them), each transform valued with the mine or
irrigation the new terrain takes after it, its turns counted in (`improvements.transformed`). Any worker can change
a terrain with the Irrigate or Mine key where the rules say so (`civilopedia.terrain_changes`: grassland and plains
to forest, forest to plains, swamp and jungle to grassland or forest), ordered by the menu's whole line ("Change to
Forest", `units.terrain_change`) and valued the same way, with the work the new terrain takes after it
(`improvements.changed`): the shields a forest adds against the food it takes, at the city's own weight of food -
`CAPPED_FOOD` of it where the city cannot grow (`bot.capped_cities`: at the Aqueduct's or the Sewer System's size
with one still offered in its build list, so its box throws the surplus away; for every job's food on its tiles),
much where it is small, three times where it starves - so the reckoning plants forest where food is spare and
shields scarce. The changes that take food are jobs while the city's surplus (its
window's last, `bot.LAND_FOOD_FRESH`) covers their loss, spent tile by tile in the order the tiles are claimed, so
the same tiles keep their job from turn to turn: one beyond it would starve the city. The land-work line counts them (`forests`, `changes`, `changing`) and the cities that cannot grow (`capped`). A job on a city's
tiles is discounted at that city's own chance of being kept rather than the posture's rate
(`improvements.city_land_discount`, `bot.land_discounts`): `LAND_SAFE` where nothing is seen threatening it, steeper
by its risk of loss on the evidence (`Standing.risk_seen` spread over `LAND_RISK_TURNS`), never steeper than the
posture's - a line "land discount" counts the cities at either end. What a job adds counts for `improvements.HORIZON`
turns. The fortresses, airbases and links no city works stay at the land's discount. What a further worker costs is reckoned on the clock its jobs' worth is on
(`operations.worker_clock`: the jobs' discounts weighed by their value, never steeper than the posture's).

Which jobs the game offers is the plan's own knowledge, not something it learns from the game's refusals:
`improvements.workable` holds every job to what the Orders menu offers on the tile as we know it - the terrain, what
is built there already (no road where one is, a railroad only on a road and with Railroad known, farmland only on
irrigated land, a change of terrain only to what the key makes of the terrain), water on one of its four sides for
irrigation, a city on the tile (only a transformation there), the
advances known (`Means`) and the worker's kind. The plan takes up no other job, and a worker arriving at its job is
held to the same rule against the tile as it is at that moment (`Strategist.on_unit` reads the world again): a crew
mate's order may have finished the job a moment before - an engineer's road is done the moment it is ordered when
the work on it is nearly complete - or a city been founded on the tile. That worker is given another job without a
word to the game. A job the game refuses although the rule saw it is a warning that the rule is wrong there; the job
is left out of the plan for `BAD_JOB_TURNS`, and the line names everything the menu did offer.

How many workers are built is a question of what one more adds: the allocator forecasts the plan's work over
`FORECAST_TURNS` (`improvements.worker_gains`), shares the jobs out among the workers there are (not the settlers
on their way to found a city) - the crew as a pool that takes the jobs best first, each job started once the crew
has worked off those before it, the other workers half through jobs like them, and one that would end beyond the
forecast counted for the share of it done by then, so that the worth of one more worker moves with its inputs from
turn to turn and falls as the crew grows - and values a further worker by the forecast with it less the forecast without it,
less what it costs to keep, the citizen it takes (`operations.worker_citizen`: a citizen's yield for the turns its city, at the realm's mean size, takes to grow back to its gate, and at least until it has grown the citizen back, `value.regrow_worth`; a worker with nothing to do joins a city for the same worth) and, where the jobs' clock is longer than the posture's, the shields of its build (`operations.worker_build`). The needs carry these
gains, falling, one per further worker. Several settlers can share a job and finish it sooner: the allocator offers
up to three places per job, each worth what that settler adds. The gains follow the situation: food on the tiles of
a city whose food box shrank counts more, and trade while the treasury runs short.

### Needs and the broker (`broker.py`)

What the units could not cover comes out of the allocator as **needs**: defenders missing per city, settlers for free
sites, an explorer, land workers, a ship, and attackers for the campaign. The **production broker** values every
candidate build in a city - the needs plus city improvements by their estimated benefit - and picks the highest value
per shield among the names on the city's build list. It has inertia: the current build gets a margin, and a switch
between a unit and an improvement is charged the stored shields the game takes for it. A city's build is reviewed
when it is new, when it has finished something, when it has a defender missing, when its build no longer answers a
need, and otherwise every `REVIEW_EVERY` turns (`review_due`). Every build carries a *purpose*, and what the other
cities already build for a purpose counts against the need before a city chooses, so that one missing guard is
built once. An attacker under way counts against a city only where its yard puts it out sooner than the city would
(`broker.attack_behind`: the turns to an attacker of `ATTACKER_REF_COST` shields, the box counted, one under way at
`ATTACK_KEEP` of its turns so that a slot changes hands only for a much faster yard), so the campaigns'
attackers go to the fastest yards whatever the order the cities are reviewed in. An attacker under way with shields in
its box, for a campaign still short of attackers and within its walk, stays in the running where a review no longer
offers it (`held_attacker`, the "holds its ... for the campaign" line): at the worth it was ordered at, at most the
campaign's worth per attacker, so it is given up only for a build worth more than the box lost and the campaign's
wait - the campaign's prospect counts every yard on an attacker. A settler under way with shields in its box
stays in the running too where the count of settlers wanted has gone to the other cities' builds: at the best open
site no other city builds for, after its walk, or at what the allocator holds a settler for a site to come
(`Needs.settler_kept`), less the citizen it takes - the allocator's own offers to it as it comes out, so the
box is weighed against the build that would take the yard and one worth less than its break-up is still given up.
A campaign asks the yards for more
than its shortfall (`operation.refill`, the "REFILL" line): a spare `REFILL_SHARE` of its force (one at least) while
it marches or assaults, so the attackers its strikes spend are replaced while the war goes on, and, once it has stood
`STALL_GRACE` turns without coming on, its tagged attackers not beside the city again - they hold its slots and do
not come; the strike gains that price them are read without those attackers and without the spare's worth of the
weakest. The last resort's force is sized by its own estimate and asks for neither.

A build under way is given up for one of another kind only where the new one is worth more a shield with the half box
counted lost, and, but for a guard or a campaign's unit, where taking it first beats taking it after the work under way
(`broker.switch_gain`): the two weighed as an order of builds, each at the turn it stands, less the shields the change
throws away, by which all the yard builds after them is later. What the change throws away (`broker.change_loss`) is the half the
game takes and whatever the box then holds beyond the new build's cost, for the box starts from nothing after any build: so
within a kind too, Settlers a turn from done make way for a cheaper unit only where it is worth that.

When no candidate is worth its shields, the **fallback** holds: a city with nobody in it builds the guard with the
most defence per shield; a city never builds what it cannot finish; a unit nobody needs is not built as a stopgap -
an improvement keeps what the shields are worth, and before coinage a caravan. A unit's box given up for an
improvement or coinage loses half to the game's switch: where a caravan has a wonder or a route to go to, the box
goes into it whole instead - before coinage always, before an improvement where the half lost outweighs the wait
(`broker.keeps_box_in_caravan`, a quarter of a shield for each of the caravan's shields still to make). A treasury
running short (the highest taxes do not cover the costs, `bot.deficit`) takes on no work that costs gold to keep as a
stopgap, nor keeps one begun where ten turns of its upkeep outweigh the half box a switch would lose: coinage comes
first, and before coinage is on the list a caravan on offer, a worker the land has a job for, then the work of least
upkeep. Military works, the Palace and the
Courthouse are never a stopgap: they are worth what the models say or nothing. A Palace is worth something only to a
realm whose capital was taken (the city seen without one on its list is no longer ours, or no city's window lists a
Palace): the corruption its cities'
windows show, less the share each one's distance to the new seat leaves (`broker.palace_trade`, `NO_CAPITAL_REACH`).

**Purchases** weigh every city's build at once (`plan_purchases`): what buying it is worth is the build's value had
now rather than in the turns the city would take (an attacker for a campaign too while a city of ours is at risk:
the guards in danger come first by their urgency), against the price the game asks, times a bar (`hurdle`) that rises
steeply as the gold nears the reserve - kept for a city attacked out of nowhere - and falls below one for a treasury
of many reserves (`IDLE_GOLD`). An improvement is weighed at what it is worth once it stands: its value in the review counts the turns
of its own building, which are what the purchase saves (`BuildChoice.once_done`; a wonder's stays as reviewed). A stopgap
improvement, built because nothing on the list was worth it, is not bought unless it calms a city in disorder. Nothing but a guard in danger is bought below the reserve, and a guard in danger the
treasury falls short of raises the reserve to its price while that is within `SAVE_REACH` of the gold. Where the
turn's net income makes that price up sooner than the city builds the guard, a lesser guard in danger is bought before
it only if its gain beats what the delay costs the one saved for: that guard's gain a turn, for the turns the income
takes to make the lesser one's price up again (`saving_cost`). A build with nothing in
its box yet costs double, so one that is not urgent waits a turn where that is worth it (`worth_waiting`),
unless the city's units take every shield it makes and the box stays empty. A guard in danger waits a turn too where what
that saves is worth more than the danger it would take off in the one turn it comes later (`guard_waits`); its price is then kept from the
other purchases. It never waits with an attacker no treaty binds within two turns of the city or a landing announced beside it, in the
capital, in a yard of the ship's, or two turns running. No guard is bought in a city of one that starves away as the game next goes
through the cities: the famine comes before the box (`gone_before_guard`). The turns are counted at the city's production;
the experiment `CIV2BOT_BUY_BY_NET` (H232, off unless set on) counts them at what its units' keep leaves the yard (`yard_pace`). The
build review weighs the same purchase: an improvement is worth, besides its value, what buying it at once adds by that
reckoning (`bought_now`: the box as the change leaves it, an empty one bought the turn after), against the gold the
turn's earlier reviews have not reckoned on (`SpareGold`) - idle gold switches a city to a science work and buys it. Defence
before offence: nothing is bought for a campaign while a city of ours stands at `UNDER_ATTACK` risk, and such a city
builds for its own defence only; a city with nobody in it is under threat on any evidence at all. A build is bought only for a purpose still there (`purpose_holds`): a caravan for a route or a wonder in reach, an agent for a city to look into, buy or watch, an attacker for a campaign still short of attackers, a bomber for a war that wants one. In an emergency
the guard bought is the one whose defence is worth most against its price at what a gold is worth to a guard then
(`cheapest_adequate`, `guard_gold_worth`: what the gold could buy but the campaign's force, the reserve - kept for
this very purchase - not counted; at least `EMERGENCY_GOLD_FLOOR`; the build changed where another comes out
`EMERGENCY_SWITCH` better), not the best defender whatever it costs. What a guard is worth there is the larger of
what the curve says and what the **duel** says (`Standing.duel_worth`, `fall`): every defender a life against the
assaults of the strongest attacker the city may meet - the strongest a hostile power has shown us within
`ATTACKER_MEMORY` turns, veterans at theirs, else `ERA_ATTACK_SHARE` of our own best - each assault fought as the
game fights (`civilopedia.attack_odds`) against the best defender left, `ASSAULTS_PER_ATTACKER` assaults for each
attacker's worth of evidence, so a strong guard outlasts several assaults and a Warriors in the age of Cannon none
(the evidence is bare attack and the attacker its attack value, times hit points and firepower, so a Howitzer
seen stands for a sixth of an assault; the experiment `CIV2BOT_FRONT_UNITS` (H195, off unless set on) fights the
duel in the attacker's own terms where that attacker is a power's at war with us - the attackers the evidence stands
for, each making up to its moves' fights in a turn at its own combat hit points, firepower and veterancy, every
round by the game's draw (`civilopedia.draw_chance`), a won fight's wear carried into the next and a lost one's into
the defender, the game's AI pressing on after a win only while the combat hit points it has lost are at most 10
for each move it has left, less `AI_PRESS_MARGIN` at firepower one (a player's attacker always) and fighting with each of its one-move attackers beside the city at `AI_ONE_MOVE_SHARE` in a turn
(a player's all of them): the fall it reads is the next enemy phase's, since every decision that weighs it acts
again before the phase after - and against one City Walls do not
stop, the Howitzer, counts the guards without their walls; past `FRONT_STATES` outcomes a guard's wear is read to
`FRONT_WEAR_LEVELS` levels, its chance shared between the two around it: `defence.front_attacker`, `defence.Front`,
`_front_fall`);
and a guard's attack is worth what it may win back, `COUNTER_SHARE` of the stake at risk by its attack against that
attacker (`counter_worth`) - its odds against that attacker's
defence in the open, where its stack dies with it, times what one attacker's worth of assaults fewer takes off the
fall, times the stake. The guards a city asks for (`operations.garrison_slots`) and a guard in its build list are
counted at the better of the curve, where a guard beyond the strongest adds only its `SPARE` share, and the duel
(`Standing.further_worth`: one more life against the assaults, with the guards inside and those already asked for
counted ahead of it), so a city facing attackers that outclass every guard asks for and builds a second and third
guard (a duel-build log line names the cities where the duel asks more than the curve). The duel's assaults there are counted on the city's threat alone (`Standing.danger`:
the attackers on the threat map, the powers at war and those that took a city of ours of late, the alarms - not the
neighbours' latent pressure short of war, `defence.war_pressure_parts`), so a quiet city asks no life more than the
curve does and the ask grows with the threat. Whether a city is under attack - it then builds for its own defence
only (`broker.UNDER_ATTACK` on `Standing.under_attack`) and its guard is bought as an emergency - is read on the
greater of the curve and the duel's fall on the threat (`Standing.danger_seen`). The experiment
`CIV2BOT_FUTILE_GUARD` (H215, on in every match; off only where its variable says so) reads the duel in the attacker's own terms as `CIV2BOT_FRONT_UNITS` does,
but each city against its own front - the strongest attacker of a power at war among the units seen that bear on it
(`defence.front_in_reach`), the realm's strongest only where none does - and a bomber, whose attack ends its turn, at
one fight a turn; it buys a guard in danger as an emergency only where it changes the city's fall: a city held by guards of its own
that falls at least `FUTILE_FALL` likely in the next enemy phase on its threat, and loses less than `FUTILE_DROP` off
that fall with `FUTILE_LOOK` such guards more (`Standing.futile`), asks its guard as any other build, bought where
the fall that guard takes off, times the stake, is worth its price - and so outside the guards in danger the tax
review keeps gold for. A city standing empty is never such a case: anything walks into it. The defensive works are weighed in
the same duel (`Standing.works_worth`): City Walls by what trebling every guard takes off the fall against the strongest attacker
they stop (a ground unit that does not ignore them), a SAM Missile Battery by doubling them against the strongest
aircraft or missile, a Coastal Fortress against the strongest ship - the larger of that and the curve's. A city
standing empty gets its guard first - empty of anyone who holds a city: an attacker that defends less than half as well
as it attacks (Artillery, a Cannon) counts its point of defence in the city's strength but is nobody's guard
(`operations.holds_city`), and a bare city at risk building a campaign's attacker buys its guard in the attacker's
stead where the risk it runs while it waits is worth more than the attacker. One on its way counts as a city's guard
only if it would hold it. A guard bought for a city's defence is bound to that city for twenty turns (`bound_guards`):
standing in it, it leaves for a post, a campaign, another city's garrison, exploring or being broken up
only for more than the city loses without it (`Standing.loss_without`), so the gold that bought the city's risk down stays there while the threat
does; with no place left in the city it holds there (a unit holding inside a city of ours pays no weariness). One
bought for a neighbour ("defender for X") is bound to X, not to the city that paid: on its way it is offered a place
in X of its own, worth what it takes off X's risk, and it counts against the guards X asks for while it walks
there; one built for X is bound to X the same way as it comes out. The place is priced as the purchase was, by
`further_worth` (the risk curve, or the duel where it is more; `CIV2BOT_BOUND_PLACE_DUEL`, H217, set off takes the curve
alone), so that a guard bought at the duel's price for a city that holds one is not
broken up for less as it comes out. A city
without a shield to spare for one more unit's support neither buys nor chooses a unit, except its own first guard.
Where such a city stands empty at risk, the units it supports are offered a release worth the guard it would then
keep (`room_wanted`), and the guard is bought on the room the release makes.
A city the game reported in disorder as the turn began is refused a unit's purchase for the whole turn, calmed or not
(`disorder_at_start`, from the turn's "Civil disorder" news): no gold is planned on its unit, a building it builds
stays buyable, and where it stands empty at risk its guard is bought in a neighbour and walked in
(`relay_candidates`), as for an empty city with no shield to spare.

**Citizens** (`citizens.py`): the game's own arrangement favours food and trade, so after a review - and when a city
has grown or shrunk since its citizens were last put to work, or a tile nobody works has come to give more than one they
work (`land_changed`, read off the map: an improvement finished, a tile seen for the first time or let go by a
neighbour, a new government; once for each such change) - the bot picks
tiles from their terrain and improvements - and a food more at sea in a city with a Harbor - weighting shields up while the city builds a unit, and more where the
build is worth having sooner (`build_shield_worth`: a shield more a turn brings the build's worth forward, spread over
the turns the build then takes; a settler is worth the city at the plan's best site; where the units the city keeps take
every shield it makes, by the worker the realm asks for next - `first_shield_worth` - for no unit is offered such a
yard, and a building at no shield a turn is never built), and food by the growth
it buys (`growth_worth`: a share of the citizen the food box fills to, worth `CITIZEN_YIELD` a turn for
`GROWTH_HORIZON` turns - much in a small city, little in a big one, nothing at a size an aqueduct or a sewer gates;
or, where that is more, the citizen at the price of the one a worker or a settler takes from the city - `value.citizen_worth`, its yield until the city stands at its gate, on the city's land discount - so that a
food in a city of two weighs about twice as much and bare grassland goes before a forest; a Harbor's food is weighed
the same way, the land plan's irrigation (`improvements.jobs`) at the posture's own weight of food, for the citizen it
grows comes only once the box is full, and a city on poor land has little to feed the next one with),
and trades tiles back for food until the city is fed, its settlers' food counted (`eaten`); it tries the arrangement with `cities.evaluate()` and commits it only when the
game's own totals are better. A city of one building a settler instead puts its citizen where the settler comes out
soonest (`settler_tiles`, `settler_turns`): the box to fill to a second citizen and the shields to make, the slower
of the two setting the time - plains over an ocean tile where both feed the same - and the broker counts a settler
from a city of one as waiting the turns its growth takes beyond its shields (`broker.growth_wait`). Where the box would be full
before the city has grown, the game would empty it (`broker.settler_box_lost`). Where one unit fits into the time before that,
and a settler begun after it fills its box no sooner than the city grows, the unit is built first (`broker.unit_first`): one a
settler, never two (`UnitFirst`), and only a unit the city keeps for nothing. Where a box is about to be full too soon, the yard turns that turn to a
unit dear enough to keep the shields until the city has grown (`broker.box_holder`) and back to the settler then, or, with none,
to the best other build. A larger city whose food box would be under nothing the turn its settler stands there neither builds nor buys one: the
game disbands the settler as it next goes through the cities (`broker.settler_starved`; under a republic, where a settler eats two
food, a city of two on plains with an empty box). A city the game reports **in disorder** is calmed the way a player does it: workers
are taken off the least valuable tiles one at a time, becoming entertainers, until the Happy panel's reckoning
(`CityDetail.happiness`) says the city is at peace - under a democracy with a citizen to spare, since the mood is
reckoned again at the turn's end with the units out. Once it stays at peace without them they go back to work;
entertainers no tile takes back are given a trade (`employ`). A calm that would starve the city away is priced
against its remedies (`calm_prices`): the city, the luxury steps its own luxuries need to reach peace
(`mood.steps_to_peace`, read off the window at the rate in force; none without such a read, or where no rate to the
ceiling gives a city of one a citizen - and where steps raised showed the path longer than first read, the whole path
is remembered for `CALM_PATH_TURNS` at the same rate and size), the calming work bought, and the disorder left.
A work chosen for its purchase is bought as an emergency, before the guards and below the reserve, its gain the
disorder it ends; the look at the moods before the turn ends offers no purchase, since no purchase round follows it;
outside a democracy a city left so does not count among the riots that raise the realm's rate. A disorder that lasts
- a city left so the turn before too - is priced over `LASTING_HOLD` turns, its calming work's purchase priced from the
whole treasury, and the city turned to its calming work under any government; a log line names each such
city.

**Wonders** (`wonders.py`) are valued by what each does according to the Civilopedia, in the common currency, plus
the score a wonder brings, from the turn the city's own production would finish it. What Adam Smith's Trading Co.
saves is the bill for our buildings of one gold, read from the trade advisor every `UPKEEP_EVERY` turns. Darwin's
Voyage is two advances at the price one has in a trade (`_advance_research`), which grows with those known. "Expires
with" is read from the rules, and what matters is the turns until we are likely to hold that advance. Another people's advance ends a wonder
as well: the Science Advisor's word that one is over (`WonderExpired`) is kept (`wonders_ended`, over a restart too),
and from then on it is worth nothing, in our yards and in a foreign city. The game says it of the wonders its players
hold, not of an AI people's; there the bot goes by our own advances. An effect in every city is worth more
to a realm that is still growing: growth enters as a smaller discount, measured from the realm's own totals and
capped. A wonder with shields in it is kept, and when another people is nearly done with the same wonder
(`WonderProgress`) the city switches to another wonder, where the shields keep their worth. **Caravans** add their
shields to a wonder (`p.units.deliver`); a city on the same continent builds one when that shield, less the walk,
is worth more than its own best build.

**The tax rates** are reviewed every `RATES_EVERY` turns by what each option is worth, found with `realm.evaluate()`:
its net gold a turn at what a gold is worth (`broker.gold_worth`: the best gain per gold among the builds the turn's
purchases left unbought, `GOLD_WORTH_MAX` below the reserve) against its beakers at what science is worth (the
trade's weight, more as the space race presses - until every part of the ship can be built, when the race's
press goes to the gold, which buys the parts - and only `FUTURE_TECH_SHARE` of it once Future Technology is all
that is left to research, `research_left`, which also scales the science works' worth in the build review; near the
game's end only the part of it that the next advance has time to yield, `value.beaker_lasts`), the gold worth less the more the option piles up (the treasury
`RATES_LOOK` turns on, against `IDLE_GOLD` reserves, `broker.treasury_damping`). While the cities make less than
`ROUNDED_TRADE` trade each on average, an option's beakers are the trade its income leaves, read off the tax window
(`bot.beakers_shown`): the game splits each city's trade by itself, the taxes first, so a city of one trade makes no
beaker at 50 % science and one at 60 %. In a larger realm a point of the rate is worth what the present rate's points
make (`science_per_point`), each city's window taken at the rates it was read under (`bot.rates_read`, as in the government's
reckoning of what the buildings make of the trade). (The switch `CIV2BOT_RATES_AS_SHOWN`, H219, turns the reading off for a comparison.) The worth of gold is smoothed (`GOLD_WORTH_SMOOTHING`), the
rates in force stay unless another option scores `RATES_MARGIN` better, and a treasury above twice its reserve may
run a deficit of `DEFICIT_TURNS`. The experiment `CIV2BOT_GUARD_GOLD` (H214, on in every match; off only where its variable says so) counts the reserve and the price of
every guard in danger left unbought (`broker.danger_gold`: the purchases buy each one the treasury can pay for, worth
its price or not) as gold that is spent or kept, not piled up idle: the net that makes it up within `RATES_LOOK`
turns counts undamped, and while those guards lack gold the rates in force keep no margin. The ship's parts
have a claim of their own on the taxes: while the yards alone bind the landing (`bot.ship_asks`), each option is read by
the turns until the last missing part stands, every part in its own yard and its shortfall bought from the option's net
(`space.paid_turns`). The turns saved against the rates in force are worth what the landing they bring forward is
(`Race.moved_worth`), and the gold the parts take is not counted as piling up; the peace plan's price for the luxury is left as it is. The open race (`bot.observe_race`, `space.Race`) - a rival's ship launched or
expected from its Spaceships report, the leading people whose ship is not seen read from its advances
(`bot.rival_prior`; a ship whose pace is not yet measured, read at `PACE_FLOOR`, leaves its people's prior and the
AI's measured race, `space.unseen_landing`, standing beside it - `berserk.paced`), or, with none of these, the game's
end as the rival (`space.clock_landing`: the race
is open to us from `RACE_LEAD` advances before Space Flight) - prices a turn our landing moves ahead at the chance of landing first it buys times
the whole ship at `PART_VALUE` (before any city can build a part, our landing is the advances' and the Apollo
Program's wait - the best producer's shields, or once a city builds it its box's measured growth with the caravans
and the gold, `bot.apollo_turns` - then every city that has a Factory (its build list offers none, `bot.factory_split`) and the
`YARDS_TO_COME` best producers of the rest with one, `space.arrival_to_come`; once yards exist,
each part is built whole in one of them, the treasury buying the dearest it covers - `space.schedule_turns`: a module
of 320 shields in a city of 14 a turn is 23 turns however many yards there are). A
Factory in a city the landing counts on is worth its share of the landing (`Race.yard_worth`, `race_yard` in the
broker: the yards' whole worth spread over them, since each alone moves a landing well before the clock by nothing)
and, once yards exist, a Factory or a Power Plant what its part shields move the landing (`Race.shield_worth`). The Apollo Program, the gate to
the race, is planned in the best producer at a part's worth a shield only where the landing it opens is worth its
shields at that price (`space.gate_opens` on the race read: a Program of 66-100 turns in a 6-9 shield city opens no
race); elsewhere it is a wonder like any other. A rival's expected landing jumps by 20-500 years from one reading of
its report to the next; it is read as a band - the
median of its last `RIVAL_READINGS` distinct readings, half their range the years either way (`berserk.rival_band`,
`first_chance`'s `theirs_sigma`; 0 for a launched ship or the clock) - so that the program's wait, the race's prices
and a last resort's begin and end do not flip on one swing. An Offshore Platform is worth a shield on each ocean tile the city works (`broker.ocean_worked`: its ocean share of the radius times its size), a quarter more where a Factory stands. Outside the race a Factory is worth a quarter of the city's shields as the city grows over the work's years, the plant's step it opens at `PLANT_STEP_SHARE` of the plant's net gain, less the smoke of the shields beyond twenty and its upkeep (`broker.factory_gain`). **Contentment as a quantity** (`mood.py`): a city riots when its unhappy citizens
outnumber the happy ones, so a city's *margin* is the one number that matters, and the Happy panel gives it with
the reasons. `plan_peace` chooses the cheapest of the luxury rate and entertainers for the realm - the rate's cost
in trade against the entertainers' tiles (`STARVING_ENTERTAINER` times the tile where the city cannot spare its
food: the box runs down and a citizen goes with it), a price on moving the rate so that it does not swing, and a city's whole
output where it stays short even so - for the margin each city needs (none at peace; one more under a republic or a
democracy; one more while it grows a citizen a turn). Under a democracy a city left short pays a penalty for each
step it is short. The steps a city lacks only because
its food carries no further entertainer are entertainers at a famine's price (`mood.FAMINE_TILES` of its tile, never in
a city under `FAMINE_MIN_SIZE`; `mood.peace_at`) rather than its riot, and `secure_peace` makes them; a log line
gives the plan's rate with them and without. A point of trade the plan takes is priced at what the rates review reads it worth instead of the trade's weight (`mood.trade_point_worth`, read by `review_rates` from the rates it sets): the science it would be where the taxes stand at the government's ceiling, the gold where the science does, else the better of the two - so a riot in two small cities is set against the research the luxury would cost; a log line gives the rate on both pricings. While the open race waits on the ship's part advances (`research_bound`, `bot.race_science`), a beaker carries the landing turns it brings (`space.Race.beaker_worth`) in the rates review, and the research choice weighs the missing part advances by the landing turns their research brings (`race_research_turn`); the peace plan prices its luxury by the trade point above, without the race's price. The plan reads only the windows seen within `MOOD_FRESH` turns under the government in force (`mood.current`): after a revolution every city's window is read again before the rate comes down, since a window read under another government counts that government's unhappiness. Under Fundamentalism no citizen is ever unhappy: the rate's steps only make content citizens happy, so a window read there never falls below the margin at a lower rate (`CityMood.never_unhappy`) and the plan needs no luxury. A calming work in a city that holds the luxury rate up - short at the floor rate - is worth at least its share of what a step more in every such city saves the realm by the plan (`mood.programme_relief`), where its own relief (`mood.work_relief`) reads nothing because dozens of others hold the rate as well - up to `broker.PROGRAMME_UPKEEP_CAP` times the work's upkeep, so the share pays the work's keep and as much again; a log line gives both. No Cathedral is built while Michelangelo's Chapel is ours: it counts as one in every city (`without_redundant`). Under a democracy a Courthouse is a calming step besides its corruption: it makes a content citizen happy, against any unhappiness in the city, the units' in the field too. **Martial law** is the pointed remedy for one city where the government has it (`MARTIAL_LAW`:
anarchy, despotism, monarchy, Communism at two citizens a unit; `MARTIAL_UNITS` at most): `martial_law` prices each
unit standing in a city over `MARTIAL_TURNS`, the units inside first - each by the citizens it holds content, the steps
the city would need without it (an entertainer while one can be fed, else a share of the riot), so that a city of one
in disorder under a monarchy keeps the guard that cures it - and a further unit by the entertainers it frees and the
riot it ends; the allocator adds each place's worth to the guard's place of the same rank and offers the places beyond
the guards' on their own, to defenders and attackers alike (never a reason to build one). Under a
republic or a democracy it is the other way round: a unit in the field makes its home city unhappy (the Happy
panel's unit row, `CityMood.from_units`), and `weariness` prices a turn of it - an entertainer where the city is
short of its margin, the riot it cannot prevent, `WEARY_CALM` of an entertainer where it is not - which the
allocator takes off any task away from our cities over `WEARY_TURNS` and offers as a place in the nearest city
(H136: a republic's city is charged only for a unit out beyond its first - `weariness_out` for a unit out now).
The experiment `CIV2BOT_WEARY_BY_PLAN` (H213, off unless set on) charges such a unit at least what its city's discontent
costs the realm by the peace plan's own reckoning (`mood.unit_out_cost`, `bot.weary_by_plan`): the plan's cost with
the city's margin lowered by the unit's citizens, less its cost as it stands - for a unit out now, what bringing it
home saves. Under a democracy a city the plan would leave short is the government's fall, so the plan carries it with
the whole realm's luxury rate, a price an entertainer's tile does not come near.
A ship that can attack is such a unit at sea (`weary`): it is offered the nearest port of ours on its waters
(`home_port`, a hold there), and a city prices one built to explore the sea less that charge
(`Needs.weary_away`) - the hull that costs no mood is built where there is one, none where the exploring is not
worth the mood. The margin for the task a unit already has is by the size of its worth, so a task worth less than
nothing is kept by it as any other is.
Under martial law `calming_worth` also counts each citizen martial law holds content at `held_worth`: the better
government (a republic, a democracy) the realm would be worth a turn without the luxuries it needs, against the one it
has, shared out over every such citizen - so the temples that bring that government nearer are built under a
monarchy too. `calming_worth` prices a temple or a colosseum by the steps
the city will be short at the rate in force - and the work is worth at least what the peace plan saves a turn with
its steps taken over (`work_relief`, `bot.work_relief`: the plan's cost less its cost with the city's margin raised
by them): the rate a city short at every lower rate carries for the whole realm, which the steps short at that rate
never read (b641's democracy at 60 % for "4 short even so" at 0 %, its Temples worth nothing). **Celebrations grow the cities** (`rapture.py`): under a republic or a democracy a
celebrating city grows by one every turn while it has food to spare, so the realm celebrates in bursts when it
builds or expands at peace with gold above its reserve, where a burst is worth its cost (`burst_worth`: the citizens
the cities that stand to grow would gain, counted where the rate reaches the city by its mood as last read -
`reaches`: half its citizens happy at the rate - and `CELEBRATE_ODDS` of the cities whose mood is not known, each
worth `value.citizen_worth`, against the luxury rate's share of the realm's trade for the burst - only the share beyond the rate the peace alone takes, which the rates review sets either way, and the cities counted at the higher of the two rates), reading the game's own `Celebration` notices to see whether
the rate reached the cities; the luxuries come down in steps afterwards, and after riots each step is held
`RIOT_HOLD` turns - except under Fundamentalism, where no citizen is ever unhappy and the riots' rate goes at once.

**Trade routes** (`trade.py`). A route pays twice: gold when the caravan arrives and trade to both cities every
turn after, both weighed in the common currency by the formula players worked out for Civ2 (distance, the two
cities' trade, another continent, a demanded good, Railroad and Flight). A caravan is loaded with the goods most of
the cities whose demands we have read ask for (`choose_goods`: our own from the Info panels, foreign ones from
`CityDemands`); every city with room for another route weighs a caravan for its best route against its other
builds, and a caravan with no wonder to carry to is offered the routes worth most from its home city.
The experiment `CIV2BOT_ROUTES_AS_PAID` (H238, off unless set on) orders those cities by what the game pays (`trade.as_paid`:
the payment in gold and as many beakers, our cities' trade as their windows show it, the whole arrows the rounding leaves, the pace
caravans keep on the roads); what the cities build caravans for, and a caravan's choice between a city and a wonder, stay as they are.

### The ferry (`ferry.py`)

The transports are allocated each turn as every unit is (`conduct_ferry`, `transport_missions`): the missions worth
most now - a war's force to land, settlers with no site at home for the best sites overseas, an idle agent for a
beachhead, a defender to spare for a city of ours across the sea short of defence (worth the risk it takes off there)
- each valued in one currency, the present worth (a war ferry - for a campaign across the sea while it marches, the
slot's or one beside it, each with its own mission of the force at its own port (`bot.war_operations`) - at its target's worth, `war_ferry_worth`: the campaign decides by its net value whether it goes on, the
ferry only whether this voyage is the way, so a ferry is not ended "worth nothing" while its campaign is kept - and
each ship at its own part in the campaign, `bot.war_lift` / `ferry.WarLift`: the target's worth at the campaign's odds
times the share of the force it wants that this lift brings beyond what the other war ferries carry and the attackers
ashore for it, so a ship beyond the force the campaign needs is offered nothing for it; the "FERRY reassigned" line
gives each side's parts), and
every free ship given the best it can serve; several ferries
run at once. A ship gathering with nobody aboard yet is taken for another mission worth `FERRY_MARGIN` more - except a
war ferry gathering at an overseas campaign's staging port for its target (`war_ferry_committed`): that ship waits
for its force, is not offered to other missions, and is kept while its plan fails for a turn. A ferry
runs in stages: GATHER (the ship waits beside a port, the passengers on its land walk there and board - not one
that cannot fight and has foreign units or cities across every way there, `Belief.walled_off`, nor one refused a way
there lately; the ship at its pickup skips its turn rather than sleeps, so the game brings it up each turn, waits
while its last passengers stand beside it to step on, and sails the turn they are aboard - `bot.board_and_sail`,
`ferry.boarded`, `ferry.boarding_now` - not a night later), SAIL, LAND (the
passengers step ashore and the allocator takes them up again; never onto a tile a foreign city or unit holds, which the game refuses from a ship). The ferry's units are reserved from the allocator while
it runs, each with the task it is carried for and the ferry's leg (`ferry.tasks`). A ferry carries its purpose - a colony, a beachhead, a war - and has no clock: each turn its target is
valued again (`reconsider_ferry`), with what the crossing risks (`risk`: the attack able to reach the landing next
turn, `LANDING_RISK`, hostile warships seen near the crossing, `SEA_RISK`, and ships of ours sunk
near it lately - under way, and a war ferry's empty ship lost on its way to the pickup (`note_sinking`) -
`Belief.sunk_keep`: `SUNK_RISK` each, faded `SUNK_FADE` a turn, which also weighs the landing chosen
and an overseas campaign's worth; the ship's own empty way to the pickup is weighed the same way, `sea_keep`, when a
ship is chosen), and the ferry is turned - gathering,
or at sea from where its ship is (`redirect`), to another landing or another target of its kind - where that is worth
`FERRY_MARGIN` more, or planned anew where its own plan no longer holds - a gathering ferry's riders are sent to
another port only where the plan from there beats the best plan from the port they walk to by `FERRY_MARGIN`
(`_gather_port_kept`, "FERRY port kept"); it ends where no target is worth anything
now or no plan reaches one ("FERRY over" says which), or where its way is shut (`STALL_TURNS` without
coming nearer); whoever else is aboard goes ashore with it, and the landing ends only when every one of them is ashore. A ship left with men aboard and no ferry (its own ended at
sea) takes them home (`ferry.home`, purpose `home`): to the nearest city of ours on its seas, worth `HOME_WORTH`, so any
mission planned for the ship takes it over. A trireme's ferry goes only where its way along the coast leads - none is needed where the pickup and the landing share one water tile. A scout is lifted to the best frontier of each land (`operations.overseas_frontiers`; the one it sails for keeps its own worth beside its land's best), and to no land where another stands (`scouting_targets`). **Colonies**: as the sites left at home fall
below `SEA_SITES` and good sites lie overseas, the cities build settlers for a colony (`COLONISTS` at a time, as many
of them as the land at home falls short, and a ship with a hold if there is none) for the continents its riders
cannot walk to (`colony_lands`: a land where a unit of ours stands is still overseas to them), each ferry to a site
no nearer than `SITE_SPACING` to another colony ferry's target; a war or a spaceship does not stop
it. For the settlers that stand, and for Map
Making's weight in the research, a site no city of ours has a way to - foreign units or their zones of control across them all - is none
(`sites_at_home`): they are not kept at home for it. A worker on land with no such site left is a colonist only when idle or at a task worth less than founding the best
site abroad (`_colonists_free`, a "COLONISTS" line where any is kept at home), and a colony ferry takes no more riders
than the sites its target counts (`plan_to`'s `seats`, `_colony_seats`).

**The convoy (`convoy.py`).** A war ferry's ship sails with an escort where one pays. On the sea a stack defends with
the unit the attacker is least likely to beat, and where that one loses every unit on the tile dies with it
(`civilopedia.best_defender`, `whole_stack_dies`). `convoy.raiders` reads who threatens a crossing: the hostile armed
ships and aircraft seen within `RAIDER_REACH` of its straight line (`route`, points `RAIDER_REACH` apart) in the last `RAIDER_TURNS`, by hostility,
faded `RAIDER_FADE` a turn - or, where none was seen there but ships of ours were sunk near it, those seen anywhere in
those turns. `sunk_chance` is the weighted chance one of them beats the stack's best defender at sea by the game's
combat odds (`civilopedia.fight`), and `escort_ratio` the share of a lone ship's loss the ship stacked with the escort
still suffers, times the longer crossing where the escort is slower (the stack sails at its pace). An escort of a kind
is worth (`offer`) the cargo and ship it saves over the lifts - (cargo + ship) x the crossing's loss alone (`route_loss`: the raiders'
attack at `SEA_RISK` a point and the sinkings near it, at least 1 - `sea_keep`) x (1 - ratio) - less its own cost lost with the stack where it loses (cost x loss x ratio) and
`ESCORT_SERVICE` turns of a shield's keep; `best_offer` takes the warship (a ship that fights and carries nobody, not
bound to the coast) whose worth nets most over its price, or none. The build side (`bot.escort_needs`): each campaign
across the sea gathering or marching with no escort under way from its port and no warship of ours within
`JOIN_TURNS` of it, whose best offer nets anything (the cargo a lift's places at `ATTACKER_REF_COST`, the lifts its
force over the places), asks for one (`Needs.escorts`, the kind and worth of the crossing that pays most); a port on
those seas is offered it as `Purpose.ESCORT`, a campaign build. The ESCORT line says each crossing's reckoning once a
turn ("ESCORT wanted / not wanted for the crossing to ..."). The tactics (`bot.conduct_convoys`): each war ferry
gathering or sailing whose crossing loses anything is given the free warship on its seas within `JOIN_TURNS` that
leaves least of the loss ("ESCORT joins ferry #N"); from then the warship's task is `TaskKind.CONVOY` with the ship -
it sails to the ship's tile and skips its turn there, so it comes up each turn to follow. Asked while the ship may
still move this turn (sailing short of its drop-off, on its way to the pickup, or at the pickup with riders stepping
on) it is put to Wait (`bot.convoy_leg`), and the game brings it up again once the ship has moved, so the two end the
turn stacked. Its task is aimed at the ship's tile at every turn's start and on every ask; an escort away from its
ship on orders the game carries on by itself - a Go To set for an earlier turn's tile, Sleep or Fortify - does not
ask, so the unit loop wakes it (`convoy.lags`, "ESCORT woken to follow ferry #N"), and the escorts come right after
the ferries' units in the loop's queue, ahead of the budget's end. The escort is released when the ferry lands or ends ("ESCORT released"), and said lost when it is gone
("ESCORT lost", with the ship or alone); the ferry's stage, sail and sinking lines say whether it was escorted. A
crossing with an escort under way prices its lifts at the escorted loss: `Belief.convoyed` (the ferry's port and
pickup → the ratio) scales the loss in `sea_keep` and `sunk_keep` for crossings starting within `CUT_REACH`, so a
ferry's worth and an overseas campaign's read the lower loss. Without an escort that pays, the crossing is priced
unescorted.

The crossing's escort kind is steady (`convoy.steady_kind`): the kind wanted last for a crossing stays while it nets
anything, unless another nets `KIND_MARGIN` more over its price; and any warship under way in a yard answers the
escort want whatever kind is read best that turn (the broker counts it as `Purpose.ESCORT`, keeps it needed and its
box), so one crossing's want is filled once and a raider mix that moves does not turn the yards away. A yard with a
warship in its box is offered that kind, not the one read best. The escort goes to the ports that deliver one soonest:
the offer is discounted over the yard's turns to put it at the nearest crossing's port (`broker.escort_turns`: its
build left and the sail, `Needs.escort_ports`), and an escort under way in a slower yard holds no slot against a
faster port (`broker.escort_behind`, as `attack_behind` gives the attackers; one under way is reckoned at
`ESCORT_KEEP` of its turns). Waiting for the
escort is priced (`bot.escort_holds`): a war ferry gathering with no escort beside its ship holds in its port - the
ship waits inside the city (`Ferry.held`; `ferry.tasks` gives it the port, not the pickup, and `ferry.advance` does not
sail it loaded from there) - for an escort due within `ESCORT_DUE` turns (the joined escort's sail to the ship, or a
yard's warship: its build left and its sail to the port), where what sailing escorted saves (`convoy.escort_saved`:
(cargo + ship) x the loss alone x (1 - ratio)) beats the campaign's delay over the wait (`operation.delay_cost_of` on
the target's worth, the riders' keep a turn waited) plus the nuclear strikes a turn on the loaded stack waiting in
port (`convoy.hold_strike`: the ship and its riders x the chance of a strike within the turn at `air.stack_strike_rate`
on the port, none where an SDI Defense covers it - a loaded ship waiting in port with its escort is what the strikes go
for), for at most `HOLD_MAX` turns. Each gathering turn says it: "FERRY #N holds in ... for its escort, ... due in D:
saved X vs delay Y" (with "(Z of it nuclear strikes in port at R a turn)" where they count) or "FERRY #N sails
unescorted (...): saved X vs delay Y". An escort under way is bought on the same reckoning (`convoy.buy_gain`: the ferry's best of holding or sailing
alone with the escort due next turn over the same at the yard's pace), as the purchase's gain.

The crossing itself is under the nuclear strikes as a stack in port is: `convoy.crossing_strike` is the chance of a
strike on the loaded stack over the crossing's turns at sea (1 - e^-(rate x turns), the rate `air.route_strike_rate`,
`air.stack_strike_rate`'s mean along the crossing's points). A ferry's plan keeps (1 - that) of its worth, and an
escort's offer (`convoy.offer`) saves nothing of what the strike takes and loses the escort with the stack in it - the
"ESCORT wanted" line says "nuclear strike on the way S".

A campaign's prospect across the sea reads the same crossing. In `berserk.force`, each lift of the force shipped
over keeps `berserk.crossing_keep` of its riders: `ferry.sea_keep` (hostile warships seen near the crossing, ships of
ours sunk near it lately) x (1 - `convoy.crossing_strike`). Only as many riders as are expected to land are counted
in the strike, the soonest first. The shields expected lost on the way (`Force.at_sea`) are charged to each assault
that waits for those lifts (`operation.decide`'s `sea`). A target whose lifts die on the way therefore loses the
slot to a land target or to waiting, by the reckoning the ferry itself sails by. The "PROSPECT crossing" line gives
the keep, the turns at sea, the riders sailing and the shields expected lost, and the force's account adds "a lift
keeps K".

**The road network.** Every two of our cities on one landmass within `LINK_REACH` tiles are linked (`links`): the
route that takes the least work to complete. The link is worth what it adds to the two cities' defence (a
neighbour's strength counts `REINFORCE` per move away, and the link cuts the moves), `LINK_WORTH` a turn for a whole
garrison brought to the door, more while a war is on. A road that joins our network to a foreign one
(`Belief.joins_foreign`) is not built unless one of our cities stands beside the junction and holds it.

### Defence in numbers (`defence.py`)

How much defence a city should have is three numbers, all in the same currency as every other decision.

**Pressure** (`standings`) is what could come - never nothing: every remembered foreign unit contributes what it could bring to bear
on the city (`belief.threat_terms`), shared between the cities within reach - the nearest taking the largest share,
so neighbours are flypaper and a barrier; Paratroopers in a city of theirs or on an airbase stand a move from every
tile within `PARADROP_REACH` (`Belief.reach_distance`: a drop this turn, the attack the next) - plus a share for what we have not seen (`UNSEEN`; more on the coast once
raiders take to sea, and the more barbarians have been seen about of late, `HORDES_SCALE`), a city's exposure to
the means its enemies may have of coming unseen (`exposure`: a railroad from a hostile city on its continent within
`RAIL_REACH`, paratroopers from one within `PARA_REACH`, bombers within `AIR_REACH`, marines on the coast within
`LANDING_REACH` - each by the era's advances, judged by our own, or in full where the units have been seen, and by
the nearest such people's hostility; for the posture, the means of those at war with us count as evidence), the pressure of the
neighbours' cities (`war_pressure`: `AT_WAR` for a power at war with us, and `LATENT` for every other, by its
hostility - its record included - by the army of its we have seen about, by the city's size, and by our rank in
Military Service, `WEAK_PER_RANK`: the garrisons are sized for the day a treaty is broken, not for the peace; a power
at war with no city in reach weighs instead from the tile where it last took a city of ours, `Belief.blows`, fading
`RAID_FADE` a turn - its army was there, and it did not go home), and a
warning the game gives in words (`LANDING` for `LANDING_TURNS` after "Barbarian raiding party lands near ...", and
on every coastal city the landings announced over `RAID_MEMORY` turns, `sea_raid`). A city that
stands empty is a different thing from a weakly held one: the first unit through the gate buys more than its own
defence value (`PRESENCE`), the second only what it brings, which is why a garrison of one is the usual answer; the
need is counted as though the city stood empty (`wanted`), the guards inside claiming the first places.

**Strength** is what stands there: each defender's defence value times the ground, the walls, fortification and
veteran status, less its wounds; the strongest counts in full and the others for a share; neighbouring cities add
their strength discounted by the walk over the known roads (`Belief.city_travel`). **At stake** is what is lost
with the city, growing with its size; the capital's also carries our spaceship, which the game destroys with it,
launched or not (`ship_at_stake`: its parts built at `PART_VALUE` a shield times the chance of landing first, the
whole of them once launched) - in the guards, works and war costs, not in the posture's share of the realm.

From these comes the risk of losing the city, `need / (need + strength + support)`, and from the risk the worth of
more defence: the risk it takes away, times what is at stake (`Standing.worth`). That number decides everything
defensive - how many guards a city asks for (as many as bring more than `GARRISON_FLOOR`, and never none; against a
force seen before the city, up to `MAX_GARRISON`), which guard to build (value per shield), whether City Walls or
Barracks are worth their shields, and whether marching a unit across the realm is worth more than what it would do
where it is. The realm turns to its defence when the **sum** is heavy (`realm_risk`: the loss expected on the
evidence, `expected_loss`, as a share of the realm's value). One place is outside the
arithmetic: the first - every city asks for at least one guard, the first place is worth at least
`FIRST_GUARD_WORTH`, and a city nobody guards builds its guard before anything else. A siege engine is offered only
that first place. A campaign takes a city's last guard only where it is worth more than the danger left behind: the
city's risk empty against its risk held, times what it is worth - seldom, but a defender beside an enemy city emptied
by the assaults, with no other threat known, may take it. Who guards a city is one question with one answer
(`guarded`): a guard inside, or one given the garrison and no more than `GUARD_EN_ROUTE` tiles off (one step,
`GUARD_AT_GATE`, for a city at risk on the evidence) with a way in that the zones of control allow as we see them
(`gets_in`: from two tiles off, a free tile between that it may step onto - a step from beside a rival's unit to
beside one is refused, a step into a city never); a unit inside takes its garrison from one still on its way
(`IN_PLACE_BONUS`). The realm's **danger**, which decides whether it
goes over to defending, leaves out the powers bound to us by a treaty; the garrisons still count their units a
little (`Belief.wariness`, from the ledger below).

**Guard posts.** Beyond a garrison in each city the bot holds ground: where a threat is on its way to a city, the
plan looks at the tiles in front of it and picks the one worth standing on (the ground helps the defender, it is
narrow, our cities work the fields behind it). A defender sent there fortifies and, through the zone of control,
keeps raiders from walking past; once Construction is known a fortress under the guard is a job of the improvement
plan, worth `FORTRESS_SHARE` of the post's worth for the share of the last `POST_MEMORY` turns the post has stood
(`improvements.post_presence`: most posts come and go with the threat map within a few turns); the land-work line
counts the fortress jobs open (`fortresses`), the workers on one (`fortifying`) and their worth (`fortress_value`). A post is worth at most what the city behind it stands to lose (`Standing.exposure`), and a city's last guard -
inside it, or already out on its post while nobody holds the city - takes a post or a campaign only for more than the
city's loss standing empty (`Standing.leave_loss`: the risk of the empty city, which no neighbour's support lowers,
against the risk with the guard inside, times the stake); its own city's post is worth no more to it than that, so it
holds the city from inside. Where several guards of a city go out the same turn, the one that turns out the last to go
is charged the city standing bare against it alone inside (`Standing.gate_loss`) and its offer comes back at that value
in the allocation's order. Another city's garrison charges it nothing: a last guard
walks to a neighbour's empty gate at no cost (charging it there too leaves more cities fallen empty). A city nobody holds is held from its gate first: any guard
that could hold it is offered its first place at that same loss (`Standing.gate_loss`) - a guard bought there appears
only after the other peoples have moved - and the post in front of it at no more than that, less the loss, so the
gate is taken before the post. The settlement plan values a site's own tile with a defence term weighted by how exposed the place is
(`belief.exposure`): a border city goes on the hill, a city in the heartland on the grass.

### The space program (`space.py`)

The Apollo Program is the gate: no part can be built before someone has it. While nobody has it and we can build it,
with `APOLLO_LEFT` turns of the game left for a ship begun after it, it is the first part of the ship (`apollo_plan`):
our most productive city builds it at a part's worth a shield (`space.PART_VALUE`), so caravans help it; the
treasury buys it for the landing it brings forward (`space.Race.program_worth`: the turns its own build adds to our
landing beyond the advances' wait, at the race's stake - nothing while the advances bind). Elsewhere its worth grows with the race's urgency (`wonders.APOLLO_SHARE`,
`APOLLO_RACE` times `space_urgency`, the same urgency the research plan weighs the space advances by). Once the race is open to us - the Apollo Program built by anyone, the A.D. years, a Factory in
the city - the ship comes before everything but the survival of a city (under bloodlust there is no race: no city's list offers a part, and the gold the ship would want is not kept back). The rules of Civ2's ships are the game's: the
mass is 100 tons a structural, 400 a component and 1600 a module; the flight takes mass · 5.6 / F years, where F
grows with the complete component pairs; the frame must hold what is built - 15 structurals for one module set and
up to three component pairs, up to 39 for four sets. So the program builds exactly a **design**: whole module sets,
whole component pairs, and the structurals the table asks for. The design is the one that arrives soonest
(`choose_design`): the turns to build it against what our cities with a Factory make and the treasury can buy, plus
the turns it flies. Against a rival's ship the race is judged by the pace ours has actually grown at (`ship_pace`,
`measured_pace` over `PACE_WINDOW` turns while the program runs): the yards' nominal shields overstate it, a part
takes a city's whole box and the cities build other things too. Outpaced by less than `LOST_BY_YEARS` the program
builds on - the estimates are noisy both ways - and by less than twice that where no last resort pays against the very
people ahead (`resort_on_lead`), for then the ship is the one chance left; by more, it stands down and the treasury goes elsewhere. A last resort runs beside the program: the yards
keep building parts while the rest of the realm's capacity goes to the force. It is held, and measured each turn against what the game has left (`Deadline`): it gives way to a faster design
only one landing `DESIGN_HOLD_TURNS` sooner, the shields already in the yards' boxes counted (`space.boxed`); when it no
longer lands in time, the design from the ship as it stands that still does takes its place; when none does, the
program stands down. While the race is coming the treasury keeps `SPACE_RESERVE`. Every part still missing is given
to one city that can build it - a part under way stays in its yard unless a free city would finish it, and with it
the ship, `REASSIGN_MARGIN` turns sooner or more for what the change loses (`space.by_finish`, priced by what a turn
sooner is worth) - and the plan holds against everything the build review would otherwise weigh -
not a war lost elsewhere in the realm. A yard in danger itself prices its part against the defender it would build
instead (`space.part_or_guard`): the part claims its share of the landing's worth (its cost over the shields the ship
still wants, so the last part claims the whole landing), and turning to the defender first costs half its box and
the turns the part comes later, unless another yard finishes it sooner - counted only past the turns the rest of the
ship takes without it (`space.rest_turns`: its other yards, the advances its parts wait for), since a part done before
the ship's last moves no landing; the defender is worth the chance of the fall
it takes off (`Standing.wait_drop`, for the turns it would come later) times the city's stake and its worth as the
part's yard (the box lost, the part rebuilt where another yard can, the whole claim where none can). A spare yard joins
the part done last for the turns it brings the ship forward, against the delay to its own builds and the half of a
box a change between a part and any other build loses (`space.switch_cost`): a yard at work on its part is held by
what dropping it would lose. A turn sooner (`space.Race.turn_worth`) is never worth nothing while our ship is not
launched: with no rival's ship read at its own pace and a rival known to us whose advances no embassy counts (or none
counted), the rival is the one the AI is measured to be (`space.unseen_landing`: a launch 7-22 turns after the race
opens, ~14 years' flight; a rival a player rules is taken to race as soon, and surely, `opponents.FIGURES`), taken
where it lands before the embassies' leader (`bot.race_prior`), and at the least
a turn is worth `WIN_TURN_SHARE` of the landing - the earlier win is worth having in itself. When
every part is built and joined the ship is launched (`p.space.launch()`).

### The last resort (`berserk.py`)

A launched spaceship wins when it lands unless its people's capital falls first. When another people's ship is on
its way the bot first asks whether a ship of its own can still land sooner; only when none can does it consider the
all-or-nothing answer: every attacker and every coin against that capital, with no campaign clock and no treaty
kept, gated on the odds (`assess`), the bar rising with the tie to the launching people. A capital across the sea is
reached as a war across the sea is: the force gathers at our port nearest it by sea - the way round the land from
the water off its shore (`staging_for`, `Belief.sea_reach`), not the straight distance - and the transports land
it, in trips of the fleet while the time allows. The reach is the voyage along that way, `LANDING_TURNS`, and the
wait for a transport at the port (`ship_ready`): the nearest of ours on its seas sails there, or a port builds one,
in a turn where the treasury buys it. The force the odds count is
what can be at the walls in time: the attackers standing, those the treasury buys in the cities near enough (one a
city a turn, with the gold at hand and then each turn's income) and those the same cities build meanwhile - a city
already building an attacker at its whole production, its first copy due with the shields it holds, the others
with `BUILD_SHARE` of theirs (`_builds`, `_purchases`); the BERSERK lines say how many of the strike's attackers
are standing, bought and built - the force is built
while the envoy and the ferries are got, not before; and across the sea the ports build transports meanwhile
(`shipyard`: the best a city of ours can build, `best_transport`), so the fleet does not cap the force - the
gather asks for as many as carry the force in one lift (`berserk_ships`),
built as transports for the campaign (`Needs.carriers`, `Purpose.CARRY`): each worth the share of the campaign its
places carry, bought all out like the attackers - not ships to explore the sea. A war ferry's passengers are those
the game lets us pick from the port's stack (`World.pickable`: the city window shows the top eighteen units
present); one that cannot be picked leaves the ferry for another. A war ferry (`bot.top_up_war_ferries`) still gathering at the staging port takes the force's newcomers there while it
has room, before a ship of its own is planned for each. An overseas campaign also gets a war ferry for the free attackers of ours (no task, holding or retiring) that
stand on another landmass of ours - neither the staging port's nor the target's: the allocator offers them nothing for
the campaign, since they cannot walk to its port, so they are lifted from a port of their own
(`campaign.stranded_for_lift`, `campaign.lift_port`), the voyage valued as any war ferry's. The force the last resort wants is the one its estimate
gives `SATURATION_ODDS` (99 %) with: its bid for attackers, builds and gold stops there, and what the realm has
beyond it is free for other uses. And from the day a rival's ship is expected, no attacker or
aircraft is given up (`keep_arms`): the last resort may want it within turns. The ship is seen coming: the rivals' spaceship reports (the
game's Spaceships screen, read every `REPORT_EVERY` turns once the race is open, `rival_reports`) give each ship as
it stands, and its landing is expected from what a ship of `FEARED_PAIRS` pairs still wants at the pace its parts
have come between two readings (`PACE_FLOOR` at the least), then the flight (`expected_from_report`); a people
whose report cannot be read is expected from the parts announced since we listened (`rival_parts`,
`PARTS_TO_FEAR`, `expected_landing`). An expected ship can come sooner: the soonest it can land is the quickest
design to finish at `RUSH_PACE` and fly (`earliest_landing`), and between that and the expected landing each strike's
gain, and the odds, are weighed by the chance the ship has not landed by its turn (`operation.survival`); a landing
announced is sure to its year. The odds are weighed with the turns until that landing, the campaign gathers
before the launch. Our ship and the last resort are weighed as two chances (`space.first_chance`): the chance our
ship lands first is the normal curve's share of the gap between the two landings, each known to within
`SIGMA_MEASURED` years at the measured pace and `SIGMA_NOMINAL` at the yards' nominal one. The measured pace is what the ship grew by over the turns the program ran with a part it still needs on the lists (`space.has_work`): a turn the parts left all wait on an advance reads the yards at nothing, and is no step. A rival's expected launch overdue by `PACE_MIN` turns past the earliest turn its readings gave (`berserk.launch_due`) is no longer read as its own pace: the program does not wait on it. While our ship is the
favourite (`RACE_FAVOURITE`) the race is run; a last resort begins only where its odds beat our ship's chance by
`CHOICE_MARGIN`, and ends for our ship where either no longer holds by as much (`space.race_regained`): our ship's
chance beats its odds by `CHOICE_MARGIN`, or our ship is the favourite by `CHOICE_MARGIN` - the band the noise moves
in, and the same test both ways, so that no last resort holds that a fresh look would not begin. While one holds
against our ship, the two chances are said when they change (`BERSERK holds`). A last resort turns onto another people's ship only when that lands `SWITCH_MARGIN_YEARS` sooner; a rival's pace runs over the readings
of `PACE_WINDOW`. A launched ship that lands first beyond our reach ends a last resort elsewhere - it lands
whatever becomes of the others. Every rival whose ship lands before ours is weighed, the soonest first, and the first whose
capital is ours to take gets everything (`assess_rival`); a last resort begun turns to a sooner ship only where
that people's capital is ours to take too - else it holds, the estimates being noisy both ways and a force
dismissed for an unreachable capital stopping nobody. The capital is the one the intelligence report names (`capital_of`), else the people's largest city we
know - a guess the force goes for all the same, waiting on a safe stand near it (`safe_stand`: a fortress, else the
best ground within `STAND_REACH`, beside no foreign city) and turning onto the real capital the turn the embassy
names it (`retarget`); so an embassy with a people building a ship is wanted (`embassies_wanted`): an agent's look at a city of theirs
is worth `operations.EMBASSY_WORTH`, one is shipped to their shore where the sea lies between - two
(`ENVOYS_FOR_A_SHIP`) once a rival's ship makes the embassy the game, one spare for the one lost on the way or
for a city the treasury buys as a base (the ferry's
"embassy"), and the embassy comes before the look. A people we have never met is known by the cities the game's
notices have named as theirs.

While a rival's ship outruns ours or a last resort is on, agents go on missions against that rival
(`espionage_targets`, `TaskKind.ESPIONAGE`): Industrial Sabotage at every city the notices have named building a
part of its ship within `YARD_MEMORY` turns (`part_yards`; `SABOTAGE_SHARE` of the game's worth - a part's shields
lost is a delay to the landing), and, for the last resort, Steal Technology in its cities (`STEAL_WORTH`: the
weapons the force lacks); a city is not tried again within `ESPIONAGE_AGAIN` turns. A mission against a people we
are not at war with is an incident, and the incident nearly always its war (`war.INCIDENT_WAR`): a sabotage there is
worth its share less that war's cost (`war.mission_worth`, `provoked_cost`) and, under a treaty, less the broken
word (`bot.broken_word`), and is not sent where they outweigh it - the last resort's own war excepted. A mission done
under a treaty goes into our own ledger (`_mission_breach`): where the agent is caught and their war comes at once, a
treaty we broke (`TREATY_BROKEN`; their war notice is no breach of theirs), else a betrayal without war (`CITY_BOUGHT`).

### Campaigns as records (`campaigns.py`)

Every long plan is kept in one format, so that each can be weighed against the others (`self.campaigns`, kept in
the seat's memory): a **goal** stable for the campaign's life (a people's ship destroyed, a people's part of a
continent), its current **target** (refined as better word comes, the campaign's id, units and builds kept), a
**phase** (`PREPARE`, `GATHER`, `TRANSIT`, `STAND`, `CLOSE`, `STRIKE`, `HOLD`, `DONE`), the units **tagged** to it
and each turn a **reckoning**: what the goal is worth, the odds of the one estimate it is kept on - for a conquest
the prospect `campaign.reconsider` keeps it by (the attackers tagged and those the allocator would give, what the
treasury buys and the yards build: `bot.kept_prospects`, below), with the timing over the attackers assigned alone
beside it as `fielded_odds`; the last resort's own estimate -, what completing still costs (the fighting's losses, the force's upkeep to the strike) and what dropping it now would
lose beyond what is spent (builds turned, walks wasted). The kinds differ only in their **doctrine**
(`DOCTRINES`): the thresholds a kind begins and keeps by, whether the war its strike begins is weighed, where its
bid for the realm's resources saturates. The last resort is a `BERSERK` campaign - begun at `BEGIN_ODDS` of
destroying the ship under the gate, kept while odds are left and its stake - the realm saved at its odds - stays
above what the cities it leaves bare risk until its strike (`berserk.stripped_cost`), its odds fading once it stands
`STALL_GRACE` turns past the soonest strike it promised (halved every `STALL_HALF_LIFE`, dropped below
`STALLED_HOLD_ODDS`) - a last resort whose tagged force reads no odds is held while the begin's own trial over
every attacker of ours would take it up again (`bot.begun_again`; not once stalled past its grace) -, its war never weighed, its bid saturating at
`SATURATION_ODDS`, its force and timing one estimate a turn (`berserk.estimate`, `berserk_estimate`) that the
BERSERK? assessment, the operation's timing and the allocator's offers all read; the powers it fights through at
peace once its treaty is to be broken are its `fought_through` (`Belief.fought_through`, read by `tactics.py` and by
the zones an attacker opens, `Belief.zone_reach`). A campaign at peace whose treaty hold chose to break the treaty
this turn or the last fights its owner through the same way (`bot.breaking_through`): the zones of a people at peace
otherwise bar its attackers in the allocator, and its force never stands to strike. A conquest in the old single
slot is read into a record each turn.

A campaign's force is the attackers tagged to it. The allocator offers the attack
over every attacker that could join (the last resort's offers from an estimate over all of them, `offer_read`),
then the timing is read again over the force it assigned - the last resort's one estimate counts only the tagged
attackers (`tagged_attackers`: the ATTACK assignments and the war ferries' passengers) and what the treasury buys
and the yards build - and the attack is offered once more by those shares (`_reallocate`'s second pass). The game brings the cities'
builds out while our turn runs, after its plan: an attacker that comes out then has the turn's offers reckoned again
with it among those that could join, over both passes (`_came_out`), so it is not retired from offers that never
counted it. Each turn
waited also charges the wars others may bring to the force in the field (`war_menace`, below). Several conquests
run at once: beside the slot's, further campaigns against peoples at war with us, over land or across the sea where
our transports land a force (`admit_side`: the best
city no campaign goes for, begun where the cities can build what every running campaign still wants - and, across
the sea, the transports its force wants beyond what ours hold less what the running campaigns across the sea still
have to carry (`bot.lift_short`) - within the
operation's horizon at `PROSPECT_BUILD_SHARE` of their shields - the share the prospect it is then kept on counts -
and worth more than a drop would throw away -
`DROP_TOLL` of its force's shields (`drop_waste`, `bot.begin_waste`) and what it takes from the campaigns
running (`bot.side_displacement`: each one's prospect this turn, over the attackers it was kept on, less its
prospect without those the newcomer's trial draws from it and - where the newcomer is worth at least as much -
with the newcomer's shortfall claiming the yards ahead of it) - its strike reckoned with `SIDE_HOLD_SHORT` attacker
fewer to come (`bot.side_holds`) worth more than both as well, so a begin one attacker less makes worthless is not
made; `conduct_sides`), each with its own offers
(`operations.allocate`'s `others`), its own production wants (`Needs.campaigns`, built from the cities of its
staging city's continent and those its way in walks from with no voyage - a foothold on the target's land,
`broker.walks_in`) and its own strike. No posture gates a campaign's start (the posture weighs the
allocator's offers); none is barred for a past attempt, though beginning a city dropped lately pays what a begin
that goes nowhere again throws away (`begin_again_toll`, below); a campaign turns on another city only where that
is worth more than the walks it throws away (`reconsider`'s `switch`, no margin), and is dropped only where what
continuing is worth and what dropping loses (`hold`: builds turned, walks wasted) come to nothing - its end, like
every refinement, logged with its account and the force account of the prospect it was kept by (`bot.kept_read`).
A begin is vetted with its strike reckoned over the operation's horizon; a running campaign is kept with its own
city's strike reckoned `KEEP_SLACK` turns further (`_prospect_of`), so a strike reckoned at the horizon's edge that
slips a turn or two is discounted by the turns, not read as no strike at all. Where the strike over the force it builds toward
(`operation.toward`: standing attackers fill the force wanted, counted as copies of our best) is worth nothing, the
prospect weighs the whole force reckoned - bought and built ones too, their upkeep and waiting charged - and takes
it where it is worth more. A drop is remembered against beginning the city again (`note_drop`,
`begin_again_toll`), and as proof that fighting on for it wins nothing only where it is a real failure
(`campaign.failed_drop`: an assault beaten back, a force that took the field, or a stall with the force it wanted at
hand) - a turn onto another city, a drop a pause forced, and a campaign that never had its force are not
(`Drop.failed`, read by `fight_on_shown`). The walks wasted are each tagged attacker's turns since it was tagged to
the campaign (`Tagged.since`, kept while it stays tagged; the campaign's start where not known), at most the
operation's horizon - not the campaign's age for an attacker tagged this turn.

A pause signed with a campaign's owner (a cease-fire or a peace) ends the campaigns on that people at once
(`drop_paused_campaigns`) - unless the pause is **short**: the owner's trust model (`image.Ledger.short_pause`) reads a
break within `PAUSE_RECALL` turns at least `SHORT_PAUSE` likely (more likely than not before a unit sent away could
stand again; an expected hold under some 14 turns). A pause with a breaker is still signed when it pays in the short
run, but nothing is bought on it that assumes it holds: the campaigns begun at war on that people are kept
(`keep_through_pause`) - held at their gathering, never marching on or striking while the treaty holds
(`held_from_striking`; `attack_worth` leaves them out, so no attack of theirs breaks the pause) - and resume when the
war is back, by the owner's breach or a cease-fire run out (`review_kept_pauses`). A sneak and the last resort go by
their own doctrine; once trust has grown under a peace past a short pause, the campaigns go by their worth again.
A pause that outlasts the keep - longer than `pause_keep_bound` (the hold its record expected when the campaigns were
first kept, at least `PAUSE_RECALL`) and past any cease-fire's own end - is kept no more though the record still reads
it short: the force held at its gathering would stand idle, so the campaigns go by their worth (a side campaign
ends), and that pause is not kept again. Each pause that keeps campaigns says "kept through a short pause" (hazard,
the break chance, the expected hold) and its end "the pause broken by them / ended (run out) / no longer a short
pause / outlasted the keep". The guards a pause would release are
already held by the same reading (`Reputations.threat_weight`: a treaty takes off the threat only by its chance of
holding `PAUSE_RECALL` turns).

Each campaign says one OPERATION line a turn (`CAMPAIGN #id kind target phase: ev = W x P - C; drop; strike in
.../deadline with ...; tagged ...; treaty ...`) and its events - `PROPOSED`, `BEGUN`, `REFINED`, `PHASE`,
`DROPPED`, `DONE` - with the account they were decided on (the reckoning before, the targets before and after, the
strike expected), so that each change of plan can later be scored good or bad by what followed.

Each campaign also keeps a **ledger** (`ledger.py`) over its whole life, retargets included, and its `DONE` or
`DROPPED` line carries the three measures of what it came to (`a_outcome`): `target` - the city it was begun on is
ours; `meaningful` - short of that, a city of its owner taken, `MEANINGFUL_KILLS` of the owner's units destroyed in
our attacks, or the war with the owner ended by a treaty; `nothing`. Beside it: the owner, the first target, the
retargets, cities taken, kills, and for a drop the attackers tagged, the builds turned and the walks wasted. A dropped
campaign's attackers are then followed for `WATCH_TURNS` and one line says what became of them ("force after its
drop": re-tagged to another campaign - which -, on guard, retired, lost, idle or other).

### The campaign (`campaign.py`)

Campaigns are planned whatever the posture - several at once, the slot's and those beside it (above) - against the
most valuable foreign cities within reach, on our continents or across the sea where a transport carries a force
(below). The slot's campaign is begun on the best plan (`campaign.plan`) that the measure it is then kept by keeps
(`campaign.reconsider`, first as it stands, then on the force the allocator, the treasury and the yards would give it),
up to `VET_TRIES` plans a turn; where that measure turns the plan on another city, that city is vetted next (`conduct_s2`).
A target is worth (`target_value`) what the city yields from then on, what is taken in the **sack**, and
against those the keeping of it: discounted by the pressure it will sit under once it is ours. A city of one is
destroyed as it falls, so it is worth only one fewer place for them to build from.

Under bloodlust no ship is built and the game is won only with every other civilization destroyed. A
rival's city carries its **share of the victory** (`victory_shares`): the game's worth at the clock's urgency
(`victory_urgency`, from `VICTORY_CLOCK_LEFT` turns before the end, in full `VICTORY_CLOCK_TURNS` later), divided
among the rival cities known - the last ones of the last rival are the game. It comes as a prize (`bot.prizes`) - which
the strike, its timing and the prospect a gathering campaign is capped at count as the account does (`bot.worth_of`) - and
once the clock runs another player is a war of choice like any people (`breach`). The war a campaign would begin is paid
once for every city of that people the victory needs: by the clock's urgency each of their known cities shares it
(`victory_sharers`, through `bot.war_bills` and the posture's conquest).

The same shares price everything the conquest is given away by:
the urgency is never under `CONQUEST_FLOOR` (`conquest_urgency`), so the rivals' cities carry their share from the
start; a senate's government costs, at war or at peace, the victory shares of the cities the campaigns go for - at least
one rival city's - over `CAMPAIGN_TURNS` (`senate_forgoes`, the polity's `war` through `bot.senate_war`), with every war
on a treaty partner overruled - charged in full only where a running campaign goes for a power the senate holds us
to (`bot.senate_overrules`), its cease-fires' share otherwise, as outside conquest pricing; and a cease-fire or peace offered costs the victory its people's cities stand for, put
off by the pause (`pause_postpones`, `PAUSE_POSTPONES`), beside what fighting on wins - except while that people
is taking our cities, and where there is no conquest to put off: fighting on wins nothing, no campaign goes for a city
of theirs, and the attackers we have are fewer than any of those cities wants (`bot.conquest_at_hand`). What the conquest costs the realm is priced on the same scale: the realm's value weighs 1 and,
besides, each of our cities a rival city's victory share over its part of the realm at stake (`victory_weight`, a city
lost is one the victory must take back) - the war a campaign or an attack begins (`bot.war_costs`, the target's allies
and bystanders included) and a begin dropped (`bot.begin_waste`) times it, and a senate's `war` brought down by it
to the governments' scale; the revolution and the worse government a senate's war needs (`bot.senate_price`) lose no
city of ours and weigh as they are. The war
so weighed is shared by every city it opens - the target's known cities and those of the peoples it brings in, each at
its chance of coming in (`conquest_sharers`, through `bot.victory_sharers`) - in the campaign's account and in the
go-ahead to break a treaty alike (`bot.attack_worth`): a campaign begins where its odds over those cities, the captures
the war is expected to bring, beat the cities of ours it is expected to cost. Of those, only the cities
the war is expected to take count - those it opens by the chance what it takes is held against the might of every power in it
(`bot.war_held`, `war.front_hold`) - and a power the Defense Minister has reported using nuclear weapons is read at
`NUCLEAR_MIGHT` (2) times its might (`war.nuclear_might`); the conquest's entry below is waived only for a people
whose war holds at least `WAIVE_HOLD` of the cities it opens
(`bot.entry_peoples`), so a fresh peace with a nuclear power that outweighs us is not broken at a war charged nothing. A campaign against a people at peace is
not begun at a worth below what its drop would throw away.
Under bloodlust the realm does not keep a total peace while a war can be won. Every rival must be fought, so a war's beginning - the treaty broken, the senate's revolution and
the worse government (`bot.senate_price`), the war on the victory's scale - is owed by the victory whichever target is
first, not by the one city it opens. While no campaign of ours runs against a people at war with us
(`bot.conquest_mandate`; one that does keeps a second war waiting), the **conquest's entry** (`campaign.conquest_entry`,
through `bot.conquest_entry`) is the cheapest treaty and war - as the first campaign on the people begins it, shared
with none - of the targets taken at
`WINNABLE_ODDS` or more by the planner's odds (those of the force the city wants, `force_wanted` at `FORCE_ODDS` -
not the force at hand; what the realm can field is the vet's prospect, below), worth something before their war, of a people a war on can be won - our cities at least
theirs times how far ahead in advances an embassy shows them, or our best attacker at least their best defender seen
(`campaign.war_winnable`). That much of every such people's war is waived (`Arms.entry`, in the account, the vet's trial, the keep
and the go-ahead alike: `campaign.war_charged`), so the targets still pay what their war costs beyond the cheapest, which
orders which war comes first; a target the force cannot take, or no strike the realm can field (the vet on what the
allocator would give), opens none. A senate - which overrules a war begun on a treaty partner and forces the
cease-fires of one under way - forecloses the only win whenever the realm has a war to fight (a war of ours under way, a
campaign, or a people a war on can be won: `bot.senate_forecloses`): it costs what the realm makes a turn
(`government.conquest_overruled`), so the realm leaves it and does not go back to one between two wars. Behind the
experiment `CIV2BOT_SENATE_DELIVERY` (H209, off unless set on) that price, the victory shares foreclosed and the slot
campaign's worth are charged at the share the war has earned by what it delivers (`campaign.senate_delivery`,
`bot.senate_delivery`): the cities we took - captured, or a revolt our agent bought - over our last `DELIVERY_TURNS` turns with a campaign under way (within
`DELIVERY_REACH` turns) against one each `CAMPAIGN_TURNS`, both with `DELIVERY_PRIOR` added, at most the whole -
and the whole where no campaign has been under way of late. The window is always the whole `DELIVERY_TURNS`: its
campaign turns not yet read (a war just begun) count as delivered, so the share falls from the whole as campaign
turns pass with nothing taken, and each city taken adds one over the window's expectation rather than making the share
whole again. The record (`campaign.WarDelivery`, `bot.war_delivery`) is part of the bot's memory, so a restarted bot
reads the share where it left it. A running campaign's own loss to a senate
(`campaigns.senate_breaks`) carries its odds already and is charged as it is. The `GOVERNMENT` line's `delivery`
gives the share, and the `METRICS` line's every turn. Each turn the decision is logged as
`BLOODLUST WAR` with its `decision` (`campaign.ConquestWar`: begun, kept, busy, none winnable, not fielded), our
cities (`ours`) and each winnable people with the test that held (`winnable`: `campaign.WinnableBy`, cities or arms),
its known cities and its lead in advances.
Since these terms price only the cities we have seen, the search for the others is priced too: while a people met has
no city we know of, a ship exploring the sea is offered `FIND_SHARE` of the victory the unseen peoples stand for
(`finding_worth`, through `bot.finding`), `FIND_SHIPS` of them are wanted at once, and a port builds one for that worth
(a ship bound to the coast, the Trireme, only in a port whose sea's unexplored edge it reaches along the coast:
`Needs.coastal_seas`).
Under bloodlust the search goes where the unseen people may be
(`campaign.rival_search`: the peoples met with no city known, and where units of theirs were seen). A ship offered the
search sails for the sea frontier tile `campaign.search_target` picks - the most unknown within `SEARCH_SIGHT` of it,
`RIVAL_HINT` times more within `HINT_REACH` of a sighting, `SEARCH_DISCOUNT` a turn of the way there, away from the
goals of the other searching ships (`SEARCH_SPREAD`) - not the nearest edge of the known map, and goes on from there
the same way (`SEARCH_LEG`). Each ship is offered up to `FIND_SHIPS_MAX` such goals, each the next best `SEARCH_SPREAD`
away from those before it (`campaign.search_targets`), for the allocator gives no explorer a goal near another's: the
ships of one port each find one of their own. A ship offered the search and left holding (no goal apart is left on
its sea) still counts against the ships wanted, so none is bought to stand beside it. When no city of any rival is known, the conquest has nothing to march on: a turn's wait
costs the victory one of the turns left for it, and the rival's defence grows meanwhile, so a ship's search is worth
what it brings the find forward (`campaign.stalled_finding`: the victory over the turns left, never fewer than
`DELAY_FLOOR_TURNS`, plus `DELAY_DEFENCE`, times `SEARCH_TURNS_SAVED`) - rising as the calendar runs out. As many
ships search as that worth carries `SEARCH_SHIP_WORTH` each (`campaign.search_ships`, `FIND_SHIPS` to
`FIND_SHIPS_MAX`), a ferry pays it for a searching ship it takes, and an audience with such a people asks for its maps
before its knowledge. Each turn the search is logged as `RIVAL SEARCH` (the peoples, the rival cities known, the
worth, the ships searching and wanted, the map known). Once a city of theirs is seen, the search is over and the
conquest's entry takes it as a target.
Outside bloodlust, the same channel carries the search for contact of a realm boxed in on its land (`realm_boxed`,
`theatre.boxed`: no good site at home for `BOXED_TURNS`, with fewer cities than `BOXED_CITIES` or the largest
rival's known): `SEARCH_PEOPLE_WORTH` for each people met whose cities are unseen and for each people in the game not
yet found, counted from the peoples in the game (`rivals_in_game`: the "Player N:" list a joining player sees, the
number a new game's setup chose; never fewer than the game's least, `SEARCH_RIVALS`) (`search_worth`, through
`bot.isolated_search` and `bot.sea_search`) - one price for the sea explorer on the allocator's side and the
broker's - and a ferry planned for the ship exploring the sea is charged that worth (`conduct_ferry`): a mission
worth less leaves it on the search and asks for a transport of its own. It is worth nothing once every people is
found; a log line gives the search every tenth turn while the realm is boxed.

Outside bloodlust, the conquest is a victory worth seeking, and the terms above price it at its share
(`conquest_share`). No difficulty gates it: the share is
`PATHS_SHARE` times the conquest path's part of both paths' worth (`campaign.victory_paths`) - each path its chance
discounted by `PATHS_DISCOUNT` a turn to its expected turn; the conquest's chance by our cities over the largest
rival's known (from `PATHS_STRENGTH_FROM`, sure at `PATHS_STRENGTH_FULL`), its turns `PATHS_TURNS_A_CITY` for each
rival city known, the faster the more cities ours; space by the race's reading, or `SPACE_PRIOR_CHANCE` at
`SPACE_PRIOR_TURN` before one; a path ending past the game's last turn has its chance cut to the part that fits. A
victory-paths log line carries both estimates and both shares. Another player's seat is no war of
choice for it outside bloodlust. There a war of ours
costs at most what the wars we began were measured to cost at the difficulty (`bot.war_loss_cap`,
`campaign.war_loss_cap`: `WAR_LOSS_LOW` of the realm's value at stake at Chieftain and Warlord, `WAR_LOSS_PRINCE` at
Prince) before the victory's scale: the war model has no term for the difficulty.
Between its campaigns the attackers are kept, not broken up, while the best next target reads a positive worth by the
planner's terms (`bot.conquest_prospect`, read once a turn) -
outside bloodlust and under it alike, where conquest is the only win.

A gathering campaign is capped at its prospect (`bot.prospect`): the attackers tagged or the allocator would give,
and those the treasury buys and the yards build with a share of the realm's shields over a horizon that follow
the stakes (`bot.stake_capacity`), less what the campaigns on cities worth more (each city's worth against this
one's, both before odds and costs) are still short of - the share the target's worth pays
for (`STAKE_SPEND` of its worth over the horizon's shields, between `PROSPECT_BUILD_SHARE` and the last resort's
`berserk.BUILD_SHARE`; a victory share under bloodlust is in the worth) over the planned force's own arrival (the turns
its yards take at that share to build the attackers wanted beyond those it has, and the walk, from `HORIZON` to
`STAKE_HORIZON`), and `admit_side` reads the same capacity; a stake-capacity log line every tenth turn
while a conquest runs - one pool spent
in the cities nearest the target at their whole production, as the broker builds them (`berserk._builds`) - weighed
over the force it builds toward, the soonest up to the force wanted less the attackers standing within the horizon
(`operation.toward`, the room the operation's own timing leaves the builds) - each attacker its operation times this
turn taken at the operation's arrival (`operation.fielded_into` over `bot.fielded_read`: one estimate of the force in
being, aboard, at the campaign's own port or on its way; across the sea both sail the sea's way round the land,
`berserk.sailing_turns`) - wanted against the
garrison as it will stand when the last of that force arrives, not when the first could (`operation.wanted_at_arrival`):
the city's garrison grows while the yards build. The campaign's own force (the one its timing builds toward and the
allocator offers places for) is sized the same way while it gathers (`bot.sized_at_arrival`, `campaign.reconsider`'s
`sized`), never below the force wanted at the first walk from the staging. A running campaign's force wanted is counted in the attackers it has: its own in the field first, as they are, then copies of our best for the rest (`campaign.force_pool`; its gathering odds read the same count) - Horsemen are not wanted as if they were Cannon. Across the sea the force is the
attackers that walk to the staging port and sail in the fleet's trips - and those already over the sea, aboard a ship
or landed on the target's land, whatever the ports hold (`berserk.force`): a landing where no city of ours stands
leaves no staging there, and the force ashore beside the city is its strike. No campaign is begun before a build list has been read (a bot's
first turn from a save), for the prospect cannot be reckoned without the attackers the yards offer.

An attacker's arrival is one estimate for the timing, the allocator's offers and the broker (`operation.arrival_eta`):
the costed way in - to the staging port where the city lies across the sea, then the wait for a transport, the voyage
and the landing - and the attackers our cities are building for the campaign count in the timing over every attacker
as arrivals when they are done (`operation.under_way`), so the first of a force is offered its share of the strike the
builds make. The broker builds no attacker for a campaign in a city whose attacker would arrive past the timing's
horizon (`Needs.attack_way`, `broker.arrival`). The transport that wait counts on is asked for by the same estimate: while a campaign across
the sea gathers and marches, the broker builds the transports that carry its force in one lift, less the places of
ours on the staging port's seas (`berserk.transports_wanted`, `Needs.carriers`), each worth the share of the campaign
its places carry.

A campaign is reconsidered every turn, judged from where the force actually stands: another city must be worth more
than the walks the turn throws away (`switch`; the margin `MARGIN` only where no `switch` is given - the S2 slot and
sides run at margin 0), and a force in the field whose campaign is worth nothing is turned on the best city within its
reach worth more than nothing before it is dropped. It runs as long as it is worth running and comes on - more of the
force at its rally point, nearer the target, a defender killed: past `operation.STALL_GRACE` turns without that its
worth and what dropping it loses fade (`operation.stall_fade`, halved every `STALL_HALF_LIFE` turns), less a turn of
the force's upkeep, until it is dropped; only the force tagged and given coming on counts, not attackers still in the
yards (`campaign.came_on`) - and across the sea, out of the gathering, only the force aboard or landed on the
target's land: more attackers waiting at the port for a ferry are no nearer the strike - and one standing `CAMPAIGN_STALL` turns without it is over (`advance`). The stall clock survives every change that is not the force coming on (`campaign.clock_carried`, a
"stall clock carried over" line): a turn onto another city, a city on the way taken first, a stage stepped back (an
assault beaten off, a march held back by a pause the campaign is kept through) keep the turn it last came on, and
its mark becomes where the force stands now, so only coming on from there restarts it. What a target holds
is read from the walls the map draws, the agents' reports (`CityFact`), and the **resistance** the assault meets -
an attacker that dies raises the force the campaign asks for and lowers what it is worth; resistance fades with the
turns. A city dropped before costs what beginning it again throws away while nothing has changed since (`begin_again_toll`:
`DROP_TOLL` of its force's shields for each drop remembered, fading `DROP_FADE` a turn, nothing once the realm has the
attackers to send) - a cost, never a bar (`BARRED_TURNS` and the old price are not used). The campaign moves through GATHER at the staging city, MARCH to a
siege tile next to the target, ASSAULT from there (`force_for` the force it asks); where fewer than half of its
force (the attackers it holds and those whose attack the allocation withheld) can reach the staging city or the
siege tile under the zones of control, the rally moves to the city of ours or the tile beside the target that most
of them reach (`bot.rally_in_reach`, `campaign.staging_in_reach`, `campaign.siege_in_reach`) - only for a force of
`RALLY_FORCE` or more, to a place `RALLY_MARGIN` more of it reach and half of it at least, so that a rally does not
swing back and forth; a campaign whose force strikes this turn is neither turned on another city nor dropped that
turn (`campaign.reconsider`); attackers get the task from the
allocator like any other, missing attackers become build requests, and a defender escorts the force. A people bound
to us by a treaty is a target only where breaking the treaty pays (`breach`): a good neighbour as a rule, up to the
point where an easy war is worth more. A pause we signed is broken only against what it was signed at, fading over a cease-fire's length, and at least what it is worth now by the same reckoning (`bot.word_given`); any other treaty that stands costs its broken word: its worth over war times our own word and the partner's, little where either is already poor (`bot.broken_word`) - and that word is in the price when a people winning a war against us asks for a treaty of ours cancelled or a war on a third as its pause's price: the war it risks with the third, plus the word given them, plus what a pause signed with the third within `FRESH_PAUSE_TURNS` spared (a treaty signed this turn is not in the snapshot yet), plus the peace a betrayal forecloses with them for the rest of the game (the war's price with them times `PEACE_FORECLOSED`, where they make peace with us still), against the pause spared only as far as the asker's own word holds (its `reliability`). A people at peace with us asking the same is refused unpriced. A side taken in a war at one people's price (`sides_taken`) binds for `SIDE_TAKEN_TURNS`: the other side's price against that people is an infinite risk, never paid. Under a republic or a democracy - whose senate overrules an attack on a treaty
partner - such a war is possible only where a government without a senate is known, and the campaign pays for it
(`senate_price`, `Arms.senate`: the revolution and what that government is worth a turn less over `CAMPAIGN_TURNS`).
What is left of a city's worth is how far we outclass the people - how many
times our cities outnumber theirs, times how far they are ahead of us in advances where an embassy shows it, or our
best attacker their best defender seen, `BREACH_ODDS` for all of it - less `TREATY_BREAK`; never an ally, nor another
player.
**A war of our own choosing pays for the war** (`war.py`, `war_costs`): a campaign against any people we are not at
war with - a treaty partner or one we only have contact with - is valued less what the war is expected to cost, the
sum over the peoples that may be in it of their chance of being in it, what their war puts at stake, and their might.
What a war puts at stake (`war_losses`) is the defence model's expected loss with the people's treaty struck through
(`Belief.struck`: its cities near ours at war, its units seen, the means of coming unseen) less the loss expected
already, and `FOG_SHARE` of the realm's value for what we cannot see of it. Its might (`war.might`, between
`MIGHT_FLOOR` and `MIGHT_CAP`) is how long and how hard the war is, from what a player sees: its known cities against
ours (`CITY_WEIGHT`), its advances against ours where an embassy shows them (`TECH_WEIGHT`), and our rank in Military
Service. Its cities are those it likely has (`unseen_estimate`, `war.unseen_cities`), never fewer than those seen: ours in the proportion of the Population figures where the Demographics name it the best other (an embassy), corrected by the cities' sizes (Population counts a city by the square of its size: our cities' mean `war.footprint` over that of its cities seen) and at most `UNSEEN_CAP` times ours, else a rank prior - our rank in Population / Land Area among the peoples met puts a rival between `UNSEEN_TRAIL` and `UNSEEN_LEAD` times ours, weighed against the cities seen by the share of the map explored, at least ours with a city in the top five where the map is unknown (that floor weighed by the same share: a map known whole shows every city) (a log line where the estimate exceeds the cities seen). Who is in the war (`war.joining`): the target, its allies at `ALLY_JOINS` - their allies after them - and
every other people at `JOIN_CHANCE` times its hostility; each counted for the share of its war its hostility would not
bring anyway (a cease-fire near its end, a people that breaks every one). The alliances between other peoples are kept from the
notices ("the Vikings and the Americans sign the Aegean Pact", "The Americans activate their alliance with the
Vikings"; a war, a peace or a cancellation between two ends one, `_alliance_notice`) and from the intelligence
reports every `ALLIANCES_EVERY` turns where we have an embassy (`read_alliances`); a pact naming a people not yet met
is kept by people and resolved once both are met (`resolve_alliances`). A destroyed people's pacts are forgotten
(`forget_dead_alliances`). The campaign carries the war's cost
(`Campaign.war`); it is given up when the war comes to cost more than the city is worth, and `ConfirmAttack` is
answered with `proceed` only while the campaign is worth the war as it is reckoned at the attack (`attack_worth`).
Where the snapshot still shows the war though the game asks about a treaty (a pause signed in an audience it has not
caught up with), the war is priced whole as a betrayal from the pause's stake (`war_cost_whole`) and our word on the
pause owed (`word_given` reads the pauses standing).
**A war not clearly winnable is priced by every front** (`contested`): one fought beside another front - every power
at war with us, and every one whose pause we signed within `war.FRONT_PAUSE_TURNS` and that has not broken it
(`fronts`) - or against a power stronger than us (`war_might` above `FRONT_EVEN`). Another front counts the might that
can reach us (`front_reach`, `war.front_reach`): whole for a power with a city on land of ours or whose land is not
known; across the sea by the places of its transports and its warships seen lately and its land units seen on our
land, against `war.FRONT_LIFT_FULL` (a line "front reach" with the might counted against the whole). What such a war takes is held only by
the might of all its fronts together, the target's own counted as far as it reaches us too (`held_might`;
`war.front_hold`: whole up to `FRONT_EVEN`, nothing from `FRONT_LOST`, linear between): a campaign's worth at a treaty broken, a withdrawal refused or what fighting on wins (`fight_on_gain`, and
under a priced conquest the victory a pause puts off) counts at that share. Beside another front the war is one war at a
time: the go-ahead pays it whole - unshared, unwaived - times the might of all its fronts against the target's
(`front_factor`), and a demand refused prices its war so too. A withdrawal demanded by such a power is refused only
where the campaign, held, outweighs the war at the chance a refusal brings it (`_war_chance`) priced whole by every
front. One part of what fighting on wins is held otherwise: a campaign running on the asker - landed on its
target's land, in transit, or past `FIGHT_ON_PROOF` turns - is what a pause forfeits, and counts at its own ev times
the asker's word, held by the asker's own might as it reaches us alone (`campaign_forfeit`); nothing while that
people has taken `FORFEIT_FALLS` of our cities within `war.TOLL_TURNS`. A line "campaign forfeit" gives both sides.
**The war load** (war capacity: never more wars than we can handle) prices what one front costs the
campaigns on the others. A power's toll (`front_toll`) is, for each running campaign whose war it stands beside, the
campaign's ev times what its hold (`war.front_hold`) gains without that power's counted might; a pause with it gains
the toll beside what it spares of its own war (`_pause_reckoning`), and a pause offered by a power not yet a front gains
its new front's charge (below). A pause with a power at war with us also keeps its allies out
(`allies_held_off`): each ally we know of (the intelligence reports, the alliance notices), not at war with us, whose
chance of declaring within the pause's span (`war.comes` a turn: `JOIN_BESIDE` beside a partner at war with us,
`JOIN_APART` with pacts but none - the measured join rates below) falls once the power is out of the war, counts that
fall times its new front's charge (an ally with another partner at war falls by nothing: the pause sets below); a line
"ALLIES HELD OFF" gives each. A new front's charge (`new_front_charge`) is, for
each running campaign it is not yet a front of, the ev times what its hold loses with that might beside it; a demand
refused at peace counts it in the war the refusal risks (`_war_cost`), and a war of ours or a treaty broken is charged
it (`attack_worth`). The campaigns on the power itself are never charged its own front nor freed by its pause - a war
we can win keeps its whole worth - and with no campaign running both are 0, so the choices fall on the defence terms
alone. No constant beyond `front_hold`'s. A line "WAR LOAD" once a turn while a front stands gives the fronts, their
counted might together against ours, the hold, the campaigns' ev and each front's might and toll; the demand line
carries `load_charge` and the treaty line `toll`.
**The coalition reckoned whole** (`coalition`): while the load - every front's counted might together - is past
`FRONT_EVEN`, every power at war with us that a campaign of ours is not beating (`beating`: one on it under way past its
gathering while we are not losing to it - never paused, its cease-fire refused) is ranked by what a pause with it takes
off the whole coalition: its own front (what the pause spares, its toll, a new front's charge), the allies it keeps out
(`allies_held_off`) and the allies at war it frees (`coalition_freed`): each ally at war with us follows its partner out
at `war.ALLY_FOLLOWS` a turn over the pause's span (`war.follows`; measured - allies leave far more slowly than they
come in), and counts what its expected might gone takes off the campaigns' hold together with the partner's, the war it
spares the realm (`_pause_worth`), less a campaign on it forfeited. With no campaign the realm's defence alone ranks the
pauses ("never last"). Our suits for a pause go in that order (`sue_order`), and the freed term is part of each pause's
own reckoning, so the cease-fires offered, the peace we suggest and the price of an at-war demand all carry it. A line
"COALITION" once a turn gives the blocs (`war.blocs`: the powers joined by the pacts we know of), the load and the ranked
pauses with their parts.
**Keeping allies out together** (`war.keep_outs`, `war.rank_pause_sets`): a power not at war with us declares at
`war.JOIN_BESIDE` a turn while any partner of it is at war with us and at `war.JOIN_APART` while none is (measured from
the b1113 runs: one partner at war or several, the same rate), so a pause with one of two partners keeps nothing out.
Each such power names the set of pauses that leaves it no partner at war; a set of two pauses or more is worth its
members' own ranked worths plus the drop in each power's join chance over the pause's span x its new-front charge, for
every power it empties, and the sets are ranked by that worth a pause. The best set's members are sued first
(`sue_order`), and each member's pause carries an even share of what the set keeps out (`kept_out_together`) in its own
reckoning. A set with a member a campaign is beating is never formed. A line "KEEP OUT TOGETHER" gives the sets, the
powers each keeps out and the set sought first.
A line "front (a treaty broken | troops kept | fighting on)" gives the target's might, the other fronts', the
share held, the worth and the war; "withdraw troops asked" gives the answer elsewhere. The demand itself is the
game's word that a treaty binds us: it is priced so also where the picture shows none (a peace signed the same turn, a
flag beside it), and the line says so ("no treaty in the picture").
The last resort's break is timed, never priced: its war is not weighed, and the break waits only while its force closes
in by itself and the strike is not yet worth having, is more than `BREAK_LEAD` turns off, or would leave the force exposed
in the open longer than a turn's delay costs (`berserk_hold`) - and, closing in or standing, while the strike is more
than `BREAK_LEAD` turns later than the walk of the attackers on hand (`_standing_walk`): such a strike waits for
attackers still to be bought or built, and a break would give the war those turns.
A city across the sea is a target too where a transport carries a force (`fleet`, the largest hold we have or can
build, `MIN_LANDING` at least): staged at our nearest port, worth `SEA_WORTH` of one at home and `OVERSEAS_DISTANCE` moves at most, its force
no more than the hold takes besides a defender. The force gathers at the port and waits there while it marches; the
ferry (`ferry.plan_to`, which counts the ship's own way to the pickup and plans no crossing longer than `FERRY_SLACK`
of its time) lands it beside the target, the landing becomes the siege, and the assault goes on from
there; such a campaign turns only on cities of the same continent. A transport is asked for where there is none.
A city on land where we hold only a foothold (a city of ours there, more shields on another land of ours) is planned
overland from the foothold, but the slot's prospect reckons it the better way (`berserk.reckonings`, `home_port`):
the foothold's own force, or the home yards' force shipped over from our port on the land with the most shields,
the foothold's attackers standing in it as those already across - the ferried where it is `FERRIED_OVER` times
larger and one more. A city across the sea whose nearest port of ours stands on a land of fewer shields (an
island, a foothold) is reckoned from the home yards' port too (`berserk.yards_port`), the same way. While it gathers the slot's campaign is gathered where that force comes from
(`bot.staged_as_reckoned`, `campaign.staged`, a typed "CAMPAIGN staged" line with both counts, "CAMPAIGN looked at" for a target no campaign goes for yet; once at the home port it goes back only by the same margin), so the war ferry
carries it and its transports are asked for; a campaign beside the slot's across the sea is staged the same way
(`conduct_sides`), and its prospect reckoned as the slot's.
The transports a reckoning counts the ports building are no more than carry in one lift what the yards could build
besides. A campaign's force that must sail is built and gathered at the port over the prospect's whole horizon and
sails after it: its strike is timed over the horizon and the reach (voyage, landing, the ship's wait;
`berserk.strike_horizon`, `sails_after`), not built only in the horizon less the voyage. The last resort's horizon is
the rival ship's landing, a deadline: its force is built before the voyage.
A city lies across the sea to a campaign where no city of ours stands on its land (`Belief.city_lands`), whatever units
of ours have landed there: the force ashore beside its target leaves it a target, staged from our nearest port.
What decides which campaign is undertaken is what it is expected to bring, not what the city is worth: the worth times
the odds of taking it (`campaign.odds`: the assault fought out, below - an overseas force no more than one load) with
the force the city wants (`force_wanted`, sized for `FORCE_ODDS`), not the force at hand - so the planner's odds
read about `FORCE_ODDS` for any city the realm could field that force for; what the realm will really bring is the
vet's and the keep's prospect (above),
less what the attempt costs (`campaign.cost`: the attackers expected to fall, `ATTACKER_PRICE` each, and `FORCE_TURN` for each unit
and move on the way). A force turns on another city by the same expected worth, from the attackers in the field, and
a campaign is given up where its expected outcome, the rest of the way costed, is no gain - the fighting raising the
force the city wants (`learn`'s resistance) and so lowering the odds of the force there is.
Conquest is a defence as well: on the defensive a campaign against a people at war with us is kept, and a campaign
against a people at war with us outside the posture of conquest is a counter-offensive (`campaigns.kind_of`) - the city the pressure comes
from is worth the relief taking it brings; a last defender goes only where that pays (above).
`ConfirmAttack` is answered with `proceed` only for the campaign's own target, while it is worth its war (above). While any campaign on a people (the slot's or one beside it) is marching or
assaulting it refuses that people's peace proposals and demands to withdraw.

**The assault fought out** (`strike.py`, `garrison.py`). What a city holds is estimated as a player would: the unit
on top of its stack (the game puts its best defender there), else the owner's best defender seen anywhere - in
sight now or among the kinds seen in its hands the last `ARSENAL_MEMORY` turns (`Belief.arsenal`: a sighting is
forgotten once a unit of ours looks where it stood, the people's arms are not; where only its attackers were seen, the stronger of their best and our own) - else our own best, or (experiment H158, `garrison.era_presumed`) where the era its cities are drawn in is two eras behind ours, or one era `ERA_LONG` turns after ours moved on, its era's defender (`ERA_DEFENDER`) where that is weaker; as many as its size and rank suggest by its ruler's kind
(`opponents.FIGURES`: the AI garrisons by both; a player is taken to keep one more in any city), and at least one more than the most the assaults have
killed in a turn it outlived - or, where the strike's attacks were beaten off, as many as those fights showed
(`strike.Count`: each count the city may have held weighed by how likely it made the attacks won and lost, the
defender that beat one off worn for the next, against the spread of most doubt about the estimate's mean; an attack
lost where a worn defender was expected tells of a fresh one) - growing as the fights age for `FOUGHT_MEMORY` turns
(`Fought`) and kept where that left it while the city stands (one that fell since forgets it), less those
killed this turn, growing by
`REINFORCE` a turn ahead; veterans where an agent saw barracks or an attack was beaten off; the walls the map draws
and the fortress, SAM battery and SDI an agent saw. The sequence of attacks is then fought out `RUNS` times on a
fixed seed (the same plan, the same answer): each attacker meets the defender the game would choose against it, the
battle round by round as the game fights it, the winner keeping its damage and a defender that beats an attack off
becoming a veteran for the next about half the time (`strike.PROMOTED`, the game's rate) - the library's rule of a battle
(`civilopedia.strengths`, `best_defender`, `fight_out`), which every odds the bot reads go through: aircraft pass the
walls but meet the SAM battery, ships the coastal fortress at firepower one, Pikemen hold against horse; a missile is
spent, a nuclear weapon kills all but behind an SDI; a land unit with less than a whole move left strikes tired, at
that share of its attack (`strike.tired`); and the city is taken only where a ground unit is left to walk in. `strike.order` lines the attacks up -
aircraft and missiles first, since what they wear down stays worn, a ground unit to walk in last - and leaves out at
the back what costs more than it adds. The line is planned with every attacker whole; one activated with a fraction
of a move is ordered again as it stands, and holds for the turn where it is no longer the first blow.

**The combat model** (`civilopedia.CombatModel`). The default of `civilopedia.combat_model` is the manual's
model: a round won with A / (A + D), every unit in a city fortified, a river x1.5,
walls in place of being dug in, the defender sent the one of the greatest defence in the battle times its share of
health left, the first of equals (`strike.sent_rank`; its hit points whole do not count). Its bars on a fight's
odds (`tactics.ATTACK_FLOOR`, `SIEGE_FLOOR`, `belief.CLEAR_FLOOR`, `air.STRIKE_ODDS`,
`MISSILE_ODDS`, `shelter.RAID_ODDS`) were set on its readings. The measured model, the rules the combat lab read from
the game's fights (`docs/reference/game-internals.md`, "Combat, measured"), is `civilopedia`'s for the combat lab
and any bot that sets it ([Bot API](../bot-api.md)). The Strategist sets it at the game's level for its whole
run: every strike, sortie, counterstrike, single attack and
assault plan, and the enemy's attacks on our cities, are weighed by it, the bars standing as set - they name a
fight's chance, which the measured model reads lower than the manual's where the attacker is the weaker and higher
where it is the stronger. The calibration lines (`STRIKE odds ... → won|lost`) carry `weaker` (the attacker's
strength below the defence it meets) and `measured`.

**When the force strikes** (`operation.py`). Where the garrison can be fought out, the stages turn on value, not on
shares of the force in place: every turn from now to `HORIZON` (or the last resort's deadline, the rival's landing
in turns at the calendar's pace)
at which the force grows - an attacker's `eta` beside the city, by land at its moves, across the sea from the port
at the best transport's - is valued as an assault: the city's worth discounted (`DISCOUNT`) times the chance the
attackers ready by then take the garrison grown by then (`REINFORCE`), less the losses expected and `WAIT_RISK` of
the shields of each unit standing near the city for every turn it waits - and, under S2, the **menace** of every
turn waited (`operation.menace`): each power's chance a turn that its war comes to the force (`war.comes`: 1 at war
with us, `JOIN_BESIDE` for a power with a pact beside one at war with us, `JOIN_APART` for one with pacts but no
partner at war, `WAR_COMES` by hostility for any other) times what its
attackers seen within `MENACE_TURNS` of their moves would cost each stack of the force in the field
(`field_loss`). The force sets out (GATHER → MARCH) when
an assault is worth making at all; it storms (ASSAULT) when someone stands beside the city and no later turn is
worth more by `WAIT_MARGIN`, and draws back to wait (MARCH) when one is. A force with nobody on its way never strikes
("no force on its way"). `MARCH_SHARE`, `ASSAULT_SHARE` and the late march are what is left where no
defender can be named. Each turn says it (`OPERATION`).

**The strike** (`bot.execute_strike`). In the assault the turn's attacks are one plan: at the turn's start, and again
when an attacker comes up beside the city (`STRIKE_RUNS` a turn), the campaign's attackers beside the city with health
left are lined up by `strike.order` and activated one by one; after each fight the garrison is estimated again
(this turn's kills counted) and the rest of the line planned anew, until the city is taken or going on is expected
to cost more than it brings. The line holds every arm that can strike the city now: the campaign's attackers beside
it, a Marines on a ship beside it (it cannot walk in from there), a warship beside it with nobody aboard, and an
aircraft or cruise missile on a base with the city in its round trip (flown in as a sortie, `fly_sortie`) - a
Howitzer passes the walls as an aircraft does. A nuclear weapon is not sent: it would kill the force beside the
city with the garrison. Before the line, a spy beside the city goes in for the walls (`sabotage_walls`) where what
they take off the strike's chance, at `SABOTAGE_SUCCESS` (a veteran spy's or another's), is worth more than the spy; a spy marches with the force
for it (an escort's task, `WALL_SPY_SHARE` of the campaign's worth where walls are expected). The units it leaves
out hold the turn rather than go in alone.

**The counterstrike** (`bot.counterstrike`). An enemy stack in the open within `THREAT_REACH` of a city of ours is
struck the same way, at the turn's start, the largest first (`COUNTER_TARGETS` a turn): in the open the whole stack
dies with the defender that loses (`Garrison.stack`), so the line is our units beside it in the simulation's order
until it is gone, where its shields - and as much again for the threat (`THREAT_WORTH`) - outweigh the losses
expected (`LOSS_WORTH`). A guard goes out of its city only for a gain net of what the city risks by it
(`Standing.sortie_cost`): beaten, its city stands without it - and where it was the last guard and the stack struck
reaches the city within its moves, the city falls. A stack whose map shield is doubled holds more than its top unit,
and the best of them defends: the hidden unit is taken for the stronger of the owner's best seen and the defender of
the era its cities are drawn in or its kinds seen imply, whichever is later (`tactics.covering_defender`,
`garrison.implied_era`: a people fielding Howitzers holds the advances of the Mech. Inf.'s era; where none of its
cities is known and its kinds seen say no more than the ancient era, our own best if only its attackers have been
seen; a barbarian band keeps the kinds seen) - one such unit a tile, however
many tops a client seat's lagging stack chain shows there. The experiment `CIV2BOT_COVER_SHARE` (H200, off
unless set on; on with `CIV2BOT_ACTIVE_DEFENCE`) weighs an AI's hidden unit at the chance it is that defender (`garrison.cover_share`: `COVER_SHARE_AI`,
`COVER_SHARE_AI_MODERN` for a cover as strong as the Mech. Inf.), in the other runs a unit no stronger than the top;
a player's stack keeps its cover for certain. Another player's units massed beside a city of ours
(`MASSED_UNITS` within `MASSED_REACH`) count as a threat whatever its record (`MASSED_HOSTILITY`). A counterstrike breaks no treaty: where the game asks whether its attack may break one (a stack the snapshot still shows at war after a pause), it cancels - the break is the campaign's own strike's to make, on the campaign's worth.
Behind the experiment `CIV2BOT_ACTIVE_DEFENCE` (H198, off unless set on) the counterstrike reaches further: a stack
also counts where its slowest attacker's walk reaches a city of ours within `ARRIVAL_TURNS` turns
(`tactics.stack_arrives`), the line is drawn from every ground unit that can walk beside the stack this turn with a
whole move left (`tactics.counter_walk`: our own steps, round the zones of control, to a tile with no other enemy
beside it) - each walks there, then strikes - and the line's odds are the measured combat model's. A walker leaves
its city whatever its fight brings: its sortie is priced as the city without it - lost, for good; won, for the turn
until it is back (`Sortie.leaves`, `Standing.away_cost`) - and the city's standing is recounted as it goes out. The
turn away after a win is priced on the evidence, with the struck stack's own share of the city's pressure taken out
(`Sortie.relief`, `defence.seen_threat`): a stack that is dead no longer walks in. A city's last guard is priced the
same way, never barred: out of a quiet city it goes, out of one under threat of its own it stays where the strike
does not pay, and the "not made" line names it. What the kill takes off the nearby cities' risk for a turn
(`relieves`, `Standing.relief_worth` summed, the walker's own city among them) is in the line's gain at the chance
the stack dies, beside the stack's worth (`defence.sortie_line`'s `relief`), and the made and not-made lines log it.
The walker's turn away is priced on its city relieved, never the relief itself, so nothing is counted twice.

**The active-defence pool** (stage B of the active defence, behind the lab switch `CIV2BOT_ACTIVE_POOL` - H202, off
unless set on - `pool.py`, `bot.read_pool`). Our cities are grouped into
clusters by reach: the city whose pool unit (the ground attacker we can build with the most attack and moves a
shield, `pool.fill_score`) reaches the most worth within `ARRIVAL_TURNS` over the known roads and railways is a
hub, the cities it reaches its cluster, and so on with the rest (`pool.clusters`: every city within reach of its
hub, no chain). A cluster's pool is every ground attacker of ours whose own walk reaches one of its cities in time,
whatever its task. A cost function sets how many it wants: each city's worth (its stake, the shields of its
buildings and of the land works around it, `PRODUCTION_TURNS` of its production) against the threat - the raids
expected a turn (the barbarians' rate, the hazard of a neighbour bound by no treaty), each taking the city at its
guards' duel against `RAID_ATTACKERS` of the raiders' strongest attacker, an assault each (the barbarians' strongest
kind shown, scaled by the level, for their raids; for theirs the strongest of the neighbours bound by no
treaty, each at the strongest attacker it showed - a kind at a veteran's attack where a veteran of it was seen
within the memory, whichever of them is in view - or the era's share of our own best where it showed none:
`pool.raid_attackers`, `pool.raid_mix`) and otherwise wrecking
`RAID_WORKS_SHARE` of its works, over `POOL_HORIZON`; and the chance a turn the city falls on the evidence, over
`SEEN_HORIZON`. The k-th unit takes `CATCH` of the loss the units before it leave (the seen loss shared over the
stacks seen in reach), and is wanted while that relief exceeds its shields and its upkeep over `POOL_HORIZON`
(`pool.wanted`): a poor, safe cluster wants none, a rich one at peace one against the barbarians, a rich,
threatened one several. The wanted units are places at the hub the allocator offers our ground attackers
(`POOL_SLOT`, each the k-th unit's relief). Where a hostile stack seen reaches the cluster in time, the places are a
claim a campaign must outbid; valued by the quiet threat alone, they are offered only to an attacker no campaign
counts on (neither enlisted nor given a share of a strike), so they yield to the campaigns - and the first stack
seen re-claims the unit. A short pool is a build in the
cluster's city with the most production, at the next unit's relief less its upkeep (`Needs.pool`,
`Purpose.POOL`), priced like any build. A city whose build is decided before the broker weighs any offer - a yard
of the spaceship plan, a city keeping a wonder for the shields in it (`bot.builds_held`) - is passed over for the
next producer of the cluster (`pool.fill_city`), where the offer is weighed. One `POOL` line a cluster a turn (DEFENCE): its cities, worth, threat,
stacks, wanted, have, places and offer.

**Cities on the way** (`tactics.cities_on_the_way`, `bot.consider_waypoint`). The cheapest way to the target is
searched once more with the foreign cities as nodes: a city costs the turns its garrison takes to clear at the
odds behind its walls, and a people we are not at war with the war besides (`THIRD_PARTY_TURNS`); a treaty
partner's city is no way. Where the cheapest way for the force's lead runs through a city, that city becomes the
campaign's target first - struck as one, like any other - and the force goes on to the city it was on its way to
(`campaign_goal`) once it is ours or gone, or the campaign against it is given up.

**The force's make-up** (`bot.strike_gains`, `Needs.strike_gain`). What a campaign builds is chosen by what each
kind does to the assault: the chance of taking the city with the force there and `k` more of the kind, less without
them, over the shortfall (`k` up to `STRIKE_GAIN_SPAN` - a force far short gains nothing from any single unit),
times the city's worth, each strike net of the war it begins (`operation.built_gain`: a force whose whole strike does not pay for its war gains nothing from being built) - the artillery where walls stand, the bomber where no SAM battery does. While the force is built, the attackers there hold their share of that strike (`operation.gathering`), so the allocator assigns what the broker builds. The broker weighs it
per shield like any other build; where nothing can be fought out, the best attacker by attack per shield, worth its share
of the campaign's worth - what it brings with its force come, over the force it wants whole, not over what is still
short (`broker.force_share`: the last of seven would carry the whole campaign) - times its strength (attack x hit points x firepower over 4) - at most `ATTACK_SCALE_CAP` times
its share (`broker.attack_scale`), so a Howitzer is not worth twelve shares
against a city's guards and works. Each attack logs the
odds the simulation gave it and what came of it (`STRIKE odds`), the measure of the model's calibration. A campaign's force is the fewest of our best attackers that take the city at
`FORCE_ODDS` (`force_wanted`, at most `FORCE_CAP`); where no defender can be named, by size and walls
(`force_for`) and the resistance the assaults meet. An overseas force still to cross asks `CROSSING_SPARE` of it more,
at least one (`with_crossing_spare`), within what the transports carry: a sinking or a unit lost on the way leaves the
strike its fewest.

The build side and the allocator value a campaign's attacker by one measure.
The force being built holds its share of the strike it was built for as a floor under the strike's shares, not
only where those are empty (`operation.floor`): each of the force wanted nearest within the horizon - built ones, and
ours whose place elsewhere is worth less than the share - is offered the force's strike over the force wanted,
discounted to the turn it stands there. The strike the floor is reckoned from is read every turn for every
campaign, short or not (`refresh_full_strikes`): read only while the yards were asked, the floor fell away the turn
after a campaign stood whole, its force left for the others and came back with the shortfall, every other turn.
It is the strike of the force wanted with its shortfall built, whatever the yards are asked: the attackers the floor
brings are not in the force until they are tagged, and a reading over the yards' ask alone fell to nothing the turn
the floor stood, which took the floor away the turn after. Nor do the tagged stand in for the built where they add
nothing: the force wanted all built of a kind is read as well and the better reading stands - ten Horsemen tagged
against walled Musketeers filled the force wanted, and the strike read nothing on the turns they were tagged.
The yards are asked for the shortfall net of the attackers the floor would
give it (`operation.released`), an attacker built is worth at most what the allocator would offer it once built (the
strike's share, or the floor where a place among the force wanted stands open: `operation.build_offer`), the `k`
built count as `k` units, and one that would stand waiting before the force wanted is there pays its upkeep for the
wait (`broker.timely`, `operation.waiting_cost`): attackers are built just in time. A campaign is begun on the offers
the next turn makes (its trial at the floor), a city dropped with none of its force there is begun again toll-free
only once the realm has gained the whole force it wanted (`begin_again_toll`), a city turned away from is remembered
as dropped, the city a force could turn on carries the kept one's stall fade and upkeep (`alternative_carried`) and is
no option where no strike reaches it, and a force in the field whose campaign is worth nothing is turned on a city
worth more than nothing before it is dropped - the drop throws its walks away as surely as the turn.

An attacker built for a campaign whose strike is timed adds to that strike only if it can stand beside
the city by then - out of the city next turn at the soonest, then its way in; one that cannot is worth its gain only
at the chance the strike fails and the force goes again (`broker.missed_strike`, the strike's turn and odds from the
campaign's timing this turn: `bot.strikes_due`). A timed strike that comes no nearer turn after turn - "in 1" and
still "in 1" the next turn, an arrival reckoned a turn away that never comes - is believed the less for it (whole for
a turn, then halved every two: `operation.promise_fade`), so the builds are not held back for a strike that does not
go.

What taking a city is worth (`target_value`) counts what it yields us and as much again in part for its owner's loss
of it (`RIVAL_LOSS`): conquest and expansion in one move. A hostile city near ours is worth the pressure it takes off
them (`RELIEF_WORTH`, at war in full, short of war by its people's hostility), and a city with wonders is worth what
each wonder's effect is worth to our realm as it is - Adam Smith's by the upkeep of our buildings, Leonardo's by our
army, one told ended at nothing, Darwin's Voyage at nothing, its advances given - and a share more for its owner's loss
(`prizes`, `WONDER_RIVAL`; the Wonders of the World read every `WONDERS_EVERY` turns).

An agent is worth something every turn, not only on the turn it acts (`watch_worth`): standing in one of our cities
it stops the espionage of the foreign agents seen about and of the hostile cities in reach (`WATCH_REACH`,
`WATCH_NEIGHBOUR`) and of the espionage the notices have told of against us (`spied`: `SPIED_CITY` an investigation
or sabotage of the city, `SPIED_REALM` a theft or a bribe anywhere, faded - a theft read also from the game's own
"Japanese acquire Space Flight from the Romans!" where we gave, traded (in an audience of theirs or of ours) and lost
no city to them, or an incident came with it: `thefts`), times what the city stands to lose (`WATCH_STAKE` a citizen); and every agent is worth what one at hand may do later (`WATCH_OPTION`:
pass a zone of control, look into a city, buy one; `agent_option`) while another people is in the game, held whole
by the oldest agents on a continent up to the number it has use for (`agents_wanted`: one for every
`OPTION_PER_CITIES` cities and one for every `AGENT_MAP_TILES` map tiles) and shared out beyond it (`agent_share`),
so only the surplus beyond that number is retired; one is built to stand by only once the realm has `ESTABLISHED`
cities. An agent costs no upkeep (`AGENT_UPKEEP`), so retiring one gains only its
break-up. An agent is built in a city from which a watch nobody stands (with what one more adds at hand on its continent,
`agent_brake`) is worth more than an agent kept (`AGENT_KEPT`) - on the city's own landmass, discounted by the walk, the
very offer the allocator makes the one that comes out there (`agent_watches`): more than an agent is ever retired
for, so the one built is kept. (b648's Gordion built a Spy a turn for the realm's best watch, out of its reach, and
retired each as it came out.)
An agent is worth as much standing on the tile of a lone unit of ours in the open (`cover_worths`, `TaskKind.COVER`):
a foreign agent can bribe a unit that stands alone outside a city, not one in a stack - the hostile agents seen
about and the espionage against the realm at `BRIBE_SHARE` a turn, times `BRIBE_LOSS` the unit's shields, over
`COVER_HORIZON`; the same reckoning offers the task and asks the build for an agent.

**Theatres** (`theatre.py`) are the realm's ambitions abroad, reckoned the same way for a settler, an agent and an
army, in three steps. What we want: a continent's free land, in the spaced sites a plan would take there, and each
people's cities on it at what taking them is worth (`target_value`, the wonders' `prizes`). Whether it is plausible:
for the land, how many peoples race us for it (`LAND_RACE`); for a people's cities, how far we outclass it - our best
attacker against its best defender seen, our cities against its own, steepened (`war_odds`) - with the sea between
(`SEA_ODDS`), and what the treasury could buy of them. The means: settle, buy or conquer, each worth what is wanted
times its odds, less its cost. The theatres are surveyed every `THEATRE_EVERY` turns and logged (`THEATRE`). A war's odds weigh every
campaign's choice of target (`favour`): a people's cities are worth from `ODDS_FLOOR` against one that outclasses
us to half again more against one we outclass - the smaller and weaker targets before a war that does not look
feasible.

Across the sea, a city may be bought for a beachhead (`beachhead_worth`, `operations.Foothold`): the city's own worth
(what taking it is worth, `bot.worth_of`, as a war ferry's target counts it) and the crossings it spares the campaigns
we would run from it, both at its chance to hold, less the bribe at the gold weight and the guards it needs. The
crossings spared: for each foreign city within `FOOTHOLD_REACH` of it on its continent, nearest first, what a crossing
from home would cost the force a campaign on it needs (`campaign.force_wanted`) - its riders lost (the attacker's
shields x 1 - `berserk.crossing_keep`) and their keep over the turns at sea (`operation.UPKEEP`; `bot.crossing`) - at
its people's campaign odds (`bot.foothold_odds`: a running campaign's reckoned odds, else the theatre's overseas
`war_odds`), and only for the campaigns we would run: as many at a time as are running, each `CAMPAIGN_TURNS` long,
within `CITY_HORIZON`, each discounted to the turn it would begin. The chance to hold is the one the campaigns price a
war's gains by (`bot.hold_chances`: `war.front_hold` of the owner's whole might - the city stands on its land - and
the other fronts' as they reach us). The guards are one per blow the pressure on the city can deal
(`foothold_guards`, as `garrison_slots` counts them, at least one), each the cheapest guard's shields and its upkeep
over `CITY_HORIZON`. The best one is said each turn ("BEACHHEAD best ..."). From
`BEACHHEAD_MIN` an agent is shipped over on the ferry (`ferry.plan_to`, the same as settlers for a colony), an agent and
a transport built where there are none; ashore, it buys the city as any agent does.

A city may also be bought (`buyable_cities`): one of a people at war with us, and from `PEACE_BUY_GOLD` on one of a
people at peace too, at twice the price ("Subvert city", no incident); never an ally's. The price is guessed at
`revolt_per_size` a citizen, learnt from every price the game names (`REVOLT_LEARN`). Where an embassy shows the owner's
gold and its capital is known, what the game asks is reckoned too (`bot.revolt_price`, by `defence.incite_price`), and it
decides whether the budget holds the city (`bot.named_prices`): no agent walks to a price it will decline, and a city found too
dear is asked again when the treasury, its owner's gold or its size has moved. No agent is sent to buy a capital
(`bot.unsold`): the game offers no revolt there. A city is worth more a gold
what taking it is worth (`buy_worth`: `campaign.target_value`, the worth a campaign counts for the city) at its
chance to hold (`bot.hold_chances`, as for a beachhead), less the bribe at the gold weight - so the cheap ones first,
and gold cheap to a realm whose gold weighs little. A city counts as
buyable only at a price the agent may pay in it (`bribe_budget`: `SUBVERT_SHARE` of the gold above `GOLD_RESERVE`,
the same bound the agent applies to the price the game names). Agents to buy with are built `BUYERS` at a time, the
ones walking to a city counted, and only in a city of ours from which the one built can walk to a buyable city
worth more than an agent kept (`AGENT_KEPT`) net of its bribe and the walk (`agent_buys`, `Needs.buy` per city: the
allocator's own offer to the agent that comes out - the realm-wide need built 48 Diplomats on the wrong landmass in
b649); a spy first. A purchase from a treaty partner is charged its reaction (`bot.betrayal_prices`) - the broken
word (`bot.broken_word`) and that people's war, provoked by a betrayal of ours, at the hostility it already bears us - an
agent in the city declines one of an ally's after all, and a city bought from a treaty partner goes into our own
ledger as `CITY_BOUGHT` and makes that people's units weigh as a short pause's at least (`image.reprisal`, fading
as a breach) - its hostility expected, not its war. An attacker on the rally point
pillages the land an enemy city works (`ChoosePillage`).

### The air arm (`air.py`)

An aircraft's fuel is a number of moves aloft, and where it runs out away from one of our cities, an airbase or a
carrier the aircraft is lost; every plan is a round trip within the fuel. What is struck is what the map shows this
turn: an enemy in the open, or the defender at the top of an enemy city's stack (at lower odds where an agent has
seen a SAM Missile Battery). Only a fighter attacks an aircraft in flight. A strike is worth the enemy's price times
the odds, less our own price times the odds against, flown only above a bar (`SORTIE`); enemy fighters near the
target take from a bomber's strike, and a fighter's strike on them is worth that much more to the bombers. Each
aircraft is offered its strikes and the bases in one flight (`STATION`), and the fuel decides before anything else.
An aircraft in a campaign's strike flies at the city whether or not its garrison is seen this turn: the city is there.
A people a treaty binds us to is no target for a sortie unless a campaign fights through the treaty, as a city's
taking on land: the game's "would break the peace" cancelled, the aircraft beside it would be asked again.
The realm builds bombers for a war with a campaign and fighters where enemy aircraft have been seen; a city with
enemy aircraft about values a SAM Missile Battery, one in reach of nuclear strikes (`air.nuclear_rate`) an SDI
Defense at the strikes' rate times what one takes on every city of ours within `SDI_RADIUS` that no SDI covers
yet (`broker.sdi_worth`) - the units in a city that holds `SDI_STACK` attackers or more at the striker's whole
rate (`air.stack_strike_rate`), since a strike goes for the stack, and in a port our war ferries serve the ship and
the lift each loads there (`bot.staged_stacks`, the riders or the ship's places at `ATTACKER_REF_COST`) at
`STAGED_SHARE` of that, while the ferry serves it and not only while a lift stands inside; once a power has struck, an SDI Defense under way in a city within reach of strikes is
bought with the gold above the reserve, as a missing guard is (`air.sdi_urgent`). An SDI Defense under way and worth
something is the city's own defence (`broker.sdi_under_way`): a city under attack keeps it among its defence builds,
and a guard or a campaign's unit takes its yard only where the change pays for the box it loses (`switch_gain`). A power that has used nuclear weapons goes on using them until the game ends or it is
gone: its hostility is never under `NUCLEAR_HOSTILITY` short of an alliance, its word in a treaty never above
`1 - NUCLEAR_HOSTILITY` (`bot._word`), the strikes' expected toll (`air.realm_strike_loss`) is part of what a war
puts at stake and a pause spares (`bot._realm_loss`), and each of its cities is worth its share of that toll more to
take (`campaign.target_value`). A power whose emissary said "Our words are backed with NUCLEAR WEAPONS!" and that
has struck none yet is priced the same way at `NUCLEAR_BOAST_RATE` (`Belief.nuclear_armed`): every power heard using
them had boasted so first, but a boast is no deed - its hostility and word stay as its treaty makes them. A power
heard using them twice is expected to strike at `NUCLEAR_REPEAT_RATE` at the least while its last use is within
`NUCLEAR_MEMORY`, and a power at war with us once the Manhattan Project stands, whose advances (the embassy's count;
unknown counts) are within `bot.NUCLEAR_ABLE_GAP` of ours, at `NUCLEAR_ABLE_RATE` before any word of it
(`Belief.nuclear_able`) - an SDI Defense is valued where they reach before the first strike lands. The
Strategist never flies a nuclear weapon itself; an airbase between is a job of the improvement plan where no base brings a campaign's target within reach.
A campaign's force gathering at its staging city is a stack the strikes go for: each power in reach counts there at
its whole rate (`air.stack_strike_rate`: a city of the power's known or a unit of its seen lately within twice
`INTERCEPT_REACH` of the stack, on our cities, in the field or at sea alike), not its share among our cities. Where waiting stacked there is expected to
lose more of the force than a short delay (`NUCLEAR_HOLD_DELAY` turns) takes off the city's worth
(`shelter.nuclear_hold`), each attacker waits in its own city away from the staging, and those in the staging go
out to the cities of ours near it, `NUCLEAR_PER_CITY` a city; the march share tagged, or the gathering's end, brings
them in (`bot.nuclear_holds`, the OPERATION line "NUCLEAR HOLD").
Any waiting force - gathering, marching or between assaults, in a staging city, a captured foothold or a fortress -
is placed the same way (`shelter.place`, given `air.stack_strike_rate` as `nuclear`): a shelter where a stack waiting
the strike's turns would be struck at `NUCLEAR_SPREAD_LOSS` or more (`shelter.nuclear_stack`) takes
`NUCLEAR_PER_CITY` attackers at most, those standing there without waiting counted first; the rest go to another
shelter or spread to a tile outside the blast (a tile within one of such a stack is priced `WAIT_NUCLEAR` more) where
they reach it in time for the strike, else stay (OPERATION line "NUCLEAR SPREAD"). The units striking this turn and
those the strike waits for are not moved.

### Negotiation (`negotiation.py`)

When another player asks for an audience (`AudienceRequest`) the bot grants it unless a campaign of ours - the slot's or one beside it (`_campaigns_on`) - is on that
people's city and we are not losing to them (`_not_talking`); a march whose every campaign on the people has had
`FIGHT_ON_PROOF` turns to field its force and stands below `HOPELESS_ODDS` is no reason to refuse - the talks are
heard, and a pause is still priced by its reckoning. In the negotiation window it accepts an offer of a cease-fire or a peace treaty and a gift; a trade of
knowledge or of maps where it is worth it (`parley_deal`, priced as the AI's exchanges are: nothing for a people that
bought a city of ours under a treaty; an advance for an advance unless ours is a research goal traded for one off the
goals' way or speeds their space race more than theirs gives us - never more of ours than of theirs new to us; our
advance for their gold where the gold outweighs what the advance hands them, priced as a demand's gift is; theirs for
our gold at no more than `SALE_SHARE` of the treasury and what the advance gives us; maps for maps only, ours on
cautious terms the same for every player (`map_shown`): the land at peace, where our cities stand at peace with a
player its record trusts or in an alliance, our units only to a trusted ally, nothing in a cease-fire or at war or
to a people with an army massed beside our cities). It declines anything else, and an offer whose Accept Offer the
window greys out. Holding the floor, offers once per counterpart and turn the highest treaty above the one
standing that it would sign itself (`next_move`) - peace at war, with no cease-fire first, which a human seat may
accept at once; an alliance only to a player its record trusts, and nothing to a player that betrayed us lately.
The treaty page refuses some marks and keeps the earlier one on (Peace Treaty at peace leaves Strategic Alliance
marked, under an alliance Cancel Current Treaty), and a Transmit would send what stayed: after each mark the page is
read back, and a choice that does not stand marked ends the window (`negotiation.marked`). Then it ends the negotiation, waiting at most `PARLEY_PATIENCE` for the other side's move. A parley's notices
coming one after another while a unit is activated (a request the game made for us, answered by a seat that is busy)
are answered, and the window played, until the parley is quiet (`PARLEY_QUIET`, at most `PARLEY_STORM_WAIT` a turn),
and the unit is activated after them.

Offers from the game's AI arrive as `Proposal`s and are answered by `_accept`: an exchange of advances is accepted
unless it gives away a goal of the research plan for something not on the way to one (`exchange`), and in the
game's next question (`ChooseAdvanceTaken`) the bot takes the one the exchange was for; a demand for an advance is
met only when refusing is the dearer (`give_in`); a tribute is weighed the same way (`pay_tribute`): against the
expected cost of the war a refusal risks (`_war_cost`: what that people's war alone puts at stake, `war_losses` - the
fog's share in it, so a people out of sight across the sea is not free to refuse - by its might, never under `war.refusal_share` of it - `REFUSAL_CITIES_LOST` of our cities by the asker's
might (at least `REFUSAL_MIGHT_FLOOR`) and its reach to us (`war.refusal_reach`: all of it from our own land,
`OVERSEAS_REACH` from across the sea, less with the distance) - and at war only what the pause it buys is worth, as
the cease-fire then granted is judged - the one reckoning `_accept` signs a cease-fire by (`_pause_reckoning`: its spared
at least `PAUSE_TURNS` of the war's toll, with the war load's toll, and what fighting on wins with the victory a pause
puts off), the pause cut to the share of its span this power's pauses hold (`pause_holds_share`: a demand
in a cease-fire, given or refused, ends in war within 30 turns alike), and nothing where we refused their pause that
turn (`_war_on_cost`; the demand line's `at_war`, `pause_worth`, `pause_spared`, `pause_holds`, `fight_on`,
`pause_refused`): a pause that would be refused is not paid for, in gold or advances - an emissary sent at first contact speaks for a power the
turn's snapshot does not list yet (the game sets the contact flag only after the audience), so the civilization its leader
plays is read before its proposal is weighed (`place_speaker`, `PlayerView.civ_in_audience`, "SPEAKER placed") - with the advance priced by what it gives the asker against
us, `advance_gift_worth`: its research at the asker's advances counted by the asker's share of the powers' menace
(`menace_share`: each power's hostility times the share of its might that can reach us as a front, `front_reach`; equal
menaces, or none read, share it among the rivals - the one power likely to fight us costs the whole research, a remote
friend next to nothing; the demand line's `menace_share`, and `load_arms`, what the war load adds to the arms term), the attack it opens (the
best ground attacker, aircraft or ship against the best of its kind of theirs seen, `STRIKERS`; an advance
that opens Nuclear Msl. - Rocketry - at the whole `ATTACK_GAIN_CAP` once the Manhattan Project stands, at
`NUCLEAR_PROSPECT` of it before, and so too the advance the Project requires - Nuclear Fission - before it stands,
`_opens_nuclear`) times the war they bring anyway (their hostility, in a cease-fire at
least the chance their word fails, `_demand_hostility`) - where the asker is at war with us or has used or boasted
of nuclear weapons, the war at the refusal's whole price by the fronts (`war_cost_whole` times `front_factor`) in full,
and any military advance at `GIFT_MENACE_ARMS` of it at the least (`_gift_menace`) - at war with us that whole war
and the toll its front takes from the campaigns on the others (`front_toll`), never the pause the demand buys, with
the research counted whole against us (menace share 1; the demand line's `load_arms` there is arms times the toll) - the space race only where it
is near - and where the race is read (`space.Race`) an advance on the way to a ship's part is worth the
chance of landing first it takes from us: the asker's landing moved ahead by the research it saves them (a turn of
ours per advance), at the ship's stake (`Race.rival_gain_worth`, `_race_gift_term`); times the war a
refusal adds over giving in (`negotiation.refusal_jump`: by the asker's attitude last seen and its might, as measured
over the campaign's demands, and never below the warned class `REFUSAL_JUMP_WARNED` where the asker's emissary said "We
grow weary of your insolence. Consider yourself warned." at an earlier refusal - the screen's `AudienceEnded` with
`Dismissal.WARNED`, fading on the record's clock - each class the war a refusal brings less the war a gift brings
(`negotiation.gift_averts`: an asker that comes either way is bought off by nothing, and gets nothing) - for every
class (`negotiation.RefusalClass`: warm, neutral, cool, hostile, unseen, warned, answered), measured over the campaign's
demands at peace or with no treaty: within 30 turns warm and cool askers come about as often given as refused, so a
gift to them buys little; in the refusal's own turn a refusal brings war far more often than a gift, so the war the
gift only defers (`RefusalJump.deferred`, the in-audience difference above the 30-turn one) is priced at the blow their
attackers beside our cities strike at once (`truce_exposure`) and added to the refusal's side (`give_in`, `pay_tribute`;
the demand line's `class`, `averts`, `now`, `deferred`, `blow`)), and in a cease-fire the likelier the nearer its end, `_war_chance`: peace bought is the war its
expiry brings averted - as far as the asker's word holds, `negotiation.refusal_adds`, `_truce_word`: given, a
cease-fire with a power that breaks its treaties ends in war all the same; infinite at war with them or while a city of ours taken lately rankles, `GRUDGE_TURNS`).
A cease-fire or peace is weighed by expected loss (`worth_signing`): unsigned, the war goes on with `WAR_GOES_ON`
(`WAR_GOES_ON_LOSING` while that people takes our cities, `TRUCE_ENDS_IN_WAR` for a peace offered in a cease-fire,
which expires into war) and costs what the pause would spare (`_pause_worth`, never less than the cities that
people took from us in the last `TOLL_TURNS` turns, a turn's worth: `war_toll`) and what their attackers within
`TRUCE_REACH` turns of our cities strike from beside them (`truce_exposure`: each city's value at stake by their
attack's share against its defence, each attacker's attack shared among the cities in its reach - it strikes one);
signed, their word breaks with one less their word in the short run (`Ledger.pause_word`: the chance their treaty holds
through the blow the pause averts, `SIGN_TURNS`, at what a breaker's pauses were seen to hold, `PAUSE_KEEPS`; the campaign
a pause gives up is weighed by the same word, while a demand's gift, the guards and the short pause keep the harsher
hazard of `image.py`) and brings back the war there was, at
the chance it had unsigned and the same cost - their forces
strike whether the pause is refused or broken. So a pause gains the war's cost as far as their word holds, a poor word
making it worth little rather than nothing (and no guard is given up on one, `short_pause`) - against fighting on,
which wins what our force can take from them (`fight_on_gain`: their
`FIGHT_ON_TARGETS` best cities by the campaigns' own estimate, `campaign.candidates`, less the attackers still to
build at `SPARE_SHIELD_WORTH` of their shields and put off by `BUILD_DELAY` a turn of the yards' building - those
turns reckoned at the whole realm's shields, not the prospect's `PROSPECT_BUILD_SHARE`; the cities
dropped lately at what beginning them again costs, `begin_again_tolls`, and a city a campaign has gone for
`FIGHT_ON_PROOF` turns at most at what that campaign expects - its record's reckoning, the prospect it is kept on
(the force tagged, given and built), the same estimate as the keep's; the cities not tried yet count (`bot.fight_on_shown`) at
most the best that the campaigns on that people which have had their proof turns expect - 0 where every one was
dropped and a drop of theirs remembered was a real failure (`campaign.failed_drop`)). A campaign on that people younger than
its proof turns voids that cap. What they hand over with the
pause - a grovel's gold and advances, `terms_worth` - counts on the signing side. What the pause spares and what
it exposes are the war's one price (`war_price`): a demand refused at war costs it (the pause's gain
over it), a demand refused at peace brings that first blow beside the war's length and its allies, and a treaty
cancelled at a third's demand is weighed against it. While
we lose, a pause is signed unless fighting on wins more than it spares at their word: a realm that can retake the
city refuses it; an alliance never. A people at war with us is asked for an
audience every `SUE_EVERY` turns, one in a cease-fire every `SUE_IN_TRUCE_EVERY` - every `SUE_EVERY` in its last
`SUE_IN_TRUCE_EVERY` turns - unless a campaign of ours (any, not the slot's alone) is on
it and not talked out of (`sue_for_peace`, `_not_talking`) - and that exception falls when it has taken a city of ours in the last `LOSING_TURNS` turns: a
war being lost is no war to refuse peace in. A people that sends the emissary away is not asked again for
`SENT_AWAY` turns. At peace, a people whose emissaries have spoken to us is asked for an audience now and then and
offered an exchange of knowledge (`Request.EXCHANGE_KNOWLEDGE`) - unless its attitude towards us is colder than
Neutral: an audience is one more chance for it to declare the war its attitude has it set on. The audience is a wager
(`audience_wager`): `EXCHANGE_SHARE` of an advance, at the research one saves the realm now (`_advance_research`), against the war's price (`_war_cost`) at the chance such an audience
ends in one - `AUDIENCE_WAR_CHANCE` by the people's hostility, `GRUDGE_WAR_CHANCE` for one that took a city of ours
within `GRUDGE_TURNS`; a wager that loses is not asked, and judged again `COURT_EVERY` turns on.

Each power's attitude towards us is read where a player sees it: from the Foreign Minister's list every
`ATTITUDE_EVERY` turns ("Hippolyta of the Greeks (Hostile, Peace)") and from every emissary's title ("Uncooperative
Greek Emissary"), and believed for `ATTITUDE_KEPT` turns. A power's hostility short of war is multiplied by it, doubling
with every `ATTITUDE_DOUBLING` steps colder than Neutral and halving as often warmer (`Belief.hostility`), so the
garrisons facing a people whose attitude sours grow before the war rather than after the first city falls. Short of
war a power's hostility is by its treaty with us - `PEACE_HOSTILITY`, `NO_TREATY_HOSTILITY` - and a cease-fire is a
treaty with a known end: of the `PAUSE_RECALL` turns ahead it protects only those it has left before its
`CEASE_FIRE_TURNS` run out (`Belief.truce_left`, its age kept from the turn it was first seen, `Belief.truces`) -
`CEASE_FIRE_HOSTILITY` over those, war's over the rest (`Belief.truce_hostility`): it expires into war, and the AI
attacks the turn it does. Its expiry is no breach.

### The other players, and our image (`image.py`)

**Who rules a people** (`opponents.py`). A player can tell another player from the game's AI: the chat window lists
every other human people met - a person, or a bot at the table - and never the AI (`bot.know_players`, `Opponent`).
The figures a tactic expects of another people's ruler are kept by that kind in one table (`opponents.FIGURES`): the
garrison of a city nothing has been fought or seen in, whether and when its ship is launched, how readily it kills an
agent beside its city or on its way there, whether a city whose mood building was sabotaged still riots when our agent
asks, whether what our agents wrecked is bought back, whether its Democracy falls. A player's are the general ones:
the game's rules as they bind a human seat, and otherwise cautious assumptions about a capable opponent. The AI's
depart from them only where the AI is special - a rule of its own (it never passes through Anarchy, its Democracy
does not fall for riots) or a fixed behaviour of a static target measured in labs and matches (how it garrisons, how
seldom it rebuys or races) - so that what works against the AI never leaks into play against a player. A tactic that
never works against one kind has a chance of nought there rather than a switch. Some figures move with the game's
difficulty (`opponents.figures_for`, the level the Game Profile shows), because the level binds the kinds differently:
its contentment penalty binds player seats alone, so a player's sabotaged city riots the likelier at the high levels
(the AI's cities are as content at Deity as at King); and the AI builds below the rules' cost there (about 0.8 of it at
Deity, none at King), so its ship comes the sooner, while a player pays the rules' cost at every level. A Democracy
that holds the Statue of Liberty still falls for its riots but picks its government again at once, so the fall opens
few of its cities to a purchase; our own Democracy's fall costs a turn with the Statue rather than about five.
Against a player's Democracy one riot is not counted on to topple it, since a player calms the city before its
second reckoning. What is counted on is that a player calms it only to the smallest margin, with luxuries or
entertainers alike. So the plan has two rounds (`bot.democracy_rounds`): Spies wreck two mood buildings of one
city (the Temple and the next seen, the MarketPlace among them), and on our next turn, the city calmed, they wreck
any one still standing, which sets it rioting a second time running. A building its owner bought back appears
only after our move, so it is no target of the second round. The plan wants three mood buildings seen inside and
is priced at the Spies' odds, with a cautious share - an even chance - for a player who keeps a wider margin.
A Temple wrecked alone sets a city rioting only where its margin is thin (`bot.mood_riot_chance`): large cities
with a margin of three or more stayed calm when they lost it. So the riot is counted on only where the player's own
view shows the city near the edge - an investigation's citizens row with happy less unhappy at two or less, the
raised fist seen on the map within the last turns - or where the city is small and its margin unseen.

The other *players* - people, and bots of any make - are where an image matters. Nothing assumes how another player
thinks; each has a ledger of deeds with the turn they happened on, from what the game shows: a treaty with us that
stood another turn, a war declared on us or a treaty with us broken, a city taken, a gift, its units standing at our
cities in peace. **Traits** are worked out from the ledger when asked: *aggression* and *goodwill*, every deed
fading (`FADE`), and the *reliability* - one model of how far a player's treaties with us hold, built from what it is
seen to do and changing through the game (`Ledger.record`, `Ledger.hazard`). Its **trust** is the treaty turns it has
kept with us, one a turn; a breach of its own will wipes it - the turns before were what the breach refuted - and a war
on us that an ally's call brought ("... activate their alliance with ...") where a treaty stood is a breach forced by
the ally (`FORCED_BREACH_SEVERITY`): it weighs a quarter and wipes a quarter. Its **breaches** weigh by their impact
(with us whole, with others half, `OTHERS_BREACH`, where a notice names who broke) and fade slowly (`BREACH_FADE`, half
in `BREACH_HALF_LIFE` turns): a treaty breaker is not trusted for many dozens of turns. Before anything is seen the
best is assumed: `PRIOR_TRUST` turns against `PRIOR_BREACHES` (a breach wipes that prior with the rest). The
**hazard** - the chance a turn of a break - is the breaches over the trust (at least `MIN_TRUST`), and everything is
read from it over the turns it is bought for: a treaty takes off the threat its units carry only by the chance it
holds `PAUSE_RECALL` turns, the turns a guard sent away takes to stand again (`Reputations.threat_weight`; a
cease-fire within the turns it has left); a pause offered is signed or suggested when it pays in the short run, at the
chance it holds through the blow it averts (`Ledger.word`, `SIGN_TURNS`); an alliance needs the chance it holds
`RELIABLE_TURNS` (`Ledger.reliability`) at `TRUSTED` - one that broke none has it from its first treaty, one breach of
its own will some 125 quiet treaty turns on; and our word on a pause is owed over the turns it is expected to hold at
most (`Ledger.expected_length`, under `WORD_TURNS`: `bot.word_turns`), so a counterstrike is not held back beyond them.
One breach after a long peace reads as a break within `PAUSE_RECALL` almost certain at signing, ~61 % ten treaty turns
on, ~24 % thirty on, ~11 % sixty on. A line "trust record" gives, at a breach, a pause offered or suggested and an
alliance answered, the power's breaches (forced or not), the turns since the last, its trust, breaches by weight,
hazard, the chance of a break within `PAUSE_RECALL`, of holding `RELIABLE_TURNS`, the expected length, a cease-fire's
turns left and the decision. Every wrong against us carries a **severity** (`city_severity`, `BREACH_SEVERITY`,
`WAR_SEVERITY`): the capital, a heartland city, a treaty broken; the answer grows steeply with it. **What they
change**: the weight a player's units have in the defence picture (`Belief.wariness`), whether it gets a treaty
from us (`SHUNNED`), and its cities' worth to a campaign. **Our own image** is the same ledger kept about ourselves;
the bot tells each new player once, in the chat, how it deals, and denounces a great wrong. The game's AI peoples
have ledgers too, from the same notices (a cease-fire broken, a city taken, the treaty turns that stood): their
reliability is what a cease-fire they offer is worth (`negotiation.worth_signing`), and once on record (a breach, a
war, a city taken) their units are weighed by it; they are not spoken to, and no grudge is held against them.
A city of ours lost to the people a civil war's notice names ("... influence suspected"),
under a treaty the turn's snapshot shows, is a **city bought** (`Deed.CITY_BOUGHT`, at least `BREACH_SEVERITY`): a
breach in its record (its trust wiped, its units weighed near war's, a treaty with it a short pause), and for
`BREACH_HALF_LIFE` turns no treaty, alliance or exchange of advances with it (`Ledger.betrayal`,
`Reputations.shunned`) - but no war: it is not read as one (`war_seen` is not called), it is no grievance (its
cities are worth no more to a campaign), and a vendetta flag beside a treaty is not read as war
(`Belief.vendetta_apart`).

## Tactical level (`tactics.py`, `moves.py`)

`act()` turns a task and the unit's situation into actions to try in order: Go To towards the target, a single step
for the last tile, fortify or sleep on arrival. Before the task, two reflexes: a military unit attacks a visible
enemy next to it where its death is worth more than the risk to ours - the odds times its shields (the whole stack in
the open, which dies with its defender), more where it threatens a city of ours (`THREAT_REACH`, `THREAT_WORTH`) or
stands on our way (`IN_THE_WAY`), against the odds of losing ours at `LOSS_WORTH` of its shields, never below
`ATTACK_FLOOR` - unless it is a city's first defender or an escort; and a civilian in the open with danger close walks back to the nearest own city. A last step onto a tile where a
foreign unit or city stands is never taken as a walk. Within `approach.REACH` of a city it is marching on, a campaign's
attacker picks the tile it ends its turn on (`approach.py`): a free tile next to the city, or a fortress nearer to
it than the unit stands (on the way in: one at the same distance would be a resting place never left), scored by the attack it can make this turn (`ATTACK_NOW`: beside the city with a whole move left), the turns it takes to get there by the moves the way costs - a railroad's none, a road's a third, as the timing counts its walk in
(`TURN_COST`), the ground at the enemy's turn (`GROUND`: the terrain's defence, a river's, a fortress's double -
a turn ended in a fortress may be worth an attack lost), the others of ours already there (`SPREAD`: a stack in the
open dies whole) and the enemy next to it (`EXPOSED`); it attacks from next to the city, so the city is assaulted
from every side. An attacker waiting for its campaign's strike - the strike timed some turns ahead, or held by a
short pause - waits sheltered where the walk does not hold the strike up (`shelter.py`: a waiting stack
withdraws or spreads out unless the move defeats the purpose it gathered for). Each turn, after the allocation, every
attacker of a campaign whose strike is not this turn is given the tile it ends its turn on (`choose_waiting_stands`,
placed as below). The assignment keeps the campaign's
stand; the turn's move carries the shelter's leg (`SHELTER_LEG`: walked to and held, the ring left out), and as the
strike comes due the timing's `when` falls to the walk out and the unit leaves. A strike due but held back by a pause
we keep with the city's owner - the attack would be cancelled at the treaty's question (`attack_worth` at nothing or
below, or the senate overruling it) - is waited out the same way, an assault's attackers too (`pause_hold`): the test
takes in place of the timing's `when` the turns the pause is expected to hold, a cease-fire's turns left before it
expires into war (`Belief.truce_left`), else `image.PAUSE_RECALL` (the horizon the trust model reads a short pause
by), or the timing's own if that is later. That bound does not swing with the force's position, so a unit sheltered
stays until the pause ends or the strike comes due. Each campaign says one line a turn at its first reckoning, "LM2
waiting for X": the strike's turn (or that it is due), whether a pause holds it, whether a pause holds the strike
itself and its bound (`pause_held`, `bound`), how many went to a shelter, spread, had one for their stand (a city of
ours to gather in), stood alone, in the ring, or stayed because the walk would hold the strike up or no shelter was
near, how many of those stand stacked in the open where the turn leaves them, and the largest extra turns against the
turns allowed.

Where a waiting force ends its turn is set by `shelter.place` (revision `shelter.H99_REV`), which reckons every walk by the timing's own costed way (`_ways_in`, `Belief.walk_in`: terrain, roads,
the zones fought through) instead of tiles a turn, so the attacker whose own arrival is the strike's turn is
*binding* and closes, and the strike's turn is never read back from a shelter that waits for it. The strike's own
force (its minimal mix, below) closes for the turn its own last attacker can stand there (`shelter.own_turn`), not for
one beyond it that the timing would wait for; that one is wanted by the turn after. Where the mix counts on attackers
with other work, it is reckoned again over the campaign's own (`force_mix`). An attacker with
slack (its arrival before the strike's turn) and more than `SHELTER_REACH` off walks on (*muster*); within it, it
goes to the campaign's staging point where it still leaves it in time (a turn at least getting there, then the walk
in, no later than the strike's turn), else to the shelter nearest the city by the costed way that it does. The
staging point (`shelter.staging_point`) is the land tile two to `SHELTER_REACH` tiles from the city, on its land and
with a way in, that is safest against the turns the final advance takes at the force's slowest pace: `STAGE_NEAR` a
tile nearer than `STAGE_TILES` (five), `STAGE_OPEN` where it is no city of ours or fortress (less `WAIT_GROUND` a
step of the ground's defence, never below a fortress), `STAGE_FORT` a fortress rather than a city, `STAGE_ENEMY`
for each enemy unit seen within `STAGE_ENEMY_REACH`, and `STAGE_ADVANCE` for each turn of the advance beyond the
first - a force on roads stages about five tiles out and goes in with one coordinated move, a slow one off the roads
nearer; `STAGE_PAST` by the share of the force on the city's land whose shortest walk to the point passes the city
(by it at most `STAGE_PAST_DETOUR` tiles longer), so the force stages on its own side of the target rather than walk
past the walls to a point beyond; the last turn's staging point is kept unless another beats it by more than
`STAGE_KEEP`, so the waiters do not walk to and fro between points priced about alike. A marching campaign whose timing sees no strike at all (no
force on its way, the chance of taking the city nought) is placed the same way, allowed the timing's horizon
(`operation.HORIZON`) and its line saying "no strike in sight": its force goes to the staging point rather than
standing tagged beside the walls, and it does not count as coming on, so its stall clock runs. A binding attacker's
walk alone would end each turn wherever its moves run out, every unit of the force on the same tile of the same way -
one stack in the open that dies with its defender; instead (`shelter.night_stand`) it ends the turn on the tile it
reaches this turn from which its way in still keeps its arrival (no delay), the best for the night: a city of ours
or a fortress (`NIGHT_SHELTER`), else the fewest of ours on it (`WAIT_STACK`), its ground, the enemy beside it and
`NIGHT_THREAT` for each enemy attacker at war seen within `NIGHT_SEEN` turns that reaches it in a turn of its moves,
times the units of ours it would kill there. `shelter.night_risk` reads each tile's chance of losing its units (the
strike's simulation with ours as the defenders, `operation.field_loss`), and the bot (`h99_night`) weighs the night
against a turn's delay of the strike (`operation.delay_cost_of` on the city's worth): each unit's chance times its
shields and its share of the best strike. Only what a turn waited saves is set against that delay: the sorties the
enemy's cities may make threaten the next night as they do this one (`night_risk`'s `lasting`), so they hold no force
back, unless the strike is worth less than such a night. Where the force departs from a shelter and waiting saves more
than the delay costs, it holds there that turn ("night X: ... -> hold"), at most `NIGHT_HOLD_MAX` turns running - the
threat seen may move off or be struck, but it is not waited out for ever. A force
past those holds is not sent out whatever the risk: it holds one turn more, the night's cost is charged to its
campaign's keep the next turn (`campaign.reconsider`'s `night`, "a night out held enough" in the kept account), and
it goes the turn after only if the campaign was kept with it ("night priced X"). A force already out in the open that a turn waited would save as much is placed
again with a turn's delay allowed (`shelter.night_back`: `night_stand` over the tiles from which its way in arrives
at most a turn later - further back, a shelter, more tiles to spread over), and spends the night there where that
night's risk and the turn's delay together cost less than what is saved ("-> back", counted with the holds). The night's cost is weighed at `NIGHT_SCALE` of what the risk model reads (its fit to the units lost after the nights read); the next turn "night after X" counts the night's units gone against the expected, the lines the scale is refitted from. A unit with slack walking to the muster or to the staging point
(`shelter.walk_night`) whose walk would end the turn short of it, out of a shelter, on a tile where the night is lost
with `WALK_NIGHT_RISK` or more (`night_risk`, with ours already there) spends the night instead on the tile
`night_stand` picks among those it reaches this turn - its own included - from which it still arrives by the
strike's turn, nearest its destination among the equally safe, where that is safer ("walk night X"). Where no shelter is in time, the unit spreads over a tile it reaches this turn, priced by the others of ours
on it (`WAIT_STACK`), its ground, the enemy beside it, the city's walls while the strike is two turns or more off
(`WAIT_WALLS`), the moves spent and the distance from the staging point, and less `WAIT_PILLAGE` where it has work
there - land an enemy city at war with us works, improved, with no city of a people we hold a treaty with within two
tiles of it (`tactics.pillage_owner`, read by `shelter.pillageable` and tactics' `_pillage` alike; one unit a tile),
which it pillages on arrival. Each campaign says its
phase (muster, wait, advance) and staging point when they change ("phase X") and its force each turn (
"force X": wanted - the planned force, never below the attackers tagged to it, as `campaign.reconsider` keeps it -
present within `SHELTER_REACH`, coming with their arrivals, the staging point and its distance, the units idle and
their price this turn and over the campaign so far (`shelter.idle_price`: `operation.UPKEEP` and `IDLE_COST` of
the unit's shields a turn; a unit pillaging is at work), those pillaging, and the units lent in and out), and
comes on (`h99_progress`, "coming on") when the strike's turn,
smoothed (`H99_SMOOTH`), falls to a new low by `H99_CLOSER` or more of the force is present than before - not only
when a unit stands beside the city. A strike that can go now goes with enough on hand: the
later strike must beat it by `ENOUGH_MARGIN` rather than the usual tenth, widened by `ENOUGH_STUCK` for each turn the
strike's promise has come no nearer, up to `ENOUGH_MAX` (`shelter.enough_margin`, `h99_enough`, "enough on hand"
where it sends the force in).

Waiting is a cost, and the placement puts a waiting unit to work where that pays. After each allocation
(`h99_lend`) a campaign whose strike is some turns off - soonest first - weighs borrowing a waiting attacker of
another campaign on its land: one with slack at its lender (it arrives before the lender's strike), not boxed in,
within the zones' reach, the `LOAN_TRIES` nearest by the borrower's costed way in. The borrower's timing with the unit
(`operation.decide` over its force) is set against the lender's with the unit back only the turn after the
borrower's strike and its walk from there (`shelter.loan_back`); the loan goes (`shelter.Loan.pays`) where the
borrower strikes sooner with the unit beside its city by then, and what it gains - with the idle turns at the
lender the loan saves, priced - beats the lender's loss by `LOAN_MARGIN` and is at least `LOAN_MIN_SHARE` of the
borrower's best strike: a lender early in a long build-up loses little and lends, while a small campaign cannot
strip a larger one for a gain within the margin. Up to `LOAN_MAX` loans a campaign a turn; the unit's assignment
turns to the borrower's attack and both timings are read again for the waiting. "loan" says each loan with the
gain, the loss, the idle saved, both strike turns and the margin; "loan ended" says when the borrower's campaign
ends (taken, gone, dropped) or the unit is given another task, and where it went - back to its lender, which counts
it again by the allocator's offers, or elsewhere. The builds are timed the same way (`h99_build_timing`): an
attacker built for a campaign is charged, for each turn it would stand beside the city before the force wanted is
there (`ready_in`), `IDLE_COST` of its shields beside its upkeep (`Needs.idle_share`, `broker.timely`), so
arrivals converge and a unit is not started to idle many turns unless later costs more; "build timing X" says
the turn the force is wanted by and what a turn's wait costs.

A waiting unit takes short work where it is back in time. A *raid* (`shelter.raid`): an enemy
unit of a power at war with us, in the open (no city, no fortress) within `RAID_TILES`, that the unit beats at
`RAID_ODDS` or better from the tile it attacks from - tactics' own fight (`tactics.attack_gain`, the arithmetic of
its `_attack`) - reached this turn with a whole move left for the attack within the zones of control
(`tactics.counter_approach`), with the raid's turn, the way in from that tile and `RAID_SPARE` turns still before
the strike's turn; one unit a target. It is sent to the tile beside the enemy on the shelter's leg, and tactics
attacks once it stands there ("raid" with the odds, the gain and the turns it adds). Else a *guard post*
(`shelter.fort_post`): one of the guard posts (`defence.posts`) within `FORT_REACH` of the staging point, where that
is a city of ours or a fortress, free of others of ours, on ground of `FORT_GROUND` or better, reached and left in
time, for a unit of `FORT_DEFENCE` or more that can stand there alone; it fortifies there ("fortify"). A raider
or a unit on a post counts as at work in the force line, as a pillager does. The force line also carries the
*minimal mix* (`operation.minimal_mix`, a reading): of the attackers standing in the best strike, the cheapest set
whose assault against the garrison expected (attack against defence, terrain, walls, veterans as `strike.simulate`
fights them) is worth no less than the whole's by `MIX_MARGIN`, the dearest left out first, the upkeep of the whole
force counted whatever the mix (the units stand either way). Once the best strike - `MIX_WHEN` turns off or nearer,
taking the city at least `MIX_TAKEN` likely: a strike in hand - has stood above its mix `MIX_STABLE` turns running,
the attackers beyond it are offered on the attack only what they
add at the margin (`operation.mix_extras`: the whole's worth over the mix's, spread over them) instead of an even
share of the strike (`h99_mix_release`, "mix release"), so the allocator gives them whatever else is worth
more - a garrison short of defence, another campaign, a break-up where their upkeep buys nothing - and keeps them on the
strike where nothing is; a loan may take them even where the lender's strike counts them (`h99_beyond_mix`). The
force line says how many stand beyond the mix and what work the allocation gave them. Overseas strikes and the last
resort are left as they are. No shelter takes more of ours than the game lets us pick there one by one
(`World.stack_shown`: a city's window shows 18, a stack's list 9); the next waiter takes another shelter or spreads.

A campaign on a people we hold a treaty with is priced on what the treaty's hold costs its force
(`h99_treaty_hold`, `shelter.TreatyHold`), each turn with the timing over every attacker that would stay on it
(`_h99_stayers`: one with no task, holding, on this attack already, or on a task that pays no more than its share
here - the allocator puts each where it is paid most, so another campaign's attack or a garrison paying more takes
it), reckoned again over those where some would not (`_h99_timing_over`); where none would, the force is released.
The pause is expected to
hold `expected` turns (`shelter.expected_hold`: a cease-fire's turns left; else the owner's expected treaty length by
its record, `image.Ledger.expected_length`, at most `TREATY_HORIZON`), the force's own strike is `when` turns off,
and the turns beyond that are the ones the treaty holds it idle. *Hold* costs the force's idle price over them;
*release* costs a cheap watch's idle price over them and, on the chance the pause ends within the horizon weighed by
`operation.DISCOUNT` to the turn it does (`shelter.end_weight` over the owner's hazard - the reliability model - or
a cease-fire's expiry), `RELEASE_REGATHER` turns of the strike's delay (`operation.delay_cost`) and the force's idle
price while it comes back; *break* is open only where the treaty's go-ahead allows it - `attack_worth` above nothing,
read as the treaty's question reads it but over the whole force (`h99_timing_over`), never otherwise. The go-ahead
open, the break is chosen and timed to the force (`h99_break_gate`, `shelter.break_timed`): a question asked for a
unit of a campaign on that people is cancelled ("break timed") until its strike is due or no more than
`BREAK_NEXT` turn off, so the owner gets no turns between the break and the strike. Otherwise release goes where it
beats hold by `RELEASE_MARGIN`: the campaign's offers are withdrawn but the watch's (the cheapest of the force), the
force's floor (`operation.floor`) dropped and its builds stopped (`h99_released_now`, `h99_build_timing`), so the allocator puts the rest to other
work; a reliable partner's peace (hazard ~0.001 a turn) releases, a short pause or a cease-fire near its end holds,
and a force whose own assembly is later than the pause's end has no choice to make. The campaign itself runs on by
its own reckoning (it may be dropped or turned to another city as before). "treaty hold X" says the choice and
each option's value, a campaign a turn, with the offered that would not stay and the attackers the reckoning left
out (boxed in where they stand, or away from the city's land).

An attacker whose walk to its stand beside the campaign's city the zones of control bar - no way
of our own, and none it fights through (`tactics.way_cost`) - takes another stand beside the city that it reaches by
its own way under the zones as the game applies them (`shelter.restand`: the nearest tile beside the city, a search
of `RESTAND_LIMIT` tiles; a tile of ours beside the city is entered whatever the zones, so the first there opens it
to the rest) and walks there with its task kept ("restand"). Where it reaches none it holds on its task where it
stands for `BOXED_HOLD_TURNS`, counted no arrival meanwhile, rather than giving the march up at once ("boxed
stand"): a march given up each turn shrank the force, the campaign stalled and faded, and its force was released and
tagged to the next campaign on the same city, over and over.

An attacker that tactics finds boxed in by the zones of control on its
march counts no arrival while it stands there, as one whose own way was barred (`boxed_in`). The waiting line carries the revision, the units
`binding` and mustering, those stacked in the open at the tile the turn will leave them on
(`exposed_end`: a unit left to the ring at the tile `approach.stand` picks), those standing stacked in the open
now, where the last turn left them (`stacked_now`), the units idle - within `SHELTER_REACH` of the city with
slack before the strike by the tiles (`idle`) - and those sent to pillage (`pillage`), to raid (`raid`) or to a
guard post (`fortify`), with the loans, the treaty-hold
choices, the raids and posts, and the idle unit-turns of waiting lines whose strike a pause holds (`pause_held`).

The escorts go to the attackers round the city that stand without a defender. A trireme goes one step at a time along a route through
coastal water, a ferry's as any other, and begins a strait only with the moves left to reach the far coast. When the game refuses an action the task's target counts as out of reach for that unit for a while
(a site for a city, for every settler that walks and for the yards; a ferry may still land there),
and the unit loses the task at once; a second refusal in the same turn says the unit is held where it stands and it
skips the turn. A task the game cannot carry out where the unit stands strikes off the site or the job for everyone.

**Go To or our own way** (`moves.py`). The game's Go To is one order for the whole way; it is refused where its path
search finds none, in a war mostly for the zones of control. Before it is asked for, the turn's picture is read as a
player reads the map: where the zones close the way (`Belief.zone_step`, GAME.TXT's `@ZOC`) or the game has refused
the same target to another unit this turn, the unit walks our own way at once (`kit.route`), a few steps in one
order round the zones. A seat whose dragged Go To the game has refused lately walks its own way without asking, for
one try a turn (`BotBase.drag_failing`). A Go To the game stopped at a people we are at peace with (the "would break
peace" question, cancelled) keeps its orders and asks again every turn, the unit never asking for ours: the unit is
woken the next turn and walks our own way for `GOTO_BALKED_TURNS`, where a refused step gives its target up.

**Targets the zones leave open** (`Belief.zone_reach`). Before a task is offered, the allocator asks whether the
unit can walk there at all under the zones of control as we see them this turn, counted at every step of the way: one
flood over the known land per region (shared by every unit standing in it; a unit standing in a zone takes the reach
of the tiles it may step out to), with the foreign units and cities in the way as no tiles of it. A unit that can
attack opens the zones cast only by units of a people at war with us (not a city's); a settler, and anyone facing a
people at peace, does not. Units the zones do not hold (agents, caravans, explorers, ships, aircraft) are not asked,
and a target across the water is a ferry's. A barred target is skipped this turn and the next of the unit's
candidates in rank is taken - sites, jobs, huts, the frontier, refuges, posts and campaigns alike; the last resort's
attackers keep their march boxed (they break the treaty and fight through). Zones we could not see may still stop a
walk; that is learnt only on the way (`Belief.felt_zones`). The time the check takes is in the turn's "turn planned"
line (`zones`, `floods`).
The walk keeps the same reckoning: where our own way finds no step for a unit that can attack because the zones
or units of a people at war with us bar it, it takes the costed way that fights them out of it (`tactics.way_cost`, its
fights priced, none under `FIGHT_FLOOR`) a step at a time; only with no such way is the target given up.

**The costed way** (`tactics.way_cost`). Within `ROUTE_REACH` of its target, a ground unit standing in the enemy's
zone of control or with an enemy within `ENEMY_NEAR` takes the way that costs least in turns, not the straight
line: a step costs its moves over the unit's (`Belief.step_cost`: a railroad nothing, a road a third, else the
terrain), a tile with an enemy on it the fights to clear it (one attempt a turn at the Civilopedia's odds, the loss
at `LOST_TURNS`, no fight under `FIGHT_FLOOR`), the zone of control rules out a step from beside the enemy to beside
the enemy unless a unit or city of ours stands there, a step the game refused lately is left out (`BLOCKED_TURNS`),
and cities are not walked through but the target's. A unit that can attack reads the zones as the allocator does: the step onto a unit it fights is
an attack, which the zones never refuse, and from the tile it cleared it steps on to a tile no other foreign unit or
city zones - two war units side by side are no wall. A log line counts the walks
only that rule finds a way for. A unit that took a step of the costed way keeps to it for the rest of the turn (`tactics.COSTED`) while the target is within `ROUTE_REACH` and a foreign unit or city stands within `KEPT_NEAR`, or the way has led it no nearer the target than where it took its first costed step (a detour round the zones): handed back to the game's Go To there, which knows neither the zones nor the costed way's reasons, it was walked straight back to where it came from, again and again; away from them and nearer the target the Go To walks it in one command where the costed way takes one a step. A way that turns back onto a tile the unit has left by it this turn, from a tile it has left as well, goes round in a circle - the picture flips with the unit's place - and the unit's turn is over (`tactics.LEFT`): one turn back is new knowledge, a second the circle. Boxed in all the same, a campaign's attacker attacks the
adjacent city of the target's people - the city in the way - as a player would; a refused step is followed by
another that still closes on the target before the target counts as out of reach. A siege engine picks no fight of
its own under `SIEGE_FLOOR` odds: it is the force, not a skirmisher. A war ferry lands on a city or fortress of ours
where the shore offers one, else where the strongest fighter aboard reaches the target cheapest by the costed way,
and carries its strongest defender with the engines (`ESCORT_FROM`): a stack in the open lives or dies with its best
defender. Open: the diplomatic cost of a third party's city on the way, and cities of the target's people as nodes
with a capture cost.

**Fight through or go round** (`Belief.passage`, `Belief.clearing_moves`). The campaign's own reckoning of the way in -
the timing's arrivals, the treaty hold, the go-ahead and the campaign's worth all read it (`Belief.travel` from the
target out) - prices a step onto the target's units, or through a zone they cast, at what clearing them costs: for
each blocker one attack a turn at the combat model's odds for our best ground attacker against it on its terrain
(fortified where a defender), its expected attempts and the attackers expected lost at `CLEAR_LOST_TURNS` - the
march's own weight (`LOST_TURNS`), one estimate - in that attacker's moves; a zone costs the sum of its casters, a
zone a manned city casts is no fight at all, and a fight under `CLEAR_FLOOR` is no way. The way round is taken where
its extra moves cost less: one blocker on the straight way is gone round, a long line of weak ones fought through, a
line no attacker of ours beats gone round however far. A target behind a dear wall so reads later and less, and
another can win the slot. A third party's zones are never opened by a fight on the way: its war is a decision of its
own (`THIRD_PARTY_PASSAGE`, or the last resort's price of that war). The "WAY" line (once a turn and target) gives the
choice - fight through, the way round, clear, walled - with the costed way, the way round alone and the straight way
for our nearest attacker on the target's land.

## The turn

The loop is `BotBase`'s (`civ2bot.botkit`); the Strategist fills in what it hands over.

```
start of our turn (BotBase: a city window left open is closed, pending questions answered, a city that shares
its name with another of ours renamed), then on_turn_start():
    world  = p.world.survey()
    belief = update(belief, world, events)
    strategy = reconsider(...)                     if due or triggered
    operations and assignments are reconsidered   (pure)
    city builds, tax rates, revolutions are carried out; a METRICS record is written (tools/bench.py reads it)

during the turn:
    on_unit(active)         → tactics(the unit's task)
    on_decision(d)          → by the typed question or event: ChooseResearch, ChooseGovernment, a Proposal,
                              AlreadyBuilt, AudienceRequest, ConfirmAttack, CaravanArrives ...; the rest gets
                              BotBase's safe answers or the default
    on_parley(talk)         → negotiation.py: accept a treaty or a gift, offer a treaty once, end
    on_city_screen()        → the broker picks the build, the citizens are arranged
    on_end_of_turn()        → the turn's PLAN record; BotBase closes a city window left open and ends the turn
```

## Its log

The Strategist writes its records with `self.log` (stream BOT, `civ2bot.logs`), each about one member of `Topic`
(`topics.py`). Every record carries the turn, a text for a human and the values behind it as fields.

| Topic | What it holds |
|---|---|
| STRATEGY | the posture, the grand strategy's allocation, the last resort (berserk) weighed, begun and ended |
| PLAN | the turn's plan: one record at the turn's end (below) |
| ECONOMY | rates (fields `taxes`, `science`, `luxury`), the tax window's budget (`income`, `cost`, `net`, `maximum`), the luxury the peace wants, upkeep, gold short |
| BUILD | what each city builds and why (`city`, `was`, `item`, `why`), purchases, emergency guards |
| CITIES | citizens arranged, cities fed and calmed, celebrations and rapture; the young realm's pace (`early`) |
| SETTLE | the settlement plan |
| DEFENCE | the cities most short of defence, the guard posts |
| OPERATION | campaigns planned, staged, turned and ended; theatres, waypoints; the timing (`OPERATION`: `strike_now`, `when`, `best`, `now`) |
| STRIKE | assault plans and their simulation (`taken`, `lost`, `gain`), each attack's odds against its result (`odds`, `result`), counterstrikes |
| UNITS | each unit's task, orders and steps (`unit`) |
| FERRY | ships carrying units: plans, reassignments |
| AIR | air bases |
| DIPLOMACY | attitudes, audiences, negotiations, embassies, the image of the other players |
| ESPIONAGE | agents' missions |
| SPACE | the space race: our ship, theirs, the launch |
| TRADE | caravans and freight: routes, deliveries, goods |
| WONDERS | the wonders of the world |
| RESEARCH | the research goal, the advances chosen |
| GOVERNMENT | the government wanted, revolutions |
| EVENTS | the game's notices that called for no decision |
| METRICS | the turn's figures (`turn`, `cities`, `citizens`, `units`, `techs`, `gold`, `income`, `lost`, `government`; `settlers_out` and `traders_out`: the settlers and caravans that came out of the cities since the last turn; `explored`: the share of the map known, `met`: the peoples met, `agents_out` and `explorers_out`: the agents and Explorers that came out, `land_exploring`: the land units exploring, `explorers_wanted`: the explorer need; `sites_listed`, `sites_barred`, `sites_away`, `sites_outbid`, `sites_claimed`, `sites_open`, `sites_cut_off`, `sites_refused`: what became of the settlement plan's sites in the allocation (`operations.SiteCount`); `delivery`: the share of the senate's war price charged, 1 off H209's arm) |
| STANDING | how we stand as the World menu shows it, every `STANDING_EVERY` (10) turns and at the first: `difficulty`, `civs` (the peoples known), `score`, `score_parts` (by `ScoreItem`), `ranks` and `values` (by `Measure`), `top_cities` and `wonders` (by people), `top_cities_ours`, `wonders_ours`, `cities_seen` (the cities of each people met we know of, by people) and `cities_ours`, `seconds`; and each historian's list (`historian`, `ranking`, `order`, our `place` and `of`). `tools/logs.py standing` follows them |
| ADVISORS | the other advisors' reports (city status, defence, trade goods), every `ADVISORS_EVERY` (25) turns, read so that each is exercised |
| TURN | the turn's end, its time, the moves tally, reads that failed |
| MEMORY | the memory taken up after a restart |

The levels follow the library's table: DEBUG for each unit's moves and the alternatives left, INFO for decisions,
WARNING for what went otherwise than planned and was dealt with, IMPORTANT for what changes the match (a campaign
begun or ended, a city taken, the last resort, a launch, a revolution, a treaty), ERROR for a failure.

The PLAN record gathers the turn in its fields, from what the bot holds and what the turn noted as it went
(`note`): `posture`; `campaign` (city, target, stage, force wanted, value, turns since it began, the berserk
target); `timing` (the campaign's strike verdict); `strikes` (each attack: unit, odds, result); `builds` (city, was,
item, why, done); `bought` (city, item, gold, purpose); `rates`; `luxury`; `defence` (the cities most short: need,
strength, risk).

## Experiments (`experiments.py`)

A change whose effect is to be read from matches is played in some of them and not in others. Each such change is a
line in `experiments.Experiment`: a name and the environment variable that sets its arm - `on`, `off`, or `ab`
(the default), which draws the arm from `CIV2BOT_AB_SALT`, a value the starter of a match gives all its seats
(`tools/arena.py` hands the starter's `CIV2BOT_*` settings to the bots; `tools/bulk.py` sets a new salt for every
match). Every seat of a match plays the same arm, and each experiment splits the matches its own way. Without a salt
every experiment is on. A seat says its arms once a run - `experiment: H149 arm on` under the topic `strategy`, with
the fields `experiment` and `arm` - so a reader of the logs can split the seats.

## Personas (`persona.py`)

A match of several Strategists against each other would otherwise hold one style of play many times over. A
*persona* turns the seat's priorities up or down: five multipliers on the base constants of the strategic cost
functions, each 1.0 in the standard Strategist.

| Knob | What it multiplies |
|---|---|
| `expansion` | what a new city is worth, founded or taken (`Weights.expansion` in every posture: a site's worth, the settlers' and explorers' offers, a city bought or conquered), and the EXPAND posture's score |
| `research` | what a beaker is worth (`Weights.science`: the science buildings and wonders, the rates and the governments' science, the research still to do) |
| `peace` | what beginning a war costs (`war_costs`, `war_cost_whole`) and what a cease-fire or peace offered spares against fighting on (`_pause_terms`, `_pause_reckoning`) |
| `anger` | how much a wrong against us weighs (`image.felt`): the grievance that makes the offender's cities worth more to take (`image.retribution`) and that shuts it out of treaties (`image.SHUNNED`) |
| `memory` | how long a wrong is held: the grudge's turns (`image.grudge_turns`) and a betrayal's shut-out (`Ledger.betrayal`) |

A persona changes what the seat wants, never what it knows or what it may do: the beliefs - a treaty's hazard, the
chance a war holds what it takes, the combat odds - are the same in every persona, and a treaty is broken only where
the war's own price says so, at the same price of the breach in the seat's image.

The persona reaches the bot in `CIV2BOT_PERSONA` (`expansion=1.41,peace=0.5`; a knob left out is 1.0), read each time
it starts; without it the seat is the standard Strategist. The seat says it once a run beside its arms -
`persona: expansion x1.41 research x1 peace x0.5 anger x1 memory x1` (or `persona: standard`) under the topic
`strategy`, with each knob as a field. A setting that does not parse is an error in the log, and the seat plays the
standard.

`tools/bulk.py` gives the campaign's fresh matches personas: the first Strategist seat plays the standard, the second
too where the match has three or more, so that every persona has a standard seat in its own world to be read
against; every other Strategist seat draws one, each knob on its own from five levels a factor of √2 apart (0.5,
0.71, 1, 1.41, 2 - even steps on the log scale), by sha256 of the match's name and the seat. The match is filed with
its personas (`personas` in its settings, seat → encoding). Matches from a save, targeted pairs and matches started
by hand play the standard unless asked.

## Running it

```sh
tools/arena.py start bots/strategist --difficulty chieftain --turns 200
```
