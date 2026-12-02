# Develop and debug

Bots always run in their containers - your own as well as other people's. What makes the loop fast is that a bot
does not have to start over: its package is mounted from the host, so a change is picked up when its container is
restarted, and the bot takes up its memory from the seat's data directory and plays on in the same game.

## The development loop

```sh
tools/arena.py start bots/my-bot bots/expansion -d     # the match runs in the background
tools/logs.py follow --match '' --source seat1         # follow your bot's log (docs: The log)
# ... edit bots/my-bot/bot.py ...
tools/arena.py restart 1                               # the same game, the changed code, the kept memory
tools/arena.py shell 1                                 # a shell in the bot's container, to look around
```

- **Code** is read from the host: `bots/my-bot` is mounted read-only at `/bot`, and the library `python/civ2bot` over
  the image's copy, so a change in either takes effect at the next restart without building the image again.
- **The log**: the bot writes with `self.log` (its topics), the library writes each command, each action on the game
  and each turn's summary by itself, and all of it is read with `tools/logs.py` - follow it, read one turn, see what
  each turn's time went to ([The log](logging.md)). So are the client's slow replies and reconnections, and a bot's
  stacks: when it has written nothing at `INFO` or above for ten minutes while the game runs (and again every ten
  minutes while it stays silent), when its watchdog first finds it stuck, before the supervisor starts it
  again, or at once with `podman kill --signal USR1 civ2-botN`. A hung bot is thus found in
  its own log, and it keeps playing.
- **Memory**: a restarted bot is a new process. Whatever it must carry over - plans spanning many turns, what it has
  seen and no longer sees - it keeps with `civ2bot.botkit.BotMemory`, which writes one object to
  `arena/seatN/memory.pickle`. `BotBase` and every bot built on it (`simple`, `expansion`, `strategist`, the template)
  keep their whole state there at the start and the end of every turn and take it up when `play()` starts - unless it
  was written under another `MEMORY_VERSION`, which a bot raises when the shape of what it keeps changes. A bot of
  your own can use the memory directly:

```python
from civ2bot.botkit import BotMemory

memory = BotMemory.for_seat()        # the seat's data directory; without one (tests) it keeps nothing
state = memory.recall() or {}        # None the first time, or when the file no longer fits the code
...
memory.remember(state)               # written aside and moved into place: a restart mid-write keeps the old one
```

A class of the library removed since the memory was written is read as an empty `Forgotten` object (named in
`memory.forgotten`, and in a WARNING from `BotBase`), so the rest is kept. A memory that does not unpickle at all
is forgotten (`memory.failure` says why, an ERROR from `BotBase`); the bot then starts from what the screen shows. `tools/arena.py start` begins a new match with empty data directories.

## A game instance to experiment against

```sh
tools/quick.py                  # builds the DLL, starts the game, loads tools/fixtures/senior.sav (~5 s)
tools/quick.py --menu           # stay in the main menu
tools/quick.py frontier.sav     # another save: from tools/fixtures/, else from the game directory
tools/quick.py --no-build       # skip the DLL build
```

The instance is named `civ2-dev`, the bot server listens on port **4940** and the game is visible at
<http://localhost:6070/vnc.html>.

```python
import sys; sys.path.insert(0, "python")
from civ2bot import Civ2Client, Player

p = Player(Civ2Client(port=4940))
print(p.turn.attention())                 # what is the game waiting for?
print(p.dialog())                         # the dialog being shown, if any
print([a.label for a in p.actions()])     # menu items that can be chosen right now
for w in p.windows():                     # all windows with their text
    print(w.kind, w.title, w.lines()[:5])
```

This is how you explore a GUI flow: do something in the game and look at what `dialog()`, `windows()` and `actions()`
show.

## When the bot gets stuck

| Symptom | Likely cause | Remedy |
|---|---|---|
| Nothing happens, `attention()` says `DECISION` | a dialog the bot does not answer | answer with `p.decisions.decide(d)`; log `d.topic` for unknown questions |
| `attention()` says `VIEWING` | view mode that `attention()` could not end by itself (it tries `resume_moving()` first) | `p.turn.resume_moving()`, or a screenshot |
| `attention()` says `WINDOW` although a dialog is visible | a window is on top of the dialog | `p.turn.close_window()` first |
| `PlanRejected: … the game shows only the top 9` | the stack dialog holds 9 units (the city window 18), and the unit rests (fortified, asleep, at work): one awaiting orders is reached through the game's Wait | move some units away, or give the task to one the dialog shows |
| Go To "was not accepted" | unreachable destination or enemy zone of control | choose a closer destination or walk with `move()` |
| The turn never ends | `End Player Turn` with units left gives the End of Turn prompt | the loop should end the turn again at `END_OF_TURN` |

Take a screenshot when text and reality disagree ([Tools](../tools.md), "Watching and controlling an instance by hand").

## Long runs

```sh
tools/arena.py start bots/strategist bots/strategist bots/strategist bots/strategist --civs 7 \
                     --barbarians raging-hordes --turns 250 --save-every 10
```

The referee logs every new turn and how long it took (stream `REFEREE`: `tools/logs.py follow --stream REFEREE`), saves every `--save-every` turns once seat 1's bot is idle (`auto-tNNN.net` in seat 1's
game directory; `tools/arena.py fetch auto-t040.net` copies it to `saves/`) and, when the turn has stood still for
longer than a turn of the match should take (`referee.stall_limit`, fitted to measured turns) - logs what every seat
is waiting for: its attention, its dialog and its windows. Long runs with several
bots are the best way to find new bugs: a bot that expands until the map is full, wages war and meets barbarians
reaches dialogs and races that a short check never does.

## Testing

```sh
python3 -m unittest discover -s python -t python    # logic without the game (<1 s)
tools/api_test.py -k TEXT                            # the API against real games; -k runs a subset, -j 3 all of it in ~2 min
```

`api_test.py` has its own container names and ports and can be run while a match is in progress. The other suites -
the network game, the negotiation, the duel, the space race - are in [Tools](../tools.md).

## Debug mode

`tools/quick.py --debug` starts the game with `CIV2BOT_DEBUG=1`: the bot server then hands out raw memory, accepts
`POST`/`SEND` and allows the Cheat and Editor menus. This is needed to build test fixtures - never in a match.
`tools/match.py start --debug` does the same for a set of instances without bots and is required for the sync check
(`tools/match.py sync`). Addresses and structures in the game's memory are listed in [Game internals](../reference/game-internals.md).
