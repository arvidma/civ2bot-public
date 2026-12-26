# The log

Everything a bot, the library, the referee and the supervisor want to say goes one way, and is read one way:

```
writer ── civ2bot.logs.Log ──▶ outbox (the source's data directory) ──▶ log server ──▶ arena/logs/ ──▶ tools/logs.py
```

- **Writing:** a `Log` from `civ2bot.logs`, and nothing else. `print`, the standard library's `logging` and files of
  your own are not the log: a unit test (`tests/test_logs.py`) refuses them in the library and the bot packages.
- **Keeping:** the log server alone decides what is kept (its rules), and holds the last turns of every source in
  full (the recorder). Nothing is set in the running bots.
- **Reading:** `tools/logs.py`, and the tools that read a match's log (`tools/arena.py`, `tools/bench.py`,
  `tools/harvest.py`, `tools/bulk.py`) read it through the same store (`civ2arena.logstore`).

Outside a match - a unit test, `tools/api_test.py`, a script of your own - there is no outbox: records at
`CIV2BOT_LOG_LEVEL` (a level's name, default `WARNING`) and above go to stderr as text. The unit tests send them to
a list instead; a test that wants them uses `logs.captured()`.

## A record

| Field | What |
|---|---|
| `time` | when it was written |
| `level` | how grave (`logs.Level`, below) |
| `stream` | which flow (`logs.Stream`): `API` the library, `WIRE` each command to the game, `BOT` the bot (and the bot kit), `REFEREE`, `SUPERVISOR`, `LOGSERVER` |
| `topic` | what it is about: a member of the stream's own enum, stored by its name |
| `turn` | the turn it belongs to (the bot kit sets it each round of its loop and as a turn of ours starts: `logs.set_turn`) |
| `bot` | the bot's name (stream `BOT`) |
| `text` | the line for a human |
| `data` | the values behind it, as named fields: numbers, enums (by name), positions, rulebook objects (by name), lists and maps of them |

Read back, a record also carries the **match** and the **source** it came from (`seat2`, `referee`, `supervisor`).

## The levels

The levels of [rvid.log](https://pypi.org/project/rvid.log/) (MIT), one method each on a `Log`:

| Level | Value | For |
|---|---|---|
| `TRACE` | 5 | each command to the game (the library writes them) |
| `DEBUG` | 10 | each action on the game (the library writes them); per-unit moves; the alternatives weighed and left |
| `INFO` | 20 | decisions; a turn's summary; a plan |
| `WARNING` | 30 | something unexpected that was dealt with: a refusal, a retry, a fallback |
| `IMPORTANT` | 35 | what changes the course of the match: war or peace, a city taken or lost, a campaign begun or given up, the game's end |
| `ERROR` | 40 | a failure caught: a turn or an action that failed (`log.exception` adds the traceback as the field `traceback`) |
| `FATAL` | 50 | the process cannot go on |

## Writing

### In a bot

A bot declares what its records are about - an enum of its own - and gets its log from `BotBase`:

```python
from enum import Enum
from civ2bot import Player
from civ2bot.botkit import BotBase

class Topic(Enum):
    PLAN = "plan"            # the turn's plan
    UNITS = "units"          # per-unit orders

class MyBot(BotBase[Topic]):
    def __init__(self, player: Player, name: str) -> None:
        super().__init__(player, name, Topic)

    def on_turn_start(self) -> None:
        world = self.p.world.survey()
        self.log.info(Topic.PLAN, f"{len(world.cities)} cities", cities=len(world.cities))
```

- The topic is always a member of the bot's enum, the level always the method's name: a misspelt one fails in
  mypy, and at run time a topic of another enum raises `TypeError`.
- Put the values a reader would filter or count by in fields (`unit=`, `city=`, `odds=`), not only in the text.
- What the spectators see of a bot ([the scoreboard](../spectator-mode.md#the-scoreboard)): its records at
  `IMPORTANT`, those with the field `spectators=True` (`logs.SPECTATORS`), and the topics `METRICS`, `PLAN` and
  `RESEARCH` by name.
- `self.kit` is the bot kit's own log (`botkit.KitTopic`: the loop, the memory, being stuck, the safe answers, the
  game's end) - what `BotBase` does for every bot. A small bot without topics of its own uses `botkit.BotTopic`.
- The Strategist's topics and its per-turn plan record: [The Strategist](../explanation/strategist.md#its-log).

### In the library

```python
from . import logs
_log = logs.Log(logs.Stream.API, logs.ApiTopic)
_log.warning(logs.ApiTopic.CONNECTION, "PING: the reply took 2.1 s", seconds=2.1)
```

An action on the game is marked, not written by hand:

```python
@action(ActionKind.UNIT_ORDERS)
def commit(self, plan: UnitPlan, settle: float = 2.0) -> Progress[...]:
```

A new action of the API gets a member of `logs.ActionKind` (its domain, `ApiTopic`, and a label) and the decorator.

## What the library writes by itself

For every bot, without a line of its own:

- **Each command to the game** (stream `WIRE`, `TRACE`): the command, its time, the size of the reply. `AUTH` is
  written without its token.
- **Each action on the game** (stream `API`, the action's domain, `DEBUG`): the action, its arguments, how it
  ended (`logs.Ending`: done, spent (the unit's moves ran out first), stopped and why, interrupted and by what, refused, failed), its time and the commands it
  took. An action within an action - the clicks of an order - is written marked `within` the outer one.
- **Each turn's summary** (stream `API`, topic `SUMMARY`, `INFO`), when the turn changes: the actions by kind with
  their endings, time and commands (the outer actions only), the commands by name, the time by domain, the slowest.

## Reading

```sh
tools/logs.py matches                                  # the matches with a log, newest first
tools/logs.py follow --match replay7b237 --source seat2 --stream BOT --level INFO     # live
tools/logs.py follow --match replay7b237 --topic STRIKE                              # every seat's strikes
tools/logs.py turn 412 --match replay7b237 --source seat2      # one turn: everything kept or recorded
tools/logs.py summary --match replay7b237 --source seat2      # each turn's actions, commands and time
tools/logs.py query --match replay7b237 --level IMPORTANT      # what changed the match
tools/logs.py query --match replay7b237 --topic METRICS --json # for a script of your own
tools/logs.py topics                                   # the streams and the topics declared in each
tools/logs.py standing                                 # how the Strategist stood over every match (below)
tools/logs.py standing --match replay7b237 --measure GNP,mil  # one match's seats turn by turn
```

`standing` reads the Strategist's STANDING records (the score and its parts, every demographic's rank and figure,
our share of the top five cities, the historians' lists, every ten turns; the closing score from GAME_OVER) of every
match in the store. Without `--match` it sums them up per level and stage of the game (`--stage` turns, 50): the
median rank per measure, of the score and of the peoples known, each seat counted once per stage by its own median -
where the bots fall behind shows as the ranks growing down a level's block. With `--match`, each seat turn by turn.
`--measure` takes the `Measure` constants' names (or the tables' short ones). The level is the records' own, or the
campaign's books' (arena/bulk/campaign.json) for records of an older make; benches and matches started from a save
have none there.

What a rank means depends on how the game works the measure out ([The Demographics](../reference/game-internals.md#the-demographics)):
every living people takes part, met or not. To judge the Strategist against the AI, Population (it grows with the
square of a city's size) and Mfg. Goods (all shields) say most; the per-citizen measures (Approval, Family Size,
Military Service, Annual Income, Productivity) fall while an empire grows. Some measure something else than their
name: GNP is tax plus twice the luxuries and leaves science out, so a high science rate ranks low; Land Area counts
the tiles a people's units last stood on, ocean too; Literacy is mostly four early advances.

Without `--match`, the match whose log was written last. A level, stream or topic that is not a known name is
refused with the names that are. `follow` reads the recorder, so every level can be followed whatever the rules keep;
`turn` and `query` read the recorder for the turns it holds and the kept log for the rest.

## What is kept

The log server (`tools/logs.py serve`; `tools/arena.py` and `tools/bulk.py` start it when it is not running,
`tools/logs.py status` shows it and the outboxes waiting) files every record twice over:

- **the recorder** - `arena/logs/MATCH/recent/SOURCE/TURN.jsonl` - every record of the last `RECORDER_TURNS` (5)
  turns of each source, whatever its level: what led up to something odd can be read after it was seen;
- **the kept log** - `arena/logs/MATCH/SOURCE.jsonl` - the records whose level the rules keep.

The rules are `arena/logs/rules.toml`: the least level kept of the records each rule's selectors match. Selectors:
`match` and `source` (glob patterns), `stream`, `bot`, `topic`. The most specific rule - the one with the most
selectors - decides; of two as specific, the later. The defaults hold beneath the file's rules: everything at `INFO`,
the stream `WIRE` at `FATAL` (that is, not kept: the recorder has them).

```sh
tools/logs.py rules                                              # the rules in force, numbered
tools/logs.py rules add --match replay7b237 --source seat2 --stream BOT --topic STRIKE --level TRACE
tools/logs.py rules add --stream API --level DEBUG               # every action on the game, kept
tools/logs.py rules remove 2
```

The server reads the file again within a second of a change. A file with a name that is not known - a level, a
stream, a topic no source has declared - is refused whole, and the rules before it hold; `tools/logs.py rules` says
why. A match started again under the same name has the last one's log set aside first
(`arena/logs/MATCH.YYYYmmdd-HHMMSS/`).

## Where the records wait

Each source writes its records as JSON lines to the outbox in its data directory: `arena/[MATCH-]seatN/log/` for
a bot (`/data/log` in its container), `.../MATCH-referee/log/`, `.../MATCH-supervisor/log/`. The server takes them
in, keeps its place in each (`arena/logs/state.json`), and removes a file read to its end once a newer one is being
written. A bot's stack dumps - when it has written nothing at `INFO` or above for ten minutes, when its watchdog first finds it stuck, before the
supervisor starts it again (`heartbeat still`), or at once with
`podman kill --signal USR1 civ2-NAME-botN` - are written beside them and filed as a record of their own (stream
`API`, topic `WATCHDOG`, `ERROR`, the stacks in the field `stacks`).

The outbox of a seat is written in the bot's sandbox, so the server trusts nothing in it: a line that is not a record
of the known levels, streams and kinds is dropped, a topic name must look like an enum member's, a stream declares at
most 200 topics, a line longer than 16 MiB is dropped, and the text shown by `tools/logs.py` has its control
characters escaped. The bots need no way out of their sandbox for any of this: the data directory is already theirs.

## The disk it takes

A match's log, its sources' data directories and its saves are held to a budget (`logstore.MATCH_BUDGET`, 1 GB for
a match of seven bots on a large map, at any time; `FINISHED_BUDGET`, 25 MB, once it has ended in order):

- the recorder compresses a turn's file once two newer turns have begun, and holds no more than `RECORDER_TURNS`
  turns or `RECORDER_BYTES` (60 MiB) per source;
- an outbox nobody takes in (no log server) holds `OUTBOX_CAP` (160 MiB) before the records below `INFO` are left
  out - said in a `WARNING` - until it has room again;
- the log server weighs every running match's use every five minutes and says it (stream `LOGSERVER`, topic
  `BUDGET`, `ERROR`) when one is over;
- `tools/arena.py down` - a match ended in order, the campaign's too - waits until the log server has taken in the
  last record, then `logstore.finish`es the match: the recorder removed, the kept logs compressed
  (`MATCH/SOURCE.jsonl.gz`, read as before), the saves thinned to one every 25 turns and the last three, the coverage records
  merged into one file (`arena/coverage/MATCH.json`), the data directories removed (a revived seat's evidence moved to `MATCH/evidence/` first).

`tools/logs.py budget` shows each match's use against its budget.
