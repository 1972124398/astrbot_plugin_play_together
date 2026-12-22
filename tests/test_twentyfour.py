"""Tests for 24 点: exact solver, safe parser, guaranteed deals, hints and rules.

Run from the repository root:
    python -m unittest discover -s tests -p "test_twentyfour.py" -q
"""

import copy
import json
import random
import re
import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game
from astrbot_plugin_play_together.twentyfour import (
    CARD_COUNT,
    FALLBACK_DEALS,
    MAX_BEST_ATTEMPTS,
    MAX_CARD,
    MAX_EXPRESSION_LENGTH,
    MAX_PAYLOAD_LENGTH,
    MIN_BEST_ATTEMPTS,
    MIN_CARD,
    TARGET,
    ExpressionError,
    TwentyFourGame,
    check_expression,
    evaluate_expression,
    extract_expression,
    first_steps,
    hint_text,
    parse_expression,
    solve_24,
    solve_values,
)

PUBLIC_KEYS = {
    "cards", "attempts", "hint", "status", "solved", "expression",
    "best_attempts", "new_best", "max_length",
}
DATA_KEYS = {
    "cards", "attempts", "hint", "hint_count", "solved", "status",
    "expression", "best_attempts", "new_best",
}
ALLOWED_SOLUTION_CHARS = re.compile(r"^[0-9+\-×÷() ]+$")
HINT_PATTERN = re.compile(
    r"^第一步可以先算 (\d+) ([+\-×÷]) (\d+) = (-?\d+(?:/\d+)?)，"
    r"把 (-?\d+(?:/\d+)?) 当作一张新牌，再和剩下的 ([\d、]+) 一起凑出 24。$"
)
OP_FUNCTIONS = {
    "+": lambda left, right: left + right,
    "-": lambda left, right: left - right,
    "×": lambda left, right: left * right,
    "÷": lambda left, right: left / right,
}
SYMBOL_FOR_OP = {"+": "+", "-": "-", "*": "×", "/": "÷"}


class ScriptedRng:
    """Seeds the dealer with a fixed sequence of cards, then behaves randomly."""

    def __init__(self, cards, seed=0):
        self.cards = list(cards)
        self.fallback = random.Random(seed)

    def randint(self, low, high):
        if self.cards:
            value = self.cards.pop(0)
            if not low <= value <= high:
                raise AssertionError(f"scripted card {value} out of range {low}..{high}")
            return value
        return self.fallback.randint(low, high)


class ConstantRng:
    """A pathological rng that only ever deals unsolvable [1,1,1,1] hands."""

    def __init__(self, value=1):
        self.value = value
        self.calls = 0

    def randint(self, low, high):
        self.calls += 1
        return self.value


class ProbeRng:
    """Records every randint call; used to prove candidate rejection sampling."""

    def __init__(self, seed):
        self.inner = random.Random(seed)
        self.calls = []

    def randint(self, low, high):
        value = self.inner.randint(low, high)
        self.calls.append((low, high, value))
        return value


def wrong_expression(cards):
    """A legal expression over exactly these cards whose value is not 24."""
    a, b, c, d = cards
    candidates = (
        f"{a}+{b}+{c}+{d}",
        f"{a}*{b}+{c}-{d}",
        f"{a}*{b}*{c}+{d}",
        f"({a}+{b})*({c}+{d})",
        f"{a}*{b}*{c}*{d}",
        f"{a}+{b}*{c}+{d}",
        f"({a}-{b})*({c}+{d})",
    )
    for expression in candidates:
        if evaluate_expression(expression) != TARGET:
            return expression
    raise AssertionError(f"no wrong expression found for {cards}")


class SolverTests(unittest.TestCase):
    def test_known_solvable_hands_have_solutions(self):
        for cards in ((1, 2, 3, 4), (6, 4, 3, 2), (2, 3, 4, 6), (3, 3, 8, 8),
                      (1, 3, 4, 6), (1, 5, 5, 5), (4, 6, 7, 8), (13, 1, 3, 1)):
            with self.subTest(cards=cards):
                solutions = solve_24(cards)
                self.assertTrue(solutions, f"{cards} should be solvable")
                self.assertTrue(solve_values(cards, target=24, limit=1))
                self.assertEqual(sorted(solutions), solutions)

    def test_known_unsolvable_hands_have_no_solutions(self):
        for cards in ((1, 1, 1, 1), (1, 1, 1, 2), (1, 1, 2, 2), (1, 1, 1, 3),
                      (1, 1, 1, 4), (1, 1, 1, 5)):
            with self.subTest(cards=cards):
                self.assertEqual(solve_24(cards), [])
                self.assertEqual(solve_values(cards, target=24), [])

    def test_fractional_intermediate_values_are_handled(self):
        # 3,3,8,8 can only reach 24 through 8/3 and 8/(3-8/3).
        solutions = solve_24([3, 3, 8, 8])
        self.assertTrue(solutions)
        self.assertTrue(any("÷" in expression for expression in solutions), solutions)
        for expression in solutions:
            self.assertEqual(evaluate_expression(expression), TARGET)
            self.assertEqual(sorted(int(token) for token in re.findall(r"\d+", expression)),
                             [3, 3, 8, 8])
        # 1,3,4,6 needs 3/4 inside 6/(1-3/4); 1,5,5,5 needs 1/5.
        for cards, marker in (((1, 3, 4, 6), "÷"), ((1, 5, 5, 5), "÷")):
            found = solve_24(cards)
            self.assertTrue(found)
            self.assertTrue(any(marker in expression for expression in found))
            self.assertTrue(all(evaluate_expression(expression) == 24 for expression in found))
        self.assertEqual(evaluate_expression("8/(3-8/3)"), Fraction(24))
        self.assertEqual(evaluate_expression("6/(1-3/4)"), Fraction(24))
        self.assertEqual(evaluate_expression("5*(5-1/5)"), Fraction(24))
        # A remainder after a fractional first step is solved exactly too.
        self.assertTrue(solve_values([Fraction(8, 3), 3, 8], target=24, limit=1))

    def test_every_returned_solution_is_exact_and_uses_each_card_once(self):
        hands = ((1, 2, 3, 4), (2, 3, 4, 6), (1, 5, 5, 5), (3, 3, 8, 8),
                 (1, 3, 4, 6), (4, 6, 7, 8), (6, 6, 6, 6), (13, 12, 11, 10),
                 (13, 13, 13, 13))
        for cards in hands:
            solutions = solve_24(cards)
            with self.subTest(cards=cards, count=len(solutions)):
                self.assertEqual(len(solutions), len(set(solutions)))
                if not solutions:
                    continue
                for expression in solutions:
                    self.assertRegex(expression, ALLOWED_SOLUTION_CHARS)
                    parsed = parse_expression(expression)
                    self.assertEqual(sorted(parsed.numbers), sorted(cards), expression)
                    self.assertEqual(parsed.value, TARGET, expression)
                    self.assertEqual(evaluate_expression(expression), 24, expression)

    def test_solution_limit_and_invalid_solver_inputs(self):
        cards = (1, 2, 3, 4)
        every = solve_24(cards)
        self.assertGreater(len(every), 4)
        for limit in (1, 2, 3, len(every)):
            self.assertEqual(len(solve_24(cards, limit=limit)), limit)
        self.assertEqual(solve_24(cards, limit=10_000), every)
        # Limit 0/False/None mean "no cap" rather than an empty answer.
        self.assertEqual(solve_24(cards, limit=0), every)
        self.assertEqual(solve_24(cards, limit=False), every)
        for bad in (None, "1234", [1, 2, 3], [1, 2, 3, 4, 5], [1, 2, 3, 14], [0, 2, 3, 4],
                    [1, 2, 3, True], [1, 2, 3, 4.0], ["1", "2", "3", "4"], {}, 1234):
            with self.subTest(bad=bad):
                self.assertEqual(solve_24(bad), [])

    def test_generic_and_explicit_solvers_agree_on_random_hands(self):
        rng = random.Random(24_2026)
        for _ in range(60):
            cards = tuple(rng.randint(1, 13) for _ in range(4))
            explicit = bool(solve_24(cards, limit=1))
            generic = bool(solve_values(cards, target=24, limit=1))
            self.assertEqual(explicit, generic, cards)
            if explicit:
                # Both solvers must produce re-parseable, exact witnesses.
                for expression in (solve_24(cards, limit=1)[0], solve_values(cards, limit=1)[0]):
                    self.assertEqual(parse_expression(expression).value, TARGET)
                    self.assertEqual(sorted(parse_expression(expression).numbers), sorted(cards))

    def test_fallback_deals_are_all_solvable(self):
        self.assertGreaterEqual(len(FALLBACK_DEALS), 3)
        for cards in FALLBACK_DEALS:
            with self.subTest(cards=cards):
                self.assertEqual(len(cards), 4)
                self.assertEqual(len(solve_24(cards, limit=1)), 1)
                self.assertTrue(solve_values(cards, target=24, limit=1))


class ParserTests(unittest.TestCase):
    def test_precedence_associativity_and_exact_fractions(self):
        cases = {
            "1+2*3": Fraction(7),
            "(1+2)*3": Fraction(9),
            "2+3*4": Fraction(14),
            "2*3+4": Fraction(10),
            "2*(3+4)": Fraction(14),
            "10-3-2": Fraction(5),
            "10-(3-2)": Fraction(9),
            "8/4/2": Fraction(1),
            "8/(4/2)": Fraction(4),
            "8/4*2": Fraction(4),
            "3-8": Fraction(-5),
            "8/(3-8/3)": Fraction(24),
            "6/(1-3/4)": Fraction(24),
            "5*(5-1/5)": Fraction(24),
            "1/3+1/6": Fraction(1, 2),
            "2/3*3/4": Fraction(1, 2),
            "((((6))))": Fraction(6),
            "  6 * 4 * ( 3 - 2 )  ": Fraction(24),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(evaluate_expression(text), expected)
                self.assertEqual(parse_expression(text).value, expected)

    def test_unicode_operators_and_whitespace(self):
        self.assertEqual(evaluate_expression("6 × 4 × (3 - 2)"), 24)
        self.assertEqual(evaluate_expression("8 ÷ (3 - 8 ÷ 3)"), 24)
        self.assertEqual(evaluate_expression("\t6\n*\r4*(3-2) "), 24)
        self.assertEqual(parse_expression("6 × 4 × (3 - 2)").numbers, (6, 4, 3, 2))
        self.assertEqual(parse_expression("6*4*(3-2)").numbers, (6, 4, 3, 2))
        self.assertEqual(parse_expression("13-1").numbers, (13, 1))
        self.assertEqual(parse_expression("12 + 3").numbers, (12, 3))

    def test_bad_characters_and_lookalikes_are_rejected_safely(self):
        bad = [
            "abc", "6+4+3+2=24", "6^4+3+2", "6.0+4+3+2", "6,4,3,2", "6%4+3+2",
            "6**4+3+2", "6+4+3+2;", "6+4+3+2/", "6+4+3+2\\", "6+4+3+2$", "6e2",
            "6−4+3+2", "6＋4+3+2", "（6+4）*3-2", "6：4", "__import__('os')",
            "eval('6*4*(3-2)')", "6+4;3+2", "6`4", "6&4", "6|4", "6~4",
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(ExpressionError) as caught:
                    parse_expression(text)
                self.assertTrue(str(caught.exception).strip())
                self.assertIn(caught.exception.code, {"character", "syntax", "number"})

    def test_syntax_errors_are_friendly_and_bounded(self):
        bad = [
            "", "   ", "\n\t", "()", "(6+4", "6+4)", "6+", "6*", "*6+4", "6+*4",
            "6 4+3-2", "6(4+3)+2", "(6+4)(3+2)", "6+4+", "((6+4)", "6+4+3+2)",
            "(6+4))*(3-2)", "6/(3-3)", "1/(2-2)", "0/0", "6/-4", "-6+4+3-2",
            "(-6)+4+3-2", "(6+)", "+6+4+3-2", "6++4+3+2", "6**4+3+2", "6//2",
            "06+4+3+2", "6+04+3+2", "6+4+3+2.0",
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(ExpressionError) as caught:
                    evaluate_expression(text)
                self.assertIsInstance(caught.exception, ValueError)
                self.assertTrue(str(caught.exception).strip())

    def test_division_by_zero_is_reported_as_such(self):
        for text in ("6/(3-3)", "8/(3-8/3-1/3)", "0/0", "1/(2-2)*3+4"):
            with self.subTest(text=text):
                with self.assertRaises(ExpressionError) as caught:
                    evaluate_expression(text)
                self.assertEqual(caught.exception.code, "divide_by_zero")
                self.assertIn("0", caught.exception.message)
        # Unbalanced parens or a zero denominator hidden behind a syntax error
        # must still be rejected without raising anything other than our error.
        self.assertEqual(evaluate_expression("8/(4-2)/2"), Fraction(2))

    def test_length_limits_and_big_number_safety(self):
        too_long = "1+" * 32 + "1"  # 65 characters
        self.assertEqual(len(too_long), MAX_EXPRESSION_LENGTH + 1)
        with self.assertRaises(ExpressionError) as caught:
            evaluate_expression(too_long)
        self.assertEqual(caught.exception.code, "too_long")
        # 63 characters is within the limit and evaluates exactly.
        accepted = "1+" * 31 + "1"
        self.assertLessEqual(len(accepted), MAX_EXPRESSION_LENGTH)
        self.assertEqual(evaluate_expression(accepted), 32)
        # 64-char expression with allowed padding is accepted.
        padded = " " + "1+" * 31 + "1"
        self.assertEqual(len(padded), MAX_EXPRESSION_LENGTH)
        self.assertEqual(evaluate_expression(padded), 32)
        # Very large integers (60 digits) are handled as exact Fractions.
        huge = int("9" * 60)
        self.assertEqual(evaluate_expression("9" * 60), Fraction(huge))

    def test_non_string_inputs_raise_expression_error_not_type_error(self):
        for bad in (None, 24, 24.0, True, ["6*4*(3-2)"], ("6+4+3+2",), {"expression": "6+4+3+2"}):
            with self.subTest(bad=bad):
                with self.assertRaises(ExpressionError):
                    parse_expression(bad)
                with self.assertRaises(ExpressionError):
                    evaluate_expression(bad)

    def test_expression_error_is_a_value_error(self):
        self.assertTrue(issubclass(ExpressionError, ValueError))
        with self.assertRaises(ValueError):
            evaluate_expression("nope")


class CheckExpressionTests(unittest.TestCase):
    def test_valid_expressions_use_every_card_exactly_once(self):
        checked = check_expression("6*4*(3-2)", [6, 4, 3, 2])
        self.assertEqual(checked.value, Fraction(24))
        self.assertEqual(checked.display, "6×4×(3-2)")
        self.assertEqual(checked.numbers, (6, 4, 3, 2))
        self.assertEqual(check_expression(" 6 * 4 * ( 3 - 2 ) ", [2, 3, 4, 6]).display,
                         "6×4×(3-2)")
        self.assertEqual(check_expression("(8-2)*(5-1)", [8, 2, 5, 1]).value, 24)
        self.assertEqual(check_expression("(13-1)*(3-1)", [13, 1, 3, 1]).value, 24)
        self.assertEqual(check_expression("(8-2)*(5-1)", [8, 2, 5, 1]).display,
                         "(8-2)×(5-1)")
        self.assertEqual(check_expression("8/(3-8/3)", [3, 3, 8, 8]).display,
                         "8÷(3-8÷3)")
        # Every permutation of the cards is accepted when the expression uses
        # the same multiset.
        self.assertEqual(check_expression("2*(3+4)+6", [6, 4, 3, 2]).value, 20)

    def test_concatenated_digits_are_not_split_into_cards(self):
        for text, expected_snippet in (
            ("12+3+4", "不能把 1 和 2 拼成 12"),
            ("1+23+4", "不能把 2 和 3 拼成 23"),
            ("1+2+34", "不能把 3 和 4 拼成 34"),
            ("1+2+3+41", "不能把 4 和 1 拼成 41"),  # 4 and 1 are both on the board
        ):
            cards = [1, 2, 3, 4]
            with self.subTest(text=text):
                with self.assertRaises(ExpressionError) as caught:
                    check_expression(text, cards)
                self.assertEqual(caught.exception.code, "cards")
                self.assertIn(expected_snippet, caught.exception.message)

    def test_digit_concatenation_where_whole_number_is_a_card(self):
        # 12 is a real card, so [12, 3, 4, 5] may legitimately use 12 once.
        checked = check_expression("12+3+4+5", [12, 3, 4, 5])
        self.assertEqual(checked.value, 24)
        self.assertEqual(checked.value, TARGET)
        with self.assertRaises(ExpressionError) as caught:
            check_expression("12+34+5", [12, 3, 4, 5])
        self.assertIn("数字 34 不是牌面上的牌", caught.exception.message)

    def test_missing_duplicate_and_foreign_numbers_are_explained(self):
        cards = [6, 4, 3, 2]
        cases = (
            ("6*4*3", ["2 还没用到"]),
            ("6*6*4*2", ["数字 6 用了 2 次", "3 还没用到"]),
            ("7+6+4+3", ["数字 7 不是牌面上的牌", "2 还没用到"]),
            ("6+4+3+2+1", ["数字 1 不是牌面上的牌"]),
            ("64+3*2", ["数字 64 不是牌面上的牌"]),
            ("0+6+4+3", ["数字 0 不是牌面上的牌"]),
            ("6+4+3+2+2", ["数字 2 用了 2 次"]),
        )
        for text, snippets in cases:
            with self.subTest(text=text):
                with self.assertRaises(ExpressionError) as caught:
                    check_expression(text, cards)
                self.assertEqual(caught.exception.code, "cards")
                for snippet in snippets:
                    self.assertIn(snippet, caught.exception.message)

    def test_legal_but_wrong_results_are_returned_exactly(self):
        checked = check_expression("6+4+3+2", [6, 4, 3, 2])
        self.assertEqual(checked.value, Fraction(15))
        self.assertEqual(checked.display, "6+4+3+2")
        fractional = check_expression("8/3+8+3", [3, 3, 8, 8])
        self.assertEqual(fractional.value, Fraction(41, 3))
        self.assertEqual(fractional.display, "8÷3+8+3")
        self.assertEqual(check_expression("6*4*(3-2)", [6, 4, 3, 2]).value, 24)

    def test_invalid_cards_argument_is_rejected(self):
        for bad in (None, [1, 2, 3], [1, 2, 3, 4, 5], [1, 2, 3, 14], [1, 2, 3, True], "1234"):
            with self.subTest(bad=bad):
                with self.assertRaises(ExpressionError):
                    check_expression("1+2+3+4", bad)


class PayloadTests(unittest.TestCase):
    def test_extract_expression_accepts_plain_and_json_forms(self):
        self.assertEqual(extract_expression("6*4*(3-2)"), "6*4*(3-2)")
        self.assertEqual(extract_expression("  6 * 4 * (3 - 2)  "), "6 * 4 * (3 - 2)")
        self.assertEqual(extract_expression({"expression": "6*4*(3-2)"}), "6*4*(3-2)")
        self.assertEqual(extract_expression('{"expression": "6*4*(3-2)"}'), "6*4*(3-2)")
        self.assertEqual(extract_expression('  {"expression": "  8/(3-8/3)  "}  '), "8/(3-8/3)")
        self.assertEqual(extract_expression({"expression": "6*4*(3-2)", "extra": 1}), "6*4*(3-2)")

    def test_extract_expression_rejects_malformed_payloads(self):
        for bad in (
            "", "   ", None, 24, 24.0, True, [], ["6*4*(3-2)"], ("6*4*(3-2)",),
            b"6*4*(3-2)", {}, {"expr": "6*4*(3-2)"}, {"expression": None},
            {"expression": 24}, {"expression": ["6*4*(3-2)"]}, {"expression": "   "},
            {"expression": "1" * 70},
            '{"expression": "6*4*(3-2)"', '{"expression": "6*4*(3-2)"} trailing',
            "{bad}", "{}", '{"expression": 123}', '{"expression": null}',
            '{"expression": ["6*4*(3-2)"]}', '{"expression": "' + "1" * 70 + '"}',
        ):
            with self.subTest(bad=str(bad)[:80]):
                with self.assertRaises(ExpressionError) as caught:
                    extract_expression(bad)
                self.assertTrue(caught.exception.message.strip())
        with self.assertRaises(ExpressionError):
            extract_expression("1" * (MAX_PAYLOAD_LENGTH + 1))
        # A bracket blob is not JSON (it does not start with "{"), so it is
        # treated as an expression and rejected by the safe parser instead.
        with self.assertRaises(ExpressionError):
            check_expression("[" * 80 + "]" * 80, [1, 2, 3, 4])


class MetadataAndViewTests(unittest.TestCase):
    def setUp(self):
        self.game = TwentyFourGame()
        self.rng = random.Random(2025)
        self.data = self.game.start({}, self.rng)

    def test_game_contract_metadata_and_controls(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.category, PUZZLE_GAMES)
        self.assertEqual(game.name, "24 点")
        self.assertEqual(game.short_name, "24点")
        for alias in ("24点", "二十四点", "twentyfour", "24 game", "算24"):
            self.assertIn(alias, game.aliases)
        self.assertEqual(game.web_script, "games/twentyfour.js")
        self.assertEqual(len(game.icon), 1)
        self.assertNotEqual(game.icon.strip(), "")
        self.assertEqual(game.icon, "÷")
        low, high = (int(part) for part in game.duration.replace("分钟", "").split("–"))
        self.assertTrue(1 <= low <= high <= 5, game.duration)
        self.assertTrue(game.description.strip())
        controls = game.controls(self.data)
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        self.assertIsNot(controls.get("hint"), False)
        self.assertIsInstance(game.quick_messages, (tuple, list))
        self.assertGreaterEqual(len(game.quick_messages), 3)
        for item in game.quick_messages:
            label, message = item
            self.assertTrue(label.strip() and message.strip())
        joined = "".join(label + message for label, message in game.quick_messages)
        self.assertIn("24", joined)
        self.assertTrue(any(word in joined for word in ("提示", "思路")))

    def test_public_view_is_an_explicit_copy_safe_allowlist(self):
        view = self.game.public(self.data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["cards"], self.data["cards"])
        self.assertEqual(view["attempts"], 0)
        self.assertIsNone(view["hint"])
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["solved"])
        self.assertIsNone(view["expression"])
        self.assertIsNone(view["best_attempts"])
        self.assertFalse(view["new_best"])
        self.assertEqual(view["max_length"], MAX_EXPRESSION_LENGTH)
        for private in ("hint_count", "solutions", "solution", "rng", "solver", "answer", "cards_raw"):
            self.assertNotIn(private, view)
        serialized = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("solutions", serialized)
        # Everything is JSON-serialisable and independent from private state.
        view["cards"].append(99)
        view["cards"][0] = 99
        view["status"] = "won"
        view["hint"] = "fake"
        fresh = self.game.public(self.data)
        self.assertEqual(set(fresh), PUBLIC_KEYS)
        self.assertEqual(fresh["cards"], self.data["cards"])
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh["hint"])
        self.assertEqual(self.data, self.game.start({}, random.Random(2025)))
        # A hint is exposed only as the single current string, never as a list.
        self.game.hint(self.data)
        hinted = self.game.public(self.data)
        self.assertEqual(set(hinted), PUBLIC_KEYS)
        self.assertIsInstance(hinted["hint"], str)
        self.assertNotIn("solutions", hinted)
        self.assertNotIn("hint_count", hinted)

    def test_public_copies_cards_and_tolerates_malformed_private_data(self):
        data = self.game.start({}, random.Random(3))
        view = self.game.public(data)
        self.assertIsNot(view["cards"], data["cards"])
        for bad in (None, "bad", [], 24, {"expression": "x"}):
            with self.subTest(bad=str(bad)[:30]):
                safe = self.game.public(bad)
                self.assertEqual(set(safe), PUBLIC_KEYS)
                self.assertEqual(safe["cards"], [])
                self.assertEqual(safe["attempts"], 0)
                self.assertEqual(safe["status"], "playing")
        weird = {"cards": [1, 2, 3, True], "attempts": -3, "hint": 7, "status": "hax",
                 "expression": 99, "best_attempts": True, "new_best": "yes"}
        safe = self.game.public(weird)
        self.assertEqual(safe["cards"], [])
        self.assertEqual(safe["attempts"], 0)
        self.assertIsNone(safe["hint"])
        self.assertEqual(safe["status"], "playing")
        self.assertIsNone(safe["expression"])
        self.assertIsNone(safe["best_attempts"])
        self.assertFalse(safe["new_best"])

    def test_opening_and_quick_messages_are_complete_and_do_not_leak_answers(self):
        opening = self.game.opening(self.data)
        self.assertTrue(opening.generated)
        self.assertFalse(opening.finished)
        cards_text = "、".join(str(value) for value in self.data["cards"])
        self.assertIn(cards_text, opening.facts)
        for token in ("24", "四张牌", "各用一次", "算 24"):
            self.assertIn(token, opening.facts)
        self.assertNotIn("第一步可以先算", opening.facts)
        self.assertNotIn("solutions", opening.facts)
        # Opening names the dealt hand and nothing like a ready-made solution.
        for expression in solve_24(self.data["cards"], limit=3):
            self.assertNotIn(expression.replace(" ", ""), opening.facts.replace(" ", ""))

        solved = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.game.advance(solved, "6*4*(3-2)", self.rng)
        opening = self.game.opening(solved)
        self.assertIn("跨局最佳纪录是 0 次试错", self.game.instructions(solved))
        self.assertIn("最好成绩是 0 次试错", opening.facts)

    def test_instructions_cover_rules_actions_and_public_fields(self):
        instructions = self.game.instructions(self.data)
        self.assertIsInstance(instructions, str)
        for token in ("4 张", "1～13", "各用", "24", "括号", "eval", "Fraction", "乘除",
                      "puzzle_win", "stopped", "JSON", "expression", "attempts",
                      "hint", "restart", "best_attempts", "cards", "solved", "status",
                      "max_length", "不计尝试", "提示"):
            self.assertIn(token, instructions, token)
        self.assertNotIn("solutions", instructions)
        cards_text = "、".join(str(value) for value in self.data["cards"])
        self.assertIn(cards_text, instructions)
        for expression in solve_24(self.data["cards"], limit=3):
            self.assertNotIn(expression.replace(" ", ""), instructions.replace(" ", ""))


class DealAndRestartTests(unittest.TestCase):
    def setUp(self):
        self.game = TwentyFourGame()
        self.rng = random.Random(2025)
        self.data = self.game.start({}, self.rng)

    def test_start_deals_four_sorted_solvable_cards(self):
        data = self.data
        self.assertEqual(set(data), DATA_KEYS)
        self.assertEqual(len(data["cards"]), CARD_COUNT)
        self.assertTrue(all(type(value) is int for value in data["cards"]))
        self.assertTrue(all(MIN_CARD <= value <= MAX_CARD for value in data["cards"]))
        self.assertEqual(data["cards"], sorted(data["cards"]))
        self.assertTrue(solve_24(data["cards"], limit=1))
        self.assertEqual(data["attempts"], 0)
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        self.assertFalse(data["solved"])
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["expression"])
        self.assertIsNone(data["best_attempts"])
        self.assertFalse(data["new_best"])
        view = self.game.public(data)
        self.assertEqual(view["cards"], data["cards"])

    def test_same_seed_is_reproducible_and_different_seeds_vary(self):
        again = self.game.start({}, random.Random(2025))
        self.assertEqual(again["cards"], self.data["cards"])
        hands = [tuple(self.game.start({}, random.Random(seed))["cards"]) for seed in range(40)]
        self.assertGreater(len(set(hands)), 1)
        for cards in hands:
            self.assertTrue(solve_24(cards, limit=1), cards)
            self.assertEqual(list(cards), sorted(cards))

    def test_dealing_rejection_samples_rng_candidates_until_solvable(self):
        probe = ProbeRng(seed=17)
        dealt = self.game.start({}, probe)
        self.assertEqual(len(probe.calls) % CARD_COUNT, 0)
        self.assertGreaterEqual(len(probe.calls), CARD_COUNT)
        for low, high, _ in probe.calls:
            self.assertEqual((low, high), (MIN_CARD, MAX_CARD))
        chunks = [probe.calls[index:index + CARD_COUNT]
                  for index in range(0, len(probe.calls), CARD_COUNT)]
        expected = None
        for index, chunk in enumerate(chunks):
            candidate = [value for _, _, value in chunk]
            if solve_24(candidate, limit=1):
                expected = candidate
                # Rejection sampling stops at the first solvable candidate.
                self.assertEqual(index, len(chunks) - 1)
                break
            # Every earlier candidate must have been unsolvable.
            self.assertLess(index, len(chunks) - 1)
        self.assertIsNotNone(expected, "the last candidate must be solvable")
        self.assertEqual(sorted(dealt["cards"]), sorted(expected))

    def test_pathological_rng_still_terminates_with_a_solvable_fallback(self):
        rng = ConstantRng(1)
        first = self.game.start({}, rng)
        self.assertGreater(rng.calls, CARD_COUNT)
        self.assertIn(tuple(first["cards"]), FALLBACK_DEALS)
        self.assertTrue(solve_24(first["cards"], limit=1))
        # Even when the previous hand is the first fallback, a different
        # solvable fallback is returned instead of repeating that hand.
        second = self.game.restart({}, ConstantRng(1), {"cards": list(first["cards"])})
        self.assertNotEqual(tuple(second["cards"]), tuple(first["cards"]))
        self.assertIn(tuple(second["cards"]), FALLBACK_DEALS)
        self.assertTrue(solve_24(second["cards"], limit=1))
        # A scripted rng that always produces a fixed hand returns that hand.
        fixed = self.game.start({}, ScriptedRng([13, 1, 3, 1]))
        self.assertEqual(fixed["cards"], [1, 1, 3, 13])

    def test_one_hundred_generated_hands_are_all_solvable(self):
        rng = random.Random(24_1221)
        hands = []
        for index in range(100):
            data = self.game.start({}, rng)
            cards = data["cards"]
            hands.append(tuple(cards))
            with self.subTest(index=index, cards=cards):
                self.assertEqual(len(cards), CARD_COUNT, cards)
                self.assertTrue(all(type(value) is int and MIN_CARD <= value <= MAX_CARD
                                    for value in cards), cards)
                self.assertEqual(cards, sorted(cards))
                self.assertTrue(solve_24(cards, limit=1), f"unsolvable hand {cards}")
                self.assertTrue(solve_values(cards, target=24, limit=1), f"unsolvable hand {cards}")
                solution = solve_24(cards, limit=1)[0]
                self.assertEqual(parse_expression(solution).value, TARGET)
                self.assertEqual(sorted(parse_expression(solution).numbers), sorted(cards))
        self.assertGreater(len(set(hands)), 20)

    def test_restart_avoids_previous_hand_and_resets_everything_else(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.assertEqual(data["cards"], [2, 3, 4, 6])
        self.game.hint(data)
        self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        first_hand = list(data["cards"])
        previous_view = self.game.public(data)
        fresh = self.game.restart({}, random.Random(8), previous_view)
        self.assertNotEqual(sorted(fresh["cards"]), sorted(first_hand))
        self.assertTrue(solve_24(fresh["cards"], limit=1))
        self.assertEqual(fresh["attempts"], 0)
        self.assertIsNone(fresh["hint"])
        self.assertEqual(fresh["hint_count"], 0)
        self.assertFalse(fresh["solved"])
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh["expression"])
        self.assertFalse(fresh["new_best"])
        self.assertIsNone(fresh["best_attempts"])
        # Consecutive restarts never repeat the immediately previous hand.
        previous = self.game.public(fresh)
        rng = random.Random(31)
        for _ in range(25):
            prior = tuple(previous["cards"])
            fresh = self.game.restart({}, rng, previous)
            self.assertNotEqual(tuple(fresh["cards"]), prior)
            self.assertTrue(solve_24(fresh["cards"], limit=1))
            previous = self.game.public(fresh)

    def test_restart_carries_only_validated_best_attempts(self):
        for value in (MIN_BEST_ATTEMPTS, 1, 2, 17, MAX_BEST_ATTEMPTS):
            with self.subTest(valid=value):
                fresh = self.game.restart({}, random.Random(1), {"best_attempts": value})
                self.assertEqual(fresh["best_attempts"], value)
                self.assertEqual(self.game.public(fresh)["best_attempts"], value)
        for value in (-1, MAX_BEST_ATTEMPTS + 1, 10 ** 9, True, False, "2", "0", 2.0, 2.5,
                      None, [], [2], {}, {"value": 2}):
            with self.subTest(invalid=value):
                fresh = self.game.restart({}, random.Random(1), {"best_attempts": value})
                self.assertIsNone(fresh["best_attempts"])
        for previous in (None, [], "text", 24, {}, {"best_attempts": None}):
            with self.subTest(previous=previous):
                self.assertIsNone(self.game.restart({}, random.Random(1), previous)["best_attempts"])

    def test_restart_ignores_forged_previous_fields_and_validates_cards(self):
        forged = {
            "cards": [6, 4, 3, 2],
            "best_attempts": 2,
            "attempts": 99,
            "hint": "伪造提示",
            "hint_count": 77,
            "solved": True,
            "status": "won",
            "expression": "6×4×(3-2)",
            "new_best": True,
            "solutions": ["6×4×(3-2)"],
            "rng": "evil",
        }
        fresh = self.game.restart({}, random.Random(5), forged)
        self.assertNotEqual(sorted(fresh["cards"]), [2, 3, 4, 6])
        self.assertEqual(fresh["best_attempts"], 2)
        self.assertEqual(fresh["attempts"], 0)
        self.assertIsNone(fresh["hint"])
        self.assertEqual(fresh["hint_count"], 0)
        self.assertFalse(fresh["solved"])
        self.assertEqual(fresh["status"], "playing")
        self.assertIsNone(fresh["expression"])
        self.assertFalse(fresh["new_best"])
        self.assertEqual(set(fresh), DATA_KEYS)
        # A previous cards field with any non-card content is ignored entirely.
        for previous in (
            {"cards": None}, {"cards": []}, {"cards": [1, 2, 3]}, {"cards": [1, 2, 3, 4, 5]},
            {"cards": [1, 2, 3, 14]}, {"cards": [0, 2, 3, 4]}, {"cards": [1, 2, 3, True]},
            {"cards": ["1", "2", "3", "4"]}, {"cards": "1234"}, {"cards": {"a": 1}},
            {"cards": [1.0, 2, 3, 4]}, None, [], "cards", 24,
        ):
            with self.subTest(previous=previous):
                first = self.game.restart({}, random.Random(6), previous)
                self.assertTrue(solve_24(first["cards"], limit=1))
                self.assertEqual(set(first), DATA_KEYS)
        # Valid tuple/list cards are accepted and compared as a multiset.
        listed = self.game.restart({}, random.Random(6), {"cards": (4, 2, 6, 3)})
        self.assertNotEqual(sorted(listed["cards"]), [2, 3, 4, 6])
        self.assertEqual(self.game.restart({}, random.Random(6), {"cards": [2, 3, 4, 6]})["cards"],
                         listed["cards"])


class AdvanceTests(unittest.TestCase):
    def setUp(self):
        self.game = TwentyFourGame()
        self.rng = random.Random(2025)

    def data_for(self, cards, seed=0):
        return self.game.start({}, ScriptedRng(cards, seed=seed))

    # --------------------------------------------------------------- winning
    def test_correct_expression_wins_with_puzzle_win_and_verified_fact(self):
        data = self.data_for([6, 4, 3, 2])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "6*4*(3-2)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(turn.feeling, "impressed")
        self.assertTrue(turn.generated)
        self.assertIn("算对了", turn.facts)
        self.assertIn("6×4×(3-2) = 24", turn.facts)
        self.assertIn("零失误", turn.facts)
        self.assertEqual(data["cards"], before["cards"])
        self.assertEqual(data["attempts"], 0)
        self.assertTrue(data["solved"])
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["expression"], "6×4×(3-2)")
        self.assertEqual(evaluate_expression(data["expression"]), 24)
        self.assertEqual(data["best_attempts"], 0)
        self.assertTrue(data["new_best"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertTrue(view["solved"])
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["expression"], "6×4×(3-2)")
        self.assertEqual(view["attempts"], 0)
        self.assertEqual(view["best_attempts"], 0)
        self.assertTrue(view["new_best"])
        self.assertEqual(view["cards"], [2, 3, 4, 6])

    def test_solver_expression_and_fraction_only_hand_win(self):
        data = self.data_for([8, 8, 3, 3])
        self.assertEqual(data["cards"], [3, 3, 8, 8])
        turn = self.game.advance(data, "8/(3-8/3)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["expression"], "8÷(3-8÷3)")
        self.assertIn("8÷(3-8÷3) = 24", turn.facts)
        self.assertEqual(evaluate_expression(data["expression"]), 24)

        # The solver's own output is accepted verbatim as well.
        other = self.data_for([1, 3, 4, 6])
        solution = solve_24(other["cards"], limit=1)[0]
        turn = self.game.advance(other, solution, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(evaluate_expression(other["expression"]), 24)

    def test_json_and_dict_payloads_are_accepted_equivalently(self):
        for payload in (
            {"expression": "6*4*(3-2)"},
            json.dumps({"expression": "6*4*(3-2)"}),
            '  {"expression": " 6 * 4 * (3 - 2) "}  ',
            "  6 * 4 * (3 - 2)  ",
            "6×4×(3-2)",
        ):
            with self.subTest(payload=payload):
                data = self.data_for([6, 4, 3, 2])
                turn = self.game.advance(data, payload, self.rng)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_win")
                self.assertEqual(data["status"], "won")
                self.assertEqual(data["expression"], "6×4×(3-2)")

    # ----------------------------------------------------------------- wrong
    def test_legal_wrong_expression_increments_attempts_and_allows_retry(self):
        data = self.data_for([6, 4, 3, 2])
        hint_before = copy.deepcopy(data)
        turn = self.game.advance(data, "6+4+3+2", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertIn("算式合法", turn.facts)
        self.assertIn("6+4+3+2 = 15", turn.facts)
        self.assertIn("不是 24", turn.facts)
        self.assertIn("第 1 次试错", turn.facts)
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["cards"], hint_before["cards"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        self.assertFalse(data["solved"])
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["expression"])
        self.assertFalse(data["new_best"])
        view = self.game.public(data)
        self.assertEqual(view["attempts"], 1)
        self.assertEqual(view["status"], "playing")
        self.assertIsNone(view["expression"])

        # Another valid wrong try, then the right answer: attempts are kept.
        turn = self.game.advance(data, "6*4-3+2", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["attempts"], 2)
        self.assertIn("第 2 次试错", turn.facts)
        turn = self.game.advance(data, "6*4*(3-2)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["attempts"], 2)
        self.assertEqual(data["best_attempts"], 2)
        self.assertTrue(data["new_best"])
        self.assertIn("新的最佳纪录：试错 2 次", turn.facts)

    def test_wrong_answer_reports_exact_fraction_result(self):
        data = self.data_for([8, 8, 3, 3])
        turn = self.game.advance(data, "8/3+8+3", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["attempts"], 1)
        self.assertIn("8÷3+8+3 = 41/3", turn.facts)
        self.assertIn("不是 24", turn.facts)

    def test_repeated_wrong_attempts_get_encouragement_without_a_cap(self):
        data = self.data_for([6, 4, 3, 2])
        wrong = wrong_expression(data["cards"])
        for attempt in range(1, 6):
            turn = self.game.advance(data, wrong, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data["attempts"], attempt)
            self.assertIn(f"第 {attempt} 次试错", turn.facts)
            if attempt < 3:
                self.assertNotIn("别急", turn.facts)
            else:
                self.assertIn("别急", turn.facts)
                self.assertIn("提示", turn.facts)
            self.assertEqual(data["status"], "playing")
        self.assertEqual(data["attempts"], 5)
        # There is no hard attempt limit: the correct answer still wins.
        turn = self.game.advance(data, "6*4*(3-2)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["attempts"], 5)

    def test_hint_survives_wrong_attempts_and_is_not_an_attempt(self):
        data = self.data_for([6, 4, 3, 2])
        self.game.hint(data)
        hint = data["hint"]
        self.assertIsNotNone(hint)
        turn = self.game.advance(data, "6+4+3+2", self.rng)
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["hint"], hint)
        self.assertEqual(self.game.public(data)["hint"], hint)
        self.assertIn("不是 24", turn.facts)

    # --------------------------------------------------------------- invalid
    BAD_INPUTS = (
        "", "   ", "\n\t",
        "abc", "6+4+3+2=24", "6^4+3+2", "6.0+4+3+2", "6,4,3,2", "6%4+3+2", "6**4+3+2",
        "6+4+3+2;", "6+4+3+2/", "6+4+3+2\\", "6−4+3+2", "（6+4）*3-2",
        "()", "(6+4+3+2", "6+4+3+2)", "6++4+3+2", "*6+4+3+2", "6+4+3+2+",
        "6 4+3+2", "6(4+3)+2", "(6+4)(3+2)", "-6+4+3+2", "6+4+3+-2",
        "6/(3-3)+4+2", "06+4+3+2", "6+04+3+2",
        "6+4+3", "6+6+4+2", "7+6+4+3", "6+4+3+2+1", "12+4+3+2", "6+4+3+2.0",
        "1" * 70, "1+" * 32 + "1", "x" * 300,
        {"expression": ""}, {"expression": "   "}, {"expression": 24}, {"expression": None},
        {"expression": ["6*4*(3-2)"]}, {}, {"expr": "6*4*(3-2)"}, {"expression": "1" * 70},
        '{"expression": "abc"}', '{"expression": 123}', '{"expression": "6*4*(3-2)"',
        '{"expression": "6*4*(3-2)"} trailing', "[]", "null", "true",
        '"6*4*(3-2)"', "{bad}", "{}",
        None, True, False, 24, 24.0, [], ["6*4*(3-2)"], ("6*4*(3-2)",), b"6*4*(3-2)",
    )

    def test_invalid_inputs_never_change_state_or_count_attempts(self):
        data = self.data_for([6, 4, 3, 2])
        for bad in self.BAD_INPUTS:
            before = copy.deepcopy(data)
            with self.subTest(text=str(bad)[:70]):
                turn = self.game.advance(data, bad, self.rng)
                self.assertEqual(data, before)
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertTrue(turn.generated)
                self.assertTrue(turn.facts.strip())
                self.assertIn("不计尝试", turn.facts)
                self.assertEqual(data["attempts"], 0)
        # Same guarantee once attempts and a hint already exist.
        self.game.hint(data)
        self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        self.assertEqual(data["attempts"], 1)
        for bad in self.BAD_INPUTS:
            before = copy.deepcopy(data)
            with self.subTest(stateful_text=str(bad)[:70]):
                turn = self.game.advance(data, bad, self.rng)
                self.assertEqual(data, before)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts.strip())

    def test_card_usage_errors_are_explained_and_free(self):
        data = self.data_for([6, 4, 3, 2])
        cases = (
            ("6*4*3", "2 还没用到"),
            ("6*6*4*2", "数字 6 用了 2 次"),
            ("7+6+4+3", "数字 7 不是牌面上的牌"),
            ("6+4+3+2+1", "数字 1 不是牌面上的牌"),
            ("6+4+3+2*2", "数字 2 用了 2 次"),
        )
        for text, snippet in cases:
            before = copy.deepcopy(data)
            with self.subTest(text=text):
                turn = self.game.advance(data, text, self.rng)
                self.assertEqual(data, before)
                self.assertIn(snippet, turn.facts)
                self.assertIn("不计尝试", turn.facts)
                self.assertFalse(turn.finished)
        self.assertEqual(data["attempts"], 0)

    def test_concatenated_digits_cannot_fake_missing_cards(self):
        data = self.data_for([1, 2, 3, 4])
        cases = (
            ("12+3+4", "不能把 1 和 2 拼成 12"),
            ("1+23+4", "不能把 2 和 3 拼成 23"),
            ("1+2+34", "不能把 3 和 4 拼成 34"),
        )
        for text, snippet in cases:
            before = copy.deepcopy(data)
            with self.subTest(text=text):
                turn = self.game.advance(data, text, self.rng)
                self.assertEqual(data, before)
                self.assertIn(snippet, turn.facts)
                self.assertIn("不计尝试", turn.facts)
                self.assertFalse(turn.finished)
        # The same digits with explicit operators are fine (but wrong: 10).
        turn = self.game.advance(data, "1+2+3+4", self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["attempts"], 1)
        self.assertIn("1+2+3+4 = 10", turn.facts)

    def test_advance_tolerates_malformed_rule_state_without_raising(self):
        turn = self.game.advance(None, "1+2+3+4", self.rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts.strip())
        broken = {"cards": [], "attempts": 0, "status": "playing"}
        before = copy.deepcopy(broken)
        turn = self.game.advance(broken, "1+2+3+4", self.rng)
        self.assertEqual(broken, before)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts.strip())
        turn = self.game.advance({"cards": [1, 2, 3, True]}, "1+2+3+4", self.rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts.strip())

    def test_division_by_zero_is_invalid_and_does_not_count(self):
        data = self.data_for([6, 4, 3, 2])
        for text in ("6/(3-3)+4+2", "6/(4-4)+3+2", "6/(2-2)+4+3"):
            before = copy.deepcopy(data)
            with self.subTest(text=text):
                turn = self.game.advance(data, text, self.rng)
                self.assertEqual(data, before)
                self.assertFalse(turn.finished)
                self.assertIn("除以 0", turn.facts)
                self.assertIn("不计尝试", turn.facts)
        self.assertEqual(data["attempts"], 0)

    # -------------------------------------------------------------- terminal
    def test_finished_game_rejects_further_moves_without_mutation(self):
        data = self.data_for([6, 4, 3, 2])
        win = self.game.advance(data, "6*4*(3-2)", self.rng)
        self.assertTrue(win.finished)
        before = copy.deepcopy(data)
        for text in ("6*4*(3-2)", "1+1+1+1", "", None, {"expression": "6*4*(3-2)"}):
            with self.subTest(text=text):
                turn = self.game.advance(data, text, self.rng)
                self.assertEqual(data, before)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_win")
                self.assertIn("已经解出来", turn.facts)
        # Conceding a solved puzzle does not downgrade the win.
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        # Hints after a win never mutate anything.
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)

    # ---------------------------------------------------------------- records
    def test_best_attempts_records_only_strict_improvements(self):
        # First record: 2 wrong tries.
        data = self.data_for([6, 4, 3, 2])
        self.game.advance(data, "6+4+3+2", self.rng)
        self.game.advance(data, "6*4-3+2", self.rng)
        turn = self.game.advance(data, "6*4*(3-2)", self.rng)
        self.assertEqual(data["attempts"], 2)
        self.assertEqual(data["best_attempts"], 2)
        self.assertTrue(data["new_best"])
        self.assertIn("新的最佳纪录：试错 2 次", turn.facts)

        # A worse next game (on a different hand) keeps the carried record of 2.
        view = self.game.public(data)
        carried = self.game.restart({}, ScriptedRng([1, 2, 3, 4]), view)
        self.assertEqual(carried["cards"], [1, 2, 3, 4])
        self.assertEqual(carried["best_attempts"], 2)
        self.assertFalse(carried["new_best"])
        for _ in range(3):
            turn = self.game.advance(carried, wrong_expression(carried["cards"]), self.rng)
        self.assertEqual(carried["attempts"], 3)
        turn = self.game.advance(carried, "1*2*3*4", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(carried["best_attempts"], 2)
        self.assertFalse(carried["new_best"])
        self.assertIn("最佳纪录仍是 2 次试错", turn.facts)
        self.assertFalse(self.game.public(carried)["new_best"])

        # A better next game (1 wrong try) lowers the record to 1.
        view = self.game.public(carried)
        better = self.game.restart({}, ScriptedRng([1, 3, 4, 6]), view)
        self.assertEqual(better["cards"], [1, 3, 4, 6])
        self.game.advance(better, wrong_expression(better["cards"]), self.rng)
        turn = self.game.advance(better, "6/(1-3/4)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(better["attempts"], 1)
        self.assertEqual(better["best_attempts"], 1)
        self.assertTrue(better["new_best"])
        self.assertIn("新的最佳纪录：试错 1 次", turn.facts)

        # A flawless (0 wrong tries) finish is a valid record of 0.
        view = self.game.public(better)
        flawless = self.game.restart({}, ScriptedRng([1, 5, 5, 5]), view)
        self.assertEqual(flawless["cards"], [1, 5, 5, 5])
        self.assertEqual(flawless["best_attempts"], 1)
        turn = self.game.advance(flawless, "5*(5-1/5)", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(flawless["best_attempts"], 0)
        self.assertTrue(flawless["new_best"])
        self.assertIn("零失误", turn.facts)
        self.assertEqual(self.game.public(flawless)["best_attempts"], 0)

        # Tying the record is not a new record; a worse game keeps 0.
        view = self.game.public(flawless)
        tied = self.game.restart({}, ScriptedRng([2, 3, 4, 6]), view)
        self.assertEqual(tied["cards"], [2, 3, 4, 6])
        turn = self.game.advance(tied, "2*6+3*4", self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(tied["best_attempts"], 0)
        self.assertFalse(tied["new_best"])
        self.assertIn("最佳纪录仍是 0 次试错", turn.facts)
        view = self.game.public(tied)
        worse = self.game.restart({}, ScriptedRng([4, 6, 7, 8]), view)
        self.assertEqual(worse["cards"], [4, 6, 7, 8])
        self.game.advance(worse, wrong_expression(worse["cards"]), self.rng)
        self.game.advance(worse, "4*6/(8-7)", self.rng)
        self.assertEqual(worse["attempts"], 1)
        self.assertEqual(worse["best_attempts"], 0)
        self.assertFalse(worse["new_best"])

    def test_wrong_attempts_do_not_set_a_record_before_winning(self):
        data = self.data_for([6, 4, 3, 2])
        self.game.advance(data, "6+4+3+2", self.rng)
        self.assertEqual(data["attempts"], 1)
        self.assertIsNone(data["best_attempts"])
        self.assertFalse(data["new_best"])
        view = self.game.public(data)
        self.assertIsNone(view["best_attempts"])
        self.assertFalse(view["new_best"])


class HintTests(unittest.TestCase):
    def setUp(self):
        self.game = TwentyFourGame()
        self.rng = random.Random(2025)

    def assert_hint_truthful(self, cards, body):
        """Parse a hint back into a real first step and verify the remainder."""
        self.assertIsInstance(body, str)
        match = HINT_PATTERN.match(body)
        self.assertIsNotNone(match, f"unexpected hint format: {body!r}")
        left_text, symbol, right_text, result_text, repeated, rest_text = match.groups()
        left, right = int(left_text), int(right_text)
        self.assertEqual(symbol in OP_FUNCTIONS, True)
        self.assertEqual(repeated, result_text)
        remaining = list(cards)
        self.assertIn(left, remaining)
        remaining.remove(left)
        self.assertIn(right, remaining)
        remaining.remove(right)
        if symbol == "÷":
            self.assertNotEqual(right, 0)
        expected = OP_FUNCTIONS[symbol](Fraction(left), Fraction(right))
        result = Fraction(result_text)
        self.assertEqual(result, expected, body)
        rest = [int(value) for value in rest_text.split("、")]
        self.assertEqual(rest, remaining, f"remaining cards must match: {body}")
        # The two untouched cards plus the merged value must still make 24.
        self.assertTrue(solve_values([result, *rest], target=24, limit=1),
                        f"hint does not lead to a solution: {body}")
        return left, symbol, right, result, rest

    def test_hint_is_a_truthful_first_step_for_fraction_and_integer_hands(self):
        data = self.game.start({}, ScriptedRng([8, 8, 3, 3]))
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)
        self.assertIn("提示", turn.facts)
        self.assertIn("不扣尝试", turn.facts)
        body = data["hint"]
        self.assertIn("8 ÷ 3 = 8/3", body)
        self.assertEqual(body.count("="), 1, "a hint must stay partial, not show a full solution")
        self.assert_hint_truthful(data["cards"], body)
        self.assertEqual(self.game.public(data)["hint"], body)
        self.assertIn(body, turn.facts)
        # 3,3,8,8 has only one truthful first merge direction.
        self.assertEqual([hint_text(step) for step in first_steps([3, 3, 8, 8])], [body])

        for cards in ([6, 4, 3, 2], [1, 2, 3, 4], [1, 3, 4, 6], [1, 5, 5, 5],
                      [2, 8, 9, 11], [13, 1, 3, 1]):
            with self.subTest(cards=cards):
                fresh = self.game.start({}, ScriptedRng(cards))
                self.assertEqual(fresh["cards"], sorted(cards))
                self.game.hint(fresh)
                self.assert_hint_truthful(fresh["cards"], fresh["hint"])

    def test_first_steps_are_all_real_first_steps(self):
        for cards in ([1, 2, 3, 4], [6, 4, 3, 2], [3, 3, 8, 8], [1, 3, 4, 6],
                      [1, 5, 5, 5], [2, 8, 9, 11], [13, 1, 3, 1], [6, 6, 6, 6]):
            with self.subTest(cards=cards):
                steps = first_steps(cards)
                self.assertTrue(steps, cards)
                self.assertEqual(steps, first_steps(list(cards)))
                for step in steps:
                    self.assertIn(step["left"], cards)
                    self.assertIn(step["right"], cards)
                    self.assertEqual(step["result"],
                                     OP_FUNCTIONS[SYMBOL_FOR_OP[step["op"]]]
                                     (Fraction(step["left"]), Fraction(step["right"])))
                    self.assertTrue(solve_values([step["result"], *step["rest"]], target=24, limit=1))
                    remaining = list(cards)
                    remaining.remove(step["left"])
                    remaining.remove(step["right"])
                    self.assertEqual(step["rest"], remaining)
                    text = hint_text(step)
                    self.assert_hint_truthful(cards, text)
        self.assertEqual(first_steps([1, 1, 1, 1]), [])
        for bad in (None, [1, 2, 3], [1, 2, 3, 14], "1234"):
            self.assertEqual(first_steps(bad), [])

    def test_hint_does_not_change_cards_attempts_or_lifecycle(self):
        data = self.game.start({}, ScriptedRng([1, 2, 3, 4]))
        self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for key in ("cards", "attempts", "solved", "status", "expression",
                    "best_attempts", "new_best"):
            self.assertEqual(data[key], before[key], key)
        self.assertEqual(data["hint_count"], before["hint_count"] + 1)
        self.assertIsNotNone(data["hint"])
        self.assertNotEqual(data["hint"], before["hint"])
        view = self.game.public(data)
        self.assertEqual(view["cards"], before["cards"])
        self.assertEqual(view["attempts"], 2)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["hint"], data["hint"])
        self.assertEqual(set(view), PUBLIC_KEYS)

    def test_hint_count_cycles_through_real_first_steps(self):
        data = self.game.start({}, ScriptedRng([1, 2, 3, 4]))
        steps = first_steps(data["cards"])
        expected = [hint_text(step) for step in steps]
        self.assertGreater(len(expected), 1)
        seen = []
        for index in range(len(expected) * 2):
            turn = self.game.hint(data)
            self.assertIn("不扣尝试", turn.facts)
            self.assertEqual(data["attempts"], 0)
            self.assertEqual(data["cards"], [1, 2, 3, 4])
            self.assertEqual(data["hint_count"], index + 1)
            self.assertEqual(data["hint"], expected[index % len(expected)])
            seen.append(data["hint"])
            self.assert_hint_truthful(data["cards"], data["hint"])
        self.assertEqual(seen[:len(expected)], expected)
        self.assertEqual(seen[len(expected):], expected)

    def test_hints_after_hint_or_wrong_are_still_accurate(self):
        data = self.game.start({}, ScriptedRng([1, 3, 4, 6]))
        for _ in range(3):
            self.game.hint(data)
            self.assert_hint_truthful(data["cards"], data["hint"])
            self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        self.assertEqual(data["attempts"], 3)
        self.assert_hint_truthful(data["cards"], data["hint"])
        # The hint is still a real first step, even after several wrong tries.
        self.assertIn("第一步可以先算", data["hint"])

    def test_hints_are_truthful_across_thirty_generated_hands(self):
        rng = random.Random(777)
        for _ in range(30):
            data = self.game.start({}, rng)
            cards = list(data["cards"])
            self.game.hint(data)
            self.assert_hint_truthful(cards, data["hint"])
            self.assertEqual(data["attempts"], 0)
            self.assertEqual(data["cards"], cards)
            self.assertIn("第一步可以先算", data["hint"])
            self.assertEqual(data["hint"].count("="), 1)
            self.assertNotEqual(data["hint"].strip(), "")
            # A hint must never expose the internal solution list.
            view = self.game.public(data)
            self.assertEqual(set(view), PUBLIC_KEYS)
            self.assertIsInstance(view["hint"], str)

    def test_hint_on_finished_or_stopped_game_never_mutates(self):
        won = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.game.advance(won, "6*4*(3-2)", self.rng)
        before = copy.deepcopy(won)
        turn = self.game.hint(won)
        self.assertEqual(won, before)
        self.assertFalse(turn.finished)
        self.assertIn("已经解出来", turn.facts)

        stopped = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.hint(stopped)
        self.assertEqual(stopped, before)
        self.assertFalse(turn.finished)
        self.assertIn("收起来", turn.facts)


class LifecycleAndBridgeTests(unittest.TestCase):
    def setUp(self):
        self.game = TwentyFourGame()
        self.rng = random.Random(2025)

    def test_concede_stops_without_claiming_a_win(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.game.hint(data)
        self.game.advance(data, wrong_expression(data["cards"]), self.rng)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertTrue(turn.generated)
        self.assertIn("牌面", turn.facts)
        self.assertIn("试错 1 次", turn.facts)
        self.assertIn("再来一局", turn.facts)
        self.assertEqual(data["status"], "stopped")
        self.assertFalse(data["solved"])
        self.assertIsNone(data["expression"])
        self.assertEqual(data["cards"], before["cards"])
        self.assertEqual(data["attempts"], 1)
        self.assertEqual(data["hint"], before["hint"])
        self.assertEqual(data["best_attempts"], before["best_attempts"])
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertFalse(view["solved"])
        self.assertIsNone(view["expression"])
        # Once stopped, further moves and duplicate concedes are no-ops.
        before = copy.deepcopy(data)
        for text in ("6*4*(3-2)", "", None, {"expression": "6*4*(3-2)"}):
            turn = self.game.advance(data, text, self.rng)
            self.assertEqual(data, before)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
        turn = self.game.concede(data)
        self.assertEqual(data, before)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")

    def test_public_state_tracks_each_stage(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        initial = self.game.public(data)
        self.assertEqual(initial["status"], "playing")
        self.assertEqual(set(initial), PUBLIC_KEYS)
        self.game.hint(data)
        hinted = self.game.public(data)
        self.assertEqual(hinted["hint"], data["hint"])
        self.assertEqual(set(hinted), PUBLIC_KEYS)
        self.game.advance(data, "6+4+3+2", self.rng)
        wrong = self.game.public(data)
        self.assertEqual(wrong["attempts"], 1)
        self.assertIsNone(wrong["expression"])
        self.assertEqual(wrong["status"], "playing")
        self.assertEqual(wrong["hint"], hinted["hint"])
        turn = self.game.advance(data, "6*4*(3-2)", self.rng)
        won = self.game.public(data)
        self.assertTrue(won["solved"])
        self.assertEqual(won["status"], "won")
        self.assertEqual(won["expression"], "6×4×(3-2)")
        self.assertEqual(won["attempts"], 1)
        self.assertEqual(won["best_attempts"], 1)
        self.assertTrue(won["new_best"])
        self.assertIsNone(won["hint"])
        self.assertEqual(set(won), PUBLIC_KEYS)
        self.assertIn("6×4×(3-2) = 24", turn.facts)

    def test_scene_details_reports_cards_attempts_status_and_hint(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        scene = self.game.scene_details(self.game.public(data))
        self.assertIsInstance(scene, dict)
        self.assertEqual(scene["cards"], [2, 3, 4, 6])
        self.assertEqual(scene["cards_text"], "2、3、4、6")
        self.assertEqual(scene["attempts"], 0)
        self.assertEqual(scene["status"], "playing")
        self.assertFalse(scene["solved"])
        self.assertEqual(scene["progress"], "进行中")
        self.assertEqual(scene["hint"], "")
        self.assertEqual(scene["expression"], "")
        self.assertIsNone(scene["best_attempts"])
        self.assertIn("牌面 2、3、4、6", scene["summary"])
        self.assertIn("还在解", scene["summary"])
        self.assertIn("试错 0 次", scene["summary"])
        self.assertIn("刚刚开局", scene["last_result"])

        self.game.hint(data)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["hint"], data["hint"])
        self.assertEqual(scene["attempts"], 0)
        self.assertIn("第一步可以先算", scene["hint"])

        self.game.advance(data, "6+4+3+2", self.rng)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["attempts"], 1)
        self.assertEqual(scene["status"], "playing")
        self.assertIn("已经试错 1 次", scene["last_result"])
        self.assertIn("已试错 1 次", scene["summary"])
        self.assertEqual(scene["hint"], data["hint"])

        self.game.advance(data, "6*4*(3-2)", self.rng)
        scene = self.game.scene_details(self.game.public(data))
        self.assertEqual(scene["status"], "won")
        self.assertTrue(scene["solved"])
        self.assertEqual(scene["progress"], "已解出")
        self.assertEqual(scene["attempts"], 1)
        self.assertEqual(scene["expression"], "6×4×(3-2)")
        self.assertEqual(scene["best_attempts"], 1)
        self.assertIn("6×4×(3-2) = 24", scene["summary"])
        self.assertIn("解出：6×4×(3-2) = 24", scene["last_result"])
        self.assertIn("跨局最佳 1 次试错", scene["summary"])

        stopped = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        self.game.concede(stopped)
        scene = self.game.scene_details(self.game.public(stopped))
        self.assertEqual(scene["status"], "stopped")
        self.assertEqual(scene["progress"], "已结束")
        self.assertIn("收起了这一局", scene["summary"])
        self.assertEqual(scene["last_result"], "主动结束了这一局")

        for bad in (None, "view", 24, [], {}, {"cards": []}, {"cards": [1, 2, 3]},
                    {"cards": [1, 2, 3, 14]}, {"cards": ["1", "2", "3", "4"]}):
            with self.subTest(bad=bad):
                self.assertIsNone(self.game.scene_details(bad))

    def test_scene_details_tolerates_malformed_public_fields(self):
        view = {
            "cards": (6, 4, 3, 2),
            "attempts": True,
            "status": "weird",
            "hint": 7,
            "expression": 9,
            "best_attempts": "2",
        }
        scene = self.game.scene_details(view)
        self.assertEqual(scene["cards"], [6, 4, 3, 2])
        self.assertEqual(scene["attempts"], 0)
        self.assertEqual(scene["status"], "playing")
        self.assertEqual(scene["hint"], "")
        self.assertEqual(scene["expression"], "")
        self.assertIsNone(scene["best_attempts"])
        self.assertEqual(scene["progress"], "进行中")

    def test_describe_action_is_readable_and_never_raises(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        described = self.game.describe_action(data, "6*4*(3-2)")
        self.assertIn("提交 24 点算式", described)
        self.assertIn("6×4×(3-2)", described)
        self.assertIn("提交 24 点算式", self.game.describe_action(data, {"expression": "6*4*(3-2)"}))
        self.assertIn("提交 24 点算式", self.game.describe_action(data, '{"expression": "6*4*(3-2)"}'))
        partial = self.game.describe_action(data, "6+4+3+2")
        self.assertIn("提交 24 点算式", partial)
        wrong_cards = self.game.describe_action(data, "7+7+7+7")
        self.assertIn("尝试用", wrong_cards)
        self.assertIn("7+7+7+7", wrong_cards)
        for bad in ("", "   ", "abc", "6+", "(6+4", "6*4*(3-2", "06+4+3+2", "1" * 70,
                    "{}", '{"expression": 5}', "null", None, True, 24, [], {}, b"6+4+3+2"):
            with self.subTest(bad=str(bad)[:50]):
                text = self.game.describe_action(data, bad)
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip())
                self.assertIn("24 点算式", text)

    def test_concede_on_fresh_game_keeps_no_record(self):
        data = self.game.start({}, ScriptedRng([6, 4, 3, 2]))
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("试错 0 次", turn.facts)
        view = self.game.public(data)
        self.assertIsNone(view["best_attempts"])
        self.assertFalse(view["new_best"])
        self.assertIsNone(self.game.restart({}, random.Random(1), view)["best_attempts"])


class StressTests(unittest.TestCase):
    def test_random_mixture_keeps_invariants_and_finishes(self):
        game = TwentyFourGame()
        rng = random.Random(2026)
        bad_inputs = ("", "abc", "6+", "(6+4", "6/(3-3)+4+2", "1" * 70, None, 24,
                      {"expression": 5}, "{}", "6 4+3-2")
        restart_count = 0
        for _ in range(12):
            data = game.restart({}, rng, {})
            previous_cards = sorted(data["cards"])
            self.assertEqual(set(data), DATA_KEYS)
            self.assertTrue(solve_24(data["cards"], limit=1))
            steps = 0
            while not data["solved"] and data["status"] == "playing" and steps < 40:
                steps += 1
                before = copy.deepcopy(data)
                choice = steps % 6
                if choice == 0:
                    turn = game.advance(data, rng.choice(bad_inputs), rng)
                    self.assertEqual(data, before)
                    self.assertFalse(turn.finished)
                elif choice == 1:
                    turn = game.advance(data, wrong_expression(data["cards"]), rng)
                    self.assertFalse(turn.finished)
                    self.assertEqual(data["attempts"], before["attempts"] + 1)
                    self.assertEqual(data["cards"], before["cards"])
                    self.assertEqual(data["hint"], before["hint"])
                elif choice == 2:
                    turn = game.hint(data)
                    self.assertFalse(turn.finished)
                    self.assertEqual(data["cards"], before["cards"])
                    self.assertEqual(data["attempts"], before["attempts"])
                    self.assertEqual(data["hint_count"], before["hint_count"] + 1)
                    self.assertIsNotNone(data["hint"])
                else:
                    solution = solve_24(data["cards"], limit=1)[0]
                    turn = game.advance(data, solution, rng)
                    self.assertTrue(turn.finished)
                    self.assertEqual(turn.outcome, "puzzle_win")
                    self.assertEqual(data["status"], "won")
                    self.assertTrue(data["solved"])
                    self.assertEqual(data["attempts"], before["attempts"])
                    self.assertEqual(evaluate_expression(data["expression"]), 24)
                    view = game.public(data)
                    self.assertEqual(set(view), PUBLIC_KEYS)
                    self.assertEqual(view["expression"], data["expression"])
                    self.assertTrue(view["solved"])
                    self.assertEqual(view["attempts"], before["attempts"])
                view = game.public(data)
                self.assertEqual(set(view), PUBLIC_KEYS)
                self.assertEqual(set(data), DATA_KEYS)
                self.assertEqual(view["cards"], data["cards"])
                self.assertEqual(view["attempts"], data["attempts"])
                self.assertEqual(view["status"], data["status"])
                self.assertEqual(view["hint"], data["hint"])
                self.assertEqual(view["expression"], data["expression"])
                if data["status"] == "playing":
                    self.assertIsNone(data["expression"])
                    self.assertFalse(data["solved"])
            self.assertEqual(data["status"], "won", "random play should finish within 40 steps")
            scene = game.scene_details(game.public(data))
            self.assertEqual(scene["status"], "won")
            self.assertEqual(scene["progress"], "已解出")
            # Restart from the finished view: new hand, carried record, reset run.
            finished_view = game.public(data)
            fresh = game.restart({}, rng, finished_view)
            restart_count += 1
            self.assertNotEqual(sorted(fresh["cards"]), previous_cards)
            self.assertEqual(fresh["attempts"], 0)
            self.assertIsNone(fresh["hint"])
            self.assertEqual(fresh["best_attempts"], finished_view["best_attempts"])
            self.assertEqual(fresh["status"], "playing")
        self.assertEqual(restart_count, 12)

    def test_concede_in_random_mix_and_subsequent_restart(self):
        game = TwentyFourGame()
        rng = random.Random(99)
        data = game.start({}, rng)
        game.hint(data)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = game.public(data)
        self.assertEqual(view["status"], "stopped")
        fresh = game.restart({}, rng, view)
        self.assertNotEqual(sorted(fresh["cards"]), sorted(data["cards"]))
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(fresh["attempts"], 0)
        self.assertIsNone(fresh["hint"])
        self.assertIsNone(fresh["best_attempts"])
        self.assertTrue(solve_24(fresh["cards"], limit=1))


if __name__ == "__main__":
    unittest.main()
