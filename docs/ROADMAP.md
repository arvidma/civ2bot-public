# What remains – and why

This document is the list of work that remains, at a high level. The numbers are labels, not an order; gaps in the
numbering have no meaning. What does not work well today, with figures, is in [Known limitations](known-limitations.md).

The goal is a **complete** bot API: everything a human player can see and do in Civ2 MGE, neither more nor less, plus
the tools for running matches and a reference bot, the Strategist, that plays whole games well.

## 2. The bot API

**2.6 Dialogs not yet typed.** A bot author should need to know Civilization II but not its GUI. The dialogs no match
has shown yet still arrive as `UnknownEvent` and `UnknownQuestion`; `tools/harvest.py` lists them as *untyped*, and
each is to be named as it comes. The measure is `python/tests/test_gui_knowledge.py`, whose ceiling may only fall.

**2.7 A seat joined again as its own people.** The game's "Player N:" list for a game in progress hands a joining
player the first people no human holds, whatever row is chosen, so a lost seat whose people is not that one cannot
come back as itself (the referee leaves it under the AI). How a human picks another row is to be found.

## 3. Robustness

**3.6 Clients that lose step with the host.** A client's game at times stops hearing the host and takes no command;
`supervise` revives it at the cost of the seat's minutes out of the match. The cause, in the game or its network DLL,
is to be found.

**3.7 Shorter limits for a stuck bot.** The heartbeat, the watchdog and `BotBase.UNSTICK_STEPS` keep a stuck bot
moving ([Running matches](guides/running-matches.md)); their limits (three minutes before a stuck move is acted on)
are to be shortened as the causes are found.

**3.2 The wonder movies** are never exercised: `VIDEO/` is not copied into the image.

## 6. The Strategist

Where it stands is in [Known limitations](known-limitations.md#how-strong-the-strategist-is). What remains:

- **Campaigns that strike.** A campaign often holds its promise of a strike for many turns without striking: the
  force waits for the force wanted, the campaign swings between gathering and preparing and lets its attackers go
  each time, they are taken by other campaigns, and the target changes. Under bloodlust it seldom finishes a war it
  is winning, and overseas campaigns wait on ferries.
- **Holding cities in the late game.** Cities are lost late to landings, to empty cities at a front, to Howitzers
  that no wall stops and to nuclear attacks without an SDI Defense.
- **Cease-fires priced in full.** A cease-fire that runs out is war again, and the AI uses the pause to prepare; the
  price of signing one is to include the blow at its end, not only the chance it is broken.
- **Large realms from King up.** It falls behind in growth and research, and with it in the space race; the
  luxury a large Republic needs is underestimated.
- **Our own seats at war with each other lose more fights than the rules predict**, while the same reckoning holds
  against the game's AI. The cause is open.
- **Simplified combat** (a game rule the API offers) is not handled at all.

Improvements are cost terms in the Strategist's value functions, not rules ([the Strategist](explanation/strategist.md)),
measured with `tools/bench.py` and long series of matches (`tools/bulk.py`). Gaps it runs into in the API belong in §2.

## Before 1.0

- **Windows host** tested (Docker Desktop/WSL2 or Podman machine): mount paths in the tools (`C:\...` collides with
  `-v`'s `src:dst`), `caffeinate`'s equivalent.
- **Docker on Linux** tested, with the compose file's hardening (`internal` network, `pids_limit`).
- **Published images**, so that nobody has to build them, and **smaller ones**: the Hangover package drags in x86_64
  support we do not need, and on amd64 Wine's recommended libraries beyond X and fonts could be left out.
- **Tight game container:** remove the bridge network `view` when nobody is watching (e.g. a profile without noVNC),
  and fuzz-test the bot server's command parser.

## Suggested next three steps

1. **The Strategist at war** (§6): campaigns that strike, and cities held in the late game.
2. **Clients that lose step** (3.6) and **a seat joined again as its own people** (2.7): the two things that still
   cost a network match time.
3. **Windows hosts, Docker on Linux and published images** (Before 1.0).
