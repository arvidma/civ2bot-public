"""How much of the game's GUI the reference bots have to know by name - a number that should only fall.

A bot author should need to know Civilization II (units, cities, shields, treaties), not the game's GUI: the words of
the Orders menu, or the GAME.TXT sections its dialogs are named by. The API names what it can (`UnitAction`,
`Decision.event`, `Decision.proposal`); what a bot still spells out is counted here:

  - the words of the Orders menu (`UnitAction`) and of the negotiation window's buttons and first page
    (`ParleyButton`, `ParleyAction`, and its treaties: `Treaty`) as string literals,
  - string literals compared with a dialog's `topic` or `section` (==, in, startswith).

The ceilings are what the bots need today. A change that lowers a count lowers its ceiling with it; a change that
raises one is a step back, and should name the thing in the API instead.

    tools/unit.py
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from civ2bot.diplomacy import ParleyAction, ParleyButton
from civ2bot.units import UnitAction

ROOT = Path(__file__).resolve().parents[3]
BOTS = [ROOT / "python/civ2bot/civ2bot/bots", ROOT / "python/strategist/strategist", ROOT / "bots"]
ORDER_WORDS = {a.value for a in UnitAction} | {"End Player Turn"} | {b.value for b in ParleyButton} \
    | {a.value for a in ParleyAction} | {"Cease Fire", "Peace Treaty", "Alliance"}
DIALOG_NAMES = {"topic", "section"}

ORDER_CEILING = 0
TOPIC_CEILING = 0


def _sources() -> list[Path]:
    return sorted(p for d in BOTS for p in d.rglob("*.py"))


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _is_dialog_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in DIALOG_NAMES


def order_words() -> list[tuple[str, str]]:
    return [(p.name, s) for p in _sources() for s in _strings(ast.parse(p.read_text()))
            if s in ORDER_WORDS or s.startswith("Change to")]


def topic_names() -> list[tuple[str, str]]:
    """String literals a bot compares with a dialog's topic or section."""
    out: list[tuple[str, str]] = []
    for p in _sources():
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Compare) and any(_is_dialog_name(n) for n in [node.left, *node.comparators]):
                out += [(p.name, s) for s in _strings(node)]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("startswith", "endswith") and _is_dialog_name(node.func.value):
                out += [(p.name, s) for a in node.args for s in _strings(a)]
    return out


class GuiKnowledgeTest(unittest.TestCase):
    def test_the_bots_spell_out_no_more_menu_and_button_words_than_before(self) -> None:
        found = order_words()
        self.assertLessEqual(len(found), ORDER_CEILING, found)

    def test_the_bots_name_no_more_dialog_topics_than_before(self) -> None:
        found = topic_names()
        self.assertLessEqual(len(found), TOPIC_CEILING, sorted(found))


if __name__ == "__main__":
    for name, found in (("menu and button words", order_words()), ("dialog topics", topic_names())):
        print(f"{name}: {len(found)}")
        for where, word in sorted(found):
            print(f"  {where}: {word}")
