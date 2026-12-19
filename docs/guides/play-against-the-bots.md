# Play against the bots yourself

A match can have a seat for you beside the bots'. You start it with one command and join it from **your own
Civilization II**, running on your computer as it always does - or, where that does not work, you play in the
browser, in a game instance of the match that has no bot. Either way you are an ordinary player of the game's own
network game: the bots see of you what any opponent would, and you of them. Joining is joining a network game, as
you would a friend's: nothing of this project goes into your installation, and nothing of it looks at it.

## What you need

- The environment of [Your first match](../getting-started/first-match.md), with a match watched once: the images
  built, your copy of the game in `resources/civ2mpg/`.
- **For your own game: Civilization II Multiplayer Gold Edition 5.4.0f (Patch 3) on the computer the match runs
  on, able to join a network game.** That is all, and it is the game's own requirement, not the match's: see
  [If your game cannot join a network game](#if-your-game-cannot-join-a-network-game) - on Windows 8 and later, and
  under Wine, the game as shipped cannot, and the fix most players already run is a community patch.
- For the browser way: nothing more.

## Start the match

```sh
tools/arena.py start --human bots/strategist bots/strategist --save-every 10
```

The bots' packages take the seats 1, 2 ... as in any match ([Running matches](running-matches.md)), and `--human`
adds one for you: up to six bots and you. The world, the difficulty and the rest are set with the same options.
The script prints where to watch, and what to do in your game:

```text
[2026-01-02 13:37:31] INFO [arena.py] seat 1: strategist 1.0.0  (...)  data: ...
[2026-01-02 13:37:31] INFO [arena.py] seat 2: strategist 1.0.0  (...)  data: ...
[2026-01-02 13:37:31] INFO [arena.py] watch: http://localhost:6100/ (all seats)
[2026-01-02 13:37:31] INFO [arena.py] your seat: when the referee says it is waiting for you (about a minute from
now), in your own Civilization II MGE choose Multiplayer Game, Internet Game, Join a Multiplayer Game, give a net
name, and the address 127.0.0.1. It waits 900 s (docs/guides/play-against-the-bots.md)
```

The referee then sets the game up in the host's menus, lets the bots' seats join, and waits for you in the game's
lobby. In the match's terminal (and in its log: `tools/logs.py follow --match '' --source referee`) it says so once
a minute:

```text
[2026-01-02 13:38:40] IMPORTANT [referee] referee.humans waiting for 1 human player(s) to join the game (840 s more; in the waiting room: ['player1'])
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
- **Your seat is yours.** No bot or tool touches your game. `tools/arena.py supervise` watches the bots of the
  match as in any match - a bot that crashes or stands still is started again, a bot's game that dies is brought
  back into the match - and never your seat; and it never starts the match again from a save on its own while a
  person plays in it, since that would put you out of the game. The published port is on `127.0.0.1` alone.

## Leaving and coming back

Quit your game, or lose the connection, and the host's game hands your people to the game's AI, which rules it until
a player takes it. The referee notes it in the log: `human players hold civilization(s) []; [2] no longer`. The host
notices within seconds at best and a minute or two at worst.

To come back, join exactly as before: **Multiplayer Game → Internet Game → Join a Multiplayer Game →** your net
name **→** `127.0.0.1`. After the profile a game in progress shows a list titled *Player N:* with every people in it
- "Babylonians (Hammurabi) (1 Cities, 0 Units)" - then asks your gender and name, shows *Waiting for others to join
the game* while the host sends your game the world, and you are in. The same join is how you enter a match that
started without you.

The wait is the game's own: the host shows *New Player Receiving Game State* to every player for 20 seconds before
it sends anything, and the bots stand still under it. About half a minute from your name to the map is ordinary.

!!! warning "The game decides which people you get"
    The list greys the peoples it takes for held and selects one row itself, and the row it selects is the one it
    hands you, whatever you click: the first people in its order that no player holds. If you kept the first free
    row when the game started, that is yours - once the host has let it go, which takes it up to two minutes after
    you left. **If your own people is greyed, press Cancel** (you are back at the menu, nothing taken) and try again
    in a couple of minutes; pressing OK takes over the people selected instead, a civilization of the AI's, and
    yours stays with the AI.

## Saving and resuming

Saving is the host's: in a network game your own *Save Game* is greyed out. Start the match with `--save-every N`
and the referee saves every N turns (`auto-tNNN.net` in the host's game directory); `tools/arena.py down` keeps the
saves in `saves/`, and `tools/arena.py fetch auto-tNNN.net` fetches one from a running match.

- **The host's game is lost, or the match stands still for good:** nothing starts it again by itself while you
  are in it. `tools/arena.py resume` starts the match again from the latest save, with the same bots and their
  memory, and the same seat for you: the referee hosts the saved game and waits for you in the lobby again. Close
  your game's old connection (its Cancel, or the game's notice that the host is lost), and join as at the start.
- **Pause, and go on another day:** `tools/arena.py suspend` (with `--game-name NAME` for a named match). The
  referee saves the turn standing - at the first moment the host's screen is free, which can take a bot's move -
  and the match is taken down, the bots' memory kept. It prints the turn and the save. Your game loses the host
  then: close its notice. `tools/arena.py resume` starts the match again from that save, with the same bots, their
  memory and the same seat for you: the referee hosts the saved game, prints how to join as at the start, and waits
  for you in the lobby (`--human-wait`); join as at the start.
- **A new match from a save:** `tools/arena.py down`, and later `tools/arena.py start --human --save
  NAME-auto-tNNN.net BOT ...` with the same bots in the same order. The bots start with empty memory then; the game
  itself is all there.

A game hosted from a save asks each player which of the saved game's peoples to take: take your own. The referee
takes the bots' for them. A suspend and resume has been played through with a stand-in for the person at a
`--human-browser` seat (the seat's game driven through the bot API as a person would through its menus): saved while
the person's move stood, waited for again, and given back its own people; not yet with a person at the keyboard.

## If your game cannot join a network game

The game as shipped cannot join - or host - any network game on Windows 8 and later, nor under Wine: it connects,
waits, and ends with *Connection to the game's machine has failed*. The fault is the game's own, in its network
library (`XDaemon.dll`): it asks the system how large the socket's receive buffer is and keeps the answer in 16 bits.
Windows 95's 8 192 bytes fitted; today's default of 65 536 reads as 0, and the game then asks for 0 bytes at a time
and never hears the host. Nothing on the host's side can cure it.

The fix that players use is **[Civilization II UI Additions](https://github.com/FoxAhead/Civ2-UI-Additions)**
(FoxAhead, MIT licence), which among much else "enables multiplayer for Windows 8, 10" by setting the buffers to
8 192 bytes as the game opens a socket: put its `Civ2UIALauncher.exe` and `Civ2UIA.dll` in the game's folder and
start the game with the launcher. If you already play that way, you have it. Under Wine the same launcher starts the
game (`wine Civ2UIALauncher.exe`, or `wine Civ2UIALauncher.exe -play` to go straight to the game): measured, the
same installation that failed to connect as shipped joined and came to the map when started that way.

A game that joins other people's network games joins the match; one that does not, will not join the match either.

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
  again when it says it waits for you. The port is published on `127.0.0.1` alone: your game runs on the computer
  the match runs on.
- *The referee keeps waiting for you while your game shows the message:* your game reached the host and the two did
  not finish their handshake. That is the game's own fault on Windows 8 and later and under Wine
  ([If your game cannot join a network game](#if-your-game-cannot-join-a-network-game)).

**"Host/Client Version Mismatch."** The game compares versions when a player joins, as in any network game: the
match's game is 5.4.0f (Patch 3), and yours is another.

**I typed the address in "Network Game" and no game is listed.** *Network Game* finds games by a broadcast on the
local network, which does not reach the match. Use **Internet Game**.

**The match started without me.** You came after `--human-wait`. Join the same way: the game is open, and you take
over the first civilization of the AI's. Or take the match down and start it again with a longer wait.

**My people is played by the AI.** Your game left the match - quit, crashed, or the connection was cut. Join again;
[Leaving and coming back](#leaving-and-coming-back) says what to watch for in the list.

**"Waiting for others to join the game" does not go away.** Half a minute is ordinary: the host holds for 20
seconds, then sends the world. If it stands for minutes, press Cancel and join again.

**My tribe is greyed out in *Select Your Tribe*.** A bot has it, or one of the two others of its colour: each row of
the list is one civilization, and the bots take the first rows. Take a free one.

**Everything stands still.** It is someone's move. If it is yours, the game is waiting for you; if it is a bot's,
`tools/logs.py follow --match '' --level INFO` shows what it is doing, and
[Running matches](running-matches.md#a-seat-whose-game-dies) what to do about a seat that has died.

## What has been tested

All of it on one computer (Fedora x86_64, rootless Podman), with the person's game stood in for by a game instance
under Wine in a container of its own, outside the match and on none of its networks, whose only way to the match was
`127.0.0.1:4993`:

- **By `tools/human_test.py`, start to end, five runs in a row:** the referee waits in the lobby; the stand-in joins
  by the menus above (driven through the project's bot server, which a person's game does not have), gets a people
  of its own and plays beside a bot; a move it sits on for minutes is waited for, with no stall reported; under
  `tools/arena.py supervise` the bot's container is killed and the bot started again, the stand-in's seat untouched
  and nothing resumed; its game is stopped, the referee says so, and it joins the game in progress again as its own
  people.
- **A full table, by `tools/human_test.py` with six Strategists (`--bot bots/strategist` six times):** the same
  run start to end in 11 minutes; each bot alone on its own internal network; the first moves took about a minute a
  turn round the table.
- **Coming back, apart from that:** eight rejoins in a row between two game instances, and one where the request
  met the host in its own move with a unit waiting for orders - the host stood still under the notice for its 20
  seconds and the join came through.
- **By hand, with mouse and keyboard and no bot server in the game:** a game waited 15 minutes in the lobby without
  either side giving up. A game under Wine with nothing of this project in it, joining a host of the match's kind by
  its address: as shipped, *Connection to the game's machine has failed*; started through UI Additions' launcher
  (1.22.3), into the lobby, through the tribe, and onto the map. The browser way, from the start of the match to the
  first move in the game (by input to the instance's screen; the picture was not looked at through noVNC itself).
- **Not tested:** a game on Windows or macOS; a version mismatch; a whole game played by a person; resuming a match
  with a person in it; more than one person in a match.
