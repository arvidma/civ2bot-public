# Using other people's bots

A bot is a program someone else has written. This guide shows how to try one **without having to trust it**: the code
is fetched as data, reviewed, locked, and only then run inside the sandbox.

!!! danger "Never run a bot package directly with Python on your computer"
    `python bots/someones-bot/bot.py` or `pip install` run the code with *your* privileges: your files, your keys,
    your network. Use `tools/arena.py`.

## 1. Fetch the package

```sh
tools/bots.py add https://example.org/someone/civ2-bot.git --ref 3f2a9c1d8e7b…
tools/bots.py add ~/Downloads/civ2-bot.zip
```

`add` only downloads and unpacks. No install scripts are run, no dependencies are fetched, git hooks and submodules
are disabled. The package is rejected if the manifest is broken, if it contains links (which could point outside the
directory) or if it is unreasonably large. The result lands in `bots/<name>/`, and a SHA-256 over all the content is
written to `bots.lock`.

**Always give `--ref` with a commit hash** for git sources. A branch or tag can be moved by the repository's owner; a
hash cannot.

## 2. Review

```sh
tools/bots.py show someones-bot
```

You get the manifest, the origin and a file list. Read the code. A bot package only needs the standard library and
`civ2bot`; things that should raise an eyebrow:

- `socket`, `urllib`, `subprocess`, `ctypes`, `os.system` - a bot has no business on the network or in the system
- code that is obfuscated, base64-encoded or loads more code (`exec`, `eval`, `importlib` on data)
- files that are not Python, TOML or text

The sandbox holds even if you miss something - the review is your second layer, not your only one.

## 3. Run in the sandbox

```sh
tools/arena.py start bots/someones-bot
tools/arena.py start bots/someones-bot bots/expansion
```

`arena.py` refuses to start if the package's content no longer matches `bots.lock` - then something has changed since
you reviewed it.

## 4. Keep things in order

```sh
tools/bots.py list             # installed packages and whether they are unchanged
tools/bots.py verify           # compare everything with bots.lock
tools/bots.py remove someones-bot
```

Check in `bots.lock` if several of you will run the same bots - then everyone demonstrably runs the same code.

## What does the sandbox protect against - and not?

In short: the bot cannot reach your files, your network or the opponent's game. It can still play badly, stand still
or crash. The full reasoning, including the remaining risks, is in [The security model](../explanation/security-model.md).
