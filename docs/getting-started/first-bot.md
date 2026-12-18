# Your first bot

You will copy a skeleton, run it, and then teach the bot to found a city. You need to have done
[Your first match](first-match.md) first.

## 1. Copy the skeleton

```sh
cp -r bots/template bots/my-bot
```

A bot package is a directory with two files: `bot.toml` (the manifest) and `bot.py` (the code). The code may import
the standard library and `civ2bot` - nothing else exists in the sandbox. Open `bots/my-bot/bot.toml` and give the bot
a name of its own:

```toml
[bot]
name = "my-bot"
version = "0.1.0"
entry = "bot:MyBot"      # module:Class - the class MyBot in bot.py
api = "2"
description = "My first bot."
author = "me"
```

## 2. Run it

```sh
tools/arena.py start bots/my-bot
```

Watch <http://localhost:6101/vnc.html>. The bot fortifies everything it has and ends the turn. The settlers stand
still - that is what we are going to change. Leave the match running: the bot runs in a container, and its package is
mounted from `bots/my-bot`, so a change there reaches the bot the next time its container starts.

## 3. Understand the frame

Open `bots/my-bot/bot.py`. The bot is a class that inherits from `civ2bot.botkit.BotBase`. `BotBase` runs a loop
around **one question: what is the game waiting for?** - `p.turn.wait()` answers with an `Attention` value - and
calls one method for each answer:

| `Attention` | Means | Method | What `BotBase` does unless you override it |
|---|---|---|---|
| `DECISION` | the game is asking something (a dialog) | `on_decision(d)` | safe answers to the known traps, else the default |
| `CITY_SCREEN` | the city window is open | `on_city_screen()` | close it |
| `CHAT` / `PARLEY` | a human is typing or wants to negotiate | `on_chat()` / `on_parley(talk)` | close / end the negotiation |
| `UNIT` | **a unit is waiting for orders** | `on_unit(active)` | Fortify, Sleep or Skip Turn |
| `END_OF_TURN` | all units have moved | `on_end_of_turn()` | nothing; then it ends the turn |

Before the first unit of each turn it calls `on_turn_start()` - the place to read the world and plan. It also closes
advisors, leaves viewing mode, reads again when the game changed under the bot's feet, keeps the bot's attributes over
a restart of its container, and stops when the game is over. The skeleton fills in `on_turn_start()` and `on_unit()`.

## 4. Teach it to found a city

Replace `on_unit()`:

```python
def on_unit(self, active: ActiveUnit) -> None:
    p = self.p
    if active.can(UnitAction.FOUND_CITY):
        self.log.info(Topic.UNITS, f"founding a city at {active.unit.position}", at=active.unit.position)
        p.units.commit(p.units.plan(active).order(UnitAction.FOUND_CITY))
    else:
        order = next((o for o in (UnitAction.FORTIFY, UnitAction.SLEEP, UnitAction.SKIP_TURN) if active.can(o)), None)
        if order:
            p.units.commit(p.units.plan(active).order(order))
```

Three things to notice:

1. **`active.can(...)`** asks the game's own Orders menu, by a `UnitAction` - the bot never spells the menu's words.
   The menu is rebuilt for every unit and tile, so always ask.
2. **A plan is pure data** (`p.units.plan(active).order(...)`); nothing happens until `commit()`. Passing `active`
   makes sure the plan is for the unit you were handed, not for whichever unit the game has moved on to.
3. When the city is founded the game asks for a name. That arrives in `on_decision()`, and `BotBase` answers it -
   with the game's suggestion, or a new name when another city of ours already has that one. Everything the game
   asks or tells arrives the same way, typed: `d.question` (`NameCity`, `ChooseResearch` ...) and `d.event`
   (`CityFounded`, `TreatyChanged` ...), in [Bot API overview](../bot-api.md).

Restart the bot: `tools/arena.py restart 1`. Its container starts again with the changed code, in the same game, and
the settlers found the capital. Start a fresh game with `tools/arena.py start bots/my-bot`; stop with `tools/arena.py down`.

## 5. Look around

The bot can see everything a human sees. `on_turn_start()` already reads the world; add a line and read the log:

```python
world = self.p.world.survey(with_map=False)
self.log.info(Topic.PLAN, f"{len(world.cities)} cities, {len(world.units)} units, "
              f"{len(world.sighted_units)} foreign units in sight", sighted=len(world.sighted_units))
```

`Topic` is the skeleton's enum of what its log is about - name your own. Follow the log while the bot plays:
`tools/logs.py follow --match '' --source seat1 --stream BOT` ([The log](../guides/logging.md)).

## Where next?

- [Bot API overview](../bot-api.md) walks through all the domains: `p.world`, `p.units`, `p.cities`, `p.production`,
  `p.realm`, `p.diplomacy`, `p.science`, `p.advisors` ...
- Read the source of `python/civ2bot/civ2bot/bots/simple.py` and `python/civ2bot/civ2bot/bots/expansion.py` - small bots on `BotBase` that found
  cities, measure a city's land, search for city sites with Go To, manage builds and explore.
- For a bot that plays a whole game, [the Strategist](../explanation/strategist.md) (`python/strategist/strategist/`) keeps a
  belief of the world, chooses a posture from it and turns that into tasks - and shows how the API's shape carries over
  into a bot's own.
- When the bot is worth showing off: [Sharing a bot](../guides/sharing-a-bot.md).
- If you want to develop faster than one whole match per attempt: [Develop and debug](../guides/develop-and-debug.md).
