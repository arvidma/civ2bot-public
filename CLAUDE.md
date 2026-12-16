# civ2 – starting point for a work session

Bot API for Civilization II MGE: a DLL in a real game instance (Wine in a container) + the Python library `civ2bot`.
Documentation and code comments are in English; commit messages in English.

## Read first

1. `README.md` – what the repo is and how it fits together.
2. `docs/ROADMAP.md` – **what remains and why**, with suggested next steps.
3. `docs/reference/game-internals.md` – addresses in `civ2.exe` and facts about how the game's GUI behaves.
4. `docs/api-design.md` – the shape of the API (snapshots, plans, executors). New domains must follow it.
5. `docs/bot-api.md`, `docs/tools.md` as needed.

## Principles that must not be broken

- **Parity with a human player:** the API hands out only what the GUI shows and offers only what the GUI offers.
  Memory reading is allowed when it gives the same information as the screen – point out where the player sees it. When in doubt: leave it out.
- **Input like a human** (menu choices, keys, clicks). Never write into the game's state.
- **Immutable snapshots (frozen dataclasses, strictly typed, pedagogical names), pure plans, one executor per domain.**
- Do not copy code from `vinceho/civ2patch` (GPL) or UIA's port of it. UIA is otherwise MIT – cite the source.

## Workflow

```sh
tools/quick.py            # build DLL → restart the game → load senior.sav (~5 s); noVNC http://localhost:6070/vnc.html
tools/api_test.py         # every API capability against the real game (~6 min; -j 3 ~3 min); -k TEXT runs a subset; can run while a match is in progress – run before commit
tools/coverage.py         # what matches and api_test --coverage have exercised: API functions called, GAME.TXT dialogs shown
tools/unit.py             # unit tests without the game, the three projects' suites (~2 min; -k TEXT a subset) + mypy --strict
                          # where installed (must pass clean; .venv: pip install -r requirements-dev.txt) + the boundary checks
(cd vncgrid && go vet ./... && go test ./...)      # vncgrid (spectator mode), Go standard library only
tools/parley_test.py      # negotiation between two human players (~45 s; requires MULTIPLAYER.NET, otherwise skipped)
tools/duel_test.py        # two seats of our own at war: what the defending side is told (~1 min)
tools/space_test.py       # a ship of our own to Alpha Centauri in a single-player game, to the closing screens (~6 min)
tools/fixture.py NAME     # a test fixture from a recipe: an earlier fixture changed with the Cheat menu (--list)
tools/lan_test.py         # network game host + client, a seat lost and rejoined (~1 min) – run after changes to the DLL
tools/human_test.py       # a match with a seat for a person (arena.py start --human): a game outside the match joins through the published game port (~7 min)
tools/match.py start|sync|status|save|screenshot|stop
tools/arena.py start BOT...|restart SEAT|shell SEAT|fetch|down   # 1-7 bots, ALWAYS in a sandbox; tools/bots.py add|list|show|verify
tools/logs.py follow|turn|summary|query|rules   # THE way to read a match's log (docs/guides/logging.md)
mkdocs build --strict     # the documentation site (docs/requirements.txt in a venv) – must build without warnings
```

- Explore new GUI flows empirically: `Player.windows()`/`dialog()`/`actions()` show what is there; take a screenshot
  (`podman exec -u civ <c> import -display :0 -window root /tmp/s.png` + `podman cp`) when text and reality disagree.
- Add every new capability to `tools/api_test.py`.
- Run long sessions under `caffeinate -i -s`; if the computer has slept: `podman machine ssh "sudo date -s @$(date +%s)"`.
- The Podman VM's disk is tight and shared with other projects: only remove images you created yourself.
- `notes/` is where a developer's private repository of notes and tools is checked out (ignored by git, read in through
  `CLAUDE.local.md`; `docs/guides/develop-and-debug.md`): nothing public imports from it, and it is committed separately.
- Commit only when the user asks for it or at clear milestones in an assignment where that has been agreed.
- The documentation describes the project **as it is**: no history, no dates, no "previously/now". The history
  is in git.

## Pitfalls

- Bots always run in their containers (`tools/arena.py`), never on the host: only `read_manifest()` there, `load_bot()` only in the botbox
  container. A bot keeps what must survive a restart in `BotMemory` (the seat's data directory, `arena/seat<N>/`).

- `python/` holds three projects: civ2bot (the API), civ2arena (the match harness) and strategist. The Strategist
  is a bot package (`bots/strategist` links to `python/strategist`): it imports only the standard library and
  civ2bot, and civ2arena never imports it (`tools/unit.py` checks).
- The Orders menu is rebuilt per unit with new IDs → address actions by label (`Player.do`).
- Match the game's text only through named words: `civ2bot.words` (`Section`, `Line`, `Phrase`) or an enum
  registered with `game_words` - api_test's `t_game_words` checks them against the game's files ("Build Farmland"
  was never the game's line). Tell refusals apart by their types, never by `str(e)`.
- `civ2.exe` differs between players (static patches): patch per site against known variants, never require an unmodified file
  (`civ2patch.c`, `python/civ2bot/civ2bot/dev/host.py`, game-internals "The exe file").
- Bind mounts go through `civ2bot.dev.host.volume()` (SELinux relabelling); compose volumes end with `${CIV2_MOUNT_OPTS:-}`.
- Never press Enter on an unidentified dialog (on `WAIT*` dialogs it means Cancel).
- A click on a free city tile with no idle citizen triggers the game's auto-arrange.
- Do not mix the bot server's `KEY` with xdotool in the same flow.
- Log only through `civ2bot.logs` (`Log(stream, TopicEnum)`, a bot's `self.log`), with topic constants and typed
  fields; never `print`/`logging`/files of your own in the library or a bot. An action on the game gets
  `@action(ActionKind.X)`.
- The bot server filters `READ` and refuses the Cheat menu; building fixtures and debugging hidden state require `tools/quick.py --debug`.
- The wait loop (`peek_message_idle`) may only sleep long (10 ms) when the network is quiet AND the game is waiting for the player;
  otherwise at most ~1 ms: the game polls the network in the same loop.
- Snapshots taken while the game is working (AI turn) can be inconsistent; read when `Attention` says the game is waiting.
