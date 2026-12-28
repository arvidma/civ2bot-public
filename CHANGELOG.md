# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The version is in every package's `__init__.py`
(civ2bot, civ2arena, strategist); they are released together. The bot packages' API version (`api` in `bot.toml`) is **2**.

## Unreleased

### The Strategist
- A site for a city is weighed against the job its settler would else take - the best nobody has taken - and no longer
  against the best job on the whole continent, whoever does it; a realm at war or building up no longer marks a new city down for
  its posture, and each city more is charged what it costs the realm's contentment. A realm that stopped expanding left good sites
  unfounded for the rest of the game. Measured at Prince from turn 100 to turn 200, 64 pairs of matches over eleven
  worlds: 17 % more citizens (95 % interval 12 to 22), 22 % more cities, 9 % more shields made, no more cities lost.
- A site for a city counts the shield the game gives a city's own tile whatever the land under it: a grassland without one,
  or a hill, read a shield a turn too low as a site. (A correction.)
- Adam Smith's Trading Co. is priced at the gold our buildings of one gold cost together, as the trade advisor counts them.
  The bot summed the rules' kinds of building instead and read some 8 gold a turn whatever stood, where a realm at turn
  300 pays 80 - a third of its taxes. The Pyramids are priced as the Granary in every city they are, not as shields in the city that builds
  them, and Hoover Dam as power to the factories there are, not as half the realm's shields. (Corrections.)
- Settlers ordered on one land for no site by name no longer fill the count of those wanted for the open sites on another:
  the yards beside such a site were offered none. (A correction.)
- When a yard's build is weighed against another as an order of the two, each is discounted to the turn it stands once. An
  improvement's worth has its own building time in it already and was discounted over it again, so a dear work was put off
  for the next cheap unit, and a half-built one given up for it. (A correction.)
- A trade route's arrows count what the game's rounding leaves: between two cities of ours it drops the fraction twice, and
  the bot counted some two arrows a turn for a route that brings one at most. (A correction.)
- A city whose units take every shield it makes puts its citizens to work for a shield more, at the worth of the worker the
  realm asks for next. Offered no unit it could not keep, it stood on a library at a building's price for a shield, its
  citizens at sea: one city in six under a republic or a democracy made nothing for its yard. (A correction.)
- Near the game's end the tax review counts a beaker only for what the advance it goes to has time to yield. It was worth as
  much on the last turn as on the first, so realms gave half their trade or more to science to the end while guards for
  cities in danger waited for gold. (A correction.)
- The log says each turn what the purchases left unbought and why.
- A building is bought at what it is worth once it stands, and one the city makes for want of anything better is not bought.
  A building was weighed at its worth in the yard's list, which has the turns of its own building in it already, the turns a
  purchase saves, and one made for want of anything better at its cost. (A correction.)
- A building in a city whose units take every shield it makes is bought from its empty box, at the double price where it is worth
  that. The purchase was put off a turn for the box to fill, every turn, and it never did. (A correction.)
- What a broken treaty exposes a force in the field to before its strike is at most the whole force. A turn's loss was
  multiplied by the turns until the strike, so the same units were lost many times over. (A correction.)
- A city's science and taxes are taken at the rates its window was read under. After a change of rates they were read as the new
  rates', which made the buildings look worth far more or far less and could call a revolution the same turn. (A correction.)
- Near the game's end the choice of a government counts science only for what the next advance has time to yield, as the tax
  review does. A revolution for science was begun with as little as nine turns left, too late to pay for its anarchy. (A correction.)
- An agent is no longer sent to buy a capital, which the game never sells, nor a city whose price, reckoned from its owner's gold
  and its way from the capital, is beyond what the agent may pay; and a city once found too dear is asked again when it is within
  the budget, where it was struck off for good. The price was guessed by the citizen alone, and nearly half the agents that
  asked a price of an AI people came away with nothing. (A correction.)
- The spaceship program no longer waits for a rival's ship that is still being built because a last resort against some
  other people would pay. It stood down on an estimate 10 to 20 years ahead, threw away half the shields in the parts' boxes and
  often went on a few turns later. (A correction.)
- While only the yards hold the spaceship up, the tax review weighs each choice of rates by how much sooner its gold would
  finish the missing parts. The rates gave science half the trade with nothing left to research for the ship. In twelve pairs
  of matches from six late saves at Prince the ship was launched 3.9 turns sooner (1.8 to 6.1).
- A city of one citizen no longer fills its box with Settlers it cannot pay for. The game then asks whether to disband the
  city, and the answer that keeps it empties the box: at least 3.7 % of all the shields made to turn 150 went that way, in nearly
  every match. The turn the box would be lost it is kept in a dearer unit until the city has grown, or goes into the best other
  build. (A correction.)
- A city of one citizen that will not have grown when its Settlers' box is full builds one unit first, where a settler begun after
  it still finds the city grown and the city keeps the unit for nothing. Never two for one settler. (A correction.)
- A city that could not feed a settler for a turn no longer builds or buys one. Under a republic a settler eats two food, and a city
  of two on plains with an empty food box lost it to the famine before it had walked: one in eight of the settlers built under a
  senate to turn 120. (A correction.)
- A city's citizens are looked at again when a tile nobody works comes to give more than one of theirs: a road or an
  irrigation finished, a tile seen at last or let go by a neighbour, a new government. They were arranged once for each size and
  build. The food a Harbor adds at sea, a senate's trade and what a city's settlers eat count as the tiles are chosen, and
  a neighbour's tiles are those it works after its last change, not before. (Corrections.)
- A Diplomat or an Explorer sent to see the land beside a treaty partner's city goes there. It weighed each evening the chance of
  being sent home against one night's delay on a tile out of their reach, and since the last tile was as dangerous every evening it
  stood where it was for good: one turn in seven of the scouts' to turn 200 and half of them after it. A stop for the
  night is now always nearer the goal than the turn began. (A correction.)
- A trireme's ferry crosses a strait one tile wide. The way from the pickup to a landing reached from the same tile read as none, so
  the ferry was planned while the ship was away and given up the turn it arrived, over and over. (A correction.)
- A scout under way by ship keeps its goal's own worth while the goal is open. Each land was read by its best tile alone, so a voyage was
  given up the turn another tile of the same land came to be worth a little more. (A correction.)
- No second scout is shipped to a land where one has just stepped ashore, and the line of a ferry given up says whether its
  target is worth nothing now or no way there is left. (A correction.)
- No Settlers are ordered for a site, or for land still unseen, that no city of ours has a way to, foreign units or their zones of control across them all.
  The settlers that stood were refused such a site, but the yards went on building more for it. (A correction.)
- Nor does such a site keep idle settlers from the ships any longer, nor Map Making from being asked for: a realm shut in on its own
  land let its settlers stand there with free land over the sea. (A correction.)
- A new player met in a network game is greeted the same turn: the turn's notice stood in the way of the chat, and the greeting
  was refused every turn until the list of players was read again. (A correction.)
- A colony's ferry is no longer planned for an idle settler to a site on the land it stands on. The turn after, that site was
  worth nothing to the ferry, which was given up and planned anew: most of the colony ferries so ended after turn 200. (A
  correction.)
- An experiment, off unless `CIV2BOT_BUY_BY_NET` is set on (H232): the turns a purchase saves are counted at the shields a
  city's units leave its yard, not at all it makes.
- The turn's figures in the log tell how many sites a city of ours builds a settler for (`sites_yards`).
- The log says "CAMPAIGN looked at" for a target reckoned from a home port, and "CAMPAIGN staged" only for a campaign under way.
- The tax review reads a young realm's science off the income the tax window shows for each choice of rates. The game
  splits each city's trade by itself, the taxes first, so a city making one trade gives no science at 50 % and one
  beaker at 60 %; the review priced a point of science by what the present rate made, read it at nothing, and kept
  it at nothing. About a third of the seats at Prince and King passed reviews so before their first government - one
  learned a single advance in 72 turns. (A correction; the switch `CIV2BOT_RATES_AS_SHOWN`, H219, turns it off for a
  comparison.)
- An exchange of knowledge is priced at the research an advance saves the realm now, as one offered in a trade is, not
  at an early advance's flat worth, when an audience is weighed against the war it may bring. (A correction.) The log
  says what each such audience taught, and METRICS what became of the settlement plan's sites.
- A city of one citizen is razed as it is taken: no notice, and nobody's city on its tile. It is put down to the people at
  war with us whose attacker was seen nearest, so the war reads as one being lost when they offer a cease-fire. (A
  correction.)
- A cease-fire offered by a people that broke an earlier treaty is no longer refused for that alone. A breach was priced
  as a war sure to strike, against a war going on unsigned that strikes half the time; now it brings back the war there
  was. Such a pause is worth little, but it is signed where nothing is to be won by fighting on; no guard is given up on
  it, and with a people we can take cities from it is refused as before. (A correction.)
- Where conquest is a victory to seek, a cease-fire is no longer refused for the victory it puts off by a realm with no
  conquest to put off: fighting on wins nothing, no campaign is on that people, and the attackers it has are too few for
  any city of theirs. (A correction.)
- Before a war is begun by breaking a treaty, the break - our word, the fronts it opens, a senate - is charged to every
  city the campaign could go for, not only to the one in hand. Under a cease-fire each city turned on the next until the
  tries ran out, and a realm of 85 cities under bloodlust built no attacker for 130 turns. (A correction.)
- A bot started from a save without its memory counts what each city pays for its units once, instead of taking every
  unit to cost 0.6 of a shield and breaking up guards that cost nothing. (A correction.)
- What each city pays for its units is counted from the units' homes at the turn's start, where it was kept from the last
  time the city's window was read - so a new government's cities went on keeping their units for nothing. No city
  gives up more fighters than it pays for. (A correction; the switch `CIV2BOT_SUPPORT_COUNTED`, H223, turns it off.)
- A guard has one price, asked for and kept. The yards built guards at what they take off a city's risk and never counted
  their keep, so more than a quarter of those a republic's or a democracy's yards were set to were worth less than breaking them
  up gives; now the keep is charged as the break-up is credited it, except for a city's first guard, a guard that
  replaces another, and a city in danger. No guard is broken up for less than its city loses by it. Two log lines a turn
  say the guards given up and those not built, by their price. (A correction.)
- The choice of a government charges a guard its cities lack at no more than the guard would be worth: one worth less than
  its keep is not built. (A correction.)
- The choice of a government charges guards for no more cities to come than the realm has gained in the last 40 turns: the
  settlement plan lists twelve sites from turn 120 on, where three cities are founded. (A correction.)
- The GOVERNMENT line says the luxury rate the peace plan sets for each government, before what is added to it
  (`guess_rates`).
- METRICS `support` is counted by the units' homes; what the cities' windows last showed is `support_shown`.
- A city across the sea stays a campaign's target after a force of ours has landed beside it. A land with a unit of ours
  and no city counted as home land with no city to set out from, so every city on it dropped out of the reckoning: under
  bloodlust a treaty with the last rival, a single city, could no longer be broken from the turn the force stood ashore,
  no force ashore could turn on a second city there, and fighters left on such a land were kept for nothing. (A
  correction.)
- The alliances of a destroyed people are forgotten with it. (A correction.)
- The experiment `CIV2BOT_HOLD_BY_PROSPECT` (H152) is retired off: it did nothing in two sets of save pairs, and its
  event is too rare to be read.
- A wonder's shields left over (a race lost) never go into the Manhattan Project: it arms every people with the bomb.
- The experiment `CIV2BOT_FUND_LUXURY` (H210) is retired off: no effect seen.
- A treaty that stands beside a vendetta earns the partner's trust for every turn it holds. A peace signed after a
  war read as about to break for as long as it lasted, and breaking it was priced as a free war.
- Breaking a pause we were paid for costs our word for a cease-fire's length, fading, not only in the first two turns:
  a peace taken for gold was broken on the third turn at no price to our word.
- A power reported using nuclear weapons is reckoned twice as strong an enemy, and under the conquest's pricing a
  war's cost is shared only by the cities it is expected to take; bloodlust's waived entry into its next war covers
  only a war expected to hold at least half of what it takes. A fresh peace with a nuclear power was broken at a war
  charged nothing, and cost four cities in two turns; the seats that kept such a peace lost none, those that broke it
  lost 9 to 14 cities in 30 turns. (The experiment `CIV2BOT_WAR_HELD_SHARE`, H212, folded in.)
- A guard bought for a neighbour is offered its place there at the price its purchase was made at (the duel's where it is
  more than the risk curve's), not at a second guard's share on the curve. Such guards were broken up the turn they came
  out three times as often as guards bought for their own city. (A correction; the switch `CIV2BOT_BOUND_PLACE_DUEL`,
  H217, turns it off for a comparison.)
- The experiment `CIV2BOT_WEARY_BY_PLAN` (H213), which charged a senate's unit sent out of a city at least what the
  discontent it leaves at home costs the whole realm in luxuries, is retired off: no effect seen - the senate's luxury
  ran lower with it at King and higher at Prince.
- The tax review counts the purchase reserve and every guard in danger left unbought as gold the treasury will spend,
  not gold piling up idle, and while those guards lack gold it keeps no preference for the rates in force. A
  democracy at war kept 20 % taxes with an empty treasury for twenty turns while three guards in danger stood
  unbought, and seven cities fell. In two pairs of runs from one late-war save the seats that counted the guards'
  gold lost 10 and 8 cities where the others lost 18 and 12, and fresh matches lost fewer cities with it at every
  level. (The experiment `CIV2BOT_GUARD_GOLD`, H214, adopted: on in every match, its switch kept.)
- The front's duel of a city held by many guards against weak attackers reads the guards' wear to a few levels once
  it would follow more than a few hundred outcomes: a turn spent six minutes there, and the bot was started again.
- The tax review reads the treasury as the turn's purchases left it, not as it stood before them.
- The space race reads our own spaceship as it stands this turn, not as last turn's report showed it. On every turn
  a part was finished, the city that built it had emptied its box while the part was not yet counted in the ship,
  and our landing read seven to twelve years late (the launch turn's complete ship among them), with every choice
  priced by the race swinging with it.
- A city's fall is read in the attacking units' own
  terms (hit points, firepower, veterancy; walls not counted against a Howitzer), and a guard in danger that would not
  change that fall, even three such guards more, is no emergency purchase: it is bought only where the fall it takes
  off is worth its price. Reading the front that way before bought more than twice the guards' gold for the same
  losses: against veteran Howitzers in number a guard more was a guard more lost. Under the same experiment each city
  reads the front that bears on it - the strongest attacker at war among the units seen within its reach - rather than
  the strongest anywhere, and a bomber fights once a turn: a veteran Bomber read at three fights and applied to every
  city put a coastal city's fall at certain where it was about even, and it bought guards for a city that held
  without them. In two pairs of runs from one late-war save the seats reading the front this way lost 3 cities where
  the others lost 7 and 5, and spent a third and nine tenths of their gold on guards. (The experiment
  `CIV2BOT_FUTILE_GUARD`, H215, adopted: on in every match, its switch kept.)
- A last resort against a rival's spaceship reads its force through the anarchy a republic's or a democracy's war
  on a treaty partner brings, and once that anarchy is under way, through the turns left of it rather than as if it
  lasted to the landing. Three such last resorts set off their government's fall and were dropped in the anarchy the
  next turn, the force read at the anarchy's income and shields for the whole span.
- A last resort against a rival's spaceship under a treaty with its target reads, from its first turn, the war its
  break brings: the force thinned by the target's side from the break, its walk in and a short lead before the
  strike. Four such last resorts began at peace at full odds, broke the treaty by sabotage, and were dropped at no odds
  once the force stood at the border, our own ship's landing eight to eleven years later for nothing.
- A spaceship flies a third slower without Fusion Power, and every design, our own and a rival's read from its
  report, is now flown so. Before, a ship was always flown at Fusion Power's pace: a realm without it read its
  landing five years early, chose too few component pairs, and a rival's ship read nine years early.
- In a space race, research prices Fusion Power by the landing its quarter off the flight moves, where it can be
  learned before our launch. Before, it weighed nothing in a race bound by the yards: a ship launched without it,
  the advance on offer for twenty turns, and lost the race by a year.
- An advance of our own counts as known the moment its notice comes, so the research chosen right after it is not
  steered toward the advance just learned.
- A ferry no longer takes a rider that rests below the units the game shows on its tile: in a crowded port such a
  unit cannot be picked to board. Artillery deep in a port of up to 79 units were chosen and refused for a hundred
  turns. A rider that comes to rest down there while its ferry gathers leaves the ferry, which sails with the others.
  A ferry's ship on its way under the game's Go To below its riders is left to the game: woken and refused, it had
  ended the ferry as if the ship had no way to the landing.
- Under a republic or a democracy, a city calmed into a famine that will starve it away while its units are out of
  our cities has those units priced against the city itself, and broken up where they are worth less, at the next
  turn if the moves were over. Such a city kept its entertainers and starved away within a week.
- In the negotiation window with a person (or another bot) it trades: knowledge for knowledge, knowledge for gold
  either way, and maps for maps, each priced as the AI's offers of the same are, the maps shown on cautious terms.
  Before, every trade a person offered was declined.
- Personas (`persona.py`): five multipliers on the strategic cost functions' base constants - how much new cities,
  research and peace are worth, how much a wrong weighs and how long it is held - given in `CIV2BOT_PERSONA` and said
  once a run in a `persona:` line. They change what a seat wants, never what it believes or may do; without the
  setting the seat plays the standard Strategist.
- A greeting to another player that the game would not take (a notice up as it was said) is said again on the next
  look; before, the player was counted as greeted and never told how we deal.
- A pause offered by a people that broke a treaty with us is weighed at what such pauses were seen to hold: right after a
  breach the record read one in ten as holding five turns, where eight in ten did. The campaign the pause would give
  up is weighed by the same word; a demand's gift, the guards and the campaigns kept through a short pause go by the
  record as before. (A correction; no gain claimed.)
- A city's guard is called obsolete beside the best guard the realm can build, not beside a better one it has come by. With
  one Musketeers and no way to build another, every city guarded by a Phalanx asked for a better guard, was given
  another Phalanx, and asked again. (A correction; no gain claimed.)
- A republic's trade against a monarchy's, and the city a trade wonder goes to, count the trade each city's own tile makes: a
  road's, though the map shows no road there. (A correction; no gain claimed.)
- A beaker is no longer worth half as much again for a space race the realm cannot finish: where the advances a ship's parts want
  cannot be had in the turns left at three times its pace, the research, the rates and the choice of government leave the race
  out. A small realm at war gave up its monarchy for a democracy 29 turns before the end on that worth. (A correction.)
- A guard in danger waits a turn where the box is empty and the wait saves more gold than the danger of that one turn costs: the
  game asks twice for an empty box. Never with an attacker within two turns, in the capital or in a yard of the ship's. (A correction; no
  gain claimed.)
- When a yard's build is weighed against another as an order of the two, the shields the change throws away are charged: with both
  built, all that comes after them is as much later. Left out, a unit worth hardly more than its wait took a half-built
  work's yard. (A correction.)
- A change to a cheaper build is charged what the box holds beyond its cost, which the game throws away: Settlers a turn from
  done made way for a Diplomat, or a Caravan for a Phalanx, as if the change were free. (A correction.)
- The opening builds a scout again when the first has been called home to guard a new city. Its order was one scout and
  then settlers, so a young realm that asked for its land to be explored had nobody out for a third of the turns to 65. (A correction.)
- A campaign's force closes on a city for the turn its own attackers can be there. It waited for the last attacker that added
  anything to the strike, which was told to wait too: eighteen stood a turn from a city for twenty-two turns. (A correction.)
- Which attackers a strike on a city needs is reckoned over those its campaign has, where the strike over every attacker offered
  counts on some with other work. Told that the others would do, the campaign's own waited a turn behind. (A correction.)
- A force a turn from its strike no longer waits for a danger that waiting does not take away. It was held in its shelter or sent back
  whenever the night before the walls was risky, though it was mostly the city's own garrison that threatened it, the next night too. (A correction.)
- A unit given new work while it walks to its old, on a turn with no time left to wake it, is given its order the turn after.
  It was not asked again and walked the old way to its end. (A correction.)
- The posture of conquest is for a campaign that runs, or ended a few turns ago. The realm took it for the best foreign city
  in reach, priced by the force that city would want, while a campaign's own beginning, priced by the force that can come,
  was refused turn after turn: at Prince a fifth of the turns from 100 to 199 stood so, its yards on a conqueror's prices and
  no campaign under way. A campaign is still begun under any posture. (A correction.)
- A campaign against a treaty partner is no reason for the posture of conquest while the treaty's own price has let its force
  go: nothing is built for it and nothing marches. (A correction.)
- In a world of 255 cities, the most the game holds, no more cities are planned. The order to found one does nothing there and says
  nothing, and the bot went on giving it every turn and building Settlers for it. It learns it from foundings that give no city
  and tries again after thirty turns. (A correction.)
- A despotism is no longer wanted while another government than the one held is worth more as read now. Only governments held
  before are drawn down by what was read under them, so a despotism could come out above a better monarchy, and as no
  revolution is begun for one the realm stood still, up to 44 turns in eight seats. (A correction.)
- A wonder the Science Advisor has told us is over is worth nothing from then on: ours, or in another player's city. The bot
  went by our own advances alone, while any people's ends it. The game tells it of the players' wonders only. (A correction.)
- Darwin's Voyage is priced as two advances at what one is worth in a trade, which grows with those known, and as nothing to who
  takes the city it stands in, for its builder has had them. It stood at a flat price, a sixth of the trade's when Railroad
  comes. (A correction.)
- No city begins a settler for a site another was refused the way to in the last five turns, as no settler that stands is
  sent there. (A correction.)
- The points a wonder brings weigh next to nothing, where they stood at 1.5 shields a turn and could order a cheap wonder worth
  little else. (A correction.)
- A yard on a wonder that has ended, or that another people has completed, turns to a wonder worth building or to useful
  work, and no longer counts the half of its box the change takes as a loss; with nothing worth building it finishes the ended
  one. A yard whose race was lost with no other wonder to turn to stood on it to the end of the match. (Corrections.)

### The API
- A wonder whose effect has ended is on `Production.options`, as on the game's build list, with `BuildOption.ended`. The game writes
  a star before its name, and the row was left out as one nobody knew. (A correction.)
- The map no longer stays at the one zoom where the game centres the view anew on nearly every unit it brings up: a round
  world a little wider than the view (100 columns at tiles 24 px wide, 150 at 16). Picking a unit took 2 to 4 seconds there
  instead of 0.3, for the rest of the match. A far Go To takes the next zoom out instead. (A correction.)
- The log's records of a turn's start carry that turn's number. Where the game turned while the bot's loop waited for it, they carried
  the number before: up to one turn in five in a fast game. (A correction.)
- `civilopedia`: whales give 2 food, 2 shields and 3 trade, as in the rules (they read 2, 1 and 2). (A correction.)
- `parley_barter` and `parley_map_exchange` build a barter (advances, gold or a map each way) or a proposed map
  exchange to the page Transmit Offer sends; a long list in the window is read whole and scrolled to the row ticked;
  `Parley.greyed` names a button drawn greyed out (Accept Offer on an offer asking for what we lack), which `buttons`
  and `accept` leave out; a proposed map exchange reads as the same map in `gives` and `wants`.
- `tools/parley_test.py` trades knowledge, gold and maps between two seats on the new fixture `parley.sav`.
- `civilopedia.tile_yield` gives a city's own tile a road's trade (`city_center`), as the game does.
- `civilopedia.zone_owners` reads the zones of control as the game does: a unit casts one from a tile of land onto tiles of
  land, whatever kind it is - a plane over land too, nothing aboard a ship, and none on water. A landing beside a foreign
  unit read as barred. (A correction.)
- `Spaceship.fusion_powered` (the report's fuel line, "Fusion Powered!") and `space.flight_years(mass, pairs,
  fusion)`: a ship whose people lacks Fusion Power flies 7.5 years a ton per unit of thrust, not 5.6.
- The example ExpansionBot no longer orders a settler to found a city again on the tile where the order gave nothing, as when the
  world holds the game's 255 cities: it asked without end, and the turn never closed. The settler is automated instead.

### The arena
- `tools/arena.py suspend` pauses a match to go on with it later: the referee saves the turn standing (asked on its
  status server, `POST /save`), the containers go, and the bots' memory, the referee's data and the compose file
  stay. `tools/arena.py resume` starts it again from that save with the same seats, bots and settings, and a seat for
  a person is waited for in the lobby again, its joining instructions printed as at the start. A suspended match
  blocks a `start` of the same name until it is resumed or taken `down`.
- A setting for one seat alone, `CIV2BOT_SEAT<i>_<NAME>`, reaches seat *i*'s bot as `CIV2BOT_<NAME>` and no other bot.
- `tools/bulk.py` plays a persona in every Strategist seat of a fresh match beyond the first (and the second, in a match
  of three or more), drawn by the match and the seat, and files the match with them: the matches of Strategists
  against each other hold more than one style of play.

## 0.11.0 - 2026-12-18: three projects, and a Strategist that holds what it takes

### The repository
- `python/` holds three projects: `python/civ2bot` (the API, distribution and import `civ2bot`), `python/civ2arena`
  (the match harness: the arena, the supervisor's rules, the log server and store, results, standings, capacity and
  the scoreboard, import `civ2arena`, formerly `civ2bot.dev.*`) and `python/strategist` (the Strategist, import
  `strategist`, formerly `civ2bot.bots.strategist`; distribution `civ2bot-strategist`). The Strategist's project is
  its bot package, and `bots/strategist` links to it. All three share one version.
- `tools/unit.py` runs the three suites, mypy in each project and the checks that keep them apart;
  `requirements-dev.txt` installs the three for mypy and an IDE. `civ2bot.dev.rules_fixture` is a standard-rules
  `Rulebook` for a bot's own tests.
- `BotBase.MEMORY_MOVED` lets a bot whose package was renamed recall a memory kept under the old name.

### The API
- A spaceship module finished beyond whole sets is answered with the kind that keeps the ship's chance of success
  highest (`ChooseSpaceshipPart.best`); the scarcest kind on a tie had made a fourth module on a one-set ship a
  Habitation, and the ship launched at a third of its chance.
- City plans: an ally's unit never bars a tile, a plan waits for the game's turn start, a worker under another
  player's unit is not released in a trial, and an undo the game overran is a typed stop that says what it stood on.
  Under size 5 an entertainer stands for a taxman taken onto the land.
- A Go To begun from View Pieces is brought back to Move Pieces and dragged.

### The Strategist
- **Combat** is weighed by a combat model measured against the game (the barbarians' attack by level, a defender
  that beats an attack off promoted for the next), for its own attacks and the enemy's alike.
- **Defence:** a city's last guard is priced, not barred from leaving; a unit hidden under a stack is estimated as
  the defender of the era the stack shows, at most one per tile; a campaign's rally moves to where its force can
  reach under the zones of control; an escort is never offered more than the campaign it guards; a river's defence
  is read as the combat model reads it.
- **Campaigns:** the full strike is read over the force wanted built; a campaign on a city that changed hands is a
  campaign on its new owner; a resting attacker below a stack's shown top is not planned as a striker; no war
  mission runs under a pause signed the same turn.
- **Governments:** no revolution for a gain within the readings' noise unless the government held is failing; the
  luxury and tax rates set are those the valuation reads; Fundamentalism drops the riots' luxury at once, and a
  revolution leaving it opens with the first turn's margin.
- **Cities and settlers:** no citizen is planned on a tile a foreign unit bars; a tile takes one remaking at a
  time; a change of terrain missing from the Orders menu waits for the menu's rebuild.
- **Ferries and colonies:** a colony ferry claims the sites its worth counts, and settlers on land leave them to it;
  settlers aboard walk the land of their port; a landing whose riders stay aboard is given up after three turns; a
  passenger boxed in on its walk to the port rests instead of being woken every turn, and leaves the ferry after
  five.
- **Units:** a held unit whose Go To balked at a treaty is woken; a unit number the game reuses under another home
  city is a new unit, not the dead one with its task.
- **Diplomacy:** a proposal before the turn's first reading reads the turn in the audience; a refused demand in a
  cease-fire keeps the cease-fire's own reckoning; a cease-fire no longer presses a garrison as for a war foreseen.
- Fixes: no division by zero when a rival's whole ship stands still between readings.

### Tools
- `tools/arena.py`: matches started side by side build their images one at a time.
- `tools/bulk.py target` makes on/off pairs for an experiment (`--arm`) and from a save (`--save`), and queues only
  the pairs that fit the free ports.
- The game image is built with Wine without its recommended libraries, only those the game uses.
- Simultaneous moves: the game profile is read, no Enter is pressed blind, and the supervisor knows the mode
  (still unexplored as a way to play; see the roadmap).

## 0.10.1 - 2026-12-14: bug fixes

### The API
- A negotiation page that has sent our offer ("Our offer has been transmitted. We await a reply.") reads as waiting
  for the other side (`Parley.waiting`), not as our move.
- A tile's stack order follows the links through units that stand off the map for a moment while they move, so the
  top unit of a large stack is read right and no unit is offered for orders the game then refuses.
- `kit.remember_sightings` forgets the units remembered on a tile that the map now draws with a lone foreign unit.

### The Strategist
- It no longer ends a negotiation a second after its own offer: it waits for the answer as long as it waits for any.
- It no longer fails pricing a senate when it holds a government without knowing its advance (the Statue of
  Liberty offers every government), and it values the government it holds among those it can choose.
- A campaign's full strike is read over the force it wants built, so the floor of attackers it asks for no longer
  falls to nothing on every other turn, whether the attackers already tagged add nothing or are not tagged yet.
- No unit is bought in a city that was in disorder as the turn began, which the game refuses for the whole turn;
  an empty such city has its guard bought in a neighbour and walked in.
- A city taken between two other peoples is no longer read as a city of ours lost when one of ours bears its name.
- A city's mood is kept with the government it was read under, so moods read before a revolution on the same turn
  no longer speak for the new government.
- The campaign reviews' trial allocations are faster on late turns, with the same decisions.
- Ferries' landings are faster to plan on late turns: the way from a landing to its target is searched once a
  turn, not for every ocean tile beside it, every sea and every ferry.

### Tools
- `tools/arena.py start` writes every line of a match's terminal with a time, a level and a source, and Ctrl-C
  stops the match cleanly.
- `tools/api_test.py -j` slots use ports of their own, clear of a match in progress.
- The game container starts without warnings of its own making.

## 0.10.0 - 2026-12-11: a seat for a person among the bots

### Play against the bots
- `tools/arena.py start --human` gives a person a seat beside up to six bots. The person joins from their own
  Civilization II through a game port published on 127.0.0.1 alone, or plays in the browser (`--human-browser`). See
  the guide "Play against the bots yourself".
- The referee waits for the person in the lobby, does not take a long think for a stall, tells of a person's game
  that died (their people under the AI) and hands the people back when they join again. `supervise` restarts a bot
  without resuming a match that has a person in it.
- `tools/human_test.py` tests the person's seat without a person, from a game outside the match's networks, with
  one bot or a full table (`--bot` once for each).
- `start --screen WxH` sets a match's screen size.

### The API
- Peoples are typed objects throughout, told apart by the game's own data where their names are blank or shared.
  The DLL marks the people in a dialog's parameters.
- New readings: the walls and era drawn on every known city, a city in disorder, an investigated city's citizens row,
  unit support and discontent as the city window shows them, and a foiled theft. `PARLEYWAITING` (the game's own
  request for an audience) is the typed event `ParleyPending`.
- A diplomat's bribe, the advisors' and chat's rows for a blank-named tribe, the Select Unit list and Go To walks
  under load are handled more robustly.

### The Strategist
- Combat is weighed with a model measured in the game (`tools/combat_lab.py`).
- Many changes to government, growth, defence, diplomacy, espionage and tactics, each tried as a drawn experiment
  in bulk matches. The ones that won are on by default; the rest are retired or frozen. "The Strategist" in the
  documentation describes the experiments.

### Tools and docs
- `tools/bulk.py` runs a campaign of matches with targeted series, save pairs and deploys, and resumes them after the
  machine stops.
- `tools/duel_test.py` and `api_test` cover the new capabilities. The documentation site has a weekly paper,
  "Kampanjbladet Weekly".

## 0.9.0 - 2026-12-02: the first public release

- A bot API for Civilization II: Multiplayer Gold Edition 5.4.0f in which a bot takes a human player's seat and sees
  and does only what the game's windows show and offer; see [README.md](README.md) and the documentation site.
