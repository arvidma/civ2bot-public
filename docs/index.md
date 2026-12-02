---
title: civ2bot
hide:
  - toc
---

<div class="civ2-hero" markdown>

<p class="civ2-hero__eyebrow">Civilization II turns thirty · 1996–2026</p>

# Bots that play Civilization II like you do

<p class="civ2-hero__pitch">A bot API for the real game: your bot takes a seat and plays through the same windows,
menus and keys as a human.</p>

<div class="civ2-hero__actions" markdown>
[Get started](getting-started/first-match.md){ .md-button .md-button--primary }
[civ2bot on GitHub](https://github.com/arvidma/civ2bot-public){ .md-button }
</div>

</div>

<figure class="civ2-hero__shot" markdown>
![Five Civilization II game screens from one network game in a three-by-two grid, with the scoreboard as the sixth tile: what each of the five bots says about its plan, research and latest moves](assets/vncgrid-match.webp){ width="2400" height="1200" }
<figcaption markdown>One network game, five bots: each seat is a Strategist bot playing Civilization II against the other
four, shown at once in the [spectator grid](spectator-mode.md), with the scoreboard as its sixth tile. The scoreboard
is what the bots are telling us, read from the match's log: each one's posture and plan, what it researches, and its
latest decisions - a purchase in a city, a ferry planned, a campaign against an enemy city.</figcaption>
</figure>

**A bot API for Civilization II Multiplayer Gold Edition.** A bot takes a human player's seat - against the game's
AI or in a network game against other bots and humans - and sees and can do *exactly what the game's windows show and
offer a human*. Nothing more, nothing less.

A real copy of the game runs under Wine in a container. A small DLL in the game process reads the screen and receives
input; the Python library `civ2bot` gives the bot typed snapshots of the game and plans for changing it.
The bot's code runs in its own locked-down container - you can try someone else's bot without trusting it.

<div class="grid cards" markdown>

- **I want to watch a match**

    Build, start and watch a bot play - in about half an hour the first time.

    [Your first match](getting-started/first-match.md)

- **I want to write a bot**

    From skeleton to a bot that founds cities.

    [Your first bot](getting-started/first-bot.md)

- **I want to run someone else's bot**

    Fetch, review, lock and run - in a sandbox.

    [Using other people's bots](guides/using-other-bots.md)

- **I want to understand how it fits together**

    [The architecture](explanation/architecture.md) · [The security model](explanation/security-model.md) ·
    [Parity with a human](explanation/parity.md)

</div>

## How the documentation is organised

| Part | When you ... | Examples |
|---|---|---|
| **Getting started** | want to learn by doing, step by step | [Your first match](getting-started/first-match.md) |
| **Guides** | have a specific task to solve | [Running matches](guides/running-matches.md), [Sharing a bot](guides/sharing-a-bot.md) |
| **Reference** | need to look up exactly what something looks like | [Bot API overview](bot-api.md), [Bot package format](reference/bot-package.md) |
| **Explanation** | want to know why | [The security model](explanation/security-model.md), [The shape of the API](api-design.md), [A planning bot](explanation/strategist.md) |

## What you need

- **Your own copy of Civilization II Multiplayer Gold Edition, version 5.4.0f (Patch 3).** The game is not included
  and must not be redistributed; [Your first match](getting-started/first-match.md) says how the copy is checked.
- **Podman or Docker** with compose (Podman's `podman compose` needs `podman-compose` or `docker-compose` installed).
- **Python 3.11 or newer** on your computer, for the tools. No third-party packages.
- **About 6 GB of disk** for the images, which are built on your computer the first time.

What to expect of the included bots, and what does not work yet: [Known limitations](known-limitations.md).

!!! note "Platform"
    The game container is Linux on every host and is built for your CPU: **linux/amd64** with WineHQ's Wine (Linux,
    Windows, Intel Macs) or **linux/arm64** with Wine via Hangover (Apple Silicon). Tested on macOS/Apple Silicon and
    Fedora x86_64 (rootless Podman); Windows and Docker on Linux have not been tried yet - see the [roadmap](ROADMAP.md).
