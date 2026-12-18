"""The library's refusals are told apart by their types, never by their words."""
import ast
import unittest
from pathlib import Path

from civ2bot.client import Civ2Error, QuestionPending
from civ2bot.plans import DecisionPending, NotActivated, NotPickable, PlanRejected

LIBRARY = Path(__file__).resolve().parent.parent / "civ2bot"
_SEARCHES = ("search", "match", "fullmatch", "startswith", "endswith", "find")


class ErrorTypesTest(unittest.TestCase):
    def test_a_pending_decision_is_both_a_refusal_and_a_question(self):
        """Callers that catch either - a refused plan, or an operation that met the game's question - still catch it."""
        e = DecisionPending("the game is waiting for a decision")
        self.assertIsInstance(e, PlanRejected)
        self.assertIsInstance(e, QuestionPending)
        self.assertIsInstance(e, Civ2Error)

    def test_a_unit_that_cannot_be_picked_was_not_activated(self):
        self.assertTrue(issubclass(NotPickable, NotActivated))

    def test_no_bot_reads_an_error_by_its_words(self):
        """`"waiting for" in str(e)` broke whenever a message was reworded: the bots and the bot kit catch by type.
        A `str(name)` in a comparison or a text search is refused; in a log line it is the text, and fine."""
        found = []
        for path in [LIBRARY / "botkit.py", *sorted((LIBRARY / "bots").rglob("*.py"))]:
            for node in ast.walk(ast.parse(path.read_text())):
                searching = isinstance(node, ast.Compare) or (
                    isinstance(node, ast.Call) and getattr(node.func, "attr", "") in _SEARCHES)
                if searching and any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == "str" and n.args
                                     and isinstance(n.args[0], ast.Name) for n in ast.walk(node)):
                    found.append(f"{path.relative_to(LIBRARY)}:{node.lineno}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
