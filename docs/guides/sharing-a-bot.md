# Sharing a bot

## Make the package self-contained

A bot package may only import **the standard library and `civ2bot`** - in the sandbox there is nothing else and no
network to fetch it from. If you need a helper library: put its source code in the package (and respect its licence).

```
my-bot/
  bot.toml
  bot.py
  strategy.py        # more modules are fine: "from strategy import ..."
  README.md          # say what the bot does and how it thinks
  LICENSE
```

Fill in the manifest properly - it is what others see in `tools/bots.py list`. The fields are listed in
[Bot package format](../reference/bot-package.md).

## Try it as a stranger would

```sh
tools/bots.py add ~/src/my-bot --force  # the package's own directory: the same checks as for a foreign package
tools/arena.py start bots/my-bot
tools/arena.py start bots/my-bot bots/expansion --turns 100
```

`add` copies the package to `bots/my-bot/` and locks it in `bots.lock`; from then on `tools/arena.py` refuses the
package once its contents change. Add it again after a change, or start with `--allow-changed` while you work on it.

Does the bot get through a long match without getting stuck? The bot's log and the game's window (noVNC) show where it
is spinning its wheels. Common causes are in [Develop and debug](develop-and-debug.md).

## Publish

1. Put the package in its own git repository (the package directory as the repository root) and push.
2. Give every version a tag - and **state the commit hash** when you explain how to install:

    ```sh
    tools/bots.py add https://example.org/you/my-bot.git --ref <the full commit hash>
    ```

3. Bump `version` in `bot.toml` on every change. Anyone who already has the package sees in `bots.lock` that the
   content has changed.

A zip archive works just as well (the package directory as the only top-level directory, or the files directly in the
root). Then state the archive's SHA-256 next to the link - `tools/bots.py add` prints the one it fetched.

## Stick to the game's rules

The API gives your bot what a human sees. Do not try to get around it: the bot server only hands out sanitised copies
of the game's memory and refuses the Cheat menu. See [Parity with a human player](../explanation/parity.md).
