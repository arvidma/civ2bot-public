# Game internals: addresses and facts

Reference for anyone developing the DLL or the Python library: where things are in `civ2.exe`, and how the game's GUI
behaves where it is not obvious. Everything applies to **Civilization II MGE 5.4.0f (Patch 3)**, the exe file of
2,489,344 bytes, loaded at the base address `0x00400000`. The DLL checks the version before it patches anything
(`civ2patch_apply()` in `native/wsock32-shim/civ2patch.c`); see [The exe file](#the-exe-file).

Structures and function names follow the symbol map in [Civ2-UI-Additions](https://github.com/FoxAhead/Civ2-UI-Additions)
(FoxAhead, MIT): `resources/Civ2-UI-Additions/src/Civ2Types.pas`, `Civ2Proc.pas` and `Civ2ProcImplF.inc`. Function
names of the form `Q_Name_sub_XXXXXX` are FoxAhead's from
[IDA-Projects](https://github.com/FoxAhead/IDA-Projects) (`Civ2/civ2_v7.6_*.c`, a Hex-Rays decompilation): that
repository carries no licence, so it serves as a cross-check of what we read out ourselves and is not copied from.

!!! note "Parity"
    That an address is listed here does not mean a bot may read it. The bot server's `READ` hands out only what the screen
    shows a human player; see [Parity](../explanation/parity.md) and the section *The trust boundary* below.

## The exe file

Hardly anyone has an unmodified `civ2.exe`: it has not run on current Windows without patches for a long time, and fan
distributions ship statically patched copies. The project therefore requires only the version and treats every patch
site on its own:

- **The version** is the string `5.4.0f Multiplayer 26-March-99\0\0Patch 3` at `0x62806C` (`.data`), which no known
  patcher touches. Without it the DLL does nothing at all (and the bot server does not start); `civ2bot.dev.host`
  makes the same check on the host before a container is started.
- **Each patch site** is compared with a table of known variants of its bytes. A known variant that already contains
  the fix is left alone; an unknown one is left alone too, and only that fix is missing. `PING` reports the outcome.

| Site | Variant | Bytes | The DLL |
|---|---|---|---|
| Editbox `0x5D2A0A` | unmodified | `6A 0A 8B 45 08` | installs its fix (`editbox=ours`) |
| | FoxAhead's `Civ2x64EditboxPatcher` (the same fix as UIA's, written in place, ends with `jmp 0x5D2C94`) | `6A EE 8B 45 08 50 FF 15 9C 7E 6E 00` | nothing to do (`editbox=exe`) |
| The wait loop's four `call [PeekMessageA]` | unmodified | `FF 15 04 7E 6E 00` at each | installs the CPU fix (`cpufix=ours`; `cpufix=off` in `config/civ2bot.cfg` leaves it) |
| The AI's change of attitude `0x560DA6` | unmodified: `call 0x4031CF` (the thunk to CalcViolation) | `E8 24 24 EA FF` | installs the attitude fix (`attitudefix=ours`): the change of attitude at `[ebp-0x30]` is never initialised, and the garbage sets the AI's attitude towards a player it has negotiated with to the worst value every turn - MGE's AI turning Hostile within a turn or two, its alliances seldom holding. The fix zeroes it before the call, as Civ2-UI-Additions' no. 44 does. `attitudefix=off` plays the game as shipped; an unknown site is left alone (`attitudefix=none`) |
| The defence's tests of the defending city's index `0x58074F` (Coastal Fortress) and `0x5807F0` (SAM/SDI) | unmodified: `cmp [0x6ACB08],0` / `jle` | `83 3D 08 CB 6A 00 00 0F 8E` at each | installs the record-0 fix (`city0fix=ours`): both `jle` become `jl` (`0F 8C`), so the city in record 0 of the cities' table gets its Coastal Fortress, SAM and SDI like any other ("Combat, measured"). Both already `jl`: nothing to do (`city0fix=exe`); `city0fix=off` plays the game as shipped; anything else is left alone (`city0fix=none`) |
| The stack walks `GetTopUnitInStack` `0x5B2D39` (thunk `0x403391`), `GetBottomUnitInStack` `0x5B2CC3` (`0x402D29`), the step `NextInStack` `0x5B2C82` (`0x402E23`) and `CheckAndRepairUnitStack` `0x5B2590` (`0x403869`) | unmodified | the walks each `55 8B EC 53 56 57 83 7D 08 00` with the link read at +0x24; the repair `55 8B EC 83 EC 20 53 56 57 83 7D 08 00` | installs the bounded walks and step, and skips the repair where a chain from the unit does not end (`stackwalk=ours`, with the count of walks, chains and repairs so ended in parentheses) |
| The load of `timerdll.dll` `0x5D4251` | unmodified: `call [LoadLibraryA]` | `FF 15 30 7C 6E 00` | installs the timer fix (`timerfix=ours` once the game has loaded timerdll, a moment into the game): timerdll's `TimerCallBack` posts its slot's message before it marks the slot notified, and a slot whose message is handled in between stays marked and silent for the rest of the process - the fix replaces the callback (its thunk at timerdll `+0x1000`, the DLL's bytes checked first; `timerfix=none` for an unknown timerdll, `absent` when the game runs without it, on WM_TIMER). See "A game process can stop taking the drag" below |
| The map press's Shift read `0x410C5F` | unmodified: `call [GetAsyncKeyState]` after `push 10h` | `6A 10 FF 15 64 7D 6E 00` | installs the Shift-drag (`shiftdrag=ours`): the call goes to the DLL, which answers Shift down for the one press the bot server's `DRAG` arms and asks Windows otherwise. See "Go To to an arbitrary tile" below |

A new variant is added in two places: the site's function in `civ2patch.c` and the site's table in
`python/civ2bot/civ2bot/dev/host.py` (`EDITBOX_VARIANTS`), with a unit test in `python/civ2bot/tests/test_host.py`.
`inspect_game_exe()` names the variant of a file.

The movies (`VIDEO/`, `*.AVI`) are played through a COM media object (the call at `0x46DC39`; `0x80040154` =
class not registered is handled) in a modal loop that only ends when the movie does, or on a key.
In the container nothing is drawn and the movie never ends, so the game waits in front of a black window; the intro at
start is the first. The movies are therefore never copied into the container.

## The preferences file (CIV2.DAT)

`CIV2.DAT` (516 bytes) holds the Game, Graphic and City Report Options and the latest menu choices; the game writes it
as soon as an option changes. The player's own copy has theirs ("Customize Rules", "Flat World" ...), and the factory
defaults (no file) switch on the Throne Room, which waits for a click after some events. Every start therefore gets
the project's file, written by `civ2dat` in the image (`docker/civ2-base/civ2dat`): the bytes the game writes with its
factory defaults, plus every option from a table where the project's deviations are explained. The options are bits,
mapped by toggling one at a time in the dialogs:

| Dialog | Bytes | A set bit means |
|---|---|---|
| Game Options | `0x0E` bits 3–7, `0x0F` bits 0–6 | ticked |
| Graphic Options | `0x10` bits 0–5 | ticked |
| City Report Options | `0x12` bits 0–7, `0x13` bits 0–2 | unticked |

The factory file has 0 in `0x12`–`0x13` although the dialog shows two options unticked; the game writes the real value
at the first change. The remaining non-zero bytes (the latest menu choices and the like) are unmapped and are written
with their factory values. `t_preferences` in `tools/api_test.py` reads the dialogs back and compares them with
`civ2dat --list`. Changing an option is a matter of the setting as a player sees it, not of the game's state.

## Addresses and structures

### Basics

| What | Where |
|---|---|
| File offset → address in `civ2.exe` | `VA = offset + 0x400C00` (the `.text` section) |
| Calls within the exe file | always go via `jmp rel32` thunks (incremental linking); a function is hooked by rewriting the thunk: `civ2_hook_thunk()` |
| Calls to Windows | go via the import table (IAT); a hook swaps the pointer in the table |
| Injection | `wsock32.dll` in the game directory (`WINEDLLOVERRIDES=wsock32=n,b`) is pulled in via `XDaemon.dll`'s import table before the game's entry point runs – no launcher needed |

### Game state

The fields' offsets are in `python/civ2bot/civ2bot/layout.py`; the same constants are in `native/wsock32-shim/viewfilter.c`.

| Structure | Address | Size | Note |
|---|---|---|---|
| `TGame` (game header) | `0x655AE8` | `0x14A` | turn +0x10, year +0x12, active unit +0x16, **"my civilization" +0x1B** (same value as dword `0x6D1DA0`), the civilization whose turn it is +0x1D, number of units +0x2E, number of cities +0x30 |
| Units | `0x6560F0` | `0x20` × 2048 | id +0x1A (0 = free slot); owner +0x07; visibility mask +0x09; orders +0x0F; Go To target +0x12/+0x14; stack chain `prev/next_in_stack` +0x16/+0x18; veteran = attribute bit `0x2000` |
| Cities | `0x64F340` | `0x58` × 256 | id +0x54; name +0x20 (16 bytes); known-by mask +0x0C; last seen size per civ +0x0D |
| Civilizations | `0x64C6A0` | `0x594` × 8 | treasury +0x02, leader +0x06, government +0x15, treaties +0x20 (8 × dword), attitude +0x40, advances held +0x58 (bitmap, 100 bits) |
| Map header | `0x6D1160` | 14 bytes | width, height, area, flat, seed, `ArrayW`, `ArrayH` (all `short`) |
| Map tiles | pointer at `0x636598` | 6 bytes/tile | terrain = byte 0 & 0x0F, river = bit 0x80; improvements byte 1; explored mask byte 4 |
| Last seen improvements | 8 pointers at `0x6365C0` | 1 byte/tile | one layer per civilization |

- The map's width is given in half tiles: valid coordinates have `x + y` even, and **a map row is `width / 2` tiles wide**
  (not `ArrayW`). The tile's index is `y * (width / 2) + x / 2`.
- "My civilization" holds the host's value for a short while after connecting on a network game client.
- The civilization's treaty flags: contact `0x01`, cease-fire `0x02`, peace `0x04`, alliance `0x08`, vendetta `0x10`,
  embassy `0x80`, war `0x2000`. The embassy flag is only the embassies made: a wonder that gives one with every
  people (the United Nations; Marco Polo's Embassy until its owner learns Communism) sets no flag, while the Foreign
  Minister's list says "Embassy" for each people and a Spy is offered no "Establish Embassy" at their cities (seen
  on a save at t520 with the United Nations held: the Germans' row "Embassy", our flag towards them clear).
- Orders (the unit's +0x0F): −1 none, 1 fortifying, 2 fortified, 3 sleeping, 4 fortress, 5 road, 6 irrigation, 7 mine,
  8 transform, 9 pollution cleanup, 10 airbase, 11 and 27 Go To.
- A tile's improvements byte: 0x04 irrigation, 0x08 mine (both: farmland), 0x10 road, 0x20 railroad (with 0x10),
  0x40 fortress, 0x80 pollution; 0x01 a unit and 0x02 a city on the tile - and 0x40 with 0x02 away from a city is an
  airbase.
- Air rules seen in play: only a unit that "attacks air units" (a fighter) may attack an aircraft in flight
  (`FIGHTER`, "Civ Rules: Airpower"); a bomber's attack ends its turn, a fighter's costs a move; landing in a city
  ends an aircraft's move; an aircraft whose move ends away from a base counts the turn against its fuel, and one
  whose fuel runs out is lost (`FUEL`) - Skip Turn out in the air ends the move and a fighter falls at once. One left
  without orders when the player ends the turn is not counted (it comes back the next turn with a full tank). The Orders menu offers an aircraft
  Sleep and Fortify everywhere, and the game refuses them ("Civ Rules: Orders - That function cannot be performed
  here.") in the air and on an airbase, and Fortify on a carrier; in a city it takes both. A ship is offered
  Fortify at sea, and refused it the same way.
- An airlift with enemy fighters about is warned of once the city is chosen (`ENEMYFIGHTERS`: "Cancel airlift." /
  "Proceed."); flown on, it may be shot down (`SHOTDOWN`). A fighter on a carrier sails with it. An SDI Defense in
  the target city stops a nuclear missile (`SDI`); the defending side is told its fighters scrambled (`SCRAMBLE`).
- The build list has no Cancel. A build it no longer offers (a Temple the city already has) is not preselected, and
  OK takes the first row: a read of the list changes the build, so what the city builds is read again after.
- Fixtures with the Cheat menu: Create Unit puts the unit where the active unit stands, or - in view mode - where
  the cursor stands. Its Foreign button creates the marked row for the people chosen at once, and the people stays
  chosen for the next creations. A unit created onto another power's unit shares its stack, and the unit that
  leaves the stack corrupts the game's stacks (the production window crashed at 0x428B2A after): create in view
  mode on an empty tile. Edit City copies another city's improvements (SAM, SDI into a foreign city).

### Rules and names

All names live in a **string pool**: the pointer is at `0x63E4C8`, the pool is NUL-separated strings (read `0x8000`
bytes), and the rule tables refer to the string's ordinal.

| Table | Address | Entry | Name index | Other |
|---|---|---|---|---|
| Unit types | `0x64B1B8` | `0x14` × 62 | +0 | flags +4, obsoleted by +8, domain +9, moves +0xA, range, attack, defense, HP, FP, cost, hold, role, prerequisite +0x13 |
| Improvements and wonders | `0x64C488` | `0x08` × 67 | +0 | cost +4, upkeep +5, prerequisite +6; index 0 is empty, 1–38 buildings, 39– wonders |
| Advances | `0x627680` | `0x10` × 100 | +4 | prerequisites +0x0E and +0x0F |
| Leaders and peoples | `0x6554F8` | `0x30` × 21 | attack +0x00, expand +0x01, civilize +0x02 (signed bytes: RULES.TXT @LEADERS' temperament, 1/0/-1), leader +0x0A, people (plural) +0x0C, adjective +0x0E | index = `TCiv.Leader`, **zero-based** |
| Basic rules ("cosmic") | `0x64BCC8` | `0x16` | – | road factor byte 0, rows in the build box byte 4 |
| A civilization's own names | `0x64BCF8` | `0xF2` × 8 | – | a word of flags +0x00 (not 0 for a tribe or a leader the player named at the start), then 24 characters each: leader +0x02, tribe (plural) +0x1A, adjective +0x32, seven titles; index = civilization |

- Prerequisite −1 means "nil", −2 means "no" (can never be obtained), as in `RULES.TXT`.
- **Names given in place of the rules'.** A tribe a player names at the start ("Customize Your Tribe"), a leader's
  name of their own, and Cheat → Edit King → Edit Name write the civilization's own names (the table above), and the
  leader table's string number for each name given turns **negative**: the game then writes the civilization's own
  text, blank if it was given blank. A blank tribe stands in every text as nothing ("King Botulf of the  (Icy,
  Peace)", "Icy  Emissary"), and in a list of peoples ("Pick A Player", "Select Human Player") as a greyed round
  button with no word, which cannot be picked. A single-player game loaded from a save marks the human's own
  leader name alone: the computer's peoples are the rules' again (a tribe named blank, handed to the computer and
  saved, loads as the rules' people of its slot). The bot server hands out the names, not the word before them.
- Costs are stored in whole rows of the build box: shields = cost × rows in the build box. Moves are stored multiplied by
  the road factor, HP in tens.

### Dialogs

| What | Where |
|---|---|
| `Dlg_LoadPopup` (thunk) | `0x40314D`, thiscall `(this, FileName, SectionName, ...)` |
| `Dlg_CreateAndWait` (thunk) | `0x401118`, thiscall `(this, Timeout)` |
| `Dlg_CreateDialog` (thunk) | `0x4026D5`, thiscall `(this)` – passed by **all** dialogs |
| The templates' numbers (`%NUMBER0..`) | `int[6]` at `0x63CC30` (setter `0x421DA0`) |
| The templates' strings (`%STRING0..9`) | `char[12][260]` at `0x63CC48` (setter `0x40FF60`, `DlgParams_SetStringText`); the templates use the first ten |

`TDialogWindow`'s offsets are the `DLG_*` defines in `botserver.c`. A control entry has its `HWND` at +0x1C; the entry
size is `0x3C` for buttons and checkboxes, `0x40` for list rows.

- A dialog shown outside `Dlg_CreateAndWait` lives in the memory of the function that shows it, often its stack: once
  that returns, the memory is reused and may name live controls of other windows. b1204 s1 t378 read a dialog "?" for
  40 minutes whose two buttons were the map window's zoom buttons. A dialog's buttons are its own only where their
  parent draws through the dialog's graphics object (`TDialogWindow`+0 = the parent's `GetWindowLong(hwnd, 0xC)`):
  `dialogs.c` takes no other.
- Selectable rows (radio choices, lists) are in the listbox chain: index +4, text +8, next +0x10. Checkboxes and the like
  are in the list item chain: index +0, text +8, next +0x10. Text lines are linked via +0x1C.
- The buttons are standard types from `Buttons[]` plus custom ones from `ButtonTexts[]`. A standard button can carry a custom label
  on screen ("Start Game", "Join Game").

### Windows, text and controls

| What | Where |
|---|---|
| IAT `DrawTextA` | `0x6E7E74` |
| IAT `FillRect`, `BitBlt`, `StretchBlt` | `0x6E7E7C`, `0x6E7A7C`, `0x6E7A78` |
| IAT `CreateCompatibleDC`, `DeleteDC`, `CreateWindowExA` | `0x6E79F8`, `0x6E7A08`, `0x6E7D50` |
| IAT `GetWindowLongA`, `GetClassLongA` | `0x6E7E2C`, `0x6E7E9C` |
| The game's `FillColor` (thunk) | `0x4011B8`, cdecl `(PDrawPort, PRect, Color)` |
| The game's `CopyToPort` (thunk) | `0x402081`, cdecl `(Src, Dst, XSrc, YSrc, XDst, YDst, W, H)` |
| Window → drawing surface | `GetWindowLong(hwnd, 0xC)` = `TGraphicsInfo` → +0x40 `TDrawInfo` → +4 HDC |
| A window's graphics object, by window | `GetWindowLong(hwnd, 0xC)`: the map `0x66C7A8` (`TMapWindows[0]`), the status panel `0x6ABC68`, the world panel `0x63C818`, the city window `0x6A91B8` (`TCityWindow`); a dialog's is the first field of its `TDialogWindow` (`WINDOWS ROLES`) |
| The checkbox's state | `GetWindowLong(hwnd, 0)` = control object → +4 inner object → +0x30 the tick (1 byte) |
| Selected radio button | same path; the group's buttons share the inner object, selected index at +0x40 |
| The text fields' window procedure | `0x5D2A0A` (the site of the editbox fix; continues at `0x5D2C94`) |

### The map window and the city screen

| What | Where |
|---|---|
| `TMapWindows[0]` | `0x66C7A8`; the view's first tile (x, y) +0x2E8 (a world less high than the window is drawn in a band from that row: rows above it get a place in the window but are not drawn), tile size (w, h) +0x308, client area size +0x328 |
| A tile's village (hut) | not in the tile's bytes: `0x5B8FFA` (`MapSquareHasVillage`) draws one where the special-resource pattern holds with `& 0x1F` and `+ 8` (one tile in 32), on land (`MapTerrainIsOcean` `0x5B89E4`) whose last visitor (byte 5 >> 4, `MapGetOwnership` `0x5B8A1D`; 15 = nobody) is nobody - the first unit on the tile takes it (`civilopedia.hut`). The trust boundary hands out no tile's last visitor, only "nobody" where the map draws a village, as last seen like the terrain (`viewfilter.c`) |
| The Demographics' measures | `0x433434`: see [The Demographics](#the-demographics) |
| `MapWindow_MapToWindow` (thunk) | `0x4018DE`, thiscall `(this, &wx, &wy, mx, my)` |
| `TCityWindow` | `0x6A91B8`, size `0x16E0`; shown city `CityIndex` +0x159C |
| Hit table `TCitySprites` | `0x6A9490`: 200 entries × 24 bytes (`x1, y1, x2, y2, type, index`), count at +0x12C0 |
| The city radius spiral | dx `0x628370`, dy `0x6283A0`: 48 × `int8` each, of which the first 21 are the city radius (index 20 the centre) and 21-44 reach out to radius 5 |
| `TCity.Workers` | +0x30: bit *n* = spiral index *n* is worked; bits 26 and up = number of specialists |
| `TCity.Specialists` | +0x16: two bits per specialist (role) |

The hit table's types: 1 = the resource map, 2 = citizen (index = position in the row), 3 = unit present (index = position in
the icon row), 4 = row in City Improvements, 6 = supported unit (index = the unit's id).

### The wait loop

The game waits for input by spinning on `PeekMessage`. The four calls `call [PeekMessageA]` are at `0x5BBA64`
(`ProcessMessagesOrVideo`, filter 0,0), `0x5BBB91` (`CheckAudioDoneMessage`, filter 957 = `MM_WOM_DONE`, the
wave-out "buffer done" message - the one the idle wait spins on), `0x5BD2F9` and `0x5BD31D` (mouse-message
ranges), the IAT entry `0x6E7E04`. The CPU fix replaces all four calls and rests only where the filter is 957
(`peek_message_idle`); the other three pass straight through.

### The player's turn (read from the disassembly)

| What | Address |
|---|---|
| The network host's turn | `0x5AA0E5`; it calls the player's turn loop at `0x5AAD85` |
| The player's turn loop | `0x48A416`: brings up the next unit, and the End of Turn prompt when none is left |
| Its unit wait | `0x48A004` (message pump `0x48A33E`): spins while the moving unit can still move (`0x5B633F`), `0x62804C` and `0x628044` are set, `0x64B9BC` (the turn in progress) is set, the number of units is unchanged and the people is human |
| Its End of Turn wait | `0x48A374` (message pump `0x48A3DD`) |
| Next unit | `0x489859`: with no unit able to move, the active unit becomes -1 and the map goes to View Pieces |
| The menu command dispatcher | `0x4E2803`: drops the command (logged "menu_exec() blocked by XD_FlushSendBuffer()") while `XD_InFlushSendBuffer()` is true or a network guard flag `0x6AD8BC`-`0x6AD904` is set |
| Orders | Fortify `0x450` → `0x58CCE6`, Sleep `0x451` → `0x58CDE5`, Wait `0x470` → `0x58BDFD`, Skip Turn `0x480` → `0x58BD60`, End Player Turn `0x490` → `0x58BD84` |
| View | Move Pieces `0x301` → `0x489A0D`, View Pieces `0x302` → `0x4897FA`; `0x6D1DA8` 1 = Move Pieces |

- **The Orders and View commands never end the turn themselves; only the turn loop does.** End Player Turn marks every
  unit of ours as moved, Skip Turn the moving one, Wait flags the unit (`0x4000`) and calls next unit; Move Pieces calls
  next unit. Enter ends the turn only in the map's key handler (`0x411A85`), and only while TGame+6 (`0x655AEE`) bit 0
  is set - which the turn loop sets (`0x48A71D`) when no unit is left. A command given while the turn loop is not
  running writes the units' state and nothing follows.
- Between the units it puts up for orders, the turn loop carries our units under Go To (orders 11/27) on their way,
  each one the active unit while it moves: a look then sees a unit up that is not waiting (api_test t_unit_plan: a
  Caravan under Go To read as up, gone or asking at a city - CARAVAN - by the time an order came). `TurnKeeper.attention`
  counts such a unit as waiting only if it is still up, on the same tile, once the game rests.
- `DeleteUnit` (`0x5B4391`) sets the guard flag `0x6AD8C0` and the host clears it after `XD_FlushSendBuffer(5000)`:
  menu commands given in that window (at most 5 s) are lost without a trace.

### Network

| What | Value |
|---|---|
| Game discovery | UDP 4994 (broadcast) |
| The game | TCP 4993 |
| Socket buffer | `SO_SNDBUF`/`SO_RCVBUF` must be set to and **read as** `0x2000` |
| The bot server (ours) | TCP 4950 |
| "Simultaneous moves offered" (`CIV.INI` read at the start) | `0x6C3160` (dword), read by the setup dialogs (`0x445BA0`, `0x445D7F`) |
| The game's move order (1: simultaneous) | `0x6AD684` (byte), set from the host's tick (`0x654C7C`), sent in message `0x33` |

## Dialogs

- The dialogs are loaded from `GAME.TXT` (and others) by section name (`@MAINMENU`, `@NETWAITING` ...). The section name is the
  stable way to recognise a dialog. Dialogs built in code have no section and are reported as `?`
  ("Select Unit To Activate", the tribe choice "Player 1: Select Your Tribe" in network games).
- Research choice, production choice, text input and drop-down lists are not shown via `Dlg_CreateAndWait` but run their own modal
  loop after `Dlg_CreateDialog`. `Dlg_CreateAndWait` clears the loaded section name before the dialog is created; for
  such dialogs the stack's topmost name applies. The DLL's `Dlg_CreateDialog` hook clears it too once taken, so a dialog
  built in code after a listbox dialog reads `?`, not the listbox's section.
- Such a dialog can be opened over a `Dlg_CreateAndWait` dialog that still stands: a network client's build list under
  the host's CLIENTQUITWAIT (b1216 s3 t571). The DLL takes the dialog last made through `Dlg_CreateDialog` as the
  topmost (DIALOG, DLGINFO, the window roles) while it is alive, was made with the stack at least as deep as now, and is
  not the stack's own top; the stack's dialog under it is then "dialog-below".
- Such a dialog's object often lives on the stack of the function that shows it. Once that function returns, the
  memory is reused while the first button can linger on the screen for a moment; read then, the object holds anything
  - `0xCC` fill, pointers into the program's code. The DLL therefore counts the dialog as alive only while its object
  still points at the button it was found with (`ButtonControls` +0x274 → +0x1C), and the client drops a dialog
  whose buttons are no windows or whose text is not text (`Player.dialog`).
- The tax window (Kingdom → Tax Rate, its title line "How Shall We Distribute The Wealth", three sliders) is no dialog
  of the game's: `DLGINFO` reads nothing for it. A dialog object found before its first button was read, whose stack
  memory the tax window then reuses, can read as a dialog with the tax window's own OK button among its buttons and
  unreadable text; the client recognises the tax window by its sliders and its title or "Taxes:" line, lists it as
  `other` (a report closed with its OK) whatever the dialog read says, and does not count such a dialog as shown.
- The waiting room ("Available Players") and the game list in the network game's lobby carry the section name from the dialog before and are
  therefore recognised by their title.
- **Enter on a `WAIT*` dialog means Cancel.** Waiting dialogs ("Waiting for ...", "Awaiting Opponent's Response...",
  `PARLEYWAITING`) have Cancel as their only button, and Cancel aborts the connection, the game start or the negotiation.
  Never press Enter on an unidentified dialog. `Attention` reports them as `WAITING`, and `decide()` does not press
  Cancel there without an explicit `button=`.
- A repeated Enter is never harmless: the client re-asks pure questions after a reconnection but never repeats
  input.
- Every dialog change takes about 0.5 s in the game itself.
- Three quickly posted arrow-downs can give two steps. Choose menu rows by clicking the option and then OK.
- In dialogs with radio buttons `selected` in `DLGINFO` does not follow the arrow keys; reading back is not adequate as a check
  of a choice made with arrows.
- Dialog lists are read from the dialog's row chain and therefore come complete regardless of scrolling (`RESEARCHGOAL`,
  `AIRLIFTSELECT`, `GOTO`); selection with Home/arrow down scrolls the list by itself.
- The city lists (tested with renamed cities in senior.sav and modern.sav): `GOTO` holds the cities the unit can reach,
  alphabetical, a city with an airport written "Rome (Airport)"; of cities with one name, the one with the higher index
  in the city table comes first. `AIRLIFTSELECT` holds our other cities with an airport in the order of the city table
  (ascending index), not alphabetical. The index is the city's slot, which follows the founding order unless a slot of
  a lost city is taken again.
- The checkboxes' state persists between sessions (Game Options, the chat window's ticks) and must be read, not assumed.
  The game's own controls do not respond to `BM_GETCHECK`; see the table above (`CHECKED <hwnd>`).
- **Radio buttons only take clicks on the ring itself** (x ≈ 8 in the control, half the height), not on the text. A click on
  the text leaves the default untouched. The selection is read with `SELECTED <hwnd>`.
- Sliders (the tax window, scrollbars) obey neither posted clicks nor `SB_LINE*`, but `SB_THUMBPOSITION`
  sent to the owner window.
- An information window can lie on top of a dialog (the score table over the tutorial box `FIRSTMOVE`); the dialog can
  then not be answered. The window list comes in z-order, and the topmost window decides the state.
- Buttonless windows (the throne room, "Click mouse to continue...") are closed with a click in the window.
- The spaceship picture (shown to every player at a launch: "S.S.S. Philip II (Spanish)", the ship, "Estimated
  Arrival: A.D. 975") is a 640×479 window over a black full-screen one, with no controls: its OK button is drawn into
  the picture, 55 px from the right and 44 px from the bottom edge, and only a click there closes it.
- The same picture is the spaceship report (World → Spaceships, `SPACESHIPS` "View Which Spaceship" when anyone has
  begun one, `NOSPACESHIPS` "The space race has not yet begun!" otherwise). The list names every people whose ship
  is begun, embassy or none (a Babylonian player saw 'Romans', 'Germans' with an embassy with the Romans only), and
  each report is read the same way. The report types itself out a letter at a
  time - Structural, Propulsion, Fuel, Habitation, Life Support, Solar Panel, Population, Support, Energy, Mass, Fuel
  (%), Flight Time, Prob. of Success - at about four letters a second (a full report takes most of a minute): the
  first click on the drawn OK finishes the text, the second closes the window. Escape does not close it. The labels are drawn in red, the values in another
  colour. The fuel line ends "(Fusion Powered!)" where the ship's people knows Fusion Power, and such a ship flies a
  third faster: the flight is mass x 5.6 / F(pairs) years with it and mass x 7.5 / F(pairs) without (F = 100, 1100,
  2100, 3100, 4100, 6100, 8100, 11100, 14100 for 0-8 complete component pairs; every seat's reports turn on the turn
  it learns Fusion Power).
- On our own ship once it can fly (every part of a module set and a component pair, joined), the picture shows a
  Launch where the lone OK stands (x 564-625 of 640, 44 px above the bottom; red face 0xB30000) and moves the OK to
  its left (504-551). A click on Launch sends the ship at once, with no confirmation: the picture is drawn again with
  "Estimated Arrival: A.D. 276" and an OK where the Launch was. A click on the OK finishes the typing of the report;
  a click elsewhere moves it on a few letters. The buttons are drawn from the first letter on, so the face where the
  lone OK or the Launch stands (46 px from the right, 52 from the bottom) tells them apart at once: green (0x235737)
  for the lone OK, red for the Launch. The place of the OK beside a Launch is safe to click on any ship - that OK, or
  bare picture - and the bot clicks the lone OK's place only where that face is seen green or the ship is another
  people's (b827: a second click there, after the safe one seemed not to take under load, launched a ship the bot had
  not chosen to launch). A ship that lacks a kind of component or module has no Launch (20 structurals, 4+4
  components and no modules: the green face), so where its report shows a kind at 0 the lone OK is safe too - the
  way to close the picture when it lies under the map, where no face can be seen and a click beside the lone OK is
  bare picture that neither closes it nor brings it forward; a click posted to the lone OK closes it there. The
  Zulus' smallest ship (15 structurals, a pair, a set) was given 79 %.
- The bot server's `PIXEL <hwnd> <x> <y>` gives the colour on screen at a point of a visible window: buttons drawn
  into a picture have no text and no control.
- A finished `SS Component` or `SS Module` asks which kind it becomes: `COMPONENT` "Select Spaceship Component"
  (Propulsion, Fuel) and `MODULE` "Select Spaceship Module" (Habitation, Life Support, Solar Panel), each option with
  how many the ship has ("Fuel (0 so far)"). The first option is the default.
- Once a spaceship is launched the calendar goes one year a turn (twenty a turn before, early in the A.D. years):
  "Estimate arrival in 435" at A.D. 420 was thirteen turns.
- The calendar's late bands are the same in games of every length and difficulty: five years a turn from A.D. 1500,
  two from 1750, one from 1850 (the founding notices' years in b829, b837, b839, b841, b842); the bands before 1500
  differ with the game's length (`civilopedia.LATE_CALENDAR`, `years_after`).
- After an arrival a client may show `CLIENTQUITWAIT` ("The Host is transferring to a new machine") instead of the
  empty message box; either way the game is over for it.
- Spaceship parts (`SS Structural`, `SS Component`, `SS Module`) need the Apollo Program built by anyone and the
  advance - and are not offered before the calendar reaches the A.D. years. A Factory is not needed: once the race
  opens every city offers them (b845 seat 3 built parts in 33 cities with no Factory begun in the whole game; the
  Civilopedia's Apollo Program "Allows construction of spaceship improvements").
- A spaceship's arrival ("Spanish spaceship arrives on Alpha Centauri!", `EAGLEHASLANDED`) ends a network game: each
  client answers an empty message box and drops to the main menu with no score, and the host shows `SERVERQUITWAIT`
  ("Host Quit Sequence: Please wait until the current players finish their moves.") - a buttonless box that stays
  for good, since the seats it waits for are gone. `CLIENTQUITWAIT`, the same title with "The Host is transferring to
  a new machine", tells a client to wait. Clients still in their move when the ship lands stand in `CLIENTQUITWAIT`
  instead, and the host in its box waits on their moves for good. Both boxes draw through a dialog's graphics object
  with no button: the bot server names them dialogs.
- **A spaceship scores only when it lands.** The Civilization Score page (Labels.txt: Citizens, Achievements,
  Spaceship, Peace, ...) has no line for parts built: a people whose ship is in flight is shown "Spaceship: (100
  possible)", which the total leaves out (b376's closing page: 989 + 320 + 100 peace + 10 future technology = the
  1419 shown, the possible 100 not in it), and the people whose ship landed "Spaceship: (100)", counted in the total
  (b375: 1024, b697: 642, each part summed). Each of the three ships had one habitation module (10,000 colonists,
  Describe.txt `@@Spaceship Module`) at 100 % success - 100 points; what more modules or a lower success chance
  give was not seen. A ship that has not landed when the game ends, or is beaten by another's landing - which in a
  network game ends every seat's game with no score at all (above) - is worth nothing; the Apollo Program counts
  only as a wonder among the Achievements. The game's own texts (Game.txt `CENTAURI`, Describe.txt, PEDIA) say
  nothing of the formula.
- **The score routine** is `0x4A28B0` (cdecl `int score(int civ)`, through the thunk `0x4024E1`), called by the
  Civilization Score page (`0x434E39`), its scenario branch (`0x435055`) and once a turn for the human civilization
  (`0x486F70`). It returns the total and leaves the parts in globals `0x673F54`-`0x673F8C`: citizens = the sum over
  the civilization's cities of size + happy - unhappy (TCity +0x09, +0x52, +0x53 - **stored** in the city, not
  recomputed), wonders x 20, a landed ship (TCiv +0x406 x the success figure; in flight it is "possible" only),
  future advances x 5 (TCiv +0x11), and the parts every civilization shares: pollution, peace (from turn 200),
  barbarians. A sole survivor's conquest bonus replaces the total where larger. It draws nothing; its ship
  statistics (`0x596EEC`) write into the civilization's record (TCiv +0x400 flags, the ship's figures at +0x402 to
  +0x406 while it is not launched), so the routine is not called: the bot server's `SCORE` (`score.c`) reckons the
  same parts from the same fields on the game's own thread, read only - matched against the Civilization Score page
  part by part on saves at turns 105-530 (pollution, peace, future advances, wonders and barbarians among them). It
  leaves out a landed ship's points (they need the ship's success figure, which only the statistics routine works
  out; the game is over by then) and a scenario's objectives. The peace part is 3 x the turns at peace (`0x655B14`)
  up to 100, from turn 200; pollution -10 x (`0x655B12` - `0x655B10`); barbarians 25 x their level (`0x655B09`) - 50;
  the conquest bonus 100 x the difficulty + 2 x (570 - the turn) + 400, scaled 5/4 or 4/5 by flags 4 and 8 of
  `0x655AF0`. Beside the parts `SCORE` gives each civilization's cities (the city slots it owns, TCity +0x08) - no
  part of the score, the truth that the Strategist's estimate of a rival's unseen cities is measured against. `SCORE`
  answers only the referee's token (CIV2BOT_REFEREE) or debug mode: the score of other peoples and their city counts
  are not on the player's screen, and the API hands them to no bot.
- The network game's information dialogs have a timeout and disappear by themselves (`RETIREAI` after about 15 s).
- A single-player game drops a menu command posted while the AI moves: in a late game (75 cities, the AI's part of
  the turn some 17 s) not one of six presses of Save Game brought the file dialog up; early in a game, with the
  AI's part short, most do. In the player's own turn, with nothing asked, the menu is always taken.
- The Windows file dialog (class `#32770`) for Save/Load Game lives in the game process: the text field (`Edit`) and the buttons
  are controlled like other controls. "Already exists – replace?" is a separate `#32770` box with Yes/No; errors such as
  "File does not exist" come the same way. The file dialog changes the process's working directory, so `GAME.TXT` must be opened
  with the path next to the exe file. The file name field is an `Edit` in a `ComboBox` in a `ComboBoxEx32` in the box, the
  buttons are Open/Save and Cancel; the dialog is recognised by that field and its Cancel, not by the first box and
  field listed.
- A save file the game cannot read (wrong owner or permissions in the container) gives "file is not a saved game".
  `podman cp` makes the file root-owned; run `chown` afterwards.

### The templates' parameters

The turn's messages ("Cordoba builds Temple.") are templates in `GAME.TXT` with the placeholders `%STRING0..9` and `%NUMBER0..`.
The game puts the values in the tables at `0x63CC30` and `0x63CC48` before the dialog is loaded. The setter functions do not catch
everything – the game often writes directly into the string table with `strcpy` – so the tables are copied when the dialog is created
(`dlgparams.c`). Slots that the section's template does not use contain leftovers from other dialogs; only the placeholders
the template actually mentions are handed out.

A people's name is no key (a tribe may be named blank, or like another), so a slot that shows a people's name is also
marked with that people (`param PEOPLEn <leader id>`), from where the game took the text:

- **Our own seat's dialogs:** the setter `0x40FF60` (thunk `0x401E29`) is handed the very pointer a name getter returns
  – leader `0x493B10`, plural `0x493C7D`, adjective `0x493D13`, from the civilization's own names (`0x64BCF8` + civ ×
  `0xF2`) or the rules' leader table (`0x6554FC` + leader × `0x30`, string ids through `0x403387`).
- **Another seat's act in a network game** arrives as a packet with ready-made texts, the sender's names. The
  dispatcher `0x511BA2` is reached only through the thunk `0x4030C1` (one call site, `0x4822EF`) and handles one
  packet a call, the head of the receive queue at `0x631130` (+4 message id, +8 strings, +0xC numbers, +0x10 and
  +0x14 two fields, texts from +0x1C); it copies the texts into the slots itself. The fields' meaning is the sender's:
  the city's new owner is in +0x10 for `CITYCAPTURE`, `CITYWINALLY`, `CITYLOSEALLY` and `CITYCAPTURE2` (taken, incited
  or dropped on), the actor in +0x10 for `SABOTAGETWO` and in +0x14 for `SABOTAGEONE`. A slot is marked with that
  people only where its text is one of the people's names: the sabotage notices name no people ("Granary
  destroyed!"), so nothing of the actor is handed out. `ENEMYEMBASSY`, `ENEMYINVESTIGATE`, `STEAL`, `DESERTED`
  and `CIVILWAR` (an incite's first notice, before the `CITYCAPTURE` that carries the inciter) carry no people at all:
  the slot that names the actor is marked unknown (`PEOPLEn ?`), and the library reads the people from the word alone,
  where it names exactly one. The other notices of the same sender (`ABANDONWONDER`, `STILLWONDER1` / `2`,
  `LOSTWONDER`, `CANESCAPE`, `ESCAPE`) hold a wonder, the receiver's own civ or a local in their fields, no actor:
  their slots are left unmarked.

The order of the answers varies between sections: treaty offers have yes on top, demands have no on top. `proposals.py` therefore carries
`accept`/`refuse` per section, read from the templates.

The historians' notice (`HISTORY`: "Livy completes his epic history: 'The WEALTHIEST Civilizations in the World'")
goes on in the same dialog with the list itself, lines the game writes in code below a blank one: "1.  The Glorious
Civilization of the Greeks", "2.  The Great Civilization of the Romans" - the word for each place is `HISTORYRANK`'s,
in its order. Who writes and by what measure is the game's chance at each report; the reports come every 20 to 50
turns (tools/fixtures/history.sav is a turn before one).

## Windows and text

- The game has a real Win32 menu bar. Greyed status is not updated until `WM_INITMENUPOPUP`, and menu items are greyed
  even while a modal dialog is up – read the menu when the game is at rest.
- A control the game has greyed still answers a posted click; the game ignores what the click asks for, exactly as it
  ignores the player's. The greying is drawn, not a window style, so `IsWindowEnabled` does not see it.
- The game visits its wait loop even while a dialog is up and while another player moves, which is what makes it
  possible to hand it a memory read to make (`civ2_read_in_game`): the copy is then taken between two of the
  game's own steps instead of in the middle of one.
- A seat whose game dies is noticed at the turn's end. Measured with the client's process stopped: the host showed
  `LOSTCLIENT` ("You have lost the connection to the player named client1.") some 12 s later, as its turn ended, and
  went on - the lost seat's people taken off the game's human players (the bit mask at `0x655B0B`, `Game.human_civs`) and
  played by the AI. With the host's process stopped, the client showed `LOSTSERVER` ("... to the host computer.")
  within 3 s and dropped to the main menu: with one client there was no seat to move the hosting to. The sockets say
  it at once - the shim counts the peer connections the game accepted or reached (`NETSTAT`): one while both sides
  live, none the moment the other's process dies.
- A seat whose game hung while the host waited on it in the AI's moves was let go the moment its process was killed:
  `LOSTCLIENT` at once, and the turn went on. One that crashed into Wine's debugger was never let go - the host stood
  in "AI Moves" for good, the seat still human, even after `civ2.exe` was killed; the debugger process was left, and
  likely held the sockets. `tools/arena.py revive` kills it too.
- A network cut that closes no connection (the client's container taken off the game's network) is not noticed:
  in seven minutes the host showed nothing, kept the seat human, and waited about 65 s a turn for its moves before
  going on without them; `NETSTAT` still counted the connection.
- A client that stops reading its network is a "deaf" seat: it shows another move than the host, or the same, works
  on end and hears nothing. The kernel tells it apart from a quiet network: bytes from the host pile up unread in the
  client's receive queue while the host's send to it blocks on the full window (`rwnd_limited` in `ss -ti`) - and the
  host waits on that seat. The shim sums the unread bytes of the game's stream sockets (`FIONREAD`, the third number
  of `NETSTAT`, `Civ2Client.net_state`), and `THREADS` says where each of the game's threads stands (the module at
  its instruction pointer, the return addresses on its stack) - no debugger can attach in the game's container. A
  game reading normally drains its socket within milliseconds; `supervise` revives one that leaves bytes unread for
  a minute. The cause: `GetTopUnitInStack` (`0x5B2D39`) finds the first unit of a tile's stack by walking
  `prev_in_stack` (`units[i] + 0x16`) to a unit whose prev is -1 or itself, and a client's copy of the units table is
  not always consistent (the host's state comes in pieces), so a cycle in the chain holds the game's thread in that
  walk for good. The game's own repair, `CheckAndRepairUnitStack` (`0x5B2590`), returns at once in a network role
  (the flag at `0x6AD918`, set on the host), which is why the host never hangs and a client does; on a client it
  walks the chain itself with no other end than a link below zero (`jl` at `0x5B26CA`). The cycle is among units
  hidden from the player, which a `READ` hands out zeroed, so no scan from outside finds it. The DLL therefore bounds
  the walks through their thunks: `GetTopUnitInStack` and `GetBottomUnitInStack` give up after as many steps as
  there are unit slots, the step `NextInStack` (`0x5B2C82`, which the game's loops call as `u = NextInStack(u)`
  until -1) answers -1 after as many chained calls, and `CheckAndRepairUnitStack` is skipped where a chain from its
  unit does not reach -1 within the table's size (`civ2patch.c`, `stackwalk=ours`). The evidence at a revive samples
  `THREADS` three times and runs the units table through `civ2arena.arena.stack_cycles` and `stack_exits`.
- A game in progress can be joined ("Hot Join"): the LAN menu's game list shows it ("lantest (Open Game)", "Basic
  Game (3800 B.C.)", "Civilizations: 7 (Humans: 1)"), and after Join the client answers `GAMEPROFILE`, picks a
  people in the "Player 2:" list ("Babylonians (Hammurabi) (1 Cities, 1 Units)"), a gender and a name, and waits
  (`WAITINGONJOIN`) while the host shows "New Player Receiving Game State"; some 20 s later the client has a map
  ("Hot Join" window) and the host shows `NEWPLAYER` ("A new human player has joined this game. They have
  designated a net name of rejoiner."). Picking the seat's own people, now under the AI, gives it back to the seat:
  the host goes on meanwhile, its turns uninterrupted. The list offers the peoples other humans play too; taking one
  of those crashed the host's game. **The list takes its own preselection, not the row chosen:** it preselects the
  first people no human holds (by the host's word - a seat lost counts as human until the host has let it go, which
  can take a couple of minutes), and Home/Down (which move the dialog's `selected` as read), a click on a row's
  control and a double-click all leave it at that. A seat that comes in as another people stands out of step with
  the host, which waits on the moves of the one it thinks joined.
- XDaemon exports test hooks - `XD_EnableDebugFunctions`, `XD_SetPacketDelay`, `XD_SetDebugPacketDropRate`, all
  three C++-mangled and taking two ints - but they are compiled out of the shipped DLL: each returns 0 and nothing
  changes. A slow network has to be made elsewhere; the shim does it in `shim_send`/`shim_recv` (`NETSIM ours`).
- A game at rest works a little all the time: the cursor blinks and the panel redraws, some 25 short bursts a
  second between two looks at the message queue. Another player's turn does about 190 a second, of much the same
  lengths - so what tells them apart is the rate, not the length, which is how `IDLE` decides (`civ2patch.c`).
- The senate: under a Republic as under a Democracy, an attack on a treaty partner is asked about (`ANNOYPEACE`),
  and "Break treaty." brings `OVERRULE` ("You are overruled by the Senate! Action cancelled."): the unit stays, the
  treaty holds (`senate.sav`).
- The game asks before it lets an attack happen (a treaty to break) and reports after one has happened
  (`CITYCAPTURE` and the casualty reports). A dialog that is a report means the move was made; one that is a
  question means nothing has happened yet.
- **A click on a map tile next to the active unit where our own units stand moves the active unit there** (a
  Phalanx in Madrid stepped out onto the Settlers it was meant to hand the turn to, its move spent; a click on an
  empty neighbour does not). Picking a unit or a city beside the active unit therefore goes through viewing mode:
  View → View Pieces (`v`), then the click, which picks the unit and ends viewing mode (`Player.pick_tile`, used by
  `Commander.activate` and `Player.open_city`).
- **A click on our own unit is answered by the end of view mode.** A click on a tile of ours enters view mode for
  a moment; the game then ends it by itself - the unit clicked comes up if it has moves left, else the unit that
  moved before (senior.sav: ~50 ms; the same for a click made in View Pieces and for a row picked in "Select Unit
  To Activate"). A Move Pieces pressed meanwhile forges that answer, so `Commander.activate` looks without ending
  view mode until it gives up.
- **The Orders menu lags the unit put up.** After an order the game makes the next unit the active one (its record,
  the blinking) and rebuilds the Orders menu some 0.05-0.3 s later (longer under load); read in between, the menu is
  the last unit's line for line, ids and all (a Settlers on a roadless tile offered "Join City" and no "Build Road";
  3 of 12 units put up with Wait in senior.sav). A rebuilt menu has new ids - only where its lines differ: units with
  menus of the same shape share one menu, ids and all. The game can also put a unit up and pass over it at once
  (the next one up some 0.03 s later), so the menu may change twice; `Commander.rebuilt` waits for a change and for
  the menu to rest.
- **The Orders menu is rebuilt per unit with new IDs** and context-dependent labels. The Cheat menu's IDs also change between
  modes. Address menu items by label (`Player.do`).
- Accelerators with modifiers (Ctrl+L) are not triggered by posted keys: `KEY` posts one key at a time without
  modifier state, so `TranslateAccelerator` never fires.
- Every window is known by what it is (`Player._game_window`, `Player.census`): the map, the panels, the city window
  and the dialogs by the graphics object they draw through, which the bot server names (`WINDOWS ROLES`); the chat and
  the negotiation by their two text fields, the tax window by its three sliders and its words, a prompt by its text
  field; an advisor's note beside a dialog by its title (ADVICE.TXT: "Domestic Advisor", "Military Advisor"; the
  production list shows two); a report by its close control; a picture by its size or a spaceship's title. The window
  list (`WINDOWS`) is in z-order, the topmost first, each child after its parent.
- Advisors, the city screen, the tax window and the status panel have no readable structure in memory. The game draws **all** text
  with `DrawTextA` (34 call sites via the IAT) onto a memory DC per window. `screentext.c` captures the text per drawing surface with
  position, removes an entry when something is drawn over it (`FillRect`, `BitBlt`/`StretchBlt`, the game's
  `FillColor`/`CopyToPort`, new text – shadowed text is drawn twice) and lets the text follow along when surfaces are copied.
  New text clears what lies under it, and the same words in a two-pixel margin (its shadow); text drawn a letter at a
  time (the spaceship report) puts a narrow "i" or "l" within that margin of the next letter, which must not clear it.
  `GameWindow.lines()` runs letters that touch together into their words.
- Button labels are drawn in a temporary DC right after the control's `CreateWindowExA` and copied with the game's own
  memory routines; they are bound to the control via that sequence and remain valid until the control disappears.
- Window DCs are reused between windows. Text drawn directly on a window DC is therefore keyed on `WindowFromDC`, not
  on the DC handle.
- Only drawn text is readable, and text drawn over is gone. The table of drawn text is bounded (`screentext.c`): entries
  of destroyed windows and deleted memory DCs are cleaned out as it grows, and when it is full of live text the
  oldest half of the surface holding the most - the map's labels, late in a game - is given up, never a control's
  label: the status panel's heading and a window's button labels are drawn once and must stay.
- The Civilopedia page the game shows after a discovery (Go Back, Tree, Description, Close) has a close box in its
  top left corner, as the game's other windows have. A click in the middle of the page follows a link instead.
- Windows without structure are read as drawn text: only what is scrolled into view is visible, the rest is reached with the scrollbar one page at a time.
- The colour the text was drawn in is kept with it (`GetTextColor` at the call). The game says things with colour that
  it says in no other way - a marked row in a list is written in white against its highlight. A caption drawn twice for
  relief keeps the last drawing, which is the shadow, so a button's own colour is not what the entry carries.
- The city screen's "Food: 13  Surplus: 3" is what the city eats - two a citizen, and its settlers' share - and
  what is left over: the row's wheat together (16) is what its tiles yield (`CityTotals.food_produced`). The first
  number moves with the size, not with the tiles worked.
- The advisors' lists: the name column starts at x = 148, the row height is 15 and headings have height 20. The city's size is
  on the city icon to the left and belongs to the nearest preceding row. The attitude advisor shows only faces, no text.
- The chat window and the negotiation window are the same window type and are recognised by their text fields (two to three `Edit`). At
  the recipient the game opens the chat window by itself, then **without a window title**. `WINDOWS` truncates the text to one line;
  `WINTEXT <hwnd>` gives the whole log.
- Text from the game is Windows-1252 and can contain bytes missing from Python's strict table (0x9D); decode with
  `errors="replace"`.
- Snapshots taken while the game is working (AI turn, combat, turn start) can be inconsistent. Read when `Attention` says
  the game is waiting.

## The map and units

- The world holds at most 255 cities, all peoples' together. With as many standing, "Build New City" is still offered to a
  settler on a good site; the order brings no city, no dialog and no word, and the settler keeps its moves.
- The custom rules are the word at `TGame` +0 (0x655AE8): 0x80 Bloodlust, 0x100 Don't Restart Eliminated Players,
  0x8000 Flat World, and 0x10 set for *normal* combat - clear for Simplified Combat (the rules dialog sets the word to
  0x2F and adds 0x10 when the first box is not ticked; the combat code multiplies by hit points and firepower when it is
  set; UIA's `Civ2Types.pas` has it the other way round). The bot server passes the word on: the player chose them.
- The game gives every civilization a start on land of its own and leaves out those it finds none for: seven asked
  for on a world of 32x32 squares came to between 2 and 6, on a Small world (40x50) nearly always 7, on a Large one 7.
  `TGame.active_civs` says who is in the game.
- Special resources are not stored per tile: the game places them by a pattern of the coordinates and the map's
  resource seed (`TMapHeader.Seed`, 0x6D1168; 64 patterns), except on tiles whose terrain byte has 0x40 ("no
  resource"); a grassland's shield follows a pattern of its own. civ2.exe: the special of a tile 0x5B8EE1 (0 none, 1
  or 2, `MapGetSpecial`), the grassland shield 0x40BCB0 (`HasGrasslandShield`), both used by the yield of a
  city's tile (0x4E868F, `GetResourceInCityTile(city, spiral index, resource)`: the terrain table row
  `special * 11 + terrain` with the city's modifiers). `civilopedia.special_resource` works it out the same way; it gives what the map draws, so
  `MapTile.special` is known wherever the terrain is.
- A city's own tile makes a road's trade where a road gives any (desert, plains, grassland), one more under a republic or a
  democracy, though the tile's improvement byte has no road bit there (`civilopedia.tile_yield`, `city_center`).
- Movement is done with numpad keys. Map clicks are computed with the game's own `MapWindow_MapToWindow`; `MAPXY` follows
  the zoom level (tile size 80×40, 64×32 ...). "Standard Zoom" is not the level the game starts in – count zoom steps instead
  of assuming a level. Its `visible` means the tile's centre is in view, where a click lands on it: the map does not
  scroll past the world's edges, so the edge rows are never shown whole, and the last row not even to its centre.
- The map's scales: a tile 8 px wide (Max Zoom Out) to 128 (Max Zoom In), 8 px a step of Zoom In/Out; Standard
  Zoom is 64, Medium Zoom Out 40, and a tile is half as high as wide. The menu goes on offering Zoom In at 128 and
  Zoom Out at 8, where nothing happens. Several Zoom Out commands posted in a row are all taken.
- **A round world a little wider than the view is centred anew on nearly every unit.** At the one zoom where the world
  is 1,200 px wide in a view of 996 (60 columns at 40 px, 100 at 24, 150 at 16), the game centres the view on each unit it
  brings up in about half the world, although the tile is in view, and leaves it alone for the other half (which half
  goes by the view's first column). Each centring scrolls the map, the step's slide is played, and a click made
  meanwhile is not heard: picking a unit takes 2 to 4 s against 0.3 at every other zoom. The save keeps the zoom (410
  bytes from the end of a single-player save, a signed 16-bit step from Standard Zoom), so it lasts over a load. Not
  seen on a flat world, at 1,280 px, or where the whole world is in view. The library does not stay at that zoom
  (`player.recentres`, `Player.calm_tile_width`): it goes one step further out.
- **The World window** (the panel above the status panel) draws the world small; a click there centres the map
  window on the tile clicked, however far away. Its geometry is at 0x63C800 (int32s): +0x00 pixels a tile across,
  +0x04 pixels a row down (4/2 on a world of 80x50, 2/1 on 60x70 and 200x100 - the largest whole scale at which the
  world fits), +0x08 rows and +0x0C tiles across drawn, +0x10 the first row and +0x14 the first column (doubled x)
  drawn, +0x1C/+0x20 the window's client size (256x142), +0x2C..+0x38 the rectangle it draws in (8, 34, 248, 134);
  the world is centred in that rectangle. Where the world wraps the panel scrolls with the map window, keeping its
  view in the middle, and on a flat world it scrolls as well, so the first column is read, not assumed. Tile (x, y)
  is drawn at `left + (240 - columns * px) / 2 + (x - first) * px / 2` across (round the world where it wraps) and
  `top + (100 - rows * row_px) / 2 + (y - first_row) * row_px` down; measured on all three worlds, a click there
  centres the map within a tile of it. The bot server's READ passes this area: it is what the panel shows.
- A click on an empty map tile centres the map there. `center_on()` clicks the World window where it draws the tile
  first, and from there - a row by the world's edge, no World window - clicks its way towards a tile via the nearest
  visible empty one, and does not click the same tile twice when the map did not move. `MAPXY` also gives the view's
  size; the view is a linear map of the tiles (half a tile's width per x, half its height per y, the world wrapping
  east to west), so which tiles are shown is worked out from one answer instead of asking tile by tile - thousands
  of calls on a large map with the view far away. A tile is clicked only when its centre is a whole tile clear of
  the view's edges (`_clickable`): the map window's title is drawn over the view's top edge, and a click on a tile
  in the corner below it lands on the title. Nearer the edge, the map is scrolled first; an edge row of the world,
  which never gets clear, is clicked as it is.
- **A city taken loses a citizen.** Emptied and walked into, Edo 3 -> 2, Osaka 2 -> 1 and Hamburg 5 -> 4, on three
  loads alike (the combat lab's `capture3`, outside the city in record 0); CITYCAPTURE names the plunder.
- **A defender beaten in a city costs the city a citizen** when the attacker is a land unit and the city has no City
  Walls: one citizen for each win, at size 6 and at size 12 alike (Catapults against Warriors in four cities, every win
  on every load). Behind City Walls the city keeps its size, and a ship's win never costs a citizen, walls or not
  (Frigates against the same cities). An attack lost costs nothing. A city of one that loses this citizen is
  destroyed, with the defenders still inside it.
- **Settlers in a city of one: "Delay Settler production" empties the box.** With the box full the game asks (`GHOSTTOWN`)
  whether the Settlers may disband the city; the answer that keeps the city also takes the shields, only what lay over
  the cost is left (443 of 444 boxes read before and after in match logs). A city grows before its build is delivered, once its food box
  would go past full: a city of one with 20 of 20 food and a surplus pays for the Settlers in that same pass.
- A city of one taken by an enemy is razed: no CITYCAPTURE names it, only the Defense Minister's casualty report.
  The list of our cities is what shows it gone (`BotBase.on_cities_lost`).
- **Go To to an arbitrary tile is a drag gesture:** hold the left button on the active unit, drag to the target, release.
  The press starts the map's hold timer (400 ms, `0x410CCD`, MGE's timer slots); when it fires (`0x410B23`) the map
  takes the Go To state (`0x1FE` at the map window's `+0x358`), shows the Go To cursor (cursor resource 510) and
  takes the capture, and the release (`0x41114D`) then gives the order. A release before the timer's message is
  handled is a click on the unit's tile (a stack's "Select Unit To Activate"). In View Pieces (`0x6D1DA8` 0) the press
  starts nothing - no timer, no Shift read - and the release is a click where it lands: a pick from "Select Unit To
  Activate" passes through View Pieces, and a loaded game hands the unit over before it leaves it, so the drag waits
  for the status panel's "Viewing Pieces" to go (`Commander._moving_pieces`). After a zoom out the game reads the
  next press about 0.2 s late (the hold still comes within the hand's 2 s). Shift held as the button goes down
  skips the timer: the press reads `GetAsyncKeyState(VK_SHIFT)` (`0x410C5F`) and does at once what the timer's
  callback does. `DRAG` holds Shift this way (the DLL's `shiftdrag`; Wine's key state does not follow a `SendInput`
  Shift), about 0.2 s a drag instead of 0.6 s. Posted mouse messages suffice; the game does not poll the mouse
  pointer, the button or the time. A game busy for a moment changes the cursor late, so `DRAG` holds on until the
  cursor shows Go To (2 s at most) and says whether it came. The press (`0x410BC3`) returns before the Shift read when
  a modal of the game's own is up (`0x62EDF8`), in View Pieces, with the first map window in a busy state (`0x202`/`0x203`,
  `0x410E0A`), and - in a multiplayer game (TGame+0x1A, `0x655B02`, nonzero) - while another press, release or key of the
  map is still being handled (`0x6AD8D4`): the release that gives a Go To (`0x410F77`) holds that flag while it runs,
  and a press made meanwhile is dropped (a player's click there does nothing). `DRAG` therefore waits for those gates to open (3 s at most), and
  presses once more when the game handled a press that never reached the Shift read; its reply tells the gates still
  shut at the press, the wait, and the second press (`Civ2Client.last_drag_how`). The gates stand in `INPUT`'s
  seventh field (`InputState.map_gate`); the library waits on them (15 s at most) before a drag and before a unit's first
  move key, which the map's key handler drops the same way (a network seat's map held a press for over 3 s). A game process can show the cursor where `GetCursorInfo` never reports it (a seat's 110 holds in a row, its map in the Go To state through each drag), so `DRAG` also takes the state the cursor shows: the map window the press holds (`0x624F58`, -1 none) in state `0x1FE` (`0x66CB00`, `0x3F0` a window). Both tiles must be visible in the map window at the same time – otherwise centre halfway
  between and zoom out: to the widest tile at which the target fits round the unit (the game centres the view on the
  unit it activates), all the steps pressed at once, and the view left there for the next Go To. A click that centres the map starts a scroll the game finishes over several of its steps: a
  drag measured before the tiles stand still lands elsewhere - on the unit's own tile, which gives it a Go To to where
  it stands and no move. Wait for a tile to stay put (~150 ms) after centring or zooming.
  Go To to a city also works via the menu (the dialog `GOTO`).
- **A game process can stop taking the drag for good** without the DLL's timer fix. MGE's timers are sixteen slots
  (the manager at `[0x637EF4]`, the lowest free slot taken: the hold timer gets the one after the two animation
  timers') on multimedia timers whose callback is timerdll's `TimerCallBack`: it posts message `0x52C` (the slot) to
  the hidden `MrTimer` window and then sets the slot's notified flag (timerdll `+0x1F3F0`), which the game's thread
  clears after running the slot's work (`ResetTimerNotified`). When the game's thread handles the message before the
  timer's thread has set the flag, the flag stays set and the slot never posts again in that process: the hold never
  fires and every drag is a click on the unit's tile, whatever the unit or tile, bot restarted or not, until the game
  is started again. A dev game got there after 34 and 131 holds in a row; with the fix, none in 1,500. The Go To list
  to a city has no timer and still works. `INPUT` reads the game thread's input state (foreground, active, focus and
  capture windows, menu-mode flags, the left button) for comparison: a stuck process looks like a working one there.
- **Go To is accepted and then silently dropped when no path exists.** The game sets the order, searches for a path and removes the order
  again without a dialog. If the path is only blocked for the moment (zone of control, a foreign unit in a pass) the target is set but
  the unit stays put. Therefore confirm an order by the state a moment later (0.8 s), not by the order having been visible.
- `End Player Turn` with units left does not end the turn immediately but leads to the End of Turn prompt (Enter required). In
  network games the end of one's own turn is the same Enter prompt as in single-player mode.
- **A network game's turn has a wait before the move.** The turn counter moves on before the game says "It is our
  turn to move" (`OURTURNTOMOVE`); **the game goes through our cities only after that word** - a box bought full is
  delivered then, last city first, each report (`BUILT`, `BADBUILD`, `DISORDER`) holding the rest until answered
  (measured on duel.sav: a Spy and a Riflemen bought in Madrid and Cordoba read full through the wait and the word,
  and empty the moment the reports were through). A city read or changed during the wait is the previous turn's: a
  full box changed then delivers the new build instead. Until the word no unit is up and the status
  panel shows "Viewing Pieces" without its "End of Turn (Press ENTER)" lines (in our move one or the other shows; the
  menu offers Activate Unit from when the turn is ours, some seconds before the first unit), and a unit clicked can come up with Moves: 0 (b821; `BotBase.await_our_move` waits for the move). The host's pass through its cities follows its word exactly as a client's does (pass 686, duel.sav hosted; `BotBase.await_city_pass` waits it out). That pass also rearranges a city where it
  sees fit - a worker off a tile a foreign unit bars, a city grown, starved or celebrating - and it does so while a
  plan of ours is half done in the city if one is (b081-auto-t350, seat 2: the cities governed before the word and
  the undo of a plan meeting the game's arrangement in the second of the word and 8 s after it). A city window open
  defers the game's start of our turn (it asks for the window to be closed, CITYMODAL1), so governing cities before
  the word lengthens the very wait it races; `BotBase.await_turn_begun` holds the city plans until the pass is
  through. Seen from the seat, the gap before the word reads as Attention END_OF_TURN with no dialog and every unit
  spent, without the End of Turn prompt. After our End press a unit with no
  moves can stay up until every other player has ended.
- `End Player Turn` also skips units with a Go To in progress. Go To continues only if the units get their turn (orders,
  `Skip Turn` or `Wait`) and the turn is ended at the End of Turn prompt.
- `moves_spent` is reset at the next turn, not at the end of the turn. The status panel's "Moves:" is what the player sees; damaged
  units have fewer moves than the rulebook says.
- **Stack:** a click on a tile with several own units gives "Select Unit To Activate" (section `?`), one row per unit:
  `Spanish Caravan (Salamanca, Wine)`, `Spanish Archers (NONE)`. The dialog shows only the **9 topmost** units –
  no scrollbar, no "More", and the dialog's row chain holds those 9 alone; the status panel writes "(10 More Units)".
  A unit below them that awaits orders is still reached by the game's own turn: Wait (`w`) hands it to the next unit
  awaiting orders, the active unit's tile first, every unit of the stack (measured with fourteen Warriors: from the
  bottom up). A unit below them that rests (fortified, asleep, at work) cannot be reached until others have moved.
  After the answer the previous unit is active for a moment longer. **The row chosen is kept in the dialog's own
  record, not in its radio controls:** the dialog record's `selected` holds the chosen row's unit index (each row's
  record holds its unit's), while every row's control reads as selected. A click on a row the game has not taken
  leaves the default - the top row - chosen, and OK then brings up the stack's top unit; `Player.answer` presses OK
  only once the record shows the row (three clicks, then `StaleDialog`, `t_stack_row_taken`).
- **A click on a unit with no moves left** while another unit moves changes nothing: no dialog, the status panel
  and the active unit stay as they were - an unheard click looks the same. In View Pieces the click is answered:
  viewing mode ends and the unit that moved before comes up again (a unit with moves left comes up itself). A click on
  a stack in the field puts the map in viewing mode before "Select Unit To Activate" comes up, and the row chosen is
  answered the same way. In a city the unit's Unit Information lacks "Activate Unit and Close City Screen." (measured
  in senior.sav, `t_no_moves_left`). A unit with moves left comes up within about a second of the click (in the bulk
  at a load of 30 on 6 cores: 1.1 s at most, p95 0.7 s).
- The order in the status panel, the stack dialog and the city screen's icons is the stack chain (`prev/next_in_stack`).
- **Viewing mode:** a click on a tile followed by Cancel (or on a unit that cannot be activated) leaves the map in
  "Viewing Pieces". Units with moves left then never get their turn; View → Move Pieces (`v`) restores
  (`Attention.VIEWING`, `turn.resume_moving()`).
- The map scrolls when the game centres the next unit; a click computed just before lands on the wrong tile. A click right
  after a load can be lost, as can the first Enter after a load.
- Foreign units in a city are not drawn (the city is drawn over them), and of a stack only the topmost is visible. The unit's
  visibility bit matches what the map draws, even for distant units after a map change.
- The city's "known" bit is also set by reports; a foreign city is visible on the map only if the tile is also explored.
  The tile's city radius field (byte 2) reveals cities under fog and is never shown on the map.
- **Combat plays out round by round** and the damage changes meanwhile. Wait until the state has stood still (0.8 s) before
  the outcome is read. Defenders inside a city are not visible.
- Attacking during peace gives `ANNOYPEACE` ("Cancel action." / "Break treaty."); **cancelling still costs the unit's move.**
  Reports after a breach of peace (`CANCELPEACE`) can come several seconds after the combat.
- Transport: a move onto a tile with an own ship = board (the order `sleep`). The ship's `Unload` wakes the
  passengers; they disembark with an ordinary move next turn.
- Caravan into an own city → `CARAVANMENU` ("Keep moving." / "Establish trade route."; "Help build wonder" when the city
  is building a wonder). In a foreign city the trade route is established directly (`CARAVAN`).
  The report's "Revenue: N gold" is paid twice: N gold into the treasury and N beakers into the research under way
  (the civilization's `beakers`), one for one in every delivery measured (4 gold between two cities of
  one people; 12, 32, 44 and 48 gold to a foreign city). The delivery itself discovers nothing: the advance comes at
  the next turn's reckoning, and the box is then emptied - what it held beyond the advance's cost is lost.
- Diplomat into a foreign city → `SPYMENU`; a new embassy opens the intelligence report directly. Pillage →
  `PILLAGEWHAT` when the tile has several improvements.
- Airlift: `Airlift` → `AIRLIFTSELECT` (cities with an airport) → acknowledgement `AIRLIFT`; costs the unit's move.
  Paradrop: `Paradrop` and then a click on the target tile; the unit must have started the turn in an own city or airbase,
  otherwise `PARADROPRULES2`.
- **The turn start:** the game goes through the cities and shows reports in batches; between them the state briefly looks like "unit
  waiting". `attention()` therefore confirms a waiting unit one extra time (0.6 s) at the start of every turn.
- **A stack on the map is drawn as the first unit in the tile's chain** (`prev_in_stack < 0`), not as its best
  defender: Settlers at the head of the chain hide a Legion behind them, and the head is the unit placed there most
  recently. This is what `PlayerView.visible_units()` hands out for a foreign stack. **That it is a stack shows:**
  the map draws the top unit's shield doubled - a second shield of the owner's colour, darker, behind and up-left of
  the first - where a lone unit has one (seen on senior.sav with a Japanese Phalanx created onto Settlers beside
  Toledo and one alone a tile off). The panel of View Pieces names only the top unit. `SightedUnit.stacked` is that
  shield (the bot server hands out the top unit's next link as -2, viewfilter.c); how many stand under it does not show.
- The button "Veteran" in the Cheat menu's Create Unit is a mode that persists between units.
- **"x2 on defense versus horse" (Pikemen, flag bit 10 `0x400`) is x1.5 against a horse attacker** (static reading of the
  combat routine at `0x580616`-`0x5806C9`; measured by the combat lab: Horsemen against Pikemen on grassland won
  0.328 [0.290, 0.368] of 44 fights' rounds, as x1.5 gives and neither x1 nor x2 does): `def += def/2` after the defence function
  `0x57E33A`. The attacker is a horse when it is a land unit (domain 0) of one hit point (+0xE = 10, "1h") whose move
  allowance (`0x5B2A39`: the type's moves; under normal combat - `TGame` bit 0x10 - a hurt land or sea unit's are
  the type's move steps x hit points left / its hit points, truncated, then rounded up to a whole move (the road
  multiplier `0x64BCC8`), at least one move, two at sea) is exactly 2 moves - so Knights hurt below 7 of 10 hit points
  count as no horse - Horsemen, Chariot, Elephant, Crusaders, Knights in the standard rules, not Dragoons or Cavalry (2h). No unit
  list or role is read. The Civilopedia marks the defence of a flagged unit with `*` by the same bit.

### Combat, measured

Read by the combat lab (`tools/combat_lab.py`, `docs/tools.md`): units placed with the Cheat menu, every fight's hit
points read raw before and after, load after load (the game draws its random numbers anew on each load of a save).
A round's chance is blows landed / (landed + rounds lost) with Wilson's 95 % interval; the figures are from the
standard rules, normal combat.

- **A round is a draw of two numbers.** With A the attack and D the defence after their multipliers, each side draws
  a whole number below 8 x its strength and the attacker lands the blow when its number is strictly the greater:
  about A / 2D where A <= D and 1 - D / 2A where A > D - not A / (A + D). Over 3,400 land fights at Warlord to Deity
  the draw fits better than A / (A + D) by a log-likelihood of 690; ties to the attacker fit worse by 82, a scale of
  x16 as well (worse by 1) and a continuous draw nearly as well (worse by 16). At long odds the attacker lands about half what A / (A + D) gives:
  Horsemen against a veteran Phalanx dug in behind walls 0.102 [0.095, 0.110] (537 fights; A / (A + D) 0.182, the
  draw 0.104); Warriors against a Phalanx 0.211 [0.180, 0.247] (0.333; 0.219). A stronger attacker does better than
  A / (A + D): Legion against Warriors 0.877 [0.834, 0.910] (0.800; 0.859).
- The loser of a round loses the winner's firepower, from 10 hit points per hit point in the rules. **Some fights
  strike with firepower 1**, read from the damage dealt to a unit that lived: a Submarine defending against a
  Destroyer or a Cruiser, a Helicopter defending against a Fighter.
- **The defence multipliers**, each measured alone against a Horsemen or Legion attacker: veteran x1.5; hills x2,
  mountains x3, forest, jungle and swamp x1.5 (the terrain table's defence column / 2); a river +0.5 on the
  terrain's factor (below); dug in (fortified)
  x1.5; a fortress x2; walls x3 against land units, **in place of** the x1.5 for being dug in, not on top of it.
  **A unit in a city is fortified only when it is dug in**: Horsemen against three veteran Phalanx created in a city
  and not dug in won 0.282 [0.242, 0.327] of the rounds, against one dug in 0.212 [0.173, 0.256] (the draw 0.31 and
  0.21). A city above size 8 changes nothing against Horsemen (Phalanx dug in, size 12: 0.221 [0.197, 0.246]).
  An attack above the defence in a city follows the same draw, with nothing for the city itself (size-4 cities on
  grassland at King, three defenders dug in): Knights against Phalanx 0.608 [0.550, 0.663] (the draw 0.609),
  against Archers 0.610 [0.553, 0.664] (0.609), against veteran Phalanx 0.411 [0.379, 0.444] and veteran Archers
  0.420 [0.374, 0.467] (0.431); behind walls, Dragoons against veteran Phalanx 0.265 [0.221, 0.315] (0.271) and
  Cannon 0.457 [0.389, 0.527] (0.438). The fights won, 108 of 174, against 111.2 by the draw with each side's
  health before the fight.
- A hurt attacker attacks at full strength (Horsemen at half health against Warriors: 0.703 [0.646, 0.753], the draw
  0.719); its health only shortens the fight.
- **Chieftain doubles a human attacker's strength against the computer's defenders** (or halves theirs): the best
  multiple of the attack over 287 fights at Chieftain is x2 (x1 is worse by a log-likelihood of 381). At Warlord,
  Prince, King, Emperor (168 fights) and Deity it is x1. At Chieftain it is x2 against barbarians as well (Horsemen
  against a barbarian Phalanx 0.769 [0.664, 0.849], x2 0.75) and x1 where the defender is a human seat (181 fights
  in a network game). The Combat Guide's claim that only the barbarians' attack scales with the level holds for
  their attack (below), not for this.
- A fight against a human seat's defender is the same as against the computer's at Prince (500 fights, best
  multiple x1).
- **The defender sent is the one with the greatest defence times its share of health left**, the first of equals in
  the stack's order: in whole numbers, the defence x8, half again for a veteran, half again for being dug in, then x
  hit points left // hit points whole. That picks 213 of 216 choices recorded in cities of three and four mixed
  defenders (a fresh Phalanx sent before a veteran Musketeers at 45 % health, a fresh Warriors before a veteran
  Musketeers at 20 %); the three it misses are a point apart (36 against 37). The Pikemen's bonus against horse does
  not count in the choice (194 of 216 with it), nor does health left out (137). Hit points whole do not count either:
  in 104 fights against rebuilt AI stacks in the open, of two equals on defence the one with fewer hit points went out
  (a Caravan before Settlers, a veteran Legion dug in before Musketeers dug in) - by those or by the stack's order,
  the fights do not tell. A defender that beats
  attacks off can be promoted to veteran in the middle of the turn.
- **A hurt defender defends at full strength**, as a hurt attacker attacks (Musketeers at half health against a
  Legion: 0.628 [0.568, 0.684], the draw 0.609; against Horsemen 0.345 [0.301, 0.393], the draw 0.312).
- **A defence of 0 still draws** (its number is always 0): Warriors against a Diplomat won 0.871 [0.834, 0.900] of
  the rounds, 1 - 1 / 8A = 0.875; a Caravan, Settlers and an Explorer (defence 1) defend as any unit of 1.
- **A river adds 0.5 to the terrain's factor**, it does not multiply it (as "The Complete Civilization II Combat
  Guide" v1.1 on civfanatics.com has it): Catapult against Musketeers on hills with a river 0.440 [0.387, 0.494],
  a veteran 0.255 [0.191, 0.332] (x2.5: 0.400 and 0.267; x3: 0.333 and 0.222); on mountains with a river a veteran
  0.200 [0.169, 0.235] (x3.5: 0.190; x4.5: 0.148); over the 131 fights on hills, mountains and forest with a river
  the sum fits better than the product by a log-likelihood of 15. Jungle is x1.5 as forest and swamp (Horsemen against a Phalanx
  0.318 [0.279, 0.360], the draw 0.312). HELP.TXT gives the terrain's part: "New Defense = Unit Defense x Terrain
  Defense x 50%".
- **Pikemen are x1.5 only against a mounted unit of 1 hit point** (two moves, firepower 1): Knights 0.619 [0.578,
  0.658] (x1.5: 0.625, none 0.75), a Chariot 0.476 [0.439, 0.513] (0.469), an Elephant 0.620 [0.579, 0.659] (0.625);
  against Dragoons (2 hit points) nothing: 0.784 [0.744, 0.819] (none 0.8, x1.5 0.7).
- **Ships against land units fight at firepower 1 both** (MISC.TXT's shore bombardment), read from the damage to a
  Mech. Inf. that lived; nothing else changes: a Battleship against Mech. Inf. dug in on hills 0.342 [0.302, 0.385]
  (the draw 0.330), a Cruiser 0.160 [0.133, 0.190] (0.163).
- **A ship in a city attacked by a land or air unit** (MISC.TXT's "Pearl Harbor"): the attacker's firepower is
  doubled and the ship's is 1, read from the damage (a Bomber against a Battleship and a Fighter against a Cruiser
  in port: 4 against 1; a Legion strikes with 2); its defence is not changed. A ship attacking a ship in port
  fights as at sea (Destroyer against a Cruiser 0.194 [0.163, 0.228], the draw 0.215).
- **Air units**: a Helicopter attacked by a Fighter defends at half its defence and strikes with firepower 1 (MISC.TXT:
  the fighter's attack "vastly increased"): veteran 0.703 [0.661, 0.741] (the draw 0.72), at half health 0.810
  [0.753, 0.857] (0.8125). **A Fighter in a city defends x4 against a bomber** (Bomber against three Fighters in a
  city 0.493 [0.440, 0.545]; x4 0.469, none 0.875); against a Legion it is a plain defence of 3 (0.620, 0.609).
  **A fortress gives nothing against air** while dug in still counts (Bomber against Musketeers dug in on a fortress
  0.796 [0.757, 0.831]; dug in only 0.8125, the fortress x2 at most 0.75).
- **City defences** (bought in the city's window, or their bits written into a save: both act alike): a Coastal
  Fortress doubles the defence against ships (a Frigate against undug Musketeers in Edo 0.300 [0.269, 0.332], x2
  0.333; in Hamburg without one 0.602 [0.553, 0.648], none 0.609), on top of dug in (the Musketeers dug in 0.227
  [0.193, 0.264]; stacked 0.222, in its place 0.333; Hamburg 0.436, 0.431), and does nothing against Marines landing from a
  Transport (0.825 against 0.800); a SAM Missile Battery doubles it against aircraft on top of dug in (Bomber against
  Mech. Inf. dug in 0.340 [0.310, 0.372]; x2 with dug in 0.330, in its place 0.5, none 0.620; Fighter 0.119 [0.099,
  0.143], 0.108); an SDI Defense doubles it against missiles (a Cruise Missile against Mech. Inf. dug in on a river
  0.297 [0.253, 0.344]; x2 0.333, none 0.622), nothing against aircraft (a Fighter 0.076 [0.056, 0.101], none 0.096),
  and stops a Nuclear Missile outright ("S.D.I. Defense in Osaka thwarts nuclear attack!": the missile gone, the
  city and its units untouched; the same missile against a city without one killed its eight units and halved it).
  A SAM and an SDI together are x4 against a Cruise Missile (Osaka: 0.138 [0.099, 0.188] and 0.184 [0.129, 0.254] in two
  bases, x4 0.167, x2 0.333).
  **In `civ2.exe` as shipped, the city in the first record of the cities' table (index 0) gets none of the three
  multipliers** - one city in the whole game, whoever owns it: in senior.sav Kyoto, the game's first city. A Frigate against undug Musketeers
  behind Kyoto's Coastal Fortress 0.598 [0.563, 0.632]; Cruise Missiles won 17 of 17 against eight Mech. Inf. dug
  in behind its SAM and SDI. It is the index, not the city: with the records of Kyoto and Edo swapped in the save
  (both with a Coastal Fortress, nothing else changed), Kyoto in record 22 gives 0.349 [0.328, 0.371] (63 fights;
  x2 0.333) and Edo in record 0 0.589 [0.566, 0.611] (55; none 0.609, Hamburg without one 0.601). With Kyoto
  taken at size 1 (so destroyed), the next city founded took record 0: behind a bought Coastal Fortress there
  0.616 [0.591, 0.640] (48 fights; none 0.609), in the same run in records 27 and 18 0.336 [0.314, 0.358] and
  0.305 [0.283, 0.327] (59 and 58). Osaka's SAM and SDI moved into record 0 the same way: Cruise Missiles won 40
  of 48 against Mech. Inf. dug in on a river, 0.365 [0.286, 0.452] (none 0.331; in record 11 0.138, 0 of 20), a
  Bomber 0.493 (in record 11 0.237). The cause is in the unit's defence (`0x580341`): it reads the defending
  city's index from `0x6ACB08` (-1: no city) and skips the Coastal Fortress branch (`0x580756`) and the SAM/SDI
  branch (`0x5807F7`) with `jle`, where every other test of that index in the combat code is `jl`. The rest of
  record 0 acts: City Walls (537 fights), the Great Wall as walls (0.104 [0.094, 0.116], 281 fights), healing with Barracks,
  a Port Facility and an Airport (a whole unit healed in one turn, as in any city), and an SDI's stop of a Nuclear
  Missile ("thwarts nuclear attack!", the city and its units untouched). Players have reported it for the
  Coastal Fortress and SAM: ["I found a new bug"](https://apolyton.net/forum/miscellaneous/archives/civ2-general-help-archive/1819-i-found-a-new-bug)
  on Apolyton (the first city of the Find City list; the city deleted, the next one took it over),
  ["Coastal Fortress doesn't work"](https://forums.civfanatics.com/threads/coastal-fortress-doesnt-work.6689) and
  ["Coastal Fortress patch?"](https://forums.civfanatics.com/threads/coastal-fortress-patch.119608) on CivFanatics. **The project's DLL fixes it** (`city0fix`, [the exe file](#the-exe-file)): with the fix, the city
  founded into record 0 above gives 0.304 [0.273, 0.337] behind its Coastal Fortress (28 fights; x2 0.333; the same
  build with `city0fix=off` 0.604), and Osaka's SAM and SDI in record 0 hold off Cruise Missiles again (0 of 16 won,
  0.227 [0.175, 0.289]) and a Bomber (0.154).
- **An AEGIS Cruiser defends x3 against aircraft and x5 against missiles**: a Bomber 0.260 [0.210, 0.316] (x3 0.25),
  a veteran against a Fighter 0.024 [0.007, 0.085] (x3 0.056, x2 0.083), a Cruise Missile 0.203 [0.125, 0.312] (x5
  0.225, x3 0.375).
- **Partisans attack x8 a unit of attack 0** (MISC.TXT: "vastly increased" against non-combat units): against
  Settlers, a Caravan, an Explorer 0.978-0.989 (x8 0.984, none 0.859); a Legion against a Caravan 0.833 [0.752,
  0.892].
- **The stack dies with its defender in the open, aircraft and a carrier's fighters too**, but not in a city, a
  fortress or on an airbase (Legion against three Phalanx on an airbase: 18 wins, one unit killed each; a Bomber and
  two Musketeers attacked by a Fighter: all three gone, 21 of 21; a Carrier with two Fighters attacked by a
  Battleship or a Bomber: the Carrier defends and all three go, 17 of 17).
- **Barbarians**: their attack is scaled by the level, x0.25 Chieftain, x0.5 Warlord, x0.75 Prince, x1 King, x1.25
  Emperor, x1.5 Deity (barbarian Legions against our Musketeers in the open, read through the turn's change, 36-60
  fights a level: 0.126, 0.322, 0.469, 0.619, 0.688, 0.736 against the draw's 0.146, 0.312, 0.479, 0.609, 0.688,
  0.740); barbarian Archers defend at 1 (Horsemen 0.746 [0.696, 0.791]; D1 0.719, D2 0.469; our own Archers 0.450),
  other barbarian units at their own defence.
- **The Great Wall works as City Walls in its owner's cities** (Horsemen against a veteran Phalanx dug in, in a city
  without walls whose people own it: 0.104 [0.094, 0.116] over 281 fights; walls 0.104, none 0.208) and **doubles
  its owner's attack against barbarians** (Horsemen against a barbarian Phalanx 0.750 [0.678, 0.811], x2 0.75;
  without the wonder 0.473); not against ships (a Frigate against a Phalanx dug in, 0.446 [0.403, 0.489], no
  walls 0.431). **Sun Tzu's War Academy promotes every winning land unit** (48 of 48; without it 271 of
  578).
- **Healing at the turn's change**, a share of the unit's whole hit points (Mech. Inf., Destroyers, Fighters hurt
  and left still): land units 10 % in the open, 20 % in a fortress or beside a city, 30 % beside a city with
  Barracks, 40 % in a city, all in a city with Barracks; ships 10 % at sea, 20 % in a city, all with a Port Facility;
  aircraft 20 % in a city, all with an Airport.
- **A defender killed in a city costs the city a size point**: Kyoto at size 2 with eight Mech. Inf. was gone after
  the second of them died (to a Cruise Missile or a Bomber), its other six units with it (three times alike).
- A land unit ordered onto a ship at sea does not fight: nothing happens.

## The city screen

- The window is known by its buttons (Exit, Change, Buy) or by its title line, "City of Pompeii, A.D. 1878,
  Population ... (Treasury: ... Gold)": just opened, it is as large as the map and its buttons are not labelled yet.
  An agent's investigation opens the same window for a foreign city, its citizens row with it: the happy and unhappy
  faces are the city record's counts at +0x52 / +0x53, which the bot server hands out for a foreign city only while
  the window shows it (its record's number at +0x54 then reads 2).
- A city that chooses its builds itself shows **Auto Off** where the build button reads Change. It is the same
  button: it opens the build list, and choosing from it hands the city back to the player (the button reads Change
  again). `CityScreen.builds_on_its_own` says so, and "Change" presses it under either name.
- The click areas come from the game's own hit table `TCitySprites` (see above), not from fixed coordinates.
- **A click on a free city tile with no idle citizen triggers the game's auto-arrange.**
- **A foreign unit on a city's tile, and a worked tile under one.** A land tile cannot be taken by a citizen when
  the unit the map draws on it (a stack's top unit) can attack and belongs to a people we are not allied with - at
  peace, in a cease-fire, at contact or at war. An ally's units bar nothing, military or not; Diplomats, Settlers or
  an Explorer, alone or stacked, leave the tile to the city, worked or free; and so does a ship on the ocean
  (b081-auto-t350, measured in the city's own game: Riflemen alone or on top of a mixed stack bar at peace and at
  contact and not when allied, a stack of four Diplomats bars at no treaty level). Air units have not been measured;
  one that can attack is taken to bar like a land unit. Cancelling an alliance moves no unit out, whatever
  `CANCELALLIANCE0` says: the former ally's units stay where they stand and from then on bar. When such a unit steps
  onto a worked tile, the game moves the worker to another tile of its own choosing at once - but only in the game
  that makes the move. In a network game each human seat's game is its own process: another seat's unit reaches
  ours as a unit position, and our city keeps its worker on the tile, under the unit. The host's game makes the AIs'
  moves, so there only the other human seats leave such workers; in every other seat the AIs' units do too. The
  worker can be released, but the game will not let a citizen back onto the tile while the unit stands there
  (b089-auto-t395, four seats: a Cannon of seat 1 moved onto Buhen's worked tile, and in seat 4's game the tile
  stayed worked; released, it "cannot be worked"). The player sees both: the map draws the unit on the tile, and the
  city window shows the tile worked. Such a worker yields nothing for long: the city's own game moves it off at the
  start of its turn (with the production following the new tile), and opening the city window during its own turn
  moves it at once. A window opened while another seat moves leaves it. `CityDetail.stale_tiles` names such tiles;
  a trial (`evaluate`, `attempt`) does not release them, and an undo that meets one leaves its citizen an
  entertainer (`Outcome.evicted`).
- **A famine takes a specialist, not a worked tile.** A starving city's food box runs below zero first (the window
  shows the negative store, `FOODSHORTAGE` warns), and at the next turn's change `FAMINE1` shrinks it by one: an
  entertainer goes and the tiles worked stay as they were (senate.sav: three cities of six, one tile worked and five
  entertainers each, starved to the famine). A city supporting Settlers loses the unit first (`FAMINE0`).
  Entertainers that starve a city are not put back on the land by the game.
- **Under size 5 a click makes no taxman or scientist, but the game keeps those it had.** A city that shrank below
  5 keeps its taxmen and scientists (the famine takes the last specialist). A tile clicked takes the last specialist
  onto the land, and a release puts an entertainer at the end. A click on an entertainer there changes nothing, so a
  taxman taken onto the land cannot be made again (a city of size 4 with two taxmen and two entertainers, three
  tiles worked and released: one taxman and three entertainers). `city.role_holds` lets an entertainer stand for it
  there.
- **A calming work bought in disorder stands before the mood is reckoned.** On the turn after a city's riot (its
  disorder bit `0x01` of the city's attributes set, `CIVILDISORDER` told) the game takes a purchase as on any
  other turn - no `COMPLETE2` - and at the next turn's change it builds the work first (`CityBuilt`) and then
  reckons the mood with it: "Order restored" the same change, no second turn of disorder, so a democracy does not
  fall (senate.sav at 0 % luxuries, Valencia size 5 with one unhappy: a Temple bought for 54 gold on the riot's
  turn; api_test `t_disorder_bought`). This is the tutorial's advice (TUTORIAL.TXT `@DISORDER2`: "you may need to
  Buy the building ... since no production takes place during civil disorder").
- **A unit is not bought in a city that began the turn in disorder.** With the disorder bit set at the turn's
  change (`CIVILDISORDER` told), the Buy dialog of a unit is `COMPLETE2` ("Cost to complete ... CIVIL DISORDER.",
  no buy option) for the whole turn, even after entertainers end the disorder in the window: the bit stays set until
  the next turn's change. A Temple is bought on the same turn, calmed or not. A riot begun during the turn (a unit
  taken out under martial law, the luxury rate lowered) leaves the bit clear, and a unit and a Temple are both bought
  (senior.sav at King, Madrid under Monarchy and Democracy, 32 runs, deterministic). Under Communism the rule is the
  same (a unit refused 8/8, a Temple bought 8/8). Only units are refused: City Walls and a wonder (Lighthouse) are
  bought in such a city (8/8 each). Under Fundamentalism a city never falls into disorder (sizes 8 and 12 tried), so
  the bit is never set there.
- **Units present:** 18 icons, in two offset, overlapping layers (5+5 and 4+4); a click in the middle of the area hits
  the right icon. **Supported units:** 8 icons. Units beyond that cannot be reached from the city screen.
- **Agents and caravans cost no upkeep.** Under each supported unit the window draws the shields it costs (and the
  unhappy faces it makes); a Spy and a Caravan have none, under a democracy too, where the PEDIA's "each unit costs
  one shield" holds for every other unit (senate.sav: Toledo's eight units, the Spy alone without a shield, Support 4
  with a shortage of 3; Cordoba's Phalanx, Settlers and Caravan, Support 2). RULES.TXT's role 6 (Diplomat, Spy) and 7
  (Caravan, Freight).
- A click on a present unit → `UNITOPTIONS`; "Activate Unit and Close City Screen." exists only if the unit has moves
  left and is not already the active one. A click on a supported unit → `CHILDCLICK` ("Order unit to return home." gives
  the order `goto`).
- **City Improvements** shows nine rows with a scrollbar (`SB_THUMBPOSITION`). A click on a row → `HOCKTHIS`
  ("Sell it." / "Never mind."); the palace gives `CANTHOCKTHIS`; after a sale nothing more can be sold in the city
  that turn.
- The button Rename → `RENAMECITY` (text field). The views switch the right-hand panel: Info writes text (below), while
  Happy, Map and View draw without text.
- **The Happy panel ("Happiness Analysis")** draws one row of faces per step of the reckoning that changes something,
  with an icon on the right for the cause: a goblet for the luxuries, the building for the city's improvements, a unit
  for the martial law. Steps that change nothing get no row - they are the previous row again. The game works a city
  out in one scratch structure, `TCityGlobals` at `0x6A6528` (size `0x140`), whose three arrays of five bytes are the
  rows: unhappy at `+0xC8`, happy at `+0xF8`, angry at `+0x100`, in the order base, luxuries, improvements, martial
  law, wonders; the last entry is the state the Citizens row shows. The structure is scratch and also holds foreign
  cities, so the shim captures it at the source (`cityglobals.c` hooks `CalcCityGlobals`, `0x00402603`) and keeps only
  cities of ours.
- The Info panel writes "Supplies: Coal, Salt, (Cloth)", "Demands: ..." and one line per trade route
  ("Kyoto Cloth: +2"). Parentheses = the commodity is not available. With another panel in front the lines are not shown.
- Supply and Demand is a button in the trade advisor's window → `SUPPLYSEARCH` → `SUPPLYSHOW`; after OK the game asks about
  the next commodity. A city whose supply is in parentheses is not in the list.

- **Terrain is not repainted where nobody looks.** A tile transformed out of sight keeps the look it had when the
  player last saw it, and the game has nowhere to store that - the per-civilization layer (`TMapCivData`) is one
  byte a tile and every bit of it is the improvements - so it simply never repaints an unwatched tile. The shim
  keeps the memory for `READ` (`viewfilter.c`), which is why the API's terrain is what was last seen rather than
  what is there now.
- **An attack the game asks about first** (`ANNOYPEACE` and the rest: a treaty to break) has not happened when the
  move returns - the question can cost the unit a move on its own, which otherwise reads as a fight. Answering
  "Break treaty." carries the attack out **at once**, so the outcome is in the world rather than in the move's own
  report. A **nuclear strike** is an ordinary move onto the target, needing nothing of its own: the missile is
  spent, and a city loses half its citizens. A missile is refused a city with no defenders - it has nothing there
  to attack.
- **An air unit's fuel** is what the status panel writes in brackets: "Moves: 12 (24)" is twelve moves this turn
  and twenty-four of movement before it must be in a city or on a carrier.
- **Diplomats and spies** act by walking into the target. A city gives `SPYMENU` with the missions that apply
  (`SPYOPTIONS` lists all seven; a diplomat is offered four, and a **capital is never offered Incite a Revolt**); a
  lone unit gives a spy `SABOTAGEOPTIONS` (bribe, sabotage) and a diplomat its price at once. A hostile mission is confirmed with `INCIDENT`, and the
  price of a revolt or a defection is named first (`DISSIDENTS`, `DESERT`, with the gold in `%NUMBER0`). The
  reports are `STEAL`/`NOSTEAL`, `SABOTAGEONE`/`SABOTAGETWO`/`SABOTAGENO`, `BOND`/`BOND007`/`BONDGLORY`/`NAILED`
  for the agent's own fate, `CURSES` for a theft foiled, and `INCIDENTWAR`/`PRETEXT` when the act is a cause for war. **Investigate City opens
  the foreign city's own window** - improvements, rates, supplies and demands - and closing it ends the mission.
  **What a mission costs the agent** (measured in the dev game, 18 tries each): Establish Embassy and Investigate
  City spend a Diplomat every time; a Spy is kept and loses one move. **Declining a revolt's price never spends the
  agent** (47 of 47, a Diplomat or a Spy, at war and at peace): no move is spent and it may ask again the same turn.
  At war `DISSIDENTS` offers "Never mind." and "Incite revolt."; at peace it adds the incident and "Subvert city"
  (twice the gold, no incident); a price beyond the treasury gets OK alone, and the agent is kept as well. A capital's
  `SPYMENU` has no "Incite a Revolt": the agent backs out with Cancel and is kept (28 tries); a Democracy's city
  offers it, answers `NOREVOLT`, and keeps the agent (24 tries).
  **What a mission under a treaty brings** (measured in the dev game against AI peoples at peace; a cease-fire
  behaves the same): a revolt incited with the incident is war at once (16 of 16), as is a Spy captured after a
  sabotage (8 of 8); a Spy that escapes brings no war within six turns and no souring beyond the control's (8 of 8);
  "Subvert city" brings no incident and no war at once (8 of 8) - war came later in 4 of 8, every one a people
  already drifting toward war, whose own controls went to war in 1 of 4.
- **Counter-espionage: an agent inside foils thefts, and only thefts.** A Diplomat or a Spy of the city's owner
  standing in the city can foil a foreign agent's Steal Technology: the thief is told `CURSES` ("Espionage attempt
  foiled by enemy Spy!", naming the kind that foiled it) and the owner `FOILEDAGAIN` ("Our Spy has foiled a ...
  espionage attempt!"). Measured in the dev game, one mission a load of the same save against a city of an AI people:
  with a Diplomat inside 15 of 90 thefts were foiled (17 %; by a Diplomat thief 7 of 45, by a Spy 8 of 45), with a
  Spy inside 36 of 95 (38 %; 19 of 45 and 17 of 50) - the manual's one in five and two in five, whichever kind the
  thief is; with no agent inside 0 of 12. **Industrial Sabotage and Incite a Revolt are never foiled**: 0 of 30
  each with a Diplomat inside and 0 of 30 each with a Spy inside (0 of 24 with none). A foiled thief **is not
  lost**: it stays on its tile beside the city with its move spent, the advance is not taken, and it may try again
  the next turn. A veteran Spy inside was not measured.
- **The price of a revolt** (`DISSIDENTS`' `%NUMBER0`) is, to the gold: the owner's treasury + 1000, divided (integer
  division) by d + 3, times the city's size. d is the distance from the owner's capital (the city with the Palace) to
  the tile the **inciting agent stands on**, not to the city; a diagonal step counts one and a half (with dx wrapped
  and dy in the game's coordinates, u = (dx + dy) / 2, v = |dx - dy| / 2, d = max(u, v) + min(u, v) // 2). A
  Courthouse halves d (rounded down); civil disorder halves the price; a Spy is asked a sixth less than a Diplomat
  (P - P // 6). War or peace, the units in the city and its other buildings change nothing. The treasury is read when
  the price is named, so a city's price moves with its owner's gold, and one tile beside the city can cost about a
  tenth more than another. Measured in the dev game: 264 prices over six cities of two AI peoples, at treasuries of 0
  to 3000, sizes 1 to 12, with and without a Courthouse and civil disorder, at war and at peace, the Palace moved to
  each city in turn - none off the formula. Government, celebration and veteran agents were not varied.
- **Industrial Sabotage at a chosen building, and what the disorder it leaves does to a revolt's price.** A Spy
  offered "Select Primary Target" may name any of Temple, Marketplace, Colosseum, Cathedral or Courthouse. Measured
  in the dev game (Spanish Spies against six cities of two AI peoples, each holding all five): a targeted try
  succeeded 90 of 134 times (0.67) for a Spy that was not a veteran and 123 of 146 (0.84) for a veteran, about the
  same for each building - well above the 0.37 / 0.71 against City Walls. Every failure was `NAILED`; a targeted Spy
  never hit another building. After a success the Spy is captured 66 of 90 times (not veteran) and 59 of 123
  (veteran); one that escapes is sent home to recuperate. Random sabotage (157 tries) was never caught and destroyed
  a building 59 times, else the production. **A mood building lost brings disorder only at the owner's reckoning:**
  the price named on the turn of the sabotage is the calm one; after the owner's turn the cities of size 5-7 rioted
  (their price exactly halved) and one of size 4 stayed calm, and the AI owner raised its luxuries and restored
  order within one or two of its turns - the halved price stands for our next turn. **A Courthouse destroyed**
  lowers the price by a third or more (-33 % to -42 % over six cities: d is no longer halved). **A Democracy's
  cities cannot be incited** (`NOREVOLT`, "Civ Rules: Democracy ...", at war and at peace, no price named); the
  Mongols' Democracy fell after two turns in a row of disorder in three of their cities and was a Monarchy by our
  next turn (no Anarchy seen from outside, no notice to us), every city of theirs then incitable on the formula.
  **The collapse binds human seats only.** A Democracy played by a human (or a bot, which is a human seat to the
  game) collapses (`REVOLT`, "Government collapses!") as soon as any one of its cities is in disorder for the second
  turn in a row; one, two and three rioting cities brought it down on the same turn, at King and at Deity alike (6 of
  6 sites), and the seat then stands in Anarchy for about five turns before it is asked for a new government
  (`PICKGOVT`). A city's disorder flag holds the previous turn's state. **A Democracy played by the AI is exempt:** the
  same city stripped of its Temple, Marketplace and Colosseum rioted two and more turns running under the AI and the
  government stood (0 of 6 sites; up to four of thirty cities rioting at once in a wider count, none fell). **The AI
  never passes through Anarchy:** when it leaves a Democracy it goes straight to the next government (18 changes, to
  Monarchy, Republic and Fundamentalism; the Mongols above were a Monarchy by our next turn). Not measured: a veteran agent inside
  against sabotage. **A defending agent changes nothing, nor do City Walls measurably** (a second count at King, about
  30 tries a cell, Spies not veteran): a sabotage succeeded 0.77 of tries in an open city with no agent inside, 0.73
  with a Spy inside and 0.80 with a Diplomat; behind City Walls 0.63, 0.69 and 0.73 (0.68 against 0.77 pooled, within
  the count's noise); the Spy was captured about 0.8 of the time; the revolt's price was named the same with a
  defender inside (360 of 360). **What is wrecked stays wrecked while the city is quiet:** the AI owner rebuilt or
  bought back no City Walls (0 of 15) and no Temple (0 of 15) over the 4-9 turns watched, at Prince, King and Deity;
  a city that rioted had its Temple back within one or two turns (10 of 11).
- **A non-combat unit is expelled between turns, in the other people's land.** A Diplomat, Spy or Explorer standing
  in the territory of a people at cease-fire or peace - "nearer to one of your cities than to one of its own"
  (`NOEXPEL`) - may be walked onto by one of their units: a human player is asked `EXPEL`
  (Expel / Attack / Never mind), and an AI expels. The unit's owner reads `UPMINE` ("The Mongols have expelled our
  Diplomat ... has been returned to Rome."): the unit is **put in its owner's capital**, not its home city (163 of 163
  expulsions in bulk matches, the agents built all over the realm), unharmed, its walk lost, and no war follows.
  **It comes in the other people's turn, never on our own step**: 160 of 160 `UPMINE` notices (five
  matches, Diplomats exploring) came after our End of Turn - passing beside their cities and units costs nothing,
  where the unit stands when our turn ends is what counts. How often: a census of the saves (every 25th turn) found
  30 of our agents in such land after a night that kept them - 5 beside a city of theirs, 9 beside a unit, 15 more
  within three times a unit's moves of one (a road's reach), 1 beyond - against 127 expelled in the same spans:
  about one night in six (0.17) in their land ended with the agent sent home, and a night beside a city or a unit of
  theirs was no certainty (14 such kept).
- **A unit is bribed only where it stands alone.** A Diplomat walking into a lone foreign unit in the open is named
  its price at once (`DESERT2`, "Japanese Phalanx will desert for 126 gold.", with no menu before it; a Spy gets
  `SABOTAGEOPTIONS` first). Into a tile with two units - a Phalanx on Settlers, or a Phalanx with a Diplomat of its
  own people - the step is refused without a word: no offer, no dialog, the agent stays where it was. Any second
  unit takes the bribe off the table, an agent as well as another.
- **What a city's defence shows of itself.** **City Walls are drawn** around a walled city, so the map shows them
  to anyone looking (walls that come from the Great Wall are drawn too, but are not in the city's own improvement
  bitmask - the wonder is public in Wonders of the World, which is where that would have to come from). **The walls
  and the era are read live, also on a fogged tile.** The city sprite (`0x56D289`, thunk `0x402A45`) takes only
  the size from what the viewer last saw (the city's byte `+0x0D` + viewer); the walls (improvement 8, or the
  owner's Great Wall), the palace and the style are read from the game's state on every redraw, and a scroll
  repaints the whole map: walls that go up behind the fog, and an owner's new era, show on the next repaint (seen:
  a fogged Mongol city given walls drew them after a scroll; the Mongols given Industrialization had every fogged
  city of theirs redrawn industrial). **The era is the owner's:** modern where it holds Automobile (advance 5) and
  Electronics (24), else industrial where it holds Industrialization (37) (`0x56D410`-`0x56D459`), else the
  culture's ancient style (the leader's style column of RULES.TXT @LEADERS). Every city of a people shows it, so
  whoever sees one learns those advances. A civilization's advances are a bitmap at `+0x58` of its record (bit
  `a & 7` of byte `a >> 3`; `0x4BD9F0` asks it, and answers no for civilization 0, the barbarians). The bot server
  hands out walls for every known city and, of a foreign civilization one of whose cities is drawn for us, just the
  bits that choose its era (`KnownCity.drawn_era`). **Civil disorder is drawn too:** a rioting city's size box is
  replaced by a raised fist (`0x56D760`: bit `0x01` of the city's attributes at `+0x04`), read live on every redraw
  like the walls - seen on a fogged Mongol city with nothing of ours near, foreign cities as our own. The bot server
  hands out that bit and no other attribute (`KnownCity.in_disorder`). Walls, and
  coastal and air defences, are also **announced in a dialog** when an attack meets them. **Barracks are neither
  drawn nor announced**: only a diplomat or a spy investigating the city gives the full list of its buildings, and
  its happiness with it.
- **A manned foreign city casts a zone of control.** The units inside are not drawn, but the map draws a small flag
  beside a city that holds any (bit `0x01`, "a unit here", of the city's tile in our own layer of last seen
  improvements, `0x6365C0` + 4 x civ); every step from one tile beside it to another is refused **without a word**,
  at peace as at war (GAME.TXT @ZOC: a "rival" is any power not allied with us). An empty city casts none.
  The function that asks whether a tile lies in a zone (`0x5B4C63`; `0x5B4D8C` answers no for a city's tile) looks at the eight
  tiles beside it for a unit of a people not allied with us, of whatever kind - a plane over land too - on a tile that is land as
  this one is: no zone lies across a coast. The move (`0x590ACF`) is refused when both tiles lie in one, the unit
  is a land unit without "ignores zones of control", it does not stand on water (a landing is free) and no unit stands on
  the tile it enters. Roads and railroads are not asked about. The
  game's Go To routes round such zones where it can and is refused ("no path") where every way crosses one.
- **The end of the game.** At the last year the game announces a retirement (`DORETIRE`, "Retirement Announced! ...
  dynasty ends after glorious 6000 year reign!"), shows the score and the hall of fame as screens it builds in code
  (section `?`), and then drops to `MAINMENU` with the game unloaded - turn 0, no cities. A bot that goes on
  answering from there sets up somebody else's next game: the main menu is the signal to stop.
- **Disband asks first.** `DISBAND` ("Really disband Cannon?") is a Yes/No question with **No** preselected, so a
  caller that answers with the default keeps the unit and is asked again the next time it tries. The units domain
  answers Yes when it gives the order (`UnitPlan.order("Disband")`).
- **A unit disbanded inside a city of ours gives half its cost to the build.** "Half of the unit's production cost
  in Shields is added to the production of whatever unit, Improvement, or Wonder is currently under production in
  the city" (Civilopedia, Describe.txt `@@Disband`; the 1.3 readme fixed disbanding the same unit twice in a network
  game). The player sees it in the city window's production box. Outside a city the shields are lost. A unit kept
  inside a city costs its home city a shield where the government asks one (Describe.txt `@@Shields`) and makes
  nobody unhappy: under a republic or a democracy only units outside a friendly city (or a fortress within three
  squares of one) do, and under despotism, monarchy and communism up to three units in a city keep order by
  martial law (GOVERN.PDE) - so a guard broken up there may cost content citizens instead.
- **Unit support and discontent, as the city window shows them** (measured in `senior.sav` with the Cheat menu's
  Force Government, Create Unit - which homes the unit in the nearest city - and Edit City → Change Size; the
  Support row of the City Resources box and the Happy panel's unit row; `tools/fixture.py afield`, api_test
  `t_units_afield`). Where the rules files disagree, the city window decides:
    - *Despotism and anarchy* keep as many units free as the city has citizens: a city of 2 pays 1, 2, 3 shields for
      3, 4, 5 units, a city of 3 pays 1 and 2 for 4 and 5, a city of 4 pays 1 for 5 ("each unit above the city size
      costs one shield", PEDIA.TXT); RULES.TXT gives no figure. Monarchy keeps three free (a city of 6 with three
      units pays nothing).
    - *A republic's first unit in the field makes no one unhappy*: Toledo (size 4) with one, two, three Legions out
      beside it had 0, 1, 2 citizens made unhappy by the unit row ("each military unit after the first", PEDIA.TXT).
      A democracy has no such free unit: one Legion out made two content citizens unhappy, two Legions four steps
      (a happy citizen content and three content unhappy), and three no more than two did - the row stops there.
    - *Settlers eat two food from Communism on*: a city of 6 with one Settlers eats 13 under monarchy and despotism,
      14 under Communism, Fundamentalism and democracy (RULES.TXT @COSMIC "Settlers eat (govt >= Communism)" 2; the
      PEDIA's one for Communism is not what the game does).
- **What a box holds beyond the cost is lost, whatever was built.** The turn after a unit, an improvement or a wonder comes
  out the box is empty, not at the rest (3,800 boxes of match logs with shields over). A
  build bought fills the box to its cost, so all the city's shields of that turn are lost.
- **A change of build across kinds loses half the box; the spaceship parts count with the wonders.** The game warns
  first (`PRODCHANGE`) and keeps half the shields where a unit, an improvement and a wonder are changed for one
  another. The parts count apart from the improvements: in the build records of b695, b701, b709 and b716 an
  improvement changed for a part (51 of 52 with shields in the box) or a part for an improvement (47 of 47) lost half,
  a part for another part (7 of 7) nothing - and a wonder for a part or a part for a wonder nothing (83 of 83 in
  b5xx-b8xx, boxes up to 922 shields: SETI Program, Hoover Dam, Adam Smith's Trading Co. and others into modules
  and components). A wonder's box is so a store a yard can fill before a part's advance is known.
- **A wonder whose effect has ended can still be ordered, finished and counted.** Once any people knows the advance that ends
  a wonder nobody has built, the build list writes a star before its name ("*King Richard's Crusade |(259 Turns)", the
  test `0x453DA0`); what a people may build asks only for the wonder's own advance and that nobody has it (`0x4C02D8`),
  and so does a full box (`0x4ED7B6`). Seen in the game: a change between it and another wonder costs nothing either way,
  "Tarentum completes King Richard's Crusade." comes as for any other, and the civilization score counts its 20 points.

## The Demographics

The World menu's Demographics (F11) is drawn by `0x433434`, which works every figure out afresh when the window
opens: one pass over the map's tiles, then every city recomputed (`0x4EB4ED`, the same routine that fills the city
globals at `0x6A6528` for the city window) and summed per civilization, then one figure per row. The sums below are
over the civilization's cities; **N = 1 + the sum of their sizes** (citizens, plus one so that a people without cities
divides by one). Division is integer division, as the game does it. Measured against the shown page in history.sav,
senior.sav, frontier.sav, nuclear.sav, spaceship.sav, modern.sav and endgame.sav: every figure and every rank.

| Measure | The figure | Unit as shown |
|---|---|---|
| Approval Rating | 50 × Σ(size + happy − unhappy) / N, happy and unhappy as the city globals count them (+0x28, +0x80): a content citizen counts half, a happy one whole, an unhappy one nothing | % |
| Population | Σ max(1, size × (size + 1) / 2) over the cities, clamped to 1-32,000 (`0x43CCE5`, a city's own `0x43CC7E`) | × 10,000 people |
| GNP | Σ(tax + 2 × luxury), the city window's figures after marketplaces and banks - **science is not in it** | million $ |
| Mfg. Goods | Σ shields, the city window's support + production | Mtons |
| Land Area | tiles of the whole map, ocean too, whose last visitor (tile byte 5 >> 4) is the civilization - not the cities' radii | × 1,000 sq. miles |
| Literacy | (4 × N + 2 × L) / N, where L = Σ size of the cities with a Library + Σ size of those with a University; doubled for each of Alphabet, Writing, Literacy and University known; clamped 0-100. Without libraries 4 % → 64 % with the four advances | % |
| Disease | 50 × N / (N + G), where G = Σ size × (Granary or the Pyramids, + Aqueduct, + Sewer System); halved with Medicine, halved again with Cure for Cancer | % |
| Pollution | 10 × Σ over the cities of max(0, shields / the city's pollution divisor − 20 + size × its pollution from advances / 4) - the city globals' +0xD0 and +0x9C | tons (the page writes the sum and a "0") |
| Life Expectancy | 1800 / (Disease + 20) − 10 × pollution / N, clamped 20-99 | years |
| Family Size | (40 × Σ(food − 2 × size) / N + 20) / 10: two children plus four for each unit of food surplus per citizen | children |
| Military Service | 10 × the civilization's military units / N; a military unit is one whose role is 0-4 (attack, defence, naval, air, sea transport), counted in `TCiv` +0x66 as units are made, lost or change hands | years |
| Annual Income | advances × GNP / N (`TCiv` +0x10); when GNP ≥ 30,000 / (advances + 1), (GNP / N) × advances instead, against overflow | $ per capita |
| Productivity | 10 × Σ(food + shields + trade before corruption) / N, the city window's figures (food produced, support + production, trade + corruption) | (no unit) |

**The rank** (`0x4331D1`): 1 + the number of other living civilizations (`0x655B0A`'s bits 1-7, barbarians left out)
whose figure is strictly greater - for Disease and Pollution, smaller. Ties share a place. **Every** living
civilization takes part, met or not, so a rank can fall when a people we have never seen grows. The best other
people's name and figure ("Romans: 40%") are added only with an embassy with them, or with Marco Polo's Embassy or
the United Nations in effect for the viewer or the leader.

What the measures say about a civilization:

- **About size and output, comparable between peoples:** Population (it grows with the square of a city's size, so
  big cities count for far more than many small ones), Mfg. Goods (all shields, absolute).
- **Per citizen:** Approval, Family Size, Military Service, Annual Income and Productivity are divided by N. A
  people with many small, well-fed, fully worked cities scores higher than one with as much output in fewer,
  bigger cities; a growing empire's figures fall while its new citizens settle in.
- **Not what the name says:** GNP leaves science out and counts luxuries twice, so a high science rate lowers it;
  Land Area counts where units have been, not what the cities hold; Literacy is mostly four early advances, then
  libraries and universities; Disease and Life Expectancy are granaries, aqueducts, sewers and Medicine; Military
  Service is units per citizen, and the most units ranks first.

## Diplomacy and negotiation

- **The attitude's memory value is not what the screen shows** (raw 0 is shown as "Enthusiastic", 13 as "Cordial"). The attitude
  is read from the foreign minister's list. The AI's attitude towards a player is subject to MGE's attitude bug
  unless the DLL's fix is on (see [The exe file](#the-exe-file)).
- A spy's menu at a city reads "Investigate City (Free)" where a diplomat's reads "Investigate City": the same
  mission, worded for who is carrying it.
- The first theft from a city asks `STEALSPECIFIC` ("a specific civilization advance?"); saying yes opens `TAKECIV`
  with what that city can give. A later theft from the same city is `STEALHARD` instead and goes for whatever it
  finds - and a city counts as gone through even when the choice is cancelled. The flag lives in the save, so a
  fixture built by stealing cannot exercise the choice again.
- The foreign minister is `REPORTFOREIGN`, in network games `REPORTFOREIGNMULTI` (extra button Set Attitude), and without contacts
  `NOFOREIGN`. The intelligence report ("FOREIGN MINISTER - Intelligence Report") requires an embassy; closed, it
  puts the minister's list up again, which is answered Cancel like the first time. Its head line
  shows the attitude and the treaty, "Mr. Caesar of the Romans (Neutral, Peace)" - the attitude alone, "(Neutral)",
  where no treaty stands.
- **A demand to withdraw troops, under a peace treaty.** Units in an AI people's land under a peace may first draw
  an `INTRUDER`/`INTRUDERS` warning (no question); two or three turn changes after they arrived, `VIOLATOR`/
  `VIOLATORS` asks "... withdraw immediately or face the consequences! Will you comply?" with "Withdraw troops to
  nearest city." and "No! We renounce this worthless treaty!". **Refusing renounces the treaty and brings its war at
  once:** measured in the dev game, 19 refusals of 19 (King 9, Deity 10) were followed by the AI's war in the same
  AI turn, the units killed within one or two turns; complying brought no war (0 of 2 at Deity, four turns on).
  Under a cease-fire or no treaty the warnings (`ADMIRECITY`, `NEARCITY`, `PLEASECITY`) ask nothing (not measured
  further).
- The leader table's index is zero-based. Link the foreign minister's rows to civilizations via the people's name, not via
  the lists' order; where the name is blank or two peoples' (a tribe named at the start), via the row's leader.
- An audience with an AI is a dialog tree (`GREETINGS01` → `HOWDYPEACE` → `DIPLOMACY` → `FAVORMENU`/`GIFTMENU` → answers
  such as `MAPYES`, `NOEXCHANGENOW`, `PATIENCE`); all titles end in "Emissary".
- Revolution: Kingdom → `REVOLUTION` → Yes → `STARTREV`; the menu item is greyed during anarchy, and a couple of turns later
  the game asks `PICKGOVT`. The anarchy ends only on a turn divisible by four (the "Oedo years", read from the
  campaign's logs, not from the exe): every government proclaimed on such a turn, a revolution begun on a turn
  with `turn % 4 == 3` over in one turn, one begun on a turn divisible by four in four.
- **Between humans:** Send Emissary gives the requester `PARLEYWAITING` (Cancel) and the recipient `PARLEYREQUEST`
  ("Go away" / "Granted"); the answer comes as `PARLEYOK` or `PARLEYGOAWAY`. Then "Negotiating with the
  Aztecs (Neutral)" opens for both.
- The negotiation window is a wizard: *Pick an Action* (Offer Treaty / Proposal / Gift, Barter, Make Threat) → Continue
  → the next page's choices (for money an amount field) → Transmit Offer. The counterpart answers with Accept Offer / No Thanks /
  Make Counter Offer. Outcomes: `PARLEYACCEPT`, `PARLEYNOTHANKS`, `PARLEYCANCEL`.
- A page holds round buttons in columns and, where a gift is made of things rather than gold, a list to tick rows in
  (*Pick Advance(s)*, *Pick Unit(s)*, *Pick City(s) to Cede*, *Pick Enemy(s)*). Barter writes the same words in both its
  columns - what is offered to the left, what is asked for to the right - so a choice there is named by its column too.
- A ticked row is written in white where the others are black: that highlight is the only account the game gives of what
  is ticked, and `SCREENTEXT` carries the colour so a reader has it.
- *Make Counter Offer* hands the building over on the page the offer was made on, not from the start, and tells the other
  side with `PARLEYCOUNTEROFFER`. An accepted offer (a gift, a barter, a map exchange) also hands the floor over: the
  receiver builds next, on the page the last offer was made on; Never Mind leads back to *Pick an Action*. The
  receiver's accept is `PARLEYACCEPT2` on its own screen ("We have accepted this offer!").
- A list longer than its box (Barter's *Pick Advance(s)* of ours, a hundred rows late in the game) has a scrollbar
  against its right edge: seven rows show at a time. The rows' text record keeps a longer word where a shorter one is
  drawn over it on scrolling - the word drawn last is the row's.
- Barter's lists without an embassy: *Offer* lists every advance we know, *In Exchange For* every advance we lack -
  whether the counterpart knows them or not. The receiver's *Accept Offer* is drawn greyed out (grey text, no click)
  where the offer asks for what the receiver lacks; *Continue* is greyed while the other side builds.
- Maps go two ways: *Offer Proposal* → *Ask to Share Maps* → *Pick maps to share:* ("Let us exchange terrain maps.":
  the same map each way), or Barter's *Maps* in either column (*Pick maps to share:* / *Pick desired maps:*, "Maps of
  our terrain." / "Maps of your entire territory."). Accepted, both maps are merged at once (two seats' known tiles
  went from 424 and 408 to 690 each).
- Beside the bidding runs a written conversation: a line field, Send and Clear, and a log both sides read
  ("From Imperator Caesar (560 B.C.): ..."). Sending a line clears what is ticked on the page, so write first and tick after.
- The Foreign Minister in a network game (`REPORTFOREIGNMULTI`) has a fourth button, *Set Attitude* → `ATTITUDEMULTI`:
  our own attitude towards that power, one of the nine words, with the current one marked.
- An agent's price comes two ways: `DESERT2` ("Mongol Settlers will desert for 428 gold.", "Forget it." / "Pay 428
  gold.") and `DISSIDENTS` with its choices where the treasury holds it, `DESERT` - the same words with OK alone -
  where it does not. A bought unit is ours on its tile at once, and the spy steps onto the tile beside it.
- The game's password dialogs (`PASSWORD1` the question, `PASSWORD4` the warning after a new one, `PASSWORD0` a word
  refused; sections of `GAME.TXT`) draw what is typed in clear - the field is the game's own and masks nothing, so
  what the API reads is what stands on the screen, for a hotseat's shared screen as much as a player's own.
- The offer at the counterpart is running text built from fixed phrases in `LABELS.TXT`: one heading per kind, the items indented
  ("Money:\n 25 Gold").
- Messages from an aborted negotiation remain queued and are shown later. Start a negotiation from a clean state.
- Bots in a match run into each other by themselves: `ANNOY` ("Shall we declare war on the Romans?") and
  `PARLEYWAITING` arise without anyone having asked for them.
- **A cease-fire between two human players does not run out.** The AI's expires 16 turns on (`CEASEEXPIRE`, "Our
  cease fire agreement with the ... has expired", and the war with it); between two human seats the game instead has
  one ask the other for an audience every 16 turns from the signing (seen in our own network matches: the
  requests at exactly t270 + 16k, and not one `CEASEEXPIRE` naming a human seat in about 37 cease-fires, one standing
  42 turns). The request comes back after each refusal until the asking seat ends its move - 16-20 times a turn: the
  asking seat holds `PARLEYWAITING` up through its move (its units cannot be picked meanwhile), the other answers
  `PARLEYREQUEST` again and again. A human sees the treaty in the Foreign Minister and no notice of its end.
- Words read from screen text (attitude, treaty, government) can be renamed by a scenario; such fields are `X | None`.

## Network games

- `civ2.exe` does not use DirectPlay: all networking goes via MicroProse's own **`XDaemon.dll`** on top of Winsock.
  The exe file contains 169 message names (`NM_*`).
- **XDaemon keeps the socket's receive buffer size in 16 bits.** As it makes a socket (`XDaemon.dll` `0x10004F3D`,
  and `0x10004CE2`, `0x100050AA` for a socket made again and one accepted) it asks `getsockopt(SO_RCVBUF)`, allocates
  that many bytes, and stores the size as a word (`mov [esi+4], ax`); every `recv` asks for that word's worth
  (`0x100057E7`). Windows 95's `0x2000` fits. A size whose low word is zero - `0x10000`, the default of Windows 8
  and later; Wine's sockets are of at least that size - makes every `recv` ask for 0 bytes: the handshake gets stuck at "waiting for the
  game machine to connect", on a client and on a host alike. It never sets a buffer size itself. The shim sets
  `0x2000` on every socket and reports `0x2000` in `getsockopt`; Civ2-UI-Additions' `UiaPatchMultiplayer` (MIT) does
  the same from its own DLL by redirecting XDaemon's six `socket` calls, and is how players' own installations get it.
- XDaemon receives on its own threads, not via window messages; the game polls the network in the wait loop.
- **One power moves at a time - in a turn-based game, the default.** The human players do not move together: every
  people, human or AI, takes its move in the order of the peoples' numbers, and a human player's move begins only when the one before it has ended its
  turn (`OURTURNTOMOVE` is shown then). A network game's turn therefore lasts as long as all its human players' moves
  together plus the AI peoples' moves; a seat's move starts within a second of the previous seat's end where no AI
  people comes between them. Measured on the bulk matches with three seats: the turn is the seats' moves summed (88-125
  s a turn at t100-300) plus the AI's (5-30 s; 60-240 s in one 7-people match), and the seat whose move it is waits for
  a processor about as long as it runs while the machine carries some 25 runnable threads on 6 cores.
- **Simultaneous moves ("Humans Move Units at the Same Time").** The engine has a second move order, in which every
  human moves at once and the AI peoples after them (read from the disassembly and measured with two seats of our
  own and with Strategist matches of 80 turns):
    - **Offered only by `CIV.INI`.** At every start, lobby or not, the game reads `Simultaneous` from
      `[Civilization Gold]` in `CIV.INI` (the Windows directory; `0x41FB05`) and **erases the key** once it has read a
      positive value (`0x41FB3C`): only the next start sees it. With it, the host's Select Multiplayer Features
      (`ADVANCEDMP`) gets a seventh checkbox, built in code (LABELS.TXT): "Humans Move Units at the Same Time"
      (`lobby.SIMULTANEOUS_MOVES` in `GameSetup.multiplayer_features`). Without a tick the game is turn-based.
    - **Kept with the game.** A saved network game keeps its move order: a simultaneous `.net` hosted again moves
      simultaneously without the key, and a turn-based one stays turn-based with it (loading offers no
      `ADVANCEDMP`).
    - **What a player sees of it.** Game → Game Profile (`GAMEPROFILE`, `Lobby.game_profile`) says it beside the
      difficulty: "Chieftan (Simultaneous)" or "Chieftan (Turn Based)"; the game list's description of a game says
      the same. Multiplayer Options does not show it. The host gets the tutorial note `SIMULTUT` at the start where
      tutorial help is on.
    - **Every seat's game shows its own move.** The game header's current people (`+0x1D`) is the seat's own on every
      seat while the humans move, so whose move it is cannot be read from it, and two seats' games never show the
      same mover (`civ2arena.arena.out_of_step` compares only the turn there). Both seats are at a unit at the same
      moment; `OURTURNTOMOVE` comes to all at once.
    - **The end of a move.** The seat that ends first gets `WAITHUMANMOVES` ("Waiting on Humans to Move", OK); its
      OK does not take the end back. The AIs move once every human has ended (`WAITAIMOVES` to the others), then
      `WAITPRODUCTION`. A turn of two Strategist seats took some 20 % less wall time than turn-based (t41-80: a
      median of 9.3 s against 12-14 s); the game state of host and client agreed at every probe.
    - **The map can stand in view mode in our move** with no unit up and no End of Turn prompt (its main map follows
      the other human's units): View → Move Pieces brings the unit or the prompt back (`BotBase.await_our_move`).
- **After our End the game shows our move, without its prompt.** In a network game, once the End of Turn prompt has
  been answered, the status panel shows "Viewing Pieces" without "End of Turn (Press ENTER)", no unit is up, and the
  game header still names our people - until every other human has ended (measured on a turn-based client and a
  simultaneous host). **Enter there is no end of turn: it opens the city under the cursor** (a simultaneous host
  pressed it every three seconds for ten hours, its city window opening and closing by turns, and the turn never
  came round). `Player.end_turn` presses Enter only at the prompt, and `TurnKeeper.handed_over` reports the state as
  `Attention.WAITING`; Move Pieces there changes nothing (measured on both move orders).
- **The Game menu, measured with the game at rest:**

    | | Save Game | Load Game | Join Game | Change Timer | Retire / Quit |
    |---|---|---|---|---|---|
    | single-player game | on | **on** | greyed | greyed | on |
    | network game, host | on | **greyed** | greyed | on | on |
    | network game, client | on | **greyed** | greyed | greyed | on |

- A greyed menu item cannot be reached: `actions()` filters it out, `COMMAND` checks `GetMenuState`
  (`ERR menu item is disabled`), and the accelerator is not triggered by posted keys. The protocol has no command
  that writes files.
- Retire and Quit are enabled for everyone. When a client retires the others get `RETIREAI` ("... has retired. An
  AI now rules ...") and the game continues. Retire in cheat mode or after the year 2020 shows no score table.
- The lobby is ordinary dialogs (`NETNAME`, `GAMENAME`, `GAMETIMER`, `ADVANCEDMP` ...). The game list's placeholder
  "< Waiting for Games>" is not a game. `ALREADYCHOSEN` ("Game Full") means the tribe is already taken; the game
  asks again.
- Dynamic join: an instance that connects to an ongoing open game gets the list "Player N:" and takes over a
  civilization.
- Several matches in the same container network see each other's games in the game list; join by game name.
- **Two ways to a game.** *Network Game → TCP/IP* lists the games announced by broadcast on the local network (UDP
  4994) and needs the host on the same network segment. *Internet Game* opens the same menu (`LAN1`, titled
  "Internet (TCP/IP)") and its *Join a Multiplayer Game* asks for the net name and then the host's address
  (`IPOFGAME`, "Please Enter The Game's IP Address"): the joining game dials TCP 4993 at that address and nothing
  else - no UDP, no connection back from the host. One forwarded TCP port is therefore enough, and address
  translation on the way does no harm: a client that came in through a port published on the container host's
  `127.0.0.1` (the host's game saw its own address as the peer's) joined, played, was lost and joined again. A
  hosting game listens on TCP 4993 and UDP 4994 on every address.
- After the address the joining game shows `WAITINGFORSERVER` ("We are waiting for the game machine to connect")
  and the host's waiting room lists its net name. The same dialog stands, with nothing more said, when nothing
  listens at the address, and when the handshake stops (below). A client waited in the lobby for 15 minutes without
  either side giving up. In a new game's *Select Your Tribe* the rows other players have taken are greyed (a row
  is a civilization: its three tribes together) and the first free row is selected.
- **A join into a game in progress: the host holds for 20 seconds without input, then sends.** The joining game
  sends its choice (message `0x2E`) and waits in `WAITINGONJOIN` for the host's go-ahead (`0x04`; `0x0B`/`0x0C`
  refuse). The host's handler (`0x47F345`) tells every game to hold (`0x65`: theirs show `WAITONGAMEXMIT` until
  `0x66`), shows its own `WAITONGAMEXMIT` - "New Player Receiving Game State", modal, **no button** - and only when
  that notice is taken down sends the go-ahead and the game state, then `0x16` (the joining game leaves its second
  `WAITINGONJOIN`) and `0x66`. The host's notice is taken down by its idle callback (`0x48237D`) once the dialog
  clock (`0x6CEC80`, 60 ticks a second) is 1 200 ticks old - and **every key and mouse message to the game restarts
  that clock** (the dialog's input handlers, `0x5A3E56`, `0x5A407F`, `0x5A49C2`), as does a dialog shown or closed.
  A host that goes on getting input - a bot ordering the unit it sees under the notice, pressing End of Turn again
  and again - holds the notice up for good, with nothing on the network either way and the joining game waiting;
  measured: a Shift key every 20 s kept it up until 20 s after the last one. The notice has no button, so
  `Player.dialog()` does not report it; `Screen.holding` does, and `Attention` is `WAITING` under it
  (`words.HOLDING_SECTIONS`).
- **Under Wine a game without the shim does not finish the handshake** even over a plain path: the TCP connection
  is made, the host logs "New client connection", 64 bytes stand unread in the client's socket, the client never
  logs "New server connection" and the host's waiting room never lists it: the client's `recv` asks for 0 bytes
  (the socket buffers, above). The fault is in the joining game alone, and nothing a host does reaches it.
- The host's rules are the game's: a joining game whose `RULES.TXT` gave the Settlers three moves joined without a
  word and held one move for them, the host's, once the game ran.
- Two players asking each other for a negotiation at once: the first request to arrive stands at the other side as
  `PARLEYREQUEST`, and that side's own Foreign Minister does not come (the menu command waits behind the question).
  Sent at the same moment, the first sender is turned away (`PARLEYGOAWAY`) and the second's Foreign Minister comes
  back with no answer at all. A request not answered is withdrawn after about 15 s and counts as turned away.
  `PARLEYBUSY` ("otherwise engaged in delicate negotiations") turns a request away too. `request_parley` grants the
  counterpart's own request where it is waiting, and takes the minister's return as a refusal.
- "Chat with Kings" (the Game menu in network games): one row per other human player (Mute | Send), "Broadcast to All",
  text field, Send/Clear, log and End Chat. **It is where a human player sees which peoples are human:** the rows name
  exactly the other human peoples met, by adjective; an AI people never has a row, contacted or not. The list is current
  within the turn (a seat that retires leaves it at once); before any human people is met the game shows
  `NOFOREIGNHUMAN` instead (with "All Humans Can Chat From Start" every human is listed from the start). A seat that
  retires is announced to every other seat (`RETIREAI`, "... An AI now rules the X empire", or `RETIREDIE`). The Game
  Profile counts the humans ("Civilizations: 5 (Humans: 2)"). The map title while another people moves, the Foreign
  Minister's rows and the Intelligence Report look the same for a human people and an AI one. Single player has no
  chat item: every other people there is the AI.
- The bot server's `KEY` and xdotool must not be mixed in the same flow: the order gets scrambled and keys are lost.

## The idle loop and performance

- The same loop is both the idle wait and "pump + poll the network" during work (world building, AI turns, transfer of
  game state). Every sleep period therefore delays the network.
- The host's *Building World* in a network game pumps the loop ~3800 times/s without measurable work in between (gap < 5 µs) and looks
  like rest, but every iteration advances the build. What separates rest from work is **the game's state**: a dialog is open
  or the map window exists.
- The rules in `peek_message_idle()` (the figures are the defines in `civ2patch.c`):
    - during a `WAIT*` dialog the loop never sleeps;
    - nor while the game works out an AI's move itself (whose move, the header's +0x1D, not among the humans, +0x23;
      in a game of one's own or on the network host - the one that listens; the clients get the moves over the
      network) with no dialog up: the AI's move comes in small steps, each followed by the message pump
      (`0x407FF0` → `0x5BBBCE` → the 957 site), each under `BUSY_GAP_US`, so the loop looked like rest, built up
      credit and slept 10 ms a step - civ2.exe at 1-2 % of a core and AI phases of 20-30 minutes in a late, large
      game. `PEEKSTATS`'s `ai` figures count those looks and the looks left out: the move calls the pump after
      every small step (~140k looks a second, each under 5 µs, the game thread nine tenths of its time inside
      `PeekMessage`, a call into wineserver). `ai_peek_us` (`config/civ2bot.cfg`, off) looks at the queue no more
      often than that in such a move and answers "no message" between: the AI phase 10-30 % shorter, but with the
      delay's sleep below it broke `lan_test`'s rejoin and retire (4 of 6 runs), so it is off. A wait in the move's
      runs of empty looks (1 ms after 200 µs of such a run) made the move three times slower: the runs are the
      move's steps, not rest;
    - the game's delay (`0x46E287`, `delay(n)`: n × 50/3 ms of `timeGetTime`, the 957 pump between its looks at
      the clock and the network's poll in a network game - most of the looks of an AI's move) sleeps 1 ms after the
      pump while 2 ms or more are left, in an AI's move worked out here (`delaysleep`; `PEEKSTATS`'s `delay`
      counts those sleeps): from b769's t415 save the AI phase's CPU 36.5 → 13.3 s, its length 55 → 45 s. In a
      human's move the sleeps broke `lan_test`'s rejoin and retire (3 of 8 runs);
    - otherwise at most 1 ms at a time, and not until the loop has spun empty for `SPIN_GRACE_US`;
    - with *rest credit* (an empty loop builds it up, work between the calls deducts twentyfold; `REST_CREDIT_US`
      required) and a game that is waiting for the player during another power's move: `SPIN_GRACE_RESTED_US` of
      empty spinning, the network busy or not (the peers trade a few packets a second all through another power's
      move; with the long grace every waiting seat turned its loop 4,000-8,000 times a second). In our own move the
      bot's traffic counts as the network's, and a busy network keeps the long grace there;
    - with that **and** a quiet network (no packet for `NET_ACTIVE_US`): up to `IDLE_WAIT_MAX_MS` of sleep
      (`idle_max_ms` in `config/civ2bot.cfg`);
    - the Winsock shim wakes the loop on `recv`/`recvfrom`/`accept` and also counts `send`/`sendto` as network activity
      (the host sends the game state in pieces, one per iteration).
- Never sleep longer than ~1 ms at a time when the network is active.
- The short empty spin after a message is dear but needed: the game wants a few quick turns of its loop after a
  click, or a click on a unit in a network game does not activate the unit. So a timer's message restarts the grace
  in our own turn and not in another power's (whose move and ours, from the game header). `rest_grace_us` in
  `config/civ2bot.cfg` sets the grace for measurement.
- **Changes, and waiting for them.** The game's own thread counts what a player would notice (the messages that
  create, destroy, show or retitle its windows; the dialogs' count; the game header's turn, whose move, and the
  peoples in play), and `WAIT <n> <ms>` blocks on that count, so a waiting bot is answered when something happens
  instead of asking several times a second. `TurnKeeper.wait` waits so during another power's turn only - whatever
  could call for us then is a change - and reads the whole screen after each change and every 30 s besides.
- On the map the cursor's blinking causes a short burst of work about every 150 ms. `IDLE` (time in the wait loop without work)
  therefore grows steadily in dialogs but not on the map, and does not on its own separate rest from an AI turn. `PEEKSTATS` gives calls
  per call site and a histogram of the work gaps. `cpufix = off` in `config/civ2bot.cfg` turns the fix off for measurement.
- **Measured per instance at rest:** ~7% of a core and ~148 MB without the viewer stack. The viewer stack (x11vnc + websockify)
  costs ~35 MB more and is opted out of with `CIV2_VIEW=0`, `civ2ctl view on|off` or `tools/match.py start --no-view`.
  Of the memory ~50 MB is Wine's desktop (`explorer.exe`), ~20 MB Xvfb and ~13 MB wineserver; the rest is the game process with
  the emulator's code cache.
- Box64 (`HODLL=wowbox64.dll`) is about twice as fast as FEX in the UI but costs ~47 MB more per instance; FEX is
  the default.
- Seven players (the game's maximum) in a network game: up in ~40 s, ~1 GB in total. A VM with 4 GB and 4 cores is enough
  for about 20 instances without the viewer stack.
- State queries: `survey(with_map=False)` ~50 ms; `situation()` reads one frame and recognises a window's kind by its
  shape, so it pays for screen text only where the kind demands it. While another power moves, `attention()` takes a
  cheap path: the window listing that looks for a chat window is repeated every couple of seconds rather than every
  lap (the listing is the costly part, and a chat can wait that long for an answer), and a full read runs on the same
  interval to catch a window the game opens for us. Without that, a waiting bot costs more than the game does. The
  length of the turns is dominated by the game's own dialog changes and animations.
- A `Civ2Client` must not be shared between threads. Its timeout covers each line of a reply as a whole: a socket's
  own timeout counts from the last byte received, and a reply that kept trickling in would never time out. The
  server's own limits are in [Tools and the bot server protocol](../tools.md).

### The trust boundary

`READ` is accepted only within known areas (`viewfilter.c`): the rule tables, the string pool, the map header and
the map pointers, the city screen's `CityIndex` and hit table, and the city radius spiral. Units, cities, civilizations,
map tiles and the game header are handed out as sanitised copies – own entries whole, foreign ones only as far as the map and
the advisors show them. The rules are mirrored in `python/civ2bot/civ2bot/view.py` and must be kept in sync. `CIV2BOT_DEBUG=1`
(`tools/quick.py --debug`) turns the boundary off; `POST`, `SEND` and `SCREENTEXT 0` are debug commands, and `COMMAND`
refuses the Cheat and Editor menus without debug mode.

A game can be started with two tokens: `CIV2BOT_TOKEN` for the players and `CIV2BOT_REFEREE` for the referee. Once
the game has a peer on a socket, or listens for one as a host - which the shim sees, and which the menu's greying
does not tell reliably - a connection that gave the players' token is refused `Save Game` and `Load Game`: the
checkpoints are the referee's, and a bot with the file dialog in hand could overwrite them. A host alone in its
network game listens all the same, so a match of one seat played as a network game (`--judged`) is locked too. Where no token is set at all, nothing is kept apart
and both stay open, which is what writing a bot wants.

## Wine/container

- The container is `linux/amd64` with WineHQ's Wine on Intel/AMD hosts, and `linux/arm64` with **Hangover** on Apple
  Silicon: Rosetta for Linux does not run 32-bit code, so Hangover's arm64 Wine emulates only the game's x86 code (FEX
  by default, Box64 selectable with `HODLL`). Memory patching of the game's code works under both.
- The Wine prefix has a virtual desktop the size of the screen (`HKCU\Software\Wine\Explorer`). Without it the window
  manager maximises the main window, and does not always do so in time: the window then stays 608×453, and the
  classification of the map and status windows by size and position (`Player.windows()`) fails.
- The screen's size (`SCREEN_GEOMETRY`) sets the window layout: the main window fills the Wine desktop, the World and
  status panels stand at its right edge (262 px wide from 1024 px across, 182 below; World 138-147 px high, status
  below it to the bottom) and the map takes the rest (0, 45 to the panels). At 640x480 the map is 458x435, at 1280x960
  1018x915. Dialogs, advisors' reports, the city window and the spaceship picture keep their own sizes whatever the
  screen. The bot API's checks (`tools/api_test.py --screen`) pass from 512x384 (below the game's documented minimum
  of 640x480) to 1920x1440, and at other shapes (1920x1080, 956x1076, 956x536). At 320x240 the menu bar wraps to two
  lines, the status panel is 42 px high and cut off, and the map's view (116x139) has no tile a whole tile clear of
  its edges at any zoom the API uses, so no map click is made (`_clickable`).
- The window list's z-order follows the clicks: a click on the World window brings it above the map and the status
  panel. On a smaller screen the map shows less and `center_on` goes through the World window more often.
- The map scrolls no further than the world's edge, so how much of a bottom row can be shown depends on the view's
  height. At 800x600 (view 517 px high, tiles 64 px wide) row h-2 of senior.sav stays half below the window until
  the map is zoomed in, while at 1280x960 it is shown whole.
- The Liberation fonts and Wine's font substitution (Times New Roman/Arial/Courier New) are needed; without them the
  dialog text is clipped.
- The game folder has permissions 700: the container starts as root, copies the game and switches to the user `civ`.
- The Wine prefix and `CIV.INI` are baked into the image; `CIV2.DAT` is written at every start (see
  [The preferences file](#the-preferences-file-civ2dat)).
- Wine services the game does not need (PlugPlay, USB/HID/Bluetooth buses, event log, smart cards) are turned off in
  the image (~15 MB per instance); network games work without them.
- The text fields' key handling (Enter = OK) requires the editbox fix: the game's window procedure fetches its pointers
  with `GetWindowLong` at a fixed offset that is only correct for 32-bit Windows. The DLL's fix is a port of
  `PatchEditBox64Bit` from Civ2-UI-Additions (MIT, © FoxAhead); `civ2.exe` may already have it (see
  [The exe file](#the-exe-file)). The CPU fix is an independent implementation.
- When the host sleeps the Podman VM is paused and the clock falls behind:
  `podman machine ssh "sudo date -s @$(date +%s)"`.
- The Podman VM's disk is tight; the image is ~3.5 GB. `podman-compose` can hang silently on port collisions – the arena has its own
  ports (6100-6107), separate from the LAN test's.
- Slot 0 in `tools/match.py` is shared: a new `start` tears down a running match in the same slot without asking. Use
  `Match(slot=N)` for parallel runs.
