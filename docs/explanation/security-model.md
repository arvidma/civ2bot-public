# The security model

Sharing bots means running code someone else has written. A Python program can do everything you yourself can do on
your computer: read your SSH keys, encrypt your files, phone home. "Read the code first" is good advice but not a
security model - one line you miss is enough. So the starting point here is:

> **Bot code is untrusted. It never runs on the host, only in a container built to keep it in.**

## Who trusts whom

```mermaid
flowchart LR
  subgraph host["Your computer"]
    tools["tools/arena.py · tools/bots.py<br/>(only reads manifests, runs no bot code)"]
    subgraph n1["network bot1 (internal)"]
      bot1["bot1<br/>UNTRUSTED code"] -- "AUTH token 1" --> game1["game1<br/>the game + bot server"]
    end
    subgraph n2["network bot2 (internal)"]
      bot2["bot2<br/>UNTRUSTED code"] -- "AUTH token 2" --> game2["game2"]
    end
    game1 <-- "network lan: the game's network play" --> game2
    ref["the referee<br/>(our code)"] --> game1 & game2
  end
```

| Part | Trust | Why |
|---|---|---|
| The tools on the host | trusted | our code; they handle bot packages as *data* and never import them |
| The game instances | trusted, but exposed | our game and our DLL - but they accept commands from an untrusted bot |
| The referee | trusted | our code; the only thing that reaches all instances: it sets the match up and then follows it (saves, revives, the seats' state) |
| `vncgrid` and the scoreboard | trusted, watch-only | our code, for spectators: `vncgrid` watches the instances' screens, the scoreboard reads the match's log; neither can send a game anything |
| The bots | **untrusted** | arbitrary code from the internet |

## The layers around a bot

**1. The code comes in as data.** `tools/bots.py add` downloads and unpacks - no install scripts, no dependencies, no
git hooks or submodules. Symbolic links and paths that lead out of the archive are rejected. The content's SHA-256 is
locked in `bots.lock`, and `arena.py` refuses to run a package that has changed since.

**2. The container lacks most things.** Read-only root file system; the bot package mounted read-only; a small `/tmp`
that cannot run programs; one writable directory, the seat's own `/data` (`arena/seatN/` on the host); a non-root user;
*all* capabilities dropped; `no-new-privileges`; the engine's seccomp filter; caps on memory, CPU and number of
processes (the figures: [Compose profiles](../reference/compose.md#hardening)). The image contains only Python and
`civ2bot` - no `pip`, no compiler.

**3. The network only leads to the bot's own game.** Each bot sits on its own internal network together with its game
instance. Internal networks have no way out: no internet, no DNS, no route to the host or to your home network. The
opponent's instance and bot do not even exist as names.

**4. The bot server requires a token.** Each game instance has its own random token (`docker/.env`). Even if the
networks were misconfigured one day, a bot could not control the opponent's game.

**5. The bot server only hands out what a player may see.** [Parity with a human player](parity.md) says why, and
[the trust boundary](../reference/game-internals.md#the-trust-boundary) what the server keeps back. That is the
game's anti-cheat protection, but also a smaller attack surface.

Each layer can be checked from inside a bot container: a write to `/` or `/bot`, a program run from `/tmp`, a
connection to the internet or the host, a DNS query, `CapEff` in `/proc/self/status`, and a connection to the bot
server without the token - every one must be refused.

## What remains

No sandbox is airtight. You should know this:

- **The kernel is shared.** A container is a process on the host's (or the VM's) kernel. A vulnerability in the kernel
  or the container engine can allow a breakout. *Reduce the risk:* run rootless Podman, or Docker Desktop/Podman
  machine where the containers already live in a virtual machine (as they do on macOS and Windows). Keep the engine
  up to date.
- **The bot server is written in C** and receives text from the bot. Reads are length-limited and the number of
  connections is capped, but a bug there would give code execution in the *game container*. It is also hardened (few
  capabilities, `no-new-privileges`, game files read-only), but it has an ordinary bridge network so that the noVNC
  port can be published - and thus a way out. If you do not need to watch the game you can remove the `view` network
  and the ports.
- **The bot controls the game fully** - that is the point. It can save and load files *in the game container's* game
  directory via the game's own dialogs, quit the game or simply stand still. None of that leaves the container.
- **Resources.** The caps stop a bot from starving your computer, not from wasting its half core.
- **The data directory is written by the bot.** `/data` is the one place a bot can write that outlives its container,
  and it lies on the host (`arena/seatN/`). It has no size cap, so a bot can fill the disk it lies on; and what the bot
  leaves there is the bot's. The host reads one thing from it: the log server takes in the bot's log records (its
  outbox, `log/`), and checks every line as untrusted ([The log](../guides/logging.md#where-the-records-wait)); the
  host's tools never unpickle the bot's memory. Treat the files as untrusted, as you would the bot's code.
- **noVNC and `vncgrid` have no password** but are bound to `127.0.0.1`. Do not publish them on a network. `vncgrid`
  (spectator mode) is on `view` and can reach the instances there; it only watches them, and has no token.
- **The scoreboard shows what the bots write.** It reads the match's kept log (`arena/logs/MATCH/`, mounted
  read-only) and draws each seat's statements and figures for spectators. The records come from the bots'
  sandboxes, so a bot decides the words shown on its card: they are checked for kind, cut and stripped of control
  characters, never run or followed. The scoreboard sits on an internal network of its own with `vncgrid` alone - no
  game, bot or referee, no way out, no published port, no token - and it reads no game: a spectator learns nothing
  from it that the bots did not choose to log ([Spectator mode](../spectator-mode.md#the-scoreboard)).
- **A seat for a person opens the game's own port, and only that.** `tools/arena.py start --human` publishes the
  host instance's game port (4993) on `127.0.0.1`, for your own copy of the game to join through
  ([Play against the bots yourself](../guides/play-against-the-bots.md)). The bots' containers and networks are
  the same with it as without: a bot is on its own internal network, which has no route to your computer or to
  that port's published side. What is new is that programs on your computer can reach the game's network code - 1999's,
  with no password and no encryption - in the *game container*; `--human-bind` with another address than a loopback
  one extends that to whoever reaches the address, and is yours to choose. `--human-browser` publishes no game port:
  it adds a game instance with no bot, on the game's own network and on none of the bots'.
- **The development tools are not a sandbox.** `tools/match.py` and `tools/quick.py` start game instances whose bot
  servers the host can reach, for exploring the API by hand and for the tests. They run no bot; bots run only in the arena.

## Why not ...

- **... restrict Python from the inside** (RestrictedPython, import filters, `audit hooks`)? The language is too
  dynamic; every such sandbox has been broken. The boundary must lie outside the process.
- **... WebAssembly or a bot DSL of our own?** Tighter, but then nobody can write a bot in ordinary Python with
  ordinary tools. Containers give almost the same protection at a fraction of the cost for the bot author.
- **... signed packages and a central registry?** Signatures say who wrote the code, not what it does. Locking by hash
  gives the most important thing - that everyone runs the same, reviewed code - without infrastructure to trust.
