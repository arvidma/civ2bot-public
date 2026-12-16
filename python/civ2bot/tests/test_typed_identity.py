"""The bots tell peoples, cities and unit kinds apart by the objects the API gives them, never by their names.

A tribe's name may be blank (the game allows it) or given twice, a city's name is given twice once the game runs out
of them, and a unit kind's name is a word of the rules: the bot's logic compares `People`, positions and `UnitType`s.
Names stay in log lines and chat. This lint reads every module of the bots (`BOTS`) and fails on a comparison
(`==`, `!=`, `in`, `not in`) that has a name on either side - `x.name`, `x.plural`, `x.adjective`, `x.leader`, the
same with `.lower()` / `.strip()`, or a collection built of them."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
#: the bots' sources read (the library's example bots and the Strategist's package) → the prefix their modules are
#: named with below
BOTS = {ROOT / "python/civ2bot/civ2bot/bots": "", ROOT / "python/strategist/strategist": "strategist/"}
NAMES = {"name", "plural", "adjective", "leader"}
WORD_CALLS = {"lower", "upper", "strip", "casefold", "title", "rstrip", "lstrip"}
#: (module as named from BOTS, the enclosing function, why): the comparisons that are not identities
ALLOWED = {
    # a dataclass Field's own name, not a game's
    ("strategist/bot.py", "recalled_needs", "dataclasses.Field.name"),
    # the first name of a people's list in the game's CITY.TXT (berserk.CAPITALS) against the names of that one
    # owner's cities: knowledge of the game's text, as a player reads it on the map; no identity is taken from it
    ("strategist/berserk.py", "capital_of", "CITY.TXT's first city"),
}


def _is_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in NAMES
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in WORD_CALLS:
        return _is_name(node.func.value)
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        return any(_is_name(e) for e in node.elts)
    if isinstance(node, (ast.SetComp, ast.ListComp, ast.GeneratorExp)):
        return _is_name(node.elt)
    return False


def _in_words(parents: list[ast.AST]) -> bool:
    """Inside an f-string or a call that writes words (the log, chat): not logic."""
    for p in parents:
        if isinstance(p, ast.JoinedStr):
            return True
        if isinstance(p, ast.Call) and isinstance(p.func, ast.Attribute) and (
                p.func.attr in {"info", "debug", "warning", "error", "important", "say", "chat"}):
            return True
    return False


def name_comparisons(source: str) -> list[tuple[int, str, str]]:
    """(line, enclosing function, source text) of each comparison by name in a module's source."""
    tree = ast.parse(source)
    found: list[tuple[int, str, str]] = []

    def visit(node: ast.AST, parents: list[ast.AST], function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Compare) and not _in_words(parents) and any(
                isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops) and (
                _is_name(node.left) or any(_is_name(c) for c in node.comparators)):
            found.append((node.lineno, function, ast.get_source_segment(source, node) or ""))
        for child in ast.iter_child_nodes(node):
            visit(child, parents + [node], function)

    visit(tree, [], "")
    return found


class TypedIdentityTest(unittest.TestCase):
    def test_the_lint_finds_comparisons_by_name(self) -> None:
        source = ("def f(a, b, kinds, log):\n"
                  "    x = a.plural == b.plural\n"
                  "    y = a.kind.name.lower() != 'diplomat'\n"
                  "    z = a.name in {c.name for c in kinds}\n"
                  "    w = a.people == b.people\n"
                  "    log.info(f'{a.name == b.name}', same=a.name == b.name)\n")
        self.assertEqual([line for line, _, _ in name_comparisons(source)], [2, 3, 4])

    def test_the_bots_compare_objects_not_names(self) -> None:
        allowed = {(m, f) for m, f, _ in ALLOWED}
        seen: set[tuple[str, str]] = set()
        offenders = []
        for path, module in sorted((p, prefix + p.relative_to(root).as_posix())
                                   for root, prefix in BOTS.items() for p in root.rglob("*.py")):
            for line, function, text in name_comparisons(path.read_text(encoding="utf-8")):
                if (module, function) in allowed:
                    seen.add((module, function))
                    continue
                offenders.append(f"{module}:{line} ({function}): {text}")
        self.assertEqual(offenders, [], "compare the API's objects (People, a position, UnitType), not their names")
        self.assertEqual(allowed - seen, set(), "an allowance no longer needed")


if __name__ == "__main__":
    unittest.main()
