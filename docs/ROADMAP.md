# What remains – and why

This document lists the work that remains. The numbers are labels, not an order; gaps in the numbering have no
meaning. What does not work well today, with figures, is in [Known limitations](known-limitations.md).

The goal is a **complete** bot API: everything a human player can see and do in Civ2 MGE, neither more nor less, plus
the tools for running matches. The items below are ordered by how much they limit a real bot or threaten the
project's principles.

## 2. What is missing to play a whole game well

**2.6 What a bot author must know of the GUI.** A bot author should need to know Civilization II - units, cities,
shields, treaties - but not the game's GUI: the words of its menus and buttons, the GAME.TXT sections its dialogs are
named by, which window is open. The measure is `python/tests/test_gui_knowledge.py`: how many such words and dialog
topics the reference bots spell out, with a ceiling that may only fall. The API's typing is at its end state: one
type per fact, whichever dialog tells it; a city named in a text a `Town` with its tile; the `str` fields left are
proper names (cities, leaders, players, files), the raw dialog as the escape hatch (`Decision`, `UnknownEvent`,
`UnknownQuestion`, `Audience.heard`, `Parley.log` ...) and the game's own explanations beside a typed reason
(`Refused.says`, `Progress.reason`). What remains: the dialogs no match has shown yet land in `UnknownEvent` and
`UnknownQuestion` (`tools/harvest.py` lists them as *untyped*), and are named as they come.

What stays visible, because it is the game and not its GUI: a tile that cannot be worked, a Go To refused, a move
that starts a battle or a treaty question, a question the game asks of its own accord ("Continue moving unit?" as a
journey goes on in a later turn), a stale snapshot, an action cut short by a decision the bot must make.

**2.7 A seat joined again gets the first free people.** The game's "Player N:" list for a game in progress hands
the joining player the row it preselects - the first people no human holds - whatever row is chosen: neither keys
nor a click on a row changes what it takes. A lost seat whose people is not the first free one cannot come back as
itself; the referee then leaves it out (the people stays under the AI) rather than let it in as another, and
`rejoin` says so should it happen (`JoinedAsAnother`). How a human would pick another row is not known.

## 3. Robustness

**3.1 Reads while the game works.** Most reads are made by the game's own thread between two of its steps; the
rest are made by the server when the game does not come round within 40 ms, and a snapshot taken during another
power's turn can still be inconsistent. Bots read when `Attention` says the game is waiting.

**3.2 The late game.** The wonder movies stay unexercised (`VIDEO/` is not copied into the image).

**3.5 The cost of a turn.** The dialog animation (~0.5 s per dialog change) can only be shortened by patching the
game. The requests themselves are cheap: a round trip about 1 ms, the window listing 7 ms, the dialog 1.6 ms (a game
at rest) - a command answering both at once would save the one round trip, not worth a change of protocol.

**3.6 Clients that lose step with the host.** A client's game at times stops hearing the host - mostly on an AI's
move, a turn behind it - and takes no command at all; `supervise` revives it and the referee joins it to the match
again, at the cost of the seat's minutes out of the match. Why the message is lost is not known: the traffic is TCP
and the kernel drops nothing, so it is lost in the game or its network DLL. What remains is the cause.

**3.7 A bot never stands still.** The heartbeat, the watchdog and `BotBase.UNSTICK_STEPS` keep a stuck bot moving
([Running matches](guides/running-matches.md)). What remains is to shorten the limits as the causes are found: three
minutes before a stuck move is acted on is cautious.

## 4. Known limitations in the environment

- **Windows host** is untested. The tools build `-v` arguments from host paths, and `C:\...` collides with the
  `src:dst` syntax.
- **Docker on Linux** is untested; rootless Podman on Fedora (SELinux enforcing) and Podman on macOS are what the
  project runs on. A seat's data directory is made world-writable so that the bot's uid 10001 can write it through
  a rootless user namespace.
- **The image is 3.5 GB (arm64) or 4.8 GB (amd64).** The Hangover package drags in x86_64 support we do not need; on
  amd64 Wine's recommended libraries come along, of which the X and font libraries are needed and the rest
  (printing, scanners, cameras ...) could be left out.
- **Attribution:** the editbox fix is ported from Civ2-UI-Additions (MIT, noted in the source). UIA's CPU patch is
  based on GPL code and is not ported; ours is an independent implementation. Keep that boundary.

## 5. Deliberately left out

- **Standalone client without a game instance** (requires mapping the network protocol, several hundred hours). A real
  game instance per player gives everything needed.
- **Own rules engine for predicting outcomes.** `evaluate()` asks the game itself instead.
- **All of UIA as a requirement.** We port the individual fixes we need to our DLL.
- **Typed views for the city screen's `Map` and `View`.** They are redundant: the surrounding map is the world
  snapshot, and the buildings are the `City Improvements` list.

## 6. Running matches and watching them

**6.2 The Strategist's weak ground.** The example bot wins most standard games on the easy levels, about two in five
on Prince and few above it ([Known limitations](known-limitations.md#how-strong-the-strategist-is)). What is known
to be weak:

- **War.** Its garrison is sized for peace: matches under raging barbarians or at war are lost to landings and to
  cease-fires signed with a people that just broke one. Under the bloodlust rule (conquest the only win) it seldom
  finishes a war it is winning: campaigns stall, and overseas ones wait on ferries.
- **Our own seats at war with each other lose more fights than the rules predict.** Attacks it reckons at 85 % or
  better are lost about three times as often as expected when the defender is another Strategist seat, while the
  same reckoning holds against the game's AI. The terrain, moves, unit kinds, veterancy and fortification it reads
  are right, and a duel set up on purpose does not reproduce it; the cause is open.
- **The space race on the higher levels**: from King up it falls behind in growth and research.
- **Simplified combat** (a game rule the API offers) is not handled by the Strategist at all.

The measure is `tools/bench.py`: fixed starting positions from earlier matches' crises, played for a fixed number of
turns by a named copy of the library, the figures compared between copies; and long series of whole matches
(`tools/bulk.py`). Improvements are cost terms in the Strategist's value functions, not rules
([the Strategist](explanation/strategist.md)). Gaps it runs into in the API belong in §2.

**6.3 Long series of matches.** `tools/bulk.py` runs many matches side by side for days (a systemd user service),
rolls the library out to running matches, keeps their saves and the machine's load, and `tools/harvest.py` groups
what they ran into. What it still lacks is a view of a match's health that is not the supervisor's
log.

**6.4 Simultaneous moves.** The game has a mode in which every player moves at once (the tutorial text `SIMULTUT`,
the labels "Turn Based" and "Simultaneous"). No menu of the game offers it: it is switched on outside the game, with
Civ2-UI-Additions or with the key `Simultaneous` in `CIV.INI`. With it the bots' moves would run beside a person's own
instead of before it - four bots take 20-30 seconds a turn between them even while there is nothing to do. Nothing here
has been run in that mode, and the arena does not switch it on. Before it does so by default the mode is to be
explored thoroughly and play-tested properly:

- **How it is switched on** in the game's containers: where the game reads the key, whether the host's setting is
  enough or every player's game needs it, and what a person's own game must have set to join.
- **What a move is.** The library, the bots and the referee all rest on one civilization moving at a time: the word
  that our move begins, the game's pass through our cities (`BotBase.await_city_pass`), `Attention`, the referee's
  stall clock and its rule that a person's move is no stall, the supervisor's rules on a seat's own move.
- **What a player sees.** By `SIMULTUT` the main map tracks friendly units only in that mode; what the API hands out
  must stay what the screen shows.
- **Whole matches**: bots alone, and with a person among them, from the first turn to the closing screens - war
  between seats, negotiation, a seat lost and rejoined, a match resumed from a save - in `tools/api_test.py` and the
  match tests, and in long series (`tools/bulk.py`) beside turn-based ones.

## Before 1.0

- **Windows host** tested (Docker Desktop/WSL2 or Podman machine): mount paths in the tools, `caffeinate`'s
  equivalent.
- **Published images** (so that nobody has to build 3.5-5 GB).
- **Docker on Linux** tested, with the compose file's hardening (`internal` network, `pids_limit`).
- **Tight game container:** remove the bridge network `view` when nobody is watching (e.g. a profile without noVNC),
  and fuzz-test the bot server's command parser.

## Suggested next three steps

1. **The Strategist at war** (6.2): garrisons, finishing a won war, and the fights between our own seats.
2. **Clients that lose step** (3.6) and **a seat joined again as its own people** (2.7): the two things that still
   cost a network match time.
3. **Windows hosts, Docker on Linux and published images** (Before 1.0).
