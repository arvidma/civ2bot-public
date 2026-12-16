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
