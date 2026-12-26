# The tools in the repo

All commands are run from the repo root. `ENGINE=docker` switches the container engine for the development tools (default:
`podman`); `tools/arena.py` takes `--engine` or `CIV2_ENGINE`. `tools/lan_test.py` always calls `podman-compose`.

## Overview

| Tool | What it does | Time |
|---|---|---|
| `tools/unit.py` | The unit tests without the game: the suites of the three projects (civ2bot, civ2arena, strategist) each in a process of its own, mypy in each where installed, and the checks that keep the projects apart (imports, a clean import of every module, the shared version); `-k TEXT` a subset | ~2 min |
| `tools/quick.py` | Inner development loop: build DLL → restart the game → load save file → summary | ~5 s warm, ~10 s cold |
| `tools/api_test.py` | 63 checks of the bot API against `senior.sav` and the fixtures | ~6 min, ~2 min with `-j 3` |
| `tools/lan_test.py` | Host + client into the same LAN game; verifies via the API: the chat, saving, a seat lost and joined again, a seat retiring | ~1 min |
| `tools/parley_test.py` | Negotiation between two human players: trades of knowledge and maps (`parley.sav`); treaties and gifts (requires `MULTIPLAYER.NET`, otherwise skipped) | ~1-2 min |
| `tools/space_test.py` | A ship of our own to Alpha Centauri in a single-player game (`landing.sav`): parts bought, the launch, the landing, the closing screens | ~6 min |
| `tools/duel_test.py` | Both sides of a fight: two seats of our own at war, what the defending side is told | ~1 min |
| `tools/arena.py` | A match with 1-7 sandboxed bots: start, restart a seat's bot, shell, fetch a save, down | start ~30 s |
| `tools/human_test.py` | A match with a seat for a person (`arena.py start --human`), tested without one: a game container outside the match joins through the published game port, plays, thinks, has a bot beside it killed and started again by `supervise`, leaves and comes back; one bot or up to six (`--bot` once for each) | ~7 min (six Strategists ~11 min) |
| `tools/logs.py` | The log of every match: follow it, a turn, each turn's summary, a query; what the log server keeps; the log server | immediate |
| `tools/match.py` | Game instances without bots: start, status, sync check, save, screenshot, stop (1–7 instances) | start ~25–30 s |
| `tools/coverage.py` | What the matches and the API test have exercised: public functions of the API called, dialogs of the game shown | immediate |
| `tools/bulk.py` | The campaign: many matches side by side for days, each with other settings; rolls the library out to running matches | runs as a service |
| `tools/seat_priority.py` | The processor first to the seat whose move it is: cgroup `cpu.weight` of each multi-seat match's playing seat high, its waiting seats' low (read from `heartbeat.json`); `measure` reports the playing seats' run-queue wait | runs until stopped |
| `tools/harvest.py` | What the campaign's matches ran into, grouped: errors, silences, waits, untyped dialogs, stalls | immediate |
| `tools/bench.py` | The Strategist's benchmark: fixed starting positions played for a fixed number of turns by a copy of the library, the figures compared | hours |
| `tools/endgame.py` | An end-game start: a new world where every civilization knows every advance and has 30000 gold (`tools/fixtures/endgame.sav`) | ~1 min |
| `tools/fixture.py` | A test fixture from a recipe: an earlier fixture changed with the game's Cheat menu (`--list`: the recipes) | ~15 s |
| `tools/combat_lab.py` | The combat lab: a save's defended tile attacked by every unit of a kind beside it, load after load in the debug instance, each fight's hit points read raw; `report` weighs a round's chance against the combat model's | ~4 s a fight |
| `python3 -m civ2bot.dev.frames NAME` | Keeps a look at the screen (windows, dialog, texts) for the tests of the screen's state (`python/civ2bot/tests/fixtures/windows_NAME.json`) | immediate |
| `python3 -m civ2bot` | Print the player's view (or `--raw`: the whole internal state) | immediate |
| `civ2ctl` (in the container) | Start/stop/restart the game process without restarting the container | ~2 s |
| `civ2dat` (in the container) | Writes `CIV2.DAT`, the game's preferences every start gets (`--list`: the options) | immediate |

## Matches with bots in a sandbox: `tools/arena.py` and `tools/bots.py`

```sh
tools/arena.py start BOT [BOT ...]   # one seat per bot package, 1-7; the same path twice = two seats
    [--turns N] [--world-size ...] [--difficulty ...] [--civs N] [--barbarians ...] [--save-every N] [--save FILE] [-d]
    [--map-size XxY] [--land-mass ...] [--land-form ...] [--climate ...] [--temperature ...] [--age ...]
    [--rules bloodlust,flat-world,simplified-combat,no-restart,accelerated-startup] [--starting-year '3200 B.C.']
    [--judged]                       # one seat as a network game: saving and loading the referee's alone
    [--people Spanish,Zulus]         # with --save: the people each seat takes over, in seat order
    [--seat-library SEAT=DIR]        # that seat's bot on a copy of civ2bot of its own (an older bot on its era's
                                     # library; its package is checked against that copy's bot API)
    [--no-scoreboard]                # no scoreboard tile in the spectators' grid
    [--human | --human-browser]      # a seat for a person beside the bots', waited for in the game's lobby: joined
                                     # from the person's own copy of the game through the host's game port (4993,
                                     # published on 127.0.0.1), or played in the browser in a game instance with no bot
    [--human-wait SECONDS]           # how long the referee waits for the person before it starts without (900)
    [--screen WxH]                   # every game's screen: 4:3 from 640x480 to 1920x1440 (default the image's
                                     # 1280x960); another shape or size is refused
# seven civilizations on a young, wet world of 40x40 squares with large continents and no spaceships:
tools/arena.py start --civs 7 --map-size 40x40 --age young --climate wet --land-form continents --land-mass large \
    --rules bloodlust BOT
# (a world without room for every civilization asked for is tried again, up to ten worlds, in a single-player
# match; a network match says so in the referee's log)
tools/arena.py restart SEAT ...      # restart bots after a change in their code; same game, kept memory
                                     # --library DIR: run a deployed copy (the compose file pins the copy a match
                                     # started with; every seat when none is named, a seat on a copy of its own
                                     # left on it; --recreate alone takes the file as it is)
                                     # --referee: the referee made anew too, following the running match
tools/arena.py revive SEAT ...       # start a seat's died game again (and its bot); the referee joins it to the match
tools/arena.py supervise [--every S] [--hung S] [--resume]   # revive seats whose game crashes, hangs, falls out of
                                     # step or hears nothing; restart bots that left or whose heartbeat stands still;
                                     # --resume: the match again from the latest save when the host is lost or a turn
                                     # stands twice the referee's limit (the table in guides/running-matches.md)
tools/arena.py suspend [--wait S] [--no-save]   # pause the match: the referee saves the turn standing, the
                                     # containers go, the bots' memory and the match's settings stay (--no-save: on
                                     # its latest save, for a match already stopped)
tools/arena.py resume                # the match again from its newest save (suspended, or its host lost): same
                                     # seats, bots, memory; a seat for a person is waited for again
tools/arena.py shell SEAT            # a shell in the bot's container
tools/arena.py fetch FILE            # a save file from the seat's game directory that has it → saves/
tools/arena.py put FILE              # ... and the other way, into the running match's game directories
tools/arena.py down
tools/arena.py start --game-name e --port-base 6200 BOT ...   # a second match beside the first (its own containers,
                                                              # arena/e-seat<N>/, ports 6200+); other commands take --game-name
tools/bots.py add SOURCE [--ref COMMIT] | list | show NAME | verify [NAME] | remove NAME
```

`arena.py` checks the count and the paths, creates tokens for the bot servers in `docker/.env`, builds the DLL if it is
missing, checks the packages against `bots.lock`, empties the seats' data directories (`arena/seatN/`) and starts compose
with the match's generated compose file (`arena/compose.json`). It builds the match's images first, one start at a time:
matches started side by side wait for each other's build (a lock, `arena/.build.lock`), so an image whose Dockerfile
changed is built once and the other starts find it in the cache. The bot code is never imported on the host. See [Running matches](guides/running-matches.md),
[Using other bots](guides/using-other-bots.md) and [Compose profiles](reference/compose.md). In the containers
`python -m civ2bot.referee` (the referee: sets up the match through the game's menus) and `python -m civ2bot.run` (loads
the bot package and lets it play) are run, and `vncgrid` shows every player in one picture at <http://localhost:6100/>
([Spectator mode](spectator-mode.md); tests: `cd vncgrid && go test ./...`), with the scoreboard as its last tile:
`python -m civ2arena.scoreboard` in its own container draws what each seat's bot is telling us from the match's
log ([The scoreboard](spectator-mode.md#the-scoreboard); tests: `tests/test_scoreboard.py`).

**An end-game start.** `tools/endgame.py` builds `tools/fixtures/endgame.sav` in the dev instance with the game's
Cheat menu (debug mode only): a new world (by default Small, small land mass, continents, seven civilizations, King),
every advance given to every civilization and every treasury set to 30000 gold (`--civs`, `--gold`, `--world-size`,
`--land-mass`, `--land-form`, `--difficulty`, `--out`). A match starts from it like from any save:

```sh
tools/endgame.py
tools/arena.py start --save endgame.sav bots/strategist bots/strategist bots/strategist -d
```

**Fixtures from recipes.** `tools/fixture.py NAME` builds `tools/fixtures/NAME.sav` in the dev instance: it loads the
recipe's base fixture in debug mode, takes the recipe's steps with the Cheat menu (`civ2bot.dev.cheat`: create a unit
where the view-mode cursor stands, force a government, set the treaties between two kings, a treasury, copy a city's
improvements), turns cheat mode off and saves. `--list` names the recipes and what each sets up.
Besides those, the Cheat steps empty a tile of units and edit a unit (veteran status, dug in).

```sh
tools/fixture.py --list
tools/fixture.py senate        # airdefence.sav, the Spanish a Democracy at peace with the Japanese
```

**The combat lab.** `tools/combat_lab.py run SAVE --target X,Y --kind Horsemen --loads N` loads SAVE in the dev
instance in debug mode N times and sends every unit of ours of that kind beside the tile against it until the tile
stands empty; the game draws its random numbers anew on each load, so every load is a fresh sample. Each fight is
read raw (every defender's hit points before and after, the attacker's, the terrain, river, walls, whether the
defender was dug in, the level) into `arena/combatlab/NAME.jsonl`. `tools/combat_lab.py report` gives each kind of
fight's round chance - blows landed / (landed + rounds lost) with a 95 % interval - against `civilopedia`'s
A / (A + D) and a candidate rule (each side draws a number below eight times its strength, the higher wins), and
the blows a lost fight leaves on its defender (`--markdown` for one table row a kind of fight). A side's firepower is
read from the damage it dealt where that is below the rules' (some fights strike with firepower 1).

Grids of many scenarios at once: `tools/combat_lab.py build GRID` places each site's units with the Cheat menu
(units, war, fortresses) and patches the rest into the exported save (terrain, river, veterans, dug in, damage, city
improvements and size); `build --list` names the grids. `tools/combat_lab.py grid GRID --loads N --instance K`
fights every site load after load in a lab instance of its own (`civ2-labK`, so several run side by side);
`--difficulty L` writes the level into the save first. A grid's base can first be given what a player builds
(`PREPS`): Set Human Player to the city's people, Edit Technologies, the build bought in the city's window and
finished by the game at the turn's change, as a player would have it.
`tools/combat_lab.py bvb GRID` hosts the grid as a network game with the defenders a second seat of ours (bot against
bot); `defend GRID` lets the computer attack our units at the turn's change (barbarians beside our units, read raw
through the turn); `heal GRID` reads our hurt units before and after the turn's change. Test setup only: nothing of it is part of the bot
API (`civ2bot.dev.combatlab`). The recipes `lab-city` and `lab-city-fortified` build its first scenarios.

## The log: `tools/logs.py`

```sh
tools/logs.py follow --match NAME [--source seat2] [--stream BOT] [--topic STRIKE] [--level INFO]
tools/logs.py turn 412 --match NAME --source seat2       # one turn, everything kept or recorded
tools/logs.py summary --match NAME [--source seat2]      # each turn's actions, commands and time with the game
tools/logs.py query --match NAME [filters] [--json]
tools/logs.py rules [show | add --stream S --topic T --level L ... | remove N]
tools/logs.py standing [--match NAME] [--source seat2] [--measure GNP,LITERACY] [--stage 50]
tools/logs.py topics | matches | budget | status | start | serve
```

How the log is written, kept and read: [The log](guides/logging.md).

The tools below are for **development**: they start game instances whose bot servers the host reaches, for the tests
and for exploring the API by hand. They run no bots.

## Building

```sh
podman build -t civ2-base  docker/civ2-base     # the game container (~3.5 GB; the Wine prefix is baked in)
podman build -t civ2-build docker/build         # mingw-w64
podman run --rm -v "$PWD:/src" civ2-build make -C native      # → native/out/wsock32.dll
```

`quick.py`, `api_test.py --build` and `lan_test.py --build` build the DLL for you. The DLL is mounted into
the containers from `native/out/` and applied at every start of the game, so a restart of the game process is enough
to try a new DLL.

## `tools/quick.py`

```sh
tools/quick.py                  # build, restart, load senior.sav, print summary
tools/quick.py maggie.sav       # another save file from the game directory
tools/quick.py --menu           # stay in the main menu
tools/quick.py --no-build
tools/quick.py --debug          # CIV2BOT_DEBUG=1: raw memory, POST/SEND and the Cheat menu (building fixtures, debugging)
tools/quick.py --screen 1024x768   # the game's screen at another size than the image's 1280x960
```

Container `civ2-dev`: bot port **4940**, noVNC <http://localhost:6070/vnc.html>, VNC 5890.
Does not collide with the match suite's or the compose file's ports. `--screen WxH` starts the container anew when
the one running has another screen size ([`SCREEN_GEOMETRY`](reference/compose.md#the-game-instances-environment));
without it the container's own size is kept.

## `tools/api_test.py`

```sh
tools/api_test.py [--build] [--keep] [-k TEXT] [-j N] [--coverage] [--screen WxH]
```

Starts a single-player instance with `tools/fixtures/senior.sav` (the Spanish, turn 112) and runs the checks in order: the player's
view, no leakage of hidden state, the world, menu, dialog, commerce, diplomatic proposals, windows, the tax window,
the realm, science, the city's land, production, the build, turn change, units and decisions, Go To and stacks, and the rest of
the city screen. The checks change the game's state and build on each other; `-k TEXT` selects checks by
function name and then runs all of them up to the last one selected. Then follow checks with their own fixtures, which restart
the game themselves: crowding (`crowded.sav`), the frontier (`frontier.sav`), bribery (`missions.sav` a spy's, `bribe.sav` a diplomat's), modern (`modern.sav`), the space race (`spaceship.sav`), the preferences (the options dialogs
against `civ2dat --list`), the life cycle (Retire → new game) and the trust boundary.

The instance has its own names and ports (`civ2-t1-0`, bot port 14980, noVNC :16110), so the suite can run while a match
is in progress, with or without `-j`. `--keep` leaves the instance running.

`-j N` runs N instances side by side (`civ2-t1-0`, `civ2-t2-0` ..., noVNC :16110, :16130 ...); `-j 3` is as fast as
the suite gets (~2 min against ~6), and each instance is a whole game under Wine. `--coverage` records what the run
exercised in `arena/coverage/api-test/` (below). `--screen WxH` runs the instances at another screen size than the
image's 1280x960 (an instance left running at another size is started anew); the checks pass from 512x384 to
1920x1440 ([the window layout by screen size](reference/game-internals.md#winecontainer)).

## `tools/coverage.py`

```sh
tools/coverage.py [DIR ...] [--missing] [--json FILE]
```

What has been exercised, against everything there is: every public function and method of `civ2bot` (outside `dev/`
and `bots/`) and every dialog of the game's `GAME.TXT`, per module and in all; the dialogs no match can show (the
Cheat menu, the editors, play by e-mail ...) are counted apart, and a report the game draws as a window of its own
counts as shown when the window was. `--missing` lists what was never exercised. The records are written by the
library itself wherever `CIV2BOT_COVERAGE=<directory>` is set in its environment (`civ2bot/coverage.py`): the arena
sets it for every bot and the referee (`arena/coverage/`, kept from match to match), `--coverage` for `api_test.py`,
`lan_test.py`, `parley_test.py` and `duel_test.py`. The report reads all of `arena/coverage/` unless given directories.

## `tools/parley_test.py`

```sh
tools/parley_test.py [--keep]
```

Starts two instances (`civ2-t3-0`, `civ2-t3-1`). First it hosts `tools/fixtures/parley.sav` (`tools/fixture.py
parley`: the Spanish and the Japanese at peace, the Spanish without three advances the Japanese know) and trades in
the negotiation window: knowledge for knowledge, an offer whose Accept Offer is greyed (it asks for an advance the
receiver lacks), knowledge for gold and a map exchange - each built with `parley_barter` / `parley_map_exchange`,
read on the other side as a typed offer, answered as the Strategist's `next_move` would, accepted, and seen to
transfer (the advances in the Science Advisor, the gold, the map's known tiles). Then, from the saved network game
`resources/civ2mpg/MULTIPLAYER.NET`, where two human players have contact: a treaty offer that is declined, a money
gift that is accepted, ending, and two requests crossing; skipped where the file is missing. The tool interprets no
flags other than `--keep` and `--coverage` – even `--help` starts the test.

## `tools/duel_test.py`

```sh
tools/duel_test.py [--keep] [--coverage]
```

Starts two instances (`civ2-t4-0`, `civ2-t4-1`) and hosts `tools/fixtures/duel.sav` (`tools/fixture.py duel`) as a
network game: the Spanish in the first seat, the Japanese in the second, at war. The Spanish act, and the test checks
what the Japanese are told - the notices a single-player game shows only the computer: a unit bribed away
(`UnitBribed`), a city investigated (`CityInvestigated`), a missile attack near a city (`MissileAttack`, told to both),
fighters scrambling to a city's defence (`FightersScrambled`). Last, the Spanish ask the Japanese for a parley and
offer peace at war: the treaty page marks Cease Fire first, Peace Treaty is marked and read back as standing, and the
Japanese are offered a peace treaty, which they decline.

## `tools/space_test.py`

```sh
tools/space_test.py [--keep] [--coverage] [--slot N] [--screen WxH]
```

Starts one instance (`civ2-t5-0`) from `tools/fixtures/landing.sav` (`tools/fixture.py landing`: the Romans of a long
run at turn 105, with factories and a ship begun, 30000 gold, and no rival ship on its way) and flies a ship of our
own: each turn the parts of the fastest design the treasury affords are bought (the Strategist's `space.py` plans the
design and hands the parts out), the ship is launched once complete, and the turns are played on until it lands.
What the game shows from the launch to the end is logged: the voyage (`CENTAURI`), "Game Over! ... keep playing?"
(`KeepPlaying`), and the closing screens. `--screen WxH` plays it at another screen size than the image's
1280x960: the spaceship picture keeps its 640x479 on every screen, and the backdrop behind it fills the screen.

## `tools/lan_test.py`

```sh
tools/lan_test.py               # reuses the compose containers if they are running
tools/lan_test.py --fresh --build
tools/lan_test.py --new-game    # new game with world building instead of tools/fixtures/lanfix.net (~+10 s)
tools/lan_test.py --env CIV2BOT_CFG_CPUFIX=off  # environment variable for the game process (here: a key of config/civ2bot.cfg)
tools/lan_test.py --env CIV2BOT_DEBUG=1 --slow 300   # ... and check that the sides agree over a slow network
tools/lan_test.py --slow-client 300 [--coverage]     # the client's side alone held back; record what was exercised
```

`--slow MS` holds every send and receive back by that long (the shim's own doing: XDaemon's test hooks are
compiled out of the shipped DLL, and the game talks TCP, where loss and reordering never reach it). Three turns
are then played and the two sides' worlds compared once both have come to rest - a comparison made while a game is
working disagrees about units neither player owns, which is a read taken at the wrong moment rather than a game
out of step.

Last, a seat is lost and comes back: the client's game is stopped while the host plays on (its notices answered,
units asleep, turns ended); the host must be told (`ConnectionLost`) and the seat's people leave the human players;
the client's game is started again and joins the game in progress with its own people (`Lobby.rejoin`), and the
host must be told (`PlayerJoined`). While the host shows "New Player Receiving Game State" its game must read as
waiting: input under that notice keeps the joining seat out.

Uses `docker/compose.yaml` (profile `two-player`: host 10.22.0.10, bot port 4950; client 10.22.0.11, 4951).
Tear down with `podman-compose -f docker/compose.yaml --profile two-player down`.

## `tools/match.py`

```sh
tools/match.py start [--players N] [--save FILE | --new] [--fresh] [--debug] [--no-view] [--env K=V]
                     # with --new: [--world-size Small] [--difficulty Prince] [--civs 7] [--barbarians "Raging Hordes"]
                     #   [--land-mass Large] [--land-form Continents] [--climate ...] [--temperature ...] [--age ...]
                     # (the dialogs' words; --civs counts all civilizations, those without a player are the game's AI)
tools/match.py status
tools/match.py sync                      # compares the host's and the clients' snapshots (requires start --debug)
tools/match.py save NAME                 # the host saves; the file is fetched to saves/
tools/match.py screenshot [DIRECTORY]
tools/match.py stop
```

- `--save` takes a `.net` (multiplayer) or, with `--players 1`, a `.sav`. The file is looked for in `tools/fixtures/`,
  `saves/` and the game directory. Default: `lanfix.net` (turn 1, two human seats; more players choose among
  the remaining civilizations).
- `--no-view` starts the instances without VNC/noVNC; `podman exec <container> civ2ctl view on` turns it on later.
  `--debug` sets `CIV2BOT_DEBUG=1` in all instances, `--env K=V` gives the game processes an environment variable.
- Instances `civ2-m<N>` (N = 0 for the host) on the network `civ2-match`: bot port **4960+N**, noVNC **6090+N**, VNC 5910+N.
- `start` tears down a running match with the same name without asking. From Python `Match(slot=K)` gives separate names
  (`civ2-t<K>-<N>`) and ports for parallel runs: a series of their own, 10000 above the match's and 20 a slot
  (slot 1: bot port 14980+N, noVNC 16110+N, VNC 15930+N), clear of every port a match of the arena's takes.
- From Python: `civ2bot.match.Match(players=2).start(save="lanfix.net")`, `.players()`, `.save()`, `.stop()`.
  `start(setup=GameSetup(...))` takes the same choices for a new game as the flags above.

## The campaign: `tools/bulk.py`, `tools/harvest.py` and `tools/bench.py`

```sh
tools/bulk.py run [--max N] [--reserve-gb G] [--max-seats N] [--reprise-seats R] [--hours H] [--seed S]   # start matches while there is room (new ones within --max-seats less R, kept for the reprise queue), supervise them
tools/bulk.py status                      # the campaign's matches and the machine's load
tools/bulk.py queue [NAME --seats N --until T --env K=V -- ARGS]   # a reprise (tools/arena.py start's ARGS) ahead of the next match, within the whole cap (reprises queued on the same save, an on/off pair, start together or not at all); it stops at game turn T (or ARGS' --turns N: N turns from the save) and is taken down once its seats have stopped there
tools/bulk.py target SPEC|--arm HNNN [--save FILE] [--turns T] [--level L ...] [--barbarians B] [--pairs N]   # on/off pairs of a targeted series into the queue: a spec of bulk.py's TARGETED ("republic", "war", ...) or any experiment by its hypothesis (--arm H192: its switch from the Strategist's experiments registry), one Strategist seat a match on a normal-size world with every civilization in play (--level taken in turn, Prince and King by default) or from one save (--save: its turn read from its name, -tNNN.sav; its level the save's match's, else --level). T is the turn the matches stop at (default t305). Both halves of a pair have the same start and salt, the arm "on" in a and "off" in b; filed in arena/bulk/targeted.json with the series, hypothesis, arm and level; where the reprises' ports run out, the pairs that fit are queued and the rest skipped. A pair goes before any new bulk match, its two arms start together within the cap, and each is taken down when its seat stops at T
tools/bulk.py capacity [--days D]         # turns per hour across all matches by seats running: what sets --max-seats
tools/bulk.py plan [N]                    # the next N settings the campaign would start
tools/bulk.py turns [--csv FILE]          # every turn's length, and how referee.stall_limit fits them
tools/bulk.py deploy [--only-new]         # the working tree's library to the running matches' bots and referees, and to the matches started next
tools/bulk.py campaigns MATCH ... [--since T]   # how the campaigns went: begun, dropped, good and bad changes
tools/bulk.py report [MATCH ...] [--hours H] [--level L]   # how each seat of the matches over ended, and a summary by level
tools/bulk.py file [MATCH...]   # the result rows of queued matches taken down, filed where none is (run files each as it takes it down)
tools/bulk.py placement [--periods YYYY-MM-DD,...] [--reprises] [--bloodlust] [--write]   # the seats not won: our place among the civilizations at the end, per level and period
tools/harvest.py [--live] [--new] [--all] [--json FILE]   # what the matches ran into, grouped by signature
tools/bench.py cases | run --version V [--cases A,B] [--replicates N] [--max N] | compare V1 V2 ... | show V
```

`bulk.py` runs many `tools/arena.py` matches side by side (`b001`, `b002` ... on ports 7000 + 100·slot), each with other
settings, for as long as it runs - as a systemd user service, so that it goes on after a restart; its docstring has
the unit. The bots run a copy of the library (`arena/bulk/code/<time>-<commit>/`), not the working tree, and `deploy`
makes a new copy and points the running matches at it: it builds the bots' image again (`civ2-botbox`), makes every
running bot and referee anew on the copy, and waits until each bot has said in its first record (stream `API`, topic
`RUNNER`, field `library`) that it runs the copy - the copy's name is in its `BUILD` file. A game takes up the DLL in
`native/out` when its process starts: `deploy` says which games run an older one (a resume from the match's save
takes it up). Every eighth match goes on from a late save of an earlier one,
where the rare things happen. In a fresh match the first Strategist seat plays the standard Strategist, the second
too where it has three or more, and every other Strategist seat a persona drawn by the match and the seat
(the Strategist's [personas](explanation/strategist.md#personas-personapy)); the match's settings in the campaign's
books name them. When a match ends, `run` files one row for each Strategist seat in
`arena/bulk/results.jsonl` and says it in its own log - a queued match's too when it is taken down, a targeted one's marked with its series, hypothesis and arm (`file` files the rows of queued matches taken down with none); `report` reads the same rows from the log store
(`civ2arena.results`): how the game ended (won - its spaceship landed -, conquered - every rival destroyed -, outraced by another's landing, survived, destroyed, unscored, cut off, or stopped - at the turn a targeted match's seats were started to stop at), the closing score, the ranks in
population and manufactured goods (the demographics that compare against the AI), cities at the end and at most, cities
lost, citizens per city, advances at turns 175 and 300, the governments and when they came, the bot kit's errors and
the copies of the library it ran (`arena/bulk/code/deployed` names every copy the campaign was given), and our place
among the match's civilizations at the end. The game shows no player another people's score, so the place comes from
the referee's record: every ten turns and at the game's end it reads every civilization's score as the game reckons
it (`SCORE`, the bot server's for the referee's token alone; topic SCORE in the referee's log) - the place is 1 + the
civilizations scoring more at the last reading within 20 turns of the end ("3/6s" in the report), those the game shows 0
points told apart by the parts of their scores (the world's pollution is charged every civilization alike). Where there is no
such reading (a match started before the bot server could reckon it), it is the Population rank at the last reading
of the Demographics (every ten turns; every living civilization is ranked, met or not); a seat destroyed is last. `placement` sums it up for the seats not won
- how often last, the median place, the share in the top third, our Population as a share of the leader's where an
embassy shows the leader's figure - and reads it from the logs for rows filed before it was kept ("fresh": read
within 20 turns of the end). `harvest.py` reads every seat's log and the referees' and groups the findings - a bot's
unexpected errors, silences, waits, the dialogs the API hands out untyped, the referees' stalls and revivals - with
the save nearest before each, from which the situation can be played again. `bench.py` plays fixed starting positions
(saves from the campaign's crises, and fresh starts with telling settings) for a fixed number of turns by a named copy
of the library, and compares the Strategist's figures at the horizon between copies; its docstring has the cases.

## `python3 -m civ2bot`

```sh
cd python
python3 -m civ2bot --port 4960 --rules ../resources/civ2mpg/RULES.TXT     # the player's view
python3 -m civ2bot --port 4960 --map                                       # known map as ASCII
python3 -m civ2bot --port 4960 --raw                                       # DEBUG: all internal state
```

## Watching and controlling an instance by hand

- Browser: `http://localhost:<noVNC-port>/vnc.html`. VNC client: `open vnc://localhost:<VNC-port>`. No password;
  the ports are bound to localhost.
- `podman exec <container> civ2ctl restart` – restart the game (applies a new DLL, restores the project's `CIV2.DAT`).
  `civ2ctl stop | start | status`.
- `civ2ctl view on | off` starts and stops the viewer stack (VNC + noVNC) in a running container.
- Screenshot: `podman exec -u civ <container> import -display :0 -window root /tmp/s.png` and
  `podman cp <container>:/tmp/s.png .`.
- The game's logs in the container: `/home/civ/civ2/smeds.log`, `XDaemon.log`; Wine's output ends up in `/tmp/civ2.log`.

## The bot server's protocol

Line-based text over TCP (port 4950 in the container): a command, an answer `OK ...` or `ERR ...`, list commands
`OK <n>` and n lines. The commands and their arguments are listed at the top of `native/wsock32-shim/botserver.c`;
the Python client is `civ2bot.client.Civ2Client`. What is not obvious from the list:

- `AUTH <token>` comes first on every connection when `CIV2BOT_TOKEN` is set in the game's environment; a wrong token
  closes the connection.
- A window that has left the screen since the client listed it - a dialog closing between the look and the click - is
  answered with `ERR gone: ...`; the client raises `StaleDialog` for it, which the callers that poll the game's own
  sequence of dialogs take as "look again".
- `CLICK` moves the pointer to the point first, since some controls ask where the cursor is; a greyed control
  answers a click as a live one would not.
- The server takes 16 connections at once, answers `READ` up to 64 kB, and gives up a send after 5 s; the client's
  own timeout is 10 s per exchange, and an exchange interrupted (a watchdog) marks the connection broken.
- Debug mode, `CIV2BOT_DEBUG=1` in the game's environment (`tools/quick.py --debug`, `tools/match.py start --debug`),
  is what opens raw `READ`, `POST`/`SEND`, `SCREENTEXT 0` and the Cheat and Editor menus; without it `READ` hands out
  sanitised copies within known areas only (`viewfilter.c`, [Game internals](reference/game-internals.md)).

## Troubleshooting

| Symptom | Cause and remedy |
|---|---|
| Tests "hang", `make` warns about *clock skew* | The computer has slept: the Podman VM is paused and its clock falls behind. Run long sessions under `caffeinate -i -s`, fix the clock with `podman machine ssh "sudo date -s @$(date +%s)"` |
| `no space left on device` when building | The Podman VM's disk is tight and shared with other projects. `podman image prune` removes unnamed images. Only remove your own images |
| The client gets stuck at "waiting for the game machine to connect" | `native/out/wsock32.dll` is missing or is not loaded (the socket buffer fix). Build the DLL; check `WINEDLLOVERRIDES=wsock32=n,b` |
| The menu flow chooses the wrong option | The game saves its options and the latest menu choices in `CIV2.DAT`; `civ2ctl start/restart` writes the project's preferences (`civ2dat`). Do not start the game bypassing `civ2ctl` |
| `Civ2Error: usage: SCREENTEXT ...` sporadically | A window was closed between listing and reading; `Player.windows()` tolerates it, your own code should catch `Civ2Error` |
| Network game sluggish or hangs at start | Try `cpufix = off` in `config/civ2bot.cfg` (or `tools/lan_test.py --env CIV2BOT_CFG_CPUFIX=off`). The game polls the network in its wait loop: the CPU fix sleeps at most 1 ms at a time while the network is active and up to 10 ms only when the network is quiet and the game is waiting for the player |
| `the bot server does not answer on port …` | `civ2.exe` is not 5.4.0f Patch 3 (the tools check this before starting; the DLL then does nothing), or the DLL is not built. `PING` shows which patches took effect |
| The game stands at a black screen after start | A movie is being played: the container cannot play them. Check that `CIV2_COPY_EXCLUDE` covers the movies in your installation |
| *Permission denied* in the containers (Fedora, RHEL) | SELinux: see `docker/README.md`. The tools relabel automatically; by hand, add `,z` to the mount options |
| Keys and text arrive in the wrong order | All input must go through the bot server (`KEY`, `TEXT`, `CLICK`). `xdotool` is in the image, but mixed with the bot server's channel in the same flow the order gets scrambled |

The container environment (the image per architecture, entrypoint, fonts, permissions, SELinux) is described in
`docker/README.md` in the repo and [Compose profiles and environment variables](reference/compose.md).
