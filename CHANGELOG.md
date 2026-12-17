# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The version is in every package's `__init__.py`
(civ2bot, civ2arena, strategist); they are released together. The bot packages' API version (`api` in `bot.toml`) is **2**.

## Unreleased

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
