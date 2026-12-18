"""Who rules another people, and what a tactic may expect of that ruler: the game's AI as a special case beside the
general rule for a player - a person, or a bot at the table.

A player can tell the two apart: the chat window (Chat with Kings) lists every other human people met and never the
game's AI (`Opponent`; the Strategist reads it every so often, `bot.know_players`). The user's direction (2026-12-09):
a tactic is priced by the opponent's kind, as per-kind figures rather than hard switches - and never fitted to how our
own bot plays: "the computer opponents are static targets with partly their own rules (anarchy, build speed etc), so
they may need special treatment in some cases so that the Strategist does not become easily fooled and weak against
real opponents."

So the PLAYER figures are the general ones: the game's rules as they bind a human seat, and otherwise cautious
assumptions about a capable opponent - one that kills an agent beside its city, calms a rioting city before its
second reckoning and races for space when it can. The AI's figures depart from them only where the AI is measured to
be special: a rule of its own (no Anarchy, its Democracy never falls for riots) or a fixed behaviour of a static
target (how it garrisons, how slowly it rebuys, how rarely it races) - measured in debug labs or against it in our
matches. Each figure says which. Pure.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum

from civ2bot.lobby import Difficulty


class Opponent(Enum):
    """Who rules another people, as a human player can tell: the chat window (Chat with Kings) lists every other human
    people met - a person, or a bot at the table - and never the game's AI; single player has no chat and no other
    player. The user's direction (2026-12-09): a tactic is priced per kind, a hard tag being a chance of nought."""
    AI = "ai"
    PLAYER = "player"


@dataclass(frozen=True)
class Figures:
    """What a tactic expects of a people's ruler of one kind (`FIGURES`)."""
    # --- the garrison an assault meets in a city nothing has been fought or seen in (garrison.estimate) -----------
    garrison_base: float             # defenders in any city ...
    garrison_per_size: float         # ... and one more for every so many citizens (this per citizen)
    garrison_capital: float          # ... and in the capital, more
    # --- the space race (space.unseen_landing, bot._race_gift_term) ------------------------------------------------
    ship_chance: float | None        # the chance a people with no ship seen builds one (None: the AI's by the game's
                                     # difficulty, bot.RIVAL_SHIP_CHANCE)
    launch_turns: float              # turns after the race opens (the Apollo Program) its ship is launched ...
    build_turns: float               # ... and never sooner than this many from now while none has begun one
    # --- agents at war (bot.beside_lost, bot.wall_stack_kept, operations.walk_kept) --------------------------------
    beside_lost: tuple[tuple[int, float], ...]   # (buildings standing at least, an agent's loss a turn beside the city)
    beside_riot_lost: float          # ... beside a city rioting after a sabotage
    stack_lost: float                # the chance a stack of ours beside its city at war is killed in one of its turns
    walk_lost: float                 # the chance an agent walking to its city at war is lost in each of its turns
                                     # spent within operations.WALK_DANGER tiles of the city
    riot_chance: float               # the chance a city of RIOT_SIZE+ whose mood building went is still rioting (its
                                     # price halved) when our agent asks on our next turn
    wreck_kept: float                # the chance a building our agents wrecked is still down when the purchase it
                                     # opens is made (a siege's few turns: bot.sabotage_siege_gain, riot_gain)
    # --- a Democracy's fall for riots (H170 rev 7, bot.democracy_branch) -------------------------------------------
    democracy_falls: float           # the chance a Democracy falls at one city's second riot turn
    democracy_keep: float            # the chance the city still riots at the next turn change
    thin_margin: float               # the chance its owner calms a rioting city only to the smallest margin (0-1
                                     # citizen), so that one more mood building lost sets it rioting again (rev 8)
    # --- what the ruler pays for what it builds, as a share of the rules' cost (`figures_for` sets it by level) ---
    build_share: float = 1.0
    # --- what an agent's look inside one of its cities at war finds, by the game's turn (bot.look_finds: the H170 /
    # H179 looks into a city found too dear with nothing seen inside); each (from this turn on, the chance), latest first
    look_lever: tuple[tuple[int, float], ...] = ((0, 0.5),)   # a lone mood building: a Temple, no Colosseum or
                                     # Cathedral, happy - unhappy 2 or less (one building lost tips it)
    look_court: tuple[tuple[int, float], ...] = ((0, 0.0),)   # a Courthouse (its loss cuts the price for good)
    look_walls: tuple[tuple[int, float], ...] = ((0, 1.0),)   # City Walls (one more building a random hit may take)
    # --- a landing the game announces near a city of ours ("Japanese land near Lugdunum!", H187 bot.enemy_landed) ---
    landing_reach: int = 3           # tiles from the city named within which our cities are alarmed
    # --- a peacetime tribute demand refused (bot._refusal_jumps, negotiation.refusal_jumps' floor) --------------------
    # (the people's aggression flag at least, the war refused less given within 30 turns, the same in the refusal's own
    # turn), the first entry the asker's flag reaches; none: the attitude class's figures alone
    refusal_war: tuple[tuple[int, float, float], ...] = ()


FIGURES: dict[Opponent, Figures] = {
    Opponent.AI: Figures(
        # a fixed behaviour: "the AI garrisons by size and capital" (the earlier rounds' strike records)
        garrison_base=1.0, garrison_per_size=1 / 4, garrison_capital=1.0,
        # a fixed behaviour: 309 Prince/King+ seats past t400 saw a ship from 31 % of AI peoples (by difficulty,
        # bot.RIVAL_SHIP_CHANCE); launched 7-22 turns after our first part (b629-b743), the clock's least 7
        ship_chance=None, launch_turns=14.5, build_turns=7.0,
        # fixed behaviours measured on the AI: L8b (a lone Diplomat beside an AI city at war, King and Deity), L10 (the
        # force cell), rev 5's lab (stacks killed whole 4 / 13 stack-turns), L10b (a stream from 4-6 tiles: 16 / 384
        # arrived), the pass-94 lab (sizes 5-7 rioted 3 / 3 after a mood building went, the AI calm again within 1-2
        # of its turns), the rebuilding labs (no Courthouse rebuilt 0 / 30, nothing rebought while a stream lasts)
        beside_lost=((9, 0.5), (7, 0.3), (0, 0.1)), beside_riot_lost=0.6, stack_lost=0.3, walk_lost=0.8,
        riot_chance=0.6, wreck_kept=1.0,
        # the AI's own rule: its Democracy never fell (L12 0 / 6 at the second riot turn; L5 / L9 0 / 78 runs of mood
        # sabotage), the city rioting on its own 18 / 18 - and it never passes through Anarchy
        democracy_falls=0.0, democracy_keep=0.9, thin_margin=0.0,
        # fixed behaviours measured on the AI: the second machine's L49 (1527 AI cities of size 5+ at war with a bot
        # seat in 133 bulk saves, what an investigation shows): the lone-Temple lever in 77 % of them before t200, 42 %
        # t200-350, 21 % from t350; a Courthouse in none before t200, 10 %, 42 %; City Walls 5 %, 53 %, 82 %
        look_lever=((350, 0.21), (200, 0.42), (0, 0.77)), look_court=((350, 0.42), (200, 0.10), (0, 0.0)),
        look_walls=((350, 0.82), (200, 0.53), (0, 0.05)),
        # a fixed behaviour: the AI takes the city it lands near or one beside it (206 AI landings in 32 bulk / bench
        # seat-runs: a city of ours lost within 4 turns at 0 tiles after 13, at 1-2 after 2, at 3 after none)
        landing_reach=2,
        # a fixed behaviour (pass 142, the second machine's L61): an AI's tribute demand at peace is a threat it carries
        # out - over 67 bulk / bench / reprise matches' logs (notes: l61_reader) a refusal brought its war the same turn
        # 16 / 30 (aggressive 0 or 1: 12 / 18, rational -1: 4 / 12), a payment 2 / 60; within 30 turns 12 / 19 against
        # 15 / 46 (0 or 1: 11 / 15 against 15 / 36; -1: 1 / 4 against 0 / 10) - at every attitude class (warm 9 / 22,
        # cool 6 / 6), where the classes' figures (decision 28: warm 0.00 / 0.015) had priced bk1210w3's refused 200
        # gold at "risks 0.00" before the Japanese took three cities. The leader table's flag is the rules' (RULES.TXT
        # @LEADERS), what the AI plays the people by. A tribute only: its refused advances brought war at once
        # 141 / 1417
        refusal_war=((0, 0.30, 0.65), (-1, 0.25, 0.25))),
    Opponent.PLAYER: Figures(
        # cautious: a capable player garrisons a city by the threat it sees, not by its size - one defender more than
        # the AI's in any city, and the capital's more kept
        garrison_base=2.0, garrison_per_size=1 / 4, garrison_capital=1.0,
        # cautious: a player builds a ship whenever the race can be won, and as soon as it may - the AI's clock, the
        # quickest measured (a human seat has no difficulty bonus to build faster, so this errs early)
        ship_chance=1.0, launch_turns=14.5, build_turns=7.0,
        # cautious: an enemy agent beside a city is killed by any attacker in reach, whatever the city's size; a stack
        # beside it is attacked where it can be beaten (more often than the AI's 0.3); the walk as the AI's (already
        # 0.8 a turn)
        beside_lost=((0, 0.9),), beside_riot_lost=0.9, stack_lost=0.5, walk_lost=0.8,
        # the game's rules, as for the AI (the second machine's L15, two human seats, King and Deity): the victim's turn
        # begins with its cities' reckoning, so a wrecked city's first disorder comes before its owner can calm it (8 / 8)
        # - the riot is decided by the citizens' counts, as the AI's; and a building bought back appears only at the
        # owner's next reckoning, after our next move - nothing is back before the purchase a wreck opens
        riot_chance=0.6, wreck_kept=1.0,
        # the game's rule for a human seat (L12: a Democracy played by a person or a bot fell at one city's second turn
        # of disorder 6 / 6, then ~5 turns of Anarchy); but before the second reckoning a player can calm the city -
        # L15: luxuries raised prevented the fall 2 / 2 at King (none 2 / 2 fell): cautious, the second riot at no more
        # than an even chance, never a collapse counted on from one round of sabotage. L23 / L23b's controls: a player
        # calmed the city before its second reckoning 6 / 6 (luxuries or entertainers) - cautious, a quarter kept
        # rioting. But the player calmed only to the smallest margin, 7 / 7 (L23 / L23b): a second round of sabotage
        # set it rioting again and the Democracy fell (bot.democracy_rounds); cautious, three in four - a player who
        # keeps a margin of two or more was not measured. L26 (a player who keeps happy - unhappy at 2 or more by
        # luxuries, one Spy a round): rounds 2 and 3 set nothing rioting, the Democracy held at the cost of a luxury
        # step or two - cautious, an even chance that a player calms only to the smallest margin
        democracy_falls=1.0, democracy_keep=0.25, thin_margin=0.5,
        # cautious, not measured: a capable player keeps a margin or a second mood building in a city at war - the
        # lever found at an even chance or less, below every era of the AI's; no Courthouse counted on (the cut it
        # would open is not priced); City Walls taken to stand (a random hit the likelier to miss the lever)
        look_lever=((0, 0.5),), look_court=((0, 0.0),), look_walls=((0, 1.0),),
        # cautious, not measured: a player's landing party may march on any city a few tiles inland
        landing_reach=3,
        # a player keeps no leader table's temperament and a demand from one is not the AI's audience: the attitude
        # class's figures (decision 28) stand, with no floor fitted to the AI
        refusal_war=()),
}


def refusal_floor(table: tuple[tuple[int, float, float], ...], aggressive: int) -> tuple[float, float]:
    """The least (averts, at once) a refused peacetime tribute demand adds by the asker's aggression flag
    (`Figures.refusal_war`: the first entry whose flag `aggressive` reaches, the last where none does); (0, 0) where
    the kind has none."""
    if not table:
        return (0.0, 0.0)
    row = next((r for r in table if aggressive >= r[0]), table[-1])
    return (row[1], row[2])


def by_turn(table: tuple[tuple[int, float], ...], turn: int) -> float:
    """A by-turn figure (`Figures.look_lever` ...): the chance of the first entry whose turn `turn` has reached."""
    return next((chance for start, chance in table if turn >= start), table[-1][1])


# The game's difficulty binds the kinds differently (the second machine's L14, 2026-12-09):
# (d) its contentment penalty binds player seats only: the AI's cities at Deity were as content as at King (0 cities in
#     disorder), a player's at Deity about one content citizen nearer disorder (-17 happy, +6 unhappy over 15 cities,
#     2 in disorder; one position, 15 paired cities). So a player's city whose mood building went riots the likelier the
#     higher the level - the AI's riot chance does not move with it. King is the measured base (no gap there);
#     Emperor is put halfway (not measured).
PLAYER_RIOT_MORE: dict[Difficulty, float] = {Difficulty.EMPEROR: 0.1, Difficulty.DEITY: 0.2}
# (e) the AI builds cheaper at Deity: 63 cities a level, the AI completed its build at about 0.8 of the rules' cost
#     (Stock Exchange 130 / 160, Aqueduct 66 / 80, Hydro Plant 184 / 240, Mech. Inf. 44 / 50, Factory 146 / 200), at
#     King 0 of 51 below the rules' cost; a human seat (a bot's too) pays the rules' cost at every level. Emperor 0.9
#     (L21: a shield row of 10 / 9 / 8 at King / Emperor / Deity); the levels below King as King. Used where the AI's
#     building pace matters: its ship's clock (space.unseen_landing) and how fast a city adds defenders
#     (garrison.estimate). Not used: L16 / L21's research cost (King 1.0, Emperor 0.91, Deity 0.85, the tech leader
#     none) and building upkeep (~0.55 of the rules' gold) - no estimate of a rival's research pace or treasury is
#     made that they would move.
AI_BUILD_SHARE: dict[Difficulty, float] = {Difficulty.EMPEROR: 0.9, Difficulty.DEITY: 0.8}


def figures_for(kind: Opponent, level: int = -1) -> Figures:
    """What a tactic expects of a ruler of `kind` in a game at difficulty `level` (the Game Profile's, as an index
    of lobby.Difficulty; -1 unknown: the base figures): a player's cities riot the likelier at the high levels (the
    contentment penalty binds them alone), the AI builds below the rules' cost there."""
    base = FIGURES[kind]
    if not 0 <= level < len(Difficulty):
        return base
    at = list(Difficulty)[level]
    if kind is Opponent.PLAYER:
        more = PLAYER_RIOT_MORE.get(at, 0.0)
        # (the second riot turn is the owner's to calm - L15 - so democracy_keep does not move with the level)
        return replace(base, riot_chance=min(1.0, base.riot_chance + more)) if more else base
    share = AI_BUILD_SHARE.get(at, 1.0)
    return replace(base, build_share=share) if share != 1.0 else base
