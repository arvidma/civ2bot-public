"""Bot API for Civilization II MGE.

`Player` is the entry point. The domains (docs/api-design.md) are reached as attributes:

    p.world       map, units, cities, other powers                (world.py)
    p.turn        what the game is waiting for; hand over the turn (turn.py)
    p.decisions   the game's questions and the player's answers   (decisions.py)
    p.units       the unit waiting for orders: moves and orders   (units.py)
    p.cities      citizens and land: evaluate/commit/survey        (city.py)
    p.production  the city's build: build list, change, buy       (production.py)
    p.realm       treasury and rates: budget/evaluate/commit       (realm.py)
    p.chat        Chat with Kings in network games                 (chat.py)
    p.lobby       the main menu: new game with GameSetup           (lobby.py)
    p.advisors    City Status, Defense Minister, Trade Advisor     (advisors.py)
    p.science     the Science Advisor: report, research goal       (science.py)
    p.diplomacy   Foreign Minister, intelligence, audiences        (diplomacy.py)

Beneath the domains lies the general layer in Player (menus, dialogs, windows, clicks) and
PlayerView (what the player can see). civ2bot.raw is unfiltered memory access for development.
"""
import os

if os.environ.get("CIV2BOT_COVERAGE"):       # before the modules below, so that their functions are seen too
    from . import coverage
    coverage.start(os.environ["CIV2BOT_COVERAGE"])

from .client import Civ2Client, Civ2Error

# The library writes its log through civ2bot.logs: in a match to the seat's outbox, otherwise to stderr.

__version__ = "0.10.0"         # the library's version; the bot packages' API version is in botkit.API_VERSION
from .plans import CityGone, NotActivated, NotBeside, Outcome, PlanRejected, Progress, StaleSnapshot
from .player import Action, CityScreen, Control, Dialog, GameWindow, Player
from .view import ForeignCiv, ForeignUnit, GameInfo, KnownCity, KnownTile, PlayerView

__all__ = ["Civ2Client", "Civ2Error", "Player", "Outcome", "Progress", "PlanRejected", "NotActivated", "NotBeside", "StaleSnapshot", "CityGone",
           "Action", "Dialog", "GameWindow", "Control", "CityScreen",
           "PlayerView", "GameInfo", "ForeignUnit", "KnownCity", "ForeignCiv", "KnownTile"]
