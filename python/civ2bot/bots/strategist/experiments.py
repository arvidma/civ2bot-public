"""The Strategist's open experiments: changes played in some matches and not in others, so that their effect can be
read from the matches' logs.

An experiment is a line in `Experiment`: its name and the environment variable that sets its arm - "on", "off", or
"ab" (the default), which draws the arm from the match's salt (SALT_ENV, a value whoever starts the match gives every
seat of it): every seat of a match plays the same arm, matches split evenly, and each experiment splits them its own
way. Without a salt - a bot run by hand, a test - every experiment is on: the Strategist as it is written. An
experiment in UNDRAWN is not drawn: it plays its own default unless its variable says otherwise.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

SALT_ENV = "CIV2BOT_AB_SALT"     # the match's salt: the same in every seat of a match, another in the next match


class Experiment(Enum):
    """An open experiment → the environment variable that sets its arm."""
    H128 = "CIV2BOT_CARAVAN_RESEARCH"    # a caravan's payment counted as research too (trade.worth's beakers)
    H129 = "CIV2BOT_RAPTURE_WORKS"       # a celebration's growers read by the works each city has (rapture.gate)
    H130 = "CIV2BOT_SETTLER_SITE"        # a settler priced by the site it would be sent to (broker, Needs.open_sites)
    H131 = "CIV2BOT_RAPTURE_GOVERNMENT"  # celebration growth in the choice of a government (government.celebrations)
    H132 = "CIV2BOT_AGENT_EXPLORERS"     # agents explore the land, the need met by one that explores for good (allocate)
    H133 = "CIV2BOT_FOOD_CITIZEN"        # a food priced at the citizen it grows, as a worker's citizen is (growth_worth)
    H134 = "CIV2BOT_MONARCHY_FIRST"      # the scout's Writing boost at most the first government's under despotism


# experiments whose arm is not drawn: what each plays where its variable says nothing ("on" / "off" set it). H134 is
# the user's controlled test on same-world pairs (Writing or Monarchy first) - no cap until it says which is better
UNDRAWN: Mapping[Experiment, str] = {Experiment.H134: "off"}
WRITTEN = frozenset(e for e in Experiment if UNDRAWN.get(e, "on") == "on")   # what plays without a salt or a setting


def experiment_salt(name: str, salt: str) -> int:
    """The experiment's own draw from the match's salt: a number that is the same in every seat of the match and
    unrelated between experiments."""
    return int.from_bytes(hashlib.sha256(f"{name}:{salt}".encode()).digest()[:8], "big")


def arm_of(e: Experiment, environ: Mapping[str, str]) -> bool:
    """Whether the experiment is on with these settings: as its variable says, and by the match's salt where it
    says "ab" or nothing."""
    said = environ.get(e.value, UNDRAWN.get(e, "ab")).strip().lower()
    if said in ("on", "off"):
        return said == "on"
    salt = environ.get(SALT_ENV, "")
    if e in UNDRAWN:
        return UNDRAWN[e] == "on"
    return not salt or experiment_salt(e.name, salt) % 2 == 0


@dataclass(frozen=True)
class Arms:
    """The arm of every open experiment, as this seat plays them."""
    on: frozenset[Experiment] = WRITTEN

    def plays(self, e: Experiment) -> bool:
        return e in self.on

    def lines(self) -> tuple[tuple[Experiment, str], ...]:
        """Each experiment with its arm in words, for the log."""
        return tuple((e, "on" if e in self.on else "off") for e in Experiment)


def arms(environ: Mapping[str, str]) -> Arms:
    """The arms these settings give."""
    return Arms(frozenset(e for e in Experiment if arm_of(e, environ)))
