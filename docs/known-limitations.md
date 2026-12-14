# Known limitations

What does not work yet, or not well: the included bot's strength, the bot API's gaps, a person in a match and the
environment. The [roadmap](ROADMAP.md) says what is planned about them.

## How strong the Strategist is

`bots/strategist` ([A planning bot, the Strategist](explanation/strategist.md)) is the bot that plays whole games. It
is a worked example of the API and a test of it, not a finished opponent. The figures below come from about 300
complete matches played by the Strategist's current code against the game's AI, on randomly drawn settings: world size
and shape, 3-7 civilizations, barbarians, and with or without the *bloodlust* rule (no spaceships, so conquest is the
only win). A match was played with one to three Strategist seats, and is counted once, by our best seat: a win by any
of them is a win, otherwise the best-placed one counts. "First" and "top half" are the place by the game's score when
the game ended (in the year it ends, or by another people's spaceship); a win counts as first.

| Difficulty | Matches | Won | Won by space / conquest | First (or won) | In the top half | Last or destroyed |
|---|---:|---:|---|---:|---:|---:|
| Chieftain | 13 | 46 % | 5 / 1 | 92 % | 100 % | 0 % |
| Warlord | 67 | 55 % | 33 / 4 | 90 % | 97 % | 3 % |
| Prince | 125 | 30 % | 33 / 4 | 53 % | 84 % | 6 % |
| King | 86 | 7 % | 4 / 2 | 15 % | 69 % | 15 % |
| Emperor | 7 | 0 % | - | 0 % | 57 % | 14 % |
| Deity | 8 | 0 % | - | 12 % | 50 % | 25 % |

One Strategist alone against the AI, split by the rules:

| Difficulty | Standard rules: matches, won | Bloodlust: matches, won |
|---|---|---|
| Chieftain | 4, 100 % | 3, 33 % |
| Warlord | 23, 74 % | 25, 16 % |
| Prince | 46, 39 % | 31, 3 % |
| King | 33, 3 % | 18, 6 % |
| Emperor | 4, 0 % | 2, 0 % |
| Deity | 5, 0 % | 1, 0 % |

Read them as a rough picture: the Emperor and Deity rows rest on a handful of matches, and the settings vary.
The second table is the fairer measure of the bot. In a match with several Strategist seats they play against each
other as well as the AI, and under bloodlust a conquest win means eliminating the other Strategists too - opponents as
strong as itself, so in such a match at most one seat can win, and seldom does. The first table's bloodlust matches
with two or three seats therefore understate what one Strategist does against the AI alone.

What they say:

- **It wins by building, not by fighting.** Nearly every win is a spaceship. Under bloodlust, where only conquest
  wins, it seldom finishes the job even where it is far ahead (Chieftain and Warlord): its campaigns stall, wait on
  forces that come late, or end in cease-fires.
- **Prince is about even; King and above it mostly loses.** From King up it falls behind in the space race and in
  growth, and it is more often last than first.
- **It is weakest at war.** Its garrisons are sized for peace, so landings and surprise attacks cost it cities;
  campaigns overseas depend on ferries that are often late or lost; it does not handle the *simplified combat* rule
  at all (the API offers it, the Strategist ignores it - do not start it with that rule).
- **Its own seats at war with each other lose more fights than the rules predict.** When two Strategist seats fight
  each other, attacks whose odds it reckons at 85 % or better are lost about three times as often as those odds say
  (206 of 3830 against 68 expected); against the game's AI the same reckoning holds (35 lost of 2777 against 44
  expected). The terrain, moves, unit kinds, veterancy and fortification it reads are right, and a duel of two seats
  set up on purpose does not reproduce it. The cause is not found.
- **It is slow.** A match of one seat takes a few hours, several seats most of a day: the game's own dialogs and
  animations set the pace, and the Strategist plans every turn anew.

## The bot API

- **Dialogs no match has shown yet** arrive untyped, as `UnknownEvent` and `UnknownQuestion` with the raw dialog;
  they are typed as they are met.
- **A seat that rejoins a network game** gets the first people no human holds: a lost seat whose people is not that
  one cannot come back as itself and stays under the AI ([Roadmap](ROADMAP.md), 2.7).
- **Clients that lose step with the host** in a network game are revived by `tools/arena.py supervise`, at the cost
  of the seat's minutes out of the match; the cause is in the game or its network DLL and is not found.
- **Snapshots taken while the game works** (another power's turn) can be inconsistent: read when `Attention` says
  the game is waiting.
- **Simultaneous moves** ("Humans Move Units at the Same Time") are played, but the game offers them only to a
  host whose `CIV.INI` says `Simultaneous=1` at the start, and `tools/arena.py` sets up no such game itself: a match
  plays one from a simultaneous `.net` it is given (`--save`). There every seat's game shows its own move, so
  `Attention` is each seat's own and the other human acts while we read: a snapshot of their units can be stale by
  the time it is acted on (`StaleSnapshot`). The AI peoples still move one after another, after the humans.
- **The wonder movies** are never shown: the container leaves them out.
- **On a heavily loaded machine the API is slower, and a few calls give up where the game is slower still.**
  Measured at a load average of 45 on 6 cores: `tools/api_test.py` takes 1.7 times as long, a Strategist's turns
  1.3-1.5 times, and `lan_test`, `human_test` and the match pass. What the calls then report, each in its documented
  way:
    - a menu command or a click on the map given while the game still carries a unit on its Go To can go
      unanswered: an advisor's report or a city window does not open within its wait (4-5 s) - `Civ2Error`, the
      bot reads it another time;
    - after a Go To, or a step that spends a unit's last move (a missile then lost for want of fuel), the game
      puts up the next unit a moment later than the call returns: the next order for the old unit is refused with
      `StaleSnapshot` (read again);
    - in a network game, where the game never rests for long, a unit picked from a stack is judged spent
      (`NoMovesLeft`) when another unit stands up for a second after the pick; a seat's game slower than that
      can have a unit with moves left refused so (in a game of one seat the game's rest decides instead).

## A person in a match

[Play against the bots yourself](guides/play-against-the-bots.md) says what works; this is what does not, or is not
known.

- **The game as shipped joins no network game on Windows 8 and later, nor under Wine** - this match or any other:
  its network library keeps the socket's receive buffer size in 16 bits, and today's 65 536 bytes read as none
  ([game internals](reference/game-internals.md#network-games)). Players cure it with Civilization II UI Additions,
  a community patch; the project puts nothing into a person's installation and does not look at it.
- **The person's game runs on the computer the match runs on.** The game port is published on `127.0.0.1` and on
  no other address.
- **The game says nothing when the join fails.** "We are waiting for the game machine to connect" stands whether the
  host has not started, is gone, or the handshake stopped; only the referee's log tells them apart.
- **One person, one such match at a time.** The game dials port 4993 and no other, so two matches with `--human`
  cannot both publish it; and `tools/arena.py` makes one seat for a person, not several.
- **Coming back into a game in progress, the game chooses the people.** It hands a joining player the first people
  no player holds, whatever row of its list is chosen (above, and [Roadmap](ROADMAP.md) 2.7), and counts a player who
  left as holding their people for a while after: a person who presses OK while their own people is greyed gets a
  civilization of the AI's instead.
- **A host that is given input while a player joins a game in progress keeps that player out.** The host's notice
  goes only after 20 seconds without a key or a click ([game internals](reference/game-internals.md#network-games)).
  The library reads the game as waiting under it (`Screen.holding`); a tool that sends input past that - or a person
  at the host's own screen - still holds it up.
- **`resume` puts the person out of the game:** the match goes again from the referee's latest save and the person
  joins it anew. Their moves since that save are lost with everyone's, as in any resume. A resume with a person in
  the match has not been tried.
- **Nobody holds the person's place while they are away:** the game's AI rules their people, as the game has it.

## The environment

- **Tested hosts:** Fedora x86_64 with rootless Podman (SELinux enforcing) and macOS on Apple Silicon (Podman with a
  libkrun VM). **Windows hosts and Docker on Linux are untested**; on Windows the tools' `-v` arguments built from
  `C:\...` paths are expected to fail.
- **The images are built locally** and are large: the game image is 3.5 GB on arm64 and about 4.3 GB on amd64. No
  images are published.
- **The game files are yours to supply:** Civilization II: Multiplayer Gold Edition 5.4.0f (Patch 3) only. Other
  versions are refused.

## Left out on purpose

- **A standalone client without a game instance** (it would mean mapping the network protocol, several hundred
  hours). A real game instance per player gives everything needed.
- **A rules engine of our own for predicting outcomes.** `evaluate()` asks the game itself instead.
- **All of Civilization II UI Additions as a requirement.** The project ports the individual fixes it needs to its DLL.
- **Typed views for the city screen's `Map` and `View`.** They are redundant: the surrounding map is the world
  snapshot, and the buildings are the `City Improvements` list.
