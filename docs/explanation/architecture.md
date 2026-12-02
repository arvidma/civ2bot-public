# The architecture

## A real game, not an imitation

The project does not recreate Civilization II. It runs the original `civ2.exe`, as the player has it, and puts a bot in a
human player's seat. The game handles rules, simulation, AI and network sync exactly as it always has. That makes the
bots' matches *genuine* (the same game a human plays) and spares us a rules engine that would never be right.

```mermaid
flowchart TB
  subgraph game["Game container (Wine)"]
    exe["civ2.exe"] --- dll["wsock32.dll (ours)<br/>patches · captures drawn text · bot server :4950"]
  end
  subgraph lib["Python: civ2bot"]
    client["Civ2Client<br/>line protocol over TCP"] --> player["Player<br/>dialogs · menus · windows · clicks"]
    player --> domains["Domains<br/>world · turn · decisions · units · cities · production<br/>realm · diplomacy · science · advisors · lobby · chat"]
  end
  bot["Your bot"] --> domains
  client <--> dll
```

## The DLL in the game process

The game loads `wsock32.dll` by itself (the network library XDaemon imports it), so no injection or launcher is
needed. Our DLL forwards Winsock and does four more things:

- **Patches** bugs in the game: a socket buffer that prevents network play under Wine, the text fields' key handling,
  and a wait loop that otherwise consumes a whole CPU core (with the patch ~7% of a core when idle).
- **Tracks the dialogs**: which dialog from the game's `GAME.TXT` is shown, with text, choices, buttons and the
  template's filled-in placeholders.
- **Captures what is drawn.** Advisors, the city window and the status panel have no structure in memory - but all
  text is drawn with a single function. The DLL keeps track of which text is where in each window, and removes it when
  something is drawn over it. That is how the API can "read the screen".
- **Runs the bot server**: a line-based text protocol (`DLGINFO`, `WINDOWS`, `SCREENTEXT`, `MENU`, `COMMAND`, `KEY`,
  `CLICK`, `DRAG`, `READ` ...) - see [Tools and the bot server protocol](../tools.md). `READ` only hands out what the
  player sees ([Parity](parity.md)); addresses and structures are listed in [Game internals](../reference/game-internals.md).

## Input like a human

The bot never writes to the game's memory. It chooses menu items, presses keys, clicks on controls and map tiles, drags
with the mouse. So the game does all the rule checks itself - an order that is not in the menu cannot be given - and in
a network game the opponents see exactly the same messages as if a human had played.

## The library: snapshots, plans, executors

Every domain follows the same shape ([The shape of the API](../api-design.md) explains why):

- **Snapshots** are immutable, strictly typed dataclasses: `World`, `CityDetail`, `Budget`, `Audience` ...
- **Plans** are pure data describing a desired change, and can say what is wrong *without touching the game*.
- **One executor per domain** is the only thing that touches the game. Reversible domains (the city's land, the tax
  rates) can `evaluate()` - make the change, read the game's own answer, and put it back. Irreversible ones (units,
  purchases, decisions) run step by step and answer with a `Progress` that says how far it got and why it stopped.

## Matches

A network game is several game instances that find each other over a container network with the game's own LAN
protocol. *The referee* - a small program that uses the same API as the bots - clicks the match into being through the
game's menus (host, join, choice of civilisation) and then follows it - saves, revives a seat that dies, serves the
seats' state - while the bots play in their own sandboxes ([The security model](security-model.md)).
