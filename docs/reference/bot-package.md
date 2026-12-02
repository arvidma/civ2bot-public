# Bot package format

A bot package is a directory. The directory's name does not matter; the package's name is in the manifest.

```
my-bot/
  bot.toml        the manifest (required)
  bot.py          the module the manifest's entry points to
  …               more .py modules, README, LICENSE
```

## `bot.toml`

```toml
[bot]
name = "my-bot"
version = "1.0.0"
entry = "bot:MyBot"
api = "2"
description = "One line about what the bot does."
author = "Name <address>"
```

| Field | Requirement | Meaning |
|---|---|---|
| `name` | required; `a-z`, `0-9`, `-`, `_`; at most 40 characters; starts with a letter or digit | install directory (`bots/<name>/`), shown in logs |
| `version` | required | free text; bump on every change |
| `entry` | required; `module:Class` | the module is imported with the package directory first in `sys.path` |
| `api` | required; must be `"2"` | the bot API version (`civ2bot.botkit.API_VERSION`). A package for another version is rejected |
| `description`, `author` | optional | shown by `tools/bots.py list` / `show` |

## The class

```python
class MyBot:
    def __init__(self, player: Player, name: str) -> None: ...
    def play(self, until_turn: int) -> None: ...
```

- `player` is a connected [`Player`](api/player.md) for the bot's game instance.
- The bot writes its log with `civ2bot.logs` (`BotBase` gives it `self.log`, bound to the bot's topics): the records
  wait in the seat's data directory for the log server and are read with `tools/logs.py` ([The log](../guides/logging.md)).
- `play()` should return when the game's turn number reaches `until_turn`. An exception out of `play()` ends the bot's
  container; the game stays up.

The runner ([`civ2bot.run`](api/botkit.md)) waits until a game is running before it creates the class. A restarted
container runs the same package again in the same game: the class is created anew, and whatever the bot needs from
before it must recall from its memory (`civ2bot.botkit.BotMemory`, kept in `/data`).

## The environment the bot runs in

| | |
|---|---|
| Python | 3.13, only the standard library and `civ2bot` (no `pip`) |
| File system | read-only; the package mounted read-only at `/bot`; a small `/tmp` that cannot run programs; `/data` writable and kept across restarts (`CIV2BOT_DATA`) |
| Network | only the bot's own game instance's bot server (`game<N>:4950`) |
| Resources, user | capped memory, CPU and processes, a non-root user with no capabilities: [Compose profiles](compose.md#hardening) |

## Checks at installation

`tools/bots.py add` rejects a package that lacks a valid manifest, contains symbolic links, has more than 200 files or
is larger than 2 MB. The content's SHA-256 (file names + contents, in sorted order) is stored in `bots.lock`.
