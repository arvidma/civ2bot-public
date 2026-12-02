# Play against the bots yourself

A match can have a seat for you beside the bots'. You start it with one command and join it from **your own
Civilization II**, running on your computer as it always does - or, where that does not work, you play in the
browser, in a game instance of the match that has no bot. Either way you are an ordinary player of the game's own
network game: the bots see of you what any opponent would, and you of them.

## What you need

- The environment of [Your first match](../getting-started/first-match.md), with a match watched once: the images
  built, your copy of the game in `resources/civ2mpg/`.
- **For your own game: Civilization II Multiplayer Gold Edition 5.4.0f (Patch 3) installed on the computer the match
  runs on.** Use the same copy you put in `resources/civ2mpg/` - then the version and the rules (`RULES.TXT`) are
  the same on both sides by construction. The game compares versions when you join and refuses another one
  ("Host/Client Version Mismatch"); what must match beyond that is in [What must match](#what-must-match).
- **Under Wine (Linux, macOS): the project's `wsock32.dll` beside your `civ2.exe`.** Without it the game connects
  and then waits for ever ("We are waiting for the game machine to connect"), on any network: the game's network
  library assumes the socket buffers of Windows 95, and Wine hands it larger ones. See
  [Your own game under Wine](#your-own-game-under-wine). On Windows the game needs nothing added.
- For the browser way: nothing more.

## Start the match

```sh
tools/arena.py start --human bots/strategist bots/strategist --save-every 10
```

The bots' packages take the seats 1, 2 ... as in any match ([Running matches](running-matches.md)), and `--human`
adds one for you: up to six bots and you. The world, the difficulty and the rest are set with the same options.
The script prints where to watch, and what to do in your game:

```text
seat 1: strategist 1.0.0  (...)  data: ...
seat 2: strategist 1.0.0  (...)  data: ...
watch: http://localhost:6100/ (all seats)
your seat: when the referee says it is waiting for you (about a minute from now), in your own Civilization II MGE
choose Multiplayer Game, Internet Game, Join a Multiplayer Game, give a net name, and the address 127.0.0.1. It
waits 900 s (docs/guides/play-against-the-bots.md)
```

The referee then sets the game up in the host's menus, lets the bots' seats join, and waits for you in the game's
lobby. In the match's log (`compose`'s output, or `tools/logs.py follow --match '' --source referee` in another
terminal) it says so once a minute:

```text
waiting for 1 human player(s) to join the game (840 s more; in the waiting room: ['player1'])
```

It waits 15 minutes (`--human-wait SECONDS`). If you have not come by then it starts the game without you, and you
can still [join the game in progress](#leaving-and-coming-back).

## Join from your own game

1. Start Civilization II on your computer. In the main menu choose **Multiplayer Game**.
2. **Internet Game**. (Not *Network Game*: that one looks for games announced on your local network, and the
   match's game is not announced there.)
3. **Join a Multiplayer Game**.
4. *Please Enter Your Net Name*: any name. It is how the others' games name you ("... has joined").
5. *Please Enter The Game's IP Address*: `127.0.0.1`, **OK**.
6. The game shows *We are waiting for the game machine to connect.* That is the lobby: leave it up. The referee sees
   you in the host's waiting room and presses Start Game within a few seconds.
7. The game shows the match's profile (*Civilization II Multiplayer Game Profile*; "Timer: Unlimited"), then asks
   what it asks every player: your gender, **your tribe**, your name and your city style. In *Select Your Tribe*
   the rows the bots have taken are greyed - they take the first rows in seat order, the Romans' row, the
   Babylonians' ... - and the first free row is selected. Any free tribe will do; the one selected is the one to
   keep if you may want to [leave and come back](#leaving-and-coming-back).
8. The game begins when the last player has answered: *It is our turn to move our units* when your move comes.

From the referee's "waiting" to the game running takes a few seconds when you are quick; nobody hurries you.

## Playing

- **One player moves at a time.** In the game's network game every people moves in its turn, the bots' and the AI's
  as well. While others move you see their units go by and cannot give orders; when your move comes the game says
  so. A bot's move takes from seconds early on to a few minutes late in a long game.
- **Take the time you need.** The game is set up without a turn timer. The bots wait, and the referee does not count
  a turn that waits on your move as standing still.
- **The bots are players.** They may ask to talk (the game's diplomacy between players), and what they write in the
  chat reaches you as any player's would.
- **Do not look at the grid if you want a fair game.** <http://localhost:6100/> shows every bot's screen
  ([spectator mode](../spectator-mode.md)): their maps, their cities, their plans on the scoreboard.
- Your seat is yours: no bot or tool touches your game. `tools/arena.py restart`, `revive` and `supervise` act on
  the bots' seats.

## Leaving and coming back

Quit your game, or lose the connection, and the host's game hands your people to the game's AI, which rules it until
a player takes it. The referee notes it in the log: `human players hold civilization(s) []; [2] no longer`. The host
notices within seconds at best and a minute or two at worst.

To come back, join exactly as before: **Multiplayer Game → Internet Game → Join a Multiplayer Game →** your net
name **→** `127.0.0.1`. After the profile a game in progress shows a list titled *Player N:* with every people in it
- "Babylonians (Hammurabi) (1 Cities, 0 Units)" - then asks your gender and name, shows *Waiting for others to join
the game* while the host sends your game the world, and you are in. The same join is how you enter a match that
started without you.

!!! warning "Coming back is the weak part"
    Two things in the game itself, neither of them in the project's hands:

    - **The game decides which people you get.** The list greys the peoples it takes for held and selects one
      row itself, and the row it selects is the one it hands you, whatever you click: the first people in its order
      that no player holds. If you kept the first free row when the game started, that is yours - once the host has
      let it go. **If your own people is greyed, press Cancel** (you are back at the menu, nothing taken) and try
      again in a couple of minutes; pressing OK takes over the people selected instead, a civilization of the AI's,
      and yours stays with the AI.
    - **The join into a game in progress stands still at times**, more often on a computer that is busy: your
      game stays at *Waiting for others to join the game*, the host's at *New Player Receiving Game State*, for
      good, and the match with it - the host does not come out of it even when your game is closed. Then the match
      goes on only from a save: [Saving and resuming](#saving-and-resuming). Start a match you care about with
      `--save-every`.

## Saving and resuming

Saving is the host's: in a network game your own *Save Game* is greyed out. Start the match with `--save-every N`
and the referee saves every N turns (`auto-tNNN.net` in the host's game directory); `tools/arena.py down` keeps the
saves in `saves/`, and `tools/arena.py fetch auto-tNNN.net` fetches one from a running match.

- **The match stands still for good, or the host's game is lost:** `tools/arena.py resume` starts the match again
  from the latest save, with the same bots and their memory, and the same seat for you: the referee hosts the saved
  game and waits for you in the lobby again. Close your game's old connection (its Cancel, or the game's notice
  that the host is lost), and join as at the start.
- **Another day:** `tools/arena.py down`, and later `tools/arena.py start --human --save NAME-auto-tNNN.net BOT ...`
  with the same bots in the same order. The bots start with empty memory then; the game itself is all there.

A game hosted from a save asks each player which of the saved game's peoples to take: take your own. The referee
takes the bots' for them. This path is put together from parts that are each in use - the referee's resume of a
match of bots, and its wait for a person - and has not been played through with a person in the match.

## What must match

| | Must it match the match's copy? |
|---|---|
| The version, 5.4.0f (Patch 3) | Yes: the game has a refusal for another one ("Host/Client Version Mismatch") |
| `RULES.TXT` | The game does not compare it, and a join with another one is not refused. The host's rules are the game's: a unit's movement rate changed in the joining game's file read as the host's value once the game ran. Keep them the same all the same - what else of the file a joining game keeps for itself is not charted |
| Your saved games, `CIV2.DAT`, the movies, the sound | No |
| The project's DLL | No. Windows needs none; under Wine it is needed for the network code only |

The tools check the copy in `resources/civ2mpg/` before a match starts. They cannot see the copy you play from:
play from the same one.

## Your own game under Wine

The project's DLL is a stand-in for the game's `wsock32.dll` that passes everything on and corrects the socket
buffer sizes the game's network library relies on. It is built when a match is first started
(`native/out/wsock32.dll`).

```sh
cp native/out/wsock32.dll /path/to/your/Civ2/
cd /path/to/your/Civ2
WINEDLLOVERRIDES=wsock32=n,b CIV2BOT_PORT=0 wine civ2.exe
```

`WINEDLLOVERRIDES=wsock32=n,b` makes Wine load the copy beside `civ2.exe`. `CIV2BOT_PORT=0` leaves the DLL's bot
server off: your game is yours to play, and nothing listens for a bot. The DLL's other corrections come with it and
are worth having - the game no longer takes a whole processor core while it waits, and Enter works in the text
fields ([the configuration file](../reference/compose.md#the-game-instances-configuration-file) says which, and
`config/civ2bot.cfg` copied beside `civ2.exe` switches them).

## From another computer

By default the game port is published on `127.0.0.1`: only programs on the computer the match runs on reach it, so
your game runs there too. To join from another computer on your network, publish the port on an address of the
match's computer that the other one reaches, and type that address in your game:

```sh
tools/arena.py start --human --human-bind 192.168.1.20 bots/strategist
```

The game asks no password: whoever reaches that address and port can take a seat in the match. `0.0.0.0` publishes
on every address the computer has; do that only on a network you trust. Nothing else of the match is opened by it,
and the bots' sandbox is the same ([The security model](../explanation/security-model.md)).

## The browser way

Where your own game cannot join - no installation on that computer, a Wine that will not run it - the match can
bring a game instance for you, shown in the browser:

```sh
tools/arena.py start --human-browser bots/strategist bots/strategist --save-every 10
```

It prints your seat's address - `http://localhost:6103/vnc.html` after two bots (the port after the bots' seats').
Open it and press **Connect**: the game stands at its main menu, and the keyboard and the mouse are yours. When the
referee says it waits for you:

1. **Multiplayer Game**, **Network Game**, **TCP/IP**.
2. **Join a Multiplayer Game**, and a net name.
3. *Multiplayer Games* lists the match's game, `civ2arena`, with its profile beside it: **Join Game**.
4. From here it is as in your own game: the lobby's wait, the profile, your tribe.

The instance is on the match's own game network, where the game announces itself, so there is no address to type.
It has no bot and is on no bot's network; no port of the game's is published. Coming back after leaving is the same
join; if the game instance itself has died, start it again with `podman exec civ2-human civ2ctl restart`
(`civ2-NAME-human` in a match with a `--game-name`).

It is slower to play than your own game: the picture comes through noVNC, there is no sound, and the wonder movies
are not shown.

## Troubleshooting

**The script refuses to start: "127.0.0.1:4993 cannot be published".** The game's network port is in use on this
computer: another match with `--human`, or a Civilization II that is hosting a network game. The game dials port
4993 and no other, so one such match runs at a time.

**"We are waiting for the game machine to connect" stays up.** The game shows this both while it waits in the
lobby and when nobody answers at the address - it says no more than that. The referee's log tells them apart:

- *The referee says the game starts*, or lists your net name in the waiting room: all is well, the game comes.
- *The referee is not there yet*, or the match has ended (`podman ps` shows no `civ2-game1`): press Cancel and join
  again when it says it waits for you. The address is `127.0.0.1` only on the computer the match runs on.
- *The referee keeps waiting for you while your game shows the message:* your game reached the host and the two did
  not finish their handshake. That is Wine without the project's `wsock32.dll`
  ([Your own game under Wine](#your-own-game-under-wine)). Press Cancel, quit, and start the game with the DLL.

**"Host/Client Version Mismatch."** Your game is not 5.4.0f (Patch 3), or not the same patch as the copy in
`resources/civ2mpg/`. Play from that copy.

**I typed the address in "Network Game" and no game is listed.** *Network Game* finds games by a broadcast on the
local network, which does not reach the match. Use **Internet Game**.

**The match started without me.** You came after `--human-wait`. Join the same way: the game is open, and you take
over the first civilization of the AI's. Or take the match down and start it again with a longer wait.

**My people is played by the AI.** Your game left the match - quit, crashed, or the connection was cut. Join again;
[Leaving and coming back](#leaving-and-coming-back) says what to watch for in the list.

**"Waiting for others to join the game" does not go away.** A minute is ordinary: the host is sending the world.
Several minutes with the referee's log reporting that the turn stands and the host showing *New Player Receiving
Game State* is the join that stands still: `tools/arena.py resume`
([Saving and resuming](#saving-and-resuming)).

**My tribe is greyed out in *Select Your Tribe*.** A bot has it, or one of the two others of its colour: each row of
the list is one civilization, and the bots take the first rows. Take a free one.

**Everything stands still.** It is someone's move. If it is yours, the game is waiting for you; if it is a bot's,
`tools/logs.py follow --match '' --level INFO` shows what it is doing, and
[Running matches](running-matches.md#a-seat-whose-game-dies) what to do about a seat that has died.

## What has been tested

All of it on one computer (Fedora x86_64, rootless Podman), with the person's game stood in for by a game instance
under Wine in a container of its own, outside the match and on none of its networks, whose only way to the match was
`127.0.0.1:4993`:

- **By `tools/human_test.py`, start to end:** the referee waits in the lobby; the stand-in joins by the menus above
  (with the project's DLL, driven through its bot server), gets a people of its own and plays beside a bot; a move
  it sits on for minutes is waited for, with no stall reported; its game is stopped, the referee says so, and it
  joins the game in progress again as its own people. The last step, the join into a game in progress, passed once
  and stood still once.
- **By hand, with mouse and keyboard and no bot server in the game:** a game with the project's DLL joined a game
  in progress up to the list of peoples and through the questions after it, and that join then stood still; the
  same game without the DLL did not get through the handshake. A game waited 15 minutes in the lobby without either
  side giving up. The browser way, from the start of the match to the first move in the game (by input to the
  instance's screen; the picture was not looked at through noVNC itself).
- **Not tested:** a game on Windows, on macOS, or under a Wine installed on the computer itself; a game on another
  computer than the match's (`--human-bind`); a version mismatch; a whole game played by a person; resuming a match
  with a person in it; more than one person in a match.
