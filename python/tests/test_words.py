"""The game's words: named in civ2bot.words (or a registered enum), and checked against the game's files."""
import ast
import unittest
from enum import Enum
from pathlib import Path

from civ2bot.words import Fit, unknown_words

LIBRARY = Path(__file__).resolve().parent.parent / "civ2bot"
#: the calls that hand the game's words to the game, or look for them in what it shows
_TAKE_WORDS = {"do", "can", "label_of", "city_button", "click_control", "control", "_wait_dialog", "wait_dialog_gone",
               "_index", "_open_file_dialog", "_pages", "_wait", "_dialog", "order_present_unit"}
_WORD_KEYWORDS = {"button", "section", "title", "menu_label"}
#: what the game builds in code, not from its files: the section "?" of such a dialog, and its titles composed of
#: words of the files ("DEFENSE MINISTER: Statistics")
_NOT_THE_FILES = {"?", "-", "DEFENSE MINISTER: Statistics"}

_FILES = """@CARAVANMENU
@title=%STRING0 Caravan Options
Help build WONDER.
Keep moving.

Build &RR Track|r
&Improve Farmland|i
Transf&orm to %STRING0|o
@title=Select Primary Target
"""


class _Line(Enum):
    FARMLAND = "Improve Farmland"
    TRANSFORM = "Transform to"
    TITLE = "Select Primary Target"


class _Wrong(Enum):
    FARMLAND = "Build Farmland"


class _Section(Enum):
    CARAVAN = "CARAVANMENU"
    MISSING = "SABOTAGELIST"


class _Phrase(Enum):
    KEEP = "keep moving"
    HELP = "Help build"


class UnknownWordsTest(unittest.TestCase):
    def test_a_word_the_files_hold_is_known(self):
        self.assertEqual(unknown_words([_FILES], [(_Line, Fit.LINE), (_Phrase, Fit.PHRASE)]), [])

    def test_a_word_the_game_never_writes_is_named(self):
        """Build Farmland: the Orders menu writes Improve Farmland, and the job was refused as not offered."""
        self.assertEqual(len(unknown_words([_FILES], [(_Wrong, Fit.LINE)])), 1)
        self.assertEqual(len(unknown_words([_FILES], [(_Section, Fit.SECTION)])), 1)

    def test_a_part_of_a_line_is_no_whole_line(self):
        self.assertEqual(len(unknown_words([_FILES], [(_Phrase, Fit.LINE)])), 2)


class NoWordsInlineTest(unittest.TestCase):
    def test_the_calls_that_take_the_game_s_words_take_them_by_name(self):
        """`p.do("Retire")` names the game's word where nobody checks it: the library takes it from civ2bot.words
        (or an enum registered there), and tools/api_test.py checks those against the game's files."""
        found = []
        for path in sorted(LIBRARY.rglob("*.py")):
            if path.relative_to(LIBRARY).parts[0] == "dev":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                values = [a for a in node.args] if name in _TAKE_WORDS else []
                values += [k.value for k in node.keywords if k.arg in _WORD_KEYWORDS]
                for v in values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value not in _NOT_THE_FILES:
                        found.append(f"{path.relative_to(LIBRARY)}:{node.lineno} {v.value!r}")
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
