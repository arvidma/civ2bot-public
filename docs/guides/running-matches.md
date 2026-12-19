# Running matches

`tools/arena.py start` starts a match with one sandboxed bot per seat: give the bot packages' directories, in seat
order. The prerequisites (the game files and the images) are described in [Your first match](../getting-started/first-match.md).

```sh
tools/arena.py start bots/strategist                         # one bot against the game's AI
tools/arena.py start bots/expansion bots/my-bot              # two bots in a network game
tools/arena.py start bots/strategist bots/strategist bots/strategist bots/strategist --civs 7 --save-every 10
```

- **1-7 seats** - the game's network game has seven. The script checks the count and that every path is a bot
  package (a directory with a readable `bot.toml`) before anything is started.
- **The same path twice takes two seats**: each seat gets its own game instance, container and data directory.
- **One seat** is a single-player game against the game's AI; **several** are a network game that seat 1 hosts.
  The civilizations without a seat are run by the game's AI.

Watch every seat at <http://localhost:6100/> ([spectator mode](../spectator-mode.md): click a seat or press its
number to focus it), or one at a time: seat N at `http://localhost:610N/vnc.html`.

## Configuring the match

`--turns N` (the bots stop after N turns), the world (`--world-size`, `--map-size`, `--land-form`, `--land-mass`,
`--climate`, `--temperature`, `--age`), `--difficulty`, `--civs`, `--barbarians`, `--rules`, `--starting-year`,
`--save FILE` and `--people` (a saved game, below), `--save-every N` (the referee's autosaves), `--judged` (one seat
as a network game, below), `-d` (in the background), `--engine` and `--allow-changed` (a package that does not match
`bots.lock`): the flags and their values are listed in [Tools](../tools.md).

## Following and ending

```sh
tools/logs.py follow --match '' --level INFO          # the match's log: the referee reports each turn, the bots
                                                      # their plans, and the seats' state on a stall (The log)
tools/logs.py follow --match '' --source seat2       # seat 2 only
tools/arena.py fetch auto-t040.net   # a save file from the seat's game directory that has it → saves/
tools/arena.py down          # stop and remove the containers; the referee's saves are kept in saves/ first
                             # (NAME-auto-tNNN with --game-name; -2, -3 ... where the name is taken)
tools/arena.py suspend       # pause it: saved now and taken down, to be gone on with by `tools/arena.py resume`
```

### Pausing a match

`tools/arena.py suspend` takes a match down to be gone on with later. The referee is asked to save the turn standing
(`POST /save` on its status server, with the status token) and makes the save as it makes its turn's saves: through
the host's menus at the first moment the host's screen is free - another seat's move - so a bot in the middle of its
own move is waited for (up to `--wait`, 600 s; nothing is taken down when no save comes). The save is kept in `saves/`
(`NAME-auto-tNNN`; a turn already saved gets the next free name, `-2`), the containers go, and what the match needs
to go on stays: each seat's data directory with its bot's memory, the referee's (the peoples the seats play) and the
compose file with the seats, bots and settings. `arena/NAME-suspended.json` records the save and the turn.

`tools/arena.py resume` starts it again from its newest save - the latest turn, and of one turn the file kept last -
on the ports it had (it refuses while another program holds them), and the bots recall their memory. While it is
suspended, `start` of the same name is refused; `down` ends it for good as it ends any match. `suspend --no-save` takes
a match that no longer runs (stopped with Ctrl-C, or by a reboot) as suspended on its latest save.

### One seat, judged

A match of one seat is a single-player game, where the bot could save and load for itself. `tools/arena.py start
--judged BOT` plays it as a network game of that one seat instead: the host alone in its game, and saving and loading
are the referee's alone, as in any network match.

### A seat whose game dies

A seat's game that dies is lost to the network game: the host plays on, the seat's people under the AI.
`tools/arena.py revive SEAT` starts the game in the seat's container again, and its bot after it, and the referee
joins it to the match again with its people (the game hands a joining seat the first people no human holds, so a
seat whose people comes after another under the AI is left out until the order allows). Seat 1 hosts the game: its
loss ends the match for every seat, and `tools/arena.py resume` starts it again from the referee's latest save, with
the same seats and bots, their memory kept. `supervise` (below) does both by itself.

A resume hands every seat its own people again. The saved game's "Player N:" list names the humans' peoples in the
order of their civilizations, not of the seats, so the referee keeps each seat's people as the match runs
(`peoples.json` in its data directory, the host's too) and takes each by name at the load, then checks that every
seat plays it; a load that puts a seat on another people is not played on (an ERROR, and the referee leaves). The
bot checks the same from its side: the first people it plays is its own (`run.json`), and a game that puts it on
another is not played (an ERROR). A resume from a save older than the bot's last turn does not count the cities
founded or taken since that save as lost.

A seat whose people was destroyed before the save stays out of the resumed match: the saved game's list leaves a
destroyed people out, so the referee answers that seat's list with Cancel (an IMPORTANT line, "the seat stays out"),
the host's game goes on with the other seats, and the seat is joined again only if its people comes back. Its bot,
whose last game ended there ("done" in its heartbeat), finds no game to play and ends "done" again. The host's own
people gone ends the match (an ERROR, and the referee leaves).

### What `supervise` does by itself

`tools/arena.py supervise` watches a match for as long as it runs. Every two minutes (`--every`) it asks each seat's
game - through the referee's status server, or as the seat's bot would from inside its network - how long it has
rested and heard nothing, and which turn and whose move it shows; it reads the seat's heartbeat and the referee's
log. A match must never stop, so each thing it sees has a cure:

| What it sees | For how long | What it does |
|---|---|---|
| The seat's game is gone (no game process, or Wine's debugger standing) - not a container still starting its game, which `civ2ctl status` tells apart | at once | `revive` the seat: its game again, and its bot after it |
| A seat stands in its own move of one turn, by its game, for 40 minutes (`OWN_MOVE_MAX`; the longest own moves measured were 6-13 minutes), however busy its bot looks | - | the host: the match again from its latest save; a guest: `revive` |
| The game works on end with nothing heard from the network (a network game never looks at rest, and a bot's own turn has taken twelve minutes), while the referee reports the turn standing or its bot has given no heartbeat for five minutes - a host hears nothing for as long as its only guest's people are gone | 30 min (`--hung`) | `revive` |
| Out of step: a turn behind the host, or its own move where the host shows another's - such a client takes no command at all, and the host waits on it | 3 min | `revive` |
| Two turns or more behind the host, its bot playing: no turn's change explains it (a seat that rejoined out of step plays on in a turn the host has left, its people meanwhile without a player) | at once | `revive` |
| Deaf: bytes from the network the game has not read (`NETSTAT`'s third number): it has stopped reading its socket, whatever it shows | 1 min | `revive` |
| Deaf behind: the host's turn but another power's move than the host shows, and nothing heard for three minutes - a lagging client keeps hearing | 3 min more | `revive` |
| Deaf alone: working, nothing heard for three minutes, while another client heard the game within the last minute | 3 min more | `revive` |
| The host shows this seat's move while the seat's game rests untouched for 20 minutes, or shows it for 30 minutes whatever the seat does | - | `revive`; still waited on 30 minutes after that, the match again from the latest save |
| Any of the above on seat 1, the host | - | reported only - or, with `--resume`, the match again from the referee's latest save |
| The referee has reported the turn standing (`stall_limit`) and it stands as long again, whatever holds it | twice the limit, doubled for each resume from a save of the same turn that did not get past it (up to eight times) | the match again from the latest save - unless a bot is playing its move, or every bot has finished its game (the game's end: the referee closes the match) and getting somewhere by its heartbeat |
| The seat's bot has left while its game goes on (short of the turn it plays until, and not finished by its heartbeat with the game standing at that turn) | at once | start the bot again |
| The seat's bot leaves for the third time in its own move of one turn (`BOT_LEFT_TIMES`: its STUCK ladder ends in leaving, and a bot started again finds the game holding the same unit) | at once | the host: the match again from its latest save; a guest: `revive` |
| The bot's heartbeat (`heartbeat.json`) stands still in its own move | 5 min | restart the bot |
| The referee says the seat has no bot to play its people (under the AI), and the game has gone on since its bot finished | at once | start the bot |
| The referee says the seat's game finds no game to join, three times running | at once | `revive` the seat's game |
| The referee has stopped | 90 s | the match is over; `supervise` leaves |
| The referee has saved | every 10 min | the save kept in `saves/` (`keep_saves`) |

Before it revives a seat it keeps a picture of the seat's screen, the end of its bot's log and the network's state
in the seat's data directory (`revived-<time>.png`, `.log`, `.net`).

## A bot never stands still

A seat that stands stops the whole match, so a bot that gets nowhere does something, anything. `BotBase` keeps a
heartbeat (`civ2bot.heartbeat`), and a watchdog interrupts a bot whose call to the game hangs or whose own move goes
nowhere; the bot then climbs `BotBase.UNSTICK_STEPS` - clear the screen, close windows, set the unit aside, end the
turn, leave - and `supervise` starts it again with what it remembers. The limits and the steps are in `botkit.py`
and `heartbeat.py`.

Should the host still not let a revived seat go, `resume` is the way on too. A client whose game dies during its own move is
missed by the host after about two minutes (`tools/lan_test.py` measures it: `LAN_TEST_LOST_WAIT`); a network cut
that closes no connection is not noticed by the game: the host waits about a minute a turn for the silent seat's moves.

### Several matches side by side

```sh
tools/arena.py start --game-name e --port-base 6200 bots/strategist bots/strategist -d   # watch at localhost:6200
tools/logs.py follow --match e --source seat2
tools/arena.py down --game-name e
```

A name gives a match its own compose project, containers (`civ2-e-game1` ...) and data files (`arena/e-seat1/`,
`arena/e-compose.json`); the port base its ports (the picture of all seats on the base, seat N on base+N, the
picture's raw VNC on base-191). `start` refuses a name whose match is running, and ports that are taken. While more
than one match runs, `restart`, `shell`, `fetch`, `put` and `down` refuse to act until told which match
(`--game-name NAME`, or `--game-name ''` for the one without a name); with one running they act on it. The tokens
in `docker/.env` are shared.

A bot that crashes only ends its own container; the game stays up so you can look at the situation in the browser,
and `tools/arena.py restart SEAT` starts the bot again in the same game. The referee stays for the whole match: it logs
each new turn, saves every `--save-every` turns and, when the turn has stood still for longer than a turn of the match
should take (`referee.stall_limit`, fitted to measured turns), reports what every seat is waiting for.

## The seats' data directories

Seat N's bot has `arena/seatN/` mounted as `/data` - the only place it can write that outlives its container:

| File | What |
|---|---|
| `log/` | the bot's log records waiting for the log server (its outbox), and its stack dumps ([The log](logging.md)) |
| `memory.pickle` | what the bot remembers across restarts (`civ2bot.botkit.BotMemory`) |
| `heartbeat.json` | the bot's heartbeat, at most once a second: what it is doing, the call to the game in flight, the turn, whether it is its move, when the game last moved on (`civ2bot.heartbeat`) |
| `run.json` | the turn to play until and the seat's people, set at the first start and kept across restarts |

`start` empties the directories: a new match begins without the previous one's memory. `restart` keeps them.

## How many instances can the computer handle?

A game instance uses ~7% of a core when idle and ~150 MB without the viewer stack (~185 MB with it). The game is
turn-based, so in a match essentially one instance works at a time. A match with seven players (the game's maximum)
takes ~1 GB in total, and a VM with 4 GB and 4 cores is enough for roughly 20 instances without the viewer stack. The
viewer stack can be switched on and off in a running instance with `podman exec civ2-gameN civ2ctl view on|off`.

## Running compose by hand

`arena.py` does nothing magical - it writes a compose file and calls compose:

```sh
podman compose -f arena/compose.json --env-file docker/.env up --build
```

The generated services and the variables are described in [Compose profiles and environment variables](../reference/compose.md).

## Saved games, humans

`tools/arena.py start BOT ... --save FILE` starts the match from a save instead of a new game: a `.net` for several
seats, a `.sav` for one, looked for in `saves/` and `tools/fixtures/` too. The games come up first, the file is copied
into every seat's game directory, and the referee loads it (`python -m civ2bot.referee --save`). A save from a match's
own autosaves (`tools/arena.py fetch auto-t040.net`) is how a situation from a long run is played again.
`tools/arena.py put FILE` copies a file into the running match's game directories.

A person takes a seat of their own beside the bots' with `tools/arena.py start --human BOT ...` (joined from their
own copy of the game) or `--human-browser` (played in the browser): [Play against the bots yourself](play-against-the-bots.md).
A bot's seat can be taken over in the browser too: stop its bot (`podman stop civ2-botN`) and play on at the seat's
noVNC, with the game as the bot left it - `supervise` starts a bot that has left again, so not while it runs.
